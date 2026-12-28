# Accepted connection requests in Slack

When someone accepts a connection request from a teammate's LinkedIn, Tin posts it to the
client's notifications channel (`linkedin_accepts.py`). Every request counts, whatever asked:
a campaign's ([Leads and Campaigns](leads-campaigns.md)), a visitor alert's
([RB2B](rb2b-webhook.md#slack)), one the profile viewers or engagers reads queued before they stopped asking, and one a
member picked in People or an agent sent over MCP.

```
🟡 Jane Doe accepted Jake's connection request
Head of TA · Acme · Strong fit
Campaign: Hiring leads · asked Dec 16
✉️ Tin sends this message Sat Dec 20:
> Thanks for connecting, Jane. How do you hire at Acme?
[Open chat] [Open in Tin]
```

- **Who:** their name linked to LinkedIn, title, company and fit, whatever it is, or "Not scored yet".
  The post is edited once they are scored, or scored again.
- **Why they were asked:** the campaign's name; or "Asked after they read /pricing" for a visitor
  alert, "Asked after they viewed Jake's LinkedIn profile" or "engaged with Jake's LinkedIn
  posts" for those reads, "Asked by hand" for a member's pick, with the day it went out.
- **What comes next,** read as the campaigns run reads it (`campaigns.next_step`):
  - the day the campaign's message goes: its first run of the sender's campaigns workflow on or
    after the day the step is due, and the message itself, filled in as they will get it. A
    campaign that adapts its messages adds "adapted to them", since the words can still change a
    little. When
    Tin has nothing for a name in the message, it says so and that the sender writes;
  - "No message in this campaign: Jake writes to them", or "No campaign message follows" for a
    request outside a campaign;
  - the campaign or the sender's campaigns run is paused, so the message waits.
- **Edited as it changes** (`follow_posts`, every 15 minutes for 14 days): the message went (with the next
  follow-up's day), they replied, the lead was handed over or closed.
- **Nobody is mentioned.** The sender is named by first name, from their Tin account; when Tin
  can't read it the post says "the connection request".
- **Buttons:** Open chat (LinkedIn's compose link, else their profile) and Open in Tin (the lead).

With the project's [daily post](slack-client-messages.md) on, accepts get no post of their own: the
daily post lists them, with the same line about what comes next.

## Where and when

- **Channel:** the project's notifications channel in Tin's own Slack workspace
  (`tin-lite notifications-channel <project_id> <channel_id> --name tin-<client>-notifications`),
  else the channel on its RB2B hook. Posted through Tin's own Slack connection
  (`TIN_LITE_RB2B_SLACK_PROJECT_ID`). Neither set, nothing posts.
- **When:** on the five-minute RB2B Slack loop (`rb2b_slack.digest_loop`), after the quick read
  of who accepted (every four hours from 9:00 to 17:00 in the founder's time zone, for every
  member with a request waiting). The daily read and the campaigns run's read post too, at the
  next pass.
- **Not news:** only accepts Tin read in the last day are posted, so turning this on posts no
  backlog.
- **Once only:** each post is recorded under `accepted:<request>` in `rb2b_slack_posts` before
  Slack is called, the key the visitor alerts used for their own accepted posts.
