// Kalshi tab: the paper bot that scans every Kalshi market, records the Bitcoin 15-minute
// windows, paper-bets the best edges after fees and learns from every settlement.
/* global el, fill, $, api, money, signedMoney, tone */
window.Kalshi = (() => {
  let st = null, timer = null;
  const P = (v) => v == null ? "—" : Math.round(v * 100) + "%";
  const C = (v) => v == null ? "—" : (v * 100).toFixed(v < 0.1 ? 1 : 0) + "¢";
  const ago = (t) => { const s = Math.max(0, Date.now() / 1000 - t); return s < 90 ? Math.round(s) + "s ago" : Math.round(s / 60) + " min ago"; };
  const left = (s) => s == null ? "—" : `${Math.floor(s / 60)}:${String(Math.max(0, s % 60)).padStart(2, "0")}`;
  const closes = (t) => { const s = t - Date.now() / 1000; return s < 3600 ? Math.max(0, Math.round(s / 60)) + " min" : s < 172800 ? Math.round(s / 3600) + " h" : Math.round(s / 86400) + " days"; };
  const KIND = { "no-bundle": "Locked-in set", crypto: "Crypto model", calibration: "Measured mispricing" };
  function studyText(L) {
    const p = L.study_progress || {};
    if (L.studying) return p.total ? `reading price history ${p.done || 0} / ${p.total} (${p.learned || 0} learned)` : "listing settled markets…";
    const s = L.study || {};
    if (!s.time) return "starts a minute after the bot starts";
    return `${s.markets} settled markets from the last ${s.days} days across ${s.categories} categories (refreshes daily)`;
  }

  async function poll() {
    clearTimeout(timer);
    try { st = await api("/api/kalshi"); render(); } catch (e) {
      console.error("kalshi:", e);
      const box = $("ks-body");
      if (box && !box.querySelector(".ks-head")) fill(box, el("div", { class: "card" }, el("h2", {}, "Kalshi bot"),
        el("p", { class: "muted" }, "This tab hit a problem showing the bot (the bot itself keeps running): " + (e && e.message || e))));
    }
    timer = setTimeout(() => { if (!$("tab-kalshi").hidden && document.visibilityState === "visible") poll(); }, 5000);
  }

  function header(s) {
    const b = s.bankroll, sc = s.scorecard;
    return el("div", { class: "card ks-head" },
      el("div", { class: "kicker" + (s.error ? " idle" : "") }, el("span", { class: "live-dot" }), "Kalshi bot · paper money"),
      el("div", { class: "ks-top" },
        el("div", {},
          el("div", { class: "hero " + tone(b.pnl) }, money(b.equity)),
          el("div", { class: "muted" }, `${signedMoney(b.pnl)} since it started with ${money(b.start, 0)} · ${signedMoney(b.today)} today`)),
        el("div", { class: "ks-verdict " + (sc.proven ? "ok" : "") }, el("b", {}, sc.proven ? "Edge proven" : "Not proven yet"), el("span", {}, sc.verdict))),
      el("div", { class: "rail-stats ks-stats" },
        stat("Settled bets", String(sc.settled), `${sc.won} won`),
        stat("Win rate", sc.win_rate == null ? "—" : sc.win_rate + "%", "of settled bets"),
        stat("Return on stakes", sc.roi_pct == null ? "—" : (sc.roi_pct > 0 ? "+" : "") + sc.roi_pct + "%", `${money(sc.staked)} staked`, tone(sc.roi_pct)),
        stat("Open bets", String(s.open_bets.length), `limit ${s.limits.max_open}`)),
      s.error ? el("p", { class: "error small" }, "Last check failed: " + s.error + " (it keeps retrying)") : null);
  }
  function stat(k, v, sub, t) {
    return el("div", { class: "rstat" }, el("div", { class: "rstat-k" }, k), el("div", { class: "rstat-v " + (t || "") }, v), el("div", { class: "rstat-s" }, sub));
  }

  function btcReport(s) {
    const r = s.btc15_report;
    if (!r) return null;
    const row = (label, g) => el("tr", {}, el("td", {}, label), el("td", { class: "r" }, String(g.bets)),
      el("td", { class: "r" }, g.bets ? Math.round(100 * g.won / g.bets) + "%" : "—"),
      el("td", { class: "r" }, g.avg_price == null ? "—" : C(g.avg_price)),
      el("td", { class: "r " + tone(g.pnl) }, signedMoney(g.pnl)));
    const verdict = r.warming_up ? `Learning: ${r.windows} of 40 windows measured before the check starts.`
      : r.trusted ? `Our model has been at least as accurate as the market over the last ${r.windows} windows, so it keeps betting.`
      : `The market has been more accurate than our model over the last ${r.windows} windows, so the bot is only watching until that changes.`;
    return el("div", { class: "card" }, el("div", { class: "kicker" }, "How the Bitcoin bets are doing"),
      el("p", {}, verdict),
      r.model_brier != null ? el("p", { class: "muted small" }, `Accuracy score (lower is better): our model ${r.model_brier.toFixed(3)} · the market ${r.market_brier.toFixed(3)}.`) : null,
      el("table", { class: "ks-table" }, el("thead", {}, el("tr", {}, el("th", {}, "Side bought"), el("th", { class: "r" }, "Bets"),
        el("th", { class: "r" }, "Won"), el("th", { class: "r" }, "Avg price"), el("th", { class: "r" }, "Result"))),
        el("tbody", {}, row("Underdog (under 50¢)", r.underdog), row("Favourite (50¢+)", r.favourite))),
      el("p", { class: "muted small" }, "Why so many red rows: the bot mostly buys the cheaper side when it thinks the market overrates the favourite. A 25¢ bet only needs to win about 1 time in 4 to break even, and each win pays about 3 times the stake, so losing more often than winning can still come out ahead. " +
        (r.half_size ? `Bets are half size until 200 have settled (${r.settled_bets} so far).` : "")));
  }

  function btc(s) {
    const l = s.live15 || {};
    const card = el("div", { class: "card ks-btc" }, el("div", { class: "kicker" }, "Bitcoin · next 15 minutes"));
    if (l.status !== "live") return el("div", { class: "card ks-btc" }, el("div", { class: "kicker" }, "Bitcoin · next 15 minutes"),
      el("p", { class: "muted" }, l.status || "Starting up…"));
    const up = l.spot >= l.target;
    const feeds = Object.entries(l.feed_prices || {}).map(([k, v]) => `${k} ${money(v)}`).join(" · ");
    card.append(
      el("div", { class: "ks-btc-row" },
        el("div", {}, el("div", { class: "muted small" }, "BTC now (3-exchange median)"), el("div", { class: "ks-big mono " + (up ? "up" : "down") }, money(l.spot))),
        el("div", {}, el("div", { class: "muted small" }, "Target to beat"), el("div", { class: "ks-big mono" }, money(l.target))),
        el("div", {}, el("div", { class: "muted small" }, "Time left"), el("div", { class: "ks-big mono" }, left(l.left)))),
      el("div", { class: "ks-odds" },
        el("div", {}, el("span", { class: "muted small" }, "Kalshi says UP"), el("b", { class: "mono" }, `${C(l.yes_bid)} / ${C(l.yes_ask)}`)),
        el("div", {}, el("span", { class: "muted small" }, "Our model says UP"), el("b", { class: "mono" }, P(l.p_model))),
        el("div", {}, el("span", { class: "muted small" }, "Decision"), el("b", {}, l.decision))),
      el("p", { class: "muted small" }, `${l.ticker} · ${l.feeds}/3 exchanges: ${feeds}`),
      windowsGrid(s));
    return card;
  }
  function windowsGrid(s) {
    const w = s.windows || [];
    if (!w.length) return el("p", { class: "muted small" }, "Each finished window will appear here: green when the model called it right, red when wrong.");
    return el("div", {},
      el("div", { class: "tl-head" }, el("div", { class: "kicker" }, `Last ${w.length} windows`),
        el("div", { class: "muted small" }, s.window_hit_rate == null ? "" : `model called ${s.window_hit_rate}% right`)),
      el("div", { class: "ks-grid" }, w.map((g) => el("i", {
        class: (g.called == null ? "na" : g.called ? "ok" : "bad") + (g.bet ? " bet" : ""),
        title: `${g.ticker}: went ${g.result === "yes" ? "UP" : "DOWN"}${g.p == null ? "" : `, model said ${P(g.p)} up`}${g.bet ? " (paper bet)" : ""}`,
      }))),
      el("div", { class: "tl-legend muted small" }, el("span", {}, el("i", { class: "tl-k win" }), "called right"),
        el("span", {}, el("i", { class: "tl-k loss" }), "called wrong"), el("span", {}, el("i", { class: "tl-k ring" }), "paper bet placed")));
  }

  function best(s) {
    const sc = s.scan || {};
    const rows = (s.opportunities || []).map((o, i) => el("div", { class: "ks-opp" },
      el("div", { class: "ks-rank mono" }, String(i + 1)),
      el("div", { class: "ks-opp-main" },
        el("div", { class: "ks-opp-title" }, o.title),
        el("div", { class: "muted small" }, o.why),
        el("div", { class: "ks-chips" }, el("span", { class: "pill" }, KIND[o.kind] || o.kind), el("span", { class: "pill" }, o.category),
          el("span", { class: "muted small" }, "closes in " + closes(o.close)))),
      el("div", { class: "ks-opp-num" },
        el("b", { class: "ks-side " + o.side }, (o.kind === "no-bundle" ? "NO set" : "Buy " + o.side.toUpperCase())),
        el("div", { class: "mono small" }, o.kind === "no-bundle" ? `cost ${money(o.price)} → ${money(o.fair, 0)}` : `${C(o.price)} · worth ${P(o.fair)}`),
        el("div", { class: "mono up" }, `+${C(o.edge)} edge`))));
    return el("div", { class: "card" },
      el("div", { class: "tl-head" }, el("div", { class: "kicker" }, "Best bets right now · after fees"),
        el("div", { class: "muted small" }, sc.time ? `${sc.events} events, ${sc.markets} markets scanned ${ago(sc.time)} · next in ${Math.ceil((s.next_scan_in || 0) / 60)} min` : "first scan running…")),
      rows.length ? rows : el("p", { class: "muted" }, sc.time ? "Nothing beats the fee right now. That's normal: most Kalshi prices are fair. The bot only bets when the edge is at least 3¢ a contract after fees." : "Scanning every open market…"));
  }

  function bets(s) {
    const row = (b) => el("div", { class: "ks-bet" },
      el("div", {}, el("div", { class: "ks-opp-title" }, b.title), el("div", { class: "muted small" },
        `${b.kind === "no-bundle" ? "NO set" : b.side.toUpperCase()} ×${b.count} @ ${C(b.price)} · cost ${money(b.cost)} incl. ${money(b.fees)} fees`)),
      el("div", { class: "ks-opp-num" }, b.status === "open" ? el("span", { class: "pill" }, "closes in " + closes(b.close)) :
        el("b", { class: tone(b.pnl) }, b.status === "void" ? "refunded" : signedMoney(b.pnl))));
    return el("div", { class: "card" },
      el("div", { class: "kicker" }, "Paper bets"),
      el("h3", {}, "Open"), s.open_bets.length ? s.open_bets.map(row) : el("p", { class: "muted small" }, "None open."),
      el("h3", {}, "Settled"), s.settled_bets.length ? s.settled_bets.map(row) : el("p", { class: "muted small" }, "Nothing settled yet."));
  }

  function categories(s) {
    const rows = s.by_category || [];
    if (!rows.length) return null;
    const lim = s.limits || {};
    return el("div", { class: "card" },
      el("div", { class: "kicker" }, "Every category"),
      el("h3", {}, "Paper bets by category"),
      el("p", { class: "muted small" }, `At most ${lim.max_per_category || 6} open bets in any one category (${lim.max_open || 24} in all), and each scan takes the best bet of every category in turn, so crypto can't fill every slot.`),
      el("table", { class: "grid-table" },
        el("thead", {}, el("tr", {}, ...["Category", "Open", "Settled", "Won", "Profit", "Return"].map((h, i) => el("th", { class: i ? "r" : "" }, h)))),
        el("tbody", {}, rows.map((r) => el("tr", {},
          el("td", {}, r.category), el("td", { class: "r num" }, String(r.open)), el("td", { class: "r num" }, String(r.settled)),
          el("td", { class: "r num" }, String(r.won)), el("td", { class: "r num " + tone(r.pnl) }, signedMoney(r.pnl)),
          el("td", { class: "r num " + tone(r.roi_pct) }, r.roi_pct == null ? "—" : `${r.roi_pct > 0 ? "+" : ""}${r.roi_pct}%`))))));
  }

  function learning(s) {
    const L = s.learning || {}, m = L.model || {}, sc = s.scorecard;
    const line = (name, k) => { const x = m[k] || { samples: 0 }; return el("li", {}, el("b", {}, name), ` ${x.samples} results${x.active ? ", recalibrated from its own record" : ` (recalibrates at 150)`}`); };
    const kinds = Object.entries(sc.by_kind || {}).map(([k, v]) => el("li", {}, el("b", {}, KIND[k] || k), ` ${v.bets} bets, ${v.won} won, ${signedMoney(v.pnl)}`));
    return el("div", { class: "card" },
      el("div", { class: "kicker" }, "How it learns"),
      el("ul", { class: "ks-list" },
        line("15-minute model:", "15m"), line("Crypto price model:", "crypto"),
        el("li", {}, el("b", {}, "Markets measured:"), ` ${L.markets_measured || 0} settled markets across ${L.categories || 0} categories, ${L.snapshots_waiting || 0} waiting for results`),
        el("li", {}, el("b", {}, "History study:"), " " + studyText(L)),
        el("li", {}, el("b", {}, "Mispricings found:"), ` ${(L.mispriced || []).length} of ${(L.calibration_ready || []).length} well-measured category/price bands beat the fee`),
        (L.mispriced || []).length ? el("li", { class: "muted small" }, (L.mispriced || []).slice(0, 6).map((c) =>
          `${c.category} ${c.band}: priced ${Math.round(100 * c.avg_price)}¢, won ${Math.round(100 * c.hit_rate)}% (${c.n})`).join(" · ")) : null,
        L.brier_15m != null ? el("li", {}, el("b", {}, "15-minute accuracy score:"), ` ${L.brier_15m} (lower is better; 0.25 is a coin flip)`) : null),
      kinds.length ? el("div", {}, el("h3", {}, "Results by kind"), el("ul", { class: "ks-list" }, kinds)) : null,
      el("details", { class: "advanced" }, el("summary", {}, "Rules it follows"),
        el("ul", { class: "ks-list muted small" },
          el("li", {}, "Paper money only. It reads Kalshi's public prices and never places a real order."),
          el("li", {}, "Scans every open market in every category. Crypto markets use the live price model; locked-in sets can come from any category; every other market can be bet once its category and price band are proven mispriced by more than the fee."),
          el("li", {}, `Bets only when the edge is at least ${C(s.limits.min_edge)} a contract after Kalshi's fee (7% × price × (1 − price)).`),
          el("li", {}, `Quarter-Kelly sizing, never more than ${Math.round(s.limits.max_stake_pct * 100)}% of the bankroll on one bet; at most ${s.limits.max_open} open; one bet per event.`),
          el("li", {}, `Stops for the day after losing ${Math.round(s.limits.daily_loss_pct * 100)}%.`),
          el("li", {}, "Real money would need 200+ settled bets with a proven edge, your own Kalshi keys, and your go-ahead."))));
  }

  function lab(s) {
    const L = s.lab;
    if (!L) return null;
    const strat = { favorite: "Favorite", longshot: "Long shot", tossup: "50/50 (control)" };
    const rows = (L.cells || []).slice().sort((a, b) => (b.settled - a.settled) || a.category.localeCompare(b.category));
    return el("div", { class: "card" },
      el("div", { class: "label" }, "Test lab · $5 bets on every kind of market"),
      el("p", { class: "muted small" }, `Its own $${L.start} paper bankroll, separate from the main bot. Tries three simple strategies in every Kalshi category to see what actually wins after fees.`),
      el("div", { class: "ks-lab-stats" },
        el("div", {}, el("div", { class: "label" }, "Lab balance"), el("b", { class: tone(L.pnl) }, money(L.equity)), el("div", { class: "muted small" }, signedMoney(L.pnl))),
        el("div", {}, el("div", { class: "label" }, "Categories tested"), el("b", {}, String(L.categories))),
        el("div", {}, el("div", { class: "label" }, "Open / settled"), el("b", {}, `${L.open} / ${L.settled}`))),
      rows.length ? el("table", { class: "ks-table" },
        el("tr", {}, el("th", {}, "Category"), el("th", {}, "Strategy"), el("th", {}, "Bets"), el("th", {}, "Won"), el("th", {}, "Return")),
        rows.slice(0, 45).map((c) => el("tr", {},
          el("td", {}, c.category), el("td", {}, strat[c.strategy] || c.strategy),
          el("td", {}, `${c.settled}${c.open ? ` (+${c.open} open)` : ""}`),
          el("td", {}, c.settled ? `${Math.round(100 * c.won / c.settled)}%` : "—"),
          el("td", { class: tone(c.roi_pct || 0) }, c.roi_pct == null ? "—" : `${c.roi_pct > 0 ? "+" : ""}${c.roi_pct}%${c.promising ? " ★" : ""}`))))
        : el("p", { class: "muted" }, "First test bets go in at the next scan."),
      el("p", { class: "muted small" }, "★ = promising: 60+ settled bets and still positive at 95% confidence."));
  }

  function render() {
    const box = $("ks-body");
    if (!st) return;
    if (st.enabled === false) return fill(box, el("div", { class: "card" }, el("h2", {}, "Kalshi bot"),
      el("p", { class: "muted" }, st.reason || "The Kalshi bot runs with the Stocks desk. Switch to Stocks at the top.")));
    fill(box, header(st), el("div", { class: "ks-cols" }, el("div", {}, btc(st), btcReport(st), best(st), lab(st)), el("div", {}, categories(st), learning(st), bets(st))));
  }
  return { poll };
})();
