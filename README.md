# Co-op Agent

Your own internship auto-applier. It runs on your Mac and applies from your own Chrome.

```
 GitHub lists, job APIs  ───┐                         ┌─ your master résumé (tailored only when you ask)
 company job boards (opt.) ─┴─► local agent (Python) ─┼─ answers from profile.yaml / saved answers / Claude
                                 127.0.0.1:8765        ├─ Gmail (read-only) for verification codes
                                       ▲               └─ dashboard: queue · needs you · sent
                                       │
                           Chrome extension (own window): open form → fill → upload PDF → submit → code → confirm
```

**What it does on its own:**
- Scrapes new postings every ~2 hours from about a dozen sources (see "Where postings come from") and filters them to Summer/Spring 2027 in Canada, the US or remote. Postings in Europe, Hong Kong, Singapore, the rest of Asia, the Gulf and Latin America are collected too, but wait for your Approve click. Postings that need a language you don't speak are dropped.
- Ranks postings with computer vision and ML first, and weighs recency heavily: a posting's boost halves every week (`recency` in `targets.yaml`), postings under 3 days old go first, and the queue is re-ranked every scrape as postings age.
- Fills each form, uploads your master résumé as you wrote it (press **Tailor résumé** on a job to send that one a reordered copy; `resume.tailor: true` in `targets.yaml` does it for every job), and answers the screening questions.
- Then Claude looks at the page (every field, button and error, plus a screenshot) and finishes what the rules couldn't: finding the form behind "Start application", "Next" pages, custom dropdowns, typeaheads, and anything the page flags as wrong. A one-page form the rules filled completely (every required field set, no errors, Submit the only button left) skips Claude entirely; everything else gets at least one look. If a look changes nothing on the page, it stops there instead of repeating itself up to the turn limit.
- In Auto mode, submits on Greenhouse, Lever and Ashby, pulls the email code from Gmail, and logs the confirmation.
- Everything else (Workday, iCIMS, multi-page portals, Review mode) is filled up to the final Submit and moved to a separate **waiting window**, grouped under **Ready to submit** (green) or **Needs you** (orange). The agent moves straight on to the next job; you submit the waiting ones whenever you like and it logs the confirmation.
- **Two windows of its own, never yours.** The agent works in a window that opens behind yours (a pinned "Co-op Agent is working" tab shows what it's doing). Finished forms move to the waiting window, which only comes forward when you click **Waiting tabs** in the popup or **Open tab** in the dashboard, so it never switches tabs under you while you review. Notifications only appear when a job needs you.
- A banner at the top right of the page it's working on, the extension popup, and the dashboard's top bar all say what it's doing right now (and the countdown while it paces itself between jobs).

**What comes to you:**
- A factual question your profile doesn't answer (answer once in the dashboard and it's reused forever). Claude tries every new question first (see "Claude answers its own questions" below), so only facts it can't know reach you.
- CAPTCHAs you actually have to solve, and sign-ins / account creation. An "I'm not a robot" box on the form itself doesn't stop the filling: the rest is filled and the tab waits under **Ready to submit** with "tick the box, then Submit". Solve or sign in on that tab and the agent notices and carries on by itself; you don't need to press Continue.
- Workday and other ATSs, which it fills for you to finish.
- Forms that showed errors.

**Hard rules:**
- It never invents an answer about you.
- Claude never presses the final Submit; the code refuses that click. Only you do, or the extension itself in Auto mode on Greenhouse, Lever and Ashby.
- It never signs in or creates accounts; login walls go to "Needs you".
- It never rewrites your résumé bullets; it only reorders them.
- It never clicks or solves CAPTCHAs. It does tell real ones apart from invisible ones (the "Protected by hCaptcha" badge on every iCIMS form), waits for "Checking your browser" pages and self-ticking checks to clear, and turns down cookie banners (reject / necessary only).

---

## Setup (about 20 minutes, once)

### 1. Install
```bash
brew install python tectonic          # tectonic compiles your LaTeX résumé (fetches packages itself)
cd coop-agent
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Claude API key (written answers, the form navigator, cover letters)
Create a key at console.anthropic.com and set a monthly spend limit there. Then:
```bash
echo 'ANTHROPIC_API_KEY=sk-ant-...' >> data/.env
```
Without a key it still works. Tailoring on request falls back to keyword ordering, and open-ended questions ("Why us?") go to the dashboard for you to answer.

The models are Claude Sonnet 5.5 for screening answers, cover letters and the form navigator, and Claude Haiku 5.5 for résumé tailoring, which is about 20× cheaper. You can change both in `data/.env`:
- `AGENT_EFFORT=low`: how hard Claude thinks before answering. Thinking is billed as output tokens, so `low` (the default) is cheapest. Use `medium` or `high` if answers look sloppy.
- `AGENT_NAV_EFFORT=medium`: how hard the navigator thinks on each look at a page (default `medium`). Each look is one API call; a simple form takes 1–2, a multi-page portal 5–10 (capped by `navigator.max_turns`).
- `AGENT_MODEL` / `AGENT_MODEL_FAST`: swap the models.

Optional: Adzuna, a large job-board aggregator covering the UK, Europe, Canada, Singapore, India, Brazil and Mexico. Get a free key at developer.adzuna.com, then:
```bash
echo 'ADZUNA_APP_ID=...' >> data/.env
echo 'ADZUNA_APP_KEY=...' >> data/.env
```

### 3. Fill the blanks in `config/profile.yaml`
- `over_18`: set this to `true` or `false`.
- `postal_code`
- `pronouns` (optional)

Also read the `work_authorization.united_states` block (see "US work authorization" below), and check `config/targets.yaml` for caps and pacing.

### 4. Gmail (verification codes)
1. Go to console.cloud.google.com, create a project, then go to **APIs & Services → Library** and enable the **Gmail API**.
2. Under **OAuth consent screen**, choose External, fill in the app name and your email, and add yourself under **Test users**.
3. Under **Credentials → Create credentials → OAuth client ID**, choose **Desktop app** and download the JSON file. Save it as `data/gmail_credentials.json`.
4. Run `python -m agent gmail-auth` and approve the request in the browser. The scope is read-only.
5. Forms and new accounts get your Gmail (`profile.yaml → contact.email`), so verification codes land where the agent can read them. Your UW address (`contact.school_email`) stays on your résumé and cover letters, and is typed only where a form asks for a school email.
6. In **OAuth consent screen**, press **Publish app** ("In production"). Otherwise Google expires the login every 7 days.

If codes stop arriving, run `gmail-auth` again.

### 5. Start the agent
```bash
python -m agent scrape      # first fill of the queue
python -m agent serve       # prints the dashboard URL and the pairing token; leave this running
```

### 6. Load the extension
1. Open `chrome://extensions` and turn on **Developer mode**.
2. Click **Load unpacked** and pick the `extension/` folder.
3. Pin the extension, open its popup and paste the pairing token.
4. Leave Mode on **Review**, then click **Start**.

---

## Daily use
- **Week 1, Review mode.** It fills each form and highlights every field: green means filled, orange means it needs you, red means it couldn't fill. Finished forms wait as tabs in the agent window's **Ready to submit** group; open one (or press **Open tab** in the dashboard), check it and press Submit, and it logs the confirmation. After about 10–15 forms look right, switch to **Auto**.
- **Handing a job back.** A "Needs you" tab shows what it's waiting for (sign in, a CAPTCHA, a question) and a **Continue** button; the dashboard's Stuck cards have one too. Do the thing, press Continue, and the agent takes the tab back and carries on from that page, keeping everything you filled (it only fills empty fields). If it's busy, your job goes next. **Retry** instead starts over in a new tab.
- **Waiting tabs.** The queue pauses when 10 jobs are waiting for you (`navigator.park_limit` in `targets.yaml`). Waiting tabs are saved (job, the page they were on, why they're waiting), so after Chrome restarts they come back in the waiting window under their groups. A restart reloads the forms, so the agent fills each one again (keeping anything still there) before it waits for you. Close a single waiting tab yourself and it stays closed.
- **Auto mode.** It submits on Greenhouse, Lever and Ashby. Everything else stays in assist mode: it fills the page and you finish.
- **Dashboard** at http://127.0.0.1:8765:
  - Answer "Needs you" questions there; the job retries automatically.
  - Skip jobs you don't want, or **Delete** them for good (their history, answers, screenshots and files go too, and the scraper never brings them back). Tick several rows in the Queue or History to skip, delete or block them at once.
  - **Block** a company: its jobs leave the queue and it's never applied to again (`blocked_companies` in `targets.yaml`; delete a line to unblock).
  - See every application with a screenshot of the form as it was sent.
- **Jobs you find yourself**: paste the link in the dashboard's Queue (**Add job**), or open the posting and press **Add this job** in the popup. It goes to the front of the queue, skips the score filters and per-company cap, and gets its company, title, location and description from the page.
- **Fill this page** in the popup fills the application on the tab you're on right now.
- **History tab**: every job you applied to (or tried), with date, status, email confirmation, the résumé and cover letter that were sent, a screenshot, and every answer submitted. Filter, search, or export CSV.
- **Question bank tab**: every question seen on a form, grouped by wording, with how the agent answers it. "Needs an answer" lists the required ones nothing covers yet; answer once and every later form reuses it.
- **Claude answers its own questions.** Whenever a form turns up questions nothing answers (and every 15 minutes), Claude works through the question bank and the open "Needs you" questions on its own, from your profile and résumé only. Answers true on any form are saved to the bank (marked "Claude (from your profile)", so you can edit or forget them). Answers tied to one job are saved for that job, which goes back in the queue. Open-ended or follow-up questions are written on each form. Facts only you know stay with you, with a note saying what's needed. Every saved answer must quote its evidence from your profile or résumé, or be a plain "No / None" for something your record doesn't have; anything else is thrown out. Demographic questions only ever use your profile's EEO choices. **✦ Let Claude answer** in the dashboard runs it right away; `python -m agent selfanswer [--redo]` from the terminal.
- **Where Claude is used**: (1) open-ended screening questions ("Why us?") the rules can't answer, (2) reordering résumé bullets for a job, only when you press Tailor résumé, (3) cover letters when a form requires one, and (4) the dashboard's **✦ Suggest** button, which looks the company up on the web and drafts a 1–3 sentence answer from your profile and résumé (only facts you've given it). **Ask in Claude ↗** opens a new claude.ai chat with the question and copies your profile to the clipboard to paste.
- **Cover letters tab**: press **Cover letter** on any job (Queue, Ready, Stuck or History), or use **New cover letter** at the top of the tab for any posting: paste its link, or for WaterlooWorks and other postings behind a login, the company, title and description. The popup's **Cover letter** button does the same for the posting on your tab. Letters for postings you only paste or link aren't queued for applying. Claude writes only a short opening (one web lookup per company, saved and reused for that company's other jobs) and picks paragraphs from your library in `config/letter_blocks.yaml`, copied word for word, within the word budget (`cover_letter.words` in `targets.yaml`). Edit, then **Approve**; select any paragraph you like and **Save selected text to library** to reuse it. Set `cover_letter.require_approval: true` to make forms wait for an approved letter.
- `python -m agent harvest [N]` reads the forms of the top N Greenhouse/Lever jobs into the question bank without applying. After editing rules or `profile.yaml`, run `python -m agent harvest --reclassify`.
- **Nightly fixer.** A scheduled Claude Code task (3 am, in the Claude app's **Scheduled** sidebar) reads the day's failures (`python -m agent failures 24` prints the same report), looks at the screenshots, makes small fixes to the filler and rules with a test for each, commits each fix separately and pushes it to GitHub, and writes `data/fixer/<date>.md`. It never touches your uncommitted changes, never changes your profile or targets, and never applies to anything. After it changes something, restart `serve` and reload the extension.
- **3 am Claude in Chrome run.** A second scheduled task ("Co-op Agent: fill top 15 jobs in Chrome") reserves the 15 best queued jobs (`python -m agent top 15`), fills each one in your own Chrome with Claude in Chrome (résumé upload, work-auth answers, saved answers, short written answers from your profile), and leaves the filled forms open as tabs. It never presses Submit, signs in, creates accounts or solves CAPTCHAs; results show in the dashboard. Needs Chrome open with the Claude extension, the Claude app open, and the Mac awake.
- `python -m agent rescore` re-ranks the queue after you edit `targets.yaml` (`boost_keywords`, `categories`, `canada_boost`, `title_exclude`).
- Caps are 12 per day and 3 per company per 30 days, with a 1–2.5 minute gap between applications. Change them in `targets.yaml`.

## US work authorization
For a US work term you'd use a J-1 intern visa. UW co-op supports it through a third-party sponsor, and Canadians get it at the border, so the employer doesn't file an H-1B. That makes "require sponsorship?" ambiguous on forms.

The profile is set to the strictly accurate answer, "Yes". Where a form has a text box, it also adds the J-1 explanation. Some students answer "No" because the employer itself doesn't sponsor; that's your call. Change `needs_sponsorship` if you decide differently. Canadian jobs always get "authorized: Yes / sponsorship: No".

## When something goes wrong
- **"couldn't fill: …"** in the dashboard: a form used a widget the filler didn't recognise. Open the job, finish by hand, and click **I applied**. If a site keeps failing, add it to `exclude_companies` or tell me which ATS and I'll adapt the filler.
- **"couldn't find the application form"**: the page needs a login (Workday) or hides the form. Apply by hand from the dashboard link.
- **Tests:** `python tests/test_core.py`, and for the extension: `npm i jsdom && node tests/content_test.js && node tests/checkpoints_test.js && node tests/refill_test.js`

## Files
| Path | What |
|---|---|
| `config/profile.yaml` | everything the agent may say about you |
| `config/targets.yaml` | what to apply to, caps, pacing |
| `resume/master.tex` | your résumé (edit this; it's what every application sends unless you tailor one) |
| `agent/` | scraper, scoring, tailoring, answers, Gmail, server, dashboard |
| `extension/` | the Chrome extension |
| `data/` | local database, résumé and cover-letter PDFs, screenshots, tokens (never leaves your Mac) |

---

## Where postings come from
Switch any source on or off under `sources:` in `config/targets.yaml`. When two sources list the same job, the first one wins.

| Source | Covers |
|---|---|
| SimplifyJobs/Summer2027-Internships | The main US + Canada list (has the best tags) |
| vanshb03/Summer2027-Internships | Second-biggest US list |
| negarprh/Canadian-Tech-Internships-2027 | Main Canadian co-op list |
| speedyapply/2027-SWE-College-Jobs | US + international |
| Bobwillrule/Canadian-Internship-List | Straight from NVIDIA, Intel, Microsoft, Google career sites |
| Emjumaev/FAANG-2027-Internships-Tracker-Europe | Big tech in Europe |
| jordan-belfort-ai/New-Grad-and-Internships-2027 | US, Canada, UK, EU, India, Asia-Pacific, Latin America |
| speedyapply/2027-AI-College-Jobs | AI/ML internships, US + international |
| dreamworkhq/Tech-Internships-2027 (international) | Singapore, Asia, Latin America, Gulf, Europe (links via dreamworkhq) |
| sabersmash1412/singapore-internship-tracker | Singapore employers' own career sites |
| MyCareersFuture API | Singapore government job portal, tech internships only |
| simonesiega/european-tech-opportunities-2027 | Europe (mostly LinkedIn links) |
| ApplyGuy/2027-Internships | Smaller US list |
| Arbeitnow API | Germany + Europe, tech titles only |
| Hacker News "Who is hiring?" | Intern posts in this month's thread |
| Adzuna API (needs free key) | UK, Ireland, DE, NL, FR, CH, Canada, Singapore, India, Brazil, Mexico |
| `watch_companies` | Company boards directly: Greenhouse, Lever, Ashby, Workday, SmartRecruiters, Workable, Recruitee, Personio. Pre-filled with Gulf (Careem, Tamara, Salla, Foodics, Thndr), Asia (IMC, HRT, Jump, Flow Traders, Agoda, Lalamove, Ninja Van, Airwallex...) and Latin America (Nubank, Stone, Clara, QuintoAndar, Kavak...) employers |

The agent can't scrape these, so check them yourself:
- **WaterlooWorks**: most UW co-op jobs are only posted here.
- **LinkedIn and Indeed job alerts**: their terms forbid scraping. Set alerts for "intern 2027", then add companies you like to `watch_companies`.
- **Handshake, and company student/early-talent pages** (e.g. Shopify, Citadel, Jane Street): many of these programs open once a year.

**Outside Canada and the US** (Europe, Hong Kong, Singapore, the rest of Asia, the Gulf, Latin America): postings land in the dashboard as "new" and are never applied to until you click Approve, because your profile says you'd need a work permit. On those forms the agent answers work-authorization questions from the `other` block in `profile.yaml`. Move a region into `countries` in `targets.yaml` to auto-apply there.

**Language:** a posting is dropped when it requires a language that isn't in `profile.yaml → spoken_languages` (e.g. "fluent Mandarin required", JLPT/HSK), or when it's written in one (a German or Portuguese job description). "Mandarin is a plus" is fine. The check runs on the description when a source has it, and again on the job page before applying. Spanish is in your list, so Spanish-speaking roles in Latin America are kept for you to judge.

**Work permits to know about:** as a Canadian aged 18–35, you may qualify for youth-mobility permits in the UK, Ireland, Germany, Japan, Korea, Taiwan, Hong Kong, Mexico, Chile and others (search "International Experience Canada"). Singapore internships usually use a Training Employment Pass that the employer applies for. In the Gulf, the employer sponsors the visa.

**Manual places worth checking** (no public API, or scraping isn't allowed):
- **Gulf:** Bayt.com, GulfTalent, Naukrigulf, LinkedIn. Also the KAUST Visiting Student Research Program (VSRP, a paid research internship in Saudi Arabia that fits CV/ML work), MBZUAI, G42, TII (Abu Dhabi), Aramco and NEOM career pages.
- **Hong Kong / Singapore:** JobsDB, CTgoodjobs, the HKSTP Global Internship Programme, and GovTech / A*STAR internships in Singapore.
- **Latin America:** Gupy (most Brazilian "programa de estágio" listings), Vagas.com, Computrabajo, OCC Mundial (Mexico), and Mercado Libre's careers page.
