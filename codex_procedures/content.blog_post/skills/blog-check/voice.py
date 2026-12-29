"""How a post sounds, measured: does it read like a person explaining something, or like
compressed notes? Each measure is compared with the range most well-read technical posts fall in
(voice_ranges.json, the middle 80 percent of 886 of them). Standard library only.

It says where to look, never what to write. A post outside a range gets a rewrite of the
passages that cause it; sprinkling words in to move a number makes the post worse.
"""

from __future__ import annotations

import json
import pathlib
import re
import statistics

HERE = pathlib.Path(__file__).resolve().parent
DATA = json.loads((HERE / "voice_ranges.json").read_text(encoding="utf-8"))
COMMON = frozenset(DATA["common_words"])
RANGES = DATA["ranges"]
OPENING_WORDS = 100

# Articles, pronouns, prepositions, conjunctions, auxiliaries: what notes leave out.
GLUE = frozenset(
    "a an the this that these those i me my we us our you your he him his she her it its they "
    "them their who whom whose which what in on at by for from of to with without about into "
    "onto over under after before between through during against as than and or but so if "
    "because while although though unless until when where why how whether not no is are was "
    "were be been being am do does did have has had can could will would shall should may might "
    "must there here then just also only even very too".split()
)
PEOPLE = frozenset(
    "i me my mine myself we us our ours ourselves you your yours yourself he him his she her "
    "hers they them their theirs people person someone somebody everyone anyone nobody".split()
)
REASONING = re.compile(
    r"\b(?:because|but|so|if|though|although|unless|why|which means|that means|instead)\b", re.I
)
WORD = re.compile(r"[$€£]?\d[\d,.]*\w*%?|[A-Za-z][A-Za-z'\-]*")
SENTENCE_END = re.compile(r"(?<=[.!?])[\"')\]]*\s+(?=[\"'(\[]?[A-Z0-9$])")
NOT_A_NAME = re.compile(r"I(?:'\w+)?$")
CODE = "CODEX"

ADVICE = {
    "numbers": "numbers per 100 words. Keep the figure a paragraph turns on; the rest go in a "
    "table or out",
    "opening_numbers": "numbers per 100 words in the opening. Tell what happened first; one "
    "figure is plenty",
    "names": "names per 100 words. Introduce one at a time, say what it is, then keep using it; "
    "drop those the story works without",
    "code": "code strings per 100 words. Say in words what the thing does",
    "common": "percent of words among the 1,000 most common. Use the everyday word where it "
    "says the same thing",
    "glue": "percent connecting words (the, that, is, of, which). Sentences are written like "
    "notes: write them out in full",
    "people": "words for people per 100 (we, you, they, someone). Say who did what",
    "reasoning": "reasoning words per 1,000 (because, but, so, if). Facts stand side by side: "
    "say how one leads to the next",
    "sentence": "words per sentence",
    "short_sentences": "percent of sentences of eight words or fewer. Let a point land on its own, "
    "then take the time the next one needs",
    "short_paragraphs": "percent of paragraphs of one sentence. Break the long blocks where the "
    "thought turns",
    "headings": "headings per 1,000 words. Merge sections; let paragraphs carry the turn",
    "lists": "percent of words in lists. Turn a list whose items depend on each other back into "
    "paragraphs",
}


def _clean(line: str) -> str:
    line = re.sub(r"`[^`]*`", f" {CODE} ", line)
    line = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", line)
    line = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line)
    line = re.sub(r"https?://\S+", " ", line)
    line = line.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"[*_]{1,2}(?=\S)|(?<=\S)[*_]{1,2}", "", line).strip()


def split(markdown: str) -> tuple[list[str], int, list[str]]:
    """The post's paragraphs, how many headings it has below the title, and its list items.
    Tables, code blocks and quotes are left out, and so is everything from the sources on."""
    paragraphs, items, headings, fenced, block = [], [], 0, False, []

    def close() -> None:
        if block:
            paragraphs.append(" ".join(block))
            block.clear()

    for raw in markdown.splitlines():
        line = raw.strip()
        if line.startswith("```"):
            fenced = not fenced
            close()
            continue
        if fenced or line.startswith(("|", ">")):
            close()
            continue
        if found := re.match(r"(#{1,6})\s+(.*)", line):
            close()
            if re.search(r"\b(?:sources?|references|further reading)\b", found.group(2), re.I):
                break
            headings += len(found.group(1)) > 1
            continue
        if found := re.match(r"(?:[-*+]|\d+[.)])\s+(.*)", line):
            close()
            items.append(_clean(found.group(1)))
            continue
        if not line:
            close()
            continue
        block.append(_clean(line))
    close()
    return [p for p in paragraphs if p], headings, items


def _numbers(words: list[str]) -> int:
    return sum(bool(re.match(r"[$€£]?\d", word)) for word in words)


def measure(paragraphs: list[str], headings: int, items: list[str]) -> dict[str, float]:
    text = "\n".join(paragraphs)
    words = WORD.findall(text)
    if len(words) < 150:
        return {}
    lower = [word.lower() for word in words]
    count = len(words)
    sentences = [s for p in paragraphs for s in SENTENCE_END.split(p) if WORD.search(s)]
    lengths = [len(WORD.findall(s)) for s in sentences]
    alone = sum(len(SENTENCE_END.split(p)) == 1 for p in paragraphs)
    names = 0
    for sentence in sentences:
        for word in WORD.findall(sentence)[1:]:
            names += word[0].isupper() and word != CODE and not NOT_A_NAME.match(word)
    opening, taken = [], 0
    for paragraph in paragraphs:
        opening += WORD.findall(paragraph)
        taken = len(opening)
        if taken >= OPENING_WORDS:
            break
    in_lists = sum(len(WORD.findall(item)) for item in items)
    return {
        "numbers": 100 * _numbers(words) / count,
        "opening_numbers": 100 * _numbers(opening) / max(1, taken),
        "names": 100 * names / count,
        "code": 100 * words.count(CODE) / count,
        "common": 100 * sum(word in COMMON for word in lower) / count,
        "glue": 100 * sum(word in GLUE for word in lower) / count,
        "people": 100 * sum(word.split("'")[0] in PEOPLE for word in lower) / count,
        "reasoning": 1000 * len(REASONING.findall(text)) / count,
        "sentence": statistics.mean(lengths),
        "short_sentences": 100 * sum(length <= 8 for length in lengths) / len(lengths),
        "short_paragraphs": 100 * alone / len(paragraphs),
        "headings": 1000 * headings / count,
        "lists": 100 * in_lists / (count + in_lists),
    }


def _densest(paragraphs: list[str]) -> list[str]:
    """The paragraphs that read most like notes: many figures, names and code strings for
    their length."""

    def load(paragraph: str) -> float:
        words = WORD.findall(paragraph)
        heavy = _numbers(words) + sum(w == CODE or w[0].isupper() for w in words[1:])
        return heavy / len(words)

    long_enough = [p for p in paragraphs if len(WORD.findall(p)) >= 25]
    return [p for p in sorted(long_enough, key=load, reverse=True)[:3] if load(p) > 0.15]


def report(markdown: str) -> list[str]:
    paragraphs, headings, items = split(markdown)
    values = measure(paragraphs, headings, items)
    if not values:
        return ["Too short to measure."]
    lines = []
    for name, value in values.items():
        low, typical, high = RANGES[name]
        if not low <= value <= high:
            lines.append(
                f"{value:.1f} {ADVICE[name]}. "
                f"Typical {typical:g}, most fall in {low:g} to {high:g}."
            )
    for paragraph in _densest(paragraphs):
        lines.append(f'Reads like notes: "{paragraph[:110].rstrip()}..."')
    return lines
