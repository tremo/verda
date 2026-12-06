"""Reads that never hold the write lock (6 Dec 2026: "database is locked" in the browser worker, the olive round and the publisher)."""
import sqlite3

import pytest

from verda.agency.registry import AgencyConfig
from verda.agency.store import AgencyStore


def _store(tmp_path):
    store = AgencyStore(tmp_path / 'a.sqlite', AgencyConfig.load(None), supervisor_agent=None)
    store.initialize()
    return store


def test_a_read_lets_another_service_write_and_cannot_write_itself(tmp_path):
    store = _store(tmp_path)
    with store.read() as con:
        con.execute('SELECT count(*) FROM inbox').fetchone()
        with store.transaction() as writer:                 # would wait the full timeout if the read held the lock
            writer.execute("CREATE TABLE probe(x)")
        with pytest.raises(sqlite3.OperationalError):
            con.execute('CREATE TABLE nope(x)')


def test_a_long_held_write_lock_is_reported_with_its_place(tmp_path, capsys, monkeypatch):
    from verda.agency import store as module
    store = _store(tmp_path)
    monkeypatch.setattr(module, 'HOLD_WARN_S', 0.0)
    with store.transaction() as con:
        con.execute('SELECT 1')
    err = capsys.readouterr().err
    assert 'verda-store: write lock held' in err and 'test_store_read.py' in err
