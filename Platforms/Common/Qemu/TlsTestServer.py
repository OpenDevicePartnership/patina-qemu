# @file TlsTestServer.py
#
# Ephemeral local TLS 1.3 HTTPS server for QEMU guestfwd network tests.
# Generates a fresh ECDSA P-256 Root CA and leaf certificate (SAN = IP:10.0.2.100)
# per run so no private keys or certificates are committed to the repository.
#
# Copyright (c) Microsoft Corporation. All rights reserved.
# SPDX-License-Identifier: BSD-2-Clause-Patent
##

import http.server
import logging
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Optional

GUEST_TLS_IP = "10.0.2.100"
GUEST_TLS_PORT = 443
EXPECTED_PATH = "/hello"
RESPONSE_BODY = b"patina-tls13-ok"
FW_CFG_CA_NAME = "opt/patina/tls_test_ca.der"


def _find_openssl() -> str:
    found = shutil.which("openssl")
    if found:
        return found
    for candidate in (
        r"C:\msys64\ucrt64\bin\openssl.exe",
        r"C:\msys64\mingw64\bin\openssl.exe",
        r"C:\Program Files\Git\usr\bin\openssl.exe",
    ):
        if Path(candidate).is_file():
            return candidate
    raise RuntimeError(
        "openssl executable not found on PATH or standard Windows locations"
    )


def _generate_ecdsa_p256_pki(work_dir: Path) -> tuple[Path, Path, Path]:
    """Generates an ephemeral ECDSA P-256 Root CA (DER) and IP-SAN leaf cert/key (PEM)."""
    openssl = _find_openssl()

    ca_key = work_dir / "ca.key"
    ca_pem = work_dir / "ca.pem"
    ca_der = work_dir / "ca.der"
    ca_ext = work_dir / "ca.cnf"

    srv_key = work_dir / "server.key"
    srv_csr = work_dir / "server.csr"
    srv_pem = work_dir / "server.pem"
    srv_ext = work_dir / "server_ext.cnf"

    ca_ext.write_text(
        "[req]\n"
        "distinguished_name = dn\n"
        "x509_extensions = v3_ca\n"
        "prompt = no\n"
        "[dn]\n"
        "CN = Patina QEMU Ephemeral Root CA\n"
        "[v3_ca]\n"
        "basicConstraints = critical,CA:TRUE\n"
        "keyUsage = critical,keyCertSign,cRLSign\n"
        "subjectKeyIdentifier = hash\n",
        encoding="utf-8",
    )

    srv_ext.write_text(
        "basicConstraints = critical,CA:FALSE\n"
        "keyUsage = critical,digitalSignature\n"
        "extendedKeyUsage = serverAuth\n"
        f"subjectAltName = IP:{GUEST_TLS_IP}\n",
        encoding="utf-8",
    )

    def run(args: list[str]) -> None:
        subprocess.run(
            [openssl] + args,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )

    # Root CA key + self-signed cert (PEM and DER).
    run(["ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(ca_key)])
    run(
        [
            "req",
            "-new",
            "-x509",
            "-sha256",
            "-key",
            str(ca_key),
            "-config",
            str(ca_ext),
            "-days",
            "365",
            "-out",
            str(ca_pem),
        ]
    )
    run(["x509", "-in", str(ca_pem), "-outform", "DER", "-out", str(ca_der)])

    # Leaf server key + CSR + signed cert with IP:10.0.2.100 SAN.
    run(["ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(srv_key)])
    run(
        [
            "req",
            "-new",
            "-sha256",
            "-key",
            str(srv_key),
            "-subj",
            f"/CN={GUEST_TLS_IP}",
            "-out",
            str(srv_csr),
        ]
    )
    run(
        [
            "x509",
            "-req",
            "-sha256",
            "-in",
            str(srv_csr),
            "-CA",
            str(ca_pem),
            "-CAkey",
            str(ca_key),
            "-CAcreateserial",
            "-days",
            "365",
            "-extfile",
            str(srv_ext),
            "-out",
            str(srv_pem),
        ]
    )

    return ca_der, srv_pem, srv_key


class TlsTestServer:
    """Context manager running an ephemeral localhost TLS 1.3 HTTPS server for QEMU guestfwd."""

    def __init__(self) -> None:
        self._tmp_dir: Optional[tempfile.TemporaryDirectory[str]] = None
        self._httpd: Optional[http.server.ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.ca_der_path: Optional[Path] = None
        self.port: int = 0
        self.requests_handled: int = 0
        self.negotiated_versions: list[str] = []
        self.negotiated_ciphers: list[str] = []

    @property
    def guestfwd_arg(self) -> str:
        return f"tcp:{GUEST_TLS_IP}:{GUEST_TLS_PORT}-tcp:127.0.0.1:{self.port}"

    @property
    def fw_cfg_arg(self) -> str:
        if self.ca_der_path is None:
            raise RuntimeError("TlsTestServer has not been started")
        # QEMU -fw_cfg uses commas as option separators; paths on Windows use backslashes safely.
        return f"name={FW_CFG_CA_NAME},file={self.ca_der_path}"

    def start(self) -> "TlsTestServer":
        self._tmp_dir = tempfile.TemporaryDirectory(prefix="patina_tls13_")
        work_dir = Path(self._tmp_dir.name)
        ca_der, srv_pem, srv_key = _generate_ecdsa_p256_pki(work_dir)
        self.ca_der_path = ca_der

        server_ref = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:
                logging.info("TlsTestServer: " + (format % args))

            def do_GET(self) -> None:
                tls_ver = self.connection.version() if hasattr(self.connection, "version") else "unknown"
                cipher = self.connection.cipher() if hasattr(self.connection, "cipher") else None
                cipher_name = cipher[0] if cipher else "unknown"
                server_ref.negotiated_versions.append(str(tls_ver))
                server_ref.negotiated_ciphers.append(str(cipher_name))
                logging.info(
                    f"TlsTestServer: GET {self.path} over {tls_ver} ({cipher_name})"
                )
                if self.path == EXPECTED_PATH:
                    server_ref.requests_handled += 1
                    self.close_connection = True
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(RESPONSE_BODY)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(RESPONSE_BODY)
                else:
                    body = b"not found"
                    self.send_response(404)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(body)

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.maximum_version = ssl.TLSVersion.TLSv1_3
        ctx.load_cert_chain(certfile=str(srv_pem), keyfile=str(srv_key))
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)

        self.port = httpd.server_address[1]
        self._httpd = httpd
        self._thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        self._thread.start()
        logging.info(
            f"TlsTestServer: listening on 127.0.0.1:{self.port} (TLS 1.3 only, guest {GUEST_TLS_IP}:{GUEST_TLS_PORT})"
        )
        return self

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        if self._tmp_dir is not None:
            self._tmp_dir.cleanup()
            self._tmp_dir = None
            self.ca_der_path = None
