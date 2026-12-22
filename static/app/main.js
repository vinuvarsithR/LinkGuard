// Start here: who is using LinkGuard, which screen the address asks for, and the bar at the top.
import { html, render, useState, useEffect, useMemo, useRef, api, useRoute, landOnPage, Session, useSession, whenSignedOut, remember } from './lib.js';
import { Trouble, Wait } from './ui.js';
import { Overview } from './screens/overview.js';
import { NewScan } from './screens/newscan.js';
import { Scan } from './screens/scan.js';
import { Scans } from './screens/scans.js';
import { Schedules } from './screens/schedules.js';
import { Settings } from './screens/settings.js';
import { Door } from './screens/door.js';

const ALL = { scan: true, approve: true, schedule: true, manage: true };
const LAPTOP = { login_required: false, setup_needed: false, user: null, can: ALL, email_ready: false, plain: true };

export const Word = () => html`<a class="word" href="#/" aria-label="LinkGuard, overview">Link<i></i>Guard</a>`;

export function Top({ at, ground = 'white', bare, children }) {
  const s = useSession();
  const tab = (name, href, label) => html`<a href=${href} aria-current=${at === name ? 'page' : undefined}>${label}</a>`;
  return html`<header class=${ground}><div class="top">
    <${Word}/>
    ${bare ? null : html`<nav aria-label="Main">${tab('overview', '#/', 'Overview')}${tab('scans', '#/scans', 'Scans')}${s.has.schedules ? tab('schedules', '#/schedules', 'Schedules') : null}</nav>`}
    <span class="gap"></span>
    <a class="aside" href="#/settings" aria-current=${at === 'settings' ? 'page' : undefined}>Settings</a>
    ${s.user && s.login_required ? html`<a class="aside" href="#/settings/you">${s.user.name}</a>` : null}
    ${bare || !s.can.scan ? null : html`<a class="btn main" href="#/new" aria-current=${at === 'new' ? 'page' : undefined}>New scan</a>`}
  </div>${children}</header>`;
}

function App() {
  const [session, setSession] = useState(null), [setup, setSetup] = useState(null), [down, setDown] = useState(null);
  const route = useRoute(), moved = useRef(false);

  const load = async () => {
    setDown(null);
    let s;
    try { s = await api('session'); } catch (e) {
      if (e.status === 404 || e.status === 405) s = LAPTOP;                       // a LinkGuard without logins
      else if (e.status === 401) { setSession({ ...LAPTOP, key_needed: true }); return; }
      else { setDown(e); return; }
    }
    setSession(s);
    if (!s.login_required || s.user) {
      try { setSetup(await api('setup')); } catch (e) { if (e.status === 401) setSession({ ...s, key_needed: s.plain, user: null, login_required: !s.plain }); else setDown(e); }
    }
  };
  useEffect(() => { load(); whenSignedOut(() => setSession(s => s && (s.plain ? { ...s, key_needed: true } : { ...s, user: null, login_required: true }))); }, []);
  useEffect(() => { scrollTo(0, 0); if (moved.current) return landOnPage(); moved.current = true; }, [route.parts.slice(0, 3).join('/')]);

  const value = useMemo(() => session && ({ ...session, setup: setup || {}, reload: load, set: setSession,
    has: { schedules: !session.plain, people: !session.plain, connections: !session.plain, email: !session.plain, activity: !session.plain },
    reviewer: session.login_required && session.user ? session.user.name : remember.get('reviewer', '') }), [session, setup]);

  if (down) return html`<main class="white page" style="padding-top:12vh"><${Trouble} error=${down} retry=${load}/></main>`;
  if (!session) return html`<${Wait}/>`;
  const invite = new URLSearchParams(location.search).get('invite');
  if (invite || session.setup_needed || session.key_needed || (session.login_required && !session.user)) {
    return html`<${Session.Provider} value=${value}><${Door} invite=${invite} done=${s => { if (invite) history.replaceState(null, '', '/'); s ? (setSession(s), api('setup').then(setSetup)) : load(); }}/><//>`;
  }
  if (!setup) return html`<${Wait}/>`;

  const [first, second, ...rest] = route.parts;
  const screen = first === 'new' ? html`<${NewScan}/>` : first === 'scan' && second ? html`<${Scan} key=${second} id=${second} view=${rest[0] || ''} query=${route.query}/>`
    : first === 'scans' ? html`<${Scans} query=${route.query}/>` : first === 'schedules' ? html`<${Schedules} which=${second} query=${route.query}/>`
    : first === 'settings' ? html`<${Settings} part=${second} rest=${rest}/>` : first ? html`<${Lost}/>` : html`<${Overview}/>`;
  return html`<${Session.Provider} value=${value}><a class="skip" href="#main" onClick=${e => { e.preventDefault(); const m = document.querySelector('main'); if (m) { m.tabIndex = -1; m.focus(); } }}>Skip to the page</a>${screen}<//>`;
}

function Lost() {
  return html`<${Top}/><main class="page" style="padding-top:10vh"><${Trouble} title="A broken link, here of all places" error=${{ message: 'LinkGuard has no page at this address.' }} way=${['#/', 'Go to the overview']}/></main>`;
}

// Alert emails link to /?run=ID. From here on it is an ordinary address, so it is still there after signing in.
const run = new URLSearchParams(location.search).get('run');
if (run) history.replaceState(null, '', `${location.pathname}#/scan/${encodeURIComponent(run)}`);

render(html`<${App}/>`, document.getElementById('app'));
