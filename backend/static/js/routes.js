/* Citizen portal: "Plan a route" tab.
   Improvements over the original:
   - Travel mode selector (car / walk / bike) with per-mode icons and speed notes
   - Landmark / address geocoding via /api/public/routes/geocode (Nominatim) in addition to road search
   - Distance warning before firing a very long request
   - Turn-by-turn directions panel (collapsible per route)
   - Issue recency badge ("report from X days ago") on worst-spot details
   - Friendly OSRM-unavailable message
   - Keyboard-accessible mode buttons
*/

let planMap, planPts = { a: null, b: null }, planMarks = {}, planPick = null,
    planLines = [], planIssueLayer, planData = null, planSel = 0, planMode = "car";

const ROUTE_COLOR = ["#1b6fa8", "#6b3fa0", "#b36b00"];
const TAGS = {
  recommended:      ["b-ok",       "Recommended"],
  quickest:         ["b-official", "Quickest"],
  fewest_problems:  ["b-citizen",  "Fewest problems"],
};
const MODE_META = {
  car:  { icon: "🚗", label: "Car",        note: "Driving times, car-profile routing" },
  bike: { icon: "🚲", label: "Bike",       note: "Cycling times; potholes & cracks weighted higher" },
  walk: { icon: "🚶", label: "Walk",       note: "Walking times; footpath & drainage issues weighted higher" },
};

/* ── init ── */
function initPlan() {
  if (planMap) return;
  planMap = baseMap("planmap");
  planIssueLayer = L.layerGroup().addTo(planMap);

  // Click on map: if pick mode is armed use that; otherwise set A first then B
  planMap.on("click", e => {
    if (planPick) {
      setPlanPoint(planPick, e.latlng.lat, e.latlng.lng, "Pin on map");
    } else if (!planPts.a) {
      setPlanPoint("a", e.latlng.lat, e.latlng.lng, "Pin on map");
    } else if (!planPts.b) {
      setPlanPoint("b", e.latlng.lat, e.latlng.lng, "Pin on map");
    } else {
      // Both set — re-arm A so user can move start
      setPlanPoint("a", e.latlng.lat, e.latlng.lng, "Pin on map");
    }
  });
  $("#pickA").onclick  = () => armPick("a");
  $("#pickB").onclick  = () => armPick("b");
  $("#swapAB").onclick = () => {
    const a = planPts.a, b = planPts.b;
    planPts = { a: null, b: null };
    b && setPlanPoint("a", b.lat, b.lon, b.label, true);
    a && setPlanPoint("b", a.lat, a.lon, a.label, true);
    if (a && b) findRoutes();
  };
  $("#findRoutes").onclick = findRoutes;
  $("#gpsA").onclick = () => {
    if (!navigator.geolocation)
      return toast("Location not available in this browser. Tap the map instead.", true);
    navigator.geolocation.getCurrentPosition(
      p => setPlanPoint("a", p.coords.latitude, p.coords.longitude, "Your location"),
      () => toast("Could not get your location. Tap the map instead.", true),
      { enableHighAccuracy: true, timeout: 10000 }
    );
  };
  // search boxes — both road search and geocoding
  [["a", "#qa", "#ra"], ["b", "#qb", "#rb"]].forEach(([k, inp, box]) => {
    let t;
    $(inp).oninput = () => { clearTimeout(t); t = setTimeout(() => searchPlace(k, inp, box), 300); };
  });
  // mode buttons
  document.querySelectorAll("[data-mode]").forEach(btn => {
    btn.onclick = () => setMode(btn.dataset.mode);
    btn.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setMode(btn.dataset.mode); } };
  });
}

function planResize() { if (planMap) planMap.invalidateSize(); }

/* ── travel mode ── */
function setMode(m) {
  planMode = m;
  document.querySelectorAll("[data-mode]").forEach(btn => {
    const on = btn.dataset.mode === m;
    btn.classList.toggle("primary", on);
    btn.classList.toggle("ghost",   !on);
    btn.setAttribute("aria-pressed", String(on));
  });
  const meta = MODE_META[m] || MODE_META.car;
  const noteEl = $("#mode-note");
  if (noteEl) noteEl.textContent = meta.note;
}

/* ── pin placement ── */
function armPick(k) {
  planPick = k;
  $("#pickA").classList.toggle("primary", k === "a");
  $("#pickB").classList.toggle("primary", k === "b");
  $("#plantip").textContent = k === "a" ? "Tap the map to place the start." : "Tap the map to place the destination.";
}

function setPlanPoint(k, lat, lon, text, quiet) {
  planPts[k] = { lat, lon, label: text };
  const color = k === "a" ? "#2d7a3e" : "#b3261e";
  const icon  = L.divIcon({
    className: "",
    html: `<div style="background:${color};color:#fff;font:700 13px sans-serif;width:26px;height:26px;border-radius:50%;display:flex;align-items:center;justify-content:center;border:2px solid #fff;box-shadow:0 1px 4px #0006">${k === "a" ? "A" : "B"}</div>`,
    iconSize: [26, 26], iconAnchor: [13, 13],
  });
  if (planMarks[k]) planMarks[k].setLatLng([lat, lon]);
  else {
    planMarks[k] = L.marker([lat, lon], { icon, draggable: true, title: k === "a" ? "Start" : "Destination" })
      .addTo(planMap)
      .on("dragend", e => { const p = e.target.getLatLng(); setPlanPoint(k, p.lat, p.lng, "Pin on map"); });
  }
  const inputEl = $(k === "a" ? "#qa" : "#qb");
  inputEl.value = text || "";
  $(k === "a" ? "#ra" : "#rb").innerHTML = "";
  planPick = null;
  $("#pickA").classList.remove("primary");
  $("#pickB").classList.remove("primary");
  $("#plantip").textContent = planPts.a && planPts.b
    ? 'Press "Find routes".'
    : planPts.a ? "Now tap the map or search for the destination." : "Tap the map or search for the start.";
  if (!quiet && !(planPts.a && planPts.b)) planMap.setView([lat, lon], Math.max(planMap.getZoom(), 13));
  updateDistanceHint();
}

/* ── distance hint ── */
function updateDistanceHint() {
  const hint = $("#dist-hint");
  if (!hint || !planPts.a || !planPts.b) { if (hint) hint.hidden = true; return; }
  const d = haversineKm(planPts.a.lat, planPts.a.lon, planPts.b.lat, planPts.b.lon);
  hint.hidden = false;
  if (d > 70) {
    hint.className = "notice bad";
    hint.textContent = `⚠ These points are ${d.toFixed(1)} km apart (straight line). The 70 km limit will be exceeded.`;
  } else if (d > 20) {
    hint.className = "notice";
    hint.textContent = `These points are ${d.toFixed(1)} km apart — route calculation may take a moment.`;
  } else {
    hint.className = "";
    hint.hidden = true;
  }
}

function haversineKm(lat1, lon1, lat2, lon2) {
  const R = 6371, dLat = (lat2 - lat1) * Math.PI / 180, dLon = (lon2 - lon1) * Math.PI / 180;
  const a = Math.sin(dLat / 2) ** 2 + Math.cos(lat1 * Math.PI / 180) * Math.cos(lat2 * Math.PI / 180) * Math.sin(dLon / 2) ** 2;
  return R * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

/* ── place / road search ── */
async function searchPlace(k, inp, box) {
  const q = $(inp).value.trim(), out = $(box);
  if (q.length < 2) { out.innerHTML = ""; return; }
  out.innerHTML = `<p class="muted small">Searching…</p>`;
  try {
    // run road search and geocoding in parallel
    const [roads, places] = await Promise.all([
      api("/api/public/roads/search?q=" + encodeURIComponent(q)).catch(() => []),
      api("/api/public/routes/geocode?q=" + encodeURIComponent(q) +
          (planPts[k === "a" ? "b" : "a"]
            ? `&lat_hint=${planPts[k === "a" ? "b" : "a"].lat}&lon_hint=${planPts[k === "a" ? "b" : "a"].lon}`
            : "")
      ).catch(() => []),
    ]);

    if (!roads.length && !places.length) {
      out.innerHTML = `<p class="muted small">No results for "<b>${esc(q)}</b>". Tap the map to place a pin.</p>`;
      return;
    }
    let html = "";
    if (roads.length) {
      html += `<p class="small muted" style="margin:4px 0 2px;font-weight:700">Roads in this system</p>`;
      html += roads.slice(0, 5).map(x =>
        `<button type="button" class="roadpick" data-lat="${x.lat}" data-lon="${x.lon}" data-name="${esc(x.name)}">
          🛣 ${esc(x.name)}
        </button>`
      ).join("");
    }
    if (places.length) {
      html += `<p class="small muted" style="margin:6px 0 2px;font-weight:700">Landmarks &amp; addresses</p>`;
      html += places.slice(0, 5).map(x =>
        `<button type="button" class="roadpick" data-lat="${x.lat}" data-lon="${x.lon}" data-name="${esc(x.name)}">
          📍 ${esc(x.name)}
        </button>`
      ).join("");
    }
    out.innerHTML = html;
    out.querySelectorAll(".roadpick").forEach(b =>
      b.onclick = () => { setPlanPoint(k, +b.dataset.lat, +b.dataset.lon, b.dataset.name); out.innerHTML = ""; }
    );
  } catch (e) {
    out.innerHTML = `<p class="muted small">Search failed: ${esc(e.message)}</p>`;
  }
}

/* ── find routes ── */
async function findRoutes() {
  const box = $("#routeres");
  if (!planPts.a || !planPts.b) {
    box.innerHTML = `<div class="notice bad" role="alert">Choose both a start and a destination first.</div>`;
    return;
  }
  const d = haversineKm(planPts.a.lat, planPts.a.lon, planPts.b.lat, planPts.b.lon);
  if (d > 70) {
    box.innerHTML = `<div class="notice bad" role="alert">These points are ${d.toFixed(1)} km apart. The maximum is 70 km straight-line distance. Move the pins closer together.</div>`;
    return;
  }
  const btn = $("#findRoutes"); btn.disabled = true; btn.textContent = "Finding routes…";
  box.innerHTML = `<p class="muted" role="status">Finding routes and checking road problems…</p>`;
  try {
    planData = await api(
      "/api/public/routes" +
      qs({ from_lat: planPts.a.lat, from_lon: planPts.a.lon, to_lat: planPts.b.lat, to_lon: planPts.b.lon, mode: planMode })
    );
    planSel = Math.max(0, planData.routes.findIndex(r => r.id === planData.recommended));
    drawRoutes(true);
    renderCards();
  } catch (e) {
    clearLines();
    let msg = e.message;
    // friendlier messages for known failure modes
    if (/503|unavailable/i.test(msg))
      msg = 'The routing service is currently unavailable. Try again in a moment, or switch to "Local roads only" if that option appears.';
    if (/404|no route|not connected/i.test(msg))
      msg = "No route could be found between these points. The road data for this area may not be fully loaded. Try moving the pins to a main road.";
    if (/snap|mapped road/i.test(msg))
      msg = msg + " Try moving the pin closer to a named road.";
    box.innerHTML = `<div class="notice bad" role="alert">${esc(msg)}</div>`;
  }
  btn.disabled = false; btn.textContent = "Find routes";
}

/* ── map drawing ── */
function clearLines() { planLines.forEach(l => planMap.removeLayer(l)); planLines = []; planIssueLayer.clearLayers(); }

function drawRoutes(fit) {
  clearLines();

  // Draw non-selected routes first (so selected renders on top)
  const order = planData.routes.map((_, i) => i).sort((x, y) => (x === planSel) - (y === planSel));

  order.forEach(i => {
    const r   = planData.routes[i];
    const on  = i === planSel;
    const col = ROUTE_COLOR[i];

    // Every route is fully visible — selected is thick + solid, others are
    // medium weight + slightly transparent but NOT dashed (dashed hides them)
    const l = L.geoJSON(r.geometry, {
      style: {
        color:       col,
        weight:      on ? 9 : 6,
        opacity:     on ? 1.0 : 0.75,
        dashArray:   null,          // all solid
        lineCap:     "round",
        lineJoin:    "round",
      }
    }).addTo(planMap);

    // Outline effect for the selected route: a wider semi-transparent layer behind
    if (on) {
      L.geoJSON(r.geometry, {
        style: { color: col, weight: 16, opacity: 0.18, dashArray: null, lineCap: "round" },
        interactive: false,
      }).addTo(planMap);
    }

    l.on("click", () => selectRoute(i));

    // Hover: thicken the line and show tooltip
    l.on("mouseover", function() {
      if (i !== planSel) this.setStyle({ weight: 9, opacity: 1.0 });
    });
    l.on("mouseout", function() {
      if (i !== planSel) this.setStyle({ weight: 6, opacity: 0.75 });
    });

    const issueText = r.issues.problem_spots
      ? `${r.issues.problem_spots} problem spot(s)`
      : "No reported problems";
    const liveTag = r.traffic_source === "here" ? " ⚡live" : "";
    l.bindTooltip(
      `<b style="color:${col}">Route ${r.id}</b>` +
      (r.tags.includes("recommended") ? ' ★' : '') +
      `<br>${Math.round(r.duration_min)} min${liveTag} · ${r.distance_km} km<br>${issueText}`,
      { sticky: true, className: "route-tooltip" }
    );
    planLines.push(l);
  });

  // Problem spots for the selected route
  const sel = planData.routes[planSel];
  sel.issues.worst.forEach(w => {
    const ageText = w.age_days > 0 ? `<br><span class="small muted">Report ${w.age_days} day(s) ago</span>` : "";
    L.circleMarker([w.lat, w.lon], {
      radius: 8 + Math.min(w.reports, 6), color: "#b3261e", weight: 2, fillColor: "#b3261e", fillOpacity: 0.35,
    }).addTo(planIssueLayer).bindPopup(
      `<b>${esc(CAT[w.category] || w.category)}</b><br>` +
      (w.kind === "cluster" ? `${w.reports} similar reports` : "1 report") +
      (w.road ? ` on ${esc(w.road)}` : "") +
      `<br>${w.km_from_start} km from start${ageText}<br>` +
      `<span class="small">Citizen reports, not confirmed.</span>` +
      (w.sample ? `<br><span class="badge b-sample">SAMPLE</span>` : "")
    );
  });

  if (fit) planMap.fitBounds(L.featureGroup(planLines).getBounds().pad(0.15));
}

function selectRoute(i) { planSel = i; drawRoutes(false); renderCards(); }

/* ── route cards ── */
function renderCards() {
  const d = planData, box = $("#routeres");
  const modeIcon = (MODE_META[d.mode] || MODE_META.car).icon;
  const cards = d.routes.map((r, i) => {
    const s = r.issues;
    const tags = r.tags.map(t => `<span class="badge ${TAGS[t][0]}">${TAGS[t][1]}</span>`).join(" ");
    const cats = Object.entries(s.by_category)
      .map(([k, v]) => `<span class="chip">${esc(CAT[k] || k)}: ${v}</span>`).join("");
    const worst = s.worst.length
      ? `<details><summary class="small">Most serious problem spots (${s.worst.length})</summary>
           <ul class="small" style="margin:6px 0 0 18px;padding:0">
             ${s.worst.map(w =>
               `<li>${esc(CAT[w.category] || w.category)}` +
               (w.reports > 1 ? ` (${w.reports} reports)` : "") +
               (w.road ? `, ${esc(w.road)}` : "") +
               `, ${w.km_from_start} km from start` +
               (w.age_days > 0 ? ` <span class="muted small">${w.age_days}d old</span>` : "") +
               (w.sample ? ` ${sample(true)}` : "") +
               "</li>"
             ).join("")}
           </ul></details>` : "";

    // turn-by-turn steps
    const steps = (r.steps || []);
    const stepsList = steps.length
      ? `<details style="margin-top:8px"><summary class="small">Turn-by-turn directions (${steps.length} steps)</summary>
           <ol class="small" style="margin:6px 0 0 18px;padding:0;line-height:1.6">
             ${steps.map(st => `<li>${esc(st.instruction)}</li>`).join("")}
           </ol></details>` : "";

    return `<div class="card rcard${i === planSel ? " sel" : ""}" data-i="${i}" tabindex="0" role="button" aria-pressed="${i === planSel}"
        style="border-left:6px solid ${ROUTE_COLOR[i]};cursor:pointer;transition:box-shadow .15s,transform .1s;${i === planSel ? `box-shadow:0 0 0 2px ${ROUTE_COLOR[i]},0 4px 12px rgba(0,0,0,.18);` : ""}">
      <div class="row" style="gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:6px">
        <span style="display:inline-flex;align-items:center;justify-content:center;width:28px;height:28px;border-radius:50%;background:${ROUTE_COLOR[i]};color:#fff;font-weight:800;font-size:.9rem;flex-shrink:0">${esc(r.id)}</span>
        <b style="font-size:1rem">${modeIcon} Route ${esc(r.id)}</b>
        ${tags}
        ${i === planSel ? '<span style="margin-left:auto;font-size:.75rem;font-weight:700;color:var(--ink-3)">SELECTED</span>' : ''}
      </div>
      <div class="rstats">
        <span><b>${Math.round(r.duration_min)}</b> min${
          r.traffic_source === "google"    ? ' <span style="font-size:.7rem;font-weight:700;background:#2d7a3e;color:#fff;padding:1px 6px;border-radius:3px;vertical-align:middle">🔴 LIVE</span>' :
          r.traffic_source === "here"      ? ' <span style="font-size:.7rem;font-weight:700;background:#2d7a3e;color:#fff;padding:1px 6px;border-radius:3px;vertical-align:middle">🔴 LIVE</span>' :
          r.traffic_source === "estimated" ? ' <span style="font-size:.7rem;font-weight:700;background:#a8610f;color:#fff;padding:1px 6px;border-radius:3px;vertical-align:middle">EST</span>' : ''
        }</span>
        <span><b>${r.distance_km}</b> km</span>
        <span><b style="color:${s.problem_spots > 0 ? "#b3261e" : "var(--ok)"}">${s.problem_spots}</b> problem spot${s.problem_spots === 1 ? "" : "s"}${s.reports ? ` <span class="muted small">(${s.reports} report${s.reports === 1 ? "" : "s"})</span>` : ""}</span>
      </div>
      ${r.traffic_source === "google" ? `<p class="small muted" style="margin:2px 0">Without traffic: ${Math.round(r.duration_base_min)} min</p>` : ""}
      ${r.traffic_source === "here" && r.duration_typical_min ? `<p class="small muted" style="margin:2px 0">Typical for this time: <b>${Math.round(r.duration_typical_min)} min</b> · Free-flow: ${Math.round(r.duration_base_min)} min</p>` : ""}
      ${r.traffic_source === "estimated" ? `<p class="small muted" style="margin:2px 0">Free-flow: ${Math.round(r.duration_base_min)} min · adjusted for typical Bengaluru traffic</p>` : ""}
      <p class="small" style="margin:4px 0;color:var(--ink-2)">${esc(r.vs_quickest)}</p>
      ${s.problem_spots
        ? `<div class="chips" style="margin:6px 0">${cats}</div>`
        : `<p class="small muted" style="margin:4px 0">✓ No citizen reports within ${d.buffer_m} m of this route.</p>`}
      ${worst}
      ${stepsList}
    </div>`;
  }).join("");

  box.innerHTML =
    `<div class="notice info" style="margin:10px 0"><b>${esc(d.recommendation)}</b></div>` +
    `<div style="display:flex;gap:12px;margin:0 0 8px;flex-wrap:wrap">` +
    d.routes.map((r, i) =>
      `<span style="display:flex;align-items:center;gap:5px;font-size:.82rem;font-weight:700">
        <svg width="28" height="10"><line x1="0" y1="5" x2="28" y2="5" stroke="${ROUTE_COLOR[i]}" stroke-width="${i === planSel ? 5 : 3}" stroke-linecap="round"/></svg>
        Route ${esc(r.id)}${r.tags.includes("recommended") ? " ★" : ""}
      </span>`
    ).join("") +
    `</div>` +
    cards +
    `<ul class="small muted" style="margin:10px 0 0 18px;padding:0">
       ${d.notes.map(n => `<li>${esc(n)}</li>`).join("")}
     </ul>` +
    (d.provider === "osrm"
      ? '<p class="small muted">Routes by OSRM · map data © OpenStreetMap contributors.</p>'
      : '<p class="small muted">Routes computed from local road data.</p>');

  document.querySelectorAll(".rcard", box).forEach(c => {
    c.onclick = e => { if (e.target.closest("details")) return; selectRoute(+c.dataset.i); };
    c.onkeydown = e => { if ((e.key === "Enter" || e.key === " ") && !e.target.closest("details")) { e.preventDefault(); selectRoute(+c.dataset.i); } };
  });
}
