# Rule campaign: connect with high-fit profile viewers and site visitors

Status: approved by Alp (23 Dec). Asked for by Emre (Slack, 23 Dec).

## Why

Emre wants one extra campaign for every founder doing outbound: people who viewed the founder's
LinkedIn profile, or whom RB2B saw on the site, and who fit the ICP well, get a connection
request from the founder. About five a day, no message. Databasin is the first: everyone there
with a fit of 3 or more.

Since December the LinkedIn reads ask nobody to connect; a campaign does. A campaign takes its
people from a People tag or from the model's placement, so nothing today puts "viewed my profile
and fits" into a campaign by itself.

## Goals

- A campaign can carry a rule: which sources, the lowest fit, and how many people a day.
- The sender's daily campaigns run enrolls the open leads that match, best fit first, in code.
- The sequence is one connection request with no note and no message.

## Non-goals

- Opening the campaign for every Tin member automatically. It is made per client with
  `create_campaign`.
- Changing the RB2B alert's own requests (fit 4, or fit 3 on a page that counts). `pickable`
  already keeps anyone from being asked twice.
- Messages, follow-ups or A/B segments.

## Anti-goals

- A second sender or a second set of limits. Requests go only through the sender's line.
- Asking someone a member took out of a campaign, a customer, or a lead who isn't open.

## Approaches

1. **A rule on the campaign row (chosen).** `sources`, `fit_min` and `daily_quota` on
   `campaigns`; the run enrolls matches in code, as it does a tag campaign's people. One place
   holds the rule, and it is what Emre asked Ege for ("add people to a campaign by source").
2. **Tag at read time, then a tag campaign.** The reads would tag viewers and visitors who fit.
   Rejected: the rule lives in two places (the reads and the campaign), and a tag stays after the
   fit changes.
3. **Queue from the reads again.** Rejected: #739 took that out so that asking shows as a
   campaign.

## Design

- **Rule.** Three nullable columns on `campaigns`: `rule_sources` (any of `profile_view`,
  `site_visit`), `rule_fit_min` (a number) and `rule_daily` (1 to 25, default 5). A campaign has
  a tag, a rule, or neither, never both.
- **Who matches.** An open lead on LinkedIn whose fit is at least `rule_fit_min` and who has a
  `viewed` event of the sender's profile (`profile_view`) or a `visited` event of their own, not
  a colleague's company visit (`site_visit`). The same exclusions as a tag campaign: in no
  campaign, never in this one, not taken out by a member, not a customer, askable by the sender.
- **Order.** Best fit first, then whoever viewed or visited last.
- **Quota.** Each run enrolls up to `rule_daily`, less the campaign's own people whose request
  is still to go. It doesn't wait for the enrollment room the sender's other campaigns left (a
  sender with a long list has none for weeks), and its requests are queued ahead of the rest, so
  the quota is about requests a day. It stays inside the sender's daily limit.
- **Fit scale.** A rule with no `fit_min` stores none and reads `people_icp.FIT_SHOWN` each run
  (3 today, 70 once #753 lands), and the fit field is `people_icp.FIT`, so either merge order
  works without a change here. An explicit `fit_min` is on whatever scale it was written for.
- **Where it is set.** `create_campaign` and `update_campaign` over MCP and the HTTP API take
  `rule`. The campaign page says "Takes profile viewers and site visitors with a fit of 3 or
  more, 5 a day". No editor in the dashboard yet.
- **Finishing.** Like a tag campaign, a rule campaign never finishes on its own: someone new can
  match any day.

## Left to the builder

Column names, the exact SQL, and where the page's line sits.
