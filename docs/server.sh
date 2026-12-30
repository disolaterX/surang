#!/bin/bash
set -euo pipefail

FILES=https://github.com/disolaterX/surang/releases/latest/download

die() {
    echo "server.sh: $*" >&2
    exit 1
}

usage() {
    cat <<TEXT
Installs, upgrades or removes the surang relay on a Linux server that runs nginx and systemd.

usage: server.sh --domain NAME [options]     install or upgrade
       server.sh uninstall [--dry-run]       remove everything the install added

  --dry-run   print every change and make none
  All options: https://surang.disolaterx.com/docs.html#server
TEXT
}

main() {
    case ${1:-} in
        "" | -h | --help) usage; exit 0 ;;
    esac
    [ "$(uname -s)" = Linux ] || die "this is for the server. On your own machine use install.sh"
    [ "$(id -u)" = 0 ] || die "run it as root: put sudo before bash"
    case $(uname -m) in
        aarch64) arch=arm64 ;;
        x86_64) arch=amd64 ;;
        *) die "there is no surang for $(uname -m)" ;;
    esac
    command -v curl >/dev/null || die "curl is missing"

    name=surang-linux-$arch
    work=$(mktemp -d)
    trap 'rm -rf "$work"' EXIT
    curl -fsSL --retry 3 -o "$work/$name.tar.gz" "$FILES/$name.tar.gz" || die "cannot download $FILES/$name.tar.gz"
    curl -fsSL --retry 3 -o "$work/SHA256SUMS" "$FILES/SHA256SUMS" || die "cannot download $FILES/SHA256SUMS"
    want=$(awk -v file="$name.tar.gz" '$2 == file { print $1 }' "$work/SHA256SUMS")
    got=$(sha256sum <"$work/$name.tar.gz" | cut -d' ' -f1)
    [ -n "$want" ] && [ "$want" = "$got" ] || die "the download does not match its checksum, nothing was changed"
    tar --no-same-owner -xzf "$work/$name.tar.gz" -C "$work"

    if [ "$1" = uninstall ]; then
        shift
        "$work/$name/deploy/uninstall.sh" "$@" </dev/null
    else
        "$work/$name/deploy/install.sh" --binary "$work/$name/surang" "$@" </dev/null
    fi
}

main "$@"
