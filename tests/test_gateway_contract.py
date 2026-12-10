"""Run with the supported Hermes gateway Python environment. No network or running gateway is needed."""

import asyncio
import io
import sqlite3
import tempfile
import threading
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from bridge.register import Bridge


class GatewayContract(unittest.TestCase):
    def test_final_picture_survives_source_cleanup_before_delivery(self):
        from PIL import Image
        from bridge.personal import PersonalMirror

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            with sqlite3.connect(home / "state.db") as con:
                con.execute("CREATE TABLE session_admissions(seq,admission_id,target_session_id,payload_json,principal_id)")
            photo = home / "attachment.png"
            Image.new("RGB", (3, 2), "purple").save(photo)
            expected = photo.read_bytes()
            send, upload = Mock(return_value=True), Mock(return_value="@sample")
            args = (home, {"start_seq":0, "principal":"owner", "sync_images":True},
                    lambda: ("session","route"), send, Mock(), Mock())
            mirror = PersonalMirror(*args, upload_bot_image=upload)
            mirror.queue_reply("session", "turn", f"before\n\nMEDIA:{photo}\n\nafter")
            photo.unlink()
            mirror = PersonalMirror(*args, upload_bot_image=upload)
            mirror.queue_reply("session", "turn", f"before\n\nMEDIA:{photo}\n\nafter")
            mirror.tick()
            mirror.tick()
            upload.assert_called_once_with("image/png", expected)
            send.assert_called_once_with("before\n\n![图片](@sample)\n\nafter")

    def test_public_media_matches_desktop_policy_and_caption_position(self):
        from PIL import Image
        from bridge import bot_media

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            photo = home / "picture with spaces.png"
            data = io.BytesIO()
            Image.new("RGB", (2, 3), "teal").save(data, format="PNG")
            photo.write_bytes(data.getvalue())
            binding = {"session_key":"session:one", "sync_images":True}
            tag = f'MEDIA:"{photo}"'
            example = f"\x60\x60\x60text\n{tag}\n\x60\x60\x60\n"
            text = f"{example}前文\n\n{tag}\n\n后文\n{tag}"
            chunks, parts = bot_media.capture(home, binding, text)
            self.assertEqual(parts, [("image/png", data.getvalue())])
            self.assertEqual(bot_media.render(chunks, ["@one"]), example + "前文\n\n![图片](@one)\n\n后文\n")
            only, _ = bot_media.capture(home, binding, tag)
            self.assertEqual(bot_media.render(only, ["@one"]), "![图片](@one)")
            del binding["sync_images"]
            with patch("gateway.platforms.base.validate_media_delivery_path") as validate:
                off, parts = bot_media.capture(home, binding, tag)
                self.assertEqual(("".join(off), parts), ("〔图片同步已关闭〕", []))
                validate.assert_not_called()
            binding["sync_images"] = True
            with patch("gateway.platforms.base.validate_media_delivery_path", return_value=None):
                chunks, parts = bot_media.capture(home, binding, tag)
                self.assertEqual(("".join(chunks), parts), ("〔图片不可用〕", []))
            photo.write_bytes(b"not an image")
            for _ in range(2):
                chunks, parts = bot_media.capture(home, binding, "before\n" + tag + "\nafter")
                self.assertEqual(("".join(chunks), parts), ("before\n〔图片不可用〕\nafter", []))
                photo.unlink(missing_ok=True)

    def test_native_attachment_persists_with_the_same_visible_image_reference(self):
        from agent.history_commentary import _owning_home
        from bridge import images
        from gateway.platforms.base import get_image_cache_dir
        from gateway.session_ingress_media import admit_attachments, restore_native_media

        with tempfile.TemporaryDirectory() as tmp, _owning_home(Path(tmp)):
            home = Path(tmp)
            other = get_image_cache_dir() / "download.png"
            content = b"\x89PNG\r\n\x1a\n" + b"test-data"
            other.write_bytes(content)
            with patch.object(images, "_download_one", return_value=other):
                attachments = images.stage_incoming(home, "native-id", ["test-code"], Mock(), Mock())
            fields = images.prompt_fields("[钉钉] hello", attachments)
            admitted = admit_attachments(fields["attachments"])["attachments_v1"]
            retained = str(restore_native_media(admitted["media"])[0])
            self.assertIn(retained, fields["text"])
            self.assertEqual(images.read_outgoing(home, admitted), [("image/png", content)])
            with patch.object(images, "_download_one", side_effect=AssertionError("duplicate download")):
                self.assertEqual(images.stage_incoming(home, "native-id", ["test-code"], Mock(), Mock()), attachments)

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
