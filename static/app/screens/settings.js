// Settings: this computer, and for teams the people, connections, email and activity.
import { html, useState, useEffect, api, go, useLoad, useSession, here, remember, setAccessKey, num, many, cap, when, date, list, copyText } from '../lib.js';
import { Btn, Box, Confirm, Copy, Dialog, Field, Icon, Oops, Tick, Trouble, Wait, useToast } from '../ui.js';
import { Glyph } from '../line.js';
import { Top } from '../main.js';
import { FirstAdmin, useForm } from './door.js';

const PARTS = [['computer', s => cap(here(s)), () => true], ['people', 'People', s => s.has.people && s.can.manage], ['connections', 'Connections', s => s.has.connections && s.can.manage],
  ['email', 'Email', s => s.has.email && s.can.manage], ['activity', 'Activity', s => s.has.activity && s.can.manage && s.login_required], ['you', 'You', s => s.login_required && s.user]];

export function Settings({ part = 'computer', rest }) {
  const s = useSession(), parts = PARTS.filter(p => p[2](s)), at = parts.find(p => p[0] === part) || parts[0];
  const name = p => typeof p[1] === 'string' ? p[1] : p[1](s);
  useEffect(() => { document.title = `${name(at)} – LinkGuard`; }, [at[0]]);
  const View = { computer: Computer, people: People, connections: Connections, email: Email, activity: Activity, you: You }[at[0]];
  return html`<${Top} at="settings"/><main id="main" class=${'page work' + (parts.length > 1 ? ' settings' : '')}>
    ${parts.length > 1 ? html`<nav class="sub" aria-label="Settings">${parts.map(p => html`<a href=${'#/settings/' + p[0]} aria-current=${p === at ? 'page' : undefined}>${name(p)}</a>`)}</nav>` : null}<div class="panel"><${View} key=${at[0]} rest=${rest}/></div></main>`;
}

/* ---------------------------------------------------------------- this computer */

function why(status, both) {
  const t = (/^off \((.*)\)$/s.exec(status) || [])[1] || status;
  if (/no trained model folder/.test(t)) return (both ? 'The search and match models are not installed. ' : 'Not installed. ') + 'Put the trained models in the “models” folder next to LinkGuard and start it again.';
  if (/weaker than the rules/.test(t)) return 'Switched off on purpose. In testing the rules did this job better.';
  const lib = /library missing: ([\w-]+)/.exec(t);
  if (lib) return `A library is missing (${lib[1]}). Run “pip install -r requirements-ml.txt” in the LinkGuard folder and start it again.`;
  if (/use_models is false/.test(t)) return 'Models are switched off in settings.json.';
  return cap(t) + '.';
}
const MODELS = [['retriever', 'Search model', 'Finds where a page moved, by searching your own saved pages for the same meaning.'], ['verifier', 'Match model', 'Compares a found page with the saved original and scores whether they are the same. It never decides on its own.'],
  ['page_state', 'Page model', 'A second opinion on whether a page that opens is really the right one.']];

const TYPES = { '.docx': 'Word (docx)', '.pptx': 'PowerPoint (pptx)', '.xlsx': 'Excel (xlsx)', '.htm': 'HTML', '.html': 'HTML', '.md': 'Markdown', '.markdown': 'Markdown' };
function Computer() {
  const s = useSession(), u = s.setup, [name, setName] = useState(s.reviewer), [toast, say] = useToast(), n = u.network || {};
  const m = u.models || {}, x = u.explainer;
  const rows = MODELS.map(([k, t, d]) => [t, d, m[k] || m.all || 'off']);
  if (x) rows.push(['Language model', 'Writes the “In plain words” paragraph in the review. It never decides anything.', x.on ? 'on (' + (x.model || '') + ')' : 'off (' + (x.note || 'not set up') + ')']);
  const same = rows.length > 1 && rows[0][2] === rows[1][2] && !/^on/.test(rows[0][2]) ? rows[0][2] : '';       // one reason for both is said once, above the list
  return html`<h1 class="h1-work">${cap(here(s))}</h1>
    <section class="block"><h2>Models</h2><p class="soft intro">They run on ${here(s)}, so no document is sent anywhere for them. The rules work without them.</p>${same ? html`<div class="note" style="margin-bottom:22px"><${Glyph} kind="unknown"/><p>${why(same, true)}</p></div>` : null}
      <ul class="rows models">${rows.map(([t, d, st]) => { const on = /^on/.test(st); return html`<li><span class="sign"><${Glyph} kind=${on ? 'ok' : 'unknown'}/></span><div><b>${t} ${on ? 'is running' : 'is off'}</b><p class="soft">${d}</p>${on || st === same ? null : html`<p>${why(st)}</p>`}</div></li>`; })}</ul></section>
    <section class="block"><h2>What leaves ${here(s)}</h2><dl class="facts-list under"><div><dt>Private scans</dt><dd>${u.private ? 'On for every scan, unless you untick it when you start one.' : 'Off unless you tick it when you start a scan.'}<p class="soft small">A private scan sends nothing to archive.org or any other outside service.</p></dd></div>
      ${'block_private_addresses' in n ? html`<div><dt>Company addresses</dt><dd>${n.block_private_addresses ? 'Links to private network addresses are not opened, except the ones an admin allowed.' : `Links to addresses in your own network are opened from ${here(s)}, and are never sent to an outside service.`}</dd></div>
      <div><dt>JavaScript pages</dt><dd>${n.render_js ? 'Opened in a hidden browser, so LinkGuard reads what a person would see.' : 'Reported as “can’t be checked”, because there is no browser for LinkGuard to use.'}</dd></div>` : null}</dl></section>
    <section class="block"><h2>What it remembers</h2><dl class="facts-list under"><div><dt>Documents</dt><dd>${num(u.memory && u.memory.documents)}. One that has not changed is not read again.</dd></div><div><dt>Addresses</dt><dd>${num(u.memory && u.memory.urls)}. A recent answer is used again, so repeat scans are quick.</dd></div>
      <div><dt>Saved pages</dt><dd>${num(u.snapshots)}. When a page dies, its saved copy shows what a replacement must match.</dd></div><div><dt>File types</dt><dd>${list([...new Set((u.formats || []).map(f => TYPES[f] || f.slice(1).toUpperCase()))])}</dd></div></dl></section>
    ${s.login_required ? null : html`<section class="block"><h2>Your name</h2><p class="soft intro">Goes in the change log next to the fixes you approve on this computer.</p><form class="own" onSubmit=${e => { e.preventDefault(); remember.set('reviewer', name.trim() || null); s.set(o => ({ ...o })); say('Saved'); }}><label class="vh" for="me">Your name</label><input id="me" class="box" value=${name} onInput=${e => setName(e.target.value)}/><${Btn} kind="edge" type="submit">Save<//></form></section>`}${toast}`;
}

/* ---------------------------------------------------------------- people */

const ROLES = [['viewer', 'Viewer', 'Sees scans and downloads reports.'], ['reviewer', 'Reviewer', 'Also starts scans, approves fixes and sets up schedules.'], ['admin', 'Admin', 'Also manages people, connections and email, and can scan any folder on the server.']];
const roleName = r => (ROLES.find(x => x[0] === r) || [0, r])[1];

function People() {
  const s = useSession(), { data, error, reload } = useLoad(s.login_required ? 'users' : null), [open, setOpen] = useState(null), [link, setLink] = useState(null);
  if (!s.login_required) return html`<div class="form plain"><${FirstAdmin} laptop done=${x => { s.set(x); go('/settings/people'); }}/></div>`;
  if (error) return html`<${Trouble} error=${error} retry=${reload}/>`;
  if (!data) return html`<${Wait}/>`;
  return html`<div class="tools"><h1 class="h1-work">People</h1><${Btn} kind="edge" onClick=${() => setOpen({})}><${Icon} name="plus" size=${18} width=${2.8}/>Add a person<//></div>
    <ul class="rows people">${data.map(p => html`<li key=${p.id}><span class="min grow"><b>${p.name}${p.you ? html` <span class="soft">(you)</span>` : ''}</b><small class="addr">${p.email}</small></span><span class="soft role">${roleName(p.role)}</span>
      <span class="soft small seen">${p.status === 'invited' ? 'Invited, not in yet' : p.status === 'disabled' ? 'Switched off' : p.last_login_at ? `Last here ${when(p.last_login_at, { short: true })}` : 'Not signed in yet'}</span><button class="quiet" onClick=${() => setOpen(p)}>Change</button></li>`)}</ul>
    ${open ? html`<${Person} p=${open} onClose=${() => setOpen(null)} done=${l => { setOpen(null); reload(); if (l && l.link) setLink(l); }}/>` : null}
    ${link ? html`<${Dialog} title=${link.emailed ? 'The email is on its way' : 'Send them this link'} onClose=${() => setLink(null)}><div class="dlg-body"><p class="soft">${link.emailed ? `${link.user.name} gets an email with a link to choose a password. This is the same link, in case it does not arrive.` : `With it, ${link.user.name} chooses a password and signs in. ${link.email_error ? `The email could not be sent: ${link.email_error}` : 'LinkGuard has not sent an email.'}`}</p>
      <p class="linkbox addr">${new URL(link.link, location.href).href}</p><div class="acts"><${Copy} text=${new URL(link.link, location.href).href} label="Copy the link"/><span class="soft small">Works until ${when(link.expires_at)}</span></div></div><//>` : null}`;
}

function Person({ p, onClose, done }) {
  const fresh = !p.id, [ask, setAsk] = useState(false);
  const f = useForm({ name: p.name || '', email: p.email || '', role: p.role || 'reviewer' }, async v => done(fresh ? await api('users', { body: v }) : await api('users/' + p.id, { method: 'PATCH', body: { name: v.name, role: v.role } })));
  const act = (path, o) => async () => { try { done(await api(path, o)); } catch (e) { f.setError ? f.setError(e) : 0; setOops(e.message); } };
  const [oops, setOops] = useState('');
  if (ask) return html`<${Confirm} title=${`Remove ${p.name}?`} text="They can no longer sign in. What they approved stays in the change log under their name." yes="Remove" onClose=${onClose} onYes=${async () => { await api('users/' + p.id, { method: 'DELETE' }); done(); }}/>`;
  return html`<${Dialog} title=${fresh ? 'Add a person' : p.name} onClose=${onClose}><form class="dlg-body long" onSubmit=${f.submit}><${Box} label="Name" required value=${f.v.name} set=${f.set('name')} error=${f.at('name')}/>
    ${fresh ? html`<${Box} label="Email" type="email" required value=${f.v.email} set=${f.set('email')} error=${f.at('email')}/>` : html`<p class="soft addr" style="margin:-10px 0 24px">${p.email}</p>`}
    <fieldset><legend>What they can do</legend>${ROLES.map(([k, t, h]) => html`<${Tick} type="radio" name="role" checked=${f.v.role === k} set=${() => f.set('role')(k)} help=${h}>${t}<//>`)}</fieldset><${Oops}>${f.rest || f.at('role') || oops}<//>
    <div class="acts"><${Btn} kind="main" type="submit" busy=${f.busy}>${fresh ? 'Add and get the invite link' : 'Save'}<//>${fresh ? null : html`<button type="button" class="quiet" onClick=${act(`users/${p.id}/link`, { method: 'POST' })}>${p.status === 'invited' ? 'New invite link' : 'Password reset link'}</button>`}</div>
    ${fresh || p.you ? null : html`<div class="acts away"><button type="button" class="quiet" onClick=${act('users/' + p.id, { method: 'PATCH', body: { disabled: p.status !== 'disabled' } })}>${p.status === 'disabled' ? 'Let them in again' : 'Switch off for now'}</button><button type="button" class="quiet danger" onClick=${() => setAsk(true)}>Remove</button></div>`}</form><//>`;
}

/* ---------------------------------------------------------------- connections */

const KIND = { sharepoint: 'SharePoint', gdrive: 'Google Drive' };

function Connections() {
  const { data, error, reload } = useLoad('connections'), [open, setOpen] = useState(null);
  if (error) return html`<${Trouble} error=${error.status === 404 ? { message: 'Connections to SharePoint and Google Drive are not in this version of LinkGuard yet.' } : error}/>`;
  if (!data) return html`<${Wait}/>`;
  if (open) return html`<${Connection} c=${open} done=${() => { setOpen(null); reload(); }} cancel=${() => setOpen(null)}/>`;
  return html`<div class="tools"><h1 class="h1-work">Connections</h1>${data.length ? html`<${Btn} kind="edge" onClick=${() => setOpen({})}><${Icon} name="plus" size=${18} width=${2.8}/>Add a library<//>` : null}</div>
    ${data.length ? html`<ul class="rows people">${data.map(c => html`<li key=${c.id}><span class="min grow"><b>${c.name}</b><small class="addr">${KIND[c.type] || c.type}, ${c.place}</small>${c.error ? html`<${Oops}>${c.error}<//>` : null}</span><span class="soft role">${c.allow_write ? 'Reads and writes' : 'Reads only'}</span>
      <span class="soft small seen">${c.last_sync_at ? `${many(c.files, 'file')}, ${when(c.last_sync_at, { short: true })}` : 'Not read yet'}</span><button class="quiet" onClick=${() => setOpen(c)}>Change</button></li>`)}</ul>`
      : html`<p class="lead" style="margin:0 0 30px">Connect a SharePoint library or a Google Drive folder, and LinkGuard can scan it like any other folder.</p><${Btn} kind="main big" onClick=${() => setOpen({})}>Add a library<//>`}`;
}

function Connection({ c, done, cancel }) {
  const old = !!c.id, g = c.settings || {};
  const [type, setType] = useState(c.type || 'sharepoint'), [test, setTest] = useState(null), [testing, setTesting] = useState(false), [ask, setAsk] = useState(false);
  const f = useForm({ name: c.name || '', allow_write: !!c.allow_write, tenant_id: g.tenant_id || '', client_id: g.client_id || '', client_secret: '', site_url: g.site_url || '', library: g.library || '', folder: g.folder || '', service_account_json: '', folder_url: g.folder_url || '' },
    async v => { const body = { name: v.name, allow_write: v.allow_write, settings: settings(v) }; await api(old ? 'connections/' + c.id : 'connections', old ? { method: 'PATCH', body } : { body: { type, ...body } }); done(); });
  const settings = v => { const keys = type === 'sharepoint' ? ['tenant_id', 'client_id', 'client_secret', 'site_url', 'library', 'folder'] : ['service_account_json', 'folder_url'], o = {}; for (const k of keys) if (v[k] || !['client_secret', 'service_account_json'].includes(k)) o[k] = v[k].trim(); return o; };
  const tryIt = async () => { setTesting(true); setTest(null); try { setTest(await api('connections/test', { body: { type, settings: settings(f.v), ...(old ? { id: c.id } : {}) } })); } catch (e) { if (e.field in f.v) f.fail(e); else setTest({ bad: e.message }); } setTesting(false); };
  const box = (k, label, o = {}) => html`<${Box} label=${label} value=${f.v[k]} set=${f.set(k)} error=${f.at(k)} ...${o}/>`;
  return html`<h1 class="h1-work">${old ? c.name : 'Add a library'}</h1><form class="long" onSubmit=${f.submit}>
    ${old ? null : html`<div class="seg">${Object.entries(KIND).map(([k, t]) => html`<label class=${type === k ? 'on' : ''}><input type="radio" name="kind" checked=${type === k} onChange=${() => { setType(k); setTest(null); }}/>${t}</label>`)}</div>`}
    ${box('name', 'Name', { required: true, placeholder: 'HR site' })}
    ${type === 'sharepoint' ? html`${box('site_url', 'Address of the site', { required: true, placeholder: 'https://company.sharepoint.com/sites/HR' })}${test && test.libraries ? html`<${Field} label="Library">${id => html`<select id=${id} class="box" value=${f.v.library} onChange=${e => f.set('library')(e.target.value)}><option value="">Choose one</option>${test.libraries.map(l => html`<option>${l}</option>`)}</select>`}<//>` : box('library', 'Library', { placeholder: 'Documents' })}
      ${box('folder', 'Folder inside it', { help: 'Leave empty for the whole library.' })}${box('tenant_id', 'Tenant ID', { required: true, spellcheck: 'false', autocomplete: 'off' })}${box('client_id', 'Client ID', { required: true, spellcheck: 'false', autocomplete: 'off' })}
      ${box('client_secret', 'Client secret', { type: 'password', autocomplete: 'off', required: !g.has_secret, help: g.has_secret ? 'One is saved. Type a new one only to replace it.' : 'From the app registration in Microsoft Entra. It is stored on the server and never shown again.' })}`
      : html`${box('folder_url', 'Address of the folder', { required: true, placeholder: 'https://drive.google.com/drive/folders/…' })}<${Field} label="Key file of the service account" error=${f.at('service_account_json')} help=${g.has_secret ? 'One is saved. Paste a new one only to replace it.' : 'Paste the whole JSON file. It is stored on the server and never shown again.'}>${id => html`<textarea id=${id} class="box" value=${f.v.service_account_json} onInput=${e => f.set('service_account_json')(e.target.value)} spellcheck="false"></textarea>`}<//>
      ${g.robot_email || c.robot_email ? html`<p class="soft">Share the folder with <b class="addr">${g.robot_email || c.robot_email}</b>.</p>` : null}`}
    <${Tick} checked=${f.v.allow_write} set=${f.set('allow_write')} help="Off: LinkGuard only reads. On: approved fixes can be put back as a new version of the file.">Allow putting fixes back<//>
    ${test ? test.bad ? html`<${Oops}>${test.bad}<//>` : html`<p class="fine"><${Glyph} kind="ok"/>${test.message}</p>` : null}<${Oops}>${f.rest}<//>
    <div class="acts"><${Btn} kind="main big" type="submit" busy=${f.busy}>Save<//><${Btn} kind="edge big" busy=${testing} onClick=${tryIt}>Test it<//><button type="button" class="quiet" onClick=${cancel}>Cancel</button></div>
    ${old ? html`<div class="acts away"><button type="button" class="quiet danger" onClick=${() => setAsk(true)}>Remove this connection</button></div>` : null}</form>
    ${ask ? html`<${Confirm} title=${`Remove ${c.name}?`} text="LinkGuard forgets the address and the saved secret. The files themselves and past scans stay." yes="Remove" onClose=${() => setAsk(false)} onYes=${async () => { await api('connections/' + c.id, { method: 'DELETE' }); done(); }}/>` : null}`;
}

/* ---------------------------------------------------------------- email */

const POST = { gmail: ['Gmail', { method: 'smtp', host: 'smtp.gmail.com', port: 587, security: 'starttls' }], m365: ['Microsoft 365', { method: 'microsoft365' }], other: ['Another server', { method: 'smtp' }] };

function Email() {
  const s = useSession(), { data, error, reload } = useLoad('email');
  if (error) return html`<${Trouble} error=${error} retry=${reload}/>`;
  return data ? html`<${EmailForm} key=${String(data.configured)} d=${data} s=${s} reload=${reload}/>` : html`<${Wait}/>`;
}
function EmailForm({ d, s, reload }) {
  const [way, setWay] = useState(d.method === 'microsoft365' ? 'm365' : d.host && d.host !== 'smtp.gmail.com' ? 'other' : 'gmail'), [toast, say] = useToast();
  const [to, setTo] = useState(s.user && s.user.email || ''), [sent, setSent] = useState(null), [sending, setSending] = useState(false);
  const f = useForm({ host: d.host || 'smtp.gmail.com', port: d.port || 587, security: d.security || 'starttls', username: d.username || '', password: '', from: d.from || '', tenant_id: d.tenant_id || '', client_id: d.client_id || '', client_secret: '', mailbox: d.mailbox || '', public_url: d.public_url || location.origin }, async v => {
    const body = way === 'm365' ? { method: 'microsoft365', tenant_id: v.tenant_id, client_id: v.client_id, mailbox: v.mailbox, ...(v.client_secret ? { client_secret: v.client_secret } : {}) } : { method: 'smtp', host: v.host, port: +v.port, security: v.security, username: v.username, ...(v.password ? { password: v.password } : {}) };
    await api('email', { method: 'PUT', body: { ...body, from: v.from, public_url: v.public_url } }); reload(); s.reload(); say('Saved'); });
  const pick = k => { setWay(k); if (k === 'gmail') f.setV(v => ({ ...v, host: 'smtp.gmail.com', port: 587, security: 'starttls' })); if (k === 'other' && f.v.host === 'smtp.gmail.com') f.setV(v => ({ ...v, host: '' })); };
  const box = (k, label, o = {}) => html`<${Box} label=${label} value=${f.v[k]} set=${f.set(k)} error=${f.at(k)} ...${o}/>`;
  const saved = d.has_password || d.has_secret;
  return html`<h1 class="h1-work">Email</h1><p class="lead" style="margin:14px 0 30px">LinkGuard uses it for alerts from schedules and for invites. Until it is set up, nothing is sent.</p><form class="long" onSubmit=${f.submit}>
    <div class="seg">${Object.entries(POST).map(([k, [t]]) => html`<label class=${way === k ? 'on' : ''}><input type="radio" name="way" checked=${way === k} onChange=${() => pick(k)}/>${t}</label>`)}</div>
    ${way === 'm365' ? html`${box('mailbox', 'Mailbox to send from', { type: 'email', required: true, placeholder: 'alerts@company.com' })}${box('tenant_id', 'Tenant ID', { required: true, spellcheck: 'false', autocomplete: 'off' })}${box('client_id', 'Client ID', { required: true, spellcheck: 'false', autocomplete: 'off' })}${box('client_secret', 'Client secret', { type: 'password', autocomplete: 'off', required: !saved, help: saved ? 'One is saved. Type a new one only to replace it.' : '' })}`
      : html`${way === 'other' ? html`${box('host', 'Mail server', { required: true, placeholder: 'mail.company.com' })}<div class="pairbox">${box('port', 'Port', { type: 'number', required: true })}<${Field} label="Security">${id => html`<select id=${id} class="box" value=${f.v.security} onChange=${e => f.set('security')(e.target.value)}><option value="starttls">STARTTLS</option><option value="ssl">SSL</option><option value="none">None</option></select>`}<//></div>` : null}
        ${box('username', way === 'gmail' ? 'Gmail address' : 'User name', { required: way === 'gmail', autocomplete: 'off' })}${box('password', way === 'gmail' ? 'App password' : 'Password', { type: 'password', autocomplete: 'off', required: way === 'gmail' && !saved, help: saved ? 'One is saved. Type a new one only to replace it.' : way === 'gmail' ? 'Google makes these for apps, under Security in your Google account. Your normal password does not work.' : '' })}`}
    ${box('from', 'Sender', { placeholder: 'LinkGuard <alerts@company.com>', help: 'The name and address people see. Left empty, the address above is used.' })}${box('public_url', 'Address of LinkGuard', { help: 'Links in emails start with this.' })}<${Oops}>${f.rest}<//>
    <div class="acts"><${Btn} kind="main big" type="submit" busy=${f.busy}>Save<//>${d.configured ? html`<button type="button" class="quiet danger" onClick=${async () => { await api('email', { method: 'DELETE' }); reload(); s.reload(); }}>Stop sending email</button>` : null}</div></form>
    ${d.configured ? html`<section class="block"><h2>Send a test</h2><form class="own" style="margin-top:16px" onSubmit=${async e => { e.preventDefault(); setSending(true); setSent(null); try { setSent(await api('email/test', { body: { to } })); } catch (x) { setSent({ bad: x.message }); } setSending(false); }}><label class="vh" for="testto">Send it to</label><input id="testto" class="box" type="email" required value=${to} onInput=${e => setTo(e.target.value)}/><${Btn} kind="edge" type="submit" busy=${sending}>Send<//></form>
      ${sent ? sent.ok ? html`<p class="fine" style="margin-top:14px"><${Glyph} kind="ok"/>Sent to ${to}.${sent.note ? ' ' + sent.note : ''}</p>` : html`<${Oops}>${sent.bad}<//>` : null}</section>` : null}${toast}`;
}

/* ---------------------------------------------------------------- activity, you */

function Activity() {
  const [rows, setRows] = useState(null), [more, setMore] = useState(true), [error, setError] = useState(null), [busy, setBusy] = useState(false);
  const load = async before => { setBusy(true); try { const r = await api('activity?limit=50' + (before ? '&before=' + before : '')); setRows(o => [...(before ? o : []), ...r]); setMore(r.length === 50); } catch (e) { setError(e); } setBusy(false); };
  useEffect(() => { load(); }, []);
  if (error) return html`<${Trouble} error=${error} retry=${() => { setError(null); load(); }}/>`;
  if (!rows) return html`<${Wait}/>`;
  return html`<h1 class="h1-work">Activity</h1><p class="lead" style="margin:14px 0 26px">Who did what, newest first.</p><ul class="rows activity">${rows.map(r => html`<li key=${r.id}><span class="soft">${cap(when(r.at, { short: true }))}</span><b>${r.who}</b><span class="addr">${r.run_id ? html`<a href=${'#/scan/' + r.run_id}>${r.text}</a>` : r.text}</span></li>`)}</ul>
    ${rows.length ? more ? html`<div class="more"><${Btn} kind="edge" busy=${busy} onClick=${() => load(rows[rows.length - 1].id)}>Show older<//></div>` : null : html`<p class="soft">Nothing has happened yet.</p>`}`;
}

function You() {
  const s = useSession(), [toast, say] = useToast();
  const n = useForm({ name: s.user.name }, async v => { const r = await api('me', { method: 'PATCH', body: v }); s.set(o => ({ ...o, user: { ...o.user, ...r.user } })); say('Saved'); });
  const p = useForm({ current: '', new: '' }, async v => { await api('me/password', { body: v }); p.setV({ current: '', new: '' }); say('Your password is changed'); });
  return html`<h1 class="h1-work">You</h1><p class="lead" style="margin:14px 0 30px">${s.user.email}, ${roleName(s.user.role).toLowerCase()}</p>
    <form class="long" onSubmit=${n.submit}><${Box} label="Name" required value=${n.v.name} set=${n.set('name')} error=${n.at('name')} help="Goes in the change log next to the fixes you approve."/><${Oops}>${n.rest}<//><div class="acts"><${Btn} kind="edge" type="submit" busy=${n.busy} disabled=${n.v.name === s.user.name}>Save<//></div></form>
    <section class="block"><h2>Password</h2><form class="long" style="margin-top:18px" onSubmit=${p.submit}><input type="hidden" autocomplete="username" value=${s.user.email}/><${Box} label="Current password" type="password" autocomplete="current-password" required value=${p.v.current} set=${p.set('current')} error=${p.at('current')}/><${Box} label="New password" type="password" autocomplete="new-password" required minlength="12" value=${p.v.new} set=${p.set('new')} error=${p.at('new')} help="At least 12 characters."/><${Oops}>${p.rest}<//><div class="acts"><${Btn} kind="edge" type="submit" busy=${p.busy}>Change it<//></div></form></section>
    <section class="block"><${Btn} kind="edge" onClick=${async () => { await api('logout', { method: 'POST' }).catch(() => {}); setAccessKey(''); location.hash = '/'; s.reload(); }}>Sign out<//></section>${toast}`;
}
