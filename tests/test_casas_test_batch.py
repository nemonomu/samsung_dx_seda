"""Offline checks of the actual test BAT and its isolated destinations."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
CMD = Path(r"C:\Windows\System32\cmd.exe")


@unittest.skipUnless(os.name == "nt" and CMD.is_file(), "requires Windows CMD")
class TestBatch(unittest.TestCase):
    def test_batch_uses_active_python_ca_without_overriding_custom_ca(self):
        import certifi

        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            shutil.copyfile(ROOT / "test.bat", temp / "test.bat")
            (temp / "run_casas_bahia_tv_ref_ldy_full.bat").write_text(
                '@echo off\nif not "%SSL_CERT_FILE%"=="%EXPECTED_CA%" exit /b 1\nexit /b 0\n',
                encoding="ascii")
            for override in ("", str(temp / "custom bundle.pem")):
                env = {"SystemRoot": r"C:\Windows", "ComSpec": str(CMD),
                       "PATH": str(Path(sys.executable).parent) + r";C:\Windows\System32",
                       "EXPECTED_CA": override or certifi.where()}
                if override:
                    env["SSL_CERT_FILE"] = override
                result = subprocess.run([str(CMD), "/d", "/c", "call test.bat"], cwd=temp,
                                        env=env, capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_actual_batch_routes_all_lines_and_forwards_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            for name in ("test.bat", "run_casas_bahia_tv_ref_ldy_full.bat"):
                shutil.copyfile(ROOT / name, temp / name)
            capture = temp / "calls.txt"
            stub = temp / "python.bat"
            stub.write_text(
                '@echo off\n'
                '>> "%CAPTURE%" echo %* ^| sb=%SEDA_CASAS_BAHIA_SELENIUMBASE% ^| %SEDA_DB_FINAL_TABLE_TV% ^| %SEDA_DB_FINAL_TABLE_REF% ^| %SEDA_DB_FINAL_TABLE_LDY% ^| %SEDA_TEST_RUN% ^| %SEDA_FORCE_DATED_RUN_ROOT% ^| %SEDA_CASAS_BAHIA_LISTING_MODE%\n'
                'exit /b 0\n', encoding="ascii",
            )
            env = {
                "SystemRoot": r"C:\Windows", "WINDIR": r"C:\Windows",
                "ComSpec": str(CMD), "PATHEXT": ".BAT;.CMD;.EXE;.COM",
                "PATH": str(temp) + r";C:\Windows\System32;C:\Windows\System32\WindowsPowerShell\v1.0",
                "TEMP": str(temp), "TMP": str(temp), "CAPTURE": str(capture),
                "SEDA_DB_FINAL_TABLE_TV": "production.tv", "SEDA_RUNS_BASE": "production",
                "SEDA_RUN_ROOT": "production", "SEDA_FORCE_DATED_RUN_ROOT": "0",
            }
            result = subprocess.run([str(CMD), "/d", "/c", "call test.bat 4"], cwd=temp,
                                    env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            calls = capture.read_text().splitlines()
            self.assertEqual(len(calls), 3)
            for line, product in zip(calls, ("TV", "REF", "LDY")):
                self.assertIn(f"--product-line {product} --all", line)
                for target in ("tv", "ref", "ldy"):
                    self.assertIn(f"public.casas_bahia_{target}_retail_com_test", line)
                self.assertTrue(line.endswith("| 1 | 1 | 4"))
            capture.unlink()
            result = subprocess.run([str(CMD), "/d", "/c", "call test.bat"], cwd=temp,
                                    env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            calls = capture.read_text().splitlines()
            self.assertEqual(len(calls), 3)
            self.assertTrue(all(line.endswith("| 1 | 1 | 3") for line in calls))
            self.assertTrue(all("| sb=1 |" in line for line in calls))

    def test_resume_uses_only_test_run_files(self):
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            for name in ("test.bat", "run_casas_bahia_tv_ref_ldy_full.bat"):
                shutil.copyfile(ROOT / name, temp / name)
            tv = temp / "seda" / "data" / "test" / "casas_bahia" / "tv" / "20261215"
            for name in ("output/seda_final_targets.csv", "output/final_output_enriched.csv", "detail/trace/subcall_trace.csv"):
                path = tv / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture", encoding="ascii")
            (temp / "python.bat").write_text(
                '@echo off\n>> "%CAPTURE%" echo %* ^| %SEDA_DETAIL_TARGET_CSV%\nexit /b 0\n', encoding="ascii")
            capture = temp / "calls.txt"
            env = {"SystemRoot": r"C:\Windows", "WINDIR": r"C:\Windows", "ComSpec": str(CMD),
                   "PATHEXT": ".BAT;.CMD;.EXE;.COM", "TEMP": str(temp), "TMP": str(temp),
                   "CAPTURE": str(capture),
                   "PATH": str(temp) + r";C:\Windows\System32;C:\Windows\System32\WindowsPowerShell\v1.0"}
            result = subprocess.run([str(CMD), "/d", "/c", "call test.bat 4 --resume-tv-detail 20261215 10"],
                                    cwd=temp, env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            calls = capture.read_text().splitlines()
            self.assertEqual(len(calls), 3)
            self.assertIn("--product-line TV --from-step detail_enrichment --skip-local-cleanup", calls[0])
            self.assertIn(str(tv / "output" / "seda_final_targets.csv"), calls[0])
            self.assertIn("--product-line REF --all", calls[1])
            self.assertIn("--product-line LDY --all", calls[2])


class TestS3(unittest.TestCase):
    def test_test_run_separates_s3_by_line_and_day(self):
        from seda import step11_s3_sync
        with tempfile.TemporaryDirectory() as directory, \
             patch.dict(os.environ, {"SEDA_S3_DEST": "s3://bucket/prefix/", "SEDA_TEST_RUN": "1",
                                     "SEDA_PRODUCT_LINE": "REF", "SEDA_RUN_DATE": "20261215"}, clear=True), \
             patch.object(step11_s3_sync.subprocess, "call", return_value=0) as call:
            step11_s3_sync._main(Path(directory))
            self.assertEqual(call.call_args.args[0][4], "s3://bucket/prefix/test/casas_bahia/ref/20261215")

    def test_test_mode_ignores_production_overrides(self):
        with tempfile.TemporaryDirectory() as directory:
            env = {"SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
                   "SEDA_ENV_PATH": str(Path(directory) / "missing.env"), "SEDA_TEST_RUN": "1",
                   "SEDA_PRODUCT_LINE": "TV", "SEDA_DB_FINAL_TABLE_TV": "production.table",
                   "SEDA_FINAL_OUTPUT_CSV": "production.csv", "SEDA_DB_LOAD_CSV": "production.csv",
                   "SEDA_DETAIL_OUTPUT_CSV": "production.csv"}
            code = ("from seda.step00_config import *; "
                    "assert output_table() == 'public.casas_bahia_tv_retail_com_test'; "
                    "assert DEFAULT_RUNS_BASE == PACKAGE_DIR / 'data' / 'test'; "
                    "assert all(k not in os.environ for k in "
                    "['SEDA_FINAL_OUTPUT_CSV','SEDA_DB_LOAD_CSV','SEDA_DETAIL_OUTPUT_CSV']); "
                    "os.environ['SEDA_PRODUCT_LINE'] = 'UNKNOWN'; "
                    "\ntry: output_table()\nexcept ValueError: pass\nelse: raise AssertionError('fallback')")
            result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
