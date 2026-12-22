// The line: solid = works, gaps = broken, wave = wrong page, dots = can't be checked, sleeve = fixed.
import { html, useRef, useWidth, useState, useEffect, useLayoutEffect, num, calm } from './lib.js';

export const KINDS = ['ok', 'fixed', 'broken', 'wrong', 'unknown'];
export const SAYS = { ok: 'work', fixed: 'fixed', broken: 'are broken', wrong: 'open the wrong page', unknown: "can't be checked" };
export const SAYS_ONE = { ok: 'works', fixed: 'fixed', broken: 'is broken', wrong: 'opens the wrong page', unknown: "can't be checked" };
const r1 = v => Math.round(v * 10) / 10;

/** One stretch of line, w wide, starting at x. n = how many gaps, waves or sleeves to show. */
export function stretch(kind, x, w, y, sw, n, key) {
  const r = sw / 2, end = x + w - r, cls = 'k-' + kind;
  x = r1(x);
  if (w <= sw) return html`<path key=${key} class=${cls} d=${`M${r1(x + w / 2)} ${y}h.01`}/>`;
  if (kind === 'ok' || kind === 'ink' || kind === 'track') return html`<path key=${key} class=${cls} d=${`M${x + r} ${y}H${r1(end)}`}/>`;
  if (kind === 'fixed') {
    n = Math.max(1, Math.min(n || 1, Math.floor(w / (sw * 5)) || 1));
    const u = w / n, sl = Math.min(u * .46, sw * 3.6);
    return html`<g key=${key}><path class="k-fixed" d=${`M${x + r} ${y}H${r1(end)}`}/>${Array.from({ length: n }, (_, i) =>
      html`<rect class="k-fixed" x=${r1(x + u * (i + .5) - sl / 2)} y=${r1(y - sw * .98)} width=${r1(sl)} height=${r1(sw * 1.96)} rx=${r1(sw * .6)}/>`)}</g>`;
  }
  if (kind === 'unknown') {
    n = Math.max(2, Math.round((w + sw) / (sw * 2.3)));
    let d = '';
    for (let i = 0; i < n; i++) d += `M${r1(x + r + (w - sw) * i / (n - 1))} ${y}h.01`;
    return html`<path key=${key} class=${cls} d=${d}/>`;
  }
  if (kind === 'broken') {
    n = Math.max(1, Math.min(n || 1, Math.floor(w / (sw * 3.6)) || 1));
    const u = w / n, g = Math.min(u * .3, sw * 1.5) + sw;
    let d = '', from = x + r;
    for (let i = 0; i < n; i++) { const m = x + u * (i + .5); d += `M${r1(from)} ${y}H${r1(Math.max(from, m - g / 2))}`; from = m + g / 2; }
    return html`<path key=${key} class=${cls} d=${d + `M${r1(Math.min(from, end))} ${y}H${r1(end)}`}/>`;
  }
  n = Math.max(1, Math.round(w / (sw * 5)), Math.min(n || 99, Math.round(w / (sw * 3.5))));      // a wave stretched too long would look flat
  const p = (w - sw) / n, a = Math.min(sw * .72, p * .21);
  let d = `M${x + r} ${y}`;
  for (let i = 0; i < n; i++) d += `q${r1(p / 4)} ${r1(-a * 2)} ${r1(p / 2)} 0q${r1(p / 4)} ${r1(a * 2)} ${r1(p / 2)} 0`;
  return html`<path key=${key} class=${cls} d=${d}/>`;
}

const Svg = ({ w, h, sw, cls, label, children }) => html`<svg class=${'line ' + (cls || '')} width=${w} height=${h} viewBox=${`0 0 ${w} ${h}`} fill="none"
  stroke-width=${sw} stroke-linecap="round" stroke-linejoin="round" role=${label ? 'img' : undefined} aria-label=${label || undefined} aria-hidden=${label ? undefined : 'true'}>${children}</svg>`;

/** The little sign in front of a link. Always stands next to words that say the same. */
export function Glyph({ kind, w = 34, sw = 4.6 }) {
  const n = { broken: 1, wrong: 2, fixed: 1 }[kind];
  return html`<${Svg} w=${w} h=${r1(sw * 3)} sw=${sw}>${stretch(kind, 0, w, r1(sw * 1.5), sw, n)}<//>`;
}

/** Counts per state, with fixed links taken out of the state they were in. */
export function states(d) {
  const g = d.groups, f = d.fixed_groups || {};
  return { ok: g.ok, fixed: d.fixed || 0, broken: g.broken - (f.broken || 0), wrong: g.wrong - (f.wrong || 0), unknown: g.unknown };
}

/** What is left to do, for the end of a row: links waiting for a decision, else places only a person can change. */
export function Left({ d, links = d.unique }) {
  if (d.open) return html`<b>${num(d.open)}</b> to fix${d.hand ? html`<small>${num(d.hand)} by hand</small>` : null}`;
  return d.hand ? html`<b>${num(d.hand)}</b> by hand` : d.fixed ? 'fixed' : links ? 'all fine' : 'no links';
}

/** Widths in proportion to the counts, but never too short to carry their sign (or their label). */
function widths(parts, total, W, gap, min) {
  const room = W - gap * (parts.length - 1);
  let free = room, sum = total;
  const w = new Map();
  for (const p of [...parts].sort((a, b) => a.n - b.n)) {
    const share = sum ? p.n / sum * free : free / parts.length;
    const mine = share < min ? Math.min(min, room / parts.length) : share;
    w.set(p.kind, mine); free -= mine; sum -= p.n;
  }
  return parts.map(p => w.get(p.kind));
}

export const sentence = c => KINDS.filter(k => c[k]).map(k => `${num(c[k])} ${(c[k] === 1 ? SAYS_ONE : SAYS)[k]}`).join(', ');

/** A small line for table rows. */
export function MiniLine({ counts, w = 280, sw = 6, scale = 1, draw }) {
  const parts = KINDS.filter(k => counts[k]).map(k => ({ kind: k, n: counts[k] }));
  if (!parts.length) return html`<${Svg} w=${w} h=${sw * 3} sw=${sw} label="No links">${stretch('track', 0, w, sw * 1.5, sw)}<//>`;
  const total = parts.reduce((s, p) => s + p.n, 0), W = Math.max(sw * 8, w * scale), gap = sw * .9;
  const ws = widths(parts, total, W, gap, Math.min(sw * 4.4, W / parts.length));
  let x = 0;
  return html`<${Svg} w=${w} h=${sw * 3} sw=${sw} cls=${draw ? 'draw' : ''} label=${sentence(counts)}>${parts.map((p, i) => {
    const s = stretch(p.kind, x, ws[i], sw * 1.5, sw, p.n); x += ws[i] + gap; return s;
  })}<//>`;
}

/** The big line with its counts underneath. href(kind) makes each stretch a way into the list. */
export function HealthLine({ counts, href, draw = true, was, quietly }) {
  const ref = useRef();
  const W = useWidth(ref);
  const sw = W < 700 ? 12 : 18, gap = sw * 1.15, h = sw * 2.7;
  const parts = KINDS.filter(k => counts[k]).map(k => ({ kind: k, n: counts[k] }));
  const total = parts.reduce((s, p) => s + p.n, 0);
  let ws = [], xs = [];
  if (W) {
    ws = widths(parts, total, W, gap, W < 700 ? sw * 4 : 158);
    let x = 0;
    xs = ws.map(w => { const at = x; x += w + gap; return at; });
  }
  return html`<div class="health" ref=${ref}>
    ${W ? html`<${Heal} was=${was} W=${W} h=${h} sw=${sw} gap=${gap}><${Svg} w=${W} h=${h} sw=${sw} cls=${draw && !was ? 'draw' : ''} label=${sentence(counts)}>
      ${parts.map((p, i) => stretch(p.kind, xs[i], ws[i], h / 2, sw, p.n))}<//><//>
      <div class=${`labels${quietly ? ' fade' : ''}`}>${parts.map((p, i) => {
        const inner = html`<b>${num(p.n)}</b><span>${(p.n === 1 ? SAYS_ONE : SAYS)[p.kind]}</span>`;
        return href ? html`<a key=${p.kind} href=${href(p.kind)} style=${`left:${xs[i]}px`}>${inner}</a>` : html`<div key=${p.kind} style=${`left:${xs[i]}px`}>${inner}</div>`;
      })}</div>` : html`<div style="height:140px"></div>`}
  </div>`;
}

/** Shows the line as it was, then lets the repaired one run over it from left to right. */
function Heal({ was, W, h, sw, gap, children }) {
  const [step, set] = useState(was && !calm() ? 0 : 2);
  useEffect(() => { if (step === 0) { const t = setTimeout(() => set(1), 550); return () => clearTimeout(t); } if (step === 1) { const t = setTimeout(() => set(2), 1700); return () => clearTimeout(t); } }, [step]);
  if (step === 2) return children;
  const parts = KINDS.filter(k => was[k]).map(k => ({ kind: k, n: was[k] }));
  const ws = widths(parts, parts.reduce((s, p) => s + p.n, 0), W, gap, W < 700 ? sw * 4 : 158);
  let x = 0;
  return html`<div class=${'heal' + (step ? ' go' : '')}><div class="before"><${Svg} w=${W} h=${h} sw=${sw}>${parts.map((p, i) => { const s = stretch(p.kind, x, ws[i], h / 2, sw, p.n); x += ws[i] + gap; return s; })}<//></div>
    <div class="after">${children}</div></div>`;
}

/* ---------------------------------------------------------------- while a scan runs */

const ease = t => 1 - Math.pow(1 - t, 3);

/** Every checked link drops onto the line as its own piece, in the order it was checked. When all are in, the pieces
    sort themselves into the four states. Above `EACH` links they are shown as growing stretches instead. */
export const EACH = 90;
export function LiveLine({ pieces, counts, total, plain, sorted }) {
  const ref = useRef();
  const W = useWidth(ref);
  const [, tick] = useState(0);
  const now = useRef({ t0: 0, from: null, grown: 0, shown: {} }).current;
  const sw = W < 700 ? 12 : 18, h = sw * 2.7, gap = sw * 1.15;
  const each = pieces && total <= EACH;

  useEffect(() => {
    let raf, last = performance.now();
    const loop = t => {
      const dt = Math.min(60, t - last); last = t;
      let moving = false;
      for (const k of KINDS) {
        const goal = counts[k] || 0, cur = now.shown[k] || 0;
        if (Math.abs(goal - cur) > .01) { now.shown[k] = cur + (goal - cur) * Math.min(1, dt / 160); moving = true; } else now.shown[k] = goal;
      }
      if (Math.abs((plain || 0) - now.grown) > .0005) { now.grown += ((plain || 0) - now.grown) * Math.min(1, dt / 200); moving = true; }
      if (sorted && now.t0 && t - now.t0 < 900) moving = true;
      if (moving) { tick(n => n + 1); raf = requestAnimationFrame(loop); }
    };
    raf = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf);
  }, [counts.ok, counts.broken, counts.wrong, counts.unknown, plain, sorted, W]);

  useLayoutEffect(() => { if (sorted && !now.t0) { now.t0 = performance.now(); tick(n => n + 1); } }, [sorted]);

  if (!W) return html`<div ref=${ref} style=${`height:${h}px`}></div>`;
  const y = h / 2, body = [stretch('track', 0, W, y, sw, 0, 'track')];

  if (each && total) {
    const slot = W / total, thin = Math.max(5, Math.min(sw, slot / 4.4));      // short pieces are drawn thinner, or their gaps and waves would close up
    const groups = KINDS.filter(k => pieces.some(p => p.kind === k)).map(k => ({ kind: k, n: pieces.filter(p => p.kind === k).length }));
    const ws = widths(groups, pieces.length, W, gap, W < 700 ? sw * 4 : 158);
    const start = {}; let x = 0;
    groups.forEach((g, i) => { start[g.kind] = { x, w: ws[i] / g.n, i: 0 }; x += ws[i] + gap; });
    const t = sorted && now.t0 ? calm() ? 1 : ease(Math.min(1, (performance.now() - now.t0) / 850)) : 0;
    if (t >= 1) return html`<div ref=${ref}><${Svg} w=${W} h=${h} sw=${sw}>${groups.map(g => stretch(g.kind, start[g.kind].x, ws[groups.indexOf(g)], y, sw, g.n, g.kind))}<//></div>`;
    const thick = thin + (sw - thin) * t;
    body[0] = html`<g key="track" stroke-width=${thin}>${stretch('track', 0, W, y, thin)}</g>`;
    pieces.forEach((p, i) => {
      const s = start[p.kind], from = { x: i * slot, w: Math.max(thin, slot - Math.min(gap, slot * .22)) }, to = { x: s.x + s.w * s.i++, w: s.w };
      body.push(html`<g key=${p.key} class="drop" stroke-width=${r1(thick)}>${stretch(p.kind, from.x + (to.x - from.x) * t, from.w + (to.w - from.w) * t, y, thick, p.kind === 'wrong' ? 0 : 1)}</g>`);
    });
    if (t > 0) body.shift();
  } else if (total) {
    if (plain !== undefined && !KINDS.some(k => counts[k])) { if (now.grown > 0) body.push(stretch('ink', 0, Math.max(sw, W * now.grown), y, sw, 0, 'ink')); }
    else {
      const parts = KINDS.filter(k => (now.shown[k] || 0) >= .5).map(k => ({ kind: k, n: now.shown[k] }));
      const done = parts.reduce((s, p) => s + p.n, 0), room = W * Math.min(1, done / total);
      if (parts.length && room > sw) {
        const ws = widths(parts, done, room, Math.min(gap, room / parts.length / 3), Math.min(sw * 2.6, room / parts.length));
        let x = 0;
        parts.forEach((p, i) => { body.push(stretch(p.kind, x, ws[i], y, sw, Math.ceil(p.n), p.kind)); x += ws[i] + Math.min(gap, room / parts.length / 3); });
      }
      if (sorted) body.shift();
    }
  }
  return html`<div ref=${ref}><${Svg} w=${W} h=${h} sw=${sw}>${body}<//></div>`;
}
