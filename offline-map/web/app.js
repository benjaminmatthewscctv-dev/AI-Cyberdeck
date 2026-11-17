/* Offline map: MapLibre GL + a local PMTiles file + the local search / waypoint API. No request leaves this computer. */
(function () {
  "use strict";
  const $ = (s) => document.querySelector(s);
  const ORIGIN = location.origin;
  const store = {
    get(k, d) { try { const v = localStorage.getItem("offmap." + k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem("offmap." + k, JSON.stringify(v)); } catch (e) { /* private mode */ } },
  };
  const api = async (path, opts) => {
    const r = await fetch("api/" + path, opts);
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || r.statusText);
    return d;
  };
  const el = (tag, props, ...kids) => {
    const e = document.createElement(tag);
    Object.entries(props || {}).forEach(([k, v]) => {
      if (k === "class") e.className = v; else if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else if (v !== undefined) e.setAttribute(k, v);
    });
    kids.flat().forEach((c) => c != null && e.append(c.nodeType ? c : document.createTextNode(String(c))));
    return e;
  };
  const fmtLL = (lat, lon) => lat.toFixed(6) + ", " + lon.toFixed(6);
  const ICON = { address: "#", street: "St", place: "P", poi: "★", waypoint: "W", coords: "⌖" };

  let info = { region: {}, tiles: false, stats: {} };
  let waypoints = [];
  let marker = null, popup = null;

  // ---------------------------------------------------------------- map
  if (!window.maplibregl) {
    $("#banner").hidden = false;
    $("#banner").innerHTML = "The map library is not downloaded yet. Run <code>python offline_map.py assets</code> (or <code>setup</code>) once with internet.";
    return;
  }
  const protocol = new pmtiles.Protocol();
  maplibregl.addProtocol("pmtiles", protocol.tile);

  function style(flavor) {
    return {
      version: 8,
      glyphs: ORIGIN + "/assets/fonts/{fontstack}/{range}.pbf",
      sprite: ORIGIN + "/assets/sprites/v4/" + flavor,
      sources: {
        protomaps: { type: "vector", url: "pmtiles://" + ORIGIN + "/tiles/map.pmtiles",
          attribution: '<a href="https://openstreetmap.org/copyright">&copy; OpenStreetMap</a> · <a href="https://protomaps.com">Protomaps</a>' },
      },
      layers: basemaps.layers("protomaps", basemaps.namedFlavor(flavor), { lang: "en" }),
    };
  }

  const flavor = store.get("theme", "dark");
  $("#theme").value = flavor;
  const saved = store.get("view", null);
  const map = new maplibregl.Map({
    container: "map", style: style(flavor), center: saved ? saved.c : [-96, 38], zoom: saved ? saved.z : 3,
    hash: false, attributionControl: { compact: true }, maxPitch: 70,
  });
  map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), "top-right");
  map.addControl(new maplibregl.GeolocateControl({ positionOptions: { enableHighAccuracy: true }, trackUserLocation: true }), "top-right");
  map.addControl(new maplibregl.ScaleControl({ unit: store.get("units", "imperial") }), "bottom-right");

  function addOverlays() {
    if (map.getSource("wp")) return;
    map.addSource("wp", { type: "geojson", data: wpGeojson() });
    map.addLayer({ id: "wp-halo", type: "circle", source: "wp", paint: { "circle-radius": 9, "circle-color": "#000", "circle-opacity": 0.35, "circle-blur": 0.6 } });
    map.addLayer({ id: "wp-dot", type: "circle", source: "wp",
      paint: { "circle-radius": 6, "circle-color": ["get", "color"], "circle-stroke-color": "#fff", "circle-stroke-width": 1.6 } });
    map.addLayer({ id: "wp-label", type: "symbol", source: "wp", minzoom: 9,
      layout: { "text-field": ["get", "name"], "text-font": ["Noto Sans Medium"], "text-size": 12, "text-offset": [0, 1.1], "text-anchor": "top", "text-optional": true },
      paint: { "text-color": "#fff", "text-halo-color": "#000", "text-halo-width": 1.4 } });
  }
  map.on("style.load", addOverlays);
  map.on("moveend", () => { const c = map.getCenter(); store.set("view", { c: [c.lng, c.lat], z: map.getZoom() }); });
  map.on("mousemove", (e) => { $("#coords").textContent = fmtLL(e.lngLat.lat, e.lngLat.lng) + "   z" + map.getZoom().toFixed(1); });
  map.on("mouseenter", "wp-dot", () => (map.getCanvas().style.cursor = "pointer"));
  map.on("mouseleave", "wp-dot", () => (map.getCanvas().style.cursor = ""));

  $("#theme").addEventListener("change", (e) => {
    store.set("theme", e.target.value);
    map.setStyle(style(e.target.value), { diff: false });
  });

  // ---------------------------------------------------------------- popups
  function openPopup(lngLat, content) {
    if (popup) popup.remove();
    popup = new maplibregl.Popup({ maxWidth: "320px", focusAfterOpen: false }).setLngLat(lngLat).setDOMContent(content).addTo(map);
  }
  function llLine(lat, lon) {
    return el("div", { class: "ll", title: "Click to copy", onclick: () => navigator.clipboard && navigator.clipboard.writeText(fmtLL(lat, lon)) }, fmtLL(lat, lon));
  }
  function placePopup(r) {
    const box = el("div", { class: "pop" },
      el("h4", {}, r.label), el("div", { class: "sub" }, r.detail || r.kind), llLine(r.lat, r.lon),
      el("div", { class: "row" }, el("button", { onclick: () => editWaypoint({ name: r.label, lat: r.lat, lon: r.lon, notes: "" }) }, "Save as waypoint")));
    openPopup([r.lon, r.lat], box);
  }
  async function whatsHere(lat, lon) {
    const box = el("div", { class: "pop" }, el("h4", {}, "Looking up…"), llLine(lat, lon));
    openPopup([lon, lat], box);
    let near = null;
    try { near = (await api("reverse?lat=" + lat + "&lon=" + lon)).result; } catch (e) { /* no index yet */ }
    const title = near ? near.label : "Dropped pin";
    box.replaceChildren(
      el("h4", {}, title),
      el("div", { class: "sub" }, near ? (near.detail + (near.distance_m > 15 ? " · " + near.distance_m + " m away" : "")) : "no address nearby"),
      llLine(lat, lon),
      el("div", { class: "row" }, el("button", { onclick: () => editWaypoint({ name: near ? near.label : "", lat, lon, notes: "" }) }, "Save waypoint here")));
  }
  function editWaypoint(w) {
    const name = el("input", { value: w.name || "", placeholder: "Name", maxlength: "120" });
    const notes = el("textarea", { placeholder: "Notes" }); notes.value = w.notes || "";
    const color = el("select", {}, ...[["#ff3b6b", "red"], ["#19e3c2", "teal"], ["#ffb020", "amber"], ["#3d8bff", "blue"], ["#a463ff", "purple"], ["#ffffff", "white"]]
      .map(([v, n]) => el("option", { value: v }, n)));
    color.value = w.color || "#ff3b6b";
    const save = async () => {
      const body = JSON.stringify({ name: name.value, notes: notes.value, color: color.value, lat: w.lat, lon: w.lon });
      try {
        const d = w.id ? await api("waypoints/" + w.id, { method: "PUT", body }) : await api("waypoints", { method: "POST", body });
        await loadWaypoints(); popup && popup.remove(); showWaypoint(d.waypoint);
      } catch (e) { alert("Could not save: " + e.message); }
    };
    const kids = [el("h4", {}, w.id ? "Edit waypoint" : "New waypoint"), llLine(w.lat, w.lon), name, notes, color,
      el("div", { class: "row" }, el("button", { onclick: save }, "Save"),
        w.id ? el("button", { class: "danger", onclick: () => delWaypoint(w) }, "Delete") : el("button", { onclick: () => popup.remove() }, "Cancel"))];
    openPopup([w.lon, w.lat], el("div", { class: "pop", onkeydown: (e) => { if (e.key === "Enter" && e.target.tagName === "INPUT") save(); } }, kids));
    setTimeout(() => name.focus(), 30);
  }
  async function delWaypoint(w) {
    if (!confirm('Delete waypoint "' + w.name + '"?')) return;
    try { await api("waypoints/" + w.id, { method: "DELETE" }); popup && popup.remove(); await loadWaypoints(); } catch (e) { alert(e.message); }
  }
  function showWaypoint(w) {
    const box = el("div", { class: "pop" }, el("h4", {}, w.name), w.notes ? el("div", { class: "sub" }, w.notes) : el("div", { class: "sub" }, "waypoint"),
      llLine(w.lat, w.lon),
      el("div", { class: "row" }, el("button", { onclick: () => editWaypoint(w) }, "Edit"), el("button", { class: "danger", onclick: () => delWaypoint(w) }, "Delete")));
    openPopup([w.lon, w.lat], box);
  }

  map.on("click", (e) => {
    const hit = map.queryRenderedFeatures(e.point, { layers: map.getLayer("wp-dot") ? ["wp-dot"] : [] })[0];
    if (hit) { const w = waypoints.find((x) => x.id === hit.properties.id); if (w) return showWaypoint(w); }
    whatsHere(+e.lngLat.lat.toFixed(7), +e.lngLat.lng.toFixed(7));
  });

  function goTo(r, zoom) {
    if (marker) marker.remove();
    if (r.kind !== "waypoint") marker = new maplibregl.Marker({ color: "#19e3c2" }).setLngLat([r.lon, r.lat]).addTo(map);
    const z = zoom || { place: 12, street: 16, address: 17.5, poi: 17, waypoint: 16, coords: 16 }[r.kind] || 15;
    map.flyTo({ center: [r.lon, r.lat], zoom: Math.max(z, r.kind === "place" ? 0 : map.getZoom()), speed: 1.6 });
    if (r.kind === "waypoint") { const w = waypoints.find((x) => x.id === r.id); if (w) return showWaypoint(w); }
    placePopup(r);
  }

  // ---------------------------------------------------------------- search
  let seq = 0, timer = null, results = [], sel = -1;
  async function search(q) {
    const my = ++seq;
    if (!q.trim()) { results = []; return renderResults(); }
    const c = map.getCenter();
    try {
      const d = await api("search?q=" + encodeURIComponent(q) + "&lat=" + c.lat.toFixed(5) + "&lon=" + c.lng.toFixed(5) + "&limit=25");
      if (my !== seq) return;
      results = d.results; sel = results.length ? 0 : -1; renderResults();
    } catch (e) { if (my === seq) { results = []; renderResults(e.message); } }
  }
  function renderResults(err) {
    const ul = $("#resultlist"); ul.replaceChildren();
    $("#hint").hidden = !!$("#q").value.trim();
    if (err) ul.append(el("li", {}, el("div", { class: "t" }, el("div", { class: "l2" }, "Search failed: " + err))));
    else if ($("#q").value.trim() && !results.length) ul.append(el("li", {}, el("div", { class: "t" }, el("div", { class: "l2" }, "Nothing found. Try fewer words, or check the spelling."))));
    results.forEach((r, i) => ul.append(el("li", { class: i === sel ? "sel" : "", onclick: () => { sel = i; renderResults(); goTo(r); } },
      el("span", { class: "ico " + r.kind }, ICON[r.kind] || "•"),
      el("div", { class: "t" }, el("div", { class: "l1" }, r.label), el("div", { class: "l2" }, r.detail || r.kind)))));
  }
  $("#q").addEventListener("input", (e) => { clearTimeout(timer); timer = setTimeout(() => search(e.target.value), 140); showTab("results"); });
  $("#q").addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault(); if (!results.length) return;
      sel = (sel + (e.key === "ArrowDown" ? 1 : -1) + results.length) % results.length; renderResults();
      const li = $("#resultlist").children[sel]; li && li.scrollIntoView({ block: "nearest" });
    } else if (e.key === "Enter") {
      clearTimeout(timer);
      if (results[sel]) goTo(results[sel]); else search(e.target.value).then(() => results[0] && goTo(results[0]));
    } else if (e.key === "Escape") { e.target.value = ""; search(""); }
  });
  $("#clear").addEventListener("click", () => { $("#q").value = ""; search(""); $("#q").focus(); if (marker) marker.remove(); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "/" && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) { e.preventDefault(); $("#q").focus(); $("#q").select(); }
  });

  // ---------------------------------------------------------------- waypoints
  function wpGeojson() {
    return { type: "FeatureCollection", features: waypoints.map((w) => ({ type: "Feature", geometry: { type: "Point", coordinates: [w.lon, w.lat] },
      properties: { id: w.id, name: w.name, color: w.color } })) };
  }
  async function loadWaypoints() {
    try { waypoints = (await api("waypoints")).waypoints; } catch (e) { waypoints = []; }
    if (map.getSource("wp")) map.getSource("wp").setData(wpGeojson());
    $("#wpcount").textContent = waypoints.length ? "(" + waypoints.length + ")" : "";
    renderWaypoints();
  }
  function renderWaypoints() {
    const f = $("#wpfilter").value.trim().toLowerCase();
    const ul = $("#wplist"); ul.replaceChildren();
    const list = waypoints.filter((w) => !f || (w.name + " " + w.notes).toLowerCase().includes(f));
    if (!list.length) ul.append(el("li", {}, el("div", { class: "t" }, el("div", { class: "l2" }, waypoints.length ? "No match." : "No waypoints yet. Click the map, or save a search result."))));
    list.forEach((w) => ul.append(el("li", { onclick: () => goTo(Object.assign({ kind: "waypoint" }, w)) },
      el("span", { class: "ico waypoint", style: "background:" + w.color }, "W"),
      el("div", { class: "t" }, el("div", { class: "l1" }, w.name), el("div", { class: "l2" }, w.notes || fmtLL(w.lat, w.lon))))));
  }
  $("#wpfilter").addEventListener("input", renderWaypoints);
  $("#addcenter").addEventListener("click", () => { const c = map.getCenter(); editWaypoint({ name: "", lat: +c.lat.toFixed(7), lon: +c.lng.toFixed(7) }); });
  $("#import").addEventListener("change", async (e) => {
    const f = e.target.files[0]; if (!f) return;
    try { const d = await api("waypoints/import", { method: "POST", body: await f.arrayBuffer() }); alert("Imported " + d.added + " waypoints."); await loadWaypoints(); }
    catch (err) { alert("Import failed: " + err.message); }
    e.target.value = "";
  });

  // ---------------------------------------------------------------- panel
  function showTab(t) {
    document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === t));
    document.querySelectorAll(".tab").forEach((s) => s.classList.toggle("on", s.id === t));
  }
  document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
  $("#collapse").addEventListener("click", () => $("#panel").classList.toggle("collapsed"));

  // ---------------------------------------------------------------- start
  (async function start() {
    try { info = await api("info"); } catch (e) { /* server too old? */ }
    const reg = info.region || {};
    $("#region").textContent = reg.name ? "· " + reg.name : "";
    const s = info.stats || {};
    const n = (x, one, many) => (x || 0).toLocaleString() + " " + (x === 1 ? one : many);
    $("#stats").textContent = [n(s.addresses, "address", "addresses"), n((s.places || 0) + (s.pois || 0), "place", "places"),
      n(s.streets, "street", "streets")].join(" · ");
    if (!info.tiles) {
      $("#banner").hidden = false;
      $("#banner").innerHTML = "No map tiles yet. Run <code>python offline_map.py setup --region &lt;name&gt;</code> once with internet.";
    }
    if (!saved && reg.bbox) map.fitBounds([[reg.bbox[0], reg.bbox[1]], [reg.bbox[2], reg.bbox[3]]], { padding: 20, duration: 0 });
    await loadWaypoints();
  })();
})();
