"""Queue published assistant speech in transcript order."""

import json
import sqlite3
from contextlib import closing


def initialize(home, queue, initial_id=None):
    queue.execute("""CREATE TABLE IF NOT EXISTS speech_cursor (
        id INTEGER PRIMARY KEY CHECK(id=1), initial_id INTEGER NOT NULL, last_id INTEGER NOT NULL
    )""")
    if queue.execute("SELECT 1 FROM speech_cursor").fetchone():
        return
    # Existing conversations have already been delivered under the older final-only policy.
    if initial_id is None:
        with closing(sqlite3.connect((home / "state.db").as_uri() + "?mode=ro", uri=True)) as src:
            initial_id = src.execute("SELECT COALESCE(MAX(id),0) FROM messages").fetchone()[0]
    queue.execute("INSERT INTO speech_cursor VALUES (1,?,?)", (initial_id, initial_id))


def _visible_parts(content, has_tools, sidecar, metadata, show_commentary):
    from agent.history_commentary import COMMENTARY_WITHHELD, commentary_items, visible_commentary
    from persistence.sqlite.conversation._store.messages import _decode_content

    try:
        metadata = json.loads(metadata) if metadata else {}
        items = json.loads(sidecar) if sidecar else []
    except (TypeError, ValueError):
        return []
    if not isinstance(metadata, dict) or metadata.get(COMMENTARY_WITHHELD):
        return []
    if items is not None and not isinstance(items, list):
        return []
    content = _decode_content(content)
    if isinstance(content, list):
        content = "".join(part["text"] for part in content if isinstance(part, dict)
                          and part.get("type") in ("text", "output_text") and isinstance(part.get("text"), str))
    if not isinstance(content, str):
        content = ""
    if items:
        # Match Desktop's public commentary channel. Never turn analysis items into speech.
        public = commentary_items({"codex_message_items": items})
        if not public or not show_commentary:
            return []
        parts = [clean for text in public if (clean := visible_commentary(text)) and clean != "(empty)"]
        # Some providers join the public prelude into the final canonical bubble.
        if not has_tools and parts:
            prefix = "\n\n".join(parts)
            if content.strip() == prefix or content.lstrip().startswith(prefix + "\n"):
                return []
        return parts
    if has_tools and show_commentary:
        # An ordinary model can publish a paragraph beside a tool call. Only its text is read.
        clean = visible_commentary(content) if content else ""
        if clean and clean != "(empty)":
            return [clean]
    return []


def capture(home, sid, src, queue):
    initial, since = queue.execute("SELECT initial_id,last_id FROM speech_cursor WHERE id=1").fetchone()
    end = src.execute("SELECT COALESCE(MAX(id),0) FROM messages").fetchone()[0]
    if end <= since:
        return
    # Hidden/held rows, tool results, tool arguments and reasoning are outside the projection.
    rows = src.execute("""
        SELECT id, COALESCE(NULLIF(hex(display_identity),''), message_uid), content,
               (COALESCE(tool_calls,'') NOT IN ('','[]','null')),
               codex_message_items, display_metadata
        FROM messages WHERE session_id=? AND id>? AND id<=? AND COALESCE(display_order,id)>?
          AND role='assistant' AND COALESCE(active,1)=1 AND COALESCE(compacted,0)=0 AND display_kind IS NULL
          AND (COALESCE(tool_calls,'') NOT IN ('','[]','null')
               OR COALESCE(codex_message_items,'') NOT IN ('','[]','null'))
        ORDER BY COALESCE(display_order,id), id
    """, (sid, since, end, initial)).fetchall()
    if rows:
        from agent.history_commentary import _owning_home
        from hermes_cli.config import load_config
        from utils import is_truthy_value

        with _owning_home(home):
            display = load_config().get("display") or {}
            if is_truthy_value(display.get("interim_assistant_messages"), default=True):
                show = is_truthy_value(display.get("show_commentary"), default=True)
                for row_id, uid, content, has_tools, sidecar, metadata in rows:
                    for index, text in enumerate(_visible_parts(content, has_tools, sidecar, metadata, show)):
                        key = f"{sid}/speech/{uid or row_id}/{index}"
                        queue.execute("INSERT OR IGNORE INTO outgoing(local_key,kind,body) VALUES (?,'bot',?)",
                                      (key, text))
    queue.execute("UPDATE speech_cursor SET last_id=? WHERE id=1", (end,))
