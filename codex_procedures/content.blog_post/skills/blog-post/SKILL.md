---
name: blog-post
description: Where the day's news, the client's rules, the website repository, the browser, X search and the finishing fields are in this sandbox when writing the client's blog post.
---

# Blog post: where things are

This file says where things are and how to reach them. How you research and write is yours.

## The day's news

The news is in the project's files, written each morning by Tin's market analyst:

- `intel/reports/<day>/report.md`: the client's market for that day, in detail: what happened,
  who said it, how much attention it got, with links to every source. Read today's in full. If
  today's is not there yet, read the newest one, and say so in your notes.
- `intel/reports/<day>/brief.md`: the short version the client's team reads.
- `intel/reports/<day>/sources.json`: which sources were read that day and which failed.
- `intel/world/<day>/STORIES.md`, where it exists: the day's general technology and AI stories.
- The two or three days before, for a story that is still developing.

List `intel/reports/` to see which days exist. The report was written for the client's team, so
it may suggest content ideas; treat them as one input, and choose the subject yourself.

If the folder is missing or empty, the project has no newsfeed yet. Find the day's news
yourself: the Hacker News front page, X, and a web search of the client's market.

## The client's rules

All in the project's files:

- `company.md` (some projects keep it as `context/company.md`). Section 7 holds the hard rules.
- `blog.md`, next to it. If it is missing, take the conventions from the newest posts in the
  repository and say in your notes that the project has no `blog.md`.
- The writing style: `.agents/skills/writing-style/SKILL.md`, and a named author's file such as
  `.agents/skills/writing-style-<name>/SKILL.md` when `blog.md` names that author in the byline.
- `brand/BRAND.md` and `DESIGN.md`, where they exist.

## The website repository

It is checked out as your working directory. Edit files in place and leave them uncommitted;
Tin opens the pull request from what you changed. Images and other binary files are fine.
Installing the site's dependencies and running it there is fine too: when you finish, Tin
removes whatever the repository's `.gitignore` ignores (`node_modules`, build output) before it
reads your changes. Don't leave symbolic links or anything else outside the post in the
checkout.

## The web, Hacker News, the Wayback Machine

You can reach any public site. Some things that work well:

- Hacker News: `https://hn.algolia.com/api/v1/search?query=...&tags=story` to find threads with
  their points and comment counts, and `https://hn.algolia.com/api/v1/items/<id>` for a whole
  thread with every comment.
- The Wayback Machine, to date a change to a page:
  `https://web.archive.org/cdx/search/cdx?url=<url>&output=json&from=<yyyymmdd>` lists the
  snapshots, and `https://web.archive.org/web/<timestamp>/<url>` is the page as it was then.
- Many documentation sites serve a plain-text version of a page; try adding `.md` or `.md.txt`.
- `curl` and `git` go through the sandbox's proxy on their own. Node's built-in `fetch` does
  not, so fetch pages with `curl` or Python, not from a Node script.
- `npm` needs the proxy named: `npm ci --https-proxy="$HTTPS_PROXY" --proxy="$HTTPS_PROXY"`.
  Installing a site's dependencies takes several minutes, so start it in the background as
  soon as you have read `blog.md`, and carry on with the research while it runs.

## Reddit

reddit.com refuses this sandbox: it answers 403, "blocked by network security", to every
data-center address. That is Reddit's block, not a rule of this run, so don't leave Reddit
out of the research or the places to share. Read it through Arctic Shift, a public archive
of Reddit that keeps up with new posts, at `https://arctic-shift.photon-reddit.com/api`:

- Threads on a subject: a web search for `site:reddit.com <subject>` finds them across
  Reddit. Within one subreddit, search the last two weeks:
  `/posts/search?subreddit=<name>&query=<words>&after=<yyyy-mm-dd>&limit=25&fields=id,title,created_utc,num_comments`.
  Always give a subreddit and `after`, and use `query=`; a `title=` search times out.
- Comments that mention it: `/comments/search?subreddit=<name>&body=<words>&after=<yyyy-mm-dd>&limit=25`.
- One thread: `/posts/ids?ids=<post id>&fields=id,title,subreddit,created_utc,num_comments,score`
  for the post, and `/comments/tree?link_id=t3_<post id>&limit=50` for its comments (long;
  save it to a file). The post id is the part after `/comments/` in a Reddit address.
- A subreddit's rules, for what it allows on self-promotion and links:
  `/subreddits/rules?subreddits=<name>`.

It often answers "Timeout. Maybe slow down a bit" to a new search. Send the same request
again after a few seconds, one request at a time; the second try usually answers. In the
list of places, link the thread on reddit.com (`https://www.reddit.com/r/<name>/comments/<post id>/`).
A thread you read through Arctic Shift counts as opened.

## X

If the `tin-run` tools include `search_x`, use it to read what people in the client's market
are saying: `search_x(query, max_results)` takes X search syntax and returns public posts from
about the last seven days with their authors and engagement counts. If the tool is not there,
this run has no X search; use the web.

## The browser

Chromium and Playwright are installed. Use them from a Node script:

```js
// save as /home/tin-work/scratch/shot.mjs and run:  node /home/tin-work/scratch/shot.mjs
process.env.PLAYWRIGHT_BROWSERS_PATH = "/opt/tin-lite/diagram/browsers";
const { chromium } = await import("/opt/tin-lite/diagram/node_modules/playwright/index.mjs");
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
await page.goto("http://localhost:3000/blog/<slug>", { waitUntil: "load" });
console.log(await page.evaluate(() => document.documentElement.scrollWidth));
await page.screenshot({ path: "/home/tin-work/scratch/phone-top.png" });
await browser.close();
```

Open the PNG files you save and look at them. A full-page screenshot of a long post is too
tall to read; take one screenshot per screen, or scroll to a section and take that.

To see a header image as the page shows it, load a small HTML file that draws it the same way
the site does (for a one-colour mask: a block with the ink colour as background and the SVG as
its mask) and screenshot that at the sizes you want.

When the page is finished, save two screenshots for the client's team in
`/home/tin-work/scratch/screenshots/` as PNG files, both at desktop width (1440 px), one
screen each, not a full page:

1. `1-header.png`: the top of the page, with the title and the header image.
2. A second one of the part most worth seeing, such as the main chart, a key table or the
   summary, named for what it shows (`2-main-chart.png`).

Tin posts them, in name order, with its note about the post. Your phone-width screenshots are
for your own checking; don't save them here.

The dev server and the browser share the sandbox's memory. Start the dev server in the
background, wait until the page answers, and stop it when you have finished looking.

## Where to share

Before you finish, find the three places where the people this post is for would most welcome
it, and open each one in this run to check it is real, current and allows a link. Mix the kinds that
fit this post; you need not use every kind:
- a live thread from the last two weeks, on Reddit or another forum, asking about the post's
  subject, where a reply carrying the post answers the question;
- a subreddit or community where posts like this one are shared, after reading its rules on
  self-promotion;
- Hacker News, only when the post matters to technical readers there: a primary-source
  finding, or a change engineers have to act on;
- a newsletter whose editor includes posts like this one, with its submission page or the
  editor's contact page;
- a recent X post to quote, by someone the post's readers follow;
- a Slack, Discord or LinkedIn community, or a forum, where the readers meet.

Follow `company.md`: where it says a community bans promotion or asks for disclosure, say so on
that place's line. Never invent a link; a place you could not open does not go on the list.

## Finishing

Your final reply has four fields:

- `title`: the pull request's title, which is the post's title.
- `body`: the pull request's description. Open it with a line of its own giving the post's
  address on the live site once it is merged: `Post: https://example.com/blog/the-post-slug`.
  Work it out from the repository's routes and the site's domain, and leave the line out when
  you can't tell; Tin asks Google to index the post from it. Then a short summary of the post
  and what a reviewer should look at first. The repository may be public, so nothing private
  goes here.
- `summary`: the post's introduction paragraph, word for word. Tin shows it under the title
  when it tells the client's team the post is drafted.
- `message`: your notes on the run, which Tin keeps with the run's receipt in the project's
  files. Open with one short paragraph, at most three plain sentences and about 50 words, on why you chose this
  subject over the day's other stories: Tin shows that paragraph to the client's team with
  the title. Then a section headed `## Where to share` with exactly three bullet points, one
  per place: the place as a Markdown link (`[r/devops thread on X](https://...)`), then a
  colon and what to post there in a few words (a reply that answers the question, a quote
  with the finding, a pitch to the editor). Tin shows these three lines to the team too. Then
  what you found that the coverage got wrong or left out; your sources; anything you are
  unsure of; and which checks you ran and what they showed.
