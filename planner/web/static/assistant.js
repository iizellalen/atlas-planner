/* Atlas's Claude (corner chat). Each message goes to /api/claude/chat, which runs the claude
 * CLI on this Mac and streams NDJSON events: text, tool (an atlas command it ran), actions
 * (what it did, with Undo, or proposed, waiting on the Desk), error, fallback (claude not
 * available: the built-in rules answer with change cards you Apply). The conversation itself is
 * kept by claude (--resume); "＋" starts a new one. This tab keeps a copy (sessionStorage).
 *
 * hx-boost swaps the page's body (and runs this file again) without reloading, so the conversation lives
 * once per tab, in this closure, and init() only attaches it to the new page's elements. The user's messages go one
 * at a time: queued -> sending -> answering -> answered | saved (claude unavailable) | failed (with Retry).
 */
(function () {
  "use strict";
  if (window.atlasChatBoot) { window.atlasChatBoot(); return; }
  const KEY = "atlas-chat";
  const OPEN = "atlas-chat-open";
  const RETRY_MS = 5000;            // another tab (or a closed page) still has Atlas busy: ask again this often…
  const GIVE_UP_MS = 11 * 60000;    // …until the server's own busy flag is stale (10 min), then show Retry
  const PENDING = ["queued", "sending", "answering"];
  const $ = (sel, root) => (root || document).querySelector(sel);

  function load() { try { return JSON.parse(sessionStorage.getItem(KEY)) || []; } catch (e) { return []; } }
  function save(log) { try { sessionStorage.setItem(KEY, JSON.stringify(log.slice(-30))); } catch (e) { /* ignore */ } }

  async function post(url, body) {
    try {
      const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), credentials: "same-origin" });
      if (!r.ok) return { error: `The server said ${r.status}.` };
      return await r.json();
    } catch (e) {
      return { error: "Can't reach Atlas. Is the app running?" };
    }
  }

  function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }

  let log = load();
  let busy = false;                 // one thing at a time: an answer, an Apply or an Undo
  let timer = 0, blockedSince = 0;  // waiting for a busy server
  let changed = false;              // the last answer changed something this page doesn't show yet
  let root = null, fab, panel, logEl, input, board, ws; // the page shown now

  // A real reload stops the answer that was streaming. Never sent again on its own: it may have changed things.
  log.forEach((m) => { if (m.state === "sending" || m.state === "answering") fail(m, "The page was reloaded before Atlas finished. Check what it already did before sending again."); });

  function fail(m, why) { m.state = "failed"; m.error = why; }
  function botOf(m) { const b = log[log.indexOf(m) + 1]; return b && b.role === "bot" ? b : null; }
  function dots(label) {
    const s = el("span", "row"), d = el("span", "dots");
    d.setAttribute("aria-hidden", "true");
    d.append(el("i"), el("i"), el("i"));
    s.append(d, el("span", "", label));
    return s;
  }
  function button(cls, text, onclick) { const b = el("button", cls, text); b.type = "button"; b.onclick = onclick; return b; }
  function waiting() { return blockedSince ? "Queued: Atlas is busy with another message. Trying again on its own." : "Queued: goes on its own when Atlas is free."; }

  function setOpen(open) {
    panel.hidden = !open;
    fab.setAttribute("aria-expanded", String(open));
    root.classList.toggle("open", open);
    try { sessionStorage.setItem(OPEN, open ? "1" : ""); } catch (e) { /* ignore */ }
    if (open) { scrollDown(); input.focus(); }
  }
  function scrollDown() { logEl.scrollTop = logEl.scrollHeight; }

  function pushUndo(card, undo) {
    if (!undo) return;
    const key = "atlas-undo:" + (board ? board.dataset.ws : "");
    if (!board) return; // the undo buttons live on the Week page
    let st;
    try { st = JSON.parse(sessionStorage.getItem(key)) || { undo: [], redo: [] }; } catch (e) { st = { undo: [], redo: [] }; }
    const items = undo.type === "many" ? undo.items : [undo];
    items.forEach((u) => st.undo.push({ ...u, label: card.text }));
    st.redo = [];
    try { sessionStorage.setItem(key, JSON.stringify(st)); } catch (e) { /* ignore */ }
  }

  async function applyCard(m, card) {
    if (card.state === "applied") return true;
    const r = await post("/api/assistant/apply", { ws: m.ws || ws, action: card.action }); // the week it was proposed for
    if (r.error || !r.ok) { card.state = "failed"; card.reason = r.error || r.reason; save(log); render(); return false; }
    card.state = "applied";
    if (!board || board.dataset.ws === m.ws) pushUndo(card, r.undo);
    save(log);
    return true;
  }

  function reloadSoon() {
    try { sessionStorage.setItem(OPEN, "1"); } catch (e) { /* ignore */ }
    window.location.reload();
  }

  function render() {
    if (!root) return;
    logEl.querySelectorAll(".asst-msg").forEach((n) => n.remove());
    log.forEach((m, i) => {
      const box = el("div", "asst-msg " + m.role);
      if (m.text) box.appendChild(el("p", "", m.text));
      (m.tools || []).forEach((c) => box.appendChild(el("small", "asst-tool muted", "⚙ " + c)));
      if (m.notice) box.appendChild(el("p", "asst-notice", m.notice));
      if (m.role === "bot" && PENDING.includes((log[i - 1] || {}).state)) {
        const s = el("div", "asst-state");
        s.appendChild(dots(log[i - 1].state === "sending" ? "Sending…" : "Atlas is answering…"));
        box.appendChild(s);
      }
      if (m.state === "queued" || m.state === "failed") {
        const s = el("div", "asst-state");
        s.appendChild(el("span", "", m.state === "queued" ? "⏳ " + waiting() : "✗ " + m.error));
        if (m.state === "failed") s.appendChild(button("btn small", "Retry", () => retry(m)));
        box.appendChild(s);
      }
      (m.actions || []).forEach((a) => {
        const row = el("div", "asst-card " + (a.status === "proposed" ? "" : a.status));
        row.appendChild(el("b", "", a.title));
        const acts = el("div", "asst-acts");
        if (a.status === "done") {
          const u = el("button", "btn small ghost", "↩ Undo");
          u.type = "button";
          u.onclick = () => { if (!busy) undo(a); };
          acts.appendChild(u);
        } else if (a.status === "proposed") acts.appendChild(el("span", "chip", "Waiting for you on the Desk"));
        else if (a.status === "undone") acts.appendChild(el("span", "chip", "Undone"));
        if (a.failed) acts.appendChild(el("small", "reason", "✗ Couldn't undo"));
        row.appendChild(acts);
        box.appendChild(row);
      });
      if (m.cards && m.cards.length) {
        const list = el("div", "asst-cards");
        m.cards.forEach((c) => {
          const card = el("div", "asst-card" + (c.ok ? "" : " bad") + (c.state ? " " + c.state : ""));
          card.appendChild(el("b", "", c.text));
          if (c.why) card.appendChild(el("small", "why", c.why));
          if (!c.ok || c.state === "failed") card.appendChild(el("small", "reason", "✗ " + c.reason));
          if (c.needs_confirm && c.ok && !c.state) card.appendChild(el("small", "why", "Approved block: Apply = you confirm the change."));
          const acts = el("div", "asst-acts");
          if (c.state === "applied") acts.appendChild(el("span", "chip st-done", "✓ Applied"));
          else if (c.state === "dismissed") acts.appendChild(el("span", "chip", "Dismissed"));
          else if (c.ok && c.state !== "failed") {
            const a = el("button", "btn primary small", "Apply");
            a.type = "button";
            a.onclick = async () => { if (busy) return; busy = true; a.disabled = true; const ok = await applyCard(m, c); busy = false; if (ok) reloadSoon(); else pump(); };
            const d = el("button", "btn small ghost", "Dismiss");
            d.type = "button";
            d.onclick = () => { c.state = "dismissed"; save(log); render(); };
            acts.append(a, d);
          }
          card.appendChild(acts);
          list.appendChild(card);
        });
        const open = m.cards.filter((c) => c.ok && !c.state);
        if (open.length > 1) {
          const all = el("button", "btn small", `Apply all (${open.length})`);
          all.type = "button";
          all.onclick = async () => {
            if (busy) return; busy = true; all.disabled = true;
            let any = false;
            for (const c of m.cards) {
              if (!c.ok || c.state) continue;
              const ok = await applyCard(m, c); // each one re-checked against the plan as it is now
              any = any || ok;
            }
            busy = false;
            if (any) reloadSoon(); else { render(); pump(); }
          };
          list.appendChild(all);
        }
        box.appendChild(list);
      }
      logEl.appendChild(box);
    });
    if (changed) logEl.appendChild(el("p", "asst-notice asst-msg", "Something changed or is waiting for you: reload the page to see it."));
    scrollDown();
    paintDesk();
  }

  async function undo(a) {
    busy = true;
    const r = await post("/api/assistant/undo", { id: a.id });
    busy = false;
    a.status = r.ok ? "undone" : a.status;
    if (!r.ok) a.failed = true;
    save(log);
    render();
    if (r.ok) reloadSoon(); else pump();
  }

  // ------------------------------------------------ sending: every message is queued, then goes in turn
  function send(text, chip, desk) {
    log.push({ role: "user", text, chip, ws, desk, state: "queued" });
    save(log);
    render();
    pump();
  }

  function retry(m) {
    if (m.state !== "failed") return;
    log.splice(log.indexOf(m), botOf(m) ? 2 : 1);
    Object.assign(m, { state: "queued", error: "", accepted: false });
    log.push(m); // it goes last, after what was sent since
    save(log);
    render();
    pump();
  }

  async function pump() {
    if (busy || timer) return;
    const m = log.find((x) => x.state === "queued");
    if (!m) { blockedSince = 0; return; }
    busy = true;
    try { await deliver(m); } catch (e) { fail(m, "The connection dropped while Atlas was answering."); }
    busy = false;
    save(log);
    render();
    pump();
  }

  async function deliver(m) {
    const bot = { role: "bot", text: "", tools: [], ws: m.ws };
    const drop = () => { log.splice(log.indexOf(bot), 1); };
    m.state = "sending";
    changed = false;
    log.splice(log.indexOf(m) + 1, 0, bot);
    save(log);
    render();
    let r;
    try {
      r = await fetch("/api/claude/chat", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ws: m.ws, message: m.text, chip: m.chip }), credentials: "same-origin" });
    } catch (e) { drop(); fail(m, "Can't reach Atlas. Is the app running?"); return; }
    if (r.status === 409) {
      drop();
      blockedSince = blockedSince || Date.now();
      if (Date.now() - blockedSince > GIVE_UP_MS) { fail(m, "Not sent: Atlas is still busy with another message."); return; }
      m.state = "queued";
      timer = setTimeout(() => { timer = 0; pump(); }, RETRY_MS);
      return;
    }
    if (!r.ok || !r.body) {
      let why = `The server said ${r.status}.`;
      try { why = (await r.json()).error || why; } catch (e) { /* not JSON */ }
      drop(); fail(m, "Not sent: " + why); return;
    }
    blockedSince = 0;
    m.state = "answering";
    m.accepted = true;
    save(log);
    render();
    const reader = r.body.getReader();
    const dec = new TextDecoder();
    let buf = "", parts = [], fallback = null, src = "· Claude";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let nl;
      while ((nl = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, nl).trim();
        buf = buf.slice(nl + 1);
        if (!line) continue;
        let ev;
        try { ev = JSON.parse(line); } catch (e) { continue; }
        if (ev.type === "text") { parts.push(ev.text); bot.text = parts.join("\n\n"); }
        else if (ev.type === "tool") bot.tools.push(ev.command);
        else if (ev.type === "actions") bot.actions = ev.items;
        else if (ev.type === "error") bot.notice = ev.text;
        else if (ev.type === "fallback") {
          fallback = ev;
          src = "· built-in rules";
          // the built-in rules can't use an answer to a question: only say what happened to it
          if (!m.desk) { bot.text = ev.reply; bot.notice = ev.notice; bot.cards = ev.cards; }
          else if (ev.saved) bot.text = `Claude isn't available (${ev.reason}). Your answers are only saved: Atlas reads them in its next thinking run.`;
        }
        const s = $("[data-src]", root);
        if (s) s.textContent = src;
        save(log);
        render();
      }
    }
    changed = (bot.actions || []).length > 0;
    if (m.desk && fallback && !fallback.saved) { m.accepted = false; drop(); fail(m, `Not saved: ${fallback.reason}.`); }
    else if (fallback) m.state = "saved";
    else if (bot.text) m.state = "answered";
    else fail(m, "Atlas stopped without an answer.");
  }

  // ------------------------------------------------ the Desk's "Asks you" form
  function askLine(m) {
    const line = el("div", "ask-line " + m.state), bot = botOf(m);
    if (m.state === "queued") line.appendChild(el("span", "", "⏳ " + waiting()));
    else if (m.state === "sending") line.appendChild(dots("Sending your answers…"));
    else if (m.state === "answering") line.appendChild(dots("Atlas is answering…"));
    else if (m.state === "failed") line.append(el("span", "", "✗ " + m.error), button("btn small", "Retry", () => retry(m)));
    else if (m.state === "saved") line.appendChild(el("span", "", "💾 " + (bot ? bot.text : "Your answers are saved.")));
    else {
      const reply = bot ? bot.text : "";
      line.append(el("b", "", "✓ Atlas answered"), el("p", "", reply.length > 280 ? reply.slice(0, 280).trimEnd() + "…" : reply));
      if (bot && bot.notice) line.appendChild(el("p", "", "⚠ " + bot.notice));
      if (changed && bot && (bot.actions || []).length) line.appendChild(el("p", "", "Something changed or is waiting for you: reload the Desk to see it."));
      line.appendChild(button("btn small ghost", "Open the chat", () => setOpen(true)));
    }
    return line;
  }

  function paintDesk() {
    const f = $("form[data-chat-answer]");
    if (!f) return;
    const sent = log.filter((m) => m.desk && String(m.desk.run) === f.dataset.run);
    f.querySelectorAll(".ask").forEach((box) => {
      const q = $("[name=question]", box).value;
      const m = sent.filter((x) => x.desk.answers.some((p) => p.q === q)).pop();
      if (!m || (!PENDING.includes(m.state) && box.hasAttribute("data-answered"))) return; // the page already has it
      const mine = $("[data-mine]", box);
      mine.textContent = (m.accepted ? "✓ You answered: " : "Your answer (not sent yet): ") + m.desk.answers.find((p) => p.q === q).a;
      mine.hidden = false;
      box.toggleAttribute("data-answered", !!m.accepted);
      $("[name=answer]", box).placeholder = "Change your answer";
    });
    // everything still open, plus the last finished one
    const open = (m) => PENDING.includes(m.state) || m.state === "failed";
    const last = sent.filter((m) => !open(m)).pop();
    const show = sent.filter((m) => open(m) || m === last);
    const status = $("[data-ask-status]", f);
    const key = JSON.stringify(show.map((m) => [m.state, m.error, blockedSince > 0, open(m) ? "" : [changed, botOf(m)]]));
    if (status.atlasKey === key) return; // nothing new: don't make a screen reader say it again
    status.atlasKey = key;
    status.replaceChildren(...show.map(askLine));
  }

  // Without JS the form posts to /think/answer (saved for the next run)
  document.addEventListener("submit", (e) => {
    const f = e.target;
    if (!f.matches("form[data-chat-answer]") || !root) return;
    e.preventDefault();
    const boxes = [...f.querySelectorAll(".ask")].filter((b) => $("[name=answer]", b).value.trim());
    if (!boxes.length) {
      if (log.some((m) => m.desk && PENDING.includes(m.state))) return; // a double click
      const status = $("[data-ask-status]", f);
      status.atlasKey = "";
      status.replaceChildren(el("div", "ask-line", "Write at least one answer first."));
      $("[name=answer]", f).focus();
      return;
    }
    const answers = boxes.map((b) => ({ q: $("[name=question]", b).value, a: $("[name=answer]", b).value.trim() }));
    send(answers.map((p) => `Atlas asked: ${p.q}\nMy answer: ${p.a}`).join("\n\n"), null, { run: f.dataset.run, answers });
    boxes.forEach((b) => { $("[name=answer]", b).value = ""; }); // queued (and kept in this tab) by now
  });

  function init(r) {
    if (root === r) return;
    root = r;
    changed = false; // a fresh page shows everything
    fab = $(".asst-fab", root); panel = $(".asst-panel", root); logEl = $(".asst-log", root); input = $("#asst-in", root);
    board = document.getElementById("board");
    ws = board ? board.dataset.ws : root.dataset.today; // any day of the week works
    const form = $(".asst-form", root);

    fab.addEventListener("click", () => setOpen(panel.hidden));
    $("[data-min]", root).addEventListener("click", () => { setOpen(false); fab.focus(); });
    const nw = $("[data-new]", root);
    if (nw) nw.addEventListener("click", async () => {
      if (busy || log.some((m) => m.state === "queued")) return;
      busy = true; // a message sent meanwhile waits in the queue
      await post("/api/assistant/new", {});
      busy = false;
      log = log.filter((m) => m.state === "queued" || (m.state === "failed" && !m.accepted)); // what never reached Atlas stays
      changed = false;
      save(log); render();
      input.focus();
      pump();
    });
    panel.addEventListener("keydown", (e) => { if (e.key === "Escape") { setOpen(false); fab.focus(); } });
    root.querySelectorAll("[data-chip]").forEach((b) => b.addEventListener("click", () => send(b.textContent.trim(), b.dataset.chip)));
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      const t = input.value.trim();
      if (!t) return;
      input.value = "";
      send(t, null);
    });

    render();
    let wasOpen = false;
    try { wasOpen = sessionStorage.getItem(OPEN) === "1"; } catch (e) { /* ignore */ }
    if (wasOpen) setOpen(true);
    pump(); // what was still queued before a reload
  }

  function boot() { const r = document.getElementById("assistant"); if (r) init(r); }
  window.atlasChatBoot = boot;
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot); else boot();
  document.addEventListener("htmx:load", boot);
})();
