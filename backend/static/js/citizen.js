let pickMap, pin, pos = null;
const tabs = $$(".tabs button");

function show(t) {
  tabs.forEach(b => b.setAttribute("aria-selected", b.dataset.t === t));
  $$("section[role=tabpanel]").forEach(s => s.hidden = s.id !== t);
  if (t === "map")    { initPub();  setTimeout(() => pubMap.invalidateSize(), 50); }
  if (t === "report") { initPick(); setTimeout(() => pickMap.invalidateSize(), 50); }
  if (t === "plan")   { initPlan(); setTimeout(planResize, 50); }
}
tabs.forEach(b => b.onclick = () => { show(b.dataset.t); history.replaceState(null, "", "#" + b.dataset.t); if (b.dataset.t === "plan") writeHash(); });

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
  $("#cat").innerHTML = cats.map(c => `<option value="${esc(c.key)}">${esc(c.label)}</option>`).join("");
  pickMap = baseMap("pick");
  pickMap.on("click", e => setPin(e.latlng.lat, e.latlng.lng, null));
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
    try { localStorage.setItem("is_last", JSON.stringify({ ref: j.ref, token: j.token })); } catch {}
    e.target.reset(); $("#prev").innerHTML = ""; _lmStatus("", "");
    $("#lm-search").value = ""; $("#lm-clear").style.display = "none";
    $("#done").innerHTML = `<div class="receipt"><h2>Report received</h2><p>Reference <span class="code">${esc(j.ref)}</span><br>Tracking code <span class="code">${esc(j.token)}</span></p><p class="small"><b>Write both down now.</b> The tracking code is shown only once.</p><p class="small">Location: ${j.location.road ? esc(j.location.road) : "no mapped road within 60 m"}${j.location.ward ? ", " + esc(j.location.ward) : ""}.</p>${j.grouped_with_similar ? '<p class="small">Grouped with similar nearby reports.</p>' : ""}${j.duplicate ? '<p class="small">Looks like a repeat of a report you just sent.</p>' : ""}</div>`;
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
try { const s = JSON.parse(localStorage.getItem("is_last")); if (s) { $("#ref").value = s.ref; $("#tok").value = s.token; } } catch {}
show(["map","plan","report","track","about"].includes(location.hash.slice(1).split("/")[0]) ? location.hash.slice(1).split("/")[0] : "map");
