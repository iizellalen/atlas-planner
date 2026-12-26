"""Quant question bank: small generators with a seeded RNG. Every answer is computed exactly (Fraction), never typed.

    make("two_dice:1", "2026-12-23|two_dice:1") -> Q(question, answer, explanation, params)

A key is "generator:level" (1 easy … 3 hard): the same key with another seed gives the same question with fresh numbers.
Answers are strings: "28", "3/8", or "25%" when the question asks for a percentage. No answer is negative.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from fractions import Fraction as F
from math import comb, factorial, prod
from typing import Callable

TOPICS = {
    "mental": "Mental maths",
    "ev": "Expected value",
    "probability": "Dice, coins, cards",
    "conditional": "Conditional probability",
    "counting": "Counting",
    "sequences": "Sequences",
    "stats": "Simple stats",
    "betting": "Bets and markets",
    "markov": "First-step analysis",
}
LEVELS = (1, 2, 3)


@dataclass
class Q:
    question: str
    value: F
    explanation: str
    params: dict = field(default_factory=dict)  # the numbers used (tests recompute the answer from them)
    percent: bool = False  # the question asks for a percentage

    @property
    def answer(self) -> str:
        return f"{self.value * 100}%" if self.percent else str(self.value)


@dataclass
class Gen:
    name: str
    topic: str
    levels: tuple[int, ...]
    title: str
    fn: Callable[[random.Random, int], Q]


GENS: dict[str, Gen] = {}


def gen(topic: str, levels: tuple[int, ...], title: str):
    def wrap(fn):
        GENS[fn.__name__] = Gen(fn.__name__, topic, levels, title, fn)
        return fn
    return wrap


def make(key: str, seed: str) -> Q:
    name, _, level = key.partition(":")
    g = GENS.get(name)
    if g is None or not level.isdigit() or int(level) not in g.levels:
        raise ValueError(f"unknown quant question {key!r}")
    q = g.fn(random.Random(seed), int(level))
    q.explanation = q.explanation.replace("= ≈", "≈")
    return q


def keys(topic: str, level: int) -> list[str]:
    return [f"{g.name}:{level}" for g in GENS.values() if g.topic == topic and level in g.levels]


def title(key: str) -> str:
    g = GENS.get(key.partition(":")[0])
    return g.title if g else key


# ---------------------------------------------------------------- numbers: write and read
def num(x: F | int) -> str:
    """A number for a text: 3, 3.5, or 1/3 when the decimals never end."""
    x = F(x)
    if x.denominator == 1:
        return str(x.numerator)
    d = decimals(x)
    return d if F(d) == x else str(x)


def decimals(x: F) -> str:
    """About 4 significant digits, no exponent."""
    x, places = F(x), 4
    while places < 12 and x and abs(x) * 10 ** (places - 3) < 1:
        places += 1
    scaled = round(abs(x) * 10**places)
    whole, rest = divmod(scaled, 10**places)
    text = f"{whole}.{rest:0{places}d}".rstrip("0").rstrip(".")
    return f"-{text}" if x < 0 else text


def pretty(answer: str) -> str:
    """The stored answer, for the user: '3/8 = 0.375', '1/3 ≈ 0.3333', '33.3333%'."""
    pct = answer.endswith("%")
    x = F(answer.rstrip("%"))
    if x.denominator == 1:
        return answer
    d = decimals(x)
    if pct:
        return f"{'' if F(d) == x else '≈ '}{d}%"
    return f"{x} {'=' if F(d) == x else '≈'} {d}"


_GROUPED = re.compile(r"[1-9][0-9]{0,2}(?:,[0-9]{3})+")
_DECIMAL = re.compile(r"[0-9]+(?:\.[0-9]*)?|\.[0-9]+")


def _numbers(t: str) -> set[F]:
    """Every sensible reading of one unsigned number: '1,250' is 1250 or 1.25."""
    if re.fullmatch(r"[0-9]{1,3}(?: [0-9]{3})+(?:[.,][0-9]+)?", t):
        t = t.replace(" ", "")
    out = set()
    if _GROUPED.fullmatch(t):
        out.add(F(t.replace(",", "")))
    if "," in t and "." in t:  # both: the last one is the decimal mark
        head, mark, tail = t.rpartition("," if t.rfind(",") > t.rfind(".") else ".")
        other = "." if mark == "," else ","
        if re.fullmatch(rf"[1-9][0-9]{{0,2}}(?:{re.escape(other)}[0-9]{{3}})+", head) and tail.isdigit():
            out.add(F(f"{head.replace(other, '')}.{tail}"))
        return out
    if t.count(",") <= 1 and _DECIMAL.fullmatch(t.replace(",", ".")):
        out.add(F(t.replace(",", ".").rstrip(".")))
    return out


def parse(text: str) -> tuple[set[F], bool]:
    """(possible values, written with %). An empty set = can't read it. Never evaluates anything."""
    t = re.sub(r"\s+", " ", str(text or "")).replace("−", "-").replace("–", "-").strip().strip("€$£").strip()
    if len(t) > 40 or not t.isascii():
        return set(), False
    pct = t.endswith("%")
    t = re.sub(r" ?/ ?", "/", t.rstrip("%").strip()) if t.count("%") <= 1 else ""
    neg = t.startswith("-")
    t = t[1:].strip() if neg else t.removeprefix("+").strip()
    mixed = re.fullmatch(r"([0-9]+) ([0-9]+)/([0-9]+)", t)
    if mixed and int(mixed[2]) < int(mixed[3]):  # 1 1/2
        out = {int(mixed[1]) + F(int(mixed[2]), int(mixed[3]))}
    elif t.count("/") == 1:
        a, b = (_numbers(p) for p in t.split("/"))
        out = {x / y for x in a for y in b if y}
    else:
        out = _numbers(t)
    return {(-x if neg else x) / (100 if pct else 1) for x in out}, pct


def check(answer: str, given: str) -> bool | None:
    """True / False, or None when `given` can't be read. Integers exact, the rest within 0.5 %."""
    values, pct = parse(given)
    if not values:
        return None
    want = F(answer.rstrip("%"))
    if answer.endswith("%"):  # "25%", "25" and "0.25" all mean 25 %
        values = {v * 100 for v in values} | (set() if pct else values)
    if want.denominator == 1:
        return want in values
    return any(abs(v - want) <= abs(want) / 200 for v in values)


def _simplest(top, bottom) -> str:
    """'2/36 = 1/18', or just '5/32' when there is nothing to simplify."""
    raw, v = f"{top}/{bottom}", str(F(top) / F(bottom))
    return raw if raw == v else f"{raw} = {v}"


# ---------------------------------------------------------------- mental maths
@gen("mental", (1, 2, 3), "Two-digit products")
def product(r, lv):
    lo, hi = {1: (11, 19), 2: (21, 59), 3: (61, 99)}[lv]
    a, b = r.randint(lo, hi), r.randint(lo, hi)
    tens, unit = b // 10 * 10, b % 10
    return Q(f"In your head: {a} × {b} = ?", F(a * b),
             f"Split one factor into tens and units.\n{a} × {tens} = {a * tens} and {a} × {unit} = {a * unit}.\n"
             f"Add them: {a * b}.", {"a": a, "b": b})


@gen("mental", (1, 2, 3), "Percentages")
def percent_of(r, lv):
    p = r.choice({1: (5, 15, 20, 25), 2: (12, 35, 45, 65), 3: (17, 23, 37, 83)}[lv])
    n = {1: 20 * r.randint(2, 20), 2: 20 * r.randint(5, 45), 3: r.randint(41, 399)}[lv]
    return Q(f"What is {p}% of {n}?", F(p * n, 100),
             f"Start from 1% (÷ 100) or 10% (÷ 10) and build up.\n1% of {n} is {num(F(n, 100))}, times {p} is "
             f"{num(F(p * n, 100))}.\nTrick: {p}% of {n} is the same as {n}% of {p}.", {"p": p, "n": n})


@gen("mental", (1, 2, 3), "Adding and subtracting fractions")
def fractions(r, lv):
    top = {1: 5, 2: 9, 3: 13}[lv]
    b, d = r.sample(range(2, top + 1), 2)
    x, y = F(r.randint(1, b - 1), b), F(r.randint(1, d - 1), d)
    minus = lv > 1 and x != y and r.random() < 0.5
    x, y = (max(x, y), min(x, y)) if minus else (x, y)
    v = x - y if minus else x + y
    den = x.denominator * y.denominator
    sign = "−" if minus else "+"
    return Q(f"{x} {sign} {y} = ? (as a fraction or a decimal)", v,
             f"Put both over the same denominator: {den} always works.\n"
             f"{x} = {x * den}/{den} and {y} = {y * den}/{den}.\n"
             f"So the result is {_simplest(v * den, den)}.", {"x": x, "y": y, "minus": minus})


@gen("mental", (2, 3), "Getting back to the start price")
def recover(r, lv):
    p = r.choice({2: (10, 20, 25, 50, 60), 3: (12, 15, 30, 35, 45)}[lv])
    v = F(p, 100 - p)
    return Q(f"A stock falls by {p}%. By what percentage must it rise to get back to its first price?", v,
             f"The rise is counted on the smaller price.\n"
             f"From 100 it falls to {100 - p}, so it needs {p} on {100 - p}.\n"
             f"{p}/{100 - p} = {pretty(f'{v * 100}%')}, more than {p}%.", {"p": p}, percent=True)


@gen("mental", (2, 3), "Up then down")
def up_down(r, lv):
    a, b = (10 * r.randint(1, 5), 10 * r.randint(1, 5)) if lv == 2 else (5 * r.randint(1, 9), 5 * r.randint(1, 9))
    v = F(100) * (1 + F(a, 100)) * (1 - F(b, 100))
    return Q(f"A stock costs €100. It goes up {a}%, then down {b}%. What does it cost now, in €?", v,
             f"Percentage moves multiply, they don't add.\n"
             f"100 × {num(1 + F(a, 100))} × {num(1 - F(b, 100))} = {num(v)}.",
             {"a": a, "b": b})


# ---------------------------------------------------------------- expected value
@gen("ev", (1,), "Average of one die")
def die_mean(r, lv):
    n = r.choice((4, 6, 8, 10, 12, 20))
    return Q(f"A fair die has {n} sides, numbered 1 to {n}. What is the average roll?", F(n + 1, 2),
             f"Every face is equally likely, so the average is halfway between the ends.\n"
             f"(1 + {n}) / 2 = {num(F(n + 1, 2))}.",
             {"n": n})


@gen("ev", (1, 2), "Value of a simple game")
def die_game(r, lv):
    k = r.randint(3, 6)
    win = 6 * r.randint(1, 5) if lv == 1 else r.randint(5, 20)
    lose = 0 if lv == 1 else r.randint(1, 4)
    p = F(7 - k, 6)
    v = p * win + (1 - p) * lose
    what = f"exactly {k}" if k == 6 else f"{k} or more"
    other = "nothing" if not lose else f"€{lose}"
    return Q(f"You roll a fair six-sided die. You get €{win} if it shows {what}, otherwise {other}. "
             "What is the game worth on average, in €?", v,
             f"Expected value = each payoff times its probability, added up.\n"
             f"P(win) = {p}, so {p} × {win} + {1 - p} × {lose} "
             f"= {num(v)}.\n"
             f"Pay less than that to play and you win in the long run.", {"k": k, "win": win, "lose": lose})


@gen("ev", (2, 3), "Roll again or keep it")
def reroll(r, lv):
    n, extra = r.choice((4, 6, 8, 10)), lv - 1
    v, steps = F(n + 1, 2), []
    steps.append(num(v))
    for _ in range(extra):
        v = sum((max(F(k), v) for k in range(1, n + 1)), F(0)) / n
        steps.append(num(v))
    again = "once" if extra == 1 else "up to twice"
    return Q(f"You roll a fair {n}-sided die and get its value in €. If you don't like the roll you may roll again, "
             f"{again}, "
             "but then the old roll is gone. Playing the best way, what is the game worth, in €?", v,
             "Work backwards: roll again only when the roll is below what the remaining game is worth.\n"
             f"Value with no re-roll left: {steps[0]}. Then, adding one re-roll at a time: {', '.join(steps[1:])}.\n"
             "Each step averages max(roll, value of going on) over the faces.", {"n": n, "extra": extra})


@gen("ev", (2, 3), "Highest of several dice")
def highest(r, lv):
    n, d = r.choice((4, 6, 8)), lv
    v = sum((F(k**d - (k - 1) ** d, n**d) * k for k in range(1, n + 1)), F(0))
    return Q(f"You roll {d} fair {n}-sided dice and keep the highest. What is its average value?", v,
             f"P(highest ≤ k) is easy: all {d} dice must be ≤ k, so (k/{n})^{d}.\n"
             f"P(highest = k) = (k^{d} − (k−1)^{d}) / {n**d}. Multiply by k and add up: {num(v)}.", {"n": n, "d": d})


# ---------------------------------------------------------------- dice, coins, cards
def _dice_ways(test) -> int:
    return sum(1 for a in range(1, 7) for b in range(1, 7) if test(a + b))


@gen("probability", (1, 2), "Sum of two dice")
def two_dice(r, lv):
    s = r.randint(3, 11)
    ways = _dice_ways(lambda t: t == s if lv == 1 else t >= s)
    what = f"exactly {s}" if lv == 1 else f"at least {s}"
    return Q(f"You roll two fair six-sided dice. What is the probability that the sum is {what}?", F(ways, 36),
             f"There are 6 × 6 = 36 equally likely pairs. Count the good ones.\n"
             f"A sum of 7 has 6 pairs, and each step away "
             f"from 7 loses one.\nHere {ways} pairs work: {_simplest(ways, 36)}.", {"s": s, "exact": lv == 1})


@gen("probability", (1, 2, 3), "Exactly k heads")
def heads(r, lv):
    n = {1: r.randint(2, 3), 2: r.randint(4, 5), 3: r.randint(6, 8)}[lv]
    k = r.randint(1, n - 1)
    v = F(comb(n, k), 2**n)
    return Q(f"You flip a fair coin {n} times. What is the probability of exactly {k} head{'s' if k > 1 else ''}?", v,
             f"All 2^{n} = {2**n} sequences are equally likely.\n"
             f"Choose which flips are heads: C({n},{k}) = {comb(n, k)}.\n"
             f"So {_simplest(comb(n, k), 2**n)}.", {"n": n, "k": k})


@gen("probability", (1, 2, 3), "At least one six")
def at_least_one(r, lv):
    n = lv + 1
    face = r.randint(1, 6)
    v = 1 - F(5, 6) ** n
    return Q(f"You roll {n} fair six-sided dice. What is the probability that at least one shows a {face}?", v,
             f"“At least one” is easier the other way round: 1 − P(none).\nP(none) = (5/6)^{n} = {F(5, 6) ** n}.\n"
             f"So 1 − {F(5, 6) ** n} = {v}.", {"n": n, "face": face})


@gen("probability", (2, 3), "Two cards")
def two_cards(r, lv):
    kind = r.choice({2: ("two hearts", "two aces", "two red cards"),
                     3: ("a pair (same rank)", "the same suit", "one red and one black card")}[lv])
    first, second, why = {
        "two hearts": (F(13, 52), F(12, 51), "13 hearts in 52 cards, then 12 left in 51."),
        "two aces": (F(4, 52), F(3, 51), "4 aces in 52 cards, then 3 left in 51."),
        "two red cards": (F(26, 52), F(25, 51), "26 red cards in 52, then 25 left in 51."),
        "a pair (same rank)": (F(1), F(3, 51), "The first card can be anything; 3 of the other 51 match its rank."),
        "the same suit": (F(1), F(12, 51), "The first card can be anything; 12 of the other 51 share its suit."),
        "one red and one black card": (F(1), F(26, 51),
                                       "The first card can be anything; 26 of the other 51 have the other colour."),
    }[kind]
    v = first * second
    return Q(f"You draw 2 cards from a normal 52-card deck, without putting the first one back. "
             f"What is the probability of getting {kind}?", v,
             f"Take the cards one by one and multiply.\n{why}\nThat gives {v}.", {"kind": kind})


@gen("probability", (3,), "Shared birthdays (by weekday)")
def weekdays(r, lv):
    k = r.randint(3, 5)
    none = F(prod(range(7, 7 - k, -1)), 7**k)
    return Q(f"{k} people were each born on a random day of the week. What is the probability that at least two share "
             "the same weekday?", 1 - none,
             f"The birthday problem: compute P(all different) and subtract it from 1.\n"
             f"All different: {' × '.join(f'{7 - i}/7' for i in range(k))} = {none}.\nSo {1 - none}.", {"k": k})


# ---------------------------------------------------------------- conditional probability
@gen("conditional", (1,), "One die, one hint")
def die_hint(r, lv):
    a, even = r.randint(1, 4), r.random() < 0.5
    left = list(range(a + 1, 7))
    good = [x for x in left if (x % 2 == 0) == even]
    word = "even" if even else "odd"
    v = F(len(good), len(left))
    return Q(f"Someone rolls a fair six-sided die and tells you it is more than {a}. "
             f"What is the probability that it is {word}?", v,
             f"A hint shrinks the list of possible cases; then count again.\n"
             f"Still possible: {', '.join(map(str, left))}. "
             f"{word.capitalize()}: {', '.join(map(str, good))}.\n"
             f"So {len(good)} out of {len(left)}.", {"a": a, "even": even})


@gen("conditional", (1, 2), "Drawing without putting back")
def urn(r, lv):
    red, blue = r.randint(3, 8), r.randint(2, 8)
    n = red + blue
    base = f"A bag holds {red} red and {blue} blue balls. You draw two without putting the first back. "
    if lv == 1:
        return Q(base + "The first one is red. What is the probability that the second is red too?", F(red - 1, n - 1),
                 f"Just update the bag after the first draw.\nLeft: {red - 1} red out of {n - 1} balls.",
                 {"red": red, "blue": blue, "given": "first"})
    same = F(red * (red - 1), 2)
    any_red = F(n * (n - 1), 2) - F(blue * (blue - 1), 2)
    return Q(base + "At least one of the two is red. What is the probability that both are red?", same / any_red,
             f"P(both | at least one) = pairs with two reds / pairs with at least one red.\nTwo reds: {same} pairs. "
             f"At least one red: {any_red} pairs.\nSo {_simplest(same, any_red)}.",
             {"red": red, "blue": blue, "given": "any"})


@gen("conditional", (2,), "Two dice, sum known")
def sum_known(r, lv):
    while True:
        s, k = r.randint(5, 9), r.randint(1, 6)
        pairs = [(a, s - a) for a in range(1, 7) if 1 <= s - a <= 6]
        good = [p for p in pairs if k in p]
        if good:
            break
    v = F(len(good), len(pairs))
    return Q(f"Two fair six-sided dice are rolled and the sum is {s}. What is the probability that at least one die "
             f"shows "
             f"a {k}?", v,
             f"Given the sum, only {len(pairs)} ordered pairs are left, all equally likely.\n"
             f"{len(good)} of them contain a {k}.\nSo {_simplest(len(good), len(pairs))}.",
             {"s": s, "k": k})


@gen("conditional", (2, 3), "A positive test (Bayes)")
def bayes(r, lv):
    prior, sens, false = (r.choice((10, 20)), r.choice((80, 90)), r.choice((10, 20))) if lv == 2 else (
        r.choice((1, 2, 5)), r.choice((90, 95, 99)), r.choice((2, 5, 10)))
    good, bad = F(prior * sens, 10000), F((100 - prior) * false, 10000)
    v = good / (good + bad)
    return Q(f"{prior}% of trades are bad. An alarm rings for {sens}% of bad trades, but also for {false}% of good "
             f"ones. "
             "It rings. What is the probability that the trade is bad?", v,
             f"Bayes: imagine 10,000 trades and count the alarms.\nBad with alarm: {good * 10000}. Good with alarm: "
             f"{bad * 10000}.\n"
             f"So {good * 10000} / {(good + bad) * 10000} = {pretty(str(v))}. When bad trades are rare, "
             "false alarms weigh a lot.", {"prior": prior, "sens": sens, "false": false})


@gen("conditional", (2, 3), "Which coin is it?")
def trick_coin(r, lv):
    n, k = (2, r.randint(1, 3)) if lv == 2 else (r.randint(3, 10), r.randint(2, 4))
    v = F(2**k, 2**k + n - 1)
    fair = "the other is fair" if n == 2 else f"the other {n - 1} are fair"
    flips = "once and see heads" if k == 1 else f"{k} times and see only heads"
    return Q(f"Of {n} coins, one has heads on both sides and {fair}. You pick one at random, flip it {flips}. "
             "What is the probability that it is the two-headed one?", v,
             f"Weigh each coin by how well it explains what you saw.\n"
             f"Two-headed: weight 1. Each fair coin: (1/2)^{k} = "
             f"{F(1, 2**k)}.\nSo 1 / (1 + {n - 1} × {F(1, 2**k)}) = {v}.", {"n": n, "k": k})


# ---------------------------------------------------------------- counting
@gen("counting", (1, 2), "Choosing a group")
def choose(r, lv):
    n, k = (r.randint(5, 12), 2) if lv == 1 else (r.randint(6, 10), r.choice((3, 4)))
    text = (f"{n} people are in a room and everyone shakes hands once with everyone else. How many "
            f"handshakes?" if lv == 1
            else f"How many different teams of {k} can you make from {n} people?")
    top = " × ".join(str(n - i) for i in range(k))
    return Q(text, F(comb(n, k)),
             f"The order inside a group doesn't matter: C({n},{k}).\nOrdered choices: {top}; each group is counted "
             f"{factorial(k)} times.\n"
             f"{prod(range(n - k + 1, n + 1))} / {factorial(k)} = {comb(n, k)}.", {"n": n, "k": k})


@gen("counting", (1, 2), "Arranging letters")
def letters(r, lv):
    word = r.choice({1: ("BET", "RISK", "MATH", "QUANT", "TRADE"),
                     2: ("COFFEE", "LEVEL", "BANANA", "POOL", "ASSET")}[lv])
    counts = [word.count(c) for c in sorted(set(word))]
    v = factorial(len(word)) // prod(factorial(c) for c in counts)
    rep = [c for c in counts if c > 1]
    return Q(f"In how many different ways can you arrange the letters of {word}?", F(v),
             f"{len(word)} letters can be ordered in {len(word)}! = {factorial(len(word))} ways.\n"
             + (f"Swapping equal letters changes nothing: divide by {' × '.join(f'{c}!' for c in rep)}.\n"
                f"That gives {v}."
                if rep else "All letters are different, so nothing is counted twice."), {"word": word})


@gen("counting", (2, 3), "Paths on a grid")
def paths(r, lv):
    a, b = (r.randint(2, 5), r.randint(2, 4)) if lv == 2 else (r.randint(4, 6), r.randint(3, 5))
    if lv == 2:
        return Q(f"You walk on a grid, only right or up. How many paths go from the corner to the point {a} right and "
                 f"{b} up?",
                 F(comb(a + b, a)),
                 f"A path is a word with {a} R's and {b} U's.\nChoose where the R's go among {a + b} steps: "
                 f"C({a + b},{a}) = {comb(a + b, a)}.", {"a": a, "b": b, "via": None})
    c, d = r.randint(1, a - 1), r.randint(1, b - 1)
    one, two = comb(c + d, c), comb(a - c + b - d, a - c)
    return Q(f"You walk on a grid, only right or up, from (0,0) to ({a},{b}). How many paths pass through ({c},{d})?",
             F(one * two),
             f"Cut the path at the point and multiply the two parts.\n"
             f"To ({c},{d}): C({c + d},{c}) = {one}. From there: "
             f"C({a - c + b - d},{a - c}) = {two}.\n{one} × {two} = {one * two}.", {"a": a, "b": b, "via": (c, d)})


@gen("counting", (3,), "Mixed teams")
def mixed_team(r, lv):
    m, w, i, j = r.randint(4, 7), r.randint(4, 7), r.randint(1, 3), r.randint(2, 3)
    return Q(f"A desk has {m} traders and {w} developers. How many teams of exactly {i} trader{'s' if i > 1 else ''} "
             f"and "
             f"{j} developers are possible?", F(comb(m, i) * comb(w, j)),
             f"Independent choices multiply.\n"
             f"Traders: C({m},{i}) = {comb(m, i)}. Developers: C({w},{j}) = {comb(w, j)}.\n"
             f"{comb(m, i)} × {comb(w, j)} = {comb(m, i) * comb(w, j)}.", {"m": m, "w": w, "i": i, "j": j})


# ---------------------------------------------------------------- sequences
@gen("sequences", (1, 2), "Sum of evenly spaced numbers")
def even_sum(r, lv):
    a, d, n = (1, 1, 10 * r.randint(2, 10)) if lv == 1 else (r.randint(2, 9), r.randint(2, 7), r.randint(10, 30))
    last = a + (n - 1) * d
    v = n * (a + last) // 2
    return Q(f"Add up {a} + {a + d} + {a + 2 * d} + … + {last} ({n} numbers, evenly spaced). What is the total?", F(v),
             f"Pair the first with the last: every pair has the same sum, {a + last}.\nTotal = number of terms × "
             f"(first + last) / 2 = {n} × {a + last} / 2 = {v}.", {"a": a, "d": d, "n": n})


@gen("sequences", (1, 2, 3), "Next number")
def next_number(r, lv):
    if lv == 1:
        a, d, dd = r.randint(1, 9), r.randint(1, 6), r.randint(1, 4)
        rule, how = (lambda x, i: x + d + i * dd), f"The gaps grow by {dd} each time"
        params = {"kind": "gaps", "a": a, "d": d, "dd": dd}
    elif lv == 2:
        a, m, c = r.randint(1, 5), r.choice((2, 3)), r.randint(1, 5)
        rule, how = (lambda x, i: m * x + c), f"Each number is {m} times the one before, plus {c}"
        params = {"kind": "linear", "a": a, "m": m, "c": c}
    else:
        a, b, m = r.randint(1, 3), r.randint(2, 5), r.choice((1, 2))
        seq = [a, b]
        for _ in range(4):
            seq.append(seq[-1] + m * seq[-2])
        how = f"Each number is the one before plus {'' if m == 1 else 'twice '}the one before that"
        params = {"kind": "two back", "a": a, "b": b, "m": m}
    if lv < 3:
        seq = [a]
        for i in range(5):
            seq.append(rule(seq[-1], i))
    gaps = ", ".join(str(y - x) for x, y in zip(seq, seq[1:]))
    return Q(f"What comes next (simplest rule)? {', '.join(map(str, seq[:-1]))}, …", F(seq[-1]),
             f"First look at the gaps, then compare each number with the one or two before it.\nGaps: {gaps}.\n"
             f"{how}, so the next is {seq[-1]}.", params)


@gen("sequences", (2, 3), "Infinite sums")
def infinite(r, lv):
    q = r.randint(2, 6)
    p = r.randint(1, q - 1) if lv == 2 else 1
    x = F(p, q)
    if lv == 2:
        a = r.randint(1, 9)
        return Q(f"A sum starts at {a} and each term is {x} of the one before, forever: {a} + {a * x} + {a * x * x} + "
                 f"… "
                 "What is the total?", a / (1 - x),
                 f"Geometric series: call the total S. Then S = {a} + {x} × S.\n"
                 f"So S = {a} / (1 − {x}) = {num(a / (1 - x))}.",
                 {"a": a, "x": x, "weighted": False})
    v = x / (1 - x) ** 2
    return Q(f"What is 1/{q} + 2/{q**2} + 3/{q**3} + 4/{q**4} + … (forever)?", v,
             f"Call it S and shift: S − S/{q} leaves 1/{q} + 1/{q**2} + 1/{q**3} + … = {F(1, q - 1)}.\n"
             f"So S × {1 - x} = {F(1, q - 1)}, and S = {num(v)}.", {"a": 1, "x": x, "weighted": True})


# ---------------------------------------------------------------- simple stats
@gen("stats", (1, 2), "A mean that moves")
def new_mean(r, lv):
    n, m = r.randint(3, 9), r.randint(8, 16)
    if lv == 1:
        x = m + (n + 1) * r.randint(1, 4)
        v = F(n * m + x, n + 1)
        return Q(f"The mean of {n} numbers is {m}. You add the number {x}. What is the new mean?", v,
                 f"Work with totals: {n} × {m} = {n * m}, plus {x} is {n * m + x}.\nDivide by {n + 1}: {num(v)}.\n"
                 f"Faster: {x} is {x - m} above the mean, shared over {n + 1} numbers.", {"n": n, "m": m, "x": x})
    goal = m + r.randint(1, 3)
    v = F((n + 1) * goal - n * m)
    return Q(f"Your mean score over {n} games is {m}. What do you need in the next game to bring it to {goal}?", v,
             f"Total needed: {n + 1} × {goal} = {(n + 1) * goal}. You have {n} × {m} = {n * m}.\n"
             f"The difference is {v}.",
             {"n": n, "m": m, "goal": goal})


@gen("stats", (1,), "Median and mean")
def median_gap(r, lv):
    xs = sorted(r.sample(range(1, 20), 5))
    xs[-1] += r.randint(5, 30)
    while sum(xs) % 5 or sum(xs) <= 5 * xs[2]:  # a whole mean, above the median
        xs[-1] += 1
    shown, v = r.sample(xs, 5), F(sum(xs), 5) - xs[2]
    return Q(f"Numbers: {', '.join(map(str, shown))}. How far above the median is the mean?", v,
             f"Sorted: {', '.join(map(str, xs))}. The median is the middle one, {xs[2]}.\nThe mean is {sum(xs)} / 5 = "
             f"{num(F(sum(xs), 5))}.\nOne big value pulls the mean up, but not the median.", {"xs": shown})


@gen("stats", (2, 3), "Variance of a short list")
def variance(r, lv):
    xs = r.sample(range(1, 12), 3 if lv == 2 else 4)
    m = F(sum(xs), len(xs))
    v = sum(((x - m) ** 2 for x in xs), F(0)) / len(xs)
    sq = F(sum(x * x for x in xs), len(xs))
    return Q(f"Each of {', '.join(map(str, xs))} is equally likely. What is the variance?", v,
             f"Variance = mean of the squares − square of the mean.\nMean: {num(m)}. Mean of the squares: {num(sq)}.\n"
             f"{num(sq)} − {num(m * m)} = {num(v)}.", {"xs": xs})


@gen("stats", (2, 3), "Risk of a sum")
def risk_sum(r, lv):
    if lv == 2:
        a, b, c = r.choice(((3, 4, 5), (6, 8, 10), (5, 12, 13), (8, 15, 17), (9, 12, 15)))
        return Q(f"Two independent positions have standard deviations €{a} and €{b}. "
                 "What is the standard deviation of the two together, in €?", F(c),
                 f"Independent: variances add, standard deviations don't.\n"
                 f"{a}² + {b}² = {a * a + b * b}, and its square root "
                 f"is {c}.\nLess than {a + b}: that is diversification.", {"a": a, "b": b, "rho": F(0), "sd": True})
    a, b, rho = r.randint(2, 6), r.randint(2, 6), r.choice((F(1, 2), F(-1, 2), F(1, 4), F(-1, 4)))
    v = a * a + b * b + 2 * rho * a * b
    return Q(f"X has standard deviation {a}, Y has {b}, and their correlation is {num(rho)}. What is the variance of "
             f"X + Y?", v,
             f"Var(X+Y) = Var X + Var Y + 2 × correlation × sd X × sd Y.\n"
             f"{a * a} + {b * b} + 2 × ({num(rho)}) × {a} × {b} = "
             f"{num(v)}.", {"a": a, "b": b, "rho": rho, "sd": False})


# ---------------------------------------------------------------- bets and markets
@gen("betting", (1,), "Odds to probability")
def implied(r, lv):
    o = r.choice((F(5, 4), F(8, 5), F(2), F(5, 2), F(4), F(5), F(8), F(10)))
    return Q(f"A bookmaker pays {num(o)} times your stake if a team wins (stake included). "
             "What chance of winning, in %, makes the bet fair?", 1 / o,
             f"Fair means the average payoff equals the stake: p × {num(o)} = 1.\n"
             f"So p = 1 / {num(o)} = {num(100 / o)}%.\n"
             "If you think the real chance is higher, the bet is good for you.", {"o": o}, percent=True)


@gen("betting", (1, 2), "Edge of a market maker")
def edge(r, lv):
    d, n = (1 if lv == 1 else r.randint(2, 4)), r.choice((10, 20, 50, 100))
    fair, half = F(7 * d, 2), F(r.randint(1, 4), 2 if lv == 1 else 4)
    side = r.choice(("buys", "sells"))
    dice = "one fair six-sided die" if d == 1 else f"the sum of {d} fair six-sided dice"
    price = f"at your ask of {num(fair + half)}" if side == "buys" else f"at your bid of {num(fair - half)}"
    return Q(f"A contract pays, in €, {dice}. You make a market, and someone {side} {n} contracts {price}. "
             "What is your expected profit, in €?", half * n,
             f"Fair value first: {num(fair)}.\n"
             f"You trade {num(half)} away from fair, on {n} contracts: {num(half * n)}.\n"
             "A market maker earns this gap on average, and carries the risk.",
             {"d": d, "n": n, "side": side, "price": fair + half if side == "buys" else fair - half})


@gen("betting", (2, 3), "How much to bet (Kelly)")
def kelly(r, lv):
    p = F(r.choice((55, 60, 65, 70, 75) if lv == 2 else (40, 45, 50, 60)), 100)
    b = 1 if lv == 2 else r.randint(2, 4)
    v = p - (1 - p) / b
    pay = "you win as much as you bet" if b == 1 else f"you win {b} times what you bet"
    return Q(f"A bet you can repeat: with probability {num(p * 100)}% {pay}, otherwise you lose the bet. "
             "What % of your money does the Kelly rule bet each time?", v,
             f"Kelly = p − (1 − p) / b, where b is the win per €1 bet.\n"
             f"{num(p)} − {num(1 - p)} / {b} = {pretty(f'{v * 100}%')}.\n"
             "It makes your money grow fastest; betting much more ruins you even with an "
             "edge.", {"p": p, "b": b}, percent=True)


@gen("betting", (2, 3), "The bookmaker's margin")
def margin(r, lv):
    pairs = ((F(3, 2), F(5, 2)), (F(8, 5), F(2)), (F(5, 4), F(4)), (F(9, 5), F(9, 5)), (F(19, 10), F(19, 10)))
    a, b = r.choice(pairs)
    v = 1 / a + 1 / b - 1
    if lv == 2:
        return Q(f"A match has two outcomes, paid {num(a)} and {num(b)} times the stake (stake included). "
                 "By how many % do the two implied probabilities add up to more than 100%?", v,
                 f"Implied probability = 1 / odds.\n1/{num(a)} + 1/{num(b)} = {pretty(str(v + 1))}.\n"
                 "The part above 100% is the bookmaker's margin.", {"a": a, "b": b, "level": 2}, percent=True)
    a, b = r.choice(((F(2), F(21, 10)), (F(3), F(8, 5)), (F(5, 2), F(9, 5)), (F(4), F(7, 5)), (F(11, 5), F(2))))
    v = 100 / (1 / a + 1 / b) - 100
    return Q(f"Two bookmakers disagree on a match with two outcomes: one pays {num(a)} on A, the other {num(b)} on B "
             f"(stake "
             "included). You split €100 so that both outcomes pay you the same. What is your sure profit, in €?", v,
             f"To get back T either way, bet T/{num(a)} on A and T/{num(b)} on B.\nTogether that is €100, so T = 100 / "
             f"(1/{num(a)} + 1/{num(b)}) = {num(v + 100)}.\nWhen the implied probabilities add up to less than 1, "
             "the profit is sure: an arbitrage.", {"a": a, "b": b, "level": 3})


# ---------------------------------------------------------------- first-step analysis
@gen("markov", (1,), "Waiting for a roll")
def wait(r, lv):
    n, k = r.choice((6, 8, 10, 12)), r.randint(1, 3)
    p = F(k, n)
    what = f"{'an' if n == 8 else 'a'} {n}" if k == 1 else f"{n - k + 1} or more"
    return Q(f"You roll a fair {n}-sided die until it shows {what}. How many rolls does it take on average?", 1 / p,
             f"First-step: you always use 1 roll, then with probability {1 - p} you start again.\nE = 1 + {1 - p} × E, "
             f"so E = 1 / ({p}) = {num(1 / p)}.", {"n": n, "k": k})


@gen("markov", (1, 2), "Who hits first?")
def first_hit(r, lv):
    k = r.choice({1: (2, 3), 2: (1, 4, 5)}[lv])
    p = F(k, 6)
    v = 1 / (2 - p)
    game = ("You and a friend take turns rolling a fair six-sided die. The first to roll "
            f"{'a 6' if k == 1 else f'{7 - k} or more'} wins.")
    return Q(f"{game} You go first. What is the probability that you win?", v,
             f"First-step: you win now with probability {p}, or both miss and you are back at the start.\n"
             f"W = {p} + {(1 - p) ** 2} × W, so W = {v}.\nGoing first is worth something.", {"p": p})


@gen("markov", (2, 3), "Waiting for a pattern")
def pattern(r, lv):
    word = r.choice(("HH", "HT", "TH", "TT") if lv == 2 else ("HHH", "HTH", "HHT", "TTH", "THT"))
    fits = [k for k in range(1, len(word) + 1) if word[:k] == word[-k:]]
    v = sum(2**k for k in fits)
    return Q(f"You flip a fair coin until you see {word} (in a row). How many flips does it take on average?", F(v),
             "Write one equation per state (how much of the pattern you already have) and solve them.\n"
             "Shortcut: add 2^k "
             f"for every length k where the pattern's start equals its end. Here k = {', '.join(map(str, fits))}: "
             f"{v}.\n"
             "Patterns that overlap themselves, like HH, take longer: a miss costs more of what you "
             "had.", {"word": word})


@gen("markov", (2, 3), "Gambler's ruin")
def ruin(r, lv):
    top = r.randint(4, 10) if lv == 2 else r.randint(3, 5)
    i = r.randint(1, top - 1)
    p = F(1, 2) if lv == 2 else r.choice((F(1, 3), F(2, 5), F(3, 5), F(2, 3)))
    x = (1 - p) / p
    v = F(i, top) if x == 1 else (1 - x**i) / (1 - x**top)
    how = (f"Fair game: your average money never changes, so P × {top} = {i}.\nP = {v}." if x == 1 else
           f"First-step: P(i) = {p} × P(i+1) + {1 - p} × P(i−1), with P(0) = 0 and P({top}) = 1.\n"
           f"With r = ({1 - p}) / ({p}) = {x}, "
           f"P = (1 − r^{i}) / (1 − r^{top}) = {v}.\nA small edge per bet becomes a big one over many bets.")
    return Q(f"You have €{i} and bet €1 at a time, winning each bet with probability {p}. You stop at €{top} or at €0. "
             f"What is the probability that you reach €{top}?", v, how, {"i": i, "top": top, "p": p})


@gen("markov", (2, 3), "Collecting them all")
def collect(r, lv):
    n = r.randint(2, 4) if lv == 2 else r.randint(5, 7)
    v = sum((F(n, k) for k in range(1, n + 1)), F(0))
    return Q(f"Each packet holds one of {n} different cards, all equally likely. How many packets do you open on "
             f"average to "
             "have them all?", v,
             f"Split it into steps: with k cards still missing, the next new one takes {n}/k packets on average.\n"
             f"{' + '.join(f'{n}/{k}' for k in range(n, 0, -1))} = {num(v)}.", {"n": n})
