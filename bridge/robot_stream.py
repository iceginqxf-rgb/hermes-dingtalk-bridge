"""Receive one paired robot DM via DingTalk Stream. No Hermes or DWS imports.

JSON lines on private pipes. Read credentials + scope once, emit ready, then
one message at a time. The caller must commit the ID before writing its ACK.
A clean disconnect also terminates the process. The caller owns reconnects.
"""

import asyncio
import contextlib
import json
import logging
import os
import queue
import signal
import sys
import threading
from urllib.parse import quote_plus, urlsplit


SCOPE = {"robotCode": "robot_code", "conversationId": "chat_id", "senderId": "sender_id",
         "senderStaffId": "staff_id", "senderCorpId": "corp_id"}


def config(binding, credentials):
    client, secret = credentials
    values = {key: binding.get(key) for key in SCOPE.values()}
    values.update(client_id=client, client_secret=secret)
    if not all(isinstance(v, str) and v for v in values.values()):
        raise ValueError("incomplete robot binding")
    settings = binding["dws_ingress"]
    if client != settings["app_id"] or int(settings["start_sec"]) <= 0:
        raise ValueError("robot enrollment changed")
    return dict(values, start_sec=int(settings["start_sec"]))


def valid_id(mid):
    return (isinstance(mid, str) and bool(mid.strip()) and len(mid) <= 256
            and not mid.startswith("-") and "," not in mid)


def message(data, scope):
    """Keep the business ID, never the transport ID, webhook or download codes."""
    if not isinstance(data, dict) or str(data.get("conversationType")) != "1":
        return None
    if any(not scope.get(key) or data.get(field) != scope[key] for field, key in SCOPE.items()
           if field != "senderCorpId"):
        return None
    corp = data.get("senderCorpId")
    if corp and corp != scope["corp_id"]:
        return None
    mid = data.get("msgId")
    stamp = data.get("createAt")
    if isinstance(stamp, str) and stamp.isdecimal() and len(stamp) <= 16:
        stamp = int(stamp)
    if not valid_id(mid) or not isinstance(stamp, int) or stamp < scope["start_sec"] * 1000:
        return None
    event = {"type": "message", "mid": mid, "created_ms": stamp}
    # The normal attachment reader resolves the exact manifest by ID. Never
    # forward a partial caption as if it were a complete multimedia message.
    # If the optional corporation field is absent, require the same full
    # DWS sender and conversation check used for history before admission.
    if corp and data.get("msgtype") == "text" and isinstance(data.get("text"), dict):
        text = data["text"].get("content")
        if isinstance(text, str) and text.strip():
            event["text"] = text
    return event


def make_client(sdk, scope, submit):
    class PairedDM(sdk.CallbackHandler):
        async def process(self, frame):
            event = message(frame.data, scope)
            if event is not None:
                await submit(event)
            return sdk.AckMessage.STATUS_OK, "OK"

    client = sdk.DingTalkStreamClient(sdk.Credential(scope["client_id"], scope["client_secret"]))
    client.register_callback_handler(sdk.ChatbotMessage.TOPIC, PairedDM())
    return client


async def receive(client, connect, emit):
    # One socket per process. Process frames serially so receipt order is
    # deterministic and a failed local commit cannot produce a successful ACK.
    client.pre_start()
    connection = client.open_connection()
    if not connection or urlsplit(connection["endpoint"]).scheme != "wss":
        raise ConnectionError("Stream endpoint unavailable")
    url = connection["endpoint"] + "?ticket=" + quote_plus(connection["ticket"])
    async with connect(url, open_timeout=15, close_timeout=3) as ws:
        client.websocket = ws
        signal.alarm(0)
        emit({"type": "ready"})
        async for raw in ws:
            if await client.route_message(json.loads(raw)) == client.TAG_DISCONNECT:
                break


def main(output):
    import dingtalk_stream as sdk
    import websockets

    if sys.argv[1:] == ["--check"]:
        client = make_client(sdk, dict(client_id="check", client_secret="unused"), None)
        if not all(callable(method) for method in
                   (client.route_message, client.open_connection, client.pre_start, websockets.connect)):
            raise RuntimeError("unsupported Stream SDK")
        return
    scope = json.loads(sys.stdin.readline())
    receipts = queue.Queue(maxsize=1)

    def read_receipts():
        try:
            for line in sys.stdin:
                receipts.put_nowait(json.loads(line))
        finally:
            # Parent pipe closed, including a killed gateway with an idle DM.
            os._exit(1)

    def emit(event):
        print(json.dumps(event), file=output, flush=True)

    async def submit(event):
        emit(event)
        if await asyncio.to_thread(receipts.get, True, 5) != {"ack": event["mid"]}:
            raise ValueError("unmatched local receipt")

    threading.Thread(target=read_receipts, daemon=True).start()
    signal.alarm(40)  # Bound the SDK's synchronous ticket request as well.
    asyncio.run(receive(make_client(sdk, scope, submit), websockets.connect, emit))


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    # The SDK's default loggers can include tickets, frames and exception URLs.
    with open(os.devnull, "w") as sink, contextlib.redirect_stderr(sink):
        output = sys.stdout
        with contextlib.redirect_stdout(sink):
            try:
                main(output)
            except Exception:
                sys.exit(1)
