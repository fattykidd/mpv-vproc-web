/*
 * Subtitles moved out of the black bars and into the picture, on their way to mpv.
 *
 * When vproc enlarges a picture, or shows it on a scope screen, subtitles a player put in the
 * black bars end up off the screen. vproc tells dlcap which rows of each bar hold text and how
 * far to move them (a Move); dlcap then hands mpv each frame with those rows copied onto the
 * picture and black where they were. mpv only ever reads the part of a frame that's on screen,
 * so this can't be done after it.
 *
 * Text is copied where it's lit and a few pixels around that, so each letter brings its dark
 * outline and stays readable on a bright picture; the bar's black is left out.
 *
 * A subtitle of two lines can be too tall for the bar, and a player then puts its first line over
 * the picture, just above the second. Moving the second line up would put it above the first, so
 * dlcap looks there first: a row with the bar text's own white against black outline, again and
 * again along it, is a line of subtitle, which pictures almost never are. Then the band stays where
 * it is that frame, and dlcap tells vproc, which keeps that subtitle in view the other way. The frame from
 * the card is never written to: the rows that change are built in a buffer of their own, and
 * the frame goes out as spans of the card's rows and the changed ones.
 */

#pragma once

#include <algorithm>
#include <cstdint>
#include <cstring>
#include <vector>

#include "rows.hpp"

namespace subs {

// Rows [from, to) of the frame moved by `shift` rows: up when above 0, down when below.
struct Move {
    int from = 0;
    int to = 0;
    int shift = 0;
    bool active() const { return shift != 0 && to > from; }
};

// A run of the frame as it goes out: `bytes` from `data`.
struct Span {
    const uint8_t* data;
    int64_t bytes;
};

// The pixels a layout packs together, read and copied whole (a unit): v210 packs 6 pixels in 16
// bytes, 8-bit YCbCr 2 in 4, and the RGB layouts 1 in 4.
inline int unit_pixels(rows::Layout layout) {
    switch (layout) {
    case rows::Layout::V210: return 6;
    case rows::Layout::UYVY8: return 2;
    default: return 1;
    }
}
inline int unit_size(rows::Layout layout) { return layout == rows::Layout::V210 ? 16 : 4; }

// Whether any pixel in a unit is lit (see rows::LIT).
inline bool unit_lit(const uint8_t* unit, rows::Layout layout) {
    switch (layout) {
    case rows::Layout::V210: {
        uint32_t w[4];
        std::memcpy(w, unit, 16);
        const int y[6] = {int((w[0] >> 10) & 0x3FF), int(w[1] & 0x3FF), int((w[1] >> 20) & 0x3FF),
                          int((w[2] >> 10) & 0x3FF), int(w[3] & 0x3FF), int((w[3] >> 20) & 0x3FF)};
        return *std::max_element(y, y + 6) > rows::LIT;
    }
    case rows::Layout::UYVY8:
        return std::max(unit[1], unit[3]) * 1023 / 255 > rows::LIT;
    default:
        return rows::level_at(unit, layout, 0) > rows::LIT;
    }
}

// One unit (unit_size bytes) of black in the layout's own encoding: limited-range black for YCbCr and 10-bit RGB
// (DeckLink's r210 uses video levels), 0 for 8-bit BGRA.
inline std::vector<uint8_t> black_unit(rows::Layout layout) {
    switch (layout) {
    case rows::Layout::V210: {
        const uint32_t a = 512u | (64u << 10) | (512u << 20), b = 64u | (512u << 10) | (64u << 20);
        const uint32_t w[4] = {a, b, a, b};
        std::vector<uint8_t> out(16);
        std::memcpy(out.data(), w, 16);
        return out;
    }
    case rows::Layout::UYVY8: return {0x80, 0x10, 0x80, 0x10};
    case rows::Layout::R210: {
        const uint32_t w = (64u << 20) | (64u << 10) | 64u;  // big-endian
        return {uint8_t(w >> 24), uint8_t(w >> 16), uint8_t(w >> 8), uint8_t(w)};
    }
    case rows::Layout::BGRA8: return {0, 0, 0, 0xFF};
    }
    return std::vector<uint8_t>(4, 0);
}

// One pixel's level (0-1023): luma for YCbCr, the largest of R, G and B for RGB.
inline int level_of(const uint8_t* row, rows::Layout layout, int x) {
    switch (layout) {
    case rows::Layout::V210: {
        // Each group of 6 pixels is 4 little-endian words; the lumas are, in order: word 0 bits
        // 10-19, word 1 bits 0-9 and 20-29, word 2 bits 10-19, word 3 bits 0-9 and 20-29.
        static constexpr int WORD[6] = {0, 1, 1, 2, 3, 3}, SHIFT[6] = {10, 0, 20, 10, 0, 20};
        const uint8_t* p = row + (x / 6) * 16 + WORD[x % 6] * 4;
        const uint32_t word = p[0] | (p[1] << 8) | (p[2] << 16) | (static_cast<uint32_t>(p[3]) << 24);
        return static_cast<int>((word >> SHIFT[x % 6]) & 0x3FF);
    }
    case rows::Layout::UYVY8:
        return row[x * 2 + 1] * 1023 / 255;
    default:
        return rows::level_at(row, layout, x);
    }
}

// Black in the layout, out of 1023: video levels but for 8-bit BGRA.
inline int black_level(rows::Layout layout) { return layout == rows::Layout::BGRA8 ? 0 : 64; }

// A row holding a line of subtitle has this many pixels of the text's white with black right beside
// them (letters' edges), and a line is at least this many such rows tall.
constexpr int TEXT_EDGES = 16;
constexpr int TEXT_ROWS = 2;

// Whether rows [from, to) hold a line of subtitle in `white` (out of 1023): see the top of this file.
inline bool text_in(const uint8_t* data, int width, int64_t row_bytes, rows::Layout layout, int from, int to,
                    int white) {
    const int black = black_level(layout);
    const int bright = black + (white - black) * 85 / 100, dark = black + (white - black) * 15 / 100;
    const int reach = std::max(2, width / 960);  // outline width: about 2 pixels at 1920, 4 at 3840
    int rows_with_text = 0;
    for (int y = from; y < to; ++y) {
        const uint8_t* row = data + row_bytes * y;
        int edges = 0;
        for (int x = reach; x < width - reach && edges < TEXT_EDGES; ++x) {
            if (level_of(row, layout, x) < bright) continue;
            if (level_of(row, layout, x - reach) <= dark || level_of(row, layout, x + reach) <= dark) ++edges;
        }
        if (edges >= TEXT_EDGES && ++rows_with_text >= TEXT_ROWS) return true;
    }
    return false;
}

// How far around a lit pixel to copy with it, in rows and units: about 4 pixels at 2160 lines.
inline int reach_rows(int height) { return std::max(1, height / 540); }
inline int reach_units(int height, rows::Layout layout) {
    return std::max(1, (reach_rows(height) + unit_pixels(layout) - 1) / unit_pixels(layout));
}

// A band with a row lit across more than this share of its width holds more than text: a
// player's progress bar or menu over the bars, or the picture itself. It isn't moved that frame.
constexpr double TEXT_ROW_MOST = 0.5;

// Builds a frame with the moves made. `spans` comes out as the frame in order, from the card's
// rows and from `scratch` (which must outlive them). A move that doesn't fit the frame is skipped,
// and so is one whose band holds more than text in this frame. So is one with a line of subtitle
// just beyond it over the picture: those are added to `held`, if given.
inline void apply(const uint8_t* data, int width, int height, int64_t row_bytes, rows::Layout layout,
                  const std::vector<Move>& moves, std::vector<uint8_t>& scratch, std::vector<Span>& spans,
                  std::vector<Move>* held = nullptr) {
    spans.clear();
    const int64_t total = row_bytes * height;
    if (!data || width <= 0 || height <= 0) {
        spans.push_back({data, total});
        return;
    }
    const int size = unit_size(layout);
    const int units = static_cast<int>(
        std::min<int64_t>(row_bytes / size, (width + unit_pixels(layout) - 1) / unit_pixels(layout)));

    // Each move that fits, with what's lit in its band.
    struct Band {
        Move move;
        std::vector<uint8_t> lit;
    };
    std::vector<Band> bands;
    for (const Move& m : moves) {
        if (!m.active() || m.from < 0 || m.to > height || m.from - m.shift < 0 || m.to - m.shift > height) continue;
        Band b{m, std::vector<uint8_t>(static_cast<size_t>(m.to - m.from) * units, 0)};
        bool text_only = true;
        for (int y = 0; y < m.to - m.from && text_only; ++y) {
            const uint8_t* src = data + row_bytes * (m.from + y);
            int count = 0;
            for (int u = 0; u < units; ++u) count += b.lit[size_t(y) * units + u] = unit_lit(src + u * size, layout);
            text_only = count <= TEXT_ROW_MOST * units;
        }
        if (!text_only) continue;
        // The text's white, and whether a line in it sits over the picture just beyond the band.
        int white = 0;
        for (int y = m.from; y < m.to; ++y)
            for (int x = 0; x < width; ++x) white = std::max(white, level_of(data + row_bytes * y, layout, x));
        if (white > rows::LIT) {
            const int tall = m.to - m.from;
            const int from = m.shift > 0 ? std::max(0, m.from - tall) : m.to;
            const int to = m.shift > 0 ? m.from : std::min(height, m.to + tall);
            if (text_in(data, width, row_bytes, layout, from, to, white)) {
                if (held) held->push_back(m);
                continue;
            }
        }
        bands.push_back(std::move(b));
    }
    if (bands.empty()) {
        spans.push_back({data, total});
        return;
    }

    // The rows that change: each band where it was, and where it goes.
    int lo = height, hi = 0;
    for (const Band& b : bands) {
        lo = std::min({lo, b.move.from, b.move.from - b.move.shift});
        hi = std::max({hi, b.move.to, b.move.to - b.move.shift});
    }
    scratch.assign(data + row_bytes * lo, data + row_bytes * hi);
    auto row = [&](int y) { return scratch.data() + row_bytes * (y - lo); };
    const std::vector<uint8_t> black = black_unit(layout);
    const int ry = reach_rows(height), rx = reach_units(height, layout);

    for (const Band& b : bands)  // where the bands were: bar again
        for (int y = b.move.from; y < b.move.to; ++y)
            for (int u = 0; u < units; ++u) std::memcpy(row(y) + u * size, black.data(), size);
    for (const Band& b : bands) {
        const Move& m = b.move;
        const int rows_n = m.to - m.from;
        // What's lit, widened by the reach so letters keep their outline.
        std::vector<uint8_t> near(b.lit.size(), 0);
        for (int y = 0; y < rows_n; ++y)
            for (int u = 0; u < units; ++u) {
                if (!b.lit[size_t(y) * units + u]) continue;
                for (int dy = std::max(0, y - ry); dy <= std::min(rows_n - 1, y + ry); ++dy)
                    for (int du = std::max(0, u - rx); du <= std::min(units - 1, u + rx); ++du)
                        near[size_t(dy) * units + du] = 1;
            }
        for (int y = 0; y < rows_n; ++y) {
            const uint8_t* src = data + row_bytes * (m.from + y);
            uint8_t* dst = row(m.from + y - m.shift);
            for (int u = 0; u < units; ++u)
                if (near[size_t(y) * units + u]) std::memcpy(dst + u * size, src + u * size, size);
        }
    }

    if (lo > 0) spans.push_back({data, row_bytes * lo});
    spans.push_back({scratch.data(), static_cast<int64_t>(scratch.size())});
    if (hi < height) spans.push_back({data + row_bytes * hi, row_bytes * (height - hi)});
}

}  // namespace subs
