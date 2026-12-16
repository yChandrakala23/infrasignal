/* Citizen portal: "Directions" tab. Calls GET /api/public/routes, draws the alternatives and compares them.
   Loaded after common.js and before citizen.js (citizen.js calls initPlan() when the tab opens). */
let planMap, planData = null, planSel = 0, planPick = null, planReq = 0;
const planPts = { a: null, b: null }, planMarks = {};
let planLines, planSpots, planCams;

const CAM_CLASS = { D00: "Longitudinal crack", D10: "Transverse crack", D20: "Alligator crack", D40: "Pothole" };
const CAM_COLOR = "#7b1fa2";
const TAGS = { recommended: ["b-ok", "Recommended"], quickest: ["b-official", "Fastest"], fewest_problems: ["b-citizen", "Fewest problems"] };

const fmtMin = m => { const t = Math.max(1, Math.round(m)); return t < 60 ? t + " min" : Math.floor(t / 60) + " hr" + (t % 60 ? " " + (t % 60) + " min" : ""); };
const fmtKm = k => k < 1 ? Math.round(k * 1000) + " m" : k.toFixed(1) + " km";
/* "12.97, 77.59" typed or pasted into a box is a place, not a road name */
function parseLatLon(q) {
  const m = q.trim().match(/^(-?\d{1,2}(?:\.\d+)?)\s*[,\s]\s*(-?\d{1,3}(?:\.\d+)?)$/);
  if (!m) return null;
  const lat = +m[1], lon = +m[2];
  return Math.abs(lat) <= 90 && Math.abs(lon) <= 180 ? { lat, lon } : null;
}
const coordText = p => `${p.lat.toFixed(5)}, ${p.lon.toFixed(5)}`;

/* ---------- setup ---------- */
function initPlan() {
  if (planMap) return;
  planMap = baseMap("planmap", { zoomControl: false });
  L.control.zoom({ position: "bottomright" }).addTo(planMap);
  planLines = L.layerGroup().addTo(planMap);
  planSpots = L.layerGroup().addTo(planMap);
  planCams = L.layerGroup().addTo(planMap);
  planMap.on("click", e => {
    const k = planPick || (!planPts.a ? "a" : !planPts.b ? "b" : null);
    if (k) setPlanPoint(k, e.latlng.lat, e.latlng.lng);
  });
  wireBox("a"); wireBox("b");
  $("#swapAB").onclick = () => {
    const { a, b } = planPts;
    clearPoint("a"); clearPoint("b");
    if (b) setPlanPoint("a", b.lat, b.lon, b.label, true);
    if (a) setPlanPoint("b", a.lat, a.lon, a.label, true);
    if (a && b) findRoutes();
  };
  $$("[data-layer]", $("#plan")).forEach(c => c.onchange = () => {
    const layer = c.dataset.layer === "spots" ? planSpots : planCams;
    c.checked ? layer.addTo(planMap) : planMap.removeLayer(layer);
  });
  restoreFromHash();
}
function planResize() { if (planMap) planMap.invalidateSize(); }

/* ---------- search boxes with suggestions ---------- */
function wireBox(k) {
  const inp = $("#q" + k), list = $("#r" + k);
  let timer, seq = 0, options = [], active = -1;
  const close = () => { list.hidden = true; inp.setAttribute("aria-expanded", "false"); active = -1; inp.removeAttribute("aria-activedescendant"); };
  const paint = (items, note) => {
    const fixed = [];
    if (k === "a" && navigator.geolocation) fixed.push({ icon: "gps", title: "Your location", run: useGps });
    fixed.push({ icon: "map", title: "Choose on the map", run: () => armPick(k) });
    options = [...fixed, ...items];
    active = -1;
    list.innerHTML = options.map((o, i) => `<li role="option" id="opt-${k}-${i}" data-i="${i}" class="opt k-${o.icon}"><span class="oi" aria-hidden="true"></span><span class="ot"><b>${esc(o.title)}</b>${o.sub ? `<small>${esc(o.sub)}</small>` : ""}</span></li>`).join("")
      + (note ? `<li class="opt-note">${esc(note)}</li>` : "");
    list.hidden = false; inp.setAttribute("aria-expanded", "true");
  };
  const choose = o => {
    clearTimeout(timer); seq++; close(); inp.blur();
    if (o.run) return o.run();
    setPlanPoint(k, o.lat, o.lon, o.title);
  };
  const search = async () => {
    const q = inp.value.trim(), my = ++seq;
    const c = parseLatLon(q);
    if (c) return paint([{ icon: "pin", title: coordText(c), sub: "Map coordinates", lat: c.lat, lon: c.lon }]);
    if (q.length < 2) return paint([]);
    paint([], "Searching…");
    const other = planPts[k === "a" ? "b" : "a"];
    const hint = other ? `&lat_hint=${other.lat}&lon_hint=${other.lon}` : "&lat_hint=12.9716&lon_hint=77.5946";
    let failed = 0;
    const [roads, places] = await Promise.all([
      api("/api/public/roads/search?q=" + encodeURIComponent(q)).catch(() => (failed++, [])),
      q.length < 3 ? [] : api("/api/public/routes/geocode?q=" + encodeURIComponent(q) + hint).catch(() => (failed++, [])),
    ]);
    if (my !== seq) return;
    const items = [
      ...places.slice(0, 5).map(x => { const [head, ...rest] = x.name.split(","); return { icon: "pin", title: head.trim(), sub: rest.slice(0, 3).join(",").trim(), lat: x.lat, lon: x.lon }; }),
      ...roads.filter(x => x.lat != null).slice(0, 4).map(x => ({ icon: "road", title: x.name, sub: "Mapped road", lat: x.lat, lon: x.lon })),
    ];
    paint(items, items.length ? "" : failed ? "Search is not available right now. Choose on the map instead." : `No place found for "${q}".`);
  };
  inp.oninput = () => { clearTimeout(timer); if (planPts[k]) clearPoint(k, true); timer = setTimeout(search, 400); };
  inp.onfocus = () => { inp.select(); inp.value && !planPts[k] ? search() : paint([]); };
  inp.onblur = () => setTimeout(() => { if (document.activeElement !== inp) close(); }, 120);
  inp.onkeydown = e => {
    if (e.key === "Escape") return close();
    if (e.key === "Enter") {
      e.preventDefault();
      const c = parseLatLon(inp.value);
      if (c) return choose(c);
      const pick = active >= 0 ? options[active] : options.find(o => !o.run);
      if (pick) choose(pick);
      return;
    }
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    e.preventDefault();
    if (list.hidden) paint([]);
    active = e.key === "ArrowDown" ? (active + 1) % options.length : (active <= 0 ? options.length : active) - 1;
    $$(".opt", list).forEach((li, i) => li.classList.toggle("on", i === active));
    inp.setAttribute("aria-activedescendant", `opt-${k}-${active}`);
  };
  list.onmousedown = e => { e.preventDefault(); const li = e.target.closest(".opt"); if (li) choose(options[+li.dataset.i]); };
}
function useGps() {
  toast("Finding your location…");
  navigator.geolocation.getCurrentPosition(
    p => setPlanPoint("a", p.coords.latitude, p.coords.longitude, "Your location"),
    () => toast("Could not get your location. Choose it on the map.", true),
    { enableHighAccuracy: true, timeout: 10000 });
}
function armPick(k) {
  planPick = k;
  plantip(k === "a" ? "Click the map to set the starting point." : "Click the map to set the destination.");
  planMap.getContainer().classList.add("picking");
}
function plantip(text) { const t = $("#plantip"); t.textContent = text || ""; t.hidden = !text; }

/* ---------- points ---------- */
function clearPoint(k, keepText) {
  planPts[k] = null;
  if (planMarks[k]) { planMap.removeLayer(planMarks[k]); delete planMarks[k]; }
  if (!keepText) $("#q" + k).value = "";
  planReq++; planData = null; clearRouteLayers();
  $("#routeres").innerHTML = "";
}
function setPlanPoint(k, lat, lon, label, quiet) {
  const point = { lat, lon, label: label || coordText({ lat, lon }) };
  planPts[k] = point;
  if (planMarks[k]) planMarks[k].setLatLng([lat, lon]);
  else {
    const icon = L.divIcon({ className: "", html: `<span class="pt-${k}"></span>`, iconSize: [28, 36], iconAnchor: k === "a" ? [14, 18] : [14, 34] });
    planMarks[k] = L.marker([lat, lon], { icon, draggable: true, zIndexOffset: 1000, title: k === "a" ? "Start (drag to move)" : "Destination (drag to move)" })
      .addTo(planMap)
      .on("dragend", e => { const p = e.target.getLatLng(); setPlanPoint(k, p.lat, p.lng); });
  }
  $("#q" + k).value = point.label;
  planPick = null;
  planMap.getContainer().classList.remove("picking");
  if (!label) nameThePin(k, point);
  if (planPts.a && planPts.b) { plantip(""); if (!quiet) findRoutes(); return; }
  plantip(planPts.a ? "Now choose a destination." : "Now choose a starting point.");
  if (!quiet) planMap.setView([lat, lon], Math.max(planMap.getZoom(), 14));
}
/* show a street name for a dropped pin; the coordinates stay if the lookup fails */
async function nameThePin(k, point) {
  const r = await api(`/api/public/reverse-geocode?lat=${point.lat}&lon=${point.lon}`).catch(() => null);
  if (r && r.name && planPts[k] === point) { point.label = r.name; $("#q" + k).value = r.name; }
}

/* ---------- shareable address ---------- */
function writeHash() {
  const { a, b } = planPts;
  if (a && b) history.replaceState(null, "", `#plan/${a.lat.toFixed(5)},${a.lon.toFixed(5)}/${b.lat.toFixed(5)},${b.lon.toFixed(5)}`);
}
function restoreFromHash() {
  const [, a, b] = location.hash.slice(1).split("/");
  const pa = a && parseLatLon(a), pb = b && parseLatLon(b);
  if (!pa || !pb) return;
  setPlanPoint("a", pa.lat, pa.lon, null, true);
  setPlanPoint("b", pb.lat, pb.lon, null, true);
  findRoutes();
}

/* ---------- routes ---------- */
async function findRoutes() {
  const my = ++planReq, box = $("#routeres");
  planData = null; clearRouteLayers();
  box.innerHTML = `<div class="skel" role="status"><span class="sr">Finding routes</span><i></i><i></i><i></i></div>`;
  try {
    const data = await api("/api/public/routes" + qs({ from_lat: planPts.a.lat, from_lon: planPts.a.lon, to_lat: planPts.b.lat, to_lon: planPts.b.lon }));
    if (my !== planReq) return;
    planData = data;
    planSel = Math.max(0, data.routes.findIndex(r => r.id === data.recommended));
    writeHash();
    planMap.invalidateSize();
    drawRoutes(true);
    renderCards();
  } catch (e) {
    if (my !== planReq) return;
    box.innerHTML = `<div class="pad"><div class="notice bad" role="alert"><b>No route to show.</b><br>${esc(e.message)}<div style="margin-top:8px"><button type="button" class="btn sm" id="retry">Try again</button></div></div></div>`;
    $("#retry").onclick = findRoutes;
  }
}
function clearRouteLayers() { if (!planMap) return; planLines.clearLayers(); planSpots.clearLayers(); planCams.clearLayers(); }

const pathOf = r => r.geometry.coordinates.map(([x, y]) => [y, x]);
function fitPadding() { return window.innerWidth > 860 ? { paddingTopLeft: [460, 80], paddingBottomRight: [60, 60] } : { padding: [30, 30] }; }

function drawRoutes(fit) {
  clearRouteLayers();
  const order = planData.routes.map((_, i) => i).sort((x, y) => (x === planSel) - (y === planSel));
  let bounds = null;
  order.forEach(i => {
    const r = planData.routes[i], on = i === planSel, path = pathOf(r);
    L.polyline(path, { color: on ? "#0b47a1" : "#80868b", weight: on ? 10 : 9, opacity: 1, interactive: false }).addTo(planLines);
    const line = L.polyline(path, { color: on ? "#1a73e8" : "#c6c9ce", weight: 6, opacity: 1 }).addTo(planLines);
    line.on("click", e => { L.DomEvent.stop(e); selectRoute(i); });
    // time bubble on the line, at a different point for each route so they do not stack
    const at = path[Math.floor((path.length - 1) * [0.5, 0.36, 0.64][i])];
    L.marker(at, { icon: L.divIcon({ className: "", iconSize: [0, 0], html: `<span class="bubble${on ? " on" : ""}">${fmtMin(r.duration_min)}${r.issues.problem_spots ? `<i>${r.issues.problem_spots}</i>` : ""}</span>` }),
      zIndexOffset: on ? 900 : 500, title: `Route ${r.id}: ${fmtMin(r.duration_min)}, ${r.issues.problem_spots} problem spot(s)` })
      .on("click", () => selectRoute(i)).addTo(planLines);
    bounds = bounds ? bounds.extend(line.getBounds()) : line.getBounds();
  });
  const sel = planData.routes[planSel];
  sel.issues.spots.forEach(w => {
    w.marker = L.marker([w.lat, w.lon], { icon: issueIcon(w.category, w.reports), title: `${CAT[w.category] || w.category}, ${w.reports} report(s)` }).addTo(planSpots)
      .bindPopup(`<b>${esc(CAT[w.category] || w.category)}</b>${sample(w.sample)}<br>${w.reports === 1 ? "1 report" : w.reports + " similar reports"}${w.road ? " on " + esc(w.road) : ""}<br>${fmtKm(w.km_from_start)} from the start<br><span class="small muted">Reported by citizens, not confirmed.</span>`);
  });
  sel.dashcam.forEach(c => {
    c.marker = L.marker([c.lat, c.lon], { icon: camIcon(), title: `Dashcam: ${CAM_CLASS[c.damage_class] || c.damage_class}` }).addTo(planCams)
      .bindPopup(`<b>Dashcam: ${esc(CAM_CLASS[c.damage_class] || c.damage_class)}</b>${sample(c.sample)}<br>${fmtKm(c.km_from_start)} from the start<br><span class="small muted">Found by AI, confirmed by an officer.</span>`);
  });
  if (fit && bounds) planMap.fitBounds(bounds, fitPadding());
}
function selectRoute(i) {
  if (i === planSel) return;
  planSel = i; drawRoutes(false); renderCards();
}

/* the road that carries most of the trip, for "via …" */
function viaRoad(r) {
  const by = {};
  (r.steps || []).forEach(s => { if (s.road) by[s.road] = (by[s.road] || 0) + s.distance_m; });
  const top = Object.entries(by).sort((a, b) => b[1] - a[1])[0];
  return top ? top[0] : "";
}
/* everything found along a route, in driving order */
function alongList(r) {
  return [
    ...r.issues.spots.map(w => ({ km: w.km_from_start, item: w, color: CAT_COLOR[w.category] || "#5f6368", title: CAT[w.category] || w.category, sub: `${w.reports === 1 ? "1 report" : w.reports + " reports"}${w.road ? " · " + w.road : ""}`, sample: w.sample })),
    ...r.dashcam.map(c => ({ km: c.km_from_start, item: c, cam: true, color: CAM_COLOR, title: CAM_CLASS[c.damage_class] || c.damage_class, sub: "Dashcam, confirmed by an officer", sample: c.sample })),
  ].sort((a, b) => a.km - b.km);
}
/* where along the trip the problems are: dots = citizen reports, diamonds = officer-confirmed dashcam damage */
function routeStrip(r) {
  const marks = alongList(r).map(x => `<i class="${x.cam ? "cam-dot" : ""}" style="left:${Math.min(100, Math.max(0, x.km / r.distance_km * 100)).toFixed(1)}%;background:${x.color}" title="${esc(x.title)} at ${fmtKm(x.km)}"></i>`).join("");
  return `<span class="strip" role="img" aria-label="${r.issues.problem_spots} citizen problem spots and ${r.dashcam.length} dashcam findings along ${fmtKm(r.distance_km)}">${marks}</span>`;
}

function renderCards() {
  const d = planData, box = $("#routeres");
  const quickest = Math.min(...d.routes.map(r => r.duration_min));
  const live = d.traffic === "google" || d.traffic === "here";
  const cards = d.routes.map((r, i) => {
    const s = r.issues, cam = r.dashcam.length, on = i === planSel;
    const extra = Math.round(r.duration_min) - Math.round(quickest), via = viaRoad(r);
    const tone = s.problem_spots === 0 ? "good" : s.problem_spots <= 3 ? "mid" : "poor";
    let detail = "";
    if (on) {
      const along = alongList(r), steps = r.steps || [];
      const cats = Object.entries(s.by_category).map(([k, v]) => `<span class="chip"><i style="background:${CAT_COLOR[k] || "#5f6368"}"></i>${esc(CAT[k] || k)} ${v}</span>`).join("");
      detail = `<div class="rdetail">
        <p class="small muted">${esc(r.vs_quickest)}</p>
        ${cats ? `<div class="chips">${cats}</div>` : ""}
        ${along.length ? `<h4>On this route</h4><ul class="along">${along.map((x, n) => `<li><button type="button" data-spot="${n}"><i class="${x.cam ? "cam" : ""}" style="background:${x.color}"></i><span><b>${esc(x.title)}</b>${sample(x.sample)}<small>${esc(x.sub)}</small></span><em>${fmtKm(x.km)}</em></button></li>`).join("")}</ul>`
          : `<p class="small muted">No citizen reports within ${d.buffer_m} m of this route. That does not guarantee a smooth road.</p>`}
        ${steps.length ? `<details><summary>Directions (${steps.length} steps)</summary><ol class="turns">${steps.map((st, n) => `<li><button type="button" data-step="${n}">${esc(st.instruction)}</button></li>`).join("")}</ol></details>` : ""}
      </div>`;
    }
    return `<article class="route${on ? " sel" : ""}">
      <button type="button" class="rhead" data-i="${i}" aria-expanded="${on}">
        <span class="rtop"><span class="t">${fmtMin(r.duration_min)}</span><span class="d">${fmtKm(r.distance_km)}${extra > 0 ? ` · +${extra} min` : ""}</span></span>
        <span class="via">${via ? "via " + esc(via) : "Route " + esc(r.id)}</span>
        <span class="tags">${r.tags.map(t => `<span class="badge ${TAGS[t][0]}">${TAGS[t][1]}</span>`).join("")}</span>
        <span class="health ${tone}"><b>${s.problem_spots}</b> problem spot${s.problem_spots === 1 ? "" : "s"}${s.reports ? ` (${s.reports} report${s.reports === 1 ? "" : "s"})` : ""}${cam ? ` · <b>${cam}</b> dashcam` : ""}${s.includes_sample_data || r.dashcam.some(c => c.sample) ? " " + sample(true) : ""}</span>
        ${routeStrip(r)}
      </button>${detail}</article>`;
  }).join("");
  box.innerHTML = `<p class="verdict">${esc(d.recommendation)}</p>${cards}
    <div class="rfoot">
      <button type="button" class="btn ghost sm" id="share">Copy link to these routes</button>
      <details><summary class="small muted">How routes are compared</summary><ul class="small muted">${d.notes.map(n => `<li>${esc(n)}</li>`).join("")}<li>Dots are citizen reports; diamonds are dashcam damage an officer confirmed. Dashcam findings do not change the recommendation.</li></ul></details>
      <p class="small muted">${live ? "Times include live traffic." : "Times do not include live traffic."} ${d.provider === "osrm" ? "Routes by OSRM, map data © OpenStreetMap contributors." : "Approximate routes from the roads loaded in InfraSignal."}</p>
    </div>`;
  $$(".rhead", box).forEach(b => b.onclick = () => selectRoute(+b.dataset.i));
  const r = d.routes[planSel], along = alongList(r);
  $$("[data-spot]", box).forEach(b => b.onclick = () => {
    const x = along[+b.dataset.spot];
    planMap.setView([x.item.lat, x.item.lon], 17);
    if (x.item.marker) x.item.marker.openPopup();
    if (window.innerWidth <= 860) $("#planmap").scrollIntoView({ behavior: "smooth" });
  });
  $$("[data-step]", box).forEach(b => b.onclick = () => {
    const st = r.steps[+b.dataset.step];
    if (st.lat != null) planMap.setView([st.lat, st.lon], 17);
  });
  $("#share").onclick = () => navigator.clipboard.writeText(location.href).then(() => toast("Link copied"), () => toast("Copy the address from the browser bar.", true));
}
