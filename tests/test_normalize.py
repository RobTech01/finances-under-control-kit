"""Tests for fuck/normalize.py: payee cleanup, dedup, transfer netting.

Every row here is synthetic; builders below keep each test to the fields
that matter.
"""

import itertools
import random
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from fuck import normalize
from fuck.dialects import camt, revolut, tr
from fuck.model import Transaction

FIXTURES_DIR = Path(__file__).parent / "fixtures"
GIRO_IBAN = "DE89370400440532013000"

_ids = itertools.count()


def _tx(amount="-100.00", booked=date(2026, 6, 1), **overrides):
    fields = dict(
        source="testbank",
        account="Testbank 3000",
        booked_date=booked,
        amount_eur=None if amount is None else Decimal(amount),
        currency="EUR",
        raw_amount=amount or "",
        payee_raw="SYNTH PAYEE",
        tx_id=f"t{next(_ids):05d}",
    )
    fields.update(overrides)
    return Transaction(**fields)


def _giro(amount, booked, **overrides):
    fields = dict(source="testbank", account="Testbank 3000", account_iban=GIRO_IBAN)
    fields.update(overrides)
    return _tx(amount, booked, **fields)


def _topup(amount, booked, **overrides):
    fields = dict(source="revolut", account="Revolut Current EUR", booking_type="TOPUP")
    fields.update(overrides)
    return _tx(amount, booked, **fields)


def test_clean_payee_casefolds_and_collapses_whitespace():
    assert normalize.clean_payee("  SYNTH   Supermarkt 42 ") == "synth supermarkt 42"


def test_clean_payee_strips_trailing_card_suffix_and_dates():
    assert normalize.clean_payee("Top-Up by *0000") == "top-up by"
    assert normalize.clean_payee("STREAMFLIX ABO 12.07.2026") == "streamflix abo"
    assert normalize.clean_payee("STREAMFLIX ABO 2026-07-12 *1234") == "streamflix abo"
    assert normalize.clean_payee("SHOP 01/06/2026") == "shop"


def test_clean_payee_keeps_inner_numbers_and_empty():
    assert normalize.clean_payee("Bestellung 42 Shop") == "bestellung 42 shop"
    assert normalize.clean_payee("") == ""


def test_dedup_drops_overlapping_export_rows():
    first = revolut.parse(FIXTURES_DIR / "revolut_eur.csv").transactions
    overlap = revolut.parse(FIXTURES_DIR / "revolut_eur_window.csv").transactions
    kept = normalize.dedup(first + overlap)
    assert kept == first
    assert len(kept) == 8


def test_normalize_dedups_then_fills_payee_norm():
    a = _tx(payee_raw="Top-Up by *0000", tx_id="same")
    b = _tx(payee_raw="ignored duplicate", tx_id="same")
    (only,) = normalize.normalize([a, b])
    assert only.payee_norm == "top-up by"
    assert only.payee_raw == "Top-Up by *0000"


MON = date(2026, 6, 1)
FRI = date(2026, 6, 5)
SAT = date(2026, 6, 6)
NEXT_MON = date(2026, 6, 8)


def test_business_days_between():
    assert normalize.business_days_between(MON, MON) == 0
    assert normalize.business_days_between(MON, FRI) == 4
    assert normalize.business_days_between(FRI, MON) == 4
    assert normalize.business_days_between(MON, NEXT_MON) == 5
    assert normalize.business_days_between(FRI, NEXT_MON) == 1
    assert normalize.business_days_between(SAT, NEXT_MON) == 1


def test_net_empty_input():
    assert normalize.net([]) == normalize.Netted(flows=[], transfers=[], unmatched=[])


def test_giro_debit_pairs_with_revolut_topup():
    giro = _giro("-900.00", MON)
    top = _topup("900.00", MON)
    salary = _giro("2500.00", MON, payee_raw="ARBEITGEBER AG")
    netted = normalize.net([top, salary, giro])
    assert netted.transfers == [
        normalize.Transfer(
            route="Testbank 3000 to Revolut Current EUR", legs=(giro, top)
        )
    ]
    assert netted.flows == [salary]
    assert netted.unmatched == []


def test_window_four_business_days_pairs_five_does_not():
    giro = _giro("-100.00", MON)
    assert normalize.net([giro, _topup("100.00", FRI)]).unmatched == []
    late = _topup("100.00", NEXT_MON)
    netted = normalize.net([giro, late])
    assert netted.transfers == []
    assert netted.unmatched == [late]
    assert netted.flows == [giro]


def test_weekend_crossing_pairs():
    netted = normalize.net([_giro("-50.00", FRI), _topup("50.00", NEXT_MON)])
    assert len(netted.transfers) == 1


def test_tolerance_one_cent_inclusive():
    assert len(normalize.net([_giro("-100.00", MON), _topup("100.01", MON)]).transfers) == 1
    assert normalize.net([_giro("-100.00", MON), _topup("100.02", MON)]).transfers == []


def test_same_account_never_pairs():
    top = _topup("100.00", MON)
    refund = _topup("-100.00", MON, booking_type="CARD_PAYMENT")
    netted = normalize.net([top, refund])
    assert netted.transfers == []
    assert netted.unmatched == [top]
    assert netted.flows == [refund]


def test_two_non_candidates_never_pair():
    a = _giro("-100.00", MON)
    b = _tx("100.00", MON, account="PayPal EUR", source="paypal", booking_type="Payment Refund")
    assert normalize.net([a, b]).transfers == []


def test_zero_amount_never_pairs():
    zero = _topup("0.00", MON)
    other = _giro("0.00", MON)
    netted = normalize.net([zero, other])
    assert netted.transfers == []
    assert netted.unmatched == [zero]


def test_candidate_without_eur_amount_is_unmatched():
    usd = _tx(None, MON, source="revolut", account="Revolut Current USD",
              booking_type="TRANSFER", currency="USD")
    noise = _tx(None, MON, source="tr", account="TR DEFAULT", booking_type="INTEREST")
    netted = normalize.net([usd, noise])
    assert netted.unmatched == [usd]
    assert netted.flows == [noise]


def test_nearest_date_beats_first_fit():
    tue = date(2026, 6, 2)
    giro_mon = _giro("-100.00", MON, tx_id="a")
    giro_tue = _giro("-100.00", tue, tx_id="b")
    top_mon = _topup("100.00", MON, tx_id="c")
    top_tue = _topup("100.00", tue, tx_id="d")
    netted = normalize.net([top_tue, giro_mon, top_mon, giro_tue])
    assert [t.legs for t in netted.transfers] == [(giro_mon, top_mon), (giro_tue, top_tue)]


def test_equal_partners_break_ties_on_key():
    giro = _giro("-100.00", date(2026, 6, 3), tx_id="g")
    early = _topup("100.00", date(2026, 6, 2), tx_id="x")
    late = _topup("100.00", date(2026, 6, 4), tx_id="y")
    netted = normalize.net([late, giro, early])
    assert [t.legs for t in netted.transfers] == [(giro, early)]
    assert netted.unmatched == [late]


def test_self_iban_makes_candidate_and_confirms():
    giro = _giro("-20.00", MON)
    tr_in = _tx("20.00", MON, source="tr", account="TR DEFAULT",
                booking_type="TRANSFER_INSTANT_INBOUND", counterparty_iban=GIRO_IBAN)
    (transfer,) = normalize.net([giro, tr_in]).transfers
    assert transfer.route == "Testbank 3000 to TR DEFAULT"
    assert transfer.confirmed is True


def test_debit_leg_counterparty_iban_confirms_pair():
    # TR withdrawal to Giro: only the debit leg names the other side's IBAN.
    tr_out = _tx("-50.00", MON, source="tr", account="TR DEFAULT",
                 booking_type="CUSTOMER_OUTPAYMENT", counterparty_iban=GIRO_IBAN)
    giro_in = _giro("50.00", MON)
    (transfer,) = normalize.net([tr_out, giro_in]).transfers
    assert transfer.route == "TR DEFAULT to Testbank 3000"
    assert transfer.confirmed is True


def test_third_party_inbound_is_not_a_candidate():
    tr_in = _tx("20.00", MON, source="tr", account="TR DEFAULT",
                booking_type="TRANSFER_INSTANT_INBOUND",
                counterparty_iban="DE44500105175407324931")
    netted = normalize.net([tr_in])
    assert netted.flows == [tr_in]
    assert netted.unmatched == []


def test_paypal_bank_deposit_with_trailing_space_is_candidate():
    pp = _tx("50.00", MON, source="paypal", account="PayPal EUR",
             booking_type="Bank Deposit to PP Account ")
    giro = _giro("-50.00", MON, payee_raw="PayPal Europe S.a r.l.")
    (transfer,) = normalize.net([pp, giro]).transfers
    assert transfer.legs == (giro, pp)
    assert transfer.confirmed is False


def test_net_is_independent_of_input_order():
    rows = [_giro("-900.00", MON), _topup("900.00", MON), _giro("-4.50", FRI),
            _topup("100.00", NEXT_MON)]
    assert normalize.net(rows) == normalize.net(list(reversed(rows)))


def test_one_leg_route_rows_never_pool_as_partners():
    giro = _giro("-101.00", MON)
    fx = _tx("101.00", MON, source="revolut", account="Revolut Current EUR",
             booking_type="EXCHANGE")
    buy = _tx("101.00", MON, source="tr", account="TR DEFAULT", booking_type="BUY")
    netted = normalize.net([giro, fx, buy])
    assert [t.legs for t in netted.transfers] == [(fx,), (buy,)]
    assert netted.flows == [giro]
    assert netted.unmatched == []



def test_tolerance_holds_for_sub_cent_amounts():
    assert len(normalize.net([_giro("-100.005", MON), _topup("100.015", MON)]).transfers) == 1
    assert len(normalize.net([_giro("-100.005", MON), _topup("100.00", MON)]).transfers) == 1


def test_unpaired_paypal_bank_debit_is_one_leg_transfer():
    giro = _giro("-32.00", MON, payee_raw="PayPal Europe S.a r.l.")
    paypal_row = _tx("-1.00", MON, source="paypal", account="PayPal EUR")
    (transfer,) = normalize.net([giro, paypal_row]).transfers
    assert transfer == normalize.Transfer(route="Testbank 3000 to PayPal", legs=(giro,))


def test_paypal_rule_needs_a_bank_row():
    card = _tx("-32.00", MON, source="revolut", account="Revolut Current EUR",
               booking_type="CARD_PAYMENT", payee_raw="PAYPAL *SHOP")
    assert normalize.net([card]).flows == [card]


def test_exchange_legs_are_revolut_fx_and_never_pair():
    eur = _tx("-101.00", MON, source="revolut", account="Revolut Current EUR",
              booking_type="EXCHANGE")
    usd = _tx(None, MON, source="revolut", account="Revolut Current USD",
              booking_type="EXCHANGE", currency="USD")
    coincidence = _topup("101.00", MON, account="Revolut Savings EUR",
                         booking_type="TRANSFER")
    netted = normalize.net([eur, usd, coincidence])
    assert [(t.route, t.legs) for t in netted.transfers] == [("Revolut FX", (usd,))]
    assert netted.flows == [eur]
    assert netted.unmatched == [coincidence]


def test_tr_buy_and_sell_route_to_depot_and_never_pair():
    buy = _tx("-125.00", MON, source="tr", account="TR DEFAULT", booking_type="BUY")
    sell = _tx("300.00", FRI, source="tr", account="TR DEFAULT", booking_type="SELL")
    top = _topup("125.00", MON)
    netted = normalize.net([buy, sell, top])
    assert [t.route for t in netted.transfers] == ["TR DEFAULT to Depot", "Depot to TR DEFAULT"]
    assert netted.unmatched == [top]


def _eur_sum(rows):
    return sum((tx.amount_eur for tx in rows if tx.amount_eur is not None), Decimal("0"))


def _random_rows(rng, trial):
    rows, expected_pairs = [], set()
    accounts = ["Testbank 3000", "Revolut Current EUR", "TR DEFAULT", "PayPal EUR"]
    for k in range(rng.randint(0, 6)):
        cents = (1000 + 10 * k + trial % 7) * 100 + rng.randint(0, 99)
        amount = Decimal(cents) / 100
        day = date(2026, 6, 1 + rng.randint(0, 20))
        lag = date.fromordinal(day.toordinal() + rng.randint(0, 2))
        debit = _giro(f"-{amount}", day, tx_id=f"{trial}-d{k}")
        credit = _topup(f"{amount}", lag, tx_id=f"{trial}-c{k}")
        rows += [debit, credit]
        expected_pairs.add((debit.tx_id, credit.tx_id))
    for k in range(rng.randint(0, 12)):
        none_amount = rng.random() < 0.2
        amount = None if none_amount else f"{rng.choice('+-')}{rng.randint(1, 9999) / 100:.2f}"
        rows.append(_tx(
            amount, date(2026, 6, 1 + rng.randint(0, 20)),
            account=rng.choice(accounts),
            source=rng.choice(["testbank", "revolut", "tr", "paypal"]),
            booking_type=rng.choice(
                ["CARD_PAYMENT", "TRANSFER", "", "EXCHANGE", "General Card Deposit"]),
            tx_id=f"{trial}-n{k}",
        ))
    return rows, expected_pairs


def test_net_property_buckets_once_preserves_sum_recovers_pairs():
    rng = random.Random(20261004)
    for trial in range(300):
        rows, expected_pairs = _random_rows(rng, trial)
        netted = normalize.net(rows)
        legs = [leg for t in netted.transfers for leg in t.legs]
        out = netted.flows + netted.unmatched + legs
        assert sorted(tx.tx_id for tx in out) == sorted(tx.tx_id for tx in rows)
        assert _eur_sum(out) == _eur_sum(rows)
        pairs = {tuple(leg.tx_id for leg in t.legs) for t in netted.transfers if len(t.legs) == 2}
        assert expected_pairs <= pairs
        shuffled = rows[:]
        rng.shuffle(shuffled)
        assert normalize.net(shuffled) == netted


def test_revolut_fixtures_leave_no_revolut_row_unmatched():
    rows = (
        revolut.parse(FIXTURES_DIR / "revolut_eur.csv").transactions
        + revolut.parse(FIXTURES_DIR / "revolut_usd.csv").transactions
        + [
            _giro("-900.00", date(2026, 7, 1)),
            _giro("-400.00", date(2026, 7, 27)),
            _tx("200.00", date(2026, 7, 10), source="revolut",
                account="Revolut Savings EUR", booking_type="TRANSFER"),
        ]
    )
    netted = normalize.net(rows)
    assert [tx for tx in netted.unmatched if tx.source == "revolut"] == []
    routes = [t.route for t in netted.transfers]
    assert routes.count("Testbank 3000 to Revolut Current EUR") == 2
    assert routes.count("Revolut Current EUR to Revolut Savings EUR") == 1
    assert routes.count("Revolut FX") == 1


def test_tr_inpayment_confirmed_against_camt_account():
    camt_rows = camt.parse(FIXTURES_DIR / "camt052_giro.xml").transactions
    tr_rows = tr.parse(FIXTURES_DIR / "tr_transaktionsexport.csv").transactions
    giro = _giro("-500.00", date(2026, 6, 1))
    netted = normalize.net(camt_rows + tr_rows + [giro])
    (pair,) = [t for t in netted.transfers if len(t.legs) == 2]
    assert pair.route == "Testbank 3000 to TR DEFAULT"
    assert pair.confirmed is True
    assert [t.route for t in netted.transfers if len(t.legs) == 1] == [
        "TR DEFAULT to Depot", "TR DEFAULT to Depot", "Testbank 3000 to TR DEFAULT",
    ]
    assert netted.unmatched == []


def test_tolerance_upper_bound_rejects_beyond_one_cent():
    # 100.015 shares a cent bucket neighbourhood with 100.00, so only the
    # tolerance check rejects it; 100.02 sits outside the bucket scan.
    for topup in ("100.02", "100.015"):
        giro = _giro("-100.00", MON)
        top = _topup(topup, MON)
        netted = normalize.net([giro, top])
        assert netted.transfers == []
        assert netted.unmatched == [top]
        assert netted.flows == [giro]
    assert len(normalize.net([_giro("-100.00", MON), _topup("100.01", MON)]).transfers) == 1


def test_summarize_routes_counts_and_order():
    giro = _giro("-900.00", MON)
    top = _topup("900.00", MON)
    fx_eur = _tx("-101.00", MON, source="revolut", account="Revolut Current EUR",
                 booking_type="EXCHANGE")
    fx_usd = _tx(None, MON, source="revolut", account="Revolut Current USD",
                 booking_type="EXCHANGE", currency="USD")
    lost = _topup("5.00", FRI)
    summary = normalize.summarize(normalize.net([giro, top, fx_eur, fx_usd, lost]))
    assert summary.moves == {"Testbank 3000 to Revolut Current EUR": Decimal("900.00")}
    assert (summary.pairs, summary.confirmed, summary.one_leg) == (1, 0, 1)
    assert summary.unmatched == [lost]


PAYPAL_EUROPE = "PayPal Europe S.a r.l."


@pytest.mark.parametrize(("booked", "paypal_rows", "spending"), [
    (date(2026, 5, 29), True, True),    # before the PayPal span
    (date(2026, 6, 5), True, False),    # inside the span
    (date(2026, 6, 18), True, False),   # Thu, 4 business days after the span end
    (date(2026, 6, 19), True, True),    # Fri, 5 business days after
    (date(2026, 6, 5), False, True),    # no PayPal export at all
])
def test_paypal_funding_fires_only_inside_paypal_span(booked, paypal_rows, spending):
    giro = _giro("-32.00", booked, payee_raw=PAYPAL_EUROPE)
    span = [_tx("-5.00", date(2026, 6, d), source="paypal", account="PayPal EUR")
            for d in (1, 12)] if paypal_rows else []
    netted = normalize.net([giro, *span])
    assert (giro in netted.flows) is spending
    expected = [] if spending else [normalize.Transfer(route="Testbank 3000 to PayPal", legs=(giro,))]
    assert [t for t in netted.transfers if t.legs == (giro,)] == expected


def _card_case(label="General Card Deposit", card_day=date(2026, 6, 2), **deposit):
    card = _tx("-20.00", card_day, source="revolut", account="Revolut Current EUR",
               booking_type="CARD_PAYMENT", payee_raw="PAYPAL *SHOP")
    deposit = _tx("20.00", date(2026, 6, 2), source="paypal", account="PayPal EUR",
                  booking_type=label, **deposit)
    purchase = _tx("-20.00", date(2026, 6, 2), source="paypal", account="PayPal EUR",
                   booking_type="Express Checkout Payment")
    return card, deposit, purchase


@pytest.mark.parametrize("label", ["General Card Deposit", "General Card Deposit "])
def test_card_deposit_pairs_with_card_debit(label):
    card, deposit, purchase = _card_case(label)
    netted = normalize.net([card, deposit, purchase])
    assert netted.transfers == [normalize.Transfer(
        route="Revolut Current EUR to PayPal EUR", legs=(card, deposit))]
    assert netted.flows == [purchase]
    assert netted.unmatched == []


@pytest.mark.parametrize("deposit_fields", [
    {}, {"amount_eur": None, "currency": "USD"},
])
def test_unpaired_card_deposit_is_one_leg_card_to_paypal(deposit_fields):
    _, deposit, purchase = _card_case(**deposit_fields)
    netted = normalize.net([deposit, purchase])
    assert netted.transfers == [normalize.Transfer(route="Card to PayPal", legs=(deposit,))]
    assert netted.flows == [purchase]
    assert netted.unmatched == []


def test_card_debit_outside_window_stays_spending():
    card, deposit, purchase = _card_case(card_day=date(2026, 5, 25))  # 6 business days before
    netted = normalize.net([card, deposit, purchase])
    assert netted.transfers == [normalize.Transfer(route="Card to PayPal", legs=(deposit,))]
    assert netted.flows == [card, purchase]


def test_exchange_eur_debit_is_spending_credit_is_a_move():
    out = _tx("-101.00", MON, source="revolut", account="Revolut Current EUR",
              booking_type="EXCHANGE")
    back = _tx("95.00", FRI, source="revolut", account="Revolut Current EUR",
               booking_type="EXCHANGE")
    netted = normalize.net([out, back])
    assert netted.flows == [out]
    assert netted.transfers == [normalize.Transfer(route="Revolut FX", legs=(back,))]
    assert normalize.summarize(netted).moves == {"Revolut FX": Decimal("95.00")}


SAVINGS_IBAN = "DE02120300000000202051"


def _savings(amount, booked, **overrides):
    fields = dict(account="Testbank 2051", account_iban=SAVINGS_IBAN)
    fields.update(overrides)
    return _giro(amount, booked, **fields)


@pytest.mark.parametrize("amount, route", [
    ("6000.00", "Testbank 2051 to Testbank 3000"),
    ("-6000.00", "Testbank 3000 to Testbank 2051"),
])
def test_unpaired_self_iban_row_is_a_move_not_income(amount, route):
    # The IBAN says the other side is an exported account; its leg is
    # missing (or off by more than the window), but it is still own money.
    own = _giro(amount, MON, payee_raw="Erika Muster", counterparty_iban=SAVINGS_IBAN)
    other = _savings("-9.99", NEXT_MON)
    netted = normalize.net([own, other])
    assert [(t.route, t.legs) for t in netted.transfers] == [(route, (own,))]
    assert netted.unmatched == [] and netted.flows == [other]


def test_own_name_from_unexported_account_is_a_move():
    # The own-IBAN row teaches the holder's name; the bank spells it
    # with and without the middle name.
    learn = _giro("6000.00", MON, payee_raw="ERIKA QUELLE MUSTER",
                  counterparty_iban=SAVINGS_IBAN)
    own = _giro("5000.00", FRI, payee_raw="Erika Muster")
    relative = _giro("300.00", FRI, payee_raw="Dr. Karl Muster")
    surname = _giro("20.00", FRI, payee_raw="Muster")
    # A row without a party name carries its booking type as payee; that
    # text is never learned as a holder name.
    unnamed = _giro("-50.00", MON, payee_raw="Euro-Ueberweisung",
                    booking_type="Euro-Ueberweisung", counterparty_iban=SAVINGS_IBAN)
    stranger = _giro("-70.00", FRI, payee_raw="Euro-Ueberweisung",
                     booking_type="Euro-Ueberweisung")
    netted = normalize.net([learn, own, relative, surname, unnamed, stranger,
                            _savings("-1.00", MON)])
    routes = {t.legs[0].payee_raw: t.route for t in netted.transfers}
    assert routes["Erika Muster"] == "own account to Testbank 3000"
    assert relative in netted.flows and surname in netted.flows
    assert stranger in netted.flows


def test_name_only_own_row_never_pairs_with_a_plain_spend():
    learn = _giro("6000.00", MON, payee_raw="ERIKA MUSTER", counterparty_iban=SAVINGS_IBAN)
    own = _giro("50.00", FRI, payee_raw="Erika Muster")
    spend = _tx("-50.00", FRI, source="revolut", account="Revolut EUR",
                booking_type="CARD_PAYMENT", payee_raw="SHOP SYNTH", tx_id="spend")
    netted = normalize.net([learn, own, spend, _savings("-6000.00", MON)])
    assert spend in netted.flows
    assert [t.route for t in netted.transfers if t.legs == (own,)] == [
        "own account to Testbank 3000"]
