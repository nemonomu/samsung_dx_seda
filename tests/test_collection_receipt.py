import json
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from seda.common.collection_receipt import collection_receipt, load_evidence


class ReceiptTests(TestCase):
    def test_scoped_result_uses_original_output_day_and_nonnull_ranks(self):
        row = dict(crawl_strdatetime='2026-12-04 23:15:00', batch_id='m1', product='TV',
                   main_rank='1', bsr_rank='')
        evidence = load_evidence([row], 'dx_seda.dx_seda_tv_retail_com', 'TV', 1, 'magalu')
        with TemporaryDirectory() as tmp, patch.dict('os.environ', {'DX_DDAY_RECEIPTS_DIR': tmp}):
            with collection_receipt('magalu', 'TV', lambda: datetime(2026, 12, 3), True) as (attempt, result):
                running_path = Path(tmp) / '2026-12-03' / 'SEDA-TV-magalu.attempts' / f'{attempt}.json'
                self.assertEqual('running', json.loads(running_path.read_text())['state'])
                result.update(evidence)
            terminal = Path(tmp) / '2026-12-04' / 'SEDA-TV-magalu.attempts' / f'{attempt}.json'
            self.assertEqual('unconfirmed', json.loads(running_path.read_text())['state'])
            saved = json.loads(terminal.read_text())
            self.assertEqual(('committed', 'm1', 1, 1, 0),
                             tuple(saved[k] for k in ('state', 'batch_id', 'count', 'main_count', 'bsr_count')))

    def test_empty_requires_a_final_output_clock_and_production_table(self):
        table = 'dx_seda.dx_seda_ref_retail_com'
        self.assertIsNone(load_evidence([], table, 'REF', 0, 'casas_bahia'))
        self.assertIsNone(load_evidence([], table + '_test', 'REF', 0, 'casas_bahia', '2026-12-04'))
        self.assertEqual('empty', load_evidence([], table, 'REF', 0, 'casas_bahia', '2026-12-04')['outcome'])

    def test_no_final_step_evidence_does_not_release_running_as_complete(self):
        with TemporaryDirectory() as tmp, patch.dict('os.environ', {'DX_DDAY_RECEIPTS_DIR': tmp}):
            with collection_receipt('casas_bahia', 'REF', lambda: datetime(2026, 12, 4), True):
                pass
            result, = Path(tmp).rglob('*.json')
            self.assertEqual('unconfirmed', json.loads(result.read_text())['state'])
