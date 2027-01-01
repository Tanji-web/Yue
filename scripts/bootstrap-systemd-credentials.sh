#!/usr/bin/env bash
set -euo pipefail

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run this script with sudo: sudo bash scripts/bootstrap-systemd-credentials.sh" >&2
  exit 1
fi

if ! command -v systemd-creds >/dev/null 2>&1; then
  echo "systemd-creds is unavailable. Use Ubuntu Server 24.04 LTS or newer." >&2
  exit 1
fi

credential_dir=/etc/yue/credentials
encrypted_key="$credential_dir/yue-store-key.cred"
install -d -o root -g root -m 0700 "$credential_dir"
if [[ -e "$encrypted_key" || -L "$encrypted_key" ]]; then
  echo "An encrypted Yue store key already exists; refusing to overwrite it." >&2
  exit 1
fi

# /run is a volatile tmpfs on supported Ubuntu Server hosts. Never create the
# plaintext Fernet key under /root or another persistent filesystem.
run_fs=$(findmnt --noheadings --output FSTYPE --target /run)
if [[ "$run_fs" != "tmpfs" ]]; then
  echo "Refusing to create a plaintext key because /run is not a tmpfs filesystem." >&2
  exit 1
fi
plain_key=$(mktemp /run/yue-store-key.XXXXXX)
cleanup() {
  rm -f -- "$plain_key"
}
trap cleanup EXIT
chmod 0600 "$plain_key"

python3 - "$plain_key" <<'PY'
import base64
import secrets
import sys
from pathlib import Path
Path(sys.argv[1]).write_text(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii") + "\n")
PY

systemd-creds encrypt --name=yue-store-key --with-key=host \
  "$plain_key" "$encrypted_key"
chmod 0600 "$encrypted_key"
echo "Encrypted systemd credential created at $encrypted_key"
echo "The temporary plaintext key was held in /run (tmpfs) and is being removed."
echo "Preserve a separate encrypted Yue migration bundle for disaster recovery."
