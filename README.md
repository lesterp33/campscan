# campscan.py

Checks ReserveCalifornia campsite availability by hitting the same undocumented
grid-search endpoint the website itself uses — the same one camply calls
internally. Unlike camply, this exposes the `Lock` field, which tells you when
a pending cancellation will become bookable (the lock icon you see on the site).

## Site statuses

| Status | Meaning |
|---|---|
| **OPEN** | Bookable right now |
| **PENDING UNLOCK** | A cancellation held until a specific timestamp; becomes bookable at 8am on the unlock date |
| **BOOKED** | Genuinely reserved, no unlock coming |
| **BLOCKED** | Closed by the park (maintenance/closure), not a guest booking |

Non-8am PENDING UNLOCKs are treated as BOOKED — experience shows these are
false positives that never actually open.

## Setup

```bash
pip install requests
```

Or into a virtualenv (recommended):

```bash
python -m venv .venv
source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install requests
```

## Configuration (config.json)

Notification credentials and enable/disable flags live in `config.json`,
not in the script, so the script can be safely checked into source control.

```bash
cp config.json.example config.json
```

Then fill in the values you want. All fields are optional — omit or leave
blank any target you don't use, and set its `_enabled` flag to `false` to
disable it without removing credentials.

```json
{
  "telegram_bot_token": "123456789:ABCdefGHIjklmNOPQrstUVwxyz",
  "telegram_chat_id":   "987654321",
  "telegram_enabled":   true,

  "discord_webhook_url":              "https://discord.com/api/webhooks/...",
  "discord_alerts_enabled":           true,

  "discord_daily_summary_webhook_url": "https://discord.com/api/webhooks/...",
  "discord_daily_summary_enabled":     true
}
```

`config.json` is gitignored. If it doesn't exist or has blank values the
script runs normally and prints results to the console only.

### Setting up Telegram

1. Message `@BotFather` in Telegram, send `/newbot`, follow the prompts.
   You'll receive a token like `123456789:ABCdefGHIjklmNOPQrstUVwxyz`.
2. Send your new bot any message (bots can't initiate conversations).
3. Visit `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` in a browser
   and look for `"chat":{"id": ...}` — that's your chat ID.

### Setting up Discord

Create an **Incoming Webhook** in each channel's settings
(Edit Channel → Integrations → Webhooks → New Webhook) and paste the full
URL into the corresponding config key.

- `discord_webhook_url` → your **campscan-alerts** channel
- `discord_daily_summary_webhook_url` → your **campscan-daily-summaries** channel

## Editing your search criteria

At the top of `campscan.py`:

**`FACILITIES`** — list of `(facility_id, label, premium_only, park_id)` tuples.
Add, remove, or comment out entries to change what gets checked.

```python
FACILITIES = [
    (447, "Crystal Cove SP — Moro Campground", False, 635),
    (665, "San Elijo SB — Middle Section",     True,  709),
    ...
]
```

- `facility_id` — the campground ID (the `🏕` number from the camply lookup below)
- `label` — display name used in console output and notifications
- `premium_only` — if `True`, only sites whose `Name` field contains "Premium"
  are reported. Overridable per-run with `--all-sites`.
- `park_id` — the recreation area ID (the `⛰` number); used to build the
  booking URL in notifications

**`SITE_NAMES_OF_INTEREST`** — optional list of specific site short-names
(e.g. `["12", "33"]`) to narrow results within any facility. Leave empty to
see every site. Note: site numbers can repeat across facilities, so if you
need to target one park specifically, comment out the others in `FACILITIES`.

**`ONLY_SHOW_ACTIONABLE`** — `True` (default) hides BOOKED/BLOCKED nights and
only prints OPEN/PENDING UNLOCK. Set `False` to see every night's status
(useful for debugging).

**`RENOTIFY_ON_STATUS_CHANGE`** — `True` (default) re-notifies when a site's
status changes after you've already been alerted (e.g. PENDING UNLOCK → OPEN).
`False` means each site/date combo is only ever notified about once.

## Running it

**Interactive one-shot** (prompts for dates):
```bash
python campscan.py
```

**Non-interactive one-shot:**
```bash
python campscan.py --start-date 08-01-2026 --end-date 08-08-2026
```

**Looping on an interval** (runs until Ctrl+C):
```bash
python campscan.py --start-date 08-01-2026 --end-date 08-08-2026 --scan-interval 120
```
`--scan-interval` is in **minutes**. Requires `--start-date`/`--end-date`
(no one's there to answer the interactive prompt every cycle).

### CLI flags

| Flag | Default | Description |
|---|---|---|
| `--start-date MM-DD-YYYY` | — | Start of date range. Must pair with `--end-date`. |
| `--end-date MM-DD-YYYY` | — | End of date range. Must pair with `--start-date`. |
| `--scan-interval N` | — | Re-run every N minutes. Requires both date flags. |
| `--weekends-only` | off | Only check Friday and Saturday nights. Weeknights are skipped and excluded from the scanned-night count. |
| `--all-sites` | off | Ignore each facility's `premium_only` flag and show all sites. |

## Notifications

Alerts fire whenever a genuinely new or changed hit is found. Both Telegram
and Discord receive the same message content. Discord hyperlinks use markdown
(`[text](url)`); Telegram uses HTML. Each facility label links directly to
its booking page on ReserveCalifornia.

### Daily summary

In looping mode, a daily summary is sent once per day at or after **9pm local
time**. It lists every site that unlocks **tomorrow at 8am** and was seen
during today's runs — giving you a heads-up on what to book in the morning.

- Telegram: same channel as regular alerts
- Discord: goes to `campscan-daily-summaries` (separate from `campscan-alerts`)

The timing isn't exact — the summary fires on the first loop iteration that
completes at or after 9pm, so the worst-case delay is one full scan interval.

## Deduplication

Each run writes to `notified_log.json` (gitignored — local state only),
tracking which `(facility, site, date)` combos have already been notified
and their last known status. Only genuinely new or changed hits trigger
notifications. Console output always shows everything found.

Delete `notified_log.json` any time to reset and get notified about
everything currently open again.

## Finding facility and park IDs

Use camply to look up IDs by name:

```bash
camply campgrounds --provider ReserveCalifornia --search "crystal cove"
```

```
⛰  Crystal Cove SP Moro Campground (#635) - 🏕  Moro Campground (#447)
⛰  Crystal Cove SP Moro Campground (#635) - 🏕  Deer Canyon (#2157)
...
```

The `⛰` number is the **park_id** (recreation area). The `🏕` number is the
**facility_id** (the campground you search against). Both go into the
`FACILITIES` tuple.

To list individual site names within a campground:

```bash
camply list-campsites --campground 447 --provider ReserveCalifornia
```

## Important: unofficial API

This hits a private endpoint that ReserveCalifornia's own frontend uses,
found via browser network inspection. It is not a published developer API —
it could change or break without notice (it already moved hosts once in
Oct 2025; see the comment block at the top of `campscan.py` for details).
There's no published rate limit, so don't poll aggressively.
`--scan-interval` is intended for hours-apart checks, not tight loops.
