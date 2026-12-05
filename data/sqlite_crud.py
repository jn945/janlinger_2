import asyncio
import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any


ALLOWED_TASK_UPDATE_COLUMNS = {
    "status",
    "is_active",
    "order_sigma",
    "buy_sigma",
    "sell_sigma",
    "buy_order_uuid",
    "target_buy_price",
    "buy_price",
    "buy_qty",
    "buy_amount",
    "bought_at",
    "sell_order_uuid",
    "target_sell_price",
    "sell_price",
    "sold_at",
    "pnl_krw",
    "pnl_pct",
    "outcome",
    "note",
}


class TaskStore:
    def __init__(self, db_path: str, json_path: str, timeout: float = 15.0):
        self.db_path = db_path
        self.json_path = json_path
        self.timeout = timeout
        self.async_lock = asyncio.Lock()
        self.thread_lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=self.timeout, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute(f"PRAGMA busy_timeout={int(self.timeout * 1000)};")
        return conn

    def _init_db(self):
        with self.thread_lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS tasks (
                        task_id TEXT PRIMARY KEY,
                        market TEXT NOT NULL,
                        status TEXT NOT NULL,            -- ACTIVE, INSUFFICIENT_BALANCE, CLOSED, CANCELLED, PENDING_BUY
                        is_active INTEGER NOT NULL,      -- 1 or 0
                        order_sigma REAL NOT NULL,       -- 주문 생성 시점의 볼린저 시그마
                        buy_sigma REAL,                  -- 매수 주문 시점 시그마
                        sell_sigma REAL,                 -- 매도 주문 시점 시그마
                        buy_order_uuid TEXT,
                        target_buy_price REAL,
                        buy_price REAL,
                        buy_qty REAL,
                        buy_amount REAL,
                        bought_at TEXT,
                        sell_order_uuid TEXT,
                        target_sell_price REAL,
                        sell_price REAL,
                        sold_at TEXT,
                        pnl_krw REAL,
                        pnl_pct REAL,
                        outcome TEXT,                    -- PROFIT, LOSS, INSUFFICIENT_BALANCE
                        note TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS order_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        task_id TEXT NOT NULL,
                        market TEXT NOT NULL,
                        side TEXT NOT NULL,              -- bid / ask
                        order_uuid TEXT,
                        order_sigma REAL NOT NULL,
                        price REAL,
                        volume REAL,
                        state TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_market_status ON tasks (market, status, is_active);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_order_events_task_id ON order_events (task_id);")
                conn.commit()

    def _export_json_locked(self, conn: sqlite3.Connection):
        task_rows = [dict(r) for r in conn.execute("SELECT * FROM tasks ORDER BY created_at DESC")]
        order_rows = [dict(r) for r in conn.execute("SELECT * FROM order_events ORDER BY id DESC")]
        payload = {
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "tasks": task_rows,
            "order_events": order_rows,
        }
        tmp_path = f"{self.json_path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, self.json_path)

    # ---------------- 동기 메서드 (대시보드 UI / 외부 스크립트용) ----------------
    def get_task_sync(self, task_id: str) -> dict[str, Any] | None:
        with self.thread_lock:
            with self._connect() as conn:
                row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
                return dict(row) if row else None

    def list_tasks_sync(
        self,
        market: str | None = None,
        status: str | None = None,
        is_active: int | None = None,
        task_id_query: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses = []
        params: list[Any] = []

        if market:
            clauses.append("market = ?")
            params.append(market)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if is_active is not None:
            clauses.append("is_active = ?")
            params.append(int(is_active))
        if task_id_query:
            clauses.append("task_id LIKE ?")
            params.append(f"%{task_id_query.strip()}%")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM tasks {where_sql} ORDER BY created_at DESC LIMIT ?"
        params.append(int(limit))

        with self.thread_lock:
            with self._connect() as conn:
                rows = conn.execute(sql, params).fetchall()
                return [dict(r) for r in rows]

    def get_order_events_sync(self, task_id: str) -> list[dict[str, Any]]:
        with self.thread_lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM order_events WHERE task_id = ? ORDER BY id ASC",
                    (task_id,),
                ).fetchall()
                return [dict(r) for r in rows]

    def create_task_sync(self, record: dict[str, Any]) -> str:
        with self.thread_lock:
            now_iso = datetime.now(timezone.utc).isoformat()
            payload = dict(record)
            payload.setdefault("created_at", now_iso)
            payload["updated_at"] = now_iso
            cols = ", ".join(payload.keys())
            placeholders = ", ".join(["?"] * len(payload))
            with self._connect() as conn:
                conn.execute(f"INSERT INTO tasks ({cols}) VALUES ({placeholders})", list(payload.values()))
                self._export_json_locked(conn)
                conn.commit()
            return str(payload["task_id"])

    def update_task_sync(self, task_id: str, updates: dict[str, Any]) -> bool:
        filtered = {k: v for k, v in updates.items() if k in ALLOWED_TASK_UPDATE_COLUMNS}
        if not filtered:
            return False

        with self.thread_lock:
            filtered["updated_at"] = datetime.now(timezone.utc).isoformat()
            assignments = ", ".join([f"{k} = ?" for k in filtered.keys()])
            values = list(filtered.values()) + [task_id]
            with self._connect() as conn:
                cur = conn.execute(f"UPDATE tasks SET {assignments} WHERE task_id = ?", values)
                self._export_json_locked(conn)
                conn.commit()
                return cur.rowcount > 0

    def delete_task_sync(
        self,
        task_id: str,
        delete_events: bool = True,
        force: bool = False,
    ) -> dict[str, Any]:
        with self.thread_lock:
            with self._connect() as conn:
                row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
                if not row:
                    return {"deleted": False, "reason": "NOT_FOUND", "task_id": task_id}

                task_dict = dict(row)
                if not force and task_dict.get("status") in {"ACTIVE", "PENDING_BUY"}:
                    return {
                        "deleted": False,
                        "reason": f"PROTECTED_STATUS_{task_dict.get('status')}",
                        "task_id": task_id,
                    }

                if delete_events:
                    conn.execute("DELETE FROM order_events WHERE task_id = ?", (task_id,))
                cur = conn.execute("DELETE FROM tasks WHERE task_id = ?", (task_id,))
                self._export_json_locked(conn)
                conn.commit()
                return {"deleted": cur.rowcount > 0, "reason": "DELETED", "task_id": task_id}

    def log_order_event_sync(
        self,
        task_id: str,
        market: str,
        side: str,
        order_uuid: str | None,
        order_sigma: float,
        price: float | None,
        volume: float | None,
        state: str,
    ):
        with self.thread_lock:
            now_iso = datetime.now(timezone.utc).isoformat()
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO order_events (task_id, market, side, order_uuid, order_sigma, price, volume, state, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (task_id, market, side, order_uuid, order_sigma, price, volume, state, now_iso),
                )
                self._export_json_locked(conn)
                conn.commit()

    def get_lowest_active_buy_task_sync(self, market: str) -> dict[str, Any] | None:
        with self.thread_lock:
            with self._connect() as conn:
                row = conn.execute(
                    """
                    SELECT * FROM tasks
                    WHERE market = ? AND status = 'ACTIVE' AND is_active = 1 AND buy_price IS NOT NULL
                    ORDER BY buy_price ASC, created_at ASC
                    LIMIT 1
                    """,
                    (market,),
                ).fetchone()
                return dict(row) if row else None

    # ---------------- 비동기 래퍼 (main.py 트레이딩 루프용) ----------------
    async def has_pending_buy_task(self, market: str) -> bool:
        async with self.async_lock:
            with self._connect() as conn:
                row = conn.execute(
                    """
                    SELECT 1 FROM tasks
                    WHERE market = ? AND status = 'PENDING_BUY'
                    LIMIT 1
                    """,
                    (market,),
                ).fetchone()
                return row is not None

    async def get_task(self, task_id: str) -> dict[str, Any] | None:
        async with self.async_lock:
            return await asyncio.to_thread(self.get_task_sync, task_id)

    async def list_tasks(
        self,
        market: str | None = None,
        status: str | None = None,
        is_active: int | None = None,
        task_id_query: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        async with self.async_lock:
            return await asyncio.to_thread(
                self.list_tasks_sync,
                market,
                status,
                is_active,
                task_id_query,
                limit,
            )

    async def get_order_events(self, task_id: str) -> list[dict[str, Any]]:
        async with self.async_lock:
            return await asyncio.to_thread(self.get_order_events_sync, task_id)

    async def create_task(self, record: dict[str, Any]) -> str:
        async with self.async_lock:
            return await asyncio.to_thread(self.create_task_sync, record)

    async def update_task(self, task_id: str, updates: dict[str, Any]) -> bool:
        async with self.async_lock:
            return await asyncio.to_thread(self.update_task_sync, task_id, updates)

    async def delete_task(
        self,
        task_id: str,
        delete_events: bool = True,
        force: bool = False,
    ) -> dict[str, Any]:
        async with self.async_lock:
            return await asyncio.to_thread(self.delete_task_sync, task_id, delete_events, force)

    async def log_order_event(
        self,
        task_id: str,
        market: str,
        side: str,
        order_uuid: str | None,
        order_sigma: float,
        price: float | None,
        volume: float | None,
        state: str,
    ):
        async with self.async_lock:
            await asyncio.to_thread(
                self.log_order_event_sync,
                task_id,
                market,
                side,
                order_uuid,
                order_sigma,
                price,
                volume,
                state,
            )

    async def get_lowest_active_buy_task(self, market: str) -> dict[str, Any] | None:
        async with self.async_lock:
            return await asyncio.to_thread(self.get_lowest_active_buy_task_sync, market)