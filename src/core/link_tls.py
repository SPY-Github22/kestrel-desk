"""X.509 identities and standard TLS 1.3 contexts for Kestrel Link."""

from __future__ import annotations

import hashlib
import ssl
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from src.core.link_store import private_write


class LinkIdentity:
    def __init__(self, directory: Path, device_id: str):
        self._bundle = directory / "identity.pem"
        if not self._bundle.exists():
            key = ec.generate_private_key(ec.SECP256R1())
            name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, device_id)])
            now = datetime.now(timezone.utc)
            certificate = (
                x509.CertificateBuilder()
                .subject_name(name)
                .issuer_name(name)
                .public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=5))
                .not_valid_after(now + timedelta(days=3650))
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .sign(key, hashes.SHA256())
            )
            private_write(
                self._bundle,
                certificate.public_bytes(serialization.Encoding.PEM)
                + key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
            )
        self.certificate = x509.load_pem_x509_certificate(self._bundle.read_bytes())
        self.pem = self.certificate.public_bytes(serialization.Encoding.PEM).decode("ascii")
        self.fingerprint = self.certificate.fingerprint(hashes.SHA256()).hex()

    def server(self, peer_certificates: list[str] | None) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        _configure(context)
        context.num_tickets = 0
        context.load_cert_chain(self._bundle)
        if peer_certificates is not None:
            context.verify_mode = ssl.CERT_REQUIRED
            if peer_certificates:
                context.load_verify_locations(cadata="".join(peer_certificates))
        return context

    def client(self, pinned_server_pem: str, *, present_identity: bool = True) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        _configure(context)
        # The self-signed certificate is the trust anchor. The endpoint can move between paths.
        context.check_hostname = False
        context.load_verify_locations(cadata=pinned_server_pem)
        if present_identity:
            context.load_cert_chain(self._bundle)
        return context


def _configure(context: ssl.SSLContext) -> None:
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.maximum_version = ssl.TLSVersion.TLSv1_3
    context.options |= ssl.OP_NO_TICKET


def parse_peer_certificate(pem: object) -> tuple[str, str]:
    if not isinstance(pem, str) or len(pem) > 4096 or not pem.startswith("-----BEGIN CERTIFICATE-----"):
        raise ValueError("Invalid device certificate.")
    try:
        certificate = x509.load_pem_x509_certificate(pem.encode("ascii"))
        certificate.verify_directly_issued_by(certificate)
    except Exception as exc:
        raise ValueError("Invalid self-signed device certificate.") from exc
    now = datetime.now(timezone.utc)
    if not certificate.not_valid_before_utc <= now <= certificate.not_valid_after_utc:
        raise ValueError("The device certificate has expired or is not yet valid.")
    canonical = certificate.public_bytes(serialization.Encoding.PEM).decode("ascii")
    return canonical, certificate.fingerprint(hashes.SHA256()).hex()


def authenticated_fingerprint(ssl_object: ssl.SSLObject | None) -> str | None:
    certificate = ssl_object.getpeercert(binary_form=True) if ssl_object else None
    return hashlib.sha256(certificate).hexdigest() if certificate else None
