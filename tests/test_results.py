"""DuckDB macros over result files: `mew_rows` and `mew_counters`."""

from __future__ import annotations

import gzip
import json
import math
from typing import assert_type

import pytest

import mew
from mew._registry import REGISTRY
from mew._reporter import JSONLReporter
from mew.results import load_macros
from mew.typing import MemoryMetrics

pytestmark = pytest.mark.skipif(
    mew._machine._is_free_threaded_build(),
    reason="DuckDB integration is only supported on GIL builds",
)


class _Memory(mew.MemoryManager):
    """Reports the two required memory figures, so the optional ones are missing."""

    def start(self) -> None:
        pass

    def stop(self) -> MemoryMetrics:
        return {"peak_bytes": 1024, "total_allocations": 5}


@pytest.fixture
def con():
    duckdb = pytest.importorskip("duckdb")
    return load_macros(duckdb.connect())


@pytest.fixture
def full(tmp_path):
    """An archive with a family, a rate counter, a NaN counter and memory figures."""
    REGISTRY.clear()

    # Manual time, as a rate over CPU time can be infinite, which is stored as null.
    # One empty iteration may take no measurable CPU time, as on Windows.
    @mew.parametrize([{"n": 1}, {"n": 10}], use_manual_time=True)
    def bench_fam(state, n):
        for _ in state:
            state.set_iteration_time(1.0)
        state.set_counter("bytes_per_second", n, flags=mew.CounterFlags.kIsRate)
        state.set_counter("nan", math.nan)

    out = tmp_path / "O'Brien full.jsonl.gz"
    mew.run(
        min_time="1x",
        reporter=JSONLReporter(output=out),
        memory_manager=_Memory(),
        context={"dataset": {"size": 1024}},
    )
    return str(out)


@pytest.fixture
def bare(tmp_path):
    """An archive without counters, params or profilers: `[]`, `{}` and `null` in every row."""
    REGISTRY.clear()

    @mew.benchmark
    def bench_bare(state):
        for _ in state:
            pass

    out = tmp_path / "O'Brien bare.jsonl"
    mew.run(min_time="1x", reporter=JSONLReporter(output=out))
    return str(out)


def test_mew_rows_types_counters_and_memory_in_every_archive(con, full, bare):
    """`mew_rows` reads counters as a struct list and memory as a struct in a full archive, a bare
    one and both, so arithmetic on them is a number or NULL, never a type error."""
    for src, expected in ((full, 2), (bare, 1), ([full, bare], 3)):
        # Even an all-null archive must support arithmetic on nested fields.
        result = con.execute(
            "SELECT memory.peak_bytes + 1, counters[1].value + 1 FROM mew_rows(?)", [src]
        ).fetchall()
        assert len(result) == expected

    rows = con.execute(
        """
        SELECT regexp_extract(name, '[^.:]+$'), params.n, context.dataset.size,
               memory.peak_bytes + 1, memory.total_bytes, len(counters)
        FROM mew_rows(?) ORDER BY ALL
        """,
        [[full, bare]],
    ).fetchall()
    assert rows == [
        ("bench_bare", None, None, None, None, 0),
        ("bench_fam[n=10]", 10, 1024, 1025, None, 2),
        ("bench_fam[n=1]", 1, 1024, 1025, None, 2),
    ]


def test_mew_counters_has_a_row_per_counter(con, full, bare):
    """`mew_counters` unnests each row's counters as `counter`, keeping the benchmark's `name`, a
    NaN as a NULL double, and no rows for an archive without counters."""
    rows = con.execute(
        """
        SELECT regexp_extract(name, '[^.:]+$'), counter, value IS NULL, format.rate,
               run.id IS NOT NULL
        FROM mew_counters(?) ORDER BY ALL
        """,
        [[full, bare]],
    ).fetchall()
    assert rows == [
        ("bench_fam[n=10]", "bytes_per_second", False, True, True),
        ("bench_fam[n=10]", "nan", True, None, True),
        ("bench_fam[n=1]", "bytes_per_second", False, True, True),
        ("bench_fam[n=1]", "nan", True, None, True),
    ]
    assert con.execute("SELECT count(*) FROM mew_counters(?)", [bare]).fetchone() == (0,)


def test_mew_rows_fails_on_an_unknown_schema(con, bare, tmp_path):
    """A row of another result schema fails the query, rather than dropping out of it."""
    duckdb = pytest.importorskip("duckdb")
    with open(bare, encoding="utf-8") as f:
        row = json.loads(f.readline())
    other = tmp_path / "v2.jsonl.gz"
    with gzip.open(other, "wt", encoding="utf-8") as f:
        f.write(json.dumps(row | {"schema": "v2"}) + "\n")
    with pytest.raises(duckdb.Error, match="mew: unsupported result schema v2"):
        con.execute("FROM mew_rows(?)", [[bare, str(other)]]).fetchall()


def test_load_macros_twice_is_harmless(con, bare):
    """Every macro is `CREATE OR REPLACE`, so loading on a connection that has them works."""
    assert load_macros(con).execute("SELECT count(*) FROM mew_rows(?)", [bare]).fetchone() == (1,)


def test_load_macros_accepts_single_statement_connections(bare):
    """A binding may accept one statement per call and return no cursor."""
    duckdb = pytest.importorskip("duckdb")
    with duckdb.connect() as db:

        class Connection:
            def execute(self, sql: str, /) -> None:
                assert len(db.extract_statements(sql)) == 1
                db.execute(sql)

        con = Connection()
        loaded = load_macros(con)
        assert_type(loaded, Connection)
        assert loaded is con
        assert db.execute("SELECT count(*) FROM mew_counters(?)", [bare]).fetchone() == (0,)


def test_macros_read_v1_archive(con, v1_archive):
    rows = con.execute(
        """
        SELECT run.name, params.n, memory.peak_bytes, counter, value
        FROM mew_counters(?) ORDER BY run.name
        """,
        [str(v1_archive)],
    ).fetchall()
    assert rows == [("base", 8, 1024, "items", 8), ("head", 8, 1024, "items", 8)]
