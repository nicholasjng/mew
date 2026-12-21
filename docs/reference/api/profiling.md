# Profiling

See [profiling](../../advanced/profiling.md) for CLI and Python examples.
Google Benchmark drives an extra, untimed pass per benchmark repetition using the registered managers.
Their measurements become the `memory` and `cpu_profile` blocks of a {class}`mew.typing.BenchmarkResult`.

`mew run --cpu-profiler` and `--memory-profiler` load a manager by preset or class spec, construct it with the preset's options as keyword arguments, and enter it for the run if it is a context manager.
[Profiler presets](../../advanced/profiling.md#presets) describes the specs.
Each flag fills one of Google Benchmark's slots and takes subclasses of that slot's class.
That is {class}`mew.ProfilerManager` for `--cpu-profiler` and {class}`mew.MemoryManager` for `--memory-profiler`.
From Python, pass managers to {func}`mew.run` as `profiler_manager=` and `memory_manager=`.

A custom manager only has to define the methods that start and stop it.
The other hooks do nothing unless overridden.

- A memory manager's `stop()` returns {class}`mew.typing.MemoryMetrics`, a dict of numbers with `peak_bytes` and `total_allocations` and optionally `total_bytes` and `net_heap_growth`.
  mew rounds floats up to integers.
  An optional figure set to `None` counts as omitted.
  `None` means it measured nothing, and the row stores `None` in `memory`.
  A missing required key or a nonnumeric value for a required field fails the run with `TypeError`.
  Other keys are ignored.
- A profiler's `get_result()` summary becomes the row's `cpu_profile` block, even when empty.
  A return value of `None` sets the block to `None`.
- `pause()` and `resume()` come in pairs, and a manager never stops while paused.
- `write_outputs(directory)` writes a manager's files, such as HTML reports, after the run.
  `mew run --profile-dir DIR` passes `DIR/cpu` and `DIR/memory`.

A sampler's pass that caught no sample still gets a {class}`mew.cpu.CpuProfile`, with `sample_count` 0 and no `top_function`.

```{eval-rst}
.. autoclass:: mew.MemoryManager
   :members:

.. autoclass:: mew.ProfilerManager
   :members:

.. autoclass:: mew.memory.MemrayManager
   :members:

.. autofunction:: mew.cpu.manager

.. autoclass:: mew.cpu.TachyonManager
   :members:

.. autoclass:: mew.cpu.PyinstrumentManager
   :members:

.. autoclass:: mew.cpu.CpuProfile

.. autoclass:: mew.cpu.TopFunction
```
