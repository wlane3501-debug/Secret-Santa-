// Activity tab: "System watch", the desk's incident watcher (sentinel.py). Shows whether every part
// of the desk is healthy and, for every crash, freeze, error or restart, what caused it.
/* global el, fill, $, api */
(() => {
  const when = (t) => new Date(t * 1000).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" });
  const TONE = { "went down without warning": "serious", "program crashed": "critical", "thread crashed": "critical",
    frozen: "serious", "restarted by keep-alive": "serious", "thread stopped": "serious", "low disk": "warning", error: "warning" };

  function incident(i) {
    const details = el("details", {},
      el("summary", {}, "Technical details"),
      i.where ? el("p", { class: "small" }, "In the code: ", el("code", {}, i.where)) : null,
      i.traceback ? el("pre", { class: "small sys-pre" }, i.traceback.split("\n").slice(-12).join("\n")) : null,
      i.last_lines && i.last_lines.length ? el("div", {}, el("div", { class: "muted small" }, "What the desk was doing just before:"),
        el("pre", { class: "small sys-pre" }, i.last_lines.slice(-10).join("\n"))) : null);
    return el("li", { class: "sys-inc" },
      el("div", {}, el("span", { class: "status " + (TONE[i.kind] || "warning") }, i.kind),
        el("span", { class: "muted small" }, ` ${when(i.time)}` + (i.count > 1 ? ` · happened ${i.count} times, last ${when(i.last)}` : ""))),
      el("p", {}, el("b", {}, "Cause: "), i.cause),
      i.ai ? el("p", {}, el("b", {}, "Claude's read: "), i.ai) : null,
      el("p", { class: "muted small" }, i.message),
      el("p", { class: "small" }, el("b", {}, "What happens next: "), i.next),
      details);
  }

  function render(s) {
    const box = $("system-watch");
    if (!box) return;
    const checks = Object.entries(s.checks || {});
    fill(box,
      el("div", { class: "card-head" }, el("h2", {}, "System watch"),
        el("span", { class: "status " + (s.ok ? "good" : "serious") }, s.ok ? "● All systems running" : "▲ Something needs attention")),
      el("p", { class: "muted small" }, `${s.note} Up since ${when(s.up_since)}.` + (s.ai ? " Claude adds a short diagnosis to new incidents." : " Explanations use the free rules (add an Anthropic key and turn off zero-cost mode for Claude's diagnosis).")),
      checks.length ? el("div", { class: "sys-checks" }, checks.map(([k, c]) =>
        el("span", { class: "status " + (c.ok ? "good" : "serious") }, `${c.ok ? "●" : "▲"} ${k}: ${c.detail}`))) : null,
      (s.incidents || []).length ? el("ul", { class: "sys-list" }, s.incidents.slice(0, 15).map(incident))
        : el("p", { class: "muted small" }, "No incidents recorded. Anything that goes wrong will show up here with its cause."));
  }

  let last = 0;
  async function poll() {
    const tab = $("tab-activity");
    if (Date.now() - last < 5000) return;
    if (tab && !tab.hidden && !document.hidden) {
      last = Date.now();
      try { render(await api("/api/system")); } catch (e) { console.error("system watch:", e); }
    }
  }
  document.addEventListener("DOMContentLoaded", () => { poll(); setInterval(poll, 30000); });
  window.addEventListener("hashchange", poll);
  document.addEventListener("click", () => setTimeout(poll, 300));
})();
