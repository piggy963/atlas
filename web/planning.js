'use strict';
// Small, dependency-free Markdown viewer. Source HTML is always escaped, never executed.
const escapeText = value => value.replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function inline(text) {
  const tokens = [];
  const store = html => { tokens.push(html); return `\u0000${tokens.length-1}\u0000`; };
  let value = escapeText(text).replace(/`([^`]+)`/g, (_, code) => store(`<code>${code}</code>`));
  value = value.replace(/\[([^\]]+)\]\(([^\s)]+)\)/g, (_, label, href) => {
    // Already escaped attribute value; allow only public web links and fragment anchors.
    if (!/^https?:\/\//i.test(href) && !/^#[\w-]+$/.test(href)) return label;
    return store(`<a href="${href}" target="_blank" rel="noopener noreferrer">${label}</a>`);
  });
  value = value.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>').replace(/\*([^*\n]+)\*/g, '<em>$1</em>');
  return value.replace(/\u0000(\d+)\u0000/g, (_, i) => tokens[Number(i)]);
}
function renderMarkdown(markdown) {
  const lines = markdown.replace(/\r/g,'').split('\n'), output = [];
  let paragraph = [], list = null, code = null;
  function flushParagraph() { if (paragraph.length) { output.push(`<p>${inline(paragraph.join(' '))}</p>`); paragraph = []; } }
  function closeList() { if (list) { output.push(`</${list}>`); list = null; } }
  function flush() { flushParagraph(); closeList(); }
  function cells(line) { return line.trim().replace(/^\||\|$/g,'').split('|').map(s => s.trim()); }
  for (let i=0; i<lines.length; i++) {
    const line = lines[i];
    if (/^\s*```/.test(line)) {
      if (code !== null) { output.push(`<pre><code>${escapeText(code.join('\n'))}</code></pre>`); code = null; }
      else { flush(); code = []; }
      continue;
    }
    if (code !== null) { code.push(line); continue; }
    if (!line.trim()) { flush(); continue; }
    const heading = line.match(/^\s{0,3}(#{1,6})\s+(.+)/);
    if (heading) { flush(); const level = heading[1].length; output.push(`<h${level}>${inline(heading[2])}</h${level}>`); continue; }
    if (line.includes('|') && i+1<lines.length && /^\s*\|?\s*:?-{3,}/.test(lines[i+1])) {
      flush(); const headers = cells(line); i++;
      let table = '<div class="table-wrap"><table><thead><tr>'+headers.map(c => `<th>${inline(c)}</th>`).join('')+'</tr></thead><tbody>';
      while (i+1<lines.length && lines[i+1].trim() && lines[i+1].includes('|')) { i++; table += '<tr>'+cells(lines[i]).map(c => `<td>${inline(c)}</td>`).join('')+'</tr>'; }
      output.push(table+'</tbody></table></div>'); continue;
    }
    const item = line.match(/^\s*(?:([-+*])|\d+[.)])\s+(.+)/);
    if (item) { flushParagraph(); const type = item[1] ? 'ul' : 'ol'; if (list !== type) { closeList(); output.push(`<${type}>`); list = type; } output.push(`<li>${inline(item[2])}</li>`); continue; }
    if (/^\s*>\s?/.test(line)) { flush(); output.push(`<blockquote>${inline(line.replace(/^\s*>\s?/,''))}</blockquote>`); continue; }
    if (/^\s*(---+|\*\*\*+)\s*$/.test(line)) { flush(); output.push('<hr>'); continue; }
    closeList(); paragraph.push(line.trim());
  }
  flush(); if (code !== null) output.push(`<pre><code>${escapeText(code.join('\n'))}</code></pre>`);
  return output.join('\n');
}
fetch('data/planning.md').then(r => { if (!r.ok) throw new Error(`Document request failed (${r.status})`); return r.text(); }).then(text => {
  document.querySelector('#document').innerHTML = renderMarkdown(text);
}).catch(error => { document.querySelector('#document').textContent = `${error.message}. Build the demo snapshot and serve the web directory over HTTP.`; });
