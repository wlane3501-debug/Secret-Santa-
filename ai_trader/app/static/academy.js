// Academy tab: classrooms of AI students testing and inventing day-trading methods,
// ranked by the Master Scorer on months the students never studied.
/* global el, fill, $, api, num, tone */
window.Academy = (() => {
  let rep = null, market = localStorage.getItem("academy-market") || "all", showAll = false, timer = null;
  const GRADE_TONE = { A: "up", B: "up", C: "", D: "down", F: "down", "–": "muted" };
  const R = (v) => v == null ? "—" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(2) + "R";

  async function poll() {
    try { rep = await api("/api/academy"); render(); } catch (e) { console.error("academy:", e); }
    clearTimeout(timer);
    if (rep && rep.status === "running") timer = setTimeout(() => { if (!$("tab-academy").hidden) poll(); }, 8000);
  }
  async function start() {
    $("ac-run").disabled = true;
    try { rep = await api("/api/academy", { method: "POST", body: "{}" }); render(); setTimeout(poll, 3000); }
    catch (e) { alert(e.message); $("ac-run").disabled = false; }
  }

  function statusLine() {
    const r = rep || { status: "never" };
    const btn = $("ac-run");
    btn.disabled = r.status === "running";
    btn.textContent = r.status === "running" ? "Class in session…" : "Start a class session now";
    if (r.status === "never") return el("p", { class: "muted" }, "No class has met yet. Start a session, or wait for tonight's: it runs after the overnight test.");
    if (r.status === "error") return el("p", { class: "error" }, r.error);
    if (r.status === "stopped") return el("p", { class: "muted" }, "The last session stopped before it finished. Start a new one.");
    const mk = r.markets || {};
    const per = Object.entries(mk).map(([k, m]) => `${k === "crypto_swing" ? "crypto (hourly)" : k}: ${m.symbols} ${k === "stocks" ? "stocks" : "pairs"}, study ${m.from} → ${m.exam_from}, exam ${m.exam_from} → ${m.to}`);
    return el("div", {},
      r.status === "running" ? el("p", { class: "ac-live" }, el("span", { class: "dot live" }), "In session: ", el("b", {}, r.step)) :
        el("p", { class: "muted small" }, `Last session finished ${String(r.finished || "").replace("T", " ")} (${r.minutes} min).`),
      per.map((t) => el("div", { class: "muted small" }, t)));
  }

  function picks() {
    const r = rep;
    if (!r || !r.leaderboard || !r.leaderboard.length) return el("p", { class: "muted small" }, "The Master Scorer posts rankings when a session finishes.");
    const use = r.leaderboard.filter((e) => e.verdict === "Use");
    const prom = r.leaderboard.filter((e) => e.grade === "B");
    const card = (e) => el("div", { class: "ac-pick " + (e.grade === "A" ? "a" : "b") },
      el("div", { class: "ac-pick-head" }, el("span", { class: "ac-grade g-" + e.grade }, e.grade), el("b", {}, e.name),
        el("span", { class: "chip small" }, e.market)),
      el("div", { class: "small" }, e.what),
      e.also ? el("div", { class: "muted small" }, `Also found by ${e.also.join(", ")}`) : null,
      el("div", { class: "muted small" }, `${e.by} · exam: ${e.exam.trades} trades, ${e.exam.win_rate}% won, ${R(e.exam.avg_r)} a trade, score ${num(e.exam.t)}`));
    return el("div", {},
      use.length ? el("div", {}, el("h3", {}, "Methods we should use"), el("div", { class: "ac-picks" }, use.slice(0, 6).map(card)))
        : el("p", { class: "ac-none" }, "No method has earned a ", el("b", {}, "Use"), " yet. A Use needs at least 40 exam trades, a score of 2 or more, and gains bigger than losses. Until one does, the desks stay as they are."),
      prom.length ? el("div", {}, el("h3", {}, "Promising: keep testing"), el("div", { class: "ac-picks" }, prom.slice(0, 6).map(card))) : null);
  }

  function board() {
    const r = rep;
    if (!r || !r.leaderboard) return null;
    let rows = r.leaderboard.filter((e) => market === "all" || e.market === market);
    const total = rows.length;
    if (!showAll) rows = rows.slice(0, 15);
    const seg = el("div", { class: "perf-tabs", role: "tablist", "aria-label": "Market" }, ["all", "stocks", "crypto"].map((k) =>
      el("button", { type: "button", role: "tab", "aria-selected": String(k === market), class: k === market ? "seg on" : "seg",
        onclick: () => { market = k; localStorage.setItem("academy-market", k); render(); } }, { all: "All", stocks: "Stocks", crypto: "Crypto" }[k])));
    return el("div", {},
      el("div", { class: "card-head" }, el("h2", {}, "Master Scorer's leaderboard"), seg),
      el("p", { class: "muted small" }, "Ranked only on the exam months. R is what a trade risked: +0.10R means each trade made a tenth of its risk, after costs. Score is a t-score: above 2 is hard to get by luck."),
      el("div", { class: "table-wrap" }, el("table", { class: "grid-table" },
        el("thead", {}, el("tr", {}, ["#", "Method", "From", "Market", "Exam trades", "Won", "Per trade", "Score", "Study → exam", "Grade"].map((h, i) =>
          el("th", { class: i >= 4 && i <= 7 ? "r" : "" }, h)))),
        el("tbody", {}, rows.map((e) => el("tr", { title: e.what },
          el("td", { class: "muted" }, String(e.rank)),
          el("td", {}, el("b", {}, e.name), el("div", { class: "muted small ac-what" }, e.what)),
          el("td", { class: "small" }, e.by),
          el("td", { class: "small" }, e.market),
          el("td", { class: "r num" }, String(e.exam.trades)),
          el("td", { class: "r num" }, e.exam.win_rate == null ? "—" : e.exam.win_rate + "%"),
          el("td", { class: "r num " + tone(e.exam.avg_r) }, R(e.exam.avg_r)),
          el("td", { class: "r num " + tone(e.exam.t) }, num(e.exam.t)),
          el("td", { class: "num small" }, `${num(e.study.t)} → ${num(e.exam.t)}`),
          el("td", {}, el("span", { class: "ac-grade g-" + e.grade, title: e.verdict }, e.grade), el("span", { class: "small " + GRADE_TONE[e.grade] }, " " + e.verdict))))))),
      total > 15 ? el("button", { type: "button", class: "link-btn", onclick: () => { showAll = !showAll; render(); } },
        showAll ? "Show the top 15" : `Show all ${total}`) : null);
  }

  // A classroom drawn as a small 3D room: each desk's height is how well that student did on
  // the study months; its colour is how its method did on the exam.
  function room(desks) {
    const top = Math.max(1, ...desks.map((d) => Math.abs(d.h)));
    return el("div", { class: "ac-room", role: "img", "aria-label": "Classroom: " + desks.map((d) => `${d.name} ${d.tip}`).join("; ") },
      el("div", { class: "ac-board" }), el("div", { class: "ac-floor" }, desks.map((d) =>
        el("div", { class: "ac-desk " + d.cls, title: `${d.name}: ${d.tip}`, style: `--h:${Math.max(6, 46 * Math.max(0, d.h) / top + 6)}px` },
          el("i", {}), el("span", {}, d.name)))));
  }
  const examCls = (x) => x.trades < 20 ? "few" : x.t >= 1 ? "good" : x.t > 0 ? "ok" : "bad";

  function curve(hist) {
    if (!hist || hist.length < 2) return null;
    const W = 160, H = 34, v = hist.map((h) => h.best), lo = Math.min(...v), hi = Math.max(...v), span = hi - lo || 1;
    const pts = v.map((y, i) => `${(i / (v.length - 1) * W).toFixed(1)},${(H - 3 - (y - lo) / span * (H - 6)).toFixed(1)}`).join(" ");
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("class", "ac-curve");
    svg.setAttribute("role", "img"); svg.setAttribute("aria-label", `Best study score by generation, from ${num(v[0])} to ${num(v.at(-1))}`);
    const pl = document.createElementNS("http://www.w3.org/2000/svg", "polyline");
    pl.setAttribute("points", pts); svg.append(pl);
    return svg;
  }

  function classrooms() {
    const r = rep;
    if (!r || (!r.methods.length && !r.classrooms.length)) return null;
    const cards = [];
    if (r.methods.length) {
      const ms = r.methods.filter((m) => m.market === "stocks");
      cards.push(el("div", { class: "card ac-class" },
        el("div", { class: "ac-class-head" }, el("h3", {}, "📚 Methods classroom"), el("span", { class: "chip small" }, "every method")),
        el("p", { class: "muted small" }, `Tests all ${new Set(r.methods.map((m) => m.name)).size} classic day-trading methods with the same exits (a 1.5 ATR stop and a 2R target; crypto gets a 5× wider stop so its fees don't swamp each trade).`),
        room(ms.map((m) => ({ name: m.name.split(" ")[0], h: m.study.t, cls: examCls(m.exam), tip: `${m.name}: exam ${R(m.exam.avg_r)} a trade over ${m.exam.trades} trades` })))));
    }
    for (const c of r.classrooms || []) {
      const best = c.students[0];
      cards.push(el("div", { class: "card ac-class" },
        el("div", { class: "ac-class-head" }, el("h3", {}, c.name), el("span", { class: "chip small" }, c.market)),
        el("p", { class: "muted small" }, `${c.theme} · generation ${c.generation}`),
        room(c.students.map((s) => ({ name: s.name, h: s.fit, cls: examCls(s.exam), tip: `${s.describe}. Study score ${num(s.study.t)}, exam ${R(s.exam.avg_r)} a trade over ${s.exam.trades} trades` }))),
        el("div", { class: "ac-best" }, el("div", { class: "muted small" }, `Top of the class: ${best.name}`),
          el("div", { class: "small" }, best.describe),
          el("div", { class: "small" }, "Exam: ", el("b", { class: tone(best.exam.avg_r) }, R(best.exam.avg_r)), ` a trade over ${best.exam.trades} trades, score `,
            el("b", { class: tone(best.exam.t) }, num(best.exam.t)))),
        el("div", { class: "ac-learn" }, el("span", { class: "muted small" }, "Learning curve (best study score)"), curve(c.history)),
        el("details", {}, el("summary", { class: "small" }, "All students"),
          el("ol", { class: "ac-students" }, c.students.map((s) => el("li", { class: "small" }, el("b", {}, s.name), s.teacher ? el("span", { class: "muted" }, ` (taught by ${s.teacher})`) : null,
            ": ", s.describe, el("span", { class: "muted" }, ` · study ${num(s.study.t)}, exam ${num(s.exam.t)}`)))))));
    }
    return el("div", {}, el("h2", { class: "ac-h2" }, "Classrooms"),
      el("p", { class: "muted small" }, "Desk height: how the student did on the study months. Colour: how its method did on the exam: green good, amber unproven, red losing, grey too few trades."),
      el("div", { class: "ac-grid" }, cards));
  }

  // Watchlist scorecard: is each symbol worth the desk's time? Five factors from its own prices.
  const FACT = [["room", "Room"], ["liquidity", "In/out"], ["direction", "Both ways"], ["steady", "Steady"], ["follow", "Follow-through"]];
  let scMarket = null;
  const lvlTxt = (l) => l ? `${l.price} (${l.touches} touches, ${l.away_pct > 0 ? "+" : ""}${l.away_pct}%)` : "—";
  function scorecard() {
    const sc = rep && rep.scorecard;
    if (!sc) return null;
    const mkts = Object.keys(sc).filter((k) => sc[k].length);
    if (!mkts.length) return null;
    if (!mkts.includes(scMarket)) scMarket = mkts[0];
    const seg = mkts.length > 1 ? el("div", { class: "perf-tabs", role: "tablist", "aria-label": "Scorecard market" }, mkts.map((k) =>
      el("button", { type: "button", role: "tab", "aria-selected": String(k === scMarket), class: k === scMarket ? "seg on" : "seg",
        onclick: () => { scMarket = k; render(); } }, k === "crypto" ? "Crypto" : "Stocks"))) : null;
    const rows = sc[scMarket];
    const pip = (v) => el("span", { class: "sc-pip", title: `${v} of 10` },
      el("span", { class: "sc-track" }, el("i", { class: v >= 7 ? "hi" : v <= 3 ? "lo" : "", style: `width:${v * 10}%` })), el("b", {}, String(v)));
    return el("div", {},
      el("div", { class: "card-head" }, el("h2", {}, "Watchlist scorecard"), seg),
      el("p", { class: "muted small" }, "Every symbol the desk trades, scored 1–10 on five things from its last 60 days of prices: room to profit after costs, how easy it is to get in and out (compared with the rest of your list), whether trend days go both ways",
        scMarket === "crypto" ? " (crypto is buy-only, so up days are what count)" : "", ", how steady its movement is, and how often a day follows through to its high or low. Key levels are prices it turned at again and again over the last 30 days."),
      el("div", { class: "table-wrap" }, el("table", { class: "grid-table sc-table" },
        el("thead", {}, el("tr", {}, ["Symbol", ...FACT.map((f) => f[1]), "Total", "Verdict", "Nearest floor", "Nearest ceiling"].map((h, i) =>
          el("th", { class: i >= 1 && i <= 6 ? "r" : "" }, h)))),
        el("tbody", {}, rows.map((r) => el("tr", { title: `Edge: ${r.edge}. Weakness: ${r.weakness}.` },
          el("td", {}, el("b", {}, r.symbol), el("div", { class: "muted small" }, String(r.last))),
          FACT.map(([k]) => el("td", { class: "r" }, pip(r.scores[k]))),
          el("td", { class: "r num" }, el("b", {}, `${r.total}`), el("span", { class: "muted small" }, "/50")),
          el("td", { class: "small" }, el("b", { class: r.total >= 36 ? "up" : r.total >= 27 ? "" : "down" }, r.verdict),
            el("div", { class: "muted small" }, "Weakness: " + r.weakness)),
          el("td", { class: "small num" }, lvlTxt(r.floor)),
          el("td", { class: "small num" }, lvlTxt(r.ceiling))))))));
  }

  // Champion Locker: the best methods go head to head every session.
  function locker() {
    const L = rep && rep.locker;
    if (!L) return el("p", { class: "muted small" }, "The locker opens after the next class session: methods graded A, B or C with at least 40 exam trades and a positive edge move in.");
    return Object.entries(L).map(([mk, x]) => {
      const champs = x.champions || [];
      const season = x.ranked_by === "season";
      if (!champs.length) {
        return el("div", { class: "ac-locker" }, el("h3", {}, mk === "crypto" ? "Crypto locker" : "Stocks locker"),
          el("p", { class: "muted small" }, "Empty: no method has qualified yet (it needs a C grade or better, 40+ exam trades and a positive edge)."));
      }
      const rows = champs.map((c, i) => {
        const s = season ? c.season : c.warmup;
        const [w, l, d] = s.record;
        return el("tr", { class: i === 0 ? "ac-champ" : "" },
          el("td", { class: "num" }, i === 0 ? "🏆" : String(i + 1)),
          el("td", {}, el("b", {}, c.name), el("div", { class: "muted small" }, `${c.by} · ${c.what}`)),
          el("td", { class: "r num" }, String(s.rating)),
          el("td", { class: "r num" }, `${w}–${l}` + (d ? `–${d}` : "")),
          el("td", { class: "r num " + tone(s.total_r) }, R(s.total_r)),
          el("td", { class: "r num" }, `${s.winning_days}/${s.days}`),
          el("td", {}, c.warmup.curve && c.warmup.curve.length > 1 ? sparkline(c.warmup.curve) : "—"));
      });
      const duels = (x.last_duels || []).slice(0, 6).map((d) => el("li", { class: "small" },
        `${d.a} ${R(d.a_r)} vs ${d.b} ${R(d.b_r)}: `, el("b", {}, d.winner ? d.winner + " wins" : "draw")));
      return el("div", { class: "ac-locker" },
        el("h3", {}, (mk === "crypto" ? "Crypto locker" : "Stocks locker") + (x.title_holder ? ` · title holder: ${x.title_holder}` : "")),
        el("p", { class: "muted small" }, season
          ? `Ranked on the season: ${x.season_days} sessions none of them were picked on.`
          : `Warm-up round: the latest sessions replayed for everyone. These days were part of the exam that picked them, so it's a preview; the real season starts with the next new trading day.`),
        el("table", { class: "grid-table" },
          el("thead", {}, el("tr", {}, ...["", "Champion", "Rating", "Duels W–L", "Result", "Up days", "Trend"].map((h, i) => el("th", { class: i >= 2 && i <= 5 ? "r" : "" }, h)))),
          el("tbody", {}, rows)),
        duels.length ? el("div", {}, el("div", { class: "muted small" }, `Latest duels (${x.last_duels[0].day}):`), el("ul", { class: "ks-list" }, duels)) : null,
        (x.bench || []).length ? el("p", { class: "muted small" }, "On the bench, waiting for a spot: " + x.bench.map((b) => `${b.name} (${b.grade})`).join(", ")) : null,
        (x.events || []).length ? el("div", { class: "muted small" }, x.events.map((e) => el("div", {}, `${e.date}: ${e.events.join("; ")}`))) : null);
    });
  }

  function sparkline(v) {
    const w = 90, h = 24, lo = Math.min(0, ...v), hi = Math.max(0, ...v), sp = hi - lo || 1;
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("width", w); svg.setAttribute("height", h); svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", v.map((x, i) => `${i ? "L" : "M"}${(i / (v.length - 1) * (w - 2) + 1).toFixed(1)},${(h - 2 - (x - lo) / sp * (h - 4)).toFixed(1)}`).join(""));
    path.setAttribute("fill", "none");
    path.setAttribute("stroke", v[v.length - 1] >= 0 ? "var(--up, #3fb950)" : "var(--down, #f85149)");
    path.setAttribute("stroke-width", "1.6");
    svg.append(path);
    return svg;
  }

  function render() {
    fill($("ac-status"), statusLine());
    fill($("ac-picks"), picks());
    const lk = $("ac-locker");
    if (lk) fill(lk, locker());
    fill($("ac-board"), board());
    const scBox = $("ac-score");
    if (scBox) { const sc = scorecard(); scBox.hidden = !sc; fill(scBox, sc); }
    fill($("ac-classes"), classrooms());
  }

  document.addEventListener("DOMContentLoaded", () => { const b = $("ac-run"); if (b) b.addEventListener("click", start); });
  return { poll };
})();
