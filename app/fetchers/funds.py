"""Funds that just raised: fund-close / fund-launch news of European VC, growth and PE firms, parsed from free RSS
feeds (no key, no login). New funds usually hire analysts and associates next.

Sources (WordPress feeds are paged with ?paged=N): EU-Startups, Tech.eu, Sifted, Silicon Canals, Trending Topics,
The Recursive, AltAssets and Private Equity Wire (PE / private-credit fund closes; global, so only European firms kept). Precision over recall: the headline must announce a fund (debut / new / Fund II / first or final
close / launches ... fund), not a startup round ("raises €8M to fund ..."), and the firm name must be parseable.
"""
import re
import time
from collections import Counter

from ..dedupe import norm_org
from ..geo import guess_country
from . import filters as F
from .http import get_text
from .startups import _amount, _paragraphs, _strip_prefix, _txt, _website, parse_feed

HORIZON_DAYS = 365
FEEDS = [  # (url, pages on a full run, label)
    ("https://www.eu-startups.com/feed/", 6, "EU-Startups"),
    ("https://tech.eu/feed/", 1, "Tech.eu"),
    ("https://sifted.eu/feed", 1, "Sifted"),  # ?paged= is ignored there
    ("https://www.altassets.net/feed", 3, "AltAssets"),
    ("https://www.privateequitywire.co.uk/feed", 1, "Private Equity Wire"),  # 100 items per page
    ("https://siliconcanals.com/feed/", 6, "Silicon Canals"),
    ("https://www.trendingtopics.eu/feed/", 6, "Trending Topics"),
    ("https://therecursive.com/feed/", 4, "The Recursive"),
]

_FUND_NOUN = re.compile(
    r"\b(?:(?:debut|new|first|second|third|fourth|fifth|sixth|maiden|inaugural|evergreen|opportunity|opportunities|"
    r"growth|seed|pre-?seed|venture|vc|early-?stage|climate|impact|deep ?tech|continuation|secondar(?:y|ies)|buyout|"
    r"flagship|sophomore|successor|third-party|ai|fintech|health|defen[cs]e|infrastructure|credit|debt)\s+(?:\w+\s+)?"
    r"(?:fund|vehicle|programme|program)s?\b(?!-?raising)"
    r"|fund\s+(?:[IVX]{1,4}|\d{1,2})\b|fund[- ]?(?:raising|close|closing)|(?:first|final|hard|oversubscribed)\s+close"
    r"|(?:launch\w*|clos\w*|unveil\w*|rais\w*|announc\w*|secur\w*|complet\w*|reach\w*|hit\w*|tops?)\b[^.]{0,60}\bfund\b(?!\s+(?:a|an|the|its|their|our|expansion|growth|r&d|research|development|hiring|further|scal\w*)\b))",
    re.I)
_NOT_FUND = re.compile(r"\bto fund\b|\bin (?:pre-?seed|seed|series [a-h]|growth) funding\b|\bfund(?:s|ing)? (?:the|its|their|our|a|an) |\bfunding round\b|\bseries [a-h]\b|"
                       r"\b(?:pre-?seed|seed) round\b|\bacquir|\bipo\b|\bmerger\b", re.I)
_VERB = re.compile(r"\s+(?:wraps? up|brings|launch(?:es|ed)?|clos(?:es|ed)|unveil(?:s|ed)?|rais(?:es|ed)|announc(?:es|ed)|secur(?:es|ed)|"
                   r"complet(?:es|ed)|reach(?:es|ed)|hit(?:s)?|tops|bags|lands|nabs|debuts|kicks off|starts|introduces|"
                   r"rolls out|reveals|formalises|formalizes|targets|aims|eyes|plans|holds)\b", re.I)
_POSSESSIVE = re.compile(r"^(.{2,60}?)['’]s?\s+(?:€|\$|£|EUR|USD|GBP)?\s?\d", re.I)
_NAME_OK = re.compile(r"^[A-Z0-9][\w.&'’+-]*(?: (?:[A-Z0-9&][\w.&'’+-]*|de|der|van|von|di|la|le|of|and|for)){0,5}$")
_EUROPE = re.compile(r"\b(europe|european|eu|dach|nordics?|benelux|baltics?|cee|uk|britain|british|london|"
                     r"german\w*|french|dutch|swedish|danish|finnish|norwegian|spanish|italian|polish|austrian|swiss|"
                     r"belgian|irish|portuguese|estonian|czech|greek|luxembourg\w*)\b", re.I)
_NON_EU = re.compile(r"\b(asia\w*|china|chinese|india\w*|japan\w*|korea\w*|singapore|australia\w*|africa\w*|"
                     r"latin america|latam|brazil\w*|mexic\w*|canad\w*|u\.s\.|us-based|american|silicon valley|"
                     r"new york|san francisco|middle east|saudi|emirat\w*|dubai|israel\w*)\b", re.I)
_PE = re.compile(r"\b(private equity|buy-?out|mid-?market|growth equity|secondar(?:y|ies)|continuation|credit|debt|"
                 r"infrastructure|real estate)\b", re.I)
_BASED = re.compile(r"\b([A-Z][a-zé]+(?: [A-Z][a-z]+)?)-(?:based|headquartered)\b")


def _manager(title: str) -> str:
    t = re.sub(r"^\s*(?:exclusive|breaking|news)\s*[:|-]\s*", "", title, flags=re.I)
    m = _VERB.search(t)
    cand = t[:m.start()] if m else ""
    if not cand:
        p = _POSSESSIVE.match(t)
        cand = p.group(1) if p else ""
    cand = re.sub(r"^(?:the\s+)?(?:[\w-]+[- ](?:based|backed|headquartered)\s+|(?:european|german|french|dutch|nordic|"
                  r"british|uk|swedish|danish|finnish|spanish|italian|polish|austrian|swiss|belgian|irish|"
                  r"portuguese|estonian|czech|greek)\s+|(?:vc|venture capital|private equity|pe|investment|growth)\s+"
                  r"(?:firm|fund|house|investor|manager|platform)\s+)+", "", cand.strip(), flags=re.I)
    cand = re.sub(r"^(?:[A-Z][a-zé]+\s+)?(?:VC|PE|investor|fund manager|asset manager)\s+", "", cand)
    cand = _strip_prefix(cand).strip(" ,:;-–—")
    cand = re.sub(r"['’]s?$", "", cand).strip()
    return cand if cand and len(cand) <= 60 and _NAME_OK.match(cand) else ""


def _fund_label(title: str) -> str:
    m = re.search(r"\b(Fund\s+(?:[IVX]{1,4}|\d{1,2})|(?:second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth)\s+(?:\w+\s+){0,2}fund|debut fund|first fund|inaugural fund|maiden fund|evergreen fund|"
                  r"continuation fund|growth fund|seed fund|opportunit(?:y|ies) fund)\b", title, re.I)
    if m:
        return m.group(1)
    m = re.search(r"\b(first|final|hard) close\b", title, re.I)
    return (m.group(0) if m else "new fund").strip()


def article_to_fund(a: dict, source: str, cutoff: str):
    """-> (fund dict or None, drop reason)"""
    title = a["title"]
    if not a["date"] or a["date"] < cutoff:
        return None, "older than 365 days"
    if not _FUND_NOUN.search(title) or _NOT_FUND.search(title):
        return None, "not fund news"
    if not _VERB.search(" " + title) and not re.search(r"\b(first|final|hard) close|fund\s+(?:[IVX]{1,4}|\d{1,2})\b", title, re.I):
        return None, "no fund close / launch"
    manager = _manager(title)
    if not manager:
        return None, "firm not parseable"
    ps = _paragraphs(a["content"])
    first = ps[0] if ps else ""
    body = " ".join(_txt(p) for p in ps[:3])
    where = title + " " + _txt(first)
    g = guess_country(where)
    from ..geo import is_allowed
    european = bool(_EUROPE.search(where)) or (bool(g) and (is_allowed(g) or g in ("United Kingdom", "Switzerland")))
    if not european and (_NON_EU.search(where) or g):
        return None, "not a European firm"
    if not european and source in ("AltAssets", "Private Equity Wire"):
        return None, "not clearly European"
    eur, original = _amount(title) if _amount(title)[0] != "" else _amount(_txt(first))
    m = _BASED.search(title + " " + _txt(first))
    country = guess_country(m.group(1)) if m else ""
    desc = _txt(first)
    if len(desc) > 300:
        desc = desc[:297].rsplit(" ", 1)[0] + "..."
    if original:
        desc = f"{desc} (original amount: {original})"
    return {"manager": manager, "fund": _fund_label(title), "amount_eur": eur, "announced": a["date"],
            "kind": "PE" if _PE.search(title + " " + body[:600]) else "VC", "city": m.group(1) if m else "",
            "country": country or "", "website": _website(first), "title": title, "description": desc,
            "url": a["link"], "source": source}, ""


def fetch(full=False):
    """-> {"items": [...], "raw": n, "dropped": {...}, "warnings": [...]}; full=True reads more pages (first run)."""
    cutoff = F.add_days(F.berlin_today(), -HORIZON_DAYS)
    items, raw, dropped, warnings, seen = [], 0, Counter(), [], set()
    for base, pages, label in FEEDS:
        for page in range(1, (pages if full else 2) + 1):
            if page > 1 and "tech.eu" in base:
                break
            url = base if page == 1 else f"{base}?paged={page}"
            try:
                arts = parse_feed(get_text(url, retries=1, timeout=20))
            except Exception as e:  # noqa: BLE001
                warnings.append(f"{label} p{page}: {str(e)[-80:]}")
                break
            if not arts:
                break
            for a in arts:
                raw += 1
                it, why = article_to_fund(a, label, cutoff)
                if not it:
                    dropped[why] += 1
                    continue
                k = (norm_org(it["manager"]), str(it["amount_eur"]))
                if k in seen:
                    dropped["duplicate"] += 1
                    continue
                seen.add(k)
                items.append(it)
            if min(a["date"] or "9999" for a in arts) < cutoff:
                break
            time.sleep(0.7)
    return {"items": items, "raw": raw, "dropped": dict(dropped), "warnings": warnings}
