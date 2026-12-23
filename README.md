# Job Tracker

Finds venture capital, private equity and startup finance jobs and events in Europe, and tracks your applications.
Built by Ion Kapagiannidis.

## Start (Windows)

1. Install [Python](https://www.python.org/downloads/) 3.12 or newer (free).
2. Install [Claude Code](https://claude.com/claude-code) and log in. It does the searching and needs a Claude account with
   Claude Code access. **Every search uses your own Claude allowance.**
3. Unzip this folder. Do not start the app from inside the zip.
4. Open a terminal in the unzipped folder, run `claude` once and confirm that you trust the folder. Then close it.
5. Double-click **Start Job Tracker.cmd**. Windows may ask whether you want to run a downloaded file.
   The app opens in your browser at http://localhost:4321.

Keep the black window open while you use the app; close it to stop.

## What it does

- **Jobs:** searches firms' careers pages and job boards by sector, level, country and language.
- **Events:** finds investor and startup events in the cities you choose.
- **Applications:** stages, deadlines, follow-up reminders, contacts and offer comparison.
- **CV and interviews:** upload your CV to see how well each job fits, tailor applications and practise interviews.

## Good to know

- **No jobs, contacts or CVs are included.** The tracker starts empty and fills with your own searches.
- **Your data stays in the `data` folder on your computer**, except what the AI agents need for a task: they send it to
  Claude, including your CV when you use the CV features.
- Tailored documents are drafts. Read them before you send them.
- Job adverts can close or change. Check the original posting before you apply.
- Email digests are optional. To use them, put your own mail settings in a file called `.env` (see `.env.example`).
