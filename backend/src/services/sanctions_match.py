"""
Name matching for sanctions screening.

A name is a set of parts, so word order does not matter. Case, accents and
punctuation are ignored, joined and split spellings agree ("Abdul Rahman" and
"Abdulrahman"), and small typos are allowed.

A possible match needs more than one common name part:
  * at least two parts agree, and
  * for a listed name written "SURNAME, Given", both a surname part and a given
    name part agree, and either name is fully contained in the other (or three
    parts agree)
  * for a listed name without a comma, either name is contained in the other
  * a listed name of one part matches only an applicant name of that one part

A date of birth can only add sensitivity: when it equals a listed date, any two
agreeing parts are enough, and initials count alongside a full part. It never
removes a name match.

Only names in the Latin alphabet can be compared, see is_screenable().
"""

import re
import unicodedata
from dataclasses import dataclass
from math import inf
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

MAX_TOTAL_EDITS = 2  # across all parts of one name

# Carry little identity, so they do not count as a shared part.
PARTICLES = frozenset(
    "al el bin ibn binti bint abu de del della dos das van von der den y "
    "mr mrs ms dr jr sr".split()
)
APOSTROPHES = str.maketrans(
    "", "", "'`\u00b4\u2018\u2019\u02bc\u02bb\u02b9\u02bf\u02be"
)
# Letters that Unicode decomposition does not reduce to a to z.
LETTERS = str.maketrans(
    {
        "\u00f8": "o",
        "\u0142": "l",
        "\u0111": "d",
        "\u00f0": "d",
        "\u00fe": "th",
        "\u00e6": "ae",
        "\u0153": "oe",
        "\u0131": "i",
        "\u0127": "h",
        "\u014b": "ng",
        "\u0167": "t",
        "\u0259": "a",
    }
)


def tokens(name: str) -> List[str]:
    """Lower case parts without accents or punctuation, in their original order."""
    folded = unicodedata.normalize("NFKD", name.translate(APOSTROPHES).casefold())
    plain = "".join(c for c in folded if not unicodedata.combining(c))
    return re.findall(r"[^\W_]+", plain.translate(LETTERS))


def is_screenable(name: str) -> bool:
    """False for names that cannot be compared with a list in Latin script."""
    parts = tokens(name)
    return bool(parts) and all(c.isascii() for part in parts for c in part)


@dataclass(frozen=True)
class ListedName:
    ent_num: int
    name: str  # as written in the list
    kind: str  # "primary name" or "alias (aka)"
    surname: Tuple[str, ...]  # empty when the list gives no comma
    given: Tuple[str, ...]


def listed_name(ent_num: int, name: str, kind: str) -> ListedName:
    surname, comma, given = name.partition(",")
    if not comma:
        surname, given = "", name
    return ListedName(ent_num, name, kind, tuple(tokens(surname)), tuple(tokens(given)))


def edit_distance(a: str, b: str, limit: int) -> int:
    """
    Insertions, deletions, substitutions and swaps of neighbours. Returns
    limit + 1 as soon as the distance is known to exceed the limit.
    """
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    previous: List[int] = []
    current = list(range(len(b) + 1))
    for i, char in enumerate(a, 1):
        before, previous = previous, current
        current = [i]
        for j, other in enumerate(b, 1):
            cost = min(
                previous[j] + 1,
                current[j - 1] + 1,
                previous[j - 1] + (char != other),
            )
            if i > 1 and j > 1 and char == b[j - 2] and a[i - 2] == other:
                cost = min(cost, before[j - 2] + 1)
            current.append(cost)
        if min(current) > limit:
            return limit + 1
    return current[-1]


def _edit_limit(shortest: int) -> int:
    if shortest < 4:
        return 0
    return 2 if shortest >= 8 else 1


def typo_distance(a: str, b: str) -> Optional[int]:
    """
    Edits between two spellings of one name part, or None if they are different
    names. The shorter the word, the less may differ:
      up to 3 letters  nothing
      4 letters        swapped neighbours, or one letter missed inside the word
                       (so "Wang" is not "Wong", and "Zhan" is not "Zhang")
      5 to 7 letters   one edit
      8 or more        two edits
    """
    if a == b:
        return 0
    shortest = min(len(a), len(b))
    limit = _edit_limit(shortest)
    if not limit:
        return None
    distance = edit_distance(a, b, limit)
    if distance > limit:
        return None
    if shortest == 4:
        swapped = sorted(a) == sorted(b)
        inside = len(a) != len(b) and a[0] == b[0] and a[-1] == b[-1]
        if not (swapped or inside):
            return None
    return distance


def _letters(word: str) -> int:
    """Bit mask of the characters in a word, to skip hopeless comparisons."""
    mask = 0
    for char in word:
        mask |= 1 << (ord(char) % 64)
    return mask


def _joins(parts: Sequence[str]) -> List[str]:
    return [a + b for a, b in zip(parts, parts[1:])]


Similar = Dict[str, Dict[str, int]]  # query word -> {listed word: distance}


@dataclass(frozen=True)
class NameMatch:
    listed: ListedName
    quality: str  # "exact", "partial" or "approximate"
    pairs: Tuple[Tuple[str, str], ...]  # (applicant part, listed part)
    listed_only: Tuple[str, ...]
    applicant_only: Tuple[str, ...]
    edits: int


class NameIndex:
    """Listed names, indexed so that one screening compares few of them."""

    def __init__(self, names: List[ListedName]):
        self.names = names
        self._by_word: Dict[str, Set[int]] = {}
        self._by_entry: Dict[int, List[int]] = {}
        for position, name in enumerate(names):
            self._by_entry.setdefault(name.ent_num, []).append(position)
            words = [
                *name.surname,
                *name.given,
                *_joins(name.surname),
                *_joins(name.given),
            ]
            for word in words:
                self._by_word.setdefault(word, set()).add(position)
        self._by_length: Dict[int, List[Tuple[str, int]]] = {}
        for word in self._by_word:
            self._by_length.setdefault(len(word), []).append((word, _letters(word)))

    def _similar_words(self, word: str) -> Dict[str, int]:
        found = {word: 0} if word in self._by_word else {}
        if len(word) < 4:
            return found
        mask = _letters(word)
        for length in range(len(word) - 2, len(word) + 3):
            limit = _edit_limit(min(len(word), length))
            if abs(len(word) - length) > limit:
                continue
            for other, other_mask in self._by_length.get(length, ()):
                # Each edit changes at most two bits of the letter mask.
                if other == word or bin(mask ^ other_mask).count("1") > 2 * limit:
                    continue
                distance = typo_distance(word, other)
                if distance is not None:
                    found[other] = distance
        return found

    def search(
        self,
        name: str,
        dob_agrees: Set[int] = frozenset(),
        cache: Optional[Similar] = None,
    ) -> List[NameMatch]:
        """
        Listed names that may be this person. dob_agrees holds the entries whose
        listed date of birth equals the applicant's.
        """
        parts = tokens(name)
        if not parts:
            return []
        cache = {} if cache is None else cache
        candidates: Set[int] = set()
        for word in [*parts, *_joins(parts)]:
            if word not in cache:
                cache[word] = self._similar_words(word)
            for other in cache[word]:
                candidates |= self._by_word[other]
        # Initials share no indexed word, so add the entries born that day.
        for ent_num in dob_agrees:
            candidates.update(self._by_entry.get(ent_num, ()))
        matches = (
            compare(
                parts,
                self.names[i],
                cache,
                dob_agrees=self.names[i].ent_num in dob_agrees,
            )
            for i in sorted(candidates)
        )
        return [m for m in matches if m]


def _merge(parts: Sequence[str], cost: Callable[[str], float]) -> List[str]:
    """
    Join neighbouring parts that the other name writes as one word, but only when
    the joined word fits it better than either part does alone.
    """
    merged: List[str] = []
    i = 0
    while i < len(parts):
        if i + 1 < len(parts) and cost(parts[i] + parts[i + 1]) < min(
            cost(parts[i]), cost(parts[i + 1])
        ):
            merged.append(parts[i] + parts[i + 1])
            i += 2
        else:
            merged.append(parts[i])
            i += 1
    return merged


def _significant(parts: Sequence[str]) -> Set[int]:
    """Positions that count. If only particles would remain, all parts count."""
    chosen = {i for i, part in enumerate(parts) if part not in PARTICLES}
    return chosen if len(chosen) >= 2 else set(range(len(parts)))


def compare(
    applicant: Sequence[str],
    listed: ListedName,
    similar: Similar,
    *,
    dob_agrees: bool = False,
) -> Optional[NameMatch]:
    """Decide whether one listed name may be the applicant."""

    queries = [*applicant, *_joins(applicant)]

    def listed_cost(word: str) -> float:
        return min((similar.get(q, {}).get(word, inf) for q in queries), default=inf)

    surname = _merge(listed.surname, listed_cost)
    given = _merge(listed.given, listed_cost)
    theirs = surname + given
    if not theirs:
        return None

    def applicant_cost(word: str) -> float:
        found = similar.get(word, {})
        return min((found.get(other, inf) for other in theirs), default=inf)

    mine = _merge(applicant, applicant_cost)

    possible = []
    for a, word in enumerate(mine):
        for b, other in enumerate(theirs):
            distance = similar.get(word, {}).get(other)
            initial = dob_agrees and min(len(word), len(other)) == 1
            if distance is not None:
                possible.append((distance, 0, a, b))
            elif initial and word[0] == other[0]:
                possible.append((0, 1, a, b))  # after every full word

    used_mine: Set[int] = set()
    used_theirs: Set[int] = set()
    pairs = []
    edits = 0
    for distance, initial, a, b in sorted(possible, key=lambda p: (p[1], p[0])):
        if a in used_mine or b in used_theirs or edits + distance > MAX_TOTAL_EDITS:
            continue
        used_mine.add(a)
        used_theirs.add(b)
        edits += distance
        pairs.append((a, b))

    count_mine, count_theirs = _significant(mine), _significant(theirs)
    agreeing = [(a, b) for a, b in pairs if a in count_mine and b in count_theirs]
    # Initials alone ("J S") identify nobody, whatever the date of birth.
    if all(min(len(mine[a]), len(theirs[b])) == 1 for a, b in agreeing):
        agreeing = []
    mine_covered = count_mine <= used_mine
    theirs_covered = count_theirs <= used_theirs

    if len(count_theirs) < 2:  # a listed name of a single part
        matched = len(count_mine) < 2 and bool(agreeing)
    elif len(agreeing) < 2:
        matched = False
    elif dob_agrees:
        matched = True
    elif surname and given:
        matched = (
            any(b < len(surname) for _, b in agreeing)
            and any(b >= len(surname) for _, b in agreeing)
            and (mine_covered or theirs_covered or len(agreeing) >= 3)
        )
    else:
        matched = mine_covered or theirs_covered
    if not matched:
        return None

    if edits:
        quality = "approximate"
    elif mine_covered and theirs_covered:
        quality = "exact"
    else:
        quality = "partial"
    return NameMatch(
        listed=listed,
        quality=quality,
        pairs=tuple((mine[a], theirs[b]) for a, b in sorted(pairs)),
        listed_only=tuple(w for b, w in enumerate(theirs) if b not in used_theirs),
        applicant_only=tuple(w for a, w in enumerate(mine) if a not in used_mine),
        edits=edits,
    )
