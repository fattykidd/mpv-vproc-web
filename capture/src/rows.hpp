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
 */

#pragma once

#include <algorithm>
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
