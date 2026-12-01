import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from copilot_proxy.cli import agy_vscode_config, dispatch, run_server
from copilot_proxy.config import ListenerSettings, UserStore
from copilot_proxy.runtime import Runtime


class CliTests(unittest.TestCase):
    def test_generated_vscode_config_uses_discovery_and_preserves_other_providers(self):
        async def exercise(directory):
            store = UserStore(Path(directory), Path(directory) / "user")
            (store.root / "adapter-config.json").write_text(json.dumps({
                "antigravity": {"contextWindow": 512000, "maxOutputTokens": 16000},
            }), encoding="utf-8")
            runtime = Runtime(store)
            runtime.listener = ListenerSettings("0.0.0.0", 4321, 4322)
            target = Path(directory) / "chatLanguageModels.json"
            other = {"name": "Other", "vendor": "customendpoint", "models": [{"id": "untouched"}]}
            target.write_text(json.dumps([other, {
                "name": "Google Antigravity", "vendor": "customendpoint",
                "url": "http://old.example", "models": [{"id": "stale-high"}],
                "settings": {"agy/new": {"reasoningEffort": "low"}},
            }]), encoding="utf-8")
            models = [
                {"id": "agy/new", "name": "New", "reasoning_values": ["low", "high"], "vision": True},
                {"id": "agy/plain", "reasoning_values": [], "vision": False},
                {"id": "agy/new-high", "legacy": True},
            ]
            try:
                with patch.object(runtime, "agy_models", new=AsyncMock(return_value=models)) as discover, redirect_stdout(io.StringIO()):
                    await agy_vscode_config(runtime, target)
                    await agy_vscode_config(runtime, target)
                discover.assert_awaited_with(True)
                document = json.loads(target.read_text(encoding="utf-8"))
                self.assertEqual(document[0], other)
                self.assertEqual(len(document), 2)
                provider = document[1]
                self.assertNotIn("url", provider)
                self.assertEqual(provider["settings"]["agy/new"]["reasoningEffort"], "low")
                entries = provider["models"]
                self.assertEqual([entry["id"] for entry in entries], ["agy/new", "agy/plain"])
                self.assertEqual(entries[0]["url"], "http://127.0.0.1:4321/v1/chat/completions")
                self.assertEqual(entries[0]["supportsReasoningEffort"], ["low", "high"])
                self.assertEqual(entries[0]["reasoningEffortFormat"], "chat-completions")
                for entry in entries:
                    self.assertEqual(entry["contextWindow"], 512000)
                    self.assertEqual(entry["maxInputTokens"], 496000)
                    self.assertEqual(entry["maxOutputTokens"], 16000)
                    self.assertEqual(entry["maxInputTokens"] + entry["maxOutputTokens"], entry["contextWindow"])
                self.assertTrue(entries[0]["thinking"])
                self.assertFalse(entries[1]["thinking"])
                self.assertFalse(entries[1]["vision"])
                self.assertNotIn("supportsReasoningEffort", entries[1])
                for invalid in ('{"models":[]}', '[{"name":"Google Antigravity","vendor":"customendpoint"},{"name":"Google Antigravity","vendor":"customendpoint"}]'):
                    target.write_text(invalid, encoding="utf-8")
                    with patch.object(runtime, "agy_models", new=AsyncMock(return_value=models)):
                        with self.assertRaises(ValueError):
                            await agy_vscode_config(runtime, target)
                    self.assertEqual(target.read_text(encoding="utf-8"), invalid)
            finally:
                await runtime.close()
        with tempfile.TemporaryDirectory() as directory:
            asyncio.run(exercise(directory))

    def test_sigterm_closes_the_server_without_an_error_exit(self):
        async def exercise():
            loop = asyncio.get_running_loop()
            handler = None
            finished = False

            def register(signum, callback):
                nonlocal handler
                handler = callback

            async def fake_serve(store):
                nonlocal finished
                try:
                    handler()
                    await asyncio.sleep(1)
                finally:
                    finished = True

            with patch("copilot_proxy.cli.sys.platform", "linux"), \
                 patch.object(loop, "add_signal_handler", side_effect=register), \
                 patch.object(loop, "remove_signal_handler"), \
                 patch("copilot_proxy.cli.serve", side_effect=fake_serve):
                await asyncio.create_task(run_server(None))
            self.assertTrue(finished)
        asyncio.run(exercise())

    def test_logout_rejection_or_eof_does_not_contact_the_service(self):
        with tempfile.TemporaryDirectory() as directory:
            store = UserStore(Path(directory), Path(directory) / "user")
            for answer in ("", "n", EOFError()):
                with patch("builtins.input", side_effect=answer if isinstance(answer, Exception) else None, return_value=answer), \
                     patch("copilot_proxy.cli.control_request") as control, redirect_stdout(io.StringIO()) as output:
                    asyncio.run(dispatch("logout", store, {"command": "logout"}))
                control.assert_not_called()
                self.assertIn("Logout cancelled", output.getvalue())
            self.assertFalse(store.directory.exists())

    def test_confirmed_cli_logout_clears_only_local_auth(self):
        with tempfile.TemporaryDirectory() as directory:
            store = UserStore(Path(directory), Path(directory) / "user")
            store.ensure()
            store.write("auth", {"token": "test-token", "username": "test-user"})
            store.write("settings", {"proxy": {"type": "none"}})
            with patch("builtins.input", return_value="yes"), \
                 patch("copilot_proxy.cli.control_request", side_effect=ConnectionError()), redirect_stdout(io.StringIO()):
                asyncio.run(dispatch("logout", store, {"command": "logout"}))
            self.assertIsNone(store.read("auth"))
            self.assertEqual(store.read("settings"), {"proxy": {"type": "none"}})

    def test_headless_cli_does_not_import_qt(self):
        result = subprocess.run([sys.executable, "-c", "import copilot_proxy.cli, sys; assert not any(k.startswith('PySide6') for k in sys.modules)"],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_offline_status_exits_without_starting_a_service(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, "-m", "copilot_proxy.cli", "status", "--root", directory],
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["state"], "signed-out")
            self.assertEqual(list(Path(directory).iterdir()), [])
import asyncio
from contextlib import redirect_stdout
import io
