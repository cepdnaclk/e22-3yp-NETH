"""Integration tests validating PKI generation, Dockerfiles, Mosquitto/Nginx configs, and Compose."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import padding
import pytest

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY_DIR = REPO_ROOT / "deploy"


def _load_cert_generator():
    spec = importlib.util.spec_from_file_location(
        "generate_certs", DEPLOY_DIR / "scripts" / "generate_certs.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_pki_generation_signatures_sans_and_idempotency(tmp_path: Path) -> None:
    gen = _load_cert_generator()
    paths = gen.generate_pki(tmp_path)
    assert set(paths.keys()) == {"ca", "mosquitto", "nginx", "backend", "gateway"}

    ca_cert = x509.load_pem_x509_certificate(paths["ca"].read_bytes())
    ca_pub = ca_cert.public_key()

    expected_sans = {
        "mosquitto": "mosquitto",
        "nginx": "dashboard",
        "backend": "backend",
        "gateway": "gateway",
    }
    for name, expected_dns in expected_sans.items():
        leaf = x509.load_pem_x509_certificate(paths[name].read_bytes())
        ca_pub.verify(
            leaf.signature,
            leaf.tbs_certificate_bytes,
            padding.PKCS1v15(),
            leaf.signature_hash_algorithm,
        )
        san = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        dns_names = san.get_values_for_type(x509.DNSName)
        assert expected_dns in dns_names

    # Idempotency: second call does not overwrite existing CA cert
    ca_bytes_before = paths["ca"].read_bytes()
    gen.generate_pki(tmp_path)
    assert paths["ca"].read_bytes() == ca_bytes_before


def test_dockerfiles_and_tls_configs_hardened() -> None:
    for df_name in ("Dockerfile.backend", "Dockerfile.gateway", "Dockerfile.dashboard"):
        text = (DEPLOY_DIR / df_name).read_text(encoding="utf-8")
        assert "AS runtime" in text
        assert "USER " in text and "USER root" not in text
        assert "HEALTHCHECK " in text

    mosq = (DEPLOY_DIR / "mosquitto" / "mosquitto.conf").read_text(encoding="utf-8")
    assert "listener 8883" in mosq
    assert "require_certificate true" in mosq
    assert "use_identity_as_username true" in mosq
    assert "allow_anonymous false" in mosq

    acl = (DEPLOY_DIR / "mosquitto" / "acl.conf").read_text(encoding="utf-8")
    assert "user neth-gateway" in acl
    assert "user neth-backend" in acl

    nginx = (DEPLOY_DIR / "nginx" / "nginx.conf").read_text(encoding="utf-8")
    assert "TLSv1.2 TLSv1.3" in nginx
    assert "proxy_buffering off;" in nginx
    assert "Strict-Transport-Security" in nginx
    assert "X-Content-Type-Options" in nginx

    backup_sh = (DEPLOY_DIR / "scripts" / "backup_postgres.sh").read_text(encoding="utf-8")
    assert "pg_dump" in backup_sh
    assert "sha256sum" in backup_sh


def test_docker_compose_config_valid() -> None:
    proc = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(DEPLOY_DIR / "docker-compose.yml"),
            "--env-file",
            str(DEPLOY_DIR / ".env.example"),
            "config",
            "-q",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"docker compose config failed: {proc.stderr}"
