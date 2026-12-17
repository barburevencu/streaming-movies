#!/usr/bin/env python3
"""Letterboxd's average rating for each film, for the site's Top rated sort.

TMDB's ratings come from a mainstream crowd (Forrest Gump near the top); Letterboxd's members are
film lovers, and every film on the site already links to its Letterboxd page. Each film's page
says its average and how many ratings it has; they are kept in letterboxd.json as
{tmdb id: [average, number of ratings, date checked]}, with null for a film Letterboxd doesn't have.

A run looks up films it has never checked first (most-voted on TMDB first), then rechecks the
ones checked longest ago, until it runs out of time, and rewrites data.json and top.json with
the ratings. Run after fetch.py:  python3 fetch_ratings.py [minutes, default 40]
"""
import datetime as dt
import json
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request

import fetch

STALE = 90       # days before a rating is checked again
PAUSE = 0.25     # seconds between pages, to go easy on Letterboxd
HEADERS = {"User-Agent": "streaming-movies (github.com/barburevencu/streaming-movies)"}
RATING_RE = re.compile(r'"aggregateRating":\{[^}]*?"ratingValue":([\d.]+)[^}]*?\}')
COUNT_RE = re.compile(r'"ratingCount":(\d+)')
TMDB_ID_RE = re.compile(r'data-tmdb-id="(\d+)"')


def page(url):
    """A Letterboxd page's HTML, '' if there's no such page. Raises on anything else (blocked, down)."""
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return ""
        raise


def slugs(title):
    """Letterboxd's likely addresses for a title: "Twin Peaks: Fire Walk with Me" ->
    twin-peaks-fire-walk-with-me, "Thelma & Louise" -> thelma-louise (or thelma-and-louise),
    "8½" -> 8-half. As on Paris Cinemas."""
    s = (title or "").replace("½", " half ")
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)).lower()
    s = re.sub(r"['’`]", "", s)
    out = [re.sub(r"[^a-z0-9]+", "-", v).strip("-") for v in (s.replace("&", " "), s.replace("&", " and "))]
    return [x for x in dict.fromkeys(out) if x]


def film_page(f):
    """The film's Letterboxd page, '' if none is found.

    Letterboxd's /tmdb/<id>/ shortcut answers scripts with 403 (since mid-December 2026), but its
    ordinary film pages still open. So try the usual addresses, /film/<title>/ then
    /film/<title>-<year>/ (and the years either side), for the English and original titles, and
    keep the first page that carries this film's TMDB id. Pauses between tries, as between films."""
    names = [x for t in dict.fromkeys(t for t in (f.get("title"), f.get("orig")) if t) for x in slugs(t)]
    y = int(f["year"]) if str(f.get("year") or "").isdigit() else None
    years = [y, y - 1, y + 1] if y else []
    for i, cand in enumerate([*names, *(f"{x}-{yr}" for yr in years for x in names)]):
        if i:
            time.sleep(PAUSE)
        html = page(f"https://letterboxd.com/film/{cand}/")
        m = TMDB_ID_RE.search(html)
        if m and m.group(1) == str(f["id"]):
            return html
    return ""


def lookup(f):
    """(average, count) from the film's Letterboxd page, None if Letterboxd has no such film
    or nobody has rated it yet. Raises on anything else (blocked, down)."""
    html = film_page(f)
    m = RATING_RE.search(html)
    if not m:
        return None
    n = COUNT_RE.search(m.group(0))
    return [float(m.group(1)), int(n.group(1)) if n else 0]


def main():
    minutes = float(sys.argv[1]) if len(sys.argv) > 1 else 40
    stop = time.monotonic() + minutes * 60
    today = dt.date.today()
    cache = fetch.read_json("letterboxd.json", {})
    films, platforms, generated_at = fetch.read_site()

    def age(k):
        return (today - dt.date.fromisoformat(cache[k][2])).days

    unseen = sorted((f for f in films if str(f["id"]) not in cache), key=lambda f: -f.get("votes", 0))
    stale = sorted((f for f in films if str(f["id"]) in cache and age(str(f["id"])) > STALE),
                   key=lambda f: cache[str(f["id"])][2])
    todo = unseen + stale
    print(f"{len(unseen)} films never checked, {len(stale)} due a recheck")

    done = 0
    for f in todo:
        if time.monotonic() > stop:
            break
        try:
            got = lookup(f)
        except Exception as e:  # blocked or down: keep what we have and try again next week
            print(f"stopping: {f['id']} {f['title']}: {e}")
            break
        old = cache.get(str(f["id"])) or [None, 0, ""]
        # Not found by title on a recheck: keep the rating it had (found back when the /tmdb/
        # shortcut still worked) rather than wipe it.
        cache[str(f["id"])] = (got or (old[:2] if old[0] is not None else [None, 0])) + [today.isoformat()]
        done += 1
        if done % 200 == 0:
            fetch.write_json("letterboxd.json", cache, separators=(",", ":"))
            print(f"  {done} checked")
        time.sleep(PAUSE)

    fetch.write_json("letterboxd.json", cache, separators=(",", ":"))
    rated = sum(1 for f in films if (cache.get(str(f["id"])) or [None])[0] is not None)
    print(f"checked {done}; {rated} of {len(films)} films have a Letterboxd rating")
    fetch.write_site(films, platforms, generated_at)


if __name__ == "__main__":
    main()
