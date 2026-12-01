from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

import aiohttp

from copilot_proxy.antigravity import AntigravityAuth, AntigravityClient
from copilot_proxy.config import AntigravitySettings, UserStore
from copilot_proxy.runtime import Runtime

FAKE_SERVER = Path(__file__).with_name("fake_agy_acp.py").resolve()


def fake_command_factory(_binary: str) -> list[str]:
    return [sys.executable, str(FAKE_SERVER)]


def free_ports() -> tuple[int, int]:
    sockets = []
    ports = []
    try:
        for _ in range(2):
            s = socket.socket()
            s.bind(("127.0.0.1", 0))
            sockets.append(s)
            ports.append(s.getsockname()[1])
    finally:
        for s in sockets:
            s.close()
    return ports[0], ports[1]


class AntigravityRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "project"
        self.data = Path(self.temp.name) / "data"
        self.root.mkdir()
        self.port, self.bridge_port = free_ports()
        (self.root / "adapter-config.json").write_text(json.dumps({
            "host": "127.0.0.1",
            "port": self.port,
            "bridgePort": self.bridge_port,
            "antigravity": {
                "enabled": True,
                "binaryPath": sys.executable,
                "profileMode": "shared",
            },
        }), encoding="utf-8")
        self.store = UserStore(self.root, self.data)
        self.store.ensure()
        self.agy_auth = AntigravityAuth(self.store, command_factory=fake_command_factory)
        self.agy_client = AntigravityClient(self.store, command_factory=fake_command_factory)
        self.runtime = Runtime(
            self.store,
            agy_client=self.agy_client,
            agy_auth=self.agy_auth,
            request_interval=0,
        )

    async def asyncTearDown(self):
        await self.runtime.close()
        self.temp.cleanup()

    async def test_agy_only_login_start_models_chat_and_logout(self):
        # Before login, not authenticated
        self.assertFalse(self.runtime.status()["authenticated"])

        # Login via control command
        await self.runtime.execute({"command": "agy-login"})
        assert self.runtime.agy_login_task is not None
        await self.runtime.agy_login_task
        status = self.runtime.status()
        self.assertTrue(status["authenticated"])
        self.assertTrue(status["antigravity"]["authenticated"])
        self.assertEqual(status["antigravity"]["account"], "tester@example.com")

        # Start gateway with ONLY Antigravity signed in
        await self.runtime.start()
        self.assertEqual(self.runtime.state, "running")

        base = f"http://127.0.0.1:{self.port}"
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{base}/v1/models") as resp:
                self.assertEqual(resp.status, 200)
                body = await resp.json()
                ids = [item["id"] for item in body["data"]]
                self.assertIn("agy/gemini-2.5-pro", ids)
                self.assertIn("agy/gemini-2.5-flash", ids)

            # Non-streaming chat completion
            async with session.post(f"{base}/v1/chat/completions", json={
                "model": "agy/gemini-2.5-flash",
                "messages": [{"role": "user", "content": "hi agy"}],
            }) as resp:
                self.assertEqual(resp.status, 200)
                body = await resp.json()
                self.assertEqual(body["model"], "agy/gemini-2.5-flash")
                self.assertIn("echo:hi agy", body["choices"][0]["message"]["content"])
                self.assertEqual(body["choices"][0]["message"]["reasoning_content"], "thinking...")

            # Streaming SSE chat completion
            async with session.post(f"{base}/v1/chat/completions", json={
                "model": "agy/gemini-2.5-pro",
                "messages": [{"role": "user", "content": "stream test"}],
                "stream": True,
            }) as resp:
                self.assertEqual(resp.status, 200)
                raw = await resp.text()
                self.assertIn("data: [DONE]", raw)
                self.assertIn("echo:stream test", raw)

            # /v1/responses on bridgePort rejects agy/ models cleanly
            async with session.post(f"http://127.0.0.1:{self.bridge_port}/v1/responses", json={
                "model": "agy/gemini-2.5-pro",
                "input": "hello",
            }) as resp:
                self.assertEqual(resp.status, 400)

        # Logout stops business listener when no other channel is signed in
        await self.runtime.execute({"command": "agy-logout"})
        self.assertEqual(self.runtime.state, "signed-out")
        self.assertIsNone(self.runtime.runner)

    async def test_malformed_tool_stream_persists_correlated_payload_free_diagnostics(self):
        self.agy_auth.save_authenticated()
        await self.runtime.set_logging(True)
        await self.runtime.start()
        payload = {
            "model": "agy/gemini-2.5-pro",
            "messages": [{"role": "user", "content": "private-chat-content"}],
            "tools": [{"type": "function", "function": {
                "name": "get_weather", "parameters": {
                    "type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"],
                },
            }}],
        }
        with patch.dict(os.environ, {"FAKE_AGY_MODE": "malformed_tool_call"}):
            async with aiohttp.ClientSession() as session:
                for streaming, status in ((True, 200), (False, 502)):
                    with self.subTest(streaming=streaming):
                        async with session.post(f"http://127.0.0.1:{self.port}/v1/chat/completions",
                                                json={**payload, "stream": streaming}) as response:
                            self.assertEqual(response.status, status)
                            identity = response.headers["X-Request-ID"]
                            body = await response.text()
                            self.assertIn("malformed tool-call JSON", body)
                            if streaming:
                                self.assertIn("data: [DONE]", body)
                                self.assertNotIn('"finish_reason": "tool_calls"', body)
                            diagnostics = Path(self.runtime.status()["diagnosticLogFile"]).read_text(encoding="utf-8")
                            records = [line for line in diagnostics.splitlines() if f"request={identity} " in line]
                            self.assertEqual(len(records), 2)
                            self.assertIn("reason=invalid_json", records[0])
                            self.assertIn("provider=antigravity model=agy/gemini-2.5-pro", records[1])
                            self.assertIn(f"error_status=502 stream_started={streaming}", records[1])
                            for secret in ("private-chat-content", "private-argument", "private-reasoning"):
                                self.assertNotIn(secret, diagnostics)
        self.assertTrue(self.agy_auth.authenticated)

    def test_config_validation_rejects_invalid_antigravity_settings(self):
        with self.assertRaises(ValueError):
            AntigravitySettings.from_data({"antigravity": {"enabled": "yes"}})
        with self.assertRaises(ValueError):
            AntigravitySettings.from_data({"antigravity": {"profileMode": "unknown"}})
        with self.assertRaises(ValueError):
            AntigravitySettings.from_data({"antigravity": {"binaryPath": "bad\x00path"}})
        for excluded in ("agy/plain", [None], [""], ["agy/"], ["other/model"]):
            with self.subTest(excluded=excluded), self.assertRaises(ValueError):
                AntigravitySettings.from_data({"antigravity": {"excludedModels": excluded}})
        for context, output in ((512000, True), ("512000", 16000), (16000, 16000), (512000, 0), (-1, 16000)):
            with self.subTest(context=context, output=output), self.assertRaises(ValueError):
                AntigravitySettings.from_data({"antigravity": {"contextWindow": context, "maxOutputTokens": output}})

    async def test_exclusions_refresh_catalog_and_survive_other_settings_updates(self):
        self.agy_auth.save_authenticated()
        with patch.dict(os.environ, {"FAKE_AGY_MODELS_FORMAT": "both"}):
            before = await self.runtime.agy_models()
            self.assertIn("agy/plain", [model["id"] for model in before])
            await self.runtime.set_agy_settings({
                "excludedModels": ["agy/plain"], "contextWindow": 512000, "maxOutputTokens": 16000,
            })
            saved = await self.runtime.set_agy_settings({"profileMode": "shared"})
            self.assertEqual(saved["excludedModels"], ["agy/plain"])
            self.assertEqual(saved["contextWindow"], 512000)
            self.assertEqual(saved["maxOutputTokens"], 16000)
            self.assertEqual(AntigravitySettings.load(self.root).excluded_models, ("agy/plain",))
            after = await self.runtime.agy_models()
            self.assertNotIn("agy/plain", [model["id"] for model in after])

    async def test_catalog_distinguishes_reasoning_and_keeps_legacy_routing(self):
        self.agy_auth.save_authenticated()
        with patch.dict(os.environ, {"FAKE_AGY_MODELS_FORMAT": "both"}):
            await self.runtime.start()
            base = f"http://127.0.0.1:{self.port}/v1"
            async with aiohttp.ClientSession() as session:
                async with session.get(f"{base}/models") as response:
                    self.assertEqual(response.status, 200)
                    models = {model["id"]: model for model in (await response.json())["data"]}
                self.assertEqual(set(models), {"agy/gemini-2.5-pro", "agy/gemini-2.5-flash", "agy/plain"})
                self.assertEqual(models["agy/gemini-2.5-pro"]["supportsReasoningEffort"], ["low", "high", "extra"])
                self.assertEqual(models["agy/gemini-2.5-flash"]["supportsReasoningEffort"], ["low", "high"])
                self.assertFalse(models["agy/plain"]["thinking"])
                self.assertEqual(models["agy/plain"]["supportsReasoningEffort"], [])
                for model_id in ("agy/plain", "agy/gemini-2.5-pro-high"):
                    async with session.post(f"{base}/chat/completions", json={
                        "model": model_id, "messages": [{"role": "user", "content": "hello"}],
                    }) as response:
                        self.assertEqual(response.status, 200, await response.text())
                        self.assertEqual((await response.json())["model"], model_id)
                async with session.post(f"{base}/chat/completions", json={
                    "model": "agy/gemini-2.5-flash", "reasoning_effort": "extra",
                    "messages": [{"role": "user", "content": "hello"}], "stream": True,
                }) as response:
                    self.assertEqual(response.status, 400, await response.text())
                    self.assertIn("supported values", (await response.json())["error"]["message"])


if __name__ == "__main__":
    unittest.main()
