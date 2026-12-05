#include "abort.h"

#include <mutex>
#include <utility>

namespace mew {
namespace {

struct AbortState {
    std::mutex mutex;
    std::exception_ptr exception;
};

// Never destroyed, as a pending exception may hold a Python object
// that can't be released once the interpreter is gone.
AbortState& abort_state() {
    static auto& state = *new AbortState;
    return state;
}

}  // namespace

void set_pending_abort(std::exception_ptr e) {
    AbortState& state = abort_state();
    std::lock_guard lock(state.mutex);
    if (!state.exception) state.exception = std::move(e);
}

bool abort_pending() {
    AbortState& state = abort_state();
    std::lock_guard lock(state.mutex);
    return state.exception != nullptr;
}

std::exception_ptr take_pending_abort() {
    AbortState& state = abort_state();
    std::lock_guard lock(state.mutex);
    return std::exchange(state.exception, nullptr);
}

}  // namespace mew
