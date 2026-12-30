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

**Two modes** (the extension popup's **Mode**):
- **Blended** runs the queue, but only on the hiring systems it can finish: Greenhouse, Lever and Ashby (it presses Submit itself) and Workday (filled up to Submit; you press it). Everything else waits on the dashboard's **Support** page. Filling is done by rules; Claude writes cover letters and records what the rules couldn't do (see "When Claude is called").
- **Blended + Workday submit** is Blended that also presses Workday's final Submit: once the rules have filled every Workday page and reached the review page, it submits, like Greenhouse, Lever and Ashby. A Workday form the rules couldn't finish still goes to **Stuck**.
- Only jobs on Greenhouse's, Lever's, Ashby's and Workday's own sites are Blended's (`job-boards.greenhouse.io`, `jobs.lever.co`, `jobs.ashbyhq.com`, `*.myworkdayjobs.com` / `*.myworkdaysite.com`). A company careers page that embeds one (`stripe.com/jobs?gh_jid=…`) is moved to Greenhouse's own form when its board can be found, and otherwise listed on the Support page.
- **Blended, no Workday** is Blended without Workday: only Greenhouse, Lever and Ashby jobs are taken, and every one is submitted by the extension. Workday jobs stay in the queue (and on the dashboard) untouched until you switch back. No Workday accounts are made, and nothing waits for your Submit.
- **Support** turns the queue off. Open any job yourself: a **Co-op Support** button at the top right of the page fills the easy fields from your profile (no Claude), uploads the résumé you pick, and opens a chat in your Claude project. The dashboard's **Support** page is the reference sheet to keep open beside it. See "Support mode" below.

**What Blended does on its own:**
- Scrapes new postings every ~2 hours from about a dozen sources (see "Where postings come from") and filters them to Summer/Spring 2027 in Canada, the US or remote. Postings in Europe, Hong Kong, Singapore, the rest of Asia, the Gulf and Latin America are collected too, but wait for your Approve click. Postings that need a language you don't speak are dropped, and so are Master's / PhD-only ones (by title, by description when scraped, and again on the job page; one that also welcomes undergraduates is kept).
- Ranks postings with computer vision and ML first, and weighs recency heavily: a posting's boost halves every week (`recency` in `targets.yaml`). Scores are worked out again every time the queue is read (each job the agent picks, and the dashboard at most once a minute), so the order is always current score; jobs you added, and jobs waiting only on answers you just gave, go first. Only the best 1500 are kept (`queue_size`); the rest are dropped for good.
- Fills each form, uploads your master résumé as you wrote it (press **Tailor résumé** on a job to send that one a reordered copy; `resume.tailor: true` in `targets.yaml` does it for every job), and answers the screening questions.
- When the rules can't finish a page, Claude gets a fixed number of looks per job, in total: **1** on Greenhouse, Lever and Ashby, **3** on Workday (`claude.looks` in `targets.yaml`). A look's main job is to **record the problem** for the nightly fixer (which fields, what kind of widget, why the rules missed it, what rule would fix it); in the same call it also tries a fix (`claude.look_tries_fix: false` makes it record only). With no look left, the page is recorded as it is, without calling Claude, and the job goes to **Stuck**. Every record is kept, even when you then finish the form yourself.
- On Greenhouse, Lever and Ashby, presses Submit, pulls the email code from Gmail, and logs the confirmation.
- **Workday and other multi-page forms are filled by rules, not by Claude.** The filler knows Workday's own widgets (dropdown buttons, search boxes with nested categories, month / year boxes, the honeypot), presses **Add** for each job and school in your profile, fills them from `profile.yaml -> experience / education`, and presses **Next** itself when a page is complete. Claude is only called for a page the rules couldn't finish (3 looks per Workday job at most).
- **Accounts.** Most of the queue sits behind "create an account to apply" (every Workday employer has its own). On known hiring systems (Workday, iCIMS, Oracle Cloud, Eightfold, SmartRecruiters, Taleo, SuccessFactors...) the agent makes the account with your application email and a generated password, confirms the email from Gmail (link or code), and signs in on later visits. See "Accounts and passwords" below.
- Workday jobs are filled up to the final Submit and listed in the dashboard under **Ready to submit** or **Stuck**. The agent moves straight on to the next job.
- **No pile of tabs.** The agent works in one window that opens behind yours (a pinned "Co-op Agent is working" tab shows what it's doing). When a form is filled, the page it was on and what it held are saved and the tab is closed. **Open** in the dashboard brings it back in your own window, filled again without Claude, for you to check and submit. (`navigator.keep_tabs: true` in `targets.yaml` keeps every waiting tab open in a second window instead.)
- **When it runs.** Any time by default; the popup's **When** switch makes it start jobs only after you've been away from the keyboard for 5 or 15 minutes, and `schedule.hours` in `targets.yaml` can limit it to a time of day.
- **It learns.** What each form ended up holding is saved for that job, and a pick that came out the same on two different jobs of one hiring system becomes a rule there, so Claude isn't asked a third time (see "Where Claude is used").
- A banner at the top right of the page it's working on, the extension popup, and the dashboard's top bar all say what it's doing right now (and the countdown while it paces itself between jobs).

**What comes to you:**
- Questions no rule covers but your profile or résumé settles (a choice, yes/no, a date, a name) are answered by Claude in one call per form (`claude.factual_answers`, on by default). Anything it can't settle from those comes to you.
- **Questions for you** holds only tick boxes, choices and short facts your profile and saved answers don't settle. The same question on several forms is one card: answer once and every form waiting on it gets the answer (and it's reused on every later form). Questions on jobs that were applied to, skipped or filtered close by themselves.
- **Needs essay.** A question you'd answer in your own words ("Why us?", "Describe a project", "150 words max") never comes to Questions for you: its job goes to **Stuck** as "needs essay (N)" with the questions listed, and it doesn't count toward the queue's pause (`navigator.park_limit`). **✦ Write in Claude** copies all of that job's questions and its posting for one chat in your Claude project (no API call); paste Claude's reply back (its `=== 1 ===` sections fill the boxes), check it, and **Save essays**. The answers are kept for that job, and for the same question on the company's other jobs, never reused at other companies; the job goes back to the front of the queue and is submitted on the agent's next pass. (`claude.written_answers: true` would instead have Claude write them on the form.)
- **Your experience is your résumé** (`experience_policy: resume_only` in `profile.yaml`): "Have you worked for / been employed with X?", "submitted a paper?", "conducting research?", "other employers during the term?", "bound by a contract?" are answered No by the rules, and Claude answers experience the résumé doesn't show as No / none. Preferences (location, team, pay, travel) still come to you.
- CAPTCHAs you actually have to solve, and sign-ins the agent may not do itself: sign-in providers (Google, Microsoft, Apple, LinkedIn), career sites that aren't a known hiring system, and sites where your email already has an account with a password it doesn't know. An "I'm not a robot" box on the form itself doesn't stop the filling: the rest is filled and the tab waits under **Ready to submit** with "tick the box, then Submit". Solve or sign in on that tab and the agent notices and carries on by itself; you don't need to press Continue.
- The final Submit on Workday: **Open** the filled form, check it, press Submit.
- Every job on other hiring systems (iCIMS, Oracle, SmartRecruiters, company sites...): the **Support** page lists them for you to apply to yourself.
- Forms that showed errors.

**Hard rules:**
- It never invents an answer about you.
- Claude never presses the final Submit; the code refuses that click. Only you do, or the extension itself in Blended mode on Greenhouse, Lever and Ashby (and Workday in **Blended + Workday submit**).
- It only signs in or creates accounts on known hiring systems, with a password generated for that one site and kept in your Mac's Keychain. It never uses or makes an account on a sign-in provider (Google, Microsoft, Apple, LinkedIn...), never types a password you use anywhere else, and never sends a password to Claude or writes one to its database, plan, trace or logs. `accounts.create: false` in `targets.yaml` turns all of it off.
- It only follows a "confirm your email" link when the link goes back to the same hiring site the account was just made on.
- It never rewrites your résumé bullets. Every job gets the master résumé; a copy you ask to tailor is only reordered.
- It never clicks or solves CAPTCHAs. It does tell real ones apart from invisible ones (the "Protected by hCaptcha" badge on every iCIMS form), waits for "Checking your browser" pages and self-ticking checks to clear, and turns down cookie banners (reject / necessary only).

---

## Setup (about 20 minutes, once)

### 1. Install
```bash
brew install python tectonic          # tectonic compiles your LaTeX résumé (fetches packages itself)
cd coop-agent
$(brew --prefix)/bin/python3 -m venv .venv && source .venv/bin/activate   # Homebrew's Python, not macOS's 3.9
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
- `AGENT_NAV_EFFORT=medium`: how hard the navigator thinks on each look at a page (default `medium`). Each look is one API call, and a job gets at most `claude.looks` of them in total (1 on Greenhouse / Lever / Ashby, 3 on Workday).
- `AGENT_MODEL` / `AGENT_MODEL_FAST`: swap the models.

Optional: Adzuna, a large job-board aggregator covering the UK, Europe, Canada, Singapore, India, Brazil and Mexico. Get a free key at developer.adzuna.com, then:
```bash
echo 'ADZUNA_APP_ID=...' >> data/.env
echo 'ADZUNA_APP_KEY=...' >> data/.env
```

### 3. Make the profile, résumé and cover-letter library yours
Your copies are gitignored; the repo ships examples. Until you copy them, the agent runs on the examples.
```bash
cp config/profile.example.yaml config/profile.yaml
cp config/letter_blocks.example.yaml config/letter_blocks.yaml
cp resume/master.example.tex resume/master.tex
```
Then replace everything in them with your own facts, and fill the blanks in `config/profile.yaml`:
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
mac/build.sh                # builds Co-op Agent.app into /Applications (needs: xcode-select --install)
```
Open **Co-op Agent** from Applications. It runs the server and shows the dashboard in a Chrome window of its own (the dashboard has to be in Chrome to talk to the extension). Its menu bar icon has the pairing token (**Copy Pairing Token**), the next scrape, the log, Stop / Restart and **Open at Login**. Closing the dashboard window leaves the agent running; **Quit** stops it, and clicking the Dock icon brings the dashboard back.

- macOS asks once whether it may control Chrome (to bring an open dashboard to the front instead of opening another) and, if your résumé is on the Desktop, whether it may read that folder. It may ask again after you rebuild the app.
- The app runs the code in this folder, so changes to `agent/` need no rebuild. Rebuild after changing `mac/` or moving the folder.
- `python -m agent serve` in a terminal still works. If one is running, the app uses it and starts its own when that one stops.

### 6. Load the extension
1. Open `chrome://extensions` and turn on **Developer mode**.
2. Click **Load unpacked** and pick the `extension/` folder.
3. Pin the extension, open its popup and paste the pairing token.
4. Leave Mode on **Blended**, then click **Start**. (**Stop** stops at once: the form being filled stops mid-page, its job goes back to the queue, and its tab is left as it is.)

---

## Daily use
- **Blended.** Greenhouse, Lever and Ashby jobs are submitted for you; Workday jobs wait under **Ready to submit** (or are submitted too, in **Blended + Workday submit**). Jobs are taken in the order of Today's queue: the row marked **next up** goes next; rows marked **Blended skips** (waiting for your approval, on a system Blended doesn't do, or over the per-company cap) are passed over. Stuck jobs that go back in the queue (Retry, answered questions) are ranked by their score like the rest; only jobs you add yourself go first. Every filled field is highlighted: green means filled, orange means it needs you, red means it couldn't fill.
- **Opening a filled form.** Press **Open** on a Ready or Stuck card. The form opens in your window and the agent fills it again from your profile and the values saved for that job (a few seconds on one-page forms; on Workday it walks the pages to where it stopped). Check it and press Submit; the confirmation is logged. If it's waiting on something only you can do (a CAPTCHA, a sign-in), do it on that tab and the agent carries on by itself, or press **Continue** on its banner. **Retry** lets the agent try again in the background instead.
- **How many can wait.** The queue pauses when 20 jobs are waiting for you (`navigator.park_limit` in `targets.yaml`). Submit, skip or delete some and it carries on.
- **Dashboard** at http://127.0.0.1:8765:
  - Answer "Needs you" questions there; the job retries automatically.
  - Skip jobs you don't want, or **Delete** them for good (their history, answers, screenshots and files go too, and the scraper never brings them back). Tick several rows in the Queue or History to skip, delete or block them at once.
  - **Block** a company: its jobs leave the queue and it's never applied to again (`blocked_companies` in `targets.yaml`; delete a line to unblock).
  - See every application with a screenshot of the form as it was sent.
- **Jobs you applied to elsewhere**: History's **Add to History** takes a link, or the company and title (WaterlooWorks, an email, a careers fair), and the date you applied (today if empty). It's counted as you applying on that date. A link to a job already in the queue, under any of its addresses, is that job.
- **One posting, one job**: the same posting is often listed twice (two job lists, or another address: Workday's `/en-US/` and `/apply/applyManually`, `myworkdaysite.com` vs `myworkdayjobs.com`, a Greenhouse job on the company's own page). When any copy is applied to (by the agent, Support's Submit, **I applied**, or Add to History), the other copies leave the queue.
- **Jobs you find yourself**: paste the link in the dashboard's Queue (**Add job**), or open the posting and press **Add this job** in the popup. It goes to the front of the queue, skips the score filters and per-company cap, and gets its company, title, location and description from the page. On a hiring system Blended doesn't apply on, it's listed on the Support page instead.
- **Fill this page** in the popup fills the easy fields on the tab you're on right now, from your profile and saved answers (the same as Support's button; no Claude).
- **History tab**: every job you applied to (or tried), with date, status, email confirmation, the résumé and cover letter that were sent, a screenshot, and every answer submitted. Filter, search, or export CSV. The **Outcome** column says what happened after you applied (no reply yet, rejected, ghosted, online assessment, interview offered, I declined to interview, interviewed, rejected / ghosted after interview, offer, I declined the offer, accepted); set it per job, or tick several rows and use **Set outcome…**.
- **Right-click any posting** (a row in Today, Support or History, a Ready / Stuck card, the Next job bar) for **I applied**, **Skip posting** or **Delete posting**.
- **Funnel tab**: a Sankey chart of where your applications went, from Applications through interviews and offers to Rejected / Ghosted / Accepted. A job with no reply counts as ghosted after 30 days (change it on the tab: 2 weeks to never). Give it a title and press **Download PNG** for a 2400 px image. **Rejections are read from Gmail** (read-only) every couple of hours, and right away with **Check email for rejections** (or `python -m agent rejections`): an email that turns you down is matched to your applied job by company (sender and subject first) and, for a company with several, by title; it marks that job Rejected, or Rejected after interview if you'd marked it Interviewed. Outcomes you set otherwise stay. Each email is read once, so changing an outcome back sticks. Rejections that match no job in History (one you applied to outside the agent) are listed under the chart.
- **Question bank tab**: every question seen on a form, grouped by wording, with how the agent answers it. "Needs an answer" lists the required ones nothing covers yet; answer once and every later form reuses it.
- **Claude answers its own questions** (off by default; `claude.self_answer: true` makes it run by itself every 15 minutes and whenever a form turns up new questions). Claude works through the question bank and the open "Needs you" questions on its own, from your profile and résumé only. Answers true on any form are saved to the bank (marked "Claude (from your profile)", so you can edit or forget them). Answers tied to one job are saved for that job, which goes back in the queue. Open-ended questions stay with you (they're only written on each form when `claude.written_answers` is on). Facts only you know stay with you, with a note saying what's needed. Every saved answer must quote its evidence from your profile or résumé, or be a plain "No / None" for something your record doesn't have; anything else is thrown out. Demographic questions only ever use your profile's EEO choices. **✦ Let Claude answer** in the dashboard runs it right away; `python -m agent selfanswer [--redo]` from the terminal.
- **When Claude is called** (each is one API call): (1) cover letters when a form requires one (uploaded into the cover-letter slot as a PDF), (2) looks at pages the rules couldn't finish, at most `claude.looks` per job, each one recorded for the nightly fixer, and only what you press yourself: (3) **Tailor résumé**, (4) **✦ Let Claude answer**, and (5) the dashboard's **✦ Suggest** button, which looks the company up on the web and drafts a 1–3 sentence answer from your profile and résumé (only facts you've given it). **Ask in Claude ↗** copies the question and the job and opens your Claude project (`support.claude_project`), which already holds your profile and résumé.
- **What it remembers.** Before leaving a page the agent notes what each field held. Values the rules didn't produce (Claude's picks, written answers, what you typed) are kept for that job, so reopening it needs no Claude. A short or multiple-choice value that came out the same on two different jobs of one hiring system becomes a rule there (shown in the Question bank as "learned from earlier forms"; **Forget answer** removes it). Long text, demographic and consent questions, sensitive fields and passwords are never learned.
- **Cover letters tab**: press **Cover letter** on any job (Queue, Ready, Stuck or History), or use **New cover letter** at the top of the tab for any posting: paste its link, or for WaterlooWorks and other postings behind a login, the company, title and description. The popup's **Cover letter** button does the same for the posting on your tab. Letters for postings you only paste or link aren't queued for applying. Claude writes only a short opening (one web lookup per company, saved and reused for that company's other jobs) and picks paragraphs from your library in `config/letter_blocks.yaml`, copied word for word, within the word budget (`cover_letter.words` in `targets.yaml`). Edit, then **Approve**; select any paragraph you like and **Save selected text to library** to reuse it. Set `cover_letter.require_approval: true` to make forms wait for an approved letter. Every uploaded letter (Blended, Support, /apply) is followed by your portfolio in the same PDF (`cover_letter.portfolio`: the PDF your editor builds from `~/Desktop/Resume/portfolio/portfolio.tex`, compiled here if you saved it or an image after the last build). The agent keeps that PDF plus smaller copies with lighter images (same layout; rebuilt within a minute of any change, in `data/portfolio/`) and sends the best one that fits the hiring system's upload cap (`cover_letter.portfolio_caps_mb`: Ashby 50 MB, Lever/Greenhouse/Workday/SmartRecruiters 10, Workable/SuccessFactors 5, iCIMS 2, Oracle/Taleo 1, anything else 5); if none fits, the letter goes alone. The tab's PDF view shows exactly what's sent.
- `python -m agent harvest [N]` reads the forms of the top N Greenhouse/Lever jobs into the question bank without applying. After editing rules or `profile.yaml`, run `python -m agent harvest --reclassify`.
- **Nightly fixer.** A scheduled Claude Code task (3 am, in the Claude app's **Scheduled** sidebar) reads the day's failures and recorded issues (`python -m agent failures 24` prints the same report; `issues` lists every page the rules couldn't finish, with Claude's note on what rule would fix it), looks at the screenshots, makes small fixes to the filler and rules with a test for each, commits each fix separately and pushes it to GitHub, and writes `data/fixer/<date>.md`. It never touches your uncommitted changes, never changes your profile or targets, and never applies to anything. After it changes something, restart `serve` and reload the extension.
- **`/apply 10` in Claude Code** (in this folder, with Claude in Chrome on). The skill (`.claude/skills/apply/SKILL.md`) reserves 10 jobs with `python -m agent top 10 --apply` (`/apply 10 other`: only hiring systems Blended doesn't do) and works through them in your Chrome, aiming for 10 submitted. It only picks jobs it can finish: a role that fits (`targets.yaml -> apply`: the title names software / ML / AI / embedded / robotics / data work and none of the weak fits), a posting whose own text was read and checked (term, length, degree, year, graduation window, language, province, US sponsorship, closed; a page that can't be read is passed over), no CAPTCHA site (BambooHR), not a copy of something you applied to, and no account wall it can't pass: Workday accounts are made by the extension during the run, every other site that needs one goes to **Accounts to make** (below). A job that still turns out unworkable is recorded and replaced with the next one (`top 1 --apply`). `top N --apply --dry` shows the picks without reserving them. For each page of each form it runs the extension's rules-only fill and résumé upload (`coop.fill(url)` in the dashboard tab, any Mode), which says which required fields are still open, so Claude fills only those, answering by `data/claude_project/instructions.md`. Sign-in and create-account pages go to the extension's own account step (`coop.account(url, id)`: its Keychain password and Gmail confirmation; Claude never sees the password). It submits when everything is filled from your facts and records each job (`python -m agent record`): applied, or under Ready to submit / Stuck. CAPTCHAs are always left for you. What it submits counts as **you** applying that day, not the agent: only the Blended queue's own applications count toward the agent's daily cap.
- **Every new posting's page is read when it's scraped** (and before /apply takes it): Master's / PhD-only, 6+ month terms, upper-year, other graduation years, other terms, other provinces' students, US jobs without sponsorship and closed postings never reach the queue, the dashboard or the Support page. `python -m agent precheck N --all` re-reads the top N queued.
- **3 am Claude in Chrome run (paused).** It's switched off in the Claude app's **Scheduled** sidebar, because the extension now does the same work, including accounts, which that run may never do. If you turn it back on: a second scheduled task ("Co-op Agent: fill top 15 jobs in Chrome") reserves the 15 best queued jobs (`python -m agent top 15`), fills each one in your own Chrome with Claude in Chrome (résumé upload, work-auth answers, saved answers, short written answers from your profile), and leaves the filled forms open as tabs. It never presses Submit, signs in, creates accounts or solves CAPTCHAs; results show in the dashboard. Needs Chrome open with the Claude extension, the Claude app open, and the Mac awake.
- `python -m agent rescore` re-ranks the queue after you edit `targets.yaml` (`boost_keywords`, `categories`, `canada_boost`, `j1_multiplier`, `title_exclude`).
- **J-1 hosts** (`config/j1_hosts.yaml`): US employers that take interns on a J-1. A US job at one of them, or one whose posting says it sponsors J-1s, scores `j1_multiplier` (1.25, so +25%) times as much. Add or remove names freely; `not_hosts` lists look-alikes that aren't the same employer.
- **The server restarts itself** when a file in `agent/` changes (a commit, the nightly fixer, a pull): it waits for the change to compile and for running requests to finish, then restarts in place (in the app or the terminal it runs in).
- Caps are 20 per day and 3 per company per 30 days, with a 25–45 second gap between applications (`caps` and `pacing_seconds` in `targets.yaml`).

## Support mode
For jobs Blended doesn't take (or any job you'd rather do yourself). Switch the popup's **Mode** to **Support**; the queue stops.

- **On the job page:** a **Co-op Support** button at the top right (on pages that look like a job or an application; **hide on this site** removes it there). It opens a small panel:
  - **2030 / 2031**: which graduation year the résumé and the form answers use. 2031 uploads a copy of your résumé that says "Expected 2031" and answers graduation questions with April 2031.
  - **Fill easy fields**: one pass of the rules over the page (name, contact, address, school, work authorization, work history, saved answers). No Claude, never Submit. A page it fills completely (nothing red, nothing left for you, and the way on is Next / Continue) goes on to the next page by itself, so a multi-page form takes one press; it stops on the first page that needs you. Orange fields are yours, red ones didn't take. A cover letter box gets the job's letter with your portfolio after it.
  - **Upload résumé here**: puts the résumé you picked into the page's résumé box.
  - **Ask Claude in my project ↗**: copies the job's details (title, link, the page's text) and every essay box on the page as numbered questions (or just the text you selected), and opens your Claude project; start a chat and paste. Paste Claude's reply into the panel and **Put the answers in the page** fills those boxes, outlined orange for you to read over.
  - **When you press Submit**, what you typed (written answers and picks; never passwords or contact basics) is kept for that job, matched to the queue's job by its link. When the thank-you page replaces the form, the job is marked "applied yourself" in History by itself.
  - **Reference sheet ↗**: the dashboard's Support page.
- **The Support page** (dashboard → **Support**, next to Today), to keep open beside the job. Nothing on it calls Claude except the cover letter button.
  - **Next job** at the top: the first row of the job table below, with its score, why, and the same buttons. **Jump to table** goes down to the table; **Back to top** comes back up.
  - Your résumé (2030 or 2031): open, download, or drag it onto an upload box. If a drop doesn't take, download it and drag it from Chrome's downloads bubble or Finder.
  - **Cover letter**: paste a link (or company, title and description) for a PDF in your LaTeX layout, built from your paragraph library. It downloads as `Company_Cover_Letter.pdf` as soon as it's ready, and you stay on Support. Recent letters are listed below: click **📄 PDF** to download one again, or drag it onto the form. A job's **Cover letter** button in the Support table works the same way.
  - **Jobs to apply to yourself** comes next (see below), then **Basic info**: every fact a form asks for (name, contact, address, school, graduation, work term, work authorization...). Click a value to copy it.
  - **Résumé entries**: each job, project and school with its dates and bullets as plain text, for forms that make you type your history in again. Click a line to copy it, or copy a whole description.
  - **I applied** (anywhere in the dashboard) on a job you did yourself puts it in History with today's date, as "applied yourself". Today shows two counts: **Agent applied today** (what the daily cap counts) and **You applied today**.
  - **Jobs to apply to yourself**: the queue on other hiring systems (or **All jobs**), in the same table as Today's queue: same order, scores and reasons, filters, search and ticking several at once, with Open, Ask Claude, Cover letter, I applied and Skip. Job links on Today and Support open in one jobs window: the first makes it, the next ones open as new tabs in it, even several clicks in a row (⌘-click opens a normal tab).
- **Your Claude project** (`support.claude_project` in `targets.yaml`), for application questions and cover letters: everything it needs is in `data/claude_project/`, rewritten each time you open the Support page. Paste `instructions.md` into the project's instructions (the requirements for answers: facts only, your quick facts like GPA, work term and work authorization, what to write for each kind of question, your voice), and add `profile.yaml` and your résumé PDF as the project's files. Re-upload them after you change your profile or résumé. You open the project from the Co-op Support button on a job page (**Ask Claude in my project**) or a job's **Ask Claude** on the Support page.

## Accounts and passwords
- **What happens.** On a sign-in or Create Account page of a known hiring system, the extension asks the local agent for that site's email and password and types them itself: Create Account the first time (ticking the terms box, never the marketing ones), Sign In afterwards. If the site emails a link or a code, it's read from Gmail. "This email already has an account" switches to signing in; a wrong password stops at once rather than risk a lockout, and the job goes to Stuck telling you what to do.
- **Which email.** `profile.yaml -> contact.email` (your Gmail), so confirmations land where the agent can read them.
- **Where the passwords are.** In your Mac's login Keychain: open **Keychain Access** and search for **coop-agent**. One entry per site, 18 random characters. The dashboard's **Accounts** tab lists the sites and their status (never the passwords); **Forget** deletes a saved password.
- **Where they are not.** Not in `data/agent.db`, not in any file in this folder, not in a prompt, screenshot note, plan, trace or log. The extension's worker only hands a password to the agent's own tab, for the host the browser itself reports.
- **Where it won't make one.** Sign-in providers, and career sites that aren't a known hiring system (Tesla, TikTok, Amazon and the like) unless you set `accounts.other_sites: true`. For those, sign in once in Chrome yourself: the agent works in your browser, so it stays signed in and one sign-in covers every job on that site.
- **What only you can do.** CAPTCHAs, an account your email already had with a password you chose, and anything asking for ID, payment or a phone verification.
- **Accounts to make** (dashboard → Accounts, or `python -m agent accounts`). Sites where good jobs wait behind an account the agent can't make by itself (iCIMS, Eightfold, SuccessFactors, Taleo, UKG...) or where making it went wrong (your email already had an account there). **Make it** opens a job there in your window and lets the extension create the account (do anything only you can on that tab). Or make it yourself: **Copy password** (`accounts copy HOST`) puts the site's Keychain password on your clipboard without showing it; create the account, or reset the old one's password, with it, then **Done** (`accounts done HOST`). From then on /apply takes that site's jobs and signs in by itself. **Skip** (`accounts skip HOST`) stops listing a site.


## US work authorization
For a US work term you'd use a J-1 intern visa. UW co-op supports it through a third-party sponsor, and Canadians get it at the border, so the employer doesn't file an H-1B. That makes "require sponsorship?" ambiguous on forms.

The profile is set to the strictly accurate answer, "Yes". Where a form has a text box, it also adds the J-1 explanation. Some students answer "No" because the employer itself doesn't sponsor; that's your call. Change `needs_sponsorship` if you decide differently. Canadian jobs always get "authorized: Yes / sponsorship: No".

## When something goes wrong
- **"couldn't fill: …"** in the dashboard: a form used a widget the filler didn't recognise. Open the job, finish by hand, and click **I applied**. If a site keeps failing, add it to `exclude_companies` or tell me which ATS and I'll adapt the filler.
- **"couldn't find the application form"**: the page hides the form or needs a sign-in the agent may not do. **Open** it, sign in or click through to the form, and the agent carries on.
- **A Workday page keeps coming back as Stuck**: Workday changes its pages now and then. The Stuck card says where it stopped; finish that page by hand and press Continue, and tell me (or let the nightly fixer look at it) so the filler is adapted.
- **After a fix to the extension's files**, the extension reloads itself between jobs (the server reports a new version). Only a version older than 15 Nov 2026 needs one reload by hand in `chrome://extensions`.
- **Tests:** they always use the example profile, letters and résumé (`COOP_AGENT_EXAMPLE=1`), never yours. `python tests/test_core.py`, and for the extension: `npm i jsdom && for t in content checkpoints refill workday worker waterlooworks support support_essays; do node tests/${t}_test.js; done`

## Files
| Path | What |
|---|---|
| `config/profile.yaml` | everything the agent may say about you (gitignored; `profile.example.yaml` is the template) |
| `config/letter_blocks.yaml` | your cover-letter paragraphs (gitignored; `letter_blocks.example.yaml` is the template) |
| `config/targets.yaml` | what to apply to, caps, pacing |
| `~/Desktop/Resume/Resume_2030.tex`, `Resume_2031.tex` | your résumé (edit these; `resume.files` in targets.yaml points at them, and the PDF VS Code builds into `build/` is what every application sends unless you tailor one) |
| `~/Desktop/Resume/portfolio/portfolio.tex` | your portfolio (`cover_letter.portfolio`); its built PDF, or a lighter copy of it, follows every cover letter |
| `resume/master.tex` | fallback copy, used only when those files can't be found (gitignored; `master.example.tex` is the template) |
| `agent/` | scraper, scoring, answers, work history, accounts vault, learning, Gmail, server, dashboard |
| `extension/` | the Chrome extension |
| `mac/` | the Mac app that runs the server (`build.sh` builds and installs it; its log is `~/Library/Logs/Co-op Agent.log`) |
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
| Hacker News "Who is hiring?" | Internships in this month's and last month's threads, each linked to the company's own posting (a post listing several intern roles gives one job per role); posts that only mention interns in passing are left out |
| LinkedIn (public job search, no account) | Internships posted in the last week for the searches under `job_boards` in `targets.yaml`, read every `job_boards.every_hours` (12) |
| Indeed and Glassdoor (no account) | The same searches, read by the extension in your Chrome (both block scripts); see below |
| Adzuna API (needs free key) | UK, Ireland, DE, NL, FR, CH, Canada, Singapore, India, Brazil, Mexico |
| `watch_companies` | Company boards directly: Greenhouse, Lever, Ashby, Workday, SmartRecruiters, Workable, Recruitee, Personio. Pre-filled with Gulf (Careem, Tamara, Salla, Foodics, Thndr), Asia (IMC, HRT, Jump, Flow Traders, Agoda, Lalamove, Ninja Van, Airwallex...) and Latin America (Nubank, Stone, Clara, QuintoAndar, Kavak...) employers |

### LinkedIn, Indeed and Glassdoor
One list of searches for all three: `job_boards` in `targets.yaml` (keywords, places, how often). No account is made or used on any of them. They're sign-in providers, like Google, so the agent never touches those accounts (`agent/vault.py`).
- **LinkedIn** is read by the scraper from LinkedIn's public job search (internships posted in the past week), at most every `job_boards.every_hours`.
- **Indeed and Glassdoor** block scripts, so the extension reads their search pages in your own Chrome, in a background tab of the agent's window, at a person's pace, every `job_boards.every_hours`, whether or not the queue is running (or now: **Indeed + Glassdoor** in the popup). A "Just a moment" check that clears by itself is waited for; one that wants a click is never touched: that site is skipped for the run and you're notified to open it once yourself. Indeed's "apply on company site" links are followed to the employer's page.
- **The company's own board.** LinkedIn only shows signed-in people where its Apply button goes, and Indeed's and Glassdoor's links stay on their sites. So each job is looked up on the company's Greenhouse, Lever or Ashby board by title, and when it's there, it's queued at that form and Blended applies. Which board a company has (or that it has none) is remembered for two weeks in `data/board_lookup.json`. The rest (Easy Apply, Workday, iCIMS and other career sites) are listed on the **Support** page.
- Only internship titles are taken from Indeed and Glassdoor (a thin search is padded with other jobs), and every job goes through the same filters and job-page check as the other sources.

### WaterlooWorks (Employer-Student Direct)
These are the WaterlooWorks postings where you apply to the employer yourself, which is what the agent does. The extension reads them by itself every `sources.waterlooworks` hours (6), whether or not the queue is running, or right away with **WaterlooWorks postings** in the popup (or **WaterlooWorks** in the dashboard). It opens the postings page in its own window, turns on **My Program**, goes through the results, and reads every posting for your work term. WaterlooWorks calls May to August "Spring", so `Spring 2027` and `Summer 2027` in `targets.yaml` both mean its `2027 - Spring`. It only reads: nothing on WaterlooWorks is applied to, saved or changed.

- "Apply direct by website" postings are queued at the employer's own link, with a score boost (`waterlooworks_boost`), since they're aimed at UW co-op students.
- "Apply direct by email" postings are listed with an **Email** button and a **Cover letter** button; sending is yours.
- The application deadline is kept: postings due within a week rank higher, and ones past their deadline drop out. The queue's **WaterlooWorks** filter shows them all with their due dates.
- Postings that ask only for Intermediate or Senior students are kept but ranked lower (you're in first year); ones that require an 8-month term are filtered out.
- A posting already in the queue from another list is tagged with its WaterlooWorks deadline instead of being added twice.
- `sources.waterlooworks` in `targets.yaml`: a number of hours (every that many hours), `daily` (every 20 hours), `manual` (only when you press the button), or `off`.
- **Signing in.** When WaterlooWorks has signed you out, it goes through UW's single sign-on (`adfs.uwaterloo.ca`), which lets you straight back in while your UW sign-in is still valid. Between runs, a light request every 15 minutes keeps WaterlooWorks from signing you out. When UW asks for your password (and Duo), you get one notification a day: click it (or press the popup's button) and UW's sign-in opens in your window; once you're through, the postings are read by themselves. It never types your UW password: UW also needs Duo on your phone, and that password is your Quest and UW email password too.

The Full-Cycle Service postings (where you apply inside WaterlooWorks itself) aren't covered.

The agent can't scrape these, so check them yourself:
- **LinkedIn and Indeed job alerts**: their terms forbid scraping. Set alerts for "intern 2027", then add companies you like to `watch_companies`.
- **Handshake, and company student/early-talent pages** (e.g. Shopify, Citadel, Jane Street): many of these programs open once a year.

**Outside Canada and the US** (Europe, Hong Kong, Singapore, the rest of Asia, the Gulf, Latin America): postings land in the dashboard as "new" and are never applied to until you click Approve, because your profile says you'd need a work permit. On those forms the agent answers work-authorization questions from the `other` block in `profile.yaml`. Move a region into `countries` in `targets.yaml` to auto-apply there.

**Language:** a posting is dropped when it requires a language that isn't in `profile.yaml → spoken_languages` (e.g. "fluent Mandarin required", JLPT/HSK), or when it's written in one (a German or Portuguese job description). "Mandarin is a plus" is fine. The check runs on the description when a source has it, and again on the job page before applying. Spanish is in your list, so Spanish-speaking roles in Latin America are kept for you to judge.

**Work permits to know about:** as a Canadian aged 18–35, you may qualify for youth-mobility permits in the UK, Ireland, Germany, Japan, Korea, Taiwan, Hong Kong, Mexico, Chile and others (search "International Experience Canada"). Singapore internships usually use a Training Employment Pass that the employer applies for. In the Gulf, the employer sponsors the visa.

**Manual places worth checking** (no public API, or scraping isn't allowed):
- **Gulf:** Bayt.com, GulfTalent, Naukrigulf, LinkedIn. Also the KAUST Visiting Student Research Program (VSRP, a paid research internship in Saudi Arabia that fits CV/ML work), MBZUAI, G42, TII (Abu Dhabi), Aramco and NEOM career pages.
- **Hong Kong / Singapore:** JobsDB, CTgoodjobs, the HKSTP Global Internship Programme, and GovTech / A*STAR internships in Singapore.
- **Latin America:** Gupy (most Brazilian "programa de estágio" listings), Vagas.com, Computrabajo, OCC Mundial (Mexico), and Mercado Libre's careers page.
