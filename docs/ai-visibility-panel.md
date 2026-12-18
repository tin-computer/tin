# Writing a client's AI Visibility panel (`organic.ai_visibility_panel`)

`organic.ai_visibility_panel` writes the questions [AI Visibility](ai-visibility.md) asks. One
agent (Antigravity on Gemini 4 Neon, high effort, in an isolated sandbox for up to an hour) reads
who the client is and proposes a panel of exactly 25 questions:

- 20 **recommendation** questions: a buyer the client wants asks for a vendor of the client's
  kind, so the answer is a list the client can win or lose a place on. Two or three are branded
  ("{client} vs {rival}").
- 5 **citation** questions: the good answer is an explanation (what the category is, how to
  choose, what it costs), and the client wins by being the cited source. Their groups go in
  `config.out_of_score`, so they are shown but stay out of the recommendation score.

The brief is `codex_procedures/organic.ai_visibility_panel/PROMPT.md`. Its skill
(`skills/ai-visibility-panel/`) holds the panel format, an example from Tin's own panel and
`check_panel.py`, which checks a panel the way `organic.ai_visibility` parses it, plus the 20/5
split, rivals, pages and the out-of-score groups. A run may spend up to $20
(`PROCEDURE_KEY_MAXIMUMS`).

## Inputs

| Input | |
|---|---|
| `direction` | Optional. What the panel should cover or track: a new segment, a content push. |

`company.md` at the project root is a required prerequisite. The agent also reads
`strategy/ICP.md`, `context/`, `wiki/`, `meetings/`, `analytics/traffic-snapshot.json`,
`research/competitors.json` and the client's website when they exist.

## Revisions

When the project has a live `ai-visibility/panel.json`, the run is a revision. Tin reads the
project's latest three stored weeks (`ai_visibility_panel.results`) and puts how each question did
in the brief's run context as `ai_visibility_results`: web answers, how many recommended or named
the client, and the rivals recommended instead, matched across weeks by the question's text. The
agent keeps every question that still works, with its id and words, and changes at most five
unless the client's offer, ICPs or positioning changed.

## Output

- the account at `reports/ai-visibility-panel/<run>.md`: the client as the panel sees it, the 25
  questions with why each is there, what changed, what was dropped and open questions;
- `panel.json` in `<run>.assets/`.

Nothing in `ai-visibility/` changes. Tin's team reads the account and applies the panel to
`ai-visibility/panel.json`, for example with `prepare_file_upload`; the next
`organic.ai_visibility` run measures it.
