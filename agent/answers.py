"""Turn the fields on an application form into a fill plan.

Order of trust: profile rules -> your fixed answers -> answers you gave before -> the model.
The model may only use your profile and résumé. Factual questions it can't answer from them
come back as "ask", and required ones land in the dashboard's "Needs you" list.
"""
import json
import calendar
import re

import yaml

from . import db, history, learn, llm
from .config import MODEL_SMART, ROOT, claude_settings, profile, resume_variant
from .score import countries

# A phone country-code box: "Country Code", "Country / Territory Phone Code" (Workday), "Dialing code"...
PHONE_CC = r"country(\s*/\s*(territory|region))? (phone )?code|phone (country )?code|phone country|dial(ling)? code"
DECLINE = re.compile(r"decline|not (wish|want) to|prefer not|don.?t wish|choose not|rather not|not to (answer|disclose|self)|no answer|not (declared|disclosed|specified)|undeclared", re.I)


# ---------------------------------------------------------------- option matching
def _n(s):
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9+#' ]", " ", str(s).lower())).strip()


FILLER = {"of", "the", "and", "a", "an", "in", "at", "for", "to", "on", "or", "university", "college", "school", "institute", "inc", "i", "am", "my"}


def choose(value, options):
    """Pick the option that means `value`. Returns the exact option text or None."""
    if not options:
        return value
    v = _n(value) if value is not None else ""
    if not v:                       # blank matches nothing (it used to match the first option)
        return None
    opts = [o for o in options if _n(o) and not re.match(r"^(select|choose|please select|--)", _n(o))]
    # A year in the answer must be in the option too: "Spring 2030" is never "Spring 2028".
    years = set(re.findall(r"\b(?:19|20)\d\d\b", v))
    if years:
        opts = [o for o in opts if years <= set(re.findall(r"\b(?:19|20)\d\d\b", _n(o))) or not re.search(r"\b(?:19|20)\d\d\b", _n(o)) and len(v.split()) > 2]
    if v == "decline":
        return next((o for o in opts if DECLINE.search(o)), None)
    for o in opts:
        if _n(o) == v:
            return o
    if v in ("yes", "no"):
        words = {"yes": ("yes", "oui", "sí", "si"), "no": ("no", "non")}[v]        # a French (or Spanish) form says Oui / Non
        return next((o for o in opts if _n(o).split(" ")[0].rstrip(",") in words), None) or \
            (next((o for o in opts if re.match(r"(never|none|not (applicable|currently)|n a$|i (do not|don.?t) (have|hold)|i have (not|never))", _n(o))), None) if v == "no" else None)
    for o in opts:
        if _n(o).startswith(v) or (len(_n(o)) > 3 and _n(o) in v) or (len(v) > 3 and v in _n(o)):
            return o
    # word overlap: only words that say something, covering most of them ("University of Waterloo"
    # is not "Academy of Art University")
    vw = set(v.split()) - FILLER
    if not vw:
        return None
    best = max(opts, key=lambda o: len(vw & set(_n(o).split())), default=None)
    if best and len(vw & set(_n(best).split())) / len(vw) >= 0.6:
        return best
    return None


def yn(b):
    return "Yes" if b else "No"


# ---------------------------------------------------------------- rule table
def job_country(job, label):
    l = label.lower()
    if re.search(r"united states|\bu\.?s\.?a?\b|america", l):
        return "united_states"
    if "canada" in l:
        return "canada"
    cs = countries(job.get("locations") or [])
    if "Canada" in cs:
        return "canada"
    if "United States" in cs:
        return "united_states"
    if cs - {"Remote"}:  # Europe or anywhere else: use the profile's "other" answers
        return "other"
    return "canada" if "Remote" in cs else "united_states"


def rules(p):
    """(regex on label, function(field, job) -> value). First match wins; None means 'not mine'."""
    e, c, loc, wt, pref, wa = p["education"], p["contact"], p["location"], p["work_terms"], p["preferences"], p["work_authorization"]
    grad = f"{e['graduation_month']} {e['graduation_year']}"

    def auth(f, job):
        a = wa.get(job_country(job, f["label"]), wa["other"])
        return yn(a["authorized"])

    def sponsor(f, job):
        a = wa.get(job_country(job, f["label"]), wa["other"])
        if f["type"] in ("text", "textarea") and not re.search(r"\b(will|do|would)\b.*\?", f["label"], re.I):
            where = job_country(job, f["label"])
            if where == "united_states":
                return wa["united_states"]["explanation"]
            if where == "other":
                return "Canadian citizen; I would need a work permit or visa for this country."
            return "Canadian citizen; no sponsorship needed in Canada."
        return yn(a["needs_sponsorship"])

    def education_status(f, job):
        opts = f.get("options") or []
        if not opts:
            return f"Currently pursuing a {e['degree']}" if e.get("currently_enrolled") else None
        if e.get("currently_enrolled"):
            for want in (r"pursuing.{0,12}bachelor", r"bachelor", r"undergrad", r"(currently )?(enrolled|student|pursuing)"):
                hit = next((o for o in opts if re.search(want, o, re.I) and not re.search(r"not (currently )?enrolled|graduated|completed", o, re.I)), None)
                if hit:
                    return hit
        return None

    def grad_window(label):
        """'graduate between May 2026 and December 2029?' / 'by June 2030' -> does your graduation fall in it?"""
        mons = "jan feb mar apr may jun jul aug sep oct nov dec".split()
        dates = [(int(y), (mons.index(m[:3].lower()) + 1) if m else (12 if k else 1))
                 for k, (m, y) in enumerate(re.findall(r"\b(?:(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?,?\s+)?((?:19|20)\d\d)\b", label, re.I))]
        mine = (int(e["graduation_year"]), mons.index(str(e["graduation_month"])[:3].lower()) + 1)
        if len(dates) >= 2 and re.search(r"between|from .{0,20} (to|through|until)|-", label, re.I):
            return dates[0] <= mine <= dates[1]
        if len(dates) == 1 and re.search(r"\b(by|before|no later than)\b", label, re.I):
            return mine <= (dates[0][0], dates[0][1] if re.search(r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)", label, re.I) else 12)
        if len(dates) == 1 and re.search(r"\b(after|no earlier than)\b", label, re.I):
            return mine >= dates[0]
        return None

    def grad_value(f, job):
        opts = f.get("options") or []
        if (not opts or (choose("yes", opts) and choose("no", opts))) and re.search(r"\b(are|will|do) you\b", f["label"], re.I):
            inside = grad_window(f["label"])            # a yes/no question about a window of dates
            if inside is not None:
                return choose(yn(inside), opts) if opts else yn(inside)
        if f["type"] == "date":
            return f"{e['graduation_year']}-04-30"
        if re.search(r"high school", f["label"], re.I):
            return None                                   # not in the profile: ask
        # one box of a split date (Workday's Month / Day / Year spin boxes): just that part, as digits
        part = re.search(r"date(?:Section)?(Month|Day|Year)\b", f.get("hint") or "", re.I) \
            or re.search(r"\b(Month|Day|Year)$", f["label"].strip(), re.I)
        if part and f["type"] == "text" and not f.get("options"):
            mons = "jan feb mar apr may jun jul aug sep oct nov dec".split()
            m = mons.index(str(e["graduation_month"])[:3].lower()) + 1
            y = int(e["graduation_year"])
            return {"month": f"{m:02d}", "day": f"{calendar.monthrange(y, m)[1]:02d}", "year": str(y)}[part.group(1).lower()]
        opts = f.get("options")
        if opts:   # "April 2030", then US-style "Spring 2030", then a range or bare year containing it
            y = str(e["graduation_year"])
            return (choose(grad, opts) or choose(f"Spring {y}", opts) or choose(f"May {y}", opts)
                    or next((o for o in opts if y in o and not re.search(r"before|already", o, re.I)), None))
        if re.search(r"\byear\b", f["label"], re.I) and not re.search(r"month|date", f["label"], re.I):
            return str(e["graduation_year"])
        if re.search(r"\bmonth\b", f["label"], re.I) and not re.search(r"year", f["label"], re.I):
            return e["graduation_month"]
        return grad

    def local_or_relocate(f, job):
        """'Are you local to NYC / able to commute?' -> the 'willing to relocate' option when there is one."""
        opts = f.get("options") or []
        if pref["willing_to_relocate"]:
            v = next((o for o in opts if re.search(r"relocat", o, re.I) and not re.search(r"\bnot\b|unable|no,? not", o, re.I)), None)
            if v:
                return v
        return None                                       # plain yes/no about living there: ask

    def education_level(f, job):
        opts = f.get("options")
        # "the level of education you have COMPLETED": still studying, so high school
        if e.get("currently_enrolled") and re.search(r"\b(completed|attained|obtained|achieved|earned|finished)\b", f["label"], re.I) \
                and not re.search(r"pursu|currently|working (on|toward)|enrolled", f["label"], re.I):
            if not opts:
                return "High school diploma"
            return choose("high school", opts) or choose("secondary", opts) or next((o for o in opts if re.search(r"high ?school|secondary", o, re.I)), None)
        if not opts:
            return e["degree"]
        for guess in ("bachelor", "undergraduate", "bs currently pursuing", "currently pursuing", "ba currently pursuing", "college"):
            v = choose(guess, opts)
            if v:
                return v
        return None

    def citizenship(f, job):
        opts = f.get("options")
        # "I am one of the following: (a) a citizen of the United States; (b) a lawful permanent resident ..." (export control)
        if (not opts or (choose("yes", opts) and choose("no", opts))) and re.search(r"united states|\bu\.?s\.?a?\b|america", f["label"], re.I) \
                and re.search(r"\b(are|am|is) (you|i)\b|i am one of", f["label"], re.I):
            return choose("no", opts) if opts else "No"
        if not opts:
            return p["work_authorization"]["citizenship"]
        return choose("canad", opts) or next((o for o in opts if re.search(
            r"neither|none of|foreign|non-?u\.?s|not a u\.?s|other", o, re.I)), None)

    def veteran(f, job):
        """'not a protected veteran' in the profile means not a veteran at all (no military service):
        never the option 'Identify as a veteran, just not a protected veteran'."""
        v = p["eeo"]["veteran"]
        opts = f.get("options") or []
        if opts and re.search(r"\bnot\b", v, re.I):
            plain = [o for o in opts if re.search(r"\b(not|n.t) a veteran|\bno(t)? (military|veteran)|^no$", o, re.I)]
            if plain:
                return plain[0]
            return next((o for o in opts if re.search(r"not a protected veteran", o, re.I) and not re.search(r"identify as a veteran|\bam a veteran", o, re.I)), None)
        return v

    def salary(f, job):
        """Your hourly figure (profile: preferences.salary_hourly): as is for an hourly rate, x 2080 for a
        yearly salary or a bracket of yearly figures; the phrase when the form takes words and no number."""
        hourly = pref.get("salary_hourly")
        opts = [o for o in (f.get("options") or []) if re.search(r"\d", o)]
        label = f["label"]
        if not hourly:
            return pref["salary_expectation"] if f["type"] in ("text", "textarea") else None
        yearly = round(float(hourly) * 2080)
        if opts:
            def nums(o):
                return [float(x.replace(",", "")) * (1000 if k.lower() == "k" else 1) for x, k in re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*(k?)", o, re.I)]
            want = hourly if max(max(nums(o) or [0]) for o in opts) < 500 else yearly
            for o in opts:
                n = nums(o)
                if not n:
                    continue
                if re.search(r"under|less than|below|up to", o, re.I) and want < n[0]:
                    return o
                if re.search(r"more than|over|above|\+", o, re.I) and want >= n[0]:
                    return o
                if len(n) >= 2 and n[0] <= want <= n[1]:
                    return o
            return None
        if f["type"] not in ("text", "textarea"):
            return None
        if re.search(r"incentive|bonus|equity|commission", label, re.I):
            return pref["salary_expectation"] if f["type"] == "textarea" else None
        if re.search(r"annual|yearly|per year|a year|base salary", label, re.I) and not re.search(r"hour", label, re.I):
            return str(yearly)
        if re.search(r"hour|rate|wage", label, re.I) or f["type"] == "text":
            return str(int(hourly)) if float(hourly).is_integer() else str(hourly)
        return f"${hourly} {pref.get('salary_currency', '')}/hour (about ${yearly:,} a year)".replace("  ", " ")

    def today_part(f):
        import datetime
        d = datetime.date.today()
        part = re.search(r"(month|day|year)$", f["label"].strip(), re.I)
        if part:
            return {"month": f"{d.month:02d}", "day": f"{d.day:02d}", "year": str(d.year)}[part.group(1).lower()]
        return d.isoformat() if f["type"] == "date" else d.strftime("%m/%d/%Y")

    def year_of_study(f, job):
        return choose("1st year", f.get("options")) or choose("first year", f.get("options")) or choose("freshman", f.get("options")) or "1st year (1A)"

    def hear(f, job):
        # Postings come from online lists and job boards, not the company's own site
        for guess in (pref["how_did_you_hear"], "job board", "online", "internet", "other"):
            v = choose(guess, f.get("options"))
            if v:
                return v
        return pref["how_did_you_hear"]

    def ack(f, job):
        if not p["consent"]["acknowledge_accuracy_and_privacy"]:
            return None
        opts = f.get("options") or []
        if re.search(r"california", f["label"], re.I):
            return choose("not a california resident", opts) or None
        # single-option boxes: "I agree", "I have read and acknowledge...", "Accept"
        return next((o for o in opts if re.search(r"^(yes|i agree|agree|accept|i accept|i have read|i acknowledge|acknowledge|i understand|i certify|confirm)", o.strip(), re.I)
                     and not re.search(r"\bnot\b|do not|don.t", o, re.I)), None) or "Yes"

    def current_employer(f):
        """Most recent employer: the job that ended last (Mathnasium, Aug 2026, not the first one listed). One with
        no end is a student design team, not an employer. Current employer: as a full-time student, none."""
        jobs = p.get("experience") or []
        if re.search(r"most recent|previous|last", f["label"], re.I) or not re.search(r"current|present", f["label"], re.I):
            ended = [x for x in jobs if x.get("end")]
            return max(ended, key=lambda x: str(x["end"])).get("company") if ended else (jobs[0].get("company") if jobs else None)
        return "None (full-time student)" if f["type"] in ("text", "textarea") else None

    def file_field(f, job):
        return "__RESUME__"

    def no_gpa(f):
        """No university GPA yet: the list's "N/A" option, or that said in words (what you've answered before)."""
        opts = f.get("options") or []
        if opts:
            return next((o for o in opts if re.match(r"^(n ?a|not applicable|none|no gpa|i (do not|don.?t) have)", _n(o))), None)
        return "N/A - first-year student, no university GPA yet" if f["type"] in ("text", "textarea") else None

    def gpa(f):
        """Your GPA (profile education.gpa, on education.gpa_scale): as written, or the list's range that
        holds it; "minimum of a 3.0 GPA?" -> Yes / No; a Master's / PhD GPA you don't have -> N/A."""
        label, opts = f["label"], f.get("options") or []
        if re.search(r"master|doctor|ph\.? ?d|\bmba\b|graduate (school )?gpa", label, re.I) and not re.search(r"undergrad|bachelor", label, re.I):
            return no_gpa(f)
        g = str(e.get("gpa") or "").strip()
        if not g:
            return no_gpa(f)
        scale = str(e.get("gpa_scale") or "4.0")
        if re.search(r"(gpa|grade point).{0,25}\bscale\b|\bscale\b.{0,25}(gpa|grade point)", label, re.I) and not re.search(r"\b(on|to|out of) a \d", label, re.I):
            return choose(scale, opts) if opts else scale          # "What scale is your GPA on?"
        v = float(g)
        need = re.search(r"(minimum|at least|min\.?|above|over|greater than|higher than|exceed)\D{0,25}([0-4]\.\d{1,2})|([0-4]\.\d{1,2})\D{0,12}(or (higher|above|better|greater)|\+|minimum)", label, re.I)
        if need and (not opts or choose("yes", opts)):
            return choose(yn(v >= float(need.group(2) or need.group(3))), opts) if opts else yn(v >= float(need.group(2) or need.group(3)))
        if not opts:
            return g
        def nums(o):
            return [float(x) for x in re.findall(r"\d+(?:\.\d+)?", o) if float(x) <= 4.0]
        for o in opts:                     # "3.5 - 4.0", "3.5 to 4.0 (90 to 100%; A)"
            n = nums(o)
            if len(n) >= 2 and min(n[:2]) <= v <= max(n[:2]):
                return o
        floors = [(nums(o)[0], o) for o in opts if len(nums(o)) == 1 and re.search(r"\+|above|higher|greater|over|or more", o, re.I) and v >= nums(o)[0]]
        if floors:                         # "3.5+", "Above 3.5", "3.5 and higher": the highest one that holds it
            return max(floors)[1]
        return next((o for o in opts if nums(o) == [v]), None)    # "3.9"

    # profile.yaml -> experience_policy: resume_only. You've worked nowhere and done nothing that isn't on
    # your résumé, so "Have you worked for X?", "published a paper?", "other employers during the term?" are No.
    only = p.get("experience_policy") == "resume_only"
    mine = [_n(x.get("company")) for x in p.get("experience") or [] if x.get("company")]

    def none_of_it(f, job):
        if not only or any(m and m in _n(f["label"]) for m in mine):     # asks about a place you did work: not this rule's
            return None
        opts = f.get("options") or []
        return (choose("no", opts) or choose("none", opts)) if opts else "No"

    L = lambda s: re.compile(s, re.I)
    return [
        (L(r"cover letter"), lambda f, j: "__COVER__"),
        (L(r"\b(resume|résumé|cv)\b") , lambda f, j: "__RESUME__" if f["type"] == "file" else ("__RESUME_TEXT__" if f["type"] == "textarea" else None)),
        (L(r"(sms|text message|whatsapp|marketing|newsletter|talent (community|network)|job alerts|future (job )?opportunit)"),
         lambda f, j: yn(p["consent"]["marketing_or_sms_opt_in"])),
        # "Have you previously been employed with Intermountain Health?", "...know if you have worked for Tencent"
        (L(r"^(?=.*\b(have|had|did|are|were|if) you\b)(?!^\W*if (yes|so)\b).*(\b(employed|been an? (employee|intern|contractor|co-?op))\b.{0,12}\b(for|at|by|with)\b"
           r"|\b(worked|interned)\b.{0,6}\b(for|at|by)\b(?! (least|most)\b))"), none_of_it),
        # "Please list all the relevant professional Licenses / Certifications you possess": none beyond the résumé
        (L(r"^(please )?(list|enter|provide|specify)\b.{0,40}\b(licen[cs]es?|certifications?)\b"),
         lambda f, j: "None" if only and f["type"] in ("text", "textarea") else None),
        # "Have you submitted a research paper about ML to a conference?", "Are you currently conducting research related to...?"
        (L(r"\b(submitted|published|authored|co-?authored)\b.{0,40}\b(paper|publication|journal|conference|article)s?\b"
           r"|\b(currently|presently) (conducting|doing|engaged in|involved in) research\b"), none_of_it),
        # "Are you bound by any contract that could restrict your ability to carry out the job?" (no employer, so no contract)
        (L(r"\bbound by (any|a|an)\b.{0,30}\b(contract|agreement|obligation)"), none_of_it),
        # "Do you plan to continue working for other employers during your contract?"
        (L(r"\b(work|working|employ\w*) (for|with) (any )?other (employers?|compan\w*)|\bother (employment|jobs?|work) (during|while)|\boutside employment\b"), none_of_it),
        (L(r"privacy|certify|acknowledge|attest|i agree|do you agree|\bterms (of|and|&)|consent|accurate and complete|true and (correct|complete)|code of conduct|california residents"
           r"|^i hereby|^i (confirm|understand)\b|e-?verify|authori[sz]e .{0,40}\b(to )?(contact|obtain|verify)|release .{0,40}liabilit"), ack),
        (L(r"preferred (first )?name|nickname"), lambda f, j: p["name"]["preferred"]),
        (L(r"^(legal )?first[ _-]?name|given name|^first\b"), lambda f, j: p["name"]["first"]),
        (L(r"last[ _-]?name|surname|family name"), lambda f, j: p["name"]["last"]),
        (L(r"^(full |legal |your )?name\*?$|^full name"), lambda f, j: f"{p['name']['first']} {p['name']['last']}"),
        (L(r"pronoun"), lambda f, j: p.get("pronouns") or None),
        (L(r"(school|university|college|student|academic|\.edu|institution(al)?) e-?mail|e-?mail.{0,20}(school|university|student|\.edu)"),
         lambda f, j: c.get("school_email") or c["email"]),
        (L(r"e-?mail"), lambda f, j: c["email"]),
        (L(r"phone (type|device)|device type"), lambda f, j: choose("mobile", f.get("options")) or "Mobile"),
        (L(PHONE_CC), lambda f, j: choose("canada", f.get("options")) or "+1"),
        (L(r"(phone|tel\w*) ext|^\W*ext(ension)?\W*$"), lambda f, j: None),      # not "...(including transfer, amendment, extension)" in a sponsorship question      # you have no extension: leave it empty
        (L(r"phone|mobile|cell"), lambda f, j: c["phone"]),
        (L(r"linkedin"), lambda f, j: c["linkedin"]),
        (L(r"^(what is )?(your )?current (job )?(title|role|position)\b"), lambda f, j: f"{e['major']} Student" if f["type"] in ("text", "textarea") else None),
        # "Current company" / "What is your current/most recent employer?": the first job in your work history
        (L(r"^(current|most recent|present) (company|employer)|^(what|who|name of)\b.{0,25}(current|most recent)\s*(/\s*(most recent|current))?\s*(employer|company)\b"
           r"|^where (have|did) you (most recently|last) work"),
         lambda f, j: current_employer(f)),
        (L(r"github"), lambda f, j: c["github"]),
        # a link field, not a question about your portfolio ("What project on your portfolio are you proudest of, and why?")
        (L(r"^(?!.*\b(what|why|how|which|describe|tell|explain|share)\b).*(website|portfolio|personal (site|url)|other (link|url)|^url)"), lambda f, j: c.get("website") or c["github"]),
        (L(r"twitter|\bx\b handle|instagram|facebook"), lambda f, j: None),
        (L(r"postal|zip"), lambda f, j: loc.get("postal_code") or None),
        (L(r"address line ?2|apt|suite|unit\b"), lambda f, j: None),
        (L(r"street|address line|^address|^((what is )?your )?((legal|home|mailing|permanent|current) )+address"),
         lambda f, j: loc.get("street_address") if re.search(r"street|line", f["label"], re.I) else
         f"{loc.get('street_address')}, {loc['city']}, {loc['province_code']} {loc.get('postal_code', '')}, {loc['country']}" if loc.get("street_address") else None),
        (L(r"\bcounty\b"), lambda f, j: loc.get("county") or None),
        # "Are you local to NYC or the Tri-State area / able to commute?" (before the state rule: "Tri-State")
        (L(r"\blocal to\b|commuting distance|within commut"), local_or_relocate),
        (L(r"(reside|live|located|based) (with)?in the (continental )?(united states|u\.?s\.?a?)\b|primary residence.{0,40}united states|us resident"),
         lambda f, j: "No" if loc["country"] != "United States" and not f.get("options") or any(_n(o) == "no" for o in f.get("options") or []) else None),
        (L(r"(which|what) country.{0,30}(based|reside|live|located|applying from|currently)|country.{0,20}(of residence|you (are )?(currently )?(based|reside|live)|applying from)|country/region"),
         lambda f, j: choose("canada", f.get("options")) or loc["country"]),
        (L(r"current (location|city)|^location|where are you (currently )?(located|based)|where do you (currently )?(reside|live)|city.*(state|province|country)"),
         lambda f, j: f"{loc['city']}, {loc['province']}, {loc['country']}"),
        (L(r"^city"), lambda f, j: loc["city"]),
        (L(r"(state|province) (that |where |in which )?you (permanently |currently )?(reside|live)"), lambda f, j: loc["province"]),
        (L(r"^\W*((home|current|your) )?(state|province|region|territory)( or (province|state|territory|region)| ?/ ?(province|region|state|territory))?( of residence)?\W*$|^(which|what) (state|province)"), lambda f, j: choose(loc["province"], f.get("options")) or loc["province"]),
        (L(r"citizenship|citizen of|nationality"), citizenship),
        (L(r"^country"), lambda f, j: choose("canada", f.get("options")) or loc["country"]),
        # "Will you require CPT / OPT authorization from your school?" (before the sponsorship rules, which it would match): that's for F-1 students in the US
        (L(r"^(?!.*(sponsor|visa|h-?1b)).*\b(cpt|opt)\b"), lambda f, j: "No"),     # a sponsorship question that lists "F-1/OPT/CPT" as examples stays one
        # "Will you require sponsorship?" first; then "Are you authorized to work ... (without sponsorship)?",
        # which must be answered from `authorized`, not from `needs_sponsorship`.
        (L(r"\b(requir|need)\w*\b.{0,60}(sponsor|visa)|sponsorship (now|in the future)|future.{0,30}sponsor|parrainage|commandite|besoin.{0,40}(visa|permis)"
           r"|(file|commence|submit)\b.{0,40}\b(petition|immigration (case|status|benefit))|employment.?based immigration"), sponsor),
        # "Please specify the country you are legally eligible to work in?" (a name, not a yes/no)
        (L(r"(which|what|specify|list|name) (the |all )?countr(y|ies)\b.{0,40}\b(eligible|authori[sz]ed|permitted|allowed|legally)|countr(y|ies) (you are|you're|in which you are) (legally )?(eligible|authori[sz]ed|permitted)"),
         lambda f, j: (choose("canada", f.get("options")) if f.get("options") else p["work_authorization"]["citizenship"].replace("Canadian", "Canada"))),
        (L(r"authori[sz]ed to work|legally (eligible|permitted|able|allowed) to work|right to work|eligible to work|work eligib|(have|hold)\b.{0,20}\bwork authori[sz]ation|authori[sz]ation to work"
           r"|autoris\S* [àa] travailler|admissible\S* [àa] travailler|droit de travailler"), auth),
        (L(r"sponsor|visa|immigration (support|assistance)|work permit|work authori[sz]ation status"), sponsor),
        # "This is an 8-month co-op term. Are you able to commit to the full 8-month duration?" Your terms are 4 months.
        (L(r"\b(8|eight|12|twelve)[- ]?month|full[- ]year (co-?op|internship)"), lambda f, j: "No" if re.search(r"\b(able|commit|available|can you)\b", f["label"], re.I) else None),
        # "Please describe any need for a reasonable accommodation": none
        (L(r"reasonable accommodation|accommodations? (during|for) (the|this) (hiring|interview|application)"),
         lambda f, j: "None needed" if f["type"] in ("text", "textarea") else (choose("no", f.get("options")) if f.get("options") else None)),
        # before the education rules: "...limits one or more of your major life activities, including ... learning"
        # Self-identification forms with one tick box per answer: "I do not want to answer" (your profile declines)
        (L(r"^(i )?(do not|don.?t) (want|wish) to (answer|disclose|self.?identify)|^decline to (answer|self.?identify|disclose)|^prefer not to (say|answer|disclose)|^i choose not to"),
         lambda f, j: "Yes" if f["type"] == "checkbox" and not f.get("options") and "decline" in str(p["eeo"].get("disability", "")).lower() else None),
        # the form's own "Date" (CC-305's Month / Day / Year): today
        (L(r"^(today'?s |signature |signed )?date( (month|day|year))?$|^date signed"), lambda f, j: today_part(f)),
        (L(r"disabilit"), lambda f, j: p["eeo"]["disability"]),
        (L(r"(year|level) of study|academic (year|standing)|class standing|current (year|level)|year in school"), year_of_study),
        (L(r"high school diploma|\bged\b"), lambda f, j: "Yes"),            # in university, so yes
        # "What is your current education status?" -> "Pursuing Bachelor's degree"
        (L(r"(education(al)?|student|enrol(l)?ment|academic) status"), education_status),
        (L(r"^(?!(what|which)\b).*(currently (enrolled|a student|attending|pursuing))|are you a (current )?student|enrolled in an? (accredited )?(undergraduate|bachelor|degree)"),
         lambda f, j: yn(e["currently_enrolled"])),
        (L(r"(?<!under)graduat|completion date|degree (end|completion)|expected (end|finish)"
           r"|(year|when)\b.{0,30}\b(complete|finish|earn|receive)\b.{0,25}\b(undergrad|degree|bachelor|studies)"), grad_value),
        # "What degree level are you currently pursuing?" asks for the degree, not yes/no
        (L(r"(what|which) (level of )?degree|degree (level|type)|level of degree"), education_level),
        # "Which campus event or career fair did you attend? (Select 'Not applicable' if none)"
        (L(r"career fair|campus event|info(rmation)? session|recruiting event"),
         lambda f, j: (choose("not applicable", f.get("options")) or choose("none", f.get("options")) or choose("n/a", f.get("options"))) if f.get("options") else None),
        # the school's name, not a yes/no question that mentions one ("...our State College office. Are you able to relocate?")
        (L(r"^(?!(.*[.?!]\s+)?(are|do|can|will|would|have|did|is) you\b).*(school|university|college|institution)"), lambda f, j: choose(e["school"], f.get("options"))
         or (choose("other", f.get("options")) if f.get("options") else None) or e["school"]),     # a US-only list: "Other", then the name below
        (L(r"discipline|\bmajor\b|field of study|program of study|area of study|concentration"),
         lambda f, j: choose(e["major"], f.get("options")) or choose("computer science", f.get("options")) or e["major"]),
        (L(r"(highest|level of) (level of )?(education|degree)|degree status|education level"), education_level),
        (L(r"degree"), lambda f, j: (choose("bachelor", f.get("options")) or next((o for o in f["options"] if re.fullmatch(r"b\.?\s?(s|sc|a\.?sc|eng|e)\.?", o.strip(), re.I)), None))
                                     if f.get("options") else e["degree"]),
        (L(r"\bgpa\b|grade point"), lambda f, j: gpa(f)),
        (L(r"\b18\b|age of majority|legal age"), lambda f, j: None if p.get("over_18") is None else yn(p["over_18"])),
        (L(r"relocat"), lambda f, j: yn(pref["willing_to_relocate"])),
        # "Can you work out of McLean, VA for the duration of the internship?"
        (L(r"(can|able to|willing to) (you )?(work|be based|commute) (out of|from|in|at) (?!.{0,10}(united states|u\.?s\.?a?\b|canada|the country))"),
         lambda f, j: yn(pref["willing_to_relocate"] and pref["onsite_ok"])),
        (L(r"security clearance|clearance (status|level)"),
         lambda f, j: (choose("none", f.get("options")) or choose("no", f.get("options")) or choose("not applicable", f.get("options"))) if f.get("options") else "None"),
        # (not "Ideal start date in office": that's a date, answered by the start-date rule below)
        (L(r"^(?!.*\bstart(ing)? date\b)(.*)(on-?site|in[- ]office|in[- ]person|hybrid|commut|work from (the|our) office)"), lambda f, j: yn(pref["onsite_ok"] and pref["hybrid_ok"])),
        (L(r"full[- ]time (internship|role|basis|schedule)|40 hours|5 days(/| a | per )week|entire duration"), lambda f, j: "Yes"),
        # "How many hours per week are you able to work?" (Snowflake): a co-op term is full time
        (L(r"how many hours\b.{0,30}\b(week|weekly)|hours (per|a|each) week (are you|can you|will you|available)|weekly (hours|availability)"),
         lambda f, j: (choose("40", f.get("options")) or choose("full", f.get("options"))) if f.get("options") else "40"),
        (L(r"prior (internship|co-?op)|previously completed an? (internship|co-?op)|(internship|co-?op) experience\?"),
         lambda f, j: "Yes"),   # Northwind Credit Union, summer 2025
        (L(r"(which|what) (term|season)|term.* (applying|available)|internship term|co-?op term|work term|(intern(ship)?|co-?op) season|season are you|internship dates|target (internship|start)"),
         lambda f, j: choose("summer 2027", f.get("options")) or choose("summer", f.get("options")) or f"{wt['next_term']} ({wt['start_date']} - {wt['end_date']})"),
        (L(r"start date(?! (month|year|day)\b)|available to start|availability to start|earliest.*start|when can you start"), lambda f, j: "2027-05-04" if f["type"] == "date" else wt["start_date"]),
        (L(r"end date(?! (month|year|day)\b)|internship end|available until"), lambda f, j: "2027-08-28" if f["type"] == "date" else wt["end_date"]),
        # "Are you available to work up to 29 hours/week from May 17, 2027 to August 13th, 2027?": inside your work term
        (L(r"\bavailab\w*\b.{0,80}\b(may|june|july|aug\w*|summer)\b.{0,30}\b2027\b"), lambda f, j: "Yes" if "Summer 2027" in wt["next_term"] else None),
        (L(r"duration|how long|length of (the )?internship|how many (weeks|months)"), lambda f, j: wt["duration"]),
        # "The hourly pay rate for this role is $22. Are you okay with this pay rate?"
        (L(r"(okay|ok|comfortable|fine|agree|good) with (this|the) (hourly )?(pay|rate|salary|compensation|wage)|pay rate.{0,60}(acceptable|okay)"),
         lambda f, j: "Yes"),
        # "What type of opportunity are you looking for?" -> the internship / co-op option
        (L(r"(type|kind)s? of (opportunit|role|position|employment|job)|employment type|position type"),
         lambda f, j: (choose("internship", f.get("options")) or choose("intern", f.get("options")) or choose("co-op", f.get("options"))) if f.get("options") else None),
        (L(r"salary|compensation|pay expectation|desired (pay|rate)|expected (pay|rate|wage)|hourly rate"), salary),
        (L(r"more than one language|bilingual|multilingual"),
         lambda f, j: yn(sum("fluent" in x.lower() for x in p.get("spoken_languages", [])) > 1)),
        (L(r"(spoken )?languages? (do you )?speak|spoken languages"), lambda f, j: ", ".join(p.get("spoken_languages", []))),
        (L(r"were you referred|referred by an employee|employee referral\?"), lambda f, j: "No"),
        (L(r"referr(er|ed by)|referral name|who referred"), lambda f, j: "N/A" if f.get("required") and f["type"] in ("text", "textarea") else None),
        (L(r"how did you (first )?(hear|find|learn|discover|come across)|where did you (first )?(hear|find|see|learn)|source of (application|referral)|^source|which job board|job board (brought|did you)"), hear),
        (L(r"gender|sex\b"), lambda f, j: p["eeo"]["gender"]),
        (L(r"hispanic|latin"), lambda f, j: p["eeo"]["hispanic_latino"]),
        (L(r"race|ethnic"), lambda f, j: p["eeo"]["race_ethnicity"]),
        (L(r"served in the (military|armed forces)|military service"), lambda f, j: "No" if "not" in p["eeo"]["veteran"].lower() else None),
        (L(r"veteran|military"), veteran),
        (L(r"transgender|sexual orientation|lgbt"), lambda f, j: p["eeo"]["lgbtq"]),
    ]


# ---------------------------------------------------------------- plan
def _finish(field, value, source):
    """Normalise a raw value into a plan step for this field type."""
    t, opts = field["type"], field.get("options") or []
    if value in ("__RESUME__", "__COVER__"):
        return {"key": field["key"], "action": "upload", "value": value, "source": source}
    if value is None or value == "":
        return None
    if t == "file":                # a file slot only ever takes a file (a portfolio link is no upload)
        return None
    # "listbox" is a button that opens a list (Workday's dropdowns); "prompt" is a search box that
    # offers matches as you type (Workday's school / source pickers): its options aren't known up front.
    if t in ("select", "radio", "combobox", "buttons", "checkbox", "listbox", "prompt"):
        if t == "checkbox" and not opts:          # a single tick box
            yes = _n(value) in ("yes", "true", "1")
            # a box that says the opposite of the question ("Not interested in relocating"): tick it for a No
            if _n(value) in ("yes", "no", "true", "false") and source == "profile" \
                    and not re.search(r"(want|wish) to (answer|disclose|self)|decline|prefer not", field.get("label") or "", re.I) and re.search(r"^(not|no|never)\b|\b(not|no longer) (interested|willing|able|open)\b|\bi (do not|don.?t|am not|cannot|can.?t)\b|\bunable\b|\bunwilling\b", field.get("label") or "", re.I):
                yes = not yes
            return {"key": field["key"], "action": "check", "value": yes, "source": source}
        picked = choose(value, opts) if opts else value
        if picked is None and t not in ("combobox", "prompt"):
            return None
        return {"key": field["key"], "action": "select", "value": picked or value, "source": source}
    return {"key": field["key"], "action": "fill", "value": str(value), "source": source}


def resume_text():
    from .tailor import master_tex, plain
    body = master_tex().split(r"\begin{document}", 1)[-1]
    return plain(body)


def profile_for(variant=None):
    """The profile as a form should see it. Variant "2031" (targets.yaml -> resume.variant, or the
    Support page's pick for one form) says you graduate in April 2031, matching that résumé."""
    p = profile()
    if (variant or resume_variant()) == "2031":
        p["education"] = {**p["education"], "graduation_year": 2031}
    return p


OPEN_ENDED = re.compile(r"\bwhy\b|describe|tell us|explain|elaborate|share (a|an|your|with)|what (excites|interests|motivates|draws|inspires)|favou?rite|"
                        r"cover letter|anything else|additional information|in your own words|walk us through|how would you|what makes you|"
                        r"a time (when|you)|project you|proud", re.I)


def open_ended(f):
    """A question you answer in your own words: those stay with you unless claude.written_answers is on."""
    return f["type"] == "textarea" or bool(OPEN_ENDED.search(f.get("label") or ""))


# Writing in your own words: such a question never goes to "Questions for you" (those are tick boxes,
# choices and short facts); its job goes to Stuck as "needs essay". A text box asking for a short fact
# ("Please list the state you reside in", "rank your preferred locations") isn't one.
ESSAY = re.compile(OPEN_ENDED.pattern + r"|tell (me|us)\b|about yourself|career goals|hope to (develop|learn|gain|build|walk away)|"
                   r"want to (get|gain|learn)\b.{0,20}\bout of|\bexamples?\b|\bmotivat|\binterest(s|ed)? you\b|\(\s*(max\.? )?\d+ (words|characters)", re.I)
SHORT_FACT = re.compile(r"\b(state|province|city|country|address|e-?mail|phone|zip|postal|gpa|referr\w*|accommodation|rank|"
                        r"name|title|employer|date|year|month|salary|compensation|pronoun|link|url)\b", re.I)


CHOICE_TYPES = ("select", "radio", "combobox", "buttons", "checkbox", "listbox", "prompt", "file")


def is_essay(label, field_type="text"):
    label = label or ""
    if field_type in CHOICE_TYPES:          # a list to pick from is a tick box, whatever it asks ("Describe your experience: ...")
        return False
    if re.search(r"accommodation|referr|^\W*if (yes|so|other|you selected)\b|please specify", label, re.I):
        return False                        # a short follow-up, not writing
    if ESSAY.search(label):
        return True
    return field_type == "textarea" and not SHORT_FACT.search(label)


def build_plan(fields, job, page_text="", variant=None, use_llm=None, support=False, optional_cover=False):
    """use_llm: may Claude write answers no rule covers? Default: targets.yaml -> claude.written_answers.
    Without it those questions are left for you (Needs you, or the Support page).
    optional_cover: keep a cover letter upload the form doesn't require (Blended, cover_letter.optional)."""
    p = profile_for(variant)
    if use_llm is False:
        support = True          # an explicit "no Claude" (Support's button, tests): not even factual answers
    use_llm = claude_settings()["written_answers"] if use_llm is None else use_llm
    table = rules(p)
    fixed = [(re.compile(k, re.I), v) for k, v in (p.get("fixed_answers") or {}).items()]
    plan, todo = [], []
    for f in fields:
        f["label"] = (f.get("label") or f.get("name") or "").strip()
    entries = history.realign(fields, history.assign_entries(fields), p)   # fields inside a "Work Experience 2" / "Education 1" block
    for f in fields:
        label = f["label"]
        step = None
        for rx, v in fixed:
            if rx.search(label):
                step = _finish(f, v, "fixed answer")
                break
        in_entry = entries.get(f["key"])
        if step is None and in_entry:
            v, alts = history.value(f, in_entry, p)
            if v is not None:
                step = _finish(f, v, "your work history" if in_entry[0] == "work" else "your education")
                if step and alts:
                    step["alts"] = [a for a in alts if a]
        # A job's own "Location" / "City" must never get where you live now.
        blocked = bool(in_entry and in_entry[0] == "work" and re.search(r"location|city|country|state|province|title|compan", label, re.I))
        # Your profile goes before what this job's form held last time: a value read back from a page
        # can be wrong (a neighbouring field's "+1" read as the City), and must not outlive a fix.
        if step is None and not blocked:
            for rx, fn in table:
                if rx.search(label):
                    try:
                        step = _finish(f, fn(f, job), "profile")
                    except Exception:
                        step = None
                    break
        if step is None and not in_entry:
            mine = db.job_answer_get(job.get("id"), label)       # what this job's form held last time (yours, or Claude's)
            if mine is not None:
                step = _finish(f, mine, "answer for this job")
        if step is None:
            saved = db.bank_get(label)
            if saved is not None:
                step = _finish(f, saved, "Claude's saved answer" if db.bank_source(label) == "claude" else "your saved answer")
        if step is None and not in_entry:
            seen = learn.get(job, label)                         # the same pick on two earlier forms of this hiring system
            if seen is not None:
                step = _finish(f, seen, "learned from earlier forms")
        if step is None and f["type"] == "file" and re.search(r"resume|cv", label, re.I):
            step = _finish(f, "__RESUME__", "profile")
        # A file input labelled only "Attach" / "Upload" / "Drop files here" is the résumé slot
        # when the form has no other résumé field.
        if step is None and f["type"] == "file" and re.fullmatch(r"(attach|upload|(choose|select) (a )?file|browse|drop files? here|attach(ment)?s?|file)\W*", label, re.I) \
                and not any(x is not f and x.get("type") == "file" and re.search(r"resume|cv", x.get("label") or "", re.I) for x in fields) \
                and not any(s.get("value") == "__RESUME__" for s in plan):   # only the first one; the next is usually the cover letter
            step = _finish(f, "__RESUME__", "profile: generic file field")
        # ...and a required second one on a Greenhouse board (Resume/CV, then Cover Letter) is the cover letter
        elif step is None and f["type"] == "file" and f.get("required") and re.fullmatch(r"(attach|upload|(choose|select) (a )?file|attach(ment)?s?)\W*", label, re.I) \
                and any(s.get("value") == "__RESUME__" for s in plan) and not any(s.get("value") == "__COVER__" for s in plan):
            step = _finish(f, "__COVER__", "profile: second file slot (cover letter)")
        if step:
            plan.append(step)
        else:
            todo.append(f)

    # A form with its own country-code box wants the number without "+1" (Workday rejects it otherwise).
    by_key = {f["key"]: f for f in fields}
    if any(re.search(PHONE_CC, f["label"], re.I) for f in fields):
        for s in plan:
            if s.get("value") == p["contact"]["phone"] and s["action"] == "fill":
                s["value"] = re.sub(r"^\+?1[\s.-]*", "", p["contact"]["phone"]).strip()
    # A picker that lists one entry per area code ("+1 825 Canada", Eightfold's forms) takes the area
    # code, and the number box beside it then wants only the 7-digit local number.
    digits = re.sub(r"\D", "", p["contact"]["phone"])
    digits = digits[1:] if len(digits) == 11 and digits.startswith("1") else digits
    if len(digits) == 10:
        area_rx = re.compile(r"^\W*\+?1\W*\(?(\d{3})\)?\b")
        for f in fields:
            opts = f.get("options") or []
            if len({m.group(1) for o in opts if (m := area_rx.match(str(o)))}) < 5:
                continue
            mine = [o for o in opts if (m := area_rx.match(str(o))) and m.group(1) == digits[:3] and re.search(r"canada", str(o), re.I)] \
                or [o for o in opts if (m := area_rx.match(str(o))) and m.group(1) == digits[:3]]
            if not mine:
                continue
            plan = [s for s in plan if s["key"] != f["key"]]
            todo = [x for x in todo if x["key"] != f["key"]]
            plan.append({"key": f["key"], "action": "select", "value": mine[0], "source": "profile: phone area code"})
            for s in plan:
                if s["action"] == "fill" and re.sub(r"\D", "", str(s.get("value") or "")).endswith(digits):
                    s["value"] = digits[3:]
    for s in plan:      # a school list without yours (a US-only list): "Other" is the fallback
        f = by_key[s["key"]]
        if f["type"] in ("combobox", "listbox", "prompt") and s.get("value") == p["education"]["school"] and not s.get("alts"):
            s["alts"] = ["Other"]
    for s in plan:      # search boxes get other spellings to try when the first finds nothing
        f = by_key[s["key"]]
        if f["type"] == "prompt" and not s.get("alts"):
            if re.search(r"how did you (first )?(hear|find|learn)|source", f["label"], re.I):
                s["alts"] = ["Job Board", "Job Boards", "Other", "Online", "Internet", "Website"]
            elif re.search(PHONE_CC, f["label"], re.I):
                s["alts"] = ["Canada (+1)", "Canada", "+1"]
            elif re.search(r"discipline|\bmajor\b|field of study", f["label"], re.I):      # Lucid / Ashby lists have no "Software Engineering"
                s["alts"] = ["Computer Science", "Computer Engineering", "Engineering", "Software"]

    # An education block with a "Still student?" box (Ashby): tick it, and leave that block's end date
    # empty; an end date next to "current" is rejected ("Education History: Invalid value").
    still = [f for f in fields if f["type"] == "checkbox" and not f.get("options")
             and re.search(r"still (a )?student|currently (attending|studying|enrolled)|i (currently )?(attend|study) here", f["label"], re.I)]
    if still and p["education"].get("currently_enrolled"):
        plan = [s for s in plan if s["key"] not in {f["key"] for f in still}]
        todo = [f for f in todo if f not in still]
        plan += [{"key": f["key"], "action": "check", "value": True, "source": "profile: still a student"} for f in still]
        ends = {f["key"] for f in fields if re.search(r"^end( date)?\b|graduation (date|month|year)|enddate", f"{f['label']} {f.get('hint') or ''}", re.I)
                and (entries.get(f["key"], ("",))[0] == "edu" or re.search(r"education", f.get("hint") or "", re.I))}
        plan = [s for s in plan if s["key"] not in ends]
        todo = [f for f in todo if f["key"] not in ends]

    # A required list with a single real option ("Type: Home"): that option is the only answer there is
    for f in list(todo):
        real = [o for o in f.get("options") or [] if _n(o) and not re.match(r"^(select|choose|please select|--)", _n(o))]
        if f.get("required") and f["type"] in ("select", "listbox", "combobox") and len(real) == 1:
            plan.append({"key": f["key"], "action": "select", "value": real[0], "source": "the only option"})
            todo.remove(f)

    # "If you selected other, please specify" right after a how-did-you-hear question we answered "Other"
    order = [f["key"] for f in fields]
    planned = {s["key"]: s for s in plan}
    for f in list(todo):
        i = order.index(f["key"])
        prev = next((by_key[k] for k in reversed(order[:i]) if by_key[k]["type"] != "file"), None)
        st = prev and planned.get(prev["key"])
        # "If yes, please state their name..." right after a question answered No: nothing to add
        if re.search(r"^\W*if (yes|so)\b", f["label"], re.I) and st and _n(st.get("value")) in ("no", "false", "none"):
            na = "N/A" if f["type"] in ("text", "textarea") else next((o for o in f.get("options") or [] if re.match(r"^(n ?a|not applicable|none)$", _n(o))), None)
            if na:
                plan.append(_finish(f, na, "profile: follows a No") if f["type"] not in ("text", "textarea") else
                            {"key": f["key"], "action": "fill", "value": na, "source": "profile: follows a No"})
                todo.remove(f)
                continue
        if not re.search(r"^(if (you )?(selected |chose |answered )?[\"']?other|please specify|other \(please specify\)|if other)", f["label"], re.I):
            continue
        # "Other" picked on a list that didn't have your answer (a US-only list of colleges): your answer goes here
        # (also when the list was too long to read whole: picking "Other" is then the filler's fallback, and
        # the name in this box does no harm if your own answer was found after all)
        if prev and st and prev["type"] in ("select", "combobox", "listbox", "radio") and f["type"] in ("text", "textarea") \
                and not re.search(r"hear|find|learn|source|job board", prev["label"], re.I):
            free = None
            for rx, fn in table:
                if rx.search(prev["label"]):
                    try:
                        free = fn({**prev, "options": [], "type": "text"}, job)
                    except Exception:
                        free = None
                    break
            if free and not re.fullmatch(r"other\W*", _n(free)):
                plan.append({"key": f["key"], "action": "fill", "value": str(free), "source": "profile: the answer the list lacked"})
                todo.remove(f)
                continue
        # the source question may sit a field or two before it ("How did you hear?", a consent box, then this)
        src = next((by_key[k] for k in reversed(order[max(0, i - 3):i]) if re.search(r"hear|find|learn|source|job board", by_key[k]["label"], re.I)), None)
        if src:
            prev, st = src, planned.get(src["key"])
        if st and re.search(r"hear|find|learn|source|job board", prev["label"], re.I):
            other = re.search(r"\bother\b", str(st.get("value")), re.I)
            if other or f["type"] in ("text", "textarea"):
                plan.append({"key": f["key"], "action": "fill", "value": "Online internship list (GitHub)" if other else "N/A", "source": "profile"})
                todo.remove(f)

    # GitHub stands in for "website / portfolio" only when the form has no GitHub field of its own;
    # otherwise an optional website field is left blank instead of repeating the same link.
    if any(re.search(r"github", f["label"], re.I) for f in fields):
        gh = p["contact"].get("github")
        by_key = {f["key"]: f for f in fields}
        for s in plan:
            f = by_key[s["key"]]
            if s.get("value") == gh and not re.search(r"github", f["label"], re.I) and not f.get("required"):
                s.update(action="ask", value=None, source="left blank: the form has its own GitHub field")

    # Claude answers what no rule covers: everything when it may write (claude.written_answers), else
    # only questions with a factual answer (claude.factual_answers); open-ended ones wait for you.
    facts = claude_settings().get("factual_answers", True) if use_llm is False and not support else False
    ask_q = todo
    if todo and (use_llm or facts) and llm.available():
        mine = [f for f in todo if f.get("required") or f["type"] not in ("text", "textarea")]
        mine = mine if use_llm else [f for f in mine if not is_essay(f.get("label"), f["type"])]
        ask_q = [f for f in todo if f not in mine]
        if mine:
            try:
                plan += model_answers(mine, job, page_text, p, written=bool(use_llm))
            except Exception as e:
                plan += [{"key": f["key"], "action": "ask", "source": f"model error: {e!r}"[:200]} for f in mine]
    plan += [{"key": f["key"], "action": "ask", "source": "needs you: no rule or saved answer"} for f in ask_q]

    # optional fields we couldn't answer are simply left blank
    by_key = {f["key"]: f for f in fields}
    out = []
    for s in plan:
        f = by_key.get(s["key"], {})
        if s["action"] == "ask" and not f.get("required"):
            continue
        if s["action"] == "upload" and s["value"] == "__COVER__" and not f.get("required") and not optional_cover:
            continue
        s["label"] = f.get("label", "")
        out.append(s)
    return out


# Lets Claude answer "Do you have X?" from the absence of X, without inventing anything.
RECORD_RULE = (
    "COMPLETE RECORD: the profile and résumé list ALL of the candidate's education, jobs, internships, "
    "certifications, clearances, awards and test results. So a question about having one of those "
    "(\"Do you have Security+?\", \"internship at a trading firm?\", \"How many prior internships?\") "
    "is answered from that record: if it isn't listed, the answer is No / None / 0. This does NOT cover "
    "facts outside that record (current offers, prior interviews, relatives, a GPA that isn't given, "
    "dates of citizenship): those still need the candidate.\n")

# profile.yaml -> experience_policy: resume_only. Added to RECORD_RULE wherever Claude answers for you.
RESUME_ONLY_RULE = (
    "RÉSUMÉ-ONLY EXPERIENCE: the candidate has worked at no company, and has no experience, research, "
    "publications, tools or projects, beyond what the résumé lists. So \"Have you worked / interned / been "
    "employed at or with <company>?\" is No; \"Have you done / worked on / used X?\" where the résumé doesn't "
    "show X is No, or the option meaning none / no experience (the lowest level); current employer: none "
    "(full-time student); current job title: Student; \"submitted a paper\" / \"conducting research\": No; "
    "\"will you work for other employers during the internship\": No. This does NOT cover preferences "
    "(location, team, salary, travel) or other hiring processes (interviews, offers): those still need the candidate.\n")


def record_rule(p=None):
    p = p if p is not None else profile()
    return RECORD_RULE + (RESUME_ONLY_RULE if p.get("experience_policy") == "resume_only" else "")


def model_answers(fields, job, page_text, p, written=True):
    spec = [{"key": f["key"], "question": f["label"], "type": f["type"], "required": bool(f.get("required")),
             "options": f.get("options") or None} for f in fields]
    system = (
        "You fill in a job application for the candidate described below. HARD RULES:\n"
        "1. Use only facts in the PROFILE and RÉSUMÉ. Never invent experience, numbers, dates, grades, "
        "skills, people or preferences.\n"
        "2. If a question asks for a fact about the candidate that is not given, return {\"ask\": true}.\n"
        + record_rule(p)
        + ("3. Open-ended questions (why this company, describe a project, what interests you) may be written "
           "in the candidate's voice, 50-140 words, plain and specific, built only from given facts and the job "
           "description. No clichés, no exaggeration.\n" if written else
           "3. Do not write answers in the candidate's own words: an open-ended question (why, describe, explain) "
           "returns {\"ask\": true}. Answer only what the profile and résumé settle (a choice, yes/no, a date, a name, a number).\n")
        + "4. For questions with options, value must be copied exactly from the options.\n"
        "5. Optional questions that don't matter: return {\"skip\": true}.\n\n"
        # profile + résumé sit in the system prompt so they're cached from one form to the next
        f"PROFILE (YAML):\n{yaml.safe_dump({k: v for k, v in p.items() if k != 'fixed_answers'}, sort_keys=False)}\n"
        f"RÉSUMÉ:\n{resume_text()[:6000]}")
    user = (
        f"JOB: {job.get('title')} at {job.get('company')} "
        f"({', '.join(job.get('locations') or [])})\nJOB PAGE TEXT:\n{(page_text or job.get('jd') or '')[:6000]}\n\n"
        f"QUESTIONS:\n{json.dumps(spec, ensure_ascii=False)}\n\n"
        'Return {"answers": {"<key>": {"value": "...", "source": "profile|resume|written"} | {"ask": true} | {"skip": true}}}')
    res = llm.complete_json(system, user, model=MODEL_SMART, max_tokens=3000, cache=True).get("answers", {})
    out = []
    for f in fields:
        a = res.get(f["key"]) or {"ask": True}
        if a.get("skip") and not f.get("required"):
            continue
        step = None if a.get("ask") else _finish(f, a.get("value"), "model: " + a.get("source", ""))
        out.append(step or {"key": f["key"], "action": "ask", "source": "not in profile"})
    return out
