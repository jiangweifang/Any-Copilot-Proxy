import json
import logging
from pathlib import Path
import tempfile
import unittest

import aiohttp
from aiohttp import web

from copilot_proxy.chat_bridge import ChatInput, ToolStream
from copilot_proxy.config import UserStore
from copilot_proxy.logging_setup import API_FAILED, ROUTE_MODEL, ROUTE_PROVIDER, request_logging, response_request_id, runtime_logging
from copilot_proxy.network import UpstreamError


class LoggingTests(unittest.TestCase):
    def test_persistent_logging_redacts_credentials_and_releases_the_file(self):
        with tempfile.TemporaryDirectory() as directory:
            store = UserStore(Path(directory), Path(directory) / "user")
            store.ensure()
            logger = logging.getLogger("copilot_proxy.test")
            old_handlers = list(logging.getLogger("copilot_proxy").handlers)
            with runtime_logging(store) as manager:
                path = manager.path
                logger.warning('url=https://user:proxy-secret@example.invalid/ws?access_token=query-secret '
                               'Authorization: Bearer bearer-secret apiKey="api-secret" password=password-secret '
                               'jwt=eyJhbGciOiJSUzI1NiJ9.eyJleHAiOjEyMzR9.signature')
                content = path.read_text(encoding="utf-8")
                for secret in ("proxy-secret", "query-secret", "bearer-secret", "api-secret", "password-secret",
                               "eyJhbGciOiJSUzI1NiJ9"):
                    self.assertNotIn(secret, content)
                self.assertIn("[redacted", content)
            self.assertEqual(logging.getLogger("copilot_proxy").handlers, old_handlers)
            path.unlink()

    def test_rotation_keeps_a_bounded_number_of_files(self):
        with tempfile.TemporaryDirectory() as directory:
            store = UserStore(Path(directory), Path(directory) / "user")
            store.ensure()
            with runtime_logging(store) as manager:
                path = manager.path
                handler = manager.handler
                self.assertIsNotNone(handler)
                handler.maxBytes = 512
                for index in range(50):
                    logging.getLogger("copilot_proxy.test").info("event=%d %s", index, "x" * 100)
                files = list(path.parent.glob("gateway.log*"))
                self.assertEqual(len(files), 4)
                self.assertTrue(all(item.stat().st_size <= 512 for item in files))

    def test_disabled_start_does_not_create_log_files_and_toggle_preserves_old_logs(self):
        with tempfile.TemporaryDirectory() as directory:
            store = UserStore(Path(directory), Path(directory) / "user")
            store.ensure()
            with runtime_logging(store, False) as manager:
                self.assertFalse(manager.path.exists())
                manager.set_enabled(True)
                logging.getLogger("copilot_proxy.test").info("before-toggle")
                manager.set_enabled(False)
                saved = manager.path.read_bytes()
                logging.getLogger("copilot_proxy.test").warning("not-in-file-while-disabled")
                self.assertEqual(manager.path.read_bytes(), saved)
                manager.set_enabled(True)
                logging.getLogger("copilot_proxy.test").info("after-toggle")
                content = manager.path.read_text(encoding="utf-8")
                self.assertIn("before-toggle", content)
                self.assertIn("after-toggle", content)
                self.assertNotIn("not-in-file-while-disabled", content)

    def test_tool_diagnostics_persist_without_payloads_and_follow_logging_toggle(self):
        payload = {"messages": [{"role": "user", "content": "private-chat-content"}], "tools": [{
            "type": "function", "function": {"name": "echo", "parameters": {
                "type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"]}}}]}
        raw = '{"name":"echo","arguments":{"value":"private-argument\nsecret"}}'
        with self.assertRaises(json.JSONDecodeError) as caught:
            json.loads(raw)
        position, line, column = caught.exception.pos, caught.exception.lineno, caught.exception.colno
        with tempfile.TemporaryDirectory() as directory:
            store = UserStore(Path(directory), Path(directory) / "user")
            store.ensure()
            old_handlers = list(logging.getLogger("copilot_proxy").handlers)
            with runtime_logging(store, False) as manager:
                path = manager.diagnostic_path
                self.assertFalse(path.exists())
                manager.set_enabled(True)
                parser = ToolStream(ChatInput.parse(payload), channel="Antigravity")
                with self.assertRaisesRegex(UpstreamError, "malformed tool-call JSON"):
                    parser.push("<tool_call>" + raw + "</tool_call>")
                logging.getLogger("copilot_proxy.test").warning("unrelated-event")
                content = path.read_text(encoding="utf-8")
                self.assertIn("channel=Antigravity reason=invalid_json", content)
                self.assertIn(f"json_offset={position} json_line={line} json_column={column}", content)
                self.assertIn("json_problem=unescaped_control", content)
                self.assertIn("chunks=1", content)
                for secret in ("private-chat-content", "private-argument", "secret", "unrelated-event"):
                    self.assertNotIn(secret, content)
                manager.set_enabled(False)
                saved = path.read_bytes()
                with self.assertRaises(UpstreamError):
                    ToolStream(ChatInput.parse(payload)).push("<tool_call>" + raw + "</tool_call>")
                self.assertEqual(path.read_bytes(), saved)
            self.assertEqual(logging.getLogger("copilot_proxy").handlers, old_handlers)
            with runtime_logging(store) as manager:
                parser = ToolStream(ChatInput.parse(payload))
                parser.push('<tool_call>{"name":"echo","arguments":{"value":"private-incomplete')
                with self.assertRaisesRegex(UpstreamError, "incomplete tool call"):
                    parser.finish()
                content = manager.diagnostic_path.read_text(encoding="utf-8")
                self.assertIn("reason=invalid_json", content)
                self.assertIn("reason=incomplete_tool_call", content)
                self.assertIn("in_string=True", content)
                self.assertNotIn("private-incomplete", content)
                parser = ToolStream(ChatInput.parse(payload))
                with self.assertRaisesRegex(UpstreamError, "declared schema"):
                    parser.push('<tool_call>{"name":"echo","arguments":{"value":{"private-key":"private-schema-value"}}}</tool_call>')
                content = manager.diagnostic_path.read_text(encoding="utf-8")
                self.assertIn("reason=tool_schema_mismatch", content)
                self.assertNotIn("private-key", content)
                self.assertNotIn("private-schema-value", content)
            path.unlink()

    def test_diagnostic_rotation_is_bounded_and_independent_of_routine_traffic(self):
        with tempfile.TemporaryDirectory() as directory:
            store = UserStore(Path(directory), Path(directory) / "user")
            store.ensure()
            with runtime_logging(store) as manager:
                self.assertIsNotNone(manager.handler)
                self.assertIsNotNone(manager.diagnostic_handler)
                manager.handler.maxBytes = 1024
                manager.diagnostic_handler.maxBytes = 1024
                for index in range(60):
                    logging.getLogger("copilot_proxy.diagnostics").warning("synthetic-error=%d %s", index, "x" * 100)
                files = list(manager.diagnostic_path.parent.glob("diagnostics.log*"))
                self.assertEqual(len(files), 4)
                self.assertTrue(all(path.stat().st_size <= 1024 for path in files))
                saved = {path: path.read_bytes() for path in files}
                for index in range(60):
                    logging.getLogger("copilot_proxy.test").info("routine-event=%d %s", index, "x" * 100)
                self.assertEqual({path: path.read_bytes() for path in files}, saved)


class RequestLoggingTests(unittest.IsolatedAsyncioTestCase):
    async def test_stream_errors_have_correlation_ids_and_never_log_request_content(self):
        with tempfile.TemporaryDirectory() as directory:
            store = UserStore(Path(directory), Path(directory) / "user")
            store.ensure()

            async def handle(request):
                await request.json()
                request[ROUTE_PROVIDER] = "m365"
                request[ROUTE_MODEL] = "m365/test-model"
                stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
                await stream.prepare(request)
                request[API_FAILED] = True
                logging.getLogger("copilot_proxy.test").warning("Simulated upstream failure.")
                await stream.write(b'data: {"error":{"message":"test failure"}}\n\ndata: [DONE]\n\n')
                return stream

            app = web.Application(middlewares=[request_logging])
            app.on_response_prepare.append(response_request_id)
            app.router.add_post("/v1/chat/completions", handle)
            runner = web.AppRunner(app, access_log=None)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]
            try:
                with runtime_logging(store) as manager:
                    path = manager.path
                    async with aiohttp.ClientSession() as session:
                        async with session.post(f"http://127.0.0.1:{port}/v1/chat/completions?access_token=query-secret",
                                                headers={"Authorization": "Bearer header-secret"},
                                                json={"messages": [{"role": "user", "content": "private-chat-content"}]}) as response:
                            self.assertEqual(response.status, 200)
                            identity = response.headers["X-Request-ID"]
                            self.assertEqual(len(identity), 32)
                            await response.text()
                    content = path.read_text(encoding="utf-8")
                    self.assertIn(f"request={identity}", content)
                    self.assertIn("provider=m365 model=m365/test-model status=200 outcome=error", content)
                    self.assertIn("duration_ms=", content)
                    for secret in ("private-chat-content", "header-secret", "query-secret"):
                        self.assertNotIn(secret, content)
            finally:
                await runner.cleanup()
