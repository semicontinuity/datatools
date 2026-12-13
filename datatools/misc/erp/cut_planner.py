#!/usr/bin/env python3
"""Optimal one-dimensional cut planner.

Read required piece lengths from stdin (one per line) and a blank bar length
from the command line.  The planner finds a cutting plan that uses the
smallest possible number of blank bars.

This is the classical bin-packing problem: required pieces are items, blank
bars are bins.  A best-fit-decreasing solution provides an initial upper
bound, then a branch-and-bound search proves optimality (or finds a better
solution).  The search is exact, so its worst-case running time is
exponential; it is intended for ordinary workshop cutting lists rather than
thousands of pieces.

Output is formatted JSON: an array of bars, where each inner array contains
the cut lengths for one blank bar and fits on a single line::

    $ printf '2500\n1800\n1200\n900\n' | ./cut_planner.py 6000
    [
      [2500, 1800, 1200],
      [900]
    ]
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Iterable, Sequence


@dataclass(frozen=True)
class CutPlan:
    """A cutting plan: the pieces assigned to each purchased blank bar."""

    blank_length: Decimal
    bars: tuple[tuple[Decimal, ...], ...]

    @property
    def blank_count(self) -> int:
        return len(self.bars)

    @property
    def used_length(self) -> Decimal:
        return sum((piece for bar in self.bars for piece in bar), Decimal(0))

    @property
    def purchased_length(self) -> Decimal:
        return self.blank_length * self.blank_count

    @property
    def waste(self) -> Decimal:
        return self.purchased_length - self.used_length

    @property
    def utilization(self) -> float:
        if not self.bars:
            return 0.0
        return float(self.used_length / self.purchased_length)

    def to_text(self) -> str:
        """Formatted JSON array of bars, one inner array per line."""
        if not self.bars:
            return "[]"
        rows = [
            "  [" + ", ".join(_format_decimal(piece) for piece in bar) + "]"
            for bar in self.bars
        ]
        return "[\n" + ",\n".join(rows) + "\n]"


def _format_decimal(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _to_decimal(value: Decimal | int | float | str) -> Decimal:
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, bool):
        raise TypeError("boolean is not a valid length")
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, float):
        result = Decimal(str(value))
    elif isinstance(value, str):
        try:
            result = Decimal(value.strip())
        except InvalidOperation:
            raise ValueError(f"invalid number: {value!r}") from None
    else:
        raise TypeError(f"unsupported length type: {type(value).__name__}")
    if not result.is_finite():
        raise ValueError(f"length must be finite: {value!r}")
    return result


def _decimal_places(value: Decimal) -> int:
    return max(0, -value.as_tuple().exponent)


def parse_lengths(text: str) -> list[Decimal]:
    """Parse one required length per line, ignoring blanks and # comments."""
    lengths: list[Decimal] = []
    for line_number, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        try:
            lengths.append(_to_decimal(line))
        except (TypeError, ValueError):
            raise ValueError(
                f"line {line_number}: invalid length {line!r}"
            ) from None
    return lengths


def _validate_lengths(lengths: Sequence[Decimal], blank_length: Decimal) -> None:
    if blank_length <= 0:
        raise ValueError("blank length must be positive")
    for length in lengths:
        if length <= 0:
            raise ValueError(
                f"required length must be positive: {_format_decimal(length)}"
            )
        if length > blank_length:
            raise ValueError(
                f"required length {_format_decimal(length)} exceeds "
                f"blank length {_format_decimal(blank_length)}"
            )


def _best_fit_decreasing(items: Sequence[int], capacity: int) -> list[list[int]]:
    """Greedy upper bound: place each piece in the tightest fitting bar."""
    bins: list[list[int]] = []
    free: list[int] = []
    for item in items:
        best = -1
        for index, remaining in enumerate(free):
            if item <= remaining and (best < 0 or remaining < free[best]):
                best = index
        if best < 0:
            bins.append([item])
            free.append(capacity - item)
        else:
            bins[best].append(item)
            free[best] -= item
    return bins


def _lower_bound(items: Sequence[int], capacity: int) -> int:
    """Martello-Toth style lower bound on the number of required bins."""
    total = sum(items)
    bound = (total + capacity - 1) // capacity
    bound = max(bound, sum(1 for item in items if 2 * item > capacity))

    # L2 bound: for every alpha, items larger than capacity - alpha cannot
    # share a bin with items of size at least alpha (and two such large items
    # cannot share with each other).
    half = capacity // 2
    alphas = {item for item in items if item <= half}
    alphas.add(half)
    for alpha in alphas:
        large = 0
        medium_sum = 0
        medium_count = 0
        small_sum = 0
        for item in items:
            if item > capacity - alpha:
                large += 1
            elif 2 * item > capacity:
                medium_sum += item
                medium_count += 1
            elif item >= alpha:
                small_sum += item
        extra = medium_sum + small_sum - medium_count * capacity
        if extra > 0:
            bound = max(
                bound,
                large + medium_count + (extra + capacity - 1) // capacity,
            )
    return bound


def _try_pack(
    items: Sequence[int], capacity: int, bin_count: int
) -> list[list[int]] | None:
    """Try to pack all items into exactly bin_count bars, exactly."""
    item_count = len(items)
    suffix_sum = [0] * (item_count + 1)
    for index in range(item_count - 1, -1, -1):
        suffix_sum[index] = suffix_sum[index + 1] + items[index]

    bins: list[list[int]] = [[] for _ in range(bin_count)]
    loads = [0] * bin_count
    failed: set[tuple[int, tuple[int, ...]]] = set()

    def search(index: int) -> bool:
        if index == item_count:
            return True

        free_space = bin_count * capacity - sum(loads)
        if suffix_sum[index] > free_space:
            return False

        state = (index, tuple(sorted(loads, reverse=True)))
        if state in failed:
            return False

        item = items[index]

        # If the item exactly fills a bar, placing it there is always safe:
        # any solution can be rearranged to do so.
        for bar_index, load in enumerate(loads):
            if load + item == capacity:
                loads[bar_index] = capacity
                bins[bar_index].append(item)
                if search(index + 1):
                    return True
                bins[bar_index].pop()
                loads[bar_index] = load
                failed.add(state)
                return False

        seen_loads: set[int] = set()
        for bar_index in sorted(
            range(bin_count), key=lambda candidate: loads[candidate], reverse=True
        ):
            load = loads[bar_index]
            if load in seen_loads:
                continue
            seen_loads.add(load)
            if load + item > capacity:
                continue
            loads[bar_index] = load + item
            bins[bar_index].append(item)
            if search(index + 1):
                return True
            bins[bar_index].pop()
            loads[bar_index] = load

        failed.add(state)
        return False

    if search(0):
        return [bar for bar in bins if bar]
    return None


def _solve_integer(items: Sequence[int], capacity: int) -> list[list[int]]:
    """Return an optimal partition of integer item lengths into bins."""
    sorted_items = sorted(items, reverse=True)
    if not sorted_items:
        return []

    best = _best_fit_decreasing(sorted_items, capacity)
    lower_bound = _lower_bound(sorted_items, capacity)
    if lower_bound >= len(best):
        return best

    for bin_count in range(lower_bound, len(best)):
        packed = _try_pack(sorted_items, capacity, bin_count)
        if packed is not None:
            return packed
    return best


def plan_cuts(
    required_lengths: Iterable[Decimal | int | float | str],
    blank_length: Decimal | int | float | str,
) -> CutPlan:
    """Compute a plan using the minimum number of blank bars.

    Lengths may be integers, floats, strings, or ``Decimal`` values.  They are
    scaled to integers internally so that decimal input is handled exactly.
    Raises ``ValueError`` for non-positive lengths or pieces longer than a
    blank bar.
    """
    blank = _to_decimal(blank_length)
    required = [_to_decimal(length) for length in required_lengths]
    _validate_lengths(required, blank)

    if not required:
        return CutPlan(blank, ())

    scale = max(_decimal_places(value) for value in [blank, *required])
    factor = 10 ** scale
    capacity = int(blank * factor)
    items = [int(length * factor) for length in required]

    bars = _solve_integer(items, capacity)
    bars.sort(key=lambda bar: (sum(bar), tuple(bar)), reverse=True)

    decimal_bars = tuple(
        tuple(Decimal(piece).scaleb(-scale) for piece in bar) for bar in bars
    )
    return CutPlan(blank, decimal_bars)


def _positive_decimal(text: str) -> Decimal:
    try:
        value = _to_decimal(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None
    if value <= 0:
        raise argparse.ArgumentTypeError("blank length must be positive")
    return value


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Compute an optimal cut plan for required bar lengths read from "
            "stdin, minimizing the number of blank bars."
        )
    )
    parser.add_argument(
        "blank_length",
        type=_positive_decimal,
        help="length of each blank bar (e.g. 6000)",
    )
    args = parser.parse_args(argv)

    try:
        required = parse_lengths(sys.stdin.read())
        plan = plan_cuts(required, args.blank_length)
    except ValueError as error:
        parser.error(str(error))

    print(plan.to_text())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
