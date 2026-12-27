import json

import pytest
from suggestion_samples import ENV, NOW, SOURCES, Model

import suggestion_news as sn
from suggestion_score import HOUR


def gathered(feeds, now=NOW, **settings):
    model = Model(feeds=feeds)
    model.now = now
    sources = json.dumps([{**source, **settings} for source in SOURCES])
    return sn.gather({**ENV, sn.SOURCES_ENV: sources}, lambda: model, now)


@pytest.mark.parametrize("title", ["Bitcoin slides as liquidations mount", "XRP leads losses", "Crypto market jumps 4%",
                                   "Ether price today", "قیمت بیت‌کوین امروز", "ریزش سنگین رمزارزها",
                                   "Bitcoin up 5% today", "Ether down 4% in Asia trade", "XRP spikes", "Solana tanks", "Crypto selloff deepens",
                                   "Bitcoin nears $100,000", "Ether declines", "Bitcoin trades higher", "Ether moves lower",
                                   "گرانی بیت‌کوین", "اتریوم ارزان شد",
                                   "Bitcoin reaches $120,000 for the first time", "Bitcoin plummets on tariff fears",
                                   "Ether retreats to $3,100", "Bitcoin slips as traders wait", "Ether reclaims its old zone",
                                   "Solana recovers after a calm night", "XRP crosses 3 again", "Bitcoin hovers near the zone",
                                   "Bitcoin at $95K as funds wait", "Ether trades at 3,100", "Altcoins pump overnight",
                                   "Traders dump Solana", "Cryptos slip", "Bitcoin: 120,000 dollars in sight",
                                   "XRP adds 7 percent", "بیت‌کوین به ۱۲۰ هزار دلار رسید", "بیت‌کوین رسید به سقف تازه",
                                   "Bitcoin at 95K", "Bitcoin holds 120K", "Bitcoin back at 95,000 USD", "Bitcoin adds 7 per cent", "اتریوم بالا رفت", "سولانا پایین آمد", "ریپل ریخت",
                                   "Bitcoin reaches new high", "Bitcoin reached a six-month high", "Ether reaches highest level since March",
                                   "Bitcoin crosses six figures", "Bitcoin at 95,000 as funds wait", "Bitcoins fall sharply", "Ether weakens",
                                   "Bitcoin strengthens", "Ether near a two-week low", "Solana at its lowest", "XRP at a fresh peak",
                                   "بیت‌کوین بالا می‌رود", "بیت‌کوین پایین می‌آید", "اتر ریخت", "اتر می‌ریزد"])
def test_a_price_move_title_is_dropped(title):
    assert sn.price_title(title)


@pytest.mark.parametrize("title", ["Court rules in the Ripple case", "Solana validators vote on a new fee plan",
                                   "Gold prices climb", "مراسم افتتاح صرافی رمزارز",
                                   "Crypto bill advances", "Exchange recovers stolen funds", "Ethereum developers set up a test network",
                                   "Solana firm moves near the capital",
                                   "Ripple reaches settlement with the regulator", "Ethereum developers meet at the yearly event",
                                   "رسیدگی به پرونده صرافی رمزارز", "Banks face a $2 billion fine",
                                   "High court rules on a Bitcoin custody case", "Regulator strengthens crypto rules",
                                   "Court weakens crypto ban", "Bitcoin event at 2027 summit", "Low trust in crypto exchanges",
                                   "Peak body for crypto calls for talks", "Solana network is down", "High-ranking official speaks about crypto",
                                   "قیمت بلیت تئاتر"])
def test_other_titles_are_kept(title):
    assert not sn.price_title(title)


def test_titles_are_numbered_newest_first_without_price_moves_and_copies():
    found = gathered({"one.example": [(2, "Court rules in the Ripple case"), (1, "XRP leads losses")],
                      "two.example": [(5, "Court rules in the Ripple case"), (3, "Banks publish custody terms")],
                      "state.example": [(1, "Banks publish custody terms")]})
    assert [(h["id"], h["age"], h["outlet"]) for h in found["headlines"]] == [("h1", 2, "Outlet One"), ("h2", 3, "Outlet Two")]
    assert found["dropped_price_titles"] == 1 and found["sources_answered"] == 3 and found["no_data"] is False
    assert found["headlines"][0]["at"] == NOW - 2 * HOUR and not found["headlines"][0]["state_media"]


def test_a_state_copy_gives_way_to_another_outlet():
    found = gathered({"two.example": [(3, "Banks publish custody terms")], "state.example": [(1, "Banks publish custody terms")]})
    assert [h["outlet"] for h in found["headlines"]] == ["Outlet Two"]


def test_a_busy_outlet_leaves_room_for_the_others():
    busy = [(1, f"Regulator opens office number {n} abroad") for n in range(10, 60)]
    found = gathered({"one.example": busy, "two.example": [(40, "Banks publish custody terms")]})
    assert [h["outlet"] for h in found["headlines"]] == ["Outlet One"] * 15 + ["Outlet Two"]


def test_an_outlet_can_be_limited_to_titles_that_name_a_coin():
    titles = [(1, "Chip maker starts mass production"), (2, "Court rules in the Ripple case"), (3, "XRP leads losses")]
    found = gathered({"one.example": titles}, keywords_only=True)
    assert [h["text"] for h in found["headlines"]] == ["Court rules in the Ripple case"] and found["dropped_price_titles"] == 1


def test_at_most_forty_headlines():
    found = gathered({"one.example": [(1, f"Regulator opens office number {n} abroad") for n in range(10, 60)]}, max_items=50)
    assert len(found["headlines"]) == sn.AGREEMENT["max_headlines"]


def test_no_source_and_no_fresh_headline_are_no_data():
    assert sn.gather({}, Model, NOW)["no_data"] is True
    assert gathered({"one.example": [(25, "Banks publish custody terms")]})["no_data"] is True
    assert gathered({"one.example": [(1, "XRP leads losses")]})["no_data"] is False


def test_the_calendar_reaches_two_days_back_and_seven_ahead():
    assert [line[1] for line in sn.calendar(1_800_000_900)] == sorted(line[1] for line in sn.calendar(1_800_000_900))
    lines = sn.calendar(1_799_971_200)
    assert all("2027-01-13" <= line[1] <= "2027-01-22" for line in lines) and lines[0][0] == "e1"
