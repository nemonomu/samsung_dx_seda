"""Best-effort Telegram notices for collection issues and completed runs."""

from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from seda.common.collection_watchdog import Watchdog


COLLECTION_STEPS = {
    "main_list": "목록 수집",
    "main_targets": "목록 수집 대상 정리",
    "bsr_list": "인기 상품 목록 수집",
    "bsr_rank": "인기 상품 순위 정리",
    "final_targets": "상세 수집 대상 정리",
    "detail_enrichment": "상세 수집",
    "freight_cdp_backfill": "배송 정보 수집",
    "review20": "리뷰 수집",
    "listing_discount_backfill": "할인 정보 수집",
}
RETAILERS = {"casas_bahia": "Casas Bahia", "magalu": "Magalu"}
RUN_SCOPES = {"all": "ALL", "standalone": "단독"}
DEFAULT_CONFIG = Path(__file__).resolve().parents[2] / "telegram_config.json"
CARREFOUR_CONFIG = (
    DEFAULT_CONFIG.parent.parent / "samsung_dx_45" / "crawlers" / "SEIB" / "carrefour" / "telegram_config.json"
)
SHARED_LISTING_STEPS = {
    "step01_main_list": "main_list",
    "step02_main_targets": "main_targets",
    "step03_bsr_list": "bsr_list",
}
INTERRUPT_CODES = {-2, 130, -1073741510, 3221225786}
_active_step = ContextVar("telegram_collection_step", default=None)
_worker_step = re.compile(r"\[run\] in_process seda\.casas_bahia\.(\w+) run_id=")
_http_error = re.compile(r"(?:[\w.]+\.)?HTTPError: (?:HTTP Error )?([45]\d{2})(?:[: ]|$)")
_timeout_error = re.compile(r"(?:[\w.]+\.)?(?:TimeoutError|ReadTimeout|ConnectTimeout):")
_navigation_error = re.compile(r"(?:[\w.]+\.)?Error: Page\.(?:goto|reload): (?:net::ERR_[A-Z_]+|Navigation failed)")
_incomplete_listing = re.compile(r"\[seda\] (?:main|bsr) (?:Casas Bahia|Magalu) listing incomplete\b")


def record_collection_output(line):
    """Retain only allowlisted stage labels and reasons from the live console."""
    state = _active_step.get()
    if state is None:
        return
    worker_step = _worker_step.match(line)
    if worker_step and worker_step[1] in SHARED_LISTING_STEPS:
        state["stage"] = COLLECTION_STEPS[SHARED_LISTING_STEPS[worker_step[1]]]
        state["reason"] = None
        if state["watchdog"]:
            state["watchdog"].write("progress", state["stage"])
        return
    if state["watchdog"]:
        state["watchdog"].activity()
    http_error = _http_error.match(line)
    if http_error:
        state["reason"] = f"HTTP {http_error[1]}"
    elif _timeout_error.match(line):
        state["reason"] = "응답 시간 초과"
    elif _navigation_error.match(line):
        state["reason"] = "페이지 열기 실패"
    elif _incomplete_listing.match(line) and state["reason"] is None:
        state["reason"] = "필수 목록 페이지 수집 실패"


@contextmanager
def watch_collection_step(retailer, product_line, step, *, dry_run, log):
    scope = RUN_SCOPES.get(os.getenv("SEDA_TELEGRAM_RUN_SCOPE"))
    if dry_run or scope is None or (step != "shared_listing" and step not in COLLECTION_STEPS):
        yield
        return
    state = {"stage": COLLECTION_STEPS.get(step, "목록 수집"), "reason": None}
    watchdog = Watchdog.start(retailer, scope, product_line, state["stage"])
    state["watchdog"] = watchdog

    def stopped(reason):
        if watchdog and watchdog.write("stop", [state["stage"], reason]):
            return
        send_collection_notice(scope, retailer, product_line, state["stage"], reason, log)

    active = _active_step.set(state)
    try:
        yield
    except KeyboardInterrupt:
        stopped("사용자 중단 (Ctrl+C)")
        raise
    except SystemExit as exc:
        if isinstance(exc.code, int) and exc.code in INTERRUPT_CODES:
            reason = "사용자 중단 (Ctrl+C)"
        elif isinstance(exc.code, int):
            reason = state["reason"] or f"수집 프로세스 비정상 종료 (종료 코드 {exc.code})"
        else:
            reason = state["reason"] or "수집 단계 오류"
        if exc.code is not None and exc.code != 0:
            stopped(reason)
        raise
    except Exception as exc:
        reason = "응답 시간 초과" if isinstance(exc, TimeoutError) else "수집 단계 오류"
        stopped(reason)
        raise
    finally:
        if watchdog:
            watchdog.write("done")
            watchdog.close()
        _active_step.reset(active)


def _credentials():
    token = os.getenv("SEDA_TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("SEDA_TELEGRAM_CHAT_ID", "").strip()
    if token and chat_id:
        return token, chat_id
    override = os.getenv("SEDA_TELEGRAM_CONFIG_PATH", "").strip()
    if override:
        path = Path(override).resolve()
    else:
        path = (DEFAULT_CONFIG if DEFAULT_CONFIG.is_file() else CARREFOUR_CONFIG).resolve()
    if path.suffix.lower() != ".json":
        raise ValueError("Telegram configuration must be a JSON file")
    if not path.is_file():
        return "", ""
    with path.open(encoding="utf-8-sig") as config_file:
        config = json.load(config_file)
    token = config.get("token")
    chat_id = config.get("chat_id")
    return token.strip() if isinstance(token, str) else "", str(chat_id or "").strip()


def notify_collection_success(retailer, product_line, steps, log):
    scope = RUN_SCOPES.get(os.getenv("SEDA_TELEGRAM_RUN_SCOPE"))
    if scope and any(step.name in COLLECTION_STEPS for step in steps):
        _send_notice(scope, retailer, product_line, "✅", "수집 성공", log)


def send_collection_notice(scope, retailer, product_line, stage, reason, log, title="수집 중단"):
    icon = "⚠️" if title == "진행 지연" else "🛑"
    _send_notice(scope, retailer, product_line, icon, f"{title}\n{stage} · {reason}", log)


def _send_notice(scope, retailer, product_line, icon, text, log):
    try:
        token, chat_id = _credentials()
        if not token or not chat_id:
            status = "not_configured"
        else:
            product = product_line if product_line in {"TV", "REF", "LDY"} else "기타"
            message = f"{icon} [SEDA {scope} · {RETAILERS[retailer]} · {product}] {text}"
            _send(token, chat_id, message)
            status = "sent"
    except (Exception, KeyboardInterrupt):
        status = "send_failed"
    try:
        log(f"[telegram] {status}")
    except (Exception, KeyboardInterrupt):
        pass


def _send(token, chat_id, message):
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise ValueError("invalid Telegram token format")
    request = Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=urlencode({"chat_id": chat_id, "text": message}).encode("utf-8"),
        method="POST",
    )
    with urlopen(request, timeout=8) as response:
        if json.load(response).get("ok") is not True:
            raise RuntimeError("Telegram rejected the notification")
