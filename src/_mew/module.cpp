// nanobind module entry point.

#include <benchmark/benchmark.h>
#include <nanobind/nanobind.h>

#include <thread>

#include "bindings.h"

namespace nb = nanobind;

NB_MODULE(_core, m) {
    m.doc() = "The mew C++ core (Google Benchmark bindings).";

    m.attr("BENCHMARK_COMMIT") = MEW_BENCHMARK_COMMIT;
    m.attr("BENCHMARK_VERSION") = MEW_BENCHMARK_VERSION;

    m.def(
        "warmup_free_threading",
        [] {
            // Attach one thread before Google Benchmark starts its workers.
            nb::gil_scoped_release release;
            std::thread([] { nb::gil_scoped_acquire acquire; }).join();
        },
        "Attach one native thread to initialize free-threaded CPython state.");
    m.def(
        "cpu_info",
        [] {
            const auto& cpu = benchmark::CPUInfo::Get();
            nb::dict d;
            d["num_cpus"] = cpu.num_cpus;
            d["cpu_scaling_enabled"] = cpu.scaling == benchmark::CPUInfo::ENABLED;
            return d;
        },
        "CPU count, and whether frequency scaling was detected (sysfs on Linux, sysctl on macOS).");

    mew::register_reporter(m);
    mew::register_state(m);
    mew::register_registry(m);
    mew::register_managers(m);
}
