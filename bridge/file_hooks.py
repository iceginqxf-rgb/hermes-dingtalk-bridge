"""Compatibility with Hermes' authenticated file picker and the native Stream adapter."""

import asyncio

from . import files


def watch_picker(mirror):
    from gateway import session_ancillary

    original = session_ancillary.attach_file
    watchers = getattr(original, "_bridge_file_pickers", None)
    if watchers is None:
        watchers = {}

        async def attached(connection, ref, params):
            result = await original(connection, ref, params)
            target = watchers.get((connection.authority.profile_id, ref.session_id))
            if target and getattr(connection.actor, "subject", None) == target.binding["principal"]:
                try:
                    await asyncio.to_thread(files.remember_pick, target, ref.session_id, result)
                except Exception as exc:
                    target.log(f"personal: could not stage selected file ({type(exc).__name__})")
            return result

        attached._bridge_file_pickers = watchers
        attached._bridge_original = original
        session_ancillary.attach_file = attached
    key = (str(mirror.home), mirror.binding["session_id"])
    watchers[key] = mirror

    def close():
        if watchers.get(key) is mirror:
            watchers.pop(key)
        current = session_ancillary.attach_file
        if not watchers and getattr(current, "_bridge_file_pickers", None) is watchers:
            session_ancillary.attach_file = current._bridge_original
    return close


def watch_stream(adapter, mirror):
    # This adapter drops a video or an untranscribed voice note before pre_gateway_dispatch
    # if both its legacy parser results are empty. Supply a caption only for the paired sender.
    original = adapter._extract_text
    binding = mirror.binding

    def text_for_event(raw):
        text = original(raw)
        if (not text and getattr(raw, "conversation_id", None) == binding["chat_id"]
                and getattr(raw, "sender_id", None) == binding["sender_id"]
                and getattr(raw, "robot_code", None) == binding["robot_code"]):
            parts = files.incoming(raw)
            if parts:
                labels = {"audio": "[语音]", "video": "[视频]", "file": "[文件]"}
                return labels.get(parts[0]["kind"], "[附件]") if len(parts) == 1 else "[附件]"
        return text

    adapter._extract_text = text_for_event

    def close():
        if adapter._extract_text is text_for_event:
            adapter._extract_text = original
    return close
