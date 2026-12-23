"""Upcoming in-person VC / startup events in any chosen city, from public (no-login) sources.

Per city: Meetup search (by coordinates), the Luma discover page of the city, Eventbrite city pages and AllEvents.
Berlin also has its own extras: Meetup group calendars, Luma calendars of Berlin funds and hubs, Startup Grind.

sources(cities) -> [(name, callable)]; every callable returns {"items": [...], "raw": int, "dropped": {reason: n}}
(plus "warning" when only part of a multi-URL source failed). Exceptions propagate to the caller.
"""
import json
import re
import time
import unicodedata
from collections import Counter
from datetime import datetime, timedelta

from ..config import DATA_DIR
from ..sectors import guess_event_type, norm_cost
from . import filters as F
from .http import get_json, get_text, post_json

# name -> (lat, lon, country, Eventbrite "country--city" slug, standard UTC offset, local-name aliases)
CITIES = {
    "Berlin": (52.52, 13.405, "Germany", "germany--berlin", 1, []),
    "Munich": (48.137, 11.575, "Germany", "germany--munich", 1, ["münchen", "muenchen"]),
    "Hamburg": (53.551, 9.993, "Germany", "germany--hamburg", 1, []),
    "Frankfurt": (50.11, 8.682, "Germany", "germany--frankfurt", 1, ["frankfurt am main"]),
    "Cologne": (50.938, 6.96, "Germany", "germany--cologne", 1, ["köln", "koeln"]),
    "London": (51.507, -0.128, "United Kingdom", "united-kingdom--london", 0, []),
    "Paris": (48.857, 2.352, "France", "france--paris", 1, []),
    "Amsterdam": (52.368, 4.904, "Netherlands", "netherlands--amsterdam", 1, []),
    "Zurich": (47.377, 8.541, "Switzerland", "switzerland--zurich", 1, ["zürich", "zuerich"]),
    "Vienna": (48.208, 16.373, "Austria", "austria--vienna", 1, ["wien"]),
    "Stockholm": (59.329, 18.069, "Sweden", "sweden--stockholm", 1, []),
    "Copenhagen": (55.676, 12.568, "Denmark", "denmark--copenhagen", 1, ["københavn", "kobenhavn"]),
    "Madrid": (40.417, -3.704, "Spain", "spain--madrid", 1, []),
    "Barcelona": (41.385, 2.173, "Spain", "spain--barcelona", 1, []),
    "Milan": (45.464, 9.19, "Italy", "italy--milano", 1, ["milano"]),
    "Lisbon": (38.722, -9.139, "Portugal", "portugal--lisbon", 0, ["lisboa"]),
    # common extras for "Other…"
    "Düsseldorf": (51.228, 6.773, "Germany", "germany--dusseldorf", 1, ["dusseldorf", "duesseldorf"]),
    "Stuttgart": (48.776, 9.183, "Germany", "germany--stuttgart", 1, []),
    "Leipzig": (51.34, 12.375, "Germany", "germany--leipzig", 1, []),
    "Dublin": (53.35, -6.26, "Ireland", "ireland--dublin", 0, []),
    "Brussels": (50.85, 4.352, "Belgium", "belgium--brussels", 1, ["bruxelles", "brussel"]),
    "Helsinki": (60.17, 24.94, "Finland", "finland--helsinki", 2, []),
    "Oslo": (59.914, 10.752, "Norway", "norway--oslo", 1, []),
    "Warsaw": (52.23, 21.012, "Poland", "poland--warsaw", 1, ["warszawa"]),
    "Prague": (50.075, 14.438, "Czechia", "czech-republic--prague", 1, ["praha"]),
    "Tallinn": (59.437, 24.754, "Estonia", "estonia--tallinn", 2, []),
    "Athens": (37.984, 23.728, "Greece", "greece--athens", 2, ["athina"]),
    "Rotterdam": (51.924, 4.478, "Netherlands", "netherlands--rotterdam", 1, []),
    "Geneva": (46.204, 6.143, "Switzerland", "switzerland--geneva", 1, ["genève", "geneve"]),
    "Rome": (41.903, 12.496, "Italy", "italy--roma", 1, ["roma"]),
}
LUMA_PLACES = DATA_DIR / "luma_places.json"  # city slug -> discover place id (looked up once from luma.com/<slug>)


def _slug(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return re.sub(r"[^a-z0-9]+", "-", "".join(c for c in s if not unicodedata.combining(c)).lower()).strip("-")


def city_info(city: str):
    """Known city -> its row; unknown -> (None, None, '', '<slug>', 1, [])."""
    for name, row in CITIES.items():
        if city.strip().lower() in [name.lower()] + row[5]:
            return name, row
    return city.strip(), (None, None, "", "", 1, [])


def _city_re(name, row):
    words = [name] + list(row[5])
    return re.compile(r"\b(" + "|".join(re.escape(w) for w in words) + r")\b", re.I)


def _dst(d: datetime) -> bool:
    def last_sunday(month):
        x = datetime(d.year, month, 31)
        return x - timedelta(days=(x.weekday() + 1) % 7)
    return last_sunday(3).replace(hour=1) <= d.replace(tzinfo=None) < last_sunday(10).replace(hour=1)


def local_time(start, utc_offset=1) -> str:
    """'2026-12-10T17:00:00.000Z' -> local 'HH:MM' (EU DST rules); '2026-12-10T18:30+01:00' -> '18:30'; ICS too."""
    s = str(start or "").strip()
    m = re.match(r"^(\d{4})-?(\d{2})-?(\d{2})T(\d{2}):?(\d{2})", s)
    if not m:
        return ""
    y, mo, dd, hh, mi = (int(x) for x in m.groups())
    if s.endswith("Z") or re.search(r"[+-]00:?00$", s):
        u = datetime(y, mo, dd, hh, mi)
        u += timedelta(hours=utc_offset + (1 if _dst(u) else 0))
        return f"{u.hour:02d}:{u.minute:02d}"
    return f"{hh:02d}:{mi:02d}"


class _City:
    def __init__(self, city):
        self.name, row = city_info(city)
        self.lat, self.lon, self.country, self.eb, self.tz, self.aliases = row
        self.re = _city_re(self.name, row)
        if not self.country:
            from ..geo import guess_country
            self.country = guess_country(self.name)

    def matches(self, *parts) -> bool:
        return bool(self.re.search(" ".join(str(p or "") for p in parts)))


def _event(c: _City, title, organization, date_, location, url, source, start="", cost=""):
    loc = F.clean(location) or c.name
    if not c.matches(loc):
        loc = f"{loc}, {c.name}"
    title = F.clean(title)
    return {"type": "event", "category": "Event", "level": "", "title": title,
            "organization": F.clean(organization), "location": loc[:200], "city": c.name, "country": c.country,
            "languages": "", "date": date_, "time": local_time(start, c.tz), "deadline": "",
            "event_type": guess_event_type(title), "cost": norm_cost(cost),
            "url": (url or "").strip(), "source": source}


class _Collector:
    """Applies horizon/url checks and counts drop reasons for one source."""

    def __init__(self):
        self.today = F.berlin_today()
        self.until = F.add_days(self.today, F.EVENT_HORIZON_DAYS)
        self.items, self.raw, self.dropped, self.warnings = [], 0, Counter(), []

    def drop(self, why):
        self.dropped[why] += 1

    def add(self, item):
        d = item["date"]
        if not item["title"] or not re.match(r"^https?://", item["url"]):
            return self.drop("no title/url")
        if not d:
            return self.drop("no date")
        if d < self.today:
            return self.drop("past")
        if d > self.until:
            return self.drop(f"beyond {F.EVENT_HORIZON_DAYS} days")
        self.items.append(item)

    def result(self):
        out = {"items": self.items, "raw": self.raw, "dropped": dict(self.dropped)}
        if self.warnings:
            out["warning"] = "; ".join(self.warnings[:3])
        return out


# ---------------------------------------------------------------- Meetup GraphQL search (by coordinates)
MEETUP_QUERIES = ["venture capital", "investor", "pitch night", "angel investor", "startup founders",
                  "demo day", "startup networking", "founders drinks"]
_MEETUP_GQL = ("query($q:String!,$lat:Float!,$lon:Float!){ eventSearch(filter:{query:$q, lat:$lat, lon:$lon, radius:30}, "
               "first:50){ edges{ node{ id title dateTime eventUrl eventType description venue{name address city} "
               "group{name} } } } }")


def meetup_search(c: _City):
    def run():
        col, errors = _Collector(), []
        for q in MEETUP_QUERIES:
            try:
                r = post_json("https://api.meetup.com/gql-ext",
                              {"query": _MEETUP_GQL, "variables": {"q": q, "lat": c.lat, "lon": c.lon}})
            except Exception as e:
                errors.append(str(e))
                continue
            if r.get("errors") and not (r.get("data") or {}).get("eventSearch"):
                errors.append(f"GraphQL error for {q!r}: {str(r['errors'])[:150]}")
                continue
            for edge in ((r.get("data") or {}).get("eventSearch") or {}).get("edges") or []:
                n = edge.get("node") or {}
                col.raw += 1
                venue = n.get("venue") or {}
                if n.get("eventType") != "PHYSICAL":
                    col.drop("not physical")
                    continue
                if not c.matches(venue.get("city"), venue.get("address")):
                    col.drop(f"not {c.name}")
                    continue
                if not F.event_relevant(n.get("title"), n.get("description"), title_only=True):
                    col.drop("off topic")
                    continue
                loc = ", ".join(x for x in (venue.get("name"), venue.get("address"), venue.get("city")) if x)
                col.add(_event(c, n.get("title"), (n.get("group") or {}).get("name"), F.to_date(n.get("dateTime")),
                               loc, n.get("eventUrl"), "Meetup", start=n.get("dateTime")))
        if errors and len(errors) == len(MEETUP_QUERIES):
            raise RuntimeError("all Meetup queries failed: " + errors[0])
        col.warnings += errors
        return col.result()
    return run


# ---------------------------------------------------------------- Meetup group iCal feeds (Berlin)
MEETUP_GROUPS = ["hausofstartups", "berlinstartups", "founders-meetup-berlin",
                 "startup-founders-investors-masterminds-networking-berlin", "silicon-allee-events",
                 "berlin-startup-founder-101"]


def parse_ics(text: str):
    unfolded = re.sub(r"\r?\n[ \t]", "", text)
    events = []
    for block in unfolded.split("BEGIN:VEVENT")[1:]:
        block = block.split("END:VEVENT")[0]

        def get(key):
            m = re.search(rf"^{key}(?:;[^:\r\n]*)?:(.*)$", block, re.M)
            if not m:
                return ""
            v = m.group(1).strip()
            return re.sub(r"\\([,;\\])", r"\1", v.replace("\\n", " ").replace("\\N", " "))
        events.append({"title": get("SUMMARY"), "start": get("DTSTART"), "location": get("LOCATION"),
                       "url": get("URL"), "desc": get("DESCRIPTION")})
    return events


def meetup_groups(c: _City):
    def run():
        col, errors = _Collector(), []
        for g in MEETUP_GROUPS:
            try:
                ics = get_text(f"https://www.meetup.com/{g}/events/ical/")
            except Exception as e:
                errors.append(str(e))
                continue
            for e in parse_ics(ics):
                col.raw += 1
                if F.is_online_location(e["location"]) or F.is_online_location(e["title"]):
                    col.drop("online")
                    continue
                if e["location"] and not c.matches(e["location"]):
                    col.drop(f"not {c.name}")
                    continue
                if not F.event_relevant(e["title"], e["desc"]):
                    col.drop("off topic")
                    continue
                col.add(_event(c, e["title"], g, F.to_date(e["start"]), e["location"], e["url"], "Meetup group",
                               start=e["start"]))
        if errors and len(errors) == len(MEETUP_GROUPS):
            raise RuntimeError("all Meetup iCal feeds failed: " + errors[0])
        col.warnings += errors
        return col.result()
    return run


# ---------------------------------------------------------------- Luma
LUMA_CALENDARS = [  # Berlin funds and hubs (the global ones are filtered to the city)
    ("cal-L2N0948AezBUJCv", "Angel Invest", True),
    ("cal-dOeSkCDYS3mZBJx", "Point Nine", True),
    ("cal-f5aLjeHQnAnJ8yn", "HV Capital", True),
    ("cal-zTe7hk3MPXtVeZm", "Seedcamp", True),
    ("cal-1BibxGm8CqM3pwO", "Project Europe", True),
    ("cal-NLBMPI9w7PYkeZR", "Venture Café Berlin", True),
    ("cal-2fhmoASDoE2l7VS", "The Delta", False),
    ("cal-7sHKxsqqNNbPA7k", "Merantix AI Campus", False),
    ("cal-M4bLFYniDBThymF", "Impact Hub Berlin", False),
    ("cal-4Ti7TqshtHEm18H", "Berlin AI", False),
    ("cal-oYx1LIFNWHUvAbp", "Berlin Startup Community", False),
    ("cal-sp3yGyQRMNzdXg0", "Berlin Tech Week", False),
    ("cal-MYGUjBdPq03xyww", "Tech Founders", False),
]


def _luma_add(c: _City, col, entry, cal_name, vc_only):
    e = entry.get("event") or {}
    geo = e.get("geo_address_info") or {}
    col.raw += 1
    if e.get("location_type") == "online" or re.search(r"\b(online|webinar|virtual|livestream)\b", e.get("name") or "", re.I):
        col.drop("online")
        return
    if not c.matches(geo.get("city"), geo.get("city_state"), geo.get("full_address")):
        col.drop(f"not {c.name}")
        return
    if not vc_only and not F.event_relevant(e.get("name")):
        col.drop("off topic")
        return
    org = (entry.get("calendar") or {}).get("name") or cal_name or \
        ", ".join(h.get("name", "") for h in entry.get("hosts") or [])
    loc = geo.get("full_address") or geo.get("address") or c.name
    slug = e.get("url") or ""
    url = slug if slug.startswith("http") else f"https://lu.ma/{slug}"
    ti = entry.get("ticket_info") or {}
    cost = ""
    if ti.get("is_free"):
        cost = "Free"
    elif isinstance(ti.get("price"), dict) and ti["price"].get("cents") is not None:
        cost = f"{ti['price']['cents'] / 100:g} {ti['price'].get('currency') or 'eur'}"
    col.add(_event(c, e.get("name"), org, F.to_date(e.get("start_at")), loc, url, "Luma", start=e.get("start_at"), cost=cost))


def luma_calendars(c: _City):
    def run():
        col, errors = _Collector(), []
        for cal_id, name, vc_only in LUMA_CALENDARS:  # sequential: be polite
            try:
                r = get_json(f"https://api.lu.ma/calendar/get-items?calendar_api_id={cal_id}&period=future&pagination_limit=100")
            except Exception as e:
                errors.append(f"{name}: {e}")
                continue
            for entry in r.get("entries") or []:
                _luma_add(c, col, entry, name, vc_only)
        if errors and len(errors) == len(LUMA_CALENDARS):
            raise RuntimeError("all Luma calendars failed: " + errors[0])
        col.warnings += errors
        return col.result()
    return run


def _luma_place(c: _City) -> str:
    try:
        cache = json.loads(LUMA_PLACES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {"berlin": "discplace-gCfX0s3E9Hgo3rG"}
    slug = _slug(c.name)
    if slug not in cache:
        html = get_text(f"https://luma.com/{slug}")
        ids = re.findall(r"discplace-[A-Za-z0-9]+", html)
        cache[slug] = ids[0] if ids else ""
        try:
            LUMA_PLACES.write_text(json.dumps(cache, indent=1), encoding="utf-8")
        except OSError:
            pass
    return cache[slug]


def luma_discover(c: _City):
    def run():
        col = _Collector()
        place = _luma_place(c)
        if not place:
            col.warnings.append(f"Luma has no city page for {c.name}")
            return col.result()
        r = get_json(f"https://api.lu.ma/discover/get-paginated-events?discover_place_api_id={place}&pagination_limit=100")
        for entry in r.get("entries") or []:
            _luma_add(c, col, entry, "", False)
        return col.result()
    return run


# ---------------------------------------------------------------- JSON-LD pages (Eventbrite, AllEvents)
_LD = re.compile(r"<script[^>]*type=[\"']application/ld\+json[\"'][^>]*>([\s\S]*?)</script>", re.I)


def json_ld_events(page: str):
    out = []

    def walk(x):
        if isinstance(x, list):
            for y in x:
                walk(y)
        elif isinstance(x, dict):
            if isinstance(x.get("itemListElement"), list):
                walk([i.get("item", i) if isinstance(i, dict) else i for i in x["itemListElement"]])
            if isinstance(x.get("@graph"), list):
                walk(x["@graph"])
            t = x.get("@type") or ""
            t = " ".join(t) if isinstance(t, list) else str(t)
            if t.endswith("Event"):
                out.append(x)
    for m in _LD.finditer(page):
        try:
            walk(json.loads(m.group(1).strip()))
        except ValueError:
            continue
    return out


def _ld_location(loc):
    if isinstance(loc, list):
        loc = loc[0] if loc else None
    if not isinstance(loc, dict):
        return str(loc or "")
    a = loc.get("address") or {}
    if isinstance(a, str):
        parts = [loc.get("name"), a]
    else:
        parts = [loc.get("name"), a.get("streetAddress"), a.get("postalCode"), a.get("addressLocality")]
    seen, out = set(), []
    for p in parts:
        p = F.clean(p)
        if p and p.lower() not in seen:
            seen.add(p.lower())
            out.append(p)
    return ", ".join(out)


def _ld_source(c: _City, urls, source):
    def run():
        col, errors = _Collector(), []
        for i, u in enumerate(urls):
            if i:
                time.sleep(0.5)
            try:
                page = get_text(u)
            except Exception as e:
                errors.append(str(e))
                continue
            for e in json_ld_events(page):
                col.raw += 1
                name = F.clean(e.get("name"))
                loc = _ld_location(e.get("location"))
                mode = str(e.get("eventAttendanceMode") or "")
                loc_type = str((e.get("location") or {}).get("@type") if isinstance(e.get("location"), dict) else "")
                if "Online" in mode or loc_type == "VirtualLocation" or F.is_online_location(loc):
                    col.drop("online")
                    continue
                if not c.matches(loc):
                    col.drop(f"not {c.name}")
                    continue
                if not F.event_relevant(name, F.strip_html(e.get("description"))):
                    col.drop("off topic")
                    continue
                org = e.get("organizer")
                org = org[0] if isinstance(org, list) and org else org
                org = org.get("name") if isinstance(org, dict) else ""
                offers = e.get("offers")
                offers = offers[0] if isinstance(offers, list) and offers else offers
                cost = ""
                if isinstance(offers, dict):
                    price = offers.get("lowPrice", offers.get("price"))
                    if price not in (None, ""):
                        cost = f"{price} {offers.get('priceCurrency') or 'EUR'}"
                if e.get("isAccessibleForFree") is True:
                    cost = "Free"
                col.add(_event(c, name, org, F.to_date(e.get("startDate")), loc, str(e.get("url") or "").split("?")[0],
                               source, start=e.get("startDate"), cost=cost))
        if errors and len(errors) == len(urls):
            raise RuntimeError(f"all {source} pages failed: " + errors[0])
        col.warnings += errors
        return col.result()
    return run


def eventbrite(c: _City):
    slug = c.eb or (f"{_slug(c.country)}--{_slug(c.name)}" if c.country else "")
    if not slug:
        return None
    return _ld_source(c, [f"https://www.eventbrite.com/d/{slug}/{s}/"
                          for s in ("venture-capital", "investor", "startup-pitch", "angel-investor", "startup",
                                    "founders", "entrepreneurs")],  # +2 (2026-12-17): founder meetups, more in non-Berlin cities
                      "Eventbrite")


def allevents(c: _City):
    s = _slug(c.name)
    return _ld_source(c, [f"https://allevents.in/{s}/venture-capital", f"https://allevents.in/{s}/startups"], "AllEvents")


# ---------------------------------------------------------------- Startup Grind Berlin
def startup_grind(c: _City):
    def run():
        col = _Collector()
        r = get_json("https://www.startupgrind.com/api/event_slim/for_chapter/55/?page_size=20&status=Live")
        for e in r.get("results") or []:
            col.raw += 1
            if e.get("is_virtual_event") or F.is_online_location(e.get("title")):
                col.drop("online")
                continue
            url = e.get("static_url") or e.get("url") or ""
            if url.startswith("/"):
                url = "https://www.startupgrind.com" + url
            venue = ", ".join(x for x in (e.get("venue_name"), e.get("venue_address"), e.get("venue_city")) if x)
            col.add(_event(c, e.get("title"), "Startup Grind Berlin", F.to_date(e.get("start_date")), venue or "Berlin",
                           url, "Startup Grind", start=e.get("start_date")))
        return col.result()
    return run


def sources(cities=None, picked=None):
    """[(name, callable)] for the chosen cities (default Berlin) and picked sources (app.sourcelist ids)."""
    picked = picked or {"meetup", "luma", "eventbrite", "allevents", "berlin-extras"}
    out = []
    for city in cities or ["Berlin"]:
        c = _City(city)
        tag = _slug(c.name)
        if c.lat is not None and "meetup" in picked:
            out.append((f"events/{tag}/meetup-search", meetup_search(c)))
        if "luma" in picked:
            out.append((f"events/{tag}/luma-discover", luma_discover(c)))
        eb = eventbrite(c) if "eventbrite" in picked else None
        if eb:
            out.append((f"events/{tag}/eventbrite", eb))
        if "allevents" in picked:
            out.append((f"events/{tag}/allevents", allevents(c)))
        if c.name == "Berlin" and "berlin-extras" in picked:
            out += [(f"events/{tag}/meetup-groups", meetup_groups(c)), (f"events/{tag}/luma-calendars", luma_calendars(c)),
                    (f"events/{tag}/startup-grind", startup_grind(c))]
    return out
