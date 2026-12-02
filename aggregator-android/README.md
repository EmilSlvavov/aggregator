# Aggregator Listener (prototype)

Android app that captures chat messages from **Messenger, WhatsApp, Telegram and Viber**
notifications and (optionally) sends them to your aggregator server for AI analysis.

Goal of this prototype: find out exactly what your phone captures before building the full app.

## Install

1. Copy `AggregatorListener-debug.apk` to your phone and open it (allow "Install unknown apps"),
   or with USB debugging on: `adb install -r AggregatorListener-debug.apk`.
2. Open the app → **Grant access** → enable *Aggregator Listener* under Notification access.
3. **Battery settings** → find the app → set to *Unrestricted* / *Don't optimise*.
4. Keep the chats you care about **unmuted in Messenger**. If they are noisy, silence them in
   Android's notification settings for Messenger instead; muted chats send no notification
   and can't be captured.

Every captured message appears in the list right away (stored only on the phone).

## Connect to the server (optional)

1. Install Tailscale on the phone and sign in with the same account as the server.
2. In the app: Server URL `http://aggregator:8000`, API token = `APP_API_TOKEN` from the server's `.env`.
3. **Save & test**, then turn on **Upload to server**.

The first message from each chat registers that chat on the server as **disabled**
(shown as `SKIPPED · ignored`). Opt in from the **Sources** tab:

- **Sources tab:** every chat and course the server knows, split into *Monitored* and *Waiting for
  your opt-in*. Flip the switch to start or stop collecting. **+ Add** connects Google and lets you
  tick Classroom courses.
- **Tap a source:** edit *what the AI looks for*, "Check now" (courses), remove it, and switch
  between **AI summary** (structured cards with deadline, links, explored-link summaries and
  "also reported in…" matches) and **Raw messages** (every stored item with the AI's verdict).
- **Settings tab:** permissions, server, push notifications, AI agent options, local capture log.
- **Notifications:** tapping one opens the source it came from.

From then on new messages from that chat show `SENT · queued` and get analysed.

Upload states: `PENDING` (waiting / upload off), `SENT` (stored and queued for AI),
`SKIPPED` (chat not enabled, or duplicate), `ERROR` (server rejected it).

## What to check during the test

- Are group names and sender names correct for your university group?
- Are long messages complete, or cut off?
- Do links come through as text?
- Is anything missed when the phone has been idle for hours (Doze)?

## Build from source

Needs the Android SDK (compileSdk 37) and Android Studio's JDK:

```powershell
$env:JAVA_HOME="C:\Program Files\Android\Android Studio\jbr"; .\gradlew.bat assembleDebug
```
