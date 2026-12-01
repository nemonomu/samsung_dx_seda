"""Exact quote recovery after Mode-3 API failure; paid requests come last."""

import json
from urllib.parse import urlencode

from . import browser_api, browser_listing_url_first, price_api
from .search_fallback import SearchSession, pace


class PriceBackupFetcher:
    def __init__(self, route):
        self.route = route
        self.session = SearchSession() if route == 'search' else None
        self.request_diagnostics = []

    def close(self):
        if self.session is not None:
            self.session.close()

    def __call__(self, products, *, include_offers=True):
        product_items, sku_items = price_api._price_items(products)
        if not product_items and not sku_items:
            return {'success': False, 'status_code': 0, 'offers': []}
        params = dict(price_api._params(), IdRegiao='126000')
        headers = {k: v for k, v in price_api._headers().items()
                   if k in {'accept', 'content-type', 'x-origem', 'xaplication', 'apikey'}}
        headers['content-type'] = 'application/json'
        body = {'produtos': [] if sku_items else product_items, 'skus': sku_items}
        diagnostic = {'route': self.route, 'status': 0}
        try:
            if self.session is not None:
                self.session.prepare()
                self.session.pace()
                driver = self.session.browser.driver
                result, data = browser_api._browser_fetch(
                    driver, price_api.PRICE_URL, params, 'POST', headers, body, 25,
                    browser_api._frame(driver))
                status = result.get('status_code', 0)
                success = status == 200 and not result.get('error')
            else:
                from seda.magalu.zenrows_client import request_json
                pace()
                result = request_json(price_api.PRICE_URL + '?' + urlencode(params), body,
                                      profile='premium_html', timeout=45, extra_headers=headers,
                                      extra={'custom_headers': 'true'})
                status, success = result.status_code, result.success
                data = json.loads(result.text) if success else None
            diagnostic['status'] = status
            good = success and isinstance(data, dict) and isinstance(data.get('Ofertas'), list)
            offers = list(browser_listing_url_first._normalize_offers(
                [data], allow_partial=True).values()) if good else []
            return {'success': bool(good), 'status_code': status, 'offers': offers}
        except Exception as exc:
            diagnostic['error'] = type(exc).__name__
            return {'success': False, 'status_code': 0, 'offers': []}
        finally:
            self.request_diagnostics.append(diagnostic)
