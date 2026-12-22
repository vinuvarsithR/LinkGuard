// Review: one link at a time. The sentence from the document, the old and the new address, who backs the new one, yes or no.
import { html, useState, useEffect, useRef, useMemo, useCallback, api, withKey, go, land, remember, useLoad, useSession, here, cut, openable, num, word, many, wmany, cap, when, linkName, shortUrl, nameUrl, isArchive, pct, date, day } from '../lib.js';
import { Btn, Copy, Icon, Oops, Out, Swap, Trouble, Verdict, Wait, who } from '../ui.js';
import { Glyph, states } from '../line.js';
import { Top } from '../main.js';
import { Tabs } from './scan.js';
import { short, long } from '../says.js';

const PARTS = [['safe', 'Certain fixes'], ['look', 'Suggestions to check'], ['moved', 'Works, but has moved'], ['nothing', 'No replacement found'], ['done', 'Done']];
const partOf = r => r.state ? 'done' : r.decision === 'MANUAL' ? 'nothing' : r.group === 'ok' ? 'moved' : r.decision === 'AUTO' ? 'safe' : 'look';
let acted = false;                             // a button here was pressed, and may be gone by now
export const healing = {};                     // scan id -> how its line looked before the fixes, for the corrected-files page

export function Review({ scan, query, reload }) {
  const s = useSession(), can = s.can.approve;
  const { data, error, reload: again } = useLoad(`scan/${scan.id}/fixes`);
  const [picked, setPicked] = useState(() => remember.get('decisions:' + scan.id, {}));
  const [open, setOpen] = useState(null), [asking, setAsking] = useState(false), [busy, setBusy] = useState(false), [oops, setOops] = useState('');
  const [shown, setShown] = useState({}), [reading, setReading] = useState(false);
  const pane = useRef(), side = useRef();
  useEffect(() => { document.title = 'Review the fixes – LinkGuard'; }, []);

  const rows = data ? data.rows : [];
  const parts = useMemo(() => { const m = Object.fromEntries(PARTS.map(([k]) => [k, []])); rows.forEach(r => m[partOf(r)].push(r)); return m; }, [data]);
  const order = useMemo(() => PARTS.flatMap(([k]) => parts[k]), [parts]);
  const at = order.findIndex(r => r.key === open);

  useEffect(() => {                             // where to start: the link in the address, the chosen part, or the first undecided one
    if (!data || !order.length) return;
    const want = query.link && order.find(r => r.key === query.link), part = query.part && parts[query.part] && parts[query.part][0];
    const start = want || part || order.find(r => !r.state && !picked[r.key]) || order[0];
    setOpen(start.key);
    if (want || part) setReading(true);
  }, [data, query.link, query.part]);
  useEffect(() => {
    if (pane.current) pane.current.scrollTop = 0;
    const el = side.current && side.current.querySelector('[aria-current]');
    if (el) { el.scrollIntoView({ block: 'nearest' }); if (side.current.contains(document.activeElement)) el.focus(); }
  }, [open]);

  const save = next => { setPicked(next); remember.set('decisions:' + scan.id, Object.keys(next).length ? next : null); };
  const decide = useCallback((key, d) => { setPicked(old => { const next = { ...old }; if (d) next[key] = d; else delete next[key]; remember.set('decisions:' + scan.id, Object.keys(next).length ? next : null); return next; }); }, [scan.id]);
  const step = useCallback(n => setOpen(k => { const i = order.findIndex(r => r.key === k); return order[Math.max(0, Math.min(order.length - 1, i + n))].key; }), [order]);
  const onward = useCallback(key => {           // after a decision, the next link still waiting for one
    setPicked(now => { const i = order.findIndex(r => r.key === key), rest = [...order.slice(i + 1), ...order.slice(0, i)].find(r => !r.state && r.decision !== 'MANUAL' && !now[r.key]);
      if (rest) setTimeout(() => setOpen(k => k === key ? rest.key : k), 620); return now; });
  }, [order]);

  const yes = order.filter(r => picked[r.key] && picked[r.key].url), no = order.filter(r => picked[r.key] && picked[r.key].leave), todo = order.filter(r => !r.state && r.decision !== 'MANUAL' && !picked[r.key]);
  const apply = async name => {
    const reviewer = s.login_required ? undefined : (name || s.reviewer);
    if (!s.login_required && !reviewer) { setAsking(true); return; }
    if (name) { remember.set('reviewer', name); s.set(x => ({ ...x })); }
    setAsking(false); setBusy(true); setOops('');
    try {
      healing[scan.id] = states(scan);
      await api('apply/' + scan.id, { body: { approvals: yes.map(r => ({ key: r.key, url: picked[r.key].url })), reviewer } });
      const left = { ...picked }; yes.forEach(r => delete left[r.key]); save(left);
      go(`/scan/${scan.id}/files`); reload();
    } catch (e) { delete healing[scan.id]; setOops(e.message); setBusy(false); }
  };

  const top = html`<${Top} at="scans"><${Tabs} scan=${scan} at="fixes"/><//>`;
  if (error) return html`${top}<main class="page work"><${Trouble} error=${error} retry=${again}/></main>`;
  if (!data) return html`${top}<${Wait}/>`;
  if (!order.length) return html`${top}<main id="main" class="page work"><h1 class="h1-work">Nothing to fix here.</h1><p class="lead" style="margin-top:16px">Every link that could be checked opens the right page.</p></main>`;

  return html`<div class=${'review' + (reading ? ' reading' : '')}>${top}<main id="main" class="page desk">
    <nav class="side" ref=${side} aria-label="Links to review">${PARTS.map(([k, name]) => {
      const items = parts[k]; if (!items.length) return null;
      const n = shown[k] || (k === 'done' ? 30 : 100), waiting = items.filter(r => !picked[r.key]);
      return html`<section key=${k}><header><h2>${name} <span>${num(items.length)}</span></h2>${k === 'safe' && can && items.length > 1 ? html`<button class="quiet small" disabled=${!waiting.length}
          onClick=${() => { const next = { ...picked }; waiting.forEach(r => { next[r.key] = { url: r.best.url }; }); save(next); }}>${waiting.length ? 'Approve all' : 'All approved'}</button>` : null}</header>
        <ul>${items.slice(0, n).map(r => html`<${Row} key=${r.key} r=${r} on=${r.key === open} d=${picked[r.key]} pick=${() => { setOpen(r.key); setReading(true); }}/>`)}</ul>
        ${items.length > n ? html`<button class="quiet" onClick=${() => setShown({ ...shown, [k]: n + 300 })}>Show more</button>` : null}</section>`;
    })}</nav>
    <div class="pane" ref=${pane}><button class="quiet back" onClick=${() => setReading(false)}><${Icon} name="back" size=${18}/>All links</button>
      ${open ? html`<${One} key=${open} scan=${scan} row=${order[at]} decision=${picked[open]} decide=${decide} onward=${onward} step=${step} at=${at} of=${order.length} can=${can} next=${order[at + 1]}/>` : null}</div>
  </main>
  ${can ? html`<div class="applybar white"><div class="page">
    ${asking ? html`<${WhoAreYou} yes=${apply} no=${() => setAsking(false)}/>` : html`
    <${Tally} yes=${yes.length} no=${no.length} todo=${todo.length}/>
    <p aria-live="polite">${yes.length ? html`<b>${num(yes.length)} approved</b>` : 'Nothing approved yet'}${no.length ? `, ${num(no.length)} left as ${no.length === 1 ? 'it is' : 'they are'}` : ''}${todo.length ? html`<span class="soft">, ${num(todo.length)} to go</span>` : yes.length || no.length ? html`<span class="soft">, all decided</span>` : ''}</p>
    <span class="gap"></span>${oops ? html`<${Oops}>${oops}<//>` : null}
    ${s.reviewer ? html`<p class="soft small who">Approving as ${s.reviewer}${s.login_required ? '' : html` <button class="quiet small" onClick=${() => setAsking(true)}>change</button>`}</p>` : null}
    <${Btn} kind="main" busy=${busy} disabled=${!yes.length} onClick=${() => apply()}>Make corrected copies<//>`}</div></div>` : null}</div>`;
}

function Row({ r, on, d, pick }) {
  const kind = r.state === 'fixed' || (d && d.url) ? 'fixed' : r.group;
  return html`<li><button class=${on ? 'on' : ''} aria-current=${on ? 'true' : undefined} tabindex=${on ? 0 : -1} onClick=${pick}><span class="sign"><${Glyph} kind=${kind}/></span>
    <span class="min"><b class="clip">${linkName(r)}</b><small class="clip">${short(r)}${r.places > 1 ? `, ${num(r.places)} places` : ''}</small></span>
    ${r.state === 'fixed' ? html`<${Icon} name="check" size=${18}/>` : r.state === 'byhand' ? html`<small>by hand</small>` : d && d.url ? html`<${Icon} name="check" size=${20} width=${3}/>` : d ? html`<small>left</small>` : null}</button></li>`;
}

function Tally({ yes, no, todo }) {
  const all = yes + no + todo || 1, W = 150, sw = 8, w = n => Math.max(0, n / all * (W - sw));
  return html`<svg class="wide-only" width=${W} height="16" viewBox=${`0 0 ${W} 16`} fill="none" stroke-width=${sw} stroke-linecap="round" aria-hidden="true"><path class="k-track" d=${`M4 8H${W - 4}`}/>
    ${yes + no ? html`<path stroke="#a5a1b8" d=${`M4 8H${4 + w(yes + no)}`}/>` : null}${yes ? html`<path class="k-ok" d=${`M4 8H${4 + w(yes)}`}/>` : null}</svg>`;
}

function WhoAreYou({ yes, no }) {
  const [name, set] = useState(remember.get('reviewer', '')), box = useRef();
  useEffect(() => box.current.focus(), []);
  return html`<form class="whoareyou" onSubmit=${e => { e.preventDefault(); if (name.trim()) yes(name.trim()); }}><label for="reviewer"><b>Your name</b> <span class="soft">goes in the change log next to every fix</span></label>
    <input id="reviewer" ref=${box} class="box" value=${name} onInput=${e => set(e.target.value)} autocomplete="name"/><${Btn} kind="main" type="submit" disabled=${!name.trim()}>Make corrected copies<//><button type="button" class="quiet" onClick=${no}>Cancel</button></form>`;
}

/* ---------------------------------------------------------------- one link */

const cache = new Map();
const fetchLink = (id, key) => { const k = id + ' ' + key; if (!cache.has(k)) { if (cache.size > 60) cache.delete(cache.keys().next().value); cache.set(k, api(`scan/${id}/link?link=${encodeURIComponent(key)}`).catch(e => { cache.delete(k); throw e; })); } return cache.get(k); };
export const forget = () => cache.clear();

function One({ scan, row, decision, decide, onward, step, at, of, can, next }) {
  const [l, set] = useState(null), [error, setError] = useState(null);
  const [choice, setChoice] = useState(decision && decision.url || ''), [own, setOwn] = useState(decision && decision.own ? decision.url : '');
  useEffect(() => { let live = true; fetchLink(scan.id, row.key).then(d => live && set(d), e => live && setError(e)); if (next) fetchLink(scan.id, next.key).catch(() => {}); return () => { live = false; }; }, []);

  const offered = l ? l.candidates.filter(c => c.bucket !== 'MANUAL') : [], weak = l ? l.candidates.filter(c => c.bucket === 'MANUAL') : [];
  const url = choice || (l && l.done && l.done.url) || (offered[0] && offered[0].url) || '';
  const cand = l && l.candidates.find(c => c.url === url || (l.done && l.done.url === url && c.source === 'local_file' && c === offered[0]));
  const typed = !!url && !cand;
  const approve = () => { if (!url) return; acted = true; decide(l.key, { url, own: typed || undefined }); onward(l.key); };
  const leave = () => { acted = true; decide(l.key, { leave: true }); onward(l.key); };
  const choose = u => { setChoice(u); if (decision && decision.url) decide(l.key, { url: u }); };

  useEffect(() => {
    const on = e => {
      if (e.target.closest('input,textarea,select,dialog') || e.metaKey || e.ctrlKey || e.altKey) return;
      const k = e.key.toLowerCase();
      if (k === 'j' || e.key === 'ArrowDown') { e.preventDefault(); step(1); } else if (k === 'k' || e.key === 'ArrowUp') { e.preventDefault(); step(-1); }
      else if (can && l && k === 'a') approve(); else if (can && l && k === 's') leave(); else if (can && l && k === 'u') decide(l.key, null);
    };
    addEventListener('keydown', on);
    return () => removeEventListener('keydown', on);
  });

  const art = useRef();
  useEffect(() => { if (l && acted) land(art.current); }, [l, decision]);

  if (error) return html`<${Trouble} error=${error}/>`;
  if (!l) return html`<${Wait}/>`;
  const yes = !!(decision && decision.url), left = !!(decision && decision.leave), was = l.done && l.done.state === 'fixed';
  const mood = yes || was ? 'sky' : left ? 'calm' : l.group === 'ok' ? 'sky' : 'blush', kind = yes || was ? 'fixed' : l.group;
  const now = l.title && l.final_url && l.final_url !== l.url && l.group === 'wrong' ? l.title : '';
  const code = l.label === 'HARD_BROKEN' || l.label === 'SERVER_ERROR' ? ` (${l.status})` : '';
  const [from, to] = Swap({ from: l.where[0] ? l.where[0].raw_url : l.url, to: url, kind: l.group });
  const all = l.where.length && l.byhand >= l.places;

  return html`<article class="one" ref=${art}>
    <div class=${'quote ' + mood}>
      <p class="from">${l.quote.doc || row.doc}${l.quote.location ? html`<span>, ${l.quote.location}</span>` : ''}</p>
      <blockquote class=${(l.quote.match || '').length > 60 ? 'long' : ''}>${l.quote.before}<span class=${'mark ' + kind}>${openable(l.quote.match) ? cut(l.quote.match) : l.quote.match}</span>${l.quote.after}</blockquote>
      <div class="finding"><span class="sign"><${Glyph} kind=${kind}/></span><p>${yes ? html`<b>Approved.</b> The link will lead to the new address.` : was ? html`<b>Fixed</b> by ${l.done.by}, ${when(l.done.at)}.` : left ? html`<b>Left as it is.</b> ${short(l)}${code}.`
        : html`<b>${short(l)}${code}.</b> ${long(l)}${now ? ` It now opens “${now}”.` : ''}`}${l.since && !yes && !was ? html` <span class="soft">Since ${day(l.since)}.</span>` : ''}</p></div>
    </div>

    <dl class="swap"><div><dt>In the document</dt><dd class="addr url">${from}</dd></div>
      <div><dt>${yes || was ? 'Will become' : url ? 'Change it to' : 'Replacement'}</dt><dd class="addr url new">${to ? html`${isArchive(url) ? html`<span class="name">${nameUrl(url)}, on web.archive.org</span>` : null}${to} <${Out} url=${url}>Open<//>` : html`<span class="soft">Nothing convincing was found. If you know where the page went, type its address below.</span>`}
        ${typed ? html`<p class="soft small">Typed by you. LinkGuard has not checked it.</p>` : cand && cand.unverified ? html`<p class="soft small">LinkGuard could not compare this ${cand.source === 'library' ? 'document' : 'page'} with the original. Open it before you approve.</p>` : null}</dd></div></dl>

    ${can ? html`<div class="decide">${yes || left ? html`<${Btn} kind="edge" onClick=${() => decide(l.key, null)}>Undo<//><button class="quiet" onClick=${() => step(1)}>Next link</button>`
      : html`<${Btn} kind="main big" disabled=${!url} onClick=${approve}><${Icon} name="check" width=${2.8}/>${was ? 'Approve this instead' : 'Approve'}<//><${Btn} kind="edge big" onClick=${leave}>Leave as it is<//>`}
      <p class="keys soft small wide-only"><kbd>A</kbd> approve <kbd>S</kbd> leave <kbd>J</kbd> <kbd>K</kbd> next and previous</p></div>` : null}
    ${l.byhand && url ? html`<p class="soft small byhand">${all ? `${l.places === 1 ? 'The address is' : `All ${num(l.places)} places are`} printed as plain text, which LinkGuard does not rewrite. ${can ? `If you approve, ${l.places === 1 ? 'it goes' : 'they go'} on the list to change by hand.` : `${l.places === 1 ? 'It has' : 'They have'} to be changed by hand.`}`
      : `${cap(many(l.byhand, 'place'))} of ${num(l.places)} ${l.byhand === 1 ? 'is' : 'are'} printed as plain text, which LinkGuard does not rewrite. ${l.byhand === 1 ? 'That one goes' : 'Those go'} on the list to change by hand.`}</p>` : null}

    <${Plainly} id=${scan.id} link=${l.key} url=${typed ? '' : url}/>

    ${cand ? html`<section class="proof"><h3>Why this address</h3>
      ${cand.source !== 'local_file' && (cand.title || l.original.title) ? html`<dl class="pair">
        ${l.original.title || l.original.date ? html`<div><dt>The original</dt><dd>${l.original.title || 'Title not kept'} ${l.original.url && cand.source !== 'wayback' ? html`<${Out} url=${l.original.url}>Open<//>` : null}${l.original.date ? html`<small>from the copy saved on ${date(l.original.date)}</small>` : null}</dd></div>` : null}
        ${cand.source !== 'wayback' ? html`<div><dt>${cand.source === 'library' ? 'The document' : 'The new page'}</dt><dd>${cand.title || 'No title'}</dd></div>
        ${l.original.title || l.original.date ? html`<div><dt>How alike</dt><dd class="alike"><${Alike} name="Titles" v=${cand.title_sim}/><${Alike} name="Text" v=${cand.text_sim}/></dd></div>` : null}` : null}</dl>` : null}
      <ul class="backers">${cand.backing.map(b => html`<li key=${b.who}><${Verdict} v=${b.verdict}/><b>${who(b)}</b><span class=${b.verdict === 'off' || b.verdict === 'unused' ? 'soft' : ''}>${b.text}</span></li>`)}</ul></section>` : null}

    <section class="else"><h3>${offered.length > 1 ? 'Or choose another address' : url ? 'Or use your own address' : 'Use your own address'}</h3>
      ${offered.length > 1 ? html`<ul class="choices">${offered.map(c => html`<li key=${c.url}><label><input type="radio" name="choice" checked=${c.url === url} disabled=${!can} onChange=${() => choose(c.url)}/><span class="min"><b class=${isArchive(c.url) ? 'addr' : 'addr url'}>${nameUrl(c.url)}</b><small class="addr">${c.source_name}${c.title && c.source !== 'wayback' ? `. “${c.title}”` : ''}</small></span></label><${Out} url=${c.url}>Open<//></li>`)}</ul>` : null}
      ${can ? html`<form class="own" onSubmit=${e => { e.preventDefault(); const v = own.trim(); if (v) choose(/^[a-z]+:|^\/|^\.|\\/i.test(v) || l.label === 'LOCAL_MISSING' ? v : 'https://' + v); }}><label class="vh" for="own">Your own address</label><input id="own" class="box url" value=${own} onInput=${e => setOwn(e.target.value)} placeholder=${l.label === 'LOCAL_MISSING' ? 'folder/file.pdf' : 'https://'} spellcheck="false"/><${Btn} kind="edge" type="submit" disabled=${!own.trim()}>Use this<//></form>` : null}
      ${weak.length ? html`<details><summary>${many(weak.length, 'page')} looked at and turned down</summary><ul class="weak">${weak.map(c => html`<li key=${c.url}><span class="min"><b class="addr url">${shortUrl(c.url)}</b><small>${c.title ? `“${c.title}”. ` : ''}${c.veto ? cap(c.veto) : `Titles ${pct(c.title_sim)} alike, text ${pct(c.text_sim)}${c.model_prob != null ? `, match model ${pct(c.model_prob)}` : ''}`}</small></span><${Out} url=${c.url}>Open<//></li>`)}</ul></details>` : null}</section>

    <section class="places"><h3>${l.places === 1 ? 'Where it is' : `Where it is, ${num(l.places)} places`}</h3><${Places} l=${l}/></section>
  </article>`;
}

const Alike = ({ name, v }) => html`<span class="alike-one"><span>${name}</span><svg width="120" height="8" viewBox="0 0 120 8" stroke-width="8" stroke-linecap="round" aria-hidden="true"><path class="k-track" d="M4 4H116"/>${v > .01 ? html`<path class="k-ok" d=${`M4 4H${4 + 112 * Math.min(1, v)}`}/>` : null}</svg><b>${pct(v)}</b></span>`;

function Places({ l }) {
  const [all, set] = useState(false), rows = all ? l.where : l.where.slice(0, 5);
  return html`<ul class="where">${rows.map((w, i) => html`<li key=${i}><span class="min">${w.web_url ? html`<a href=${w.web_url} target="_blank" rel="noopener noreferrer" class="addr">${cut(w.doc)}</a>` : html`<span class="addr">${cut(w.doc)}</span>`}</span><span class="soft">${w.location}</span><span class="soft">${w.byhand ? 'plain text, by hand' : 'link, rewritten for you'}</span></li>`)}</ul>
    ${l.where.length > 5 && !all ? html`<button class="quiet" onClick=${() => set(true)}>Show all ${num(l.where.length)}</button>` : null}${all && l.places > l.where.length ? html`<p class="soft small">The first ${num(l.where.length)} are shown. The report lists all ${num(l.places)}.</p>` : null}`;
}

/** Two or three sentences about this link, written on this computer. They arrive a sentence at a time and decide nothing. */
function Plainly({ id, link, url }) {
  const s = useSession(), [t, set] = useState({ text: '', done: false });
  const on = !!s.setup.explainer;
  useEffect(() => {
    if (!on) return;
    set({ text: '', done: false });
    const es = new EventSource(withKey(`/api/explain/${id}?link=${encodeURIComponent(link)}${url ? '&url=' + encodeURIComponent(url) : ''}`));
    es.onmessage = m => { const d = JSON.parse(m.data); if (d.done) { es.close(); set(d.error ? { gone: true } : { ...d, text: d.text, done: true }); } else set(o => ({ ...o, text: (o.text ? o.text + ' ' : '') + d.text })); };
    es.onerror = () => { es.close(); set(o => o.text ? { ...o, done: true } : { gone: true }); };
    return () => es.close();
  }, [id, link, url, on]);
  if (!on || t.gone || (!t.text && t.done)) return null;
  return html`<section class="plainly"><h3>In plain words</h3><p aria-live="polite">${t.text}${t.done ? '' : html`<span class="writing" role="status"><span class="vh">Still writing</span><i></i><i></i><i></i></span>`}</p>
    ${t.done ? html`<p class="soft small">${t.source === 'model' ? `Written on ${here(s)} by ${t.model || 'a language model'} from the evidence below, and checked against it. It has no say in what gets approved.` : 'Put together from the evidence below.'}</p>` : null}</section>`;
}
