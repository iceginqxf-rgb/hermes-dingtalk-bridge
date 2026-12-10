"""Observe accepted, visible busy-composer redirects on the authenticated gateway."""

import asyncio
import inspect
import sqlite3
import uuid

from .pairing import human_text


def watch_redirects(mirror):
    try:
        from gateway import session_busy_controls
        from persistence.core.errors import AuthorityRefusal

        original = session_busy_controls.correct
        inspect.signature(original).bind(None, None, {}, verb="redirect")
    except (ImportError, AttributeError, TypeError, ValueError):
        mirror.log("personal: incompatible busy-control handler; normal admissions remain active")
        return None

    targets = getattr(original, "_dingtalk_redirect_targets", None)
    if targets is None:
        targets = {}

        async def correct(connection, ref, params, *, verb):
            # The desktop also uses raw session.steer for hidden setup notes. The
            # normal busy Enter / interrupt action uses redirect, even if an
            # active tool causes the agent to store it as a steer transcript row.
            target = targets.get((connection.authority.profile_id, ref.session_id))
            if (verb != "redirect" or target is None
                    or connection.actor.subject != target.binding["principal"]):
                return await original(connection, ref, params, verb=verb)
            text = human_text({"surface_v1": {"client": connection.client}, "text": params.get("text")})
            if text is None:
                return await original(connection, ref, params, verb=verb)

            # A busy control carries no durable submission ID. Each accepted
            # invocation is a separate input, including two identical texts.
            key = f"{ref.session_id}/correction/{uuid.uuid4().hex}"
            try:
                keys = await asyncio.to_thread(target.reserve_correction, ref.session_id, key, text)
            except (OSError, sqlite3.Error) as exc:
                # Nothing reached the agent. The composer's refused-control path
                # can safely queue the input as an ordinary submission.
                raise AuthorityRefusal("storage_unavailable") from exc
            accepted = None
            try:
                result = await original(connection, ref, params, verb=verb)
                if result.get("status") == "redirected":
                    accepted = True
                elif result.get("status") == "rejected" or result.get("voice_stopped") is True:
                    accepted = False
                return result
            except AuthorityRefusal:
                accepted = False
                raise
            finally:
                try:
                    await asyncio.to_thread(target.finish_correction, keys, accepted)
                except (OSError, sqlite3.Error) as exc:
                    # Never turn an accepted native control into a client retry.
                    # The reservation stays in the ledger for reconciliation.
                    target.log(f"personal: correction receipt unresolved ({type(exc).__name__})")

        correct._dingtalk_redirect_targets = targets
        correct._dingtalk_original = original
        session_busy_controls.correct = correct

    identity = (str(mirror.home), mirror.binding["session_id"])
    targets[identity] = mirror
    mirror.log("personal: busy redirect capture enabled")

    def close():
        if targets.get(identity) is mirror:
            del targets[identity]
        current = session_busy_controls.correct
        if not targets and getattr(current, "_dingtalk_redirect_targets", None) is targets:
            session_busy_controls.correct = current._dingtalk_original

    return close
