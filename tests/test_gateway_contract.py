"""Run with the supported Hermes gateway Python environment. No network or running gateway is needed."""

import asyncio
import threading
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from bridge.register import Bridge


class GatewayContract(unittest.TestCase):
    def test_native_dm_uses_owned_session_and_stable_human_request_id(self):
        from gateway.session_contract import SessionActor, SessionRef

        loop = asyncio.new_event_loop()
        ready = threading.Event()
        loop.call_soon(ready.set)
        thread = threading.Thread(target=loop.run_forever)
        thread.start()
        try:
            self.assertTrue(ready.wait(5))
            ctx = Mock(plugin_id="dingtalk-bridge")
            ctx._gateway_injection_allowed.return_value = True
            service = Bridge(ctx, Path("/example/profile"))
            service.personal = SimpleNamespace(binding={"principal":"owner"})
            service.target = lambda: ("session", "route:dm")
            live = SimpleNamespace(route="route:dm", source=SimpleNamespace(platform="local"))
            authority = SimpleNamespace(profile_id="example", sessions={"session":live}, submit=AsyncMock())

            @asynccontextmanager
            async def scope(source, home):
                self.assertIs(source, live.source)
                self.assertEqual(home, service.home)
                yield

            service.gateway = SimpleNamespace(_gateway_loop=loop, _plugin_injection_accepting=lambda: True,
                                              _plugin_injection_scope=scope)
            with patch("gateway.session_authorities.authority_for_home", return_value=authority):
                self.assertTrue(service.admit_native("msg:77", "第一条"))
                self.assertTrue(service.admit_native("msg:77", "第一条"))
                actor, request = authority.submit.await_args.args
                self.assertIsInstance(actor, SessionActor)
                self.assertEqual((actor.subject, actor.capabilities), ("owner", frozenset({"session:submit"})))
                self.assertEqual(request.ref, SessionRef("example", "session"))
                self.assertEqual(request.payload, {"text":"[钉钉] 第一条", "client":{"name":"dingtalk"}})
                self.assertEqual(request.intent, "queue")
                self.assertEqual(request.request_id, authority.submit.await_args_list[0].args[1].request_id)
                live.route = "other"
                self.assertFalse(service.admit_native("msg:78", "second"))
                ctx._gateway_injection_allowed.return_value = False
                self.assertFalse(service.admit_native("msg:79", "third"))
                self.assertEqual(authority.submit.await_count, 2)
        finally:
            loop.call_soon_threadsafe(loop.stop)
            thread.join(5)
            loop.close()
