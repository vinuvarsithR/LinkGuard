// Scans that repeat on their own: the list, one schedule with its past runs, and the form.
import { html, useState, useEffect, api, go, useLoad, useSession, num, many, cap, when, day, clock, list } from '../lib.js';
import { Btn, Box, Confirm, Field, Icon, Oops, Tick, Trouble, Wait } from '../ui.js';
import { Glyph } from '../line.js';
import { Top } from '../main.js';
import { Folders } from './newscan.js';
import { useForm } from './door.js';

const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const ALERT = [['new', 'When links newly break', 'Quiet unless something changed for the worse'], ['problems', 'Whenever there are broken links', 'Also repeats the ones you know about'], ['always', 'After every scan', 'Even when all is well'], ['never', 'Never', 'The result only shows here']];

/** The server words a schedule with a 24-hour time; show times the way this browser does everywhere else. */
const say = text => text.replace(/\b(\d\d):(\d\d)\b/, (_, h, m) => clock(new Date(2000, 0, 1, +h, +m)));
const HERE = Intl.DateTimeFormat().resolvedOptions().timeZone;

export function Schedules({ which }) {
  const s = useSession(), { data, error, reload } = useLoad(s.has.schedules ? 'schedules' : null);
  useEffect(() => { document.title = 'Schedules – LinkGuard'; }, []);
  useEffect(() => { if (!data || !data.some(x => x.running_run_id)) return; const t = setInterval(reload, 4000); return () => clearInterval(t); }, [data]);
  const top = html`<${Top} at="schedules"/>`;
  if (!s.has.schedules) return html`${top}<main id="main" class="page work"><h1 class="h1-work">Schedules</h1><p class="lead" style="margin-top:14px">This version of LinkGuard cannot repeat scans on its own yet.</p></main>`;
  if (error && !data) return html`${top}<main class="page work"><${Trouble} error=${error} retry=${reload}/></main>`;
  if (!data) return html`${top}<${Wait}/>`;
  if (which === 'new') return html`${top}<${Form} done=${reload}/>`;
  const one = which && data.find(x => String(x.id) === which);
  if (one) return html`${top}<${One} key=${one.id} x=${one} reload=${reload}/>`;
  return html`${top}<main id="main" class="page work"><div class="tools"><h1 class="h1-work">Schedules</h1>${s.can.schedule && data.length ? html`<a class="btn edge" href="#/schedules/new"><${Icon} name="plus" size=${18} width=${2.8}/>New schedule</a>` : null}</div>
    ${data.length ? html`<ul class="rows plans">${data.map(x => html`<li key=${x.id} class=${x.enabled ? '' : 'paused'}><a href=${'#/schedules/' + x.id}><span class="min"><b class="clip">${x.name}</b><small class="clip">${x.source.name || x.source.folder}</small></span>
        <span class="min"><span>${x.enabled ? say(x.when) : 'Paused'}</span><small>${x.running_run_id ? 'Running now' : x.enabled && x.next_run_at ? `Next ${when(x.next_run_at)}` : ''}</small></span><${Last} l=${x.last}/><${Icon} name="next" size=${18}/></a></li>`)}</ul>`
      : html`<div class="empty"><${Glyph} kind="ok" w=${220} sw=${18}/><h2>${s.can.schedule ? 'Let LinkGuard look on its own' : 'No schedules yet'}</h2><p class="soft">${s.can.schedule ? 'Pick a folder and how often. It scans again at that time and tells you only about links that newly broke.' : 'A reviewer can have LinkGuard scan a folder again every day or every week.'}</p>${s.can.schedule ? html`<a class="btn main big" href="#/schedules/new">Make a schedule</a>` : null}</div>`}
    ${s.login_required ? null : html`<p class="soft small" style="margin-top:28px;max-width:44em">Schedules run while LinkGuard is open on this computer. A scan that was missed is made up the next time it starts.</p>`}</main>`;
}

function Last({ l }) {
  if (!l) return html`<span class="soft">Has not run yet</span>`;
  if (l.status === 'failed') return html`<span class="min"><span>Last run failed</span><small class="clip" title=${l.error}>${l.error}</small></span>`;
  return html`<span class="min"><span>${l.new ? html`<b>${num(l.new)}</b> newly broken` : 'Nothing newly broken'}</span><small>${[l.still ? `${num(l.still)} known` : '', l.fixed ? `${num(l.fixed)} fixed` : '', l.waiting ? `${num(l.waiting)} not sure yet` : ''].filter(Boolean).join(', ') || cap(when(l.at))}</small></span>`;
}

function One({ x, reload }) {
  const s = useSession(), past = useLoad(`schedules/${x.id}/history`, [x.last && x.last.at]), [editing, setEditing] = useState(false), [ask, setAsk] = useState(false), [oops, setOops] = useState(''), [busy, setBusy] = useState('');
  const call = async (what, path, o) => { setBusy(what); setOops(''); try { await api(path, o); reload(); } catch (e) { setOops(e.message); } setBusy(''); };
  if (editing) return html`<${Form} x=${x} done=${() => { setEditing(false); reload(); }} cancel=${() => setEditing(false)}/>`;
  const facts = [['What', x.source.name || x.source.folder], ['When', say(x.when) + (x.timezone && x.timezone !== HERE ? `, ${x.timezone.split('/').pop().replace(/_/g, ' ')} time` : '')], ['Next', !x.enabled ? 'Paused' : x.running_run_id ? 'Running now' : x.next_run_at ? cap(when(x.next_run_at)) : '–'],
    ['Email', x.alert === 'never' || !(x.recipients || []).length ? 'Nobody' : `${x.recipients.join(', ')}, ${ALERT.find(a => a[0] === x.alert)[1].toLowerCase()}`], ['Private', x.private ? 'Yes, nothing is sent outside' : 'No'], x.created_by ? ['Made by', x.created_by] : null].filter(Boolean);
  return html`<main id="main" class="page work"><p><a class="quiet" href="#/schedules"><${Icon} name="back" size=${18}/>All schedules</a></p><div class="tools" style="margin-top:6px"><h1 class="h1-work">${x.name}</h1>
      ${s.can.schedule ? html`<div class="acts" style="margin:0"><button class="quiet" disabled=${!!busy} onClick=${() => call('pause', `schedules/${x.id}`, { method: 'PATCH', body: { enabled: !x.enabled } })}>${x.enabled ? 'Pause' : 'Turn on'}</button><button class="quiet" onClick=${() => setEditing(true)}>Change</button>
        <${Btn} kind="edge" busy=${busy === 'run'} disabled=${!!busy || !!x.running_run_id} onClick=${() => call('run', `schedules/${x.id}/run`, { method: 'POST' })}>${x.running_run_id ? 'Running now' : 'Run now'}<//></div>` : null}</div><${Oops}>${oops}<//>
    <dl class="facts-list">${facts.map(([k, v]) => html`<div><dt>${k}</dt><dd class="addr">${v}</dd></div>`)}</dl>
    ${x.running_run_id ? html`<p style="margin-top:22px"><a class="btn main" href=${'#/scan/' + x.running_run_id}>Watch the scan</a></p>` : null}
    <section class="block"><h2>Past runs</h2>${past.data && past.data.length ? html`<div class="scroll-x"><table style="margin-top:16px"><thead><tr><th>When</th><th>Newly broken</th><th>Already known</th><th>Fixed or gone</th><th>Email</th></tr></thead><tbody>${past.data.map(r => html`<tr><td>${r.run_id ? html`<a href=${'#/scan/' + r.run_id}>${cap(when(r.at, { short: true }))}</a>` : cap(when(r.at, { short: true }))}</td>
        ${r.status === 'failed' ? html`<td colspan="3">Failed. ${r.error}</td>` : r.status === 'running' ? html`<td colspan="3">Running now</td>` : html`<td>${r.new ? html`<b>${num(r.new)}</b>` : '0'}${r.waiting ? html`<div class="soft small">${num(r.waiting)} not sure yet</div>` : null}</td><td>${num(r.still)}</td><td>${num(r.fixed)}</td>`}<td class="soft">${r.email === 'sent' ? 'Sent' : r.email || '–'}</td></tr>`)}</tbody></table></div>` : html`<p class="soft" style="margin-top:12px">It has not run yet.</p>`}</section>
    ${s.can.schedule ? html`<p style="margin-top:44px"><button class="quiet danger" onClick=${() => setAsk(true)}>Delete this schedule</button></p>` : null}
    ${ask ? html`<${Confirm} title="Delete this schedule?" text="It stops scanning on its own. The scans it already made stay." yes="Delete" onClose=${() => setAsk(false)} onYes=${async () => { await api(`schedules/${x.id}`, { method: 'DELETE' }); reload(); go('/schedules'); }}/>` : null}</main>`;
}

function Form({ x, done, cancel }) {
  const s = useSession(), links = useLoad(s.has.connections && s.can.scan ? 'connections' : null), past = useLoad('history?limit=1');
  const [v, setV] = useState(() => x ? { name: x.name, folder: x.source.folder || '', conn: x.source.connection_id || '', repeat: x.repeat, time: x.time, weekdays: x.weekdays || [0], month_day: x.month_day || 1, private: x.private, alert: x.alert, to: (x.recipients || []).join(', ') }
    : { name: '', folder: '', conn: '', repeat: 'weekly', time: '08:00', weekdays: [0], month_day: 1, private: !!s.setup.private, alert: s.can_email ? 'new' : 'never', to: s.user && s.login_required ? s.user.email : '' });
  const set = k => y => setV(o => ({ ...o, [k]: y }));
  const zone = (x && x.timezone) || HERE, [next, setNext] = useState(null), [picking, setPicking] = useState(false);
  const f = useForm({}, async () => {
    const c = (links.data || []).find(l => String(l.id) === String(v.conn));
    const body = { name: v.name.trim() || (c ? c.name : v.folder.split(/[\\/]/).filter(Boolean).pop() || 'Scan'), source: v.conn ? { type: 'connection', connection_id: +v.conn } : { type: 'folder', folder: v.folder.trim() }, repeat: v.repeat, time: v.time, weekdays: v.weekdays, month_day: +v.month_day, timezone: zone,
      private: v.private, alert: v.alert, recipients: v.to.split(/[\s,;]+/).filter(Boolean), ...(x ? {} : { enabled: true }) };
    const r = await api(x ? `schedules/${x.id}` : 'schedules', { method: x ? 'PATCH' : 'POST', body });
    done(); if (!x) go('/schedules/' + r.id);
  });
  const at = k => f.error && f.error.field === k ? f.error.message : '';
  useEffect(() => { let live = true; const t = setTimeout(() => api('schedules/preview', { body: { repeat: v.repeat, time: v.time, weekdays: v.weekdays, month_day: +v.month_day, timezone: zone } }).then(r => live && setNext(r), () => live && setNext(null)), 200); return () => { live = false; clearTimeout(t); }; }, [v.repeat, v.time, v.weekdays.join(), v.month_day]);
  const folders = ((past.data && past.data.libraries) || []).filter(l => l.type === 'folder' && l.path);
  return html`<main id="main" class="page work narrow"><h1 class="h1-work">${x ? 'Change the schedule' : 'New schedule'}</h1><form class="long" onSubmit=${f.submit}>
    ${links.data && links.data.length ? html`<${Field} label="Scan">${id => html`<select id=${id} class="box" value=${v.conn} onChange=${e => set('conn')(e.target.value)}><option value="">A folder</option>${links.data.map(l => html`<option value=${l.id}>${l.name}</option>`)}</select>`}<//>` : null}
    ${v.conn ? null : html`<${Field} label="Folder" error=${at('folder') || at('source')}>${id => html`<div class="with-btn"><input id=${id} class="box" value=${v.folder} onInput=${e => set('folder')(e.target.value)} required spellcheck="false" autocomplete="off" list="folders"/><${Btn} kind="edge" onClick=${() => setPicking(true)}>Browse<//></div>`}<//><datalist id="folders">${folders.map(l => html`<option value=${l.path}/>`)}</datalist>`}
    <${Box} label="Name" value=${v.name} set=${set('name')} error=${at('name')} help="For the list and for emails. Left empty, the folder’s own name is used."/>
    <fieldset><legend>Repeat</legend><div class="seg">${[['hourly', 'Every hour'], ['daily', 'Every day'], ['weekly', 'Every week'], ['monthly', 'Every month']].map(([k, t]) => html`<label class=${v.repeat === k ? 'on' : ''}><input type="radio" name="repeat" checked=${v.repeat === k} onChange=${() => set('repeat')(k)}/>${t}</label>`)}</div>
      ${v.repeat === 'weekly' ? html`<div class="days" role="group" aria-label="On these days">${DAYS.map((d, i) => html`<label class=${v.weekdays.includes(i) ? 'on' : ''}><input type="checkbox" checked=${v.weekdays.includes(i)} onChange=${() => { const w = v.weekdays.includes(i) ? v.weekdays.filter(y => y !== i) : [...v.weekdays, i].sort(); if (w.length) set('weekdays')(w); }}/>${d}</label>`)}</div>` : null}
      <div class="pairbox">${v.repeat === 'monthly' ? html`<${Box} label="On day" type="number" min="1" max="31" value=${v.month_day} set=${set('month_day')} error=${at('month_day')}/>` : null}<${Box} label=${v.repeat === 'hourly' ? 'Starting at' : 'At'} type="time" value=${v.time} set=${set('time')} error=${at('time')}/></div>
      ${next ? html`<p class="soft" aria-live="polite">${say(next.when)}. Next ${v.repeat === 'hourly' ? 'at' : ''} ${list(next.next.slice(0, 3).map(n => v.repeat === 'hourly' ? clock(new Date(n)) : day(n)))}.</p>` : null}</fieldset>
    <fieldset><legend>Send an email</legend>${ALERT.map(([k, t, h]) => html`<${Tick} type="radio" name="alert" checked=${v.alert === k} set=${() => set('alert')(k)} help=${h}>${t}<//>`)}
      ${v.alert !== 'never' ? html`<${Box} label="To" value=${v.to} set=${set('to')} error=${at('recipients')} placeholder="name@company.com, other@company.com" help="Separate several addresses with commas."/>` : null}
      ${s.can_email ? null : html`<p class="soft small" style="margin-top:12px">Email is not set up yet, so nothing can be sent. ${s.can.manage ? html`You can do that under <a href="#/settings/email">Settings, Email</a>.` : 'An admin can do that under Settings, Email.'}</p>`}</fieldset>
    <${Tick} checked=${v.private} set=${set('private')} help="Nothing is sent to archive.org or any other outside service.">Keep these scans private<//>
    <${Oops}>${f.error && !['folder', 'source', 'name', 'month_day', 'time', 'recipients'].includes(f.error.field) ? f.error.message : ''}<//>
    <div class="acts"><${Btn} kind="main big" type="submit" busy=${f.busy}>${x ? 'Save' : 'Make the schedule'}<//>${cancel ? html`<button type="button" class="quiet" onClick=${cancel}>Cancel</button>` : html`<a class="quiet" href="#/schedules">Cancel</a>`}</div></form>
    ${picking ? html`<${Folders} start=${v.folder} onClose=${() => setPicking(false)} onPick=${p => { set('folder')(p); setPicking(false); }}/>` : null}</main>`;
}
