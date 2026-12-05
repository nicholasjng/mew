// Python interface to benchmark::State.

#include <benchmark/benchmark.h>
#include <nanobind/nanobind.h>
#include <nanobind/stl/string.h>

#include <bit>

#include "managers.h"

namespace nb = nanobind;
using namespace nb::literals;

namespace {
// A plain CPython type rather than a nanobind class: CPython calls its methods
// without nanobind's argument dispatch, which would otherwise count toward the
// timed part of each `with state.pause()`, some 20-40 ns: much of a small body,
// which `pause()` exists to measure without its setup.
//
// A scope entered while another holds the pause does nothing, so timing resumes
// when the outer scope exits. (A nested ScopedPauseTiming in Google Benchmark
// stops the stopped timer again, counting the time since it started twice.)
// `active` is set while this scope holds the pause; re-entering it then raises,
// as a flag can't tell which of its two exits ends the pause.
struct PauseScope {
    PyObject ob_base;  // PyObject_HEAD
    benchmark::State* state;
    bool active;
};

PyTypeObject* pause_scope_type = nullptr;

PyObject* pause_scope_enter(PyObject* self, PyObject*) {
    auto* scope = reinterpret_cast<PauseScope*>(self);
    if (!scope->state->in_timed_section()) {
        PyErr_SetString(PyExc_RuntimeError,
                        "state.pause() is only valid inside the benchmark loop");
        return nullptr;
    }
    if (scope->active) {
        PyErr_SetString(PyExc_RuntimeError,
                        "this pause scope is already active and cannot be re-entered");
        return nullptr;
    }
    // Inside the loop, only a pause scope stops the timer: another one holds it.
    if (!scope->state->timer_running()) return Py_NewRef(self);
    scope->state->PauseTiming();
    // Match CPU sampling to the timed region. A no-op outside the
    // single-threaded profiler pass.
    mew_profiler_pause();
    scope->active = true;
    return Py_NewRef(self);
}

PyObject* pause_scope_exit(PyObject* self, PyObject* const*, Py_ssize_t nargs) {
    if (nargs != 3) {
        PyErr_Format(PyExc_TypeError, "__exit__() takes 3 arguments (%zd given)", nargs);
        return nullptr;
    }
    auto* scope = reinterpret_cast<PauseScope*>(self);
    // Ignore a nested scope, or an unmatched direct __exit__ call.
    if (!scope->active) Py_RETURN_NONE;
    scope->active = false;
    mew_profiler_resume();
    // As in ScopedPauseTiming: a skip inside the block ends the loop, and its
    // timer must stay stopped.
    if (scope->state->in_timed_section()) scope->state->ResumeTiming();
    Py_RETURN_NONE;
}

PyMethodDef pause_scope_methods[] = {
    {.ml_name = "__enter__",
     .ml_meth = pause_scope_enter,
     .ml_flags = METH_NOARGS,
     .ml_doc = "__enter__($self, /)\n--\n\n"},
    // CPython calls a METH_FASTCALL method through the PyCFunction type.
    {.ml_name = "__exit__",
     .ml_meth = std::bit_cast<PyCFunction>(&pause_scope_exit),
     .ml_flags = METH_FASTCALL,
     .ml_doc = "__exit__($self, exc_type, exc_value, traceback, /)\n--\n\n"},
    {}};

PyType_Slot pause_scope_slots[] = {
    {Py_tp_doc, (void*)"Context manager that pauses State timing within a scope."},
    {Py_tp_methods, pause_scope_methods},
    {0, nullptr}};

// Created only by State.pause(): a scope without a State would crash on entry.
// register_state() fills in the name.
PyType_Spec pause_scope_spec = {
    .name = nullptr,
    .basicsize = sizeof(PauseScope),
    .itemsize = 0,
    .flags = Py_TPFLAGS_DEFAULT | Py_TPFLAGS_IMMUTABLETYPE | Py_TPFLAGS_DISALLOW_INSTANTIATION,
    .slots = pause_scope_slots};

PyObject* state_pause(PyObject* self, PyObject*) {
    PyObject* obj = PyType_GenericAlloc(pause_scope_type, 0);
    if (!obj) return nullptr;
    auto* scope = reinterpret_cast<PauseScope*>(obj);
    scope->state = nb::inst_ptr<benchmark::State>(self);
    scope->active = false;
    return obj;
}

// Bound through the type slots for the same reason as PauseScope's methods.
PyMethodDef state_methods[] = {
    {.ml_name = "pause",
     .ml_meth = state_pause,
     .ml_flags = METH_NOARGS,
     .ml_doc = "pause($self, /)\n"
               "--\n"
               "\n"
               "Return a context manager that pauses timing for its ``with`` block.\n"
               "\n"
               "Inside another pause it does nothing. Entering it outside the benchmark\n"
               "loop, or again while it is active, raises :class:`RuntimeError`.\n"
               "\n"
               "Returns\n"
               "-------\n"
               "AbstractContextManager\n"
               "    The pause scope."},
    {}};

struct BatchIter {
    benchmark::State* state;
    int64_t n;
};

// Google Benchmark must not be asked for iterations once its loop has finished,
// as by a second `for _ in state`, since it would stop the timer and the managers again.
bool loop_finished(const benchmark::State& s) {
    return !s.in_timed_section() && !s.skipped() && s.iterations() > 0;
}

// Loop steps run through the iterator type slots: CPython calls them directly,
// skipping the `__next__` lookup and nanobind's argument dispatch, which cost
// about two thirds of an empty loop iteration. NULL without an exception set
// ends the loop.
PyObject* state_iternext(PyObject* self) {
    auto* state = nb::inst_ptr<benchmark::State>(self);
    // Py_RETURN_NONE skips the reference count where None is immortal (3.12+).
    if (!loop_finished(*state) && state->KeepRunning()) Py_RETURN_NONE;
    return nullptr;
}

PyObject* batch_iternext(PyObject* self) {
    BatchIter* it = nb::inst_ptr<BatchIter>(self);
    if (!loop_finished(*it->state) && it->state->KeepRunningBatch(it->n)) {
        return PyLong_FromLongLong(it->n);
    }
    return nullptr;
}

PyType_Slot state_slots[] = {{Py_tp_iter, (void*)PyObject_SelfIter},
                             {Py_tp_iternext, (void*)state_iternext},
                             {Py_tp_methods, state_methods},
                             {0, nullptr}};
PyType_Slot batch_slots[] = {
    {Py_tp_iter, (void*)PyObject_SelfIter}, {Py_tp_iternext, (void*)batch_iternext}, {0, nullptr}};
}  // namespace

void register_state(nb::module_& m) {
    nb::enum_<benchmark::Counter::Flags>(
        m, "CounterFlags", nb::is_arithmetic(), nb::is_flag(),
        "Flags that set how Google Benchmark normalizes and shows a counter.\n"
        "\n"
        "Combine them with ``|``, e.g. ``kIsRate | kInvert``.")
        .value("kDefaults", benchmark::Counter::kDefaults)
        .value("kIsRate", benchmark::Counter::kIsRate)
        .value("kAvgThreads", benchmark::Counter::kAvgThreads)
        .value("kAvgThreadsRate", benchmark::Counter::kAvgThreadsRate)
        .value("kIsIterationInvariant", benchmark::Counter::kIsIterationInvariant)
        .value("kIsIterationInvariantRate", benchmark::Counter::kIsIterationInvariantRate)
        .value("kAvgIterations", benchmark::Counter::kAvgIterations)
        .value("kAvgIterationsRate", benchmark::Counter::kAvgIterationsRate)
        .value("kStringifyExponent", benchmark::Counter::kStringifyExponent)
        .value("kInvert", benchmark::Counter::kInvert);

    nb::enum_<benchmark::Counter::OneK>(
        m, "CounterOneK", "The base, 1000 or 1024, of a counter's displayed prefixes.")
        .value("kIs1000", benchmark::Counter::kIs1000)
        .value("kIs1024", benchmark::Counter::kIs1024);

    nb::class_<BatchIter>(m, "BatchIter", nb::type_slots(batch_slots),
                          "Iterator yielding batch sizes from `State.batches`.");

    // Qualified by the module's import name, as nanobind does for its classes, so
    // the stub generator (which imports `_core`) sees a type of this module.
    // Static: Python 3.11 keeps the pointer as the type's name.
    static const std::string pause_scope_name =
        nb::cast<std::string>(m.attr("__name__")) + ".PauseScope";
    pause_scope_spec.name = pause_scope_name.c_str();
    pause_scope_type = reinterpret_cast<PyTypeObject*>(PyType_FromSpec(&pause_scope_spec));
    if (!pause_scope_type) throw nb::python_error();
    m.attr("PauseScope") = nb::borrow(reinterpret_cast<PyObject*>(pause_scope_type));

    nb::class_<benchmark::State>(
        m, "State", nb::type_slots(state_slots),
        "The state of a running benchmark. Iterating it runs the timed loop.\n"
        "\n"
        "Only the body of ``for _ in state:`` is timed. Code before and after the\n"
        "loop is setup and teardown.\n"
        "\n"
        "Warnings\n"
        "--------\n"
        "A State, and the pause scopes and batch iterators it returns, are valid\n"
        "only while the benchmark function runs. Using one kept past its return,\n"
        "such as in a global or a closure, is undefined behavior: it reads freed\n"
        "memory, and may return garbage or crash the interpreter.")
        .def(
            "batches",
            [](benchmark::State& self, int64_t n) {
                if (n <= 0) throw nb::value_error("batch size must be positive");
                return BatchIter{.state = &self, .n = n};
            },
            "n"_a,
            "Iterate in batches of ``n``, reducing dispatch overhead for fast bodies.\n"
            "\n"
            "Parameters\n"
            "----------\n"
            "n : int\n"
            "    Iterations per batch.\n"
            "\n"
            "Yields\n"
            "------\n"
            "int\n"
            "    ``n`` at each step. The final batch may exceed the iteration budget.\n"
            "\n"
            "Raises\n"
            "------\n"
            "ValueError\n"
            "    If ``n`` is less than 1.")
        .def("skip_with_error", &benchmark::State::SkipWithError, "msg"_a,
             "Abort this benchmark and mark it failed. The row reports as skipped.\n"
             "\n"
             "Parameters\n"
             "----------\n"
             "msg : str\n"
             "    The reason, reported as the row's ``skip.message``.")
        .def("skip_with_message", &benchmark::State::SkipWithMessage, "msg"_a,
             "Abort this benchmark without marking it an error (e.g. an unmet precondition).\n"
             "\n"
             "Parameters\n"
             "----------\n"
             "msg : str\n"
             "    The reason, reported as the row's ``skip.message``.")
        .def("set_label", &benchmark::State::SetLabel, "label"_a,
             "Attach a free-form label to this benchmark's reported row.\n"
             "\n"
             "Parameters\n"
             "----------\n"
             "label : str\n"
             "    The label. It replaces one set before.")
        .def("set_iteration_time", &benchmark::State::SetIterationTime, "seconds"_a,
             "Report the elapsed time of one iteration yourself.\n"
             "\n"
             "Only honored when the benchmark sets ``use_manual_time``.\n"
             "\n"
             "Parameters\n"
             "----------\n"
             "seconds : float\n"
             "    The iteration's elapsed time in seconds.")
        .def("set_items_processed", &benchmark::State::SetItemsProcessed, "items"_a,
             "Record how many items the body handled, reported as items/second.\n"
             "\n"
             "Parameters\n"
             "----------\n"
             "items : int\n"
             "    Items handled over all iterations.")
        .def("set_bytes_processed", &benchmark::State::SetBytesProcessed, "n_bytes"_a,
             "Record how many bytes the body handled, reported as bytes/second.\n"
             "\n"
             "Parameters\n"
             "----------\n"
             "n_bytes : int\n"
             "    Bytes handled over all iterations.")
        .def(
            "set_counter",
            [](benchmark::State& self, const std::string& name, double value,
               benchmark::Counter::Flags flags, benchmark::Counter::OneK one_k) {
                self.counters[name] = benchmark::Counter(value, flags, one_k);
            },
            "name"_a, "value"_a,
            // Keep enum names in generated signatures.
            "flags"_a.sig("CounterFlags.kDefaults") = benchmark::Counter::kDefaults,
            "one_k"_a.sig("CounterOneK.kIs1000") = benchmark::Counter::kIs1000,
            "Attach a user-defined counter, surfaced in the row's ``counters``.\n"
            "\n"
            "Parameters\n"
            "----------\n"
            "name : str\n"
            "    The counter's name.\n"
            "value : float\n"
            "    Its value, before ``flags`` apply.\n"
            "flags : CounterFlags, default CounterFlags.kDefaults\n"
            "    How Google Benchmark normalizes the value, e.g. as a rate, and\n"
            "    whether the console shows it in exponent notation.\n"
            "one_k : CounterOneK, default CounterOneK.kIs1000\n"
            "    Whether the console scales the value with decimal or binary prefixes.")
        .def_prop_ro("iterations", &benchmark::State::iterations,
                     "Iterations completed so far, equal to the total iteration count once the "
                     "loop finishes.")
        .def_prop_ro("threads", &benchmark::State::threads,
                     "Threads used in this run, 1 without threaded mode or in a profiling pass.")
        .def_prop_ro("thread_index", &benchmark::State::thread_index,
                     "Index of the thread owning this State, in ``[0, threads)``.")
        .def_prop_ro("name", &benchmark::State::name, "The registered benchmark name.")
        .def_prop_ro("skipped", &benchmark::State::skipped,
                     "Whether this benchmark was skipped, by either ``skip_with_*`` call.")
        .def_prop_ro("error_occurred", &benchmark::State::error_occurred,
                     "Whether :meth:`skip_with_error`, not :meth:`skip_with_message`, "
                     "skipped it.")
        .def_ro("max_iterations", &benchmark::State::max_iterations,
                "Iteration count Google Benchmark budgeted for this run.");
}
