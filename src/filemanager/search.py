from collections import defaultdict
from dataclasses import dataclass
import re
import unicodedata

SNIPPET_CONTEXT = 60
"""Characters shown before and after a match."""

@dataclass
class SearchTerm:
    words: list[str]
    is_prefix: bool
    """Whether the last word also matches longer words starting with it."""

def parse_search(text: str) -> list[SearchTerm]:
    """Splits what a user typed into words and "quoted phrases". Special characters are dropped."""
    terms: list[SearchTerm] = []
    for match in re.finditer(r'"([^"]*)"|([^\s"]+)', unicodedata.normalize("NFC", text)):
        phrase = match.group(1)
        words = re.findall(r"[^\W_]+", match.group(0))
        if words:
            terms.append(SearchTerm(words, is_prefix=phrase is None))
    return terms

def to_fts_query(terms: list[SearchTerm]) -> str:
    """Builds an FTS5 query that finds texts containing all terms."""
    return " AND ".join(f'"{" ".join(term.words)}"{"*" if term.is_prefix else ""}' for term in terms)

def create_snippet(text: str, terms: list[SearchTerm]) -> list[tuple[str, bool]]:
    """
    Returns the text around the first match of every term, split into parts. The flag tells whether a part is a match.

    Replaces the snippet function of FTS5, which can take seconds for a single long text.
    """
    patterns = [_term_pattern(term) for term in terms]
    first_matches = [match for pattern in patterns if (match := re.search(pattern, text, re.IGNORECASE))]
    if not first_matches:
        return [(text[: 2 * SNIPPET_CONTEXT], False)]

    # Terms that are close to each other share one excerpt.
    excerpts: list[tuple[int, int]] = []
    for match in sorted(first_matches, key=lambda match: match.start()):
        start, end = max(match.start() - SNIPPET_CONTEXT, 0), match.end() + SNIPPET_CONTEXT
        if excerpts and start <= excerpts[-1][1]:
            excerpts[-1] = (excerpts[-1][0], max(end, excerpts[-1][1]))
        else:
            excerpts.append((start, end))

    parts: list[tuple[str, bool]] = []
    any_term = re.compile("|".join(patterns), re.IGNORECASE)
    for start, end in excerpts:
        parts.append(("…" if start > 0 else "", False))
        position = start
        for match in any_term.finditer(text, start, end):
            parts += [(text[position : match.start()], False), (match.group(), True)]
            position = match.end()
        parts.append((text[position:end], False))
    if excerpts[-1][1] < len(text):
        parts.append(("…", False))
    return [(part, is_match) for part, is_match in parts if part]

def _base_letter(char: str) -> str:
    return unicodedata.normalize("NFD", char)[0].lower()

def _letter_variants() -> dict[str, str]:
    """Maps letters to all their accented forms, like u to ùúûü…"""
    variants: defaultdict[str, str] = defaultdict(str)
    for code in [*range(0xC0, 0x250), *range(0x370, 0x530), *range(0x1E00, 0x2000)]:
        char = chr(code)
        if _base_letter(char) != char.lower():
            variants[_base_letter(char)] += char
    return dict(variants)

_VARIANTS = _letter_variants()

def _term_pattern(term: SearchTerm) -> str:
    """A regular expression matching the same text as the term does in the index, which ignores case and accents."""
    words = [
        "".join(f"[{letter}{_VARIANTS.get(letter, '')}][\u0300-\u036f]*" for letter in map(_base_letter, word))
        for word in term.words
    ]
    end = r"[^\W_]*" if term.is_prefix else r"(?![^\W_])"
    return r"(?<![^\W_])" + r"[\W_]+".join(words) + end
