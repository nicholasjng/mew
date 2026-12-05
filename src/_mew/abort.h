// Store exceptions that cannot unwind through Google Benchmark callbacks.

#pragma once

#include <exception>

namespace mew {

// Keeps the first.
// Thread-safe, as benchmarks run on GB worker threads.
void set_pending_abort(std::exception_ptr e);

bool abort_pending();

// Returns and clears it, or nullptr if none is pending.
std::exception_ptr take_pending_abort();

}  // namespace mew
