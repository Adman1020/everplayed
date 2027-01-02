"""The Insights page: patterns and records worked out from the history. Only ever reads it."""
import time
from collections import Counter, defaultdict
from datetime import date

from . import stats

# What "the same thing" is for each type: music goes by artist, TV by show, and films by film.
BY = {"music": "artist", "tv": "show", "movie": "movie"}
NAMED = {"artist": "artist", "show": "show_id", "movie": "item_id"}  # the filter that picks one of them
LONG = 400  # days. Longer periods are shown by month and year, shorter ones by day and month.


def _rows(con, kind, before):
    return con.execute(
        "SELECT p.id, p.played_at AS at, p.item_id AS item, i.title, i.artist, i.artist_key, i.show_id, i.year, s.title AS show"
        " FROM live p JOIN items i ON i.id=p.item_id LEFT JOIN shows s ON s.id=i.show_id"
        " WHERE i.kind=? AND NOT p.undated AND p.played_at<? ORDER BY p.played_at", (stats.KINDS[kind], before)).fetchall()


def _day(ordinal):
    return date.fromordinal(ordinal).isoformat()


def _streak(days):
    """(length, first day, last day) of the longest run of days in a row."""
    best, start, last = (0, 0, 0), None, None
    for d in sorted(days):
        if last is None or d != last + 1:
            start = d
        best, last = max(best, (d - start + 1, start, d), key=lambda b: b[0]), d
    return best


def _comeback(plays, active):
    """The thing that was returned to after the longest break, counting only days when something was played.

    Counting that way means a stretch with no history at all isn't taken for a break.
    """
    order, seen, best = {d: n for n, d in enumerate(sorted(active))}, {}, None
    totals = Counter(ref for _, ref in plays)
    for d, ref in plays:
        if ref in seen and totals[ref] >= 10 and (not best or order[d] - order[seen[ref]] > best[0]):
            best = (order[d] - order[seen[ref]], ref, seen[ref], d)
        seen[ref] = d
    return best if best and best[0] >= 90 else None


def insights(con, kind="music", start=None, end=None):
    if kind not in BY:
        raise ValueError("type must be music, movie or tv")
    by, now = BY[kind], int(time.time())
    end = min(end or now + 1, now + 1)
    column = {"artist": "artist_key", "show": "show_id", "movie": "item"}[by]
    everything = _rows(con, kind, end)
    # Ticked off together, so the dates are right enough for a year but say nothing about a day.
    ticked = {p for g in stats.marked_together(con) for p in g["play_ids"]} if kind != "music" else set()
    first_time, new, rows, names = {}, [], [], {}
    for r in everything:
        ref = r[column]
        names[ref] = r["artist"] or r["show"] or r["title"]
        inside = r["at"] >= (start or 0)
        if ref not in first_time:
            first_time[ref] = r["at"]
            if inside:
                new.append(ref)
        if inside:
            rows.append(r)
    out = {"type": kind, "by": by, "plays": len(rows)}
    if not rows:
        return out

    faces = {}

    def face(ref):
        if ref not in faces:
            filters = {NAMED[by]: names[ref] if by == "artist" else ref}
            got = next(iter(stats.top(con, by, 1, **filters)), {})
            faces[ref] = {k: got.get(k) for k in ("name", "image", "item_id", "show_id", "year") if got.get(k) is not None}
        return faces[ref]

    def song(item):
        r = titles[item]
        return {"item_id": item, "name": r["title"], "artist": r["artist"]}

    local = [time.localtime(r["at"]) for r in rows]
    ordinals = [date(t.tm_year, t.tm_mon, t.tm_mday).toordinal() for t in local]
    titles = {r["item"]: r for r in rows}
    days, totals = Counter(ordinals), Counter(r[column] for r in rows)
    long = (ordinals[-1] - ordinals[0]) > LONG
    out |= {"first": rows[0]["at"], "last": rows[-1]["at"], "different": len(totals), "new": len(new),
            "active_days": len(days), "days": ordinals[-1] - ordinals[0] + 1, "long": long}

    # Plays per day, or per month when there are years of them.
    out["calendar"] = [{"date": d, "plays": n} for d, n in sorted(Counter(f"{t.tm_year}-{t.tm_mon:02}" for t in local).items())] if long \
        else [{"date": _day(d), "plays": n} for d, n in sorted(days.items())]

    # Noon exactly is how a play is stored when only its day is known.
    hours = [[0] * 24 for _ in range(7)]
    for r, t in zip(rows, local, strict=True):
        if r["id"] not in ticked and (t.tm_hour, t.tm_min, t.tm_sec) != (12, 0, 0):
            hours[t.tm_wday][t.tm_hour] += 1
    out["hours"], out["timed"] = hours, sum(map(sum, hours))

    # Each year, or each month, and what it was mostly about.
    groups = {}
    for d in range(ordinals[0], ordinals[-1] + 1):  # with the empty ones, so gaps show as gaps
        groups.setdefault(_day(d)[:4 if long else 7], [])
    for r, t in zip(rows, local, strict=True):
        groups[f"{t.tm_year}" if long else f"{t.tm_year}-{t.tm_mon:02}"].append(r)
    fresh = Counter(time.strftime("%Y" if long else "%Y-%m", time.localtime(first_time[ref])) for ref in new)
    out["chapters"] = []
    for label, inside in groups.items():
        if not inside:
            out["chapters"].append({"date": label, "plays": 0, "new": 0})
            continue
        ref, n = Counter(r[column] for r in inside).most_common(1)[0]
        chapter = {"date": label, "plays": len(inside), "new": fresh[label], "top": face(ref) | {"plays": n}}
        if kind == "music":
            item, n = Counter(r["item"] for r in inside).most_common(1)[0]
            chapter["track"] = song(item) | {"plays": n}
        out["chapters"].append(chapter)

    # The favourites, and when each of them was played.
    if by != "movie":
        labels = [c["date"] for c in out["chapters"]]
        per = {label: Counter(r[column] for r in inside) for label, inside in groups.items()}
        out["favourites"] = [face(ref) | {"plays": n, "over_time": [per[label][ref] for label in labels]} for ref, n in totals.most_common(9)]
    else:
        out["decades"] = [{"decade": d, "plays": n} for d, n in sorted(Counter(r["year"] // 10 * 10 for r in rows if r["year"]).items())]

    fresh_refs = set(new)
    found = [(ref, n) for ref, n in totals.most_common() if ref in fresh_refs][:5]
    # With the whole history in view everything is new, so that would only repeat the favourites.
    out["discoveries"] = [face(ref) | {"plays": n, "first": first_time[ref]} for ref, n in found] if start and by != "movie" else []

    # Records. Anything ticked off in bulk doesn't count as a busy day.
    real = [(d, r) for d, r in zip(ordinals, rows, strict=True) if r["id"] not in ticked]
    records = out["records"] = {}
    if real:
        d, n = Counter(d for d, _ in real).most_common(1)[0]
        records["busiest_day"] = {"date": _day(d), "plays": n}
        if by != "movie":
            (d, ref), n = Counter((d, r[column]) for d, r in real).most_common(1)[0]
            records["binge"] = {"date": _day(d), "plays": n, "what": face(ref)}
    if kind == "music":
        (d, item), n = Counter((d, r["item"]) for d, r in real).most_common(1)[0]
        records["repeat"] = {"date": _day(d), "plays": n, "what": song(item)}
    length, a, b = _streak(days)
    if length > 1:
        records["streak"] = {"days": length, "from": _day(a), "to": _day(b)}
    if by != "movie" and (back := _comeback([(d, r[column]) for d, r in real], days)):
        records["comeback"] = {"what": face(back[1]), "from": _day(back[2]), "to": _day(back[3])}
    if by == "movie" and totals.most_common(1)[0][1] > 1:
        ref, n = totals.most_common(1)[0]
        records["rewatched"] = {"what": face(ref), "plays": n}

    # The same date in earlier years.
    today = date.fromtimestamp(now)
    past = defaultdict(list)
    if not start:
        for t, r in zip(local, rows, strict=True):
            if (t.tm_mon, t.tm_mday) == (today.month, today.day) and t.tm_year < today.year and r["id"] not in ticked:
                past[t.tm_year].append(r)
    out["on_this_day"] = []
    for year, inside in sorted(past.items(), reverse=True):
        ref, n = Counter(r[column] for r in inside).most_common(1)[0]
        out["on_this_day"].append({"year": year, "plays": len(inside), "top": face(ref) | {"plays": n}})
    return out
