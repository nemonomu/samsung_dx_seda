import csv
import hashlib
import json
import os
import re
import unicodedata
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qs, urlsplit

from .casas_bahia.sku_contract import casas_tv_sku_for_output
from .casas_bahia.ldy_sku_contract import (
    casas_ldy_short_for_output,
    casas_ldy_sku_for_output,
)
from .casas_bahia.last_known_db import (
    backfill_casas_bahia_last_known_fields,
    recovered_from_last_known_db as recovered_from_casas_last_known_db,
)
from .casas_bahia.ref_sku_contract import (
    casas_ref_short_for_output,
    casas_ref_sku_for_output,
)
from .common.translations import PRESERVE_TRANSLATION_FIELDS_KEY
from .detail_publish import detail_consumer_guard
from .magalu.last_known_db import (
    backfill_magalu_last_known_fields,
    recovered_from_last_known_db as recovered_from_magalu_last_known_db,
)

from .parsers import (
    format_brl,
    is_obviously_non_sku_magalu_value,
    is_appliance_spec_token,
    is_synthetic_magalu_sku_value,
    ldy_sku_short_version_from_text,
    ref_sku_short_version_from_text,
)
from .step00_config import (
    OUTPUT_COLUMNS,
    csv_header_contract_error,
    csv_rows_contract_error,
    product_identity,
    product_line,
    read_csv,
    run_root,
    write_csv,
)


DELIMITER = " ||| "

COMMON_FINAL_COLUMNS = [
    "country",
    "product",
    "item",
    "account_name",
    "page_type",
    "retailer_sku_name",
    "product_url",
    "original_sku_price",
    "final_sku_price",
    "savings",
    "sku_status",
    "discount_type",
    "delivery_availability",
    "pick_up_availability",
]

PRODUCT_EXTRA_COLUMNS = {
    "TV": ["sku", "screen_size", "estimated_annual_electricity_use", "model_year"],
    "REF": ["ref_refrigerator_type", "ref_capacity", "sku_short_version", "sku"],
    "LDY": ["ldy_loading_type", "ldy_color", "ldy_capacity", "sku_short_version", "sku"],
}

REVIEW_FINAL_COLUMNS = [
    "summarized_review_content",
    "retailer_sku_name_similar",
    "star_rating",
    "count_of_star_ratings",
    "count_of_reviews",
    "recommendation_intent",
    "detailed_review_content",
    "bsr_rank",
    "main_rank",
    "calendar_week",
    "crawl_strdatetime",
    "batch_id",
]

FINAL_OUTPUT_COLUMNS = COMMON_FINAL_COLUMNS + PRODUCT_EXTRA_COLUMNS["TV"] + REVIEW_FINAL_COLUMNS

def final_output_columns(product_line_value=None):
    line = (product_line_value or product_line()).strip().upper()
    extras = PRODUCT_EXTRA_COLUMNS.get(line, PRODUCT_EXTRA_COLUMNS["TV"])
    return COMMON_FINAL_COLUMNS + extras + REVIEW_FINAL_COLUMNS

def _active_retailer():
    raw = (os.getenv("SEDA_ACTIVE_RETAILER") or os.getenv("SEDA_RETAILERS") or "").strip().lower()
    return _canonical_retailer(raw) or raw

def _batch_id(now):
    prefix = "m" if _active_retailer() == "magalu" else "c"
    return f"{prefix}_{now.strftime('%Y%m%d_%H%M%S')}"

def main():
    root = run_root()
    with detail_consumer_guard(root):
        return _main(root)


def _main(root):
    source = _source_path(root)
    rows = read_csv(source)
    _validate_source_context(rows, source)
    _validate_internal_source_schema(rows, source)
    magalu_recovery_stats = None
    casas_recovery_stats = None
    if _active_retailer() == "magalu":
        magalu_recovery_stats = backfill_magalu_last_known_fields(
            rows,
            active_retailer="magalu",
            product_line_value=product_line(),
        )
    elif _active_retailer() == "casas_bahia":
        casas_recovery_stats = backfill_casas_bahia_last_known_fields(
            rows,
            active_retailer="casas_bahia",
            product_line_value=product_line(),
        )
    now = _run_datetime()
    output_rows = [_format_row(row, now) for row in rows]
    output = Path(os.getenv("SEDA_FINAL_OUTPUT_CSV", str(root / "output" / "final_output.csv")))
    columns = final_output_columns()
    write_csv(output, output_rows, columns=columns)
    _write_manifest(
        root,
        source,
        output,
        output_rows,
        now,
        magalu_last_known_db=magalu_recovery_stats,
        casas_bahia_last_known_db=casas_recovery_stats,
    )
    publish_listing_column_evidence(root, output_rows, now, _active_retailer())
    if _active_retailer() == "casas_bahia":
        from .casas_bahia.freight_evidence import record_output
        record_output(output, root=root, source_rows=rows, casas_only=True)
    print(f"[seda] wrote {output} rows={len(output_rows)}")

def _source_path(root):
    override = os.getenv("SEDA_FINAL_SOURCE_CSV", "").strip()
    if override:
        source = Path(override)
        if not source.is_file():
            raise FileNotFoundError(f"SEDA_FINAL_SOURCE_CSV does not exist: {source}")
        return source

    output_dir = root / "output"
    # These files are successive normal pipeline outputs.  A detail/backfill
    # rerun can make an upstream file newer than a stale downstream artifact,
    # so existence order alone is not a safe lineage signal.
    candidates = [
        output_dir / "final_output_badged.csv",
        output_dir / "final_output_delivery_backfilled.csv",
        output_dir / "final_output_enriched.csv",
    ]
    current_final = output_dir / "final_output.csv"
    if current_final.is_file() and _has_internal_columns(current_final):
        candidates.append(current_final)
    existing = [path for path in candidates if path.is_file()]
    if existing:
        targets_path = _detail_target_path(root)
        target_rows = read_csv(targets_path)
        if not target_rows:
            raise RuntimeError(f"final_source_contract_missing_targets:{targets_path}")
        priority = {path.name: len(candidates) - index for index, path in enumerate(candidates)}
        valid = []
        invalid = []
        targets_mtime = targets_path.stat().st_mtime_ns
        for path in existing:
            if path.stat().st_mtime_ns < targets_mtime:
                invalid.append(f"{path.name}:older_than_targets")
                continue
            header_error = csv_header_contract_error(path, OUTPUT_COLUMNS)
            if header_error:
                invalid.append(f"{path.name}:{header_error}")
                continue
            error = _source_completeness_error(target_rows, read_csv(path))
            if error:
                invalid.append(f"{path.name}:{error}")
            else:
                valid.append(path)
        if not valid:
            raise RuntimeError(f"final_source_no_complete_candidate:{';'.join(invalid)}")
        return max(valid, key=lambda path: (path.stat().st_mtime_ns, priority[path.name]))

    return _detail_target_path(root)


def _detail_target_path(root):
    return Path(
        os.getenv(
            "SEDA_DETAIL_TARGET_CSV",
            str(Path(root) / "output" / "seda_final_targets.csv"),
        )
    )


def _detail_source_identity(row):
    return (
        str(row.get("item") or ""),
        str(row.get("product_url") or ""),
    )


def _source_completeness_error(target_rows, candidate_rows):
    if not candidate_rows:
        return "empty"
    if len(candidate_rows) != len(target_rows):
        return f"row_count:{len(candidate_rows)}!={len(target_rows)}"
    expected = [_detail_source_identity(row) for row in target_rows]
    actual = [_detail_source_identity(row) for row in candidate_rows]
    if actual != expected:
        mismatch = next(
            (
                index
                for index, (expected_id, actual_id) in enumerate(zip(expected, actual))
                if expected_id != actual_id
            ),
            0,
        )
        return f"identity_at:{mismatch}:actual={actual[mismatch]!r}:expected={expected[mismatch]!r}"
    return csv_rows_contract_error(candidate_rows, OUTPUT_COLUMNS)


def _validate_internal_source_schema(rows, source):
    error = csv_rows_contract_error(rows, OUTPUT_COLUMNS)
    if error:
        raise RuntimeError(f"final_source_schema_invalid:{error}:source={source}")
    header_error = csv_header_contract_error(source, OUTPUT_COLUMNS)
    if header_error:
        raise RuntimeError(
            f"final_source_schema_invalid:{header_error}:source={source}"
        )


def _validate_source_context(rows, source):
    if not rows:
        raise RuntimeError(f"final_source_empty:{source}")
    expected_line = str(os.getenv("SEDA_PRODUCT_LINE") or "").strip().upper()
    if expected_line not in PRODUCT_EXTRA_COLUMNS:
        raise RuntimeError(f"final_env_product_line_missing_or_unknown:{expected_line or 'blank'}")
    expected_retailer = _canonical_retailer(_active_retailer())
    if not expected_retailer:
        raise RuntimeError(f"final_env_retailer_missing_or_unknown:{_active_retailer() or 'blank'}")

    for index, row in enumerate(rows, start=1):
        actual_line = str(row.get("product_line") or row.get("product") or "").strip().upper()
        if not actual_line:
            raise RuntimeError(f"final_source_product_line_missing:row={index}:source={source}")
        if actual_line not in PRODUCT_EXTRA_COLUMNS:
            raise RuntimeError(f"final_source_product_line_unknown:row={index}:value={actual_line}:source={source}")
        if actual_line != expected_line:
            raise RuntimeError(
                f"final_source_product_line_mismatch:env={expected_line}:row={index}:value={actual_line}:source={source}"
            )

        retailer_value = str(row.get("retailer") or row.get("account_name") or "").strip()
        if not retailer_value:
            raise RuntimeError(f"final_source_retailer_missing:row={index}:source={source}")
        actual_retailer = _canonical_retailer(retailer_value)
        if not actual_retailer:
            raise RuntimeError(
                f"final_source_retailer_unknown:row={index}:value={retailer_value}:source={source}"
            )
        if actual_retailer != expected_retailer:
            raise RuntimeError(
                "final_source_retailer_mismatch:"
                f"env={expected_retailer}:row={index}:value={actual_retailer}:source={source}"
            )


def _canonical_retailer(value):
    normalized = re.sub(r"[^a-z]", "", str(value or "").lower())
    if normalized in {"magalu", "magazineluiza"}:
        return "magalu"
    if normalized in {"casasbahia", "casasbahiacombr"}:
        return "casas_bahia"
    return ""


def _has_internal_columns(path):
    try:
        with Path(path).open("r", encoding="utf-8-sig", newline="") as f:
            fieldnames = csv.DictReader(f).fieldnames or []
    except OSError:
        return False
    return "product_line" in fieldnames or "retailer" in fieldnames

def _run_datetime():
    raw = os.getenv("SEDA_CRAWL_STRDATETIME", "").strip()
    if raw:
        return datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
    return datetime.now().replace(microsecond=0)

def _format_row(row, now):
    item = _item_from_url(row.get("product_url", ""))
    sku = _sku_for_output(row, item)
    item_for_output = row.get("item") or item
    if (
        not item_for_output
        and not (
            _active_retailer() == "casas_bahia"
            and product_line() == "TV"
        )
    ):
        item_for_output = sku
    original_sku_price = _price_for_output(row.get("original_sku_price", ""))
    final_sku_price = _price_for_output(row.get("final_sku_price", ""))
    from .casas_bahia.mode3_prices import pending as mode3_price_pending
    price_held = _is_casas_bahia_row(row) and mode3_price_pending(row)
    if price_held:
        original_sku_price = final_sku_price = ""
    if original_sku_price and final_sku_price and _prices_equal(original_sku_price, final_sku_price):
        original_sku_price = ""
    formatted = {
        "country": "SEDA",
        "product": product_line(),
        "item": item_for_output,
        "account_name": _account_name_for_output(row),
        "page_type": _page_type(row),
        "retailer_sku_name": row.get("retailer_sku_name", ""),
        "product_url": row.get("product_url", ""),
        "original_sku_price": original_sku_price,
        "final_sku_price": final_sku_price,
        "savings": "" if price_held else _savings_for_output(row),
        "sku_status": row.get("sku_status", ""),
        "discount_type": _discount_type_for_output(row.get("discount_type", "")),
        "delivery_availability": _delivery_for_output(row),
        "pick_up_availability": _pickup_for_output(row),
        "sku": sku,
        "screen_size": _screen_size_for_output(row),
        "estimated_annual_electricity_use": _energy_use_for_output(row),
        "model_year": row.get("model_year", ""),
        "ref_refrigerator_type": row.get("ref_refrigerator_type", ""),
        "ref_capacity": row.get("ref_capacity", ""),
        "ldy_loading_type": row.get("ldy_loading_type", ""),
        "ldy_color": row.get("ldy_color", ""),
        "ldy_capacity": row.get("ldy_capacity", ""),
        "sku_short_version": _sku_short_version_for_output(row, sku),
        "summarized_review_content": _summary_for_output(row.get("summarized_review_content", "")),
        "retailer_sku_name_similar": _join_values(row.get("retailer_sku_name_similar", ""), filter_noise=True),
        "star_rating": _star_rating_for_output(row.get("star_rating", "")),
        "count_of_star_ratings": _count_metric_for_output(row.get("count_of_star_ratings", "")),
        "count_of_reviews": _count_metric_for_output(
            row.get("count_of_reviews", ""),
            preserve_blank=_magalu_review_count_failed(row),
        ),
        "recommendation_intent": _recommendation_for_output(row.get("recommendation_intent", "")),
        "detailed_review_content": _join_reviews(row.get("detailed_review_content", "")),
        "bsr_rank": row.get("bsr_rank", ""),
        "main_rank": row.get("main_rank", ""),
        "calendar_week": f"w{now.isocalendar().week}",
        "crawl_strdatetime": now.strftime("%Y-%m-%d %H:%M:%S"),
        "batch_id": _batch_id(now),
    }
    preserve_translation = tuple(
        field
        for field in ("ref_refrigerator_type", "ldy_loading_type")
        if _recovered_from_any_last_known_db(row, field)
    )
    if preserve_translation:
        formatted[PRESERVE_TRANSLATION_FIELDS_KEY] = preserve_translation
    return formatted


def _delivery_for_output(row):
    text = str(row.get("delivery_availability") or "").strip()
    if _is_casas_bahia_row(row) and "calculo de frete apresentou problemas" in _ascii_key(text):
        return ""
    return text

def _ascii_key(value):
    text = str(value or "").lower()
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")

def _energy_use_for_output(row):
    return str(row.get("estimated_annual_electricity_use") or "").strip()


def _screen_size_for_output(row):
    value = row.get("screen_size", "")
    if _recovered_from_any_last_known_db(row, "screen_size"):
        return str(value or "").strip()
    if product_line() != "TV":
        return value
    text = str(value or "").strip()
    if not text:
        return ""
    match = re.fullmatch(
        r"(?P<size>\d{2,3})\s*(?:\x22|\x27{2}|polegadas?|pol\.?)?",
        text,
        re.I,
    )
    if not match:
        return value
    return f"{match.group('size')} inches"

def _sku_for_output(row, item):
    line = product_line()
    if _active_retailer() == "casas_bahia":
        if line == "TV":
            if recovered_from_casas_last_known_db(row, "sku"):
                return str(row.get("sku") or "").strip()
            return casas_tv_sku_for_output(row, item)
        if line == "REF":
            return casas_ref_sku_for_output(row, item)
        if line == "LDY":
            return casas_ldy_sku_for_output(row, item)
    sku = str(row.get("sku") or "").strip()
    if not sku:
        return ""
    if recovered_from_magalu_last_known_db(row, "sku"):
        return sku
    trusted_tv_reference = (
        _is_magalu_row(row)
        and line == "TV"
        and "sku_factsheet_reference_recovered"
        in str(row.get("parse_status") or "").split("+")
    )
    if (
        _is_magalu_row(row)
        and line in {"REF", "LDY"}
        and is_appliance_spec_token(sku)
    ):
        return ""
    if _is_magalu_row(row) and is_obviously_non_sku_magalu_value(sku):
        return ""
    if item and sku == item and not trusted_tv_reference:
        return ""
    if _is_synthetic_sku(row, sku) and not trusted_tv_reference:
        return ""
    return sku

def _is_synthetic_sku(row, sku):
    if not _is_magalu_row(row):
        return False
    return is_synthetic_magalu_sku_value(sku)

def _sku_short_version_for_output(row, resolved_sku=""):
    line = product_line()
    if _active_retailer() == "magalu" and line in {"REF", "LDY"}:
        return ""
    if line == "LDY" and _active_retailer() == "casas_bahia":
        return casas_ldy_short_for_output(row, resolved_sku)
    if line == "REF" and _active_retailer() == "casas_bahia":
        return casas_ref_short_for_output(row, resolved_sku)
    value = str(row.get("sku_short_version") or "").strip()
    if value:
        return value
    name = row.get("retailer_sku_name", "")
    if line == "REF":
        return ref_sku_short_version_from_text(name)
    if line == "LDY":
        return ldy_sku_short_version_from_text(name)
    return ""

def _price_for_output(value):
    text = str(value or "").strip()
    if not text:
        return ""
    if re.fullmatch(r"R\$\d{1,3}(?:\.\d{3})*,\d{2}", text):
        return text
    if re.fullmatch(r"\d+(?:\.\d{1,2})?", text):
        return format_brl(text)
    return text

def _prices_equal(left, right):
    left_number = _price_number(left)
    right_number = _price_number(right)
    if left_number is None or right_number is None:
        return str(left or "").strip() == str(right or "").strip()
    return left_number == right_number

def _price_number(value):
    text = str(value or "").strip()
    if not text:
        return None
    text = re.sub(r"[^\d,.\-]", "", text)
    if not text:
        return None
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    try:
        return round(float(text), 2)
    except ValueError:
        return None

def _savings_for_output(row):
    if _is_magalu_row(row):
        return ""
    text = str(row.get("savings") or "").strip()
    if not text:
        return ""
    baixou = re.search(r"baixou\s+(-?\d+(?:[.,]\d+)?)%", text, re.I)
    if baixou:
        return f"Baixou {baixou.group(1).replace(',', '.')}%"
    percent = re.fullmatch(r"(\d+(?:[.,]\d+)?)%", text)
    if percent and _is_casas_bahia_row(row):
        return f"Baixou {percent.group(1).replace(',', '.')}%"
    return text

def _pickup_for_output(row):
    if _is_magalu_row(row) and product_line() != "TV":
        return ""
    return row.get("pick_up_availability", "")

def _discount_type_for_output(value):
    text = str(value or "").strip()
    if not text:
        return ""
    percent_discount = re.fullmatch(r"(\d+(?:[.,]\d+)?)%\s*(?:OFF|discount(?:\s+off)?)", text, re.I)
    if percent_discount:
        return f"{percent_discount.group(1).replace(',', '.')}% discount off"
    percent_desconto = re.fullmatch(r"(\d+(?:[.,]\d+)?)%\s*(?:de\s+)?desconto", text, re.I)
    if percent_desconto:
        return f"{percent_desconto.group(1).replace(',', '.')}% discount off"
    return text

def _is_casas_bahia_row(row):
    retailer = str(row.get("retailer") or row.get("account_name") or "").lower()
    url = str(row.get("product_url") or "").lower()
    return "casas" in retailer or "casasbahia.com.br" in url

def _is_magalu_row(row):
    retailer = str(row.get("retailer") or row.get("account_name") or "").lower()
    url = str(row.get("product_url") or "").lower()
    return "magalu" in retailer or "magazineluiza.com.br" in url

def _account_name_for_output(row):
    retailer = row.get("retailer") or row.get("account_name", "")
    canonical = _canonical_retailer(retailer)
    if canonical == "magalu" or _is_magalu_row(row):
        return "Magalu"
    if canonical == "casas_bahia" or _is_casas_bahia_row(row):
        return "CasasBahia"
    return retailer

def _page_type(row):
    if row.get("main_rank"):
        return "main"
    if row.get("bsr_rank"):
        return "bsr"
    return row.get("page_type", "")

def _star_rating_for_output(value):
    text = str(value or "").strip()
    if not text or text.lower() in {"none", "null", "nan"}:
        return "0"
    try:
        number = float(text.replace(",", "."))
    except ValueError:
        return text
    number = round(number, 1)  # ratings are reported to one decimal place
    if number == 0:
        return "0"
    if number.is_integer():
        return str(int(number))
    return f"{number:g}"

def _count_metric_for_output(value, preserve_blank=False):
    text = str(value or "").strip()
    if not text or text.lower() in {"none", "null", "nan"}:
        return "" if preserve_blank else "0"
    normalized = re.sub(r"[^\d,.-]", "", text)
    if not normalized:
        return "" if preserve_blank else "0"
    if "," in normalized:
        normalized = normalized.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+", normalized):
        normalized = normalized.replace(".", "")
    try:
        number = float(normalized)
    except ValueError:
        return "" if preserve_blank else text
    if preserve_blank and number < 0:
        return ""
    if number == 0:
        return "0"
    if number.is_integer():
        return str(int(number))
    return f"{number:g}"


def _magalu_review_count_failed(row):
    if not _is_magalu_row(row):
        return False
    return any(
        token.startswith("reviews_graphql_failed:")
        for token in str(row.get("parse_status") or "").split("+")
    )

def _summary_for_output(value):
    text = _join_values(value)
    if _is_synthetic_review_summary(text):
        return ""
    return text

def _is_synthetic_review_summary(text):
    return bool(re.search(r"(?:^|\s\|\|\|\s)(?:Average rating|Star ratings|Comments):", str(text or ""), re.I))

def _recommendation_for_output(value):
    text = str(value or "").strip()
    match = re.match(r"^(\d+(?:[.,]\d+)?)%(.*)$", text)
    if not match:
        return text
    try:
        percent = int(float(match.group(1).replace(",", ".")))
    except ValueError:
        return text
    return f"{percent}%{match.group(2)}"

def _join_reviews(value):
    values = [item for item in _as_review_list(value) if _review_body_present(item)]
    if not values:
        return ""
    if len(values) == 1 and str(values[0]).strip().lower().startswith("review1 -"):
        return str(values[0]).strip()
    return DELIMITER.join(f"review{index} - {text}" for index, text in enumerate(values, start=1))

def _review_body_present(value):
    text = str(value or "").strip()
    if not text:
        return False
    return not re.fullmatch(r"review\d+\s*-\s*", text, re.I)

def _join_values(value, filter_noise=False):
    values = _as_list(value)
    if filter_noise:
        values = [value for value in values if not _value_noise(value)]
    return DELIMITER.join(values)

def _value_noise(value):
    normalized = str(value or "").strip().lower()
    noise_markers = (
        "boas vindas",
        "entre ou cadastre",
        "cadastre-se",
        "digite seu cep",
        "atendimento",
    )
    return any(marker in normalized for marker in noise_markers)

def _as_list(value):
    if value in (None, ""):
        return []
    text = str(value).strip()
    if not text:
        return []
    if DELIMITER in text:
        return [part.strip() for part in text.split(DELIMITER) if part.strip()]
    try:
        parsed = json.loads(text)
    except ValueError:
        return [text]
    if isinstance(parsed, list):
        return [_stringify(item) for item in parsed if _stringify(item)]
    if isinstance(parsed, dict):
        return [_stringify(parsed)]
    return [_stringify(parsed)]

def _as_review_list(value):
    if value in (None, ""):
        return []
    text = str(value).strip()
    if not text:
        return []
    if DELIMITER in text:
        return [part.strip() for part in text.split(DELIMITER)]
    try:
        parsed = json.loads(text)
    except ValueError:
        return [text]
    if isinstance(parsed, list):
        return [_stringify_review(item) for item in parsed]
    if isinstance(parsed, dict):
        return [_stringify(parsed)]
    return [_stringify_review(parsed)]

def _stringify(value):
    if value in (None, ""):
        return ""
    if isinstance(value, dict):
        for key in ("name", "title", "description", "text", "reviewBody", "summary"):
            if value.get(key):
                return str(value[key]).strip()
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value).strip()

def _stringify_review(value):
    if value is None:
        return ""
    if isinstance(value, dict):
        return _stringify(value)
    return str(value).strip()

def _item_from_url(url):
    parts = [part for part in str(url or "").split("/") if part]
    try:
        index = parts.index("p")
    except ValueError:
        return ""
    return parts[index + 1] if len(parts) > index + 1 else ""

def publish_listing_column_evidence(root, rows, now, retailer):
    folder = os.getenv('DX_COLUMN_EVIDENCE_DIR')
    if not folder or retailer not in {'magalu', 'casas_bahia'}:
        return
    batch = _batch_id(now)
    day = now.date().isoformat()
    line = product_line()
    retailer_name = 'Magalu' if retailer == 'magalu' else 'Casas Bahia'
    relative = Path('SEDA') / line / retailer.replace('_', '-') / day / (batch + '.json')
    try:
        path = root / 'main' / 'parsed' / 'main_occurrences.csv'
        manifest_path = root / 'main' / 'manifest.json'
        manifest = json.loads(manifest_path.read_bytes())
        selected = root / 'output' / 'seda_main_targets.csv'
        receipt = json.loads(selected.with_suffix('.column-source.json').read_bytes())
        captured = path.read_bytes()
        stage_hash = hashlib.sha256(captured).hexdigest()
        if (not isinstance(manifest, dict) or not isinstance(receipt, dict)
                or receipt.get('input_sha256') != stage_hash
                or receipt.get('selection_sha256') != hashlib.sha256(selected.read_bytes()).hexdigest()):
            return
        stage_rows = list(csv.DictReader(captured.decode('utf-8-sig').splitlines(keepends=True)))
        if (manifest.get('complete') is not True or manifest.get('retailers') != [retailer]
                or not manifest.get('output_path') or Path(manifest['output_path']).resolve() != path.resolve()
                or manifest.get('rows') != len(stage_rows)
                or max(path.stat().st_mtime_ns, manifest_path.stat().st_mtime_ns) > selected.stat().st_mtime_ns):
            return
        sponsored = {}
        seen = set()
        for row in stage_rows:
            label = str(row.get('sku_status') or '').strip()
            seller = str(row.get('seller_id') or '').strip()
            url = row.get('product_url')
            key = product_identity(row)
            if retailer == 'casas_bahia':
                if key in seen:
                    continue
                seen.add(key)
                label = row.get('column_source_quote') or ''
            try:
                observed_at = datetime.fromisoformat(row.get('column_observed_at') or '')
            except ValueError:
                continue
            if (row.get('retailer') == retailer_name and label
                    and url and observed_at.utcoffset() is not None
                    and (retailer == 'casas_bahia' or (seller and label.casefold() in {'sponsored', 'patrocinado'}))):
                sponsored.setdefault(key, (label, seller, observed_at.isoformat(), url))
        observations = []
        for row in rows:
            match = sponsored.get(product_identity(row))
            if _canonical_retailer(row.get('account_name')) != retailer or not row.get('item') or not match:
                continue
            label, seller, observed_at, observed_url = match
            if retailer == 'magalu' and parse_qs(urlsplit(row['product_url']).query).get('seller_id') != [seller]:
                continue
            if retailer == 'casas_bahia' and (not row.get('main_rank') or row['product_url'] != observed_url):
                continue
            observations.append({'stage': 'listing_before_selection', 'field': 'sku_status', 'value': 'Sponsored',
                                 'quote': label, 'item': row['item'], 'product_url': row['product_url'],
                                 **({'seller_id': seller} if retailer == 'magalu' else {}),
                                 'observed_at': observed_at, 'stage_sha256': stage_hash,
                                 'observed_product_url': observed_url})
        if not observations:
            return
        payload = json.dumps({'country': 'SEDA', 'retailer': retailer_name, 'product': line, 'batch_id': batch,
                              'data_date': day, 'observations': observations}, ensure_ascii=False).encode('utf-8')
        targets = [Path(folder) / relative]
        if os.getenv('SEDA_S3_DEST', '').strip():
            targets.append(root / 's3' / 'column-evidence' / relative)
        for target in targets:
            temporary = None
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                with NamedTemporaryFile(dir=target.parent, delete=False) as pending:
                    temporary = Path(pending.name)
                    pending.write(payload)
                try:
                    os.link(temporary, target)
                except FileExistsError:
                    if target.read_bytes() != payload:
                        target.with_suffix('.invalid').touch(exist_ok=True)
                        print('[seda] column evidence invalidated after batch replacement')
            except OSError as exc:
                print(f'[seda] column evidence unavailable: {type(exc).__name__}')
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
    except (KeyError, OSError, TypeError, ValueError, csv.Error) as exc:
        print(f'[seda] column evidence unavailable: {type(exc).__name__}')


def _write_manifest(
    root,
    source,
    output,
    rows,
    now,
    magalu_last_known_db=None,
    casas_bahia_last_known_db=None,
):
    main_count = sum(1 for row in rows if row.get("main_rank"))
    bsr_count = sum(1 for row in rows if row.get("bsr_rank"))
    payload = {
        "source": str(source),
        "output": str(output),
        "rows": len(rows),
        "main_rank_rows": main_count,
        "bsr_rank_rows": bsr_count,
        "calendar_week": f"w{now.isocalendar().week}",
        "crawl_strdatetime": now.strftime("%Y-%m-%d %H:%M:%S"),
        "batch_id": _batch_id(now),
    }
    if magalu_last_known_db is not None:
        payload["magalu_last_known_db"] = magalu_last_known_db or {
            "enabled": False,
            "eligible_rows": 0,
            "queried_items": 0,
            "history_rows": 0,
            "recovered_rows": 0,
            "recovered_fields": {},
            "error": "",
        }
    if casas_bahia_last_known_db is not None:
        payload["casas_bahia_last_known_db"] = (
            casas_bahia_last_known_db
            or {
                "enabled": False,
                "eligible_rows": 0,
                "queried_items": 0,
                "history_rows": 0,
                "recovered_rows": 0,
                "recovered_fields": {},
                "error": "",
            }
        )
    manifest_override = os.getenv("SEDA_FINAL_MANIFEST_JSON", "").strip()
    if manifest_override:
        path = Path(manifest_override)
    else:
        output_path = Path(output)
        path = output_path.with_name(f"{output_path.stem}.manifest.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _recovered_from_any_last_known_db(row, field):
    return (
        recovered_from_magalu_last_known_db(row, field)
        or recovered_from_casas_last_known_db(row, field)
    )


if __name__ == "__main__":
    main()
