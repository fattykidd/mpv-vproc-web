/*
 * The bounded queue between the capture card's callback and the FIFO writer.
 * A template over the frame type so tests can drive it with plain frames.
 */

#pragma once

#include <algorithm>
#include <cmath>
#include <chrono>
#include <condition_variable>
#include <cstddef>
#include <deque>
#include <mutex>
#include <optional>

// Frames a push dropped.
struct QueueDrops {
    size_t full = 0;    // the oldest frame, because the queue was full
    size_t at_cut = 0;  // the frame before a cut, ahead of time
};

// Small bounded queue between the SDK callback and the FIFO writer. When the
// reader falls behind, the oldest frames are dropped so latency stays bounded.
//
// A source a little faster than the display (24.000 fps into 23.976 Hz) gets one frame
// further ahead every so often (every 42 s there), and that frame has to go: a stutter in
// the middle of a shot. The extra frames pile up downstream, in the pipe and in mpv, so this
// queue stays empty until the moment it overflows; it can't see the next one coming.
//
// What it can see is the overflows themselves. They come at a steady rate, so once three in a
// row agree it knows how often a frame is due, and from then on it lets one go at the first
// cut that comes once a frame is getting due (the cut's own first frame: nobody sees a shot
// start one frame later). Dropping more often than the source gets ahead would starve the
// display instead, so it errs low: it takes the slowest of the last three rates the overflows
// showed (a renderer hiccup only ever makes one look faster), and counts slightly fewer
// frames due than that, so the source stays a touch ahead and still overflows now and then,
// which keeps the rate up to date. And after a dozen drops at cuts without an overflow it waits
// for one: if the rate were still too high, it can't have taken more frames than are in hand.
template <class Frame>
class FrameQueue {
public:
    explicit FrameQueue(size_t depth) : depth_(depth ? depth : 1) {}

    // now: when the frame arrived (a parameter so tests can run a film's worth in no time).
    QueueDrops push(Frame&& frame, std::chrono::steady_clock::time_point now = std::chrono::steady_clock::now()) {
        std::lock_guard<std::mutex> lock(mutex_);
        QueueDrops dropped;
        if (frame.shot().cut && drop_due(now)) {
            ++dropped.at_cut;
            ++early_;
            last_drop_ = now;
            return dropped;
        }
        while (queue_.size() >= depth_) {
            queue_.pop_front();
            ++dropped.full;
            overflowed(now);
        }
        queue_.push_back(std::move(frame));
        cv_.notify_one();
        return dropped;
    }

    std::optional<Frame> pop(std::chrono::milliseconds timeout) {
        std::unique_lock<std::mutex> lock(mutex_);
        if (!cv_.wait_for(lock, timeout, [&] { return !queue_.empty(); })) return std::nullopt;
        Frame frame = std::move(queue_.front());
        queue_.pop_front();
        return frame;
    }

    void clear() {
        std::lock_guard<std::mutex> lock(mutex_);
        queue_.clear();
    }

    // Forgets how fast the source runs: a new segment may be a new source.
    void new_source(std::chrono::steady_clock::time_point now = std::chrono::steady_clock::now()) {
        std::lock_guard<std::mutex> lock(mutex_);
        source_start_ = now;
        rate_ = 0.0;
        measured_.clear();
        overflowed_ = false;
        early_ = 0;
    }

    // Frames per second the source runs ahead of the display, once known (0 until then).
    double ahead_rate() const {
        std::lock_guard<std::mutex> lock(mutex_);
        return rate_;
    }

    size_t size() const {
        std::lock_guard<std::mutex> lock(mutex_);
        return queue_.size();
    }

private:
    using Clock = std::chrono::steady_clock;

    // An overflow this soon after a new source is the output starting up, not the source being ahead.
    static constexpr auto SETTLE = std::chrono::seconds(10);
    // Rates measured from overflows must agree this closely before the queue trusts them.
    static constexpr double AGREE = 0.1;
    static constexpr size_t MEASUREMENTS = 3;
    // How much of the measured rate is counted, so the source stays a touch ahead.
    static constexpr double KEEP_AHEAD = 0.98;
    // Drop at a cut once this much of a frame is due: early, so there's time to find a cut.
    static constexpr double DUE = 0.15;
    // Never two drops closer than this, whatever the arithmetic says.
    static constexpr auto MIN_BETWEEN_DROPS = std::chrono::seconds(2);
    // Drops at cuts in a row before waiting for an overflow to check the rate against.
    static constexpr size_t MAX_EARLY = 12;

    static double seconds(Clock::duration d) { return std::chrono::duration<double>(d).count(); }

    // Frames the source has got ahead since the last overflow, as far as the rate says,
    // less those already dropped at cuts.
    double due(Clock::time_point now) const {
        return rate_ * KEEP_AHEAD * seconds(now - last_overflow_) - static_cast<double>(early_);
    }

    bool drop_due(Clock::time_point now) {
        return rate_ > 0.0 && early_ < MAX_EARLY && due(now) >= DUE && now - last_drop_ >= MIN_BETWEEN_DROPS;
    }

    void overflowed(Clock::time_point now) {
        last_drop_ = now;
        if (now - source_start_ < SETTLE) return;  // the output starting up
        if (overflowed_) {
            const double span = seconds(now - last_overflow_);
            if (span > 0) {
                measured_.push_back(static_cast<double>(early_ + 1) / span);
                if (measured_.size() > MEASUREMENTS) measured_.pop_front();
            }
            const auto [lo, hi] = std::minmax_element(measured_.begin(), measured_.end());
            if (rate_ > 0) rate_ = *lo;  // kept up to date; lower is always safe
            else if (measured_.size() == MEASUREMENTS && *hi <= *lo * (1 + AGREE)) rate_ = *lo;
        }
        overflowed_ = true;
        last_overflow_ = now;
        early_ = 0;
    }

    const size_t depth_;
    mutable std::mutex mutex_;
    std::condition_variable cv_;
    std::deque<Frame> queue_;

    Clock::time_point source_start_ = Clock::now();
    bool overflowed_ = false;             // an overflow since the source settled
    Clock::time_point last_overflow_{};
    Clock::time_point last_drop_{};
    size_t early_ = 0;                    // dropped at cuts since the last overflow
    std::deque<double> measured_;         // frames per second ahead, from the last few overflows
    double rate_ = 0.0;                   // the rate in use, once enough measurements agreed
};
