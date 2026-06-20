# Campsite Availability Checker (campscan.py + camply)

Since I can't install or run `camply` from this sandbox (no outbound network
access here), **you'll run these scripts locally** where you have internet
access. Everything below is written against camply's documented CLI and
Python interfaces.

## Setup

```bash
pip install camply
```

(Use `pip install camply --break-system-packages` if you're on a system
that blocks global pip installs, or better, install into a virtualenv:)

```bash
python -m venv venv
source venv/bin/activate    # on Windows: venv\Scripts\activate
pip install camply
```

## Your IDs (corrected)

Your original lookup:

```
camply campgrounds --provider ReserveCalifornia --search "Crystal Cove"

⛰  Crystal Cove SP Beach Cottages (#634)     - 🏕  Beach Cottages (#757)
⛰  Crystal Cove SP Moro Campground (#635)    - 🏕  Deer Canyon (#2157)
⛰  Crystal Cove SP Moro Campground (#635)    - 🏕  Lower Moro Campground (#2159)
⛰  Crystal Cove SP Moro Campground (#635)    - 🏕  Moro Campground (#447)
⛰  Crystal Cove SP Moro Campground (#635)    - 🏕  Upper Moro Campground (#2158)
```

The `⛰` line is the **recreation area** (the park-level grouping); the `🏕`
line is the **campground/facility** you actually search against. So:

- **635** = recreation area ID for "Crystal Cove SP Moro Campground" (the park)
- **447** = facility ID for "Moro Campground" specifically — one of four
  sibling campgrounds in that recreation area (others: Deer Canyon #2157,
  Lower Moro #2159, Upper Moro #2158)

`check_availability.py` now correctly searches **447**, not 635. (Our first
attempt searched 635 with `campsites=[447]`, treating 447 as if it were an
individual site number — that's what caused the `AttributeError` crash, since
447 was never a valid site ID under facility 635 in the first place.)

If you want individual *site* numbers within Moro Campground (e.g. site "12"
or "A4", the literal numbered spots you'd pick when booking), list them with:

```bash
camply list-campsites --campground 447 --provider ReserveCalifornia
```

Then put any specific ones you care about into `SITE_NAMES_OF_INTEREST` in
the script (as strings, matching exactly how they're printed).

### Known issue: pinning to a specific campsite ID can crash

Passing campsite IDs directly into camply's `campsites=` argument triggers a
metadata lookup (`validate_campsites` → `get_campsite_metadata` →
`get_campsites_per_facility`) that has been observed to crash with:

```
AttributeError: 'NoneType' object has no attribute 'values'
```

for at least one facility. If this happens again (even with the corrected ID
447), leave `CAMPSITE_IDS = []` — this searches the whole campground through
the normal grid-search endpoint, which doesn't hit that metadata call — and
use `SITE_NAMES_OF_INTEREST` to filter the results afterward instead.

## Two scripts now: camply vs. raw API

- **`check_availability.py`** — uses camply. Good general-purpose search, but
  reports a site as available/not-available only. It silently discards a
  field the real API returns: `Lock`, which tells you when a pending
  cancellation will unlock (the lock icon you see on the website).

- **`campscan.py`** — bypasses camply and talks directly to
  ReserveCalifornia's underlying grid-search endpoint, the same one camply
  and the website itself use internally. This exposes the `Lock` data so
  you can see:
    - **OPEN** — bookable right now
    - **PENDING UNLOCK** — a cancellation that's locked but will become
      bookable at a specific timestamp (the lock icon)
    - **BOOKED** — genuinely reserved, no unlock coming
    - **BLOCKED** — closed by the park (maintenance/closure), not a guest booking

**`campscan.py` is the one you'll actually want to run regularly** —
it now checks multiple facilities at once (Crystal Cove, San Elijo, South
Carlsbad), optionally restricts results to Premium sites per facility, sends
Telegram notifications, and can loop on an interval. Everything below is
about this script.

### Important: this is an unofficial, undocumented endpoint

This isn't a published developer API — it's the private endpoint
ReserveCalifornia's own website calls, found via browser network inspection.
It could change or break without notice (it already has moved hosts once —
see the comment block at the top of `campscan.py` for the saga),
and there's no published rate limit, so don't hammer it. The built-in
`--scan-interval` looping (below) is meant for hours-apart checks, not
tight polling.

## Setup

```bash
pip install requests
```

### Configuring Telegram notifications

Telegram credentials live in a local `config.json` file, **not** in the
script itself, so the script can be safely checked into source control
without leaking your bot token.

1. Copy the template: `cp config.json.example config.json` (or just copy/
   paste it by hand on Windows).
2. Fill in both values:
   ```json
   {
     "telegram_bot_token": "123456789:ABCdefGHIjklmNOPQrstUVwxyz",
     "telegram_chat_id": "987654321"
   }
   ```
   - **Bot token:** message `@BotFather` in Telegram, send `/newbot`,
     follow the prompts.
   - **Chat ID:** send your new bot any message yourself (it can't message
     you first), then visit
     `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` in a browser and
     look for `"chat":{"id": ...}` in the response.
3. `config.json` is already in `.gitignore`, so it won't get committed.

If `config.json` doesn't exist (or has blank values), the script just skips
notifications and prints results to the console only — nothing breaks.

## Editing your search criteria

At the top of `campscan.py`:

- **`FACILITIES`** — list of `(facility_id, label, premium_only)` tuples.
  Add/remove/comment-out entries to change what gets checked.
- **`SITE_NAMES_OF_INTEREST`** — optional list of specific site short-names
  (e.g. `["12", "33"]`) to narrow results further, across all facilities.
  Leave empty to see every site.
- **`ONLY_SHOW_ACTIONABLE`** — `True` hides BOOKED/BLOCKED noise and only
  prints OPEN/PENDING UNLOCK nights (and only those get notified about).
  Set `False` to see the full status of every night, for debugging.
- **`RENOTIFY_ON_STATUS_CHANGE`** — `True` (default) re-notifies if a site's
  status changes after you've already been told about it (e.g. PENDING
  UNLOCK → OPEN). `False` means each site/date combo is only ever notified
  about once, period.

## Running it

**Interactive, one-shot** (prompts for dates):
```bash
python campscan.py
```

**Non-interactive, one-shot** (for scripting/testing):
```bash
python campscan.py --start-date 08-01-2026 --end-date 08-08-2026
```

**Looping, e.g. every 2 hours** (runs until you press Ctrl+C):
```bash
python campscan.py --start-date 08-01-2026 --end-date 08-08-2026 --scan-interval 120
```
`--scan-interval` is in **minutes**. This has to run in a terminal window
(or `screen`/`tmux`/`nohup ... &` on Mac/Linux) that stays open/running —
closing the window kills the loop.

## How deduplication works

Each run writes to `notified_log.json` (also gitignored — it's local state,
not something to version control), tracking which `(park, site, date)`
combos you've already been told about and their last known status. On
every run, only genuinely new or changed hits get sent to Telegram — the
console output still shows everything found, but Telegram won't repeat
itself every interval for an opening you already know about.

Delete `notified_log.json` any time to reset and get notified about
everything currently open again.

## Possible next steps

- Run this as a background service (systemd timer, a Docker container,
  etc.) instead of a foreground terminal loop, so it survives reboots /
  closed terminals without needing Task Scheduler specifically.
- Drop down further into the raw API if you need filtering beyond what's
  here (e.g. specific site attributes like "ocean view" -- would need
  checking whether the grid response exposes that, since right now we only
  use Name/ShortName/Slices).