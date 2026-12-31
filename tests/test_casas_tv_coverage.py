"""Offline Casas mode-3 ranks and failover, including actual page/CSV control flow."""
import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from seda import step01_main_list as listing, step02_main_targets, step04_bsr_rank, step07_final_targets
from seda import step08_detail_enrichment as detail, step14_db_load, step15_final_output
from seda.step00_config import read_csv
from seda.casas_bahia import browser_api, detail_api, listing_modes, listing_worker, search_fallback
from seda.casas_bahia import freight_cdp_backfill as freight, seleniumbase_backup as sb, tv_coverage as tv
from seda.magalu import zenrows_client
from test_casas_bahia_listing_hybrid import _listing_html
from test_casas_mode3_price_recovery import row, offer, reply
from test_casas_seleniumbase import page


@pytest.fixture(autouse=True)
def tv_mode(monkeypatch, tmp_path):
    for key, value in dict(ACTIVE_RETAILER="casas_bahia", RETAILERS="casas_bahia", PRODUCT_LINE="TV",
                           RUN_ROOT=str(tmp_path), RUN_ID="main", TRANSLATE_OUTPUT="0",
                           CASAS_BAHIA_LISTING_MODE="3", CASAS_BAHIA_SELENIUMBASE="1",
                           CASAS_BAHIA_API_ENRICH="1", REUSE_RAW="0", RETRY_SLEEP_SECONDS="0",
                           TARGET_SIZE="300", BSR_TARGET_SIZE="100", MAIN_MAX_PAGES="120",
                           BSR_MAX_PAGES="40", MAIN_PAGE_LIST="", BSR_PAGE_LIST="").items():
        monkeypatch.setenv("SEDA_" + key, value)
    monkeypatch.setattr(tv.listing_failures, "failed", {})
    monkeypatch.setattr(tv.detail_failures, "failed", {})
    monkeypatch.setattr(browser_api, "_SESSION", None)
    monkeypatch.setattr(search_fallback, "_SESSION", None)
    monkeypatch.setattr(search_fallback, "pace", lambda: None)
    monkeypatch.setattr(listing, "_casas_listing_diagnostic_event", Mock())
    monkeypatch.setattr(sb, "_open", Mock(side_effect=AssertionError("unexpected browser")))
    monkeypatch.setattr(zenrows_client, "request_url", Mock(side_effect=AssertionError("unexpected paid call")))


def fixture_listing(monkeypatch, fail=()):
    calls = []
    def fetch(url, **kw):
        _, n, sort = sb.browser_listing._request_identity(url)
        calls.append(int(n))
        if len(calls) in fail:
            return SimpleNamespace(text="", method="mode3_backups", error="access_denied", attempts=[])
        return SimpleNamespace(text=n, method="seleniumbase_listing", error="", attempts=[])
    def parse(text, *args, run_id):
        n = int(text)
        width = 15 if run_id == "main" else 6
        start = (n - 1) * width + (205 if run_id == "bsr" else 0)
        # Main has 295 unique products after 20 pages. BSR has 90 after 15.
        ids = [start + i for i in range(width)]
        if run_id == "main" and n == 20:
            ids[-5:] = range(5)
        slug = sb.casas_bahia_listing_slugs()[0]
        return [dict(retailer="Casas Bahia", product_url=f"https://www.casasbahia.com.br/{slug}/p/{55000000+i}")
                for i in ids]
    monkeypatch.setattr(listing, "fetch_url", fetch)
    monkeypatch.setattr(listing, "parse_listing", parse)
    return calls


@pytest.mark.parametrize("line", ["TV", "REF", "LDY"])
def test_extend_295_and_90_recover_middle_before_ranking(monkeypatch, tmp_path, line):
    monkeypatch.setenv("SEDA_PRODUCT_LINE", line)
    calls = fixture_listing(monkeypatch, fail={2})
    listing._main_once()
    assert calls == [1, 2, 2, *range(3, 22)]
    manifest = json.loads((tmp_path / "main/manifest.json").read_text())
    assert manifest["publication_policy"] == "contiguous_" + line.lower()
    step02_main_targets.main()
    monkeypatch.setenv("SEDA_RUN_ID", "bsr")
    calls.clear()
    listing._main_once()
    assert calls == [1, 2, 2, *range(3, 18)]
    step04_bsr_rank.main()
    step07_final_targets.main()
    rows = read_csv(tmp_path / "output/seda_final_targets.csv")
    assert len(rows) == 305
    assert rows[15]["product_url"].endswith("/55000015") and rows[15]["main_rank"] == "16"
    assert rows[205]["bsr_rank"] == "1" and rows[205]["main_rank"] == "206"
    assert rows[299]["bsr_rank"] == "100" and rows[-1]["bsr_rank"] == "95"
    tv.validate_ranks(rows, "casas_bahia")


@pytest.mark.parametrize("mode,cap,failed,count", [("main", 20, set(), 295), ("bsr", 15, set(), 90),
                                                  ("main", 120, {2, 3}, 15)])
def test_partial_cannot_publish(monkeypatch, tmp_path, mode, cap, failed, count):
    monkeypatch.setenv("SEDA_RUN_ID", mode)
    monkeypatch.setenv("SEDA_" + mode.upper() + "_MAX_PAGES", str(cap))
    calls = fixture_listing(monkeypatch, failed)
    with pytest.raises(tv.IncompleteListing):
        listing._main_once()
    manifest = json.loads((tmp_path / mode / "manifest.json").read_text())
    assert not manifest["complete"] and not manifest["downstream_allowed"]
    assert manifest["filtered_unique_count"] == count
    assert not (tmp_path / mode / "parsed/main_occurrences.csv").exists()
    assert (tmp_path / mode / "parsed/main_occurrences.partial.csv").exists()
    if failed:
        assert calls == [1, 2, 2] and manifest["failures"][0]["page"] == 2


def test_independent_bsr_still_runs(monkeypatch):
    from seda.common import retailer_runner
    from seda import step00_config
    monkeypatch.setattr(retailer_runner, "configure_retailer", Mock())
    monkeypatch.setattr(zenrows_client, "preflight_error", lambda: "")
    monkeypatch.setattr(step00_config, "db_config", lambda: {})
    stages = []
    def run(**kw):
        stages.append(os.environ["SEDA_RUN_ID"])
        if stages[-1] == "main":
            raise tv.IncompleteListing("missing page")
    monkeypatch.setattr(listing, "main", run)
    monkeypatch.setattr(step02_main_targets, "main", Mock())
    with pytest.raises(tv.IncompleteListing):
        listing_worker.run_steps(list(listing_worker.ALLOWED_MODULES))
    assert stages == ["main", "bsr"]
    step02_main_targets.main.assert_not_called()


@pytest.mark.parametrize("field,wrong", [("main_rank", ""), ("main_rank", "1"), ("bsr_rank", "101")])
@pytest.mark.parametrize("line", ["TV", "REF", "LDY"])
def test_save_and_db_reject_gaps_before_write(monkeypatch, tmp_path, field, wrong, line):
    monkeypatch.setenv("SEDA_PRODUCT_LINE", line)
    rows = [dict(product_url=f"https://www.casasbahia.com.br/tv/p/{i}", main_rank=str(i),
                 bsr_rank=str(i) if i <= 100 else "") for i in range(1, 301)]
    rows[1][field] = wrong
    for mod in (step14_db_load, step15_final_output):
        monkeypatch.setattr(mod, "read_csv", lambda *args: rows)
        monkeypatch.setattr(mod, "_validate_source_context", Mock())
    out = step15_final_output
    monkeypatch.setattr(out, "_source_path", lambda root: root / "input.csv")
    monkeypatch.setattr(out, "_validate_internal_source_schema", Mock())
    monkeypatch.setattr(out, "backfill_casas_bahia_last_known_fields", Mock())
    monkeypatch.setattr(out, "_format_row", lambda r, now: r)
    monkeypatch.setattr(out, "write_csv", Mock())
    monkeypatch.setattr(step14_db_load, "_validate_db_csv_schema", Mock())
    monkeypatch.setattr(step14_db_load, "db_connect", Mock())
    for mod in (out, step14_db_load):
        with pytest.raises(RuntimeError, match="rank"):
            mod._main(tmp_path)
    out.write_csv.assert_not_called()
    step14_db_load.db_connect.assert_not_called()


@pytest.mark.parametrize("line", ["TV", "REF", "LDY"])
def test_seller_discovered_before_shipping(monkeypatch, line):
    monkeypatch.setenv("SEDA_PRODUCT_LINE", line)
    for stage in ("PRODUCT_SOURCE", "REVIEW", "RECS", "FREIGHT", "PICKUP"):
        monkeypatch.setenv("SEDA_CASAS_BAHIA_" + stage + "_API", "1" if stage in ("FREIGHT", "PICKUP") else "0")
    for name in ("fetch_freight", "fetch_pickup"):
        monkeypatch.setattr(detail_api, name, Mock(return_value={"success": True}))
    source = row("", product_line=line)
    fetch = Mock(side_effect=[reply(offer("24506", 2399)), reply(offer("24506", 2399))])
    detail._merge_casas_bahia_apis(source, price_fetcher=fetch, price_cache={})
    assert source["seller_id"] == "24506"
    for fetch in (detail_api.fetch_freight, detail_api.fetch_pickup):
        assert fetch.call_count == 1 and fetch.call_args.args[:2] == ("55071153", "24506")


@pytest.mark.parametrize("missing", ["delivery_availability", "pick_up_availability"])
def test_only_shipping_missing(monkeypatch, missing):
    source = row(final_sku_price="R$123,00", parse_status="", model_year="2025", screen_size='65"',
                 retailer_sku_name='Smart TV Hisense 65Q6QV', estimated_annual_electricity_use="40",
                 delivery_availability="keep delivery", pick_up_availability="keep pickup")
    source[missing] = ""
    result = page(source)
    result["responses"] = [(["freight", "55071153", "22161"], {"options": [{"name":"Normal", "deadline":"3 dias"}]}),
                           (["pickup", "55071153", "22161"], {"prazo":{"textoFormatado":"2h"}})]
    monkeypatch.setattr(sb, "_open", Mock(return_value=result))
    detail._recover_casas_seleniumbase(source, [], 1)
    assert source[missing] and source["final_sku_price"] == "R$123,00"
    other = "delivery_availability" if missing.startswith("pick") else "pick_up_availability"
    assert source[other].startswith("keep")
    sb._open.assert_called_once()


@pytest.mark.parametrize("line,title", [
    ("TV", "Smart TV Samsung"), ("REF", "Geladeira Consul 377L"), ("LDY", "Lavadora Midea 13kg"),
])
def test_five_different_pages_then_skip_failed_routes(monkeypatch, line, title):
    from seda.parsers import extract_next_data
    from seda.step00_config import RETAILERS, retailer_listing_url
    monkeypatch.setenv("SEDA_PRODUCT_LINE", line)
    main = retailer_listing_url(RETAILERS["casas_bahia"], "main")
    bsr = retailer_listing_url(RETAILERS["casas_bahia"], "bsr")
    primary = Mock(return_value={"success": False})
    search = Mock(side_effect=RuntimeError())
    monkeypatch.setattr(browser_api, "fetch_listing", primary)
    monkeypatch.setattr(search_fallback.SearchSession, "listing", search)
    def opened(url, **kw):
        n = int(url.split("=")[-1])
        data = extract_next_data(_listing_html(n, 100+n, 200+n))
        search = data["props"]["pageProps"]["initialState"]["search"]
        search["query"]["strbusca"] = search["searchTerm"] = search_fallback.search_term()
        search["results"]["products"][0].update(title=title, name=title)
        raw = '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(data) + "</script>"
        return dict(final=url, raw=raw, responses=[])
    monkeypatch.setattr(sb, "_open", Mock(side_effect=opened))
    for n in (1, 1, 2, 3, 4, 5, 6):
        assert listing_modes.fetch_listing(f"{main}?page={n}")["method"] == "seleniumbase_listing"
    assert primary.call_count == search.call_count == 6 and sb._open.call_count == 7
    assert not tv.listing_failures.blocked(tv.listing_route(bsr, "uc_api")[0])
    zenrows_client.request_url.assert_not_called()


@pytest.mark.parametrize("line", ["TV", "REF", "LDY"])
def test_five_failed_products_not_five_browser_attempts(monkeypatch, line):
    monkeypatch.setenv("SEDA_PRODUCT_LINE", line)
    def denied(url, **kw):
        return dict(raw="<title>Access Denied</title>", final=url, responses=[])
    monkeypatch.setattr(sb, "_open", Mock(side_effect=denied))
    for i in range(1, 7):
        with pytest.raises(ValueError) as err:
            sb.product(row(product_line=line, product_url=f"https://www.casasbahia.com.br/{line.lower()}/p/{i}"))
        assert str(err.value) == ("seleniumbase_circuit_open" if i == 6 else "access_denied")
    assert sb._open.call_count == 15


@pytest.mark.parametrize("line", ["TV", "REF", "LDY"])
def test_shipping_resets_then_hands_off_five_and_remaining(monkeypatch, tmp_path, line):
    monkeypatch.setenv("SEDA_PRODUCT_LINE", line)
    import playwright.async_api
    browser = AsyncMock()
    browser.contexts = [AsyncMock()]
    manager = AsyncMock()
    manager.__aenter__.return_value.chromium.connect_over_cdp.return_value = browser
    monkeypatch.setattr(playwright.async_api, "async_playwright", lambda: manager)
    monkeypatch.setattr(freight, "ensure_playwright_temp_dir", Mock())
    monkeypatch.setattr(freight, "ensure_chrome_cdp", Mock(return_value={}))
    rows = [row(product_line=line, product_url=f"https://www.casasbahia.com.br/{line.lower()}/p/{i+1}") for i in range(300)]
    monkeypatch.setattr(freight, "_read_csv", lambda _: (rows, []))
    monkeypatch.setattr(freight, "_write_csv", Mock())
    received = []
    async def batch(page, items, args):
        received.extend(i["row_index"] for i in items)
        return dict(items=[dict(i, status=200 if i["row_index"] == 4 else 403, ok=i["row_index"] == 4,
                          text='{"options":[{"name":"Normal","deadline":"2 dias"}]}' if i["row_index"] == 4 else "")
                          for i in reversed(items)])
    monkeypatch.setattr(freight, "_fetch_batch", batch)
    monkeypatch.setattr(freight, "_native_backfill", AsyncMock())
    args = SimpleNamespace(input="unused", output=str(tmp_path/"test.csv"), limit=0, cdp_url="unused",
                           cdp_start_timeout=1, no_auto_start_cdp=True, warmup_url="https://example.invalid",
                           timeout_ms=1000, wait_ms=1, native_only=False, native_fallback=True, force=False,
                           close_browser=False, batch_size=25, fail_fast_failures=50)
    result = asyncio.run(freight.run(args))
    assert received == list(range(10)) and result["stats"]["switched_after_consecutive_failures"] == 5
    handed = freight._native_backfill.await_args.args[2]
    assert [r["row_index"] for r in handed] == [i for i in range(300) if i != 4]


def test_native_exhausted_after_five_and_pickup_does_not_overwrite_delivery(monkeypatch):
    from collections import Counter
    rows = [row(product_url=f"https://www.casasbahia.com.br/tv/p/{i+1}",
                delivery_availability="keep", pick_up_availability="",
                parse_status="pickup_api_failed:status_403") for i in range(12)]
    args = SimpleNamespace(force=False, native_limit=0)
    stats, errors = Counter(), []
    targets = freight._targets(rows, args)
    assert len(targets) == 12
    freight._merge_result(rows, dict(row_index=0, ok=True, status=200,
        text='{"options":[{"name":"Retira","deadline":"2h"}]}'), stats, errors)
    assert rows[0]["delivery_availability"] == "keep" and rows[0]["pick_up_availability"] == "Retira 2h"
    freight._merge_result(rows, dict(row_index=1, ok=True, status=200, text='{"options":[]}'), stats, errors)
    assert stats["empty"] == 1 and not stats["failed"]
    rows[1]["parse_status"] = "pickup_api_failed:empty_pickup"
    targets = freight._targets(rows, args)
    assert len(targets) == 10
    failed = AsyncMock(side_effect=lambda p, target, a: dict(target, ok=True, status=200, text="<html>denied</html>"))
    monkeypatch.setattr(freight, "_native_freight_item", failed)
    asyncio.run(freight._native_backfill(None, rows, targets, args, stats, errors))
    assert failed.await_count == 5 and stats["native_remaining_after_streak"] == 5
    assert "freight_cdp_failed:invalid_json" in rows[2]["parse_status"]
    assert "freight_native_unverified" in rows[-1]["parse_status"]


def test_freight_timeout_is_a_failure_even_with_http_200(monkeypatch):
    from collections import Counter
    data = {"error": {"message": "Timeout ao chamar Api de Frete Logístico."}}
    monkeypatch.setattr(detail_api, "_freight_transports", lambda: ["test"])
    monkeypatch.setattr(detail_api, "throttle", Mock())
    monkeypatch.setattr(detail_api, "_freight_zenrows_enabled", lambda: False)
    response = Mock(status_code=200, headers={"content-type": "application/json"})
    response.json.return_value = data
    monkeypatch.setattr(detail_api, "_freight_get", Mock(return_value=response))
    result = detail_api.fetch_freight("55071153", "24506")
    assert not result["success"] and result["error"] == "freight_calculation_error"
    stats, rows = Counter(), [row()]
    freight._merge_result(rows, dict(row_index=0, ok=True, status=200, text=json.dumps(data)), stats, [])
    assert stats["failed"] == 1 and not rows[0].get("delivery_availability")
    assert "freight_cdp_failed:calculation_error" in rows[0]["parse_status"]


@pytest.mark.parametrize("line", ["TV", "REF", "LDY"])
def test_price_failures_go_to_original_search_backup(monkeypatch, line):
    monkeypatch.setenv("SEDA_PRODUCT_LINE", line)
    from seda.casas_bahia import mode3_price_recovery as price, price_backups
    rows = [row(product_line=line, product_url=f"https://www.casasbahia.com.br/{line.lower()}/p/{55071153+i}") for i in range(9)]
    primary = Mock(return_value=reply())
    search = Mock(side_effect=lambda products, **kw: reply(offer(
        skuId=products[0]["sku"], availability={"IdSku": products[0]["sku"], "IdLojista": "22161"})))
    paid = Mock()
    monkeypatch.setattr(price, "BrowserPriceFetcher", lambda: primary)
    monkeypatch.setattr(price_backups, "PriceBackupFetcher", lambda route: search if route == "search" else paid)
    search.route, paid.route = "search", "zenrows"
    detail._backfill_casas_listing_prices(rows)
    assert primary.call_count == 5 and search.call_count == 9 and not paid.called
    assert all(r["final_sku_price"] for r in rows)


def test_delayed_shipping_body_is_observed(monkeypatch):
    import sys
    from seda.casas_bahia.seleniumbase_runtime import seleniumbase_worker as worker
    events = {}
    loop = asyncio.new_event_loop()
    network = SimpleNamespace(RequestWillBeSent="request", ResponseReceived="response", LoadingFinished="done",
                              LoadingFailed="failed", enable=lambda: "enable", get_response_body=lambda key: key)
    monkeypatch.setitem(sys.modules, "mycdp", SimpleNamespace(network=network))
    cdp = SimpleNamespace(loop=loop, page=SimpleNamespace(send=AsyncMock()),
                          add_handler=lambda k, v: events.update({k:v}))
    url = "https://pdp-api.casasbahia.com.br/api/v2/sku/123/freight/seller/77/zipcode/01010-010/source/CB"
    try:
        reset, wait = worker.observe(cdp)
        responses = reset()
        evt = SimpleNamespace(request_id="1", request=SimpleNamespace(url=url, post_data=None, method="GET"),
                              response=SimpleNamespace(url=url, status=200))
        events["request"](evt)
        events["response"](evt)
        async def body(_):
            await asyncio.sleep(0.01)
            return '{"options":[]}', False
        loop.create_task(events["done"](evt, SimpleNamespace(send=body)))
        loop.run_until_complete(wait())
        assert responses == [(("freight", "123", "77"), {"options":[]})]
    finally:
        loop.close()
