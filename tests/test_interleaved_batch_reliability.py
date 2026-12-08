"""Exercise the combined BAT with fake Python commands, without collecting data."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "run_magalu_casas_interleaved_tv_ref_ldy_full.bat"
CMD = Path(r"C:\Windows\System32\cmd.exe")
STAGES = [
    ("seda.magalu.magalu_orchestrator", "TV"),
    ("seda.casas_bahia.casas_bahia_orchestrator", "TV"),
    ("seda.magalu.magalu_orchestrator", "REF"),
    ("seda.casas_bahia.casas_bahia_orchestrator", "REF"),
    ("seda.magalu.magalu_orchestrator", "LDY"),
    ("seda.casas_bahia.casas_bahia_orchestrator", "LDY"),
]


@unittest.skipUnless(os.name == "nt" and CMD.is_file(), "requires Windows CMD")
class InterleavedBatchReliabilityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="seda combined ", dir=SOURCE.parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        shutil.copyfile(SOURCE, self.root / SOURCE.name)
        stub = self.root / "stub"
        stub.mkdir()
        (stub / "python.bat").write_text(
            '@echo off\n'
            '>> "%HARNESS_CAPTURE%" echo %~2:%~4:%~3\n'
            'if /i "%~2:%~4"=="%HARNESS_FAIL%" exit /b 7\n'
            'if /i "%~2:%~3"=="%HARNESS_FAIL%" exit /b 7\n'
            'exit /b 0\n',
            encoding="ascii",
        )
        self.log = self.root / "combined.log"
        self.capture = self.root / "calls.txt"
        self.env = {
            "SystemRoot": r"C:\Windows",
            "WINDIR": r"C:\Windows",
            "ComSpec": str(CMD),
            "PATH": str(stub) + r";C:\Windows\System32;C:\Windows\System32\WindowsPowerShell\v1.0",
            "PATHEXT": ".BAT;.CMD;.EXE;.COM",
            "TEMP": str(self.root),
            "TMP": str(self.root),
            "SEDA_RUN_LOG_FILE": str(self.log),
            "HARNESS_CAPTURE": str(self.capture),
            "HARNESS_FAIL": "none",
        }

    def run_batch(self, failure="none"):
        self.env["HARNESS_FAIL"] = failure
        result = subprocess.run(
            [str(CMD), "/d", "/c", "call " + SOURCE.name],
            cwd=self.root, env=self.env, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=45,
        )
        calls = self.capture.read_text(encoding="utf-8").splitlines()
        log = self.log.read_text(encoding="utf-8")
        return result, calls, log

    def test_success_runs_all_stages_and_records_results(self):
        result, calls, log = self.run_batch()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(calls), 9)
        self.assertTrue(calls[-1].startswith("seda.magalu.profile_cleanup:"))
        self.assertEqual(log.count("full run completed"), 7)

    def test_default_log_is_created_for_scheduled_runs(self):
        del self.env["SEDA_RUN_LOG_FILE"]
        result = subprocess.run(
            [str(CMD), "/d", "/c", "call " + SOURCE.name],
            cwd=self.root, env=self.env, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=45,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        logs = list((self.root / "seda" / "casas_bahia" / "log").glob("magalu_casas_tv_ref_ldy_*.log"))
        self.assertEqual(len(logs), 1)
        self.assertIn("Casas Bahia LDY full run completed", logs[0].read_text(encoding="utf-8"))

    def test_each_stage_failure_still_runs_all_other_stages(self):
        for module, product in STAGES:
            with self.subTest(module=module, product=product):
                self.capture.unlink(missing_ok=True)
                self.log.unlink(missing_ok=True)
                result, calls, log = self.run_batch(f"{module}:{product}")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(len(calls), 9)
                for expected_module, expected_product in STAGES:
                    self.assertTrue(any(call.startswith(f"{expected_module}:{expected_product}:") for call in calls))
                self.assertIn(f"{product} full run failed exit=7", log)
                self.assertIn("full run failed", log)

    def test_storage_failure_prevents_collection_but_finalizes(self):
        result, calls, log = self.run_batch("seda.magalu.profile_cleanup:prepare")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(calls), 3)
        self.assertFalse(any("orchestrator" in call for call in calls))
        self.assertIn("storage preparation failed", log)
        self.assertIn("profile_cleanup::finalize", calls[-1])

    def test_cleanup_failure_is_not_reported_as_success(self):
        result, calls, log = self.run_batch("seda.magalu.profile_cleanup:finalize")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(calls), 9)
        self.assertIn("profile cleanup failed", log)


if __name__ == "__main__":
    unittest.main()
