"""Authenticated TLS gateway for the two read-only pairing routes."""
import base64
import ipaddress
import os
import secrets
from pathlib import Path

import httpx
import uvicorn
from starlette.requests import Request
from starlette.responses import Response

ROOT = Path(__file__).resolve().parents[1]
LAN = ipaddress.ip_network("192.168.5.0/24")
HOST = "192.168.5.100"
AUTHORITY = f"{HOST}:18080"
HEADERS = {"Cache-Control": "no-store", "X-Frame-Options": "DENY",
           "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}


async def login(request):
    if ipaddress.ip_address(request.client.host) not in LAN:
        return Response(status_code=403)
    if request.headers.get("host") != AUTHORITY:
        return Response(status_code=421)
    if request.headers.get("origin", "https://" + AUTHORITY) != "https://" + AUTHORITY:
        return Response(status_code=403)
    if request.method != "GET" or request.url.path not in ("/login", "/api/login"):
        return Response(status_code=404)
    password = os.environ["WHATSAPP_LOGIN_PASSWORD"]
    expected = b"Basic " + base64.b64encode(("admin:" + password).encode())
    if not password or not secrets.compare_digest(
            request.headers.get("authorization", "").encode(), expected):
        return Response(status_code=401, headers={**HEADERS, "WWW-Authenticate": 'Basic realm="WhatsApp"'})
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=4) as client:
            response = await client.get("http://127.0.0.1:18080" + request.url.path)
            response.raise_for_status()
    except httpx.HTTPError:
        return Response("Bridge non disponibile", status_code=503, headers=HEADERS)
    return Response(response.content, headers={**HEADERS, "Content-Type": response.headers["content-type"]})


async def app(scope, receive, send):
    response = await login(Request(scope, receive))
    await response(scope, receive, send)


if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=18080, ssl_keyfile=str(ROOT / "lan/server.key"),
                ssl_certfile=str(ROOT / "lan/whatsapp-mcp.crt"), proxy_headers=False,
                lifespan="off", ws="none", access_log=False)
