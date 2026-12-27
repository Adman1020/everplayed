"""Viewing history files from Netflix and Prime Video.

Netflix: NetflixViewingHistory.csv (one profile, titles and dates) or ViewingActivity.csv from the full data request.
Prime Video: the file from Amazon's data request, whose columns Amazon doesn't document, so they're found by name; or the
CSV or JSON made by the "watch history exporter" browser script.

None of them say whether something was finished, and most give the show, season and episode as one line of text.
"""
import re
import time
from datetime import datetime, timezone

DAY = 86400
SEASON = (r"(?:season|series|part|volume|vol\.?|book|chapter|collection|staffel|teil|saison|partie|temporada|parte|"
          r"stagione|seizoen|deel|säsong|sæson|sesong|kausi|sezon|seria|série)")
EPISODE = r"(?:episode|folge|épisode|episodio|episódio|aflevering|avsnitt|afsnit|jakso|odcinek|bölüm)"
UNKNOWN = "Unknown episode"


class NeedsProfile(Exception):
    pass


# ---------- titles ----------

def _episode(text):
    """(number, title) from "Pilot", "Episode 3", "Pilot (Episode 1)" or 'Episode 1: "Pilot"'."""
    text = text.strip()
    if m := re.fullmatch(rf"{EPISODE}\s*(\d+)", text, re.I):
        return int(m[1]), text
    if m := re.fullmatch(rf"(.+?)\s*\({EPISODE}\s*(\d+)\)", text, re.I):
        return int(m[2]), m[1]
    if m := re.fullmatch(rf"{EPISODE}\s*(\d+)\s*[:\-–]\s*(.+)", text, re.I):
        return int(m[1]), m[2].strip(' "“”') or text
    return None, text.strip(' "“”') or UNKNOWN


def split_title(title):
    """What an episode's line of text says, or None for a film."""
    title = title.strip()
    m = re.fullmatch(rf"(?P<show>.+?)\s*[:\-–,]\s+(?P<label>{SEASON}\s*(?P<n>\d+)[^:]*|limited series|mini-?series)\s*[:\-–]\s+(?P<ep>.+)", title, re.I) \
        or re.fullmatch(r"(?P<show>.+?): (?P=show) (?P<n>\d+): (?P<ep>.+)", title, re.I)  # Stranger Things: Stranger Things 3: ...
    if m:
        number, name = _episode(m["ep"])
        return {"show": m["show"], "season": int(m["n"]) if m["n"] else 1, "episode": number, "title": name}
    if m := re.fullmatch(rf"(?P<show>.+?): (?P<ep>.+\({EPISODE}\s*\d+\))", title, re.I):
        number, name = _episode(m["ep"])
        return {"show": m["show"], "season": None, "episode": number, "title": name}


def split_season(title):
    """("The Boys", 2) from "The Boys - Season 2"."""
    m = re.fullmatch(rf"(.+?)\s*[:\-–,]?\s*\(?\b{SEASON}\s*(\d+)\)?", title.strip(), re.I)
    return (m[1], int(m[2])) if m else (title.strip(), None)


# ---------- dates ----------

def read_dates(values):
    """Unix times for a whole column, and whether it only has days. Looks at every row to tell 3/4 from 4/3."""
    values = [str(v or "").strip() for v in values]
    if all(v.isdigit() for v in values if v):
        return [int(v) // (1000 if len(v) > 11 else 1) if v else 0 for v in values], False
    parts = [re.match(r"(\d{1,4})[./-](\d{1,2})[./-](\d{1,4})\.?(?:[T ,]+(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?\s*([AaPp][Mm])?)?", v)
             for v in values]
    found = [p for p in parts if p]
    if not found:
        raise ValueError("The dates in this file couldn't be read.")
    days_only = all(p[4] is None for p in found)

    def build(p, order):
        if not p:
            return 0
        got = dict(zip(order, (int(p[1]), int(p[2]), int(p[3])), strict=True))
        year = got["y"] + 2000 if got["y"] < 100 else got["y"]
        if days_only:  # the time isn't known, so the middle of that day here
            return int(datetime(year, got["m"], got["d"], 12).timestamp())
        hour = int(p[4]) % 12 + (12 if p[7].lower() == "pm" else 0) if p[7] else int(p[4])
        return int(datetime(year, got["m"], got["d"], hour, int(p[5]), int(p[6] or 0), tzinfo=timezone.utc).timestamp())

    readings = []
    for order in ("ymd",) if len(found[0][1]) == 4 else (("mdy", "dmy") if time.tzname[0] in ("EST", "CST", "MST", "PST") else ("dmy", "mdy")):
        try:
            times = [build(p, order) for p in parts]
        except ValueError:
            continue  # a thirteenth month, so not this one
        line = [t for t in times if t]
        # These files are in date order, nearly always newest first.
        rises = sum(a < b for a, b in zip(line, line[1:], strict=False))
        falls = sum(a > b for a, b in zip(line, line[1:], strict=False))
        readings.append((sum(t > time.time() + DAY for t in line) + min(rises, falls), rises > falls, len(readings), times))
    if not readings:
        raise ValueError("The dates in this file couldn't be read.")
    return min(readings)[3], days_only


def _seconds(value, header=""):
    value = str(value or "").strip()
    if m := re.fullmatch(r"(?:(\d+):)?(\d+):(\d+)(?:\.\d+)?", value):
        return int(m[1] or 0) * 3600 + int(m[2]) * 60 + int(m[3])
    try:
        n = float(value)
    except ValueError:
        return None
    return int(n / 1000 if "ms" in header or "milli" in header or n > DAY else n * 60 if "minute" in header else n)


# ---------- deciding what was watched ----------

def _watched(sessions):
    """Join sittings into plays and leave out what was barely started. Each session: at, seconds, what (a report)."""
    def group(s):
        return s["what"].get("show") or s["what"]["title"]
    longest, titles, out = {}, {}, []
    for s in sessions:
        longest[group(s)] = max(longest.get(group(s), 0), s["seconds"] or 0)
        titles.setdefault((s["what"]["kind"], group(s), s["what"].get("season"), s["what"]["title"]), []).append(s)
    for (kind, name, _, title), sittings in titles.items():
        # Without lengths to go by: most of an hour and a quarter is a film, and most of the show's longest is an episode.
        whole = 75 * 60 if kind == "movie" else longest[name] * 0.8
        least = 10 * 60 if kind == "movie" else max(120, min(600, longest[name] / 2))
        sittings.sort(key=lambda s: s["at"])
        i = 0
        while i < len(sittings):
            first, total, last, timed = sittings[i]["at"], 0, sittings[i], False
            while i < len(sittings) and (sittings[i] is last or (
                    sittings[i]["at"] - first < 30 * 3600 and total < whole and title != UNKNOWN)):
                last = sittings[i]
                timed = timed or last["seconds"] is not None
                total += last["seconds"] or 0
                i += 1
            if not timed or total >= least:
                out.append(last)
    return out


def _choose(rows, column, wanted):
    """Only one person's rows. Full exports hold everyone in the household."""
    names = sorted({(r.get(column) or "").strip() for r in rows} - {""}) if column else []
    if not names or len(names) == 1 and not wanted:
        return rows
    match = next((n for n in names if n.casefold() == (wanted or "").strip().casefold()), None)
    if not match:
        raise NeedsProfile(f"This file has the history of {'more than one profile' if len(names) > 1 else 'one profile'}: "
                           f"{', '.join(names)}. Enter yours in the profile box and import it again.")
    return [r for r in rows if (r.get(column) or "").strip() == match]


def _reports(rows, dates, what, seconds=lambda r: None):
    sessions = []
    for row, at in zip(rows, dates, strict=True):
        got = what(row)
        if got and at:
            sessions.append({"at": at, "seconds": seconds(row), "what": got, "row": row})
    kept = _watched(sessions)
    return [s["what"] | {"played_at": s["at"], "raw": s["row"],
                         "source_id": f"{s['at']}|{s['what'].get('show') or ''}|{s['what'].get('season') or ''}|{s['what']['title']}"}
            for s in kept], len(rows) - len(kept)


def nameless(title):
    """Netflix blanks the name of some shows it no longer has, leaving ": Episode 1" or ": Season 2: Pilot"."""
    return title.lstrip().startswith(":")


def _what(title):
    title = (title or "").strip()
    if not title or nameless(title):
        return None
    return {"kind": "episode"} | ep if (ep := split_title(title)) else {"kind": "movie", "title": title}


def netflix_list(rows):
    dates, _ = read_dates([r["date"] for r in rows])
    out, skipped = _reports(rows, dates, lambda r: _what(r["title"]))
    # Netflix's day and the real time can fall either side of midnight.
    return "netflix-list", [r | {"window": 26 * 3600} for r in out], skipped


def netflix_full(rows, profile):
    mine = _choose(rows, "profile name", profile)
    dates, _ = read_dates([r["start time"] for r in mine])
    out, skipped = _reports(mine, dates, lambda r: None if (r.get("supplemental video type") or "").strip() else _what(r["title"]),
                            lambda r: _seconds(r["duration"]))
    return "netflix", [r | {"window": 26 * 3600} for r in out], skipped


def prime_page(rows):
    """From the browser script: a title such as "The Boys - Season 2" with the episode beside it."""
    def what(r):
        if not (r.get("episode title") or "").strip():
            return {"kind": "movie", "title": r["title"].strip()} if "series" not in (r.get("type") or "").lower() else \
                dict(zip(("show", "season"), split_season(r["title"]), strict=True)) | {"kind": "episode", "title": UNKNOWN, "episode": None}
        show, season = split_season(r["title"])
        number, name = _episode(r["episode title"])
        return {"kind": "episode", "show": show, "season": season, "episode": number, "title": name}
    dates, _ = read_dates([r["date watched"] for r in rows])
    out, skipped = _reports(rows, dates, what)
    return "prime-page", out, skipped


def prime_full(rows, profile):
    head = list(rows[0])

    def column(*tests):
        return next((h for t in tests for h in head if t(h)), None)
    date = column(lambda h: h.startswith("playback start"), lambda h: h == "playback hour", lambda h: "datetime" in h, lambda h: "date" in h)
    length = column(lambda h: h == "seconds viewed", lambda h: "duration" in h, lambda h: "seconds" in h)
    material = column(lambda h: "material" in h)
    if not date:
        raise ValueError(f"Couldn't find the date in this Prime Video file. Its columns are: {', '.join(head)}.")

    def what(r):
        sort = (r.get(material) or "").strip().lower() if material else ""
        title = (r.get("title") or "").strip()
        if sort in ("promo", "trailer") or not title:
            return None
        got = _what(title)
        if got["kind"] == "movie" and sort != "feature":
            show, season = split_season(title)
            if season or sort == "full":
                return {"kind": "episode", "show": show, "season": season, "episode": None, "title": UNKNOWN}
        return {"kind": "movie", "title": title} if sort == "feature" else got
    mine = _choose(rows, column(lambda h: h == "profile name", lambda h: h == "profile"), profile)
    dates, _ = read_dates([r[date] for r in mine])
    out, skipped = _reports(mine, dates, what, lambda r: _seconds(r[length], length) if length else None)
    return "prime" if length or material else "prime-titles", out, skipped


def recognise(head):
    """The reader for a CSV with these (lower case) columns, or None. Each takes (rows, profile)."""
    head = set(head)
    if head == {"title", "date"}:
        return lambda rows, profile: netflix_list(rows)
    if {"profile name", "start time", "duration", "title"} <= head:
        return netflix_full
    if {"date watched", "title", "episode title"} <= head:
        return lambda rows, profile: prime_page(rows)
    if "title" in head and "artist" not in head and any(h.startswith("playback") or h == "seconds viewed" for h in head):
        return prime_full


def prime_json(rows):
    return prime_page([{"date watched": r.get("dateWatched"), "title": r.get("title") or "", "episode title": r.get("episodeTitle"),
                        "type": r.get("type")} for r in rows])
