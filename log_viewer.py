import os
import re
import secrets
import sqlite3
import sys
from collections import deque
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel

from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

from utils.upbit_api import get_krw_balance
import httpx
 
from contextlib import closing

# 프로젝트 루트를 sys.path에 추가해 data/sqlite_crud.py import 지원
PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from data.sqlite_crud import TaskStore  # noqa: E402

app = FastAPI(title="SigmaTrader Dashboard")
security = HTTPBasic()

DATA_DIR = Path(os.getenv("DATA_DIR", str(PROJECT_ROOT / "data")))
LOG_PATH = os.getenv("LOG_PATH", str(DATA_DIR / "bb_sigma_tracker.log"))
DB_PATH = os.getenv("DB_PATH", str(DATA_DIR / "bb_tasks.db"))
HISTORY_JSON_PATH = os.getenv("HISTORY_JSON_PATH", str(DATA_DIR / "bb_tasks_history.json"))
VIEWER_USER = os.getenv("LOG_VIEWER_USER", "admin")
VIEWER_PASS = os.getenv("LOG_VIEWER_PASS", "")

store = TaskStore(DB_PATH, HISTORY_JSON_PATH, timeout=15.0)

DIST_DIR = PROJECT_ROOT / "frontend" / "dist"

if (DIST_DIR / "assets").exists():
    app.mount("/assets", StaticFiles(directory=DIST_DIR / "assets"), name="assets")

KST_DATE_EXPR = (
    "date(datetime(replace(substr(COALESCE(sold_at, updated_at, created_at), 1, 19), 'T', ' '), '+9 hours'))"
)
DATE_PARAM_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

class TaskUpdateRequest(BaseModel):
    status: str | None = None
    is_active: int | None = None
    note: str | None = None
    pnl_krw: float | None = None
    pnl_pct: float | None = None
    outcome: str | None = None


def check_auth(credentials: HTTPBasicCredentials = Depends(security)):
    if not VIEWER_PASS:
        return True
    ok_user = secrets.compare_digest(credentials.username, VIEWER_USER)
    ok_pass = secrets.compare_digest(credentials.password, VIEWER_PASS)
    if not (ok_user and ok_pass):
        raise HTTPException(
            status_code=401,
            detail="Unauthorized",
            headers={"WWW-Authenticate": "Basic"},
        )
    return True


def query_db(sql: str, params: tuple = ()) -> list[dict]:
    if not os.path.exists(DB_PATH):
        return []
    # 읽기 전용 모드로 연결하여 트레이더 봇의 쓰기 락 방해 최소화
    uri = f"file:{DB_PATH}?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=5.0) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000;")
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

def query_db_one(sql: str, params: tuple = ()) -> dict | None:
    if not os.path.exists(DB_PATH):
        logger.warning(f"[DB 없음] query_db_one skipped: {DB_PATH}")
        return None
    uri = f"file:{DB_PATH}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000;")
        row = conn.execute(sql, params).fetchone()
        return dict(row) if row is not None else None

def parse_latest_market_snapshots(max_lines: int = 200) -> dict:
    """로그 끝부분에서 마켓별 최신 1분봉 스냅샷 파싱"""
    snapshots = {}
    if not os.path.exists(LOG_PATH):
        return snapshots

    pattern = re.compile(
        r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \| \[(?P<market>KRW-[A-Z0-9]+)\] "
        r"현재가=(?P<price>[\d,]+) \| 20SMA=(?P<sma>[\d,]+) \| 시그마=(?P<sigma>[+-]?\d+\.\d+)σ \| 알람=(?P<alarm>True|False)"
    )
    with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
        lines = deque(f, maxlen=max_lines)

    for line in reversed(lines):
        m = pattern.search(line.strip())
        if m:
            mkt = m.group("market")
            if mkt not in snapshots:
                snapshots[mkt] = {
                    "updated_at": m.group("ts"),
                    "market": mkt,
                    "price": m.group("price"),
                    "sma": m.group("sma"),
                    "sigma": float(m.group("sigma")),
                    "alarm": m.group("alarm") == "True",
                }
    return snapshots


@app.get("/", response_class=HTMLResponse)
def dashboard(_: bool = Depends(check_auth)):
    index_file = DIST_DIR / "index.html"
    if index_file.exists():
        return FileResponse(index_file)
    return HTMLResponse("<h1>Frontend dist not found</h1>", status_code=404)

@app.get("/api/status", response_class=JSONResponse)
async def api_status(_: bool = Depends(check_auth)):
    db_exists = os.path.exists(DB_PATH)

    summary_row = query_db_one(
        """
        SELECT
            COALESCE(SUM(
                CASE WHEN status = 'CLOSED' 
                     THEN COALESCE(pnl_krw, 0.0) 
                     ELSE 0.0 END), 0.0) AS total_pnl_krw,
            COALESCE(SUM(
                CASE WHEN status = 'CLOSED'
                     THEN 1 
                    ELSE 0 END), 0) AS closed_count,
            COALESCE(SUM(
                CASE WHEN status IN ('ACTIVE', 'PENDING_BUY', 'PENDING_SELL', 'CLOSING') 
                     THEN 1 
                     ELSE 0 END), 0) AS active_count,
            COALESCE(SUM(
                CASE WHEN status IN ('ACTIVE', 'PENDING_BUY', 'PENDING_SELL', 'CLOSING') 
                     THEN COALESCE(buy_amount, 0.0) 
                     ELSE 0.0 END), 0.0) AS active_invested_krw,
            COALESCE(SUM(
                CASE WHEN status = 'INSUFFICIENT_BALANCE' 
                     THEN 1 
                     ELSE 0 END), 0) AS insufficient_count
        FROM tasks
        """
    ) or {}

    total_pnl = float(summary_row.get("total_pnl_krw") or 0.0)
    closed_count = int(summary_row.get("closed_count") or 0)
    active_count = int(summary_row.get("active_count") or 0)
    active_invested = float(summary_row.get("active_invested_krw") or 0.0)
    insuff_count = int(summary_row.get("insufficient_count") or 0)

    active_tasks = query_db(
        """
        SELECT *
        FROM tasks
        WHERE status IN ('ACTIVE', 'PENDING_BUY', 'PENDING_SELL', 'CLOSING')
        ORDER BY created_at DESC
        """
    )
    closed_tasks = query_db(
        """
        SELECT *
        FROM tasks
        WHERE status = 'CLOSED'
        ORDER BY COALESCE(sold_at, updated_at, created_at) DESC
        LIMIT 20
        """
    )
    events = query_db("SELECT * FROM order_events ORDER BY id DESC LIMIT 100")

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            krw_balance = await get_krw_balance(client)
        current_krw_balance = int(round(float(krw_balance), 0))
    except Exception as e:
        logger.warning(f"[잔고 조회 실패] /api/status: {e}")
        current_krw_balance = None

    recent_logs = ""
    if os.path.exists(LOG_PATH):
        with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
            recent_logs = "".join(deque(f, maxlen=80))

    return {
        "db_exists": db_exists,
        "summary": {
            "total_pnl_krw": round(total_pnl, 0),
            "closed_count": closed_count,
            "active_count": active_count,
            "active_invested_krw": round(active_invested, 0),
            "insufficient_count": insuff_count,
            "current_krw_balance": current_krw_balance,
        },
        "markets": parse_latest_market_snapshots(),
        "active_tasks": active_tasks,
        "closed_tasks": closed_tasks,
        "recent_events": events,
        "recent_logs": recent_logs,
    }


@app.get("/api/tasks/{task_id}", response_class=JSONResponse)
def api_get_task(task_id: str, _: bool = Depends(check_auth)):
    task = store.get_task_sync(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    events = store.get_order_events_sync(task_id)
    return {"task": task, "events": events}


@app.patch("/api/tasks/{task_id}", response_class=JSONResponse)
def api_update_task(task_id: str, req: TaskUpdateRequest, _: bool = Depends(check_auth)):
    existing = store.get_task_sync(task_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Task not found")

    updates: dict[str, Any] = {}
    if req.status is not None:
        updates["status"] = req.status
        if req.status in ("CLOSED", "CANCELLED", "INSUFFICIENT_BALANCE") and req.is_active is None:
            updates["is_active"] = 0
        elif req.status == "ACTIVE" and req.is_active is None:
            updates["is_active"] = 1
    if req.is_active is not None:
        updates["is_active"] = int(req.is_active)
    if req.note is not None:
        updates["note"] = req.note
    if req.pnl_krw is not None:
        updates["pnl_krw"] = float(req.pnl_krw)
    if req.pnl_pct is not None:
        updates["pnl_pct"] = float(req.pnl_pct)
    if req.outcome is not None:
        updates["outcome"] = req.outcome

    updated = store.update_task_sync(task_id, updates)
    return {"updated": updated, "task": store.get_task_sync(task_id)}


@app.delete("/api/tasks/{task_id}", response_class=JSONResponse)
def api_delete_task(
    task_id: str,
    force: bool = Query(default=False),
    delete_events: bool = Query(default=True),
    _: bool = Depends(check_auth),
):
    result = store.delete_task_sync(task_id=task_id, delete_events=delete_events, force=force)
    if not result["deleted"] and result["reason"] == "NOT_FOUND":
        raise HTTPException(status_code=404, detail="Task not found")
    return result


@app.get("/12345", response_class=PlainTextResponse)
def read_logs(
    lines: int = Query(default=300, ge=1, le=5000),
    _: bool = Depends(check_auth),
):
    if not os.path.exists(LOG_PATH):
        return f"Log file not found: {LOG_PATH}"
    with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
        buf = deque(f, maxlen=lines)
    return "".join(buf)

@app.get("/api/pnl/daily", response_class=JSONResponse)
def api_pnl_daily(
    from_date: str | None = Query(default=None),
    to_date: str | None = Query(default=None),
    _: bool = Depends(check_auth),
):
    conditions = ["status = 'CLOSED'"]
    params: list[Any] = []

    if from_date is not None:
        if not DATE_PARAM_RE.match(from_date):
            raise HTTPException(status_code=400, detail="from_date must be YYYY-MM-DD")
        conditions.append(f"{KST_DATE_EXPR} >= ?")
        params.append(from_date)

    if to_date is not None:
        if not DATE_PARAM_RE.match(to_date):
            raise HTTPException(status_code=400, detail="to_date must be YYYY-MM-DD")
        conditions.append(f"{KST_DATE_EXPR} <= ?")
        params.append(to_date)

    where_sql = " AND ".join(conditions)
    rows = query_db(
        f"""
        SELECT
            {KST_DATE_EXPR} AS date,
            COALESCE(SUM(COALESCE(pnl_krw, 0.0)), 0.0) AS total_pnl_krw,
            COUNT(*) AS task_count,
            SUM(CASE WHEN COALESCE(pnl_krw, 0.0) > 0 THEN 1 ELSE 0 END) AS win_count
        FROM tasks
        WHERE {where_sql}
        GROUP BY date
        ORDER BY date DESC
        """,
        tuple(params),
    )

    days = [
        {
            "date": r["date"],
            "total_pnl_krw": round(float(r.get("total_pnl_krw") or 0.0), 0),
            "task_count": int(r.get("task_count") or 0),
            "win_count": int(r.get("win_count") or 0),
        }
        for r in rows
        if r.get("date")
    ]
    total_pnl_krw = round(sum(d["total_pnl_krw"] for d in days), 0)
    return {"total_pnl_krw": total_pnl_krw, "days": days}


@app.get("/api/pnl/daily/{date}/tasks", response_class=JSONResponse)
def api_pnl_daily_tasks(
    date: str,
    only_profitable: bool = Query(default=True),
    _: bool = Depends(check_auth),
):
    if not DATE_PARAM_RE.match(date):
        raise HTTPException(status_code=400, detail="date must be YYYY-MM-DD")

    pnl_filter = " AND COALESCE(pnl_krw, 0.0) > 0" if only_profitable else ""
    rows = query_db(
        f"""
        SELECT
            task_id,
            market,
            buy_price,
            sell_price,
            buy_qty AS volume,
            COALESCE(pnl_krw, 0.0) AS pnl_krw,
            pnl_pct,
            sold_at,
            updated_at
        FROM tasks
        WHERE status = 'CLOSED'
          AND {KST_DATE_EXPR} = ?
          {pnl_filter}
        ORDER BY COALESCE(sold_at, updated_at, created_at) DESC
        """,
        (date,),
    )

    tasks = [
        {
            "task_id": r["task_id"],
            "market": r["market"],
            "buy_price": r.get("buy_price"),
            "sell_price": r.get("sell_price"),
            "volume": r.get("volume"),
            "pnl_krw": round(float(r.get("pnl_krw") or 0.0), 0),
            "pnl_pct": r.get("pnl_pct"),
            "sold_at": r.get("sold_at"),
            "updated_at": r.get("updated_at"),
        }
        for r in rows
    ]
    total_pnl_krw = round(sum(float(t["pnl_krw"] or 0.0) for t in tasks), 0)
    return {"date": date, "total_pnl_krw": total_pnl_krw, "tasks": tasks}