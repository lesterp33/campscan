"""
campscan.py

Hits ReserveCalifornia's underlying (undocumented, unofficial) availability
endpoint directly -- the same one camply uses internally, and that the
ReserveCalifornia website itself calls in your browser. As of the platform's
Oct 2025 migration, this lives at:
    california-rdr.prod.cali.rd12.recreation-management.tylerapp.com/rdr/search/grid
(Older docs/issues reference calirdr.usedirect.com -- that host is dead.
See the GRID_URL comment below for how to re-discover this if it changes
again.)

WHY THIS SCRIPT EXISTS:
camply's AvailableCampsite object only reports a site as available or not.
It silently throws away a field the raw API actually returns per night: `Lock`.

  - IsFree=true                       -> genuinely open, bookable right now
  - IsFree=false, Lock=<timestamp>    -> a cancellation that is currently held
                                          and will unlock (become bookable) at
                                          that timestamp -- this is the little
                                          lock icon you see on the website
  - IsFree=false, Lock=null,
    ReservationId=<nonzero>           -> genuinely booked by someone, no
                                          unlock coming
  - IsBlocked=true                    -> blocked by the park (maintenance,
                                          closure, etc), not a guest booking

This confirmed schema comes from a real captured API response (see
https://github.com/juftin/camply/issues/329), not from guesswork. The schema
itself (Slices, IsFree, Lock, etc) should still apply on the new host since
it's the same underlying booking platform, just renamed/migrated.

THIS IS UNOFFICIAL / UNDOCUMENTED:
This hits a private API that ReserveCalifornia's own frontend uses, found by
inspecting browser network traffic (and, in our case, by reading camply's
own --debug connection log). It is not a published, supported developer API.
It could change or stop working without notice, and aggressive polling could
get your IP rate-limited or blocked. Be a reasonable, infrequent visitor.

Usage:
    python campscan.py
"""

from datetime import datetime, date
from typing import Optional
import argparse
import json
import os
import re
import time

import requests

# -----------------------------------------------------------------------------
# YOUR CRITERIA -- edit these
# -----------------------------------------------------------------------------

FACILITIES = [
    # (facility_id, label, premium_only, park_id)
    # premium_only=True restricts results to sites whose Name contains
    # "Premium" (confirmed real example: "Premium Campsite #161"). Crystal
    # Cove doesn't get this filter; San Elijo and Carlsbad do, per request.
    # park_id is used to build the ReserveCalifornia booking URL.
    (447, "Crystal Cove SP — Moro Campground", False, 635),
    (665, "San Elijo SB — Middle Section (sites 1-39, 93-128)", True, 709),
    (666, "San Elijo SB — Northern Section (sites 130-171)", True, 709),
    (670, "San Elijo SB — Southern Section (sites 40-92)", True, 709),
    (708, "South Carlsbad SB — Northern End (sites 1-34, 103-130)", True, 720),
    (715, "South Carlsbad SB — Northern End (sites 35-102)", True, 720),
    (714, "South Carlsbad SB — Southern End (sites 131-152, 188-223)", True, 720),
    (712, "South Carlsbad SB — Southern End (sites 153-187)", True, 720),
]

# Default date range (used if you just hit Enter at the prompts when running
# the script -- see prompt_for_date_range() below). The API wants MM-DD-YYYY
# strings, which is also the format the prompts expect.
DEFAULT_START_DATE = date(2026, 8, 1)
DEFAULT_END_DATE = date(2026, 8, 8)

# Optional: only show results for these specific site names/short names
# (as they appear in the API's "ShortName" field, e.g. "33", "12"). This
# filter applies across ALL facilities in FACILITIES above -- so if you
# only care about one specific site in one specific park, be aware that
# site numbers can repeat across different parks/campgrounds (e.g. "12"
# might exist in both Moro Campground and South Carlsbad). If you need to
# disambiguate, it's easiest to temporarily comment out the other entries
# in FACILITIES rather than try to filter by name alone.
# Find real site names by running this script once with an empty list here,
# or via: camply list-campsites --campground <id> --provider ReserveCalifornia
SITE_NAMES_OF_INTEREST: list = []  # e.g. ["12", "33"]; empty = show all sites

# If True, only print nights that are OPEN or PENDING UNLOCK (i.e. actually
# actionable -- bookable now, or about to be). BOOKED/BLOCKED/unclear nights
# are still counted in the summary but not printed line-by-line. Set False
# to see the full status of every night again (useful for debugging).
ONLY_SHOW_ACTIONABLE = True

# Telegram notification settings are loaded from an external config file
# (CONFIG_PATH below) rather than hardcoded here, so this script can be
# checked into source control without leaking your bot token/chat ID. See
# load_telegram_config() and the README for setup instructions.
CONFIG_PATH = "config.json"

# Where to remember which (facility, site, date) combos we've already sent a
# Telegram notification for, so repeated runs (e.g. every 2 hours via a
# scheduler) don't re-notify about the same unchanged opening every time.
# A relative path means it lives next to this script, which is what you
# want for Task Scheduler too -- just make sure the scheduled task's
# "Start in" directory is set to this script's folder (see README).
NOTIFIED_LOG_PATH = "notified_log.json"

# If True, a site that was already notified about gets re-notified if its
# status changes (e.g. PENDING UNLOCK -> OPEN, or the unlock timestamp
# itself changes). If False, a site/date is only ever notified about once,
# period, regardless of how its status changes afterward.
RENOTIFY_ON_STATUS_CHANGE = True

# -----------------------------------------------------------------------------

GRID_URL = "https://california-rdr.prod.cali.rd12.recreation-management.tylerapp.com/rdr/search/grid"

# NOTE ON ENDPOINT HISTORY:
# Older camply docs/issues (and our first attempt at this script) reference
# https://calirdr.usedirect.com/rdr/rdr/search/grid. That domain is dead --
# confirmed via DNS lookups returning 0.0.0.0 / failing outright across
# multiple independent networks. ReserveCalifornia underwent a platform
# migration (Oct 2025) and the live endpoint, confirmed by running
# `camply campsites --provider ReserveCalifornia --debug` and reading its
# actual HTTPS connection log, is the tylerapp.com host above, with the path
# shortened from /rdr/rdr/search/grid to /rdr/search/grid (one fewer "rdr").
# If this ever breaks again, re-run the same camply --debug command and read
# off whatever hostname/path it's actually connecting to -- camply's package
# gets updated to track ReserveCalifornia's backend changes faster than we
# can track them by hand.

# calirdr.usedirect.com has been observed to intermittently fail DNS
# resolution even while the same domain resolves fine moments later from the
# same machine. Kept here defensively in case the new endpoint above also
# has transient hiccups -- a few retries with a short pause is cheap
# insurance either way.
MAX_RETRIES = 4
RETRY_DELAY_SECONDS = 3

# Be a polite, infrequent visitor to an unofficial/unsupported endpoint.
REQUEST_HEADERS = {
    "Content-Type": "application/json",
    "User-Agent": "Mozilla/5.0 (personal availability checker; contact: you@example.com)",
}

# Telegram's official Bot API -- a single documented HTTP endpoint, no
# library needed: https://core.telegram.org/bots/api#sendmessage
TELEGRAM_API_URL_TEMPLATE = "https://api.telegram.org/bot{token}/sendMessage"


def load_notification_config(path: str = CONFIG_PATH) -> tuple:
    """
    Loads notification credentials from a local JSON config file (kept out
    of source control -- see README). Returns (telegram_token, telegram_chat_id,
    discord_webhook_url, discord_summary_webhook_url), any of which may be
    None if not configured. If
    the file is missing or keys are blank/absent, the corresponding value is
    None and notifications for that target are simply skipped; this is not an
    error since all notification targets are optional.

    To set this up:
      1. In Telegram, message @BotFather, send /newbot, follow the prompts.
         You'll get a token like "123456789:ABCdefGHIjklmNOPQrstUVwxyz".
      2. Send your new bot any message yourself (e.g. "hi") -- bots can't
         message you first.
      3. Visit https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates in a
         browser (with your real token in place of <YOUR_TOKEN>) and look
         for "chat":{"id": ...} in the JSON response -- that's your chat ID.
      4. For Discord, create an Incoming Webhook in your channel's settings
         and paste the full URL into discord_webhook_url.
      5. Copy config.json.example to config.json and fill in the values you want.
    """
    if not os.path.exists(path):
        return None, None, None
    try:
        with open(path, "r", encoding="utf-8") as f:
            config = json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        print(f"Warning: couldn't read {path} ({exc}); notifications disabled.")
        return None, None, None

    token = config.get("telegram_bot_token") or None
    chat_id = config.get("telegram_chat_id") or None
    if not config.get("telegram_enabled", True):
        token = chat_id = None

    discord_webhook_url = config.get("discord_webhook_url") or None
    if not config.get("discord_alerts_enabled", True):
        discord_webhook_url = None

    discord_summary_webhook_url = config.get("discord_daily_summary_webhook_url") or None
    if not config.get("discord_daily_summary_enabled", True):
        discord_summary_webhook_url = None

    return token, chat_id, discord_webhook_url, discord_summary_webhook_url


def send_telegram_message(text: str, bot_token: str, chat_id: str) -> bool:
    """
    Sends a plain-text message via the Telegram Bot API. Returns True on
    success, False on failure (and prints the reason) -- never raises, since
    a failed notification shouldn't crash the whole availability check.
    Does nothing (and returns False) if bot_token or chat_id is falsy.
    """
    if not bot_token or not chat_id:
        return False

    url = TELEGRAM_API_URL_TEMPLATE.format(token=bot_token)
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}

    try:
        response = requests.post(url, json=payload, timeout=15)
        response.raise_for_status()
        result = response.json()
        if not result.get("ok", False):
            print(f"Telegram API reported failure: {result}")
            return False
        return True
    except requests.RequestException as exc:
        print(f"Failed to send Telegram notification: {exc}")
        return False


def html_to_discord(text: str) -> str:
    """Converts the HTML links we use for Telegram into Discord markdown links."""
    return re.sub(r'<a href="([^"]+)">([^<]+)</a>', r'[\2](\1)', text)


def send_discord_message(text: str, webhook_url: str) -> bool:
    """
    Sends a message to a Discord channel via an incoming webhook. Returns True
    on success, False on failure -- never raises, same contract as
    send_telegram_message. Does nothing (and returns False) if webhook_url is falsy.
    """
    if not webhook_url:
        return False

    try:
        response = requests.post(
            webhook_url,
            json={"content": html_to_discord(text)},
            timeout=15,
        )
        response.raise_for_status()
        return True
    except requests.RequestException as exc:
        print(f"Failed to send Discord notification: {exc}")
        return False


def fetch_grid(facility_id: int, start: date, end: date) -> dict:
    """
    Calls the raw grid-search endpoint for a single facility and date range.
    Retries a few times on connection/DNS errors, since calirdr.usedirect.com
    has been observed to intermittently fail to resolve even when it's
    generally reachable. Returns the parsed JSON response.
    """
    payload = {
        "FacilityID": str(facility_id),
        "StartDate": start.strftime("%m-%d-%Y"),
        "EndDate": end.strftime("%m-%d-%Y"),
    }

    last_error: Optional[Exception] = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            response = requests.post(
                GRID_URL, json=payload, headers=REQUEST_HEADERS, timeout=30
            )
            response.raise_for_status()
            return response.json()
        except requests.exceptions.ConnectionError as exc:
            last_error = exc
            if attempt < MAX_RETRIES:
                print(
                    f"  (attempt {attempt}/{MAX_RETRIES} failed to connect "
                    f"-- likely a transient DNS hiccup on usedirect.com's "
                    f"end; retrying in {RETRY_DELAY_SECONDS}s...)"
                )
                time.sleep(RETRY_DELAY_SECONDS)
            continue

    # All retries exhausted -- raise the last error so main() can report it.
    assert last_error is not None
    raise last_error


def classify_slice(slice_data: dict) -> str:
    """
    Turns one night's raw slice data into a human-readable status string.
    """
    is_free = slice_data.get("IsFree", False)
    is_blocked = slice_data.get("IsBlocked", False)
    lock = slice_data.get("Lock")
    reservation_id = slice_data.get("ReservationId", 0)

    if is_free:
        return "OPEN — bookable now"
    if is_blocked:
        return "BLOCKED — closed by park (not a guest booking)"
    if lock:
        if datetime.fromisoformat(lock).hour == 8:
            return f"PENDING UNLOCK — becomes bookable at {lock}"
        return f"BOOKED — non-8am unlock ({lock})"
    if reservation_id:
        return "BOOKED — reserved, no unlock scheduled"
    return "UNAVAILABLE — reason unclear from data"


def is_actionable(status: str) -> bool:
    """
    True for statuses worth a human's attention: bookable now, or about to be.
    """
    return status.startswith("OPEN") or status.startswith("PENDING UNLOCK")


def is_premium_site(full_name: str) -> bool:
    """
    True if the site's Name field marks it as Premium (confirmed real
    example: "Premium Campsite #161"). Case-insensitive substring match.
    """
    return "premium" in (full_name or "").lower()


def is_weekend_night(date_str: str) -> bool:
    """True if the night is a Friday or Saturday (weekday 4 or 5)."""
    return datetime.fromisoformat(date_str).weekday() in (4, 5)


def parse_mmddyyyy(raw: str) -> date:
    """
    Parses a string in MM-DD-YYYY format (the same format the API itself
    expects) into a date object. Raises ValueError on anything else, which
    callers use to detect bad input and re-prompt.
    """
    return datetime.strptime(raw.strip(), "%m-%d-%Y").date()


def prompt_for_date_range() -> tuple:
    """
    Prompts for a start and end date in MM-DD-YYYY format. Hitting Enter at
    either prompt falls back to DEFAULT_START_DATE / DEFAULT_END_DATE. Keeps
    re-prompting on unparseable input or an end date before the start date,
    rather than crashing.
    """
    print("Enter the date range to search (format: MM-DD-YYYY).")
    print(
        f"Press Enter to use the default: "
        f"{DEFAULT_START_DATE.strftime('%m-%d-%Y')} to "
        f"{DEFAULT_END_DATE.strftime('%m-%d-%Y')}\n"
    )

    start: Optional[date] = None
    while start is None:
        raw_start = input("Start date (MM-DD-YYYY): ").strip()
        if not raw_start:
            start = DEFAULT_START_DATE
            break
        try:
            start = parse_mmddyyyy(raw_start)
        except ValueError:
            print(f"  Couldn't parse '{raw_start}' -- expected MM-DD-YYYY, e.g. 08-01-2026.")

    end: Optional[date] = None
    while end is None:
        raw_end = input("End date   (MM-DD-YYYY): ").strip()
        if not raw_end:
            end = DEFAULT_END_DATE
        else:
            try:
                end = parse_mmddyyyy(raw_end)
            except ValueError:
                print(f"  Couldn't parse '{raw_end}' -- expected MM-DD-YYYY, e.g. 08-08-2026.")
                continue
        if end < start:
            print(
                f"  End date {end.strftime('%m-%d-%Y')} is before start date "
                f"{start.strftime('%m-%d-%Y')} -- try again."
            )
            end = None

    print()
    return start, end


def check_facility(
    facility_id: int, label: str, start: date, end: date,
    premium_only: bool = False, weekends_only: bool = False, park_id: int = 0,
    unlocks_today: bool = False,
) -> tuple:
    """
    Runs the full grid-search + classification flow for one facility.
    If premium_only is True, sites whose Name doesn't contain "Premium" are
    skipped entirely. Returns (hit_details, total_nights_scanned), where
    hit_details is a list of dicts (one per actionable night) with keys:
    label, short_name, full_name, night_date, status -- used both for the
    printed summary and for building a Telegram notification.
    """
    print(
        f"\nChecking {label} (facility {facility_id}) "
        f"from {start} to {end}...\n"
    )

    try:
        data = fetch_grid(facility_id, start, end)
    except requests.RequestException as exc:
        print(f"\nRequest failed after {MAX_RETRIES} attempts: {exc}")
        print(
            "\nThis endpoint has been observed to intermittently fail DNS "
            "resolution even while reachable moments before/after. If this "
            "keeps happening, just try running the script again -- it's "
            "most likely transient on their end, not something wrong with "
            "your setup. Continuing on to the next facility, if any."
        )
        return [], 0

    facility = data.get("Facility")
    if not facility:
        print("No 'Facility' object in response — unexpected response shape.")
        print("Raw response (truncated):", str(data)[:500])
        return [], 0

    units = facility.get("Units") or {}
    if not units:
        print(f"No units returned for facility {facility_id}.")
        return [], 0

    print(f"Facility: {facility.get('Name')} (ID {facility.get('FacilityId')})")
    print(f"{len(units)} unit(s) returned.\n")
    print("=" * 72)

    hit_details = []
    total_nights_scanned = 0

    # Sort units by their numeric OrderByRaw if present, else by name, for
    # stable, readable output.
    sorted_units = sorted(
        units.values(), key=lambda u: u.get("OrderByRaw", 0)
    )

    for unit in sorted_units:
        short_name = unit.get("ShortName", "?")
        full_name = unit.get("Name", "Unknown site")

        if premium_only and not is_premium_site(full_name):
            continue

        if SITE_NAMES_OF_INTEREST and short_name not in SITE_NAMES_OF_INTEREST:
            continue

        slices = unit.get("Slices") or {}
        if not slices:
            # No slice data at all for this unit in this window (e.g. out of
            # season, or not bookable in this range).
            continue

        # Build this site's lines first so we only print a header for sites
        # that actually have something worth showing (when filtering).
        site_lines = []
        for date_key in sorted(slices.keys()):
            if weekends_only and not is_weekend_night(date_key):
                continue

            slice_data = slices[date_key]

            if unlocks_today:
                lock = slice_data.get("Lock")
                if lock and datetime.fromisoformat(lock).date() != date.today():
                    continue

            status = classify_slice(slice_data)
            night_date = slice_data.get("Date", date_key)
            total_nights_scanned += 1

            if ONLY_SHOW_ACTIONABLE and not is_actionable(status):
                continue

            site_lines.append(f"    {night_date}: {status}")
            if is_actionable(status):
                hit_details.append(
                    {
                        "label": label,
                        "short_name": short_name,
                        "full_name": full_name,
                        "night_date": night_date,
                        "status": status,
                        "facility_id": facility_id,
                        "park_id": park_id,
                    }
                )

        if site_lines:
            print(f"\nSite {short_name} — {full_name}")
            for line in site_lines:
                print(line)

    print("\n" + "=" * 72)
    print(f"Scanned {total_nights_scanned} site-night(s) in {label}.")
    if premium_only:
        print("(Filtered to Premium sites only.)")
    if SITE_NAMES_OF_INTEREST and not hit_details:
        print(
            "No open or pending-unlock nights found for your site filter "
            f"{SITE_NAMES_OF_INTEREST} in this date range."
        )
    elif not hit_details:
        print("No open or pending-unlock nights found in this date range.")
    print()

    return hit_details, total_nights_scanned


def build_telegram_summary(all_hits: list, start: date, end: date) -> str:
    """
    Builds a plain-text Telegram message summarizing all actionable hits
    found across every facility. Groups by facility label for readability.
    """
    lines = [
        f"🏕 Campsite alert: {len(all_hits)} night(s) found",
        f"({start.strftime('%m-%d-%Y')} to {end.strftime('%m-%d-%Y')})",
        "",
    ]

    hits_by_label: dict = {}
    for hit in all_hits:
        hits_by_label.setdefault(hit["label"], []).append(hit)

    for label, hits in hits_by_label.items():
        first = hits[0]
        url = f"https://reservecalifornia.com/park/{first['park_id']}/{first['facility_id']}"
        lines.append(f'📍 <a href="{url}">{label}</a>')
        for hit in hits:
            lines.append(
                f"  Site {hit['short_name']} ({hit['full_name']}) "
                f"— {hit['night_date']}: {hit['status']}"
            )
        lines.append("")

    return "\n".join(lines).strip()


def build_daily_summary_message(notified_log: dict) -> str:
    """
    Builds a Telegram message listing every site in the notified log that
    (a) was last seen today and (b) unlocks tomorrow at 8am. Intended to be
    sent once per day at 9pm so the user knows what to watch for at 8am.
    Returns an empty string if there's nothing worth reporting.
    """
    today = date.today()
    tomorrow = date.fromordinal(today.toordinal() + 1)
    tomorrow_prefix = tomorrow.strftime("%Y-%m-%d")

    candidates = []
    for entry in notified_log.values():
        # Skip entries missing enriched fields (written before this change).
        if not all(k in entry for k in ("label", "short_name", "full_name",
                                         "facility_id", "park_id", "night_date")):
            continue
        if not entry.get("status", "").startswith("PENDING UNLOCK"):
            continue
        # Lock timestamp is embedded in the status string; check it's tomorrow.
        if tomorrow_prefix not in entry["status"]:
            continue
        # Only include sites that were seen during today's runs.
        last_seen_date = entry.get("last_seen", "")[:10]
        if last_seen_date != today.isoformat():
            continue
        candidates.append(entry)

    if not candidates:
        return ""

    candidates.sort(key=lambda e: (e["label"], e["night_date"]))

    lines = [
        f"🌅 Daily summary: {len(candidates)} site(s) unlock tomorrow at 8am",
        f"({tomorrow.strftime('%m-%d-%Y')})",
        "",
    ]
    by_label: dict = {}
    for entry in candidates:
        by_label.setdefault(entry["label"], []).append(entry)

    for label, entries in by_label.items():
        first = entries[0]
        url = f"https://reservecalifornia.com/park/{first['park_id']}/{first['facility_id']}"
        lines.append(f'📍 <a href="{url}">{label}</a>')
        for entry in entries:
            lines.append(
                f"  Site {entry['short_name']} ({entry['full_name']}) "
                f"— {entry['night_date']}"
            )
        lines.append("")

    return "\n".join(lines).strip()


def send_daily_summary(
    notified_log: dict, telegram_token: Optional[str], telegram_chat_id: Optional[str],
    discord_summary_webhook_url: Optional[str] = None,
) -> None:
    """
    Builds and sends the 9pm daily summary to all configured targets.
    Uses discord_summary_webhook_url (campscan-daily-summaries channel) rather
    than the alerts webhook. Prints to console regardless of configuration.
    """
    message = build_daily_summary_message(notified_log)
    if not message:
        print("Daily summary: nothing unlocking tomorrow at 8am.")
        return

    print("\nDaily summary:")
    print(message)
    if telegram_token and telegram_chat_id:
        sent = send_telegram_message(message, telegram_token, telegram_chat_id)
        print("Daily summary sent via Telegram." if sent else "Daily summary Telegram send failed.")
    if discord_summary_webhook_url:
        sent = send_discord_message(message, discord_summary_webhook_url)
        print("Daily summary sent via Discord." if sent else "Daily summary Discord send failed.")


def hit_key(hit: dict) -> str:
    """
    A stable string key identifying one (facility, site, date) combination,
    independent of its current status. Used to look up prior notifications.
    """
    return f"{hit['label']}|{hit['short_name']}|{hit['night_date']}"


def load_notified_log(path: str = NOTIFIED_LOG_PATH) -> dict:
    """
    Loads the JSON file tracking previously-notified hits. Returns an empty
    dict if the file doesn't exist yet or can't be parsed (e.g. corrupted --
    we'd rather over-notify once than crash the whole script over a bad
    state file).
    """
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        print(f"Warning: couldn't read {path} ({exc}); starting fresh.")
        return {}


def save_notified_log(log: dict, path: str = NOTIFIED_LOG_PATH) -> None:
    """
    Writes the notified-log back to disk. Writes to a temp file and renames
    over the original, so a crash mid-write can't corrupt the existing log.
    """
    tmp_path = path + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(log, f, indent=2, sort_keys=True)
        os.replace(tmp_path, path)
    except OSError as exc:
        print(f"Warning: couldn't save {path} ({exc}); notifications may repeat next run.")


def filter_new_hits(all_hits: list, notified_log: dict) -> list:
    """
    Given this run's hits and the previously-notified log, returns only the
    hits that are genuinely new -- either never notified before, or (if
    RENOTIFY_ON_STATUS_CHANGE is True) whose status has changed since the
    last notification. Also updates notified_log in place to reflect this
    run's findings, ready to be saved by the caller.
    """
    new_hits = []
    now_iso = datetime.now().isoformat(timespec="seconds")

    for hit in all_hits:
        key = hit_key(hit)
        previous = notified_log.get(key)

        is_new = previous is None
        is_changed = (
            RENOTIFY_ON_STATUS_CHANGE
            and previous is not None
            and previous.get("status") != hit["status"]
        )

        if is_new or is_changed:
            new_hits.append(hit)

        # Always record/update the latest known status for this key, whether
        # or not it triggered a notification this run.
        notified_log[key] = {
            "status": hit["status"],
            "first_notified": previous["first_notified"] if previous else now_iso,
            "last_seen": now_iso,
            "label": hit["label"],
            "short_name": hit["short_name"],
            "full_name": hit["full_name"],
            "night_date": hit["night_date"],
            "facility_id": hit["facility_id"],
            "park_id": hit["park_id"],
        }

    return new_hits


def parse_args() -> argparse.Namespace:
    """
    Parses command-line arguments. --start-date/--end-date together enable
    non-interactive runs (skip the prompt); --scan-interval enables looping
    mode (run repeatedly, sleeping between runs, until Ctrl+C).
    """
    parser = argparse.ArgumentParser(
        description="Check ReserveCalifornia for campsite openings."
    )
    parser.add_argument(
        "--start-date",
        help="Start of date range, format MM-DD-YYYY. Must be paired with --end-date. Mutually exclusive with --start-today.",
    )
    parser.add_argument(
        "--start-today",
        action="store_true",
        default=False,
        help="Use today's date as the start of the range. Must be paired with --end-date. Mutually exclusive with --start-date.",
    )
    parser.add_argument(
        "--end-date",
        help="End of date range, format MM-DD-YYYY. Must be paired with --start-date or --start-today.",
    )
    parser.add_argument(
        "--weekends-only",
        action="store_true",
        default=False,
        help=(
            "Only report Friday and Saturday nights. "
            "Weeknights are skipped and excluded from the scanned-night count."
        ),
    )
    parser.add_argument(
        "--unlocks-today",
        action="store_true",
        default=False,
        help=(
            "Only report PENDING UNLOCK sites whose lock releases today. "
            "Sites unlocking on future dates are skipped. OPEN sites are unaffected."
        ),
    )
    parser.add_argument(
        "--all-sites",
        action="store_true",
        default=False,
        help=(
            "Disable the per-facility Premium-only filter and show all "
            "available sites. By default only sites whose name contains "
            "'Premium' are reported."
        ),
    )
    parser.add_argument(
        "--scan-interval",
        type=float,
        default=None,
        help=(
            "If given, re-run the check on a loop, sleeping this many "
            "minutes between runs, until interrupted with Ctrl+C. Requires "
            "--start-date/--end-date too, since there's no one around to "
            "answer an interactive prompt every cycle. Example: "
            "--scan-interval 120 for every 2 hours."
        ),
    )
    args = parser.parse_args()

    if args.start_date and args.start_today:
        parser.error("--start-date and --start-today are mutually exclusive.")

    has_start = bool(args.start_date) or args.start_today
    if has_start != bool(args.end_date):
        parser.error("--end-date is required when --start-date or --start-today is given.")

    if args.scan_interval is not None and not has_start:
        parser.error(
            "--scan-interval requires --start-date (or --start-today) and --end-date "
            "(there's no one to answer the interactive date prompt on a repeating loop)."
        )

    return args


def resolve_date_range(args: argparse.Namespace) -> tuple:
    """
    Determines the search date range either from command-line arguments
    (--start-date / --end-date, both MM-DD-YYYY) for non-interactive runs,
    or by falling back to the interactive prompt if neither is given.
    """
    if args.start_today or args.start_date:
        try:
            start = date.today() if args.start_today else parse_mmddyyyy(args.start_date)
            end = parse_mmddyyyy(args.end_date)
        except ValueError as exc:
            print(f"Couldn't parse date: {exc}. Expected format MM-DD-YYYY.")
            raise SystemExit(2)
        if end < start:
            print("--end-date is before --start-date.")
            raise SystemExit(2)
        return start, end

    # Neither given on the command line -- fall back to the interactive
    # prompt (this is the normal path when you just run the script
    # yourself, once, rather than scheduling/looping it).
    return prompt_for_date_range()


def run_once(
    start: date, end: date, telegram_token: Optional[str], telegram_chat_id: Optional[str],
    all_sites: bool = False, weekends_only: bool = False,
    discord_webhook_url: Optional[str] = None, unlocks_today: bool = False,
) -> None:
    """
    Runs a single full check across all FACILITIES for the given date
    range: fetches availability, classifies it, prints results, updates the
    notified-log, and sends a Telegram notification for any genuinely new
    or changed hits. telegram_token/telegram_chat_id may be None, in which
    case notifications are skipped (console output only).
    """
    notified_log = load_notified_log()

    grand_total_nights = 0
    all_hits = []

    for facility_id, label, premium_only, park_id in FACILITIES:
        hit_details, nights_scanned = check_facility(
            facility_id, label, start, end, premium_only and not all_sites, weekends_only, park_id, unlocks_today
        )
        grand_total_nights += nights_scanned
        all_hits.extend(hit_details)
        print("#" * 72)

    print(f"\n{'=' * 72}")
    print(
        f"DONE. Checked {len(FACILITIES)} facility/facilities, "
        f"{grand_total_nights} site-night(s) total."
    )
    if all_hits:
        facilities_with_hits = sorted({hit["label"] for hit in all_hits})
        print("Facilities with open or pending-unlock nights:")
        for label in facilities_with_hits:
            print(f"  - {label}")
    else:
        print("No open or pending-unlock nights found anywhere in this search.")
    print()

    new_hits = filter_new_hits(all_hits, notified_log)
    save_notified_log(notified_log)

    if all_hits:
        print(
            f"{len(new_hits)} of {len(all_hits)} hit(s) are new or changed "
            f"since the last run (per {NOTIFIED_LOG_PATH})."
        )

    if new_hits:
        message = build_telegram_summary(new_hits, start, end)
        notified_any = False
        if telegram_token and telegram_chat_id:
            if send_telegram_message(message, telegram_token, telegram_chat_id):
                print("Telegram notification sent.")
                notified_any = True
            else:
                print(f"Telegram notification failed. Check {CONFIG_PATH}.")
        if discord_webhook_url:
            if send_discord_message(message, discord_webhook_url):
                print("Discord notification sent.")
                notified_any = True
            else:
                print("Discord notification failed.")
        if not notified_any and not telegram_token and not discord_webhook_url:
            print(
                f"(No notification targets configured -- add credentials to "
                f"{CONFIG_PATH} to get push notifications. See {CONFIG_PATH}.example.)"
            )
    elif all_hits:
        print("All hits this run were already notified about previously -- skipping notifications.")


def main() -> None:
    args = parse_args()
    start, end = resolve_date_range(args)
    telegram_token, telegram_chat_id, discord_webhook_url, discord_summary_webhook_url = load_notification_config()

    if args.scan_interval is None:
        # Normal one-shot run.
        run_once(start, end, telegram_token, telegram_chat_id, args.all_sites, args.weekends_only, discord_webhook_url, args.unlocks_today)
        return

    # Looping mode: re-run on a fixed interval until Ctrl+C.
    interval_seconds = args.scan_interval * 60
    run_count = 0
    last_summary_date: Optional[date] = None
    print(
        f"Looping mode: checking every {args.scan_interval} minute(s). "
        f"Press Ctrl+C to stop.\n"
    )

    try:
        while True:
            run_count += 1
            print(f"\n{'@' * 72}")
            print(
                f"Run #{run_count} starting at "
                f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
            )
            print(f"{'@' * 72}\n")

            try:
                run_once(start, end, telegram_token, telegram_chat_id, args.all_sites, args.weekends_only, discord_webhook_url, args.unlocks_today)
            except Exception as exc:
                # A single bad run (e.g. an unexpected exception somewhere
                # in parsing a malformed response) shouldn't kill the whole
                # long-running loop -- log it and try again next interval.
                print(f"\nRun #{run_count} failed with an unexpected error: {exc}")
                print("Will try again at the next scheduled interval.\n")

            # Fire the daily summary once per day at or after 9pm local time.
            now = datetime.now()
            today = now.date()
            if now.hour >= 21 and last_summary_date != today:
                print(f"\n{'~' * 72}")
                print("9pm daily summary check:")
                send_daily_summary(load_notified_log(), telegram_token, telegram_chat_id, discord_summary_webhook_url)
                print(f"{'~' * 72}")
                last_summary_date = today

            print(
                f"\nSleeping {args.scan_interval} minute(s) until the next "
                f"run... (Ctrl+C to stop)"
            )
            time.sleep(interval_seconds)
    except KeyboardInterrupt:
        print(f"\n\nStopped after {run_count} run(s). Goodbye.")


if __name__ == "__main__":
    main()