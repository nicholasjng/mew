"""Registry behavior."""

from __future__ import annotations

import dataclasses

import pytest
from _helpers import family

from mew._registry import Entry, Registry, compile_name_filter, narrow_entry

_LABELS = ["n=1", "n=10", "n=100"]


def _family(name: str = "f.py::bench_fam") -> Entry:
    return family(name, _LABELS)


_PLAIN = Entry(name="f.py::bench_fam", fn=lambda s: None)


def _names(entries: list[Entry]) -> list[str]:
    return [e.name for e in entries]


@pytest.mark.parametrize(
    ("entry", "pattern", "cases"),
    [
        # A plain benchmark is all or nothing.
        (_PLAIN, "bench_fam", None),
        (_PLAIN, "nope", []),
        # The family's own name, or a pattern every case matches, needn't narrow.
        (_family(), "bench_fam", None),
        (_family(), r"n=\d+\]", None),
        # `name[label]` is addressable.
        (_family(), r"bench_fam\[n=100\]", [2]),
    ],
)
def test_narrow_entry(entry, pattern, cases):
    """`narrow_entry` returns a copy limited to the matching cases, the whole entry, or `None`."""
    narrowed = narrow_entry(entry, [compile_name_filter(pattern)])
    # An entry without cases left is dropped, and one with every case stays whole.
    assert narrowed == (None if cases == [] else dataclasses.replace(entry, _cases=cases))
    assert entry._cases is None  # a narrowed view is a copy


def test_narrow_entry_ors_its_filters_and_narrows_views_further():
    """One `narrow_entry` call ORs its filters; narrowing a view again keeps cases both select."""
    # One call ORs its filters, which selects cases 0 and 2.
    view = narrow_entry(_family(), [compile_name_filter("n=1]"), compile_name_filter("n=100]")])
    assert view is not None and view._cases == [0, 2]
    # Narrowing the view again keeps only cases both select, as `-k` and a
    # `path::filter` do in the CLI.
    narrowed = narrow_entry(view, [compile_name_filter("n=10")])
    assert narrowed is not None and narrowed._cases == [2]


def test_filter_pattern_is_a_regex_unless_literal():
    """`Registry.filter` reads the pattern as a regex unless `literal=True`; a bad regex raises."""
    r = Registry()
    r.add(_family())
    assert r.filter("bench_fam[n=10]") == []  # brackets are a character class
    (narrowed,) = r.filter("bench_fam[n=10]", literal=True)
    assert narrowed._cases == [1]
    with pytest.raises(ValueError, match="invalid benchmark filter pattern"):
        r.filter("bench_fam[")


def test_filter_tags_select_any_tag_and_combine_with_the_pattern():
    """`Registry.filter` keeps entries with any given tag that also match the pattern."""
    r = Registry()
    for name, tags in [("foo::a", {"io"}), ("bar::b", {"cpu"}), ("foo::c", {"io", "slow"})]:
        r.add(Entry(name=name, fn=lambda s: None, tags=frozenset(tags)))
    r.add(Entry(name="foo::d", fn=lambda s: None))
    assert _names(r.filter(tags=["io", "cpu"])) == ["foo::a", "bar::b", "foo::c"]
    assert _names(r.filter("foo", tags=["io", "cpu"])) == ["foo::a", "foo::c"]
