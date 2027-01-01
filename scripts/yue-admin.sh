#!/usr/bin/env bash
set -euo pipefail

if [[ "$#" -eq 0 ]]; then
  echo "Usage: scripts/yue-admin.sh <companion arguments>" >&2
  exit 2
fi

# Run interactive maintenance commands with the same encrypted credential
# material as the long-running service, under the same filesystem restrictions.
exec sudo systemd-run --quiet --pty --wait --collect \
  --unit="yue-admin-$(date +%s)" \
  --property=User=yue \
  --property=Group=yue \
  --property=WorkingDirectory=/opt/yue \
  --property=EnvironmentFile=/etc/yue/yue.env \
  --property=Environment=YUE_CREDENTIAL_STORE_PATH=/var/lib/yue/credentials.json.enc \
  --property=LoadCredentialEncrypted=yue-store-key:/etc/yue/credentials/yue-store-key.cred \
  --property=UMask=0077 \
  --property=NoNewPrivileges=true \
  --property=PrivateTmp=true \
  --property=ProtectSystem=strict \
  --property=ProtectHome=true \
  --property=ReadWritePaths=/var/lib/yue \
  /opt/yue/.venv/bin/companion "$@"
