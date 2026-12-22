// Start a scan: a folder on this computer, dropped files, a connected library, or the sample documents.
import { html, useState, useEffect, useRef, api, go, query, useLoad, useSession, here, many, when, cap } from '../lib.js';
import { Btn, Dialog, Icon, Oops, Tick, Wait } from '../ui.js';
import { Glyph, MiniLine, states } from '../line.js';
import { Top } from '../main.js';

const LEGEND = [['ok', 'Works'], ['broken', 'The page is gone'], ['wrong', 'Opens, but it is the wrong page'], ['unknown', 'Can’t be checked, for example behind a login'], ['fixed', 'Fixed by LinkGuard']];

export function NewScan({ first }) {
  const s = useSession();
  const [path, setPath] = useState(''), [quiet, setQuiet] = useState(!!s.setup.private);
  const [busy, setBusy] = useState(''), [error, setError] = useState(''), [picking, setPicking] = useState(false), [over, setOver] = useState(false);
  const files = useRef(), box = useRef();
  const past = useLoad(first ? null : 'history?limit=200');
  const links = useLoad(s.has.connections && s.can.scan ? 'connections' : null);
  useEffect(() => { document.title = 'New scan – LinkGuard'; if (!first && box.current) box.current.focus(); }, []);

  const start = async (what, body) => {
    setBusy(what); setError('');
    try { go('/scan/' + (await api('run', { body: { private: quiet, ...body } })).run_id); } catch (e) { setError(e.message); setBusy(''); if (what === 'folder') box.current.focus(); }
  };
  const folder = p => { if (!p.trim()) { setError('Type the address of a folder, or press Browse to pick one.'); box.current.focus(); return; } start('folder', { mode: 'live', folder: p.trim().replace(/^"|"$/g, '') }); };
  const send = async list => {
    if (!list.length) return;
    setBusy('files'); setError('');
    try {
      const form = new FormData();
      for (const f of list) form.append('files', f);
      const up = await api('upload', { form });
      await start('files', { mode: 'live', folder: up.folder });
    } catch (e) { setError(e.message); setBusy(''); }
  };
  const drop = {
    onDragOver: e => { e.preventDefault(); setOver(true); }, onDragLeave: e => { if (!e.currentTarget.contains(e.relatedTarget)) setOver(false); },
    onDrop: e => { e.preventDefault(); setOver(false); send([...e.dataTransfer.files]); },
  };

  if (!s.can.scan) return html`<div class="sky full"><${Top} at="new" ground=""/><main id="main" class="page hero"><h1>${first ? 'No scans yet.' : 'You can read, not scan.'}</h1><p class="lead">${first ? 'As soon as a reviewer or an admin scans a folder, the result shows here.' : 'Starting a scan needs the reviewer role. An admin can give it to you.'}</p></main></div>`;

  const pick = html`<form class="pick" onSubmit=${e => { e.preventDefault(); folder(path); }}>
    <label class="vh" for="folder">Folder to scan</label>
    <input id="folder" ref=${box} class="box" value=${path} onInput=${e => { setPath(e.target.value); setError(''); }} placeholder=${s.setup.windows === false ? '/srv/documents' : 'D:\\Shared\\Policies'} spellcheck="false" autocomplete="off" aria-describedby="folder-oops"/>
    <button type="button" class="quiet browse" onClick=${() => setPicking(true)}>Browse</button>
    <${Btn} type="submit" kind="main" busy=${busy === 'folder'} disabled=${!!busy}>Scan this folder<//>
  </form>
  <div id="folder-oops"><${Oops}>${error}<//></div>`;
  const others = html`<p class="others">or <button class="quiet" disabled=${!!busy} onClick=${() => files.current.click()}>${busy === 'files' ? 'sending the files…' : 'choose files'}</button> ${first ? html`or <button class="quiet" disabled=${!!busy} onClick=${() => start('demo', { mode: 'demo' })}>try it on two sample documents</button>` : null}</p>
    <input ref=${files} type="file" multiple hidden accept=${(s.setup.formats || []).join(',')} onChange=${e => { send([...e.target.files]); e.target.value = ''; }}/>`;
  const secret = html`<${Tick} checked=${quiet} set=${setQuiet} help=${`Nothing is sent to archive.org or any other outside service. Links are compared with the copies saved on ${here(s)}.`}>Keep this scan private<//>`;
  const dialog = picking ? html`<${Folders} start=${path} onClose=${() => setPicking(false)} onPick=${p => { setPath(p); setError(''); setPicking(false); }}/>` : null;
  const curtain = over ? html`<div class="curtain sky"><svg width="220" height="40" viewBox="0 0 220 40" fill="none" stroke-width="20" stroke-linecap="round"><path class="k-ok" d="M10 20H210"/></svg><h2>Drop them to check their links</h2></div>` : null;

  if (first) return html`<div class="sky full" ...${drop}><${Top} bare ground=""/>
    <main id="main" class="page welcome"><div class="say"><h1>Find the dead links in your documents.</h1>
      <p class="lead">Choose a folder. LinkGuard opens every link in it, shows which ones broke or now lead somewhere else, and offers a checked replacement for you to approve.</p>
      ${pick}${others}${secret}</div>
      <dl class="poster">${LEGEND.map(([k, t], i) => html`<div style=${`--i:${i}`}><dt>${t}</dt><dd aria-hidden="true"><${Glyph} kind=${k} w=${900} sw=${26}/></dd></div>`)}</dl></main>${dialog}${curtain}</div>`;

  const seen = new Map();
  for (const r of (past.data && past.data.rows) || []) if (r.source.type !== 'upload' && r.source.type !== 'demo' && !seen.has(r.source.id)) seen.set(r.source.id, r);
  return html`<div class="full" ...${drop}><div class="sky"><${Top} at="new" ground=""/>
    <main id="main" class="page newscan"><h1 class="h1-work">Scan a folder</h1>${pick}${others}${secret}</main></div>
    <div class="page">
      ${links.data && links.data.length ? html`<section class="block"><h2>Connected libraries</h2><ul class="rows again">${links.data.map(c => html`<li><div class="grow"><h3>${c.name}</h3><p class="soft small">${c.error ? c.error : c.place}</p></div>
        <span class="soft small wide-only">${c.files ? many(c.files, 'file') : ''}</span><${Btn} kind="edge slim" busy=${busy === 'c' + c.id} disabled=${!!busy} onClick=${() => start('c' + c.id, { mode: 'connection', connection_id: c.id })}>Scan<//></li>`)}</ul></section>` : null}
      ${seen.size ? html`<section class="block"><h2>Scanned before</h2><ul class="rows again">${[...seen.values()].slice(0, 12).map(r => html`<li><div class="grow"><h3 class="clip">${r.source.name}</h3><p class="soft small clip" title=${r.source.path}>${r.source.path || r.source.name}</p></div>
        <span class="wide-only"><${MiniLine} counts=${states(r)} w=${240}/></span><span class="soft small when wide-only">${cap(when(r.at, { short: true }))}</span>
        <${Btn} kind="edge slim" busy=${busy === r.id} disabled=${!!busy} onClick=${() => start(r.id, r.source.connection_id ? { mode: 'connection', connection_id: r.source.connection_id } : { mode: 'live', folder: r.source.path })}>Scan again<//></li>`)}</ul></section>` : null}
      <section class="block"><h2>Sample documents</h2><div class="again-one"><p class="soft">Two made-up documents and a small made-up website with one example of every problem. Works without internet.</p>
        <${Btn} kind="edge slim" busy=${busy === 'demo'} disabled=${!!busy} onClick=${() => start('demo', { mode: 'demo' })}>Scan the samples<//></div></section>
    </div>${dialog}${curtain}</div>`;
}

/** Pick a folder on the computer LinkGuard runs on. (A browser cannot tell a page where a folder is, so we ask the server.) */
export function Folders({ start, onClose, onPick }) {
  const [at, setAt] = useState(start || '');
  const { data, error, loading } = useLoad('folders' + query({ path: at }), []);
  const [fellBack, setFell] = useState(false);
  useEffect(() => { if (error && at && !data && !fellBack) { setFell(true); setAt(''); } }, [error]);
  const top = useRef();
  useEffect(() => { if (top.current) top.current.scrollTop = 0; }, [data && data.path]);
  const crumbs = [];
  if (data && data.path) {
    const sep = data.path.includes('\\') ? '\\' : '/', bits = data.path.split(sep).filter(Boolean);
    let p = data.path.startsWith('/') ? '/' : data.path.startsWith('\\\\') ? '\\\\' : '';
    bits.forEach((b, i) => { p += (i ? sep : '') + b; crumbs.push([b, sep === '\\' && i === 0 && !data.path.startsWith('\\\\') ? p + '\\' : p]); });
  }
  return html`<${Dialog} title="Pick a folder" onClose=${onClose}>
    <div class="crumbs"><button class="quiet" onClick=${() => setAt('')}>Places</button>${crumbs.map(([n, p], i) => html`<${Icon} name="next" size=${14}/>${i === crumbs.length - 1 ? html`<b>${n}</b>` : html`<button class="quiet" onClick=${() => setAt(p)}>${n}</button>`}`)}</div>
    <div class="folders" ref=${top}>${error && !data ? html`<${Oops}>${error.message}<//>` : !data ? html`<${Wait}/>` : data.folders.length ? html`<ul class=${loading ? 'dim' : ''}>${data.folders.map(f => html`<li key=${f.path}><button onClick=${() => setAt(f.path)}><${Icon} name="folder"/><span class="clip">${f.name}</span><${Icon} name="next" size=${16}/></button></li>`)}</ul>`
      : html`<p class="soft" style="padding:20px 8px">No folders inside this one.</p>`}</div>
    <div class="dlg-foot"><p class="soft small">${data && data.path ? (data.documents ? `${many(data.documents, 'document')} here, and any in the folders inside.` : 'No documents directly here. Folders inside are searched too.') : 'Open the place where the documents are kept.'}</p>
      <${Btn} kind="main" disabled=${!data || !data.path} onClick=${() => onPick(data.path)}>Choose this folder<//></div><//>`;
}
