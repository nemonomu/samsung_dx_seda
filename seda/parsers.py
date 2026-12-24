import html
import json
import os
import re
import unicodedata
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlparse

from .step00_config import (
    DEFAULT_COUNTRY,
    MAGALU_SPONSORED_QUERY,
    normalized_product_url,
    product_line,
)
from .common.field_rules import (
    canonicalize_ref_refrigerator_type,
    is_screen_size_value,
    normalize_key as normalize_field_key,
)
from .magalu.field_extraction import (
    extract_fields as extract_magalu_semantic_fields,
    ref_refrigerator_type_from_title as magalu_ref_refrigerator_type_from_title,
    select_ref_refrigerator_type as select_magalu_ref_refrigerator_type,
)
from .casas_bahia.field_extraction import (
    ENERGY_ALIAS_LABELS as CASAS_ENERGY_ALIAS_LABELS,
    ENERGY_CANONICAL_LABELS as CASAS_ENERGY_CANONICAL_LABELS,
    LDY_ALIAS_LABELS as CASAS_LDY_ALIAS_LABELS,
    LDY_CANONICAL_LABELS as CASAS_LDY_CANONICAL_LABELS,
    LOADING_ALIAS_LABELS as CASAS_LOADING_ALIAS_LABELS,
    LOADING_CANONICAL_LABELS as CASAS_LOADING_CANONICAL_LABELS,
    REF_CANONICAL_TOTAL_LABELS as CASAS_REF_CANONICAL_TOTAL_LABELS,
    REF_FREEZER_LABELS as CASAS_REF_FREEZER_LABELS,
    REF_GENERIC_LABELS as CASAS_REF_GENERIC_LABELS,
    REF_LIQUID_TOTAL_LABELS as CASAS_REF_LIQUID_TOTAL_LABELS,
    REF_REFRIGERATOR_LABELS as CASAS_REF_REFRIGERATOR_LABELS,
    REF_TOTAL_ALIAS_LABELS as CASAS_REF_TOTAL_ALIAS_LABELS,
    extract_fields_by_sources as extract_casas_bahia_semantic_fields,
    is_product_title_for_line as is_casas_bahia_product_title_for_line,
    is_tv_product_title as is_casas_bahia_tv_product_title,
    select_tv_title_screen_size as select_casas_bahia_tv_title_screen_size,
)


try:
    from bs4 import BeautifulSoup
except Exception:
    BeautifulSoup = None


BRL_RE = re.compile(r"R\$\s*[\d\.]+,\d{2}")

CASAS_BAHIA_DOM_LABELS = {
    *CASAS_ENERGY_CANONICAL_LABELS,
    *CASAS_ENERGY_ALIAS_LABELS,
    *CASAS_REF_LIQUID_TOTAL_LABELS,
    *CASAS_REF_CANONICAL_TOTAL_LABELS,
    *CASAS_REF_TOTAL_ALIAS_LABELS,
    *CASAS_REF_GENERIC_LABELS,
    *CASAS_REF_REFRIGERATOR_LABELS,
    *CASAS_REF_FREEZER_LABELS,
    *CASAS_LDY_CANONICAL_LABELS,
    *CASAS_LDY_ALIAS_LABELS,
    *CASAS_LOADING_CANONICAL_LABELS,
    *CASAS_LOADING_ALIAS_LABELS,
    "polegada",
    "polegadas",
    "tamanho da tela",
    "modelo",
}

def clean_text(value):
    text = html.unescape(str(value or "")).replace("\xa0", " ")
    text = text.replace("Ąą", '"')
    text = text.replace("“", '"').replace("”", '"')
    return " ".join(text.split())

def compact_json(value):
    if value in ("", None, [], {}):
        return ""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

def remove_accents(value):
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    return normalized.encode("ascii", "ignore").decode("ascii")

def absolute_url(base_url, href):
    if not href:
        return ""
    return urljoin(base_url, href)

def sku_from_url(url):
    parsed = urlparse(url)
    match = re.search(r"/p/([^/]+)(?:/|$)", parsed.path)
    if match:
        return match.group(1)
    match = re.search(r"(?:skuId|produto|productId)=([^&]+)", parsed.query)
    return match.group(1) if match else ""

def _url_product_identity_matches(product_url, structured_id):
    """Require a structured ID whenever the product URL exposes an ID."""
    expected = clean_text(sku_from_url(product_url)).casefold()
    actual = clean_text(structured_id).casefold()
    if expected:
        return bool(actual) and expected == actual
    return True

def _normalized_identity_name(value):
    text = remove_accents(clean_text(value)).casefold()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()

def screen_size_from_text(text):
    text = clean_text(text)
    match = re.search(
        r"(\d{2,3})\s*(?:\"|''|\u2033|polegadas?|pol\.?|inch(?:es)?|in\b)",
        text,
        re.I,
    )
    if not match:
        match = re.search(
            r"\b(?:smart\s+)?tv\b[^\d]{0,50}(\d{2,3})\b\s*(?=(?:4k|8k|full\s*hd|hd|uhd|qled|oled|led|crystal|neo)\b)",
            text,
            re.I,
        )
    if not match:
        match = re.search(
            r"\b(?:qled|oled|crystal|uhd|led)\b[^\d]{0,25}(\d{2,3})\b\s*(?=(?:4k|8k|full\s*hd|hd)\b)",
            text,
            re.I,
        )
    return f'{match.group(1)}"' if match else ""

def model_number_from_text(text):
    text = clean_text(text).upper()
    excludes = {
        "4K",
        "8K",
        "HD",
        "FHD",
        "UHD",
        "QLED",
        "OLED",
        "LED",
        "DLED",
        "HDR",
        "HDR10",
        "HDR10+",
        "DOLBY",
        "ATMOS",
        "VISION",
        "GOOGLE",
        "ROKU",
        "TIZEN",
        "VIDAA",
        "WEBOS",
        "ALEXA",
        "WIFI",
        "WI",
        "FI",
        "USB",
        "HDMI",
        "60HZ",
        "120HZ",
        "144HZ",
        "2025",
        "2026",
    }
    hyphenated = re.findall(
        r"\b(?=[A-Z0-9-]*[A-Z])(?=[A-Z0-9-]*\d)[A-Z0-9]{2,}(?:-[A-Z0-9]{1,6})+\b",
        text,
    )
    plain = re.findall(r"\b(?=[A-Z0-9/]*[A-Z])(?=[A-Z0-9/]*\d)[A-Z0-9]+(?:/[A-Z0-9]+)?\b", text)
    candidates = hyphenated + plain
    for candidate in candidates:
        compact = candidate.replace("/", "").replace("-", "")
        if candidate in excludes or compact in excludes:
            continue
        if re.fullmatch(r"TV-?\d{2,3}", candidate):
            continue
        if len(compact) < 4 and not re.fullmatch(r"[A-Z]{1,3}\d[A-Z0-9]?", compact):
            continue
        if re.fullmatch(r"\d+(?:K|HZ|HDMI|USB)", compact):
            continue
        if re.fullmatch(r"20[1-3]\d", compact):
            continue
        return candidate
    return ""


def high_confidence_tv_model_number_from_text(text, screen_size_hint=""):
    """Return a title model only when it has strong mixed alpha/numeric shape.

    This is intentionally stricter than ``model_number_from_text`` because it can
    override generic/internal references and recover failed itemQuery rows. Picking
    a technical or bundled-accessory token would be worse than falling back to the
    factsheet or leaving SKU blank.
    """
    text = remove_accents(clean_text(text)).upper()
    if re.search(
        r'^\s*(?:CAPA|PELICULA|PROTETOR(?:A)?|PROTECAO|ADESIVO|ESTANTE|'
        r'PAINEL|MOVEL|MESA|ARMARIO)\b',
        text,
    ):
        return ''
    if re.search(
        r"^\s*(?:CONTROLE|CONTROL|CR\b|SUPORTE|RACK|CABO|PLACA|RECEPTOR|MOLDURA|"
        r"FIXADOR|BASE|PEDESTAL|SOUNDBAR|HOME\s*THEATER|C[ÂA]MERA|CONSOLE|"
        r"VIDEOGAME)\b",
        text,
    ):
        return ""
    screen_digits = re.sub(r"\D", "", screen_size_from_text(text))
    if not screen_digits:
        hint_text = remove_accents(clean_text(screen_size_hint))
        hint_match = re.fullmatch(
            r'\s*(\d{2,3})(?:[.,]0+)?\s*'
            r'(?:(?:["\u2033])|pol(?:\.|egadas?)?|in(?:ch(?:es)?)?)?\s*',
            hint_text,
            re.I,
        )
        if hint_match and is_screen_size_value(hint_text):
            screen_digits = hint_match.group(1)
    if not screen_digits:
        return ""
    candidates = list(re.finditer(
        r"\b(?=[A-Z0-9/-]*[A-Z])(?=[A-Z0-9/-]*\d)[A-Z0-9]+(?:[-/][A-Z0-9]+)*\b",
        text,
    ))
    valid = []
    seen = set()
    for position, match in enumerate(candidates):
        candidate = match.group(0)
        compact = re.sub(r"[-/]", "", candidate)
        if compact in seen:
            continue
        seen.add(compact)
        if len(compact) < 5:
            continue
        if candidate[0].isdigit() and not compact.startswith(screen_digits):
            continue
        if screen_digits not in compact:
            continue
        if re.fullmatch(
            r"\d{2,3}(?:APOS|POLEGADAS?|POL|INCH(?:ES)?)",
            compact,
        ):
            continue
        letter_count = len(re.findall(r"[A-Z]", compact))
        has_extra_digit = bool(re.search(r"\d", compact.replace(screen_digits, "", 1)))
        if letter_count < 2 and not (letter_count == 1 and has_extra_digit):
            continue
        prefix = text[max(0, match.start() - 60) : match.start()]
        if re.search(
            r'(?:CAPA|PELICULA|PROTETOR(?:A)?|PROTECAO|ADESIVO|ESTANTE|'
            r'PAINEL|MOVEL|MESA|ARMARIO)\b[^,;|]{0,50}$',
            prefix,
        ):
            continue
        if re.search(
            r"(?:CONTROLE|CONTROL|SUPORTE|RACK|CABO|PLACA|RECEPTOR|MOLDURA|FIXADOR|"
            r"BASE|PAINEL|PEDESTAL|SOUNDBAR|HOME\s*THEATER|C[ÂA]MERA|CONSOLE|"
            r"VIDEOGAME)\b[^,;|]{0,50}$",
            prefix,
        ):
            continue
        if re.fullmatch(
            r"(?:4K|8K|HD\d*|FHD\d*|UHD\d*|QLED\d*|OLED\d*|LED\d*|DLED\d*|"
            r"HDR\d*|HDMI\d*|USB\d*|SMART\d*|ANDROID\d*|FREESYNC\d*|"
            r"VISION\d*|ATMOS\d*|MINILED\d*|NANOCELL\d*|"
            r"WIFI\d*|WI-FI\d*|RJ\d+|WEBOS\d*|TIZEN\d*|ROKU\d*|DOLBY\d*|"
            r"BLUETOOTH\d*|GOOGLE\d*|ALEXA\d*|TV\d+SMART\d*|"
            r"\d+(?:K|HZ|GHZ|MHZ|FPS|BITS?|V|VOLTS?|P|HDMI\d*|USB\d*))",
            candidate,
        ):
            continue
        if re.fullmatch(r"20[1-3]\d", compact):
            continue
        valid.append((len(compact), position, candidate))
    if len(valid) != 1:
        return ""
    return valid[0][2]


def high_confidence_tv_model_number_from_url(product_url, screen_size_hint=""):
    """Return one safe model token from the product slug before ``/p/<item>``.

    The item id, category and query string are deliberately excluded. Hyphens in
    the human-readable slug are treated as word separators, so the URL cannot be
    returned as one synthetic SKU. Title extraction remains authoritative; this
    helper is only for titles that omit a model still present in their own URL.
    """
    path_parts = [part for part in urlparse(clean_text(product_url)).path.split("/") if part]
    try:
        product_marker = next(
            index for index, part in enumerate(path_parts) if part.casefold() == "p"
        )
    except StopIteration:
        return ""
    if product_marker < 1:
        return ""
    slug_text = path_parts[product_marker - 1].replace("-", " ")
    return high_confidence_tv_model_number_from_text(
        slug_text,
        screen_size_hint=screen_size_hint,
    )


def preferred_magalu_sku(line, reference, model, title):
    """Apply the retailer/product-line SKU priority in one shared place."""
    normalized_line = str(line or "").upper()
    if normalized_line == "TV":
        # Preserve the complete Referencia in the normal producer path. The
        # title-first policy is applied only at the verified recovery boundary,
        # where a blank/item/synthetic SKU must be repaired.
        return str(reference or "").strip()
    if normalized_line in {"REF", "LDY"}:
        for value in (reference, model):
            candidate = _safe_magalu_appliance_sku_candidate(value)
            if candidate:
                return candidate
        return appliance_model_number_from_text(title)
    return reference or model or appliance_model_number_from_text(title)


def _safe_magalu_appliance_sku_candidate(value):
    """Preserve a valid candidate or salvage one safe model token from prose."""
    text = clean_text(value)
    if not text:
        return ""
    if is_appliance_spec_token(text):
        return ""
    if not is_synthetic_magalu_sku_value(text):
        return text
    token = appliance_model_number_from_text(text)
    if token and not is_synthetic_magalu_sku_value(token):
        return token
    return ""


_APPLIANCE_SPEC_NUMBER = r"\d+(?:[.,]\d+)?"
_APPLIANCE_SPEC_UNIT = (
    r"(?:VOLTS?|VAC|VDC|V|WATTS?|KWH|KW|WH|W|"
    r"GHZ|MHZ|KHZ|HZ|RPM|KGS|KG|LITROS?|LTS|LT|ML|CM|MM|M|L|"
    r"AMPS|AMP|A|HDMI|USB|PH|K)"
)


def is_appliance_spec_token(value):
    """Return whether a candidate is only a measurement/electrical spec."""
    text = clean_text(value).upper()
    compact = re.sub(r"\s+", "", text)
    if not compact:
        return False
    if re.fullmatch(r"(?:MONO|BI|TRI|QUADRI|MULTI|AUTO)?VOLT", compact):
        return True

    measurement = rf"{_APPLIANCE_SPEC_NUMBER}{_APPLIANCE_SPEC_UNIT}"
    if re.fullmatch(measurement, compact):
        return True
    if re.fullmatch(rf"{measurement}(?:[-/+]{measurement})+", compact):
        return True
    if re.fullmatch(
        rf"{_APPLIANCE_SPEC_NUMBER}(?:[-/+]{_APPLIANCE_SPEC_NUMBER})+"
        rf"(?:V(?:OLTS?)?|HZ|KHZ|MHZ|GHZ|KG|KGS|L|LTS|LITROS?)",
        compact,
    ):
        return True
    if re.fullmatch(
        rf"{_APPLIANCE_SPEC_NUMBER}(?:X{_APPLIANCE_SPEC_NUMBER})+"
        rf"(?:CM|MM|M)",
        compact,
    ):
        return True
    voltage_unit = r"(?:VOLTS?|VAC|VDC|V)"
    frequency_unit = r"(?:GHZ|MHZ|KHZ|HZ)"
    voltage = rf"{_APPLIANCE_SPEC_NUMBER}{voltage_unit}"
    voltage_sequence = rf"{voltage}(?:[/+]{voltage})*"
    voltage_range = (
        rf"{_APPLIANCE_SPEC_NUMBER}(?:[/+]{_APPLIANCE_SPEC_NUMBER})+"
        rf"{voltage_unit}"
    )
    frequency = rf"{_APPLIANCE_SPEC_NUMBER}{frequency_unit}"
    frequency_range = (
        rf"{_APPLIANCE_SPEC_NUMBER}(?:[/+]{_APPLIANCE_SPEC_NUMBER})+"
        rf"{frequency_unit}"
    )
    if re.fullmatch(
        rf"(?:{voltage_sequence}|{voltage_range})(?:[-+]?{frequency_range})",
        compact,
    ):
        return True
    if re.fullmatch(
        rf"(?:{voltage_sequence}|{voltage_range}){frequency}",
        compact,
    ):
        return True
    return False


def is_obviously_non_sku_magalu_value(value):
    """Return whether a value is descriptive text or an electrical option."""
    text = str(value or "").strip()
    if not text:
        return False
    if re.fullmatch(r"(?:110|127|220|240)\s*v(?:olts?)?|bivolt", text, re.I):
        return True
    normalized = remove_accents(text)
    return bool(
        re.search(
            r"\b(?:smart\s*tv|televisor|geladeira|refrigerador|"
            r"maquina\s+de\s+lavar|lavadora)\b",
            normalized,
            re.I,
        )
    )


def is_synthetic_magalu_sku_value(value):
    """Return whether a Magalu SKU would be discarded at final output."""
    text = str(value or "").strip()
    if not text:
        return False
    return len(text) > 40 or is_obviously_non_sku_magalu_value(text)


def model_year_from_text(text):
    years = [int(item) for item in re.findall(r"\b(20[1-3]\d)\b", text)]
    return str(max(years)) if years else ""

def ref_sku_short_version_from_text(text):
    match = re.search(r"\b((?:RS|RF|RT|RB|RL|RR)\d{2}[A-Z]?)", str(text or "").upper())
    return match.group(1) if match else ""

def ldy_sku_short_version_from_text(text):
    match = re.search(r"\b((?:WW|WD|WF|WA)\d{2}[A-Z]{1,2})", str(text or "").upper())
    return match.group(1) if match else ""

def ldy_sku_from_text(text):
    match = re.search(r"\b((?:WW|WD|WF|WA)\d{2}[A-Z0-9]{4,12})\b", str(text or "").upper())
    return match.group(1) if match else ""

def appliance_model_number_from_text(text):
    text = clean_text(text).upper()
    candidates = re.findall(
        r"\b(?=[A-Z0-9/-]*[A-Z])(?=[A-Z0-9/-]*\d)[A-Z0-9]+(?:[-/][A-Z0-9]+)*\b",
        text,
    )
    for candidate in candidates:
        compact = re.sub(r"[\s._/-]+", "", candidate)
        if len(compact) < 4:
            continue
        if is_appliance_spec_token(candidate):
            continue
        if re.fullmatch(r"\d+(?:[,.]\d+)?(?:KG|KGS|L|LITROS?|V|VOLTS?)", compact):
            continue
        if re.fullmatch(r"(?:110|127|220|240)V", compact):
            continue
        if re.fullmatch(r"\d+(?:K|HZ|HDMI|USB)", compact):
            continue
        if compact in {"BIVOLT", "INVERTER", "FROSTFREE", "FROSTFREEINVERTER"}:
            continue
        return candidate
    return ""

def ldy_color_from_text(text):
    match = re.search(
        r"\b(Inox|Black|Branca|Branco|Preta|Preto|Prata|Cinza|Grafite|Titanium|Tit[aâ]nio)\b",
        str(text or ""),
        re.I,
    )
    return clean_text(match.group(1)) if match else ""

def extract_jsonld(html_text):
    blocks = []
    for match in re.finditer(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html_text,
        re.I | re.S,
    ):
        raw = html.unescape(match.group(1).strip())
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, list):
            blocks.extend(parsed)
        else:
            blocks.append(parsed)
    return blocks

def extract_next_data(html_text):
    match = re.search(r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>', html_text, re.S | re.I)
    if not match:
        return {}
    try:
        return json.loads(html.unescape(match.group(1)))
    except ValueError:
        return {}

def magalu_next_search_is_null(html_text):
    data = extract_next_data(html_text)
    props = data.get("props") if isinstance(data, dict) else {}
    page_props = props.get("pageProps") if isinstance(props, dict) else {}
    page_data = page_props.get("data") if isinstance(page_props, dict) else {}
    return isinstance(page_data, dict) and "search" in page_data and page_data.get("search") is None

def _price_fields(text):
    prices = BRL_RE.findall(text)
    original = prices[0] if prices else ""
    final = prices[-1] if prices else ""
    pix = re.search(r"(?:ou|preço)?\s*(R\$\s*[\d\.]+,\d{2})\s*no\s*pix", text, re.I)
    if pix:
        final = pix.group(1)
    return original, final

def _rating_fields(text):
    match = re.search(r"\b([1-5][,.]\d)\s*\(([\d\.]+)\)", text)
    if match:
        return match.group(1).replace(",", "."), match.group(2)
    return "", ""

def _discount_text(text):
    phrases = []
    for pattern in [
        r"Cupom\s+R\$\s*[\d\.]+(?:,\d{2})?\s*OFF",
        r"Use\s+o\s+cupom\s+[A-Za-z0-9_-]+",
        r"\d+(?:[.,]\d+)?%\s+de\s+desconto\s+no\s+pix",
        r"\d+(?:[.,]\d+)?%\s+(?:de\s+)?desconto",
    ]:
        phrases.extend(re.findall(pattern, text, re.I))
    return "; ".join(dict.fromkeys(clean_text(item) for item in phrases))

def parse_listing(html_text, retailer, base_url, source_url, run_id="main"):
    if retailer == "Magalu":
        next_rows = _parse_magalu_next_listing(html_text, base_url, source_url, run_id)
        if next_rows:
            return next_rows
    if retailer == "Casas Bahia":
        next_rows = _parse_casas_bahia_ssr_listing(html_text, base_url, source_url, run_id)
        if next_rows:
            return next_rows
        if _casas_bahia_allow_showcase_fallback():
            next_rows = _parse_casas_bahia_next_listing(html_text, base_url, source_url, run_id)
            if next_rows:
                return next_rows

    rows = []
    seen = {}
    if BeautifulSoup:
        soup = BeautifulSoup(html_text, "html.parser")
        anchors = soup.select("a[href]")
        for anchor in anchors:
            href = anchor.get("href") or ""
            url = absolute_url(base_url, href)
            if not _looks_like_product_url(url, retailer):
                continue
            text = clean_text(anchor.get("aria-label") or anchor.get_text(" "))
            magalu_card = retailer == "Magalu" and anchor.get("data-testid") == "product-card-link"
            if magalu_card:
                text = clean_text(anchor.get_text(" ")) or text
            if len(text) < 12:
                parent = anchor
                for _ in range(3):
                    parent = parent.parent if parent else None
                    if parent is None:
                        break
                    text = clean_text(parent.get_text(" "))
                    if BRL_RE.search(text):
                        break
            key = normalized_product_url(url) if retailer == "Magalu" else (sku_from_url(url) or url)
            if key in seen:
                if retailer == "Magalu" and _magalu_card_is_sponsored(text, url):
                    seen[key]["sku_status"] = "Sponsored"
                continue
            row = _listing_row(retailer, text, url, source_url, run_id, len(rows) + 1)
            if magalu_card:
                _apply_magalu_html_card_fields(anchor, row)
            seen[key] = row
            rows.append(row)

    if not rows:
        rows.extend(_parse_listing_from_jsonld(html_text, retailer, base_url, source_url, run_id))
    return rows

def _apply_magalu_html_card_fields(card, row):
    title = card.select_one('[data-testid="product-card-title"]')
    if title:
        row["retailer_sku_name"] = clean_text(title.get_text(" ")) or row["retailer_sku_name"]
    final = card.select_one('[data-testid="product-card-price-final"]')
    if final:
        # Installment and coupon amounts appear outside the selling price.
        price = BRL_RE.search(clean_text(final.get_text(" ")))
        original = card.select_one('[data-testid="price-original"]')
        was = BRL_RE.search(clean_text(original.get_text(" "))) if original else None
        row["final_sku_price"] = price.group() if price else ""
        row["original_sku_price"] = was.group() if was else ""


def _parse_magalu_next_listing(html_text, base_url, source_url, run_id):
    data = extract_next_data(html_text)
    props = data.get("props") if isinstance(data, dict) else {}
    page_props = props.get("pageProps") if isinstance(props, dict) else {}
    page_data = page_props.get("data") if isinstance(page_props, dict) else {}
    search = page_data.get("search") if isinstance(page_data, dict) else {}
    products = search.get("products", []) if isinstance(search, dict) else []
    if not isinstance(products, list):
        return []
    rows = []
    for product in products:
        if not isinstance(product, dict):
            continue
        if not _magalu_is_relevant_product(product):
            continue
        rows.append(_magalu_product_row(product, base_url, source_url, run_id, len(rows) + 1))
    return rows


MAGALU_TV_SUBCATEGORIES = {"TVES", "TV4K", "ELIT", "TLED", "TVIA"}
MAGALU_TV_PATH_RE = re.compile(r"/et/(?:tves|tv4k|elit|tled|tvia)(?:/|$)", re.I)
MAGALU_ACCESSORY_PATH_RE = re.compile(r"/et/(?:suar|sufx|cttv|easc|racm|rcpt|eace)(?:/|$)", re.I)
MAGALU_ACCESSORY_TITLE_RE = re.compile(
    r"^\s*(?:suporte|controle\s+remoto|rack|painel|receptor|moldura|fixador|tubo\s+fixo|base|cabo|pedestal)\b"
    r"|\b(?:suporte\s+(?:tv|para\s+tv|de\s+tv)|controle\s+remoto|rack\s+para\s+tv|painel\s+para\s+tv|"
    r"moldura\s+samsung|fixador\s+suporte|base\s+para\s+tv)\b",
    re.I,
)
MAGALU_STRONG_TV_TITLE_RE = re.compile(
    r"^\s*(?:smart\s+tv|tv|televisor)\b|\b(?:smart\s+tv|google\s+tv|roku\s+tv|qled|oled|nanocell|crystal\s+uhd)\b",
    re.I,
)
MAGALU_REF_EXCLUDE_RE = re.compile(
    r"\b(?:filtro|refil|prateleira|gaveta|puxador|borracha|termostato|organizador|adesivo|capa)\b",
    re.I,
)
MAGALU_REF_TITLE_RE = re.compile(
    r"\b(?:geladeira|refrigerador(?:a)?|freezer|frigobar|side\s+by\s+side|frost\s+free|duplex)\b",
    re.I,
)
MAGALU_LDY_EXCLUDE_RE = re.compile(
    r"\b(?:tanquinho|centrifuga|centr[ií]fuga|lava\s+jato|pe[çc]a|mangueira|filtro|suporte|capa|kit)\b",
    re.I,
)
MAGALU_LDY_TITLE_RE = re.compile(
    r"\b(?:lavadora|lava\s+e\s+seca|secadora|m[aá]quina\s+de\s+lavar|maquina\s+de\s+lavar|washer)\b",
    re.I,
)

def _magalu_is_relevant_product(product):
    line = product_line()
    if line == "REF":
        return _magalu_is_ref_product(product)
    if line == "LDY":
        return _magalu_is_ldy_product(product)
    return _magalu_is_tv_product(product)

def _magalu_is_tv_product(product):
    title = clean_text(product.get("title") or product.get("name"))
    path = product.get("path") or ""
    subcategory = product.get("subcategory") if isinstance(product.get("subcategory"), dict) else {}
    category_id = clean_text(subcategory.get("id")).upper()
    has_tv_category = category_id in MAGALU_TV_SUBCATEGORIES or bool(MAGALU_TV_PATH_RE.search(path))
    strong_tv_title = bool(MAGALU_STRONG_TV_TITLE_RE.search(title)) or bool(screen_size_from_text(title) and re.search(r"\b(?:tv|smart|led|qled|oled|uhd|4k|8k|full\s*hd|google\s+tv|roku)\b", title, re.I))
    accessory_title = bool(MAGALU_ACCESSORY_TITLE_RE.search(title))
    accessory_path = bool(MAGALU_ACCESSORY_PATH_RE.search(path))
    if accessory_title:
        return False
    if has_tv_category:
        return True
    if accessory_path and not strong_tv_title:
        return False
    return strong_tv_title

def _magalu_is_ref_product(product):
    title = clean_text(product.get("title") or product.get("name"))
    path = clean_text(product.get("path"))
    haystack = f"{title} {path}"
    if MAGALU_REF_EXCLUDE_RE.search(haystack):
        return False
    return bool(MAGALU_REF_TITLE_RE.search(haystack))

def _magalu_is_ldy_product(product):
    title = clean_text(product.get("title") or product.get("name"))
    path = clean_text(product.get("path"))
    haystack = f"{title} {path}"
    if MAGALU_LDY_EXCLUDE_RE.search(haystack):
        return False
    return bool(MAGALU_LDY_TITLE_RE.search(haystack))

def _magalu_product_row(product, base_url, source_url, run_id, rank):
    now = datetime.now().isoformat(timespec="seconds")
    seller = product.get("seller") if isinstance(product.get("seller"), dict) else {}
    price = product.get("price") if isinstance(product.get("price"), dict) else {}
    rating = product.get("rating") if isinstance(product.get("rating"), dict) else {}
    shipping = product.get("shippingTag") if isinstance(product.get("shippingTag"), dict) else {}
    tags = seller.get("tags") if isinstance(seller.get("tags"), list) else []
    path = product.get("path") or ""
    seller_id = seller.get("id") or _seller_id_from_url(path) or _seller_id_from_url(product.get("url") or "")
    product_url = absolute_url(base_url, path)
    if seller_id and "seller_id=" not in product_url:
        joiner = "&" if "?" in product_url else "?"
        product_url = f"{product_url}{joiner}seller_id={seller_id}"
    item_id = sku_from_url(product_url) or clean_text(product.get("id"))
    line = product_line()

    row = {
        "retailer": "Magalu",
        "country": DEFAULT_COUNTRY,
        "product_line": line,
        "category": "Retail.com",
        "main_rank": "" if run_id == "bsr" else rank,
        "bsr_rank": rank if run_id == "bsr" else "",
        "product_url": product_url,
        "item": item_id,
        "retailer_sku_name": clean_text(product.get("title")),
        "original_sku_price": format_brl(price.get("fullPrice")),
        "final_sku_price": format_brl(price.get("bestPrice") or price.get("price")),
        "savings": "",
        "sku_status": magalu_sku_status(product),
        "discount_type": magalu_coupon_text(tags),
        "delivery_availability": clean_text(shipping.get("time")),
        "pick_up_availability": clean_text(shipping.get("complement")),
        "sku": item_id or seller.get("sku") or "",
        "screen_size": screen_size_from_text(product.get("title") or ""),
        "model_year": model_year_from_text(product.get("title") or ""),
        "star_rating": "",
        "count_of_star_ratings": "",
        "count_of_reviews": "",
        "source_url": source_url,
        "crawl_datetime": now,
        "fetch_method": "next_data",
        "parse_status": "listing_next_data",
        "seller_id": clean_text(seller_id),
    }
    if line == "LDY":
        title_item = {
            "title": product.get("title") or "",
            "path": path,
            "factsheet": [],
            "attributes": [],
            "bundles": [],
        }
        row["ldy_capacity"] = extract_magalu_semantic_fields(
            title_item,
            "LDY",
        )["ldy_capacity"]
        row["ldy_color"] = _magalu_listing_ldy_color(product)
    return row


def _magalu_listing_ldy_color(product):
    if not isinstance(product, dict):
        return ""
    wanted = {"cor", "cor do produto", "color"}
    for attribute in product.get("attributes") or []:
        if not isinstance(attribute, dict):
            continue
        label = normalize_field_key(
            attribute.get("label") or attribute.get("type")
        )
        if label not in wanted:
            continue
        for key in ("current", "value"):
            color = ldy_color_from_text(attribute.get(key))
            if color:
                return color
    return ""


def _seller_id_from_url(url):
    if not url:
        return ""
    parsed = urlparse(str(url))
    values = parse_qs(parsed.query).get("seller_id") or []
    return clean_text(values[0]) if values else ""

def _parse_casas_bahia_next_listing(html_text, base_url, source_url, run_id):
    data = extract_next_data(html_text)
    products = (
        data.get("props", {})
        .get("pageProps", {})
        .get("data", {})
        .get("casasBahiaSearch", {})
        .get("products", [])
    )
    if not isinstance(products, list):
        return []
    rows = []
    for product in products:
        if not isinstance(product, dict):
            continue
        if not _casas_bahia_is_relevant_product(product):
            continue
        rows.append(_casas_bahia_product_row(product, base_url, source_url, run_id, len(rows) + 1))
    return rows

def _casas_bahia_allow_showcase_fallback():
    return os.getenv("SEDA_CASAS_BAHIA_SHOWCASE_FALLBACK", "0").lower() in {"1", "true", "yes", "y"}

def _parse_casas_bahia_ssr_listing(html_text, base_url, source_url, run_id):
    data = extract_next_data(html_text)
    search = data.get("props", {}).get("pageProps", {}).get("initialState", {}).get("search", {})
    products = search.get("results", {}).get("products", [])
    if not isinstance(products, list):
        return []
    snapshots = _casas_bahia_card_snapshots(html_text, base_url)
    tv_only = product_line() == "TV" and _casas_bahia_tv_listing(source_url, search)
    rows = []
    for product in products:
        if not isinstance(product, dict):
            continue
        if tv_only and not _casas_bahia_is_tv_product(product):
            continue
        if not tv_only and not _casas_bahia_is_relevant_product(product):
            continue
        row = _casas_bahia_ssr_product_row(product, base_url, source_url, run_id, len(rows) + 1)
        snapshot = snapshots.get(normalized_product_url(row.get("product_url", ""))) or {}
        for key, value in snapshot.items():
            if (product.get("_casas_listing_url_first") is True
                    and key == "seller_id" and product.get("_casas_listing_seller_pending") is True):
                continue
            if product.get("_casas_listing_url_first") is True and key in {"original_sku_price", "final_sku_price", "savings", "seller_id"} and (
                product.get("_casas_listing_price_pending") is True or not row.get("final_sku_price")
            ):
                # A card price without a verified source offer must not turn a
                # URL-first/pending product into an apparently priced listing.
                continue
            if value and not row.get(key):
                row[key] = value
        rows.append(row)
    return rows

def _casas_bahia_ssr_product_row(product, base_url, source_url, run_id, rank):
    product = _casas_bahia_guard_listing_quote(product, base_url)
    url_first = product.get("_casas_listing_url_first") is True
    now = datetime.now().isoformat(timespec="seconds")
    product_url = absolute_url(base_url, product.get("href") or product.get("url") or "")
    price = product.get("price") if isinstance(product.get("price"), dict) else {}
    rating = clean_text(product.get("rating") if product.get("rating") not in (None, "") else product.get("reviews"))
    rating_count = clean_text(
        product.get("ratingCount")
        if product.get("ratingCount") not in (None, "")
        else product.get("reviewsCount")
        if product.get("reviewsCount") not in (None, "")
        else product.get("ratingComments")
    )
    flags = product.get("flags") if isinstance(product.get("flags"), list) else []
    seals = product.get("seals") if isinstance(product.get("seals"), list) else []
    sku_status = _casas_bahia_sku_status(product)
    title = product.get("title") or product.get("name")
    price_pending = url_first and product.get("_casas_listing_price_pending") is True
    old_price = _first_value(price, ["oldPrice", "priceFrom"]) or product.get("oldPrice")
    current_price = _first_value(price, ["currentPrice", "price", "bestPrice"]) or product.get("price")
    if url_first:
        old_price = _casas_bahia_scalar_listing_price(old_price)
        current_price = _casas_bahia_scalar_listing_price(current_price)
    discount_rate = product.get("discountRate") or _first_value(price, ["discountRate", "discount"])
    discount_description = clean_text(price.get("discountDescription") or product.get("priceDescription"))

    return {
        "retailer": "Casas Bahia",
        "country": DEFAULT_COUNTRY,
        "product_line": product_line(),
        "category": "Retail.com",
        "main_rank": "" if run_id == "bsr" else rank,
        "bsr_rank": rank if run_id == "bsr" else "",
        "product_url": product_url,
        "retailer_sku_name": clean_text(title),
        "original_sku_price": "" if price_pending else format_brl(old_price),
        "final_sku_price": "" if price_pending else format_brl(current_price),
        "savings": "" if price_pending else _casas_bahia_savings_text(price, discount_rate),
        "sku_status": sku_status,
        **_casas_bahia_sponsorship_quote(product),
        "discount_type": _casas_bahia_ssr_discount_text({} if price_pending else price, flags, seals),
        "delivery_availability": "",
        "pick_up_availability": _casas_bahia_availability_pickup_text({} if price_pending else price) or _casas_bahia_pickup_text(flags),
        "sku": _casas_bahia_listing_sku(title or "")
        or ("" if product_line() in {"REF", "LDY"} else clean_text(product.get("idSku") or product.get("sku")) or sku_from_url(product_url)),
        "screen_size": screen_size_from_text(title or ""),
        "model_year": model_year_from_text(title or ""),
        "star_rating": _zero_preserving_metric(rating),
        "count_of_star_ratings": _zero_preserving_metric(rating_count),
        "count_of_reviews": _zero_preserving_metric(rating_count),
        "source_url": source_url,
        "crawl_datetime": now,
        "fetch_method": "casas_bahia_ssr_next_data",
        "parse_status": _casas_bahia_listing_parse_status(
            product, "listing_casas_bahia_partner_api" if product.get("name") else "listing_casas_bahia_ssr"),
        "retailer_product_id": clean_text(product.get("id")),
        "seller_id": "" if url_first and product.get("_casas_listing_seller_pending") is True else clean_text(product.get("lojista") or product.get("sellerId")),
    }


def _casas_bahia_scalar_listing_price(value):
    # Never stringify a missing quote's price object into a monetary CSV cell.
    return "" if isinstance(value, (dict, list, tuple, set, bool)) else value


def _casas_bahia_guard_listing_quote(product, base_url):
    """Quarantine explicit cached-offer contradictions without rejecting a URL.

    Older embedded quotes did not always carry identity fields. Missing quote
    fields remain optional; only supplied malformed/conflicting IDs invalidate
    those values. Work on a copy so raw source evidence stays unchanged.
    """
    if product.get("_casas_listing_url_first") is not True:
        return product
    guarded = dict(product)

    def positive_id(value):
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            return ""
        text = str(value).strip()
        return text.lstrip("0") if re.fullmatch(r"[0-9]+", text) else ""

    product_url = absolute_url(base_url, product.get("href") or product.get("url") or "")
    url_sku = positive_id(sku_from_url(product_url))
    price_pending = product.get("_casas_listing_price_pending") is True
    seller_pending = product.get("_casas_listing_seller_pending") is True
    source_id = positive_id(product.get("id"))
    if product.get("id") not in (None, "") and not source_id:
        guarded.pop("id", None)
        price_pending = True
    for key in ("idSku", "sku"):
        value = product.get(key)
        if value not in (None, "") and (not positive_id(value) or (url_sku and positive_id(value) != url_sku)):
            guarded.pop(key, None)
            guarded.pop("id", None)
            source_id = ""
            price_pending = True
    sellers = set()
    seller_invalid = False
    for key in ("lojista", "sellerId"):
        value = product.get(key)
        if value not in (None, ""):
            identity = positive_id(value)
            if identity:
                sellers.add(identity)
            else:
                seller_invalid = True
    if len(sellers) > 1:
        seller_invalid = True
    source_seller = next(iter(sellers)) if len(sellers) == 1 and not seller_invalid else ""
    quote = product.get("price") if isinstance(product.get("price"), dict) else {}
    for key, expected in (("productId", source_id), ("skuId", url_sku), ("sellerId", source_seller)):
        value = quote.get(key)
        if value in (None, ""):
            continue
        actual = positive_id(value)
        if not actual or (expected and actual != expected):
            price_pending = True
    if seller_invalid:
        seller_pending = True
        price_pending = True
    if seller_pending:
        guarded.pop("lojista", None)
        guarded.pop("sellerId", None)
        guarded["_casas_listing_seller_pending"] = True
    if price_pending:
        guarded["_casas_listing_price_pending"] = True
    return guarded


def _casas_bahia_listing_parse_status(product, base):
    if product.get("_casas_listing_url_first") is not True:
        return base
    tokens = [base]
    if product.get("_casas_mode3_price_pending") is True:
        tokens.append("casas_mode3_price_pending")
    if product.get("_casas_listing_price_pending") is True:
        tokens.append("casas_listing_price_pending")
    if product.get("_casas_listing_seller_pending") is True:
        tokens.append("casas_listing_seller_pending")
    return "+".join(tokens)


def _casas_bahia_availability_pickup_text(price):
    availability = price.get("availability") if isinstance(price.get("availability"), dict) else {}
    return "Retirada disponivel" if availability.get("Retira") else ""

def _casas_bahia_listing_sku(title):
    line = product_line()
    if line in {"REF", "LDY"}:
        return appliance_model_number_from_text(title or "")
    return model_number_from_text(title or "")

def _casas_bahia_sku_status(product):
    if product.get("isSponsored") or product.get("advertasingEvents") or product.get("advertisingEvents"):
        return "Sponsored"
    tag = clean_text(product.get("tagName"))
    return "Sponsored" if re.search(r"patrocinado|sponsored", tag, re.I) else ""

def _casas_bahia_sponsorship_quote(product):
    if not os.getenv("DX_COLUMN_EVIDENCE_DIR"):
        return {}
    if product.get("isSponsored") is True:
        return {"column_source_quote": '{"isSponsored":true}'}
    tag = clean_text(product.get("tagName"))
    if tag.lower() in {"patrocinado", "sponsored"}:
        return {"column_source_quote": tag}
    return {}

def _casas_bahia_product_row(product, base_url, source_url, run_id, rank):
    product = _casas_bahia_guard_listing_quote(product, base_url)
    url_first = product.get("_casas_listing_url_first") is True
    now = datetime.now().isoformat(timespec="seconds")
    product_url = absolute_url(base_url, product.get("url") or "")
    rating = clean_text(product.get("reviews"))
    reviews_count = clean_text(product.get("reviewsCount"))
    discount_rate = product.get("discountRate")
    flags = product.get("flags") if isinstance(product.get("flags"), list) else []
    stamp = product.get("stamp") if isinstance(product.get("stamp"), dict) else {}
    price_pending = url_first and product.get("_casas_listing_price_pending") is True

    return {
        "retailer": "Casas Bahia",
        "country": DEFAULT_COUNTRY,
        "product_line": product_line(),
        "category": "Retail.com",
        "main_rank": "" if run_id == "bsr" else rank,
        "bsr_rank": rank if run_id == "bsr" else "",
        "product_url": product_url,
        "retailer_sku_name": clean_text(product.get("title")),
        "original_sku_price": "" if price_pending else format_brl(_casas_bahia_scalar_listing_price(product.get("oldPrice")) if url_first else product.get("oldPrice")),
        "final_sku_price": "" if price_pending else format_brl(_casas_bahia_scalar_listing_price(product.get("price")) if url_first else product.get("price")),
        "savings": "" if price_pending else _baixou_text(discount_rate),
        "sku_status": _casas_bahia_sku_status(product),
        **_casas_bahia_sponsorship_quote(product),
        "discount_type": _casas_bahia_discount_text(product, flags, stamp),
        "delivery_availability": "",
        "pick_up_availability": _casas_bahia_pickup_text(flags),
        "sku": _casas_bahia_listing_sku(product.get("title") or "")
        or ("" if product_line() in {"REF", "LDY"} else clean_text(product.get("sku")) or sku_from_url(product_url) or clean_text(product.get("id"))),
        "screen_size": screen_size_from_text(product.get("title") or ""),
        "model_year": model_year_from_text(product.get("title") or ""),
        "star_rating": _zero_preserving_metric(rating),
        "count_of_star_ratings": _zero_preserving_metric(reviews_count),
        "count_of_reviews": _zero_preserving_metric(reviews_count),
        "source_url": source_url,
        "crawl_datetime": now,
        "fetch_method": "casas_bahia_showcase",
        "parse_status": _casas_bahia_listing_parse_status(product, "listing_casas_bahia_showcase"),
        "retailer_product_id": clean_text(product.get("id")),
        "seller_id": "" if url_first and product.get("_casas_listing_seller_pending") is True else clean_text(product.get("sellerId")),
    }

def _casas_bahia_tv_listing(source_url, search):
    query = search.get("query") if isinstance(search.get("query"), dict) else {}
    term = clean_text(search.get("searchTerm") or query.get("strbusca"))
    return "/tv/" in str(source_url).lower() or term.lower() == "tv"

def _casas_bahia_is_relevant_product(product):
    line = product_line()
    if line == "TV":
        return _casas_bahia_is_tv_product(product)
    if line == "REF":
        return _casas_bahia_is_ref_product(product)
    if line == "LDY":
        return _casas_bahia_is_ldy_product(product)
    return True

def _casas_bahia_is_ref_product(product):
    text = _casas_bahia_product_haystack(product)
    if _matches_any(
        text,
        [
            r"\bfiltro\b",
            r"\brefil\b",
            r"\bprateleira\b",
            r"\bgaveta\b",
            r"\bpuxador\b",
            r"\bborracha\b",
            r"\btermostato\b",
            r"\borganizador\b",
        ],
    ):
        return False
    return _matches_any(
        text,
        [
            r"\bgeladeira\b",
            r"\brefrigerador(?:a)?\b",
            r"\bfreezer\b",
            r"\bfrigobar\b",
            r"\bside\s+by\s+side\b",
            r"\bfrost\s+free\b",
            r"\bduplex\b",
        ],
    )

def _casas_bahia_is_ldy_product(product):
    text = _casas_bahia_product_haystack(product)
    if _matches_any(
        text,
        [
            r"\blava[\s-]+loucas\b",
            r"\bmangueira\b",
            r"\bfiltro\b",
            r"\bsuporte\b",
            r"\bcapa\b",
            r"\bsabao\b",
        ],
    ):
        return False
    return _matches_any(
        text,
        [
            r"\bmaquina\s+de\s+lavar\b",
            r"\blavadora\b",
            r"\blava\s+e\s+seca\b",
            r"\bsecadora\b",
            r"\btanquinho\b",
        ],
    )

def _casas_bahia_product_haystack(product):
    parts = [clean_text(product.get("title") or product.get("name"))]
    stack = []
    categories = product.get("categories") if isinstance(product.get("categories"), list) else []
    stack.extend(categories)
    for key in ("department", "category", "subcategory", "subCategory"):
        value = product.get(key)
        if isinstance(value, dict):
            stack.append(value)
        elif isinstance(value, list):
            stack.extend(value)
        elif isinstance(value, str):
            parts.append(value)
    while stack:
        item = stack.pop()
        if not isinstance(item, dict):
            continue
        parts.append(clean_text(item.get("name") or item.get("title") or item.get("description")))
        for key in ("category", "subcategory", "subCategory", "children"):
            child = item.get(key)
            if isinstance(child, dict):
                stack.append(child)
            elif isinstance(child, list):
                stack.extend(child)
    return _normalize_key(" ".join(part for part in parts if part))

def _matches_any(text, patterns):
    return any(re.search(pattern, text, re.I) for pattern in patterns)

def _casas_bahia_is_tv_product(product):
    title = clean_text(product.get("title") or product.get("name"))
    if _casas_bahia_excluded_non_tv_title(title):
        return False
    if re.search(r"\b(?:smart\s*)?tv\b|televisor", title, re.I):
        return True
    categories = product.get("categories") if isinstance(product.get("categories"), list) else []
    stack = list(categories)
    for key in ("department", "category", "subcategory"):
        if isinstance(product.get(key), dict):
            stack.append(product[key])
    while stack:
        item = stack.pop()
        if not isinstance(item, dict):
            continue
        name = clean_text(item.get("name"))
        if re.search(r"\bTV\b|televis", name, re.I):
            return True
        children = item.get("subCategory")
        if isinstance(children, list):
            stack.extend(children)
        for key in ("category", "subcategory", "subCategory"):
            child = item.get(key)
            if isinstance(child, dict):
                stack.append(child)
            elif isinstance(child, list):
                stack.extend(child)
    return False

def _casas_bahia_excluded_non_tv_title(title):
    text = _normalize_key(title)
    if re.search(r"\bpainel\b", text, re.I) and not re.search(r"\bsmart\s+tv\b|televisor", text, re.I):
        return True
    patterns = [
        r"\bsuporte\b",
        r"\brack\b",
        r"\bpainel\s+home\b",
        r"\bhome\s+suspenso\b",
        r"\bcomod[ao]\b",
        r"\bc[oô]moda\b",
        r"\binstala\s*tv\b",
        r"\bservico\s+de\s+instalacao\b",
        r"\bmesa\b",
        r"\bestante\b",
    ]
    return any(re.search(pattern, text, re.I) for pattern in patterns)

def _casas_bahia_card_snapshots(html_text, base_url):
    if not BeautifulSoup:
        return {}
    soup = BeautifulSoup(html_text, "html.parser")
    snapshots = {}
    cards = soup.select('[data-testid="product-card-item"], [data-testid="product-card-desktop"]')
    for card in cards:
        anchor = card.select_one('a[href*="/p/"]')
        if not anchor:
            continue
        product_url = absolute_url(base_url, anchor.get("href"))
        key = normalized_product_url(product_url)
        if not key or key in snapshots:
            continue
        text = clean_text(card.get_text(" "))
        original, final = _casas_bahia_dom_prices(card, text)
        snapshots[key] = {
            "original_sku_price": original,
            "final_sku_price": final,
            "savings": _savings_from_text(text),
            "discount_type": _discount_text(text),
            "pick_up_availability": _first_phrase(text, ["Retira", "Retire"]),
        }
    return snapshots

def _casas_bahia_dom_prices(node, text):
    history = _node_text(node.select_one('[data-testid="history-price"]')) if hasattr(node, "select_one") else ""
    original = BRL_RE.search(history).group(0) if BRL_RE.search(history) else ""
    price_nodes = node.select('[data-testid*="price"]') if hasattr(node, "select") else []
    price_text = " ".join(
        _node_text(item)
        for item in price_nodes
        if "skeleton" not in " ".join(item.get("class", [])).lower()
    )
    prices = BRL_RE.findall(price_text) or BRL_RE.findall(text)
    final = prices[-1] if prices else ""
    if original and final == original and len(prices) > 1:
        final = prices[-1]
    if not original and len(prices) > 1:
        original = prices[0]
    return original, final

def _node_text(node):
    return clean_text(node.get_text(" ")) if node else ""

def _casas_bahia_dom_discount(text):
    values = []
    if re.search(r"\bpix\b", text, re.I):
        values.append("No Pix")
    if re.search(r"carn[eê]", text, re.I):
        values.append("Carne Digital")
    return "; ".join(values)

def _first_value(value, keys):
    if not isinstance(value, dict):
        return ""
    for key in keys:
        if value.get(key) not in (None, ""):
            return value.get(key)
    return ""

def _casas_bahia_ssr_discount_text(price, flags, seals):
    values = []
    description = clean_text(_first_value(price, ["priceDescription", "paymentMethod", "label"]))
    if description and re.search(r"cupom|desconto", description, re.I):
        values.append(description)
    for collection in (flags, seals):
        for item in collection:
            if not isinstance(item, dict):
                continue
            text = clean_text(item.get("description") or item.get("title") or item.get("name"))
            if text and re.search(r"desconto|oferta|cupom|pix|carne|carn", text, re.I):
                values.append(text)
    return "; ".join(dict.fromkeys(values))

def _percent_text(value):
    if value in (None, "", "0", 0):
        return ""
    try:
        number = float(str(value).replace(",", "."))
    except ValueError:
        return clean_text(value)
    return f"{number:g}%"

def _baixou_text(value):
    percent = _percent_text(value)
    return f"Baixou {percent}" if percent else ""

def _zero_preserving_metric(value):
    text = clean_text(value)
    if not text:
        return ""
    try:
        number = float(text.replace(",", "."))
    except ValueError:
        return text
    if number == 0:
        return "0"
    return f"{number:g}"

def _casas_bahia_savings_text(price, fallback_rate=""):
    explicit = clean_text(price.get("savings") if isinstance(price, dict) else "")
    if explicit:
        return explicit
    if isinstance(price, dict):
        old_price = _first_value(price, ["oldPrice", "priceFrom"])
        standard_price = _first_value(price, ["standardPrice", "price", "bestPrice"])
        computed = _discount_percent_from_prices(old_price, standard_price)
        if computed:
            return _baixou_text(computed)
    return _baixou_text(fallback_rate)

def _discount_percent_from_prices(old_price, final_price):
    try:
        old_number = float(str(old_price).replace(",", "."))
        final_number = float(str(final_price).replace(",", "."))
    except (TypeError, ValueError):
        return ""
    if old_number <= 0 or final_number <= 0 or final_number >= old_number:
        return ""
    return round((old_number - final_number) / old_number * 100)

def _casas_bahia_discount_text(product, flags, stamp):
    values = []
    price_description = clean_text(product.get("priceDescription"))
    if price_description and re.search(r"cupom|desconto", price_description, re.I):
        values.append(price_description)
    for flag in flags:
        if not isinstance(flag, dict):
            continue
        description = clean_text(flag.get("description"))
        if description and re.search(r"desconto|oferta|cupom|pix|carne|carn", description, re.I):
            values.append(description)
    stamp_description = clean_text(stamp.get("description"))
    if stamp_description and re.search(r"desconto|oferta|cupom|pix|carne|carn", stamp_description, re.I):
        values.append(stamp_description)
    return "; ".join(dict.fromkeys(values))

def _casas_bahia_pickup_text(flags):
    for flag in flags:
        if not isinstance(flag, dict):
            continue
        description = clean_text(flag.get("description"))
        if re.search(r"retira", description, re.I):
            return "Retira Rapido"
    return ""

def format_brl(value):
    if value in (None, ""):
        return ""
    try:
        number = float(str(value).replace(",", "."))
    except ValueError:
        return str(value)
    whole, cents = f"{number:.2f}".split(".")
    groups = []
    while whole:
        groups.append(whole[-3:])
        whole = whole[:-3]
    return f"R${'.'.join(reversed(groups))},{cents}"

def _magalu_savings(price):
    discount = price.get("discount") if isinstance(price, dict) else ""
    if discount in (None, ""):
        return ""
    try:
        number = float(str(discount).replace(",", "."))
    except ValueError:
        return str(discount)
    return f"{number:g}%"

def magalu_sku_status(product):
    if not isinstance(product, dict):
        return ""
    ads = product.get("ads")
    ads = ads if isinstance(ads, dict) else {}
    label = clean_text(ads.get("label"))
    if (
        ads.get("sponsored") is True
        or product.get("adsSellerId")
        or _magalu_card_is_sponsored(label, product.get("path") or "")
        or _magalu_card_is_sponsored("", product.get("url") or "")
    ):
        return "Sponsored"
    return ""


def _magalu_card_is_sponsored(text, url):
    key, marker = MAGALU_SPONSORED_QUERY
    return bool(
        re.search(r"\b(?:patrocinado|sponsored)\b", text, re.I)
        or marker in parse_qs(urlparse(url).query).get(key, [])
    )


def magalu_discount_text(tags, price=None):
    values = []
    if isinstance(tags, list):
        for tag in tags:
            if not isinstance(tag, dict):
                continue
            tag_type = clean_text(tag.get("type")).lower()
            value = tag.get("discountValue")
            message = clean_text(tag.get("message"))
            if tag_type == "coupon":
                coupon = magalu_coupon_text([tag])
                if coupon:
                    values.append(coupon)
                continue
            if value not in (None, ""):
                try:
                    amount = float(str(value).replace(",", "."))
                    amount_text = str(int(amount)) if amount.is_integer() else f"{amount:g}".replace(".", ",")
                    values.append(f"{amount_text}% OFF")
                    continue
                except ValueError:
                    pass
            if message:
                values.append(message)
    discount = price.get("discount") if isinstance(price, dict) else ""
    if discount not in (None, "", "0", "0.00"):
        try:
            amount = float(str(discount).replace(",", "."))
        except ValueError:
            amount = None
        if amount:
            amount_text = str(int(amount)) if amount.is_integer() else f"{amount:g}".replace(".", ",")
            values.append(f"{amount_text}% OFF")
    return "; ".join(dict.fromkeys(values))


_MAGALU_PERCENT_OFF = re.compile(r"(\d+(?:[.,]\d+)?)\s*%\s*OFF\b", re.I)
_MAGALU_COUPON_PERCENT = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")


def _magalu_percent_coupon(value):
    number = str(value).replace(".", ",")
    if "," in number:
        number = number.rstrip("0").rstrip(",")
    return f"Cupom {number}% OFF"


def magalu_coupon_text(tags):
    if not isinstance(tags, list):
        return ""
    values = []
    for tag in tags:
        if (
            not isinstance(tag, dict)
            or clean_text(tag.get("type")).casefold() != "coupon"
        ):
            continue
        message = clean_text(tag.get("message"))
        unit = clean_text(tag.get("discountType")).casefold()
        value = tag.get("discountValue")
        # GraphQL may only expose the unit in the coupon's own message.
        number = str(value).strip()
        if unit == "percentage" and re.fullmatch(r"\d+(?:[.,]\d+)?", number):
            values.append(_magalu_percent_coupon(number))
            continue
        percent = _MAGALU_COUPON_PERCENT.search(message)
        if unit != "absolute" and percent and "R$" not in message[:percent.start()].upper():
            values.append(_magalu_percent_coupon(percent.group(1)))
            continue
        # Preserve the legacy amount format for numeric-only coupon tags.
        if unit != "percentage" and value not in (None, ""):
            try:
                amount = float(str(value).replace(",", "."))
                amount_text = str(int(amount)) if amount.is_integer() else str(amount).replace(".", ",")
                values.append(f"Cupom R$ {amount_text} OFF")
                continue
            except ValueError:
                pass
        if message:
            values.append(message)
    return "; ".join(dict.fromkeys(values))


def magalu_untyped_coupon_percent(offer, coupon_text):
    """Return a candidate only for an ambiguous amount, never a confirmed discount."""
    amount = re.fullmatch(r"Cupom R\$ (\d+(?:,\d+)?) OFF", coupon_text)
    if not amount:
        return ""
    coupons = [
        tag for tag in offer["seller"]["tags"]
        if isinstance(tag, dict) and clean_text(tag.get("type")).casefold() == "coupon"
    ]
    if len(coupons) != 1 or coupons[0].get("discountType") or clean_text(coupons[0].get("message")):
        return ""
    return _magalu_percent_coupon(amount.group(1))


def magalu_offer_coupon_result(offer, seller_id=None):
    """판매자 offer에서 ``(쿠폰 문구, 확인 완료 여부)``를 반환한다.

    ``tags``가 실제 list로 응답되면 빈 list여도 쿠폰 없음이 확인된 것이다.
    offer·seller 불일치, ``tags`` 누락·null·비정상 타입은 쿠폰 없음이 아니라
    확인 실패로 남겨 PDP HTML fallback이 판단할 수 있게 한다.
    """
    if not isinstance(offer, dict):
        return "", False
    seller = offer.get("seller") if isinstance(offer.get("seller"), dict) else {}
    wanted = clean_text(seller_id).casefold()
    actual = clean_text(seller.get("id")).casefold()
    if wanted and actual != wanted:
        return "", False
    tags = seller.get("tags")
    if not isinstance(tags, list):
        return "", False
    return magalu_coupon_text(tags), True


def magalu_offer_coupon_text(offer, seller_id=None):
    """판매자가 확인된 offer의 활성 쿠폰 문구만 반환한다."""
    coupon_text, _checked = magalu_offer_coupon_result(
        offer,
        seller_id=seller_id,
    )
    return coupon_text

def _looks_like_product_url(url, retailer):
    if retailer == "Magalu":
        return "/p/" in url and "magazineluiza.com.br" in url
    if retailer == "Casas Bahia":
        return ("produto" in url.lower() or "/p/" in url.lower()) and "casasbahia.com.br" in url
    return False

def _listing_row(retailer, text, url, source_url, run_id, rank):
    original, final = _price_fields(text)
    rating, rating_count = _rating_fields(text)
    now = datetime.now().isoformat(timespec="seconds")
    name = _name_from_listing_text(text)
    listing_sku = sku_from_url(url)
    if retailer == "Casas Bahia" and product_line() in {"REF", "LDY"}:
        listing_sku = _casas_bahia_listing_sku(name)
    return {
        "retailer": retailer,
        "country": DEFAULT_COUNTRY,
        "product_line": product_line(),
        "category": "Retail.com",
        "main_rank": "" if run_id == "bsr" else rank,
        "bsr_rank": rank if run_id == "bsr" else "",
        "product_url": url,
        "retailer_sku_name": name,
        "original_sku_price": original,
        "final_sku_price": final,
        "savings": _savings_from_text(text),
        "sku_status": "Sponsored" if (
            _magalu_card_is_sponsored(text, url) if retailer == "Magalu"
            else re.search(r"patrocinado|sponsored", text, re.I)
        ) else "",
        "discount_type": _discount_text(text) if retailer != "Magalu" else _coupon_text_from_text(text),
        "sku": listing_sku,
        "screen_size": screen_size_from_text(text),
        "model_year": model_year_from_text(text),
        "star_rating": "",
        "count_of_star_ratings": "",
        "source_url": source_url,
        "crawl_datetime": now,
        "parse_status": "listing",
    }

def _name_from_listing_text(text):
    text = re.sub(r"\bFull\b\s*", "", clean_text(text), flags=re.I)
    price_pos = text.find("R$")
    if price_pos > 0:
        text = text[:price_pos]
    text = re.sub(r"\b[1-5][,.]\d\s*\([\d.]+\)\s*$", "", text).strip()
    return text

def _savings_from_text(text):
    baixou = re.search(r"Baixou\s+(-?\d+(?:[.,]\d+)?)%", text, re.I)
    if baixou:
        return f"Baixou {baixou.group(1).replace(',', '.')}%"
    match = re.search(r"(?:(\d+(?:[.,]\d+)?)%\s+OFF|(\d+(?:[.,]\d+)?)%\s+de\s+desconto)", text, re.I)
    if not match:
        return ""
    value = next(group for group in match.groups() if group)
    return f"{value.replace(',', '.')}%"

def _coupon_text_from_text(text):
    text = clean_text(text)
    values = re.findall(r"Cupom\s+R\$\s*[\d\.]+(?:,\d{2})?\s*OFF", text, re.I)
    for match in re.finditer(r"\bCupom\s+" + _MAGALU_PERCENT_OFF.pattern, text, re.I):
        values.append(_magalu_percent_coupon(match.group(1)))
    return "; ".join(dict.fromkeys(clean_text(value) for value in values))

def _parse_listing_from_jsonld(html_text, retailer, base_url, source_url, run_id):
    rows = []
    for block in extract_jsonld(html_text):
        products = []
        if isinstance(block, dict) and block.get("@type") == "ItemList":
            for item in block.get("itemListElement", []):
                product = item.get("item", item) if isinstance(item, dict) else {}
                if isinstance(product, dict):
                    products.append(product)
        elif isinstance(block, dict) and block.get("@type") == "Product":
            products.append(block)
        for product in products:
            url = absolute_url(base_url, product.get("url", ""))
            if not url:
                continue
            rank = len(rows) + 1
            name = clean_text(product.get("name"))
            row = _listing_row(retailer, name, url, source_url, run_id, rank)
            offers = product.get("offers") if isinstance(product.get("offers"), dict) else {}
            if offers.get("price"):
                row["final_sku_price"] = str(offers.get("price"))
            rows.append(row)
    return rows

_AUDITED_SEMANTIC_DETAIL_FIELDS = {
    "screen_size",
    "estimated_annual_electricity_use",
    "ref_capacity",
    "ldy_capacity",
    "ldy_loading_type",
}

CASAS_TV_EXACT_MODELO_FIELD = "_casas_tv_exact_modelo"


def parse_detail(html_text, retailer, base_url, product_url):
    text = _visible_text(html_text)
    row = {
        "retailer": retailer,
        "delivery_availability": _first_phrase(text, ["Receba", "Entrega", "Frete"]),
        "pick_up_availability": _first_phrase(text, ["Retire", "Retira", "Pickup"]),
        "sku": sku_from_url(product_url) or _match_after(text, "Código"),
        "screen_size": _spec_value(text, ["Polegadas", "Tamanho da tela"]) or screen_size_from_text(text),
        "estimated_annual_electricity_use": _spec_value(text, ["Consumo", "Eficiência energética", "Energia"]),
        "model_year": model_year_from_text(text),
        "summarized_review_content": _summary_review_content(html_text),
        "recommendation_intent": _recommendation(text),
        "detailed_review_content": compact_json(_reviews(text, limit=20)),
        "retailer_sku_name_similar": compact_json(_similar_names(html_text, base_url)),
        "parse_status": "detail",
    }
    if retailer == "Magalu":
        row["sku"] = ""
        row["screen_size"] = ""
        row["estimated_annual_electricity_use"] = ""
        row["model_year"] = ""
        # Magalu reviews/recommendation come only from NEXT_DATA; drop the generic
        # visible-text scrape so page chrome (sort/filter UI) never leaks in as a
        # "review" when the structured review list is empty.
        row["detailed_review_content"] = ""
        row["recommendation_intent"] = ""
        magalu_detail = _parse_magalu_next_detail(html_text, base_url, product_url)
        row.update(
            {
                key: value
                for key, value in magalu_detail.items()
                if key in _AUDITED_SEMANTIC_DETAIL_FIELDS
                or value not in ("", None, [], {})
            }
        )
    if retailer == "Casas Bahia":
        row["delivery_availability"] = ""
        row["pick_up_availability"] = ""
        row["sku"] = ""
        row["screen_size"] = ""
        row["estimated_annual_electricity_use"] = ""
        row["model_year"] = ""
        casas_detail = _parse_casas_bahia_html_detail(html_text, base_url, product_url)
        row.update(
            {
                key: value
                for key, value in casas_detail.items()
                if key in _AUDITED_SEMANTIC_DETAIL_FIELDS
                or value not in ("", None, [], {})
            }
        )
    _merge_jsonld_detail(row, html_text, product_url)
    if not row.get("count_of_reviews"):
        comments = re.search(r"([\d\.]+)\s+comentários", text, re.I)
        row["count_of_reviews"] = comments.group(1) if comments else ""
    return row

def _parse_casas_bahia_html_detail(html_text, base_url, product_url):
    meta_description = _meta_content(html_text, "og:description") or _meta_content(html_text, "description")
    meta_title = _meta_content(html_text, "og:title") or _meta_content(html_text, "title")
    next_product, next_sku = _casas_bahia_main_product_data(html_text)
    next_description = next_product.get("description") or next_product.get("rawDescription") or ""
    next_product_name = clean_text(next_product.get("name") or next_product.get("rawName"))
    line = product_line()
    if not is_casas_bahia_product_title_for_line(next_product_name, line):
        next_product_name = ""
    identity_verified, identity_conflict = _casas_bahia_main_identity(
        next_product,
        html_text,
        product_url,
        next_sku,
    )
    # Some legacy PDP payloads keep the sellable SKU name beside the main
    # product instead of on it. It is safe only after that sibling SKU proves
    # the URL identity; placeholder values (for example ".") stay excluded.
    if not next_product_name and identity_verified:
        sku_name = clean_text(next_sku.get("name")) if isinstance(next_sku, dict) else ""
        if is_casas_bahia_product_title_for_line(sku_name, line):
            next_product_name = sku_name
    product_name = _jsonld_product_value(html_text, "name")
    title = (
        next_product_name
        or product_name
        or meta_title
    )
    next_description_text = _html_break_text(next_description)
    meta_description_matches_main = bool(
        meta_title
        and next_product_name
        and _normalized_identity_name(meta_title)
        == _normalized_identity_name(next_product_name)
    )
    meta_description_text = (
        _html_break_text(meta_description)
        if not next_product_name or meta_description_matches_main
        else ""
    )
    semantic_specs = _casas_bahia_next_spec_values(html_text, next_product)
    if next_product_name and identity_verified:
        for raw_label, value in _html_target_label_value_pairs(
            html_text,
            CASAS_BAHIA_DOM_LABELS,
        ):
            key = _normalize_key(raw_label)
            values = semantic_specs.setdefault(key, [])
            if value and value not in values:
                values.append(value)
    specs = {key: values[0] for key, values in semantic_specs.items() if values}
    for description_text in (next_description_text, meta_description_text):
        for key, value in _casas_bahia_specs(description_text).items():
            specs.setdefault(key, value)
    model = specs.get("modelo", "")
    screen_size = ""
    if is_casas_bahia_tv_product_title(title):
        title_screen_size = select_casas_bahia_tv_title_screen_size(title)
        if title_screen_size:
            screen_size = title_screen_size
        else:
            screen_size = specs.get("tamanho da tela", "")
            screen_size = _screen_size_value(screen_size)
    if screen_size and screen_size.isdigit():
        screen_size = f'{screen_size}"'
    semantic_fields = extract_casas_bahia_semantic_fields(
        semantic_specs,
        title,
        [
            next_description_text.replace("\n", "; "),
            meta_description_text.replace("\n", "; "),
        ],
        line,
    )
    energy_use = semantic_fields["estimated_annual_electricity_use"]
    original, final = _casas_bahia_detail_prices(html_text)
    detail = {
        "retailer": "Casas Bahia",
        "retailer_sku_name": clean_text(title),
        # JSON-LD and meta names can belong to a shell or recommendation.  Only
        # a product at a fixed main NEXT_DATA path proves PDP identity.
        "_detail_identity_verified": bool(next_product_name) and identity_verified,
        "_detail_identity_conflict": identity_conflict,
        "original_sku_price": original,
        "final_sku_price": final,
        "savings": _savings_from_text(_visible_text(html_text)),
        "sku": model,
        CASAS_TV_EXACT_MODELO_FIELD: bool(model) and line == "TV",
        "screen_size": screen_size,
        "estimated_annual_electricity_use": energy_use,
        "model_year": _first_spec_value(specs, ["ano de lancamento"]),
        "summarized_review_content": "",
        "retailer_sku_name_similar": compact_json(_similar_names(html_text, base_url)),
        "parse_status": "detail_casas_bahia_html",
    }
    for field_name in ("ref_capacity", "ldy_capacity", "ldy_loading_type"):
        if field_name in semantic_fields:
            detail[field_name] = semantic_fields[field_name]
    if detail["_detail_identity_verified"]:
        safe_recovery = {}
        if line == "TV":
            safe_recovery.update(
                {
                    "screen_size": screen_size,
                    "estimated_annual_electricity_use": energy_use,
                    "model_year": detail["model_year"],
                }
            )
        elif line == "REF":
            from .casas_bahia.ref_sku_contract import (
                BRAND_FIELD as ref_brand_field,
                EVIDENCE_FIELD as ref_evidence_field,
                extract_product_source_evidence as extract_ref_sku_evidence,
            )

            detail[ref_brand_field] = specs.get("marca", "")
            detail[ref_evidence_field] = extract_ref_sku_evidence(
                semantic_specs,
                model=model,
            )
            safe_recovery.update(
                {
                    "ref_refrigerator_type": _casas_pdp_ref_type(
                        title,
                        semantic_specs,
                    ),
                    "ref_capacity": semantic_fields.get("ref_capacity", ""),
                }
            )
        elif line == "LDY":
            from .casas_bahia.ldy_sku_contract import (
                BRAND_FIELD as ldy_brand_field,
                EVIDENCE_FIELD as ldy_evidence_field,
                extract_product_source_evidence as extract_ldy_sku_evidence,
            )

            detail[ldy_brand_field] = specs.get("marca", "")
            detail[ldy_evidence_field] = extract_ldy_sku_evidence(
                "\n".join(
                    value
                    for value in (
                        next_description_text,
                        meta_description_text,
                    )
                    if value
                ),
                semantic_specs,
                variant_text=title,
            )
            safe_recovery.update(
                {
                    "ldy_loading_type": semantic_fields.get(
                        "ldy_loading_type",
                        "",
                    ),
                    "ldy_color": _casas_pdp_ldy_color(
                        semantic_specs,
                        title,
                    ),
                    "ldy_capacity": semantic_fields.get("ldy_capacity", ""),
                }
            )
        detail["_casas_pdp_safe_recovery"] = safe_recovery
    return detail


def _casas_pdp_ref_type(title, specs):
    title_type = magalu_ref_refrigerator_type_from_title(title)
    spec_types = []
    wanted = {
        "tipo",
        "tipo de refrigerador",
        "tipo de geladeira",
        "quantidade de portas",
    }
    for label, values in (specs or {}).items():
        normalized_label = normalize_field_key(label)
        if normalized_label not in wanted:
            continue
        for value in values if isinstance(values, (list, tuple)) else (values,):
            candidate = value
            if (
                normalized_label == "quantidade de portas"
                and re.fullmatch(r"[1-4]", clean_text(value))
            ):
                candidate = f"{clean_text(value)} portas"
            canonical = canonicalize_ref_refrigerator_type(candidate)
            if canonical and canonical not in spec_types:
                spec_types.append(canonical)
    return select_magalu_ref_refrigerator_type(title_type, spec_types)


def _casas_pdp_ldy_color(specs, title):
    wanted = {"cor", "cor do produto"}
    for label, values in (specs or {}).items():
        if normalize_field_key(label) not in wanted:
            continue
        for value in values if isinstance(values, (list, tuple)) else (values,):
            color = ldy_color_from_text(value)
            if color:
                return color
    return ldy_color_from_text(title)


def _casas_bahia_next_product(html_text):
    return _casas_bahia_main_product_data(html_text)[0]


def _casas_bahia_main_product_data(html_text):
    data = extract_next_data(html_text)
    props = data.get('props') if isinstance(data, dict) else {}
    props = props if isinstance(props, dict) else {}
    page_props = props.get('pageProps')
    page_props = page_props if isinstance(page_props, dict) else {}
    page_data = page_props.get('data') if isinstance(page_props.get('data'), dict) else {}
    for product in (page_props.get('product'), page_data.get('product')):
        if isinstance(product, dict) and product:
            return product, {}

    # The legacy PDP has one explicit main-product state. Keep this fixed path
    # separate from recommendations and return its sibling SKU as identity
    # evidence; product.id is an internal product id, not the sellable SKU id.
    initial_state = props.get('initialState')
    initial_state = initial_state if isinstance(initial_state, dict) else {}
    product_state = initial_state.get('Product')
    product_state = product_state if isinstance(product_state, dict) else {}
    product = product_state.get('product')
    if isinstance(product, dict) and product:
        main_sku = product_state.get('sku')
        return product, main_sku if isinstance(main_sku, dict) else {}

    # Do not recursively promote recommendation products to the PDP's main
    # product.  Unknown layouts stay unverified until an explicit path is added.
    return {}, {}


def _casas_bahia_main_identity(product, html_text, product_url, main_sku=None):
    expected = clean_text(sku_from_url(product_url)).casefold()
    if not expected:
        return bool(product), False
    candidates = _casas_bahia_main_sku_ids(product, html_text, main_sku)
    if not candidates:
        return False, False
    return expected in candidates, expected not in candidates


def _casas_bahia_main_sku_ids(product, html_text, main_sku=None):
    product_candidates = set()

    def add(candidates, value):
        if isinstance(value, dict):
            for key in ("id", "skuId", "idSku"):
                add(candidates, value.get(key))
            return
        text = clean_text(value).casefold()
        if text:
            candidates.add(text)

    if isinstance(product, dict):
        for key in ("skuId", "idSku", "selectedSku"):
            add(product_candidates, product.get(key))
        sku = product.get("sku")
        if isinstance(sku, dict):
            add(product_candidates, sku)
    if isinstance(main_sku, dict):
        add(product_candidates, main_sku)

    # Product-bound SKU evidence is authoritative. Page URL metadata is only a
    # fallback for payload variants that expose no SKU at all; otherwise a
    # stale/cross-product canonical URL could hide a real payload conflict.
    if product_candidates:
        return product_candidates

    url_candidates = set()
    urls = [_meta_content(html_text, "og:url")]
    if BeautifulSoup:
        soup = BeautifulSoup(html_text, "html.parser")
        canonical = soup.select_one('link[rel="canonical"][href]')
        if canonical:
            urls.append(canonical.get("href"))
    for url in urls:
        add(url_candidates, sku_from_url(url))
    return url_candidates

def _casas_bahia_detail_label_value(html_text, labels):
    if not BeautifulSoup:
        return ""
    soup = BeautifulSoup(html_text, "html.parser")
    wanted = [_normalize_key(label) for label in labels]
    for node in soup.find_all(string=True):
        label_text = clean_text(node)
        normalized = _normalize_key(label_text)
        if not label_text or normalized not in wanted:
            continue
        for candidate in _nearby_text_candidates(node):
            value = _value_after_label(candidate, label_text)
            if value and _normalize_key(value) != normalized:
                return value
    return ""

def _nearby_text_candidates(node):
    parent = getattr(node, "parent", None)
    if not parent:
        return []
    candidates = [clean_text(parent.get_text(" "))]
    for sibling in list(parent.find_next_siblings(limit=3)):
        candidates.append(clean_text(sibling.get_text(" ")))
    grandparent = getattr(parent, "parent", None)
    if grandparent:
        candidates.append(clean_text(grandparent.get_text(" ")))
        for sibling in list(grandparent.find_next_siblings(limit=2)):
            candidates.append(clean_text(sibling.get_text(" ")))
    return [candidate for candidate in candidates if candidate]

def _value_after_label(text, label):
    text = clean_text(text)
    label = clean_text(label)
    if not text or not label:
        return ""
    if text == label:
        return ""
    index = text.lower().find(label.lower())
    if index >= 0:
        tail = clean_text(text[index + len(label) :].lstrip(" :-"))
        if tail:
            return _trim_spec_tail(tail)
    return _trim_spec_tail(text)

def _trim_spec_tail(text):
    text = clean_text(text)
    if not text:
        return ""
    markers = [
        "Marca",
        "Modelo",
        "Resolucao",
        "Resolução",
        "Frequencia",
        "Frequência",
        "Sistema",
        "Peso",
        "Dimensoes",
        "Dimensões",
        "Garantia",
        "Voltagem",
        "Cor",
    ]
    for marker in markers:
        match = re.search(rf"\s+{re.escape(marker)}\b", text, re.I)
        if match:
            text = text[: match.start()]
            break
    return clean_text(text)

def _jsonld_product_value(html_text, key):
    for block in extract_jsonld(html_text):
        if isinstance(block, dict) and block.get("@type") == "Product":
            return clean_text(block.get(key))
    return ""

def _casas_bahia_detail_prices(html_text):
    if not BeautifulSoup:
        return "", ""
    soup = BeautifulSoup(html_text, "html.parser")
    history = _node_text(soup.select_one('[data-testid="history-price"]'))
    original_match = BRL_RE.search(history)
    original = original_match.group(0) if original_match else ""
    price_box = soup.select_one('[data-testid="product-price-value"]') or soup.select_one(
        '[data-testid="product-price-box"]'
    )
    prices = BRL_RE.findall(_node_text(price_box))
    final = prices[0] if prices else ""
    return original, final

class _MetaContentFound(Exception):
    pass


class _MetaContentParser(HTMLParser):
    def __init__(self, name):
        super().__init__(convert_charrefs=True)
        self.name = clean_text(name).casefold()
        self.value = ""

    def handle_starttag(self, tag, attrs):
        if str(tag).casefold() != "meta":
            return
        values = {
            str(key).casefold(): value
            for key, value in attrs
            if key and value is not None
        }
        identities = {
            clean_text(values.get("property")).casefold(),
            clean_text(values.get("name")).casefold(),
        }
        if self.name not in identities or "content" not in values:
            return
        # HTMLParser already decodes character references in attribute values.
        # Keep the former single-unescape contract for callers.
        self.value = values["content"]
        raise _MetaContentFound


def _meta_content(html_text, name):
    parser = _MetaContentParser(name)
    try:
        parser.feed(str(html_text or ""))
    except _MetaContentFound:
        pass
    return parser.value

def _html_break_text(value):
    text = html.unescape(str(value or ""))
    # Product descriptions often render a label and its value as adjacent
    # cells.  Preserve that semantic adjacency before replacing block tags.
    text = re.sub(
        r"</\s*(?:div|td|th)\s*>\s*<\s*(?:div|td|th)\b[^>]*>",
        ": ",
        text,
        flags=re.I,
    )
    text = re.sub(r"<(?=\s*\d)", " __SEDA_LT__", text)
    text = re.sub(
        r"<\s*/?\s*(?:br|p|div|li|tr|td|th|h[1-6]|section|article)\b[^>]*>",
        "\n",
        text,
        flags=re.I,
    )
    text = re.sub(r"<[^>]+>", " ", text)
    lines = [clean_text(line).replace("__SEDA_LT__", "<") for line in text.splitlines()]
    merged = []
    for line in (line for line in lines if line):
        if merged and re.search(r"[:=]\s*$", merged[-1]):
            merged[-1] = clean_text(f"{merged[-1]} {line}")
        else:
            merged.append(line)
    return "\n".join(merged)

def _casas_bahia_specs(text):
    specs = {}
    for line in str(text or "").splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = _normalize_key(key)
        value = clean_text(value)
        if key and value:
            specs[key] = value
    return specs

def _casas_bahia_next_specs(html_text):
    return {key: values[0] for key, values in _casas_bahia_next_spec_values(html_text).items() if values}


def _casas_bahia_next_spec_values(html_text, product=None):
    specs = {}
    product = product if isinstance(product, dict) else _casas_bahia_next_product(html_text)
    for group in product.get('specGroups') or []:
        items = group.get("specs") if isinstance(group, dict) else None
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            key = _normalize_key(item.get("name"))
            value = clean_text(item.get("value"))
            if key and value:
                specs.setdefault(key, []).append(value)
    return specs

def _screen_size_value(value):
    text = clean_text(value)
    if not text or not is_screen_size_value(text):
        return ""
    extracted = screen_size_from_text(text)
    if extracted:
        return extracted
    match = re.search(r"\b(\d{2,3})\b", text)
    return f'{match.group(1)}"' if match else text

def _first_spec_value(specs, labels):
    for label in labels:
        wanted = _normalize_key(label)
        for key, value in specs.items():
            if wanted == key:
                return value
    return ""

def _summary_review_content(html_text):
    if not BeautifulSoup:
        return ""
    soup = BeautifulSoup(html_text, "html.parser")
    node = soup.select_one('[data-testid="summary-detail-description"]')
    if not node:
        return ""
    return clean_text(node.get_text(" "))


def _magalu_pdp_coupon_text(html_text):
    """상품 상세의 쿠폰 전용 영역에서만 정액·정률 쿠폰을 추출한다."""
    if not BeautifulSoup:
        return ""
    soup = BeautifulSoup(html_text, "html.parser")
    values = []
    for node in soup.select('[data-testid="coupon-code-container"]'):
        text = clean_text(node.get_text(" "))
        for match in re.finditer(
            r"R\$\s*([\d.]+(?:,\d{1,2})?)\s*OFF",
            text,
            re.I,
        ):
            values.append(f"Cupom R$ {match.group(1)} OFF")
        for match in _MAGALU_PERCENT_OFF.finditer(text):
            values.append(_magalu_percent_coupon(match.group(1)))
    return "; ".join(dict.fromkeys(values))

def _parse_magalu_next_detail(html_text, base_url, product_url):
    data = extract_next_data(html_text)
    page_data = _magalu_next_page_data(data)
    item = page_data.get("item") if isinstance(page_data.get("item"), dict) else {}
    if not item:
        return {}

    product_rating = page_data.get("productRating") if isinstance(page_data.get("productRating"), dict) else {}
    review_summary = page_data.get("reviewSummaryQuery") if isinstance(page_data.get("reviewSummaryQuery"), dict) else {}
    general = product_rating.get("general") if isinstance(product_rating.get("general"), dict) else {}
    user_reviews = product_rating.get("userReviews") if isinstance(product_rating.get("userReviews"), dict) else {}
    review_page = user_reviews.get("page") if isinstance(user_reviews.get("page"), dict) else {}
    offer = _magalu_first_offer(item)
    seller_id = _seller_id_from_url(product_url)
    coupon_offer = _magalu_offer_for_seller(item, seller_id=seller_id)
    discount_type, discount_type_checked = magalu_offer_coupon_result(
        coupon_offer,
        seller_id=seller_id,
    )
    # The rendered coupon belongs to the displayed offer, not another seller.
    displayed_seller = not seller_id or coupon_offer is offer
    html_coupon = _magalu_pdp_coupon_text(html_text) if displayed_seller else ""
    if html_coupon and (
        not discount_type or html_coupon == magalu_untyped_coupon_percent(coupon_offer, discount_type)
    ):
        discount_type = html_coupon
    best_price = offer.get("bestPrice") if isinstance(offer.get("bestPrice"), dict) else {}

    html_summary = _summary_review_content(html_text)
    line = product_line()
    semantic_item = dict(item)
    if not clean_text(semantic_item.get("path")):
        semantic_item["path"] = product_url
    semantic_fields = extract_magalu_semantic_fields(semantic_item, line)
    model = _magalu_factsheet_value(item, ["modelo"])
    reference = (
        magalu_exact_factsheet_reference(item)
        if line == "TV"
        else _magalu_factsheet_value(item, ["referencia", "referência"])
    )
    item_title = clean_text(item.get("title"))
    expected_item_id = clean_text(sku_from_url(product_url)).casefold()
    actual_item_id = clean_text(item.get("id")).casefold()
    identity_conflict = bool(
        expected_item_id
        and actual_item_id
        and expected_item_id != actual_item_id
    )
    detail = {
        "retailer": "Magalu",
        "sku": _magalu_sku_for_product_line(line, reference, model, item, product_url),
        "_magalu_factsheet_reference": str(reference or "").strip(),
        "_detail_item_id": clean_text(item.get("id")),
        "retailer_sku_name": item_title,
        "_detail_identity_verified": bool(item_title) and _url_product_identity_matches(product_url, item.get("id")),
        "_detail_identity_conflict": identity_conflict,
        "original_sku_price": format_brl(offer.get("listPrice")),
        "final_sku_price": format_brl(best_price.get("totalAmount") or offer.get("price")),
        "discount_type": discount_type,
        "_discount_type_checked": discount_type_checked or bool(html_coupon),
        "screen_size": semantic_fields["screen_size"],
        "estimated_annual_electricity_use": semantic_fields["estimated_annual_electricity_use"],
        "model_year": _magalu_factsheet_value(item, ["ano de lancamento", "ano de lançamento", "ano do modelo"])
        or _magalu_model_year_from_description(item),
        "summarized_review_content": html_summary or clean_text(review_summary.get("summary")),
        "retailer_sku_name_similar": compact_json(_similar_names(html_text, base_url)),
        "star_rating": clean_text(general.get("rating")),
        "count_of_star_ratings": clean_text(general.get("reviewCount")),
        "count_of_reviews": clean_text(general.get("commentCount") if general.get("commentCount") is not None else review_page.get("totalItems")),
        "total_review_pages": clean_text(review_page.get("totalPages")),
        "detailed_review_content": compact_json(_magalu_review_descriptions(product_rating, limit=20)),
        "parse_status": "detail_next_data",
    }
    if line == "REF":
        detail.update(
            {
                "ref_refrigerator_type": _magalu_ref_refrigerator_type(item),
                "ref_capacity": semantic_fields["ref_capacity"],
            }
        )
    if line == "LDY":
        detail.update(
            {
                "ldy_loading_type": semantic_fields["ldy_loading_type"],
                "ldy_capacity": semantic_fields["ldy_capacity"],
                "ldy_color": _magalu_factsheet_value(item, ["cor", "cor do produto"])
                or ldy_color_from_text(item.get("title")),
            }
        )
    return detail

def _magalu_next_page_data(data):
    if not isinstance(data, dict):
        return {}
    props = data.get("props") if isinstance(data.get("props"), dict) else {}
    page_props = props.get("pageProps") if isinstance(props.get("pageProps"), dict) else {}
    nested_data = page_props.get("data") if isinstance(page_props.get("data"), dict) else {}
    if nested_data:
        return nested_data
    root_data = data.get("data") if isinstance(data.get("data"), dict) else {}
    if root_data and (isinstance(root_data.get("item"), dict) or isinstance(root_data.get("productRating"), dict)):
        return root_data
    return {}

def _magalu_energy_use(item):
    allowed_keys = {
        "consumo aproximado de energia",
        "consumo de energia",
        "consumo mensal de energia",
        "consumo energetico",
    }
    for fact in _iter_magalu_facts(_magalu_item_facts(item)):
        key = _normalize_key(fact.get("keyName") or fact.get("slug"))
        if key not in allowed_keys:
            continue
        value = clean_text(_magalu_fact_value(fact))
        if value:
            return value
    return _magalu_energy_from_description(item)

def _magalu_description_text(item):
    return re.sub(r"<[^>]+>", "\n", str(item.get("description") or ""))

def _magalu_energy_from_description(item):
    # Fallback: free-text "Descrição e ficha técnica" block, e.g. "Consumo (máximo): 130 W".
    # Accept energy units (W / kWh) only; skip water consumption ("Consumo ... de Água").
    for m in re.finditer(r"Consumo[^:<\n]{0,40}:\s*([^<;\n|]+)", _magalu_description_text(item), re.I):
        if "agua" in remove_accents(m.group(0)).lower():
            continue
        value = clean_text(m.group(1))
        if re.search(r"\d[\d.,]*\s*(?:k?wh|w)\b", value, re.I):
            return value
    return ""

def _magalu_model_year_from_description(item):
    # Fallback: free-text description block, e.g. "Ano: 2025".
    m = re.search(r"\bAno\b[^<\n]{0,20}?\b((?:19|20)\d{2})\b", _magalu_description_text(item), re.I)
    return m.group(1) if m else ""

def _magalu_capacity_from_description(item):
    # Fallback: free-text description block, e.g. "Capacidade: 394 litros" (liters only).
    for m in re.finditer(r"Capacidade[^:<\n]{0,40}:\s*([^<;\n|]+)", _magalu_description_text(item), re.I):
        value = clean_text(m.group(1))
        if re.search(r"\d[\d.,]*\s*(?:l\b|litros?)", value, re.I):
            return value
    return ""

def _magalu_ref_refrigerator_type(item):
    title_type = magalu_ref_refrigerator_type_from_title(item.get("title"))
    spec_types = []
    for fact in _iter_magalu_facts(_magalu_item_facts(item)):
        key = _normalize_key(fact.get("keyName") or fact.get("slug"))
        if key not in {"porta", "portas", "tipo", "tipo de porta"}:
            continue
        cleaned = _clean_magalu_ref_refrigerator_type(_magalu_fact_value(fact))
        if cleaned:
            spec_types.append(cleaned)
    selected = select_magalu_ref_refrigerator_type(title_type, spec_types)
    if selected:
        return selected
    # no valid door format (e.g. "Porta"="Inverter" is compressor tech) -> infer from
    # door count. Only 2 -> Duplex; other counts are ambiguous so left blank.
    doors = _magalu_factsheet_value(item, ["quantidade de portas", "numero de portas", "número de portas"])
    match = re.search(r"\d+", doors or "")
    if match and int(match.group()) == 2:
        return "Duplex"
    return ""

def _clean_magalu_ref_refrigerator_type(value):
    text = clean_text(value)
    normalized = _normalize_key(text)
    if not normalized:
        return ""
    if normalized in {"sim", "nao", "1", "2", "3", "4"}:
        return ""
    if re.search(r"\b\d+(?:[,.]\d+)?\s*(?:cm|mm|m)\b", normalized, re.I):
        return ""
    return canonicalize_ref_refrigerator_type(text)

def _magalu_sku_for_product_line(line, reference, model, item, product_url):
    return preferred_magalu_sku(line, reference, model, item.get("title"))

def _magalu_first_offer(item):
    offers = item.get("offers") if isinstance(item.get("offers"), list) else []
    return offers[0] if offers and isinstance(offers[0], dict) else {}


def _magalu_offer_for_seller(item, seller_id=None):
    """요청 seller의 offer만 반환하고 불일치 시 빈 객체로 닫는다."""
    offers = item.get("offers") if isinstance(item.get("offers"), list) else []
    wanted = clean_text(seller_id).casefold()
    if not wanted:
        return _magalu_first_offer(item)
    for offer in offers:
        if not isinstance(offer, dict):
            continue
        seller = offer.get("seller") if isinstance(offer.get("seller"), dict) else {}
        if clean_text(seller.get("id")).casefold() == wanted:
            return offer
    return {}

def _magalu_attribute_value(item, labels):
    wanted = {_normalize_key(label) for label in labels}
    for attribute in item.get("attributes") or []:
        if not isinstance(attribute, dict):
            continue
        label = _normalize_key(attribute.get("label") or attribute.get("type"))
        if label in wanted:
            return clean_text(attribute.get("current"))
    return ""

def _magalu_item_facts(item):
    """Factsheet entries for an item, falling back to bundled sub-products.

    Bundle/combo listings (e.g. TV + soundbar) leave item.factsheet empty and carry
    the real specs under item.bundles[*].factsheet, so read those when the item's own
    factsheet is missing.
    """
    if not isinstance(item, dict):
        return []
    facts = item.get("factsheet")
    if facts:
        return facts
    merged = []
    for bundle in item.get("bundles") or []:
        if isinstance(bundle, dict) and bundle.get("factsheet"):
            merged.extend(bundle["factsheet"])
    return merged


def _magalu_factsheet_value(item, labels):
    wanted = {_normalize_key(label) for label in labels}
    for fact in _iter_magalu_facts(_magalu_item_facts(item)):
        key = _normalize_key(fact.get("keyName") or fact.get("slug"))
        if key in wanted:
            return _magalu_fact_value(fact)
    return ""


def magalu_exact_factsheet_reference(item):
    """Return one unambiguous Referencia value with only edge whitespace removed.

    TV SKU recovery must not collapse internal whitespace or synthesize a value
    by joining multiple factsheet elements. Bundle conflicts are resolved only
    when one full candidate uniquely contains the high-confidence title model.
    """
    if not isinstance(item, dict):
        return ""
    candidates = _magalu_exact_reference_candidates(item.get("factsheet"))
    if not candidates:
        for bundle in item.get("bundles") or []:
            if isinstance(bundle, dict):
                candidates.extend(
                    _magalu_exact_reference_candidates(bundle.get("factsheet"))
                )
    unique = list(dict.fromkeys(candidates))
    if len(unique) > 1:
        title_model = high_confidence_tv_model_number_from_text(item.get('title'))
        title_key = re.sub(r'[^A-Z0-9]', '', title_model.upper())
        if title_key:
            matches = [
                candidate
                for candidate in unique
                if title_key in re.sub(r'[^A-Z0-9]', '', candidate.upper())
            ]
            if len(matches) == 1:
                return matches[0]
    return unique[0] if len(unique) == 1 else ""


def _magalu_exact_reference_candidates(facts):
    candidates = []
    for fact in _iter_magalu_facts(facts):
        key = _normalize_key(fact.get("keyName") or fact.get("slug"))
        if key != "referencia":
            continue
        elements = fact.get("elements")
        values = []
        if isinstance(elements, list):
            for element in elements:
                if not isinstance(element, dict):
                    continue
                value = element.get("value")
                if value is None:
                    continue
                value = str(value).strip()
                if value:
                    values.append(value)
        if not values:
            value = fact.get("value")
            if value is not None:
                value = str(value).strip()
                if value:
                    values.append(value)
        candidates.extend(values)
    return candidates


def _iter_magalu_facts(facts):
    if not isinstance(facts, list):
        return
    for fact in facts:
        if not isinstance(fact, dict):
            continue
        if fact.get("keyName") or fact.get("slug"):
            yield fact
        children = fact.get("elements")
        if isinstance(children, list):
            yield from _iter_magalu_facts(children)

def _magalu_fact_value(fact):
    elements = fact.get("elements")
    if isinstance(elements, list):
        values = [clean_text(element.get("value")) for element in elements if isinstance(element, dict)]
        values = [value for value in values if value]
        if values:
            return "; ".join(values)
    return clean_text(fact.get("value"))


def _magalu_review_descriptions(product_rating, limit=20):
    user_reviews = product_rating.get("userReviews") if isinstance(product_rating.get("userReviews"), dict) else {}
    reviews = []
    for item in user_reviews.get("items") or []:
        if not isinstance(item, dict):
            continue
        description = clean_text(item.get("description"))
        if description:
            reviews.append(description)
        if len(reviews) >= limit:
            break
    return reviews

def _normalize_key(value):
    normalized = unicodedata.normalize("NFKD", clean_text(value))
    return normalized.encode("ascii", "ignore").decode("ascii").lower()

def _visible_text(html_text):
    if BeautifulSoup:
        soup = BeautifulSoup(html_text, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        return clean_text(soup.get_text(" "))
    return clean_text(re.sub(r"<[^>]+>", " ", html_text))

def _first_phrase(text, starts):
    for start in starts:
        match = re.search(rf"({re.escape(start)}[^.。|]{{0,120}})", text, re.I)
        if match:
            return clean_text(match.group(1))
    return ""

def _match_after(text, label):
    match = re.search(rf"{re.escape(label)}\s*[:#]?\s*([A-Za-z0-9._-]+)", text, re.I)
    return match.group(1) if match else ""

def _spec_value(text, labels):
    for label in labels:
        match = re.search(rf"{re.escape(label)}\s*:?\s*([^|]{{1,80}})", text, re.I)
        if match:
            return clean_text(match.group(1))
    return ""

def _recommendation(text):
    match = re.search(r"(\d+%)\s+dos\s+clientes\s+recomendam", text, re.I)
    return match.group(1) if match else ""

def _reviews(text, limit=20):
    marker = re.search(r"Avaliações dos clientes|Comentários|Reviews", text, re.I)
    if not marker:
        return []
    tail = text[marker.end() :]
    candidates = []
    for part in re.split(r"(?:há\s+(?:cerca\s+de\s+)?\d+\s+\w+|Ver mais|Denunciar)", tail, flags=re.I):
        part = clean_text(part)
        if 25 <= len(part) <= 500 and not BRL_RE.search(part):
            candidates.append(part)
        if len(candidates) >= limit:
            break
    return candidates

def _similar_names(html_text, base_url):
    if not BeautifulSoup:
        return []
    soup = BeautifulSoup(html_text, "html.parser")
    names = []
    for anchor in soup.select("a[href]"):
        url = absolute_url(base_url, anchor.get("href"))
        text = clean_text(anchor.get_text(" "))
        if "/p/" in url and 15 <= len(text) <= 180 and not _similar_name_noise(text):
            names.append(text)
    return list(dict.fromkeys(names))[:20]

def _similar_name_noise(text):
    normalized = remove_accents(str(text or "").lower())
    noise_markers = (
        "boas vindas",
        "entre ou cadastre",
        "cadastre-se",
        "digite seu cep",
        "atendimento",
    )
    return any(marker in normalized for marker in noise_markers)

def _merge_jsonld_detail(row, html_text, product_url=""):
    for block in extract_jsonld(html_text):
        if not isinstance(block, dict) or block.get("@type") != "Product":
            continue
        # JSON-LD is useful for non-empty auxiliary values, but is not PDP
        # identity proof: shells and recommendation widgets can expose Product.
        block_name = clean_text(block.get("name"))
        block_sku = clean_text(block.get("sku"))
        main_name = _normalized_identity_name(row.get("retailer_sku_name"))
        jsonld_name = _normalized_identity_name(block_name)
        if main_name and jsonld_name and main_name != jsonld_name:
            continue
        expected_id = clean_text(sku_from_url(product_url)).casefold()
        if expected_id and block_sku and expected_id != block_sku.casefold():
            continue
        name_matches = bool(jsonld_name and (not main_name or jsonld_name == main_name))
        sku_matches = bool(
            expected_id
            and block_sku
            and expected_id == block_sku.casefold()
        )
        if not (name_matches or sku_matches):
            continue
        row["retailer_sku_name"] = row.get("retailer_sku_name") or block_name
        row["sku"] = row.get("sku") or block_sku
        offers = block.get("offers") if isinstance(block.get("offers"), dict) else {}
        if offers.get("price") and not row.get("final_sku_price"):
            row["final_sku_price"] = str(offers.get("price"))
        rating = block.get("aggregateRating") if isinstance(block.get("aggregateRating"), dict) else {}
        row["star_rating"] = row.get("star_rating") or clean_text(rating.get("ratingValue"))
        row["count_of_star_ratings"] = row.get("count_of_star_ratings") or clean_text(rating.get("ratingCount"))
        if row.get("retailer") != "Magalu":
            row["count_of_reviews"] = row.get("count_of_reviews") or clean_text(rating.get("reviewCount"))
        break


_NON_MAIN_DOM_MARKER_RE = re.compile(
    r"(?:recommend|recomend|similar|showcase|vitrine|carousel|carrossel|shelf|"
    r"cross\s*sell|related|sponsor|patrocin|product\s*card|compare|compar)"
)


def _is_non_main_dom_root(tag):
    if getattr(tag, "name", "") == "aside":
        return True
    values = []
    for name in (
        "id",
        "class",
        "data-testid",
        "data-component",
        "data-name",
        "aria-label",
    ):
        value = tag.get(name) if hasattr(tag, "get") else None
        if isinstance(value, (list, tuple)):
            values.extend(str(item) for item in value)
        elif value:
            values.append(str(value))
    marker_text = remove_accents(" ".join(values).lower())
    marker_text = re.sub(r"[^a-z0-9]+", " ", marker_text)
    if _NON_MAIN_DOM_MARKER_RE.search(marker_text):
        return True
    if getattr(tag, "name", "") in {"section", "article", "div"}:
        for heading in tag.find_all(
            ["h1", "h2", "h3", "h4", "h5", "h6"],
            recursive=False,
        ):
            heading_text = remove_accents(clean_text(heading.get_text(" ")).lower())
            if _NON_MAIN_DOM_MARKER_RE.search(heading_text):
                return True
    if getattr(tag, "name", "") in {"article", "li"}:
        link = tag.find("a", href=True)
        if link and "/p/" in str(link.get("href") or ""):
            return True
    return False


def _html_target_label_value_pairs(html_text, labels):
    """Return repeated DOM label/value pairs without crossing another target label."""
    if not html_text or not BeautifulSoup:
        return []
    wanted = {normalize_field_key(label) for label in labels if clean_text(label)}
    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup.select("script,style,noscript,template"):
        tag.decompose()
    for tag in list(soup.find_all(True)):
        if getattr(tag, "parent", None) is not None and _is_non_main_dom_root(tag):
            tag.decompose()
    pairs = []
    seen = set()

    known_spec_label = (
        r"(?:entradas?|mem[oó]ria|c[oó]digo|motor|sistema|pot[eê]ncia|voltagem|"
        r"tens[aã]o|capacidade|dimens[oõ]es|peso|frequ[eê]ncia|cor|modelo|marca|"
        r"garantia|conectividade|classifica[cç][aã]o|resolu[cç][aã]o|sensor|"
        r"desligamento|economia)"
    )

    def is_energy_semantic_label(value):
        key = normalize_field_key(value)
        return bool(re.search(r"(?:^|\s)(?:consumo|standby|stand\s+by)(?:\s|$)", key))

    def is_label_boundary(value, target_label=""):
        text = clean_text(value)
        if not text:
            return False
        current_is_energy = is_energy_semantic_label(target_label)
        normalized = normalize_field_key(text.rstrip(" :=-"))
        if normalized in wanted:
            if current_is_energy and is_energy_semantic_label(normalized):
                return False
            return True
        inline_label = re.match(r"^([^\d:]{2,80}?)\s*[:=]\s*\S", text, re.I)
        if inline_label:
            if current_is_energy and is_energy_semantic_label(inline_label.group(1)):
                return False
            return True
        return bool(re.match(rf"^{known_spec_label}\b(?:\s+\S.*)?$", text, re.I))

    def trim_next_general_label(value, target_label=""):
        text = clean_text(value)
        current_is_energy = is_energy_semantic_label(target_label)
        boundaries = []
        for match in re.finditer(
            r"\s+(?!(?:polegadas?|pol\.?|litros?|lts?|kg|kgs|kwh|wh|kw|watts?|w)\b)"
            r"(?P<label>[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ0-9 /()_-]{1,60}?)\s*[:=]\s*\S",
            text,
            re.I,
        ):
            if current_is_energy and is_energy_semantic_label(match.group("label")):
                continue
            boundaries.append(match.start())
        for match in re.finditer(
            rf"(?:[,;|]\s*|\s+)(?P<label>{known_spec_label})\b(?=\s+\S)",
            text,
            re.I,
        ):
            if current_is_energy and is_energy_semantic_label(match.group("label")):
                continue
            boundaries.append(match.start())
        if not boundaries:
            return text.rstrip(" ,;|")
        return clean_text(text[: min(boundaries)].rstrip(" ,;|"))

    def add(label, value):
        raw_label = clean_text(label).rstrip(" :=-")
        normalized_label = normalize_field_key(raw_label)
        raw_value = trim_next_general_label(value, normalized_label)
        if normalized_label not in wanted or not raw_value:
            return
        if is_label_boundary(raw_value, normalized_label):
            return
        key = (normalized_label, raw_value.casefold())
        if key not in seen:
            seen.add(key)
            pairs.append((raw_label, raw_value))

    def bounded_parts(tag, target_label=""):
        output = []
        for part in (clean_text(value) for value in tag.stripped_strings):
            if not part:
                continue
            if is_label_boundary(part, target_label):
                if output:
                    break
                return []
            output.append(part)
            if len(output) >= 6:
                break
        return output

    for row in soup.select("tr"):
        cells = row.find_all(["th", "td"], recursive=False)
        for index, cell in enumerate(cells[:-1]):
            label = clean_text(cell.get_text(" ", strip=True))
            normalized_label = normalize_field_key(label.rstrip(" :=-"))
            if normalized_label not in wanted:
                continue
            parts = bounded_parts(cells[index + 1], normalized_label)
            if parts:
                add(label, " ".join(parts))

    for term in soup.find_all("dt"):
        label = clean_text(term.get_text(" ", strip=True))
        normalized_label = normalize_field_key(label.rstrip(" :=-"))
        if normalized_label not in wanted:
            continue
        definition = term.find_next_sibling("dd")
        if definition:
            parts = bounded_parts(definition, normalized_label)
            if parts:
                add(label, " ".join(parts))

    for node in soup.find_all(string=True):
        raw = clean_text(node)
        if not raw:
            continue
        inline = re.match(r"^(.{1,80}?)\s*[:=]\s*(.+)$", raw)
        if inline and normalize_field_key(inline.group(1)) in wanted:
            add(inline.group(1), inline.group(2))
            continue
        if normalize_field_key(raw.rstrip(" :=-")) not in wanted:
            continue
        normalized_label = normalize_field_key(raw.rstrip(" :=-"))
        parent = getattr(node, "parent", None)
        if parent is None:
            continue
        for sibling in parent.find_next_siblings(limit=3):
            parts = bounded_parts(sibling, normalized_label)
            if parts:
                add(raw, " ".join(parts))
                break
            sibling_text = clean_text(sibling.get_text(" ", strip=True))
            if is_label_boundary(sibling_text, normalized_label):
                break
        else:
            container = getattr(parent, "parent", None)
            if container is None:
                continue
            strings = [clean_text(value) for value in container.stripped_strings]
            strings = [value for value in strings if value]
            try:
                position = strings.index(raw)
            except ValueError:
                continue
            value_parts = []
            for value in strings[position + 1 : position + 7]:
                if is_label_boundary(value, normalized_label):
                    break
                value_parts.append(value)
            if value_parts:
                add(raw, " ".join(value_parts))
    return pairs
