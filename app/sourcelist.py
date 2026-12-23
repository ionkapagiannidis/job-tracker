"""The sources a search can use, shown as buttons in the search forms. `filters["sources"]` lists the picked ids
(empty or missing = all). "auto" sources are free Python fetchers; "scout" sources are what the agent scouts
are told to use (or skip)."""

JOB_SOURCES = [
    # id, label, group, how, description
    ("firms", "VC / PE / family-office careers pages", "Careers pages", "auto",
     "About 90 firms' own careers pages (Greenhouse, Workday, Ashby, Personio…), read directly."),
    ("companies", "Scale-up & startup careers pages", "Careers pages", "auto",
     "About 170 VC-backed companies' careers pages, read directly (finance roles)."),
    ("watchlist", "My company watchlist", "Careers pages", "auto",
     "Firms you added in the Companies tab, plus firms added automatically (tracked jobs, recent rounds, firm pages): read directly, or by an agent when no careers system is detected."),
    ("vc-websites", "Other firm websites", "Careers pages", "scout",
     "Careers pages of VC, PE and family-office firms the scouts find themselves."),
    ("ats-search", "Applicant-tracking search", "Search", "scout",
     "Web search across Greenhouse, Lever, Ashby, Personio, Workable, Teamtailor and Workday postings."),
    ("linkedin-search", "LinkedIn (links from web search)", "Search", "scout",
     "LinkedIn job links that appear in web search results. LinkedIn itself is never opened."),
    ("linkedin-alerts", "LinkedIn job-alert emails", "Search", "auto",
     "Jobs from LinkedIn alert emails in your Gmail (read-only). Needs a Gmail app password (Sources settings)."),
    ("getro", "VC portfolio job boards", "Job boards", "scout",
     "Portfolio job boards of ~15 European VC funds (Atomico, Earlybird, Partech, Seedcamp, Insight, Peak…), read by the portfolio-jobs-scout (≈$0.2–0.4 a run). Links go to the startup's own posting."),
    ("wttj", "Welcome to the Jungle", "Job boards", "scout", "Startup and scale-up jobs (France, Spain, Germany…)."),
    ("thehub", "The Hub", "Job boards", "scout", "Nordic startup jobs."),
    ("startup-boards", "Startup job boards", "Job boards", "scout",
     "Berlin Startup Jobs, EnglishJobs, Arbeitnow, JobTeaser, IamExpat."),
    ("recruiters", "Recruiters", "Job boards", "scout", "Michael Page, FMJ, Eames and other finance recruiters."),
    ("efc", "eFinancialCareers", "Job boards", "auto", "Finance job board (VC / PE searches), read directly."),
]
EVENT_SOURCES = [
    ("meetup", "Meetup", "Event platforms", "auto", "Meetup search around each city."),
    ("luma", "Luma", "Event platforms", "auto", "Each city's Luma page (luma.com/<city>)."),
    ("eventbrite", "Eventbrite", "Event platforms", "auto", "Eventbrite city pages (VC, investor, pitch, startup)."),
    ("allevents", "AllEvents", "Event platforms", "auto", "AllEvents city pages (VC, startups)."),
    ("berlin-extras", "Berlin extras", "Event platforms", "auto",
     "Berlin Meetup groups, Berlin funds' and hubs' Luma calendars, Startup Grind Berlin."),
    ("fund-events", "VC fund & accelerator event pages", "Organisers", "scout",
     "Events hosted by the city's VC funds, accelerators and angel networks."),
    ("ecosystem", "City ecosystem calendars & universities", "Organisers", "scout",
     "Startup agencies, tech weeks, chambers of commerce, university entrepreneurship centres, innovation hubs."),
    ("communities", "Sector communities", "Organisers", "scout",
     "Fintech, proptech, climate-tech, healthtech, SaaS and AI founder communities."),
    ("newsletters", "Newsletters & digests", "Media", "scout", "Local 'tech events this week' newsletters and VC newsletters."),
    ("conferences", "Conferences & side events", "Media", "scout", "Investor-focused conferences in the window and their side events."),
]


def ids(kind):
    return [s[0] for s in (JOB_SOURCES if kind == "jobs" else EVENT_SOURCES)]


DEFAULT_OFF = {"efc"}  # opt-in sources: only when picked


def default_ids(kind):
    return [i for i in ids(kind) if i not in DEFAULT_OFF]


def picked(flt: dict, kind: str) -> set:
    p = [s for s in (flt or {}).get("sources") or [] if s in ids(kind)]
    return set(p) if p else set(default_ids(kind))


def scout_line(flt: dict, kind: str) -> str:
    """Text for the scouts: which source types to use and which to skip ('' when all are picked)."""
    rows = JOB_SOURCES if kind == "jobs" else EVENT_SOURCES
    chosen = picked(flt, kind)
    scout_rows = [r for r in rows if r[3] == "scout"]
    use = [r[1] for r in scout_rows if r[0] in chosen]
    skip = [r[1] for r in scout_rows if r[0] not in chosen]
    if not skip:
        return ""
    return (f"SOURCES PICKED BY THE USER: only use these source types: {'; '.join(use) or 'none'}. "
            f"Do NOT use: {'; '.join(skip)}.")


def as_json():
    def rows(lst):
        return [{"id": a, "label": b, "group": c, "how": d, "description": e} for a, b, c, d, e in lst]
    return {"jobs": rows(JOB_SOURCES), "events": rows(EVENT_SOURCES)}
