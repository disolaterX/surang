<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/surang-dark.svg">
    <img src="docs/assets/surang-light.svg" alt="surang" width="300">
  </picture>
</p>

<p align="center">Put a port on your machine on the internet, through a server you own.</p>

```
$ surang http 3000 demo
https://demo.tunnel.example.com -> localhost:3000
```

<p align="center">
  <a href="https://surang.disolaterx.com/#film"><img src="docs/assets/film.webp" alt="A three-unit server on a gold background, with the words: Through your own server" width="720"></a>
  <br><a href="https://surang.disolaterx.com/#film">Watch the film, 32 seconds</a>
</p>

*Surang* (सुरंग) is Hindi for tunnel. It is one small program for both ends: run `surang relay` on a server, and
`surang http`, `tcp` or `udp` next to whatever you want to show. No account, no third party, no limits but your own.

> [!WARNING]
> Version 0.1. It is written in [Blood](https://github.com/anomalyco/blood), a language that is itself pre-alpha, and
> nobody has audited either. Use it for development, demos and your own machines first.

## What it does

| | |
| --- | --- |
| **HTTP and HTTPS** | A subdomain per tunnel, WebSockets, streaming, passwords, `Host` rewriting |
| **TCP** | A public port for SSH, databases, game servers, anything |
| **UDP** | Packets keep their edges, every visitor gets their own local socket |
| **Private** | A port only someone with the key can reach, never open to the internet |
| **Sharing** | Several clients behind one address, a dead one is skipped |
| **Limits** | Allow lists by address, speed limits per tunnel |
| **Inspector** | See and replay requests on a local page: `--inspect 4040` |
| **Always on** | Reconnects by itself and gets the same address back |
| **Status** | A page, JSON and Prometheus metrics on the relay |

The link between client and relay is one TLS 1.3 connection. The client always checks the relay's certificate, and
there is no switch to turn that off.

## Install

On your machine, macOS 15 or Linux with glibc 2.34 and newer. Run it again to update:

```
curl -fsSL https://surang.disolaterx.com/install.sh | sh
```

On a server that already runs nginx, once [the domain and certificate](https://surang.disolaterx.com/docs.html#server)
are there. This prints every change; leave out `--dry-run` to make them:

```
curl -fsSL https://surang.disolaterx.com/server.sh | sudo bash -s -- --domain tunnel.example.com --dry-run
```

The scripts check each download against its checksum. The programs are also in the
[releases](https://github.com/disolaterX/surang/releases). To build it yourself, get
[Blood](https://github.com/anomalyco/blood) 0.0.28 and run `blood build --release -o surang`.

## Remove

From your machine. Your settings stay, unless you end the line with `| sh -s -- --all`:

```
curl -fsSL https://surang.disolaterx.com/uninstall.sh | sh
```

From the server, everything the install added and nothing else. Add `--dry-run` to look first:

```
curl -fsSL https://surang.disolaterx.com/server.sh | sudo bash -s -- uninstall
```

Remove it from the server before you delete the certificate: nginx does not start with a site whose certificate is gone.

## Set up

### The server

You need a domain with two DNS records, `tunnel.example.com` and `*.tunnel.example.com`, both pointing at the server,
and a certificate that covers both names. Open port 7000 for clients, 80 and 443 for visitors, and 20000 to 20099 (TCP
and UDP) for the tunnels that need a port of their own.

```
surang token > token && chmod 600 token
surang relay --domain tunnel.example.com --cert fullchain.pem --key privkey.pem --token-file token \
  --http 0.0.0.0:80 --https 0.0.0.0:443
```

If nginx already has ports 80 and 443, `server.sh` above puts surang behind it as a systemd service instead.

### Your machine

Copy the token over, then put this in `~/.config/surang/surang.toml`:

```toml
relay = "tunnel.example.com"
token_file = "~/.config/surang/token"
```

## Use

```
surang http 3000 demo                       https://demo.tunnel.example.com
surang http 3000 demo --inspect 4040        see and replay requests on http://localhost:4040
surang tcp 22                               a public port for SSH
surang udp 9000 20002                       public UDP port 20002
surang private 5432 db --key-file db.key    a database only your team can reach
surang reach db 5432 --key-file db.key      and how they reach it
```

`surang up` starts every tunnel that `surang.toml` lists, and `surang check` says what that would be:

```toml
[tunnel.demo]
http = 3000

[tunnel.game]
udp = 9000
port = 20002
allow = ["203.0.113.0/24"]
limit = "5MB"
```

`surang help COMMAND` lists the options.

## Good to know

- A name or port is held for two minutes after its client is gone, then anyone with the token can take it.
- Everyone with the token can open tunnels. There is one token per relay.
- `--login-file` names a file that holds `USER:PASSWORD` and that only you can read, like the token and the keys. After
  ten wrong passwords in a minute an address has to wait for that minute to end.
- Visitors to TCP and UDP tunnels are not encrypted by surang between them and the relay. HTTPS is.

## Compared with others

| | surang | [ngrok](https://ngrok.com) free | ngrok pay-as-you-go | [frp](https://github.com/fatedier/frp) |
| --- | --- | --- | --- | --- |
| Runs on | your server | their service | their service | your server |
| Price | your server's | $0 | from $20 a month | your server's |
| Traffic | your server's | 1 GB a month | 5 GB, then $0.10 a GB | your server's |
| Tunnels at once | 256 per client | 3 | no limit | no limit |
| Your own domain | yes | no | yes | yes |
| Warning page for web visitors | no | yes | no | no |
| TCP | yes | after adding a card | yes | yes |
| UDP | yes | no | no | yes |
| OAuth login for visitors | no | 3 people a month | yes | no |
| Someone else keeps it running | no | yes | yes | no |

ngrok's numbers are from its [pricing](https://ngrok.com/pricing) and
[limits](https://ngrok.com/docs/pricing-limits/free-plan-limits) pages on 31 December 2026. Choose ngrok if you do not
want to look after a server.

Speed against the two that run on your own server, both ends on one machine, higher is better in the first four rows:

| | surang | frp 0.73.0 | hemo 0.2.0, not encrypted |
| --- | ---: | ---: | ---: |
| Requests a second, 64 connections | 128,424 | 40,438 | 91,067 |
| One download, MB/s | 1,805 | 1,489 | 4,744 |
| One download with 60 ms of delay, MB/s | 52 | 60 | 60 |
| UDP packets a second | 228,847 | 45,133 | – |
| Peak memory, server and client, MB | 9.9 + 7.6 | 51.6 + 35.1 | 33.9 + 2.3 |

`bench/run.py` measures this again. Other work on the machine can double or halve a number, so compare only within one run.

## Working on it

```
blood check && blood lint && blood test     the checks
python3 tests/smoke.py ./surang             the whole program, both ends
lab/run.sh test                             the same on Linux, in Docker
```

[docs/design.md](docs/design.md) describes the protocol and how the parts fit.

## Thanks

[hemo](https://github.com/KartikLabhshetwar/hemo) showed that a tunnel in Blood can be tiny and fast, and
[frp](https://github.com/fatedier/frp) showed what people need from one. surang is written from scratch and shares no
code with either.

## Licence

[MIT](LICENSE)
