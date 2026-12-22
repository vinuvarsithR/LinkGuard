// Home: how all the folders are doing, what broke since last time, and the fixes made so far.
import { html, useEffect, useLoad, useSession, num, word, many, wmany, cap, when, day, linkName } from '../lib.js';
import { Icon, Trouble, Wait, WHO } from '../ui.js';
import { HealthLine, Left, MiniLine, Glyph, KINDS, states } from '../line.js';
import { Top } from '../main.js';
import { NewScan } from './newscan.js';
import { Waiting, goThrough, headline } from './scan.js';
import { DocRows } from './documents.js';
import { Staff } from './scans.js';
import { Ledger } from './ledger.js';

const TREND = 10;
const sum = (list, f) => list.reduce((s, x) => s + (f(x) || 0), 0);

export function Overview() {
  const s = useSession(), { data, error, reload } = useLoad('overview');
  const plans = useLoad(s.has.schedules ? 'schedules' : null);
  useEffect(() => { document.title = 'LinkGuard'; }, []);
  const busy = data && data.running.length;
  useEffect(() => { if (!busy) return; const t = setInterval(reload, 5000); return () => clearInterval(t); }, [busy]);
  if (error && !data) return html`<${Top} at="overview"/><main class="page" style="padding-top:10vh"><${Trouble} error=${error} retry=${reload}/></main>`;
  if (!data) return html`<${Top} at="overview"/>`;
  if (!data.scans && !busy) return html`<${NewScan} first/>`;

  const libs = [...data.libraries].sort((a, b) => b.latest.open - a.latest.open || b.latest.hand - a.latest.hand), last = libs.map(l => l.latest), one = libs.length === 1 && last[0];
  const all = Object.fromEntries(['open', 'hand', 'fixed', 'problems', 'unique', 'documents', 'safe', 'look', 'nothing', 'moved'].map(k => [k, sum(last, d => d[k])])), { open, unique: links } = all;
  const counts = last.map(states).reduce((a, c) => { for (const k of KINDS) a[k] = (a[k] || 0) + c[k]; return a; }, {});
  const fresh = sum(last, d => d.since && d.since.open), broken = libs.filter(l => l.latest.open);
  const h = libs.length ? headline({ ...all, unknown: counts.unknown }) : 'No folder scanned yet.';
  const where = one ? `${many(one.documents, 'document')} in ${one.source.type === 'demo' ? 'the samples' : one.source.name}, scanned ${when(one.at)}.` : `Across ${many(libs.length, 'folder')} with ${many(all.documents, 'document')}. Last scan ${last.length ? when(last.map(d => d.at).sort().pop()) : 'never'}.`;
  const target = one ? `#/scan/${one.id}` : broken.length ? `#/scan/${broken[0].latest.id}` : '#/scans';
  const news = data.new.slice(0, 4);

  return html`<div class=${open ? 'blush' : 'sky'}><${Top} at="overview" ground=""/>
    <main id="main" class="page hero home"><div class="split"><div><h1>${h}</h1><p class="lead">${where}</p>
        <div class="acts">${open ? html`<a class="btn main big" href=${broken.length === 1 ? `${target}/fixes` : '#folders'} onClick=${e => { if (broken.length > 1) { e.preventDefault(); document.getElementById('folders').scrollIntoView({ behavior: 'smooth' }); } }}>${goThrough(all, s)}</a>` : null}
          ${one ? html`<a class=${open ? 'quiet' : 'btn main big'} href=${target}>Open the last scan</a>` : null}</div></div>
      <aside>${fresh ? html`<div class="changed"><h3>${one ? `Broke since ${day(one.since.at)}` : 'Broke since the scan before'}</h3><ul>${news.map(l => html`<li key=${l.run_id + l.key}><a href=${`#/scan/${l.run_id}/fixes?link=${encodeURIComponent(l.key)}`}><span class="sign"><${Glyph} kind=${l.group}/></span><span class="min"><b class="clip">${linkName(l)}</b><small class="clip">${one ? '' : l.library + ', '}${l.doc}${l.docs > 1 ? `, and ${l.docs - 1} more` : ''}</small></span></a></li>`)}</ul>
          ${fresh > news.length ? html`<a class="quiet" href=${one ? `${target}/links?show=new` : '#/scans'}>${num(fresh - news.length)} more</a>` : null}</div>` : html`<${Waiting} scan=${one || all}/>`}</aside></div>
      ${links ? html`<${HealthLine} counts=${counts} href=${one ? k => `${target}/links?show=${k}` : null}/>` : null}</main></div>

    <div class="page">
      ${data.running.length ? html`<section class="block">${data.running.map(r => html`<a class="note running" href=${'#/scan/' + r.id}><span class="writing"><i></i><i></i><i></i></span><b>${r.source.name}</b><span class="soft">is being scanned now</span></a>`)}</section>` : null}
      ${libs.length > 1 ? html`<section class="block" id="folders"><h2>Folders</h2><ul class="rows libs">${libs.map(l => html`<${Library} key=${l.id} l=${l} plan=${(plans.data || []).find(p => p.last && p.last.run_id === l.latest.id)}/>`)}</ul></section>`
        : one ? html`<section class="block"><div class="block-head"><h2>Every scan, one line</h2>${libs[0].runs > TREND ? html`<a class="quiet" href="#/scans">All ${num(libs[0].runs)} scans</a>` : null}</div><${Trend} lib=${libs[0]}/></section>` : null}
      ${data.documents.length ? html`<section class="block"><h2>Documents to look at first</h2><div style="height:16px"></div><${DocRows} rows=${data.documents.slice(0, 5).map(d => one ? { ...d, library: '' } : d)}/></section>` : null}
      ${data.fixes.length ? html`<section class="block"><div class="block-head"><h2>Fixes made</h2><span class="soft">${many(data.fixes_total, 'link')} so far</span></div><${Backers} backed=${data.backed} total=${data.fixes_total}/><${Ledger} rows=${data.fixes.slice(0, 8)} models=${last.length && last.reduce((a, d) => d.at > a.at ? d : a).models} library=${!one}/></section>` : null}
      ${plans.data && plans.data.length ? html`<section class="block"><h2>Next scans</h2><ul class="rows">${plans.data.filter(p => p.enabled && p.next_run_at).sort((a, b) => a.next_run_at < b.next_run_at ? -1 : 1).slice(0, 4).map(p => html`<li class="plan"><a href=${'#/schedules/' + p.id}><b>${p.name}</b><span class="soft">${cap(when(p.next_run_at))}</span></a></li>`)}</ul></section>` : null}
    </div>`;
}

function Library({ l }) {
  const d = l.latest, fresh = d.since && d.since.open;
  return html`<li><a href=${'#/scan/' + d.id}><span class="min"><b class="clip">${l.name}</b><small class="clip" title=${l.path}>${many(d.documents, 'document')}, ${when(d.at, { short: true })}</small></span>
    <span class="wide-only"><${MiniLine} counts=${states(d)} w=${440} sw=${8}/></span>
    <span class="r soft">${fresh ? html`<b>${num(fresh)}</b> new` : ''}</span><span class="r soft"><${Left} d=${d}/></span><${Icon} name="next" size=${18}/></a></li>`;
}

/** The scans of one folder under each other, newest on top. */
function Trend({ lib }) {
  const { data } = useLoad(`history?library=${lib.id}&limit=${TREND}`);
  return data ? html`<${Staff} rows=${data.rows}/>` : html`<div style=${`height:${Math.min(TREND, lib.runs) * 56}px`}></div>`;
}

/** How many of the fixes each of the three stood behind. A fix can have more than one. */
function Backers({ backed, total }) {
  const rows = Object.entries(WHO).filter(([k]) => k === 'rules' || backed[k]);
  if (rows.length < 2 && backed.rules === total) return null;
  const most = Math.max(...rows.map(([k]) => backed[k]), 1);
  return html`<dl class="backed-by">${rows.map(([k, name]) => html`<div><dt>${name}</dt><dd>${backed[k] ? html`<svg width="100%" height="10" aria-hidden="true"><line x1="5" y1="5" x2=${`calc(${Math.max(1.5, backed[k] / most * 100)}% - 5px)`} y2="5" class="k-ok" stroke-width="10" stroke-linecap="round"/></svg>` : null}</dd><dd><b>${num(backed[k])}</b> of ${num(total)}</dd></div>`)}</dl>`;
}
