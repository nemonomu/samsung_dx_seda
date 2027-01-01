@echo off
setlocal
set "MAGALU_PYTHON=C:\Python311\python.exe"
set "SEDA_TELEGRAM_RUN_SCOPE=all"

cd /d "%~dp0"

if not exist "%~dp0seda\magalu\log" mkdir "%~dp0seda\magalu\log"
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"') do set "SEDA_RUN_TIMESTAMP=%%i"
if not defined SEDA_MAGALU_PROFILE_ROOT set "SEDA_MAGALU_PROFILE_ROOT=C:/tmp/seda_magalu_profiles"
if not defined SEDA_MAGALU_BROWSER_PROFILE set "SEDA_MAGALU_BROWSER_PROFILE=C:/tmp/seda_magalu_profiles/run_magalu_tv_ref_ldy_%SEDA_RUN_TIMESTAMP%"
if not defined SEDA_MAGALU_PROFILE_CLEANUP set "SEDA_MAGALU_PROFILE_CLEANUP=1"
if not defined SEDA_MAGALU_PROFILE_RETENTION_HOURS set "SEDA_MAGALU_PROFILE_RETENTION_HOURS=48"
if not defined SEDA_STORAGE_MIN_FREE_GB set "SEDA_STORAGE_MIN_FREE_GB=2"
if not defined SEDA_RUN_LOG_FILE set "SEDA_RUN_LOG_FILE=%~dp0seda\magalu\log\magalu_tv_ref_ldy_full_%SEDA_RUN_TIMESTAMP%.log"
if not defined PYTHONUNBUFFERED set PYTHONUNBUFFERED=1
if not defined PYTHONIOENCODING set PYTHONIOENCODING=utf-8

rem Fixed SEDA collection destination; override inherited postal settings.
set "SEDA_POSTAL_CODE=01010-010"
set "SEDA_MAGALU_ZIP_CODE=%SEDA_POSTAL_CODE%"
set "SEDA_MAGALU_SHIPPING_ZIP_CODE=%SEDA_POSTAL_CODE%"
if not defined SEDA_TIMEOUT set SEDA_TIMEOUT=25
if not defined SEDA_FETCH_MODE set SEDA_FETCH_MODE=magalu_graphql_first
if not defined SEDA_MAGALU_LISTING_FETCH_MODE set SEDA_MAGALU_LISTING_FETCH_MODE=magalu_listing_graphql_zenrows
if not defined SEDA_MAGALU_LISTING_ALLOW_ZENROWS set SEDA_MAGALU_LISTING_ALLOW_ZENROWS=1
if not defined SEDA_MAGALU_LISTING_ZENROWS_GRAPHQL_FIRST set SEDA_MAGALU_LISTING_ZENROWS_GRAPHQL_FIRST=1
if not defined SEDA_ALLOW_ZENROWS set SEDA_ALLOW_ZENROWS=1
if not defined SEDA_ZENROWS_DRY_RUN set SEDA_ZENROWS_DRY_RUN=0
if not defined SEDA_MAGALU_ZENROWS_FIELD_FALLBACK set SEDA_MAGALU_ZENROWS_FIELD_FALLBACK=1
if not defined SEDA_MAGALU_ZENROWS_FIELD_PROFILE set SEDA_MAGALU_ZENROWS_FIELD_PROFILE=auto_custom_headers
if not defined SEDA_MAGALU_ZENROWS_FIELD_TIMEOUT set SEDA_MAGALU_ZENROWS_FIELD_TIMEOUT=90
if not defined SEDA_MAGALU_ZENROWS_FIELD_MAX_ITEMS set SEDA_MAGALU_ZENROWS_FIELD_MAX_ITEMS=25
if not defined SEDA_MAGALU_ZENROWS_FIELD_FAILURE_STREAK set SEDA_MAGALU_ZENROWS_FIELD_FAILURE_STREAK=3
if not defined SEDA_MAGALU_ZENROWS_FIELD_CHECKPOINT_EVERY set SEDA_MAGALU_ZENROWS_FIELD_CHECKPOINT_EVERY=5
if not defined SEDA_MAGALU_LISTING_ZENROWS_DRY_RUN set SEDA_MAGALU_LISTING_ZENROWS_DRY_RUN=0
if not defined SEDA_MAGALU_LISTING_ZENROWS_PROFILE set SEDA_MAGALU_LISTING_ZENROWS_PROFILE=premium_html
if not defined SEDA_MAGALU_LISTING_ZENROWS_TIMEOUT set SEDA_MAGALU_LISTING_ZENROWS_TIMEOUT=45
if not defined SEDA_MAGALU_LISTING_ZENROWS_FALLBACK_PROFILES set SEDA_MAGALU_LISTING_ZENROWS_FALLBACK_PROFILES=listing_next_data_js_wait
if not defined SEDA_MAGALU_LISTING_ZENROWS_FALLBACK_SLEEP_SECONDS set SEDA_MAGALU_LISTING_ZENROWS_FALLBACK_SLEEP_SECONDS=2
if not defined SEDA_MAGALU_LISTING_DEFERRED_RETRY_ROUNDS set SEDA_MAGALU_LISTING_DEFERRED_RETRY_ROUNDS=1
if not defined SEDA_MAGALU_LISTING_DEFERRED_RETRY_SLEEP_SECONDS set SEDA_MAGALU_LISTING_DEFERRED_RETRY_SLEEP_SECONDS=2
set SEDA_MAGALU_DETAIL_GRAPHQL=1
set SEDA_MAGALU_BROWSER_GRAPHQL=1
set SEDA_MAGALU_REVIEW_GRAPHQL=1
set SEDA_MAGALU_HTML_REQUESTS_FETCH=1
set SEDA_MAGALU_HTML_BROWSER_FALLBACK=0
set SEDA_MAGALU_PDP_NAV_FALLBACK=0
set SEDA_MAGALU_ZENROWS_DETAIL_FALLBACK=0
if not defined SEDA_MAGALU_ZENROWS_PDP_FALLBACK set SEDA_MAGALU_ZENROWS_PDP_FALLBACK=1
if not defined SEDA_MAGALU_ZENROWS_PDP_TIMEOUT set SEDA_MAGALU_ZENROWS_PDP_TIMEOUT=120
if not defined SEDA_MAGALU_LAST_KNOWN_DB_FALLBACK set SEDA_MAGALU_LAST_KNOWN_DB_FALLBACK=1
if not defined SEDA_MAGALU_LAST_KNOWN_HISTORY_LIMIT set SEDA_MAGALU_LAST_KNOWN_HISTORY_LIMIT=30
if not defined SEDA_MAGALU_LAST_KNOWN_DB_TIMEOUT_MS set SEDA_MAGALU_LAST_KNOWN_DB_TIMEOUT_MS=15000
if not defined SEDA_MAGALU_SEARCH_BROWSER_ATTEMPTS set SEDA_MAGALU_SEARCH_BROWSER_ATTEMPTS=1
REM listing payload wait: 10s (was 60s) so slow/failed search pages fail fast
if not defined SEDA_MAGALU_SEARCH_BROWSER_READY_TIMEOUT set SEDA_MAGALU_SEARCH_BROWSER_READY_TIMEOUT=10
if not defined SEDA_MAGALU_SEARCH_BROWSER_HTML_ATTEMPTS set SEDA_MAGALU_SEARCH_BROWSER_HTML_ATTEMPTS=3
if not defined SEDA_MAGALU_SEARCH_BROWSER_POLL_SECONDS set SEDA_MAGALU_SEARCH_BROWSER_POLL_SECONDS=0.5
if not defined SEDA_MAGALU_BROWSER_SEARCH_RECYCLE_ATTEMPTS set SEDA_MAGALU_BROWSER_SEARCH_RECYCLE_ATTEMPTS=1
if not defined SEDA_MAGALU_LISTING_FAIL_FAST set SEDA_MAGALU_LISTING_FAIL_FAST=1
if not defined SEDA_MAGALU_SEARCH_RETRIES set SEDA_MAGALU_SEARCH_RETRIES=0
if not defined SEDA_MAGALU_DETAIL_RETRIES set SEDA_MAGALU_DETAIL_RETRIES=0
if not defined SEDA_MAGALU_REVIEW_RETRIES set SEDA_MAGALU_REVIEW_RETRIES=0
if not defined SEDA_MAGALU_REVIEW_INITIAL_SLEEP_SECONDS set SEDA_MAGALU_REVIEW_INITIAL_SLEEP_SECONDS=0
if not defined SEDA_MAGALU_REVIEW_SLEEP_SECONDS set SEDA_MAGALU_REVIEW_SLEEP_SECONDS=0
if not defined SEDA_MAGALU_REVIEW_HTML_MAX_PAGES set SEDA_MAGALU_REVIEW_HTML_MAX_PAGES=10
if not defined SEDA_MAGALU_SHIPPING_BLANK_RETRY set SEDA_MAGALU_SHIPPING_BLANK_RETRY=0
if not defined SEDA_MAGALU_DETAIL_HTML_FALLBACK set SEDA_MAGALU_DETAIL_HTML_FALLBACK=0
REM more tolerant of transient block streaks (detail blank-retry backfill recovers stragglers)
if not defined SEDA_MAGALU_DETAIL_403_ABORT_THRESHOLD set SEDA_MAGALU_DETAIL_403_ABORT_THRESHOLD=10
if not defined SEDA_MAGALU_REVIEW_403_ABORT_THRESHOLD set SEDA_MAGALU_REVIEW_403_ABORT_THRESHOLD=10
if not defined SEDA_MAGALU_BROWSER_GRAPHQL_ATTEMPTS set SEDA_MAGALU_BROWSER_GRAPHQL_ATTEMPTS=3
if not defined SEDA_MAGALU_BROWSER_HTML_ATTEMPTS set SEDA_MAGALU_BROWSER_HTML_ATTEMPTS=1
REM anti-crash: disable count-based recycle (recycle -> navigation -> DrissionPage
REM crash), stretch age, and shorten graphql timeout for fast self-recovery
if not defined SEDA_MAGALU_BROWSER_MAX_USES set SEDA_MAGALU_BROWSER_MAX_USES=0
if not defined SEDA_MAGALU_BROWSER_MAX_AGE_SECONDS set SEDA_MAGALU_BROWSER_MAX_AGE_SECONDS=3600
if not defined SEDA_MAGALU_BROWSER_GRAPHQL_TIMEOUT set SEDA_MAGALU_BROWSER_GRAPHQL_TIMEOUT=25
REM parallel detail: N worker processes, each its own browser (port+profile). ~Nx
REM throughput. Lower to 2 if blocks/crashes increase; set 1 to disable.
if not defined SEDA_MAGALU_DETAIL_WORKERS set SEDA_MAGALU_DETAIL_WORKERS=3
if not defined SEDA_MAGALU_BROWSER_RESTART_SLEEP_SECONDS set SEDA_MAGALU_BROWSER_RESTART_SLEEP_SECONDS=2
if not defined SEDA_MAGALU_BROWSER_CLOSE_ON_EXIT set SEDA_MAGALU_BROWSER_CLOSE_ON_EXIT=1
set SEDA_MAGALU_SEARCH_FALLBACK_PAGE_SIZES=

call :log "[SEDA] log file: %SEDA_RUN_LOG_FILE%"
if not exist "%MAGALU_PYTHON%" (
    call :log "[SEDA] Python not found: %MAGALU_PYTHON%"
    exit /b 1
)
call :prepare_storage
if errorlevel 1 exit /b 1

call :log "[SEDA] Magalu TV full run started"
call "%MAGALU_PYTHON%" -m seda.magalu.magalu_orchestrator --product-line TV --all --skip-local-cleanup
if errorlevel 1 goto :failed_tv

call :log "[SEDA] Magalu REF full run started"
call "%MAGALU_PYTHON%" -m seda.magalu.magalu_orchestrator --product-line REF --all --skip-local-cleanup
if errorlevel 1 goto :failed_ref

call :log "[SEDA] Magalu LDY full run started"
call "%MAGALU_PYTHON%" -m seda.magalu.magalu_orchestrator --product-line LDY --all --skip-local-cleanup
if errorlevel 1 goto :failed_ldy

call :log "[SEDA] Magalu TV/REF/LDY full run completed"
exit /b 0

:log
echo %~1
>> "%SEDA_RUN_LOG_FILE%" echo %~1
exit /b 0

:failed_tv
call :log "[SEDA] Magalu TV full run failed"
exit /b 1

:failed_ref
call :log "[SEDA] Magalu REF full run failed"
exit /b 1

:failed_ldy
call :log "[SEDA] Magalu LDY full run failed"
exit /b 1

:prepare_storage
setlocal
set "SEDA_PRODUCT_LINE=TV"
set "SEDA_RETAILERS=magalu"
set "SEDA_ACTIVE_RETAILER=magalu"
set "SEDA_RUN_ROOT="
set "SEDA_LOCAL_CLEANUP=1"
set "SEDA_LOCAL_RETENTION_DAYS=3"
set "SEDA_LOCAL_CLEANUP_RETAILER=magalu"
call :log "[SEDA] pruning expired Magalu run data (retention: 3 days)"
call "%MAGALU_PYTHON%" -m seda.magalu.step12_local_cleanup >> "%SEDA_RUN_LOG_FILE%" 2>&1
if errorlevel 1 call :log "[SEDA] WARNING: run data cleanup incomplete; continuing to profile cleanup"
call :log "[SEDA] pruning stale Magalu profiles"
call "%MAGALU_PYTHON%" -m seda.magalu.profile_cleanup prepare >> "%SEDA_RUN_LOG_FILE%" 2>&1
if errorlevel 1 call :log "[SEDA] WARNING: profile preparation incomplete; checking capacity separately"
call :log "[SEDA] checking free disk space before collection"
call "%MAGALU_PYTHON%" -m seda.magalu.profile_cleanup capacity >> "%SEDA_RUN_LOG_FILE%" 2>&1
if errorlevel 1 (
    call :log "[SEDA] disk space insufficient or unavailable; collection was not started"
    endlocal
    exit /b 1
)
endlocal
exit /b 0
