"""Mode-3 handoff. No external browser, DB or paid requests."""
import json
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

from seda import step08_detail_enrichment as detail
from seda.casas_bahia import browser_api, listing_modes, search_fallback, seleniumbase_backup as sb
from seda.casas_bahia.seleniumbase_runtime import seleniumbase_worker as worker
from seda.magalu import zenrows_client
from seda.step14_db_load import _db_value
from seda.step15_final_output import _format_row
from test_casas_bahia_listing_hybrid import _listing_html, TV_URL
from test_casas_mode3_price_recovery import row


@pytest.fixture(autouse=True)
def mode(monkeypatch):
    monkeypatch.setenv("SEDA_ACTIVE_RETAILER", "casas_bahia")
    monkeypatch.setenv("SEDA_PRODUCT_LINE", "TV")
    monkeypatch.setenv("SEDA_CASAS_BAHIA_LISTING_MODE", "3")
    monkeypatch.setenv("SEDA_CASAS_BAHIA_SELENIUMBASE", "1")
    monkeypatch.setattr(sb, "_SESSION", None)
    monkeypatch.setattr(sb, "_FAILURES", sb.tv_coverage.Failures())
    monkeypatch.setattr(sb.tv_coverage.listing_failures, "failed", {})
    monkeypatch.setattr(search_fallback, "_SESSION", None)
    monkeypatch.setattr(browser_api, "_SESSION", None)
    monkeypatch.setattr(sb, "SeleniumBaseSession", Mock(side_effect=AssertionError("external browser")))


def test_bat_runtime_and_isolation(monkeypatch):
    for name in ("tv", "tv_ref_ldy"):
        bat = (Path(__file__).parents[1] / f"run_casas_bahia_{name}_full.bat").read_bytes()
        assert b"SEDA_CASAS_BAHIA_LISTING_MODE=3" in bat
        assert b"SEDA_CASAS_BAHIA_SELENIUMBASE=1" in bat
    assert listing_modes.selected_mode() == "3" and sb.enabled()
    assert "seleniumbase==4.58.3" in (sb.RUNTIME / "requirements-seleniumbase.txt").read_text()
    monkeypatch.setattr(worker, "version", lambda name: "0")
    with pytest.raises(RuntimeError, match="dependency_mismatch"):
        worker.check_runtime()
    for key, value in [("LISTING_MODE", "1"), ("LISTING_MODE", "1-1"), ("LISTING_MODE", "2"),
                       ("LISTING_MODE", "4"), ("SELENIUMBASE", "0")]:
        with monkeypatch.context() as m:
            m.setenv("SEDA_CASAS_BAHIA_" + key, value)
            assert not sb.enabled()
    for line in ("REF", "LDY"):
        monkeypatch.setenv("SEDA_PRODUCT_LINE", line)
        assert not sb.enabled()


def test_listing_handoff_and_wrong_page(monkeypatch):
    monkeypatch.setattr(browser_api, "fetch_listing", lambda *a, **kw: {"success": False})
    monkeypatch.setattr(search_fallback.SearchSession, "listing", Mock(side_effect=RuntimeError()))
    monkeypatch.setattr(search_fallback, "pace", lambda: None)
    paid = Mock(return_value=Mock(success=False, status_code=0, error="zenrows_disabled"))
    monkeypatch.setattr(zenrows_client, "request_url", paid)
    browser = Mock()
    monkeypatch.setattr(sb, "SeleniumBaseSession", lambda: browser)
    browser.request.return_value = dict(raw=_listing_html(), final=TV_URL, responses=[])
    result = listing_modes.fetch_listing(TV_URL)
    assert result["success"] and result["method"] == "seleniumbase_listing" and result["status_code"] == 0
    assert [call.args[0] for call in browser.request.call_args_list] == ["fetch", "search_casas"]
    paid.assert_not_called()
    assert not listing_modes.fetch_listing(TV_URL.replace("page=1", "page=2"))["success"]
    paid.assert_called_once()
    listing_modes.close_browsers()
    browser.close.assert_called_once()


def test_worker_uses_lab_chrome_conditions(monkeypatch):
    import io
    import sys
    from contextlib import nullcontext
    from types import SimpleNamespace
    driver = Mock()
    driver.cdp.get_page_source.return_value = "<html></html>"
    driver.cdp.get_current_url.return_value = TV_URL
    launch = Mock(return_value=nullcontext(driver))
    guard = Mock(free_debug_port=Mock(return_value=46543))
    search = SimpleNamespace(INPUT="input", SUBMIT="button", wait_for_result=Mock())
    monkeypatch.setitem(sys.modules, "seleniumbase", SimpleNamespace(SB=launch))
    monkeypatch.setitem(sys.modules, "seleniumbase_isolation", guard)
    monkeypatch.setitem(sys.modules, "casas_browser_search", search)
    monkeypatch.setattr(worker, "check_runtime", Mock())
    monkeypatch.setattr(worker, "observe", lambda _: (list, None))
    monkeypatch.setattr(worker, "emit", Mock())
    home = "https://www.casasbahia.com.br/"
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(dict(op="fetch", url=home)) + '\n{"op":"search_casas"}\n'))
    worker.run()
    settings = launch.call_args.kwargs
    assert settings["uc"] and settings["test"] and settings["ad_block"] and not settings["headless"]
    assert settings["locale_code"] == "pt-BR" and settings["user_data_dir"]
    assert settings["chromium_arg"] == "--remote-debugging-port=46543"
    guard.install_probe_guard.assert_called_once()
    guard.verify_debug_owner.assert_called_once_with(46543)
    driver.activate_cdp_mode.assert_called_once_with(home)
    driver.sleep.assert_called_once_with(3)
    driver.cdp.type.assert_called_once_with("input", "TV")
    driver.cdp.click.assert_called_once_with("button")
    search.wait_for_result.assert_called_once()


def page(source, *, seller=22161, sku=55071153, pid=87459673):
    state = dict(
        Product=dict(product=dict(id=pid, name='Smart TV 65" Hisense 65Q6QV', description="Smart TV",
                                  specGroups=[dict(name="TV", specs=[dict(name="Modelo", value="65Q6QV"),
                                                                      dict(name="Ano de lançamento", value="2025")])]),
                     sku=dict(id=sku)),
        ProductPrice=dict(fetched=True, buyButtonEnabled=True,
                          sellPrice=dict(productId=pid, skuId=sku, sellerId=seller,
                                         priceBefore=3000, priceValue=2250, priceWithoutDiscount=2500),
                          paymentMethodDiscount=dict(hasDiscount=True, discontIsValid=True, sellPriceWithDiscount=2250)),
        Review=dict(fetched=True, page=1, rating=4.5, ratingQty=5, recommendationPercentage=0, orderBy="DATE",
                    aiSummary=dict(aiSummaryText="summary"), userReviews=[dict(id=1, text="Good"),
                    dict(id=1, text="Good"), dict(id=2, text="")]),
    )
    raw = '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(dict(props=dict(initialState=state))) + '</script>'
    return dict(final=source["product_url"], raw=raw, responses=[])


def test_detail_without_api_through_publication(monkeypatch):
    source = row()
    result = page(source)
    result["responses"] = [
        (["similar", "87459673", "55071153", "similar_itens"], {"data": {"products": [{"title": "Smart TV TCL"}]}}),
        (["freight", "55071153", "22161"], {"options": [{"name": "Normal", "deadline": "3 dias"}]}),
        (["pickup", "55071153", "22161"], {"prazo": {"textoFormatado": "2h"}}),
        (["discount", "55071153", "22161"], {"value": {"destaques": [{"titulo": "Cupom 10%"}]}}),
    ]
    monkeypatch.setattr(sb, "_open", Mock(return_value=result))
    trace = []
    detail._recover_casas_seleniumbase(source, trace, 1)
    assert trace[0]["success"] and source["model_year"] == "2025"
    assert source["final_sku_price"] == "R$2.250,00" and source["savings"] == "Baixou 17%"
    assert source["recommendation_intent"].startswith("0%") and source["count_of_reviews"] == "5"
    assert json.loads(source["detailed_review_content"]) == ["Good"]
    assert "reviews_partial:" in source["parse_status"]
    assert source["summarized_review_content"] == "summary"
    assert json.loads(source["retailer_sku_name_similar"]) == ["Smart TV TCL"]
    assert "3 dias" in source["delivery_availability"] and "2h" in source["pick_up_availability"]
    assert "10%" in source["discount_type"]
    final = _format_row(source, datetime.now())
    assert final["sku"] == "65Q6QV" and _db_value("final_sku_price", final["final_sku_price"]) is not None


@pytest.mark.parametrize("changes", [{"sku": 99}, {"pid": 99}, {"final": "https://www.casasbahia.com.br/p/99"}])
def test_conflict_does_not_leak_fields(monkeypatch, changes):
    source = row()
    before = dict(source)
    result = page(source, **{k: v for k, v in changes.items() if k != "final"})
    result.update({k: v for k, v in changes.items() if k == "final"})
    monkeypatch.setattr(sb, "_open", Mock(return_value=result))
    trace = []
    detail._recover_casas_seleniumbase(source, trace, 1)
    assert not trace[0]["success"] and source == before


def test_preserve_verified_fields_and_seller(monkeypatch):
    source = row(seller="123", detailed_review_content='["original"]', star_rating="5", model_year="2022")
    monkeypatch.setattr(sb, "_open", Mock(return_value=page(source)))
    detail._recover_casas_seleniumbase(source, [], 1)
    assert not source["final_sku_price"] and source["seller_id"] == "123"
    assert source["model_year"] == "2022" and source["star_rating"] == "5"
    assert source["detailed_review_content"] == '["original"]'
    assert "casas_mode3_price_pending" in source["parse_status"]


def test_only_scoped_response_identities():
    assert worker.route("https://pdp-api.casasbahia.com.br/api/v3/reviews/product/123/source/CB?page=1&orderBy=MOST_USEFUL") == ("review", "123", "1", "MOST_USEFUL")
    assert worker.route("https://other.example/api/v2/sku/source/CB?skuId=123") is None
    assert worker.route("https://pdp-api.casasbahia.com.br/api/v2/sku/42/freight/seller/21/zipcode/123/source/CB") == ("freight", "42", "21")


def test_real_denial_and_reuse(monkeypatch):
    blocked = dict(raw="<html><title>Access Denied</title></html>", final=TV_URL, responses=[])
    source = row()
    opened = Mock(side_effect=[blocked, page(source)])
    monkeypatch.setattr(sb, "_open", opened)
    detail._recover_casas_seleniumbase(source, [], 1)
    assert opened.call_count == 2 and source["final_sku_price"] == "R$2.250,00"
    source.update(parse_status="reviews_api_failed:403", final_sku_price="R$1.000,00")
    monkeypatch.setattr(sb, "_open", Mock(return_value=page(source)))
    detail._recover_casas_seleniumbase(source, [], 1)
    assert source["final_sku_price"] == "R$1.000,00"
    monkeypatch.setattr(sb, "_open", Mock(return_value=blocked))
    trace = []
    detail._recover_casas_seleniumbase(source, trace, 1)
    assert trace[0]["error"] == "access_denied"


def test_detail_checkpoint_when_api_unavailable(tmp_path, monkeypatch):
    from seda.step00_config import write_csv, read_csv, OUTPUT_COLUMNS
    target = tmp_path / "output" / "seda_final_targets.csv"
    output = target.with_name("final_output_enriched.csv")
    source = row(seller="", origin="bsr")
    write_csv(target, [source], columns=OUTPUT_COLUMNS)
    for key, value in {
        "SEDA_DETAIL_TARGET_CSV": str(target), "SEDA_DETAIL_OUTPUT_CSV": str(output),
        "SEDA_DETAIL_SKIP": "0", "SEDA_DETAIL_LIMIT": "0", "SEDA_DETAIL_WORKER_ID": "",
        "SEDA_DETAIL_FALLBACK_FETCH": "0", "SEDA_MAGALU_DETAIL_WORKERS": "1",
        "SEDA_MAGALU_SHIPPING_BACKFILL_ONLY": "0", "SEDA_CASAS_BAHIA_API_ENRICH": "0",
    }.items():
        monkeypatch.setenv(key, value)
    for name in ("_magalu_graphql_detail", "_merge_magalu_reviews", "_merge_magalu_pdp_html",
                 "_merge_magalu_similar", "_merge_magalu_review_pages"):
        monkeypatch.setattr(detail, name, Mock(return_value=None))
    for name in ("_backfill_magalu_detail_blanks", "_backfill_magalu_tv_skus_from_title_url",
                 "_backfill_magalu_zenrows_fields", "_backfill_casas_zenrows_fields",
                 "_backfill_magalu_shipping_blanks"):
        monkeypatch.setattr(detail, name, lambda rows, *args, **kwargs: rows)
    monkeypatch.setattr(sb, "_open", Mock(return_value=page(source)))
    detail._run_detail_main(tmp_path, is_worker=False)
    saved = read_csv(output)[0]
    assert saved["seller_id"] == "22161" and saved["final_sku_price"] == "R$2.250,00"
    assert saved["model_year"] == "2025" and "casas_seleniumbase_pdp" in saved["fetch_method"]
    assert "price_pending" not in saved["parse_status"] and sb._open.call_count == 1


def test_exact_alternative_seller_and_malformed_section(monkeypatch):
    source = row(seller="123")
    result = page(source)
    result["raw"] = result["raw"].replace('"ProductPrice": {',
        '"ProductPrice": {"sellers":[{"id":123,"sellPrice":2600,"lastPrice":2800,"buyButtonEnabled":true}],')
    result["responses"] = [(["similar", "87459673", "55071153", "similar_itens"], {"data": "invalid"})]
    monkeypatch.setattr(sb, "_open", Mock(return_value=result))
    trace = []
    detail._recover_casas_seleniumbase(source, trace, 1)
    assert source["final_sku_price"] == "R$2.600,00" and source["seller_id"] == "123"
    assert trace[0]["error"] == "invalid_supplementary_data" and source["star_rating"] == "4.5"


def test_review_order_identity_and_paging(monkeypatch):
    source = row()
    result = page(source)
    for pid, n, text in [("999", 1, "other"), ("87459673", 1, "useful"), ("87459673", 2, "second")]:
        result["responses"].append((["review", pid, str(n), "MOST_USEFUL"],
                                    {"review": dict(page=n, userReviews=[dict(id=n, text=text)], lastPage=n == 2)}))
    monkeypatch.setattr(sb, "_open", Mock(return_value=result))
    detail._recover_casas_seleniumbase(source, [], 1)
    assert json.loads(source["detailed_review_content"]) == ["useful", "second"]
    assert source["star_rating"] == "4.5" and source["summarized_review_content"] == "summary"
    assert "reviews_partial:" not in source["parse_status"]
