"""Match separated ink spans to prompt words while accounting for line breaks."""

from collections import defaultdict
from functools import lru_cache
from itertools import pairwise
from math import inf
from statistics import median
from typing import NamedTuple


class WordMatch(NamedTuple):
    line: int
    start: int
    end: int
    word: int
    certain: bool = False


class BoundaryRepair(NamedTuple):
    matches: list[WordMatch]
    rejoined: bool
    separated: bool


def repair_word_boundaries(
    lines: list[list[tuple[int, int]]], gap_limits: list[int], expected: list[str],
) -> BoundaryRepair | None:
    """Reconcile one split and one merged region using complete, same-line letters."""
    if sum(map(len, lines)) != sum(map(len, expected)):
        return None

    matches = []
    removed_count = added_count = 0
    separated = False
    for line, (spans, gap_limit) in enumerate(zip(lines, gap_limits, strict=True)):
        line_matches = []
        offset = 0
        while offset < len(spans):
            word = len(matches) + len(line_matches)
            end = offset + len(expected[word])
            if end > len(spans):
                return None
            line_matches.append(WordMatch(line, offset, end, word))
            offset = end

        gaps = {index: right[0] - left[1]
                for index, (left, right) in enumerate(pairwise(spans), 1)}
        region_ends = {index for index, gap in gaps.items() if gap > gap_limit}
        word_ends = {match.end for match in line_matches[:-1]}
        added = word_ends - region_ends
        removed_count += len(region_ends - word_ends)
        added_count += len(added)
        if removed_count > 1 or added_count > 1:
            return None

        weak = set()
        if added:
            typical = median(gap for gap in gaps.values() if gap <= gap_limit)
            weak = {index for index in added if gaps[index] < max(2, 1.5 * typical)}
            separated |= bool(added - weak)
        matches.extend(match._replace(certain=match.start not in weak and match.end not in weak)
                       for match in line_matches)

    if removed_count or added_count:
        return BoundaryRepair(matches, bool(removed_count), separated)
    return None


def find_extra_region(region_lengths: list[int], expected: list[str]) -> int | None:
    """Locate one extra region when only one removal fits all word lengths."""
    if len(region_lengths) != len(expected) + 1:
        return None
    expected_lengths = [len(word) for word in expected]
    extra = None
    for index in range(len(region_lengths)):
        if region_lengths[:index] + region_lengths[index + 1:] != expected_lengths:
            continue
        if extra is not None:
            return None
        extra = index
    return extra


def align_spans(
    lines: list[list[tuple[int, int]]], expected: list[str],
) -> tuple[list[WordMatch], list[str]]:
    """Try a complete page match with at most one omitted prompt word."""
    expected_letters = sum(map(len, expected))
    found = sum(map(len, lines))
    if not 0.85 * expected_letters <= found <= expected_letters:
        return [], []

    gaps = []
    for spans in lines:
        distances = [right[0] - left[1] for left, right in zip(spans, spans[1:])]
        typical = max(1, median(distances)) if distances else 1
        gaps.append([gap / typical for gap in distances])

    def advance(line, offset, word, omitted):
        while line < len(lines) and offset == len(lines[line]):
            line, offset = line + 1, 0
        return line, offset, word, omitted

    def transitions(state):
        line, offset, word, omitted = state
        if word == len(expected):
            return
        if not omitted:
            yield advance(line, offset, word + 1, True), None, 2.0
        if line == len(lines):
            return
        token = expected[word]
        # Final punctuation can share ink with a letter or be omitted by the writer.
        plain_length = max(1, len(token.rstrip(".,")))
        for count in range(max(1, plain_length - 1), len(token) + 2):
            end = offset + count
            if end > len(lines[line]):
                break
            count_cost = 1.5 * min(abs(count - len(token)), abs(count - plain_length) + .3)
            inner_gap_cost = sum(max(0, gap - 1.35) for gap in gaps[line][offset:end - 1])
            boundary_cost = max(0, 1.5 - gaps[line][end - 1]) * 1.5 if end < len(lines[line]) else 0
            yield (advance(line, end, word + 1, omitted),
                   WordMatch(line, offset, end, word), count_cost + inner_gap_cost + boundary_cost)

    @lru_cache(maxsize=None)
    def best(state):
        line, _, word, _ = state
        if word == len(expected):
            return (0 if line == len(lines) else inf), None
        best_cost, step = inf, None
        for next_state, match, cost in transitions(state):
            total = cost + best(next_state)[0]
            if total < best_cost:
                best_cost, step = total, (next_state, match, cost)
        return best_cost, step

    first = advance(0, 0, 0, False)
    total, step = best(first)
    if total > max(2.0, 0.4 * len(expected)):
        return [], []

    # Track near-best alternatives at each word. Only propose an assignment
    # when every plausible path selects the same ink span for that word.
    choices = defaultdict(set)
    frontier = {first: 0.0}
    for word in range(len(expected)):
        next_frontier = {}
        for state, spent in frontier.items():
            for next_state, match, cost in transitions(state):
                prefix = spent + cost
                if prefix + best(next_state)[0] <= total + .4:
                    choices[word].add(match)
                    next_frontier[next_state] = min(prefix, next_frontier.get(next_state, inf))
        frontier = next_frontier

    matches, skipped = [], []
    state = first
    while step is not None:
        next_state, match, _ = step
        word = state[2]
        if match is not None:
            matches.append(match._replace(certain=choices[word] == {match}))
        elif choices[word] == {None}:
            skipped.append(expected[word])
        state = next_state
        _, step = best(state)
    return matches, skipped
