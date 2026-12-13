import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from ledger.api import create_app
from ledger.store import Ledger


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "api.db")) as api:
        yield api


def start(client, run="one", mode="study", form="grid-v1"):
    return client.put(f"/runs/{run}", json={"mode": mode, "form": form})


def submit(client, choices, run="one", key="ticket-1"):
    return client.post(
        f"/runs/{run}/finish",
        headers={"Idempotency-Key": key},
        json={"choices": choices},
    )


def test_three_request_story(client):
    question = start(client).json()
    assert set(question) == {"run_id", "mode", "form", "closed", "prompt", "choices"}
    assert question["closed"] is False
    first = submit(client, ["A", "C"])
    assert first.status_code == 201
    assert first.json() == {"run_id": "one", "form": "grid-v1", "correct": True}
    assert first.headers["Idempotency-Replayed"] == "false"
    second = submit(client, ["C", "A"])
    assert second.status_code == 200
    assert second.json() == first.json()
    assert second.headers["Idempotency-Replayed"] == "true"
    assert submit(client, ["A", "B"]).status_code == 409
    assert submit(client, ["A", "C"], key="new-key").status_code == 409
    assert start(client).json()["closed"] is True


def test_hint_policy_survives_attempts_to_change_mode(client):
    start(client, mode="exam")
    assert start(client, mode="study").status_code == 409
    assert client.post("/runs/one/hint", json={"mode": "study"}).status_code == 403
    start(client, run="two")
    assert client.post("/runs/two/hint").status_code == 200
    assert submit(client, ["A"], run="two").status_code == 201
    assert client.post("/runs/two/hint").status_code == 409


def test_reusing_key_across_runs_cannot_fetch_a_receipt(client):
    start(client)
    start(client, run="two")
    assert submit(client, ["B"]).status_code == 201
    assert submit(client, ["B"], run="two").status_code == 409
    assert not start(client, run="two").json()["closed"]


def test_unknown_run(client):
    assert client.post("/runs/missing/hint").status_code == 404
    assert submit(client, ["A"], run="missing").status_code == 404


@pytest.mark.parametrize("choices", [[], ["E"], ["C", "C"], [True], "AB", [1], None])
def test_invalid_selection_does_not_consume_key(client, choices):
    start(client)
    assert submit(client, choices).status_code == 422
    assert submit(client, ["A", "C"]).status_code == 201


def test_missing_key_and_extra_fields(client):
    start(client)
    assert client.post("/runs/one/finish", json={"choices": ["A"]}).status_code == 422
    extra = client.post("/runs/one/finish", headers={"Idempotency-Key": "t1"},
                        json={"choices": ["A"], "correct": True})
    assert extra.status_code == 422
    assert submit(client, ["C"], key="bad key").status_code == 422
    assert not start(client).json()["closed"]


@pytest.mark.parametrize("version, expected", [("grid-v1", True), ("grid-v2", False)])
def test_bound_version_controls_grading(client, version, expected):
    assert start(client, form=version).status_code == 200
    other = "grid-v2" if version == "grid-v1" else "grid-v1"
    assert start(client, form=other).status_code == 409
    assert submit(client, ["A", "C"]).json()["correct"] is expected


def test_parallel_http_submissions_write_one_receipt(client, tmp_path):
    start(client)
    rendezvous = Barrier(4, timeout=10)

    def request(index):
        rendezvous.wait()
        return submit(client, ["A", "C"] if index % 2 else ["C", "A"])

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(request, range(4)))
    assert sorted(r.status_code for r in results) == [200, 200, 200, 201]
    assert all(r.json() == results[0].json() for r in results)
    with closing(sqlite3.connect(tmp_path / "api.db")) as db:
        assert db.execute("SELECT count(*) FROM receipts").fetchone() == (1,)


def test_conflicting_writers_preserve_the_winner(client):
    start(client)
    rendezvous = Barrier(2, timeout=10)

    def request(choices):
        rendezvous.wait()
        return submit(client, choices)

    answers = [["A", "C"], ["A", "B"]]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(request, answers))
    codes = [r.status_code for r in results]
    assert sorted(codes) == [201, 409]
    winner = codes.index(201)
    assert submit(client, answers[winner]).json() == results[winner].json()
    assert submit(client, answers[1 - winner]).status_code == 409


def test_busy_database_reports_retry_after(client, monkeypatch):
    start(client)

    def busy(*args):
        error = sqlite3.OperationalError("busy")
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        raise error

    monkeypatch.setattr(Ledger, "finish", busy)
    response = submit(client, ["A"])
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "1"
