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
2. It picks the subject and angle. Every run ends with a post.
3. It writes down what the post has to establish and hands the research to subagents: the
   primary source, every practical option, what people said, when things changed.
   reddit.com refuses the sandbox, so the agent reads Reddit through Arctic Shift, as
   [daily intelligence](daily-intelligence.md) does.
4. It writes the post in the site's own code, the way the newest posts are built, and draws
   the header where the client's posts have one. The title as the page renders it, brand
   suffix included, keeps to 60 characters and the description to 120–155, so Google shows
   both whole; this holds for every client, whatever `blog.md` says.
5. It runs the site locally, opens the post in the sandbox's browser at 390 px and desktop
   width, looks at screenshots, fixes what it sees, and runs the repository's own checks.
6. Tin opens the pull request and writes the receipt to `reports/blog/<run_id>.md`, with the
   agent's notes on the run (subject and why, sources, what it is unsure of, checks it ran).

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
the site locally, header art, and corrections people have made to earlier posts. The workflow
works without it and then follows the newest posts in the repository. Facts and banned words
stay in `company.md`; voice stays in the writing-style files.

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
- never on a conflict, a draft, a required review or checks Tin can't read.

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
introduction in italics, why the agent chose the subject, three places to share the post, two
desktop screenshots (the top of the page and the one part most worth seeing; phone shots are
left out), and buttons to the pull request and the preview.

The three places come from the `## Where to share` section of the agent's notes
(`blog_announce.share_places`): a live thread asking about the subject, a community where
posts like it are shared, Hacker News when technical readers would care, a newsletter, an X
post to quote or a forum, each opened in the run. Each line keeps its first https link as a
Slack link, labelled with its own address so the agent's words can't disguise where it
goes; the rest is shown as written. A run whose notes have no such section posts the
note without it.
