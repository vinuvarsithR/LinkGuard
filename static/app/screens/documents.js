// The documents of one scan, those with the most to fix first.
import { html, useState, useEffect, useLoad, query, num, many, cut } from '../lib.js';
import { Icon, Trouble, Wait, Btn } from '../ui.js';
import { Left, MiniLine, states } from '../line.js';
import { Top } from '../main.js';
import { Tabs } from './scan.js';

const STATUS = { corrupt: 'Could not be read. The file may be damaged.', encrypted: 'Protected with a password, so it was not read.', needs_ocr: 'Scanned pages without text, so links printed on them were not found.', locked: 'Open in another program, so it was not read.' };
const split = p => { const i = p.lastIndexOf('/'); return [p.slice(i + 1), i > 0 ? p.slice(0, i) : '']; };

export function DocRows({ rows, id }) {
  const most = Math.max(...rows.map(r => r.links), 1);
  return html`<ul class="rows docs">${rows.map(r => {
    const [name, dir] = split(r.doc);
    return html`<li key=${r.doc}><a href=${`#/scan/${r.run_id || id}/links${query({ doc: r.doc })}`}><span class="min"><b class="addr">${cut(name)}</b><small class="addr">${r.error ? STATUS[r.error] || r.error : [r.library, dir].filter(Boolean).join(' / ') || r.title || ''}</small></span>
      <span class="wide-only">${r.links ? html`<${MiniLine} counts=${states(r)} w=${340} sw=${7} scale=${Math.max(.24, Math.sqrt(r.links / most))}/>` : null}</span>
      <span class="r count">${r.error ? '' : html`<${Left} d=${r} links=${r.links}/>`}</span><${Icon} name="next" size=${18}/></a></li>`;
  })}</ul>`;
}

export function Documents({ scan, query: q }) {
  const [find, setFind] = useState(q.q || ''), [typed, setTyped] = useState(find), [size, setSize] = useState(60);
  useEffect(() => { document.title = 'Documents – LinkGuard'; }, []);
  useEffect(() => { const t = setTimeout(() => { setFind(typed); setSize(60); }, 220); return () => clearTimeout(t); }, [typed]);
  const { data, error, loading, reload } = useLoad(`scan/${scan.id}/documents${query({ q: find, limit: size })}`);
  return html`<${Top} at="scans"><${Tabs} scan=${scan} at="documents"/><//><main id="main" class="page work"><div class="tools"><h1 class="h1-work">Documents</h1>
      <label class="find"><${Icon} name="search" size=${20}/><span class="vh">Find a document</span><input class="box" type="search" placeholder="Find a document" value=${typed} onInput=${e => setTyped(e.target.value)}/></label></div>
    ${error ? html`<${Trouble} error=${error} retry=${reload}/>` : !data ? html`<${Wait}/>` : !data.rows.length ? html`<p class="lead" style="padding:30px 0">No document matches “${find}”.</p>`
      : html`<div class=${loading ? 'dim' : ''}><${DocRows} rows=${data.rows} id=${scan.id}/></div>${data.total > data.rows.length ? html`<div class="more"><${Btn} kind="edge" onClick=${() => setSize(size + 200)}>Show more<//><span class="soft">${num(data.rows.length)} of ${num(data.total)}</span></div>` : null}`}</main>`;
}
