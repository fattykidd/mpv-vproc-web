// Plays a source through dlcap's frame queue (capture/src/frame_queue.hpp) against a display
// slightly slower than it, in simulated time. Built and run by tests/test_queue.py.
//
//   queue_test SOURCE_FPS DISPLAY_HZ SECONDS SHOT_FRAMES
//
// The display takes a frame from the queue at each refresh; a new shot starts every SHOT_FRAMES
// frames (0: one long take). Prints "<dropped when full> <dropped at a cut> <dropped mid-shot>",
// where mid-shot counts every frame that went missing anywhere but just before a cut.

#include "frame_queue.hpp"

#include <chrono>
#include <cstdio>
#include <cstdlib>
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

}  // namespace

int main(int argc, char** argv) {
    if (argc != 5) return 2;
    const double source_fps = std::atof(argv[1]), display_hz = std::atof(argv[2]);
    const double seconds = std::atof(argv[3]);
    const long shot_frames = std::atol(argv[4]);

    FrameQueue<TestFrame> queue(2);
    const auto start = std::chrono::steady_clock::time_point{} + std::chrono::hours(1);
    auto at = [&](double t) {
        return start + std::chrono::duration_cast<std::chrono::steady_clock::duration>(std::chrono::duration<double>(t));
    };

    queue.new_source(at(0));
    // The output starting up: the display takes nothing for the first second, so the queue overflows
    // whatever the source's speed. That mustn't count as the source being ahead.
    const double startup = 1.0;
    size_t full = 0, at_cut = 0;
    std::set<long> shown;
    long next_frame = 0;
    double next_refresh = startup + 0.5 / display_hz;  // the display's phase against the source: half a refresh
    for (;;) {
        const double t_frame = next_frame / source_fps;
        if (t_frame > seconds && next_refresh > seconds) break;
        if (t_frame <= next_refresh) {
            TestFrame f{next_frame, {shot_frames > 0 && next_frame > 0 && next_frame % shot_frames == 0}};
            const QueueDrops d = queue.push(std::move(f), at(t_frame));
            full += d.full;
            at_cut += d.at_cut;
            ++next_frame;
        } else {
            if (auto f = queue.pop(std::chrono::milliseconds(0))) shown.insert(f->n);
            next_refresh += 1.0 / display_hz;
        }
    }
    // A frame missing from what was shown is a drop; it's unseen when the next frame starts a shot.
    long mid_shot = 0;
    const long last = shown.empty() ? 0 : *shown.rbegin();
    const long first = static_cast<long>(startup * source_fps) + 2;  // drops while starting up aren't counted
    for (long n = first; n < last; ++n)
        if (!shown.count(n) && !(shot_frames > 0 && (n + 1) % shot_frames == 0)) ++mid_shot;
    std::printf("%zu %zu %ld\n", full, at_cut, mid_shot);
    return 0;
}
