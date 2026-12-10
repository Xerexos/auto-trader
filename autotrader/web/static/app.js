/* auto-trader dashboard: plain JavaScript, no build step.
 * Works when served by `python -m autotrader serve` (same origin) and inside
 * the Android app (where the user enters the server address). */
(() => {
  "use strict";

  // ---------------------------------------------------------------- state
  const store = {
    get server() { return localStorage.getItem("at_server") || ""; },
    set server(v) { v ? localStorage.setItem("at_server", v) : localStorage.removeItem("at_server"); },
    get token() { return localStorage.getItem("at_token") || ""; },
    set token(v) { v ? localStorage.setItem("at_token", v) : localStorage.removeItem("at_token"); },
  };
  let sameOrigin = false;
  let current = "dashboard";
  let refreshTimer = null;
  let lastStatus = null;

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const money = (v, sign = false) => v == null || isNaN(v) ? "—" :
    (sign && v > 0 ? "+" : v < 0 ? "−" : "") + "$" + Math.abs(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const pct = (v, sign = true) => v == null || isNaN(v) ? "—" : (sign && v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(2) + "%";
  const cls = (v) => v > 0 ? "up" : v < 0 ? "down" : "";
  const qty = (v) => Number(v).toLocaleString(undefined, { maximumFractionDigits: 4 });
  const when = (iso) => {
    if (!iso) return "—";
    const d = new Date(iso);
    return isNaN(d) ? iso : d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  };

  function toast(msg, err = false) {
    const t = $("toast");
    t.textContent = msg;
    t.className = "toast" + (err ? " err" : "");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => t.classList.add("hidden"), 3500);
  }

  // ---------------------------------------------------------------- api
  function base() { return sameOrigin ? "" : store.server.replace(/\/+$/, ""); }

  async function api(path, opts = {}) {
    const headers = { Authorization: "Bearer " + store.token };
    if (opts.body !== undefined) headers["Content-Type"] = "application/json";
    let res;
    try {
      res = await fetch(base() + path, {
        method: opts.method || "GET", headers,
        body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      });
    } catch (e) {
      throw new Error("Can't reach the server. Is it running, and is this device on the same network?");
    }
    if (res.status === 401) { showLogin("Your access token was rejected. Please sign in again."); throw new Error("Unauthorized"); }
    let data = null;
    try { data = await res.json(); } catch { /* empty */ }
    if (!res.ok) throw new Error((data && (data.detail || data.message)) || `Request failed (${res.status})`);
    return data;
  }

  // ---------------------------------------------------------------- login
  async function detectSameOrigin() {
    if (!/^https?:$/.test(location.protocol)) return false;
    try {
      const r = await fetch("api/health", { cache: "no-store" });
      if (!r.ok) return false;
      const j = await r.json();
      return j && j.app === "auto-trader";
    } catch { return false; }
  }

  function showLogin(msg = "") {
    stopRefresh();
    $("app").classList.add("hidden");
    $("login").classList.remove("hidden");
    $("server-row").classList.toggle("hidden", sameOrigin);
    $("server-url").required = !sameOrigin;
    $("server-url").value = store.server;
    $("login-error").textContent = msg;
  }

  $("paper-reset").addEventListener("click", async (e) => {
    const cash = Number($("s-paper-cash").value);
    if (!(cash >= 100)) { toast("Enter a starting cash amount of at least $100.", true); return; }
    if (!confirm(`Reset the paper account to ${money(cash)}?\n\nAll paper positions are cleared. This can't be undone.`)) return;
    const btn = e.currentTarget; btn.disabled = true;
    try {
      await api("/api/paper/reset", { method: "POST", body: { starting_cash: cash } });
      toast(`Paper account reset to ${money(cash)}.`);
      loadDashboard(true);
    } catch (err) { if (err.message !== "Unauthorized") toast(err.message, true); }
    finally { btn.disabled = false; }
  });

  $("show-token").addEventListener("change", (e) => { $("token").type = e.target.checked ? "text" : "password"; });

  $("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = e.submitter || e.target.querySelector("button");
    btn.disabled = true;
    $("login-error").textContent = "";
    let server = $("server-url").value.trim();
    if (!sameOrigin) {
      // Tailscale HTTPS addresses (*.ts.net) use https; plain IPs and hostnames default to http
      if (!/^https?:\/\//i.test(server)) server = (/\.ts\.net(:\d+)?\/?$/i.test(server) ? "https://" : "http://") + server;
      store.server = server;
    }
    store.token = $("token").value.trim();
    try {
      const h = await fetch(base() + "/api/health").then((r) => r.json()).catch(() => null);
      if (!h || h.app !== "auto-trader") throw new Error("No auto-trader server answered at that address. Check that the server is running" +
        (/\.ts\.net|\/\/100\./i.test(server) ? " and that the Tailscale app on this phone is connected." : "."));
      await api("/api/status");
      $("token").value = "";
      startApp();
    } catch (err) {
      if (err.message !== "Unauthorized") $("login-error").textContent = err.message;
      else $("login-error").textContent = "That access token isn't right.";
    } finally { btn.disabled = false; }
  });

  $("btn-logout").addEventListener("click", () => {
    store.token = "";
    showLogin("Disconnected.");
  });

  // ---------------------------------------------------------------- nav
  const ICONS = {
    scanner: '<circle cx="10.5" cy="10.5" r="6.5" fill="none" stroke="currentColor" stroke-width="2"/><path d="m15.5 15.5 5 5" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
    dashboard: '<path d="M3 13h8V3H3zm0 8h8v-6H3zm10 0h8V11h-8zm0-18v6h8V3z" fill="currentColor"/>',
    trades: '<path d="M7 7h11l-3-3m3 13H6l3 3" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
    backtest: '<path d="M3 3v18h18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/><path d="m7 14 4-4 3 3 5-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>',
    settings: '<path d="M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6Z" fill="none" stroke="currentColor" stroke-width="2"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1Z" fill="none" stroke="currentColor" stroke-width="1.6"/>',
    brokers: '<path d="M3 10h18M5 10v8m4.67-8v8m4.66-8v8M19 10v8M3 21h18M12 3l9 5H3z" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/>',
    logs: '<path d="M4 6h16M4 12h16M4 18h10" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
    smart: '<circle cx="9" cy="8" r="3.2" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><path d="M15 9.5 18 6.5l3 3M18 6.5v7" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>',
  };
  // [key, label, short label for the phone's bottom bar]
  const VIEWS = [["dashboard", "Dashboard", "Home"], ["trades", "Trades"], ["backtest", "Backtest"], ["scanner", "Scanner", "Scan"], ["smart", "Smart money", "Smart"],
    ["brokers", "Brokers"], ["settings", "Settings"], ["logs", "Logs"]];

  function buildTabs() {
    for (const navId of ["tabs-top", "tabs-bottom"]) {
      const nav = $(navId);
      nav.innerHTML = VIEWS.map(([k, label, short]) =>
        `<button data-goto="${k}" aria-label="${label}"><svg viewBox="0 0 24 24" aria-hidden="true">${ICONS[k]}</svg>${navId === "tabs-bottom" && short ? short : label}</button>`).join("");
    }
    document.addEventListener("click", (e) => {
      const b = e.target.closest("[data-goto]");
      if (b) { e.preventDefault(); go(b.dataset.goto); }
    });
  }

  function go(view) {
    current = view;
    if (location.hash !== "#" + view) history.replaceState(null, "", "#" + view);
    document.querySelectorAll(".view").forEach((s) => s.classList.toggle("hidden", s.dataset.view !== view));
    document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.goto === view));
    window.scrollTo(0, 0);
    ({ dashboard: loadDashboard, trades: loadTrades, settings: loadSettings, logs: loadLogs, brokers: loadBrokers, backtest: initBacktest, smart: initSmart, scanner: initScanner }[view] || (() => {}))();
  }

  // ---------------------------------------------------------------- dashboard
  function renderBadges(s) {
    const mb = $("mode-badge");
    mb.textContent = s.mode === "LIVE" ? "LIVE · REAL MONEY" : s.mode;
    mb.className = "badge " + ({ PAPER: "paper", "DRY-RUN": "dry", LIVE: "live" }[s.mode] || "");
    mb.title = { PAPER: "Simulated trading: no real money", "DRY-RUN": "Orders are logged but NOT sent to your broker", LIVE: "Real orders with real money" }[s.mode] || "";
    $("market-badge").textContent = s.market_open ? "Market open" : "Market closed";
  }

  async function loadDashboard(fresh = false) {
    let s;
    try { s = await api("/api/status" + (fresh ? "?fresh=true" : "")); }
    catch (e) { if (e.message !== "Unauthorized") toast(e.message, true); return; }
    lastStatus = s;
    renderBadges(s);

    const banner = $("banner");
    if (s.kill_switch) { banner.className = "banner danger"; banner.textContent = "Kill switch is ON: no orders will be placed until you resume trading."; }
    else if (s.broker_error) { banner.className = "banner warn"; banner.textContent = "Couldn't read your broker account: " + s.broker_error; }
    else if (s.last_error) { banner.className = "banner warn"; banner.textContent = "Last check failed: " + s.last_error; }
    else if (s.broker_notice) { banner.className = "banner warn"; banner.textContent = s.broker_notice; }
    else if (s.day && s.day.halted) { banner.className = "banner warn"; banner.textContent = "Daily loss limit reached: new buys are paused until tomorrow."; }
    else if (s.mode === "DRY-RUN") { banner.className = "banner warn"; banner.textContent = `DRY-RUN: the bot reads your ${s.broker} account but does not send orders.`; }
    else banner.className = "banner hidden";

    const invested = (s.positions || []).reduce((a, p) => a + (p.value || 0), 0);
    const unreal = (s.positions || []).reduce((a, p) => a + (p.pnl || 0), 0);
    $("equity").textContent = money(s.equity);
    $("day-pnl").innerHTML = s.day_pnl != null
      ? `<span class="${cls(s.day_pnl)}">${esc(money(s.day_pnl, true))}</span> today` : "Today: —";
    $("cash").textContent = money(s.cash);
    $("broker-name").textContent = "Broker: " + ({ paper: "Paper simulator", alpaca: "Alpaca", public: "Public.com", schwab: "Charles Schwab", robinhood: "Robinhood", webull: "Webull" }[s.broker] || s.broker);
    $("invested").textContent = money(invested);
    $("unreal").innerHTML = s.positions && s.positions.length
      ? `<span class="${cls(unreal)}">${esc(money(unreal, true))}</span> unrealized` : "Nothing invested";

    // bot controls
    $("bot-state").innerHTML = `<span class="dot ${s.bot_running ? "on" : ""}"></span>${s.bot_running ? "Running" : "Stopped"}`;
    const times = [];
    if (s.last_cycle) times.push("Last check " + when(s.last_cycle));
    if (s.bot_running && s.next_cycle) times.push("next " + when(s.next_cycle));
    $("bot-times").textContent = times.join(" · ") || "Hasn't run yet.";
    const tb = $("btn-toggle-bot");
    tb.textContent = s.bot_running ? "Stop bot" : "Start bot";
    tb.className = "btn " + (s.bot_running ? "" : "primary");

    const kb = $("btn-kill");
    kb.textContent = s.kill_switch ? "Resume trading" : "Stop all trading";
    kb.className = "btn danger" + (s.kill_switch ? " on" : "");
    $("kill-state").textContent = s.kill_switch ? "ON: no orders will be placed." : "Off: the bot may place orders.";

    // positions
    const rows = (s.positions || []).map((p) => `<tr>
      <td class="sym">${esc(p.symbol)}</td><td class="num">${esc(qty(p.qty))}</td>
      <td class="num hide-sm">${esc(money(p.avg_cost))}</td><td class="num hide-sm">${esc(money(p.price))}</td>
      <td class="num">${esc(money(p.value))}</td>
      <td class="num ${cls(p.pnl)}">${esc(money(p.pnl, true))}<br><span class="small">${esc(pct(p.pnl_pct))}</span></td></tr>`);
    $("positions-table").querySelector("tbody").innerHTML = rows.join("");
    $("positions-table").classList.toggle("hidden", !rows.length);
    $("no-positions").classList.toggle("hidden", !!rows.length);

    loadRecentTrades();
  }

  async function loadRecentTrades() {
    try {
      const { trades } = await api("/api/trades?limit=5");
      $("recent-trades").innerHTML = trades.length ? trades.map((t) => `<li>
        <div><span class="${t.side === "BUY" ? "side-buy" : "side-sell"}">${esc(t.side)}</span> <b>${esc(t.symbol)}</b> × ${esc(qty(t.qty))}
        <div class="meta">${esc(when(t.time))} · ${esc(t.reason.replace(/_/g, " "))}</div></div>
        <div style="text-align:right">${esc(money(+t.price))}<div class="meta">${esc(t.mode)}</div></div></li>`).join("")
        : '<li class="muted">No trades yet.</li>';
    } catch { /* shown elsewhere */ }
  }

  async function action(btn, path, okMsg, confirmMsg) {
    if (confirmMsg && !confirm(confirmMsg)) return;
    btn.disabled = true;
    try { await api(path, { method: "POST" }); if (okMsg) toast(okMsg); await loadDashboard(true); }
    catch (e) { if (e.message !== "Unauthorized") toast(e.message, true); }
    finally { btn.disabled = false; }
  }

  $("btn-toggle-bot").addEventListener("click", (e) => {
    const running = lastStatus && lastStatus.bot_running;
    const live = lastStatus && lastStatus.mode === "LIVE";
    action(e.currentTarget, running ? "/api/bot/stop" : "/api/bot/start",
      running ? "Bot stopped." : "Bot started.",
      !running && live ? "LIVE mode: the bot will place REAL orders with real money. Start it?" : null);
  });
  $("btn-run-once").addEventListener("click", (e) => {
    const live = lastStatus && lastStatus.mode === "LIVE";
    action(e.currentTarget, "/api/bot/run-once", "Check finished. See Trades and Logs for details.",
      live ? "LIVE mode: this may place REAL orders now. Continue?" : null);
  });
  $("btn-kill").addEventListener("click", (e) => {
    const on = lastStatus && lastStatus.kill_switch;
    action(e.currentTarget, on ? "/api/resume" : "/api/kill",
      on ? "Trading resumed." : "Kill switch ON: all trading stopped.",
      on ? "Allow the bot to place orders again?" : null);
  });
  $("btn-refresh").addEventListener("click", () => loadDashboard(true));

  // ---------------------------------------------------------------- trades
  async function loadTrades() {
    try {
      const { trades } = await api("/api/trades?limit=500");
      $("trades-table").querySelector("tbody").innerHTML = trades.map((t) => `<tr>
        <td>${esc(when(t.time))}</td><td class="sym">${esc(t.symbol)}</td>
        <td class="${t.side === "BUY" ? "side-buy" : "side-sell"}">${esc(t.side)}</td>
        <td class="num">${esc(qty(t.qty))}</td><td class="num">${esc(money(+t.price))}</td>
        <td>${esc(t.reason.replace(/_/g, " "))}</td>
        <td><span class="badge ${t.mode === "PAPER" ? "paper" : t.mode === "LIVE" ? "live" : "dry"}">${esc(t.mode)}</span></td>
        <td>${esc(t.status)}</td></tr>`).join("");
      $("trades-table").classList.toggle("hidden", !trades.length);
      $("no-trades").classList.toggle("hidden", !!trades.length);
    } catch (e) { if (e.message !== "Unauthorized") toast(e.message, true); }
  }

  // ---------------------------------------------------------------- logs
  async function loadLogs() {
    try {
      const { lines } = await api("/api/logs?lines=300");
      $("logs").innerHTML = lines.length ? lines.map((l) =>
        `<span class="${/ (ERROR|CRITICAL) /.test(l) ? "e" : / WARNING /.test(l) ? "w" : ""}">${esc(l)}</span>`).join("\n")
        : '<span class="muted">Nothing logged since the server started.</span>';
      $("logs").scrollTop = $("logs").scrollHeight;
    } catch (e) { if (e.message !== "Unauthorized") toast(e.message, true); }
  }
  $("btn-logs-refresh").addEventListener("click", loadLogs);

  // ---------------------------------------------------------------- brokers
  const MODE_TEXT = {
    PAPER: "Paper: simulated, no real money",
    "DRY-RUN": "Dry-run: reads your account, sends no orders",
    LIVE: "LIVE: real orders with real money",
  };
  const modeClass = (m) => ({ PAPER: "paper", "DRY-RUN": "dry", LIVE: "live" }[m] || "");

  async function loadBrokers() {
    let d;
    try { d = await api("/api/brokers"); }
    catch (e) { if (e.message !== "Unauthorized") toast(e.message, true); return; }
    const notice = $("brokers-notice");
    if (d.bot_running) {
      notice.className = "banner warn";
      notice.textContent = "The bot is running. Stop it on the Dashboard before switching brokers.";
    } else notice.className = "banner hidden";

    $("broker-list").innerHTML = d.brokers.map((b) => `
      <div class="card broker ${b.current ? "current" : ""}" data-broker="${esc(b.id)}">
        <div class="broker-head">
          <div>
            <h3>${esc(b.name)}</h3>
            <div class="broker-tags">
              ${b.current ? '<span class="badge current-badge">In use</span>' : ""}
              <span class="badge ${modeClass(b.mode)}" title="${esc(MODE_TEXT[b.mode] || "")}">${esc(b.mode === "LIVE" ? "LIVE · REAL MONEY" : b.mode)}</span>
              <span class="badge subtle">${b.id === "paper" ? "Built-in" : b.official_api ? "Official API" : "Unofficial"}</span>
            </div>
          </div>
        </div>
        <p class="muted small">${esc(b.summary)}</p>
        <ul class="checks">${b.checks.map((c) => `
          <li class="${c.ok ? "ok" : "bad"}"><span class="mark" aria-hidden="true">${c.ok ? "✓" : "✕"}</span>
            <span>${esc(c.label)}${c.ok ? "" : `<br><span class="small muted">${esc(c.hint).replace(/`([^`]+)`/g, "<code>$1</code>")}</span>`}</span></li>`).join("")}
        </ul>
        ${b.install && b.install.state === "running" ? `<p class="small muted" role="status">Installing ${esc(b.packages.join(" "))}… this can take a minute.</p>` : ""}
        ${b.install && b.install.state === "failed" ? `<p class="small down">Install failed:</p><pre class="install-log">${esc(b.install.output || "no output")}</pre>` : ""}
        <div class="btn-group">
          ${b.installable && !(b.install && b.install.state === "running") ? `<button class="btn small primary" data-install="${esc(b.id)}" title="pip install ${esc(b.packages.join(" "))}">Install library</button>` : ""}
          <button class="btn small" data-test="${esc(b.id)}" ${b.ready ? "" : "disabled"}>Test connection</button>
          ${b.current ? "" : `<button class="btn small ${b.mode === "LIVE" ? "danger" : "primary"}" data-switch="${esc(b.id)}"
              ${b.ready && !d.bot_running ? "" : "disabled"}>Use ${esc(b.name)}</button>`}
        </div>
        <p class="small test-result" role="status"></p>
      </div>`).join("");

    const ls = d.live_switch;
    $("live-info").innerHTML =
      `<dt>config.yaml live_trading</dt><dd class="${ls.config_live_trading ? "down" : ""}">${ls.config_live_trading ? "true" : "false"}</dd>` +
      `<dt>.env AUTOTRADER_LIVE</dt><dd class="${ls.env_live ? "down" : ""}">${ls.env_live ? "yes" : "not set"}</dd>` +
      `<dt>Real money possible</dt><dd class="${ls.config_live_trading && ls.env_live ? "down" : "up"}">${ls.config_live_trading && ls.env_live ? "Yes, with brokers marked LIVE" : "No"}</dd>`;

    // While an install runs, check back every 3 seconds until it finishes.
    clearTimeout(installTimer);
    const running = d.brokers.filter((b) => b.install && b.install.state === "running").map((b) => b.id);
    running.forEach((id) => installWatch.add(id));
    if (running.length) installTimer = setTimeout(() => { if (current === "brokers") loadBrokers(); }, 3000);
    d.brokers.forEach((b) => {
      if (installWatch.has(b.id) && !(b.install && b.install.state === "running")) {
        installWatch.delete(b.id);
        if (b.install && b.install.state === "done") toast(`${b.name}'s library is installed.`);
        else if (b.install && b.install.state === "failed") toast(`Couldn't install ${b.name}'s library.`, true);
      }
    });
  }
  let installTimer = null;
  const installWatch = new Set();

  $("broker-list").addEventListener("click", async (e) => {
    const t = e.target.closest("[data-test]"), s = e.target.closest("[data-switch]"), ins = e.target.closest("[data-install]");
    if (ins) {
      const name = ins.closest(".broker").querySelector("h3").textContent;
      if (!confirm(`Install ${name}'s Python library on the computer running the bot?\n\n${ins.title}`)) return;
      ins.disabled = true;
      try { await api(`/api/brokers/${encodeURIComponent(ins.dataset.install)}/install`, { method: "POST" }); installWatch.add(ins.dataset.install); await loadBrokers(); }
      catch (err) { if (err.message !== "Unauthorized") toast(err.message, true); ins.disabled = false; }
      return;
    }
    if (t) {
      const card = t.closest(".broker"), out = card.querySelector(".test-result");
      t.disabled = true; out.className = "small test-result muted"; out.textContent = "Connecting… (read-only)";
      try {
        const r = await api(`/api/brokers/${encodeURIComponent(t.dataset.test)}/test`, { method: "POST" });
        out.className = "small test-result up";
        out.textContent = `Connected. Cash ${money(r.cash)} · ${r.positions} position${r.positions === 1 ? "" : "s"}` +
          (r.symbols.length ? ` (${r.symbols.join(", ")})` : "");
      } catch (err) {
        if (err.message === "Unauthorized") return;
        out.className = "small test-result down"; out.textContent = err.message;
      } finally { t.disabled = false; }
    }
    if (s) {
      const id = s.dataset.switch;
      const card = s.closest(".broker");
      const name = card.querySelector("h3").textContent;
      const live = s.classList.contains("danger");
      let confirmText = null;
      if (live) {
        confirmText = prompt(`${name} will trade REAL MONEY as soon as the bot runs.\n\nType "${id}" to confirm.`);
        if (confirmText == null) return;
      } else if (!confirm(`Switch the bot to ${name}?\n\nThe daily-loss counter resets for the new account.`)) return;
      s.disabled = true;
      try {
        await api("/api/broker", { method: "POST", body: { broker: id, confirm: confirmText } });
        toast(`Now using ${name}.`);
        await loadBrokers();
        loadDashboard(true);
      } catch (err) {
        if (err.message !== "Unauthorized") toast(err.message, true);
        s.disabled = false;
      }
    }
  });

  // ---------------------------------------------------------------- settings
  const RISK = ["max_position_pct", "max_total_exposure_pct", "stop_loss_pct", "max_daily_loss_pct", "max_trades_per_day", "min_cash_reserve"];

  async function loadSettings() {
    try {
      const s = await api("/api/settings");
      const ed = s.editable;
      $("s-symbols").value = (ed.symbols || []).join(" ");
      await ensureStrategies();
      savedStrategy = ed.strategy || {};
      fillStrategySelect($("s-strategy"), savedStrategy.name);
      renderParams("s", savedStrategy.name, savedStrategy);
      $("s-guard").checked = savedStrategy.decay_guard_days > 0;
      $("bt-guard").checked = savedStrategy.decay_guard_days > 0;
      for (const k of RISK) {
        const el = $("s-" + k), v = ed.risk?.[k];
        el.value = v == null ? "" : el.hasAttribute("data-pct") ? +(v * 100).toFixed(4) : v;
      }
      $("s-interval_minutes").value = ed.loop?.interval_minutes ?? "";
      $("s-market_hours_only").checked = !!ed.loop?.market_hours_only;
      const ro = s.readonly;
      const brokerName = { paper: "Paper simulator", alpaca: "Alpaca", public: "Public.com", schwab: "Charles Schwab", robinhood: "Robinhood", webull: "Webull" }[ro.broker] || ro.broker;
      $("s-readonly").innerHTML = `<dt>Broker</dt><dd>${esc(brokerName)}</dd><dt>Mode</dt><dd>${esc(ro.mode)}</dd>` +
        (ro.broker === "webull" ? `<dt>Webull paper account</dt><dd>${ro.webull_paper ? "Yes" : "No"}</dd>` : "") +
        (ro.broker === "alpaca" ? `<dt>Alpaca paper account</dt><dd>${ro.alpaca_paper ? "Yes" : "No"}</dd>` : "");
      $("s-paper-cash").value = ro.paper_starting_cash;
      $("conn-info").textContent = sameOrigin ? "Connected to this server." : "Connected to " + store.server;
    } catch (e) { if (e.message !== "Unauthorized") toast(e.message, true); }
  }

  $("settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = $("settings-msg");
    const risk = {};
    for (const k of RISK) {
      const el = $("s-" + k);
      if (el.value === "") continue;
      risk[k] = el.hasAttribute("data-pct") ? +el.value / 100 : +el.value;
    }
    const body = {
      symbols: $("s-symbols").value.split(/[\s,]+/).filter(Boolean),
      strategy: { name: $("s-strategy").value, ...readParams("s-params"),
                  decay_guard_days: $("s-guard").checked ? (savedStrategy.decay_guard_days > 0 ? savedStrategy.decay_guard_days : 504) : 0 },
      risk,
      loop: { interval_minutes: +$("s-interval_minutes").value, market_hours_only: $("s-market_hours_only").checked },
    };
    msg.textContent = "Saving…"; msg.className = "small muted";
    try { await api("/api/settings", { method: "PUT", body }); msg.textContent = "Saved."; msg.className = "small up"; loadSettings(); }
    catch (err) { msg.textContent = err.message; msg.className = "small down"; }
  });

  // ---------------------------------------------------------------- strategies (shared)
  let STRATS = null, OBJECTIVES = {}, savedStrategy = {};
  async function ensureStrategies() {
    if (STRATS) return;
    const r = await api("/api/strategies");
    STRATS = r.strategies; OBJECTIVES = r.objectives; savedStrategy = r.current || {};
  }
  const stratByName = (n) => STRATS.find((x) => x.name === n) || STRATS[0];
  function fillStrategySelect(sel, current) {
    sel.innerHTML = STRATS.map((x) => `<option value="${esc(x.name)}">${esc(x.label)}</option>`).join("");
    sel.value = current && STRATS.some((x) => x.name === current) ? current : STRATS[0].name;
  }
  // prefix "s" -> #s-params/#s-strategy-desc, "bt" -> #bt-params/#bt-strategy-desc
  function renderParams(prefix, name, values = {}) {
    const st = stratByName(name);
    $(prefix + "-strategy-desc").textContent = st.description;
    $(prefix + "-params").innerHTML = st.params.map((p) => {
      const v = values[p.key] ?? p.default;
      return `<label>${esc(p.label)}<input data-key="${esc(p.key)}" type="number" required
        min="${p.min}" max="${p.max}" step="${p.integer ? 1 : 0.5}" value="${esc(v)}"></label>`;
    }).join("");
  }
  function readParams(containerId) {
    const out = {};
    $(containerId).querySelectorAll("input[data-key]").forEach((i) => { if (i.value !== "") out[i.dataset.key] = +i.value; });
    return out;
  }
  $("s-strategy").addEventListener("change", (e) => renderParams("s", e.target.value, savedStrategy));
  $("bt-strategy").addEventListener("change", (e) => renderParams("bt", e.target.value, savedStrategy));

  // ---------------------------------------------------------------- backtest
  const COLORS = { sma_crossover: "#3b82f6", trend_filter: "#22c55e", ma_ladder: "#2dd4bf", rsi_reversion: "#f5a524",
                   ibs_dip: "#f472b6", breakout: "#a78bfa",
                   value: "#3b82f6", buy_and_hold: "#8b97ad", bh: "#8b97ad" };
  let btInit = false;
  async function initBacktest() {
    if (btInit) return;
    btInit = true;
    try {
      await ensureStrategies();
      const s = await api("/api/settings");
      savedStrategy = s.editable.strategy || savedStrategy;
      $("bt-symbols").value = (s.editable.symbols || []).join(" ");
      $("bt-start").value = "2018-01-01";
      fillStrategySelect($("bt-strategy"), savedStrategy.name);
      renderParams("bt", $("bt-strategy").value, savedStrategy);
      $("bt-guard").checked = savedStrategy.decay_guard_days > 0;
      fillStrategySelect($("opt-strategy"), savedStrategy.name);
      $("opt-objective").innerHTML = Object.entries(OBJECTIVES).map(([k, v]) => `<option value="${esc(k)}">${esc(v)}</option>`).join("");
    } catch { btInit = false; }
  }
  const btRange = () => ({
    symbols: $("bt-symbols").value.split(/[\s,]+/).filter(Boolean),
    start: $("bt-start").value || null, end: $("bt-end").value || null,
    decay_guard_days: $("bt-guard").checked ? (savedStrategy.decay_guard_days > 0 ? savedStrategy.decay_guard_days : 504) : 0,
  });

  let chartData = null, chartSeries = [];
  function setChart(rows, series) {
    chartData = rows; chartSeries = series;
    $("bt-legend").innerHTML = series.map((x) =>
      `<span class="key" style="background:${x.color}"></span>${esc(x.label)}`).join(" ");
    drawChart();
  }

  async function runSingle(strategyName, params) {
    const btn = $("bt-run");
    btn.disabled = true; btn.textContent = "Running…";
    $("bt-error").textContent = "";
    try {
      const r = await api("/api/backtest", { method: "POST", body: { ...btRange(), strategy: strategyName, params } });
      const p = r.portfolio, b = r.buy_and_hold;
      $("bt-ret").innerHTML = `<span class="${cls(p.total_return_pct)}">${esc(pct(p.total_return_pct))}</span>`;
      $("bt-ret-sub").textContent = `${pct(p.cagr_pct)} / yr · max drop ${pct(p.max_drawdown_pct, false)}`;
      $("bt-bh").innerHTML = `<span class="${cls(b.total_return_pct)}">${esc(pct(b.total_return_pct))}</span>`;
      $("bt-bh-sub").textContent = `${pct(b.cagr_pct)} / yr · max drop ${pct(b.max_drawdown_pct, false)}`;
      $("bt-trades").textContent = `${p.trades} / ${p.win_rate_pct == null ? "—" : p.win_rate_pct + "%"}`;
      $("bt-sharpe").textContent = `Sharpe ${p.sharpe} (buy & hold ${b.sharpe}) · ${p.start} → ${p.end}`;
      $("bt-symbols-table").querySelector("tbody").innerHTML = Object.entries(r.per_symbol).map(([s, m]) => `<tr>
        <td class="sym">${esc(s)}</td><td class="num ${cls(m.total_return_pct)}">${esc(pct(m.total_return_pct))}</td>
        <td class="num">${esc(pct(m.max_drawdown_pct, false))}</td><td class="num">${esc(m.trades)}</td>
        <td class="num">${m.win_rate_pct == null ? "—" : esc(m.win_rate_pct) + "%"}</td></tr>`).join("");
      if (Object.keys(r.skipped || {}).length) $("bt-error").textContent = "Skipped (no data): " + Object.keys(r.skipped).join(", ");
      for (const id of ["bt-single-cards", "bt-symbols-card"]) $(id).classList.remove("hidden");
      $("bt-compare-card").classList.add("hidden");
      $("bt-results").classList.remove("hidden");
      setChart(r.equity, [{ key: "bh", label: "Buy & hold", color: COLORS.bh, width: 1.5 },
                          { key: "value", label: r.strategy.label, color: COLORS.value, width: 2.25 }]);
    } catch (err) { if (err.message !== "Unauthorized") $("bt-error").textContent = err.message; }
    finally { btn.disabled = false; btn.textContent = "Run backtest"; }
  }

  $("bt-form").addEventListener("submit", (e) => {
    e.preventDefault();
    runSingle($("bt-strategy").value, readParams("bt-params"));
  });

  $("bt-compare").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true; btn.textContent = "Comparing…";
    $("bt-error").textContent = "";
    try {
      const r = await api("/api/backtest/compare", { method: "POST", body: btRange() });
      const rows = [...r.results.map((x) => ({ ...x, m: x.metrics })),
                    { name: "buy_and_hold", label: "Buy & hold", m: r.buy_and_hold, params: null }];
      rows.sort((a, b) => (b.m.calmar ?? -1e9) - (a.m.calmar ?? -1e9));
      const best = Math.max(...r.results.map((x) => x.metrics.calmar ?? -1e9));
      $("bt-compare-table").querySelector("tbody").innerHTML = rows.map((x) => {
        const m = x.m;
        const p = x.params ? Object.entries(x.params).map(([k, v]) => k === "decay_guard_days" ? `guard ${v}d` : `${k.replace(/^(rsi|breakout|trend|ladder|ibs)_/, "")} ${v}`).join(", ") : "";
        return `<tr><td><span class="key" style="background:${COLORS[x.name]}"></span> <b>${esc(x.label)}</b>
            ${x.name !== "buy_and_hold" && m.calmar === best ? ' <span class="badge paper">best Calmar</span>' : ""}
            <br><span class="small muted">${esc(p)}</span></td>
          <td class="num ${cls(m.total_return_pct)}">${esc(pct(m.total_return_pct))}</td>
          <td class="num">${esc(pct(m.cagr_pct))}</td><td class="num">${esc(pct(m.max_drawdown_pct, false))}</td>
          <td class="num"><b>${esc(m.calmar ?? "—")}</b></td>
          <td class="num hide-sm">${esc(m.sharpe)}</td><td class="num hide-sm">${esc(m.trades ?? "—")}</td>
          <td class="num hide-sm">${m.win_rate_pct == null ? "—" : esc(m.win_rate_pct) + "%"}</td></tr>`;
      }).join("");
      const first = r.equity[0]?.date, last = r.equity[r.equity.length - 1]?.date;
      $("bt-compare-sub").textContent = `Same symbols, dates and risk limits for every strategy (${first} → ${last}). ` +
        "Each uses its saved settings or defaults. Sorted by Calmar = yearly return ÷ worst drop (higher is better).";
      if (Object.keys(r.skipped || {}).length) $("bt-error").textContent = "Skipped (no data): " + Object.keys(r.skipped).join(", ");
      for (const id of ["bt-single-cards", "bt-symbols-card"]) $(id).classList.add("hidden");
      $("bt-compare-card").classList.remove("hidden");
      $("bt-results").classList.remove("hidden");
      setChart(r.equity, [{ key: "buy_and_hold", label: "Buy & hold", color: COLORS.buy_and_hold, width: 1.5, dash: [5, 4] },
        ...r.results.map((x) => ({ key: x.name, label: x.label, color: COLORS[x.name], width: 2 }))]);
      $("bt-compare-card").scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (err) { if (err.message !== "Unauthorized") $("bt-error").textContent = err.message; }
    finally { btn.disabled = false; btn.textContent = "Compare all strategies"; }
  });

  // ---------------------------------------------------------------- optimize
  let lastOpt = null;
  $("opt-run").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    $("opt-error").textContent = "";
    $("opt-result").classList.add("hidden");
    btn.disabled = true;
    try {
      const body = { ...btRange(), strategy: $("opt-strategy").value, objective: $("opt-objective").value,
                     trials: +$("opt-trials").value || 100, train_frac: (+$("opt-train").value || 70) / 100 };
      const { job_id } = await api("/api/optimize", { method: "POST", body });
      $("opt-progress").classList.remove("hidden");
      for (;;) {
        await new Promise((res) => setTimeout(res, 700));
        const j = await api(`/api/optimize/${job_id}`);
        $("opt-bar").style.width = Math.round((j.done / Math.max(j.total, 1)) * 100) + "%";
        $("opt-progress-text").textContent = `Trying settings… ${j.done}/${j.total}` +
          (j.best != null ? ` · best training score so far ${j.best}` : "");
        if (j.status === "done") { showOpt(j.result); break; }
        if (j.status === "error") throw new Error(j.error);
      }
    } catch (err) { if (err.message !== "Unauthorized") $("opt-error").textContent = err.message; }
    finally { btn.disabled = false; $("opt-progress").classList.add("hidden"); }
  });

  function showOpt(r) {
    lastOpt = r;
    const v = $("opt-verdict");
    if (r.holds_up) {
      v.className = "banner ok";
      v.textContent = "The optimized settings also beat the defaults on the unseen test period.";
    } else {
      v.className = "banner warn";
      v.textContent = "The improvement didn't hold up on the unseen test period. The defaults are probably the safer choice.";
    }
    $("opt-periods").textContent = `${r.label} · goal: ${r.objective_label} · ${r.trials} settings tried. ` +
      `Training: ${r.train_period[0]} → ${r.train_period[1]}. Test (unseen): ${r.test_period[0]} → ${r.test_period[1]}.`;
    const fmtP = (p) => Object.entries(p).map(([k, x]) => `${k === "decay_guard_days" ? "guard" : k.replace(/^(rsi|breakout|trend|ladder|ibs)_/, "")} ${x}`).join(", ");
    const sc = (x) => (x == null ? "—" : x);
    const row = (label, params, d) => `<tr><td><b>${label}</b></td><td class="small">${esc(params)}</td>
      <td class="num hide-sm">${esc(sc(d.train_score))}</td><td class="num"><b>${esc(sc(d.test_score))}</b></td>
      <td class="num ${cls(d.test.total_return_pct)}">${esc(pct(d.test.total_return_pct))}</td>
      <td class="num hide-sm">${esc(pct(d.test.max_drawdown_pct, false))}</td></tr>`;
    const bh = r.buy_and_hold_test;
    $("opt-table").querySelector("tbody").innerHTML =
      row("Default", fmtP(r.default_params), r.default) +
      row("Optimized", fmtP(r.best_params), r.optimized) +
      `<tr><td><b>Buy &amp; hold</b></td><td></td><td class="hide-sm"></td><td></td>
        <td class="num ${cls(bh.total_return_pct)}">${esc(pct(bh.total_return_pct))}</td>
        <td class="num hide-sm">${esc(pct(bh.max_drawdown_pct, false))}</td></tr>`;
    $("opt-warnings").innerHTML = r.warnings.map((w) => `<li>${esc(w)}</li>`).join("");
    $("opt-apply").className = "btn " + (r.holds_up ? "primary" : "");
    $("opt-result").classList.remove("hidden");
  }

  $("opt-apply").addEventListener("click", async () => {
    if (!lastOpt) return;
    if (!lastOpt.holds_up && !confirm("These settings did not hold up on the unseen test period. Use them anyway?")) return;
    try {
      await api("/api/settings", { method: "PUT", body: { strategy: { name: lastOpt.strategy, ...lastOpt.best_params } } });
      savedStrategy = { ...savedStrategy, name: lastOpt.strategy, ...lastOpt.best_params };
      toast(`Saved: the bot will now use ${lastOpt.label} with the optimized settings.`);
    } catch (err) { if (err.message !== "Unauthorized") toast(err.message, true); }
  });
  $("opt-backtest").addEventListener("click", () => {
    if (!lastOpt) return;
    $("bt-strategy").value = lastOpt.strategy;
    renderParams("bt", lastOpt.strategy, lastOpt.best_params);
    runSingle(lastOpt.strategy, lastOpt.best_params);
    window.scrollTo({ top: 0, behavior: "smooth" });
  });

  // ---------------------------------------------------------------- chart
  function drawChart(hoverX = null) {
    const cv = $("bt-chart");
    if (!chartData || !cv.offsetWidth) return;
    const dpr = window.devicePixelRatio || 1;
    const W = cv.offsetWidth, H = cv.offsetHeight;
    cv.width = W * dpr; cv.height = H * dpr;
    const c = cv.getContext("2d");
    c.scale(dpr, dpr);
    c.clearRect(0, 0, W, H);
    const pad = { l: 62, r: 12, t: 10, b: 26 };
    const vals = chartData.flatMap((d) => chartSeries.map((sr) => d[sr.key])).filter((v) => v != null);
    let lo = Math.min(...vals), hi = Math.max(...vals);
    const span = hi - lo || 1; lo -= span * 0.05; hi += span * 0.05;
    const n = chartData.length;
    const x = (i) => pad.l + (i / Math.max(n - 1, 1)) * (W - pad.l - pad.r);
    const y = (v) => pad.t + (1 - (v - lo) / (hi - lo)) * (H - pad.t - pad.b);

    c.font = "11px system-ui, sans-serif"; c.fillStyle = "#8b97ad"; c.strokeStyle = "rgba(36,48,73,.8)"; c.lineWidth = 1;
    c.textAlign = "right"; c.textBaseline = "middle";
    for (let k = 0; k <= 4; k++) {
      const v = lo + (k / 4) * (hi - lo), yy = Math.round(y(v)) + .5;
      c.beginPath(); c.moveTo(pad.l, yy); c.lineTo(W - pad.r, yy); c.stroke();
      c.fillText("$" + (v >= 1e6 ? (v / 1e6).toFixed(2) + "M" : Math.round(v / 1000) + "k"), pad.l - 8, yy);
    }
    c.textAlign = "center"; c.textBaseline = "top";
    let lastYear = null, lastX = -1e9;
    chartData.forEach((d, i) => {
      const yr = d.date.slice(0, 4);
      if (yr !== lastYear && x(i) - lastX > 40) { c.fillText(yr, x(i), H - pad.b + 8); lastX = x(i); }
      lastYear = yr;
    });
    for (const sr of chartSeries) {
      c.beginPath(); c.strokeStyle = sr.color; c.lineWidth = sr.width || 2; c.lineJoin = "round";
      c.setLineDash(sr.dash || []);
      let started = false;
      chartData.forEach((d, i) => {
        if (d[sr.key] == null) return;
        started ? c.lineTo(x(i), y(d[sr.key])) : c.moveTo(x(i), y(d[sr.key]));
        started = true;
      });
      c.stroke();
    }
    c.setLineDash([]);

    const tip = $("chart-tip");
    if (hoverX == null) { tip.classList.add("hidden"); return; }
    const i = Math.max(0, Math.min(n - 1, Math.round(((hoverX - pad.l) / (W - pad.l - pad.r)) * (n - 1))));
    const d = chartData[i];
    c.strokeStyle = "rgba(230,235,245,.35)"; c.lineWidth = 1;
    c.beginPath(); c.moveTo(x(i), pad.t); c.lineTo(x(i), H - pad.b); c.stroke();
    for (const sr of chartSeries) {
      if (d[sr.key] == null) continue;
      c.fillStyle = sr.color; c.beginPath(); c.arc(x(i), y(d[sr.key]), 3.5, 0, Math.PI * 2); c.fill();
    }
    const lines = [...chartSeries].filter((sr) => d[sr.key] != null).sort((a, b) => d[b.key] - d[a.key])
      .map((sr) => `<span style="color:${sr.color}">●</span> ${esc(sr.label)} ${esc(money(d[sr.key]))}`);
    tip.innerHTML = `<b>${esc(d.date)}</b><br>` + lines.join("<br>");
    tip.classList.remove("hidden");
    const tx = x(i) + 12 + tip.offsetWidth > W ? x(i) - tip.offsetWidth - 12 : x(i) + 12;
    tip.style.left = Math.max(0, tx) + "px"; tip.style.top = pad.t + "px";
  }
  const cv = $("bt-chart");
  const hover = (e) => { const r = cv.getBoundingClientRect(); drawChart((e.touches ? e.touches[0].clientX : e.clientX) - r.left); };
  cv.addEventListener("mousemove", hover);
  cv.addEventListener("touchmove", hover, { passive: true });
  cv.addEventListener("touchstart", hover, { passive: true });
  cv.addEventListener("mouseleave", () => drawChart());
  window.addEventListener("resize", () => drawChart());

  // ---------------------------------------------------------------- refresh
  function startRefresh() {
    stopRefresh();
    refreshTimer = setInterval(() => {
      if (document.hidden) return;
      if (current === "dashboard") loadDashboard();
      else if (current === "logs") loadLogs();
    }, 15000);
  }
  function stopRefresh() { if (refreshTimer) clearInterval(refreshTimer); refreshTimer = null; }
  document.addEventListener("visibilitychange", () => { if (!document.hidden && current === "dashboard" && store.token) loadDashboard(); });

  function startApp() {
    $("login").classList.add("hidden");
    $("app").classList.remove("hidden");
    const v = location.hash.slice(1);
    go(VIEWS.some(([k]) => k === v) ? v : "dashboard");
    startRefresh();
  }


  // ---------------------------------------------------------------- smart money
  let smInit = false, smMarket = null, smSeg = "buys", smPoll = null;
  const big = (v, sign = false) => {
    if (v == null || isNaN(v)) return "—";
    const a = Math.abs(v), sg = v < 0 ? "−" : sign && v > 0 ? "+" : "";
    return sg + "$" + (a >= 1e12 ? (a / 1e12).toFixed(2) + "T" : a >= 1e9 ? (a / 1e9).toFixed(1) + "B" :
      a >= 1e6 ? (a / 1e6).toFixed(1) + "M" : a >= 1e3 ? (a / 1e3).toFixed(0) + "K" : a.toFixed(0));
  };
  const count = (v, sign = false) => {
    if (v == null || isNaN(v)) return "—";
    const a = Math.abs(v), sg = v < 0 ? "−" : sign && v > 0 ? "+" : "";
    return sg + (a >= 1e9 ? (a / 1e9).toFixed(2) + "B" : a >= 1e6 ? (a / 1e6).toFixed(1) + "M" : a >= 1e4 ? (a / 1e3).toFixed(0) + "K" : Math.round(a).toLocaleString());
  };
  const day = (d) => d ? new Date(d + "T12:00:00").toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" }) : "—";
  const quarter = (d) => { if (!d) return "—"; const x = new Date(d + "T12:00:00"); return "Q" + (Math.floor(x.getMonth() / 3) + 1) + " " + x.getFullYear(); };

  // ---------------------------------------------------------------- scanner
  let scInit = false;
  const pctS = (v) => v == null ? "—" : (v > 0 ? "+" : "") + v.toFixed(1) + "%";

  async function initScanner() {
    let info;
    try { info = await api("/api/scanner"); }
    catch (e) { if (e.message !== "Unauthorized") toast(e.message, true); return; }
    const st = info.settings;
    $("sc-strategy").textContent = info.strategy.replace(/_/g, " ");
    if (!scInit) {
      scInit = true;
      for (const id of ["sc-universe", "sc-rot-universe"]) $(id).innerHTML = info.universes.map((u) => `<option value="${esc(u.id)}">${esc(u.label)}</option>`).join("");
      $("sc-universe").value = st.universe;
      $("sc-run").addEventListener("click", () => runScan());
      $("sc-save").addEventListener("click", saveRotation);
      $("sc-bt").addEventListener("click", backtestRotation);
      $("sc-table").addEventListener("click", addFromScan);
    }
    $("sc-auto").checked = !!st.auto_rotate;
    $("sc-rot-universe").value = st.universe;
    $("sc-topn").value = st.top_n;
    $("sc-rot-lookback").value = String(st.lookback_days);
    const r = info.rotation;
    $("sc-rot-state").textContent = !st.auto_rotate ? "Rotation is off." :
      r && r.month ? `This month's picks (${r.month}): ${(r.picks || []).join(", ") || "none qualify"}. Bought by rotation and still held: ${(r.held || []).join(", ") || "nothing yet"}.`
        : "Rotation is on. The bot will pick on its next check.";
  }

  async function runScan(fresh = false) {
    const btn = $("sc-run"); btn.disabled = true; btn.textContent = "Scanning… (up to 30 s)";
    $("sc-error").textContent = "";
    try {
      const r = await api("/api/scanner/scan", { method: "POST", body: { universe: $("sc-universe").value, lookback_days: +$("sc-lookback").value, fresh } });
      const rows = r.rows.filter((x) => !x.error);
      const holds = rows.filter((x) => x.signal > 0).length;
      $("sc-note").textContent = `${holds} of ${rows.length} pass your strategy right now (as of ${rows[0] ? rows[0].as_of : "—"}).` +
        (Object.keys(r.skipped).length ? ` No data for: ${Object.keys(r.skipped).join(", ")}.` : "") +
        ` "Too pricey" means one share costs more than your max-per-stock limit of a ${money(r.equity_used)} account.`;
      $("sc-table").querySelector("tbody").innerHTML = rows.map((x) => `<tr class="${x.signal > 0 ? "" : "dim"}">
        <td>${x.signal > 0 ? x.rank : ""}</td>
        <td><b>${esc(x.symbol)}</b></td>
        <td>${x.signal >= 1 ? '<span class="badge bull">Hold</span>' : x.signal > 0 ? `<span class="badge subtle">${Math.round(x.signal * 100)}%</span>` : '<span class="badge subtle">Out</span>'}</td>
        <td class="num ${cls(x.momentum_pct)}">${pctS(x.momentum_pct)}</td>
        <td class="num hide-sm ${cls(x.return_1m_pct)}">${pctS(x.return_1m_pct)}</td>
        <td class="num hide-sm">${x.volatility_pct.toFixed(0)}%</td>
        <td class="num">${money(x.price)}${x.affordable === false ? '<br><span class="small down">Too pricey</span>' : ""}</td>
        <td>${x.in_list ? '<span class="small muted">In list</span>' : `<button class="btn small" data-add="${esc(x.symbol)}">Add</button>`}</td></tr>`).join("");
      $("sc-table-wrap").classList.remove("hidden");
    } catch (e) { if (e.message !== "Unauthorized") $("sc-error").textContent = e.message; }
    finally { btn.disabled = false; btn.textContent = "Scan"; }
  }

  async function addFromScan(e) {
    const b = e.target.closest("[data-add]"); if (!b) return;
    const sym = b.dataset.add;
    b.disabled = true;
    try {
      const s = await api("/api/settings");
      const syms = [...new Set([...(s.editable.symbols || []), sym])];
      await api("/api/settings", { method: "PUT", body: { symbols: syms } });
      b.outerHTML = '<span class="small muted">In list</span>';
      toast(`${sym} added to your Symbols list.`);
    } catch (err) { if (err.message !== "Unauthorized") toast(err.message, true); b.disabled = false; }
  }

  async function saveRotation() {
    const on = $("sc-auto").checked;
    if (on && !confirm(`Turn on automatic rotation?\n\nThe bot will stop trading your Symbols list and instead hold the top ${$("sc-topn").value} from "${$("sc-rot-universe").selectedOptions[0].text}", changing them each month.`)) return;
    const btn = $("sc-save"); btn.disabled = true;
    try {
      await api("/api/scanner/settings", { method: "PUT", body: { auto_rotate: on, universe: $("sc-rot-universe").value, top_n: +$("sc-topn").value, lookback_days: +$("sc-rot-lookback").value } });
      toast(on ? "Automatic rotation is on." : "Rotation settings saved (rotation is off).");
      initScanner();
    } catch (e) { if (e.message !== "Unauthorized") toast(e.message, true); }
    finally { btn.disabled = false; }
  }

  async function backtestRotation() {
    const btn = $("sc-bt"); btn.disabled = true; btn.textContent = "Testing… (up to a minute)";
    $("sc-bt-error").textContent = "";
    try {
      const r = await api("/api/scanner/backtest", { method: "POST", body: { universe: $("sc-rot-universe").value, top_n: +$("sc-topn").value, lookback_days: +$("sc-rot-lookback").value, start: $("sc-bt-start").value || "2021-01-01" } });
      const row = (label, m) => m ? `<tr><td>${label}</td><td class="num ${cls(m.cagr_pct)}">${pctS(m.cagr_pct)}</td><td class="num down">${m.max_drawdown_pct.toFixed(1)}%</td><td class="num">${m.calmar ?? "—"}</td><td class="num hide-sm">${m.trades ?? "—"}</td></tr>` : "";
      $("sc-bt-table").querySelector("tbody").innerHTML = row(`<b>Rotation</b><br><span class="small muted">top ${$("sc-topn").value} · ${esc(r.strategy.replace(/_/g, " "))}</span>`, r.metrics) + row("Buy &amp; hold<br>SPY", r.spy);
      $("sc-bt-surv").classList.toggle("hidden", !r.survivorship_warning);
      $("sc-bt-picks").innerHTML = "Recent monthly picks: " + r.picks.slice(-6).map((p) => `${esc(p.date.slice(0, 7))}: ${esc(p.picks.join(", ") || "none")}`).join(" · ");
      $("sc-bt-result").classList.remove("hidden");
    } catch (e) { if (e.message !== "Unauthorized") $("sc-bt-error").textContent = e.message; }
    finally { btn.disabled = false; btn.textContent = "Backtest rotation"; }
  }

  // ---------------------------------------------------------------- Congress
  let cgTimer = null, cgInit = false, cgTypes = {};
  const cgTrade = (t) => (t.type === "buy" ? '<span class="badge bull">Buy</span>' : t.type === "sell" ? `<span class="badge bear">Sell${t.partial ? " (part)" : ""}</span>` : '<span class="badge subtle">Exchange</span>');
  // three columns so it fits a phone: when · who · what
  const cgRows = (list) => list.map((t) => `<tr>
      <td class="cg-when">${esc(day(t.date))}${t.date_suspect ? ' <span class="small down" title="The trade date is after the date it was reported: likely a typo in the filing">?</span>' : ""}<br><span class="small muted">filed ${esc(day(t.filed))}</span></td>
      <td><a href="#" data-member="${esc(t.member)}">${esc(t.member)}</a><br><span class="small muted">${esc(t.district)}${t.owner !== "Self" ? " · " + esc(t.owner) : ""}</span></td>
      <td>${cgTrade(t)} ${t.ticker ? `<b>${esc(t.ticker)}</b>` : ""} <span class="small">${esc(t.amount)}</span>
        <br><span class="small muted">${esc(t.asset)}${t.asset_type !== "ST" ? ` · ${esc(cgTypes[t.asset_type] || t.asset_type)}` : ""} · <a href="${esc(t.url)}" target="_blank" rel="noopener">report</a></span></td></tr>`).join("");

  async function cgSearch(opts = {}) {
    const q = new URLSearchParams({ name: $("cg-name").value.trim(), ticker: $("cg-ticker").value.trim().toUpperCase(),
      side: $("cg-side").value, days: opts.latest ? "0" : $("cg-days").value, limit: opts.latest ? "50" : "300" });
    $("cg-error").textContent = "";
    const btn = $("cg-go"); btn.disabled = true;
    try {
      const r = await api("/api/congress?" + q);
      cgTypes = r.asset_types || {};
      cgShowStatus(r);
      if (!r.stats.read) { $("cg-wrap").classList.add("hidden"); return; }
      const what = [q.get("name") && `“${q.get("name")}”`, q.get("ticker")].filter(Boolean).join(" · ");
      $("cg-table").querySelector("tbody").innerHTML = r.trades.length ? cgRows(r.trades)
        : `<tr><td colspan="3" class="muted">No trades found${what ? " for " + esc(what) : ""}${q.get("days") !== "0" ? " in this period. Try a longer period." : "."}</td></tr>`;
      $("cg-wrap").classList.remove("hidden");
      const words = q.get("name").toLowerCase().split(/\s+/).filter(Boolean);
      const paperHits = words.length ? r.stats.paper.filter((p) => words.every((w) => p.name.toLowerCase().includes(w))) : [];
      $("cg-paper").innerHTML = !r.stats.paper_count ? "" :
        `${r.stats.paper_count} reports were filed on paper (scanned images) and can't be read automatically.` +
        (paperHits.length ? " This member's paper reports: " + paperHits.map((p) => `<a href="${esc(p.url)}" target="_blank" rel="noopener">${esc(day(p.filed))}</a>`).join(", ") + "." : "");
    } catch (e) { if (e.message !== "Unauthorized") $("cg-error").textContent = e.message; }
    finally { btn.disabled = false; }
  }

  function cgShowStatus(r) {
    const j = r.job || {};
    const s = r.stats;
    $("cg-refresh").disabled = j.status === "running";
    $("cg-refresh").textContent = s.read ? "Download latest reports" : "Download Congress trades (about a minute)";
    $("cg-status").textContent = j.status === "running" ? (j.message || "Downloading…")
      : j.status === "error" ? "Download failed: " + j.error
      : s.read ? `${r.total_trades.toLocaleString()} trades from ${s.read} reports, this year and last. Updated ${s.updated ? s.updated.replace("T", " ") : "—"}.`
      : "Not downloaded yet. Tap the button below to download this year's and last year's House trade reports.";
    clearTimeout(cgTimer);
    if (j.status === "running") cgTimer = setTimeout(() => { if (current === "smart") cgSearch({ latest: true }); }, 3000);
  }

  async function cgLoadNames() {
    try {
      const r = await api("/api/congress/members");
      $("cg-names").innerHTML = r.members.map((m) => `<option value="${esc(m.name)}">${esc(m.district)} · ${m.trades} trades</option>`).join("");
    } catch { /* suggestions are optional */ }
  }

  function initCongress() {
    if (cgInit) return;
    cgInit = true;
    $("cg-form").addEventListener("submit", (e) => { e.preventDefault(); cgSearch(); });
    $("cg-clear").addEventListener("click", () => { $("cg-name").value = ""; $("cg-ticker").value = ""; $("cg-side").value = ""; cgSearch({ latest: true }); });
    $("cg-refresh").addEventListener("click", async () => {
      $("cg-refresh").disabled = true;
      try { await api("/api/congress/refresh", { method: "POST" }); cgSearch({ latest: true }); }
      catch (e) { if (e.message !== "Unauthorized") toast(e.message, true); $("cg-refresh").disabled = false; }
    });
    document.addEventListener("click", (e) => {
      const a = e.target.closest("[data-member]"); if (!a) return;
      e.preventDefault();
      $("cg-name").value = a.dataset.member; $("cg-ticker").value = ""; $("cg-days").value = "0";
      cgSearch(); $("cg-card").scrollIntoView({ behavior: "smooth" });
    });
    cgLoadNames();
    cgSearch({ latest: true });
  }

  function renderCongress(c) {
    const el = $("sm-congress");
    if (!c || !c.available) { el.innerHTML = `<p class="muted small">${esc((c && c.reason) || "No data.")} Use <b>Congress trades</b> below to download it.</p>`; return; }
    el.innerHTML = `<dl class="kv"><dt>Buys (last ${c.days} days)</dt><dd class="${c.buys ? "up" : ""}">${c.buys}${c.buyers.length ? " · " + esc(c.buyers.join(", ")) : ""}</dd>
      <dt>Sales</dt><dd>${c.sells}${c.sellers.length ? " · " + esc(c.sellers.join(", ")) : ""}</dd></dl>` +
      (c.trades.length ? `<div class="table-wrap"><table class="table"><thead><tr><th>Traded</th><th>Member</th><th>Trade</th></tr></thead><tbody>${cgRows(c.trades.slice(0, 15))}</tbody></table></div>`
        : '<p class="muted small">No member of the House reported trading it in this period.</p>');
  }

  async function initSmart() {
    initCongress();
    if (!smInit) {
      smInit = true;
      $("sm-form").addEventListener("submit", (e) => { e.preventDefault(); lookupSmart($("sm-symbol").value); });
      $("sm-chips").addEventListener("click", (e) => { const b = e.target.closest(".chip"); if (b) lookupSmart(b.dataset.sym); });
      $("sm-refresh").addEventListener("click", refreshInstitutions);
      $("sm-top").addEventListener("change", () => { loadMarket(); const s = $("sm-symbol").value; if (s && !$("sm-result").classList.contains("hidden")) lookupSmart(s); });
      $("sm-seg").addEventListener("click", (e) => {
        const b = e.target.closest("button"); if (!b) return;
        smSeg = b.dataset.k;
        $("sm-seg").querySelectorAll("button").forEach((x) => x.classList.toggle("active", x === b));
        renderMarket();
      });
      try {
        const st = await api("/api/settings");
        const syms = (st.editable || {}).symbols || [];
        $("sm-chips").innerHTML = syms.map((x) => `<button type="button" class="chip" data-sym="${esc(x)}">${esc(x)}</button>`).join("");
      } catch { /* chips are optional */ }
    }
    await loadInstStatus();
  }

  async function loadInstStatus() {
    let st;
    try { st = await api("/api/smart/institutions"); } catch (e) { $("sm-data-status").textContent = e.message; return; }
    $("sm-ua").classList.toggle("hidden", st.user_agent_set);
    const top = String(st.top_institutions || 200);
    if (![...$("sm-top").options].some((o) => o.value === top)) $("sm-top").add(new Option(top, top));
    if (!$("sm-top").dataset.set) { $("sm-top").value = top; $("sm-top").dataset.set = "1"; }
    const job = st.job || {};
    const q = st.quarters || [];
    const running = job.status === "running";
    $("sm-progress").classList.toggle("hidden", !running);
    $("sm-refresh").disabled = running;
    $("sm-refresh").textContent = q.length ? "Check for newer data" : "Download latest data (~200 MB)";
    if (running) {
      $("sm-data-status").textContent = job.message || "Working…";
      $("sm-bar").style.width = job.progress != null ? Math.round(job.progress * 100) + "%" : "100%";
      $("sm-bar").classList.toggle("indeterminate", job.progress == null);
      clearTimeout(smPoll);
      smPoll = setTimeout(() => { if (current === "smart") loadInstStatus(); }, 1500);
      return;
    }
    if (job.status === "error") $("sm-data-status").innerHTML = `<span class="error">Download failed: ${esc(job.error)}</span>`;
    else if (q.length) {
      const [a, b] = q;
      $("sm-data-status").innerHTML = `Using ${esc(quarter(a.period))} (quarter ended ${esc(day(a.period))})` +
        (b ? ` compared with ${esc(quarter(b.period))}` : "") + `. ${a.filers.toLocaleString()} managers reported.` +
        (a.excluded_filers ? ` <span class="muted">${a.excluded_filers} filings with inconsistent numbers were left out.</span>` : "");
    } else $("sm-data-status").textContent = "Institutional data hasn't been downloaded yet. It comes from the SEC as one file per quarter (about 100 MB each) and takes a minute or two to process.";
    if (q.length && (job.status === "done" || !smMarket)) loadMarket();
    if (job.status === "done" && !$("sm-result").classList.contains("hidden")) lookupSmart($("sm-symbol").value, true);
    if (job.status === "done") job.status = "seen";
  }

  async function refreshInstitutions() {
    try { await api("/api/smart/institutions/refresh", { method: "POST" }); smMarket = null; }
    catch (e) { toast(e.message, true); }
    loadInstStatus();
  }

  async function loadMarket() {
    try { smMarket = await api("/api/smart/market?top=" + $("sm-top").value); }
    catch (e) { toast(e.message, true); return; }
    if (!smMarket.available) { $("sm-market").classList.add("hidden"); return; }
    $("sm-market").classList.remove("hidden");
    $("sm-market-sub").innerHTML = `The ${esc(smMarket.top_n)} largest managers by size (${esc(smMarket.compared)} filed both quarters), ` +
      `${esc(quarter(smMarket.prev_period))} → ${esc(quarter(smMarket.period))}. The largest are mostly index funds and banks, ` +
      `so their changes partly reflect money flowing in and out of index funds, not only conviction.`;
    renderMarket();
  }

  const SEG_HELP = {
    buys: "Ranked by the dollar value of shares added (share changes × latest price). Buyers/sellers count how many of these managers increased or reduced the position.",
    sells: "Ranked by the dollar value of shares sold. A whole-market exit at once usually means a merger, spin-off or ticker change, which is marked.",
    new_positions: "Stocks the most of these managers bought for the first time. IPOs and spin-offs show up here too.",
    put_bets: "Put options give the right to sell, so they gain when a price falls; they're often used as a hedge, not only as a bet. Values are the size of the stock position the puts cover.",
  };

  function renderMarket() {
    const m = smMarket; if (!m || !m.available) return;
    $("sm-seg-help").textContent = SEG_HELP[smSeg];
    const tbl = $("sm-market-table");
    const name = (r) => `<b>${esc(r.ticker || "")}</b>${r.ticker ? " " : ""}<span class="${r.ticker ? "muted" : ""}">${esc(r.name)}</span>` +
      (r.note ? `<span class="sub">${esc(r.note)}</span>` : "");
    const look = (r) => r.ticker ? ` data-sym="${esc(r.ticker)}" class="clickable"` : "";
    if (smSeg === "put_bets") {
      tbl.querySelector("thead").innerHTML = `<tr><th>Stock</th><th class="num">Put positions</th><th class="num">Change</th><th class="num hide-sm">Managers</th></tr>`;
      tbl.querySelector("tbody").innerHTML = m.put_bets.map((r) => `<tr${look(r)}><td class="wrap">${name(r)}</td>
        <td class="num">${big(r.put_value)}</td><td class="num ${cls(r.change)}">${big(r.change, true)}</td><td class="num hide-sm">${r.holders}</td></tr>`).join("");
    } else {
      tbl.querySelector("thead").innerHTML = `<tr><th>Stock</th><th class="num">Net bought</th><th class="num">Buying / selling</th><th class="num hide-sm">New / exited</th></tr>`;
      tbl.querySelector("tbody").innerHTML = m[smSeg].map((r) => `<tr${look(r)}><td class="wrap">${name(r)}</td>
        <td class="num ${cls(r.flow)}">${big(r.flow, true)}</td><td class="num">${r.buyers} / ${r.sellers}</td>
        <td class="num hide-sm">${r.new} / ${r.exits}</td></tr>`).join("");
    }
  }
  $("sm-market-table").addEventListener("click", (e) => {
    const tr = e.target.closest("tr[data-sym]"); if (tr) { lookupSmart(tr.dataset.sym); window.scrollTo({ top: 0, behavior: "smooth" }); }
  });

  async function lookupSmart(sym, fresh = false) {
    sym = (sym || "").trim().toUpperCase();
    if (!sym) return;
    $("sm-symbol").value = sym;
    $("sm-chips").querySelectorAll(".chip").forEach((c) => c.classList.toggle("active", c.dataset.sym === sym));
    $("sm-error").textContent = "";
    const btn = $("sm-go"); btn.disabled = true; btn.textContent = "Loading…";
    try {
      const r = await api(`/api/smart/symbol/${encodeURIComponent(sym)}?top=${$("sm-top").value}${fresh ? "&fresh=true" : ""}`);
      renderSmart(r);
    } catch (e) { $("sm-error").textContent = e.message; }
    finally { btn.disabled = false; btn.textContent = "Look up"; }
  }

  function renderSmart(r) {
    $("sm-result").classList.remove("hidden");
    $("sm-title").textContent = r.symbol + (r.company ? " · " + r.company : "");
    const lean = $("sm-lean");
    lean.textContent = { bullish: "Leans bullish", bearish: "Leans bearish", mixed: "Mixed signals", neutral: "No strong signals" }[r.lean];
    lean.className = "badge " + ({ bullish: "bull", bearish: "bear" }[r.lean] || "subtle");
    $("sm-signals").innerHTML = r.signals.length
      ? r.signals.map((x) => `<li><span class="tone ${x.tone}">${{ bull: "Bullish", bear: "Bearish", info: "Note" }[x.tone]}</span><span>${esc(x.text)}</span></li>`).join("")
      : `<li class="muted">Nothing unusual from insiders, short sellers or the largest institutions.</li>`;
    renderShorts(r.shorts);
    renderInsiders(r.insiders);
    renderInst(r.institutions);
    renderCongress(r.congress);
  }

  function spark(rows) {
    if (!rows.length) return "";
    const max = Math.max(...rows.map((x) => x.short_shares)) || 1, n = rows.length, w = 100 / n;
    return `<svg class="spark" viewBox="0 0 100 40" preserveAspectRatio="none" role="img" aria-label="Short interest history">` +
      rows.map((x, i) => `<rect class="${i === n - 1 ? "last" : ""}" x="${i * w + w * 0.12}" width="${w * 0.76}" y="${40 - 38 * x.short_shares / max}" height="${38 * x.short_shares / max}"><title>${esc(day(x.date))}: ${esc(count(x.short_shares))} shares short</title></rect>`).join("") + `</svg>`;
  }

  function renderShorts(sh) {
    const el = $("sm-shorts");
    if (!sh.available || !sh.latest) { el.innerHTML = `<p class="muted small">${esc(sh.reason || "FINRA has no short-interest data for this symbol.")}</p>`; return; }
    const L = sh.latest;
    el.innerHTML = `<dl class="kv">
      <dt>Shares sold short <span class="muted small">(${esc(day(L.date))})</span></dt><dd>${count(L.short_shares)}</dd>
      ${sh.pct_of_shares != null ? `<dt>Share of all shares</dt><dd>${sh.pct_of_shares.toFixed(2)}%</dd>` : ""}
      <dt>Change, about 1 month</dt><dd class="${cls(-(sh.change_1m_pct || 0))}">${pct(sh.change_1m_pct)}</dd>
      <dt>Days to cover</dt><dd>${L.days_to_cover ?? "—"}</dd>
      ${sh.volume_ratio_5d != null ? `<dt>Short share of daily volume (5 days)</dt><dd>${sh.volume_ratio_5d}% <span class="muted small">vs ${sh.volume_ratio_prior}%</span></dd>` : ""}
    </dl>
    ${spark(sh.interest)}
    <p class="muted small">Twice-monthly short interest, last 12 months. Days to cover = shares short ÷ average daily volume; high values mean shorts are crowded. Daily short volume is noisy because market makers sell short routinely.</p>`;
  }

  let smShowAll = false, smInsMore = false;
  function renderInsiders(ins) {
    const el = $("sm-insiders");
    if (!ins.available) { el.innerHTML = `<p class="muted small">${esc(ins.reason)}</p>`; return; }
    const s = ins.summary;
    const rows = ins.transactions.filter((t) => smShowAll || t.code === "P" || t.code === "S");
    const other = ins.transactions.length - ins.transactions.filter((t) => t.code === "P" || t.code === "S").length;
    el.innerHTML = `<dl class="kv">
      <dt>Open-market buys (${ins.days} days)</dt><dd class="${s.buys ? "up" : ""}">${s.buys} · ${big(s.buy_value)}</dd>
      <dt>Open-market sales</dt><dd>${s.sells} · ${big(s.sell_value)}</dd>
      ${s.planned_sell_pct != null ? `<dt>Sales under pre-set 10b5-1 plans</dt><dd>${s.planned_sell_pct.toFixed(0)}%</dd>` : ""}
    </dl>
    ${rows.length ? `<div class="table-wrap"><table class="table"><thead><tr><th>Date</th><th>Who</th><th>Trade</th><th class="num">Value</th></tr></thead><tbody>
      ${rows.slice(0, smInsMore ? 60 : 8).map((t) => `<tr><td>${esc(day(t.date))}</td>
        <td class="wrap">${esc(t.insider)}<span class="sub">${esc(t.role)}</span></td>
        <td class="wrap"><span class="${t.code === "P" ? "up" : t.code === "S" ? "down" : "muted"}">${esc(t.type)}</span>${t.planned && t.code === "S" ? '<span class="tag" title="Scheduled in advance under a Rule 10b5-1 plan">plan</span>' : ""}
          <span class="sub">${t.shares != null ? count(t.shares) + " sh" : ""}${t.price ? " @ $" + t.price.toFixed(2) : ""}</span></td>
        <td class="num">${t.value ? big(t.value) : "—"}</td></tr>`).join("")}
    </tbody></table></div>
    ${rows.length > 8 ? `<button class="btn small ghost" id="sm-ins-more" type="button">${smInsMore ? "Show fewer" : `Show all ${rows.length}`}</button>` : ""}` : `<p class="muted small">No open-market buys or sales by insiders in the last ${ins.days} days.</p>`}
    ${other ? `<button class="btn small ghost" id="sm-ins-all" type="button">${smShowAll ? "Show buys and sales only" : `Also show ${other} awards, option exercises, gifts and tax withholdings`}</button>` : ""}
    <p class="muted small">Open-market buys with personal money are the most telling. Sales are common for taxes and diversification, especially when scheduled in advance (10b5-1 plans).</p>`;
    const b = $("sm-ins-all"); if (b) b.onclick = () => { smShowAll = !smShowAll; renderInsiders(ins); };
    const mo = $("sm-ins-more"); if (mo) mo.onclick = () => { smInsMore = !smInsMore; renderInsiders(ins); };
  }

  function renderInst(inst) {
    const el = $("sm-inst");
    $("sm-inst-title").textContent = inst.top_n ? `Largest ${inst.top_n} institutions` : "Largest institutions";
    if (!inst.available) {
      el.innerHTML = `<p class="muted small">${esc(inst.reason)}${inst.missing ? " Use <b>Download latest data</b> below." : ""}</p>`; return;
    }
    const t = inst.top, a = inst.all;
    const chg = (n, p) => p == null ? "" : ` <span class="muted small">(${n - p >= 0 ? "+" : "−"}${Math.abs(n - p)})</span>`;
    el.innerHTML = `<p class="muted small">${esc(inst.issuer)} ${esc(inst.share_class || "")} · ${esc(quarter(inst.prev_period))} → ${esc(quarter(inst.period))} (quarter ended ${esc(day(inst.period))})${inst.split_adjusted ? " · adjusted for a stock split" : ""}</p>
    ${inst.match_note ? `<p class="banner warn small">${esc(inst.match_note)}</p>` : ""}
    <div class="sm-grid">
      <dl class="kv">
        <dt>Hold it (of the top ${inst.top_n})</dt><dd>${t.holders}</dd>
        ${t.net_pct != null ? `<dt>Combined holding change</dt><dd class="${cls(t.net_pct)}">${pct(t.net_pct)}</dd>
        <dt>New / added</dt><dd>${t.new} / ${t.added}</dd>
        <dt>Trimmed / sold out</dt><dd>${t.trimmed} / ${t.sold_out}</dd>` : ""}
      </dl>
      <dl class="kv">
        ${t.put_holders != null ? `<dt>Hold puts (bet on a fall or hedge)</dt><dd>${t.put_holders}${chg(t.put_holders, t.prev_put_holders)}</dd>
        <dt>Hold calls (bet on a rise)</dt><dd>${t.call_holders}${chg(t.call_holders, t.prev_call_holders)}</dd>` : ""}
        <dt>All institutions holding it</dt><dd>${a.holders.toLocaleString()}${chg(a.holders, a.prev_holders)}</dd>
      </dl>
    </div>
    ${(t.movers || []).length ? `<h3 class="sub-h">Biggest changes</h3><div class="table-wrap"><table class="table"><thead><tr><th>Manager</th><th>Move</th><th class="num">Shares</th><th class="num hide-sm">≈ Value</th></tr></thead><tbody>
      ${t.movers.map((m) => `<tr><td class="wrap">${esc(m.name)}</td><td><span class="${m.change > 0 ? "up" : "down"}">${esc(m.status)}</span></td>
        <td class="num ${cls(m.change)}">${count(m.change, true)}</td><td class="num hide-sm">${big(m.change_value, true)}</td></tr>`).join("")}
    </tbody></table></div>` : ""}
    <p class="muted small">From Form 13F filings, which show long positions only (not short sales) and are filed up to 45 days after the quarter ends.</p>`;
  }

  // ---------------------------------------------------------------- boot
  buildTabs();
  if ("serviceWorker" in navigator && /^https?:$/.test(location.protocol)) {
    navigator.serviceWorker.register("sw.js").catch(() => {});
  }
  (async () => {
    sameOrigin = await detectSameOrigin();
    if (!sameOrigin && !store.server) return showLogin();
    if (!store.token) return showLogin();
    try { await api("/api/settings"); startApp(); }
    catch { showLogin(); }
  })();
})();
