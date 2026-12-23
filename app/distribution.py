"""Compute exact quartiles from sorted daily blocks without loading every reading."""
from collections import Counter
from itertools import batched


def partition(values, blocks):
    """Keep bounds and sizes in the summary. Only mixed blocks need a payload."""
    ranges = []
    for group in batched(sorted(values), 256):
        key = None
        if group[0] != group[-1]:
            key = f'b{len(blocks)}'
            blocks[key] = list(group)
        ranges.append((group[0], group[-1], len(group), key))
    return ranges


def ranked(counts, rank):
    """Value at a zero-based rank in a frequency table."""
    for value in sorted(counts):
        rank -= counts[value]
        if rank < 0:
            return value
    raise ValueError('incomplete quality summary')


def percentiles(parts, quarters, fetch):
    """Inclusive quartiles (2 is the median). Each part belongs to one station-day."""
    lower, upper = Counter(), Counter()
    for _, ranges in parts:
        for low, high, size, _ in ranges:
            lower[low] += size
            upper[high] += size
    n = lower.total()
    if not n:
        return [None] * len(quarters)
    positions = [divmod((n - 1) * q, 4) for q in quarters]
    ranks = {i for i, _ in positions}
    ranks.update(i + 1 for i, remainder in positions if remainder)
    # Replacing each block by its minimum or maximum bounds the true rank.
    bounds = {k: (ranked(lower, k), ranked(upper, k)) for k in ranks}
    values = {k: low for k, (low, high) in bounds.items() if low == high}
    for day_id, ranges in parts:
        keys = [key for low, high, _, key in ranges if key is not None and
                any(a != b and low <= b and high >= a for a, b in bounds.values())]
        if not keys:
            continue
        # Refine both bounds together, loading each relevant block only once.
        blocks = fetch(day_id, keys)
        if blocks.keys() != set(keys):
            raise ValueError('missing quality data for ' + day_id)
        for low, _, size, key in ranges:
            if key in blocks:
                lower[low] -= size
                lower.update(blocks[key])
    for k in ranks - values.keys():
        values[k] = ranked(lower, k)
    return [(values[i] * (4 - r) + values[i + 1] * r) / 4 if r else values[i]
            for i, r in positions]
