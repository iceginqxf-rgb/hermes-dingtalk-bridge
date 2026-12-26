"""Offline regression for the robot image queue, transport identity, and receipt ambiguity."""

import io
import importlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from email.message import Message
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from bridge import bot_media
from bridge.personal import PersonalMirror
from bridge.register import Bridge


class BotImages(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        with closing(sqlite3.connect(self.home / "state.db")) as src, src:
            src.execute("CREATE TABLE session_admissions(seq,admission_id,target_session_id,payload_json,principal_id)")
        self.binding = dict(start_seq=0, principal="owner", sync_images=True, session_key="local:bot",
                            staff_id="employee", robot_code="paired-robot")
        self.send = Mock(return_value=True)
        self.upload = Mock(side_effect=["@first", "@second"])
        self.inject = Mock()
        self.mirror = self.open()

    def open(self):
        return PersonalMirror(self.home, self.binding, lambda: ("room", "local:bot"),
                              self.send, self.inject, Mock(), upload_bot_image=self.upload)

    def queue(self):
        with patch.object(bot_media, "capture", return_value=(
            ["前文\n\n", 0, "\n\n", 1, "\n\n后文"], [("image/png", b"a"), ("image/jpeg", b"b")]
        )) as capture:
            for _ in range(2):
                self.mirror.queue_reply("room", "stable-turn", "MEDIA:/example.png")
            capture.assert_called_once()

    def test_restart_duplicate_and_order(self):
        self.queue()
        self.mirror = self.open()
        self.mirror.tick()
        self.mirror.tick()
        self.send.assert_called_once_with("前文\n\n![图片](@first)\n\n![图片](@second)\n\n后文")
        self.assertEqual([c.args for c in self.upload.call_args_list], [("image/png", b"a"), ("image/jpeg", b"b")])
        self.inject.assert_not_called()
        with self.mirror.db() as con:
            self.assertEqual(con.execute("SELECT kind,state,body FROM outgoing").fetchone()[:], ("bot-media","sent",""))
            self.assertEqual(con.execute("SELECT COUNT(*) FROM image_outbox").fetchone()[0], 0)

    def test_retry_before_send_but_never_replay_an_uncertain_post(self):
        self.queue()
        self.upload.side_effect = [OSError(), "@one", "@two"]
        self.send.return_value = False
        self.mirror.tick()
        self.send.assert_not_called()
        with self.mirror.db() as con:
            self.assertEqual(con.execute("SELECT state,attempts FROM outgoing").fetchone()[:], ("ready",1))
            con.execute("UPDATE outgoing SET next_try=0")
        self.mirror = self.open()
        self.mirror.tick()
        self.mirror.tick()
        self.send.assert_called_once()
        with self.mirror.db() as con:
            self.assertEqual(con.execute("SELECT state FROM outgoing").fetchone()[0], "bot-unknown")
            self.assertEqual(con.execute("SELECT COUNT(*) FROM image_outbox").fetchone()[0], 2)

    def test_failed_upload_leaves_evidence_and_later_text_can_pass(self):
        self.queue()
        self.mirror.queue_reply("room", "next", "next reply")
        self.upload.side_effect = OSError("blocked")
        for _ in range(4):
            with self.mirror.db() as con:
                con.execute("UPDATE outgoing SET next_try=0")
            self.mirror.tick()
        self.mirror.tick()
        self.send.assert_called_once_with("next reply")
        with self.mirror.db() as con:
            self.assertEqual(con.execute("SELECT state,attempts FROM outgoing ORDER BY seq LIMIT 1").fetchone()[:],
                             ("media-unavailable",4))

    def test_multipart_and_inline_url_use_separate_authentication(self):
        headers = Message()
        headers["Content-Type"] = "image/png"
        head = MagicMock(status=200, headers=headers)
        head.__enter__.return_value = head
        opener = Mock()
        opener.open.side_effect = [io.BytesIO(b'{"errcode":0,"media_id":"@example"}'), head]
        with patch("bridge.bot_media.urllib.request.build_opener", return_value=opener), \
             patch.object(bot_media, "_image_size", return_value=(10, 20)):
            src = bot_media.upload("test-app-token", "image/png", b"fixture")
        self.assertEqual(src, "https://static.dingtalk.com/media/example_10_20.png")
        upload, read = [call.args[0] for call in opener.open.call_args_list]
        self.assertIn("type=image", upload.full_url)
        self.assertIn(b'name="media"; filename="image.png"', upload.data)
        self.assertIn(b"fixture", upload.data)
        self.assertEqual((read.method, read.full_url, read.header_items()), ("HEAD", src, []))
        opener.open.side_effect = OSError()
        with patch.object(bot_media, "_image_size", return_value=(10, 20)):
            self.assertEqual(bot_media._inline_source(opener, "@example", "image/png", b"fixture"), "@example")

    def test_post_is_one_robot_message_to_the_paired_recipient(self):
        service = Bridge(Mock(), self.home)
        service.personal = self.mirror
        service.token = Mock(return_value="fixture-robot-token")
        robot = importlib.import_module("bridge.register")
        photo = "before\n\n![图片](@example)\n\nafter"
        for body, key, params in [
            ("收到", "sampleText", {"content": "收到"}),
            ("OK", "sampleText", {"content": "OK"}),
            (photo, "sampleMarkdown", {"title": "before", "text": photo}),
        ]:
            with self.subTest(body=body), patch.object(robot, "_post", return_value={"processQueryKey":"accepted"}) as post:
                self.assertTrue(service.send_bot(body))
                post.assert_called_once()
                url, payload, headers = post.call_args.args
                self.assertTrue(url.endswith("/robot/oToMessages/batchSend"))
                self.assertEqual((payload["userIds"], payload["robotCode"], payload["msgKey"]),
                                 (["employee"], "paired-robot", key))
                self.assertEqual(json.loads(payload["msgParam"]), params)
                self.assertEqual(headers, {"x-acs-dingtalk-access-token": "fixture-robot-token"})
