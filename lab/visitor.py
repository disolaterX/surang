"""Traffic for lab/server.py: the service behind the tunnel, the watch on the live site, and floods."""
import http.server
import json
import os
import socket
import ssl
import sys
import threading
import time

LIVE = "app.example.com"
TUNNEL = "demo.tunnel.example.com"


def context():
    return ssl.create_default_context(cafile="/lab/ca.pem")


def fetch(host, path="/", timeout=5, source=None):
    with socket.create_connection((host, 443), timeout, (source, 0) if source else None) as plain:
        with context().wrap_socket(plain, server_hostname=host) as s:
            s.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
            data = b""
            while True:
                more = s.recv(65536)
                if not more:
                    return data
                data += more


def watch(report):
    state = {"requests": 0, "failures": [], "slowest_ms": 0.0, "ticks": 0, "stream": "open"}
    lock = threading.Lock()

    def ask():
        while True:
            began = time.monotonic()
            try:
                answer = fetch(LIVE)
                problem = None if answer.startswith(b"HTTP/1.1 200") and answer.endswith(b"live site") else repr(answer[:80])
            except OSError as error:
                problem = repr(error)
            took = (time.monotonic() - began) * 1000
            with lock:
                state["requests"] += 1
                state["slowest_ms"] = max(state["slowest_ms"], took)
                if problem:
                    state["failures"].append(f"{time.strftime('%H:%M:%S')} {problem}")
            time.sleep(max(0.0, 0.1 - took / 1000))

    def stream():
        try:
            with context().wrap_socket(socket.create_connection((LIVE, 443), 5), server_hostname=LIVE) as s:
                s.sendall(f"GET /stream HTTP/1.1\r\nHost: {LIVE}\r\n\r\n".encode())
                while s.recv(4096):
                    state["ticks"] += 1
            state["stream"] = "closed by the server"
        except OSError as error:
            state["stream"] = repr(error)

    def save():
        with lock, open(report + ".new", "w") as f:
            json.dump(state, f)
        os.replace(report + ".new", report)
    for run in (stream, *[ask] * 4):
        threading.Thread(target=run, daemon=True).start()
    while True:
        time.sleep(0.2)
        save()


def flood(kind, target, seconds, sources):
    end = time.monotonic() + seconds
    counts, lock = {}, threading.Lock()

    def note(key):
        with lock:
            counts[key] = counts.get(key, 0) + 1

    def http(source):
        while time.monotonic() < end:
            try:
                note(fetch(TUNNEL, "/slow" if source == sources[0] else "/", 10, source).split(b"\r\n")[0].decode()[9:12] or "closed")
            except OSError:
                note("error")

    def udp(source):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind((source, 0))
            while time.monotonic() < end:
                try:
                    s.sendto(b"f" * 1200, (target, 20001))
                    note("sent")
                except OSError:
                    note("error")

    def link(source):
        held = []
        while time.monotonic() < end:
            try:
                s = socket.create_connection((target, 7000), 5, (source, 0))
                s.sendall(os.urandom(300))
                held.append(s)
                note("opened")
                if len(held) > 100:
                    held.pop(0).close()
            except OSError:
                note("error")
    run, each = {"http": (http, 50), "udp": (udp, 1), "link": (link, 1)}[kind]
    threads = [threading.Thread(target=run, args=(source,)) for source in sources for _ in range(each)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    print(json.dumps(counts))


class Service(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    label = b"home"

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/stream":
            self.send_response(200)
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            for n in range(36000):
                self.wfile.write(b"tick\n")
                time.sleep(0.1)
            return
        if self.headers.get("Upgrade"):
            self.send_response(101)
            self.send_header("Upgrade", self.headers["Upgrade"])
            self.send_header("Connection", "Upgrade")
            self.end_headers()
            self.close_connection = True
            while True:
                data = self.rfile.read1(4096)
                if not data:
                    return
                self.wfile.write(data.upper())
        if self.path == "/slow":
            time.sleep(1)
        body = json.dumps({k.lower(): v for k, v in self.headers.items()}).encode() if self.path == "/headers" else self.label
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Server(http.server.ThreadingHTTPServer):
    request_queue_size = 512
    daemon_threads = True

    def handle_error(self, *args):
        pass


def serve(port, label):
    Service.label = label.encode()
    Server(("127.0.0.1", port), Service).serve_forever()


def echo(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", port))
    while True:
        data, peer = s.recvfrom(65536)
        s.sendto(data, peer)


def check():
    result = {"get": fetch(TUNNEL).endswith(b"\r\n\r\nhome")}
    result["headers"] = json.loads(fetch(TUNNEL, "/headers").split(b"\r\n\r\n", 1)[1])
    with context().wrap_socket(socket.create_connection((TUNNEL, 443), 5), server_hostname=TUNNEL) as s:
        s.sendall(f"GET /ws HTTP/1.1\r\nHost: {TUNNEL}\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n".encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += s.recv(1)
        s.sendall(b"hello")
        result["upgrade"] = head.startswith(b"HTTP/1.1 101") and s.recv(100) == b"HELLO"
    with context().wrap_socket(socket.create_connection((TUNNEL, 443), 5), server_hostname=TUNNEL) as s:
        s.sendall(f"GET /stream HTTP/1.1\r\nHost: {TUNNEL}\r\n\r\n".encode())
        data = b""
        while data.count(b"tick") < 3:
            more = s.recv(4096)
            if not more:
                break
            data += more
        result["stream"] = data.count(b"tick") >= 3
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(1)
        result["udp"] = False
        for _ in range(5):
            s.sendto(b"ping", (TUNNEL, 20001))
            try:
                result["udp"] = s.recv(100) == b"ping"
                break
            except socket.timeout:
                pass
    print(json.dumps(result))


def certificate(host, port):
    with context().wrap_socket(socket.create_connection((host, port), 5), server_hostname=host) as s:
        print(s.getpeercert()["serialNumber"])


if __name__ == "__main__":
    name, *rest = sys.argv[1:]
    if name == "watch":
        watch(rest[0])
    elif name == "flood":
        flood(rest[0], rest[1], float(rest[2]), rest[3].split(","))
    elif name == "serve":
        serve(int(rest[0]), rest[1])
    elif name == "echo":
        echo(int(rest[0]))
    elif name == "check":
        check()
    elif name == "certificate":
        certificate(rest[0], int(rest[1]))
