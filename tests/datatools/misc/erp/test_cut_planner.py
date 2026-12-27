import json
import random
import subprocess
import sys
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from datatools.misc.erp.cut_planner import parse_lengths, plan_cuts

SCRIPT = (
    Path(__file__).resolve().parents[4]
    / "datatools"
    / "misc"
    / "erp"
    / "cut_planner.py"
)


def _brute_force_min_bins(items, capacity):
    """Exhaustive subset-DP oracle used to validate the branch-and-bound."""
    item_count = len(items)
    best_for_mask = [item_count] * (1 << item_count)
    best_for_mask[0] = 0

    for mask in range(1, 1 << item_count):
        first_bit = mask & -mask
        first = first_bit.bit_length() - 1
        rest = mask ^ first_bit
        best = item_count
        subset = rest
        while True:
            total = items[first]
            bits = subset
            while bits:
                bit = bits & -bits
                total += items[bit.bit_length() - 1]
                bits ^= bit
            if total <= capacity:
                best = min(best, 1 + best_for_mask[rest ^ subset])
            if subset == 0:
                break
            subset = (subset - 1) & rest
        best_for_mask[mask] = best

    return best_for_mask[-1]


def test_matches_exhaustive_optimum_on_small_random_cases():
    random_source = random.Random(20261213)
    for _ in range(60):
        capacity = random_source.randint(3, 15)
        item_count = random_source.randint(1, 9)
        items = [random_source.randint(1, capacity) for _ in range(item_count)]

        plan = plan_cuts(items, capacity)

        assert plan.blank_count == _brute_force_min_bins(items, capacity), (
            capacity,
            items,
        )


def test_plan_is_optimal_even_when_greedy_is_not():
    # Best-fit-decreasing needs 3 blanks here, but 2 are enough:
    # 6 + 4 + 2 = 12 and 5 + 4 + 3 = 12.
    plan = plan_cuts([6, 5, 4, 4, 3, 2], 12)

    assert plan.blank_count == 2
    assert plan.waste == 0
    assert all(sum(bar) <= 12 for bar in plan.bars)
    assert sorted(
        int(piece) for bar in plan.bars for piece in bar
    ) == [2, 3, 4, 4, 5, 6]


def test_output_is_json_with_one_inner_array_per_line():
    text = plan_cuts([2500, 1800, 1200], 6000).to_text()
    assert text == "[\n  [2500, 1800, 1200]\n]"
    assert json.loads(text) == [[2500, 1800, 1200]]

    assert plan_cuts([4, 4], 5).to_text() == "[\n  [4],\n  [4]\n]"


def test_decimal_lengths_are_handled_exactly():
    plan = plan_cuts(["2.5", "2.5", "1.25"], "5")

    assert plan.bars == (
        (Decimal("2.5"), Decimal("2.5")),
        (Decimal("1.25"),),
    )
    assert plan.to_text() == (
        "[\n"
        "  [2.5, 2.5],\n"
        "  [1.25]\n"
        "]"
    )


def test_empty_input_needs_no_blanks():
    plan = plan_cuts([], 6000)

    assert plan.blank_count == 0
    assert plan.to_text() == "[]"


def test_parse_lengths_ignores_blanks_and_comments():
    assert parse_lengths("1000\n\n# comment\n 2000 # trailing comment\n") == [
        Decimal("1000"),
        Decimal("2000"),
    ]


def test_piece_longer_than_blank_is_rejected():
    try:
        plan_cuts([7000], 6000)
    except ValueError as error:
        assert "exceeds" in str(error)
    else:
        raise AssertionError("expected ValueError")


def test_cli_reads_lengths_from_stdin():
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "10"],
        input="6\n4\n5\n",
        text=True,
        capture_output=True,
        check=True,
    )

    assert result.stdout == "[\n  [6, 4],\n  [5]\n]\n"
