from decimal import ROUND_HALF_UP, Decimal
import math


def proper_round(val: int | float, digits: int = 0) -> int | float:
    float_val = float(val)
    if not math.isfinite(float_val):
        return float_val
    quant = Decimal(10) ** -digits
    return float(Decimal(str(float_val)).quantize(quant, rounding=ROUND_HALF_UP))
