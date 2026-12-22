// Every link of a scan, to search and sort through. Opening one shows it on the review page.
import { html, useState, useEffect, useLoad, query as qs, go, num, cut, linkName, shortUrl, many, date } from '../lib.js';
import { Btn, Icon, Trouble, Wait } from '../ui.js';
import { Glyph } from '../line.js';
import { Top } from '../main.js';
import { Tabs } from './scan.js';
import { short } from '../says.js';

const SHOW = [['', 'All', 'all'], ['new', 'Newly broken', 'new'], ['broken', 'Broken', 'broken'], ['wrong', 'Wrong page', 'wrong'], ['unknown', 'Can’t be checked', 'unknown'], ['ok', 'Works', 'ok'], ['fixed', 'Fixed', 'fixed']];

export function Links({ scan, query }) {
  const show = query.show || '', doc = query.doc || '';
  const [typed, setTyped] = useState(query.q || ''), [find, setFind] = useState(typed), [size, setSize] = useState(80);
  useEffect(() => { document.title = 'All links – LinkGuard'; }, []);
  useEffect(() => { const t = setTimeout(() => { setFind(typed); setSize(80); }, 220); return () => clearTimeout(t); }, [typed]);
  useEffect(() => { setSize(80); }, [show, doc]);
  const { data, error, loading, reload } = useLoad(`scan/${scan.id}/links${qs({ show, doc, q: find, limit: size })}`);
  const to = o => '#/scan/' + scan.id + '/links' + qs({ show, doc, ...o });
  const c = data ? data.counts : {};
  return html`<${Top} at="scans"><${Tabs} scan=${scan} at="links"/><//><main id="main" class="page work"><div class="tools"><h1 class="h1-work">${doc ? 'Links in one document' : 'All links'}</h1>
      <label class="find"><${Icon} name="search" size=${20}/><span class="vh">Find a link, address or document</span><input class="box" type="search" placeholder="Find a link or document" value=${typed} onInput=${e => setTyped(e.target.value)}/></label></div>
    ${doc ? html`<p class="in-doc"><b class="addr">${doc}</b> <a class="quiet" href=${to({ doc: '' })}>Show all documents</a></p>` : null}
    <nav class="sieve" aria-label="Show">${SHOW.filter(([k, , n]) => k === show || k === '' || c[n]).map(([k, label, n]) => html`<a key=${k} href=${to({ show: k })} aria-current=${k === show ? 'true' : undefined}>${k && k !== 'new' ? html`<${Glyph} kind=${k} w=${26} sw=${4}/>` : null}${label} <span>${num(c[n])}</span></a>`)}</nav>
    ${error ? html`<${Trouble} error=${error} retry=${reload}/>` : !data ? html`<${Wait}/>` : !data.rows.length ? html`<p class="lead" style="padding:36px 0">${find ? `Nothing here matches “${find}”.` : 'No links in this group.'}</p>`
      : html`<ul class=${'rows links' + (loading ? ' dim' : '')}>${data.rows.map(r => {
          const problem = r.group === 'broken' || r.group === 'wrong' || r.label === 'REDIRECT_OK';
          const body = html`<span class="sign"><${Glyph} kind=${r.state === 'fixed' ? 'fixed' : r.group}/></span>
            <span class="min"><b class="clip">${linkName(r)}</b><small class=${'addr' + (r.text ? ' url' : '')}>${r.text ? cut(shortUrl(r.url)) : r.doc}</small></span>
            <span class="min says"><span>${r.state === 'fixed' ? 'Fixed' : short(r)}</span><small>${r.new ? 'new since the last scan' : r.since && r.state !== 'fixed' ? 'since ' + date(r.since) : ''}</small></span>
            <span class="soft r wide-only">${r.docs > 1 ? many(r.docs, 'document') : r.text ? r.doc.split('/').pop() : ''}</span>`;
          return html`<li key=${r.key}>${problem ? html`<a href=${`#/scan/${scan.id}/fixes?link=${encodeURIComponent(r.key)}`}>${body}<${Icon} name="next" size=${18}/></a>` : html`<div>${body}${/^https?:/i.test(r.url) ? html`<a class="icon-btn" href=${r.url} target="_blank" rel="noopener noreferrer" aria-label="Open this page"><${Icon} name="out" size=${18}/></a>` : html`<span></span>`}</div>`}</li>`;
        })}</ul>
        ${data.total > data.rows.length ? html`<div class="more"><${Btn} kind="edge" onClick=${() => setSize(size + 200)}>Show more<//><span class="soft">${num(data.rows.length)} of ${num(data.total)}</span></div>` : null}`}</main>`;
}
