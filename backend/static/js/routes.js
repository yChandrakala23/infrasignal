/* Citizen portal: "Plan a route" tab. Calls GET /api/public/routes and draws the alternatives with a comparison card each.
   Loaded after common.js and before citizen.js (citizen.js calls initPlan() when the tab opens). */
let planMap, planPts = { a: null, b: null }, planMarks = {}, planPick = null, planLines = [], planIssueLayer, planData = null, planSel = 0;
const ROUTE_COLOR = ["#1a73e8", "#00897b", "#5f6368"];   // red and orange are kept for problems
const TAGS = { recommended: ["b-ok", "Recommended"], quickest: ["b-official", "Quickest"], fewest_problems: ["b-citizen", "Fewest reported problems"] };

function initPlan() {
  if (planMap) return;
  planMap = baseMap("planmap");
  planIssueLayer = L.layerGroup().addTo(planMap);
  planMap.on("click", e => { if (planPick) setPlanPoint(planPick, e.latlng.lat, e.latlng.lng, "Pin on map"); });
  $("#pickA").onclick = () => armPick("a"); $("#pickB").onclick = () => armPick("b");
  $("#gpsA").onclick = () => {
    if (!navigator.geolocation) return toast("Location is not available in this browser. Tap the map instead.", true);
    navigator.geolocation.getCurrentPosition(p => setPlanPoint("a", p.coords.latitude, p.coords.longitude, "Your location"), () => toast("Could not get your location. Tap the map instead.", true), { enableHighAccuracy: true, timeout: 10000 });
  };
  $("#swapAB").onclick = () => { const a = planPts.a, b = planPts.b; planPts = { a: null, b: null }; b && setPlanPoint("a", b.lat, b.lon, b.label, true); a && setPlanPoint("b", a.lat, a.lon, a.label, true); if (a && b) findRoutes(); };
  $("#findRoutes").onclick = findRoutes;
  [["a", "#qa", "#ra"], ["b", "#qb", "#rb"]].forEach(([k, inp, box]) => { let t; $(inp).oninput = () => { clearTimeout(t); t = setTimeout(() => searchPlace(k, inp, box), 250); }; });
}
function planResize() { if (planMap) planMap.invalidateSize(); }

function armPick(k) {
  planPick = k;
  $("#pickA").classList.toggle("primary", k === "a"); $("#pickB").classList.toggle("primary", k === "b");
  $("#plantip").textContent = k === "a" ? "Tap the map to place the start." : "Tap the map to place the destination.";
}
function setPlanPoint(k, lat, lon, text, quiet) {
  planPts[k] = { lat, lon, label: text };
  const color = k === "a" ? "#2d7a3e" : "#b3261e";
  const icon = L.divIcon({ className: "", html: `<div style="background:${color};color:#fff;font:700 13px sans-serif;width:26px;height:26px;border-radius:50%;display:flex;align-items:center;justify-content:center;border:2px solid #fff;box-shadow:0 1px 4px #0006">${k === "a" ? "A" : "B"}</div>`, iconSize: [26, 26], iconAnchor: [13, 13] });
  if (planMarks[k]) planMarks[k].setLatLng([lat, lon]);
  else { planMarks[k] = L.marker([lat, lon], { icon, draggable: true, title: k === "a" ? "Start" : "Destination" }).addTo(planMap).on("dragend", e => { const p = e.target.getLatLng(); setPlanPoint(k, p.lat, p.lng, "Pin on map"); }); }
  $(k === "a" ? "#qa" : "#qb").value = text || "";
  planPick = null; $("#pickA").classList.remove("primary"); $("#pickB").classList.remove("primary");
  $("#plantip").textContent = planPts.a && planPts.b ? "Press “Find routes”." : planPts.a ? "Now choose the destination." : "Choose the start.";
  if (!quiet && !(planPts.a && planPts.b)) planMap.setView([lat, lon], Math.max(planMap.getZoom(), 13));
}
async function searchPlace(k, inp, box) {
  const q = $(inp).value.trim(), out = $(box);
  if (q.length < 2) { out.innerHTML = ""; return; }
  try {
    const r = await api("/api/public/roads/search?q=" + encodeURIComponent(q));
    out.innerHTML = r.length ? r.map(x => `<button type="button" class="roadpick" data-lat="${x.lat}" data-lon="${x.lon}" data-name="${esc(x.name)}">${esc(x.name)}</button>`).join("") : `<p class="muted small">No mapped road matches "${esc(q)}". Tap the map instead.</p>`;
    $$(".roadpick", out).forEach(b => b.onclick = () => { setPlanPoint(k, +b.dataset.lat, +b.dataset.lon, b.dataset.name); out.innerHTML = ""; });
  } catch (e) { out.innerHTML = ""; }
}

async function findRoutes() {
  const box = $("#routeres");
  if (!planPts.a || !planPts.b) { box.innerHTML = `<div class="notice bad" role="alert">Choose both a start and a destination first.</div>`; return; }
  const btn = $("#findRoutes"); btn.disabled = true; btn.textContent = "Finding routes…";
  box.innerHTML = `<p class="muted" role="status">Finding routes and checking them against citizen reports…</p>`;
  try {
    planData = await api("/api/public/routes" + qs({ from_lat: planPts.a.lat, from_lon: planPts.a.lon, to_lat: planPts.b.lat, to_lon: planPts.b.lon }));
    planSel = Math.max(0, planData.routes.findIndex(r => r.id === planData.recommended));
    drawRoutes(true); renderCards();
  } catch (e) { clearLines(); box.innerHTML = `<div class="notice bad" role="alert">${esc(e.message)}</div>`; }
  btn.disabled = false; btn.textContent = "Find routes";
}
function clearLines() { planLines.forEach(l => planMap.removeLayer(l)); planLines = []; planIssueLayer.clearLayers(); }
function drawRoutes(fit) {
  clearLines();
  const order = planData.routes.map((_, i) => i).sort((x, y) => (x === planSel) - (y === planSel));   // selected route is drawn last (on top)
  order.forEach(i => {
    const r = planData.routes[i], on = i === planSel;
    const l = L.geoJSON(r.geometry, { style: { color: ROUTE_COLOR[i], weight: on ? 8 : 5, opacity: on ? 0.95 : 0.55, dashArray: on ? null : "8 6" } }).addTo(planMap);
    l.on("click", () => selectRoute(i)); l.bindTooltip(`Route ${r.id}: ${Math.round(r.duration_min)} min, ${r.distance_km} km, ${r.issues.problem_spots} problem spot(s)`, { sticky: true });
    planLines.push(l);
  });
  const sel = planData.routes[planSel];
  sel.issues.worst.forEach(w => L.circleMarker([w.lat, w.lon], { radius: 8 + Math.min(w.reports, 6), color: "#b3261e", weight: 2, fillColor: "#b3261e", fillOpacity: 0.35 }).addTo(planIssueLayer)
    .bindPopup(`<b>${esc(CAT[w.category] || w.category)}</b><br>${w.kind === "cluster" ? w.reports + " similar reports" : "1 report"}${w.road ? " on " + esc(w.road) : ""}<br>${w.km_from_start} km from the start<br><span class="small">Reported by citizens, not confirmed.</span>${w.sample ? '<br><span class="badge b-sample">SAMPLE</span>' : ""}`));
  (sel.dashcam || []).forEach(c => L.circleMarker([c.lat, c.lon], { radius: 7, color: "#7b1fa2", weight: 2, fillOpacity: 0.5 }).addTo(planIssueLayer)
    .bindPopup(`<b>Dashcam: ${esc(CAM_CLASS[c.damage_class] || c.damage_class)}</b><br>${c.km_from_start} km from the start<br><span class="small">Detected by AI, confirmed by an officer.</span>${c.sample ? '<br><span class="badge b-sample">SAMPLE</span>' : ""}`));
  if (fit) planMap.fitBounds(L.featureGroup(planLines).getBounds().pad(0.15), window.innerWidth > 860 ? { paddingTopLeft: [420, 0] } : {});
}
function selectRoute(i) { planSel = i; drawRoutes(false); renderCards(); }
const CAM_CLASS = { D00: "Longitudinal crack", D10: "Transverse crack", D20: "Alligator crack", D40: "Pothole" };
/* where along the trip the problems are: dots = the most serious citizen-report spots, diamonds = officer-confirmed dashcam damage */
function routeStrip(r) {
  const at = km => Math.min(100, Math.max(0, km / r.distance_km * 100)).toFixed(1);
  const dots = r.issues.worst.map(w => `<i style="left:${at(w.km_from_start)}%;background:${CAT_COLOR[w.category] || "#5f6368"}" title="${esc(CAT[w.category] || w.category)} at ${w.km_from_start} km"></i>`);
  const cams = (r.dashcam || []).map(c => `<i class="cam-dot" style="left:${at(c.km_from_start)}%" title="Dashcam: ${esc(CAM_CLASS[c.damage_class] || c.damage_class)} at ${c.km_from_start} km"></i>`);
  if (!dots.length && !cams.length) return "";
  return `<div class="strip" aria-hidden="true">${dots.join("")}${cams.join("")}</div><div class="ends"><span>Start</span><span>${r.distance_km} km</span></div>`;
}
function renderCards() {
  const d = planData, box = $("#routeres"), fastest = d.routes[0];
  const cards = d.routes.map((r, i) => {
    const s = r.issues, cam = r.dashcam || [], extra = Math.round(r.duration_min - fastest.duration_min);
    const cats = Object.entries(s.by_category).map(([k, v]) => `<span class="chip"><i style="background:${CAT_COLOR[k] || "#5f6368"}"></i>${esc(CAT[k] || k)} ${v}</span>`).join("");
    const tags = r.tags.map(t => `<span class="badge ${TAGS[t][0]}">${TAGS[t][1]}</span>`).join(" ");
    const worst = s.worst.length ? `<details><summary class="small">Most serious problem spots</summary><ul class="small" style="margin:6px 0 0 18px;padding:0">${s.worst.map(w => `<li>${esc(CAT[w.category] || w.category)}${w.reports > 1 ? " (" + w.reports + " reports)" : ""}${w.road ? ", " + esc(w.road) : ""}, ${w.km_from_start} km from start${w.sample ? " " + sample(true) : ""}</li>`).join("")}</ul></details>` : "";
    return `<div class="card rcard${i === planSel ? " sel" : ""}" data-i="${i}" tabindex="0" role="button" aria-pressed="${i === planSel}" style="--rc:${ROUTE_COLOR[i]}">
      <div class="rtop"><span class="t">${Math.round(r.duration_min)} min</span><span class="d">${r.distance_km} km${extra > 0 ? " · +" + extra + " min" : ""}</span><span class="n">Route ${esc(r.id)}</span></div>
      <div class="chips" style="margin:4px 0">${tags}</div>
      <p style="margin:6px 0"><b>${s.problem_spots}</b> problem spot${s.problem_spots === 1 ? "" : "s"} <span class="muted">from ${s.reports} citizen report${s.reports === 1 ? "" : "s"}</span>${cam.length ? ` · <b>${cam.length}</b> confirmed dashcam damage${cam.some(c => c.sample) ? " " + sample(true) : ""}` : ""}</p>
      ${routeStrip(r)}
      ${s.problem_spots ? `<div class="chips" style="margin:8px 0">${cats}</div>` : `<p class="small muted">No citizen reports within ${d.buffer_m} m of this route.</p>`}
      <p class="small muted">${esc(r.vs_quickest)}</p>
      ${worst}</div>`;
  }).join("");
  box.innerHTML = `<div class="notice" style="margin:12px 0"><b>${esc(d.recommendation)}</b></div>${cards}
    <details><summary class="small muted">How to read this</summary><ul class="small muted" style="margin:6px 0 0 18px;padding:0">${d.notes.map(n => `<li>${esc(n)}</li>`).join("")}<li>Dots mark the most serious citizen-report spots; diamonds mark dashcam damage an officer confirmed. Dashcam findings do not change the recommendation.</li></ul></details>
    ${d.provider === "osrm" ? '<p class="small muted">Routes by OSRM, map data © OpenStreetMap contributors.</p>' : '<p class="small muted"><b>Approximate routes</b> from the roads loaded in InfraSignal.</p>'}`;
  $$(".rcard", box).forEach(c => { c.onclick = e => { if (e.target.closest("details")) return; selectRoute(+c.dataset.i); }; c.onkeydown = e => { if ((e.key === "Enter" || e.key === " ") && !e.target.closest("details")) { e.preventDefault(); selectRoute(+c.dataset.i); } }; });
}
