"""Adversarial security tests for auth, RBAC, token theft, rate-limits, and OIDC SSRF."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from cryptography.hazmat.primitives.asymmetric import rsa
import httpx
import jwt
import pytest

from neth_backend.config import BackendSettings
from neth_backend.main import create_app
from neth_backend.security.oidc import OidcError, validate_remote_oidc_url
from tests.integration.test_auth_users import _make_mock_oidc_client, _rsa_jwk_pair


pytestmark = pytest.mark.security


async def test_refresh_token_reuse_revokes_entire_family(tmp_path: Path) -> None:
    cfg = BackendSettings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'theft.db'}",
        jwt_secret="theft-test-secret-key-at-least-32-bytes-long!",
        cookie_secure=False,
        bootstrap_admin_email="admin@dwc.lk",
        bootstrap_admin_password="SuperAdmin!2026",
    )
    app = create_app(cfg)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            login = await client.post(
                "/api/v1/auth/token",
                data={"username": "admin@dwc.lk", "password": "SuperAdmin!2026"},
            )
            rt1 = login.json()["refresh_token"]

            rot1 = await client.post("/api/v1/auth/refresh", json={"refresh_token": rt1})
            assert rot1.status_code == 200
            rt2 = rot1.json()["refresh_token"]

            # Attacker replays stolen rt1 -> 401 AND revokes rt2 in same family
            theft = await client.post("/api/v1/auth/refresh", json={"refresh_token": rt1})
            assert theft.status_code == 401
            assert "reuse" in theft.json()["detail"].lower()

            victim_next = await client.post("/api/v1/auth/refresh", json={"refresh_token": rt2})
            assert victim_next.status_code == 401


async def test_ranger_cannot_escalate_privileges_or_forge_alg_none_jwt(tmp_path: Path) -> None:
    cfg = BackendSettings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'rbac.db'}",
        jwt_secret="rbac-test-secret-key-at-least-32-bytes-long!!",
        cookie_secure=False,
        bootstrap_admin_email="admin@dwc.lk",
        bootstrap_admin_password="SuperAdmin!2026",
    )
    app = create_app(cfg)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            admin_login = await client.post(
                "/api/v1/auth/token",
                data={"username": "admin@dwc.lk", "password": "SuperAdmin!2026"},
            )
            admin_hdr = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}
            admin_id = admin_login.json()["user"]["id"]

            r_create = await client.post(
                "/api/v1/users",
                headers=admin_hdr,
                json={
                    "email": "ranger@dwc.lk",
                    "name": "Ranger",
                    "password": "RangerField!2026",
                    "role": "RANGER",
                },
            )
            ranger_id = r_create.json()["id"]
            r_login = await client.post(
                "/api/v1/auth/token",
                data={"username": "ranger@dwc.lk", "password": "RangerField!2026"},
            )
            ranger_hdr = {"Authorization": f"Bearer {r_login.json()['access_token']}"}

            # Every admin route must strictly return 403 for Ranger (FR-AUT-04)
            assert (await client.get("/api/v1/users", headers=ranger_hdr)).status_code == 403
            assert (
                await client.post(
                    "/api/v1/users",
                    headers=ranger_hdr,
                    json={
                        "email": "rogue@dwc.lk",
                        "name": "Rogue",
                        "password": "RogueAdmin!2026",
                        "role": "SUPER_ADMIN",
                    },
                )
            ).status_code == 403
            assert (
                await client.patch(
                    f"/api/v1/users/{ranger_id}",
                    headers=ranger_hdr,
                    json={"role": "SUPER_ADMIN"},
                )
            ).status_code == 403
            assert (
                await client.delete(f"/api/v1/users/{admin_id}", headers=ranger_hdr)
            ).status_code == 403

            # Forged alg=none JWT rejected
            alg_none = jwt.encode(
                {
                    "iss": cfg.jwt_issuer,
                    "aud": cfg.jwt_audience,
                    "sub": admin_id,
                    "role": "SUPER_ADMIN",
                    "type": "access",
                    "exp": int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp()),
                },
                None,
                algorithm="none",
            )
            assert (
                await client.get("/api/v1/users", headers={"Authorization": f"Bearer {alg_none}"})
            ).status_code == 401


async def test_auth_rate_limiter_blocks_bruteforce(tmp_path: Path) -> None:
    cfg = BackendSettings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'rl.db'}",
        jwt_secret="ratelimit-test-secret-key-at-least-32-bytes!",
        cookie_secure=False,
        rate_limit_auth_per_min=3,
    )
    app = create_app(cfg)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            for _ in range(3):
                r = await client.post(
                    "/api/v1/auth/token",
                    data={"username": "nobody@dwc.lk", "password": "BadPassword!123"},
                )
                assert r.status_code == 401
            blocked = await client.post(
                "/api/v1/auth/token",
                data={"username": "nobody@dwc.lk", "password": "BadPassword!123"},
            )
            assert blocked.status_code == 429
            assert "retry-after" in {k.lower() for k in blocked.headers}


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://accounts.google.com/.well-known/openid-configuration",
        "https://169.254.169.254/latest/meta-data/",
        "https://127.0.0.1/.well-known/openid-configuration",
        "https://10.0.0.5/.well-known/openid-configuration",
    ],
)
async def test_oidc_ssrf_blocks_insecure_or_internal_urls(bad_url: str) -> None:
    with pytest.raises(OidcError):
        await validate_remote_oidc_url(bad_url, allow_private=False)


async def test_oidc_tampered_state_wrong_nonce_and_forged_key_rejected(tmp_path: Path) -> None:
    priv, jwk = _rsa_jwk_pair()
    rogue_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    issuer = "https://idp.example.test"

    def evil_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/.well-known/openid-configuration"):
            return httpx.Response(
                200,
                json={
                    "issuer": issuer,
                    "authorization_endpoint": f"{issuer}/authorize",
                    "token_endpoint": f"{issuer}/token",
                    "jwks_uri": f"{issuer}/jwks",
                },
            )
        if url.endswith("/jwks"):
            return httpx.Response(200, json={"keys": [jwk]})
        if url.endswith("/token"):
            form = parse_qs(request.content.decode("utf-8"))
            code = form["code"][0]
            now = datetime.now(timezone.utc)
            if code == "bad-nonce":
                tok = jwt.encode(
                    {
                        "iss": issuer,
                        "aud": "neth-client-1",
                        "sub": "sub1",
                        "email": "a@dwc.lk",
                        "nonce": "WRONG_NONCE",
                        "exp": int((now + timedelta(minutes=5)).timestamp()),
                    },
                    priv,
                    algorithm="RS256",
                    headers={"kid": jwk["kid"]},
                )
            else:
                # Signed with rogue RSA key!
                tok = jwt.encode(
                    {
                        "iss": issuer,
                        "aud": "neth-client-1",
                        "sub": "sub1",
                        "email": "a@dwc.lk",
                        "nonce": "n1",
                        "exp": int((now + timedelta(minutes=5)).timestamp()),
                    },
                    rogue_priv,
                    algorithm="RS256",
                    headers={"kid": jwk["kid"]},
                )
            return httpx.Response(200, json={"id_token": tok})
        return httpx.Response(404)

    oidc_http = httpx.AsyncClient(transport=httpx.MockTransport(evil_handler))
    cfg = BackendSettings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'oidc_sec.db'}",
        jwt_secret="oidc-sec-secret-key-at-least-32-bytes-long!!",
        cookie_secure=False,
        oidc_enabled=True,
        oidc_discovery_url=f"{issuer}/.well-known/openid-configuration",
        oidc_client_id="neth-client-1",
        oidc_allow_private_issuer_for_testing=True,
    )
    app = create_app(cfg, oidc_http_client=oidc_http)
    try:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                authz = await client.get("/api/v1/auth/oidc/authorize?mode=json")
                state = parse_qs(urlparse(authz.json()["authorize_url"]).query)["state"][0]

                bad_state = await client.get(
                    "/api/v1/auth/oidc/callback?code=bad-nonce&state=tampered&mode=json"
                )
                assert bad_state.status_code == 400

                bad_nonce = await client.get(
                    f"/api/v1/auth/oidc/callback?code=bad-nonce&state={state}&mode=json"
                )
                assert bad_nonce.status_code == 401

                forged_sig = await client.get(
                    f"/api/v1/auth/oidc/callback?code=forged&state={state}&mode=json"
                )
                assert forged_sig.status_code == 401
    finally:
        await oidc_http.aclose()
