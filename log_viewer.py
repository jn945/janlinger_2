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
def api_status(_: bool = Depends(check_auth)):
    tasks = query_db("SELECT * FROM tasks ORDER BY created_at DESC LIMIT 200")
    events = query_db("SELECT * FROM order_events ORDER BY id DESC LIMIT 30")

    active_tasks = sorted(
        [t for t in tasks if t["status"] in ("ACTIVE", "PENDING_BUY")],
        key=lambda t: (t.get("created_at") or "", t.get("task_id") or ""),
        reverse=True,
    )
    closed_tasks = sorted(
        [t for t in tasks if t["status"] == "CLOSED"],
        key=lambda t: (
            t.get("sold_at") or t.get("updated_at") or t.get("created_at") or "",
            t.get("task_id") or "",
        ),
        reverse=True,
    )
    insuff_count = sum(1 for t in tasks if t["status"] == "INSUFFICIENT_BALANCE")

    total_pnl = sum(float(t["pnl_krw"] or 0.0) for t in closed_tasks)
    win_count = sum(1 for t in closed_tasks if (t["pnl_krw"] or 0) > 0)
    win_rate = (win_count / len(closed_tasks) * 100.0) if closed_tasks else 0.0
    active_invested = sum(float(t["buy_amount"] or 0.0) for t in active_tasks)

    recent_logs = ""
    if os.path.exists(LOG_PATH):
        with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
            recent_logs = "".join(deque(f, maxlen=80))

    return {
        "summary": {
            "total_pnl_krw": round(total_pnl, 0),
            "closed_count": len(closed_tasks),
            "win_count": win_count,
            "win_rate": round(win_rate, 1),
            "active_count": len(active_tasks),
            "active_invested_krw": round(active_invested, 0),
            "insufficient_count": insuff_count,
        },
        "markets": parse_latest_market_snapshots(),
        "active_tasks": active_tasks,
        "closed_tasks": closed_tasks[:20],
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


@app.get("/", response_class=HTMLResponse)
def dashboard(_: bool = Depends(check_auth)):
    return """<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>SigmaTrader 실시간 대시보드</title>
<style>
  :root {
    --bg: #0f172a; --card: #1e293b; --border: #334155;
    --text: #f1f5f9; --muted: #94a3b8;
    --green: #22c55e; --red: #ef4444; --blue: #38bdf8; --amber: #f59e0b;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--text); padding: 16px; }
  .container { max-width: 1280px; margin: 0 auto; }
  header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 16px; flex-wrap: wrap; gap: 8px; }
  h1 { font-size: 1.25rem; margin: 0; }
  .badge { font-size: 0.8rem; padding: 4px 10px; border-radius: 999px; background: #0284c733; color: var(--blue); border: 1px solid #0284c7; }
  .grid-4 { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px; margin-bottom: 16px; }
  .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 12px; margin-bottom: 16px; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 14px; }
  .card-title { font-size: 0.82rem; color: var(--muted); margin-bottom: 6px; }
  .card-val { font-size: 1.45rem; font-weight: 700; }
  .pos { color: var(--green); } .neg { color: var(--red); } .warn { color: var(--amber); }
  .sigma-bar-wrap { background: #0f172a; height: 10px; border-radius: 6px; overflow: hidden; margin-top: 8px; position: relative; }
  .sigma-bar { height: 100%; transition: width 0.3s; }
  table { width: 100%; border-collapse: collapse; font-size: 0.84rem; }
  th, td { text-align: left; padding: 8px 6px; border-bottom: 1px solid var(--border); white-space: nowrap; }
  th { color: var(--muted); font-weight: 600; }
  .table-wrap { overflow-x: auto; }
  .pill { padding: 2px 8px; border-radius: 6px; font-size: 0.75rem; font-weight: 600; }
  .pill-ACTIVE { background: #22c55e22; color: var(--green); }
  .pill-PENDING_BUY { background: #f59e0b22; color: var(--amber); }
  .pill-CLOSED { background: #38bdf822; color: var(--blue); }
  .pill-CANCELLED { background: #64748b33; color: #cbd5e1; }
  .pill-INSUFFICIENT_BALANCE { background: #ef444422; color: var(--red); }
  pre { background: #020617; border: 1px solid var(--border); border-radius: 8px; padding: 12px; font-size: 0.78rem; line-height: 1.45; max-height: 320px; overflow-y: auto; margin: 0; color: #cbd5e1; }
  .section-title { font-size: 0.95rem; font-weight: 700; margin: 0 0 10px 0; display: flex; justify-content: space-between; align-items: center; }
  .crud-row { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; align-items: center; }
  input, select, button {
    background: #0f172a; color: var(--text); border: 1px solid var(--border);
    border-radius: 6px; padding: 7px 10px; font-size: 0.84rem;
  }
  input[type="text"] { min-width: 260px; flex: 1; }
  button { cursor: pointer; font-weight: 600; }
  button:hover { border-color: var(--blue); }
  .btn-primary { background: #0284c7; border-color: #0284c7; color: #fff; }
  .btn-danger { background: #991b1b; border-color: #dc2626; color: #fff; }
  .task-link { cursor: pointer; text-decoration: underline; text-decoration-style: dotted; }
</style>
</head>
<body>
<div class="container">
  <header>
    <h1>📊 SigmaTrader (±3.0σ) 실시간 현황판</h1>
    <div>
      <span class="badge" id="lastSync">동기화 중...</span>
    </div>
  </header>

  <div class="grid-4">
    <div class="card">
      <div class="card-title">누적 실현손익 (CLOSED)</div>
      <div class="card-val" id="totalPnl">-</div>
    </div>
    <div class="card">
      <div class="card-title">승률 / 청산 건수</div>
      <div class="card-val" id="winRate">-</div>
    </div>
    <div class="card">
      <div class="card-title">활성·대기 포지션 (투자원금)</div>
      <div class="card-val" id="activeSummary">-</div>
    </div>
    <div class="card">
      <div class="card-title">잔액부족 스킵 건수</div>
      <div class="card-val warn" id="insuffCount">-</div>
    </div>
  </div>

  <div class="grid-2" id="marketCards"></div>

  <div class="card" style="margin-bottom: 16px;">
    <div class="section-title"><span>🟢 활성 & 대기 중 Task (매도 감시 대상 · 생성시각 최신순 · ID 클릭 시 관리창에 입력)</span></div>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Task ID</th><th>마켓</th><th>상태</th><th>진입 시그마</th>
            <th>목표/체결 매수가</th><th>수량</th><th>투자원금</th><th>생성시각(KST)</th>
          </tr>
        </thead>
        <tbody id="activeBody"></tbody>
      </table>
    </div>
  </div>

  <div class="card" style="margin-bottom: 16px;">
    <div class="section-title"><span>💰 최근 청산 완료 내역 (CLOSED · 청산시각 최신순)</span></div>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Task ID</th><th>마켓</th><th>매수→매도 시그마</th>
            <th>매수가 → 매도가</th><th>실현손익</th><th>수익률</th><th>청산시각(KST)</th>
          </tr>
        </thead>
        <tbody id="closedBody"></tbody>
      </table>
    </div>
  </div>

  <div class="card" style="margin-bottom: 16px;">
    <div class="section-title"><span>🛠️ Task ID 관리 (조회 · 상태/메모 수정 · 삭제)</span></div>
    <div class="crud-row">
      <input type="text" id="crudTaskId" placeholder="task_id 입력 (예: tsk_KRW-ETH_20261201_...)" />
      <button class="btn-primary" onclick="loadTaskDetail()">조회</button>
      <select id="crudStatus">
        <option value="">상태 유지</option>
        <option value="ACTIVE">ACTIVE</option>
        <option value="PENDING_BUY">PENDING_BUY</option>
        <option value="CLOSED">CLOSED</option>
        <option value="CANCELLED">CANCELLED</option>
        <option value="INSUFFICIENT_BALANCE">INSUFFICIENT_BALANCE</option>
      </select>
      <input type="text" id="crudNote" placeholder="메모(note) 수정 내용" style="min-width: 180px;" />
      <button onclick="updateTask()">수정 저장</button>
      <label style="font-size:0.82rem; color:var(--muted);"><input type="checkbox" id="crudForce" /> 강제삭제(ACTIVE/PENDING)</label>
      <button class="btn-danger" onclick="deleteTask()">삭제</button>
    </div>
    <pre id="crudResult" style="max-height: 220px;">Task ID를 입력하고 [조회]를 누르거나 표의 Task ID를 클릭하세요.</pre>
  </div>

  <div class="card" style="margin-bottom: 16px;">
    <div class="section-title"><span>⚡ 최근 주문 이벤트 & 주문 사유 (order_sigma)</span></div>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>시각(KST)</th><th>Task ID</th><th>마켓</th><th>구분</th>
            <th>주문 시그마</th><th>주문가격</th><th>수량</th><th>상태</th>
          </tr>
        </thead>
        <tbody id="eventBody"></tbody>
      </table>
    </div>
  </div>

  <div class="card">
    <div class="section-title">
      <span>📜 실시간 엔진 로그 (최근 80줄)</span>
      <a href="/12345" target="_blank" style="color: var(--blue); font-size: 0.8rem; text-decoration: none;">전체 텍스트 보기 ↗</a>
    </div>
    <pre id="logBox">로딩 중...</pre>
  </div>
</div>

<script>
const fmtNum = (v) => v == null ? "-" : Number(v).toLocaleString("ko-KR");
const fmtSigma = (v) => v == null ? "-" : (Number(v) >= 0 ? "+" : "") + Number(v).toFixed(2) + "σ";
const fmtKst = (v) => {
  if (!v) return "-";
  const s = String(v).trim();
  const hasTz = /[zZ]|[+-]\d{2}:?\d{2}$/.test(s);
  const iso = hasTz ? s : `${s.replace(" ", "T")}Z`;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return s.slice(0, 19).replace("T", " ");
  const parts = new Intl.DateTimeFormat("sv-SE", {
    timeZone: "Asia/Seoul",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).formatToParts(d);
  const map = Object.fromEntries(parts.map((p) => [p.type, p.value]));
  return `${map.year}-${map.month}-${map.day} ${map.hour}:${map.minute}:${map.second}`;
};
const parseTs = (v) => {
  if (!v) return 0;
  const s = String(v).trim();
  const hasTz = /[zZ]|[+-]\d{2}:?\d{2}$/.test(s);
  const t = Date.parse(hasTz ? s : `${s.replace(" ", "T")}Z`);
  return Number.isNaN(t) ? 0 : t;
};

function selectTaskId(id) {
  document.getElementById("crudTaskId").value = id;
  loadTaskDetail();
}

async function loadTaskDetail() {
  const id = document.getElementById("crudTaskId").value.trim();
  const out = document.getElementById("crudResult");
  if (!id) { out.textContent = "task_id를 입력하세요."; return; }
  const res = await fetch(`/api/tasks/${encodeURIComponent(id)}`);
  const data = await res.json();
  if (!res.ok) { out.textContent = JSON.stringify(data, null, 2); return; }
  if (data.task && data.task.note != null) {
    document.getElementById("crudNote").value = data.task.note;
  }
  out.textContent = JSON.stringify(data, null, 2);
}

async function updateTask() {
  const id = document.getElementById("crudTaskId").value.trim();
  const out = document.getElementById("crudResult");
  if (!id) { out.textContent = "수정할 task_id를 입력하세요."; return; }
  const payload = {};
  const statusVal = document.getElementById("crudStatus").value;
  const noteVal = document.getElementById("crudNote").value;
  if (statusVal) payload.status = statusVal;
  payload.note = noteVal;

  const res = await fetch(`/api/tasks/${encodeURIComponent(id)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  out.textContent = JSON.stringify(data, null, 2);
  if (res.ok) refresh();
}

async function deleteTask() {
  const id = document.getElementById("crudTaskId").value.trim();
  const out = document.getElementById("crudResult");
  if (!id) { out.textContent = "삭제할 task_id를 입력하세요."; return; }
  const force = document.getElementById("crudForce").checked;
  if (!confirm(`정말 [${id}] Task를 삭제하시겠습니까? (force=${force})`)) return;

  const res = await fetch(`/api/tasks/${encodeURIComponent(id)}?force=${force}&delete_events=true`, {
    method: "DELETE",
  });
  const data = await res.json();
  out.textContent = JSON.stringify(data, null, 2);
  if (res.ok) refresh();
}

async function refresh() {
  try {
    const res = await fetch("/api/status");
    if (!res.ok) throw new Error("HTTP " + res.status);
    const data = await res.json();

    const s = data.summary;
    const pnlEl = document.getElementById("totalPnl");
    pnlEl.textContent = (s.total_pnl_krw >= 0 ? "+" : "") + fmtNum(s.total_pnl_krw) + "원";
    pnlEl.className = "card-val " + (s.total_pnl_krw >= 0 ? "pos" : "neg");

    document.getElementById("winRate").textContent = `${s.win_rate}% (${s.win_count}/${s.closed_count}건)`;
    document.getElementById("activeSummary").textContent = `${s.active_count}건 (${fmtNum(s.active_invested_krw)}원)`;
    document.getElementById("insuffCount").textContent = `${s.insufficient_count}건`;

    const mWrap = document.getElementById("marketCards");
    const markets = Object.values(data.markets);
    if (markets.length === 0) {
      mWrap.innerHTML = `<div class="card"><div class="card-title">시세 스냅샷 대기 중</div><div>1분봉 로그가 쌓이면 자동 표시됩니다.</div></div>`;
    } else {
      mWrap.innerHTML = markets.map(m => {
        const pct = Math.min(100, Math.max(0, ((m.sigma + 3.5) / 7.0) * 100));
        const color = m.sigma <= -3.0 ? "#22c55e" : (m.sigma >= 3.0 ? "#ef4444" : "#38bdf8");
        return `
          <div class="card">
            <div class="card-title">${m.market} · 기준 ${m.updated_at}</div>
            <div style="display:flex; justify-content:space-between; align-items:baseline;">
              <span class="card-val">${m.price}원</span>
              <span style="font-weight:700; color:${color}; font-size:1.15rem;">${fmtSigma(m.sigma)}</span>
            </div>
            <div style="font-size:0.8rem; color:var(--muted); margin-top:4px;">20SMA: ${m.sma}원 · 알람발생: ${m.alarm ? "YES" : "NO"}</div>
            <div class="sigma-bar-wrap"><div class="sigma-bar" style="width:${pct}%; background:${color};"></div></div>
          </div>`;
      }).join("");
    }

    const activeTasks = [...(data.active_tasks || [])].sort((a, b) => {
      const diff = parseTs(b.created_at) - parseTs(a.created_at);
      return diff !== 0 ? diff : String(b.task_id || "").localeCompare(String(a.task_id || ""));
    });
    const activeBody = document.getElementById("activeBody");
    activeBody.innerHTML = activeTasks.length ? activeTasks.map(t => `
      <tr>
        <td><code class="task-link" onclick="selectTaskId('${t.task_id}')">${t.task_id}</code></td>
        <td><b>${t.market}</b></td>
        <td><span class="pill pill-${t.status}">${t.status}</span></td>
        <td><b>${fmtSigma(t.buy_sigma ?? t.order_sigma)}</b></td>
        <td>${fmtNum(t.buy_price ?? t.target_buy_price)}원</td>
        <td>${t.buy_qty ? Number(t.buy_qty).toFixed(6) : "-"}</td>
        <td>${fmtNum(t.buy_amount)}원</td>
        <td>${fmtKst(t.created_at)}</td>
      </tr>`).join("") : `<tr><td colspan="8" style="color:var(--muted);">현재 활성 또는 매수 대기 중인 Task가 없습니다.</td></tr>`;

    const closedTasks = [...(data.closed_tasks || [])].sort((a, b) => {
      const diff = parseTs(b.sold_at || b.updated_at || b.created_at) - parseTs(a.sold_at || a.updated_at || a.created_at);
      return diff !== 0 ? diff : String(b.task_id || "").localeCompare(String(a.task_id || ""));
    });
    const closedBody = document.getElementById("closedBody");
    closedBody.innerHTML = closedTasks.length ? closedTasks.map(t => {
      const pnl = Number(t.pnl_krw || 0);
      const cls = pnl >= 0 ? "pos" : "neg";
      return `
        <tr>
          <td><code class="task-link" onclick="selectTaskId('${t.task_id}')">${t.task_id}</code></td>
          <td><b>${t.market}</b></td>
          <td>${fmtSigma(t.buy_sigma)} → <b>${fmtSigma(t.sell_sigma)}</b></td>
          <td>${fmtNum(t.buy_price)} → <b>${fmtNum(t.sell_price)}원</b></td>
          <td class="${cls}"><b>${pnl >= 0 ? "+" : ""}${fmtNum(pnl)}원</b></td>
          <td class="${cls}">${t.pnl_pct != null ? (t.pnl_pct >= 0 ? "+" : "") + Number(t.pnl_pct).toFixed(2) + "%" : "-"}</td>
          <td>${fmtKst(t.sold_at)}</td>
        </tr>`;
    }).join("") : `<tr><td colspan="7" style="color:var(--muted);">청산 완료된 거래 내역이 없습니다.</td></tr>`;

    const eventBody = document.getElementById("eventBody");
    eventBody.innerHTML = data.recent_events.length ? data.recent_events.map(e => `
      <tr>
        <td>${fmtKst(e.created_at)}</td>
        <td><code class="task-link" onclick="selectTaskId('${e.task_id}')">${e.task_id}</code></td>
        <td><b>${e.market}</b></td>
        <td class="${e.side === 'bid' ? 'pos' : 'neg'}"><b>${e.side === 'bid' ? '매수(BID)' : '매도(ASK)'}</b></td>
        <td><b>${fmtSigma(e.order_sigma)}</b></td>
        <td>${fmtNum(e.price)}원</td>
        <td>${e.volume ? Number(e.volume).toFixed(6) : "-"}</td>
        <td>${e.state}</td>
      </tr>`).join("") : `<tr><td colspan="8" style="color:var(--muted);">기록된 주문 이벤트가 없습니다.</td></tr>`;

    const logBox = document.getElementById("logBox");
    const isAtBottom = logBox.scrollHeight - logBox.scrollTop <= logBox.clientHeight + 30;
    logBox.textContent = data.recent_logs || "로그 없음";
    if (isAtBottom) logBox.scrollTop = logBox.scrollHeight;

    document.getElementById("lastSync").textContent = "갱신: " + new Date().toLocaleTimeString("ko-KR");
  } catch (err) {
    document.getElementById("lastSync").textContent = "오류: " + err.message;
  }
}

refresh();
setInterval(refresh, 5000);
</script>
</body>
</html>"""