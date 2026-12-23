# Verified sources (live-tested 2026-12-04 by the earlier Node prototype; no auth needed)

Use a browser-like User-Agent everywhere. Reference implementation (Node): ../src/sources/jobs.js and ../src/sources/events.js.

## Jobs: firm careers-page (ATS) endpoints

- **Greenhouse:** `GET https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true`
  - Fields: `jobs[].title`, `.location.name`, `.absolute_url`, `.first_published`, `.content` (HTML-escaped).
  - Tokens: eqtpartners (EQT, PE), stage (KKR, PE), generalatlantic (General Atlantic, PE), tpgcareers (TPG, PE), summitpartnerslp (Summit Partners, PE/growth). a16z has no EU roles.
- **Workday list:** `POST https://{host}/wday/cxs/{tenant}/{site}/jobs` with body `{"appliedFacets":{},"limit":20,"offset":0,"searchText":""}`.
  - Max limit is 20, so page with offset.
  - Fields: `total`, `jobPostings[].title`, `.locationsText`, `.externalPath`, `.postedOn` (relative text).
- **Workday detail:** `GET https://{host}/wday/cxs/{tenant}/{site}{externalPath}`.
  - Fields: `jobPostingInfo.location`, `.additionalLocations`, `.jobDescription`, `.startDate` (the posting date), `.externalUrl`.
  - Only fetch details for promising titles.
  - Firms (PE):

    | Firm | Host | Tenant | Site |
    |---|---|---|---|
    | Ardian | ardian.wd103.myworkdayjobs.com | ardian | ArdianCareers |
    | ICG | icg.wd3.myworkdayjobs.com | icg | External_Careers |
    | Triton | tritonpartners.wd3.myworkdayjobs.com | tritonpartners | External |
    | HarbourVest | harbourvest.wd5.myworkdayjobs.com | harbourvest | HVP |
    | Blackstone | blackstone.wd1.myworkdayjobs.com | blackstone | Blackstone_Careers |
    | 3i | 3i.wd103.myworkdayjobs.com | 3i | Intern_Career |
    | Bain Capital | baincapital.wd1.myworkdayjobs.com | baincapital | External_Public |

- **Ashby:** `GET https://api.ashbyhq.com/posting-api/job-board/earlybirdvc` (Earlybird, VC).
  - Fields: `jobs[].title`, `.location`, `.jobUrl`, `.publishedAt`, `.descriptionPlain`.
- **Personio XML:** `GET https://{slug}.jobs.personio.de/xml?language=en`.
  - Parse each `<position>` separately; the `<name>` tags are nested.
  - Fields: name, office, id, createdAt.
  - URL: `https://{slug}.jobs.personio.de/job/{id}`.
  - Slugs: redalpine (VC), verdane (PE), lakestar (VC, talent pool only).
- **Recruitee:** `GET https://{slug}.recruitee.com/api/offers/`.
  - Fields: `offers[].title`, `.location`, `.country`, `.careers_url`, `.published_at`, `.description`.
  - Slugs: paipartners (PE), ikpartners (PE), newion (VC).
- **SmartRecruiters:** `GET https://api.smartrecruiters.com/v1/companies/revaia/postings?limit=100` (Revaia, growth VC).
  - Fields: `content[].name`, `.location.city`, `.location.country`, `.releasedDate`, `.id`, `.language.code`.
  - URL: `https://jobs.smartrecruiters.com/revaia/{id}`.
- **Teamtailor RSS:**
  - Nordic Capital (PE): https://career.nordiccapital.com/jobs.rss
  - Antin (PE): https://antininfrastructurepartners-1655458195.teamtailor.com/jobs.rss
  - Items carry title, link, pubDate, description and `tt:locations`/`tt:city`.
- **Pinpoint:** `GET https://cinven.pinpointhq.com/postings.json` (Cinven, PE).
  - Fields: `data[].title`, `.url`, `.location.name`, `.deadline_at`.
- **HiBob:** `GET https://entrepreneursfirst.careers.hibob.com/api/job-ad` with header `companyidentifier: entrepreneursfirst` (Entrepreneur First, VC).
  - Fields: `jobAdDetails[].title`, `.site`, `.country`, `.publishedAt`, `.id`.
  - URL: `https://entrepreneursfirst.careers.hibob.com/jobs/{id}` (unverified).
- **No public board:** Atomico, Index, Balderton, Northzone, Creandum, Point Nine, Speedinvest, Partech, Seedcamp, Cherry, HV, Permira, CVC, Bridgepoint, Hg, Apax. The agents cover these through web search.

## Jobs: eFinancialCareers (undocumented frontend API; Terms-of-Service risk, so OFF by default)
`GET https://job-search-api.efinancialcareers.com/v1/efc/jobs/search?q={q}&page=1&pageSize=100&sortBy=date`
- Queries: venture capital analyst/associate/intern, private equity analyst/associate/intern. Wait 1.5 s between them.
- Fields: `data[].title`, `.companyName`, `.jobLocation.displayName`, `.postedDate`, `.detailsPageUrl` (prefix https://www.efinancialcareers.com), `.description`, `.language` (keep "EN").
- Results are very noisy. Keep a result only if:
  - the title matches venture|vc|private equity|buyout|growth equity|secondaries|co-invest, OR
  - the title matches investment|deal|portfolio|transaction|fund, has no banking/audit/risk/compliance/engineer terms, AND the description mentions a VC/PE firm or fund.

## Job filters (lessons learned)
- Level comes from the title:
  - Internship: intern|summer analyst|off-cycle|working student|trainee|graduate
  - Associate: associate
  - Analyst: analyst
- Drop senior titles: senior (except "senior associate"), principal, partner, director, VP, head of, manager.
- Drop non-English titles (stagiaire, alternance, praktikum, werkstudent, (H/F)), and descriptions where German/French stopwords outnumber English ones.
- Europe-only location filter. Beware that "Jersey" matches "New Jersey", so exclude US and Asia cities.
- Drop postings older than 60 days.

## Berlin events
1. **Meetup GraphQL (best source):** `POST https://api.meetup.com/gql-ext`, Content-Type application/json, body with no BOM.
   - Query: `query($q:String!){ eventSearch(filter:{query:$q, lat:52.52, lon:13.405, radius:30}, first:50){ edges{ node{ id title dateTime eventUrl eventType description venue{name address city} group{name} } } } }`
   - Search terms: venture capital, investor, pitch night, angel investor, startup founders fundraising, demo day.
   - Keep only eventType PHYSICAL with venue.city Berlin. Ranking is semantic, so use a strict title filter.
2. **Meetup iCal:** `https://www.meetup.com/{group}/events/ical/`
   - Groups: hausofstartups, berlinstartups, founders-meetup-berlin, startup-founders-investors-masterminds-networking-berlin, silicon-allee-events, berlin-startup-founder-101.
3. **Luma calendar:** `GET https://api.lu.ma/calendar/get-items?calendar_api_id={id}&period=future&pagination_limit=100`
   - Fields: `entries[].event.name`, `.start_at`, `.timezone`, `.url` (a slug, so `https://lu.ma/{slug}`), `.location_type`, `.geo_address_info.city`/`.full_address`; `entries[].calendar.name`.
   - Keep events whose geo city is Berlin.
   - VC calendars (keep all of their Berlin events):

     | Calendar | ID |
     |---|---|
     | Angel Invest | cal-L2N0948AezBUJCv |
     | Point Nine | cal-dOeSkCDYS3mZBJx |
     | HV Capital | cal-f5aLjeHQnAnJ8yn |
     | Seedcamp | cal-zTe7hk3MPXtVeZm |
     | Project Europe | cal-1BibxGm8CqM3pwO |
     | Venture Café Berlin | cal-NLBMPI9w7PYkeZR |

   - Community calendars (apply the keyword filter):

     | Calendar | ID |
     |---|---|
     | The Delta | cal-2fhmoASDoE2l7VS |
     | Merantix AI Campus | cal-7sHKxsqqNNbPA7k |
     | Impact Hub Berlin | cal-M4bLFYniDBThymF |
     | Berlin AI | cal-4Ti7TqshtHEm18H |
     | Berlin Startup Community | cal-oYx1LIFNWHUvAbp |
     | Berlin Tech Week | cal-sp3yGyQRMNzdXg0 |
     | Tech Founders | cal-MYGUjBdPq03xyww |

4. **Luma Berlin discover feed:** `GET https://api.lu.ma/discover/get-paginated-events?discover_place_api_id=discplace-gCfX0s3E9Hgo3rG&pagination_limit=100`. Mostly lifestyle events, so apply the keyword filter.
5. **Eventbrite JSON-LD:** `https://www.eventbrite.de/d/germany--berlin/{venture-capital|investor|startup-pitch|angel-investor}/`
   - Parse `<script type="application/ld+json">`, then `ItemList.itemListElement[].item`: name, startDate, url, location.address.addressLocality.
   - Dedupe by the numeric ID in the URL.
6. **AllEvents JSON-LD:** https://allevents.in/berlin/venture-capital and https://allevents.in/berlin/startups. Keep @type Event; decode `&amp;` in names.
7. **Startup Grind Berlin:** `GET https://www.startupgrind.com/api/event_slim/for_chapter/55/?page_size=20&status=Live`. Fields: `results[].title`, `.start_date`, `.static_url`, `.is_virtual_event`.

**Dead or blocked:** Luma search (401), 10times (403), startup-map.berlin (403), Factory Berlin, Berlin Partner, berlinstartupcalendar.com.

## Event filter (lessons learned)
- The title must be on topic: venture|VC|investor|angel|funding|fundraising|pitch night/deck|demo day|founders|funders|seed|startup|Gründer|Investoren.
- For broad sources, a strong VC word must appear in the title or description. A bare "pitch" pulls in journalism and film events.
- Exclude: online, webinar, real estate, crypto, trading, dating, journalism, film, creators.
- Dedupe recurring series by normalised title (digits stripped), keeping the earliest date.
- Horizon: 120 days.

## v2 additions (verified live 2026-12-04 by the Python fetchers; code in app/fetchers/)

### Jobs: more VC/PE boards (app/fetchers/jobs.py FIRMS)
- Greenhouse: adamsstreetpartners (Adams Street), stepstone (StepStone Group), forbion (Forbion), lexingtonpartners (Lexington), theriversidecompany (Riverside), permira (Permira, empty), oakleycapital (Oakley, empty), isquaredcapital (I Squared, empty).
- Workday (`POST https://{host}/wday/cxs/{tenant}/{site}/jobs`): carlyle.wd1/carlyle/Carlyle, aureliusinvest.wd3/aureliusinvest/AURELIUS, lgtcp.wd502/lgtcp/lgtcpcurrentvacancies, aquilacapital.wd3/aquilacapital/AquilaCapital, sagardholdings.wd10/sagardholdings/sagardcareers, brookfield.wd5/brookfield/brookfield. (Hamilton Lane is on wd108 but the site name was not found.)
- Personio XML: armira-beteiligungen-gmbh-co-kg (Armira), dpe-investment (DPE), emeram-capital-partners-gmbh (Emeram), merantix, htgf (HTGF), samaipata, redstone-digital-gmbh, coparion; `.jobs.personio.com`: norvestor, cusp-capital-partners-gmbh. (afinum-management-gmbh 404 on .de: not added.)
- Recruitee: meridiam, paragonpartners, egeria, ackermansvanhaaren, visionariesclub.
- Teamtailor RSS: auctuscapitalpartnersag-1743583356, collercapital-1660725598, axcel, norrskenvc, mutares, capman.
- SmartRecruiters: rocketinternet. Ashby: pemberton. HiBob: dbag (header companyidentifier). BambooHR (`https://{slug}.bamboohr.com/careers/list`, detail `/careers/{id}/detail`): summaequity. Breezy (`https://{slug}.breezy.hr/json`): dtcp.
- Workable widget (`GET https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true`; v3 POST endpoint also exists): baldertoncapital, northzone, creandum, pointnine, speedinvest, partech, seedcamp, localglobe, accel, project-a, hayfin-capital-management. Accounts exist but were empty on 2026-12-04. **Workable rate-limits hard (429)**: the fetcher calls them one at a time, 2 s apart, as one grouped source that only warns on failures.
- Wrong-company slug collisions to avoid: ashby maki/plural/andera/apollo/lightspeed/sequoia, greenhouse cherry/pantheon/expedition/polaris, teamtailor patria, personio ares, recruitee apax.
- Careers pages of Atomico, Creandum, Speedinvest, Cherry, HV, btov, Holtzbrinck, Earlybird, HTGF, Insight, Octopus etc. embed **portfolio** job boards (Getro/Consider), not their own roles: not usable as firm boards.

### Jobs: FP&A / Strategic Finance (COMPANIES, 110 boards)
- ATS boards of EEA scale-ups and VC-backed companies (Greenhouse, Ashby, Lever incl. `api.eu.lever.co`, SmartRecruiters with paging + detail `/v1/companies/{id}/postings/{postingId}`, Personio, Recruitee, Teamtailor); the full list with slugs is in `COMPANIES` in app/fetchers/jobs.py (e.g. N26, Trade Republic=traderepublicbank, HelloFresh, Celonis, GetYourGuide, Raisin, SumUp, Flix, Enpal, Qonto, Alan, Doctolib, Pennylane, Adyen, Mollie, Bunq, Delivery Hero (SR), Wolt, Supercell, Helsing, Isar Aerospace, Parloa, Upvest, Legora, Lovable, TravelPerk=perk, Satispay, Bitpanda, GoStudent, Too Good To Go, Pleo, Stegra ...).
- Greenhouse for big boards: list without content, then `/jobs/{id}` only for matching titles.
- **Arbeitnow**: `GET https://www.arbeitnow.com/api/job-board-api?page=N` (300 jobs/page, keyless; terms: free public API, do not abuse, link back). We read 5 pages/day. Mostly German-language postings, so few hits.
- **Bundesagentur für Arbeit Jobsuche**: search `GET https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs?was=...&size=100&angebotsart=1&veroeffentlichtseit=60` (v4 search now 403), detail `GET .../pc/v4/jobdetails/{base64(refnr)}` (gives `stellenangebotsBeschreibung`), both with header `X-API-Key: jobboerse-jobsuche` (the public client id documented at jobsuche.api.bund.dev). Link: `https://www.arbeitsagentur.de/jobsuche/jobdetail/{refnr}`. Details only for matching titles (cap 60/run).
- Filters: FP&A / financial planning / finance (insights/business) analyst / finance associate / finance intern → FP&A; strategic finance / corporate finance / corporate development / strategy & finance / M&A (in-house; banks/advisers dropped on aggregators) → Strategic Finance. Excluded: accounting, bookkeeping, payroll, tax, audit, controller-only, AP/AR, treasury, credit/risk, sales, finance operations, data, legal. "Senior Analyst" counts as Analyst.

### Region / languages (all jobs)
- Country via app.geo per location part; a multi-location posting is kept if any part is in the configured region (that part is moved first). Unknown country is dropped unless the text says Europe/EU/EEA/DACH/Nordics (then kept with blank country).
- `languages`: app/fetchers/languages.py detects required languages from the description (fluent/native/business-level/C1/proficient/excellent/working knowledge/"is a must"/Deutschkenntnisse/fließend ...); "a plus"/"nice to have" mentions and adjective uses ("German market") are ignored.

### Berlin startups (app/fetchers/startups.py)
- **EU-Startups** WordPress RSS, paged with `?paged=N`: `https://www.eu-startups.com/tag/berlin/feed/` (HQ-city tag) and `https://www.eu-startups.com/category/germany-startups/feed/` (~10 items/page, ~27 pages per year). Items have `<category>` (Funding, city, investors) and full HTML in `content:encoded`; the first `<strong>`/link of the first paragraph is the company and its website. The tag feed intermittently answers 503; each feed fails independently.
- **Tech.eu** `https://tech.eu/feed/` (latest ~20 only; kept only if the text says Berlin-based).
- Not usable: tech.eu/category/funding/feed (404), siliconallee.com/feed (404), deutsche-startups.de/feed (520), berlinvalley.com/feed (stale since 2019), Gründerszene feed (German features, no funding structure), startbase.de (German; not parsed).
- Kept only when: funding article, Berlin HQ stated (tag or text), round Pre-Seed/Seed/Series A/B stated in title or first paragraph, company parseable; debt/facility/exit/fund-launch news dropped; amounts converted to EUR millions (USD 0.86, GBP 1.15, CHF 1.07; original noted in description).

### Events
- Horizon is now 30 days (filters.EVENT_HORIZON_DAYS).

## 2026-12-17 additions (verified live; code in app/fetchers/jobs.py, app/watchfill.py, .claude/agents/portfolio-jobs-scout.md)

### How they were found
- Pass 1: `watchlist.detect(<firm website>)` on ~300 firm/company websites. 70 had a detectable careers system. VC sites often link a **portfolio** company's board (HV Capital → caronsale, b2venture → ledgy, Alven/Peak → creativefabrica, Antler → connectwise, Atomico → usenourish, Flashpoint → preply, Daphni → lemrock, Calm/Storm → lindus): rejected.
- Pass 2/3: guessed ids on Greenhouse/Teamtailor/SmartRecruiters/Recruitee/Ashby/Lever/Personio/Workable for ~420 names; kept only when the board's own company name (or its postings' text) matched, then checked samples by hand.
- Detector fix: `tt` (Teamtailor script host), `careers-analytics` (Recruitee tracker), `j` (Workable job links) are not company ids (`watchlist._BAD_IDS`).

### Added
- FIRMS (17): Frontline (bamboohr frontlinevc), Fasanara (workable), Montana Capital Partners (personio .com), Hamilton Lane (workday hamiltonlane.wd108 / site `search`), Muzinich (workday muzinich.wd5 / muzinichcareers), Haniel (personio, FO), Novo Holdings (workable, FO), Ferd (teamtailor, FO), Acton Capital / BlueYard / Revent (workable, empty now), Investor AB (teamtailor `investor`, FO), BC Partners (recruitee bcpartners), COFRA Holding (greenhouse cofraholding, FO), Next47 (greenhouse), Prosus (ashby prosus), TA Associates (smartrecruiters taassociates).
- COMPANIES (59): see the "added 2026-12-17" block in jobs.py (Scalable Capital, Payhawk, Mistral AI, ElevenLabs, Miro, Alma, Billie, Tibber, Relex, Cabify, Sword Health, Coda, Unobravo, many Berlin energy/health startups…).
- Most European VC/PE/family-office firms have **no public careers system** (own HTML page or LinkedIn only); the watchlist-scout / vc-, pe-, family-office-jobs-scouts cover those.

### More wrong-company collisions (do not add)
greenhouse cherry/pantheon/remote(General Assembly)/bird/flash/axon/alliance/wise/discoverycapital, ashby notion/felix/flink/swan/maki/plural/andera/phoenix/graphitehq/interface, lever picus, teamtailor united/lifeline/picnic(Finnish chain)/porsche/maj/inven/breega(portfolio jobs), recruitee change/apax/ivypartners/vito, smartrecruiters quadriga/athos/tikehaucapital(test only)/capza(stale).

### Rate limits
- Personio answers 429 after many quick requests: `jobs.personio()` now runs one request at a time, 0.4 s apart, 3 retries. Workable company boards are grouped like the firm ones.

### Startups / events (tested 2026-12-17)
- Funding feeds tested, **none added**: no Berlin rounds beyond EU-Startups in 12 months of trendingtopics.eu, siliconcanals.com, sifted.eu, therecursive.com, eu-startups funding/munich/hamburg; techfundingnews/finsmes 403; tech.eu deals/fintechfutures/siliconallee 404; startup-insider invalid XML; Gründerszene German.
- Eventbrite: `/founders/` and `/entrepreneurs/` pages added (Munich 7 → 15 kept events in a test). Luma fund calendars give almost nothing (6 raw events across 13 Berlin calendars on 2026-12-14); no new calendars added.

## 2026-12-18 additions (code in app/fetchers/funds.py, app/funds.py, app/fetchers/startups.py)

- **Funds that just raised** (`python -m app.funds`, daily step 8a, "Check fund news" in Companies → 🆕 view). Free RSS feeds:
  EU-Startups (6 pages), Tech.eu, Sifted (ignores `?paged`), AltAssets (3), Private Equity Wire, Silicon Canals (6), Trending Topics (6), The Recursive (4).
  Filter: fund noun (not "fundraising"/"seed funding"/"to fund") + close/launch verb + parsed manager + clearly European.
  First full read: 484 articles → 4 funds (Genesis Capital, Chorus Capital, Deutsche AM and Russell, CVC Credit). It's a low yield, but the stories are genuine.
  Funds with a website from the last 183 days go to the watchlist automatically. None of the first 4 had a website in the article.
- **Seeded watchlist**: 151 European funds without a public careers system (`auto="European fund list…"`). The watchlist-scout checks 25 a run, least recently checked first (`python -m app.watchlist --agent-batch 25`).
- **Startups per city**: `startups-scout` agent (2 per city: recent + older) replaces berlin-startups-scout (backup in backup/2026-12-18-before-startup-cities/).
  Free feeds per city: the EU-Startups city tag + EU-Startups country category + Tech.eu (both shared between cities in one run, `_feed()` cache).
  Country slugs verified: germany-, france-, austria-startups. Returned 404: netherlands-startups, nordic-startups. The others are untested; a 404 only drops that feed.
  EU-Startups often times out (12 min in one test before the cache, retries now 1).
  Test Berlin+Munich: 8 new (Munich 7 incl. Interloom, Orbem, Doctario; Berlin 3 already known).
