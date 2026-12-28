"""Integration tests for OAuth2 login, refresh rotation, user RBAC, and OIDC/Google SSO."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from cryptography.hazmat.primitives.asymmetric import rsa
import httpx
import jwt
import pytest

from neth_backend.config import BackendSettings
from neth_backend.main import create_app


pytestmark = pytest.mark.integration


def _rsa_jwk_pair(kid: str = "oidc-key-1"):
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(priv.public_key()))
    pub_jwk["kid"] = kid
    pub_jwk["use"] = "sig"
    pub_jwk["alg"] = "RS256"
    return priv, pub_jwk


def _make_mock_oidc_client(priv_key, jwk_dict, issuer: str, client_id: str):
    issued_tokens: dict[str, dict] = {}

    def handler(request: httpx.Request) -> httpx.Response:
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
            return httpx.Response(200, json={"keys": [jwk_dict]})
        if url.endswith("/token"):
            form = parse_qs(request.content.decode("utf-8"))
            code = form["code"][0]
            meta = issued_tokens.get(code)
            if not meta:
                return httpx.Response(400, json={"error": "invalid_grant"})
            now = datetime.now(timezone.utc)
            id_token = jwt.encode(
                {
                    "iss": issuer,
                    "aud": client_id,
                    "sub": meta["sub"],
                    "email": meta["email"],
                    "email_verified": True,
                    "name": meta["name"],
                    "nonce": meta["nonce"],
                    "iat": int(now.timestamp()),
                    "exp": int((now + timedelta(minutes=5)).timestamp()),
                },
                priv_key,
                algorithm="RS256",
                headers={"kid": jwk_dict["kid"]},
            )
            return httpx.Response(200, json={"id_token": id_token, "token_type": "Bearer"})
        return httpx.Response(404)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), issued_tokens


async def test_oauth2_login_refresh_and_user_lifecycle(tmp_path: Path) -> None:
    cfg = BackendSettings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'auth.db'}",
        jwt_secret="integration-test-secret-key-at-least-32-chars!",
        cookie_secure=False,
        bootstrap_admin_email="admin@dwc.lk",
        bootstrap_admin_password="SuperAdmin!2026",
        bootstrap_admin_name="Chief Admin",
    )
    app = create_app(cfg)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            # Login as Super Admin
            login = await client.post(
                "/api/v1/auth/token",
                data={"username": "admin@dwc.lk", "password": "SuperAdmin!2026"},
            )
            assert login.status_code == 200
            tokens = login.json()
            assert tokens["user"]["role"] == "SUPER_ADMIN"
            admin_headers = {"Authorization": f"Bearer {tokens['access_token']}"}

            # Create a Ranger
            created = await client.post(
                "/api/v1/users",
                headers=admin_headers,
                json={
                    "email": "ranger1@dwc.lk",
                    "name": "Ranger One",
                    "password": "RangerField!2026",
                    "role": "RANGER",
                },
            )
            assert created.status_code == 201
            ranger_id = created.json()["id"]

            # Ranger logs in
            r_login = await client.post(
                "/api/v1/auth/token",
                data={"username": "ranger1@dwc.lk", "password": "RangerField!2026"},
            )
            assert r_login.status_code == 200
            r_tok = r_login.json()
            r_headers = {"Authorization": f"Bearer {r_tok['access_token']}"}

            me = await client.get("/api/v1/auth/me", headers=r_headers)
            assert me.status_code == 200
            assert me.json()["email"] == "ranger1@dwc.lk"

            # Refresh rotation issues new tokens
            refreshed = await client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": r_tok["refresh_token"]},
            )
            assert refreshed.status_code == 200
            assert refreshed.json()["refresh_token"] != r_tok["refresh_token"]

            # Admin disables Ranger -> existing Ranger JWT must fail immediately
            disabled = await client.delete(f"/api/v1/users/{ranger_id}", headers=admin_headers)
            assert disabled.status_code == 200
            assert disabled.json()["is_active"] is False

            me_after = await client.get("/api/v1/auth/me", headers=r_headers)
            assert me_after.status_code == 401

            # Last active Super Admin cannot disable self
            admin_id = tokens["user"]["id"]
            self_disable = await client.delete(
                f"/api/v1/users/{admin_id}", headers=admin_headers
            )
            assert self_disable.status_code == 400


async def test_oidc_google_sso_pkce_flow(tmp_path: Path) -> None:
    priv, jwk = _rsa_jwk_pair()
    issuer = "https://idp.example.test"
    oidc_http, issued = _make_mock_oidc_client(priv, jwk, issuer, "neth-client-1")

    cfg = BackendSettings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'oidc.db'}",
        jwt_secret="oidc-test-secret-key-at-least-32-bytes-long!",
        cookie_secure=False,
        oidc_enabled=True,
        oidc_discovery_url=f"{issuer}/.well-known/openid-configuration",
        oidc_client_id="neth-client-1",
        oidc_client_secret="secret",
        oidc_redirect_uri="http://test/api/v1/auth/oidc/callback",
        oidc_allow_private_issuer_for_testing=True,
        oidc_allowed_domains=["dwc.lk"],
    )
    app = create_app(cfg, oidc_http_client=oidc_http)
    try:
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                authz = await client.get("/api/v1/auth/oidc/authorize?mode=json")
                assert authz.status_code == 200
                authz_url = authz.json()["authorize_url"]
                qs = parse_qs(urlparse(authz_url).query)
                assert qs["code_challenge_method"] == ["S256"]
                state = qs["state"][0]
                nonce = qs["nonce"][0]

                issued["good-code-1"] = {
                    "sub": "google-sub-777",
                    "email": "field.ranger@dwc.lk",
                    "name": "Field Ranger",
                    "nonce": nonce,
                }
                cb = await client.get(
                    f"/api/v1/auth/oidc/callback?code=good-code-1&state={state}&mode=json"
                )
                assert cb.status_code == 200
                data = cb.json()
                assert data["user"]["email"] == "field.ranger@dwc.lk"
                assert data["user"]["role"] == "RANGER"
                assert data["access_token"]
    finally:
        await oidc_http.aclose()
