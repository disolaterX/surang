#!/bin/sh
set -eu

[ "${RENEWED_LINEAGE:-}" = "@CERT_DIR@" ] || exit 0

as_relay() {
    setpriv --reuid "$user" --regid "$group" --clear-groups --no-new-privs sh -c "umask 077 && cd /run/surang && $1"
}

if user=$(stat -c %u /run/surang/ 2>/dev/null) && group=$(stat -c %g /run/surang/) && [ "$user" -ne 0 ]; then
    as_relay 'cat > key.pem.new' < "$RENEWED_LINEAGE/privkey.pem"
    as_relay 'cat > cert.pem.new' < "$RENEWED_LINEAGE/fullchain.pem"
    as_relay 'mv -f key.pem.new key.pem && mv -f cert.pem.new cert.pem'
fi

nginx -t -q && systemctl reload nginx
