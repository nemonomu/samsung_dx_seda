import hashlib
import os

from .step00_config import (
    OUTPUT_COLUMNS, keep_magalu_listing_sponsorship, product_identity, read_csv, run_root, write_csv, write_json,
)


def evidence_digest(path):
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def main():
    root = run_root()
    target_size = int(os.getenv("SEDA_TARGET_SIZE", "300"))
    source = root / "main" / "parsed" / "main_occurrences.csv"
    capture_enabled = bool(os.getenv('DX_COLUMN_EVIDENCE_DIR'))
    source_hash = evidence_digest(source) if capture_enabled else None
    rows = read_csv(source)
    selected = []
    seen = {}
    for row in rows:
        key = product_identity(row)
        if key in seen:
            keep_magalu_listing_sponsorship(seen[key], row)
            continue
        if selected and len(selected) >= target_size:
            continue
        seen[key] = row
        row["main_rank"] = len(selected) + 1
        selected.append(row)
    output = root / "output" / "seda_main_targets.csv"
    write_csv(output, selected, columns=OUTPUT_COLUMNS)
    if source_hash and source_hash == evidence_digest(source):
        try:
            write_json(output.with_suffix('.column-source.json'),
                       {'input_sha256': source_hash, 'selection_sha256': evidence_digest(output)})
        except (OSError, ValueError) as exc:
            print(f'[seda] selection evidence unavailable: {type(exc).__name__}')
    print(f"[seda] wrote {output} rows={len(selected)} source_rows={len(rows)} target_size={target_size}")


if __name__ == "__main__":
    main()
