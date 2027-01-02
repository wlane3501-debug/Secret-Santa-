// The Grand Battle (Academy tab): every classic day-trading method, the methods the AI designed,
// the Academy's top students and James fight on five years of real prices. While it runs, the race
// grows stock by stock; when it's done, Replay plays the five years back month by month. The
// leaders get coloured lines (tap any row to highlight it); everyone else is a grey line.
/* global el, fill, $, api, tone */
window.Battle = (() => {
  let rep = null, timer = null, frame = null, playing = false, upTo = null;
  let picked = null, group = "all", showAll = false;  // highlighted fighters (null: the leaders)
  let round = localStorage.getItem("battle-round") || "day";  // "day": trades inside one day; "swing": held for days
  const url = () => "/api/battle" + (round === "swing" ? "?round=swing" : "");
  function setRound(r) {
    if (r === round) return;
    round = r; localStorage.setItem("battle-round", r);
    picked = null; group = "all"; showAll = false; stop(true); rep = null; render(); poll();
  }
  const COLORS = ["var(--series-1)", "var(--series-2)", "var(--bt-3)", "var(--bt-4)", "var(--bt-5)", "var(--bt-7)"];
  const MAX_PICK = COLORS.length;
  const GROUPS = [["all", "Everyone"], ["Classic", "Classics"], ["AI", "AI-designed"], ["Academy", "Academy & guest"]];
  const money = (v) => v == null ? "—" : (v < 0 ? "−$" : "+$") + Math.abs(Math.round(v)).toLocaleString();
  const ns = "http://www.w3.org/2000/svg";
  const svgEl = (tag, attrs) => {
    const n = document.createElementNS(ns, tag);
    for (const k in attrs) {  // var() isn't reliable in SVG colour attributes: set those as CSS
      if ((k === "stroke" || k === "fill") && String(attrs[k]).startsWith("var(")) n.style.setProperty(k, attrs[k]);
      else n.setAttribute(k, attrs[k]);
    }
    return n;
  };

  async function poll() {
    try { rep = await api(url()); if (!playing) render(); } catch (e) { console.error("battle:", e); }
    clearTimeout(timer);
    if (rep && rep.status === "running") timer = setTimeout(() => { if (!$("tab-academy").hidden) poll(); }, 5000);
  }
  async function start() {
    $("bt-run").disabled = true;
    try {
      rep = await api(url(), { method: "POST", body: "{}" });
      render(); setTimeout(poll, 2000);
    } catch (e) { alert(e.message); $("bt-run").disabled = false; }
  }

  // Highlighted: the ones you tapped, or else the final top four plus the best AI method. The set
  // is fixed for the whole replay, so a colour always belongs to the same fighter.
  function highlighted(b) {
    if (picked && picked.length) return picked.filter((n) => b.fighters.some((x) => x.name === n));
    const real = b.fighters.filter((x) => x.result.trades >= 100);
    const top = (real.length ? real : b.fighters).slice(0, 4).map((x) => x.name);
    const ai = real.find((x) => x.group === "AI");
    if (ai && !top.includes(ai.name)) top.push(ai.name);
    return top;
  }
  function colorOf(b, name) {
    const i = highlighted(b).indexOf(name);
    return i < 0 ? null : COLORS[i % COLORS.length];
  }
  function toggle(name) {
    const b = rep.board;
    const cur = highlighted(b);
    picked = cur.includes(name) ? cur.filter((n) => n !== name) : [...cur, name].slice(-MAX_PICK);
    render(playing ? upTo : undefined);
  }

  // Standings at a given month (or the end): dollars so far per fighter.
  function at(b, m) {
    // Too few trades to judge: below everyone with a real record, as on the server.
    const few = (f) => (f.result.trades < 100 ? 1 : 0);
    return b.fighters.map((f) => ({ f, v: f.result.curve[m == null ? f.result.curve.length - 1 : m] || 0 }))
      .sort((a, c) => few(a.f) - few(c.f) || c.v - a.v);
  }

  function tabs() {
    return el("div", { class: "perf-tabs bt-rounds", role: "tablist", "aria-label": "Round" },
      [["day", "Day trades"], ["swing", "Swing trades (held for days)"]].map(([k, label]) =>
        el("button", { type: "button", role: "tab", "aria-selected": String(k === round), class: k === round ? "seg on" : "seg",
          onclick: () => setRound(k) }, label)));
  }

  function status() {
    const r = rep || { status: "never" };
    const btn = $("bt-run");
    btn.disabled = r.status === "running";
    const what = round === "swing" ? "the Swing Round" : "the Grand Battle";
    btn.textContent = r.status === "running" ? "Battle running…" : r.status === "done" ? `Run ${what} again` : `Start ${what}`;
    const intro = round === "swing"
      ? "18 swing methods (12 classics, from the Turtles to Connors, and 6 the AI designed) hold trades for days or weeks on the same five years of prices. A stop set from daily moves is about ten times wider than a 5-minute one, so trading costs take far less of each trade."
      : "Every classic method, 13 methods the AI designed, the Academy's top three and James each trade every day of the last five years on your watchlist and QQQ.";
    if (r.status === "never") return el("div", {}, tabs(), el("p", { class: "muted small" }, intro + " Prices are downloaded once and kept, so later runs are quicker. The desks keep trading meanwhile."));
    if (r.status === "error") return el("div", {}, tabs(), el("p", { class: "error" }, r.error));
    if (r.status === "stopped") return el("div", {}, tabs(), el("p", { class: "muted small" }, "The last run stopped before it finished. Start it again: prices it already downloaded are kept."));
    const n = (r.symbols || []).length, d = (r.done || []).length;
    return el("div", {}, tabs(), el("p", { class: "muted small" }, intro),
      r.status === "running"
        ? el("div", {}, el("p", { class: "ac-live" }, el("span", { class: "dot live" }), el("b", {}, r.step || "starting")),
          el("div", { class: "bt-progress", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": String(n), "aria-valuenow": String(d) },
            el("span", { style: `width:${n ? (100 * d / n).toFixed(1) : 0}%` })),
          el("p", { class: "muted small" }, `${d} of ${n} stocks fought so far. The chart below grows as each one finishes.`))
        : el("p", { class: "muted small" }, `${r.from} to ${r.to} · ${d} stocks · finished ${String(r.finished || "").replace("T", " ")} (${r.minutes} min)` +
          ((r.skipped || []).length ? ` · no history for ${r.skipped.join(", ")}` : "")),
      el("p", { class: "muted small" }, "Money is on a $100,000 account risking $500 (0.5%) a trade, the desk's own size, with no compounding so every year counts the same. Costs are included. The grey line is simply holding $100,000 of SPY."));
  }

  function fighters(b, m) {
    const rank = at(b, m);
    return el("div", { class: "bt-fighters" }, highlighted(b).map((name) => {
      const row = b.fighters.find((x) => x.name === name), fi = row;
      if (!row) return null;
      const s = row.result, pos = rank.findIndex((x) => x.f.name === fi.name);
      const v = m == null ? s.dollars : (s.curve[m] || 0);
      return el("div", { class: "bt-fighter" + (pos === 0 && v !== 0 ? " lead" : ""), style: `--c:${colorOf(b, fi.name)}` },
        el("div", { class: "bt-f-head" }, el("span", { class: "bt-swatch", "aria-hidden": "true" }),
          el("b", {}, fi.name), el("span", { class: "muted small" }, fi.by),
          el("button", { class: "bt-x", type: "button", title: "Stop highlighting", "aria-label": `Stop highlighting ${fi.name}`, onclick: () => toggle(fi.name) }, "×"),
          pos === 0 && v !== 0 ? el("span", { class: "bt-crown", title: "In the lead" }, "👑") : null),
        el("div", { class: "bt-money num " + tone(v) }, money(v)),
        el("div", { class: "muted small" }, m == null
          ? `${s.trades} trades · ${s.win_rate == null ? "—" : s.win_rate + "% won"} · ${s.avg_r >= 0 ? "+" : "−"}${Math.abs(s.avg_r).toFixed(2)}R a trade · ${verdictChip(s.verdict).textContent}`
          : `place ${pos + 1} of ${rank.length}`),
        m == null ? el("div", { class: "muted small" }, `Worst drop ${money(-s.worst_drop)} · ${s.winning_months} up months, ${s.losing_months} down`) : null,
        m == null && s.qqq ? el("div", { class: "small" }, "On QQQ alone: ", el("b", { class: tone(s.qqq.dollars) }, money(s.qqq.dollars)),
          ` · ${s.qqq.trades} trades · ${s.qqq.win_rate == null ? "—" : s.qqq.win_rate + "% won"}`) : null,
        el("div", { class: "muted small bt-what" }, fi.what));
    }));
  }

  // The race: cumulative dollars by month, one line per fighter plus SPY buy-and-hold.
  function race(b, m) {
    const months = b.months || [];
    const last = m == null ? months.length - 1 : m;
    const narrow = window.innerWidth < 600;  // phones: a taller, narrower canvas so the text stays readable
    const W = narrow ? 380 : 720, H = narrow ? 300 : 260, L = narrow ? 70 : 84, Rm = narrow ? 70 : 118, T = 12, B = 26;
    const hl = highlighted(b);
    const lines = hl.map((n) => b.fighters.find((x) => x.name === n)).filter(Boolean)
      .map((f) => ({ name: f.name, c: colorOf(b, f.name), v: f.result.curve }));
    const rest = b.fighters.filter((f) => !hl.includes(f.name)).map((f) => f.result.curve);
    const spy = (b.spy || []).map((x) => x == null ? null : x);
    const all = [0, ...lines.flatMap((l) => l.v), ...rest.flat(), ...spy.filter((x) => x != null)];
    let lo = Math.min(...all), hi = Math.max(...all);
    const raw = Math.max(hi - lo, 1000) / 4, mag = 10 ** Math.floor(Math.log10(raw));
    const stepV = [1, 2, 2.5, 5, 10].map((k) => k * mag).find((k) => k >= raw);  // round dollar gridlines
    lo = Math.floor(lo / stepV) * stepV; hi = Math.ceil(hi / stepV) * stepV;
    const X = (i) => L + (months.length > 1 ? i / (months.length - 1) : 0) * (W - L - Rm);
    const Y = (v) => T + (hi - v) / (hi - lo) * (H - T - B);
    const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "bt-race", role: "img",
      "aria-label": `Cumulative result by month, ${months[0]} to ${months[last]}` });
    // grid: 4 horizontal lines with dollar labels
    for (let v = lo; v <= hi + 1e-6; v += stepV) {
      const y = Y(v);
      svg.append(svgEl("line", { x1: L, x2: W - Rm, y1: y, y2: y, class: "bt-grid" }));
      const t = svgEl("text", { x: L - 6, y: y + 4, class: "bt-axis", "text-anchor": "end" }); t.textContent = money(v).replace("+", ""); svg.append(t);
    }
    svg.append(svgEl("line", { x1: L, x2: W - Rm, y1: Y(0), y2: Y(0), class: "bt-zero" }));
    // year ticks
    months.forEach((mo, i) => {
      if (!mo.endsWith("-01")) return;  // a label at each January
      const t = svgEl("text", { x: X(i), y: H - 8, class: "bt-axis", "text-anchor": "middle" }); t.textContent = mo.slice(0, 4); svg.append(t);
    });
    const path = (v, upto) => v.slice(0, upto + 1).map((x, i) => x == null ? null : `${X(i).toFixed(1)},${Y(x).toFixed(1)}`)
      .filter(Boolean).map((p, i) => (i ? "L" : "M") + p).join("");
    rest.forEach((v) => svg.append(svgEl("path", { d: path(v, last), class: "bt-rest" })));
    if (spy.some((x) => x != null)) svg.append(svgEl("path", { d: path(spy, last), class: "bt-spy" }));
    const ends = [];
    lines.forEach((l) => {
      svg.append(svgEl("path", { d: path(l.v, last), fill: "none", stroke: l.c, "stroke-width": 2, "stroke-linejoin": "round" }));
      const v = l.v[last] || 0;
      svg.append(svgEl("circle", { cx: X(last), cy: Y(v), r: 4, fill: l.c, class: "bt-dot" }));
      ends.push({ name: l.name, y: Y(v), c: l.c });
    });
    // direct labels at the line ends, nudged apart so they never overlap
    ends.sort((a, c) => a.y - c.y);
    for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < 14) ends[i].y = ends[i - 1].y + 14;
    const maxLen = narrow ? 9 : 16;  // long names are shortened at the line end; the cards and table have them in full
    ends.forEach((e) => { const t = svgEl("text", { x: X(last) + 8, y: e.y + 4, class: "bt-label" });
      t.textContent = e.name.length > maxLen ? e.name.slice(0, maxLen - 1) + "…" : e.name; svg.append(t); });
    // hover: crosshair + tooltip
    const hair = svgEl("line", { y1: T, y2: H - B, class: "bt-hair", visibility: "hidden" });
    svg.append(hair);
    const tip = el("div", { class: "bt-tip", hidden: true });
    const box = el("div", { class: "bt-race-box" }, svg, tip);
    svg.addEventListener("pointermove", (ev) => {
      const r = svg.getBoundingClientRect(), x = (ev.clientX - r.left) / r.width * W;
      const i = Math.max(0, Math.min(last, Math.round((x - L) / (W - L - Rm) * (months.length - 1))));
      hair.setAttribute("x1", X(i)); hair.setAttribute("x2", X(i)); hair.setAttribute("visibility", "visible");
      const rows = lines.map((l) => ({ n: l.name, c: l.c, v: l.v[i] || 0 })).sort((a, c) => c.v - a.v);
      fill(tip, el("b", {}, months[i]), rows.map((q) => el("div", {}, el("span", { class: "bt-swatch", style: `--c:${q.c}` }), `${q.n} ${money(q.v)}`)),
        spy[i] != null ? el("div", { class: "muted" }, `SPY held ${money(spy[i])}`) : null);
      tip.hidden = false;
      tip.style.left = Math.min(r.width - 150, Math.max(0, (X(i) / W) * r.width + 10)) + "px";
    });
    svg.addEventListener("pointerleave", () => { hair.setAttribute("visibility", "hidden"); tip.hidden = true; });
    return box;
  }

  function rounds(b, m) {
    const rs = b.rounds || [];
    if (!rs.length) return null;
    const upYear = m == null ? null : (b.months[m] || "").slice(0, 4);
    // During a replay a year's result is only what had happened by the replayed month.
    const yearOf = (f, year) => {
      if (upYear !== year) return (f.result.years[year] || {}).dollars || 0;
      const c = f.result.curve, first = b.months.findIndex((mo) => mo.startsWith(year));
      return (c[m] || 0) - (first > 0 ? c[first - 1] || 0 : 0);
    };
    const who = (x) => el("span", {}, x.f.name, " ", el("b", { class: "num " + tone(x.v) }, money(x.v)));
    return el("div", {},
      el("h3", {}, "Round by round (one round per year)"),
      el("p", { class: "muted small" }, "Only fighters with 100+ trades over the five years."),
      el("div", { class: "bt-scroll" }, el("table", { class: "grid-table" },
        el("thead", {}, el("tr", {}, ["Year", "🏆 Winner", "2nd", "3rd", "Best AI method"].map((h) => el("th", {}, h)))),
        el("tbody", {}, rs.filter((r) => upYear == null || r.year <= upYear).map((r) => {
          const ranked = b.fighters.filter((f) => f.result.trades >= 100)
            .map((f) => ({ f, v: yearOf(f, r.year) })).sort((a, c) => c.v - a.v);
          const ai = ranked.find((x) => x.f.group === "AI");
          return el("tr", {}, el("td", {}, r.year + (upYear === r.year ? " (so far)" : "")),
            ranked.slice(0, 3).map((x) => el("td", { class: "small" }, who(x))),
            el("td", { class: "small" }, ai ? who(ai) : "—"));
        })))));
  }

  // What the data says: the edge before costs, what costs take, and what would have to change.
  function dataSays(b) {
    const x = b.insights;
    if (!x || !x.fighters) return null;
    const R = (v) => (v >= 0 ? "+" : "−") + Math.abs(v).toFixed(3) + "R";
    const bg = x.best_gross || {};
    const lines = [
      `${x.edge_before_costs} of ${x.fighters} methods make money before trading costs; ${x.edge_after_costs} still do after them.`,
      `The typical method makes ${R(x.median_gross_r)} a trade before costs, and costs take ${x.median_cost_r.toFixed(3)}R from every trade.`,
      bg.name ? `Biggest raw edge: ${bg.name}, ${R(bg.gross_avg_r)} a trade, with costs of ${bg.cost_r.toFixed(3)}R.` : null,
      x.cost_vs_edge ? (x.cost_vs_edge > 1
        ? `For it to pay, its costs per trade would have to fall about ${x.cost_vs_edge.toFixed(1)}×: the same spread and slippage spread over a bigger move (wider stops, longer holds) or cheaper fills (limit orders instead of market orders).`
        : `Its edge is bigger than its costs: this one survives them.`) : null,
    ].filter(Boolean);
    return el("div", { class: "bt-says" }, el("h3", {}, "What the data says"), el("ul", {}, lines.map((t) => el("li", { class: "small" }, t))));
  }

  function verdictChip(v) {
    const cls = v === "Passed" ? "up" : v === "Close" ? "" : "down";
    const txt = v === "Passed" ? "✓ Passed" : v === "Close" ? "Close" : v === "Failed" ? "✗ Failed" : v || "—";
    return el("span", { class: "bt-chip " + cls }, txt);
  }

  // Every fighter, ranked (by the replayed month during a replay). Tap a row to highlight it.
  function leaderboard(b, m) {
    const hl = highlighted(b);
    let rows = at(b, m).filter((x) => group === "all" || (group === "Academy" ? ["Academy", "Guest"].includes(x.f.group || "Academy") : x.f.group === group));
    const groups = GROUPS.filter(([k]) => k === "all" || b.fighters.some((f) => k === "Academy" ? ["Academy", "Guest"].includes(f.group) : f.group === k));
    const total = rows.length;
    if (!showAll) rows = rows.slice(0, 15);
    const place = new Map(at(b, m).map((x, i) => [x.f.name, i + 1]));
    const seg = el("div", { class: "perf-tabs", role: "tablist", "aria-label": "Which fighters" }, groups.map(([k, label]) =>
      el("button", { type: "button", role: "tab", "aria-selected": String(k === group), class: k === group ? "seg on" : "seg",
        onclick: () => { group = k; render(playing ? upTo : undefined); } }, label)));
    return el("div", {},
      el("div", { class: "card-head" }, el("h3", {}, `Leaderboard (${b.fighters.length} fighters)`), seg),
      el("p", { class: "muted small" }, "Passed means: made money over the five years, made money in at least 4 of the 5 years, and won by more than chance usually allows (a score of 2 or more over 100+ trades). Tap a row to draw its line."),
      el("div", { class: "bt-scroll" }, el("table", { class: "grid-table bt-board" },
        el("thead", {}, el("tr", {}, ["#", "Method", "Result", "Trades", "Won", "Per trade", "Before costs", "Costs", "Up years", "Verdict", "QQQ alone"]
          .map((h, i) => el("th", { class: i >= 2 && i !== 9 ? "r" : "", title: i === 6 ? "The same trades with no spread or slippage: the edge itself" : i === 7 ? "What spread and slippage take from every trade" : null }, h)))),
        el("tbody", {}, rows.map((x) => {
          const s = x.f.result, c = colorOf(b, x.f.name);
          return el("tr", { class: "bt-row" + (c ? " on" : ""), tabindex: "0", role: "button", "aria-pressed": String(!!c),
            style: c ? `--c:${c}` : "", onclick: () => toggle(x.f.name),
            onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(x.f.name); } } },
            el("td", { class: "num" }, String(place.get(x.f.name))),
            el("td", {}, c ? el("span", { class: "bt-swatch", style: `--c:${c}` }) : null, el("b", {}, x.f.name),
              el("span", { class: "chip small" }, x.f.group || "Academy"), el("div", { class: "muted small" }, x.f.what)),
            el("td", { class: "r num " + tone(x.v) }, money(x.v)),
            el("td", { class: "r num" }, String(s.trades)),
            el("td", { class: "r num" }, s.win_rate == null ? "—" : s.win_rate + "%"),
            el("td", { class: "r num " + tone(s.avg_r) }, (s.avg_r >= 0 ? "+" : "−") + Math.abs(s.avg_r).toFixed(2) + "R"),
            el("td", { class: "r num " + tone(s.gross_avg_r) }, s.gross_avg_r == null ? "—" : (s.gross_avg_r >= 0 ? "+" : "−") + Math.abs(s.gross_avg_r).toFixed(3) + "R"),
            el("td", { class: "r num muted" }, s.cost_r == null ? "—" : "−" + s.cost_r.toFixed(3) + "R"),
            el("td", { class: "r num" }, `${s.up_years}/${Object.keys(s.years).length}`),
            el("td", {}, verdictChip(s.verdict)),
            el("td", { class: "r num " + (s.qqq ? tone(s.qqq.dollars) : "") }, s.qqq ? money(s.qqq.dollars) : "—"));
        })))),
      total > 15 ? el("button", { class: "btn", type: "button", onclick: () => { showAll = !showAll; render(playing ? upTo : undefined); } },
        showAll ? "Show the top 15" : `Show all ${total}`) : null);
  }

  function verdict(b) {
    if (rep.status !== "done" || !b.leader) return null;
    const top = b.fighters[0];
    const passed = b.passed || [];
    const spyEnd = (b.spy || []).filter((x) => x != null).pop();
    const best = b.best_of_group || {};
    return el("div", { class: "bt-verdict" },
      el("b", {}, `🏆 ${top.name} wins ${round === "swing" ? "the Swing Round" : "the Grand Battle"}`),
      el("span", {}, ` with ${money(top.result.dollars)} over ${top.result.trades} trades.`),
      el("div", { class: "small" }, passed.length
        ? ["Passed the five-year test: ", el("b", {}, passed.join(", ")), ". Worth a closer look before anything goes on the desk."]
        : "No method passed the five-year test (money made, in 4 of 5 years, by more than chance). None is ready for the desk."),
      el("div", { class: "muted small" }, "Best of each group: " + Object.entries(best).map(([g, n]) => `${g}: ${n}`).join(" · ")),
      spyEnd != null ? el("div", { class: "muted small" }, `For scale: holding $100,000 of SPY made ${money(spyEnd)}.`) : null);
  }

  function render(m) {
    fill($("bt-status"), status());
    const b = rep && rep.board;
    const box = $("bt-arena");
    if (!b || !b.fighters || !b.fighters.length) { fill(box, null); return; }
    const mo = m == null ? upTo : m;
    fill(box,
      m == null ? verdict(b) : el("div", { class: "bt-clock" }, el("span", { class: "dot live" }), el("b", {}, b.months[m])),
      m == null ? dataSays(b) : null,
      fighters(b, mo),
      race(b, mo),
      el("div", { class: "bt-controls" },
        rep.status === "done" ? el("button", { class: "btn", type: "button", onclick: playing ? stop : play }, playing ? "Stop replay" : "▶ Replay the five years") : null),
      leaderboard(b, mo),
      rounds(b, mo));
  }

  function play() {
    const b = rep && rep.board;
    if (!b) return;
    playing = true;
    let m = 0;
    const step = () => {
      if (!playing) return;
      upTo = m; render(m);
      m++;
      if (m < b.months.length) frame = setTimeout(step, 160); else stop();
    };
    step();
  }
  function stop(quiet) { playing = false; clearTimeout(frame); upTo = null; if (quiet !== true) render(); }

  document.addEventListener("DOMContentLoaded", () => { const b = $("bt-run"); if (b) b.addEventListener("click", start); });
  return { poll };
})();
