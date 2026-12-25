# Keep aria2c and validate HTTP/HTTPS trackers and web seeds via a loopback proxy

Many public torrents (such as Ubuntu, Debian, and Internet Archive releases) rely on HTTP/HTTPS trackers and web seeds (`url-list` / `ws=`), but letting `aria2c` dial HTTP(S) directly bypasses TGDrive's SSRF and redirect-to-private-IP checks. TGDrive keeps `aria2c` as its isolated torrent subprocess and routes its `--http-proxy` / `--https-proxy` traffic through a small loopback Python HTTP/`CONNECT` proxy that validates every resolved IP and redirect hop against `address_is_forbidden()`. UDP trackers (pre-resolved and IP-pinned), IPv4 DHT, and peer-to-peer traffic stay direct.

## Considered Options

- Switch to `python-libtorrent` (C++/Boost): adds native `ssrf_mitigation` and BitTorrent v2-only support, but brings heavy Python 3.14 and ARM64 wheel packaging risk and runs in-process where a C++ crash takes down the FastAPI server.
- Keep UDP-only trackers + IPv4 DHT and strip HTTP/HTTPS trackers and web seeds: simpler, but degrades peer discovery on HTTP-tracker-only public torrents and breaks low-seed web-seed torrents (for example, Internet Archive).
- Allow `aria2c` to contact HTTP/HTTPS trackers directly without a proxy: exposes the server's loopback, LAN, and cloud metadata endpoints to malicious torrent tracker or web-seed redirects and DNS rebinding.

## Consequences

- BitTorrent v1 and hybrid (v1 metadata) torrents work across UDP trackers, HTTP/HTTPS trackers, IPv4 DHT, and HTTP/HTTPS web seeds with post-DNS, redirect-safe private-IP blocking.
- BitTorrent v2-only torrents and IPv6 remain unsupported in v2.3 and stay documented in `docs/formats.md`.
- Zero new runtime binary or C++ build dependencies are added (`aria2` remains a single Debian package on AMD64 and ARM64).
- Web servers rarely host BitTorrent padding files, but `aria2c` needs their bytes to verify the last piece of the preceding file. When a torrent has web seeds, the proxy answers those files with zeros itself, without network access.
