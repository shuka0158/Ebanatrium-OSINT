"use strict";
/* Image metadata extractor page. Relies on $, $$, esc, toast from app.js.
   Every server-supplied string goes through esc(): metadata is attacker-controlled. */
(() => {
  const fileIn = $("#imFile"), drop = $("#imDrop"), out = $("#imResult");
  let last = null, map = null, objUrl = null;

  $("#imUploadBtn").onclick = () => fileIn.click();
  fileIn.onchange = () => { if (fileIn.files[0]) run(fileIn.files[0]); fileIn.value = ""; };
  drop.onclick = e => { if (e.target === drop || e.target.tagName === "B") fileIn.click(); };
  ["dragenter", "dragover"].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", e => { const f = e.dataTransfer.files[0]; if (f) run(f); });
  $("#imDownload").onclick = () => {
    if (!last) return;
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([JSON.stringify(last, null, 2)], { type: "application/json" }));
    a.download = (last.file.name || "image") + ".metadata.json"; a.click(); URL.revokeObjectURL(a.href);
  };

  async function run(file) {
    drop.classList.add("busy"); $("#imBusy").classList.remove("hidden");
    try {
      const fd = new FormData(); fd.append("file", file);
      const r = await fetch("/api/imgmeta", { method: "POST", body: fd });
      if (r.status === 401) { location.href = "/login"; return; }
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(j.error || (r.status === 413 ? "file too large (40 MB max)" : r.statusText));
      last = j;
      if (objUrl) URL.revokeObjectURL(objUrl);
      objUrl = URL.createObjectURL(file);
      render(j);
      $("#imDownload").classList.remove("hidden");
    } catch (e) { toast("Analysis failed: " + e.message); }
    finally { drop.classList.remove("busy"); $("#imBusy").classList.add("hidden"); }
  }

  const kv = (obj, copy) => `<dl class="im-kv">${Object.entries(obj).filter(([, v]) => v !== null && v !== undefined && v !== "")
    .map(([k, v]) => `<dt>${esc(k.replace(/_/g, " "))}</dt><dd${copy ? ' class="copy" title="click to copy"' : ""}>${esc(typeof v === "object" ? JSON.stringify(v) : v)}</dd>`).join("")}</dl>`;
  const fmtVal = v => typeof v === "object" && v !== null ? JSON.stringify(v) : String(v);
  const bytes = n => n < 1024 ? n + " B" : n < 1048576 ? (n / 1024).toFixed(1) + " KB" : (n / 1048576).toFixed(2) + " MB";

  function render(d) {
    const f = d.file, fo = d.forensics, g = d.gps;
    const cards = [];
    cards.push(`<div class="card im-card"><h4>Image</h4><img class="im-img" id="imPreviewImg" alt="uploaded image"></div>`);
    cards.push(`<div class="card im-card"><h4>File</h4>${kv({ name: f.name, size: bytes(f.size), type: f.type, engine: f.engine, tags_found: d.tag_count,
      entropy: fo.entropy, ...f.hashes, ...(d.image.hashes || {}) }, true)}</div>`);
    if (d.findings.length)
      cards.push(`<div class="card im-card wide"><h4>Findings (${d.findings.length})</h4>${d.findings.map(x =>
        `<div class="im-find"><span class="im-lvl ${esc(x.level)}">${esc(x.level)}</span><div>${esc(x.title)}${x.detail ? `<small>${esc(x.detail)}</small>` : ""}</div></div>`).join("")}</div>`);
    if (Object.keys(d.summary).length) cards.push(`<div class="card im-card"><h4>Key facts</h4>${kv(d.summary)}</div>`);
    if (g) cards.push(`<div class="card im-card"><h4>Location</h4>${kv({ latitude: g.lat, longitude: g.lon, altitude_m: g.alt_m, direction_deg: g.direction,
      speed: g.speed, gps_time: g.timestamp, accuracy_m: g.accuracy_m })}
      <p><a href="${esc(g.links.osm)}" target="_blank" rel="noopener noreferrer">OpenStreetMap</a> &middot;
      <a href="${esc(g.links.google)}" target="_blank" rel="noopener noreferrer">Google Maps</a></p><div id="imMap"></div></div>`);
    if (d.previews.length) cards.push(`<div class="card im-card wide"><h4>Embedded previews</h4><div class="im-prev">${d.previews.map(p =>
      `<figure><img class="im-img" style="max-height:200px" data-uri="1" alt="${esc(p.tag)}"><figcaption>${esc(p.tag)} &middot; ${p.width || "?"}&times;${p.height || "?"} &middot; ${bytes(p.bytes)}</figcaption></figure>`).join("")}</div>
      <p class="muted"><small>Thumbnails are written at capture time and often survive cropping or edits &mdash; compare them with the image above.</small></p></div>`);
    const img = d.image;
    cards.push(`<div class="card im-card"><h4>Pixel data (Pillow)</h4>${kv({ format: img.format, mode: img.mode, width: img.width, height: img.height,
      megapixels: img.megapixels, frames: img.frames, animated: img.animated, jpeg_subsampling: img.jpeg_subsampling, jpeg_progressive: img.jpeg_progressive, error: img.error })}</div>`);
    const fx = [];
    if (fo.trailing_data) fx.push(`<p><b>Trailing data:</b> ${fo.trailing_data.bytes} bytes @ ${fo.trailing_data.offset}<br><code>${esc(fo.trailing_data.head_hex)}</code><br><code>${esc(fo.trailing_data.head_ascii)}</code></p>`);
    if (fo.embedded.length) fx.push(`<p><b>Embedded signatures</b></p>${kv(Object.fromEntries(fo.embedded.map(e => ["@ " + e.offset, e.type])))}`);
    if (fo.strings.length) fx.push(`<p><b>Interesting strings</b></p>${kv(Object.fromEntries(fo.strings.map((s, i) => [s.kind + " " + (i + 1), s.value])), true)}`);
    if (fx.length) cards.push(`<div class="card im-card wide"><h4>Forensics</h4>${fx.join("")}</div>`);
    if (d.ela) cards.push(`<div class="card im-card wide"><h4>Error Level Analysis</h4><img class="im-img" style="max-height:480px" id="imEla" alt="ELA">
      <p class="muted"><small>Regions that look much brighter or noisier than their surroundings were saved at a different compression level, which can indicate splicing or local edits.
      Heuristic only: sharp edges and high-contrast areas are always bright.</small></p></div>`);
    if (d.notes.length) cards.push(`<div class="card im-card wide"><h4>ExifTool notes</h4><pre style="white-space:pre-wrap;margin:0">${esc(d.notes.join("\n"))}</pre></div>`);

    const groups = Object.entries(d.groups).map(([name, tags]) =>
      `<details class="im-grp" ${["IFD0", "ExifIFD", "GPS", "XMP-x"].includes(name) ? "open" : ""}><summary>${esc(name)}<span>${Object.keys(tags).length}</span></summary>
       <table>${Object.entries(tags).map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(fmtVal(v))}</td></tr>`).join("")}</table></details>`).join("");

    out.innerHTML = `<div class="im-grid">${cards.join("")}</div>
      <h3 style="margin-top:22px">All tags <small class="muted">${d.tag_count} across ${Object.keys(d.groups).length} groups</small></h3>
      <input id="imFilter" type="search" placeholder="Filter tags and values…">${groups}`;
    out.classList.remove("hidden");

    // untrusted-ish strings set as properties, never as markup
    $("#imPreviewImg").src = objUrl;
    $$("img[data-uri]", out).forEach((el, i) => el.src = d.previews[i].uri);
    if (d.ela) $("#imEla").src = d.ela;
    $$(".im-kv dd.copy", out).forEach(el => el.onclick = () => navigator.clipboard.writeText(el.textContent).then(() => toast("Copied")));
    $("#imFilter").oninput = e => {
      const q = e.target.value.toLowerCase();
      $$(".im-grp", out).forEach(gr => {
        let any = false;
        $$("tr", gr).forEach(tr => { const m = !q || tr.textContent.toLowerCase().includes(q); tr.style.display = m ? "" : "none"; tr.classList.toggle("hit", !!q && m); any ||= m; });
        gr.style.display = any ? "" : "none"; if (q && any) gr.open = true;
      });
    };
    if (g) drawMap(g);
  }

  function drawMap(g) {
    if (map) { map.remove(); map = null; }
    if (typeof L === "undefined") { $("#imMap").textContent = "Map library unavailable (offline?)"; return; }
    map = L.map("imMap").setView([g.lat, g.lon], 15);
    const key = document.body.dataset.carto;
    const tiles = key ? `https://basemaps.cartocdn.com/rastertiles/dark_all/{z}/{x}/{y}{r}.png?key=${encodeURIComponent(key)}`
                      : "https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png";
    L.tileLayer(tiles, { maxZoom: 19, attribution: "&copy; OpenStreetMap &copy; CARTO" }).addTo(map);
    L.circleMarker([g.lat, g.lon], { radius: 8, color: "#fff", fillColor: "#ff4444", fillOpacity: 0.9 }).addTo(map);
    if (g.accuracy_m) L.circle([g.lat, g.lon], { radius: g.accuracy_m, color: "#ff4444", weight: 1 }).addTo(map);
    setTimeout(() => map && map.invalidateSize(), 50);
  }
})();
