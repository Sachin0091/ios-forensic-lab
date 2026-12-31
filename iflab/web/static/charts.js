// Minimal dependency-free SVG bar charts with per-bar hover/focus tooltips.
// Usage: <div class="chart" data-chart='{"type":"bar"|"hbar","labels":[],"values":[],"unit":"min"}'></div>
(function () {
  const NS = "http://www.w3.org/2000/svg";
  const el = (tag, attrs, parent) => {
    const n = document.createElementNS(NS, tag);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(n);
    return n;
  };
  const fmt = (v) => (Math.abs(v) >= 1000 ? Math.round(v).toLocaleString() : (+v.toFixed(1)).toString());

  function niceMax(v) {
    if (v <= 0) return 1;
    const p = Math.pow(10, Math.floor(Math.log10(v)));
    for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
    return 10 * p;
  }

  function tooltip(root) {
    const t = document.createElement("div");
    t.className = "tip";
    root.appendChild(t);
    return {
      show(evt, value, unit, label) {
        t.textContent = "";
        const s = document.createElement("strong");
        s.textContent = fmt(value) + (unit ? " " + unit : "");
        t.appendChild(s);
        t.appendChild(document.createTextNode(label));
        t.style.display = "block";
        const r = root.getBoundingClientRect();
        const x = (evt.clientX || r.left + r.width / 2) - r.left;
        const y = (evt.clientY || r.top + 20) - r.top;
        t.style.left = Math.min(Math.max(0, x + 12), r.width - t.offsetWidth) + "px";
        t.style.top = Math.max(0, y - 44) + "px";
      },
      hide() { t.style.display = "none"; },
    };
  }

  // Text alternative: one sentence for the SVG, plus a "Show data" table under every chart (WCAG 1.1.1)
  function summary(d) {
    const vals = d.values, n = vals.length, total = vals.reduce((a, b) => a + (+b || 0), 0);
    const maxI = vals.indexOf(Math.max(...vals));
    const unit = d.unit ? " " + d.unit : "";
    return `${d.type === "hbar" ? "Bar chart" : "Column chart"} of ${n} values${d.labels.length ? `, ${d.labels[0]} to ${d.labels[n - 1]}` : ""}. ` +
      `Highest: ${d.labels[maxI]} with ${fmt(vals[maxI])}${unit}. Total ${fmt(total)}${unit}.`;
  }
  function dataTable(root, d) {
    const det = document.createElement("details");
    det.className = "chart-data";
    const sum = document.createElement("summary");
    sum.textContent = "Show data";
    det.appendChild(sum);
    const wrap = document.createElement("div");
    wrap.className = "table-wrap";
    wrap.style.maxHeight = "240px";
    const tb = document.createElement("table");
    const head = tb.createTHead().insertRow();
    for (const h of ["Label", d.unit || "Value"]) { const th = document.createElement("th"); th.scope = "col"; th.textContent = h; head.appendChild(th); }
    const body = tb.createTBody();
    d.values.forEach((v, i) => { const r = body.insertRow(); r.insertCell().textContent = d.labels[i]; const c = r.insertCell(); c.className = "num"; c.textContent = fmt(v); });
    wrap.appendChild(tb);
    det.appendChild(wrap);
    root.appendChild(det);
  }

  function vbar(root, d) {
    const W = Math.max(root.clientWidth, 280), H = d.height || 190;
    const m = { l: 44, r: 8, t: 10, b: 26 };
    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": summary(d) }, root);
    const max = niceMax(Math.max(...d.values, 0));
    const pw = W - m.l - m.r, ph = H - m.t - m.b;
    const g = el("g", { class: "grid" }, svg), ax = el("g", { class: "axis" }, svg);
    for (let i = 0; i <= 4; i++) {
      const y = m.t + ph - (ph * i) / 4;
      el("line", { x1: m.l, x2: W - m.r, y1: y, y2: y }, g);
      el("text", { x: m.l - 6, y: y + 3, "text-anchor": "end" }, ax).textContent = fmt((max * i) / 4);
    }
    const n = d.values.length, step = pw / Math.max(n, 1);
    const bw = Math.max(2, Math.min(28, step - 2));
    const every = Math.ceil(n / Math.max(1, Math.floor(pw / 46)));
    const tip = tooltip(root);
    d.values.forEach((v, i) => {
      const h = (ph * v) / max, x = m.l + i * step + (step - bw) / 2, y = m.t + ph - h;
      const r = Math.min(4, bw / 2, h);
      // rounded top, square base anchored to the baseline
      const p = h <= 0 ? "" : `M${x},${y + h} V${y + r} Q${x},${y} ${x + r},${y} H${x + bw - r} Q${x + bw},${y} ${x + bw},${y + r} V${y + h} Z`;
      const bar = el("path", { d: p || `M${x},${m.t + ph} h${bw} v0 h-${bw}Z`, class: "bar" }, svg);
      // a taller invisible hit target so small bars are easy to hover
      const hit = el("rect", { x: m.l + i * step, y: m.t, width: step, height: ph, fill: "transparent" }, svg);
      const label = d.labels[i];
      for (const t of [bar, hit]) {
        t.addEventListener("pointermove", (e) => tip.show(e, v, d.unit, label));
        t.addEventListener("pointerleave", () => tip.hide());
        t.addEventListener("focus", (e) => tip.show(e, v, d.unit, label));
        t.addEventListener("blur", () => tip.hide());
      }
      if (i % every === 0) {
        el("text", { x: x + bw / 2, y: H - 8, "text-anchor": "middle" }, ax).textContent = label;
      }
    });
  }

  function hbar(root, d) {
    const n = d.values.length, rowH = 24;
    const W = Math.max(root.clientWidth, 300), H = n * rowH + 6;
    const lw = Math.min(220, W * 0.42), vw = 70;
    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": summary(d) }, root);
    const max = Math.max(...d.values, 1);
    const tip = tooltip(root);
    d.values.forEach((v, i) => {
      const y = i * rowH + 4, w = Math.max(0, ((W - lw - vw) * v) / max);
      let label = String(d.labels[i]);
      const lt = el("text", { x: lw - 8, y: y + 13, "text-anchor": "end", class: "lbl" }, svg);
      lt.textContent = label.length > 32 ? label.slice(0, 31) + "…" : label;
      const r = Math.min(4, w / 2);
      const bh = 14;
      const p = w <= 0 ? "" : `M${lw},${y} H${lw + w - r} Q${lw + w},${y} ${lw + w},${y + r} V${y + bh - r} Q${lw + w},${y + bh} ${lw + w - r},${y + bh} H${lw} Z`;
      if (p) {
        const bar = el("path", { d: p, class: "bar" }, svg);
        bar.addEventListener("pointermove", (e) => tip.show(e, v, d.unit, label));
        bar.addEventListener("pointerleave", () => tip.hide());
        bar.addEventListener("focus", (e) => tip.show(e, v, d.unit, label));
        bar.addEventListener("blur", () => tip.hide());
      }
      el("text", { x: lw + w + 6, y: y + 12, class: "val" }, svg).textContent = fmt(v);
    });
  }

  function render() {
    document.querySelectorAll(".chart[data-chart]").forEach((root) => {
      root.querySelectorAll("svg,.tip,.chart-data").forEach((n) => n.remove());
      const d = JSON.parse(root.dataset.chart);
      if (!d.values || !d.values.length) {
        root.textContent = "No data";
        root.classList.add("muted");
        return;
      }
      (d.type === "hbar" ? hbar : vbar)(root, d);
      dataTable(root, d);
    });
  }
  window.addEventListener("DOMContentLoaded", render);
  let t;
  let lastW = window.innerWidth;
  window.addEventListener("resize", () => {          // re-render on width changes only (keeps open "Show data" panels)
    if (window.innerWidth === lastW) return;
    lastW = window.innerWidth;
    clearTimeout(t); t = setTimeout(render, 150);
  });
})();
