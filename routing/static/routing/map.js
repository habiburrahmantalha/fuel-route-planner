(() => {
  const root = document.documentElement;
  const css = (name) => getComputedStyle(root).getPropertyValue(name).trim();

  /* ---------- Map ---------- */
  if (!window.L) {
    document.getElementById("map").textContent = "Map unavailable. Check your connection or use the fuel plan.";
    return;
  }
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  const map = L.map("map", { zoomControl: true, zoomSnap: 0.25 }).setView([39.5, -98.35], 4);
  // Esri gray canvas basemaps: keyless, muted, made for data overlays. Labels sit on a separate layer.
  const esri = (name) => `https://services.arcgisonline.com/ArcGIS/rest/services/Canvas/${name}/MapServer/tile/{z}/{y}/{x}`;
  const tiles = {
    light: [esri("World_Light_Gray_Base"), esri("World_Light_Gray_Reference")],
    dark: [esri("World_Dark_Gray_Base"), esri("World_Dark_Gray_Reference")],
  };
  const attribution = 'Tiles &copy; Esri &mdash; Esri, HERE, Garmin, &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';
  map.createPane("labels").style.zIndex = 450;  // labels above the route line
  map.getPane("labels").style.pointerEvents = "none";
  let baseLayers = [];
  const setTiles = () => {
    baseLayers.forEach((l) => map.removeLayer(l));
    const [base, labels] = tiles[root.dataset.theme];
    baseLayers = [
      L.tileLayer(base, { maxZoom: 16, attribution }).addTo(map),
      L.tileLayer(labels, { maxZoom: 16, pane: "labels" }).addTo(map),
    ];
  };
  setTiles();
  document.addEventListener("themechange", setTiles);

  // Pin a picked city right away, before a route exists (e.g. only Start chosen so far).
  const previewPins = L.layerGroup().addTo(map);
  const previewIcon = (field) => L.divIcon({ className: "", iconSize: [26, 26], iconAnchor: [13, 13],
    html: `<div class="stop-marker" style="background:${css(field === "start" ? "--start" : "--finish")};color:var(--surface);` +
          `${field === "finish" ? "border-radius:8px" : ""}">${field === "start" ? "S" : "F"}</div>` });
  const picked = {};
  document.addEventListener("placepicked", ({ detail: { field, place } }) => {
    if (place.lat == null) return;
    picked[field] = place;
    previewPins.clearLayers();
    const pts = Object.entries(picked).map(([f, p]) => {
      L.marker([p.lat, p.lon], { icon: previewIcon(f), keyboard: false, title: p.label }).addTo(previewPins);
      return [p.lat, p.lon];
    });
    if (pts.length === 1) map.flyTo(pts[0], Math.max(map.getZoom(), 6), { animate: !motion.matches, duration: 0.5 });
    else map.flyToBounds(pts, { padding: [60, 60], animate: !motion.matches, duration: 0.5 });
  });

  const plan = JSON.parse(document.getElementById("plan-data").textContent);
  if (!plan || !plan.route.geometry) return;

  const casing = L.geoJSON(plan.route.geometry, { style: { color: css("--route-casing"), weight: 9, opacity: 0.9 } }).addTo(map);
  const progress = plan.progress;
  const path = plan.route.geometry.coordinates.map(([lon, lat]) => [lat, lon]);
  const reachable = progress ? path.slice(0, progress.limit_index + 1) : path;
  const line = L.polyline(reachable, { color: css("--route"), weight: 5 }).addTo(map);
  let limitPin;
  if (progress) {
    const remaining = path.slice(progress.limit_index);
    L.polyline(remaining, { color: "#E32936", weight: 5, dashArray: "10 6" }).addTo(map);
    const title = "Fuel limit · " + progress.reachable_miles + " mi reachable · " + progress.remaining_miles + " mi remaining";
    limitPin = L.marker([progress.latitude, progress.longitude], {
      title, zIndexOffset: 500,
      icon: L.divIcon({ className: "", iconSize: [28, 28], iconAnchor: [14, 14],
        html: '<div class="stop-marker limit">!</div>' }),
    }).addTo(map).bindPopup(title);
    limitPin.getElement().setAttribute("aria-label", title);
  }
  const bounds = casing.getBounds().extend([plan.start.lat, plan.start.lon]).extend([plan.finish.lat, plan.finish.lon]);
  plan.fuel_stops.forEach(s => bounds.extend([s.latitude, s.longitude]));
  const fit = () => map.fitBounds(bounds, { padding: [48, 64], animate: false, maxZoom: 14 });
  fit();

  const endpoint = (p, label, color, square) => L.marker([p.lat, p.lon], {
    icon: L.divIcon({ className: "", iconSize: [26, 26], iconAnchor: [13, 13],
      html: `<div class="stop-marker" style="background:${color};color:var(--surface);${square ? "border-radius:8px" : ""}">${label}</div>` }),
    title: `${label === "S" ? "Start" : "Finish"}: ${p.label}`,
  }).bindPopup(() => Object.assign(document.createElement("strong"), {textContent: p.label})).addTo(map);
  const startMarker = endpoint(plan.start, "S", css("--start"), false);
  const finishMarker = endpoint(plan.finish, "F", css("--finish"), true);

  const mobile = matchMedia("(max-width: 860px)");
  for (const pin of [startMarker, finishMarker]) {
    pin.getElement().setAttribute("aria-label", pin.options.title);
  }
  const cards = [...document.querySelectorAll(".stop-card")];
  const money = n => n.toLocaleString("en-US", { style: "currency", currency: "USD" });
  const positions = plan.fuel_stops.map(s => L.latLng(s.latitude, s.longitude));
  const markers = plan.fuel_stops.map((s, i) => {
    const popup = document.createElement("div");
    const title = document.createElement("strong");
    title.textContent = s.name;
    popup.append(title);
    for (const text of [
      s.city + ", " + s.state + " · Mile " + s.mile_marker,
      s.gallons_purchased.toFixed(2) + " gal at $" + s.price_per_gallon.toFixed(3) + "/gal",
      money(s.cost) + " · ~" + s.distance_from_route_miles.toFixed(1) + " mi off route"
    ]) {
      const row = document.createElement("div");
      row.textContent = text;
      popup.append(row);
    }
    const details = document.createElement("button");
    details.textContent = "View stop " + s.stop_number;
    details.addEventListener("click", () => {
      if (mobile.matches) document.querySelector('.views [data-view="stops"]').click();
      cards[i].focus({ preventScroll: true });
      cards[i].scrollIntoView({ block: "center" });
    });
    popup.append(details);
    const m = L.marker(positions[i], {
      icon: L.divIcon({ className: "", iconSize: [28, 28], iconAnchor: [14, 14], html: '<div class="stop-marker">' + s.stop_number + '</div>' }),
      title: "Stop " + s.stop_number + ": " + s.name, riseOnHover: true,
    }).bindPopup(popup, {maxWidth: 245}).addTo(map);
    m.getElement().setAttribute("aria-label", m.options.title);
    m.on("click", () => select(i, false));
    return m;
  });

  // Separate nearby symbols in screen space. Leader lines retain the actual
  // location, and each zoom starts again from the original coordinates.
  const leaders = L.layerGroup().addTo(map);
  function arrangeMarkers() {
    if (!map.getSize().x) return;
    leaders.clearLayers();
    const occupied = [];
    const size = map.getSize();
    const pins = [startMarker, finishMarker, ...markers];
    const original = [L.latLng(plan.start.lat, plan.start.lon), L.latLng(plan.finish.lat, plan.finish.lon), ...positions];
    if (limitPin) {
      // Keep the limit exactly on the split. Offset nearby labels instead.
      pins.unshift(limitPin);
      original.unshift(L.latLng(progress.latitude, progress.longitude));
    }
    pins.forEach((pin, i) => {
      const origin = map.latLngToContainerPoint(original[i]);
      let point = origin;
      const overlaps = p => occupied.some(q => p.distanceTo(q) < 39);
      if (overlaps(origin)) {
        for (let n = 0; n < 128; n++) {
          const radius = 43 * (1 + Math.floor(n / 12));
          const angle = (n % 12) * Math.PI / 6 - Math.PI / 2;
          const p = origin.add([radius * Math.cos(angle), radius * Math.sin(angle)]);
          if (p.x < 20 || p.y < 20 || p.x > size.x - 20 || p.y > size.y - 35 || overlaps(p)) continue;
          point = p;
          break;
        }
      }
      occupied.push(point);
      const target = point === origin ? original[i] : map.containerPointToLatLng(point);
      if (point !== origin) {
        L.polyline([original[i], target], { color: css("--text"), weight: 2, interactive: false }).addTo(leaders);
      }
      pin.setLatLng(target);
    });
  }
  map.on("moveend resize", arrangeMarkers);
  arrangeMarkers();
  mobile.addEventListener("change", () => {
    if (document.getElementById("map").clientWidth) {
      map.invalidateSize({animate: false});
      fit();
    }
  });
  document.addEventListener("viewchange", e => {
    if (e.detail === "map") map.invalidateSize({animate: false});
  });
  document.addEventListener("cancelpreview", () => {
    previewPins.clearLayers();
    Object.keys(picked).forEach(k => delete picked[k]);
    fit();
  });
  function select(i, fromCard) {
    cards.forEach((c, k) => {
      c.classList.toggle("active", k === i);
      c.setAttribute("aria-current", String(k === i));
      markers[k].getElement()?.firstElementChild?.classList.toggle("active", k === i);
    });
    if (fromCard) {
      if (mobile.matches) {
        document.querySelector('.views [data-view="map"]').click();
        document.querySelector(".views").scrollIntoView({ block: "start" });
      }
      map.setView(positions[i], Math.max(map.getZoom(), 9), { animate: false });
      markers[i].openPopup();
      if (mobile.matches) markers[i].getElement().focus({preventScroll: true});
    } else if (!mobile.matches) {
      cards[i].scrollIntoView({ block: "nearest" });
    }
  }
  cards.forEach((c, i) => {
    c.addEventListener("click", () => select(i, true));
    c.addEventListener("mouseenter", () => markers[i].getElement()?.firstElementChild?.classList.add("active"));
    c.addEventListener("mouseleave", () => !c.classList.contains("active") && markers[i].getElement()?.firstElementChild?.classList.remove("active"));
  });

  const Legend = L.Control.extend({
    onAdd() {
      const d = L.DomUtil.create("div", "legend");
      if (progress) {
        d.innerHTML = '<span><i class="route-key"></i>Reachable</span><span><i class="route-key remaining"></i>Remaining</span>';
        return d;
      }
      d.innerHTML = `<span><i style="background:${css("--start")}"></i>Start</span>` +
        `<span><i style="background:${css("--stop")}"></i>Fuel stop</span>` +
        `<span><i style="background:${css("--finish")};border-radius:3px"></i>Finish</span>`;
      return d;
    },
  });
  let legend = new Legend({ position: "bottomleft" }).addTo(map);

  // One click (or the "0" key) back to the whole route after zooming in on a stop.
  function showWholeRoute() {
    map.closePopup();
    cards.forEach(c => { c.classList.remove("active"); c.removeAttribute("aria-current"); });
    markers.forEach((m) => m.getElement()?.firstElementChild?.classList.remove("active"));
    fit();
  }
  const FitRoute = L.Control.extend({
    onAdd() {
      const bar = L.DomUtil.create("div", "leaflet-bar");
      const a = L.DomUtil.create("a", "fit-route", bar);
      a.href = "#";
      a.setAttribute("role", "button");
      a.title = "Show the whole route (0)";
      a.setAttribute("aria-label", "Show the whole route");
      a.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 3H5a2 2 0 0 0-2 2v3M21 8V5a2 2 0 0 0-2-2h-3M3 16v3a2 2 0 0 0 2 2h3M16 21h3a2 2 0 0 0 2-2v-3"/></svg>';
      L.DomEvent.disableClickPropagation(bar);
      L.DomEvent.on(a, "click", (e) => { L.DomEvent.preventDefault(e); showWholeRoute(); });
      return bar;
    },
  });
  new FitRoute({ position: "topleft" }).addTo(map);
  document.addEventListener("keydown", (e) => {
    if (e.key === "0" && !e.metaKey && !e.ctrlKey && !e.altKey && !e.target.closest("input, textarea, select")) showWholeRoute();
  });

  document.addEventListener("themechange", () => {
    casing.setStyle({ color: css("--route-casing") });
    line.setStyle({ color: css("--route") });
    arrangeMarkers();
    legend.remove(); legend = new Legend({ position: "bottomleft" }).addTo(map);
    for (const [m, color] of [[startMarker, css("--start")], [finishMarker, css("--finish")]]) {
      const el = m.getElement()?.firstElementChild;
      if (el) el.style.background = color;
    }
  });
})();
