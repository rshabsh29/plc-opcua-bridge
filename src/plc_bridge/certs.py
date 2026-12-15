"""Self-signed client certificate for OPC UA Sign / SignAndEncrypt."""

from __future__ import annotations

import logging
import socket
from pathlib import Path
from typing import Tuple

from asyncua.crypto.cert_gen import setup_self_signed_certificate
from cryptography.x509.oid import ExtendedKeyUsageOID

log = logging.getLogger(__name__)

CERT_NAME = "client_cert.der"
KEY_NAME = "client_key.pem"


async def ensure_client_certificate(cert_dir: "str | Path", application_uri: str) -> Tuple[Path, Path]:
    """Create the certificate once and reuse it.

    The PLC must trust this certificate. In CODESYS, the first connection attempt puts
    it in the runtime's quarantine list. Move it to "Trusted" in the Security Screen.
    """
    d = Path(cert_dir)
    d.mkdir(parents=True, exist_ok=True)
    cert, key = d / CERT_NAME, d / KEY_NAME
    if not (cert.exists() and key.exists()):
        host = socket.gethostname()
        log.info("generating client certificate in %s (uri=%s)", d, application_uri)
        await setup_self_signed_certificate(
            key,
            cert,
            application_uri,
            host,
            [ExtendedKeyUsageOID.CLIENT_AUTH],
            {
                "organizationName": "plc-opcua-bridge",
                "commonName": f"plc-opcua-bridge@{host}",
            },
        )
        key.chmod(0o600)
    return cert, key
