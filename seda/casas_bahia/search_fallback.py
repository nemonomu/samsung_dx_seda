"""Mode-3 recovery through the homepage search form, then paid SSR."""

import atexit
import json
import time
from copy import deepcopy
from urllib.parse import unquote

from . import browser_api_document as document, browser_listing, mode3_prices
from .browser_probe_session import ProbeBrowserSession

SEARCH_INPUT = 'header input[data-qa="header-search-input"]'
SEARCH_SUBMIT = 'header button[data-qa="header-search-submit"]'
_SESSION = None
_LAST_REQUEST = 0


def pace():
    global _LAST_REQUEST
    time.sleep(max(0, 10 - (time.monotonic() - _LAST_REQUEST)))
    _LAST_REQUEST = time.monotonic()


def _wait(call, accept, seconds):
    deadline = time.monotonic() + seconds
    while True:
        try:
            value = call()
            if accept(value):
                return value
        except Exception:
            pass
        if time.monotonic() >= deadline:
            raise browser_listing.EvidenceError('search_page_not_ready')
        time.sleep(0.5)


class SearchSession:
    def __init__(self):
        self.browser = ProbeBrowserSession(start_minimized=True)
        self.ready = False
        self.page_ids = {}
        self.status_code = 0

    def close(self):
        self.browser.close()

    def pace(self):
        pace()

    def observe_status(self):
        driver = self.browser.driver
        frame = document._frame(driver)
        for entry in driver.get_log('performance'):
            try:
                message = json.loads(entry['message'])['message']
                params = message.get('params', {})
                if (message.get('method') == 'Network.responseReceived'
                        and params.get('type') == 'Document'
                        and browser_listing._same_navigation(params, frame)):
                    self.status_code = int(params['response']['status'])
            except (KeyError, TypeError, ValueError):
                continue
        if self.status_code and self.status_code != 200:
            raise browser_listing.EvidenceError('search_document_not_200')

    def prepare(self):
        if self.ready:
            return
        from selenium.webdriver.common.by import By
        from seda.step00_config import casas_bahia_search_term, casas_bahia_listing_slugs

        self.browser.start()
        driver = self.browser.driver
        self.pace()
        home = document._navigate(driver, document.HOME_URL, None)
        if not home['success']:
            raise browser_listing.EvidenceError('search_homepage_unavailable')
        term = casas_bahia_search_term()
        for _ in range(3):
            field = _wait(lambda: driver.find_element(By.CSS_SELECTOR, SEARCH_INPUT),
                          lambda node: node.is_displayed() and node.is_enabled(), 15)
            field.clear()
            field.send_keys(term)
            if field.get_attribute('value') == term:
                break
        else:
            raise browser_listing.EvidenceError('search_input_not_verified')
        button = _wait(lambda: driver.find_element(By.CSS_SELECTOR, SEARCH_SUBMIT),
                       lambda node: node.is_displayed() and node.is_enabled(), 15)
        self.pace()
        driver.get_log('performance')
        button.click()
        def matching_page():
            requested = browser_listing._request_identity(driver.current_url)
            slug = unquote(requested[0]).strip('/').removesuffix('/b')
            if slug not in casas_bahia_listing_slugs() or requested[1:] != ('1', ''):
                return False
            document._validate_document(driver.page_source, requested)
            return driver.execute_script('return document.readyState') == 'complete'
        _wait(matching_page, bool, 40)
        self.observe_status()
        self.ready = True

    def listing(self, url):
        self.prepare()
        driver = self.browser.driver
        requested = browser_listing._request_identity(url)
        if not browser_listing._document_matches(driver.current_url, requested):
            self.pace()
            self.status_code = 0
            driver.get_log('performance')
            driver.get(url)
        def capture():
            if not browser_listing._document_matches(driver.current_url, requested):
                raise browser_listing.EvidenceError('requested_page_mismatch')
            raw = driver.page_source
            document._validate_document(raw, requested)
            return raw
        raw = _wait(capture, bool, 25)
        self.observe_status()
        return dict(admit(raw, url, self.page_ids), status_code=self.status_code)


def admit(raw, url, page_ids):
    """Keep existing identity and price admission on every backup response."""
    requested = browser_listing._request_identity(url)
    document._validate_document(raw, requested)
    prepared = ProbeBrowserSession()._prepare_document(raw)
    # SSR without identified price offers is a target list, not a price quote.
    html, ids, count = mode3_prices.enrich(prepared, url, [])
    previous = page_ids.setdefault((requested[0], requested[2]), {})
    if any(page != requested[1] and set(old) == set(ids) for page, old in previous.items()):
        raise browser_listing.EvidenceError('earlier_page_repeated_for_other_page')
    previous[requested[1]] = ids
    return {'success': True, 'text': html, 'status_code': 200, 'products': len(ids),
            'parsed_rows': count, 'error': ''}


def fetch_listing(url, timeout=None, *, primary):
    global _SESSION
    if primary.get('success') and not primary.get('error'):
        return primary
    trace = list(primary.get('trace') or [])
    if _SESSION is None:
        _SESSION = SearchSession()
    from . import browser_api
    if browser_api._SESSION is not None:
        for key, pages in browser_api._SESSION.page_ids.items():
            _SESSION.page_ids.setdefault(key, {}).update(deepcopy(pages))
    try:
        result = _SESSION.listing(url)
        result['method'] = 'uc_search_ssr'
        result['trace'] = trace + [{'method': 'uc_search_ssr', 'status_code': result['status_code'], 'success': True}]
        return result
    except Exception as exc:
        trace.append({'method': 'uc_search_ssr', 'error': browser_api._safe_error(exc), 'success': False})
    from seda.magalu.zenrows_client import request_url
    # The centralized client enforces enabled/dry-run/key and Brazil policy.
    for profile in ('premium_html', 'pdp_js_full'):
        try:
            _SESSION.pace()
            response = request_url(url, profile=profile, timeout=timeout or 45)
            item = {'method': 'zenrows_listing', 'profile': profile, 'status_code': response.status_code}
            trace.append(item)
            if response.success:
                result = admit(response.text, url, _SESSION.page_ids)
                return dict(result, method='zenrows_listing', status_code=response.status_code, trace=trace)
            item['error'] = response.error
            if response.error in {'key_missing', 'zenrows_disabled', 'zenrows_dry_run'}:
                break
        except Exception as exc:
            trace.append({'method': 'zenrows_listing', 'profile': profile, 'error': browser_api._safe_error(exc)})
    return {'success': False, 'text': '', 'status_code': 0, 'method': 'mode3_backups',
            'error': 'listing_backups_exhausted', 'trace': trace}


def close_browser():
    global _SESSION
    current, _SESSION = _SESSION, None
    if current is not None:
        current.close()


atexit.register(close_browser)
