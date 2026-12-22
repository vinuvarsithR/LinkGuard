// Shared plumbing: the server calls, addresses inside the app, and how numbers, dates and links are written out.
import { html, render, createContext, useState, useEffect, useLayoutEffect, useRef, useMemo, useCallback, useContext } from '../vendor/preact-htm.js';

export { html, render, createContext, useState, useEffect, useLayoutEffect, useRef, useMemo, useCallback, useContext };

/* ---------------------------------------------------------------- talking to the server */

export class ApiError extends Error {
  constructor(status, detail, field) {
    super(detail);
    this.status = status;
    this.field = field || '';
  }
}

// A server started with an api_key and no logins asks for that key once per browser tab.
let accessKey = '';
try { accessKey = sessionStorage.getItem('linkguard-key') || ''; } catch { /* storage blocked: ask each time */ }

export function setAccessKey(key) {
  accessKey = key;
  try { sessionStorage.setItem('linkguard-key', key); } catch { /* fine */ }
}
export const withKey = url => accessKey ? url + (url.includes('?') ? '&' : '?') + 'key=' + encodeURIComponent(accessKey) : url;

let onSignedOut = () => {};
export const whenSignedOut = fn => { onSignedOut = fn; };

export async function api(path, { method, body, form, signal } = {}) {
  const headers = accessKey ? { 'X-API-Key': accessKey } : {};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let res;
  try {
    res = await fetch('/api/' + path, { method: method || (body !== undefined || form ? 'POST' : 'GET'), headers, signal,
      body: form || (body !== undefined ? JSON.stringify(body) : undefined) });
  } catch (e) {
    if (e.name === 'AbortError') throw e;
    throw new ApiError(0, 'LinkGuard is not answering. Check that it is still running, then try again.');
  }
  let data = null;
  try { data = await res.json(); } catch { /* an empty or non-JSON answer */ }
  if (!res.ok) {
    const d = data && data.detail;
    const text = typeof d === 'string' ? d : res.status >= 500 ? 'Something went wrong inside LinkGuard. The window it runs in shows the details.' : `The server refused this (${res.status}).`;
    if (res.status === 401 && !path.startsWith('login') && path !== 'session') onSignedOut(text);
    throw new ApiError(res.status, text, data && data.field);
  }
  return data;
}

const q = params => {
  const s = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== '') s.set(k, v);
  const out = s.toString();
  return out ? '?' + out : '';
};
export const query = q;

/** Load something for a screen. Keeps showing the old answer while a new one is on its way. */
export function useLoad(path, deps = []) {
  const [state, set] = useState({ data: null, error: null, loading: !!path });
  const [turn, setTurn] = useState(0);
  useEffect(() => {
    if (!path) { set({ data: null, error: null, loading: false }); return; }
    const stop = new AbortController();
    set(s => ({ ...s, loading: true }));
    api(path, { signal: stop.signal })
      .then(data => set({ data, error: null, loading: false, path }))
      .catch(error => { if (error.name !== 'AbortError') set(s => ({ data: s.path === path ? s.data : null, error, loading: false, path })); });
    return () => stop.abort();
  }, [path, turn, ...deps]);
  const reload = useCallback(() => setTurn(t => t + 1), []);
  return { ...state, fresh: state.path === path, reload, setData: fn => set(s => ({ ...s, data: fn(s.data) })) };
}

/* ---------------------------------------------------------------- addresses inside the app: #/scan/ID/fixes?link=... */

const parse = () => {
  const [path, qs] = (location.hash.replace(/^#/, '') || '/').split('?');
  return { path, parts: path.split('/').filter(Boolean).map(decodeURIComponent), query: Object.fromEntries(new URLSearchParams(qs || '')) };
};
export function useRoute() {
  const [r, set] = useState(parse);
  useEffect(() => {
    const on = () => set(parse());
    addEventListener('hashchange', on);
    return () => removeEventListener('hashchange', on);
  }, []);
  return r;
}
export const go = (path, { replace } = {}) => {
  if (replace) { history.replaceState(null, '', '#' + path); dispatchEvent(new HashChangeEvent('hashchange')); } else location.hash = path;
};

/** When the pressed link or button has gone with its page, the keyboard and screen readers go on from here, not from the top of the window. */
export const land = el => { if (el && document.activeElement === document.body) { el.tabIndex = -1; el.focus({ preventScroll: true }); } };
/** The same for a page that may still be loading. */
export function landOnPage() {
  let tries = 40;
  const t = setInterval(() => { const m = document.querySelector('main'); if (m) land(m); if (m || document.activeElement !== document.body || !--tries) clearInterval(t); }, 75);
  return () => clearInterval(t);
}

/* ---------------------------------------------------------------- small memory in this browser */

export const remember = {
  get(key, fallback) { try { const v = localStorage.getItem('linkguard:' + key); return v === null ? fallback : JSON.parse(v); } catch { return fallback; } },
  set(key, value) { try { value === null ? localStorage.removeItem('linkguard:' + key) : localStorage.setItem('linkguard:' + key, JSON.stringify(value)); } catch { /* fine */ } },
};

/* ---------------------------------------------------------------- words, numbers, dates */

const SMALL = ['no', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine'];
export const num = n => Number(n || 0).toLocaleString();
export const word = n => SMALL[n] || num(n);
export const Word = n => { const w = word(n); return w[0].toUpperCase() + w.slice(1); };
export const many = (n, one, more) => `${num(n)} ${n === 1 ? one : more || one + 's'}`;
export const wmany = (n, one, more) => `${word(n)} ${n === 1 ? one : more || one + 's'}`;
export const list = items => items.length < 2 ? items.join('') : items.slice(0, -1).join(', ') + ' and ' + items[items.length - 1];
export const pct = x => Math.round(x * 100) + '%';

export const clock = d => d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
const startOfDay = d => new Date(d.getFullYear(), d.getMonth(), d.getDate());
const daysAgo = d => Math.round((startOfDay(new Date()) - startOfDay(d)) / 864e5);
export function day(iso, { short } = {}) {
  const d = new Date(iso);
  if (isNaN(d)) return '';
  const n = daysAgo(d);
  if (n === 0) return 'today';
  if (n === 1) return 'yesterday';
  if (n === -1) return 'tomorrow';
  const o = { day: 'numeric', month: short ? 'short' : 'long' };
  if (d.getFullYear() !== new Date().getFullYear()) o.year = 'numeric';
  return d.toLocaleDateString('en-GB', o);
}
export const when = (iso, o) => { const d = new Date(iso); return isNaN(d) ? '' : `${day(iso, o)} at ${clock(d)}`; };
export const date = iso => { const d = new Date(iso); return isNaN(d) ? '' : d.toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric' }); };
export const cap = s => s ? s[0].toUpperCase() + s.slice(1) : s;
export function took(seconds) {
  if (seconds === null || seconds === undefined) return '';
  if (seconds < 60) return many(Math.max(1, Math.round(seconds)), 'second');
  const m = Math.round(seconds / 60);
  return m < 60 ? many(m, 'minute') : `${many(Math.floor(m / 60), 'hour')} ${m % 60 ? many(m % 60, 'minute') : ''}`.trim();
}

/* ---------------------------------------------------------------- links, written for people */

const ARCHIVE = /\/web\/(\d{8})\d*(?:id_)?\/(.+)$/;
export const isArchive = u => ARCHIVE.test(u || '');
export function shortUrl(u) {
  if (!u) return '';
  let s = u.replace(/^https?:\/\/(www\.)?/i, '').replace(/^mailto:/i, '');
  try { s = decodeURI(s); } catch { /* keep the raw form */ }
  return s.replace(/^([^/]+)\/$/, '$1');
}
/** An address for a table: an archived copy is named as one, everything else is shortened. */
export function nameUrl(u) {
  const m = ARCHIVE.exec(u || '');
  return m ? `Saved copy from ${date(new Date(+m[1].slice(0, 4), +m[1].slice(4, 6) - 1, +m[1].slice(6, 8)))}` : shortUrl(u);
}
/** An address or file name that may be broken at its joints: after / _ - ? & and before a dot. */
export const cut = text => String(text || '').split(/(?<=[/\\_\-?&=])(?!\/)|(?=\.[a-z])/i).map((t, i) => i ? [html`<wbr/>`, t] : t);
export const linkName = l => l.text || shortUrl(l.url);
export const openable = u => /^https?:\/\//i.test(u || '');

/** Split two addresses into pieces and mark the ones they do not share, so the eye lands on what changes. */
export function diffUrl(a, b) {
  const cut = u => (u.match(/^[a-z]+:\/\/|[^/?&=#]+|[/?&=#]/gi) || []);
  const A = cut(a), B = cut(b), n = A.length, m = B.length;
  const L = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) L[i][j] = A[i] === B[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
  const x = [], y = [];
  let i = 0, j = 0;
  while (i < n && j < m) {
    if (A[i] === B[j]) { x.push([A[i++], 1]); y.push([B[j++], 1]); } else if (L[i + 1][j] >= L[i][j + 1]) x.push([A[i++], 0]); else y.push([B[j++], 0]);
  }
  while (i < n) x.push([A[i++], 0]);
  while (j < m) y.push([B[j++], 0]);
  const join = p => p.reduce((o, [t, same]) => { const l = o[o.length - 1]; if (l && l.same === !!same) l.t += t; else o.push({ t, same: !!same }); return o; }, []);
  return [join(x), join(y)];
}

export async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch { /* http on a server: fall back */ }
  const t = document.createElement('textarea');
  t.value = text; t.style.position = 'fixed'; t.style.opacity = 0;
  document.body.append(t); t.select();
  const ok = document.execCommand('copy');
  t.remove();
  return ok;
}

/** The width of an element, kept up to date. */
export function useWidth(ref) {
  const [w, set] = useState(0);
  useLayoutEffect(() => {
    if (!ref.current) return;
    const read = () => { const w = ref.current ? Math.round(ref.current.getBoundingClientRect().width) : 0; if (w) set(w); };
    read();
    const o = new ResizeObserver(read);
    o.observe(ref.current);
    return () => o.disconnect();
  }, []);
  return w;
}

export const calm = () => matchMedia('(prefers-reduced-motion: reduce)').matches;

// what every screen may need to know: who is using it, what they may do, what this computer can do
export const Session = createContext(null);
export const useSession = () => useContext(Session);
/** Where LinkGuard runs, in words: the reader's own computer, or their team's server. */
export const here = s => s.login_required ? 'this server' : 'this computer';
