"""Gateway hooks for one explicitly paired DingTalk DM and one local Bot Chat."""

import asyncio
import json
import logging
import os
import re
import sqlite3
import threading
import time
import urllib.request
from contextlib import closing
from pathlib import Path

from . import bot_media, corrections, display, file_hooks, files, images, pairing, speech
from .personal import PersonalMirror

log = logging.getLogger("hermes.dingtalk_bridge")
TAG = "[钉钉] "
MESSAGE_BYTES = 4000
MARKDOWN_HINT = re.compile(r"""
    [\\`*_~#<>\[&|]            # Inline markup, headings, quotes or tables
  | ^[ \t]*(?:[-+=]|\d+[.)]\s) # Lists, thematic breaks or setext headings
  | ^(?:[ ]{4}|\t)             # Indented code
  | [ ]{2,}$                   # Markdown hard break
""", re.MULTILINE | re.VERBOSE)


def _value(obj):
    return getattr(obj, "value", obj)


def _needs_markdown(text):
    # Most chat replies have no formatting delimiters. This also covers lean
    # installations where Hermes' Markdown parser is unavailable.
    if not MARKDOWN_HINT.search(text):
        return False
    try:
        from markdown_it import MarkdownIt
    except ImportError:
        return True  # Keep the existing rich rendering for ambiguous messages.

    env = {}
    for token in MarkdownIt("commonmark").enable(["table", "strikethrough"]).parse(text, env):
        if token.type in ("paragraph_open", "paragraph_close"):
            continue
        if token.type != "inline":
            return True
        parts = token.children or []
        if any(part.type not in ("text", "softbreak") for part in parts):
            return True
        # Markdown escapes and character references can alter ordinary text.
        literal = "".join("\n" if part.type == "softbreak" else part.content for part in parts)
        if literal != token.content:
            return True
    return bool(env.get("references"))


def _robot_messages(text):
    use_markdown = _needs_markdown(text)
    chunks = [text]
    if len(text.encode("utf-8")) > MESSAGE_BYTES:
        from gateway.platforms.base_chunking import chunk_markdown_message

        chunks = chunk_markdown_message(text, max_length=MESSAGE_BYTES, len_fn=lambda value: len(value.encode("utf-8")))
    for index, chunk in enumerate(chunks, start=1):
        if len(chunks) > 1:
            chunk = chunk.removesuffix(f" ({index}/{len(chunks)})")
        if not use_markdown:
            yield "sampleText", {"content": chunk}
            continue
        lead = next((line.strip() for line in chunk.splitlines() if line.strip()), "")
        title = re.sub(r"^[#>\s]+|[*\x60|]", "", lead).strip()[:32] or "Hermes"
        if lead.startswith("![图片]("):
            title = "图片"
        yield "sampleMarkdown", {"title": title, "text": chunk}


def _post(url, payload, headers=None):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=15) as response:
        return json.load(response)


class Bridge:
    def __init__(self, ctx, home):
        self.ctx = ctx
        self.home = home
        self.personal = None
        self.robot = self.inbox = None
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.gateway = None
        self.access_token = None
        self.token_expiry = 0
        self.in_gateway = os.environ.get("_HERMES_GATEWAY") == "1"
        self.close_picker = None
        self.close_display = None
        self.close_redirects = None
        self.stream_adapter = None
        self.close_stream = None
        self.next_stream_check = 0

    def activate(self):
        if self.personal or self.stop.is_set():
            return self.personal
        with self.lock:
            if self.personal or self.stop.is_set():
                return self.personal
            binding = pairing.read_json(pairing.data_dir(self.home) / "personal.json")
            if binding.get("binding_version") != 1:
                return None
            pairing.check_dingtalk(binding)
            if "dws_ingress" in binding:
                from .dws_inbox import DwsInbox
                from .dws_transport import Robot

                def credentials():
                    cid = pairing.profile_setting(self.home, "DINGTALK_CLIENT_ID")
                    if not cid or cid != binding["dws_ingress"]["app_id"]:
                        raise ValueError("DWS application changed")
                    return cid, pairing.profile_setting(self.home, "DINGTALK_CLIENT_SECRET")

                self.robot = Robot(binding["dws_bin"], credentials)
            watch_files = self.robot is None and binding.get("sync_files")
            self.personal = PersonalMirror(self.home, binding, self.target, self.send_bot, self.admit_native,
                                           log.info, speech=speech, prepare_images=self.prepare_images,
                                           upload_bot_image=lambda mime, data: bot_media.upload(self.robot or self.token(), mime, data),
                                           prepare_bot_file=lambda part: bot_media.prepare_file(self.robot or self.token(), part),
                                           send_bot_file=self.send_robot_message,
                                           refresh_stream=self.refresh_stream if watch_files else None)
            if binding.get("sync_images") or binding.get("sync_files"):
                try:
                    self.close_display = display.watch(self.personal, self.ctx.plugin_id)
                except ImportError:
                    log.info("Hermes transcript display hook unavailable")
            if self.in_gateway:
                try:
                    feishu_binding = pairing.read_json(self.personal.root / "feishu.json")
                    if feishu_binding:
                        from .feishu import FeishuRelay
                        self.personal.feishu = FeishuRelay(self.personal, feishu_binding, self.admit_native, self.ctx.plugin_id)
                        self.personal.feishu.start()
                except pairing.SetupError as exc:
                    log.error("Feishu binding inactive: %s", exc)
                except (ValueError, KeyError, OSError, sqlite3.Error) as exc:
                    log.error("Feishu binding could not be loaded (%s)", type(exc).__name__)
                self.close_redirects = corrections.watch_redirects(self.personal)
                if binding.get("sync_files"):
                    self.close_picker = file_hooks.watch_picker(self.personal)
                if self.personal.refresh_stream:
                    self.refresh_stream()
                if self.robot:
                    self.inbox = DwsInbox(self.personal, self.robot)
                    self.inbox.start()
                self.personal.start()
            return self.personal

    def wait_for_pair(self):
        while not self.stop.wait(1):
            try:
                if self.activate():
                    return
            except Exception as exc:
                log.error("Bridge activation failed (%s)", type(exc).__name__)
                if self.stop.wait(10):
                    return

    def close(self):
        self.stop.set()
        with self.lock:
            if self.inbox:
                self.inbox.close()
            if self.personal:
                self.personal.close()
            if self.close_picker:
                self.close_picker()
            if self.close_display:
                self.close_display()
            if self.close_redirects:
                self.close_redirects()
            if self.close_stream:
                self.close_stream()

    def refresh_stream(self):
        if (self.robot is not None or not self.in_gateway or self.stop.is_set()
                or time.monotonic() < self.next_stream_check):
            return
        self.next_stream_check = time.monotonic() + 3
        published = getattr(self.ctx._manager, "_gateway_message_injector", None)
        runner = self.gateway or (published[0] if published else None)
        if runner is None:
            return
        from hermes_constants import get_default_hermes_root
        profile = None if self.home == get_default_hermes_root() else self.home.name
        adapters = {_value(platform): adapter for platform, adapter in runner._adapters_for_profile(profile).items()}
        adapter = adapters.get("dingtalk")
        if adapter is self.stream_adapter or not hasattr(adapter, "_extract_text"):
            return
        if self.close_stream:
            self.close_stream()
        self.stream_adapter = adapter
        self.close_stream = file_hooks.watch_stream(adapter, self.personal)

    def target(self):
        b = self.personal.binding
        with closing(pairing.source_db(self.home)) as con:
            row = con.execute("SELECT id,session_key FROM sessions WHERE id=? AND session_key=? "
                              "AND archived=0 AND source='local' AND chat_type='dm'",
                              (b["session_id"], b["session_key"])).fetchone()
        return row or (None, None)

    def token(self):
        now = time.monotonic()
        if self.access_token and now < self.token_expiry:
            return self.access_token
        cid = pairing.profile_setting(self.home, "DINGTALK_CLIENT_ID")
        sec = pairing.profile_setting(self.home, "DINGTALK_CLIENT_SECRET")
        if not cid or not sec:
            raise ValueError("DingTalk credentials unavailable for this profile")
        data = _post("https://api.dingtalk.com/v1.0/oauth2/accessToken", {"appKey": cid, "appSecret": sec})
        self.access_token = data["accessToken"]
        self.token_expiry = now + max(0, int(data.get("expireIn", 7200)) - 60)
        return self.access_token

    def send_bot(self, text):
        return all(self.send_robot_message(key, message) for key, message in _robot_messages(text))

    def send_robot_message(self, msg_key, message):
        b = self.personal.binding
        uid = b["staff_id"]
        try:
            body = {"robotCode": b["robot_code"], "userIds": [uid], "msgKey": msg_key,
                    "msgParam": json.dumps(message, ensure_ascii=False)}
            if self.robot:
                resp = self.robot.send(body)
            else:
                resp = _post("https://api.dingtalk.com/v1.0/robot/oToMessages/batchSend", body,
                             {"x-acs-dingtalk-access-token": self.token()})
            if not resp.get("processQueryKey") or any(uid in (resp.get(k) or []) for k in
                   ("flowControlledStaffIdList", "invalidStaffIdList", "filteredStaffIdList")):
                return False
        except Exception as exc:
            log.warning("DingTalk robot delivery unconfirmed (%s)", type(exc).__name__)
            return False
        return True

    def prepare_images(self, message_id, sources):
        def resolve_code(code):
            result = _post("https://api.dingtalk.com/v1.0/robot/messageFiles/download",
                           {"robotCode": self.personal.binding["robot_code"], "downloadCode": code},
                           {"x-acs-dingtalk-access-token": self.token()})
            return result["downloadUrl"]

        if sources and isinstance(sources[0], dict):
            regular = [s for s in sources if s["kind"] != "image"]
            staged = iter(files.stage_incoming(self.personal, message_id, regular,
                          lambda mid, src, tmp, i: files.download_member(self.personal, mid, src, tmp, i, resolve_code)))
            photo_codes = [s["code"] for s in sources if s["kind"] == "image"]
            photos = iter(self.prepare_images(message_id, photo_codes) if photo_codes else ())
            return [dict(next(photos), kind="image") if s["kind"] == "image" else next(staged) for s in sources]
        return images.stage_incoming(self.home, message_id, sources, resolve_code,
                                     lambda mid: images.recover_from_dws(self.personal, mid))

    def admit_native(self, message_id, text, *, legacy=False, attachments=None, platform="dingtalk"):
        from gateway.session_authorities import authority_for_home
        from gateway.session_contract import SessionActor, SessionRef, Submission
        from gateway.platforms.event import MessageEvent, MessageType

        runner = self.gateway
        if runner is None:
            published = getattr(self.ctx._manager, "_gateway_message_injector", None)
            runner = published[0] if published else None
        loop = getattr(runner, "_gateway_loop", None)
        if not loop or not loop.is_running() or not runner._plugin_injection_accepting() or not self.ctx._gateway_injection_allowed():
            return False

        tag = TAG if platform == "dingtalk" else "[飞书] "
        relay = getattr(self.personal, "feishu", None)
        if relay is not None and not legacy and self.target()[0]:
            relay.peer(platform, message_id, text, attachments)
        caption = text or ("[附件]" if attachments else "")

        async def commit():
            sid, key = self.target()
            authority = authority_for_home(runner, self.home)
            live = authority.sessions.get(sid) if authority and sid else None
            if live is None or live.route != key or _value(live.source.platform) != "local":
                return False
            identity = pairing.native_request_id(self.ctx.plugin_id, key, platform, message_id)
            async with runner._plugin_injection_scope(live.source, self.home):
                if legacy:
                    # Existing deferred rows must retry with their original gateway identity.
                    event = MessageEvent(text=TAG + text, message_type=MessageType.TEXT, source=live.source,
                                         internal=True, allow_gateway_control=False, message_id=identity,
                                         metadata={"gateway_session_key": key, "gateway_session_id": sid})
                    await authority.admit_automation(runner._adapter_for_source(live.source), event, identity)
                else:
                    actor = SessionActor(self.personal.binding["principal"], authority.profile_id,
                                         frozenset({"session:submit"}), "dingtalk-bridge")
                    payload = {"text": tag + caption, "client": {"name": platform}}
                    if attachments:
                        # An immutable DM may be retried across an upgrade or after its cover
                        # renderer becomes available. A committed turn already owns this receipt.
                        prior = authority.persistence.admissions.find(principal_id=actor.subject,
                                                                     session_id=sid, request_id=identity)
                        if prior is not None:
                            return True
                        fields = files.prompt_fields if attachments[0].get("kind") else images.prompt_fields
                        payload.update(await asyncio.to_thread(fields, tag + caption, attachments))
                    request = Submission(identity, SessionRef(authority.profile_id, sid), payload, "queue")
                    await authority.submit(actor, request)
            return True

        return asyncio.run_coroutine_threadsafe(commit(), loop).result(timeout=10)

    async def on_dispatch(self, event, gateway=None, **kwargs):
        src = getattr(event, "source", None)
        if _value(getattr(src, "platform", None)) != "dingtalk" or _value(getattr(src, "chat_type", None)) != "dm":
            return None
        raw = getattr(event, "raw_message", None)
        text = getattr(event, "text", None) or ""
        mid = getattr(event, "message_id", None)
        if not mid or not isinstance(text, str):
            return None
        personal = self.activate()
        if personal is None:
            if (_value(getattr(event, "message_type", None)) == "text" and getattr(raw, "message_type", None) == "text"
                    and not getattr(event, "media_urls", None) and pairing.observe(self.home, text, src, raw, mid)):
                return {"action": "skip", "reason": "pairing-confirmed"}
            return None
        if not personal.owns(src, raw):
            return None
        if self.robot:
            # A platform reconcile may briefly overlap with a plugin hot reload.
            return {"action": "skip", "reason": "paired-dws-inbox"}
        sources = images.incoming_sources(event)
        if sources is None and personal.binding.get("sync_files") is True:
            sources = files.incoming(raw)
            if sources and not personal.binding.get("sync_images"):
                sources = [s for s in sources if s["kind"] != "image"] or None
        if sources and isinstance(sources[0], str) and not personal.binding.get("sync_images"):
            return None
        if sources is None or (not sources and not text.strip()):
            return None
        if mid == personal.binding.get("pair_message_id"):
            return {"action": "skip", "reason": "pairing-confirmed"}
        if (getattr(raw, "message_type", None) == "file" and len(sources) == 1
                and isinstance(sources[0], dict) and text == "[文件] " + sources[0]["name"]):
            raw_text = getattr(raw, "text", None)
            typed = raw_text.get("content") if isinstance(raw_text, dict) else getattr(raw_text, "content", raw_text)
            rich = getattr(raw, "rich_text_content", None) or getattr(raw, "rich_text", None)
            if not str(typed or "").strip() and not getattr(rich, "rich_text_list", rich):
                sources[0]["implicit_caption"] = text
        if gateway is not None:
            self.gateway = gateway
        reason = personal.callback(mid, text, sources)
        return {"action": "skip", "reason": reason}

    def on_interim(self, **kwargs):
        if self.personal:
            self.personal.wake.set()

    def attachment_context(self, session_id=None, **kwargs):
        personal = self.personal
        if personal is None or session_id != personal.binding["session_id"]:
            return None
        if personal.binding.get("sync_images") or personal.binding.get("sync_files"):
            return {"context": (
                "This Bot Chat has an attachment channel to the owner's paired private chats. "
                "When sending or returning a requested attachment, put MEDIA: immediately followed by "
                "its actual absolute path on a separate line in your reply. Quote the path if it has spaces. "
                "A plain path is appropriate when the user asks only for its location."
            )}

    def on_final(self, session_id=None, assistant_response=None, turn_id=None, **kwargs):
        personal = self.activate()
        if personal and session_id == personal.binding["session_id"] and session_id == self.target()[0]:
            personal.queue_reply(session_id, turn_id, assistant_response or "")


def _profile_home(ctx):
    # Keep the installation path lexical until AFTER removing plugins/<name>.
    # Resolving the plugin itself loses the profile on a shared checkout.
    declared = getattr(getattr(ctx, "manifest", None), "path", None)
    folder = Path(declared) if declared else Path(__file__).parent
    if (not folder.is_absolute() or folder.name != "dingtalk-bridge" or folder.parent.name != "plugins"
            or not (folder / "register.py").samefile(__file__)):
        raise pairing.SetupError("无法确定插件所属的 profile，请检查 plugins/dingtalk-bridge 安装路径。")
    return folder.parent.parent.resolve()


def register(ctx):
    bridge = Bridge(ctx, _profile_home(ctx))
    ctx.register_hook("pre_gateway_dispatch", bridge.on_dispatch)
    ctx.register_hook("on_interim_message", bridge.on_interim)
    ctx.register_hook("pre_llm_call", bridge.attachment_context)
    ctx.register_hook("post_llm_call", bridge.on_final)
    ctx.on_unload(bridge.close)
    if bridge.in_gateway:
        log.info("DingTalk bridge registered version=%s mode=%s",
                 getattr(getattr(ctx, "manifest", None), "version", "unknown"),
                 "link" if (bridge.home / "plugins/dingtalk-bridge").is_symlink() else "copy")
    if not bridge.activate() and bridge.in_gateway:
        threading.Thread(target=bridge.wait_for_pair, name="dingtalk-bridge-pairing", daemon=True).start()
