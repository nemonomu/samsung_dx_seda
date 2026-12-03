import json
from datetime import datetime

import pytest

from seda import parsers, step00_config, step02_main_targets, step15_final_output


@pytest.mark.parametrize("line", ["TV", "REF", "LDY"])
def test_column_evidence_uses_a_literal_marker_from_the_selected_main_card(line, tmp_path, monkeypatch):
    monkeypatch.setenv("SEDA_ACTIVE_RETAILER", "casas_bahia")
    monkeypatch.setenv("SEDA_RUN_ROOT", str(tmp_path))
    monkeypatch.setenv("SEDA_PRODUCT_LINE", line)
    monkeypatch.setenv("DX_COLUMN_EVIDENCE_DIR", str(tmp_path / "receiver"))
    monkeypatch.delenv("SEDA_S3_DEST", raising=False)
    base = "https://www.casasbahia.com.br"
    search = f"{base}/busca/"
    first = {"id": "6032", "url": "/produto/p/6032", "isSponsored": True}
    second = {"id": "6039", "url": "/produto/p/6039"}
    now = datetime(2026, 6, 2, 13, 15, 16)
    rows = [parsers._casas_bahia_ssr_product_row(card, base, search, "main", rank)
            for rank, card in enumerate([first, second, {**second, "tagName": "Patrocinado"}], 1)]
    for row in rows:
        row["column_observed_at"] = "2026-06-02T13:07:03-03:00"
    path = tmp_path / "main/parsed/main_occurrences.csv"
    step00_config.write_csv(path, rows,
                           columns=[*step00_config.OUTPUT_COLUMNS, "column_observed_at", "column_source_quote"])
    (tmp_path / "main/manifest.json").write_text(json.dumps({
        "complete": True, "retailers": ["casas_bahia"], "output_path": str(path), "rows": 3,
    }), encoding="utf-8")
    step02_main_targets.main()
    stored_rows = [step15_final_output._format_row(row, now)
                   for row in step00_config.read_csv(tmp_path / "output/seda_main_targets.csv")]
    assert [row["sku_status"] for row in stored_rows] == ["Sponsored", ""]
    stored_rows[0]["sku_status"] = ""
    step15_final_output.publish_listing_column_evidence(tmp_path, stored_rows, now, "casas_bahia")
    archive = tmp_path / "receiver/SEDA" / line / "casas-bahia/2026-06-02/c_20260602_131516.json"
    doc = json.loads(archive.read_bytes())
    observation, = doc["observations"]
    assert doc["retailer"] == "Casas Bahia"
    assert observation["product_url"] == f"{base}/produto/p/6032"
    assert observation["value"] == "Sponsored"
    assert observation["quote"] == '{"isSponsored":true}'
