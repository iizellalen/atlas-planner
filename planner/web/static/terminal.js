/* Terminal page: xterm.js <-> /ws/terminal (the real claude CLI in a pty on this Mac).
   The token comes from the page (only rendered for a browser on this Mac) and is sent as a
   WebSocket subprotocol, never in the URL. Messages: see planner/web/routes/terminal.py. */
(function () {
  var root = document.getElementById("terminal-app");
  if (!root || !window.Terminal || !window.FitAddon) return;
  var token = root.dataset.token;
  var statusEl = root.querySelector("[data-status]");
  var KEY = "atlas-terminal-session";
  var sid = null;
  try { sid = sessionStorage.getItem(KEY); } catch (e) {}

  var term = new Terminal({
    cursorBlink: true, scrollback: 5000, fontSize: 13,
    fontFamily: "ui-monospace, SFMono-Regular, Menlo, Monaco, monospace",
    theme: { background: "#0b0d14" },
  });
  var fit = new FitAddon.FitAddon();
  term.loadAddon(fit);
  term.open(document.getElementById("term"));
  try { fit.fit(); } catch (e) {}

  var ws = null, retries = 0, wanted = false;

  function status(text) { statusEl.textContent = text; }
  function remember(id) { sid = id; try { id ? sessionStorage.setItem(KEY, id) : sessionStorage.removeItem(KEY); } catch (e) {} }
  function send(obj) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(obj)); }

  function connect(mode) {
    wanted = true;
    if (ws) { ws.onclose = null; ws.close(); }
    status("Connecting…");
    var proto = location.protocol === "https:" ? "wss://" : "ws://";
    var sock = new WebSocket(proto + location.host + "/ws/terminal", ["atlas-terminal", "atlas-token." + token]);
    ws = sock;
    sock.onopen = function () {
      if (mode !== "attach") term.reset();
      sock.send(JSON.stringify({ type: "hello", session: sid, mode: mode, cols: term.cols, rows: term.rows }));
    };
    sock.onmessage = function (ev) {
      var m = JSON.parse(ev.data);
      if (m.type === "output") term.write(m.data);
      else if (m.type === "session") {
        if (m.resumed || m.id !== sid) term.reset();
        remember(m.id); retries = 0;
        status(m.resumed ? "Connected (resumed)." : "Connected: claude is running in the Atlas folder.");
        term.focus();
      } else if (m.type === "exit") { remember(null); wanted = false; status("claude exited" + (m.code != null ? " (code " + m.code + ")" : "") + ". Press Connect for a new one."); }
      else if (m.type === "missing") { wanted = false; term.write(m.message.replace(/\n/g, "\r\n") + "\r\n"); status("claude is not installed."); }
      else if (m.type === "error") { wanted = false; status(m.message); }
      else if (m.type === "taken") { wanted = false; status("Opened in another tab. Press Connect to take it back."); }
    };
    sock.onclose = function (ev) {
      if (ws !== sock) return;
      ws = null;
      if (!wanted) return;
      if (ev.code === 1006 && retries === 0 && !sid) { wanted = false; status("Refused (token, origin or not this Mac). Reload the page."); return; }
      if (retries < 5 && sid) {  // a blip: the session waits 10 min for us
        retries += 1; status("Disconnected, reconnecting…");
        setTimeout(function () { if (wanted && !ws) connect("attach"); }, 1000 * retries);
      } else { wanted = false; status("Disconnected. Press Connect."); }
    };
  }

  term.onData(function (d) { send({ type: "input", data: d }); });
  term.onResize(function (sz) { send({ type: "resize", cols: sz.cols, rows: sz.rows }); });
  if (window.ResizeObserver) new ResizeObserver(function () { try { fit.fit(); } catch (e) {} }).observe(document.getElementById("term"));

  root.querySelectorAll("[data-act]").forEach(function (b) {
    b.addEventListener("click", function () {
      var act = b.dataset.act;
      if (act === "kill") { wanted = false; send({ type: "kill" }); return; }
      if (act === "restart" && !confirm("End this claude session and start a new one?")) return;
      connect(act);
    });
  });
  if (sid) connect("attach");  // came back within 10 minutes: pick up where you were

  // Leaving the page (htmx swaps the body): close the socket; the session waits 10 min.
  document.addEventListener("htmx:beforeSwap", function () {
    wanted = false; if (ws) { ws.onclose = null; ws.close(); ws = null; } term.dispose();
  }, { once: true });

  // One-shot buttons: POST /api/claude/run
  var runBox = document.getElementById("claude-run");
  if (!runBox) return;
  var out = runBox.querySelector("[data-out]");
  runBox.querySelectorAll("[data-run]").forEach(function (b) {
    b.addEventListener("click", function () {
      var buttons = runBox.querySelectorAll("[data-run]");
      buttons.forEach(function (x) { x.disabled = true; });
      out.hidden = false; out.textContent = "Asking Claude… (up to 2 minutes)";
      fetch("/api/claude/run", {
        method: "POST", headers: { "Content-Type": "application/json", "X-Atlas-Token": token },
        body: JSON.stringify({ action: b.dataset.run }),
      }).then(function (r) { return r.json(); }).then(function (res) {
        out.textContent = res.ok ? res.output : "⚠️ " + (res.error || "Failed.") + (res.output ? "\n\n" + res.output : "");
      }).catch(function (e) { out.textContent = "⚠️ " + e; })
        .finally(function () { buttons.forEach(function (x) { x.disabled = false; }); });
    });
  });
})();
