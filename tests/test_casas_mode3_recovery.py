"""Offline recovery contracts, including the RDP BSR7 failure and DB NULLs."""
import json
import os
from copy import deepcopy
from datetime import datetime
from unittest.mock import Mock, patch

import pytest

from seda.casas_bahia import (browser_recovery as recovery, browser_api_document as document,
                              browser_api, mode3_prices, detail_api, review_api, destaque_api,
                              listing_discount_backfill as badges, search_api)
from seda.parsers import parse_listing
from seda.step08_detail_enrichment import _merge_casas_bahia_apis
from seda.step15_final_output import _format_row
from seda.step14_db_load import _db_value
from test_casas_bahia_browser_api import product, offer, URL


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    monkeypatch.setenv("SEDA_CASAS_BAHIA_LISTING_MODE", "3")
    monkeypatch.setenv("SEDA_PRODUCT_LINE", "TV")
    monkeypatch.setenv("SEDA_CASAS_BAHIA_PRODUCT_SOURCE_CACHE", "0")
    monkeypatch.setenv("SEDA_CASAS_BAHIA_TIMING", "0")
    monkeypatch.setattr(recovery, "_SESSION", None)
    monkeypatch.setattr(destaque_api, "_MODE3_DIRECT_BLOCKED", False)
    yield


def raw(products):
    context, _ = browser_api._parser_context({"products": products}, ("/tv/b", "1", ""))
    return search_api._as_next_data_html(context, URL)


def parsed(products, offers):
    html, ids, count = mode3_prices.enrich(raw(products), URL, [{"Ofertas": offers}])
    return parse_listing(html, "Casas Bahia", "https://www.casasbahia.com.br", URL), ids, count


def test_bsr_excluded_furniture_mismatch_does_not_lose_tv():
    furniture = product(200, 20)
    furniture["title"] = "Rack para TV 65 Polegadas Madeira"
    rows, ids, count = parsed([furniture, product()], [offer(), offer(201, 20)])
    assert count == 1 and ids == ["200", "100"]
    assert rows[0]["bsr_rank"] == "" and rows[0]["main_rank"] == 1
    assert rows[0]["final_sku_price"]


def test_pending_quote_survives_output_as_db_null():
    rows, _, _ = parsed([product()], [offer(999)])
    row = rows[0]
    assert row["product_url"].endswith("/100")
    assert row["final_sku_price"] == "" and mode3_prices.pending(row)
    # Later unverified backfills cannot undo quarantine.
    row.update(final_sku_price="999", original_sku_price="1000", savings="1")
    final = _format_row(row, datetime.now())
    for key in ("final_sku_price", "original_sku_price", "savings"):
        assert final[key] == "" and _db_value(key, final[key]) is None


def test_equal_price_needs_independent_exact_quote_and_same_terms():
    source = product(seller=7)
    source["price"] = {"productId": "10", "skuId": "100", "sellerId": "7",
                       "currentPrice": 900, "standardPrice": 900,
                       "discountDescription": None, "installment": None}
    rows, _, _ = parsed([source], [offer(999)])
    assert rows[0]["final_sku_price"] and rows[0]["product_url"].endswith("/100")
    for price, seller in ((901, 7), (900, 8)):
        rows, _, _ = parsed([source], [offer(999, seller=seller, price=price)])
        assert rows[0]["final_sku_price"] == ""
    rows, _, _ = parsed([product()], [offer(999)])
    assert rows[0]["final_sku_price"] == ""


def test_repeated_sku_is_still_rejected():
    with pytest.raises(Exception, match="duplicate_listing_sku"):
        parsed([product(), product()], [offer()])


def test_wait60_only_after_two_listing_403s():
    home = {"success": True, "status_code": 200, "trace": [{}]}
    blocked = {"success": False, "status_code": 403, "trace": [{}]}
    good = dict(home, document_frame={"id": "x", "loaderId": "y"})
    with patch.object(document, "_navigate", side_effect=[home, blocked, blocked, good]) as nav, patch.object(document.time, "sleep") as sleep:
        result = document.prepare(Mock(), URL)
    assert result["success"] and result["document_navigations"] == 4 and nav.call_count == 4
    assert [c.args[0] for c in sleep.call_args_list] == [5, 3, 30, 30]
    with patch.object(document, "_navigate", return_value=blocked) as nav:
        assert not document.prepare(Mock(), URL)["success"]
        assert nav.call_count == 1


def test_browser_reused_and_closed_without_restarting_each_request():
    session = recovery._Session()
    with patch("seda.casas_bahia.browser_probe_session.ProbeBrowserSession") as browser, patch.object(
        document, "_navigate", return_value={"success": True, "document_frame": {}}), patch.object(
        recovery.time, "sleep"), patch.object(browser_api, "_browser_fetch", return_value=({"status_code": 200}, {"ok": 1})):
        for _ in range(3):
            assert session.fetch(detail_api.PRODUCT_SOURCE_URL, {}, "GET", {}, None)["success"]
        browser.assert_called_once()
        session.close()
        browser.return_value.close.assert_called_once()


def test_browser_failures_open_circuit():
    session = recovery._Session()
    session.browser, session.frame = Mock(), {}
    with patch.object(browser_api, "_browser_fetch", return_value=({"status_code": 403, "error": "blocked"}, None)) as fetch:
        for _ in range(4):
            result = session.fetch(detail_api.PRODUCT_SOURCE_URL, {}, "GET", {}, None)
    assert fetch.call_count == 3 and result["error"] == "browser_recovery_circuit_open"
    with patch.object(browser_api, "_browser_fetch", return_value=({"status_code": 200}, {"ok": 1})) as fetch:
        assert session.fetch(detail_api.RECS_API, {}, "POST", {}, {}, "recs")["success"]
        fetch.assert_called_once()


def test_listing_retry_stops_after_final_403_and_does_not_retry_other_errors():
    home = {"success": True, "status_code": 200, "trace": [{}]}
    blocked = {"success": False, "status_code": 403, "trace": [{}]}
    with patch.object(document, "_navigate", side_effect=[home, blocked, blocked, blocked]) as nav, patch.object(document.time, "sleep"):
        result = document.prepare(Mock(), URL)
        assert not result["success"] and nav.call_count == 4
    with patch.object(document, "_navigate", side_effect=[home, dict(blocked, status_code=500)]) as nav, patch.object(document.time, "sleep"):
        assert not document.prepare(Mock(), URL)["success"]
        assert nav.call_count == 2


def test_other_modes_never_enter_browser_recovery(monkeypatch):
    for mode in ("1", "1-1", "2", "4"):
        monkeypatch.setenv("SEDA_CASAS_BAHIA_LISTING_MODE", mode)
        assert not recovery.fetch(detail_api.PRODUCT_SOURCE_URL)["success"]
        assert recovery._SESSION is None


@pytest.mark.parametrize("line", ["TV", "REF", "LDY"])
def test_product_source_browser_before_paid_with_identity_check(monkeypatch, line):
    monkeypatch.setenv("SEDA_PRODUCT_LINE", line)
    good = {"product": {"id": 10, "name": "Smart TV", "description": "TV description"}, "sku": {"id": 100}}
    with patch.object(detail_api, "_fetch_product_source_zenrows", return_value={"success": False, "error": "http_403"}) as paid, patch.object(
        recovery, "fetch", return_value={"success": True, "data": good, "method": "browser"}) as browser:
        assert detail_api.fetch_product_source("100")["success"]
        assert browser.call_count == 1
        paid.assert_not_called()
        assert not detail_api.fetch_product_source("101")["success"]
        paid.assert_called_once()
        paid.return_value = {"success": True, "data": good, "method": "paid"}
        browser.return_value = {"success": False, "error": "blocked"}
        assert detail_api.fetch_product_source("100")["method"] == "paid"
        assert not detail_api.fetch_product_source("101")["success"]


def page(number, texts, last=False):
    return {"success": True, "method": "browser", "data": {"review": {
        "page": number, "userReviews": [{"id": f"{number}-{i}", "text": text} for i, text in enumerate(texts)],
        "lastPage": last, "aiSummary": {"aiSummaryText": "Official summary"}}}}


def test_review_browser_pagination_and_summary():
    with patch.object(review_api, "_fetch_review_page_direct", return_value={"success": False}), patch.object(
        review_api, "_fetch_review_page_zenrows", return_value={"success": False}) as paid, patch.object(
        recovery, "fetch", side_effect=[page(1, ["good"] * 18 + ["", ""]), page(2, ["more"] * 2, True)]) as fetch:
        result = review_api.fetch_reviews("10")
    assert result["success"] and len(result["reviews"]) == 20
    paid.assert_not_called()
    assert not result["zenrows_requested"]
    assert result["summary"] == "Official summary" and fetch.call_count == 2


def test_review_paid_only_on_failed_page():
    fallback = dict(page(2, ["last"], True), method="paid", zenrows_requested=True,
                    headers={"X-Request-Cost": "10"})
    with patch.object(review_api, "_fetch_review_page_direct", return_value={"success": False}), patch.object(
        review_api, "_fetch_review_page_zenrows", return_value=fallback) as paid, patch.object(
        recovery, "fetch", side_effect=[page(1, ["good"] * 19 + [""]), {"success": False, "error": "blocked"}]):
        result = review_api.fetch_reviews("10")
    assert paid.call_count == 1 and paid.call_args.args[:2] == ("10", 2)
    assert result["success"] and result["reviews"] == ["good"] * 19 + ["last"]
    assert result["zenrows_requested"] and result["headers"]["X-Request-Cost"] == "10"


def test_review_invalid_browser_data_and_wrong_paid_page_keep_first_page():
    from seda.magalu import zenrows_client
    response = Mock(success=True, text=json.dumps(page(1, ["wrong"], True)["data"]),
                    headers={"X-Request-Cost": "10"}, status_code=200, error="", estimated_multiplier="10x")
    with patch.object(review_api, "_fetch_review_page_direct", return_value={"success": False}), patch.object(
        zenrows_client, "request_url", return_value=response) as paid, patch.object(
        recovery, "fetch", side_effect=[page(1, ["good"] * 19 + [""]), {"success": True, "data": ["bad"]}]):
        result = review_api.fetch_reviews("10")
    paid.assert_called_once()
    assert result["partial_validated"] and result["reviews"] == ["good"] * 19
    assert "review_page_mismatch" in result["error"] and result["zenrows_requested"]


def test_review_later_failure_retains_valid_summary_and_reviews():
    with patch.object(review_api, "_fetch_review_page_direct", return_value={"success": False}), patch.object(
        review_api, "_fetch_review_page_zenrows", return_value={"success": False}), patch.object(
        recovery, "fetch", side_effect=[page(1, ["good"] * 18 + ["", ""]), {"success": False, "error": "blocked"}]):
        result = review_api.fetch_reviews("10")
    assert not result["success"] and result["partial_validated"] and len(result["reviews"]) == 18
    assert result["general"]["summary"] == "Official summary"


def test_existing_reviews_do_not_skip_missing_summary(monkeypatch):
    for name in ("PRODUCT_SOURCE", "FREIGHT", "PICKUP", "RECS"):
        monkeypatch.setenv("SEDA_CASAS_BAHIA_" + name + "_API", "0")
    row = {"retailer": "Casas Bahia", "retailer_product_id": "10", "product_url": URL,
           "detailed_review_content": json.dumps(["old"] * 20)}
    with patch.object(review_api, "fetch_reviews", return_value={"success": True, "reviews": ["new"], "summary": "Official summary"}) as fetch:
        _merge_casas_bahia_apis(row)
    assert fetch.call_args.kwargs["limit"] == 1
    assert len(json.loads(row["detailed_review_content"])) == 20
    assert row["summarized_review_content"] == "Official summary"


def test_discount_positive_empty_invalid_and_missing_seller():
    with patch.object(destaque_api.requests, "Session") as factory, patch.object(recovery, "fetch") as fetch:
        factory.return_value.__enter__.return_value.get.return_value.status_code = 403
        fetch.return_value = {"success": True, "data": {"value": {"destaques": [{"titulo": "Use o cupom 10%"}]}}, "method": "browser"}
        assert destaque_api.fetch_discount_type("100", "7")["discount_type"] == "USE O CUPOM DESCONTO 10%"
        fetch.return_value["data"]["value"]["destaques"] = []
        empty = destaque_api.fetch_discount_type("100", "7")
        assert empty["success"] and not empty["discount_type"]
        fetch.return_value["data"] = {}
        assert not destaque_api.fetch_discount_type("100", "7")["success"]
        assert factory.call_count == 1
    assert badges._seller_id({}) == ""


def test_recommendations_browser_retains_real_titles_and_distinguishes_empty():
    with patch.object(detail_api.requests, "Session") as factory, patch.object(recovery, "fetch") as fetch:
        factory.return_value.post.return_value.status_code = 403
        fetch.return_value = {"success": True, "method": "browser", "data": {"data": {"products": [{"title": "Smart TV LG"}]}}}
        result = detail_api.fetch_similar_names("10", sku_id="100")
        assert result["names"] == ["Smart TV LG"] and result["method"] == "browser"
        fetch.return_value["data"]["data"]["products"] = []
        assert detail_api.fetch_similar_names("10")["success"]
        fetch.return_value["data"] = {}
        assert not detail_api.fetch_similar_names("10")["success"]


def test_discount_failure_stop_keeps_all_input_rows(tmp_path):
    from seda.step00_config import write_csv, read_csv
    from types import SimpleNamespace
    source, output = tmp_path / "input.csv", tmp_path / "output.csv"
    rows = [{"retailer_sku_id": str(i), "seller_id": "7", "discount_type": "",
             "parse_status": "", "fetch_method": ""} for i in range(1, 7)]
    write_csv(source, rows, columns=list(rows[0]))
    args = SimpleNamespace(input=str(source), output=str(output), limit=0, force=False, timeout=0)
    with patch.object(badges, "fetch_discount_type", return_value={"success": False, "error": "blocked"}) as fetch:
        manifest = badges.run(args)
    assert fetch.call_count == 3
    assert manifest["stats"]["not_attempted_after_stop"] == 3
    assert len(read_csv(output)) == 6


def test_review_repeated_page_is_partial_not_infinite():
    response = page(1, ["body"] * 18 + ["", ""])
    repeated = deepcopy(response)
    repeated["data"]["review"]["page"] = 2
    with patch.object(review_api, "_fetch_review_page_direct", return_value={"success": False}), patch.object(
        review_api, "_fetch_review_page_zenrows", return_value={"success": False}), patch.object(
        recovery, "fetch", side_effect=[response, repeated]) as fetch:
        result = review_api.fetch_reviews("10")
    assert result["error"] == "review_page_repeated" and result["partial_validated"]
    assert fetch.call_count == 2


@pytest.mark.parametrize("sku,capacity,remaining", [
    ("123", True, ()), ("123", False, ("ref_capacity",)),
    ("999", True, ("ref_refrigerator_type", "ref_capacity")),
    ("123", True, None),
])
def test_mode3_extract_once_before_paid_fields(monkeypatch, sku, capacity, remaining):
    from seda.step08_detail_enrichment import _backfill_casas_zenrows_fields
    monkeypatch.setenv("SEDA_PRODUCT_LINE", "REF")
    monkeypatch.setenv("SEDA_CASAS_BAHIA_MIN_INTERVAL_SECONDS", "0")
    session = recovery._Session()
    session.browser, session.frame = Mock(), {}
    monkeypatch.setattr(recovery, "_SESSION", session)
    specs = [{"name": "Quantidade de Portas", "value": "4"}]
    if capacity:
        specs.append({"name": "Capacidade total", "value": "377L"})
    product_data = {"id": 1, "sku": {"id": sku}, "name": "Geladeira Consul CRM44MK",
                    "specGroups": [{"name": "Especificacoes", "specs": specs}]}
    payload = {"props": {"pageProps": {"product": product_data}}}
    html = '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(payload) + '</script>'
    driver = session.browser.driver
    driver.execute_async_script.return_value = {"status_code": 200, "text": html}
    row = {"retailer": "Casas Bahia", "product_line": "REF", "item": "123",
           "product_url": "https://www.casasbahia.com.br/a/p/123",
           "retailer_sku_name": product_data["name"], "sku": "CRM44MK"}
    rows = [dict(row, ref_capacity="400L"), dict(row)]
    with patch("seda.step08_detail_enrichment._casas_zenrows_field_recovery_enabled", return_value=remaining is not None), patch(
        "seda.casas_bahia.pdp_field_recovery.fetch_pdp_fields_via_zenrows",
        return_value={"detail": {"ref_capacity": "350L"}, "request_count": 1, "attempts": []}) as paid:
        checkpoint = Mock()
        _backfill_casas_zenrows_fields(rows, "unused.csv", checkpoint_every=2, checkpoint_writer=checkpoint)
    driver.execute_async_script.assert_called_once()
    assert rows[0]["ref_capacity"] == "400L"
    if remaining:
        paid.assert_called_once()
        assert paid.call_args.args[1] == remaining
        assert rows[1]["ref_capacity"] == "350L"
    else:
        paid.assert_not_called()
        assert rows[1]["ref_capacity"] == "377L"
        checkpoint.assert_called_once_with(rows)
    assert rows[1].get("ref_refrigerator_type", "") == ("4 portas" if sku == "123" else "")


def test_pdp_browser_only_accepts_casas_and_bounds_failure(monkeypatch):
    session = recovery._Session()
    session.browser, session.frame = Mock(), {}
    monkeypatch.setattr(recovery, "_SESSION", session)
    monkeypatch.setenv("SEDA_CASAS_BAHIA_MIN_INTERVAL_SECONDS", "0")
    driver = session.browser.driver
    driver.execute_async_script.return_value = {"status_code": 403, "text": ""}
    assert recovery.fetch_product_html("https://example.org/p/123")["error"] == "unsupported_product_url"
    for _ in range(4):
        result = recovery.fetch_product_html("https://www.casasbahia.com.br/a/p/123")
    assert result["error"] == "browser_recovery_circuit_open"
    assert driver.execute_async_script.call_count == 3


@pytest.mark.parametrize("reason", ["redirect_loop", "access_denied"])
def test_detail_home_failure_only_restarts_on_redirect(reason):
    session = recovery._Session()
    browsers = [Mock(), Mock()]
    responses = [{"success": False, "error": reason}, {"success": True, "document_frame": {"id": "new"}}]
    with patch("seda.casas_bahia.browser_probe_session.ProbeBrowserSession", side_effect=browsers) as factory, patch.object(
        document, "_navigate", side_effect=responses), patch.object(recovery.time, "sleep"), patch.object(
        browser_api, "_browser_fetch", return_value=({"status_code": 200}, {"id": 1})) as fetch:
        result = session.fetch("test", {}, "GET", {}, None)
        browsers[0].close.assert_called_once()
        if reason == "redirect_loop":
            assert result["success"] and factory.call_count == 2
            assert fetch.call_args.args[-1] == {"id": "new"}
        else:
            assert result["error"] == reason and factory.call_count == 1
            fetch.assert_not_called()


def test_search_redirect_retry_keeps_previous_page_checks():
    from seda.casas_bahia import search_fallback
    session = search_fallback.SearchSession()
    session.browser = Mock()
    previous = session.browser
    session.page_ids["tv"] = {"1": ["123"]}
    with patch.object(session, "_listing", side_effect=[RuntimeError("net::ERR_TOO_MANY_REDIRECTS"),
                                                       {"success": True}]), patch.object(
        search_fallback, "ProbeBrowserSession") as factory:
        assert session.listing(URL)["success"]
        previous.close.assert_called_once()
        factory.assert_called_once_with(start_minimized=True)
        assert session.page_ids == {"tv": {"1": ["123"]}}
    with patch.object(session, "_listing", side_effect=RuntimeError("net::ERR_TOO_MANY_REDIRECTS")) as again:
        with pytest.raises(RuntimeError):
            session.listing(URL)
        again.assert_called_once()


def test_review_cache_reuses_only_success_and_never_repeats_paid_cost(monkeypatch):
    for name in ("PRODUCT_SOURCE", "FREIGHT", "PICKUP", "RECS"):
        monkeypatch.setenv("SEDA_CASAS_BAHIA_" + name + "_API", "0")
    cache = {}
    row = {"retailer": "Casas Bahia", "retailer_product_id": "10", "product_url": URL}
    success = {"success": True, "reviews": ["ok"], "summary": "summary",
               "headers": {"X-Request-Cost": "10"}, "zenrows_requested": True}
    first, second = dict(row), dict(row, seller_id="22")
    with patch.object(review_api, "fetch_reviews", side_effect=[{"success": False}, success, success, success]) as fetch:
        _merge_casas_bahia_apis(dict(row), review_cache=cache)
        _merge_casas_bahia_apis(first, review_cache=cache)
        _merge_casas_bahia_apis(second, review_cache=cache)
        assert fetch.call_count == 2
        assert first["detailed_review_content"] == second["detailed_review_content"]
        assert "reviews_cost:10" in first["parse_status"]
        assert "reviews_cost" not in second["parse_status"] and "zenrows" not in second["parse_status"]
        assert "casas_bahia_reviews_cache" in second["fetch_method"]
        _merge_casas_bahia_apis(dict(row, retailer_product_id="11"), review_cache=cache)
        _merge_casas_bahia_apis(dict(row, detailed_review_content=json.dumps(["old"] * 20)), review_cache=cache)
        assert fetch.call_count == 4 and fetch.call_args.kwargs["limit"] == 1


def test_rate_limit_waits_before_fallback_and_shares_pdp_pacing():
    from seda.casas_bahia import _net
    direct = Mock()
    direct.get.return_value = Mock(status_code=429, headers={"Retry-After": "8"})
    session = recovery._Session()
    session.browser, session.frame = Mock(), {}
    with patch.object(_net, "throttle") as pace, patch.object(review_api, "sleep_backoff") as wait, patch.object(
        browser_api, "_browser_fetch", return_value=({"status_code": 503, "error": "unavailable"}, None)), patch.object(
        _net, "sleep_backoff") as backoff:
        assert not review_api._fetch_review_page_direct(direct, "10", 1, 20, 5)["success"]
        wait.assert_called_once_with(0, retry_after=8)
        direct.get.assert_called_once()
        for _ in range(2):
            session.fetch(detail_api.PRODUCT_SOURCE_URL, {}, "GET", {}, None)
        assert [c.args[0] for c in backoff.call_args_list] == [0, 1]
        assert pace.call_count == 3
        assert all((c.args or (c.kwargs["host"],))[0] == "cb_pdp" for c in pace.call_args_list)
