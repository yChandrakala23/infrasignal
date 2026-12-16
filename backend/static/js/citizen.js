let pubMap, pickMap, pin, pos = null, roadLayer, clusterLayer, externalLayer, wardLayer, hi, externalReq = 0;
const tabs = $$(".tabs button");

function show(t) {
  tabs.forEach(b => b.setAttribute("aria-selected", b.dataset.t === t));
  $$("section[role=tabpanel]").forEach(s => s.hidden = s.id !== t);
  if (t === "map")    { initPub();  setTimeout(() => pubMap && pubMap.invalidateSize(), 50); }
  if (t === "report") { initPick(); setTimeout(() => pickMap && pickMap.invalidateSize(), 50); }
  if (t === "plan")   { initPlan(); setTimeout(planResize, 50); }
  if (t === "explore" && window.initExplore) { initExplore(); }
}
tabs.forEach(b => b.onclick = () => { show(b.dataset.t); history.replaceState(null, "", "#" + b.dataset.t); if (b.dataset.t === "plan" && window.writeHash) writeHash(); });

/* ═══════════════════════════════════════
   PUBLIC MAP
═══════════════════════════════════════ */
const roadColor = n => n >= 3 ? "#b3261e" : n >= 1 ? "#c4781a" : "#5b6770";

async function initPub() {
  if (pubMap) return;
  pubMap = baseMap("pub");
  roadLayer = L.layerGroup().addTo(pubMap); clusterLayer = L.layerGroup().addTo(pubMap); externalLayer = L.layerGroup();
  $("#extOn").onchange = e => { if (e.target.checked) { externalLayer.addTo(pubMap); loadExternalIssues(); } else pubMap.removeLayer(externalLayer); };
  pubMap.on("moveend", () => { loadRoads(); loadExternalIssues(); });
  await Promise.all([loadRoads(), loadReports(), loadExternalIssues(), stats()]);
  $("#wardsOn").onchange = async e => {
    if (!e.target.checked) { if (wardLayer) pubMap.removeLayer(wardLayer); return; }
    const g = await api("/api/public/wards");
    wardLayer = L.geoJSON(g, {
      style: { color: "#607080", weight: 1, fillOpacity: 0.03 },
      onEachFeature: (f, l) => l.bindTooltip(`Ward ${esc(f.properties.number)} ${esc(f.properties.name || "")}: ${f.properties.reports} report(s)`, { sticky: true }),
    }).addTo(pubMap);
    wardLayer.bringToBack();
  };
  let t; $("#rq").oninput = e => { clearTimeout(t); t = setTimeout(searchRoad, 250); };
}
async function stats() {
  const s = await api("/api/public/stats");
  if (s.sample_reports) { const b = $("#banner"); b.hidden = false; b.innerHTML = `Demonstration mode: ${s.sample_reports} of the ${s.reports} reports are <b>synthetic samples</b>, and government records are sample records. They are labelled and are not real.`; }
  const [ext, wardSummary] = await Promise.all([
    api("/api/public/external-issues/summary"),
    api("/api/public/external-issues/wards"),
  ]);
  const fixCount = ext.by_source.fix_my_street || 0, sahaayaCount = ext.by_source.sahaaya || 0;
  $("#mapnote").textContent = `${s.roads} roads mapped, ${s.roadworks_on_record} BBMP work records, ${s.wards} wards (${s.ward_regime || "none"} regime). ${s.reports - s.sample_reports} citizen-submitted reports; ${fixCount} historical Fix My Street locations and ${sahaayaCount} historical Sahaaya grievances. External records are not live submissions.`;
  const topWards = wardSummary.wards.slice(0, 8);
  $("#externalSummary").innerHTML = `<div class="card" style="margin-top:10px"><b>Historical Sahaaya grievances by ward</b><p class="muted small">Ward-level records only; no exact map coordinates are supplied by this dataset.</p>${topWards.length ? `<ol>${topWards.map(w => `<li>${esc(w.ward_name)}: <b>${w.count.toLocaleString()}</b></li>`).join("")}</ol>` : '<p class="muted">No Sahaaya records imported yet.</p>'}</div>`;
}
let roadReq = 0;
async function loadRoads() {
  const my = ++roadReq, b = pubMap.getBounds();
  const g = await api("/api/public/roads?bbox=" + [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()].join(","));
  if (my !== roadReq) return;
  roadLayer.clearLayers();
  L.geoJSON(g, {
    style: f => ({ color: roadColor(f.properties.reports), weight: f.properties.reports ? 6 : 4, opacity: 0.85 }),
    onEachFeature: (f, l) => { const p = f.properties; l.bindTooltip(`${esc(p.name)}${p.ward ? ", ward " + esc(p.ward) : ""}: ${p.reports} report(s)`, { sticky: true }); l.on("click", () => openRoad(p.road_id)); },
  }).addTo(roadLayer);
}
async function loadReports() {
  const j = await api("/api/public/map");
  clusterLayer.clearLayers();
  j.clusters.forEach(c => L.circle([c.lat, c.lon], { radius: 35 + c.count * 8, color: "#b3261e", weight: 2, fillOpacity: 0.18 }).addTo(clusterLayer)
    .bindPopup(`<b>${esc(CAT[c.category] || c.category)}</b><br>${c.count} similar reports${c.road ? " on " + esc(c.road) : ""}<br>First ${dt(c.first)}, latest ${dt(c.last)}<br>Status: ${esc(STATUS[c.status] || c.status)}<br><span class="small">Citizen reports, not confirmed.</span>`));
  j.reports.forEach(r => L.circleMarker([r.lat, r.lon], { radius: 5, color: "#0d7a6b", weight: 2, fillOpacity: 0.7, dashArray: "2 3" }).addTo(clusterLayer)
    .bindPopup(`${esc(CAT[r.category] || r.category)}<br>${dt(r.date)}${r.demo ? '<br><span class="badge b-sample">SAMPLE</span>' : ""}`));
}
async function loadExternalIssues() {
  if (!externalLayer || !$("#extOn").checked) return;
  const my = ++externalReq, b = pubMap.getBounds();
  const bbox = [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()].join(",");
  const g = await api("/api/public/external-issues/map?bbox=" + encodeURIComponent(bbox));
  if (my !== externalReq) return;
  externalLayer.clearLayers();
  const renderer = L.canvas({ padding: 0.5 });
  L.geoJSON(g, {
    pointToLayer: (f, latlng) => L.circleMarker(latlng, {
      renderer, radius: 4, color: "#6b4c9a", weight: 1, fillColor: "#9b7bc4", fillOpacity: 0.75,
    }),
    onEachFeature: (f, l) => {
      const p = f.properties;
      l.bindPopup(`<b>Historical Fix My Street record</b><br>${esc(p.category || "Road issue")}${p.subcategory ? " · " + esc(p.subcategory) : ""}<br>${p.date ? dt(p.date) : "Date not recorded"}<br>${p.ward ? "Ward: " + esc(p.ward) + "<br>" : ""}${p.status ? "Status: " + esc(p.status) + "<br>" : ""}${p.location ? esc(p.location) + "<br>" : ""}<span class="small muted">Source: BBMP Fix My Street historical dataset (2022); not a live report.</span>`);
    },
  }).addTo(externalLayer);
}

async function searchRoad() {
  const q = $("#rq").value.trim(), box = $("#rres");
  if (q.length < 2) { box.innerHTML = ""; return; }
  const r = await api("/api/public/roads/search?q=" + encodeURIComponent(q));
  box.innerHTML = r.length ? r.map(x => `<button class="roadpick" data-id="${x.id}">${esc(x.name)}${x.approx ? ' <span class="muted small">(approximate shape)</span>' : ""}</button>`).join("") : `<p class="muted small">No mapped road matches "${esc(q)}".</p>`;
  $$(".roadpick", box).forEach(b => b.onclick = () => { openRoad(+b.dataset.id); box.innerHTML = ""; });
}
async function openRoad(id) {
  const p = await api("/api/public/roads/" + id), box = $("#rprofile");
  if (hi) pubMap.removeLayer(hi);
  if (p.bbox) pubMap.fitBounds([[p.bbox[1], p.bbox[0]], [p.bbox[3], p.bbox[2]]], { maxZoom: 16 });
  const cats = Object.entries(p.reports.by_category).map(([k, v]) => `<span class="chip">${esc(CAT[k] || k)}: ${v}</span>`).join("");
  const works = p.government_records.map(w => `<div style="margin:8px 0;padding:8px;border:2px ${w.provenance === "inferred" ? "dashed var(--inferred)" : "solid var(--official)"};border-radius:6px"><div>${provBadge(w.provenance)}${sample(w.sample)}</div><div style="margin-top:4px"><b>${esc(w.description)}</b></div><div class="small muted">${w.ward ? "Ward " + esc(w.ward) + ". " : ""}${w.contractor ? "Contractor: " + esc(w.contractor) + ". " : ""}${w.work_order_date ? "Work order " + dt(w.work_order_date) + ". " : ""}${esc(w.declared_status)}</div><div class="small">${esc(w.provenance_text)}</div></div>`).join("");
  box.innerHTML = `<div class="card" style="margin-top:12px"><h2>${esc(p.name)}</h2><p class="muted small">${p.length_m.toLocaleString()} m${p.wards.length ? " · ward " + p.wards.map(esc).join(", ") : ""}${p.geometry_approximate ? " · approximate shape" : ""}</p><div class="row"><span class="badge b-citizen">${p.reports.total} citizen report(s)</span><span class="muted small">${p.reports.last_30_days} in the last 30 days</span></div><div class="chips" style="margin:8px 0">${cats || '<span class="muted small">No reports yet.</span>'}</div>${p.clusters.length ? `<p class="small">${p.clusters.length} group(s) of similar reports on this road.</p>` : ""}<h4>Government records</h4>${works || '<p class="muted small">None linked.</p>'}<p class="small muted">${esc(p.government_records_note)}</p><button class="btn sm" id="rhere">Report a problem on this road</button></div>`;
  $("#rhere").onclick = () => { show("report"); };
}

/* ═══════════════════════════════════════
   REPORT FORM — landmark search
   Wired at page load because #lm-search
   is always present in the DOM.
═══════════════════════════════════════ */

function _hvM(la1, lo1, la2, lo2) {
  const R = 6371008, dLa = (la2-la1)*Math.PI/180, dLo = (lo2-lo1)*Math.PI/180;
  const a = Math.sin(dLa/2)**2 + Math.cos(la1*Math.PI/180)*Math.cos(la2*Math.PI/180)*Math.sin(dLo/2)**2;
  return R*2*Math.atan2(Math.sqrt(a), Math.sqrt(1-a));
}

function _lmStatus(msg, colour) {
  const el = $("#lm-status");
  if (!msg) { el.style.display = "none"; return; }
  el.style.cssText = `display:block;border-left:3px solid ${colour};background:color-mix(in srgb,${colour} 10%,transparent);font-size:.82rem;margin:4px 0 0;padding:5px 10px;border-radius:0 4px 4px 0`;
  el.innerHTML = msg;
}

// ── wire landmark search immediately at page load ──
(function wireLandmark() {
  const inp    = $("#lm-search");
  const drop   = $("#lm-drop");
  const clrBtn = $("#lm-clear");
  if (!inp || !drop) return;

  let _t;

  inp.addEventListener("input", function() {
    const q = this.value.trim();
    clrBtn.style.display = q ? "block" : "none";
    clearTimeout(_t);
    drop.style.display = "none"; drop.innerHTML = "";
    _lmStatus("", "");
    if (q.length < 2) return;
    _lmStatus("Searching…", "var(--ink-3)");
    _t = setTimeout(function() { doSearch(q); }, 350);
  });

  inp.addEventListener("keydown", function(e) {
    if (e.key === "Escape") { drop.style.display = "none"; }
  });

  clrBtn.addEventListener("click", function() {
    inp.value = ""; clrBtn.style.display = "none";
    drop.style.display = "none"; drop.innerHTML = "";
    _lmStatus("", "");
    var rn = $("#rn"); if (rn) rn.value = "";
  });

  document.addEventListener("click", function(e) {
    if (!inp.contains(e.target) && !drop.contains(e.target)) drop.style.display = "none";
  });

  // Also close on input blur, but only if the click was truly outside (not on a dropdown item)
  inp.addEventListener("blur", function() {
    // Small delay so mousedown on a button fires first and sets drop.style.display = "none" itself
    setTimeout(function() { drop.style.display = "none"; }, 150);
  });

  async function doSearch(q) {
    var hint = pos ? ("&lat_hint=" + pos.lat + "&lon_hint=" + pos.lon) : "&lat_hint=12.97&lon_hint=77.59";
    try {
      var roads  = await api("/api/public/roads/search?q=" + encodeURIComponent(q)).catch(function() { return []; });
      var places = await api("/api/public/geocode?q=" + encodeURIComponent(q) + hint).catch(function() { return []; });

      if (!roads.length && !places.length) {
        drop.innerHTML = '<div style="padding:10px 14px;font-size:.88rem;color:var(--ink-3)">No results — try a different name or tap the map.</div>';
        drop.style.display = "block";
        _lmStatus("No results found.", "var(--ink-3)");
        return;
      }

      var html = "";
      if (roads.length) {
        html += '<div style="padding:5px 14px 2px;font-size:.72rem;font-weight:700;color:var(--ink-3);text-transform:uppercase">Mapped roads</div>';
        roads.slice(0, 4).forEach(function(x) {
          html += '<button type="button" class="lm-opt" data-lat="' + x.lat + '" data-lon="' + x.lon + '" data-name="' + esc(x.name) + '" style="display:flex;align-items:center;gap:10px;width:100%;text-align:left;padding:9px 14px;border:0;border-bottom:1px solid var(--line);background:none;cursor:pointer;font:inherit;color:var(--ink)"><span>🛣</span><span>' + esc(x.name) + '</span></button>';
        });
      }
      if (places.length) {
        html += '<div style="padding:5px 14px 2px;font-size:.72rem;font-weight:700;color:var(--ink-3);text-transform:uppercase">Landmarks &amp; addresses</div>';
        places.slice(0, 5).forEach(function(x) {
          var short = x.name.split(",").slice(0, 3).join(",").trim();
          var dist  = pos ? (' <span style="color:var(--ink-3);font-size:.78rem">' + Math.round(_hvM(pos.lat, pos.lon, x.lat, x.lon)) + ' m</span>') : "";
          html += '<button type="button" class="lm-opt" data-lat="' + x.lat + '" data-lon="' + x.lon + '" data-name="' + esc(short) + '" style="display:flex;align-items:center;gap:10px;width:100%;text-align:left;padding:9px 14px;border:0;border-bottom:1px solid var(--line);background:none;cursor:pointer;font:inherit;color:var(--ink)"><span>📍</span><span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">' + esc(short) + '</span>' + dist + '</button>';
        });
      }

      drop.innerHTML = html;
      drop.style.display = "block";
      _lmStatus("", "");

      drop.querySelectorAll(".lm-opt").forEach(function(btn) {
        btn.addEventListener("mouseenter", function() { this.style.background = "var(--paper)"; });
        btn.addEventListener("mouseleave", function() { this.style.background = "none"; });
        // Use mousedown + preventDefault to stop the input losing focus before click fires
        btn.addEventListener("mousedown", function(e) {
          e.preventDefault();  // ← stops blur on inp, keeps dropdown visible until we're done
          var lat  = parseFloat(this.dataset.lat);
          var lon  = parseFloat(this.dataset.lon);
          var name = this.dataset.name;
          inp.value = name;
          var rn = $("#rn"); if (rn) rn.value = name;
          clrBtn.style.display = "block";
          drop.style.display = "none"; drop.innerHTML = "";
          if (pickMap) pickMap.setView([lat, lon], 16, { animate: true });
          setPin(lat, lon, null);
          _lmStatus("📍 <b>" + esc(name) + "</b> — tap the map to pinpoint exactly.", "var(--official)");
          inp.blur();  // manually remove focus after we're done
        });
      });
    } catch(e) {
      _lmStatus("Search failed — tap the map to place your pin.", "var(--inferred)");
    }
  }
})();

/* ═══════════════════════════════════════
   REPORT FORM — map + pin
═══════════════════════════════════════ */

async function initPick() {
  if (pickMap) return;
  const cats = await api("/api/public/categories");
  $("#cat").innerHTML = `<option value="auto">Suggest from my description</option>` + cats.map(c => `<option value="${esc(c.key)}">${esc(c.label)}</option>`).join("");
  watchDescription();
  pickMap = baseMap("pick");
  pickMap.invalidateSize();   // the map is created after an awaited request: size it once it exists
  pickMap.on("click", e => setPin(e.latlng.lat, e.latlng.lng, null));
  api("/api/public/roads").then(g => L.geoJSON(g, { style: { color: "#5b6770", weight: 3, opacity: .55 }, interactive: false }).addTo(pickMap));
}
/* ---------- AI suggestion: the text is sent to /api/public/classify as the citizen types (nothing is stored) ---------- */
let aiTimer, aiSeq = 0;
function watchDescription() {
  $("#desc").addEventListener("input", () => {
    clearTimeout(aiTimer);
    const text = $("#desc").value.trim();
    if (text.length < 12) { $("#aihint").innerHTML = ""; return; }
    aiTimer = setTimeout(() => suggest(text), 700);
  });
  $("#cat").addEventListener("change", () => { if ($("#cat").value !== "auto") $("#aihint").dataset.chosen = "1"; else delete $("#aihint").dataset.chosen; });
}
async function suggest(text) {
  const my = ++aiSeq;
  try {
    const j = await api("/api/public/classify", { method: "POST", form: { text } });
    if (my !== aiSeq) return;   // a newer keystroke is already being classified
    const box = $("#aihint");
    if (j.status === "confident") {
      box.innerHTML = `<div class="sugg sure"><b>This looks like: ${esc(j.categories[j.category] || j.label)}</b> <span class="muted small">(${pct(j.confidence)} sure, a suggestion only)</span>
        <div class="row"><button type="button" class="btn sm" id="useSugg">Use this</button><span class="small muted">Not right? Pick another type below.</span></div></div>`;
      $("#useSugg").onclick = () => { $("#cat").value = j.category; toast("Type set to " + (j.categories[j.category] || j.category)); };
    } else {
      box.innerHTML = `<div class="sugg"><b>We could not tell the type of problem from this text.</b> <span class="small">${esc(j.reason || "")}</span><div class="small muted">Please pick the closest type below. Your report is accepted either way.</div></div>`;
    }
  } catch (e) { $("#aihint").innerHTML = ""; }   // suggestion is optional: the form works without it
}
async function setPin(lat, lon, acc) {
  pos = { lat, lon, acc };
  if (pin) pin.setLatLng([lat, lon]);
  else pin = L.marker([lat, lon], { draggable: true }).addTo(pickMap).on("dragend", e => { const p = e.target.getLatLng(); setPin(p.lat, p.lng, null); });
  if (pickMap) pickMap.setView([lat, lon], Math.max(pickMap.getZoom(), 16));
  const box = $("#locbox");
  box.className = "where"; box.textContent = "Finding nearest road…";
  try {
    const [j, rg] = await Promise.all([
      api(`/api/public/locate?lat=${lat}&lon=${lon}`),
      api(`/api/public/reverse-geocode?lat=${lat}&lon=${lon}`).catch(() => null),
    ]);
    box.innerHTML = `<b>${j.road ? esc(j.road.name) : "No mapped road within 60 m"}</b><br><span class="small">${j.ward ? esc(j.ward) : "Ward not found"}${acc ? " · GPS ~" + Math.round(acc) + " m" : ""}</span>` +
      (j.road ? `<br><span class="small muted">${j.road.gov_status === "unmatched" ? "No government work record linked to this road yet." : "A government work record may be linked to this road."}</span>` : `<br><span class="small muted">You can still send the report — it will be kept for review.</span>`);
    // Auto-fill name fields if empty
    const fillName = (rg && rg.name) ? rg.name : (j.road ? j.road.name : "");
    if (fillName) {
      const rnEl = $("#rn"); if (rnEl && !rnEl.value) rnEl.value = fillName;
      const lmEl = $("#lm-search"); if (lmEl && !lmEl.value) { lmEl.value = fillName; $("#lm-clear").style.display = "block"; }
      _lmStatus("📍 <b>" + esc(fillName) + "</b>", "var(--ok)");
    }
  } catch(e) { box.textContent = e.message; }
}

$("#gpsBtn").onclick = () => {
  if (!navigator.geolocation) return toast("Location is not available in this browser. Tap the map instead.", true);
  navigator.geolocation.getCurrentPosition(p => setPin(p.coords.latitude, p.coords.longitude, p.coords.accuracy), () => toast("Could not get your location. Tap the map instead.", true), { enableHighAccuracy: true, timeout: 10000 });
};

/* ═══════════════════════════════════════
   PHOTO + SUBMIT
═══════════════════════════════════════ */
$("#ph").onchange = e => {
  const files = [...e.target.files], prev = $("#prev"); prev.innerHTML = "";
  if (files.length > 3) { toast("Choose at most 3 photos", true); e.target.value = ""; return; }
  files.forEach(f => { const i = new Image(); i.src = URL.createObjectURL(f); i.alt = "Selected photo"; prev.append(i); });
};
$("#f").onsubmit = async e => {
  e.preventDefault();
  const err = $("#ferr"); err.hidden = true;
  if (!pos) { err.hidden = false; err.textContent = "Choose the location first — search for a landmark or tap the map."; return; }
  const fd = new FormData();
  fd.append("category", $("#cat").value); fd.append("description", $("#desc").value);
  fd.append("road_name", $("#rn").value); fd.append("contact", $("#ct").value);
  fd.append("lat", pos.lat); fd.append("lon", pos.lon);
  if (pos.acc) fd.append("accuracy_m", pos.acc);
  [...$("#ph").files].forEach(f => fd.append("photos", f));
  const btn = $("#submitBtn"); btn.disabled = true; btn.textContent = "Sending…";
  try {
    const r = await fetch("/api/reports", { method: "POST", body: fd }), j = await r.json();
    if (!r.ok) throw new Error(typeof j.detail === "string" ? j.detail : "Check the form and try again");
    try { localStorage.setItem("is_last", JSON.stringify({ ref: j.ref, token: j.token })); } catch { }
    e.target.reset(); $("#prev").innerHTML = ""; $("#aihint").innerHTML = ""; _lmStatus("", "");
    $("#lm-search").value = ""; $("#lm-clear").style.display = "none";
    $("#done").innerHTML = `<div class="receipt"><h2>Report received</h2><p>Reference <span class="code">${esc(j.ref)}</span><br>Tracking code <span class="code">${esc(j.token)}</span></p>
      <p class="small"><b>Write both down now.</b> The tracking code is shown only once.</p>
      <p class="small">Type: <b>${esc(j.category_label)}</b> ${{ citizen: "(chosen by you)", ai_auto: "(sorted automatically from your description; staff can correct it)", needs_review: "(we could not tell from your description, so staff will sort it)" }[j.category_source] || ""}</p>
      <p class="small">Location: ${j.location.road ? esc(j.location.road) : "no mapped road within 60 m (kept for review)"}${j.location.ward ? ", " + esc(j.location.ward) : ""}.</p>
      ${j.grouped_with_similar ? '<p class="small">It was grouped with similar reports nearby.</p>' : ""}${j.duplicate ? '<p class="small">This looks like a repeat of a report you just sent.</p>' : ""}</div>`;
    loadReports();
  } catch (x) { err.hidden = false; err.textContent = x.message; }
  btn.disabled = false; btn.textContent = "Send report";
};

/* ═══════════════════════════════════════
   TRACK A REPORT
═══════════════════════════════════════ */
$("#tf").onsubmit = async e => {
  e.preventDefault();
  try {
    const j = await api(`/api/reports/track?ref=${encodeURIComponent($("#ref").value.trim())}&token=${encodeURIComponent($("#tok").value.trim())}`);
    $("#tr").innerHTML = `<div class="card"><h2>${esc(j.ref)}: ${esc(j.category_label)}</h2><p>Status: <b>${esc(STATUS[j.status] || j.status)}</b></p><p class="muted small">${j.road ? esc(j.road) + ", " : ""}${esc(j.ward || "")}</p><p>${j.cluster ? `Grouped with ${j.cluster.report_count - 1} other nearby report(s).` : "Not grouped with other reports so far."}</p><p>${j.related_roadworks.length ? "Related government work: " + j.related_roadworks.map(x => esc(x.description)).join("; ") : "No confirmed related government work."}</p><ul class="steps">${j.history.map(h => `<li><b>${esc(STATUS[h.status] || h.status)}</b> · ${dtt(h.at)}${h.note ? "<br>" + esc(h.note) : ""}</li>`).join("")}</ul></div>`;
  } catch (x) { $("#tr").innerHTML = `<div class="notice bad">${esc(x.message)}</div>`; }
};
try { const s = JSON.parse(localStorage.getItem("is_last")); if (s) { $("#ref").value = s.ref; $("#tok").value = s.token; } } catch { }
const TAB_IDS = ["map", "explore", "plan", "report", "track", "dashcam", "about"];
const hashTab = () => location.hash.slice(1).split("/")[0];
show(TAB_IDS.includes(hashTab()) ? hashTab() : "map");
window.addEventListener("hashchange", () => { if (TAB_IDS.includes(hashTab())) show(hashTab()); });

// ---------------------------------------------------------------------------
// Dashcam upload (citizen tab) and the confirmed-damage layer on the public map
// ---------------------------------------------------------------------------
(function initDashcamUpload() {
  const form = document.getElementById("dc-form");
  if (!form) return;
  const errEl = document.getElementById("dc-err"), doneEl = document.getElementById("dc-done");
  const dl = document.getElementById("dc-dl-gpx");
  if (dl) dl.onclick = () => {
    const pts = [[12.9716, 77.5946], [12.9720, 77.5950], [12.9724, 77.5954], [12.9728, 77.5958]];
    const gpx = `<?xml version="1.0" encoding="UTF-8"?>\n<gpx version="1.1" creator="InfraSignal example" xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>\n` +
      pts.map((p, i) => `<trkpt lat="${p[0]}" lon="${p[1]}"><time>2026-01-01T10:00:${String(i * 5).padStart(2, "0")}Z</time></trkpt>`).join("\n") + `\n</trkseg></trk></gpx>`;
    const a = Object.assign(document.createElement("a"), { href: URL.createObjectURL(new Blob([gpx], { type: "application/gpx+xml" })), download: "example_track.gpx" });
    a.click();
  };
  const fail = t => { errEl.textContent = t; errEl.hidden = false; };
  form.onsubmit = async e => {
    e.preventDefault(); errEl.hidden = true; doneEl.innerHTML = "";
    const v = document.getElementById("dc-video").files[0], t = document.getElementById("dc-track").files[0];
    if (!v) return fail("Please choose a video file.");
    if (!t) return fail("Please choose a GPS track file.");
    if (v.size > 300 * 1024 * 1024) return fail("The video is larger than 300 MB.");
    const btn = document.getElementById("dc-submit"); btn.disabled = true; btn.textContent = "Uploading\u2026";
    try {
      const fd = new FormData(); fd.append("video", v); fd.append("track_file", t);
      const r = await fetch("/api/public/dashcam/upload", { method: "POST", body: fd });
      const j = await r.json().catch(() => ({}));
      if (r.status === 503 || r.status === 403) document.getElementById("dc-off").hidden = false;
      if (!r.ok) throw new Error(typeof j.detail === "string" ? j.detail : "Upload failed (" + r.status + ")");
      doneEl.innerHTML = `<div class="receipt"><p><b>Uploaded.</b> Reference: <span class="code">${esc(String(j.session_id))}</span></p><p class="muted small">${esc(j.message)}</p></div>`;
      form.reset();
    } catch (err) { fail(err.message); }
    finally { btn.disabled = false; btn.textContent = "Upload and scan"; }
  };
})();

(function dashcamLayer() {
  const LABEL = { D00: "Longitudinal crack", D10: "Transverse crack", D20: "Alligator crack", D40: "Pothole" };
  const wait = setInterval(() => {
    if (typeof pubMap === "undefined" || !pubMap) return;
    clearInterval(wait);
    fetch("/api/public/dashcam").then(r => r.json()).then(j => {
      (j.detections || []).forEach(d => L.circleMarker([d.lat, d.lon], { radius: 6, color: "#b45309", fillColor: "#f59e0b", fillOpacity: .85, weight: 2 })
        .bindPopup(`<b>${esc(LABEL[d.damage_class] || d.damage_class)}</b><br>Found in dashcam footage and confirmed by an officer${d.sample ? " (sample data)" : ""}<br>${esc(String(d.date || ""))}`).addTo(pubMap));
    }).catch(() => {});
  }, 300);
})();
