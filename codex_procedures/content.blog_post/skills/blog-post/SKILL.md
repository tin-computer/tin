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
- `reports/blog/<run id>.md`: earlier runs' notes, each with the run's "## Next subjects" when
  it listed any. Search them for that heading rather than reading them all.

Plan and rewrite with `$ste-writing`.

## The website repository

It is checked out at `/home/user/project`; your shell starts in `/home/tin-work/scratch`, so
`cd` there first. Edit files in place and leave them uncommitted;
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

When the page is finished, save one screenshot for the client's team as
`/home/tin-work/scratch/screenshots/1-header.png`: the top of the page at desktop width
(1440 px), one screen, with the title and the header image. Dismiss any cookie or consent
banner first, and hide the dev server's badge (`nextjs-portal { display: none }` on a Next.js
site). Tin posts it with its note about the post. Your other screenshots are for your
own checking; don't save them in that folder.

The sandbox has 4 GB of memory and no swap, and the dev server, the browser, the type check
and you share it. Run one heavy process at a time: stop the dev server before
`npx tsc --noEmit` or a build, and close each browser before you open the next. Start the
dev server in the background with its output in a file, for example
`(npx next dev -p 3000 > /home/tin-work/scratch/dev.log 2>&1 &)`, wait until the page
answers, and stop it (`pkill -f "next dev"`) when you have finished looking. Never run it as
a command you wait on: it never ends, so it blocks you, and Tin stops any command still
running after 10 minutes, which can end the run.

## The LinkedIn image

When the LinkedIn draft stands, render its image with the script next to this file. Write
`/home/tin-work/scratch/card.json` with the image headline and highlight, the colours, font and
logo from the "Social image" section of `blog.md`, and the middle: the post's header as `art`
(with `art_recolor` for a one-colour header), or, when the finding reads better as a short
table, up to five `rows`. The script's top comment shows every field. Without a "Social image"
section, take the colours and logo from the site and say so in your notes. Run it from the
repository:

```
python3 /home/user/.agents/skills/blog-post/card.py --spec /home/tin-work/scratch/card.json
```

It saves `/home/tin-work/scratch/screenshots/linkedin-card.png`, which Tin shows with the
draft. Open it and look: the headline must read at a glance and the middle must not crowd it.

## Where to share

Before you finish, find the three places where the people this post is for would most welcome
it, and open each one in this run to check it is real, current and allows a link. Mix the kinds
that fit this post; you need not use every kind:
- a newsletter or publication whose editor features posts like this one, with the editor's
  email address as their own page shows it;
- a recent X post on the subject, by someone the post's readers follow, to reply to;
- a live thread from the last two weeks, on Reddit, Hacker News or a forum, asking about the
  post's subject, where a reply carrying the post answers the question;
- a subreddit or community where posts like this one are shared, after reading its rules on
  self-promotion;
- a Slack, Discord or LinkedIn community where the readers meet.

Once the post is live, Tin sends the emails from Ege Demir's address. The X replies and
everything else go to Tin's team to post by hand. Never
invent an address or a link: Tin emails an address only when the page you name shows it, and a
place you could not open does not go on the list. Follow `company.md`: where it says a
community bans promotion or asks for disclosure, write the text to fit.

### The email

Write it as Ege Demir. He works with the client; for Tin's own posts, he works at Tin. Editors
get a hundred of these a day, so it is dead simple: why you're writing, what the post is about,
why their readers would want it. Nothing from inside the post, no numbers, no offers.

- Subject: `Post for <their newsletter or site>: <topic in a few words>`.
- Body: "Hi,", then three short sentences:
  1. "I'd like to suggest a post for <their newsletter or site>."
  2. What it's about: "<Client>, who I work with, wrote about <topic>." For Tin's own posts:
     "We wrote about <topic>."
  3. Why their readers would want it.
- Then the post's address, then "Please let me know if this is a good fit for you and if you
  accept pitches like this," and "Ege Demir" on its own line.

For Tin's own post:

```
Subject: Post for Frontend Focus: tracking pixels and California's privacy rules

Hi,

I'd like to suggest a post for Frontend Focus. We wrote about which tracking pixels respect the browser privacy setting California now enforces. It could help your readers who look after tracking on their sites.

https://tin.computer/blog/sec-gpc-b2b-tracking-pixels

Please let me know if this is a good fit for you and if you accept pitches like this,
Ege Demir
```

For a client's post:

```
Subject: Story for Risky Business News: malware MCP servers still online

Hi,

I'd like to suggest a story for Risky Business News. ZeroTB, who I work with, wrote about the MIOU malware MCP servers that are still online after GitHub's takedown. It's relevant for your readers who use AI coding tools.

https://www.zerotb.ai/blogs/miou-malicious-mcp-servers-pre-approval-execution/

Please let me know if this is a good fit for you and if you accept pitches like this,
Ege Demir
```

### Replies and posts

The X replies, thread replies and community posts are as simple as the email. Make one point,
the one the people in that place most need, in plain words a reader gets on first pass. Then
send them to the post for the rest. Two short sentences before the address, about 40 words
at most.

The post holds the detail, so the reply doesn't: no second point, no run of facts, figures,
dates, version numbers or product names, no jargon the place didn't use first. If you want
to add something, it belongs in the post.

- An X reply: Tin's team posts it from Tin's X account as a reply to the post you name. For
  a client's post, say whose it is ("ZeroTB wrote it up: <address>").
- A reply in a Reddit, Hacker News or forum thread: answer the thread's question with the one
  point, then the address. Add a disclosure line where the place or `company.md` asks for one.
- A post for a community or Hacker News: a plain title and, if the place wants text, one or
  two sentences on what the post shows.

For Tin's own post, a reply in a thread asking whether a consent banner covers California:

```
Not on its own: California now enforces the browser's opt-out signal, and several big ad pixels still ignore it. We tested which ones respect it: https://tin.computer/blog/sec-gpc-b2b-tracking-pixels
```

## Finishing

Your final reply has four fields:

- `title`: the pull request's title, which is the post's title.
- `body`: the pull request's description. Open it with a line of its own giving the post's
  address on the live site once it is merged: `Post: https://example.com/blog/the-post-slug`.
  Work it out from the repository's routes and the site's domain, and leave the line out when
  you can't tell; Tin asks Google to index the post from it. Then a short summary of the post
  and what a reviewer should look at first. The repository may be public, so nothing private
  goes here.
- `summary`: two sentences, at most 40 words, that Tin shows under the title when it tells the
  client's team about the post. Plain enough for a teammate outside the field on one read. The
  first sentence says when it happened or when it starts; then say what is at stake, with
  rounded numbers. No label such as "Why today".
- `message`: your notes on the run, which Tin keeps with the run's receipt in the project's
  files. Open with one short paragraph, at most three plain sentences, on why you chose this
  subject over the day's other stories. Then these sections, each only when the run has it:
  `## Plan`, `## Outline`, `## Survey test`, `## LinkedIn test`, `## LinkedIn draft` (the
  draft as it should be posted, then `image_headline:` and `image_highlight:` lines),
  `## Next subjects`, and `## Where to share` holding one code block fenced as `json share`,
  with each place in it:

  ```json share
  {
    "emails": [{"to": "editor@example.com", "found_on": "https://example.com/contact",
                "subject": "Post for ...", "body": "Hi,\n\n..."}],
    "x": [{"post": "https://x.com/someone/status/123", "text": "..."}],
    "manual": [{"where": "https://news.ycombinator.com/item?id=123", "text": "...",
                "founder": true}]
  }
  ```

  `found_on` is the page that shows the email address, `post` is the X post to reply to, and a
  list with nothing in it stays empty. Mark a manual place `"founder": true` when it should come
  from the client's founder's own account, such as a Hacker News submission or a community that
  wants the author; Tin's team posts the rest. Then what you found that the coverage got wrong or left
  out; your sources; anything you are unsure of; and which checks you ran and what they
  showed.
