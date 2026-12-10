"""Loopback-only static host for the browser demo; never proxies AI requests."""

import json
import os
from pathlib import Path
import secrets
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles


def create_app():
    root = Path(__file__).parent / "dist"
    if not (root / "index.html").is_file():
        raise RuntimeError("Run npm ci and npm run build in demo before starting the local app.")
    config = json.loads(Path(os.environ["DEMO_CONFIG_PATH"]).read_text(encoding="utf-8-sig"))
    allowed = {"tenantId", "clientId", "gatewayScope", "gatewayUrl", "redirectUri", "modelAlias"}
    if set(config) != allowed:
        raise ValueError("Demo configuration must contain only the documented public metadata fields.")
    gateway = urlsplit(config["gatewayUrl"])
    if gateway.scheme != "https" or not gateway.hostname or gateway.username or gateway.password:
        raise ValueError("The demo gateway must be an administrator-configured HTTPS endpoint.")
    origin = f"{gateway.scheme}://{gateway.netloc}"
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/")
    def index():
        nonce = secrets.token_urlsafe(24)
        html = (root / "index.html").read_text(encoding="utf-8").replace("%CSP_NONCE%", nonce)
        policy = (
            f"default-src 'self'; script-src 'self' 'nonce-{nonce}'; "
            f"style-src 'self' 'nonce-{nonce}'; connect-src 'self' {origin} https://login.microsoftonline.com; "
            "frame-src 'self' https://login.microsoftonline.com; object-src 'none'; "
            "base-uri 'self'; frame-ancestors 'none'"
        )
        return HTMLResponse(html, headers={
            "Content-Security-Policy": policy, "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
        })

    @app.get("/config.json")
    def configuration():
        return JSONResponse(config, headers={"Cache-Control": "no-store"})

    app.mount("/assets", StaticFiles(directory=root / "assets"), name="assets")
    return app


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(create_app(), host="127.0.0.1", port=8080, access_log=False)
