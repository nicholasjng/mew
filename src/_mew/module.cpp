// nanobind module entry point.

#include <benchmark/benchmark.h>
#include <nanobind/nanobind.h>

#include <thread>

namespace nb = nanobind;

void register_state(nb::module_& m);
void register_registry(nb::module_& m);
void register_reporter(nb::module_& m);
void register_managers(nb::module_& m);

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

    register_reporter(m);
    register_state(m);
    register_registry(m);
    register_managers(m);
}
