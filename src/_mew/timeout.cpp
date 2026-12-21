#include "timeout.h"

#include <nanobind/nanobind.h>

#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <mutex>
#include <string>
#include <system_error>
#include <thread>

#ifdef _WIN32
#include <io.h>
#else
#include <unistd.h>
#endif

namespace nb = nanobind;

namespace mew {
namespace {

using Clock = std::chrono::steady_clock;
using Seconds = std::chrono::duration<double>;
using namespace std::chrono_literals;

constexpr int kTimeoutExit = 5;

class Watchdog {
   public:
    Watchdog(Clock::duration limit, double seconds, int fd) : limit_(limit), fd_(fd) {
        char text[64];
        std::snprintf(text, sizeof(text), ": timed out after %gs\n", seconds);
        suffix_ = text;
        // Start both threads before the suite. Even thread creation can block at expiry.
        try {
            writer_ = std::thread(&Watchdog::write_error, this);
            timer_ = std::thread(&Watchdog::watch, this);
        } catch (const std::system_error&) {
            shutdown();
            nb::gil_scoped_acquire gil;
            PyErr_SetString(PyExc_OSError, "cannot start benchmark watchdog");
            throw nb::python_error();
        }
    }

    ~Watchdog() { shutdown(); }

    void enter(const benchmark::State& state) {
        std::lock_guard lock(mutex_);
        if (remaining_ || expired_) return;
        auto now = Clock::now();
        deadline_ =
            now > Clock::time_point::max() - limit_ ? Clock::time_point::max() : now + limit_;
        name_ = state.name();
        remaining_ = state.threads();
        changed_.notify_all();
    }

    void leave() {
        std::unique_lock lock(mutex_);
        // The last worker may get here before the timer thread is scheduled.
        if (expired_ || Clock::now() >= deadline_) {
            expired_ = true;
            changed_.notify_all();
            // The run must not finalize reporters or begin another call.
            for (;;) changed_.wait(lock);
        }
        if (--remaining_ == 0) changed_.notify_all();
    }

   private:
    void shutdown() {
        {
            std::lock_guard lock(mutex_);
            done_ = true;
            changed_.notify_all();
        }
        if (timer_.joinable()) timer_.join();
        if (writer_.joinable()) writer_.join();
    }

    void watch() {
        std::unique_lock lock(mutex_);
        while (!expired_) {
            if (done_) return;
            if (!remaining_) {
                changed_.wait(lock);
            } else if (Clock::now() < deadline_) {
                // A wake can belong to a newer invocation. Always recheck its deadline.
                auto deadline = deadline_;
                changed_.wait_until(lock, deadline);
            } else {
                expired_ = true;
            }
        }
        changed_.notify_all();
        // A full stderr pipe must not keep the process alive.
        changed_.wait_for(lock, 1s, [this] { return written_; });
        std::_Exit(kTimeoutExit);
    }

    void write_error() {
        std::unique_lock lock(mutex_);
        changed_.wait(lock, [this] { return expired_ || done_; });
        if (!expired_) return;
        lock.unlock();
        // Expiry freezes the case name. Neither thread needs the GIL or a stdio lock.
        auto write_text = [this](const char* text, size_t size) {
            while (size) {
#ifdef _WIN32
                auto n = _write(fd_, text, (unsigned)size);
#else
                auto n = write(fd_, text, size);
#endif
                if (n <= 0) return;
                text += n;
                size -= n;
            }
        };
        constexpr char prefix[] = "mew: error: ";
        write_text(prefix, sizeof(prefix) - 1);
        write_text(name_.data(), name_.size());
        write_text(suffix_.data(), suffix_.size());
        lock.lock();
        written_ = true;
        changed_.notify_all();
    }

    const Clock::duration limit_;
    const int fd_;
    std::string suffix_;
    std::thread timer_, writer_;
    std::mutex mutex_;
    std::condition_variable changed_;
    Clock::time_point deadline_;
    std::string name_;
    int remaining_ = 0;
    bool done_ = false;
    bool expired_ = false;
    bool written_ = false;
};

// mew serializes runs. Set before GB starts workers and clear after they join.
Watchdog* active = nullptr;

}  // namespace

std::size_t run_with_timeout(benchmark::BenchmarkReporter& reporter, double seconds,
                             int stderr_fd) {
    if (seconds == 0) return benchmark::RunSpecifiedBenchmarks(&reporter);
    if (!(seconds > 0 && seconds < Seconds(Clock::duration::max()).count()) || stderr_fd < 0)
        throw nb::value_error("timeout out of range");

    Watchdog watchdog(std::chrono::ceil<Clock::duration>(Seconds(seconds)), seconds, stderr_fd);
    active = &watchdog;
    struct Reset {
        ~Reset() { active = nullptr; }
    } reset;
    return benchmark::RunSpecifiedBenchmarks(&reporter);
}

TimeoutScope::TimeoutScope(const benchmark::State& state) {
    if (active) active->enter(state);
}

TimeoutScope::~TimeoutScope() {
    if (active) active->leave();
}

}  // namespace mew
