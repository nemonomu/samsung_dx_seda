"""Run the Casas BATs in CMD. Substitute a dry-run interpreter, never a live crawl."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
CMD = Path(r"C:\Windows\System32\cmd.exe")
ALL = "run_casas_bahia_tv_ref_ldy_full.bat"
LINES = ("TV", "REF", "LDY")


def isolated_env(temp):
    return {
        "SystemRoot": r"C:\Windows", "WINDIR": r"C:\Windows", "ComSpec": str(CMD),
        "PATHEXT": ".BAT;.CMD;.EXE;.COM", "TEMP": str(temp), "TMP": str(temp),
        "PATH": str(temp) + r";C:\Windows\System32;C:\Windows\System32\WindowsPowerShell\v1.0",
        "SEDA_ENV_PATH": str(temp / "no.env"), "PYTHONPATH": str(ROOT),
        "PYTHONUTF8": "1", "SEDA_DB_FINAL_TABLE_TV": "production.table",
        "SEDA_RUN_ROOT": "production", "SEDA_FORCE_DATED_RUN_ROOT": "0",
        "SEDA_CASAS_BAHIA_LAST_KNOWN_DB_FALLBACK": "1", "SEDA_S3_DEST": "s3://example",
        "SEDA_RUN_LOG_FILE": str(temp / "run.log"), "SEDA_RUN_DATE": "20261215",
    }


@pytest.fixture
def launcher(tmp_path):
    if not CMD.is_file():
        pytest.skip("requires Windows CMD")
    # Only the BAT is copied. Every Python invocation is restricted to --dry-run.
    (tmp_path / "python.bat").write_text(
        '@echo off\n'
        '>> calls.txt echo %* ^| %SEDA_TEST_RUN% ^| %SEDA_CASAS_BAHIA_LISTING_MODE% ^| %SEDA_CASAS_BAHIA_SELENIUMBASE% ^| %SEDA_DETAIL_TARGET_CSV%\n'
        'if not "%~2"=="seda.casas_bahia.casas_bahia_orchestrator" exit /b 88\n'
        f'"{sys.executable}" %* --dry-run\nexit /b %errorlevel%\n', encoding="utf-8")

    def run(name, args=""):
        shutil.copyfile(ROOT / name, tmp_path / name)
        result = subprocess.run([str(CMD), "/d", "/c", f"call {name} {args}"], cwd=tmp_path,
                                env=isolated_env(tmp_path), capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=60)
        assert result.returncode == 0, result.stdout + result.stderr
        return (tmp_path / "calls.txt").read_text().splitlines(), result.stdout
    return run


@pytest.mark.parametrize("line", [*LINES, "ALL"])
@pytest.mark.parametrize("csv_only", [True, False])
def test_standalone_and_combined_storage(launcher, line, csv_only):
    name = ALL if line == "ALL" else f"run_casas_bahia_{line.lower()}_full.bat"
    calls, log = launcher(name, "--csv-only" if csv_only else "")
    expected = LINES if line == "ALL" else [line]
    assert len(calls) == len(expected)
    for call, product in zip(calls, expected):
        assert f"--product-line {product} --all" in call
        assert ("| 1 | 3 | 1 |" if csv_only else "|  | 3 | 1 |") in call
    assert log.count("step15_final_output") == log.count("step16_field_audit") == len(expected)
    for step in ("step11_s3_sync", "step13_db_prepare", "step14_db_load", "step10_status_check", "step12_local_cleanup"):
        assert log.count(step) == (0 if csv_only else len(expected)), (step, log)


def test_csv_resume_stays_in_test_folder(launcher, tmp_path):
    tv = tmp_path / "seda/data/test/casas_bahia/tv/20261215"
    for relative in ("output/seda_final_targets.csv", "output/final_output_enriched.csv", "detail/trace/subcall_trace.csv"):
        path = tv / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture", encoding="ascii")
    calls, log = launcher(ALL, "--csv-only 4 --resume-tv-detail 20261215 10")
    assert len(calls) == 3 and all("| 1 | 4 | 1 |" in call for call in calls)
    assert "--product-line TV --from-step detail_enrichment" in calls[0]
    assert str(tv / "output/seda_final_targets.csv") in calls[0]
    assert "--product-line REF --all" in calls[1] and "--product-line LDY --all" in calls[2]
    assert "db_load" not in log and log.count("step15_final_output") == 3


def test_csv_only_blocks_direct_s3_sync(tmp_path):
    from seda import step11_s3_sync
    with patch.dict(os.environ, {"SEDA_S3_DEST": "s3://example", "SEDA_TEST_RUN": "1"}), \
         patch.object(step11_s3_sync.subprocess, "call") as call:
        step11_s3_sync._main(tmp_path)
        call.assert_not_called()
    assert not json.loads((tmp_path / "s3/manifest_s3_sync.json").read_text())["synced"]


@pytest.mark.parametrize("line", LINES)
def test_csv_only_writes_the_normal_product_columns(tmp_path, monkeypatch, line):
    from seda import step00_config as config, step15_final_output as final, step16_field_audit as audit
    for key, value in dict(TEST_RUN="1", PRODUCT_LINE=line, ACTIVE_RETAILER="casas_bahia",
                           CASAS_BAHIA_LISTING_MODE="3", CASAS_BAHIA_SELENIUMBASE="1",
                           CASAS_BAHIA_LAST_KNOWN_DB_FALLBACK="0", TRANSLATE_OUTPUT="0",
                           TARGET_SIZE="300", BSR_TARGET_SIZE="100").items():
        monkeypatch.setenv("SEDA_" + key, value)
    for key in ("DX_COLUMN_EVIDENCE_DIR", "SEDA_FINAL_SOURCE_CSV", "SEDA_FINAL_OUTPUT_CSV",
                "SEDA_FINAL_MANIFEST_JSON", "SEDA_DETAIL_TARGET_CSV"):
        monkeypatch.delenv(key, raising=False)
    root = tmp_path / "test" / "casas_bahia" / line.lower() / "20261215"
    rows = [dict(retailer="Casas Bahia", product_line=line, item=str(i),
                 product_url=f"https://www.casasbahia.com.br/product/p/{i}",
                 main_rank=i if i <= 300 else "", bsr_rank=i-205 if i > 205 else "")
            for i in range(1, 306)]
    for name in ("seda_final_targets.csv", "final_output_enriched.csv"):
        config.write_csv(root / "output" / name, rows)
    final._main(root)
    audit._main(root)
    output = config.read_csv(root / "output/final_output.csv")
    assert list(output[0]) == final.final_output_columns(line)
    assert len(output) == 305 and {r["product"] for r in output} == {line}
    assert [int(r["main_rank"]) for r in output if r["main_rank"]] == list(range(1, 301))
    assert [int(r["bsr_rank"]) for r in output if r["bsr_rank"]] == list(range(1, 101))
    assert not (root / "db").exists() and not (root / "s3").exists()


@pytest.mark.parametrize("custom_cert", ["", "custom.pem"])
def test_csv_only_ignores_operational_overrides(tmp_path, custom_cert):
    env = dict(isolated_env(tmp_path), SEDA_TEST_RUN="1", SSL_CERT_FILE=custom_cert,
               SEDA_FINAL_OUTPUT_CSV="production.csv", SEDA_DB_LOAD_CSV="production.csv",
               SEDA_DETAIL_OUTPUT_CSV="production.csv", SEDA_REVIEW20_SOURCE_CSV="production.csv")
    result = subprocess.run([sys.executable, "-c", """
import certifi
from seda.step00_config import *
assert os.environ['SSL_CERT_FILE'] == (sys.argv[1] or certifi.where())
assert DEFAULT_RUNS_BASE == PACKAGE_DIR / 'data' / 'test'
assert os.environ['SEDA_CASAS_BAHIA_LAST_KNOWN_DB_FALLBACK'] == '0'
assert all(k not in os.environ for k in ('SEDA_RUN_ROOT', 'SEDA_FINAL_OUTPUT_CSV', 'SEDA_DB_LOAD_CSV',
                                         'SEDA_REVIEW20_SOURCE_CSV', 'SEDA_DETAIL_OUTPUT_CSV'))
for function in (output_table, db_connect):
    try: function()
    except RuntimeError as exc: assert 'CSV-only' in str(exc)
    else: raise AssertionError('unexpected database access')
""", custom_cert], cwd=ROOT, env=env, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
