export type ViewMode = 'dashboard' | 'profit' | 'holdings';

export function parseTaskIdFromPath(path: string): string | null {
  const trimmed = path.replace(/^\/+|\/+$/g, '');
  if (!trimmed || trimmed === '12345' || trimmed.startsWith('api/')) return null;
  try {
    return decodeURIComponent(trimmed.split('/')[0]);
  } catch {
    return trimmed.split('/')[0];
  }
}

export function readLocationState(): { pathname: string; view: ViewMode } {
  if (typeof window === 'undefined') {
    return { pathname: '/', view: 'dashboard' };
  }
  const pathname = window.location.pathname || '/';
  const viewParam = new URLSearchParams(window.location.search).get('view');
  const view: ViewMode =
    viewParam === 'profit' || viewParam === 'holdings' ? viewParam : 'dashboard';
  return { pathname, view };
}

export function navigateTo(
  opts: { path?: string; view?: ViewMode; mode?: 'push' | 'replace' }
): { pathname: string; view: ViewMode } {
  const nextPath = opts.path ?? '/';
  const nextView = opts.view ?? 'dashboard';
  const mode = opts.mode ?? 'push';

  if (typeof window === 'undefined') {
    return { pathname: nextPath, view: nextView };
  }

  const url = new URL(window.location.href);
  url.pathname = nextPath;
  if (nextView === 'dashboard') {
    url.searchParams.delete('view');
  } else {
    url.searchParams.set('view', nextView);
  }

  const nextHref = `${url.pathname}${url.search}`;
  const currentHref = `${window.location.pathname}${window.location.search}`;
  if (nextHref !== currentHref) {
    if (mode === 'push') {
      window.history.pushState({}, '', nextHref);
    } else {
      window.history.replaceState({}, '', nextHref);
    }
  }

  return { pathname: url.pathname, view: nextView };
}