"""Small dependency-free sparse TF-IDF index shared by Linux and Android."""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Callable, Iterable, Sequence


def character_terms(text: str) -> Iterable[str]:
    for token in text.lower().split():
        word = f" {token} "
        for size in range(2, 5):
            for begin in range(max(1, len(word) - size + 1)):
                yield word[begin:begin + size]
            if size >= len(word):
                break


def word_terms(text: str) -> Iterable[str]:
    words = [
        word for word in re.findall(r"\b\w{2,}\b", text.lower())
        if word not in {"are", "the", "this", "that", "and", "how", "what", "will", "for", "with", "was", "when"}
    ]
    yield from words
    yield from (" ".join(pair) for pair in zip(words, words[1:]))


class TfidfIndex:
    def __init__(self, documents: Sequence[str], terms: Callable[[str], Iterable[str]], sublinear: bool = False):
        self._terms = terms
        self._sublinear = sublinear
        counts = [Counter(terms(document)) for document in documents]
        frequency = Counter(term for count in counts for term in count)
        self._idf = {term: math.log((1 + len(counts)) / (1 + occurrences)) + 1 for term, occurrences in frequency.items()}
        self._vectors = [self._weights(count) for count in counts]

    def _weights(self, counts: Counter[str]) -> dict[str, float]:
        weights = {
            term: (1 + math.log(count) if self._sublinear else count) * self._idf[term]
            for term, count in counts.items()
            if term in self._idf
        }
        norm = math.sqrt(sum(weight * weight for weight in weights.values()))
        return {term: weight / norm for term, weight in weights.items()} if norm else {}

    def similarity(self, text: str) -> list[float]:
        probe = self._weights(Counter(self._terms(text)))
        return [sum(weight * document.get(term, 0.0) for term, weight in probe.items()) for document in self._vectors]
