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
import urllib.error
import urllib.request

import fetch

STALE = 90       # days before a rating is checked again
PAUSE = 0.25     # seconds between pages, to go easy on Letterboxd
HEADERS = {"User-Agent": "streaming-movies (github.com/barburevencu/streaming-movies)"}
RATING_RE = re.compile(r'"aggregateRating":\{[^}]*?"ratingValue":([\d.]+)[^}]*?\}')
COUNT_RE = re.compile(r'"ratingCount":(\d+)')


def lookup(tmdb_id):
    """(average, count) from the film's Letterboxd page, None if Letterboxd has no such film
    or nobody has rated it yet. Raises on anything else (blocked, down)."""
    req = urllib.request.Request(f"https://letterboxd.com/tmdb/{tmdb_id}/", headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            html = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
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
            got = lookup(f["id"])
        except Exception as e:  # blocked or down: keep what we have and try again next week
            print(f"stopping: {f['id']} {f['title']}: {e}")
            break
        cache[str(f["id"])] = (got or [None, 0]) + [today.isoformat()]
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
