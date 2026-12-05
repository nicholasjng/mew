// Register Python callables with Google Benchmark.

#include <benchmark/benchmark.h>
#include <nanobind/nanobind.h>
#include <nanobind/stl/string.h>

#include <cstdint>
#include <exception>
#include <string>
#include <utility>

#include "abort.h"

namespace nb = nanobind;
using namespace nb::literals;

namespace {

// `Type: message`, without the traceback, which holds paths a shared result file
// shouldn't, led by `line N: ` for the last line in the benchmark's `file` (None
// matches none) that the traceback passed through. The traceback goes to stderr.
std::string skip_message(const nb::python_error& e, nb::handle file) noexcept {
    std::string message = "the benchmark raised an exception";
    try {
        nb::module_ traceback = nb::module_::import_("traceback");
        nb::object lines = traceback.attr("format_exception_only")(e.value());
        message = nb::cast<std::string>(nb::str("").attr("join")(lines).attr("rstrip")());
        int64_t line = 0;
        for (nb::handle frame : traceback.attr("extract_tb")(e.traceback())) {
            if (frame.attr("filename").equal(file)) nb::try_cast(frame.attr("lineno"), line);
        }
        if (line) message = "line " + std::to_string(line) + ": " + message;
        // Last, so that a stderr that can't be written to keeps the message.
        traceback.attr("print_exception")(e.value());
    } catch (const std::exception&) {
    }
    return message;
}

// Apply mew's normalized benchmark options (see mew._options.normalize_options).
// Keys absent from `options` keep Google Benchmark's defaults.
void apply_options(benchmark::Benchmark* b, const nb::dict& options) {
    auto get = [&](const char* key) -> nb::handle {
        return options.contains(key) ? nb::handle(options[key]) : nb::handle();
    };
    auto flag = [&](const char* key) {
        nb::handle v = get(key);
        return v && nb::cast<bool>(v);
    };
    if (auto v = get("min_time")) b->MinTime(nb::cast<double>(v));
    if (auto v = get("min_warmup_time")) b->MinWarmUpTime(nb::cast<double>(v));
    if (auto v = get("iterations")) b->Iterations(nb::cast<benchmark::IterationCount>(v));
    if (auto v = get("repetitions")) b->Repetitions(nb::cast<int>(v));
    if (flag("use_real_time")) b->UseRealTime();
    if (flag("use_manual_time")) b->UseManualTime();
    if (flag("measure_process_cpu_time")) b->MeasureProcessCPUTime();
    // GB accumulates: one Threads() call per count runs the benchmark once each.
    if (auto v = get("threads")) {
        for (nb::handle n : v) b->Threads(nb::cast<int>(n));
    }
}

}  // namespace

void register_registry(nb::module_& m) {
    m.def(
        "register_benchmark",
        [](const std::string& name, nb::callable fn, nb::dict options, nb::object file) {
            // GB owns the lambda until clear_registered_benchmarks(). The Benchmark
            // pointer stays here, so Python never holds one that a clear invalidates.
            benchmark::Benchmark* b = benchmark::RegisterBenchmark(
                name, [fn = std::move(fn), file = std::move(file)](benchmark::State& s) {
                    // Avoid Python calls while an abort is pending.
                    if (mew_abort_pending()) {
                        s.SkipWithError("aborted");
                        return;
                    }
                    nb::gil_scoped_acquire gil;
                    try {
                        fn(nb::cast(&s, nb::rv_policy::reference));
                        // A return or break in the final iteration leaves the timer
                        // running with a complete iteration count, which GB would
                        // report as a near-zero time.
                        if (s.in_timed_section()) {
                            s.SkipWithError("benchmark loop not completed");
                        }
                    } catch (nb::python_error& e) {
                        s.SkipWithError(skip_message(e, file));
                        // BaseException-only (KeyboardInterrupt, SystemExit) must
                        // stop the whole run, not skip one benchmark.
                        if (!e.matches(PyExc_Exception)) {
                            mew_set_pending_abort(std::current_exception());
                        }
                    } catch (const std::exception& e) {
                        s.SkipWithError(e.what());
                    }
                });
            apply_options(b, options);
        },
        "name"_a, "fn"_a, "options"_a = nb::dict(), "file"_a = nb::none(),
        "Register `fn` as a benchmark under `name`, with mew's normalized benchmark options.\n"
        "`file` is its source file, whose line a raised exception's skip message names.");

    m.def("clear_registered_benchmarks", &benchmark::ClearRegisteredBenchmarks,
          "Drop all previously registered benchmarks from the global registry.");
}
