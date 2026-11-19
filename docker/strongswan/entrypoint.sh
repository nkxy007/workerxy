#!/bin/sh
set -eu
umask 077

STRONGMAN_HOME=/opt/strongman
STRONGMAN_DATA_DIR="${STRONGMAN_DATA_DIR:-/var/lib/strongman}"
STRONGMAN_ADMIN_USERNAME="${STRONGMAN_ADMIN_USERNAME:-admin}"
STRONGMAN_ADMIN_PASSWORD_FILE="${STRONGMAN_ADMIN_PASSWORD_FILE:-/run/secrets/strongman_admin_password}"

case "$STRONGMAN_ADMIN_USERNAME" in
    *[!A-Za-z0-9_.@+-]*|'')
        echo "error: STRONGMAN_ADMIN_USERNAME contains unsupported characters" >&2
        exit 1
        ;;
esac

if [ ! -s "$STRONGMAN_ADMIN_PASSWORD_FILE" ]; then
    echo "error: strongMan administrator password is missing or empty at $STRONGMAN_ADMIN_PASSWORD_FILE" >&2
    exit 1
fi

VPN_BOOTSTRAP_ENABLED="${VPN_BOOTSTRAP_ENABLED:-true}"
case "$VPN_BOOTSTRAP_ENABLED" in
    true|false) ;;
    *) echo "error: VPN_BOOTSTRAP_ENABLED must be true or false" >&2; exit 1 ;;
esac

if [ "$VPN_BOOTSTRAP_ENABLED" = true ]; then
required_vars="VPN_REMOTE_ADDRESS VPN_LOCAL_ID VPN_REMOTE_ID VPN_LOCAL_SUBNET VPN_REMOTE_SUBNET"
for variable_name in $required_vars; do
    eval "variable_value=\${$variable_name:-}"
    if [ -z "$variable_value" ]; then
        echo "error: $variable_name must be set" >&2
        exit 1
    fi
done

validate_value() {
    variable_name="$1"
    variable_value="$2"
    case "$variable_value" in
        *[!A-Za-z0-9_.:@,%/+=\ -]*)
            echo "error: $variable_name contains unsupported characters" >&2
            exit 1
            ;;
    esac
}

for variable_name in VPN_REMOTE_ADDRESS VPN_LOCAL_ID VPN_REMOTE_ID VPN_LOCAL_SUBNET VPN_REMOTE_SUBNET; do
    eval "variable_value=\${$variable_name}"
    validate_value "$variable_name" "$variable_value"
done

VPN_IKE_PROPOSALS="${VPN_IKE_PROPOSALS:-aes256gcm16-prfsha384-ecp384}"
VPN_ESP_PROPOSALS="${VPN_ESP_PROPOSALS:-aes256gcm16-ecp384}"
VPN_START_ACTION="${VPN_START_ACTION:-start}"
validate_value VPN_IKE_PROPOSALS "$VPN_IKE_PROPOSALS"
validate_value VPN_ESP_PROPOSALS "$VPN_ESP_PROPOSALS"

case "$VPN_START_ACTION" in
    start|trap|none) ;;
    *)
        echo "error: VPN_START_ACTION must be start, trap, or none" >&2
        exit 1
        ;;
esac

VPN_PSK_FILE="${VPN_PSK_FILE:-/run/secrets/vpn_psk}"
if [ ! -r "$VPN_PSK_FILE" ]; then
    echo "error: VPN PSK secret is not readable at $VPN_PSK_FILE" >&2
    exit 1
fi
VPN_PSK_B64="$(base64 < "$VPN_PSK_FILE" | tr -d '\n')"
if [ -z "$VPN_PSK_B64" ]; then
    echo "error: VPN PSK secret must not be empty" >&2
    exit 1
fi

export VPN_IKE_PROPOSALS VPN_ESP_PROPOSALS VPN_START_ACTION VPN_PSK_B64
fi
install -d -m 0700 /run/strongswan
for credential_dir in x509 x509ca x509ocsp x509aa x509ac x509crl pubkey private rsa ecdsa bliss pkcs8 pkcs12; do
    install -d -m 0700 "/run/strongswan/$credential_dir"
done
if [ "$VPN_BOOTSTRAP_ENABLED" = true ]; then
    envsubst < /usr/local/share/strongswan/swanctl.conf.template \
        > /run/strongswan/swanctl.conf
else
    : > /run/strongswan/swanctl.conf
fi
chmod 0600 /run/strongswan/swanctl.conf
unset VPN_PSK_B64

export SWANCTL_DIR=/run/strongswan
/usr/lib/ipsec/charon &
charon_pid=$!
strongman_pid=""

cleanup() {
    if [ -n "$strongman_pid" ]; then
        kill -TERM "$strongman_pid" 2>/dev/null || true
        wait "$strongman_pid" 2>/dev/null || true
    fi
    kill -TERM "$charon_pid" 2>/dev/null || true
    wait "$charon_pid" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 0' INT TERM

attempt=0
# A socket file can survive a container restart before the new daemon listens.
# Wait for a successful VICI request, not just the filesystem entry.
while [ ! -S /run/charon.vici ] || ! swanctl --stats >/dev/null 2>&1; do
    attempt=$((attempt + 1))
    if [ "$attempt" -ge 50 ]; then
        echo "error: charon VICI service did not become ready" >&2
        exit 1
    fi
    if ! kill -0 "$charon_pid" 2>/dev/null; then
        echo "error: charon exited during startup" >&2
        wait "$charon_pid"
        exit 1
    fi
    sleep 0.1
done

swanctl --load-all

install -d -m 0700 "$STRONGMAN_DATA_DIR" "$STRONGMAN_DATA_DIR/media"
touch "$STRONGMAN_DATA_DIR/db.sqlite3"
ln -sfn "$STRONGMAN_DATA_DIR/db.sqlite3" "$STRONGMAN_HOME/strongMan/db.sqlite3"
ln -sfn "$STRONGMAN_DATA_DIR/media" "$STRONGMAN_HOME/strongMan/media"

cd "$STRONGMAN_DATA_DIR"
export PYTHONPATH="$STRONGMAN_HOME"
export DJANGO_SETTINGS_MODULE=strongMan.settings.production
export STRONGMAN_ADMIN_USERNAME STRONGMAN_ADMIN_PASSWORD_FILE

"$STRONGMAN_HOME/venv/bin/python" "$STRONGMAN_HOME/manage.py" migrate --noinput
ln -sfn "$STRONGMAN_DATA_DIR/secret_key.txt" "$STRONGMAN_HOME/secret_key.txt"
ln -sfn "$STRONGMAN_DATA_DIR/db_key.txt" "$STRONGMAN_HOME/db_key.txt"
"$STRONGMAN_HOME/venv/bin/python" "$STRONGMAN_HOME/manage.py" shell -c '
import os
from pathlib import Path
from django.contrib.auth import get_user_model

password = Path(os.environ["STRONGMAN_ADMIN_PASSWORD_FILE"]).read_text().rstrip("\r\n")
if not password:
    raise SystemExit("strongMan administrator password must not be empty")
User = get_user_model()
user, _ = User.objects.get_or_create(username=os.environ["STRONGMAN_ADMIN_USERNAME"])
user.is_staff = True
user.is_superuser = True
user.set_password(password)
user.save()
'

# Restore any connections previously persisted by strongMan.
"$STRONGMAN_HOME/venv/bin/python" "$STRONGMAN_HOME/configloader.py"

"$STRONGMAN_HOME/venv/bin/gunicorn" \
    --workers "${STRONGMAN_WORKERS:-3}" \
    --bind 0.0.0.0:1515 \
    --access-logfile - \
    --error-logfile - \
    strongMan.wsgi:application &
strongman_pid=$!

while kill -0 "$charon_pid" 2>/dev/null && kill -0 "$strongman_pid" 2>/dev/null; do
    sleep 1
done

echo "error: gateway daemon or strongMan exited unexpectedly" >&2
exit 1
