---
name: update-check
description: The script that checks the weekly update's JSON for its shape, lengths, bold facts, links, dashes, Tin's internals, mentions of calls and AI-slop wording.
---

# Update check

Run it on your finished document, fix what it reports, and run it once more. Don't open
`slop.py` or `slop_terms.json`: they are the script's data and helpers.

```
python3 /home/user/.agents/skills/update-check/check_update.py \
  --document <your output file> --client "<client_name>" --week <week_start> \
  --people /home/user/repos/_tin/weekly-update/people.json \
  --links /home/user/repos/_tin/weekly-update/links.json
```

It reads the last ```json block in the document, people.json's `top_leads` to check `leads`
against and links.json to check `links` against.

## What it reports

- **Fix**: a broken rule. The header, the counts (five to ten work lines; at most two
  lowlights, and two only with six or more highlights), bold in a lowlight or a work line, a
  highlight's `bold` that isn't in its sentence, a bold change below the floor ("up from 18"),
  a percentage on an earlier value below 20, a line that is too long, a sentence over 25
  words, a link to something that isn't in `links.json`, on words that aren't in its line, partly
  in the bold words or past two in a line, a lead that isn't in `top_leads` or lacks its `who` or `did`, an em or en dash,
  Markdown or a link, "warm leads", a rate without its counts, a change against an average,
  "queued", a call or meeting mentioned, Tin's workings mentioned, or a
  hard entry of the slop list. Fix each one.
- **Check**: worth a look and fine when the sense is literal: fewer than five highlights (fine
  when the week holds no more), a percentage to compare with its floor, an unfinished word
  ("scheduled", "in review", and in a highlight or lowlight also "drafted" or "planned"),
  something said to wait for the client's review or approval (fine only when `slack.md` shows
  the team asked them in the week), no link in the whole update while `links.json` has
  something to link to, a link on more than eight words, a sign-off, a lead with no words (Tin writes its own).

The script never blocks the run. Say in your notes what it found on its first and last run,
and anything you left on purpose and why.
