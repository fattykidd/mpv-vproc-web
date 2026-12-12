// Checks capture/src/rows.hpp on small synthetic frames in every pixel layout dlcap captures.
// Built and run by tests/test_rows.py. Prints one line per layout: band lit/left/right/bright, then
// "peak" samples/brightest/64th brightest.

#include "rows.hpp"

#include <cmath>
#include <cstdio>
#include <cstring>
#include <vector>

namespace {

constexpr int W = 96, H = 40;

// Writes one sample of `level` (0-1023) at x, in the layout's own encoding.
void put(std::vector<uint8_t>& frame, int64_t row_bytes, rows::Layout layout, int x, int y, int level) {
    uint8_t* row = frame.data() + row_bytes * y;
    switch (layout) {
    case rows::Layout::V210: {
        if (x % 6) return;  // the analysis reads Y0 of each group
        uint8_t* p = row + (x / 6) * 16;
        const uint32_t word = 512u | (static_cast<uint32_t>(level) << 10) | (512u << 20);
        std::memcpy(p, &word, 4);
        return;
    }
    case rows::Layout::UYVY8: row[x * 2 + 1] = static_cast<uint8_t>(level * 255 / 1023); return;
    case rows::Layout::R210: {
        const uint32_t word = static_cast<uint32_t>(level) << 10;  // green only
        uint8_t* p = row + x * 4;
        p[0] = word >> 24; p[1] = word >> 16; p[2] = word >> 8; p[3] = word;
        return;
    }
    case rows::Layout::BGRA8: row[x * 4 + 2] = static_cast<uint8_t>(level * 255 / 1023); return;
    }
}

int64_t row_bytes_for(rows::Layout layout) {
    switch (layout) {
    case rows::Layout::V210: return (W + 47) / 48 * 128;
    case rows::Layout::UYVY8: return W * 2;
    default: return W * 4;
    }
}

}  // namespace

int main() {
    const struct { const char* name; rows::Layout layout; int black; } layouts[] = {
        {"v210", rows::Layout::V210, 64}, {"2vuy", rows::Layout::UYVY8, 64},
        {"r210", rows::Layout::R210, 0}, {"bgra", rows::Layout::BGRA8, 0},
    };
    for (const auto& l : layouts) {
        const int64_t rb = row_bytes_for(l.layout);
        std::vector<uint8_t> frame(static_cast<size_t>(rb * H), 0);
        for (int y = 0; y < H; ++y)
            for (int x = 0; x < W; ++x) {
                int level = l.black;
                if (y >= 10 && y < 30) level = 500;                         // picture: bands 1 and 2
                if (y >= 30 && x >= 24 && x < 48) level = 900;              // text, middle quarter: band 3
                put(frame, rb, l.layout, x, y, level);
            }
        const auto bands = rows::analyse(frame.data(), W, H, rb, l.layout, 4);
        std::printf("%s", l.name);
        for (const auto& b : bands) std::printf(" %d/%d/%d/%d", b.lit, b.left, b.right, b.bright);
        const rows::Peak peak = rows::peak(frame.data(), W, H, rb, l.layout, 2);
        std::printf(" peak %d/%d/%d\n", peak.samples, peak.top.empty() ? -1 : peak.top.front(),
                    peak.top.empty() ? -1 : peak.top.back());
    }

    // Cuts: a steady shot, a cut to a brighter one, then fast motion (a bright square jumping
    // about, every frame very different from the last), then a fade (each frame a little brighter).
    // Prints each frame's change per thousand, with * after a cut.
    const rows::Layout layout = rows::Layout::V210;
    const int64_t rb = row_bytes_for(layout);
    auto flat = [&](int level, int square_at = -1) {
        std::vector<uint8_t> frame(static_cast<size_t>(rb * H), 0);
        for (int y = 0; y < H; ++y)
            for (int x = 0; x < W; ++x) {
                const bool in_square = square_at >= 0 && x >= square_at && x < square_at + 36 && y < 30;
                put(frame, rb, layout, x, y, in_square ? 940 : level);
            }
        return frame;
    };
    std::vector<std::vector<uint8_t>> frames = {flat(300), flat(300), flat(300), flat(700), flat(700)};
    for (int i = 0; i < 4; ++i) frames.push_back(flat(200, (i % 2) * 60));
    for (int level = 200; level <= 320; level += 30) frames.push_back(flat(level));
    rows::CutDetector cuts;
    std::printf("cuts");
    for (const auto& f : frames) {
        const auto r = cuts.add(rows::thumbnail(f.data(), W, H, rb, layout));
        std::printf(" %ld%s", std::lround(r.change * 1000), r.cut ? "*" : "");
    }
    std::printf("\n");

    // Night scenes in a 2.40:1 picture: black bars top and bottom that never change, and dim shots
    // around 1 nit. First a still shot with film grain (every frame a little different), then a cut
    // to another dim shot, lit from the other side, then that shot's grain.
    // Prints the same as above, on a line of its own.
    unsigned seed = 1;
    auto grain = [&] { seed = seed * 1103515245u + 12345u; return static_cast<int>((seed >> 16) % 13) - 6; };
    auto night = [&](bool lit_left) {
        std::vector<uint8_t> frame(static_cast<size_t>(rb * H), 0);
        for (int y = 0; y < H; ++y)
            for (int x = 0; x < W; ++x) {
                int level = 64;  // the bars
                if (y >= 5 && y < 35) level = ((x < W / 2) == lit_left ? 235 : 170) + grain();
                put(frame, rb, layout, x, y, level);
            }
        return frame;
    };
    // Average level of what isn't black, and how much of the frame that is: a flat grey frame
    // filling the picture, the same grey letterboxed, then the letterboxed night shot.
    // Prints "level" and, per frame, avg (per ten thousand of PQ)/lit (per thousand).
    {
        const auto grey = flat(500), boxed = [&] {
            std::vector<uint8_t> frame(static_cast<size_t>(rb * H), 0);
            for (int y = 0; y < H; ++y)
                for (int x = 0; x < W; ++x) put(frame, rb, layout, x, y, y >= 5 && y < 35 ? 500 : 64);
            return frame;
        }();
        std::printf("level");
        for (const auto* f : {&grey, &boxed}) {
            const auto l = rows::frame_level(rows::thumbnail(f->data(), W, H, rb, layout), layout);
            std::printf(" %ld/%ld", std::lround(l.average * 10000), std::lround(l.lit * 1000));
        }
        std::printf("\n");
    }

    rows::CutDetector night_cuts;
    std::printf("night");
    for (int i = 0; i < 10; ++i) {
        const auto f = night(i >= 5);
        const auto r = night_cuts.add(rows::thumbnail(f.data(), W, H, rb, layout));
        std::printf(" %ld%s", std::lround(r.change * 1000), r.cut ? "*" : "");
    }
    std::printf("\n");
    return 0;
}
