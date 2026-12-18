---
name: ai-visibility-panel
description: Write a client's AI Visibility panel (25 questions, 20 recommend and 5 cite) in the format organic.ai_visibility measures, check it with check_panel.py, and write the account the team reviews.
---

# Writing an AI Visibility panel

Reference for the job in your brief. `example-panel.json` beside this file is part of Tin's own
panel: copy its shape, not its questions. `check_panel.py` checks a panel the way the measuring
run reads it, plus the panel's rules.

## 1. How the panel is measured

`organic.ai_visibility` reads `ai-visibility/panel.json` from the project's files. It asks every
question twice on nine answer engines with web search, as a logged-out person in the panel's
market. A judge reads each answer with `config.description` and says whether it recommends the
client, only names or cites it, or neither, and whom it recommends instead. The score is the
share of answers that recommend the client, over every question whose group is not in
`config.out_of_score`.

So:

- The question's text is all an engine sees. Put the asker's situation in it.
- The description is all the judge knows about the client. Make it unmistakable.
- A cite question's group goes in `out_of_score`: its answers are shown, with the client's pages
  among the cited sources, but they don't pull the recommendation score down.

## 2. panel.json

```json
{
  "version": "<client>-v<N>-<YYYY-MM-DD>",
  "brand": {"name": "<the client's name>", "domain": "<its main domain>"},
  "config": {
    "market": "US",
    "description": "...",
    "domains": ["..."],
    "recommend_note": "...",
    "sections": {"<icp key>": "<the buyer, in a few words>"},
    "out_of_score": {"<cite group>": "Citation question: ..."}
  },
  "prompts": [ ... 25 questions ... ]
}
```

- `version`: `<client>-v<N>-<today>`, one more than the live panel's N, or 1.
- `brand.name`: the name the client goes by. `brand.domain`: its main domain.
- `config.market`: `US`, `GB`, `CA` or `AU`, where most of the buyers are.
- `config.description`: two to five sentences the judge reads. What the client sells and to whom;
  every name and domain it appears under; similarly named companies or words that are not it.
- `config.domains`: every domain that counts as the client, at most 10.
- `config.recommend_note`: optional, when the client has more than one offer and any counts
  ("Recommending X as an agency, its software or both all count.").
- `config.sections`: one title per ICP key the questions use.
- `config.out_of_score`: every cite group and nothing else, each with a short reason.

Each question:

| Field | |
|---|---|
| `id` | `R01`–`R20` for recommendation questions, `C01`–`C05` for citation questions. A question kept from the live panel keeps its id, whatever its form. Never reuse a retired id. |
| `group`, `group_title` | The intent the question tests ("Shortlist: a research service that leaves outreach to us"). One to three questions a group. A group holds one measure. Keys are letters, digits, `_`, `.` or `-`. |
| `icp` | The ICP the asker is, as a key in `config.sections`. |
| `measure` | `recommend` or `cite`. |
| `type` | The question's kind, for the report: T1 problem, T2 job, T3 category "best X", T4 constraint shortlist, T5 alternatives to a rival, T6 head-to-head or branded comparison, T7 "what is", T8 how-to or use case. |
| `text` | The question, at most 500 characters. |
| `rivals` | Recommendation questions: three or more companies that could be recommended instead. For a branded "vs" question, the rival it names first. |
| `page` | Citation questions: the URL of the client's page that should be cited, live or planned. |
| `source` | Where the question came from: a company.md section, a Search Console query, a call, the site, a rival's page, a live panel id. |
| `note` | Anything the team should know ("page planned", "terse", "branded"). |

Run `python3 /home/user/.agents/skills/ai-visibility-panel/check_panel.py <panel.json>` and fix
every `fix:` line. A `check:` line is fine when you meant it.

## 3. Wording

- The buyer's voice, not the client's: "We're a 60-person London fintech hiring our first data
  engineer…", not "AI-powered talent intelligence".
- Most questions 16–30 words; four to six terse queries the way people type them (lowercase, no
  question mark); few in between.
- One to three real constraints the client verifiably meets: stack, size, region, deployment,
  compliance, service model. Not so many that only the client fits.
- No product names, coined terms, years or words company.md bans. Only branded questions name the
  client.
- Branded questions: "{client} vs {rival} for {situation}" against the rivals buyers compare it
  with most (rival-named searches, rivals recommended instead in stored weeks, the client's own
  comparison pages), "{client} alternatives", "what is {client}". Never against a platform
  company.md says the client is not an alternative to.

## 4. Reading `ai_visibility_results`

Your run context holds the live panel's stored weeks: per question, its id and text, and for each
week the web answers, how many recommended the client and how many named it, plus who was
recommended instead most often. Read it this way:

- Named in no answer and nobody recommended instead, week after week: the answers aren't vendor
  lists. Not a recommendation question.
- Rivals recommended, the client not: a contested question the client is losing. Keep it; that's
  what content work is for.
- Recommended in most answers, with rivals beside it: keep it.
- Movement of a few answers between weeks is noise. Two answers per engine agree about 93% of the
  time.

## 5. The account

Write it at the output path in your brief, and `panel.json` in its assets folder. Link the panel
from the document as `[panel.json](./<run>.assets/panel.json)`: Tin keeps only the files the
document links.

```markdown
# AI Visibility panel: <client>, v<N>

<Two or three sentences: what this panel measures, for which buyers, and on a revision what
changed and why.>

[panel.json](./<run>.assets/panel.json)

## The client, as the panel sees it
<The card: what it sells, the buyers and which pays, what it verifiably does, the rivals.>

## The 25 questions
| Id | Measure | Buyer | Kind | Question | Rivals or page | Why it's here |

## What changed
<On a revision: each question added, retired or kept despite failing, with the reason. On a
first panel: "First panel.">

## Considered and dropped
| Question | Why not |

## For the team
<Open questions: a segment you weren't sure about, a citation page that doesn't exist yet, a
rival company.md doesn't name, anything in company.md that looked out of date.>
```

Plain language, no internal tool or data-source names: the team may forward it to the client.
