"""English-language jobs in the EEA (Internship / Analyst / Associate):

* VC / PE: the firms' own public careers-site (ATS) APIs (FIRMS), plus eFinancialCareers when
  EFC_ENABLED=1.
* FP&A / Strategic Finance: public ATS boards of European scale-ups and VC-backed companies
  (COMPANIES), plus two free, keyless job APIs: Arbeitnow and the Bundesagentur fuer Arbeit
  Jobsuche API.

Every source is a zero-argument callable returning {"items": [...], "raw": int, "dropped": {reason: n}}.
Exceptions propagate to the caller (app.fetch_to_inbox isolates each source).
"""
import base64
import os
import re
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import date, timedelta

from ..geo import canonical_country, guess_country, is_allowed
from ..sectors import finance_sector, known_stage
from . import filters as F
from .http import get_json, get_text, post_json
from .languages import detect_languages

# ---------------------------------------------------------------- VC / PE firms
# ats: greenhouse | workday | ashby | lever | workable | personio | recruitee | smartrecruiters |
#      rss (Teamtailor) | pinpoint | hibob
FIRMS = [
    # Greenhouse
    {"ats": "greenhouse", "id": "eqtpartners", "name": "EQT", "cat": "PE"},
    {"ats": "greenhouse", "id": "stage", "name": "KKR", "cat": "PE"},
    {"ats": "greenhouse", "id": "generalatlantic", "name": "General Atlantic", "cat": "PE"},
    {"ats": "greenhouse", "id": "tpgcareers", "name": "TPG", "cat": "PE"},
    {"ats": "greenhouse", "id": "summitpartnerslp", "name": "Summit Partners", "cat": "PE"},
    # Workday
    {"ats": "workday", "host": "ardian.wd103.myworkdayjobs.com", "tenant": "ardian", "site": "ArdianCareers", "name": "Ardian", "cat": "PE"},
    {"ats": "workday", "host": "icg.wd3.myworkdayjobs.com", "tenant": "icg", "site": "External_Careers", "name": "ICG", "cat": "PE"},
    {"ats": "workday", "host": "tritonpartners.wd3.myworkdayjobs.com", "tenant": "tritonpartners", "site": "External", "name": "Triton", "cat": "PE"},
    {"ats": "workday", "host": "harbourvest.wd5.myworkdayjobs.com", "tenant": "harbourvest", "site": "HVP", "name": "HarbourVest", "cat": "PE"},
    {"ats": "workday", "host": "blackstone.wd1.myworkdayjobs.com", "tenant": "blackstone", "site": "Blackstone_Careers", "name": "Blackstone", "cat": "PE"},
    {"ats": "workday", "host": "3i.wd103.myworkdayjobs.com", "tenant": "3i", "site": "Intern_Career", "name": "3i", "cat": "PE"},
    {"ats": "workday", "host": "baincapital.wd1.myworkdayjobs.com", "tenant": "baincapital", "site": "External_Public", "name": "Bain Capital", "cat": "PE"},
    # Ashby
    {"ats": "ashby", "id": "earlybirdvc", "name": "Earlybird", "cat": "VC"},
    # Personio XML
    {"ats": "personio", "id": "redalpine", "name": "Redalpine", "cat": "VC"},
    {"ats": "personio", "id": "verdane", "name": "Verdane", "cat": "PE"},
    {"ats": "personio", "id": "lakestar", "name": "Lakestar", "cat": "VC"},
    # Recruitee
    {"ats": "recruitee", "id": "paipartners", "name": "PAI Partners", "cat": "PE"},
    {"ats": "recruitee", "id": "ikpartners", "name": "IK Partners", "cat": "PE"},
    {"ats": "recruitee", "id": "newion", "name": "Newion", "cat": "VC"},
    # SmartRecruiters
    {"ats": "smartrecruiters", "id": "revaia", "name": "Revaia", "cat": "VC"},
    # Teamtailor RSS
    {"ats": "rss", "url": "https://career.nordiccapital.com/jobs.rss", "name": "Nordic Capital", "cat": "PE"},
    {"ats": "rss", "url": "https://antininfrastructurepartners-1655458195.teamtailor.com/jobs.rss", "name": "Antin Infrastructure Partners", "cat": "PE"},
    # Pinpoint
    {"ats": "pinpoint", "id": "cinven", "name": "Cinven", "cat": "PE"},
    # HiBob
    {"ats": "hibob", "id": "entrepreneursfirst", "name": "Entrepreneur First", "cat": "VC"},
    # ---- added in v2 (each slug verified live on 2026-12-04; see docs/verified-sources.md)
    {"ats": "bamboohr", "id": "summaequity", "name": "Summa Equity", "cat": "PE"},
    {"ats": "rss", "url": "https://auctuscapitalpartnersag-1743583356.teamtailor.com/jobs.rss", "name": "Auctus Capital Partners", "cat": "PE"},
    {"ats": "hibob", "id": "dbag", "name": "DBAG", "cat": "PE"},
    {"ats": "personio", "id": "emeram-capital-partners-gmbh", "name": "Emeram Capital Partners", "cat": "PE"},
    {"ats": "workday", "host": "carlyle.wd1.myworkdayjobs.com", "tenant": "carlyle", "site": "Carlyle", "name": "Carlyle", "cat": "PE"},
    {"ats": "rss", "url": "https://collercapital-1660725598.teamtailor.com/jobs.rss", "name": "Coller Capital", "cat": "PE"},
    {"ats": "recruitee", "id": "meridiam", "name": "Meridiam", "cat": "PE"},
    {"ats": "personio", "id": "redstone-digital-gmbh", "name": "Redstone", "cat": "VC"},
    {"ats": "ashby", "id": "pemberton", "name": "Pemberton", "cat": "PE"},
    {"ats": "personio", "id": "norvestor", "domain": "com", "name": "Norvestor", "cat": "PE"},
    {"ats": "greenhouse", "id": "adamsstreetpartners", "name": "Adams Street Partners", "cat": "PE"},
    {"ats": "workday", "host": "aureliusinvest.wd3.myworkdayjobs.com", "tenant": "aureliusinvest", "site": "AURELIUS", "name": "Aurelius", "cat": "PE"},
    {"ats": "personio", "id": "coparion", "name": "coparion", "cat": "VC"},
    {"ats": "workday", "host": "lgtcp.wd502.myworkdayjobs.com", "tenant": "lgtcp", "site": "lgtcpcurrentvacancies", "name": "LGT Capital Partners", "cat": "PE"},
    {"ats": "workday", "host": "aquilacapital.wd3.myworkdayjobs.com", "tenant": "aquilacapital", "site": "AquilaCapital", "name": "Aquila Capital", "cat": "PE"},
    {"ats": "workday", "host": "sagardholdings.wd10.myworkdayjobs.com", "tenant": "sagardholdings", "site": "sagardcareers", "name": "Sagard", "cat": "PE"},
    {"ats": "recruitee", "id": "ackermansvanhaaren", "name": "Ackermans & van Haaren", "cat": "PE"},
    {"ats": "personio", "id": "dpe-investment", "name": "DPE Deutsche Private Equity", "cat": "PE"},
    {"ats": "personio", "id": "armira-beteiligungen-gmbh-co-kg", "name": "Armira", "cat": "PE"},
    {"ats": "breezy", "id": "dtcp", "name": "DTCP", "cat": "VC"},
    {"ats": "workday", "host": "brookfield.wd5.myworkdayjobs.com", "tenant": "brookfield", "site": "brookfield", "name": "Brookfield", "cat": "PE"},
    {"ats": "personio", "id": "cusp-capital-partners-gmbh", "domain": "com", "name": "Cusp Capital", "cat": "VC"},
    {"ats": "greenhouse", "id": "permira", "name": "Permira", "cat": "PE"},
    {"ats": "greenhouse", "id": "oakleycapital", "name": "Oakley Capital", "cat": "PE"},
    {"ats": "greenhouse", "id": "stepstone", "name": "StepStone Group", "cat": "PE"},
    {"ats": "greenhouse", "id": "forbion", "name": "Forbion", "cat": "VC"},
    {"ats": "greenhouse", "id": "lexingtonpartners", "name": "Lexington Partners", "cat": "PE"},
    {"ats": "smartrecruiters", "id": "rocketinternet", "name": "Rocket Internet", "cat": "VC"},
    {"ats": "recruitee", "id": "egeria", "name": "Egeria", "cat": "PE"},
    {"ats": "rss", "url": "https://axcel.teamtailor.com/jobs.rss", "name": "Axcel", "cat": "PE"},
    {"ats": "rss", "url": "https://norrskenvc.teamtailor.com/jobs.rss", "name": "Norrsken VC", "cat": "VC"},
    {"ats": "personio", "id": "merantix", "name": "Merantix", "cat": "VC"},
    {"ats": "recruitee", "id": "paragonpartners", "name": "Paragon Partners", "cat": "PE"},
    {"ats": "rss", "url": "https://mutares.teamtailor.com/jobs.rss", "name": "Mutares", "cat": "PE"},
    {"ats": "greenhouse", "id": "theriversidecompany", "name": "The Riverside Company", "cat": "PE"},
    {"ats": "greenhouse", "id": "isquaredcapital", "name": "I Squared Capital", "cat": "PE"},
    {"ats": "personio", "id": "htgf", "name": "High-Tech Gründerfonds", "cat": "VC"},
    {"ats": "rss", "url": "https://capman.teamtailor.com/jobs.rss", "name": "CapMan", "cat": "PE"},
    {"ats": "recruitee", "id": "visionariesclub", "name": "Visionaries Club", "cat": "VC"},
    {"ats": "personio", "id": "samaipata", "name": "Samaipata", "cat": "VC"},
    # Workable accounts (exist and answer; most are empty between hiring rounds)
    {"ats": "workable", "id": "baldertoncapital", "name": "Balderton Capital", "cat": "VC"},
    {"ats": "workable", "id": "northzone", "name": "Northzone", "cat": "VC"},
    {"ats": "workable", "id": "creandum", "name": "Creandum", "cat": "VC"},
    {"ats": "workable", "id": "pointnine", "name": "Point Nine", "cat": "VC"},
    {"ats": "workable", "id": "speedinvest", "name": "Speedinvest", "cat": "VC"},
    {"ats": "workable", "id": "partech", "name": "Partech", "cat": "VC"},
    {"ats": "workable", "id": "seedcamp", "name": "Seedcamp", "cat": "VC"},
    {"ats": "workable", "id": "localglobe", "name": "LocalGlobe", "cat": "VC"},
    {"ats": "workable", "id": "accel", "name": "Accel", "cat": "VC"},
    {"ats": "workable", "id": "project-a", "name": "Project A Ventures", "cat": "VC"},
    {"ats": "workable", "id": "hayfin-capital-management", "name": "Hayfin", "cat": "PE"},
    # ---- added 2026-12-17: found from each firm's own website or a name-checked careers-system id
    {"ats": "bamboohr", "id": "frontlinevc", "name": "Frontline Ventures", "cat": "VC"},
    {"ats": "workable", "id": "fasanara", "name": "Fasanara Capital", "cat": "PE"},
    {"ats": "personio", "id": "montana-capital-partners", "domain": "com", "name": "Montana Capital Partners", "cat": "PE"},
    {"ats": "workday", "host": "hamiltonlane.wd108.myworkdayjobs.com", "tenant": "hamiltonlane", "site": "search", "name": "Hamilton Lane", "cat": "PE"},
    {"ats": "workday", "host": "muzinich.wd5.myworkdayjobs.com", "tenant": "muzinich", "site": "muzinichcareers", "name": "Muzinich", "cat": "PE"},
    {"ats": "personio", "id": "haniel", "name": "Haniel", "cat": "Family Office"},
    {"ats": "workable", "id": "novoholdings", "name": "Novo Holdings", "cat": "Family Office"},
    {"ats": "rss", "url": "https://ferd.teamtailor.com/jobs.rss", "name": "Ferd", "cat": "Family Office"},
    {"ats": "workable", "id": "actoncapital", "name": "Acton Capital", "cat": "VC"},
    {"ats": "workable", "id": "blueyard", "name": "BlueYard", "cat": "VC"},
    {"ats": "workable", "id": "revent", "name": "Revent", "cat": "VC"},
    {"ats": "rss", "url": "https://investor.teamtailor.com/jobs.rss", "name": "Investor AB", "cat": "Family Office"},
    {"ats": "recruitee", "id": "bcpartners", "name": "BC Partners", "cat": "PE"},
    {"ats": "greenhouse", "id": "cofraholding", "name": "COFRA Holding", "cat": "Family Office"},
    {"ats": "greenhouse", "id": "next47", "name": "Next47", "cat": "VC"},
    {"ats": "ashby", "id": "prosus", "name": "Prosus", "cat": "VC"},
    {"ats": "smartrecruiters", "id": "taassociates", "name": "TA Associates", "cat": "PE"},
]

# ---------------------------------------------------------------- FP&A / Strategic Finance employers
# Public ATS boards of EEA scale-ups / VC-backed companies (verified live 2026-12-04).
COMPANIES = [
    {"ats": "personio", "name": "1Komma5", "id": "1komma5grad"},
    {"ats": "greenhouse", "name": "Adyen", "id": "adyen"},
    {"ats": "lever", "name": "Agicap", "id": "agicap"},
    {"ats": "rss", "url": "https://akeneo.teamtailor.com/jobs.rss", "name": "Akeneo"},
    {"ats": "ashby", "name": "Alan", "id": "alan"},
    {"ats": "ashby", "name": "Aleph Alpha", "id": "alephalpha"},
    {"ats": "greenhouse", "name": "Algolia", "id": "algolia"},
    {"ats": "greenhouse", "name": "Auto1", "id": "auto1group"},
    {"ats": "greenhouse", "name": "Avi Medical", "id": "avimedical"},
    {"ats": "ashby", "name": "Babbel", "id": "babbel"},
    {"ats": "ashby", "name": "BackMarket", "id": "backmarket"},
    {"ats": "greenhouse", "name": "Bitpanda", "id": "bitpanda"},
    {"ats": "ashby", "name": "Bitvavo", "id": "bitvavo"},
    {"ats": "ashby", "name": "Buena", "stage": "startup", "id": "buena"},
    {"ats": "ashby", "name": "Bunch", "stage": "startup", "id": "bunch"},
    {"ats": "recruitee", "name": "Bunq", "id": "bunq"},
    {"ats": "greenhouse", "name": "Catawiki", "id": "catawiki"},
    {"ats": "greenhouse", "name": "Celonis", "id": "celonis"},
    {"ats": "personio", "name": "Clark", "id": "clark"},
    {"ats": "greenhouse", "name": "Cognite", "id": "cognite"},
    {"ats": "greenhouse", "name": "Commercetools", "id": "commercetools"},
    {"ats": "greenhouse", "name": "Contentful", "id": "contentful"},
    {"ats": "lever", "name": "Contentsquare", "id": "contentsquare"},
    {"ats": "greenhouse", "name": "Dataiku", "id": "dataiku"},
    {"ats": "ashby", "name": "DeepL", "id": "deepl"},
    {"ats": "greenhouse", "name": "Deliveroo", "id": "deliveroo"},
    {"ats": "smartrecruiters", "name": "Delivery Hero", "id": "deliveryhero"},
    {"ats": "ashby", "name": "Docplanner", "id": "docplanner"},
    {"ats": "ashby", "name": "Doctolib", "id": "doctolib"},
    {"ats": "ashby", "name": "Dust", "stage": "startup", "id": "dust"},
    {"ats": "smartrecruiters", "name": "Ecovadis", "id": "ecovadis"},
    {"ats": "greenhouse", "name": "Elastic", "id": "elastic"},
    {"ats": "ashby", "name": "Enpal", "id": "enpal"},
    {"ats": "greenhouse", "name": "Feedzai", "id": "feedzai"},
    {"ats": "greenhouse", "name": "Finom", "id": "finom"},
    {"ats": "greenhouse", "name": "Flipdish", "id": "flipdish"},
    {"ats": "greenhouse", "name": "Flix", "id": "flix"},
    {"ats": "ashby", "name": "Forto", "id": "forto"},
    {"ats": "greenhouse", "name": "Freenow", "id": "freenow"},
    {"ats": "ashby", "name": "GetYourGuide", "id": "getyourguide"},
    {"ats": "greenhouse", "name": "GoCardless", "id": "gocardless"},
    {"ats": "greenhouse", "name": "GoStudent", "id": "gostudent"},
    {"ats": "greenhouse", "name": "Grover", "id": "grover"},
    {"ats": "ashby", "name": "H Company", "stage": "startup", "id": "hcompany"},
    {"ats": "greenhouse", "name": "HelloFresh", "id": "hellofresh"},
    {"ats": "greenhouse", "name": "Helsing", "id": "helsing"},
    {"ats": "ashby", "name": "Holidu", "id": "holidu"},
    {"ats": "smartrecruiters", "name": "Home24", "id": "home24"},
    {"ats": "rss", "url": "https://idealista.teamtailor.com/jobs.rss", "name": "Idealista"},
    {"ats": "greenhouse", "name": "Intercom", "id": "intercom"},
    {"ats": "greenhouse", "name": "Ionos", "id": "ionos"},
    {"ats": "greenhouse", "name": "Isar Aerospace", "id": "isaraerospace"},
    {"ats": "rss", "url": "https://jobandtalent.teamtailor.com/jobs.rss", "name": "Jobandtalent"},
    {"ats": "ashby", "name": "Langdock", "stage": "startup", "id": "langdock"},
    {"ats": "ashby", "name": "Ledger", "id": "ledger"},
    {"ats": "ashby", "name": "Legora", "id": "legora"},
    {"ats": "ashby", "name": "Lovable", "id": "lovable"},
    {"ats": "rss", "url": "https://lunar.teamtailor.com/jobs.rss", "name": "Lunar"},
    {"ats": "lever", "name": "Malt", "id": "malt"},
    {"ats": "greenhouse", "name": "Marvel Fusion", "id": "marvelfusion"},
    {"ats": "greenhouse", "name": "Mentimeter", "id": "mentimeter"},
    {"ats": "greenhouse", "name": "Mirakl", "id": "mirakl"},
    {"ats": "ashby", "name": "Mollie", "id": "mollie"},
    {"ats": "ashby", "name": "Moss", "id": "moss"},
    {"ats": "greenhouse", "name": "N26", "id": "n26"},
    {"ats": "rss", "url": "https://ornikar.teamtailor.com/jobs.rss", "name": "Ornikar"},
    {"ats": "personio", "name": "Ottonova", "id": "ottonova"},
    {"ats": "greenhouse", "name": "Oura", "id": "oura"},
    {"ats": "ashby", "name": "Parloa", "id": "parloa"},
    {"ats": "rss", "url": "https://payfit.teamtailor.com/jobs.rss", "name": "Payfit"},
    {"ats": "ashby", "name": "Pennylane", "id": "pennylane"},
    {"ats": "ashby", "name": "Photoroom", "id": "photoroom"},
    {"ats": "lever", "name": "Pigment", "id": "pigment"},
    {"ats": "ashby", "name": "Pleo", "id": "pleo"},
    {"ats": "ashby", "name": "Pliant", "id": "pliant"},
    {"ats": "rss", "url": "https://polestar.teamtailor.com/jobs.rss", "name": "Polestar"},
    {"ats": "lever", "name": "Prima", "id": "prima", "host": "api.eu.lever.co"},
    {"ats": "ashby", "name": "Qonto", "id": "qonto"},
    {"ats": "greenhouse", "name": "Raisin", "id": "raisin"},
    {"ats": "greenhouse", "name": "Refurbed", "id": "refurbed"},
    {"ats": "ashby", "name": "Rohlik", "id": "rohlik"},
    {"ats": "ashby", "name": "Satispay", "id": "satispay"},
    {"ats": "greenhouse", "name": "Smartly", "id": "smartlyio"},
    {"ats": "greenhouse", "name": "Solaris", "id": "solarisbank"},
    {"ats": "lever", "name": "Spotify", "id": "spotify"},
    {"ats": "greenhouse", "name": "Staffbase", "id": "staffbase"},
    {"ats": "rss", "url": "https://starship.teamtailor.com/jobs.rss", "name": "Starship"},
    {"ats": "rss", "url": "https://stegra.teamtailor.com/jobs.rss", "name": "Stegra"},
    {"ats": "greenhouse", "name": "Stripe", "id": "stripe"},
    {"ats": "greenhouse", "name": "SumUp", "id": "sumup"},
    {"ats": "ashby", "name": "Supercell", "id": "supercell"},
    {"ats": "lever", "name": "Swile", "id": "swile"},
    {"ats": "greenhouse", "name": "Tines", "id": "tines"},
    {"ats": "ashby", "name": "Too Good To Go", "id": "toogoodtogo"},
    {"ats": "greenhouse", "name": "Trade Republic", "id": "traderepublicbank"},
    {"ats": "ashby", "name": "TravelPerk", "id": "perk"},
    {"ats": "greenhouse", "name": "Truecaller", "id": "truecaller"},
    {"ats": "ashby", "name": "Trustly", "id": "trustly"},
    {"ats": "greenhouse", "name": "Typeform", "id": "typeform"},
    {"ats": "ashby", "name": "UiPath", "id": "uipath"},
    {"ats": "ashby", "name": "Upvest", "id": "upvest"},
    {"ats": "greenhouse", "name": "Veriff", "id": "veriff"},
    {"ats": "lever", "name": "Vestiaire", "id": "vestiairecollective"},
    {"ats": "rss", "url": "https://vipps.teamtailor.com/jobs.rss", "name": "Vipps"},
    {"ats": "personio", "name": "Vivid", "id": "vivid"},
    {"ats": "greenhouse", "name": "Wallapop", "id": "wallapop"},
    {"ats": "ashby", "name": "Wayflyer", "id": "wayflyer"},
    {"ats": "smartrecruiters", "name": "Wise", "id": "wise"},
    {"ats": "greenhouse", "name": "Wolt", "id": "wolt"},
    {"ats": "ashby", "name": "Workhuman", "id": "workhuman"},
    # ---- added 2026-12-17 (verified live; startups marked stage)
    {"ats": "smartrecruiters", "name": "Scalable Capital", "id": "ScalableGmbH"},
    {"ats": "greenhouse", "name": "Payhawk", "id": "payhawkio"},
    {"ats": "ashby", "name": "Epidemic Sound", "id": "epidemic-sound"},
    {"ats": "rss", "name": "IQM", "url": "https://iqm.teamtailor.com/jobs.rss"},
    {"ats": "greenhouse", "name": "Scalapay", "id": "scalapaysrl"},
    {"ats": "greenhouse", "name": "Talkdesk", "id": "talkdesk2"},
    {"ats": "workable", "name": "Fenergo", "id": "fenergocareers"},
    {"ats": "rss", "name": "Lightyear", "url": "https://lightyear.teamtailor.com/jobs.rss", "stage": "startup"},
    {"ats": "workable", "name": "Booksy", "id": "booksy-1"},
    {"ats": "ashby", "name": "Mistral AI", "id": "mistral.ai"},
    {"ats": "workable", "name": "Hugging Face", "id": "huggingface"},
    {"ats": "personio", "name": "Tado", "id": "tado"},
    {"ats": "ashby", "name": "n8n", "id": "n8n"},
    {"ats": "ashby", "name": "Ecosia", "id": "ecosia.org"},
    {"ats": "greenhouse", "name": "Ada Health", "id": "adahealth"},
    {"ats": "ashby", "name": "Knowunity", "id": "knowunity", "stage": "startup"},
    {"ats": "ashby", "name": "Tacto", "id": "tacto", "stage": "startup"},
    {"ats": "ashby", "name": "Cosuno", "id": "cosuno", "stage": "startup"},
    {"ats": "breezy", "name": "Alasco", "id": "alasco", "stage": "startup"},
    {"ats": "greenhouse", "name": "Planradar", "id": "planradar"},
    {"ats": "personio", "name": "Cylib", "id": "cylib-gmbh", "domain": "com", "stage": "startup"},
    {"ats": "greenhouse", "name": "spektr", "id": "spektr", "stage": "startup"},
    {"ats": "rss", "name": "Unobravo", "url": "https://unobravointernational.teamtailor.com/jobs.rss"},
    {"ats": "lever", "name": "Coda", "id": "Coda"},
    {"ats": "ashby", "name": "CoachHub", "id": "CoachHub%20Careers"},
    {"ats": "ashby", "name": "Payrails", "id": "payrails", "stage": "startup"},
    {"ats": "lever", "name": "Finn", "id": "finn"},
    {"ats": "personio", "name": "Topi", "id": "topi", "stage": "startup"},
    {"ats": "ashby", "name": "Lemon.markets", "id": "lemon-markets", "stage": "startup"},
    {"ats": "personio", "name": "Envelio", "id": "envelio", "stage": "startup"},
    {"ats": "ashby", "name": "Reonic", "id": "reonic"},
    {"ats": "personio", "name": "Node.energy", "id": "node-energy", "stage": "startup"},
    {"ats": "personio", "name": "Enter", "id": "baupal-gmbh", "stage": "startup"},
    {"ats": "personio", "name": "Kraftblock", "id": "kraftblock", "stage": "startup"},
    {"ats": "ashby", "name": "Ostrom", "id": "Ostrom", "stage": "startup"},
    {"ats": "personio", "name": "Gridx", "id": "gridx", "stage": "startup"},
    {"ats": "ashby", "name": "Nelly", "id": "nelly", "stage": "startup"},
    {"ats": "ashby", "name": "Avelios", "id": "avelios-medical", "stage": "startup"},
    {"ats": "personio", "name": "Climedo", "id": "climedo", "stage": "startup"},
    {"ats": "personio", "name": "Mediaire", "id": "mediaire", "stage": "startup"},
    {"ats": "ashby", "name": "Miro", "id": "miro"},
    {"ats": "ashby", "name": "Billie", "id": "billie"},
    {"ats": "ashby", "name": "Alma", "id": "alma"},
    {"ats": "greenhouse", "name": "Ledgy", "id": "ledgy", "stage": "startup"},
    {"ats": "rss", "name": "Tibber", "url": "https://tibber.teamtailor.com/jobs.rss"},
    {"ats": "greenhouse", "name": "Relex", "id": "relex"},
    {"ats": "ashby", "name": "Kiwi.com", "id": "kiwi-com"},
    {"ats": "greenhouse", "name": "Cabify", "id": "cabify"},
    {"ats": "rss", "name": "Seedtag", "url": "https://seedtag.teamtailor.com/jobs.rss"},
    {"ats": "greenhouse", "name": "Sword Health", "id": "swordhealth"},
    {"ats": "ashby", "name": "Brainly", "id": "brainly"},
    {"ats": "ashby", "name": "ElevenLabs", "id": "elevenlabs"},
    {"ats": "ashby", "name": "Poolside", "id": "poolside"},
    {"ats": "ashby", "name": "Sorare", "id": "sorare"},
    {"ats": "ashby", "name": "Upflow", "id": "upflow", "stage": "startup"},
    {"ats": "ashby", "name": "Black Forest Labs", "id": "black-forest-labs"},
    {"ats": "ashby", "name": "Proxima Fusion", "id": "proxima-fusion", "stage": "startup"},
    {"ats": "rss", "name": "Sunday", "url": "https://sunday.teamtailor.com/jobs.rss"},
    {"ats": "smartrecruiters", "name": "Kaia Health", "id": "kaiahealth"},
]


def _raw(title, location, url, date_="", desc="", deadline="", lang="", country="", **extra):
    d = {"title": F.clean(title), "location": F.clean(location), "url": (url or "").strip(),
         "date": date_ or "", "desc": desc or "", "deadline": deadline or "", "lang": lang or "",
         "country": country or ""}
    d.update(extra)
    return d


def _title_ok(title: str, kind: str) -> bool:
    """Cheap title pre-check before fetching a detail page (kind: 'firm' or 'finance')."""
    if kind == "finance":
        cat, lvl, why = F.finance_reject_reason(title, "x" * 100 + " the and with you our will for of to")
        return not why
    return F.promising_title(title)


# ---------------------------------------------------------------- ATS adapters
def greenhouse(f, kind="firm"):
    if kind == "firm":  # small boards: one call with content
        r = get_json(f"https://boards-api.greenhouse.io/v1/boards/{f['id']}/jobs?content=true")
        return [_raw(j.get("title"), _gh_location(j), j.get("absolute_url"),
                     j.get("first_published") or j.get("updated_at"), F.strip_html(j.get("content")))
                for j in r.get("jobs") or []]
    r = get_json(f"https://boards-api.greenhouse.io/v1/boards/{f['id']}/jobs")
    out = []
    for j in r.get("jobs") or []:
        raw = _raw(j.get("title"), _gh_location(j), j.get("absolute_url"), j.get("first_published") or j.get("updated_at"))
        if _title_ok(raw["title"], kind):
            try:
                d = get_json(f"https://boards-api.greenhouse.io/v1/boards/{f['id']}/jobs/{j.get('id')}")
                raw["desc"] = F.strip_html(d.get("content"))
                raw["location"] = F.clean(_gh_location(d)) or raw["location"]
            except Exception:
                pass
        out.append(raw)
    return out


def _gh_location(j) -> str:
    loc = (j.get("location") or {}).get("name") or ""
    offices = [o.get("location") or o.get("name") for o in j.get("offices") or [] if isinstance(o, dict)]
    offices = [o for o in offices if o and o.lower() not in loc.lower()]
    return "; ".join([loc] + offices) if loc else "; ".join(offices)


def _workday_posted(text: str, today: date) -> str:
    t = (text or "").lower()
    if "30+" in t:
        return ""  # unknown exact date; detail fetch gives startDate
    if "today" in t:
        return today.isoformat()
    if "yesterday" in t:
        return (today - timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)", t)
    return (today - timedelta(days=int(m.group(1)))).isoformat() if m else ""


def workday(f, kind="firm"):
    base = f"https://{f['host']}/wday/cxs/{f['tenant']}/{f['site']}"
    today = date.fromisoformat(F.berlin_today())
    out, offset, total = [], 0, 0
    while offset < 600:
        r = post_json(f"{base}/jobs", {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": ""})
        posts = r.get("jobPostings") or []
        total = max(total, r.get("total") or 0)  # Workday only reports total on the first page
        for p in posts:
            path = p.get("externalPath") or ""
            out.append(_raw(p.get("title"), p.get("locationsText"), f"https://{f['host']}/en-US/{f['site']}{path}",
                            _workday_posted(p.get("postedOn"), today), _path=path))
        offset += 20
        if not posts or offset >= total:
            break
    # Details only for promising titles whose list location is not clearly outside the region
    for j in out:
        if not _title_ok(j["title"], kind):
            continue
        loc = j["location"]
        c = guess_country(loc)
        if not re.search(r"\d+\s+locations", loc, re.I) and c and not is_allowed(c):
            continue
        try:
            d = get_json(f"{base}{j['_path']}")
        except Exception:
            continue  # keep list data
        info = d.get("jobPostingInfo") or {}
        locs = [info.get("location")] + list(info.get("additionalLocations") or [])
        j["location"] = F.clean("; ".join(x for x in locs if x)) or loc
        j["desc"] = F.strip_html(info.get("jobDescription"))
        if info.get("country"):
            j["country"] = (info.get("country") or {}).get("descriptor", "") if isinstance(info.get("country"), dict) else ""
        if info.get("startDate"):
            j["date"] = info["startDate"]
        if info.get("externalUrl"):
            j["url"] = info["externalUrl"]
    return out


def ashby(f, kind="firm"):
    r = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{f['id']}")
    out = []
    for j in r.get("jobs") or []:
        if j.get("isListed") is False:
            continue
        locs = [j.get("location")] + [(s or {}).get("location") for s in j.get("secondaryLocations") or []]
        addr = ((j.get("address") or {}).get("postalAddress") or {})
        out.append(_raw(j.get("title"), "; ".join(x for x in locs if x), j.get("jobUrl"), j.get("publishedAt"),
                        j.get("descriptionPlain") or "", country=addr.get("addressCountry") or ""))
    return out


def lever(f, kind="firm"):
    host = f.get("host") or "api.lever.co"
    r = get_json(f"https://{host}/v0/postings/{f['id']}?mode=json")
    out = []
    for j in r if isinstance(r, list) else []:
        cats = j.get("categories") or {}
        locs = [cats.get("location")] + list(cats.get("allLocations") or [])
        loc = "; ".join(dict.fromkeys(x for x in locs if x))
        desc = " ".join([j.get("descriptionPlain") or ""] +
                        [F.strip_html(x.get("content")) for x in j.get("lists") or [] if isinstance(x, dict)] +
                        [j.get("additionalPlain") or ""])
        out.append(_raw(j.get("text"), loc, j.get("hostedUrl"), j.get("createdAt"), desc,
                        country=j.get("country") or ""))
    return out


_WORKABLE_LOCK = threading.Lock()


def workable(f, kind="firm"):
    with _WORKABLE_LOCK:  # Workable rate-limits hard (429): one request at a time, spaced out
        time.sleep(2.0)
        r = get_json(f"https://apply.workable.com/api/v1/widget/accounts/{f['id']}?details=true", retries=3)
    out = []
    for j in r.get("jobs") or []:
        loc = ", ".join(x for x in (j.get("city"), j.get("country")) if x)
        locs = [", ".join(x for x in ((l or {}).get("city"), (l or {}).get("country")) if x) for l in j.get("locations") or []]
        loc = "; ".join(dict.fromkeys(x for x in [loc] + locs if x))
        if j.get("telecommuting") and not loc:
            loc = "Remote"
        out.append(_raw(j.get("title"), loc, j.get("url") or j.get("shortlink"),
                        j.get("published_on") or j.get("created_at"), F.strip_html(j.get("description")),
                        country=j.get("country") or ""))
    return out


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


_PERSONIO_LOCK = threading.Lock()


def personio(f, kind="firm"):
    dom = f.get("domain") or "de"
    with _PERSONIO_LOCK:  # ~45 boards on one host family: space them out so Personio does not answer 429
        time.sleep(0.4)
        xml = get_text(f"https://{f['id']}.jobs.personio.{dom}/xml?language=en", retries=3)
    root = ET.fromstring(xml.encode("utf-8"))
    out = []
    for pos in root.iter("position"):
        def child(name):
            el = pos.find(name)  # direct child only: <name> also appears nested in jobDescriptions
            return (el.text or "").strip() if el is not None else ""
        offices = [child("office")] + [(o.text or "").strip() for o in pos.iter("office")]
        offices = list(dict.fromkeys(o for o in offices if o))
        desc = " ".join(F.strip_html(v.text) for v in pos.iter("value") if v.text)
        out.append(_raw(child("name"), "; ".join(offices),
                        f"https://{f['id']}.jobs.personio.{dom}/job/{child('id')}?language=en",
                        child("createdAt"), desc))
    return out


def recruitee(f, kind="firm"):
    r = get_json(f"https://{f['id']}.recruitee.com/api/offers/")
    out = []
    for o in r.get("offers") or []:
        parts = []
        for x in (o.get("location") or "").split(",") + [o.get("country") or ""]:
            x = x.strip()
            if x and x.lower() not in (p.lower() for p in parts):
                parts.append(x)
        loc = ", ".join(parts)
        desc = F.strip_html((o.get("description") or "") + " " + (o.get("requirements") or ""))
        out.append(_raw(o.get("title"), loc, o.get("careers_url"), o.get("published_at"),
                        desc, lang=_recruitee_lang(o), country=o.get("country_code") or o.get("country") or ""))
    return out


def _recruitee_lang(o) -> str:
    tr = o.get("translations") or {}
    if isinstance(tr, dict) and tr and "en" not in tr:
        return next(iter(tr))
    return ""


def smartrecruiters(f, kind="firm"):
    out, offset = [], 0
    while offset < 1000:
        r = get_json(f"https://api.smartrecruiters.com/v1/companies/{f['id']}/postings?limit=100&offset={offset}")
        content = r.get("content") or []
        for p in content:
            loc = p.get("location") or {}
            country = canonical_country(loc.get("country") or "") or (loc.get("country") or "")
            full = re.sub(r"(,\s*)+", ", ", loc.get("fullLocation") or "").strip(" ,")
            raw = _raw(p.get("name"), full or ", ".join(x for x in (loc.get("city"), country) if x),
                       f"https://jobs.smartrecruiters.com/{f['id']}/{p.get('id')}", p.get("releasedDate"),
                       lang=(p.get("language") or {}).get("code", ""), country=country)
            if loc.get("remote") and not loc.get("city"):
                raw["location"] = f"Remote, {country}" if country else "Remote"
            raw["_id"] = p.get("id")
            out.append(raw)
        offset += 100
        if len(content) < 100 or offset >= (r.get("totalFound") or 0):
            break
    for raw in out:  # descriptions only for promising titles in the region
        if not _title_ok(raw["title"], kind) or (raw["country"] and not is_allowed(raw["country"])):
            continue
        try:
            d = get_json(f"https://api.smartrecruiters.com/v1/companies/{f['id']}/postings/{raw['_id']}")
        except Exception:
            continue
        sec = ((d.get("jobAd") or {}).get("sections") or {})
        raw["desc"] = " ".join(F.strip_html((sec.get(k) or {}).get("text")) for k in
                               ("companyDescription", "jobDescription", "qualifications", "additionalInformation"))
        if d.get("postingUrl"):
            raw["url"] = d["postingUrl"]
    return out


def rss(f, kind="firm"):
    url = f.get("url") or f"https://{f['id']}.teamtailor.com/jobs.rss"
    text = get_text(url)
    out = []
    try:
        root = ET.fromstring(text.encode("utf-8"))
        items = [el for el in root.iter() if _local(el.tag) == "item"]
        for it in items:
            vals, places, country = {}, [], ""
            for el in it.iter():
                name = _local(el.tag)
                if name in ("city", "country", "name") and el.text and el is not it:
                    if name == "country" and not country:
                        country = el.text.strip()
                    if name in ("city", "country"):
                        places.append(el.text.strip())
                elif name in ("title", "link", "pubDate", "description") and name not in vals:
                    vals[name] = el.text or ""
            out.append(_raw(vals.get("title"), ", ".join(dict.fromkeys(places)), vals.get("link"),
                            vals.get("pubDate"), F.strip_html(vals.get("description")), country=country))
    except ET.ParseError:
        for it in re.findall(r"<item>([\s\S]*?)</item>", text):
            def g(t):
                m = re.search(rf"<{t}[^>]*>([\s\S]*?)</{t}>", it)
                return re.sub(r"<!\[CDATA\[|\]\]>", "", m.group(1)) if m else ""
            places = re.findall(r"<tt:(?:city|country)>(.*?)</tt:(?:city|country)>", it)
            out.append(_raw(g("title"), ", ".join(dict.fromkeys(places)), g("link"), g("pubDate"),
                            F.strip_html(g("description"))))
    return out


def pinpoint(f, kind="firm"):
    r = get_json(f"https://{f['id']}.pinpointhq.com/postings.json")
    out = []
    for j in r.get("data") or []:
        loc = j.get("location") or {}
        locname = loc.get("name") if isinstance(loc, dict) else str(loc)
        out.append(_raw(j.get("title"), locname, j.get("url"), "", F.strip_html(j.get("description")),
                        deadline=j.get("deadline_at") or ""))
    return out


def hibob(f, kind="firm"):
    r = get_json(f"https://{f['id']}.careers.hibob.com/api/job-ad", headers={"companyidentifier": f["id"]})
    return [_raw(j.get("title"), ", ".join(x for x in (j.get("site"), j.get("country")) if x),
                 f"https://{f['id']}.careers.hibob.com/jobs/{j.get('id')}", j.get("publishedAt"),
                 F.strip_html(j.get("description")), country=j.get("country") or "")
            for j in r.get("jobAdDetails") or []]


def bamboohr(f, kind="firm"):
    r = get_json(f"https://{f['id']}.bamboohr.com/careers/list")
    out = []
    for j in r.get("result") or []:
        loc = j.get("location") or {}
        place = ", ".join(x for x in (loc.get("city"), loc.get("state"), loc.get("country") if isinstance(loc.get("country"), str) else "") if x)
        raw = _raw(j.get("jobOpeningName"), place or ("Remote" if j.get("isRemote") else ""),
                   f"https://{f['id']}.bamboohr.com/careers/{j.get('id')}", "", country=loc.get("country") or "")
        if _title_ok(raw["title"], kind):
            try:
                d = (get_json(f"https://{f['id']}.bamboohr.com/careers/{j.get('id')}/detail").get("result") or {}).get("jobOpening") or {}
                raw["desc"] = F.strip_html(d.get("description"))
                raw["date"] = d.get("datePosted") or ""
            except Exception:
                pass
        out.append(raw)
    return out


def breezy(f, kind="firm"):
    r = get_json(f"https://{f['id']}.breezy.hr/json")
    out = []
    for j in r if isinstance(r, list) else []:
        loc = j.get("location") or {}
        country = (loc.get("country") or {}).get("name", "") if isinstance(loc.get("country"), dict) else ""
        out.append(_raw(j.get("name"), loc.get("name") or ", ".join(x for x in (loc.get("city"), country) if x),
                        j.get("url"), j.get("published_date"), F.strip_html(j.get("description")), country=country))
    return out


ADAPTERS = {"bamboohr": bamboohr, "breezy": breezy, "greenhouse": greenhouse, "workday": workday, "ashby": ashby, "lever": lever, "workable": workable,
            "personio": personio, "recruitee": recruitee, "smartrecruiters": smartrecruiters, "rss": rss,
            "teamtailor": rss, "pinpoint": pinpoint, "hibob": hibob}


# ---------------------------------------------------------------- region
_REMOTE_EU = re.compile(r"\b(europe|european union|eu|eea|dach|benelux|nordics?|scandinavia|baltics?|cet|cest)\b", re.I)
_SPLIT_LOC = re.compile(r"\s*(?:;|\||\n| / | or | · |\s+-\s+(?=[A-Z][a-z]+,))\s*")


def resolve_region(location: str, hint: str = ""):
    """-> (country, location, reason). reason '' = inside the configured region.

    Multi-location postings are kept if any listed location is allowed; that location is then
    moved to the front so the city (and dedupe key) reflects it."""
    loc = location or ""
    parts = [p for p in _SPLIT_LOC.split(loc) if p and p.strip()] or [loc]
    cands = []
    for p in parts:
        c = guess_country(p)
        if c:
            cands.append((c, p))
    h = canonical_country(hint) if hint else ""
    if h and not any(c == h for c, _ in cands):
        # a structured country field (ATS) fills in when the text names none; explicit text wins otherwise
        cands.append((h, "") if cands else (h, parts[0]))
    allowed = [(c, p) for c, p in cands if is_allowed(c)]
    if allowed:
        c, p = allowed[0]
        if p and len(parts) > 1 and parts[0] != p:
            loc = "; ".join([p] + [x for x in parts if x != p])
        return c, loc, ""
    if cands:
        return cands[0][0], loc, f"outside region ({cands[0][0]})"
    if _REMOTE_EU.search(loc):
        return "", loc, ""  # 'Remote - Europe', 'EU remote', 'DACH': kept, country unknown
    return "", loc, "country unknown"


# ---------------------------------------------------------------- normalise
def _finish(raw, category, level, organization, source, today, dropped: Counter):
    """Region, age, url checks shared by all job kinds. Returns item or None."""
    country, loc, why = resolve_region(raw["location"], raw.get("country", ""))
    d = F.to_date(raw["date"])
    if not why and d and F.days_ago(d, today) > F.MAX_JOB_AGE_DAYS:
        why = f"older than {F.MAX_JOB_AGE_DAYS} days"
    if not why and not re.match(r"^https?://", raw["url"] or ""):
        why = "no url"
    if why:
        dropped[re.sub(r" \(.*\)$", "", why)] += 1
        return None
    if len(loc) > 120:
        loc = loc[:117] + "..."
    return {"type": "job", "category": category, "level": level, "title": raw["title"],
            "organization": organization, "location": loc, "country": country,
            "languages": detect_languages(raw.get("desc") or ""), "date": d,
            "deadline": F.to_date(raw["deadline"]), "url": raw["url"], "source": source}


def normalise(raw, category, organization, source, today, dropped: Counter, aggregator=False):
    """VC/PE firm boards (and eFinancialCareers)."""
    title = raw["title"]
    why = F.job_reject_reason(title, raw["location"], raw["desc"], raw.get("lang", ""))
    if not why and aggregator and not F.efc_relevant(title, raw["desc"], organization):
        why = "not a VC/PE role"
    if why:
        # an FP&A / strategic-finance role at a VC/PE firm is still worth listing
        cat, lvl, why2 = F.finance_reject_reason(title, raw["desc"], raw.get("lang", ""))
        if not why2 and not aggregator:
            return _finish(raw, category, lvl, organization, source, today, dropped)  # sector = the firm's (VC/PE)
        dropped[why] += 1
        return None
    return _finish(raw, category, F.level_of(title), organization, source, today, dropped)


def normalise_finance(raw, organization, source, today, dropped: Counter, stage=""):
    """stage: startup | scale-up | corporate (see app.sectors). Corporate / unknown employers are skipped (v3)."""
    cat, lvl, why = F.finance_reject_reason(raw["title"], raw["desc"], raw.get("lang", ""))
    if not why:
        sector = finance_sector(cat, stage or known_stage(organization))
        if sector == "Other":
            why = "corporate / unknown stage employer"
    if why:
        dropped[why] += 1
        return None
    return _finish(raw, sector, lvl, organization, source, today, dropped)


def _firm_source(f):
    def run():
        today = F.berlin_today()
        raws = ADAPTERS[f["ats"]](f, "firm")
        dropped = Counter()
        items = [x for x in (normalise(r, f["cat"], f["name"], f"{f['name']} careers", today, dropped) for r in raws) if x]
        return {"items": items, "raw": len(raws), "dropped": dict(dropped)}
    return run


def _workable_group(firms, companies=False):
    """All Workable boards as one source: Workable rate-limits (429), so a failing board only warns."""
    def run():
        items, raw_n, dropped, errors = [], 0, Counter(), []
        for f in firms:
            try:
                res = (_company_source(f) if companies else _firm_source(f))()
            except Exception as e:
                errors.append(f"{f['name']}: {str(e)[-40:]}")
                continue
            items += res["items"]
            raw_n += res["raw"]
            dropped.update(res["dropped"])
        if errors and len(errors) == len(firms):
            raise RuntimeError(f"all {len(firms)} Workable boards failed: " + errors[0])
        out = {"items": items, "raw": raw_n, "dropped": dict(dropped)}
        if errors:
            out["warning"] = f"{len(errors)}/{len(firms)} boards failed (e.g. {errors[0]})"
        return out
    return run


def _company_source(c):
    def run():
        today = F.berlin_today()
        raws = ADAPTERS[c["ats"]](c, "finance")
        dropped = Counter()
        items = [x for x in (normalise_finance(r, c["name"], f"{c['name']} careers", today, dropped,
                                                  c.get("stage") or known_stage(c["name"]) or "scale-up") for r in raws) if x]
        return {"items": items, "raw": len(raws), "dropped": dict(dropped)}
    return run


# ---------------------------------------------------------------- Arbeitnow (free public API, no key)
# Terms: free public API, "please do not abuse"; we read a few pages once a day.
ARBEITNOW_PAGES = 5
# Staffing agencies / banks / advisers: their "M&A" or "corporate finance" roles are not in-house.
NON_INHOUSE = re.compile(
    r"\b(bank|banque|sparkasse|volksbank|kpmg|deloitte|pwc|ey|ernst|grant thornton|bdo|mazars|forvis|rsm|baker tilly|"
    r"ebner stolz|rothschild|lazard|alantra|houlihan|jefferies|goldman|morgan stanley|j\.?p\.? ?morgan|"
    r"consult\w*|advisory|beratung\w*|wirtschaftspr\w*|steuerber\w*|rechtsanw\w*|kanzlei)\b", re.I)


def _finance_aggregator_item(raw, org, source, today, dropped):
    if NON_INHOUSE.search(org or "") and F.STRATEGIC_FINANCE.search(raw["title"]):
        dropped["adviser/bank (not in-house)"] += 1
        return None
    return normalise_finance(raw, org, source, today, dropped)


def arbeitnow():
    today = F.berlin_today()
    dropped, items, raw_n = Counter(), [], 0
    for page in range(1, ARBEITNOW_PAGES + 1):
        if page > 1:
            time.sleep(1.0)
        r = get_json(f"https://www.arbeitnow.com/api/job-board-api?page={page}")
        data = r.get("data") or []
        for j in data:
            raw_n += 1
            loc = j.get("location") or ""
            if j.get("remote") and not loc:
                loc = "Remote"
            raw = _raw(j.get("title"), loc, j.get("url"), j.get("created_at"), F.strip_html(j.get("description")))
            if not F.finance_category(raw["title"]):
                dropped["not FP&A / strategic finance"] += 1
                continue
            it = _finance_aggregator_item(raw, F.clean(j.get("company_name")), "Arbeitnow", today, dropped)
            if it:
                items.append(it)
        if not (r.get("links") or {}).get("next") or not data:
            break
    return {"items": items, "raw": raw_n, "dropped": dict(dropped)}


# ---------------------------------------------------------------- Bundesagentur fuer Arbeit Jobsuche
# Public API documented at https://jobsuche.api.bund.dev (the X-API-Key value is the public client id
# published there, not a personal key).
BA_HEADERS = {"X-API-Key": "jobboerse-jobsuche"}
BA_QUERIES = ["FP&A", "Financial Planning Analysis", "Strategic Finance", "Corporate Finance Analyst",
              "Finance Analyst", "Financial Analyst", "Corporate Development", "Finance Associate",
              "Finance Intern", "Business Finance"]
BA_MAX_DETAILS = 60


def bundesagentur():
    today = F.berlin_today()
    dropped, items, raw_n, seen, details = Counter(), [], 0, set(), 0
    errors = []
    for i, q in enumerate(BA_QUERIES):
        if i:
            time.sleep(0.5)
        try:
            r = get_json("https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs?" +
                         urllib.parse.urlencode({"was": q, "size": 100, "page": 1, "angebotsart": 1,
                                                 "veroeffentlichtseit": F.MAX_JOB_AGE_DAYS}), headers=BA_HEADERS)
        except Exception as e:
            errors.append(str(e))
            continue
        for s in r.get("ergebnisliste") or r.get("stellenangebote") or []:
            ref = s.get("referenznummer") or s.get("refnr")
            if not ref or ref in seen:
                continue
            seen.add(ref)
            raw_n += 1
            title = s.get("stellenangebotsTitel") or s.get("titel") or ""
            locs = []
            for l in s.get("stellenlokationen") or [s.get("arbeitsort") or {}]:
                a = l.get("adresse") or l
                ort = re.sub(r",.*$", "", a.get("ort") or "")
                land = (a.get("land") or "").title()
                if ort or land:
                    locs.append(", ".join(x for x in (ort, land) if x))
            raw = _raw(title, "; ".join(dict.fromkeys(locs)),
                       f"https://www.arbeitsagentur.de/jobsuche/jobdetail/{ref}",
                       s.get("datumErsteVeroeffentlichung") or (s.get("veroeffentlichungszeitraum") or {}).get("von")
                       or s.get("aktuelleVeroeffentlichungsdatum"))
            org = F.clean(s.get("firma") or s.get("arbeitgeber"))
            cat, lvl, why = F.finance_reject_reason(title, "x" * 100 + " the and with you our will for of to")
            if why:
                dropped[why] += 1
                continue
            if details >= BA_MAX_DETAILS:
                dropped["detail cap reached"] += 1
                continue
            details += 1
            time.sleep(0.3)
            try:
                d = get_json("https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/jobdetails/" +
                             base64.b64encode(ref.encode()).decode(), headers=BA_HEADERS)
                raw["desc"] = F.strip_html(d.get("stellenangebotsBeschreibung") or d.get("stellenbeschreibung"))
            except Exception:
                dropped["detail failed"] += 1
                continue
            it = _finance_aggregator_item(raw, org, "Bundesagentur für Arbeit", today, dropped)
            if it:
                items.append(it)
    if errors and len(errors) == len(BA_QUERIES):
        raise RuntimeError("all Jobsuche queries failed: " + errors[0])
    out = {"items": items, "raw": raw_n, "dropped": dict(dropped)}
    if errors:
        out["warning"] = f"{len(errors)} queries failed: {errors[0]}"
    return out


# ---------------------------------------------------------------- eFinancialCareers (opt-in)
EFC_QUERIES = [("venture capital analyst", "VC"), ("venture capital associate", "VC"), ("venture capital intern", "VC"),
               ("private equity analyst", "PE"), ("private equity associate", "PE"), ("private equity intern", "PE")]


def efc_enabled() -> bool:
    from .. import config  # noqa: F401  (loads .env into os.environ)
    return os.environ.get("EFC_ENABLED", "0").strip() == "1"


def efc():
    today = F.berlin_today()
    dropped, items, raw_n, errors = Counter(), [], 0, []
    for i, (q, cat) in enumerate(EFC_QUERIES):
        if i:
            time.sleep(1.5)
        try:
            r = get_json("https://job-search-api.efinancialcareers.com/v1/efc/jobs/search?q="
                         f"{urllib.parse.quote(q)}&page=1&pageSize=100&sortBy=date")
        except Exception as e:
            errors.append(str(e))
            continue
        for j in r.get("data") or []:
            raw_n += 1
            lang = j.get("language") or ""
            raw = _raw(j.get("title"), (j.get("jobLocation") or {}).get("displayName"),
                       "https://www.efinancialcareers.com" + (j.get("detailsPageUrl") or ""), j.get("postedDate"),
                       F.strip_html(j.get("description")), lang="en" if lang.upper() == "EN" or not lang else lang)
            t = raw["title"]
            c = "VC" if re.search(r"\b(venture|vc|seed|early[- ]stage|start-?ups?)\b", t, re.I) else \
                "PE" if re.search(r"private equity|buy-?out|\bpe\b", t, re.I) else cat
            it = normalise(raw, c, F.clean(j.get("companyName")), "eFinancialCareers", today, dropped, aggregator=True)
            if it:
                items.append(it)
    if errors and len(errors) == len(EFC_QUERIES):
        raise RuntimeError("all eFinancialCareers queries failed: " + errors[0])
    out = {"items": items, "raw": raw_n, "dropped": dict(dropped)}
    if errors:
        out["warning"] = f"{len(errors)} queries failed: {errors[0]}"
    return out


def sources(picked=None):
    """[(name, callable)] for the picked job sources (app.sourcelist ids; None = all)."""
    from .. import watchlist
    from . import linkedin_mail
    picked = picked or {"firms", "companies", "watchlist", "linkedin-alerts"}
    out = []
    if "firms" in picked:
        out += [(f"jobs/{f['name']}", _firm_source(f)) for f in FIRMS if f["ats"] != "workable"]
        wk = [f for f in FIRMS if f["ats"] == "workable"]
        if wk:
            out.append(("jobs/Workable boards", _workable_group(wk)))
    if "companies" in picked:
        out += [(f"finance/{c['name']}", _company_source(c)) for c in COMPANIES if c["ats"] != "workable"]
        wk = [c for c in COMPANIES if c["ats"] == "workable"]
        if wk:
            out.append(("finance/Workable boards", _workable_group(wk, companies=True)))
    if "watchlist" in picked:
        for e in watchlist.fetcher_entries():
            out.append((f"watchlist/{e['name']}", _firm_source(e) if e["kind"] == "firm" else _company_source(e)))
    if "linkedin-alerts" in picked and linkedin_mail.configured():
        out.append(("jobs/LinkedIn alert emails", linkedin_mail.alerts))
    if "efc" in picked or efc_enabled():
        out.append(("jobs/eFinancialCareers", efc))
    return out
    # v3: Arbeitnow and the Bundesagentur are off: their finance roles are mostly at corporates, and the
    # employer's funding stage is unknown (FP&A sectors are startups / scale-ups only).

