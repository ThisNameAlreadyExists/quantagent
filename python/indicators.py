"""Pure-Python technical indicators (no numpy). All series are aligned to the
input length; warm-up periods are None. Indicators used by the QuantAgent
trend-recommendation engine and by generated guru strategies.
"""

from __future__ import annotations


def sma(values: list[float], period: int) -> list[float | None]:
    """Simple moving average, aligned; None during warm-up."""
    out: list[float | None] = [None] * len(values)
    if period <= 0 or not values:
        return out
    s = 0.0
    for i, v in enumerate(values):
        s += v
        if i >= period:
            s -= values[i - period]
        if i >= period - 1:
            out[i] = s / period
    return out


def ema(values: list[float], period: int) -> list[float | None]:
    """Exponential moving average, seeded with the first value."""
    out: list[float | None] = [None] * len(values)
    if not values or period <= 0:
        return out
    k = 2.0 / (period + 1)
    prev = values[0]
    out[0] = prev
    for i in range(1, len(values)):
        prev = values[i] * k + prev * (1 - k)
        out[i] = prev
    return out


def macd(closes: list[float], fast: int = 12, slow: int = 26, signal: int = 9):
    """Returns (macd_line, signal_line, histogram), aligned to input length."""
    ef, es = ema(closes, fast), ema(closes, slow)
    line = [
        (ef[i] - es[i]) if ef[i] is not None and es[i] is not None else None
        for i in range(len(closes))
    ]
    valid = [x for x in line if x is not None]
    sig = ema(valid, signal)
    offset = len(closes) - len(sig)
    sig_full: list[float | None] = [None] * offset + sig
    hist = [
        (line[i] - sig_full[i]) if line[i] is not None and sig_full[i] is not None else None
        for i in range(len(closes))
    ]
    return line, sig_full, hist


def kdj(highs: list[float], lows: list[float], closes: list[float],
        n: int = 9, k_period: int = 3, d_period: int = 3):
    """Stochastic oscillator K/D/J, aligned to input length (seeded at 50)."""
    k, d, j = [], [], []
    k_prev = d_prev = 50.0
    for i in range(len(closes)):
        if i >= n - 1:
            hh = max(highs[i - n + 1:i + 1])
            ll = min(lows[i - n + 1:i + 1])
            rsv = (closes[i] - ll) / (hh - ll) * 100.0 if hh > ll else 50.0
        else:
            rsv = 50.0
        k_prev = (k_period - 1) / k_period * k_prev + (1 / k_period) * rsv
        d_prev = (d_period - 1) / d_period * d_prev + (1 / d_period) * k_prev
        k.append(k_prev)
        d.append(d_prev)
        j.append(3 * k_prev - 2 * d_prev)
    return k, d, j


def atr(highs: list[float], lows: list[float], closes: list[float], period: int = 14):
    """Average true range, aligned; None during warm-up."""
    trs: list[float] = []
    for i in range(len(closes)):
        if i == 0:
            trs.append(highs[i] - lows[i])
        else:
            trs.append(max(
                highs[i] - lows[i],
                abs(highs[i] - closes[i - 1]),
                abs(lows[i] - closes[i - 1]),
            ))
    return sma(trs, period)


def golden_cross(fast: list, slow: list) -> bool:
    """True when `fast` crossed above `slow` at the latest aligned point."""
    if len(fast) < 2 or len(slow) < 2:
        return False
    a, b = fast[-2], fast[-1]
    c, d = slow[-2], slow[-1]
    if a is None or b is None or c is None or d is None:
        return False
    return a <= c and b > d


def cross_above(a: list, b: list) -> bool:
    return golden_cross(a, b)


def latest(values: list[float | None]) -> float | None:
    """Last non-None value of an aligned series."""
    for v in reversed(values):
        if v is not None:
            return v
    return None
