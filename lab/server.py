"""Rehearses the server: nginx with a live site, then surang installed, flooded, killed, renewed, upgraded and removed."""
import json
import os
import platform
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAG = f"surang-rehearsal-{os.getpid()}"
SERVER, HOME = f"{TAG}-server", f"{TAG}-home"
DOMAIN = "tunnel.example.com"
LINEAGE = f"/etc/letsencrypt/live/{DOMAIN}"
INSTALL = f"/deploy/install.sh --domain {DOMAIN} --ports 20000-20009 --http-port 8180 --binary"
results = []

PREPARE = r"""
set -eu
mkdir -p /lab /etc/letsencrypt/renewal-hooks/deploy /etc/letsencrypt/live/app.example.com LINEAGE
cd /lab
cat > openssl.cnf <<'C'
[req]
distinguished_name = dn
[dn]
[ca]
basicConstraints = critical, CA:TRUE
keyUsage = critical, keyCertSign
subjectKeyIdentifier = hash
[app]
basicConstraints = CA:FALSE
keyUsage = digitalSignature
extendedKeyUsage = serverAuth
subjectAltName = DNS:app.example.com
authorityKeyIdentifier = keyid
[tunnel]
basicConstraints = CA:FALSE
keyUsage = digitalSignature
extendedKeyUsage = serverAuth
subjectAltName = DNS:tunnel.example.com, DNS:*.tunnel.example.com
authorityKeyIdentifier = keyid
C
new="-newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -config openssl.cnf"
openssl req -x509 $new -extensions ca -subj /CN=rehearsal -days 9 -keyout ca.key -out ca.pem 2>/dev/null
issue() {
    openssl req -new $new -subj "/CN=$1" -keyout "$2/privkey.pem" -out /lab/csr 2>/dev/null
    openssl x509 -req -in /lab/csr -CA ca.pem -CAkey ca.key -set_serial "$3" -days 9 -extfile openssl.cnf -extensions "$1" -out "$2/fullchain.pem" 2>/dev/null
}
mkdir renewed
issue app /etc/letsencrypt/live/app.example.com 11
issue tunnel LINEAGE 21
issue tunnel /lab/renewed 22
cat > /etc/nginx/sites-available/app <<'C'
server {
    listen 443 ssl;
    listen [::]:443 ssl ipv6only=on;
    server_name app.example.com;
    ssl_certificate /etc/letsencrypt/live/app.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/app.example.com/privkey.pem;
    location / {
        proxy_pass http://127.0.0.1:3000;
        proxy_buffering off;
        proxy_read_timeout 1h;
    }
}
server {
    listen 80;
    server_name app.example.com;
    return 301 https://$host$request_uri;
}
C
rm -f /etc/nginx/sites-enabled/default
ln -s /etc/nginx/sites-available/app /etc/nginx/sites-enabled/app
systemctl reload nginx
systemd-run -q --unit live-app python3 /lab-src/visitor.py serve 3000 "live site"
systemd-run -q --unit live-app-on-8080 python3 -m http.server --bind 0.0.0.0 8080
""".replace("LINEAGE", LINEAGE)

SNAPSHOT = r"""
find /etc /usr/local /var/lib/systemd /root /opt -xdev \( -type f -o -type l -o -type d \) -not -path '/etc/mtab' -printf '%p %y %m %U %l ' \
     \( -type f -exec sha256sum {} \; -o -printf '\n' \) | sort
"""


def docker(*args, check=True, input=None, timeout=180):
    done = subprocess.run(["docker", *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, input=input, timeout=timeout)
    if check and done.returncode:
        raise RuntimeError(f"docker {' '.join(args)[:200]}\n{done.stdout[-3000:]}")
    return done


def server(command, check=True):
    return docker("exec", SERVER, "bash", "-c", command, check=check)


def home(command, check=True):
    return docker("exec", HOME, "bash", "-c", command, check=check)


def value(command):
    return server(command).stdout.strip()


def step(name, good, detail=""):
    results.append(bool(good))
    print(f"{'ok  ' if good else 'FAIL'} {name}{': ' + str(detail) if detail else ''}", flush=True)


def until(seconds, probe):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        got = probe()
        if got:
            return got
        time.sleep(0.3)
    return None


def watched():
    return json.loads(home("cat /tmp/watch.json").stdout)


def quiet(name):
    seen = watched()
    step(f"live site after {name}", not seen["failures"] and seen["stream"] == "open",
         f"{seen['requests']} requests, {len(seen['failures'])} failed, slowest {seen['slowest_ms']:.0f} ms, stream {seen['stream']}" + "".join(f"\n       {f}" for f in seen["failures"][:5]))


def tunnel_answers():
    done = home("python3 /lab-src/visitor.py check", check=False)
    try:
        got = json.loads(done.stdout.splitlines()[-1])
        return got if all(got[k] for k in ("get", "upgrade", "stream", "udp")) else None
    except (ValueError, IndexError):
        return None


def serial(host, port):
    return home(f"python3 /lab-src/visitor.py certificate {host} {port}", check=False).stdout.strip().splitlines()[-1]


def same(before, after):
    changes = sorted(set(before.splitlines()) ^ set(after.splitlines()))
    return not changes, "" if not changes else "\n       ".join([""] + changes[:10])


def start_containers(arch, binary):
    image = f"surang-lab:server-{arch}"
    docker("network", "create", TAG)
    mounts = ["-v", f"{ROOT}/deploy:/deploy:ro", "-v", f"{ROOT}/lab:/lab-src:ro", "-v", f"{binary}:/new/surang:ro"]
    aliases = [part for name in ("app.example.com", DOMAIN, f"demo.{DOMAIN}", f"nobody.{DOMAIN}") for part in ("--network-alias", name)]
    docker("run", "-d", "--name", SERVER, "--platform", f"linux/{arch}", "--network", TAG, *aliases, "--cpus", "2", "--memory", "3700m", "--cgroupns", "private",
           "--cap-add", "ALL", "--security-opt", "seccomp=unconfined", "--security-opt", "apparmor=unconfined", "--security-opt", "systempaths=unconfined",
           "--security-opt", "writable-cgroups=true", "--tmpfs", "/run", "--tmpfs", "/run/lock", "--tmpfs", "/tmp", *mounts, image)
    docker("run", "-d", "--init", "--name", HOME, "--platform", f"linux/{arch}", "--network", TAG, "--cpus", "4", "--memory", "1g", "--cap-add", "NET_ADMIN",
           "--tmpfs", "/tmp", *mounts, image, "sleep", "1800")


def refusals():
    before = value(SNAPSHOT)
    server("cp /new/surang /usr/local/bin/surang; echo x >> /usr/local/bin/surang")
    done = server(f"{INSTALL} /new/surang", check=False)
    kept = value("tail -c 2 /usr/local/bin/surang")
    step("a program it did not install is left alone", done.returncode == 1 and kept == "x", done.stdout.strip().splitlines()[-1])
    server("rm /usr/local/bin/surang")

    server("printf '#!/bin/sh\\necho broken program; exit 3\\n' > /tmp/broken")
    done = server(f"{INSTALL} /tmp/broken", check=False)
    good, changes = same(before, value(SNAPSHOT))
    step("a program that does not start is rolled back", done.returncode == 1 and good and value("systemctl is-active surang || true") == "inactive", changes)

    server("echo 'limit_conn_zone $binary_remote_addr zone=surang_total:9m;' > /etc/nginx/conf.d/clash.conf")
    workers = value("pgrep -P $(cat /run/nginx.pid) | sort | xargs")
    done = server(f"{INSTALL} /new/surang", check=False)
    server("rm /etc/nginx/conf.d/clash.conf")
    good, changes = same(before, value(SNAPSHOT))
    step("a site nginx refuses is rolled back without a reload", done.returncode == 1 and good and workers == value("pgrep -P $(cat /run/nginx.pid) | sort | xargs"),
         changes or done.stdout.strip().splitlines()[-1])

    server("mount -t tmpfs -o size=8k none /usr/local/bin")
    done = server(f"{INSTALL} /new/surang", check=False)
    left = value("ls -A /usr/local/bin")
    server("umount /usr/local/bin")
    good, changes = same(before, value(SNAPSHOT))
    step("a full disk is rolled back", done.returncode == 1 and good and not left, changes or left)

    done = server(f"{INSTALL} /new/surang".replace("--http-port 8180", ""), check=False)
    step("port 8080, used by a live app, is refused", done.returncode == 1 and "0.0.0.0:8080" in done.stdout, done.stdout.strip().splitlines()[-1])

    server(f"printf 'server {{\\n    listen 443 ssl;\\n    server_name *.{DOMAIN};\\n    ssl_certificate {LINEAGE}/fullchain.pem;\\n    ssl_certificate_key {LINEAGE}/privkey.pem;\\n}}\\n'"
           " > /etc/nginx/sites-available/same; ln -s ../sites-available/same /etc/nginx/sites-enabled/same")
    done = server(f"{INSTALL} /new/surang", check=False)
    server("rm /etc/nginx/sites-enabled/same /etc/nginx/sites-available/same")
    good, changes = same(before, value(SNAPSHOT))
    step("a linked site for the same domain is found", done.returncode == 1 and "sites-enabled/same" in done.stdout and good, changes or done.stdout.strip().splitlines()[-1])

    for name, rename, back in (("a later file name", "mv /etc/nginx/sites-enabled/app /etc/nginx/sites-enabled/zzz-app", "mv /etc/nginx/sites-enabled/zzz-app /etc/nginx/sites-enabled/app"),
                               ("nginx.conf after the include", "rm /etc/nginx/sites-enabled/app; sed -i.saved 's|include /etc/nginx/sites-enabled/\\*;|&\\ninclude /etc/nginx/sites-available/app;|' /etc/nginx/nginx.conf",
                                "mv /etc/nginx/nginx.conf.saved /etc/nginx/nginx.conf; ln -s /etc/nginx/sites-available/app /etc/nginx/sites-enabled/app")):
        server(rename + "; nginx -t -q")
        done = server(f"{INSTALL} /new/surang", check=False)
        server(back)
        good, changes = same(before, value(SNAPSHOT))
        step(f"surang does not become the default site: live site in {name}", done.returncode == 1 and "default site" in done.stdout and good and workers == value("pgrep -P $(cat /run/nginx.pid) | sort | xargs"),
             changes or done.stdout.strip().splitlines()[-2])

    server("systemd-run -q --unit squatter python3 -c 'import socket,time; s=socket.create_server((\"0.0.0.0\",20005)); time.sleep(99)'; sleep 0.5")
    done = server(f"{INSTALL} /new/surang", check=False)
    server("systemctl stop squatter")
    step("a tunnel port used by a live app is refused", done.returncode == 1 and "20005" in done.stdout, done.stdout.strip().splitlines()[-1])
    interruptions(before)


def interruptions(before):
    slow = '#!/bin/sh\\n[ "$*" != "reload nginx" ] || sleep 4\\nexec /usr/bin/systemctl "$@"\\n'
    server(f"mkdir /lab/slow; printf '{slow}' > /lab/slow/systemctl; chmod +x /lab/slow/systemctl")

    def cut(signal):
        start = f"import os, signal; [signal.signal(s, signal.SIG_DFL) for s in (1, 2, 13, 15)]; os.setsid(); os.execvp('bash', ['bash', '-c', 'exec {INSTALL} /new/surang'])"
        return server(f"PATH=/lab/slow:$PATH python3 -c \"{start}\" > /tmp/cut.txt 2>&1 & pid=$!; for n in $(seq 300); do grep -q 'then reload' /tmp/cut.txt && break; sleep 0.1; done; sleep 1.5; "
                      f"kill -{signal} -- -$pid; wait $pid; echo status $?; cat /tmp/cut.txt", check=False).stdout

    for signal in ("HUP", "INT", "TERM"):
        said = cut(signal)
        good, changes = same(before, value(SNAPSHOT))
        step(f"SIG{signal} during the nginx reload is rolled back", good and "status 0" not in said and "putting everything back" in said, changes or said.splitlines()[0])
    done = server(f"set -o pipefail; {INSTALL} /new/surang | head -5", check=False)
    good, changes = same(before, value(SNAPSHOT))
    step("an install whose output is cut off is rolled back", good and done.returncode != 0, changes or f"status {done.returncode}")
    cut("KILL")
    again = server(f"{INSTALL} /new/surang").stdout
    third = server(f"{INSTALL} /new/surang").stdout
    step("an install after a killed one checks and reloads nginx, once", "then reload nginx" in again and "then reload nginx" not in third, again.strip().splitlines()[-2])
    server("/deploy/uninstall.sh")
    good, changes = same(before, value(SNAPSHOT))
    step("and it can be removed", good, changes)


def limits():
    group = "/sys/fs/cgroup/system.slice/surang.service"
    got = value(f"cat {group}/cpu.max {group}/memory.max {group}/memory.swap.max {group}/pids.max | xargs")
    step("systemd applies the unit's limits", got == "50000 100000 268435456 0 16", got)
    pid = value("systemctl show surang -p MainPID --value")
    token = value(f"stat -c '%a %u' /run/surang/token; tr '\\0' ' ' < /proc/{pid}/cmdline")
    step("the relay reads its own copy of the token, mode 600", token.startswith("600 ") and "--token-file /run/surang/token " in token, token.splitlines()[0])
    owner = value(f"stat -c %u /proc/{pid}; grep CapEff /proc/{pid}/status | cut -f2; grep -c . /proc/{pid}/task/{pid}/children || true").split()
    step("the relay runs as its own user without capabilities", int(owner[0]) >= 61184 and int(owner[1], 16) == 0, f"uid {owner[0]}, {value('systemd-analyze security surang --no-pager | tail -1')}")


def flood(pid):
    addresses = home("hostname -i").stdout.split()[0]
    network = addresses.rsplit(".", 1)[0]
    extra = [f"{network}.{n}" for n in range(201, 209)]
    home("; ".join(f"ip addr add {a}/16 dev eth0" for a in extra))
    target = value("hostname -i").split()[0]
    usage = "grep usage_usec /sys/fs/cgroup/system.slice/surang.service/cpu.stat | cut -d' ' -f2"
    datagrams = "awk '/^Udp: [0-9]/ {print $2, $6}' /proc/net/snmp"
    udp_before = [int(n) for n in value(datagrams).split()]
    began, used = time.monotonic(), int(value(usage))
    seconds = 10
    running = [subprocess.Popen(["docker", "exec", HOME, "python3", "/lab-src/visitor.py", "flood", kind, target, str(seconds), ",".join(sources)], stdout=subprocess.PIPE, text=True)
               for kind, sources in (("http", extra), ("udp", extra[:2]), ("link", extra[:2]))]
    most = 0
    while any(p.poll() is None for p in running):
        most = max(most, int(value("ss -Htn state established '( sport = :443 or dport = :8180 )' | wc -l")))
    counts = [json.loads(p.communicate()[0]) for p in running]
    took = time.monotonic() - began
    alive = pid == value("systemctl show surang -p MainPID --value")
    step("the relay survived the flood", alive, "" if alive else value("journalctl -u surang -n 15 --no-pager; dmesg 2>/dev/null | grep -i oom | tail -3"))
    share = (int(value(usage)) - used) / 1e6 / took if alive else 1
    read, dropped = (int(after) - before for after, before in zip(value(datagrams).split(), udp_before))
    step("the flood reached the relay and nginx capped it", counts[0].get("200", 0) > 20 and counts[0].get("503", 0) > 20 and read > 10000,
         f"http {counts[0]}, udp {counts[1]['sent']} sent, {read} read by the relay, {dropped} dropped by the kernel, link {counts[2]}")
    peak = int(value("cat /sys/fs/cgroup/system.slice/surang.service/memory.peak 2>/dev/null || echo 0")) / 1e6
    step("the relay stays within half a core", share < 0.55, f"{share * 100:.0f}% of one core, {peak:.0f} MB at most, {most} nginx connections at most")
    errors = value("grep -c 'worker_connections are not enough' /var/log/nginx/error.log || true")
    lines = value("cat /var/log/nginx/*.log | grep -c tunnel || true")
    step("nginx kept free connections and a quiet log", errors == "0" and int(lines) == 0, f"{errors} times out of connections, {lines} log lines about tunnels")


def rehearse(arch, binary):
    start_containers(arch, binary)
    if not until(20, lambda: server("systemctl is-active nginx", check=False).stdout.strip() == "active"):
        raise RuntimeError("nginx did not start: " + docker("logs", SERVER).stdout)
    server(PREPARE)
    if arch == "amd64" and platform.machine() == "arm64":
        server("mkdir /etc/systemd/system/surang.service.d; printf '[Service]\\nProcSubset=all\\nMemoryDenyWriteExecute=no\\nSystemCallFilter=\\nSystemCallArchitectures=\\n' > /etc/systemd/system/surang.service.d/emulation.conf")
        print("note emulated x64: ProcSubset, MemoryDenyWriteExecute and the system call filters are off, the emulator needs them off", flush=True)
    home("mkdir -p /lab")
    docker("exec", "-i", HOME, "sh", "-c", "cat > /lab/ca.pem", input=value("cat /lab/ca.pem") + "\n")
    until(10, lambda: home("python3 /lab-src/visitor.py certificate app.example.com 443", check=False).returncode == 0)
    time.sleep(1)
    docker("exec", "-d", HOME, "python3", "/lab-src/visitor.py", "watch", "/tmp/watch.json")
    docker("exec", "-d", HOME, "python3", "/lab-src/visitor.py", "serve", "3000", "home")
    docker("exec", "-d", HOME, "python3", "/lab-src/visitor.py", "echo", "9000")
    until(5, lambda: home("test -s /tmp/watch.json", check=False).returncode == 0)
    master = value("cat /run/nginx.pid")
    before = value(SNAPSHOT)

    done = server(f"{INSTALL} /new/surang --dry-run")
    good, changes = same(before, value(SNAPSHOT))
    step("--dry-run changes nothing", good and "create /usr/local/bin/surang" in done.stdout, changes or f"{len(done.stdout.splitlines())} lines printed")
    refusals()
    quiet("refused and failed installs")

    server(f"{INSTALL} /new/surang")
    state = "systemctl show surang nginx -p MainPID -p NRestarts -p ExecReload"
    first = value(state)
    again = server(f"{INSTALL} /new/surang").stdout
    good, changes = same(first, value(state))
    did = re.findall(r"^(?:create|replace|run) .*", again, re.M)
    step("a second install changes, restarts and reloads nothing", good and not did, changes + " ".join(did))
    token = value("cat /etc/surang/token")
    docker("exec", "-i", HOME, "sh", "-c", "umask 077; cat > /tmp/token", input=token + "\n")
    docker("exec", "-i", HOME, "sh", "-c", "cat > /tmp/surang.toml", input=f'relay = "{DOMAIN}"\ntoken_file = "/tmp/token"\nca = "/lab/ca.pem"\n\n[tunnel.demo]\nhttp = 3000\n\n[tunnel.game]\nudp = 9000\nport = 20001\n')
    docker("exec", "-d", HOME, "sh", "-c", "exec /new/surang up /tmp/surang.toml > /tmp/client.log 2>&1")
    got = until(15, tunnel_answers)
    step("tunnels answer through nginx: http, upgrade, stream, udp", got, "" if got else home("cat /tmp/client.log; python3 /lab-src/visitor.py check 2>&1 | tail -3").stdout + value("journalctl -u surang -n 20 --no-pager"))
    if got:
        visitor = home("hostname -i").stdout.split()[0]
        headers = got["headers"]
        step("the service sees the visitor's address and https", (headers.get("x-forwarded-for"), headers.get("x-forwarded-proto"), headers.get("host")) == (visitor, "https", f"demo.{DOMAIN}"),
             f"{headers.get('x-forwarded-for')} {headers.get('x-forwarded-proto')} {headers.get('host')}")
    limits()
    quiet("the install")

    pid = value("systemctl show surang -p MainPID --value")
    server(f"cp /lab/renewed/* {LINEAGE}/; RENEWED_LINEAGE=/etc/letsencrypt/live/app.example.com /etc/letsencrypt/renewal-hooks/deploy/surang")
    ignored = serial(f"nobody.{DOMAIN}", 443)
    server(f"RENEWED_LINEAGE={LINEAGE} /etc/letsencrypt/renewal-hooks/deploy/surang")
    renewed = time.monotonic()
    step("the hook skips other certificates and gives nginx the new one", ignored == "15" and until(5, lambda: serial(f"nobody.{DOMAIN}", 443) == "16"), f"serial {ignored} before")
    flood(pid)
    step("tunnels answer after the flood", until(15, tunnel_answers))
    quiet("the flood")
    good = until(max(1, 75 - (time.monotonic() - renewed)), lambda: serial(DOMAIN, 7000) == "16")
    step("the relay serves the renewed certificate without a restart", good and pid == value("systemctl show surang -p MainPID --value"), f"after {time.monotonic() - renewed:.0f} s")

    server("systemctl kill -s KILL surang")
    began = time.monotonic()
    good = until(30, tunnel_answers)
    step("a killed relay is restarted and the tunnels return", good and serial(DOMAIN, 7000) == "16", f"after {time.monotonic() - began:.0f} s")
    quiet("the kill")

    server("cp /new/surang /tmp/next; echo >> /tmp/next")
    done = server(f"{INSTALL} /tmp/next")
    good = until(30, tunnel_answers)
    step("an upgrade replaces the program only", good and re.findall(r"^replace (\S+)", done.stdout, re.M) == ["/usr/local/bin/surang"])
    server("echo x >> /tmp/next; printf '#!/bin/sh\\nexit 3\\n' > /tmp/broken")
    installed = value(SNAPSHOT)
    done = server(f"{INSTALL} /tmp/broken", check=False)
    good, changes = same(installed, value(SNAPSHOT))
    step("a broken upgrade goes back to the running version", done.returncode == 1 and good and until(30, tunnel_answers), changes)
    quiet("the upgrades")

    server("echo '# mine' >> /etc/nginx/sites-available/zz-surang")
    done = server("/deploy/uninstall.sh", check=False)
    step("uninstall stops at a file someone edited", done.returncode == 1 and tunnel_answers(), done.stdout.strip().splitlines()[-1])
    server("sed -i '$d' /etc/nginx/sites-available/zz-surang; /deploy/uninstall.sh --dry-run; echo 'nonsense;' > /etc/nginx/conf.d/broken.conf")
    done = server("/deploy/uninstall.sh", check=False)
    served = serial(f"nobody.{DOMAIN}", 443)
    server("rm /etc/nginx/conf.d/broken.conf")
    step("uninstall stops when nginx refuses its configuration", done.returncode == 1 and served == "16", done.stdout.strip().splitlines()[-1])
    server("/deploy/uninstall.sh")
    step("a second uninstall makes nginx drop the site", until(5, lambda: "certificate is not valid for" in home(f"python3 /lab-src/visitor.py certificate nobody.{DOMAIN} 443", check=False).stdout))
    clean = "\n".join(line for line in value(SNAPSHOT).splitlines() if LINEAGE not in line)
    good, changes = same("\n".join(line for line in before.splitlines() if LINEAGE not in line), clean)
    left = value("pgrep -x surang; ls /run/surang 2>/dev/null; id surang 2>/dev/null; true")
    step("uninstall removes everything the install added and nothing else", good and not left, changes or left)
    step("nginx was never restarted", master == value("cat /run/nginx.pid"))
    quiet("the removal")


def main():
    arch, binary = sys.argv[1], os.path.abspath(sys.argv[2])
    if not os.path.isfile(binary):
        sys.exit(f"{binary} is missing, run: lab/run.sh build {arch}")
    began = time.monotonic()
    try:
        rehearse(arch, binary)
    except (RuntimeError, ValueError, IndexError, subprocess.TimeoutExpired) as problem:
        step("the rehearsal ran to its end", False, repr(problem))
        print(server("journalctl -u surang -n 40 --no-pager", check=False).stdout)
    finally:
        for name in (SERVER, HOME):
            docker("rm", "-f", "-v", name, check=False)
        docker("network", "rm", TAG, check=False)
    print(f"{sum(results)} of {len(results)} steps passed in {time.monotonic() - began:.0f} s")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
