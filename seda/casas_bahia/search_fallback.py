"""Mode-3 recovery through the homepage search form, then paid SSR."""

import atexit
import json
import time
from copy import deepcopy
from urllib.parse import unquote, urlencode

from . import browser_api_document as document, browser_listing, mode3_prices
from .browser_probe_session import ProbeBrowserSession
from .tv_coverage import listing_failures, listing_route

SEARCH_INPUT = 'header input[data-qa="header-search-input"]'
SEARCH_SUBMIT = 'header button[data-qa="header-search-submit"]'
_SESSION = None
_LAST_REQUEST = 0


def _log_backup(method, state, status=None, reason=None):
    try:
        status = str(status) if type(status) is int and 100 <= status <= 599 else 'unknown'
        if isinstance(reason, browser_listing.EvidenceError):
            safe = {'redirect_loop', 'access_denied', 'search_page_not_ready', 'search_document_not_200',
                    'search_input_not_verified', 'document_not_200', 'requested_page_mismatch',
                    'search_homepage_unavailable', 'earlier_page_repeated_for_other_page'}
            reason = str(reason) if str(reason) in safe else 'failed'
        elif reason not in {'key_missing', 'zenrows_disabled', 'zenrows_dry_run', 'failed', None}:
            reason = 'failed'
        suffix = f' reason={reason}' if reason else ''
        print(f'[seda] casas mode=3 backup={method} state={state} status={status}{suffix}', flush=True)
    except Exception:
        pass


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
        except Exception as exc:
            reason = document.navigation_error(exc)
            if reason:
                raise browser_listing.EvidenceError(reason) from None
            if isinstance(exc, browser_listing.EvidenceError) and str(exc) in {"redirect_loop", "access_denied"}:
                raise
        if time.monotonic() >= deadline:
            raise browser_listing.EvidenceError('search_page_not_ready')
        time.sleep(0.5)


def _check_error_page(driver):
    error = document.navigation_error(driver.title)
    if not error and driver.current_url.startswith("chrome-error://"):
        error = document.navigation_error(driver.page_source[-16384:])
    if error:
        raise browser_listing.EvidenceError(error)


def search_term():
    from seda.step00_config import casas_bahia_search_term
    term = casas_bahia_search_term()
    return 'TV' if term == 'tv' else term


def is_main_search(requested):
    from seda.step00_config import casas_bahia_listing_slugs
    slug = unquote(requested[0]).strip('/').removesuffix('/b')
    return slug in casas_bahia_listing_slugs() and requested[1:] == ('1', '')


def submit_search(driver, before_click=None):
    from selenium.webdriver.common.by import By

    def visible(selector):
        _check_error_page(driver)
        return next((node for node in driver.find_elements(By.CSS_SELECTOR, selector)
                     if node.is_displayed() and node.is_enabled()
                     and node.value_of_css_property('pointer-events') != 'none'), None)

    term = search_term()
    for _ in range(3):
        field = _wait(lambda: visible(SEARCH_INPUT), bool, 15)
        field.clear()
        field.send_keys(term)
        try:
            _wait(lambda: field.get_attribute('value'), lambda value: value == term, 3)
            break
        except browser_listing.EvidenceError as exc:
            if str(exc) != 'search_page_not_ready':
                raise
    else:
        raise browser_listing.EvidenceError('search_input_not_verified')
    if before_click:
        before_click()
    button = _wait(lambda: visible(SEARCH_SUBMIT), bool, 15)
    driver.get_log('performance')
    button.click()


class SearchSession:
    def __init__(self):
        self.browser = ProbeBrowserSession()
        self.ready = False
        self.redirect_retried = False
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
        self.status_code = 0
        self.browser.start()
        driver = self.browser.driver
        self.pace()
        home = document._navigate(driver, document.HOME_URL, None)
        if not home['success']:
            self.status_code = home.get('status_code', 0)
            raise browser_listing.EvidenceError(home.get('error') or 'search_homepage_unavailable')
        submit_search(driver, self.pace)

        def matching_page():
            _check_error_page(driver)
            requested = browser_listing._request_identity(driver.current_url)
            if not is_main_search(requested):
                return False
            document._validate_document(driver.page_source, requested)
            return driver.execute_script('return document.readyState') == 'complete'
        self._wait_for_document(matching_page, 40)
        self.ready = True

    def _wait_for_document(self, capture, timeout):
        try:
            raw = _wait(capture, bool, timeout)
        except Exception:
            # A rejected document cannot pass DOM validation. Still collect its
            # status, without replacing the original error on a broken driver.
            try:
                self.observe_status()
            except Exception:
                pass
            raise
        self.observe_status()
        return raw

    def listing(self, url):
        try:
            return self._listing(url)
        except Exception as exc:
            reason = str(exc) if isinstance(exc, browser_listing.EvidenceError) else document.navigation_error(exc)
            if self.redirect_retried or reason != "redirect_loop":
                raise
            self.redirect_retried = True
            self.close()
            self.browser = ProbeBrowserSession()
            self.ready = False
            self.status_code = 0
            return self._listing(url)

    def _listing(self, url):
        self.prepare()
        driver = self.browser.driver
        requested = browser_listing._request_identity(url)
        if not browser_listing._document_matches(driver.current_url, requested):
            self.pace()
            self.status_code = 0
            driver.get_log('performance')
            driver.get(url)
        def capture():
            _check_error_page(driver)
            if not browser_listing._document_matches(driver.current_url, requested):
                raise browser_listing.EvidenceError('requested_page_mismatch')
            raw = driver.page_source
            document._validate_document(raw, requested)
            return raw
        raw = self._wait_for_document(capture, 25)
        prices = self.listing_prices(raw)
        return dict(admit(raw, url, self.page_ids, prices), status_code=self.status_code)

    def listing_prices(self, raw):
        from . import browser_api, price_api

        try:
            product_items, sku_items = _listing_price_items(raw)
            if not product_items and not sku_items:
                return []
            headers = {k: v for k, v in price_api._headers().items()
                       if k in {'accept', 'content-type', 'x-origem', 'xaplication', 'apikey'}}
            headers['content-type'] = 'application/json'
            self.pace()
            driver = self.browser.driver
            result, data = browser_api._browser_fetch(
                driver, price_api.PRICE_URL, dict(price_api._params(), IdRegiao='126000'),
                'POST', headers, {'produtos': product_items, 'skus': sku_items}, 25,
                browser_api._frame(driver))
            if result.get('status_code') == 200 and not result.get('error') and isinstance(data, dict) and isinstance(data.get('Ofertas'), list):
                return [data]
        except Exception:
            pass
        print('[seda] casas mode=3 search listing price unavailable; retaining price recovery', flush=True)
        return []


def _listing_price_items(raw):
    from seda.parsers import extract_next_data
    from . import price_api

    prepared = ProbeBrowserSession()._prepare_document(raw)
    products = extract_next_data(prepared)['props']['pageProps']['initialState']['search']['results']['products']
    return price_api._mode3_listing_price_items([dict(p, sku=p.get('idSku')) for p in products if isinstance(p, dict)])


def _zenrows_listing_prices(raw):
    from . import price_api
    from seda.magalu.zenrows_client import request_json

    try:
        product_items, sku_items = _listing_price_items(raw)
        if not product_items and not sku_items:
            return []
        headers = {k: v for k, v in price_api._headers().items()
                   if k in {'accept', 'content-type', 'x-origem', 'xaplication', 'apikey'}}
        headers['content-type'] = 'application/json'
        params = dict(price_api._params(), IdRegiao='126000')
        pace()
        result = request_json(price_api.PRICE_URL + '?' + urlencode(params),
                              {'produtos': product_items, 'skus': sku_items},
                              profile='premium_html', timeout=45, extra_headers=headers,
                              extra={'custom_headers': 'true'})
        data = json.loads(result.text) if result.success else None
        if isinstance(data, dict) and isinstance(data.get('Ofertas'), list):
            return [data]
    except Exception:
        pass
    print('[seda] casas mode=3 zenrows listing price unavailable; retaining price recovery', flush=True)
    return []


def admit(raw, url, page_ids, price_payloads=None):
    """Keep existing identity and price admission on every backup response."""
    requested = browser_listing._request_identity(url)
    document._validate_document(raw, requested)
    prepared = ProbeBrowserSession()._prepare_document(raw)
    html, ids, count = mode3_prices.enrich(prepared, url, price_payloads or [])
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
    from . import seleniumbase_backup
    routes = [('uc_search_ssr', lambda: _SESSION.listing(url))]
    if seleniumbase_backup.enabled():
        routes.append(('seleniumbase_listing', lambda: seleniumbase_backup.listing(url, _SESSION.page_ids)))
    for method, fetch in routes:
        route, page = listing_route(url, method)
        if listing_failures.blocked(route):
            trace.append({'method': method, 'success': False, 'error': 'failure_streak'})
            continue
        _log_backup(method, 'start')
        try:
            result = fetch()
            if not result.get('success') or result.get('error'):
                raise browser_listing.EvidenceError('failed')
            listing_failures.record(route, page, True)
            trace.append({'method': method, 'success': True, 'status_code': result['status_code']})
            _log_backup(method, 'success', result.get('status_code'))
            return dict(result, method=method, trace=trace)
        except Exception as exc:
            listing_failures.record(route, page, False)
            uc = method == 'uc_search_ssr'
            status = getattr(_SESSION, 'status_code', 0) if uc else 0
            _log_backup(method, 'failure', status, exc if isinstance(exc, browser_listing.EvidenceError) else 'failed')
            trace.append({'method': method, 'success': False, 'status_code': status,
                          'error': browser_api._safe_error(exc) if uc else seleniumbase_backup.failure(exc)})
    from seda.magalu.zenrows_client import request_url
    # The centralized client enforces enabled/dry-run/key and Brazil policy.
    for profile in ('premium_html', 'pdp_js_full'):
        route, page = listing_route(url, profile)
        if listing_failures.blocked(route):
            trace.append({'method': 'zenrows_listing', 'profile': profile, 'error': 'failure_streak'})
            continue
        _log_backup('zenrows_' + profile, 'start')
        status = None
        try:
            _SESSION.pace()
            response = request_url(url, profile=profile, timeout=timeout or 45)
            status = response.status_code
            item = {'method': 'zenrows_listing', 'profile': profile, 'status_code': response.status_code}
            trace.append(item)
            if response.success:
                result = admit(response.text, url, _SESSION.page_ids)
                prices = _zenrows_listing_prices(response.text)
                if prices:
                    result = admit(response.text, url, _SESSION.page_ids, prices)
                listing_failures.record(route, page, True)
                _log_backup('zenrows_' + profile, 'success', response.status_code)
                return dict(result, method='zenrows_listing', status_code=response.status_code, trace=trace)
            item['error'] = response.error
            listing_failures.record(route, page, False)
            reason = response.error if response.error in {'key_missing', 'zenrows_disabled', 'zenrows_dry_run'} else 'failed'
            _log_backup('zenrows_' + profile, 'failure', response.status_code, reason)
            if response.error in {'key_missing', 'zenrows_disabled', 'zenrows_dry_run'}:
                break
        except Exception as exc:
            listing_failures.record(route, page, False)
            _log_backup('zenrows_' + profile, 'failure', status)
            trace.append({'method': 'zenrows_listing', 'profile': profile, 'error': browser_api._safe_error(exc)})
    return {'success': False, 'text': '', 'status_code': 0, 'method': 'mode3_backups',
            'error': 'listing_backups_exhausted', 'trace': trace}


def close_browser():
    global _SESSION
    listing_failures.failed.clear()
    current, _SESSION = _SESSION, None
    if current is not None:
        current.close()


atexit.register(close_browser)
