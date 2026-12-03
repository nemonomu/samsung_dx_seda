from seda import parsers, step00_config as config, step01_main_list, step04_bsr_rank
from seda.magalu import step02_main_targets, step07_final_targets


BASE = "https://www.magazineluiza.com.br"
OFFER = BASE + "/geladeira-consul/p/ad096c0587/ed/ref2/?seller_id=mgshopgra"
AD_OFFER = OFFER + "&ads=patrocinado"


def test_magalu_targets_keep_ads_and_bsr_rank_for_the_same_offer(tmp_path, monkeypatch):
    monkeypatch.setenv("SEDA_RUN_ROOT", str(tmp_path))
    monkeypatch.setenv("SEDA_TARGET_SIZE", "2")
    monkeypatch.setenv("SEDA_BSR_TARGET_SIZE", "2")
    other_seller = OFFER.replace("mgshopgra", "other")
    main_path = tmp_path / "main/parsed/main_occurrences.csv"
    bsr_path = tmp_path / "bsr/parsed/main_occurrences.csv"
    config.write_csv(
        main_path,
        [
            {"retailer": "Magalu", "product_url": OFFER, "final_sku_price": "R$2.159,99"},
            {"retailer": "Magalu", "product_url": other_seller},
            {"retailer": "Magalu", "product_url": AD_OFFER, "sku_status": "Sponsored",
             "final_sku_price": "R$2.299,99"},
        ],
    )
    config.write_csv(
        bsr_path,
        [
            {"retailer": "Magalu", "product_url": AD_OFFER, "sku_status": "Sponsored"},
            {"retailer": "Magalu", "product_url": OFFER},
            {"retailer": "Magalu", "product_url": other_seller},
        ],
    )

    step02_main_targets.main()
    step04_bsr_rank.main()
    step07_final_targets.main()
    rows = config.read_csv(tmp_path / "output/seda_final_targets.csv")

    assert [
        (row["product_url"], row["main_rank"], row["bsr_rank"], row["sku_status"])
        for row in rows
    ] == [(OFFER, "1", "1", "Sponsored"), (other_seller, "2", "2", "")]
    assert rows[0]["final_sku_price"] == "R$2.159,99"


def test_magalu_html_card_reads_visible_offer_and_keeps_different_sellers():
    other_seller = OFFER.replace("mgshopgra", "other")
    html = f"""
      <a data-testid="product-card-link" href="{OFFER}" aria-label="Geladeira Consul">
        <h2 data-testid="product-card-title">Geladeira Consul</h2>
        <p data-testid="price-original">R$ 2.999,99</p>
        <p data-testid="product-card-price-final">Preço R$ 2.159,99 R$ 2.159 , 99</p>
        <p>Ou 10x de R$ 215,99 sem juros</p>
        <span>Cupom R$ 100,50 OFF</span>
      </a>
      <a data-testid="product-card-link" href="{AD_OFFER}" aria-label="Geladeira Consul">
        Geladeira Consul Patrocinado R$ 2.299,99 no Pix
      </a>
      <a data-testid="product-card-link" href="{other_seller}" aria-label="Geladeira Consul">
        Geladeira Consul R$ 2.399,99 no Pix
      </a>
    """

    rows = parsers.parse_listing(html, "Magalu", BASE, BASE + "/busca/geladeira/")

    assert [(row["product_url"], row["sku_status"]) for row in rows] == [
        (OFFER, "Sponsored"), (other_seller, ""),
    ]
    assert rows[0]["original_sku_price"] == "R$ 2.999,99"
    assert rows[0]["final_sku_price"] == "R$ 2.159,99"
    assert rows[0]["retailer_sku_name"] == "Geladeira Consul"
    assert rows[0]["discount_type"] == "Cupom R$ 100,50 OFF"


def test_magalu_structured_ad_marker_uses_the_seller_offer_path():
    assert parsers.magalu_sku_status({"path": AD_OFFER}) == "Sponsored"
    assert parsers.magalu_sku_status({"path": OFFER}) == ""


def test_magalu_listing_defaults_to_the_same_unique_targets_as_ranking(monkeypatch):
    monkeypatch.setenv("SEDA_ACTIVE_RETAILER", "magalu")
    monkeypatch.setenv("SEDA_TARGET_SIZE", "300")
    monkeypatch.setenv("SEDA_BSR_TARGET_SIZE", "100")
    for key in ("SEDA_MAIN_UNIQUE_TARGET", "SEDA_BSR_UNIQUE_TARGET", "SEDA_UNIQUE_TARGET"):
        monkeypatch.delenv(key, raising=False)

    assert step01_main_list.unique_target("main") == 300
    assert step01_main_list.unique_target("bsr") == 100

    monkeypatch.setenv("SEDA_MAIN_UNIQUE_TARGET", "0")
    assert step01_main_list.unique_target("main") == 0



def test_magalu_column_evidence_preserves_source_sponsorship_per_batch(tmp_path, monkeypatch):
    from datetime import datetime
    import json
    from seda import step11_s3_sync, step15_final_output

    monkeypatch.setenv('SEDA_RUN_ROOT', str(tmp_path))
    monkeypatch.setenv('SEDA_PRODUCT_LINE', 'REF')
    monkeypatch.setenv('DX_COLUMN_EVIDENCE_DIR', str(tmp_path / 'evidence'))
    monkeypatch.setenv('SEDA_S3_DEST', 's3://isolated-test/dx')
    monkeypatch.setenv('SEDA_S3_DRY_RUN', '1')
    path = tmp_path / 'main/parsed/main_occurrences.csv'
    config.write_csv(path, [
        {'retailer': 'Magalu', 'product_url': OFFER, 'seller_id': 'mgshopgra'},
        {'retailer': 'Magalu', 'product_url': AD_OFFER, 'seller_id': 'mgshopgra', 'sku_status': 'Patrocinado',
         'column_observed_at': '2026-12-03T09:03:12-03:00'},
    ], columns=[*config.OUTPUT_COLUMNS, 'column_observed_at'])
    (tmp_path / 'main/manifest.json').write_text(json.dumps({'complete': True, 'retailers': ['magalu'],
                                                          'output_path': str(path), 'rows': 2}), encoding='utf-8')
    step02_main_targets.main()
    now = datetime(2026, 12, 3, 13, 15, 16)
    step15_final_output.publish_listing_column_evidence(tmp_path, [
        {'item': 'ad096c0587', 'account_name': 'Magalu', 'product_url': OFFER, 'sku_status': ''},
        {'item': 'ad096c0587', 'account_name': 'Magalu', 'product_url': OFFER.replace('mgshopgra', 'other')},
    ], now, 'magalu')
    relative = 'SEDA/REF/magalu/2026-12-03/m_20261203_131516.json'
    shared = tmp_path / 'evidence' / relative
    saved = json.loads(shared.read_bytes())
    assert [(row['seller_id'], row['value'], row['quote']) for row in saved['observations']] == [
        ('mgshopgra', 'Sponsored', 'Sponsored'),
    ]
    observation, = saved['observations']
    assert observation['observed_at'] == '2026-12-03T09:03:12-03:00'
    assert observation['observed_product_url'] == AD_OFFER

    def inspect_sync(command):
        assert command[:4] == ['aws', 's3', 'sync', str(tmp_path)]
        assert command[-1] == '--dryrun'
        assert (tmp_path / 's3/column-evidence' / relative).read_bytes() == shared.read_bytes()
        return 0

    monkeypatch.setattr(step11_s3_sync.subprocess, 'call', inspect_sync)
    step11_s3_sync._main(tmp_path)
