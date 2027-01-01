"use strict";
/* AI Desk phone app. Vanilla JS, no dependencies.
   All server data is inserted with textContent (never innerHTML): journal text
   can contain free-form LLM reasoning. */

const TOKEN_KEY = "ai-desk-token";
let token = localStorage.getItem(TOKEN_KEY);
let state = null;
const TABS = ["home", "desk", "kalshi", "lab", "academy", "consumer", "analysts", "housing", "agents", "activity", "backtest"];
let tab = TABS.includes(sessionStorage.getItem("tab")) ? sessionStorage.getItem("tab") : "home";
let pollTimer = null;
let chartBusy = false; // finger on the chart: don't redraw under it
let lastCurveKey = "";

// ---------- tiny DOM helper ----------
function el(tag, attrs, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") n.className = v;
    else if (k === "style") n.style.cssText = v; // CSSOM, allowed under our strict CSP
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k != null && k !== false) n.append(k.nodeType ? k : String(k));
  return n;
}
const $ = (id) => document.getElementById(id);
// Like replaceChildren, but skips null/false (replaceChildren would print "null").
const fill = (node, ...kids) => node.replaceChildren(...kids.flat().filter((k) => k != null && k !== false));
const svgNS = "http://www.w3.org/2000/svg";
function s(tag, attrs) {
  const n = document.createElementNS(svgNS, tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    // var() is not reliable in SVG presentation attributes: set colours as CSS instead.
    if ((k === "stroke" || k === "fill") && String(v).startsWith("var(")) n.style.setProperty(k, v);
    else n.setAttribute(k, v);
  }
  return n;
}

// ---------- formatting ----------
const MINUS = "\u2212";
const money = (v, d = 2) => v == null ? "—" :
  (v < 0 ? MINUS : "") + "$" + Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
const signedMoney = (v) => v == null ? "—" : (v > 0 ? "+" : v < 0 ? MINUS : "") + money(Math.abs(v));
const pct = (v, d = 2) => v == null ? "—" : (v > 0 ? "+" : v < 0 ? MINUS : "") + Math.abs(v).toFixed(d) + "%";
const num = (v, d = 2) => v == null ? "—" : (v < 0 ? MINUS : "") + Math.abs(v).toFixed(d);
const tone = (v) => v > 0 ? "up" : v < 0 ? "down" : "";
const arrow = (v) => v > 0 ? "▲ " : v < 0 ? "▼ " : "";
const compactMoney = (v) => Math.abs(v) >= 1e6 ? "$" + (v / 1e6).toFixed(2) + "M" : Math.abs(v) >= 1e4 ? "$" + (v / 1e3).toFixed(1) + "k" : "$" + v.toFixed(0);
function when(iso, withDate) {
  if (!iso) return "";
  const d = new Date(iso.replace(" ", "T"));
  if (isNaN(d)) return iso;
  const t = d.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
  return withDate ? d.toLocaleDateString("en-US", { month: "short", day: "numeric" }) + " · " + t : t;
}
const shortDate = (iso) => new Date(iso.replace(" ", "T")).toLocaleDateString("en-US", { month: "short", day: "numeric" });

// ---------- API ----------
async function api(path, opts = {}) {
  const res = await fetch(path, {
    ...opts,
    headers: { "Authorization": "Bearer " + token, "Content-Type": "application/json", ...(opts.headers || {}) },
  });
  if (res.status === 401) { showLogin("That access token was not accepted."); throw new Error("unauthorized"); }
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || res.statusText);
  return body;
}

// ---------- login ----------
function takeTokenFromUrl() {
  const m = location.hash.match(/token=([^&]+)/);
  const t = location.hash.match(/tab=([a-z]+)/);  // arriving from the other desk: open the same tab
  if (t && TABS.includes(t[1])) { tab = t[1]; sessionStorage.setItem("tab", tab); }
  if (m) {
    token = decodeURIComponent(m[1]);
    localStorage.setItem(TOKEN_KEY, token);
    history.replaceState(null, "", location.pathname); // keep the token out of history/bookmarks
  }
}
function showLogin(msg) {
  stopPolling();
  $("login").hidden = false;
  const e = $("login-error");
  e.hidden = !msg; e.textContent = msg || "";
}
$("login-form").addEventListener("submit", (ev) => {
  ev.preventDefault();
  let v = $("login-token").value.trim();
  const m = v.match(/token=([^&\s]+)/);
  if (m) v = decodeURIComponent(m[1]);
  token = v;
  localStorage.setItem(TOKEN_KEY, token);
  $("login").hidden = true;
  startPolling();
});

// ---------- tabs ----------
function setTab(name) {
  tab = name;
  sessionStorage.setItem("tab", name);
  for (const b of document.querySelectorAll(".tabbar button[data-tab]")) {
    if (b.dataset.tab === name) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  }
  // On a phone the less-used screens live under "More": light it up while one of them is open.
  const secondary = !!document.querySelector(`.tabbar button.secondary[data-tab="${name}"]`);
  $("nav-more").classList.toggle("on", secondary);
  for (const sec of document.querySelectorAll(".tab")) sec.hidden = sec.id !== "tab-" + name;
  lastCurveKey = "";
  if (state) render(state);
  if (name === "backtest") pollBacktest();
  if (name === "lab") Desk.pollLab();
  if (name === "academy") { Academy.poll(); Battle.poll(); }
  if (name === "kalshi") Kalshi.poll();
  if (name === "analysts") Analysts.poll();
  if (name === "consumer" || name === "housing") Desk.pollIntel();
  if (name === "home" && hqMode === "core") setTimeout(() => window.dispatchEvent(new Event("resize")), 0);
  window.scrollTo({ top: 0 });
}
for (const b of document.querySelectorAll(".tabbar button[data-tab]")) b.addEventListener("click", () => setTab(b.dataset.tab));
$("analysts-refresh").addEventListener("click", () => Analysts.poll(true));
$("nav-more").addEventListener("click", () => $("more-sheet").showModal());
for (const b of document.querySelectorAll("#more-sheet [data-go]")) b.addEventListener("click", () => { $("more-sheet").close(); setTab(b.dataset.go); });
const openHelp = () => { for (const d of document.querySelectorAll("dialog[open]")) d.close(); $("help-sheet").showModal(); };
$("help-btn").addEventListener("click", openHelp);
document.querySelector("#more-sheet [data-help]").addEventListener("click", openHelp);

// ---------- polling ----------
async function refresh() {
  try {
    state = await api("/api/state");
    setBanner(state.error ? "Desk problem: " + state.error : "");
    render(state);
  } catch (e) {
    if (e.message !== "unauthorized") setBanner("Can't reach the desk. Retrying… (" + e.message + ")");
  }
}
function startPolling() {
  stopPolling();
  refresh();
  pollTimer = setInterval(() => { if (document.visibilityState === "visible") refresh(); }, 2000);
}
function stopPolling() { if (pollTimer) clearInterval(pollTimer); pollTimer = null; }
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible" && token) refresh(); });
function setBanner(msg) { const b = $("banner"); b.hidden = !msg; b.textContent = msg; }

// ---------- render: shared ----------
function render(st) {
  const chip = $("account-chip");
  chip.className = "chip " + (st.account === "live" ? "live" : "paper");
  chip.textContent = st.account === "demo" ? "Demo · simulated" : st.account === "live" ? "Live account" : "Paper account";
  if (st.crypto) chip.textContent = (st.account === "live" ? "Crypto · live" : "Crypto paper") + " · UTC times";
  document.title = st.crypto ? "AI Desk · Crypto" : "AI Desk";
  $("clock").textContent = when(st.clock, true);
  const n = st.positions.length;
  $("pos-badge").hidden = n === 0;
  $("pos-badge").textContent = n;
  if (tab === "home") renderHome(st);
  else if (tab === "desk") { Desk.renderTerminal(st); Desk.loadBars(); }
  else if (tab === "agents") renderTeam(st);
  else if (tab === "activity") renderActivity(st);
}

// ---------- each desk's own money ----------
// Both desks trade one paper account, so the balance mixes them. Each desk reports its own
// result (/api/result) and the other desk's comes along with /api/peer.
const Results = { mine: null, other: null, otherMarket: null, at: 0, bal: null };
async function loadResults() {
  if (Date.now() - Results.at < 15000) return;
  Results.at = Date.now();
  try { Results.mine = await api("/api/result"); } catch { Results.mine = null; }
  try {
    const p = await api("/api/peer");
    Results.other = p.up ? p.result : null;
    Results.otherMarket = p.port ? p.other : null;
  } catch { Results.other = null; }
  try { Results.bal = await api("/api/balances"); } catch { Results.bal = null; }
}

// Four balances: stocks, crypto, Kalshi, and everything together.
function renderBalances() {
  const b = Results.bal, box = $("balances");
  if (!box) return;
  if (!b || b.error) { fill(box); return; }
  const tile = (name, v, sub, cls) => el("div", { class: "bal " + (cls || "") },
    el("div", { class: "bal-name" }, name), el("div", { class: "bal-v num" }, v == null ? "—" : money(v)),
    sub ? el("div", { class: "muted small" }, sub) : null);
  const k = b.kalshi;
  const out = b.stocks.outside && b.stocks.outside.length ? `incl. ${b.stocks.outside.join(", ")} (not the desk's)` : "cash + stocks";
  fill(box,
    tile("Stocks", b.stocks.balance, out),
    tile("Crypto", b.crypto.balance, b.crypto.balance ? "crypto held now" : "nothing held right now"),
    tile("Kalshi", k ? k.balance : null, k ? `${signedMoney(k.pnl)} since $${Math.round(k.start).toLocaleString()} · ${k.open_bets} bets open` : "not running"),
    tile("Total", b.total, "all three together", "total"));
}
const MARKET_NAME = { stocks: "Stocks", crypto: "Crypto" };
function deskName(st) { return st.crypto ? "crypto" : "stocks"; }

// ---------- plain-English helpers ----------
// One sentence that answers "how's it going?"
function glance(st) {
  const n = st.positions.length, t = st.trades_today;
  const v = Results.mine ? Results.mine.today : st.day_pnl;
  const who = Results.mine ? `The ${deskName(st)} desk is` : "";
  const day = who
    ? (v > 0 ? `${who} up ${money(v)} today` : v < 0 ? `${who} down ${money(-v)} today` : `${who} even today`)
    : (v > 0 ? `Up ${money(v)} today` : v < 0 ? `Down ${money(-v)} today` : "No gain or loss today");
  const trades = t ? `, ${t} trade${t === 1 ? "" : "s"} finished (${st.wins_today} won)` : ", no trades finished yet";
  const hold = n ? ` Holding ${n} position${n === 1 ? "" : "s"}: ${st.positions.map((p) => p.symbol).join(", ")}.` : " Not holding anything right now.";
  return day + trades + "." + hold;
}
// The performance monitor speaks statistics; say what it means.
function plainReason(r) {
  const m = /t\s*=\s*(-?[\d.]+)/.exec(r || "");
  if (!m) return r;
  const t = parseFloat(m[1]);
  return t >= 2 ? "Its results so far are strong enough that they're unlikely to be luck."
    : t > 0 ? "Its results so far lean positive but aren't proven yet."
    : "Its results so far aren't positive, so it stays careful.";
}
const EXIT_WHY = { stop: "Hit its stop (loss kept small)", target: "Hit its profit target", "end of day flat": "Closed at the end of the day",
  "trailing stop": "Trailing stop locked in the move", "time stop": "Closed: it wasn't going anywhere", flatten: "You closed it", "signal flip": "The team changed its mind" };
function plainExit(reason, r) {
  const base = EXIT_WHY[reason] || (reason ? reason[0].toUpperCase() + reason.slice(1) : "Closed");
  if (r == null) return base;
  return `${base} · ${r >= 0 ? "made" : "lost"} ${Math.abs(r).toFixed(1)}× what it risked`;
}
// "trending consensus, conviction 0.60" -> "The team agreed (60% sure) in a trending market"
function plainWhy(why) {
  const m = /(\w+) consensus, conviction ([\d.]+)/.exec(why || "");
  if (!m) return why;
  const mood = { trending: "a trending market", ranging: "a sideways market", volatile: "a jumpy market", mixed: "a mixed market" }[m[1]] || m[1] + " market";
  return `The team agreed (${Math.round(parseFloat(m[2]) * 100)}% sure) in ${mood}`;
}

function renderResults(st) {
  const r = Results.mine, mine = deskName(st);
  $("hero-label").textContent = `${MARKET_NAME[mine]} desk today`;
  if (!r) {  // not loaded yet: fall back to the account's day
    $("hero").textContent = signedMoney(st.day_pnl);
    $("hero").className = "hero";
    fill($("hero-sub"), el("span", { class: "muted" }, "whole account"));
  } else {
    $("hero").textContent = signedMoney(r.today);
    $("hero").className = "hero " + tone(r.today);
    const bits = [`${signedMoney(r.banked_today)} from finished trades`];
    if (r.open) bits.push(`${signedMoney(r.open)} on what it holds now`);
    fill($("hero-sub"), el("span", { class: "muted" }, bits.join(" · ")));
  }
  const col = (market, x, here) => el("div", { class: "dc" + (here ? " here" : "") },
    el("div", { class: "dc-name" }, MARKET_NAME[market] + (here ? " (this desk)" : "")),
    x ? el("div", { class: "dc-v " + tone(x.today) }, signedMoney(x.today), el("span", { class: "muted small" }, " today"))
      : el("div", { class: "dc-v muted" }, "not running"),
    x ? el("div", { class: "muted small" }, `${signedMoney(x.week || 0)} week · ${signedMoney(x.month || 0)} 30 days`) : null,
    x && x.month_win_rate != null ? el("div", { class: "muted small" }, `${Math.round(x.month_win_rate)}% won (30 days)`) : null);
  const cols = [col(mine, r, true)];
  if (Results.otherMarket) cols.push(col(Results.otherMarket, Results.other, false));
  if (st.crypto) cols.reverse();  // stocks always on the left
  fill($("desk-compare"), cols);
  $("acct-line").textContent = Results.otherMarket
    ? `Shared paper account (both desks): ${money(st.equity)} · ${signedMoney(st.day_pnl)} since its day began`
    : `Account balance: ${money(st.equity)}`;
  renderBalances();
}

// ---------- the command center (Home) ----------
const STEPS = [["watch", "Watch", "reads every bar"], ["agree", "Agree", "the team votes"], ["check", "Check", "risk guard"],
  ["trade", "Trade", "orders go out"], ["learn", "Learn", "grades itself"]];
function currentStep(st) {
  const ph = st.status.phase && st.status.phase.name, sc = st.team && st.team.scene;
  if (ph === "closed") return "learn";
  if (ph === "learning") return "watch";
  if (st.positions.length || ph === "closing") return "trade";
  if (sc && Math.abs(sc.consensus) >= (st.status.entry_threshold || 0.35) * 0.8) return sc.agreement >= (st.status.min_agreement || 0.6) ? "check" : "agree";
  return "watch";
}
function renderCommand(st) {
  const sc = st.team && st.team.scene, ph = st.status.phase;
  $("cmd-kicker").textContent = [st.account === "demo" ? "Demo" : st.status.capital === "live" ? (st.account === "live" ? "Real money" : "Paper money") : "Shadow mode",
    st.status.paused ? "paused" : st.status.killed ? "stopped" : (ph && ph.name === "closed") ? "market closed" : "running"].join(" · ");
  $("cmd-kicker").parentElement.classList.toggle("idle", !!(st.status.paused || st.status.killed || (ph && ph.name === "closed")));
  $("cmd-meta").textContent = [`watching ${st.status.symbols || st.watchlist.length}`, `holding ${st.positions.length} of ${st.status.max_positions}`,
    sc ? `${sc.regime} · ${sc.symbol}` : null].filter(Boolean).join("  ·  ");
  const r = Results.mine;
  const chip = (label, value, sub, cls) => el("div", { class: "cchip" }, el("div", { class: "cchip-k" }, label),
    el("div", { class: "cchip-v " + (cls || "") }, value), sub ? el("div", { class: "cchip-s" }, sub) : null);
  fill($("cmd-chips"),
    chip("Agreement", sc ? Math.round(sc.agreement * 100) + "%" : "—", `needs ${Math.round((st.status.min_agreement || 0.6) * 100)}%`),
    chip("Lean", sc ? (sc.consensus >= 0 ? "Buy " : "Sell ") + Math.abs(sc.consensus).toFixed(2) : "—", `acts at ${(st.status.entry_threshold || 0.35).toFixed(2)}`, sc ? tone(sc.consensus) : ""),
    chip("Win rate", r && r.month_win_rate != null ? Math.round(r.month_win_rate) + "%" : st.trades_today ? Math.round(100 * st.wins_today / st.trades_today) + "%" : "—", r && r.month_win_rate != null ? "last 30 days" : "today"));
  const cur = currentStep(st), at = STEPS.findIndex((x) => x[0] === cur);
  fill($("pipeline"), STEPS.map(([k, name, sub], i) => el("li", { class: i < at ? "done" : i === at ? "on" : "", "aria-current": i === at ? "step" : null },
    el("span", { class: "pip-n mono" }, String(i + 1).padStart(2, "0")), el("b", {}, name), el("span", { class: "pip-s" }, sub))));

  const stat = (label, value, sub, cls) => el("div", { class: "rstat" }, el("div", { class: "rstat-k" }, label),
    el("div", { class: "rstat-v mono " + (cls || "") }, value), el("div", { class: "rstat-s" }, sub));
  const finished = r ? r.trades_today : st.trades_today, won = r ? r.won_today : st.wins_today;
  fill($("rail-stats"),
    stat("Finished today", String(finished), won ? `${won} won` : "trades closed"),
    stat("Holding", `${st.positions.length}/${st.status.max_positions}`, st.positions.map((p) => p.symbol).join(", ") || "nothing yet"),
    stat("This week", r && r.week != null ? signedMoney(r.week) : "—", "banked", r ? tone(r.week) : ""),
    stat("30 days", r && r.month != null ? signedMoney(r.month) : "—", "banked", r ? tone(r.month) : ""));

  const s_ = st.status, held = st.positions.length;
  const rule = (state, name, detail) => el("li", { class: "g-" + state },
    el("span", { class: "g-dot", "aria-hidden": "true" }, state === "ok" ? "✓" : state === "wait" ? "…" : "!"),
    el("div", {}, el("b", {}, name), el("span", {}, detail)),
    el("span", { class: "sr-only" }, state === "ok" ? "passing" : state === "wait" ? "waiting" : "blocking"));
  const trading = ph && ph.name === "trading";
  fill($("guard"),
    rule("ok", "Most a trade can lose", `${((s_.risk_per_trade || 0.005) * 100).toFixed(1)}% of the account, set by its stop`),
    rule(s_.halted_today ? "block" : "ok", "Daily loss limit", s_.halted_today ? "hit: no new trades today" : `stops for the day at −${((s_.daily_loss_limit || 0.02) * 100).toFixed(0)}%`),
    rule(held >= s_.max_positions ? "wait" : "ok", "Room for a new trade", `${held} of ${s_.max_positions} positions in use`),
    rule(trading ? "ok" : "wait", "Trading window", ph ? ph.text : "—"),
    rule(s_.killed ? "block" : "ok", "Kill switch", s_.killed ? s_.kill_reason : `everything stops at −${((s_.max_drawdown || 0.1) * 100).toFixed(0)}% from the best`),
    weatherRule(rule, s_),
    rule(s_.paused ? "wait" : "ok", "You're in control", s_.paused ? "new trades paused by you" : "Controls below can pause or close everything"));

  spark($("hero-spark"), st.equity_curve.slice(-120).map((p) => p[1]));
  timeline($("timeline"), st);
  tape(st);
}
function canvasCtx(c) {
  const dpr = Math.min(2, devicePixelRatio || 1), w = c.clientWidth, h = c.clientHeight;
  if (!w || !h) return null;
  if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) { c.width = Math.round(w * dpr); c.height = Math.round(h * dpr); }
  const g = c.getContext("2d"); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, w, h);
  return [g, w, h];
}
const cssVar = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
function spark(c, vals) {
  const x = canvasCtx(c); if (!x || vals.length < 2) return;
  const [g, w, h] = x, lo = Math.min(...vals), hi = Math.max(...vals), span = hi - lo || 1;
  const up = vals.at(-1) >= vals[0], col = up ? cssVar("--good-text") || "#2fd15a" : cssVar("--bad-text") || "#f05a5b";
  const px = (i) => (i / (vals.length - 1)) * w, py = (v) => h - 4 - ((v - lo) / span) * (h - 8);
  const grad = g.createLinearGradient(0, 0, 0, h); grad.addColorStop(0, col + "55"); grad.addColorStop(1, col + "00");
  g.beginPath(); vals.forEach((v, i) => i ? g.lineTo(px(i), py(v)) : g.moveTo(0, py(v)));
  g.lineWidth = 2; g.strokeStyle = col; g.shadowColor = col; g.shadowBlur = 8; g.stroke(); g.shadowBlur = 0;
  g.lineTo(w, h); g.lineTo(0, h); g.closePath(); g.fillStyle = grad; g.fill();
}
function timeline(c, st) {
  const x = canvasCtx(c); if (!x) return;
  const [g, w, h] = x, pts = st.equity_curve;
  if (!pts.length) { g.fillStyle = cssVar("--text-secondary"); g.font = "12px system-ui"; g.fillText("Nothing yet today.", 12, h / 2); return; }
  const day = pts.at(-1)[0].slice(0, 10), today = pts.filter((p) => p[0].slice(0, 10) === day);
  const T0 = new Date(today[0][0].replace(" ", "T")).getTime(), T1 = Math.max(T0 + 60000, new Date(today.at(-1)[0].replace(" ", "T")).getTime());
  const vals = today.map((p) => p[1]), lo = Math.min(...vals), hi = Math.max(...vals), span = hi - lo || 1;
  const L = 8, R = 44, top = 30, bot = h - 18;
  const tx = (iso) => L + ((new Date(iso.replace(" ", "T")).getTime() - T0) / (T1 - T0)) * (w - L - R);
  const ty = (v) => bot - ((v - lo) / span) * (bot - top - 6);
  const blue = cssVar("--series-1") || "#338ced", mut = cssVar("--text-secondary") || "#8b98a9";
  g.strokeStyle = cssVar("--grid") || "#1c2430"; g.lineWidth = 1;
  g.font = "10px ui-monospace, Menlo, Consolas, monospace"; g.fillStyle = mut;
  for (let k = 0; k <= 4; k++) {
    const t = T0 + (k / 4) * (T1 - T0), xx = L + (k / 4) * (w - L - R);
    g.beginPath(); g.moveTo(xx, top - 6); g.lineTo(xx, bot); g.stroke();
    g.fillText(new Date(t).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" }), Math.min(xx, w - R - 40), h - 4);
  }
  const grad = g.createLinearGradient(0, top, 0, bot); grad.addColorStop(0, blue + "55"); grad.addColorStop(1, blue + "00");
  g.beginPath(); today.forEach((p, i) => i ? g.lineTo(tx(p[0]), ty(p[1])) : g.moveTo(tx(p[0]), ty(p[1])));
  g.lineWidth = 2; g.strokeStyle = blue; g.shadowColor = blue; g.shadowBlur = 10; g.stroke(); g.shadowBlur = 0;
  g.lineTo(tx(today.at(-1)[0]), bot); g.lineTo(tx(today[0][0]), bot); g.closePath(); g.fillStyle = grad; g.fill();
  const lastX = tx(today.at(-1)[0]), lastY = ty(vals.at(-1));
  g.fillStyle = blue; g.beginPath(); g.arc(lastX, lastY, 4, 0, 6.283); g.fill();
  g.fillStyle = cssVar("--text-primary") || "#fff"; g.font = "600 11px ui-monospace, Menlo, Consolas, monospace";
  g.fillText(String(st.trades_today), w - R + 8, lastY + 4);
  // trades as pins with labels, newest last; skip labels that would collide
  const evs = st.journal.filter((j) => j.time.slice(0, 10) === day && /^(ENTRY|EXIT)$/.test(j.event)).reverse();
  let lastLabel = -1e9;
  for (const j of evs) {
    const xx = tx(j.time); if (xx < L || xx > w - R + 2) continue;
    const exit = j.event === "EXIT", col = !exit ? cssVar("--series-2") || "#e0a63a" : j.net_pnl > 0 ? cssVar("--good-text") || "#2fd15a" : cssVar("--bad-text") || "#f05a5b";
    g.strokeStyle = col + "88"; g.beginPath(); g.moveTo(xx, top - 4); g.lineTo(xx, bot); g.stroke();
    g.fillStyle = col; g.beginPath(); g.arc(xx, top - 8, 3.5, 0, 6.283); g.fill();
    if (xx - lastLabel > 96) {
      lastLabel = xx; g.fillStyle = mut; g.font = "10px ui-monospace, Menlo, Consolas, monospace";
      const txt = exit ? `${j.symbol} ${j.net_pnl >= 0 ? "+" : "−"}$${Math.abs(j.net_pnl).toFixed(0)}` : `${j.symbol} ${j.qty > 0 ? "BUY" : "SHORT"}`;
      g.fillText(txt, Math.min(xx + 5, w - R - 70), top - 12);
    }
  }
}
let tapeKey = "";
function tape(st) {
  const items = st.watchlist.filter((w) => w.last != null);
  const key = items.map((w) => w.symbol + w.last).join();
  if (key === tapeKey) return; tapeKey = key;
  const row = () => items.map((w) => el("span", { class: "tp" }, el("b", {}, w.symbol), " ", el("span", { class: "mono" }, w.last.toFixed(2)), " ",
    el("span", { class: "mono " + tone(w.chg_pct) }, w.chg_pct == null ? "" : pct(w.chg_pct))));
  fill($("tape-run"), row(), row());  // twice, so the loop is seamless
  $("tape").hidden = !items.length;
}

// ---------- render: home ----------
function renderHome(st) {
  if (hqMode === "city") {
    CITY3D.update(st);
    cityExtras();
  } else if (hqMode === "core") {
    HQ3D.update(st);
    const sym = st.team.scene && st.team.scene.symbol;
    if (sym && Date.now() - lastHoloFetch > 4000) {
      lastHoloFetch = Date.now();
      api("/api/bars?symbol=" + encodeURIComponent(sym) + "&n=60").then((d) => {
        HQ3D.setBars(d);
        const b = d.bars || [], c = b.length ? b.at(-1)[4] : null, o = b.length ? b[0][1] : null;
        if (c != null) $("weather").textContent = `${WEATHER[d.regime] || d.regime || ""} · ${d.symbol} ${c.toFixed(2)} ${o ? pct(100 * (c / o - 1)) : ""}`;
      }).catch(() => {});
    }
  } else HQ.update(st);
  renderComms(st);
  const scn = st.team.scene;
  $("weather").textContent = scn ? `${WEATHER[scn.regime]} · ${scn.symbol}` : "";
  const sc = $("status-card");
  const live = st.status.capital === "live";
  const flags = [];
  if (st.status.killed) flags.push(el("span", { class: "flag" }, "⛔ Kill switch: " + st.status.kill_reason));
  if (st.status.halted_today) flags.push(el("span", { class: "flag" }, "⚠ Daily loss limit hit: done for today"));
  if (st.status.paused) flags.push(el("span", { class: "flag neutral" }, "⏸ New trades paused"));
  for (const [sym, q] of Object.entries(st.status.hands_off || {}))
    flags.push(el("span", { class: "flag neutral" }, `✋ ${sym}: ${q} shares already held outside this desk, so it won't trade ${sym}`));
  for (const e of st.status.order_errors || []) flags.push(el("span", { class: "flag" }, "⚠ Order rejected · " + e));
  fill(sc,
    el("div", { class: "pill " + (live ? "live" : "paper") },
      el("span", { class: "dot " + (live ? "good" : "paper"), "aria-hidden": "true" }),
      live ? ({ live: "Trading real money", paper: "Trading with paper money", demo: "Trading pretend money (demo)" })[st.account]
           : "Shadow mode: writing trades down, not placing them"),
    el("p", { class: "glance" }, glance(st)),
    st.status.capital_reason ? el("div", { class: "muted small", title: st.status.capital_reason }, plainReason(st.status.capital_reason)) : null,
    st.status.phase ? el("div", { class: "phase " + st.status.phase.name },
      ({ learning: "👀 ", trading: "▶ ", closing: "⏳ ", closed: "🌙 " })[st.status.phase.name] + st.status.phase.text) : null,
    st.status.symbols ? el("div", { class: "muted small" }, `Watching ${st.status.symbols} stocks · up to ${st.status.max_positions} held at once`) : null,
    flags.length ? el("div", { class: "flags" }, flags) : null,
  );

  renderResults(st);
  loadResults().then(() => { if (tab === "home") { renderResults(st); renderCommand(st); } });
  renderCommand(st);

  const kpi = (label, value, sub, cls) => el("div", { class: "kpi" },
    el("div", { class: "label" }, label), el("div", { class: "v " + (cls || "") }, value), el("div", { class: "s" }, sub));
  fill($("kpis"), 
    kpi("Since the start", pct(st.total_return_pct), "whole account", tone(st.total_return_pct)),
    kpi("Dip from best", pct(-st.drawdown_pct), "below its highest point", st.drawdown_pct > 0 ? "down" : ""),
    kpi("Trading costs", money(st.costs), "price gaps and fees, all time"),
    kpi("Trades today", String(st.trades_today), st.trades_today ? st.wins_today + " won" : "none finished yet"),
  );

  const key = st.equity_curve.length + ":" + (st.equity_curve.at(-1) || []).join();
  if (key !== lastCurveKey && !chartBusy) {
    lastCurveKey = key;
    lineChart($("equity-chart"), st.equity_curve, { baseline: st.start_equity, baselineLabel: "Start" });
    $("chart-caption").textContent = st.equity_curve.length ? "since " + shortDate(st.equity_curve[0][0]) : "";
    equityTable($("equity-table").querySelector("div"), st.equity_curve);
  }
  renderControls(st);
}

function renderControls(st) {
  const c = $("controls");
  const paused = st.status.paused, paper = st.status.force_paper;
  fill(c, 
    el("button", { class: "btn" + (paused ? " on" : ""), onclick: () => control(paused ? "resume" : "pause") },
      paused ? "Resume new trades" : "Pause new trades"),
    el("button", { class: "btn" + (paper ? " on" : ""), onclick: () => control(paper ? "allow_live" : "paper") },
      paper ? "Let the monitor decide" : "Switch to shadow mode"),
    el("button", {
      class: "btn danger", disabled: st.positions.length === 0 ? true : null,
      onclick: () => confirmThen("Close all positions?",
        `This closes ${st.positions.length} open position(s) at market and pauses new trades.`, () => control("flatten")),
    }, "✕ Close all positions"),
  );
}

async function control(action) {
  try {
    state = await api("/api/control", { method: "POST", body: JSON.stringify({ action }) });
    lastCurveKey = "";
    render(state);
  } catch (e) { if (e.message !== "unauthorized") setBanner("Command failed: " + e.message); }
}

function confirmThen(title, body, fn) {
  const d = $("confirm");
  $("confirm-title").textContent = title;
  $("confirm-body").textContent = body;
  d.returnValue = "";
  d.onclose = () => { if (d.returnValue === "ok") fn(); };
  d.showModal();
}

// ---------- chart ----------
function niceTicks(min, max, count) {
  if (min === max) { min -= 1; max += 1; }
  const raw = (max - min) / count;
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((x) => x >= raw);
  const lo = Math.floor(min / step) * step, hi = Math.ceil(max / step) * step;
  const ticks = [];
  for (let v = lo; v <= hi + step / 2; v += step) ticks.push(+v.toFixed(10));
  return ticks;
}

function lineChart(box, pts, opts = {}) {
  if (window.Chart3D && Chart3D.ok) {
    return Chart3D.line(box, [{ pts, color: "--series-1" }], { ...opts, fmt: opts.fmt || ((v) => money(v, 0)), xfmt: opts.xfmt || shortDate });
  }
  fill(box);
  const W = box.clientWidth || 320, H = box.clientHeight || 200;
  const m = { l: 48, r: 8, t: 10, b: 24 };
  const pw = W - m.l - m.r, ph = H - m.t - m.b;
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "img" });
  box.append(svg);
  if (!pts.length) {
    const t = s("text", { x: W / 2, y: H / 2, "text-anchor": "middle", class: "empty" });
    t.textContent = "Waiting for the first bars…";
    svg.append(t);
    return;
  }
  const vals = pts.map((p) => p[1]);
  const lo = Math.min(...vals, opts.baseline ?? Infinity), hi = Math.max(...vals, opts.baseline ?? -Infinity);
  const ticks = niceTicks(lo, hi, 3);
  const y0 = ticks[0], y1 = ticks.at(-1);
  const x = (i) => m.l + (pts.length === 1 ? pw / 2 : (i / (pts.length - 1)) * pw);
  const y = (v) => m.t + ph - ((v - y0) / (y1 - y0)) * ph;
  svg.setAttribute("aria-label", opts.label ? `${opts.label} from ${opts.fmt(vals[0])} to ${opts.fmt(vals.at(-1))}`
    : `Equity from ${money(vals[0], 0)} to ${money(vals.at(-1), 0)}`);

  const grid = s("g", { class: "grid" }), axis = s("g", { class: "axis" });
  for (const t of ticks) {
    grid.append(s("line", { x1: m.l, x2: W - m.r, y1: y(t), y2: y(t) }));
    const lbl = s("text", { x: m.l - 6, y: y(t) + 4, "text-anchor": "end" });
    lbl.textContent = (opts.fmt || compactMoney)(t);
    axis.append(lbl);
  }
  const idxs = pts.length > 2 ? [0, Math.floor((pts.length - 1) / 2), pts.length - 1] : [0, pts.length - 1];
  for (const [k, i] of idxs.entries()) {
    const lbl = s("text", { x: x(i), y: H - 6, "text-anchor": k === 0 ? "start" : k === idxs.length - 1 ? "end" : "middle" });
    lbl.textContent = (opts.xfmt || shortDate)(pts[i][0]);
    axis.append(lbl);
  }
  svg.append(grid, axis);

  if (opts.baseline != null) {
    svg.append(s("line", { class: "baseline", x1: m.l, x2: W - m.r, y1: y(opts.baseline), y2: y(opts.baseline) }));
    const bl = s("text", { class: "baseline-label", x: m.l + 4, y: y(opts.baseline) - 5 });
    bl.textContent = opts.baselineLabel || "";
    svg.append(bl);
  }
  svg.append(s("path", { class: "series", d: pts.map((p, i) => (i ? "L" : "M") + x(i).toFixed(1) + "," + y(p[1]).toFixed(1)).join("") }));
  svg.append(s("circle", { class: "end-dot", cx: x(pts.length - 1), cy: y(vals.at(-1)), r: 4 }));

  // crosshair + tooltip (touch and mouse)
  const hair = s("line", { class: "crosshair", y1: m.t, y2: m.t + ph, visibility: "hidden" });
  const dot = s("circle", { class: "hover-dot", r: 5, visibility: "hidden" });
  svg.append(hair, dot);
  const tip = el("div", { class: "tooltip", hidden: true });
  box.append(tip);
  let hideTimer = null;
  const show = (ev) => {
    chartBusy = true;
    clearTimeout(hideTimer);
    const r = svg.getBoundingClientRect();
    const px = (ev.clientX - r.left) * (W / r.width);
    const i = Math.max(0, Math.min(pts.length - 1, Math.round(((px - m.l) / pw) * (pts.length - 1))));
    const cx = x(i), cy = y(pts[i][1]);
    hair.setAttribute("x1", cx); hair.setAttribute("x2", cx); hair.setAttribute("visibility", "visible");
    dot.setAttribute("cx", cx); dot.setAttribute("cy", cy); dot.setAttribute("visibility", "visible");
    const chg = pts[i][1] - (opts.baseline ?? pts[0][1]);
    fill(tip, el("b", {}, opts.fmt ? opts.fmt(pts[i][1]) : money(pts[i][1])), el("br"),
      el("span", {}, opts.fmt ? (opts.xfmt || shortDate)(pts[i][0]) : when(pts[i][0], true) + " · " + signedMoney(chg)));
    tip.hidden = false;
    const tw = tip.offsetWidth;
    tip.style.left = Math.max(0, Math.min(W - tw, (cx / W) * r.width - tw / 2)) + "px";
    tip.style.top = Math.max(-8, (cy / H) * r.height - 58) + "px";
  };
  const hide = (delay) => {
    hideTimer = setTimeout(() => {
      hair.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden");
      tip.hidden = true; chartBusy = false;
    }, delay);
  };
  svg.addEventListener("pointerdown", show);
  svg.addEventListener("pointermove", show);
  // Touch fires pointerleave right after pointerup; only a mouse should hide on leave.
  svg.addEventListener("pointerleave", (e) => { if (e.pointerType === "mouse") hide(0); });
  svg.addEventListener("pointerup", (e) => hide(e.pointerType === "mouse" ? 0 : 1800));
  svg.addEventListener("pointercancel", () => hide(0));
}

function equityTable(box, pts) {
  const byDay = new Map();
  for (const [t, v] of pts) byDay.set(t.slice(0, 10), v);
  const rows = [...byDay.entries()].slice(-30).reverse();
  const withChg = rows.map(([d, v], i) => [d, v, rows[i + 1] ? v - rows[i + 1][1] : null]);
  fill(box, el("table", {},
    el("thead", {}, el("tr", {}, el("th", {}, "Day"), el("th", { class: "r" }, "Close"), el("th", { class: "r" }, "Change"))),
    el("tbody", {}, withChg.map(([d, v, c]) => el("tr", {},
      el("td", {}, shortDate(d)), el("td", { class: "r" }, money(v)),
      el("td", { class: "r " + tone(c) }, c == null ? "—" : signedMoney(c)))))));
}

// ---------- render: heroes ----------
const WEATHER = { trending: "☀ Trending", ranging: "〜 Calm range", volatile: "⚡ Storm", mixed: "⛅ Mixed skies" };
const heroById = (st, id) => st.team.heroes.find((h) => h.id === id);

function renderComms(st) {
  fill($("comms"), st.comms.slice(0, 5).map((c) => {
    const h = heroById(st, c.hero);
    return el("li", { class: "comm " + c.kind },
      h ? HQ.avatar(h, 26) : el("span"),
      el("div", {}, el("b", {}, h ? h.name : c.hero), " ", el("span", {}, c.text)),
      el("time", {}, when(c.time)));
  }));
  if (!st.comms.length) fill($("comms"), el("li", { class: "muted small" }, "Radio silence. The team is warming up."));
}

function powerMeter(h, wmax) {
  return el("div", { class: "meter", role: "img", "aria-label": `power ${h.power}×` },
    el("div", { class: "fill", style: `width:${(h.power / wmax) * 100}%;background:${HQ.heroColor(h)}` }),
    el("div", { class: "tick", style: `left:${(1 / wmax) * 100}%` }));
}

function openHero(h) {
  const st = state, wmax = st.weight_range[1];
  const fresh = heroById(st, h.id) || h;
  fill($("hero-sheet-body"),
    el("div", { class: "sheet-head" }, HQ.avatar(fresh, 64),
      el("div", {}, el("h2", { id: "hero-sheet-name", tabindex: "-1" }, fresh.name), el("div", { class: "muted" }, fresh.title),
        el("span", { class: "chip mood" }, fresh.mood))),
    el("p", {}, fresh.personality),
    el("blockquote", { class: "thought" }, "“" + fresh.thought + "”"),
    fresh.power != null ? el("div", { class: "sheet-stat" },
      el("div", { class: "kv" }, el("span", {}, "Power (learned weight)"), el("span", {}, fresh.power.toFixed(2) + "×"),
        el("span", {}, "Track record (avg edge)"), el("span", {}, (fresh.edge >= 0 ? "+" : MINUS) + Math.abs(fresh.edge).toFixed(3))),
      powerMeter(fresh, wmax),
      el("p", { class: "muted small" }, "Power rises when this hero's calls come true and falls when they don't. The tick marks 1×.")) : null,
    el("div", { class: "brain-box" }, el("b", {}, "🛰 Second brain (Gemini)"),
      el("p", {}, fresh.brain.insight || (fresh.brain.status === "not needed" ? "This hero works from the desk's own numbers." :
        st.research.available ? "No research yet (" + st.research.status + ")."
          : "Not connected yet. Add a free Gemini API key to switch it on (see the README)."))),
    el("p", { class: "muted small" }, "Master goal: " + st.team.goal));
  const sheet = $("hero-sheet");
  sheet.showModal();
  sheet.scrollTop = 0; // showModal focuses the Close button, which scrolls to the bottom
  $("hero-sheet-name").focus({ preventScroll: true });
}

function renderTeam(st) {
  $("goal").textContent = "Master goal: " + st.team.goal;
  const wmax = st.weight_range[1];
  fill($("roster"), st.team.heroes.map((h) => el("button", { class: "hero-card", onclick: () => openHero(h),
    style: `--hero:${HQ.heroColor(h)}` },
    el("div", { class: "hero-top" }, HQ.avatar(h, 44),
      el("div", { class: "hero-id" }, el("b", {}, h.name), el("span", { class: "muted small" }, `Tier ${h.tier} · ${h.title}`)),
      el("span", { class: "chip mood" }, (h.direction > 0 ? "▲ " : h.direction < 0 ? "▼ " : "") + h.mood)),
    el("p", { class: "thought" }, "“" + h.thought + "”"),
    h.power != null ? powerMeter(h, wmax) : null,
    el("div", { class: "brain " + (h.brain.linked ? "on" : "") }, "🛰 " + (h.brain.insight || "Second brain: " + h.brain.status)))));

  const rs = st.research;
  fill($("research"),
    el("p", { class: "muted small" }, rs.available
      ? "Gemini's free tier researches every symbol for every hero in one request. Research can only block or shrink trades, never add risk."
      : "Not connected yet. Add a free Gemini API key (see the README) to give every hero a research second brain."),
    el("div", { class: "kv" },
      el("span", {}, "Status"), el("span", {}, rs.status),
      el("span", {}, "Model"), el("span", {}, rs.model || "auto"),
      el("span", {}, "Free requests used today"), el("span", {}, `${rs.used_today} / ${rs.max_per_day}`),
      el("span", {}, "Cost"), el("span", {}, "$0 (free tier)")),
    rs.notes.map((n) => el("div", { class: "note-card" },
      el("div", { class: "card-head" }, el("b", {}, n.symbol),
        el("span", { class: "chip " + (n.risk_flag === "none" ? "" : "live") },
          n.risk_flag === "avoid" ? "⛔ avoid today" : n.risk_flag === "elevated" ? "⚠ elevated risk" : "✓ no event risk")),
      el("p", { class: "small" }, n.summary || "No news found."),
      n.catalysts.length ? el("ul", { class: "small muted" }, n.catalysts.map((c) => el("li", {}, c))) : null)));

  const mo = st.monitor, lo = -3, hi = 3;
  const at = (v) => ((Math.max(lo, Math.min(hi, v)) - lo) / (hi - lo)) * 100;
  fill($("monitor"),
    el("p", { class: "muted small" }, `Real money is authorized when the t-score reaches ${mo.resume_t}, and withdrawn at ${mo.pause_t} or below.`),
    el("div", { class: "meter", role: "img", "aria-label": `t-score ${mo.t}` },
      el("div", { class: "tick", style: `left:${at(mo.pause_t)}%` }),
      el("div", { class: "tick", style: `left:${at(mo.resume_t)}%` }),
      el("div", { class: "marker", style: `left:${at(mo.t ?? 0)}%` })),
    el("div", { class: "scale" }, el("span", {}, "−3"), el("span", {}, "paper ← 0"), el("span", {}, mo.resume_t + " → live"), el("span", {}, "+3")),
    el("div", { class: "kv", style: "margin-top:14px" },
      el("span", {}, "t-score"), el("span", {}, num(mo.t)),
      el("span", {}, "Avg result per trade (after costs)"), el("span", {}, (mo.expectancy_r >= 0 ? "+" : MINUS) + Math.abs(mo.expectancy_r).toFixed(3) + "R"),
      el("span", {}, "Trades in window"), el("span", {}, `${mo.n}`),
      el("span", {}, "Real-money trades"), el("span", {}, String(st.trades_total)),
      el("span", {}, "Paper trades"), el("span", {}, String(st.paper_trades_total))));

  const rejs = Object.entries(st.rejections);
  fill($("rejections"), rejs.length
    ? el("div", { class: "kv" }, rejs.flatMap(([k, v]) => [el("span", {}, k), el("span", {}, v.toLocaleString())]))
    : el("p", { class: "muted" }, "Nothing blocked yet."));
}

// ---------- render: activity ----------
function describe(e) {
  const paper = e.event.startsWith("SHADOW");
  const tag = paper ? " (written down only)" : "";
  if (e.event.endsWith("ENTRY")) {
    const long = e.qty > 0;
    return { kind: "entry", ico: long ? "↗" : "↘", title: `${long ? "Bought" : "Sold short"} ${Math.abs(e.qty)} ${e.symbol} at $${Number(e.price).toFixed(2)}${tag}`, why: plainWhy(e.why) };
  }
  if (e.event.endsWith("EXIT")) {
    return { kind: "exit", ico: e.net_pnl > 0 ? "✓" : "✕", title: `${e.net_pnl > 0 ? "Won" : "Lost"} on ${e.symbol}${tag}`, why: plainExit(e.reason, e.r), amt: e.net_pnl };
  }
  if (e.event === "VETO") return { kind: "other", ico: "⛔", title: `Research advisor blocked ${e.symbol}`, why: e.why };
  if (e.event === "OPERATOR") {
    const names = { pause: "You paused new trades", resume: "You resumed trading", paper: "You switched to shadow mode",
      allow_live: "You handed capital decisions back to the monitor", flatten: `You closed all positions (${e.closed})` };
    return { kind: "other", ico: "⚙", title: names[e.action] || e.action };
  }
  return { kind: "other", ico: "•", title: e.event + " " + e.symbol };
}
let feedFilter = "all", feedShown = 40;
for (const b of document.querySelectorAll("#feed-filter button")) b.addEventListener("click", () => {
  feedFilter = b.dataset.f; feedShown = 40;
  for (const o of document.querySelectorAll("#feed-filter button")) { o.classList.toggle("on", o === b); o.setAttribute("aria-selected", String(o === b)); }
  if (state) renderActivity(state);
});
const dayLabel = (iso) => new Date(String(iso).replace(" ", "T")).toLocaleDateString("en-US", { weekday: "long", month: "short", day: "numeric" });
function renderActivity(st) {
  const feed = $("feed");
  let rows = st.journal.map((e) => ({ e, d: describe(e) }));
  if (feedFilter !== "all") rows = rows.filter(({ d }) => d.kind === "exit" && (feedFilter === "closed" || (feedFilter === "wins" ? d.amt > 0 : d.amt <= 0)));
  if (!rows.length) { fill(feed, el("p", { class: "muted card" }, st.journal.length ? "Nothing matches this filter yet." : "No activity yet. Trades show up here as they happen.")); return; }
  const total = rows.length;
  rows = rows.slice(0, feedShown);
  const days = [];
  for (const r of rows) {
    const k = String(r.e.time).slice(0, 10);
    if (!days.length || days.at(-1).k !== k) days.push({ k, rows: [] });
    days.at(-1).rows.push(r);
  }
  fill(feed, days.map((g) => {
    const closed = g.rows.filter((r) => r.d.kind === "exit");
    const pnl = closed.reduce((a, r) => a + r.d.amt, 0);
    return el("section", { class: "feed-day" },
      el("div", { class: "feed-day-head" }, el("b", {}, dayLabel(g.rows[0].e.time)),
        closed.length ? el("span", { class: "small" }, `${closed.length} finished · `, el("b", { class: tone(pnl) }, signedMoney(pnl))) : null),
      el("ul", { class: "feed" }, g.rows.map(({ e, d }) => el("li", { class: "ev-" + d.kind },
        el("div", { class: "ev-ico", "aria-hidden": "true" }, d.ico),
        el("div", {}, el("div", { class: "ev-title" }, d.title), d.why ? el("div", { class: "ev-why" }, d.why) : null),
        el("div", { style: "text-align:right" },
          d.amt != null ? el("div", { class: "ev-amt " + tone(d.amt) }, signedMoney(d.amt)) : null,
          el("div", { class: "ev-time" }, when(e.time)))))));
  }), total > feedShown ? el("button", { type: "button", class: "btn feed-more", onclick: () => { feedShown += 60; renderActivity(st); } },
    `Show more (${total - feedShown} older)`) : null);
}

// ---------- backtest ----------
const form = $("bt-form");
for (const inp of form.querySelectorAll("input[type=range]")) {
  const out = $("o-" + inp.name);
  const upd = () => { out.textContent = inp.name === "trend_strength" ? (+inp.value).toFixed(1) : inp.value; };
  inp.addEventListener("input", upd); upd();
}
form.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = new FormData(form);
  const body = { days: +f.get("days"), symbols: +f.get("symbols"), trend_strength: +f.get("trend_strength"),
    seed: +f.get("seed"), monitor: f.get("monitor") === "on" };
  try { await api("/api/backtest", { method: "POST", body: JSON.stringify(body) }); pollBacktest(); }
  catch (e) { if (e.message !== "unauthorized") fill($("bt-result"), el("p", { class: "error" }, e.message)); }
});
let btTimer = null;
async function pollBacktest() {
  clearTimeout(btTimer);
  let j;
  try { j = await api("/api/backtest"); } catch { return; }
  const box = $("bt-result");
  $("bt-run").disabled = j.status === "running";
  if (j.status === "running") {
    fill(box, el("div", { class: "card", style: "display:flex;gap:12px;align-items:center" },
      el("div", { class: "spinner", role: "status", "aria-label": "Running" }), "Running backtest…"));
    if (tab === "backtest") btTimer = setTimeout(pollBacktest, 1000);
  } else if (j.status === "error") {
    fill(box, el("div", { class: "card error" }, "Backtest failed: " + j.error));
  } else if (j.status === "done") {
    const m = j.result.metrics;
    const kpi = (label, value, cls) => el("div", { class: "kpi" }, el("div", { class: "label" }, label), el("div", { class: "v " + (cls || "") }, value));
    const chart = el("div", { class: "chart" });
    fill(box, 
      el("div", { class: "kpi-grid" },
        kpi("Net return", pct(m.total_return_pct), tone(m.total_return_pct)),
        kpi("Buy & hold", pct(m.buy_and_hold_return_pct), tone(m.buy_and_hold_return_pct)),
        kpi("Max drawdown", pct(-m.max_drawdown_pct), m.max_drawdown_pct > 0 ? "down" : ""),
        kpi("Sharpe", num(m.sharpe)),
        kpi("Real trades", String(m.trades)),
        kpi("Win rate", m.win_rate_pct == null ? "—" : m.win_rate_pct + "%"),
        kpi("Profit per $1 costs", num(m.profit_per_dollar_of_costs) + "×", tone(m.profit_per_dollar_of_costs)),
        kpi("Paper trades", String(m.shadow_trades))),
      el("div", { class: "card" }, el("h2", {}, "Equity"), chart,
        el("p", { class: "muted small note" },
          `${j.params.days} days · ${j.params.symbols} symbols · trend ${j.params.trend_strength} · seed ${j.params.seed} · monitor ${j.params.monitor ? "on" : "off"}. ` +
          `Costs paid ${money(m.total_costs)}. Paper trades kept ${signedMoney(m.shadow_net_pnl)} off the account.`)));
    lineChart(chart, j.result.equity_curve, { baseline: m.start_equity, baselineLabel: "Start" });
  } else {
    fill(box);
  }
}

// ---------- slower polls for the Lab and market-intel pages ----------
setInterval(() => {
  if (document.visibilityState !== "visible" || !token) return;
  if (tab === "lab") Desk.pollLab();
}, 3000);
setInterval(() => {
  if (document.visibilityState === "visible" && token && (tab === "consumer" || tab === "housing")) Desk.pollIntel();
}, 30000);
for (const b of document.querySelectorAll("[data-refresh-intel]")) b.addEventListener("click", () => Desk.pollIntel(true));
$("lab-run").addEventListener("click", () => Desk.startLab());

// ---------- theme ----------
$("theme-btn").addEventListener("click", () => {
  const t = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = t;
  localStorage.setItem("ai-desk-theme", t);
  lastCurveKey = "";
  dispatchEvent(new Event("theme-change"));
  if (state) render(state);
});

// ---------- 3D / flat charts ----------
function syncViewBtn() {
  const b = $("view-btn"), ok = window.Chart3D && Chart3D.ok;
  b.hidden = !ok; if (!ok) return;
  const on = Chart3D.is3d(); b.setAttribute("aria-pressed", String(on)); b.textContent = on ? "3D" : "Flat";
}
$("view-btn").addEventListener("click", () => { if (window.Chart3D) { Chart3D.setMode(!Chart3D.is3d()); syncViewBtn(); } });
addEventListener("chart3d-ready", () => { syncViewBtn(); lastCurveKey = ""; if (state) render(state); });
if (window.Chart3D) syncViewBtn(); else $("view-btn").hidden = true;

// ---------- Hero HQ: the city, the 3D core, or the flat 2D team ----------
const HQ_MODES = { city: "City", core: "Core", "2d": "2D" };
const HQ_HELP = {
  city: "Every agent has a building. A green or red beam from a roof means that hero is calling buy or sell. A win fires a gold ring, a loss a red ripple. Drag to orbit, scroll or pinch to zoom, double tap to reset, and tap a building to open it.",
  core: $("hq-legend").textContent,
  "2d": "Each character is a hero on the team, and their messages pop up beside them. Tap a hero to meet them.",
};
let hqMode = "2d", lastHoloFetch = 0, lastExtras = 0;
const hqWorks = (mode) => mode === "2d" || !!((mode === "city" ? window.CITY3D : window.HQ3D)?.supported());

// Kalshi, the watchdog and the analyst desks change slowly: once a minute is plenty.
function cityExtras() {
  if (document.hidden || tab !== "home" || !token || Date.now() - lastExtras < 60000) return;
  lastExtras = Date.now();
  const send = async (key, path, pick = (r) => r) => {
    try { window.CITY3D.setExtras({ [key]: pick(await api(path)) }); } catch { /* the city works without it */ }
  };
  send("kalshi", "/api/kalshi");
  send("crowd", "/api/crowd");
  send("advisors", "/api/intel", (r) => r.advisors);
  send("peer", "/api/peer");
}

// A tap in the city: a hero's profile, or the screen behind that building.
const CITY_TABS = { kalshi: "kalshi", "analyst-housing": "housing", "analyst-trend": "analysts", "analyst-market": "analysts",
  "analyst-invest": "analysts", watchdog: "analysts", academy: "academy" };
function cityPick(id) {
  if (id === "desk-stocks" || id === "desk-crypto") return MarketSwitch.openDesk(id.slice(5));
  if (CITY_TABS[id]) return setTab(CITY_TABS[id]);
  const h = state && heroById(state, id);
  if (h) openHero(h);
}

function mountMode(mode) {
  if (!hqWorks(mode)) return false;
  if (mode === "2d") { HQ.mount($("hq"), openHero); return true; }
  try { return mode === "city" ? window.CITY3D.mount($("hq"), cityPick) : window.HQ3D.mount($("hq"), openHero); }
  catch (e) { console.warn(`${mode} view failed to start`, e); $("hq").replaceChildren(); $("hq").classList.remove("city-sky"); return false; }
}
function mountHQ(saved) {
  const want = saved in HQ_MODES ? saved : "city";  // nothing saved, or the old "3d"
  const order = Object.keys(HQ_MODES);
  hqMode = order.slice(order.indexOf(want)).find(mountMode);
  const usable = order.filter(hqWorks);
  const next = usable[(usable.indexOf(hqMode) + 1) % usable.length];
  const btn = $("hq-mode");
  btn.textContent = "View: " + HQ_MODES[hqMode];
  btn.title = `Switch to the ${HQ_MODES[next]} view`;
  btn.dataset.next = next;
  btn.hidden = usable.length < 2;
  $("hq-reset").hidden = hqMode === "2d";
  $("hq").classList.toggle("is3d", hqMode === "core");
  $("cmd").classList.toggle("city", hqMode === "city");  // the city sits between the header and the controls
  $("hq-legend").textContent = HQ_HELP[hqMode];
  if (state && tab === "home") renderHome(state);
}
$("hq-mode").addEventListener("click", () => {
  localStorage.setItem("hq-mode", $("hq-mode").dataset.next);
  location.reload(); // a clean swap of renderers
});
$("hq-reset").addEventListener("click", () => (hqMode === "city" ? window.CITY3D : window.HQ3D)?.resetView());

// ---------- boot ----------
window.addEventListener("resize", () => { lastCurveKey = ""; if (state && tab === "home") renderHome(state); });
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
mountHQ(localStorage.getItem("hq-mode"));
Desk.setupIndicators();
if (!localStorage.getItem("ai-desk-welcomed")) $("welcome").hidden = false;
$("welcome-ok").addEventListener("click", () => { localStorage.setItem("ai-desk-welcomed", "1"); $("welcome").hidden = true; });
takeTokenFromUrl();
setTab(tab);
if (token) startPolling(); else showLogin();


// ---- Account overview sheet: top earners and losers, day / week / month, with charts ----
const PERIOD_KEYS = ["day", "week", "month"];
let perfData = null, perfPeriod = "month";

function perfList(rows, total, emptyText) {
  if (!rows.length) return el("p", { class: "muted small perf-empty" }, emptyText);
  const big = Math.max(...rows.map((r) => Math.abs(r.pnl)), 1e-9);
  return el("ol", { class: "perf-list" }, rows.map((r, i) =>
    el("li", {},
      el("span", { class: "perf-rank" }, String(i + 1)),
      el("span", { class: "perf-sym" }, r.symbol),
      el("span", { class: "perf-bar" }, el("i", { class: r.pnl >= 0 ? "up" : "down", style: `width:${Math.max(4, 100 * Math.abs(r.pnl) / big)}%` })),
      el("span", { class: "perf-pnl " + tone(r.pnl) }, signedMoney(r.pnl)),
      el("span", { class: "perf-meta muted" }, `${r.trades} trade${r.trades === 1 ? "" : "s"} · ${r.wins} won`),
    )));
}

function perfSection(title, kind, d) {
  return el("section", { class: "perf-section" },
    el("h3", {}, title),
    PERIOD_KEYS.map((k) => {
      const p = d.periods[k];
      return el("div", { class: "perf-period" },
        el("div", { class: "perf-period-head" }, el("b", {}, p.label),
          el("span", { class: "muted small" }, p.trades ? `${p.trades} closed trades · net ${signedMoney(p.total)}` : "no closed trades")),
        perfList(p[kind], p.total, kind === "earners" ? "No winning stocks in this period." : "No losing stocks in this period."));
    }));
}

function perfBarsChart(box, rows) {
  // Profit by stock for the chosen period: 3D bars, green above zero, red below.
  fill(box);
  if (!rows.length) { box.append(el("p", { class: "muted small perf-empty" }, "No closed trades in this period.")); return; }
  const big = Math.max(...rows.map((r) => Math.abs(r.pnl)), 1e-9);
  box.append(el("div", { class: "perf-bars3d", role: "img", "aria-label": "Profit by stock: " + rows.map((r) => `${r.symbol} ${signedMoney(r.pnl)}`).join(", ") },
    rows.map((r) => el("div", { class: "pb-col", title: `${r.symbol}: ${signedMoney(r.pnl)} from ${r.trades} trades` },
      el("div", { class: "pb-half pb-pos" }, r.pnl > 0 ? el("div", { class: "pb-bar up", style: `height:${100 * r.pnl / big}%` }) : null),
      el("div", { class: "pb-half pb-neg" }, r.pnl < 0 ? el("div", { class: "pb-bar down", style: `height:${100 * -r.pnl / big}%` }) : null),
      el("div", { class: "pb-sym" }, r.symbol, el("span", { class: "pb-val " + tone(r.pnl) }, signedMoney(r.pnl)))))));
}

// The week's payoff, from the desk's own closed trades: facts, not pep talk.
function perfReview(r) {
  if (!r) return null;
  return el("section", { class: "perf-section perf-review" },
    el("h3", {}, "This week's review"),
    el("div", { class: "perf-review-grid" },
      el("div", { class: "perf-review-item" }, el("div", { class: "label" }, "Best day"),
        el("b", { class: tone(r.best_day.pnl) }, signedMoney(r.best_day.pnl)), el("span", { class: "muted small" }, " " + r.best_day.label)),
      r.well ? el("div", { class: "perf-review-item" }, el("div", { class: "label" }, "Worked"), el("span", { class: "small" }, r.well)) : null,
      r.sharpen ? el("div", { class: "perf-review-item" }, el("div", { class: "label" }, "To sharpen"), el("span", { class: "small" }, r.sharpen)) : null));
}

function renderPerf() {
  const d = perfData, body = $("perf-body");
  if (!d) return;
  if (d.error) { fill(body, el("p", { class: "error" }, d.error)); return; }
  const totals = el("div", { class: "perf-totals" }, PERIOD_KEYS.map((k) => {
    const p = d.periods[k];
    return el("div", { class: "perf-total" }, el("div", { class: "label" }, p.label),
      el("div", { class: "perf-total-v " + tone(p.total) }, signedMoney(p.total)),
      el("div", { class: "muted small" }, p.win_rate == null ? "no trades" : `${p.trades} trades · ${p.win_rate}% won`));
  }));
  const tabs = el("div", { class: "perf-tabs", role: "tablist", "aria-label": "Chart period" }, PERIOD_KEYS.map((k) =>
    el("button", { type: "button", role: "tab", "aria-selected": String(k === perfPeriod), class: k === perfPeriod ? "seg on" : "seg",
      onclick: () => { perfPeriod = k; renderPerf(); } }, { day: "Day", week: "Week", month: "Month" }[k])));
  const curveBox = el("div", { class: "chart perf-curve" }), barsBox = el("div", { class: "perf-bars-box" });
  fill(body,
    totals,
    perfSection("Top earners", "earners", d),
    perfSection("Top losers", "losers", d),
    perfReview(d.review),
    hourGrid(d.hours),
    el("section", { class: "perf-section" },
      el("h3", {}, "Charts"),
      el("div", { class: "perf-chart-head" }, el("b", {}, "Profit by stock"), tabs),
      barsBox,
      el("div", { class: "perf-chart-head" }, el("b", {}, "Running profit, last 30 days"),
        el("span", { class: "muted small" }, "each step is a closed trade")),
      curveBox),
    el("p", { class: "muted small" }, `Realized profit from closed trades (${d.source}). Open positions aren't counted until they close.`));
  perfBarsChart(barsBox, d.periods[perfPeriod].by_symbol);
  const pts = d.curve.length ? [[d.curve[0][0], 0], ...d.curve] : [];
  if (pts.length) lineChart(curveBox, pts, { baseline: 0, label: "Running profit", fmt: (v) => (v > 0 ? "+" : v < 0 ? MINUS : "") + compactMoney(Math.abs(v)) });
  else fill(curveBox, el("p", { class: "muted small perf-empty" }, "No closed trades in the last 30 days yet."));
}

// Market weather (stocks) or the 3-exchange price check (crypto), as a risk-guard line.
function weatherRule(rule, s_) {
  if (s_.price_check_pct) return rule("ok", "Price check", `skips a trade if Alpaca's price is ${s_.price_check_pct}%+ off the Coinbase/Kraken/Bitstamp median`);
  const w = s_.weather;
  if (!w || w.state === "unknown") return rule("wait", "Market weather", "loading bond, credit and volatility data…");
  const on = s_.weather_mode && s_.weather_mode !== "off";
  const name = { "risk-on": "calm", neutral: "shaky", "risk-off": "stormy" }[w.state] || w.state;
  const why = w.reasons && w.reasons.length ? w.reasons.join("; ") : "nothing flashing in bonds, credit, volatility or the yen";
  const act = !on ? " (shown only; not used to block trades yet)" : w.block_longs ? ": no new buys today" : w.size_mult < 1 ? ": trading half size" : "";
  return rule(w.block_longs && on ? "block" : w.state === "risk-on" ? "ok" : "wait", "Market weather: " + name, why + act);
}

// Green/red squares: which hours of the day make or lose money (closed trades, by exit time).
function hourGrid(h) {
  if (!h || !h.days || !h.days.length) return null;
  const lab = (x) => state && state.crypto ? String(x).padStart(2, "0") : (x > 12 ? x - 12 : x) + (x >= 12 ? "p" : "a");
  const cell = (c) => el("i", { class: "hg-c " + (c.n ? (c.pnl > 0 ? "up" : c.pnl < 0 ? "down" : "flat") : "none"),
    style: c.n ? `opacity:${Math.min(1, 0.45 + Math.abs(c.pnl) / 400)}` : null,
    title: c.n ? `${c.n} trade${c.n > 1 ? "s" : ""}, ${c.won} won, ${signedMoney(c.pnl)}` : "no trades" });
  const cols = `grid-template-columns: 54px repeat(${h.hours.length}, 1fr)`;
  return el("section", { class: "perf-section" },
    el("h3", {}, "Wins and losses by hour"),
    el("p", { class: "muted small" }, "Each square is one hour of one day: green made money, red lost it. The bottom row adds up the last 30 days."),
    el("div", { class: "hg", style: cols },
      el("span"), h.hours.map((x) => el("span", { class: "hg-h" }, lab(x))),
      h.days.slice().reverse().flatMap((d) => [el("span", { class: "hg-d" }, shortDate(d.day)), ...d.cells.map(cell)]),
      el("span", { class: "hg-d" }, el("b", {}, "30 days")),
      h.by_hour.map((b) => el("span", { class: "hg-t " + tone(b.pnl), title: `${b.trades} trades, ${b.won} won` },
        b.trades ? (b.pnl >= 0 ? "+" : MINUS) + compactMoney(Math.abs(b.pnl)) : "·"))));
}

async function openPerf() {
  const sheet = $("perf-sheet");
  fill($("perf-body"), el("p", { class: "muted" }, "Loading…"));
  sheet.showModal();
  sheet.scrollTop = 0;
  $("perf-title").focus({ preventScroll: true });
  try { perfData = await api("/api/performance"); }
  catch (e) { perfData = { error: "Couldn't load the overview: " + e.message }; }
  renderPerf();
}
document.querySelectorAll(".perf-open").forEach((b) => b.addEventListener("click", openPerf));


// ---- Stocks | Crypto switch: the two desks run side by side (ports 8000 and 8001) ----
const MarketSwitch = (() => {
  let peer = null, waiting = false;
  const box = $("mkt-switch");
  async function check() {
    try { peer = await api("/api/peer"); } catch { return; }
    if (!peer.port) { box.hidden = true; return; }
    box.hidden = false;
    for (const b of box.querySelectorAll("button")) {
      const mine = b.dataset.m === peer.market;
      b.classList.toggle("on", mine);
      b.setAttribute("aria-pressed", String(mine));
      b.classList.toggle("off", !mine && !peer.up);
      b.title = mine ? `You're on the ${peer.market} desk` : peer.up ? `Go to the ${peer.other} desk` : `The ${peer.other} desk isn't running: click to start it`;
    }
  }
  let dest = null;  // the tab to open on the other desk (default: the one we're on)
  function go() {
    location.href = `${location.protocol}//${location.hostname}:${peer.port}/#token=${encodeURIComponent(token)}&tab=${dest || tab}`;
  }
  async function clicked(m) {
    if (!peer || m === peer.market || waiting) return;
    await check();
    if (peer.up) return go();
    if (!peer.can_start) { alert(`The ${peer.other} desk isn't running. Start it with its .bat file.`); return; }
    waiting = true;
    const b = box.querySelector(`[data-m="${m}"]`);
    b.textContent = "Starting…";
    try {
      await api("/api/peer", { method: "POST", body: "{}" });
      for (let i = 0; i < 60; i++) {  // the desk needs ~20-60 s to load its history
        await new Promise((r) => setTimeout(r, 2000));
        await check();
        if (peer.up) return go();
      }
      alert(`The ${peer.other} desk didn't come up. Check its window for an error.`);
    } catch (e) { alert(e.message); }
    finally { waiting = false; b.textContent = m === "crypto" ? "Crypto" : "Stocks"; }
  }
  for (const b of box.querySelectorAll("button")) b.addEventListener("click", () => { dest = null; clicked(b.dataset.m); });
  // open a market's desk screen: this desk's tab, or over on the other desk
  function openDesk(m) {
    if (!peer || !peer.port || m === peer.market) return setTab("desk");
    dest = "desk";
    clicked(m);
  }
  check();
  setInterval(check, 15000);
  return { check, openDesk };
})();
