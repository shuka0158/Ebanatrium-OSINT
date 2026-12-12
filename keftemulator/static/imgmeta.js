"use strict";
/* Image & document metadata page. Relies on $, $$, esc, api, toast, CASES, refreshCaseLists, openCase from app.js.
   Every server-supplied string goes through esc(): metadata is attacker-controlled. */
const EBUI = window.EBUI = {};
(() => {
  const fileIn = $("#imFile"), drop = $("#imDrop"), out = $("#imResult");
  let items = [], map = null, openIdx = null;

  // ------------------------------------------------------------------ shared helpers (also used by lab.js)
  const bytes = n => n < 1024 ? n + " B" : n < 1048576 ? (n / 1024).toFixed(1) + " KB" : (n / 1048576).toFixed(2) + " MB";
  const fmtVal = v => typeof v === "object" && v !== null ? JSON.stringify(v) : String(v);
  const kv = (obj, copy) => `<dl class="im-kv">${Object.entries(obj).filter(([, v]) => v !== null && v !== undefined && v !== "" && v !== false)
    .map(([k, v]) => `<dt>${esc(k.replace(/_/g, " "))}</dt><dd${copy ? ' class="copy" title="click to copy"' : ""}>${esc(fmtVal(v))}</dd>`).join("")}</dl>`;
  const findings = list => list.length ? `<div class="card im-card wide"><h4>Findings (${list.length})</h4>${list.map(x =>
    `<div class="im-find"><span class="im-lvl ${esc(x.level)}">${esc(x.level)}</span><div>${esc(x.title)}${x.detail ? `<small>${esc(x.detail)}</small>` : ""}</div></div>`).join("")}</div>` : "";
  const tagsBlock = d => `<h3 style="margin-top:22px">All tags <small class="muted">${d.tag_count} across ${Object.keys(d.groups).length} groups</small></h3>
    <input class="imFilter" type="search" placeholder="Filter tags and values…">${Object.entries(d.groups).map(([name, tags]) =>
    `<details class="im-grp" ${["IFD0", "ExifIFD", "GPS", "XMP-x", "PDF", "XMP-dc", "XMP-pdf"].includes(name) ? "open" : ""}><summary>${esc(name)}<span>${Object.keys(tags).length}</span></summary>
     <table>${Object.entries(tags).map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(fmtVal(v))}</td></tr>`).join("")}</table></details>`).join("")}`;
  const bindCommon = root => {
    $$(".im-kv dd.copy", root).forEach(el => el.onclick = () => navigator.clipboard.writeText(el.textContent).then(() => toast("Copied")));
    const f = $(".imFilter", root);
    if (f) f.oninput = e => {
      const q = e.target.value.toLowerCase();
      $$(".im-grp", root).forEach(gr => {
        let any = false;
        $$("tr", gr).forEach(tr => { const m = !q || tr.textContent.toLowerCase().includes(q); tr.style.display = m ? "" : "none"; tr.classList.toggle("hit", !!q && m); any ||= m; });
        gr.style.display = any ? "" : "none"; if (q && any) gr.open = true;
      });
    };
  };
  const saveBox = token => `<div class="card im-card wide" data-save="${esc(token)}"><h4>Save to case</h4>
    <div class="labrow"><select class="svCase"></select><input class="svNew hidden" placeholder="new case name"><button class="btn svGo">Save as scan in case</button><span class="svMsg muted"></span></div>
    <p class="muted"><small>Creates a scan with the findings as entities: locations appear on the map, cameras/people/emails on the graph and report, dates on the timeline. Same serial number or place in several photos links them automatically.</small></p></div>`;
  async function bindSave(root) {
    const box = $("[data-save]", root);
    if (!box) return;
    await refreshCaseLists();
    const sel = $(".svCase", box);
    sel.innerHTML = `<option value="">Choose a case…</option>` + CASES.map(c => `<option value="${c.id}">${esc(c.name)}</option>`).join("") + `<option value="__new">+ New case…</option>`;
    sel.onchange = () => $(".svNew", box).classList.toggle("hidden", sel.value !== "__new");
    $(".svGo", box).onclick = async () => {
      const body = { token: box.dataset.save };
      if (sel.value === "__new") { body.new_case = $(".svNew", box).value.trim(); if (!body.new_case) return toast("Enter a case name"); }
      else if (sel.value) body.case_id = +sel.value;
      else return toast("Choose a case first");
      try {
        const r = await api("/api/imgmeta/save", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
        $(".svMsg", box).innerHTML = `Saved (scan #${r.scan_id}). <a href="#" class="svOpen">Open case</a>`;
        $(".svOpen", box).onclick = e => { e.preventDefault(); if (r.case_id) openCase(r.case_id); else openScan(r.scan_id); };
        refreshCaseLists();
      } catch (e) { toast("Save failed: " + e.message); }
    };
  }
  Object.assign(EBUI, { kv, bytes, fmtVal, findings, tagsBlock, bindCommon, saveBox, bindSave, lastImage: null });

  // ------------------------------------------------------------------ upload plumbing
  $("#imUploadBtn").onclick = () => fileIn.click();
  fileIn.onchange = () => { if (fileIn.files.length) run([...fileIn.files]); fileIn.value = ""; };
  drop.onclick = e => { if (e.target === drop || e.target.tagName === "B") fileIn.click(); };
  ["dragenter", "dragover"].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", e => { if (e.dataTransfer.files.length) run([...e.dataTransfer.files]); });
  $("#imDownload").onclick = () => {
    const data = items.length === 1 ? items[0].data : items.map(i => i.data || { file: i.file.name, error: i.error });
    if (!data) return;
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
    a.download = (items.length === 1 ? items[0].file.name : "image-batch") + ".metadata.json"; a.click(); URL.revokeObjectURL(a.href);
  };

  const busy = msg => { $("#imBusy").textContent = msg ? " — " + msg : ""; $("#imBusy").classList.toggle("hidden", !msg); drop.classList.toggle("busy", !!msg); };

  async function run(files) {
    items.forEach(i => i.url && URL.revokeObjectURL(i.url));
    items = []; out.classList.add("hidden");
    const wantOcr = $("#imOcr").checked && files.length <= 5;
    if ($("#imOcr").checked && !wantOcr) toast("OCR skipped: only for batches of 5 images or fewer");
    for (let i = 0; i < files.length; i++) {
      busy(`analysing ${i + 1}/${files.length}: ${files[i].name}`);
      const it = { file: files[i], url: URL.createObjectURL(files[i]) };
      try {
        const fd = new FormData();
        fd.append("file", files[i]); fd.append("ocr", wantOcr ? "1" : "0"); fd.append("remember", $("#imRemember").checked ? "1" : "0");
        const r = await fetch("/api/imgmeta", { method: "POST", body: fd });
        if (r.status === 401) { location.href = "/login"; return; }
        const j = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(j.error || (r.status === 413 ? "file too large (40 MB max)" : r.statusText));
        it.data = j;
      } catch (e) { it.error = e.message; }
      items.push(it);
    }
    busy("");
    $("#imDownload").classList.remove("hidden");
    if (items.length === 1) {
      if (items[0].error) { toast("Analysis failed: " + items[0].error); return; }
      showDetail(0);
    } else showBatch();
  }

  // ------------------------------------------------------------------ batch comparison
  const hexPop = (a, b) => { try { let x = BigInt("0x" + a) ^ BigInt("0x" + b), n = 0; while (x) { n += Number(x & 1n); x >>= 1n; } return n; } catch { return 64; } };
  const hav = (a, b) => { const R = 6371, r = Math.PI / 180, dl = (b.lat - a.lat) * r, dn = (b.lon - a.lon) * r;
    const h = Math.sin(dl / 2) ** 2 + Math.cos(a.lat * r) * Math.cos(b.lat * r) * Math.sin(dn / 2) ** 2; return 2 * R * Math.asin(Math.sqrt(h)); };

  function showBatch() {
    const ok = items.map((it, i) => ({ it, i })).filter(x => x.it.data);
    const rows = items.map((it, i) => {
      if (!it.data) return `<tr><td>${i + 1}</td><td></td><td>${esc(it.file.name)}</td><td colspan="8" class="err">${esc(it.error)}</td></tr>`;
      const d = it.data, s = d.summary || {}, hi = (d.findings || []).filter(f => f.level === "high").length;
      const cam = [s.camera_make, s.camera_model].filter(Boolean).join(" ") || s.application || "";
      return `<tr class="clk" data-i="${i}"><td>${i + 1}</td><td>${d.kind === "image" ? `<img class="im-mini" src="${esc(it.url)}" alt="">` : `<span class="im-doc" title="${esc(d.doctype || "document")}">${esc((d.doctype || "doc").toUpperCase())}</span>`}</td><td>${esc(it.file.name)}</td>
        <td>${esc(s.taken || s.created || "")}</td><td>${esc(cam)}</td><td class="mono">${esc(s.serial || "")}</td>
        <td>${d.gps ? `${d.gps.lat.toFixed(4)}, ${d.gps.lon.toFixed(4)}` : ""}</td><td>${esc(s.software || s.author || "")}</td>
        <td class="mono">${esc(d.file.hashes.sha256.slice(0, 10))}</td><td class="mono">${esc(((d.image || {}).hashes || {}).phash || "")}</td>
        <td>${hi ? `<span class="im-lvl high">${hi} high</span>` : ""}</td></tr>`;
    }).join("");

    const groups = [];
    const bySerial = {};
    ok.forEach(({ it }) => { const sn = it.data.summary && it.data.summary.serial; if (sn) (bySerial[sn] ||= []).push(it.file.name); });
    Object.entries(bySerial).filter(([, v]) => v.length > 1).forEach(([k, v]) => groups.push(`<b>Same device serial ${esc(k)}</b>: ${v.map(esc).join(", ")}`));
    const byCam = {};
    ok.forEach(({ it }) => { const s = it.data.summary || {}; const c = [s.camera_make, s.camera_model].filter(Boolean).join(" "); if (c && !s.serial) (byCam[c] ||= []).push(it.file.name); });
    Object.entries(byCam).filter(([, v]) => v.length > 1).forEach(([k, v]) => groups.push(`<b>Same camera model ${esc(k)}</b> (no serial): ${v.map(esc).join(", ")}`));
    const seen = new Set();
    ok.forEach(({ it: a, i: ia }) => {
      if (seen.has(ia) || !(a.data.image || {}).hashes) return;
      const cl = ok.filter(({ it: b, i: ib }) => ib !== ia && !seen.has(ib) && b.data.image && b.data.image.hashes && hexPop(a.data.image.hashes.phash, b.data.image.hashes.phash) <= 10);
      if (cl.length) { seen.add(ia); cl.forEach(c => seen.add(c.i)); groups.push(`<b>Visually similar (pHash)</b>: ${[a.file.name, ...cl.map(c => c.it.file.name)].map(esc).join(", ")}`); }
    });
    const gp = ok.filter(({ it }) => it.data.gps), gseen = new Set();
    gp.forEach(({ it: a, i: ia }) => {
      if (gseen.has(ia)) return;
      const cl = gp.filter(({ it: b, i: ib }) => ib !== ia && !gseen.has(ib) && hav(a.data.gps, b.data.gps) <= 0.15);
      if (cl.length) { gseen.add(ia); cl.forEach(c => gseen.add(c.i)); groups.push(`<b>Same place (within 150 m)</b> near ${a.data.gps.lat.toFixed(4)}, ${a.data.gps.lon.toFixed(4)}: ${[a.file.name, ...cl.map(c => c.it.file.name)].map(esc).join(", ")}`); }
    });
    const timed = ok.map(({ it }) => ({ n: it.file.name, t: (it.data.summary || {}).taken || (it.data.summary || {}).created })).filter(x => x.t).sort((a, b) => String(a.t).localeCompare(String(b.t)));

    out.innerHTML = `<div class="card im-card wide"><h4>Comparison of ${items.length} files <small class="muted">(click a row for the full report)</small></h4>
      <div style="overflow:auto"><table class="tbl im-batch"><thead><tr><th>#</th><th></th><th>File</th><th>Taken / created</th><th>Camera / app</th><th>Serial</th><th>GPS</th><th>Software / author</th><th>SHA-256</th><th>pHash</th><th></th></tr></thead><tbody>${rows}</tbody></table></div></div>
      <div class="im-grid">
        <div class="card im-card"><h4>Links between files</h4>${groups.length ? groups.map(g => `<p>${g}</p>`).join("") : `<p class="muted">No shared serial numbers, places or visually similar images.</p>`}</div>
        <div class="card im-card"><h4>By time</h4>${timed.length ? `<dl class="im-kv">${timed.map(x => `<dt>${esc(x.t)}</dt><dd>${esc(x.n)}</dd>`).join("")}</dl>` : `<p class="muted">No capture times found.</p>`}</div>
        <div class="card im-card wide"><h4>Batch actions</h4>
          <div class="labrow"><button class="btn" id="bPrnu">Camera fingerprint match (PRNU)</button><button class="btn" id="bCsv">Export table (CSV)</button></div>
          <div class="labrow"><select id="bCase"></select><input id="bNew" class="hidden" placeholder="new case name"><button class="btn" id="bSave">Save all to case</button><span id="bMsg" class="muted"></span></div>
          <div id="bPrnuOut"></div></div></div>`;
    out.classList.remove("hidden");
    $$("tr.clk", out).forEach(tr => tr.onclick = () => showDetail(+tr.dataset.i, true));
    $("#bCsv").onclick = () => {
      const lines = [["file", "taken", "camera", "serial", "lat", "lon", "software", "sha256", "phash"]];
      ok.forEach(({ it }) => { const d = it.data, s = d.summary || {}; lines.push([it.file.name, s.taken || s.created || "", [s.camera_make, s.camera_model].filter(Boolean).join(" "), s.serial || "",
        d.gps ? d.gps.lat : "", d.gps ? d.gps.lon : "", s.software || s.application || "", d.file.hashes.sha256, ((d.image || {}).hashes || {}).phash || ""]); });
      const csv = lines.map(r => r.map(c => `"${String(c).replace(/"/g, '""')}"`).join(",")).join("\n");
      const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" })); a.download = "image-comparison.csv"; a.click(); URL.revokeObjectURL(a.href);
    };
    $("#bPrnu").onclick = async () => {
      const fd = new FormData(); ok.forEach(({ it }) => fd.append("files", it.file));
      $("#bPrnuOut").innerHTML = `<p class="muted">Computing sensor noise fingerprints…</p>`;
      try {
        const r = await fetch("/api/imgmeta/prnu", { method: "POST", body: fd }); const j = await r.json();
        if (!r.ok) throw new Error(j.error);
        $("#bPrnuOut").innerHTML = (j.pairs.length ? `<table class="tbl"><thead><tr><th>A</th><th>B</th><th>PCE</th><th>NCC</th><th>Verdict</th></tr></thead><tbody>${j.pairs.map(p =>
          `<tr><td>${esc(p.a)}</td><td>${esc(p.b)}</td><td class="mono">${p.pce}</td><td class="mono">${p.ncc}</td><td class="${p.verdict.startsWith("likely") ? "okv" : ""}">${esc(p.verdict)}</td></tr>`).join("")}</tbody></table>` : "") +
          j.notes.map(n => `<p class="muted"><small>${esc(n)}</small></p>`).join("");
      } catch (e) { $("#bPrnuOut").innerHTML = `<p class="err">${esc(e.message)}</p>`; }
    };
    (async () => {
      await refreshCaseLists();
      const sel = $("#bCase");
      sel.innerHTML = `<option value="">Choose a case…</option>` + CASES.map(c => `<option value="${c.id}">${esc(c.name)}</option>`).join("") + `<option value="__new">+ New case…</option>`;
      sel.onchange = () => $("#bNew").classList.toggle("hidden", sel.value !== "__new");
      $("#bSave").onclick = async () => {
        let cid = sel.value && sel.value !== "__new" ? +sel.value : null, nw = sel.value === "__new" ? $("#bNew").value.trim() : null;
        if (!cid && !nw) return toast("Choose or name a case first");
        let n = 0;
        for (const { it } of ok) {
          try {
            const r = await api("/api/imgmeta/save", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(cid ? { token: it.data.token, case_id: cid } : { token: it.data.token, new_case: nw }) });
            cid = r.case_id; nw = null; n++;
          } catch (e) { toast(`${it.file.name}: ${e.message}`); }
        }
        $("#bMsg").innerHTML = `Saved ${n} file(s). <a href="#" id="bOpen">Open case</a>`;
        $("#bOpen").onclick = e => { e.preventDefault(); openCase(cid); };
        refreshCaseLists();
      };
    })();
  }

  // ------------------------------------------------------------------ reverse image search
  async function toPngBlob(file) {
    const bmp = await createImageBitmap(file);
    const c = document.createElement("canvas"); c.width = bmp.width; c.height = bmp.height; c.getContext("2d").drawImage(bmp, 0, 0);
    return new Promise((res, rej) => c.toBlob(b => b ? res(b) : rej(new Error("encode failed")), "image/png"));
  }
  const ENGINES = { yandex: ["Yandex Images", "https://yandex.com/images/"], bing: ["Bing Visual Search", "https://www.bing.com/visualsearch"], tineye: ["TinEye", "https://tineye.com/"] };
  function reverseBox() {
    return `<div class="card im-card wide"><h4>Reverse image search</h4><div class="labrow">
      <button class="btn" data-rev="lens">Google Lens (uploads now)</button><button class="btn" data-rev="yandex">Yandex</button>
      <button class="btn" data-rev="bing">Bing</button><button class="btn" data-rev="tineye">TinEye</button><button class="btn" data-rev="copy">Copy image only</button></div>
      <p class="muted"><small>Lens uploads this image to Google when you click. For the others, the image is copied to your clipboard and the site opens: press <b>Ctrl+V</b> there. Nothing leaves your machine until you paste.</small></p></div>`;
  }
  function bindReverse(root, file) {
    $$("[data-rev]", root).forEach(b => b.onclick = async () => {
      const k = b.dataset.rev;
      if (k === "lens") {
        if (!confirm("This uploads the image to Google Lens. Continue?")) return;
        const f = document.createElement("form"); f.method = "POST"; f.action = "https://lens.google.com/v3/upload"; f.enctype = "multipart/form-data"; f.target = "_blank"; f.rel = "noopener noreferrer"; f.style.display = "none";
        const inp = document.createElement("input"); inp.type = "file"; inp.name = "encoded_image";
        const dt = new DataTransfer(); dt.items.add(file); inp.files = dt.files; f.appendChild(inp); document.body.appendChild(f); f.submit(); f.remove();
        return;
      }
      try {
        const blob = await toPngBlob(file);
        await navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
        toast(k === "copy" ? "Image copied" : "Image copied: press Ctrl+V on the page that opens");
      } catch { toast("Clipboard blocked here: right-click the image and choose “Copy image”"); }
      if (ENGINES[k]) window.open(ENGINES[k][1], "_blank", "noopener");
    });
  }

  // ------------------------------------------------------------------ single-file detail
  function showDetail(i, fromBatch) {
    openIdx = i;
    const it = items[i], d = it.data;
    const back = fromBatch ? `<p><a href="#" id="imBack">← back to comparison table</a></p>` : "";
    if (d.kind === "document") {
      out.innerHTML = back + `<div id="imDoc"></div>`;
      out.classList.remove("hidden");
      if (window.EBUI.renderDoc) window.EBUI.renderDoc(d, $("#imDoc"));
      if (fromBatch) $("#imBack").onclick = e => { e.preventDefault(); showBatch(); };
      return;
    }
    EBUI.lastImage = d;
    const f = d.file, fo = d.forensics, g = d.gps, img = d.image;
    const cards = [];
    cards.push(`<div class="card im-card"><h4>Image</h4><img class="im-img" id="imPreviewImg" alt="uploaded image"></div>`);
    cards.push(`<div class="card im-card"><h4>File</h4>${kv({ name: f.name, size: bytes(f.size), type: f.type, engine: f.engine, tags_found: d.tag_count, entropy: fo.entropy, ...f.hashes, ...(img.hashes || {}) }, true)}</div>`);
    cards.push(findings(d.findings));
    if (Object.keys(d.summary).length) cards.push(`<div class="card im-card"><h4>Key facts</h4>${kv(d.summary)}</div>`);
    if (g) cards.push(`<div class="card im-card"><h4>Location</h4>${kv({ latitude: g.lat, longitude: g.lon, altitude_m: g.alt_m, direction_deg: g.direction, speed: g.speed, gps_time: g.timestamp, accuracy_m: g.accuracy_m })}
      <p><a href="${esc(g.links.osm)}" target="_blank" rel="noopener noreferrer">OpenStreetMap</a> &middot; <a href="${esc(g.links.google)}" target="_blank" rel="noopener noreferrer">Google Maps</a></p><div id="imMap"></div></div>`);
    if (d.sun) cards.push(`<div class="card im-card"><h4>Sun at capture</h4>${kv({ time_utc: d.sun.time_utc, time_source: d.sun.source, azimuth_deg: d.sun.azimuth, elevation_deg: d.sun.elevation,
      shadow_length_per_height: d.sun.shadow_to_height_ratio, shadows_point_toward_deg: d.sun.shadow_points_toward, warning: d.sun.note })}
      <p class="muted"><small>Check it against the photo: do shadows fall that way and that long? A mismatch means the time or place is wrong or the photo was edited.</small></p></div>`);
    if (d.dupes && d.dupes.length) cards.push(`<div class="card im-card"><h4>Seen before (${d.dupes.length})</h4>${d.dupes.map(m => `<div class="im-find">${m.thumb ? `<img class="im-mini" src="${esc(m.thumb)}" alt="">` : ""}
      <div>${esc(m.name)}<small>${esc(m.kind)} · distance ${m.distance} · first analysed ${new Date(m.seen * 1000).toLocaleString()}${m.taken ? " · taken " + esc(m.taken) : ""}</small></div></div>`).join("")}</div>`);
    if (d.ocr) cards.push(`<div class="card im-card"><h4>Text in the image (OCR)</h4>${d.ocr.error ? `<p class="err">${esc(d.ocr.error)}</p>` : d.ocr.lines.length ? `<pre class="im-ocr">${esc(d.ocr.text)}</pre><small class="muted">languages: ${esc(d.ocr.langs)}</small>` : `<p class="muted">No readable text found.</p>`}</div>`);
    if (d.previews.length) cards.push(`<div class="card im-card wide"><h4>Embedded previews</h4><div class="im-prev">${d.previews.map(p =>
      `<figure><img class="im-img" style="max-height:200px" data-uri="1" alt="${esc(p.tag)}"><figcaption>${esc(p.tag)} &middot; ${p.width || "?"}&times;${p.height || "?"} &middot; ${bytes(p.bytes)}</figcaption></figure>`).join("")}</div>
      <p class="muted"><small>Thumbnails are written at capture time and often survive cropping or edits: compare them with the image above.</small></p></div>`);
    cards.push(`<div class="card im-card"><h4>Pixel data (Pillow)</h4>${kv({ format: img.format, mode: img.mode, width: img.width, height: img.height, megapixels: img.megapixels, frames: img.frames, animated: img.animated, jpeg_subsampling: img.jpeg_subsampling, jpeg_progressive: img.jpeg_progressive, error: img.error })}</div>`);
    const fx = [];
    if (fo.trailing_data) fx.push(`<p><b>Trailing data:</b> ${fo.trailing_data.bytes} bytes @ ${fo.trailing_data.offset}<br><code>${esc(fo.trailing_data.head_hex)}</code><br><code>${esc(fo.trailing_data.head_ascii)}</code></p>`);
    if (fo.embedded.length) fx.push(`<p><b>Embedded signatures</b></p>${kv(Object.fromEntries(fo.embedded.map(e => ["@ " + e.offset, e.type])))}`);
    if (fo.strings.length) fx.push(`<p><b>Interesting strings</b></p>${kv(Object.fromEntries(fo.strings.map((s, n) => [s.kind + " " + (n + 1), s.value])), true)}`);
    if (fx.length) cards.push(`<div class="card im-card wide"><h4>Forensics</h4>${fx.join("")}</div>`);
    if (d.ela) cards.push(`<div class="card im-card wide"><h4>Error Level Analysis</h4><img class="im-img" style="max-height:480px" id="imEla" alt="ELA">
      <p class="muted"><small>Regions much brighter or noisier than their surroundings were saved at a different compression level, which can indicate splicing or local edits. Heuristic only: sharp edges are always bright.</small></p></div>`);
    cards.push(reverseBox());
    cards.push(saveBox(d.token));
    if (d.notes.length) cards.push(`<div class="card im-card wide"><h4>ExifTool notes</h4><pre style="white-space:pre-wrap;margin:0">${esc(d.notes.join("\n"))}</pre></div>`);

    out.innerHTML = `${back}<div class="im-grid">${cards.join("")}</div>${tagsBlock(d)}`;
    out.classList.remove("hidden");
    $("#imPreviewImg").src = it.url;                         // properties, never markup
    $$("img[data-uri]", out).forEach((el, n) => el.src = d.previews[n].uri);
    if (d.ela) $("#imEla").src = d.ela;
    bindCommon(out); bindSave(out); bindReverse(out, it.file);
    if (fromBatch) $("#imBack").onclick = e => { e.preventDefault(); showBatch(); };
    if (g) drawMap(g);
  }

  function drawMap(g) {
    if (map) { map.remove(); map = null; }
    if (typeof L === "undefined") { $("#imMap").textContent = "Map library unavailable (offline?)"; return; }
    map = L.map("imMap").setView([g.lat, g.lon], 15);
    const key = document.body.dataset.carto;
    const tiles = key ? `https://basemaps.cartocdn.com/rastertiles/dark_all/{z}/{x}/{y}{r}.png?key=${encodeURIComponent(key)}` : "https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png";
    L.tileLayer(tiles, { maxZoom: 19, attribution: "&copy; OpenStreetMap &copy; CARTO" }).addTo(map);
    L.circleMarker([g.lat, g.lon], { radius: 8, color: "#fff", fillColor: "#ff4444", fillOpacity: 0.9 }).addTo(map);
    if (g.accuracy_m) L.circle([g.lat, g.lon], { radius: g.accuracy_m, color: "#ff4444", weight: 1 }).addTo(map);
    setTimeout(() => map && map.invalidateSize(), 50);
  }

  // ------------------------------------------------------------------ strip metadata
  const stripIn = $("#imStripFile"), stripOut = $("#imStripOut");
  $("#imStripBtn").onclick = () => stripIn.click();
  stripIn.onchange = async () => {
    const files = [...stripIn.files]; stripIn.value = "";
    if (!files.length) return;
    stripOut.classList.remove("hidden");
    stripOut.innerHTML = `<div class="card im-card wide"><h4>Stripping metadata…</h4><p class="muted">${files.length} file(s)</p></div>`;
    try {
      const fd = new FormData(); files.forEach(f => fd.append("files", f));
      const r = await fetch("/api/imgmeta/strip", { method: "POST", body: fd }); const j = await r.json();
      if (!r.ok) throw new Error(j.error || r.statusText);
      stripOut.innerHTML = `<div class="card im-card wide"><h4>Clean copies ready</h4>
        <table class="tbl"><thead><tr><th>File</th><th>Tags removed</th><th>GPS</th><th>Appended data</th><th>Size</th><th>Result</th></tr></thead><tbody>${j.report.map(x => x.error
          ? `<tr><td>${esc(x.name)}</td><td colspan="5" class="err">${esc(x.error)}</td></tr>`
          : `<tr><td>${esc(x.name)}</td><td>${x.removed}</td><td>${x.had_gps ? "removed" : "none"}</td><td>${x.trailing_bytes_removed ? x.trailing_bytes_removed + " B removed" : "none"}</td>
             <td>${bytes(x.size_before)} → ${bytes(x.size_after)}</td><td class="${x.clean ? "okv" : "err"}">${x.clean ? "verified clean" : "still has: " + esc(x.sensitive_left.join(", "))}</td></tr>`).join("")}</tbody></table>
        <p><a class="btn" href="/api/imgmeta/strip/${esc(j.download)}">Download ZIP</a> <small class="muted">Pixels are untouched (no re-encoding). Orientation and colour profile are kept. Originals are not modified.</small></p></div>`;
    } catch (e) { stripOut.innerHTML = `<div class="card im-card wide"><p class="err">Strip failed: ${esc(e.message)}</p></div>`; }
  };

  // ------------------------------------------------------------------ history
  $("#imHistoryBtn").onclick = async () => {
    stripOut.classList.remove("hidden");
    try {
      const h = await api("/api/imgmeta/history");
      stripOut.innerHTML = `<div class="card im-card wide"><h4>Remembered images (${h.length}) <button class="btn danger" id="imHistClear" style="float:right">Erase history</button></h4>
        ${h.length ? `<div class="im-prev">${h.map(x => `<figure>${x.thumb ? `<img class="im-mini big" src="${esc(x.thumb)}" alt="">` : ""}<figcaption>${esc(x.name)}<br>${esc(x.camera || "")}<br>${new Date(x.seen * 1000).toLocaleDateString()}</figcaption></figure>`).join("")}</div>`
          : `<p class="muted">Nothing remembered yet. Analysed images are stored (hashes + tiny thumbnail only) so repeats and look-alikes can be spotted.</p>`}</div>`;
      const c = $("#imHistClear"); if (c) c.onclick = async () => { if (confirm("Erase all remembered images?")) { await api("/api/imgmeta/history", { method: "DELETE" }); toast("History erased"); stripOut.classList.add("hidden"); } };
    } catch (e) { toast(e.message); }
  };
})();
