"""The weekly update writer's instructions for the layout its run asks for.

PROMPT.md and the skills describe the default layout. A layout file beside them
(`skills/weekly-update/layouts/<layout>.md`) lists what reads differently in another layout, as
pairs: the old words of one file, then the new ones.

    ~~~old PROMPT.md
    ## Highlights
    [...]
    never as the team's work.
    ~~~
    ~~~new
    ## Highlights
    ...
    ~~~

`[...]` on its own line stands for any lines between. The writer of that layout reads the
changed files alone, so it never sees two sets of rules. The layout file is one of the
procedure's own files, so a run gets the one pinned with its prompt. A run with no layout reads
exactly the files it read before layouts existed.
"""

from __future__ import annotations

import re
from dataclasses import replace

from tin_lite.procedures import PinnedCodexProcedure

FOLDER = "weekly-update/layouts/"
PROMPT = "PROMPT.md"
PAIR = re.compile(r"^~~~old (\S+)\n(.*?)\n~~~\n~~~new\n(.*?)\n?~~~$", re.M | re.S)
GAP = "\n[...]\n"


def changed(files: dict[str, str], layout_file: str) -> dict[str, str]:
    """`files` with the layout file's pairs applied, in order. Every old text must be there
    exactly once, so a change to the prompt can't leave a layout half applied."""
    files = dict(files)
    pairs = PAIR.findall(layout_file)
    if not pairs or len(pairs) != len(re.findall(r"^~~~old ", layout_file, re.M)):
        raise ValueError("the weekly update's layout file has a broken pair")
    for name, old, new in pairs:
        if name not in files:
            raise ValueError(f"the weekly update's layout names an unknown file: {name}")
        pattern = r"\n(?:.*\n)*?".join(re.escape(part) for part in old.split(GAP))
        found = list(re.finditer(rf"^{pattern}", files[name], re.M))
        if len(found) != 1:
            raise ValueError(
                f"the weekly update's layout matches {len(found)} places in {name}: {old[:60]!r}"
            )
        start, end = found[0].span()
        files[name] = files[name][:start] + new + files[name][end:]
    return files


def for_layout(procedure: PinnedCodexProcedure, layout: str | None) -> PinnedCodexProcedure:
    """The writer's procedure for `layout`; None keeps the default. The layout files themselves
    never reach the sandbox."""
    kept = {k: v for k, v in procedure.skill_files.items() if not k.startswith(FOLDER)}
    if layout is None:
        return replace(procedure, skill_files=kept)
    source = procedure.skill_files.get(f"{FOLDER}{layout}.md")
    if source is None:
        raise ValueError(f"the weekly update's writer has no {layout} layout")
    texts = {name: raw.decode() for name, raw in kept.items() if name.endswith("/SKILL.md")}
    texts = changed({PROMPT: procedure.prompt, **texts}, source.decode())
    prompt = texts.pop(PROMPT)
    return replace(
        procedure,
        prompt=prompt,
        skill_files={**kept, **{name: text.encode() for name, text in texts.items()}},
    )
