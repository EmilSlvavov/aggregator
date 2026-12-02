# Aggregator server

Self-hosted backend for the AI information aggregator. Everything runs in Docker on
your Ubuntu 22.04 server (home, VPS or any other network); the AI runs on your **Claude Pro subscription** through
the official Claude Code CLI (no API key, no per-call cost).

```
phone ──Tailscale──► api (FastAPI) ──► Postgres ◄── worker ──► claude -p (Haiku → Sonnet)
                                          ▲
                                       backup (daily pg_dump → ./backups)
```

| Container | Job |
|---|---|
| `db` | Postgres 16 + pgvector, data in a Docker volume |
| `tailscale` | Puts the API on your private Tailscale network (no router ports opened) |
| `api` | HTTP API for the Android app (`X-API-Key` protected) |
| `worker` | Takes queued items one at a time: Haiku triage → Sonnet extraction for relevant ones |
| `backup` | Daily database dumps into `./backups` (14 days / 4 weeks / 6 months kept) |

All containers restart automatically after crashes and reboots.

## Requirements

- Ubuntu 22.04, x64 or ARM64, **4 GB RAM or more** (Claude Code's minimum)
- A Claude Pro (or higher) subscription
- A free Tailscale account, with the Tailscale app on your phone
- `sudo` on the server (to install Docker)

## Network

The server does **not** need to be on the same network as your phone. Tailscale connects
phone and server directly over the internet, through NAT and firewalls, with no ports opened.

- Nothing is exposed publicly: the API listens only on the Tailscale network and on `127.0.0.1`.
  Don't open port 8000 in the server's firewall.
- The server only needs outgoing internet: HTTPS (443) for Claude, Google and Tailscale, plus
  UDP 41641 for direct Tailscale connections (without it Tailscale falls back to its relays over 443).
- If the host doesn't allow `/dev/net/tun` (some containers/VPS types), set `TS_USERSPACE=true`
  in `.env` and remove the `devices` and `cap_add` lines from the `tailscale` service.
- If the server is in a network you don't control (university, employer), check that running
  a VPN client like Tailscale there is allowed.

## Setup (once)

**1. Copy this folder to the server** (e.g. `scp -r aggregator-server user@server:~/`), then:

```bash
cd ~/aggregator-server
chmod +x setup.sh update.sh
./setup.sh
```

The first run installs Docker and asks you to log out and back in. Run `./setup.sh` again
afterwards; it creates `.env` with random passwords and tells you what is still missing.

**2. Claude subscription token.** On any computer with Claude Code installed (your Windows PC works):

```bash
claude setup-token
```

Sign in with your Claude account. It prints a token valid for one year. Put it in `.env`:
`CLAUDE_CODE_OAUTH_TOKEN=...`. (Set a reminder to renew it in a year.)

**3. Tailscale key.** At https://login.tailscale.com/admin/settings/keys create an auth key
and put it in `.env`: `TS_AUTHKEY=...`. After the first start you can delete it from `.env`.
In the Tailscale admin console, open the `aggregator` machine and choose **Disable key expiry**
so it never logs out.

**4. Start:** `./setup.sh`

**5. Check it works:**

```bash
docker compose ps                                        # all "running"/"healthy"
curl http://127.0.0.1:8000/health                        # {"status":"ok"}
docker compose run --rm worker python -m app.check_claude   # one real Claude triage + extraction
```

From your phone (with Tailscale on): `http://aggregator:8000/health`.

## Looking at the results

`view.py` shows the two views from the server terminal (no token juggling needed):

```bash
python3 view.py sources        # ids, enabled, last run
python3 view.py enable 1       # opt a chat in
python3 view.py summary 1      # AI summary view (relevant items, structured)
python3 view.py raw 1          # raw view: every message + the AI's verdict and reason
python3 view.py test 1         # inject 4 sample messages (2 relevant, 2 chatter)
python3 view.py queue          # AI job queue
```

## Day to day

| Task | Command |
|---|---|
| See logs | `docker compose logs -f worker` |
| Update Claude Code and everything else | `./update.sh` |
| Stop / start | `docker compose down` / `docker compose up -d` |
| API token for the app | `grep APP_API_TOKEN .env` |
| Restore a backup | `gunzip -c backups/daily/<file>.sql.gz \| docker compose exec -T db psql -U aggregator aggregator` |

Optional: add `0 4 * * 0 cd ~/aggregator-server && ./update.sh` to `crontab -e` for weekly automatic updates.

## API (for the Android app)

All endpoints except `/health` need the header `X-API-Key: <APP_API_TOKEN>`.
Interactive docs: `http://aggregator:8000/docs`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/sources` | List sources, status, last run |
| POST | `/sources` | Add a source (`kind`, `external_ref`, `name`, `enabled`, `interest_profile`) |
| PATCH | `/sources/{id}` | Enable/disable, edit name or interest profile |
| DELETE | `/sources/{id}` | Remove a source and all its data |
| POST | `/ingest` | Submit one collected item (e.g. a Messenger notification) |
| GET | `/sources/{id}/items?relevant_only=true` | Raw items + AI triage + extracted summary |
| GET | `/jobs/stats` | Queue status |

**Opt-in is enforced here:** an item from an unknown source registers the source as
*disabled* and its content is dropped. Nothing is stored or analysed until you enable it.

Try it from the server:

```bash
TOKEN=$(grep APP_API_TOKEN .env | cut -d= -f2)
curl -s -X POST http://127.0.0.1:8000/sources -H "X-API-Key: $TOKEN" -H 'Content-Type: application/json' \
  -d '{"kind":"messenger","external_ref":"University Group","name":"Messenger – University Group","enabled":true}'
curl -s -X POST http://127.0.0.1:8000/ingest -H "X-API-Key: $TOKEN" -H 'Content-Type: application/json' \
  -d '{"source_kind":"messenger","source_ref":"University Group","external_id":"test-1","author":"Maria","body":"Databases exam moved to Dec 17, room 204"}'
sleep 60; curl -s "http://127.0.0.1:8000/sources/1/items" -H "X-API-Key: $TOKEN"
```

## How the subscription is used

- The worker runs the unmodified `claude` CLI in print mode with **all tools disabled**:
  Claude only reads the item text and returns JSON. Scraped text can't make it run commands.
- One job at a time. Triage uses Haiku (light on your Pro limits); only relevant items go to Sonnet.
- When your 5-hour usage limit is reached, jobs wait 30 minutes and retry automatically.
  Nothing is lost; analysis is just delayed.
- Models are set in `.env` (`TRIAGE_MODEL`, `EXTRACT_MODEL`).
- All Claude calls are in `app/claude_runner.py`, so switching to an API key later is a one-file change.

## Integrations (v0.3)

Push notifications (Firebase), Google Classroom + Gmail trigger, link exploration and
cross-source matching. Setup steps are in the [repository README](../README.md).
Optional secrets live in `secrets/` (`google-services.json`, `service-account.json`) and
`.env` (`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GITHUB_TOKEN`); every integration
switches itself off when its config is missing.
