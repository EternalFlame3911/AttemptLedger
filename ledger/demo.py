"""Run the article's three requests in-process with an isolated file database."""

from contextlib import closing
from pathlib import Path
from sqlite3 import connect
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from .api import create_app


def main() -> None:
    with TemporaryDirectory() as folder:
        database = Path(folder) / "example.db"
        with TestClient(create_app(database)) as client:
            start = client.put("/runs/one", json={"form": "grid-v1", "mode": "study"})
            start.raise_for_status()
            print(start.json()["prompt"], start.json()["choices"])
            for choices, expected in [(["A", "C"], 201), (["C", "A"], 200), (["A", "B"], 409)]:
                result = client.post(
                    "/runs/one/finish",
                    headers={"Idempotency-Key": "ticket-1"},
                    json={"choices": choices},
                )
                print(choices, result.status_code, result.json())
                if result.status_code != expected:
                    raise RuntimeError(f"Expected HTTP {expected}")
        with closing(connect(database)) as db:
            count = db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0]
            print(f"Stored receipts: {count}")
            if count != 1:
                raise RuntimeError("Expected exactly one receipt")


if __name__ == "__main__":
    main()
