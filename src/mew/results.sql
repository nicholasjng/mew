-- DuckDB table macros over mew result files. Load them with
-- mew.results.load_macros(con), or `.read` this file in the DuckDB CLI.

-- One row per stored row, with counters and memory typed in every file.
-- src: anything read_json takes, a path, a glob, or a list of paths.
CREATE OR REPLACE MACRO mew_rows(src) AS TABLE
SELECT * REPLACE (
  counters::STRUCT(
    name VARCHAR, value DOUBLE,
    format STRUCT(one_k BIGINT, rate BOOLEAN, inverted BOOLEAN, exponent BOOLEAN)
  )[] AS counters,
  memory::STRUCT(
    peak_bytes BIGINT, total_allocations BIGINT, iterations BIGINT,
    allocations_per_iteration DOUBLE, total_bytes BIGINT, net_heap_growth BIGINT
  ) AS memory
)
FROM read_json(src, union_by_name := true)
WHERE CASE WHEN schema = 'v1' THEN true
           ELSE error('mew: unsupported result schema ' || coalesce(schema, 'null')) END;

-- mew: next statement
-- One row per counter, with every other column of its row. The counter's
-- name is `counter`, since `name` is the benchmark's.
CREATE OR REPLACE MACRO mew_counters(src) AS TABLE
SELECT * EXCLUDE (counters, c), c.name AS counter, c.value, c.format
FROM (SELECT *, unnest(counters) AS c FROM mew_rows(src));
