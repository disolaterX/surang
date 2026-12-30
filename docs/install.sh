#!/bin/sh
set -eu

FILES=https://github.com/disolaterX/surang/releases/latest/download

die() {
    echo "install.sh: $*" >&2
    exit 1
}

usage() {
    cat <<TEXT
Installs or updates surang on this machine, without root.

usage: install.sh [--dir DIR]
  --dir DIR   where the program goes (default: ~/.local/bin)
TEXT
}

main() {
    dir=$HOME/.local/bin
    while [ $# -gt 0 ]; do
        case $1 in
            --dir) [ $# -ge 2 ] || die "--dir needs a value"; dir=$2; shift 2 ;;
            -h | --help) usage; exit 0 ;;
            *) usage >&2; exit 2 ;;
        esac
    done

    case $(uname -m) in
        arm64 | aarch64) arch=arm64 ;;
        x86_64 | amd64) arch=amd64 ;;
        *) die "there is no surang for $(uname -m)" ;;
    esac
    case $(uname -s) in
        Darwin)
            system=macos
            [ "$(sysctl -n hw.optional.arm64 2>/dev/null || true)" != 1 ] || arch=arm64
            [ "$(sw_vers -productVersion | cut -d. -f1)" -ge 15 ] || die "surang needs macOS 15 or newer"
            ;;
        Linux)
            system=linux
            glibc=$(getconf GNU_LIBC_VERSION 2>/dev/null | cut -d' ' -f2) || true
            [ -n "$glibc" ] || die "surang needs a Linux with glibc, so it does not run on Alpine"
            [ "$(printf '2.34\n%s\n' "$glibc" | sort -t. -k1,1n -k2,2n | head -n 1)" = 2.34 ] || die "surang needs glibc 2.34 or newer, this system has $glibc"
            ;;
        *) die "there is no surang for $(uname -s)" ;;
    esac
    command -v curl >/dev/null || die "curl is missing"
    if command -v sha256sum >/dev/null; then sum=sha256sum; else sum="shasum -a 256"; fi

    name=surang-$system-$arch
    work=$(mktemp -d)
    trap 'rm -rf "$work"' EXIT
    trap 'exit 1' HUP INT TERM
    echo "downloading $name"
    curl -fsSL --retry 3 -o "$work/$name.tar.gz" "$FILES/$name.tar.gz" || die "cannot download $FILES/$name.tar.gz"
    curl -fsSL --retry 3 -o "$work/SHA256SUMS" "$FILES/SHA256SUMS" || die "cannot download $FILES/SHA256SUMS"
    want=$(awk -v file="$name.tar.gz" '$2 == file { print $1 }' "$work/SHA256SUMS")
    got=$($sum <"$work/$name.tar.gz" | cut -d' ' -f1)
    [ -n "$want" ] && [ "$want" = "$got" ] || die "the download does not match its checksum, nothing was installed"
    tar -xzf "$work/$name.tar.gz" -C "$work"
    version=$("$work/$name/surang" --version) || die "the program does not run on this system, nothing was installed"

    mkdir -p "$dir"
    [ ! -d "$dir/surang" ] || die "$dir/surang is a directory"
    cp "$work/$name/surang" "$dir/.surang-new"
    chmod 755 "$dir/.surang-new"
    mv -f "$dir/.surang-new" "$dir/surang"
    echo "installed $version in $dir/surang"

    case :$PATH: in
        *":$dir:"*) ;;
        *) echo "$dir is not in your PATH. Add this line to your shell's settings: export PATH=\"$dir:\$PATH\"" ;;
    esac
    [ -e "$HOME/.config/surang/surang.toml" ] || echo "next, connect it to your server: https://surang.disolaterx.com/docs.html#machine"
}

main "$@"
