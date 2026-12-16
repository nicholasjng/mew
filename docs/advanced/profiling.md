# Profiling

mew can sample CPU time and track allocations for each benchmark it runs, to show where the time and memory go.

A profiler runs in an extra pass after each repetition, so it doesn't affect the timings.
The pass covers the loop, not the setup before it.
Benchmarks that fail or are skipped get no profiling pass.

## Sampling CPU time

```console
$ mew run -k sort --cpu-profiler sample --profile-dir profiles
```

`--cpu-profiler sample` adds the sample count and the hottest function to each benchmark's row.
`--profile-dir` writes the full report to `profiles/cpu/index.html`.

The built-in `sample` profiler picks a sampler that works on the running Python:

| Sampler | Python 3.11–3.14 | Python 3.15+ | Free-threaded 3.15t |
| --- | --- | --- | --- |
| `sample` | pyinstrument | Tachyon | Tachyon |
| `mew.cpu:TachyonManager` | Unsupported | Tachyon | Tachyon |
| `mew.cpu:PyinstrumentManager` | pyinstrument | pyinstrument | Unsupported |

[Tachyon](https://docs.python.org/3.15/library/profiling.sampling.html) is CPython's built-in sampling profiler and writes a flame graph.
pyinstrument writes a call tree and needs the `cpu` [extra](../installation.md#optional-profilers).

:::{note}
mew's builtin CPU sampling managers skip `state.pause()` blocks.
On free-threaded builds, mew rejects pyinstrument, because it enables the GIL.
Keep one sampler when comparing profiles across Python versions, since they attribute time differently.
:::

Both samplers see only Python frames.
Native code shows up as a wide Python frame with nothing below it.
To go deeper, refer to [Profiling native code](native-profiling.md).

## Tracking allocations

`--memory-profiler memray` tracks allocations with Memray, which needs the `memory` extra on Linux or macOS.
For example, this benchmark decodes a JSON message:

```python
import json

import mew


@mew.benchmark
def bench_decode(state: mew.State) -> None:
    message = json.dumps({"values": list(range(100))})
    for _ in state:
        json.loads(message)
```

Record a baseline and a candidate, then compare their allocations:

```console
$ mew run --memory-profiler memray --repetitions 5 -o baseline.json
$ mew run --memory-profiler memray --repetitions 5 -o candidate.json
$ mew compare --metric memory.allocations_per_iteration baseline.json candidate.json
```

The memory pass runs at most 16 iterations, after the timed run, so one-time costs such as warming caches are already paid.
Compare `allocations_per_iteration`, since the total depends on how many iterations the pass ran.
`memory.peak_bytes` is the peak of the tracked allocations, not of the whole process or a device.

:::{note}
Memory tracking continues through `state.pause()` blocks.
Allocations made directly by native code may be missing.
:::

To see where the allocations come from, write flame graphs:

```console
$ mew run -k bench_decode --memory-profiler memray --profile-dir profiles
```

`profiles/memory/index.html` links one flame graph per benchmark.
Pass `--cpu-profiler` and `--memory-profiler` together to profile both in one run.

:::{tip}
Fewer allocations do not guarantee faster code.
After a change, compare both the timings and the allocations.
:::

## Presets

When a pass collects no samples, raise `--min-time` or lower the sampling interval with a preset in `pyproject.toml`:

```toml
[tool.mew.profilers.fine]
class = "mew.cpu:TachyonManager"
interval = 1e-5
```

```console
$ mew run --cpu-profiler fine
```

`class` names the profiler as `module:Class`, or as `path.py:Class` relative to `pyproject.toml`.
The other keys are passed to it as keyword arguments.
The flags also take a class directly, which then runs with its defaults.
Every row records the preset, class, and options in `context.profilers`.

## Writing your own profiler

Subclass {class}`mew.ProfilerManager`, or {class}`mew.MemoryManager` for memory, and override the hooks you need.
This one profiles with {mod}`cProfile` and leaves out `state.pause()` regions:

```python
import cProfile
from pathlib import Path

import mew


class CProfiler(mew.ProfilerManager):
    def __init__(self) -> None:
        self.profile = cProfile.Profile()

    def after_setup_start(self) -> None:
        self.profile.enable()

    def before_teardown_stop(self) -> None:
        self.profile.disable()

    def pause(self) -> None:
        self.profile.disable()

    def resume(self) -> None:
        self.profile.enable()

    def write_outputs(self, directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        self.profile.dump_stats(directory / "profile.pstats")
```

```console
$ mew run --cpu-profiler profilers.py:CProfiler --profile-dir profiles
```

A misspelled optional hook is never called.
Mark hooks with {func}`typing.override`, and a type checker reports the misspelled ones.

The [profiling reference](../reference/api/profiling.md) documents every hook.

## Profiling from Python

Pass profiler instances to {func}`mew.run`, then write their reports:

```python
from pathlib import Path

import mew
from mew import cpu
from mew.memory import MemrayManager

profiler = cpu.manager()
mew.run(profiler_manager=profiler)
profiler.write_outputs(Path("profiles/cpu"))

tracker = MemrayManager()
mew.run(memory_manager=tracker)
tracker.write_outputs(Path("profiles/memory"))
```

:::{note}
A `MemrayManager` keeps its captures in a temporary directory, so write its reports while it still exists.
:::
