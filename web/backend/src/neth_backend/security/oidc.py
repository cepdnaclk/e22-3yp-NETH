"""OIDC Authorization Code + PKCE (S256) client with JWKS and SSRF protection."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
import hashlib
import hmac
import ipaddress
import secrets
import socket
import time
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx
import jwt

from neth_backend.config import BackendSettings

_ALLOWED_ID_TOKEN_ALGS = ("RS256", "RS384", "RS512", "ES256", "ES384")


class OidcError(Exception):
    def __init__(self, detail: str, status_code: int = 400) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class OidcUserClaims:
    sub: str
    email: str
    name: str
    issuer: str


def generate_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _is_forbidden_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


async def validate_remote_oidc_url(url: str, allow_private: bool) -> str:
    """Block SSRF attempts targeting internal/metadata networks."""
    parsed = urlparse(url)
    if not parsed.hostname:
        raise OidcError("OIDC URL missing hostname", status_code=400)

    if not allow_private:
        if parsed.scheme != "https":
            raise OidcError("OIDC endpoint must use HTTPS", status_code=400)
        try:
            infos = await asyncio.to_thread(
                socket.getaddrinfo, parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM
            )
        except socket.gaierror as exc:
            raise OidcError("OIDC endpoint hostname resolution failed", status_code=502) from exc

        if not infos:
            raise OidcError("OIDC endpoint resolved to no addresses", status_code=502)
        for info in infos:
            ip_addr = info[4][0]
            if _is_forbidden_ip(ip_addr):
                raise OidcError(
                    "OIDC endpoint resolves to forbidden private or link-local IP",
                    status_code=400,
                )
    else:
        if parsed.scheme not in ("http", "https"):
            raise OidcError("Unsupported OIDC URL scheme", status_code=400)
    return url


class OidcClient:
    """Async OIDC client supporting Google and standard OIDC discovery providers."""

    def __init__(
        self,
        settings: BackendSettings,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._external_client = http_client
        self._discovery_cache: tuple[float, dict[str, Any]] | None = None
        self._jwks_cache: tuple[float, list[dict[str, Any]]] | None = None

    async def _get_json(self, url: str) -> dict[str, Any]:
        await validate_remote_oidc_url(
            url, self._settings.oidc_allow_private_issuer_for_testing
        )
        client = self._external_client or httpx.AsyncClient(
            timeout=10.0, follow_redirects=False
        )
        owns = self._external_client is None
        try:
            resp = await client.get(url)
            if resp.status_code != 200:
                raise OidcError(
                    f"OIDC metadata request failed ({resp.status_code})",
                    status_code=502,
                )
            return resp.json()
        except httpx.HTTPError as exc:
            raise OidcError("OIDC provider unreachable", status_code=502) from exc
        finally:
            if owns:
                await client.aclose()

    async def get_discovery(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._discovery_cache and (now - self._discovery_cache[0]) < 300.0:
            return self._discovery_cache[1]
        doc = await self._get_json(self._settings.oidc_discovery_url)
        for req in ("authorization_endpoint", "token_endpoint", "jwks_uri", "issuer"):
            if req not in doc or not isinstance(doc[req], str):
                raise OidcError(f"OIDC discovery document missing {req}", status_code=502)
            if req != "issuer":
                await validate_remote_oidc_url(
                    doc[req], self._settings.oidc_allow_private_issuer_for_testing
                )
        self._discovery_cache = (now, doc)
        return doc

    async def _get_jwks(self, jwks_uri: str, force_refresh: bool = False) -> list[dict[str, Any]]:
        now = time.monotonic()
        if not force_refresh and self._jwks_cache and (now - self._jwks_cache[0]) < 300.0:
            return self._jwks_cache[1]
        data = await self._get_json(jwks_uri)
        keys = data.get("keys")
        if not isinstance(keys, list) or not keys:
            raise OidcError("OIDC JWKS response contains no keys", status_code=502)
        self._jwks_cache = (now, keys)
        return keys

    async def build_authorize_url(
        self, state: str, nonce: str, code_challenge: str
    ) -> str:
        doc = await self.get_discovery()
        params = {
            "response_type": "code",
            "client_id": self._settings.oidc_client_id,
            "redirect_uri": self._settings.oidc_redirect_uri,
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        sep = "&" if "?" in doc["authorization_endpoint"] else "?"
        return f"{doc['authorization_endpoint']}{sep}{urlencode(params)}"

    async def exchange_and_verify(
        self, code: str, code_verifier: str, expected_nonce: str
    ) -> OidcUserClaims:
        doc = await self.get_discovery()
        token_url = doc["token_endpoint"]
        await validate_remote_oidc_url(
            token_url, self._settings.oidc_allow_private_issuer_for_testing
        )

        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self._settings.oidc_redirect_uri,
            "client_id": self._settings.oidc_client_id,
            "code_verifier": code_verifier,
        }
        if self._settings.oidc_client_secret:
            form["client_secret"] = self._settings.oidc_client_secret

        client = self._external_client or httpx.AsyncClient(
            timeout=10.0, follow_redirects=False
        )
        owns = self._external_client is None
        try:
            resp = await client.post(token_url, data=form)
            if resp.status_code != 200:
                raise OidcError("OIDC token exchange rejected", status_code=401)
            token_data = resp.json()
        except httpx.HTTPError as exc:
            raise OidcError("OIDC token exchange failed", status_code=502) from exc
        finally:
            if owns:
                await client.aclose()

        id_token = token_data.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise OidcError("OIDC response missing id_token", status_code=401)

        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.InvalidTokenError as exc:
            raise OidcError("Malformed OIDC ID token header", status_code=401) from exc

        alg = header.get("alg")
        if alg not in _ALLOWED_ID_TOKEN_ALGS:
            raise OidcError(f"Forbidden ID token algorithm: {alg}", status_code=401)

        kid = header.get("kid")
        keys = await self._get_jwks(doc["jwks_uri"], force_refresh=False)
        matching = next((k for k in keys if k.get("kid") == kid), None)
        if matching is None:
            keys = await self._get_jwks(doc["jwks_uri"], force_refresh=True)
            matching = next((k for k in keys if k.get("kid") == kid), None)
        if matching is None:
            raise OidcError("OIDC signing key not found in JWKS", status_code=401)

        try:
            signing_key = jwt.PyJWK.from_dict(matching).key
            claims = jwt.decode(
                id_token,
                signing_key,
                algorithms=[alg],
                issuer=doc["issuer"],
                audience=self._settings.oidc_client_id,
                options={"require": ["exp", "iss", "aud", "sub", "nonce"]},
            )
        except jwt.InvalidTokenError as exc:
            raise OidcError("Invalid OIDC ID token signature or claims", status_code=401) from exc

        token_nonce = str(claims.get("nonce", ""))
        if not hmac.compare_digest(token_nonce, expected_nonce):
            raise OidcError("OIDC ID token nonce mismatch", status_code=401)

        email = str(claims.get("email", "")).strip().lower()
        if not email:
            raise OidcError("OIDC ID token missing email claim", status_code=401)
        if claims.get("email_verified") is False:
            raise OidcError("OIDC email is not verified", status_code=403)

        name = str(claims.get("name") or email.split("@", 1)[0])[:120]
        return OidcUserClaims(
            sub=str(claims["sub"]),
            email=email,
            name=name,
            issuer=doc["issuer"],
        )
