"""Pause, Resume and Status buttons in the Telegram chat the pushes go to.

Added 2026-12-17 by user request: to share the info-kierowca account with
another booking service by day and let this app search at night, the
user wanted to switch searching off and on from the phone without opening
the dashboard.

It uses the same bot and chat as ``telegram_transport`` and long-polls
``getUpdates``. Only messages from ``INFO_KIEROWCA_TELEGRAM_CHAT_ID`` count;
anything else is ignored without a reply. A command older than
``MAX_COMMAND_AGE_SECONDS`` is ignored too, so presses made while the app
was down don't all fire at once when it comes back.

As in ``telegram_transport``, the bot token is part of every request URL,
so no exception text goes into a log line.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

from info_kierowca_notifier import telegram_transport, tls_transport


POLL_TIMEOUT_SECONDS = 50
RETRY_SECONDS = 15
# A second consumer of the same bot (another getUpdates loop or a webhook)
# makes Telegram answer 409; wait longer before trying again.
CONFLICT_RETRY_SECONDS = 120
MAX_COMMAND_AGE_SECONDS = 600

PAUSE, RESUME, STATUS = "pause", "resume", "status"
COMMANDS = {
    "pause": PAUSE, "/pause": PAUSE, "stop": PAUSE, "/stop": PAUSE,
    "resume": RESUME, "/resume": RESUME, "search": RESUME, "/search": RESUME,
    "status": STATUS, "/status": STATUS, "/start": STATUS, "/menu": STATUS,
}


def keyboard():
    """The reply keyboard that stays under the chat's input field."""
    return {
        "keyboard": [[{"text": "Pause"}, {"text": "Resume"}], [{"text": "Status"}]],
        "resize_keyboard": True,
        "is_persistent": True,
    }


def command_of(update, chat_id, now):
    """The command an update carries, or None when it isn't one for us."""
    message = update.get("message") if isinstance(update, dict) else None
    if not isinstance(message, dict):
        return None
    chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
    if str(chat.get("id")) != str(chat_id):
        return None
    sent_at = message.get("date")
    if not isinstance(sent_at, (int, float)) or now - sent_at > MAX_COMMAND_AGE_SECONDS:
        return None
    text = message.get("text")
    if not isinstance(text, str):
        return None
    # "/pause@SomeBot" in a group addresses a bot by name.
    word = text.strip().lower().split("@", 1)[0]
    return COMMANDS.get(word)


def get_updates(token, offset, timeout=POLL_TIMEOUT_SECONDS):
    """(status, updates): status is "ok", "conflict" or "error"."""
    fields = {"timeout": timeout, "allowed_updates": ["message"]}
    if offset is not None:
        fields["offset"] = offset
    request = urllib.request.Request(
        f"{telegram_transport.API_URL}/bot{token}/getUpdates",
        data=json.dumps(fields).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST",
    )
    try:
        with tls_transport.urlopen(request, timeout=timeout + 15) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        return ("conflict" if error.code == 409 else "error"), []
    except Exception:
        return "error", []
    if not isinstance(body, dict) or not body.get("ok"):
        return "error", []
    result = body.get("result")
    return "ok", [u for u in result if isinstance(u, dict)] if isinstance(result, list) else []


def run(stop_event, on_command, logger, environ=None, *, fetch=get_updates, clock=time.time):
    """Answer commands until stop_event is set. on_command(name) does the work."""
    creds = telegram_transport.credentials(environ)
    if creds is None:
        return
    token, chat_id = creds
    logger.info("outcome=telegram_control_started")
    offset = None
    while not stop_event.is_set():
        status, updates = fetch(token, offset)
        if status != "ok":
            if status == "conflict":
                logger.info("outcome=telegram_control_conflict detail=another_consumer")
            stop_event.wait(CONFLICT_RETRY_SECONDS if status == "conflict" else RETRY_SECONDS)
            continue
        for update in updates:
            update_id = update.get("update_id")
            if isinstance(update_id, int):
                offset = update_id + 1
            command = command_of(update, chat_id, clock())
            if command is None:
                continue
            logger.info(f"outcome=telegram_command command={command}")
            try:
                on_command(command)
            except Exception:
                logger.exception("outcome=telegram_command_failed")
