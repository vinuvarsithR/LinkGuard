// After approving: the corrected copies, putting them into the originals (and taking that back), and what is left to do by hand.
import { html, useState, useEffect, useRef, api, withKey, useLoad, useSession, cut, num, many, wmany, cap, when, nameUrl, shortUrl } from '../lib.js';
import { Btn, Confirm, Copy, Icon, Oops, Trouble, Wait } from '../ui.js';
import { HealthLine, Glyph, states } from '../line.js';
import { Top } from '../main.js';
import { Tabs, REPORT, sofar } from './scan.js';
import { Ledger } from './ledger.js';
import { healing, forget } from './review.js';

const STATE = { ready: 'Corrected copy ready', replaced: 'In the original', update: 'In the original, with newer fixes waiting', changed: 'Edited since the scan, so left alone', missing: 'The original is no longer there', no_fixed_copy: 'Nothing LinkGuard can rewrite', error: 'Could not be looked at' };
// Files of a connected library lie here under a local name. People know them by their path in the library, and Google's own formats have no copy to download.
const title = f => 'web_url' in f ? f.original_path : f.file;
const native = f => 'web_url' in f && !f.original_path.toLowerCase().endsWith(f.file.slice(f.file.lastIndexOf('.')).toLowerCase());
const byDoc = rows => { const m = new Map(); for (const r of rows) m.has(r.doc) ? m.get(r.doc).push(r) : m.set(r.doc, [r]); return [...m]; };
const enc = p => p.split('/').map(encodeURIComponent).join('/');

export function Files({ scan, query }) {
  const s = useSession(), files = useLoad('originals/' + scan.id), log = useLoad(`scan/${scan.id}/changes?limit=1000`), list = useRef();
  const [busy, setBusy] = useState(''), [oops, setOops] = useState(''), [ask, setAsk] = useState(null), [size, setSize] = useState(40), [off, setOff] = useState('');
  const [was] = useState(() => { const w = healing[scan.id]; delete healing[scan.id]; return w; });
  useEffect(() => { document.title = 'Corrected files – LinkGuard'; forget(); }, []);
  useEffect(() => { if (query.part === 'hand' && list.current) list.current.scrollIntoView(); }, [!!files.data, !!log.data]);

  const act = async (what, list, force) => {
    setBusy(what + (list ? list[0] : '')); setOops('');
    try {
      const r = await api(`originals/${scan.id}/${what}`, { body: { ...(list ? { files: list } : {}), reviewer: s.login_required ? undefined : s.reviewer || 'reviewer', ...(force ? { force: true } : {}) } });
      files.setData(() => ({ files: r.files }));
      const bad = r.results.filter(x => /^(failed|skipped)/.test(x.status));
      if (bad.length) setOops(bad.length === 1 ? `${bad[0].file}: ${bad[0].status.replace(/^(failed|skipped): /, '')}` : `${many(bad.length, 'file')} could not be changed. ${bad[0].file}: ${bad[0].status.replace(/^(failed|skipped): /, '')}`);
    } catch (e) { if (e.status === 403) setOff(e.message); else setOops(e.message); }
    setBusy('');
  };

  const top = html`<${Top} at="scans" ground=""><${Tabs} scan=${scan} at="files"/><//>`;
  if (log.error) return html`<div class="white">${top}<main class="page work"><${Trouble} error=${log.error} retry=${() => { files.reload(); log.reload(); }}/></main></div>`;
  if ((!files.data && !files.error) || !log.data) return html`<div class="sky full">${top}</div>`;

  const lost = files.error && !files.data, library = !!scan.source.connection_id;       // lost: the library does not answer, but what was done is known
  const copies = (lost ? [] : files.data.files).filter(f => f.status !== 'no_fixed_copy' && f.status !== 'by_hand'), ready = copies.filter(f => f.status === 'ready' || f.status === 'update'), put = copies.filter(f => f.status === 'replaced' || f.status === 'update');
  const { made, byhand: hand } = log.data;
  if (!made.total && !hand.total) return html`<div class="sky full">${top}<main id="main" class="page hero"><h1>Nothing approved yet.</h1><p class="lead">When you approve fixes, the corrected copies of your documents appear here.</p><div class="acts"><a class="btn main big" href=${`#/scan/${scan.id}/fixes`}>Review the fixes</a></div></main></div>`;

  const inPlace = copies.length > 0 && !ready.length && put.length > 0, done = copies.filter(f => f.status === 'replaced'), byhand = hand.total ? ` ${sofar({ hand: hand.total })}` : '';
  const moved = made.total - scan.fixed;                                                 // worked before, and now have their new address
  const h = scan.fixed ? `${many(scan.fixed, 'link')} fixed.` : made.total ? `${many(made.total, 'link')} brought up to date.` : `${many(hand.total, 'place')} to change by hand.`;
  const p = lost ? `${lost.message} What was fixed so far is listed below.` : !made.total ? 'These addresses are printed as plain text, which LinkGuard does not rewrite. Each place is listed below with its new address.'
    : inPlace ? `The fixes are in ${put.length === 1 ? 'the original' : `all ${num(put.length)} originals`}. ${copies.some(native) ? 'You can still take them back out.' : `An untouched copy of ${put.length === 1 ? 'it' : 'each one'} is kept, so you can still go back.`}${byhand}`
    : done.length ? `${num(done.length)} of ${num(copies.length)} originals ${done.length === 1 ? 'has' : 'have'} the fixes.${byhand}`
    : put.length ? `The earlier fixes are in the original${copies.length === 1 ? '' : 's'}. Newer ones are ready to go in.${byhand}`
    : copies.every(native) ? `${cap(wmany(copies.length, 'document'))} in ${scan.source.name} ${copies.length === 1 ? 'is' : 'are'} ready to be fixed in place.${byhand}`
    : `${cap(wmany(copies.length, 'corrected copy', 'corrected copies'))} ${copies.length === 1 ? 'is' : 'are'} ready.${byhand} ${library ? `The documents in ${scan.source.name} have` : 'Your own files have'} not been touched.`;
  const may = s.can.approve && !off;

  return html`<div class="sky">${top}<main id="main" class="page hero"><div class="split low"><div><h1>${h}</h1><p class="lead">${scan.fixed && moved > 0 && !lost ? `${cap(wmany(moved, 'more link'))} had moved and now ${moved === 1 ? 'has its new address' : 'have their new addresses'}. ` : ''}${p}</p>
      <div class="acts">${may && ready.length ? html`<${Btn} kind="main big" busy=${busy === 'replace'} disabled=${!!busy} onClick=${() => act('replace')}>${ready.length === 1 ? done.length ? 'Put the fixes into the last one' : 'Put the fixes into the original' : `Put the fixes into ${num(ready.length)} originals`}<//>` : null}
        ${copies.some(f => !native(f)) ? html`<a class=${may && ready.length ? 'quiet' : 'btn edge big'} href=${withKey(`/api/scan/${scan.id}/copies.zip`)} download>Download the corrected copies</a>` : null}
        ${lost ? html`<button class="quiet" onClick=${files.reload}>Try again</button>` : null}
        ${may && inPlace ? html`<button class="quiet" disabled=${!!busy} onClick=${() => setAsk({ all: true })}>Undo, bring the old files back</button>` : null}</div>
      ${off ? html`<p class="lead" style="margin-top:18px">${off}</p>` : null}<${Oops}>${oops}<//></div>
      <aside>${scan.open || scan.moved ? html`<div class="note"><p>${scan.open ? `${cap(wmany(scan.open, 'link'))} still ${scan.open === 1 ? 'needs' : 'need'} a decision.` : `${cap(wmany(scan.moved, 'link'))} ${scan.moved === 1 ? 'has' : 'have'} moved and can be updated too.`} <a href=${`#/scan/${scan.id}/fixes`}>${s.can.approve ? 'Go on reviewing' : 'See them'}</a></p></div>` : null}</aside></div>
      <${HealthLine} counts=${states(scan)} was=${was} href=${k => `#/scan/${scan.id}/links?show=${k}`}/></main></div>
    <div class="page">
      ${copies.length ? html`<section class="block"><h2>Documents</h2><ul class="rows files">${copies.slice(0, size).map(f => html`<li key=${f.file}><span class="sign"><${Glyph} kind=${['changed', 'missing', 'error'].includes(f.status) ? 'unknown' : 'fixed'}/></span>
        <span class="min grow"><b class="addr">${f.web_url ? html`<a href=${f.web_url} target="_blank" rel="noopener noreferrer">${cut(title(f))}</a>` : cut(title(f))}</b><small>${f.why || (f.status === 'ready' && native(f) ? 'Ready to go into the live document' : STATE[f.status]) || f.status}${f.status === 'replaced' && f.replaced_at ? `, ${when(f.replaced_at)}${f.replaced_by ? ` by ${f.replaced_by}` : ''}` : `, ${many(f.changes, 'fix', 'fixes')}`}</small></span>
        ${native(f) || f.status === 'error' ? null : html`<a class="quiet" href=${withKey(`/api/download/${scan.id}/${enc(f.fixed_copy)}`)} download><${Icon} name="down" size=${18}/>Copy</a>`}
        ${may && (f.status === 'ready' || f.status === 'update') ? html`<${Btn} kind="edge slim" busy=${busy === 'replace' + f.file} disabled=${!!busy} onClick=${() => act('replace', [f.file])}>Put into original<//>` : may && f.status === 'replaced' ? html`<${Btn} kind="edge slim" busy=${busy === 'undo' + f.file} disabled=${!!busy} onClick=${() => act('undo', [f.file])}><${Icon} name="undo" size=${18}/>Undo<//>`
          : may && f.status === 'changed' && f.replaced_at && !f.undone_at ? html`<button class="quiet danger" onClick=${() => setAsk({ file: f.file })}>Undo anyway</button>` : null}</li>`)}</ul>
        ${copies.length > size ? html`<div class="more"><${Btn} kind="edge" onClick=${() => setSize(size + 200)}>Show more<//><span class="soft">${num(size)} of ${num(copies.length)}</span></div>` : null}</section>` : null}
      ${hand.total ? html`<section class="block" ref=${list}><h2>To change by hand</h2><p class="soft" style="margin:8px 0 18px;max-width:44em">${hand.rows.some(r => r.why) ? 'LinkGuard could not write these new addresses into the documents. The place and the reason stand next to each one.' : 'These addresses are printed as plain text in PDF or Office files. Rewriting printed text would break the layout, so LinkGuard leaves that to you.'}</p>
        ${byDoc(hand.rows).map(([doc, rows]) => html`<div class="hand" key=${doc}><h3 class="addr">${rows[0].web_url ? html`<a href=${rows[0].web_url} target="_blank" rel="noopener noreferrer">${cut(doc)}</a>` : cut(doc)}</h3><ul class="rows">${rows.map((r, i) => html`<li key=${i}><span class="soft">${[r.location, r.why].filter(Boolean).join(', ')}</span><span class="min"><span class="addr url soft">${cut(shortUrl(r.old))}</span><span class="addr url">${cut(r.new)}</span></span><${Copy} text=${r.new} label="Copy"/></li>`)}</ul></div>`)}
        ${hand.total > hand.rows.length ? html`<p class="soft">The first ${num(hand.rows.length)} of ${num(hand.total)}. The change log has all of them.</p>` : null}</section>` : null}
      ${made.total ? html`<section class="block"><h2>Who backed each fix</h2><div style="height:14px"></div><${Ledger} rows=${made.rows} models=${scan.models}/></section>` : null}
      <section class="block"><h2>Reports</h2><p class="reports" style="margin-top:12px">${scan.reports.map(r => html`<a class="quiet" href=${withKey(`/api/download/${scan.id}/${r}`)} download><${Icon} name="down" size=${18}/>${REPORT[r]}</a>`)}</p></section></div>
    ${ask ? html`<${Confirm} title=${ask.all ? 'Bring the old files back?' : 'Undo although it was edited?'} yes=${ask.all ? 'Bring them back' : 'Undo anyway'} onClose=${() => setAsk(null)} onYes=${() => act('undo', ask.all ? null : [ask.file], !ask.all)}
      text=${ask.all ? `${cap(many(put.length, 'original'))} will be put back exactly as before the fixes. The corrected copies stay here, so you can put the fixes in again.` : `Someone changed ${ask.file} after LinkGuard fixed it. Undoing brings the old file back. The edited version is saved in the scan’s folder first, so nothing is lost.`}/>` : null}`;
}
