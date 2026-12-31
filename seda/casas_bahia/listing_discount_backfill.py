import argparse
import json
import re
from collections import Counter
from pathlib import Path

from seda.detail_publish import detail_consumer_guard
from seda.step00_config import OUTPUT_COLUMNS, read_csv, run_root, write_csv

from .destaque_api import fetch_discount_type


CANONICAL_COUPON_RE = re.compile(
    r"^USE\s+O\s+CUPOM\s+DESCONTO\s+\d+(?:[.,]\d+)?\s*%$",
    re.I,
)
AMBIGUOUS_DISCOUNT_RE = re.compile(
    r"\bcupom\b|\bcoupon\b|\d+(?:[.,]\d+)?\s*%\s*(?:de\s+desconto|discount(?:\s+off)?|off)\b",
    re.I,
)


def default_input():
    delivery_backfilled = run_root() / "output" / "final_output_delivery_backfilled.csv"
    if delivery_backfilled.exists():
        return str(delivery_backfilled)
    return str(run_root() / "output" / "final_output_enriched.csv")


def default_output():
    return str(run_root() / "output" / "final_output_badged.csv")


def run(args):
    from .browser_recovery import enabled
    from . import tv_coverage
    mode3 = enabled()
    rows = read_csv(args.input)
    stats = Counter(rows=len(rows))
    errors = []
    cache = {}
    limit = int(args.limit or 0)
    processed = 0
    failure_streak = 0

    for index, row in enumerate(rows, start=1):
        if mode3 and index > 1 and (index - 1) % 25 == 0:
            checkpoint = Path(args.output).with_suffix(".partial.csv")
            write_csv(checkpoint, rows, columns=list(rows[0].keys()) if rows else OUTPUT_COLUMNS)
        if limit and processed >= limit:
            stats.update(skipped_limit=1)
            continue
        if not args.force and not _needs_discount_type_backfill(row.get("discount_type")):
            stats.update(skipped_existing=1)
            continue
        sku_id = _sku_id(row)
        seller_id = _seller_id(row)
        if not sku_id or not seller_id:
            stats.update(skipped_missing_keys=1)
            continue
        processed += 1
        if mode3:
            print(f"[seda] casas discount {index}/{len(rows)} sku={sku_id} seller={seller_id} start", flush=True)
        cache_key = (sku_id, seller_id)
        cached = cache_key in cache
        if not cached:
            cache[cache_key] = fetch_discount_type(sku_id, seller_id, timeout=args.timeout)
        result = cache[cache_key]
        if mode3:
            print(f"[seda] casas discount {index}/{len(rows)} success={result.get('success')} "
                  f"status={result.get('status_code', 0)} error={result.get('error') or 'none'}", flush=True)
        if not result.get("success"):
            stats.update(failed=1)
            errors.append({"row": index, "sku_id": sku_id, "seller_id": seller_id, "error": result.get("error", "")})
            if not cached or not tv_coverage.enabled():
                failure_streak += 1
            if mode3 and failure_streak >= (tv_coverage.FAILURE_LIMIT if tv_coverage.enabled() else 3):
                stats.update(stopped_failure_streak=1, not_attempted_after_stop=len(rows) - index)
                break
            continue
        failure_streak = 0
        value = str(result.get("discount_type") or "").strip()
        if not value:
            stats.update(no_discount=1)
            if mode3:
                row["parse_status"] = _append_token(row.get("parse_status", ""), "discount_checked_no_value")
            continue
        row["discount_type"] = value
        row["fetch_method"] = _append_token(row.get("fetch_method", ""), result.get("method", "casas_bahia_destaque_api"))
        row["parse_status"] = _append_token(row.get("parse_status", ""), "discount_type_destaque_api")
        stats.update(updated=1)

    output = Path(args.output)
    write_csv(output, rows, columns=list(rows[0].keys()) if rows else OUTPUT_COLUMNS)
    manifest = {
        "input": args.input,
        "output": args.output,
        "stats": dict(stats),
        "errors": errors[:100],
    }
    manifest_path = output.with_suffix(".manifest.json")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def _sku_id(row):
    for key in ("retailer_sku_id", "idSku", "sku_id"):
        value = str(row.get(key) or "").strip()
        if value.isdigit():
            return value
    url_value = _sku_from_url(row.get("product_url", ""))
    if url_value:
        return url_value
    for key in ("item", "retailer_product_id"):
        value = str(row.get(key) or "").strip()
        if value.isdigit():
            return value
    return ""


def _seller_id(row):
    for key in ("seller_id", "lojista", "sellerId"):
        value = str(row.get(key) or "").strip()
        if value.isdigit():
            return value
    from .browser_recovery import enabled
    return "" if enabled() else "10037"


def _sku_from_url(url):
    match = re.search(r"/p/([^/?#]+)", str(url or ""))
    return match.group(1) if match and match.group(1).isdigit() else ""


def _append_token(value, token):
    tokens = [part for part in str(value or "").split("+") if part]
    if token not in tokens:
        tokens.append(token)
    return "+".join(tokens)


def _needs_discount_type_backfill(value):
    text = str(value or "").strip()
    if not text:
        return True
    if CANONICAL_COUPON_RE.fullmatch(text):
        return False
    return bool(AMBIGUOUS_DISCOUNT_RE.search(text))


def main():
    parser = argparse.ArgumentParser(description="Backfill Casas Bahia listing discount_type through the direct destaque API.")
    parser.add_argument("--input", default=default_input())
    parser.add_argument("--output", default=default_output())
    parser.add_argument("--timeout", type=int, default=0)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    root = run_root()
    with detail_consumer_guard(root):
        try:
            result = run(args)
        finally:
            from .browser_recovery import close_browser
            close_browser()
    print(json.dumps({"stats": result.get("stats", {}), "output": result.get("output", args.output)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
