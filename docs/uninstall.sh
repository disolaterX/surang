#!/bin/sh
set -eu

die() {
    echo "uninstall.sh: $*" >&2
    exit 1
}

usage() {
    cat <<TEXT
Removes surang from this machine.

usage: uninstall.sh [--dir DIR] [--all]
  --dir DIR   where the program is (default: ~/.local/bin)
  --all       also remove surang.toml and the token from ~/.config/surang
TEXT
}

main() {
    dir=$HOME/.local/bin
    settings=$HOME/.config/surang
    all=
    while [ $# -gt 0 ]; do
        case $1 in
            --dir) [ $# -ge 2 ] || die "--dir needs a value"; dir=$2; shift 2 ;;
            --all) all=1; shift ;;
            -h | --help) usage; exit 0 ;;
            *) usage >&2; exit 2 ;;
        esac
    done

    if [ -f "$dir/surang" ]; then
        case $("$dir/surang" --version 2>/dev/null || true) in
            "surang "*) rm -f "$dir/surang"; echo "removed $dir/surang" ;;
            *) die "$dir/surang is some other program, nothing was removed" ;;
        esac
    else
        echo "there is no $dir/surang"
    fi
    other=$(command -v surang || true)
    [ -z "$other" ] || [ "$other" = "$dir/surang" ] || echo "there is another one: $other"

    if [ -n "$all" ]; then
        for file in "$settings/surang.toml" "$settings/token"; do
            [ ! -e "$file" ] || { rm -f "$file"; echo "removed $file"; }
        done
        [ ! -d "$settings" ] || rmdir "$settings" 2>/dev/null || echo "kept $settings: it holds other files"
    elif [ -d "$settings" ]; then
        echo "kept your settings in $settings (--all removes them)"
    fi
    if pgrep -x surang >/dev/null 2>&1; then
        echo "surang is still running: stop it with Ctrl-C where you started it"
    fi
}

main "$@"
