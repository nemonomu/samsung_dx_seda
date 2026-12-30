@echo off
setlocal
cd /d "%~dp0"
if exist "%~dp0.venv\Scripts\python.exe" set "PATH=%~dp0.venv\Scripts;%PATH%"

rem Use this Python's CA bundle for urllib unless the operator supplied one.
if not defined SSL_CERT_FILE (
    for /f "delims=" %%I in ('python.exe -m certifi 2^>nul') do if exist "%%I" set "SSL_CERT_FILE=%%I"
)
if not defined SSL_CERT_FILE echo [SEDA] certifi unavailable, using system certificate defaults

rem Route all three product lines to test tables, regardless of inherited settings.
set "SEDA_DB_FINAL_TABLE_TV=public.casas_bahia_tv_retail_com_test"
set "SEDA_DB_FINAL_TABLE_REF=public.casas_bahia_ref_retail_com_test"
set "SEDA_DB_FINAL_TABLE_LDY=public.casas_bahia_ldy_retail_com_test"
set "SEDA_TEST_RUN=1"
set "SEDA_FORCE_DATED_RUN_ROOT=1"
set "DX_DDAY_RECEIPTS_DIR=%~dp0seda\data\test\receipts"
set "DX_COLUMN_EVIDENCE_DIR=%~dp0seda\data\test\column_evidence"
set "SEDA_RUN_LOG_FILE=%~dp0seda\casas_bahia\log\casas_bahia_test.log"

call "%~dp0run_casas_bahia_tv_ref_ldy_full.bat" %*
exit /b %errorlevel%
