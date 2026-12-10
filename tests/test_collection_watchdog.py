import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock
from unittest.mock import patch

from seda.common.collection_watchdog import observe
from seda.common.telegram_alerts import watch_collection_step


class CollectionWatchdogTests(unittest.TestCase):
    def test_handled_stop_has_one_sender_and_original_exit_code(self):
        helper = Mock()
        helper.write.return_value = True
        with (patch.dict(os.environ, {"SEDA_TELEGRAM_RUN_SCOPE": "all"}),
              patch("seda.common.telegram_alerts.Watchdog.start", return_value=helper),
              patch("seda.common.telegram_alerts.send_collection_notice") as parent_sender,
              self.assertRaises(SystemExit) as stopped):
            with watch_collection_step("casas_bahia", "LDY", "main_list", dry_run=False, log=Mock()):
                raise SystemExit(7)
        self.assertEqual(stopped.exception.code, 7)
        parent_sender.assert_not_called()
        self.assertEqual([args.args[0] for args in helper.write.call_args_list], ["stop", "done"])
        helper.close.assert_called_once()

    def test_normal_completion_and_handled_failure_do_not_duplicate_on_eof(self):
        for packets, expected in [
            ([["done", ""]], 0),
            ([["stop", ["리뷰 수집", "사용자 중단"]], ["done", ""]], 1),
            ([], 1),
        ]:
            stream = io.StringIO("".join(json.dumps(p) + "\n" for p in packets))
            notify = Mock()
            observe(stream, "LDY", "목록 수집", 60, notify, bytearray(1))
            self.assertEqual(notify.call_count, expected)
            if expected:
                self.assertEqual(notify.call_args.args[0], "LDY")
                self.assertEqual(notify.call_args.args[2], "수집 중단")

    def test_silent_worker_reports_one_delay_then_one_stop(self):
        read_fd, write_fd = os.pipe()
        messages = []
        delayed = threading.Event()

        def notify(product, stage, title, reason):
            messages.append((product, title))
            delayed.set()

        with os.fdopen(read_fd, "rb") as reader:
            thread = threading.Thread(target=observe, args=(
                reader, "LDY", "목록 수집", 0.05, notify, bytearray(1),
            ))
            thread.start()
            try:
                self.assertTrue(delayed.wait(3))
                time.sleep(0.15)
            finally:
                os.close(write_fd)
                thread.join(3)
        self.assertEqual(messages, [("LDY", "진행 지연"), ("LDY", "수집 중단")])

    @unittest.skipUnless(os.name == "nt", "Windows BAT launcher")
    def test_detached_watchdog_reports_abrupt_parent_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "test.log"
            env = dict(os.environ, SEDA_CASAS_ALL_WATCHDOG="1", SEDA_RUN_LOG_FILE=str(log),
                       SEDA_TELEGRAM_CONFIG_PATH=str(Path(directory) / "missing.json"),
                       SEDA_TELEGRAM_BOT_TOKEN="", SEDA_TELEGRAM_CHAT_ID="")
            program = (
                "import os\n"
                "from seda.common.collection_watchdog import Watchdog\n"
                "w = Watchdog.start('casas_bahia', 'ALL', 'LDY', 'listing')\n"
                "assert w is not None\n"
                "os._exit(23)\n"
            )
            result = subprocess.run([sys.executable, "-c", program], env=env, timeout=10)
            self.assertEqual(result.returncode, 23)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if log.exists() and "수집 중단" in log.read_text(encoding="utf-8"):
                    break
                time.sleep(0.05)
            self.assertEqual(log.read_text(encoding="utf-8").count("watchdog LDY listing 수집 중단"), 1)
