"""Official Feishu CLI transport for one authenticated human and one app DM."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from . import bot_media, files, images, pairing


class ApiError(pairing.SetupError):
    def __init__(self, code):
        self.code = code
        super().__init__(f"Feishu API {code}")


class Transport:
    def __init__(self, binding):
        self.binding = binding
        self.command = [binding["cli"], "--profile", binding["profile"]]
        self.env = os.environ.copy()
        if binding.get("workspace") == "local":
            # Keep the local credential store used at enrollment. The Feishu
            # subprocess also has no use for Hermes session or gateway secrets.
            self.env = {k: v for k, v in self.env.items() if not k.startswith("HERMES_")}

    def call(self, args, *, body=None, cwd=None, timeout=40, json_flag=True):
        argv = [*self.command, *args, *(["--json"] if json_flag else [])]
        proc = subprocess.run(argv, input=body, cwd=cwd, env=self.env,
                              capture_output=True, text=True, timeout=timeout)
        try:
            result = json.loads(proc.stdout.strip() or proc.stderr.strip())
        except ValueError:
            raise ApiError(f"cli-exit-{proc.returncode}") from None
        if proc.returncode or result.get("ok") is False:
            error = result.get("error") or {}
            raise ApiError(error.get("code") or error.get("subtype") or proc.returncode)
        return result.get("data", result)

    def api(self, role, method, path, *, params=None, data=None):
        args = ["api", method, path, "--as", role]
        if params:
            args.extend(["--params", json.dumps(params)])
        if data is not None:
            args.extend(["--data", "-"])
        return self.call(args, body=json.dumps(data, ensure_ascii=False) if data is not None else None)

    def verify_account(self):
        state = self.call(["auth", "status"])
        user = state["identities"]["user"]
        if (state["appId"] != self.binding["app_id"] or user.get("openId") != self.binding["user_id"]
                or not user.get("available") or state["brand"] != "feishu"):
            raise ValueError("Feishu account no longer matches the paired identity")

    def history(self, start, end):
        params = {"container_id_type": "chat", "container_id": self.binding["chat_id"], "start_time": str(start),
                  "end_time": str(end), "sort_type": "ByCreateTimeAsc", "page_size": 50}
        while True:
            data = self.api("user", "GET", "/open-apis/im/v1/messages", params=params)
            yield from data.get("items", [])
            if not data.get("has_more"):
                return
            token = data.get("page_token")
            if not token or token == params.get("page_token"):
                raise ValueError("incomplete Feishu history page")
            params["page_token"] = token

    def get_message(self, mid):
        if not re.fullmatch(r"om_[A-Za-z0-9_-]+", mid):
            raise ValueError("invalid Feishu message ID")
        data = self.api("user", "GET", "/open-apis/im/v1/messages/" + mid)
        return next(row for row in data["items"] if row["message_id"] == mid)

    def thinking(self, mid):
        if not re.fullmatch(r"om_[A-Za-z0-9_-]+", mid):
            raise ValueError("invalid Feishu message ID")
        return self.call(["api", "POST", f"/open-apis/im/v1/messages/{mid}/reactions", "--as", "bot", "--data", "-"],
                         body=json.dumps({"reaction_type": {"emoji_type": "THINKING"}}), timeout=10)

    def download(self, mid, source, directory, index):
        kind = "image" if source["kind"] == "image" else "file"
        self.call(["im", "+messages-resources-download", "--as", "user", "--message-id", mid,
                   "--file-key", source["key"], "--type", kind, "--output", "./attachment"], cwd=directory, timeout=90)
        paths = [p for p in directory.iterdir() if p.is_file() and not p.is_symlink()]
        if len(paths) != 1:
            raise ValueError("Feishu resource download did not produce one file")
        return paths[0], source["name"]

    def upload_image(self, role, directory, path):
        data = self.call(["im", "images", "create", "--as", role, "--data", '{"image_type":"message"}',
                          "--file", "./" + path.name], cwd=directory, timeout=90)
        return data["image_key"]

    def send(self, root, row, parts):
        role, kind = row["role"], row["kind"]
        key = str(uuid.uuid5(uuid.NAMESPACE_URL, self.binding["chat_id"] + "/" + row["local_key"]))
        with tempfile.TemporaryDirectory(dir=root, prefix="feishu-send-") as tmp:
            directory = Path(tmp)
            if kind in ("file", "audio", "video"):
                name, data = parts[0]["name"], parts[0]["data"]
                path = directory / files.name_of(name)
                path.write_bytes(data)
                media_args = file_arguments(kind, path)
                return self.call(["im", "+messages-send", "--as", role, "--chat-id", self.binding["chat_id"],
                                  "--idempotency-key", key, *media_args], cwd=directory, timeout=120)
            if kind == "post":
                blocks = []
                for segment in json.loads(row["body"]):
                    if isinstance(segment, int):
                        part = parts[segment]
                        path = directory / ("photo-" + str(segment) + images.EXTENSIONS[part["mime"]])
                        path.write_bytes(part["data"])
                        block = {"tag": "img", "image_key": self.upload_image(role, directory, path)}
                    elif segment:
                        block = {"tag": "md" if role == "bot" else "text", "text": segment}
                    else:
                        continue
                    blocks.append([block])
                content = {"zh_cn": {"content": blocks}}
            else:
                content = {"text": row["body"]}
            return self.api(role, "POST", "/open-apis/im/v1/messages", params={"receive_id_type": "chat_id"},
                            data={"receive_id": self.binding["chat_id"], "msg_type": kind,
                                  "content": json.dumps(content, ensure_ascii=False), "uuid": key})


def file_arguments(kind, path):
    fallback = ["--file", "./" + path.name]
    if kind not in ("audio", "video"):
        return fallback
    from speech.transcription.audio import _find_ffmpeg_binary
    ffmpeg = _find_ffmpeg_binary()
    if not ffmpeg:
        return fallback
    # Fixed filenames and restricted demuxers prevent a caption or playlist from sourcing another file.
    command = bot_media._video_audio_info(path, ffmpeg)
    try:
        if kind == "audio":
            if path.suffix.lower() == ".opus":
                return ["--audio", "./" + path.name]
            dest = path.with_name(".feishu-voice.opus")
            subprocess.run([*command, "-map", "0:a:0", "-vn", "-ac", "1", "-c:a", "libopus", "-b:a", "32k",
                            "-fs", str(files.MAX_BYTES + 1), str(dest)], capture_output=True, check=True, timeout=75)
            return ["--audio", "./" + dest.name] if 0 < dest.stat().st_size <= files.MAX_BYTES else fallback
        if path.suffix.lower() not in (".mp4", ".m4v"):
            return fallback
        cover = path.with_name(".feishu-cover.jpg")
        subprocess.run([*command, "-map", "0:v:0", "-frames:v", "1", "-vf", "scale=320:-2", str(cover)],
                       capture_output=True, check=True, timeout=40)
        return ["--video", "./" + path.name, "--video-cover", "./" + cover.name]
    except (OSError, subprocess.SubprocessError):
        return fallback


def message_parts(row):
    """Decode only documented message fields, preserving caption and per-message resource keys."""
    kind = row["msg_type"]
    body = json.loads(row["body"]["content"])
    if kind == "text":
        return body.get("text") or "", []
    resources = []
    def add(tag, node):
        if tag == "img":
            tag = "image"
        if tag == "media":
            tag = "video"
        if tag in ("image", "audio", "video", "file"):
            key = node.get("image_key" if tag == "image" else "file_key")
            if not isinstance(key, str) or not re.fullmatch(r"(?:img|file)_[A-Za-z0-9_.-]+", key):
                raise ValueError("missing Feishu resource key")
            default = {"image": "photo", "audio": "voice.ogg", "video": "video.mp4", "file": "attachment"}[tag]
            resources.append({"kind": tag, "key": key, "name": files.name_of(node.get("file_name") or default)})
    if kind == "post":
        post = body if "content" in body else body.get("zh_cn") or next(iter(body.values()), {})
        lines = []
        if post.get("title"):
            lines.append(post["title"])
        for line in post.get("content", []):
            text = []
            for node in line:
                tag = node.get("tag")
                if tag in ("text", "md", "a"):
                    text.append(node.get("text") or node.get("href") or "")
                elif tag == "at":
                    text.append("@" + (node.get("user_name") or ""))
                else:
                    add(tag, node)
            if text:
                lines.append("".join(text))
        return "\n".join(lines), resources
    add(kind, body)
    return "", resources


def stage_parts(mirror, transport, mid, sources):
    from agent.history_commentary import _owning_home
    from gateway.platforms.base import get_image_cache_dir
    from gateway.session_ingress_media import sniff_image_mime

    out = []
    if len(sources) > 32 or sum(s["kind"] == "image" for s in sources) > 10:
        raise files.AttachmentTooLarge
    for index, src in enumerate(sources):
        unique = "feishu/" + mid + "/" + str(index)
        if src["kind"] != "image":
            def fetch(_key, source, directory, i):
                return transport.download(mid, source, directory, i)
            out.extend(files.stage_incoming(mirror, unique, [src], fetch))
            continue
        with _owning_home(mirror.home):
            cache = get_image_cache_dir().resolve()
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        stem = "feishu-" + hashlib.sha256(unique.encode()).hexdigest()
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            existing = next(((cache / (stem + ext), mime) for mime, ext in images.EXTENSIONS.items()
                             if (cache / (stem + ext)).is_file() and not (cache / (stem + ext)).is_symlink()), None)
            if existing:
                path, mime = existing
            else:
                fetched, _name = transport.download(mid, src, Path(tmp), index)
                if not 0 < fetched.stat().st_size <= images.DWS_IMAGE_BYTES:
                    raise files.AttachmentTooLarge
                with fetched.open("rb") as fp:
                    mime = sniff_image_mime(fp.read(16))
                if mime not in images.EXTENSIONS:
                    raise ValueError("unsupported image")
                path = cache / (stem + images.EXTENSIONS[mime])
                fetched.chmod(0o600)
                os.replace(fetched, path)
        out.append({"kind": "image", "path": str(path), "mime": mime})
    return out


def enroll(home, profile, *, use_hermes_adapter=False, use_cli=False):
    """Start with CLI by default. Changing an existing receiver is always explicit."""
    if use_hermes_adapter and use_cli:
        raise ValueError("一个飞书应用只能选择一个收件入口")
    cli = shutil.which("lark-cli") or str(Path.home() / ".local/bin/lark-cli")
    transport = Transport({"cli": cli, "profile": profile})
    workspace = transport.call(["config", "show"], json_flag=False)["workspace"]
    if workspace not in ("local", "hermes"):
        raise ValueError("请在本机或 Hermes 的飞书 CLI 工作区内完成配对")
    state = transport.call(["auth", "status", "--verify"])
    if use_hermes_adapter and pairing.profile_setting(home, "FEISHU_APP_ID") != state["appId"]:
        raise ValueError("所选飞书应用与当前 Hermes 适配器的应用 ID 不一致")
    user = state["identities"]["user"]
    if state["brand"] != "feishu" or not user.get("available") or not state["identities"]["bot"]["available"]:
        raise ValueError("飞书用户和机器人授权必须均有效")
    scopes = user.get("scope")
    if isinstance(scopes, (str, list)):
        granted = set(scopes.split() if isinstance(scopes, str) else scopes)
        missing = {"im:message", "im:message.send_as_user"} - granted
        if missing:
            raise ValueError("飞书本人发消息缺少用户权限 " + ", ".join(sorted(missing)) + "。请在应用开通后重新完成本人授权")
    bot = transport.api("bot", "GET", "/open-apis/bot/v3/info")
    result = transport.api("user", "POST", "/open-apis/im/v1/chat_p2p/batch_query",
                           params={"chatter_id_type": "open_id"}, data={"chatter_ids": [bot["open_id"]]})
    pair = [p for p in result["p2p_chats"] if {p.get("chatter_id1"), p.get("chatter_id2")} == {user["openId"], bot["open_id"]}]
    if len(pair) != 1:
        raise ValueError("请先打开本人与该飞书机器人的私聊")
    with pairing.locked(home) as root:
        owner = pairing.read_json(root / "personal.json")
        if not owner.get("session_id") or not owner.get("principal"):
            raise ValueError("请先配对正式 Hermes Bot Chat")
        value = {"cli": cli, "profile": profile, "user_id": user["openId"], "bot_id": bot["open_id"],
                 "app_id": state["appId"], "chat_id": pair[0]["chat_id"], "session_id": owner["session_id"],
                 "principal": owner["principal"]}
        path = root / "feishu.json"
        if path.exists():
            existing = pairing.read_json(path)
            if {k: existing.get(k) for k in value} != value or existing.get("workspace", workspace) != workspace:
                raise ValueError("该桥接已绑定其他身份，请先查看现有绑定")
            updated = {**existing, "workspace": workspace}
            if use_hermes_adapter:
                updated["ingress"] = "hermes"
            elif use_cli:
                updated.pop("ingress", None)
            if updated != existing:
                pairing.write_private(path, updated)
        else:
            value["start_ms"] = int(time.time() * 1000)
            value["workspace"] = workspace
            if use_hermes_adapter:
                value["ingress"] = "hermes"
            pairing.write_private(path, value)
    return bot.get("app_name", "")
