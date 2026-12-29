"""What the words of a customer's text say of a wish (ticket 6c.2, #242; ADR 0014, Section 6).

The model says what kind of text it is and gives a wish as a list of keywords. A small model also
copies keywords from its examples, adds some that nobody said, and leaves out a "free" or a "not".
So code reads the text's own words for the facts of the menu (`read`), and the keywords with the
same rules, and `wished` puts the two together.

The rule that matters most: caffeine and milk are things a customer may avoid, and one who avoids
them must never be offered them for a text that said so. So a denial wins over a wish, whether the
text or the model makes it, and a denial reaches far: over "or" and "and", over the words between,
and back from "free", "allergy" or "is bad for me". Where that is wrong, the customer sees the
label "no milk" and can remove it.

It reads plain words and no grammar. It does not know what a text means without saying it ("I am
freezing"), and a word it knows can be said of something else. Standard library only, as
`eoa.model.order`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Final

from eoa.model.wish import VALUES

# --- The words ------------------------------------------------------------------------------------

_Fact = tuple[str, str]
_WORDS: Final[Mapping[_Fact, str]] = {
    ("group", "coffee"): "coffee coffees",
    ("group", "tea"): "tea teas",
    ("group", "bakery"): (
        "bakery baked pastry pastries snack snacks cake cakes food eat eating hungry bite nibble"
    ),
    ("group", "beans"): "bean beans gear equipment",
    ("served", "hot"): "hot hotter warm warmer warming steaming",
    ("served", "iced"): "iced ice icy cold colder chilled cool cooler cooling frosty frozen",
    ("strength", "mild"): "mild milder light lighter weak weaker weakest gentle smooth soft",
    ("strength", "medium"): "medium",
    ("strength", "strong"): "strong stronger strongest intense powerful kick",
    ("caffeine", "yes"): "caffeine caffeinated",
    ("caffeine", "no"): "decaf decaffeinated uncaffeinated noncaffeinated",
    ("milk", "yes"): "milk milky dairy lactose cream creamy",
    ("milk", "no"): "vegan milkless nondairy",
    ("milk", "oat"): "oat oats oatmilk",
    ("sweetness", "sweet"): "sweet sweeter sweetest sweetness sweetened sugar sugary",
    ("sweetness", "no"): "unsweetened sugarless",
}
MEANINGS: Final[Mapping[str, _Fact]] = {
    word: fact for fact, words in _WORDS.items() for word in words.split()
}
# A present is beans or gear, unless the text names another group.
_GIFTS: Final = frozenset({"gift", "gifts", "present", "presents"})
# What is had or left out, unlike how something is: a denial reaches it over any words.
_THINGS: Final = frozenset(
    {
        *("coffee", "coffees", "tea", "teas", "food", "eat", "eating", "snack", "snacks"),
        *("caffeine", "milk", "dairy", "lactose", "cream", "oat", "oats", "oatmilk", "sugar"),
    }
)
# Those that a customer may not tolerate: a denial may also stand after them.
_AVOIDED: Final = frozenset({"caffeine", "milk", "dairy", "lactose", "cream", "sugar"})

_NEGATORS: Final = frozenset(
    {
        *("no", "not", "non", "nothing", "none", "neither", "never", "without", "cannot"),
        *("cant", "dont", "doesnt", "isnt", "wont", "shouldnt", "avoid", "avoiding", "hate"),
        *("dislike", "quit", "skip", "hold", "minus", "zero", "except", "off", "free"),
        *("allergic", "intolerant", "sensitive", "less", "low", "lower", "stop", "stopped"),
        *("forbid", "forbids", "omit", "remove", "exclude", "excluding", "refuse", "leave"),
    }
)
# These say how something is, "not strong", and what follows that is not denied with it.
_NEXT_ONLY: Final = frozenset({"not", "isnt", "doesnt", "less", "low", "lower", "too"})
# After one of these a "no" or "not" denies nothing of the menu: "not sure", "I don't mind".
_NO_DENIAL_BEFORE: Final = frozenset(
    {
        *("sure", "know", "mind", "care", "forget", "decide", "wait", "only", "just", "problem"),
        *("worries", "rush", "hurry", "idea", "matter", "preference", "had", "tried", "tired"),
    }
)
# From behind: "milk allergy", "caffeine makes me nervous", "milk is bad for me".
_BEHIND: Final = frozenset(
    {
        *("allergy", "allergic", "intolerant", "intolerance", "sensitive", "makes", "keeps"),
        *("upsets", "gives", "hurts", "bad", "forbidden", "banned", "removed", "excluded"),
    }
)
_DEGREES: Final = frozenset({"too", "so", "very", "that", "much", "overly", "super", "really"})
_LITTLE: Final = frozenset(
    {"little", "bit", "touch", "hint", "tad", "slightly", "slight", "lightly", "somewhat", "mildly"}
)
# May stand between a denial and how something is: "not a hot one", "nothing that is sweet".
_BETWEEN: Final = _DEGREES | {
    *("a", "an", "any", "anything", "something", "the", "be", "is", "want", "like", "drink"),
    *("have", "one", "added", "quite", "to", "it"),
}
# After "and", these start what is wanted: "no milk and lots of sugar".
_WANTING: Final = frozenset(
    {"with", "some", "lot", "lots", "plenty", "extra", "want", "need", "like", "love", "give"}
)
_JOINS: Final = frozenset({"and", "n", "&", ",", "or", "nor"})
_BREAKS: Final = frozenset(
    {*(",;.!?:()/\n"), "\u2013", "\u2014", "-", "but", "just", "instead", "because", "though"}
)
# "not more than $5" speaks of a price.
_LIMITS: Final = frozenset({"over", "above", "than", "under", "below", "exceed", "$"})
_OTHER_MILKS: Final = frozenset({"soy", "soya", "almond", "coconut", "rice", "nut", "plant"})
_MEALS: Final = frozenset({"snack", "meal", "bite", "lunch", "breakfast", "roast"})
# "Hot" and "cold" are said of these, not of a drink.
_WEATHER: Final = frozenset(
    {
        *("day", "days", "weather", "summer", "winter", "morning", "afternoon", "evening"),
        *("night", "hands", "feet", "room", "office", "outside"),
    }
)
_OF_ME: Final = frozenset({"it", "it's", "its", "i", "i'm", "im", "we", "we're", "hands", "feet"})
_BEFORE_ME: Final = frozenset({"", "my", "because", "since", "when", "while", "today", "and", "so"})
_IS: Final = frozenset({"is", "am", "are", "was", "feel", "feels", "feeling", "getting"})
# A coffee that is not asked for: "coffee lover", "to go with my coffee", "she loves coffee".
_ASIDE_AFTER: Final = frozenset(
    {
        *("lover", "lovers", "drinker", "drinkers", "fan", "fans", "person", "corner", "maker"),
        *("machine", "break", "table", "cup", "mug"),
    }
)
_ASIDE_BEFORE: Final = frozenset({"loves", "likes", "making", "make", "brewing", "brew"})
# The text speaks of the night or of sleep, so the model's "no caffeine" has a ground in it.
_NIGHT: Final = frozenset(
    {
        *("sleep", "asleep", "sleepy", "bed", "bedtime", "insomnia", "awake", "night", "tonight"),
        *("late", "evening", "pregnant", "jittery", "nervous", "kid", "kids", "child", "children"),
    }
)
# The words whose misspelling is common, or would turn a denial around.
_SPELLED: Final = (
    *("coffee", "strong", "sweet", "medium", "caffeine", "decaf", "sugar", "pastry", "snack"),
    *("beans", "dairy", "without", "nothing"),
)
_WRITTEN: Final = (
    (re.compile("\u2019"), "'"),
    (re.compile(r"n't\b"), " not"),
    (re.compile(r"\bw/o\b"), "without"),
    (re.compile(r"\bw/"), "with "),
    (re.compile(r"(?<=\w)-(?=\w)"), " "),
    (re.compile(r"\b(?:instead of|rather than|(?:any|every)thing but)\b"), "not"),
    (re.compile(r"\bnothing but\b"), "with"),
    (re.compile(r"\b(?:g[ai]ven?|giving) up\b|\b(?:cut|cutting|leave|leaving) out\b"), "without"),
    (re.compile(r"\baway from\b|\bdone with\b"), "without"),
)
_TOKEN: Final = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?|\d+|[^\w\s]|\n")


def _without_one_letter(word: str) -> set[str]:
    return {word[:at] + word[at + 1 :] for at in range(len(word))}


def _spelled(word: str) -> str:
    """The known word that `word` is, but for a letter too many, too few or two that changed
    places. Another letter is another word: "means" is no "beans"."""
    if word in MEANINGS or word in _NEGATORS or len(word) < 4:
        return word
    for known in _SPELLED:
        swapped = sorted(word) == sorted(known) and word[0] == known[0]
        if swapped or word in _without_one_letter(known) or known in _without_one_letter(word):
            return known
    return word


def _clauses(text: str) -> list[list[str]]:
    """The words of `text` in its parts. A comma that goes on with a list parts nothing: "no milk,
    sugar or caffeine"."""
    text = text.casefold()
    for form, plain in _WRITTEN:
        text = form.sub(plain, text)
    tokens = [_spelled(each) for each in _TOKEN.findall(text)]
    clauses: list[list[str]] = [[]]
    for at, token in enumerate(tokens):
        after = tokens[at + 1] if at + 1 < len(tokens) else ""
        rest = tokens[at + 1 : at + 3]
        listed = after in _AVOIDED or after in ("or", "nor") or rest[1:] == ["or"]
        if token == "," and listed:
            clauses[-1].append(token)
        elif token in _BREAKS:
            clauses.append([])
        else:
            clauses[-1].append(token)
    return [each for each in clauses if each]


# --- One part of a text ---------------------------------------------------------------------------


def _of_the_weather(words: Sequence[str], at: int) -> bool:
    """Whether a "hot" or "cold" is said of the day or of the customer: "a cold winter morning",
    "it is so hot", "my hands are cold"."""
    if at + 1 < len(words) and words[at + 1] in _WEATHER:
        return True
    start = at
    while start and (words[start - 1] in _DEGREES or words[start - 1] in _IS):
        start -= 1
    who = words[start - 1] if start else ""
    before = words[start - 2] if start > 1 else ""
    if who in ("it", "i", "we", "hands", "feet") and start == at:
        return False  # "I hot tea" is no sentence about the weather
    return who in _OF_ME and before in _BEFORE_ME


def _fact(words: Sequence[str], at: int) -> _Fact | None:
    """The fact that the word at `at` names, or None when it names none or something else."""
    word = words[at]
    before = words[at - 1] if at else ""
    after = words[at + 1] if at + 1 < len(words) else ""
    if word == "black" and after == "coffee":
        return "milk", "no"
    fact = MEANINGS.get(word)
    if fact is None:
        return None
    field, value = fact
    if field == "served" and _of_the_weather(words, at):
        return None
    if field == "group" and value in ("coffee", "tea"):
        mine = before in ("my", "the", "a") and words[max(at - 2, 0) : at - 1] == ["with"]
        if after in _ASIDE_AFTER or before in _ASIDE_BEFORE or mine:
            return None
    if (word == "light" and after in _MEALS) or (word == "strong" and before == "medium"):
        return None
    if word == "milk" and before in _OTHER_MILKS | {"oat", "based"}:
        # The shop has oat milk alone: whoever asks for another kind does not want cow's milk.
        return None if before == "oat" else ("milk", "no")
    if fact == ("sweetness", "sweet"):
        measure = words[at - 2] if before == "of" and at > 1 else before
        if measure in _LITTLE:
            return field, "little"
    return fact


def _denied(fact: _Fact, degree: bool) -> _Fact | None:
    """What a customer wants who does not want `fact`; None when that is not known."""
    if fact == ("sweetness", "sweet") and degree:
        return "sweetness", "little"
    return {
        ("served", "hot"): ("served", "iced"),
        ("served", "iced"): ("served", "hot"),
        ("strength", "strong"): ("strength", "mild"),
        ("caffeine", "yes"): ("caffeine", "no"),
        ("milk", "yes"): ("milk", "no"),
        ("sweetness", "sweet"): ("sweetness", "no"),
        ("sweetness", "little"): ("sweetness", "no"),
    }.get(fact)


def _negates(words: Sequence[str], at: int) -> bool:
    """Whether the word at `at` starts a denial."""
    word = words[at]
    after = [each for each in words[at + 1 : at + 4] if each not in _DEGREES | {"a", "be", "have"}]
    if word == "too":  # "too sweet for me", but not "a hot one too"
        return bool(after) and (after[0] in MEANINGS)
    if word not in _NEGATORS or (after and after[0] in _NO_DENIAL_BEFORE):
        return False
    if word == "leave":  # "leave the milk out", but not "leave the milk in"
        return "out" in words[at + 1 : at + 6]
    if word == "hold":
        return words[at + 1 : at + 2] == ["the"]
    if word == "free":  # what follows "free of"; what stands before it is `_from_behind`'s
        return words[at + 1 : at + 2] in (["of"], ["from"])
    return words[max(at - 1, 0) : at] != ["why"]


class _Denial:
    """A denial that is open, and how far it reaches."""

    def __init__(self, word: str) -> None:
        self.word = word
        self.near = True  # nothing stood in between that ends "not ... hot"
        self.degree = word in ("less", "low", "lower", "too")
        self.last = ""  # the last word that it denied
        self.join = ""  # an "or" or "and" since then

    def reaches(self, word: str) -> bool:
        thing = word in _THINGS
        if not self.last:
            return self.near or thing
        if self.join in ("or", "nor"):
            return True
        return thing and (bool(self.join) or self.word not in _NEXT_ONLY or self.last in _THINGS)

    def ends(self, word: str) -> bool:
        """Whether `word`, which names no fact, starts what is wanted or a price."""
        if word in _LIMITS:
            return True
        if word not in _WANTING or not self.last:
            return False
        if word == "with":  # "no milk with sugar", but not "nothing sweet and with milk"
            other = bool(self.join) and self.word in _NEXT_ONLY  # "not strong and with milk"
            return (self.last in _AVOIDED or other) and self.join not in ("or", "nor")
        return bool(self.join)


def _from_behind(words: Sequence[str], at: int) -> list[int]:
    """The places of what is denied by the word at `at`, which follows it: "milk and sugar free",
    "a milk allergy", "caffeine makes me nervous"."""
    if words[at] == "free":
        places, place = [], at - 1
        while place >= 0 and words[place] in _AVOIDED:
            places.append(place)
            place -= 2 if place and words[place - 1] in _JOINS else len(words)
        return places
    if words[at] in _BEHIND:
        return [place for place in range(at) if words[place] in _AVOIDED]
    return []


def _part(words: Sequence[str]) -> list[tuple[_Fact, bool]]:
    """The facts that one part of a text names, each with whether it is wanted: of one that is not,
    a group stays as it is, and of the others the opposite is given."""
    found: dict[int, _Fact] = {}
    denied: dict[int, bool] = {}  # by the place of the fact, with whether it was "too" much
    denial: _Denial | None = None
    for at, word in enumerate(words):
        behind = [place for place in _from_behind(words, at) if place in found]
        if behind:
            denied.update(dict.fromkeys(behind, False))
        elif _negates(words, at) and not (word == "too" and denial):
            # "I can't do without milk" wants it.
            twice = denial is not None and not denial.last and denial.word in ("not", "cannot")
            denial = None if twice and word == "without" else _Denial(word)
        elif word in _JOINS:
            if denial:
                denial.join = word
        else:
            fact = _fact(words, at)
            if fact is not None:
                found[at] = fact
                if denial and denial.reaches(word):
                    denied[at] = denial.degree
                    denial.last, denial.join = word, ""
                elif denial and denial.last:
                    denial = None
            elif denial:
                denial.degree = denial.degree or word in _DEGREES - {"really"}
                denial.near = denial.near and word in _BETWEEN
                if denial.ends(word):
                    denial = None
    if denial and not denial.last and denial.word != "too":
        # It denies what came before it: "milk does not agree with me".
        denied.update({place: False for place in found if words[place] in _AVOIDED})
    told: list[tuple[_Fact, bool]] = []
    for at, fact in found.items():
        opposite = _denied(fact, denied[at]) if at in denied else fact
        if fact[0] == "group":
            told.append((fact, at not in denied))
        elif opposite is not None:
            told.append((opposite, True))
    return told


# --- A whole text ---------------------------------------------------------------------------------


def _narrowed(values: set[str]) -> set[str]:
    """Without the wider of two values that go together: oat milk is milk, and a little sweet is
    sweet."""
    for special, wide in (("oat", "yes"), ("little", "sweet")):
        if special in values:
            values = values - {wide}
    return values


def read(text: str) -> dict[str, set[str]]:
    """What the words of `text` say of each field of a wish. Two values of a field are both given,
    but of caffeine and milk a denial wins."""
    clauses = _clauses(text)
    found: dict[str, set[str]] = {}
    groups: dict[bool, set[str]] = {True: set(), False: set()}
    for clause in clauses:
        for (field, value), wanted in _part(clause):
            if field == "group":
                groups[wanted].add(value)
            else:
                found.setdefault(field, set()).add(value)
    for field in ("caffeine", "milk"):
        if "no" in found.get(field, ()):
            found[field] &= {"no", "oat"}
    if "oat" in found.get("milk", ()):
        found["milk"] = {"oat"}
    group = groups[True] - groups[False]
    said = {word for clause in clauses for word in clause}
    drinks = groups[False] & {"coffee", "tea"}
    if "beans" in group or (not group and said & _GIFTS):
        group = {"beans"}
    elif not group and len(drinks) == 1 and (found.keys() - {"sweetness"} or "drink" in said):
        group = {"coffee", "tea"} - drinks  # a drink, and not that one
    if group:
        found["group"] = group
    return {field: _narrowed(found[field]) for field in VALUES if field in found}


def _asked(keywords: Iterable[str]) -> dict[str, set[str]]:
    asked: dict[str, set[str]] = {}
    for keyword in keywords:
        for field, values in read(keyword).items():
            asked.setdefault(field, set()).update(values)
    return {
        # A model that writes the whole list says nothing with it.
        field: _narrowed(values) if len(values) < len(VALUES[field]) else set()
        for field, values in asked.items()
    }


def of_keywords(keywords: Iterable[str]) -> dict[str, str]:
    """The wish that the model's keywords alone would be."""
    return {field: min(values) for field, values in _asked(keywords).items() if len(values) == 1}


def wished(text: str, keywords: Iterable[str], priced: bool = False) -> dict[str, str]:
    """The fields of the wish of `text`, for which the model gave these keywords; `priced` when
    the text names a price.

    - What the text says counts, whatever the model says. Where it says two things, the model
      decides between them; without its word the field is left out.
    - Caffeine and milk: a denial wins, whoever makes it.
    - A keyword for which the text has no word is one that the model added, and is left out. There
      are two exceptions. When the text has no word of a wish at all, only the model can have
      understood it, and its keywords count. And "no caffeine" counts when the text speaks of the
      night. Neither ever adds caffeine or milk.
    """
    said, asked = read(text), _asked(keywords)
    silent = not said and not priced
    night = not _NIGHT.isdisjoint(word for clause in _clauses(text) for word in clause)
    found = {}
    for field in VALUES:
        values, given = said.get(field, set()), asked.get(field, set())
        if not values:
            if silent:
                values = given - ({"yes"} if field in ("caffeine", "milk") else set())
            elif field == "caffeine" and night:
                values = given & {"no"}
        elif field in ("caffeine", "milk") and given == {"no"} and values == {"yes"}:
            values = given
        elif len(values) > 1:
            values = values & given
        if len(values) == 1:
            found[field] = min(values)
    return found
