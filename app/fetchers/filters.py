"""Filters shared by the job and event fetchers (lessons from docs/verified-sources.md)."""
import html
import re
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

# ---------------------------------------------------------------- dates (Europe/Berlin)
# zoneinfo has no tz database on this Windows install (no tzdata package), so apply the
# EU rule directly: CEST from the last Sunday of March 01:00 UTC to the last Sunday of
# October 01:00 UTC, otherwise CET.


def _last_sunday(year: int, month: int) -> date:
    d = date(year, month + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() + 1) % 7)


def berlin_offset(utc_dt: datetime) -> timedelta:
    y = utc_dt.year
    start = datetime.combine(_last_sunday(y, 3), datetime.min.time(), timezone.utc) + timedelta(hours=1)
    end = datetime.combine(_last_sunday(y, 10), datetime.min.time(), timezone.utc) + timedelta(hours=1)
    return timedelta(hours=2) if start <= utc_dt < end else timedelta(hours=1)


def berlin_today() -> str:
    now = datetime.now(timezone.utc)
    return (now + berlin_offset(now)).date().isoformat()


def to_date(v) -> str:
    """Anything date-like -> 'YYYY-MM-DD' in Europe/Berlin ('' if unparseable).

    Naive date-times (no offset) are taken as already local."""
    if v is None or v == "":
        return ""
    dt = None
    if isinstance(v, (int, float)):
        ts = v / 1000 if v > 1e12 else v
        dt = datetime.fromtimestamp(ts, timezone.utc)
    else:
        s = str(v).strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            return s
        m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2})(\d{2})?(Z)?)?", s)  # iCal
        if m:
            if m.group(7):
                dt = datetime(int(m[1]), int(m[2]), int(m[3]), int(m[4]), int(m[5]), int(m[6] or 0), tzinfo=timezone.utc)
            else:
                return f"{m[1]}-{m[2]}-{m[3]}"
        if dt is None:
            iso = s.replace("Z", "+00:00").replace("z", "+00:00")
            iso = re.sub(r"(\.\d{6})\d+", r"\1", iso)  # trim nanoseconds
            iso = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", iso)
            try:
                dt = datetime.fromisoformat(iso)
            except ValueError:
                try:
                    dt = parsedate_to_datetime(s)  # RFC 822 (RSS pubDate)
                except (TypeError, ValueError, IndexError):
                    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
                    return m.group(1) if m else ""
    if dt.tzinfo is None:
        return dt.date().isoformat()
    utc = dt.astimezone(timezone.utc)
    return (utc + berlin_offset(utc)).date().isoformat()


def days_ago(d: str, today: str) -> int:
    try:
        return (date.fromisoformat(today) - date.fromisoformat(d)).days
    except ValueError:
        return 0


def add_days(today: str, n: int) -> str:
    return (date.fromisoformat(today) + timedelta(days=n)).isoformat()


# ---------------------------------------------------------------- text
_TAG = re.compile(r"<[^>]+>")


def strip_html(s) -> str:
    s = str(s or "")
    if "&lt;" in s and "<" not in s:  # HTML-escaped HTML (Greenhouse content)
        s = html.unescape(s)
    s = _TAG.sub(" ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def clean(s) -> str:
    """Decode entities (twice for double-escaped &amp;amp;) and collapse whitespace."""
    s = html.unescape(html.unescape(str(s or "")))
    return re.sub(r"\s+", " ", s).strip()


# ---------------------------------------------------------------- jobs
MAX_JOB_AGE_DAYS = 60

_INTERN = re.compile(r"\b(intern(ship)?s?|summer analyst|off[- ]?cycle|placement|working student|trainee(ship)?|graduate)\b", re.I)
_ASSOC = re.compile(r"\bassociates?\b", re.I)
_ANALYST = re.compile(r"\banalysts?\b", re.I)

SENIOR = re.compile(
    r"\b(senior(?! associate)|sr\.?(?! associate)|principal|partner\b|director|"
    r"vice president|vp|svp|avp|head of|managing|chief|lead\b|cfo|coo|ceo|cto|manager|executive assistant)\b", re.I)
NON_ENGLISH_TITLE = re.compile(
    r"\b(stagiaire|stage|alternance|alternant|charg[ée]e?|praktikum|praktikant\w*|werkstudent\w*|mitarbeiter\w*|"
    r"referent\w*|sachbearbeiter\w*|becario|pr[áa]cticas|tirocinio|stagista|analista|analyste|"
    r"assistent\w*|kaufm[äa]nn\w*|stagiair|medewerker|f[öo]rs[äa]ljning|controller:in|analyst:in|\w+:innen|"
    r"\w+\*in|\w+_in\b|leiter\w*|buchhalt\w*|finanzanalyst\w*|bilanz\w*|steuer\w*|verantwortliche\w*|"
    r"stellvertret\w*|ausbildung|duales studium|bereich)\b|\((h/f|f/h|d/f/m)\)", re.I)
# German gender tags: also used by many English postings at German companies, so they only count
# as "non-English" when the description cannot prove otherwise.
GERMAN_GENDER_TAG = re.compile(r"\((m/w/d|w/m/d|m/w/x|w/m/x|m/w|w/m|gn\*?|d/w/m)\)", re.I)
# Roles at investment firms that are not investment roles (IT, HR, legal, back office ...)
NON_INVEST_ROLE = re.compile(
    r"\b(software|engineer\w*|developer|devops|data|analytics|it\b|information technology|cyber|security|"
    r"infrastructure engineer|helpdesk|service desk|desktop|triage|technical support|it support|support analyst|"
    r"hr|human resources|people|talent|recruit\w*|payroll|"
    r"legal|paralegal|counsel|lawyer|compliance|kyc|aml|tax|audit|accountant|accounting|treasury|"
    r"fund (accounting|administration|operations|controller)|operations analyst|middle office|back office|"
    r"marketing|communications|events?|brand|design\w*|receptionist|office|facilities|workplace|"
    r"executive assistant|assistant|administrat\w*|procurement|controller|controlling|"
    r"reporting|secretar\w*|monitoring unit|product|ux|sales|client service|investor services|"
    r"investor relations|client relations|relationship management|business development representative|"
    r"esg data|risk|quant\w*|researcher)\b", re.I)

EUROPE = re.compile(
    r"\b(europe|emea|uk|u\.k\.|united kingdom|great britain|england|scotland|wales|ireland|london|edinburgh|"
    r"manchester|dublin|germany|deutschland|berlin|munich|m[üu]nchen|frankfurt|hamburg|cologne|k[öo]ln|"
    r"d[üu]sseldorf|stuttgart|france|paris|lyon|netherlands|amsterdam|rotterdam|belgium|brussels|"
    r"luxembourg|switzerland|zurich|z[üu]rich|zug|geneva|gen[èe]ve|lausanne|austria|vienna|wien|italy|"
    r"milan|milano|rome|spain|madrid|barcelona|portugal|lisbon|sweden|stockholm|gothenburg|denmark|"
    r"copenhagen|norway|oslo|finland|helsinki|poland|warsaw|czech|prague|estonia|tallinn|latvia|riga|"
    r"lithuania|vilnius|greece|athens|hungary|budapest|romania|bucharest|jersey|guernsey|monaco|"
    r"iceland|malta|cyprus|croatia|slovenia|slovakia|bulgaria|serbia)\b", re.I)
NON_EUROPE = re.compile(
    r"\b(new jersey|new york|ny|nyc|san francisco|boston|chicago|menlo park|palo alto|hong kong|singapore|"
    r"tokyo|sydney|melbourne|mumbai|bangalore|bengaluru|gurgaon|delhi|dubai|abu dhabi|riyadh|doha|toronto|"
    r"montreal|beijing|shanghai|seoul|s[ãa]o paulo|houston|dallas|los angeles|miami|atlanta|denver|"
    r"stamford|greenwich|washington|united states|usa|u\.s\.|canada|india|china|japan|australia|brazil|"
    r"mexico|london,? ontario|paris,? (tx|texas)|dublin,? (ca|oh|ohio|california))\b", re.I)

# words that show the posting is in English (vs. German/French/Spanish/Italian stopwords)
_EN_WORDS = re.compile(r" (the|and|with|you|our|will|for|of|to|in|we|your|are) ")
_OTHER_WORDS = re.compile(r" (und|der|die|das|mit|wir|sie|f[üu]r|ihre|eine|le|la|les|et|avec|vous|nous|des|pour|"
                          r"une|el|los|con|para|il|di|che|per) ")


# Levels searched (v3). The default is the original three; a search form can widen it (app.fetch_to_inbox sets it).
DEFAULT_LEVELS = {"Internship", "Analyst", "Associate"}
ALLOWED_LEVELS = set(DEFAULT_LEVELS)
_WORKING_STUDENT = re.compile(r"\b(working student|part[- ]time student|student assistant|student worker)\b", re.I)
_SENIOR_ASSOC = re.compile(r"\b(senior|sr\.?)\s+associates?\b", re.I)
_MANAGER = re.compile(r"\b(investment manager|vice president|vp|principal|manager)\b", re.I)
_TOO_SENIOR = re.compile(r"\b(partner\b|director|head of|managing|chief|cfo|coo|ceo|cto|svp)\b", re.I)


def level_of(title: str) -> str:
    """Internship | Working Student | Analyst | Associate | Senior Associate | Manager / VP | '."""
    t = title or ""
    if _WORKING_STUDENT.search(t):
        return "Working Student"
    if _INTERN.search(t):
        return "Internship"
    if _SENIOR_ASSOC.search(t):
        return "Senior Associate"
    if _ASSOC.search(t):
        return "Associate"
    if _MANAGER.search(t) and not _TOO_SENIOR.search(t):
        return "Manager / VP"
    if _ANALYST.search(t):
        return "Analyst"
    return ""


def is_senior(title: str) -> bool:
    """Too senior for the levels being searched."""
    t = title or ""
    lvl = level_of(t)
    if lvl == "Manager / VP":
        return "Manager / VP" not in ALLOWED_LEVELS or bool(_TOO_SENIOR.search(t))
    if lvl == "Senior Associate":
        return bool(_TOO_SENIOR.search(t))
    return bool(SENIOR.search(t))


def level_allowed(lvl: str) -> bool:
    if lvl == "Senior Associate" and "Senior Associate" not in ALLOWED_LEVELS:
        return "Associate" in ALLOWED_LEVELS and ALLOWED_LEVELS == DEFAULT_LEVELS  # v2 behaviour: counts as Associate
    return lvl in ALLOWED_LEVELS


def promising_title(title: str) -> bool:
    """Cheap pre-check (used to decide whether a Workday detail fetch is worth it)."""
    return level_allowed(level_of(title)) and not is_senior(title) and not NON_ENGLISH_TITLE.search(title or "") \
        and not NON_INVEST_ROLE.search(title or "")


def looks_english(text: str) -> bool:
    s = " " + re.sub(r"[^\w\s]", " ", str(text or "").lower()[:3000]) + " "
    s = re.sub(r"\s+", "  ", s)  # double spaces so adjacent stopwords all match
    if len(s.strip()) < 80:
        return True
    return len(_EN_WORDS.findall(s)) >= len(_OTHER_WORDS.findall(s))


def in_europe(loc: str) -> bool:
    loc = loc or ""
    if not EUROPE.search(loc):
        return False
    if NON_EUROPE.search(loc):
        # keep multi-location postings only if a European place remains once non-EU ones are removed
        return bool(EUROPE.search(NON_EUROPE.sub(" ", loc)))
    return True


def english_reject_reason(title: str, desc: str = "", lang: str = "") -> str:
    """'' if the posting is (as far as we can tell) written in English."""
    if NON_ENGLISH_TITLE.search(title or ""):
        return "non-English title"
    if lang and not lang.lower().startswith("en"):
        return "non-English"
    if desc and len(desc.strip()) >= 80:
        if not looks_english(desc):
            return "non-English description"
    elif GERMAN_GENDER_TAG.search(title or ""):
        return "non-English title"  # '(m/w/d)' and no description to prove the posting is English
    return ""


# Finance roles at a VC/PE firm that are not investment roles (fund finance, CFO office ...)
FIRM_FINANCE_ROLE = re.compile(r"\b(finance|financial|cfo|fund finance|valuation\w*|fund reporting)\b", re.I)


def job_reject_reason(title: str, location: str = "", desc: str = "", lang: str = "") -> str:
    """VC/PE firm boards: '' if the job passes the title/language filters, else a short reason.
    (Region is checked separately via app.geo.)"""
    if not level_of(title):
        return "level"
    if not level_allowed(level_of(title)):
        return "level not searched"
    if is_senior(title):
        return "senior"
    why = english_reject_reason(title, desc, lang)
    if why:
        return why
    if NON_INVEST_ROLE.search(title) or (re.search(r"\boperations\b", title, re.I)
                                         and not re.search(r"portfolio operations|value creation", title, re.I)):
        return "non-investment role"
    if FIRM_FINANCE_ROLE.search(title) and not re.search(
            r"\b(investment|investing|deal|portfolio|private equity|venture|buy-?out|growth|secondar\w*|"
            r"co-?invest\w*|infrastructure|credit investments?)\b", title, re.I):
        return "fund finance / non-investment role"
    return ""


# ---------------------------------------------------------------- FP&A / Strategic Finance
STRATEGIC_FINANCE = re.compile(
    r"\b(strategic finance|corporate finance|corporate development|corp\.? ?dev|"
    r"strategy (?:&|and) finance|finance (?:&|and) strategy|strategy (?:&|and) corporate development|"
    r"m&a|mergers (?:&|and) acquisitions|investor relations (?:&|and) strategy)\b", re.I)
FPA = re.compile(
    r"\b(fp ?& ?a|fp and a|fpa|financial planning|planning (?:&|and) analysis|finance analyst|financial analyst|"
    r"business finance|commercial finance|finance business partner\w*|finance associate|financial associate|"
    r"finance (?:&|and) (?:business )?analytics|financial analysis|finance intern(?:ship)?|finance working student|"
    r"finance trainee|finance graduate|budgeting|forecasting)\b", re.I)
BUSINESS_ANALYST_FIN = re.compile(r"\bbusiness analyst\b.*\b(financ\w*|fp ?& ?a|planning)\b|"
                                  r"\b(financ\w*|fp ?& ?a|planning)\b.*\bbusiness analyst\b", re.I)
FINANCE_EXCLUDE = re.compile(
    r"\b(account(?:ant|ing|s)?|bookkeep\w*|payroll|tax\w*|audit\w*|accounts payable|accounts receivable|"
    r"ap|ar|p2p|o2c|order to cash|procure to pay|purchase to pay|treasury|credit|risk|collections?|billing|"
    r"invoic\w*|sales|procurement|purchasing|financial crime|afc|aml|kyc|compliance|fraud|insurance|"
    r"underwrit\w*|actuar\w*|claims|loan\w*|lending|mortgage|wealth|advisor|adviser|financial planner|"
    r"customer|client|support|operations specialist|it|sap|erp|system\w*|engineer\w*|developer|data scientist|"
    r"consultant|consulting|recruit\w*|talent|marketing|reconciliation\w*|reporting specialist|"
    r"regulatory|capital markets|trading|trader|investment banking|equity research|portfolio manager|"
    r"real estate|property|asset management|fund accountant|fund administrat\w*|valuation\w*|"
    r"pricing|revenue operations|revops|cost accountant|consolidation|statutory|gaap|ifrs|"
    r"finance operations|financial operations|finops|financial services|financial products?|"
    r"transaction services|restructuring|data|operations|legal|lawyer|counsel|paralegal|hr|human resources|"
    r"people|procurement)\b", re.I)
CONTROLLER = re.compile(r"\b(controller|controlling|comptroller)\b", re.I)


def finance_category(title: str) -> str:
    """'Strategic Finance' | 'FP&A' | '' for a finance role title at a company."""
    t = title or ""
    if STRATEGIC_FINANCE.search(t):
        cat = "Strategic Finance"
    elif FPA.search(t) or BUSINESS_ANALYST_FIN.search(t) or (
            re.search(r"\b(finance|financial)\b", t, re.I) and re.search(r"\b(analysts?|associates?)\b", t, re.I)):
        # e.g. 'Analyst, Finance Performance', 'Finance Insights Analyst' (exclusions below still apply)
        cat = "FP&A"
    else:
        return ""
    if CONTROLLER.search(t) and not re.search(r"fp ?& ?a|financial planning|planning (?:&|and) analysis", t, re.I):
        return ""  # controller-only
    # exclusions apply unless the title is explicitly FP&A / strategic finance
    explicit = re.search(r"fp ?& ?a|financial planning|planning (?:&|and) analysis|strategic finance|"
                         r"corporate development|corporate finance", t, re.I)
    ex = FINANCE_EXCLUDE.search(t)
    if ex and not (explicit and ex.group(1).lower() in ("reporting specialist", "consolidation", "pricing",
                                                         "system", "systems", "sap", "erp", "it", "data",
                                                         "operations")):
        return ""
    return cat


def finance_level(title: str) -> str:
    """Level for FP&A / Strategic Finance: 'Senior Analyst' counts as Analyst."""
    return level_of(title)


def finance_is_senior(title: str) -> bool:
    t = title or ""
    if level_of(t) in ("Manager / VP", "Senior Associate"):
        return is_senior(t)
    if re.search(r"\b(senior|sr\.?)\s+(?:[\w&/-]+\s+){0,4}analysts?\b", t, re.I):
        t = re.sub(r"\b(senior|sr\.?)\b", " ", t, flags=re.I)  # Senior (FP&A) Analyst -> Analyst
    return is_senior(t)


def finance_reject_reason(title: str, desc: str = "", lang: str = "") -> tuple:
    """Return (category, level, reason). reason == '' means keep."""
    cat = finance_category(title)
    if not cat:
        return "", "", "not FP&A / strategic finance"
    lvl = finance_level(title)
    if not lvl:
        return cat, "", "level"
    if not level_allowed(lvl) and not (lvl == "Senior Associate" and "Associate" in ALLOWED_LEVELS):
        return cat, lvl, "level not searched"
    if finance_is_senior(title):
        return cat, lvl, "senior"
    why = english_reject_reason(title, desc, lang)
    return cat, lvl, why


NON_INVESTOR_EMPLOYER = re.compile(
    r"\b(llp|law|legal|solicitors|attorneys|clifford chance|linklaters|freshfields|allen ?& ?overy|a&o|"
    r"latham|kirkland|simmons|weil|cms|hogan|baker mckenzie|dla piper|ashurst|travers|macfarlanes|"
    r"consult\w*|advisory|alvarez|deloitte|pwc|pricewaterhouse|kpmg|ernst|ey|accenture|mckinsey|bain & company|"
    r"bcg|boston consulting|s&p|moody'?s|fitch|bank|banque|citi\w*|jpmorgan|j\.p\. morgan|goldman|"
    r"morgan stanley|barclays|hsbc|ubs|deutsche|bnp|soci[ée]t[ée] g[ée]n[ée]rale|state street|northern trust|"
    r"apex|citco|iq-eq|alter domus|aztec|ocorian|vistra|intertrust|jtc|fund administrat\w*)\b", re.I)


def efc_relevant(title: str, desc: str, company: str = "") -> bool:
    """eFinancialCareers results are noisy: keep only real VC/PE investment roles at investors
    (or recruiters hiring for them), not PE lawyers, consultants, banks or fund administrators."""
    if NON_INVESTOR_EMPLOYER.search(company or "") or re.search(r"\b(valuations?|performance improvement)\b", title, re.I):
        return False
    if re.search(r"\b(venture|vc|private equity|buy-?out|growth equity|secondaries|co-?invest\w*)\b", title, re.I):
        return True
    deal_role = re.search(r"\b(investment|investing|deal|portfolio|transaction|origination|fund)\b", title, re.I) \
        and not re.search(r"\b(banking|bank|audit|tax|risk|compliance|insurance|actuar\w*|software|engineer|"
                          r"developer|it|sales|marketing|hr)\b", title, re.I)
    employer = re.search(r"\b(venture capital|vc fund|private equity (firm|fund|investor|house)|buy-?out fund|"
                         r"growth (equity|investor))\b", desc or "", re.I)
    return bool(deal_role and employer)


# ---------------------------------------------------------------- events
EVENT_HORIZON_DAYS = 30

RELEVANT = re.compile(
    r"\b(venture|vcs?|investors?|investing|investment|angels?|business angels?|funding|fundrais\w*|raise|raising|"
    r"pitch\w*|demo ?day|founders?|funders?|seed|series [ab]|term sheet|cap table|due diligence|"
    r"private equity|lps?|gps?|limited partners?|start-?ups?|gr[üu]nder\w*|investoren|finanzierung|kapital)\b", re.I)
STRONG = re.compile(
    r"\b(venture|vcs?|investors?|angels? invest\w*|business angels?|funding|fundrais\w*|raising|"
    r"pitch (night|deck|demo|competition|event|battle|session)s?|startup pitch\w*|demo ?(day|night)|funders?|"
    r"pre-?seed|seed (stage|round|funding|investors?)|series [ab]|term sheets?|private equity|"
    r"limited partners?|investoren|finanzierung|"
    r"rais(e|ed|ing) (her |his |their |your |a |the )?(first |seed |pre-seed )?round|funding round)\b", re.I)
EVENT_EXCLUDE = re.compile(
    r"\b(real estate|immobilien\w*|property|trading|trader|forex|b[öo]rse|crypto\w*|bitcoin|web3|nft|"
    r"dating|singles|workout|yoga|meditation|journalism|journalist\w*|film\w*|actors?|creators?|music|"
    r"party night|stock market|day trad\w*|speed ?dating|language exchange|tantra|astrolog\w*|"
    r"karaoke|salsa|running|run club|runners|football|hike|hiking|online|webinar|virtual|livestream)\b", re.I)


# Broader scope (v3): startup / founder / tech-ecosystem events where investors tend to be in the room
ECOSYSTEM = re.compile(
    r"\b(start-?ups?|founders?|co-?founders?|entrepreneurs?\w*|scale-?ups?|gr[üu]nder\w*|fintech|proptech|"
    r"contech|healthtech|insurtech|climate ?tech|deep ?tech|saas|tech (meetup|night|week|summit|drinks|mixer)|"
    r"startup (networking|night|breakfast|drinks|community)|innovation (night|summit|week)|"
    r"accelerator (demo|program\w*|cohort|community|showcase)|incubator|"
    r"ecosystem)\b", re.I)


def event_relevant(title: str, desc: str = "", strong: bool = True, title_only: bool = False) -> bool:
    """Title must be on topic; for broad sources a strong VC signal must be in title or description.

    title_only=True (Meetup semantic search): the strong signal must be in the title itself."""
    title = title or ""
    if EVENT_EXCLUDE.search(title):
        return False
    if STRONG.search(title) or ECOSYSTEM.search(title):
        return True
    if title_only:
        return False
    if not RELEVANT.search(title):
        return False
    return bool(STRONG.search(desc or "")) if strong else True


def is_berlin(*parts) -> bool:
    return bool(re.search(r"\bberlin\b", " ".join(str(p or "") for p in parts), re.I))


def is_online_location(loc: str) -> bool:
    return bool(re.search(r"\b(online|virtual|zoom|webinar|google meet|teams link|tba online)\b", loc or "", re.I))


# ---------------------------------------------------------------- dedupe
def _url_key(url: str) -> str:
    u = (url or "").strip().lower().split("#")[0]
    m = re.search(r"eventbrite\.[a-z.]+/e/[^?]*?(\d{9,})", u)
    if m:
        return "eventbrite:" + m.group(1)  # same event on .de / .com
    u = u.split("?")[0] if any(h in u for h in ("eventbrite.", "allevents.in", "meetup.com", "lu.ma", "luma.com")) else u
    return re.sub(r"^https?://(www\.)?", "", u).rstrip("/")


def dedupe_jobs(items):
    seen, out = set(), []
    for j in items:
        k1 = f"{j['title']}|{j['organization']}|{j['location']}".lower()
        k2 = _url_key(j["url"])
        if k1 in seen or k2 in seen:
            continue
        seen.update((k1, k2))
        out.append(j)
    return out


def dedupe_events(items):
    """Earliest first; the title key ignores digits/dates so a recurring series only keeps its next date."""
    seen, out = set(), []
    for e in sorted(items, key=lambda x: (x.get("date") or "9999", x.get("title") or "")):
        k1 = re.sub(r"[^a-z]", "", re.sub(r"#?\d+", "", (e["title"] or "").lower()))[:40]
        k2 = _url_key(e["url"])
        if (k1 and k1 in seen) or k2 in seen:
            continue
        seen.update((k1, k2))
        out.append(e)
    return out


def event_series_key(title) -> str:
    """Title with digits/dates stripped: a recurring series ('Pitch Night #12') shares one key."""
    return re.sub(r"[^a-z]", "", re.sub(r"#?\d+", "", (title or "").lower()))[:40]


def url_key(url: str) -> str:
    return _url_key(url)
