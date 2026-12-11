---
name: update-check
description: The script that checks the weekly update's JSON for its shape, lengths, bold facts, dashes, Tin's internals, mentions of calls and AI-slop wording.
---

# Update check

Run it on your finished document, fix what it reports, and run it once more. Don't open
`slop.py` or `slop_terms.json`: they are the script's data and helpers.

```
python3 /home/user/.agents/skills/update-check/check_update.py \
  --document <your output file> --client "<client_name>" --week <week_start>
```

It reads the last ```json block in the document.

## What it reports

- **Fix**: a broken rule. The header, the counts (five to seven highlights, one or two
  lowlights, five to ten work lines), a `bold` that isn't in its sentence, a line that is too
  long, an em or en dash, Markdown or a link, a call or meeting mentioned, Tin's workings
  mentioned, or a hard entry of the slop list. Fix each one.
- **Check**: worth a look and fine when the sense is literal, such as a percentage on a small
  base.

The script never blocks the run. Say in your notes what it found on its first and last run,
and anything you left on purpose and why.
