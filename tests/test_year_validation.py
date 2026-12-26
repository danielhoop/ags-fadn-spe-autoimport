import asyncio
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from starlette.testclient import TestClient
from spe_autoimport.year_validation import find_conflict
from tests.test_saimo_http import app_for, parts, pdf, TableConverter
from tests.test_extraction import _raw_table
from spe_autoimport.mapping import MappingCatalog


def test_period_evidence_is_conservative(tmp_path, monkeypatch):
    path = tmp_path / 'sample.pdf'
    path.write_bytes(b'pdf')
    upload = SimpleNamespace(documents={'sample.pdf': (path, None)})
    class Reader:
        is_encrypted = False
        pages = [SimpleNamespace(extract_text=lambda: 'Geschäftsjahr\n01.01.2018 — 31.12.2018')]
        def __init__(self, *args, **kwargs): pass
    monkeypatch.setattr('spe_autoimport.year_validation.PdfReader', Reader)
    assert find_conflict(upload, 2018) is None
    assert find_conflict(upload, 2019)[0]['year'] == 2018
    Reader.pages = [SimpleNamespace(extract_text=lambda: 'Abschluss 31.12.2018 Abschluss 31.12.2017')]
    assert find_conflict(upload, 2019) is None
    Reader.pages = [SimpleNamespace(extract_text=lambda: 'exercice comptable 01.01.2018 - 31.12.2018\nesercizio contabile 01.01.2019 - 31.12.2019')]
    assert find_conflict(upload, 2020) is None


def test_ticket_wait_and_single_use(tmp_path, monkeypatch):
    started, release = threading.Event(), threading.Event()
    class Slow(TableConverter):
        def convert(self, *args, **kwargs):
            started.set()
            assert release.wait(5)
            return super().convert(*args, **kwargs)
    monkeypatch.setattr('spe_autoimport.http.find_conflict', lambda upload, year: [
        {'document': 'first.pdf', 'page': 1, 'year': 2018, 'text': 'Geschäftsjahr 01.01.2018-31.12.2018'}])
    app = app_for(tmp_path, converter=Slow())
    app.state.import_http.tickets.path = tmp_path / 'tickets.sqlite3'
    other_app = app_for(tmp_path)
    other_app.state.import_http.tickets.path = tmp_path / 'tickets.sqlite3'
    with TestClient(app) as client, TestClient(other_app) as other_client:
        response = client.post('/v1/imports', files=parts(('first.pdf', pdf(), 'application/pdf')))
        assert response.status_code == 409
        ticket = response.json()['ticket']
        assert started.wait(3)
        result = []
        worker = threading.Thread(target=lambda: result.append(other_client.get('/v1/imports/tickets/' + ticket)))
        worker.start()
        time.sleep(.1)
        assert worker.is_alive()
        release.set()
        worker.join(5)
        assert result[0].status_code == 200
        assert client.get('/v1/imports/tickets/' + ticket).status_code == 404
        with app.state.import_http.tickets.connect() as db:
            assert db.execute('SELECT count(*) FROM import_tickets').fetchone()[0] == 0


def test_conflict_ticket_uses_document_year_for_both_periods(tmp_path):
    class TwoPeriods(TableConverter):
        def convert(self, path, target, **kwargs):
            table = _raw_table(('Konto', 'Abschluss 31.12.2018', 'Abschluss 31.12.2017'),
                               ('1000 Kasse', '2735.25', '2006.85'))
            target.write_text(json.dumps({'conversion': {'status': 'success'},
                                          'document': {'tables': [table]}}), encoding='utf-8')

    app = app_for(tmp_path, converter=TwoPeriods())
    mapping = tmp_path / 'mapping.json'
    mapping.write_text(json.dumps({'accounts': [
        {'acc_nr': '1000', 'feature_nr': 'current', 'type': 'current'},
        {'acc_nr': '1000', 'feature_nr': 'previous', 'type': 'previous'},
    ], 'approximate': []}), encoding='utf-8')
    app.state.import_http.service.catalog = MappingCatalog.load(mapping)
    app.state.import_http.tickets.path = tmp_path / 'tickets.sqlite3'
    document = Path('tests/data/abschluesse/Agro-Office.pdf').read_bytes()
    upload = parts(('Agro-Office.pdf', document, 'application/pdf'))
    metadata = json.loads(upload[0][1][1])
    metadata['financial_year'] = 2024
    upload[0] = ('metadata', (None, json.dumps(metadata), 'application/json'))
    with TestClient(app) as client:
        warning = client.post('/v1/imports', files=upload)
        assert warning.status_code == 409
        assert warning.json()['financial_year'] == 2024
        assert {item['year'] for item in warning.json()['evidence']} == {2018}
        result = client.get('/v1/imports/tickets/' + warning.json()['ticket'])
        assert result.status_code == 200
        assert {entry['feature']: entry['value'] for entry in result.json()['feature_level']} == {
            'current': 2735.25, 'previous': 2006.85,
        }


def test_completed_ticket_is_saved_and_expires(tmp_path):
    from spe_autoimport.tickets import Tickets
    async def scenario():
        store = Tickets(tmp_path / 'tickets.sqlite3')
        ticket = store.create()
        store.finish(ticket, (200, b'{}'))
        assert store.take(ticket) == ('ready', 200, b'{}')
        assert store.take(ticket) is None
        ticket = store.create()
        store.finish(ticket, (200, b'{}'))
        with store.connect() as db:
            db.execute('UPDATE import_tickets SET completed = ?', (time.time() - 3601,))
        store.cleanup()
        assert store.take(ticket) is None
    asyncio.run(scenario())


def test_cross_instance_atomic_retrieval_and_abandoned_ticket(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from spe_autoimport.tickets import Tickets
    path = tmp_path / 'shared.sqlite3'
    first, second = Tickets(path), Tickets(path)
    ticket = first.create()
    assert second.take(ticket)[0] == 'in_progress'
    first.finish(ticket, (200, b'{"ok":true}'))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda store: store.take(ticket), (first, second)))
    assert sorted(value is None for value in results) == [False, True]
    assert next(value for value in results if value is not None) == ('ready', 200, b'{"ok":true}')
    ticket = first.create()
    with first.connect() as db:
        db.execute('UPDATE import_tickets SET deadline = ? WHERE ticket = ?', (time.time() - 1, ticket))
    assert second.take(ticket)[1] == 503
    assert first.take(ticket) is None


def test_old_database_results_are_preserved(tmp_path):
    import sqlite3
    from spe_autoimport.tickets import Tickets
    path = tmp_path / 'legacy.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE results (ticket TEXT PRIMARY KEY, created REAL NOT NULL, status INTEGER NOT NULL, body BLOB NOT NULL)')
        db.execute('INSERT INTO results VALUES (?, ?, ?, ?)', ('old', time.time(), 200, b'{}'))
    assert Tickets(path).take('old') == ('ready', 200, b'{}')
