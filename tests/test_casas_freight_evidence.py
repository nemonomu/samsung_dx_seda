"""Offline freight evidence/translation contract: no network, browser or DB."""
import asyncio
import copy
import csv
import json
import tempfile
import unittest
import zipfile
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from seda.common.translations import translate_value
from seda.casas_bahia import detail_api as api
from seda.casas_bahia import freight_cdp_backfill as backfill
from seda.casas_bahia import freight_evidence as evidence
from seda.step00_config import write_csv
from seda.step14_db_load import _db_value


def payload(**option):
    return {"skuId": 123456, "sellerId": 123,
            "options": [{"name": "Normal", "formattedDeadlineDelivery": "até amanhã, quinta", **option}]}


class TranslationTests(unittest.TestCase):
    def test_relative_dates_all_weekdays_and_accents(self):
        weekdays = {"segunda": "Monday", "terça-feira": "Tuesday", "quarta": "Wednesday",
                    "quinta": "Thursday", "sexta": "Friday", "sábado": "Saturday", "domingo": "Sunday"}
        for day, english in weekdays.items():
            for prefix in ("Normal até amanhã", "Normal by amanha"):
                with self.subTest(day=day, prefix=prefix):
                    actual = translate_value("delivery_availability", f"{prefix}, {day}")
                    self.assertEqual(actual, f"Normal by tomorrow, {english}")
                    self.assertEqual(translate_value("delivery_availability", actual), actual)

    def test_existing_dates_and_other_delivery_methods(self):
        for original, expected in {
            "Normal até quinta, 10 de dezembro": "Normal by Thursday, December 10",
            "Normal até 10 de dezembro, quinta": "Normal by Thursday, December 10",
            "Normal até quinta, amanhã": "Normal by Thursday, tomorrow",
            "Normal até hoje, sexta": "Normal by today, Friday",
            "Expressa até amanhã, quinta": "Express delivery by tomorrow, Thursday",
            "Economica até sexta, 11 de dezembro": "Economy delivery by Friday, December 11",
            "Agendada a partir de quinta, 10 de dezembro": "Scheduled from Thursday, December 10",
            "Normal by Thursday, December 10": "Normal by Thursday, December 10",
            "unknown message": "unknown message",
        }.items():
            with self.subTest(original=original):
                self.assertEqual(translate_value("delivery_availability", original), expected)

    def test_messages_and_semicolon_idempotence(self):
        pairs = {
            "Desculpe! No momento este produto não pode ser entregue na região informada.":
                "Sorry! This product cannot currently be delivered to the specified region.",
            "Timeout ao chamar Api de Frete Logístico.": "Timeout while calling the shipping API.",
            "Entrega indisponível para sua região no momento. Que tal tentar outro CEP?":
                "Delivery unavailable for your region at the moment. Try another ZIP code?",
            "Entrega indisponivel para este CEP": "Delivery unavailable for this ZIP code",
        }
        for original, expected in pairs.items():
            with self.subTest(original=original):
                self.assertEqual(translate_value("delivery_availability", original), expected)
                self.assertEqual(translate_value("delivery_availability", expected), expected)
        self.assertEqual(translate_value("delivery_availability", "Normal by amanha, sexta; Normal até amanhã, sexta"),
                         "Normal by tomorrow, Friday")


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = patch.dict('os.environ', {"SEDA_CASAS_BAHIA_FREIGHT_EVIDENCE": "1",
                                             "SEDA_CASAS_BAHIA_TIMING": "0"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.root_patch = patch.object(evidence, '_root', return_value=self.root)
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)

    def events(self):
        return [json.loads(line) for path in (self.root / 'detail' / 'trace').glob('freight_evidence_*.jsonl')
                for line in path.read_text(encoding='utf-8').splitlines()]

    def record(self, data, **extra):
        return evidence.record_response(data=data, source='cdp_fetch', sku_id='123456', seller_id='123',
                                        zipcode='01010-010', **extra)

    def test_raw_fields_selected_fallback_and_identity_are_observations_only(self):
        for fields, selected in [({}, 'formattedDeadlineDelivery'),
                                 ({'formattedDeadlineDelivery': '', 'deliveryDateDetailed': 'quinta'}, 'deliveryDateDetailed'),
                                 ({'formattedDeadlineDelivery': None, 'deadline': 2}, 'deadline'),
                                 ({'formattedDeadlineDelivery': '', 'description': 'até hoje'}, 'description')]:
            data = payload(**fields)
            before = copy.deepcopy(data)
            expected = api._freight_detail(data)
            self.record(data, accepted=True)
            event = self.events()[-1]
            self.assertEqual(event['options'][0]['selected_deadline_field'], selected)
            self.assertEqual(event['delivery_parsed'], expected['delivery_availability'])
            self.assertEqual(event['options'][0]['raw'].get(selected), data['options'][0][selected])
            self.assertEqual(data, before)
            self.assertTrue(event['sku_matches'])
            self.assertTrue(event['seller_matches'])
        self.record({'options': payload()['options']})
        self.assertIsNone(self.events()[-1]['sku_matches'])
        data = payload(); data['sellerId'] = 999
        self.record(data)
        self.assertFalse(self.events()[-1]['seller_matches'])
        self.assertEqual(api._freight_detail(data)['delivery_availability'], 'Normal até amanhã, quinta')
        self.record({'options': [{'name': 'Retira', 'deadline': '1 dia'}], 'error': {'message': '-'}})
        self.assertEqual(self.events()[-1]['delivery_value_source'], 'pickup_only_default')

    def test_raw_unavailable_and_timeout_remain_existing_collection_decisions(self):
        for message, category in [
            ('Entrega indisponível para sua região no momento. Que tal tentar outro CEP?', 'error_message'),
            ('Timeout ao chamar Api de Frete Logístico.', 'technical_error'),
            ('O cálculo de frete apresentou problemas', 'technical_error'),
        ]:
            data = {'error': {'message': message}}
            expected = api._freight_detail(data)
            item = {'row_index': 0, 'sku_id': '123456', 'seller_id': '123', 'status': 404,
                    'ok': False, 'text': json.dumps(data)}
            item['_freight_evidence_id'] = self.record(data, status_code=404)
            rows = [{'delivery_availability': 'existing', 'final_sku_price': '100'}]
            backfill._merge_result(rows, item, Counter(), [])
            self.assertEqual(rows[0]['delivery_availability'], expected['delivery_availability'] or 'existing')
            self.assertEqual(rows[0]['final_sku_price'], '100')
            response = self.events()[-2]
            self.assertEqual(response['error_message_raw'], message)
            self.assertEqual(response['classification'], category)
            self.assertEqual(self.events()[-1]['request_id'], item['_freight_evidence_id'])

    def test_allowlist_redaction_invalid_json_and_disk_failure(self):
        data = payload()
        data['headers'] = {'Authorization': 'private-fixture'}
        data['unknown'] = 'private-fixture'
        data['options'][0]['unknown'] = 'private-fixture'
        self.record(data)
        self.assertNotIn('private-fixture', json.dumps(self.events()))
        data['error'] = {'message': 'Authorization: private-fixture'}
        self.record(data)
        self.assertEqual(self.events()[-1]['error_message_raw'], '[redacted_sensitive_text]')
        evidence.record_response(source='cdp_fetch', text='<html>private-fixture</html>', status_code=403)
        self.assertEqual(self.events()[-1]['parse_status'], 'invalid_json')
        self.assertNotIn('private-fixture', json.dumps(self.events()))
        with patch.object(evidence, '_append', side_effect=OSError('disk full')):
            self.assertIsNone(self.record(payload()))
            item = {'row_index': 0, 'ok': True, 'status': 200, 'text': json.dumps(payload())}
            rows = [{'delivery_availability': ''}]
            backfill._merge_result(rows, item, Counter(), [])
            self.assertEqual(rows[0]['delivery_availability'], 'Normal até amanhã, quinta')

    def test_incomplete_options_and_zenrows_selected_xhr_status(self):
        self.record({'options': [{'name': 'Normal'}, {'formattedDeadlineDelivery': 'amanhã'}]})
        self.assertEqual([o['classification'] for o in self.events()[-1]['options']],
                         ['incomplete_option', 'incomplete_option'])
        data = payload()
        envelope = {'headers': {'Authorization': 'private-fixture'}, 'xhr': [
            {'url': 'https://example.invalid/sku/123456/freight/seller/999/', 'body': json.dumps(payload(name='Wrong'))},
            {'url': 'https://example.invalid/sku/123456/freight/seller/123/', 'status': 200, 'body': json.dumps(data)},
        ]}
        metadata = {}
        selected = api._freight_json_from_zenrows_payload(envelope, '123456', '123', metadata=metadata)
        self.assertEqual(selected, data)
        self.assertEqual(metadata, {'status_code': 200})
        result = SimpleNamespace(success=True, text=json.dumps(envelope), headers={}, estimated_multiplier=10)
        with patch('seda.magalu.zenrows_client.request_url', return_value=result) as request, \
             patch.object(api, '_dump_zenrows_freight_response'), \
             patch.dict('os.environ', {'SEDA_CASAS_BAHIA_FREIGHT_ZENROWS_ATTEMPTS': '1'}):
            actual = api._fetch_freight_zenrows_pdp('https://example.invalid/p/123456', '123456', '123')
        self.assertTrue(actual['success'])
        self.assertEqual(actual['detail'], api._freight_detail(data))
        self.assertEqual(request.call_count, 1)
        self.assertEqual(self.events()[-1]['source'], 'zenrows_xhr')
        self.assertEqual(self.events()[-1]['status_code'], 200)
        self.assertNotIn('private-fixture', json.dumps(self.events()))

    def test_csv_actual_values_bundle_and_db_value_contract(self):
        raw = 'Normal até amanhã, quinta'
        self.record(payload())
        path = self.root / 'output' / 'final_output.csv'
        source = [{'account_name': 'CasasBahia', 'product_url': 'https://example.invalid/p/123456',
                   'seller_id': '123', 'delivery_availability': raw}]
        columns = ['account_name', 'product_url', 'delivery_availability']
        with patch.dict('os.environ', {'SEDA_TRANSLATE_OUTPUT': '1'}):
            write_csv(path, source, columns=columns)
        evidence.record_output(path, root=self.root, source_rows=source)
        with path.open(encoding='utf-8-sig', newline='') as handle:
            reader = csv.DictReader(handle); row = next(reader)
            self.assertEqual(reader.fieldnames, columns)
        self.assertEqual(source[0]['delivery_availability'], raw)
        self.assertEqual(row['delivery_availability'], 'Normal by tomorrow, Thursday')
        self.assertEqual(_db_value('delivery_availability', row['delivery_availability']), row['delivery_availability'])
        event = self.events()[-1]
        self.assertEqual(event['event'], 'csv_written')
        self.assertEqual(event['source_delivery'], raw)
        self.assertEqual(event['delivery_written'], row['delivery_availability'])
        self.assertEqual(event['seller_id'], '123')
        with zipfile.ZipFile(self.root / 'detail' / 'trace' / 'freight_evidence.zip') as archive:
            self.assertTrue(all(n.startswith('freight_evidence_') and n.endswith('.jsonl') for n in archive.namelist()))
            self.assertIn('csv_written', archive.read(archive.namelist()[0]).decode('utf-8'))
        # Same product, different seller: provenance follows rows, not URL dict overwrite.
        source.append({**source[0], 'seller_id': '456', 'delivery_availability': 'Normal até amanhã, sexta'})
        write_csv(path, source, columns=columns)
        evidence.record_output(path, root=self.root, source_rows=source)
        self.assertEqual([event['seller_id'] for event in self.events()[-2:]], ['123', '456'])

    def test_direct_transport_and_retries_with_logging_enabled_disabled(self):
        response = SimpleNamespace(status_code=200, headers={'content-type': 'application/json'},
                                   text=json.dumps(payload()), json=lambda: payload())
        results = []
        for enabled in ('0', '1'):
            with patch.dict('os.environ', {'SEDA_CASAS_BAHIA_FREIGHT_EVIDENCE': enabled}), \
                 patch.object(api, '_freight_transports', return_value=['requests']), \
                 patch.object(api, '_headers', return_value={}), patch.object(api, 'throttle'), \
                 patch.object(api, '_freight_get', return_value=response) as request:
                result = api.fetch_freight('123456', '123', zipcode='01010-010')
                result.pop('_freight_evidence_id', None)
                results.append(result)
                self.assertEqual(request.call_count, 1)
        self.assertEqual(results[0], results[1])
        response.status_code = 503
        with patch.object(api, '_freight_transports', return_value=['requests']), \
             patch.object(api, '_headers', return_value={}), patch.object(api, 'throttle'), \
             patch.object(api, 'sleep_backoff'), patch.object(api, '_freight_zenrows_enabled', return_value=False), \
             patch.dict('os.environ', {'SEDA_CASAS_BAHIA_FREIGHT_RETRIES': '1'}), \
             patch.object(api, '_freight_get', return_value=response) as request:
            result = api.fetch_freight('123456', '123', zipcode='01010-010')
            self.assertFalse(result['success'])
            self.assertEqual(request.call_count, 2)

    def test_native_response_and_cdp_full_error_evidence(self):
        data = payload()
        class Response:
            status = 200
            ok = True
            headers = {'content-type': 'application/json'}
            async def text(self):
                return json.dumps(data)
        target = {'sku_id': '123456', 'seller_id': '123', 'row_index': 0}
        item = asyncio.run(backfill._response_item(Response(), target, zipcode='01010-010', attempt=2))
        self.assertEqual(item['text'], json.dumps(data))
        self.assertEqual(self.events()[-1]['source'], 'native_xhr')
        self.assertEqual(self.events()[-1]['attempt'], 2)
        full = json.dumps({'error': {'message': 'Desculpe! ' + 'x' * 300}})
        class Page:
            async def evaluate(self, script, args):
                return {'items': [{**target, 'status': 404, 'ok': False, 'text': full[:200],
                                   '_freight_evidence_text': full}]}
        args = SimpleNamespace(zipcode='01010-010', concurrency=1, evaluate_retries=0, request_timeout_ms=1000)
        result = asyncio.run(backfill._fetch_batch(Page(), [target], args))
        self.assertEqual(result['items'][0]['text'], full[:200])
        self.assertNotIn('_freight_evidence_text', result['items'][0])
        self.assertEqual(self.events()[-1]['error_message_raw'], 'Desculpe! ' + 'x' * 300)


if __name__ == '__main__':
    unittest.main()
