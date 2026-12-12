"""DingTalk user events and robot requests. No Hermes runtime imports here."""

import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

EVENT = "user_im_message_receive_o2o"
SEND = "/v1.0/robot/oToMessages/batchSend"
UPLOAD = "https://oapi.dingtalk.com/media/upload"
REACTION = "/v1.0/robot/emotion/reply"


def user_env():
    # A bot key in the gateway environment must never select the personal account.
    return {k: v for k, v in os.environ.items() if not k.startswith("HERMES_")
            and k not in ("DWS_CLIENT_ID", "DWS_CLIENT_SECRET", "DWS_TOKEN", "DWS_ACCESS_TOKEN",
                          "DINGTALK_CLIENT_SECRET", "FEISHU_APP_SECRET")}


def owner_id(call, binding):
    """Staff IDs, open IDs and robot callback sender IDs are different namespaces."""
    rows = call(["contact", "user", "get-self"]).get("result", [])
    owners = [r.get("orgEmployeeModel") or {} for r in rows if isinstance(r, dict)]
    matches = [o.get("openDingTalkId") for o in owners if o.get("corpId") == binding["corp_id"]
               and o.get("userId") == binding["staff_id"]]
    if len(matches) != 1 or not matches[0] or matches[0] == binding["bot_id"]:
        raise ValueError("DWS owner mismatch")
    info = call(["chat", "+conversation-info", "--open-dingtalk-id", binding["bot_id"]])
    chat = (info.get("result") or {}).get("conversationInfo") or {}
    if chat.get("singleChat") is not True or chat.get("openConversationId") != binding["chat_id"]:
        raise ValueError("DWS DM mismatch")
    return matches[0]


def subscribe(cli, binding):
    return [cli, "--profile", binding["profile"], "event", "consume", EVENT,
            "--open-dingtalk-id", binding["bot_id"], "--flatten", "--format", "ndjson"]


def history_args(peer, start, end):
    def stamp(epoch):
        return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds")
    return ["chat", "+chat-messages", "--open-dingtalk-id", peer, "--start", stamp(start),
            "--end", stamp(end), "--order", "asc", "--page-all", "--limit", "50", "--page-limit", "8"]


def created_sec(value):
    # DWS history uses the CLI's local wall clock. Event timestamps can be epoch ms.
    if str(value).isdigit():
        number = int(value)
        return number // 1000 if number >= 10**12 else number
    return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp())


def parts(message):
    """References come exclusively from typed DWS metadata, never from chat text."""
    kind = str(message.get("messageType")).lower()
    text = message.get("text") or message.get("content") or ""
    if not isinstance(text, str):
        text = ""
    if kind == "text":
        return text, []
    if kind not in {"richtext", "picture", "image", "audio", "voice", "video", "file"}:
        return "", []
    refs = [r for r in message.get("resourceRefs") or [] if r.get("resourceId")
            and r.get("resourceIdType") in ("fileId", "mediaId")]
    if not refs and (kind != "richtext" or re.search(r"\]\((?:mediaId|fileId)=", text)):
        raise ValueError("DWS resource metadata not ready")
    photos = any(r.get("contentType") == "image" for r in refs)
    sources, indices = [], {}
    for ref in refs:
        content = ref.get("contentType")
        if content in ("thumbnail", "cover"):
            continue
        if not content and ref["resourceIdType"] == "mediaId" and kind in ("richtext", "picture", "image"):
            content = "alias" if photos else "image"
        content = {"voice": "audio", "picture": "image"}.get(content, content)
        # An image may carry a second resource ID used only for the inline label.
        rid = ref["resourceId"]
        for label in ("图片消息", "图片", "文件", "语音", "音频", "视频"):
            text = text.replace(f"[{label}]({ref['resourceIdType']}={rid})", "")
        if content == "alias":
            continue
        if content not in ("image", "audio", "file", "video"):
            raise ValueError("unsupported DWS attachment")
        name = ref.get("fileName") or ref.get("name") or {
            "file": "attachment", "audio": "voice.amr", "video": "video.mp4", "image": "image.png"
        }[content]
        index = indices.get(content, 0)
        sources.append({"kind": content, "name": name, "index": index, "code": ""})
        indices[content] = index + 1
    if kind in {"file", "voice", "audio", "video", "picture", "image"}:
        # Single resource messages have generated labels, richText carries captions.
        text = ""
    return text.strip(), sources


class Robot:
    """Run each app under its own environment without changing the user's login."""
    def __init__(self, cli, credentials):
        self.cli = cli
        self.credentials = credentials

    def _call(self, endpoint, body, *, extra=(), cwd=None):
        cid, secret = self.credentials()
        if not cid or not secret:
            raise ValueError("missing paired robot credentials")
        args = [self.cli, "api", "POST", endpoint, "--format", "json", "--timeout",
                "40" if cwd else "15", *extra]
        if body is not None:
            args.extend(["--data", "-"])
        env = dict(user_env(), DWS_CLIENT_ID=cid, DWS_CLIENT_SECRET=secret)
        result = subprocess.run(args, env=env, cwd=cwd, capture_output=True, text=True,
                                input=json.dumps(body, ensure_ascii=False) if body is not None else "",
                                timeout=65 if cwd else 32)
        if result.returncode:
            raise RuntimeError(f"DWS app request failed ({result.returncode})")
        data = json.loads(result.stdout)
        if not isinstance(data, dict) or data.get("error") or data.get("success") is False:
            raise ValueError("DWS app request rejected")
        return data

    def send(self, body):
        return self._call(SEND, body)

    def thinking(self, code, chat, mid):
        label = "🤔Thinking"
        response = self._call(REACTION, {"robotCode": code, "openMsgId": mid, "openConversationId": chat,
                                        "emotionType": 2, "emotionName": label,
                                        "textEmotion": {"emotionId": "2659900", "emotionName": label,
                                                        "text": label, "backgroundId": "im_bg_1"}})
        return response.get("success", True) is True and response.get("result", True) is not False

    def upload(self, category, filename, mime, data):
        # Stage immutable bytes under a generated relative name. The original name
        # is supplied separately in sampleFile, never interpreted as a CLI path.
        ext = Path(filename).suffix
        ext = ext if re.fullmatch(r"\.[a-zA-Z0-9]{1,12}", ext) else ".bin"
        with tempfile.TemporaryDirectory() as tmp:
            name = "attachment" + ext
            (Path(tmp) / name).write_bytes(data)
            result = self._call(UPLOAD, None, extra=("--params", json.dumps({"type": category}),
                                                      "--file", "media=./" + name), cwd=tmp)
        if result.get("errcode") != 0 or not re.fullmatch(r"@[A-Za-z0-9_.~+/=-]+", result.get("media_id") or ""):
            raise ValueError("DWS media upload rejected")
        return result["media_id"]
