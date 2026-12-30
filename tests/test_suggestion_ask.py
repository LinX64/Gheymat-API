import inspect
import json
from pathlib import Path

import pytest
import requests
from suggestion_samples import NOW, Answer, both, message, prepared, reason, view

import endpoints
import gheymat_news
import suggestion_ask as sa
import suggestion_facts
import suggestion_history
import suggestion_market
import suggestion_news
import suggestion_record
import suggestion_score
from day_record import bands_at, next_day_returns
from gheymat_forecast import quantile
from suggestion_score import RULES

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


IDS = set(DATA["facts"])


def judged(reply, ids=IDS):
    return sa.checked(reply, ids, sa.chart_numbers(DATA))


def headlines(count, text="Regulator approves new custody rules"):
    return [{"id": f"h{i}", "age": i, "text": f"{text} {i}"} for i in range(1, count + 1)]


def test_the_chart_request_is_small_and_holds_no_headline():
    assert set(DATA) == {"coin", "price", "minutes_since_price", "facts", "candles"}
    assert DATA["coin"] == "Bitcoin" and DATA["minutes_since_price"] == 15
    assert {name: len(rows) for name, rows in DATA["candles"].items()} == sa.SHOWN
    body = sa.chart_request(DATA)
    assert body["model"] == sa.MODEL == "claude-sonnet-5-6" and body["output_config"]["effort"] == "medium"
    assert body["max_tokens"] == sa.CHART_TOKENS and sa.size_of(body) <= sa.CHART_BYTES
    assert not {"temperature", "tools", "thinking", "fallbacks"} & set(body)
    with pytest.raises(ValueError):
        sa.chart_request({**DATA, "more": "x" * sa.CHART_BYTES})


def test_the_facts_have_ids_and_no_missing_values():
    facts = DATA["facts"]
    assert {"1h.ema20", "4h.rsi14", "1d.volume_ratio", "atr_day", "usual_move.median", "biggest_move.change_percent"} <= set(facts)
    assert all(value is not None for value in facts.values()) and facts["support.1"] == FACTS["levels"]["support"][0]["price"]
    assert "expected_range.low" not in sa.fact_ids({**FACTS, "expected_range": None})


def test_the_news_request_holds_no_price_and_cuts_the_oldest_headlines():
    data = sa.news_input(headlines(40, "x" * 250), [["e1", "2027-01-13", "US inflation report (CPI)"]])
    body = sa.news_request(data)
    sent = json.loads(body["messages"][0]["content"])
    assert set(sent) == {"coins", "headlines", "calendar"} and sent["coins"] == list(RULES["markets"])
    assert body["max_tokens"] == sa.NEWS_TOKENS and sa.size_of(body) <= sa.NEWS_BYTES
    assert 0 < len(sent["headlines"]) < 40 and sent["headlines"][0][0] == "h1" and sent["calendar"] == data["calendar"]
    with pytest.raises(ValueError):
        sa.news_request({**data, "headlines": [], "more": "x" * sa.NEWS_BYTES})


def test_the_schema_is_strict_everywhere():
    def visit(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False and node["required"] == list(node["properties"])
            assert not {"minimum", "maximum", "minItems", "nullable"} & set(node)
            [visit(v) for v in node.values()]
    visit(sa.CHART_SCHEMA)
    visit(sa.NEWS_SCHEMA)
    assert list(sa.NEWS_SCHEMA["properties"]) == list(RULES["markets"])


def test_an_answer_is_read_with_its_cost():
    http = Http(Answer(message(view())))
    answer = sa.ask(http, "key", {"a": 1}, 99, sa.CHART_WORST)
    assert answer["reply"]["direction"] == "up" and answer["cost"] == pytest.approx(9000 * 2e-6 + 5000 * 1e-5)
    url, sent = http.calls[0]
    assert url == endpoints.AI_MESSAGES and sent["headers"]["x-api-key"] == "key" and not sent["allow_redirects"] and sent["timeout"] == (5, 99)


def test_the_worst_prices_of_the_two_calls():
    assert sa.CHART_WORST == pytest.approx(0.115) and sa.NEWS_WORST == pytest.approx(0.13)


@pytest.mark.parametrize("answer, cost, stop", [
    (requests.Timeout(), 0.115, "Timeout"),
    (Answer({}, 529), 0.0, "status 529"),
    (Answer(ValueError()), 0.115, "unreadable"),
    (Answer([]), 0.115, "unreadable"),
    (Answer(message(view(), stop_reason="refusal")), 0.068, "refusal"),
    (Answer(message(view(), stop_reason="max_tokens")), 0.068, "max_tokens"),
    (Answer(message(view(), model="another")), 0.068, "end_turn"),
    (Answer(message(view(), usage=None)), 0.115, "end_turn"),
])
def test_a_refused_late_or_broken_answer_has_its_price(answer, cost, stop):
    got = sa.ask(Http(answer), "key", {}, 99, sa.CHART_WORST)
    assert got["cost"] == pytest.approx(cost) and got["stop"] == stop


@pytest.mark.parametrize("usage", [None, {}, {"input_tokens": 1}, {"input_tokens": "x", "output_tokens": 1}, 7])
def test_an_unknown_cost_counts_as_the_worst(usage):
    assert sa.cost_of(usage, 0.5) == 0.5


@pytest.mark.parametrize("direction", ["up", "down", "nothing"])
def test_a_good_answer_keeps_its_view(direction):
    out = judged(view(direction))
    assert out["direction"] == direction and out["strength"] == "clear" and set(out) == {"direction", "strength", "line", "reasons", "change"}


@pytest.mark.parametrize("changes, why", [
    ({"direction": "buy"}, "shape"), ({"strength": None}, "shape"), ({"reasons": None}, "reasons"),
    ({"reasons": [reason()] * 3 + [reason(against=True)]}, "reasons"),
    ({"reasons": [reason(ids=("9h.ema20",)), reason(against=True)]}, "one-sided, reason inputs"),
    ({"reasons": [reason(ids=()), reason(against=True)]}, "one-sided, reason inputs"),
    ({"reasons": [reason(ids=("atr_day",) * 9), reason(against=True)]}, "one-sided, reason inputs"),
    ({"reasons": [reason(inputs="atr_day")]}, "one-sided, reason inputs"),
    ({"reasons": ["x", reason(against=True)]}, "one-sided, reason shape"), ({"reasons": [reason(against="yes")]}, "one-sided, reason shape"),
    ({"reasons": [reason(text=both("x" * 106))]}, "one-sided, reason en length 106"), ({"reasons": [reason()]}, "one-sided"),
    ({"reasons": [reason(against=True)]}, "one-sided"), ({"reasons": []}, "one-sided"),
    ({"line": both("x" * 61)}, "line en length 61"), ({"line": both("Price can reach 987654")}, "line en number"),
    ({"line": "words"}, "line shape"), ({"line": both("")}, "line en wording"),
    ({"line": both("x" * 61), "reasons": ["x"], "change": "words"}, "line en length 61, change shape, reason shape"),
    ({"change": both("Fine", "قیمت به ۹۸۷۶۵۴ می‌رسد")}, "change fa number"), ({"change": both("This is a guaranteed gain")}, "change en promise"),
    ({"change": both("Fine", "سود تضمین شده است")}, "change fa promise"), ({"change": both("Fine", "only Latin words")}, "change fa wording"),
])
def test_an_answer_that_breaks_a_rule_fails(changes, why):
    assert judged(view(**changes)) == {"failed": why}


def test_texts_up_to_the_accepted_length_are_kept_in_both_languages():
    texts = {name: both(("price " * 40)[:limit - 1] + "x", ("قیمت " * 50)[:limit - 1] + "ت") for name, limit in sa.ACCEPTED.items()}
    out = judged(view(line=texts["line"], change=texts["change"], reasons=[reason(text=texts["text"]), reason(against=True)]))
    assert out["line"] == texts["line"] and out["change"] == texts["change"] and out["reasons"][0]["text"] == texts["text"]


def test_one_bad_reason_is_dropped_and_the_view_stays():
    good = [reason(), reason(against=True)]
    out = judged(view(reasons=[*good, reason(text=both("x" * 106))]))
    assert out["direction"] == "up" and out["reasons"] == good and sa.codes(out["dropped"]) == ["reason en length 106"]
    quiet = judged(view("nothing", reasons=[reason(ids=("9h.ema20",))]))
    assert quiet["reasons"] == [] and sa.codes(quiet["dropped"]) == ["reason inputs"]


def test_a_reply_that_is_no_object_fails():
    assert judged(None) == {"failed": "shape"}


def test_the_fixed_numbers_may_be_named_and_digits_of_ids_may_not():
    assert judged(view(change=both("It falls below the 50-day average in five days")))["direction"] == "up"
    data = {"price": 7.5, "minutes_since_price": 3, "facts": {"88h.ema99": 6.0}, "candles": {}}
    assert sa.chart_numbers(data) == {"7.5", "3", "6"} | sa.FIXED_NUMBERS


def test_the_age_of_a_headline_is_no_number_to_quote():
    data = {"headlines": [["h9", 37, "Fund adds 8 assets"]], "calendar": [["e3", "2027-01-13", "US jobs report"]]}
    assert sa.news_numbers(data) == {"8", "2027", "1", "13"} | sa.FIXED_NUMBERS


@pytest.mark.parametrize("found, counts", [
    (view("up", "clear"), True), (view("down", "strong"), True), (view("up", "weak"), False), (view("nothing", "strong"), False)])
def test_only_a_clear_or_strong_direction_counts(found, counts):
    assert sa.counted(found)["counts"] is counts


@pytest.mark.parametrize("bad", [reason(ids=("e1",), text=both("x" * 106)), reason(ids=("e1", "e2", "e3") * 3)])
def test_a_dropped_reason_still_counts_for_the_calendar_rule(bad):
    found = view(reasons=[reason(ids=("h1", "h2")), bad, reason(against=True, ids=("h1",))])
    kept = sa.checked(found, {"h1", "h2", "e1", "e2", "e3", "e4"}, sa.FIXED_NUMBERS)
    assert len(kept["reasons"]) == 2 and sa.counted(kept, {"h1": "A", "h2": "B"})["why"] == "calendar only"


def test_a_weak_news_view_needs_two_outlets_too():
    found = view("up", "weak", ids=("h1", "h2"))
    assert sa.counted(found, {"h1": "A", "h2": "B"}) == {**found, "counts": False}
    assert sa.counted(found, {"h1": "A", "h2": "A"})["why"] == "one outlet"


def test_news_needs_two_outlets_for_the_view():
    found = view(ids=("h1", "h2"))
    assert sa.counted(found, {"h1": "A", "h2": "B"})["counts"] is True
    assert sa.counted(found, {"h1": "A", "h2": "A"}) == {**found, "counts": False, "why": "one outlet"}
    only_against = view(reasons=[reason(ids=("h1",)), reason(against=True, ids=("h2",))])
    assert sa.counted(only_against, {"h1": "A", "h2": "B"})["why"] == "one outlet"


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
    assert sa.text_of(both(text), 140, {"1", "2", "20", "21", "100", "200000", "500"}) == "en number"


@pytest.mark.parametrize("text", ["A double top formed", "A double-bottom may form", "Support held twice", "Tested twice as support", "After the halving", "A third test", "Sales of 2 billion", "۲ میلیارد دلار", "در برابر دلار", "قصد فروش", "سی روز"])
def test_ordinary_words_are_not_loose_numbers(text):
    assert not sa.loose_number(text)


def test_changed_scoring_or_checks_need_a_new_version():
    modules = (suggestion_facts, suggestion_history, suggestion_market, suggestion_news, suggestion_record, suggestion_score, sa)
    parts = [Path(m.__file__).read_text(encoding="utf-8") for m in modules]
    parts += [inspect.getsource(f) for f in (gheymat_news.quantities, gheymat_news.valid_summary, gheymat_news.near_identical,
                                             gheymat_news.headline_tokens, quantile, bands_at, next_day_returns)]
    parts += [gheymat_news.NUMBER_WORDS, gheymat_news.MAGNITUDES, gheymat_news.UNSAFE.pattern, gheymat_news.SUMMARY_MAX]
    assert (sa.VERSION, sa.digest(parts)[:12]) == (5, "24f3437ca12e")


def test_the_record_id_follows_the_prompt_and_the_rules_and_not_the_model():
    assert len(sa.ENGINE) == 12 and sa.ENGINE == sa.digest([sa.PROMPT_ID, sa.rules_id()])[:12]
    assert sa.digest({"a": 1, "b": 2}) == sa.digest({"b": 2, "a": 1})
