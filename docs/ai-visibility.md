# AI Visibility

The AI Visibility page shows how often AI answer engines name and recommend a project when people
ask the project's panel of buyer questions, one week at a time. It appears in a project's
navigation once the project has a stored week.

## What a week holds

A week's report lists the panel's questions in groups and sections, the answer engines, and every
answer each engine gave to each question (usually two a week). Each answer is judged as one of:

- `recommended`: it presents the project as an option for the asker;
- `mentioned`: it names the project, or cites a page on the project's site, without recommending it;
- `none`: neither;
- `no_answer`: the engine gave no answer (for example, Google showed no AI Overview).

An answer also keeps the quote that names the project, the engine's search queries when the
engine reports them, the sources it cited, the pages it read without citing (some engines cite
nothing inline), and the brands it recommended instead.

Engines are of two kinds, scored apart:

- `web`: what people see today, meaning AI apps as a logged-out user gets them, and models asked
  through their APIs with web search on;
- `memory`: models with web search off, which shows what they learned in training.

A question with `in_score: false` stays in the table but out of every score, such as a question
that names the project or one that only checks citations.

## The page

- **Score:** a sentence that says the week (how many answers recommended the project and how
  many named or cited it, how many questions brought it up, who was recommended instead most),
  then four tiles: the share of the kind's answers that recommended the project, the share that
  mentioned or cited it (recommendations included), how many questions named it at least once,
  and the brand recommended most often instead. Each share shows its change from the week before.
  The Recommended tile turns moss when its share rose by 3 points or more on the week before and
  crimson when it fell as far; a smaller move, which a few hundred answers a week can't tell from
  noise, or a first week leaves it plain.
- **Week by week:** once there are two weeks, both shares for every week. Selecting a week opens
  it, as do the arrows by the week's dates.
- **Table:** questions down the left in their sections and groups, an engine in each column, and
  each question's three brands most often recommended instead. A cell shows the best of its
  answers as a chip: a tick on moss where an engine recommended the project, a dot on sand where
  it only named or cited it, a faint cross where it did neither, and a dash for no answer, with a
  `1/2` tag when only one of two answers reached it. Selecting a cell opens that engine's answers
  under the row.

## Measuring a week

The panel itself is written by [`organic.ai_visibility_panel`](ai-visibility-panel.md).


`organic.ai_visibility` (`src/tin_lite/ai_visibility_run.py`) measures a week and stores it. It
reads the panel from the project's Files at `ai-visibility/panel.json`: the brand and its domain,
the market (US, GB, CA or AU), a description the judge reads, other domains that count as the
project, section titles, the groups kept out of the score, and up to 40 questions. Planning fields
in the file (type, weight, notes) are ignored. A missing or unusable panel fails the run with what
to fix.

A run pins the panel at the project's head and asks every question twice on nine engines, all
`web`:

- the ChatGPT and Gemini apps, Google AI Mode, AI Overviews and Perplexity, through DataForSEO's
  AI answers (`ai_answers.py`, with `detail` on to keep whole answers, their sources with titles,
  the pages read and the engine's queries);
- GPT-6.1 Sol, Claude Opus 5.5, Gemini 4 Carbon and Kimi K3.1 Pro (through OpenRouter), each with
  its provider's web search and the panel's country as the searcher's location. Opus searches
  with Anthropic's basic web search (`web_search_20250305`), as Claude Code does, so its answers
  cite their sources; weeks measured with `panel.py` used the dynamic-filtering search, whose
  answers cite nothing, and only list the pages Opus's searches returned.

A worker makes at most five model calls at once, shared with rating people. Each answer is bought
once under its own receipt; an answer that failed or never came back stays failed and is left off
the week (the cell shows fewer answers), and an engine whose provider has no key that day answers
nothing. Then one Gemini 4 Neon call per question reads all of that question's answers and returns,
for each, whether it names or cites the project, whether it recommends it, the passage that names
it and the brands recommended instead. Answers the call leaves out or returns unusably are asked
once more; what is still uncovered is matched by the project's name and domains, which can show it
as mentioned, never as recommended.

The week is stored like an imported one (below), and a short summary with the score, the change
from the week before and each engine's answered, no-answer and failed counts goes to
`ai-visibility/runs/<week>.md` in Files. A week too large for the store has its read pages and
then its longest answers trimmed rather than being refused.

On a weekly schedule (Mondays by default) a run measures only when the latest stored week is at
least `every_weeks` weeks old (1 to 6, two by default). Between those it writes a short
`ai-visibility/runs/<day>-skipped.md` note and buys nothing. A run started by hand always
measures. Tin pays for these runs (`tin-funded-ai-visibility-v1`), so only members of the Tin
team project (`TIN_LITE_WORK_TEAM_PROJECT_ID`) can start one or have their saved schedule start
one. It is agent only and stays out of the public catalog.

## Storing a week

Weeks can also be produced outside Tin and imported by an operator:

```bash
uv run tin-lite import-ai-visibility --project-id <project uuid> --file week.json
```

The command validates the report (version 1, see `src/tin_lite/ai_visibility.py`) and stores it in
`ai_visibility_weeks`, keyed by project and the week's Monday. Importing or measuring the same
week again replaces it. The page and its API read only that table:

- `GET /api/projects/{id}/ai-visibility?week=YYYY-MM-DD` returns one week (any day in it, the latest
  when left out), with its score and every stored week's totals;
- `GET /api/projects/{id}/ai-visibility/answers?week=…&question=…&engine=…` returns one cell's
  answers.

Both require project membership.
