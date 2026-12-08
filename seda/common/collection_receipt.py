"""Publish current SEDA DB load evidence without changing collection behavior."""
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Event, Thread
from uuid import uuid4


RETAILERS = {'magalu': 'Magalu', 'casas_bahia': 'Casas Bahia'}


def _timestamp():
    return datetime.now(timezone.utc)


def _write(path, data):
    temp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as stream:
            temp = Path(stream.name)
            json.dump(data, stream)
        temp.replace(path)
    except OSError as exc:
        print(f'[seda] monitoring receipt unavailable: {type(exc).__name__}', flush=True)
    finally:
        if temp:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


@contextmanager
def collection_receipt(retailer, product, start_clock, enabled):
    root = os.getenv('DX_DDAY_RECEIPTS_DIR')
    if not enabled or not root or retailer not in RETAILERS or product not in ('TV', 'REF', 'LDY'):
        yield None, {}
        return
    try:
        start_day = start_clock().date()
    except (ValueError, TypeError):
        yield None, {}
        return
    token = uuid4().hex
    retailer = RETAILERS[retailer]
    name = f"SEDA-{product}-{retailer.lower().replace(' ', '')}.attempts"
    scope = dict(country='SEDA', product=product, retailer=retailer, source_date=str(start_day),
                 batch_id=token, started_at=_timestamp().isoformat())
    path = Path(root) / str(start_day) / name / f'{token}.json'
    stop = Event()
    result = {}

    def running():
        _write(path, dict(scope, state='running', expires_at=(_timestamp() + timedelta(minutes=3)).isoformat()))

    def heartbeat():
        while not stop.wait(60):
            running()

    running()
    thread = Thread(target=heartbeat, daemon=True)
    try:
        thread.start()
    except RuntimeError:
        _write(path, dict(scope, state='unconfirmed', completed_at=_timestamp().isoformat()))
        yield None, {}
        return
    try:
        yield token, result
    finally:
        stop.set()
        thread.join()
        ended = dict(scope, state='unconfirmed', completed_at=_timestamp().isoformat())
        if not result or result['source_date'] != str(start_day):
            _write(path, ended)
        if result:
            _write(Path(root) / result['source_date'] / name / path.name, dict(ended, **result, state='committed'))


def load_evidence(rows, table, product, inserted, retailer, empty_clock=None):
    """Use values written to the monitored production table, with one source day and batch."""
    if (retailer not in RETAILERS or table != f'dx_seda.dx_seda_{product.lower()}_retail_com'
            or inserted != len(rows)):
        return None
    try:
        days = {str(date.fromisoformat(row['crawl_strdatetime'][:10])) for row in rows}
        batches = {row['batch_id'] for row in rows}
        if not rows:
            return dict(source_date=str(date.fromisoformat(empty_clock[:10])), outcome='empty', count=0,
                        main_count=0, bsr_count=0)
        if (len(days) != 1 or len(batches) != 1 or not next(iter(batches)) or
                any(row['product'].strip().upper() != product for row in rows)):
            return None
        return dict(source_date=days.pop(), batch_id=batches.pop(), outcome='loaded', count=inserted,
                    main_count=sum(bool(str(row.get('main_rank') or '').strip()) for row in rows),
                    bsr_count=sum(bool(str(row.get('bsr_rank') or '').strip()) for row in rows))
    except (KeyError, ValueError, AttributeError, TypeError):
        return None
