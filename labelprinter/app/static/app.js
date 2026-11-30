"use strict";
(() => {
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const uid = () => Math.random().toString(36).slice(2, 9);
  const round = (v, s = 0.5) => Math.round(v / s) * s;
  const DRAFT_KEY = "labelprinter.draft.v1";

  let settings = null, fonts = [], status = { online: false };
  let st = { design: blankDesign(), copies: 1, templateId: null, templateName: "", selected: null };

  function blankDesign() { return { rotation: 0, inverse: false, border: false, border_mm: 0.5, elements: [] }; }

  // ------------------------------------------------------------------ api
  async function api(method, url, body) {
    const opt = { method, headers: {} };
    if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
    const r = await fetch(url, opt);
    if (!r.ok) {
      let msg = r.statusText;
      try { const j = await r.json(); msg = j.detail || msg; } catch (_) {}
      throw new Error(msg);
    }
    const ct = r.headers.get("content-type") || "";
    return ct.includes("json") ? r.json() : r;
  }

  let toastTimer;
  function toast(msg, bad = false) {
    const t = $("#toast");
    t.textContent = msg; t.className = "toast" + (bad ? " bad" : ""); t.hidden = false;
    clearTimeout(toastTimer); toastTimer = setTimeout(() => (t.hidden = true), bad ? 5000 : 2500);
  }

  // ------------------------------------------------------------------ geometry
  function canvasMM(rot = st.design.rotation) {
    const w = settings.label_w_mm, h = settings.label_h_mm;
    return rot === 90 || rot === 270 ? [h, w] : [w, h];
  }

  function layoutStage() {
    const [W, H] = canvasMM();
    const wrap = $(".stage-wrap");
    const avail = wrap.clientWidth - 36;
    const maxH = Math.max(180, window.innerHeight * 0.58);
    let w = avail, h = (avail * H) / W;
    if (h > maxH) { h = maxH; w = (h * W) / H; }
    const s = $("#stage");
    s.style.width = w + "px"; s.style.height = h + "px";
    $("#dims").textContent = `${W} × ${H} mm · ${Math.round(W * settings.dpi / 25.4)} × ${Math.round(H * settings.dpi / 25.4)} dots`;
    renderOverlays();
  }

  // ------------------------------------------------------------------ preview
  let pvTimer, pvSeq = 0, pvUrl;
  function schedulePreview(delay = 150) { clearTimeout(pvTimer); pvTimer = setTimeout(updatePreview, delay); saveDraft(); }
  async function updatePreview() {
    const seq = ++pvSeq;
    try {
      const r = await fetch("/api/preview", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ design: st.design }) });
      if (!r.ok || seq !== pvSeq) return;
      const b = await r.blob();
      if (seq !== pvSeq) return;
      if (pvUrl) URL.revokeObjectURL(pvUrl);
      pvUrl = URL.createObjectURL(b);
      $("#preview").src = pvUrl;
    } catch (_) {}
  }

  function saveDraft() {
    try { localStorage.setItem(DRAFT_KEY, JSON.stringify(st)); } catch (_) {}
  }
  function loadDraft() {
    try { const d = JSON.parse(localStorage.getItem(DRAFT_KEY) || "null"); if (d && d.design) st = { ...st, ...d }; } catch (_) {}
  }

  // ------------------------------------------------------------------ elements
  function sel() { return st.design.elements.find((e) => e.id === st.selected) || null; }

  function addElement(type) {
    const [W, H] = canvasMM();
    const n = st.design.elements.length;
    const base = n === 0 ? { x: 1, y: 1, w: W - 2, h: H - 2 } : { x: 1, y: Math.min(H - 10, 1 + n * 8), w: W - 2, h: Math.min(12, H - 2) };
    let el;
    if (type === "text") el = { type, text: n === 0 ? "Label text" : "Text", font: fonts[0] || "Inter", size: n === 0 ? 28 : 14, bold: n === 0, align: "center", valign: "middle", autofit: true, wrap: false, line_spacing: 1.0, ...base };
    if (type === "qr") el = { type, data: "https://example.com", ec: "M", x: W - 21, y: 1, w: 20, h: 20 };
    if (type === "barcode") el = { type, data: "12345678", show_text: true, x: 2, y: H - 15, w: W - 4, h: 14 };
    el.id = uid();
    st.design.elements.push(el);
    st.selected = el.id;
    refreshAll();
  }

  function fitElement(el) { const [W, H] = canvasMM(); Object.assign(el, { x: 1, y: 1, w: W - 2, h: H - 2 }); }

  function renderElementList() {
    const box = $("#elements");
    if (!st.design.elements.length) { box.innerHTML = `<p class="muted small">No elements yet. Add a text block to start.</p>`; return; }
    box.innerHTML = st.design.elements.map((e) => {
      const label = e.type === "text" ? e.text.split("\n")[0] || "(empty)" : e.data || "(empty)";
      return `<div class="eitem ${e.id === st.selected ? "sel" : ""}" data-id="${e.id}"><span class="kind">${e.type === "barcode" ? "Code128" : e.type}</span><span class="txt">${esc(label)}</span></div>`;
    }).join("");
  }

  function renderOverlays() {
    const [W, H] = canvasMM();
    $("#overlays").innerHTML = st.design.elements.map((e) =>
      `<div class="ov ${e.id === st.selected ? "sel" : ""}" data-id="${e.id}" style="left:${(e.x / W) * 100}%;top:${(e.y / H) * 100}%;width:${(e.w / W) * 100}%;height:${(e.h / H) * 100}%"><div class="h"></div></div>`
    ).join("");
  }

  const seg = (k, val, opts) => `<div class="segs" data-seg="${k}">${opts.map(([v, t]) => `<button type="button" class="seg ${val === v ? "on" : ""}" data-v="${v}">${t}</button>`).join("")}</div>`;
  const num = (k, v, label, step = 0.5) => `<label>${label}<input data-k="${k}" type="number" step="${step}" value="${+(+v).toFixed(2)}" inputmode="decimal"></label>`;

  function renderProps() {
    const el = sel(), box = $("#props");
    if (!el) { box.innerHTML = `<p class="muted">Tap an element on the label or in the list to edit it.</p>`; return; }
    let h = `<div class="props">`;
    if (el.type === "text") {
      h += `<label>Text<textarea data-k="text" rows="3">${esc(el.text)}</textarea></label>
        <div class="grid2">
          <label>Font<select data-k="font">${fonts.map((f) => `<option ${f === el.font ? "selected" : ""}>${esc(f)}</option>`).join("")}</select></label>
          ${num("size", el.size, "Size (pt)", 1)}
        </div>
        <div class="row wrap" style="align-items:center">
          <label class="chk"><input type="checkbox" data-k="bold" ${el.bold ? "checked" : ""}> Bold</label>
          <label class="chk"><input type="checkbox" data-k="autofit" ${el.autofit ? "checked" : ""}> Auto-fit (shrink)</label>
          <label class="chk"><input type="checkbox" data-k="wrap" ${el.wrap ? "checked" : ""}> Wrap</label>
        </div>
        <div class="row wrap" style="align-items:center">
          ${seg("align", el.align, [["left", "Left"], ["center", "Centre"], ["right", "Right"]])}
          ${seg("valign", el.valign, [["top", "Top"], ["middle", "Middle"], ["bottom", "Bottom"]])}
        </div>
        ${num("line_spacing", el.line_spacing, "Line spacing", 0.05)}`;
    } else if (el.type === "qr") {
      h += `<label>QR data<textarea data-k="data" rows="2">${esc(el.data)}</textarea></label>
        <label>Error correction<select data-k="ec">${["L", "M", "Q", "H"].map((v) => `<option ${v === el.ec ? "selected" : ""}>${v}</option>`).join("")}</select></label>`;
    } else {
      h += `<label>Code128 data<input data-k="data" value="${esc(el.data)}"></label>
        <label class="chk"><input type="checkbox" data-k="show_text" ${el.show_text ? "checked" : ""}> Show text under barcode</label>`;
    }
    h += `<div class="grid4">${num("x", el.x, "X mm")}${num("y", el.y, "Y mm")}${num("w", el.w, "W mm")}${num("h", el.h, "H mm")}</div>
      <div class="props-actions">
        <button type="button" data-act="fit">Fill label</button>
        <button type="button" data-act="up">Move up list</button>
        <button type="button" data-act="dup">Duplicate</button>
        <button type="button" data-act="del" class="danger">Delete</button>
      </div></div>`;
    box.innerHTML = h;
  }

  function refreshAll() { renderElementList(); renderOverlays(); renderProps(); syncLabelControls(); schedulePreview(0); }

  function syncLabelControls() {
    const d = st.design;
    $("#rotation").value = String(d.rotation);
    $("#inverse").checked = d.inverse;
    $("#border").checked = d.border;
    $("#border_mm").value = d.border_mm;
    $("#borderw-wrap").style.display = d.border ? "" : "none";
    $("#copies").value = st.copies;
    $("#tplname").textContent = st.templateId ? `Template: ${st.templateName}` : "Unsaved design";
    layoutStage();
  }

  // ------------------------------------------------------------------ drag / resize on the stage
  let drag = null;
  $("#overlays").addEventListener("pointerdown", (ev) => {
    const ov = ev.target.closest(".ov");
    if (!ov) return;
    ev.preventDefault();
    const id = ov.dataset.id;
    if (st.selected !== id) { st.selected = id; renderElementList(); renderProps(); $$(".ov").forEach((o) => o.classList.toggle("sel", o.dataset.id === id)); }
    const el = sel();
    const rect = $("#stage").getBoundingClientRect();
    const [W] = canvasMM();
    drag = { el, ov, mode: ev.target.classList.contains("h") ? "resize" : "move", sx: ev.clientX, sy: ev.clientY, o: { ...el }, k: W / rect.width };
    ov.setPointerCapture(ev.pointerId);
  });
  $("#overlays").addEventListener("pointermove", (ev) => {
    if (!drag) return;
    const dx = (ev.clientX - drag.sx) * drag.k, dy = (ev.clientY - drag.sy) * drag.k;
    const e = drag.el, o = drag.o;
    if (drag.mode === "move") { e.x = round(o.x + dx); e.y = round(o.y + dy); }
    else { e.w = Math.max(2, round(o.w + dx)); e.h = Math.max(2, round(o.h + dy)); }
    const [W, H] = canvasMM();
    Object.assign(drag.ov.style, { left: (e.x / W) * 100 + "%", top: (e.y / H) * 100 + "%", width: (e.w / W) * 100 + "%", height: (e.h / H) * 100 + "%" });
    schedulePreview(120);
  });
  const endDrag = () => { if (drag) { drag = null; renderProps(); schedulePreview(0); } };
  $("#overlays").addEventListener("pointerup", endDrag);
  $("#overlays").addEventListener("pointercancel", endDrag);
  $("#stage").addEventListener("pointerdown", (ev) => {
    if (!ev.target.closest(".ov") && st.selected) { st.selected = null; renderElementList(); renderOverlays(); renderProps(); }
  });

  // ------------------------------------------------------------------ property editing
  $("#elements").addEventListener("click", (ev) => {
    const it = ev.target.closest(".eitem"); if (!it) return;
    st.selected = it.dataset.id; renderElementList(); renderOverlays(); renderProps();
  });
  $("#props").addEventListener("input", (ev) => {
    const k = ev.target.dataset.k, el = sel();
    if (!k || !el) return;
    if (ev.target.type === "checkbox") el[k] = ev.target.checked;
    else if (ev.target.type === "number") { const v = parseFloat(ev.target.value); if (!isNaN(v)) el[k] = v; }
    else el[k] = ev.target.value;
    if (["x", "y", "w", "h"].includes(k)) renderOverlays();
    if (["text", "data"].includes(k)) renderElementList();
    schedulePreview();
  });
  $("#props").addEventListener("click", (ev) => {
    const el = sel(); if (!el) return;
    const b = ev.target.closest("button"); if (!b) return;
    const sg = b.closest("[data-seg]");
    if (sg) { el[sg.dataset.seg] = b.dataset.v; renderProps(); schedulePreview(0); return; }
    const els = st.design.elements, i = els.indexOf(el);
    switch (b.dataset.act) {
      case "fit": fitElement(el); break;
      case "up": if (i > 0) [els[i - 1], els[i]] = [els[i], els[i - 1]]; break;
      case "dup": { const c = { ...el, id: uid(), x: el.x + 2, y: el.y + 2 }; els.splice(i + 1, 0, c); st.selected = c.id; break; }
      case "del": els.splice(i, 1); st.selected = null; break;
      default: return;
    }
    refreshAll();
  });

  $("#add-text").onclick = () => addElement("text");
  $("#add-qr").onclick = () => addElement("qr");
  $("#add-barcode").onclick = () => addElement("barcode");

  $("#rotation").onchange = (ev) => {
    const [W0, H0] = canvasMM();
    st.design.rotation = +ev.target.value;
    const [W1, H1] = canvasMM();
    for (const e of st.design.elements) {  // keep boxes in proportion to the new canvas
      e.x = round((e.x * W1) / W0); e.w = Math.max(2, round((e.w * W1) / W0));
      e.y = round((e.y * H1) / H0); e.h = Math.max(2, round((e.h * H1) / H0));
    }
    refreshAll();
  };
  $("#inverse").onchange = (ev) => { st.design.inverse = ev.target.checked; schedulePreview(0); };
  $("#border").onchange = (ev) => { st.design.border = ev.target.checked; syncLabelControls(); schedulePreview(0); };
  $("#border_mm").oninput = (ev) => { const v = parseFloat(ev.target.value); if (!isNaN(v)) { st.design.border_mm = v; schedulePreview(); } };
  $("#copies").oninput = (ev) => { st.copies = Math.max(1, Math.min(999, parseInt(ev.target.value) || 1)); saveDraft(); };

  // ------------------------------------------------------------------ print
  async function doPrint(queue) {
    try {
      const j = await api("POST", "/api/print", { design: st.design, copies: st.copies, queue, name: st.templateName || firstText() });
      toast(queue && !status.online ? `Job #${j.id} queued – prints when the printer comes on` : `Job #${j.id} sent`);
      refreshJobs();
    } catch (e) { toast(e.message, true); }
  }
  function firstText() { const t = st.design.elements.find((e) => e.type === "text"); return t ? t.text.split("\n")[0].slice(0, 60) : ""; }
  $("#btn-print").onclick = () => doPrint(false);
  $("#btn-queue").onclick = () => doPrint(true);

  function updatePrintButtons() {
    const p = $("#btn-print"), q = $("#btn-queue"), m = $("#print-msg");
    if (status.online) {
      p.disabled = false; p.textContent = "Print"; q.hidden = true;
      m.textContent = status.blocked ? `Printer reports: ${status.flags.join(", ")}. The job will wait in the queue until that's fixed.` : (status.busy ? "Printing…" : "");
    } else {
      p.disabled = true; p.textContent = "Printer off"; q.hidden = false;
      m.textContent = "Design and save as usual. Queued labels print automatically when the printer is switched on.";
    }
  }

  // ------------------------------------------------------------------ templates
  $("#btn-new").onclick = () => {
    if (st.design.elements.length && !confirm("Start a new blank label? Unsaved changes are lost.")) return;
    st = { design: blankDesign(), copies: 1, templateId: null, templateName: "", selected: null };
    addElement("text");
  };
  async function saveAs() {
    const name = prompt("Template name", st.templateName || firstText());
    if (!name) return;
    try {
      const t = await api("POST", "/api/templates", { name, design: st.design });
      st.templateId = t.id; st.templateName = t.name; syncLabelControls(); saveDraft();
      toast(`Saved “${t.name}”`); loadTemplates();
    } catch (e) { toast(e.message, true); }
  }
  $("#btn-saveas").onclick = saveAs;
  $("#btn-save").onclick = async () => {
    if (!st.templateId) return saveAs();
    try {
      await api("PUT", `/api/templates/${st.templateId}`, { design: st.design });
      toast(`Saved “${st.templateName}”`); loadTemplates();
    } catch (e) {
      if (/No such/.test(e.message)) { st.templateId = null; return saveAs(); }
      toast(e.message, true);
    }
  };

  async function loadTemplates() {
    const box = $("#templates");
    try {
      const list = await api("GET", "/api/templates");
      if (!list.length) { box.innerHTML = `<p class="muted">No templates yet. Design a label and tap “Save as…”.</p>`; return; }
      box.innerHTML = list.map((t) => `<div class="tpl" data-id="${t.id}">
        <img loading="lazy" src="/api/templates/${t.id}/thumb.png?v=${t.updated}" alt="">
        <div class="name">${esc(t.name)}</div>
        <div class="row wrap"><button class="primary" data-act="load">Load</button><button data-act="rename">Rename</button><button class="danger" data-act="del">Delete</button></div>
      </div>`).join("");
    } catch (e) { box.innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
  }
  $("#templates").addEventListener("click", async (ev) => {
    const b = ev.target.closest("button"); if (!b) return;
    const id = +b.closest(".tpl").dataset.id;
    try {
      if (b.dataset.act === "load") {
        const t = await api("GET", `/api/templates/${id}`);
        st.design = t.design; st.templateId = t.id; st.templateName = t.name; st.selected = null;
        st.design.elements.forEach((e) => (e.id = e.id || uid()));
        showTab("design"); refreshAll(); toast(`Loaded “${t.name}”`);
      } else if (b.dataset.act === "rename") {
        const cur = b.closest(".tpl").querySelector(".name").textContent;
        const name = prompt("New name", cur); if (!name) return;
        await api("PUT", `/api/templates/${id}`, { name });
        if (st.templateId === id) { st.templateName = name; syncLabelControls(); saveDraft(); }
        loadTemplates();
      } else if (b.dataset.act === "del") {
        if (!confirm("Delete this template?")) return;
        await api("DELETE", `/api/templates/${id}`);
        if (st.templateId === id) { st.templateId = null; st.templateName = ""; syncLabelControls(); saveDraft(); }
        loadTemplates();
      }
    } catch (e) { toast(e.message, true); }
  });

  // ------------------------------------------------------------------ jobs
  const fmtTime = (t) => (t ? new Date(t * 1000).toLocaleString([], { dateStyle: "short", timeStyle: "short" }) : "");
  function jobHtml(j, queue) {
    const btn = queue ? (j.status === "queued" ? `<button class="danger" data-act="cancel">Cancel</button>` : "") : `<button data-act="reprint">Reprint</button>`;
    return `<div class="job" data-id="${j.id}">
      <img loading="lazy" src="/api/jobs/${j.id}/thumb.png" alt="">
      <div class="meta"><div><b>#${j.id}</b> ${esc(j.name || (j.kind === "test" ? "Test label" : "Label"))} · ${j.copies} cop${j.copies === 1 ? "y" : "ies"}${j.printed && j.status !== "done" ? ` · ${j.printed} printed` : ""}</div>
        <div class="muted small">${fmtTime(j.created)}${j.finished ? " → " + fmtTime(j.finished) : ""}</div>
        ${j.error ? `<div class="${j.status === "failed" ? "err" : "muted small"}">${esc(j.error)}</div>` : ""}</div>
      <span class="st ${j.status}">${j.status}</span>${btn}</div>`;
  }
  let lastJobsSig = "";
  async function refreshJobs() {
    try {
      const d = await api("GET", "/api/jobs");
      const sig = JSON.stringify(d);
      if (sig === lastJobsSig) return;
      lastJobsSig = sig;
      $("#queue").innerHTML = d.queue.length ? d.queue.map((j) => jobHtml(j, true)).join("") : `<p class="muted">Nothing queued.</p>`;
      $("#history").innerHTML = d.history.length ? d.history.map((j) => jobHtml(j, false)).join("") : `<p class="muted">No print history yet.</p>`;
    } catch (_) {}
  }
  $("#tab-jobs").addEventListener("click", async (ev) => {
    const b = ev.target.closest("button"); if (!b) return;
    const id = b.closest(".job").dataset.id;
    try {
      if (b.dataset.act === "cancel") { await api("DELETE", `/api/jobs/${id}`); toast(`Job #${id} cancelled`); }
      if (b.dataset.act === "reprint") {
        let queue = false;
        if (!status.online) { if (!confirm("The printer is off. Queue this job to print when it comes on?")) return; queue = true; }
        const j = await api("POST", `/api/jobs/${id}/reprint`, { queue });
        toast(`Job #${j.id} ${queue ? "queued" : "sent"}`);
      }
      refreshJobs();
    } catch (e) { toast(e.message, true); }
  });

  // ------------------------------------------------------------------ status
  async function pollStatus() {
    try {
      status = await api("GET", "/api/status");
      const pill = $("#status");
      let cls = "off", txt = "Printer off";
      if (status.online) {
        cls = status.blocked ? "warn" : "on";
        const prog = status.progress ? ` ${status.progress[0]}/${status.progress[1]}` : "";
        txt = status.blocked ? `Online · ${status.flags.join(", ")}` : status.busy ? `Online · printing${prog}` : "Online";
      }
      pill.className = "pill " + cls; $("#status-text").textContent = txt;
      const qc = $("#qcount"); qc.hidden = !status.queued; qc.textContent = status.queued;
      $("#printer-info").innerHTML = status.online
        ? `Connected (${esc(status.device)}). ${status.status_known ? "Status: " + esc(status.flags.length ? status.flags.join(", ") : "ready") : "Status: not reported"}.`
        : "Not connected: the printer is switched off or unplugged.";
      if (status.last_error) $("#printer-info").innerHTML += `<br><span class="err">${esc(status.last_error)}</span>`;
    } catch (_) {
      status = { online: false, flags: [] };
      $("#status").className = "pill off"; $("#status-text").textContent = "App unreachable";
    }
    updatePrintButtons();
  }

  // ------------------------------------------------------------------ settings
  function fillSettings(s) {
    const f = $("#settings");
    for (const [k, v] of Object.entries(s)) if (f.elements[k]) f.elements[k].value = v;
  }
  $("#settings").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const body = Object.fromEntries(new FormData(ev.target).entries());
    try {
      settings = await api("PUT", "/api/settings", body);
      fillSettings(settings); toast("Settings saved"); syncLabelControls(); schedulePreview(0);
    } catch (e) { toast(e.message, true); }
  });
  $("#btn-defaults").onclick = async () => {
    if (!confirm("Restore all printer settings to the defaults?")) return;
    const m = await api("GET", "/api/meta");
    settings = await api("PUT", "/api/settings", m.defaults);
    fillSettings(settings); toast("Defaults restored"); syncLabelControls(); schedulePreview(0);
  };
  const action = (url, ok) => async () => {
    try { await api("POST", url, {}); toast(ok); } catch (e) { toast(e.message, true); }
  };
  $("#btn-feed").onclick = action("/api/printer/feed", "Fed one label");
  $("#btn-cal").onclick = action("/api/printer/calibrate", "Calibrating gap sensor…");
  $("#btn-test").onclick = async () => {
    try {
      let queue = false;
      if (!status.online) { if (!confirm("The printer is off. Queue the test label to print when it comes on?")) return; queue = true; }
      const j = await api("POST", "/api/printer/test", { queue });
      toast(`Test label job #${j.id} ${queue ? "queued" : "sent"}`); refreshJobs();
    } catch (e) { toast(e.message, true); }
  };

  // ------------------------------------------------------------------ tabs
  function showTab(name) {
    $$(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
    $$(".tab").forEach((t) => t.classList.toggle("active", t.id === "tab-" + name));
    if (name === "jobs") refreshJobs();
    if (name === "templates") loadTemplates();
    if (name === "settings") fillSettings(settings);
    if (name === "design") layoutStage();
    try { localStorage.setItem("labelprinter.tab", name); } catch (_) {}
  }
  $$(".tabs button").forEach((b) => (b.onclick = () => showTab(b.dataset.tab)));

  // ------------------------------------------------------------------ boot
  async function boot() {
    const m = await api("GET", "/api/meta");
    settings = m.settings; fonts = m.fonts;
    loadDraft();
    if (!st.design.elements.length) addElement("text"); else refreshAll();
    window.addEventListener("resize", () => layoutStage());
    pollStatus(); setInterval(pollStatus, 3000);
    setInterval(() => { if ($("#tab-jobs").classList.contains("active")) refreshJobs(); }, 3000);
    let tab = "design"; try { tab = localStorage.getItem("labelprinter.tab") || "design"; } catch (_) {}
    showTab(tab);
  }
  boot().catch((e) => toast("Could not load app: " + e.message, true));
})();
