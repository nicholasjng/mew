// Python adapter for Google Benchmark's reporter interface.

#include <benchmark/benchmark.h>
#include <nanobind/nanobind.h>
#include <nanobind/stl/string.h>
#include <nanobind/stl/vector.h>

#include <cstdio>
#include <exception>
#include <string>
#include <utility>
#include <vector>

#include "abort.h"
#include "bindings.h"
#include "timeout.h"

namespace nb = nanobind;
using namespace nb::literals;

namespace mew {
namespace {

using benchmark::BenchmarkReporter;
using Run = BenchmarkReporter::Run;
using Context = BenchmarkReporter::Context;

// Per-iteration time in nanoseconds from GB's accumulated seconds.
// Rows use this one unit, whatever GB's time unit.
double per_iteration_ns(double accumulated_seconds, benchmark::IterationCount iterations) {
    double ns = accumulated_seconds * 1e9;
    return iterations != 0 ? ns / static_cast<double>(iterations) : ns;
}

nb::dict memory_block(const Run& r) {
    const auto& mem = r.memory_result;
    nb::dict d;
    d["peak_bytes"] = mem.max_bytes_used;
    d["total_allocations"] = mem.num_allocs;
    d["iterations"] = mem.memory_iterations;
    d["allocations_per_iteration"] = r.allocs_per_iter;
    // The tombstone means not measured.
    // Omitted, where GB would write INT64_MAX.
    if (mem.total_allocated_bytes != benchmark::MemoryManager::TombstoneValue)
        d["total_bytes"] = mem.total_allocated_bytes;
    if (mem.net_heap_growth != benchmark::MemoryManager::TombstoneValue)
        d["net_heap_growth"] = mem.net_heap_growth;
    return d;
}

// The registered name (`name[label]` for a family case) plus `/threads:N`, without the suffixes GB
// adds for options, such as `/min_time:0.5`.
std::string addressable_name(const Run& r) {
    std::string name = r.run_name.function_name;
    if (!r.run_name.threads.empty()) name += "/" + r.run_name.threads;
    return name;
}

// `params` maps a registered name (`name[label]` for a family case) to its case's parameters,
// already encoded for JSON by the runner, and `versions` to its version string or None.
nb::dict run_to_dict(const Run& r, const nb::dict& params, const nb::dict& versions) {
    nb::dict d;
    d["name"] = addressable_name(r);
    nb::str registered(r.run_name.function_name.c_str());
    d["version"] = versions.get(registered, nb::none());
    // Copied per row, so a reporter editing one row's params can't change another's.
    nb::object case_params = params.get(registered, nb::none());
    d["params"] = case_params.is_none() ? nb::dict() : case_params.attr("copy")();
    d["repetition"] = r.repetition_index;
    d["repetitions"] = r.repetitions;
    d["threads"] = r.threads;
    d["iterations"] = r.iterations;
    d["real_time"] = per_iteration_ns(r.real_accumulated_time, r.iterations);
    d["cpu_time"] = per_iteration_ns(r.cpu_accumulated_time, r.iterations);
    d["label"] = r.report_label;
    if (r.skipped == benchmark::internal::NotSkipped) {
        d["skip"] = nb::none();
    } else {
        nb::dict skip;
        skip["reason"] = r.skipped == benchmark::internal::SkippedWithError ? "error" : "skipped";
        skip["message"] = r.skip_message;
        d["skip"] = skip;
    }
    // A list of records rather than a name-to-value map, so readers like DuckDB infer one type
    // whichever counters a file has.
    nb::list counters;
    for (const auto& [name, c] : r.counters) {
        nb::dict counter;
        counter["name"] = name;
        counter["value"] = c.value;
        // Display hints, only for counters that aren't plain decimal numbers.
        nb::dict format;
        if (c.oneK == benchmark::Counter::kIs1024) format["one_k"] = 1024;
        if (c.flags & benchmark::Counter::kIsRate) {
            format["rate"] = true;
            if (c.flags & benchmark::Counter::kInvert) format["inverted"] = true;
        }
        if (c.flags & benchmark::Counter::kStringifyExponent) format["exponent"] = true;
        if (format.size() > 0) counter["format"] = format;
        counters.append(counter);
    }
    d["counters"] = counters;
    // GB stamps the memory result on the Run, and mew's patch the profiler one.
    // A memory manager that measured nothing leaves its tombstone in num_allocs.
    // Both blocks are always present and null without a measurement, like `skip`, so readers like
    // DuckDB find the column even where no profiler ran.
    bool measured = r.memory_result.memory_iterations > 0 &&
                    r.memory_result.num_allocs != benchmark::MemoryManager::TombstoneValue;
    d["memory"] = measured ? nb::object(memory_block(r)) : nb::none();
    d["cpu_profile"] = r.profile_result.json.empty()
                           ? nb::none()
                           : nb::module_::import_("json").attr("loads")(r.profile_result.json);
    return d;
}

class PyReporter final : public BenchmarkReporter {
   public:
    // Constructed and destroyed by `run_benchmarks` while it holds the GIL.
    PyReporter(nb::object py, nb::dict run_context, nb::dict params, nb::dict versions,
               nb::object capture)
        : py_(std::move(py)),
          run_context_(std::move(run_context)),
          params_(std::move(params)),
          versions_(std::move(versions)),
          capture_(std::move(capture)) {}

    bool ReportContext(const Context&) override {
        nb::gil_scoped_acquire gil;
        try {
            suspend_capture();
            py_.attr("report_context")(run_context_);
            resume_capture();
            return true;
        } catch (...) {
            set_pending_abort(std::current_exception());
            return false;
        }
    }

    void ReportRuns(const std::vector<Run>& runs) override {
        // The run is aborting.
        // Later benchmarks only report placeholder "aborted" rows, which must not reach result
        // files.
        if (abort_pending()) return;
        nb::gil_scoped_acquire gil;
        try {
            suspend_capture();
            nb::list rows;
            for (const auto& r : runs) {
                // mew reduces repetitions itself, so drop GB-side aggregates.
                if (r.run_type == Run::RT_Aggregate) continue;
                rows.append(run_to_dict(r, params_, versions_));
            }
            // Google Benchmark reports a benchmark's aggregates as a batch of their own.
            if (rows.size() > 0) py_.attr("report_results")(rows);
            resume_capture();
        } catch (...) {
            set_pending_abort(std::current_exception());
        }
    }

    void Finalize() override {
        nb::gil_scoped_acquire gil;
        try {
            // Left suspended.
            // The run is over and the caller closes the capture.
            suspend_capture();
            py_.attr("finalize")();
        } catch (...) {
            set_pending_abort(std::current_exception());
        }
    }

   private:
    // Both flush C stdio first, so output buffered while redirected stays on its side.
    void suspend_capture() {
        if (capture_.is_none()) return;
        std::fflush(nullptr);
        capture_.attr("suspend")();
    }
    void resume_capture() {
        if (capture_.is_none()) return;
        std::fflush(nullptr);
        capture_.attr("resume")();
    }

    nb::object py_;
    // mew's run and provenance block, reported instead of GB's Context.
    nb::dict run_context_;
    // Registered name to case parameters, and to version.
    // See run_to_dict.
    nb::dict params_;
    nb::dict versions_;
    // mew._runner._OutputCapture, or None.
    // Suspended around every callback so reporters write to the real streams.
    nb::object capture_;
};

}  // namespace

void register_reporter(nb::module_& m) {
    m.def(
        "run_benchmarks",
        [](std::vector<std::string> argv, nb::object reporter, nb::dict run_context,
           nb::dict params, nb::dict versions, nb::object capture, double timeout, int stderr_fd) {
            // GB only shuffles the char** array, never writes into the strings.
            std::vector<char*> argp;
            argp.reserve(argv.size());
            for (auto& s : argv) argp.push_back(s.data());

            int argc = (int)argp.size();
            // Flags are parsed on every call, so each call's argv takes effect.
            // A `--help` in argv exits the process, as GB documents.
            benchmark::Initialize(&argc, argp.data());

            PyReporter pr(std::move(reporter), std::move(run_context), std::move(params),
                          std::move(versions), std::move(capture));
            size_t count;
            {
                nb::gil_scoped_release release;
                count = run_with_timeout(pr, timeout, stderr_fd);
            }

            // Not cleared here.
            // Callers clear before registering, and an atexit hook at teardown, so the registered
            // callables stay alive until then.

            if (auto abort = take_pending_abort()) {
                std::rethrow_exception(abort);
            }
            return count;
        },
        "argv"_a, "reporter"_a, "run_context"_a = nb::dict(), "params"_a = nb::dict(),
        "versions"_a = nb::dict(), "capture"_a = nb::none(), "timeout"_a = 0.0, "stderr_fd"_a = -1,
        "Initialize Google Benchmark with `argv` and run all registered benchmarks,\n"
        "reporting through `reporter`.\n"
        "`params` maps a registered name to its case's parameters, and `versions` to\n"
        "its version, both stamped on its rows.\n"
        "`capture` (an active mew._runner._OutputCapture) is suspended around every\n"
        "reporter callback, so reporters write to the real stdout/stderr.\n"
        "Returns the number of benchmarks run.");
}

}  // namespace mew
