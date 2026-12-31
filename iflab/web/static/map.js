// Dependency-free slippy map: Web-Mercator tiles + SVG route overlay.
// Pan (drag), zoom (wheel / double-click / buttons), fit, hover readout, route focus.
// <div class="map" data-src="/case/<id>/api/routes" data-focus="routeId"></div>
(function () {
  const TILE = 256, MINZ = 2, MAXZ = 19;
  const BASEMAPS = {
    osm: { name: "OpenStreetMap", url: "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
           attr: "© OpenStreetMap contributors" },
    carto: { name: "CARTO light", url: "https://basemaps.cartocdn.com/light_all/{z}/{x}/{y}.png",
             attr: "© OpenStreetMap contributors © CARTO" },
    cartodark: { name: "CARTO dark", url: "https://basemaps.cartocdn.com/dark_all/{z}/{x}/{y}.png",
                 attr: "© OpenStreetMap contributors © CARTO" },
    none: { name: "None (offline)", url: "", attr: "No basemap - nothing leaves this computer" },
  };
  const NS = "http://www.w3.org/2000/svg";

  // --- projection (world pixels at zoom z)
  const project = (lat, lon, z) => {
    const s = TILE * Math.pow(2, z), r = (Math.max(-85.05, Math.min(85.05, lat)) * Math.PI) / 180;
    return [((lon + 180) / 360) * s, ((1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2) * s];
  };
  const unproject = (x, y, z) => {
    const s = TILE * Math.pow(2, z), n = Math.PI - (2 * Math.PI * y) / s;
    return [(180 / Math.PI) * Math.atan(Math.sinh(n)), (x / s) * 360 - 180];
  };
  const el = (tag, cls, parent) => { const n = document.createElement(tag); if (cls) n.className = cls; if (parent) parent.appendChild(n); return n; };
  const sv = (tag, attrs, parent) => { const n = document.createElementNS(NS, tag); for (const k in attrs) n.setAttribute(k, attrs[k]); if (parent) parent.appendChild(n); return n; };

  function MapView(root, data) {
    const st = { z: 3, cx: 0, cy: 0, hidden: new Set(), focus: null, showPhotos: true,
                 base: localStorage.getItem("iflab-basemap") || "osm" };
    root.textContent = "";
    const tiles = el("div", "map-tiles", root);
    const svg = sv("svg", { class: "map-svg" }, root);
    const tip = el("div", "tip", root);
    const attr = el("div", "map-attr", root);
    const ctrls = el("div", "map-ctrl", root);
    const btn = (label, title, fn) => { const b = el("button", "btn sm", ctrls); b.type = "button"; b.textContent = label; b.title = title; b.onclick = fn; return b; };
    btn("+", "Zoom in", () => zoomAt(root.clientWidth / 2, root.clientHeight / 2, 1));
    btn("−", "Zoom out", () => zoomAt(root.clientWidth / 2, root.clientHeight / 2, -1));
    btn("⤢", "Fit all visible routes", () => fit());
    const sel = el("select", "", ctrls);
    sel.title = "Basemap";
    for (const k in BASEMAPS) sel.appendChild(new Option(BASEMAPS[k].name, k, false, k === st.base));
    sel.onchange = () => { st.base = sel.value; localStorage.setItem("iflab-basemap", st.base); tiles.textContent = ""; render(); };
    const photos = (data.photos || []).map((p) => ({ id: p[0], lat: p[1], lon: p[2], t: p[3], m: p[4], thumb: p[5], href: p[6] }));
    if (photos.length) {
      const lab = el("label", "map-chk", ctrls), cb = el("input", "", lab);
      cb.type = "checkbox"; cb.checked = true;
      lab.appendChild(document.createTextNode(` Photos (${photos.length})`));
      cb.onchange = () => { st.showPhotos = cb.checked; render(); };
    }

    const routes = data.routes.map((r) => ({ ...r, pts: r.points.map((p) => ({ lat: p[0], lon: p[1], t: p[2], v: p[3], a: p[4] })) }));

    function bounds(list, withPhotos) {
      let b = null;
      const add = (p) => {
        if (!b) b = [p.lat, p.lon, p.lat, p.lon];
        b = [Math.min(b[0], p.lat), Math.min(b[1], p.lon), Math.max(b[2], p.lat), Math.max(b[3], p.lon)];
      };
      list.forEach((r) => r.pts.forEach(add));
      if (withPhotos && st.showPhotos) photos.forEach(add);
      return b;
    }
    function fit(list) {
      const all = !list;
      list = list || routes.filter((r) => !st.hidden.has(r.id));
      const b = bounds(list, all);
      if (!b) return render();
      const W = root.clientWidth, H = root.clientHeight;
      let z = MAXZ;
      for (; z > MINZ; z--) {
        const [x1, y1] = project(b[2], b[1], z), [x2, y2] = project(b[0], b[3], z);
        if (x2 - x1 < W - 60 && y2 - y1 < H - 60) break;
      }
      st.z = Math.min(z, 17);
      const [x1, y1] = project(b[2], b[1], st.z), [x2, y2] = project(b[0], b[3], st.z);
      st.cx = (x1 + x2) / 2; st.cy = (y1 + y2) / 2;
      render();
    }
    function zoomAt(px, py, dz) {
      const nz = Math.max(MINZ, Math.min(MAXZ, st.z + dz));
      if (nz === st.z) return;
      const W = root.clientWidth, H = root.clientHeight;
      const wx = st.cx - W / 2 + px, wy = st.cy - H / 2 + py, f = Math.pow(2, nz - st.z);
      st.cx = wx * f - (px - W / 2); st.cy = wy * f - (py - H / 2); st.z = nz;
      render();
    }

    function renderTiles(W, H) {
      const bm = BASEMAPS[st.base] || BASEMAPS.osm;
      attr.textContent = bm.attr;
      root.classList.toggle("no-basemap", !bm.url);
      const want = new Set();
      if (bm.url) {
        const n = Math.pow(2, st.z), x0 = st.cx - W / 2, y0 = st.cy - H / 2;
        for (let tx = Math.floor(x0 / TILE); tx <= Math.floor((x0 + W) / TILE); tx++) {
          for (let ty = Math.max(0, Math.floor(y0 / TILE)); ty <= Math.min(n - 1, Math.floor((y0 + H) / TILE)); ty++) {
            const wx = ((tx % n) + n) % n, key = `${st.base}/${st.z}/${wx}/${ty}`;
            want.add(key);
            let img = tiles.querySelector(`img[data-k="${key}"]`);
            if (!img) {
              img = el("img", "", tiles);
              img.dataset.k = key;
              img.alt = "";
              img.draggable = false;
              img.referrerPolicy = "strict-origin";
              img.onerror = () => img.classList.add("tile-err");
              img.src = bm.url.replace("{z}", st.z).replace("{x}", wx).replace("{y}", ty);
            }
            img.style.transform = `translate(${tx * TILE - x0}px, ${ty * TILE - y0}px)`;
          }
        }
      }
      tiles.querySelectorAll("img").forEach((i) => { if (!want.has(i.dataset.k)) i.remove(); });
    }

    function render() {
      const W = root.clientWidth, H = root.clientHeight;
      renderTiles(W, H);
      svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
      svg.textContent = "";
      const ox = st.cx - W / 2, oy = st.cy - H / 2;
      const order = routes.filter((r) => !st.hidden.has(r.id)).sort((a, b) => (a.id === st.focus) - (b.id === st.focus));
      order.forEach((r) => {
        r.xy = r.pts.map((p) => { const [x, y] = project(p.lat, p.lon, st.z); return [x - ox, y - oy]; });
        const d = r.xy.map((q, i) => (i ? "L" : "M") + q[0].toFixed(1) + "," + q[1].toFixed(1)).join("");
        const focused = r.id === st.focus, dim = st.focus != null && !focused;
        sv("path", { d, class: "route-casing", "stroke-width": focused ? 7 : 5 }, svg);
        sv("path", { d, class: "route-line", style: `stroke:${r.color}`, "stroke-width": focused ? 4 : 2.5, opacity: dim ? 0.45 : 1 }, svg);
        const s = r.xy[0], e = r.xy[r.xy.length - 1];
        sv("circle", { cx: s[0], cy: s[1], r: 6, class: "route-start" }, svg);
        sv("circle", { cx: e[0], cy: e[1], r: 6, class: "route-end", style: `fill:${r.color}` }, svg);
      });
      photos.forEach((p) => {
        const [x, y] = project(p.lat, p.lon, st.z);
        p.xy = [x - ox, y - oy];
        if (st.showPhotos && p.xy[0] > -10 && p.xy[1] > -10 && p.xy[0] < W + 10 && p.xy[1] < H + 10)
          sv("circle", { cx: p.xy[0], cy: p.xy[1], r: 4.5, class: "photo-dot" + (p.m === "video" ? " video" : "") }, svg);
      });
    }
    function nearestPhoto(mx, my) {
      if (!st.showPhotos) return null;
      let best = null, bd = 100;
      photos.forEach((p) => { if (!p.xy) return; const d = (p.xy[0] - mx) ** 2 + (p.xy[1] - my) ** 2; if (d < bd) { bd = d; best = p; } });
      return best;
    }

    // --- hover readout: nearest point of any visible route within 14px
    function hover(evt) {
      const rect = root.getBoundingClientRect(), mx = evt.clientX - rect.left, my = evt.clientY - rect.top;
      let best = null, bd = 196;
      routes.forEach((r) => {
        if (st.hidden.has(r.id) || !r.xy) return;
        r.xy.forEach((q, i) => { const d = (q[0] - mx) ** 2 + (q[1] - my) ** 2; if (d < bd) { bd = d; best = [r, i]; } });
      });
      const ph = nearestPhoto(mx, my);
      root.style.cursor = ph ? "pointer" : "";
      if (ph) {
        tip.textContent = "";
        if (ph.thumb) { const im = el("img", "tip-thumb", tip); im.src = ph.thumb; im.alt = ""; }
        el("strong", "", tip).textContent = ph.m === "video" ? "Video" : ph.m === "screenshot" ? "Screenshot" : "Photo";
        tip.appendChild(document.createTextNode(`${ph.t}`));
        el("br", "", tip);
        tip.appendChild(document.createTextNode(`${ph.lat.toFixed(5)}, ${ph.lon.toFixed(5)} · click to open`));
        tip.style.display = "block";
        tip.style.left = Math.min(mx + 14, root.clientWidth - tip.offsetWidth - 4) + "px";
        tip.style.top = Math.max(4, my - tip.offsetHeight - 10) + "px";
        return;
      }
      if (!best) { tip.style.display = "none"; return; }
      const [r, i] = best, p = r.pts[i];
      tip.textContent = "";
      const s = el("strong", "", tip);
      s.textContent = `${r.label}`;
      tip.appendChild(document.createTextNode(`${p.t}`));
      el("br", "", tip);
      tip.appendChild(document.createTextNode(`${p.lat.toFixed(5)}, ${p.lon.toFixed(5)}`));
      el("br", "", tip);
      tip.appendChild(document.createTextNode(`${p.v >= 0 ? (p.v * 3.6).toFixed(1) + " km/h · " : ""}alt ${Math.round(p.a)} m`));
      tip.style.display = "block";
      tip.style.left = Math.min(mx + 14, root.clientWidth - tip.offsetWidth - 4) + "px";
      tip.style.top = Math.max(4, my - 70) + "px";
    }

    // --- pan / zoom input
    let drag = null;
    let moved = 0;
    root.addEventListener("pointerdown", (e) => { if (e.target.closest(".map-ctrl")) return; moved = 0; drag = [e.clientX, e.clientY, st.cx, st.cy]; root.setPointerCapture(e.pointerId); root.classList.add("dragging"); });
    root.addEventListener("click", (e) => {
      if (moved > 4 || e.target.closest(".map-ctrl")) return;
      const r = root.getBoundingClientRect(), ph = nearestPhoto(e.clientX - r.left, e.clientY - r.top);
      if (ph && ph.href) window.location.href = ph.href;
    });
    root.addEventListener("pointermove", (e) => {
      if (drag) { moved = Math.max(moved, Math.abs(e.clientX - drag[0]) + Math.abs(e.clientY - drag[1])); st.cx = drag[2] - (e.clientX - drag[0]); st.cy = drag[3] - (e.clientY - drag[1]); tip.style.display = "none"; render(); }
      else hover(e);
    });
    root.addEventListener("pointerup", () => { drag = null; root.classList.remove("dragging"); });
    root.addEventListener("pointerleave", () => { tip.style.display = "none"; });
    root.addEventListener("wheel", (e) => {
      e.preventDefault();
      const r = root.getBoundingClientRect();
      zoomAt(e.clientX - r.left, e.clientY - r.top, e.deltaY < 0 ? 1 : -1);
    }, { passive: false });
    root.addEventListener("dblclick", (e) => { const r = root.getBoundingClientRect(); zoomAt(e.clientX - r.left, e.clientY - r.top, 1); });
    window.addEventListener("resize", render);

    // --- public API for the route list
    return {
      focus(id) { st.focus = id; st.hidden.delete(id); fit(routes.filter((r) => r.id === id)); },
      toggle(id, on) { on ? st.hidden.delete(id) : st.hidden.add(id); if (!on && st.focus === id) st.focus = null; render(); },
      showAll() { st.focus = null; st.hidden.clear(); fit(); },
      fit,
    };
  }

  window.addEventListener("DOMContentLoaded", async () => {
    const root = document.querySelector(".map[data-src]");
    if (!root) return;
    const data = await (await fetch(root.dataset.src)).json();
    if (root.dataset.photos) data.photos = (await (await fetch(root.dataset.photos)).json()).photos;
    if (!data.routes.length && !(data.photos || []).length) { root.textContent = "No GPS routes or geotagged photos in this case."; root.classList.add("map-empty"); return; }
    const map = MapView(root, data);
    document.querySelectorAll("[data-route-focus]").forEach((a) => a.addEventListener("click", (e) => {
      e.preventDefault();
      map.focus(+a.dataset.routeFocus);
      document.querySelectorAll("tr.route-row").forEach((tr) => tr.classList.toggle("sel", tr.dataset.id === a.dataset.routeFocus));
      root.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }));
    document.querySelectorAll("input[data-route-toggle]").forEach((c) => c.addEventListener("change", () => map.toggle(+c.dataset.routeToggle, c.checked)));
    const all = document.getElementById("routes-all");
    if (all) all.addEventListener("click", () => { document.querySelectorAll("input[data-route-toggle]").forEach((c) => (c.checked = true)); document.querySelectorAll("tr.route-row").forEach((tr) => tr.classList.remove("sel")); map.showAll(); });
    const f = root.dataset.focus;
    if (f) map.focus(+f); else map.fit();
  });
})();
