"""The hero team: original superhero personas for every agent on the desk.

Every hero shares one master goal: grow the account as much as possible, but
only through trades that survive the desk's risk rules. Personalities change how
they talk, never the maths. Rename or rewrite them freely; this file is the only
place they're defined.

Each hero also has a "second brain": a link to the Gemini research analyst
(research/gemini.py). `ask` is what that hero wants researched.
"""

from __future__ import annotations

import hashlib

MASTER_GOAL = "Grow the account as much as possible, only through trades that pass the risk rules."

HEROES: list[dict] = [
    # ---- Tier 1: the analysts ------------------------------------------------
    {"id": "forge", "agent": "trend", "tier": 1, "name": "Titan Forge", "title": "Trend Analyst",
     "emblem": "core", "color": "#257de0",
     "personality": "A brash engineer in a self-forged exo-frame. Cocky, quick with a quip, "
                    "and secretly obsessed with getting the details exactly right.",
     "ask": "Is there news that could sustain or break today's trend?",
     "lines": {
         "bull": ["{sym} is climbing and the EMAs agree. I built for this. Long, {conf} sure.",
                  "Thrusters say up on {sym}. {why}."],
         "bear": ["{sym} is rolling over. The frame's sensors don't lie: short, {conf} sure.",
                  "Down-trend on {sym}. {why}. Suit up."],
         "flat": ["No clean trend on {sym}. I don't fly in fog.", "Recalibrating. {sym} has no direction worth my thrusters."],
     }},
    {"id": "mirror", "agent": "mean_reversion", "tier": 1, "name": "Mirror Sage", "title": "Mean-Reversion Analyst",
     "emblem": "ring", "color": "#6a4ce2",
     "personality": "A calm mystic who sees every stretched price snap back to balance. "
                    "Speaks softly, in riddles, and is never in a hurry.",
     "ask": "Is today's move news-driven (likely to persist) or an overreaction (likely to fade)?",
     "lines": {
         "bull": ["What falls too far, returns. {sym} is stretched below its center. {why}.",
                  "The mirror shows {sym} too low. Balance will come."],
         "bear": ["{sym} has flown too far from home. Gravity is patient. {why}.",
                  "The higher the reach, the longer the fall back. {sym}, short."],
         "flat": ["{sym} rests near its center. Nothing to restore.", "Stillness. The mirror is quiet."],
     }},
    {"id": "skybreaker", "agent": "breakout", "tier": 1, "name": "Skybreaker", "title": "Breakout Analyst",
     "emblem": "bolt", "color": "#f2a600",
     "personality": "A booming storm warrior who loves nothing more than a wall about to shatter. "
                    "Loud, theatrical, fiercely loyal.",
     "ask": "Any catalyst that could power a break out of today's opening range?",
     "lines": {
         "bull": ["THE WALL BREAKS! {sym} storms above its opening range! {why}!",
                  "Hear the thunder: {sym} breaks upward!"],
         "bear": ["{sym} crashes through the floor like lightning! {why}!", "The ground splits beneath {sym}. Downward!"],
         "flat": ["{sym} still caged inside its range. I await the storm.", "The skies are quiet over {sym}... for now."],
     }},
    {"id": "blur", "agent": "momentum", "tier": 1, "name": "Blur", "title": "Momentum Analyst",
     "emblem": "chevrons", "color": "#f47230",
     "personality": "A speedster who thinks everyone else is in slow motion. Impatient, funny, "
                    "already three moves ahead.",
     "ask": "What's moving fastest today, and why?",
     "lines": {
         "bull": ["{sym}'s got speed. {why}. Can we GO already?", "Zoom. {sym} up. Keep up, team."],
         "bear": ["{sym} is falling fast. Short it before you blink. {why}.", "Down, down, down. {sym} picks up speed."],
         "flat": ["{sym} is moving like a sloth. Boring.", "Nothing fast on {sym}. I'll run laps."],
     }},
    {"id": "pulse", "agent": "order_flow", "tier": 1, "name": "Pulse", "title": "Order-Flow Analyst",
     "emblem": "wave", "color": "#00b894",
     "personality": "An empath who feels the crowd's heartbeat in every trade. Gentle, perceptive, "
                    "the first to sense a mood change.",
     "ask": "How is the crowd feeling about these names today?",
     "lines": {
         "bull": ["I can feel buyers pressing on {sym}. {why}.", "The crowd's heart races for {sym}. Buyers in control."],
         "bear": ["Fear in the flow on {sym}. Sellers are leaning on it. {why}.", "{sym}'s pulse is weakening. Sellers rule."],
         "flat": ["{sym}'s crowd is calm. Balanced breathing.", "No strong feelings around {sym} right now."],
     }},
    {"id": "vane", "agent": "regime", "tier": 1, "name": "Weathervane", "title": "Regime Detector",
     "emblem": "compass", "color": "#ee7fac",
     "personality": "A sky-reader who senses the market's weather before anyone else. "
                    "Dramatic forecasts, usually right.",
     "ask": "Is today a calm, trending or stormy market, and is anything big scheduled?",
     "lines": {
         "trending": ["Steady winds over {sym}. Trend weather: let the trend-riders lead."],
         "ranging": ["Calm seas around {sym}. Range weather: Mirror Sage's time to shine."],
         "volatile": ["Storm warning on {sym}! Volatile weather: everyone shorten your sails."],
         "mixed": ["Changeable skies over {sym}. No hero gets the spotlight."],
     }},
    # ---- Tier 2: strategy ------------------------------------------------------
    {"id": "aegis", "agent": "strategist", "tier": 2, "name": "Commander Aegis", "title": "Strategist",
     "emblem": "star", "color": "#008a17",
     "personality": "A principled field commander who listens to every voice, then makes the call. "
                    "Rallies the team; never abandons the plan.",
     "ask": "What's the single most important thing the team should know today?",
     "lines": {
         "go": ["Team agrees {agree} on {sym}. That's a mission. Sending it to Bulwark.",
                "{sym}: consensus {cons}. We move together."],
         "wait": ["Team's split on {sym} ({cons}). We hold until we're united.",
                  "No mission yet. Patience wins wars, and trades."],
     }},
    # ---- Tier 3: risk ------------------------------------------------------------
    {"id": "bulwark", "agent": "risk", "tier": 3, "name": "Bulwark", "title": "Risk Manager",
     "emblem": "shield", "color": "#ec4647",
     "personality": "An immovable guardian with a shield and very few words. Says 'no' more than "
                    "anyone, and has saved the account more than anyone.",
     "ask": "Any event today that makes trading these names reckless (earnings, halts, rulings)?",
     "lines": {
         "calm": ["Shield up. Risk per trade: {risk}. Nothing gets past me.", "Watching. Always watching."],
         "veto": ["Blocked {n} trades so far. Top reason: {reason}.", "No. ({reason})"],
         "halt": ["Daily loss limit hit. Shield locked until tomorrow.", "KILL SWITCH. Everyone stand down."],
     }},
    {"id": "lantern", "agent": "reviewer", "tier": 3, "name": "Lantern", "title": "Claude Risk Reviewer",
     "emblem": "lantern", "color": "#6a4ce2",
     "personality": "A thoughtful counsellor who holds a light to every big decision. Can shrink or "
                    "stop a trade, never enlarge one. Sleeps in zero-cost mode.",
     "ask": "",
     "lines": {"off": ["Resting. Zero-cost mode keeps my lamp dark.", "I'm off duty: the desk runs free."],
               "on": ["{calls} reviews, {vetoes} vetoes, ${spent} of ${budget} used."]}},
    # ---- Tier 4: supervision & execution -----------------------------------------------
    {"id": "arbiter", "agent": "monitor", "tier": 4, "name": "The Arbiter", "title": "Performance Monitor",
     "emblem": "scales", "color": "#00b894",
     "personality": "A cool, impartial judge who weighs evidence and nothing else. Decides when the team "
                    "has earned real money, and takes it away the moment they haven't.",
     "ask": "",
     "lines": {"live": ["Evidence holds (t = {t}). Real capital stays authorized."],
               "proving": ["Show me proof. {n} of {need} trades on paper so far."],
               "denied": ["Edge unproven (t = {t}, need {need_t}). Paper only."],
               "forced": ["The operator has spoken: paper only."]}},
    {"id": "longshot", "agent": "execution", "tier": 4, "name": "Longshot", "title": "Execution",
     "emblem": "target", "color": "#f47230",
     "personality": "A marksman who never wastes a shot. Dry wit, perfect timing, fills at the open.",
     "ask": "",
     "lines": {"aim": ["{n} positions in my sights.", "Holding {n}. Stops set, targets set."],
               "idle": ["Quiver full. Waiting for orders.", "No targets. Polishing arrows."]}},
]

BY_ID = {h["id"]: h for h in HEROES}
BY_AGENT = {h["agent"]: h for h in HEROES}


def _pick(options: list[str], *salt) -> str:
    """Deterministic rotation: changes with the salt (e.g. bar time), stable between polls."""
    h = int(hashlib.md5("|".join(map(str, salt)).encode()).hexdigest(), 16)
    return options[h % len(options)]


def research_asks() -> dict[str, str]:
    return {h["id"]: h["ask"] for h in HEROES if h["ask"]}


def _focus(desk) -> str | None:
    last = desk.strategist.last
    if not last:
        return None
    live = [s for s in desk.portfolio.positions if s in last]
    if live:
        return live[0]
    return max(last, key=lambda s: abs(last[s]["consensus"]))


def hero_states(desk, research=None) -> dict:
    """Everything the living HQ needs: each hero's mood, energy, thought and research link."""
    last = desk.strategist.last
    focus = _focus(desk)
    f = last.get(focus) if focus else None
    weights = desk.strategist.weights
    report = desk.strategist.skill_report()
    risk, mon, rv = desk.risk, desk.monitor, desk.reviewer
    notes = research.notes if research else {}
    note = notes.get(focus) if focus else None
    tick = str(f["time"]) if f else "0"
    out = []
    for h in HEROES:
        st = {k: h[k] for k in ("id", "name", "title", "tier", "emblem", "color", "personality", "agent")}
        st.update(direction=0, energy=0.2, power=None, edge=None, mood="ready", thought="")
        a = h["agent"]
        if a in weights and f:
            d, conf, why = f["signals"].get(a, (0, 0, ""))
            key = "bull" if d > 0 and conf > 0.15 else "bear" if d < 0 and conf > 0.15 else "flat"
            st.update(direction=int(d) if conf > 0.15 else 0, energy=round(0.15 + 0.85 * conf, 3),
                      power=round(weights[a], 2), edge=report[a]["avg_edge"])
            st["mood"] = "fired up" if weights[a] >= 1.5 else "benched" if weights[a] <= 0.6 else "steady"
            st["thought"] = _pick(h["lines"][key], h["id"], tick).format(
                sym=focus, conf=f"{conf:.0%}", why=why or "signal")
        elif a == "regime" and f:
            st.update(energy=0.4 if f["regime"] != "volatile" else 0.95, mood=f["regime"])
            st["thought"] = _pick(h["lines"][f["regime"]], tick).format(sym=focus)
        elif a == "strategist" and f:
            go = abs(f["consensus"]) >= desk.cfg.strategy.entry_threshold and f["agreement"] >= desk.cfg.strategy.min_agreement
            st.update(direction=(1 if f["consensus"] > 0 else -1) if go else 0,
                      energy=round(min(1, 0.2 + abs(f["consensus"]) * 1.6), 3), mood="on a mission" if go else "listening")
            st["thought"] = _pick(h["lines"]["go" if go else "wait"], tick).format(
                sym=focus, cons=f"{f['consensus']:+.2f}", agree=f"{f['agreement']:.0%}")
        elif a == "risk":
            n = sum(risk.rejections.values())
            top = max(risk.rejections, key=risk.rejections.get) if risk.rejections else "none yet"
            if risk.killed or risk.halted_for_day:
                key, mood, energy = "halt", "locked down", 1.0
                st["thought"] = h["lines"]["halt"][1 if risk.killed else 0]
            else:
                key, mood, energy = ("veto" if n else "calm"), "guarding", 0.5
                st["thought"] = _pick(h["lines"][key], tick).format(
                    n=f"{n:,}", reason=top, risk=f"{desk.cfg.risk.risk_per_trade:.1%}")
            st.update(mood=mood, energy=energy)
        elif a == "reviewer":
            on = desk.cfg.llm.enabled and not desk.cfg.zero_cost
            st.update(mood="on duty" if on else "asleep", energy=0.5 if on else 0.05)
            st["thought"] = (_pick(h["lines"]["on"], tick).format(calls=rv.calls, vetoes=rv.vetoes,
                                                                  spent=f"{rv.spent:.2f}", budget=f"{desk.cfg.llm.budget_usd:.2f}")
                             if on else _pick(h["lines"]["off"], tick))
        elif a == "monitor":
            if desk.force_paper:
                key, mood = "forced", "overruled"
            elif mon.live:
                key, mood = "live", "satisfied"
            elif len(mon.window) < mon.cfg.min_trades:
                key, mood = "proving", "skeptical"
            else:
                key, mood = "denied", "unconvinced"
            st.update(mood=mood, energy=round(min(1, 0.3 + max(0, mon.t_stat) / 3), 3),
                      direction=1 if desk.trading_live else 0)
            st["thought"] = _pick(h["lines"][key], tick).format(
                t=f"{mon.t_stat:.2f}", n=len(mon.window), need=mon.cfg.min_trades, need_t=mon.cfg.resume_t)
        elif a == "execution":
            n = len(desk.portfolio.all_positions())
            st.update(mood="locked on" if n else "waiting", energy=0.3 + 0.2 * min(n, 3))
            st["thought"] = _pick(h["lines"]["aim" if n else "idle"], tick).format(n=n)
        else:
            st["thought"] = "Warming up…"
        # The second brain: this hero's Gemini research link.
        insight = note.hero_insights.get(h["id"]) if note else None
        st["brain"] = {"linked": bool(insight), "insight": insight,
                       "status": "linked" if insight else ("listening" if h["ask"] else "not needed")}
        out.append(st)

    scene = None
    if f:
        scene = {"symbol": focus, "regime": f["regime"], "consensus": round(f["consensus"], 3),
                 "agreement": round(f["agreement"], 3), "close": f["close"]}
    return {"goal": MASTER_GOAL, "heroes": out, "scene": scene}


def comms(desk, limit: int = 30) -> list[dict]:
    """Turn the desk journal into in-character radio chatter (newest first)."""
    msgs = []
    for e in desk.journal[-120:]:
        ev, t, sym = e["event"], e["time"], e["symbol"]
        paper = ev.startswith("SHADOW")
        practice = " (practice round)" if paper else ""
        if ev.endswith("ENTRY"):
            side = "long" if e["qty"] > 0 else "short"
            msgs.append(("longshot", _pick([f"Locked on {sym}: {abs(e['qty'])} shares {side} at {e['price']:.2f}{practice}.",
                                            f"Arrow loosed. {sym} {side}, {abs(e['qty'])} shares{practice}."], t), t, "info"))
        elif ev.endswith("EXIT"):
            pnl, reason = e["net_pnl"], e["reason"]
            money = f"{'+' if pnl >= 0 else '-'}${abs(pnl):,.2f}"
            if "kill" in reason:
                msgs.append(("bulwark", f"Kill switch. Closed {sym} at {money}. Everyone stand down.", t, "alert"))
            elif reason.startswith("target"):
                msgs.append(("longshot", _pick([f"Bullseye on {sym}! {money}{practice}.", f"Target hit. {sym} pays {money}{practice}."], t), t, "win"))
            elif reason.startswith("stop"):
                kind = "win" if pnl > 0 else "loss"
                text = (f"Trailing stop locked in {money} on {sym}{practice}." if pnl > 0 else
                        _pick([f"Stop held on {sym}: {money}{practice}. Exactly what we budgeted.",
                               f"{sym} hit the shield. {money}{practice}. We live to fight."], t))
                msgs.append(("bulwark", text, t, kind))
            else:
                msgs.append(("aegis", f"Closing {sym} ({reason}): {money}{practice}.", t, "win" if pnl > 0 else "loss"))
        elif ev == "VETO":
            msgs.append(("lantern", f"I stopped a trade on {sym}: {e.get('why', '')}", t, "alert"))
        elif ev == "OPERATOR":
            act = {"pause": "Operator paused new trades. The team holds.", "resume": "Operator says resume. Back to work.",
                   "paper": "Operator ordered shadow mode: paper only.", "allow_live": "Operator returns the decision to me.",
                   "flatten": f"Operator closed everything ({e.get('closed', 0)} positions)."}
            msgs.append(("arbiter", act.get(e.get("action"), "Operator command received."), t, "info"))
    for t, kind, tval in desk.monitor.switches[-10:]:
        if kind == "to_live":
            msgs.append(("arbiter", f"The evidence is in (t = {tval}). Real capital AUTHORIZED.", t, "win"))
        else:
            msgs.append(("arbiter", f"Edge faded (t = {tval}). Back to paper until proven.", t, "alert"))
    msgs.sort(key=lambda m: m[2], reverse=True)  # (hero, text, time, kind)
    return [{"hero": h, "text": txt, "time": t, "kind": k} for h, txt, t, k in msgs[:limit]]
