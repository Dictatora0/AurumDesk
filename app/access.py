"""The native owner holds the capability. Web clients exchange one-use tickets."""

import hmac
import secrets
import time
from fastapi import Request
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse, PlainTextResponse, HTMLResponse

TOKEN = secrets.token_urlsafe(40)
_tickets = {}
_sessions = {}


def native(conn):
    return hmac.compare_digest(
        conn.headers.get("authorization", "").encode(), ("Bearer " + TOKEN).encode()
    )


def valid(conn):
    host = conn.headers.get("host", "")
    if host.split(":")[0] not in ("127.0.0.1", "localhost"):
        return False
    origin = conn.headers.get("origin")
    if origin and origin != "http://" + host:
        return False
    return conn.headers.get("sec-fetch-site", "") not in ("cross-site", "same-site")


class LocalAccess:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        conn = HTTPConnection(scope)
        path = scope["path"]
        allowed = valid(conn)
        owner = native(conn)
        session = _sessions.get(conn.cookies.get("gp_session"), 0) > time.monotonic()
        if scope["type"] == "websocket":
            if not (allowed and (owner or (session and conn.headers.get("origin")))):
                return await send({"type": "websocket.close", "code": 1008})
            return await self.app(scope, receive, send)
        if not allowed:
            response = PlainTextResponse("仅限本机同源访问", 403)
        elif path == "/" and (
            not (owner or session)
            or (session and not owner and conn.query_params.get("open") == "menu")
        ):
            response = HTMLResponse(
                """<!doctype html><meta charset="utf-8"><title>GoldPrice</title>
                <p>请从 GoldPrice 菜单栏打开看板。</p><script>
                const params=new URLSearchParams(location.search);
                const plan=params.get('plan');
                const fragment=/^[1-9][0-9]{0,17}$/.test(plan)?'#plan-'+plan:'';
                const target=params.get('view')==='review'?'/review':params.get('view')==='funds'?'/ledger#funds':params.get('view')==='ledger'?'/ledger'+fragment:'/monitor';
                const ticket=location.hash.slice(1); history.replaceState(null,'','/');
                if(ticket) fetch('/session',{method:'POST',body:ticket})
                    .then(r=>{if(r.ok)location.replace(target)})
                </script>""",
                headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY"},
            )
        elif path == "/session" and scope["method"] == "POST":
            data = await Request(scope, receive).body()
            if _tickets.pop(data.decode(errors="ignore"), 0) <= time.monotonic():
                response = PlainTextResponse("授权已过期", 403)
            else:
                key = secrets.token_urlsafe(32)
                _sessions[key] = time.monotonic() + 86400
                response = JSONResponse({"ok": True})
                response.set_cookie(
                    "gp_session", key, httponly=True, samesite="strict", max_age=86400
                )
        elif owner and path == "/native/ticket" and scope["method"] == "POST":
            for keys in (_tickets, _sessions):
                for k in list(keys):
                    if keys[k] <= time.monotonic():
                        del keys[k]
            key = secrets.token_urlsafe(32)
            _tickets[key] = time.monotonic() + 60
            response = JSONResponse(
                {"ticket": key}, headers={"Cache-Control": "no-store"}
            )
        elif (
            owner
            or (session and not path.startswith("/native"))
            or path in ("/api/health", "/healthcheck", "/api/v1/health")
        ):

            async def secure(message):
                if message["type"] == "http.response.start":
                    if path.startswith((
                        "/api/v2/ledger", "/api/v2/imports", "/api/v2/transactions", "/api/v2/plans", "/api/v2/funds", "/api/v2/review"
                    )):
                        message["headers"].append((b"cache-control",b"no-store"))
                    message["headers"].extend(
                        [
                            (b"x-frame-options", b"DENY"),
                            (b"referrer-policy", b"no-referrer"),
                            (
                                b"content-security-policy",
                                b"default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self' ws://127.0.0.1:*; frame-ancestors 'none'",
                            ),
                        ]
                    )
                await send(message)

            return await self.app(scope, receive, secure)
        else:
            response = PlainTextResponse("请通过本机菜单栏重新打开", 401)
        return await response(scope, receive, send)
