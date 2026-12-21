<script lang="ts">
    import { onMount } from 'svelte';
    import { fmtNum, fmtKst, toNum } from '../lib/format';
  
    export type DailyProfitSummary = {
      date: string; // YYYY-MM-DD (KST)
      total_pnl_krw: number;
      task_count?: number;
      win_count?: number;
    };
  
    export type ProfitTaskItem = {
      task_id: string;
      market: string;
      buy_price?: number | string | null;
      sell_price?: number | string | null;
      volume?: number | string | null;
      pnl_krw: number;
      pnl_pct?: number | null;
      sold_at?: string | null;
      updated_at?: string | null;
    };
  
    let {
      closedTasks = [],
      onBack,
      onSelectTask,
    } = $props<{
      closedTasks?: any[];
      onBack?: () => void;
      onSelectTask?: (taskId: string) => void;
    }>();
  
    const KST_OFFSET_MS = 9 * 60 * 60 * 1000;
  
    let loadingDaily = $state(false);
    let dailyError = $state('');
    let apiDailyRows = $state<DailyProfitSummary[] | null>(null);
    let apiTotalPnl = $state<number | null>(null);
  
    // 우측 슬라이드 드로어 상태
    let selectedDate = $state<string | null>(null);
    let loadingTasks = $state(false);
    let tasksError = $state('');
    let dayTasks = $state<ProfitTaskItem[]>([]);
  
    function toKstDateKey(v: unknown): string {
      if (!v) return '미상';
      const raw = String(v).trim();
      const hasTz = /[zZ]|[+-]\d{2}:?\d{2}$/.test(raw);
      const ms = Date.parse(hasTz ? raw : `${raw.replace(' ', 'T')}Z`);
      if (Number.isNaN(ms)) return raw.slice(0, 10) || '미상';
  
      const kst = new Date(ms + KST_OFFSET_MS);
      const y = kst.getUTCFullYear();
      const m = String(kst.getUTCMonth() + 1).padStart(2, '0');
      const d = String(kst.getUTCDate()).padStart(2, '0');
      return `${y}-${m}-${d}`;
    }
  
    function extractPnl(row: any): number {
      return toNum(row?.pnl_krw ?? row?.outcome ?? row?.realized_pnl) ?? 0;
    }
  
    // API 미연동 시 closedTasks fallback 집계
    let fallbackGrouped = $derived.by(() => {
      const map = new Map<string, ProfitTaskItem[]>();
      const rows = (closedTasks || []).filter(
        (t) => String(t?.status ?? '').toUpperCase() === 'CLOSED'
      );
  
      for (const r of rows) {
        const key = toKstDateKey(r?.sold_at || r?.closed_at || r?.updated_at || r?.created_at);
        const list = map.get(key) ?? [];
        list.push({
          task_id: String(r?.task_id ?? '-'),
          market: String(r?.market ?? '-'),
          buy_price: r?.buy_price ?? null,
          sell_price: r?.sell_price ?? null,
          volume: r?.volume ?? null,
          pnl_krw: extractPnl(r),
          pnl_pct: toNum(r?.pnl_pct),
          sold_at: r?.sold_at ?? r?.closed_at ?? null,
          updated_at: r?.updated_at ?? null,
        });
        map.set(key, list);
      }
      return map;
    });
  
    let dailyRows = $derived.by<DailyProfitSummary[]>(() => {
      if (apiDailyRows !== null) {
        return [...apiDailyRows].sort((a, b) => b.date.localeCompare(a.date));
      }
  
      const rows: DailyProfitSummary[] = [];
      for (const [date, items] of fallbackGrouped.entries()) {
        const total = items.reduce((acc, item) => acc + item.pnl_krw, 0);
        const wins = items.filter((item) => item.pnl_krw > 0).length;
        rows.push({
          date,
          total_pnl_krw: total,
          task_count: items.length,
          win_count: wins,
        });
      }
      return rows.sort((a, b) => b.date.localeCompare(a.date));
    });
  
    let totalPnlKrw = $derived.by(() => {
      if (apiTotalPnl !== null) return apiTotalPnl;
      return dailyRows.reduce((acc, d) => acc + (toNum(d.total_pnl_krw) ?? 0), 0);
    });
  
    let selectedDayTotal = $derived.by(() =>
      dayTasks.reduce((acc, item) => acc + (toNum(item.pnl_krw) ?? 0), 0)
    );
  
    async function fetchDailySummary() {
      loadingDaily = true;
      dailyError = '';
      try {
        const res = await fetch('/api/pnl/daily');
        if (!res.ok) {
          if ((closedTasks || []).length === 0) {
            dailyError = `HTTP ${res.status}`;
          }
          return;
        }
        const body = await res.json();
        const list = Array.isArray(body?.days)
          ? body.days
          : Array.isArray(body)
            ? body
            : [];
        apiDailyRows = list.map((d: any) => ({
          date: String(d.date),
          total_pnl_krw: toNum(d.total_pnl_krw) ?? 0,
          task_count: toNum(d.task_count) ?? undefined,
          win_count: toNum(d.win_count) ?? undefined,
        }));
        apiTotalPnl = toNum(body?.total_pnl_krw);
      } catch (err) {
        if ((closedTasks || []).length === 0) {
          dailyError = (err as Error).message;
        }
      } finally {
        loadingDaily = false;
      }
    }
  
    async function openDayDrawer(date: string) {
      selectedDate = date;
      tasksError = '';
      dayTasks = [];
      loadingTasks = true;
  
      try {
        const res = await fetch(`/api/pnl/daily/${encodeURIComponent(date)}/tasks`);
        if (!res.ok) {
          const localItems = fallbackGrouped.get(date) ?? [];
          dayTasks = localItems.filter((i) => i.pnl_krw > 0);
          if (dayTasks.length === 0 && localItems.length > 0) {
            dayTasks = localItems;
          }
          if (res.status !== 404 && dayTasks.length === 0) {
            tasksError = `HTTP ${res.status}`;
          }
          return;
        }
        const body = await res.json();
        const list = Array.isArray(body?.tasks)
          ? body.tasks
          : Array.isArray(body)
            ? body
            : [];
        dayTasks = list.map((r: any) => ({
          task_id: String(r.task_id ?? '-'),
          market: String(r.market ?? '-'),
          buy_price: r.buy_price ?? null,
          sell_price: r.sell_price ?? null,
          volume: r.volume ?? null,
          pnl_krw: extractPnl(r),
          pnl_pct: toNum(r.pnl_pct),
          sold_at: r.sold_at ?? null,
          updated_at: r.updated_at ?? null,
        }));
      } catch (err) {
        const localItems = fallbackGrouped.get(date) ?? [];
        dayTasks = localItems.filter((i) => i.pnl_krw > 0);
        if (dayTasks.length === 0) {
          tasksError = (err as Error).message;
        }
      } finally {
        loadingTasks = false;
      }
    }
  
    function closeDrawer() {
      selectedDate = null;
      tasksError = '';
    }
  
    function handleKeydown(e: KeyboardEvent) {
      if (e.key === 'Escape' && selectedDate) {
        closeDrawer();
      }
    }
  
    onMount(() => {
      fetchDailySummary();
    });
  </script>
  
  <svelte:window onkeydown={handleKeydown} />
  
  <div class="mx-auto max-w-[1280px] space-y-4">
    <!-- 기존 헤더 + TOTAL 바 -->
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div class="flex items-center gap-3">
        {#if onBack}
          <button
            type="button"
            onclick={onBack}
            class="cursor-pointer rounded-[8px] border border-[#334155] bg-[#1e293b] px-3 py-1.5 text-sm font-semibold text-[#f1f5f9] transition hover:border-[#38bdf8]"
          >
            👈 Dashboard
          </button>
        {/if}
        <h1 class="m-0 text-xl font-bold">일별 실현손익 (CLOSED)</h1>
      </div>
  
      <div class="rounded-[10px] border border-[#334155] bg-[#0f172a] px-4 py-2 text-right">
        <div class="text-[11px] uppercase tracking-wider text-[#94a3b8]">TOTAL</div>
        <div class="font-mono text-lg font-extrabold {totalPnlKrw >= 0 ? 'text-[#22c55e]' : 'text-[#ef4444]'}">
          {totalPnlKrw >= 0 ? '+' : ''}{fmtNum(totalPnlKrw)} 원
        </div>
      </div>
    </div>
  
    <!-- 좌: 일별 리스트 / 우: 선택 날짜 상세 (2열 고정 분할) -->
    <div class="grid grid-cols-1 gap-4 lg:grid-cols-12">
      <section class="space-y-2 rounded-[12px] border border-[#334155] bg-[#1e293b] p-3 lg:col-span-7">
        {#each dailyRows as row (row.date)}
          {@const isSelected = selectedDate === row.date}
          {@const pnl = toNum(row.total_pnl_krw) ?? 0}
          <button
            type="button"
            onclick={() => openDayDrawer(row.date)}
            class="flex w-full cursor-pointer items-center justify-between rounded-[10px] border px-4 py-3 text-left transition {isSelected
              ? 'border-[#38bdf8] bg-[#0ea5e9]/15'
              : 'border-[#334155]/80 bg-[#0f172a]/70 hover:border-[#475569] hover:bg-[#0f172a]'}"
          >
            <div class="flex items-center gap-3">
              <span class="font-mono text-sm font-semibold text-[#f1f5f9]">{row.date}</span>
              {#if row.task_count != null}
                <span class="rounded bg-[#1e293b] px-2 py-0.5 text-[11px] text-[#94a3b8]">
                  {row.task_count}건
                </span>
              {/if}
            </div>
            <div class="flex items-center gap-3">
              <span class="font-mono text-sm font-bold {pnl >= 0 ? 'text-[#22c55e]' : 'text-[#ef4444]'}">
                {pnl >= 0 ? '+' : ''}{fmtNum(pnl)} 원
              </span>
              <span class="text-xs text-[#94a3b8]">›</span>
            </div>
          </button>
        {/each}
      </section>
  
      <aside class="rounded-[12px] border border-[#334155] bg-[#0f172a] p-4 lg:col-span-5">
        {#if !selectedDate}
          <div class="flex h-full min-h-[240px] items-center justify-center rounded-[10px] border border-dashed border-[#334155] text-sm text-[#94a3b8]">
            왼쪽에서 날짜를 클릭하면 해당 날짜의 Task 상세가 여기에 표시됩니다.
          </div>
        {:else}
          <div class="mb-3 flex items-center justify-between border-b border-[#1e293b] pb-2.5">
            <div>
              <div class="text-xs text-[#94a3b8]">수익 발생 Task 상세</div>
              <h2 class="mt-0.5 font-mono text-base font-bold text-[#38bdf8]">{selectedDate}</h2>
            </div>
            <button
              type="button"
              onclick={closeDrawer}
              class="cursor-pointer rounded-[6px] border border-[#334155] bg-[#1e293b] px-2.5 py-1 text-xs text-[#cbd5e1] hover:bg-[#334155]"
            >
              닫기 ✕
            </button>
          </div>
  
          <!-- 기존 dayTasks 카드 렌더링 영역 -->
          <div class="space-y-3">
            {#each dayTasks as item (item.task_id)}
              <div class="rounded-[10px] border border-[#334155] bg-[#1e293b]/60 p-3.5 text-xs">
                <div class="flex items-center justify-between gap-2">
                  <span class="font-mono font-bold text-[#38bdf8]">{item.market} · {item.task_id}</span>
                  <span class="font-mono font-bold text-[#22c55e]">+{fmtNum(item.pnl_krw)} 원</span>
                </div>
                <div class="mt-2 grid grid-cols-2 gap-1.5 text-[#94a3b8]">
                  <div>매수가: <span class="font-mono text-[#e2e8f0]">{fmtNum(item.buy_price)}원</span></div>
                  <div>매도가: <span class="font-mono text-[#e2e8f0]">{fmtNum(item.sell_price)}원</span></div>
                </div>
              </div>
            {/each}
          </div>
        {/if}
      </aside>
    </div>
  </div>