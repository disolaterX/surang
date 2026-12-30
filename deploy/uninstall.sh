#!/bin/bash
set -euo pipefail
export LC_ALL=C

MANIFEST=/etc/surang/manifest
SITE=/etc/nginx/sites-available/zz-surang
SITE_LINK=/etc/nginx/sites-enabled/zz-surang
dry=

die() {
    echo "uninstall.sh: $*" >&2
    exit 1
}

case ${1:-} in
    "") ;;
    --dry-run) dry=1 ;;
    *) echo "usage: uninstall.sh [--dry-run]   removes exactly what install.sh added" >&2; exit 2 ;;
esac
[ "$(id -u)" = 0 ] || die "run it as root"
[ -f $MANIFEST ] || die "$MANIFEST is missing: nothing was installed by install.sh"

while read -r kind path; do
    case $kind in
        link) [ ! -e "$path" ] || [ -L "$path" ] || die "$path is no longer the link that was installed. Move it away and run this again. Nothing changed." ;;
        directory | token | reloaded) ;;
        *)
            if [ -e "$path" ] && ! grep -Fxq "$(sha256sum <"$path" | cut -d' ' -f1) $path" $MANIFEST; then
                die "$path was changed after the installation. Move it away and run this again. Nothing changed."
            fi
            ;;
    esac
done <$MANIFEST

run() {
    echo "$*"
    [ -n "$dry" ] || "$@"
}

if grep -Eq " ($SITE|$SITE_LINK)\$" $MANIFEST; then
    run rm -f $SITE_LINK
    run nginx -t -q || die "nginx refuses its configuration without surang, so it was not reloaded. Fix that and run this again."
    run systemctl reload nginx
fi
if [ -e /etc/systemd/system/surang.service ]; then
    run systemctl disable --now surang
fi
tac $MANIFEST | while read -r kind path; do
    case $kind in
        directory | reloaded) ;;
        *) run rm -f "$path" ;;
    esac
done
run systemctl daemon-reload
if [ -z "$dry" ]; then
    systemctl reset-failed surang 2>/dev/null || true
fi
directories=$(tac $MANIFEST | sed -n 's/^directory //p')
run rm -f $MANIFEST
for path in $directories; do
    run rmdir "$path" || echo "kept $path: it holds files surang did not create"
done
[ -z "$dry" ] || echo "dry run: nothing changed"
