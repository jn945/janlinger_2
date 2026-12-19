export const toNum = (v: unknown): number | null => {
    if (v == null || v === '') return null;
    const cleaned = String(v).replace(/,/g, '').trim();
    if (!cleaned) return null;
    const n = Number(cleaned);
    return Number.isNaN(n) ? null : n;
  };
  
export const fmtNum = (v: unknown): string => {
    const n = toNum(v);
    return n === null ? '-' : Math.round(n).toLocaleString('ko-KR');
  };
  
export const fmtSigma = (v: unknown): string => {
    const n = toNum(v);
    return n === null ? '-' : `${n >= 0 ? '+' : ''}${n.toFixed(2)}σ`;
  };
  
export const fmtPct = (pct: number | null): string => {
    if (pct === null || Number.isNaN(pct)) return '-';
    const sign = pct > 0 ? '+' : '';
    return `${sign}${pct.toFixed(2)}%`;
  };
  
export const getSignedColor = (value: unknown): string => {
    const n = toNum(value);
    if (n === null) return '#94a3b8';
    return n >= 0 ? '#22c55e' : '#ef4444';
  };

export const fmtKst = (v: unknown) => {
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