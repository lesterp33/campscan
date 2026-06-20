"""
check_availability.py

A simple, one-shot test script that uses camply (https://github.com/juftin/camply)
to check ReserveCalifornia for campsite openings at a specific campground, and
prints any that match your criteria.

BEFORE RUNNING:
1. pip install camply
2. You already have your IDs (from `camply campgrounds --provider
   ReserveCalifornia --search "Crystal Cove"`):
       Recreation Area ID: 635  -> Crystal Cove SP Moro Campground (the park)
       Campground (Facility) ID: 447  -> "Moro Campground" specifically
                                          (sibling facilities under the same
                                          recreation area: Deer Canyon #2157,
                                          Lower Moro #2159, Upper Moro #2158)
   447 is what we actually search against — it's a campground/facility ID,
   not an individual campsite ID. If you want individual *site* numbers
   within Moro Campground (e.g. site "12", site "A4"), list them with:
       camply list-campsites --campground 447 --provider ReserveCalifornia
3. Adjust START_DATE, END_DATE, NIGHTS, WEEKENDS_ONLY below as needed.

This script performs ONE search and exits — no polling, no notifications.
That comes in a later iteration once this works end-to-end.
"""

from datetime import datetime
import logging
from typing import List

from camply.containers import AvailableCampsite, SearchWindow
from camply.search import SearchReserveCalifornia

logging.basicConfig(
    format="%(asctime)s [%(levelname)8s]: %(message)s",
    level=logging.INFO,
)

# -----------------------------------------------------------------------------
# YOUR CRITERIA — edit these
# -----------------------------------------------------------------------------

# Facility (campground) ID for "Moro Campground" specifically (one of four
# campgrounds inside the Crystal Cove SP Moro Campground recreation area #635).
CAMPGROUND_IDS: List[int] = [447]

# Specific campsite ID(s) within that campground. Leave this list empty ([])
# to search ALL sites within CAMPGROUND_IDS instead of one specific site.
#
# NOTE: pinning to a specific campsite ID triggers camply's
# validate_campsites() -> get_campsite_metadata() -> get_campsites_per_facility()
# path, which calls a separate metadata endpoint that has been observed to
# raise an AttributeError for some facilities. If that happens again here,
# leave this empty to search the whole campground via the grid-search
# endpoint instead, and use SITE_NAMES_OF_INTEREST below to filter results.
CAMPSITE_IDS: List[int] = []

# Date range to search within (you'll arrive on START_DATE at the earliest,
# and the search window extends through END_DATE).
START_DATE = datetime(year=2026, month=6, day=1)
END_DATE = datetime(year=2026, month=6, day=30)

# Minimum consecutive nights required at the same site. 1 = any single-night
# opening counts.
NIGHTS = 1

# Only search for weekend (Fri/Sat) stays? Set False to check every night.
WEEKENDS_ONLY = False

# Optional: after searching the whole campground, only show results for these
# specific site names/numbers (as they appear in campsite_site_name, e.g.
# "12" or "A4" -- run `camply list-campsites --campground 447 --provider
# ReserveCalifornia` to see real site names for Moro Campground).
# Leave as an empty list to show every open site in the campground.
SITE_NAMES_OF_INTEREST: List[str] = []

# -----------------------------------------------------------------------------
# SEARCH
# -----------------------------------------------------------------------------


def main() -> None:
    search_window = SearchWindow(start_date=START_DATE, end_date=END_DATE)

    camping_finder = SearchReserveCalifornia(
        search_window=search_window,
        recreation_area=[],  # not used since we're specifying campgrounds directly
        campgrounds=CAMPGROUND_IDS,
        campsites=CAMPSITE_IDS,  # empty list = search all sites in CAMPGROUND_IDS
        weekends_only=WEEKENDS_ONLY,
        nights=NIGHTS,
    )

    target_description = (
        f"campsite ID(s) {CAMPSITE_IDS} within campground {CAMPGROUND_IDS}"
        if CAMPSITE_IDS
        else f"all sites in campground ID(s) {CAMPGROUND_IDS}"
    )

    print(
        f"\nSearching {target_description} "
        f"from {START_DATE.date()} to {END_DATE.date()} "
        f"for {NIGHTS}+ night stays...\n"
    )

    matches: List[AvailableCampsite] = camping_finder.get_matching_campsites(
        log=True,
        verbose=True,
        continuous=False,  # one-shot search, not a polling loop (yet)
    )

    if SITE_NAMES_OF_INTEREST:
        filtered = [
            site
            for site in matches
            if site.campsite_site_name in SITE_NAMES_OF_INTEREST
        ]
        print(
            f"\n({len(matches)} total open site-nights found in the campground; "
            f"{len(filtered)} match your site filter {SITE_NAMES_OF_INTEREST})"
        )
        matches = filtered

    print(f"\n{'=' * 60}")
    if not matches:
        print("No openings found matching your criteria.")
    else:
        print(f"Found {len(matches)} matching opening(s):\n")
        for site in matches:
            print(
                f"  Site {site.campsite_site_name} (loop: {site.campsite_loop_name})\n"
                f"    Date: {site.booking_date.date()}\n"
                f"    Type: {site.campsite_type}\n"
                f"    Facility: {site.facility_name}\n"
                f"    Book at: {site.booking_url}\n"
            )
    print(f"{'=' * 60}\n")


if __name__ == "__main__":
    main()