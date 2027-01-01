from decimal import Decimal

from money import round_money


def statement_lines(amounts):
    return [round_money(a) for a in amounts]


def statement_total(amounts):
    return round_money(sum(Decimal(a) for a in amounts))
