import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from seda.common.translations import translate_row
from seda.magalu.detail_api import _detail_from_item
from seda.parsers import (
    magalu_coupon_text,
    magalu_offer_coupon_result,
    parse_detail,
    parse_listing,
)
from seda.step00_config import read_csv, write_csv
from seda.step08_detail_enrichment import (
    _merge_authoritative_detail,
    _merge_magalu_pdp_html,
)
from seda.step14_db_load import _db_value, _validate_db_csv_schema
from seda.step15_final_output import _format_row, final_output_columns


PRODUCT_URL = (
    "https://www.magazineluiza.com.br/smart-tv/p/240147300/et/tvcr/"
    "?seller_id=magazineluiza"
)


def _offer(seller_id, discount_value=None, *, tag_type="coupon"):
    tags = []
    if discount_value is not None:
        tags.append(
            {
                "type": tag_type,
                "discountValue": discount_value,
                "message": f"R$ {discount_value} OFF com cupom",
            }
        )
    return {
        "variationId": "240147300",
        "price": 2399,
        "listPrice": 2499,
        "bestPrice": {"totalAmount": 2279},
        "seller": {
            "id": seller_id,
            "sku": "UN43U8600FGXZD",
            "description": seller_id,
            "tags": tags,
        },
    }


def _item(offers):
    return {
        "id": "240147300",
        "title": 'Smart TV 43" Samsung 4K UHD',
        "description": "",
        "path": "/smart-tv/p/240147300/et/tvcr/",
        "attributes": [],
        "dimensions": {},
        "bundles": [],
        "factsheet": [],
        "offers": offers,
        "rating": {},
        "category": {},
        "subcategory": {},
    }


def _pdp_html(item, body=""):
    payload = {"props": {"pageProps": {"data": {"item": item}}}}
    return (
        "<html><body>"
        + body
        + '<script id="__NEXT_DATA__" type="application/json">'
        + json.dumps(payload, ensure_ascii=False)
        + "</script></body></html>"
    )


class MagaluDiscountTypeDetailTest(unittest.TestCase):
    def test_coupon_unit_from_tag_or_graphql_message(self):
        cases = (
            ({"discountType": "percentage", "discountValue": 1}, "Cupom 1% OFF"),
            ({"discountType": "absolute", "discountValue": 1}, "Cupom R$ 1 OFF"),
            ({"discountValue": 10, "message": "10.00% OFF com cupom"}, "Cupom 10% OFF"),
            ({"discountValue": 10, "message": "10% OFF até R$ 100"}, "Cupom 10% OFF"),
            ({"discountValue": 1, "message": "1% de desconto com cupom"}, "Cupom 1% OFF"),
            ({"message": "1,50% OFF com cupom"}, "Cupom 1,5% OFF"),
            ({"discountValue": 150, "message": "R$ 150 OFF com cupom"}, "Cupom R$ 150 OFF"),
        )
        for fields, expected in cases:
            with self.subTest(fields=fields):
                offer = _offer("magazineluiza")
                offer["seller"]["tags"] = [
                    {"type": "base_price", "discountType": "percentage", "discountValue": 15},
                    {"type": "coupon", **fields},
                ]
                detail = _detail_from_item(_item([offer]), seller_id="magazineluiza")
                self.assertEqual(detail["discount_type"], expected)
                self.assertTrue(detail["_discount_type_checked"])

    def test_magalu_card_only_collects_the_coupon(self):
        for label, expected in (("Cupom 1% OFF", "Cupom 1% OFF"), ("", "")):
            with self.subTest(label=label):
                card = (f'<a data-testid="product-card-link" href="{PRODUCT_URL}">'
                        f'Smart TV Samsung 43 R$ 1.500,00 15% OFF <span>{label}</span></a>')
                rows = parse_listing(card, "Magalu", "https://www.magazineluiza.com.br", "search")
                self.assertEqual(rows[0]["discount_type"], expected)

    def test_pdp_coupon_area_excludes_unrelated_discounts_and_sellers(self):
        body = ('<span>17% OFF</span><section data-testid="coupon-code-container">'
                '<span>10% OFF</span><button>Copiar</button></section>')
        for seller, expected in (("magazineluiza", "Cupom 10% OFF"), ("other", "")):
            with self.subTest(seller=seller):
                detail = parse_detail(
                    _pdp_html(_item([_offer(seller)]), body),
                    "Magalu", "https://www.magazineluiza.com.br", PRODUCT_URL,
                )
                self.assertEqual(detail.get("discount_type", ""), expected)

    def test_pdp_uses_only_requested_seller_percent_tag(self):
        seller = _offer("magazineluiza")
        seller["seller"]["tags"] = [
            {"type": "coupon", "discountType": "percentage", "discountValue": 10},
        ]
        body = '<section data-testid="coupon-code-container">5% OFF</section>'
        detail = parse_detail(
            _pdp_html(_item([_offer("other", 150), seller]), body),
            "Magalu", "https://www.magazineluiza.com.br", PRODUCT_URL,
        )
        self.assertEqual(detail["discount_type"], "Cupom 10% OFF")

    def test_existing_pdp_fetch_can_resolve_an_untyped_graphql_coupon(self):
        for unit, label, expected in (
            (None, "1% OFF", "Cupom 1% OFF"),
            (None, "10% OFF", "Cupom R$ 1 OFF"),
            ("absolute", "1% OFF", "Cupom R$ 1 OFF"),
        ):
            with self.subTest(unit=unit, label=label), patch.dict(
                os.environ, {"SEDA_PRODUCT_LINE": "TV", "SEDA_MAGALU_SHIPPING_FROM_SSR_ITEM": "0"}
            ):
                offer = _offer("magazineluiza", 1)
                tag = offer["seller"]["tags"][0]
                tag["message"] = None
                tag["discountType"] = unit
                item = _item([offer])
                row = self._complete_detail_row()
                detail = _detail_from_item(item, seller_id="magazineluiza")
                for key in ("screen_size", "estimated_annual_electricity_use"):
                    detail[key] = row[key]
                _merge_authoritative_detail(row, detail)
                self.assertEqual(row["discount_type"], "Cupom R$ 1 OFF")
                body = f'<section data-testid="coupon-code-container">{label}</section>'
                result = {"status_code": 200, "text": _pdp_html(item, body), "method": "test"}
                with patch("seda.step08_detail_enrichment._fetch_magalu_next_html", return_value=result) as fetch:
                    _merge_magalu_pdp_html(row, PRODUCT_URL)
                    fetch.assert_not_called()
                    row["retailer_sku_name_similar"] = ""
                    _merge_magalu_pdp_html(row, PRODUCT_URL)
                    fetch.assert_called_once_with(PRODUCT_URL, label="pdp")
                self.assertEqual(row["discount_type"], expected)

    def test_magalu_coupon_survives_csv_translation_final_output_and_db_conversion(self):
        for line in ("TV", "REF", "LDY"):
            with self.subTest(line=line), tempfile.TemporaryDirectory() as tmp, patch.dict(
                os.environ, {"SEDA_PRODUCT_LINE": line, "SEDA_ACTIVE_RETAILER": "magalu",
                             "SEDA_TRANSLATE_OUTPUT": "1"},
            ):
                row = {"retailer": "Magalu", "product_url": PRODUCT_URL,
                       "discount_type": "Cupom 1,5% OFF; Cupom R$ 150 OFF"}
                path = Path(tmp) / "rows.csv"
                write_csv(path, [row], columns=list(row))
                formatted = _format_row(read_csv(path)[0], datetime(2026, 12, 24))
                write_csv(path, [formatted], columns=final_output_columns())
                rows = read_csv(path)
                _validate_db_csv_schema(rows, path)
                self.assertEqual(_db_value("discount_type", rows[0]["discount_type"]),
                                 "Coupon 1.5% off; Coupon R$ 150 off")
        self.assertIsNone(_db_value("discount_type", ""))
        casas = {"retailer": "Casas Bahia", "discount_type": "Cupom 1% OFF"}
        self.assertEqual(translate_row(casas)["discount_type"], "1% discount off")

    def test_coupon_amount_is_not_hardcoded(self):
        cases = (
            (1, "Cupom R$ 1 OFF"),
            (100, "Cupom R$ 100 OFF"),
            (200, "Cupom R$ 200 OFF"),
            (300, "Cupom R$ 300 OFF"),
            ("1,5", "Cupom R$ 1,5 OFF"),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(
                    magalu_coupon_text(
                        [{"type": "Coupon", "discountValue": value}]
                    ),
                    expected,
                )

    def test_item_graphql_uses_the_requested_seller_coupon(self):
        item = _item(
            [
                _offer("other-seller", 300),
                _offer("magazineluiza", 200),
            ]
        )
        with patch.dict(os.environ, {"SEDA_PRODUCT_LINE": "TV"}, clear=False):
            detail = _detail_from_item(item, seller_id="magazineluiza")
        self.assertEqual(detail["discount_type"], "Cupom R$ 200 OFF")
        self.assertTrue(detail["_discount_type_checked"])

    def test_item_graphql_rejects_a_different_seller_coupon(self):
        item = _item([_offer("other-seller", 300)])
        with patch.dict(os.environ, {"SEDA_PRODUCT_LINE": "TV"}, clear=False):
            detail = _detail_from_item(item, seller_id="magazineluiza")
        self.assertEqual(detail["discount_type"], "")
        self.assertFalse(detail["_discount_type_checked"])

    def test_empty_tags_confirms_that_the_seller_has_no_coupon(self):
        coupon_text, checked = magalu_offer_coupon_result(
            _offer("magazineluiza"),
            seller_id="magazineluiza",
        )
        self.assertEqual(coupon_text, "")
        self.assertTrue(checked)

    def test_missing_tags_means_coupon_check_failed(self):
        offer = _offer("magazineluiza")
        offer["seller"].pop("tags")
        coupon_text, checked = magalu_offer_coupon_result(
            offer,
            seller_id="magazineluiza",
        )
        self.assertEqual(coupon_text, "")
        self.assertFalse(checked)

    def test_pdp_next_data_uses_the_requested_seller_coupon(self):
        item = _item(
            [
                _offer("other-seller", 300),
                _offer("magazineluiza", 100),
            ]
        )
        with patch.dict(os.environ, {"SEDA_PRODUCT_LINE": "TV"}, clear=False):
            detail = parse_detail(
                _pdp_html(item),
                "Magalu",
                "https://www.magazineluiza.com.br",
                PRODUCT_URL,
            )
        self.assertEqual(detail["discount_type"], "Cupom R$ 100 OFF")

    def test_pdp_coupon_container_is_the_final_fallback(self):
        item = _item([_offer("magazineluiza")])
        body = (
            '<section data-testid="coupon-code-container">'
            "<span>R$ 1 OFF</span><button>Copiar</button>"
            "</section>"
        )
        with patch.dict(os.environ, {"SEDA_PRODUCT_LINE": "TV"}, clear=False):
            detail = parse_detail(
                _pdp_html(item, body=body),
                "Magalu",
                "https://www.magazineluiza.com.br",
                PRODUCT_URL,
            )
        self.assertEqual(detail["discount_type"], "Cupom R$ 1 OFF")

    def test_no_coupon_remains_blank(self):
        item = _item([_offer("magazineluiza")])
        with patch.dict(os.environ, {"SEDA_PRODUCT_LINE": "TV"}, clear=False):
            detail = parse_detail(
                _pdp_html(item),
                "Magalu",
                "https://www.magazineluiza.com.br",
                PRODUCT_URL,
            )
        self.assertEqual(detail.get("discount_type", ""), "")

    def test_detail_coupon_wins_but_blank_does_not_erase_listing_value(self):
        row = {
            "retailer": "Magalu",
            "product_line": "TV",
            "sku": "UN43U8600FGXZD",
            "discount_type": "Cupom R$ 100 OFF",
        }
        _merge_authoritative_detail(
            row,
            {"discount_type": "Cupom R$ 300 OFF"},
            identity_verified=True,
        )
        self.assertEqual(row["discount_type"], "Cupom R$ 300 OFF")

        _merge_authoritative_detail(
            row,
            {"discount_type": ""},
            identity_verified=True,
        )
        self.assertEqual(row["discount_type"], "Cupom R$ 300 OFF")

    def test_pdp_html_runs_when_coupon_check_failed(self):
        row = self._complete_detail_row()
        with patch(
            "seda.step08_detail_enrichment._fetch_magalu_next_html",
            return_value={
                "status_code": 0,
                "text": "",
                "method": "test",
                "label": "pdp",
                "error": "test_failure",
            },
        ) as fetch:
            _merge_magalu_pdp_html(row, PRODUCT_URL)
        fetch.assert_called_once_with(PRODUCT_URL, label="pdp")

    def test_pdp_html_skips_confirmed_no_coupon(self):
        row = self._complete_detail_row()
        row["_discount_type_checked"] = True
        with patch(
            "seda.step08_detail_enrichment._fetch_magalu_next_html"
        ) as fetch:
            _merge_magalu_pdp_html(row, PRODUCT_URL)
        fetch.assert_not_called()

    @staticmethod
    def _complete_detail_row():
        return {
            "retailer": "Magalu",
            "product_line": "TV",
            "product_url": PRODUCT_URL,
            "discount_type": "",
            "screen_size": '43"',
            "estimated_annual_electricity_use": "100 kWh/ano",
            "star_rating": "4.9",
            "count_of_star_ratings": "100",
            "count_of_reviews": "0",
            "summarized_review_content": "Resumo",
            "retailer_sku_name_similar": '["TV similar"]',
        }


if __name__ == "__main__":
    unittest.main()
