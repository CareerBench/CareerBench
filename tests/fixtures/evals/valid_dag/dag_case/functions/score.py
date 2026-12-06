import math


def score(input):
    n = len(input.get('answers') or {})
    return {'gradable': n > 0, 'passed': n > 1, 'rule': f'{n} answers', 'root': math.isqrt(n)}
