"""No live account, event bus or Hermes gateway required."""

import importlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from bridge import dws_transport as wire, pairing
from bridge.dws_inbox import DwsInbox
from bridge.personal import PersonalMirror
from bridge.register import Bridge
from setup_bridge import dingtalk_mode


class DwsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.epoch = int(time.time()) - 6
        self.b = dict(binding_version=1, start_seq=1, chat_id="chat", staff_id="staff",
                      bot_id="peer", robot_code="app", profile="bound", corp_id="org",
                      dws_bin="/fixture/dws", sync_files=True, sync_images=True,
                      dws_ingress={"open_id": "me", "start_sec": self.epoch, "app_id": "app"})
        self.m = PersonalMirror(self.home, self.b, Mock(), Mock(), Mock(return_value=True), Mock())
        self.robot = Mock()
        self.inbox = DwsInbox(self.m, self.robot)
        self.msg = dict(openConversationId="chat", senderOpenDingTalkId="me", openMessageId="m",
                        createTime=self.epoch + 1, text="original", messageType="text")
        self.hint = dict(message_id="m", conversation_id="chat", sender_open_dingtalk_id="me", content="other")
        self.page = dict(complete=True, messages=[dict(messageId="m", conversationId="chat", senderId="me")])
        self.m.dws = Mock(side_effect=self.lookup)

    def lookup(self, args):
        if args[1] == "+chat-messages":
            return self.page
        return {"result": {"messages": [self.msg]}}

    def test_subscription_has_no_other_dm_or_global_side_effect(self):
        args = wire.subscribe("dws", self.b)
        self.assertEqual(args[:6], ["dws", "--profile", "bound", "event", "consume", wire.EVENT])
        self.assertIn("--flatten", args)
        self.assertEqual(args[args.index("--open-dingtalk-id")+1], "peer")

    def test_cli_receivers_do_not_require_hermes_platform_adapters(self):
        # A CLI-only gateway can accept attachments without a native IM adapter.
        service = Bridge(object(), self.home)
        service.in_gateway = True
        service.personal = self.m
        service.robot = self.robot
        service.personal.binding["sync_files"] = True
        service.personal.feishu = Mock(native_ingress=False)
        service.gateway = Mock()
        service.refresh_stream()
        service.gateway._adapters_for_profile.assert_not_called()
        service.personal.feishu.use_adapter.assert_not_called()

    def test_hint_then_history_and_restart_are_one_turn(self):
        self.assertTrue(self.inbox.event(self.hint))
        self.assertFalse(self.inbox.event(self.hint))
        self.assertTrue(self.inbox.step())
        self.m.settle_callbacks()
        other = DwsInbox(self.m, self.robot)
        other.catch_up()
        self.assertFalse(other.step())
        self.m.settle_callbacks()
        self.m.inject.assert_called_once_with("m", "original")

    def test_missed_event_and_partial_history_do_not_skip_the_gap(self):
        self.page["hasMore"] = True
        with self.assertRaises(ValueError):
            self.inbox.catch_up()
        with self.m.db() as con:
            self.assertEqual(con.execute("SELECT cursor FROM dws_meta").fetchone()[0], self.epoch)
        self.page["hasMore"] = False
        self.inbox.catch_up()
        self.assertFalse(self.inbox.event(self.hint))
        self.inbox.step()
        self.m.settle_callbacks()
        self.m.inject.assert_called_once()

    def test_wrong_dm_bot_and_old_authoritative_rows_cannot_inject(self):
        self.assertFalse(self.inbox.event(dict(self.hint, conversation_id="elsewhere")))
        self.assertFalse(self.inbox.event(dict(self.hint, sender_open_dingtalk_id="peer")))
        for i, override in enumerate([{"openConversationId": "other"}, {"senderOpenDingTalkId": "peer"},
                                      {"createTime": self.epoch-1}]):
            mid = f"id{i}"
            with patch.dict(self.msg, dict(override, openMessageId=mid)):
                self.inbox.event(dict(self.hint, message_id=mid))
                self.inbox.step()
        self.m.settle_callbacks()
        self.m.inject.assert_not_called()
        self.assertFalse(self.inbox.react.is_set())

    def test_receipt_before_or_after_a_dws_hint_never_echoes(self):
        with self.m.db() as con:
            con.execute("INSERT INTO outgoing(local_key,kind,body,state) VALUES('a','user','original','sending')")
        self.inbox.event(self.hint)
        self.inbox.step()
        self.m.settle_callbacks()
        self.m.inject.assert_not_called()
        with self.m.db() as con:
            con.execute("UPDATE outgoing SET remote_id='m',state='sent'")
            con.execute("INSERT INTO outgoing(local_key,kind,body,state,remote_id) VALUES('b','user','','sent','n')")
        self.msg["openMessageId"] = "n"
        self.inbox.event(dict(self.hint, message_id="n"))
        self.inbox.step()
        self.m.settle_callbacks()
        self.m.inject.assert_not_called()
        self.msg["openMessageId"] = "different"
        self.inbox.event(dict(self.hint, message_id="different"))
        self.inbox.step()
        self.m.settle_callbacks()
        self.m.inject.assert_called_once_with("different", "original")

    def test_reaction_failure_or_lookup_retry_never_replays(self):
        self.inbox.event(self.hint)
        with patch.object(self.m, "dws", return_value={}):
            self.inbox.step()
        with self.m.db() as con:
            con.execute("UPDATE dws_in SET retry_at=0")
        self.inbox.step()
        def failed(*args):
            self.inbox.close()
            raise RuntimeError
        self.robot.thinking.side_effect = failed
        self.inbox.reactions()
        self.m.settle_callbacks()
        self.m.inject.assert_called_once()
        self.robot.thinking.assert_called_once_with("app", "chat", "m")
        self.assertFalse(self.inbox.step())

    def test_rich_and_typed_media_keep_caption_only(self):
        photo = dict(resourceId="one", resourceIdType="mediaId")
        text = "caption [图片消息](mediaId=one)"
        self.assertEqual(wire.parts(dict(messageType="text", text=text)), (text, []))
        with self.assertRaises(ValueError):
            wire.parts(dict(messageType="richText", text=text))
        caption, sources = wire.parts(dict(messageType="richText", text=text, resourceRefs=[photo]))
        self.assertEqual((caption, [s["kind"] for s in sources]), ("caption", ["image"]))
        _, sources = wire.parts(dict(messageType="image", resourceRefs=[dict(photo, contentType="image"),
                                                                       dict(photo, resourceId="alias")]))
        self.assertEqual(len(sources), 1)
        self.msg.update(messageType="file", resourceRefs=[dict(resourceIdType="fileId", resourceId="real",
                                                               contentType="file", name="../ok.pdf")])
        self.inbox.event(self.hint)
        self.inbox.step()
        with self.m.db() as con:
            body, raw = con.execute("SELECT body,images FROM deferred").fetchone()
        self.assertEqual((body, json.loads(raw)[0]["name"]), ("", "ok.pdf"))

    def test_robot_uses_scoped_env_and_stdin_and_no_direct_app_http(self):
        service = Bridge(Mock(), self.home)
        service.personal = self.m
        service.robot = wire.Robot("dws", lambda: ("app", "secret"))
        with patch.dict(os.environ, {"HERMES_TEST": "omit", "DWS_CLIENT_SECRET": "wrong"}), \
                patch.object(importlib.import_module("bridge.register"), "_post", side_effect=AssertionError), \
                patch.object(wire.subprocess, "run", return_value=Mock(returncode=0, stdout='{"processQueryKey":"id"}')) as run:
            self.assertTrue(service.send_bot("OK"))
            args = run.call_args.args[0]
            kwargs = run.call_args.kwargs
            self.assertEqual(args[:4], ["dws", "api", "POST", wire.SEND])
            self.assertNotIn("secret", args)
            self.assertNotIn("HERMES_TEST", kwargs["env"])
            self.assertNotIn("DWS_CLIENT_SECRET", wire.user_env())
            self.assertEqual(kwargs["env"]["DWS_CLIENT_SECRET"], "secret")
            self.assertEqual(json.loads(kwargs["input"])["userIds"], ["staff"])

    def test_enrollment_rechecks_owner_and_keeps_epoch(self):
        path = self.m.root / "personal.json"
        pairing.write_private(path, self.b)
        owner = {"orgEmployeeModel": dict(corpId="org", userId="staff", openDingTalkId="me")}
        info = dict(result={"conversationInfo": {"singleChat": True, "openConversationId": "chat"}})
        with patch("setup_bridge.dws_path", return_value=self.b["dws_bin"]), \
                patch("setup_bridge.pairing.profile_setting", return_value="app"), \
                patch("setup_bridge.query", side_effect=[{"result":[owner]}, info, self.page, {"result":[]}]):
            dingtalk_mode(self.home, "cli")
            with self.assertRaises(ValueError):
                dingtalk_mode(self.home, "cli")
        self.assertEqual(pairing.read_json(path), self.b)
        dingtalk_mode(self.home, "native")
        self.assertNotIn("dws_ingress", pairing.read_json(path))
