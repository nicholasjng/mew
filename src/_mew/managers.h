// Profiler hooks used by State.pause().

#pragma once

namespace mew {

// Bracket a `state.pause()` region on the registered profiler manager.
// No-ops when none is registered, or it provides no pause()/resume().
void profiler_pause();
void profiler_resume();

}  // namespace mew
