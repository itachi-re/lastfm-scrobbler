#!/usr/bin/env python3
"""
Step 2 - turn your play list into music-scrobble-<date>-<n>.csv
(<date> is the day the last play ends, not the day you run this)

Input is plays.txt (from 01b_pick_plays.py, or typed by hand) or the filled-in
plays-template.csv from 01b_pick_plays.py --template. In a txt file, one song per
line, any of these styles:

    boa - duvet x5
    mr. kitty - 0 angel x10
    alumina by nightmare x7        # "title by artist"
    #57 x3                         # library id from library.csv / step 1
                                   # (ids change on every re-scan; "#57 x3  # Artist - Title"
                                   #  lines written by 01b are checked against that name)
    kalafina - magia               # no count = 1 play

Matching ignores case, accents and punctuation, and allows partial names.
If a line is ambiguous or not found, nothing is written and you get candidates.

Order: the plays are shuffled on every build (use --no-shuffle to keep them grouped).

Timestamps: plays are laid back-to-back using each track's real duration.
  default        the last play ends right now
  --end   "2026-11-17 18:30"   last play ends then
  --start "2026-11-17 14:00"   first play starts then
  --days-ago 13                last play ends at this time of day, 13 days back
  --date 2026-11-04            last play ends at this time of day, on that date

    python3 02_make_scrobbles.py plays.txt
    python3 02_make_scrobbles.py plays.txt --seed 1          # same shuffle every time
    python3 02_make_scrobbles.py plays.txt --no-shuffle      # keep songs grouped
    python3 02_make_scrobbles.py plays.txt --date 2026-11-04
"""
import argparse
import csv
import random
import re
import sys
import unicodedata
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path

MAX_AGE_DAYS = 14  # Last.fm rejects older scrobbles


def norm(s):
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^\w\s]", " ", s.casefold())
    return re.sub(r"\s+", " ", s).strip()


def compact(s):
    return norm(s).replace(" ", "")


def sim(q, target):
    q, target = compact(q), compact(target)
    if not q or not target:
        return 0.0
    if q == target:
        return 1.0
    if len(q) >= 3 and q in target:
        return 0.92
    return SequenceMatcher(None, q, target).ratio()


def load_library(path):
    try:
        with open(path, encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
    except FileNotFoundError:
        sys.exit(f"{path} not found - run 01_scan_library.py first.")
    for r in rows:
        r["id"] = int(r["id"])
        r["durationMs"] = int(r["durationMs"])
    return rows


def parse_line(line):
    """-> (artist, title, library_id, count)"""
    count = 1
    m = re.search(r"\s*[x×*]\s*(\d+)\s*$", line, flags=re.I)
    if m:
        count = int(m.group(1))
        line = line[: m.start()]
    line = line.strip()
    m = re.fullmatch(r"#(\d+)", line)
    if m:
        return "", "", int(m.group(1)), count
    if " - " in line:
        artist, title = line.split(" - ", 1)
    elif re.search(r"\s+by\s+", line, flags=re.I):
        title, artist = re.split(r"\s+by\s+", line, maxsplit=1, flags=re.I)
    else:
        artist, title = "", line
    return artist.strip(), title.strip(), None, count


def score(row, qa, qt):
    ts = sim(qt, row["title"])
    if not qa:
        return ts
    asim = max(sim(qa, row["artist"]), sim(qa, row["albumArtist"]))
    if asim < 0.6:
        return 0.0
    return ts * 0.7 + asim * 0.3


def resolve(lib, artist, title, lib_id):
    if lib_id is not None:
        for r in lib:
            if r["id"] == lib_id:
                return r, None
        return None, f"no track with id #{lib_id}"
    ranked = sorted(((score(r, artist, title), r) for r in lib), key=lambda x: -x[0])
    ranked = [x for x in ranked if x[0] > 0]
    show = lambda rs: "\n".join(f'      #{r["id"]}  {r["artist"]} - {r["title"]}  [{r["album"]}]' for _, r in rs[:5])
    if not ranked or ranked[0][0] < 0.8:
        hint = ("\n    closest:\n" + show(ranked)) if ranked else ""
        return None, "not found (if the tag is in Japanese etc., use #id or the tagged title)" + hint
    best = ranked[0]
    rivals = [
        x for x in ranked[1:]
        if x[0] >= best[0] - 0.03
        and (norm(x[1]["artist"]), norm(x[1]["title"])) != (norm(best[1]["artist"]), norm(best[1]["title"]))
    ]
    if rivals:
        return None, "ambiguous, use a more specific name or #id:\n" + show([best] + rivals)
    return best[1], None


def fold(s):
    s = unicodedata.normalize("NFKC", s or "")
    return re.sub(r"\s+", " ", s).strip().casefold()


def closest(lib, name, n=5):
    ranked = sorted(lib, key=lambda r: -sim(name, f'{r["artist"]} {r["title"]}'))[:n]
    return "\n".join(f'      #{r["id"]}  {r["artist"]} - {r["title"]}  [{r["album"]}]' for r in ranked)


def resolve_recorded(lib, lib_id, name, album=None):
    """Resolve a row that was saved as (id, "Artist - Title"[, album]).

    ids are just the position in library.csv and are renumbered every time
    01_scan_library.py runs, so an id only counts while that row still has the
    saved name. Otherwise the track is looked up by name.
    Returns (row, remapped, error).
    """
    want = fold(name)
    full = lambda r: fold(f'{r["artist"]} - {r["title"]}')
    album_ok = lambda r: not album or not album.strip() or fold(album) == fold(r["album"])

    hit = next((r for r in lib if r["id"] == lib_id), None)
    if hit and full(hit) == want and album_ok(hit):
        return hit, False, None

    cands = [r for r in lib if full(r) == want]
    narrowed = [r for r in cands if album_ok(r)]
    pool = narrowed or cands
    if len(pool) == 1:
        return pool[0], True, None
    show = lambda rs: "\n".join(f'      #{r["id"]}  {r["artist"]} - {r["title"]}  [{r["album"]}]' for r in rs[:5])
    if len(pool) > 1:
        return None, False, "same artist/title on several albums, set the album or use #id:\n" + show(pool)
    return None, False, ("not in library.csv any more (renamed, retagged or removed?). "
                         "Closest:\n" + closest(lib, name))


def iter_plays(path):
    """Yield (label, artist, title, lib_id, count, recorded).

    count is None if unparseable. recorded is (name, album) when the file also
    says which song the id was written for, so a stale id can be caught.
    """
    p = Path(path)
    if p.suffix.lower() == ".csv":  # spreadsheet from 01b_pick_plays.py --template
        with open(p, encoding="utf-8-sig", newline="") as f:
            for n, row in enumerate(csv.DictReader(f), start=2):
                raw = (row.get("plays") or "").strip()
                if raw in ("", "0"):
                    continue
                a, t = (row.get("artist") or "").strip(), (row.get("title") or "").strip()
                label = f"row {n} ({a} - {t})"
                recorded = (f"{a} - {t}", row.get("album")) if a and t else None
                try:
                    yield label, "", "", int(row["id"]), int(float(raw)), recorded
                except (KeyError, ValueError):
                    yield label, "", "", None, None, None
        return
    for n, raw in enumerate(p.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or (line.startswith("#") and not re.match(r"#\d", line)):
            continue  # blank line or "# comment"
        cm = re.search(r"\s+#(?!\d)\s*(.*)$", line)  # trailing "  # Artist - Title" written by 01b
        line = re.sub(r"\s+#(?!\d).*$", "", line)  # trailing "  # comment"
        artist, title, lib_id, count = parse_line(line)
        recorded = (cm.group(1).strip(), None) if cm and lib_id is not None and " - " in cm.group(1) else None
        yield f"line {n}: '{raw.strip()}'", artist, title, lib_id, count, recorded


def parse_time(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M").astimezone()


def next_filename(out_dir, today):
    n = 0
    while True:
        p = out_dir / f"music-scrobble-{today}-{n}.csv"
        if not p.exists():
            return p
        n += 1


def main():
    ap = argparse.ArgumentParser(description="Build a scrobble CSV from plays.txt")
    ap.add_argument("plays_file")
    ap.add_argument("--library", default="library.csv")
    ap.add_argument("--out-dir", default=".")
    ap.add_argument("--start", type=parse_time, help='first play starts at "YYYY-MM-DD HH:MM" (local time)')
    ap.add_argument("--end", type=parse_time, help='last play ends at "YYYY-MM-DD HH:MM" (local time)')
    ap.add_argument("--days-ago", type=int, metavar="N", help="place the plays N days back (ends at this time of day)")
    ap.add_argument("--date", type=lambda s: datetime.strptime(s, "%Y-%m-%d").date(),
                    help="place the plays on this day, YYYY-MM-DD (ends at this time of day)")
    ap.add_argument("--shuffle", action="store_true", help=argparse.SUPPRESS)  # old flag, shuffling is now the default
    ap.add_argument("--no-shuffle", action="store_true", help="keep songs grouped in file order instead of shuffling")
    ap.add_argument("--seed", type=int, help="make the shuffle repeatable")
    args = ap.parse_args()
    if sum(x is not None for x in (args.start, args.end, args.days_ago, args.date)) > 1:
        sys.exit("Use only one of --start, --end, --days-ago, --date.")

    lib = load_library(args.library)
    playlist, problems, remapped = [], [], []
    for label, artist, title, lib_id, count, recorded in iter_plays(args.plays_file):
        if count is None:
            problems.append(f"{label}: could not read id/plays")
            continue
        if count == 0:
            continue
        if recorded and lib_id is not None:
            row, moved, err = resolve_recorded(lib, lib_id, *recorded)
            if moved:
                remapped.append(f'{label} -> #{row["id"]}')
        else:
            row, err = resolve(lib, artist, title, lib_id)
        if err:
            problems.append(f"{label}: {err}")
            continue
        print(f'  {count:>3} x  {row["artist"]} - {row["title"]}')
        playlist.extend([row] * count)

    if problems:
        print("\nFix these and run again (nothing written):", file=sys.stderr)
        for p in problems:
            print("  " + p, file=sys.stderr)
        sys.exit(1)
    if not playlist:
        sys.exit("plays file is empty.")
    if remapped:
        print(f"\nNote: {len(remapped)} row(s) had an id that no longer matches library.csv "
              "(it was re-scanned); matched by artist/title instead:", file=sys.stderr)
        for r in remapped:
            print("  " + r, file=sys.stderr)

    if not args.no_shuffle:
        random.Random(args.seed).shuffle(playlist)

    total = timedelta(milliseconds=sum(r["durationMs"] for r in playlist))
    now = datetime.now().astimezone()
    if args.date:
        args.days_ago = (now.date() - args.date).days
    if args.days_ago is not None:
        if args.days_ago < 0:
            sys.exit("--days-ago/--date must not be in the future.")
        args.end = now - timedelta(days=args.days_ago)
    start = args.start or ((args.end or now) - total)
    end = start + total

    if start < now - timedelta(days=MAX_AGE_DAYS):
        print(f"\nWARNING: first play is older than {MAX_AGE_DAYS} days; Last.fm will reject it.", file=sys.stderr)
    if end > now + timedelta(hours=2):
        print("\nWARNING: plays end more than 2h in the future; Last.fm will reject them.", file=sys.stderr)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = next_filename(out_dir, end.strftime("%Y-%m-%d"))

    fields = ["timeHuman", "timeMs", "artist", "track", "album", "albumArtist", "durationMs"]
    t = start
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in playlist:
            w.writerow({
                "timeHuman": t.strftime("%Y-%m-%d %H:%M:%S %z"),
                "timeMs": int(t.timestamp() * 1000),
                "artist": r["artist"],
                "track": r["title"],
                "album": r["album"],
                "albumArtist": r["albumArtist"],
                "durationMs": r["durationMs"],
            })
            t += timedelta(milliseconds=r["durationMs"])

    print(f"\n{len(playlist)} plays, {start:%Y-%m-%d %H:%M} -> {end:%Y-%m-%d %H:%M} -> {out}")


if __name__ == "__main__":
    main()
