# Job Agent

Your own job-search assistant that runs **on your computer** (macOS or Windows) — free to use (Gemini free tier +
optional Claude Code subscription).

- **Finds jobs** on company career sites and job boards (focus: Germany), filters and scores them against your CV
- **Tailors your CV + cover letter** for each job with [Resume Matcher](https://github.com/Divya-Dhiraj/Resume-Matcher)
  (never invents experience — a fact check compares every CV with your master CV)
- **Fills application forms** in Chrome with the extension (any site), answers questions from your CV and past answers,
  attaches the right files — **you always press Submit yourself**
- **Dashboard** at http://127.0.0.1:8765: review, apply, track replies (Gmail), recruiter emails, progress
- **Several people** on one computer: each profile has its own data, settings, keys and Resume Matcher

Everything personal (your data, CVs, answers) stays on your computer. Keys are stored in the system keychain
(macOS Keychain / Windows Credential Manager), never in files or git.

---

## Using it yourself

This repository is read-only for others: **clone it** (or fork it into your own GitHub account) and run your own
copy — your data, keys and settings stay on your computer. Improvements are welcome as issues.

## Install

### What you need

| | macOS | Windows 10/11 |
|---|---|---|
| Python tool **uv** | `curl -LsSf https://astral.sh/uv/install.sh \| sh` | PowerShell: `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 \| iex"` |
| **git** | `xcode-select --install` | https://git-scm.com/download/win |
| **Docker Desktop** (for Resume Matcher) | https://www.docker.com/products/docker-desktop/ | same (WSL 2 backend) |
| **Google Chrome** | ✓ | ✓ |
| *optional* **Claude Code** (better letters/answers with your Claude subscription) | https://claude.com/claude-code | same |

### Get it and run the setup

```bash
git clone https://github.com/Divya-Dhiraj/job-agent.git
cd job-agent
uv sync
uv run jobagent setup
```

`jobagent setup` walks you through everything (about 10 minutes, every step can be skipped and repeated):

1. checks this computer and installs the browser used for form filling
2. your name, email, LinkedIn, city
3. answers for application forms (phone, address, work permit, start date, salary…)
4. your free **Gemini API key** (https://aistudio.google.com/apikey)
5. **Resume Matcher**: clones it next to this folder and starts it in Docker; then you upload your master CV(s) and
   pick which one is for which kind of job
6. which jobs to look for (analyst / AI / developer — or all)
7. *optional* **Gmail** (send applications by email, read replies): a Google Cloud OAuth client (Desktop app) JSON
8. *optional* **Telegram** notifications
9. the **Chrome extension** + pairing code, a Desktop icon, and starting at login with searches at 07:00 and 13:00

Then open the dashboard:

```bash
uv run jobagent ui
```

### Chrome extension

1. Chrome → `chrome://extensions` → turn on **Developer mode**
2. **Load unpacked** → choose the `chrome-extension` folder of this project
3. Click the Job Agent icon → paste the pairing code (setup shows it; also in the dashboard under Settings)

On any job ad: **🎯 CV + letter for this job**. On any application form: **✨ Fill**.
(The extension is also attached to every [release](https://github.com/Divya-Dhiraj/job-agent/releases) as a zip.)

### Phone app (Android) — optional

Use Job Agent from your phone, privately through [Tailscale](https://tailscale.com) (free):

1. Install Tailscale on your computer and phone (same account), then on the computer: `uv run jobagent remote setup`
   — it prints your private address (`https://<your-computer>.<tailnet>.ts.net`)
2. Download **JobAgent-android.apk** from the [latest release](https://github.com/Divya-Dhiraj/job-agent/releases/latest)
   on the phone, open it and allow installing
3. Open the app and type your address — done (change it later from the "Can't reach" page)

Prefer your own build with the address built in? `uv run jobagent mobile apk` (needs the Android command-line tools +
JDK 17). iPhone: the `ios/` app builds for the simulator with Xcode (`uv run jobagent mobile ios-sim`); on the phone,
open your address in Safari and *Add to Home Screen*.

### Desktop icon

`jobagent setup` puts a **Job Agent** icon on your Desktop (macOS app / Windows shortcut) that starts and opens the
dashboard. Run it again any time: `uv run python -c "from jobagent import shortcut; print(shortcut.create())"`.

---

## Everyday commands

| | |
|---|---|
| `uv run jobagent ui` | the dashboard |
| `uv run jobagent run` | search for jobs now |
| `uv run jobagent doctor` | check that everything is connected |
| `uv run jobagent setup` | run setup again (or parts of it) |
| `uv run jobagent rm ensure` / `rm masters` | start Resume Matcher / choose master CVs |
| `uv run jobagent services install` | start at login + scheduled searches (macOS launchd / Windows Task Scheduler) |
| `uv run jobagent profile create "First Last"` | add another person (own data, keys, Resume Matcher, Desktop folder) |
| `uv run jobagent secret set <name>` | store a key in the keychain |

## How your data is kept

- `data/`, `profile/`, `output/`, `profiles/` and your own `config/*.yaml` are **not** in git (see `.gitignore`);
  `config/examples/` has the templates setup starts from
- CVs + cover letters land in `~/Desktop/Resume Matcher/<Company>/<Role>/` (each extra profile:
  `~/Desktop/Resume Matcher - <Name>/`)
- Nothing is sent to an employer without you: emails need your Send + confirm, forms need your Submit
- Job boards that need a login (LinkedIn, Indeed, StepStone, XING, Glassdoor) are never scraped and never
  auto-submitted — open the ad in Chrome and use the extension

## Releases (maintainer)

```bash
uv run jobagent mobile apk-shared                    # output/JobAgent-android.apk (asks for the address)
cd chrome-extension && zip -r ../output/job-agent-extension.zip . && cd ..
gh release create vX.Y.Z output/JobAgent-android.apk output/job-agent-extension.zip --notes "…"
```

## For developers

```bash
uv run pytest          # all tests (Playwright: uv run playwright install chromium)
```

`CLAUDE.md` has the rules for working on this with Claude Code, `JOB_AGENT_SPEC.md` the spec, `DECISIONS.md` the
design decisions. OS-specific code lives only in `src/jobagent/osutil.py` and `src/jobagent/services.py`.
