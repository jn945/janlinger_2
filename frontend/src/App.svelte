<script lang="ts">
  import { onMount, onDestroy } from 'svelte';

  let data: any = $state(null);
  let lastSync = $state('동기화 중...');
  let crudTaskId = $state('');
  let crudStatus = $state('');
  let crudNote = $state('');
  let crudForce = $state(false);
  let crudResult = $state('Task ID를 입력하고 [조회]를 누르거나 표의 Task ID를 클릭하세요.');
  let timer: ReturnType<typeof setInterval> | null = null;

  const fmtNum = (v: unknown) =>
    v == null || v === '' ? '-' : Number(v).toLocaleString('ko-KR');

  const fmtSigma = (v: unknown) =>
    v == null || v === '' ? '-' : `${Number(v) >= 0 ? '+' : ''}${Number(v).toFixed(2)}σ`;

  const fmtKst = (v: unknown) => {
    if (!v) return '-';
    const s = String(v).trim();
    const hasTz = /[zZ]|[+-]\d{2}:?\d{2}$/.test(s);
    const d = new Date(hasTz ? s : `${s.replace(' ', 'T')}Z`);
    if (Number.isNaN(d.getTime())) return s.slice(0, 19).replace('T', ' ');
    return new Intl.DateTimeFormat('sv-SE', {
      timeZone: 'Asia/Seoul',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false,
    }).format(d);
  };

  async function refresh() {
    try {
      const res = await fetch('/api/status');
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      data = await res.json();
      lastSync = `갱신: ${new Date().toLocaleTimeString('ko-KR')}`;
    } catch (err) {
      lastSync = `오류: ${(err as Error).message}`;
    }
  }

  async function selectTaskId(id: string) {
    crudTaskId = id;
    await loadTaskDetail();
  }

  async function loadTaskDetail() {
    const id = crudTaskId.trim();
    if (!id) {
      crudResult = 'task_id를 입력하세요.';
      return;
    }
    const res = await fetch(`/api/tasks/${encodeURIComponent(id)}`);
    const body = await res.json();
    if (res.ok && body.task?.note != null) {
      crudNote = body.task.note;
    }
    crudResult = JSON.stringify(body, null, 2);
  }

  async function updateTask() {
    const id = crudTaskId.trim();
    if (!id) {
      crudResult = '수정할 task_id를 입력하세요.';
      return;
    }
    const payload: Record<string, unknown> = { note: crudNote };
    if (crudStatus) payload.status = crudStatus;

    const res = await fetch(`/api/tasks/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const body = await res.json();
    crudResult = JSON.stringify(body, null, 2);
    if (res.ok) await refresh();
  }

  async function deleteTask() {
    const id = crudTaskId.trim();
    if (!id) {
      crudResult = '삭제할 task_id를 입력하세요.';
      return;
    }
    if (!confirm(`정말 [${id}] Task를 삭제하시겠습니까? (force=${crudForce})`)) return;

    const res = await fetch(
      `/api/tasks/${encodeURIComponent(id)}?force=${crudForce}&delete_events=true`,
      { method: 'DELETE' }
    );
    const body = await res.json();
    crudResult = JSON.stringify(body, null, 2);
    if (res.ok) await refresh();
  }

  onMount(() => {
    refresh();
    timer = setInterval(refresh, 5000);
  });

  onDestroy(() => {
    if (timer) clearInterval(timer);
  });
</script>

<main class="mx-auto max-w-7xl space-y-4 bg-slate-950 p-4 text-slate-100">
  <header class="flex flex-wrap items-center justify-between gap-2">
    <h1 class="text-xl font-bold">📊 SigmaTrader (±3.0σ) 실시간 현황판</h1>
    <span class="rounded-full border border-sky-700 bg-sky-950 px-3 py-1 text-xs text-sky-300">
      {lastSync}
    </span>
  </header>

  {#if data}
    <section class="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
      <div class="rounded-xl border border-slate-800 bg-slate-900 p-4">
        <div class="text-xs text-slate-400">누적 실현손익 (CLOSED)</div>
        <div class="mt-1 text-2xl font-bold {data.summary.total_pnl_krw >= 0 ? 'text-emerald-400' : 'text-rose-400'}">
          {data.summary.total_pnl_krw >= 0 ? '+' : ''}{fmtNum(data.summary.total_pnl_krw)}원
        </div>
      </div>

      <div class="rounded-xl border border-slate-800 bg-slate-900 p-4">
        <div class="text-xs text-slate-400">승률 / 청산 건수</div>
        <div class="mt-1 text-2xl font-bold">
          {data.summary.win_rate}% ({data.summary.win_count}/{data.summary.closed_count}건)
        </div>
      </div>

      <div class="rounded-xl border border-slate-800 bg-slate-900 p-4">
        <div class="text-xs text-slate-400">활성·대기 포지션 (투자원금)</div>
        <div class="mt-1 text-2xl font-bold">
          {data.summary.active_count}건 ({fmtNum(data.summary.active_invested_krw)}원)
        </div>
      </div>

      <div class="rounded-xl border border-slate-800 bg-slate-900 p-4">
        <div class="text-xs text-slate-400">잔액부족 스킵 건수</div>
        <div class="mt-1 text-2xl font-bold text-amber-400">
          {data.summary.insufficient_count}건
        </div>
      </div>
    </section>

    <section class="grid grid-cols-1 gap-3 md:grid-cols-2">
      {#each Object.values(data.markets || {}) as m (m.market)}
        <div class="rounded-xl border border-slate-800 bg-slate-900 p-4">
          <div class="text-xs text-slate-400">{m.market} · 기준 {m.updated_at}</div>
          <div class="mt-1 flex items-baseline justify-between">
            <span class="text-2xl font-bold">{m.price}원</span>
            <span class="font-bold {m.sigma <= -3.0 ? 'text-emerald-400' : m.sigma >= 3.0 ? 'text-rose-400' : 'text-sky-400'}">
              {fmtSigma(m.sigma)}
            </span>
          </div>
          <div class="mt-1 text-xs text-slate-400">
            20SMA: {m.sma}원 · 알람발생: {m.alarm ? 'YES' : 'NO'}
          </div>
        </div>
      {/each}
    </section>

    <section class="rounded-xl border border-slate-800 bg-slate-900 p-4">
      <h2 class="mb-3 text-sm font-bold">🟢 활성 & 대기 중 Task</h2>
      <div class="overflow-x-auto">
        <table class="w-full border-collapse text-left text-sm">
          <thead>
            <tr class="border-b border-slate-800 text-slate-400">
              <th class="p-2">Task ID</th>
              <th class="p-2">마켓</th>
              <th class="p-2">상태</th>
              <th class="p-2">진입 시그마</th>
              <th class="p-2">매수가</th>
              <th class="p-2">투자원금</th>
              <th class="p-2">생성시각(KST)</th>
            </tr>
          </thead>
          <tbody>
            {#each data.active_tasks || [] as t}
              <tr class="border-b border-slate-800/60">
                <td class="p-2">
                  <button class="cursor-pointer font-mono text-xs underline decoration-dotted" onclick={() => selectTaskId(t.task_id)}>
                    {t.task_id}
                  </button>
                </td>
                <td class="p-2 font-bold">{t.market}</td>
                <td class="p-2">{t.status}</td>
                <td class="p-2 font-bold">{fmtSigma(t.buy_sigma ?? t.order_sigma)}</td>
                <td class="p-2">{fmtNum(t.buy_price ?? t.target_buy_price)}원</td>
                <td class="p-2">{fmtNum(t.buy_amount)}원</td>
                <td class="p-2">{fmtKst(t.created_at)}</td>
              </tr>
            {:else}
              <tr><td colspan="7" class="p-3 text-slate-400">활성 또는 매수 대기 중인 Task가 없습니다.</td></tr>
            {/each}
          </tbody>
        </table>
      </div>
    </section>

    <section class="rounded-xl border border-slate-800 bg-slate-900 p-4 space-y-3">
      <h2 class="text-sm font-bold">🛠️ Task ID 관리</h2>
      <div class="flex flex-wrap items-center gap-2">
        <input
          type="text"
          bind:value={crudTaskId}
          placeholder="task_id 입력"
          class="min-w-60 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-sm"
        />
        <button class="rounded-lg bg-sky-600 px-3 py-1.5 text-sm font-semibold" onclick={loadTaskDetail}>조회</button>
        <select bind:value={crudStatus} class="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-sm">
          <option value="">상태 유지</option>
          <option value="ACTIVE">ACTIVE</option>
          <option value="PENDING_BUY">PENDING_BUY</option>
          <option value="CLOSED">CLOSED</option>
          <option value="CANCELLED">CANCELLED</option>
          <option value="INSUFFICIENT_BALANCE">INSUFFICIENT_BALANCE</option>
        </select>
        <input
          type="text"
          bind:value={crudNote}
          placeholder="메모(note) 수정"
          class="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-sm"
        />
        <button class="rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-sm font-semibold" onclick={updateTask}>수정 저장</button>
        <label class="flex items-center gap-1 text-xs text-slate-400">
          <input type="checkbox" bind:checked={crudForce} /> 강제삭제
        </label>
        <button class="rounded-lg bg-rose-900 px-3 py-1.5 text-sm font-semibold" onclick={deleteTask}>삭제</button>
      </div>
      <pre class="max-h-56 overflow-auto rounded-lg border border-slate-800 bg-slate-950 p-3 text-xs text-slate-300">{crudResult}</pre>
    </section>

    <section class="rounded-xl border border-slate-800 bg-slate-900 p-4">
      <div class="mb-2 flex items-center justify-between">
        <h2 class="text-sm font-bold">📜 실시간 엔진 로그</h2>
        <a href="/12345" target="_blank" class="text-xs text-sky-400 hover:underline">전체 텍스트 보기 ↗</a>
      </div>
      <pre class="max-h-72 overflow-auto rounded-lg border border-slate-800 bg-slate-950 p-3 text-xs text-slate-300">{data.recent_logs || '로그 없음'}</pre>
    </section>
  {/if}
</main>