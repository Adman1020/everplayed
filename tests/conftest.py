import os
import time

os.environ["TZ"] = "UTC"
os.environ["EVERPLAYED_POLL"] = "0"
time.tzset()

import pytest  # noqa: E402

from everplayed import auth, db, importers, ingest  # noqa: E402

T = 1_750_000_000


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    auth._failures.clear()
    importers.job.clear()


@pytest.fixture
def add():
    def go(source, *reports):
        with db.write() as con:
            return [ingest.add(con, source, {"source_id": f"{r['played_at']}|{r['title']}", **r}) for r in reports]
    return go


@pytest.fixture
def plays():
    def go(sql="SELECT COUNT(*) FROM live"):
        with db.read() as con:
            return con.execute(sql).fetchone()[0]
    return go
