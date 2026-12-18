'use strict';
const $ = (selector) => document.querySelector(selector);
const escapeHTML = (value) => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function safeURL(value, email = false) {
  try { const u = new URL(value); return (['http:', 'https:'].includes(u.protocol) || (email && u.protocol === 'mailto:')) ? u.href : ''; } catch { return ''; }
}
function link(url, label, cls = '') {
  const safe = safeURL(url, true);
  return safe ? `<a class="${cls}" href="${escapeHTML(safe)}" target="_blank" rel="noopener noreferrer">${escapeHTML(label)} <span aria-hidden="true">↗</span></a>` : '';
}
function paragraphs(text) { return String(text || '').split(/\n\s*\n/).filter(Boolean).map(p => `<p>${escapeHTML(p)}</p>`).join(''); }
let data, people, labs, publications, view = 'labs';
const dialog = $('#profile-dialog');
function papersFor(record, type) {
  const ids = type === 'labs' ? record.leader_ids.flatMap(id => people.get(id)?.papers || []) : record.papers;
  return [...new Set(ids)].map(id => publications.get(id)).filter(Boolean).sort((a,b) => b.published_on.localeCompare(a.published_on) || a.openalex_id.localeCompare(b.openalex_id)).slice(0,5);
}
function termsFor(record, type, namespace) {
  const terms = new Map();
  papersFor(record, type).forEach(p => p.terms.filter(t => t.namespace === namespace).forEach(t => terms.set(t.label, t)));
  return [...terms.values()].sort((a,b) => a.label.localeCompare(b.label));
}
function badges(record, type, limit = 3) {
  const topics = termsFor(record, type, 'topic');
  return topics.length ? topics.slice(0,limit).map(t => `<span class="tag">${escapeHTML(t.label)}</span>`).join('') : '<span class="no-tags">Publication tags not yet collected</span>';
}
function summaryFor(record, type) {
  if (type === 'labs') return record.summary;
  return record.lab_ids.map(id => labs.get(id)?.summary).filter(Boolean).join('\n\n');
}
function headingFor(record, type) {
  return type === 'labs' ? record.research_title : record.position;
}
function render() {
  if (!data) return;
  const query = $('#search').value.trim().toLocaleLowerCase(), topic = $('#topic').value, mesh = $('#mesh').value;
  const matches = data[view].filter(r => {
    const names = view === 'labs' ? r.leader_ids.map(id => people.get(id)?.name).join(' ') : r.lab_ids.map(id => labs.get(id)?.name).join(' ');
    const text = [r.name, headingFor(r,view), summaryFor(r,view), names, ...['keyword','topic','mesh'].flatMap(ns => termsFor(r,view,ns).map(t => t.label))].join(' ').toLocaleLowerCase();
    return (!query || text.includes(query)) && (!topic || termsFor(r,view,'topic').some(t => t.label === topic)) && (!mesh || termsFor(r,view,'mesh').some(t => t.label === mesh));
  });
  $('#result-count').textContent = `${matches.length} ${view === 'labs' ? (matches.length === 1 ? 'lab' : 'labs') : (matches.length === 1 ? 'researcher' : 'researchers')}`;
  $('#results-panel').setAttribute('aria-labelledby', view === 'labs' ? 'labs-tab' : 'people-tab');
  $('#cards').innerHTML = matches.length ? matches.map((r, i) => {
    const papers = papersFor(r,view), summary = summaryFor(r,view);
    const byline = view === 'labs' ? r.leader_ids.map(id => people.get(id)?.name).filter(Boolean).join(' · ') : r.scope === 'lab_leader' ? r.lab_ids.map(id => labs.get(id)?.name).filter(Boolean).join(' · ') : 'Directory listing · no Genetics lab';
    return `<article class="card"><div class="card-meta"><span>${view === 'labs' ? 'RESEARCH GROUP' : r.scope === 'lab_leader' ? 'GROUP LEADER' : 'DIRECTORY RESEARCHER'}</span><span class="card-index">${String(i+1).padStart(2,'0')}</span></div><h3><button data-profile="${escapeHTML(r.id)}" data-type="${view}">${escapeHTML(r.name)}</button></h3><p class="byline">${escapeHTML(byline)}</p><p class="research-title">${escapeHTML(headingFor(r,view) || 'Research topic not yet collected')}</p><p class="card-summary">${escapeHTML(summary || 'A research summary has not been collected yet. Visit the official profile for more information.')}</p><div class="tags">${badges(r,view)}</div><div class="card-bottom"><span class="paper-count">${papers.length ? `${papers.length} collected papers` : 'Papers not yet collected'}</span><button class="open-profile" data-profile="${escapeHTML(r.id)}" data-type="${view}" aria-label="Explore ${escapeHTML(r.name)}">Explore <span aria-hidden="true">↗</span></button></div></article>`;
  }).join('') : '<div class="empty"><h3>No matching profiles</h3><p>Try another topic, clear a filter, or search by name. Profiles without collected papers do not yet have publication tags.</p><button class="primary-button" data-reset>Clear filters</button></div>';
}
function contactsHTML(contacts, fallback) {
  const email = contacts.filter(c => c.kind === 'email');
  return email.length ? email.map(c => link(`mailto:${c.value}`, c.value)).join('') : link(fallback, 'Contact via website');
}
function paperHTML(paper, record) {
  const access = paper.access;
  const links = new Map();
  if (paper.doi) links.set(`https://doi.org/${paper.doi.replace(/^https?:\/\/(?:dx\.)?doi\.org\//,'')}`, 'DOI / article');
  if (access.oa_url) links.set(access.oa_url, 'Open-access text');
  if (paper.pmid) links.set(/^https?:/.test(paper.pmid) ? paper.pmid : `https://pubmed.ncbi.nlm.nih.gov/${paper.pmid}/`, 'PubMed');
  if (paper.pmcid) links.set(/^https?:/.test(paper.pmcid) ? paper.pmcid : `https://pmc.ncbi.nlm.nih.gov/articles/${paper.pmcid}/`, 'PubMed Central');
  paper.locations.forEach(l => { if (!links.has(l.url)) links.set(l.url, `${l.kind === 'fulltext' ? 'Full text' : 'Article page'}${l.license ? ` · ${l.license}` : ''}`); });
  const author = paper.authorships.find(a => a.researcher_id === record.id);
  const terms = ['topic','mesh','keyword'].map(ns => {
    const distinct = new Map();
    paper.terms.filter(t => t.namespace === ns).forEach(t => {
      if (!distinct.has(t.label)) distinct.set(t.label, []);
      distinct.get(t.label).push(t);
    });
    return `<div class="paper-terms"><h5>${ns === 'mesh' ? 'MeSH terms' : ns === 'topic' ? 'Topics' : 'Keywords'}</h5><div class="tags">${distinct.size ? [...distinct].map(([label, sources]) => `<span class="tag ${ns === 'mesh' ? 'mesh-tag' : ''}" title="${escapeHTML(sources.map(s => s.source + (s.qualifiers.length ? ': ' + JSON.stringify(s.qualifiers) : '')).join('; '))}">${escapeHTML(label)}</span>`).join('') : '<span class="muted">Not supplied by the sources</span>'}</div></div>`;
  }).join('');
  return `<article class="paper"><div class="paper-meta"><span>${escapeHTML(paper.published_on)} · ${escapeHTML(paper.journal || 'Source not supplied')} · ${escapeHTML(paper.work_type)}</span><span class="access-badge ${access.is_oa ? 'is-open' : ''}">${access.is_oa ? 'Open access' : 'Public abstract'}${access.oa_status ? ' · '+escapeHTML(access.oa_status) : ''}</span></div><h4>${escapeHTML(paper.title)}</h4>${author ? `<p class="muted">Atlas PI authorship: ${escapeHTML(author.author_position || 'position unspecified')}${author.is_corresponding ? ' · Corresponding author' : ''}</p>` : ''}<div class="paper-links">${[...links].map(([url,label]) => link(url,label)).join('')}${link('https://openalex.org/'+paper.openalex_id,'OpenAlex record')}</div><details><summary>Read abstract & annotations</summary><div class="abstract">${paragraphs(paper.abstract)}</div><p class="source-note">Abstract: ${link(paper.abstract_source, paper.abstract_method.replaceAll('_',' '))}</p>${terms}</details></article>`;
}
function showProfile(id, type) {
  const r = (type === 'labs' ? labs : people).get(id);
  if (!r) return;
  const papers = papersFor(r,type), summary = summaryFor(r,type);
  const linkedPeople = type === 'labs' ? r.leader_ids.map(id => people.get(id)).filter(Boolean) : [r];
  const website = type === 'labs' ? r.website : r.official_profile;
  const sources = type === 'labs' ? r.summary_sources : r.lab_ids.flatMap(id => labs.get(id)?.summary_sources || []);
  const sourceURLs = [...new Set(sources.map(s => s.source_url).filter(Boolean))];
  const identities = linkedPeople.map(p => {
    const discovered = p.identity_discovery;
    const identifiers = new Map(p.identifiers.map(i => [i.scheme.toLowerCase(), i]));
    return `<section class="person-identity"><h4>${escapeHTML(p.name)}</h4><p class="muted">${escapeHTML(p.position || 'Position not recorded')}</p>${link(p.official_profile,'Official profile')}${['orcid','openalex'].map(scheme => {
      const canonical = identifiers.get(scheme), value = canonical?.value || discovered?.[scheme === 'openalex' ? 'openalex_id' : 'orcid'];
      if (!value) return '';
      const url = /^https?:/.test(value) ? value : scheme === 'orcid' ? `https://orcid.org/${value}` : `https://openalex.org/${value}`;
      return `<div class="identifier">${link(url, `${scheme === 'orcid' ? 'ORCID' : 'OpenAlex'}: ${value.split('/').pop()}`)}<small>${canonical ? `Database identifier · ${escapeHTML(canonical.verification_status)}` : `Read-only discovery${discovered.reference_status === 'match' ? ' · reference match' : ''}; not saved to database`}</small></div>`;
    }).join('')}</section>`;
  }).join('');
  $('#profile-content').innerHTML = `<div class="profile-heading"><p class="eyebrow">${type === 'labs' ? 'RESEARCH GROUP' : r.scope === 'lab_leader' ? 'GROUP LEADER' : 'DIRECTORY RESEARCHER'}</p><h2 id="profile-title">${escapeHTML(r.name)}</h2><p class="profile-topic">${escapeHTML(headingFor(r,type) || 'Research topic not yet collected')}</p></div><div class="profile-layout"><div class="profile-main">${type === 'researchers' && r.scope !== 'lab_leader' ? '<div class="inline-note">Listed in the Genetics people directory. No departmental lab is assigned in the reviewed collection; this may be an affiliate or teaching role.</div>' : ''}<h3>Research overview</h3><div class="research-summary">${summary ? paragraphs(summary) : '<p class="muted">Research summary not yet collected. Please see the official website.</p>'}</div>${sourceURLs.length ? `<details class="summary-evidence"><summary>Research summary sources (${sourceURLs.length})</summary>${sourceURLs.map(url => link(url,new URL(safeURL(url) || location.href).hostname)).join('')}${sources.map(s => `<p class="source-note">${escapeHTML(s.method)} · ${escapeHTML(s.observed_at?.slice(0,10) || '')}</p>`).join('')}</details>` : ''}${type === 'researchers' && r.background ? `<details class="biography"><summary>Background & biography</summary>${paragraphs(r.background)}</details>` : ''}<div class="section-heading"><h3>Recent collected papers</h3><span>${papers.length} / 5</span></div><p class="muted">Up to five papers from the current collected selection, newest first. These annotations describe papers; lab links are shown through their PIs.</p>${papers.length ? papers.map(p => paperHTML(p,r)).join('') : '<div class="empty-paper"><p>No papers have been collected for this PI yet.</p><p>Publication coverage is incomplete. This does not mean the researcher has no publications.</p></div>'}</div><aside class="profile-sidebar"><h3>At a glance</h3><dl><dt>Institution</dt><dd>University of Cambridge</dd><dt>Directory</dt><dd>Department of Genetics</dd>${type === 'labs' ? `<dt>Activity status</dt><dd>${escapeHTML(r.active_status.replaceAll('_',' '))}</dd>` : ''}<dt>Publications collected</dt><dd>${papers.length} of up to 5</dd></dl><div class="profile-contact">${link(website,type === 'labs' ? 'Visit lab website' : 'Visit official profile')}${contactsHTML(r.contacts || [],website)}</div>${type === 'labs' ? `<h3>Lab leadership</h3>${linkedPeople.map(p => `<button class="related-profile" data-profile="${escapeHTML(p.id)}" data-type="researchers">${escapeHTML(p.name)} ↗</button>`).join('')}` : r.lab_ids.length ? `<h3>Research groups</h3>${r.lab_ids.map(id => `<button class="related-profile" data-profile="${escapeHTML(id)}" data-type="labs">${escapeHTML(labs.get(id)?.name)} ↗</button>`).join('')}` : ''}<h3>Research topics</h3><div class="tags">${badges(r,type,20)}</div><h3>MeSH terms</h3><div class="tags">${termsFor(r,type,'mesh').map(t => `<span class="tag mesh-tag">${escapeHTML(t.label)}</span>`).join('') || '<p class="muted">Not yet collected</p>'}</div>${identities}</aside></div>`;
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
  $('#close-profile').focus();
}
function reset() { $('#search').value = ''; $('#topic').value = ''; $('#mesh').value = ''; render(); }
function setView(button) {
  view = button.dataset.view;
  document.querySelectorAll('[data-view]').forEach(b => { b.setAttribute('aria-selected',String(b === button)); b.tabIndex = b === button ? 0 : -1; });
  render();
}
document.addEventListener('click', event => {
  const target = event.target.closest('[data-profile]');
  if (target) showProfile(target.dataset.profile,target.dataset.type);
  if (event.target.closest('[data-reset]')) reset();
});
$('#close-profile').addEventListener('click', () => dialog.close());
dialog.addEventListener('click', e => { if (e.target === dialog) { const r = dialog.getBoundingClientRect(); if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) dialog.close(); } });
$('#reset').addEventListener('click', reset);
$('#search').addEventListener('input', render);
['topic','mesh'].forEach(id => $('#'+id).addEventListener('change', render));
document.querySelectorAll('[data-view]').forEach(button => {
  button.addEventListener('click', () => setView(button));
  button.addEventListener('keydown', e => { if (['ArrowLeft','ArrowRight','Home','End'].includes(e.key)) { e.preventDefault(); const next = e.key === 'Home' ? $('#labs-tab') : e.key === 'End' ? $('#people-tab') : button.id === 'labs-tab' ? $('#people-tab') : $('#labs-tab'); setView(next); next.focus(); } });
});
fetch('data/atlas.json').then(response => { if (!response.ok) throw new Error(`Snapshot request failed (${response.status})`); return response.json(); }).then(snapshot => {
  data = snapshot; people = new Map(data.researchers.map(r => [r.id,r])); labs = new Map(data.labs.map(r => [r.id,r])); publications = new Map(data.publications.map(r => [r.id,r]));
  const c = data.coverage;
  $('#stats').innerHTML = [[c.labs,'research groups'],[c.researchers,'listed researchers'],[c.unique_papers,'unique collected papers'],[`${c.leaders_with_papers}/${c.labs}`,'lab leaders with papers']].map(([n,label]) => `<div class="stat"><strong>${n}</strong><span>${label}</span></div>`).join('');
  $('#coverage').textContent = `Pilot coverage: ${c.summaries}/${c.labs} lab summaries. Five papers are available for ${c.leaders_with_papers} leaders; the remaining leaders’ papers are not yet collected. Topic and MeSH filters cover annotated papers only. Six directory researchers have no assigned Genetics lab.`;
  $('#lab-count').textContent = c.labs; $('#people-count').textContent = c.researchers;
  $('#snapshot-date').textContent = 'Snapshot built '+new Date(data.generated_at).toLocaleDateString('en-GB',{day:'numeric',month:'short',year:'numeric'});
  for (const ns of ['topic','mesh']) {
    const labels = [...new Set(data.publications.flatMap(p => p.terms.filter(t => t.namespace === ns).map(t => t.label)))].sort((a,b) => a.localeCompare(b));
    labels.forEach(label => { const option = document.createElement('option'); option.value = label; option.textContent = label; $('#'+ns).append(option); });
  }
  render();
}).catch(error => { $('#stats').textContent = 'Collection unavailable'; $('#error').hidden = false; $('#error').textContent = `${error.message}. Build the snapshot with scripts/build_demo.py and serve the web directory over HTTP.`; });
