#!/usr/bin/env python3
"""Runs the real surang program and checks it from the outside. See --help."""
import argparse
import concurrent.futures
import contextlib
import fnmatch
import hashlib
import http.client
import http.server
import json
import os
import random
import re
import resource
import shutil
import signal
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time

DOMAIN = "tunnel.test"
TOKEN = "smoke-" + "5f3a9c1e7b2d4680" * 3
PORTS_PER_CHECK = 48
RELOAD_WAIT = 75
HEAD_WAIT = 40
MB = 1_000_000
CHECKS = {}


class Failed(Exception):
    pass


def check(name, limit=30):
    def register(run):
        CHECKS[name] = (run, limit)
        return run
    return register


def expect(condition, message):
    if not condition:
        raise Failed(message)


def until(seconds, what, probe):
    end = time.monotonic() + seconds
    last = None
    while True:
        try:
            got = probe()
            if got:
                return got
            last = got
        except (OSError, http.client.HTTPException) as problem:
            last = repr(problem)
        if time.monotonic() > end:
            raise Failed(f"{what}: not within {seconds} s (last: {last})")
        time.sleep(0.05)


def pattern(size, seed=0):
    block = hashlib.sha256(b"%d" % seed).digest() * 2048
    return (block * (size // len(block) + 1))[:size]


def median(values):
    return sorted(values)[len(values) // 2]


class Program:
    def __init__(self, world, label, args, env=None, cwd=None):
        self.label = label
        self.args = args
        self.path = os.path.join(world.dir, f"{len(world.programs)}-{label}.log")
        self.expected = True
        self.output = open(self.path, "wb")
        clean = {k: v for k, v in os.environ.items() if not k.startswith("SURANG_")}
        self.process = subprocess.Popen(
            [world.binary, *args], stdin=subprocess.DEVNULL, stdout=self.output, stderr=subprocess.STDOUT,
            env={**clean, "HOME": world.dir, **(env or {})}, cwd=cwd or world.dir)
        world.programs.append(self)

    def log(self):
        with open(self.path, errors="replace") as f:
            return f.read()

    def lines(self):
        return [line for line in self.log().splitlines() if " -> " in line]

    def wait_line(self, text, count=1, seconds=10):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self.log().count(text) >= count:
                return self
            if self.process.poll() is not None:
                raise Failed(f"{self.label} exited with {self.process.returncode} before it printed {text!r}")
            time.sleep(0.02)
        raise Failed(f"{self.label} did not print {text!r} within {seconds} s")

    def port(self, index=0):
        found = re.search(r":(\d+)\s+-> ", self.lines()[index])
        expect(found, f"no public port in {self.lines()[index]!r}")
        return int(found.group(1))

    def exit_code(self, seconds=10):
        self.expected = False
        try:
            return self.process.wait(seconds)
        except subprocess.TimeoutExpired:
            raise Failed(f"{self.label} is still running after {seconds} s")

    def kill(self, how=signal.SIGKILL):
        self.expected = False
        if self.process.poll() is None:
            self.process.send_signal(how)
        return self.process.wait(10)

    def memory(self):
        return int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(self.process.pid)])) / 1024


class World:
    def __init__(self, binary, shared, directory, first_port):
        self.binary = binary
        self.shared = shared
        self.dir = directory
        self.programs = []
        self.next_port = first_port
        self.last_port = first_port + PORTS_PER_CHECK
        self.token_file = self.file("token", TOKEN + "\n")

    def file(self, name, text):
        path = os.path.join(self.dir, name)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, 0o600)
        return path

    def ports(self, count=1):
        while self.next_port + count <= self.last_port:
            first = self.next_port
            self.next_port += count
            if all(free(first + i) for i in range(count)):
                return first
        raise Failed("no free port left for this check")

    def cert(self, name="good"):
        return os.path.join(self.shared, f"{name}.pem"), os.path.join(self.shared, f"{name}.key")

    def ca(self, name="ca"):
        return os.path.join(self.shared, f"{name}.pem")

    def relay(self, *extra, cert=None, https=False, ports=8):
        cert, key = cert or self.cert()
        self.link, self.http, self.status = self.ports(), self.ports(), self.ports()
        self.first = self.ports(ports)
        self.last = self.first + ports - 1
        args = ["relay", "--domain", DOMAIN, "--token-file", self.token_file, "--link", f"127.0.0.1:{self.link}",
                "--cert", cert, "--key", key, "--http", f"127.0.0.1:{self.http}",
                "--ports", f"{self.first}-{self.last}", "--status", f"127.0.0.1:{self.status}"]
        if https:
            self.https = self.ports()
            args += ["--https", f"127.0.0.1:{self.https}"]
        elif "--behind-proxy" not in extra:
            args += ["--https", f"127.0.0.1:{self.ports()}"]
        self.relay_args = [*args, *extra]
        return self.start_relay()

    def start_relay(self):
        self.server = Program(self, "relay", self.relay_args).wait_line("relay ready")
        return self.server

    def launch(self, *args, relay=None, ca=None, token=TOKEN):
        env = {"SURANG_TOKEN": token} if token else {}
        return Program(self, args[0], [*map(str, args), "--relay", relay or f"127.0.0.1:{self.link}",
                                       "--ca", ca or self.ca()], env)

    def client(self, *args, **options):
        return self.launch(*args, **options).wait_line(" -> ")

    def get(self, path="/hello", name="demo", port=None, **options):
        return request(port or self.http, f"{name}.{DOMAIN}", path, **options)

    def finish(self):
        problems = [f"{p.label} exited by itself with {p.process.returncode}" for p in self.programs
                    if p.expected and p.process.poll() is not None]
        for program in self.programs:
            if program.process.poll() is None:
                program.process.kill()
                program.process.wait()
            program.output.close()
        problems += [f"{p.label} printed the token" for p in self.programs if TOKEN in p.log()]
        return problems


def free(port):
    for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
        for address in ("127.0.0.1", "0.0.0.0"):
            with socket.socket(socket.AF_INET, kind) as s:
                try:
                    s.bind((address, port))
                except OSError:
                    return False
    return True


def request(port, host, path="/hello", method="GET", body=None, headers=None, timeout=10, context=None, chunked=False):
    if context:
        connection = http.client.HTTPSConnection("127.0.0.1", port, timeout=timeout, context=context)
        plain = socket.create_connection(("127.0.0.1", port), timeout)
        connection.sock = context.wrap_socket(plain, server_hostname=host)
    else:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    with contextlib.closing(connection):
        connection.request(method, path, body, {"Host": host, **(headers or {})}, encode_chunked=chunked)
        answer = connection.getresponse()
        return answer.status, answer.headers, answer.read()


def dial(port, timeout=10):
    return socket.create_connection(("127.0.0.1", port), timeout)


def read_all(s, size=None):
    parts, got = [], 0
    while size is None or got < size:
        data = s.recv(65536 if size is None else min(65536, size - got))
        if not data:
            break
        parts.append(data)
        got += len(data)
    return b"".join(parts)


def read_head(s):
    data = b""
    while b"\r\n\r\n" not in data:
        more = s.recv(1)
        if not more:
            break
        data += more
    return data


def closed(s, seconds):
    s.settimeout(seconds)
    try:
        while s.recv(65536):
            pass
        return True
    except ConnectionError:
        return True
    except socket.timeout:
        return False


class Origin(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def body(self):
        if self.headers.get("Transfer-Encoding", "").lower() != "chunked":
            return self.rfile.read(int(self.headers.get("Content-Length") or 0))
        parts = []
        while True:
            size = int(self.rfile.readline().split(b";")[0], 16)
            parts.append(self.rfile.read(size))
            self.rfile.readline()
            if size == 0:
                return b"".join(parts)

    def answer(self, body, status=200, **headers):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def chunk(self, data):
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
        self.wfile.flush()

    def do_GET(self):
        body = self.body()
        _, route, *rest = self.path.split("/")
        self.server.seen.append((self.command, self.path))
        if route == "hello":
            self.answer(b"hello from " + self.server.label.encode(), X_Origin=self.server.label)
        elif route == "id":
            self.answer(rest[0].encode() + b":" + body)
        elif route == "sized":
            self.answer(pattern(int(rest[0])))
        elif route == "headers":
            self.answer(json.dumps([[k.lower(), v] for k, v in self.headers.items()]).encode())
        elif route == "empty":
            self.send_response(int(rest[0]))
            self.end_headers()
        elif route == "digest":
            self.answer(json.dumps([len(body), hashlib.sha256(body).hexdigest()]).encode())
        elif route == "chunked":
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            data = pattern(int(rest[0]))
            for at in range(0, len(data), 50_000):
                self.chunk(data[at:at + 50_000])
            self.chunk(b"")
        elif route == "events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for n in range(5):
                self.chunk(b"data: %d\n\n" % n)
                if not self.server.gate.acquire(timeout=5):
                    self.close_connection = True
                    return
            self.chunk(b"")
        elif route == "upgrade":
            self.send_response(101)
            self.send_header("Upgrade", self.headers.get("Upgrade", ""))
            self.send_header("Connection", "Upgrade")
            self.end_headers()
            self.wfile.write(b"welcome")
            self.close_connection = True
            while True:
                data = self.rfile.read1(65536)
                if not data:
                    return
                self.wfile.write(data.upper())
        elif route == "endless":
            self.send_response(200)
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            block = pattern(65536)
            with contextlib.suppress(OSError):
                while True:
                    self.wfile.write(block)
        else:
            self.answer(b"no such page", 404)

    do_HEAD = do_POST = do_PUT = do_DELETE = do_GET


class Server(http.server.ThreadingHTTPServer):
    request_queue_size = 512
    daemon_threads = True

    def handle_error(self, *args):
        pass


def origin(label="origin", port=0):
    server = Server(("127.0.0.1", port), Origin)
    server.label, server.gate, server.seen = label, threading.Semaphore(0), []
    server.port = server.server_address[1]
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    return server


def stop_origin(server):
    server.shutdown()
    server.server_close()


def tcp_service(handle):
    listener = socket.create_server(("127.0.0.1", 0), backlog=1024)

    def serve(s):
        with s, contextlib.suppress(OSError):
            handle(s)

    def accept():
        while True:
            s, _ = listener.accept()
            threading.Thread(target=serve, args=(s,), daemon=True).start()
    threading.Thread(target=accept, daemon=True).start()
    return listener.getsockname()[1]


def tcp_echo(s):
    while True:
        data = s.recv(65536)
        if not data:
            return
        s.sendall(data)


def tcp_echo_at_end(s):
    s.sendall(b"got " + read_all(s))


def udp_socket():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    for option in (socket.SO_SNDBUF, socket.SO_RCVBUF):
        s.setsockopt(socket.SOL_SOCKET, option, 1 << 20)
    return s


def udp_echo():
    s = udp_socket()
    s.bind(("127.0.0.1", 0))

    def serve():
        while True:
            data, peer = s.recvfrom(65536)
            s.sendto(data, peer)
    threading.Thread(target=serve, daemon=True).start()
    return s.getsockname()[1]


def udp_ask(s, port, data, tries=5, wait=1.0):
    s.settimeout(wait)
    for _ in range(tries):
        s.sendto(data, ("127.0.0.1", port))
        with contextlib.suppress(socket.timeout):
            return s.recvfrom(65536)[0]
    raise Failed(f"no answer to a {len(data)}-byte datagram after {tries} tries")


def latencies(ask, seconds):
    taken = []
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        began = time.monotonic()
        status, _, _ = ask()
        expect(status == 200, f"answer {status} while under load")
        taken.append(time.monotonic() - began)
        time.sleep(0.01)
    return taken


def usable(taken, what):
    slow = sorted(taken)[int(len(taken) * 0.95)]
    expect(slow < 0.5, f"{what}: 95% of requests should finish in 0.5 s, took {slow:.2f} s")
    return f"{len(taken)} requests, median {median(taken) * 1000:.0f} ms, p95 {slow * 1000:.0f} ms"


def demo(w, *extra, relay=(), **options):
    w.relay(*relay, **options)
    w.origin = origin()
    return w.client("http", w.origin.port, "demo", *extra)


@check("http-get")
def http_get(w):
    client = demo(w)
    expect(client.lines()[0].startswith(("http://demo." + DOMAIN, "https://demo." + DOMAIN)), f"printed {client.lines()[0]!r}")
    status, headers, body = w.get("/hello")
    expect((status, body, headers["X-Origin"]) == (200, b"hello from origin", "origin"), f"{status} {body!r}")
    status, _, body = w.get("/nothing")
    expect((status, body) == (404, b"no such page"), f"the service's own 404 became {status} {body!r}")
    status, _, _ = w.get("/hello", name="nobody")
    expect(status == 404, f"an unknown name got {status}, expected 404")
    return client.lines()[0]


@check("http-head")
def http_head(w):
    demo(w)
    with contextlib.closing(http.client.HTTPConnection("127.0.0.1", w.http, timeout=5)) as c:
        for path, size in (("/sized/123456", "123456"), ("/hello", "17")):
            c.request("HEAD", path, headers={"Host": f"demo.{DOMAIN}"})
            answer = c.getresponse()
            expect((answer.status, answer.headers["Content-Length"], answer.read()) == (200, size, b""), f"HEAD {path}: {answer.status} {answer.headers}")
    return "lengths kept, no body, connection reused"


@check("http-headers")
def http_headers(w):
    client = demo(w)
    host = f"demo.{DOMAIN}"
    spoof = {"X-Forwarded-For": "203.0.113.9", "X-Forwarded-Proto": "gopher", "X-Forwarded-Host": "evil.test", "X-Mine": "kept"}

    def seen():
        result = {}
        for name, value in json.loads(w.get("/headers", headers=spoof)[2]):
            result.setdefault(name, []).append(value)
        return result
    got = seen()
    expect(got["host"] == [host], f"Host became {got['host']}")
    expect(got["x-mine"] == ["kept"], "a visitor's own header was lost")
    expect(got["x-forwarded-for"] == ["127.0.0.1"], f"X-Forwarded-For is {got['x-forwarded-for']}")
    expect(got["x-forwarded-proto"] == ["http"], f"X-Forwarded-Proto is {got['x-forwarded-proto']}")
    expect(got["x-forwarded-host"] == [host], f"X-Forwarded-Host is {got['x-forwarded-host']}")
    client.kill(signal.SIGINT)
    for value, want in (("shop.internal", "shop.internal"), ("rewrite", f"localhost:{w.origin.port}")):
        other = w.client("http", w.origin.port, "demo", "--host", value)
        expect(seen()["host"] == [want], f"--host {value} gave {seen()['host']}, expected {want}")
        other.kill(signal.SIGINT)
    return "forwarded headers set by the relay, spoofed ones dropped, --host works"


@check("http-bodies")
def http_bodies(w):
    demo(w)
    data = pattern(5 * MB)
    digest = [len(data), hashlib.sha256(data).hexdigest()]
    for path in ("/sized/", "/chunked/"):
        status, headers, body = w.get(path + str(len(data)), timeout=20)
        expect(status == 200 and body == data, f"GET {path}: {status}, {len(body)} bytes, equal {body == data}")
    parts = [data[at:at + 70_001] for at in range(0, len(data), 70_001)]
    for name, options in (("sized", {"body": data}), ("chunked", {"body": iter(parts), "chunked": True, "headers": {"Transfer-Encoding": "chunked"}})):
        status, _, body = w.get("/digest", method="POST", timeout=20, **options)
        expect(status == 200 and json.loads(body) == digest, f"POST {name}: {status} {body[:100]!r}")
    return "5 MB sized and chunked, both ways"


@check("http-events")
def http_events(w):
    demo(w)
    with contextlib.closing(http.client.HTTPConnection("127.0.0.1", w.http, timeout=3)) as c:
        c.request("GET", "/events", headers={"Host": f"demo.{DOMAIN}"})
        answer = c.getresponse()
        for n in range(5):
            got = answer.readline() + answer.readline()
            expect(got == b"data: %d\n\n" % n, f"event {n} was {got!r}")
            w.origin.gate.release()
        expect(answer.read() == b"", "bytes after the last event")
    return "each event arrived before the next was sent"


@check("http-upgrade")
def http_upgrade(w):
    demo(w)
    with dial(w.http, 5) as s:
        s.sendall(f"GET /upgrade HTTP/1.1\r\nHost: demo.{DOMAIN}\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n".encode())
        head = read_head(s)
        expect(head.startswith(b"HTTP/1.1 101") and b"upgrade: websocket" in head.lower(), f"answer {head!r}")
        expect(read_all(s, 7) == b"welcome", "the first bytes after the upgrade were lost")
        for n in range(20):
            s.sendall(b"message %d" % n)
            want = b"MESSAGE %d" % n
            got = read_all(s, len(want))
            expect(got == want, f"message {n} came back as {got!r}")
        big = pattern(300_000, 3).hex().encode()
        threading.Thread(target=s.sendall, args=(big,), daemon=True).start()
        expect(read_all(s, len(big)) == big.upper(), "600 KB through the upgraded connection was damaged")
    expect(w.get()[0] == 200, "the tunnel broke after the upgrade closed")
    return "20 messages and 600 KB echoed"


@check("http-keepalive")
def http_keepalive(w):
    demo(w)
    with contextlib.closing(http.client.HTTPConnection("127.0.0.1", w.http, timeout=5)) as c:
        c.connect()
        first = c.sock
        steps = [("GET", "/id/1", None, 200, b"1:"), ("POST", "/id/2", b"x" * 9000, 200, b"2:" + b"x" * 9000), ("HEAD", "/hello", None, 200, b""),
                 ("GET", "/empty/204", None, 204, b""), ("GET", "/empty/304", None, 304, b""), ("GET", "/chunked/70000", None, 200, pattern(70000)),
                 ("GET", "/nothing", None, 404, b"no such page")]
        for n in range(70):
            method, path, body, status, want = steps[n % len(steps)]
            c.request(method, path, body, {"Host": f"demo.{DOMAIN}"})
            answer = c.getresponse()
            got = answer.read()
            expect(answer.status == status and got == want, f"request {n} {method} {path}: {answer.status}, {len(got)} bytes")
            expect(c.sock is first, f"the relay closed the connection after request {n} {method} {path}")
    with dial(w.http, 5) as s:
        s.sendall(b"".join(b"GET /id/%d HTTP/1.1\r\nHost: demo.%s\r\n\r\n" % (n, DOMAIN.encode()) for n in range(10)))
        for n in range(10):
            head = read_head(s)
            size = int(re.search(rb"content-length: (\d+)", head.lower()).group(1))
            expect(read_all(s, size) == b"%d:" % n, f"pipelined request {n} got another answer")
    return "70 requests on one connection, 10 more sent at once"


@check("http-crowd")
def http_crowd(w):
    demo(w)
    local = threading.local()

    def ask(n):
        body = b"visitor-%d" % n
        if not hasattr(local, "c"):
            local.c = http.client.HTTPConnection("127.0.0.1", w.http, timeout=20)
        local.c.request("POST", f"/id/{n}", body, {"Host": f"demo.{DOMAIN}"})
        answer = local.c.getresponse()
        got = answer.read()
        return answer.status == 200 and got == b"%d:%s" % (n, body) or (n, answer.status, got[:80])
    began = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(32) as pool:
        wrong = [r for r in pool.map(ask, range(2000)) if r is not True]
    expect(not wrong, f"{len(wrong)} of 2000 wrong, first {wrong[:2]}")
    return f"2000 own answers, {2000 / (time.monotonic() - began):.0f}/s"


@check("https")
def https(w):
    demo(w, https=True)
    context = ssl.create_default_context(cafile=w.ca())
    status, _, body = w.get(port=w.https, context=context)
    expect((status, body) == (200, b"hello from origin"), f"{status} {body!r}")
    status, _, body = w.get("/sized/5000000", port=w.https, context=context, timeout=20)
    expect(body == pattern(5 * MB), "5 MB over HTTPS was damaged")
    seen = dict(json.loads(w.get("/headers", port=w.https, context=context)[2]))
    expect(seen["x-forwarded-proto"] == "https", f"X-Forwarded-Proto is {seen['x-forwarded-proto']}")
    with dial(w.https, 5) as s:
        s.sendall(b"GET / HTTP/1.1\r\nHost: demo.tunnel.test\r\n\r\n")
        read_all(s)
    expect(w.get(port=w.https, context=context)[0] == 200, "plain HTTP on the HTTPS port broke it")
    return "verified against the authority, 5 MB intact"


@check("http-behind-proxy")
def http_behind_proxy(w):
    demo(w, "--allow", "203.0.113.0/24", relay=("--behind-proxy",))
    forwarded = {"X-Forwarded-For": "203.0.113.9", "X-Forwarded-Proto": "https", "X-Forwarded-Host": f"demo.{DOMAIN}"}
    status, _, body = w.get("/headers", headers=forwarded)
    expect(status == 200, f"a proxied visitor on the allow list got {status}")
    seen = dict(json.loads(body))
    expect(seen["x-forwarded-for"].split(",")[0].strip() == "203.0.113.9", f"X-Forwarded-For is {seen['x-forwarded-for']}")
    expect(seen["x-forwarded-proto"] == "https", f"X-Forwarded-Proto is {seen['x-forwarded-proto']}")
    status, _, _ = w.get("/headers", headers={**forwarded, "X-Forwarded-For": "198.51.100.7"})
    expect(status == 403, f"a proxied visitor off the allow list got {status}, expected 403")
    for chain, want in (("198.51.100.7, 203.0.113.9", 200), ("203.0.113.9, 198.51.100.7", 403)):
        status, _, _ = w.get("/headers", headers={**forwarded, "X-Forwarded-For": chain})
        expect(status == want, f"X-Forwarded-For {chain} got {status}, expected {want}: only the last address comes from the proxy")
    return "the address the proxy added decides, not one a visitor made up"


@check("http-bad-requests")
def http_bad_requests(w):
    demo(w)
    host = b"Host: demo.tunnel.test\r\n"
    cases = {
        "both lengths": b"POST /digest HTTP/1.1\r\n" + host + b"Content-Length: 4\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\nGET /smuggled HTTP/1.1\r\n" + host + b"\r\n",
        "two lengths": b"POST /digest HTTP/1.1\r\n" + host + b"Content-Length: 4\r\nContent-Length: 40\r\n\r\nabcd",
        "bad chunk": b"POST /digest HTTP/1.1\r\n" + host + b"Transfer-Encoding: chunked\r\n\r\nzz\r\n",
        "no host": b"GET /hello HTTP/1.1\r\n\r\n",
        "huge head": b"GET /hello HTTP/1.1\r\n" + host + b"X-Big: " + b"a" * 300_000 + b"\r\n\r\n",
        "binary": bytes(range(256)) * 20 + b"\r\n\r\n",
    }
    for name, data in cases.items():
        with dial(w.http, 5) as s:
            answer = b""
            with contextlib.suppress(ConnectionError):
                s.sendall(data)
                s.shutdown(socket.SHUT_WR)
                answer = read_all(s)
            expect(b" 200 " not in answer, f"{name}: accepted with {answer[:80]!r}")
        expect(w.get()[0] == 200, f"the tunnel broke after: {name}")
    smuggled = [path for _, path in w.origin.seen if "smuggled" in path]
    expect(not smuggled, "a smuggled request reached the service")
    return f"{len(cases)} malformed requests refused"


@check("http-password")
def http_password(w):
    demo(w, "--login-file", w.file("login", "kim:open:sesame\n"))

    def ask(login=None):
        import base64
        headers = {"Authorization": "Basic " + base64.b64encode(login).decode()} if login else {}
        return w.get(headers=headers)
    status, headers, _ = ask()
    expect(status == 401 and headers["WWW-Authenticate"].lower().startswith("basic"), f"without a password: {status}")
    for wrong in (b"kim:open", b"kim:", b"Kim:open:sesame", b"kim:open:sesame ", b"kim"):
        expect(ask(wrong)[0] == 401, f"{wrong!r} was let in")
    expect(w.get(headers={"Authorization": "Basic %%%"})[0] == 401, "a broken header was let in")
    expect(not w.origin.seen, "a refused visitor reached the service")
    expect(ask(b"kim:open:sesame")[0] == 200, "the right password was refused")
    for n in range(4):
        expect(ask(b"kim:guess%d" % n)[0] == 401, "a wrong password was let in")
    expect(ask(b"kim:open:sesame")[0] == 429, "guessing went on after ten wrong passwords")
    expect(ask()[0] == 401, "a visitor without a password got no prompt")
    return "401 without it, 200 with it, 429 after ten wrong ones"


@check("many-visitors")
def many_visitors(w):
    most = resource.getrlimit(resource.RLIMIT_NOFILE)[1]
    resource.setrlimit(resource.RLIMIT_NOFILE, (4096 if most == resource.RLIM_INFINITY else min(4096, most), most))
    few_files = w.file("few-files", f'#!/bin/sh\nulimit -S -n 128\nexec "{w.binary}" "$@"\n')
    os.chmod(few_files, 0o700)
    w.binary = few_files
    w.relay("--max-streams", "1000")
    client = w.client("tcp", tcp_service(tcp_echo_at_end))
    with contextlib.ExitStack() as stack:
        visitors = [stack.enter_context(dial(client.port())) for _ in range(500)]
        for n, s in enumerate(visitors):
            s.sendall(b"visitor %d" % n)
            s.shutdown(socket.SHUT_WR)
        for n, s in enumerate(visitors):
            answer = read_all(s)
            expect(answer == b"got visitor %d" % n, f"visitor {n} got {answer[:40]!r}")
    return "500 at once, started with 128 open files"


@check("tcp-echo")
def tcp_echo_check(w):
    w.relay()
    client = w.client("tcp", tcp_service(tcp_echo_at_end))
    expect(w.first <= client.port() <= w.last, f"port {client.port()} is outside {w.first}-{w.last}")
    data = pattern(3 * MB, 1)
    with dial(client.port()) as s:
        s.sendall(data)
        s.shutdown(socket.SHUT_WR)
        got = read_all(s)
    expect(got == b"got " + data, f"sent {len(data)}, got {len(got)} bytes back")
    chosen = w.client("tcp", tcp_service(tcp_echo), w.last)
    expect(chosen.port() == w.last, f"asked for {w.last}, got {chosen.port()}")
    with dial(w.last) as s:
        for n in range(50):
            s.sendall(b"line %d" % n)
            expect(read_all(s, len(b"line %d" % n)) == b"line %d" % n, "echo was damaged")
    return "3 MB answered after a half-close, chosen port kept"


@check("udp-echo")
def udp_echo_check(w):
    w.relay()
    client = w.client("udp", udp_echo())
    with udp_socket() as s:
        for size in (1, 1200, 9000, 65000):
            for seed in range(5):
                data = pattern(size, seed)
                got = udp_ask(s, client.port(), data)
                expect(len(got) == size, f"{size} bytes came back as {len(got)}")
                expect(size == 1 or got == data, f"a {size}-byte datagram was damaged")
    return "1, 1200, 9000 and 65000 bytes"


@check("udp-visitors")
def udp_visitors(w):
    w.relay()
    port = w.client("udp", udp_echo()).port()
    ready = threading.Barrier(50)

    def visit(n):
        with udp_socket() as s:
            ready.wait(10)
            foreign = 0
            for k in range(40):
                got = udp_ask(s, port, b"visitor %d packet %d" % (n, k))
                foreign += not got.startswith(b"visitor %d " % n)
            return foreign
    with concurrent.futures.ThreadPoolExecutor(50) as pool:
        foreign = sum(pool.map(visit, range(50)))
    expect(not foreign, f"{foreign} answers went to the wrong visitor")
    return "50 visitors, 2000 datagrams, only own answers"


@check("private")
def private(w):
    w.relay()
    key, wrong = w.file("key", "a1" * 20 + "\n"), w.file("wrong", "b2" * 20 + "\n")
    w.client("private", tcp_service(tcp_echo_at_end), "vault", "--key-file", key)
    local = w.ports()
    w.client("reach", "vault", local, "--key-file", key)
    data = pattern(2 * MB, 2)
    with dial(local) as s:
        s.sendall(data)
        s.shutdown(socket.SHUT_WR)
        expect(read_all(s) == b"got " + data, "2 MB through the private tunnel was damaged")
    expect(w.get(name="vault")[0] == 404, "a private tunnel answers public visitors")
    for name, file in (("vault", wrong), ("nothing", key)):
        port = w.ports()
        other = w.launch("reach", name, port, "--key-file", file)
        other.expected = False
        end = time.monotonic() + 3
        while time.monotonic() < end and other.process.poll() is None:
            with contextlib.suppress(OSError):
                with dial(port, 3) as s:
                    s.sendall(b"hello")
                    s.shutdown(socket.SHUT_WR)
                    expect(b"got" not in read_all(s), f"reached {name} with the key in {file}")
                    break
            time.sleep(0.05)
    return "2 MB with the key, nothing without it"


@check("config-file")
def config_file(w):
    w.relay()
    w.origin = origin()
    where = os.path.join(w.dir, "project")
    os.mkdir(where)
    text = f"""relay = "127.0.0.1:{w.link}"
token_file = "{w.token_file}"

[tunnel.demo]
http = {w.origin.port}

[tunnel.second]
http = "127.0.0.1:{w.origin.port}"
allow = ["203.0.113.0/24"]

[tunnel.ssh]
tcp = {tcp_service(tcp_echo)}
port = {w.first + 1}

[tunnel.game]
udp = {udp_echo()}
port = {w.first + 2}
limit = "5MB"
"""
    path = w.file("project/surang.toml", text)
    env = {"SURANG_CA": w.ca()}
    code = Program(w, "check", ["check", path], env, where).exit_code()
    expect(code == 0, f"check on a good file exited with {code}")
    for name, bad in (("no closing quote", text.replace('0/24"', "0/24")), ("bad port", text.replace(f"port = {w.first + 1}", "port = 99999")),
                      ("bad address", text.replace("203.0.113.0/24", "203.0.113.0/99")), ("unknown key", text + 'colour = "red"\n')):
        code = Program(w, "check-bad", ["check", w.file("bad.toml", bad)], env, where).exit_code()
        expect(code in (1, 2), f"check on a file with {name} exited with {code}")
    client = Program(w, "up", ["up"], env, where).wait_line(" -> ", 4)
    expect(w.get()[0] == 200, "the http tunnel does not answer")
    expect(w.get(name="second")[0] == 403, "the allow list in the file is ignored")
    with dial(w.first + 1) as s:
        s.sendall(b"hello")
        expect(read_all(s, 5) == b"hello", "the tcp tunnel does not answer")
    with udp_socket() as s:
        expect(udp_ask(s, w.first + 2, b"ping") == b"ping", "the udp tunnel does not answer")
    return f"{len(client.lines())} tunnels over one link, bad files refused"


@check("allow-list")
def allow_list(w):
    demo(w, "--allow", "203.0.113.0/24", "--allow", "127.0.0.1")
    w.client("http", w.origin.port, "closed", "--allow", "203.0.113.0/24")
    expect(w.get()[0] == 200, "an allowed visitor was refused")
    status = w.get(name="closed")[0]
    expect(status == 403, f"a visitor off the list got {status}, expected 403")
    reached = []
    tcp = w.client("tcp", tcp_service(lambda s: reached.append(1) or tcp_echo(s)), "--allow", "203.0.113.0/24")
    with dial(tcp.port(), 5) as s:
        got = b""
        with contextlib.suppress(ConnectionError):
            s.sendall(b"hello")
            got = read_all(s)
        expect(got == b"" and not reached, "a TCP visitor off the list reached the service")
    udp = w.client("udp", udp_echo(), "--allow", "203.0.113.0/24")
    with udp_socket() as s:
        try:
            udp_ask(s, udp.port(), b"hello", tries=2, wait=0.3)
        except Failed:
            return "http 403, tcp closed, udp silent"
    raise Failed("a UDP visitor off the list got an answer")


@check("speed-limit")
def speed_limit(w):
    demo(w, "--limit", "2MB")
    received = [0]

    def sink(s):
        while True:
            data = s.recv(65536)
            if not data:
                return
            received[0] += len(data)
    port = w.client("tcp", tcp_service(sink), "--limit", "2MB").port()

    def upload():
        with dial(port) as s, contextlib.suppress(OSError):
            while not stop.is_set():
                s.sendall(pattern(65536))
    downloaded = [0]

    def download():
        with dial(w.http) as s:
            s.sendall(f"GET /endless HTTP/1.1\r\nHost: demo.{DOMAIN}\r\n\r\n".encode())
            while not stop.is_set():
                downloaded[0] += len(s.recv(65536))
    stop = threading.Event()
    for run in (upload, download):
        threading.Thread(target=run, daemon=True).start()
    time.sleep(1.5)
    began, before = time.monotonic(), (downloaded[0], received[0])
    time.sleep(3)
    took = time.monotonic() - began
    rates = [(after - start) / took / MB for start, after in zip(before, (downloaded[0], received[0]))]
    stop.set()
    for name, rate in zip(("http download", "tcp upload"), rates):
        expect(1.5 <= rate <= 2.5, f"{name} ran at {rate:.2f} MB/s with a limit of 2 MB/s")
    return "limit 2 MB/s: down %.2f, up %.2f" % tuple(rates)


@check("shared")
def shared(w):
    w.relay()
    first, second = origin("first"), origin("second")
    w.client("http", first.port, "demo", "--shared")
    w.client("http", second.port, "demo", "--shared")

    def round_of(count):
        answers = [w.get() for _ in range(count)]
        return [status for status, _, _ in answers], [h["X-Origin"] for _, h, _ in answers]
    statuses, labels = round_of(60)
    expect(set(statuses) == {200}, f"answers {set(statuses)}")
    split = labels.count("first"), labels.count("second")
    expect(min(split) >= 10, f"60 visitors were split {split}")
    stop_origin(second)
    statuses, _ = round_of(40)
    bad = len([s for s in statuses if s != 200])
    expect(bad <= 1, f"{bad} of 40 requests failed while one member was down")
    code = w.launch("http", first.port, "demo").exit_code()
    expect(code == 1, f"a client without --shared joined a shared name (exit {code})")
    return f"split {split[0]}/{split[1]}, {bad} failed with one member down"


@check("status")
def status(w):
    demo(w)
    client = w.client("tcp", tcp_service(tcp_echo))

    def numbers():
        code, _, body = request(w.status, f"127.0.0.1:{w.status}", "/metrics")
        expect(code == 200, f"/metrics answered {code}")
        lines = [line for line in body.decode().splitlines() if line and not line.startswith("#")]
        for line in lines:
            expect(re.fullmatch(r'[a-zA-Z_:][\w:]*(\{.*\})? [-+\d.eInfNa]+( \d+)?', line), f"not a metric: {line!r}")
        return lines
    before = numbers()
    for _ in range(25):
        w.get()
    with dial(client.port()) as s:
        s.sendall(b"x")
        s.recv(1)
    until(5, "metrics change after 25 requests", lambda: numbers() != before)
    expect(any("demo" in line for line in numbers()), "no metric names the tunnel")
    code, _, page = request(w.status, f"127.0.0.1:{w.status}", "/")
    expect(code == 200 and b"demo" in page, f"the status page answered {code} without the tunnel's name")
    code, _, body = request(w.status, f"127.0.0.1:{w.status}", "/status.json")
    expect(code == 200 and "demo" in json.dumps(json.loads(body)), f"/status.json answered {code} without the tunnel's name")
    return f"{len(before)} metrics, page and JSON name the tunnel"


@check("relay-by-name")
def relay_by_name(w):
    w.relay()
    w.origin = origin()
    w.client("http", w.origin.port, "demo", relay=f"localhost:{w.link}")
    expect(w.get()[0] == 200, "no answer")
    return "localhost resolves and its certificate is checked"


@check("wrong-token")
def wrong_token(w):
    demo(w)
    client = w.launch("http", w.origin.port, "other", token="wrong-" + "0" * 40)
    code = client.exit_code()
    expect(code == 1 and not client.lines(), f"exit {code}, printed {client.lines()}")
    expect("wrong-0" not in client.log() + w.server.log(), "the refused token was printed")
    expect(w.get()[0] == 200, "the good client was disturbed")
    return "exit 1"


def refuses_certificate(w, **options):
    w.origin = origin()
    client = w.launch("http", w.origin.port, "demo", **options)
    client.expected = False
    time.sleep(3)
    expect(not client.lines(), f"the client trusted the relay: {client.lines()}")
    code = client.process.poll()
    expect(code in (None, 1), f"exit {code}")
    expect(client.log().strip(), "the client said nothing")
    expect(w.get()[0] == 404, "the relay has the tunnel")
    return f"{'exit 1' if code else 'keeps retrying'}: {client.log().strip().splitlines()[0][:90]}"


@check("wrong-authority")
def wrong_authority(w):
    w.relay()
    return refuses_certificate(w, ca=w.ca("other-ca"))


@check("wrong-host-name")
def wrong_host_name(w):
    w.relay(cert=w.cert("other-name"))
    return refuses_certificate(w)


@check("expired-certificate")
def expired_certificate(w):
    w.relay(cert=w.cert("expired"))
    return refuses_certificate(w)


@check("link-garbage")
def link_garbage(w):
    demo(w)
    silent = [dial(w.link) for _ in range(50)]
    for data in (b"GET / HTTP/1.1\r\nHost: x\r\n\r\n", os.urandom(100_000), b"\x16\x03\x01\xff\xff" + os.urandom(70_000), b"\0" * 4096):
        with dial(w.link) as s, contextlib.suppress(OSError):
            s.sendall(data)
            expect(closed(s, 10), f"garbage starting {data[:8]!r} did not close the connection")
    for _ in range(300):
        dial(w.link).close()
    context = ssl.create_default_context(cafile=w.ca())
    frames = {"login without a proof": struct.pack(">BBHI", 2, 0, 2, 0) + b"{}", "bad tag": struct.pack(">BBHI", 99, 0, 1, 0) + b"x",
              "claim before login": struct.pack(">BBHI", 5, 0, 2, 1) + b"{}", "largest length": b"\x0b\xff\xff\xff\0\0\0\2" + b"y" * 100_000,
              "not JSON": struct.pack(">BBHI", 2, 0, 4, 0) + b"\xff\xfe{[", "random": os.urandom(5000)}
    for name, data in frames.items():
        with context.wrap_socket(dial(w.link), server_hostname=DOMAIN) as s, contextlib.suppress(ConnectionError, ssl.SSLError):
            s.sendall(data)
            expect(closed(s, 10), f"a link that sent {name} stayed open")
    expect(w.get()[0] == 200, "the good client was disturbed")
    for s in silent:
        s.close()
    return f"plain and encrypted garbage closed, 50 silent connections held"


@check("taken-name")
def taken_name(w):
    demo(w)
    second = w.launch("http", w.origin.port, "demo")
    code = second.exit_code()
    expect(code == 1, f"exit {code} for a taken name")
    tcp = w.client("tcp", w.origin.port, w.first)
    code = w.launch("tcp", w.origin.port, w.first).exit_code()
    expect(code == 1, f"exit {code} for a taken port")
    expect(w.get()[0] == 200 and tcp.process.poll() is None, "the owner was disturbed")
    return second.log().strip().splitlines()[-1][:90]


@check("port-out-of-range")
def port_out_of_range(w):
    demo(w)
    for kind in ("tcp", "udp"):
        client = w.launch(kind, w.origin.port, w.last + 1)
        code = client.exit_code()
        expect(code == 1 and not client.lines(), f"{kind}: exit {code}, printed {client.lines()}")
    expect(w.get()[0] == 200, "the good client was disturbed")
    return client.log().strip().splitlines()[-1][:90]


@check("bad-usage")
def bad_usage(w):
    for args in (["fly"], ["http"], ["http", "notaport"], ["http", "3000", "--nonsense"], ["http", "3000", "--limit", "fast"],
                 ["http", "3000", "--allow", "300.1.1.1"], ["relay"]):
        program = Program(w, "usage", [*args, *([] if args == ["relay"] else ["--relay", "127.0.0.1:1", "--ca", w.ca()])], {"SURANG_TOKEN": TOKEN})
        code = program.exit_code(5)
        expect(code == 2 and program.log().strip(), f"{' '.join(args)}: exit {code}, printed {program.log()[:80]!r}")
    return "exit 2 with a message"


@check("relay-restart", 60)
def relay_restart(w):
    demo(w)
    tcp = w.client("tcp", tcp_service(tcp_echo)).port()
    udp = w.client("udp", udp_echo()).port()

    def works():
        if w.get(timeout=2)[0] != 200:
            return False
        with dial(tcp, 2) as s:
            s.sendall(b"ping")
            if read_all(s, 4) != b"ping":
                return False
        with udp_socket() as s, contextlib.suppress(Failed):
            return udp_ask(s, udp, b"ping", tries=1, wait=0.5) == b"ping"
    expect(works(), "the tunnels do not work before the restart")
    took = []
    for how in (signal.SIGKILL, signal.SIGTERM):
        w.server.kill(how)
        time.sleep(1)
        w.start_relay()
        began = time.monotonic()
        until(15, "tunnels return with the same name and ports", works)
        took.append(time.monotonic() - began)
    return "killed: back in %.1f s, stopped: back in %.1f s" % tuple(took)


@check("client-killed")
def client_killed(w):
    client = demo(w)
    w.client("http", w.origin.port, "other")
    client.kill()
    code = until(5, "visitors are told", lambda: (lambda s: s != 200 and s)(w.get(timeout=3)[0]))
    expect(code in (404, 502, 503), f"visitors got {code}")
    expect(w.get(name="other")[0] == 200, "another client's tunnel was disturbed")
    stranger = w.launch("http", w.origin.port, "demo").exit_code()
    expect(stranger == 1, f"a new client took a reserved name (exit {stranger})")
    return f"visitors get {code}, the name stays reserved"


@check("client-stopped")
def client_stopped(w):
    client = demo(w)
    code = client.kill(signal.SIGINT)
    expect(code == 0, f"Ctrl-C ended the client with {code}")
    w.client("http", w.origin.port, "demo")
    expect(w.get()[0] == 200, "the name did not come back")
    code = w.server.kill(signal.SIGTERM)
    expect(code == 0, f"SIGTERM ended the relay with {code}")
    return "exit 0, the name is free at once"


@check("service-stopped")
def service_stopped(w):
    demo(w)
    port = w.origin.port
    expect(w.get()[0] == 200, "no answer before the stop")
    stop_origin(w.origin)
    time.sleep(3.5)
    code = w.get(timeout=5)[0]
    expect(code == 502, f"visitors got {code}, expected 502")
    w.origin = origin("again", port)
    body = until(5, "the service answers again", lambda: w.get()[2] == b"hello from again")
    expect(body, "wrong answer")
    return "502, then 200 again"


@check("stalled-visitor")
def stalled_visitor(w):
    client = demo(w)
    with contextlib.ExitStack() as stack:
        stalled = []
        for _ in range(5):
            s = stack.enter_context(dial(w.http))
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
            s.sendall(f"GET /endless HTTP/1.1\r\nHost: demo.{DOMAIN}\r\n\r\n".encode())
            s.recv(1000)
            stalled.append(s)
        time.sleep(1)
        report = usable(latencies(w.get, 3), "with 5 stalled downloads")
        memory = w.server.memory(), client.memory()
        expect(max(memory) < 200, "relay and client hold %.0f and %.0f MB" % memory)
        for s in stalled:
            expect(len(read_all(s, 2 * MB)) == 2 * MB, "a stalled download did not continue")
    return report + ", %.0f + %.0f MB" % memory


FLOOD = """
import socket, sys, time
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
end, data, sent = time.monotonic() + float(sys.argv[2]), b"f" * 1200, 0
while time.monotonic() < end:
    for _ in range(50):
        try:
            s.sendto(data, ("127.0.0.1", int(sys.argv[1])))
            sent += 1
        except OSError:
            pass
print(sent)
"""


@check("udp-flood")
def udp_flood(w):
    demo(w)
    hole = udp_socket()
    hole.bind(("127.0.0.1", 0))
    port = w.client("udp", hole.getsockname()[1]).port()
    flood = subprocess.Popen([sys.executable, "-c", FLOOD, str(port), "4"], stdout=subprocess.PIPE, text=True)
    time.sleep(0.5)
    report = usable(latencies(w.get, 3), "during a UDP flood")
    sent = int(flood.communicate(timeout=10)[0])
    expect(w.server.memory() < 200, f"the relay holds {w.server.memory():.0f} MB")
    return f"{sent / 4000:.0f}k packets/s beside: {report}"


@check("slow-heads", 60)
def slow_heads(w):
    demo(w)
    head = f"GET /hello HTTP/1.1\r\nHost: demo.{DOMAIN}\r\n".encode()
    slow = [dial(w.http) for _ in range(300)]
    began = time.monotonic()
    for s in slow:
        s.sendall(head)
        s.setblocking(False)
    report = usable(latencies(w.get, 2), "with 300 unfinished heads")
    while slow and time.monotonic() - began < HEAD_WAIT:
        for s in list(slow):
            try:
                s.sendall(b"X")
                gone = not s.recv(4096)
            except BlockingIOError:
                gone = False
            except OSError:
                gone = True
            if gone:
                s.close()
                slow.remove(s)
        time.sleep(1)
    expect(not slow, f"{len(slow)} of 300 unfinished heads were still open after {HEAD_WAIT} s")
    return f"{report}; all closed after {time.monotonic() - began:.0f} s"


def served_certificate(w, port):
    context = ssl.create_default_context(cafile=w.ca())
    with context.wrap_socket(dial(port), server_hostname=DOMAIN) as s:
        return hashlib.sha256(s.getpeercert(True)).hexdigest()


def with_own_certificate(w):
    pair = os.path.join(w.dir, "live.pem"), os.path.join(w.dir, "live.key")
    for source, target in zip(w.cert(), pair):
        shutil.copy(source, target)
    w.relay(cert=pair, https=True)
    w.origin = origin()
    client = w.client("tcp", tcp_service(tcp_echo))
    held = dial(client.port())

    def intact():
        held.sendall(b"ping")
        return read_all(held, 4) == b"ping" and len(client.lines()) == 1
    expect(intact(), "the tunnel does not work")
    return pair, intact


def replace(source, target):
    shutil.copy(source, target + ".new")
    os.replace(target + ".new", target)


@check("certificate-renewed", RELOAD_WAIT + 15)
def certificate_renewed(w):
    pair, intact = with_own_certificate(w)
    before = served_certificate(w, w.link)
    for source, target in zip(w.cert("renewed"), pair):
        replace(source, target)
    began = time.monotonic()
    for name, port in (("link", w.link), ("https", w.https)):
        until(RELOAD_WAIT, f"the {name} port serves the new certificate", lambda: served_certificate(w, port) != before)
    expect(intact(), "the renewal dropped a link or a connection")
    return f"new certificate after {time.monotonic() - began:.0f} s, open connection kept"


@check("certificate-broken", RELOAD_WAIT + 15)
def certificate_broken(w):
    pair, intact = with_own_certificate(w)
    before = served_certificate(w, w.link)
    replace(w.cert("renewed")[0], pair[0])
    time.sleep(63)
    expect(served_certificate(w, w.link) == before, "the relay serves a certificate that does not match its key")
    expect(intact(), "a mismatched certificate dropped a link or a connection")
    return "a certificate without its key is ignored, the old one stays"


def openssl():
    for path in ("/opt/homebrew/bin/openssl", "/usr/local/opt/openssl/bin/openssl", shutil.which("openssl")):
        if path and os.path.exists(path) and b"LibreSSL" not in subprocess.check_output([path, "version"]):
            return path
    sys.exit("smoke.py needs OpenSSL, found only LibreSSL or nothing")


def make_certificates(where):
    tool = openssl()

    def run(*args):
        done = subprocess.run([tool, *args], cwd=where, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if done.returncode:
            sys.exit(f"openssl {' '.join(args)}\n{done.stdout}")
    with open(os.path.join(where, "openssl.cnf"), "w") as f:
        f.write("[issuer]\ndatabase = index\nnew_certs_dir = .\nrand_serial = yes\ndefault_md = sha256\npolicy = policy\nunique_subject = no\n[policy]\ncommonName = supplied\n"
                "[req]\ndistinguished_name = dn\n[dn]\n[ca]\nbasicConstraints = critical, CA:TRUE\nkeyUsage = critical, keyCertSign, cRLSign\nsubjectKeyIdentifier = hash\n")
        for name, names in (("leaf", f"DNS:{DOMAIN}, DNS:*.{DOMAIN}, DNS:localhost, IP:127.0.0.1"), ("elsewhere", "DNS:elsewhere.test")):
            f.write(f"[{name}]\nbasicConstraints = critical, CA:FALSE\nkeyUsage = critical, digitalSignature\nextendedKeyUsage = serverAuth\n"
                    f"subjectAltName = {names}\nsubjectKeyIdentifier = hash\nauthorityKeyIdentifier = keyid\n")
    open(os.path.join(where, "index"), "w").close()
    for name in ("ca", "other-ca"):
        run("req", "-x509", "-config", "openssl.cnf", "-extensions", "ca", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
            "-subj", f"/CN=smoke {name}", "-days", "30", "-keyout", f"{name}.key", "-out", f"{name}.pem")
    for name, section in (("good", "leaf"), ("renewed", "leaf"), ("other-name", "elsewhere"), ("expired", "leaf")):
        run("req", "-new", "-config", "openssl.cnf", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
            "-subj", f"/CN={name}", "-keyout", f"{name}.key", "-out", f"{name}.csr")
        dates = ["-startdate", "20200101000000Z", "-enddate", "20200201000000Z"] if name == "expired" else ["-days", "10"]
        run("ca", "-batch", "-notext", "-config", "openssl.cnf", "-name", "issuer", "-in", f"{name}.csr", "-cert", "ca.pem", "-keyfile", "ca.key", *dates,
            "-extensions", section, "-out", f"{name}.pem")


def run_one(binary, name, shared, first_port):
    run, _ = CHECKS[name]
    directory = tempfile.mkdtemp(prefix=name + "-", dir=shared)
    w = World(binary, shared, directory, first_port)
    try:
        detail, problem = run(w), None
    except Exception as error:
        import traceback
        at = traceback.extract_tb(error.__traceback__)
        line = next(f.lineno for f in reversed(at) if f.name == run.__name__ or f is at[0])
        detail, problem = None, f"{error if isinstance(error, Failed) else repr(error)} (smoke.py:{line})"
    problems = ([problem] if problem else []) + w.finish()
    if not problems:
        print(detail or "")
        os._exit(0 if sys.stdout.flush() is None else 1)
    print("; ".join(problems))
    for program in w.programs:
        lines = program.log().splitlines()
        print(f"    --- {os.path.basename(program.path)}: surang {' '.join(program.args)}")
        for line in lines[-30:]:
            print("    " + line[:300])
    sys.stdout.flush()
    os._exit(1)


def modern_python():
    if ssl.HAS_TLSv1_3:
        return
    for path in ("/opt/homebrew/bin/python3", "/usr/local/bin/python3"):
        if os.path.exists(path) and path != sys.executable:
            os.execv(path, [path, *sys.argv])
    sys.exit("smoke.py needs a Python whose ssl module speaks TLS 1.3")


def main():
    modern_python()
    parser = argparse.ArgumentParser(description="Checks a surang binary from the outside, on this machine only.")
    parser.add_argument("binary")
    parser.add_argument("names", nargs="*", help="checks to run, wildcards allowed (default: all)")
    parser.add_argument("--list", action="store_true", help="print the names of the checks")
    parser.add_argument("--skip", action="append", default=[], metavar="NAME", help="leave out a check, wildcards allowed")
    parser.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 2))
    parser.add_argument("--one", nargs=2, metavar=("DIR", "PORT"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    binary = os.path.abspath(args.binary)
    if args.one:
        run_one(binary, args.names[0], args.one[0], int(args.one[1]))
    wanted = args.names or ["*"]
    unknown = [pattern for pattern in wanted + args.skip if not fnmatch.filter(CHECKS, pattern)]
    if unknown:
        sys.exit(f"no such check: {', '.join(unknown)}")
    names = [n for n in CHECKS if any(fnmatch.fnmatch(n, p) for p in wanted) and not any(fnmatch.fnmatch(n, p) for p in args.skip)]
    if args.list:
        print("\n".join(names))
        return
    if not os.access(binary, os.X_OK):
        sys.exit(f"{args.binary} is not a program")
    began = time.monotonic()
    shared = tempfile.mkdtemp(prefix="surang-smoke-")
    base = random.randrange(11000, 32000 - PORTS_PER_CHECK * len(CHECKS))
    failed = 0
    try:
        make_certificates(shared)

        def run(name):
            started = time.monotonic()
            port = base + PORTS_PER_CHECK * list(CHECKS).index(name)
            child = subprocess.Popen([sys.executable, os.path.abspath(__file__), binary, name, "--one", shared, str(port)],
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
            try:
                output, _ = child.communicate(timeout=CHECKS[name][1] + 15)
            except subprocess.TimeoutExpired:
                output = f"did not finish in {CHECKS[name][1] + 15} s\n"
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(child.pid, signal.SIGKILL)
            child.wait()
            return name, child.returncode == 0, time.monotonic() - started, output.rstrip()
        slow = [n for n in names if CHECKS[n][1] >= 60]
        quick = [n for n in names if n not in slow]
        with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool, concurrent.futures.ThreadPoolExecutor(4) as waiting:
            jobs = [waiting.submit(run, n) for n in slow] + [pool.submit(run, n) for n in quick]
            for job in concurrent.futures.as_completed(jobs):
                name, good, took, output = job.result()
                failed += not good
                print(f"{'ok  ' if good else 'FAIL'} {name:20} {took:5.1f}s  {output}", flush=True)
    finally:
        shutil.rmtree(shared, ignore_errors=True)
    print(f"{len(names) - failed} of {len(names)} checks passed in {time.monotonic() - began:.0f} s")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
