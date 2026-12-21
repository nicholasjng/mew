// Wall-clock limit for one invocation of a registered benchmark.

#pragma once

#include <benchmark/benchmark.h>

#include <cstddef>

namespace mew {

// A zero limit starts no threads. The caller owns stderr_fd until the run ends.
std::size_t run_with_timeout(benchmark::BenchmarkReporter& reporter, double seconds, int stderr_fd);

// Workers share a deadline from the first entry to the last return.
class TimeoutScope {
   public:
    explicit TimeoutScope(const benchmark::State& state);
    ~TimeoutScope();

    TimeoutScope(const TimeoutScope&) = delete;
    TimeoutScope& operator=(const TimeoutScope&) = delete;
};

}  // namespace mew
