# Aggregator

Personal AI information aggregator: an Android app captures chat messages (Messenger, WhatsApp,
Telegram, Viber) and a self-hosted server pulls Google Classroom. Claude, running on your Pro
subscription, filters and summarises everything, follows useful links, spots the same fact
across sources, and pushes a notification when something relevant appears.

| Folder | What |
|---|---|
| `aggregator-server/` | Docker stack for the Ubuntu server (API, AI worker, Postgres, Tailscale, backups) |
| `aggregator-android/` | The Android app (Kotlin, Jetpack Compose) |

Day-to-day details: [server README](aggregator-server/README.md), [app README](aggregator-android/README.md).

---

## Setup for v0.3 (push notifications, Classroom, link exploration, matching)

Link exploration and cross-source matching work with no setup. Push notifications and Classroom
need a free Google project (steps 1-2, done in the browser). Then one visit to the server (step 3).

### 1. Firebase (push notifications), about 5 min

1. Go to <https://console.firebase.google.com> → **Create a project** (any name, Analytics off).
2. On the project page click the **Android** icon to add an app:
   package name **`app.aggregator.listener`** → **Register app** → **Download google-services.json**.
   Skip the remaining SDK steps (the app gets this config from your server).
3. ⚙ **Project settings → Service accounts → Generate new private key**. Save the file as
   **`service-account.json`**.

Keep both files for step 3. `service-account.json` is a secret: don't share or commit it.

### 2. Google Cloud (Classroom + Gmail trigger), about 10 min

Use the **same project** at <https://console.cloud.google.com> (pick it in the top bar).

1. **APIs & Services → Library**: enable **Google Classroom API** and **Gmail API**.
2. **Google Auth Platform → Branding**: app name (e.g. "Aggregator"), your email as support and
   developer contact. **Audience**: *External*, then **Publish app** (status *In production*;
   in *Testing* Google logs you out every 7 days). Google will show an "unverified app" warning
   at sign-in; that's expected for a personal app.
3. **Clients → Create client → Web application** (name "aggregator-server") → **Create**.
   Copy the **Client ID** and **Client secret** for step 3.
4. **Clients → Create client → Android**: package **`app.aggregator.listener`**,
   SHA-1 **`B0:17:BC:D1:34:8F:55:57:B4:42:90:2E:9C:4A:8C:6F:A0:BB:7A:5A`**
   (the debug key this app is built with) → **Create**. Nothing to copy.

> If signing in later says *"Access blocked: … your administrator"*, your university blocks
> third-party apps on its Google accounts. That can only be changed by the university's admin.

### 3. Server: move to the Git repo and update (one visit)

On the server:

```bash
# a) A read-only key so the server can pull this private repo
ssh-keygen -t ed25519 -f ~/.ssh/aggregator_deploy -N "" -C aggregator-server
cat ~/.ssh/aggregator_deploy.pub
```

Add that line on GitHub at <https://github.com/EmilSlvavov/aggregator/settings/keys/new>
(title "server", leave "Allow write access" off). Then:

```bash
# b) Clone
GIT_SSH_COMMAND="ssh -i ~/.ssh/aggregator_deploy -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new" \
  git clone git@github.com:EmilSlvavov/aggregator.git ~/aggregator
cd ~/aggregator && git config core.sshCommand "ssh -i ~/.ssh/aggregator_deploy -o IdentitiesOnly=yes"

# c) Stop the old copy and bring over its settings and backups (data volumes are kept)
cd ~/aggregator-server && docker compose down
cp ~/aggregator-server/.env ~/aggregator/aggregator-server/
mv ~/aggregator-server/backups ~/aggregator/aggregator-server/
mkdir -p ~/aggregator/aggregator-server/secrets
```

Copy the two files from step 1 into `~/aggregator/aggregator-server/secrets/`, e.g. from your PC:

```powershell
scp "$env:USERPROFILE\Downloads\google-services.json" "$env:USERPROFILE\Downloads\service-account.json" USER@SERVER:~/aggregator/aggregator-server/secrets/
```

Add the Google client from step 2 to `~/aggregator/aggregator-server/.env`
(`nano ~/aggregator/aggregator-server/.env`):

```
GOOGLE_CLIENT_ID=....apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=....
GITHUB_TOKEN=            # optional, see below
```

```bash
# d) Build and start the new version
cd ~/aggregator/aggregator-server && ./update.sh
docker compose logs --tail 20 worker   # should end with "google=True, push=True"
```

The old `~/aggregator-server` folder can be deleted once everything works. From now on,
updating is always: `cd ~/aggregator/aggregator-server && ./update.sh`.

Optional GitHub token (5,000 instead of 60 GitHub requests/hour for link exploration):
GitHub → Settings → Developer settings → Fine-grained tokens → generate with **no** permissions
(public repositories only) → put it in `.env` as `GITHUB_TOKEN`, then `./update.sh`.

**Server resources:** the matching model adds ~300-500 MB RAM and ~300 MB disk (downloaded
once on first use). Check with `free -h`; 4 GB+ total is recommended.

### 4. Phone

1. **Settings → Push notifications → Enable & test**: a test notification should arrive.
2. **Sources → + Add → Connect Google account** → pick your university account → allow
   (Advanced → continue past the unverified warning). Tick your courses → **Add selected**.
3. **Settings → AI agent**: link depth, links per item, allowed sites, Classroom check interval.

## Websites (v0.4)

**Sources → + Add → Website**: enter an address (e.g. `uni-plovdiv.bg`) and, optionally, what to look for.

- **Checked by the server** when the site allows it: every 3 hours (setting `website_poll_hours`) via
  its RSS feed / news list. New posts and up to 3 attached PDFs per post are read and go through the AI.
- **Checked from the phone** when the site blocks automated visitors (e.g. a Cloudflare bot check, as on
  fmi-plovdiv.org): open the source and tap **Check (opens site)**. The page opens in the app in front of
  you (if the site shows a box, you tick it), and the app sends the news page and each new post to the server.
  Nothing tries to get around the site's protection.
- **First check**: posts from the last `website_backfill_days` (default 120) are pre-filtered by headline
  in one AI call; the best ≤25 are read in full, the rest are listed as skipped (visible in Raw).
- Known sites have adapters in `aggregator-server/app/websites.py` (`uni-plovdiv.bg`, `fmi-plovdiv.org`);
  other sites use a generic one (RSS if advertised, else headline links).

**Notifications are grouped**: up to 3 fresh items are pushed one by one (after a quiet minute); more
arrive as one summary ("5 new items"). Imports and posts older than 3 days become a single
"Imported N older items" push once the import has been quiet for 10 minutes.

## Deleting items (v0.4.2)

- **Swipe** an item (summary or raw message) left or right to delete it; **Undo** shows for a few seconds.
- **Hold** an item to start selecting: tap more, or **All**, then **Delete** (or **Copy** the text).
- **Clear all** in a source's top bar deletes everything collected from that source; **Settings → Collected
  data → Delete all collected items** does it for all sources. Sources and settings stay.

A deleted item disappears at once and is purged from the database about a minute later (with its
summaries, explored links, matches and pending push). A tiny tombstone (source, id, text hash) keeps it from
being collected again by the next Classroom or website check, or by a chat notification that re-posts older
messages. Tombstones are pruned after a year.

## Searching a source (v0.5.1)

Each source has a **search box** under the AI summary / Raw messages tabs. Type words: an item is shown
when it contains all of them, upper or lower case, Cyrillic included. Put a phrase in quotes ("room 204")
to keep the words together and in order. The search runs on the server over everything stored, not just
the items loaded on screen.

- **AI summary** searches the summaries, the original messages and the full text of explored pages.
  A match the card doesn't show (inside a page, or in the original message) appears as a
  "Found in …" line with the surrounding text.
- **Raw messages** searches the messages and their authors, including messages the AI skipped.

Matches are highlighted. While a search is on, **Clear all** is hidden; to delete just the results,
hold one, tap **All**, then **Delete**.

## Opening the original (v0.5.3)

**Tap** an item in AI summary or Raw messages (the "↗ Open …" line at the bottom says where it goes):

- **Google Classroom**: that announcement, assignment or material (a grade opens your submission), in the
  Classroom app if installed, else the browser.
- **Website**: that exact post.
- **Messenger / WhatsApp / Telegram / Viber**: that chat. These apps have no link to a conversation, so the
  app reuses the chat's own notification tap action, which Android keeps only until the phone restarts.
  After a restart a chat opens directly again once it has shown a notification (ones still on screen
  count at once); until then the tap opens the app at its chat list and says so.

Links inside a card (explored pages, links from the post) still open on their own when tapped.

## Several people on one server (v0.5)

Each person has their own token and sees only their own chats, courses, websites, Google account,
notifications, settings and AI usage. The same group chat, course or website can be followed by
two people; each gets their own copy. Matching only links facts within one person's items.

**After updating:** everything collected so far belongs to you (the *owner*), and your phone keeps
using the same token (`APP_API_TOKEN` in `.env`).

### Add a friend (invite link, v0.5.2)

The server stays reachable only through Tailscale; the invite just does the typing for you.

1. **Once:** Tailscale admin console → **Machines → aggregator → ⋯ → Share** → copy the share link.
   (They can reach only that machine.) Make sure **Settings → Server** in your app uses the server's
   **100.x address**: Tailscale names don't work for people you share with.
2. **Your app → Settings → People → Invite someone**: their name, weekly AI share (default 10%), and
   the Tailscale share link (remembered for next time) → **Create & share** → send it in any chat,
   together with the APK.
3. **Their phone:** install Tailscale, sign in and accept the share link; install the APK; with
   Tailscale on, open the invite link → **Open in the Aggregator app** → **Join**. The app checks the
   connection, turns on uploads and push notifications. If the link doesn't open the app, they copy
   the whole message and tap **Settings → Server → Paste invite**.
4. They grant notification access (Settings → Setup) and add their own sources and Google account.

The invite link only works with Tailscale on (it points at the server's 100.x address), and the token
is after `#` in the link, which the browser never sends anywhere. **People** in your app also shows
everyone's week, changes a weekly share, makes a **New invite** (the old link stops working) and
removes a person with all of their data. The command line below does the same on the server.

### Weekly AI share

Everyone's AI runs on the owner's Claude plan. A new user gets a weekly share of
**10% of the estimated weekly limit** (`CLAUDE_WEEKLY_LIMIT_USD`, default $50 API-equivalent, so $5).
Anthropic doesn't publish the real limit; adjust the estimate in `.env` if you learn better, and set
`AI_WEEK_RESET` to when your Claude weekly limit resets (Claude → Settings → Usage).

When a share is used up, that person gets one push: **"AI paused until Mon 00:00"**. Their messages,
posts and grades keep being collected and are readable in the app; the AI work waits and runs after
the reset (an older backlog becomes one "Imported N older items" push). Others are not affected.
**Settings → AI usage** shows your share; the owner also sees everyone's week.

**Parallel AI calls.** The worker runs `AI_PARALLEL` Claude calls at once (default 2, max 8; set it in
`.env`, then `./update.sh`). Free slots go to people in turn, so one person's big import can't take
them all, and messages from one chat are still analysed in order so replies keep their context.
More slots finish a backlog sooner but don't use less of the plan: they use up the 5-hour window
faster, and each call is a process with a few hundred MB of memory. When Claude's usage limit is hit,
all AI work pauses for 30 minutes and then resumes.

```bash
docker compose exec api python -m app.users list               # people, phones, this week's AI use
docker compose exec api python -m app.users cap ana 15         # change the share (percent); "off" = no cap
docker compose exec api python -m app.users token ana          # new token; the old one stops working
docker compose exec api python -m app.users remove ana --yes   # delete ana and all of ana's data
```

If a phone switches to another person's token, tap **Push notifications → Enable & test** again so
pushes go to the new person. The server owner can technically read everything stored on the server.

## How the pieces fit

```
Phone ─ notification listener ─► /ingest ┐
Google Classroom ◄── every 15 min / on Classroom email (Gmail, ~2 min) ── worker (I/O lane)
                                          ▼
                         Postgres (raw items, versions, provenance)
                                          ▼
              worker (AI lane, Claude Pro): Haiku triage → Sonnet extraction
                 ├─ matching: local multilingual embeddings → Haiku "same fact?" check
                 ├─ link exploration: GitHub API / public web (safe fetch) → Sonnet summary
                 └─ push: Firebase Cloud Messaging → phone notification → tap opens the source
```
