"""Run: python -m pytest tests  (or: python tests/test_core.py)"""
import os
import sys
import pathlib

os.environ["COOP_AGENT_EXAMPLE"] = "1"     # the example profile, letters and résumé, never your own

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from agent.answers import build_plan, choose
from agent.config import targets
from agent.gmail_codes import extract_code
from agent.score import countries, evaluate, needs_review, page_blockers
from agent import db, learn, llm, scrape, selfanswer, sources
from agent import tailor

# Tests use the rules alone: no Claude calls and none of your saved answers in data/agent.db.
llm.available = lambda: False
db.bank_get = lambda label: None
db.job_answer_get = lambda job_id, label: None
_learn_get, learn.get = learn.get, lambda job, label: None

US_JOB = {"id": "t-us", "title": "Software Engineer Intern", "company": "Acme", "locations": ["New York, NY"]}
CA_JOB = {"id": "t-ca", "title": "Software Engineer Intern", "company": "Acme", "locations": ["Toronto, ON"]}
EU_JOB = {"id": "t-eu", "title": "Software Engineer Intern", "company": "Acme", "locations": ["Berlin, Germany"]}


def plan_for(label, type_="radio", options=("Yes", "No"), job=US_JOB):
    f = [{"key": "k", "label": label, "type": type_, "options": list(options) if options else None, "required": True}]
    return build_plan(f, job)[0]


def test_work_auth_by_country():
    assert plan_for("Are you legally authorized to work in the United States?")["value"] == "No"
    assert plan_for("Are you legally authorized to work in the country where this job is located?", job=CA_JOB)["value"] == "Yes"
    assert plan_for("Will you now or in the future require sponsorship?", job=CA_JOB)["value"] == "No"


def test_emails():
    from agent.config import profile
    c = profile()["contact"]
    assert plan_for("Email", "email", None)["value"] == c["email"] and c["email"].endswith("@gmail.com")
    assert plan_for("Confirm email address", "email", None)["value"] == c["email"]
    assert plan_for("University email address", "email", None)["value"] == c["school_email"]


def test_never_guesses_unknown_facts():
    step = plan_for("What year did you graduate from high school?", "text", None)
    assert step["action"] == "ask"
    # the GPA is in the profile (3.85 on a 4.0 scale): as written, the range that holds it, Yes to a minimum
    assert plan_for("What is your current cumulative GPA?", "text", None)["value"] == "3.85"
    assert plan_for("What is your GPA?", "combobox", ["Below 3.0", "3.0 - 3.49", "3.5 - 4.0", "N/A"])["value"] == "3.5 - 4.0"
    assert plan_for("Please indicate your cumulative grade point average to date.", "combobox",
                    ["3.0 to 3.49 (80 to 89%; B)", "3.5 to 4.0 (90 to 100%; A)"])["value"].startswith("3.5 to 4.0")
    assert plan_for("GPA", "combobox", ["3.0+", "3.5+", "3.8+"])["value"] == "3.8+"
    assert plan_for("Do you have a minimum of a 3.0 GPA?", "combobox", ["Yes", "No"])["value"] == "Yes"
    assert plan_for("Do you have a 3.95 GPA or higher?", "combobox", ["Yes", "No"])["value"] == "No"
    assert plan_for("Masters GPA: Please convert your GPA to a 4.0 scale. Select \"Not Applicable\" if you do not have a Masters GPA",
                    "combobox", ["3.5-4.0", "Not Applicable"])["value"] == "Not Applicable"
    assert plan_for("Please provide your cumulative GPA on a 4.0 scale.", "text", None)["value"] == "3.85"
    assert plan_for("What scale is your GPA on?", "combobox", ["4.0", "4.3", "100%"])["value"] == "4.0"


def test_traps():
    assert plan_for("How did you hear about this job?", "select", ["LinkedIn", "Job Board", "Other"])["value"] == "Job Board"
    assert plan_for("Have you previously worked for Acme?")["value"] == "No"
    assert plan_for("Gender", "select", ["Male", "Female", "Decline to self-identify"])["value"] == "Decline to self-identify"


def test_self_answer_needs_evidence():
    rec = selfanswer._flat("Sightline built with PyTorch and ONNX. Intern at Northwind Credit Union.")
    ok = lambda **a: selfanswer.supported({"kind": "answer", **a}, rec)
    assert not ok(value="NeurIPS", evidence="absent from record")          # a made-up fact
    assert not ok(value="NeurIPS", evidence="published at NeurIPS 2025")   # evidence that isn't there
    assert ok(value="No", evidence="absent from record")
    assert ok(value="Yes", evidence="Sightline built with PyTorch")
    assert selfanswer.supported({"kind": "needs_you", "value": ""}, rec)
    assert selfanswer.EEO.search("Do you identify as Hispanic/Latino?") and not selfanswer.EEO.search("Security+ certification?")


def test_choose():
    assert choose("Yes", ["Yes, I will require sponsorship", "No, I will not"]) == "Yes, I will require sponsorship"
    assert choose("decline", ["Yes", "No", "I don't wish to answer"]) == "I don't wish to answer"
    assert choose("", ["NeurIPS", "ICML", "Other"]) is None and choose("  ", ["Yes", "No"]) is None


def test_filters():
    t = targets()
    keep, *_ = evaluate({"title": "Senior ML Engineer", "terms": ["Summer 2027"], "locations": ["Toronto, ON"], "category": "AI/ML/Data", "company": "X"}, t)
    assert not keep
    keep, score, _ = evaluate({"title": "Computer Vision Intern", "terms": ["Summer 2027"], "locations": ["Waterloo, ON"], "category": "AI/ML/Data", "company": "X", "url": "https://jobs.lever.co/x/1"}, t)
    assert keep and score > 15
    assert page_blockers("Candidates must be a U.S. citizen.", {"United States"})
    assert page_blockers("This role is subject to ITAR.", {"United States"})
    assert not page_blockers("We do not discriminate on the basis of veteran or military status.", {"United States"})
    assert page_blockers("Required: currently enrolled in a Doctorate Degree program in Computer Science.", {"United States"})
    assert page_blockers("We are looking for current MS/PhD students.", {"Canada"})
    assert not page_blockers("Currently pursuing a Bachelor's, Master's or PhD degree in CS. PhD preferred.", {"Canada"})
    for title, keep in (("Software Engineer Graduate Intern", False), ("Undergraduate Software Intern", True), ("Postdoctoral Fellow", False)):
        k, *_ = evaluate({"title": title, "terms": ["Summer 2027"], "locations": ["Toronto, ON"], "category": "Software Engineering", "company": "X"}, t)
        assert k == keep, title


def test_recency():
    import time
    t = targets()
    base = {"title": "Machine Learning Intern", "terms": ["Summer 2027"], "locations": ["Toronto, ON"], "category": "AI/ML/Data", "company": "X"}
    day = 86400
    s = [evaluate({**base, "posted": time.time() - d * day}, t)[1] for d in (0, 3, 7, 14, 60)]
    assert s == sorted(s, reverse=True) and s[0] - s[-1] >= 9      # newer always ranks higher, by a lot
    assert abs((s[0] - s[2]) - 5) < 0.2                              # half the boost is gone after a week


def test_prompt_cache_blocks():
    b = llm.system_blocks(["rules + profile + résumé", "saved answers"], cache=True)
    assert [x["text"] for x in b] == ["rules + profile + résumé", "saved answers"]
    assert all(x["cache_control"]["type"] == "ephemeral" for x in b)
    assert "cache_control" not in llm.system_blocks("one", cache=False)[0]
    from agent import navigator
    stable, saved = navigator._system()
    assert "SAVED ANSWERS (question" not in stable and saved.startswith("SAVED ANSWERS (question")


def test_codes():
    assert extract_code("Your security code", "paste this code into the application: Xk3fP9qR.") == "Xk3fP9qR"
    assert extract_code("Verify", "Your verification code is 482913") == "482913"
    # Honeywell's Oracle email: the job number in the subject is not the code
    assert extract_code("Honeywell Aerospace 127878 - Confirm your email", "Use this code: 109479 to continue.") == "109479"
    assert extract_code("Job 127878", "Enter 109479 to verify your email address.") == "109479"


def test_verify_links_same_site_only():
    from agent.gmail_codes import verify_link
    host = "acme.wd5.myworkdayjobs.com"
    mail = ('<p>Welcome! <a href="https://acme.wd5.myworkdayjobs.com/en-US/careers/activate/abc123?x=1&amp;y=2">Verify your account</a></p>'
            '<a href="https://acme.wd5.myworkdayjobs.com/careers/privacy">Privacy</a>'
            '<a href="https://evil.example.com/verify?token=1">Verify your account</a>'
            '<a href="http://acme.wd5.myworkdayjobs.com/careers/activate/insecure">Verify</a>')
    assert verify_link(mail, host) == "https://acme.wd5.myworkdayjobs.com/en-US/careers/activate/abc123?x=1&y=2"
    assert verify_link('<a href="https://evil.example.com/verify?token=1">Verify your account</a>', host) is None      # another site: ignored
    assert verify_link('<a href="https://acme.wd5.myworkdayjobs.com/careers/privacy">Privacy policy</a>', host) is None  # not a confirmation
    assert verify_link("Confirm here: https://careers-acme.icims.com/jobs/verify?hash=9f8e7d6c5b4a3f2e1d0c9b8a7f6e5d4c.", "careers-acme.icims.com").endswith("5d4c")


def test_tailor_only_reorders():
    doc = tailor.parse(tailor.MASTER.read_text())
    original = {b["tex"] for s in doc["sections"] for e in s["entries"] for b in e["bullets"]}
    out = tailor.render(doc, tailor.heuristic_choice(doc, "SQL data pipelines Python banking"))
    out_doc = tailor.parse(out)
    after = {b["tex"] for s in out_doc["sections"] for e in s["entries"] for b in e["bullets"]}
    assert after <= original          # nothing new was written


def test_master_resume_by_default():
    import tempfile
    real_data, real_master = tailor.DATA, tailor.master_pdf
    tailor.DATA = pathlib.Path(tempfile.mkdtemp())
    master = tailor.DATA / "master.pdf"
    master.write_bytes(b"%PDF")
    tailor.master_pdf = lambda: master
    try:
        assert tailor.tailor({"id": "j1", "title": "ML Intern"}, "PyTorch")[0] == master   # no Claude call, no rebuild
        assert tailor.resume_for("j1") == master
        out = tailor.DATA / "resumes" / "j1"
        out.mkdir(parents=True)
        (out / "resume.pdf").write_bytes(b"%PDF")      # a copy built automatically before: still not used
        assert tailor.resume_for("j1") == master and not tailor.is_tailored("j1")
        (out / "requested").touch()                    # you pressed "Tailor résumé"
        assert tailor.resume_for("j1") == out / "resume.pdf"
        tailor.use_master("j1")
        assert tailor.resume_for("j1") == master
    finally:
        tailor.DATA, tailor.master_pdf = real_data, real_master


def test_add_job_by_link():
    from agent import manual
    assert manual.company_from_url("https://job-boards.greenhouse.io/figma/jobs/123") == "Figma"
    assert manual.company_from_url("https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/job/x") == "Nvidia"
    assert manual.company_from_url("https://careers.shopify.com/jobs/abc") == "Shopify"
    ld = manual._jsonld('<script type="application/ld+json">{"@type":"JobPosting","title":"ML Intern","hiringOrganization":{"name":"Acme"},'
                        '"jobLocation":{"address":{"addressLocality":"Toronto","addressRegion":"ON","addressCountry":"CA"}}}</script>')
    assert ld["title"] == "ML Intern" and manual._ld_locations(ld) == ["Toronto, ON, CA"]
    assert manual._PLACE.findall("Location: Waterloo, ON. Hybrid.") == ["Waterloo, ON"]


def test_block_and_delete():
    import shutil, tempfile
    from agent import config
    tmp = pathlib.Path(tempfile.mkdtemp())
    (tmp / "config").mkdir()
    shutil.copy(config.ROOT / "config" / "targets.yaml", tmp / "config" / "targets.yaml")
    real_root, config.ROOT = config.ROOT, tmp
    try:
        config.block_company("Acme Corp")
        config.block_company("acme corp")                    # no duplicate
        t = config.targets()
        assert t["blocked_companies"] == ["Acme Corp"] and "# Category weight" in (tmp / "config" / "targets.yaml").read_text()
        job = {"title": "ML Intern", "terms": ["Summer 2027"], "locations": ["Toronto, ON"], "category": "AI/ML/Data"}
        assert evaluate({**job, "company": "ACME CORP"}, t)[2] == ["company blocked by you"]
        config.block_company("Acme Corp", on=False)
        assert not config.targets().get("blocked_companies") and evaluate({**job, "company": "Acme Corp"}, config.targets())[0]
    finally:
        config.ROOT = real_root
    real_data, db.DATA = db.DATA, tmp                         # a throwaway database
    try:
        with db.conn() as c:
            c.execute("INSERT INTO jobs(id,company,title,status) VALUES('j1','Acme','Intern','needs_you')")
            c.execute("INSERT INTO applications(job_id,status,screenshot) VALUES('j1','needs_you','j1.jpg')")
            c.execute("INSERT INTO questions(job_id,label,status) VALUES('j1','GPA?','open')")
        (tmp / "screenshots").mkdir()
        (tmp / "screenshots" / "j1.jpg").write_bytes(b"x")
        assert db.remove_jobs(["j1", "../evil"]) == 1
        with db.conn() as c:
            assert c.execute("SELECT status FROM jobs WHERE id='j1'").fetchone()[0] == "removed"   # kept as a marker: never scraped back
            assert not c.execute("SELECT 1 FROM applications").fetchone() and not c.execute("SELECT 1 FROM questions").fetchone()
        assert not (tmp / "screenshots" / "j1.jpg").exists()
    finally:
        db.DATA = real_data


def test_work_history_fields():
    from agent import history
    f = lambda key, label, hint="", type_="text", **kw: {"key": key, "label": label, "hint": hint, "type": type_, "required": True, **kw}
    fields = [
        f("a", "Job Title", "workExperience-12--jobTitle"), f("b", "Company", "workExperience-12--companyName"),
        f("c", "Location", "workExperience-12--location"), f("d", "I currently work here", "workExperience-12--currentlyWorkHere", "checkbox"),
        f("e", "From Month", "workExperience-12--startDate-dateSectionMonth-input"), f("g", "From Year", "workExperience-12--startDate-dateSectionYear-input"),
        f("h", "To Month", "workExperience-12--endDate-dateSectionMonth-input"), f("i", "To Year", "workExperience-12--endDate-dateSectionYear-input"),
        f("j", "Role Description", "workExperience-12--roleDescription", "textarea"),
        f("k", "Job Title", "workExperience-40--jobTitle"), f("l", "Company", "workExperience-40--companyName"),
        f("m", "School or University", "education-7--schoolName", "prompt"), f("n", "Degree", "education-7--degree", "listbox", options=["Select One", "Associate's Degree", "Bachelor's Degree", "PhD"]),
        f("o", "Field of Study", "education-7--fieldOfStudy", "prompt"), f("q", "To (Actual or Expected)", "education-7--lastYearAttended-dateSectionYear-input"),
        f("r", "City", "address--city"), f("s", "Phone Number", "phoneNumber--phoneNumber"), f("t", "Country Phone Code", "phoneNumber--countryPhoneCode", "prompt"),
        f("u", "Phone Extension", "phoneNumber--extension"), f("v", "How Did You Hear About Us?", "source--source", "prompt"),
    ]
    fields[-2]["required"] = False
    assert history.assign_entries(fields)["k"] == ("work", 2)        # a repeated label starts the next job
    plan = {s["key"]: s for s in build_plan(fields, CA_JOB)}
    v = lambda k: plan[k]["value"]
    assert v("a").startswith("Intern") and v("b") == "Northwind Credit Union" and v("c") == "Halifax, NS"
    assert plan["d"] == {**plan["d"], "action": "check", "value": False}
    assert (v("e"), v("g"), v("h"), v("i")) == ("07", "2025", "08", "2025")
    assert "pipeline" in v("j") and plan["j"]["source"] == "your work history"
    assert v("l") == "Voltaic Racing"                            # profile order: Voltaic second
    assert v("m") == "University of Waterloo" and v("n") == "Bachelor's Degree" and v("o") == "Software Engineering" and v("q") == "2030"
    assert v("r") == "Waterloo"                                       # outside a job block: where you live
    assert v("s") == "825-555-0142" and v("t") == "canada" and "Canada (+1)" in plan["t"]["alts"]
    assert "u" not in plan and "Job Boards" in plan["v"]["alts"]
    # a date typed as one box follows its placeholder
    one = {"key": "z", "label": "Start Date", "section": "Employment History", "type": "text", "placeholder": "MM/DD/YYYY", "required": True}
    assert build_plan([{"key": "y", "label": "Employer", "section": "Employment History", "type": "text", "required": True}, one], CA_JOB)[1]["value"] == "07/01/2025"



def test_workday_country_territory_phone_code():
    # General Motors' Workday says "Country / Territory Phone Code": it's the country-code picker, not the number,
    # and the Phone Number box beside it then wants the number without "+1".
    fields = [{"key": "t", "label": "Country / Territory Phone Code", "type": "prompt", "required": True},
              {"key": "s", "label": "Phone Number", "type": "tel", "required": True},
              {"key": "d", "label": "Phone Device Type", "type": "listbox", "required": True, "options": ["Select One", "Home", "Mobile"]}]
    plan = {s["key"]: s for s in build_plan(fields, CA_JOB)}
    assert plan["t"]["value"] == "canada" and "Canada (+1)" in plan["t"]["alts"]
    assert plan["s"]["value"] == "825-555-0142" and plan["d"]["value"] == "Mobile"
    assert build_plan([{"key": "p", "label": "Postal Code", "type": "text", "required": True}], CA_JOB)[0]["value"] != "+1"

def test_area_code_phone_picker():
    # Autodesk's Eightfold form: the picker lists "+1 825 Canada", "+1 403 Canada"...; the number box then takes 7 digits
    opts = ["+1 201 United States", "+1 204 Canada", "+1 403 Canada", "+1 587 Canada", "+1 780 Canada", "+1 825 Canada", "+1 825 United States", "+44 United Kingdom"]
    fields = [{"key": "cc", "label": "Phone", "type": "select", "required": True, "options": opts},
              {"key": "n", "label": "Phone number", "type": "tel", "required": True}]
    plan = {s["key"]: s for s in build_plan(fields, CA_JOB)}
    assert plan["cc"]["value"] == "+1 825 Canada" and plan["n"]["value"] == "5550142", plan


def test_french_work_authorization():
    # Autodesk asked both in French, with Oui / Non
    fields = [{"key": "a", "label": "Êtes-vous légalement autorisé(e) à travailler au Canada?", "type": "select", "required": True, "options": ["Sélectionner", "Oui", "Non"]},
              {"key": "s", "label": "Aurez-vous besoin d'un parrainage pour un visa de travail?", "type": "select", "required": True, "options": ["Oui", "Non"]}]
    plan = {s["key"]: s["value"] for s in build_plan(fields, CA_JOB)}
    assert plan == {"a": "Oui", "s": "Non"}, plan


def test_eightfold_page_points_to_its_hiring_system():
    # jobs.nvidia.com's Apply goes to Workday: Eightfold's job API says where
    class R:
        def __init__(self, d): self.d = d
        def json(self): return self.d
    class Client:
        def __init__(self, to): self.to, self.asked = to, []
        def get(self, url, params=None, **k): self.asked.append((url, params)); return R({"apply_redirect_url": self.to})
    wd = "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/US-CA-Santa-Clara/Intern_JR1/apply?source=Eightfold"
    c = Client(wd)
    assert scrape.eightfold_target("https://jobs.nvidia.com/careers/job/893397026185?domain=nvidia.com&hl=en", c) == \
        "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/US-CA-Santa-Clara/Intern_JR1"
    assert c.asked == [("https://jobs.nvidia.com/api/apply/v2/jobs/893397026185", {"domain": "nvidia.com"})]
    assert scrape.eightfold_target("https://jobs.autodesk.com/careers/job/1443154610714", Client("")) is None       # applies on Eightfold itself
    assert scrape.eightfold_target("https://boards.greenhouse.io/x/jobs/1", Client(wd)) is None                      # not an Eightfold page
    class H:
        def __init__(self, t): self.text = t
    page = '<a href="https://www.dreamworkhq.com/signup">Start for free</a><a href="https://canadiansolar.wd5.myworkdayjobs.com/CanadianSolar/job/Kitchener-ON/Data-Engineering-Intern_10001603">View original posting</a>'
    assert scrape.listing_target("https://www.dreamworkhq.com/job/5d91d970", type("D", (), {"get": lambda self, *a, **k: H(page)})()) == \
        "https://canadiansolar.wd5.myworkdayjobs.com/CanadianSolar/job/Kitchener-ON/Data-Engineering-Intern_10001603"


def test_us_spring_term_is_not_may_to_august():
    t = targets()
    job = {"title": "AI/ML Software Engineer Intern, Spring 2027", "company": "Falcomm", "terms": ["Spring 2027"], "locations": ["Atlanta, GA"], "posted": None, "source": "vanshb03"}
    keep, _, why = evaluate(job, t)
    assert not keep and "Jan–May" in why[0], why
    assert evaluate({**job, "locations": ["Toronto, ON"]}, t)[2] == [] or evaluate({**job, "locations": ["Toronto, ON"]}, t)[0]     # Canadian "Spring" is May–Aug
    assert "Jan–May" not in " ".join(evaluate({**job, "source": "waterlooworks"}, t)[2])


def test_abbreviated_term_length_in_title():
    t = {**targets(), "title_exclude": [r"\b(8|12|16)[- ]month"]}
    job = {"title": "Associate AI-Enablement Developer - 8 mth Coop", "company": "Euna", "terms": ["Summer 2027"], "locations": ["Ottawa, ON"], "posted": None}
    assert not evaluate(job, t)[0]


def test_long_work_term_on_the_job_page():
    assert page_blockers("This AI Engineer Co-op/Intern role is 8 or 12 months starting January 2027.", ["Canada"]) == "6+ month work term only (yours is 4 months)"
    assert page_blockers("Co-op term: 12 months.", ["Canada"])
    assert page_blockers("Must be available 20+ hrs/week for at least 6 months.", ["Canada"])                  # Wurl
    assert page_blockers("A 4-6 month co-op term.", ["Canada"]) is None
    assert page_blockers("A 4 or 8 month co-op term starting May 2027.", ["Canada"]) is None
    assert page_blockers("The duration of the internship is between three to twelve months.", ["Canada"]) is None     # ICAO: 4 months fits
    assert page_blockers("Requires 12 months of experience with Python. Summer internship.", ["Canada"]) is None


def test_completed_masters_required():
    assert page_blockers("Completed Master in Data Science and Analytics from University of Calgary.", ["Canada"]) == "Master's / PhD students only"
    assert page_blockers("Pursuing a bachelor's; candidates who completed a master's are also welcome.", ["Canada"]) is None
    assert page_blockers("Requirements: Pursuing a Master's or PhD in Computer Science.", ["United States"]) == "Master's / PhD students only"     # Medpace
    assert page_blockers("Currently enrolled in an accredited university, working on a Masters degree.", ["United States"]) == "Master's / PhD students only"


def test_winter_term_dates():
    q = "Students must be available January 2027 - April/May 2027 for a 4-month co-op."
    assert page_blockers(q, ["Canada"]) == "the term is January 2027 - April/May 2027 (yours is May–Aug 2027)"
    assert page_blockers("Terms: January 2027 - April 2027 or May 2027 - August 2027.", ["Canada"]) is None
    assert page_blockers("This role will begin in January 2027.", ["Canada"]) == "the term starts January 2027 (yours is May–Aug 2027)"
    assert page_blockers("This role will begin in May 2027.", ["Canada"]) is None


def test_graduation_window():
    lyft = "Candidates must have an expected graduation date between December 2027 and Summer 2028."
    assert page_blockers(lyft, ["Canada"]) == "for students graduating 2027–2028 (you graduate 2030)"
    assert page_blockers("Open to students graduating between 2028 and 2031.", ["Canada"]) is None


def test_us_job_without_sponsorship():
    aops = "Applicants must be legally authorized to work in the United States. We are unable to offer sponsorship, including STEM-OPT and H-1B."
    assert page_blockers(aops, ["United States"]) == "US job with no visa sponsorship (your profile needs it for the US)"
    assert page_blockers(aops, ["United States", "Canada"]) is None          # there's a Canadian location too
    assert page_blockers("We sponsor visas for interns.", ["United States"]) is None
    assert page_blockers("Candidates must not now or in the future require work visa sponsorship. J-1 holders are not eligible.", ["United States"])


def test_minimum_year_of_study_on_the_job_page():
    aim = "We're looking for 3rd year students and above (2+ years of CS education), available immediately."
    assert page_blockers(aim, ["Canada"], year=1) == "for 3rd year students and above (you're in year 1)"
    assert page_blockers(aim, ["Canada"], year=3) is None
    assert page_blockers("Must have completed at least third year of a CS degree.", ["Canada"], year=1)
    assert page_blockers("Open to 1st year and 3rd year students and above.", ["Canada"], year=1) is None
    assert page_blockers("Summer internship for students in any program.", ["Canada"], year=1) is None
    assert page_blockers("Class standing of sophomore or above (30 credits completed).", ["Canada"], year=1) == "for sophomore year students and above (you're in year 1)"
    assert page_blockers("Junior Developer Co-op: C++ and Python, Docker etc.", ["Canada"], year=1) is None


def test_precheck_reads_the_posting_before_chrome():
    from agent import chrome_run
    class R:
        status_code = 200
        def __init__(self, t): self.text = t
    class C:
        def __init__(self, t): self.t = t
        def get(self, *a, **k): return R(self.t)
    pad = "<p>" + "We build things with a great team. " * 10 + "</p>"
    job = {"id": "x-nojd", "url": "https://jobs.example.com/1", "locations": ["Toronto, ON"], "jd": "already"}
    phd = f"<html><script>var a=1</script><h1>Generative AI, PhD – Summer 2027</h1>{pad}<p>Currently enrolled in a PhD program.</p></html>"
    assert chrome_run.precheck(job, C(phd)) == "Master's / PhD students only"
    assert chrome_run.precheck(job, C(f"<p>Summer 2027 internship, 4 months.</p>{pad}")) is None
    assert chrome_run.precheck(job, C("<div id=root></div>")) is None            # a script-built page: can't tell
    assert chrome_run.precheck(job, C(f"<title>Data and Artificial Intelligence Winter Student | Meridian</title>{pad}<p>4-Month Term</p>")) == \
        "the posting is for a winter term (yours is May–Aug 2027)"
    assert chrome_run.precheck(job, C(f"<h1>Summer 2027 Intern</h1>{pad}<p>Winter is coming.</p>")) is None
    assert chrome_run.precheck(job, C(f"<h1>Software Development Co-op – Summer 2026</h1>{pad}")) == "the posting is for 2026 (yours is 2027)"
    assert chrome_run.precheck(job, C(f"<h1>Software Development 2026 Co-Op</h1>{pad}")) == "the posting is for 2026 (yours is 2027)"
    assert chrome_run.precheck(job, C(f"<h1>AI/ML Engineer Intern, Master's - Summer 2027</h1>{pad}")) == "Master's / PhD students only"
    ulti = '<html><body><div id="app"></div><script>US.Opportunity.OpportunityDetail({"Id":"8f","Title":"Software Developer Intern (Datahub)",' \
           '"Description":"<p>This is a 16-month internship from May 2027 to August 2028 for students in their 3rd year and above.</p>' + "We build things. " * 20 + '"});</script></body></html>'
    assert chrome_run.precheck(job, C(ulti)) == "for 3rd year students and above (you're in year 1)"
    assert chrome_run._greenhouse("https://epicgames.com/careers/jobs/6138140004?gh_jid=6138140004") == ("epicgames", "6138140004")
    assert chrome_run._greenhouse("https://job-boards.greenhouse.io/addepar1/jobs/8927575002") == ("addepar1", "8927575002")
    assert chrome_run._greenhouse("https://job-boards.greenhouse.io/embed/job_app?for=roblox&token=8386080") == ("roblox", "8386080")
    class GH(R):
        def json(self): return {"title": "Machine Learning Intern - Special Projects", "content": "&lt;p&gt;For current PhD students and recent PhD graduates.&lt;/p&gt;" + pad}
    epic = {**job, "url": "https://epicgames.com/careers/jobs/6138140004?gh_jid=6138140004"}
    assert chrome_run.precheck(epic, type("E", (), {"get": lambda self, u, **k: GH("")})()) == "Master's / PhD students only"
    ea = {**job, "url": "https://jobs.ea.com/en_US/careers/JobDetail/AI-ML-Software-Engineer-Intern-Summer-2027-8-Months-Masters-QVS/216234"}
    assert chrome_run.precheck(ea, C("")) == "6+ month work term only (yours is 4 months)"
    sc = {**job, "url": "https://jobs.scotiabank.com/job/Toronto-GAFE-InternCo-PEY-12-months-ON/608151217"}
    assert chrome_run.precheck(sc, C("")) == "6+ month work term only (yours is 4 months)"
    class Gone(R):
        status_code = 404
    assert chrome_run.precheck(job, type("G", (), {"get": lambda self, *a, **k: Gone("")})()) == "the posting is closed"
    class Moved(R):
        url = "https://job-boards.greenhouse.io/addepar1?error=true"
    assert chrome_run.precheck(job, type("M", (), {"get": lambda self, *a, **k: Moved(pad)})()) == "the posting is closed"
    class WD(R):
        def json(self): return {"jobPostingInfo": {"title": "2027 Summer Intern", "jobDescription": "<p>We are unable to sponsor visas, including H-1B and OPT.</p>" + pad}}
    asked = []
    wdj = {**job, "url": "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/US-CA-Santa-Clara/Intern_JR1", "locations": ["Santa Clara, CA"]}
    assert chrome_run.precheck(wdj, type("W", (), {"get": lambda self, u, **k: asked.append(u) or WD("")})()) == "US job with no visa sponsorship (your profile needs it for the US)"
    assert asked == ["https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite/job/US-CA-Santa-Clara/Intern_JR1"]
    class NF(R):
        def json(self): return {"result": None, "error": "not_found"}
    bam = {**job, "url": "https://birdseyeaccount.bamboohr.com/careers/290"}
    assert chrome_run.precheck(bam, type("B", (), {"get": lambda self, *a, **k: NF("")})()) == "the posting is closed"
    assert page_blockers("This is a temporary full time role for a minimum of 8 months.", ["Canada"])
    # Dover's page is built by scripts: its job API has the description
    class J(R):
        def json(self): return {"title": "ML Engineering Intern (Spring 2027)", "user_provided_description": "<p>This is a 16 month work term, May 2027 to Aug 2028.</p>" + pad}
    class CJ:
        asked = []
        def get(self, u, **k): self.asked.append(u); return J("")
    cj = CJ()
    dov = {**job, "url": "https://app.dover.io/apply/job/3fc01281-55eb-4a4c-a569-4d78c8ac7627"}
    assert chrome_run.precheck(dov, cj) == "6+ month work term only (yours is 4 months)"
    assert cj.asked == ["https://app.dover.io/api/v1/inbound/application-portal-job/3fc01281-55eb-4a4c-a569-4d78c8ac7627"]


def test_discipline_search_box_has_fallbacks():
    plan = build_plan([{"key": "d", "label": "Discipline", "type": "prompt", "required": True}], CA_JOB, use_llm=False)
    assert plan[0]["value"] == "Software Engineering" and plan[0]["alts"][0] == "Computer Science", plan


def test_snowflake_hours_and_recent_work():
    fields = [{"key": "h", "label": "How many hours per week are you able to work?", "type": "text", "required": True},
              {"key": "w", "label": "Where have you most recently worked?", "type": "text", "required": True}]
    plan = {s["key"]: s.get("value") for s in build_plan(fields, CA_JOB, use_llm=False)}
    assert plan["h"] == "40" and plan["w"] == "Mathnasium Riverside", plan          # ended Aug 2026, the latest; not the first listed


def test_vault():
    import tempfile
    from agent import vault
    chain = {}
    real = (db.DATA, vault.keychain_get, vault.keychain_set, vault.keychain_delete)
    db.DATA = pathlib.Path(tempfile.mkdtemp())
    vault.keychain_get, vault.keychain_set, vault.keychain_delete = chain.get, chain.__setitem__, lambda h: chain.pop(h, None)
    try:
        pw = vault.new_password()
        assert len(pw) == 18 and any(c.isupper() for c in pw) and any(c.isdigit() for c in pw) and any(c in "!@#%*" for c in pw)
        host = "acme.wd5.myworkdayjobs.com"
        a = vault.credentials("https://Acme.wd5.myworkdayjobs.com/careers/job/1")
        assert a["new"] and a["email"].endswith("@gmail.com") and chain[host] == a["password"]
        assert vault.credentials(host)["password"] == a["password"]            # the same one every time
        vault.mark(host, "active")
        assert vault.credentials(host)["new"] is False
        with db.conn() as c:                                                   # the database never holds a password
            assert a["password"] not in " ".join(map(str, c.execute("SELECT * FROM accounts").fetchone()))
        assert "blocked" in vault.credentials("accounts.google.com") and "blocked" in vault.credentials("login.microsoftonline.com")
        t0 = vault.targets
        try:                       # a company's own careers site: only with accounts.other_sites on
            vault.targets = lambda: {**t0(), "accounts": {"create": True, "other_sites": False}}
            assert "blocked" in vault.credentials("www.tesla.com")
            vault.targets = lambda: {**t0(), "accounts": {"create": True, "other_sites": True}}
            assert vault.allowed("www.tesla.com")[0] and not vault.allowed("accounts.google.com")[0]
        finally:
            vault.targets = t0
        vault.mark("old.icims.com", "exists")
        assert "already exists" in vault.credentials("old.icims.com")["blocked"]
        assert vault.same_site(host, host) and not vault.same_site(host, "evil.wd5.myworkdayjobs.com") and not vault.same_site(host, "evil.com")
        vault.forget(host)
        assert host not in chain and not vault._row(host)
    finally:
        db.DATA, vault.keychain_get, vault.keychain_set, vault.keychain_delete = real


def test_learning():
    import tempfile
    real = (db.DATA, db.job_answer_get, learn.get)
    db.DATA = pathlib.Path(tempfile.mkdtemp())
    try:
        with db.conn() as c:
            for j in ("w1", "w2", "g1"):
                c.execute("INSERT INTO jobs(id,company,title,ats,url) VALUES(?,?,?,?,?)", (j, "Co " + j, "Intern", "workday" if j[0] == "w" else "greenhouse", "https://x/" + j))
        w1, w2, g1 = db.get_job("w1"), db.get_job("w2"), db.get_job("g1")
        seen = lambda **kw: {"type": "prompt", "planned": None, "same": False, **kw}
        hear = seen(label="How Did You Hear About Us?", value="Career Websites")
        learn.record(w1, "", [hear, seen(label="First Name", type="text", value="Alex", planned="profile", same=True),          # a rule's own value: not kept
                              seen(label="Gender", type="listbox", value="Male"), seen(label="Password", type="text", value="hunter2"),
                              seen(label="Why us?", type="textarea", value="Because " * 30),
                              seen(label="Job Title", hint="workExperience-1--jobTitle", type="text", value="Intern")])
        with db.conn() as c:
            kept = {r["label"] for r in c.execute("SELECT label FROM job_answers WHERE job_id='w1'")}
        assert kept == {"How Did You Hear About Us?", "Gender", "Why us?"}          # no password, no rule value, no work-history field
        assert _learn_get(w2, "How Did You Hear About Us?") is None                # one sighting is never a rule
        learn.record(w2, "", [hear, seen(label="Gender", type="listbox", value="Male"), seen(label="Why us?", type="textarea", value="Because " * 30)])
        assert _learn_get(w1, "How Did You Hear About Us?") == "Career Websites"   # two jobs agreed
        assert _learn_get(g1, "How Did You Hear About Us?") is None                # ...on Workday only
        assert _learn_get(w1, "Gender") is None and _learn_get(w1, "Why us?") is None   # your profile's call / long text
        learn.record(w1, "", [seen(label="How Did You Hear About Us?", value="LinkedIn")])
        assert _learn_get(w2, "How Did You Hear About Us?") is None                # a different pick starts the count again
    finally:
        db.DATA, db.job_answer_get, learn.get = real


def test_regions():
    assert countries(["NYC"]) == {"United States"} and countries(["London, ON"]) == {"Canada"}
    assert countries(["London, UK"]) == {"Europe"} and countries(["Amsterdam, NL"]) == {"Europe"}
    assert countries(["St. John's, NL"]) == {"Canada"} and countries(["Nairobi, Kenya"]) == {"Other"}
    assert countries(["Dubai, United Arab Emirates"]) == {"Gulf"} and countries(["Riyadh, SA"]) == {"Gulf"}
    assert countries(["Singapore"]) == {"Singapore"} and countries(["Hong Kong SAR"]) == {"Hong Kong"}
    assert countries(["Bangalore, IN"]) == {"Asia"} and countries(["Indianapolis, IN"]) == {"United States"}
    assert countries(["Lima, Peru"]) == {"Latin America"} and countries(["Lima, OH"]) == {"United States"}
    assert countries(["Albuquerque, New Mexico"]) == {"United States"} and countries(["Mexico City"]) == {"Latin America"}
    t = targets()
    job = {"title": "Software Engineer Intern", "terms": ["Summer 2027"], "company": "X", "category": "Software"}
    assert not evaluate({**job, "locations": ["Nairobi, Kenya"]}, t)[0]        # elsewhere: dropped
    sg = {**job, "locations": ["Singapore"]}
    assert evaluate(sg, t)[0] and needs_review(sg, t)                           # Singapore: kept, approve first
    assert not evaluate({**sg, "jd": "Fluency in English and Mandarin is required."}, t)[0]
    assert evaluate({**sg, "jd": "Fluent English. Mandarin is a plus."}, t)[0]
    eu = {**job, "locations": ["Remote in UK"]}
    assert evaluate(eu, t)[0] and needs_review(eu, t)                           # Europe: kept, but approve first
    assert not needs_review({**job, "locations": ["Toronto, ON", "London, UK"]}, t)


def test_work_auth_outside_canada_us():
    assert plan_for("Are you legally authorized to work in the country where this job is located?", job=EU_JOB)["value"] == "No"
    assert plan_for("Will you now or in the future require sponsorship?", job=EU_JOB)["value"] == "Yes"


def test_languages():
    from agent.score import language_blocker
    assert language_blocker("Requirements: fluency in English and Mandarin is required.") == "requires Chinese"
    assert language_blocker("Applicants should hold JLPT N2.") == "requires Japanese"
    assert language_blocker("Fluent French and English required.") is None   # French is in your profile
    assert language_blocker("Build native iOS apps with Swift. Strong communication skills.") is None
    assert language_blocker("软件工程实习生 - 计算机视觉") == "posting is written in Chinese"


def test_defence_and_github():
    t = targets()
    job = {"title": "Software Engineer Intern", "terms": ["Summer 2027"], "locations": ["Toronto, ON"], "category": "Software"}
    assert not evaluate({**job, "company": "Shield AI"}, t)[0]
    assert not evaluate({**job, "company": "GM", "title": "Intern, Defense Systems"}, t)[0]
    assert evaluate({**job, "company": "Alaska Airlines", "title": "Cybersecurity Threat Defense Intern"}, t)[0]
    assert evaluate({**job, "company": "Leonardo.Ai"}, t)[0]
    site = {"key": "w", "label": "Website / Portfolio", "type": "text", "required": False}
    gh = {"key": "g", "label": "GitHub URL", "type": "text", "required": False}
    alone = build_plan([dict(site)], CA_JOB)
    assert alone and alone[0]["value"].startswith("https://github.com")          # no GitHub field: use it here
    both = {s["key"]: s for s in build_plan([dict(site), dict(gh)], CA_JOB)}
    assert "w" not in both and both["g"]["value"].startswith("https://github.com")  # has one: don't repeat it


def test_hiring_systems_named():
    from agent.score import ats_of
    assert ats_of("https://egup.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX/job/1") == "oracle"
    assert ats_of("https://qualcomm.eightfold.ai/careers/job/446722005254") == "eightfold"
    assert ats_of("https://recruiting.paylocity.com/Recruiting/Jobs/Details/4646257") == "paylocity"
    assert ats_of("https://nvidia.wd5.myworkdayjobs.com/x/job/1") == "workday"


def test_waterlooworks_postings():
    import tempfile, time
    from agent import waterlooworks as ww
    assert ww.ww_terms({"terms": ["Summer 2027", "Spring 2027", "Fall 2027"]}) == ["2027 - Spring", "2027 - Fall"]   # UW's Spring term is May-August
    soon = time.strftime("%b %d, %Y 11:59 PM", time.localtime(time.time() + 2 * 86400))
    late = time.strftime("%b %d, %Y 11:59 PM", time.localtime(time.time() + 30 * 86400))
    gone = time.strftime("%b %d, %Y 11:59 PM", time.localtime(time.time() - 2 * 86400))
    def post(pid, title, how, to, level="Junior, Intermediate", deadline=late, duration="4 month work term", org="Acme"):
        return {"id": pid, "term": "2027 - Spring", "title": title, "organization": org, "city": "Toronto", "level": level, "deadline": deadline,
                "fields": {"Application Delivery": "Apply direct by " + how, ("If By Email, Send To" if how == "email" else "If By Website, Go To"): to,
                           "Job - City": "Toronto", "Job - Province/State": "Ontario", "Job - Country": "Canada", "Work Term Duration": duration,
                           "Job Summary": "Build ML tools.", "Required Skills": "Python"}}
    real = db.DATA
    db.DATA = pathlib.Path(tempfile.mkdtemp())
    try:
        with db.conn() as c:
            c.execute("INSERT INTO jobs(id,company,title,url,ats,status,source) VALUES('s-1','Dup Co','ML Intern','https://jobs.lever.co/dup/abc/apply','lever','queued','simplify')")
        r = ww.import_postings([
            post("1", "Machine Learning Co-op", "website", "https://job-boards.greenhouse.io/acme/jobs/1?utm_source=uw"),
            post("2", "Software Developer Co-op", "email", "Send to hr@acme.example with your transcript"),
            post("3", "Software Developer Co-op (8 Month)", "website", "https://acme.example/3"),
            post("4", "Firmware Co-op", "website", "https://acme.example/4", duration="8 month consecutive work term required"),
            post("5", "ML Intern", "website", "https://jobs.lever.co/dup/abc", org="Dup Co"),
            post("6", "Data Co-op", "website", "https://acme.example/6", deadline=gone),
            post("7", "Vision Co-op", "website", "https://acme.example/7", level="Intermediate, Senior", deadline=soon),
        ])
        assert (r["added"], r["queued"], r["email"], r["filtered"], r["duplicates"]) == (6, 2, 1, 3, 1), r
        j1, j2, j7 = db.get_job("ww-1"), db.get_job("ww-2"), db.get_job("ww-7")
        assert j1["status"] == "queued" and j1["ats"] == "greenhouse" and j1["url"].endswith("/jobs/1") and j1["terms"] == ["Spring 2027"]
        assert j1["locations"] == ["Toronto, Ontario, Canada"] and "Build ML tools." in j1["jd"] and "+8 WaterlooWorks" in j1["reasons"]
        assert j2["status"] == "new" and j2["ats"] == "email" and "hr@acme.example" in j2["note"]       # yours to send
        assert db.get_job("ww-3")["status"] == db.get_job("ww-4")["status"] == db.get_job("ww-6")["status"] == "filtered"
        assert "deadline passed" in db.get_job("ww-6")["reasons"]
        assert db.get_job("ww-5") is None and "WaterlooWorks" in db.get_job("s-1")["note"]                # already queued from another list
        assert "-4 asks for Intermediate, Senior" in j7["reasons"] and "+6 due in" in j7["reasons"]
        assert sorted(ww.known()) == ["1", "2", "3", "4", "6", "7"]
        # read from the table only (its details couldn't be opened): kept for you to look at, not judged on a bare city
        ww.import_postings([{"id": "8", "term": "2027 - Spring", "title": "AI Development Student", "organization": "Irving", "city": "Saint John", "level": "Junior", "deadline": late}])
        j8 = db.get_job("ww-8")
        assert j8["status"] == "new" and j8["ats"] == "waterlooworks" and j8["locations"] == [] and "8" not in ww.known()
        # ...and completed when the extension reads the posting itself
        ww.import_postings([post("8", "AI Development Student", "website", "https://irving.example/8", org="Irving")])
        j8 = db.get_job("ww-8")
        assert j8["status"] == "queued" and j8["url"] == "https://irving.example/8" and "8" in ww.known()
        again = ww.import_postings([post("1", "Machine Learning Co-op", "website", "https://job-boards.greenhouse.io/acme/jobs/1")])
        assert again["added"] == 0                                                                          # nothing is added twice
    finally:
        db.DATA = real


def test_degree_level_and_disability_wording():
    # Greenhouse (SharkNinja): "currently pursuing" used to answer "Yes"; "major life activities" used to answer the major
    q = "What degree level are you currently pursuing, or have you most recently completed?"
    assert plan_for(q, "combobox", ("High School", "Associate's", "Bachelor's", "Master's", "No degree"))["value"] == "Bachelor's"
    d = ("Do you have a disability or chronic condition (physical, visual, auditory, cognitive, mental, emotional, or other) that substantially "
         "limits one or more of your major life activities, including mobility, communication (seeing, hearing, speaking), and learning?")
    assert plan_for(d, "combobox", ("Yes", "No", "I do not want to answer"))["value"] == "I do not want to answer"
    assert plan_for("Are you currently pursuing a degree?")["value"] == "Yes"
    assert plan_for("Major", "text", None)["value"] == plan_for("Field of study", "text", None)["value"]


def test_source_parsing():
    cell = "[![Apply](https://img.shields.io/badge/-Apply-blue)](https://acme.wd5.myworkdayjobs.com/x/job/1)"
    assert sources._url(cell) == "https://acme.wd5.myworkdayjobs.com/x/job/1"
    assert sources._terms("ML Intern (Summer 2027)") == ["Summer 2027"] and sources._terms("ML Intern") == ["N/A"]
    assert sources._job("x", "Acme", "Intern", "https://a.b/1", [], None, "t")["locations"] == ["(location not listed)"]
    assert scrape.clean_url("https://a.b/j/?utm_source=Simplify&ref=Simplify&gh_jid=7") == "https://a.b/j?gh_jid=7"
    assert scrape.clean_url("https://jobs.smartrecruiters.com/RenesasElectronics/744000162784555-firmware-engineer-intern?oga=true") == "https://jobs.smartrecruiters.com/RenesasElectronics/744000162784555?oga=true"
    assert scrape.clean_url("https://jobs.dover.com/peripheral/1ef74a94-ed4a-44b8-a08a-cc6620000000") == "https://app.dover.io/apply/job/1ef74a94-ed4a-44b8-a08a-cc6620000000"
    assert scrape.clean_url("https://apply.workable.com/falcomm/j/64D0E86EFE/") == scrape.clean_url("https://apply.workable.com/j/64D0E86EFE") == "https://apply.workable.com/j/64D0E86EFE"
    assert scrape._same("Acme", "SWE Intern - Summer 2027") == scrape._same("ACME", "SWE Intern")
    # hiring-system IDs in place of a company name fall back to the company's domain
    assert sources.dreamwork_company({"company": "Fa Evmr Saasfaprod1", "companyDomain": "nokia.com"}) == "Nokia"
    assert sources.dreamwork_company({"company": "Grab", "companyDomain": "grab.com"}) == "Grab"


def test_blended_queue_looks_and_issues():
    """Blended only hands out Greenhouse/Lever/Ashby/Workday jobs; Claude gets claude.looks looks per
    job in total, each one recorded for the nightly fixer, and a page with no look left is recorded too."""
    import tempfile
    from agent import navigator, server
    tmp = pathlib.Path(tempfile.mkdtemp())
    (tmp / "screenshots").mkdir()
    real = (db.DATA, server.DATA)
    db.DATA = server.DATA = tmp
    try:
        with db.conn() as c:
            HOSTS = {"icims": "https://careers-x.icims.com/jobs/", "greenhouse": "https://boards.greenhouse.io/x/jobs/", "workday": "https://x.wd5.myworkdayjobs.com/c/job/"}
            for jid, ats, prio in (("ic", "icims", 9), ("gh", "greenhouse", 5), ("wd", "workday", 1)):
                c.execute("INSERT INTO jobs(id,company,title,url,ats,locations,terms,status,source,priority,posted,score,created,updated) "
                          "VALUES(?,?,?,?,?,'[]','[]','queued','manual',?,1,1,1,1)", (jid, "Co " + jid, "Intern", HOSTS[ats] + jid, ats, prio))
        assert server.next_job()["job"]["id"] == "gh"            # iCIMS ranks first but isn't Blended's
        nowd = server.next_job(skip="workday")                    # "Blended, no Workday" never takes the Workday job
        assert nowd["job"] is None and "Workday" not in nowd["reason"], nowd
        assert server.next_job()["job"]["id"] == "wd"
        assert server.next_job()["job"] is None
        assert server.status()["looks"] == {"greenhouse": 1, "lever": 1, "ashby": 1, "workday": 3}

        page = {"url": "https://x/gh/apply", "title": "Apply", "errors": ["Pick a school"],
                "elements": [{"id": "e1", "kind": "dropdown", "label": "School", "value": "", "required": True}]}
        calls = []
        real_nav, real_avail = navigator.next_steps, llm.available
        navigator.next_steps = lambda job, page, hist, shot: calls.append(job["id"]) or {
            "status": "continue", "progress": "", "reason": "school", "actions": [{"op": "select", "id": "e1", "value": "University of Waterloo"}], "asks": [],
            "issue": {"summary": "School dropdown is a typeahead the rules don't open", "fields": ["School"], "widget": "typeahead",
                      "cause": "no listbox until typing", "rule_fix": "type, then pick the option"}}
        llm.available = lambda: True
        try:
            out = server.navigate(server.NavIn(job_id="gh", page=page))
            assert calls == ["gh"] and out["actions"] and "issue" not in out
            again = server.navigate(server.NavIn(job_id="gh", page=page))     # its one look is used: no Claude call
            assert calls == ["gh"] and again["status"] == "needs_you" and again["recorded"]
            server.navigate(server.NavIn(job_id="ic", page=page))             # other systems: never a look
            assert calls == ["gh"]
            server.navigate(server.NavIn(job_id="wd", page=page, record_only=True))
            assert calls == ["gh"]
        finally:
            navigator.next_steps, llm.available = real_nav, real_avail
        with db.conn() as c:
            rows = c.execute("SELECT job_id, source, summary FROM issues ORDER BY id").fetchall()
        assert [(r[0], r[1]) for r in rows] == [("gh", "claude"), ("gh", "rules"), ("ic", "rules"), ("wd", "rules")]
        assert "typeahead" in rows[0][2] and "1 required field(s) still empty" in rows[1][2]
        from agent import fixer
        assert fixer.report(1)["summary"]["issues_recorded"] == 4    # kept for the nightly fixer, whatever happens to the job
    finally:
        db.DATA, server.DATA = real


def test_job_tables_share_one_order():
    """Today's queue and Support's list rank jobs the same way, with the score reasons on both:
    a WaterlooWorks posting that scores highest is first on both, not tacked on after the rest."""
    import tempfile
    from agent import server
    tmp = pathlib.Path(tempfile.mkdtemp())
    real = (db.DATA, server.DATA)
    db.DATA = server.DATA = tmp
    try:
        with db.conn() as c:
            for jid, ats, src, score in (("t-gh", "greenhouse", "simplify", 20), ("t-ww", "waterlooworks", "waterlooworks", 30),
                                         ("t-ic", "icims", "simplify", 25), ("t-wd", "workday", "simplify", 10)):
                c.execute("INSERT INTO jobs(id,company,title,url,ats,locations,terms,status,source,posted,score,reasons,created,updated) "
                          "VALUES(?,?,?,?,?,'[]','[]','queued',?,1,?,'+5 why',1,1)", (jid, "Co " + jid, "Intern", f"https://x/{jid}", ats, src, score))
        today = [x["id"] for x in server.dashboard_data()["queue"]]
        everything = server.support_jobs("all")["jobs"]
        assert today == ["t-ww", "t-gh", "t-wd"]
        assert [x["id"] for x in everything] == ["t-ww", "t-ic", "t-gh", "t-wd"]
        assert [x["id"] for x in server.support_jobs("other")["jobs"]] == ["t-ww", "t-ic"]
        assert all(x["reasons"] == "+5 why" and "tailored" in x for x in everything)
    finally:
        db.DATA, server.DATA = real


def test_i_applied_is_dated_and_counted_apart():
    """"I applied" on a job you did yourself gets a dated History row counted as yours, not the
    agent's (so it doesn't use up the daily cap); on a form the agent filled, it stays the agent's.
    Jobs marked applied before this get dated by the backfill. Cover letters save under the company."""
    import tempfile
    from agent import server
    tmp = pathlib.Path(tempfile.mkdtemp())
    real = (db.DATA, server.DATA)
    db.DATA = server.DATA = tmp
    try:
        with db.conn() as c:
            for jid in ("y-sup", "y-ready", "y-old"):
                c.execute("INSERT INTO jobs(id,company,title,url,ats,locations,terms,status,source,score,created,updated) "
                          "VALUES(?,?,?,?,'icims','[]','[]',?,'simplify',1,1,?)", (jid, "Acme, Inc.", "Intern", f"https://x/{jid}",
                                                                                 "applied" if jid == "y-old" else "queued", db.now() - 60))
            c.execute("INSERT INTO applications(job_id,started,finished,mode,status) VALUES('y-ready',1,1,'blended','ready')")
        db._migrated.clear()
        with db.conn() as c:                                     # the backfill dates the old one by its click
            assert c.execute("SELECT mode, status, finished FROM applications WHERE job_id='y-old'").fetchone()[:] == ("yourself", "applied", db.now() - 60)
        server.job_status("y-sup", server.JobStatusIn(status="applied"))
        server.job_status("y-sup", server.JobStatusIn(status="applied"))       # a second click doesn't count twice
        server.job_status("y-ready", server.JobStatusIn(status="applied"))
        rows = {r["job_id"]: r for r in server.history()["rows"]}
        assert rows["y-sup"]["mode"] == "yourself" and rows["y-sup"]["finished"] and rows["y-ready"]["mode"] == "blended"
        assert server.status()["today"] == 1 and server.status()["you_today"] == 2
        (tmp / "resumes" / "y-sup" / "cover").mkdir(parents=True)
        (tmp / "resumes" / "y-sup" / "cover" / "resume.pdf").write_bytes(b"%PDF-1.4")
        r = server.job_file("y-sup", "cover", t=server.TOKEN, dl=1)
        assert r.headers["content-disposition"] == 'attachment; filename="Acme_Inc_Cover_Letter.pdf"'
    finally:
        db.DATA, server.DATA = real
        db._migrated.clear()


def test_support_fill_and_2031():
    """Support's fill: rules only (no Claude even with written answers on), nothing queued; the
    2031 variant answers graduation questions with 2031."""
    import tempfile
    from agent import server
    tmp = pathlib.Path(tempfile.mkdtemp())
    real = db.DATA
    db.DATA = tmp
    try:
        fields = [{"key": "a", "label": "First name", "type": "text", "required": True},
                  {"key": "b", "label": "Why do you want to work here?", "type": "textarea", "required": True},
                  {"key": "c", "label": "Expected graduation year", "type": "text", "required": True}]
        out = server.plan(server.PlanIn(job_id="m-x", url="https://careers.example.com/apply", fields=fields, support=True, variant="2031"))
        by = {s["key"]: s for s in out["plan"]}
        assert by["a"]["value"] == "Alex" and by["c"]["value"] == "2031" and by["b"]["action"] == "ask"
        with db.conn() as c:
            assert not c.execute("SELECT 1 FROM jobs").fetchone() and not c.execute("SELECT 1 FROM questions").fetchone()
        assert build_plan([fields[2]], US_JOB)[0]["value"] == str(__import__("agent.config").config.profile()["education"]["graduation_year"])
    finally:
        db.DATA = real
    from agent import support
    assert "{Expected 2031}" in tailor.variant_tex("2031") and "{Expected 2031}" not in tailor.variant_tex("regular")
    ents = support.entries("2031")
    assert any(e["name"] == "University of Waterloo" and e["end"] == "April 2031" for e in ents)
    assert any(e["section"] == "Projects" for e in ents) and all(e["bullets"] for e in ents)
    assert not any("\\" in b for e in ents for b in e["bullets"])    # no LaTeX left in what you paste


def test_choose_keeps_the_year():
    assert choose("Spring 2030", ["Spring 2027", "Spring 2028", "Fall 2028"]) is None
    assert choose("April 2030", ["April 2030", "May 2030"]) == "April 2030"
    assert choose("Summer 2027", ["Summer 2027 (May-Aug)", "Fall 2027"]) == "Summer 2027 (May-Aug)"
    assert choose("University of Waterloo", ["Academy of Art University", "Arizona State University"]) is None


def test_greenhouse_wording_and_entries():
    from agent import llm
    real = llm.available
    llm.available = lambda: False
    try:
        L = [("Do you currently have legal US work authorization?", "select", ["Yes", "No"], None, "No"),
             ("Are you currently enrolled in an accredited university, or recent graduate as of May 2026?", "select", ["Yes", "No"], None, "Yes"),
             ("Will you require CPT Authorization from your school to work as an intern?", "select", ["Yes", "No"], None, "No"),
             ("Will you require CPT (Curricular Practical Training) work authorization from your school?", "select", ["Yes", "No"], None, "No"),
             ("Will you now or in the future require visa sponsorship? (EX: current F-1/OPT/CPT student, H-1B)", "select", ["Yes", "No"], None, "Yes"),
             ("This is an onsite position at our State College office. Are you able to relocate?", "select", ["Yes", "No"], None, "Yes"),
             ("Are you projected to graduate between May 2026 and December 2029?", "select", ["Yes", "No"], None, "No"),
             ("What year did you complete your undergrad? (If no degree, please write N/A)", "select", ["2029", "2030"], None, "2030"),
             ("Province or Territory", "select", ["Alberta", "Ontario"], None, "Ontario"),
             ("Start date year", "number", [], "start-year--0", "2026"),
             ("End date year", "number", [], "end-year--0", "2030"),
             ("Company name", "text", [], "company-name-0", "Northwind Credit Union")]
        fields = [{"key": f"k{i}", "label": l, "type": t, "options": o, "required": True, "hint": h} for i, (l, t, o, h, _) in enumerate(L)]
        got = {s["key"]: s.get("value") for s in build_plan(fields, {"id": "t", "title": "Intern", "company": "X", "locations": ["New York, NY"]}, use_llm=False)}
        for i, (l, *_, want) in enumerate(L):
            assert got.get(f"k{i}") == want, (l, got.get(f"k{i}"), want)
    finally:
        llm.available = real


def test_start_date_in_office_is_a_date():
    assert plan_for("Ideal start date in office", "text", None)["value"] == "May 2027"
    assert plan_for("Are you able to work in-office 3 days a week?")["value"] == "Yes"


def test_resume_only_experience():
    """profile.yaml -> experience_policy: resume_only: nowhere else worked, nothing else done."""
    no = ["Have you previously been employed with Intermountain Health, SelectHealth?",
          "As we are majority owned by Tencent, we would like to know if you have worked for Tencent or an affiliate.",
          "Have you submitted a research paper about Machine Learning or AI to a conference or journal?",
          "Are you currently conducting research related to the subject matter of this role?"]
    for l in no:
        assert plan_for(l)["value"] == "No", l
    assert plan_for("Do you plan to continue working for other employers during your contract at Zoox?", "textarea", None)["value"] == "No"
    assert plan_for("Have you previously been employed at Affirm?", "radio",
                    ["I have previously been employed at Affirm", "I have not previously been employed at Affirm"])["value"] == "I have not previously been employed at Affirm"
    # a skill, or experience by length, isn't this rule's: those still go to the record / to you
    assert plan_for("Have you worked with Python?")["action"] == "ask"
    assert plan_for("Have you worked at least 2 years in industry?")["action"] == "ask"
    from agent import answers
    assert "RÉSUMÉ-ONLY" in answers.record_rule() and "RÉSUMÉ-ONLY" not in answers.record_rule({})


def test_essays_go_to_stuck_and_tick_boxes_group():
    """Writing never reaches "Questions for you": the job is Stuck as "needs essay". The same tick box on
    several forms is one card, and one answer does them all. Questions on jobs that moved on are closed."""
    import tempfile
    from agent import answers, server
    tmp = pathlib.Path(tempfile.mkdtemp())
    real = (db.DATA, server.DATA)
    db.DATA = server.DATA = tmp
    try:
        assert answers.is_essay("Why do you want to work at Leland?", "textarea")
        assert answers.is_essay("In your own words, what do you want to get out of the AddeU Internship Program? (150 words max)", "textarea")
        assert answers.is_essay("Can you tell me a little bit about yourself?", "textarea")
        assert not answers.is_essay("Please list the state that you permanently reside in", "textarea")
        assert not answers.is_essay("Describe your experience implementing CV models", "combobox")     # a list to pick from
        assert not answers.is_essay("If so, please explain", "text") and not answers.is_essay("Please describe any need for a reasonable accommodation", "text")
        q = "Are you bound by any contract that could restrict your ability to carry out the job?"
        with db.conn() as c:
            for jid, st, note in (("a", "needs_you", "2 question(s) waiting for you in the dashboard; the rest is filled"),
                                  ("b", "needs_you", "1 question(s) waiting for you in the dashboard; the rest is filled"),
                                  ("c", "needs_you", "the rules couldn't finish this page; recorded for the nightly fixer"),
                                  ("d", "applied", ""), ("r", "ready", "filled")):
                c.execute("INSERT INTO jobs(id,company,title,url,ats,status,note,created,updated) VALUES(?,?,?,?,?,?,?,1,1)",
                          (jid, "Co " + jid, "Intern", "https://x/" + jid, "greenhouse", st, note))
            for jid, label, t in (("a", "Why us? (150 words max)", "textarea"), ("a", q, "combobox"), ("b", q, "combobox"),
                                  ("c", "Why us?", "textarea"), ("d", q, "combobox")):
                c.execute("INSERT INTO questions(job_id,label,field_type,options,status,created) VALUES(?,?,?,'[]','open',1)", (jid, label, t))
        d = server.dashboard_data()
        assert [x["label"] for x in d["questions"]] == [q] and len(d["questions"][0]["also"]) == 1       # one card; "d" was applied: closed
        notes = {x["id"]: x["note"] for x in d["needs"]}
        assert notes["a"] == "needs essay (1); 1 question for you" and notes["b"].startswith("1 question")
        assert notes["c"].startswith("the rules couldn't")            # a page problem keeps its own note
        assert [e["label"] for x in d["needs"] if x["id"] == "a" for e in x["essays"]] == ["Why us? (150 words max)"]
        assert server.status()["waiting_you"] == 4                    # a, b, c and the ready one: a still has a tick box
        server.answer(server.AnswerIn(id=d["questions"][0]["id"], answer="No"))
        with db.conn() as c:
            assert c.execute("SELECT COUNT(*) FROM questions WHERE status='open' AND label=?", (q,)).fetchone()[0] == 0
        assert db.get_job("b")["status"] == "queued" and db.get_job("a")["status"] == "needs_you"     # a still needs its essay
        assert server.status()["waiting_you"] == 2                    # c and the ready one; a waits only for its essay
        assert {x["id"]: x["note"] for x in server.dashboard_data()["needs"]}["a"] == "needs essay (1)"
    finally:
        db.DATA, server.DATA = real


def test_essays_through_the_claude_project():
    """A job's essays go out as one message for your Claude project; the "=== 1 ===" reply is split back,
    kept for that job (and the same question on the company's other jobs), never put in the bank."""
    import tempfile
    from agent import server, support
    assert support.split_reply("=== 1 ===\nA.\n\n=== 2 ===\nB.\n", 2) == ["A.", "B."]
    assert support.split_reply("Just one answer.", 1) == ["Just one answer."]
    assert support.split_reply("=== 2 ===\nB.", 2) == ["", "B."]
    tmp = pathlib.Path(tempfile.mkdtemp())
    real = (db.DATA, server.DATA)
    db.DATA = server.DATA = tmp
    try:
        with db.conn() as c:
            for jid in ("x1", "x2"):
                c.execute("INSERT INTO jobs(id,company,title,url,ats,status,note,jd,created,updated) VALUES(?,?,?,?,?,?,?,?,1,1)",
                          (jid, "Addepar", "Intern " + jid, "https://x/" + jid, "greenhouse", "needs_you",
                           "1 question(s) waiting for you in the dashboard; the rest is filled", "We build wealth software."))
            for jid, label in (("x1", "Why Addepar? (150 words max)"), ("x1", "Tell us about a project you're proud of"), ("x2", "Why Addepar? (150 words max)")):
                c.execute("INSERT INTO questions(job_id,label,field_type,options,status,created) VALUES(?,?,'textarea','[]','open',1)", (jid, label))
        w = server.essays_waiting()
        j = next(x for x in w["jobs"] if x["id"] == "x1")
        assert [e["label"] for e in j["essays"]] == ["Why Addepar? (150 words max)", "Tell us about a project you're proud of"]
        assert "1. Why Addepar? (150 words max)" in j["prompt"] and "=== 1 ===" in j["prompt"] and "wealth software" in j["prompt"]
        out = server.essays_save(server.EssaysIn(job_id="x1", reply="=== 1 ===\nBecause portfolios.\n=== 2 ===\nSightline."))
        assert out["saved"] == 3 and sorted(out["requeued"]) == ["x1", "x2"] and out["missing"] == 0     # x2's same question too
        assert db.get_job("x2")["status"] == "queued" and db.get_job("x2")["priority"] == 0     # back in the queue, ranked by score
        with db.conn() as c:
            kept = {(r["job_id"], r["answer"]) for r in c.execute("SELECT job_id, answer FROM job_answers")}
            assert ("x2", "Because portfolios.") in kept and ("x1", "Sightline.") in kept
            assert not c.execute("SELECT COUNT(*) FROM answer_bank").fetchone()[0]      # essays are never reused on other companies' forms
    finally:
        db.DATA, server.DATA = real


def test_support_submit_keeps_answers_and_marks_applied():
    """Support: Submit on the queue's own job keeps what you typed for it; the confirmation marks it applied yourself."""
    import tempfile
    from agent import server
    tmp = pathlib.Path(tempfile.mkdtemp())
    real = (db.DATA, server.DATA)
    db.DATA = server.DATA = tmp
    try:
        with db.conn() as c:
            c.execute("INSERT INTO jobs(id,company,title,url,ats,status,source,created,updated) VALUES('ic','Acme','Intern','https://acme.icims.com/jobs/77/intern','icims','queued','simplify',1,1)")
        out = server.support_submitted(server.SupportSubmitIn(url="https://acme.icims.com/jobs/77/intern/job?mode=apply", fields=[
            {"label": "Why Acme?", "type": "textarea", "value": "Because robots."}, {"label": "Willing to travel?", "type": "radio", "value": "Yes"}]))
        assert out["job_id"] == "ic" and out["kept"] == 2 and db.get_job("ic")["status"] == "queued"
        with db.conn() as c:
            assert {r["answer"] for r in c.execute("SELECT answer FROM job_answers WHERE job_id='ic'")} == {"Because robots.", "Yes"}
        server.support_submitted(server.SupportSubmitIn(url="https://acme.icims.com/jobs/77/intern/job?mode=apply", confirmed=True))
        assert db.get_job("ic")["status"] == "applied"
        with db.conn() as c:
            assert c.execute("SELECT mode FROM applications WHERE job_id='ic'").fetchone()[0] == "yourself"
        other = server.support_submitted(server.SupportSubmitIn(url="https://elsewhere.example.com/apply", title="Other job"))
        assert other["job_id"].startswith("m-") and other["job_id"] != "ic"      # a page no job has: a job of its own
    finally:
        db.DATA, server.DATA = real


def test_factual_pass_gets_choice_questions_and_parses_any_reply():
    """A pick worded "Describe your experience ..." goes to Claude's factual pass (it's not writing); a reply
    with something after its JSON still parses; the GPA's range is picked; no employer means no binding contract."""
    from agent import answers
    assert plan_for("What is your current GPA?", "combobox", ["3.5-4.0", "3.0-3.49", "N/A"])["value"] == "3.5-4.0"
    assert plan_for("What is your current GPA?", "text", None)["value"] == "3.85"
    assert plan_for("Are you bound by any contract that could restrict your ability to carry out the job?", "combobox")["value"] == "No"
    real = (llm.complete, llm.available, answers.claude_settings)
    sent = []
    llm.complete = lambda system, user, *a, **k: sent.append(user) or '{"answers": {"k": {"value": "I have not worked with 3D data", "source": "resume"}}}\n{"note": "extra"}'
    llm.available = lambda: True
    answers.claude_settings = lambda: {"written_answers": False, "factual_answers": True}
    try:
        f = [{"key": "k", "label": "Describe your understanding of 3D geometry concepts used in computer vision.", "type": "combobox",
              "options": ["I have not worked with 3D data", "I have used depth cameras"], "required": True}]
        step = build_plan(f, US_JOB)[0]
        assert sent and step["value"] == "I have not worked with 3D data", step
    finally:
        llm.complete, llm.available, answers.claude_settings = real


def test_queue_is_current_score_and_capped():
    """Every pick reranks; a fresh posting doesn't jump a better-scored one; only queue_size jobs are kept."""
    import tempfile, time
    from agent import server, score
    tmp = pathlib.Path(tempfile.mkdtemp())
    real = (db.DATA, server.DATA, server.targets)
    db.DATA = server.DATA = tmp
    t = {**targets(), "queue_size": 3}
    server.targets = lambda: t
    try:
        now = int(time.time())
        with db.conn() as c:
            # (id, title, posted days ago, stored score, priority, source): stored scores are stale on purpose
            for jid, title, days, sc, prio, src in (("old-cv", "Computer Vision Intern", 20, 0, 0, "simplify"),
                                                    ("new-gen", "Software Engineer Intern", 0, 99, 0, "simplify"),
                                                    ("mid-ml", "Machine Learning Intern", 10, 0, 0, "simplify"),
                                                    ("weak", "Software Intern", 30, 50, 0, "simplify"),
                                                    ("yours", "Intern", 60, 0, 1, "manual")):
                c.execute("INSERT INTO jobs(id,company,title,url,ats,locations,terms,category,status,source,priority,posted,score,created,updated) "
                          "VALUES(?,?,?,?,?,'[\"Toronto, ON\"]','[\"Summer 2027\"]','AI/ML/Data','queued',?,?,?,?,1,1)",
                          (jid, "Co " + jid, title, f"https://boards.greenhouse.io/x/{jid}", "greenhouse", src, prio, now - days * 86400, sc))
        fresh = {j: score.evaluate(db.get_job(j), t)[1] for j in ("old-cv", "new-gen", "mid-ml", "weak")}
        best = max(("old-cv", "new-gen", "mid-ml", "weak"), key=fresh.get)
        assert server.next_job()["job"]["id"] == "yours"                 # yours first
        assert server.next_job()["job"]["id"] == best                    # then current score, not the stale 99
        assert abs(db.get_job("new-gen")["score"] - fresh["new-gen"]) < 0.2
        statuses = {j: db.get_job(j)["status"] for j in fresh}
        assert sum(st == "filtered" for st in statuses.values()) == 2, statuses     # 3 kept: yours + the best 2
        worst = min(fresh, key=fresh.get)
        assert statuses[worst] == "filtered" and "outside the top 3" in db.get_job(worst)["reasons"] and db.get_job(worst)["jd"] is None
    finally:
        db.DATA, server.DATA, server.targets = real


def test_blended_systems_are_known_by_their_own_hosts():
    from agent.score import ats_of
    assert ats_of("https://job-boards.eu.greenhouse.io/axiomaticai/jobs/4848121101") == "greenhouse"
    assert ats_of("https://jobs.eu.lever.co/quantinuum/ef4b4db2-4ce1-47f5-bfd1-12dfc8a90107/apply") == "lever"
    assert ats_of("https://jobs.ashbyhq.com/strava/e4e04f82") == "ashby"
    assert ats_of("https://wd3.myworkdaysite.com/recruiting/acme/External/job/X_JR1") == "workday"
    # a company's own careers site, or a word in the address, isn't the hiring system
    assert ats_of("https://stripe.com/jobs/search?gh_jid=8128745") == "other"
    assert ats_of("https://jobs.paccar.com/job/Denton-2027-Summer-Internship-Greenhouse-Gas-TX") == "other"
    assert ats_of("https://clever.com/about/careers") == "other"
    # ...but its Greenhouse job is moved to Greenhouse's own form when the board is found
    class R:
        def __init__(self, code): self.status_code = code
    asked = []
    def get(url, **k):
        asked.append(url)
        return R(200 if "/boards/roku/" in url else 404)
    to = scrape.greenhouse_target("https://www.weareroku.com/jobs/8258241?gh_jid=8258241", "Roku", type("C", (), {"get": staticmethod(get)})())
    assert to == "https://job-boards.greenhouse.io/embed/job_app?for=roku&token=8258241" and ats_of(to) == "greenhouse", (to, asked)
    assert scrape.greenhouse_target("https://acme.example/jobs?gh_jid=1", "Acme", type("C", (), {"get": staticmethod(lambda u, **k: R(404))})()) is None


def test_stuck_retries_rank_by_score_and_the_queue_says_what_blended_skips():
    import tempfile, time
    from agent import server
    tmp = pathlib.Path(tempfile.mkdtemp())
    real = (db.DATA, server.DATA, server.targets)
    db.DATA = server.DATA = tmp
    t = {**targets(), "queue_size": 0}
    server.targets = lambda: t
    try:
        now = int(time.time())
        with db.conn() as c:
            for jid, title, days, prio, status, url in (
                    ("retry", "Software Intern", 40, 1, "queued", "https://acme.wd5.myworkdayjobs.com/c/job/x_JR1"),       # an old Stuck job put back
                    ("best", "Machine Learning Intern", 0, 0, "queued", "https://boards.greenhouse.io/b/jobs/1"),
                    ("approve", "Machine Learning Intern", 0, 0, "new", "https://jobs.lever.co/c/0e0e0e0e-0000-0000-0000-000000000000"),
                    ("careers", "Machine Learning Intern", 0, 0, "queued", "https://stripe.com/jobs/search?gh_jid=9")):
                c.execute("INSERT INTO jobs(id,company,title,url,ats,locations,terms,category,status,source,priority,posted,score,created,updated) "
                          "VALUES(?,?,?,?,?,'[\"Toronto, ON\"]','[\"Summer 2027\"]','AI/ML/Data',?,'simplify',?,?,0,1,1)",
                          (jid, "Co " + jid, title, url, "greenhouse" if "gh_jid" in url else score_ats(url), status, prio, now - days * 86400))
            c.execute("INSERT INTO jobs(id,company,title,url,ats,status,priority) VALUES('stuck','Co s','Intern','https://boards.greenhouse.io/s/jobs/2','greenhouse','needs_you',0)")
        assert server.next_job()["job"]["id"] == "best"           # the retried Stuck job waits its turn by score
        assert db.get_job("retry")["priority"] == 0 and db.get_job("careers")["ats"] == "other"
        assert server._requeue_if_done("stuck") and db.get_job("stuck")["priority"] == 0
        db.set_job("best", status="applied")
        q = server.dashboard_data()["queue"]
        mark = {x["id"]: (x["next"], x["skip"]) for x in q}
        assert mark["approve"][0] is False and "approval" in mark["approve"][1], mark
        assert sum(n for n, _ in mark.values()) == 1 and "careers" not in mark                  # the careers site is on the Support page
    finally:
        db.DATA, server.DATA, server.targets = real


def score_ats(url):
    from agent.score import ats_of
    return ats_of(url)


def test_rejection_emails_match_the_right_job():
    from agent import outcomes as o
    jobs = [{"id": "ai", "company": "Applied Intuition", "title": "Software Engineer Intern", "applied": 0, "outcome": ""},
            {"id": "t1", "company": "Tesla, Inc.", "title": "Autopilot Intern", "applied": 0, "outcome": ""},
            {"id": "t2", "company": "Tesla, Inc.", "title": "Battery Engineering Intern", "applied": 0, "outcome": ""},
            {"id": "box", "company": "Box", "title": "SWE Intern", "applied": 0, "outcome": ""}]
    rej = [("After careful consideration, unfortunately, we won’t be proceeding with your application", True),
           ("we will not be advancing you in the process", True),
           ("we've made the decision to move forward with some other candidates", True),
           ("At this time we are considering other candidates for this opening.", True),
           ("Thanks for applying! Your application has been received and we will reach out.", False),
           ("Unfortunately, the link has expired.", False)]
    for text, want in rej:
        assert bool(o.REJECT.search(text)) == want, text
    assert o.NOT_REJECT.search("Complete your Incomplete application")
    # the title picks between two jobs at one company
    assert o.match_job("Tesla <no-reply@tesla.com>", "Your application", "for the Battery Engineering Intern role. Unfortunately not", jobs)["id"] == "t2"
    # a short everyday word in the body alone ("box", "applied") isn't a company
    assert o.match_job("Recruiting <x@greenhouse.io>", "Update", "We applied our process; it was not a fit. inside the box", jobs) is None
    assert o.match_job("Applied Intuition Recruiting <x@ashbyhq.com>", "Thanks", "...", jobs)["id"] == "ai"
    assert o.company_names("Acme Robotics, Inc.") == ["acme robotics"]


def test_extension_id_survives_a_server_restart():
    import tempfile
    from agent import server
    real = server.EXT_ID_FILE
    try:
        server.EXT_ID_FILE = pathlib.Path(tempfile.mkdtemp()) / "ext_id"
        server.activity_in(server.ActivityIn(text="x", ext_id="abc"))
        assert server.EXT_ID_FILE.read_text() == "abc"
        server.activity_in(server.ActivityIn(text="y"))          # a report without the id keeps the one we know
        assert server.ACTIVITY["ext_id"] == "abc"
    finally:
        server.EXT_ID_FILE = real


def test_only_blended_counts_as_the_agent_and_project_chat_jobs_come_back_reserved():
    """A form filled outside Blended (Claude in Chrome from your project) that you submit counts as you
    applying today, not the agent; a Blended Workday form you submit stays the agent's. The project
    chat's top N leaves out hiring systems Blended does by itself."""
    import tempfile
    from agent import server, chrome_run
    from fastapi.testclient import TestClient
    tmp = pathlib.Path(tempfile.mkdtemp())
    real = (db.DATA, server.DATA, chrome_run.precheck)
    db.DATA = server.DATA = tmp
    chrome_run.precheck = lambda job, client=None: None
    try:
        with db.conn() as c:
            for jid, url in (("cc", "https://acme.icims.com/jobs/1/job"), ("wd", "https://acme.wd5.myworkdayjobs.com/c/job/x_JR1"),
                             ("gh", "https://job-boards.greenhouse.io/acme/jobs/7")):
                c.execute("INSERT INTO jobs(id,company,title,url,ats,locations,terms,category,status,source,priority,posted,score,created,updated) "
                          "VALUES(?,?,'Software Intern',?,?,'[\"Toronto, ON\"]','[\"Summer 2027\"]','SWE','queued','manual',0,?,50,1,1)",
                          (jid, "Co " + jid, url, score_ats(url), db.now()))
        api = TestClient(server.app)
        h = {"x-agent-token": server.TOKEN}
        got = api.post("/api/chrome/top", json={"n": 5}, headers=h).json()["jobs"]
        assert [j["id"] for j in got] == ["cc"] and db.get_job("cc")["status"] == "claimed"
        assert api.post("/api/chrome/release", json={"ids": ["cc"]}, headers=h).json()["back_in_queue"] == ["cc"]
        assert api.post("/api/chrome/record", json={"job_id": "cc", "status": "ready", "note": "check"}, headers=h).json()["ok"]
        assert api.post("/api/chrome/record", json={"job_id": "cc", "status": "sent"}, headers=h).status_code == 400
        with db.conn() as c:
            c.execute("INSERT INTO applications(job_id,started,finished,mode,status) VALUES('wd',?,?,'blended','ready')", (db.now(), db.now()))
        server.job_status("cc", server.JobStatusIn(status="applied"))       # you pressed Submit on both
        server.job_status("wd", server.JobStatusIn(status="applied"))
        assert server._you_today() == 1 and server._counts()[0] == 1
        api.post("/api/chrome/record", json={"job_id": "gh", "status": "applied", "note": "submitted"}, headers=h)
        assert server._you_today() == 2 and server._counts()[0] == 1           # Claude in Chrome's submit is yours too
        with db.conn() as c:
            assert c.execute("SELECT mode FROM applications WHERE job_id='cc'").fetchone()[0] == "yourself"
            assert c.execute("SELECT mode FROM applications WHERE job_id='wd'").fetchone()[0] == "blended"
    finally:
        db.DATA, server.DATA, chrome_run.precheck = real


def test_applying_takes_every_copy_out_of_the_queue_and_you_can_add_to_history():
    """One posting is often stored under several addresses (Workday's /en-US/, /apply/applyManually,
    myworkdaysite vs myworkdayjobs). Submitting on any of them is that job, applying takes its copies
    out of the queue, and a job you applied to elsewhere can be added to History on its date."""
    import tempfile, datetime
    from agent import server
    from agent.scrape import posting_key, same_posting
    mw = "https://magna.wd3.myworkdayjobs.com/en-US/magna/job/Brampton-Ontario-CA/AI-Vision---Machine-Learning-Co-op-Student_R00272147"
    ms = "https://wd3.myworkdaysite.com/recruiting/magna/Magna/job/Brampton-Ontario-CA/AI-Vision---Machine-Learning-Co-op-Student_R00272147"
    form = "https://wd3.myworkdaysite.com/en-US/recruiting/magna/Magna/job/Brampton%2C-Ontario%2C-CA/AI-Vision---Machine-Learning-Co-op-Student_R00272147/apply/applyManually"
    assert posting_key(mw) == posting_key(ms) == posting_key(form) == "workday:magna:r00272147"
    assert posting_key("https://job-boards.greenhouse.io/acme/jobs/7?gh_src=x") == posting_key("https://acme.com/careers?gh_jid=7")
    assert posting_key("https://app.dover.io/apply/job/aaa") != posting_key("https://app.dover.io/apply/job/bbb")       # an id after /apply stays
    assert posting_key("https://acme.com/jobs?id=5") != posting_key("https://acme.com/jobs?id=6")
    assert not same_posting({"url": "https://go.example/1ao", "company": "Tesla"}, {"url": "https://go.example/1ao", "company": "Leidos"})
    tmp = pathlib.Path(tempfile.mkdtemp())
    real = (db.DATA, server.DATA)
    db.DATA = server.DATA = tmp
    try:
        with db.conn() as c:
            for jid, url, status in (("a", mw, "queued"), ("b", ms, "queued"), ("other", "https://magna.wd3.myworkdayjobs.com/magna/job/X/Software-Intern_R1", "queued"),
                                     ("gh", "https://job-boards.greenhouse.io/acme/jobs/7", "queued"), ("gh2", "https://acme.com/careers?gh_jid=7", "new")):
                c.execute("INSERT INTO jobs(id,company,title,url,ats,locations,terms,status,source,priority,score,created,updated) "
                          "VALUES(?,?,?,?,?,'[]','[]',?,'simplify',0,50,1,1)", (jid, "Magna" if "magna" in url else "Acme", "Intern", url, score_ats(url), status))
        # Support mode: you pressed Submit on the form's own address, and the confirmation showed
        r = server.support_submitted(server.SupportSubmitIn(url=form, title="Apply", confirmed=True))
        assert r["job_id"] in ("a", "b") and r["applied"], r
        left = {x: db.get_job(x)["status"] for x in ("a", "b", "other")}
        assert sorted(left.values()) == ["applied", "queued", "removed"] and left["other"] == "queued", left
        # "I applied" on the Support tab takes the copy on the company's own page out too
        assert server.job_status("gh", server.JobStatusIn(status="applied"))["copies_removed"] == 1
        assert db.get_job("gh2")["status"] == "removed"
        # Add to History: a posting with no link, applied last week, and one already applied
        week = (datetime.date.today() - datetime.timedelta(days=7)).isoformat()
        h = server.history_add(server.HistoryAddIn(company="Shopify", title="Dev Degree Intern", date=week))
        assert not h["already"] and db.get_job(h["job_id"])["status"] == "applied"
        with db.conn() as c:
            row = c.execute("SELECT mode, finished FROM applications WHERE job_id=?", (h["job_id"],)).fetchone()
        assert row["mode"] == "yourself" and row["finished"] < server._day_start()
        assert server.history_add(server.HistoryAddIn(url=ms))["already"]          # Magna's other address: the job you already applied to
        assert any(x["job_id"] == h["job_id"] for x in server.history()["rows"])
        try:
            server.history_add(server.HistoryAddIn(company="X", title="Y", date="2999-01-01"))
            assert False, "a date in the future is refused"
        except server.HTTPException as e:
            assert e.status_code == 400
    finally:
        db.DATA, server.DATA = real


def test_optional_cover_letter_box_is_kept_only_when_asked():
    fields = [{"key": "r", "label": "Resume/CV", "type": "file", "required": True},
              {"key": "c", "label": "Cover Letter", "type": "file", "required": False}]
    assert [s["key"] for s in build_plan(fields, US_JOB)] == ["r"]
    kept = {s["key"]: s for s in build_plan(fields, US_JOB, optional_cover=True)}
    assert kept["c"]["action"] == "upload" and kept["c"]["value"] == "__COVER__"


def test_portfolio_follows_the_cover_letter():
    """Every cover letter upload is the letter, then the portfolio built from its .tex at the best size the
    hiring system's cap allows (transparency kept); a .tex edit rebuilds every size; nothing fits -> the
    letter alone."""
    import random
    import tempfile
    import time
    from PIL import Image
    from pypdf import PdfReader, PdfWriter
    from agent import portfolio
    tmp = pathlib.Path(tempfile.mkdtemp())
    folio = tmp / "folio"
    (folio / "images").mkdir(parents=True)
    rnd = random.Random(1)
    im = Image.new("RGBA", (500, 400))
    im.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256), 255 if 40 < i % 500 < 460 else 90) for i in range(500 * 400)])
    im.save(folio / "images" / "a.png")
    tex = folio / "portfolio.tex"
    tex.write_text("\\documentclass{article}\\usepackage{graphicx}\\begin{document}\n"
                   "% \\includegraphics{images/missing.png}\n\\includegraphics[width=4in]{images/a.png}\n\\end{document}\n")
    letter = tmp / "resumes" / "j" / "cover" / "resume.pdf"
    letter.parent.mkdir(parents=True)
    w = PdfWriter()
    w.add_blank_page(612, 792)
    w.write(str(letter))
    real = portfolio.targets, portfolio.OUT
    caps = {}
    portfolio.targets = lambda: {"cover_letter": {"portfolio": str(tex), "portfolio_caps_mb": caps}}
    portfolio.OUT = tmp / "out"
    try:
        vs = portfolio.variants()
        labels = [v["label"] for v in vs]
        assert labels[0] == "full" and "q85" in labels and len(labels) >= 5
        assert all(a["bytes"] > b["bytes"] for a, b in zip(vs, vs[1:]))          # best first, each smaller
        small = PdfReader(vs[-1]["path"])
        ob = small.pages[0].images[0].indirect_reference.get_object()
        assert ob["/Filter"] == "/DCTDecode" and "/SMask" in ob                    # JPEG colour, shadow mask kept
        out = portfolio.with_letter(letter, "ashby")                               # 50 MB: the full build
        assert out.name == "with_portfolio_full.pdf" and len(PdfReader(str(out)).pages) == 2
        pick = vs[3]                                                               # a cap that only fits this one and smaller
        caps["greenhouse"] = (letter.stat().st_size + pick["bytes"]) / portfolio.HEADROOM / 1e6 + 1e-6
        assert portfolio.with_letter(letter, "greenhouse").name == f"with_portfolio_{pick['label']}.pdf"
        caps["icims"] = 0.0001
        assert portfolio.with_letter(letter, "icims") == letter                    # nothing fits: the letter alone
        before = portfolio.build()["sig"]
        time.sleep(1.1)
        tex.write_text(tex.read_text().replace("width=4in", "width=3in"))         # you edit portfolio.tex
        assert portfolio.build()["sig"] != before                                  # every size follows
        portfolio.targets = lambda: {"cover_letter": {}}
        assert portfolio.variants() == [] and portfolio.with_letter(letter, "ashby") == letter
    finally:
        portfolio.targets, portfolio.OUT = real



def test_us_jobs_at_j1_hosts_score_double():
    import time
    from agent.config import targets
    from agent.score import evaluate
    t = {**targets(), "j1_multiplier": 2}
    base = {"title": "Software Engineer Intern", "terms": ["Summer 2027"], "locations": ["Mountain View, CA"], "category": "Software Engineering", "posted": time.time()}
    plain = evaluate({**base, "company": "Acme Widgets"}, t)
    host = evaluate({**base, "company": "NVIDIA Corporation"}, t)
    said = evaluate({**base, "company": "Acme Widgets", "jd": "We sponsor J-1 visas for our interns."}, t)
    assert host[1] == round(plain[1] * 2, 2) and any("J-1" in r for r in host[2]), host
    assert said[1] == host[1]
    assert evaluate({**base, "company": "Acme Widgets", "jd": "J-1 holders are not eligible."}, t)[1] == plain[1]
    assert evaluate({**base, "company": "Bloomberg Industry Group"}, t)[1] == plain[1]          # not_hosts
    assert evaluate({**base, "company": "Snap One"}, t)[1] == plain[1]                          # short names match whole
    ca = {**base, "locations": ["Toronto, ON"]}
    assert evaluate({**ca, "company": "NVIDIA"}, t)[1] == evaluate({**ca, "company": "Acme"}, t)[1]   # US jobs only


def test_hacker_news_posts_become_internships_linked_to_the_company():
    """Each internship a "Who is hiring?" post offers, with the company's own link; a post that only
    mentions interns in passing isn't one."""
    roles = ('SwingVision | Berkeley, CA | Full time + Internships<p>We build tennis AI.<p>'
             '- Machine Learning Intern: <a href="https:&#x2F;&#x2F;jobs.deel.com&#x2F;sv&#x2F;1">x</a><p>'
             '- Data Labeling Intern: <a href="https:&#x2F;&#x2F;app.deel.com&#x2F;sv&#x2F;2">x</a>')
    assert [(t, u) for t, u, _ in sources.hn_post_jobs(roles)] == [
        ("Machine Learning Intern", "https://jobs.deel.com/sv/1"), ("Data Labeling Intern", "https://app.deel.com/sv/2")]
    head = ('Affitor | Software Engineer Intern | San Francisco Bay Area | ONSITE | INTERNS | '
            '<a href="https:&#x2F;&#x2F;affitor.com&#x2F;careers&#x2F;engineer-intern?utm_source=hn">x</a><p>About us')
    (title, url, places), = sources.hn_post_jobs(head)
    assert (title, url) == ("Software Engineer Intern", "https://affitor.com/careers/engineer-intern?utm_source=hn")
    assert countries(places) >= {"United States"}
    generic = ('ChainSecurity | Blockchain Security Engineer | Full-time | INTERNS , HYBRID/REMOTE, Zurich, Switzerland | '
               '<a href="https:&#x2F;&#x2F;chainsecurity.com&#x2F;">x</a> <a href="https:&#x2F;&#x2F;www.chainsecurity.com&#x2F;jobs&#x2F;security-engineer&#x2F;">y</a>')
    assert [(t, u) for t, u, _ in sources.hn_post_jobs(generic)] == [
        ("Blockchain Security Engineer Intern", "https://www.chainsecurity.com/jobs/security-engineer/")]
    offer = ('Uncountable | NY, SF &amp; Toronto (CA) | Full-Stack Engineering<p>We build R&amp;D software.<p>'
             '--&gt; Summer internships and working student positions are also available.<p>'
             '<a href="https:&#x2F;&#x2F;www.uncountable.com&#x2F;hiring&#x2F;hn">apply</a>')
    assert [(t, u) for t, u, _ in sources.hn_post_jobs(offer)] == [("Summer Internship", "https://www.uncountable.com/hiring/hn")]
    passing = ("TransCore | Multiple Roles (SRE / Senior Engineer) | Hybrid (Atlanta) | Full-time<p>We're open to engineers at "
               "all levels, from those with a couple of years of experience (including co-ops and internships) to seasoned developers.")
    assert sources.hn_post_jobs(passing) == []
    assert sources.hn_post_jobs("Prowork | Senior SRE | NYC | Full-time<p>Former interns lead our teams.") == []


def test_linkedin_cards_and_indeed_glassdoor_searches():
    page = """<li><div class="base-card" data-entity-urn="urn:li:jobPosting:4490042596">
      <h3 class="base-search-card__title">
        Software Engineer, Intern (Summer)
      </h3><h4 class="base-search-card__subtitle"><a href="x">
        Stripe </a></h4><span class="job-search-card__location"> Toronto, Ontario, Canada </span>
      <time class="job-search-card__listdate" datetime="2026-12-03">6 days ago</time></div></li>
      <li><div data-entity-urn="urn:li:jobPosting:1"><h3 class="base-search-card__title">ML Intern</h3></div></li>"""
    cards = sources.linkedin_cards(page)
    assert cards[0] == {"id": "4490042596", "title": "Software Engineer, Intern (Summer)", "company": "Stripe",
                        "location": "Toronto, Ontario, Canada", "posted": "2026-12-03"}
    assert cards[1]["company"] == "" and len(cards) == 2
    t = {"sources": {"indeed": True, "glassdoor": True}, "job_boards": {"keywords": ["software intern"], "locations": ["Canada", "Mars"]}}
    found = {s["board"]: s for s in sources.browser_searches(t)}
    assert found["glassdoor"]["url"].startswith("https://www.glassdoor.ca/Job/canada-software-intern-jobs-SRCH_IL.0,6_IN3_KO7,22.htm")
    assert found["indeed"]["url"].startswith("https://ca.indeed.com/jobs?q=software+intern&l=Canada&fromage=7")
    assert len(sources.browser_searches(t)) == 2                       # no Indeed or Glassdoor search for a place it doesn't know
    assert sources.browser_searches({"job_boards": {}}) == []          # both off unless switched on
    job = sources.browser_board_job("glassdoor", {"id": "9", "title": "Software Intern", "company": "Helcim", "location": "Calgary",
                                                  "age": "6d", "url": "https://www.glassdoor.ca/job-listing/x-JV_1.htm"}, "Canada")
    assert job["locations"] == ["Calgary", "Canada"] and job["source"] == "glassdoor" and job["posted"] < __import__("time").time() - 5 * 86400


class _Resp:
    def __init__(self, code, data):
        self.status_code, self._data = code, data

    def json(self):
        return self._data


class _Boards:
    """A fake network with one Greenhouse board (stripe) and nothing else."""
    def __init__(self):
        self.calls = []

    def get(self, url, params=None, **kw):
        self.calls.append(url)
        if url == "https://boards-api.greenhouse.io/v1/boards/stripe/jobs":
            return _Resp(200, {"jobs": [{"id": 81, "title": "Software Engineer, Intern (Summer)"}, {"id": 82, "title": "Account Executive"}]})
        return _Resp(404, {})


def test_job_board_postings_are_found_on_the_company_board():
    """A LinkedIn / Indeed / Glassdoor job is looked up on the company's own Greenhouse / Lever / Ashby board,
    so Blended can apply there; a company with no board is remembered and not looked up again."""
    import contextlib, tempfile
    tmp = pathlib.Path(tempfile.mkdtemp())
    real = (db.DATA, scrape.BOARD_FILE, scrape._client, scrape._check_new)
    db.DATA, scrape.BOARD_FILE = tmp, tmp / "board_lookup.json"
    net = _Boards()
    scrape._client = lambda: contextlib.nullcontext(net)
    scrape._check_new = lambda ids, log=None: 0
    try:
        mem = {}
        assert scrape.board_target("Stripe, Inc.", "Software Engineer, Intern (Summer)", net, mem) == \
            "https://job-boards.greenhouse.io/embed/job_app?for=stripe&token=81"
        n = len(net.calls)
        assert scrape.board_target("Stripe", "Software Engineer Intern", net, mem).endswith("token=81")   # a trimmed title
        assert scrape.board_target("Stripe", "Data Scientist Intern", net, mem) is None          # no such job there
        assert len(net.calls) == n, "the board is read once per run"
        assert scrape.board_target("Tiny Startup", "Software Intern", net, mem) is None
        scrape._save_lookups(mem)
        n = len(net.calls)
        assert scrape.board_target("Tiny Startup", "ML Intern", net, {}) is None and len(net.calls) == n, "no board: remembered"
        got = scrape.import_browser_board("indeed", "Canada", [
            {"key": "a", "title": "Software Engineer, Intern (Summer)", "company": "Stripe", "location": "Toronto, ON", "posted": int(__import__("time").time() * 1000)},
            {"key": "b", "title": "Senior Accountant", "company": "Stripe", "location": "Toronto, ON"}])
        assert got["seen"] == 2 and got["added"] == 1, got
        with db.conn() as c:
            row = db.row(c.execute("SELECT url, ats, source, status FROM jobs").fetchone())
        assert row == {"url": "https://job-boards.greenhouse.io/embed/job_app?for=stripe&token=81", "ats": "greenhouse",
                       "source": "indeed", "status": "queued"}, row
    finally:
        db.DATA, scrape.BOARD_FILE, scrape._client, scrape._check_new = real


def test_terminal_countdown_line_never_runs_into_log_output():
    import io
    from agent import server, statusline

    class Tty(io.StringIO):
        def isatty(self):
            return True

    real = sys.stdout, sys.stderr, dict(server.SCRAPE_CLOCK)
    out, err = Tty(), Tty()
    try:
        server.SCRAPE_CLOCK.update(running=False, next_at=1000 + 2 * 3600 + 5)
        assert server.scrape_clock_text(now=1000) == "Next scrape in 2:00:05"
        server.SCRAPE_CLOCK["next_at"] = 1000 + 75
        assert server.scrape_clock_text(now=1000) == "Next scrape in 1:15"
        server.SCRAPE_CLOCK["running"] = True
        assert server.scrape_clock_text(now=1000) == "Scraping…"
        assert statusline.install(out, err)
        statusline.draw("Next scrape in 1:15")
        print("scrape: boom")                       # clears the live line first
        assert out.getvalue().endswith("Next scrape in 1:15\033[0m\r\033[Kscrape: boom\n"), repr(out.getvalue())
        sys.stdout.write("half a line")
        n = len(out.getvalue())
        statusline.draw("Next scrape in 1:14")      # never draws over half a line
        assert len(out.getvalue()) == n
    finally:
        sys.stdout, sys.stderr = real[0], real[1]
        server.SCRAPE_CLOCK.update(real[2])
        statusline._term, statusline._shown, statusline._line_start = None, False, True


def test_db_connections_are_closed():
    """Short queries while one connection stays referenced (a scrape) used to leave a file open each, until
    macOS's limit made /api/plan fail with "Too many open files"."""
    import sqlite3
    import tempfile
    real = db.DATA
    with tempfile.TemporaryDirectory() as d:
        db.DATA = pathlib.Path(d)
        try:
            with db.conn() as held:
                held.execute("SELECT * FROM jobs").fetchall()
            before = len(os.listdir("/dev/fd"))
            for i in range(50):
                with db.conn() as c:
                    c.execute("INSERT INTO jobs(id) VALUES(?)", (str(i),))
            assert len(os.listdir("/dev/fd")) <= before + 2
            try:
                held.execute("SELECT 1")
                raise AssertionError("still open after its block")
            except sqlite3.ProgrammingError:
                pass
            try:                                       # an error inside the block still rolls back
                with db.conn() as c:
                    c.execute("INSERT INTO jobs(id) VALUES('bad')")
                    raise ValueError
            except ValueError:
                pass
            with db.conn() as c:                       # and a normal block still commits
                assert c.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 50
        finally:
            db.DATA = real


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
