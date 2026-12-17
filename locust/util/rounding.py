import math
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation


def proper_round(val: int | float, digits: int = 0) -> int | float:
    float_val = float(val)
    if not math.isfinite(float_val):
        return float_val
    quant = Decimal(1).scaleb(-digits)
    try:
        return float(Decimal(str(float_val)).quantize(quant, rounding=ROUND_HALF_UP))
    except InvalidOperation:
        return float_val
