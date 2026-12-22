// Small parts used on every screen.
import { html, useEffect, useRef, useState, useCallback, cut, copyText, diffUrl, isArchive, nameUrl, openable } from './lib.js';
import { Glyph } from './line.js';

const SHAPES = {
  check: 'M4.5 12.8l4.8 4.7L19.6 6.7', cross: 'M6 6l12 12M18 6L6 18', back: 'M14.5 5.5L8 12l6.5 6.5', next: 'M9.5 5.5L16 12l-6.5 6.5',
  out: 'M9 5H6.5A2.5 2.5 0 004 7.500v10A2.500 2.500 0 006.500 20h10a2.500 2.500 0 002.500-2.500V15M13 4h7v7M20 4l-9 9',
  copy: 'M9 8.500h9.500V20H9zM15 8.500V4H5.500v11.500H9', down: 'M12 4v11.500M7 11l5 5 5-5M5 20h14',
  undo: 'M8.500 5L4 9.500 8.500 14M4.500 9.500H14a5.500 5.500 0 010 11h-3', search: 'M10.500 17a6.500 6.500 0 100-13 6.500 6.500 0 000 13zM15.500 15.500L20.500 20.500',
  folder: 'M3.500 18V6.500A1.500 1.500 0 015 5h4.500l2 2.500H19A1.500 1.500 0 0120.500 9v9a1.500 1.500 0 01-1.500 1.500H5A1.500 1.500 0 013.500 18z',
  up: 'M12 20V5M6 11l6-6 6 6', dash: 'M7 12h10', plus: 'M12 5v14M5 12h14', dots: 'M5.500 12h.01M12 12h.01M18.500 12h.01', sheet: 'M6 3.500h8.500L19 8v12.500H6zM14 3.500V8.500h5',
};
export const Icon = ({ name, size = 22, width = 2.2 }) => html`<svg width=${size} height=${size} viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width=${width}
  stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d=${SHAPES[name]}/></svg>`;

export const Btn = ({ kind = '', busy, children, ...rest }) => html`<button type="button" ...${rest} class=${`btn ${kind} ${busy ? 'busy' : ''} ${rest.class || ''}`}
  disabled=${rest.disabled || busy} aria-busy=${busy || undefined}><span style="display:inline-flex;align-items:center;gap:10px">${children}</span></button>`;

export const Oops = ({ children, class: c }) => children ? html`<div class=${'oops ' + (c || '')} role="alert"><${Glyph} kind="broken" w=${26} sw=${4}/><span>${children}</span></div>` : null;

/** A labelled box. `error` belongs to this box and is read out with it. */
let ids = 0;
export function Field({ label, help, error, children, class: c }) {
  const id = useRef('f' + ++ids).current;
  return html`<div class=${`field ${error ? 'wrong-field' : ''} ${c || ''}`}>
    <label class="lab" for=${id}>${label}</label>${children(id, error ? id + 'e' : help ? id + 'h' : undefined)}
    ${error ? html`<div id=${id + 'e'}><${Oops}>${error}<//></div>` : help ? html`<span class="help" id=${id + 'h'}>${help}</span>` : null}</div>`;
}
export const Box = ({ label, help, error, value, set, class: c, ...rest }) => html`<${Field} label=${label} help=${help} error=${error} class=${c}>
  ${(id, by) => html`<input id=${id} class="box" value=${value} onInput=${e => set(e.target.value)} aria-describedby=${by} aria-invalid=${error ? 'true' : undefined} ...${rest}/>`}<//>`;

export const Tick = ({ checked, set, children, help, type = 'checkbox', name, ...rest }) => html`<label class="tick"><input type=${type} name=${name} checked=${checked}
  onChange=${e => set(e.target.checked)} ...${rest}/><span><b>${children}</b>${help ? html`<small>${help}</small>` : null}</span></label>`;

export function Dialog({ title, onClose, children, wide }) {
  const ref = useRef();
  useEffect(() => { const d = ref.current; if (!d.open) d.showModal(); return () => d.open && d.close(); }, []);
  return html`<dialog ref=${ref} aria-label=${title} style=${wide ? 'width:min(860px,calc(100vw - 32px))' : ''} onCancel=${e => { e.preventDefault(); onClose(); }}
    onClick=${e => { if (e.target === ref.current) onClose(); }}><div class="dlg-head"><h2>${title}</h2><button class="icon-btn" aria-label="Close" onClick=${onClose}><${Icon} name="cross"/></button></div>${children}</dialog>`;
}

/** Ask before something that is hard to take back. */
export function Confirm({ title, text, yes, onYes, onClose }) {
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const run = async () => { setBusy(true); setError(''); try { await onYes(); onClose(); } catch (e) { setError(e.message); setBusy(false); } };
  return html`<${Dialog} title=${title} onClose=${onClose}><div style="padding:14px 32px 32px"><p class="soft">${text}</p><${Oops}>${error}<//>
    <div style="display:flex;gap:22px;align-items:center;margin-top:28px;flex-wrap:wrap"><${Btn} kind="main" busy=${busy} onClick=${run}>${yes}<//><button class="quiet" onClick=${onClose}>Cancel</button></div></div><//>`;
}

export function useToast() {
  const [msg, set] = useState(null);
  useEffect(() => { if (!msg) return; const t = setTimeout(() => set(null), msg.oh ? 9000 : 4200); return () => clearTimeout(t); }, [msg]);
  const say = useCallback((text, oh) => set({ text, oh }), []);
  return [msg ? html`<div class=${'toast' + (msg.oh ? ' oh' : '')} role=${msg.oh ? 'alert' : 'status'}>${msg.text}</div>` : null, say];
}

export function Copy({ text, label = 'Copy' }) {
  const [done, set] = useState(false);
  useEffect(() => { if (!done) return; const t = setTimeout(() => set(false), 1800); return () => clearTimeout(t); }, [done]);
  return html`<button class="quiet" onClick=${async e => { e.stopPropagation(); set(await copyText(text)); }}><${Icon} name=${done ? 'check' : 'copy'} size=${18}/>${done ? 'Copied' : label}</button>`;
}

/** Old and new address with the shared part set quiet, so the difference is what you read. */
export function Swap({ from, to, kind }) {
  if (!to || isArchive(to)) return [html`<span class=${'mark ' + kind}>${cut(from)}</span>`, to ? html`<span class="soft small">${cut(to)}</span>` : null];
  const [a, b] = diffUrl(from, to);
  const show = (parts, state) => parts.map(p => p.same ? html`<span class="same">${cut(p.t)}</span>` : html`<b class=${'mark ' + state}>${cut(p.t)}</b>`);
  return [show(a, kind), show(b, 'ok')];
}

export const Out = ({ url, children }) => openable(url) ? html`<a class="quiet" href=${url} target="_blank" rel="noopener noreferrer">${children}<${Icon} name="out" size=${17}/></a>` : null;

/** While something loads: nothing at first, then a quiet running line, so quick answers do not flicker. */
export function Wait({ what = 'Loading' }) {
  return html`<div class="wait fade" role="status"><svg width="120" height="14" viewBox="0 0 120 14" fill="none" stroke-width="8" stroke-linecap="round"><path class="k-track" d="M7 7H113"/><path class="k-ok" d="M7 7H113"/></svg><span class="vh">${what}</span></div>`;
}

export function Trouble({ error, retry, title, way }) {
  return html`<div class="trouble"><${Glyph} kind="broken" w=${90} sw=${11}/><h2>${title || (error.status === 0 ? 'No answer' : 'That did not work')}</h2><p class="soft">${error.message}</p>
    ${way ? html`<a class="btn edge" href=${way[0]}>${way[1]}</a>` : retry ? html`<${Btn} kind="edge" onClick=${retry}>Try again<//>` : null}</div>`;
}

const MARK = { yes: ['check', 'Supports it'], no: ['cross', 'Does not support it'], unsure: ['dash', 'Not certain'], unused: ['dash', 'Not used'], off: ['dash', 'Not running'] };
export const Verdict = ({ v }) => html`<span class=${'verdict v-' + v} title=${MARK[v][1]}><${Icon} name=${MARK[v][0]} size=${16} width=${3}/><span class="vh">${MARK[v][1]}</span></span>`;
export const WHO = { rules: 'Rules', match: 'Match model', search: 'Search model', keywords: 'Keyword search', person: 'A person alone' };
export const who = b => b.who === 'search' && b.verdict === 'yes' && !b.trained ? WHO.keywords : WHO[b.who];

/** One cell of the "who backed this" columns. */
export function Backed({ by, who }) {
  if (!by || !by.length) return who === 'rules' ? html`<span class="soft">Chosen by a person</span>` : html`<span class="soft">–</span>`;
  const b = by.find(x => x.who === who);
  if (!b) return html`<span class="soft">–</span>`;
  const say = b.verdict === 'off' ? 'off' : b.verdict === 'unused' ? 'not needed' : who === 'match' ? Math.round(b.prob * 100) + '%' : who === 'search' ? (b.trained ? `result ${b.rank}` : `keywords, result ${b.rank}`) : b.verdict === 'yes' ? 'agree' : b.verdict === 'no' ? 'disagree' : 'unsure';
  return html`<span class=${'backed ' + b.verdict} title=${b.text}>${b.verdict === 'off' || b.verdict === 'unused' ? null : html`<${Verdict} v=${b.verdict}/>`}<span>${say}</span></span>`;
}

export const Address = ({ url }) => html`<span class=${isArchive(url) ? 'addr' : 'addr url'} title=${url}>${nameUrl(url)}</span>`;
