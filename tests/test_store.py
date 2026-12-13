import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
from unittest.mock import Mock

import pytest

from ledger.store import Conflict, Forbidden, Ledger, Missing, Run


@pytest.fixture
def ledger(tmp_path):
    store = Ledger(tmp_path / "data" / "test.db")
    store.initialize()
    store.start("red", "grid-v1", "study")
    return store


def unexpected():
    pytest.fail("The receipt builder should not have run")


def test_reopening_does_not_reset_the_run(ledger):
    ledger.start("red", "grid-v1", "study")
    assert ledger.run("red") == Run("red", "grid-v1", "study", False)
    for form, mode in [("grid-v2", "study"), ("grid-v1", "exam")]:
        with pytest.raises(Conflict):
            ledger.start("red", form, mode)
    ledger.finish("red", "k", "a", dict)
    ledger.start("red", "grid-v1", "study")
    assert ledger.run("red").closed


def test_missing_run_cannot_issue_or_consume_a_key(ledger):
    with pytest.raises(Missing):
        ledger.run("none")
    with pytest.raises(Missing):
        ledger.record_hint("none")
    with pytest.raises(Missing):
        ledger.finish("none", "k", "a", unexpected)
    assert ledger.finish("red", "k", "a", dict) == ({}, False)


def test_server_side_hint_policy(ledger):
    ledger.start("blue", "grid-v1", "exam")
    with pytest.raises(Forbidden):
        ledger.record_hint("blue")
    ledger.record_hint("red")
    ledger.finish("red", "k", "a", dict)
    with pytest.raises(Conflict):
        ledger.record_hint("red")
    with closing(sqlite3.connect(ledger.path)) as db:
        assert dict(db.execute("SELECT run_id, hints FROM runs")) == {"blue": 0, "red": 1}


def test_replay_is_a_snapshot_across_restarts(ledger):
    receipt, replayed = ledger.finish("red", "k", "a", lambda: {"items": [3]})
    assert not replayed
    receipt["items"].clear()
    restarted = Ledger(ledger.path)
    restarted.initialize()
    assert restarted.finish("red", "k", "a", unexpected) == ({"items": [3]}, True)


@pytest.mark.parametrize("run,key,digest", [
    ("blue", "k", "a"), ("red", "other", "a"), ("red", "k", "b"),
])
def test_conflicting_retry_never_recomputes(ledger, run, key, digest):
    ledger.start("blue", "grid-v1", "study")
    ledger.finish("red", "k", "a", dict)
    with pytest.raises(Conflict):
        ledger.finish(run, key, digest, unexpected)
    assert not ledger.run("blue").closed


def test_failed_insert_rolls_back_and_releases_key(ledger):
    with closing(sqlite3.connect(ledger.path)) as db:
        db.execute("""
            CREATE TRIGGER interrupt AFTER INSERT ON receipts
            BEGIN SELECT RAISE(FAIL, 'simulated error'); END
        """)
        with pytest.raises(sqlite3.IntegrityError, match="simulated error"):
            ledger.finish("red", "k", "a", dict)
        assert not ledger.run("red").closed
        db.execute("DROP TRIGGER interrupt")
    assert ledger.finish("red", "k", "a", dict) == ({}, False)


def test_invalid_receipt_does_not_close_run(ledger):
    with pytest.raises(ValueError):
        ledger.finish("red", "k", "a", lambda: {"score": float("nan")})
    assert not ledger.run("red").closed


def test_simultaneous_retries_build_once(ledger):
    start = Barrier(4, timeout=10)
    build = Mock(return_value={"score": 3})

    def submit():
        start.wait()
        return ledger.finish("red", "k", "a", build)

    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(submit) for _ in range(4)]
        results = [job.result() for job in jobs]
    build.assert_called_once_with()
    assert results.count(({"score": 3}, False)) == 1
    assert results.count(({"score": 3}, True)) == 3
    with closing(sqlite3.connect(ledger.path)) as db:
        assert db.execute("SELECT COUNT(*) FROM receipts").fetchone() == (1,)
