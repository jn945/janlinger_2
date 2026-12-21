<script lang="ts">
  import { onMount, onDestroy, tick } from 'svelte';
  import TaskDetailView from './components/TaskDetailView.svelte';
  import ProfitDetailView from './components/ProfitDetailView.svelte';
  import { toNum, fmtNum, fmtSigma, fmtPct, getSignedColor, fmtKst } from './lib/format';
  import { type ViewMode, parseTaskIdFromPath, readLocationState, navigateTo } from './lib/navigation';

  const SVC_UNIT_KRW = 40_000;
  const POLL_INTERVAL_MS = 5_000;
  const FEE_RATE = 0.0005;

  let data: any = $state(null);
  let lastSync = $state('동기화 중...');
  let pathname = $state('/');
  let activeView = $state<ViewMode>('dashboard');

  let crudTaskId = $state('');
  let crudStatus = $state('');
  let crudNote = $state('');
  let crudForce = $state(false);
  let crudBusy = $state(false);
  let crudResult = $state('Task ID를 입력하고 [조회]를 누르거나 표의 Task ID를 클릭하세요.');

  let logBoxEl: HTMLPreElement | null = $state(null);
  let pollTimer: ReturnType<typeof setInterval> | null = null;
  let activeFetchController: AbortController | null = null;
  let isRefreshing = false;

  let activeTaskId = $derived(parseTaskIdFromPath(pathname));

  function applyNavigation(opts: { path?: string; view?: ViewMode; mode?: 'push' | 'replace' }) {
    const state = navigateTo(opts);
    pathname = state.pathname;
    activeView = state.view;
  }

  function syncLocationState() {
    const state = readLocationState();
    pathname = state.pathname;
    activeView = state.view;
  }

  function openProfitView() {
    applyNavigation({ path: '/', view: 'profit', mode: 'push' });
  }

  function openHoldingsView() {
    applyNavigation({ path: '/', view: 'holdings', mode: 'push' });
  }

  function navigateToTask(id: string) {
    if (!id) return;
    crudTaskId = id;
    applyNavigation({ path: `/${encodeURIComponent(id)}`, view: 'dashboard', mode: 'push' });
  }

  function navigateHome() {
    applyNavigation({ path: '/', view: 'dashboard', mode: 'push' });
  }

  const parseTs = (v: unknown) => {
    if (!v) return 0;
    const s = String(v).trim();
    const hasTz = /[zZ]|[+-]\d{2}:?\d{2}$/.test(s);
    const t = Date.parse(hasTz ? s : `${s.replace(' ', 'T')}Z`);
    return Number.isNaN(t) ? 0 : t;
  };

  const getSigmaColor = (sigma: number) => {
    if (sigma <= -3.0) return '#22c55e';
    if (sigma >= 3.0) return '#ef4444';
    return '#38bdf8';
  };

  const getSigmaPct = (sigma: number) =>
    Math.min(100, Math.max(0, ((Number(sigma) + 3.5) / 7.0) * 100));

  const pillClass = (status: string) => {
    const map: Record<string, string> = {
      ACTIVE: 'bg-emerald-500/15 text-emerald-400',
      PENDING_BUY: 'bg-amber-500/15 text-amber-400',
      PENDING_SELL: 'bg-purple-500/15 text-purple-300',
      CLOSED: 'bg-sky-400/15 text-sky-400',
      CANCELLED: 'bg-slate-500/20 text-slate-300',
      INSUFFICIENT_BALANCE: 'bg-red-500/15 text-red-400',
    };
    return map[status] || 'bg-slate-700 text-slate-200';
  };

  let markets = $derived(Object.values(data?.markets || {}) as any[]);

  let priceByMarket = $derived.by(() => {
    const exact: Record<string, number> = {};
    const normalized: Record<string, number> = {};
    for (const m of markets) {
      const p = toNum(m?.price);
      if (m?.market && p !== null && p > 0) {
        exact[m.market] = p;
        const norm = String(m.market).replace(/^KRW-/, '').trim().toUpperCase();
        if (norm) normalized[norm] = p;
      }
    }
    return { exact, normalized };
  });

  function getCurrentPrice(row: any): number | null {
    const direct = toNum(row?.current_price) ?? toNum(priceByMarket.exact[row?.market]);
    if (direct !== null && direct > 0) return direct;

    const target = String(row?.market ?? '').replace(/^KRW-/, '').trim().toUpperCase();
    if (!target) return null;
    const fallback = toNum(priceByMarket.normalized[target]);
    return fallback !== null && fallback > 0 ? fallback : null;
  }

  function calcDiffPct(row: any): number | null {
    const basePrice = toNum(row?.buy_price ?? row?.target_buy_price);
    const currentPrice = getCurrentPrice(row);
    if (!basePrice || basePrice <= 0 || !currentPrice || currentPrice <= 0) return null;

    const netCurrent = currentPrice * (1 - FEE_RATE);
    const grossBase = basePrice * (1 + FEE_RATE);
    return ((netCurrent - grossBase) / grossBase) * 100;
  }

  let activeTasks = $derived.by(() => {
    const list = [...(data?.active_tasks || [])];
    return list.sort((a, b) => {
      const diff = parseTs(b.created_at) - parseTs(a.created_at);
      return diff !== 0 ? diff : String(b.task_id || '').localeCompare(String(a.task_id || ''));
    });
  });

  let closedTasks = $derived.by(() => {
    const list = [...(data?.closed_tasks || [])];
    return list.sort((a, b) => {
      const diff =
        parseTs(b.sold_at || b.updated_at || b.created_at) -
        parseTs(a.sold_at || a.updated_at || a.created_at);
      return diff !== 0 ? diff : String(b.task_id || '').localeCompare(String(a.task_id || ''));
    });
  });

  let recentEvents = $derived((data?.recent_events || []) as any[]);
  let krwBalance = $derived(toNum(data?.summary?.current_krw_balance));
  let totalPnlKrw = $derived(toNum(data?.summary?.total_pnl_krw) ?? 0);

  async function requestJson(url: string, init?: RequestInit) {
    const res = await fetch(url, init);
    const text = await res.text();
    let body: any = null;
    try {
      body = text ? JSON.parse(text) : null;
    } catch {
      body = { raw: text };
    }
    return { ok: res.ok, status: res.status, body };
  }

  async function loadTaskDetail() {
    const id = crudTaskId.trim();
    if (!id) {
      crudResult = 'task_id를 입력하세요.';
      return;
    }
    crudBusy = true;
    try {
      const { ok, status, body } = await requestJson(`/api/tasks/${encodeURIComponent(id)}`);
      if (ok && body?.task?.note != null) crudNote = body.task.note;
      crudResult = JSON.stringify(ok ? body : { status, ...body }, null, 2);
    } catch (err) {
      crudResult = `조회 오류: ${(err as Error).message}`;
    } finally {
      crudBusy = false;
    }
  }

  async function updateTask() {
    const id = crudTaskId.trim();
    if (!id) {
      crudResult = '수정할 task_id를 입력하세요.';
      return;
    }
    crudBusy = true;
    try {
      const payload: Record<string, unknown> = { note: crudNote };
      if (crudStatus) payload.status = crudStatus;
      const { ok, status, body } = await requestJson(`/api/tasks/${encodeURIComponent(id)}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      crudResult = JSON.stringify(ok ? body : { status, ...body }, null, 2);
      if (ok) await refresh(true);
    } catch (err) {
      crudResult = `수정 오류: ${(err as Error).message}`;
    } finally {
      crudBusy = false;
    }
  }

  async function deleteTask() {
    const id = crudTaskId.trim();
    if (!id) {
      crudResult = '삭제할 task_id를 입력하세요.';
      return;
    }
    if (!confirm(`정말 [${id}] Task를 삭제하시겠습니까? (force=${crudForce})`)) return;
    crudBusy = true;
    try {
      const { ok, status, body } = await requestJson(
        `/api/tasks/${encodeURIComponent(id)}?force=${crudForce}&delete_events=true`,
        { method: 'DELETE' }
      );
      crudResult = JSON.stringify(ok ? body : { status, ...body }, null, 2);
      if (ok) await refresh(true);
    } catch (err) {
      crudResult = `삭제 오류: ${(err as Error).message}`;
    } finally {
      crudBusy = false;
    }
  }

  async function refresh(force = false) {
    if (isRefreshing && !force) return;
    isRefreshing = true;

    activeFetchController?.abort();
    const controller = new AbortController();
    activeFetchController = controller;

    try {
      const wasAtBottom = logBoxEl
        ? logBoxEl.scrollHeight - logBoxEl.scrollTop <= logBoxEl.clientHeight + 30
        : true;

      const res = await fetch('/api/status', { signal: controller.signal });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      data = await res.json();
      lastSync = `갱신: ${new Date().toLocaleTimeString('ko-KR')}`;

      await tick();
      if (logBoxEl && wasAtBottom) {
        logBoxEl.scrollTop = logBoxEl.scrollHeight;
      }
    } catch (err) {
      if ((err as Error).name === 'AbortError') return;
      lastSync = `오류: ${(err as Error).message}`;
    } finally {
      if (activeFetchController === controller) {
        activeFetchController = null;
      }
      isRefreshing = false;
    }
  }

  onMount(() => {
    syncLocationState();
    window.addEventListener('popstate', syncLocationState);
    refresh(true);
    pollTimer = setInterval(() => {
      if (typeof document === 'undefined' || document.visibilityState === 'visible') {
        refresh(false);
      }
    }, POLL_INTERVAL_MS);
  });

  onDestroy(() => {
    window.removeEventListener('popstate', syncLocationState);
    activeFetchController?.abort();
    if (pollTimer) clearInterval(pollTimer);
  });
</script>

<div class="min-h-screen bg-[#0f172a] p-4 text-[#f1f5f9]">
  <div class="mx-auto max-w-[1280px] space-y-4">
    <!-- 상시 고정 헤더 -->
    <header class="sticky top-0 z-30 flex flex-wrap items-center justify-between gap-2 bg-[#0f172a]/95 py-1 backdrop-blur">
      <button
        type="button"
        onclick={navigateHome}
        class="m-0 cursor-pointer bg-transparent p-0 text-left text-xl font-bold text-[#f1f5f9] hover:text-[#38bdf8]"
      >
        📊 SigmaTrader (±3.0σ) 실시간 현황판
      </button>
      <span class="rounded-full border border-[#0284c7] bg-[#0284c7]/20 px-2.5 py-1 text-xs text-[#38bdf8]">
        {lastSync}
      </span>
    </header>

    <!-- 상시 고정 4개 요약 카드 -->
    {#if data?.summary}
      {@const s = data.summary}
      <section class="sticky top-11 z-20 grid grid-cols-1 gap-3 bg-[#0f172a]/95 py-1 backdrop-blur sm:grid-cols-2 lg:grid-cols-4">
        <button
          type="button"
          onclick={openProfitView}
          class="cursor-pointer rounded-[10px] border bg-[#1e293b] p-3.5 text-left transition hover:border-[#38bdf8] {activeView === 'profit'
            ? 'border-[#38bdf8] ring-1 ring-[#38bdf8]/40'
            : 'border-[#334155]'}"
        >
          <div class="mb-1.5 flex items-center justify-between text-[0.82rem] text-[#94a3b8]">
            <span>누적 실현손익 (CLOSED)</span>
            <span class="text-[11px] text-[#38bdf8]">상세 →</span>
          </div>
          <div class="text-[1.45rem] font-bold {totalPnlKrw >= 0 ? 'text-[#22c55e]' : 'text-[#ef4444]'}">
            {totalPnlKrw >= 0 ? '+' : ''}{fmtNum(totalPnlKrw)}원
          </div>
        </button>

        <button
          type="button"
          onclick={openHoldingsView}
          class="cursor-pointer rounded-[10px] border bg-[#1e293b] p-3.5 text-left transition hover:border-[#38bdf8] {activeView === 'holdings'
            ? 'border-[#38bdf8] ring-1 ring-[#38bdf8]/40'
            : 'border-[#334155]'}"
        >
          <div class="mb-1.5 flex items-center justify-between text-[0.82rem] text-[#94a3b8]">
            <span>재고 자산 (ACTIVE Position)</span>
            <span class="text-[11px] text-[#38bdf8]">상세 →</span>
          </div>
          <div class="text-[1.45rem] font-bold text-[#f1f5f9]">
            {s.active_count} EA ({fmtNum(s.active_invested_krw)}원)
          </div>
        </button>

        <div class="rounded-[10px] border border-[#334155] bg-[#1e293b] p-3.5">
          <div class="mb-1.5 text-[0.82rem] text-[#94a3b8]">SVC Unit (주문 가능 KRW | 40)</div>
          {#if krwBalance === null}
            <div class="text-[1.45rem] font-bold">-</div>
          {:else}
            <div class="text-[1.45rem] font-bold">
              {Math.trunc(krwBalance / SVC_UNIT_KRW)} EA ({fmtNum(krwBalance)}원)
            </div>
          {/if}
        </div>

        <div class="rounded-[10px] border border-[#334155] bg-[#1e293b] p-3.5">
          <div class="mb-1.5 text-[0.82rem] text-[#94a3b8]">잔액부족 스킵 건수</div>
          <div class="text-[1.45rem] font-bold text-[#f59e0b]">
            {s.insufficient_count}건
          </div>
        </div>
      </section>
    {/if}

    <!-- 본문 스위칭 영역 -->
    {#if activeView === 'profit'}
      <ProfitDetailView
        closedTasks={closedTasks}
        onBack={() => applyNavigation({ path: '/', view: 'dashboard', mode: 'replace' })}
        onSelectTask={(id) => navigateToTask(id)}
      />
    {:else if activeTaskId}
      <TaskDetailView
        taskId={activeTaskId}
        fallbackEvents={recentEvents}
        onBack={navigateHome}
      />
    {:else if activeView === 'holdings'}
      <section class="rounded-[10px] border border-[#334155] bg-[#1e293b] p-3.5">
        <div class="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div class="text-[0.95rem] font-bold">📦 재고 자산 상세 (ACTIVE Positions)</div>
          <button
            type="button"
            onclick={navigateHome}
            class="cursor-pointer rounded-[6px] border border-[#334155] bg-[#0f172a] px-2.5 py-1 text-xs font-semibold text-[#cbd5e1] hover:border-[#38bdf8]"
          >
            ← 현황판으로 복귀
          </button>
        </div>

        <div class="overflow-x-auto">
          <table class="w-full border-collapse text-left text-[0.84rem]">
            <thead>
              <tr class="border-b border-[#334155] text-[#94a3b8]">
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">Task ID</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">마켓</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">현재가</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">현재가 대비(%)</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">매수가</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">수량</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">투자원금</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">생성시각(KST)</th>
              </tr>
            </thead>
            <tbody>
              {#each activeTasks as t (t.task_id)}
                {@const cur = getCurrentPrice(t)}
                {@const diffPct = calcDiffPct(t)}
                {@const color = getSignedColor(diffPct)}
                <tr class="border-b border-[#334155]">
                  <td class="whitespace-nowrap px-1.5 py-2">
                    <button
                      type="button"
                      class="cursor-pointer bg-transparent p-0 font-mono text-inherit underline decoration-dotted hover:text-[#38bdf8]"
                      onclick={() => navigateToTask(t.task_id)}
                    >
                      {t.task_id}
                    </button>
                  </td>
                  <td class="whitespace-nowrap px-1.5 py-2 font-bold">{t.market}</td>
                  <td class="whitespace-nowrap px-1.5 py-2">{cur ? `${fmtNum(cur)}원` : '-'}</td>
                  <td class="whitespace-nowrap px-1.5 py-2 font-bold" style="color: {color};">
                    {fmtPct(diffPct)}
                  </td>
                  <td class="whitespace-nowrap px-1.5 py-2">{fmtNum(t.buy_price ?? t.target_buy_price)}원</td>
                  <td class="whitespace-nowrap px-1.5 py-2">{t.buy_qty ? Number(t.buy_qty).toFixed(6) : '-'}</td>
                  <td class="whitespace-nowrap px-1.5 py-2">{fmtNum(t.buy_amount)}원</td>
                  <td class="whitespace-nowrap px-1.5 py-2">{fmtKst(t.created_at)}</td>
                </tr>
              {:else}
                <tr>
                  <td colspan="8" class="px-1.5 py-4 text-center text-[#94a3b8]">
                    현재 보유 중인 ACTIVE 포지션이 없습니다.
                  </td>
                </tr>
              {/each}
            </tbody>
          </table>
        </div>
      </section>
    {:else if data?.summary}
      <section class="grid grid-cols-1 gap-3 md:grid-cols-2">
        {#if markets.length === 0}
          <div class="rounded-[10px] border border-[#334155] bg-[#1e293b] p-3.5">
            <div class="mb-1.5 text-[0.82rem] text-[#94a3b8]">시세 스냅샷 대기 중</div>
            <div class="text-sm">1분봉 로그가 쌓이면 자동 표시됩니다.</div>
          </div>
        {:else}
          {#each markets as m (m.market)}
            {@const sigmaNum = Number(m.sigma ?? 0)}
            {@const color = getSigmaColor(sigmaNum)}
            {@const pct = getSigmaPct(sigmaNum)}
            <div class="rounded-[10px] border border-[#334155] bg-[#1e293b] p-3.5">
              <div class="mb-1.5 text-[0.82rem] text-[#94a3b8]">{m.market} · 기준 {m.updated_at}</div>
              <div class="flex items-baseline justify-between">
                <span class="text-[1.45rem] font-bold">{m.price}원</span>
                <span class="text-[1.15rem] font-bold" style="color: {color};">{fmtSigma(m.sigma)}</span>
              </div>
              <div class="mt-1 text-[0.8rem] text-[#94a3b8]">
                20SMA: {m.sma}원 · 알람발생: {m.alarm ? 'YES' : 'NO'}
              </div>
              <div class="relative mt-2 h-2.5 overflow-hidden rounded-[6px] bg-[#0f172a]">
                <div
                  class="h-full transition-all duration-300"
                  style="width: {pct}%; background: {color};"
                ></div>
              </div>
            </div>
          {/each}
        {/if}
      </section>

      <section class="rounded-[10px] border border-[#334155] bg-[#1e293b] p-3.5">
        <div class="mb-2.5 flex items-center justify-between text-[0.95rem] font-bold">
          <span>🟢 Stocks (Active 매도 감시 대상 · 생성시각 최신순 · ID 클릭 시 상세 페이지 이동)</span>
        </div>
        <div class="overflow-x-auto">
          <table class="w-full border-collapse text-left text-[0.84rem]">
            <thead>
              <tr class="border-b border-[#334155] text-[#94a3b8]">
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">Task ID</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">마켓</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">상태</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">현재가 대비(%)</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">목표/체결 매수가</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">수량</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">투자원금</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">생성시각(KST)</th>
              </tr>
            </thead>
            <tbody>
              {#each activeTasks as t (t.task_id)}
                {@const diffPct = calcDiffPct(t)}
                {@const color = getSignedColor(diffPct)}
                <tr class="border-b border-[#334155]">
                  <td class="whitespace-nowrap px-1.5 py-2">
                    <button
                      type="button"
                      class="cursor-pointer bg-transparent p-0 font-mono text-inherit underline decoration-dotted hover:text-[#38bdf8]"
                      onclick={() => navigateToTask(t.task_id)}
                    >
                      {t.task_id}
                    </button>
                  </td>
                  <td class="whitespace-nowrap px-1.5 py-2 font-bold">{t.market}</td>
                  <td class="whitespace-nowrap px-1.5 py-2">
                    <span class="rounded-[6px] px-2 py-0.5 text-xs font-semibold {pillClass(t.status)}">
                      {t.status}
                    </span>
                  </td>
                  <td class="whitespace-nowrap px-1.5 py-2 font-bold" style="color: {color};">
                    {fmtPct(diffPct)}
                  </td>
                  <td class="whitespace-nowrap px-1.5 py-2">
                    {fmtNum(t.buy_price ?? t.target_buy_price)}원
                  </td>
                  <td class="whitespace-nowrap px-1.5 py-2">
                    {t.buy_qty ? Number(t.buy_qty).toFixed(6) : '-'}
                  </td>
                  <td class="whitespace-nowrap px-1.5 py-2">{fmtNum(t.buy_amount)}원</td>
                  <td class="whitespace-nowrap px-1.5 py-2">{fmtKst(t.created_at)}</td>
                </tr>
              {:else}
                <tr>
                  <td colspan="8" class="px-1.5 py-2 text-[#94a3b8]">
                    현재 활성 또는 매수 대기 중인 Task가 없습니다.
                  </td>
                </tr>
              {/each}
            </tbody>
          </table>
        </div>
      </section>

      <section class="rounded-[10px] border border-[#334155] bg-[#1e293b] p-3.5">
        <div class="mb-2.5 flex items-center justify-between text-[0.95rem] font-bold">
          <span>💰 최근 청산 완료 내역 20개 (CLOSED · 청산시각 최신순)</span>
        </div>
        <div class="overflow-x-auto">
          <table class="w-full border-collapse text-left text-[0.84rem]">
            <thead>
              <tr class="border-b border-[#334155] text-[#94a3b8]">
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">Task ID</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">마켓</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">매수→매도 시그마</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">매수가 → 매도가</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">실현손익</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">수익률</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">청산시각(KST)</th>
              </tr>
            </thead>
            <tbody>
              {#each closedTasks as t (t.task_id)}
                {@const pnl = toNum(t.pnl_krw) ?? 0}
                {@const cls = pnl >= 0 ? 'text-[#22c55e]' : 'text-[#ef4444]'}
                <tr class="border-b border-[#334155]">
                  <td class="whitespace-nowrap px-1.5 py-2">
                    <button
                      type="button"
                      class="cursor-pointer bg-transparent p-0 font-mono text-inherit underline decoration-dotted hover:text-[#38bdf8]"
                      onclick={() => navigateToTask(t.task_id)}
                    >
                      {t.task_id}
                    </button>
                  </td>
                  <td class="whitespace-nowrap px-1.5 py-2 font-bold">{t.market}</td>
                  <td class="whitespace-nowrap px-1.5 py-2">
                    {fmtSigma(t.buy_sigma)} → <b>{fmtSigma(t.sell_sigma)}</b>
                  </td>
                  <td class="whitespace-nowrap px-1.5 py-2">
                    {fmtNum(t.buy_price)} → <b>{fmtNum(t.sell_price)}원</b>
                  </td>
                  <td class="whitespace-nowrap px-1.5 py-2 pr-10 text-right font-bold {cls}">
                    {pnl >= 0 ? '+' : ''}{fmtNum(pnl)} 원
                  </td>
                  <td class="whitespace-nowrap px-1.5 py-2 {cls}">
                    {t.pnl_pct != null
                      ? `${Number(t.pnl_pct) >= 0 ? '+' : ''}${Number(t.pnl_pct).toFixed(2)}%`
                      : '-'}
                  </td>
                  <td class="whitespace-nowrap px-1.5 py-2">{fmtKst(t.sold_at)}</td>
                </tr>
              {:else}
                <tr>
                  <td colspan="7" class="px-1.5 py-2 text-[#94a3b8]">
                    청산 완료된 거래 내역이 없습니다.
                  </td>
                </tr>
              {/each}
            </tbody>
          </table>
        </div>
      </section>

      <section class="rounded-[10px] border border-[#334155] bg-[#1e293b] p-3.5">
        <div class="mb-2.5 flex items-center justify-between text-[0.95rem] font-bold">
          <span>🛠️ Task ID 관리 (조회 · 상태/메모 수정 · 삭제)</span>
        </div>
        <div class="mb-2.5 flex flex-wrap items-center gap-2">
          <input
            type="text"
            bind:value={crudTaskId}
            placeholder="task_id 입력 (예: tsk_KRW-ETH_20261201_...)"
            class="min-w-[260px] flex-1 rounded-[6px] border border-[#334155] bg-[#0f172a] px-2.5 py-[7px] text-[0.84rem] text-[#f1f5f9]"
          />
          <button
            type="button"
            disabled={crudBusy}
            onclick={loadTaskDetail}
            class="cursor-pointer rounded-[6px] border border-[#0284c7] bg-[#0284c7] px-2.5 py-[7px] text-[0.84rem] font-semibold text-white hover:border-[#38bdf8] disabled:opacity-50"
          >
            조회
          </button>
          <select
            bind:value={crudStatus}
            class="rounded-[6px] border border-[#334155] bg-[#0f172a] px-2.5 py-[7px] text-[0.84rem] text-[#f1f5f9]"
          >
            <option value="">상태 유지</option>
            <option value="ACTIVE">ACTIVE</option>
            <option value="PENDING_BUY">PENDING_BUY</option>
            <option value="PENDING_SELL">PENDING_SELL</option>
            <option value="CLOSED">CLOSED</option>
            <option value="CANCELLED">CANCELLED</option>
            <option value="INSUFFICIENT_BALANCE">INSUFFICIENT_BALANCE</option>
          </select>
          <input
            type="text"
            bind:value={crudNote}
            placeholder="메모(note) 수정 내용"
            class="min-w-[180px] rounded-[6px] border border-[#334155] bg-[#0f172a] px-2.5 py-[7px] text-[0.84rem] text-[#f1f5f9]"
          />
          <button
            type="button"
            disabled={crudBusy}
            onclick={updateTask}
            class="cursor-pointer rounded-[6px] border border-[#334155] bg-[#0f172a] px-2.5 py-[7px] text-[0.84rem] font-semibold text-[#f1f5f9] hover:border-[#38bdf8] disabled:opacity-50"
          >
            수정 저장
          </button>
          <label class="flex items-center gap-1 text-[0.82rem] text-[#94a3b8]">
            <input type="checkbox" bind:checked={crudForce} /> 강제삭제(ACTIVE/PENDING)
          </label>
          <button
            type="button"
            disabled={crudBusy}
            onclick={deleteTask}
            class="cursor-pointer rounded-[6px] border border-[#dc2626] bg-[#991b1b] px-2.5 py-[7px] text-[0.84rem] font-semibold text-white hover:border-[#38bdf8] disabled:opacity-50"
          >
            삭제
          </button>
        </div>
        <pre class="m-0 max-h-[220px] overflow-y-auto rounded-[8px] border border-[#334155] bg-[#020617] p-3 text-[0.78rem] leading-[1.45] text-[#cbd5e1]">{crudResult}</pre>
      </section>

      <section class="rounded-[10px] border border-[#334155] bg-[#1e293b] p-3.5">
        <div class="mb-2.5 flex items-center justify-between text-[0.95rem] font-bold">
          <span>⚡ 최근 주문 이벤트 & 주문 사유 (order_sigma)</span>
        </div>
        <div class="overflow-x-auto">
          <table class="w-full border-collapse text-left text-[0.84rem]">
            <thead>
              <tr class="border-b border-[#334155] text-[#94a3b8]">
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">시각(KST)</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">Task ID</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">마켓</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">구분</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">주문 시그마</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">주문가격</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">수량</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">상태</th>
              </tr>
            </thead>
            <tbody>
              {#each recentEvents as e, idx (e.id ?? `${e.task_id}-${e.created_at}-${idx}`)}
                <tr class="border-b border-[#334155]">
                  <td class="whitespace-nowrap px-1.5 py-2">{fmtKst(e.created_at)}</td>
                  <td class="whitespace-nowrap px-1.5 py-2">
                    <button
                      type="button"
                      class="cursor-pointer bg-transparent p-0 font-mono text-inherit underline decoration-dotted hover:text-[#38bdf8]"
                      onclick={() => navigateToTask(e.task_id)}
                    >
                      {e.task_id}
                    </button>
                  </td>
                  <td class="whitespace-nowrap px-1.5 py-2 font-bold">{e.market}</td>
                  <td class="whitespace-nowrap px-1.5 py-2 font-bold {e.side === 'bid' ? 'text-[#22c55e]' : 'text-[#ef4444]'}">
                    {e.side === 'bid' ? '매수(BID)' : '매도(ASK)'}
                  </td>
                  <td class="whitespace-nowrap px-1.5 py-2 font-bold">{fmtSigma(e.order_sigma)}</td>
                  <td class="whitespace-nowrap px-1.5 py-2">{fmtNum(e.price)}원</td>
                  <td class="whitespace-nowrap px-1.5 py-2">
                    {e.volume ? Number(e.volume).toFixed(6) : '-'}
                  </td>
                  <td class="whitespace-nowrap px-1.5 py-2">{e.state}</td>
                </tr>
              {:else}
                <tr>
                  <td colspan="8" class="px-1.5 py-2 text-[#94a3b8]">
                    기록된 주문 이벤트가 없습니다.
                  </td>
                </tr>
              {/each}
            </tbody>
          </table>
        </div>
      </section>

      <section class="rounded-[10px] border border-[#334155] bg-[#1e293b] p-3.5">
        <div class="mb-2.5 flex items-center justify-between text-[0.95rem] font-bold">
          <span>📜 실시간 엔진 로그 (최근 80줄)</span>
          <a href="/12345" target="_blank" rel="noopener noreferrer" class="text-[0.8rem] font-normal text-[#38bdf8] no-underline">
            전체 텍스트 보기 ↗
          </a>
        </div>
        <pre
          bind:this={logBoxEl}
          class="m-0 max-h-[320px] overflow-y-auto rounded-[8px] border border-[#334155] bg-[#020617] p-3 text-[0.78rem] leading-[1.45] text-[#cbd5e1]"
        >{data.recent_logs || '로그 없음'}</pre>
      </section>
    {/if}
  </div>
</div>