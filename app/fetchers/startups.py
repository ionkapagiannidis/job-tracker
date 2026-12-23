"""Best-effort, deterministic: startups in the chosen cities (default Berlin) announcing a Pre-Seed / Seed /
Series A / Series B round in the last 365 days, parsed from public RSS feeds (no key, no login).

Sources, per city
* EU-Startups (WordPress RSS, paged): the city tag (/tag/<city>/) and the country category
  (/category/<country>-startups/). Items carry categories (incl. 'Funding' and the HQ city) and the full
  article HTML (content:encoded).
* Tech.eu main feed (only the latest ~20 articles), kept only when the article says the company is based
  in the city.

Precision over recall: an article is kept only if it is a funding announcement, the company is clearly
based in the city, and the round type is stated. Fields that cannot be parsed reliably are left blank. The
startups-scout agent (one per city) covers what this misses.
"""
import html
import re
import threading
import time
import xml.etree.ElementTree as ET
from collections import Counter

from ..dedupe import canonical_round, startup_key
from ..geo import guess_country
from . import filters as F
from .http import get_text

HORIZON_DAYS = 365
FX_TO_EUR = {"€": 1.0, "EUR": 1.0, "$": 0.86, "USD": 0.86, "£": 1.15, "GBP": 1.15, "CHF": 1.07}

_NS = {"content": "http://purl.org/rss/1.0/modules/content/"}
_FUNDING_TITLE = re.compile(r"\b(rais\w*|secur\w*|clos\w*|bags?|lands?|nabs?|grabs?|snaps? up|collects?|gets|"
                            r"receives?|pulls? in|banks?|scores?|funding|round|investment|invests?|backs?|backed)\b", re.I)
_NOT_STARTUP_NEWS = re.compile(r"\b(fund (?:i|ii|iii|iv|v)\b|launches .* fund|new fund|closes .* fund|fund of|"
                               r"round-?up|weekly|startups to watch|\d+ (?:european |german |berlin )?startups|"
                               r"acquires|acquired|acquisition|ipo|exits?|merger|facility|debt|loan|credit line|"
                               r"financing commitment|venture debt|grant)\b", re.I)
_BERLIN_HQ = re.compile(r"\b(berlin-based|based in berlin|berlin[- ]headquartered|headquartered in berlin|"
                        r"berlin startup|berlin's|from berlin|berlin start-?up|berliner)\b", re.I)


class City:
    """A city for the startup feeds: name, aliases, EU-Startups tag + country category, HQ regex."""

    def __init__(self, name="Berlin"):
        from .events import CITIES, city_info
        self.name, row = city_info(name or "Berlin")
        self.country = row[2]
        if not self.country:
            from ..geo import guess_country
            self.country = guess_country(self.name) or ""
        words = [self.name] + list(row[5])
        alt = "|".join(re.escape(w) for w in words)
        self.hq = _BERLIN_HQ if self.name == "Berlin" else re.compile(
            rf"\b(?:(?:{alt})-based|based in (?:{alt})|(?:{alt})[- ]headquartered|headquartered in (?:{alt})|"
            rf"(?:{alt}) start-?up|(?:{alt})'s|from (?:{alt}))\b", re.I)
        self.tag = re.sub(r"[^a-z0-9]+", "-", self.name.lower()).strip("-")
        self.cat_words = {w.lower() for w in words}
        others = [n for n in CITIES if n != self.name] + ["Munich", "Hamburg", "Cologne", "Frankfurt", "Vienna",
                                                           "Zurich", "Paris", "London", "Amsterdam", "Stockholm"]
        self.other_based = re.compile(r"\b(" + "|".join(re.escape(o) for o in dict.fromkeys(others) if o != self.name)
                                      + r")-based\b", re.I)
_ROUND = re.compile(r"\b(pre-?seed|seed|series\s+[a-h])\b(?![-\w])", re.I)
_AMOUNT = re.compile(
    r"(?P<cur>€|\$|£|EUR|USD|GBP|CHF)\s?(?P<num>\d+(?:[.,]\d+)?)\s?(?P<unit>million|mio\.?|mn|m|billion|bn|b|k|thousand)?\b"
    r"|(?P<num2>\d+(?:[.,]\d+)?)\s?(?P<unit2>million|mio\.?|mn|m|k)\s?(?P<cur2>euros?|EUR|USD|dollars|GBP|pounds|CHF)\b",
    re.I)
SECTOR_WORDS = ["AI", "Fintech", "Healthtech", "HealthTech", "Climate", "ClimateTech", "Climatetech", "SaaS",
                "Mobility", "Robotics", "Biotech", "BioTech", "Defence", "Defense", "DefenceTech", "Cybersecurity",
                "Energy", "Proptech", "PropTech", "Insurtech", "InsurTech", "Edtech", "EdTech", "Foodtech", "FoodTech",
                "Deep Tech", "DeepTech", "Quantum", "Logistics", "E-commerce", "HRtech", "HRTech", "LegalTech",
                "Legaltech", "FreightTech", "Freighttech", "Agritech", "AgriTech", "MedTech", "Medtech", "SpaceTech",
                "Spacetech", "Gaming", "Web3", "Blockchain", "Cleantech", "CleanTech", "RetailTech", "TravelTech",
                "Construction", "ConTech", "GovTech", "Marketplace", "Developer Tools", "DevTools", "Martech",
                "MarTech", "Mobility", "Femtech", "FemTech", "Insurance", "Industrial", "Manufacturing", "Hardware"]
_SECTOR_SET = {s.lower(): s for s in SECTOR_WORDS}


def _txt(s) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def parse_feed(xml_text: str):
    """-> [{title, link, date, categories, content_html}]"""
    out = []
    root = ET.fromstring(xml_text.encode("utf-8"))
    for it in root.iter("item"):
        def g(tag):
            el = it.find(tag, _NS) if ":" in tag else it.find(tag)
            return (el.text or "") if el is not None else ""
        out.append({"title": F.clean(g("title")), "link": g("link").strip(), "date": F.to_date(g("pubDate")),
                    "categories": [F.clean(c.text) for c in it.findall("category") if c.text],
                    "content": g("content:encoded") or g("description")})
    return out


def _paragraphs(content_html: str):
    ps = re.findall(r"<p[^>]*>([\s\S]*?)</p>", content_html or "", re.I)
    return ps or [content_html or ""]


_NAME_PREFIX = re.compile(r"^(?:(?:[\w.-]+-(?:based|backed|headquartered|founded)|[A-Z][a-zäöüé]+['’]s|"
                          r"German|Berlin|Berliner|AI|startup|start-up)\s+)+", re.I)


def _strip_prefix(name: str) -> str:
    return _NAME_PREFIX.sub("", name or "").strip(" ,")


def _company(title: str, first_p_html: str) -> str:
    m = re.match(r"\s*(?:<a [^>]*>\s*)?<strong>([^<]{2,60})</strong>", first_p_html or "", re.I)
    if m:
        name = _strip_prefix(F.clean(m.group(1)))
        if name and name.lower() in title.lower():
            return name
    m = re.search(r"(?:^|-based |startup |start-up |scaleup |company |platform |provider )"
                  r"([A-Z0-9][\w.&'’+-]*(?: [A-Z0-9][\w.&'’+-]*){0,3})"
                  r"(?:,[^,]{3,80},)? (?:raises|secures|closes|bags|lands|nabs|grabs|snaps up|collects|gets|receives|"
                  r"pulls in|banks|scores)\b", title)
    if m:
        name = _strip_prefix(m.group(1).strip())
        if name and not re.match(r"^(The|This|A|An|How|Why)$", name):
            return name
    return ""


def _website(first_p_html: str) -> str:
    m = re.search(r'<a [^>]*href="(https?://[^"]+)"', first_p_html or "", re.I)
    if m and not re.search(r"eu-startups\.com|tech\.eu|linkedin\.com|twitter\.com|x\.com/", m.group(1)):
        return m.group(1).split("?")[0]
    return ""


def _round(text_title: str, text_body: str) -> str:
    for txt in (text_title, text_body):
        m = _ROUND.search(txt or "")
        if m:
            r = re.sub(r"\s+", " ", m.group(1)).strip()
            if re.match(r"series [c-h]", r, re.I):
                return "LATE"
            return canonical_round(r) or ""
    return ""


def _amount(text: str):
    """-> (eur_millions or '', original string or '')"""
    m = _AMOUNT.search(text or "")
    if not m:
        return "", ""
    cur = (m.group("cur") or m.group("cur2") or "").upper()
    cur = {"EUROS": "EUR", "EURO": "EUR", "DOLLARS": "USD", "POUNDS": "GBP"}.get(cur, cur)
    num = float((m.group("num") or m.group("num2")).replace(",", "."))
    unit = (m.group("unit") or m.group("unit2") or "").lower().rstrip(".")
    if unit in ("billion", "bn", "b"):
        num *= 1000
    elif unit in ("k", "thousand"):
        num /= 1000
    elif not unit:
        return "", ""  # '€5' without a unit: not reliable
    rate = FX_TO_EUR.get(cur)
    if rate is None or num <= 0 or num > 1000:
        return "", ""
    eur = round(num * rate, 2)
    original = "" if cur in ("€", "EUR") else m.group(0).strip()
    return eur, original


def _investors(body: str) -> str:
    names = []
    for m in re.finditer(r"\b(?:led|co-led) by ([^.;:]+?)(?:,? (?:with|and) (?:the )?(?:participation|support|backing)"
                         r" (?:from|of|by) ([^.;:]+))?[.;:]", body or "", re.I):
        for grp in (m.group(1), m.group(2)):
            for n in re.split(r",\s*|\s+and\s+|\s+as well as\s+|\s+alongside\s+|\s+together with\s+|\s*&\s+(?=[A-Z])",
                              grp or ""):
                n = re.sub(r"^(?:existing |new |also |investors? |including |the |its |as well as |"
                           r"[\w.-]+-based |[\w.-]+-headquartered )+", "", n.strip(), flags=re.I)
                n = re.sub(r"\s*\([^)]*\)", "", n).strip(" .")
                if 2 <= len(n) <= 50 and re.match(r"[A-Z0-9]", n) and not re.search(
                        r"\b(investors?|angels?|others?|several|various|participation|existing|including|"
                        r"which|who|founder of|ceo|cto|coo|cfo|founders?|partners at|managing|in [A-Z]\w+$)\b", n, re.I) \
                        and not (" " not in n and guess_country(n)):  # a lone city/country ('Paris')
                    names.append(n)
        break  # first 'led by' sentence only
    return ", ".join(dict.fromkeys(names))


def _sector(title: str, categories) -> str:
    for c in categories:
        if c.lower() in _SECTOR_SET:
            return _SECTOR_SET[c.lower()]
    m = re.search(r"\b([A-Z][a-zA-Z]*[Tt]ech|AI|SaaS|Fintech|Climate|Robotics|Biotech|Defence|Quantum)\b(?= (?:startup|start-up|scaleup|company|platform))", title)
    return m.group(1) if m else ""


def article_to_item(a: dict, source: str, require_berlin_text: bool, cutoff: str, city: "City" = None):
    """-> (item or None, drop reason). require_berlin_text: the text must say the company is based in the city."""
    city = city or City("Berlin")
    title = a["title"]
    if not a["date"] or a["date"] < cutoff:
        return None, "older than 365 days"
    cats = [c.lower() for c in a["categories"]]
    if _NOT_STARTUP_NEWS.search(title):
        return None, "not a startup round"
    if "funding" not in cats and not _FUNDING_TITLE.search(title):
        return None, "not funding news"
    ps = _paragraphs(a["content"])
    first = ps[0] if ps else ""
    body = " ".join(_txt(p) for p in ps[:3])
    berlin_cat = bool(city.cat_words & set(cats))
    berlin_txt = bool(city.hq.search(title) or city.hq.search(_txt(first)))
    if not (berlin_txt or (berlin_cat and not require_berlin_text)):
        return None, f"not {city.name}-based"
    if city.other_based.search(title + " " + _txt(first)) and not berlin_txt:
        return None, f"not {city.name}-based"
    rnd = _round(title, _txt(first))  # the announcement sentence; later paragraphs often cite past rounds
    if rnd == "LATE":
        return None, "round later than Series B"
    if not rnd:
        return None, "round not stated"
    company = _company(title, first)
    if not company:
        return None, "company not parseable"
    eur, original = _amount(title) if _amount(title)[0] != "" else _amount(_txt(first))
    if eur != "" and eur > {"Pre-Seed": 20, "Seed": 100, "Series A": 150, "Series B": 400}[rnd]:
        return None, "implausible amount for round"
    desc = _txt(first)
    if len(desc) > 300:
        desc = desc[:297].rsplit(" ", 1)[0] + "..."
    if original:
        desc = f"{desc} (original amount: {original})"
    return {"type": "startup", "company": company, "website": _website(first), "city": city.name,
            "sector": _sector(title, a["categories"]),
            "round": rnd, "amount_eur": eur, "announced": a["date"], "investors": _investors(body),
            "description": desc, "url": a["link"], "source": source}, ""


_FEEDS, _FEEDS_LOCK = {}, threading.Lock()
PAGING_BUDGET_S = 180


def _feed(url: str) -> str:
    """One download per feed page per run, shared by all cities (Berlin and Munich read the same Germany feed);
    a failure is remembered too, so a second city does not wait for the same timeout again."""
    with _FEEDS_LOCK:
        e = _FEEDS.get(url)
        if e is None or time.time() - e["at"] > 3600:  # never reuse across runs in a long-lived process
            e = _FEEDS[url] = {"lock": threading.Lock(), "at": time.time()}
    with e["lock"]:
        if "text" not in e and "error" not in e:
            try:
                e["text"] = get_text(url, retries=1)
            except Exception as ex:
                e["error"] = ex
        if "error" in e:
            raise e["error"]
        return e["text"]


def _paged(base: str, cutoff: str, max_pages: int, source: str, require_berlin_text: bool, c, city=None):
    started = time.time()
    for page in range(1, max_pages + 1):
        url = base if page == 1 else f"{base}?paged={page}"
        if page > 1 and time.time() - started > PAGING_BUDGET_S:  # EU-Startups sometimes trickles pages for minutes
            c["warnings"].append(f"{base}: stopped after page {page - 1} (site slow, {PAGING_BUDGET_S}s budget)")
            break
        try:
            arts = parse_feed(_feed(url))
        except Exception as e:
            if page == 1:
                raise
            c["warnings"].append(f"{url}: {e}")
            break
        if not arts:
            break
        for a in arts:
            c["raw"] += 1
            it, why = article_to_item(a, source, require_berlin_text, cutoff, city)
            if it:
                c["items"].append(it)
            else:
                c["dropped"][why] += 1
        if min(a["date"] or "9999" for a in arts) < cutoff:
            break
        time.sleep(0.7)  # polite paging


def _collector():
    return {"items": [], "raw": 0, "dropped": Counter(), "warnings": []}


def _result(c):
    seen, items = set(), []
    for it in c["items"]:
        k = startup_key(it)
        if k in seen:
            continue
        seen.add(k)
        items.append(it)
    out = {"items": items, "raw": c["raw"], "dropped": dict(c["dropped"])}
    if c["warnings"]:
        out["warning"] = "; ".join(c["warnings"][:3])
    return out


# EU-Startups country categories (/category/<slug>/feed/); verified 2026-12-18 where marked in docs/verified-sources.md
EU_STARTUPS_COUNTRY = {
    "Germany": "germany-startups", "France": "france-startups", "United Kingdom": "uk-startups",
    "Netherlands": "netherlands-startups", "Spain": "spain-startups", "Italy": "italy-startups",
    "Sweden": "sweden-startups", "Denmark": "denmark-startups", "Finland": "finland-startups",
    "Norway": "norway-startups", "Austria": "austria-startups", "Switzerland": "switzerland-startups",
    "Belgium": "belgium-startups", "Ireland": "ireland-startups", "Poland": "poland-startups",
    "Portugal": "portugal-startups", "Estonia": "estonia-startups", "Czechia": "czech-republic-startups",
    "Greece": "greece-startups",
}


def eu_startups(city="Berlin"):
    c_ = City(city)

    def run():
        cutoff = F.add_days(F.berlin_today(), -HORIZON_DAYS)
        c = _collector()
        feeds = [(f"https://www.eu-startups.com/tag/{c_.tag}/feed/", 15)]
        cat = EU_STARTUPS_COUNTRY.get(c_.country)
        if cat:  # kept when tagged with the city or the text says it is based there
            feeds.append((f"https://www.eu-startups.com/category/{cat}/feed/", 40))
        errors = []
        for base, pages in feeds:  # either one may fail on its own (the site intermittently answers 503)
            try:
                _paged(base, cutoff, pages, "EU-Startups", False, c, c_)
            except Exception as e:
                errors.append(str(e))
        if len(errors) == len(feeds):
            raise RuntimeError("all EU-Startups feeds failed: " + errors[0])
        c["warnings"] += errors
        return _result(c)
    return run


_TECH_EU = {}


def tech_eu(city="Berlin"):
    c_ = City(city)

    def run():
        cutoff = F.add_days(F.berlin_today(), -HORIZON_DAYS)
        c = _collector()
        if "text" not in _TECH_EU:  # one download shared by all cities of a run
            _TECH_EU["text"] = get_text("https://tech.eu/feed/")
        for a in parse_feed(_TECH_EU["text"]):
            c["raw"] += 1
            it, why = article_to_item(a, "Tech.eu", True, cutoff, c_)
            if it:
                c["items"].append(it)
            else:
                c["dropped"][why] += 1
        return _result(c)
    return run


def sources(cities=None):
    out = []
    for city in cities or ["Berlin"]:
        tag = City(city).tag
        out += [(f"startups/{tag}/eu-startups", eu_startups(city)), (f"startups/{tag}/tech.eu", tech_eu(city))]
    return out