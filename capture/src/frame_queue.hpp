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
#include <cstdint>
#include <deque>
#include <mutex>
#include <optional>

// What a source sends: two sources alike in this usually run at the same pace against the
// display, so what was learned about one is tried on the next.
struct SourceKey {
    long width = 0, height = 0;
    int64_t frame_duration = 0, time_scale = 0;
    bool operator==(const SourceKey& o) const {
        return width == o.width && height == o.height && frame_duration == o.frame_duration &&
               time_scale == o.time_scale;
    }
};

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
// the middle of a shot. The extra frame shows here first: downstream (the pipe and mpv) is full,
// so the writer is still busy with one frame when the next arrives, and each frame waits in
// this queue a little longer than the last, from nothing up to a whole frame, when the queue
// overflows. So a frame that has to wait says the source is ahead, and the queue lets the next
// cut's first frame go (nobody sees a shot start one frame later). It only ever drops a frame
// that would have waited, so the display can't run short.
//
// Where nothing waits before an overflow, it falls back on the overflows themselves. They come at a steady rate, so once three in a
// row agree it knows how often a frame is due, and from then on it lets one go at the first
// cut that comes once a frame is getting due (the cut's own first frame: nobody sees a shot
// start one frame later). Dropping more often than the source gets ahead would starve the
// display instead, so it errs low: it takes the slowest of the last three rates the overflows
// showed (a renderer hiccup only ever makes one look faster), and counts slightly fewer
// frames due than that, so the source stays a touch ahead and still overflows now and then,
// which keeps the rate up to date. And after a dozen drops at cuts without an overflow it waits
// for one: if the rate were still too high, it can't have taken more frames than are in hand.
//
// The next signal of the same format (the next film from the same player) starts from the
// rate already learned, after one overflow to know where it stands, but only for a few drops
// until an overflow confirms it: another player can run at another pace. If the rate doesn't
// hold, it's learned again.
template <class Frame>
class FrameQueue {
public:
    explicit FrameQueue(size_t depth) : depth_(depth ? depth : 1) {}

    // now: when the frame arrived (a parameter so tests can run a film's worth in no time).
    QueueDrops push(Frame&& frame, std::chrono::steady_clock::time_point now = std::chrono::steady_clock::now()) {
        std::lock_guard<std::mutex> lock(mutex_);
        QueueDrops dropped;
        if (frame.shot().cut && now - last_drop_ >= MIN_BETWEEN_DROPS && (waiting_too_long(now) || drop_due(now))) {
            ++dropped.at_cut;
            ++early_;
            last_drop_ = now;
            wait_ = 0.0;  // a frame less in hand: nothing waits again for a while
            return dropped;
        }
        while (queue_.size() >= depth_) {
            queue_.pop_front();
            ++dropped.full;
            overflowed(now);
        }
        queue_.push_back({std::move(frame), now});
        cv_.notify_one();
        return dropped;
    }

    // at: when the writer takes the frame, for tests (by default, the moment it does).
    std::optional<Frame> pop(std::chrono::milliseconds timeout, std::optional<std::chrono::steady_clock::time_point> at = {}) {
        std::unique_lock<std::mutex> lock(mutex_);
        if (!cv_.wait_for(lock, timeout, [&] { return !queue_.empty(); })) return std::nullopt;
        Entry entry = std::move(queue_.front());
        queue_.pop_front();
        const double waited = seconds((at ? *at : Clock::now()) - entry.at);
        wait_ += WAIT_WEIGHT * (std::max(0.0, waited) - wait_);
        return std::move(entry.frame);
    }

    void clear() {
        std::lock_guard<std::mutex> lock(mutex_);
        queue_.clear();
    }

    // A new segment: the output starts again. The rate learned so far is kept, unconfirmed, if
    // the source sends the same format as before; otherwise it's forgotten.
    void new_source(const SourceKey& key, std::chrono::steady_clock::time_point now = std::chrono::steady_clock::now()) {
        std::lock_guard<std::mutex> lock(mutex_);
        source_start_ = now;
        overflowed_ = false;
        early_ = 0;
        wait_ = 0.0;
        period_ = key.time_scale > 0 ? static_cast<double>(key.frame_duration) / static_cast<double>(key.time_scale) : 0.0;
        if (key == key_ && rate_ > 0.0) {
            unconfirmed_ = true;
        } else {
            rate_ = 0.0;
            measured_.clear();
            unconfirmed_ = false;
        }
        key_ = key;
    }

    // Frames per second the source runs ahead of the display, once known (0 until then).
    double ahead_rate() const {
        std::lock_guard<std::mutex> lock(mutex_);
        return rate_;
    }

    // How long frames have been waiting in the queue lately, in milliseconds.
    double waiting_ms() const {
        std::lock_guard<std::mutex> lock(mutex_);
        return wait_ * 1000.0;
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
    // Frames waiting this share of a frame (on average, lately) mean the source is ahead.
    static constexpr double WAITING = 0.15;
    // How much each frame's wait counts towards that average: about the last ten frames.
    static constexpr double WAIT_WEIGHT = 0.1;
    // Never two drops closer than this, whatever the arithmetic says.
    static constexpr auto MIN_BETWEEN_DROPS = std::chrono::seconds(2);
    // Drops at cuts in a row before waiting for an overflow to check the rate against; fewer
    // while the rate is one carried over from the last segment.
    static constexpr size_t MAX_EARLY = 12;
    static constexpr size_t MAX_EARLY_UNCONFIRMED = 3;

    static double seconds(Clock::duration d) { return std::chrono::duration<double>(d).count(); }

    // Frames the source has got ahead since the last overflow, as far as the rate says,
    // less those already dropped at cuts.
    double due(Clock::time_point now) const {
        return rate_ * KEEP_AHEAD * seconds(now - last_overflow_) - static_cast<double>(early_);
    }

    bool waiting_too_long(Clock::time_point now) const {
        return period_ > 0.0 && now - source_start_ >= SETTLE && wait_ >= WAITING * period_;
    }

    bool drop_due(Clock::time_point now) {
        const size_t most = unconfirmed_ ? MAX_EARLY_UNCONFIRMED : MAX_EARLY;
        return rate_ > 0.0 && overflowed_ && early_ < most && due(now) >= DUE &&
               now - last_drop_ >= MIN_BETWEEN_DROPS;
    }

    void overflowed(Clock::time_point now) {
        last_drop_ = now;
        if (now - source_start_ < SETTLE) return;  // the output starting up
        if (overflowed_) {
            const double span = seconds(now - last_overflow_);
            if (span > 0) {
                const double measured = static_cast<double>(early_ + 1) / span;
                if (unconfirmed_) {
                    unconfirmed_ = false;
                    if (std::abs(measured / rate_ - 1) > AGREE) rate_ = 0.0, measured_.clear();  // learn again
                }
                measured_.push_back(measured);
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
    struct Entry {
        Frame frame;
        Clock::time_point at;  // when it arrived
    };
    std::deque<Entry> queue_;

    Clock::time_point source_start_ = Clock::now();
    bool overflowed_ = false;             // an overflow since the source settled
    Clock::time_point last_overflow_{};
    Clock::time_point last_drop_{};
    size_t early_ = 0;                    // dropped at cuts since the last overflow
    std::deque<double> measured_;         // frames per second ahead, from the last few overflows
    double rate_ = 0.0;                   // the rate in use, once enough measurements agreed
    SourceKey key_;                       // the format the rate was learned on
    bool unconfirmed_ = false;            // carried over from the last segment, not yet checked
    double wait_ = 0.0;                   // seconds frames have waited lately, averaged
    double period_ = 0.0;                 // seconds a source frame lasts
};
