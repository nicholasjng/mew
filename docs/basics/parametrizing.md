# Parametrizing benchmarks

To measure an operation on several inputs, register a family of cases with {func}`mew.parametrize` instead of writing one function per input.

## Parameter lists

`@mew.parametrize` takes one dictionary of keyword arguments per case:

```python
@mew.parametrize([{"n": 100}, {"n": 1000}])
def bench_sorted(state: mew.State, n: int) -> None:
    data = list(range(n, 0, -1))
    for _ in state:
        sorted(data)
```

Each dictionary becomes a separate benchmark, named after the function and its arguments:

```console
$ mew list
benchmarks/bench_sort.py::bench_sorted[n=100]
benchmarks/bench_sort.py::bench_sorted[n=1000]
```

Every result also stores its case's arguments in its `params` field.

## Combining parameters

When inputs vary along independent axes, {func}`mew.grid` builds every combination:

```python
@mew.parametrize(mew.grid(n=[100, 1000], reverse=[False, True]))
def bench_sort_cases(state: mew.State, n: int, reverse: bool) -> None:
    data = list(range(n, 0, -1))
    for _ in state:
        sorted(data, reverse=reverse)
```

This produces four cases, with the last axis varying fastest:

```console
$ mew list -k bench_sort_cases
benchmarks/bench_sort.py::bench_sort_cases[n=100-reverse=False]
benchmarks/bench_sort.py::bench_sort_cases[n=100-reverse=True]
benchmarks/bench_sort.py::bench_sort_cases[n=1000-reverse=False]
benchmarks/bench_sort.py::bench_sort_cases[n=1000-reverse=True]
```

A grid is a plain list of dictionaries.
Join grids with `+`, or filter one with a list comprehension when only some combinations make sense.

:::{note}
Options such as `threads` go to `@mew.parametrize` and apply to every case.
{func}`mew.grid` only builds arguments.
:::

## Labeling cases

Generated labels get unwieldy for long arguments.
Pass `ids` to name the cases yourself, with one unique label per case:

```python
@mew.parametrize([{"n": 100}, {"n": 1000}], ids=["small", "large"])
def bench_sorted(state: mew.State, n: int) -> None: ...
```

These cases are named `bench_sorted[small]` and `bench_sorted[large]`.

Next, [run a selection of benchmarks](running.md) and control how long they measure.
