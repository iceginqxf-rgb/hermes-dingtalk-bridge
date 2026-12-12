import asyncio
import io
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from bridge import feishu
from bridge.feishu_transport import Transport, enroll, message_parts
from bridge.personal import PersonalMirror


class FeishuBridgeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.owner = {"session_id": "session", "session_key": "route", "principal": "owner", "start_seq": 0}
        self.m = PersonalMirror(self.home, self.owner, lambda: ("session", "route"), Mock(), Mock(), Mock())
        self.m.capture = Mock()
        self.binding = {**self.owner, "app_id": "app", "bot_id": "robot", "user_id": "human", "cli": "lark",
                        "profile": "test", "chat_id": "private", "start_ms": 10_000}
        self.inject = Mock(return_value=True)

    def relay(self):
        return feishu.FeishuRelay(self.m, self.binding, self.inject)

    def test_enroll_requires_both_user_send_scopes_before_binding_a_chat(self):
        for granted, missing in [("im:message:readonly im:message.send_as_user", "im:message"),
                                 (["im:message"], "im:message.send_as_user")]:
            state = {"brand": "feishu", "identities": {"user": {"available": True, "scope": granted},
                                                       "bot": {"available": True}}}
            with self.subTest(granted=granted), patch.object(Transport, "call", side_effect=[{"workspace": "local"}, state]), \
                 patch.object(Transport, "api") as api:
                with self.assertRaises(ValueError) as raised:
                    enroll(self.home, "local")
                self.assertIn(missing + "。", str(raised.exception))
                api.assert_not_called()

    def test_feishu_cli_migration_preserves_verified_owner_and_start_time(self):
        from bridge import pairing
        from setup_bridge import main
        from contextlib import redirect_stdout

        root = self.m.root
        (self.home / "config.yaml").touch()
        (self.home / "state.db").touch()
        pairing.write_private(root / "personal.json", dict(self.owner, binding_version=1))
        path = root / "feishu.json"
        state = {"appId": "app", "brand": "feishu", "identities": {
            "user": {"available": True, "openId": "human", "scope": "im:message im:message.send_as_user"},
            "bot": {"available": True}}}
        chats = {"p2p_chats": [{"chat_id": "private", "chatter_id1": "human", "chatter_id2": "robot"}]}

        def switch(*args, code=0):
            out = io.StringIO()
            with patch("shutil.which", return_value="lark"), patch.object(pairing, "profile_setting", return_value="app"), \
                    patch.object(Transport, "call", side_effect=[{"workspace": "local"}, state]), \
                    patch.object(Transport, "api", side_effect=[{"open_id": "robot"}, chats]), \
                    patch("sys.stderr", out), redirect_stdout(out):
                self.assertEqual(main(["--home", str(self.home), "feishu", "--profile", "test", *args]), code)
                self.assertEqual(main(["--home", str(self.home), "status"]), 0)
            return out.getvalue()

        self.assertIn("飞书接入 Lark CLI", switch())
        original = pairing.read_json(path)
        self.assertIn("飞书接入 Hermes 适配器", switch("--use-hermes-adapter"))
        self.assertIn("飞书接入 Hermes 适配器", switch())
        before = path.read_bytes()
        with patch.dict(state, appId="unrelated"):
            switch("--use-cli", code=1)
        self.assertEqual(before, path.read_bytes())
        self.assertIn("飞书接入 Lark CLI", switch("--use-cli"))
        self.assertEqual(original, pairing.read_json(path))

    def test_native_adapter_claims_each_paired_dm_once_before_batching(self):
        self.binding["ingress"] = "hermes"
        relay = self.relay()
        original = AsyncMock()
        adapter = SimpleNamespace(_app_id="app", _process_inbound_message=original)
        wrong = SimpleNamespace(_app_id="other", _process_inbound_message=original)
        relay.use_adapter(wrong)
        self.assertIs(wrong._process_inbound_message, original)
        relay.use_adapter(adapter)

        def deliver(mid="om_one", uid="human", chat="private", kind="p2p", created=10001, bot=False):
            asyncio.run(adapter._process_inbound_message(
                message_id=mid, message=SimpleNamespace(chat_id=chat, create_time=str(created)),
                sender_id=SimpleNamespace(open_id=uid), chat_type=kind, is_bot=bot, data=None))

        deliver()
        deliver()
        deliver("om_two")
        original.assert_not_awaited()
        for override in ({"uid": "other"}, {"chat": "other"}, {"kind": "group"}, {"bot": True},
                         {"created": 1}, {"mid": None}):
            deliver(**override)
        self.assertEqual(original.await_count, 6)
        with self.m.db() as db:
            self.assertEqual([r[0] for r in db.execute("SELECT mid FROM feishu_in ORDER BY rowid")],
                             ["om_one", "om_two"])
        relay.use_adapter(None)
        self.assertIs(adapter._process_inbound_message, original)
        relay.use_adapter(adapter)
        relay.close()
        self.assertIs(adapter._process_inbound_message, original)

    def test_native_adapter_mode_keeps_history_recovery_without_starting_a_second_socket(self):
        self.binding["ingress"] = "hermes"
        relay = self.relay()
        with patch.object(relay.transport, "verify_account"), patch.object(relay, "listen") as listen, \
             patch.object(relay.reactions, "run"), patch.object(relay, "catch_up", side_effect=relay.stop.set) as recover, \
             patch.object(relay, "send_one", return_value=True), patch.object(relay, "accept_one"):
            relay.run()
        recover.assert_called_once()
        listen.assert_not_called()

    def test_live_subscription_reconnects_after_clean_eof(self):
        relay = self.relay()
        event = {"sender_type": "user", "message_id": "om_after_reconnect", "create_time": "1700000000000",
                 "chat_id": "private", "sender_id": "human", "chat_type": "p2p"}
        first = Mock(stdin=io.StringIO(), stdout=io.StringIO(), returncode=0)
        second = Mock(stdin=io.StringIO(), stdout=io.StringIO(json.dumps(event) + "\n"), returncode=0)
        remember = relay.remember

        def received(*args):
            remember(*args)
            relay.stop.set()

        with patch.object(feishu.subprocess, "Popen", side_effect=[first, second]) as launch, \
             patch.object(feishu.os, "killpg") as kill_group, \
             patch.object(relay.stop, "wait", return_value=False), \
             patch.object(relay, "remember", side_effect=received):
            relay.listen()

        self.assertEqual(launch.call_count, 2)
        for call in launch.call_args_list:
            self.assertNotIn("--timeout", call.args[0])
            self.assertEqual(call.kwargs["stdin"], feishu.subprocess.PIPE)
        kill_group.assert_not_called()
        self.assertTrue(first.stdin.closed)
        self.assertTrue(second.stdin.closed)
        with self.m.db() as db:
            self.assertEqual(tuple(db.execute("SELECT mid, state FROM feishu_in").fetchone()),
                             ("om_after_reconnect", "pending"))

    def test_group_can_exit_between_poll_and_signal_on_macos(self):
        proc = Mock()
        proc.poll.side_effect = [None, 0]
        with patch.object(feishu.os, "killpg", side_effect=PermissionError) as kill_group:
            feishu.stop_consumer(proc)
        kill_group.assert_called_once_with(proc.pid, feishu.signal.SIGTERM)
        proc.send_signal.assert_not_called()

    def test_start_cursor_and_projection_include_only_new_committed_sources(self):
        with self.m.db() as db:
            self.m._queue_user_text(db, "old", "old")
        r = self.relay()
        with self.m.db() as db:
            self.m._queue_user_text(db, "desk", "first")
            self.m.queue_image_bytes(db, "mobile", "caption", [("image/png", b"image")])
            self.m._queue_user_text(db, "feishu/in/msg", "native")
            self.m._queue_user_text(db, "correction", "changed", state="awaiting-correction")
            self.m._queue_user_text(db, "later", "last")
            r.project(db)
            self.assertEqual([(v["role"], v["kind"]) for v in db.execute("SELECT * FROM feishu_out ORDER BY seq")],
                             [("user", "text"), ("user", "post")])
            self.assertEqual(db.execute("SELECT data FROM feishu_media").fetchone()[0], b"image")
            db.execute("DELETE FROM image_outbox")
            db.execute("UPDATE outgoing SET state='ready' WHERE local_key LIKE 'correction/%'")
            r.project(db)
            r.project(db)
            self.assertEqual([v[0] for v in db.execute("SELECT body FROM feishu_out WHERE kind='text' ORDER BY seq")],
                             ["first","changed","last"])
        with self.assertRaises(ValueError):
            feishu.FeishuRelay(self.m, {**self.binding, "chat_id":"other"}, self.inject)

    def test_native_sources_do_not_echo_and_media_are_not_duplicated(self):
        r = self.relay()
        part = {"kind":"file", "path":"/paired-only/note.txt", "mime":"text/plain"}
        with patch.object(feishu.files, "snapshot", return_value=b"note"):
            for _ in range(2):
                r.peer("feishu","om_a","caption",[part])
                r.peer("dingtalk","ding_a","caption",[part])
        with self.m.db() as db:
            r.project(db)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM outgoing").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM feishu_out").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT data FROM feishu_media").fetchone()[0], b"note")
            self.assertEqual(db.execute("SELECT data FROM file_outbox").fetchone()[0], b"note")

    def test_receipt_before_admission_handles_delayed_and_identical_native_text(self):
        r = self.relay()
        def event(mid):
            r.remember(mid, time.time()*1000, "private", "human")
            return {"message_id":mid,"chat_id":"private","sender":{"id":"human","sender_type":"user"},
                    "msg_type":"text","body":{"content":'{"text":"same"}'}}
        r.remember("om_wrong", 1, "private", "human")
        r.remember("om_missing_time", None, "private", "human")
        r.remember("om_other", time.time()*1000, "wrong", "human")
        with self.m.db() as db:
            feishu.enqueue(db,"src","user","text","same")
            db.execute("UPDATE feishu_out SET state='sending', first_try=?", (time.time(),))
        event("om_echo")
        self.assertFalse(r.accept_one())
        r.transport.send = Mock(return_value={"chat_id":"private","message_id":"om_echo"})
        self.assertTrue(r.send_one())
        r.transport.get_message = Mock(return_value=event("om_native"))
        self.assertTrue(r.accept_one())
        event("om_native")
        self.assertFalse(r.accept_one())
        self.inject.assert_called_once_with("om_native", "same", platform="feishu", attachments=[])
        with self.m.db() as db:
            self.assertEqual(dict(db.execute("SELECT mid,state FROM feishu_in")), {"om_echo":"echo","om_native":"admitted"})
            self.assertEqual([tuple(row) for row in db.execute("SELECT mid,source_id FROM feishu_thinking")],
                             [("om_native", '["plugin","dingtalk-bridge","route","feishu","om_native"]')])

    def test_thinking_waits_for_the_matching_turn_to_start(self):
        relay = self.relay()
        src = sqlite3.connect(self.home / "state.db")
        self.addCleanup(src.close)
        src.execute("CREATE TABLE session_admissions(admission_id,request_id,target_session_id,principal_id,status,outcome)")
        source = relay.reactions.native("feishu", "om_test")
        for sid, principal, status in (("elsewhere", "owner", "started"), ("session", "wrong", "started"),
                                       ("session", "owner", "queued")):
            src.execute("INSERT INTO session_admissions VALUES (?,?,?,?,?,NULL)", ("admit", source[1], sid, principal, status))
        src.commit()
        with self.m.db() as db:
            relay.reactions.record(db, source, "om_test")
        relay.transport.thinking = Mock(return_value={"reaction_id": "reaction", "operator": {"operator_type": "app"},
                                                      "reaction_type": {"emoji_type": "THINKING"}})
        self.assertTrue(relay.reactions.step())
        relay.transport.thinking.assert_not_called()
        src.execute("UPDATE session_admissions SET status='started' WHERE status='queued'")
        src.commit()
        with self.m.db() as db:
            db.execute("UPDATE feishu_thinking SET next_try=0")
        self.assertTrue(relay.reactions.step())
        relay.transport.thinking.assert_called_once_with("om_test")
        self.assertFalse(self.relay().reactions.step())
        with self.m.db() as db:
            self.assertEqual(tuple(db.execute("SELECT state,reaction_id FROM feishu_thinking").fetchone()),
                             ("sent", "reaction"))

    def test_mirrored_reactions_apply_only_to_the_first_human_bubble(self):
        relay = self.relay()
        relay.peer("dingtalk", "with/a/slash", "x" * 4000, [])
        with self.m.db() as db:
            feishu.put_text(db, "session/admit/0", "user", "desktop")
            feishu.put_text(db, "session/correction/change/0", "user", "redirect")
            feishu.put_text(db, "session/assistant/0", "bot", "done")
        mids = ["om_part1", "om_part2", "om_desktop", "om_redirect", "om_bot"]
        relay.transport.send = Mock(side_effect=[{"chat_id": "private", "message_id": mid} for mid in mids])
        for mid in mids:
            self.assertTrue(relay.send_one())
        with self.m.db() as db:
            rows = [tuple(row) for row in db.execute("SELECT origin,source_id,mid FROM feishu_thinking ORDER BY rowid")]
            self.assertEqual(rows, [("request", '["plugin","dingtalk-bridge","route","with/a/slash"]', "om_part1"),
                                    ("admission", "admit", "om_desktop"), ("redirect", "change", "om_redirect")])

    def test_optional_reaction_failure_does_not_redeliver_a_message(self):
        relay = self.relay()
        with self.m.db() as db:
            feishu.put_text(db, "session/correction/change/0", "user", "redirect")
        relay.transport.send = Mock(return_value={"chat_id": "private", "message_id": "om_redirect"})
        self.assertTrue(relay.send_one())
        relay.transport.thinking = Mock(side_effect=feishu.ApiError(99991672))
        self.assertTrue(relay.reactions.step())
        restarted = self.relay()
        self.assertFalse(restarted.send_one())
        self.assertFalse(restarted.reactions.step())
        self.inject.assert_not_called()
        with self.m.db() as db:
            self.assertEqual(db.execute("SELECT state FROM feishu_thinking").fetchone()[0], "unconfirmed")
            self.assertEqual(db.execute("SELECT state FROM feishu_out").fetchone()[0], "sent")

    def test_reaction_uses_bot_identity_and_original_message(self):
        transport = Transport(self.binding)
        transport.call = Mock()
        transport.thinking("om_original")
        args, kwargs = transport.call.call_args
        self.assertEqual(args[0], ["api", "POST", "/open-apis/im/v1/messages/om_original/reactions", "--as", "bot",
                                   "--data", "-"])
        self.assertEqual(json.loads(kwargs["body"]), {"reaction_type": {"emoji_type": "THINKING"}})
        with self.assertRaises(ValueError):
            transport.thinking("om_invalid/path")

    def test_rich_input_never_fetches_arbitrary_resource_urls(self):
        data={"zh_cn":{"title":"caption","content":[[{"tag":"text","text":"part"},{"tag":"img","image_key":"img_v3_x"}]]}}
        text,parts=message_parts({"msg_type":"post","body":{"content":json.dumps(data)}})
        self.assertEqual(text,"caption\npart")
        self.assertEqual(parts,[{"key":"img_v3_x","kind":"image","name":"photo"}])
        with self.assertRaises(ValueError):
            message_parts({"msg_type":"image","body":{"content":'{"image_key":"file:///private/file"}'}})

    def test_restarts_keep_receipts_and_sent_bytes_are_released(self):
        r=self.relay()
        with self.m.db() as db:
            feishu.enqueue(db,"media","bot","file","",[("sample.pdf","",b"pdf")])
        r.transport.send=Mock(return_value={"chat_id":"private","message_id":"om_file"})
        self.assertTrue(r.send_one())
        r=self.relay()
        self.assertFalse(r.send_one())
        with self.m.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM feishu_media").fetchone()[0],0)
            self.assertEqual(tuple(db.execute("SELECT state,remote_id FROM feishu_out").fetchone()),("sent","om_file"))

    def test_enrolled_local_cli_workspace_from_gateway(self):
        with patch.dict(os.environ, {"HERMES_HOME": "/gateway", "HERMES_QUIET": "1",
                                    "HERMES_SESSION_KEY": "session", "LARKSUITE_CLI_STRICT_MODE": "example"}):
            transport = Transport({**self.binding, "workspace": "local"})
            self.assertFalse(any(k.startswith("HERMES_") for k in transport.env))
            self.assertEqual(transport.env["LARKSUITE_CLI_STRICT_MODE"], "example")

    def test_audio_video_file_fallback_has_one_bubble_but_explicit_caption_survives(self):
        relay = self.relay()
        part = {"kind": "file", "path": "/paired/clip.mp4", "mime": "video/mp4"}
        caption = "[文件] clip.mp4"
        with patch.object(feishu.files, "snapshot", return_value=b"video"):
            relay.peer("dingtalk", "video", caption, [{**part, "implicit_caption": caption}])
            relay.peer("dingtalk", "with-caption", caption, [part])
        with self.m.db() as db:
            rows = [tuple(row) for row in db.execute("SELECT kind,body FROM feishu_out ORDER BY seq")]
        self.assertEqual(rows, [("video", ""), ("video", ""), ("text", caption)])

    def test_later_inputs_continue_after_an_expired_uncertain_send(self):
        relay = self.relay()
        now = time.time()
        with self.m.db() as db:
            feishu.enqueue(db, "ambiguous", "user", "text", "one")
            db.execute("UPDATE feishu_out SET state='uncertain',first_try=?", (now - 5000,))
        relay.remember("om_hold", (now-5000)*1000, "private", "human")
        relay.remember("om_new", now*1000, "private", "human")
        relay.transport.get_message = Mock(return_value={"chat_id": "private", "sender": {"id": "human",
            "sender_type": "user"}, "msg_type": "text", "body": {"content": '{"text":"new"}'}})
        self.assertTrue(relay.accept_one())
        self.inject.assert_called_once_with("om_new", "new", platform="feishu", attachments=[])
