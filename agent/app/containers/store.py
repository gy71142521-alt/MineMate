import copy
import json
from pathlib import Path
import sqlite3
import threading
import time

from ..execution.manager import ExecutionError


class ContainerStore:
    """只保存位置、用途和观察摘要，不维护另一份可执行工具或实时库存。"""

    def __init__(self, path: str | Path = ":memory:"):
        self.path = str(path)
        self._connection = None
        self._lock = threading.RLock()

    def _db(self) -> sqlite3.Connection:
        if self._connection is None:
            if self.path != ":memory:":
                Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            self._connection = sqlite3.connect(self.path, timeout=2, check_same_thread=False)
            self._connection.execute("CREATE TABLE IF NOT EXISTS containers (world TEXT NOT NULL, dimension TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(world, dimension, id))")
            self._connection.commit()
        return self._connection

    def _read(self, world: str, dimension: str) -> list[dict]:
        return [json.loads(row[0]) for row in self._db().execute(
            "SELECT data FROM containers WHERE world=? AND dimension=? ORDER BY id LIMIT 256", (world, dimension))]

    def list(self, world: str, dimension: str) -> list[dict]:
        try:
            with self._lock:
                return self._read(world, dimension)
        except (OSError, sqlite3.Error, ValueError, TypeError):
            raise ExecutionError("CONTAINER_STORE_FAILED") from None

    def _save(self, world: str, dimension: str, record: dict) -> dict:
        db = self._db()
        with db:
            db.execute("INSERT INTO containers(world, dimension, id, data) VALUES(?,?,?,?) ON CONFLICT(world, dimension, id) DO UPDATE SET data=excluded.data",
                       (world, dimension, record["container_id"], json.dumps(record, ensure_ascii=False, allow_nan=False)))
        return copy.deepcopy(record)

    def observe(self, world: str, dimension: str, observation: dict, assigned: str | None = None) -> dict:
        try:
            with self._lock:
                records = self._read(world, dimension)
                ident = observation["containerId"]
                old = next((r for r in records if r["container_id"] == ident), None)
                if old is None and len(records) >= 256:
                    raise ExecutionError("CONTAINER_HISTORY_FULL")
                inferred = observation["classification"]["inferredCategory"]
                purpose = old["purpose_category"] if old else inferred
                if purpose in {"unclassified", "mixed"} and inferred not in {"unclassified", "mixed"}:
                    purpose = inferred
                manual = old.get("assigned_category") if old else None
                if assigned is not None:
                    manual = None if assigned == "auto" else assigned
                    if assigned == "auto":
                        purpose = inferred
                now = time.time()
                record = {"container_id": ident, "block_name": observation["blockName"],
                    "position": observation["position"], "positions": observation["positions"],
                    "capacity": observation["capacity"], "occupied_slots": observation["classification"]["occupiedSlots"],
                    "inferred_category": inferred, "purpose_category": purpose, "assigned_category": manual,
                    "category": manual or purpose, "category_slots": observation["classification"]["slotCounts"],
                    "last_observed": observation["observedAt"], "last_checked": now,
                    "state": "observed", "inventory_current": False}
                # 同一位置的单箱/双箱结构或种类变更，使旧身份失效，但不凭空迁移用途。
                points = {tuple(p[a] for a in ("x", "y", "z")) for p in record["positions"]}
                for r in records:
                    if r["container_id"] != ident and any(tuple(p[a] for a in ("x", "y", "z")) in points for p in r["positions"]):
                        r.update(state="replaced", last_checked=now)
                        self._save(world, dimension, r)
                return self._save(world, dimension, record)
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
            raise ExecutionError("CONTAINER_STORE_FAILED") from None

    def mark(self, world: str, dimension: str, ident: str, state: str) -> dict:
        if state not in {"missing", "unavailable"}:
            raise ValueError("invalid container state")
        try:
            with self._lock:
                record = next(r for r in self._read(world, dimension) if r["container_id"] == ident)
                record.update(state=state, last_checked=time.time(), inventory_current=False)
                return self._save(world, dimension, record)
        except (OSError, sqlite3.Error, ValueError, TypeError, StopIteration):
            raise ExecutionError("CONTAINER_STORE_FAILED") from None

    def close(self) -> None:
        with self._lock:
            if self._connection:
                self._connection.close()
                self._connection = None
