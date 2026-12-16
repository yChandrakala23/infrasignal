/* Government monitoring > Dashcam damage: upload footage, then confirm or reject what the model found. */
const DC_CLASS = { D00: "Longitudinal crack", D10: "Transverse crack", D20: "Alligator crack", D40: "Pothole" };
const DC_STATE = { unverified: ["b-inferred", "AI suggestion, unverified"], confirmed: ["b-ok", "Confirmed"], rejected: ["b-neutral", "Rejected"] };
const DC_COLOR = { unverified: "#c4781a", confirmed: "#2d7a3e", rejected: "#6b767e" };   // the existing palette
const camIcon = color => L.divIcon({ className: "", iconSize: [16, 16], html: `<span class="pin-cam"${color ? ` style="background:${color}"` : ""}></span>` });

ME.views.dashcam = async el => {
  const f = { status: "", min_confidence: "", matched: "" }; let page = 1, sel = null;
  el.innerHTML = `<h1>Dashcam damage</h1><p class="muted">The model suggests damage in footage; an officer decides. Only confirmed findings appear on citizen route plans, without images.</p>
   <div class="grid g4" id="dc-stats"></div><div class="chips" id="dc-classes" style="margin-top:12px"></div><div id="dc-model"></div>
   <details class="card" style="margin:16px 0"><summary>Upload footage</summary>
     <form id="dc-up"><div class="grid g3"><div><label for="dc-video">Video (mp4, avi, mov)</label><input id="dc-video" type="file" accept=".mp4,.avi,.mov"></div>
     <div><label for="dc-images">or photos</label><input id="dc-images" type="file" accept="image/jpeg,image/png" multiple></div>
     <div><label for="dc-track">GPS track (gpx, csv)</label><input id="dc-track" type="file" accept=".gpx,.csv"></div></div>
     <p class="small muted">A video needs a GPS track. Photos can use their own GPS data. Frames that cannot be placed are skipped, never guessed.</p>
     <label class="row" style="font-weight:400"><input type="checkbox" id="dc-demo"> This is demonstration footage (labelled SAMPLE everywhere)</label>
     <button class="btn" id="dc-send">Upload and analyse</button></form><div id="dc-sessions" style="margin-top:12px"></div></details>
   <div class="filters"><div><label for="dc-fs">Status</label><select id="dc-fs" data-k="status"><option value="">All</option><option value="unverified">Unverified</option><option value="confirmed">Confirmed</option><option value="rejected">Rejected</option></select></div>
     <div><label for="dc-fc">Confidence</label><select id="dc-fc" data-k="min_confidence"><option value="">Any</option><option value="0.5">50% or more</option><option value="0.7">70% or more</option><option value="0.9">90% or more</option></select></div>
     <div><label for="dc-fm">Citizen report nearby</label><select id="dc-fm" data-k="matched"><option value="">All</option><option value="false">No, newly found</option><option value="true">Yes</option></select></div></div>
   <p class="small muted">Keyboard: with a finding selected, press <b>C</b> to confirm or <b>R</b> to reject.</p>
   <div class="cam"><div><div class="cam-list" id="dc-list"></div><div class="pager" id="dc-pager"></div></div><div id="dc-map" class="map" style="height:620px"></div></div>`;
  const map = baseMap("dc-map"), layer = L.layerGroup().addTo(map), marks = {};

  const stats = async () => {
    const s = await api("/api/gov/dashcam/stats");
    $("#dc-stats").innerHTML = [[s.by_status.unverified, "Waiting for review", "warn"], [s.by_status.confirmed, "Confirmed"], [s.by_status.rejected, "Rejected"],
      [pct(s.confirmation_rate), "Share of reviewed findings confirmed"]].map(([v, t, c]) => `<div class="stat ${c || ""}"><b>${v}</b><span>${t}</span></div>`).join("");
    $("#dc-classes").innerHTML = Object.entries(s.by_class).map(([k, v]) => `<span class="chip">${esc(DC_CLASS[k])} <b>${v}</b></span>`).join("");
    $("#dc-model").innerHTML = s.model_loaded ? "" : `<div class="notice" style="margin-top:16px"><b>Detection is off.</b> No model weights are loaded, so new footage cannot be analysed. Set DASHCAM_MODEL_PATH and restart (see docs/dashcam.md).</div>`;
    $("#dc-send").disabled = !s.model_loaded;
  };
  const sessions = async () => {
    const r = await api("/api/gov/dashcam/sessions");
    $("#dc-sessions").innerHTML = r.length ? table([{ h: "Upload", f: x => "#" + x.id + sample(x.demo) }, { h: "When", f: x => dtt(x.created_at) }, { h: "State", f: x => esc(label(x.status)) },
      { h: "Frames", cls: "right", f: x => x.frames ?? "–" }, { h: "Found", cls: "right", f: x => x.detections ?? "–" }, { h: "Note", cls: "desc", f: x => esc(x.message || "") }], r) : "";
  };
  const select = id => { sel = id; const card = $(`.cam-item[data-id="${id}"]`, el); if (card) { card.focus({ preventScroll: true }); card.scrollIntoView({ block: "nearest" }); } $$(".cam-item", el).forEach(c => c.classList.toggle("sel", +c.dataset.id === id)); const m = marks[id]; if (m) { map.setView(m.getLatLng(), Math.max(map.getZoom(), 16)); m.openTooltip(); } };
  const draw = async () => {
    const r = await api("/api/gov/dashcam/detections" + qs({ ...f, page, page_size: 100 }));
    const box = $("#dc-list"); layer.clearLayers();
    box.innerHTML = r.items.length ? r.items.map(d => { const [c, t] = DC_STATE[d.status] || ["b-neutral", d.status]; return `<div class="card cam-item" data-id="${d.id}" tabindex="0">
      ${d.crop_url ? `<img alt="${esc(DC_CLASS[d.damage_class])}" data-src="${esc(d.crop_url)}">` : '<div class="noimg">No image</div>'}
      <div><b>${esc(DC_CLASS[d.damage_class] || d.damage_class)}</b> ${sample(d.is_demo)}${d.origin === "citizen" ? ' <span class="badge b-neutral">Citizen upload</span>' : ""}<div class="small muted">${pct(d.confidence)} confidence · ${dtt(d.frame_timestamp)}</div>
      <div><span class="badge ${c}">${t}</span>${d.matched_report_id ? ' <span class="badge b-citizen">Also reported</span>' : ""}</div>
      ${d.status === "unverified" ? `<div class="row" style="margin-top:8px"><button class="btn sm" data-a="confirm">Confirm</button><button class="btn ghost sm" data-a="reject">Reject</button></div>` : ""}</div></div>`; }).join("")
      : `<div class="empty">No findings in this view.</div>`;
    const pts = [];
    r.items.forEach(d => { marks[d.id] = L.marker([d.lat, d.lon], { icon: camIcon(DC_COLOR[d.status]) }).addTo(layer).bindTooltip(`${DC_CLASS[d.damage_class] || d.damage_class}, ${pct(d.confidence)}`).on("click", () => select(d.id)); pts.push([d.lat, d.lon]); });
    if (pts.length) map.fitBounds(pts, { padding: [30, 30], maxZoom: 16 });
    $("#dc-pager").innerHTML = `<button class="btn ghost sm" id="dc-pv" ${page <= 1 ? "disabled" : ""}>Previous</button><span class="small">${r.total} finding(s), page ${page}</span><button class="btn ghost sm" id="dc-nx" ${page * 100 >= r.total ? "disabled" : ""}>Next</button>`;
    $("#dc-pv").onclick = () => { page--; draw(); }; $("#dc-nx").onclick = () => { page++; draw(); };
    $$(".cam-item", box).forEach(card => {
      card.onclick = async e => {
        const a = e.target.dataset.a, id = +card.dataset.id;
        if (!a) return select(id);
        try { await api(`/api/gov/dashcam/detections/${id}/review`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action: a }) }); toast(a === "confirm" ? "Confirmed" : "Rejected"); await Promise.all([draw(), stats()]); }
        catch (x) { toast(x.message, true); }
      };
      card.onkeydown = e => {
        if (e.target !== card) return;
        if (e.key === "Enter") return select(+card.dataset.id);
        const b = card.querySelector(`[data-a="${{ c: "confirm", r: "reject" }[e.key.toLowerCase()]}"]`);
        if (b && !e.ctrlKey && !e.metaKey) { e.preventDefault(); b.click(); }
      };
    });
    for (const img of $$("img[data-src]", box)) {  // images need the sign-in header
      fetch(img.dataset.src, { headers: { Authorization: "Bearer " + Auth.get().token } }).then(x => x.ok ? x.blob() : null).then(b => { if (b) img.src = URL.createObjectURL(b); });
    }
  };
  $$("[data-k]", el).forEach(i => i.onchange = () => { f[i.dataset.k] = i.value; page = 1; draw(); });
  $("#dc-up").onsubmit = async e => {
    e.preventDefault();
    const fd = new FormData(), v = $("#dc-video").files[0], t = $("#dc-track").files[0];
    if (v) fd.append("video", v); [...$("#dc-images").files].forEach(x => fd.append("images", x)); if (t) fd.append("track_file", t);
    fd.append("is_demo", $("#dc-demo").checked);
    const b = $("#dc-send"); b.disabled = true; b.textContent = "Uploading…";
    try { const j = await api("/api/gov/dashcam/sessions", { method: "POST", body: fd }); toast(`Upload #${j.session_id} queued`); e.target.reset(); await sessions(); }
    catch (x) { toast(x.message, true); }
    b.disabled = false; b.textContent = "Upload and analyse";
  };
  await Promise.all([stats(), sessions(), draw()]);
};
