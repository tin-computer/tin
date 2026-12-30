# Write today's blog post

`content.blog_post` writes one blog post a day from the news and delivers it as a pull request
on the client's website repository. It runs for any client; the client's own rules live in one
project file, `blog.md`.

## How a run goes

An Antigravity agent on Gemini 4 Neon (see [agent harnesses](agent-harnesses.md)) gets the job,
the inputs and where things are, and chooses its own method:

1. It reads the day's news from the project's files: `intel/reports/<day>/report.md` and its
   brief, written by [daily intelligence](daily-intelligence.md), and the world stories where
   the project holds them. Then `company.md`, `blog.md`, the writing-style files and the
   earlier posts in the repository.
2. It picks one subject and angle. Every run ends with a post. A second story worth its own
   post goes under "Next subjects" in the notes, and a later run may pick it up.
3. It writes down what the post has to establish and hands the research to subagents: the
   primary source, every practical option, what people said, when things changed.
   reddit.com refuses the sandbox, so the agent reads Reddit through Arctic Shift, as
   [daily intelligence](daily-intelligence.md) does.
4. It writes a plan (`plan.md`: the reader's question, the finding, the stakes, the work done,
   the sections in order), and every output comes from it. Before it looks
   anything up it writes down what it expects (`expected.md`), and the post may only say "I
   expected" about something in that file. Then it cuts the plan down to a story of 250 words
   and at most twelve facts (`story.md`); a finding that isn't there isn't in the post, and one
   that would make its own headline goes under "Next subjects". A claim that something is broken
   says who would really run into it. It plans and
   rewrites with the `ste-writing` skill, a loose plain-English foundation; the client's own
   rules win where they differ.
5. It outlines the post before anyone writes it (`outline.md`): the post in one sentence for a
   friend in another field, what that friend has to know first, the introduction,
   grown from two spoken sentences by answering what the friend would ask next, and each section's heading with one line for every paragraph's point. A fresh
   subagent that sees only the outline says back what the post tells the reader and lists what
   it couldn't follow, and the outline is fixed until that comes out right. A heading gives the
   section's point or names the thing itself; one that would fit another post is empty.
6. A fresh subagent drafts the post as plain Markdown from `outline.md` and `story.md`, the
   client's style files and the prompt's "How it should sound" alone, because an agent that has just read everything
   writes compressed notes. The main agent checks the draft against the research, then
   tests the introduction: a fresh subagent that sees only it and the title retells it in two
   sentences, names the hardest sentence and what it didn't need, and scores how clear it was. What
   it left out is cut, what it said more plainly replaces the original, and a new reader checks the
   result, up to five; after two low scores the introduction is grown again from its two sentences.
   The one used is checked word by word against the facts. It builds the
   page in the site's own code, with the newest posts' components but never their wording, and
   draws the header where the client's posts have one. The title on the page tells the post's main
   story so an outsider understands what happened, and says one thing. A separate search title, as
   the page renders it with any brand suffix, keeps to 60 characters and the description to
   120–155, so Google shows both whole; this holds for every client, whatever `blog.md` says.
   A claim, its example and its consequence stay in one paragraph, and the length is the
   subject's, up to 5,000 words. Titles and headings the client's editor picked come from
   `blog.md`, never from the prompt. A post sells nothing: no call booking or product pitch,
   only the site's email capture or survey.
7. It runs the site locally, opens the post in the sandbox's browser at 390 px and desktop
   width, looks at screenshots, fixes what it sees, and runs the repository's own checks.
8. When the subject passes a three-question LinkedIn test (reach, size, a hook a stranger
   gets), it drafts a LinkedIn post and renders its image with the skill's `card.py`, in the
   colours and logo of `blog.md`'s "Social image" section. Nothing posts it.
9. One fresh subagent edits: it reads the post as a reader would, without the research, says
   in one plain sentence what the introduction tells it and simplifies an introduction that is
   harder than that sentence, checks that each paragraph follows from the one before, marks where it would stop or reread and fixes those places. It cuts whole details, never
   shortens a sentence by packing it, and leaves alone what reads well. It also reviews
   the survey and LinkedIn draft. Then the agent runs the `blog-check` script on the final
   text (see below) and fixes what it reports.
10. Tin opens the pull request and writes the receipt to `reports/blog/<run_id>.md`, with the
   agent's notes on the run (subject and why, plan, outline, tests, the LinkedIn draft, next
   subjects, sources, what it is unsure of, checks it ran).

Tin reruns nothing on the agent's behalf: the definition declares no verification commands,
so a check never fails a run that already wrote its post. The pull request's own CI is the
site's check.

A scheduled run that fails before Tin opens its pull request starts once more on its own,
whatever the cause (`retry_failed_scheduled_runs` in the catalog), since a missed day's post
is otherwise gone. The retry is a new run with its own spending ceiling; the failed run's
Activity names it. A run that opened, or may have opened, its pull request is never retried,
and a retry that fails is not retried again.

## `blog.md`

`blog.md` sits at the root of the project's files, next to `company.md`, where a client's own
agent can read and edit it over MCP. It holds what is specific to this client's blog: readers,
subjects, the shape of a post, calls to action, where posts live in the repository, how to run
the site locally, header art, titles and headings the client's editor picked (the workflow
writes new ones that work the same way), and corrections people have made to earlier posts. The
workflow works without it and then follows the newest posts in the repository. Facts and banned
words stay in `company.md`; voice stays in the writing-style files.

`blog.md` may name a persona, with its file at `.agents/skills/writing-style-<name>/SKILL.md`.
The agent is then that persona for the whole run: it chooses the subject, tries things and
writes as "I". The character may be invented. What it says it did, saw or expected may not, and
a persona that is an AI says so in the byline and never passes for a person.

## The check script

`skills/blog-check/check.py` reads the post as Markdown and the other outputs as JSON
(description, survey, LinkedIn draft and image headline, Slack summary) and lists what to fix:
lengths, three survey questions with three options each and no yes/no sets, calls to action,
unrounded numbers in the lines people skim, and the hard entries of a slop list of wording
that reads as machine-written (`slop_terms.json`, from Emre's list). The agent runs the script
and never reads the list. Quotes, code, names mid-sentence, FAQ questions and the sources are
left alone. The script always exits 0: it reports and the agent fixes; it never fails a run.

It also prints Voice (`voice.py`): how the text sounds, against the middle 80 percent of 886
technical posts that did well on Hacker News (`voice_ranges.json`): numbers, names and code per
100 words, everyday and connecting words, words for people and for reasoning, sentence and
paragraph length, headings, lists. It names the measures outside the range and the paragraphs that read like
notes. It says where to rewrite, not what to write; passing every measure doesn't make a post
good.

## X search

A client need not connect X. A procedure that declares `"x_search": {"max_searches": n}` gets
the `search_x` tool on its `tin-run` server: public posts from about the last seven days,
read through Tin's own X account's web session (the X reader, `TIN_LITE_X_WEB_*`; see
[daily intelligence](daily-intelligence.md#operating-it)), the same session that reads clients'
X Lists. The reads cost nothing; they are counted on the run, and the count is a runaway guard.
Without a reader, or when X won't answer, the tool refuses in a sentence and the agent uses the
web. The
grant is the run's one run-tool grant, so such a procedure declares no services.

## Files in the pull request

A pull request from a procedure may carry binary files (an image, a font): the sandbox sends
them as base64 and Tin commits their bytes. The file and size limits (60 files, 10 MB) are
runaway guards, not a budget.

## Merging without a review

The saved workflow's `delivery` input says where the post goes. `pull_request`, the default,
leaves each post for a person to merge. `main` is for a client who wants no review of each
post: after the pull request opens, Tin merges it itself (`blog_publish.py`), under the rules
`website.change` merges by:

- the repository's required checks pass, and the site's own build passes (a deploy preview
  when there is one, else every check);
- the branch still holds exactly the files Tin opened it with;
- no file serves a protected page;
- never on a conflict, a draft or checks Tin can't read;
- a required review holds the post, unless the repository lets Tin past it (below).

**A repository that requires a review.** GitHub calls such a pull request `blocked`, and Tin
can't approve its own. The client can put Tin's GitHub App on the bypass list of every ruleset
that covers the default branch (Settings → Rules → Rulesets, "For pull requests only"). Tin
then merges the post while GitHub still says `blocked` (`bypass_verdict`). A bypass covers the
whole ruleset, so GitHub no longer enforces the required checks on that merge and Tin does:
each one must have reported and passed, or been skipped. Any rule beyond the review, the checks
and pushes to the branch (code scanning, signed commits, a required workflow) keeps the post
open, since Tin can't check it. A requested change, an open review thread or a branch behind
the default one does not hold the post. Classic branch protection gets no such merge, because Tin can't
read who may bypass it. The receipt records `bypass`: the rulesets and the checks Tin held it
to. Only posts merge this way; `website.change` never merges on `blocked`.

Anything else leaves the pull request open; Activity and the Slack note say why, and the run
still succeeds. The choice is the saved input a project member made. The agent and the
project's files can't make it, and the merge reads nothing from `blog.md`.

Once Tin merged a post, it asks Google to index it when an operator has opened the site's
Search Console property to the project. The address comes from the `Post:` line the agent puts
first in the pull request's description; see [request indexing](search-indexing.md#daily-blog-posts).

## The Slack note

Once the pull request is open (and merged or left open, when `delivery` is `main`), Tin posts
in the client's channel. The header reads "Blog published: <title>" once Tin merged the post,
and "Blog ready for review: <title>" while its pull request is open. Then come the
agent's two-sentence summary, one desktop screenshot of the top of the page, and buttons to
the pull request and the preview. Below them: one line naming the editors Tin will pitch once
the post is live, the places the client's founder should post from their own account (share
items marked `"founder": true`), and the LinkedIn draft with its image when the run wrote one.

The full pitches and their texts go to Tin's own channel, not the client's.

## Where to share

The agent ends its notes with a `## Where to share` section holding one code block fenced as
`json share`: emails to newsletter editors, X posts to reply to, and places only a
person can post to (Hacker News, Reddit, forums, communities), each with its text written. The
skill gives the email's shape and two examples: why Ege is writing, what the post is about, why
the editor's readers would want it, the link, and "Please let me know if this is a good fit
for you and if you accept pitches like this".

After the client's note, `blog_share.py` sends what it can from Tin's own accounts, all on the
project an operator names (`TIN_LITE_OUTREACH_PROJECT_ID`), so no client connects anything. It
runs only for the client projects listed in `TIN_LITE_OUTREACH_CLIENT_PROJECTS`; any other
project's blog runs send nothing and post nothing to Tin's channel:

- each email from that project's Google Workspace connection, as `TIN_LITE_OUTREACH_SENDER`
  (an address that account may send as, for example `Ege Demir <egedemir@tin.computer>`),
  only when the page the agent cites (`found_on`) shows the address;
- one message in that project's Slack channel `TIN_LITE_OUTREACH_SLACK_CHANNEL_ID`: what was
  sent, and every draft that wasn't, with the X replies and the places only a person can post
  to. X replies stay drafts: since February 2026 X's API takes a reply only to a post that
  mentions or quotes the replying account, and a reply carrying a link is its priciest post.

Nothing goes out before the post is live: Tin merged it (`delivery: main`) and the `Post:`
address answers within 20 minutes. A post left in its pull request gets the Slack message with
every draft and nothing sent. Each email has a receipt before it is sent and is never sent
twice; one whose outcome is unknown says so and is left for a person to check. With the
settings unset, nothing is sent or posted and the pitches stay in the run's notes.
