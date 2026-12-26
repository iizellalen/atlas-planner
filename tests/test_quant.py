"""Daily quant rep: exact answers (checked by brute force), answer reading, spaced repetition, one rep a day."""

from __future__ import annotations

import json
import re
import threading
from datetime import date, datetime, timedelta
from fractions import Fraction as F
from itertools import combinations, permutations, product

import pytest
from sqlalchemy import select

from planner import cli, settings
from planner.db import session_scope
from planner.engine import quant_bank as bank
from planner.models import Block, QuantRep
from planner.services import quant
from planner.timeutil import UTC, today

from tests.test_web import client, demo_db  # noqa: F401  (fixtures)

DAY = date(2026, 12, 21)  # a Monday
KEYS = [f"{g.name}:{lv}" for g in bank.GENS.values() for lv in g.levels]
D6 = range(1, 7)


def noon(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, 11, tzinfo=UTC)


# ---------------------------------------------------------------- the same answers, computed another way
def share(cases, good) -> F:
    cases = list(cases)
    return F(sum(1 for c in cases if good(c)), len(cases))


def solve(eqs: list[list[F]]) -> list[F]:
    """Gauss-Jordan on exact rows [a1 … an | b]."""
    n = len(eqs)
    m = [[F(x) for x in row] for row in eqs]
    for i in range(n):
        j = next(k for k in range(i, n) if m[k][i])
        m[i], m[j] = m[j], m[i]
        m[i] = [x / m[i][i] for x in m[i]]
        for k in range(n):
            if k != i:
                m[k] = [x - m[k][i] * y for x, y in zip(m[k], m[i])]
    return [row[-1] for row in m]


def grid(a, b) -> int:
    return 1 if not a or not b else grid(a - 1, b) + grid(a, b - 1)


def b_two_cards(p):
    deck = [(rank, suit) for rank in range(13) for suit in range(4)]  # suits 0-1 red, 0 = hearts
    good = {"two hearts": lambda a, b: a[1] == b[1] == 0, "two aces": lambda a, b: a[0] == b[0] == 0,
            "two red cards": lambda a, b: a[1] < 2 and b[1] < 2, "a pair (same rank)": lambda a, b: a[0] == b[0],
            "the same suit": lambda a, b: a[1] == b[1],
            "one red and one black card": lambda a, b: (a[1] < 2) != (b[1] < 2)}
    return share(combinations(deck, 2), lambda c: good[p["kind"]](*c))


def b_urn(p):
    balls = ["r"] * p["red"] + ["b"] * p["blue"]
    seen = (lambda c: c[0] == "r") if p["given"] == "first" else (lambda c: "r" in c)
    return share([c for c in permutations(balls, 2) if seen(c)], lambda c: c == ("r", "r"))


def b_pattern(p):
    word, n = p["word"], len(p["word"])
    rows = []
    for have in range(n):  # E(have) = 1 + mean of E(after H), E(after T); E(n) = 0
        row = [F(0)] * n + [F(1)]
        row[have] += 1
        for c in "HT":
            text = word[:have] + c
            nxt = max(k for k in range(n + 1) if text.endswith(word[:k]))
            if nxt < n:
                row[nxt] -= F(1, 2)
        rows.append(row)
    return solve(rows)[0]


def b_ruin(p):
    n, up = p["top"] - 1, p["p"]
    rows = []
    for i in range(1, n + 1):
        row = [F(0)] * (n + 1)
        row[i - 1] = F(1)
        if i > 1:
            row[i - 2] = up - 1
        if i < n:
            row[i] = -up
        else:
            row[n] = up
        rows.append(row)
    return solve(rows)[p["i"] - 1]


def b_collect(p):
    n = p["n"]  # E(have) = 1 + have/n E(have) + (n-have)/n E(have+1)
    e = F(0)
    for have in reversed(range(n)):
        e = (1 + F(n - have, n) * e) / (1 - F(have, n))
    return e


def b_next(p):
    if p["kind"] == "gaps":
        x = p["a"] + sum(p["d"] + i * p["dd"] for i in range(5))
    elif p["kind"] == "linear":
        x = p["a"]
        for _ in range(5):
            x = p["m"] * x + p["c"]
    else:
        x, y = p["b"], p["a"]
        for _ in range(4):
            x, y = x + p["m"] * y, x
    return x


def b_reroll(p):
    best = F(0)  # best fixed set of "keep if ≥ t" thresholds, tried one by one
    for ts in product(range(1, p["n"] + 1), repeat=p["extra"]):
        v = F(p["n"] + 1, 2)
        for t in ts:
            v = sum(F(k) if k >= t else v for k in range(1, p["n"] + 1)) / p["n"]
        best = max(best, v)
    return best


def b_infinite(p):
    total = sum((F(p["a"]) * p["x"] ** i if not p["weighted"] else (i + 1) * p["x"] ** (i + 1)) for i in range(150))
    return total  # close enough: compared with a tolerance


def b_bayes(p):
    trades = [(bad, alarm) for bad, n, hit in ((1, p["prior"], p["sens"]), (0, 100 - p["prior"], p["false"]))
              for alarm, m in ((1, hit), (0, 100 - hit)) for _ in range(n * m)]
    return share([t for t in trades if t[1]], lambda t: t[0])


def b_trick(p):
    cases = [(c, f) for c in range(p["n"]) for f in product("HT", repeat=p["k"])]
    heads = [c for c, f in cases if c == 0 or set(f) == {"H"}]
    return F(heads.count(0), len(heads))


def b_variance(p):
    xs = p["xs"]
    return F(sum((a - b) ** 2 for a in xs for b in xs), 2 * len(xs) ** 2)


def b_edge(p):
    rolls = list(product(D6, repeat=p["d"]))
    fair = F(sum(map(sum, rolls)), len(rolls))
    return p["n"] * (p["price"] - fair if p["side"] == "buys" else fair - p["price"])


def b_kelly(p):
    f = (p["p"] * p["b"] - 1 + p["p"]) / p["b"]  # must make the slope of p·log(1+bf) + q·log(1-f) zero
    assert p["p"] * p["b"] / (1 + p["b"] * f) == (1 - p["p"]) / (1 - f)
    return f


def b_margin(p):
    if p["level"] == 2:
        return (p["a"] + p["b"]) / (p["a"] * p["b"]) - 1
    on_a = 100 * p["b"] / (p["a"] + p["b"])
    assert on_a * p["a"] == (100 - on_a) * p["b"]
    return on_a * p["a"] - 100


BRUTE = {
    "product": lambda p: sum([p["a"]] * p["b"]),
    "percent_of": lambda p: sum(F(p["n"], 100) for _ in range(p["p"])),
    "fractions": lambda p: p["x"] - p["y"] if p["minus"] else p["x"] + p["y"],
    "recover": lambda p: F(100, 100 - p["p"]) - 1,
    "up_down": lambda p: F((100 + p["a"]) * (100 - p["b"]), 100),
    "die_mean": lambda p: F(sum(range(1, p["n"] + 1)), p["n"]),
    "die_game": lambda p: F(sum(p["win"] if x >= p["k"] else p["lose"] for x in D6), 6),
    "reroll": b_reroll,
    "highest": lambda p: F(sum(map(max, product(range(1, p["n"] + 1), repeat=p["d"]))), p["n"] ** p["d"]),
    "two_dice": lambda p: share(product(D6, D6), lambda c: sum(c) == p["s"] if p["exact"] else sum(c) >= p["s"]),
    "heads": lambda p: share(product("HT", repeat=p["n"]), lambda c: c.count("H") == p["k"]),
    "at_least_one": lambda p: share(product(D6, repeat=p["n"]), lambda c: p["face"] in c),
    "two_cards": b_two_cards,
    "weekdays": lambda p: share(product(range(7), repeat=p["k"]), lambda c: len(set(c)) < p["k"]),
    "die_hint": lambda p: share([x for x in D6 if x > p["a"]], lambda x: x % 2 == (0 if p["even"] else 1)),
    "urn": b_urn,
    "sum_known": lambda p: share([c for c in product(D6, D6) if sum(c) == p["s"]], lambda c: p["k"] in c),
    "bayes": b_bayes,
    "trick_coin": b_trick,
    "choose": lambda p: len(list(combinations(range(p["n"]), p["k"]))),
    "letters": lambda p: len(set(permutations(p["word"]))),
    "paths": lambda p: grid(p["a"], p["b"]) if not p["via"] else
    grid(*p["via"]) * grid(p["a"] - p["via"][0], p["b"] - p["via"][1]),
    "mixed_team": lambda p: len(list(
        product(combinations(range(p["m"]), p["i"]), combinations(range(p["w"]), p["j"])))),
    "even_sum": lambda p: sum(p["a"] + i * p["d"] for i in range(p["n"])),
    "next_number": b_next,
    "infinite": b_infinite,
    "new_mean": lambda p: F(p["n"] * p["m"] + p["x"], p["n"] + 1) if "x" in p else
    p["m"] + (p["n"] + 1) * (p["goal"] - p["m"]),
    "median_gap": lambda p: F(sum(p["xs"]), 5) - sorted(p["xs"])[2],
    "variance": b_variance,
    "risk_sum": lambda p: next(c for c in range(99) if c * c == p["a"] ** 2 + p["b"] ** 2) if p["sd"] else
    (p["a"] + p["b"]) ** 2 - 2 * p["a"] * p["b"] * (1 - p["rho"]),
    "implied": lambda p: 1 / p["o"],
    "edge": b_edge,
    "kelly": b_kelly,
    "margin": b_margin,
    "wait": lambda p: solve([[1 - F(p["n"] - p["k"], p["n"]), 1]])[0],
    "first_hit": lambda p: solve([[1, p["p"] - 1, p["p"]], [p["p"] - 1, 1, 0]])[0],  # my turn, their turn
    "pattern": b_pattern,
    "ruin": b_ruin,
    "collect": b_collect,
}


def test_bank_size():
    assert len(bank.GENS) >= 24 and set(BRUTE) == set(bank.GENS)
    assert {g.topic for g in bank.GENS.values()} == set(bank.TOPICS)
    for t in bank.TOPICS:
        assert all(bank.keys(t, lv) for lv in bank.LEVELS), t


@pytest.mark.parametrize("key", KEYS)
def test_answers(key):
    name, texts = key.split(":")[0], set()
    for i in range(12):
        q = bank.make(key, f"seed {i}")
        want = BRUTE[name](q.params)
        assert q.value == want or (name == "infinite" and abs(q.value - want) < F(1, 10**6)), (q, want)
        assert q.value > 0 and len(q.answer) <= 200 and len(q.question) < 400
        assert 2 <= len(q.explanation.splitlines()) <= 4 and "= ≈" not in q.explanation
        assert bank.check(q.answer, q.answer) and bank.check(q.answer, bank.decimals(q.value))
        assert q == bank.make(key, f"seed {i}")  # stable for one seed
        texts.add(q.question)
    assert len(texts) > 1  # fresh numbers


# ---------------------------------------------------------------- reading an answer
@pytest.mark.parametrize("given", ["3/8", " 3 / 8 ", "0.375", "0,375", ".375", "37.5%", "37,5 %",
                                   "+0.375", "6/16", "0.3745"])
def test_right_forms(given):
    assert bank.check("3/8", given) is True


@pytest.mark.parametrize("answer, given, ok", [
    ("3/8", "0.37", False), ("3/8", "-3/8", False), ("1/3", "0.333", True), ("1/3", "0.33", False),
    ("1250", "1250", True), ("1250", "1 250", True), ("1250", "1,250", True), ("1250", "1\u202f250", True),
    ("1250", "1250.0", True), ("1250", "1251", False), ("1250", "1,250.5", False), ("5/4", "1,250", True),
    ("2501/2", "1.250,5", True), ("3/2", "1 1/2", True), ("28", "28 €", True), ("25%", "25", True),
    ("25%", "25%", True),
    ("25%", "0.25", True), ("25%", "1/4", True), ("25%", "26", False), ("100/3%", "33.3", True),
    ("-1/2", "−0.5", True)])
def test_check(answer, given, ok):
    assert bank.check(answer, given) is ok


@pytest.mark.parametrize("given", ["", " ", "abc", "1/0", "3/", "/8", "1/2/3", "3 8", "2**3", "1e5", "1+1", "5%%", "%",
                                   "1.2.3",
                                   "٣", "²", "__import__('os')", "9" * 5000, None])
def test_unreadable(given):
    assert bank.check("3/8", given) is None


# ---------------------------------------------------------------- the day, misses, levels
def test_one_rep_a_day_and_extras(session):
    rep = quant.current(session, DAY)
    assert rep.correct is None and quant.current(session, DAY).id == rep.id
    assert quant.one_more(session, DAY).id == rep.id  # still open: no second question
    ids = {rep.id}
    for _ in range(quant.MAX_EXTRA):
        quant.answer(session, rep.id, rep.answer, now_dt=noon(DAY))
        rep = quant.one_more(session, DAY)
        ids.add(rep.id)
    quant.answer(session, rep.id, rep.answer, now_dt=noon(DAY))
    assert len(ids) == 5
    with pytest.raises(ValueError, match="enough"):
        quant.one_more(session, DAY)
    assert len({r.key for r in session.scalars(select(QuantRep))}) == 5
    assert quant.days_this_week(session, DAY) == 1


def test_a_miss_comes_back_then_retires(session):
    rep, day = quant.current(session, DAY), DAY
    key, last = rep.key, rep.question
    quant.answer(session, rep.id, "", show=True, now_dt=noon(DAY))
    assert rep.correct is False and rep.due_on == DAY + timedelta(days=1)
    for gap, nxt in ((1, 3), (3, 7), (7, 21), (21, None)):
        before = quant.current(session, day + timedelta(days=gap - 1)) if gap > 1 else None
        assert before is None or before.key != key  # not early
        day += timedelta(days=gap)
        rep = quant.current(session, day)
        assert rep.key == key and rep.question != last  # fresh numbers
        last = rep.question
        quant.answer(session, rep.id, rep.answer, now_dt=noon(day))
        assert rep.due_on == (day + timedelta(days=nxt) if nxt else None)
    assert rep.box == quant.RETIRED and not quant.stats(session, day)["coming_back"]


def test_an_unanswered_return_is_not_lost(session):
    rep = quant.current(session, DAY)
    quant.answer(session, rep.id, "", show=True, now_dt=noon(DAY))
    assert quant.current(session, DAY + timedelta(days=1)).key == rep.key  # the user skips that day
    again = quant.current(session, DAY + timedelta(days=2))
    assert again.key == rep.key
    quant.answer(session, again.id, "", show=True, now_dt=noon(DAY + timedelta(days=2)))
    assert again.box == 1 and again.due_on == DAY + timedelta(days=3)


def test_bad_input_does_not_count_and_first_answer_stays(session):
    rep = quant.current(session, DAY)
    with pytest.raises(ValueError, match="didn't count"):
        quant.answer(session, rep.id, "dunno")
    assert rep.correct is None
    quant.answer(session, rep.id, rep.answer, now_dt=noon(DAY))
    assert quant.answer(session, rep.id, "", show=True).correct is True
    with pytest.raises(ValueError, match="no quant question"):
        quant.answer(session, 5, "1")


def test_levels():
    def reps(*marks):
        return [QuantRep(topic="ev", correct=c, box=b) for c, b in marks]

    ok, miss, returned = (True, 0), (False, 1), (True, 2)
    assert quant.levels([])["ev"] == 1
    assert quant.levels(reps(ok, ok, ok))["ev"] == 2 and quant.levels(reps(ok, ok, ok))["mental"] == 1
    assert quant.levels(reps(ok, ok, returned))["ev"] == 1
    assert quant.levels(reps(*[ok] * 12))["ev"] == 3
    assert quant.levels(reps(ok, ok, ok, miss, miss))["ev"] == 1
    assert quant.levels(reps(ok, ok, ok, miss, ok, miss))["ev"] == 2
    assert quant.levels(reps(miss, miss, miss))["ev"] == 1


def test_topics_rotate(session):
    seen = [quant.current(session, DAY + timedelta(days=i)).topic for i in range(9)]
    assert set(seen) == set(bank.TOPICS)


def test_two_requests_make_one_rep(db_path):
    with session_scope(db_path):
        pass  # tables
    gate, ids, errors = threading.Barrier(6), [], []

    def view():
        try:
            with session_scope(db_path) as s:
                assert not quant.reps_of(s, DAY)
                gate.wait(10)
                ids.append(quant._create(s, DAY, 0).id)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=view) for _ in range(6)]
    [t.start() for t in threads]
    [t.join(40) for t in threads]
    with session_scope(db_path) as s:
        assert not errors and len(ids) == 6 and len(quant.reps_of(s, DAY)) == 1


# ---------------------------------------------------------------- web and CLI
def _rep(db):
    with session_scope(db) as s:
        return quant.reps_of(s, today())[-1]


def test_web_flow(client, demo_db):  # noqa: F811
    with session_scope(demo_db) as s:
        blocks = len(list(s.scalars(select(Block.id))))
    card = client.get("/quant/card").text
    rep = _rep(demo_db)
    assert "Quant rep" in card and "<html" not in card and f'value="{rep.id}"' in card
    assert rep.explanation.splitlines()[0] not in client.get("/quant").text
    r = client.post("/quant/answer", data={"id": rep.id, "answer": "<b>x</b>"},
                    headers={"referer": "http://localhost/quant"})
    assert "read “&lt;b&gt;x&lt;/b&gt;”" in r.text and _rep(demo_db).correct is None
    r = client.post("/quant/answer", data={"id": rep.id, "answer": "", "show": "1"})
    assert "Here it is." in r.text and "One more" in r.text and "It comes back tomorrow" in r.text
    assert re.search(r"done today · 1 this week", client.get("/quant/card").text)
    assert "One more" in client.post("/quant/more").text and _rep(demo_db).id == rep.id + 1
    assert "done today" in client.get("/quant/card").text  # the extra stays off the Desk
    with session_scope(demo_db) as s:
        assert len(list(s.scalars(select(Block.id)))) == blocks
    client.post("/quant/switch", data={"on": "0"})
    assert client.get("/quant/card").text == "" and "Switched off" in client.get("/quant").text
    client.post("/quant/switch", data={"on": "1"})
    assert "Switched off" not in client.get("/quant").text


def test_cli(db_path, capsys):
    def run(*argv):
        code = cli.main(["--db", str(db_path), "quant", *argv])
        return code, json.loads(capsys.readouterr().out)

    code, out = run()
    assert code == 0 and out["question"] and not {"answer", "explanation"} & set(out)
    with session_scope(db_path) as s:
        right = quant.current(s).answer
    code, out = run("answer", "what?")
    assert code == 1 and "can't read" in out["error"]
    code, out = run("answer", right)
    assert code == 0 and out["correct"] is True and out["explanation"]
    assert run("answer", "1")[0] == 1
    code, out = run("stats")
    assert out["days_this_week"] == 1 and out["right"] == 1 and len(out["topics"]) == len(bank.TOPICS)
    with session_scope(db_path) as s:
        settings.set_(s, "quant_enabled", False)
    assert run()[1] == {"ok": True, "enabled": False} and run("answer", "1")[0] == 1


def test_execute_is_a_no_op():
    assert quant.execute(1, None) is None
