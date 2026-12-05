# Profiling native code

A Python profile can show that a NumPy call or compiled extension takes most of the time, but not what happens inside it.
A system profiler samples native stacks as well.

## Selecting one workload

A system profiler records the whole process, so run a single benchmark for several seconds:

```console
$ mew list
$ mew run benchmarks/bench_sort.py -F -k bench_sorted --min-time 5s --repetitions 1
```

Use the full `name[label]` of a parametrized case, and keep `-F` so that brackets match literally.
Several seconds of measurement make startup a small part of the recording.

:::{note}
The recording includes imports, setup, and Google Benchmark's calibration.
Look at the stacks below the benchmark function to find the timed work.
Then measure any change again without the profiler.
:::

## Recording a profile

::::{tab-set}

:::{tab-item} py-spy
[py-spy](https://github.com/benfred/py-spy#can-py-spy-profile-native-extensions) samples native stacks on Linux and Windows, but not on macOS:

```console
$ py-spy record --native --format speedscope -o profile.json -- \
    python -m mew.cli run benchmarks/bench_sort.py -F -k bench_sorted \
    --min-time 5s --repetitions 1 --no-capture
```

Open `profile.json` in [speedscope](https://www.speedscope.app/).
In a Linux container, py-spy needs permission to use `ptrace`.
:::

:::{tab-item} perf (Linux)
Install your distribution's `perf` package and make sure performance events may be recorded:

```console
$ perf record -F 1000 -g -- \
    python -m mew.cli run benchmarks/bench_sort.py -F -k bench_sorted \
    --min-time 5s --repetitions 1 --no-capture
$ perf report
```

If stacks don't unwind correctly, check the call-graph settings and how the extension was built.
:::

:::{tab-item} Instruments (macOS)
With Xcode installed, launch the benchmark from Instruments with the Time Profiler template, or record from the command line:

```console
$ xctrace record --template "Time Profiler" --output bench.trace \
    --launch -- "$PWD/.venv/bin/python" -m mew.cli run \
    benchmarks/bench_sort.py -F -k bench_sorted \
    --min-time 5s --repetitions 1 --no-capture
$ open bench.trace
```

Adjust the interpreter path to the environment that contains mew and your dependencies.
:::

::::

:::{tip}
Build the extension with debug symbols to get readable native function names.
:::
