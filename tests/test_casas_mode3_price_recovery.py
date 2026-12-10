"""Offline original-listing seller recovery, publication and browser contracts."""
from copy import deepcopy
from datetime import datetime
from unittest.mock import Mock, patch

import pytest

from seda import step07_final_targets as targets, step08_detail_enrichment as detail
from seda.casas_bahia import mode3_price_recovery as recovery, mode3_prices
from seda.casas_bahia import browser_api, price_api
from seda.casas_bahia import browser_listing_url_first as quotes
from seda.step00_config import read_csv, write_csv, OUTPUT_COLUMNS
from seda.step15_final_output import _format_row
from seda.step14_db_load import _db_value


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setenv("SEDA_CASAS_BAHIA_LISTING_MODE", "3")
    monkeypatch.setenv("SEDA_PRODUCT_LINE", "TV")
    monkeypatch.setenv("SEDA_CASAS_BAHIA_API_ENRICH", "1")
    monkeypatch.setattr(price_api, "_headers", lambda: {})
    monkeypatch.setattr(price_api, "_params", lambda: {"cep": "01010010"})
    monkeypatch.setattr(recovery.time, "sleep", lambda _: None)


def row(seller="22161", origin="main", **changes):
    result = {"retailer": "Casas Bahia", "product_line": "TV", "retailer_product_id": "87459673",
              "product_url": "https://www.casasbahia.com.br/smart-tv-hisense/p/55071153",
              "sku": "65Q6QV", "seller_id": seller, "final_sku_price": "", "original_sku_price": "",
              "savings": "", "discount_type": "", "main_rank": "20" if origin == "main" else "",
              "bsr_rank": "5" if origin == "bsr" else "", "parse_status":
              "listing_casas_bahia_partner_api+casas_mode3_price_pending+casas_listing_price_pending"}
    result.update(changes)
    return result


def offer(seller="22161", price=3558.9, **changes):
    result = {"productId": "87459673", "skuId": "55071153", "sellerId": seller,
              "currentPrice": price, "standardPrice": price, "oldPrice": None,
              "availability": {"IdSku": "55071153", "IdLojista": seller}}
    result.update(changes)
    return result


def reply(*offers):
    return {"success": True, "status_code": 200, "offers": list(offers)}


def test_detail_api_fills_pending_price_before_final_recovery(monkeypatch):
    for name in ("PRODUCT_SOURCE", "FREIGHT", "PICKUP", "RECS", "REVIEW"):
        monkeypatch.setenv("SEDA_CASAS_BAHIA_" + name + "_API", "0")
    source = row(seller="")
    fetch = Mock(side_effect=[reply(offer(skuId="999")), reply(offer())])
    trace = []

    detail._merge_casas_bahia_apis(source, price_fetcher=fetch, price_cache={}, trace_rows=trace, row_index=6)

    assert source["final_sku_price"] == "R$3.558,90"
    assert source["seller_id"] == "22161"
    assert not mode3_prices.pending(source)
    assert fetch.call_count == 2
    assert _format_row(source, datetime(2026, 12, 10))["final_sku_price"] == "R$3.558,90"
    final_fetch = Mock()
    detail._backfill_casas_listing_prices([source], fetcher=final_fetch)
    final_fetch.assert_not_called()


def test_detail_price_failure_keeps_final_recovery_available(monkeypatch):
    for name in ("PRODUCT_SOURCE", "FREIGHT", "PICKUP", "RECS", "REVIEW"):
        monkeypatch.setenv("SEDA_CASAS_BAHIA_" + name + "_API", "0")
    source = row()
    detail._merge_casas_bahia_apis(source, price_fetcher=Mock(return_value=reply(offer(skuId="999"))), price_cache={})
    assert source["final_sku_price"] == "" and mode3_prices.pending(source)

    detail._backfill_casas_listing_prices([source], fetcher=Mock(return_value=reply(offer())))
    assert source["final_sku_price"] == "R$3.558,90" and not mode3_prices.pending(source)


def test_detail_pipeline_saves_api_price_before_final_pass(tmp_path, monkeypatch):
    source = row(seller="", product_line="REF", retailer_product_id="87599435",
                 product_url="https://www.casasbahia.com.br/geladeira/p/1576385899")
    target = tmp_path / "output" / "seda_final_targets.csv"
    output = tmp_path / "output" / "final_output_enriched.csv"
    write_csv(target, [source], columns=OUTPUT_COLUMNS)
    for key, value in {
        "SEDA_DETAIL_TARGET_CSV": str(target), "SEDA_DETAIL_OUTPUT_CSV": str(output),
        "SEDA_DETAIL_SKIP": "0", "SEDA_DETAIL_LIMIT": "0", "SEDA_DETAIL_WORKER_ID": "",
        "SEDA_DETAIL_FALLBACK_FETCH": "0", "SEDA_MAGALU_DETAIL_WORKERS": "1",
        "SEDA_MAGALU_SHIPPING_BACKFILL_ONLY": "0", "SEDA_ACTIVE_RETAILER": "casas_bahia",
        "SEDA_PRODUCT_LINE": "REF",
    }.items():
        monkeypatch.setenv(key, value)
    for name in ("PRODUCT_SOURCE", "FREIGHT", "PICKUP", "RECS", "REVIEW"):
        monkeypatch.setenv("SEDA_CASAS_BAHIA_" + name + "_API", "0")
    for name in ("_magalu_graphql_detail", "_merge_magalu_reviews", "_merge_magalu_pdp_html",
                 "_merge_magalu_similar", "_merge_magalu_review_pages"):
        monkeypatch.setattr(detail, name, Mock(return_value=None))
    for name in ("_backfill_magalu_detail_blanks", "_backfill_magalu_tv_skus_from_title_url",
                 "_backfill_magalu_zenrows_fields", "_backfill_casas_zenrows_fields",
                 "_backfill_magalu_shipping_blanks"):
        monkeypatch.setattr(detail, name, lambda rows, *args, **kwargs: rows)
    from seda.casas_bahia import browser_recovery
    def api_reply(sku):
        return {"success": True, "status_code": 200, "data": {"Ofertas": [{
            "PrecoVenda": {"IdProduto": 87599435, "IdSku": sku, "IdLojista": 24506, "Preco": 2289},
            "DescontoFormaPagamento": {"PrecoVendaComDesconto": 2243.22, "DescricaoDesconto": "no PIX"},
        }]}}
    fetch = Mock(side_effect=[api_reply(1576385905), api_reply(1576385899)])
    monkeypatch.setattr(browser_recovery, "fetch", fetch)

    detail._run_detail_main(tmp_path, is_worker=False)

    saved = read_csv(output)[0]
    assert saved["final_sku_price"] == "R$2.243,22"
    assert saved["seller_id"] == "24506"
    assert not mode3_prices.pending(saved)
    assert "casas_bahia_detail_price_api" in saved["fetch_method"]
    assert fetch.call_count == 2


def test_detail_price_adapter_uses_shared_browser_and_preserves_exact_identity(monkeypatch):
    from seda.casas_bahia import browser_recovery
    response = {"success": True, "status_code": 200, "data": {"Ofertas": [
        {"PrecoVenda": {"IdProduto": 87459673, "IdSku": 55071153, "IdLojista": 22161, "Preco": 3558.9}}
    ]}}
    fetch = Mock(return_value=response)
    monkeypatch.setattr(browser_recovery, "fetch", fetch)
    result = recovery.fetch_detail_price([{"id": "87459673", "sku": "55071153", "lojista": "22161"}])
    assert result["success"] and result["offers"][0]["skuId"] == "55071153"
    assert fetch.call_args.kwargs["body"] == {"produtos": [], "skus": [{"idLojista": 22161, "idSku": 55071153}]}
    assert fetch.call_args.kwargs["label"] == "detail_price_87459673_55071153"


def test_shared_browser_accepts_price_key_only_for_exact_price_endpoint(monkeypatch):
    from seda.casas_bahia import browser_recovery
    session = Mock()
    session.fetch.return_value = {"success": True, "status_code": 200, "data": {}}
    monkeypatch.setattr(browser_recovery, "_SESSION", session)
    headers = {"apikey": "test-key", "accept": "application/json", "private-header": "ignore"}

    browser_recovery.fetch(price_api.PRICE_URL, method="POST", headers=headers)
    assert session.fetch.call_args.args[3]["apikey"] == "test-key"
    assert "private-header" not in session.fetch.call_args.args[3]
    assert not browser_recovery.fetch("https://api.casasbahia.com.br/other", headers=headers)["success"]
    browser_recovery.fetch("https://pdp-api.casasbahia.com.br/example", headers=headers)
    assert "apikey" not in session.fetch.call_args.args[3]


def test_main_and_bsr_keep_their_seller_and_distinct_prices():
    rows = [row(bsr_rank="5"), row("10037", "bsr")]
    fetch = Mock(return_value=reply(offer("10037", 3779.11), offer()))
    trace = []
    detail._backfill_casas_listing_prices(rows, fetcher=fetch, trace_rows=trace)
    assert [r["final_sku_price"] for r in rows] == ["R$3.558,90", "R$3.779,11"]
    assert [r["seller_id"] for r in rows] == ["22161", "10037"]
    assert fetch.call_count == 2
    assert [c.args[0][0]["lojista"] for c in fetch.call_args_list] == ["22161", "10037"]
    assert "origin:main;listing_seller:22161" in trace[0]["detail"]
    assert "origin:bsr;listing_seller:10037" in trace[1]["detail"]
    assert all(not mode3_prices.pending(r) for r in rows)


def test_merge_main_priority_and_bsr_only_provenance_are_preserved():
    main = row()
    same_bsr = row("10037", "bsr", final_sku_price="R$3.779,11", parse_status="listing")
    bsr_only = row("10037", "bsr", product_url="https://www.casasbahia.com.br/tv/p/55071154")
    original_main, original_bsr = deepcopy(main), deepcopy(bsr_only)
    with patch.object(targets, "read_csv", side_effect=[[main], [same_bsr, bsr_only], [same_bsr, bsr_only]]), \
            patch.object(targets, "write_csv") as write:
        targets.main()
    merged = write.call_args.args[1]
    assert len(merged) == 2
    assert merged[0]["seller_id"] == original_main["seller_id"] and merged[0]["final_sku_price"] == ""
    assert merged[0]["main_rank"] == "20" and merged[0]["bsr_rank"] == "5"
    assert merged[1] == original_bsr


def test_recovery_survives_checkpoint_csv_reload_final_output_and_db_conversion(tmp_path):
    rows, trace = [row()], []
    checkpoint = tmp_path / "enriched.csv"
    detail._backfill_casas_listing_prices(rows, fetcher=Mock(return_value=reply(offer())), trace_rows=trace,
        checkpoint_every=1, checkpoint_writer=lambda values: write_csv(checkpoint, values, columns=OUTPUT_COLUMNS))
    saved = read_csv(checkpoint)[0]
    assert not mode3_prices.pending(saved) and "casas_listing_price_pending" not in saved["parse_status"]
    output = _format_row(saved, datetime(2026, 10, 30))
    assert output["final_sku_price"] == "R$3.558,90"
    assert _db_value("final_sku_price", output["final_sku_price"]) is not None
    fetch = Mock()
    detail._backfill_casas_listing_prices([saved], fetcher=fetch)
    fetch.assert_not_called()


@pytest.mark.parametrize("bad", [offer("10037", 3779.11), offer(skuId="999"), offer(productId="999"),
                                   offer(currentPrice=0), offer(availability={"IdLojista": "10037"})])
def test_wrong_identity_or_invalid_price_cannot_release_pending(bad):
    source = row()
    detail._backfill_casas_listing_prices([source], fetcher=Mock(return_value=reply(bad)))
    assert source["seller_id"] == "22161" and source["final_sku_price"] == ""
    assert mode3_prices.pending(source) and "casas_mode3_price_failed:" in source["parse_status"]
    assert _format_row(source, datetime(2026, 10, 30))["final_sku_price"] == ""


def test_unverified_backfill_price_is_replaced_only_after_exact_recovery():
    source = row(final_sku_price="999", original_sku_price="1000", savings="unknown")
    detail._backfill_casas_listing_prices([source], fetcher=Mock(return_value=reply(offer())))
    assert source["final_sku_price"] == "R$3.558,90" and source["original_sku_price"] == ""
    assert not mode3_prices.pending(source)


def test_duplicate_identity_cached_but_sellers_never_share_quotes():
    sources = [row(), row(), row("10037", "bsr")]
    fetch = Mock(return_value=reply(offer(), offer("10037", 3779.11)))
    trace = []
    detail._backfill_casas_listing_prices(sources, fetcher=fetch, trace_rows=trace)
    assert fetch.call_count == 2
    assert [t["attempt"] for t in trace] == [1, 0, 1]


@pytest.mark.parametrize("changes", [{"seller_id": "bad"}, {"main_rank": "", "bsr_rank": ""}])
def test_missing_listing_context_is_not_guessed(changes):
    source, fetch = row(**changes), Mock()
    detail._backfill_casas_listing_prices([source], fetcher=fetch)
    fetch.assert_not_called()
    assert mode3_prices.pending(source) and source["final_sku_price"] == ""


def test_complete_quotes_api_disabled_and_other_retailers_are_untouched(monkeypatch):
    sources = [row(final_sku_price="R$42,00", parse_status="listing"), row(retailer="Magalu")]
    original, fetch = deepcopy(sources), Mock()
    detail._backfill_casas_listing_prices(sources, fetcher=fetch)
    assert sources == original
    monkeypatch.setenv("SEDA_CASAS_BAHIA_API_ENRICH", "0")
    detail._backfill_casas_listing_prices([row()], fetcher=fetch)
    fetch.assert_not_called()


def test_transport_uses_mode3_browser_request_and_returns_all_seller_offers():
    session = Mock()
    raw = {"Ofertas": [{"PrecoVenda": {"IdProduto": 87459673, "IdSku": 55071153,
                         "IdLojista": seller, "Preco": price},
                        "Disponibilidade": {"IdSku": 55071153, "IdLojista": seller}}
                       for seller, price in ((10037, 3779.11), (22161, 3558.9))]}
    with patch.object(browser_api, "_APISession", return_value=session) as create, \
            patch.object(browser_api, "_browser_fetch", return_value=({"status_code": 200}, raw)) as api, \
            patch.object(price_api, "fetch_listing_prices", side_effect=AssertionError("no direct REST")):
        fetcher = recovery.BrowserPriceFetcher()
        try:
            for seller in (22161, 10037):
                result = fetcher([{"id": 87459673, "sku": 55071153, "lojista": seller}])
                assert result["success"] and len(result["offers"]) == 2
                args = api.call_args.args
                assert args[1] == price_api.PRICE_URL and args[2]["IdRegiao"] == "126000"
                assert args[2]["cep"] == "01010010" and args[3] == "POST" and args[6] == 25
                assert args[5]["skus"] == [{"idLojista": seller, "idSku": 55071153}]
            create.assert_called_once()
            session._bootstrap.assert_called_once_with("https://www.casasbahia.com.br/tv/b", 45)
        finally:
            fetcher.close()
        session.close.assert_called_once()


def test_browser_stops_after_three_network_failures_and_does_not_retry_start():
    with patch.object(browser_api, "_APISession") as create, \
            patch.object(browser_api, "_browser_fetch", return_value=({"status_code": 403}, None)) as api:
        fetch = recovery.BrowserPriceFetcher()
        for _ in range(5):
            assert not fetch([{"id": 1, "sku": 2, "lojista": 3}])["success"]
        assert api.call_count == 3
        fetch.close()
        create.return_value._bootstrap.side_effect = RuntimeError("private-marker")
        fetch = recovery.BrowserPriceFetcher()
        for _ in range(2):
            assert not fetch([{"id": 1, "sku": 2, "lojista": 3}])["success"]
        assert api.call_count == 3
        fetch.close()


def test_owned_browser_closes_if_checkpoint_fails():
    with patch.object(recovery, "BrowserPriceFetcher") as create:
        create.return_value.return_value = reply(offer())
        with pytest.raises(RuntimeError):
            detail._backfill_casas_listing_prices([row()], checkpoint_every=1,
                checkpoint_writer=Mock(side_effect=RuntimeError("checkpoint failed")))
        create.return_value.close.assert_called_once()


def test_exception_is_safe_and_failure_remains_null(capsys):
    source, trace = row(), []
    detail._backfill_casas_listing_prices([source], fetcher=Mock(side_effect=RuntimeError("private-marker")), trace_rows=trace)
    assert source["final_sku_price"] == "" and mode3_prices.pending(source)
    assert "private-marker" not in str(trace) + str(source) + capsys.readouterr().out


def test_failed_price_request_does_not_skip_next_row_or_final_checkpoint():
    sources, snapshots = [row(), row("10037", "bsr")], []
    fetch = Mock(side_effect=[RuntimeError("private-marker"), reply(offer("10037", 3779.11))])
    result = detail._backfill_casas_listing_prices(sources, fetcher=fetch, checkpoint_every=25,
        checkpoint_writer=lambda values: snapshots.append(deepcopy(values)))
    assert result is sources and fetch.call_count == 2
    assert mode3_prices.pending(sources[0]) and sources[0]["final_sku_price"] == ""
    assert sources[1]["final_sku_price"] == "R$3.779,11" and not mode3_prices.pending(sources[1])
    assert len(snapshots) == 1 and snapshots[0] == sources


def test_row_update_exception_is_atomic_and_next_row_still_recovers():
    sources, trace = [row(), row("10037", "bsr")], []
    original_append = detail._append_token
    calls = 0

    def append(value, token):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("private-marker")
        return original_append(value, token)

    with patch.object(detail, "_append_token", side_effect=append):
        detail._backfill_casas_listing_prices(sources,
            fetcher=Mock(return_value=reply(offer(), offer("10037", 3779.11))), trace_rows=trace)
    assert sources[0]["final_sku_price"] == "" and mode3_prices.pending(sources[0])
    assert "casas_mode3_price_recovered" not in sources[0]["parse_status"]
    assert trace[0]["error"] == "price_recovery_error"
    assert sources[1]["final_sku_price"] == "R$3.779,11" and trace[1]["success"] == 1


def test_log_and_trace_failures_do_not_interrupt_rows_or_checkpoint():
    sources, checkpoint = [row(), row("10037", "bsr")], Mock()
    with patch("builtins.print", side_effect=OSError("private-marker")), \
            patch.object(detail, "_record_subcall", side_effect=OSError("private-marker")):
        result = detail._backfill_casas_listing_prices(sources,
            fetcher=Mock(return_value=reply(offer(), offer("10037", 3779.11))),
            checkpoint_writer=checkpoint, checkpoint_every=1)
    assert result is sources and checkpoint.call_count == 2
    assert [r["final_sku_price"] for r in sources] == ["R$3.558,90", "R$3.779,11"]


def test_owned_browser_close_failure_does_not_replace_successful_result():
    sources, checkpoint = [row()], Mock()
    with patch.object(recovery, "BrowserPriceFetcher") as create:
        create.return_value.return_value = reply(offer())
        create.return_value.close.side_effect = RuntimeError("private-marker")
        with patch("builtins.print", side_effect=OSError("private-marker")):
            result = detail._backfill_casas_listing_prices(sources, checkpoint_writer=checkpoint)
        create.return_value.close.assert_called_once()
    assert result is sources and not mode3_prices.pending(sources[0])
    checkpoint.assert_called_once_with(sources)


def test_browser_close_and_its_error_log_are_both_nonfatal():
    fetcher = recovery.BrowserPriceFetcher()
    session = fetcher.session = Mock()
    session.close.side_effect = RuntimeError("private-marker")
    with patch("builtins.print", side_effect=OSError("private-marker")):
        fetcher.close()
        fetcher.close()
    session.close.assert_called_once()
    assert fetcher.session is None


def test_missing_seller_discovers_then_verifies_original_sku_and_persists(tmp_path):
    source = row("", parse_status="casas_mode3_price_pending+casas_listing_seller_pending")
    fetch = Mock(side_effect=[reply(offer("24506", skuId="999", currentPrice=9999)),
                              reply(offer("24506", 2399))])
    trace = []
    detail._backfill_casas_listing_prices([source], fetcher=fetch, trace_rows=trace)
    assert fetch.call_args_list[0].args[0] == [{"id": "87459673"}]
    assert fetch.call_args_list[1].args[0] == [{"id": "87459673", "sku": "55071153", "lojista": "24506"}]
    assert source["final_sku_price"] == "R$2.399,00"
    assert source["seller_id"] == "24506" and not mode3_prices.pending(source)
    assert "casas_listing_seller_pending" not in source["parse_status"]
    assert "seller_source:product_offer_candidate" in trace[0]["detail"]
    path = tmp_path / "checkpoint.csv"
    write_csv(path, [source], columns=OUTPUT_COLUMNS)
    saved = read_csv(path)[0]
    assert saved["seller_id"] == "24506"
    output = _format_row(saved, datetime(2026, 10, 30))
    assert _db_value("final_sku_price", output["final_sku_price"]) is not None


@pytest.mark.parametrize("second", [reply(offer("24506", skuId="999")),
    reply(offer("24506", currentPrice=0)), reply(offer("777")),
    {"success": False, "status_code": 403, "offers": []}])
def test_candidate_price_never_used_without_exact_second_quote(second):
    source = row("")
    fetch = Mock(side_effect=[reply(offer("24506", skuId="999")), second])
    detail._backfill_casas_listing_prices([source], fetcher=fetch)
    assert source["seller_id"] == "" and source["final_sku_price"] == ""
    assert mode3_prices.pending(source)


def test_discovery_and_exact_quote_cached_across_duplicate_rows():
    sources = [row(""), row("")]
    fetch = Mock(side_effect=[reply(offer("24506", skuId="999")), reply(offer("24506"))])
    detail._backfill_casas_listing_prices(sources, fetcher=fetch)
    assert fetch.call_count == 2
    assert all(r["seller_id"] == "24506" for r in sources)


def test_discovery_failure_does_not_stop_next_row():
    sources = [row(""), row()]
    fetch = Mock(side_effect=[RuntimeError("failure"), reply(offer())])
    detail._backfill_casas_listing_prices(sources, fetcher=fetch)
    assert sources[0]["seller_id"] == "" and mode3_prices.pending(sources[0])
    assert sources[1]["final_sku_price"] == "R$3.558,90"


def test_discovery_transport_and_exact_transport_request_bodies():
    with patch.object(browser_api, "_APISession"), patch.object(browser_api, "_browser_fetch",
            return_value=({"status_code": 200}, {"Ofertas": []})) as api:
        fetch = recovery.BrowserPriceFetcher()
        try:
            fetch([{"id": 123}])
            assert api.call_args.args[5] == {"produtos": [{"idProduto": 123}], "skus": []}
            fetch([{"id": 123, "sku": 456, "lojista": 789}])
            assert api.call_args.args[5] == {"produtos": [], "skus": [{"idSku": 456, "idLojista": 789}]}
        finally:
            fetch.close()


def test_candidate_product_mismatch_ignored_and_next_seller_verified():
    source = row("")
    fetch = Mock(side_effect=[reply(offer("999", productId="999"), offer("24506", skuId="999"),
        offer("10037", skuId="999")), reply(), reply(offer("10037"))])
    detail._backfill_casas_listing_prices([source], fetcher=fetch)
    assert source["seller_id"] == "10037"
    assert fetch.call_count == 3
    assert [c.args[0][0].get("lojista") for c in fetch.call_args_list] == [None, "24506", "10037"]


def raw_offer(**changes):
    price = {"IdProduto": 87459673, "IdSku": 55071153, "IdLojista": 22161, "Preco": 2399}
    price.update(changes)
    return {"PrecoVenda": price}


def test_normalization_logs_missing_invalid_and_conflicting_entries_without_changing_results():
    payload = {"Ofertas": [raw_offer(IdProduto=None), raw_offer(IdSku="bad"),
        raw_offer(IdLojista=None), raw_offer(), raw_offer(Preco=2499), raw_offer(),
        raw_offer(IdLojista=10037)]}
    diagnostics = []
    expected = quotes._normalize_offers([payload], allow_partial=True)
    actual = quotes._normalize_offers([payload], allow_partial=True, diagnostics=diagnostics)
    assert actual == expected and len(actual) == 1
    assert [d["fields"] for d in diagnostics[:3]] == [
        {"IdProduto": "missing"}, {"IdSku": "invalid"}, {"IdLojista": "missing"}]
    conflict = diagnostics[3]
    assert conflict["reason"] == "conflicting_price_offers"
    assert conflict["previous_location"] == {"payload_index": 1, "offer_index": 4}
    assert conflict["offer_index"] == 5 and conflict["payload_index"] == 1
    assert {"currentPrice", "standardPrice"} <= set(conflict["changed_fields"])
    assert diagnostics[4]["reason"] == "previously_conflicted_identity"
    assert diagnostics[-1] == {"reason": "normalization_summary", "raw_offer_count": 7,
                              "normalized_offer_count": 1, "conflicting_identity_count": 1}


def test_same_prices_with_other_conflicting_fields_are_identified():
    diagnostics = []
    assert not quotes._normalize_offers([{"Ofertas": [raw_offer(Parcelamento="A"),
        raw_offer(Parcelamento="B")]}], allow_partial=True, diagnostics=diagnostics)
    assert diagnostics[0]["changed_fields"] == ["installment"]
    for sink in (None, []):
        with pytest.raises(quotes.EvidenceError, match="conflicting_price_offers"):
            quotes._normalize_offers([{"Ofertas": [raw_offer(), raw_offer(Preco=2499)]}], diagnostics=sink)


def test_diagnostic_sink_failure_does_not_change_normalization():
    payload = [{"Ofertas": [raw_offer(IdProduto=None), raw_offer()]}]
    sink = Mock()
    sink.append.side_effect = OSError("private-marker")
    assert quotes._normalize_offers(payload, allow_partial=True, diagnostics=sink) == \
        quotes._normalize_offers(payload, allow_partial=True)


@pytest.mark.parametrize("raw,raw_count,reason", [
    ({"Ofertas": []}, 0, "normalization_summary"),
    ({"Ofertas": [raw_offer(IdSku=None)]}, 1, "invalid_identity"),
    ({"Ofertas": [raw_offer(), raw_offer(Preco=2499)]}, 2, "conflicting_price_offers"),
])
def test_empty_quote_reason_survives_trace_csv_without_releasing_price(tmp_path, raw, raw_count, reason):
    source, trace = row(), []
    with patch.object(browser_api, "_APISession"), patch.object(browser_api, "_browser_fetch",
            return_value=({"status_code": 200}, raw)):
        fetch = recovery.BrowserPriceFetcher()
        detail._backfill_casas_listing_prices([source], fetcher=fetch, trace_rows=trace)
        fetch.close()
    assert mode3_prices.pending(source) and source["final_sku_price"] == ""
    assert trace[0]["error"] == "missing_price_offer"
    path = tmp_path / "subcall_trace.csv"
    write_csv(path, trace, columns=list(trace[0]))
    saved = read_csv(path)[0]
    import json
    diagnostic = json.loads(saved["detail"].split(";price_diagnostics_json:", 1)[1])[0]
    assert diagnostic["request_kind"] == "exact_sku"
    assert diagnostic["normalization"][0]["reason"] == reason
    assert diagnostic["normalization"][-1]["raw_offer_count"] == raw_count
    assert diagnostic["normalization"][-1]["normalized_offer_count"] == 0


def test_transport_errors_log_safe_stage_and_reused_failure(capsys):
    with patch.object(browser_api, "_APISession") as session:
        session.return_value._bootstrap.side_effect = TimeoutError("private-marker")
        fetch = recovery.BrowserPriceFetcher()
        for _ in range(2):
            assert fetch([{"id": 1}]) == {"success": False, "status_code": 0, "offers": []}
        fetch.close()
    assert fetch.request_diagnostics[0]["stage"] == "bootstrap"
    assert fetch.request_diagnostics[0]["exception_type"] == "TimeoutError"
    assert fetch.request_diagnostics[1]["reason"] == "bootstrap_failure_reused"
    assert "private-marker" not in capsys.readouterr().out + str(fetch.request_diagnostics)


def test_diagnostics_stay_with_the_requesting_row_and_keep_normal_prices(capsys):
    sources, trace = [row(), row("10037", "bsr")], []
    raw = {"Ofertas": [raw_offer()]}
    with patch.object(browser_api, "_APISession"), patch.object(browser_api, "_browser_fetch",
            side_effect=[({"status_code": 200}, raw), ({"status_code": 200}, {"Ofertas": []})]):
        fetch = recovery.BrowserPriceFetcher()
        detail._backfill_casas_listing_prices(sources, fetcher=fetch, trace_rows=trace)
        fetch.close()
    import json
    first, second = [json.loads(t["detail"].split(";price_diagnostics_json:", 1)[1]) for t in trace]
    assert [d["request_index"] for d in first] == [1]
    assert [d["request_index"] for d in second] == [2]
    assert sources[0]["final_sku_price"] == "R$2.399,00" and not mode3_prices.pending(sources[0])
    assert sources[1]["final_sku_price"] == "" and mode3_prices.pending(sources[1])


def test_other_trace_details_keep_existing_length_limit():
    trace = []
    detail._record_subcall(trace, row(), 1, "", "other_stage", detail="x" * 1000)
    assert len(trace[0]["detail"]) == 500 and trace[0]["detail"].endswith("...")


def test_review_log_links_missing_target_price_to_other_sku_without_claiming_page_absent(capsys):
    source = row("", product_line="REF", retailer_sku_name="LG refrigerator",
                 retailer_product_id="74187836",
                 product_url="https://www.casasbahia.com.br/refrigerator/p/55065274?tracking=private-marker")
    fetch = Mock(side_effect=[reply(offer("10037", productId="74187836", skuId="55065275")), reply()])
    detail._backfill_casas_listing_prices([source], fetcher=fetch)
    import json
    lines = capsys.readouterr().out.splitlines()
    review = json.loads(next(line.split("price_recovery_review ", 1)[1]
                             for line in lines if "price_recovery_review " in line))
    assert review["target_sku"] == "55065274" and review["candidate_skus"] == ["55065275"]
    assert review["seller_id"] == "10037" and review["product_line"] == "REF"
    assert review["url"] == "https://www.casasbahia.com.br/refrigerator/p/55065274"
    assert "가격 항목 없음" in review["reason"] and review["page_status"].startswith("미확인")
    assert review["action"] == "NULL 유지" and review["price_api_status"] == 200
    assert "private-marker" not in str(review)
    assert source["final_sku_price"] == "" and mode3_prices.pending(source)


@pytest.mark.parametrize("status", [0, 403, 404])
def test_price_api_error_is_not_reported_as_missing_product_page(status, capsys):
    source = row()
    detail._backfill_casas_listing_prices([source], fetcher=Mock(return_value={
        "success": False, "status_code": status, "offers": []}))
    import json
    review = json.loads(next(line.split("price_recovery_review ", 1)[1]
        for line in capsys.readouterr().out.splitlines() if "price_recovery_review " in line))
    assert review["page_status"].startswith("미확인") and review["reason"] != "페이지 없음"
    assert review["price_api_status"] == status
