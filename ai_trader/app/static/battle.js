// The Five-Year Battle (Academy tab): the Academy's top stock methods fight on five years of real
// prices. While it runs, the race chart grows stock by stock; when it's done, Replay plays the five
// years back month by month.
/* global el, fill, $, api, tone */
window.Battle = (() => {
  let rep = null, timer = null, frame = null, playing = false, upTo = null;
  const COLORS = ["var(--series-1)", "var(--series-2)", "var(--bt-3)", "var(--bt-4)"];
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
    try { rep = await api("/api/battle"); if (!playing) render(); } catch (e) { console.error("battle:", e); }
    clearTimeout(timer);
    if (rep && rep.status === "running") timer = setTimeout(() => { if (!$("tab-academy").hidden) poll(); }, 5000);
  }
  async function start() {
    $("bt-run").disabled = true;
    try {
      rep = await api("/api/battle", { method: "POST", body: JSON.stringify({ names: ["Zed", "Lux", "Pia", "James"] }) });
      render(); setTimeout(poll, 2000);
    } catch (e) { alert(e.message); $("bt-run").disabled = false; }
  }

  function colorOf(b, name) {
    const order = (rep.fighters || []).map((f) => f.name);  // colour follows the fighter, never the rank
    return COLORS[Math.max(0, order.indexOf(name)) % COLORS.length];
  }

  // Standings at a given month (or the end): dollars so far per fighter.
  function at(b, m) {
    return b.fighters.map((f) => ({ f, v: f.result.curve[m == null ? f.result.curve.length - 1 : m] || 0 }))
      .sort((a, c) => c.v - a.v);
  }

  function status() {
    const r = rep || { status: "never" };
    const btn = $("bt-run");
    btn.disabled = r.status === "running";
    btn.textContent = r.status === "running" ? "Battle running…" : r.status === "done" ? "Run the battle again" : "Start the battle";
    if (r.status === "never") return el("p", { class: "muted small" }, "Zed, Lux and Pia, the top three stock methods on the Master Scorer's board, and James, the key-level breakout from your video, each trade every day of the last five years on your watchlist and QQQ. It downloads about five years of 5-minute prices, one stock at a time, so the first run takes a while (roughly 15 to 40 minutes). The desks keep trading meanwhile.");
    if (r.status === "error") return el("p", { class: "error" }, r.error);
    if (r.status === "stopped") return el("p", { class: "muted small" }, "The last battle stopped before it finished. Start it again: prices it already downloaded are kept.");
    const n = (r.symbols || []).length, d = (r.done || []).length;
    return el("div", {},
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
    return el("div", { class: "bt-fighters" }, (rep.fighters || []).map((fi) => {
      const row = b.fighters.find((x) => x.name === fi.name);
      if (!row) return null;
      const s = row.result, pos = rank.findIndex((x) => x.f.name === fi.name);
      const v = m == null ? s.dollars : (s.curve[m] || 0);
      return el("div", { class: "bt-fighter" + (pos === 0 && v !== 0 ? " lead" : ""), style: `--c:${colorOf(b, fi.name)}` },
        el("div", { class: "bt-f-head" }, el("span", { class: "bt-swatch", "aria-hidden": "true" }),
          el("b", {}, fi.name), el("span", { class: "muted small" }, fi.by),
          pos === 0 && v !== 0 ? el("span", { class: "bt-crown", title: "In the lead" }, "👑") : null),
        el("div", { class: "bt-money num " + tone(v) }, money(v)),
        el("div", { class: "muted small" }, m == null
          ? `${s.trades} trades · ${s.win_rate == null ? "—" : s.win_rate + "% won"} · ${s.avg_r >= 0 ? "+" : "−"}${Math.abs(s.avg_r).toFixed(2)}R a trade`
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
    const W = narrow ? 380 : 720, H = narrow ? 300 : 260, L = narrow ? 58 : 64, Rm = narrow ? 44 : 76, T = 12, B = 26;
    const lines = b.fighters.map((f) => ({ name: f.name, c: colorOf(b, f.name), v: f.result.curve }));
    const spy = (b.spy || []).map((x) => x == null ? null : x);
    const all = [0, ...lines.flatMap((l) => l.v), ...spy.filter((x) => x != null)];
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
    ends.forEach((e) => { const t = svgEl("text", { x: X(last) + 8, y: e.y + 4, class: "bt-label" }); t.textContent = e.name; svg.append(t); });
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
    const soFar = (name, year) => {
      const c = b.fighters.find((x) => x.name === name).result.curve;
      const first = b.months.findIndex((mo) => mo.startsWith(year));
      return (c[m] || 0) - (first > 0 ? c[first - 1] || 0 : 0);
    };
    const names = (rep.fighters || []).map((f) => f.name).filter((n) => b.fighters.some((x) => x.name === n));
    return el("div", {},
      el("h3", {}, "Round by round (one round per year)"),
      el("div", { class: "bt-scroll" }, el("table", { class: "grid-table" },
        el("thead", {}, el("tr", {}, el("th", {}, "Year"), names.map((n) => el("th", { class: "r" }, n)), el("th", {}, "Round winner"))),
        el("tbody", {}, rs.filter((r) => upYear == null || r.year <= upYear).map((r) => el("tr", {},
          el("td", {}, r.year + (upYear === r.year ? " (so far)" : "")),
          names.map((n) => {
            const v = upYear === r.year ? soFar(n, r.year) : r.results[n];
            return el("td", { class: "r num " + tone(v) + (upYear !== r.year && r.winner === n ? " bt-win" : "") }, money(v));
          }),
          el("td", {}, upYear === r.year ? "…" : r.winner ? "🏆 " + r.winner : "tie")))))),
      m == null ? el("p", { class: "small" }, "Rounds won: " + names.map((n) => `${n} ${b.round_wins[n] || 0}`).join(" · ")) : null);
  }

  function verdict(b) {
    if (rep.status !== "done" || !b.leader) return null;
    const top = b.fighters[0], second = b.fighters[1];
    const gap = second ? top.result.dollars - second.result.dollars : 0;
    const spyEnd = (b.spy || []).filter((x) => x != null).pop();
    return el("div", { class: "bt-verdict" },
      el("b", {}, `🏆 ${top.name} wins the Five-Year Battle`),
      el("span", {}, ` with ${money(top.result.dollars)} over ${top.result.trades} trades` +
        (second ? `, ${money(gap).replace("+", "")} ahead of ${second.name}.` : ".")),
      top.result.dollars <= 0 ? el("div", { class: "small" }, "Nobody made money over the five years, so none of these is ready for the desk.") : null,
      spyEnd != null ? el("div", { class: "muted small" }, `For scale: holding $100,000 of SPY made ${money(spyEnd)}. A day-trading method risks far less money at a time, so the fair test is whether it makes money steadily, in most years.`) : null);
  }

  function render(m) {
    fill($("bt-status"), status());
    const b = rep && rep.board;
    const box = $("bt-arena");
    if (!b || !b.fighters || !b.fighters.length) { fill(box, null); return; }
    const mo = m == null ? upTo : m;
    fill(box,
      m == null ? verdict(b) : el("div", { class: "bt-clock" }, el("span", { class: "dot live" }), el("b", {}, b.months[m])),
      fighters(b, mo),
      race(b, mo),
      el("div", { class: "bt-controls" },
        rep.status === "done" ? el("button", { class: "btn", type: "button", onclick: playing ? stop : play }, playing ? "Stop replay" : "▶ Replay the five years") : null),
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
  function stop() { playing = false; clearTimeout(frame); upTo = null; render(); }

  document.addEventListener("DOMContentLoaded", () => { const b = $("bt-run"); if (b) b.addEventListener("click", start); });
  return { poll };
})();
