#!/usr/bin/env python3
"""
Update a Spotify playlist with recently released prog metal albums.

Reads albums from the "2026 Prog-metal" Google Sheets tab and updates the
specified Spotify playlist to contain only albums released within the
configured time window (default: 4 weeks).

Tracks belonging to albums outside the window are removed; tracks for
recent albums not yet in the playlist are added.

Albums whose "Genre / Subgenres" value matches any of the GENRE_FILTERS
regular expressions (case-insensitive) are always excluded from the playlist.

Environment variables:
    SPOTIFY_CLIENT_ID      (required)
    SPOTIFY_CLIENT_SECRET  (required)
    SPOTIFY_REDIRECT_URI   (optional, default: http://localhost:8888/callback)
    GOOGLE_SHEETS_XLSX_URL (optional, falls back to default sheet URL)

Usage:
    python scripts/update_recent_playlist.py [options]
    python scripts/update_recent_playlist.py --weeks 2 --dry-run
    python scripts/update_recent_playlist.py --exclude "deathcore" --exclude "^post-"
"""

import argparse
import logging
import os
import re
import sys
from datetime import date, datetime, timedelta
from io import BytesIO
from typing import Optional

import requests
import spotipy
from openpyxl import load_workbook
from spotipy.oauth2 import SpotifyOAuth

# Playlist-to-sheet-tab mappings. Add more entries here to manage additional playlists.
PLAYLIST_MAPPINGS = [
    {
        "playlist_id": "1QyhKJmUVuNz8k2vpgrxOD",
        "sheet_tab": "2026 Prog-metal",
    },
    {
        "playlist_id": "2dkMqosLaJYm4ZjFnhbGiV",
        "sheet_tab": "2026 Prog-rock",
    },
]

# Regular expressions matched (case-insensitive) against the sheet's
# "Genre / Subgenres" column. Matching albums are never included in the playlist.
GENRE_FILTERS = [
    r"scream",  # Screamo
    r"grindcore",
    r"crust",
    r"slam",
    r"stoner",
    r"punk",
    r"brutal",
    r"blackgaze",
]

DEFAULT_WEEKS = 4
DEFAULT_SHEETS_URL = (
    "https://docs.google.com/spreadsheets/d/"
    "1fQFg52uaojpRCz29EzSHVpsX5SYVJ2VN8IuKs9XA5W8/export?format=xlsx"
)
SPOTIFY_SCOPES = "playlist-modify-public playlist-modify-private"
CACHE_PATH = os.path.join(os.path.dirname(__file__), ".spotify_token_cache")

logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Update Spotify playlist with recent prog metal releases",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--weeks",
        type=int,
        default=DEFAULT_WEEKS,
        metavar="N",
        help=f"Include albums released within N weeks (default: {DEFAULT_WEEKS})",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="REGEX",
        help="Additional genre regex to filter out (repeatable, added to GENRE_FILTERS)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would change without modifying the playlist",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Enable verbose logging",
    )
    return parser.parse_args()


# ---------------------------------------------------------------------------
# Google Sheets helpers
# ---------------------------------------------------------------------------


def _extract_url_from_cell(cell) -> Optional[str]:
    if cell.hyperlink:
        return cell.hyperlink.target
    if (
        cell.value
        and isinstance(cell.value, str)
        and cell.value.startswith("=HYPERLINK")
    ):
        match = re.search(r'=HYPERLINK\("([^"]+)"', cell.value)
        if match:
            return match.group(1)
    return None


def _parse_release_date(date_value, year: int) -> Optional[date]:
    """Parse release date from Google Sheets cell value."""
    if date_value is None:
        return None

    # openpyxl reads date cells as datetime objects
    if isinstance(date_value, datetime):
        d = date_value.date()
        return d.replace(year=year) if d.year != year else d

    if isinstance(date_value, date):
        return date_value.replace(year=year) if date_value.year != year else date_value

    date_str = str(date_value).strip()
    if not date_str:
        return None

    # Try "Month Day" → "January 15"
    try:
        return datetime.strptime(f"{date_str}, {year}", "%B %d, %Y").date()
    except ValueError:
        pass

    # Try "Month" only → "January"
    try:
        return datetime.strptime(f"{date_str} 1, {year}", "%B %d, %Y").date()
    except ValueError:
        pass

    logger.warning("Could not parse release date: %r", date_value)
    return None


def _extract_album_id(spotify_url: str) -> Optional[str]:
    if not spotify_url:
        return None
    match = re.search(r"/album/([a-zA-Z0-9]{22})", spotify_url)
    return match.group(1) if match else None


def fetch_sheet_albums(xlsx_url: str, tab_name: str) -> list[dict]:
    """Download XLSX and parse albums from the given tab."""
    print(f"Fetching Google Sheets data...")
    response = requests.get(xlsx_url, timeout=30)
    response.raise_for_status()

    workbook = load_workbook(BytesIO(response.content))

    if tab_name not in workbook.sheetnames:
        available = ", ".join(workbook.sheetnames)
        raise SystemExit(
            f"Tab {tab_name!r} not found in workbook.\nAvailable tabs: {available}"
        )

    worksheet = workbook[tab_name]

    # Find header row (first column = "Artist")
    header_row = None
    for row_idx in range(1, 20):
        if worksheet.cell(row=row_idx, column=1).value == "Artist":
            header_row = row_idx
            break

    if header_row is None:
        raise SystemExit(
            f"Header row with 'Artist' column not found in tab {tab_name!r}"
        )

    # Build column index mapping
    col: dict[str, int] = {}
    col_idx = 1
    while True:
        val = worksheet.cell(row=header_row, column=col_idx).value
        if val is None:
            break
        col[val] = col_idx
        col_idx += 1

    for required in ("Artist", "Album", "Spotify", "Release Date"):
        if required not in col:
            raise SystemExit(
                f"Required column {required!r} missing from tab {tab_name!r}"
            )

    # Extract year from tab name (e.g. "2026 Prog-metal" → 2026)
    year_match = re.match(r"^(\d{4})", tab_name)
    tab_year = int(year_match.group(1)) if year_match else datetime.now().year

    albums = []
    row_idx = header_row + 1
    while True:
        artist = worksheet.cell(row=row_idx, column=col["Artist"]).value
        if not artist:
            break

        album_name = worksheet.cell(row=row_idx, column=col["Album"]).value
        if not album_name:
            row_idx += 1
            continue

        spotify_cell = worksheet.cell(row=row_idx, column=col["Spotify"])
        spotify_url = _extract_url_from_cell(spotify_cell)
        if not spotify_url:
            row_idx += 1
            continue

        album_id = _extract_album_id(spotify_url)
        if not album_id:
            row_idx += 1
            continue

        release_date_val = worksheet.cell(row=row_idx, column=col["Release Date"]).value
        release_date = _parse_release_date(release_date_val, tab_year)

        genre = None
        if "Genre / Subgenres" in col:
            genre = worksheet.cell(row=row_idx, column=col["Genre / Subgenres"]).value

        albums.append(
            {
                "artist": str(artist).strip(),
                "album": str(album_name).strip(),
                "release_date": release_date,
                "album_id": album_id,
                "genre": str(genre).strip() if genre else "",
            }
        )
        row_idx += 1

    return albums


# ---------------------------------------------------------------------------
# Spotify helpers
# ---------------------------------------------------------------------------


def get_all_playlist_tracks(sp: spotipy.Spotify, playlist_id: str) -> list[dict]:
    """Return all tracks in a playlist with their album_id included."""
    tracks = []
    results = sp.playlist_items(
        playlist_id,
        fields="items(track(id,uri,name,artists(name),album(id))),next",
        limit=100,
    )
    while results:
        for item in results.get("items", []):
            if item and item.get("track") and item["track"].get("id"):
                tracks.append(item["track"])
        next_url = results.get("next")
        results = sp.next(results) if next_url else None
    return tracks


def get_album_track_uris(sp: spotipy.Spotify, album_id: str) -> list[str]:
    """Return all track URIs for a Spotify album (handles pagination)."""
    uris = []
    results = sp.album_tracks(album_id, limit=50)
    while results:
        uris.extend(t["uri"] for t in results.get("items", []))
        results = sp.next(results) if results.get("next") else None
    return uris


def _matching_filter(album: dict, filters: list[re.Pattern]) -> Optional[re.Pattern]:
    """Return the first filter whose pattern matches the album's genre, if any."""
    for pattern in filters:
        if pattern.search(album["genre"]):
            return pattern
    return None


def _chunks(lst: list, n: int):
    """Yield successive n-sized chunks from lst."""
    for i in range(0, len(lst), n):
        yield lst[i : i + n]


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def update_playlist(
    sp: spotipy.Spotify,
    playlist_id: str,
    sheet_tab: str,
    sheets_url: str,
    cutoff_date: date,
    filters: list[re.Pattern],
    dry_run: bool,
    verbose: bool,
) -> None:
    """Run the update cycle for a single playlist/sheet-tab mapping."""
    print(f"--- {sheet_tab!r}  →  playlist {playlist_id} ---")

    # --- Fetch sheet data ---
    all_albums = fetch_sheet_albums(sheets_url, sheet_tab)
    print(f"Albums in sheet tab      : {len(all_albums)}")

    no_date = [a for a in all_albums if a["release_date"] is None]
    if no_date:
        print(f"  (skipping {len(no_date)} albums with unparseable release date)")

    recent = [
        a
        for a in all_albums
        if a["release_date"] is not None and a["release_date"] >= cutoff_date
    ]
    print(f"Recent albums (≥ cutoff) : {len(recent)}")

    filtered = [(a, p) for a in recent if (p := _matching_filter(a, filters))]
    if filtered:
        print(f"  (excluding {len(filtered)} albums matching genre filters)")
        if verbose:
            for a, p in filtered:
                print(
                    f"    x {a['artist']} – {a['album']}  [{a['genre']}]  ~ /{p.pattern}/"
                )
        filtered_ids = {a["album_id"] for a, _ in filtered}
        recent = [a for a in recent if a["album_id"] not in filtered_ids]

    recent_album_ids: set[str] = {a["album_id"] for a in recent}

    # Verify playlist is accessible
    try:
        playlist_info = sp.playlist(playlist_id, fields="name,id")
        print(f"Playlist name            : {playlist_info['name']!r}")
    except Exception as e:
        print(f"ERROR: cannot access playlist {playlist_id}: {e}")
        return
    print()

    # --- Get current playlist state ---
    print("Fetching current playlist tracks...")
    current_tracks = get_all_playlist_tracks(sp, playlist_id)
    print(f"Current track count      : {len(current_tracks)}")

    # Map: album_id → list of track URIs currently in playlist
    playlist_album_ids: set[str] = set()
    tracks_by_album: dict[str, list[str]] = {}
    for track in current_tracks:
        album_id = track.get("album", {}).get("id")
        if album_id:
            playlist_album_ids.add(album_id)
            tracks_by_album.setdefault(album_id, []).append(track["uri"])

    # --- Determine changes ---
    to_remove_uris: list[str] = []
    removed_album_ids: set[str] = set()
    for album_id, uris in tracks_by_album.items():
        if album_id not in recent_album_ids:
            to_remove_uris.extend(uris)
            removed_album_ids.add(album_id)

    # dict.fromkeys dedupes while preserving order (sheet may list one album twice)
    to_add_album_ids = list(
        dict.fromkeys(
            a["album_id"] for a in recent if a["album_id"] not in playlist_album_ids
        )
    )

    # --- Print summary ---
    print()
    print(
        f"Tracks to remove : {len(to_remove_uris)} (from {len(removed_album_ids)} albums)"
    )
    if verbose and removed_album_ids:
        album_names: dict[str, str] = {}
        for track in current_tracks:
            aid = track.get("album", {}).get("id")
            if aid and aid in removed_album_ids and aid not in album_names:
                artists = ", ".join(a["name"] for a in track.get("artists", []))
                album_names[aid] = f"{artists} - {track['name']}"
        for label in album_names.values():
            print(f"  - {label}")

    print(f"Albums to add    : {len(to_add_album_ids)}")
    for album in recent:
        if album["album_id"] in set(to_add_album_ids):
            d = album["release_date"].isoformat() if album["release_date"] else "?"
            print(f"  + [{d}] {album['artist']} – {album['album']}")

    if not to_remove_uris and not to_add_album_ids:
        print("\nPlaylist is already up to date. Nothing to do.")
        return

    if dry_run:
        print("\nDry run — no changes made.")
        return

    # --- Apply removals ---
    if to_remove_uris:
        print(f"\nRemoving {len(to_remove_uris)} tracks...")
        for chunk in _chunks(to_remove_uris, 100):
            sp.playlist_remove_all_occurrences_of_items(playlist_id, chunk)
        print(f"  Removed {len(to_remove_uris)} tracks.")

    # --- Apply additions ---
    if to_add_album_ids:
        total_added = 0
        print(f"\nAdding tracks for {len(to_add_album_ids)} album(s)...")
        for album_id in to_add_album_ids:
            album_info = next((a for a in recent if a["album_id"] == album_id), {})
            label = f"{album_info.get('artist', '?')} – {album_info.get('album', '?')}"
            print(f"  Fetching tracks: {label}")

            track_uris = get_album_track_uris(sp, album_id)
            if not track_uris:
                print("    (no tracks found, skipping)")
                continue

            for chunk in _chunks(track_uris, 100):
                sp.playlist_add_items(playlist_id, chunk)

            total_added += len(track_uris)
            print(f"    Added {len(track_uris)} track(s)")

        print(f"  Total tracks added: {total_added}")


def main() -> None:
    args = parse_args()

    if args.verbose:
        logging.getLogger().setLevel(logging.INFO)

    client_id = os.getenv("SPOTIFY_CLIENT_ID", "")
    client_secret = os.getenv("SPOTIFY_CLIENT_SECRET", "")
    redirect_uri = os.getenv(
        "SPOTIFY_REDIRECT_URI", "http://127.0.0.1:9000/catalog/auth/callback"
    )
    sheets_url = os.getenv("GOOGLE_SHEETS_XLSX_URL", DEFAULT_SHEETS_URL)

    if not client_id or not client_secret:
        sys.exit(
            "Error: SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET environment variables are required."
        )

    cutoff_date = date.today() - timedelta(weeks=args.weeks)

    try:
        filters = [re.compile(p, re.IGNORECASE) for p in GENRE_FILTERS + args.exclude]
    except re.error as e:
        sys.exit(f"Error: invalid genre filter regex: {e}")

    print(f"Cutoff date : {cutoff_date}  ({args.weeks} weeks ago from {date.today()})")
    if args.dry_run:
        print("DRY RUN     : no changes will be made to any playlist")
    if filters:
        print(f"Genre filters: {', '.join(p.pattern for p in filters)}")
    print()

    # --- Connect to Spotify (single auth for all mappings) ---
    print("Connecting to Spotify (OAuth)...")
    sp = spotipy.Spotify(
        auth_manager=SpotifyOAuth(
            client_id=client_id,
            client_secret=client_secret,
            redirect_uri=redirect_uri,
            scope=SPOTIFY_SCOPES,
            cache_path=CACHE_PATH,
        )
    )
    print()

    for mapping in PLAYLIST_MAPPINGS:
        update_playlist(
            sp=sp,
            playlist_id=mapping["playlist_id"],
            sheet_tab=mapping["sheet_tab"],
            sheets_url=sheets_url,
            cutoff_date=cutoff_date,
            filters=filters,
            dry_run=args.dry_run,
            verbose=args.verbose,
        )
        print()

    print("Done.")


if __name__ == "__main__":
    main()
