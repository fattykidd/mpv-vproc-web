// Plays a source through dlcap's frame queue (capture/src/frame_queue.hpp) to a display, in
// simulated time. Built and run by tests/test_queue.py.
//
//   queue_test SOURCE_FPS DISPLAY_HZ SECONDS MEAN_SHOT_SECONDS [HICCUP_EVERY [SEGMENT_EVERY [LATER_FPS]]]
//
// Like the real pipeline, the frames waiting live downstream: the writer hands each frame on
// as soon as the pipe and mpv have room for it (DOWNSTREAM frames), so the queue itself only
// fills in the moment before it overflows. Each refresh the display takes the next frame from
// downstream. Shots last a random time around MEAN_SHOT_SECONDS (0: one long take), and
// frames arrive with a little jitter. Hiccups, at random around every HICCUP_EVERY seconds
// (0: none), make the display miss taking a frame once.
//
// Every SEGMENT_EVERY seconds (0: never) a new segment starts, as with the next film: the
// output starts again, in the same format. From the second segment on the source runs at
// LATER_FPS if given, as another player in the same format would.
//
// Prints "<overflows> <dropped at cuts> <dropped mid-shot> <repeats>", leaving out each
// segment's start-up. A mid-shot drop is a stutter; so is a repeat, a refresh with no new
// frame, which dropping more frames than the source sends too many would cause.

#include "frame_queue.hpp"

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <deque>
#include <random>
#include <set>

namespace {

struct Shot {
    bool cut = false;
};

struct TestFrame {
    long n = 0;
    Shot s;
    const Shot& shot() const { return s; }
};

constexpr size_t DOWNSTREAM = 3;
constexpr double STARTUP = 1.0;   // the output takes nothing for its first second
constexpr double SETTLED = 15.0;  // counts start here in each segment, after the queue's settling time

}  // namespace

int main(int argc, char** argv) {
    if (argc < 5) return 2;
    double source_fps = std::atof(argv[1]);
    const double display_hz = std::atof(argv[2]);
    const double seconds = std::atof(argv[3]), mean_shot = std::atof(argv[4]);
    const double hiccup_every = argc > 5 ? std::atof(argv[5]) : 0.0;
    const double segment_every = argc > 6 ? std::atof(argv[6]) : 0.0;
    const double later_fps = argc > 7 ? std::atof(argv[7]) : source_fps;

    std::mt19937 random(7);
    std::uniform_real_distribution<double> jitter(-0.002, 0.002);
    std::exponential_distribution<double> shot_length(mean_shot > 0 ? 1.0 / mean_shot : 1.0);
    std::exponential_distribution<double> hiccup_gap(hiccup_every > 0 ? 1.0 / hiccup_every : 1.0);

    FrameQueue<TestFrame> queue(2);
    const auto start = std::chrono::steady_clock::time_point{} + std::chrono::hours(1);
    auto at = [&](double t) {
        return start + std::chrono::duration_cast<std::chrono::steady_clock::duration>(std::chrono::duration<double>(t));
    };
    const SourceKey key{3840, 2160, 1001, 24000};  // the format stays the same throughout
    queue.new_source(key, at(0));

    std::deque<TestFrame> downstream;
    std::set<long> shown, cuts, counted;
    size_t full = 0, at_cut = 0, repeats = 0;
    long next_frame = 0;
    double segment_start = 0.0;
    double next_segment = segment_every > 0 ? segment_every : 1e18;
    double t_next = 0.0;  // when the next frame arrives, before jitter
    double next_cut = mean_shot > 0 ? 2.0 + shot_length(random) : 1e18;
    double next_refresh = STARTUP + 0.5 / display_hz;
    double next_hiccup = hiccup_every > 0 ? hiccup_gap(random) : 1e18;

    auto hand_on = [&](double t) {
        while (downstream.size() < DOWNSTREAM)
            if (auto f = queue.pop(std::chrono::milliseconds(0), at(t))) downstream.push_back(std::move(*f));
            else break;
    };
    for (;;) {
        const double t_frame = t_next + jitter(random);
        if (t_frame > seconds && next_refresh > seconds) break;
        if (t_frame >= next_segment) {
            // The next film: the output starts again, and takes nothing for a second.
            segment_start = next_segment;
            next_segment += segment_every;
            source_fps = later_fps;
            queue.clear();
            downstream.clear();
            // The frames still on their way when the output stopped are part of the change, not stutters.
            for (long n = std::max(0L, next_frame - 16); n < next_frame; ++n)
                if (!shown.count(n)) counted.erase(n);
            queue.new_source(key, at(segment_start));
            next_refresh = segment_start + STARTUP + 0.5 / display_hz;
            continue;
        }
        const bool settled = t_frame >= segment_start + SETTLED;
        if (t_frame <= next_refresh) {
            const bool cut = t_frame >= next_cut;
            if (cut) {
                cuts.insert(next_frame);
                next_cut = t_frame + 0.5 + shot_length(random);
            }
            if (settled) counted.insert(next_frame);
            const QueueDrops d = queue.push(TestFrame{next_frame, {cut}}, at(t_frame));
            if (settled) full += d.full, at_cut += d.at_cut;
            ++next_frame;
            t_next += 1.0 / source_fps;
            hand_on(t_frame);
        } else {
            if (next_refresh >= next_hiccup) {
                next_hiccup += hiccup_gap(random);  // the renderer misses this refresh
            } else if (!downstream.empty()) {
                shown.insert(downstream.front().n);
                downstream.pop_front();
            } else if (next_refresh >= segment_start + SETTLED) {
                ++repeats;
            }
            hand_on(next_refresh);
            next_refresh += 1.0 / display_hz;
        }
    }
    // A frame missing from what was shown is a drop; it's unseen when it starts a shot.
    long mid_shot = 0;
    const long last = shown.empty() ? 0 : *shown.rbegin();
    for (long n : counted)
        if (n < last && !shown.count(n) && !cuts.count(n)) ++mid_shot;
    std::printf("%zu %zu %ld %zu\n", full, at_cut, mid_shot, repeats);
    return 0;
}
