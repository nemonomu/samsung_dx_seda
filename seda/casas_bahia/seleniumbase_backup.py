"""Casas mode 3. Keep the SeleniumBase dependency tree outside SEDA."""
import atexit
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
from urllib.parse import parse_qs, urlsplit

from seda.parsers import sku_from_url
from seda.step00_config import casas_bahia_listing_slugs
from . import browser_listing, search_fallback, tv_coverage

RUNTIME = Path(__file__).with_name("seleniumbase_runtime")
_SESSION = None
_START_ERROR = ""
_FAILURES = tv_coverage.detail_failures


def enabled():
    return tv_coverage.enabled()


def interpreter():
    configured = os.getenv("SEDA_CASAS_BAHIA_SELENIUMBASE_PYTHON")
    if configured:
        return Path(configured).resolve()
    repo = RUNTIME.parents[2]
    installed = repo / ".venv-seleniumbase" / "Scripts" / "python.exe"
    if installed.exists() or len(repo.parents) < 3:
        return installed
    return repo.parents[2] / "도구접속비교" / "source_lab" / "seleniumbase-venv" / "Scripts" / "python.exe"


class SeleniumBaseSession:
    def __init__(self):
        self.messages = queue.Queue()
        self.process = subprocess.Popen(
            [str(interpreter()), "-u", "-E", str(RUNTIME / "seleniumbase_worker.py")],
            cwd=RUNTIME, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="ascii", errors="replace", bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        threading.Thread(target=self._receive, daemon=True).start()
        try:
            if self._read(120)["status"] != "ready":
                raise RuntimeError("seleniumbase_not_ready")
        except BaseException:
            self.close()
            raise

    def _receive(self):
        try:
            for line in self.process.stdout:
                self.messages.put(line)
        finally:
            self.messages.put(None)

    def _read(self, timeout):
        line = self.messages.get(timeout=timeout)
        if line is None:
            raise RuntimeError("seleniumbase_worker_exited")
        reply = json.loads(line)
        if reply.get("status") == "error":
            raise RuntimeError("seleniumbase_worker_error")
        return reply

    def request(self, op, url="", detail=False):
        search_fallback.pace()
        message = dict(op=op, url=url, detail=detail)
        if op == "search_casas":
            message.update(term=search_fallback.search_term(), slugs=casas_bahia_listing_slugs())
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()
        return self._read(210 if detail else 90)

    def close(self):
        try:
            self.process.stdin.close()
            self.process.wait(timeout=12)
        except (OSError, subprocess.TimeoutExpired):
            if self.process.poll() is None:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(self.process.pid), "/T", "/F"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
                else:
                    self.process.terminate()
                self.process.wait(timeout=10)
        finally:
            self.process.stdout.close()


def _close_session():
    global _SESSION, _START_ERROR
    session, _SESSION, _START_ERROR = _SESSION, None, ""
    if session:
        session.close()


def close_browser():
    _FAILURES.failed.clear()
    _close_session()


atexit.register(close_browser)


def _open(url, *, detail=False):
    global _SESSION, _START_ERROR
    target = urlsplit(url)
    if target.scheme != "https" or target.hostname not in {"www.casasbahia.com.br", "casasbahia.com.br"}:
        raise ValueError("unexpected_casas_url")
    if _START_ERROR:
        raise RuntimeError(_START_ERROR)
    if _SESSION is None:
        try:
            _SESSION = SeleniumBaseSession()
        except Exception as exc:
            _START_ERROR = type(exc).__name__
            print(f"[seda] casas mode=3 seleniumbase startup_failed={_START_ERROR}", flush=True)
            raise
        home = _SESSION.request("fetch", search_fallback.document.HOME_URL)
        if not detail:
            _check_page(home)
            page = _SESSION.request("search_casas")
            _check_page(page)
            if browser_listing._document_matches(page["final"], browser_listing._request_identity(url)):
                return page
    return _SESSION.request("fetch", url, detail=detail)


def _check_page(page):
    error = search_fallback.document.navigation_error(page["raw"])
    if error:
        raise browser_listing.EvidenceError(error)


def failure(exc):
    if isinstance(exc, browser_listing.EvidenceError) and str(exc) in {
            "access_denied", "redirect_loop", "requested_page_mismatch", "seleniumbase_circuit_open"}:
        return str(exc)
    return type(exc).__name__


def _validated(url, parse, *, detail=False):
    if detail and _FAILURES.blocked("seleniumbase_detail"):
        raise browser_listing.EvidenceError("seleniumbase_circuit_open")
    for attempt in range(3):
        try:
            page = _open(url, detail=detail)
            _check_page(page)
            result = parse(page)
            if detail:
                _FAILURES.record("seleniumbase_detail", sku_from_url(url), True)
            return result
        except Exception as exc:
            print(f"[seda] casas mode=3 seleniumbase stage={'detail' if detail else 'listing'} "
                  f"attempt={attempt + 1} error={failure(exc)}", flush=True)
            if _START_ERROR:
                raise
            if isinstance(exc, (queue.Empty, OSError, RuntimeError, json.JSONDecodeError)):
                _close_session()
            if attempt == 2:
                if detail:
                    _FAILURES.record("seleniumbase_detail", sku_from_url(url), False)
                raise


def listing(url, page_ids):
    requested = browser_listing._request_identity(url)

    def parse(page):
        if not browser_listing._document_matches(page["final"], requested):
            raise browser_listing.EvidenceError("requested_page_mismatch")
        prices = [data for key, data in page["responses"] if key == ["price"]]
        result = search_fallback.admit(page["raw"], url, page_ids, prices)
        return dict(result, method="seleniumbase_listing", status_code=0)

    return _validated(url, parse)


def product(row):
    from .seleniumbase_fields import decode
    url = row["product_url"]
    if not str(sku_from_url(url)).isdigit():
        raise ValueError("missing_sku")
    postal = os.getenv("SEDA_POSTAL_CODE", "")
    if (postal and "frete" not in parse_qs(urlsplit(url).query)
            and not (row.get("delivery_availability") and row.get("pick_up_availability"))):
        from .freight_cdp_backfill import _frete_url
        url = _frete_url(url, postal)
    return _validated(url, lambda page: decode(row, page), detail=True)
