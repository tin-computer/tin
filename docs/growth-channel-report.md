# Growth Channel Reports

tin.computer's homepage form ("See how your competitors grow") takes a site and an email. Tin
turns each request into a private report page, `tin.computer/report/<slug>`, that compares the
company with four competitors on every growth channel, and emails it from a teammate's address. A request a
report doesn't fit (a hackathon or event, a placeholder site, a very large platform, a personal
site) gets a short polite no. The workflow is `growth.channel_report`; it runs on the team
project (`TIN_LITE_WORK_TEAM_PROJECT_ID`) and Tin pays for it.

## The request

- tin.computer's `/api/growth-channel` posts `{email, site, typed, surface, page, attribution}`
  to `POST /webhooks/growth-report` with `Authorization: Bearer
  <TIN_LITE_GROWTH_REPORT_SECRET>`. Tin keeps every request in `growth_reports` and answers
  `waiting` or `skipped` with the reason; tin.computer's team alert says which.
- The form accepts any address, so the guards that stop it being used to send our mail to
  strangers are Tin's: one email per address (no `+tag`, Gmail dots dropped) and one report per
  site every 30 days, at most 40 requests a day and 10 a day from one mail domain. A request
  past a guard is kept as `skipped`. These are runaway guards, far above the few requests a day
  the form gets. The address's domain need not match the site.
- The run starts as `TIN_LITE_GROWTH_REPORT_MEMBER` (a member of the team project). A start
  that fails is retried by the main process's sweep every minute, five times.

## The run

1. **Triage.** Read the lead's site (homepage, pricing page, sitemap sections, social links,
   job boards). One Gemini 4 Neon call decides `report`, `decline` or `unreadable` and, for a
   report, the company's name, market, eight buyer questions and up to seven competitors. Tin
   uses the first four whose sites answer; a site that refuses automated reads (Cloudflare)
   still counts, since the check is for made-up domains. An unreadable site gets no email.
2. **Evidence**, the same for all five companies: Meta ads (searched by domain, then by name),
   LinkedIn ads, top organic pages, news, LinkedIn company posts and YouTube through Delegate;
   Google's Ads Transparency; three web searches (talks and shows, LinkedIn, reviews). A
   section that couldn't be read is marked "not available", never read as nothing. At the
   same time `ai_answers_measure` asks the eight questions in ChatGPT and Gemini.
3. **Scores.** One Gemini 4 Neon call rates every company on 16 channels from 0 to 3, side by
   side, from the evidence only. The ad libraries hold the ad rows in code: none found is 0,
   some found is at least 1.
4. **The page.** A channel is marked Explore where a competitor is two levels ahead of the lead
   (four answers ahead on AI answers). Logos are served by Tin, raster only.
5. **The email** from `TIN_LITE_GROWTH_REPORT_SENDER` (`Name <address>`, signed with the name's
   first word), bcc `TIN_LITE_GROWTH_REPORT_BCC`, through the team project's Google Workspace
   connection. Tin sends only when `TIN_LITE_GROWTH_REPORT_SEND=true`, a sender is set and the
   connected Gmail lists it under Send mail as, verified; otherwise the email is held and the
   request says why.
6. What Tin did, with every cell's evidence, goes to
   `growth-channel-reports/requests/<day>-<name>-<id>.md` in the team project's Files.

## The page

`GET /api/public/growth-reports/<slug>` serves the page's data (noindex) and
`/api/public/growth-reports/<slug>/logos/<n>` the logos. tin.computer's report route renders
its three hand-made reports itself and reads every other slug from here.

Code: `growth_report.py` (prompts, checks, page, emails), `growth_report_evidence.py` (reads),
`growth_report_activities.py`, `growth_report_api.py`; migration 115.
