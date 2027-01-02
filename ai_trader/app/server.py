"""HTTP server for the phone app (a PWA): static shell + token-protected JSON API.

Security model:
* Every /api route needs the access token (Authorization: Bearer <token>).
  The static shell contains no data and is public so it can be installed/cached.
* The token comes from AI_TRADER_TOKEN, or is generated once and stored in
  ~/.ai_trader/token (mode 600) so a phone's saved app keeps working.
* Binds to 127.0.0.1 unless you pass --host. To reach it from a phone, use a
  private network such as Tailscale (which also gives you HTTPS), or your home
  Wi-Fi. Don't port-forward it to the open internet.
* Controls from the phone can only REDUCE risk (pause, paper only, flatten).
"""

from __future__ import annotations

import hmac
import os
import secrets
from pathlib import Path

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .runner import BacktestJobs, DeskRunner, clean

STATIC = Path(__file__).parent / "static"


def load_token() -> str:
    tok = os.environ.get("AI_TRADER_TOKEN")
    if tok:
        return tok
    path = Path.home() / ".ai_trader" / "token"
    if path.exists():
        return path.read_text().strip()
    path.parent.mkdir(mode=0o700, exist_ok=True)
    tok = secrets.token_urlsafe(24)
    path.write_text(tok)
    path.chmod(0o600)
    return tok


class SecurityHeaders(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"  # the login link carries the token
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
            "connect-src 'self'; manifest-src 'self'; worker-src 'self'; frame-ancestors 'none'"
        )
        if request.url.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp


def create_app(runner: DeskRunner, token: str, jobs: BacktestJobs | None = None) -> Starlette:
    jobs = jobs or BacktestJobs()

    def authorized(request: Request) -> bool:
        header = request.headers.get("authorization", "")
        given = header[7:] if header.lower().startswith("bearer ") else ""
        return bool(given) and hmac.compare_digest(given.encode(), token.encode())

    def guard(handler):
        async def wrapped(request: Request):
            if not authorized(request):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            return await handler(request)
        return wrapped

    async def state(request: Request):
        return JSONResponse(clean(runner.snapshot()))

    async def bars(request: Request):
        sym = request.query_params.get("symbol", "")
        try:
            n = max(20, min(400, int(request.query_params.get("n", "240"))))
            return JSONResponse(runner.bars(sym, n))
        except KeyError:
            return JSONResponse({"error": f"unknown symbol {sym!r}"}, status_code=404)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)

    async def performance(request: Request):
        try:
            return JSONResponse(runner.performance())
        except Exception as e:  # broker hiccup: say so instead of failing the page
            return JSONResponse({"error": f"could not load performance: {e}"}, status_code=502)

    async def peer(request: Request):
        p = runner.peer
        if request.method == "POST":
            try:
                return JSONResponse(p.start())
            except (RuntimeError, OSError) as e:
                return JSONResponse({"error": str(e)}, status_code=409)
        return JSONResponse({**p.state(), "result": p.result(token)})

    async def result(request: Request):
        return JSONResponse(runner.desk_result())

    async def balances(request: Request):
        try:
            peer = None if getattr(runner, "kalshi", None) is not None else runner.peer.result(token)
            return JSONResponse(clean(runner.balances(peer)))
        except Exception as e:  # the broker can be briefly unreachable
            return JSONResponse({"error": f"could not read the balances: {e}"}, status_code=502)

    async def kalshi(request: Request):
        bot = getattr(runner, "kalshi", None)
        if bot is None:
            why = ("The Kalshi bot runs with the Stocks desk: switch to Stocks at the top." if runner.cfg.crypto
                   else "The Kalshi bot is off. Start the desk with --kalshi to turn it on.")
            return JSONResponse({"enabled": False, "reason": why})
        return JSONResponse(clean({"enabled": True, **bot.state()}))

    async def academy(request: Request):
        from ..academy import latest
        if request.method == "POST":
            try:
                runner.academy.start()
            except (RuntimeError, OSError) as e:
                return JSONResponse({"error": str(e)}, status_code=409)
        rep = latest()
        if rep.get("status") == "running" and not runner.academy.running():
            rep["status"] = "stopped"  # the run ended without finishing (closed or crashed)
        return JSONResponse(clean(rep))

    async def battle(request: Request):
        from ..battle import latest
        from ..swing_battle import SWING_DIR
        round_ = "swing" if request.query_params.get("round") == "swing" else "day"
        folder = SWING_DIR if round_ == "swing" else None
        if request.method == "POST":
            try:
                body = await request.json()
            except ValueError:
                body = {}
            names = [str(n)[:20] for n in (body.get("names") or [])][:8]  # none: every fighter
            try:
                runner.battle.start(names, round_)
            except (RuntimeError, OSError) as e:
                return JSONResponse({"error": str(e)}, status_code=409)
        rep = latest(folder)
        if rep.get("status") == "running" and not runner.battle.running():
            rep["status"] = "stopped"
        return JSONResponse(clean(rep))

    async def nightly(request: Request):
        from ..nightly import latest
        return JSONResponse(clean(latest()))

    async def lab(request: Request):
        if request.method == "POST":
            try:
                runner.tournament.start()
            except RuntimeError as e:
                return JSONResponse({"error": str(e)}, status_code=409)
        return JSONResponse(clean(runner.tournament.get()))

    async def forward(request: Request):
        return JSONResponse(runner.forward_state())

    async def postest(request: Request):
        return JSONResponse(runner.postest_state())

    async def intel(request: Request):
        if request.method == "POST":
            return JSONResponse(runner.refresh_intel(force=True))
        return JSONResponse(runner.intel_state())

    async def crowd(request: Request):
        return JSONResponse(runner.crowd_state(force=request.method == "POST"))

    async def control(request: Request):
        try:
            body = await request.json()
            return JSONResponse(runner.command(str(body.get("action", ""))))
        except (ValueError, AttributeError) as e:
            return JSONResponse({"error": str(e)}, status_code=400)

    async def backtest(request: Request):
        if request.method == "GET":
            return JSONResponse(jobs.get())
        try:
            return JSONResponse(jobs.start(await request.json()))
        except (ValueError, TypeError, AttributeError) as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        except RuntimeError as e:
            return JSONResponse({"error": str(e)}, status_code=409)

    def page(name: str, media_type: str | None = None, cache: str = "no-cache"):
        async def serve(request: Request):
            return FileResponse(STATIC / name, media_type=media_type, headers={"Cache-Control": cache})
        return serve

    async def system(request: Request):
        return JSONResponse(clean(runner.sentinel.state()))

    async def healthz(request: Request):
        # no token needed and nothing private: just "is the desk alive?" for the keep-alive watcher
        ok, why = runner.healthy()
        return JSONResponse({"ok": ok, "why": why}, status_code=200 if ok else 503)

    routes = [
        Route("/", page("index.html")),
        Route("/healthz", healthz),
        Route("/api/system", guard(system)),
        Route("/sw.js", page("sw.js", "text/javascript")),  # served from / so it can control the whole app
        Route("/manifest.webmanifest", page("manifest.webmanifest", "application/manifest+json")),
        Route("/api/state", guard(state)),
        Route("/api/control", guard(control), methods=["POST"]),
        Route("/api/backtest", guard(backtest), methods=["GET", "POST"]),
        Route("/api/bars", guard(bars)),
        Route("/api/performance", guard(performance)),
        Route("/api/nightly", guard(nightly)),
        Route("/api/peer", guard(peer), methods=["GET", "POST"]),
        Route("/api/result", guard(result)),
        Route("/api/balances", guard(balances)),
        Route("/api/academy", guard(academy), methods=["GET", "POST"]),
        Route("/api/battle", guard(battle), methods=["GET", "POST"]),
        Route("/api/kalshi", guard(kalshi)),
        Route("/api/lab", guard(lab), methods=["GET", "POST"]),
        Route("/api/forward", guard(forward)),
        Route("/api/position-test", guard(postest)),
        Route("/api/intel", guard(intel), methods=["GET", "POST"]),
        Route("/api/crowd", guard(crowd), methods=["GET", "POST"]),
        Mount("/static", StaticFiles(directory=STATIC)),
    ]
    return Starlette(routes=routes, middleware=[Middleware(SecurityHeaders)])


def serve(runner: DeskRunner, host: str = "127.0.0.1", port: int = 8000) -> None:
    import socket

    import uvicorn

    token = load_token()
    runner.start()
    shown = host
    if host in ("0.0.0.0", "::"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("10.255.255.255", 1))
                shown = s.getsockname()[0]
        except OSError:
            shown = "<this-computer's-ip>"
    url = f"http://{shown}:{port}/#token={token}"
    print("\n  AI Desk is running.")
    print(f"  Open on your phone:  {url}")
    print("  Then use 'Add to Home Screen' to install it as an app.")
    try:
        import qrcode  # optional

        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.print_ascii(invert=True)
    except ImportError:
        print("  (pip install qrcode to show a scannable QR code here)")
    except Exception as e:  # a console that can't draw it must never stop the desk
        print(f"  (no QR code here: {type(e).__name__})")
    print()
    try:
        uvicorn.run(create_app(runner, token), host=host, port=port, log_level="warning")
    finally:
        runner.sentinel.shutdown(clean=True)  # a normal stop: not an incident next time
