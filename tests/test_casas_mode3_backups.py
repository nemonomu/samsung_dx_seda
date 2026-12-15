from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from seda import step08_detail_enrichment as detail
from seda.casas_bahia import listing_modes, browser_api, search_fallback, price_backups
from seda.casas_bahia import mode3_price_recovery as recovery, mode3_prices
from seda.magalu import zenrows_client
from seda.step15_final_output import _format_row
from test_casas_mode3_price_recovery import row, offer, reply
from test_casas_bahia_listing_hybrid import _listing_html, _blocked_result, _successful_result, TV_URL


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setenv('SEDA_PRODUCT_LINE', 'TV')
    monkeypatch.setenv('SEDA_CASAS_BAHIA_LISTING_MODE', '3')
    monkeypatch.setenv('SEDA_CASAS_BAHIA_API_ENRICH', '1')
    monkeypatch.setattr(search_fallback, '_SESSION', None)
    monkeypatch.setattr(browser_api, '_SESSION', None)
    monkeypatch.setattr(price_backups, 'pace', lambda: None)


@pytest.mark.parametrize('winning_route', ['api', 'search', 'zenrows', None])
def test_listing_actual_mode_dispatch_order(monkeypatch, winning_route):
    calls = []
    def primary(*args, **kwargs):
        calls.append('api')
        return _successful_result() if winning_route == 'api' else _blocked_result()
    def search(url):
        calls.append('search')
        if winning_route == 'search':
            return search_fallback.admit(_listing_html(), url, {})
        raise RuntimeError('failed')
    def paid(*args, **kwargs):
        calls.append('zenrows')
        return SimpleNamespace(success=True, status_code=200, error='',
                               text=_listing_html() if winning_route == 'zenrows' else '<html>error</html>')
    monkeypatch.setattr(browser_api, 'fetch_listing', primary)
    monkeypatch.setattr(search_fallback, 'SearchSession', lambda: SimpleNamespace(listing=search, pace=lambda: None, page_ids={}))
    monkeypatch.setattr(zenrows_client, 'request_url', paid)
    monkeypatch.setattr(search_fallback, '_zenrows_listing_prices', lambda _: [])
    result = listing_modes.fetch_listing(TV_URL, mode='3')
    assert result['success'] == (winning_route is not None)
    expected = {'api':['api'], 'search':['api','search'], 'zenrows':['api','search','zenrows'],
                None:['api','search','zenrows','zenrows']}
    assert calls == expected[winning_route]


@pytest.mark.parametrize('reason', ['key_missing', 'zenrows_disabled', 'zenrows_dry_run'])
def test_backup_logs_safe_status_and_stops_when_zenrows_unavailable(monkeypatch, capsys, reason):
    session = SimpleNamespace(listing=Mock(side_effect=search_fallback.browser_listing.EvidenceError('access_denied')),
                              status_code=403, pace=Mock(), page_ids={})
    monkeypatch.setattr(search_fallback, 'SearchSession', lambda: session)
    request = Mock(return_value=SimpleNamespace(success=False, status_code=0, error=reason))
    monkeypatch.setattr(zenrows_client, 'request_url', request)
    result = search_fallback.fetch_listing(TV_URL, primary=_blocked_result())
    output = capsys.readouterr().out
    assert not result['success'] and request.call_count == 1
    assert 'backup=uc_search_ssr state=start' in output
    assert 'backup=uc_search_ssr state=failure status=403 reason=access_denied' in output
    assert 'backup=zenrows_premium_html state=start' in output
    assert f'backup=zenrows_premium_html state=failure status=unknown reason={reason}' in output
    assert TV_URL not in output


def test_backup_logging_failure_does_not_change_recovery(monkeypatch):
    session = SimpleNamespace(listing=Mock(side_effect=RuntimeError('private detail')), pace=Mock(), page_ids={})
    monkeypatch.setattr(search_fallback, 'SearchSession', lambda: session)
    request = Mock(return_value=SimpleNamespace(success=False, status_code=403, error='private detail'))
    monkeypatch.setattr(zenrows_client, 'request_url', request)
    monkeypatch.setattr('builtins.print', Mock(side_effect=OSError('closed output')))
    result = search_fallback.fetch_listing(TV_URL, primary=_blocked_result())
    assert not result['success'] and request.call_count == 2


def test_zenrows_logs_success_only_after_valid_listing(monkeypatch, capsys):
    session = SimpleNamespace(listing=Mock(side_effect=RuntimeError('private detail')), pace=Mock(), page_ids={})
    monkeypatch.setattr(search_fallback, 'SearchSession', lambda: session)
    monkeypatch.setattr(zenrows_client, 'request_url', lambda *a, **k: SimpleNamespace(
        success=True, status_code=200, error='', text=_listing_html()))
    monkeypatch.setattr(search_fallback, '_zenrows_listing_prices', lambda _: [])
    result = search_fallback.fetch_listing(TV_URL, primary=_blocked_result())
    output = capsys.readouterr().out
    assert result['success']
    assert 'backup=zenrows_premium_html state=success status=200' in output
    assert 'private detail' not in output and TV_URL not in output


def test_zenrows_rejected_200_logs_failure_and_known_status(monkeypatch, capsys):
    session = SimpleNamespace(listing=Mock(side_effect=RuntimeError()), pace=Mock(), page_ids={})
    monkeypatch.setattr(search_fallback, 'SearchSession', lambda: session)
    monkeypatch.setattr(zenrows_client, 'request_url', lambda *a, **k: SimpleNamespace(
        success=True, status_code=200, error='', text='<html>invalid</html>'))
    result = search_fallback.fetch_listing(TV_URL, primary=_blocked_result())
    output = capsys.readouterr().out
    assert not result['success']
    assert 'backup=zenrows_premium_html state=failure status=200' in output
    assert 'backup=zenrows_pdp_js_full state=failure status=200' in output
    assert 'state=success' not in output and TV_URL not in output


def test_search_success_logs_status(monkeypatch, capsys):
    session = SimpleNamespace(listing=lambda url: search_fallback.admit(_listing_html(), url, {}), page_ids={})
    monkeypatch.setattr(search_fallback, 'SearchSession', lambda: session)
    result = search_fallback.fetch_listing(TV_URL, primary=_blocked_result())
    assert result['success']
    assert 'backup=uc_search_ssr state=success status=200' in capsys.readouterr().out


def test_backup_rejects_wrong_page_and_repeated_page():
    with pytest.raises(Exception, match='requested_page_mismatch'):
        search_fallback.admit(_listing_html(), TV_URL.replace('page=1','page=2'), {})
    pages = {}
    search_fallback.admit(_listing_html(), TV_URL, pages)
    with pytest.raises(Exception, match='earlier_page_repeated'):
        search_fallback.admit(_listing_html(page=2), TV_URL.replace('page=1','page=2'), pages)


@pytest.mark.parametrize('status,sku,expected', [(True, 201, True), (True, 202, False), (False, 201, False)])
def test_zenrows_listing_price_through_mode3_backup(monkeypatch, status, sku, expected):
    import json
    from seda.parsers import parse_listing
    from seda.casas_bahia import price_api
    monkeypatch.setattr(browser_api, 'fetch_listing', lambda *a, **k: _blocked_result())
    monkeypatch.setattr(search_fallback, 'SearchSession', lambda: SimpleNamespace(
        listing=Mock(side_effect=RuntimeError), pace=lambda: None, page_ids={}))
    monkeypatch.setattr(search_fallback, 'pace', lambda: None)
    monkeypatch.setattr(price_api, '_headers', lambda: {})
    monkeypatch.setattr(price_api, '_params', lambda: {})
    monkeypatch.setattr(zenrows_client, 'request_url', lambda *a, **k: SimpleNamespace(
        success=True, status_code=200, text=_listing_html(), error=''))
    data = {'Ofertas': [{'PrecoVenda': {'IdProduto': 101, 'IdSku': sku,
                                        'IdLojista': 10037, 'Preco': 1500}}]}
    request = Mock(return_value=SimpleNamespace(success=status, text=json.dumps(data)))
    monkeypatch.setattr(zenrows_client, 'request_json', request)
    result = listing_modes.fetch_listing(TV_URL, mode='3')
    rows = parse_listing(result['text'], 'Casas Bahia', 'https://www.casasbahia.com.br', TV_URL)
    assert result['success'] and result['method'] == 'zenrows_listing'
    assert bool(rows[0]['final_sku_price']) == expected
    assert mode3_prices.pending(rows[0]) != expected
    assert request.call_count == 1
    assert request.call_args.args[1]['produtos'] == [{'idProduto': 101}]


@pytest.mark.parametrize('line,title', [
    ('TV', 'Smart TV Samsung 43 polegadas'),
    ('REF', 'Geladeira Samsung Frost Free 400 litros'),
    ('LDY', 'Maquina de Lavar Samsung 14kg'),
])
@pytest.mark.parametrize('kind', ['main', 'bsr'])
@pytest.mark.parametrize('status,sku,expected', [(True, 201, True), (True, 202, False), (False, 201, False)])
def test_zenrows_listing_prices_each_product_line(monkeypatch, line, title, kind, status, sku, expected):
    import html
    import json
    from seda.parsers import extract_next_data, parse_listing
    from seda.step00_config import CASAS_BAHIA_URLS_BY_PRODUCT_LINE
    from seda.casas_bahia import price_api
    monkeypatch.setenv('SEDA_PRODUCT_LINE', line)
    url = CASAS_BAHIA_URLS_BY_PRODUCT_LINE[line][kind]
    payload = extract_next_data(_listing_html())
    search = payload['props']['pageProps']['initialState']['search']
    product = search['results']['products'][0]
    product['name'] = product['title'] = title
    if kind == 'bsr':
        search['query']['sortby'] = 'maisvendidos'
    raw = '<script id="__NEXT_DATA__" type="application/json">' + html.escape(json.dumps(payload)) + '</script>'
    monkeypatch.setattr(browser_api, 'fetch_listing', lambda *a, **k: _blocked_result())
    monkeypatch.setattr(search_fallback, 'SearchSession', lambda: SimpleNamespace(
        listing=Mock(side_effect=RuntimeError), pace=lambda: None, page_ids={}))
    monkeypatch.setattr(search_fallback, 'pace', lambda: None)
    monkeypatch.setattr(price_api, '_headers', lambda: {})
    monkeypatch.setattr(price_api, '_params', lambda: {})
    monkeypatch.setattr(zenrows_client, 'request_url', lambda *a, **k: SimpleNamespace(
        success=True, status_code=200, text=raw, error=''))
    offer = {'Ofertas': [{'PrecoVenda': {'IdProduto': 101, 'IdSku': sku, 'IdLojista': 10037, 'Preco': 1500}}]}
    request = Mock(return_value=SimpleNamespace(success=status, text=json.dumps(offer)))
    monkeypatch.setattr(zenrows_client, 'request_json', request)
    result = listing_modes.fetch_listing(url, mode='3')
    assert result['success'] and result['method'] == 'zenrows_listing'
    rows = parse_listing(result['text'], 'Casas Bahia', 'https://www.casasbahia.com.br', url)
    assert len(rows) == 1 and bool(rows[0]['final_sku_price']) == expected
    assert mode3_prices.pending(rows[0]) != expected
    assert request.call_count == 1


@pytest.mark.parametrize('status,sku,expected', [(200, 201, True), (200, 202, False), (403, 201, False)])
def test_search_listing_prices_use_matching_offer_or_keep_recovery(monkeypatch, status, sku, expected):
    from seda.parsers import parse_listing
    from seda.casas_bahia import price_api
    session = search_fallback.SearchSession()
    driver = Mock()
    driver.current_url = TV_URL
    driver.page_source = _listing_html()
    session.browser = SimpleNamespace(driver=driver, _prepare_document=lambda raw: raw)
    session.prepare = lambda: None
    session.pace = lambda: None
    session.observe_status = lambda: None
    monkeypatch.setattr(browser_api, '_frame', lambda _: {})
    monkeypatch.setattr(price_api, '_headers', lambda: {})
    monkeypatch.setattr(price_api, '_params', lambda: {})
    payload = {'Ofertas': [{'PrecoVenda': {'IdProduto': 101, 'IdSku': sku,
                                            'IdLojista': 10037, 'Preco': 1500}}]}
    fetch = Mock(return_value=({'status_code': status}, payload))
    monkeypatch.setattr(browser_api, '_browser_fetch', fetch)
    result = session.listing(TV_URL)
    rows = parse_listing(result['text'], 'Casas Bahia', 'https://www.casasbahia.com.br', TV_URL)
    assert result['success'] and len(rows) == 1
    assert bool(rows[0].get('final_sku_price')) == expected
    assert mode3_prices.pending(rows[0]) != expected
    assert fetch.call_count == 1
    assert fetch.call_args.args[5]['produtos'] == [{'idProduto': 101}]


def test_search_listing_price_reads_root_state(monkeypatch):
    import html
    import json
    from seda.parsers import extract_next_data, parse_listing
    from seda.casas_bahia import price_api
    from seda.casas_bahia.browser_probe_session import ProbeBrowserSession
    payload = extract_next_data(_listing_html())
    payload['props']['initialState'] = payload['props']['pageProps'].pop('initialState')
    raw = '<script id="__NEXT_DATA__" type="application/json">' + html.escape(json.dumps(payload)) + '</script>'
    session = search_fallback.SearchSession()
    driver = Mock(current_url=TV_URL, page_source=raw)
    session.browser = SimpleNamespace(driver=driver, _prepare_document=ProbeBrowserSession()._prepare_document)
    session.prepare = lambda: None
    session.pace = lambda: None
    session.observe_status = lambda: None
    monkeypatch.setattr(browser_api, '_frame', lambda _: {})
    monkeypatch.setattr(price_api, '_headers', lambda: {})
    monkeypatch.setattr(price_api, '_params', lambda: {})
    fetch = Mock(return_value=({'status_code': 200}, {'Ofertas': [{'PrecoVenda': {
        'IdProduto': 101, 'IdSku': 201, 'IdLojista': 10037, 'Preco': 1500}}]}))
    monkeypatch.setattr(browser_api, '_browser_fetch', fetch)
    result = session.listing(TV_URL)
    rows = parse_listing(result['text'], 'Casas Bahia', 'https://www.casasbahia.com.br', TV_URL)
    assert fetch.call_count == 1 and rows[0]['final_sku_price']
    assert not mode3_prices.pending(rows[0])


@pytest.mark.parametrize('winner', ['api','search','zenrows',None])
def test_price_actual_backfill_order_and_final_output(monkeypatch, winner):
    calls = []
    def fetcher(route):
        def fetch(products, **kwargs):
            calls.append(route)
            # HTTP 200 with wrong SKU must continue, not count as success.
            return reply(offer() if winner == route else offer(skuId='999'))
        result = Mock(side_effect=fetch)
        result.route = route
        return result
    monkeypatch.setattr(recovery, 'BrowserPriceFetcher', lambda: fetcher('api'))
    monkeypatch.setattr(price_backups, 'PriceBackupFetcher', fetcher)
    sources = [row(), row(), row(final_sku_price='R$50,00',parse_status='listing')]
    detail._backfill_casas_listing_prices(sources)
    expected = ['api','search','zenrows'] if winner is None else ['api','search','zenrows'][:['api','search','zenrows'].index(winner)+1]
    assert calls == expected  # duplicates reuse each route's separate cache
    assert sources[2]['final_sku_price'] == 'R$50,00'
    for source in sources[:2]:
        assert mode3_prices.pending(source) == (winner is None)
        assert _format_row(source, datetime(2026,12,1))['final_sku_price'] == ('' if winner is None else 'R$3.558,90')


def test_paid_price_uses_exact_sku_and_central_client(monkeypatch):
    monkeypatch.setattr(price_backups.price_api, '_headers', lambda: {})
    monkeypatch.setattr(price_backups.price_api, '_params', lambda: {'cep':'01010010'})
    request = Mock(return_value=SimpleNamespace(success=True,status_code=200,text='{"Ofertas": []}'))
    monkeypatch.setattr(zenrows_client, 'request_json', request)
    result = price_backups.PriceBackupFetcher('zenrows')([{'id':'87459673','sku':'55071153','lojista':'22161'}])
    assert result['success'] and result['offers'] == []
    assert request.call_args.args[1]['produtos'] == []
    assert request.call_args.args[1]['skus']
    assert 'IdRegiao=126000' in request.call_args.args[0]


def test_mode3_listing_requests_sku_without_a_seller():
    from seda.casas_bahia import price_api

    products = [
        {'id': '87599435', 'sku': '1576385899'},
        {'id': '87599435', 'sku': '1576385899'},
        {'id': '101', 'sku': '201', 'lojista': '10037'},
    ]
    ids, skus = price_api._mode3_listing_price_items(products)
    assert ids == [{'idProduto': 87599435}, {'idProduto': 101}]
    assert skus == [{'idLojista': 10037, 'idSku': 201}, {'idSku': 1576385899}]
    assert price_api._price_items(products)[1] == [{'idLojista': 10037, 'idSku': 201}]


@pytest.mark.parametrize("enabled,dry,expected", [
    (False, False, "zenrows_disabled"),
    (True, True, "zenrows_dry_run"),
    (True, False, "key_missing"),
])
def test_preflight_matches_no_request_result(monkeypatch, enabled, dry, expected):
    monkeypatch.setattr(zenrows_client, "enabled", lambda: enabled)
    monkeypatch.setattr(zenrows_client, "dry_run", lambda: dry)
    monkeypatch.setattr(zenrows_client, "api_key", lambda: None)
    assert zenrows_client.preflight_error() == expected
    assert zenrows_client.request_url(TV_URL, profile="premium_html").error == expected


def test_denied_search_document_keeps_http_status_and_dom_reason(monkeypatch):
    session = search_fallback.SearchSession()
    error = search_fallback.browser_listing.EvidenceError
    monkeypatch.setattr(search_fallback, "_wait", Mock(side_effect=error("access_denied")))

    def observe():
        session.status_code = 403
        raise error("search_document_not_200")

    monkeypatch.setattr(session, "observe_status", observe)
    with pytest.raises(error, match="access_denied"):
        session._wait_for_document(Mock(), 25)
    assert session.status_code == 403
