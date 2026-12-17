"""Pause/Resume/Status from Telegram buttons."""
import logging
import threading
import unittest
from unittest.mock import patch

import info_kierowca_notifier.app as app
from info_kierowca_notifier import telegram_control, telegram_transport


CHAT = "12345"
NOW = 1_800_000_000


def message(text, chat_id=CHAT, date=NOW, update_id=1):
    return {"update_id": update_id,
            "message": {"chat": {"id": int(chat_id)}, "date": date, "text": text}}


class CommandParsingTests(unittest.TestCase):
    def test_buttons_and_slash_commands(self):
        for text, command in [("Pause", "pause"), ("/pause", "pause"), ("Resume", "resume"),
                              ("search", "resume"), ("Status", "status"), ("/start", "status"),
                              ("/pause@SomeBot", "pause")]:
            with self.subTest(text=text):
                self.assertEqual(telegram_control.command_of(message(text), CHAT, NOW), command)

    def test_other_chats_are_ignored(self):
        self.assertIsNone(telegram_control.command_of(message("Pause", chat_id="999"), CHAT, NOW))

    def test_old_presses_are_ignored(self):
        old = NOW - telegram_control.MAX_COMMAND_AGE_SECONDS - 1
        self.assertIsNone(telegram_control.command_of(message("Pause", date=old), CHAT, NOW))

    def test_other_text_and_malformed_updates_are_ignored(self):
        self.assertIsNone(telegram_control.command_of(message("hello"), CHAT, NOW))
        self.assertIsNone(telegram_control.command_of({"update_id": 2}, CHAT, NOW))
        self.assertIsNone(telegram_control.command_of({"message": {"chat": {"id": 12345}}}, CHAT, NOW))

    def test_keyboard_stays_under_the_input(self):
        keyboard = telegram_control.keyboard()
        labels = [b["text"] for row in keyboard["keyboard"] for b in row]
        self.assertEqual(labels, ["Pause", "Resume", "Status"])
        self.assertTrue(keyboard["is_persistent"])


class RunLoopTests(unittest.TestCase):
    ENV = {telegram_transport.TOKEN_ENV: "token", telegram_transport.CHAT_ID_ENV: CHAT}

    def test_runs_commands_and_advances_the_offset(self):
        stop = threading.Event()
        seen_offsets, commands = [], []
        batches = [("ok", [message("Pause", update_id=7), message("hi", update_id=8)]),
                   ("ok", [message("Resume", update_id=9)])]

        def fetch(token, offset):
            seen_offsets.append(offset)
            if not batches:
                stop.set()
                return "ok", []
            return batches.pop(0)

        telegram_control.run(stop, commands.append, logging.getLogger("t"), self.ENV,
                             fetch=fetch, clock=lambda: NOW)
        self.assertEqual(commands, ["pause", "resume"])
        self.assertEqual(seen_offsets, [None, 9, 10])

    def test_does_nothing_without_telegram(self):
        calls = []
        telegram_control.run(threading.Event(), calls.append, logging.getLogger("t"), {},
                             fetch=lambda *a: calls.append("fetch"))
        self.assertEqual(calls, [])

    def test_a_failing_command_does_not_stop_the_loop(self):
        stop = threading.Event()
        batches = [("ok", [message("Pause", update_id=1), message("Status", update_id=2)])]
        handled = []

        def on_command(command):
            handled.append(command)
            if command == "pause":
                raise RuntimeError("boom")

        def fetch(token, offset):
            if not batches:
                stop.set()
                return "ok", []
            return batches.pop(0)

        with self.assertLogs("t", level="ERROR"):
            telegram_control.run(stop, on_command, logging.getLogger("t"), self.ENV,
                                 fetch=fetch, clock=lambda: NOW)
        self.assertEqual(handled, ["pause", "status"])


class AppCommandTests(unittest.TestCase):
    def setUp(self):
        self.dash = {"message": "PORD Gdańsk — no earlier slot", "next_check_at": None}
        patches = [
            patch.object(app.AppHandler, "dash_status", self.dash, create=True),
            patch.object(app.AppHandler, "wake_event", threading.Event(), create=True),
            patch.object(app.notifier, "save_status"),
            patch.object(app.notifier, "set_paused"),
            patch.object(app.notifier, "clear_expired_rate_limit_status"),
            patch.object(app.telegram_transport, "send", return_value=(True, "")),
        ]
        self.mocks = [p.start() for p in patches]
        self.addCleanup(patch.stopall)
        self.set_paused, self.send = self.mocks[3], self.mocks[5]

    def test_pause_button_pauses_and_answers_with_the_buttons(self):
        with patch.object(app.notifier, "is_paused", return_value=True):
            app.telegram_command("pause")
        self.set_paused.assert_called_once_with(True)
        text = self.send.call_args.args[1]
        self.assertIn("Paused", text)
        self.assertIn("Searching: paused", text)
        self.assertEqual(self.send.call_args.kwargs["keyboard"], telegram_control.keyboard())

    def test_resume_button_resumes_with_a_check_now(self):
        with patch.object(app.notifier, "is_paused", return_value=False):
            app.telegram_command("resume")
        self.set_paused.assert_called_once_with(False)
        self.assertTrue(self.dash.get("force_check_now"))
        self.assertIn("Searching: on", self.send.call_args.args[1])

    def test_status_button_changes_nothing(self):
        with patch.object(app.notifier, "is_paused", return_value=False):
            app.telegram_command("status")
        self.set_paused.assert_not_called()
        self.assertIn("Last check: PORD Gdańsk", self.send.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
