<script lang="ts">
    import { onMount } from 'svelte';
  
    let {
      taskId,
      fallbackEvents = [],
      onBack,
    } = $props<{
      taskId: string;
      fallbackEvents?: any[];
      onBack: () => void;
    }>();
  
    let loading = $state(true);
    let errorMsg = $state('');
    let task: any = $state(null);
    let rawEvents: any[] = $state([]);
  
    const fmtNum = (v: unknown) =>
      v == null ? '-' : Number(v).toLocaleString('ko-KR');
  
    const fmtSigma = (v: unknown) =>
      v == null ? '-' : `${Number(v) >= 0 ? '+' : ''}${Number(v).toFixed(2)}σ`;
  
    const fmtKst = (v: unknown) => {
      if (!v) return '-';
      const s = String(v).trim();
      const hasTz = /[zZ]|[+-]\d{2}:?\d{2}$/.test(s);
      const iso = hasTz ? s : `${s.replace(' ', 'T')}Z`;
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return s.slice(0, 19).replace('T', ' ');
      const parts = new Intl.DateTimeFormat('sv-SE', {
        timeZone: 'Asia/Seoul',
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit',
        hour12: false,
      }).formatToParts(d);
      const map = Object.fromEntries(parts.map((p) => [p.type, p.value]));
      return `${map.year}-${map.month}-${map.day} ${map.hour}:${map.minute}:${map.second}`;
    };
  
    const parseTs = (v: unknown) => {
      if (!v) return 0;
      const s = String(v).trim();
      const hasTz = /[zZ]|[+-]\d{2}:?\d{2}$/.test(s);
      const t = Date.parse(hasTz ? s : `${s.replace(' ', 'T')}Z`);
      return Number.isNaN(t) ? 0 : t;
    };
  
    const pillClass = (status: string) => {
      const map: Record<string, string> = {
        ACTIVE: 'bg-emerald-500/15 text-emerald-400',
        PENDING_BUY: 'bg-amber-500/15 text-amber-400',
        CLOSED: 'bg-sky-400/15 text-sky-400',
        CANCELLED: 'bg-slate-500/20 text-slate-300',
        INSUFFICIENT_BALANCE: 'bg-red-500/15 text-red-400',
      };
      return map[status] || 'bg-slate-700 text-slate-200';
    };
  
    let sortedEvents = $derived.by(() => {
      const source =
        rawEvents.length > 0
          ? rawEvents
          : (fallbackEvents || []).filter((e) => e.task_id === taskId);
      return [...source].sort((a, b) => {
        const diff = parseTs(b.created_at) - parseTs(a.created_at);
        if (diff !== 0) return diff;
        return Number(b.id ?? 0) - Number(a.id ?? 0);
      });
    });
  
    async function fetchDetail(id: string) {
      loading = true;
      errorMsg = '';
      task = null;
      rawEvents = [];
      try {
        const res = await fetch(`/api/tasks/${encodeURIComponent(id)}`);
        const body = await res.json();
        if (!res.ok) {
          errorMsg = body?.detail || body?.error || `HTTP ${res.status}`;
          return;
        }
        task = body.task ?? body;
        rawEvents = Array.isArray(body.events)
          ? body.events
          : Array.isArray(body.order_events)
            ? body.order_events
            : Array.isArray(task?.events)
              ? task.events
              : [];
      } catch (err) {
        errorMsg = (err as Error).message;
      } finally {
        loading = false;
      }
    }
  
    $effect(() => {
      if (taskId) {
        fetchDetail(taskId);
      }
    });
  
    onMount(() => {
      if (taskId) fetchDetail(taskId);
    });
  </script>
  
  <div class="space-y-4">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex items-center gap-3">
        <button
          type="button"
          onclick={onBack}
          class="cursor-pointer rounded-[6px] border border-[#334155] bg-[#1e293b] px-3 py-1.5 text-sm font-semibold text-[#f1f5f9] hover:border-[#38bdf8]"
        >
          👈 Dashboard
        </button>
        <h2 class="m-0 text-lg font-bold">
          <code class="text-[#38bdf8]">{taskId}</code>
        </h2>
      </div>
      {#if task?.status}
        <span class="rounded-[6px] px-2.5 py-1 text-xs font-semibold {pillClass(task.status)}">
          {task.status}
        </span>
      {/if}
    </div>
  
    {#if loading}
      <div class="rounded-[10px] border border-[#334155] bg-[#1e293b] p-4 text-sm text-[#94a3b8]">
        Task 상세 정보를 불러오는 중입니다...
      </div>
    {:else if errorMsg}
      <div class="rounded-[10px] border border-[#ef4444] bg-[#1e293b] p-4 text-sm text-[#ef4444]">
        조회 실패: {errorMsg}
      </div>
    {:else if task}
      {#if task.status === 'CLOSED'}
        {@const pnl = Number(task.pnl_krw ?? 0)}
        {@const pnlCls = pnl >= 0 ? 'text-[#22c55e]' : 'text-[#ef4444]'}
        <section class="rounded-[10px] border border-[#334155] bg-[#1e293b] p-4">
          <div class="mb-3 flex flex-wrap items-center justify-between gap-2">
            <span class="text-sm font-bold text-[#f1f5f9]">
              💰 청산 요약 카드 ({task.market || '-'})
            </span>
            <span class="text-xs text-[#94a3b8]">
              청산시각(KST): {fmtKst(task.sold_at || task.updated_at)}
            </span>
          </div>
  
          <div class="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div class="rounded-[8px] border border-[#334155] bg-[#0f172a] p-3">
              <div class="mb-1 text-xs text-[#94a3b8]">매수가</div>
              <div class="text-lg font-bold">{fmtNum(task.buy_price)}원</div>
            </div>
  
            <div class="rounded-[8px] border border-[#334155] bg-[#0f172a] p-3">
              <div class="mb-1 text-xs text-[#94a3b8]">매도가</div>
              <div class="text-lg font-bold">{fmtNum(task.sell_price)}원</div>
            </div>
  
            <div class="rounded-[8px] border border-[#334155] bg-[#0f172a] p-3">
              <div class="mb-1 text-xs text-[#94a3b8]">실현손익 (pnl_krw)</div>
              <div class="text-lg font-bold {pnlCls}">
                {pnl >= 0 ? '+' : ''}{fmtNum(pnl)}원
              </div>
            </div>
  
            <div class="rounded-[8px] border border-[#334155] bg-[#0f172a] p-3">
              <div class="mb-1 text-xs text-[#94a3b8]">수익률 (pnl_pct)</div>
              <div class="text-lg font-bold {pnlCls}">
                {task.pnl_pct != null
                  ? `${Number(task.pnl_pct) >= 0 ? '+' : ''}${Number(task.pnl_pct).toFixed(2)}%`
                  : '-'}
              </div>
            </div>
          </div>
        </section>
      {/if}
  
      <section class="rounded-[10px] border border-[#334155] bg-[#1e293b] p-4">
        <div class="mb-2.5 flex items-center justify-between text-[0.95rem] font-bold">
          <span>⚡ 전체 Event 이력 (시간 역순 · 최신순)</span>
          <span class="text-xs font-normal text-[#94a3b8]">총 {sortedEvents.length}건</span>
        </div>
  
        <div class="overflow-x-auto">
          <table class="w-full border-collapse text-left text-[0.84rem]">
            <thead>
              <tr class="border-b border-[#334155] text-[#94a3b8]">
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">시각(KST)</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">마켓</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">구분</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">주문 시그마</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">주문가격</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">수량</th>
                <th class="whitespace-nowrap px-1.5 py-2 font-semibold">상태</th>
              </tr>
            </thead>
            <tbody>
              {#each sortedEvents as e, idx (e.id ?? `${e.task_id}-${e.created_at}-${idx}`)}
                <tr class="border-b border-[#334155]">
                  <td class="whitespace-nowrap px-1.5 py-2">{fmtKst(e.created_at)}</td>
                  <td class="whitespace-nowrap px-1.5 py-2 font-bold">{e.market || task.market || '-'}</td>
                  <td
                    class="whitespace-nowrap px-1.5 py-2 font-bold {e.side === 'bid'
                      ? 'text-[#22c55e]'
                      : 'text-[#ef4444]'}"
                  >
                    {e.side === 'bid' ? '매수(BID)' : e.side === 'ask' ? '매도(ASK)' : e.side || '-'}
                  </td>
                  <td class="whitespace-nowrap px-1.5 py-2 font-bold">{fmtSigma(e.order_sigma)}</td>
                  <td class="whitespace-nowrap px-1.5 py-2">{fmtNum(e.price)}원</td>
                  <td class="whitespace-nowrap px-1.5 py-2">
                    {e.volume ? Number(e.volume).toFixed(6) : '-'}
                  </td>
                  <td class="whitespace-nowrap px-1.5 py-2">{e.state || '-'}</td>
                </tr>
              {:else}
                <tr>
                  <td colspan="7" class="px-1.5 py-3 text-[#94a3b8]">
                    해당 Task에 기록된 Event가 없습니다.
                  </td>
                </tr>
              {/each}
            </tbody>
          </table>
        </div>
      </section>
    {/if}
  </div>