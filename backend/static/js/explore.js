/* Citizen portal: "Explore" tab (ported from the product-ui branch, in the portal's own look).
   Problem spots, dashcam findings the officers confirmed, roads and wards on one map, with a filterable list so
   issues can be found without hunting for dots. Its own map and variables: the "Road map" tab is not touched. */
(function () {
  const X = { map: null, clusters: [], reports: [], cams: [], category: "", fitted: false, roadTotal: 0, roadReq: 0, layers: {}, ready: false };
  const CAM_CLASS = { D00: "Longitudinal crack", D10: "Transverse crack", D20: "Alligator crack", D40: "Pothole" };
  const roadCol = n => n >= 3 ? "#b3261e" : n >= 1 ? "#c4781a" : "#5b6770";
  const camIcon = () => L.divIcon({ className: "", html: '<div class="xp-cam" title="Dashcam finding"></div>', iconSize: [16, 16], iconAnchor: [8, 8] });
  const spotIcon = (cat, n) => L.divIcon({ className: "", html: `<div class="xp-pin" style="background:${CAT_COLOR[cat] || "#4a545c"}">${n}</div>`, iconSize: [26, 26], iconAnchor: [13, 13] });

  window.initExplore = async function () {
    if (X.ready) { setTimeout(() => X.map.invalidateSize(), 50); return; }
    X.ready = true;
    X.map = baseMap("xp-map");
    X.layers = { reports: L.layerGroup().addTo(X.map), cams: L.layerGroup().addTo(X.map), roads: L.layerGroup().addTo(X.map), wards: L.layerGroup() };
    X.map.on("moveend", () => { loadRoads(); renderSpots(); });
    $$("[data-xl]", $("#explore")).forEach(c => c.onchange = async () => {
      const layer = X.layers[c.dataset.xl];
      if (!c.checked) return X.map.removeLayer(layer);
      layer.addTo(X.map);
      if (c.dataset.xl === "wards" && !layer.getLayers().length) {
        const g = await api("/api/public/wards");
        L.geoJSON(g, { style: { color: "#607080", weight: 1, fillOpacity: 0.03 },
          onEachFeature: (f, l) => l.bindTooltip(`Ward ${esc(f.properties.number)} ${esc(f.properties.name || "")}: ${f.properties.reports} report(s)`, { sticky: true }) }).addTo(layer);
        layer.bringToBack && layer.eachLayer(l => l.bringToBack && l.bringToBack());
      }
    });
    let t; $("#xp-q").oninput = () => { clearTimeout(t); t = setTimeout(searchRoad, 300); };
    await Promise.all([loadStats(), loadIssues()]);
    await loadRoads();
    setTimeout(() => X.map.invalidateSize(), 50);
  };

  async function loadStats() {
    const [s, ext] = await Promise.all([api("/api/public/stats"), api("/api/public/external-issues/summary").catch(() => null)]);
    X.roadTotal = s.roads;
    const notes = [];
    if (s.sample_reports) notes.push(`${s.sample_reports} of the ${s.reports} reports are <b>synthetic samples</b>`);
    if (notes.length) { const b = $("#xp-banner"); b.hidden = false; b.innerHTML = `Demonstration data: ${notes.join(" and ")}. They are labelled and are not real.`; }
    if (ext) {
      const f = ext.by_source.fix_my_street || 0, sa = ext.by_source.sahaaya || 0;
      $("#xp-hist").innerHTML = `<b>Historical public records</b> (not new InfraSignal reports): ${sa.toLocaleString("en-IN")} BBMP Sahaaya grievances (ward level) and ${f.toLocaleString("en-IN")} Fix My Street pothole locations from 2022. See the Road map tab for the dots.`;
    }
  }

  async function loadIssues() {
    const [j, cams] = await Promise.all([api("/api/public/map"), api("/api/public/dashcam").catch(() => ({ detections: [] }))]);
    Object.assign(X, { clusters: j.clusters, reports: j.reports, cams: cams.detections });
    draw();
    const all = [...j.clusters.map(c => [c.lat, c.lon]), ...j.reports.map(r => [r.lat, r.lon])];
    if (all.length && !X.fitted) { X.fitted = true; X.map.fitBounds(all, { padding: [30, 30], maxZoom: 14 }); }
  }

  function draw() {
    const cat = X.category, match = x => !cat || x.category === cat;
    X.layers.reports.clearLayers(); X.layers.cams.clearLayers();
    X.reports.filter(match).forEach(r => L.circleMarker([r.lat, r.lon], { radius: 5, color: "#fff", weight: 1.5, fillColor: CAT_COLOR[r.category] || "#4a545c", fillOpacity: 1 }).addTo(X.layers.reports)
      .bindPopup(`<b>${esc(CAT[r.category] || r.category)}</b>${sample(r.demo)}<br>${dt(r.date)}<br>Status: ${esc(STATUS[r.status] || r.status)}<br><span class="small muted">One citizen report, not confirmed.</span>`));
    X.clusters.filter(match).forEach(c => {
      c.marker = L.marker([c.lat, c.lon], { icon: spotIcon(c.category, c.count), title: `${CAT[c.category] || c.category}, ${c.count} reports` }).addTo(X.layers.reports)
        .bindPopup(`<b>${esc(CAT[c.category] || c.category)}</b><br>${c.count} similar reports${c.road ? " on " + esc(c.road) : ""}<br>First ${dt(c.first)}, latest ${dt(c.last)}<br>Status: ${esc(STATUS[c.status] || c.status)}`);
    });
    X.cams.forEach(d => L.marker([d.lat, d.lon], { icon: camIcon(), title: "Dashcam: " + (CAM_CLASS[d.damage_class] || d.damage_class) }).addTo(X.layers.cams)
      .bindPopup(`<b>Dashcam: ${esc(CAM_CLASS[d.damage_class] || d.damage_class)}</b>${sample(d.sample)}<br>Filmed ${dt(d.date)}<br><span class="small muted">Found by an AI detector and confirmed by an officer.</span>`));
    summary(); renderSpots();
  }

  function summary() {
    const n = X.clusters.reduce((t, c) => t + c.count, 0) + X.reports.length;
    $("#xp-kpis").innerHTML = [[n, n === 1 ? "citizen report" : "citizen reports"], [X.clusters.length, X.clusters.length === 1 ? "repeat problem spot" : "repeat problem spots"], [X.cams.length, X.cams.length === 1 ? "dashcam finding" : "dashcam findings"]]
      .map(([v, t]) => `<div class="stat"><b>${v.toLocaleString("en-IN")}</b><span>${t}</span></div>`).join("");
    const by = {};
    X.clusters.forEach(c => by[c.category] = (by[c.category] || 0) + c.count);
    X.reports.forEach(r => by[r.category] = (by[r.category] || 0) + 1);
    const chips = Object.entries(by).sort((a, b) => b[1] - a[1]);
    $("#xp-chips").innerHTML = [["", "All", n], ...chips.map(([k, v]) => [k, CAT[k] || k, v])]
      .map(([k, t, v]) => `<button type="button" class="chip xp-chip" data-cat="${esc(k)}" aria-pressed="${X.category === k}">${k ? `<i style="background:${CAT_COLOR[k] || "#4a545c"}"></i>` : ""}${esc(t)} <b>${v}</b></button>`).join("");
    $$("[data-cat]", $("#xp-chips")).forEach(b => b.onclick = () => { X.category = b.dataset.cat; draw(); });
  }

  /* the biggest problem spots in the part of the map on screen */
  function renderSpots() {
    const box = $("#xp-spots"); if (!box || !X.map) return;
    const bounds = X.map.getBounds();
    const items = X.clusters.filter(c => (!X.category || c.category === X.category) && bounds.contains([c.lat, c.lon])).sort((a, b) => b.count - a.count).slice(0, 8);
    box.innerHTML = items.length ? items.map((c, i) => `<li><button type="button" data-i="${i}"><i style="background:${CAT_COLOR[c.category] || "#4a545c"}">${c.count}</i><span><b>${esc(CAT[c.category] || c.category)}</b><small>${c.road ? esc(c.road) + ", " : ""}${esc(c.ward || "")} ${esc(STATUS[c.status] || c.status || "")}</small></span></button></li>`).join("")
      : `<li class="muted small">No repeat problem spots in this part of the map. Zoom out or clear the filter.</li>`;
    $$("button[data-i]", box).forEach(b => b.onclick = () => { const c = items[+b.dataset.i]; X.map.setView([c.lat, c.lon], 17); if (c.marker) c.marker.openPopup(); });
  }

  async function loadRoads() {
    const my = ++X.roadReq, b = X.map.getBounds(), note = $("#xp-note");
    if (X.roadTotal > 600 && X.map.getZoom() < 15) { X.layers.roads.clearLayers(); note.textContent = `Zoom in to see individual roads (${X.roadTotal.toLocaleString("en-IN")} mapped).`; return; }
    note.textContent = X.roadTotal ? `${X.roadTotal.toLocaleString("en-IN")} roads mapped.` : "No road map is loaded yet.";
    const g = await api("/api/public/roads?bbox=" + [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()].join(","));
    if (my !== X.roadReq) return;
    X.layers.roads.clearLayers();
    L.geoJSON(g, { style: f => ({ color: roadCol(f.properties.reports), weight: f.properties.reports ? 5 : 3, opacity: f.properties.reports ? 0.85 : 0.55 }),
      onEachFeature: (f, l) => { const p = f.properties; l.bindTooltip(`${esc(p.name)}${p.ward ? ", ward " + esc(p.ward) : ""}: ${p.reports} report(s)`, { sticky: true }); } }).addTo(X.layers.roads);
  }

  async function searchRoad() {
    const q = $("#xp-q").value.trim(), box = $("#xp-res");
    if (q.length < 2) { box.innerHTML = ""; return; }
    const r = await api("/api/public/roads/search?q=" + encodeURIComponent(q)).catch(() => []);
    const same = {}; r.forEach(x => same[x.name] = (same[x.name] || 0) + 1);   // several roads can share a name: tell them apart by position
    box.innerHTML = r.length ? r.map(x => `<button type="button" class="chip xp-pick" data-id="${x.id}">${esc(x.name)}${same[x.name] > 1 && x.lat != null ? ` (${x.lat.toFixed(3)}, ${x.lon.toFixed(3)})` : ""}${x.approx ? " (approximate shape)" : ""}</button>`).join(" ") : `<p class="muted small">No road with that name.</p>`;
    $$(".xp-pick", box).forEach(b => b.onclick = async () => {
      const p = await api("/api/public/roads/" + b.dataset.id);
      if (p.bbox) X.map.fitBounds([[p.bbox[1], p.bbox[0]], [p.bbox[3], p.bbox[2]]], { maxZoom: 16 });
      box.innerHTML = `<p class="small"><b>${esc(p.name)}</b>: ${Object.values((p.reports && p.reports.by_category) || {}).reduce((a, b) => a + b, 0)} report(s). Open the Road map tab for its full profile.</p>`;
    });
  }
  if (location.hash === "#explore") window.initExplore();   // the page opened directly on this tab
})();
