import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

from seda.common import orchestrator, retailer_runner, telegram_alerts


class TelegramCollectionAlertsTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ, {
            "SEDA_RUN_ROOT": "C:/test/run",
            "SEDA_TELEGRAM_BOT_TOKEN": "123:test-token",
            "SEDA_TELEGRAM_CHAT_ID": "456",
            "SEDA_TELEGRAM_RUN_SCOPE": "standalone",
        }, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        usage = patch.object(orchestrator, "start_zenrows_usage_execution")
        usage.start()
        self.addCleanup(usage.stop)
        sender = patch.object(telegram_alerts, "_send")
        self.send = sender.start()
        self.addCleanup(sender.stop)

    def run_pipeline(self, retailer, product, step, run, *flags):
        argv = [retailer, "--product-line", product, step, *flags]
        with (
            patch("sys.argv", argv),
            patch.object(orchestrator, "run_module", side_effect=run),
        ):
            orchestrator.run_retailer_orchestrator(retailer, f"seda.{retailer}", "test")

    def test_all_reports_each_stopped_product_once(self):
        os.environ["SEDA_TELEGRAM_RUN_SCOPE"] = "all"
        os.environ["SEDA_CASAS_BAHIA_LISTING_MODE"] = "3"

        def fail(*args, **kwargs):
            telegram_alerts.record_collection_output(
                "[run] in_process seda.casas_bahia.step03_bsr_list run_id=bsr"
            )
            telegram_alerts.record_collection_output(
                "requests.exceptions.HTTPError: 404 Client Error for url: private"
            )
            return 7

        for product in ("REF", "LDY"):
            with self.assertRaises(SystemExit) as stopped:
                self.run_pipeline("casas_bahia", product, "--all", fail)
            self.assertEqual(stopped.exception.code, 7)

        messages = [call.args[2] for call in self.send.call_args_list]
        self.assertEqual(messages, [
            f"🛑 [SEDA ALL · Casas Bahia · {product}] 수집 중단\n인기 상품 목록 수집 · HTTP 404"
            for product in ("REF", "LDY")
        ])

    def test_standalone_interrupt_preserves_keyboard_interrupt(self):
        def interrupt(*args, **kwargs):
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.run_pipeline("magalu", "TV", "main_list", interrupt)
        self.send.assert_called_once_with(
            "123:test-token", "456",
            "🛑 [SEDA 단독 · Magalu · TV] 수집 중단\n목록 수집 · 사용자 중단 (Ctrl+C)",
        )

    def test_all_sends_one_success_per_product_after_last_step(self):
        os.environ["SEDA_TELEGRAM_RUN_SCOPE"] = "all"
        os.environ["SEDA_CASAS_BAHIA_LISTING_MODE"] = "3"
        with patch.object(orchestrator, "assert_detail_publish_complete"):
            for product in ("TV", "REF", "LDY"):
                self.send.reset_mock()
                modules = []

                def complete(module, **kwargs):
                    self.send.assert_not_called()
                    modules.append(module)
                    return 0

                self.run_pipeline("casas_bahia", product, "--all", complete)
                self.assertEqual(modules[0], "seda.casas_bahia.listing_worker")
                self.assertEqual([m.split(".")[-1] for m in modules[-3:]], [
                    "step14_db_load", "step10_status_check", "step12_local_cleanup",
                ])
                self.send.assert_called_once_with(
                    "123:test-token", "456", f"✅ [SEDA ALL · Casas Bahia · {product}] 수집 성공",
                )

    def test_standalone_success_and_resumed_collection(self):
        with patch.object(orchestrator, "assert_detail_publish_complete"):
            self.run_pipeline("magalu", "REF", "--all", lambda *a, **kw: 0)
            self.send.assert_called_once_with(
                "123:test-token", "456", "✅ [SEDA 단독 · Magalu · REF] 수집 성공",
            )
            self.send.reset_mock()
            os.environ["SEDA_TELEGRAM_RUN_SCOPE"] = "all"
            self.run_pipeline("casas_bahia", "TV", "--from-step", lambda *a, **kw: 0,
                              "detail_enrichment", "--skip-local-cleanup")
            self.send.assert_called_once_with(
                "123:test-token", "456", "✅ [SEDA ALL · Casas Bahia · TV] 수집 성공",
            )

    def test_late_failure_never_reports_success(self):
        for failed in ("step14_db_load", "step10_status_check", "step12_local_cleanup"):
            with self.subTest(failed=failed), patch.object(orchestrator, "assert_detail_publish_complete"):
                with self.assertRaises(SystemExit) as stopped:
                    self.run_pipeline("magalu", "TV", "--all",
                                      lambda module, **kw: 7 if module.endswith(failed) else 0)
                self.assertEqual(stopped.exception.code, 7)
                self.send.assert_not_called()

    def test_success_notification_failure_does_not_fail_run(self):
        self.send.side_effect = OSError("transport failed")
        with patch.object(orchestrator, "assert_detail_publish_complete"):
            self.run_pipeline("magalu", "TV", "--all", lambda *a, **kw: 0)
        self.send.assert_called_once()

    def test_single_step_dry_run_and_post_collection_only_are_silent(self):
        def recover(*args, **kwargs):
            telegram_alerts.record_collection_output("TimeoutError: recovered")
            return 0

        self.run_pipeline("magalu", "TV", "main_list", recover)
        self.run_pipeline("magalu", "TV", "--all", recover, "--dry-run")
        with patch.object(orchestrator, "assert_detail_publish_complete"):
            self.run_pipeline("magalu", "TV", "--from-step", recover, "db_load")
        with self.assertRaises(SystemExit):
            self.run_pipeline("magalu", "TV", "main_list", lambda *a, **kw: 1, "--dry-run")
        with self.assertRaises(SystemExit):
            self.run_pipeline("magalu", "TV", "status_check", lambda *a, **kw: 1)
        self.send.assert_not_called()

    def test_delivery_failure_preserves_collection_exit_code(self):
        self.send.side_effect = OSError("transport failed")
        with self.assertRaises(SystemExit) as stopped:
            self.run_pipeline("magalu", "LDY", "main_list", lambda *a, **kw: 19)
        self.assertEqual(stopped.exception.code, 19)
        self.send.assert_called_once()

    def test_invalid_json_preserves_collection_exit_code(self):
        del os.environ["SEDA_TELEGRAM_CHAT_ID"]
        with TemporaryDirectory() as temp:
            config_path = Path(temp) / "telegram_config.json"
            config_path.write_text("{invalid", encoding="utf-8")
            os.environ["SEDA_TELEGRAM_CONFIG_PATH"] = str(config_path)
            with self.assertRaises(SystemExit) as stopped:
                self.run_pipeline("magalu", "LDY", "main_list", lambda *a, **kw: 19)
        self.assertEqual(stopped.exception.code, 19)
        self.send.assert_not_called()

    def test_missing_configuration_skips_delivery(self):
        del os.environ["SEDA_TELEGRAM_CHAT_ID"]
        with TemporaryDirectory() as temp:
            os.environ["SEDA_TELEGRAM_CONFIG_PATH"] = str(Path(temp) / "missing.json")
            with self.assertRaises(SystemExit) as stopped:
                self.run_pipeline("casas_bahia", "TV", "main_list", lambda *a, **kw: 5)
        self.assertEqual(stopped.exception.code, 5)
        self.send.assert_not_called()

    def test_carrefour_style_json_supplies_credentials(self):
        del os.environ["SEDA_TELEGRAM_BOT_TOKEN"]
        del os.environ["SEDA_TELEGRAM_CHAT_ID"]
        with TemporaryDirectory() as temp:
            config_path = Path(temp) / "telegram_config.json"
            config_path.write_text('{"token": "123:json-test", "chat_id": -567}', encoding="utf-8-sig")
            os.environ["SEDA_TELEGRAM_CONFIG_PATH"] = str(config_path)
            with self.assertRaises(SystemExit):
                self.run_pipeline("magalu", "TV", "main_list", lambda *a, **kw: 5)
        self.send.assert_called_once()
        self.assertEqual(self.send.call_args.args[:2], ("123:json-test", "-567"))

    def test_falls_back_to_carrefour_json_when_seda_json_is_absent(self):
        del os.environ["SEDA_TELEGRAM_BOT_TOKEN"]
        del os.environ["SEDA_TELEGRAM_CHAT_ID"]
        with TemporaryDirectory() as temp:
            config_path = Path(temp) / "telegram_config.json"
            config_path.write_text('{"token": "123:shared-test", "chat_id": "890"}', encoding="utf-8")
            with (
                patch.object(telegram_alerts, "DEFAULT_CONFIG", Path(temp) / "missing.json"),
                patch.object(telegram_alerts, "CARREFOUR_CONFIG", config_path),
                self.assertRaises(SystemExit),
            ):
                self.run_pipeline("casas_bahia", "REF", "main_list", lambda *a, **kw: 5)
        self.send.assert_called_once()
        self.assertEqual(self.send.call_args.args[:2], ("123:shared-test", "890"))

    def test_pipeline_without_retailer_batch_scope_is_silent(self):
        del os.environ["SEDA_TELEGRAM_RUN_SCOPE"]
        with patch.object(orchestrator, "assert_detail_publish_complete"):
            self.run_pipeline("magalu", "TV", "--all", lambda *a, **kw: 0)
        with self.assertRaises(SystemExit):
            self.run_pipeline("magalu", "TV", "main_list", lambda *a, **kw: 5)
        self.send.assert_not_called()


class TelegramTransportTests(unittest.TestCase):
    def test_sends_post_with_chat_and_text(self):
        with patch.object(telegram_alerts, "urlopen", return_value=io.BytesIO(b'{"ok": true}')) as open_url:
            telegram_alerts._send("123:test-token", "456", "수집 중단")

        request = open_url.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.telegram.org/bot123:test-token/sendMessage")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(parse_qs(request.data.decode("utf-8")), {"chat_id": ["456"], "text": ["수집 중단"]})

    def test_output_observer_failure_preserves_child_output_and_success(self):
        output = "first output line\nsecond output line\n"
        with (
            TemporaryDirectory() as temp,
            patch.object(retailer_runner.subprocess, "Popen") as popen,
            patch.object(retailer_runner, "record_collection_output", side_effect=RuntimeError) as observe,
        ):
            process = popen.return_value
            process.stdout = io.StringIO(output)
            process.wait.return_value = 0
            log_path = Path(temp) / "collection.log"

            code = retailer_runner._call_with_live_log(["test-child"], {}, log_path)

            self.assertEqual(code, 0)
            self.assertEqual(log_path.read_text(encoding="utf-8"), output)
        process.wait.assert_called_once()
        observe.assert_called_once_with("first output line\n")
