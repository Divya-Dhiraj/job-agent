# Decisions

Defaults and answers recorded while building. Newest at the bottom of each section.

## User answers (§15) — 2026-11-23
| # | Question | Answer |
|---|---|---|
| 1 | Resume Matcher fork | `~/Projects/Resume-Matcher`, running in Docker (`resume-matcher-local` image; backend :8000, dashboard :3000). Tailored CVs/letters are exported to `~/Desktop/Resume Matcher/<Company>/`. |
| 2 | CV source | **Three base CVs inside Resume Matcher**, chosen per job: analyst (`Master_CV.docx`), developer (`SDE_Master.docx`), AI (`Master_CV_AI.docx`). Read live from RM's API — no separate `master_cv.json` copy (user's decision, 2026-11-23). |
| 2 | Languages | German **A1–A2**; English assumed fluent (C1+) — to confirm in Phase 1. |
| 3 | Location | All of Germany, onsite / hybrid / remote. |
| 3 | Agencies | Skip recruitment agencies (default). Blacklist: none yet. |
| 4 | Sending | **Approve every application** on Telegram — no auto-send, including A-tier. |
| 5 | Cap / thresholds | Defaults: 15/day, A ≥85, B ≥70. |
| 6 | Excel | Local folder `~/JobSearch/Job_Tracker.xlsx` (default; keeps personal data off iCloud). |
| 7 | Telegram | Pending — asked at Phase 4. |
| 8 | Gmail OAuth | Pending — walked through at Phase 6/7. |
| 9 | Opus in Claude Code | Yes (this build session runs on Opus 5.5). Opus used for task K and big-interview prep. |

## Defaults chosen by Claude Code
- **German-level filter:** with A1–A2, jobs whose JD requires German B2 or higher ("fließend", "verhandlungssicher", "sehr gute Deutschkenntnisse", C1/C2) are filtered out; "Deutsch von Vorteil / nice to have" passes. German-language JDs are kept only if extraction says German ≤ A2 is acceptable — in practice most get filtered, which is intended.
- **CLI:** plain `argparse` (`jobagent <command>`), no extra dependency.
- **Dependencies are added per phase** (`uv add` when the phase needs them) so early phases stay light; `python-jobspy` pulls pandas/numpy.
- **Keychain service name:** `jobagent`. Keys: `gemini_api_key`, `telegram_bot_token`, `telegram_chat_id`, `google_oauth_token`.
- **Claude CLI model aliases** (`sonnet`, `opus`) are used in `models.yaml` for Claude tasks, so the CLI resolves the current Sonnet/Opus; Gemini tasks use explicit model IDs.
- **Git:** repo initialised locally, no remote. Personal data folders are gitignored.
- **Gemini fallback (2026-11-23):** `gemini-3.8-flash` kept returning 503/504 "high demand" on setup day, so `gemini-3.5-flash` was added as the next fallback for jd_extract, match_score, quality_gate and screening_answer. The client now backs off and retries on 500/503/504 as well as 429.

## Build decisions (2026-11-23)
- **No `master_cv.json`.** The user keeps their CVs in Resume Matcher; scoring, fact-checking and interview prep read the chosen base CV live from RM (`GET /api/v1/resumes?resume_id=`). Edits in the dashboard flow through automatically. Contact details are stripped before any prompt (`BaseCV.as_text`).
- **Base-CV choice is local code** (`master_select.py`): longest role keyword in the title (from `search_terms.yaml`, each role has `master:`), then generic title words, then JD keyword counts, else `analyst`. Developer titles with an AI term (e.g. "AI Software Engineer") go to the AI CV. Data Scientist → AI CV; Data Engineer → developer CV; BI/Analytics Engineer → analyst CV.
- **No new `/tailor` endpoint in the fork.** RM already exposes the exact flow the dashboard uses: `POST /jobs/upload` → `POST /resumes/improve/preview` (cover letter + review, `extrapolation_mode=conservative`, `output_language` = JD language) → `POST /resumes/improve/confirm` → PDFs from `/resumes/{id}/pdf` and `/cover-letter/pdf`. Reusing it means zero changes to the user's app; confirm also triggers RM's own export to `~/Desktop/Resume Matcher/<Company>/<Role>/`. Failed QA attempts are deleted from RM before retrying.
- **RM's LLM is not changed by the agent.** It currently uses `gemini_cli` / gemini-3.5-flash via the host bridge on :11435; the fork already supports `claude_code_cli` through the same bridge. Switching to Claude Sonnet (+ Gemini fallback) is a settings change in RM that also affects manual dashboard use. **User decided (2026-11-23): keep RM's current settings** — tailoring stays on RM's configured provider; the agent never changes RM settings. The `tailor` entry in `models.yaml` is therefore unused by the RM flow.
- **Arbeitsagentur API:** the spec's `/pc/v4/jobs` now returns 403. Search uses `/pc/v6/jobs` (response key `ergebnisliste`, fields `stellenangebotsTitel`, `firma`, `referenznummer`, `stellenlokationen`), details use `/pc/v4/jobdetails/{base64(refnr)}`. Same public `X-API-Key: jobboerse-jobsuche`. Honest User-Agent, no app impersonation. `zeitarbeit=false&pav=false` when agencies are skipped.
- **Extra portal adapters beyond the spec:** SuccessFactors Career Site Builder RSS (`/services/rss/job/?keywords=`, e.g. basf.jobs) and Phenom (`eagerLoadRefineSearch` JSON embedded in search pages, e.g. careers.allianz.com). Many DAX companies use these instead of the API-first ATSs. Avature (Siemens) and custom portals stay board-only for now.
- **ATS detection order:** URL fingerprints → careers page (links/platform fingerprints/JSON-LD) → slug probes on public APIs. A slug-probe match must return jobs whose company name matches (rapidfuzz ≥80), so a guessed slug can't attach another company's board.
- **Dedupe:** description-hash matches only merge postings of the same company (identical boilerplate across different employers must not merge). Company portals > Arbeitsagentur > JobSpy/alerts for the canonical record.
- **German filter for A2:** regex rules on the JD (DE + EN phrasings) plus the LLM's `german_level_required`; German-language JDs pass only with an English-workplace or "German optional" signal. Threshold `reject_if_german_required_at_least: B2`.
- **Backlog:** jobs not processed in a run (LLM quota, `max_llm_jobs_per_run: 150`, crash) are retried by later runs for 3 days, so nothing is silently lost.
- **Quality gate coverage** is measured against must-haves the base CV actually supports ("achievable"); raw coverage below 70% is a warning, since adding unsupported keywords would be fabrication.
- **Form pre-fill never ticks consent boxes on its own.** The Telegram "Submit?" message lists which privacy/consent boxes will be ticked; the user's tap on Submit is the consent. Unknown required questions are asked on Telegram (reply to the message) and saved to `answer_bank.yaml` → `custom`.
- **Telegram pairing** uses a one-time code (`jobagent telegram setup`), so only the user's chat can claim the bot; button presses are allowlist-checked too. "Edit" opens the tailored CV in the RM dashboard on the Mac (a phone can't open localhost).
- **Edit links / Excel:** tracker at `~/JobSearch/Job_Tracker.xlsx`, written atomically; "My notes" is read back before each rewrite.
- **launchd:** plists generated in `launchd/`; installed only when the user says so (`jobagent launchd install`). `com.jobagent.resumematcher` runs `launchd/ensure_resume_matcher.sh` (Docker, container, and RM's LLM bridge on :11435). `pmset` needs sudo, so the user runs it.
- **Claude CLI calls** run with `--tools ""`, `--safe-mode`, `--no-session-persistence` in a temp cwd, retry twice on HTTP 529 "overloaded".
- **Synthetic fixtures** (format from public docs, until a live tenant is recorded): Workday, Recruitee, generic JSON-LD page. All others are recorded live responses (trimmed).
- **Quality gate model (2026-11-23):** Resume Matcher writes with Gemini (user kept RM's settings), so the independent fact check (task F) runs on Claude Sonnet first, then Gemini 3.8 / 3.5 Flash as fallbacks. ≤15 checks/day plus retries fits the Claude plan. Also: Gemini free-tier 503 "overloaded" errors were frequent on setup day.
- **gemini-3.8-flash removed from task chains (2026-11-23):** every call returned 429 RESOURCE_EXHAUSTED on the user's free key (0 successes in a day), so it isn't usable on this free tier. Scoring, screening answers and the gate's backup now use gemini-3.5-flash, with flash-lite as fallback. Revisit if AI Studio shows a 3.8 free quota.
- **Tailoring mode + fact base (2026-11-23):** live tests showed RM's default "full" mode inserting job-ad skills the user lacks (Pydantic, Qdrant, "clinical data analysis"). The agent now requests RM's `nudge` mode per call (`tailor_prompt` in `config/resume_matcher.yaml`; RM settings untouched). The fact check now treats all three base CVs as true facts, since RM's drafts legitimately draw on details that live in another CV version.
- **Content check is advisory (user decision, 2026-11-23):** "don't care about what Resume Matcher is doing." Fabrication/coverage/page-count findings are shown as notes on the Review card and Telegram card; they no longer block or trigger regenerations. Blocking remains only for technical failures: CV/letter PDF missing or broken, empty letter, letter naming the wrong company/role. (`quality_gate.BLOCK_ON_CONTENT = False`.) This overrides the spec's "fabrication = hard fail".
- **Big-company portals (2026-11-23):** new readers — `beesite` (Mercedes-Benz public search API; the `-intranet` host and `corpintra` links are refused because they are the employees' internal board), `sitemap` (job pages listed in a site's robots.txt sitemap; opens only the newest ≤40 unknown pages per run; JSON-LD or page text), `oracle` (Oracle Recruiting Cloud public REST, E.ON), `avature` (Siemens Energy's Germany list; job pages read for text). Hand-wired list in `config/portals_manual.yaml`. Deliberately NOT wired: SAP and Deutsche Telekom (403 to automated clients), Infineon (robots.txt disallows /), Siemens (search returns only 6 results per page — paging would be hundreds of requests), BMW/Zalando/Deutsche Bank/Adidas/Henkel/Bayer (JavaScript-only, no feed or job sitemap). They stay covered via LinkedIn/Indeed/Glassdoor/Arbeitsagentur.
- **Telegram/app round 3 (2026-11-23):** companies grouped by category (seed category; discovered from boards; added by you); add company by name (portal detection from name/likely domains) or careers link; scoring skips companies that already have an application in progress (`caps.skip_companies_in_progress`); the Applications list shows only applications confirmed by email (received or later), submitted-but-unconfirmed ones are a separate count; role assistant (`assistant.py`, task `role_answer`: Claude Sonnet → Gemini) answers form questions from the job ad + tailored CV + all CV versions + answer bank, never inventing facts; unknown free-text form questions get a drafted answer to approve (stored per application in `form_answers`), simple facts go to the global answer bank; "Open form on Mac" (visible, pre-filled browser, never submits) and "Filled answers" (copyable values + link).
- **"Applied" only by email (user, 2026-11-23):** sending/submitting sets status `submitted`; only a confirmation email classified as `received` (gmail_poll) means applied — shown as "✅ applied (confirmed)". There is no manual "mark applied"; "I submitted it" sets `submitted`. Approved-but-self-submitted applications are matched too. Old `applied` rows were migrated to `submitted`.
- **Email address change:** all three Resume Matcher base CVs updated to the connected Gmail address (the connected Gmail, so confirmations are seen); backup in data/backups/rm_master_cvs_*.json. Open applications' tailored CVs/letters refreshed via `tailor.refresh_contact_details`. Allianz (already submitted with the old CV) left as sent.
- **CAPTCHAs:** form submit detects CAPTCHA frames and stops; the user finishes via "Open form on Mac". Never bypassed. Submit now clicks the button labelled Submit/Apply (Ashby has an earlier "Upload file" submit-type button).
- **Round 5 (2026-11-23):** settings in Telegram are one screen per setting with plain-words help and preset choices; Yes/No answers are full sentences. Documents library (`documents.py`, profile/documents/, send files to the bot); pre-fill attaches CV → CV field, letter → letter field or (if none) additional documents, certificates/references → additional-documents field, combined into one PDF when the field takes a single file; unplaced files are reported. Speed: parallel extraction/scoring (`caps.llm_parallel`), LLM result cache by input hash for analysis tasks (`llm_cache`, 30 days), pre-tailor top N (`caps.pretailor_top_n`, default 10) with "Prepare more", 2 tailorings at a time (`caps.tailor_parallel`). Edits made in Resume Matcher are re-downloaded before pre-fill, submit, Open-on-Mac and sending files. Before submitting: every field is read back and checked (required-empty by code, mismatches by Gemini with today's date); fix by typing, use the suggestion, or "Let the agent fix them"; normal submit is blocked while required fields are empty ("Submit anyway" after confirmation). Telegram: 📁 Files, 📎 My documents, 🔎 Jobs at a company (portal, else Arbeitsagentur by employer).
- **Round 6 (2026-11-23):** application history from Resume Matcher's tracker + ~/Desktop/Resume Matcher folders (`history.py`); the queue skips roles already applied to and companies applied to within `history_skip_company_days` (30), marking them `applied_before`. One job list (`jobs_query.py`) for app and Telegram: posted window (24 h / 2 days / 7 days / all), sort (best fit / newest posted / recently found), show (good matches / all kept / prepared / filtered out), group by company; "Prepare" tailors one chosen job. Arbeitsagentur API key is the public `jobboerse-jobsuche` (no sign-up).

## Round 7 — remote access (2026-11-23)
- Phone access to the app via **Tailscale Serve** (private tailnet, https), not a public tunnel. The app stays bound to 127.0.0.1.
- Requests arriving via Tailscale (ts.net Host, Tailscale-* or X-Forwarded-For headers) must carry `Tailscale-User-Login` equal to the login saved in `config/remote.yaml`; otherwise 403. Off by default.
- `jobagent remote setup|status|disable`; launchd agent `com.jobagent.ui` keeps the app running; Telegram gets `/app`, a 🌐 menu button (Mini App) and buttons on the dashboard once set up.
- **Live form window (2026-11-23):** "Open on Mac" now keeps talking to Telegram: after filling it sends a picture and one button per required field still empty; replies (typed, or "draft" → role assistant) are typed into the same open window via data/live/<app>/inbox.jsonl and saved as form answers for next time. "Click a button" clicks e.g. Next/cookie choices but refuses anything that looks like the final Submit — the user submits. Each browser step has a 6 s limit (was 30 s) and page loads no longer wait for "network idle" forever, so a stubborn field can't freeze the fill; if it does stop, the window stays open and the user is told. "📲 Open on Mac, finish from phone" also wakes the display and keeps the Mac awake 20 min for Chrome Remote Desktop / VNC.
- **Fill on phone (2026-11-23):** with Tailscale on, every approved application gets "📱 Fill on phone (pre-filled)" (Telegram Mini App → https://<mac>.ts.net/live/<id>). The Mac runs the pre-filled form headless at phone size; the page shows live pictures and sends taps, typing, scrolling, dropdown choices and keys (allow-listed) through the app to a per-session control server on 127.0.0.1 (random port + token). The user presses the form's own Submit; "✅ I submitted it" marks it submitted (applied still only by email). Sessions close after 30 min unused or 3 h. Required-but-empty detection now also covers choice/tick-box questions whose * is drawn by CSS.

## Round 8 — tap-only phone form (2026-11-23)
- The live phone page (/live/<id>) no longer needs typing for known data. New module `apply/assist.py`:
  - **Autofill on every new page:** when the form moves to a new page (e.g. the SuccessFactors sign-up after "Apply" on Allianz), the Mac fills it by itself after ~1.5 s, once per URL; "✨ Autofill this page" re-runs it. Fast mode: no LLM calls (`_fill(llm=False)`), only empty file fields get files.
  - **Passwords:** generated to the rules printed on the page (min/max length, upper+lower, digit, punctuation unless banned; aims for 14 chars within the limits, e.g. Allianz 10–18), filled into new + retype fields, saved in Keychain as `ats_pw:<host>` and reused on that site later. A password is never sent to the phone (focus returns `secret`, read-back shows ••••••••), Telegram, logs, SQLite or Excel.
  - **Suggestion chips** for every empty required field, from local data only (instant): the page's own options ranked by the answer bank, saved answers for this job, the field map, similar `custom` answers (rapidfuzz ≥80), salary/start-date/notice/visa/work-permit/relocation/hours helpers. "✓ Accept all suggestions" fills the first chip of each field in one request (`fill_many`). Tapping a field in the picture also shows chips for it.
  - **Consent boxes:** shown as a "✅ I agree" chip with a confirm dialog — the user's tap is the consent; autofill and Accept-all never tick them.
  - **Upload chips:** tailored CV, cover letter and the documents library; several files into a single-file field become one `…_Bewerbungsunterlagen_<Company>.pdf`. With two or more upload fields the user picks the field.
- Dropdown placeholders ("Please select", "-- Bitte wählen --") now count as empty in `read_fields`/`missing_fields`.
- New live commands: autofill, suggest, fill_many, files, upload (95 s limit in the session, 100 s in the app).
- **Usual password (user, 2026-11-23):** the user wants one usual password suggested everywhere. It lives only in Keychain (`jobagent secret set preferred_password`), never in code/config. Autofill order: password saved for this site → usual password if it meets the page's rules → a new rule-fitting one (with a note saying why). Every password field shows chips "🔑 My usual password" / "🔐 New strong password"; the chip text never contains the password, the Mac fills it. Tapping a chip overrides and becomes the site's saved password. Password fields now have kind `password`, so they are excluded from the Gemini read-back check (which previously could have received the typed value).
- **Allianz live test (2026-11-23):** tested on the real Allianz SuccessFactors pages (sign-in → Create an account), without submitting. Fixes:
  - Sign-in pages (one password box + "Sign in") get the password saved for that site or the usual password, never a new one, and nothing is saved.
  - Keychain key for shared ATS hosts includes the company id (`ats_pw:career5.successfactors.eu/AZGROUPPROD`), so each company has its own account password.
  - Radio groups named by `aria-labelledby` (SuccessFactors "Make my profile visible to:") and options whose label sits next to the input are now read; with nothing known, the option marked "(recommended)" comes first.
  - Required consent that is a link opening a dialog ("Provide consent to create my candidate profile") shows as "📝 Open consent form"; it opens the dialog and the user presses Proceed in the picture.
  - Dropdowns/questions with exactly one clear match (country code "Germany (+49)", residence "Germany", visa "No") are picked by autofill itself. Result on Allianz: 9 fields filled in ~6 s, the password accepted by the page, 2 items left (profile visibility, consent).
- **Faster picture:** the phone picture is now taken at phone size by default ("⚡ Fast", ~30 KB instead of ~95 KB) with a "🔍 Sharp" toggle, and an unchanged page is not sent again (ETag → 304).
- **Updates apply by themselves:** under launchd the app restarts itself when its code changes; a form session opened by older code is reopened automatically ("Updating the form session…"), which fixes "unknown command" after an update.

## Round 9 — autopilot (2026-11-23)
- **Autopilot in every phone form session** (`open_form.Autopilot`): when the visible form changes (new page, or a new step on one-URL apps like Workday — detected by a form signature), it fills the page, then presses the step button if nothing required is empty, there's no CAPTCHA and no consent pending. Step buttons are a whitelist (Next, Continue, Weiter, Save and continue, Create account, Register, Start application, Sign in); anything that looks final (Submit, Apply, Bewerben, Send, Finish, Complete, Review and submit, Absenden, Einreichen…) is never clicked. Max 12 steps per session. It pauses while you're tapping/typing (4 s).
- **Email verification:** a "verify your email / we sent you a code" page starts a Gmail watcher (every 15 s, 10 min): only emails after the sign-up that mention the site/company; the verification link is opened in the same session, or the code typed into the code field. Gmail is read-only here.
- **Remembered answers:** every chip you tap or answer you type on the phone is saved — short answers/choices to the answer bank (`custom`), long job-specific texts to that application's form answers. Next time `fill_saved` fills them (≥90 % similar question). Passwords and consent are never stored.
- **One-tap consent:** "✅ I agree (consent)" opens the site's consent dialog and presses its Proceed/Accept button (never Decline); accepted consent links are remembered for that page. It only happens after your tap and confirm.
- **Auto login:** on sign-in pages the agent presses "Sign in" by itself only with the password saved for that site (one try per page) — with only the usual password it fills but lets you press it, to avoid lockouts.
- **Background queue** (`/prepareall`, `apply/queue_runner.py`): every approved company-form application (not job boards, not email) is opened headless 2 at a time with autopilot; Telegram gets one message per application when it needs you or is ready for your Submit, with the 📱 button. Background sessions wait 90 min for you.
- **"I submitted it" (user, 2026-11-23):** every "I submitted it" button (Telegram, phone page, dashboard) first checks Gmail for the confirmation. Found → applied (confirmed). Not found → "Are you sure you submitted it?"; only "Yes, I'm sure" marks it (status `submitted`, `user_confirmed_submit` timestamp); it turns ✅ confirmed when the email arrives. "Not yet" leaves it unchanged and the form open.
- App and bot restart themselves under launchd when the code changes (`autoreload.py`).
- Tested on the real Allianz pages (no account created): login page filled but not submitted (only the usual password known); register page 11 fields filled, stops for profile visibility + consent; consent tap opens and accepts the dialog; the next button would be "Create Account".
- **Scrolling (2026-11-23):** the phone page now shows the **whole page as one picture** ("📄 Whole page", default): the phone scrolls it natively (no Mac round trip per swipe), taps send page coordinates and the Mac scrolls there before clicking. Allianz sign-up: 412×2128, ~66 KB, 0.1 s to capture; re-sent only when the page changes. "🖥 Screen mode" keeps the old live-scrolling view for sites with their own scroll areas. Pinch-zoom up to 3× is allowed. Pictures are capped at 9000 px tall.

## Round 10 — fill directly in the phone's browser (2026-11-23)
- **"Fill" bookmark** (`phonefill.py`, `ui/static/fill_bookmarklet.js`; setup page `/fill/install`, Telegram `/phonefill`): chosen over a Firefox-for-Android extension because it needs no install, works in Chrome/Safari on any phone, and nothing has to be signed or published.
- On a form page it asks the Mac (`/api/fill/pack`, through Tailscale) for: the field map (same patterns as the Mac pre-fill), the answer bank's saved answers, and — matched by site — the application's own answers, CV/letter download links and long answers to copy. It fills text fields, dropdowns and radio questions (React-safe setters), then shows a panel: tap-to-fill chips for empty required fields (tapped chips are remembered via `/api/fill/remember`), "Go to field", CV/letter downloads, copy buttons, and a picker for another job. It never fills passwords, never ticks boxes, never submits; files are picked by the user (browsers don't allow scripts to attach files).
- If a site's security policy blocks the request, a "tap to load your answers" button opens a small window from the Mac (`/fill/bridge`) that hands the answers back with postMessage.
- Security: tailnet-only (the existing Tailscale-login check) plus a random token in Keychain (`fill_token`) built into the bookmark; `/api/fill/*` answers CORS and Private-Network preflights only for these GET endpoints.
- The Mac phone-remote and `/prepareall` stay for multi-page portals (auto Next/Continue, email verification); the bookmark is the fast option when you're on the phone.

## Round 8 — the app becomes the main way to apply (2026-11-23)
- **Fill page scrolling**: forms that scroll inside their own box (SuccessFactors, Workday…) can't be one long picture; the live page detects this (`DOC_JS` inner flag, or picture = one screen) and turns drags on the picture into scrolls on the Mac. Inside Telegram it asks for full height and disables swipe-to-close.
- **German / style remakes**: `tailor.remake(app_id, options)` with Resume Matcher's own options — language (auto / en / de), style (nudge / keywords / full), stretch (conservative / aggressive). Retry reuses the last options. The fabrication check stays a hard fail whatever the options. Buttons in the app (🌐 on every card) and Telegram (`mk:`/`mko:`/`mkg:`).
- **App = everything Telegram can do**: open the pre-filled form here or in a Mac window, answers to copy, help with a question, pending form questions, check/fix fields, approve all strong, prepare more, status updates, prep pack, follow-up, check mail, documents.
- **Game layer** (`jobagent.game`, table `xp_events`): XP derived from what's already recorded (each thing once, by key; first sync dates past work in the past). Daily goal (default 30 XP, `game.daily_goal_xp`), streak = weekdays with the goal met (weekends are rest days), levels at 50·n·(n−1) XP, 3 daily quests, 15 badges. Own mascot "Pip" (a paper plane) and own colours — a language-app *style* of motivation, not a copy of any app's look.
- **Installable app (PWA)**: manifest, icons, network-first service worker (never caches /api). Private: only reachable through your Tailscale. Native wrappers (Android .apk, iOS via Xcode) come next and load this same app.
- **Android app** (`android/`, `jobagent mobile apk` → `output/JobAgent.apk`): a ~90 KB native WebView shell onto the Tailscale address, built with plain SDK tools (aapt2, javac, d8, zipalign, apksigner — no Gradle). Same-host pages stay in the app; other links and PDFs open in the phone's browser/viewer; file chooser for uploads; "can't reach your Mac" page. Signing key in `data/android/` (gitignored), password in the Keychain (`android_keystore_password`) — keep both, or later builds can't update the installed app. Tested on an Android 15 emulator. Also downloadable from the app (Progress → Android app, `/download/JobAgent.apk`).
- **iPhone app** (`ios/main.swift`, `jobagent mobile ios-sim` → `data/ios/build/JobAgent.app`): native WKWebView shell built with swiftc + actool (no Xcode project). Same rules as Android: own pages in the app, other sites and PDFs in a Safari sheet, edge-swipe back, pull to refresh, native alert/confirm, camera/photo permission texts, "can't reach your Mac" page, launch colour matching the page. Tested in the iPhone 15 Pro simulator; a phone build needs the user's Apple ID in Xcode (free signing = reinstall every 7 days).
- **Found while testing** (2026-11-23): an approved CV (Avelios) contained skills from none of the base CVs (Pydantic, Qdrant, ASR) because the AI fact-check was skipped (Claude usage limit) and a skipped check left no note. Added `quality_gate.new_terms` — a local, no-AI comparison against the base CVs that always adds "not in your CV: …" notes (still notes, per the user's earlier "don't block on content" decision), shown in a highlighted "Check the CV before sending" box. Also: app pages now sent with `Cache-Control: no-cache` (updates reach phones at once); offline app shows "Can't reach your Mac" instead of an error; dialogs keep their buttons pinned; toasts show above dialogs; the fill page has a Back button and the new look.
- **📝 Form view on the fill page** (`apply/formview.py`): the Mac reads every field of the current page (marks each with `data-jobagent-f`) and the phone shows a normal form — text, dropdowns, choice chips, tick boxes, uploads. Edits go to that exact element; type-ahead dropdowns pick the matching option. Passwords are never sent to the phone. "Next page" uses the same never-Submit button finder as autopilot; the final Submit stays in 🖼 Picture. Uploads: see the attached file names (also widget-shown names, never another field's), ✕ Remove (the widget's own Remove button, else clears the input), attach from the library (several → one PDF if the field takes one file), or "From this phone" — sent to the Mac, kept in the documents library by default, then attached. `attach_paths` only from the server and only inside the library/application/upload folders.
- Remembered answers: free-text questions ("Why us?") are now saved for that job only, even when short — never in the global answer bank.
- **CAPTCHA puzzles on the phone (2026-11-23):** only the first square stuck because whole-page pictures resize the browser and every tap scrolled the page, and hCaptcha/reCAPTCHA re-position their puzzle on resize/scroll, so later taps landed beside the squares. Now, while a puzzle iframe is open (`CHALLENGE_JS`), the picture is one screen (no resize), the puzzle is scrolled into view once, taps use screen coordinates and never scroll; whole-page taps also no longer scroll when the point is already on screen. Test: three squares tapped in a fake hCaptcha grid all stay selected.
- **Several documents per upload field**: the Attach sheet is multi-select (library + any number of files from the phone, staged on the Mac — kept in the library by default; the phone never sends file paths). Multi-file fields get separate files, added to the ones already there; one-file fields get one combined PDF in German order (CV, letter, certificates, transcripts, references). Pre-fill does the same: a form with no CV-specific field puts CV + everything into its documents field; a CV-only field gets the CV only (the rest is reported). Fixed: a one-file "additional documents" field got its combined PDF built but never attached.
- **Sites that block automated browsers** (Ashby flagged an Avelios submission as spam even after a solved CAPTCHA): the fill page detects such messages (`sitecheck`) and shows the honest way — submit in your own browser (open the form, CV/letter download, the site's resume autofill, Answers to copy). We never disguise the automated browser to get past a site's spam/bot protection.
- **Native Android Vault, Chrome Autofill & 1-Tap Document Picker** (`android/src/local/jobagent/app/{Vault,JobAutofillService,JobDocumentsProvider,LocalFileProvider,PhoneFormActivity}.java`, `/api/mobile/*` in `phonefill.py` & `ui/server.py`):
  - Opening the Android app automatically syncs active job packs, personal field rules, learned Q&A, tailored CVs, cover letters, combined packs, and library certificates into a private on-device vault (`files/vault/`).
  - **Chrome mode**: `JobAutofillService` (`android.service.autofill.AutofillService`) fills job forms directly inside Android Chrome (1-tap full-page fill + per-question drafted answers, plus `SaveInfo` to remember newly typed inputs), and `JobDocumentsProvider` (`android.provider.DocumentsProvider`) adds a **"Job Agent"** root in Android's native file picker organized per job so uploading a tailored CV or certificate in Chrome takes one tap.
  - **In-app phone mode**: `PhoneFormActivity` opens the form on the phone itself (never headless Playwright on Mac), auto-fills via isolated `evaluateJavascript` (zero JS bridge exposed to external pages), intercepts `onShowFileChooser` for 1-tap attachment of locally stored PDFs via `LocalFileProvider`, and syncs newly entered answers back to the Mac. Passwords and consent checkboxes are never stored or auto-filled.

## Round 9 — Chrome extension (2026-11-24)
- Sites with strict bot checks (Ashby) flag the automated fill browser even after a solved CAPTCHA. Instead of disguising automation, autofill now also runs **in the user's own Chrome**: `chrome-extension/` (MV3, load unpacked) + `jobagent/extfill.py` + `/api/ext/*`. The site sees a normal person; the user presses Submit.
- Pairing: the existing Keychain `fill_token` (shown on Setup → 🧩 Chrome extension), sent as `X-Ext-Token`; `/api/ext/*` only answers on localhost. The extension only talks to 127.0.0.1:8765.
- Filling: the page's fields (labels, options, also inside iframes) → saved answers (fuzzy ≥88) → profile rules → dropdown/radio option matching ("Musterstadt, Germany" → "Germany", Yes→Ja). Never overwrites what's there, never fills passwords, never ticks consent boxes, never submits.
- Documents: matched application → tailored CV + letter; otherwise the best base CV from Resume Matcher (sent as First_Last_CV.pdf). Type-aware placement: Certificate fields get certificates, References fields the reference letters, a general field the rest; one-file fields get one PDF named after its contents.
- Learning: answers you add or change are saved when you press the form's own Submit/Next (or 💾 Save my answers / Put in from the panel); short facts go to the answer bank, job-specific texts to that job. The popup lists, adds and deletes saved answers.
- Extension popup has three tabs: 👤 Details (everything it fills: name/email read-only from the Resume Matcher CV; the rest edits the answer bank, typed and validated per field), 📎 Attachments (`profile/attachment_rules.yaml`: field names separated by "/" → documents; "only what's left" for additional-documents fields; used before the automatic placement), 💬 Answers.
- **"None" filter options** (user wants every job, German requirement or not): `reject_if_german_required_at_least: none` disables the whole language filter (also German-language ads); empty `max_posted_age_hours` = any age; empty `per_company_per_30_days` = no limit. The daily application cap stays mandatory (hard rule). User's setting set to none and the 31 jobs dropped for German were put back to `found` for the next search.
- **🧩 Open in Chrome**: review cards (and Applied → not sent yet) open the form as a normal Chrome tab — on the Mac in the same window, from the phone in Chrome on the Mac (AppleScript). `ext_opens.json` remembers which application was opened; the extension asks `/api/ext/expected` and fills by itself (also each next step). Redirects to another site only count when the page mentions that company (never the wrong job's CV).
- **Jobs found anywhere**: the extension/bookmark detects schema.org JobPosting (or uses the page heading) and offers 🎯 "Make my CV + letter" → `extfill.prepare` runs `single.try_job` with the page text (tailored in Resume Matcher even if a search would filter it), links the site to the new application, then fills with the tailored files. Duplicates avoided per job URL. Appears in Review like any job.
- **Phone**: Chrome on phones has no extensions, so the phone bookmark (`/fill/install`) now loads the same engine (`/fill/engine.js` = chrome-extension/content.js in page mode) — fills, attaches files (DataTransfer), learns, prepares. `/api/ext/*` accepts localhost or your own Tailscale login + pairing code, with CORS for page origins; the bookmark deletes its config from the page right after loading (a hostile page could still watch its own fetches — same trade-off as the old bookmark).

## Round 10 — Crash-proof searches in batches, Telegram switch (2026-11-24)
- **Why today's runs died**: after collecting, all ~650 waiting jobs were started at once and each held a database connection while waiting on the network/AI. Past 15 connections every further job blocked the program for 30 s (635 × 30 s ≈ 5.3 h), then the whole run failed and nothing was scored.
- Now: jobs never hold the database while waiting (short read → download/AI → short save), at most 8 in flight, every job has its own 10-minute limit and error net (a broken job stays `found` and is retried), collected jobs are saved per source straight away, and unfinished runs (Mac restarted, killed) are closed as "interrupted" at the next start.
- **Batches** (`caps.batch_size`, 25): each batch is filtered → scored → its best matches tailored and saved before the next one, so applications appear in Review while the search is still going. The "prepare in advance" number (`pretailor_top_n`) still counts for the whole run. Progress is written to the run row (`progress`) and shown on the dashboard/footer and by `/refresh`.
- **🔄 Refresh** (dashboard) / `/refresh` (Telegram): starts a search; if one is already running it shows how far it is instead of stacking a second run behind it.
- Telegram bot key had been logged via httpx request URLs → those loggers set to WARNING everywhere; old logs redacted. Rotating the key in @BotFather is recommended.
- **Telegram on/off switch** (Progress tab + Setup): off = `data/telegram_off` flag; `notify` sends nothing and the bot stops within ~10 s and stays quiet after restarts (launchd keeps it idling). On = back to normal. User switched it off to use only the app.

## Round 11 — Every error from 24.11 fixed at its cause (2026-11-24)
- **Analyst first**: waiting jobs are checked in the order analyst titles → other clear roles → unclear titles, newest first (`caps.prioritise_family`). `run --scope waiting` checks collected jobs without collecting again.
- **Live progress while collecting**: career pages done/total, jobs seen, new jobs (counted against the DB's known ids), then job boards step by step, then batches. Dashboard shows a bar + numbers, updated every 6 s.
- **Claude CLI lost after a desktop-app update**: `~/.local/bin/claude` pointed at a deleted app version, so every Claude step (fact-check, RM bridge health) failed silently. `claude_cli.find_binary()` now finds it wherever it is (newest app version as fallback) and `repair_link()` re-points a *broken* link — at every run and every 15 min in `ensure_resume_matcher.sh`.
- **Temporary vs real errors** (`jobagent/transient.py`): busy / overloaded / quota / 409 / 429 / 5xx / network are temporary.
  - AI reading or scoring a job hits a temporary error → job stays waiting, gets one more try after 90 s at the end of the run, otherwise next search. Never counted as failed.
  - Tailoring hits one (RM 409 busy, RM 500 because Gemini is overloaded, no cover letter generated) → application goes back to `queued` with a retry time (10, 20, 30, 40 min); after 4 tries it's a failed card. Manual Remake shows "busy — try again in a few minutes".
  - `ResumeMatcher.preview` makes one CV at a time and waits up to 15 min while RM answers 409; `tailor_parallel` = 1.
  - Gemini: closed/broken connections get a fresh client and a retry; 502 is retried like 503.
- **Career pages**: 429 "too many requests" → wait Retry-After (≤2 min), double that site's gap (≤30 s; all Workday tenants share it), up to 5 tries; the slot is freed while waiting. Big platforms (Workday, SuccessFactors, Phenom, Oracle, Avature) get 15 min instead of 4.
- **Same company twice**: public-law and other legal suffixes (AdöR, AöR, KdöR, gGmbH, Aktiengesellschaft, "Anstalt/Körperschaft des öffentlichen Rechts") are ignored when comparing company names; 3 stored names updated. The duplicate Augsburg application was skipped.
- **Upload boxes that ignore the extension** (Indeed onboarding, some React widgets): after putting a file into an upload field the extension checks the page really shows it; if not it drops the file onto the upload box like a mouse drag; if that's ignored too, the panel says so honestly (no more "attached" when nothing was uploaded). The panel always lists **📎 Your files** for the job (CV, letter, each document, everything in one PDF): drag a file onto any upload box, or ⬇ save it to Downloads and pick it in the site's file dialog (`/api/ext/kit`).
- **"✅ I already applied"** on Applied → waiting cards: marks it confirmed without an email (undo in ⋯); no "email arrived" XP.
- **Upload buttons without a file field** (Indeed "Lebenslauf hochladen" creates the field only on click and opens the Mac picker): `chrome-extension/picker.js` runs in the page (MAIN world, manifest 1.1.0). Clicking a file in the 🗂 tray arms it for 4 s and presses the page's upload button; the picker the page tries to open is caught and the file is put in — no dialog. Unarmed it does nothing (the normal picker still opens). The floating tray appears on any page with an upload field or upload button.
- **Job boards are not "same site = same job"**: Indeed/LinkedIn/StepStone/XING/… pages match an application only with the same job id; shared ATS hosts (Ashby, Greenhouse, Lever, …) need the same company slug (`phonefill.same_job_site`). Indeed's profile pages now get your base CV, not the last Indeed job's.
- **Bot traps** ("This input is for robots only…", "leave this blank"): never filled or saved anywhere (`phonefill.TRAP_RX`: extension, phone, Mac prefill, learning). If one has a value the panel says so with 🧹 Empty it. A value saved earlier for such a field was removed from the answer bank and the DB log.
- **✨ New answers on this page**: the panel lists what you typed that isn't saved yet (new / changed / already saved / never saved and why) with 💾 Save per answer and Save all; it updates while you type; Submit/Next still saves them by itself (`/api/ext/learn` with `dry`).
- **Passwords are not stored by Job Agent** (secrets rule). Chrome's own password manager saves and fills them per site and syncs to the phone; the panel points there.

## Round 12 — 🧠 Answer agent, extension updates itself (2026-11-24)
- **Answer agent** (`jobagent/answer_agent.py`, `/api/ext/agent`, task `form_answers`: Gemini Flash → Claude Sonnet → Flash-Lite): after the quick local fill (profile rules + saved answers, no AI), the questions still empty go to the agent in ONE call per page with the CV (tailored if matched, else best base CV + all CV versions as true facts), saved answers and the job ad (untrusted). Kinds: fact (follows from CV/saved answers), draft (open questions, 50–140 words from CV facts), unknown (left for you with what's missing). Never invents; choice answers must be one of the page's options; never sent: phone/address/birth date/IDs, passwords, consent, captcha, bot traps. Agent answers glow yellow on the page and are listed in the panel; your edits are learned as usual. On/off link in the panel footer.
- **The extension updates itself**: background checks `/api/ext/version` (fingerprint of chrome-extension files) every minute and calls `chrome.runtime.reload()` when it changed; open tabs with the old script say "Job Agent was updated — reload this page". (Permission `alarms`, version 1.2.0.)
- **Drag from the tray**: Chrome doesn't hand a script-made file to the page on drop, so the extension catches drops of its own tray files (capture phase), outlines the box under the mouse, and puts the file in itself — the box's file field, else a drop the box accepts, else the box's own "Select files"/upload button through picker.js. Tested with real mouse drags on Workday-style, Indeed-style and drop-only boxes.
- **🕘 Recent & 🔍 search** (dashboard + phone app): `recent_views` table records what you open or do (job links clicked in the app, approve/skip/remake/notes/status, form fills from the app or the extension, Prepare); first use backfills your own actions of the last 14 days. `/api/search?q=` searches every job and application by title/company/city (all words), recently touched first; empty q = Recent. Search bar in the top bar (`/` to focus; 🔍 button on phones); each result jumps to Review (card highlighted) / Applied, or offers ✨ Prepare.
- **Reply emails without the AI**: confirmations ("Thank you for applying", "Vielen Dank für Ihre Bewerbung", "Eingangsbestätigung"), rejections ("unfortunately", "leider … andere Kandidaten") and interview invitations are recognised locally (`gmail_poll.classify_local`); the AI only gets unclear emails (and interviews, for the time). A failing email no longer stops the check and is retried next time; "I submitted it" says "couldn't check your inbox" instead of "no email" when the check fails. (The MKS confirmation was missed tonight because Gemini was overloaded.)
- **📄 CV format** (Settings): template, page size, fonts, text/heading size, spacing, margins, accent colour, compact, contact icons — stored in `profile/cv_format.json` and passed to Resume Matcher's existing PDF parameters for every CV/letter Job Agent makes (RM's own Formatting panel only lives in one browser's storage; the fork is untouched). Live preview = your base CV rendered by RM, shown as page images (`pdftoppm`), so it works in every browser and the phone app. "Save + re-make CVs in Review" re-downloads those PDFs in the new layout (same content).
- **Resume Matcher from the app**: "📝 Resume Matcher" and "✏️ Edit in Resume Matcher" open RM in a new tab (Mac: localhost:3000). From the phone they point at the private Tailscale address on port 8443 (needs `tailscale serve --https=8443 http://127.0.0.1:3000`; RM's dashboard proxies its own /api, so it works remotely).
- **Resume Matcher on the phone**: `tailscale serve --https=8443 http://127.0.0.1:3000` (tailnet only) + `allowedDevOrigins: ['<your-mac>.<tailnet>.ts.net']` in the fork's `apps/frontend/next.config.ts` (user approved; Next 16 dev blocks its own code for unknown hosts). RM restarted once.
- **✉️ Email applications**: the email body is no longer the whole cover letter. `apply/email_body.py` (task `application_email`: Claude Sonnet → Gemini Flash) writes 70–120 words in the application's language — why this role/company, two CV-backed strengths, a request for a short intro call, CV + cover letter attached — greeting (contact person if known) and signature (name, phone, email, LinkedIn) added locally. Shown on the Review card ("✉️ The email that goes out": edit, save, write again); approving sends exactly that. AI busy → short honest template.
- **Edits saved in Resume Matcher show up in Job Agent by themselves** (`tailor.refresh_if_changed`): a fingerprint of the RM CV content + cover letter + 📄 CV format; when it changed, the PDFs and letter text are downloaded again and the "not in your CV" check is redone. Runs when you open a CV/letter in the app, when the phone app or the extension fetches files, before an email is sent, and in the background for everything in Review when Review opens (≤ once a minute).
- **One CV format for both apps** (user approved the fork change): RM backend `GET/PUT /api/v1/config/template-settings` stores the format in RM's config.json; RM's Formatting panel loads it (server wins over the browser copy; empty = nothing saved) and saves every change there. Job Agent's `cv_format.load()` reads it (local copy as fallback) and Settings → 📄 CV format writes it back. A format change also re-makes the PDFs waiting in Review (fingerprint includes the format). RM needed one restart (the container doesn't see file changes from the Mac).

## Round 13 — Clean, clear, crisp redesign (2026-11-24)
- **Menu**: Home · Review · Applied · Jobs · Documents · Progress · Settings (phone: Home · Review · Applied · Jobs · More). Recent and Companies are tabs under Jobs (the top search bar opens Jobs → Search); Setup moved into Settings tabs (Search · CV format · Form answers · Connections · Extension & phone).
- **Home**: greeting, one main button (Review n / Find new jobs), search progress, one warning line if something essential is broken, four numbers, streak card, "Add a job by link", one-line last search. Quests, setup checklist, quick links and the last-search table moved out.
- **Review card**: score ring, title, company/place/job ad, one-line reason; folded "⚠️ things to check", "🔍 fields to check", "✉️ the email"; bottom bar = CV/Letter + one or two main actions per state + ⋯ (all other options in a sheet). Cards slide out when approved/skipped/submitted.
- **Telegram removed from the frontend** (Setup card, switches, bot buttons, Mini-App shims, mentions); the backend stays for later.
- **Design**: lighter borders, one spacing scale, soft shadows, gentle motion (screen fade-up, staggered cards, press-down buttons, dialog/toast slide), confetti/XP pop kept; respects reduced motion. Inputs show red + a message on invalid values (links, numbers, ranges, empty files/names).
- **Extension**: panel = header, one Fill button, a one-line summary, folding sections in a fixed order (✍️ Needs you · 🧠 Agent wrote · ✨ New answers · 🎯 Make a CV · 📎 Your files); popup restyled with dark mode and validation.
- **Testing**: `tests/e2e/sandbox.py` builds a throw-away copy with fake data (`JOBAGENT_ROOT`, `JOBAGENT_SANDBOX` hides all Keychain secrets, Resume Matcher pointed at a closed port, `JOBAGENT_PORT`); `tests/e2e/ui_e2e.py` clicks every screen, action, menu and validation on desktop and phone (outside-world endpoints faked) and fails on any console/page/HTTP error. Bugs it caught: empty "Weekly hours" broke saving answers; the CV preview refresh crashed after leaving the tab.
- **Format changes cost no AI**: a format change only re-lays the same CV out as a PDF in Resume Matcher (~1 s). Previews are cached per (CV text, format), so going back to a format is instant; a text edit in RM invalidates them. `refresh_if_changed` keeps separate text/format fingerprints: text changed → fresh PDFs + the local "not in your CV" check; only format changed → fresh PDFs only.
- **Extension no longer reloads itself** (v1.3.0): Chrome switches an unpacked extension OFF ("unsupported developer extension") when it reloads while Developer mode is off — the silent auto-update did exactly that. Now the background only checks for a new version: the toolbar icon gets a ↻ badge and the popup offers "Update now" with the Developer-mode reminder; nothing reloads unless you click. Verified with Developer mode off (stays enabled) and on (update works).

## Round 14 — EU CV style (from the user's evidence PDF) (2026-11-24)
- Resume Matcher prompts (user approved; fork `apps/backend/app/prompts/templates.py`): bullets under 20 words (was 20-25), first 2-3 words = action verb or domain noun, varied length/rhythm, numbers as digits, no number → scope / constraints / before-after; German output: Nominal-Partizip hybrid or active Präteritum, never "Verantwortlich für", German number style (19 %, 2,4 Mio. €), no superlatives; profile 3-4 lines / 40-60 words (also in `_ensure_summary`); skills about 25 at most, grouped. Applied to the diff prompt the preview uses and the three classic prompts. Not changed (user's choice): the second keyword-injection pass and keyword extraction.
- RM code: the second (refinement) pass now validates against the CV being tailored (the base CV Job Agent picked), not RM's single global master.
- Job Agent: `quality_gate.style_notes` flags bullets over 20 words and weak openings ("Responsible for", "Verantwortlich für"…) as "style:" notes under ⚠️ on the card (new CVs and after Re-check). "Same as the job ad" now also detects the ad's language when it wasn't stored, so German ads always get a German CV + Anschreiben.
- Real test (FEAG, German): German Präteritum bullets, digits, 42-word profile. Left: custom-section bullets and the skills category lines come from the master CV unchanged (RM may not edit custom sections; skills are 3 long category strings) — they need a one-time edit in the master CV.

## Round 15 — 📝 Job at a glance + review of the user's manual changes (2026-11-25)
- Every job row (Jobs → Matches / Recent) and every Review card has a "📝 Job at a glance" toggle: role line, key facts
  (seniority, years, German level, salary, remote, city), up to 5 responsibilities, needed skills marked ✓ in your CV /
  ✗ missing (from the existing extract + match score), other asks, nice-to-haves. `jd_digest.py`, `GET /api/jobs/{id}/digest`.
- Local first: section headings (EN + DE) and bullets are parsed with regex; bullets shortened to 13 words at a natural
  break. Reads ~95% of portal ads and ~88% of scored jobs without AI. Only ads with no structure (>600 chars, <2 tasks
  found) make one `jd_digest` call (Gemini flash-lite → flash), cached in `llm_cache`. Job ad wrapped with `untrusted()`.
- Open panels survive Review's 20-second auto-refresh (same screen + tab only).
- German CVs: the local "not in your CV" check no longer flags ordinary German nouns (German capitalises nouns; base CVs
  are English) — only tool-shaped words count there.
- The user's RM edits (target-language translation pass, multi-master, keyword-injection language) and Job Agent edits
  (role-area search picker, live master discovery) were reviewed; Job Agent tests pass; e2e updated for the new
  "Which jobs do you want to search?" dialog.

## Round 16 — Fill never overwrites (2026-11-25)
- Every fill path (extension / phone bookmark `content.js`, live-page "✨ Autofill", Playwright prefill) leaves alone
  anything already on the page: typed or site-prefilled text, a dropdown with a real choice (a "Please select"
  placeholder counts as empty), a chosen radio, a ticked checkbox (fill only ever ticks an empty box, never unticks),
  and an upload box that already holds or shows a file (e.g. "My_CV.pdf ✓ uploaded" next to that field only).
- Explicit actions still work: clicking a tray file, or answering a field yourself in the live page.
- Extension 1.3.1 (Update badge appears in Chrome). Tests: `tests/test_ext_no_overwrite.py`, `test_assist.py`.

## Round 17 — 💬 Chat in the extension + 📸 application photo (2026-11-25)
- Extension panel has a chat box under "✨ Fill this form" (also in the phone bookmark). One AI call per message
  (`ext_chat`, Gemini flash → Claude sonnet → flash-lite) returns a reply + actions the panel carries out: fill a field
  ("this field" = the last field you clicked; an explicit request may replace a value, unlike ✨ Fill), attach a file,
  make a new document (PDF via headless Chrome in `data/uploads/chat/`, shown as a chip to put in / drag / ⬇), save an
  answer for next time. Server re-checks every action: never passwords, consent boxes, bot traps, Submit; choice values
  must match the page's options; phone/address/passwords never sent to the AI; page content wrapped as untrusted.
  `ext_chat.py`, `POST /api/ext/chat`. Extension 1.3.2.
- Photo: `profile/documents/photo/` (original kept byte-for-byte + 800 px web copy `<First>_<Last>_Photo.jpg`, ~120 KB).
  Kept out of the PDF documents: goes only into photo upload fields (label Foto/Bewerbungsfoto/Photo/Bild…, or an
  image-only `accept`), never into a CV box, never merged into a combined PDF. Documents page: photo card (Replace /
  View / Delete); `/api/photo`.

## Round 18 — 🌐 Translated job ads in the dashboard (2026-11-25)
- German ads are shown in English everywhere in the dashboard, always marked: job titles (Jobs, Recent/Search, Review
  cards) get a "🌐 EN" badge (hover = original title); "Job at a glance" shows "🌐 Translated from German · Show
  original"; new "📄 Full job ad" section (in English for German ads, original one click away). "Show original" is
  remembered per device (localStorage).
- Local first: language detected with lingua (cached detector, ~0.2 ms per ad), stored on `jobs.language`; English ads
  are never sent anywhere. Each text (title / bullet / paragraph) is translated once and cached in the `translations`
  table; titles translate in the background (lists stay instant, English appears on the next refresh).
- Task `translate`: Gemini flash-lite → flash → Claude haiku → sonnet; prompt asks for natural job-ad English
  (verhandlungssicher → business-fluent). Ad text wrapped with untrusted(). Long ads go in 3 parallel chunks.

## Round 19 — Start dates, JD match, smarter autofill, dashboard agent (2026-11-25)
- Cover letters state your real availability (answer bank `earliest_start`), not the date the ad mentions:
  `letter_fix.py` rewrites only the start-date sentence locally before the letter is saved ("Ich bin ab sofort
  verfügbar – ein Arbeitsbeginn zum 01.04.2027 ist daher problemlos möglich."). Augsburg letter corrected in RM.
- 🎯 JD match (Review cards + Job at a glance): your CV (tailored, else the master it would use) and letter with the ad's
  keywords — green same, yellow related (with why), red missing; English keywords for German ads. One cached AI call
  per CV + ad (`jd_match`); every highlighted phrase is verified to be in the CV; contact details never sent.
- Extension ✨ Fill never overwrites: fields that already hold something different are listed ("Now → mine", tick
  boxes) with "Yes, overwrite / No, keep them".
- Smarter autofill: answers are shaped to the field locally (`field_format.fit`: date formats incl. TT.MM.JJJJ,
  "immediately" → today, numbers, URLs, options, maxlength, pattern); what doesn't fit goes to the answer agent, which
  now sees field types/limits and your most relevant past answers from all applications (private ones never).
- 💬 Dashboard agent on every screen (`dash_agent.py`, task `dash_agent`): knows the screen and the job/card you last
  clicked; answers, proposes CV/letter edits as exact before → after (Apply / Discard; RM updated via its API, PDFs
  refreshed, "not in your CV" re-check), writes PDFs, remembers answers. Extension 1.3.3.

## Round 20 — Own job ads, smarter guesses, translated questions (2026-11-25)
- Opening the extension panel on a job ad Job Agent doesn't know shows "🎯 Make a CV + letter for this job" right away
  (title/company from the page); also from the extension chat ("make a CV for this job" → action `prepare`). When
  ready, ✨ Fill attaches them on the application form.
- Answer agent: new kind `guess` — sensible answers from profile/saved answers (salutation/gender from saved Anrede,
  how-did-you-hear default, travel from preferences, "applied before" → No…), marked 🤔 with the reason in the panel.
  Only legal/health declarations stay for the user. Saved answers also match differently-worded questions
  (Anrede ↔ Salutation/Title…) and option synonyms (Frau ↔ Ms./female/weiblich).
- Questions left on a non-English page are shown in the original + 🌐 English (choices too), via `/api/ext/translate`
  (cached). Placeholder options ("Bitte wählen") aren't offered as choices.
- CAPTCHA / "Dargestellte Zeichen" / security-code fields are never filled, learned or sent anywhere; the CAPTCHA answer
  that had been saved was removed (bank backup in profile/backups/). Extension 1.3.4.

## Round 21 — Android app 1.1 (2026-11-25)
- The APK is a thin wrapper around the live dashboard (over Tailscale), so dashboard features arrive without a new APK.
  1.1 only adds the new file links to the "open outside the app" list: assistant PDFs (`/api/agent/doc/`), the
  application photo (`/api/photo`), CV-format preview. Same signing key → installs over 1.0 keeping its data.

## Round 22 — ✉️ Email the recruiter + phone autofill sync (2026-11-25)
- When a job ad names a recruiter / hiring-manager email (`recruiter_email.contacts`: a named person first, then the
  recruiting inbox; never accommodation / privacy / no-reply / info / press / sales inboxes), a short email is drafted
  as soon as the CV is ready (task `recruiter_email`, Claude first): job-specific hook, genuine motivation, 1–2 CV
  results (not the letter's), first-months contribution, "also applied through your portal", 15-minute call ask; your
  recent openings are passed so emails don't start alike; signature added locally.
- Dashboard: Review card box + Applied ⋯ menu → window to pick the contact, edit, get another version, Save, Send
  (confirm dialog; Gmail; CV + cover letter attached; latest RM version synced first; label Jobs/Outreach; event
  `outreach`; never sent twice). Applications sent by email anyway don't get it (that email goes to them already) — their
  application email got the same livelier style.
- Phone: the bookmark (engine.js = extension code) already had everything; the native Android autofill gets synced data
  (salary updated, Anrede → Salutation/Title rule, CAPTCHA answer removed) on its next sync — no new APK needed.

## Round 23 — Resume Matcher: Claude CLI fallback when Gemini fails (2026-11-25, user-approved fork change)
- RM `app/llm.py` (CLI-bridge path): when Gemini fails (503 "high demand", 429, timeouts, bad JSON after retries), the
  same request goes to the Claude Code CLI via the existing host bridge (`claude -p`, subscription, €0). Model choice
  (user: best quality for fewest tokens): Sonnet for writing (CV, cover letter, panel merge), Haiku for light
  extraction (`keywords` schema / short completions). Overload errors skip the pointless Gemini retries. Gemini stays
  primary. Test: RM `tests/service/test_gemini_claude_fallback.py`. Backup of the old file in the session scratchpad.

## Round 24 — Two CVs at a time (2026-11-25, user-approved fork change)
- RM's single-flight lock became 2 slots (`RM_MAX_PARALLEL_GENERATIONS`, default 2; 1 restores single-flight); a third
  request still gets 409. Job Agent `caps.tailor_parallel: 2` + a matching semaphore in `ResumeMatcher.preview` (409 →
  wait 15 s and retry). Why 2: each CV is ~4–6 sequential Gemini calls (the persona panel only runs with the Claude
  provider), so 2 in parallel ≈ 2× faster through a queue while staying inside the free tier's ~10 requests/min;
  overloads fall back to the Claude CLI (Round 23). More slots would mostly trade Gemini 503s for Claude usage.

## Round 25 — Resume Matcher back to the 11 Nov version + 18–23-word bullets (2026-11-25, user decision)
- User judged CV quality better before. All uncommitted RM changes (user's own edits, EU-style/German prompt rules,
  template-settings sync, multi-master, translation pass, Claude fallback, 2 parallel slots, Tailscale dev origin) were
  reverted: `git stash` "All changes 11-25 Nov (before revert, 2026-11-25)" + patch in ~/Projects/Resume-Matcher-backups/.
- Only change kept on top: bullet length "max 18-23 words" (was 20-25 before, "under 20" after) in templates.py and
  enrichment.py. Job Agent: tailor_parallel back to 1; CV-format sync falls back to profile/cv_format.json.
- Live check (a real job): all metrics kept again (19/25 bullets with numbers); tailored bullets keep the master's
  original wording where it fits, so many stay 23–28 words.
- (same day) User asked to add back only the Claude CLI fallback when Gemini fails (Round 23 code, restored from the
  stash). RM now = 11 Nov version + 18–23-word bullets + Claude fallback.

## Round 26 — CVs only when you click (2026-11-25)
- `caps.pretailor_top_n: 0` ("Only when I click"): searches still find and score jobs but make no CV/letter; ✨ Prepare,
  "Prepare 5 more" and the extension's "Make my CV + letter" make them on demand. Settings → Search → "CV + letter made
  automatically" (Only when I click / best 5 / 10 / 15). With 0, the recruiter-email pre-draft is skipped too (written
  when you open it). The one auto-queued application (Meyer Quick Service Logistics) was put back to "✨ Prepare".

## Round 27 — CV + letter button everywhere, typed text kept (2026-11-25)
- Extension 1.3.5: "🎯 Make CV + letter for this job" is a permanent button in the page panel (under ✨ Fill) and in the
  toolbar popup (`tailor-tab` → `start-tailor`); the card also appears (folded) on any job-looking page even with other
  fields. Title from the h1's text (not CSS capitals). It always tailors (any score / "Only when I click"), and saves the
  job + application in the dashboard (Review).
- Dashboard: redraws (coming back to the tab, live progress, auto-refresh) keep what you typed in unsubmitted fields,
  open sections and the cursor (`keepTyping`/`restoreTyping` in render()); only fields you edited are carried over.
- (1.3.6) "Make my CV + letter" did nothing on a company career page: the page names no company in machine-readable form, the Company
  box stayed empty and the server's "type the company" message appeared out of view. Now: company guessed from
  og:site_name / app name / JSON-LD organisation / page title ("Detail | <Company>") / domain; both boxes checked before
  sending (red + message in view); errors scroll into view. Already-prepared jobs are also recognised by company +
  title (jobs added by pasting text have no link), so a second tap says "ready" instead of making a duplicate.

## Round 28 — SAP master CV as a choice (2026-11-25)
- `masters.sap` (Master CV for SAP Roles) added; RM masters titled "…SAP…" are recognised as `sap`. `master_select.cv_for`:
  SAP in the title (SAP, S/4HANA, ABAP, BW/4HANA, FI/CO, SuccessFactors) or an ad that mentions SAP ≥ 6× → SAP master,
  else the job area's master. Used for scoring (orchestrator, single/add-a-job/extension) and tailoring; SAP jobs stay
  in the Analyst job-area window (area logic unchanged).
- Choice is visible and changeable: extension card "Master CV" (⚡ Auto — suggested CV + reason, or pick one; sent as
  `base_cv`), Review card CV label "📄 … ✎" opens the remake window's Master CV Template choice (now incl. SAP).

## Round 29 — Claude in Chrome brief, fill-everything rules, Review actions in any state (2026-11-25)
- `claude_brief.py`: everything about you (details incl. phone/address/birth date — user wants complete forms;
  `private=0` hides them), saved answers (no CAPTCHA/search/chat/salary duplicates), files to upload (tailored CV +
  letter, photo, documents), the CV as text, and fill rules (fill all, neutral option for sensitive declarations, never
  Submit/passwords/CAPTCHA/robot fields). Page `/claude[?app=ID]`; "🤖 Copy for Claude" in the extension panel (adds the
  questions Job Agent left open) and in every Review card's ⋯ menu.
- Answer agent: answers every question; sensitive declarations → "Prefer not to say / Keine Angabe" if offered, else
  the common honest answer as a 🤔 guess "please confirm"; 'unknown' only when impossible.
- Answers data: junk/test/broken entries removed (backup in profile/backups/); profile salary always wins over saved
  salary answers; salary and split fields (day/month/year boxes) are never learned. (An old copy had put an outdated figure back.)
- Review: ⋯ on every card in every state — 📤 I applied myself, ⏭ Skip, 🗑 Remove from Review (job stays in Jobs);
  a CV that finishes after you removed/skipped/submitted it never brings the card back. Extension 1.3.8.

## Round 30 — Panel works inside site pop-ups (2026-11-25, extension 1.3.9)
- LinkedIn Easy Apply (and other modal pop-ups / focus traps) made the Job Agent panel unclickable or swallowed typing.
  While a pop-up is open (native `dialog:modal`, or a visible `aria-modal` / `role=dialog` box) the panel's host is moved
  inside it and shown in the top layer (popover) so it stays in the corner above everything; back to <html> when it
  closes. MutationObserver (debounced) also re-attaches the panel if a site removes it. Test proves both cases fail
  without the change and pass with it.

## Round 31 — Extension files follow your edits (2026-11-25, extension 1.4.0)
- The extension kept each fetched file for the life of the tab, so a CV/letter changed in the dashboard (or Resume
  Matcher) stayed old in the 📎 files / tray. `/api/ext/kit` now pulls RM edits first (refresh_if_changed) and gives
  every file a version (mtime+size); the extension's cache key includes it, and the list is re-checked when you come
  back to the tab, focus the window or open the panel — a changed file is downloaded again right away.
  (✨ Fill's own attaching always fetched fresh.)

## Round 32 — Developer master thesis + action verbs (2026-11-25)
- Developer master: the thesis and two more sections existed but weren't in sectionMeta (never printed); now "Research &
  Projects" and "Earlier Projects & Publications" print, the empty "Projects" heading is hidden.
- Verbs: masters fixed by changing only the opening word (Developer had "Built" 8×, Analyst 4× + "Architected"); no
  opening verb > 2× now. RM prompts: "each leading verb at most twice across the whole CV" (was: only within one role)
  + architected/championed/pioneered/revolutionized/catalyzed/envisioned/harnessed/honed/fostered banned. Job Agent
  style check flags any opening word > 2× and inflated verbs; long-bullet check now > 23 words (RM rule 18–23).
  Backups: profile/backups/*_before_verbs_thesis.json.

## Round 33 — "CV + letter" when the AI is out of quota (2026-11-25, extension 1.4.1)
- Seen: Gemini daily quota exhausted + Claude CLI 5-hour limit → reading/scoring the ad failed, so the click never reached
  Resume Matcher. Now (single.try_job): reading/scoring are optional (noted, CV made anyway with the chosen/auto CV);
  if Resume Matcher's AI is busy / out of quota the job + application are saved as "queued" with next_try and your
  options (base CV etc.), and `tailor.retry_waiting()` (dashboard background thread, every 10 min; skipped while a
  search holds the run lock) makes them later. Retries: up to 12, spaced 10 → 60 min. `_tailor_app` passes the stored
  options. Extension shows "⏳ saved — waiting for the AI, retried by itself" instead of nothing.
- **Extension 1.4.2 — job boards with a side pane (LinkedIn search, Indeed, StepStone, XING)**: `content.js` reads the
  job from site-specific selectors (`JOB_SITES`: title, company, location, ad text) before JSON-LD / h1; the fallback
  text is the page's `main`/`article`, not the whole body (menus, job lists). The "CV + letter" card lists the four
  master CVs statically (`CV_CHOICES`) so the dropdown works even when `/api/ext/cv-suggest` fails (the failure is now
  shown: "pick one yourself, or reload the page" — usually a stale content script after an extension update). A 900 ms
  watcher follows LinkedIn's in-page job changes (URL or pane title) and refreshes title/company/suggestion unless you
  typed in that box (`data-edited`) or a CV is being made; at click time the job is re-read. `pyproject` pytest gets
  `pythonpath = ["."]` so `uv run pytest` collects tests importing `tests.test_assist`.
- **Extension 1.4.3 — "is it done?"**: while a CV + letter is being made the card shows a checklist (job saved → ad
  read → match score → tailoring in Resume Matcher → fact-check, ✅/🔄/▫️), a running timer on the button and
  "Not ready yet"; the raw steps are folded under Details, and it says that 📎 Your files are the general files until
  then. When done: "✅ … are ready · Took m:ss", the files list is reloaded with the tailored CV + letter. The CV
  suggestion reason is readable ("the ad is mostly analyst work (key words: analyst 7×, AI/ML 2×)").
- **Site search bars aren't form answers**: LinkedIn's "Describe the job you want" box got saved as a job answer.
  `learnItems` skips inputs in nav/header/[role=search] and comboboxes/searchboxes; `extfill.SKIP_RX` also skips such
  labels. The stray entry was removed from application 26.
- **Code updates never cut a CV off (busy.py)**: autoreload restarted the dashboard while two CVs were being made
  (two companies) — one stopped after Resume Matcher's export, one before; the extension then showed "ready" for a
  lost job (`status: none`). Now `tailor_one` runs inside `busy.work()`; autoreload waits (max 45 min) while any CV is
  in flight; in-flight ones are also written to `data/tailoring_inflight.json` and `busy.recover()` at startup puts
  them back in the waiting list (retry loop). `prepare_status` returns `lost` (shown as an error + Try again), never
  "ready" without files. Both were re-queued by hand.
- **Panel files say what they are**: "📄 CV — made for <company>" vs "📄 CV — general (Analyst master, not tailored)",
  plus a line "✅ Includes the CV + cover letter made for this job" / "ℹ️ No CV made for this job yet". A refused
  upload keeps the file's name in the message.
- **Form fill common sense (local, no AI)**: one "Adresse:" label over several boxes → street / postal code / city
  (the box's own name/placeholder first, else that order); "worked for us / a subsidiary before?", "relatives here?",
  "applied before?" → No (when nothing saved says otherwise); "Immediately" on a German form → "ab sofort", or
  today's date (TT.MM.JJJJ) when the label says "datum".
- **Why "Make my CV" took 5+ minutes**: `single._run` kept one SQLite write transaction open while the AI read and
  scored the ad (autoflush after `save_extract`), so every other write — LLM call logs, the LLM cache, the
  dashboard — waited the 60 s busy timeout and then failed silently, several times per run. Now it commits after
  each step (rollback on AI failure). Measured: Resume Matcher + fact-check ≈ 1 min; reading + scoring ≈ 5 s.
  Gemini: a 429 that says the *daily* quota is used up isn't retried (5 s + 10 s waits); that model is skipped for
  an hour (`gemini._out_until`).
- **Job ad not on the page (extension 1.4.5)**: the CV card has a "Job description" box saying where the text comes
  from (✅ found on this page · pasted by you · from <site>, with word count; ⚠️ opened when none is found). You
  can paste the ad, or press 🔎 Find it online: `jd_search.find` asks Claude (CLI, haiku → sonnet, `tools:
  [WebSearch]` in models.yaml — `claude_cli.SAFE_TOOLS` allows only WebSearch) for URLs of the ad itself, then Job
  Agent fetches them with PoliteClient (robots.txt; never LinkedIn/Indeed/StepStone/XING/Glassdoor) and keeps only
  pages whose title + company match and that have real text. Results are shown with site, words and a preview;
  nothing is used until you press "✅ Use this ad". Without an ad (page text < 300 chars, nothing pasted) the card
  doesn't start. Clicking another job in a LinkedIn list clears the pasted text.
- **LinkedIn search pages aren't one job (extension 1.4.6)**: `_existing_app` compared host + path only, and every
  LinkedIn search page is `linkedin.com/jobs/search-results` → "CV + letter" for one job answered "already prepared"
  with another job's CV and linked the tab to it (header + files). Now `phonefill.same_page` (job boards / pages
  with job ids: the ids must match). `opened_app`'s "opened in the last 10 min and the page mentions the company"
  rule is skipped on job boards (a job list mentions many companies). The wrong link was removed from ext_opens.json.
- **The panel starts over for each job**: when the job on screen changes (URL / job id / LinkedIn pane title), the
  previous result, header, typed-answers list, CV card and files are cleared and fetched again for the new job;
  a CV still being made keeps going in Job Agent (noted in the panel). ↺ in the header does the same by hand.
  A page with no form says "No application form to fill on this page" instead of "Nothing left — press Submit".
- **Reading the job on any page (extension 1.5.0)**: order — the job board's pane → what you taught it for this site
  (`siteRules` in chrome.storage: CSS paths learned when you correct title/company or AI read the page, saved when you
  press Make) → schema.org JobPosting → an ad inside a frame (`job-ask` / `frame-job` through the background) → the ad
  this tab showed in the last 30 min (`seen-ad` / `last-ad`, chrome.storage.session per tab — Apply → form) → AI:
  `/api/ext/read-job` (`jd_reader`, task `page_read`: Gemini flash-lite → flash → haiku, cached) returns title /
  company / location and only the ad's first and last words; the text is cut from the page locally, never AI-written
  → still nothing: 🔎 web search starts by itself (you confirm with "Use this ad"). AI/web only run once the CV card is
  opened. The card says where the text came from (✅ pane / page data · 🎓 taught · 🧩 frame · ↪ ad you viewed ·
  🧠 AI · 🌐 site) with 👁 show (dashed outline on the page). Company: og:site_name etc. unless it's an applicant
  system's name → company slug in Personio / Greenhouse / Lever / Ashby / Workable / SmartRecruiters / JOIN / Workday
  / softgarden / Recruitee / BambooHR / Teamtailor addresses → footer "© … GmbH" → page title → domain.
- **📌 Made files follow you to every tab**: when the extension makes (or finds) a CV + letter, that application is
  pinned (`data/ext_pinned.json`); any page that doesn't clearly belong to another saved job uses its files, labelled
  "📌 Carried over … for <company> — <title>". ↺ in the panel header unpins (`/api/ext/unpin`); making a CV for
  another job moves the pin. Moving between LinkedIn jobs keeps the pin.
- **👥 Profiles (one per person)**: `config.py` resolves the active profile once per process
  (env `JOBAGENT_PROFILE`, else `active:` in config/profiles.yaml). The first person keeps the original folders, so
  nothing moved; others: `profiles/<id>/{config,data,profile,output}`. Personal config files never fall back to
  another person's. Personal Keychain items (Gmail, Telegram, preferred password) are `<name>@<id>` for other
  profiles. Each extra profile has its OWN Resume Matcher: a second container `resume-matcher-<id>` from the same
  image (compose file in `profiles/<id>/`, own data volume, ports 3001/8001 for the second person, exports to
  `~/Desktop/Resume Matcher - <Name>`, AI/layout settings copied from the main config.json — nothing personal); the
  fork's files and the main container are untouched; `launchd/ensure_resume_matcher.sh` starts them at login.
  Switching (dashboard 👤 / `/api/profiles/use`) writes `active` and restarts the dashboard via launchd (CVs in
  flight finish first). Scheduled run / gmail poll / weekly / backup run once per ready profile (subprocess with
  `JOBAGENT_PROFILE`). The second profile starts empty (not ready until details, answer bank and master CVs are added).
  Lesson from the live switch test: the extension and phone app always work for the active profile — while the second
  profile was active for a few minutes, three answers the first person typed in Chrome were saved into the second
  profile's bank; they were moved back and the second profile emptied. The extension panel now shows "👤 <name>".
