"""Run with the supported Hermes gateway Python environment. No network or running gateway is needed."""

import asyncio
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import asynccontextmanager, closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from bridge.register import Bridge


class GatewayContract(unittest.TestCase):
    def test_hermes_discovers_two_links_to_one_checkout_with_separate_ledgers(self):
        from hermes_cli.plugins_discovery import scan_directory
        from hermes_cli.plugins_loader import PluginLoaderMixin
        from setup_bridge import PLUGIN, SOURCE

        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules):
            root = Path(tmp).resolve()
            mirrors = []
            for seq, name in enumerate(("first", "second"), 1):
                home = root / "profiles" / name
                plugins = home / "plugins"
                plugins.mkdir(parents=True)
                (plugins / PLUGIN).symlink_to(SOURCE, target_is_directory=True)
                data = home / "plugin-data" / PLUGIN
                data.mkdir(parents=True)
                (data / "personal.json").write_text(json.dumps({
                    "binding_version": 1, "session_id": name, "start_seq": seq, "start_message_id": 0,
                }))
                manifest, = scan_directory(plugins, source="user")
                module = PluginLoaderMixin()._load_directory_module(
                    manifest, module_name="hermes_plugins.fixture_" + name)
                hooks = {}
                ctx = SimpleNamespace(manifest=manifest, plugin_id=PLUGIN, register_hook=hooks.__setitem__,
                                      on_unload=self.addCleanup)
                with patch.dict(os.environ, {"HERMES_HOME": str(root), "_HERMES_GATEWAY": "0"}):
                    module.register(ctx)
                mirrors.append(hooks["pre_gateway_dispatch"].__self__.personal)
            for seq, mirror in enumerate(mirrors, 1):
                name = mirror.home.name
                self.assertEqual(mirror.binding["session_id"], name)
                self.assertEqual(mirror.dbfile, root / "profiles" / name / "plugin-data" / PLUGIN / "delivery.sqlite")
                with mirror.db() as con:
                    self.assertEqual(con.execute("SELECT seq FROM cursor").fetchone()[0], seq)
            self.assertFalse(mirrors[0].dbfile.samefile(mirrors[1].dbfile))
            self.assertFalse((root / "plugin-data").exists())

    def test_bridge_history_uses_the_admitted_caption_and_one_copy_of_each_attachment(self):
        from bridge import display, pairing
        from agent import history_commentary
        from agent.context_references import format_reference_value

        with tempfile.TemporaryDirectory(prefix="bridge archives ") as directory:
            home = Path(directory)
            mirror = SimpleNamespace(home=home, binding={"session_key": "route", "session_id": "room", "principal": "owner"}, log=Mock())
            image = str(home / "cache/documents/native-inputs" / ("a" * 64) / "tile.png")
            ref = "@image:" + format_reference_value(image)
            pdf = str(home / "attachments/dingtalk-bridge" / ("b" * 64) / "0/report.pdf")
            body = "正文 https://example.org/a\n保留手写路径 /tmp/note\n[Image attached at: /tmp/example]"
            rows, expected = [], []
            with closing(sqlite3.connect(home / "state.db")) as db, db:
                db.execute("CREATE TABLE session_admissions(principal_id,target_session_id,request_id,payload_json)")
                for platform, tag, refs in (("feishu", "[飞书] ", ref), ("dingtalk", "[钉钉] ", ref),
                                            ("feishu", "[飞书] ", "@file:" + format_reference_value(pdf))):
                    rid = pairing.native_request_id("dingtalk-bridge", "route", platform, str(len(rows)))
                    caption = tag + body
                    clean = refs + "\n\n" + caption
                    sent = caption + "\n" + refs if platform == "dingtalk" else clean
                    payload = {"surface_v1": {"client": {"name": platform}}, "text": sent}
                    if refs == ref:
                        payload["attachments_v1"] = {"media": [{"path": image}]}
                    db.execute("INSERT INTO session_admissions VALUES(?,?,?,?)", ("owner", "room", rid, json.dumps(payload)))
                    metadata = {"submission_id": rid, "typed_ask": sent + "\n\n[Image attached at: " + image + "]"}
                    rows.append({"role": "user", "text": metadata["typed_ask"] + "\n[screenshot]\nmodel-only note",
                                 "display_metadata": metadata})
                    expected.append(clean)
            original = history_commentary.project_history_commentary
            close_display = display.watch(mirror, "dingtalk-bridge")
            try:
                restored = history_commentary.project_history_commentary(rows, home=home)
                self.assertEqual([row["text"] for row in restored], expected)
                self.assertEqual([row["display_metadata"]["typed_ask"] for row in restored], expected)
                self.assertTrue(all("model-only note" in row["text"] for row in rows))
                self.assertEqual(history_commentary.project_history_commentary(rows, home=home / "other"), rows)
                redacted = [dict(rows[0], display_content="[redacted]"), dict(rows[1], display_kind="hidden")]
                self.assertEqual(history_commentary.project_history_commentary(redacted, home=home), redacted)
            finally:
                close_display()
            self.assertIs(history_commentary.project_history_commentary, original)

    def test_busy_redirect_uses_the_authenticated_handler_even_when_a_tool_turns_it_into_steer(self):
        from agent.interrupt_control import InterruptControlMixin
        from gateway import session_busy_controls as controls
        from gateway.session_contract import SessionRef
        from persistence.core.errors import AuthorityRefusal
        from bridge.corrections import watch_redirects

        home = "/profiles/example"
        mirror = Mock(home=Path(home), binding={"session_id": "room", "principal": "owner"})
        calls = []
        mirror.reserve_correction.side_effect = lambda sid, key, body: calls.append(("reserve", body)) or [key]
        mirror.finish_correction.side_effect = lambda keys, accepted: calls.append(("finish", accepted))
        agent = InterruptControlMixin()
        agent._executing_tools = True
        # Observe the actual buffer; newer redirects can bypass the public steer method.
        append = agent._buffer_steer

        def observe(part, **flags):
            calls.append(("agent", part.text))
            return append(part, **flags)

        agent._buffer_steer = observe

        async def while_running(sid, generation, apply):
            if generation != 7:
                raise AuthorityRefusal("stale_generation")
            return apply()

        class StateMeta(dict):
            # The gateway checks for an interrupted goal in a pooled read.
            def get_many(self, keys):
                return tuple(self.get(key) for key in keys)

        store = SimpleNamespace(lineage=SimpleNamespace(tip=lambda sid: sid), state_meta=StateMeta())
        sessions = {sid: SimpleNamespace(source=None) for sid in ("room", "another-chat")}
        authority = SimpleNamespace(profile_id=home, epoch=2, authorize=Mock(),
                                    sessions=sessions, persistence=store,
                                    with_running_generation_async=while_running,
                                    steer_agent=lambda *args, client=None: (agent, False))
        connection = SimpleNamespace(authority=authority, actor=SimpleNamespace(subject="owner"),
                                     client={"name": "hermes-desktop", "kind": "desktop"})
        ref = SessionRef(home, "room")
        async def call(verb="redirect", generation=7, target=ref):
            handler = controls.handlers(connection)["session." + verb]
            return await handler(target, {"session_id": target.session_id, "execution_generation": generation,
                                          "text": "mid-turn correction"})

        original = controls.correct
        with patch.object(controls, "person_input_joined"):
            close = watch_redirects(mirror)
            try:
                result = asyncio.run(call())
                self.assertEqual(result["status"], "redirected")
                self.assertTrue(result["submission_id"])
                self.assertEqual([part.submission for part in agent._pending_steer_parts], [result["submission_id"]])
                self.assertEqual(calls, [("reserve", "mid-turn correction"), ("agent", "mid-turn correction"),
                                         ("finish", True)])
                with self.assertRaises(AuthorityRefusal):
                    asyncio.run(call(generation=6))
                self.assertEqual(calls[-2:], [("reserve", "mid-turn correction"), ("finish", False)])
                agent._executing_tools = False  # no tool or model request can accept a redirect
                self.assertEqual(asyncio.run(call())["status"], "rejected")
                self.assertEqual(calls[-1], ("finish", False))
                count = mirror.reserve_correction.call_count
                asyncio.run(call("steer"))  # also used for hidden setup notes
                asyncio.run(call(target=SessionRef(home, "another-chat")))
                connection.actor.subject = "another-owner"
                asyncio.run(call())
                connection.actor.subject = "owner"
                connection.client = {"name": "dingtalk"}
                asyncio.run(call())
                self.assertEqual(mirror.reserve_correction.call_count, count)
            finally:
                close()
        self.assertIs(controls.correct, original)

    def test_pdf_first_page_and_original_share_the_prompt_without_adding_a_vision_input(self):
        from PIL import Image
        from agent.context_references import format_reference_value
        from agent.history_commentary import _owning_home
        from gateway.session_ingress_media import admit_attachments
        from bridge import files, pdf_preview

        if not pdf_preview.renderer():
            self.skipTest("PDFKit or pdftoppm required")
        with tempfile.TemporaryDirectory() as tmp, _owning_home(Path(tmp)):
            fixture = Path(__file__).parent / "fixtures" / "two-pages.pdf"
            def fetch(mid, source, directory, i):
                return Path(shutil.copyfile(fixture, directory / "download")), "季度 报告.pdf"
            [part] = files.stage_incoming(SimpleNamespace(home=Path(tmp)), "msg:pdf", [{"kind": "file"}], fetch)
            original = Path(part["path"])
            self.assertEqual(original.read_bytes(), fixture.read_bytes())
            with Image.open(part["cover"]) as cover:
                self.assertLessEqual(max(cover.size), pdf_preview.LONG_EDGE)
                red, _, blue = cover.convert("RGB").getpixel((20, 20))
                self.assertGreater(red, blue + 60)  # Page one is red, page two is blue.
            fields = files.prompt_fields("[钉钉] 季报", [part])
            pdf_ref = "@file:" + format_reference_value(str(original))
            cover_ref = "@file:" + format_reference_value(part["cover"])
            self.assertEqual(fields, {"text": f"{pdf_ref}\n{cover_ref}\n\n[钉钉] 季报"})
            self.assertEqual(admit_attachments(fields.get("attachments")), {})

            # Ten user photos already occupy every vision slot. The cover still displays.
            photo = Path(tmp) / "photo.png"
            Image.new("RGB", (2, 2), "green").save(photo)
            photos = [{"kind": "image", "path": str(photo), "mime": "image/png"}] * 10
            mixed = files.prompt_fields("[钉钉] 混合", [*photos[:5], part, *photos[5:]])
            self.assertEqual(len(mixed["attachments"]), 10)
            self.assertEqual(mixed["text"].splitlines()[5:7], [pdf_ref, cover_ref])
            self.assertEqual(mixed["text"].count(cover_ref), 1)

    def test_incoming_files_use_the_desktop_composer_attachment_block(self):
        from bridge import files
        parts = [{"kind": "audio", "path": "/examples/sound.mp3"},
                 {"kind": "video", "path": "/examples/video.mp4"},
                 {"kind": "file", "path": "/examples/report.pdf"}]
        self.assertEqual(files.prompt_fields("[钉钉] caption", parts),
                         {"text": "@file:/examples/sound.mp3\n@file:/examples/video.mp4\n@file:/examples/report.pdf\n\n[钉钉] caption"})

    def test_file_picker_wraps_authorized_selection_and_uses_the_bound_authority(self):
        from bridge import file_hooks, files
        from gateway import session_ancillary

        ref = SimpleNamespace(session_id="room")
        connection = SimpleNamespace(authority=SimpleNamespace(profile_id="/profiles/example"),
                                     actor=SimpleNamespace(subject="owner"))
        mirror = SimpleNamespace(home=Path("/profiles/example"), binding={"session_id":"room","principal":"owner"})
        original = AsyncMock(return_value={"attached": True})
        with patch.object(session_ancillary, "attach_file", original), patch.object(files, "remember_pick") as pick:
            # An AsyncMock invents attributes on read. A plain coroutine retains real function semantics.
            async def handler(*args):
                return await original(*args)
            session_ancillary.attach_file = handler
            close = file_hooks.watch_picker(mirror)
            try:
                asyncio.run(session_ancillary.attach_file(connection, ref, {}))
                pick.assert_called_once_with(mirror, "room", {"attached": True})
                connection.actor.subject = "someone-else"
                asyncio.run(session_ancillary.attach_file(connection, ref, {}))
                connection.actor.subject = "owner"
                connection.authority.profile_id = "/profiles/other"
                asyncio.run(session_ancillary.attach_file(connection, ref, {}))
                original.side_effect = PermissionError()
                with self.assertRaises(PermissionError):
                    asyncio.run(session_ancillary.attach_file(connection, ref, {}))
                self.assertEqual(pick.call_count, 1)
            finally:
                close()
            self.assertIs(session_ancillary.attach_file, handler)

    def test_real_audio_encoder_and_robot_file_fallback(self):
        import wave
        from bridge import bot_media
        from speech.transcription.audio import _find_ffmpeg_binary
        if not _find_ffmpeg_binary():
            self.skipTest("requires the Hermes FFmpeg runtime")
        wav = io.BytesIO()
        with wave.open(wav, "wb") as stream:
            stream.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            stream.writeframes(bytes(16000))
        with patch.object(bot_media, "_upload", return_value="@example") as upload:
            part = ("audio", "tone.wav", wav.getvalue())
            key, params = bot_media.prepare_file("app-token", part)
            self.assertEqual((key, int(params["duration"])), ("sampleAudio", 1000))
            self.assertEqual(upload.call_args.args[2:5], ("voice", "voice.mp3", "audio/mpeg"))
            upload.side_effect = [bot_media.UploadRejected("provider's voice limit"), "@document"]
            key, params = bot_media.prepare_file("app-token", part)
            self.assertEqual((key, params["fileName"]), ("sampleFile", "tone.wav"))
            self.assertEqual(upload.call_args.args[-1], wav.getvalue())

    def test_native_amr_note_remains_available_with_a_playable_copy(self):
        from bridge import files
        from speech.transcription.audio import _find_ffmpeg_binary
        if not _find_ffmpeg_binary():
            self.skipTest("requires the Hermes FFmpeg runtime")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "voice.amr"
            # Synthetic AMR-NB 4.75 kbit/s frames, no recorded voice.
            original = b"#!AMR\n" + (bytes([0x04]) + bytes(12)) * 50
            path.write_bytes(original)
            playback = files.playable_voice(path)
            self.assertEqual(playback.suffix, ".mp3")
            self.assertTrue(playback.read_bytes().startswith(b"ID3"))
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(files.playable_voice(path), playback)

    def test_final_picture_survives_source_cleanup_before_delivery(self):
        from PIL import Image
        from bridge.personal import PersonalMirror

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            with closing(sqlite3.connect(home / "state.db")) as con, con:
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
        from agent.context_references import format_reference_value
        from agent.history_commentary import _owning_home
        from bridge import images
        from gateway.platforms.base import get_image_cache_dir
        from gateway.session_ingress_media import admit_attachments, restore_native_media

        with tempfile.TemporaryDirectory(prefix="bridge files ") as tmp, _owning_home(Path(tmp)):
            home = Path(tmp)
            other = get_image_cache_dir() / "download.png"
            content = b"\x89PNG\r\n\x1a\n" + b"test-data"
            other.write_bytes(content)
            with patch.object(images, "_download_one", return_value=other):
                attachments = images.stage_incoming(home, "native-id", ["test-code"], Mock(), Mock())
            fields = images.prompt_fields("[钉钉] hello", attachments)
            admitted = admit_attachments(fields["attachments"])["attachments_v1"]
            retained = str(restore_native_media(admitted["media"])[0])
            self.assertEqual(fields["text"], "@image:" + format_reference_value(retained) + "\n\n[钉钉] hello")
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
                # The gateway committed this DM before the bridge lost the ACK. Even if the
                # old submission had no cover, the renderer must not start a second turn.
                lookup = Mock(return_value=object())
                authority.persistence = SimpleNamespace(admissions=SimpleNamespace(find=lookup))
                with patch("bridge.files.prompt_fields", side_effect=AssertionError):
                    self.assertTrue(service.admit_native("msg:77", "第一条",
                                                        attachments=[{"kind":"file","path":"/fixture.pdf"}]))
                lookup.assert_called_once_with(principal_id="owner", session_id="session", request_id=request.request_id)
                live.route = "other"
                self.assertFalse(service.admit_native("msg:78", "second"))
                ctx._gateway_injection_allowed.return_value = False
                self.assertFalse(service.admit_native("msg:79", "third"))
                self.assertEqual(authority.submit.await_count, 2)
        finally:
            loop.call_soon_threadsafe(loop.stop)
            thread.join(5)
            loop.close()
