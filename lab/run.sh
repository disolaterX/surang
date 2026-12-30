#!/bin/bash
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
HOST_ARCH=$(uname -m | sed -e 's/aarch64/arm64/' -e 's/x86_64/amd64/')

usage() {
    cat >&2 <<TEXT
usage: lab/run.sh build [arm64|amd64]          write dist/surang-linux-ARCH (default: amd64, the server's)
       lab/run.sh test [arm64|amd64]           blood check, lint and test, then build and tests/smoke.py (default: $HOST_ARCH)
       lab/run.sh smoke [arm64|amd64] [NAME]   tests/smoke.py on dist/surang-linux-ARCH
       lab/run.sh server [arm64|amd64] [FILE]  rehearse the server with nginx and systemd (default: $HOST_ARCH, dist/surang-linux-ARCH)
TEXT
    exit 2
}

image() {
    docker build -q --platform "linux/$2" --target "$1" -t "surang-lab:$3" "$ROOT/lab" >/dev/null
}

in_lab() {
    local arch=$1
    shift
    image build "$arch" "$arch"
    docker run --rm --init --name "surang-lab-$$" --platform "linux/$arch" --cpus 4 --memory 3g --pids-limit 4096 \
        -v "$ROOT:/src:ro" -v "surang-lab-cache-$arch:/root/.cache" -v "$ROOT/dist:/dist" "surang-lab:$arch" \
        bash -euo pipefail -c 'mkdir /work; tar -C /src --exclude=./.git --exclude=./.blood --exclude=./dist --exclude=./parts -cf - . | tar -C /work -xf -; cd /work; '"$1" lab "${@:2}"
}

[ $# -ge 1 ] || usage
command=$1
shift
arch=$HOST_ARCH
[ "$command" != build ] || arch=amd64
case ${1:-} in arm64 | amd64) arch=$1; shift ;; esac
mkdir -p "$ROOT/dist"
binary=$ROOT/dist/surang-linux-$arch
make="blood build --release -o /dist/surang-linux-$arch"

case $command in
    build)
        in_lab "$arch" "$make"
        ls -l "$binary"
        ;;
    test)
        in_lab "$arch" "failed=; for stage in 'blood check' 'blood lint' 'blood test' '$make' 'python3 tests/smoke.py /dist/surang-linux-$arch'; do
            echo \"== \$stage\"
            \$stage || failed=\"\$failed, \$stage\"
        done
        [ -z \"\$failed\" ] || { echo \"FAILED: \${failed#, }\"; exit 1; }
        echo 'all stages passed'"
        ;;
    smoke)
        [ -x "$binary" ] || { echo "$binary is missing, run: lab/run.sh build $arch" >&2; exit 1; }
        in_lab "$arch" "python3 tests/smoke.py /dist/surang-linux-$arch \"\$@\"" "$@"
        ;;
    server)
        image server "$arch" "server-$arch"
        exec python3 "$ROOT/lab/server.py" "$arch" "${1:-$binary}"
        ;;
    *) usage ;;
esac
