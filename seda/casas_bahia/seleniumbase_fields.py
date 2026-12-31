"""Read storefront state without issuing a second set of API calls."""
import os
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from seda.parsers import extract_next_data, sku_from_url, is_casas_bahia_product_title_for_line
from seda.step00_config import product_line
from . import browser_listing_url_first, detail_api, destaque_api, price_api, review_api
from .detail_price_recovery import _identity, _positive_id, is_blank
from .mode3_price_recovery import _apply_quote, _origin
from .mode3_prices import pending
from .rest_detail_price_recovery import _verify_quotes


def _same_sku(url, sku):
    parsed = urlsplit(url)
    return (parsed.scheme == "https" and parsed.hostname in {"casasbahia.com.br", "www.casasbahia.com.br"}
            and sku and _positive_id(sku_from_url(url)) == sku)


def decode(row, page):
    raw = page["raw"]
    sku = _positive_id(sku_from_url(row["product_url"]))
    canonical = BeautifulSoup(raw, "html.parser").select_one('link[rel="canonical"][href]')
    if not _same_sku(page["final"], sku) or (canonical and not _same_sku(canonical["href"], sku)):
        raise ValueError("seleniumbase_sku_mismatch")
    props = extract_next_data(raw)["props"]
    state = props.get("initialState") or props["pageProps"]["initialState"]
    responses = {}
    for key, data in page["responses"]:
        responses.setdefault(tuple(key), []).append(data)
    source = state.get("Product") or {}
    if source.get("sku") and _positive_id(source["sku"].get("id")) != sku:
        raise ValueError("seleniumbase_product_sku_mismatch")
    if not source.get("sku"):
        source = next((c for c in responses.get(("product", sku), [])
                       if not detail_api._product_source_payload_error(c, sku)), {})
    product = source.get("product") or {}
    pid = _positive_id(product.get("id"))
    if not pid or (row.get("retailer_product_id") and _positive_id(row["retailer_product_id"]) != pid):
        raise ValueError("seleniumbase_product_mismatch")
    line = product_line()
    if (str(row.get("product_line") or line).strip().upper() != line or not source.get("sku")
            or not is_casas_bahia_product_title_for_line(product.get("name") or product.get("rawName") or "", line)):
        raise ValueError(f"seleniumbase_unverified_{line.lower()}")
    detail = {}
    for candidate in [*responses.get(("product", sku), []), source]:
        if (not detail_api._product_source_payload_error(candidate, sku)
                and _positive_id(candidate["product"]["id"]) == pid):
            detail = detail_api._product_source_detail(candidate)
            if is_casas_bahia_product_title_for_line(detail.get("retailer_sku_name"), line):
                if line in {"REF", "LDY"}:
                    from .pdp_field_recovery import _validated_sku
                    detail["sku"] = _validated_sku(detail, line)
                break
            detail = {}
    return state, responses, detail, pid, sku


def _page_offers(state, responses, identity):
    pid, sku, seller = identity
    offers = browser_listing_url_first._normalize_offers(responses.get(("price",), []), allow_partial=True)
    matches = [v for k, v in offers.items() if k[:2] == (pid, sku) and (not seller or k[2] == seller)]
    if matches:
        return matches
    prices = state.get("ProductPrice") or {}
    sell = prices.get("sellPrice") or {}
    elected = _positive_id(sell.get("sellerId"))
    if (prices.get("fetchError") or not prices.get("fetched") or not elected
            or _positive_id(sell.get("productId")) != pid or _positive_id(sell.get("skuId")) != sku):
        return []
    if seller and seller != elected:
        # A sponsored card can be sold by a different shop than the elected PDP offer.
        return [dict(productId=pid, skuId=sku, sellerId=seller, currentPrice=item.get("sellPrice"),
                     standardPrice=item.get("sellPriceWithoutDiscount"), oldPrice=item.get("lastPrice"))
                for item in prices.get("sellers") or [] if isinstance(item, dict)
                and _positive_id(item.get("id")) == seller and item.get("buyButtonEnabled") is True]
    if prices.get("buyButtonEnabled") is not True:
        return []
    discount = prices.get("paymentMethodDiscount") or {}
    current = sell.get("priceValue")
    if discount.get("hasDiscount") and discount.get("discontIsValid"):
        current = discount.get("sellPriceWithDiscount")
    standard = sell.get("priceWithoutDiscount") or sell.get("priceValue")
    price = dict(PrecoDe=sell.get("priceBefore"), Preco=standard,
                 PercentualDesconto=sell.get("pricePercentageVariation"))
    return [dict(productId=pid, skuId=sku, sellerId=elected, currentPrice=current,
                 standardPrice=standard, oldPrice=sell.get("priceBefore"),
                 savings=price_api._savings_text(price), discountRate=price_api._discount_rate(price, {}))]


def merge_price(row, state, responses, append_token):
    identity, error = _identity(row)
    if error or _origin(row) == "unknown" or not (pending(row) or is_blank(row.get("final_sku_price"))):
        return
    offers = _page_offers(state, responses, identity)
    result = _verify_quotes(row, identity, offers)
    if result["verified"]:
        updated, success, *_ = _apply_quote(row, dict(row), result, append_token, "casas_seleniumbase_price")
        if success:
            row.update(updated)


def reviews(state, responses, pid):
    pages = {}
    for key, values in responses.items():
        if key[:2] == ("review", pid) and key[3] == "MOST_USEFUL" and key[2].isdigit():
            for data in values:
                if (not review_api._review_payload_error(data, int(key[2]))
                        and data["review"].get("orderBy", "MOST_USEFUL") == "MOST_USEFUL"):
                    pages[int(key[2])] = data["review"]
    embedded = state.get("Review") or {}
    if 1 not in pages:
        if (not embedded.get("fetched") or embedded.get("fetchError")
                or review_api._review_payload_error({"review": embedded}, 1)):
            return {}
        pages = {1: embedded}  # Never splice DATE and MOST_USEFUL pages.
    general = review_api._review_general(pages[1])
    if (embedded.get("fetched") and not embedded.get("fetchError")
            and not review_api._review_payload_error({"review": embedded}, 1)):
        for key, value in review_api._review_general(embedded).items():
            if general.get(key) in ("", None):
                general[key] = value
    limit = int(os.getenv("SEDA_CASAS_BAHIA_REVIEW_LIMIT", "20"))
    seen, texts = set(), []
    for number in range(1, 11):
        if number not in pages:
            break
        review = pages[number]
        for item in review.get("userReviews") or []:
            text = review_api._review_text(item)
            identity = review_api._review_identity(item, text)
            if identity not in seen and text:
                texts.append(text)
            seen.add(identity)
        if review.get("lastPage") or len(texts) >= limit:
            break
    return dict(success=True, reviews=texts[:limit], general=general,
                order=pages[1].get("orderBy"), partial=not review.get("lastPage") and len(texts) < limit)


def extra_fields(state, responses, pid, sku, seller, compact_json):
    fields = {}
    model = os.getenv("SEDA_CASAS_BAHIA_RECS_MODEL", "similar_itens")
    for key in (("similar", pid, sku, model), ("similar", pid, "", model)):
        for data in responses.get(key, []):
            products = (data.get("data") or {}).get("products")
            if isinstance(products, list):
                names = detail_api._similar_result(products, "casas_seleniumbase")["names"]
                if names:
                    fields.setdefault("retailer_sku_name_similar", compact_json(names))
    seller = _positive_id(seller)
    if not seller:
        return fields
    freight = state.get("Freight") or {}
    if (_positive_id(freight.get("skuId")) == sku and _positive_id(freight.get("sellerId")) == seller
            and freight.get("options")):
        fields.update(detail_api._freight_detail(freight))
    for data in responses.get(("freight", sku, seller), []):
        fields.update({k: v for k, v in detail_api._freight_detail(data).items() if v})
    for data in responses.get(("pickup", sku, seller), []):
        if text := detail_api._pickup_text(data):
            fields["pick_up_availability"] = text
    for data in responses.get(("discount", sku, seller), []):
        if destaque_api._valid_badges(data):
            fields["discount_type"] = "; ".join(destaque_api.discount_types_from_payload(data))
    return fields
