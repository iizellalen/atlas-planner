/* Week page: drag and drop, tray, quick-add, undo / redo.
 *
 * Every check and save goes to the server validator (/api/week/check, /api/week/place):
 * the browser never decides whether a slot is valid. After a successful change the page
 * reloads (so capacity, warnings and Approve stay right); the undo stack lives in
 * sessionStorage for this week, so Ctrl/Cmd+Z still works after the reload.
 */
(function () {
  "use strict";

  const GRID = 5; // minutes
  const DRAG_START_PX = 5;

  // ------------------------------------------------------------------ helpers
  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));
  const pad = (n) => String(n).padStart(2, "0");
  const hhmm = (min) => `${pad(Math.floor(min / 60))}:${pad(min % 60)}`;
  const toMin = (s) => { const [h, m] = s.split(":").map(Number); return h * 60 + m; };
  const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  const dayLabel = (iso) => { const d = new Date(iso + "T12:00:00"); return `${DAYS[(d.getDay() + 6) % 7]} ${d.getDate()}`; };

  async function api(method, url, body) {
    try {
      const r = await fetch(url, {
        method, headers: body ? { "Content-Type": "application/json" } : {},
        body: body ? JSON.stringify(body) : undefined, credentials: "same-origin",
      });
      if (!r.ok) return { ok: false, reason: `The server said ${r.status}. Try again.` };
      return await r.json();
    } catch (e) {
      return { ok: false, reason: "Can't reach Atlas. Is the app running?" };
    }
  }

  function toast(msg, kind) {
    const t = $("#board-toast");
    if (!t) return;
    t.textContent = msg;
    t.className = "board-bar toast " + (kind || "");
    t.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(() => { t.hidden = true; }, kind === "err" ? 6000 : 3500);
  }

  function confirmBar(text) {
    const bar = $("#board-confirm");
    return new Promise((resolve) => {
      if (!bar) return resolve(window.confirm(text));
      $("[data-text]", bar).textContent = text;
      bar.hidden = false;
      const yes = $("[data-yes]", bar), no = $("[data-no]", bar);
      const done = (v) => { bar.hidden = true; yes.onclick = no.onclick = null; document.removeEventListener("keydown", esc, true); resolve(v); };
      const esc = (e) => { if (e.key === "Escape") { e.preventDefault(); done(false); } };
      yes.onclick = () => done(true);
      no.onclick = () => done(false);
      document.addEventListener("keydown", esc, true);
      yes.focus();
    });
  }

  // ------------------------------------------------------------------ undo / redo (per week, this tab)
  function stackKey(ws) { return "atlas-undo:" + ws; }
  function loadStack(ws) {
    try { return JSON.parse(sessionStorage.getItem(stackKey(ws))) || { undo: [], redo: [] }; } catch (e) { return { undo: [], redo: [] }; }
  }
  function saveStack(ws, st) {
    try { sessionStorage.setItem(stackKey(ws), JSON.stringify({ undo: st.undo.slice(-30), redo: st.redo.slice(-30) })); } catch (e) { /* private mode */ }
  }
  function reloadKeepingScroll(msg) {
    try {
      sessionStorage.setItem("atlas-scroll", String(window.scrollY));
      const wrap = $(".pw-wrap");
      if (wrap) sessionStorage.setItem("atlas-scroll-x", String(wrap.scrollLeft));
      if (msg) sessionStorage.setItem("atlas-toast", msg);
    } catch (e) { /* ignore */ }
    window.location.reload();
  }

  // ------------------------------------------------------------------ the board
  function init(board) {
    if (board.dataset.ready) return;
    board.dataset.ready = "1";
    const ws = board.dataset.ws;
    const pw = $(".pw", board);
    if (!pw) return;
    const startH = Number(pw.dataset.startH), endH = Number(pw.dataset.endH), px = Number(pw.dataset.px);
    const minPerPx = 60 / px;
    let stack = loadStack(ws);

    // restore after a reload
    try {
      const y = sessionStorage.getItem("atlas-scroll");
      if (y !== null) { window.scrollTo(0, Number(y)); sessionStorage.removeItem("atlas-scroll"); }
      const x = sessionStorage.getItem("atlas-scroll-x");
      if (x !== null) { $(".pw-wrap", board).scrollLeft = Number(x); sessionStorage.removeItem("atlas-scroll-x"); }
      const m = sessionStorage.getItem("atlas-toast");
      if (m) { sessionStorage.removeItem("atlas-toast"); setTimeout(() => toast(m, "ok"), 50); }
    } catch (e) { /* ignore */ }

    const undoBtn = $("[data-undo]", board), redoBtn = $("[data-redo]", board);
    function refreshButtons() {
      if (undoBtn) { undoBtn.disabled = !stack.undo.length; undoBtn.title = stack.undo.length ? "Undo: " + stack.undo[stack.undo.length - 1].label : ""; }
      if (redoBtn) { redoBtn.disabled = !stack.redo.length; redoBtn.title = stack.redo.length ? "Redo: " + stack.redo[stack.redo.length - 1].label : ""; }
    }
    refreshButtons();

    // --- one place for every change (drag, tray, popover, undo, redo) -------------
    async function place(item, day, start, minutes, approved) {
      const body = { ws, item, day, start, minutes };
      let r = await api("POST", "/api/week/place", body);
      if (!r.ok && r.needs_confirm) {
        const ok = await confirmBar(`This block is approved. Move it to ${dayLabel(day)} ${start}?`);
        if (!ok) return { ok: false, cancelled: true };
        r = await api("POST", "/api/week/place", { ...body, confirmed: true });
      }
      return r;
    }

    async function doMove(blockId, from, to, label) {
      const r = await place("block:" + blockId, to.day, to.start, to.minutes);
      if (r.cancelled) return false;
      if (!r.ok) { toast("Can't move it there: " + r.reason, "err"); return false; }
      stack.undo.push({ type: "move", block: blockId, from, to, label });
      stack.redo = [];
      saveStack(ws, stack);
      reloadKeepingScroll(`Moved to ${dayLabel(to.day)} ${to.start}.` + (r.state === "approved" ? "" : " Approve the week to keep it."));
      return true;
    }

    async function doAdd(item, to, label) {
      const r = await place(item, to.day, to.start, to.minutes);
      if (r.cancelled) return false;
      if (!r.ok) { toast("Can't put it there: " + r.reason, "err"); return false; }
      stack.undo.push({ type: "add", item, block: r.block_id, to, label });
      stack.redo = [];
      saveStack(ws, stack);
      reloadKeepingScroll(`Added ${label} (proposed — approve the week to keep it).`);
      return true;
    }

    async function undo() {
      const e = stack.undo[stack.undo.length - 1];
      if (!e) return;
      let r;
      if (e.type === "move") r = await place("block:" + e.block, e.from.day, e.from.start, e.from.minutes);
      else r = await api("POST", "/api/week/unplace", { block_id: e.block });
      if (r.cancelled) return;
      if (!r.ok) { toast("Can't undo: " + r.reason, "err"); return; }
      stack.undo.pop(); stack.redo.push(e); saveStack(ws, stack);
      reloadKeepingScroll("Undone: " + e.label);
    }

    async function redo() {
      const e = stack.redo[stack.redo.length - 1];
      if (!e) return;
      const item = e.type === "move" ? "block:" + e.block : e.item;
      const r = await place(item, e.to.day, e.to.start, e.to.minutes);
      if (r.cancelled) return;
      if (!r.ok) { toast("Can't redo: " + r.reason, "err"); return; }
      if (e.type === "add") e.block = r.block_id; // a new block id
      stack.redo.pop(); stack.undo.push(e); saveStack(ws, stack);
      reloadKeepingScroll("Redone: " + e.label);
    }

    if (undoBtn) undoBtn.addEventListener("click", undo);
    if (redoBtn) redoBtn.addEventListener("click", redo);
    board._undo = undo;
    board._redo = redo;

    // --- position helpers --------------------------------------------------------
    function colAt(x, y) {
      const el = document.elementFromPoint(x, y);
      return el ? el.closest(".pw-col[data-date]") : null;
    }
    function minutesAt(col, clientY, offsetPx) {
      const top = col.getBoundingClientRect().top;
      const raw = startH * 60 + (clientY - top - offsetPx) * minPerPx;
      return Math.round(raw / GRID) * GRID;
    }

    // --- drop preview (validated by the server, cached per slot) --------------------
    const checks = new Map();
    let preview = null, previewKey = "", checkTimer = null;
    function showPreview(col, startMin, minutes, item) {
      startMin = Math.max(startH * 60, Math.min(startMin, endH * 60 - minutes));
      if (!preview) { preview = document.createElement("div"); preview.className = "pw-drop"; preview.setAttribute("aria-hidden", "true"); }
      if (preview.parentNode !== col) col.appendChild(preview);
      preview.style.top = ((startMin - startH * 60) / minPerPx) + "px";
      preview.style.height = Math.max(minutes / minPerPx - 2, 14) + "px";
      const key = [item, col.dataset.date, hhmm(startMin), minutes].join("|");
      preview.dataset.when = `${hhmm(startMin)}–${hhmm(startMin + minutes)}`;
      if (key === previewKey) return { day: col.dataset.date, start: hhmm(startMin) };
      previewKey = key;
      const cached = checks.get(key);
      paint(cached);
      if (!cached) {
        clearTimeout(checkTimer);
        checkTimer = setTimeout(async () => {
          const r = await api("GET", `/api/week/check?ws=${ws}&item=${encodeURIComponent(item)}&day=${col.dataset.date}&start=${hhmm(startMin)}&minutes=${minutes}`);
          checks.set(key, r);
          if (previewKey === key) paint(r);
        }, 90);
      }
      return { day: col.dataset.date, start: hhmm(startMin) };
    }
    function paint(r) {
      if (!preview) return;
      preview.classList.toggle("ok", !!(r && r.ok));
      preview.classList.toggle("bad", !!(r && !r.ok));
      preview.textContent = preview.dataset.when + (r && !r.ok ? " · " + r.reason : (r && r.needs_confirm ? " · asks first" : ""));
    }
    function hidePreview() { if (preview && preview.parentNode) preview.parentNode.removeChild(preview); previewKey = ""; }

    // --- dragging (blocks and tray rows) -----------------------------------------
    let drag = null;
    function onDown(e) {
      if (e.button !== 0 || e.target.closest(".pw-x")) return; // the × button is not a drag
      const blk = e.target.closest(".pw-ev.drag");
      const row = e.target.closest(".tray-row[data-item]");
      if (!blk && !row) return;
      const src = blk || row;
      const rect = src.getBoundingClientRect();
      drag = {
        src, isBlock: !!blk, x0: e.clientX, y0: e.clientY, started: false,
        item: blk ? "block:" + blk.dataset.block : row.dataset.item,
        minutes: Number(src.dataset.minutes),
        label: blk ? $("b", blk).textContent : row.dataset.title,
        offsetPx: blk ? e.clientY - rect.top : 8,
        from: blk ? { day: blk.dataset.date, start: blk.dataset.start, minutes: Number(blk.dataset.minutes) } : null,
        approved: blk ? blk.dataset.state === "approved" : false,
      };
      src.setPointerCapture && src.setPointerCapture(e.pointerId);
    }
    function onMove(e) {
      if (!drag) return;
      if (!drag.started) {
        if (Math.hypot(e.clientX - drag.x0, e.clientY - drag.y0) < DRAG_START_PX) return;
        drag.started = true;
        const g = drag.src.cloneNode(true);
        g.classList.add("pw-ghost");
        g.removeAttribute("id");
        const r = drag.src.getBoundingClientRect();
        g.style.width = r.width + "px";
        g.style.height = drag.isBlock ? r.height + "px" : "auto";
        document.body.appendChild(g);
        drag.ghost = g;
        drag.src.classList.add("dragging");
        document.body.classList.add("board-dragging");
      }
      e.preventDefault();
      drag.ghost.style.transform = `translate(${e.clientX + 10}px, ${e.clientY - drag.offsetPx}px)`;
      const col = colAt(e.clientX, e.clientY);
      if (!col) { hidePreview(); drag.target = null; return; }
      drag.target = showPreview(col, minutesAt(col, e.clientY, drag.offsetPx), drag.minutes, drag.item);
    }
    async function onUp() {
      const d = drag;
      drag = null;
      if (!d) return;
      if (d.ghost) d.ghost.remove();
      d.src.classList.remove("dragging");
      document.body.classList.remove("board-dragging");
      const key = previewKey;
      hidePreview();
      if (!d.started) { // a click
        if (d.isBlock) window.location.href = "/blocks/" + d.item.split(":")[1];
        else openPlace(d.src);
        return;
      }
      if (!d.target) return; // dropped outside the week: snap back
      if (d.isBlock && d.target.day === d.from.day && d.target.start === d.from.start) return;
      const cached = checks.get(key);
      if (cached && !cached.ok) { toast("Not there: " + cached.reason, "err"); return; } // snap back
      const to = { day: d.target.day, start: d.target.start, minutes: d.minutes };
      if (d.isBlock) await doMove(d.item.split(":")[1], d.from, to, `“${d.label}” → ${dayLabel(to.day)} ${to.start}`);
      else await doAdd(d.item, to, `“${d.label}”`);
    }
    board.addEventListener("pointerdown", onDown);
    board.addEventListener("pointermove", onMove);
    board.addEventListener("pointerup", onUp);
    board.addEventListener("pointercancel", () => { if (drag && drag.ghost) drag.ghost.remove(); if (drag) drag.src.classList.remove("dragging"); drag = null; hidePreview(); document.body.classList.remove("board-dragging"); });
    board.addEventListener("keydown", (e) => {
      if ((e.key !== "Enter" && e.key !== " ") || e.target.closest(".pw-x")) return;
      const blk = e.target.closest(".pw-ev.drag");
      const row = e.target.closest(".tray-row[data-item]");
      if (blk) { e.preventDefault(); window.location.href = "/blocks/" + blk.dataset.block; }
      else if (row) { e.preventDefault(); openPlace(row); }
    });

    // --- popover: quick-add (new task) or place a tray row at a time ---------------
    const qa = $("#qa"), qaForm = $("#qa-form");
    let qaMode = "new", estTouched = false, estTimer = null;
    function popAt(dlg, x, y) {
      dlg.show();
      const w = dlg.offsetWidth, h = dlg.offsetHeight;
      dlg.style.left = Math.max(8, Math.min(x, window.innerWidth - w - 8)) + "px";
      dlg.style.top = Math.max(8, Math.min(y, window.innerHeight - h - 8)) + "px";
    }
    function setErr(form, msg) { const p = $(".pop-err", form); p.textContent = msg || ""; p.hidden = !msg; }
    function openQuickAdd(day, start, x, y) {
      qaMode = "new"; estTouched = false;
      qaForm.reset();
      qaForm.item.value = "";
      $(".qa-new", qaForm).hidden = false;
      qaForm.elements.title.required = true;
      qaForm.day.value = day;
      qaForm.start.value = start || "";
      $("[data-when]", qa).textContent = start ? `${dayLabel(day)} ${start}` : dayLabel(day);
      $("[data-est]", qaForm).textContent = "";
      setErr(qaForm, "");
      popAt(qa, x, y);
      (start ? qaForm.elements.title : qaForm.start).focus();
      if (!start) setTimeout(() => qaForm.elements.title.focus(), 0);
    }
    function openPlace(row) {
      qaMode = "place";
      qaForm.reset();
      qaForm.item.value = row.dataset.item;
      qaForm.dataset.minutes = row.dataset.minutes;
      qaForm.dataset.label = row.dataset.title;
      $(".qa-new", qaForm).hidden = true;
      qaForm.elements.title.required = false;
      $("[data-when]", qa).textContent = `“${row.dataset.title}” (${row.dataset.minutes} min)`;
      $("#qa-title", qa).firstChild.textContent = "Place ";
      setErr(qaForm, "");
      const r = row.getBoundingClientRect();
      popAt(qa, r.left, r.bottom + 6);
      qaForm.start.focus();
    }
    async function estimate(form) {
      const title = form.elements.title.value.trim();
      if (!title || estTouched) return;
      const cat = form.category ? form.category.value : ({ reminders: "admin", courses: "course" }[form.section && form.section.value] || "other");
      const r = await api("GET", `/api/estimate?title=${encodeURIComponent(title)}&category=${cat}`);
      if (r && r.minutes && !estTouched) {
        form.minutes.placeholder = `~${r.minutes} (est.)`;
        $("[data-est]", form).textContent = `~${r.minutes} min (est.)`;
      }
    }
    if (qaForm) {
      qaForm.elements.title.addEventListener("input", () => { clearTimeout(estTimer); estTimer = setTimeout(() => estimate(qaForm), 250); });
      qaForm.category.addEventListener("change", () => estimate(qaForm));
      qaForm.minutes.addEventListener("input", () => { estTouched = !!qaForm.minutes.value; });
      qaForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        if (e.submitter && e.submitter.value === "cancel") { qa.close(); return; }
        const day = qaForm.day.value, start = qaForm.start.value;
        if (!start) { setErr(qaForm, "Pick a start time."); return; }
        if (qaMode === "place") {
          const to = { day, start, minutes: Number(qaForm.dataset.minutes) };
          const r = await place(qaForm.item.value, day, start, to.minutes);
          if (r.cancelled) return;
          if (!r.ok) { setErr(qaForm, r.reason); return; }
          stack.undo.push({ type: "add", item: qaForm.item.value, block: r.block_id, to, label: `“${qaForm.dataset.label}”` });
          stack.redo = []; saveStack(ws, stack);
          qa.close();
          reloadKeepingScroll(`Added “${qaForm.dataset.label}” (proposed).`);
          return;
        }
        const title = qaForm.elements.title.value.trim();
        if (!title) { setErr(qaForm, "Give it a title."); return; }
        const minutes = qaForm.minutes.value ? Number(qaForm.minutes.value) : null;
        const r = await api("POST", "/api/week/quick-add", { ws, title, category: qaForm.category.value, minutes, day, start });
        if (!r.ok) { setErr(qaForm, r.reason); return; }
        // undo takes the block back (the task stays in the tray); redo places that task again
        stack.undo.push({ type: "add", item: "task:" + r.task_id, block: r.block_id, to: { day, start, minutes: r.minutes }, label: `“${title}”` });
        stack.redo = []; saveStack(ws, stack);
        qa.close();
        reloadKeepingScroll(`Added “${title}” (proposed — approve the week to keep it).`);
      });
      qa.addEventListener("close", () => { $("#qa-title", qa).firstChild.textContent = "Add at "; });
    }

    // click on an empty slot -> quick-add with the time prefilled (15-min steps)
    pw.addEventListener("click", (e) => {
      if (e.target.closest(".pw-ev, .pw-add, .pw-drop")) return;
      const col = e.target.closest(".pw-col[data-date]");
      if (!col) return;
      const m = Math.floor(minutesAt(col, e.clientY, 0) / 15) * 15;
      openQuickAdd(col.dataset.date, hhmm(Math.max(startH * 60, Math.min(m, endH * 60 - 15))), e.clientX + 8, e.clientY + 8);
    });
    // "+" on a day header -> same popover, you choose the time
    $$(".pw-add", pw).forEach((b) => b.addEventListener("click", (e) => {
      e.stopPropagation();
      const r = b.getBoundingClientRect();
      openQuickAdd(b.dataset.date, "", r.left, r.bottom + 6);
    }));

    // --- tray "+" -------------------------------------------------------------------
    const ta = $("#ta"), taForm = $("#ta-form");
    const SECTION_LABEL = { reminders: "Reminders", courses: "Courses", tasks: "Tasks" };
    $$(".tray-plus", board).forEach((b) => b.addEventListener("click", () => {
      taForm.reset(); estTouched = false;
      taForm.section.value = b.dataset.section;
      $("[data-section-label]", ta).textContent = SECTION_LABEL[b.dataset.section];
      $("[data-est]", taForm).textContent = "";
      setErr(taForm, "");
      const r = b.getBoundingClientRect();
      popAt(ta, r.left - 200, r.bottom + 6);
      taForm.elements.title.focus();
    }));
    if (taForm) {
      taForm.elements.title.addEventListener("input", () => { clearTimeout(estTimer); estTimer = setTimeout(() => estimate(taForm), 250); });
      taForm.minutes.addEventListener("input", () => { estTouched = !!taForm.minutes.value; });
      taForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        if (e.submitter && e.submitter.value === "cancel") { ta.close(); return; }
        const f = taForm;
        if ((f.day.value && !f.start.value) || (!f.day.value && f.start.value)) { setErr(f, "Give both a day and a time, or neither."); return; }
        const r = await api("POST", "/api/week/tray-add", {
          ws, section: f.section.value, title: f.elements.title.value.trim(), minutes: f.minutes.value ? Number(f.minutes.value) : null,
          deadline: f.deadline.value || null, priority: Number(f.priority.value), day: f.day.value || null, start: f.start.value || null,
        });
        if (!r.ok) { setErr(f, r.reason); return; }
        if (r.block_id) {
          stack.undo.push({ type: "add", item: "task:" + r.task_id, block: r.block_id, to: { day: f.day.value, start: f.start.value, minutes: r.minutes }, label: `“${f.elements.title.value.trim()}”` });
          stack.redo = []; saveStack(ws, stack);
        }
        ta.close();
        reloadKeepingScroll(r.reason || `Added “${f.elements.title.value.trim()}”.`);
      });
    }
  }

  // ------------------------------------------------------------------ keyboard (once per page)
  if (!window.__atlasBoardKeys) {
    window.__atlasBoardKeys = true;
    document.addEventListener("keydown", (e) => {
      const board = document.getElementById("board");
      if (!board || !board._undo) return;
      if (!(e.metaKey || e.ctrlKey)) return;
      if (e.target.closest("input, textarea, select, [contenteditable]")) return;
      const k = e.key.toLowerCase();
      if (k === "z" && !e.shiftKey) { e.preventDefault(); board._undo(); }
      else if ((k === "z" && e.shiftKey) || k === "y") { e.preventDefault(); board._redo(); }
    });
  }

  function boot() { const b = document.getElementById("board"); if (b) init(b); }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot); else boot();
  document.addEventListener("htmx:load", boot);
})();
