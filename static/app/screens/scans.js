// Every scan so far, one line each, so you can see a folder get better or worse.
import { html, useState, useEffect, useLoad, query as qs, go, num, many, cap, when, day } from '../lib.js';
import { Btn, Icon, Trouble, Wait } from '../ui.js';
import { Left, MiniLine, states } from '../line.js';
import { Top } from '../main.js';

export function Staff({ rows, name }) {
  const most = Math.max(...rows.map(r => r.unique), 1);
  return html`<ul class="staff">${rows.map(r => {
    const s = r.since;
    return html`<li key=${r.id}><a href=${'#/scan/' + r.id}><span class="min"><b class="clip">${name ? r.source.name : cap(when(r.at, { short: true }))}</b>${name ? html`<small>${cap(when(r.at, { short: true }))}</small>` : null}</span>
      <span class="ln"><${MiniLine} counts=${states(r)} w=${560} sw=${8} scale=${Math.max(.3, Math.sqrt(r.unique / most))}/></span>
      <span class="r">${r.documents === 0 ? 'no documents' : html`<${Left} d=${r}/>`}</span>
      <span class="r soft">${s && s.new ? html`<b>${num(s.new)}</b> new` : s && s.back ? `${num(s.back)} back` : s ? 'no change' : 'first scan'}</span><${Icon} name="next" size=${18}/></a></li>`;
  })}</ul>`;
}

export function Scans({ query }) {
  const lib = query.library || '', [size, setSize] = useState(40);
  const { data, error, loading, reload } = useLoad(`history${qs({ library: lib, limit: size })}`);
  useEffect(() => { document.title = 'Scans – LinkGuard'; }, []);
  const libs = data ? data.libraries : [], one = libs.find(l => l.id === lib);
  return html`<${Top} at="scans"/><main id="main" class="page work"><div class="tools"><h1 class="h1-work">Scans</h1>
      ${libs.length > 1 ? html`<label class="pickone"><span class="vh">Show the scans of</span><select class="box" value=${lib} onChange=${e => go('/scans' + qs({ library: e.target.value }))}><option value="">All folders</option>${libs.map(l => html`<option value=${l.id}>${l.name}</option>`)}</select></label>` : null}</div>
    ${one && one.path ? html`<p class="soft addr" style="margin:-14px 0 22px">${one.path}</p>` : null}
    ${error ? html`<${Trouble} error=${error} retry=${reload}/>` : !data ? html`<${Wait}/>` : html`
      ${data.running.map(r => html`<a class="note running" href=${'#/scan/' + r.id}><span class="writing"><i></i><i></i><i></i></span><b>${r.source.name}</b><span class="soft">is being scanned now</span></a>`)}
      ${data.rows.length ? html`<div class=${loading ? 'dim' : ''}><${Staff} rows=${data.rows} name=${!one}/></div>` : html`<p class="lead" style="padding:20px 0">No scans yet. <a href="#/new">Start the first one</a></p>`}
      ${data.total > data.rows.length ? html`<div class="more"><${Btn} kind="edge" onClick=${() => setSize(size + 100)}>Show older scans<//><span class="soft">${num(data.rows.length)} of ${num(data.total)}</span></div>` : null}`}</main>`;
}
