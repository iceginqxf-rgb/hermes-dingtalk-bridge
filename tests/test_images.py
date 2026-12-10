"""Exercise both image transports, including receipt-before/after-callback and restart."""

import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from bridge import images
from bridge.register import Bridge
from bridge.personal import PersonalMirror


class ImageTraffic(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.source = sqlite3.connect(self.home / "state.db")
        self.addCleanup(self.source.close)
        self.source.execute("CREATE TABLE session_admissions(seq INTEGER PRIMARY KEY, admission_id, "
                            "target_session_id, payload_json, principal_id)")
        self.binding = dict(start_seq=0, principal="owner", chat_id="dm", profile="bound", bot_id="bot",
                            staff_id="staff", sender_id="sender", robot_code="robot", corp_id="org", sync_images=True)
        self.inject = Mock(return_value=True)
        self.resolve = Mock(return_value=[{"path":"staged.png", "mime":"image/png"}])
        self.mirror = self.open()

    def open(self):
        return PersonalMirror(self.home, self.binding, lambda: ("room","route"), Mock(return_value=True),
                              self.inject, Mock(), prepare_images=self.resolve)

    def add(self, text, count=2):
        payload = {"text":text, "surface_v1":{"client":{"kind":"desktop"}},
                   "attachments_v1":{"media":[{"opaque":i} for i in range(count)], "media_types":["image/png"]*count}}
        self.source.execute("INSERT INTO session_admissions VALUES (1,'unique','room',?,'owner')", (json.dumps(payload),))
        self.source.commit()

    def test_caption_and_images_share_a_receipt_and_survive_restart(self):
        caption = "hello ![literal](./some-other-file)"
        self.add(caption)
        with patch.object(images, "read_outgoing", return_value=[("image/png", b"first"),("image/jpeg", b"second")]):
            with self.mirror.db() as con:
                self.mirror.capture("room", con)
        self.mirror = self.open()
        calls = []
        def dws(args, body=None, *, cwd=None):
            calls.append(args)
            if body is not None:
                self.assertEqual(sorted(p.read_bytes() for p in Path(cwd).iterdir()), [b"first", b"second"])
                self.assertIn("![图片](./image-1.png)", body)
                self.assertIn("![图片](./image-2.jpg)", body)
                self.assertNotIn("![literal](", body)
                self.assertIn("--as", args)
                self.assertEqual(args[args.index("--as") + 1], "user")
                for mid in ("mirror-echo", "human"):
                    self.assertEqual(self.mirror.callback(mid, "", ["opaque-image"]), "personal-mirror-awaiting-receipt")
                return {"ok":True,"sendReceipt":{"openTaskId":"task"}}
            return {"readyForMessageActions":True,"messageRef":{"openConversationId":"dm","openMessageId":"mirror-echo"}}
        self.mirror.dws = dws
        self.mirror.tick()
        self.mirror.tick()
        self.mirror = self.open()
        self.assertEqual(self.mirror.callback("mirror-echo", "", ["expired-url"]), "personal-mirror-confirmed")
        self.resolve.assert_called_once_with("human", ["opaque-image"])
        self.inject.assert_called_once_with("human", "", attachments=self.resolve.return_value)
        self.assertEqual(len(calls), 2)
        with self.mirror.db() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM image_outbox").fetchone()[0], 0)
            self.assertEqual(con.execute("SELECT images FROM deferred WHERE message_id='human'").fetchone()[0], None)

    def test_image_only_and_ten_images_keep_order_and_a_single_user_turn(self):
        self.add("", count=10)
        with patch.object(images, "read_outgoing", return_value=[("image/png",bytes([i])) for i in range(10)]):
            with self.mirror.db() as con:
                self.mirror.capture("room",con)
                rows = con.execute("SELECT seq,kind,body FROM outgoing ORDER BY seq").fetchall()
                self.assertEqual([(x["kind"],x["body"]) for x in rows], [("user",""),("user","")])
                self.assertEqual([tuple(x) for x in con.execute("SELECT seq,COUNT(*) FROM image_outbox GROUP BY seq")],
                                 [(rows[0]["seq"],9), (rows[1]["seq"],1)])

    def test_expired_source_waits_for_recovery_without_a_text_only_submission(self):
        self.mirror.callback("native", "caption", ["unavailable"])
        self.resolve.side_effect = ValueError("temporarily unavailable")
        self.mirror.settle_callbacks()
        self.inject.assert_not_called()
        with self.mirror.db() as con:
            self.assertEqual(con.execute("SELECT delivered,image_error FROM deferred").fetchone()[:], (0, "ValueError"))
            con.execute("UPDATE deferred SET retry_at=0")
        self.mirror = self.open()
        self.resolve.side_effect = None
        self.mirror.settle_callbacks()
        self.inject.assert_called_once_with("native", "caption", attachments=self.resolve.return_value)

    def test_actual_hook_handles_picture_and_rich_text_after_pairing_only(self):
        service = Bridge(Mock(),self.home)
        service.personal = self.mirror
        def dispatch(mid, wire, *, kind="photo", texts="", urls=(), types=(), rich=None, user="sender"):
            event = SimpleNamespace(text=texts, message_id=mid, message_type=kind, media_types=types, media_urls=urls,
                                    source=SimpleNamespace(platform="dingtalk",chat_type="dm",user_id=user,
                                                           user_id_alt="staff",chat_id="dm"),
                                    raw_message=SimpleNamespace(message_type=wire, robot_code="robot",
                                                                sender_staff_id="staff",rich_text_content=rich))
            return asyncio.run(service.on_dispatch(event))
        self.assertIsNone(dispatch("foreign","picture",urls=["code"],types=["image"],user="other"))
        self.assertIsNone(dispatch("file","file",kind="document",urls=["code"],types=["application/pdf"]))
        self.assertEqual(dispatch("first","picture",urls=["code"],types=["image"])["action"], "skip")
        rich = SimpleNamespace(rich_text_list=[{"text":"hello"},{"type":"picture","pictureDownloadCode":"other"}])
        self.assertEqual(dispatch("second","richText",texts="hello",rich=rich)["action"], "skip")
        self.mirror.settle_callbacks()
        self.assertEqual([c.args for c in self.resolve.call_args_list], [("first",["code"]),("second",["other"])])
        self.binding["sync_images"] = False
        self.assertIsNone(dispatch("disabled","picture",urls=["code"],types=["image"]))

    def test_missing_bytes_are_recorded_without_delivering_caption_alone(self):
        self.add("caption" * 800)
        with patch.object(images, "read_outgoing", side_effect=FileNotFoundError):
            with self.mirror.db() as con:
                self.mirror.capture("room",con)
                self.assertEqual([r[0] for r in con.execute("SELECT state FROM outgoing")], ["media-unavailable"])

    def test_dws_original_image_and_rich_text_manifest(self):
        def ref(resource_id, **fields):
            return dict(resourceId=resource_id, resourceIdType="mediaId", **fields)
        picture = {"messageType":"image", "resourceRefs":[ref("original", contentType="image"), ref("preview")]}
        rich = {"messageType":"richText", "resourceRefs":[ref("one"), ref("two")]}
        self.assertEqual(images._resource_ids(picture), ["original"])
        self.assertEqual(images._resource_ids(rich), ["one", "two"])
        self.assertEqual(images._resource_ids({"content":'{"mediaId":"typed-by-user"}'}), [])

    def test_incomplete_rich_callback_requests_the_full_manifest(self):
        raw = SimpleNamespace(message_type="richText", rich_text=[
            {"type":"picture", "downloadCode":"first"}, {"type":"picture"}, {"text":"caption"}])
        event = SimpleNamespace(raw_message=raw, message_type="photo", media_urls=["one"], media_types=["image"])
        self.assertEqual(images.incoming_sources(event), [""])
