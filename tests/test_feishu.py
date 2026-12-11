import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bridge import feishu
from bridge.feishu_transport import Transport, message_parts
from bridge.personal import PersonalMirror


class FeishuBridgeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.owner = {"session_id": "session", "principal": "owner", "start_seq": 0}
        self.m = PersonalMirror(self.home, self.owner, lambda: ("session", "route"), Mock(), Mock(), Mock())
        self.m.capture = Mock()
        self.binding = {**self.owner, "app_id": "app", "bot_id": "robot", "user_id": "human", "cli": "lark",
                        "profile": "test", "chat_id": "private", "start_ms": 10_000}
        self.inject = Mock(return_value=True)

    def relay(self):
        return feishu.FeishuRelay(self.m, self.binding, self.inject)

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
