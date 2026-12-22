// Fixes that were made, and who or what stood behind each: the rules, the match model, the search model, or a person.
import { html, useSession, here, cut, cap, when, many, nameUrl, shortUrl, isArchive } from '../lib.js';
import { Backed, WHO } from '../ui.js';
import { Glyph } from '../line.js';

export function Ledger({ rows, models, library }) {
  const s = useSession(), off = models && (!models.verifier || !models.retriever);
  return html`<div class="scroll-x"><table class="ledger"><thead><tr><th>Link</th><th>Rules</th><th>${WHO.match}</th><th>${WHO.search}</th><th>Approved</th></tr></thead>
    <tbody>${rows.map((f, i) => html`<tr key=${i}><td><div class="with-sign"><span class="sign"><${Glyph} kind="fixed"/></span><div class="min"><b>${f.text || shortUrl(f.old)}</b>
        <div class=${'soft small addr' + (isArchive(f.new) ? '' : ' url')}>now ${isArchive(f.new) ? 'a s' + nameUrl(f.new).slice(1) : cut(nameUrl(f.new))}</div><div class="soft small addr">${library && f.library ? f.library + ' / ' : ''}${cut(f.doc)}${f.docs > 1 ? ` and ${many(f.docs - 1, 'other document')}` : ''}</div></div></div></td>
      <td><${Backed} by=${f.backing} who="rules"/></td><td><${Backed} by=${f.backing} who="match"/></td><td><${Backed} by=${f.backing} who="search"/></td>
      <td>${f.by}<div class="soft small">${cap(when(f.at, { short: true }))}</div></td></tr>`)}</tbody></table></div>
    ${off ? html`<p class="soft small" style="margin-top:14px;max-width:46em">${!models.verifier && !models.retriever ? `The two trained models are not running on ${here(s)}, so these fixes rest on the rules and the person who approved them.` : `The ${models.verifier ? 'search' : 'match'} model is not running on ${here(s)}.`} <a href="#/settings/computer">See why</a></p>` : null}`;
}
