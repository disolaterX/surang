#!/usr/bin/env python3
"""Compares surang, frp and hemo in Linux network namespaces. See --help."""
import argparse
import json
import os
import platform
import re
import statistics
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
VISITOR, RELAY, RELAY_HOME, HOME = "10.9.1.1", "10.9.1.2", "10.9.2.2", "10.9.2.1"
DOMAIN = "bench.test"
TOKEN = "bench-token-" + "0123456789abcdef" * 3
WORK = "/tmp/bench"
UDP_SIZE = 1200
STEADY_RATE = 5000
VERSIONS = {"direct": "no tunnel", "surang": "this checkout, TLS 1.3", "frp": "0.73.0, TLS on", "hemo": "0.2.0, no encryption"}


def options():
    parser = argparse.ArgumentParser(description="Compares surang with frp 0.73.0 and hemo 0.2.0. Needs Docker; everything runs in one container.")
    parser.add_argument("--quick", action="store_true", help="one short round, under a minute")
    parser.add_argument("--arch", choices=("arm64", "amd64"), default="arm64" if platform.machine() in ("arm64", "aarch64") else "amd64")
    parser.add_argument("--surang", metavar="FILE", help="Linux binary (default: dist/surang-linux-ARCH, left out when missing)")
    parser.add_argument("--only", metavar="NAMES", help="comma-separated, from: " + ", ".join(VERSIONS))
    parser.add_argument("--rounds", type=int, help="default 3, or 1 with --quick")
    parser.add_argument("--cpus", default="4")
    parser.add_argument("--out", default=os.path.join(ROOT, "dist"), help="directory for bench.md and bench.json (default: dist)")
    parser.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    return parser.parse_args()


def outside(args):
    image = f"surang-lab:bench-{args.arch}"
    subprocess.run(["docker", "build", "-q", "--platform", f"linux/{args.arch}", "-t", image, HERE], check=True, stdout=subprocess.DEVNULL)
    binary = os.path.abspath(args.surang or os.path.join(ROOT, "dist", f"surang-linux-{args.arch}"))
    if args.surang and not os.path.exists(binary):
        sys.exit(f"{args.surang} does not exist")
    command = ["docker", "run", "--rm", "--init", "--name", f"surang-bench-{os.getpid()}", "--platform", f"linux/{args.arch}", "--cpus", args.cpus, "--memory", "3g",
               "--cap-add", "NET_ADMIN", "--cap-add", "SYS_ADMIN", "--security-opt", "apparmor=unconfined", "--security-opt", "systempaths=unconfined",
               "--tmpfs", "/tmp", "-v", f"{HERE}:/bench:ro"]
    if os.path.exists(binary):
        command += ["-v", f"{binary}:/tools/surang:ro"]
    else:
        print(f"{os.path.relpath(binary)} is missing: comparing without surang", file=sys.stderr)
    command += [image, "python3", "-u", "/bench/run.py", "--inside", *(["--quick"] if args.quick else []),
                *(["--only", args.only] if args.only else []), *(["--rounds", str(args.rounds)] if args.rounds else [])]
    done = subprocess.run(command, stdout=subprocess.PIPE, text=True)
    if not done.stdout.strip():
        sys.exit(done.returncode or 1)
    result = json.loads(done.stdout)
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "bench.json"), "w") as f:
        json.dump(result, f, indent=1)
    with open(os.path.join(args.out, "bench.md"), "w") as f:
        f.write(result["markdown"])
    print(result["markdown"])
    sys.exit(done.returncode)


def sh(command):
    subprocess.run(command, shell=True, check=True, stdout=subprocess.DEVNULL)


def write(name, text):
    path = f"{WORK}/{name}"
    with open(path, "w") as f:
        f.write(text)
    os.chmod(path, 0o600)
    return path


def start(where, name, *command, env=None):
    with open(f"{WORK}/{name}.log", "a") as log:
        return subprocess.Popen(["ip", "netns", "exec", where, *command], stdout=log, stderr=log, env={**os.environ, **(env or {})})


def visitor(*command):
    return subprocess.Popen(["ip", "netns", "exec", "visitor", *command], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def network():
    for name in ("visitor", "relay", "home"):
        sh(f"ip netns add {name}; ip -n {name} link set lo up; ip netns exec {name} sysctl -qw net.ipv4.tcp_no_metrics_save=1 net.ipv4.tcp_max_tw_buckets=0 net.ipv4.ip_local_port_range='1024 65535'")
    sh("ip link add v0 netns visitor type veth peer name r0 netns relay; ip link add h0 netns home type veth peer name r1 netns relay")
    for where, link, address in (("visitor", "v0", VISITOR), ("relay", "r0", RELAY), ("home", "h0", HOME), ("relay", "r1", RELAY_HOME)):
        sh(f"ip -n {where} addr add {address}/24 dev {link}; ip -n {where} link set {link} up")
    sh(f"ip -n visitor route add default via {RELAY}; ip -n home route add default via {RELAY_HOME}; ip netns exec relay sysctl -qw net.ipv4.ip_forward=1")


def shape(delayed):
    for where, link, delay in (("visitor", "v0", 10), ("relay", "r0", 10), ("home", "h0", 20), ("relay", "r1", 20)):
        subprocess.run(["tc", "-n", where, "qdisc", "del", "dev", link, "root"], stderr=subprocess.DEVNULL)
        if delayed:
            sh(f"tc -n {where} qdisc add dev {link} root netem delay {delay}ms rate 1000mbit limit 100000")


def services():
    sh(f"head -c 1024 /dev/urandom > {WORK}/small; truncate -s 64G {WORK}/big")
    config = write("nginx.conf", f"""daemon off; worker_processes 1; pid {WORK}/nginx.pid; error_log {WORK}/nginx.err; user root;
events {{ worker_connections 4096; }}
http {{ access_log off; sendfile on; tcp_nopush on; keepalive_requests 100000000;
server {{ listen {HOME}:8000 backlog=4096; listen 127.0.0.1:8000 backlog=4096; root {WORK}; }} }}
""")
    write("frps.toml", f'bindPort = 7000\nvhostHTTPPort = 8000\nauth.token = "{TOKEN}"\n')
    write("frpc.toml", f"""serverAddr = "{RELAY_HOME}"
serverPort = 7000
auth.token = "{TOKEN}"
[[proxies]]
name = "web"
type = "http"
localPort = 8000
customDomains = ["a.{DOMAIN}"]
[[proxies]]
name = "udp"
type = "udp"
localPort = 9000
remotePort = 9000
""")
    write("token", TOKEN + "\n")
    write("surang.toml", f'relay = "{DOMAIN}:7000"\ntoken_file = "{WORK}/token"\n[tunnel.a]\nhttp = 8000\n[tunnel.udp]\nudp = 9000\nport = 9000\n')
    write("openssl.cnf", f"""[req]
distinguished_name = dn
[dn]
[ca]
basicConstraints = critical, CA:TRUE
keyUsage = critical, keyCertSign
subjectKeyIdentifier = hash
[leaf]
basicConstraints = CA:FALSE
keyUsage = digitalSignature
extendedKeyUsage = serverAuth
subjectAltName = DNS:{DOMAIN}, DNS:*.{DOMAIN}
authorityKeyIdentifier = keyid
""")
    key = "-newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -config openssl.cnf"
    sh(f"cd {WORK}; exec 2>/dev/null; openssl req -x509 {key} -extensions ca -subj /CN=bench-ca -days 2 -keyout ca.key -out ca.pem"
       f" && openssl req -new {key} -subj /CN={DOMAIN} -keyout relay.key -out relay.csr"
       f" && openssl x509 -req -in relay.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 2 -extfile openssl.cnf -extensions leaf -out relay.pem")
    with open("/etc/hosts", "a") as f:
        f.write(f"{RELAY_HOME} {DOMAIN}\n")
    return [start("home", "nginx", "nginx", "-c", config), start("home", "echo", "/tools/udpload", "echo", "127.0.0.1", "9000"),
            start("home", "echo", "/tools/udpload", "echo", HOME, "9000")]


def run_direct():
    return HOME, []


def run_surang():
    relay = start("relay", "surang-relay", "/tools/surang", "relay", "--domain", DOMAIN, "--token-file", f"{WORK}/token", "--link", "0.0.0.0:7000",
                  "--cert", f"{WORK}/relay.pem", "--key", f"{WORK}/relay.key", "--http", "0.0.0.0:8000", "--ports", "9000-9009")
    time.sleep(0.3)
    return RELAY, [relay, start("home", "surang-client", "/tools/surang", "up", f"{WORK}/surang.toml", env={"SURANG_CA": f"{WORK}/ca.pem"})]


def run_frp():
    relay = start("relay", "frps", "/tools/frps", "-c", f"{WORK}/frps.toml")
    time.sleep(0.3)
    return RELAY, [relay, start("home", "frpc", "/tools/frpc", "-c", f"{WORK}/frpc.toml")]


def run_hemo():
    env = {"HEMO_TOKEN": TOKEN}
    relay = start("relay", "hemo-relay", "/tools/hemo", "server", "--domain", DOMAIN, "--http", "0.0.0.0:8000", env=env)
    time.sleep(0.3)
    return RELAY, [relay, start("home", "hemo-client", "/tools/hemo", "http", "8000", "--server", RELAY_HOME, "--subdomain", "a", "--inspect-port", "0", env=env)]


TUNNELS = {"direct": run_direct, "surang": run_surang, "frp": run_frp, "hemo": run_hemo}
PROGRAMS = {"surang": ("surang",), "frp": ("frps", "frpc"), "hemo": ("hemo",)}


def cpu(process):
    with open(f"/proc/{process.pid}/stat") as f:
        fields = f.read().rsplit(")", 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")


def peak_memory(process):
    with open(f"/proc/{process.pid}/status") as f:
        return int(re.search(r"VmHWM:\s+(\d+)", f.read()).group(1)) / 1024


def wait_ready(place, udp, processes):
    end = time.monotonic() + 10
    while time.monotonic() < end:
        out, _ = visitor("curl", "-s", "-m", "1", "-o", "/dev/null", "-w", "%{http_code}", "-H", f"Host: a.{DOMAIN}", f"http://{place}:8000/small").communicate()
        if out == "200" and (not udp or udp_load(place, 0, 0.2, 1)["received"]):
            return
        for role, process in zip(("relay", "client"), processes):
            if process.poll() is not None:
                raise RuntimeError(f"the {role} exited with {process.returncode}")
        time.sleep(0.05)
    raise RuntimeError("the tunnel did not come up within 10 s")


def requests(place, connections, seconds, *extra):
    out, problem = visitor("/tools/oha", "--no-tui", "--output-format", "json", "-w", "-c", str(connections), "-z", f"{int(seconds * 1000)}ms",
                           "--host", f"a.{DOMAIN}", *extra, f"http://{place}:8000/small").communicate()
    if not out:
        raise RuntimeError(problem[:200])
    result = json.loads(out)
    if set(result["statusCodeDistribution"]) != {"200"} or result["errorDistribution"]:
        raise RuntimeError(f"{result['statusCodeDistribution']} {result['errorDistribution']}")
    return result["statusCodeDistribution"]["200"], result["summary"]["requestsPerSec"], result["latencyPercentiles"]["p50"] * 1000


def download(place, streams, seconds):
    running = [visitor("curl", "-s", "-m", str(seconds), "-o", "/dev/null", "-w", "%{http_code} %{size_download}", "-H", f"Host: a.{DOMAIN}", f"http://{place}:8000/big")
               for _ in range(streams)]
    total = 0
    for process in running:
        code, size = process.communicate()[0].split()
        if code != "200" or process.returncode != 28:
            raise RuntimeError(f"a download ended early with status {code}, curl {process.returncode}")
        total += int(size)
    return total / seconds / 1e6


def udp_load(place, rate, seconds, window=64):
    out, problem = visitor("/tools/udpload", "load", place, "9000", str(UDP_SIZE), str(window), str(rate), str(seconds)).communicate()
    if not out:
        raise RuntimeError(problem)
    return json.loads(out)


def measure(name, delayed, seconds, record):
    udp = name != "hemo"
    place, processes = TUNNELS[name]()
    try:
        wait_ready(place, udp, processes)
        when = "60 ms" if delayed else "no delay"
        steady = seconds * 2 if delayed else seconds

        def attempt(title, run):
            try:
                record(title, run())
            except (RuntimeError, ValueError) as problem:
                record(title, None, str(problem))

        def loaded():
            before = [cpu(p) for p in processes]
            count, rate, _ = requests(place, 64, seconds)
            for role, process, start_cpu in zip(("relay", "client"), processes, before):
                record(f"CPU per request, {role}, µs", (cpu(process) - start_cpu) / count * 1e6)
            return rate

        def lost():
            result = udp_load(place, STEADY_RATE, steady)
            return 100 * result["lost"] / result["sent"]
        attempt(f"median latency, {when}, ms", lambda: requests(place, 1, seconds)[2])
        if not delayed:
            attempt("requests/s, 1 connection", lambda: requests(place, 1, seconds)[1])
            attempt("requests/s, 64 connections", loaded)
            attempt("requests/s, new connections", lambda: requests(place, 64, seconds, "--disable-keepalive")[1])
        attempt(f"1 download, {when}, MB/s", lambda: download(place, 1, steady))
        attempt(f"8 downloads, {when}, MB/s", lambda: download(place, 8, steady))
        if udp:
            if not delayed:
                attempt("UDP echo, packets/s", lambda: udp_load(place, 0, seconds)["received"] / seconds)
            attempt(f"UDP lost at {STEADY_RATE}/s, {when}, %", lost)
        for role, process in zip(("relay", "client"), processes):
            if process.poll() is not None:
                record(f"peak memory, {role}, MB", None, f"the {role} exited with {process.returncode}")
            else:
                record(f"peak memory, {role}, MB", peak_memory(process))
    finally:
        for process in processes:
            process.kill()
            process.wait()


ROWS = ["requests/s, 1 connection", "requests/s, 64 connections", "requests/s, new connections", "added latency, no delay, ms", "added latency, 60 ms, ms",
        "1 download, no delay, MB/s", "8 downloads, no delay, MB/s", "1 download, 60 ms, MB/s", "8 downloads, 60 ms, MB/s", "UDP echo, packets/s",
        f"UDP lost at {STEADY_RATE}/s, no delay, %", f"UDP lost at {STEADY_RATE}/s, 60 ms, %", "peak memory, relay, MB", "peak memory, client, MB",
        "CPU per request, relay, µs", "CPU per request, client, µs", "program size, MB"]


def shown(value):
    if value is None:
        return "–"
    return f"{value:,.0f}" if value >= 100 else f"{value:.1f}" if value >= 10 else f"{value:.2f}"


def inside(args):
    began = time.monotonic()
    rounds = args.rounds or (1 if args.quick else 3)
    seconds = 0.7 if args.quick else 1.5
    names = args.only.split(",") if args.only else list(TUNNELS)
    if set(names) - set(TUNNELS):
        sys.exit(f"--only takes {', '.join(TUNNELS)}")
    names = [n for n in names if n == "direct" or os.path.exists(f"/tools/{PROGRAMS[n][0]}")]
    os.makedirs(WORK)
    network()
    running = services()
    runs, failures = {}, []
    try:
        for turn in range(rounds):
            for delayed in (False, True):
                shape(delayed)
                for name in names if turn % 2 == 0 else names[::-1]:
                    print(f"round {turn + 1} of {rounds}, {'60 ms' if delayed else 'no delay'}: {name}", file=sys.stderr)

                    def record(title, value, problem=None):
                        if problem:
                            failures.append(f"{name}, {title}: {problem}")
                            print(f"FAILED {failures[-1]}", file=sys.stderr)
                        else:
                            runs.setdefault(title, {}).setdefault(name, []).append(value)
                    try:
                        measure(name, delayed, seconds, record)
                    except RuntimeError as problem:
                        record("start", None, str(problem))
    finally:
        for process in running:
            process.kill()
    for name in failures and {f.split(",")[0] for f in failures}:
        for log in sorted(os.listdir(WORK)):
            if log.endswith(".log") and log.startswith(name):
                with open(f"{WORK}/{log}", errors="replace") as f:
                    print(f"--- {log}\n" + "".join(f.readlines()[-15:]), file=sys.stderr)
    middle = {title: {name: (max if title.startswith("peak") else statistics.median)(values) for name, values in sides.items()} for title, sides in runs.items()}
    for when in ("no delay", "60 ms"):
        sides = middle.pop(f"median latency, {when}, ms", {})
        if "direct" in sides:
            middle[f"added latency, {when}, ms"] = {n: max(0.0, v - sides["direct"]) for n, v in sides.items() if n != "direct"}
    middle["program size, MB"] = {n: sum(os.path.getsize(f"/tools/{p}") for p in PROGRAMS[n]) / 1e6 for n in names if n != "direct"}
    lines = [f"| | {' | '.join(names)} |", "| --- |" + " ---: |" * len(names), f"| version | {' | '.join(VERSIONS[n] for n in names)} |"]
    lines += [f"| {title} | {' | '.join(shown(middle[title].get(n)) for n in names)} |" for title in ROWS if title in middle]
    took = time.monotonic() - began
    lines += ["", f"Median of {rounds} round{'s' if rounds > 1 else ''} of {seconds} s per test ({seconds * 2} s for downloads and UDP loss at 60 ms, slow start included), order alternated, memory is the highest seen, {platform.machine()}, Linux {platform.release()}, "
              f"{len(os.sched_getaffinity(0))} cores visible. Requests fetch 1 KB. UDP packets are {UDP_SIZE} bytes, 64 in flight. Took {took:.0f} s."]
    lines += [f"FAILED: {f}" for f in failures]
    print(json.dumps({"rounds": rounds, "seconds": seconds, "machine": platform.machine(), "took": took, "median": middle, "runs": runs, "failures": failures,
                      "markdown": "\n".join(lines) + "\n"}))
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    arguments = options()
    inside(arguments) if arguments.inside else outside(arguments)
