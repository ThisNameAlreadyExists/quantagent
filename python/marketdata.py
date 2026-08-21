"""Deterministic synthetic OHLCV generator for paper runs and tests."""

from __future__ import annotations

import random


def generate_ohlcv(n_days: int = 120, seed: int = 1, start: float = 10.0,
                   drift: float = 0.0005, vol: float = 0.02) -> list[dict]:
    """Random-walk daily bars with a seeded RNG (reproducible)."""
    rng = random.Random(seed)
    closes: list[float] = []
    px = start
    for _ in range(n_days):
        px *= 1 + drift + rng.gauss(0, vol)
        closes.append(px)

    bars: list[dict] = []
    for i in range(n_days):
        o = closes[i - 1] if i else start
        hi = max(o, closes[i]) * (1 + rng.random() * 0.01)
        lo = min(o, closes[i]) * (1 - rng.random() * 0.01)
        bars.append({
            "date": f"D{i + 1:03d}",
            "open": o,
            "high": round(hi, 3),
            "low": round(lo, 3),
            "close": round(closes[i], 3),
            "volume": round(rng.uniform(1e5, 5e5), 0),
        })
    return bars


def generate_universe(sector_map: dict[str, list[str]], n_days: int = 120,
                      base_seed: int = 100) -> dict[str, list[dict]]:
    """Bars for every instrument in the sector map (one series per code)."""
    data: dict[str, list[dict]] = {}
    for sector, codes in sector_map.items():
        for j, code in enumerate(codes):
            data[code] = generate_ohlcv(
                n_days=n_days, seed=base_seed + j,
                start=10.0 + j * 3.0, drift=0.0003 * (j + 1),
            )
    return data
