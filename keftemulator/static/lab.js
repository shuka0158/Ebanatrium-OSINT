"use strict";
/* Lab tools + global search. Relies on app.js globals ($, $$, esc, api, toast, CASES, refreshCaseLists, openScan, openCase, showPage)
   and window.EBUI from imgmeta.js. Every server/page-supplied string goes through esc(). */
(() => {
  const { kv, bytes, fmtVal, findings, tagsBlock, bindCommon, saveBox, bindSave } = window.EBUI;
  const post = (url, body) => api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const load = (el, msg) => { el.innerHTML = `<div class="card im-card"><p class="muted">${esc(msg)}</p></div>`; };
  const fail = (el, e) => { el.innerHTML = `<div class="card im-card"><p class="err">${esc(e.message || e)}</p></div>`; };
  const card = (title, body, wide) => `<div class="card im-card${wide ? " wide" : ""}"><h4>${title}</h4>${body}</div>`;
  const chips = arr => (arr || []).map(x => `<span class="chip">${esc(x)}</span>`).join(" ") || `<span class="muted">none</span>`;
  const link = (u, t) => /^https?:\/\//i.test(u || "") ? `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">${esc(t || u)}</a>` : esc(t || u || "");
  const table = (head, rows) => `<table class="tbl"><thead><tr>${head.map(h => `<th>${esc(h)}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table>`;

  // ------------------------------------------------------------------ tabs
  let sunMap = null;
  $$(".labtab").forEach(b => b.onclick = () => {
    $$(".labtab").forEach(x => x.classList.toggle("active", x === b));
    $$(".labpane").forEach(p => p.classList.toggle("active", p.id === "lab-" + b.dataset.lab));
    if (b.dataset.lab === "timeline") fillTlCases();
    if (b.dataset.lab === "sun") ensureSunMap();
  });

  // ------------------------------------------------------------------ documents
  const docOut = $("#docOut");
  function renderDoc(d, host) {
    const det = d.detail || {}, cards = [];
    cards.push(card("File", kv({ name: d.file.name, size: bytes(d.file.size), type: d.doctype, tags_found: d.tag_count, ...d.file.hashes }, true)));
    cards.push(findings(d.findings));
    if (Object.keys(d.summary).length) cards.push(card("Key facts", kv(d.summary)));
    if (det.revisions && det.revisions.length > 1) {
      cards.push(card(`Saved revisions (${det.revision_count})`, `<p class="muted"><small>Each save that was appended to the file is still inside it.</small></p>` +
        table(["Rev", "Size", "Title", "Author", "Modified", "Producer"], det.revisions.map(r => { const m = r.meta || {};
          return `<tr><td>${r.index}</td><td>${bytes(r.bytes)}</td><td>${esc(m.Title || "")}</td><td>${esc(m.Author || "")}</td><td>${esc(m.ModifyDate || "")}</td><td>${esc(m.Producer || "")}</td></tr>`; })), true));
    }
    if (det.text_removed_later && det.text_removed_later.length) cards.push(card(`Text present in earlier revisions but NOT in the final version (${det.text_removed_later.length})`,
      `<pre class="im-ocr">${esc(det.text_removed_later.join("\n"))}</pre><p class="muted"><small>Deleted or "redacted" text that is still recoverable from the file.</small></p>`, true));
    if (det.text_added_later && det.text_added_later.length && det.revision_count > 1) cards.push(card("Text added by later revisions", `<pre class="im-ocr">${esc(det.text_added_later.join("\n"))}</pre>`));
    if (det.tracked_changes && Object.keys(det.tracked_changes).length) cards.push(card("Tracked changes by author", table(["Author", "Changes", "First", "Last"],
      Object.entries(det.tracked_changes).map(([a, v]) => `<tr><td>${esc(a)}</td><td>${v.count}</td><td>${esc(v.first || "")}</td><td>${esc(v.last || "")}</td></tr>`))));
    if (det.comment_authors && Object.keys(det.comment_authors).length) cards.push(card("Comment authors", kv(det.comment_authors)));
    if (det.external && det.external.length) cards.push(card("External links / linked files", table(["Type", "Target"], det.external.map(e => `<tr><td>${esc(e.type)}</td><td class="mono">${esc(e.target)}</td></tr>`)), true));
    if (det.media_leaks && det.media_leaks.length) cards.push(card("Metadata inside embedded pictures", det.media_leaks.map(m => `<p><b>${esc(m.file)}</b></p>${kv(m.tags)}`).join(""), true));
    if (det.hidden_sheets && det.hidden_sheets.length) cards.push(card("Hidden sheets", table(["Sheet", "State"], det.hidden_sheets.map(h => `<tr><td>${esc(h.sheet)}</td><td>${esc(h.state)}</td></tr>`))));
    if (det.custom_props && Object.keys(det.custom_props).length) cards.push(card("Custom properties", kv(det.custom_props)));
    if (det.keywords && Object.keys(det.keywords).length) cards.push(card("PDF keywords", kv(det.keywords) + (det.uris && det.uris.length ? `<p><b>URIs</b></p>${kv(Object.fromEntries(det.uris.map((u, i) => ["#" + (i + 1), u])), true)}` : "")));
    if (det.indicators && det.indicators.length) cards.push(card("Indicators found in text", kv(Object.fromEntries(det.indicators.map((x, i) => [x.kind + " " + (i + 1), x.value])), true), true));
    if (det.text_sample) cards.push(card("Text sample", `<pre class="im-ocr">${esc(det.text_sample)}</pre><small class="muted">${det.text_chars} characters of extractable text${det.embedded_images ? `, ${det.embedded_images} embedded image(s)` : ""}</small>`, true));
    if (det.titles_of_parts && det.titles_of_parts.length) cards.push(card("Parts / sheet names", chips(det.titles_of_parts)));
    cards.push(saveBox(d.token));
    if (d.notes.length) cards.push(card("ExifTool notes", `<pre style="white-space:pre-wrap;margin:0">${esc(d.notes.join("\n"))}</pre>`, true));
    host.innerHTML = `<div class="im-grid">${cards.join("")}</div>${tagsBlock(d)}`;
    bindCommon(host); bindSave(host);
  }
  window.EBUI.renderDoc = renderDoc;

  async function runDoc(file) {
    load(docOut, `Analysing ${file.name}…`);
    try {
      const fd = new FormData(); fd.append("file", file);
      const r = await fetch("/api/lab/doc", { method: "POST", body: fd });
      if (r.status === 401) { location.href = "/login"; return; }
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(j.error || (r.status === 413 ? "file too large (40 MB max)" : r.statusText));
      renderDoc(j, docOut);
    } catch (e) { fail(docOut, e); }
  }
  $("#docBtn").onclick = () => $("#docFile").click();
  $("#docFile").onchange = e => { if (e.target.files[0]) runDoc(e.target.files[0]); e.target.value = ""; };
  const dd = $("#docDrop");
  ["dragenter", "dragover"].forEach(ev => dd.addEventListener(ev, e => { e.preventDefault(); dd.classList.add("over"); }));
  ["dragleave", "drop"].forEach(ev => dd.addEventListener(ev, e => { e.preventDefault(); dd.classList.remove("over"); }));
  dd.addEventListener("drop", e => { if (e.dataTransfer.files[0]) runDoc(e.dataTransfer.files[0]); });
  dd.onclick = () => $("#docFile").click();

  // ------------------------------------------------------------------ link analyzer
  $("#linkForm").onsubmit = async e => {
    e.preventDefault();
    const out = $("#linkOut"), url = $("#linkUrl").value.trim();
    if (!url) return;
    load(out, "Following redirects and inspecting the page…");
    try { renderLink(await post("/api/lab/link", { url }), out); } catch (err) { fail(out, err); }
  };
  function renderLink(d, host) {
    const cards = [], r = d.risk || { level: "unknown", reasons: [], score: 0 };
    cards.push(card("Verdict", `<p><span class="im-lvl ${r.level === "high" ? "high" : r.level === "medium" ? "med" : r.level === "low" ? "low" : "info"}">${esc(r.level)} risk</span> <small class="muted">score ${r.score}</small></p>` +
      (d.error ? `<p class="err">${esc(d.error)}</p>` : "") + (r.reasons.length ? r.reasons.map(x => `<div class="im-find"><span class="im-lvl info">+${x.points}</span><div>${esc(x.why)}</div></div>`).join("") : `<p class="muted">Nothing suspicious found by the heuristics (not a guarantee).</p>`) +
      kv({ final_url: d.final_url, status: d.status, final_host: d.final_host, redirects: d.redirects, shortener: d.is_shortener ? "yes" : "", download: d.download ? "yes" : "", tls_error: d.tls_error }, true), true));
    if (d.clean_url && d.tracking && d.tracking.length) cards.push(card("Tracking parameters", table(["Parameter", "Value", "Meaning"], d.tracking.map(t => `<tr><td class="mono">${esc(t.param)}</td><td class="mono">${esc(t.value)}</td><td>${esc(t.meaning)}</td></tr>`)) +
      `<p><b>Cleaned link</b></p><dl class="im-kv"><dt>url</dt><dd class="copy" title="click to copy">${esc(d.clean_url)}</dd></dl>`));
    if (d.embedded && d.embedded.length) cards.push(card("Hidden inside the URL", table(["Where", "Kind", "Value"], d.embedded.map(x => `<tr><td class="mono">${esc(x.where)}</td><td>${esc(x.kind)}</td><td class="mono">${esc(x.value)}</td></tr>`))));
    if (d.homograph && d.homograph.length) cards.push(card("Look-alike host", d.homograph.map(h => `<p>${esc(h)}</p>`).join("")));
    if (d.hops && d.hops.length) cards.push(card(`Redirect chain (${d.hops.length} request${d.hops.length > 1 ? "s" : ""})`, table(["#", "Status", "URL", "IP", "Server", "ms"], d.hops.map((h, i) =>
      `<tr><td>${i + 1}</td><td>${h.status}</td><td class="mono" style="word-break:break-all">${esc(h.url)}${h.location ? `<br><small class="muted">→ ${esc(h.location)}</small>` : ""}</td><td class="mono">${esc(h.ip)}</td><td>${esc(h.server || "")}</td><td>${h.ms}</td></tr>`)), true));
    const p = d.page;
    if (p) {
      cards.push(card("Landing page", kv({ title: p.title, description: p.description, og_title: p.og_title, site_name: p.og_site, generator: p.generator, language: p.lang, canonical: p.canonical, meta_refresh: p.meta_refresh, js_redirect: p.js_redirect ? "yes" : "", obfuscated_js: p.obfuscation ? "yes" : "" })));
      cards.push(card("Trackers & third parties", `<p><b>Known trackers</b></p>${chips(p.trackers)}<p><b>Script hosts</b></p>${chips(p.script_hosts)}<p><b>Links out to</b></p>${chips(p.external_link_hosts)}`));
      if (p.forms.length) cards.push(card("Forms", table(["Action", "Method", "Password", "Fields"], p.forms.map(f => `<tr><td class="mono">${esc(f.action || "(same page)")}</td><td>${esc(f.method)}</td><td>${f.password_field ? "yes" : ""}</td><td>${esc((f.fields || []).join(", "))}</td></tr>`))));
      if (p.social.length) cards.push(card("Social links", p.social.map(u => `<div>${link(u)}</div>`).join("")));
      if (p.indicators && p.indicators.length) cards.push(card("Emails, IPs, paths in the page text", kv(Object.fromEntries(p.indicators.map((x, i) => [x.kind + " " + (i + 1), x.value])), true), true));
    }
    if (d.tls) cards.push(card("TLS certificate", d.tls.error ? `<p class="err">${esc(d.tls.error)}</p>` : kv({ valid: d.tls.valid, subject: (d.tls.subject || {}).commonName, issuer: (d.tls.issuer || {}).organizationName, issued: d.tls.not_before, expires: d.tls.not_after,
      days_left: d.tls.days_left, cert_age_days: d.tls.age_days, protocol: d.tls.protocol, names: (d.tls.san || []).slice(0, 15).join(", ") })));
    if (d.registration) cards.push(card("Domain registration (RDAP)", d.registration.error ? `<p class="muted">${esc(d.registration.error)}</p>` : kv({ domain: d.registration.domain, registered: d.registration.registered, age_days: d.registration.age_days,
      last_changed: d.registration.changed, expires: d.registration.expires, registrar: d.registration.registrar, nameservers: (d.registration.nameservers || []).join(", "), status: (d.registration.status || []).join(", ") })));
    host.innerHTML = `<div class="im-grid">${cards.join("")}</div>`;
    bindCommon(host);
  }

  // ------------------------------------------------------------------ domain & infra
  $("#domainForm").onsubmit = async e => {
    e.preventDefault();
    const out = $("#domainOut"), target = $("#domainTarget").value.trim();
    if (!target) return;
    load(out, "Querying DNS, RDAP, certificate logs, IP intelligence… (10-40 s)");
    try { renderDomain(await post("/api/lab/domain", { target }), out); } catch (err) { fail(out, err); }
  };
  function ipCards(ips) {
    return (ips || []).map(i => card(esc(i.ip), kv({ reverse_dns: (i.ptr || []).join(", "), asn: i.asn, network: i.asn_name, prefix: i.prefix, country: i.country || (i.rdap || {}).country, registry: i.registry,
      allocated: i.allocated, rdap_name: (i.rdap || {}).name, range: (i.rdap || {}).range }) +
      (i.shodan ? `<p><b>Open ports (Shodan InternetDB)</b></p>${chips((i.shodan.ports || []).map(String))}${(i.shodan.vulns || []).length ? `<p><b>Known CVEs</b></p>${chips(i.shodan.vulns)}` : ""}${(i.shodan.cpes || []).length ? `<p><b>Software</b></p>${chips(i.shodan.cpes)}` : ""}${(i.shodan.tags || []).length ? `<p><b>Tags</b></p>${chips(i.shodan.tags)}` : ""}${(i.shodan.hostnames || []).length ? `<p><b>Hostnames</b></p>${chips(i.shodan.hostnames)}` : ""}`
        : `<p class="muted"><small>No Shodan data for this IP.</small></p>`)));
  }
  function renderDomain(d, host) {
    const cards = [];
    if (d.kind === "ip") { host.innerHTML = `<div class="im-grid">${ipCards(d.ips).join("")}</div>`; return; }
    if (d.registration) cards.push(card("Registration (RDAP)", d.registration.error ? `<p class="muted">${esc(d.registration.error)}</p>` : kv({ domain: d.registration.domain, registered: d.registration.registered, age_days: d.registration.age_days,
      last_changed: d.registration.changed, expires: d.registration.expires, registrar: d.registration.registrar, nameservers: (d.registration.nameservers || []).join(", "), status: (d.registration.status || []).join(", ") })));
    if (d.dns && d.dns.error) cards.push(card("DNS", `<p class="err">${esc(d.dns.error)}</p>`));
    else if (d.dns) cards.push(card("DNS records", Object.entries(d.dns).map(([t, v]) => `<p><b>${esc(t)}</b></p>${v.map(x => `<div class="mono wrap">${esc(x)}</div>`).join("")}`).join("")));
    if (d.mail) { const m = d.mail;
      cards.push(card("Mail security", kv({ spf: m.spf ? m.spf.record : "MISSING", spf_policy: m.spf ? m.spf.policy : "", spf_includes: m.spf ? (m.spf.includes || []).join(", ") : "", dmarc: m.dmarc ? m.dmarc.record : "MISSING",
        dmarc_policy: m.dmarc ? m.dmarc.policy : "", dkim_selectors_found: (m.dkim_selectors_found || []).join(", ") || "none of the common selectors", dkim_note: m.dkim_note, mta_sts: m.mta_sts ? "yes" : "no" }))); }
    if (d.tls) cards.push(card("TLS certificate", d.tls.error ? `<p class="err">${esc(d.tls.error)}</p>` : kv({ valid: d.tls.valid, subject: (d.tls.subject || {}).commonName, issuer: (d.tls.issuer || {}).organizationName, issued: d.tls.not_before, expires: d.tls.not_after, days_left: d.tls.days_left, protocol: d.tls.protocol, names: (d.tls.san || []).slice(0, 20).join(", ") })));
    const w = d.web;
    if (w) cards.push(card("Website", w.error ? `<p class="err">${esc(w.error)}</p>` : kv({ final_url: w.final_url, status: w.status, redirects: w.redirects, server: w.server, title: w.title, generator: w.generator, cookies: (w.cookies || []).join(", ") }) +
      `<p><b>Technologies</b></p>${chips(w.technologies)}<p><b>Security headers</b></p>${Object.entries(w.security_headers || {}).map(([k, v]) => `<span class="chip ${v ? "ok" : "bad"}">${v ? "✓" : "✗"} ${esc(k)}</span>`).join(" ")}`));
    cards.push(...ipCards(d.ips));
    const sd = d.subdomains || {};
    cards.push(card(`Subdomains from certificate logs (${sd.count || 0}${sd.source ? " via " + esc(sd.source) : ""})`, sd.list && sd.list.length ? table(["Name", "Resolves to", "First seen"], sd.list.map(s =>
      `<tr><td class="mono">${esc(s.name)}</td><td class="mono">${esc((s.ips || []).join(", ") || "—")}</td><td>${esc((s.first_seen || "").slice(0, 10))}</td></tr>`)) + (sd.truncated ? `<p class="muted"><small>List truncated to 60 names.</small></p>` : "") : `<p class="muted">No certificate-log data (crt.sh may be busy).</p>`, true));
    host.innerHTML = `<div class="im-grid">${cards.join("")}</div>`;
  }

  // ------------------------------------------------------------------ username / email pivot
  const pivotOut = $("#pivotOut");
  $("#userForm").onsubmit = e => { e.preventDefault(); const u = $("#userName").value.trim(); if (u) runUser(u); };
  async function runUser(u) {
    $("#userName").value = u;
    load(pivotOut, `Checking “${u}” on ~40 sites (with control probes)…`);
    try { renderUser(await post("/api/lab/username", { username: u }), pivotOut); } catch (err) { fail(pivotOut, err); }
  }
  function renderUser(d, host) {
    const R = d.results, found = R.filter(r => r.state === "exists"), unrel = R.filter(r => r.state === "unreliable"), unk = R.filter(r => r.state === "unknown"), none = R.filter(r => r.state === "absent");
    const pct = c => `<span class="conf"><i style="width:${Math.round(c * 100)}%"></i></span> ${Math.round(c * 100)}%`;
    host.innerHTML = `<div class="card im-card wide"><h4>“${esc(d.username)}”: ${found.length} likely profile(s) on ${d.checked} sites</h4>
      <p class="muted"><small>${unrel.length} unreliable (site says yes to anything) · ${unk.length} blocked or unclear · ${none.length} not found. Confidence = site answered "exists" for this name but "absent" for a random control name.</small></p></div>
      <div class="pv-grid">${found.map((r, i) => `<div class="card pv-card"><h4>${esc(r.site)} <small class="muted">${esc(r.category)}</small></h4>
        <p>${link(r.url, r.url)}</p><p>${pct(r.confidence)}</p>${r.title ? `<p class="muted"><small>${esc(r.title)}</small></p>` : ""}<img class="pv-shot hidden" data-site="${esc(r.site)}" alt="screenshot of ${esc(r.site)} profile"></div>`).join("")}</div>
      ${unrel.length ? card("Unreliable results (not counted)", unrel.map(r => `<div>${esc(r.site)}: <span class="muted">${esc(r.note || "")}</span></div>`).join("")) : ""}
      ${unk.length ? card("Blocked / unclear (check manually)", unk.map(r => `<div>${link(r.url, r.site)} <span class="muted">HTTP ${r.status || "error"}${r.title ? " · " + esc(r.title) : ""}</span></div>`).join("")) : ""}
      ${none.length ? card("Not found", chips(none.map(r => r.site))) : ""}`;
    if ($("#userShots").checked) shots($$("img.pv-shot", host), d.username);
  }
  async function shots(imgs, username) {
    let i = 0;
    const worker = async () => {
      while (i < imgs.length) {
        const el = imgs[i++];
        try { const r = await post("/api/lab/screenshot", { site: el.dataset.site, username }); el.src = r.image; el.classList.remove("hidden"); } catch { /* site blocks headless browsers */ }
      }
    };
    await Promise.all([worker(), worker()]);
  }
  $("#emailForm").onsubmit = async e => {
    e.preventDefault();
    const addr = $("#emailAddr").value.trim();
    if (!addr) return;
    load(pivotOut, "Checking email…");
    try {
      const d = await post("/api/lab/email", { email: addr });
      const g = d.gravatar, cards = [];
      cards.push(card("Address", kv({ email: d.email, domain: d.domain, disposable: d.disposable ? "YES (throwaway provider)" : "no", free_provider: d.free_provider ? "yes" : "no (own / company domain)", accepts_mail: d.deliverable_domain ? "yes (MX found)" : "NO MX records", mx: (d.mx || []).join(", ") })));
      cards.push(card("Gravatar profile", g ? (g.avatar ? `<img class="im-img" style="max-height:120px" id="gvImg" alt="gravatar">` : "") + kv({ display_name: g.display_name, username: g.username, location: g.location, about: g.about, profile: g.profile }) +
        (g.accounts.length ? `<p><b>Linked accounts</b></p>${g.accounts.map(a => `<div>${link(a.url, a.site)} ${a.verified ? "✓ verified" : ""}</div>`).join("")}` : "") : `<p class="muted">No public Gravatar for this address.</p>`));
      cards.push(card("GitHub", (d.github || []).length ? d.github.map(x => `<div>${link(x.url, x.login)}</div>`).join("") : `<p class="muted">No GitHub account publishes this address.${d.github_note ? " " + esc(d.github_note) : ""}</p>`));
      if (d.username_candidates.length) cards.push(card("Username candidates", `<p class="muted"><small>Click to run the username check.</small></p>` + d.username_candidates.map(u => `<button class="btn cand" data-u="${esc(u)}">${esc(u)}</button>`).join(" ")));
      pivotOut.innerHTML = `<div class="im-grid">${cards.join("")}</div>`;
      if (g && g.avatar) $("#gvImg").src = g.avatar;
      $$(".cand", pivotOut).forEach(b => b.onclick = () => runUser(b.dataset.u));
    } catch (err) { fail(pivotOut, err); }
  };

  // ------------------------------------------------------------------ timeline
  let tlEvents = [];
  async function fillTlCases() {
    await refreshCaseLists();
    const cur = $("#tlCase").value;
    $("#tlCase").innerHTML = `<option value="">Choose a case…</option>` + CASES.map(c => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
    if (cur) $("#tlCase").value = cur;
  }
  async function loadTl() {
    const cid = $("#tlCase").value;
    if (!cid) return toast("Choose a case first");
    load($("#tlOut"), "Collecting events…");
    try { tlEvents = await api(`/api/lab/timeline?case_id=${cid}`); renderTl(); } catch (e) { fail($("#tlOut"), e); }
  }
  function renderTl() {
    const q = $("#tlFilter").value.toLowerCase(), cid = $("#tlCase").value;
    const rows = tlEvents.filter(e => !q || (e.title + " " + e.detail + " " + e.source).toLowerCase().includes(q));
    let lastDay = "";
    $("#tlOut").innerHTML = rows.length ? `<div class="tl">${rows.map(e => {
      const day = e.iso.slice(0, 10), head = day !== lastDay ? `<div class="tl-day">${esc(day)}</div>` : ""; lastDay = day;
      return `${head}<div class="tl-ev ${esc(e.kind)}"><span class="tl-time">${esc(e.iso.slice(11, 19))}</span><span class="tl-dot"></span><div class="tl-body"><b>${esc(e.title)}</b>
        ${e.detail ? `<div class="muted">${esc(e.detail)}</div>` : ""}<small class="muted">${esc(e.source)}${e.scan_id ? ` · <a href="#" data-scan="${e.scan_id}">open scan</a>` : ""}${e.kind === "manual" ? ` · <a href="#" data-del="${e.id}">delete</a>` : ""}</small></div></div>`;
    }).join("")}</div>` : `<div class="card im-card"><p class="muted">No dated events yet. Run scans or save analysed files into this case, or add events above.</p></div>`;
    $$("[data-scan]", $("#tlOut")).forEach(a => a.onclick = ev => { ev.preventDefault(); openScan(+a.dataset.scan, null); });
    $$("[data-del]", $("#tlOut")).forEach(a => a.onclick = async ev => { ev.preventDefault(); await api(`/api/lab/timeline/${a.dataset.del}`, { method: "DELETE" }); loadTl(); });
  }
  $("#tlLoad").onclick = loadTl;
  $("#tlCase").onchange = loadTl;
  $("#tlFilter").oninput = renderTl;
  $("#tlAddBtn").onclick = async () => {
    const cid = $("#tlCase").value;
    if (!cid) return toast("Choose a case first");
    try {
      await post("/api/lab/timeline", { case_id: +cid, when: $("#tlWhen").value.trim(), title: $("#tlTitle").value.trim(), detail: $("#tlDetail").value.trim() });
      $("#tlTitle").value = ""; $("#tlDetail").value = ""; loadTl();
    } catch (e) { toast(e.message); }
  };
  $("#tlCsv").onclick = () => {
    if (!tlEvents.length) return toast("Load a timeline first");
    const csv = [["when_utc", "kind", "title", "detail", "source"], ...tlEvents.map(e => [e.iso, e.kind, e.title, e.detail, e.source])].map(r => r.map(c => `"${String(c ?? "").replace(/"/g, '""')}"`).join(",")).join("\n");
    const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" })); a.download = "case-timeline.csv"; a.click(); URL.revokeObjectURL(a.href);
  };

  // ------------------------------------------------------------------ sun & shadow
  function ensureSunMap() {
    if (sunMap) { setTimeout(() => sunMap.invalidateSize(), 50); return; }
    if (typeof L === "undefined") { $("#sunMap").textContent = "Map library unavailable (offline?)"; return; }
    sunMap = L.map("sunMap", { worldCopyJump: true }).setView([30, 20], 2);
    const key = document.body.dataset.carto;
    L.tileLayer(key ? `https://basemaps.cartocdn.com/rastertiles/dark_all/{z}/{x}/{y}{r}.png?key=${encodeURIComponent(key)}` : "https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png",
      { maxZoom: 19, attribution: "&copy; OpenStreetMap &copy; CARTO" }).addTo(sunMap);
    sunMap._layer = L.featureGroup().addTo(sunMap);
    setTimeout(() => sunMap.invalidateSize(), 50);
  }
  $("#sunGo").onclick = async () => {
    ensureSunMap();
    try {
      const r = await post("/api/lab/sun/circle", { time: $("#sunT").value.trim(), offset: $("#sunO").value, height: $("#sunH").value, shadow: $("#sunS").value, elevation: $("#sunE").value, bearing: $("#sunB").value });
      $("#sunRes").innerHTML = `Sun elevation <b>${r.elevation}°</b> at ${esc(r.time_utc)}. The camera was somewhere <b>on a circle of radius ${r.radius_km} km</b> around the sub-solar point (${r.subsolar.lat}, ${r.subsolar.lon}), drawn in red below.` +
        (r.point ? `<br>With that shadow bearing it narrows to <b>${r.point.lat}, ${r.point.lon}</b>.` : " Add the shadow's compass bearing to narrow it to one point.");
      if (!sunMap) return;
      sunMap._layer.clearLayers();
      L.polyline(r.circle.concat([r.circle[0]]), { color: "#ff4444", weight: 2 }).addTo(sunMap._layer);
      L.circleMarker([r.subsolar.lat, r.subsolar.lon], { radius: 7, color: "#ffd166" }).bindTooltip("sub-solar point").addTo(sunMap._layer);
      if (r.point) L.circleMarker([r.point.lat, r.point.lon], { radius: 8, color: "#fff", fillColor: "#ff4444", fillOpacity: 1 }).bindTooltip("candidate location").addTo(sunMap._layer);
      sunMap.fitBounds(sunMap._layer.getBounds(), { padding: [30, 30] });
    } catch (e) { toast(e.message); }
  };
  $("#sunLast").onclick = () => {
    const d = window.EBUI.lastImage;
    if (!d || !d.summary) return toast("Analyse an image first");
    if (d.summary.taken) $("#sunT").value = String(d.summary.taken).replace(/^(\d{4}):(\d{2}):(\d{2})/, "$1-$2-$3");
    const off = d.summary.taken_offset;
    if (off) { const m = /^([+-])(\d{2}):?(\d{2})$/.exec(off); if (m) $("#sunO").value = (m[1] === "-" ? -1 : 1) * (+m[2] + +m[3] / 60); }
    if (d.gps) { $("#sp-lat").value = d.gps.lat; $("#sp-lon").value = d.gps.lon; $("#sp-t").value = $("#sunT").value; $("#sp-o").value = $("#sunO").value; }
    toast("Filled from the last analysed image");
  };
  $("#spGo").onclick = async () => {
    try {
      const r = await post("/api/lab/sun", { lat: $("#sp-lat").value, lon: $("#sp-lon").value, time: $("#sp-t").value.trim(), offset: $("#sp-o").value });
      $("#spRes").innerHTML = kv({ time_utc: r.time_utc, azimuth_deg: r.azimuth, elevation_deg: r.elevation, above_horizon: r.above_horizon ? "yes" : "NO (night)", shadow_length_per_height: r.shadow_to_height_ratio, shadows_point_toward_deg: r.shadow_points_toward });
    } catch (e) { toast(e.message); }
  };

  // ------------------------------------------------------------------ global search
  $("#searchForm").onsubmit = async e => {
    e.preventDefault();
    const q = $("#searchQ").value.trim(), out = $("#searchOut");
    if (q.length < 2) return toast("Type at least 2 characters");
    load(out, "Searching…");
    try {
      const d = await api("/api/search?q=" + encodeURIComponent(q));
      const hl = s => { const t = String(s ?? ""), i = t.toLowerCase().indexOf(q.toLowerCase()); return i < 0 ? esc(t) : esc(t.slice(0, i)) + "<mark>" + esc(t.slice(i, i + q.length)) + "</mark>" + esc(t.slice(i + q.length)); };
      const by = {};
      d.nodes.forEach(n => (by[n.scan_id] ||= { target: n.scan_target, case_id: n.case_id, case_name: n.case_name, nodes: [] }).nodes.push(n));
      const sec = [];
      if (d.cases.length) sec.push(card(`Cases (${d.cases.length})`, d.cases.map(c => `<div><a href="#" data-case="${c.id}">${hl(c.name)}</a></div>`).join("")));
      if (d.scans.length) sec.push(card(`Scans (${d.scans.length})`, d.scans.map(s => `<div><a href="#" data-scan="${s.id}">#${s.id} ${hl(s.target)}</a> <span class="muted">${esc(s.ttype)} · ${esc(s.status)}</span></div>`).join("")));
      Object.entries(by).forEach(([sid, g]) => sec.push(card(`${esc(g.target)} <small class="muted">scan #${sid}${g.case_name ? " · case: " + esc(g.case_name) : ""}</small>`,
        g.nodes.map(n => `<div class="srch-n"><span class="tag" style="color:${col(n.type)}">${esc(n.type)}</span> <a href="#" data-scan="${sid}">${hl(n.label || n.value)}</a>${n.snippet ? `<div class="muted"><small>${hl(n.snippet)}</small></div>` : ""}</div>`).join(""), true)));
      if (d.events.length) sec.push(card(`Timeline events (${d.events.length})`, d.events.map(ev => `<div>${hl(ev.title)} <span class="muted">${new Date(ev.ts * 1000).toISOString().slice(0, 10)} · case ${ev.case_id}</span></div>`).join("")));
      if (d.images.length) sec.push(card(`Remembered images (${d.images.length})`, `<div class="im-prev">${d.images.map(x => `<figure>${x.thumb ? `<img class="im-mini big" src="${esc(x.thumb)}" alt="">` : ""}<figcaption>${hl(x.name)}<br>${hl(x.camera || "")} ${hl(x.serial || "")}</figcaption></figure>`).join("")}</div>`, true));
      out.innerHTML = sec.length ? `<div class="im-grid">${sec.join("")}</div>` : `<div class="card im-card"><p class="muted">Nothing found for “${esc(q)}”.</p></div>`;
      $$("[data-scan]", out).forEach(a => a.onclick = ev => { ev.preventDefault(); openScan(+a.dataset.scan); });
      $$("[data-case]", out).forEach(a => a.onclick = ev => { ev.preventDefault(); openCase(+a.dataset.case); });
    } catch (err) { fail(out, err); }
  };
})();
