"""Synthetic robot frames, temporary ledgers and pipes. No login or network."""

import io
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from bridge import pairing, robot_stream
from bridge.dws_inbox import DwsInbox
from bridge.personal import PersonalMirror
from setup_bridge import SetupError, dingtalk_mode

try:
    import dingtalk_stream as sdk
except ImportError:
    sdk = None


class RobotTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.start = int(time.time()) - 10
        self.binding = dict(binding_version=1, start_seq=1, chat_id="one", sender_id="person",
                            staff_id="staff", corp_id="org", robot_code="bot", bot_id="peer",
                            pair_message_id="pair", profile="fixture", dws_bin="/no-cli",
                            sync_files=True, sync_images=True,
                            dws_ingress=dict(open_id="user-open", start_sec=self.start,
                                             app_id="bot", receiver="robot"))
        self.m = PersonalMirror(self.home, self.binding, Mock(), Mock(), Mock(return_value=True), Mock())
        self.addCleanup(self.m.close)
        self.robot = Mock()
        self.robot.credentials.return_value = ("bot", "fixture-secret")
        self.scope = robot_stream.config(self.binding, self.robot.credentials())
        self.inbox = DwsInbox(self.m, self.robot)
        self.data = dict(msgId="a", conversationId="one", conversationType="1", robotCode="bot",
                         senderId="person", senderStaffId="staff", senderCorpId="org",
                         createAt=(self.start+1)*1000, msgtype="text", text={"content": "same"},
                         sessionWebhook="private", accessToken="private")
        self.m.dws = Mock(side_effect=AssertionError("unexpected DWS lookup"))

    def event(self, **override):
        return robot_stream.message(dict(self.data, **override), self.scope)

    def pipe(self, *messages):
        stdout = io.StringIO("".join(json.dumps(msg)+"\n" for msg in [{"type": "ready"}, *messages]))
        return SimpleNamespace(stdin=io.StringIO(), stdout=stdout)

    def test_identity_time_and_protocol_fields(self):
        for field in robot_stream.SCOPE:
            for value in (None, "foreign"):
                if field == "senderCorpId" and value is None:
                    self.assertNotIn("text", self.event(senderCorpId=None))
                else:
                    self.assertIsNone(self.event(**{field: value}))
        for override in (dict(conversationType=2), dict(createAt=1), dict(msgId="a,b"),
                         dict(msgId="-flag"), dict(msgId=None), dict(createAt=None)):
            self.assertIsNone(self.event(**override))
        self.assertFalse(self.inbox.robot_event(self.event(msgId="pair")))
        self.assertEqual(self.event(), dict(type="message", mid="a", created_ms=self.data["createAt"], text="same"))
        with self.assertRaises(ValueError):
            robot_stream.config(self.binding, ("other", "unused"))

    def test_receiver_has_no_user_subscription_or_secret_arguments(self):
        with patch.dict("os.environ", {"DWS_TOKEN": "secret", "HERMES_HOME": "profile", "FEISHU_APP_SECRET": "private"}):
            command, env = self.inbox._consumer_command()
        self.assertTrue(command[-1].endswith("robot_stream.py"))
        self.assertNotIn("event", command)
        self.assertNotIn("fixture-secret", repr((command, env)))
        self.assertFalse(set(env) & {"DWS_TOKEN", "HERMES_HOME", "FEISHU_APP_SECRET"})

    def test_commit_before_receipt_burst_restart_and_history_overlap(self):
        proc = self.pipe(*(self.event(msgId=k) for k in "abbc"))
        self.inbox._robot_messages(proc)
        self.assertEqual([json.loads(x) for x in proc.stdin.getvalue().splitlines()],
                         [self.scope] + [{"ack": mid} for mid in "abbc"])
        self.assertTrue(self.inbox.online.is_set())
        self.m.dws.assert_not_called()
        again = DwsInbox(self.m, self.robot)
        self.assertFalse(again.robot_event(self.event()))
        self.m.dws = Mock(return_value=dict(complete=True, messages=[
            dict(messageId="a", conversationId="one", senderId="user-open")]))
        again.catch_up()
        self.assertFalse(again.step())
        self.m.settle_callbacks()
        self.assertEqual([c.args for c in self.m.inject.call_args_list], [(k, "same") for k in "abc"])
        with self.m.db() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM dws_in WHERE source='robot' "
                                         "AND state='queued' AND reaction='pending'").fetchone()[0], 3)
        self.m.send_bot.assert_not_called()

    def test_storage_failure_rolls_back_and_withholds_ack(self):
        proc = self.pipe(self.event())
        with patch.object(self.m, "enqueue_callback", side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                self.inbox._robot_messages(proc)
        self.assertEqual(len(proc.stdin.getvalue().splitlines()), 1)
        self.assertTrue(self.inbox.robot_event(self.event()))
        self.m.settle_callbacks()
        self.m.inject.assert_called_once_with("a", "same")

    def test_receipt_on_either_side_of_echo_and_same_text_dm(self):
        with self.m.db() as con:
            con.execute("INSERT INTO outgoing(local_key,kind,body,state) VALUES('a','user','same','sending')")
        self.inbox.robot_event(self.event())
        self.m.settle_callbacks()
        self.m.inject.assert_not_called()
        with self.m.db() as con:
            con.execute("UPDATE outgoing SET state='sent',remote_id='a'")
            con.execute("INSERT INTO outgoing(local_key,kind,body,state,remote_id) VALUES('b','user','same','sent','b')")
        self.inbox.robot_event(self.event(msgId="b"))
        self.inbox.robot_event(self.event(msgId="human"))
        self.m.settle_callbacks()
        self.m.inject.assert_called_once_with("human", "same")

    def test_media_uses_existing_authoritative_resource_lookup(self):
        event = self.event(msgtype="richText", content={"downloadCode": "private"})
        self.assertNotIn("text", event)
        self.assertNotIn("private", repr(event))
        self.inbox.robot_event(event)
        msg = dict(openConversationId="one", senderOpenDingTalkId="user-open", openMessageId="a",
                   createTime=self.start+1, text="caption", messageType="richText",
                   resourceRefs=[dict(resourceIdType="mediaId", resourceId="ref", contentType="image")])
        self.m.dws = Mock(return_value={"result": {"messages": [msg]}})
        self.assertTrue(self.inbox.step())
        self.m.dws.assert_called_once_with(["chat", "message", "list-by-ids", "--msg-ids", "a"])
        with self.m.db() as con:
            body, media = con.execute("SELECT body,images FROM deferred").fetchone()
        self.assertEqual((body, json.loads(media)[0]["kind"]), ("caption", "image"))

    def test_migration_preserves_epoch_and_missing_sdk_fails_closed(self):
        path = self.m.root / "personal.json"
        prior = dict(self.binding["dws_ingress"])
        prior.pop("receiver")
        pairing.write_private(path, dict(self.binding, dws_ingress=prior))
        with patch("setup_bridge.dws_path", return_value="/no-cli"), \
                patch("setup_bridge.pairing.profile_setting", return_value="bot"), \
                patch("setup_bridge.dws_transport.owner_id", return_value="user-open"), \
                patch("setup_bridge.query", return_value={"complete": True, "messages": []}), \
                patch("setup_bridge.subprocess.run") as run:
            with self.assertRaises(SetupError):
                dingtalk_mode(self.home, "cli")
            for broken in (None, {}, dict(prior, receiver="unknown"), dict(prior, start_sec=0)):
                pairing.write_private(path, dict(self.binding, dws_ingress=broken))
                with self.assertRaises(SetupError):
                    dingtalk_mode(self.home, "robot")
                self.assertEqual(pairing.read_json(path)["dws_ingress"], broken)
            pairing.write_private(path, dict(self.binding, dws_ingress=prior))
            before = path.read_bytes()
            self.assertNotIn("receiver", pairing.read_json(path)["dws_ingress"])
            run.return_value.returncode = 1
            with self.assertRaises(SetupError):
                dingtalk_mode(self.home, "robot")
            self.assertEqual(path.read_bytes(), before)
            run.return_value.returncode = 0
            with patch("setup_bridge.query", return_value={"complete": True, "messages": [], "truncated": True}):
                with self.assertRaises(SetupError):
                    dingtalk_mode(self.home, "robot")
            self.assertEqual(path.read_bytes(), before)
            dingtalk_mode(self.home, "robot")
            self.assertEqual(pairing.read_json(path), self.binding)


@unittest.skipUnless(sdk, "optional DingTalk SDK")
class SdkTest(unittest.IsolatedAsyncioTestCase):
    async def test_real_sdk_only_acknowledges_after_local_receipt(self):
        incoming = dict(msgId="business", conversationType="1", createAt=2000,
                        msgtype="text", text={"content": "body"})
        scope = dict(client_id="app", client_secret="unused", start_sec=1)
        for field, key in robot_stream.SCOPE.items():
            incoming[field] = scope[key] = key
        frame = dict(type="CALLBACK", headers=dict(topic=sdk.ChatbotMessage.TOPIC,
                     messageId="transport"), data=json.dumps(incoming))
        submit, emit = AsyncMock(), Mock()
        client = robot_stream.make_client(sdk, scope, submit)
        self.assertEqual(list(client.callback_handler_map), [sdk.ChatbotMessage.TOPIC])
        client.open_connection = Mock(return_value=dict(endpoint="wss://test.invalid", ticket="fixture"))
        connect, ws = MagicMock(), MagicMock()
        connect.return_value.__aenter__.return_value = ws
        ws.__aiter__.return_value = [json.dumps(frame)]
        ws.send = AsyncMock()
        with patch("bridge.robot_stream.signal.alarm"):
            submit.side_effect = TimeoutError
            with self.assertRaises(TimeoutError):
                await robot_stream.receive(client, connect, emit)
            ws.send.assert_not_called()
            submit.side_effect = None
            await robot_stream.receive(client, connect, emit)
        emit.assert_called_with({"type": "ready"})
        self.assertEqual(submit.await_args.args[0]["mid"], "business")
        ws.send.assert_awaited_once()
        ack = json.loads(ws.send.await_args.args[0])
        self.assertEqual((ack["headers"]["messageId"], ack["code"]), ("transport", 200))
