#!/usr/bin/env python3
"""Collect every movie streaming (by subscription) on our platforms into data.json.

Availability comes from TMDB's watch providers (powered by JustWatch); film
details (director, country, runtime, genres) from TMDB and are cached in
cache.json, so a refresh only looks up films it hasn't seen before.
state.json remembers when each film first appeared on each platform and
region, which gives the site its "New" view and the list of titles that left.

The TMDB key (v3 api key or v4 read token) comes from the TMDB_API_KEY
environment variable or a .tmdb_key file next to this script.

Usage: python3 fetch.py [--only Criterion ...]
"""

import argparse
import http.client
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
SIX = ["RO", "US", "GB", "IT", "DE", "FR"]

# Platform -> (names TMDB may list it under, regions to check). Order is the
# order of the site's Platforms pills.
PLATFORMS = {
    "Criterion": (["Criterion Channel"], ["US"]),
    "Kanopy": (["Kanopy"], ["US"]),
    "HBO": (["HBO Max", "Max"], ["RO"]),
    "Apple TV": (["Apple TV", "Apple TV Plus", "Apple TV+"], ["US"]),  # the subscription; the store is "Apple TV Store"
    "Netflix": (["Netflix"], SIX),
}

AWAY = 30  # days a film must be off the site to count as new when it returns

TMDB_API = "https://api.themoviedb.org/3"
POSTER = "https://image.tmdb.org/t/p/w185"
COUNTRY_SHORT = {"United States of America": "USA", "United Kingdom": "UK",
                 "Soviet Union": "USSR", "Union of Soviet Socialist Republics": "USSR"}
# Fixes for wrong TMDB production countries, keyed by TMDB id.
COUNTRY_OVERRIDES = {218: "USA",  # The Terminator; TMDB lists UK first
                     280: "USA"}  # Terminator 2: Judgment Day; TMDB lists France first


def load_key():
    key = os.environ.get("TMDB_API_KEY")
    if not key and (HERE / ".tmdb_key").exists():
        key = (HERE / ".tmdb_key").read_text().strip()
    if not key:
        sys.exit("No TMDB key: set TMDB_API_KEY or create .tmdb_key next to this script.")
    return key


KEY = ""


def tmdb_get(path, **params):
    """GET a TMDB endpoint, retrying rate limits and network errors."""
    headers = {"Accept": "application/json"}
    if len(KEY) > 40:
        headers["Authorization"] = f"Bearer {KEY}"
    else:
        params["api_key"] = KEY
    url = f"{TMDB_API}{path}?{urllib.parse.urlencode(params)}"
    for attempt in range(6):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code != 429 and e.code < 500:
                raise
        except (OSError, http.client.HTTPException):  # dropped connections, timeouts
            pass
        time.sleep(2 ** attempt)
    raise RuntimeError(f"TMDB request kept failing: {path}")


def provider_id(region, names):
    wanted = {n.lower() for n in names}
    for p in tmdb_get("/watch/providers/movie", watch_region=region)["results"]:
        if p["provider_name"].lower() in wanted:
            return p["provider_id"]
    return None


def discover(pid, region):
    """TMDB ids of every movie on a provider's subscription tier in a region."""
    params = dict(watch_region=region, with_watch_providers=pid,
                  with_watch_monetization_types="flatrate", sort_by="popularity.desc",
                  include_adult="false")
    first = tmdb_get("/discover/movie", page=1, **params)
    pages = min(first["total_pages"], 500)
    results = list(first["results"])
    with ThreadPoolExecutor(8) as pool:
        for data in pool.map(lambda p: tmdb_get("/discover/movie", page=p, **params), range(2, pages + 1)):
            results.extend(data["results"])
    if first["total_pages"] > 500:
        print(f"  ! only the first 10,000 of {first['total_results']} titles", file=sys.stderr)
    return {m["id"]: m.get("popularity") or 0 for m in results}


def details(mid):
    """The film fields the site shows, from one TMDB call."""
    try:
        d = tmdb_get(f"/movie/{mid}", append_to_response="credits")
    except RuntimeError:
        return None  # left out of the cache, so the next run tries again
    if not d:
        return None
    directors = [c["name"] for c in (d.get("credits") or {}).get("crew", []) if c.get("job") == "Director"]
    countries = [COUNTRY_SHORT.get(c["name"], c["name"]) for c in d.get("production_countries", [])]
    return {
        "title": d.get("title") or "",
        "orig": d.get("original_title") or "",
        "lang": d.get("original_language") or "",
        "year": (d.get("release_date") or "")[:4],
        "director": ", ".join(directors[:3]),
        "country": countries[0] if countries else "",
        "runtime": d.get("runtime") or 0,
        "genres": ", ".join(g["name"] for g in d.get("genres", [])),
        "poster": POSTER + d["poster_path"] if d.get("poster_path") else "",
        "rating": round(d.get("vote_average") or 0, 1),
        "votes": d.get("vote_count") or 0,
    }


def slim(f):
    """A film as data.json stores it: small enough for a phone. The site builds the
    Letterboxd link from the id and the poster URL from its path, and an empty
    field or an original title equal to the title is left out."""
    f = {k: v for k, v in f.items() if k not in ("lb", "pop")}
    f["poster"] = f.get("poster", "").removeprefix(POSTER)
    if f.get("orig") == f.get("title"):
        f["orig"] = ""
    return {k: v for k, v in f.items() if v != ""}


def read_json(name, default):
    p = HERE / name
    return json.loads(p.read_text()) if p.exists() else default


def write_json(name, obj, **kw):
    tmp = HERE / (name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, **kw))
    tmp.replace(HERE / name)


# data.json's films as a table: the column names once, then one row per film ("" where a field is
# empty), and where it streams as "platform number:regions", e.g. "1:RO,US;5:US". Repeating every
# field name for 24,000 films made the file twice the size, and a phone has to read all of it.
COLS = ["id", "title", "orig", "lang", "year", "director", "country", "runtime", "genres", "poster",
        "rating", "votes", "lb", "lbn", "added", "where"]
LB_PULL = 2000  # Top rated: ratings a film's Letterboxd average is weighed against (index.html's LB_PULL)
TOP = 60  # films in top.json: the site's first screen, drawn before the whole catalog arrives


def pack_where(where, names):
    return ";".join(f"{names.index(s)}:{','.join(rs)}" for s, rs in where.items())


def write_site(films, platforms, generated_at):
    """data.json (every film, as a table) and top.json (the first screen as the site opens:
    Top rated, every platform and region), in the same format."""
    names = [p["name"] for p in platforms]
    # Letterboxd's average and number of ratings, from fetch_ratings.py's letterboxd.json.
    lbd = read_json("letterboxd.json", {})
    films = [{k: v for k, v in f.items() if k not in ("lb", "lbn")} for f in films]
    for f in films:
        got = lbd.get(str(f["id"]))
        if got and got[0] is not None:
            f["lb"], f["lbn"] = got[0], got[1]
    unknown = {c for f in films for c in f} - set(COLS)
    assert not unknown, f"columns missing from COLS: {unknown}"

    def table(fs):
        return [[pack_where(f[c], names) if c == "where" else f.get(c, "") for c in COLS] for f in fs]

    # Top rated as the site works it out (index.html's score): the Letterboxd average pulled toward the
    # Letterboxd mean as if by LB_PULL more ratings; a film Letterboxd hasn't rated (or we haven't
    # checked yet) gets its TMDB rating, halved to the same 5-point scale and pulled toward TMDB's mean.
    rated = [f for f in films if f.get("votes", 0) >= 50]
    mean = sum(f["rating"] for f in rated) / len(rated) if rated else 6.5
    lbr = [f for f in films if f.get("lbn", 0) >= 100]
    lbmean = sum(f["lb"] for f in lbr) / len(lbr) if lbr else 3.3

    def score(f):
        if "lb" in f:
            return (f["lbn"] * f["lb"] + LB_PULL * lbmean) / (f["lbn"] + LB_PULL)
        return (f.get("votes", 0) * f.get("rating", 0) + 500 * mean) / (f.get("votes", 0) + 500) / 2
    top = sorted(films, key=score, reverse=True)[:TOP]
    head = {"generated_at": generated_at, "platforms": platforms, "mean": mean, "lbmean": lbmean, "cols": COLS}
    write_json("data.json", {**head, "rows": table(films)}, separators=(",", ":"))
    write_json("top.json", {**head, "rows": table(top)}, separators=(",", ":"))


def read_site():
    """data.json back as (films, platforms, generated_at), the films as write_site takes them."""
    d = read_json("data.json", None)
    names = [p["name"] for p in d["platforms"]]
    films = []
    for r in d["rows"]:
        f = {c: v for c, v in zip(d["cols"], r) if v != ""}
        f["where"] = {names[int(i)]: rs.split(",") for i, rs in
                      (x.split(":") for x in f.get("where", "").split(";") if x)}
        films.append(f)
    return films, d["platforms"], d["generated_at"]


def track(state, where, today):
    """Update state.json's first/last seen per film, platform and region with this run's
    availability; return the keys seen now and the date each film counts as added.

    A film is new when the site first shows it: its earliest first-seen date on any platform and
    region, including ones it has since left. One a platform newly brings in isn't new if it was
    already on another, and a baseline entry (an empty date) means it was there from the start.
    A film back after more than AWAY days off the site is new again: all its first dates restart."""
    # A platform and region seen for the first time is a baseline, not a week of new arrivals.
    known = {k.split("|", 1)[1] for k in state}
    last_seen = {}
    for k, e in state.items():
        mid = int(k.split("|", 1)[0])
        last_seen[mid] = max(last_seen.get(mid, ""), e.get("last", ""))
    away = (dt.date.fromisoformat(today) - dt.timedelta(days=AWAY)).isoformat()
    current = set()
    for mid, svcs in where.items():
        for platform, regions in svcs.items():
            for r in regions:
                k = f"{mid}|{platform}|{r}"
                current.add(k)
                e = state.setdefault(k, {"first": today if f"{platform}|{r}" in known else ""})
                e["last"] = today
    returned = {mid for mid in where if mid in last_seen and last_seen[mid] < away}
    for k, e in state.items():
        if int(k.split("|", 1)[0]) in returned:
            e["first"] = today

    added = {}
    for k, e in state.items():
        mid = int(k.split("|", 1)[0])
        added[mid] = min(added.get(mid, e["first"]), e["first"])
    return current, added


def main():
    global KEY
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", action="append", choices=list(PLATFORMS), help="limit to these platforms")
    args = ap.parse_args()
    KEY = load_key()
    platforms = {k: v for k, v in PLATFORMS.items() if not args.only or k in args.only}
    today = dt.date.today().isoformat()

    # Availability: film id -> {platform: [regions]}, plus popularity.
    where, pop, checked = {}, {}, []
    for platform, (names, regions) in platforms.items():
        for region in regions:
            pid = provider_id(region, names)
            if pid is None:
                print(f"  {platform} {region}: not on TMDB, skipped")
                continue
            found = discover(pid, region)
            checked.append(f"{platform}|{region}")
            for mid, p in found.items():
                where.setdefault(mid, {}).setdefault(platform, []).append(region)
                pop[mid] = max(pop.get(mid, 0), p)
            print(f"  {platform} {region}: {len(found)} films")
    if not where:
        sys.exit("No films found; not overwriting data.json")

    # Details, cached by TMDB id.
    cache = read_json("cache.json", {})
    todo = [mid for mid in where if str(mid) not in cache]
    print(f"  details: {len(todo)} new of {len(where)}")
    with ThreadPoolExecutor(4) as pool:
        for i, (mid, d) in enumerate(zip(todo, pool.map(details, todo)), 1):
            if d:
                cache[str(mid)] = d
            if i % 500 == 0:  # keep progress if a long first run fails
                write_json("cache.json", cache)
    write_json("cache.json", cache)
    if missing := sum(str(mid) not in cache for mid in todo):
        print(f"  ! {missing} films without details this time; they're left out until the next run")

    state = read_json("state.json", {})
    current, added = track(state, where, today)
    write_json("state.json", state, indent=0)

    films = []
    for mid, svcs in where.items():
        d = cache.get(str(mid))
        if not d:
            continue
        if mid in COUNTRY_OVERRIDES:
            d = {**d, "country": COUNTRY_OVERRIDES[mid]}
        films.append(slim({"id": mid, **d, "added": added[mid],
                           "where": {s: sorted(rs, key=lambda r: SIX.index(r) if r in SIX else 99)
                                     for s, rs in svcs.items()}}))

    # Titles that left a platform in the past 30 days. Only the platforms checked
    # in this run are compared, so --only never marks the others as gone.
    month_ago = (dt.date.today() - dt.timedelta(days=30)).isoformat()
    gone = []
    for k, e in state.items():
        mid, platform, region = k.split("|")
        if f"{platform}|{region}" in checked and k not in current and e["last"] >= month_ago:
            d = cache.get(mid)
            if d:
                gone.append({"id": int(mid), "title": d["title"], "year": d["year"], "platform": platform,
                             "region": region, "last": e["last"]})

    # The site doesn't show what left, so it's kept apart from the data the page downloads.
    write_json("gone.json", gone, separators=(",", ":"))
    write_site(films, [{"name": s, "regions": r} for s, (_, r) in platforms.items()],
               dt.datetime.now().isoformat(timespec="seconds"))
    print(f"{len(films)} films written to data.json")


if __name__ == "__main__":
    main()
