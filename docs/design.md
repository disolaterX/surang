# Design

surang gives a port on your machine a public address, through a server you own. One program, two roles:

- **relay**: runs on the server, accepts visitors.
- **client**: runs next to your service, dials the relay once over TLS and carries every tunnel over that one link.

The relay does all protocol work (HTTP routing, passwords, limits). The client is a byte pipe with a config file.
That split is the main idea: a tunnel feature is written once, on the relay.

## Rules for the code

- Blood 0.0.28. One thread per process, one event loop, nothing blocks. Every buffer has a bound.
- No code comments. A one-line `///` on a public item is fine when its name cannot say it.
- `pub` for what other files use, `priv` for the rest.
- Never trap on peer input. Bad input closes that peer only.
- Untrusted keys go in `std.SecureMap`. Secrets are compared with `std.crypto.ct_eq` or `hmac_sha256_verify`, and never logged.
- Tests sit next to the code as `src/x_tests.blood` and test behaviour.
- `blood check`, `blood lint` and `blood test` pass before a commit.

## Modules

| File | Namespace | Job |
| --- | --- | --- |
| `src/net.blood` | `surang.net` | Event loop: TCP, TLS and UDP sockets |
| `src/wire.blood` | `surang.wire` | Frames on the link |
| `src/auth.blood` | `surang.auth` | Token proof, visitor passwords |
| `src/flow.blood` | `surang.flow` | Per-stream credit, link backpressure |
| `src/pace.blood` | `surang.pace` | Speed limit (token bucket) |
| `src/cidr.blood` | `surang.cidr` | Visitor address allow lists |
| `src/http.blood` | `surang.http` | HTTP/1.1 heads, body framing, head rewriting |
| `src/relay.blood` | `surang.relay` | Links, tunnels, streams, TCP/UDP/private visitors |
| `src/web.blood` | `surang.relay` | HTTP visitors |
| `src/status.blood` | `surang.relay` | Status page, JSON and Prometheus metrics |
| `src/client.blood` | `surang.client` | Link, local connections, reconnect |
| `src/inspect.blood` | `surang.inspect` | Local page that shows and replays requests |
| `src/config.blood` | `surang.config` | `surang.toml` |
| `src/main.blood` | `surang` | Command line |

## The link

TCP, then TLS 1.3. The client always verifies the relay's certificate: against the system roots, or only against `--ca FILE`.
There is no switch to skip verification.

### Frame

`tag: u8, len: u24, id: u32` (big-endian), then `len` payload bytes. `id` is a stream or a tunnel, 0 when unused.
`MAX_DATA` is 32768 for `Data`, `MAX_PACKET` 65507 for `Packet`, `MAX_CONTROL` 16384 for the JSON frames.
A frame with a bad tag, length, id or payload is `BadFrame`, and the peer closes the link.

| Tag | Frame | Sender | id | Payload |
| --- | --- | --- | --- | --- |
| 1 | `Challenge` | relay | 0 | 32 random bytes |
| 2 | `Login` | client | 0 | JSON `Login { version, session, proof }`, both hex |
| 3 | `Welcome` | relay | 0 | JSON `Welcome { version, domain }` |
| 4 | `Refuse` | relay | 0 | JSON `Refusal { reason, message }`, then the relay closes |
| 5 | `Claim` | client | tunnel | JSON `Spec` |
| 6 | `Granted` | relay | tunnel | JSON `Grant { address }` |
| 7 | `Denied` | relay | tunnel | JSON `Refusal` |
| 8 | `Release` | client | tunnel | empty |
| 9 | `Open` | relay | stream | JSON `Opening { tunnel, peer }` |
| 10 | `Reach` | client | stream | JSON `Reaching { name, proof }`: use a private tunnel |
| 11 | `Data` | both | stream | 1 to `MAX_DATA` bytes |
| 12 | `Packet` | both | stream | one datagram, 0 to `MAX_PACKET` bytes |
| 13 | `End` | both | stream | empty: no more bytes from the sender |
| 14 | `Reset` | both | stream | `u8` code: 0 cancelled, 1 refused, 2 unreachable, 3 bad, 4 denied |
| 15 | `Credit` | both | stream | `u32`, not 0 |
| 16 | `Ping` | both | 0 | 8 bytes |
| 17 | `Pong` | both | 0 | the same 8 bytes |

Streams opened by the relay are even, by the client odd, each side counting up from 2 or 1. A tunnel id is any
non-zero number the client picks. Frames for a finished stream are ignored; for one never opened, `BadFrame`.

### Login

`proof` is HMAC-SHA256 keyed with the token over `"surang/1 login\0" || challenge || session`. `session` is 16 random
bytes the client keeps for its lifetime: a reconnecting client with the same session takes its names and ports back at
once. For other clients a name or port stays reserved 120 s after its owner vanished.

### Spec

```
Spec { kind: "http" | "tcp" | "udp" | "private", name: str, port: u16, login: str, host: str,
       allow: Vec<str>, limit: u64, shared: bool, key: str }
```

`name` is the subdomain, or the name of a private tunnel. `port` 0 lets the relay choose. `login` is `USER:PASSWORD` for
visitors of an HTTP tunnel. `host` replaces the `Host` header. `allow` lists addresses or CIDR blocks that may visit,
all when empty. `limit` is bytes per second for the whole tunnel, 0 for none. Tunnels with the same name or port and
`shared: true` split visitors between them, and a member whose service is unreachable is skipped for 10 s. `key` guards
a private tunnel: `Reaching.proof` is HMAC-SHA256 keyed with it over `"surang/1 reach\0" || challenge || name`.

## Streams

TCP, private and HTTP streams use `Data`, `End`, `Reset` and `Credit`. Each direction starts with 65536 bytes of credit;
the receiver returns credit once bytes left its own socket, and doubles a window up to 4 MiB for a reader that keeps up,
from a shared 64 MiB pool. Bytes over the credit are `BadFrame`. A sender also stops while the link has 256 KiB queued.

UDP streams use only `Packet` and `Reset`. One stream is one visitor address. There is no credit: when the link has
1 MiB queued, packets are dropped. A stream idle for 60 s is reset. A relay holds at most 1024 visitors per UDP tunnel
and never sends a visitor more than it asked for first: the first packet always comes from the visitor.

### HTTP on the relay

The visitor's connection is parsed on the relay. Each tunnel has a pool of idle streams, and one stream is one
connection to the local service. For each request the relay takes an idle stream or opens one, sends the rewritten head
and body, follows the framing of the answer, and puts the stream back when both sides finished whole and the answer
allows keep-alive. Idle streams live 3 s. A request without a body (`GET`, `HEAD`) whose reused stream dies before the
first answer byte is sent again on a new stream, once.

`Upgrade` answers (101) turn both directions into raw bytes. `X-Forwarded-For`, `-Proto` and `-Host` are set by the
relay. A visitor's own copies, `X-Real-IP` and `Forwarded` are dropped. Behind a proxy
(`--behind-proxy`) `X-Forwarded-For` is kept, and its last address counts as the visitor's.

## Command line

```
surang relay --domain tunnel.example.com [--token-file FILE] [--link 0.0.0.0:7000] --cert FILE --key FILE
             [--http 0.0.0.0:80] [--https 0.0.0.0:443] [--behind-proxy] [--ports 20000-20099]
             [--status 127.0.0.1:7001] [--max-streams 256]
surang http 3000 [NAME] [--login USER:PASSWORD] [--host NAME|rewrite] [--allow CIDR]... [--limit 5MB] [--shared] [--inspect 4040]
surang tcp 22 [PORT] [--allow CIDR]... [--limit 5MB] [--shared]
surang udp 9000 [PORT] [--allow CIDR]... [--limit 5MB]
surang private 5432 NAME --key-file FILE
surang reach NAME LOCAL_PORT --key-file FILE
surang up [FILE]
surang check [FILE]
```

Every client command takes `--relay HOST[:7000]` and `--ca FILE`. Flags win over the environment (`SURANG_RELAY`,
`SURANG_TOKEN`, `SURANG_CA`), which wins over `surang.toml` (`./surang.toml`, then `~/.config/surang/surang.toml`).
A target is `PORT` or `HOST:PORT`. Exit codes: 0 stopped by the user, 1 refused or failed, 2 bad usage.

The relay prints `relay ready` on stderr once it accepts links. A client prints one line per tunnel:
`https://demo.tunnel.example.com -> localhost:3000`. On `SIGHUP`-free systems the relay notices changed certificate files by
itself, checking their contents once a minute, without dropping links.

```toml
relay = "tunnel.example.com"
token_file = "~/.config/surang/token"

[tunnel.demo]
http = 3000

[tunnel.ssh]
tcp = 22
port = 20001

[tunnel.game]
udp = 9000
port = 20002
allow = ["203.0.113.0/24"]
limit = "5MB"
```

## Entry points

`main` parses arguments and calls one of these. Both run until a signal or a fatal error and answer the exit code.

```blood
namespace surang.relay
pub struct Options {
    pub domain: str
    pub token: str
    pub link: std.sys.SocketAddr
    pub cert: str
    pub key: str
    pub http: Option<std.sys.SocketAddr>
    pub https: Option<std.sys.SocketAddr>
    pub behind_proxy: bool
    pub first_port: u16
    pub last_port: u16
    pub status: Option<std.sys.SocketAddr>
    pub max_streams: u64
}
pub fn run(options: Options) -> u8

namespace surang.client
pub struct Tunnel { pub spec: surang.wire.Spec, pub target_host: str, pub target_port: u16 }
pub struct Reach { pub name: str, pub key: str, pub local_port: u16 }
pub struct Options {
    pub relay_host: str
    pub relay_port: u16
    pub ca: Option<str>
    pub token: str
    pub tunnels: Vec<Tunnel>
    pub reaches: Vec<Reach>
    pub inspect: Option<u16>
}
pub fn run(options: Options) -> u8
```

`cert`, `key` and `ca` are file paths. Without `http` and `https` addresses the relay serves TCP, UDP and private tunnels only.
HTTP addresses are announced as `https://` when `https` is set or `behind_proxy` is on, `http://` otherwise.
A client whose `Spec` has a `flaw` says so and exits 2 before it dials.
