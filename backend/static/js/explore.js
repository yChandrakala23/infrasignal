/* Citizen portal: "Explore" tab. Problem spots, dashcam findings, roads and wards on one map,
   with a filterable list so issues can be found without hunting for dots. */
let pubMap, roadLayer, clusterLayer, camLayer, wardLayer, hi, roadTotal = 0, roadReq = 0;
let explore = { clusters: [], reports: [], cams: [], category: "" };
const roadColor = n => n >= 3 ? "#d93025" : n >= 1 ? "#e8710a" : "#80868b";

async function initPub() {
  if (pubMap) return;
  pubMap = baseMap("pub", { zoomControl: false });
  L.control.zoom({ position: "bottomright" }).addTo(pubMap);
  roadLayer = L.layerGroup().addTo(pubMap);
  camLayer = L.layerGroup().addTo(pubMap);
  clusterLayer = L.layerGroup().addTo(pubMap);
  wardLayer = L.layerGroup().addTo(pubMap);
  pubMap.on("moveend", () => { loadRoads(); renderSpotList(); });
  const layers = { reports: clusterLayer, cams: camLayer, roads: roadLayer, wards: wardLayer };
  $$("[data-layer]", $("#map")).forEach(c => c.onchange = async () => {
    const layer = layers[c.dataset.layer];
    if (!c.checked) return pubMap.removeLayer(layer);
    layer.addTo(pubMap);
    if (c.dataset.layer === "wards" && !layer.getLayers().length) {
      const g = await api("/api/public/wards");
      L.geoJSON(g, { style: { color: "#607080", weight: 1, fillOpacity: 0.03 },
        onEachFeature: (f, l) => l.bindTooltip(`Ward ${esc(f.properties.number)} ${esc(f.properties.name || "")}: ${f.properties.reports} report(s)`, { sticky: true }) }).addTo(layer);
    }
  });
  let t; $("#rq").oninput = () => { clearTimeout(t); t = setTimeout(searchRoad, 300); };
  await stats();
  await Promise.all([loadRoads(), loadReports()]);
}

async function stats() {
  const s = await api("/api/public/stats");
  roadTotal = s.roads;
  const notes = [];
  if (s.sample_reports) notes.push(`${s.sample_reports} of the ${s.reports} reports are <b>synthetic samples</b>`);
  if (s.sample_roadworks) notes.push(`${s.sample_roadworks} of the ${s.roadworks_on_record} government work records are <b>samples</b>`);
  if (notes.length) { const b = $("#banner"); b.hidden = false; b.innerHTML = `Demonstration data: ${notes.join(" and ")}. They are labelled and are not real.`; }
}

async function loadReports() {
  if (!pubMap) return;
  const [j, cams] = await Promise.all([api("/api/public/map"), api("/api/public/dashcam").catch(() => ({ detections: [] }))]);
  explore = { ...explore, clusters: j.clusters, reports: j.reports, cams: cams.detections };
  drawIssues();
  const all = [...j.clusters.map(c => [c.lat, c.lon]), ...j.reports.map(r => [r.lat, r.lon])];
  if (all.length && !explore.fitted) { explore.fitted = true; pubMap.fitBounds(all, window.innerWidth > 860 ? { paddingTopLeft: [430, 40], maxZoom: 14 } : { padding: [20, 20], maxZoom: 14 }); }
}

function drawIssues() {
  const cat = explore.category, match = x => !cat || x.category === cat;
  clusterLayer.clearLayers(); camLayer.clearLayers();
  explore.reports.filter(match).forEach(r => L.circleMarker([r.lat, r.lon], { radius: 5, color: "#fff", weight: 1.5, fillColor: CAT_COLOR[r.category] || "#5f6368", fillOpacity: 1 }).addTo(clusterLayer)
    .bindPopup(`<b>${esc(CAT[r.category] || r.category)}</b>${sample(r.demo)}<br>${dt(r.date)}<br>Status: ${esc(STATUS[r.status] || r.status)}<br><span class="small muted">One citizen report, not confirmed.</span>`));
  explore.clusters.filter(match).forEach(c => {
    c.marker = L.marker([c.lat, c.lon], { icon: issueIcon(c.category, c.count), title: `${CAT[c.category] || c.category}, ${c.count} reports` }).addTo(clusterLayer)
      .bindPopup(`<b>${esc(CAT[c.category] || c.category)}</b><br>${c.count} similar reports${c.road ? " on " + esc(c.road) : ""}<br>First ${dt(c.first)}, latest ${dt(c.last)}<br>Status: ${esc(STATUS[c.status] || c.status)}<br><span class="small muted">Reported by citizens, not confirmed.</span>`);
  });
  explore.cams.forEach(d => L.marker([d.lat, d.lon], { icon: camIcon(), title: `Dashcam: ${CAM_CLASS[d.damage_class] || d.damage_class}` }).addTo(camLayer)
    .bindPopup(`<b>Dashcam: ${esc(CAM_CLASS[d.damage_class] || d.damage_class)}</b>${sample(d.sample)}<br>Filmed ${dt(d.date)}<br><span class="small muted">Found by AI, confirmed by an officer.</span>`));
  renderSummary(); renderSpotList();
}

function renderSummary() {
  const n = explore.clusters.reduce((t, c) => t + c.count, 0) + explore.reports.length;
  $("#kpis").innerHTML = [[n, "citizen reports"], [explore.clusters.length, "repeat problem spots"], [explore.cams.length, "dashcam findings"]]
    .map(([v, t]) => `<div><b>${v.toLocaleString("en-IN")}</b><span>${t}</span></div>`).join("");
  const by = {};
  explore.clusters.forEach(c => by[c.category] = (by[c.category] || 0) + c.count);
  explore.reports.forEach(r => by[r.category] = (by[r.category] || 0) + 1);
  const chips = Object.entries(by).sort((a, b) => b[1] - a[1]);
  $("#catchips").innerHTML = [["", "All", n], ...chips.map(([k, v]) => [k, CAT[k] || k, v])]
    .map(([k, t, v]) => `<button type="button" class="chip" data-cat="${k}" aria-pressed="${explore.category === k}">${k ? `<i style="background:${CAT_COLOR[k] || "#5f6368"}"></i>` : ""}${esc(t)} <b>${v}</b></button>`).join("");
  $$("[data-cat]", $("#catchips")).forEach(b => b.onclick = () => { explore.category = b.dataset.cat; drawIssues(); });
}

/* the biggest problem spots in the part of the map on screen */
function renderSpotList() {
  const box = $("#spotlist"); if (!box || !pubMap) return;
  const bounds = pubMap.getBounds();
  const items = explore.clusters.filter(c => (!explore.category || c.category === explore.category) && bounds.contains([c.lat, c.lon]))
    .sort((a, b) => b.count - a.count).slice(0, 8);
  box.innerHTML = items.length ? items.map((c, i) => `<li><button type="button" data-i="${i}"><i style="background:${CAT_COLOR[c.category] || "#5f6368"}">${c.count}</i><span><b>${esc(CAT[c.category] || c.category)}</b><small>${esc(c.road || "Road not mapped")}${c.ward ? " · " + esc(c.ward) : ""}</small><small>${esc(STATUS[c.status] || c.status)} · latest ${dt(c.last)}</small></span></button></li>`).join("")
    : `<li class="muted small">No repeat problem spots in this part of the map. Zoom out or clear the filter.</li>`;
  $$("button[data-i]", box).forEach(b => b.onclick = () => {
    const c = items[+b.dataset.i];
    pubMap.setView([c.lat, c.lon], 17);
    if (c.marker) c.marker.openPopup();
    if (window.innerWidth <= 860) $("#pub").scrollIntoView({ behavior: "smooth" });
  });
}

async function loadRoads() {
  const my = ++roadReq, b = pubMap.getBounds(), note = $("#mapnote");
  if (roadTotal > 600 && pubMap.getZoom() < 15) { roadLayer.clearLayers(); note.textContent = `Zoom in to see individual roads (${roadTotal.toLocaleString("en-IN")} mapped).`; return; }
  note.textContent = roadTotal ? `${roadTotal.toLocaleString("en-IN")} roads mapped.` : "No road map is loaded yet.";
  const g = await api("/api/public/roads?bbox=" + [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()].join(","));
  if (my !== roadReq) return;
  roadLayer.clearLayers();
  L.geoJSON(g, {
    style: f => ({ color: roadColor(f.properties.reports), weight: f.properties.reports ? 5 : 3, opacity: f.properties.reports ? 0.85 : 0.55 }),
    onEachFeature: (f, l) => { const p = f.properties; l.bindTooltip(`${esc(p.name)}${p.ward ? ", ward " + esc(p.ward) : ""}: ${p.reports} report(s)`, { sticky: true }); l.on("click", () => openRoad(p.road_id)); },
  }).addTo(roadLayer);
}

async function searchRoad() {
  const q = $("#rq").value.trim(), box = $("#rres");
  if (q.length < 2) { box.innerHTML = ""; return; }
  const c = parseLatLon(q);
  if (c) { box.innerHTML = ""; return pubMap.setView([c.lat, c.lon], 17); }
  const r = await api("/api/public/roads/search?q=" + encodeURIComponent(q)).catch(() => []);
  box.innerHTML = r.length ? r.map(x => `<button type="button" class="roadpick" data-id="${x.id}">${esc(x.name)}${x.approx ? ' <span class="muted small">(approximate shape)</span>' : ""}</button>`).join("") : `<p class="muted small">No mapped road matches "${esc(q)}".</p>`;
  $$(".roadpick", box).forEach(b => b.onclick = () => { openRoad(+b.dataset.id); box.innerHTML = ""; });
}

async function openRoad(id) {
  const p = await api("/api/public/roads/" + id), box = $("#rprofile");
  if (hi) pubMap.removeLayer(hi);
  if (p.bbox) pubMap.fitBounds([[p.bbox[1], p.bbox[0]], [p.bbox[3], p.bbox[2]]], { maxZoom: 16 });
  const cats = Object.entries(p.reports.by_category).map(([k, v]) => `<span class="chip">${esc(CAT[k] || k)}: ${v}</span>`).join("");
  const works = p.government_records.map(w => `<div class="work ${w.provenance === "inferred" ? "inferred" : ""}"><div>${provBadge(w.provenance)}${sample(w.sample)}</div><div style="margin-top:4px"><b>${esc(w.description)}</b></div><div class="small muted">${w.ward ? "Ward " + esc(w.ward) + ". " : ""}${w.contractor ? "Contractor: " + esc(w.contractor) + ". " : ""}${w.work_order_date ? "Work order " + dt(w.work_order_date) + ". " : ""}${esc(w.declared_status)}</div><div class="small">${esc(w.provenance_text)}</div></div>`).join("");
  box.innerHTML = `<div class="card road-card"><div class="row between"><h2>${esc(p.name)}</h2><button type="button" class="btn ghost sm" id="rclose">Close</button></div><p class="muted small">${p.length_m.toLocaleString()} m${p.wards.length ? " · ward " + p.wards.map(esc).join(", ") : ""}${p.geometry_approximate ? " · approximate shape" : ""}</p><div class="row"><span class="badge b-citizen">${p.reports.total} citizen report(s)</span><span class="muted small">${p.reports.last_30_days} in the last 30 days</span></div><div class="chips" style="margin:8px 0">${cats || '<span class="muted small">No reports yet.</span>'}</div>${p.clusters.length ? `<p class="small">${p.clusters.length} group(s) of similar reports on this road.</p>` : ""}<h4>Government records</h4>${works || '<p class="muted small">None linked.</p>'}<p class="small muted">${esc(p.government_records_note)}</p><button type="button" class="btn sm" id="rhere">Report a problem on this road</button></div>`;
  $("#rclose").onclick = () => { box.innerHTML = ""; };
  $("#rhere").onclick = () => { show("report"); };
  box.scrollIntoView({ behavior: "smooth", block: "nearest" });
}
