"""Access control hook.

Every request passes through here, so authentication is a change to this file plus an
AUTH_MODE value, not to the routes. Modes:
  - "none": open (LAN only, nothing published to the internet).
  - "cloudflare-access": the site is published through a Cloudflare Tunnel with Cloudflare
    Access in front. Requests that came through Cloudflare must carry a valid Access token
    (Cf-Access-Jwt-Assertion, signed by the team's keys, for this application's AUD), or
    they get 403. That's a second lock in case Access is ever misconfigured or removed.
    Requests straight to the port on the LAN (the kiosk) have no Cloudflare headers and
    stay open; the port itself must never be published to the internet.
Planned: "token", a long random device token for the kiosk, so the LAN isn't trusted.
"""

from __future__ import annotations

import logging

import jwt
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, Response
from starlette.concurrency import run_in_threadpool

from app.config import Settings

log = logging.getLogger(__name__)

# Paths that must stay reachable without auth (container health check, static assets, icon).
PUBLIC_PATHS = ("/healthz", "/static/", "/favicon.ico")

# Cloudflare adds these to every request it forwards through the tunnel; a client can't
# strip them on the way in, so their presence means "came from the internet".
CLOUDFLARE_HEADERS = ("cf-ray", "cf-connecting-ip")


class AccessVerifier:
    """Checks Cloudflare Access tokens. Returns the signed-in email."""

    def __init__(self, team_domain: str, aud: str) -> None:
        self.issuer = f"https://{team_domain}"
        self.aud = aud.strip()
        # Fetched on first use and cached; refetched when Access rotates its keys.
        self.keys = jwt.PyJWKClient(
            f"{self.issuer}/cdn-cgi/access/certs", cache_keys=True, lifespan=3600, timeout=10
        )

    def verify(self, token: str) -> str:
        key = self.keys.get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            key.key,
            algorithms=["RS256"],
            audience=self.aud,
            issuer=self.issuer,
            leeway=30,
            options={"require": ["exp", "iat", "aud", "iss"]},
        )
        return str(claims.get("email", ""))


def install_auth(app: FastAPI, settings: Settings) -> None:
    if settings.auth_mode == "none":
        return
    if settings.auth_mode != "cloudflare-access":
        raise ValueError(f"Unsupported AUTH_MODE {settings.auth_mode!r}")
    app.state.access_verifier = AccessVerifier(
        settings.cf_access_team_domain, settings.cf_access_aud
    )
    seen: set[str] = set()  # who has been logged as signed in, once each per run

    @app.middleware("http")
    async def _cloudflare_access(request: Request, call_next) -> Response:
        via_cloudflare = any(h in request.headers for h in CLOUDFLARE_HEADERS)
        if not via_cloudflare or request.url.path.startswith(PUBLIC_PATHS):
            return await call_next(request)
        token = request.headers.get("cf-access-jwt-assertion") or request.cookies.get(
            "CF_Authorization"
        )
        verifier: AccessVerifier = request.app.state.access_verifier
        try:
            if not token:
                raise jwt.InvalidTokenError("no Access token")
            email = await run_in_threadpool(verifier.verify, token)
        except jwt.PyJWKClientConnectionError as e:
            log.error("couldn't fetch Cloudflare Access keys: %s", e)
            return PlainTextResponse("Sign-in check unavailable. Try again shortly.", 503)
        except jwt.PyJWTError as e:
            log.warning("refused %s %s via Cloudflare: %s", request.method,
                        request.url.path, e)
            return PlainTextResponse("Sign in through Cloudflare Access to use the calendar.",
                                     403)
        if email not in seen:
            seen.add(email)
            log.info("Cloudflare Access: %s signed in", email)
        request.state.access_email = email
        return await call_next(request)
