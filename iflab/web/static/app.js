// Live device list, pairing, job progress polling and confirm prompts.
(function () {
  const csrf = () => (document.querySelector('meta[name="csrf"]') || {}).content || "";
  const text = (tag, s, cls) => { const n = document.createElement(tag); n.textContent = s == null ? "" : s; if (cls) n.className = cls; return n; };

  // The 3D views load later than this script: keep the latest state and repeat it when they are ready
  const latest = {};
  const tell = (name, detail) => { latest[name] = detail; document.dispatchEvent(new CustomEvent("iflab:" + name, { detail })); };
  document.addEventListener("iflab:scenes", () => Object.keys(latest).forEach((k) => tell(k, latest[k])));

  // ---------------- devices ----------------
  function deviceCard(d) {
    const card = document.createElement("div");
    card.className = "card device";
    card.appendChild(text("div", "", "phone"));
    const body = document.createElement("div");
    body.style.flex = "1";
    card.appendChild(body);
    if (d.error && !d.udid) {
      body.appendChild(text("div", d.error, "alert err"));
      return card;
    }
    const title = text("h2", d.name || "iOS device");
    body.appendChild(title);
    body.appendChild(text("div", "UDID " + d.udid, "muted small mono"));
    if (!d.paired) {
      body.appendChild(text("div", "Not trusted yet. Unlock the phone, then click Pair and tap 'Trust' on the phone and enter its passcode.", "alert warn"));
      const b = text("button", "Pair / Trust this computer", "btn primary");
      b.onclick = async () => {
        b.disabled = true; b.textContent = "Waiting for 'Trust' on the phone…";
        const r = await fetch(`/api/devices/${encodeURIComponent(d.udid)}/pair`, { method: "POST", headers: { "X-CSRF-Token": csrf() } });
        const j = await r.json();
        b.textContent = j.ok ? "Paired ✓" : "Retry pairing";
        b.disabled = false;
        body.appendChild(text("div", j.message, j.ok ? "alert ok" : "alert err"));
        refreshDevices();
      };
      body.appendChild(b);
      return card;
    }
    const t = document.createElement("table");
    t.className = "kv";
    const rows = [
      ["Model", `${d.model || ""} (${d.product_type || ""}, ${d.model_number || ""})`],
      ["iOS", `${d.ios || ""} (${d.build || ""})`], ["Serial", d.serial], ["Time zone", d.timezone],
      ["Storage", d.capacity_gb ? `${d.free_gb} GB free of ${d.capacity_gb} GB` : ""],
      ["Battery", d.battery != null ? `${d.battery}%${d.charging ? " (charging)" : ""}` : ""],
      ["Backup encryption", d.encrypted_backup ? "ON (good - full data)" : "OFF - will be enabled during acquisition"],
    ];
    rows.forEach(([k, v]) => { if (!v) return; const tr = document.createElement("tr"); tr.appendChild(text("td", k)); tr.appendChild(text("td", v)); t.appendChild(tr); });
    body.appendChild(t);
    if (d.error) body.appendChild(text("div", d.error, "alert err"));
    const row = document.createElement("div");
    row.className = "row";
    row.style.marginTop = "12px";
    const a = text("a", "Start acquisition →", "btn primary");
    a.href = "/acquire?udid=" + encodeURIComponent(d.udid);
    row.appendChild(a);
    body.appendChild(row);
    return card;
  }

  // New acquisition: adapt the form to the selected phone
  let phones = [], asked = "";
  async function phoneChosen() {
    const d = phones.find((p) => p.udid === document.getElementById("udid-select").value);
    const name = document.getElementById("f-name"), isNew = !!d && d.encrypted_backup === false;
    if (!d) return;
    if (!name.value || name.dataset.auto === name.value) name.value = name.dataset.auto = `${d.name || "iPhone"}, ${new Date().toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" })}`.slice(0, 80);
    document.getElementById("pw2-wrap").hidden = !isNew;
    document.getElementById("f-pw2").required = isNew;
    document.getElementById("pw-hint").textContent = isNew
      ? "Encrypted backups are off on this phone. Choose a new password to turn them on, and store it safely: Apple can't recover it."
      : "The password already set for this phone's encrypted backups. It is never saved.";
    if (asked === d.udid) return;
    asked = d.udid;
    const prev = await (await fetch(`/api/devices/${encodeURIComponent(d.udid)}/previous`)).json();
    document.getElementById("incr-wrap").hidden = !prev.case;
    if (prev.case) document.getElementById("incr-name").textContent = `${prev.case} (${prev.created})`;
  }
  const phoneSelect = document.getElementById("udid-select");
  if (phoneSelect) phoneSelect.addEventListener("change", phoneChosen);

  async function refreshDevices() {
    const box = document.getElementById("device-list");
    if (!box) return;
    try {
      const r = await fetch("/api/devices");
      const list = await r.json();
      const status = document.getElementById("device-status");
      if (status) status.textContent = list.length ? `${list.length} device(s) connected` : "No device connected - plug in the iPhone with a USB cable and unlock it.";
      const sig = JSON.stringify(list);
      if (box.dataset.sig === sig) return;
      box.dataset.sig = sig;
      box.textContent = "";
      list.forEach((d) => box.appendChild(deviceCard(d)));
      const sel = document.getElementById("udid-select");
      if (sel) {
        const cur = sel.value || sel.dataset.selected;
        sel.textContent = "";
        sel.appendChild(new Option(list.length ? "Select a device" : "No device connected", ""));
        list.filter((d) => d.udid && d.paired).forEach((d) => sel.appendChild(new Option(`${d.name} - iOS ${d.ios} (${d.udid})`, d.udid)));
        const ready = list.filter((d) => d.udid && d.paired);
        if (cur) sel.value = cur;
        if (!sel.value && ready.length === 1) sel.value = ready[0].udid;      // only one phone: nothing to choose
        phones = ready; phoneChosen();
      }
    } catch (e) { /* server restarting */ }
  }
  if (document.getElementById("device-list")) { refreshDevices(); setInterval(refreshDevices, 3000); }
  const hero = document.getElementById("hero-title");
  if (hero) {
    const sub = document.getElementById("hero-sub"), facts = document.getElementById("hero-facts"), start = document.getElementById("hero-start");
    const idle = [hero.textContent, sub.innerHTML];
    const upd = async () => {
      let list;
      try { list = (await (await fetch("/api/devices")).json()).filter((d) => d.udid); } catch (e) { return; }
      const d = list[0], sig = JSON.stringify(list);
      if (hero.dataset.sig === sig) return;
      hero.dataset.sig = sig;
      tell("devices", list);
      hero.textContent = !d ? idle[0] : d.paired ? d.name || "iPhone" : "Tap Trust on the phone";
      if (!d) sub.innerHTML = idle[1];
      else sub.textContent = d.paired ? "Connected and ready." : "Unlock it, tap Trust and enter its passcode.";
      start.textContent = d && d.paired ? "Start acquisition" : "New acquisition";
      start.href = "/acquire" + (d && d.paired ? "?udid=" + encodeURIComponent(d.udid) : "");
      facts.textContent = "";
      facts.hidden = !(d && d.paired);
      if (d && d.paired) [["Model", d.model], ["iOS", d.ios], ["Used space", d.capacity_gb ? `${Math.round(d.capacity_gb - d.free_gb)} of ${Math.round(d.capacity_gb)} GB` : ""],
        ["Battery", d.battery != null ? d.battery + "%" : ""], ["Encrypted backups", d.encrypted_backup ? "On" : "Off, will be turned on"]]
        .forEach(([k, v]) => { if (v) facts.append(text("dt", k), text("dd", v)); });
    };
    upd(); setInterval(upd, 4000);
  }

  // ---------------- jobs ----------------
  const jobBox = document.getElementById("job");
  if (jobBox) {
    const id = jobBox.dataset.id;
    const logEl = document.getElementById("job-log");
    let follow = true;
    logEl.addEventListener("scroll", () => { follow = logEl.scrollTop + logEl.clientHeight >= logEl.scrollHeight - 30; });
    async function poll() {
      const r = await fetch(`/api/jobs/${id}`);
      if (!r.ok) return;
      const j = await r.json();
      tell("job", j);
      const show = (el, on) => { el.hidden = !on; };
      const badge = document.getElementById("job-state"), fin = ["done", "failed", "cancelled"].includes(j.state);
      badge.textContent = { queued: "Waiting", running: "Running", done: "Done", failed: "Failed", cancelled: "Stopped" }[j.state];
      badge.className = "badge st-" + j.state;
      const time = (s) => s == null ? "" : s >= 60 ? `${Math.floor(s / 60)}m ${Math.round(s % 60)}s` : `${Math.round(s)}s`;
      document.getElementById("job-elapsed").textContent = time(j.elapsed);
      const ul = document.getElementById("job-steps");
      ul.textContent = "";
      const word = { done: "Done", running: "Running", pending: "Waiting", skipped: "Skipped", failed: "Failed" };
      j.steps.forEach((s) => {
        const li = document.createElement("li");
        li.className = s.status;
        li.appendChild(text("span", word[s.status] || s.status, "badge st-" + s.status));
        const n = text("span", s.name, "n");
        if (s.detail) n.appendChild(text("small", s.detail));
        if (s.status === "running" && s.progress) { const p = text("div", "", "progress"), b = document.createElement("div"); b.style.width = s.progress + "%"; p.appendChild(b); n.appendChild(p); }
        li.append(n, text("span", s.status === "skipped" ? "" : time(s.seconds), "t"));
        ul.appendChild(li);
      });
      const pct = j.state === "done" ? 100 : j.overall, active = j.steps.filter((s) => s.status === "running").map((s) => s.name);
      document.getElementById("job-bar").style.width = pct + "%";
      document.getElementById("job-progress").setAttribute("aria-valuenow", Math.round(pct));
      const now = document.getElementById("job-current");
      const msg = fin ? { done: "Finished. The case is ready.", failed: "The job stopped before it finished.", cancelled: "You stopped this job." }[j.state] : active.join(" + ") || "Starting…";
      if (now.textContent !== msg) now.textContent = msg;
      // instructions for the person holding the phone are marked >>> in the log
      const asks = j.log.filter((l) => l.includes(">>>")), prompt = document.getElementById("job-prompt");
      const need = active.some((a) => /backup$|encryption|Sysdiagnose/i.test(a) && a !== "Decrypt backup");
      show(prompt, !fin && need && asks.length);
      if (asks.length) prompt.textContent = asks[asks.length - 1].replace(/^[\d:]+ >>>\s*|\s*<<<$/g, "");
      if (document.getElementById("job-log-box").open || j.state === "failed") {
        logEl.textContent = j.log.join("\n");
        if (follow) logEl.scrollTop = logEl.scrollHeight;
      }
      const err = document.getElementById("job-error");
      err.textContent = j.error || "";
      show(err, !!j.error);
      show(document.getElementById("job-cancel"), !fin);
      show(document.getElementById("job-open"), j.state === "done" || j.result_ready);
      if (!fin) setTimeout(poll, 1000);
    }
    document.getElementById("job-log-box").addEventListener("toggle", async () => {
      const j = latest.job; if (j) { logEl.textContent = j.log.join("\n"); logEl.scrollTop = logEl.scrollHeight; }
    });
    poll();
  }

  // ---------------- go to… (Cmd/Ctrl+K) ----------------
  const pal = document.getElementById("palette");
  if (pal && pal.showModal) {
    const q = document.getElementById("palette-q"), ul = document.getElementById("palette-list");
    const pages = [...document.querySelectorAll("#sidebar .nav-list a, #sidebar .sidebar-foot a")].map((a) => {
      const g = a.closest("details"); return { name: a.textContent.trim(), href: a.href, group: g ? g.dataset.group : "" }; });
    const searchForm = document.querySelector(".appbar-search");
    let hits = [], at = 0;
    const paint = () => {
      const s = q.value.trim().toLowerCase();
      hits = pages.filter((p) => !s || (p.name + " " + p.group).toLowerCase().includes(s));
      if (s && searchForm) hits.push({ name: `Search this case for “${q.value.trim()}”`, href: searchForm.action + "?q=" + encodeURIComponent(q.value.trim()), group: "" });
      at = Math.min(at, Math.max(0, hits.length - 1));
      ul.textContent = "";
      hits.forEach((p, i) => {
        const li = text("li", p.name); li.id = "pal-" + i; li.setAttribute("role", "option"); li.setAttribute("aria-selected", i === at ? "true" : "false");
        li.appendChild(text("span", p.group)); li.addEventListener("click", () => { location.href = p.href; }); ul.appendChild(li);
      });
      if (hits.length) q.setAttribute("aria-activedescendant", "pal-" + at); else { q.removeAttribute("aria-activedescendant"); ul.appendChild(text("li", "No page with that name")); }
      const sel = ul.children[at]; if (sel) sel.scrollIntoView({ block: "nearest" });
    };
    const open = () => { if (dlgOpen()) return; q.value = ""; at = 0; paint(); pal.showModal(); q.focus(); };
    const dlgOpen = () => document.querySelector("dialog[open]");
    q.addEventListener("input", () => { at = 0; paint(); });
    q.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); if (hits.length) at = (at + (e.key === "ArrowDown" ? 1 : -1) + hits.length) % hits.length; paint(); }
      else if (e.key === "Enter" && hits[at]) { e.preventDefault(); location.href = hits[at].href; }
    });
    pal.addEventListener("click", (e) => { if (e.target === pal) pal.close(); });
    document.addEventListener("keydown", (e) => { if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); pal.open ? pal.close() : open(); } });
    document.getElementById("palette-btn").addEventListener("click", open);
  }

  // ---------------- file and folder pickers (Mac app only) ----------------
  const native = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.iflabPick;
  if (native) document.querySelectorAll("[data-pick]").forEach((b) => {
    b.hidden = false;
    b.addEventListener("click", async () => { const p = await native.postMessage(b.dataset.pick); if (p) document.querySelector(b.dataset.pickInto).value = p; });
  });

  // ---------------- misc ----------------
  // Confirmation dialog for destructive forms:
  //   data-confirm="question"  data-confirm-title  data-confirm-button  data-confirm-word="text the user must type"
  const dlg = document.getElementById("confirm-dialog");
  const dlgForm = document.getElementById("confirm-form");
  const okBtn = document.getElementById("confirm-ok");
  const inp = document.getElementById("confirm-input");
  const hint = document.getElementById("confirm-hint");
  let pending = null;          // { form, word, trigger }

  const wordOk = () => !pending || !pending.word || inp.value.trim() === pending.word;
  const syncOk = () => {
    const ok = wordOk();
    okBtn.setAttribute("aria-disabled", ok ? "false" : "true");
    okBtn.classList.toggle("is-disabled", !ok);
    if (pending && pending.word) hint.textContent = ok ? "Confirmed - press Enter or the button to delete." : "";
  };
  if (dlg && dlgForm) {
    inp.addEventListener("input", syncOk);
    inp.addEventListener("keydown", (e) => {        // Enter in the field = press the destructive button
      if (e.key !== "Enter") return;
      e.preventDefault();
      if (wordOk()) dlg.close("ok");
      else hint.textContent = `Type ${pending.word} exactly to enable deletion.`;
    });
    // Enter in the text field submits the dialog form with the first button (the destructive one),
    // so block it - and clicks on the "disabled" button - until the word matches.
    dlgForm.addEventListener("submit", (e) => {
      const btn = e.submitter;
      if ((!btn || btn === okBtn) && !wordOk()) {
        e.preventDefault();
        hint.textContent = `Type ${pending.word} exactly to enable deletion.`;
        inp.focus();
      }
    });
    dlg.addEventListener("close", () => {
      const p = pending;
      pending = null;
      if (!p) return;
      if (dlg.returnValue === "ok" && (!p.word || inp.value.trim() === p.word)) {
        const hidden = p.form.querySelector('input[name="confirm"]');
        if (hidden && p.word) hidden.value = p.word;
        p.form.dataset.confirmed = "1";
        p.form.requestSubmit ? p.form.requestSubmit() : p.form.submit();
      } else if (p.trigger && p.trigger.focus) {
        p.trigger.focus();            // give focus back to the button that opened the dialog
      }
    });
  }
  // buttons marked aria-disabled (e.g. a job is running) stay focusable and explain themselves, but don't submit
  document.addEventListener("submit", (e) => {
    if (e.submitter && e.submitter.getAttribute("aria-disabled") === "true" && e.submitter !== okBtn) {
      e.preventDefault();
      e.stopImmediatePropagation();
    }
  }, true);
  document.querySelectorAll("form[data-confirm]").forEach((f) =>
    f.addEventListener("submit", (e) => {
      if (f.dataset.confirmed === "1") return;
      if (!dlg || !dlg.showModal) {           // very old browsers: plain prompt/confirm, still sends the word
        const w = f.dataset.confirmWord;
        const ok = w ? window.prompt(`${f.dataset.confirm}\n\nType ${w} to confirm:`) === w : confirm(f.dataset.confirm);
        const h = f.querySelector('input[name="confirm"]');
        if (ok && h && w) h.value = w;
        if (!ok) e.preventDefault();
        return;
      }
      e.preventDefault();
      const word = f.dataset.confirmWord || "";
      pending = { form: f, word, trigger: e.submitter || f.querySelector("button") };
      document.getElementById("confirm-title").textContent = f.dataset.confirmTitle || "Are you sure?";
      document.getElementById("confirm-text").textContent = f.dataset.confirm;
      okBtn.textContent = f.dataset.confirmButton || "Delete";
      document.getElementById("confirm-type-wrap").hidden = !word;
      document.getElementById("confirm-word").textContent = word;
      inp.value = "";
      hint.textContent = "";
      dlg.returnValue = "";
      syncOk();
      dlg.showModal();
      (word ? inp : document.getElementById("confirm-cancel")).focus();
    }));
  // A page restored from the back/forward cache must ask again
  window.addEventListener("pageshow", (e) => {
    if (!e.persisted) return;
    document.querySelectorAll("form[data-confirm]").forEach((f) => {
      delete f.dataset.confirmed;
      const h = f.querySelector('input[name="confirm"]');
      if (h) h.value = "";
    });
  });

  // Mobile / narrow-window navigation: the sidebar becomes an off-canvas panel
  const menuBtn = document.getElementById("menu-btn"), sidebar = document.getElementById("sidebar"), scrim = document.getElementById("nav-scrim");
  const mainCol = document.querySelector(".main-col");
  const setNav = (open, refocus = true) => {
    document.body.classList.toggle("nav-open", open);
    menuBtn.setAttribute("aria-expanded", open ? "true" : "false");
    scrim.hidden = !open;
    if (mainCol) mainCol.inert = open;              // keep keyboard focus inside the open menu
    if (!refocus) return;
    if (open) { const a = sidebar.querySelector("a.active") || sidebar.querySelector("a"); if (a) a.focus(); } else menuBtn.focus();
  };
  if (menuBtn && sidebar && scrim) {
    menuBtn.addEventListener("click", () => setNav(!document.body.classList.contains("nav-open")));
    scrim.addEventListener("click", () => setNav(false));
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && document.body.classList.contains("nav-open")) setNav(false); });
    const closeBtn = document.getElementById("nav-close");
    if (closeBtn) closeBtn.addEventListener("click", () => setNav(false));
    // widening the window past the breakpoint must not leave the overlay blocking the page
    window.matchMedia("(max-width: 900px)").addEventListener("change", (e) => {
      if (!e.matches && document.body.classList.contains("nav-open")) setNav(false, false);
    });
  }

  // "/" focuses the case search (or the case filter on the dashboard). Can be switched off (WCAG 2.1.4).
  const gs = document.getElementById("art-q") || document.getElementById("global-search") || document.querySelector("input[data-filter]");
  const slashOff = () => localStorage.getItem("iflab-slash") === "off";
  document.addEventListener("keydown", (e) => {
    const el = document.activeElement;
    if (e.key !== "/" || e.ctrlKey || e.metaKey || e.altKey || !gs || slashOff()) return;
    if (/^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) || el.isContentEditable || (dlg && dlg.open)) return;
    e.preventDefault(); gs.focus(); gs.select();
  });
  const slashToggle = document.getElementById("slash-toggle");
  if (slashToggle) {
    const paint = () => {
      slashToggle.textContent = slashOff() ? "Turn on the / search shortcut" : "Turn off the / search shortcut";
      if (gs) { if (slashOff()) gs.removeAttribute("aria-keyshortcuts"); else gs.setAttribute("aria-keyshortcuts", "/"); }
    };
    paint();
    slashToggle.addEventListener("click", () => { localStorage.setItem("iflab-slash", slashOff() ? "on" : "off"); paint(); });
  }

  // Light / dark theme switch (light is the default)
  const themeBtn = document.getElementById("theme-toggle");
  if (themeBtn) {
    const isDark = () => document.documentElement.dataset.theme === "dark";
    const paintTheme = () => { themeBtn.textContent = isDark() ? "Dark mode: on" : "Dark mode: off"; themeBtn.setAttribute("aria-pressed", isDark() ? "true" : "false"); };
    paintTheme();
    themeBtn.addEventListener("click", () => {
      if (isDark()) { delete document.documentElement.dataset.theme; localStorage.setItem("iflab-theme", "light"); }
      else { document.documentElement.dataset.theme = "dark"; localStorage.setItem("iflab-theme", "dark"); }
      paintTheme();
    });
  }

  // Sidebar groups are closed by default (the current page's group is open); remember the ones you open
  document.querySelectorAll("details.nav-group").forEach((d) => {
    const k = "iflab-group-" + d.dataset.group;
    if (localStorage.getItem(k) === "1") d.open = true;
    d.querySelector("summary").addEventListener("click", () => localStorage.setItem(k, d.open ? "0" : "1"));
  });

  // Client-side filter for tables: <input data-filter="#table-id" data-filter-status="#status-id">
  document.querySelectorAll("input[data-filter]").forEach((inp2) => inp2.addEventListener("input", () => {
    const q = inp2.value.trim().toLowerCase();
    const rows = document.querySelectorAll(inp2.dataset.filter + " tbody tr");
    let shown = 0;
    rows.forEach((tr) => { tr.hidden = !!q && !tr.textContent.toLowerCase().includes(q); if (!tr.hidden) shown++; });
    const st = inp2.dataset.filterStatus && document.querySelector(inp2.dataset.filterStatus);
    if (st) st.textContent = q ? `${shown} of ${rows.length} shown` : "";
  }));

  // Cards filter (All artifacts)
  document.querySelectorAll("input[data-filter-cards]").forEach((box) => box.addEventListener("input", () => {
    const q = box.value.trim().toLowerCase(); let n = 0;
    document.querySelectorAll(box.dataset.filterCards).forEach((c) => { c.hidden = !!q && !c.textContent.toLowerCase().includes(q); if (!c.hidden) n++; });
    document.querySelectorAll(".art-group").forEach((g) => { g.hidden = !g.querySelector(".art:not([hidden])"); });
    document.querySelector(box.dataset.filterStatus).textContent = q ? `${n} found` : "";
  }));

  // Click (or Enter on) a table row to read the whole record
  const rowDlg = document.getElementById("row-dialog");
  if (rowDlg && rowDlg.showModal) document.querySelectorAll("table.rows tbody tr").forEach((tr) => {
    if (!tr.querySelector("td[data-label]")) return;
    tr.tabIndex = 0;
    const open = () => {
      const dl = document.getElementById("row-body"); dl.textContent = "";
      tr.querySelectorAll("td[data-label]").forEach((td) => { const v = td.innerText.trim() || td.textContent.trim(); if (v) dl.append(text("dt", td.dataset.label), text("dd", td.textContent.trim())); });
      rowDlg.showModal();
    };
    tr.addEventListener("click", (e) => { if (!e.target.closest("a, button, form") && !String(getSelection())) open(); });
    tr.addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target === tr) open(); });
  });
  if (rowDlg) rowDlg.addEventListener("click", (e) => { if (e.target === rowDlg) rowDlg.close(); });

  // Keychain secrets: a real button toggles a hidden value (keyboard + screen-reader friendly)
  document.querySelectorAll("button.secret-toggle").forEach((b) => b.addEventListener("click", () => {
    const v = document.getElementById(b.getAttribute("aria-controls"));
    const show = b.getAttribute("aria-expanded") !== "true";
    v.hidden = !show;
    b.setAttribute("aria-expanded", show ? "true" : "false");
    b.firstChild.textContent = show ? "Hide" : "Show";       // the hidden " secret for …" span stays
  }));
  document.querySelectorAll("select[data-autosubmit]").forEach((s) => s.addEventListener("change", () => s.form.submit()));
  const pw = document.getElementById("show-pw");
  if (pw) pw.addEventListener("change", () => document.querySelectorAll("input.pw").forEach((i) => (i.type = pw.checked ? "text" : "password")));
})();
