// Python adapters for Google Benchmark's process-global managers.

#include "managers.h"

#include <benchmark/benchmark.h>
#include <nanobind/nanobind.h>
#include <nanobind/stl/string.h>

#include <atomic>
#include <cmath>
#include <exception>
#include <string>
#include <utility>

#include "abort.h"
#include "bindings.h"

namespace nb = nanobind;
using namespace nb::literals;

namespace mew {
namespace {

void abort_with_type_error(const std::string& message) {
    set_pending_abort(std::make_exception_ptr(nb::type_error(message.c_str())));
}

// The `, got <type>` suffix of an error message.
std::string got(nb::handle value) { return ", got " + nb::cast<std::string>(nb::inst_name(value)); }

// Calls the Python manager's hooks.
// A failing hook aborts the run instead of unwinding through Google Benchmark.
// The caller holds the GIL.
class PyManager {
   public:
    explicit PyManager(nb::object obj) : py_(std::move(obj)) {}
    ~PyManager() {
        nb::gil_scoped_acquire gil;
        py_.reset();
    }

   protected:
    nb::object call(const char* name) {
        try {
            return py_.attr(name)();
        } catch (...) {
            set_pending_abort(std::current_exception());
            return nb::none();
        }
    }

    // For optional hooks, returns None if the manager has no such hook.
    nb::object call_optional(const char* name) {
        return nb::hasattr(py_, name) ? call(name) : nb::none();
    }

   private:
    nb::object py_;
};

class PyMemoryManager final : public benchmark::MemoryManager, public PyManager {
   public:
    using PyManager::PyManager;

    void Start() override {
        nb::gil_scoped_acquire gil;
        call("start");
    }

    void Stop(Result& out) override {
        auto fail = [](const std::string& problem) {
            abort_with_type_error("memory manager stop(): " + problem);
        };
        nb::gil_scoped_acquire gil;
        nb::object r = call("stop");
        // Nothing measured, the tombstone keeps the memory block out of the row.
        if (r.is_none()) {
            out.num_allocs = TombstoneValue;
            return;
        }
        if (!nb::isinstance<nb::dict>(r)) return fail("expected a dict or None" + got(r));
        auto metrics = nb::borrow<nb::dict>(r);
        // An optional figure that is omitted or None keeps its tombstone and stays out of the row.
        struct Figure {
            const char* key;
            int64_t& slot;
            bool required = false;
        };
        for (auto [key, slot, required] : {
                 Figure{.key = "total_allocations", .slot = out.num_allocs, .required = true},
                 Figure{.key = "peak_bytes", .slot = out.max_bytes_used, .required = true},
                 Figure{.key = "total_bytes", .slot = out.total_allocated_bytes},
                 Figure{.key = "net_heap_growth", .slot = out.net_heap_growth},
             }) {
            nb::object value = metrics.get(key, nb::none());
            if (value.is_none()) {
                if (!required) continue;
                return fail(std::string("missing ") + key);
            }
            // ints stay exact and floats are rounded up.
            // Use try_cast here, as a cast_error must not unwind through Google Benchmark.
            if (nb::try_cast(value, slot)) continue;
            double d;
            if (!nb::try_cast(value, d))
                return fail(std::string(key) + ": expected a number" + got(value));
            d = std::ceil(d);
            if (!(d >= -0x1p63 && d < 0x1p63))  // NaN fails too
                return fail(std::string(key) +
                            ": out of range: " + nb::cast<std::string>(nb::repr(value)));
            slot = static_cast<int64_t>(d);
        }
    }
};

class PyProfilerManager final : public benchmark::ProfilerManager, public PyManager {
   public:
    using PyManager::PyManager;

    void AfterSetupStart() override {
        nb::gil_scoped_acquire gil;
        active_ = true;
        call("after_setup_start");
    }
    void BeforeTeardownStop() override {
        nb::gil_scoped_acquire gil;
        // Resume a pause scope held open past the end of the loop, so the manager always sees
        // pause() and resume() in pairs.
        if (paused_) call_optional("resume");
        paused_ = false;
        active_ = false;
        call("before_teardown_stop");
    }

    // Only forward pauses during the profiler pass, where the timer is already stopped.
    void Pause() {
        if (!active_) return;
        nb::gil_scoped_acquire gil;
        paused_ = true;
        call_optional("pause");
    }
    void Resume() {
        if (!active_) return;
        nb::gil_scoped_acquire gil;
        paused_ = false;
        call_optional("resume");
    }

    void GetResult(Result& out) override {
        nb::gil_scoped_acquire gil;
        nb::object r = call_optional("get_result");
        if (r.is_none()) return;
        if (!nb::isinstance<nb::dict>(r))
            return abort_with_type_error("profiler manager get_result(): expected a dict or None" +
                                         got(r));
        // GB only carries text, which the reporter decodes.
        // json.dumps' error must not unwind through Google Benchmark.
        try {
            auto dumps = nb::module_::import_("json").attr("dumps");
            out.json = nb::cast<std::string>(dumps(r));
        } catch (nb::python_error& e) {
            // Chained, so json's error says what it couldn't serialize.
            try {
                nb::raise_from(e, PyExc_TypeError,
                               "profiler manager get_result(): not JSON serializable");
            } catch (...) {
                set_pending_abort(std::current_exception());
            }
        }
    }

   private:
    // Written by the profiler pass and read by timed-run worker threads.
    std::atomic<bool> active_{false};
    // Only touched by the profiler pass, which runs a single thread.
    bool paused_ = false;
};

// Owned here and shared with GB.
// Raw pointers, so a manager still registered at exit is never destroyed
// after the interpreter is gone.
// Python's exit hooks unregister those that low-level callers leave behind.
constinit PyMemoryManager* g_memory = nullptr;
constinit PyProfilerManager* g_profiler = nullptr;

}  // namespace

void profiler_pause() {
    if (g_profiler) g_profiler->Pause();
}

void profiler_resume() {
    if (g_profiler) g_profiler->Resume();
}

void register_managers(nb::module_& m) {
    m.def(
        "register_memory_manager",
        [](nb::object obj) {
            auto* manager = new PyMemoryManager(std::move(obj));
            // Replaces any registered manager, as upstream does.
            // The old one is deleted only once GB no longer points at it.
            benchmark::RegisterMemoryManager(manager);
            delete std::exchange(g_memory, manager);
        },
        "manager"_a,
        "Register `manager` as Google Benchmark's memory manager, replacing any other.\n"
        "Requires `start()` and `stop()`. `stop()` returns memory metrics or None.\n"
        "Pair with `unregister_memory_manager`.");
    m.def("unregister_memory_manager", [] {
        benchmark::RegisterMemoryManager(nullptr);
        delete std::exchange(g_memory, nullptr);
    });

    m.def(
        "register_profiler_manager",
        [](nb::object obj) {
            auto* manager = new PyProfilerManager(std::move(obj));
            // GB's BM_CHECK forbids overwriting a registered profiler manager.
            benchmark::RegisterProfilerManager(nullptr);
            benchmark::RegisterProfilerManager(manager);
            delete std::exchange(g_profiler, manager);
        },
        "manager"_a,
        "Register `manager` as Google Benchmark's profiler manager, replacing any other.\n"
        "Requires `after_setup_start()` and `before_teardown_stop()`. Supports optional\n"
        "`get_result()`, `pause()`, and `resume()` hooks.\n"
        "Pair with `unregister_profiler_manager`.");
    m.def("unregister_profiler_manager", [] {
        benchmark::RegisterProfilerManager(nullptr);
        delete std::exchange(g_profiler, nullptr);
    });
}

}  // namespace mew
