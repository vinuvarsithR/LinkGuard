// The door: signing in, the first admin account, choosing a password from an invite, and the old single access key.
import { html, useState, useEffect, api, useLoad, useSession, setAccessKey } from '../lib.js';
import { Btn, Box, Oops, Wait } from '../ui.js';
import { Glyph } from '../line.js';
import { Word } from '../main.js';

export function Door({ invite, done }) {
  const s = useSession(), [lost, setLost] = useState(false);
  const what = invite ? html`<${Choose} token=${invite} done=${done}/>` : s && s.key_needed ? html`<${Key} done=${done}/>` : s && s.setup_needed ? html`<${FirstAdmin} done=${done}/>`
    : lost ? html`<${Lost} back=${() => setLost(false)}/>` : html`<${SignIn} done=${done} mail=${s && s.email_ready} lost=${() => setLost(true)}/>`;
  return html`<div class="sky full door"><header><div class="top"><${Word}/></div></header><main id="main" class="page"><div class="form">${what}</div>
    <div class="poster" aria-hidden="true">${['ok', 'broken', 'wrong', 'unknown', 'fixed'].map((k, i) => html`<div style=${`--i:${i}`}><${Glyph} kind=${k} w=${900} sw=${30}/></div>`)}</div></main></div>`;
}

/** A form that sends itself, and shows a problem next to the box it belongs to. */
export function useForm(first, send) {
  const [v, setV] = useState(first), [error, setError] = useState(null), [busy, setBusy] = useState(false);
  const set = k => x => { setV(o => ({ ...o, [k]: x })); setError(null); };
  const submit = async e => { if (e) e.preventDefault(); setBusy(true); setError(null); try { await send(v); } catch (err) { fail(err); } setBusy(false); };
  const fail = err => { setError(err); if (err.field) setTimeout(() => { const box = document.querySelector('.wrong-field .box'); if (box) box.focus(); }, 40); };
  const at = k => error && error.field === k ? error.message : '';
  return { v, set, setV, submit, busy, at, error, fail, rest: error && !(error.field in v) ? error.message : '' };
}

function SignIn({ done, mail, lost }) {
  const f = useForm({ email: '', password: '' }, async v => done(await api('login', { body: v })));
  useEffect(() => { document.title = 'Sign in – LinkGuard'; }, []);
  return html`<form onSubmit=${f.submit}><h1 class="h1-work">Sign in</h1><${Box} label="Email" type="email" autocomplete="username" required value=${f.v.email} set=${f.set('email')} error=${f.at('email')}/>
    <${Box} label="Password" type="password" autocomplete="current-password" required value=${f.v.password} set=${f.set('password')} error=${f.at('password')}/><${Oops}>${f.rest}<//>
    <div class="acts"><${Btn} kind="main big" type="submit" busy=${f.busy}>Sign in<//>${mail ? html`<button type="button" class="quiet" onClick=${lost}>Forgot your password?</button>` : null}</div>
    ${mail ? null : html`<p class="soft small">Forgot your password? Ask your admin for a new link.</p>`}</form>`;
}

function Lost({ back }) {
  const [sent, setSent] = useState(false), f = useForm({ email: '' }, async v => { await api('forgot-password', { body: v }); setSent(true); });
  if (sent) return html`<div><h1 class="h1-work">Check your email</h1><p class="lead">If ${f.v.email} has an account here, a link to choose a new password is on its way.</p><div class="acts"><${Btn} kind="edge" onClick=${back}>Back to sign in<//></div></div>`;
  return html`<form onSubmit=${f.submit}><h1 class="h1-work">Forgot your password?</h1><p class="lead">We send you a link to choose a new one.</p><${Box} label="Email" type="email" autocomplete="username" required value=${f.v.email} set=${f.set('email')} error=${f.at('email')}/><${Oops}>${f.rest}<//>
    <div class="acts"><${Btn} kind="main big" type="submit" busy=${f.busy}>Send the link<//><button type="button" class="quiet" onClick=${back}>Back to sign in</button></div></form>`;
}

export function FirstAdmin({ done, laptop }) {
  const f = useForm({ name: '', email: '', password: '', ...(laptop ? {} : { code: '' }) }, async v => done(await api('first-admin', { body: v })));
  useEffect(() => { document.title = 'Set up logins – LinkGuard'; }, []);
  return html`<form onSubmit=${f.submit}><h1 class="h1-work">${laptop ? 'Set up logins' : 'Create the first admin'}</h1><p class="lead">${laptop ? 'From then on, everyone signs in with their own name, and every approved fix carries it.' : 'This account can invite everyone else.'}</p>
    <${Box} label="Your name" autocomplete="name" required value=${f.v.name} set=${f.set('name')} error=${f.at('name')}/><${Box} label="Email" type="email" autocomplete="username" required value=${f.v.email} set=${f.set('email')} error=${f.at('email')}/>
    <${Box} label="Password" type="password" autocomplete="new-password" required minlength="12" value=${f.v.password} set=${f.set('password')} error=${f.at('password')} help="At least 12 characters. A few words in a row work well."/>
    ${laptop ? null : html`<${Box} label="Setup code" required autocomplete="off" value=${f.v.code} set=${f.set('code')} error=${f.at('code')} help="LinkGuard printed it in the window it was started from."/>`}<${Oops}>${f.rest}<//>
    <div class="acts"><${Btn} kind="main big" type="submit" busy=${f.busy}>Create the account<//></div></form>`;
}

function Choose({ token, done }) {
  const who = useLoad('invite/' + encodeURIComponent(token)), f = useForm({ password: '' }, async v => done(await api('invite/' + encodeURIComponent(token), { body: v })));
  useEffect(() => { document.title = 'Choose a password – LinkGuard'; }, []);
  if (who.error) return html`<div><h1 class="h1-work">This link has run out.</h1><p class="lead">${who.error.status === 404 ? 'It was used already or is too old. Ask your admin for a new one.' : who.error.message}</p><div class="acts"><${Btn} kind="edge" onClick=${() => { history.replaceState(null, '', '/'); location.reload(); }}>Go to sign in<//></div></div>`;
  if (!who.data) return html`<${Wait}/>`;
  return html`<form onSubmit=${f.submit}><h1 class="h1-work">${who.data.purpose === 'reset' ? 'Choose a new password' : `Welcome, ${who.data.name.split(' ')[0]}`}</h1><p class="lead">${who.data.purpose === 'reset' ? `For ${who.data.email}.` : `Choose a password for ${who.data.email} and you are in.`}</p>
    <input type="hidden" autocomplete="username" value=${who.data.email}/><${Box} label="Password" type="password" autocomplete="new-password" required minlength="12" value=${f.v.password} set=${f.set('password')} error=${f.at('password')} help="At least 12 characters. A few words in a row work well."/><${Oops}>${f.rest}<//>
    <div class="acts"><${Btn} kind="main big" type="submit" busy=${f.busy}>Save and go in<//></div></form>`;
}

function Key({ done }) {
  const f = useForm({ key: '' }, async v => { setAccessKey(v.key.trim()); try { await api('setup'); } catch (e) { setAccessKey(''); throw e.status === 401 ? Object.assign(new Error('That key is not right.'), { field: 'key' }) : e; } done(); });
  return html`<form onSubmit=${f.submit}><h1 class="h1-work">Access key</h1><p class="lead">This LinkGuard is shared and asks for its key once. Whoever set up the server has it.</p><${Box} label="Key" type="password" autocomplete="off" required value=${f.v.key} set=${f.set('key')} error=${f.at('key')}/><${Oops}>${f.rest}<//>
    <div class="acts"><${Btn} kind="main big" type="submit" busy=${f.busy}>Go in<//></div></form>`;
}
