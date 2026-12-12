#!/usr/bin/env bash
set -euo pipefail

# Generate an offline self-signed TLS certificate for local LAN HTTPS deployment.
OUT_DIR="${1:-docker/certs}"
mkdir -p "$OUT_DIR"

openssl req -x509 -nodes -newkey rsa:4096 \
  -days 365 \
  -keyout "$OUT_DIR/server.key" \
  -out "$OUT_DIR/server.crt" \
  -subj "/CN=tracetel.local/O=TRACE-TEL Forensic Workbench" \
  -addext "subjectAltName=DNS:localhost,DNS:tracetel.local,IP:127.0.0.1"

chmod 600 "$OUT_DIR/server.key"
echo "Generated TLS certificate at $OUT_DIR/server.crt and private key at $OUT_DIR/server.key"
echo "Mount $OUT_DIR:/etc/nginx/certs:ro with frontend/nginx-tls.conf and set AUTH_COOKIE_SECURE=true in .env."
