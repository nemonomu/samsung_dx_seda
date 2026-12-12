"""Best-effort freight evidence. Never receives request headers or credentials.

Only allowlisted fields from the freight JSON are retained, not full proxy
responses, HTML, cookies or URLs. This module never decides whether to collect.
"""
import csv
import json
import os
import re
import threading
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path


_lock = threading.Lock()
_warned = False
_DEADLINES = ("formattedDeadlineDelivery", "deliveryDateDetailed", "deadline", "description")
_OPTION_FIELDS = ("id", "name", *_DEADLINES, "deliveryDate", "initialText", "unitTime")
_SOURCES = {"requests", "curl_cffi", "zenrows_xhr", "cdp_fetch", "native_xhr"}


def enabled():
    return os.getenv("SEDA_CASAS_BAHIA_FREIGHT_EVIDENCE", "1").lower() not in {"0", "false", "off", "no"}


def _warning():
    global _warned
    if not _warned:
        _warned = True
        try:
            print("[casas_freight] evidence_write_failed collection_unchanged=true", flush=True)
        except Exception:
            pass


def _root(root=None):
    if root is None:
        from seda.step00_config import run_root
        root = run_root()
    return Path(root)


def _id(value):
    value = str(value or "")
    return value if re.fullmatch(r"\d{1,20}", value) else ""


def _text(value):
    # Do not stringify arbitrary objects: unknown nested fields are not evidence.
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if not isinstance(value, str):
        return "[unsupported_type]"
    # Defensive redaction does not read the environment or any secret value.
    if re.search(r"https?://|api[_-]?key|authorization|bearer\s|cookie|password|access[_-]?token", value, re.I):
        return "[redacted_sensitive_text]"
    return value


def _append(event, root=None):
    run_directory = _root(root)
    directory = run_directory / "detail" / "trace"
    directory.mkdir(parents=True, exist_ok=True)
    line = os.getenv("SEDA_PRODUCT_LINE", "").lower()
    mode = os.getenv("SEDA_CASAS_BAHIA_LISTING_MODE", "1")
    receipt = os.getenv("SEDA_COLLECTION_RECEIPT_ID", "")
    event = {"schema": 1, "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
             "run_date": run_directory.name if re.fullmatch(r"\d{8}", run_directory.name) else None,
             "product_line": line if line in {"tv", "ref", "ldy"} else None,
             "listing_mode": mode if mode in {"1", "1-1", "2", "3", "4"} else None,
             "collection_receipt_id": receipt if re.fullmatch(r"[a-fA-F0-9-]{32,36}", receipt) else None,
             "process_id": os.getpid(), **event}
    # Files are process-specific; a lock prevents interleaved thread writes.
    with _lock, (directory / f"freight_evidence_{os.getpid()}.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n")


def _options(value, path="$", candidate=False):
    """Include incomplete options too; diagnostics must explain missing fields."""
    if isinstance(value, list):
        for index, item in enumerate(value):
            yield from _options(item, f"{path}[{index}]", candidate=True)
    elif isinstance(value, dict):
        if candidate or any(key in value for key in _OPTION_FIELDS):
            yield path, value
        for key in ("options", "freights", "items", "deliveries", "shippingOptions"):
            if value.get(key):
                yield from _options(value[key], f"{path}.{key}", candidate=True)


def record_response(*, source, sku_id="", seller_id="", zipcode="", status_code=0,
                    attempt=None, data=None, text=None, accepted=None, detail=None,
                    root=None, reason="", request_id=None):
    """Observe an existing response; failures never escape into collection.

    accepted=None means observation only, not that a successful HTTP response was
    admitted. delivery_translation_preview is explicitly NOT the written output.
    """
    try:
        if not enabled():
            return None
        from .detail_api import (_freight_detail, _is_normal_delivery_option, _normalize_ascii,
                                 _known_text, _is_freight_calculation_error)
        from seda.common.translations import translate_value

        parse_status = "json"
        if data is None:
            try:
                data = json.loads(text) if text else None
                if data is None:
                    parse_status = "no_body"
            except (ValueError, TypeError):
                parse_status = "invalid_json"
        response = data if isinstance(data, dict) else {}
        options = []
        for index, (path, option) in enumerate(_options(data)):
            name = _normalize_ascii(str(option.get("name") or "").strip())
            kind = ("pickup" if any(word in name for word in ("retira", "withdraw", "pickup"))
                    else "delivery" if _is_normal_delivery_option(name) else "ignored")
            field = next((key for key in _DEADLINES if option.get(key)), None)
            parseable = bool(option.get("name") and field)
            options.append({"option_index": index, "json_path": path,
                            "classification": kind if parseable else "incomplete_option",
                            "raw": {key: _text(option[key]) for key in _OPTION_FIELDS if key in option},
                            "selected_deadline_field": field if parseable else None,
                            "selected_deadline_raw": _text(option.get(field)) if parseable else None})
        parsed = detail if isinstance(detail, dict) else _freight_detail(data)
        delivery = parsed.get("delivery_availability", "")
        error = response.get("error")
        message = error.get("message") if isinstance(error, dict) else None
        message_key = _normalize_ascii(message) if isinstance(message, str) else ""
        classification = ("technical_error" if "timeout" in message_key or "calculo de frete apresentou problemas" in message_key
                          else "error_message" if message else "delivery_options" if options else "empty")
        error_used = bool(_known_text(message)) and not _is_freight_calculation_error(_known_text(message))
        origin = ("options" if any(option['classification'] == 'delivery' for option in options)
                  else "error.message" if error_used and delivery else "pickup_only_default" if delivery else "none")
        expected_sku, expected_seller = _id(sku_id), _id(seller_id)
        actual_sku, actual_seller = _id(response.get("skuId")), _id(response.get("sellerId"))
        event_id = request_id or uuid.uuid4().hex
        _append({"event": "response", "request_id": event_id,
                 "source": source if source in _SOURCES else "other",
                 "attempt": attempt if isinstance(attempt, int) else None,
                 "sku_id": expected_sku, "seller_id": expected_seller,
                 "zipcode": zipcode if isinstance(zipcode, str) and re.fullmatch(r"\d{5}-?\d{3}", zipcode) else "",
                 "status_code": status_code if isinstance(status_code, int) else None,
                 "response_sku_id": actual_sku, "response_seller_id": actual_seller,
                 "sku_matches": actual_sku == expected_sku if actual_sku and expected_sku else None,
                 "seller_matches": actual_seller == expected_seller if actual_seller and expected_seller else None,
                 "parse_status": parse_status, "classification": classification,
                 "reason": reason if reason in {"request_exception", "body_read_error", "proxy_failed", "missing_xhr", "invalid_json", "not_admitted"} else "",
                 "collection_accepted": accepted if isinstance(accepted, bool) else None,
                 "options": options, "error_message_raw": _text(message),
                 "delivery_value_source": origin,
                 "delivery_parsed": _text(delivery),
                 "delivery_translation_preview": _text(translate_value("delivery_availability", delivery))}, root)
        return event_id
    except Exception:
        _warning()
        return None


def record_application(item, before, after, *, applied):
    try:
        if enabled():
            _append({"event": "application", "request_id": item.get("_freight_evidence_id"),
                     "sku_id": _id(item.get("sku_id")), "seller_id": _id(item.get("seller_id")),
                     "applied": bool(applied), "delivery_before": _text(before), "delivery_after": _text(after)})
    except Exception:
        _warning()


def record_output(path, *, root=None, source_rows=None, casas_only=False):
    """Read only a successfully written CSV; never infer final text by retranslating."""
    try:
        if not enabled():
            return
        path = Path(path)
        if root is None and path.parent.name == "output":
            root = path.parent.parent
        found = False
        with path.open(encoding="utf-8-sig", newline="") as handle:
            for index, row in enumerate(csv.DictReader(handle)):
                retailer = re.sub(r"[^a-z]", "", (row.get("account_name") or row.get("retailer") or "").lower())
                if not casas_only and retailer != "casasbahia":
                    continue
                # The publisher formats rows in source order. Do not collapse
                # repeated URLs into one seller when diagnosing custom input.
                source = row
                if isinstance(source_rows, (list, tuple)) and index < len(source_rows):
                    candidate = source_rows[index]
                    if row.get("product_url") and candidate.get("product_url") == row["product_url"]:
                        source = candidate
                match = re.search(r"/p/(\d+)(?:[/?#]|$)", row.get("product_url", ""))
                _append({"event": "csv_written", "output_file": path.name,
                         "sku_id": match.group(1) if match else _id(row.get("item")),
                         "seller_id": _id(source.get("seller_id")),
                         "crawl_strdatetime": _text(row.get("crawl_strdatetime", "")),
                         "source_delivery": _text(source.get("delivery_availability", "")),
                         "delivery_written": _text(row.get("delivery_availability", ""))}, root)
                found = True
        if found:
            write_bundle(root)
    except Exception:
        _warning()


def write_bundle(root=None):
    """Separate detail bundle; listing ZIPs precede freight collection."""
    try:
        if not enabled():
            return
        directory = _root(root) / "detail" / "trace"
        files = sorted(directory.glob("freight_evidence_*.jsonl"))
        if not files:
            return
        temporary = directory / f".freight_evidence_{uuid.uuid4().hex}.tmp"
        try:
            with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
                for path in files:
                    archive.write(path, arcname=path.name)
            temporary.replace(directory / "freight_evidence.zip")
        finally:
            temporary.unlink(missing_ok=True)
    except Exception:
        _warning()
