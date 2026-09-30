#!/bin/sh
set -eu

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
install -d -m 0700 /run/strongswan
for credential_dir in x509 x509ca x509ocsp x509aa x509ac x509crl pubkey private rsa ecdsa bliss pkcs8 pkcs12; do
    install -d -m 0700 "/run/strongswan/$credential_dir"
done
envsubst < /usr/local/share/strongswan/swanctl.conf.template \
    > /run/strongswan/swanctl.conf
chmod 0600 /run/strongswan/swanctl.conf
unset VPN_PSK_B64

export SWANCTL_DIR=/run/strongswan
/usr/lib/ipsec/charon &
charon_pid=$!

cleanup() {
    kill -TERM "$charon_pid" 2>/dev/null || true
    wait "$charon_pid" 2>/dev/null || true
}
trap cleanup INT TERM EXIT

attempt=0
while [ ! -S /run/charon.vici ]; do
    attempt=$((attempt + 1))
    if [ "$attempt" -ge 50 ]; then
        echo "error: charon VICI socket was not created" >&2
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
wait "$charon_pid"
