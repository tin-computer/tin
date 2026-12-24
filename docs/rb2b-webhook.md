# RB2B visitors

RB2B matches visits to a project's site with people (or only companies) and posts each one to
a webhook. Every project has its own address. Tin keeps what RB2B posts, starts a
`people.rb2b_visitor` run for each person, and the run puts them in [People](people-records.md),
reads their visit in the project's PostHog and rates them against `strategy/ICP.md`.

## The address

- Integrations has an RB2B card. **Set up** makes the address,
  `https://<TIN_LITE_PUBLIC_URL>/webhooks/rb2b/<token>`, to paste into RB2B under
  Integrations → Webhook. RB2B's "Send repeat visitor data" sends every visit, not only the
  first; its test event marks the card "test event received".
- The token is the credential: RB2B sends no signature, secret or account ID. Tin keeps its
  SHA-256 to find the project, and the token sealed with the integration credential key
  (context `rb2b:<project>`) so the card can show the address again. "New address" replaces
  it (the old one stops working); "Remove" stops it. Any project member can do either.
- Runs start as the member who set the address up. If they leave the project, visitors wait
  and the card says to set it up again.
- Code: `rb2b_api.py` (the endpoint, the card's API), `rb2b.py` (payload, People and PostHog),
  `rb2b_activities.py`, `static/rb2b.js`; migration 087.

### Always answering

RB2B turns the integration off after a delivery that gets no 200 within 15 seconds, and a
founder has to turn it back on by hand. So:

- The endpoint keeps the payload and answers; the run starts after, in the background
  (`rb2b_api.rb2b_webhook`), and keeping it is bounded by `RECEIVE_SECONDS` (8). A start that
  fails is retried by the main process's sweep (`waiting_visits_loop`, every minute, for
  visits waiting over half a minute) and with the project's next visitor.
- Deploys restart the main process (30 to 50 seconds without HTTP). `/webhooks/*` goes
  through Caddy to the intake first (`tin-lite-intake@<port>.service`: the same release with
  `TIN_LITE_WEB_ONLY=true`, three database connections, no worker or loops) and to the main
  process when no intake slot answers. `activate_release.sh` starts the new release's slot
  before it stops the old one, so the intake always answers
  ([procedures across restarts](procedure-restarts.md#the-relay-never-goes-away)).
- Postgres allows 25 connections in all. A rating holds one for its whole model call, so
  `people_icp.PARALLEL` (4) stays well under the main process's pool (`TIN_LITE_DB_POOL_MAX`,
  10); at 10 a rating run took every connection and the webhook timed out.

## What RB2B posts

A flat JSON object with spaced keys ("LinkedIn URL", "First Name", "Title", "Company Name",
"Website", "City", "State", "Seen At", "Captured URL", "Referrer", "Tags", …). Tin reads empty
strings as missing, "Seen At" leniently (RB2B's own sample isn't ISO 8601; no zone is UTC), and
the repeat flag as either `is_repeat_visit` or `is_repeat_visitor`.

`POST /webhooks/rb2b/{token}` always answers 200 with an empty body, within RB2B's 15 seconds,
for a token nobody has and a body that isn't JSON too: RB2B disconnects an address on anything
else. It keeps the payload in `rb2b_visits`, once per profile, time and page, as one of:

- `person`: starts the visitor's run (start key `rb2b:<visit>`, as the `api` trigger).
- `company`: RB2B named only the company (no first name, a /company/ LinkedIn page). Starts the
  same run, which judges the company and looks for people there (see
  [A company-only visit](#a-company-only-visit)).
- `test`: RB2B's "RB2B Test Payload"; only the card's line changes.

A run that can't start (credits, a member who left) keeps its reason on the visit and on the
card; the project's next visitor tries the waiting ones again, up to three, from the last week.

## The run

`people.rb2b_visitor`, started only from the webhook (`_rb2b`), steps:

1. **Record** (`rb2b_record`): the person by their LinkedIn profile, plus RB2B's email when it
   is real, with name, headline ("Title at Company"), company (with its website), position and
   location wherever nothing else set them. A forgotten person, or one without a readable
   profile, goes no further.
2. **Wait** until ten minutes after RB2B's time, so PostHog has the visit (a Temporal timer).
3. **Enrich** (`rb2b_enrich`): the visit in the project's PostHog connection: the session on
   that page within -60/+120 s of RB2B's time (city breaks a tie), its pages and time, how it
   arrived (ad and keyword, search, AI assistant, social, referral, direct), other visits in
   90 days, how the person first arrived, and a replay link when there's a recording. It
   becomes a `visited` event (key `rb2b:<person>:<minute>`, the same the RB2B Slack reader
   used), which keeps every page of the visit and its title for the post's page check, each page
   in reading order with its address (no query string) and seconds on it for People (PostHog's
   `$prev_pageview_duration`, else the time to the next page view or the session's last event), and the
   person's "On the site", summary and "Came from". Without PostHog, or when it
   doesn't answer, the event says so; the visit is kept either way.
   The event also keeps the session and its numbers (time open and active, clicks, keys and
   mouse activity from `session_replay_events`, place, device, scroll on each page); a refused
   recording query leaves the visit its pages. The step then reads the person's other visits
   from PostHog, one event a session, and works out their intent
   ([People records](people-records.md#intent)). None of that can fail the step.
4. **Rate** (`rb2b_rate`): the shared ICP rating for this person only (fit 0 to 100), with web
   search. Skipped without an ICP file or `GEMINI_API_KEY`.
5. **Post** (`rb2b_notify`): a strong fit (80 or more), or a good one (70 or more) with a visit that read a page that
   counts, gets a post of their own in the project's Slack channel and a connection request
   from the alert sender (see [Slack](#slack)). Others wait for the digest.
6. **Publish** (`rb2b_publish`): `people/rb2b-visitors.md`, the 100 latest visitors with their
   ratings, replaced each run; the run's line is the visitor and their rating ("Jane Doe,
   Founder at Acme: 87 · Strong fit, intent 32.").

A company-only visit takes its own steps after **Record**; see below.

Temporal history holds the run ID, the visit's outcome and the wait. The payload, the person
and the visit stay in Postgres. Project deletion removes the hook, the visits and the run's
receipts.

## A company-only visit

RB2B often matches a visit's network to an organisation and to nobody in it. The same run then
(`rb2b_company.py`, `rb2b_company_activities.py`, behind the `rb2b-company-v1` patch):

1. **Judge** (`rb2b_company_judge`): Tin first checks whether the company's website still
   opens and where it lands (`company_site.py`: `https://site` then `https://www.site`, every
   hop resolved and refused unless all its addresses are public, only the status and redirect
   headers read). A site that doesn't resolve, or redirects to another company's, often means
   it was bought or renamed (a bought company's `northwindfreight.com` landing on
   `freight.globex.com`). The check is kept on the visit (`site_check`) and shown in Slack
   ("northwindfreight.com → freight.globex.com", "a.com (doesn't open)").
   The ICP model (`people.icp`, Gemini 4 Neon, web search on) then reads the ICP file, what
   RB2B said (name, website, industry, size, revenue, the page and referrer), the site check,
   and what the team knows of that company (`people_signals.at_company`): people there with their
   fit, what they did and whether they are customers, and its earlier visits. It checks whether the company was bought, merged or renamed or
   is now a unit of a larger one, and judges size and who decides against the owner when it
   is. It decides whether the company is worth chasing, picks its level from 0 to 4 on the company
   scale a person's [fit](people-records.md#fit) uses, notes what happened there that could
   start a purchase, and names the job titles to look for, who owns it now (`now_part_of`), the
   domain its people work under now (`people_domain`) and the unit's name when people put it
   in their titles (`unit`, "Globex Freight"). The prompt says RB2B's location is the
   visitor's network, not the company's office. The sources it cites are kept on the visit
   under the pages' own addresses (see [Neon's calls, kept](#neons-calls-kept)).
   The model searches the web and the visit is the visitor's to write, so it reads the page
   only as a path of at most 120 characters on the project's own site (the product address of
   its Start here plan; elsewhere, none), where the visit came from only as a channel label
   ("Organic search: Google", "Referral: another site"), and every URL in what it reads cut to
   host and path. The prompt calls all of it untrusted data.
   Code skips nothing: an internet provider's or hosting network, a company too small or too
   large, an existing customer are the model's call, and its reason says which. A company
   judged in the last seven days (same website) keeps that verdict and its people: nothing is
   judged, bought or posted again. Without an ICP file or `GEMINI_API_KEY` it isn't judged.
2. **Find** (`rb2b_company_find`, only when worth chasing): through
   [Delegate](https://dlgt.io) with Tin's `DELEGATE_API_KEY`, at `people_domain` when the
   model gave one, else at the company's own:
   - QuickEnrich's contact finder by that domain and the model's titles (free), and when there
     is a `unit`, once more for people with the unit's name in their title (free);
   - when that lists nobody with a LinkedIn profile, one ContactOut people search (three
     people at most, $0.10 each);
   - with more than one candidate, the model shortlists up to five (no web search), preferring
     the unit and country the visit points to, and listing the same person once (a Bob and a
     Robert with the same surname and role are often one person with two profiles);
   - an Apify LinkedIn profile read of those (about a cent each) keeps only people whose
     current position is at the company or at its owner, and brings what the profile says
     about itself: connections, followers, jobs listed, when the current job started, a photo
     and an about section. A read that doesn't answer keeps them unchecked;
   - **review**: one model call (web search on) with the shortlist and their profiles decides
     whom to contact and rates them against each other. It drops the same person twice
     (keeping the profile that looks used), a profile that looks abandoned (2
     connections, one undated job, no photo) and anyone who neither buys nor feels the
     problem. Up to three are kept, best first; the others are on the visit as `dropped`, each
     with why. An answer that can't be used keeps the first three, rated by the shared rater.

   Every LinkedIn URL comes from a data service, never from the model. Each order has a receipt
   whose key is also Delegate's idempotency key, so an order repeated after a crash is the same
   order; a refused quote buys nothing and Delegate refunds a failed job. The people kept go
   into People (source `rb2b`) with a `visited` event (`source: rb2b_company`) saying the visit
   was matched to their company, not to them, their employer as their profile names it, and
   the review's rating, written after the event so it is current. Someone Tin already knew
   something about is rated by the shared rater instead, which reads all of it. The event also keeps the
   company's visit as PostHog shows it, read once per run as for a person's visit: each page
   with its time (linked only when it is on the project's own site) and the recording.
3. **Rate** (`rb2b_company_rate`): anyone the review couldn't rate, by the shared ICP rating.
4. **Post** (`rb2b_company_notify`): the strong and good fits found there get one Slack post
   when the visit read a page that counts (below). A company worth chasing at level 3 or 4 where
   nobody fits gets a post without a contact, once a week at most. The rest go in the digest.

Runaway guards, since Tin funds all of it and a leaked webhook address must not run up its
bill:

- at most 200 company runs per project a day (`rb2b_api.COMPANY_RUNS_PER_DAY`), counted by
  when each visit claimed its run (`claimed_at`); the count and the claim happen in one
  transaction under a per-project lock. A company visit over it is kept, marked `no_start` and
  never started, not even by the retry of waiting visits;
- at most $5 of Delegate orders per project a day (`rb2b_company.DELEGATE_USD_PER_DAY`, summed
  from the order receipts of the last 24 hours). Each order first reserves its cap in its
  receipt, in one transaction under a second per-project lock, so runs at once count each
  other's reservations; the receipt then settles to the quoted price (nothing when refused or
  refunded). A company that would pass it is still judged and posted; its run's line says the
  people search was skipped for today's limit;
- no backfill: migration 089 marks every company visit received before it `no_start`.

The verdict, the people kept, how many the services listed, how many had left and what
Delegate charged are on the visit (`rb2b_visits.company`, migration 089). The run's line says
the verdict ("RB2B named only Acme: worth chasing (company fit 4 of 4); 2 people to contact
there."). Without `DELEGATE_API_KEY` a company is still judged and posted, with nobody found.

## Neon's calls, kept

Every call to the ICP model (`people.icp`: the company's judge, shortlist and review, and each
person's rating, here and in the LinkedIn reads) is kept in `model_call_logs` (migration 095,
`model_logs.py`): the instructions and messages sent, the schema and settings, the answer's
text and parsed answer, the searches it ran and the pages it rested on, or the kind of error
when nothing came back. `model_logs.calls(conn, run_id)` reads a run's calls in order. Prompts
hold people's names, headlines and the team's notes, so rows are kept 90 days (older ones are
deleted a batch at a time on each write) and go with their project. Writing a log never fails
the call.

Gemini names the pages it searched by redirect links on `vertexaisearch.cloud.google.com`
that expire, and the model copies them into its `sources`. Tin asks Google where each one
points (a HEAD request to that host only, reading the Location header; `grounding_links.py`)
and keeps the page's own address in the answer, its receipt and the log. A grounded answer that
cites pages but lists no search query counts one search, not none.

## Phone numbers for leads

A person rated a good or strong fit (70 or more) who did something Tin saw (a visit, a reaction, a
comment, a profile view or a star; someone known only from a bulk import of connections never
counts), with a LinkedIn profile, no phone and no `customer: yes`, gets one lookup (`lead_phones`): Delegate's `contactout-linkedin-phone`
($0.15, not billed when ContactOut has no number). It runs right after the rating in
`rb2b_rate` and `rb2b_company_rate`, and in `people.rate` after its rounds, so earlier leads are
looked up too. The numbers go into the person's `phone` value, shown as a Phone row in People's
panel with ContactOut's count; ContactOut doesn't say which number is mobile or current. A
member's own phone is never replaced.

Each person is looked up once, ever: the receipt is keyed `phones:<project>:<person>`, and its
key is also Delegate's idempotency key. The receipt holds the order and its price, never the
numbers, so forgetting a person removes them. A daily guard of $20 a project
(`lead_phones.USD_PER_DAY`) holds further lookups for a later run, reserved under a
per-project lock like company orders. Without `DELEGATE_API_KEY` nothing is looked up.

## Slack

Operator-configured, for Tin's managed clients. The posts go to the channel Tin shares with the
client in Tin's own Slack workspace, through Tin's own Slack connection: the one of the project
`TIN_LITE_RB2B_SLACK_PROJECT_ID` names (Tin Computer in production). An operator sets each
client project's notifications channel (tin-<client>-notifications), which also gets every
[accepted connection request](linkedin-accepts.md); a project without one falls back to the
channel on its RB2B hook:

    tin-lite notifications-channel <project_id> <channel_id> --name tin-databasin-notifications
    tin-lite notifications-channel <project_id> none
    tin-lite rb2b-channel <project_id> <channel_id> --name tin-databasin-notifications
    tin-lite rb2b-channel <project_id> none

Tin's bot has to be in a private channel to post there. Founders don't see or set any of this;
the RB2B card shows nothing about Slack. `rb2b_slack.destination` is the one place that reads
it; with the setting unset or no channel, nothing posts. Links in a message are only a LinkedIn
profile rebuilt from the person's identifiers and LinkedIn's compose link to a profile ID Tin
read.

Each alert says one action: a connection request from the project's alert sender
(`rb2b_alerts.py`). An operator sets the sender, their first name and Slack user, and the pages
that count, all optional:

    tin-lite rb2b-alerts <project_id> --member <clerk_user_id> --name Jake \
        --slack-user U0C9QKW28PP --pages /pricing/,/trust/,/epic/,/tech/,/learn/
    tin-lite rb2b-alerts <project_id> --member none
    tin-lite rb2b-alerts <project_id> --pages all

- **Who gets a post.** A strong fit RB2B named, whatever page they read. A good fit RB2B named,
  and the strong and good fits Tin found at a company RB2B matched without naming the visitor,
  only when a page of the visit starts with one of the project's prefixes (with none set every
  page counts). Nobody is posted twice in a project (`rb2b_alerts`); a company post names only
  people not posted before. The sender's own LinkedIn reads post too: a new strong or good fit
  who viewed the sender's profile or reacted to their post in the last week, at most ten a read,
  and never on the sender's first read.
- **The request.** Queued in the sender's own line (`linkedin_requests.ask`) and sent by their
  sending run under its consent, caps and window. With no sender, or their sending off, nothing
  is queued and the post says nothing about a request.
- **👋 at once, edited when the request goes out.** Who (name linked to LinkedIn, title,
  company), what they did and where from ("Read /pricing, from Google"; the page's title when
  PostHog kept one), the estimated revenue RB2B gave, and once the request has gone out
  "✅ Connection request sent from Jake". A company post reads "Someone at <company> read …" and
  lists the people the requests went to; people whose request hasn't gone out yet are listed as
  contacts. The post is posted at once and edited (`chat.update`) when a request goes out, so the
  ✅ is always true. No buttons, no footer.
- **🟡 when someone accepts.** Posted by [linkedin_accepts](linkedin-accepts.md), as for every
  accepted request: "Joseph Reppert accepted Jake's connection request", what they did and
  what Tin does next. Someone already connected to the sender gets a 🟡 post that mentions the
  sender's Slack user, "@Jake <name> is already connected", instead of the 👋 post.
- **Who accepted, faster.** For every member with a request waiting for an answer (an alert's, a
  campaign's or any other), Tin reads the newest page of their connections list (LinkedIn's
  "recently added" order) every four hours from 9:00 to 17:00 in the founder's time zone and
  accepts every request to someone on it. The daily read still settles the rest. The read is
  paid and observed as the member's sending run's.
- **Everyone else, at 18:00 in the project's time zone.** One digest of the visitors since the
  previous one: a heading ("🌙 9 more visitors today"), then a line per group that has anyone,
  each a list of names linked to LinkedIn: good fits whose visit read no page that counts, weak
  fits, not a fit, not rated, and last the companies without a post of their own. A group too
  long for Slack ends with how many more are in Tin; a button opens People. A day with nobody
  posts nothing. A small loop in the app (`rb2b_slack.digest_loop`) checks every five minutes; a
  digest is keyed by its local date, so it goes once. The same loop edits the 👋 posts, posts
  the 🟡 ones, runs the quick reads and posts and redraws the accepted posts.
- **Once only.** Every message is recorded as `sending` in `rb2b_slack_posts`, and committed,
  before Slack is called. A refused post is recorded as failed and the run goes on; a row left
  `sending` may be in the channel, so it becomes `unknown` and is never sent again.

## Warm paths

After rating, `rb2b_warm` looks for a way in through the LinkedIn networks of the project's own
members, never another project's (`warm_paths.py`), and keeps it in the step's receipt. The
Slack posts no longer show it (they say one action); the closest path is:

1. **Already connected** (free): a member's `connected` relationship with the visitor in People.
   `🤝 Ege is already connected`.
2. **Second degree** (one LinkedIn read): for a good or strong fit with no direct connection,
   one search of a member's second-degree network for the visitor's name, through their saved
   session in the existing search sandbox (`kind: search`, document transport). The visitor's
   card is the one with their profile, or the one namesake whose headline names their company;
   its "X, Y & N other mutual connections" gives `🤝 2nd degree via Mira Chen + 11 others`.
   The run starter's session (the member who set up the webhook) is tried first, then any
   other member of the project with cloud reading on: every member's network serves the
   project's warm paths by default, unlike Tin's other LinkedIn reads, which use only their
   starter's. Managed clients are told this when Tin sets them up. It never crosses projects. The
   read is receipted before the sandbox starts and never bought twice; one that can't run
   leaves the message without the line. Searches are capped at
   `warm_paths.SEARCHES_PER_DAY` per project per day as a runaway guard.
3. **Someone at their company** (free): the members' first-degree connections whose current
   `company` (from `social.linkedin_connections`' profile reads) matches the visitor's, compared
   without case, accents, punctuation or legal suffixes.
   `🤝 Ege knows Mira Chen (Treasury) + 1 more at Valley Bank`.

A company-only visit gets the third line too, with the company RB2B named: who on the team
knows someone there, from the same connections. It's read when the message is written.

Members are named by their Tin first name; without one, the line says "Your team". The result
stays in the step's receipt; Temporal carries the run ID only. Tiers 1 and 3 need a member to
have run `social.linkedin_connections`; tier 2 needs cloud reading on a member's LinkedIn card.

## Billing

Tin funds it (`tin-funded-rb2b-visitors-v1`), as it does the LinkedIn reads' rating: the
PostHog reads, the model calls and Delegate's orders cost the founder nothing. Model usage is
still recorded per call; Delegate's charge is on the visit and in each order's receipt. A
company worth chasing costs about $0.15 to $0.20 in model calls (the judge, the shortlist and
the review) and up to $0.45 at Delegate (about $0.05 for five profile reads when the free
finder finds people).

## Next

Setting the channel from the RB2B card once posts are offered beyond Tin's clients.
