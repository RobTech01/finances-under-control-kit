"""Recurring-payment detection over synthetic rows."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from fuck.detect import Recurring, recurring
from fuck.model import Transaction

THREE = {"Testbank 3000": Decimal(3)}  # account -> covered months


def _tx(amount, day, payee="streamflix abo", booking_type="", mandate_ref=None, account="Testbank 3000"):
    return Transaction(
        source="testbank", account=account, booked_date=day,
        amount_eur=Decimal(amount), currency="EUR", raw_amount=amount,
        payee_raw=payee, tx_id=f"{payee}{day}{amount}", payee_norm=payee,
        booking_type=booking_type, mandate_ref=mandate_ref,
    )


def _monthly(amount, *days, **fields):
    return [_tx(amount, date(2026, m, d), **fields) for m, d in days]


def _signals(rows, months=THREE):
    return {(r.payee, r.signal) for r in recurring(rows, months)}


def test_three_monthly_hits_recur_and_annualize_over_the_window():
    rows = _monthly("-12.99", (6, 12), (7, 12), (8, 12))
    assert recurring(rows, THREE) == [Recurring(
        "streamflix abo", "monthly", Decimal("-38.97"),
        Decimal("-12.99"), Decimal("-155.88"), key="streamflix abo")]


@pytest.mark.parametrize(("gap", "recurs"), [(27, False), (28, True), (35, True), (36, False)])
def test_median_gap_band_is_inclusive(gap, recurs):
    rows = [_tx("-10.00", date(2026, 1, 1) + timedelta(days=gap * i)) for i in range(4)]
    assert bool(recurring(rows, THREE)) is recurs


def test_not_recurring_with_two_hits_or_weekly_gaps():
    two = _monthly("-12.99", (6, 12), (7, 12))
    weekly = [_tx("-20.00", date(2026, 6, 1) + timedelta(days=7 * i), payee="rewe synth")
              for i in range(6)]
    assert recurring(two + weekly, THREE) == []


def test_missed_month_still_recurs_and_sums_actual_hits():
    rows = _monthly("-15.00", (1, 5), (2, 4), (4, 6), (5, 5))  # gaps 30, 61, 29
    (found,) = recurring(rows, {"Testbank 3000": Decimal(5)})
    assert found.sum_eur == Decimal("-60.00")


def test_standing_order_label_recurs_on_one_hit_and_wins_over_monthly():
    rent = [_tx("-350.00", date(2026, 1, 2), payee="vermieter muster",
                booking_type="DAUERAUFTRAG Miete")]
    saving = _monthly("-100.00", (1, 1), (2, 1), (3, 1), payee="sparplan",
                      booking_type="Dauerauftrag")
    assert _signals(rent + saving) == {("vermieter muster", "standing order"),
                                       ("sparplan", "standing order")}


def test_mandate_alone_is_not_a_signal():
    aggregator = [_tx("-25.00", date(2026, 6, d), payee="paypal europe", mandate_ref="M-PP")
                  for d in (2, 3, 11, 25)]
    once = [_tx("-12.34", date(2026, 1, 5), payee="mustershop gmbh", mandate_ref="M-1")]
    assert recurring(aggregator + once, THREE) == []


def test_one_mandate_groups_payee_spellings_into_one_contract():
    rows = (_monthly("-29.90", (1, 12), (2, 12), payee="mueller versicherung ag",
                     mandate_ref="MREF-1")
            + _monthly("-29.90", (3, 12), payee="mueller vers.", mandate_ref="MREF-1"))
    assert _signals(rows) == {("mueller vers.", "monthly")}


def test_group_spanning_accounts_divides_by_the_longest():
    rows = [_tx("-9.00", date(2026, m, 2), account=a) for m, a in ((1, "B"), (2, "A"), (3, "A"))]
    assert recurring(rows, {"A": Decimal("0.5"), "B": Decimal(3)})[0].monthly_eur == Decimal("-9.00")


def test_credits_and_debits_of_one_payee_are_separate_groups():
    salary = _monthly("2500.00", (1, 28), (2, 27), (3, 27), payee="arbeitgeber ag")
    refund = [_tx("-50.00", date(2026, 2, 10), payee="arbeitgeber ag")]
    (found,) = recurring(salary + refund, THREE)
    assert found.sum_eur == Decimal("7500.00")


def test_sorted_by_annual_amount_then_payee():
    rows = [*_monthly("-5.00", (1, 1), (2, 1), (3, 1), payee="b"),
            *_monthly("-5.00", (1, 1), (2, 1), (3, 1), payee="a"),
            *_monthly("-9.00", (1, 1), (2, 1), (3, 1), payee="c")]
    assert [r.payee for r in recurring(rows, THREE)] == ["c", "a", "b"]


def test_raise_prices_at_the_new_amount_once_it_repeats():
    rent = (_monthly("-350.00", (1, 30), (3, 2), (3, 30), payee="vermieter muster",
                     booking_type="Dauerauftrag")
            + _monthly("-520.00", (4, 30), (6, 1), payee="vermieter muster",
                       booking_type="Dauerauftrag"))
    (found,) = recurring(rent, {"Testbank 3000": Decimal(5)})
    assert (found.monthly_eur, found.annual_eur, found.was_eur) == (
        Decimal("-520.00"), Decimal("-6240.00"), Decimal("-350.00"))
    assert found.sum_eur == Decimal("-2090.00")


def test_one_off_amount_is_outvoted_and_non_monthly_cadence_keeps_the_average():
    one_off = _monthly("-10.00", (1, 5), (2, 5), (3, 5)) + _monthly("-40.00", (4, 5))
    quarterly = _monthly("-90.00", (1, 2), (4, 2), payee="kfz versicherung",
                         booking_type="Dauerauftrag")
    found = {r.payee: r for r in recurring(one_off + quarterly, {"Testbank 3000": Decimal(6)})}
    assert (found["streamflix abo"].monthly_eur, found["streamflix abo"].was_eur) == (
        Decimal("-10.00"), None)
    assert found["kfz versicherung"].monthly_eur == Decimal("-30.00")


def test_usd_subscription_prices_at_the_median_of_its_last_three_hits():
    fx = [_tx(a, date(2026, m, 3), payee="synthai *subscr")
          for m, a in ((1, "-9.10"), (2, "-8.80"), (3, "-9.40"), (4, "-9.00"))]
    (found,) = recurring(fx, {"Testbank 3000": Decimal(4)})
    assert (found.monthly_eur, found.was_eur) == (Decimal("-9.00"), None)


def test_contract_that_stopped_shows_its_last_price_and_its_end():
    gym = _monthly("-25.00", (1, 3)) + _monthly("-30.00", (2, 3), (3, 3))
    later = [_tx("-5.00", date(2026, 6, 20), payee="kiosk synth")]
    (found,) = recurring(gym + later, {"Testbank 3000": Decimal(6)})
    assert (found.monthly_eur, found.ended) == (Decimal("-30.00"), date(2026, 3, 3))


@pytest.mark.parametrize(("last_day", "ended"), [
    (date(2026, 4, 7), None),                # 35 idle days: still running
    (date(2026, 4, 8), date(2026, 3, 3)),    # 36 idle days: ended
])
def test_monthly_group_ends_after_35_idle_days(last_day, ended):
    gym = _monthly("-30.00", (1, 3), (2, 3), (3, 3), payee="gym synth")
    (found,) = recurring(gym + [_tx("-5.00", last_day, payee="kiosk synth")],
                         {"Testbank 3000": Decimal(4)})
    assert found.ended == ended


def test_running_contract_has_no_end():
    (found,) = recurring(_monthly("-12.99", (6, 12), (7, 12), (8, 12)), THREE)
    assert found.ended is None


def test_stopped_pay_ends_like_a_stopped_cost():
    pay = _monthly("2400.00", (1, 28), (2, 27), (3, 27), payee="old employer synth")
    later = [_tx("-5.00", date(2026, 6, 20), payee="kiosk synth")]
    (found,) = recurring(pay + later, {"Testbank 3000": Decimal(6)})
    assert found.ended == date(2026, 3, 27)


@pytest.mark.parametrize(("last_day", "ended"), [
    (date(2026, 9, 15), None),                # 76 days after the July hit: inside 90.5 + 7
    (date(2026, 10, 6), None),                # 97 days: still inside
    (date(2026, 10, 7), date(2026, 7, 1)),    # 98 days: past its own gap
])
def test_standing_order_ends_after_its_own_gap(last_day, ended):
    rates = _monthly("-120.00", (1, 1), (4, 1), (7, 1), payee="versicherung synth",
                     booking_type="Dauerauftrag")
    (found,) = recurring(rates + [_tx("-5.00", last_day, payee="kiosk synth")],
                         {"Testbank 3000": Decimal(10)})
    assert found.ended == ended


def test_single_standing_order_hit_never_ends():
    once = _monthly("-300.00", (1, 15), payee="verein synth", booking_type="Dauerauftrag")
    (found,) = recurring(once + [_tx("-5.00", date(2026, 9, 1), payee="kiosk synth")],
                         {"Testbank 3000": Decimal(8)})
    assert found.ended is None


def test_a_shorter_export_does_not_end_its_contracts():
    sub = _monthly("-9.99", (1, 5), (2, 5), (3, 5), account="Revolut Current EUR")
    bank = [_tx("-5.00", date(2026, 6, 30), payee="kiosk synth")]
    months = {"Testbank 3000": Decimal(6), "Revolut Current EUR": Decimal(3)}
    ends = {"Testbank 3000": date(2026, 6, 30), "Revolut Current EUR": date(2026, 3, 20)}
    (found,) = recurring(sub + bank, months, ends)
    assert (found.ended, found.monthly_eur) == (None, Decimal("-9.99"))


def test_pay_prices_at_the_median_of_its_last_three_hits():
    pay = (_monthly("2400.00", (1, 28), (2, 27)) + _monthly("2610.00", (3, 27))
           + _monthly("3900.00", (4, 28)) + _monthly("2590.00", (5, 28)))
    (found,) = recurring([_tx(a.amount_eur, a.booked_date, payee="arbeitgeber ag") for a in pay],
                         {"Testbank 3000": Decimal(5)})
    assert (found.monthly_eur, found.was_eur) == (Decimal("2610.00"), None)


def test_new_standing_order_with_two_equal_hits_prices_at_that_amount():
    rent = _monthly("-800.00", (5, 1), (6, 1), payee="vermieter synth", booking_type="Dauerauftrag")
    (found,) = recurring(rent, {"Testbank 3000": Decimal(6)})
    assert found.monthly_eur == Decimal("-800.00")


def test_was_needs_the_old_price_to_have_repeated_too():
    fx = _monthly("-9.10", (1, 3)) + _monthly("-8.80", (2, 3)) + _monthly("-9.00", (3, 3), (4, 3))
    (found,) = recurring(fx, {"Testbank 3000": Decimal(4)})
    assert (found.monthly_eur, found.was_eur) == (Decimal("-9.00"), None)


def test_was_stays_while_the_old_price_is_in_the_window():
    rent = (_monthly("-350.00", (1, 1), (2, 1), (3, 1), payee="vermieter muster")
            + _monthly("-520.00", (4, 1), (5, 1), (6, 1), (7, 1), payee="vermieter muster"))
    (found,) = recurring(rent, {"Testbank 3000": Decimal(7)})
    assert (found.monthly_eur, found.was_eur) == (Decimal("-520.00"), Decimal("-350.00"))


def test_two_raises_show_the_price_just_before_the_current_one():
    rent = (_monthly("-300.00", (1, 1), (2, 1)) + _monthly("-350.00", (3, 1), (4, 1))
            + _monthly("-380.00", (5, 1), (6, 1)))
    (found,) = recurring(rent, {"Testbank 3000": Decimal(6)})
    assert (found.monthly_eur, found.was_eur) == (Decimal("-380.00"), Decimal("-350.00"))


def test_a_one_off_between_two_prices_is_skipped_and_a_return_is_no_change():
    raised = (_monthly("-350.00", (1, 1), (2, 1), payee="vermieter muster")
              + _monthly("-40.00", (3, 1), payee="vermieter muster")
              + _monthly("-520.00", (4, 1), (5, 1), payee="vermieter muster"))
    back = (_monthly("-10.00", (1, 5), (2, 5)) + _monthly("-15.00", (3, 5))
            + _monthly("-10.00", (4, 5), (5, 5)))
    found = {r.payee: r.was_eur for r in recurring(raised + back, {"Testbank 3000": Decimal(5)})}
    assert found == {"vermieter muster": Decimal("-350.00"), "streamflix abo": None}


def test_a_one_off_after_the_new_price_keeps_was_and_a_return_shows_the_price_left():
    trailing = (_monthly("-350.00", (1, 1), (2, 1), payee="vermieter muster")
                + _monthly("-520.00", (3, 1), (4, 1), payee="vermieter muster")
                + _monthly("-40.00", (5, 1), payee="vermieter muster"))
    back = (_monthly("-10.00", (1, 5), (2, 5)) + _monthly("-15.00", (3, 5), (4, 5))
            + _monthly("-10.00", (5, 5), (6, 5)))
    found = {r.payee: (r.monthly_eur, r.was_eur)
             for r in recurring(trailing + back, {"Testbank 3000": Decimal(6)})}
    assert found == {"vermieter muster": (Decimal("-520.00"), Decimal("-350.00")),
                     "streamflix abo": (Decimal("-10.00"), Decimal("-15.00"))}


def test_two_standing_orders_to_one_payee_on_the_same_day_keep_running():
    days = [(m, 1) for m in range(1, 11)]
    rent = (_monthly("-900.00", *days, payee="vermieter synth", booking_type="Dauerauftrag")
            + _monthly("-80.00", *days, payee="vermieter synth", booking_type="Dauerauftrag"))
    (found,) = recurring(rent + [_tx("-5.00", date(2026, 10, 20), payee="kiosk synth")],
                         {"Testbank 3000": Decimal(10)})
    assert found.ended is None


def test_ad_hoc_transfers_to_a_standing_order_payee_do_not_set_its_cadence():
    order = _monthly("-500.00", *((m, 1) for m in range(1, 11)), payee="partner synth",
                     booking_type="Dauerauftrag")
    ad_hoc = [_tx("-20.00", date(2026, 1, 5) + timedelta(days=7 * i), payee="partner synth")
              for i in range(12)]
    (found,) = recurring(order + ad_hoc + [_tx("-5.00", date(2026, 10, 31), payee="kiosk synth")],
                         {"Testbank 3000": Decimal(10)})
    assert found.ended is None


def test_idle_days_count_on_the_account_of_the_last_hit():
    sub = _monthly("-9.99", *((m, 15) for m in range(1, 11)), payee="spotify synth")
    stray = [_tx("-9.99", date(2026, 2, 20), payee="spotify synth", account="Revolut Current EUR")]
    moved = (_monthly("-20.00", *((m, 10) for m in range(1, 6)), payee="insurer synth")
             + _monthly("-20.00", (6, 10), (7, 10), (8, 15), payee="insurer synth",
                        account="Revolut Current EUR"))
    months = {"Testbank 3000": Decimal(12), "Revolut Current EUR": Decimal(8)}
    ends = {"Testbank 3000": date(2026, 10, 31), "Revolut Current EUR": date(2026, 8, 20)}
    found = {r.payee: r.ended for r in recurring(sub + stray + moved, months, ends)}
    assert found == {"spotify synth": None, "insurer synth": None}


_REFUNDS = [("320.00", (2, 12)), ("700.00", (3, 9)), ("150.00", (4, 16)), ("480.00", (5, 11)), ("260.00", (6, 15))]


def test_refunds_and_a_bonus_on_other_days_never_hide_the_salary():
    rows = _monthly("2500.00", *((m, 27) for m in range(1, 7)), payee="employer")
    rows += [_tx(a, date(2026, *day), payee="employer") for a, day in [*_REFUNDS, ("9000.00", (5, 20))]]
    [pay] = recurring(rows, {"Testbank 3000": Decimal(6)})
    assert (pay.signal, pay.monthly_eur, pay.ended) == ("monthly", Decimal("2500.00"), None)


def test_a_refund_in_the_last_three_payments_never_sets_the_price_of_the_salary():
    rows = _monthly("2500.00", *((m, 27) for m in range(1, 7)), payee="employer")
    rows += [_tx("410.00", date(2026, 6, 13), payee="employer"), _tx("300.00", date(2026, 7, 5), payee="employer")]
    assert [r.monthly_eur for r in recurring(rows, THREE)] == [Decimal("2500.00")]


def test_a_salary_booked_twice_in_one_calendar_month_keeps_its_price():
    """A weekend moves the date between the 1st and the 30th."""
    rows = _monthly("2500.00", (2, 27), (4, 1), (4, 30), (6, 1), (7, 1), (7, 31), payee="employer")
    assert [r.monthly_eur for r in recurring(rows, THREE)] == [Decimal("2500.00")]


def test_a_large_bonus_early_in_a_month_never_ends_a_running_salary():
    rows = _monthly("2500.00", *((m, 27) for m in range(1, 6)), payee="employer")
    rows += [_tx("6000.00", date(2026, 5, 2), payee="employer")]
    [pay] = recurring(rows, THREE, {"Testbank 3000": date(2026, 6, 10)})
    assert (pay.monthly_eur, pay.ended) == (Decimal("2500.00"), None)


def test_larger_transfers_from_the_same_payer_never_end_a_standing_order():
    rows = _monthly("500.00", *((m, 1) for m in range(1, 7)), payee="parent", booking_type="Dauerauftrag")
    rows += _monthly("1100.00", (5, 10), (6, 10), payee="parent")
    [pay] = recurring(rows, THREE, {"Testbank 3000": date(2026, 6, 28)})
    assert (pay.signal, pay.ended) == ("standing order", None)


@pytest.mark.parametrize("old, new", [("4000.00", "1500.00"), ("1000.00", "2500.00")])
@pytest.mark.parametrize("months", [(11, 12), (10, 11, 12)])
def test_a_large_change_of_pay_counts_once_it_repeats(old, new, months):
    rows = _monthly(old, *((m, 27) for m in range(1, months[0])), payee="employer")
    rows += _monthly(new, *((m, 27) for m in months), payee="employer") + [_tx("90.00", date(2026, 12, 9), payee="employer")]
    [pay] = recurring(rows, THREE)
    assert (pay.monthly_eur, pay.ended) == (Decimal(new), None)


def test_two_large_bonuses_near_the_end_never_set_the_price():
    rows = _monthly("2500.00", *((m, 27) for m in range(1, 9)), payee="employer")
    rows += _monthly("9000.00", (6, 10), (8, 10), payee="employer")
    assert [r.monthly_eur for r in recurring(rows, THREE)] == [Decimal("2500.00")]


def test_a_bonus_in_a_short_export_never_hides_the_salary():
    rows = _monthly("2500.00", *((m, 27) for m in range(1, 5)), payee="employer") + [_tx("9000.00", date(2026, 3, 10), payee="employer")]
    assert [r.monthly_eur for r in recurring(rows, THREE)] == [Decimal("2500.00")]


def test_a_small_payment_to_the_employer_never_hides_the_salary():
    rows = _monthly("2500.00", *((m, 27) for m in range(1, 7)), payee="employer") + [_tx("-5.00", date(2026, 3, 3), payee="employer")]
    rows += [_tx(a, date(2026, *day), payee="employer") for a, day in _REFUNDS]
    assert [r.monthly_eur for r in recurring(rows, THREE)] == [Decimal("2500.00")]


def test_small_payouts_that_make_up_most_of_the_money_are_no_extras():
    rows = [_tx(a, date(2026, m, d), payee="market") for m in range(1, 7) for a, d in (("300.00", 4), ("300.00", 11), ("310.00", 18), ("700.00", 25))]
    assert recurring(rows, THREE) == []


def test_weekly_payouts_are_no_regular_pay():
    rows = [_tx(f"{300 + i * 7 % 100}.00", date(2026, 1, 5) + timedelta(days=6 * i), payee="market") for i in range(30)]
    assert recurring(rows, THREE) == []


def test_several_payments_a_month_to_one_shop_are_no_contract():
    assert recurring(_monthly("-40.00", *((m, d) for m in range(1, 7) for d in (3, 11, 24))), THREE) == []


@pytest.mark.parametrize("paid", ["amzn mktp de", "amzn mktp de*ab12"])
def test_refunds_from_a_shop_that_is_also_paid_are_no_pay(paid):
    rows = _monthly("-40.00", *((m, d) for m in range(1, 7) for d in (3, 11, 24)), payee=paid)
    rows += _monthly("90.00", *((m, 19) for m in range(1, 7)), payee="amzn mktp de")
    rows += _monthly("15.00", *((m, 5) for m in range(1, 7)), payee="amzn mktp de")
    assert recurring(rows, THREE) == []
