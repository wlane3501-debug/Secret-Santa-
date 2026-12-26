// Analysts tab: the three low-cost Claude Haiku analysts (trend, market & money, investment)
// and the crowd watchdog (what traders on StockTwits and Reddit are trading right now).
/* global el, fill, $, api */
window.Analysts = (() => {
  let intel = null, crowd = null, timer = null;
  const ago = (t) => { const m = Math.round((Date.now() / 1000 - t) / 60); return m < 90 ? m + " min ago" : Math.round(m / 60) + " h ago"; };
  const list = (items) => items && items.length ? el("ul", { class: "ks-list" }, items.map((t) => el("li", {}, t))) : null;
  const HZ = { "short term": "good", "long term": "good", avoid: "critical", trend: "warning" };

  function card(a) {
    const r = a.read || {};
    const who = a.source === "claude" ? `Claude Haiku · cost $${((a.usage && a.usage.cost_usd) || 0).toFixed(4)}` : "rules-based (free)";
    return el("div", { class: "card analyst-card" },
      el("div", { class: "label" }, a.title + " · " + who),
      el("h2", {}, r.headline || ""), el("p", {}, r.summary || ""),
      list(r.highlights),
      r.ideas && r.ideas.length ? el("table", { class: "ks-table" }, el("tbody", {}, r.ideas.map((i) =>
        el("tr", {}, el("td", {}, el("b", {}, i.name)), el("td", {}, el("span", { class: "status " + (HZ[i.horizon] || "warning") }, i.horizon)),
          el("td", {}, i.why, el("div", { class: "muted small" }, "Risk: " + i.risk)))))) : null,
      r.watch_next && r.watch_next.length ? el("div", {}, el("h3", {}, "Watch next"), list(r.watch_next)) : null,
      a.note ? el("p", { class: "muted small" }, a.note) : null);
  }

  function grades(g) {
    const keys = Object.keys(g || {});
    if (!keys.length) return null;
    const by = { A: [], B: [], C: [], D: [] };
    keys.sort().forEach((s) => (by[g[s]] || by.C).push(s));
    const name = { A: "A · strong and healthy", B: "B · mixed", C: "C · weak", D: "D · falling hard" };
    return el("div", { class: "card" }, el("h2", {}, "Watchlist grades"),
      el("table", { class: "ks-table" }, el("tbody", {}, "ABCD".split("").map((k) =>
        el("tr", {}, el("td", {}, name[k]), el("td", {}, by[k].join(", ") || "—"))))),
      el("p", { class: "muted small" }, "From 1-, 3- and 12-month moves, the 50- and 200-day averages and distance from the yearly high. Updated daily."));
  }

  function crowdCard(c) {
    if (!c || c.loading) return el("div", { class: "card" }, el("h2", {}, "Crowd watchdog"), el("p", { class: "muted" }, "Checking what traders are trading…"));
    const st = c.stocktwits || [], rd = c.reddit || [];
    return el("div", { class: "card" },
      el("div", { class: "label" }, "Crowd watchdog · " + (c.time ? "updated " + ago(c.time) : "")),
      el("h2", {}, "What traders online are trading right now"),
      c.on_your_watchlist && c.on_your_watchlist.length ? el("p", {}, el("b", {}, "Hot and on your watchlist: "), c.on_your_watchlist.join(", ")) : null,
      el("div", { class: "analyst-cols" },
        el("div", {}, el("h3", {}, "Trending on StockTwits"),
          st.length ? el("table", { class: "ks-table" }, el("tbody", {}, st.slice(0, 10).map((t) => el("tr", {},
            el("td", {}, el("b", {}, t.symbol), el("div", { class: "muted small" }, t.name || "")),
            el("td", { class: "r" }, t.bullish_pct == null ? "—" : t.bullish_pct + "% bullish"))))) : el("p", { class: "muted small" }, "Not reachable right now.")),
        el("div", {}, el("h3", {}, "Most talked about on Reddit (24 h)"),
          rd.length ? el("table", { class: "ks-table" }, el("tbody", {}, rd.slice(0, 10).map((t) => el("tr", {},
            el("td", {}, el("b", {}, t.symbol), el("div", { class: "muted small" }, t.name || "")),
            el("td", { class: "r" }, t.mentions + " mentions", el("div", { class: "muted small" }, t.change_pct == null ? "" : (t.change_pct >= 0 ? "+" : "") + t.change_pct + "% vs yesterday")))))) : el("p", { class: "muted small" }, "Not reachable right now."))),
      c.note ? el("p", { class: "muted small" }, c.note) : null,
      el("p", { class: "muted small" }, "Information only, never a trade signal: crowd excitement often peaks near the top. Live video streams can't be read, so this follows what traders post."));
  }

  function render() {
    const a = intel && intel.advisors, reads = (a && a.reads) || {};
    const parts = ["trend", "market", "invest"].filter((k) => reads[k]).map((k) => card(reads[k]));
    fill($("analysts-body"),
      crowdCard(crowd),
      parts.length ? parts : el("div", { class: "card" }, el("p", { class: "muted" },
        intel && intel.status === "ready" ? "The analysts run with the stock desk (switch to Stocks)." : "The analysts are reading today's prices… (about a minute)")),
      a ? grades(a.grades) : null,
      a ? el("p", { class: "muted small" }, `Analysts spent $${(a.spend_total_usd || 0).toFixed(3)} so far. Without an Anthropic key they give free rules-based reads.`) : null);
  }

  async function poll(force) {
    clearTimeout(timer);
    try { intel = await api("/api/intel"); } catch (e) { /* keep last */ }
    try { crowd = await api("/api/crowd", force ? { method: "POST", body: "{}" } : {}); } catch (e) { /* keep last */ }
    render();
    if (!document.hidden && !$("tab-analysts").hidden) timer = setTimeout(() => poll(false), intel && intel.advisors && crowd && !crowd.loading ? 60000 : 8000);
  }
  return { poll };
})();
