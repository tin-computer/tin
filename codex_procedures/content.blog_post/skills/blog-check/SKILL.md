---
name: blog-check
description: The script that checks the finished post and the run's other outputs (LinkedIn draft, image headline, survey, Slack summary) for length, shape, calls to action, AI-slop wording and whether the post sounds like someone explaining.
---

# Blog check

Run it on the final text, fix what it reports, and run it once more. Don't open
`slop_terms.json`: it is the script's data, a long list you never need to read.

## What to give it

1. `/home/tin-work/scratch/post.md`: the post's words as a reader sees them, in Markdown.
   Headings as `#` lines, paragraphs, lists, the FAQ under its heading and the sources under a
   `## Sources` heading. Put quotes from sources in double quotes, and code, commands, user
   agents and settings in backticks: the check skips those, since they are someone else's
   words or literal strings. Leave tables out.
2. `/home/tin-work/scratch/outputs.json`:

   ```json
   {
     "title": "the post's title",
     "description": "its search description",
     "intro": "the introduction",
     "survey": {"questions": [{"id": "...", "text": "...", "standing": true,
                               "options": [{"id": "...", "label": "..."}]}]},
     "linkedin": {"text": "...", "image_headline": "...", "image_highlight": "..."},
     "slack_summary": "the same text as your summary field"
   }
   ```

   Copy the survey from the page as it is, with `standing` and `segment` where the site's
   format has them. Use `null` for an output this run doesn't have: no LinkedIn draft when the
   LinkedIn test failed, no survey on a site without one.

Then:

```
python3 /home/user/.agents/skills/blog-check/check.py \
  --post /home/tin-work/scratch/post.md --outputs /home/tin-work/scratch/outputs.json
```

## What it reports

- **Fix**: a rule an output breaks (lengths, three questions with three options, a call to
  action, a description outside 120 to 155 characters, an introduction sentence over 25 words) or a hard entry of the slop list. Fix
  each one in the page and the outputs, then update `post.md` and `outputs.json` to match.
- **Voice**: the post's measures that fall outside the range most well-read technical posts fall
  in (figures, names, everyday words, connecting words, people, headings, lists), and the
  paragraphs that read most like notes. Rewrite those passages. A measure is a symptom: a post
  can pass them all and still be dull, and one slightly outside a range on purpose is fine.
- **Check**: an introduction over 110 words, and numbers that could be rounded in the title, introduction, LinkedIn hook, image
  headline and Slack summary. Round them unless the exact figure is the point (a standard's
  number, a date, a version). `--all` also shows the slop list's softer entries; you don't
  need it.

Keep a flagged phrase only when it is the exact string readers search for and the post
targets it (for example "all-in-one data platform" on a post about that search), and say so
in your notes under "Checks". Everything else gets rewritten.

The script never blocks the run. Report in your notes what it found on its first and last
run, and what you left on purpose.
