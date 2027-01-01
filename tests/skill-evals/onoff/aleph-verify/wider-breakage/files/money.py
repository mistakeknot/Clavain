from decimal import ROUND_HALF_EVEN, Decimal


def round_money(amount):
    """Round to whole cents."""
    return Decimal(amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
