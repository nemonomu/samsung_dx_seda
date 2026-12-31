"""Bounded mode-3-only API recovery; one owned browser per worker process."""
import atexit
import os
import threading
import time

from . import tv_coverage

_SESSION = None
_LOCK = threading.RLock()


def enabled():
    return os.getenv("SEDA_CASAS_BAHIA_LISTING_MODE", "1").strip() == "3"


class _Session:
    def __init__(self):
        self.browser = None
        self.frame = None
        self.failures = {}
        self.start_error = ""

    def close(self):
        browser, self.browser = self.browser, None
        if browser is not None:
            browser.close()

    def fetch(self, endpoint, params, method, headers, body, label="api"):
        from . import browser_api as api, browser_api_document as document, _net
        from .browser_probe_session import ProbeBrowserSession

        if self.start_error or self.failures.get(label, 0) >= (tv_coverage.FAILURE_LIMIT if tv_coverage.enabled() else 3):
            return {"success": False, "error": self.start_error or "browser_recovery_circuit_open"}
        try:
            if self.browser is None:
                for attempt in range(2):
                    self.browser = ProbeBrowserSession(start_minimized=True)
                    print("[seda] casas mode=3 recovery stage=browser_start", flush=True)
                    self.browser.start()
                    prepared = document._navigate(self.browser.driver, document.HOME_URL, None)
                    if prepared.get("success"):
                        break
                    reason = prepared.get("error", "recovery_homepage_failed")
                    if reason != "redirect_loop" or attempt:
                        self.start_error = reason
                        self.close()
                        return {"success": False, "error": reason, "status_code": prepared.get("status_code", 0)}
                    print("[seda] casas mode=3 recovery redirect_loop restarting_owned_browser_once", flush=True)
                    self.close()
                self.frame = prepared["document_frame"]
                time.sleep(5)
            from urllib.parse import urlsplit
            host = urlsplit(endpoint).hostname
            _net.throttle("cb_pdp" if host == "pdp-api.casasbahia.com.br" else host)
            result, data = api._browser_fetch(
                self.browser.driver, endpoint, params, method, headers, body, 25, self.frame)
            ok = result.get("status_code") == 200 and not result.get("error") and isinstance(data, dict)
            self.failures[label] = 0 if ok else self.failures.get(label, 0) + 1
            if result.get("status_code") in _net.RETRYABLE_STATUS:
                _net.sleep_backoff(self.failures[label] - 1)
            return {"success": ok, "data": data if ok else None,
                    "status_code": result.get("status_code", 0),
                    "error": "" if ok else result.get("error", "browser_api_failed"), "headers": {}}
        except Exception as exc:
            if self.frame is None:
                self.start_error = "recovery_start_" + type(exc).__name__
            self.failures[label] = self.failures.get(label, 0) + 1
            return {"success": False, "error": "recovery_" + type(exc).__name__}


def fetch(endpoint, *, params=None, method="GET", headers=None, body=None, label="api"):
    global _SESSION
    if not enabled():
        return {"success": False, "error": "browser_recovery_disabled"}
    # Callers supply fixed public API endpoints, never credentials or proxy URLs.
    from urllib.parse import urlsplit
    host = urlsplit(endpoint).hostname
    if host not in {
        "pdp-api.casasbahia.com.br", "recs.casasbahia.com.br",
        "api-destaque-descoberta.casasbahia.com.br", "api.casasbahia.com.br",
    }:
        return {"success": False, "error": "unsupported_recovery_endpoint"}
    if host == "api.casasbahia.com.br":
        from .price_api import PRICE_URL
        if endpoint != PRICE_URL:
            return {"success": False, "error": "unsupported_recovery_endpoint"}
    safe_headers = {key: value for key, value in (headers or {}).items()
                    if key.lower() in {"accept", "content-type", "x-origem", "xaplication"}
                    or (host == "api.casasbahia.com.br" and key.lower() == "apikey")}
    if method == "POST":
        safe_headers["content-type"] = "application/json"
    with _LOCK:
        if _SESSION is None:
            _SESSION = _Session()
        started = time.monotonic()
        print(f"[seda] casas mode=3 recovery stage={label} start", flush=True)
        result = _SESSION.fetch(endpoint, params or {}, method, safe_headers, body, label)
        result["method"] = "casas_bahia_" + label + "_browser_api"
        print(f"[seda] casas mode=3 recovery stage={label} status={result.get('status_code', 0)} "
              f"success={str(result['success']).lower()} error={result.get('error') or 'none'} "
              f"seconds={time.monotonic() - started:.3f}", flush=True)
        return result


def fetch_product_html(url):
    """Reuse the Mode 3 homepage without navigating away from the API session."""
    from urllib.parse import urlsplit
    from ._net import throttle
    from ..transport import is_blocked_html
    target = urlsplit(url)
    if (not enabled() or target.scheme != "https" or target.netloc != "www.casasbahia.com.br"
            or "/p/" not in target.path):
        return {"error": "unsupported_product_url"}
    with _LOCK:
        session = _SESSION
        if session is None or session.frame is None or session.start_error:
            return {"error": "no_browser_session"}
        if session.failures.get("pdp_html", 0) >= (tv_coverage.FAILURE_LIMIT if tv_coverage.enabled() else 3):
            return {"error": "browser_recovery_circuit_open"}
        try:
            throttle("www.casasbahia.com.br")
            result = session.browser.driver.execute_async_script("""
                const [url, done] = arguments;
                fetch(url, {mode: "same-origin", redirect: "error", signal: AbortSignal.timeout(15000)})
                    .then(async r => done({status_code: r.status,
                        text: r.status === 200 && r.headers.get("content-type")?.includes("text/html")
                            ? await r.text() : ""}))
                    .catch(() => done({error: "pdp_fetch_failed"}));
            """, url)
            if result.get("text") and not is_blocked_html(result["text"], result["status_code"]):
                session.failures["pdp_html"] = 0
                return result
            result.pop("text", None)
            result.setdefault("error", "pdp_html_unavailable")
        except Exception as exc:
            result = {"error": "pdp_" + type(exc).__name__}
        session.failures["pdp_html"] = session.failures.get("pdp_html", 0) + 1
        return result


def close_browser():
    global _SESSION
    with _LOCK:
        session, _SESSION = _SESSION, None
        if session is not None:
            session.close()


atexit.register(close_browser)
