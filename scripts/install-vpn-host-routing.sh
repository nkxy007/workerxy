#!/bin/sh
set -eu
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
if [ "$(id -u)" != 0 ]; then
    echo 'Run this one-time installer as an OS administrator.' >&2
    exit 1
fi
if [ "$#" != 2 ] || [ "$1" != '--user' ]; then
    echo 'Usage: install-vpn-host-routing.sh --user STREAMLIT_OS_USER' >&2
    exit 1
fi
route_user=$2
case "$route_user" in
    ''|*[!A-Za-z0-9_.-]*) echo 'Unsupported OS username.' >&2; exit 1 ;;
esac
case "$route_user" in
    [A-Za-z_]*) ;;
    *) echo 'Unsupported OS username.' >&2; exit 1 ;;
esac
id "$route_user" >/dev/null
script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
test -f "$script_dir/workerxy-vpn-route"
command -v visudo >/dev/null
install -d -m 0755 /usr/local/libexec
helper_stage=$(mktemp /usr/local/libexec/.workerxy-vpn-route.XXXXXX)
sudo_stage=$(mktemp /etc/sudoers.d/.workerxy-vpn-route.XXXXXX)
cleanup() { rm -f -- "$helper_stage" "$sudo_stage"; }
trap cleanup EXIT INT TERM
install -m 0755 "$script_dir/workerxy-vpn-route" "$helper_stage"
printf '%s ALL=(root) NOPASSWD: /usr/local/libexec/workerxy-vpn-route\n' "$route_user" > "$sudo_stage"
chmod 0440 "$sudo_stage"
visudo -cf "$sudo_stage"
mv -f -- "$helper_stage" /usr/local/libexec/workerxy-vpn-route
mv -f -- "$sudo_stage" /etc/sudoers.d/workerxy-vpn-routing
echo 'Installed root-owned VPN route broker and its command-specific sudo policy.'
echo 'No host route was changed by installation.'
