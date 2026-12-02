/* InfraSignal Smart Route Planner page. Talks to /api/public/geocode and /api/public/route. */
const pts = { from: null, to: null };
let map, layer, pinFrom, pinTo, nextClick = "from";
const SEV_LABEL = { high: "High", medium: "Medium", low: "Low" };
const mins = s => { s = Math.abs(s); return s < 45 ? "under 1 min" : Math.round(s / 60) + " min"; };
const km = m => (m / 1000).toFixed(1) + " km";
const signed = (s, plus = "+", minus = "−") => Math.abs(s) < 45 ? "about the same" : (s > 0 ? plus : minus) + " " + mins(s);

function mkIcon(txt, bg) { return L.divIcon({ className: "", html: `<div class="mk" style="background:${bg}">${txt}</div>`, iconSize: [26, 26], iconAnchor: [13, 13] }); }
function setPoint(which, lat, lon, label) {
  pts[which] = { lat, lon };
  const inp = $("#" + which); inp.value = label || `${lat.toFixed(5)}, ${lon.toFixed(5)}`;
  const icon = mkIcon(which === "from" ? "A" : "B", which === "from" ? "#1e2429" : "#0b6b5e");
  if (which === "from") { pinFrom ? pinFrom.setLatLng([lat, lon]) : pinFrom = L.marker([lat, lon], { icon, keyboard: false }).addTo(map); }
  else { pinTo ? pinTo.setLatLng([lat, lon]) : pinTo = L.marker([lat, lon], { icon, keyboard: false }).addTo(map); }
  if (!(pts.from && pts.to)) map.setView([lat, lon], Math.max(map.getZoom(), 14));
}

/* ---------- suggestions ---------- */
function bindSuggest(which) {
  const inp = $("#" + which), list = $("#sg-" + which); let t, seq = 0;
  const hide = () => { list.hidden = true; inp.setAttribute("aria-expanded", "false"); };
  inp.addEventListener("input", () => {
    pts[which] = null; clearTimeout(t);
    const q = inp.value.trim(); if (q.length < 3) { hide(); return; }
    t = setTimeout(async () => {
      const my = ++seq;
      try {
        const r = await api("/api/public/geocode" + qs({ q }));
        if (my !== seq) return;
        if (!r.places.length) { list.innerHTML = `<li><div style="padding:8px 10px" class="small muted">No match. ${esc((r.notes || [])[0] || "Try a road name, or tap the map.")}</div></li>`; }
        else list.innerHTML = r.places.map((p, i) => `<li role="option"><button type="button" data-i="${i}">${esc(p.label)}<br><span class="src">${p.source === "nominatim" ? "OpenStreetMap search" : p.source === "database" ? "Road or ward in InfraSignal" : "Coordinates"}</span></button></li>`).join("");
        list.hidden = false; inp.setAttribute("aria-expanded", "true");
        $$("button", list).forEach(b => b.onclick = () => { const p = r.places[+b.dataset.i]; setPoint(which, p.lat, p.lon, p.label); hide(); });
        list._places = r.places;
      } catch (e) { list.innerHTML = `<li><div style="padding:8px 10px" class="small">${esc(e.message)}</div></li>`; list.hidden = false; }
    }, 350);
  });
  inp.addEventListener("keydown", e => { if (e.key === "Escape") hide(); });
  document.addEventListener("click", e => { if (!e.target.closest(".place")) hide(); });
}

/* ---------- planning ---------- */
async function resolveTyped(which) {   // the person typed a place and pressed the button without choosing a suggestion
  if (pts[which]) return true;
  const q = $("#" + which).value.trim(); if (!q) return false;
  const r = await api("/api/public/geocode" + qs({ q }));
  if (!r.places.length) throw new Error(`Could not find "${q}". ${(r.notes || [])[0] || "Try a road name, or tap the map."}`);
  const p = r.places[0]; setPoint(which, p.lat, p.lon, p.label); return true;
}
async function findRoutes(e) {
  e && e.preventDefault();
  const out = $("#out"), btn = $("#go");
  try {
    if (!(await resolveTyped("from")) || !(await resolveTyped("to"))) { out.innerHTML = `<div class="notice bad">Enter both a start and a destination.</div>`; return; }
  } catch (x) { out.innerHTML = `<div class="notice bad">${esc(x.message)}</div>`; return; }
  btn.disabled = true; btn.textContent = "Finding routes…"; out.innerHTML = '<p class="loading">Looking for the fastest route and checking it against reported problems…</p>';
  try {
    const r = await api("/api/public/route" + qs({ origin: `${pts.from.lat},${pts.from.lon}`, destination: `${pts.to.lat},${pts.to.lon}` }));
    history.replaceState(null, "", "?" + qs({ from: `${pts.from.lat.toFixed(5)},${pts.from.lon.toFixed(5)}`, to: `${pts.to.lat.toFixed(5)},${pts.to.lon.toFixed(5)}` }).slice(1));
    render(r);
  } catch (x) { out.innerHTML = `<div class="notice bad" role="alert">${esc(x.message)}</div>`; if (layer) layer.clearLayers(); }
  btn.disabled = false; btn.textContent = "Find routes";
}

/* ---------- results ---------- */
function issueList(issues, avoided) {
  if (!issues.length) return `<p class="small muted">No reported issues on this route.</p>`;
  return `<ol class="iss">${issues.map(i => `<li><span class="sevdot ${esc(i.severity)}" style="color:${SEV_COLOR[i.severity]}" aria-hidden="true"></span>
    <div><b>${esc(i.type)}</b> <span class="badge b-${esc(i.severity)}" style="color:${SEV_COLOR[i.severity]}">${SEV_LABEL[i.severity]} severity</span>${sample(i.sample)}
    ${avoided && i.avoided_by_alternative ? ' <span class="pill-ok">avoided by the alternative</span>' : ""}${i.new_on_alternative ? ' <span class="badge b-inferred">only on this route</span>' : ""}</div>
    <div class="meta">${i.kind === "cluster" ? i.reports + " report" + (i.reports === 1 ? "" : "s") + " from people nearby" : "1 report"} · ${km(i.along_m)} from the start · ${i.offset_m} m from the line${i.road ? " · " + esc(i.road) : ""}<br>Assumed delay: ${i.assumed_delay_s ? mins(i.assumed_delay_s) : "none"} · last reported ${dt(i.last_reported)}</div></li>`).join("")}</ol>`;
}
function render(r) {
  const f = r.fastest, a = r.alternative, c = r.comparison || {};
  const eng = r.engine;
  const fallback = eng.fallbacks && eng.fallbacks.length ? `<div class="notice" style="margin:8px 0"><b>Backup road data used.</b> ${esc(eng.fallbacks[0])} The offline graph does not know one-way streets or turns, so treat this route as a demonstration.</div>` : "";
  const warn = (r.warnings || []).map(w => `<div class="notice" style="margin:8px 0">${esc(w)}</div>`).join("");
  let h = `<div class="verdict ${c.has_issues && c.alternative_found === false ? "warn" : ""}" role="status">${esc(c.headline || "")}</div>${fallback}${warn}`;
  if (a) {
    const rec = c.recommended === "alternative";
    h += `<p class="small">${rec ? "<b>Suggested:</b> the alternative route." : "<b>Suggested:</b> the fastest route. The alternative avoids more issues but the detour costs more than the issues are assumed to."}</p>
     <table class="cmp"><caption class="sr-only">Comparison of the two routes</caption><thead><tr><th></th><th><span class="key"></span>Fastest</th><th><span class="key alt"></span>Alternative</th></tr></thead><tbody>
      <tr><th scope="row">Distance</th><td>${km(f.distance_m)}</td><td>${km(a.distance_m)}</td></tr>
      <tr><th scope="row">Travel time on the road</th><td>${mins(f.travel_s)}</td><td>${mins(a.travel_s)}</td></tr>
      <tr><th scope="row">Assumed delay from issues</th><td>${f.assumed_issue_delay_s ? "+ " + mins(f.assumed_issue_delay_s) : "none"}</td><td>${a.assumed_issue_delay_s ? "+ " + mins(a.assumed_issue_delay_s) : "none"}</td></tr>
      <tr class="net"><th scope="row">Estimated total</th><td>${mins(f.adjusted_s)}</td><td>${mins(a.adjusted_s)}</td></tr>
      <tr><th scope="row">Reported issues passed</th><td>${f.issue_count}</td><td>${a.issue_count}</td></tr>
      <tr><th scope="row">${c.time_saved_s >= 45 ? "Time saved by the alternative" : c.time_saved_s <= -45 ? "Extra time for the alternative" : "Difference in total time"}</th><td colspan="2">${c.time_saved_s >= 45 ? "saves " + mins(c.time_saved_s) : c.time_saved_s <= -45 ? "+ " + mins(c.time_saved_s) : "about the same"}</td></tr>
      <tr><th scope="row">On the road alone</th><td colspan="2">${signed(c.travel_time_difference_s)} ${c.extra_distance_m >= 0 ? "(" + km(c.extra_distance_m) + " longer)" : "(" + km(-c.extra_distance_m) + " shorter)"}</td></tr></tbody></table>`;
  } else {
    h += `<table class="cmp"><thead><tr><th></th><th><span class="key"></span>Fastest</th></tr></thead><tbody>
      <tr><th scope="row">Distance</th><td>${km(f.distance_m)}</td></tr><tr><th scope="row">Travel time on the road</th><td>${mins(f.travel_s)}</td></tr>
      <tr><th scope="row">Assumed delay from issues</th><td>${f.assumed_issue_delay_s ? "+ " + mins(f.assumed_issue_delay_s) : "none"}</td></tr>
      <tr class="net"><th scope="row">Estimated total</th><td>${mins(f.adjusted_s)}</td></tr></tbody></table>`;
  }
  h += `<h2 style="margin-top:14px">Issues on the fastest route (${f.issue_count})</h2>${issueList(f.issues, !!a)}`;
  if (a) h += `<h2>Issues on the alternative (${a.issue_count})</h2>${issueList(a.issues, false)}`;
  h += `<details><summary>How these numbers are made, and what they cannot tell you</summary><ul class="small">${r.assumptions.map(x => `<li>${esc(x)}</li>`).join("")}</ul>
   <p class="small muted">Route engine: ${esc(eng.used === "osrm" ? "OSRM" + (eng.public_demo_server ? " (free public demo server)" : "") : "offline road graph")}. ${esc(eng.note || "")}</p></details>`;
  $("#out").innerHTML = h;
  draw(r);
}
function draw(r) {
  layer.clearLayers();
  const f = r.fastest, a = r.alternative, all = [];
  const line = (g, o) => { const pl = L.polyline(g, o).addTo(layer); all.push(...g); return pl; };
  if (a) { line(a.geometry, { color: "#fff", weight: 10, opacity: .9 }); line(a.geometry, { color: "#0b6b5e", weight: 5, dashArray: "2 9", lineCap: "round" }).bindTooltip("Alternative route"); }
  line(f.geometry, { color: "#fff", weight: 10, opacity: .9 }); line(f.geometry, { color: "#1e2429", weight: 5 }).bindTooltip("Fastest route");
  const seen = new Set();
  [...f.issues, ...(a ? a.issues : [])].forEach(i => {
    if (seen.has(i.id)) return; seen.add(i.id);
    const col = SEV_COLOR[i.severity];
    const m = L.circleMarker([i.lat, i.lon], { radius: i.severity === "high" ? 11 : i.severity === "medium" ? 9 : 7, color: "#fff", weight: 2, fillColor: col, fillOpacity: 1 }).addTo(layer);
    m.bindPopup(`<b>${esc(i.type)}</b><br>${SEV_LABEL[i.severity]} severity · ${i.reports} report${i.reports === 1 ? "" : "s"}<br>Assumed delay ${i.assumed_delay_s ? mins(i.assumed_delay_s) : "none"}${i.avoided_by_alternative ? "<br><b>Avoided by the alternative</b>" : ""}`);
  });
  if (all.length) map.fitBounds(L.latLngBounds(all), { padding: [40, 40] });
}

/* ---------- start ---------- */
map = baseMap("map"); layer = L.layerGroup().addTo(map);
bindSuggest("from"); bindSuggest("to");
map.on("click", e => { setPoint(nextClick, e.latlng.lat, e.latlng.lng); nextClick = nextClick === "from" ? "to" : "from"; });
$("#rf").onsubmit = findRoutes;
$("#swap").onclick = () => { const a = pts.from, b = pts.to, ta = $("#from").value, tb = $("#to").value; if (b) setPoint("from", b.lat, b.lon, tb); if (a) setPoint("to", a.lat, a.lon, ta); };
$("#gps").onclick = () => {
  if (!navigator.geolocation) return toast("Location is not available in this browser. Type a place or tap the map.", true);
  navigator.geolocation.getCurrentPosition(p => { setPoint("from", p.coords.latitude, p.coords.longitude, "My location"); nextClick = "to"; }, () => toast("Could not get your location. Type a place or tap the map.", true), { enableHighAccuracy: true, timeout: 10000 });
};
(async () => {
  try { const s = await api("/api/public/stats"); if (s.sample_reports) { const b = $("#banner"); b.hidden = false; b.innerHTML = `Demonstration mode: ${s.sample_reports} of the ${s.reports} reports are <b>synthetic samples</b>, so issues shown on routes may not be real.`; } } catch { }
  const q = new URLSearchParams(location.search), f = q.get("from"), t = q.get("to");
  const ll = v => { const m = /^(-?\d+\.?\d*),(-?\d+\.?\d*)$/.exec(v || ""); return m ? [+m[1], +m[2]] : null; };
  if (ll(f) && ll(t)) { setPoint("from", ...ll(f)); setPoint("to", ...ll(t)); nextClick = "from"; findRoutes(); }
})();
