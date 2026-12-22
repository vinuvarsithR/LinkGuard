// One scan: the live view while it runs, then its result and the pages behind it.
import { html, useState, useEffect, useRef, api, withKey, useLoad, useSession, num, word, Word, many, wmany, when, cap, took, linkName, shortUrl, landOnPage } from '../lib.js';
import { Btn, Trouble, Wait, Icon } from '../ui.js';
import { HealthLine, LiveLine, Glyph, MiniLine, states, EACH } from '../line.js';
import { Top } from '../main.js';
import { Review } from './review.js';
import { Links } from './links.js';
import { Documents, DocRows, Unread } from './documents.js';
import { Files } from './files.js';
import { Ledger } from './ledger.js';
import { short } from '../says.js';

export function Scan({ id, view, query }) {
  const { data, error, reload } = useLoad('scan/' + id);
  const watched = useRef(false);
  if (error && error.status === 404) return html`<${Top} at="scans"/><main class="page" style="padding-top:10vh"><${Trouble} title="This scan is not here" error=${{ message: 'Its address may be incomplete, or it stopped before it was finished.' }} way=${['#/scans', 'See all scans']}/></main>`;
  if (error && !data) return html`<${Top}/><main class="page" style="padding-top:10vh"><${Trouble} error=${error} retry=${reload}/></main>`;
  if (!data) return html`<${Top}/><${Wait}/>`;
  if (data.running) return html`<${Live} id=${id} source=${data.source} onDone=${() => { watched.current = true; reload(); }}/>`;
  const props = { scan: data, query, reload, watched: watched.current };
  if (view === 'fixes') return html`<${Review} ...${props}/>`;
  if (view === 'links') return html`<${Links} ...${props}/>`;
  if (view === 'documents') return html`<${Documents} ...${props}/>`;
  if (view === 'files') return html`<${Files} ...${props}/>`;
  return html`<${Result} ...${props}/>`;
}

/** The row of pages that belong to one scan. */
export function Tabs({ scan, at }) {
  const base = '#/scan/' + scan.id, todo = scan.open + scan.moved;
  const tab = (view, label, n) => html`<a href=${base + (view ? '/' + view : '')} aria-current=${at === view ? 'page' : undefined}>${label}${n ? html`<span>${num(n)}</span>` : null}</a>`;
  const strip = useRef();
  useEffect(() => { const el = strip.current.querySelector('[aria-current]'); if (el && strip.current.scrollWidth > strip.current.clientWidth) strip.current.scrollLeft = el.offsetLeft - 60; }, [at]);
  return html`<div class="tabs"><p class="what"><span class="clip" title=${scan.source.path || scan.source.name}>${scan.source.name}</span><small>${cap(when(scan.at, { short: true }))}</small></p>
    <nav ref=${strip} aria-label="This scan">${tab('', 'Result')}${scan.problems || scan.moved ? tab('fixes', 'Fixes', todo) : null}${tab('links', 'All links', scan.unique)}${tab('documents', 'Documents', scan.documents)}${scan.made_total || scan.hand ? tab('files', 'Corrected files') : null}</nav></div>`;
}

/* ---------------------------------------------------------------- the result, said in a sentence */

export function statement(d) {
  const docs = many(d.documents - d.unread, 'document'), unk = d.groups.unknown;
  const missed = d.unread ? ` ${cap(wmany(d.unread, 'document'))} could not be read.` : '';
  if (d.error) return { h: 'The scan stopped early.', p: d.error, bad: true };
  if (!d.documents) return { h: 'No documents here.', p: 'LinkGuard reads PDF, Word, PowerPoint, Excel, HTML and Markdown files. None were found in this folder or the folders inside it.', none: true };
  if (!d.unique) return { h: 'No links to check.', p: d.unread === d.documents ? `${cap(wmany(d.unread, 'document'))} found, but ${d.unread === 1 ? 'it' : 'none'} could${d.unread === 1 ? ' not' : ''} be read.` : `${cap(docs)} read, and ${d.documents - d.unread === 1 ? 'it has no link in it' : 'none of them has a link in it'}.${missed}`, none: true };
  const h = headline(d);
  if (d.open) return { h, bad: true, p: d.fixed || d.hand ? sofar(d) : `In ${d.touched < d.documents - d.unread ? `${num(d.touched)} of ${docs}` : d.touched === 1 ? 'one document' : d.touched === 2 ? 'both documents' : `all ${docs}`}, scanned ${when(d.at)}.${missed}` };
  if (d.problems) return { h, p: d.fixed ? `The corrected copies are ready.${d.hand ? ` ${sofar({ hand: d.hand })}` : ''} Your own files stay as they are until you say so.` : 'These addresses are printed as plain text, which LinkGuard does not rewrite. The list shows each place and its new address.' };
  return { h, p: `${cap(docs)} checked.${missed}${unk ? ` ${cap(wmany(unk, 'link'))} can’t be checked automatically, usually because the page needs a login.` : ''}` };
}
/** The big sentence, for one scan or for several added up. */
export function headline(d) {
  if (d.open) return `${many(d.open, 'link')} ${d.fixed || d.hand ? 'left to fix' : d.open === 1 ? 'needs fixing' : 'need fixing'}.`;
  if (d.problems) return d.fixed ? d.fixed === d.problems && d.fixed > 1 ? `All ${num(d.fixed)} broken links are fixed.` : `${many(d.fixed, 'link')} fixed.` : `${many(d.hand, 'place')} to change by hand.`;
  return !d.unique ? 'No links to check.' : d.unknown || d.groups && d.groups.unknown ? 'No broken links.' : d.unique === 1 ? 'The only link works.' : `All ${num(d.unique)} links work.`;
}
/** The label of the button that opens the review. */
export const goThrough = (d, s) => !(d.safe || d.look || d.moved) ? 'Go through them' : s.can.approve ? 'Review the fixes' : 'See the fixes';
export const sofar = d => cap([d.fixed ? `${wmany(d.fixed, 'link')} ${d.fixed === 1 ? 'is' : 'are'} fixed` : '', d.hand ? `${wmany(d.hand, 'place')} can only be changed by hand` : ''].filter(Boolean).join(', and ')) + '.';

export function Changed({ since, id, max = 6 }) {
  if (!since) return null;
  const rest = since.new - Math.min(max, since.links.length), last = when(since.at).replace(' at ', ', ');
  return html`<div class="changed wide"><div class="block-head"><h2>${since.new ? `Broke since ${last}` : `Nothing new since ${last}`}</h2></div>
    ${since.new ? html`<ul>${since.links.slice(0, max).map(l => html`<li key=${l.key}><a href=${`#/scan/${l.run_id || id}/fixes?link=${encodeURIComponent(l.key)}`}><span class="sign"><${Glyph} kind=${l.state === 'fixed' ? 'fixed' : l.group}/></span><span class="min"><b class="clip">${linkName(l)}</b><small class="clip">${l.state === 'fixed' ? 'Fixed. ' : l.state ? 'To change by hand. ' : ''}${l.doc}${l.docs > 1 ? `, and ${l.docs - 1} more` : ''}</small></span></a></li>`)}</ul>` : null}
    ${rest > 0 ? html`<a class="quiet" href=${`#/scan/${id}/links?show=new`}>${many(rest, 'more', 'more')}</a>` : null}
    ${since.back || since.gone ? html`<p class="soft small">${[since.back ? `${cap(wmany(since.back, 'link'))} ${since.back === 1 ? 'works' : 'work'} again` : '', since.gone ? since.back ? `${word(since.gone)} ${since.gone === 1 ? 'is' : 'are'} no longer in the documents` : `${Word(since.gone)} that ${since.gone === 1 ? 'was broken then is' : 'were broken then are'} no longer in the documents` : ''].filter(Boolean).join(', ')}.</p>` : null}</div>`;
}

/** What is waiting for a decision, each row a way into that part of the review (or only the numbers, for several scans added up). */
export function Waiting({ scan }) {
  const rows = [['safe', scan.safe, 'certain fix, ready to approve', 'certain fixes, ready to approve'], ['look', scan.look, 'suggestion to check', 'suggestions to check'],
    ['nothing', scan.nothing, 'with no replacement found', 'with no replacement found'], ['hand', scan.hand, 'place to change by hand', 'places to change by hand'], ['moved', scan.moved, 'that works but has moved', 'that work but have moved']].filter(r => r[1]);
  if (!rows.length) return null;
  return html`<ul class="waiting">${rows.map(([k, n, one, more]) => { const says = html`<b>${num(n)}</b><span>${n === 1 ? one : more}</span>`;
    return html`<li key=${k}>${scan.id ? html`<a href=${`#/scan/${scan.id}/${k === 'hand' ? 'files' : 'fixes'}?part=${k}`}>${says}<${Icon} name="next" size=${18}/></a>` : html`<div>${says}</div>`}</li>`; })}</ul>`;
}

function Result({ scan, watched }) {
  const s = useSession(), say = statement(scan), base = '#/scan/' + scan.id;
  const made = useLoad(scan.made_total ? `scan/${scan.id}/changes?limit=6` : null);
  const [again, setAgain] = useState(false);
  useEffect(() => { document.title = say.h.replace(/\.$/, '') + ' – LinkGuard'; }, [say.h]);
  useEffect(() => { if (watched) return landOnPage(); }, []);
  const rescan = async () => {
    setAgain(true);
    const src = scan.source;
    try {
      const r = await api('run', { body: src.type === 'demo' ? { mode: 'demo' } : src.connection_id ? { mode: 'connection', connection_id: src.connection_id, private: scan.private } : { mode: 'live', folder: src.path, private: scan.private } });
      location.hash = '/scan/' + r.run_id;
    } catch (e) { setAgain(false); alert_(e.message); }
  };
  const [oops, alert_] = useState('');
  const canAgain = s.can.scan && scan.source.type !== 'upload';
  return html`<div class=${(say.bad ? 'blush' : 'sky') + (watched ? ' turn' : '')}><${Top} at="scans" ground=""><${Tabs} scan=${scan} at=""/><//>
    <main id="main" class="page hero"><div class="split"><div><h1>${say.h}</h1>
        <p class="lead">${say.p}</p>
        <div class="acts">${scan.open || scan.moved ? html`<a class="btn main big" href=${base + '/fixes'}>${goThrough(scan, s)}</a>` : scan.made_total || scan.hand ? html`<a class="btn main big" href=${base + '/files'}>See the corrected files</a>` : null}
          ${canAgain ? html`<button class="quiet" disabled=${again} onClick=${rescan}>${again ? 'Starting…' : 'Scan again'}</button>` : null}</div>
        ${oops ? html`<p role="alert" class="lead">${oops}</p>` : null}</div>
      <aside><${Waiting} scan=${scan}/></aside></div>
      ${scan.unique ? html`<${HealthLine} counts=${states(scan)} draw=${!watched} quietly=${watched} href=${k => `${base}/links?show=${k}`}/>` : null}</main></div>
    <div class="page">
      ${scan.since ? html`<section class="block"><${Changed} since=${scan.since} id=${scan.id}/></section>` : null}
      ${scan.offline ? html`<section class="block"><div class="note"><${Glyph} kind="unknown"/><p>${cap(wmany(scan.offline, 'link'))} could not be checked because the internet connection dropped. ${scan.offline === 1 ? 'It was' : 'They were'} not marked as broken. Scan again to check ${scan.offline === 1 ? 'it' : 'them'}.</p></div></section>` : null}
      ${scan.worst.length ? html`<section class="block"><div class="block-head"><h2>${scan.documents === 1 ? 'The document' : 'Documents to look at first'}</h2>${scan.documents > scan.worst.length ? html`<a class="quiet" href=${base + '/documents'}>All ${num(scan.documents)} documents</a>` : null}</div><${DocRows} rows=${scan.worst} id=${scan.id}/></section>` : null}
      ${scan.unread ? html`<section class="block"><div class="block-head"><h2>${many(scan.unread, 'document')} not read</h2>${scan.unread > scan.unread_docs.length ? html`<a class="quiet" href=${base + '/documents?show=unread'}>All ${num(scan.unread)}</a>` : null}</div><${Unread} rows=${scan.unread_docs}/></section>` : null}
      ${made.data && made.data.made.total ? html`<section class="block"><div class="block-head"><h2>Fixes made</h2>${made.data.made.total > 6 ? html`<a class="quiet" href=${base + '/files'}>All ${num(made.data.made.total)}</a>` : null}</div><${Ledger} rows=${made.data.made.rows} models=${scan.models}/></section>` : null}
      <section class="block facts"><h2>About this scan</h2><${Facts} scan=${scan}/></section></div>`;
}

function Facts({ scan }) {
  const s = useSession(), m = scan.models;
  const rows = [['Scanned', cap(when(scan.at)) + (scan.started_by && scan.started_by.name ? `, by ${scan.started_by.kind === 'schedule' ? `the schedule “${scan.started_by.name}”` : scan.started_by.name}` : '')],
    [scan.source.connection_id ? 'Library' : 'Folder', scan.source.path || scan.source.name], ['Read', `${many(scan.documents - scan.unread, 'document')} with ${many(scan.links, 'link')}, ${num(scan.unique)} different`], scan.seconds != null ? ['Took', took(scan.seconds)] : null,
    ['Checked by', m.verifier && m.retriever ? 'The rules, the match model and the search model' : m.verifier ? 'The rules and the match model' : m.retriever ? 'The rules and the search model' : 'The rules only. The trained models were not running.'],
    ['Sent outside', scan.source.type === 'demo' ? 'Nothing. The sample website is part of LinkGuard.' : scan.private ? 'Nothing. This was a private scan.' : 'Only the addresses of public pages, to open them and to look for saved copies on archive.org'],
    scan.reports.length ? ['Reports', html`<span class="reports">${scan.reports.map(r => html`<a href=${withKey(`/api/download/${scan.id}/${r}`)} download>${REPORT[r]}</a>`)}</span>`] : null].filter(Boolean);
  return html`<dl class="facts-list">${rows.map(([k, v]) => html`<div><dt>${k}</dt><dd class="addr">${v}</dd></div>`)}</dl>`;
}
export const REPORT = { 'link_report.xlsx': 'Excel report', 'all_links.csv': 'All links (CSV)', 'change_log.csv': 'Change log (CSV)', 'replace_log.csv': 'Log of changed originals (CSV)' };

/* ---------------------------------------------------------------- live */

const start = () => ({ stage: 'extract', docs: 0, links: 0, unique: 0, done: 0, doneAll: 0, counts: {}, pieces: [], feed: [], fixed: 0, toFix: 0, words: {}, sorted: false, plain: undefined, note: '', error: '', sync: null });

function Live({ id, source, onDone }) {
  const [v, set] = useState(start);
  const box = useRef(null);
  useEffect(() => {
    let s = start(), queue = [], timer = 0, frame = 0, over = false, closed = false;
    const paint = () => { if (!frame) frame = requestAnimationFrame(() => { frame = 0; if (!closed) set({ ...s }); }); };
    const show = r => {
      s.counts = { ...s.counts, [r.group]: (s.counts[r.group] || 0) + 1 };
      s.done++;
      if (s.unique <= EACH) s.pieces = [...s.pieces, { kind: r.group, key: r.key }];
      s.feed = [{ key: r.key, kind: r.group, name: s.words[r.key] || shortUrl(r.url), says: short(r) }, ...s.feed].slice(0, 5);
    };
    // A small scan is over in a blink. Showing its links a few at a time lets people see what happened; big ones are not held back.
    const pump = () => {
      timer = 0;
      if (closed) return;
      const n = s.unique > EACH ? queue.length : queue.length > 24 ? 2 : 1;
      queue.splice(0, n).forEach(show);
      paint();
      if (queue.length) timer = setTimeout(pump, 95); else if (over) finish();
    };
    const finish = () => { s.sorted = true; s.stage = 'end'; paint(); setTimeout(() => { if (!closed) onDone(); }, s.error ? 0 : 1250); };
    const on = {
      stage: d => {
        if (d.stage === 'sync') { s.stage = d.status === 'done' ? 'extract' : 'sync'; return; }
        if (d.stage === 'extract' && d.status === 'done') { s.docs = d.documents; s.links = d.links; s.unique = d.unique; }
        if (d.stage === 'detect' && d.status === 'running') s.stage = 'detect';
        if (d.stage === 'detect' && d.status === 'done' && s.plain !== undefined) { s.counts = d.groups; s.done = s.unique; s.plain = undefined; }
        if (d.stage === 'replace' && d.status === 'running') { s.toFix = d.count; s.next = 'replace'; }
      },
      document: () => { s.docs++; },
      link: d => { s.links++; if (d.anchor_text && !/^https?:/i.test(d.anchor_text)) s.words[d.key] = d.anchor_text; },
      checked: d => { queue.push(d); if (!timer) pump(); },
      progress: d => { if (d.stage === 'sync') s.sync = d; else if (d.stage === 'extract') s.docs = d.done; else if (d.stage === 'detect') { s.done = d.done; s.unique = d.total; s.plain = d.done / d.total; } else if (d.stage === 'replace') s.fixed = d.done; },
      network: d => { s.note = d.message; }, error: d => { s.error = d.message; },
      done: () => { over = true; if (!timer) finish(); },
    };
    let es, seen = 0, tries = 0, again = 0;
    const listen = () => {
      es = new EventSource(withKey(`/api/events/${id}?since=${seen}`));
      es.onmessage = m => { const e = JSON.parse(m.data); seen++; tries = 0; s.lost = false; if (on[e.kind]) on[e.kind](e.data); if (e.kind === 'done') es.close(); paint(); };
      es.onerror = () => { es.close(); if (over || closed) return; if (++tries > 1) { s.lost = true; paint(); } again = setTimeout(resume, Math.min(6000, 600 * tries)); };
    };
    // The connection dropped. Ask how the scan is doing, then go on listening where it stopped.
    const resume = async () => {
      try { if (!(await api('scan/' + id)).running) { if (!closed) onDone(); return; } } catch (e) { if (e.status === 404) { if (!closed) onDone(); return; } }
      if (!closed) listen();
    };
    listen();
    return () => { closed = true; clearTimeout(timer); clearTimeout(again); cancelAnimationFrame(frame); es.close(); };
  }, [id]);

  const checking = v.unique > 0 && v.done < v.unique, bad = (v.counts.broken || 0) + (v.counts.wrong || 0);
  const looking = !checking && v.unique > 0 && v.stage !== 'end' && v.toFix > 0;
  const h = v.stage === 'sync' ? 'Fetching the documents.' : !v.unique ? 'Reading the documents.' : checking ? `Checking ${many(v.unique, 'link')}.` : v.stage === 'end' ? 'Done.' : 'Looking for replacements.';
  const p = v.stage === 'sync' ? (v.sync && v.sync.total ? `${num(v.sync.done)} of ${num(v.sync.total)} files from ${source.name}` : `Looking at what changed in ${source.name}`)
    : !v.unique ? (v.docs ? `${many(v.docs, 'document')} so far${v.links ? `, ${many(v.links, 'link')}` : ''}` : source.path || source.name)
    : checking ? `${num(v.done)} of ${num(v.unique)} opened${bad ? `, ${num(bad)} with a problem so far` : ''}.` : looking ? `${num(v.fixed)} of ${num(v.toFix)} looked up. Each one is compared with a saved copy of the original page.` : `${many(v.docs, 'document')}, ${many(v.unique, 'link')}.`;
  useEffect(() => { document.title = (checking ? `${Math.round(v.done / v.unique * 100)}% ` : '') + h.replace(/\.$/, '') + ' – LinkGuard'; }, [h, v.done]);
  return html`<div class="sky full"><${Top} at="scans" ground=""><nav class="tabs"><div class="what"><span class="clip">${source.name}</span></div></nav><//>
    <main id="main" class="page hero live"><div class="split"><div><h1 aria-live="polite">${h}</h1><p class="lead">${p}</p>
        ${v.lost || v.note ? html`<p class="lead" role="status">${v.lost ? 'LinkGuard is not answering. Trying again…' : v.note}</p>` : null}</div>
      <aside><ul class="feed" aria-label="Checked just now">${v.feed.map(f => html`<li key=${f.key}><span class="sign"><${Glyph} kind=${f.kind}/></span><span class="min"><b class="clip">${f.name}</b><small class="clip">${f.says}</small></span></li>`)}</ul></aside></div>
      <div class="health"><${LiveLine} pieces=${v.pieces} counts=${v.counts} total=${v.unique} plain=${v.plain} sorted=${v.sorted}/>
        <div class="labels"></div></div></main></div>`;
}
