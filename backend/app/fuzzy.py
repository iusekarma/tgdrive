"""Fuzzy matching of names, for searches that ask for it (`fuzzy=true`).

As in a plain search every word has to match, but a word can also match with
- a typo: one wrong, missing, extra or swapped letter in words of 4 to 7
  letters, two from 8 ("vaction" finds "Vacation"). What is typed can be the
  start of a word, and accents don't count;
- letters left out: "vctn" finds "Vacation" and "itbch" "Italy Beach". The
  letters are in order, the first starts a word, and each later one is close
  after the one before or starts a word further on.
Numbers have to be right: "2024" never finds "2023".
"""
from __future__ import annotations

import re
import unicodedata

#: What a word's match costs, to put the best first: as typed, with a typo, with letters left out.
EXACT, TYPO, SKIPPED = 0, 1, 2
#: The most letters left out in a row inside a word.
GAP = 3

_ACCENTS = re.compile("[\u0300-\u036f]")
_LETTERS = re.compile(r"[^\W\d_]+")


def fold(text: str) -> str:
    """`text` without case or accents."""
    if not text.isascii():
        text = _ACCENTS.sub("", unicodedata.normalize("NFKD", text))
    return text.casefold()


class Fuzzy:
    """One search. Texts given to it must be folded (see `fold`)."""

    def __init__(self, query: str):
        self.terms = list(dict.fromkeys(fold(query).split()))
        self._typos: dict[tuple[str, str], bool] = {}   # names share many words

    def cost(self, text: str) -> int | None:
        """What `text` costs, 0 with every word as typed; None if a word is missing."""
        total = 0
        for term in self.terms:
            cost = self.term_cost(term, text)
            if cost is None:
                return None
            total += cost
        return total

    def term_cost(self, term: str, text: str) -> int | None:
        if term in text:
            return EXACT
        if len(term) >= 4 and term.isalpha():
            for word in _LETTERS.findall(text):
                # The first letter is rarely wrong, though it may be missing or swapped.
                if word[0] in term[:2] and self._typo(term, word):
                    return TYPO
        return SKIPPED if len(term) >= 3 and _skips(term, text) else None

    def _typo(self, term: str, word: str) -> bool:
        known = self._typos.get((term, word))
        if known is None:
            known = self._typos[term, word] = _distance(term, word) <= (1 if len(term) < 8 else 2)
        return known


def _distance(term: str, word: str) -> int:
    """The edits (a swap of neighbours is one) from `term` to the nearest start of `word`."""
    word = word[:len(term) + 2]
    before: list[int] = []
    row = list(range(len(word) + 1))
    for i, a in enumerate(term, 1):
        last, row = row, [i]
        for j, b in enumerate(word, 1):
            best = min(last[j] + 1, row[j - 1] + 1, last[j - 1] + (a != b))
            if i > 1 and j > 1 and a == word[j - 2] and term[i - 2] == b:
                best = min(best, before[j - 2] + 1)
            row.append(best)
        before = last
    return min(row)


def _skips(term: str, text: str) -> bool:
    """Whether `term` is in `text` with letters left out."""
    if not any(c.isalpha() for c in term):
        return False
    rest = iter(text)
    if not all(c in rest for c in term):   # quick, and rules out nearly everything
        return False

    def starts(i: int) -> bool:
        """A letter or digit after something else, or where letters meet digits."""
        return text[i].isalnum() and (i == 0 or not text[i - 1].isalnum()
                                      or text[i].isdigit() != text[i - 1].isdigit())

    at = [i for i, c in enumerate(text) if c == term[0] and starts(i)]   # where the letters so far can end
    for before, c in zip(term, term[1:]):
        number = before.isdigit() and c.isdigit()
        ends = set(at)
        after = []
        for i in range(at[0] + 1 if at else len(text), len(text)):
            if text[i] != c:
                continue
            if i - 1 in ends or (not number and (starts(i) or any(
                    p in ends and text[p:i].isalnum() for p in range(max(0, i - 1 - GAP), i - 1)))):
                after.append(i)
        at = after
    return bool(at)
