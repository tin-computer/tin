# Agent Recs

Agent Recs is a project tab that shows where coding agents (Claude Code and Codex) recommend a
project when its buyers ask them for help: the demand behind those questions, the groups still
open, what each change to the web would add, and the pages to win a mention on. The Tin team
writes the research. The page reads it from the project's own files, so changing the data takes
a commit to those files, with no pull request or deploy.

The nav item shows for project members once `agent-recs/recs.json` is in the project's files.
Addresses are `/agent-recs` (the first page) and `/agent-recs/<page id>`.

## Files

Everything lives under `agent-recs/` in the project's files:

| File | Holds |
| --- | --- |
| `agent-recs/recs.json` | The manifest: the pages to show, their dots, the agents and the page's words. |
| `agent-recs/data.json` | The numbers every page but Process setup reads. |
| `agent-recs/mentions-to-win/*.json` | Mentions to win's rows, one agent per file, any number of files. |

`GET /api/projects/{id}/agent-recs` lists the JSON files under `agent-recs/`, returns the parsed
manifest and the revision to read the other files at. The page then reads `data.json` and the
mentions files through the ordinary raw file route. A project's listing is cached for 10 seconds,
so a commit shows on the next load after that.

A manifest that can't be read doesn't break the tab: it says what's wrong (for example
`agent-recs/recs.json isn't valid JSON (line 4, column 9).`). A page whose numbers are missing
from `data.json` names the key it reads.

### recs.json

```json
{
  "version": 1,
  "title": "Quickads agent recs",
  "brand": "Quickads",
  "agents": [{"key": "claude", "name": "Claude Code"}, {"key": "codex", "name": "Codex"}],
  "pages": [
    {"id": "mcp-test", "name": "MCP test", "state": "done", "tip": "Shown when hovering the dot"},
    {"id": "search-demand", "name": "Search demand", "state": "doing"}
  ],
  "copy": {"heads": {}, "ht": {}, "runs": []}
}
```

- `pages` is the menu, in order. Each needs an `id` and a `name`; only the ids below render.
  Leave a page out to hide it.
- `state` sets the menu's dot, the same colours as Work: `done` green, `doing` yellow, `waiting`
  red, `todo` or no state none. The dots are written here, not computed.
- `agents` is the toggle above each per-agent table; its `key` is the field each row is read from.
- `brand` replaces the product's name in tooltips.
- `copy` holds the page's words:
  - `heads`: section headings by key, and `latest_when`, the date of the latest control runs
    shown in Interventions' Against control tooltip;
  - `ht`: column tooltips by column heading;
  - `stat_label`, `supports`, `against`: Search demand's headline label and its two lists;
  - `ease_lede`: the sentence above Open groups' histogram;
  - `squares`, `arms`, `areas`: Simulated interventions' legend, intervention arms and area names;
  - `runs`: Process setup's rows, `[name, state, tip]`.

### Pages and the data.json keys they read

| Page id | Reads |
| --- | --- |
| `mcp-test` | `MCPV2`: `lead`, `numbers` (`value`, `label`) and `steps` (`step`, `result` pass/partial/fail, `tried`, `saw`, `cost`, `fix`, `sample`, `sample_title`). |
| `search-demand` | `G`: one row per question group (`head`, `google`, `ai`, `agent_volume`, per-agent search rates). |
| `open-groups` | `G`: per-agent ease of entry for the histogram. |
| `volume-and-ease` | `G`: agent volume against ease of entry, per agent. |
| `simulated-interventions` | `G`, `TOTAL_AV`, `SIM`, `SHOW`, `PENDING` and `IVT`: the squares, the lift by group and change, and the installed-MCP table. |
| `interventions` | `IVT`, `TOTAL_AV`: one row per intervention with `name`, `area`, `groups`, `effort`, `who` and a result per agent key (`m`, `r`, `lo`, `hi`, `rlo`, `rhi`, `n`, `k`, `groups`), plus `latest` per agent for the control comparison. |
| `mentions-to-win` | `MW.src` (source notes) from `data.json` and the rows in `mentions-to-win/`. |
| `process-setup` | Nothing from `data.json`: `copy.runs` in `recs.json`. |

The shapes are the ones the Quickads research writes; `scripts/agent_recs_files.py` produces
them from an agent recs artifact page, and the renderers in `src/tin_lite/static/agent-recs.js`
are the reference for every field.

### mentions-to-win/

```json
{"agent": "claude", "rows": [{"site": "g2.com", "title": "Our own profile", "url": "https://g2.com/…",
  "type": "Review site", "groups": 26, "reach": 268, "inc": 0.09, "effort": 1}]}
```

Files for the same agent are merged, so a long list can be split (`codex-1.json`,
`codex-2.json`). Keep each file under 1 MB, the upload limit.

## Changing the data

Any project member's agent can change the page with the Tin MCP:

- **A few values:** `commit_project_changes` with an `edit` operation on the file, exact old
  text to new text. Good for a dot (`"state": "doing"` to `"state": "done"`), a heading or a
  number.
- **Whole files:** `prepare_file_upload` for the folder (`agent-recs` or
  `agent-recs/mentions-to-win`), then `curl -T` each file to its upload URL. Text files up to
  1 MB each.

The tab reads the newest revision, so the next load after the commit shows it.

## Setting up another client

1. Write the research in the same shapes, or as an agent recs artifact page and convert it:

   ```bash
   uv run python scripts/agent_recs_files.py page.html out/
   ```

   This writes `out/agent-recs/recs.json`, `data.json` and the `mentions-to-win/` parts (each
   under 900 KB). Pages Tin doesn't render, such as Technical setup, are left out.
2. Upload the files into the client's project as above. Upload `recs.json` last, since it turns
   the tab on.
3. Edit `recs.json` to drop pages that don't apply and set each page's dot.
