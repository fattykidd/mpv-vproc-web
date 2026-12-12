/*
 * Where a frame is lit, band by band, for finding subtitles in black bars.
 *
 * The frame is cut into horizontal bands. For each band dlcap reports how much of
 * its width is lit, how much is bright, and where the lit part starts and ends. A
 * band of picture is lit across most of its width; a line of subtitle text in a
 * black bar is lit only in scattered strokes, and most of what's lit is bright,
 * unlike the dim edge of a dark picture.
 *
 * Only a sample is read: one row from the middle of each band and every few pixels
 * along it, which is plenty for text and costs a fraction of a millisecond.
 *
 * Also here: each frame's peak, for the highlight check, and a tiny thumbnail of it for
 * finding the cuts between shots.
 */

#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <functional>
#include <string>
#include <vector>

namespace rows {

enum class Layout { V210, UYVY8, R210, BGRA8 };

struct Band {
    int lit = 0;    // lit samples, per thousand
    int bright = 0; // bright samples, per thousand
    int left = -1;  // first lit sample, per thousand of the width (-1: none lit)
    int right = -1; // last lit sample, per thousand of the width
};

// Brightest of a sample's components, as a fraction of full scale times 1023.
// Luma for YCbCr; the largest of R, G and B for RGB.
inline int level_at(const uint8_t* row, Layout layout, int x) {
    switch (layout) {
    case Layout::V210: {
        // 6 pixels in 16 bytes; Y0 is bits 10-19 of the first little-endian word.
        const uint8_t* p = row + (x / 6) * 16;
        const uint32_t word = p[0] | (p[1] << 8) | (p[2] << 16) | (static_cast<uint32_t>(p[3]) << 24);
        return static_cast<int>((word >> 10) & 0x3FF);
    }
    case Layout::UYVY8:
        return row[x * 2 + 1] * 1023 / 255;
    case Layout::R210: {
        // Big-endian: 2 padding bits, then 10 bits each of R, G and B.
        const uint8_t* p = row + x * 4;
        const uint32_t word = (static_cast<uint32_t>(p[0]) << 24) | (p[1] << 16) | (p[2] << 8) | p[3];
        const int r = (word >> 20) & 0x3FF, g = (word >> 10) & 0x3FF, b = word & 0x3FF;
        return std::max({r, g, b});
    }
    case Layout::BGRA8: {
        const uint8_t* p = row + x * 4;
        return std::max({p[0], p[1], p[2]}) * 1023 / 255;
    }
    }
    return 0;
}

// Pixels between samples along a row. v210 is read once per 6-pixel group.
inline int sample_step(Layout layout) { return layout == Layout::V210 ? 6 : 4; }

// A sample brighter than this (out of 1023) is lit: 10 % of full scale, the same line
// the black-bar detector draws, well above limited-range black (64).
constexpr int LIT = 102;
// Brighter than this is bright: about 40 %, below subtitle white in SDR or in HDR.
constexpr int BRIGHT = 400;

inline std::vector<Band> analyse(const uint8_t* data, int width, int height, int64_t row_bytes, Layout layout,
                                 int bands) {
    std::vector<Band> out(static_cast<size_t>(std::max(bands, 0)));
    if (!data || width <= 0 || height <= 0 || bands <= 0) return out;
    const int step = sample_step(layout);
    for (int b = 0; b < bands; ++b) {
        const int y = std::min(height - 1, (2 * b + 1) * height / (2 * bands));
        const uint8_t* row = data + row_bytes * y;
        int samples = 0, lit = 0, bright = 0, first = -1, last = -1;
        for (int x = 0; x < width; x += step) {
            ++samples;
            const int level = level_at(row, layout, x);
            if (level > BRIGHT) ++bright;
            if (level > LIT) {
                ++lit;
                if (first < 0) first = x;
                last = x;
            }
        }
        Band& band = out[static_cast<size_t>(b)];
        band.lit = samples ? lit * 1000 / samples : 0;
        band.bright = samples ? bright * 1000 / samples : 0;
        if (first >= 0) {
            band.left = static_cast<int>(int64_t(first) * 1000 / width);
            band.right = static_cast<int>(int64_t(last) * 1000 / width);
        }
    }
    return out;
}

// The brightest samples of a frame, brightest first, out of `samples` read: one row in every
// `row_step` and every few pixels along it. vproc picks from them the level the tone mapping's
// peak percentile would, so a few stray bright pixels don't count, just as they don't there.
struct Peak {
    int samples = 0;
    std::vector<int> top;
};

constexpr size_t PEAK_KEEP = 64;  // brightest samples kept per frame

inline Peak peak(const uint8_t* data, int width, int height, int64_t row_bytes, Layout layout, int row_step) {
    Peak out;
    if (!data || width <= 0 || height <= 0 || row_step <= 0) return out;
    std::vector<int> heap;  // a min-heap of the brightest so far
    heap.reserve(PEAK_KEEP + 1);
    const int step = sample_step(layout);
    for (int y = row_step / 2; y < height; y += row_step) {
        const uint8_t* row = data + row_bytes * y;
        for (int x = 0; x < width; x += step) {
            ++out.samples;
            const int level = level_at(row, layout, x);
            if (heap.size() < PEAK_KEEP) {
                heap.push_back(level);
                std::push_heap(heap.begin(), heap.end(), std::greater<int>());
            } else if (level > heap.front()) {
                std::pop_heap(heap.begin(), heap.end(), std::greater<int>());
                heap.back() = level;
                std::push_heap(heap.begin(), heap.end(), std::greater<int>());
            }
        }
    }
    std::sort(heap.begin(), heap.end(), std::greater<int>());
    out.top = std::move(heap);
    return out;
}

// A tiny picture of the frame for telling one shot from the next: the average level of
// each cell of a THUMB_COLS x THUMB_ROWS grid, as a fraction of full scale. Two rows per
// cell and every few pixels along them are enough, and it takes a fraction of a millisecond.
// Fine enough to tell apart two shots of the same kind of thing framed the same way.
constexpr int THUMB_COLS = 32;
constexpr int THUMB_ROWS = 18;
constexpr int THUMB_ROWS_PER_CELL = 2;

inline std::vector<float> thumbnail(const uint8_t* data, int width, int height, int64_t row_bytes, Layout layout) {
    std::vector<float> out(THUMB_COLS * THUMB_ROWS, 0.0f);
    if (!data || width < THUMB_COLS || height < THUMB_ROWS) return out;
    const int step = sample_step(layout) * 2;
    for (int cy = 0; cy < THUMB_ROWS; ++cy) {
        std::vector<int64_t> sum(THUMB_COLS, 0), count(THUMB_COLS, 0);
        for (int k = 0; k < THUMB_ROWS_PER_CELL; ++k) {
            const int y = (cy * THUMB_ROWS_PER_CELL + k) * height / (THUMB_ROWS * THUMB_ROWS_PER_CELL) +
                          height / (THUMB_ROWS * THUMB_ROWS_PER_CELL * 2);
            const uint8_t* row = data + row_bytes * std::min(y, height - 1);
            for (int x = 0; x < width; x += step) {
                const int cx = x * THUMB_COLS / width;
                sum[cx] += level_at(row, layout, x);
                ++count[cx];
            }
        }
        for (int cx = 0; cx < THUMB_COLS; ++cx)
            if (count[cx]) out[cy * THUMB_COLS + cx] = static_cast<float>(sum[cx]) / (1023.0f * count[cx]);
    }
    return out;
}

// Cells black in both frames are left out of the comparison: the bars of a letterboxed or
// pillarboxed picture, which never change, would otherwise water down every cut (a quarter of
// a 2.40:1 frame). Black here is up to this fraction of full scale, just above video black.
constexpr float THUMB_BLACK = 0.09f;
// With fewer cells than this left to compare (a black frame), there's no telling.
constexpr size_t THUMB_MIN_CELLS = 8;

// How different two thumbnails are: the average difference of their cells that aren't black
// in both, 0 to 1.
inline double difference(const std::vector<float>& a, const std::vector<float>& b) {
    if (a.empty() || a.size() != b.size()) return 0.0;
    double total = 0.0;
    size_t cells = 0;
    for (size_t i = 0; i < a.size(); ++i) {
        if (a[i] <= THUMB_BLACK && b[i] <= THUMB_BLACK) continue;
        total += std::abs(static_cast<double>(a[i]) - b[i]);
        ++cells;
    }
    return cells >= THUMB_MIN_CELLS ? total / static_cast<double>(cells) : 0.0;
}

// Finds cuts: a frame that differs from the one before by at least CUT_CHANGE, and by at least
// CUT_JUMP times as much as that one differed from its own predecessor. The second rule keeps
// fast motion, where every frame differs a lot from the last, from counting as a cut after cut.
// The levels are the signal's own (PQ or gamma), which already follow how bright things look,
// so a cut between two dim shots changes them less: CUT_CHANGE is low enough to catch those,
// and film grain, flicker and slow movement stay well under it.
constexpr double CUT_CHANGE = 0.035;
constexpr double CUT_JUMP = 2.0;

// How bright a frame is on average, as HDR tone mapping measures it for spotting scene changes:
// leaving out what's black (below 1 % of the PQ scale, such as letterbox bars), the average signal
// level of the rest (0 to 1 on the PQ scale), and how much of the frame that rest is (0 to 1).
// Taken from the thumbnail, so it costs nothing more.
constexpr double LEVEL_BLACK = 0.01;

struct Level {
    double average = 0.0;
    double lit = 0.0;
};

inline Level frame_level(const std::vector<float>& thumb, Layout layout) {
    // Limited-range YCbCr runs from 64 to 940; RGB uses the full range.
    const bool limited = layout == Layout::V210 || layout == Layout::UYVY8;
    const double black = limited ? 64.0 / 1023 : 0.0, span = limited ? 876.0 / 1023 : 1.0;
    double total = 0.0;
    size_t lit = 0;
    for (const float cell : thumb) {
        const double v = std::min(1.0, std::max(0.0, (cell - black) / span));
        if (v < LEVEL_BLACK) continue;
        total += v;
        ++lit;
    }
    if (!lit) return {};
    return {total / static_cast<double>(lit), static_cast<double>(lit) / static_cast<double>(thumb.size())};
}

class CutDetector {
public:
    struct Result {
        double change = 0.0;  // how much this frame differs from the last
        bool cut = false;     // it starts a new shot
        Level level;          // the frame's average brightness (filled in by the caller)
    };

    Result add(std::vector<float> thumb) {
        Result r;
        if (!last_.empty()) {
            r.change = difference(thumb, last_);
            r.cut = r.change >= CUT_CHANGE && r.change >= CUT_JUMP * last_change_;
        }
        last_ = std::move(thumb);
        last_change_ = r.change;
        return r;
    }

    void reset() {
        last_.clear();
        last_change_ = 0.0;
    }

private:
    std::vector<float> last_;
    double last_change_ = 0.0;
};

// One field of every band as a JSON array, e.g. json_array(bands, &Band::lit).
inline std::string json_array(const std::vector<Band>& bands, int Band::*field) {
    std::string out = "[";
    for (size_t i = 0; i < bands.size(); ++i) {
        if (i) out += ',';
        out += std::to_string(bands[i].*field);
    }
    return out + "]";
}

}  // namespace rows
