"""Render a bridged attachment turn from its human submission, before vision enrichment."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from . import pairing


def attachment_prompt(payload, home):
    from agent.context_references import format_reference_value

    platform = (payload.get("surface_v1") or {}).get("client", {}).get("name")
    tag = {"dingtalk": "[钉钉] ", "feishu": "[飞书] "}.get(platform)
    text = payload.get("text")
    if not tag or not isinstance(text, str):
        return None
    # For new submissions all media are declared in a leading block. Keep it verbatim,
    # including the original PDF and its cover, and leave the user's whole caption alone.
    refs, sep, caption = text.partition("\n\n")
    if sep and caption.startswith(tag) and all(line.startswith(("@file:", "@image:")) for line in refs.split("\n")):
        return text
    if not text.startswith(tag):
        return None
    # Original DingTalk photo submissions had a trailing block. Its ordered, retained
    # image manifest gives us an exact suffix, even when the caption itself mentions a path.
    media = (payload.get("attachments_v1") or {}).get("media", [])
    if media:
        refs = "\n".join("@image:" + format_reference_value(m["path"]) for m in media)
        suffix = "\n" + refs
        if text.endswith(suffix):
            return refs + "\n\n" + text[:-len(suffix)]
    # Pre-cover file messages separated the caption and file block with a blank line.
    caption, sep, refs = text.rpartition("\n\n")
    root = str(home / "attachments" / "dingtalk-bridge") + "/"
    if sep and all(line.startswith("@file:") and line[6:].lstrip("`'\"").startswith(root) for line in refs.split("\n")):
        return refs + "\n\n" + caption
    return None


def project(rows, mirror, plugin_id):
    binding = mirror.binding
    selected = {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or row.get("role") != "user" or row.get("display_kind"):
            continue
        meta = row.get("display_metadata") or {}
        try:
            # Most long histories contain text only. Avoid parsing plugin route IDs
            # or opening the admissions store for these rows.
            visible = row.get("display_content", row.get("text", row.get("content")))
            if isinstance(visible, list):
                visible = "\n".join(p["text"] for p in visible if isinstance(p, dict) and isinstance(p.get("text"), str))
            if not isinstance(visible, str) or ("@file:" not in visible and "@image:" not in visible):
                continue
            if isinstance(meta, str):
                meta = json.loads(meta)
            if not isinstance(meta, dict) or any(meta.get(k) for k in ("model_only", "withheld_prompt", "content_refused")):
                continue
            rid = meta.get("submission_id")
            if not isinstance(rid, str) or not rid.startswith('["plugin",'):
                continue
            key = json.loads(rid)
            if not isinstance(key, list) or key[:3] != ["plugin", plugin_id, binding["session_key"]]:
                continue
            if len(key) != 4 and not (len(key) == 5 and key[3] == "feishu"):
                continue
            platform = "feishu" if len(key) == 5 else "dingtalk"
            selected.setdefault(rid, []).append((index, meta, visible, platform))
        except (TypeError, ValueError):
            continue
    if not selected:
        return rows
    result = list(rows)
    ids = list(selected)
    with closing(pairing.source_db(mirror.home)) as db:
        for offset in range(0, len(ids), 250):
            batch = ids[offset:offset + 250]
            marks = ",".join("?" for _ in batch)
            records = db.execute(f"SELECT request_id, payload_json FROM session_admissions WHERE principal_id=? "
                                 f"AND target_session_id=? AND request_id IN ({marks})",
                                 (binding["principal"], binding["session_id"], *batch))
            for rid, encoded in records:
                # An unreadable legacy receipt must not disable rendering of its
                # neighbours. Leave this row as filtered by the host.
                try:
                    payload = json.loads(encoded)
                    # An inconsistent legacy receipt must not relabel the other channel's message.
                    if payload["surface_v1"]["client"]["name"] != selected[rid][0][3]:
                        continue
                    prompt = attachment_prompt(payload, mirror.home)
                except (ValueError, KeyError, AttributeError, TypeError):
                    continue
                if prompt is None:
                    continue
                for index, meta, visible, _platform in selected[rid]:
                    # Never restore text or an attachment that the public view redacted.
                    if payload["text"] not in visible:
                        continue
                    row = {**rows[index], "display_content": prompt}
                    for field in ("text", "content"):
                        if field in row:
                            row[field] = prompt
                    if "typed_ask" in meta:
                        cleaned = {**meta, "typed_ask": prompt}
                        row["display_metadata"] = json.dumps(cleaned, ensure_ascii=False) if isinstance(
                            rows[index]["display_metadata"], str) else cleaned
                    result[index] = row
    return result


def watch(mirror, plugin_id):
    # Both Hermes history readers import this final display projection at call time.
    # Preserve upstream filtering. This hook never runs on a model/history write.
    from agent import history_commentary

    original = history_commentary.project_history_commentary
    watchers = getattr(original, "_bridge_display_profiles", None)
    if watchers is None:
        watchers = {}

        def display(rows, *, home=None):
            public = original(rows, home=home)
            target = watchers.get(Path(home)) if home else None
            if target:
                owner, name = target
                try:
                    return project(public, owner, name)
                except (OSError, sqlite3.Error, KeyError, ValueError, TypeError):
                    owner.log("bridge display: original submission unavailable")
            return public

        display._bridge_display_profiles = watchers
        display._bridge_original = original
        history_commentary.project_history_commentary = display
    watchers[mirror.home] = (mirror, plugin_id)

    def close():
        if watchers.get(mirror.home) == (mirror, plugin_id):
            watchers.pop(mirror.home)
        current = history_commentary.project_history_commentary
        if not watchers and getattr(current, "_bridge_display_profiles", None) is watchers:
            history_commentary.project_history_commentary = current._bridge_original
    return close
