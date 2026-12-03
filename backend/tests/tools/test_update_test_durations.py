"""The durations refresh merges the shards' files into one sorted, rounded file."""

from tools.update_test_durations import merge_durations


def test_merges_shards_sorted_and_rounded():
    shard_1 = {"tests/b.py::test_b": 1.23456, "tests/a.py::test_a": 0.0004}
    shard_2 = {"tests/c.py::test_c": 2.5}

    merged = merge_durations([shard_1, shard_2])

    assert list(merged) == ["tests/a.py::test_a", "tests/b.py::test_b", "tests/c.py::test_c"]
    assert merged == {
        "tests/a.py::test_a": 0.0,
        "tests/b.py::test_b": 1.235,
        "tests/c.py::test_c": 2.5,
    }


def test_later_parts_override_existing_values():
    merged = merge_durations([{"t::a": 3.0}], existing={"t::a": 1.0, "t::b": 2.0})

    assert merged == {"t::a": 3.0, "t::b": 2.0}
