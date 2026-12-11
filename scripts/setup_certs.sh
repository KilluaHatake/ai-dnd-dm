#!/usr/bin/env bash
# setup_certs.sh — V8 (Q10): LAN TLS certs into certs/ (gitignored).
#
# mkcert (present on this box) signs with a local CA kept in
# ~/.local/share/mkcert. The CA root (rootCA.pem) must be INSTALLED on each
# CLIENT device for browsers to trust the cert — `mkcert -install` (sudo)
# trusts it on THIS machine only and is deliberately NOT run here (no system
# changes from the build session). Fallback when mkcert is absent: openssl
# self-signed with SAN (no system packages, no sudo).
#
# v1 serve decision (task V8 / REVIEW §4bis): the LAN serve defaults to HTTP
# — v1 uses no secure-context features (no mic/geolocation/PWA service
# worker), and an untrusted CA means warning screens on every phone. Certs
# generated here are ready for `SERVE_TLS=1 scripts/serve_game.sh` once the
# CA is trusted on the client devices. Full runbook: docs/LAN_TEST.md.
#
# Usage: scripts/setup_certs.sh   (idempotent — regenerates on each run)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CERT_DIR="$ROOT/certs"
CERT="$CERT_DIR/lan-cert.pem"
KEY="$CERT_DIR/lan-key.pem"
mkdir -p "$CERT_DIR"

# SANs: localhost + loopbacks + every current global IPv4 (LAN IP may change
# across DHCP leases — rerun this script after a reconnect).
LAN_IPS=()
while read -r ip; do
  [[ -n "$ip" ]] && LAN_IPS+=("$ip")
done < <(
  {
    ip -4 -o addr show scope global 2>/dev/null | awk '{print $4}' | cut -d/ -f1
    ip route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i <= NF; i++) if ($i == "src") print $(i + 1)}'
  } | sort -u
)
SAN_ARGS=(localhost 127.0.0.1 ::1)
for ip in "${LAN_IPS[@]}"; do SAN_ARGS+=("$ip"); done

if command -v mkcert >/dev/null 2>&1; then
  echo "== mkcert: signing for ${SAN_ARGS[*]} =="
  mkcert -cert-file "$CERT" -key-file "$KEY" "${SAN_ARGS[@]}"
  CA_ROOT="$(mkcert -CAROOT)"
  echo "CA root: $CA_ROOT/rootCA.pem"
  echo "Client trust: copy rootCA.pem to each phone/laptop and install it"
  echo "(iOS: profile install + Settings>General>About>Certificate Trust Settings;"
  echo " Android: install as CA cert). This machine: 'mkcert -install' (sudo, skipped)."
else
  echo "== mkcert absent — openssl self-signed fallback (SAN, 825 days) =="
  SAN="DNS:localhost,IP:127.0.0.1,IP:::1"
  for ip in "${LAN_IPS[@]}"; do SAN="$SAN,IP:$ip"; done
  openssl req -x509 -newkey rsa:2048 -nodes -days 825 \
    -keyout "$KEY" -out "$CERT" \
    -subj "/CN=ai-dnd-dm LAN" \
    -addext "subjectAltName=$SAN" \
    -addext "basicConstraints=critical,CA:FALSE" \
    -addext "keyUsage=digitalSignature,keyEncipherment" \
    -addext "extendedKeyUsage=serverAuth"
  echo "Self-signed: every client will see a cert warning — accept it per device,"
  echo "or distribute $CERT as a trusted root (weaker; LAN-only)."
fi

chmod 600 "$KEY"
echo "wrote: $CERT"
echo "wrote: $KEY"