/*
 * The bounded queue between the capture card's callback and the FIFO writer.
 * A template over the frame type so tests can drive it with plain frames.
 */

#pragma once

#include <algorithm>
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
// A source a little faster than the display (24.000 fps into 23.976 Hz) fills the queue
// slowly, until a frame has to go: a stutter in the middle of a shot. Once that has happened,
// the queue knows the source is ahead, and it watches how often a frame is already waiting
// when the next one arrives. When the next drop is near and a cut arrives, it drops the last
// frame of the old shot there instead, where nobody can see it, emptying out ahead of time
// rather than running out of room. Dropping early only ever shortens the delay, never adds to it.
template <class Frame>
class FrameQueue {
public:

    explicit FrameQueue(size_t depth) : depth_(depth ? depth : 1) {}

    // now: when the frame arrived (a parameter so tests can run a film's worth in no time).
    QueueDrops push(Frame&& frame, std::chrono::steady_clock::time_point now = std::chrono::steady_clock::now()) {
        std::lock_guard<std::mutex> lock(mutex_);
        QueueDrops dropped;
        fill_ += FILL_WEIGHT * (static_cast<double>(std::min<size_t>(queue_.size(), 1)) - fill_);
        if (frame.shot().cut && ahead_ && !queue_.empty() && fill_ >= FILL_DROP_AT_CUT &&
            now - last_drop_ >= MIN_BETWEEN_DROPS) {
            queue_.pop_back();  // the newest waiting frame: the last of the shot that just ended
            ++dropped.at_cut;
            fill_ = 0.0;
            last_drop_ = now;
        }
        while (queue_.size() >= depth_) {
            queue_.pop_front();
            ++dropped.full;
            // While the output starts up it falls behind whatever the source's speed.
            if (now - source_start_ >= SETTLE) ahead_ = true;
            fill_ = 0.0;
            last_drop_ = now;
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

    // Forgets that the source was ahead of the display: a new segment may be a new source.
    void new_source(std::chrono::steady_clock::time_point now = std::chrono::steady_clock::now()) {
        std::lock_guard<std::mutex> lock(mutex_);
        ahead_ = false;
        fill_ = 0.0;
        source_start_ = now;
    }

    size_t size() const {
        std::lock_guard<std::mutex> lock(mutex_);
        return queue_.size();
    }

private:
    // How often a frame is waiting when the next arrives, smoothed over about a second
    // (FILL_WEIGHT per frame). It climbs as the source gets ahead of the display.
    static constexpr double FILL_WEIGHT = 0.05;
    // Drop at a cut once a frame is waiting this often: the last stretch before the queue
    // would overflow, which at 24 into 23.976 leaves well over ten seconds to find a cut.
    static constexpr double FILL_DROP_AT_CUT = 0.6;
    static constexpr auto MIN_BETWEEN_DROPS = std::chrono::seconds(5);
    // A drop this soon after a new source is the output starting up, not the source being ahead.
    static constexpr auto SETTLE = std::chrono::seconds(10);

    const size_t depth_;
    mutable std::mutex mutex_;
    std::condition_variable cv_;
    std::deque<Frame> queue_;
    bool ahead_ = false;  // the source has overflowed the queue: it's faster than the display
    double fill_ = 0.0;
    std::chrono::steady_clock::time_point last_drop_{};
    std::chrono::steady_clock::time_point source_start_ = std::chrono::steady_clock::now();

};
