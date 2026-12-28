"""Idempotent PKI bootstrap generating Root CA and mTLS/HTTPS certs for NETH."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import ipaddress
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


def _write_key_and_cert(
    out_dir: Path,
    name: str,
    key: rsa.RSAPrivateKey,
    cert: x509.Certificate,
) -> None:
    key_path = out_dir / f"{name}.key"
    cert_path = out_dir / f"{name}.crt"
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    try:
        key_path.chmod(0o644)
        cert_path.chmod(0o644)
    except OSError:
        pass


def _issue_leaf(
    out_dir: Path,
    name: str,
    common_name: str,
    san_dns: list[str],
    san_ips: list[str],
    ca_key: rsa.RSAPrivateKey,
    ca_cert: x509.Certificate,
    eku: list[x509.ObjectIdentifier],
    days: int = 825,
) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(timezone.utc)
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "NETH Group 22"),
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
        ]
    )
    san_entries: list[x509.GeneralName] = [x509.DNSName(d) for d in san_dns]
    san_entries.extend(x509.IPAddress(ipaddress.ip_address(ip)) for ip in san_ips)

    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(
                ca_cert.extensions.get_extension_for_class(
                    x509.SubjectKeyIdentifier
                ).value
            ),
            critical=False,
        )
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(x509.ExtendedKeyUsage(eku), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    _write_key_and_cert(out_dir, name, key, cert)
    return out_dir / f"{name}.crt", out_dir / f"{name}.key"


def generate_pki(out_dir: Path) -> dict[str, Path]:
    """Generate Root CA + Mosquitto, Nginx, Backend, and Gateway certificates idempotently."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ca_crt_path = out_dir / "ca.crt"
    ca_key_path = out_dir / "ca.key"

    if (
        ca_crt_path.exists()
        and ca_key_path.exists()
        and (out_dir / "mosquitto.crt").exists()
        and (out_dir / "nginx.crt").exists()
        and (out_dir / "backend.crt").exists()
        and (out_dir / "gateway.crt").exists()
    ):
        return {
            "ca": ca_crt_path,
            "mosquitto": out_dir / "mosquitto.crt",
            "nginx": out_dir / "nginx.crt",
            "backend": out_dir / "backend.crt",
            "gateway": out_dir / "gateway.crt",
        }

    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(timezone.utc)
    ca_subject = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "NETH Group 22"),
            x509.NameAttribute(NameOID.COMMON_NAME, "NETH Internal Root CA"),
        ]
    )
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_subject)
        .issuer_name(ca_subject)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_encipherment=False,
                key_cert_sign=True,
                crl_sign=True,
                content_commitment=False,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    _write_key_and_cert(out_dir, "ca", ca_key, ca_cert)

    mosq_crt, _ = _issue_leaf(
        out_dir,
        "mosquitto",
        "mosquitto",
        ["mosquitto", "localhost"],
        ["127.0.0.1"],
        ca_key,
        ca_cert,
        [ExtendedKeyUsageOID.SERVER_AUTH],
    )
    nginx_crt, _ = _issue_leaf(
        out_dir,
        "nginx",
        "neth-dashboard",
        ["dashboard", "nginx", "localhost"],
        ["127.0.0.1"],
        ca_key,
        ca_cert,
        [ExtendedKeyUsageOID.SERVER_AUTH],
    )
    backend_crt, _ = _issue_leaf(
        out_dir,
        "backend",
        "neth-backend",
        ["backend", "localhost"],
        ["127.0.0.1"],
        ca_key,
        ca_cert,
        [ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH],
    )
    gw_crt, _ = _issue_leaf(
        out_dir,
        "gateway",
        "neth-gateway",
        ["gateway", "localhost"],
        ["127.0.0.1"],
        ca_key,
        ca_cert,
        [ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH],
    )
    return {
        "ca": ca_crt_path,
        "mosquitto": mosq_crt,
        "nginx": nginx_crt,
        "backend": backend_crt,
        "gateway": gw_crt,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate NETH internal mTLS/HTTPS certificates")
    parser.add_argument("--out-dir", type=Path, default=Path("/certs"))
    args = parser.parse_args()
    paths = generate_pki(args.out_dir)
    for k, p in paths.items():
        print(f"PKI ready [{k}]: {p}")


if __name__ == "__main__":
    main()
