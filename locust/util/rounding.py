def proper_round(val: int | float, digits=0) -> int | float:
    float_val = float(val)
    epsilon = 10 ** (-len(str(float_val)) - 1)
    if float_val < 0:
        epsilon = -epsilon
    return round(float_val + epsilon, digits)
