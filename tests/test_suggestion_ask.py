import inspect
import json
from pathlib import Path

import pytest
import requests
from suggestion_samples import NOW, Answer, both, message, none_reply, prepared, reason, reply_for

import endpoints
import gheymat_news
import suggestion_ask as sa
import suggestion_facts
import suggestion_history
import suggestion_market
import suggestion_record
import suggestion_score
from day_record import bands_at, next_day_returns
from gheymat_forecast import quantile
from suggestion_score import HOUR, RULES, whole_hour

FOUND, FACTS, DATA = prepared()
MADE = NOW + 60


class Http:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def judged(reply, market="btc"):
    return sa.checked(market, {"reply": reply, "stop": "end_turn"}, DATA, FACTS, MADE)


def test_the_request_is_small_dated_and_has_no_answer_in_it():
    news = [{"seen": NOW - i * HOUR, "category": "fx", "text": f"line {i}"} for i in range(60)][::-1]
    data = sa.input_for("btc", FOUND, FACTS, [*news, {"seen": NOW + 1, "category": "fx", "text": "later"}], NOW)
    assert len(data["headlines"]) == sa.NEWS_LINES and data["headlines"][-1] == [0, "fx", "line 0"]
    assert data["market"] == "Bitcoin" and data["minutes_since_price"] == 15
    assert {name: len(rows) for name, rows in data["candles"].items()} == sa.SHOWN
    body = sa.request_body(data)
    assert body["model"] == sa.MODEL and body["output_config"]["effort"] == sa.EFFORT
    assert not {"temperature", "tools", "thinking", "fallbacks"} & set(body)


def test_long_headlines_are_cut_from_the_oldest():
    lines = [[1, "fx", f"{i} " + "x" * 2000] for i in range(30)]
    sent = json.loads(sa.request_body({**DATA, "headlines": lines})["messages"][0]["content"])["headlines"]
    assert 0 < len(sent) < 30 and sent[-1] == lines[-1]
    with pytest.raises(ValueError):
        sa.request_body({**DATA, "headlines": [], "more": "x" * sa.MAX_BYTES})


def test_the_schema_is_strict_everywhere():
    def visit(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False and node["required"] == list(node["properties"])
            assert not {"minimum", "maximum", "minItems", "nullable"} & set(node)
            [visit(v) for v in node.values()]
    visit(sa.SCHEMA)


def test_an_answer_is_read_with_its_cost():
    http = Http(Answer(message(none_reply())))
    answer = sa.ask(http, "key", {"a": 1}, 99)
    assert answer["reply"]["direction"] == "none" and answer["cost"] == pytest.approx(9000 * 4e-6 + 5000 * 2e-5)
    url, sent = http.calls[0]
    assert url == endpoints.AI_MESSAGES and sent["headers"]["x-api-key"] == "key" and not sent["allow_redirects"] and sent["timeout"] == (5, 99)


@pytest.mark.parametrize("answer, cost, stop", [
    (requests.Timeout(), sa.WORST_USD, "Timeout"),
    (Answer({}, 529), 0.0, "status 529"),
    (Answer(ValueError()), sa.WORST_USD, "unreadable"),
    (Answer([]), sa.WORST_USD, "unreadable"),
    (Answer(message(none_reply(), stop_reason="refusal")), 0.136, "refusal"),
    (Answer(message(none_reply(), stop_reason="max_tokens")), 0.136, "max_tokens"),
    (Answer(message(none_reply(), stop_reason="schema_enforcement_failed")), 0.136, "schema_enforcement_failed"),
    (Answer(message(none_reply(), model="another")), 0.136, "end_turn"),
    (Answer(message(none_reply(), usage=None)), sa.WORST_USD, "end_turn"),
])
def test_a_refused_late_or_broken_answer_is_no_suggestion(answer, cost, stop):
    got = sa.ask(Http(answer), "key", {}, 99)
    assert got["cost"] == pytest.approx(cost) and got["stop"] == stop
    if stop != "end_turn" or got["reply"] is None:
        assert sa.checked("btc", got, DATA, FACTS, MADE) == {"outcome": "no answer", "why": stop}


@pytest.mark.parametrize("usage", [None, {}, {"input_tokens": 1}, {"input_tokens": "x", "output_tokens": 1}, 7])
def test_an_unknown_cost_counts_as_the_worst(usage):
    assert sa.cost_of(usage) == sa.WORST_USD


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_a_good_answer_becomes_an_idea(side):
    out = judged(reply_for(FACTS, side))
    assert out["outcome"] == "idea" and out["said"] == "medium"
    idea = out["idea"]
    assert idea["side"] == side and idea["price"] == FACTS["price"] and idea["made"] == MADE
    assert idea["until"] == whole_hour(MADE + 72 * HOUR)
    assert len(out["reasons"]) == 2


def test_none_is_a_normal_answer():
    price, size = FACTS["price"], FACTS["atr_day"]
    out = judged(none_reply(buy_above=price + size, sell_below=price - 9 * size))
    assert out["outcome"] == "none" and "idea" not in out
    assert out["buy_above"] == round(price + size, FACTS["decimals"]) and out["sell_below"] is None


def at(steps):
    return round(FACTS["price"] + steps * FACTS["atr_day"], FACTS["decimals"])


@pytest.mark.parametrize("changes, why", [
    ({"direction": "hold"}, "shape"), ({"confidence": None}, "shape"),
    ({"targets": []}, "levels missing"), ({"targets": [at(3), at(4), at(5), at(5.5)]}, "levels missing"),
    ({"entry_low": None}, "levels missing"), ({"targets": None}, "levels missing"), ({"invalidation": -5}, "levels missing"),
    ({"valid_hours": 12}, "time"), ({"valid_hours": 121}, "time"), ({"valid_hours": None}, "time"),
    ({"invalidation": at(0.5)}, "order"), ({"targets": [at(4), at(3)]}, "order"),
    ({"entry_low": at(0.2), "entry_high": at(0.4), "invalidation": at(0.05)}, "price already past a level"),
    ({"entry_low": at(-1.3), "entry_high": at(-1.2), "invalidation": at(-2.4)}, "entry too far"),
    ({"entry_low": at(-0.7)}, "zone too wide"),
    ({"invalidation": at(-0.45)}, "risk distance"), ({"invalidation": at(-3.4), "targets": [at(5.8)]}, "risk distance"),
    ({"targets": [at(3), at(6.5)]}, "target too far"), ({"targets": [at(1.4)]}, "reward too small"),
    ({"reasons": [reason()]}, "one-sided"), ({"reasons": [reason(against=True)]}, "one-sided"), ({"reasons": []}, "one-sided"),
    ({"reasons": None}, "text"), ({"reasons": [reason()] * 6}, "text"), ({"reasons": ["x"]}, "text"),
    ({"reasons": [reason(kind="moon")]}, "text"), ({"reasons": [reason(against="yes")]}, "text"),
    ({"reasons": [reason(level=12.3456)]}, "text"), ({"reasons": [reason(short=both("x" * 29))]}, "text"),
    ({"watch": both("Price can reach 987654")}, "text"), ({"watch": both("Watch it", "قیمت به ۹۸۷۶۵۴ می‌رسد")}, "text"),
    ({"change": both("This is a guaranteed gain")}, "text"), ({"change": both("Fine", "سود تضمین شده است")}, "text"),
    ({"change": both("Fine", "only Latin words")}, "text"), ({"change": "words"}, "text"),
])
def test_an_answer_that_breaks_a_rule_is_dropped(changes, why):
    out = judged(reply_for(FACTS, **changes))
    assert out == {"outcome": "dropped", "why": why}


@pytest.mark.parametrize("changes", [{"entry_low": 987654.0}, {"buy_above": 987654.0}, {"targets": [987654.0]}, {"valid_hours": 987654}])
def test_a_number_from_a_level_that_is_not_used_may_not_be_named(changes):
    out = judged(none_reply(**changes, watch=both("Price will reach 987654 soon")))
    assert out == {"outcome": "dropped", "why": "text"}


@pytest.mark.parametrize("text", [
    "You can\u2019t lose", "It is risk\u2011free", "It is sure to rise", "A sure bet", "100% safe", "No way to lose", "It cannot fail",
    "This will certainly rise", "ضمانت سود", "مطمئناً بالا می\u200cرود", "یقیناً رشد می\u200cکند", "بی\u200cشک سود دارد", "بدون شک", "۱۰۰٪ سود",
    "بدون ريسك", "قطعاً", "صد در صد", "بدون هیچ خطر", "This is a certain profit", "This trade will make money", "Profit is assured", "This cannot go wrong",
    "هیچ خطری ندارد", "این معامله ضرر ندارد", "It is bound to win", "You will profit", "Not cheap, but guaranteed", "There is no doubt it will rise",
    "Without a doubt it rises", "It will rise for sure", "Profit with no risk is guaranteed",
    "A gain with no risk is certain", "شکی در سود قطعی نیست", "شکی نیست که بالا می\u200cرود", "It is not certain, but you cannot lose"])
def test_a_promise_is_found_in_every_spelling(text):
    assert sa.promises(text)


@pytest.mark.parametrize("text", ["It is not certain", "Below a certain level", "The trend is uncertain", "Not sure to hold",
                                  "روند هنوز روشن نیست", "خطر افت هست", "It is not guaranteed", "There is no guarantee",
                                  "Nothing is certain", "A gain is never assured", "This is not without risk", "هیچ تضمینی نیست",
                                  "روند هنوز قطعی نیست", "این بازار حد ضرر ندارد", "This cannot guarantee a rise",
                                  "No gain is guaranteed", "No outcome is certain", "رشد را تضمین نمی\u200cکند", "شرکت پزشکی",
                                  "Nobody knows for sure", "It is not known for sure"])
def test_careful_words_are_allowed(text):
    assert not sa.promises(text)


@pytest.mark.parametrize("text", [
    "Up a hundred percent", "It could double", "It lost ½ of it", "It lost half", "A move of twenty-one", "دویست هزار دلار", "هزاران دلار",
    "پانصد دلار", "بیست و یک روز", "دو برابر شد", "It fell by a third", "A tenth of the move", "نیم درصد", "یک سوم", "Two-thirds of the move",
    "Volume is twice its average"])
def test_a_number_written_as_a_word_or_a_fraction_is_found(text):
    assert sa.loose_number(text)
    assert sa.text_of(both(text), 140, {"1", "2", "20", "21", "100", "200000", "500"}) is None


@pytest.mark.parametrize("text", ["A double top formed", "A double-bottom may form", "Support held twice", "Tested twice as support", "After the halving", "A third test", "Sales of 2 billion", "۲ میلیارد دلار", "در برابر دلار", "قصد فروش", "سی روز"])
def test_ordinary_words_are_not_loose_numbers(text):
    assert not sa.loose_number(text)


def test_the_age_of_a_headline_is_no_number_to_quote():
    data = {"price": 5.5, "headlines": [[37, "gold", "Gold gains 4%"]]}
    reply = {"reasons": [], "change": both("Up 4% now"), "watch": both("Watch 5.5")}
    assert sa.words(reply, data, 2, [])
    assert sa.words({**reply, "watch": both("Up 37%")}, data, 2, []) is None


def test_changed_scoring_or_checks_need_a_new_version():
    modules = (suggestion_facts, suggestion_history, suggestion_market, suggestion_record, suggestion_score, sa)
    parts = [Path(m.__file__).read_text(encoding="utf-8") for m in modules]
    parts += [inspect.getsource(f) for f in (gheymat_news.quantities, gheymat_news.valid_summary, quantile, bands_at, next_day_returns)]
    parts += [gheymat_news.NUMBER_WORDS, gheymat_news.MAGNITUDES, gheymat_news.UNSAFE.pattern, gheymat_news.SUMMARY_MAX]
    assert (sa.VERSION, sa.digest(parts)[:12]) == (1, "560071ac1d49")


def test_numbers_from_the_input_or_the_own_levels_may_be_used():
    level = FACTS["levels"]["support"][0]["price"]
    reply = reply_for(FACTS)
    reply["reasons"][0] |= {"level": level, "detail": both(f"Price turned at {level} before")}
    reply["watch"] = both(f"A close above {reply['entry_high']}")
    out = judged(reply)
    assert out["outcome"] == "idea" and out["reasons"][0]["level"] == level


def test_a_new_market_needs_only_its_costs(monkeypatch):
    monkeypatch.setitem(RULES["costs_by_market"], "made up", {"side": 0.2, "sell_per_day": 0.0})
    assert judged(reply_for(FACTS), "made up") == {"outcome": "dropped", "why": "reward too small"}
    monkeypatch.setitem(RULES["costs_by_market"], "made up", {"side": 0.0, "sell_per_day": 0.0})
    assert judged(reply_for(FACTS), "made up")["idea"]["market"] == "made up"


def test_the_record_id_follows_the_prompt_and_the_rules():
    assert len(sa.ENGINE) == 12 and sa.ENGINE == sa.digest([sa.MODEL, sa.PROMPT_ID, sa.rules_id()])[:12]
    assert sa.digest({"a": 1, "b": 2}) == sa.digest({"b": 2, "a": 1})
