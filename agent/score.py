"""Decide whether a posting fits, and how early to apply to it."""
import re
from urllib.parse import urlsplit
import threading
import time

CA = r"\b(ON|BC|QC|AB|MB|SK|NS|NB|NL|PE|Canada|Toronto|Waterloo|Vancouver|Montr[eé]al|Ottawa|Calgary|Kitchener|Markham|Mississauga|Edmonton)\b"
US_STATES = r",\s*(A[LKZR]|C[AOT]|D[EC]|FL|GA|HI|I[ADLN]|K[SY]|LA|M[ADEINOST]|N[CDEHJMVY]|O[HKR]|PA|RI|S[CD]|T[NX]|UT|V[AT]|W[AIVY])\b|United States|\bUSA?\b|New York|San Francisco|Seattle"
US_NAMES = (r"^(NYC|SF|LA|South SF|Bay Area|Silicon Valley|Alabama|Alaska|Arizona|Arkansas|California|Colorado|"
            r"Connecticut|Delaware|Florida|Georgia|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|"
            r"Maryland|Massachusetts|Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|"
            r"New Jersey|New Mexico|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|"
            r"South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|West Virginia|Wisconsin|"
            r"Wyoming)$")
US_FULL = ",\\s*" + US_NAMES[1:-1].replace("NYC|SF|LA|South SF|Bay Area|Silicon Valley|", "") + r"\b"  # "Albuquerque, New Mexico"
EUROPE = (r"\b(UK|United Kingdom|England|Scotland|Wales|Northern Ireland|London|Edinburgh|Manchester|Bristol|Ireland|"
          r"Dublin|Cork|Galway|Germany|Deutschland|Berlin|Munich|München|Hamburg|Frankfurt|Cologne|Köln|Stuttgart|"
          r"Düsseldorf|Karlsruhe|Netherlands|Amsterdam|Rotterdam|Eindhoven|Utrecht|Delft|The Hague|France|Paris|Lyon|"
          r"Toulouse|Grenoble|Switzerland|Zurich|Zürich|Geneva|Basel|Lausanne|Spain|Madrid|Barcelona|Italy|Milan|"
          r"Rome|Turin|Portugal|Lisbon|Porto|Belgium|Brussels|Leuven|Austria|Vienna|Wien|Sweden|Stockholm|Gothenburg|"
          r"Lund|Denmark|Copenhagen|Norway|Oslo|Finland|Helsinki|Espoo|Poland|Warsaw|Kraków|Krakow|Wrocław|Czechia|"
          r"Czech Republic|Prague|Brno|Romania|Bucharest|Hungary|Budapest|Greece|Athens|Estonia|Tallinn|Luxembourg|"
          r"Europe|EMEA)\b")
# A European country code after a region code ("München, BY, DE", "Paris, IDF, FR").
EU_CODE = r",\s*[A-Z]{1,3},\s*(DE|FR|GB|UK|IE|NL|CH|AT|ES|IT|SE|DK|NO|FI|PL|BE|PT|CZ|RO|HU|GR|LU)\s*(,\s*\d{4,5})?$"
DUTCH = r"Netherlands|Amsterdam|Rotterdam|Eindhoven|Utrecht|Delft|The Hague"  # "NL" there isn't Newfoundland

# Checked before Canada/US, so only names that can't be a US/Canadian place
# (no "Lima" - Lima, OH; "Mexico" but not "New Mexico"; no bare ", IN"/", CO" codes).
REGIONS = [
    ("Hong Kong", r"\bHong Kong\b|\bKowloon\b|\bHK\b|\bHKSAR\b"),
    ("Singapore", r"\bSingapore\b|,\s*SG$|^SG$"),
    ("Gulf", r"\b(UAE|U\.A\.E\.|United Arab Emirates|Dubai|Abu Dhabi|Sharjah|Saudi|KSA|Riyadh|Jeddah|Jedda|Dammam|"
             r"Khobar|Dhahran|Thuwal|NEOM|Makkah|Mecca|Madinah|Medina, Saudi|Qatar|Doha|Bahrain|Manama|Kuwait|"
             r"Oman|Muscat)\b|,\s*(AE|SA|QA|BH|KW|OM)$"),
    ("Latin America", r"(?<!New )\bMexico\b|\bMéxico\b|\bCDMX\b|\b(Guadalajara|Monterrey|Tijuana|Quer[ée]taro|Puebla|"
                      r"Brazil|Brasil|S[ãa]o Paulo|Rio de Janeiro|Campinas|Belo Horizonte|Curitiba|Florian[óo]polis|"
                      r"Porto Alegre|Recife|Argentina|Buenos Aires|Chile|Colombia|Bogot[áa]|Medell[íi]n|Per[úu]|"
                      r"Uruguay|Montevideo|Costa Rica|Heredia|Ecuador|Quito|Guayaquil|Guatemala|Panam[áa]|"
                      r"Dominican Republic|LATAM|Latin America)\b|,\s*(MX|BR|CL|UY|CR)$"),
    ("Asia", r"\b(China|Beijing|Shanghai|Shenzhen|Hangzhou|Guangzhou|Chengdu|Suzhou|Nanjing|Wuhan|Taiwan|Taipei|"
             r"Hsinchu|Taichung|Japan|Tokyo|Osaka|Kyoto|Yokohama|Korea|Seoul|Pangyo|India|Bengaluru|Bangalore|"
             r"Hyderabad|Pune|Chennai|Mumbai|Gurugram|Gurgaon|Noida|New Delhi|Kolkata|Ahmedabad|Malaysia|"
             r"Kuala Lumpur|Penang|Bayan Lepas|Bayan Baru|Cyberjaya|Johor|Philippines|Manila|Makati|Taguig|Cebu|"
             r"Vietnam|Viet Nam|Hanoi|Ho Chi Minh|Da Nang|Thailand|Bangkok|Indonesia|Jakarta|Bandung|Macau|"
             r"Sri Lanka|Colombo|APAC|Asia[- ]Pacific|Asia)\b|,\s*(CN|TW|JP|KR|MY|TH|VN|PH)$"),
]


def countries(locations):
    """Regions a posting is in: Canada, United States, Europe, Hong Kong, Singapore, Asia (the rest),
    Gulf, Latin America, Remote, or Other (anywhere else)."""
    out = set()
    for loc in locations or []:
        loc = (loc or "").strip()
        if not loc:
            continue
        if re.search(r"remote", loc, re.I):
            out.add("Remote")
        region = next((name for name, pat in REGIONS if re.search(pat, loc)), None)
        if region:
            out.add(region)
        elif re.search(EU_CODE, loc):          # "München, BY, DE": DE is Germany here, not Delaware
            out.add("Europe")
        elif re.search(CA, loc) and not re.search(DUTCH, loc):
            out.add("Canada")
        elif re.search(US_STATES, loc) or re.match(US_NAMES, loc, re.I) or re.search(US_FULL, loc):
            out.add("United States")
        elif re.search(EUROPE, loc):
            out.add("Europe")
        elif not re.search(r"remote", loc, re.I):
            out.add("Other")
    return out


def needs_review(job, t):
    """True when a posting is only in a region you collect but approve by hand (review_countries)."""
    cs = countries(job.get("locations"))
    review = set(t.get("review_countries") or [])
    return bool(cs & review) and not (cs & set(t.get("countries", [])))  # "Remote, UK" still needs approval


CITIZEN_ONLY = re.compile(
    r"(u\.?s\.? (citizen|person)s? (only|is required|are required|status (is )?required))|"
    r"(must be (a )?u\.?s\.? (citizen|person))|\bitar\b|active (security )?clearance|green card holders? only", re.I)
# A requirements list item that is only "U.S. Citizen" / "U.S. Citizenship (required)" on its own line.
CITIZEN_LINE = re.compile(
    r"^[ \t]*[-•*·▪]?[ \t]*(u\.?s\.?|united states) citizen(ship)?[ \t]*(\(?required\)?|is required)?[ \t]*[.;]?[ \t]*$",
    re.I | re.M)   # \b: "military" (every EEO statement) holds "itar"
# "We are unable to sponsor ... including STEM-OPT and H-1B", "must be authorized to work in the US without sponsorship"
NO_SPONSOR = re.compile(r"(unable|not able|cannot|can ?not|do(es)? not|won.?t|will not)\s+(to\s+)?(offer|provide|support|sponsor)\w*[^.\n]{0,60}\b(sponsor\w*|visa|h-?1b|opt)\b"
                        r"|\bwithout (the need for )?(current or future )?(visa )?sponsorship\b|\bno (visa )?sponsorship\b|not eligible for (visa )?sponsorship"
                        r"|\b(must|will) not (now or in the future )?require\b[^.\n]{0,60}\bsponsorship|\bj-?1\b[^.\n]{0,40}\bnot eligible"
                        # "must be authorized to work for any employer in the U.S." / "Authorization to work in the U.S. (including CPT and OPT)"
                        r"|authori[sz]ed to work for any employer in the (u\.?s|united states)|authori[sz]ation to work in the (u\.?s\.?|united states) \(including cpt"
                        # Smartsheet: "must be legally authorized to work in the US on an ongoing basis"
                        r"|(authori[sz]ed|eligible) to work in the (u\.?s\.?|united states) on an ongoing basis", re.I)


def _us_needs_sponsorship():
    try:
        from .config import profile
        return bool(((profile().get("work_authorization") or {}).get("united_states") or {}).get("needs_sponsorship"))
    except Exception:
        return False


DEGREE_ONLY = re.compile(r"(currently (enrolled|pursuing)( in)? an? (ph\.?d|master'?s|graduate)( degree)?( program)?)"
                         r"|\b(completed|hold(ing)?|have|possess)( an?)? (master'?s?|ph\.?d|graduate degree)\b"
                         r"|\b(pursuing|working (on|towards?)) an? (master'?s?|ph\.?d)( or (master'?s?|ph\.?d))?( degree)?\b", re.I)
# Master's / PhD-only postings, from their description. "PhD preferred" is not; any mention of a
# bachelor's or undergraduates nearby means undergrads may apply.
_GRAD = r"(ph\.?\s?d\.?|doctora\w*|master'?s|m\.?s\.?|msc|m\.?eng|graduate|post-?graduate)"
GRAD_ONLY = re.compile(
    rf"(pursuing|enrolled in|working (toward|towards)|candidates? for|completing|currently in)\s+(an?\s+|your\s+)?{_GRAD}(\s*(/|or|and)\s*{_GRAD})*\s+(degree|program|programme|student|studies)"
    rf"|\b{_GRAD}(\s*(/|or|and)\s*{_GRAD})*\s+(students?|candidates?)\s+only"
    rf"|\b(current|enrolled|seeking|looking for)\s+{_GRAD}(\s*(/|or|and)\s*{_GRAD})*\s+(level\s+)?students\b"
    rf"|(open|available|limited|restricted)\s+(only\s+)?to\s+(current\s+)?{_GRAD}(\s*(/|or|and)\s*{_GRAD})*\s+(level\s+)?(students|candidates)"
    rf"|\b{_GRAD}(\s*(/|or|and)\s*{_GRAD})*\s+(degree\s+)?(is\s+)?(required|must)"
    rf"|(must|should)\s+be\s+(a\s+|currently\s+)?(enrolled\s+in\s+a\s+)?{_GRAD}(\s*(/|or)\s*{_GRAD})*\s+(student|candidate)",
    re.I)
UNDERGRAD_OK = re.compile(r"bachelor|undergrad|\bb\.?s\.?c?\b|\bb\.?eng|\bba\b|\bbs/ms\b|all (degree )?levels|any level|sophomore|junior|senior year", re.I)


def grad_only(text):
    """'Master's / PhD students only' (or the like) with no word that undergraduates may apply too."""
    for m in GRAD_ONLY.finditer(text or ""):
        if re.fullmatch(r"graduate", m.group(0).split()[-2] if len(m.group(0).split()) > 1 else "", re.I) and re.search(r"(new|recent)\s+graduate", text[max(0, m.start() - 12):m.end()], re.I):
            continue          # "recent graduates" are not graduate students
        if not UNDERGRAD_OK.search(text[max(0, m.start() - 250):m.end() + 250]):
            return m.group(0)
    return None


LANGS = {
    "Mandarin": "Chinese", "Chinese": "Chinese", "Cantonese": "Chinese", "Putonghua": "Chinese", "HSK": "Chinese",
    "Japanese": "Japanese", "JLPT": "Japanese", "Korean": "Korean", "TOPIK": "Korean", "Vietnamese": "Vietnamese",
    "Thai": "Thai", "Bahasa": "Malay/Indonesian", "Indonesian": "Malay/Indonesian", "Malay": "Malay/Indonesian",
    "Tagalog": "Filipino", "Filipino": "Filipino", "Hindi": "Hindi", "Tamil": "Tamil", "Portuguese": "Portuguese",
    "Spanish": "Spanish", "French": "French", "German": "German", "Dutch": "Dutch", "Italian": "Italian",
    "Polish": "Polish", "Czech": "Czech", "Swedish": "Swedish", "Danish": "Danish", "Norwegian": "Norwegian",
    "Finnish": "Finnish", "Hebrew": "Hebrew", "Turkish": "Turkish", "Russian": "Russian", "Arabic": "Arabic",
}
_L = "|".join(LANGS)
NEEDS_LANG = [
    re.compile(rf"(fluen\w*|proficien\w*|native|bilingual|business[- ]level|professional working|excellent|strong|"
               rf"command of|written and (spoken|verbal)|ability to (speak|read|write))[^.\n]{{0,45}}\b({_L})\b", re.I),
    re.compile(rf"\b({_L})\b[^.\n]{{0,30}}(required|is a must|mandatory|is essential|essential|fluency|proficiency|"
               rf"speaker|speaking)", re.I),
    re.compile(r"\b(JLPT|HSK|TOPIK)\b"),
]
OPTIONAL = re.compile(r"prefer|a plus|an advantage|advantageous|nice to have|bonus|desirabl|optional|beneficial|"
                      r"not required|is a bonus|asset", re.I)
STOPWORDS = {
    "German": "und mit für die der wir sie ihre unser eine oder auf von bei zur werden kenntnisse",
    "French": "et avec pour les des nous vous une sur dans votre notre est être stage",
    "Spanish": "y con para los las nosotros una del por tu nuestro somos experiencia conocimientos",
    "Portuguese": "e com para os das nós uma você nosso nossa vaga conhecimento estágio são",
    "Dutch": "en met voor het wij een jij onze zijn ervaring kennis bij",
    "Italian": "e con per il della noi una sono nostro esperienza conoscenza nella",
    "Polish": "i z dla jest się oraz nasz twoje doświadczenie znajomość praca",
}
STOPWORDS = {k: set(v.split()) for k, v in STOPWORDS.items()}
ENGLISH = set("the and with for you our we your are will of to in on is be this that an as at by".split())
SCRIPTS = [("Chinese", r"[一-鿿]"), ("Japanese", r"[぀-ヿ]"), ("Korean", r"[가-힯]"),
           ("Thai", r"[฀-๿]"), ("Arabic", r"[؀-ۿ]")]
_spoken = None
# Internship words that mean the posting itself is written in that language.
FOREIGN_TITLES = [("German", r"\bpraktik(um|ant\w*)\b|\bwerkstudent\w*|abschlussarbeit|\(w/m/[dx]\)|\(m/w/[dx]\)"),
                  ("French", r"\bstagiaire\b|\bstage (de|en)\b|\balternan(ce|t)\b"),
                  ("Portuguese", r"\best[aá]gio\b|\bestagi[aá]ri[oa]\b"),
                  ("Dutch", r"\bstagiair\b|\bafstudeer")]
FOREIGN_TITLE = "|".join(p for _, p in FOREIGN_TITLES)


def spoken_languages():
    """Languages listed in profile.yaml -> spoken_languages, e.g. {"English", "Arabic", "Spanish"}."""
    global _spoken
    if _spoken is None:
        from .config import profile
        _spoken = {re.split(r"[\s(]", s.strip())[0].title() for s in profile().get("spoken_languages") or ["English"]}
        _spoken.add("English")
    return _spoken


def language_blocker(text):
    """A reason if the posting needs a language you don't speak (or is written in one), else None."""
    if not text:
        return None
    spoken = spoken_languages()
    letters = re.findall(r"[^\W\d_]", text)
    if letters:
        for lang, pat in SCRIPTS:
            if lang == "Japanese" and not re.search(pat, text):
                continue
            share = len(re.findall(pat, text)) / len(letters)
            if share > 0.15 and lang not in spoken:
                return f"posting is written in {lang}"
    words = re.findall(r"[a-zà-ÿąćęłńóśźż]+", text.lower())
    if len(words) >= 30:
        english = sum(w in ENGLISH for w in words)
        lang, hits = max(((l, sum(w in s for w in words)) for l, s in STOPWORDS.items()), key=lambda x: x[1])
        if hits >= 8 and hits > 1.5 * english and lang not in spoken:
            return f"posting is written in {lang}"
    for sentence in re.split(r"(?<=[.!?\n])\s+", text):
        if OPTIONAL.search(sentence):
            continue
        for pat in NEEDS_LANG:
            for m in pat.finditer(sentence):
                need = next((LANGS[g] for g in m.groups() if g in LANGS), None) or \
                    next((LANGS[k] for k in LANGS if re.search(rf"\b{k}\b", m.group(0), re.I)), None)
                if need and need not in spoken:
                    return f"requires {need}"
    return None


# "an 8 or 12 month co-op starting January 2027": your term is 4 months, so the posting isn't open to you
_LONG = r"(6|8|12|16|six|eight|twelve|sixteen)"
LONG_TERM = re.compile(rf"\b{_LONG}(\s*(or|/|to|-)\s*{_LONG})?[- ]?(months?|mths?)\b[^.\n]{{0,40}}\b(term|co-?op|intern\w*|placement|work term|starting|start|contract|position|program)"
                       rf"|\b(minimum|at least)( of)? {_LONG}[- ]?(months?|mths?)\b"
                       rf"|\b(term|co-?op|internship|placement|duration)\b[^.\n]{{0,25}}\b{_LONG}(\s*(or|/|to|-)\s*{_LONG})?[- ]?(months?|mths?)\b", re.I)
FOUR_MONTH = re.compile(r"\b(4|four)[- ]?(months?|mths?)\b|\b4\s*(,|or|/)\s*8\b"
                        r"|\b(1|2|3|4|one|two|three|four)\s*(to|-|–|and)\s*(6|8|12|16|six|eight|twelve|sixteen)[- ]?(months?|mths?)\b", re.I)


# "3rd year students and above", "minimum of third year", "4th year or higher": not open to an earlier year
_ORD = {"sophomore": 2, "junior": 3, "senior": 4, "2": 2, "2nd": 2, "second": 2, "3": 3, "3rd": 3, "third": 3, "4": 4, "4th": 4, "fourth": 4, "final": 4}
MIN_YEAR = re.compile(r"\b(2nd|second|3rd|third|4th|fourth|final|sophomore|junior|senior)(?:[- ]year)?\b[^.\n]{0,40}?\b(and (above|up|higher|beyond)|or (above|higher|later|beyond))"
                      r"|\b(minimum|at least|completed)\b[^.\n]{0,25}\b(2nd|second|3rd|third|4th|fourth)[- ]year\b", re.I)


# "must be enrolled at a Quebec university", "students registered in a Québec institution": you study in Ontario
PROVINCE_ONLY = re.compile(r"\b(?:enrolled|studying|registered|a student)\b[^.\n]{0,30}\b(?:at|in)\s+an?\s+(qu[ée]bec|british columbia|alberta|nova scotia|manitoba|saskatchewan)\b[^.\n]{0,15}\b(universit|college|c[ée]gep|institution|school|post-?secondary)", re.I)


# "expected graduation between December 2027 and Summer 2028", "graduating in 2027 or 2028"
GRAD_WINDOW = re.compile(r"graduat\w*[^.\n]{0,60}?\b(20\d\d)\b[^.\n]{0,30}?\b(?:and|to|or|through|-|–)\b[^.\n]{0,20}?\b(20\d\d)\b", re.I)


# "must be available January 2027 - April/May 2027": a Winter term, not May–Aug
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
TERM_RANGE = re.compile(rf"\b{_MON}\s+(20\d\d)\s*(?:-|–|to|through|until)\s*{_MON}(?:\s*/\s*{_MON})?\s+(20\d\d)\b", re.I)
# "Spring Program: January 25 - April 30, 2026": the same with days, the year only at the end (or not at all)
TERM_RANGE_DAYS = re.compile(rf"\b{_MON}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s*(?:20\d\d)?\s*(?:-|–|to|through|until)\s*{_MON}\s+\d{{1,2}}(?:st|nd|rd|th)?\b(?:,?\s*(20\d\d))?", re.I)
START_IN = re.compile(rf"\b(begin|start|commenc)\w*\b[^.\n]{{0,25}}?\b{_MON}\s+(20\d\d)\b", re.I)
SUMMER_START = re.compile(r"\b(may|june|summer)\b\W{0,3}(20\d\d)?\s*(-|–|to|through|start)", re.I)


def _your_grad_year():
    try:
        from .config import profile
        return int(profile()["education"]["graduation_year"])
    except Exception:
        return None


def _your_year():
    """Your year of study from profile.yaml -> education.current_term ("1A" -> 1), or None."""
    try:
        from .config import profile
        m = re.match(r"\s*(\d)", str(profile()["education"].get("current_term") or ""))
        return int(m.group(1)) if m else None
    except Exception:
        return None


# "Must Be Able To Start Right Away" (CARIAD's contract "interns"): you're in school until your term
START_NOW = re.compile(r"(must|need to|required to|should) be (able|available) to start (right away|immediately|asap|now)\b|\bimmediate start (is )?required", re.I)


def page_blockers(text, job_countries, year=None):
    """Cheap eligibility check on the job page itself. Returns a reason or None."""
    if not text:
        return None
    year = year if year is not None else _your_year()
    for m in MIN_YEAR.finditer(text) if year else ():
        word = next((g for g in (m.group(1), m.group(6)) if g), "").lower()
        need = _ORD.get(word)
        if need and need > year and not re.search(r"\b(1st|first)[- ]year|\ball years\b|any year", text, re.I):
            return f"for {word} year students and above (you're in year {year})"
    for m in TERM_RANGE.finditer(text):
        start = m.group(1).lower()[:3]
        if start in ("jan", "feb", "mar", "sep", "oct", "nov", "dec") and not SUMMER_START.search(text):
            return f"the term is {m.group(0)} (yours is May–Aug 2027)"
    for m in TERM_RANGE_DAYS.finditer(text):
        if m.group(1).lower()[:3] in ("jan", "feb", "mar", "sep", "oct", "nov", "dec") and not SUMMER_START.search(text):
            return f"the term is {m.group(0)} (yours is May–Aug 2027)"
    grad = _your_grad_year()
    for m in GRAD_WINDOW.finditer(text) if grad else ():
        lo, hi = sorted((int(m.group(1)), int(m.group(2))))
        if hi - lo <= 3 and not lo <= grad <= hi:
            return f"for students graduating {lo}–{hi} (you graduate {grad})"
    lang = language_blocker(text)
    if lang:
        return lang
    m = PROVINCE_ONLY.search(text)
    if m:
        return f"only for students at a {m.group(1).title()} school"
    if "United States" in job_countries and (CITIZEN_ONLY.search(text) or CITIZEN_LINE.search(text)):
        return "requires US citizenship / US-person status"
    if set(job_countries) == {"United States"} and NO_SPONSOR.search(text) and _us_needs_sponsorship():
        return "US job with no visa sponsorship (your profile needs it for the US)"
    m = DEGREE_ONLY.search(text)
    if (m and not re.search(r"bachelor|undergrad", text[max(0, m.start() - 200):m.end() + 200], re.I)) or grad_only(text):
        return "Master's / PhD students only"
    if LONG_TERM.search(text) and not FOUR_MONTH.search(text):
        return "6+ month work term only (yours is 4 months)"
    if START_NOW.search(text) and not SUMMER_START.search(text):
        return "must start right away (yours is May–Aug 2027)"
    for m in START_IN.finditer(text):           # "This role will begin in January 2027" (Later)
        if m.group(2).lower()[:3] in ("jan", "feb", "mar", "sep", "oct", "nov", "dec") and not SUMMER_START.search(text):
            when = re.search(r"[A-Za-z]+\.?\s+20\d\d$", m.group(0)).group(0)
            return f"the term starts {when} (yours is May–Aug 2027)"
    return None


# The four systems Blended applies on are known by their own hosts only. A company's own careers site
# that embeds one of them (stripe.com/jobs?gh_jid=..., careers.withwaymo.com) is "other": Blended
# doesn't take pages it doesn't know. scrape.resolve_greenhouse() moves those to Greenhouse's own form.
ATS_HOSTS = (("greenhouse", r"(^|\.)greenhouse\.io$"), ("lever", r"(^|\.)lever\.co$"), ("ashby", r"(^|\.)ashbyhq\.com$"),
             ("workday", r"\.(myworkdayjobs|myworkdaysite)\.com$"))


def ats_of(url):
    u = (url or "").lower()
    host = (urlsplit(u if "://" in u else "https://" + u).hostname or "")
    for name, rx in ATS_HOSTS:
        if re.search(rx, host):
            return name
    for key, name in (("icims", "icims"),
                      ("smartrecruiters", "smartrecruiters"), ("workable", "workable"),
                      ("recruitee", "recruitee"), ("personio", "personio"), ("oraclecloud", "oracle"),
                      ("eightfold", "eightfold"), ("taleo", "taleo"), ("successfactors", "successfactors"),
                      ("paylocity", "paylocity"), ("jobvite", "jobvite"), ("rippling", "rippling")):
        if key in host:
            return name
    return "other"


# ---------------------------------------------------------------- J-1 hosts (config/j1_hosts.yaml)
LEGAL = re.compile(r"(\s+(inc|incorporated|llc|l l c|lp|l p|llp|ltd|limited|corp|corporation|co|company|plc|gmbh))+$")
# a posting that says it takes J-1 interns ("J-1 sponsorship available", "we sponsor J-1 visas")
J1_YES = re.compile(r"\bj-?1\b(?![^.\n]{0,60}\b(not|n.t|ineligible|unable|cannot)\b)[^.\n]{0,60}\b(sponsor\w*|support\w*|eligible|welcome|accept\w*|available)\b"
                    r"|\b(sponsor|support|accept)\w*\s+(the\s+)?j-?1\b", re.I)
_j1 = {"at": 0, "exact": set(), "prefix": (), "not": set()}


def _cname(s):
    s = re.sub(r"[^a-z0-9]+", " ", (s or "").lower().replace("&", " ")).strip()
    return LEGAL.sub("", s).strip()


def _j1_hosts():
    from .config import ROOT
    p = ROOT / "config" / "j1_hosts.yaml"
    try:
        m = p.stat().st_mtime
    except OSError:
        return _j1
    if m != _j1["at"]:
        import yaml
        doc = yaml.safe_load(p.read_text()) or {}
        names = [n for n in (_cname(str(x)) for x in doc.get("hosts") or []) if n]
        _j1.update(at=m, exact=set(names), prefix=tuple(n + " " for n in names if " " in n or len(n) >= 8),
                   **{"not": {_cname(str(x)) for x in doc.get("not_hosts") or []}})
    return _j1


def j1_host(job):
    """Does this employer take interns on a J-1: on the list, or its posting says so."""
    h, name = _j1_hosts(), _cname(job.get("company"))
    if name and name not in h["not"] and (name in h["exact"] or name.startswith(h["prefix"])):
        return "on the J-1 list"
    if J1_YES.search(job.get("jd") or ""):
        return "posting takes J-1s"
    return ""


def evaluate(job, t):
    """Return (keep, score, reasons)."""
    reasons = []
    title = job.get("title", "")
    terms = job.get("terms") or []
    age_days = (time.time() - (job.get("posted") or time.time())) / 86400

    if job.get("deadline") and job["deadline"] < time.time():
        return False, 0, ["application deadline passed"]
    wanted = set(t.get("terms", []))
    if terms and not any(x in wanted for x in terms):
        if not (terms == ["N/A"] and age_days <= t.get("untermed_max_age_days", 21)):
            return False, 0, [f"term {terms}"]
    # WaterlooWorks (and Canadian employers) call May–Aug "Spring"; in the US, "Spring 2027" is Jan–May
    us_spring = [x for x in terms if re.match(r"spring", x, re.I) and not any(re.match(r"summer", y, re.I) for y in terms)]
    if us_spring and job.get("source") != "waterlooworks" and set(countries(job.get("locations") or [])) == {"United States"}:
        return False, 0, [f"US {us_spring[0]} is a Jan–May term"]
    spelled = re.sub(r"\b(\d+)[- ]?(mths?|mos?)\b", r"\1-month", title, flags=re.I)     # "8 mth Coop" is an 8-month one
    for pat in t.get("title_exclude", []):
        if re.search(pat, title, re.I) or re.search(pat, spelled, re.I):
            return False, 0, [f"title matches /{pat}/"]
    if (job.get("company") or "").strip().lower() in {str(x).strip().lower() for x in t.get("blocked_companies") or []}:
        return False, 0, ["company blocked by you"]
    for pat in t.get("exclude_companies", []):
        if re.search(pat, job.get("company", ""), re.I):
            return False, 0, ["company excluded"]
    if job.get("sponsorship") in t.get("exclude_sponsorship", []):
        return False, 0, [job["sponsorship"]]
    if re.search(FOREIGN_TITLE, title, re.I):
        lang = next((l for l, pat in FOREIGN_TITLES if re.search(pat, title, re.I)), "another language")
        if lang not in spoken_languages():
            return False, 0, [f"posting is in {lang}"]
    lang = language_blocker(f"{title}\n{job.get('jd') or ''}")
    if lang:
        return False, 0, [lang]
    if grad_only(job.get("jd") or ""):
        return False, 0, ["Master's / PhD students only"]
    cs = countries(job.get("locations"))
    allowed = set(t.get("countries", [])) | set(t.get("review_countries") or []) | {"Remote"}
    if cs and not (cs & allowed):
        return False, 0, [f"location {job.get('locations')}"]

    weight = t.get("categories", {}).get(job.get("category"), 0.5)
    if weight <= 0:
        return False, 0, [f"category {job.get('category')}"]

    score = 10 * weight
    # Title only: the category name ("AI/ML/Data") would hand every job in it the AI, ML and data boosts.
    hay = title
    for pat, pts in (t.get("boost_keywords") or {}).items():
        if re.search(pat, hay, re.I):
            score += pts
            reasons.append(f"+{pts} {pat.split('|')[0]}")
    # Recency: early applicants win, so a posting's boost halves every week (by default +10 today,
    # +5 at a week, +2.5 at two weeks, close to 0 after a month).
    rec = t.get("recency") or {}
    pts = round(rec.get("boost", 10) * 0.5 ** (max(age_days, 0) / rec.get("half_life_days", 7)), 1)
    if pts >= 0.1:
        score += pts
        reasons.append(f"+{pts} posted {int(age_days)}d ago" if age_days >= 1 else f"+{pts} posted today")
    if "Canada" in cs:
        pts = t.get("canada_boost", 1)  # no visa step, and US forms make you answer "needs sponsorship"
        score += pts
        reasons.append(f"+{pts} Canada")
    if ats_of(job.get("url")) in t.get("auto_submit_ats", []):
        score += 1
    if job.get("source") == "waterlooworks":       # posted for Waterloo co-op students: far better odds than a public list
        pts = t.get("waterlooworks_boost", 8)
        score += pts
        reasons.append(f"+{pts} WaterlooWorks")
        if job.get("level") and "junior" not in job["level"].lower():
            score -= 4                              # you're in first year; it asks for upper years
            reasons.append(f"-4 asks for {job['level']}")
    if job.get("deadline"):
        days = (job["deadline"] - time.time()) / 86400
        pts = 6 if days <= 3 else 3 if days <= 7 else 0
        if pts:
            score += pts
            reasons.append(f"+{pts} due in {max(0, int(days))}d")
    # A US job at an employer that takes J-1 interns (your way to work in the US) counts double
    if "United States" in cs and "Canada" not in cs and score > 0:
        why = j1_host(job)
        if why:
            mult = float(t.get("j1_multiplier", 2))
            reasons.append(f"x{mult:g} J-1 host ({why})")
            score *= mult
    return True, round(score, 2), reasons


def rescore_all(t=None):
    """Re-rank queued/new jobs. Run after editing targets.yaml, and regularly, since the
    recency boost shrinks as postings age. Returns (kept, filtered)."""
    from . import db
    t = t or _targets()
    kept = dropped = 0
    with db.conn() as c:
        rows = [db.row(r) for r in c.execute(   # jobs you added stay as you added them
            "SELECT * FROM jobs WHERE status IN ('queued','new') AND COALESCE(source,'')<>'manual'")]
    keep_rows, drop_rows, ats_rows = [], [], []
    for job in rows:                      # score outside any write lock: this loop is slow
        if job.get("ats") not in ("waterlooworks", "email") and job.get("url") and ats_of(job["url"]) != job.get("ats"):
            ats_rows.append((ats_of(job["url"]), job["id"]))     # how hiring systems are told apart changed since it was saved
        keep, score, why = evaluate(job, t)
        if keep:
            keep_rows.append((score, ", ".join(why), job["id"]))
        else:
            drop_rows.append((", ".join(why), job["id"]))
    kept, dropped = len(keep_rows), len(drop_rows)
    with db.conn() as c:                  # then one short write
        # only jobs you added go before the rest: a retried Stuck job is ranked by its score like any other
        c.executemany("UPDATE jobs SET score=?, reasons=?, priority=0 WHERE id=?", keep_rows)
        c.executemany("UPDATE jobs SET status='filtered', reasons=? WHERE id=?", drop_rows)
        c.executemany("UPDATE jobs SET ats=? WHERE id=?", ats_rows)
    trimmed = trim_queue(t)
    return kept - trimmed, dropped + trimmed


def trim_queue(t=None):
    """Keep only the best `queue_size` jobs (targets.yaml, default 1500) in the queue, in the same order every
    table and the agent use: jobs you added or that are nearly done first, then current score, then newest.
    The rest are dropped for good (their posting text isn't kept), and the scraper doesn't bring them back."""
    from . import db
    t = t or _targets()
    keep = int(t.get("queue_size") or 0)
    if keep <= 0:
        return 0
    with db.conn() as c:
        rows = c.execute("SELECT id, COALESCE(priority,0) p, COALESCE(score,0) s, COALESCE(posted,0) d FROM jobs "
                         "WHERE status IN ('queued','new')").fetchall()
    ranked = sorted(rows, key=lambda r: (r["p"], r["s"], r["d"], r["id"]), reverse=True)
    out = [(f"outside the top {keep} (score {round(r['s'], 1)})", r["id"]) for r in ranked[keep:] if not r["p"]]
    if out:
        with db.conn() as c:
            c.executemany("UPDATE jobs SET status='filtered', reasons=?, jd=NULL WHERE id=?", out)
    return len(out)


_RERANKED = {"at": 0.0}
_RERANK_LOCK = threading.Lock()


def rerank(max_age=60, t=None):
    """Score every queued job again (the recency boost changes by the hour) and trim the queue, unless that
    was done in the last `max_age` seconds. Called whenever the queue is read: the agent picking its next
    job, the dashboard, the Support list."""
    if time.time() - _RERANKED["at"] < max_age or not _RERANK_LOCK.acquire(blocking=False):
        return False
    try:
        rescore_all(t)
        _RERANKED["at"] = time.time()
        return True
    finally:
        _RERANK_LOCK.release()


def _targets():
    from .config import targets
    return targets()
