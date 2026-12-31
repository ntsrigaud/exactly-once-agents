"""What the words of a customer's text say of a wish (ticket 6c.2, #242; ADR 0014, Section 6).

The model says what kind of text it is and gives a wish as a list of keywords. A small model also
copies keywords from its examples, adds some that nobody said, and leaves out a "free" or a "not".
So code reads the text's own words for the facts of the menu (`read`), and the keywords with the
same rules, and `wished` puts the two together.

The rule that matters most: caffeine and milk are things a customer may avoid, and one who avoids
them must never be offered them for a text that said so. No list of denials is complete, and no
grammar here is, so the rule fails to the safe side (`_judged`). A text that names one of them and
holds a word of denial, inability, avoidance or health anywhere is read as "no", unless it has one
of a few plain forms in which that word is clearly said of something else: "not too sweet, with
milk". Where that is wrong, the customer sees the label "no milk" and can remove it. The milk of an
order's line is held to the same rule (`refusal`).

This is no advice on an allergy: what is read as "no milk" only chooses among the facts of the menu.

It reads plain words and no grammar. It does not know what a text means without saying it ("I am
freezing"), and a word it knows can be said of something else. Standard library only, as
`eoa.model.order`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Final

from eoa.model.wish import VALUES
from eoa.shop.catalogue import MENU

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
# The kinds of milk that the shop does not have, for `eoa.model.order` too. The first name a milk
# without the word as well, "a latte with soy"; the others only before "milk".
MILKS_BY_NAME: Final = frozenset({"soy", "soya", "almond", "coconut", "rice"})
OTHER_MILKS: Final = MILKS_BY_NAME | {
    *("nut", "plant", "cashew", "hazelnut", "macadamia", "walnut", "pistachio", "pea", "hemp"),
    *("goat", "sheep"),
}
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
        *("lover", "lovers", "drinker", "drinkers", "fan", "fans", "person", "maker"),
        *("machine", "break", "table", "cup", "mug"),
    }
)
_ASIDE_BEFORE: Final = frozenset({"loves", "likes", "making", "make", "brewing", "brew"})
# The text speaks of the night or of sleep, so the model's "no caffeine" has a ground in it.
_NIGHT: Final = frozenset(
    {
        *("sleep", "asleep", "sleepy", "bed", "bedtime", "insomnia", "awake", "night", "tonight"),
        *("late", "evening", "pregnant", "jittery", "nervous", "kid", "kids", "child", "children"),
        *("sleeping", "sleeps", "slept", "nights", "midnight"),
    }
)
_GREETING: Final = re.compile(r"\bgood (?:evening|night)\b", re.I)  # which speaks of no night
# The words whose misspelling is common, or would turn a denial around.
_SPELLED: Final = (
    *("coffee", "strong", "sweet", "medium", "caffeine", "decaf", "sugar", "pastry", "snack"),
    *("beans", "dairy", "without", "nothing", "milk", "allergic", "allergy", "intolerant"),
    *("intolerance", "stomach", "pregnant", "lactose"),
)

# The other spellings of a plain denial, each written as the one that the lists below know. A "0",
# an "out" and an "off" are only read beside a word for milk or caffeine, or a list that holds one,
# so they change no quantity, no price and no "to take out".
_THING: Final = "(?:oat )?(?:{})".format(
    "|".join([*_WORDS["milk", "yes"].split(), *_WORDS["caffeine", "yes"].split(), "oatmilk", "oat"])
)
_SOME: Final = r"(?:(?:the|any|all|my|your|that|this|added|whole|regular|normal|cows?|cow's) )*"
# "The sugar and milk": a list of what is left out, with milk or caffeine somewhere in it.
_SUGAR: Final = "(?:sugar|sweetener|syrup|honey)"
_THEN: Final = "(?:,| and| or|, and|, or| &) "
_LIST: Final = (
    rf"(?:{_SOME}{_SUGAR}{_THEN})*{_SOME}{_THING}(?:{_THEN}{_SOME}(?:{_THING}|{_SUGAR}))*"
)
_LEAVE: Final = (
    r"\b(?:leave|leaving|take|taking|keep|keeping|hold|holding|skip|skipping|cut|cutting)"
)
_SPELLINGS: Final = (
    (re.compile(r"[^\S\n]+"), " "),
    (re.compile(r"\bw/ ?o(?:ut)?\b|\bwith[ -]out\b|\bsans\b"), "without"),
    (
        re.compile(r"\b(do|does|did|is|are|was|were|could|would|should|must|have|has|had)not\b"),
        r"\1 not",
    ),
    (re.compile(rf"(?<![\d.,$])\b(?:0 ?%?|zero|nil) (?={_SOME}{_THING}\b)"), "no "),
    (re.compile(rf"\bno(?={_SOME}{_THING}\b)"), "no "),
    (re.compile(rf"\b({_THING})(?:(?: ?- ?)?free|-?less)\b"), r"\1 free"),
    (re.compile(rf"\b({_THING}) (?:left|taken|kept|cut|held) (?:out|off)\b"), r"\1 free"),
    (re.compile(rf"{_LEAVE} ({_LIST}) (?:out|off)\b"), r"avoid \1"),
    (re.compile(rf"{_LEAVE} (?:out|off) (?={_LIST}\b)"), "avoid "),
    (
        re.compile(rf"\b({'|'.join(sorted(OTHER_MILKS))})(?:'?s)?[ -]?(?:based[ -])?milk\b"),
        r"\1 milk",
    ),
    (re.compile(r"\bplant[ -]?based\b"), "vegan"),
)
# "Milk? Keep it out": only for a text that names milk or caffeine.
_IT_OUT: Final = re.compile(rf"{_LEAVE} (it|them) (?:out|off)\b")
_WRITTEN: Final = (
    (re.compile(r"n't\b"), " not"),
    (re.compile(r"\bw/"), "with "),
    (re.compile(r"(?<=\w)-(?=\w)"), " "),
    # The one double denial that is a wish: "I can't start the day without caffeine".
    (
        re.compile(
            r"\b(?:ca not|cannot|cant) (?:do|live|start|begin|survive|function)"
            r"(?: (?:a|the|my|day|morning))* without\b"
        ),
        "with",
    ),
    (re.compile(r"\b(?:instead of|rather than|(?:any|every)thing but)\b"), "not"),
    (re.compile(r"\b(?:other than|apart from|aside from)\b"), "not"),
    (re.compile(r"\b(?:g[ai]ven?|giving) up\b|\b(?:cut|cutting|leave|leaving) out\b"), "without"),
    (re.compile(r"\baway from\b|\bdone with\b"), "without"),
    (re.compile(r"\bas little\b"), "less"),
)
_TOKEN: Final = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?|\d+|[^\w\s]|\n")

# --- A denial of milk or caffeine -----------------------------------------------------------------

# With one of these anywhere in a text, milk or caffeine in it needs a plain form to be wanted.
# A stray "t" is the end of a "can t".
_REFUSING: Final = _NEGATORS | {
    *("nor", "nope", "nah", "t", "unable", "cannt", "couldnt", "wouldnt", "didnt", "arent"),
    *("wasnt", "werent", "havent", "hasnt", "hadnt", "aint", "mustnt", "refrain", "abstain"),
    *("hates", "hated", "detest", "despise", "loathe", "disgusting", "gross", "yuck", "skipping"),
    *("cut", "cutting", "reduce", "reducing", "limit", "limiting", "fewer", "minimal", "ditch"),
    *("ban", "banned", "forbidden", "prohibited", "removed", "excluded", "excludes", "avoids"),
    *("avoided", "quitting", "stopping", "refuses", "clear", "away", "against", "enough"),
    *("already", "alternative", "alternatives", "substitute", "substitutes", "replace"),
    *("replacement", "aviod", "harmful", "worried", "wary", "careful", "beware", "unless"),
    *("ew", "eww", "pass", "passed", "reject", "rejects", "die", "kills", "swore"),
}
# Those of them that are often said of something else: "leave room for milk", "off to work".
_SOFT: Final = frozenset({"leave", "hold", "off", "stop", "enough", "already"})
_DENIED_ALONE: Final = frozenset({"caffeine", "milk"})
# How a word of health or harm begins.
_HEALTH: Final = re.compile(
    r"al+erg|intoler|sensitiv|pregnan|breastfe|naus|vomit|sick|ill(?:ness)?$|unwell|stomach|tumm"
    r"|bell(?:y|ies)$|guts?$|bowel|ibs$|crohn|co?eliac|digest|indigest|reflux|heartburn|bloat"
    r"|cramp|diarr|rash|hives|itch|migr?ain|headache|ache|anxi|jitter|nervous|palpitat|doctor"
    r"|medic|diet|condition$|react|trigger|insomnia|hurt|upset|disagree|wreck|ruin|harm|poison"
    r"|danger|trouble|afraid|scared|fear|problem|issue"
)
_VEGAN: Final = frozenset(_WORDS["milk", "no"].split())
_OATS: Final = frozenset(_WORDS["milk", "oat"].split())
_ANDS: Final = frozenset({"and", "n", "&"})
# What asks for the milk that follows, and what may stand between them.
_ASKING: Final = frozenset({"with", "some", "extra", "lot", "lots", "plenty"})
_SMALL: Final = frozenset(
    {
        *("a", "an", "any", "the", "added", "more", "real", "fresh", "hot", "warm", "steamed"),
        *("whole", "regular", "normal", "full", "fat", "cow", "cows", "cow's"),
    }
)
_NUMBERS: Final = frozenset(
    {
        *("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"),
        *("twenty", "thirty", "forty", "fifty"),
    }
)
_MONEY: Final = _LIMITS | _NUMBERS | {"more", "dollar", "dollars", "buck", "bucks", "cents"}
# With these alone beside it, a "milk" is asked for. Any other word could turn it around.
_PLAIN: Final = (
    MEANINGS.keys()
    | _SMALL
    | _ASKING
    | _NUMBERS
    | _DEGREES
    | _LITTLE
    | {word for each in MENU.values() for name in each.words for word in name.split()}
    | {
        *("i", "we", "i'd", "i'll", "i'm", "it", "is", "it's", "that", "that's", "this", "s", "am"),
        *("me", "us", "my", "our", "for", "of", "in", "to", "on", "also", "but", "do", "you"),
        *("would", "could", "can", "may", "might", "will", "want", "like", "love", "need"),
        *("have", "take", "give", "make", "made", "please", "thanks", "hi", "hello", "good"),
        *("something", "anything", "drink", "drinks", "cup", "mug", "glass", "splash", "drop"),
        *("dash", "nice", "big", "large", "small", "today", "now", "kid", "kids", "then", "maybe"),
        *("get", "bring", "looking", "just", "really", "bag", "strength", "first", "second"),
        *("third", "last", "ones", "both", "all", "them", "each"),
    }
)
# After "not", these say that the customer has not decided.
_UNDECIDED: Final = frozenset({"sure", "idea", "know"})
# After "milk", these say nothing against it: "milk for my tea".
_NOT_AGAINST: Final = frozenset(
    {
        *("for", "in", "on", "with", "to", "is", "please", "and", "or", "helps", "wakes", "gets"),
        *("so", "lets", "kick", "boost", "fix"),
    }
)
_ME: Final = frozenset({"me", "my", "us", "our", "him", "his", "her", "them"})


def _without_one_letter(word: str) -> set[str]:
    return {word[:at] + word[at + 1 :] for at in range(len(word))}


_ONE_LESS: Final = {known: _without_one_letter(known) for known in _SPELLED}


def _spelled(word: str) -> str:
    """The known word that `word` is, but for a letter too many, too few or two that changed
    places. Another letter is another word: "means" is no "beans"."""
    if word in MEANINGS or word in _REFUSING or len(word) < 4:
        return word
    shorter = _without_one_letter(word)
    for known, one_less in _ONE_LESS.items():
        swapped = word[0] == known[0] and sorted(word) == sorted(known)
        if swapped or word in one_less or known in shorter:
            return known
    return word


def spelled_out(text: str) -> str:
    """`text` in small letters, with one spelling for each plain denial of milk or caffeine: "w/out
    milk", "0 milk", "milkfree" and "take the milk out". The lists of denials are read after it."""
    text = re.sub("[\u2018\u2019`\u00b4]", "'", text.casefold())
    for form, plain in _SPELLINGS:
        text = form.sub(plain, text)
    words = [_spelled(each) for each in _TOKEN.findall(text)]
    if any(_named(words, field) for field in _DENIED_ALONE):
        text = _IT_OUT.sub(r"avoid \1", text)
    return text


def _tokens(text: str) -> list[str]:
    """The words and signs of `text`, the common short forms and misspellings written out."""
    text = spelled_out(text)
    for form, plain in _WRITTEN:
        text = form.sub(plain, text)
    return [_spelled(each) for each in _TOKEN.findall(text)]


def _clauses(tokens: Sequence[str]) -> list[list[str]]:
    """The words of a text in its parts. A comma that goes on with a list parts nothing: "no milk,
    sugar or caffeine"."""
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
    if word == "milk" and before in OTHER_MILKS | {"oat", "based"}:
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
            denial = _Denial(word)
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


# --- Milk and caffeine beside a denial ------------------------------------------------------------


def _named(tokens: Sequence[str], field: str) -> list[int]:
    """The places of the words for milk, or for caffeine."""
    values = ((field, "yes"), (field, "oat"))
    return [at for at, word in enumerate(tokens) if MEANINGS.get(word) in values]


def _refuses(tokens: Sequence[str], at: int) -> bool:
    """Whether the word at `at` is one of denial, inability, avoidance or health."""
    word = tokens[at]
    then = tokens[at + 1] if at + 1 < len(tokens) else ""
    if word == "bad":
        return then == "for"
    if word == "too":
        return then in ("much", "many")
    return word in _REFUSING or _HEALTH.match(word) is not None


def _elsewhere(tokens: Sequence[str], at: int, field: str) -> range | None:
    """The places of a denial at `at` with what it denies, when that is plainly something else than
    `field`: "not too sweet,", "sugar free", "no more than 5 dollars", "not sure,"."""
    word = tokens[at]
    if word == "free":
        fact = MEANINGS.get(tokens[at - 1], ("", "")) if at else ("", "")
        other = fact[0] == "sweetness" or fact[0] in _DENIED_ALONE - {field}
        listed = at > 1 and tokens[at - 2] in _JOINS
        return range(at - 1, at + 1) if other and not listed else None
    if word not in ("no", "not", "without", "less", "nothing"):
        return None
    end = at + 1
    while end < len(tokens) and (
        tokens[end] in _MONEY
        or tokens[end].isdecimal()
        or (tokens[end] == "." and "".join(tokens[end - 1 : end + 2 : 2]).isdecimal())
    ):
        end += 1
    if any(each in _LIMITS for each in tokens[at:end]):
        return range(at, end)
    if word == "nothing":  # "nothing sweet or creamy" goes on
        return None
    end = at + 1
    while end < len(tokens) and tokens[end] in _DEGREES | {"a", "any", "be", "added"}:
        end += 1
    target = tokens[end] if end < len(tokens) else ""
    then = tokens[end + 1] if end + 1 < len(tokens) else ""
    other = target in _UNDECIDED or (
        target in MEANINGS and MEANINGS[target][0] not in (field, "group")
    )
    ends = then in _BREAKS | _ANDS | {"", "please", "thanks"}
    ends = ends or (target == "sugar" and then == "with")
    return range(at, end + 1) if ends and other else None


def _asked_for(tokens: Sequence[str], at: int, spent: set[int]) -> bool:
    """Whether the milk or caffeine at `at` is plainly wanted: only plain words stand in its part
    of the text, and after a denial, whose places are `spent`, a "with" or a "but" starts it."""
    parts = _BREAKS | _ANDS
    start = end = at
    while start and tokens[start - 1] not in parts and start - 1 not in spent:
        start -= 1
    while end < len(tokens) and tokens[end] not in parts and end not in spent:
        end += 1
    if any(word not in _PLAIN and not word.isdecimal() for word in tokens[start:end]):
        return False
    first = min(spent, default=at) > at
    return first or tokens[start - 1] == "but" or not _ASKING.isdisjoint(tokens[start:at])


def _against(tokens: Sequence[str], at: int) -> bool:
    """Whether the milk or caffeine at `at` does something to the customer, in whatever words:
    "milk gives me wind"."""
    before = tokens[at - 1] if at else ""
    then = tokens[at + 1 : at + 5]
    asked = before in _ASKING | _LITTLE | {"of", "want", "need", "like", "love"}
    if asked or not then or then[0] in _NOT_AGAINST:
        return False
    until = next((place for place, word in enumerate(then) if word in _BREAKS), len(then))
    return not _ME.isdisjoint(then[:until])


def _dairy_near(tokens: Sequence[str], at: int) -> bool:
    """Whether the denial at `at` stands beside milk that is not oat milk, in its own part."""
    for step in (1, -1):
        for place in range(at + step, at + 5 * step, step):
            if not 0 <= place < len(tokens) or tokens[place] in _BREAKS:
                break
            cows = MEANINGS.get(tokens[place]) == ("milk", "yes")
            if cows and tokens[place - 1 : place] not in (["oat"], ["oats"]):
                return True
    return False


def _oat_stands(tokens: Sequence[str], refusing: Sequence[int]) -> bool:
    """Whether the oat milk of a text is wanted beside these denials: each is of other milk, and
    the oat milk is not one more thing in its list."""
    if not all(_dairy_near(tokens, at) and tokens[at - 1 : at] != ["or"] for at in refusing):
        return False
    for at, word in enumerate(tokens):
        if word not in _OATS or not any(each < at for each in refusing):
            continue
        before = tokens[at - 1]
        after = tokens[at + 1 + (tokens[at + 1 : at + 2] == ["milk"]) :][:1]
        list_goes_on = after in (["and"], ["or"], ["nor"], [","])
        cows = MEANINGS.get(tokens[at - 2]) == ("milk", "yes") if at > 1 else False
        if before in _ANDS | {"or", "nor"} or (before == "," and (list_goes_on or not cows)):
            return False
    return True


def _judged(tokens: Sequence[str], field: str, values: set[str]) -> set[str]:
    """The `values` that were read for caffeine or milk, held to the rule that needs no grammar:
    beside a word of denial, inability, avoidance or health only a plain form keeps the wish.

    All else is "no". That is the safe reading, and it is seen: it stands on the page as a label.
    """
    named = _named(tokens, field)
    if not named:
        return values
    refusing = [at for at in range(len(tokens)) if _refuses(tokens, at)]
    spent: set[int] = set()
    for at in list(refusing):
        places = _elsewhere(tokens, at, field)
        if places is not None:
            spent |= {*places}
            refusing.remove(at)
    if "oat" in values:
        return {"oat"} if _oat_stands(tokens, refusing) else {"no"}
    if refusing:
        return {"no"}
    if values == {"yes"}:
        plain = all(_asked_for(tokens, at, spent) for at in named) if spent else True
        if not plain or any(_against(tokens, at) for at in named):
            return {"no"}
    return values


def refusal(text: str) -> str:
    """How `text` denies milk, for the lines of an order:

    - "": it does not, or it only asks for a milk;
    - `plain`: each denial is a "no" or "without" right before its milk, so its place tells which
      product it is said of;
    - `far`: in any other words, as "I'm allergic to milk", so it is said of every drink;
    - `doubt`: a word of denial is there, but the text may well want the milk.
    """
    tokens = _tokens(text)
    values = read(text).get("milk", set())
    if not _VEGAN.isdisjoint(tokens):
        return "far"
    named = _named(tokens, "milk")
    refusing = [
        at
        for at in range(len(tokens))
        if _refuses(tokens, at) and _elsewhere(tokens, at, "milk") is None
    ]
    if not named or values <= {"yes"}:
        return ""
    if not refusing:
        # "Milk gives me wind" is a denial, and so is the milk of "no sugar, milk". "Soy" is none.
        if values == {"oat"} or all(tokens[at - 1] in OTHER_MILKS for at in named if at):
            return ""
        against = any(_against(tokens, at) for at in named)
        return "far" if against or "yes" not in _values(tokens, "milk") else "doubt"
    if _each_beside_its_milk(tokens, named, refusing):
        return "plain"
    if any(_HEALTH.match(tokens[at]) for at in refusing):
        return "far"
    soft = all(tokens[at] in _SOFT for at in refusing) and "yes" in _values(tokens, "milk")
    return "doubt" if soft or _apart(tokens, named, refusing) else "far"


def _each_beside_its_milk(
    tokens: Sequence[str], named: Sequence[int], refusing: Sequence[int]
) -> bool:
    """Whether each denial is a "no" or "without" right before a milk, and each milk has one or is
    asked for."""
    denied = set()
    for at in named:
        start = at
        while start and tokens[start - 1] in _SMALL | _OATS | {"dairy"}:
            start -= 1
        before = tokens[start - 1] if start else ""
        if tokens[at] not in _OATS | {"milk", "dairy"}:
            return False
        if before in ("no", "without"):
            denied.add(start - 1)
        elif before not in _ASKING and not (tokens[at] in _OATS or tokens[at - 1] in _OATS):
            return False
    return denied == set(refusing)


def _apart(tokens: Sequence[str], named: Sequence[int], refusing: Sequence[int]) -> bool:
    """Whether a milk that is asked for stands before each denial or in another part of the text:
    "with milk and no rush"."""
    for at in named:
        start = at
        while start and tokens[start - 1] in _SMALL:
            start -= 1
        if tokens[max(start - 1, 0) : start] and tokens[start - 1] in _ASKING:
            parts = [place for place, word in enumerate(tokens) if word in _BREAKS]
            if all(at < each or any(each < p < at for p in parts) for each in refusing):
                return True
    return False


# --- A whole text ---------------------------------------------------------------------------------


def _narrowed(values: set[str]) -> set[str]:
    """Without the wider of two values that go together: oat milk is milk, and a little sweet is
    sweet."""
    for special, wide in (("oat", "yes"), ("little", "sweet")):
        if special in values:
            values = values - {wide}
    return values


def _values(tokens: Sequence[str], field: str) -> set[str]:
    """What the grammar alone reads of a field, before `_judged`."""
    return {value for each in _clauses(tokens) for (name, value), _ in _part(each) if name == field}


def read(text: str) -> dict[str, set[str]]:
    """What the words of `text` say of each field of a wish. Two values of a field are both given,
    but of caffeine and milk a denial wins."""
    tokens = _tokens(text)
    clauses = _clauses(tokens)
    found: dict[str, set[str]] = {}
    groups: dict[bool, set[str]] = {True: set(), False: set()}
    for clause in clauses:
        for (field, value), wanted in _part(clause):
            if field == "group":
                groups[wanted].add(value)
            else:
                found.setdefault(field, set()).add(value)
    for field in _DENIED_ALONE:
        values = found.get(field, set())
        if "no" in values:
            values = values & {"no", "oat"}
        if "oat" in values:
            values = {"oat"}
        values = _judged(tokens, field, values)
        if values:
            found[field] = values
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
      understood it, and its keywords count, but for caffeine and milk: a "hello" refuses neither
      (#299). And "no caffeine" counts when the text speaks of the night. Neither ever adds
      caffeine or milk.
    """
    said, asked = read(text), _asked(keywords)
    silent = not said and not priced
    night = not _NIGHT.isdisjoint(_tokens(_GREETING.sub(" ", text)))
    found = {}
    for field in VALUES:
        values, given = said.get(field, set()), asked.get(field, set())
        if not values:
            if field == "caffeine" and night:
                values = given & {"no"}
            elif silent and field not in ("caffeine", "milk"):
                values = given
        elif field in ("caffeine", "milk") and given == {"no"} and values == {"yes"}:
            values = given
        elif len(values) > 1:
            values = values & given
        if len(values) == 1:
            found[field] = min(values)
    return found
