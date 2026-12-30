#!/bin/bash
set -euo pipefail
export LC_ALL=C

HERE=$(cd "$(dirname "$0")" && pwd)
STATE=/etc/surang
MANIFEST=$STATE/manifest
BINARY=/usr/local/bin/surang
UNIT=/etc/systemd/system/surang.service
SITE=/etc/nginx/sites-available/zz-surang
SITE_LINK=/etc/nginx/sites-enabled/zz-surang
HOOK=/etc/letsencrypt/renewal-hooks/deploy/surang

domain=tunnel.example.com
source=$HERE/../dist/surang-linux-amd64
cert_dir=
link=0.0.0.0:7000
http_port=8080
status_port=7001
ports=20000-20099
dry=

usage() {
    cat <<TEXT
Installs or upgrades the surang relay behind an nginx that already runs on this server.

usage: install.sh --domain NAME --binary FILE [options]
  --domain NAME       tunnels become subdomains of it (default: $domain)
  --binary FILE       the surang program (default: dist/surang-linux-amd64)
  --cert-dir DIR      holds fullchain.pem and privkey.pem for NAME and *.NAME
                      (default: /etc/letsencrypt/live/NAME)
  --link ADDR:PORT    where clients connect (default: $link)
  --http-port PORT    loopback port between nginx and the relay (default: $http_port)
  --status-port PORT  loopback port of the status page (default: $status_port)
  --ports FIRST-LAST  public ports for TCP and UDP tunnels (default: $ports)
  --dry-run           print every change and make none

It never restarts nginx, and stops before touching a file it did not create.
TEXT
}

die() {
    echo "install.sh: $*" >&2
    exit 1
}

while [ $# -gt 0 ]; do
    case $1 in
        --dry-run) dry=1; shift; continue ;;
        -h | --help) usage; exit 0 ;;
        --domain | --binary | --cert-dir | --link | --http-port | --status-port | --ports) [ $# -ge 2 ] || die "$1 needs a value" ;;
        *) usage >&2; exit 2 ;;
    esac
    case $1 in
        --domain) domain=$2 ;;
        --binary) source=$2 ;;
        --cert-dir) cert_dir=$2 ;;
        --link) link=$2 ;;
        --http-port) http_port=$2 ;;
        --status-port) status_port=$2 ;;
        --ports) ports=$2 ;;
    esac
    shift 2
done
cert_dir=${cert_dir:-/etc/letsencrypt/live/$domain}

[[ $domain =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]] || die "bad domain: $domain"
[[ $cert_dir =~ ^/[A-Za-z0-9._/-]+$ ]] || die "bad directory: $cert_dir"
[[ $link =~ ^[][0-9a-f.:]+:[0-9]+$ ]] || die "bad address: $link"
[[ $http_port =~ ^[0-9]+$ && $status_port =~ ^[0-9]+$ && $ports =~ ^[0-9]+-[0-9]+$ ]] || die "ports are numbers, --ports is FIRST-LAST"
[ "$(id -u)" = 0 ] || die "run it as root"
for tool in curl nginx openssl setpriv sha256sum ss systemctl; do
    command -v $tool >/dev/null || die "$tool is missing"
done
[ -f "$source" ] || die "no such file: $source"

for file in fullchain.pem privkey.pem; do
    [ -r "$cert_dir/$file" ] || die "$cert_dir/$file is missing. A wildcard certificate needs a DNS challenge: certbot certonly --cert-name $domain -d $domain -d '*.$domain'"
done
for name in "$domain" "any.$domain"; do
    openssl x509 -noout -checkhost "$name" -in "$cert_dir/fullchain.pem" | grep -q "does match" || die "the certificate in $cert_dir does not cover $name"
done
openssl x509 -noout -checkend 0 -in "$cert_dir/fullchain.pem" >/dev/null || die "the certificate in $cert_dir has expired"

nginx -t -q || die "nginx does not accept its present configuration, nothing changed"
config=$(nginx -T 2>/dev/null)
grep -Eq '^\s*include\s+/etc/nginx/sites-enabled/\*;' <<<"$config" || die "nginx does not include /etc/nginx/sites-enabled/*"
others=$(awk -v ours="$SITE_LINK" -v name="${domain//./[.]}" '
    /^# configuration file / { file = $4; sub(/:$/, "", file); next }
    { sub(/#.*/, "") }
    file != ours && $0 ~ "server_name[^;]*[.*]" name "[ \t;]" { print file }' <<<"$config" | sort -u | xargs)
[ -z "$others" ] || die "another nginx site already serves names under $domain: $others"
if grep -Eq '^\s*listen\s+[0-9]+(\.[0-9]+){3}:443\b' <<<"$config"; then
    echo "warning: a site listens on one address and port 443. nginx prefers it there, so tunnels will not answer on that address." >&2
fi
ipv6_edit=/@LISTEN_IPV6@/d
if grep -v '^\s*#' <<<"$config" | grep -Eq 'listen\s+\[::\]:443\b'; then
    ipv6_edit='s|@LISTEN_IPV6@|listen [::]:443 ssl;|'
fi

taken=$(ss -Hlntup | { grep -v '"surang"' || true; } | awk '{print $1, $5}' | while read -r kind address; do
    port=${address##*:}
    if { [ "$kind" = tcp ] && [[ " ${link##*:} $http_port $status_port " == *" $port "* ]]; } || { [ "$port" -ge "${ports%-*}" ] && [ "$port" -le "${ports#*-}" ]; }; then
        echo "$kind $address"
    fi
done)
[ -z "$taken" ] || die "in use by another program: $(tr '\n' ',' <<<"$taken")"

work=$(mktemp -d)
changed=()
made=()
reloading=
service_was=$(systemctl is-active surang || true)
finish() {
    code=$?
    trap - EXIT
    trap '' HUP INT PIPE TERM
    set +e
    if [ $code -ne 0 ] && [ -z "$dry" ] && [ $((${#changed[@]} + ${#made[@]})) -gt 0 ]; then
        echo "failed, putting everything back" >&2
        for ((i = ${#changed[@]} - 1; i >= 0; i--)); do
            rm -f "${changed[i]}" "${changed[i]}.surang-new"
            if [ -e "$work/old-$i" ] || [ -L "$work/old-$i" ]; then
                cp -a "$work/old-$i" "${changed[i]}"
            fi
        done
        for ((i = ${#made[@]} - 1; i >= 0; i--)); do
            rmdir "${made[i]}" || true
        done
        if [ "$service_was" = active ]; then
            systemctl daemon-reload
            systemctl restart surang
        else
            systemctl stop surang 2>/dev/null || true
            rm -f /etc/systemd/system/multi-user.target.wants/surang.service
            systemctl daemon-reload
            systemctl reset-failed surang 2>/dev/null || true
        fi
        if [ -n "$reloading" ]; then
            nginx -t -q && systemctl reload nginx
        fi
    fi
    rm -rf "$work"
    exit $code
}
trap finish EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 141' PIPE
trap 'exit 143' TERM

known() {
    [ -f $MANIFEST ] && grep -Fxq "$1" $MANIFEST
}

ours() {
    if [ -L "$1" ]; then
        known "link $1"
    else
        known "$(sha256sum <"$1" | cut -d' ' -f1) $1"
    fi
}

for target in $BINARY $UNIT $SITE $SITE_LINK $HOOK; do
    if { [ -e "$target" ] || [ -L "$target" ]; } && ! ours "$target"; then
        die "$target exists and is not what this script installed, nothing changed"
    fi
done

default_site() {
    awk -v ours="$SITE_LINK" '
        /^# configuration file / { file = $4; sub(/:$/, "", file); if (main == "") main = file; next }
        { sub(/#.*/, "") }
        file == main && /include[ \t].*sites-enabled/ { late = 1 }
        match($0, /(^|[ \t;{])listen[ \t][^;]*;/) {
            line = substr($0, RSTART, RLENGTH)
            sub(/^.*listen[ \t]+/, "", line)
            split(line, word, /[ \t;]+/)
            address = word[1]
            sub(/^(\*|0\.0\.0\.0):/, "", address)
            if (address != "443" && address != "[::]:443") next
            if (file == ours) mine[address] = 1
            else {
                other[address] = 1
                if (line ~ /[ \t]default(_server)?[ \t;]/) chosen[address] = 1
            }
            if (!(address in first) && !(file == main && late)) first[address] = file
        }
        END { for (address in mine) if (first[address] == ours && other[address] && !chosen[address]) print address }' <<<"$(nginx -T 2>/dev/null)"
}

render() {
    sed -e "s|@DOMAIN@|$domain|g" -e "s|@CERT_DIR@|$cert_dir|g" -e "s|@LINK@|$link|g" -e "s|@HTTP_PORT@|$http_port|g" \
        -e "s|@STATUS_PORT@|$status_port|g" -e "s|@PORTS@|$ports|g" -e "$ipv6_edit" "$HERE/$1" >"$work/$1"
}

record() {
    known "$1" || echo "$1" >>$MANIFEST
}

remember() {
    if [ -e "$1" ] || [ -L "$1" ]; then
        cp -a "$1" "$work/old-${#changed[@]}"
    fi
    changed+=("$1")
}

directory() {
    [ ! -d "$1" ] || return 0
    echo "create directory $1"
    [ -z "$dry" ] || return 0
    mkdir -m 0755 "$1"
    made+=("$1")
}

put() {
    local from=$1 to=$2 mode=$3
    replaced=
    if [ -e "$to" ] && cmp -s "$from" "$to"; then
        echo "keep $to"
        return 0
    fi
    replaced=1
    echo "$([ -e "$to" ] && echo replace || echo create) $to (mode $mode)"
    if [ -n "$dry" ]; then
        if [ "$to" != $BINARY ]; then
            diff -u "$([ -e "$to" ] && echo "$to" || echo /dev/null)" "$from" | tail -n +3 || true
        fi
        return 0
    fi
    remember "$to"
    record "$(sha256sum <"$from" | cut -d' ' -f1) $to"
    install -m "$mode" "$from" "$to.surang-new"
    mv -f "$to.surang-new" "$to"
}

render surang.service
render nginx.conf
render certbot-hook.sh

state_was=$([ -d $STATE ] && echo present || true)
directory $STATE
if [ -z "$dry" ]; then
    remember $MANIFEST
    touch $MANIFEST
    [ -n "$state_was" ] || record "directory $STATE"
fi
if [ ! -e $STATE/token ]; then
    echo "create $STATE/token (mode 600), a new random token"
    if [ -z "$dry" ]; then
        remember $STATE/token
        record "token $STATE/token"
        (umask 077 && openssl rand -hex 32 >$STATE/token)
    fi
else
    echo "keep $STATE/token"
fi

put "$source" $BINARY 0755
restart=$replaced
put "$work/surang.service" $UNIT 0644
restart=$restart$replaced
if [ -d /etc/letsencrypt ]; then
    for path in /etc/letsencrypt/renewal-hooks $(dirname $HOOK); do
        if [ ! -d "$path" ]; then
            directory "$path"
            [ -n "$dry" ] || record "directory $path"
        fi
    done
    put "$work/certbot-hook.sh" $HOOK 0755
else
    echo "skip $HOOK: this server has no /etc/letsencrypt"
fi

if [ "$service_was" != active ] || [ -n "$restart" ]; then
    echo "run systemctl daemon-reload, enable surang, $([ "$service_was" = active ] && echo "restart it: clients reconnect by themselves" || echo "start it")"
    if [ -z "$dry" ]; then
        systemctl daemon-reload
        systemctl enable -q surang
        systemctl restart surang
        for ((i = 0; i < 50; i++)); do
            curl -s -o /dev/null -m 1 "http://127.0.0.1:$status_port/" && break
            sleep 0.2
        done
        if ! curl -s -o /dev/null -m 2 "http://127.0.0.1:$status_port/" || ! systemctl is-active -q surang; then
            journalctl -u surang -n 20 --no-pager >&2
            die "the relay does not answer on 127.0.0.1:$status_port"
        fi
    fi
fi

if [ -z "$dry" ] && { ! cmp -s "$work/nginx.conf" $SITE || [ ! -L $SITE_LINK ]; }; then
    sed -i '/^reloaded /d' $MANIFEST
fi
put "$work/nginx.conf" $SITE 0644
reload=$replaced
known "reloaded $SITE_LINK" || reload=1
if [ ! -L $SITE_LINK ]; then
    reload=1
    echo "create link $SITE_LINK -> $SITE"
    if [ -z "$dry" ]; then
        remember $SITE_LINK
        record "link $SITE_LINK"
        ln -s $SITE $SITE_LINK
    fi
fi
if [ -n "$reload" ]; then
    echo "run nginx -t, then reload nginx"
    if [ -z "$dry" ]; then
        nginx -t -q || die "nginx refused the new site and was not reloaded"
        stolen=$(default_site)
        [ -z "$stolen" ] || die "surang would become the default site for port $stolen, in front of the sites that are there. nginx was not reloaded"
        reloading=1
        systemctl reload nginx
        record "reloaded $SITE_LINK"
    fi
fi

if [ -n "$dry" ]; then
    echo "dry run: nothing changed"
    exit 0
fi
for target in $BINARY $UNIT $SITE $HOOK; do
    [ -e "$target" ] || continue
    now="$(sha256sum <"$target" | cut -d' ' -f1) $target"
    awk -v path="$target" -v now="$now" '$2 != path || $0 == now' $MANIFEST >$MANIFEST.new
    mv $MANIFEST.new $MANIFEST
done
echo "done. Clients need the token in $STATE/token. Open these ports in the firewall yourself: tcp ${link##*:}, tcp and udp $ports."
