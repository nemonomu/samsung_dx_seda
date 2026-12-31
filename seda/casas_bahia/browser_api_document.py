"""Mode-3 document preparation, independent of SSR offer admission.

These documents establish a browser context, never collected output. The API
collector still validates every returned product/SKU/seller/price before saving.
"""

import json
import re
import time
from urllib.parse import urlsplit

from . import browser_listing as listing


HOME_URL = "https://www.casasbahia.com.br/"

# Only aggregates leave the browser. No HTML, product text, URL or identifiers.
_DOM_DIAGNOSTIC_SCRIPT = """(() => {
    const result = {ready_state: document.readyState, dom_probe_succeeded: true};
    const element = document.getElementById('__NEXT_DATA__');
    result.dom_next_data_present = !!element;
    result.dom_next_data_valid = false;
    if (!element) return result;
    let payload;
    try { payload = JSON.parse(element.textContent); }
    catch (_) { return result; }
    result.dom_next_data_valid = !!payload && typeof payload === 'object' && !Array.isArray(payload);
    const props = payload && payload.props;
    const state = props && ((props.pageProps && props.pageProps.initialState) ?? props.initialState);
    const products = state && state.search && state.search.results && state.search.results.products;
    result.dom_products_present = Array.isArray(products);
    if (result.dom_products_present) result.dom_product_count = products.length;
    return result;
})()"""


def _failure_diagnostics(driver, trace, messages, frame, prior, requested):
    """Observe after failure is decided; never drain logs or change admission."""
    try:
        documents = [m["params"] for m in messages
                     if m.get("method") == "Network.responseReceived"
                     and m.get("params", {}).get("type") == "Document"
                     and listing._same_navigation(m.get("params", {}), frame)]
        completed = {m.get("params", {}).get("requestId") for m in messages
                     if m.get("method") == "Network.loadingFinished"}
        requests = [m["params"] for m in messages
                    if m.get("method") == "Network.requestWillBeSent"
                    and m.get("params", {}).get("type") == "Document"
                    and m.get("params", {}).get("frameId") == frame.get("id")]
        values = listing._document_diagnostics(
            messages, [(d.get("requestId"), d.get("response", {})) for d in documents], [], completed)
        values.update({
            "document_stage": "homepage" if requested is None else "listing",
            "page_load_timeout_seconds": 45, "evidence_wait_limit_seconds": 30,
            "navigation_seconds": trace["navigation_seconds"],
            "navigation_raised": trace.get("navigation_raised", False),
            "navigation_timeout": trace.get("navigation_timeout", False),
            "new_loader_observed": bool(frame.get("loaderId") and frame.get("loaderId") != prior.get("loaderId")),
            "document_url_matches_requested": _matches(frame.get("url", ""), requested),
            "top_document_request_count": len(requests),
            "top_document_redirect_count": sum(isinstance(r.get("redirectResponse"), dict) for r in requests),
            "ready_state": "not_probed", "dom_probe_succeeded": False,
        })
        page = requested[1] if requested is not None else 0
        trace["diagnostics"] = listing._public_browser_diagnostics(values)
        listing._log_browser_diagnostics("mode3_bootstrap_failure_decided", page, values)
        started = time.perf_counter()
        values["ready_state"] = "unavailable"
        try:
            before = _frame(driver)
            values["diagnostic_frame_matches_decision"] = (
                bool(before.get("id") and before.get("loaderId"))
                and all(before.get(k) == frame.get(k) for k in ("id", "loaderId")))
            result = driver.execute_cdp_cmd("Runtime.evaluate", {
                "expression": _DOM_DIAGNOSTIC_SCRIPT, "returnByValue": True,
                "silent": True, "throwOnSideEffect": True, "timeout": 1000,
            })
            observed = listing._public_browser_diagnostics(result.get("result", {}).get("value"))
            values.update({k: v for k, v in observed.items() if k in {
                "ready_state", "dom_probe_succeeded", "dom_next_data_present",
                "dom_next_data_valid", "dom_products_present", "dom_product_count"}})
            after = _frame(driver)
            values["diagnostic_frame_stable"] = (
                bool(before.get("id") and before.get("loaderId"))
                and all(before.get(k) == after.get(k) for k in ("id", "loaderId")))
        except Exception:
            pass
        values["dom_probe_seconds"] = round(time.perf_counter() - started, 3)
        trace["diagnostics"] = listing._public_browser_diagnostics(values)
        listing._log_browser_diagnostics("mode3_bootstrap_failure", page, values)
    except Exception:
        # Diagnostic failures must never replace the already-decided error.
        pass


def _notice(message):
    try:
        print(message, flush=True)
    except Exception:
        pass


def _frame(driver):
    return driver.execute_cdp_cmd("Page.getFrameTree", {})["frameTree"]["frame"]


def _matches(url, requested):
    if requested is not None:
        return listing._document_matches(url, requested)
    parsed = urlsplit(url)
    return parsed.scheme == "https" and parsed.hostname in listing._HOSTS and parsed.path in {"", "/"}


def navigation_error(text):
    """Classify only explicit browser errors, never a normal cookie consent banner."""
    sample = str(text or "")[:16384].casefold()
    if ("err_too_many_redirects" in sample or "redirected you too many times" in sample
            or "redirecionou você muitas vezes" in sample or "리디렉션한 횟수가 너무 많습니다" in sample):
        return "redirect_loop"
    if re.search(r"(?:^|<(?:title|h1)[^>]*>)\s*(?:access denied|acesso negado|acesso negado ao site)\s*(?:<|$)", sample):
        return "access_denied"
    return ""


def _validate_document(raw, requested):
    from seda.parsers import extract_next_data, sku_from_url

    error = navigation_error(raw)
    if error:
        raise listing.EvidenceError(error)
    payload = extract_next_data(raw)
    if not isinstance(payload, dict) or payload.get("page") in {"/_error", "/404", "/500"}:
        raise listing.EvidenceError("initial_page_not_verified")
    props = payload.get("props")
    if not isinstance(props, dict) or not props:
        raise listing.EvidenceError("initial_page_not_verified")
    if requested is None:
        return 0
    page_props = props.get("pageProps", {})
    state = page_props.get("initialState") if isinstance(page_props, dict) else None
    if state is None:
        state = props.get("initialState")
    search = state.get("search") if isinstance(state, dict) else None
    query = search.get("query") if isinstance(search, dict) else None
    results = search.get("results") if isinstance(search, dict) else None
    products = results.get("products") if isinstance(results, dict) else None
    if not isinstance(query, dict) or listing._positive_id(query.get("page")) != requested[1]:
        raise listing.EvidenceError("requested_page_mismatch")
    if requested[2] and listing._sort_value(query) != requested[2]:
        raise listing.EvidenceError("requested_sort_mismatch")
    if not isinstance(products, list) or not products:
        raise listing.EvidenceError("empty_ssr_products")
    seen = set()
    for product in products:
        if not isinstance(product, dict):
            raise listing.EvidenceError("invalid_ssr_product")
        sku = listing._positive_id(product.get("idSku") or product.get("sku"))
        other_sku = listing._positive_id(product.get("sku"))
        url_sku = listing._positive_id(sku_from_url(product.get("href") or product.get("url") or ""))
        if (not listing._positive_id(product.get("id")) or not sku or sku != url_sku
                or (other_sku and other_sku != sku)):
            raise listing.EvidenceError("listing_identity_invalid")
        if sku in seen:
            raise listing.EvidenceError("duplicate_listing_sku")
        seen.add(sku)
    return len(products)


def _navigate(driver, url, requested, *, via_search=False):
    """Accept only a completed, uncached response from the new top document."""
    trace = {"method": "uc_api", "stage": "bootstrap", "status_code": 0,
             "document_navigations": 1}
    driver.set_page_load_timeout(45)
    driver.get_log("performance")
    prior = _frame(driver)
    started = time.monotonic()
    navigation_failure = ""
    top_requests = set()
    try:
        if via_search:
            from .search_fallback import submit_search

            _notice("[seda] casas_bahia mode=3 listing_entry=homepage_search")
            try:
                submit_search(driver)
            except Exception as exc:
                # Fall back only if the form failed on the original home document.
                current = _frame(driver)
                if (str(exc) in {"access_denied", "redirect_loop"} or navigation_error(exc)
                        or current.get("loaderId") != prior.get("loaderId")
                        or not _matches(current.get("url", ""), None)):
                    raise
                _notice("[seda] casas_bahia mode=3 listing_entry=direct_url reason=form_unavailable")
                driver.get(url)
        else:
            driver.get(url)
    except Exception as exc:
        navigation_failure = (str(exc) if isinstance(exc, listing.EvidenceError)
                              and str(exc) in {"access_denied", "redirect_loop"} else navigation_error(exc))
        trace["navigation_raised"] = True
        trace["navigation_timeout"] = type(exc).__name__ == "TimeoutException"
    trace["navigation_seconds"] = round(time.monotonic() - started, 3)
    deadline = time.monotonic() + 30
    messages, bodies = [], {}
    failure = "missing_current_document"
    while True:
        completed_denial = False
        for entry in driver.get_log("performance"):
            try:
                message = json.loads(entry["message"])["message"]
                if isinstance(message, dict):
                    messages.append(message)
                    params = message.get("params") or {}
                    if (message.get("method") == "Network.requestWillBeSent" and params.get("requestId")
                            and params.get("type") == "Document" and params.get("frameId") == prior.get("id")):
                        top_requests.add(params["requestId"])
                    if (message.get("method") == "Network.loadingFailed"
                            and params.get("requestId") in top_requests
                            and params.get("errorText") == "net::ERR_TOO_MANY_REDIRECTS"):
                        navigation_failure = "redirect_loop"
            except (KeyError, TypeError, ValueError):
                continue
        frame = _frame(driver)
        if not frame.get("loaderId") or frame.get("loaderId") == prior.get("loaderId"):
            failure = "new_document_navigation_not_observed"
        else:
            documents = [m["params"] for m in messages
                         if m.get("method") == "Network.responseReceived"
                         and m.get("params", {}).get("type") == "Document"
                         and listing._same_navigation(m.get("params", {}), frame)]
            completed = {m.get("params", {}).get("requestId") for m in messages
                         if m.get("method") == "Network.loadingFinished"}
            if documents:
                document = documents[-1]
                response = document.get("response", {})
                request_id = document.get("requestId")
                trace["status_code"] = int(response.get("status") or 0)
                if not _matches(response.get("url", ""), requested) or not _matches(frame.get("url", ""), requested):
                    failure = "requested_page_mismatch"
                elif trace["status_code"] != 200:
                    failure = "document_not_200"
                    completed_denial = (trace["status_code"] == 403 and bool(request_id)
                                        and request_id in completed and not response.get("fromDiskCache")
                                        and not response.get("fromServiceWorker"))
                elif response.get("fromDiskCache") or response.get("fromServiceWorker"):
                    failure = "cached_document_rejected"
                elif request_id not in completed:
                    failure = "document_not_completed"
                else:
                    try:
                        if request_id not in bodies:
                            bodies[request_id] = listing._response_body(driver, request_id)
                        count = _validate_document(bodies[request_id], requested)
                        current = _frame(driver)
                        if (current.get("id") != frame.get("id") or current.get("loaderId") != frame.get("loaderId")
                                or not _matches(current.get("url", ""), requested)):
                            raise listing.EvidenceError("document_navigation_during_api_call")
                        trace.update(products=count, document_completed=True)
                        return {"success": True, "status_code": 200, "trace": [trace],
                                "document_frame": {"id": current["id"], "loaderId": current["loaderId"]}}
                    except listing.EvidenceError as exc:
                        failure = str(exc)
                    except Exception as exc:
                        failure = "response_validation_" + type(exc).__name__
        if (not navigation_failure and frame.get("loaderId") != prior.get("loaderId")
                and frame.get("url", "").startswith("chrome-error://")):
            try:
                navigation_failure = navigation_error(driver.page_source[-16384:])
            except Exception:
                pass
        if completed_denial or navigation_failure or failure in {"access_denied", "redirect_loop"} or time.monotonic() >= deadline:
            failure = navigation_failure or failure
            trace["error"] = failure
            _failure_diagnostics(driver, trace, messages, frame, prior, requested)
            return {"success": False, "status_code": trace["status_code"], "error": failure, "trace": [trace]}
        time.sleep(0.5)


def _fresh_listing_recovery(url, requested, trace, restart_browser):
    """Two fresh homepage/listing attempts after the initial listing 403s."""
    for attempt, delay in enumerate((300, 600), 1):
        for remaining in range(delay, 0, -30):
            _notice(f"[seda] casas_bahia mode=3 api_document stage=listing "
                    f"fresh_browser_attempt={attempt} recovery_wait_seconds={remaining}")
            time.sleep(30)
        homepage_ready = False
        stage = "browser_start"
        try:
            browser = restart_browser()
            browser.start()
            stage = "homepage"
            _notice(f"[seda] casas_bahia mode=3 api_document stage=homepage "
                    f"fresh_browser_attempt={attempt} start")
            result = _navigate(browser.driver, HOME_URL, None)
            trace.extend(result["trace"])
            homepage_ready = result["success"]
            _notice(f"[seda] casas_bahia mode=3 api_document stage=homepage "
                    f"status={result['status_code']} success={str(homepage_ready).lower()}")
            if homepage_ready:
                time.sleep(5)
                stage = "listing"
                _notice(f"[seda] casas_bahia mode=3 api_document stage=listing "
                        f"fresh_browser_attempt={attempt} start")
                result = _navigate(browser.driver, url, requested)
                trace.extend(result["trace"])
        except Exception as exc:
            # Only exception types are safe to expose; cancellation propagates.
            result = {"success": False, "status_code": 0,
                      "error": "browser_api_" + type(exc).__name__}
        _notice(f"[seda] casas_bahia mode=3 api_document stage={stage} "
                f"fresh_browser_attempt={attempt} status={result['status_code']} "
                f"success={str(result['success']).lower()} error={result.get('error', 'none')}")
        if result["success"] or attempt == 2:
            return dict(result, trace=trace, document_navigations=len(trace), homepage_ready=homepage_ready)


def prepare(browser, url, *, restart_browser=None):
    """Only a confirmed redirect loop gets one clean, owned session."""
    result = _prepare(browser, url, restart_browser)
    if (restart_browser is None or result.get("error") != "redirect_loop"
            or any(item.get("status_code") == 403 for item in result["trace"])):
        return result
    _notice("[seda] casas_bahia mode=3 redirect_loop restarting_owned_browser_once")
    retry = _prepare(restart_browser(), url, restart_browser)
    trace = result["trace"] + retry["trace"]
    return dict(retry, trace=trace, document_navigations=len(trace))


def _prepare(browser, url, restart_browser):
    from . import search_fallback, tv_coverage
    requested = listing._request_identity(url)
    browser.start()
    trace = []
    _notice("[seda] casas_bahia mode=3 api_document stage=homepage start")
    home = _navigate(browser.driver, HOME_URL, None)
    trace.extend(home["trace"])
    _notice(f"[seda] casas_bahia mode=3 api_document stage=homepage status={home['status_code']} "
            f"success={str(home['success']).lower()}")
    if not home["success"]:
        return dict(home, trace=trace, document_navigations=len(trace), homepage_ready=False)
    time.sleep(5)
    search_entry = (search_fallback.is_main_search(requested) if tv_coverage.enabled()
                    else requested == ("/tv/b", "1", ""))
    for attempt in (1, 2, 3):
        _notice(f"[seda] casas_bahia mode=3 api_document stage=listing attempt={attempt} start")
        if restart_browser is not None and attempt == 1 and search_entry:
            result = _navigate(browser.driver, url, requested, via_search=True)
        else:
            result = _navigate(browser.driver, url, requested)
        trace.extend(result["trace"])
        _notice(f"[seda] casas_bahia mode=3 api_document stage=listing status={result['status_code']} "
                f"success={str(result['success']).lower()} error={result.get('error', 'none')}")
        if result["success"] or result["status_code"] != 403 or attempt == 3:
            return dict(result, trace=trace, document_navigations=len(trace), homepage_ready=True)
        if attempt == 1:
            time.sleep(3)
        elif restart_browser is not None:
            return _fresh_listing_recovery(url, requested, trace, restart_browser)
        else:
            for remaining in (60, 30):
                _notice(f"[seda] casas_bahia mode=3 api_document stage=listing recovery_wait_seconds={remaining}")
                time.sleep(30)
