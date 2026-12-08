# Building from source

`mew` is built with CMake using [scikit-build-core](https://scikit-build-core.readthedocs.io/), and the C++ extension uses [nanobind](https://nanobind.readthedocs.io/).

## Prerequisites

- Python 3.11+
- CMake ≥ 3.21
- A C++20 compiler (Clang, GCC, MSVC).
- [`uv`](https://docs.astral.sh/uv/): recommended for environments and locking.
- [`prek`](https://github.com/j178/prek): pre-commit runner used in CI.

## One-time setup

```console
$ uv sync --all-groups --all-extras
$ uvx prek install
```

Configure the stable developer tree for C++ language servers via script:

```console
$ uv run --no-sync python scripts/configure-clangd.py
```

This copies `build/clangd/compile_commands.json` to the repository root.

## Rebuilding after a C++ change

```console
$ uv sync --reinstall-package=mew-bench  # editable install picks up the rebuilt .so
```

To check that the C++ compiles without reinstalling, build the stable developer tree directly.
The editable install does not load this tree's extension, so run the `uv sync` above before testing:

```console
$ cmake --build build/clangd
```

The normal build generates `_core.pyi` in the build tree, while installs use the checked-in, formatted copy.
After changing the native API, refresh that copy explicitly:

```console
$ cmake --build build/clangd --target update_mew_core_stub
```

GitHub CI verifies that the generated and checked-in files match.
Run the same check locally with:

```console
$ cmake --build build/clangd --target check_mew_core_stub
```

## Building without network access

A build fetches Google Benchmark from GitHub at the commit pinned in `CMakeLists.txt` and applies the patches in `patches/`.
To build offline, as for a distribution's package, point CMake at a copy of that commit's source with the patches applied in order:

```console
$ git -C /path/to/benchmark apply "$PWD"/patches/*.patch
$ CMAKE_ARGS="-DFETCHCONTENT_SOURCE_DIR_GOOGLEBENCHMARK=/path/to/benchmark" pip install .
```

CMake uses that tree as it is and doesn't patch it, so the build checks that the patches are there and stops if they're not.
mew depends on them.

## Free-threaded builds

Free-threaded Python builds a version-specific extension.
Build a separate free-threaded editable install in `.venv-ft` so it doesn't clobber the default `.venv`:

```console
$ UV_PROJECT_ENVIRONMENT=.venv-ft uv sync --python 3.14t --all-extras --group test
```

The optional `duckdb` dependency group is for GIL builds, so omit it when testing free-threaded Python.

Confirm the GIL stays disabled after importing the extension:

```console
$ .venv-ft/bin/python -c "import sys, mew._core; assert not sys._is_gil_enabled()"
```

Threaded benchmarks (the `threads` option) only run here.
On a GIL interpreter, mew skips them with a warning to avoid deadlocking on Google Benchmark's start barrier.

```console
$ UV_PROJECT_ENVIRONMENT=.venv-ft uv run --no-sync pytest
```

## Sanitizer builds

The sanitizer builds instrument the bindings and Google Benchmark in separate Debug builds, each under its own `build/` directory.
Use one sanitizer environment switch at a time, and reinstall without it to return to the Release build.
Debug builds also bounds-check the C++ standard library, with `_GLIBCXX_ASSERTIONS` for libstdc++ and libc++'s debug hardening mode, so out-of-range `operator[]` and similar misuse abort.

### AddressSanitizer

Build a separate ASAN wheel (it lands in `build/asan/`, leaving the Release wheel alone).
The same command without `MEW_ASAN` swaps the editable install back to Release:

```console
$ MEW_ASAN=1 uv sync --group test --group duckdb --reinstall-package=mew-bench
```

`uv run pytest` alone does *not* preload the ASAN runtime, so you must preload it and `libstdc++` explicitly, invoking the venv's python directly rather than through `uv run`:

```bash
PYTHONMALLOC=malloc_debug \
    LD_PRELOAD="$(gcc -print-file-name=libasan.so) $(gcc -print-file-name=libstdc++.so)" \
    ASAN_OPTIONS="detect_leaks=0:halt_on_error=1:detect_stack_use_after_return=1:strict_string_checks=1:log_path=$PWD/build/asan/report" \
    .venv/bin/python -m pytest --capture no

# for macOS, there's a wrapper script to work around SIP.
scripts/sanitizer-pytest.sh asan
```

ASAN enables stack-use-after-return and strict C-string checks.
The build defines `_GLIBCXX_SANITIZE_VECTOR`, so ASAN also catches accesses past a libstdc++ `std::vector`'s size but within its capacity, as it does for libc++ by default.
On GIL builds, `PYTHONMALLOC=malloc_debug` exposes individual Python allocations to ASAN, and CPython's debug hooks abort when an allocator is called without the GIL, as from inside a `gil_scoped_release` block.
The macOS wrapper selects this allocator unless the caller already set `PYTHONMALLOC`.
Free-threaded Python requires mimalloc, so there the wrapper selects `debug`, which keeps mimalloc and adds the hooks.
`.github/workflows/asan.yml` runs the suite on a debug CPython built with ASAN, so ASAN also sees the use-after-free a refcount bug in the bindings causes inside the interpreter.
Linux reports are saved as `build/asan/report.<pid>`.
The macOS wrapper prints its reports when pytest exits.

With Memray installed, macOS ASAN runs can stall during Memray's capture-file teardown, including with the original ASAN settings.
A focused macOS TSAN run of those integrations also terminated without a sanitizer diagnostic.
Run those optional integration tests without sanitizers.
To check the rest of the suite locally:

```console
$ scripts/sanitizer-pytest.sh asan -k 'not memray and not flamegraph'
```

### UndefinedBehaviorSanitizer

UBSAN checks undefined behavior such as signed integer overflow, invalid shifts, and misaligned pointer accesses.
Like ASAN, it instruments the bindings and Google Benchmark in a separate Debug build, in `build/ubsan/`:

```console
$ MEW_UBSAN=1 uv sync --group test --group duckdb --reinstall-package=mew-bench
```

The UBSAN build exits on its first finding.
It compiles with `-O1`, since some checks, such as GCC's object-size check, need the optimizer, and keeps the Debug build's assertions.

On Linux, preserve diagnostics outside benchmark stderr capture:

```bash
LD_PRELOAD="$(gcc -print-file-name=libubsan.so) $(gcc -print-file-name=libstdc++.so)" \
    UBSAN_OPTIONS="halt_on_error=1:print_stacktrace=1:log_path=$PWD/build/ubsan/report" \
    .venv/bin/python -m pytest --capture no
```

Reports are saved as `build/ubsan/report.<pid>`.
On macOS, the wrapper preloads the runtime and prints reports after pytest exits:

```console
$ scripts/sanitizer-pytest.sh ubsan
```

`.github/workflows/ubsan.yml` runs the Linux check on native/build changes and weekly, and prints reports even when pytest fails.

### ThreadSanitizer

Once threaded-mode benchmarks are in play, a TSAN build smokes out data races the ASAN build can't see.
It mirrors the ASAN flow (lands in `build/tsan/`, and is mutually exclusive with ASAN):

```console
$ MEW_TSAN=1 uv sync --all-extras --group test --reinstall-package=mew-bench
```

Preload the TSAN runtime when running, the same way ASAN needs preloading (`gcc -print-file-name=libtsan.so` on Linux).
On macOS, the wrapper script handles the SIP workaround:

```bash
LD_PRELOAD="$(gcc -print-file-name=libtsan.so) $(gcc -print-file-name=libstdc++.so)" \
    TSAN_OPTIONS="halt_on_error=1:detect_deadlocks=0:print_full_thread_history=1:log_path=$PWD/build/tsan/report" \
    .venv/bin/python -m pytest --capture no

# macOS
scripts/sanitizer-pytest.sh tsan
```

The wrapper and Linux job include thread-creation ancestry in TSAN reports.
The Linux job builds CPython itself with TSAN.
Instrumenting only mew cannot give complete coverage of interactions with the interpreter.

### Additional sanitizer diagnostics

Keep the normal settings for routine runs.
For a focused reproduction, append these options to the existing `ASAN_OPTIONS` or `TSAN_OPTIONS`:

| Option | Use |
| --- | --- |
| ASAN `fast_unwind_on_malloc=0` | Use the slower unwinder when allocation/free stacks are incomplete. |
| ASAN `detect_leaks=1` | On a runtime with LeakSanitizer support, check native lifetime tests for leaks at exit and establish a baseline with minimal imports first. |
| TSAN `history_size=1` | Retain more access history when a report cannot restore an earlier stack, increasing gradually at a memory cost. |

Apple's ASAN runtime rejects `detect_leaks=1`.
Use the Linux build for leak checks.

Check the installed runtime's `help=1` output before tuning history size or using newer options such as TSAN `enable_adaptive_delay=1`.
Adaptive delay perturbs scheduling to expose races and is suitable for a separate stress run.
Preserve `halt_on_error=1`, report paths, and the Linux job's CPython suppression file.
In the macOS wrapper, setting an options variable replaces its tool defaults, so include the defaults when supplying extra options.

## Google Benchmark patches

`mew` builds against a pinned Google Benchmark commit (`_mew_benchmark_default_commit` in `CMakeLists.txt`) and applies the patches in `patches/` on top of it, in order.
FetchContent runs `cmake/apply_patches.cmake` as its patch step.
A stamp file in the fetched tree records the base commit and each patch's hash.
When either changes, the script resets the tree to the pin and re-applies the whole series.

Because of the patches, the build reports Google Benchmark's version with `+mew` build metadata, for example `v1.10.0-36-ge3dbee68+mew`.
The mew version identifies the exact patch series, since the series only changes between mew releases.
A build against your own checkout (`-DFETCHCONTENT_SOURCE_DIR_GOOGLEBENCHMARK=...`) skips the patch step, so apply the series to it yourself.
mew does not compile against an unpatched tree.

### Moving the pin

1. Set `_mew_benchmark_default_commit` to the new commit.
   Existing build trees follow the new default and fetch the commit on the next configure.
2. Rebuild.
   If a patch no longer applies, the configure fails and names it.
   Rebase it in a scratch clone: check out the new pin, apply the patches before it with `git apply`, commit, redo the failing patch's change by hand, and write `git diff` back to its file.
   Repeat for each later patch that fails.
3. Run the Python suite in the default and the free-threaded environment, and once in the ASAN build, a Debug build where Google Benchmark's checks and asserts are active (see [sanitizer builds](#sanitizer-builds)).
   Refresh the stub with `update_mew_core_stub` (it embeds the version string), and update the pin in `docs/changelog.md`.

## Building the documentation

```console
$ uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
$ open docs/_build/html/index.html
```

The `-W` flag mirrors readthedocs' `fail_on_warning: true` switch.
