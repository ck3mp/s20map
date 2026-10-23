# s20map

Self-hosted floor-map editor for the SwitchBot S20 robot vacuum. It talks to SwitchBot's
cloud the same way the official app does, so you can view the map on a big screen, rename
rooms and draw no-go / no-mop zones from a laptop. Runs as a small container.

> This uses SwitchBot's **internal** app API, not the public OpenAPI. It can break when
> SwitchBot changes their app. Every write backs up the live file first, and nothing is
> sent to the robot until you press Save. The protocol is documented in
> [docs/protocol.md](docs/protocol.md).

## What it does

- Shows the robot's own occupancy grid with rooms, names, dock, last cleaning path and zones.
- Renames rooms.
- Adds, moves, resizes and deletes no-go and no-mop zones (axis-aligned rectangles).
- Merges adjacent rooms and splits a room along a line you draw; the robot computes the outlines.
- Merges every room into one, so a map with poor automatic rooms can be re-cut by hand.
- Rotates the map display in 90° steps, the same setting the app changes.
- Keeps a backup of the labels / markers file before every write, with one-click restore.
- Refuses to overwrite a map that changed in the cloud since you loaded it.

Merging or splitting can change room ids (a split keeps one id and creates a new one). The
SwitchBot app resets per-room cleaning schedules for the map after such edits; this tool
does not touch schedules, so check any room-based schedule in the app afterwards.

## Deploy with docker compose

Requirements: Docker with compose v2, your SwitchBot app login, and the vacuum already
mapped in the app.

```bash
git clone https://github.com/ck3mp/s20map && cd s20map
cp .env.example .env                       # set SWITCHBOT_USERNAME and APP_AUTH_USER
printf '%s' 'your SwitchBot password' > secrets/switchbot_password.txt
printf '%s' 'a password for the web UI' > secrets/app_password.txt
chmod 600 secrets/*.txt
docker compose up -d                       # pulls ghcr.io/ck3mp/s20map:latest
docker compose logs -f                     # wait for "logged in to SwitchBot"
```

Open `http://127.0.0.1:8080` and sign in with `APP_AUTH_USER` and the UI password.

### Configuration

All configuration is environment variables. Non-secret values live in `.env`; secrets are
files under `secrets/` mounted by compose (any secret also accepts a `*_FILE` path).

| Variable | Default | Meaning |
|---|---|---|
| `SWITCHBOT_USERNAME` | required | SwitchBot account email |
| `SWITCHBOT_PASSWORD` / `SWITCHBOT_PASSWORD_FILE` | required | account password (compose uses the file) |
| `S20_DEVICE_MAC` | auto | pick the vacuum when the account has several |
| `APP_AUTH_USER` | required | basic-auth user for the web UI |
| `APP_AUTH_PASSWORD` / `_FILE` | required | basic-auth password, plain text |
| `APP_AUTH_PASSWORD_HASH` / `_FILE` | | bcrypt hash instead of a plain password (`docker compose run --rm s20map hash`) |
| `APP_AUTH_DISABLED` | `false` | explicit opt-out for LAN-only setups |
| `APP_BIND` / `APP_PORT` | `127.0.0.1` / `8080` | host interface and port compose publishes |
| `APP_ROOT_PATH` | | sub-path when served behind a proxy, e.g. `/s20map` |
| `APP_FORWARDED_ALLOW_IPS` | `127.0.0.1` | proxies trusted to set `X-Forwarded-*` |
| `APP_LOG_LEVEL` | `info` | uvicorn / app log level |
| `MAP_CACHE_TTL` | `60` | seconds to cache the map between cloud reads |
| `DATA_DIR` | `/data` | session cache and backups (a named volume in compose) |
| `S20MAP_IMAGE` / `S20MAP_TAG` | `ghcr.io/ck3mp/s20map` / `latest` | image to run |

### Put TLS in front

The container binds to localhost by default. Terminate TLS on the same host; with Caddy:

```
s20map.example.com {
    reverse_proxy 127.0.0.1:8080
}
```

Basic auth over plain HTTP sends your UI password in the clear, so only set
`APP_BIND=0.0.0.0` on a network you trust.

### Operate

```bash
docker compose pull && docker compose up -d        # update
docker compose exec s20map ls /data/backups        # backups taken before each write
docker run --rm -v s20map_s20map-data:/data -v "$PWD":/out alpine tar czf /out/s20map-data.tgz /data
```

The container runs as an unprivileged user on a read-only root filesystem with all
capabilities dropped. The only writable paths are `/data` and `/tmp`.

### Security notes

- The app holds your SwitchBot account password. That account's device shadow exposes
  your Wi-Fi password in plain text, so treat the SwitchBot password with the same care.
- The app never logs tokens, passwords or the device shadow.
- Protect the UI: it can change what your robot does.

## Develop

```bash
uv sync                                # .venv with runtime + dev dependencies
cp .env.example .env                   # add SWITCHBOT_PASSWORD and APP_AUTH_PASSWORD for local runs
uv run pytest                          # unit tests, no network
uv run s20map                          # http://127.0.0.1:8080
uv run python tools/dump_map.py        # pull the live map package into map_dump/
uv run python tools/render_map.py      # render it from the raw files
uv run python tools/edit_map.py show   # rooms, zones, version from the cloud
uv run python tools/fetch_bundle.py    # download the app's Sweeper bundle for protocol work
docker build -t s20map:dev .           # local image; CI publishes multi-arch to GHCR
```

Layout: `src/s20map/` (package: `switchbot/` cloud client and S3 access, `mapdata.py`
parsing and transforms, `service.py` caching, backups and writes, `api.py`, `auth.py`,
`static/` the UI), `tests/`, `tools/` CLI wrappers, `docs/protocol.md`.
