"""A notes folder you can open in Obsidian (or any Markdown app): one note per day with what
both desks and the Kalshi bot did and why, the market weather and the overnight lab's findings,
linked together so the desk's lessons build up instead of being forgotten.

Folder: ~/.ai_trader/vault   (in Obsidian: "Open folder as vault" and pick it)
Written every night after the overnight lab, or any time with:  python -m ai_trader notes
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path.home() / ".ai_trader"
VAULT = ROOT / "vault"


def _read_jsonl(path: Path) -> list[dict]:
    out = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    except OSError:
        pass
    return out


def _money(v: float) -> str:
    return ("+" if v > 0 else "−" if v < 0 else "") + f"${abs(v):,.2f}"


def _desk_section(rows: list[dict], name: str) -> list[str]:
    exits = [r for r in rows if r.get("event") in ("EXIT", "LEFTOVER CLOSED") and r.get("net_pnl") is not None]
    entries = [r for r in rows if r.get("event") == "ENTRY"]
    skipped = [r for r in rows if r.get("event") == "SKIPPED"]
    if not (exits or entries or skipped):
        return [f"## {name}", "", "No trades today.", ""]
    total = sum(float(r["net_pnl"]) for r in exits)
    won = sum(1 for r in exits if float(r["net_pnl"]) > 0)
    lines = [f"## {name}", "", f"**{_money(total)}** from {len(exits)} closed trades ({won} won), {len(entries)} entries.", ""]
    by_sym = defaultdict(float)
    for r in exits:
        by_sym[r["symbol"]] += float(r["net_pnl"])
    if by_sym:
        best = max(by_sym.items(), key=lambda kv: kv[1])
        worst = min(by_sym.items(), key=lambda kv: kv[1])
        lines += [f"- Best: [[{best[0].replace('/', '-')}]] {_money(best[1])}",
                  f"- Worst: [[{worst[0].replace('/', '-')}]] {_money(worst[1])}"]
    reasons = defaultdict(lambda: [0, 0.0])
    for r in exits:
        k = str(r.get("reason", "?")).split(":")[0]
        reasons[k][0] += 1
        reasons[k][1] += float(r["net_pnl"])
    if reasons:
        lines += ["", "| How trades ended | Trades | Result |", "|---|---|---|"]
        lines += [f"| {k} | {n} | {_money(v)} |" for k, (n, v) in sorted(reasons.items(), key=lambda kv: kv[1][1])]
    if skipped:
        lines += ["", f"Skipped {len(skipped)} trades on safety checks, e.g. _{skipped[0].get('why', '')}_"]
    lines += ["", "<details><summary>Every trade</summary>", ""]
    for r in entries + exits:
        t = str(r.get("time", ""))[11:16]
        if r["event"] == "ENTRY":
            side = "BUY" if float(r.get("qty") or 0) > 0 else "SHORT"
            lines.append(f"- {t} {side} {r['symbol']} ×{abs(float(r.get('qty') or 0)):g} @ {r.get('price')} — {r.get('why', '')}")
        else:
            lines.append(f"- {t} CLOSE {r['symbol']} {_money(float(r['net_pnl']))} ({r.get('reason', '')})")
    lines += ["", "</details>", ""]
    return lines


def _kalshi_section() -> list[str]:
    try:
        book = json.loads((ROOT / "kalshi" / "book.json").read_text())
        windows = json.loads((ROOT / "kalshi" / "windows.json").read_text())
    except (OSError, ValueError):
        return []
    done = [b for b in book.get("bets", []) if b.get("status") in ("won", "lost")]
    eq = book["cash"] + sum(b["cost"] for b in book.get("bets", []) if b.get("status") == "open")
    called = [w for w in windows if w.get("result") in ("yes", "no") and w.get("p_mid") is not None]
    right = sum((w["p_mid"] >= 0.5) == (w["result"] == "yes") for w in called)
    lines = ["## Kalshi bot (paper)", "",
             f"Bankroll **${eq:,.2f}** ({_money(eq - book['start'])} since start). "
             f"{len(done)} settled bets, {sum(b['status'] == 'won' for b in done)} won, "
             f"{_money(sum(b['pnl'] for b in done))}."]
    if called:
        lines.append(f"Bitcoin 15-minute model called {right} of {len(called)} windows right ({100 * right / len(called):.0f}%).")
    return lines + [""]


def _weather_section() -> list[str]:
    try:
        from .weather import MarketWeather
        w = MarketWeather.load().for_day(date.today() + timedelta(days=1))
    except Exception:
        return []
    if w.get("state") == "unknown":
        return []
    lines = ["## Market weather for the next session", "", f"**{w['state']}** (data as of {w['as_of']})", ""]
    lines += [f"- {r}" for r in w["reasons"]] or ["- calm: nothing in bonds, credit, volatility or the yen is flashing"]
    lines += ["", f"VIX {w.get('vix')} · junk spread {w.get('hy_oas')}% · 10y−2y {w.get('curve')}% · "
                  f"real 10y {w.get('real10')}% · USD/JPY {w.get('usdjpy')} · net liquidity ${w.get('net_liquidity_t')}T", ""]
    return lines


def _lab_section() -> list[str]:
    try:
        rep = json.loads((ROOT / "lab" / "latest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    lines = ["## Overnight lab", ""]
    for market, sec in (rep.get("markets") or {}).items():
        best = sec.get("best") or []
        desc = {v["key"]: v.get("desc", v["key"]) for v in sec.get("variants", []) if "key" in v}
        lines.append(f"- **{market}**: " + (", ".join(desc.get(k, k) for k in best[:3]) + " tested better in both halves"
                                           if best else "no change beat the current settings in both halves"))
    return lines + [""]


def write_day(day: date | None = None, root: Path | None = None) -> Path:
    day = day or date.today()
    vault = root or VAULT
    (vault / "Daily").mkdir(parents=True, exist_ok=True)
    rows = _read_jsonl(ROOT / "journal" / f"{day:%Y-%m-%d}.jsonl")
    stocks = [r for r in rows if "/" not in str(r.get("symbol", ""))]
    crypto = [r for r in rows if "/" in str(r.get("symbol", ""))]
    week = f"{day.isocalendar().year}-W{day.isocalendar().week:02d}"
    body = ["---", f"date: {day}", "tags: [ai-desk, daily]", "---", "", f"# {day:%A %B} {day.day}, {day.year}", "",
            f"[[Home]] · week [[{week}]] · [[{day - timedelta(days=1)}|previous day]]", ""]
    body += _desk_section(stocks, "Stocks desk") + _desk_section(crypto, "Crypto desk")
    body += _kalshi_section() + _weather_section() + _lab_section()
    body += [f"_Written {datetime.now():%Y-%m-%d %H:%M} by the AI Desk. Add your own notes below._", "", "## My notes", ""]
    path = vault / "Daily" / f"{day}.md"
    mine = ""
    if path.exists():  # keep anything you wrote under "My notes"
        old = path.read_text(encoding="utf-8")
        if "## My notes" in old:
            mine = old.split("## My notes", 1)[1].lstrip("\n")
    path.write_text("\n".join(body) + mine, encoding="utf-8")
    _write_home(vault)
    return path


def _write_home(vault: Path) -> None:
    days = sorted((vault / "Daily").glob("*.md"), reverse=True)[:60]
    home = ["# AI Desk notes", "", "One note per day, written by the desk. Open any day; add your own thoughts under "
            "**My notes** (the desk keeps them).", "", "## Recent days", ""]
    home += [f"- [[{p.stem}]]" for p in days]
    (vault / "Home.md").write_text("\n".join(home) + "\n", encoding="utf-8")


def main() -> None:
    p = write_day()
    print(f"Wrote {p}\nOpen the folder {p.parent.parent} in Obsidian (Open folder as vault).")
