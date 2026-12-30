<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/surang-dark.svg">
    <img src="assets/surang-light.svg" alt="surang" width="300">
  </picture>
</p>

<p align="center">Put a port on your machine on the internet, through a server you own.</p>

```
$ surang http 3000 demo
https://demo.tunnel.example.com -> localhost:3000
```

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

## Thanks

[hemo](https://github.com/KartikLabhshetwar/hemo) showed that a tunnel in Blood can be tiny and fast, and
[frp](https://github.com/fatedier/frp) showed what people need from one. surang is written from scratch and shares no
code with either.

## Licence

[MIT](LICENSE)
