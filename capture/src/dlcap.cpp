/*
 * dlcap - Blackmagic DeckLink capture bridge for vproc.
 *
 * Captures one DeckLink input with automatic format detection and streams the
 * raw frames into FIFOs that mpv reads with its rawvideo demuxer. Unlike
 * ffmpeg's DeckLink input, dlcap reads the HDR metadata (EOTF, colorspace,
 * mastering display, MaxCLL/MaxFALL) that arrives with each frame and survives
 * format changes.
 *
 * A "segment" is an unbroken run of valid signal in one format. Every segment
 * gets its own FIFO, so a reader always starts on a frame boundary and never
 * sees frames of two different formats.
 *
 * Protocol (one JSON object per line):
 *   stdout  events   hello, devices, device, signal, segment, colorimetry,
 *                    reader_gone, stats, frame (each frame's peak, as it's written), rows (with
 *                    the frames' peaks since the last), log, error, exit
 *   stdin   commands {"cmd":"new_segment"} {"cmd":"stats"} {"cmd":"quit"}
 *                    {"cmd":"hold","frames":N} (frames held back after measuring, from the
 *                    next segment on: look-ahead for tone mapping; 0 to MAX_HOLD)
 *                    {"cmd":"subtitles","bottom":[from,to,up],"top":[from,to,down]}
 *                    (rows of the bars to move into the picture; see subs.hpp)
 *
 * dlcap exits when stdin closes, so it never outlives its supervisor.
 */

#include "DeckLinkAPI.h"
#include "DeckLinkAPIVersion.h"
#include "frame_queue.hpp"
#include "rows.hpp"
#include "subs.hpp"

#include <algorithm>
#include <atomic>
#include <cctype>
#include <cerrno>
#include <chrono>
#include <cinttypes>
#include <cmath>
#include <condition_variable>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <iterator>
#include <mutex>
#include <optional>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <fcntl.h>
#include <getopt.h>
#include <poll.h>
#include <sys/stat.h>
#include <unistd.h>

#ifndef BLACKMAGIC_DECKLINK_API_VERSION
#error "DeckLink SDK headers not found: point DECKLINK_SDK_INCLUDE at the SDK's Linux/include folder"
#endif

// Desktop Video SDK 14.3 moved pixel access from the frame to IDeckLinkVideoBuffer.
#if BLACKMAGIC_DECKLINK_API_VERSION >= 0x0e030000
#define DLCAP_VIDEO_BUFFER_API 1
#endif

#define DLCAP_VERSION "1.0.0"

using namespace std::chrono_literals;

namespace {

std::atomic<bool> g_quit{false};

// ---------------------------------------------------------------------------
// JSON event output
// ---------------------------------------------------------------------------

class Json {
public:
    Json& str(const char* k, const std::string& v) { key(k); body_ += quote(v); return *this; }
    Json& integer(const char* k, int64_t v) { key(k); body_ += std::to_string(v); return *this; }
    Json& boolean(const char* k, bool v) { key(k); body_ += v ? "true" : "false"; return *this; }
    Json& raw(const char* k, const std::string& json) { key(k); body_ += json; return *this; }

    Json& num(const char* k, double v) {
        key(k);
        if (!std::isfinite(v)) {
            body_ += "null";
        } else {
            char buf[32];
            std::snprintf(buf, sizeof buf, "%.10g", v);
            body_ += buf;
        }
        return *this;
    }

    std::string text() const { return "{" + body_ + "}"; }

    static std::string quote(const std::string& s) {
        std::string out = "\"";
        for (unsigned char c : s) {
            switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20) {
                    char buf[8];
                    std::snprintf(buf, sizeof buf, "\\u%04x", c);
                    out += buf;
                } else {
                    out += static_cast<char>(c);
                }
            }
        }
        return out + "\"";
    }

private:
    void key(const char* k) {
        if (!body_.empty()) body_ += ',';
        body_ += quote(k);
        body_ += ':';
    }

    std::string body_;
};

std::mutex g_out_mutex;

void emit(const Json& event) {
    const std::string line = event.text();
    std::lock_guard<std::mutex> lock(g_out_mutex);
    std::fwrite(line.data(), 1, line.size(), stdout);
    std::fputc('\n', stdout);
    std::fflush(stdout);
}

void log_event(const char* level, const std::string& message) {
    emit(Json().str("event", "log").str("level", level).str("message", message));
}

void error_event(const std::string& code, const std::string& message) {
    emit(Json().str("event", "error").str("code", code).str("message", message));
}

// DeckLink returns heap strings on Linux that the caller must free().
std::string take_string(const char* s) {
    if (!s) return {};
    std::string out(s);
    std::free(const_cast<char*>(s));
    return out;
}

// ---------------------------------------------------------------------------
// Signal description
// ---------------------------------------------------------------------------

struct Colorimetry {
    std::string matrix = "bt709";   // bt601 | bt709 | bt2020
    std::string transfer = "sdr";   // sdr | pq | hlg
    bool has_mastering = false;
    double primaries[6] = {0, 0, 0, 0, 0, 0};  // R xy, G xy, B xy
    double white[2] = {0, 0};
    double max_luminance = 0;
    double min_luminance = 0;
    double max_cll = 0;
    double max_fall = 0;

    bool operator==(const Colorimetry& o) const {
        return matrix == o.matrix && transfer == o.transfer && has_mastering == o.has_mastering &&
               std::equal(std::begin(primaries), std::end(primaries), std::begin(o.primaries)) &&
               white[0] == o.white[0] && white[1] == o.white[1] &&
               max_luminance == o.max_luminance && min_luminance == o.min_luminance &&
               max_cll == o.max_cll && max_fall == o.max_fall;
    }
    bool operator!=(const Colorimetry& o) const { return !(*this == o); }

    std::string json() const {
        Json j;
        j.str("matrix", matrix).str("transfer", transfer).num("max_cll", max_cll).num("max_fall", max_fall);
        if (has_mastering) {
            char buf[256];
            std::snprintf(buf, sizeof buf, "[%.6g,%.6g,%.6g,%.6g,%.6g,%.6g]", primaries[0], primaries[1],
                          primaries[2], primaries[3], primaries[4], primaries[5]);
            std::string prim = buf;
            std::snprintf(buf, sizeof buf, "[%.6g,%.6g]", white[0], white[1]);
            Json m;
            m.raw("primaries", prim).raw("white", buf).num("max_luminance", max_luminance)
                .num("min_luminance", min_luminance);
            j.raw("mastering", m.text());
        } else {
            j.raw("mastering", "null");
        }
        return j.text();
    }
};

struct SignalFormat {
    BMDDisplayMode mode = bmdModeUnknown;
    std::string name;
    long width = 0;
    long height = 0;
    BMDTimeValue frame_duration = 0;
    BMDTimeScale time_scale = 0;
    BMDFieldDominance field = bmdProgressiveFrame;
    BMDPixelFormat pixel_format = bmdFormat10BitYUV;
    bool rgb = false;
    int bit_depth = 10;
};

const char* pixel_format_name(BMDPixelFormat pf) {
    switch (pf) {
    case bmdFormat10BitYUV: return "v210";
    case bmdFormat8BitYUV: return "2vuy";
    case bmdFormat10BitRGB: return "r210";
    case bmdFormat8BitBGRA: return "bgra";
    default: return "unknown";
    }
}

const char* field_name(BMDFieldDominance field) {
    switch (field) {
    case bmdUpperFieldFirst: return "tff";
    case bmdLowerFieldFirst: return "bff";
    case bmdProgressiveSegmentedFrame: return "psf";
    case bmdProgressiveFrame: return "progressive";
    default: return "unknown";
    }
}

// Follow the detected bit depth: a mismatch makes the driver keep reporting
// colorspace changes. 12-bit signals are captured at 10 bits, which is all the
// formats below (and mpv's decoders) carry.
BMDPixelFormat choose_pixel_format(BMDDetectedVideoInputFormatFlags flags, bool* rgb, int* bit_depth) {
    *bit_depth = (flags & bmdDetectedVideoInput8BitDepth)    ? 8
                 : (flags & bmdDetectedVideoInput12BitDepth) ? 12
                                                             : 10;
    *rgb = (flags & bmdDetectedVideoInputRGB444) != 0;
    if (*rgb) return *bit_depth == 8 ? bmdFormat8BitBGRA : bmdFormat10BitRGB;
    return *bit_depth == 8 ? bmdFormat8BitYUV : bmdFormat10BitYUV;
}

SignalFormat describe(IDeckLinkDisplayMode* mode, BMDPixelFormat pf, bool rgb, int bit_depth) {
    SignalFormat f;
    f.mode = mode->GetDisplayMode();
    const char* name = nullptr;
    if (mode->GetName(&name) == S_OK) f.name = take_string(name);
    f.width = mode->GetWidth();
    f.height = mode->GetHeight();
    mode->GetFrameRate(&f.frame_duration, &f.time_scale);
    f.field = mode->GetFieldDominance();
    f.pixel_format = pf;
    f.rgb = rgb;
    f.bit_depth = bit_depth;
    return f;
}

Colorimetry read_colorimetry(IDeckLinkVideoInputFrame* frame, const SignalFormat& fmt) {
    Colorimetry c;
    c.matrix = fmt.height <= 576 ? "bt601" : "bt709";

    IDeckLinkVideoFrameMetadataExtensions* meta = nullptr;
    if (frame->QueryInterface(IID_IDeckLinkVideoFrameMetadataExtensions, reinterpret_cast<void**>(&meta)) != S_OK ||
        !meta) {
        return c;
    }

    int64_t value = 0;
    if (meta->GetInt(bmdDeckLinkFrameMetadataColorspace, &value) == S_OK) {
        if (value == bmdColorspaceRec2020) c.matrix = "bt2020";
        else if (value == bmdColorspaceRec601) c.matrix = "bt601";
        else if (value == bmdColorspaceRec709) c.matrix = "bt709";
    }

    if (frame->GetFlags() & bmdFrameContainsHDRMetadata) {
        // CTA-861 EOTF codes: 0 SDR, 1 traditional HDR gamma, 2 PQ, 3 HLG.
        if (meta->GetInt(bmdDeckLinkFrameMetadataHDRElectroOpticalTransferFunc, &value) == S_OK) {
            c.transfer = value == 2 ? "pq" : value == 3 ? "hlg" : "sdr";
        }

        auto get = [&](BMDDeckLinkFrameMetadataID id, double* out) {
            double v = 0;
            if (meta->GetFloat(id, &v) == S_OK && std::isfinite(v)) {
                *out = v;
                return true;
            }
            return false;
        };

        c.has_mastering = get(bmdDeckLinkFrameMetadataHDRDisplayPrimariesRedX, &c.primaries[0]);
        get(bmdDeckLinkFrameMetadataHDRDisplayPrimariesRedY, &c.primaries[1]);
        get(bmdDeckLinkFrameMetadataHDRDisplayPrimariesGreenX, &c.primaries[2]);
        get(bmdDeckLinkFrameMetadataHDRDisplayPrimariesGreenY, &c.primaries[3]);
        get(bmdDeckLinkFrameMetadataHDRDisplayPrimariesBlueX, &c.primaries[4]);
        get(bmdDeckLinkFrameMetadataHDRDisplayPrimariesBlueY, &c.primaries[5]);
        get(bmdDeckLinkFrameMetadataHDRWhitePointX, &c.white[0]);
        get(bmdDeckLinkFrameMetadataHDRWhitePointY, &c.white[1]);
        get(bmdDeckLinkFrameMetadataHDRMaxDisplayMasteringLuminance, &c.max_luminance);
        get(bmdDeckLinkFrameMetadataHDRMinDisplayMasteringLuminance, &c.min_luminance);
        get(bmdDeckLinkFrameMetadataHDRMaximumContentLightLevel, &c.max_cll);
        get(bmdDeckLinkFrameMetadataHDRMaximumFrameAverageLightLevel, &c.max_fall);
        if (c.max_luminance <= 0) c.has_mastering = false;
    }

    meta->Release();
    return c;
}

// ---------------------------------------------------------------------------
// Frame ownership and queueing
// ---------------------------------------------------------------------------

// Owns one reference to a captured frame, tagged with its segment generation.
class FrameRef {
public:
    FrameRef() = default;
    FrameRef(IDeckLinkVideoInputFrame* frame, uint64_t generation, rows::CutDetector::Result shot = {})
        : frame_(frame), generation_(generation), shot_(shot) {
        if (frame_) frame_->AddRef();
    }
    FrameRef(FrameRef&& o) noexcept
        : frame_(std::exchange(o.frame_, nullptr)), generation_(o.generation_), shot_(o.shot_) {}
    FrameRef& operator=(FrameRef&& o) noexcept {
        if (this != &o) {
            reset();
            frame_ = std::exchange(o.frame_, nullptr);
            generation_ = o.generation_;
            shot_ = o.shot_;
        }
        return *this;
    }
    FrameRef(const FrameRef&) = delete;
    FrameRef& operator=(const FrameRef&) = delete;
    ~FrameRef() { reset(); }

    void reset() {
        if (frame_) frame_->Release();
        frame_ = nullptr;
    }
    IDeckLinkVideoInputFrame* get() const { return frame_; }
    uint64_t generation() const { return generation_; }
    // How much the frame differs from the one before, and whether it starts a new shot.
    const rows::CutDetector::Result& shot() const { return shot_; }

private:
    IDeckLinkVideoInputFrame* frame_ = nullptr;
    uint64_t generation_ = 0;
    rows::CutDetector::Result shot_;
};

// Read access to a frame's pixels for the lifetime of this object.
class FrameBytes {
public:
    explicit FrameBytes(IDeckLinkVideoInputFrame* frame) {
#ifdef DLCAP_VIDEO_BUFFER_API
        if (frame->QueryInterface(IID_IDeckLinkVideoBuffer, reinterpret_cast<void**>(&buffer_)) == S_OK && buffer_ &&
            buffer_->StartAccess(bmdBufferAccessRead) == S_OK) {
            accessing_ = true;
            buffer_->GetBytes(&data_);
        }
#else
        frame->GetBytes(&data_);
#endif
    }
    ~FrameBytes() {
#ifdef DLCAP_VIDEO_BUFFER_API
        if (buffer_) {
            if (accessing_) buffer_->EndAccess(bmdBufferAccessRead);
            buffer_->Release();
        }
#endif
    }
    FrameBytes(const FrameBytes&) = delete;
    FrameBytes& operator=(const FrameBytes&) = delete;

    const uint8_t* data() const { return static_cast<const uint8_t*>(data_); }

private:
    void* data_ = nullptr;
#ifdef DLCAP_VIDEO_BUFFER_API
    IDeckLinkVideoBuffer* buffer_ = nullptr;
    bool accessing_ = false;
#endif
};

// ---------------------------------------------------------------------------
// Capture
// ---------------------------------------------------------------------------

struct Options {
    std::string device = "0";
    std::string fifo_dir = "/run/vproc";
    size_t queue_depth = 2;
    int hold = 0;  // frames held back after measuring (see Capture::set_hold)
    int pipe_size = 1 << 20;
    bool list_only = false;
    std::string hdmi_dynamic_range = "sdr,pq,hlg";
};

struct Stats {
    std::atomic<uint64_t> captured{0};
    std::atomic<uint64_t> written{0};
    std::atomic<uint64_t> segment_written{0};   // written into the current segment's FIFO
    std::atomic<uint64_t> no_signal{0};
    std::atomic<uint64_t> dropped_queue{0};     // reader too slow
    std::atomic<uint64_t> dropped_at_cut{0};    // dropped at a cut, before the reader fell behind
    std::atomic<uint64_t> dropped_stale{0};     // belonged to a finished segment
    std::atomic<uint64_t> dropped_no_reader{0}; // nobody was reading the segment
    std::atomic<uint64_t> missed{0};            // never delivered by the card (gaps in its stream time)
    // Frames already waiting when a new one arrived, summed since the last stats event.
    std::atomic<uint64_t> queue_waiting{0};
    std::atomic<uint64_t> queue_samples{0};
};

// The source's real frame rate, measured on the host's monotonic clock.
//
// Arrival times are fitted with least squares against the card's own frame count
// (its stream time), so arrival jitter averages out and frames the card skipped
// don't bend the result. Those skips are counted too: a jump of more than one
// frame in the stream time means the card never delivered the frames between.
class FrameTiming {
public:
    void reset() { *this = FrameTiming(); }

    // Records one arrival and returns how many frames the card skipped just before it.
    uint64_t arrived(std::chrono::steady_clock::time_point now, IDeckLinkVideoInputFrame* frame, BMDTimeScale scale) {
        BMDTimeValue time = 0, duration = 0;
        const bool timed = scale > 0 && frame->GetStreamTime(&time, &duration, scale) == S_OK && duration > 0;

        int64_t index = last_index_ + 1;
        uint64_t skipped = 0;
        if (count_ == 0) {
            start_ = now;
            first_time_ = time;
            timed_ = timed;
            index = 0;
        } else if (timed_ && timed) {
            index = (time - first_time_ + duration / 2) / duration;  // nearest whole frame
            if (index > last_index_ + 1) skipped = static_cast<uint64_t>(index - last_index_ - 1);
            if (index <= last_index_) index = last_index_ + 1;     // never step backwards
        }

        const double t = std::chrono::duration<double>(now - start_).count();
        const double i = static_cast<double>(index);
        ++count_;
        sum_i_ += i;
        sum_t_ += t;
        sum_ii_ += i * i;
        sum_it_ += i * t;
        last_index_ = index;
        span_ = t;
        return skipped;
    }

    // Frames per second, or NaN until there are enough arrivals to fit.
    double fps() const {
        if (count_ < 3 || span_ <= 0) return NAN;
        const double n = static_cast<double>(count_);
        const double spread = n * sum_ii_ - sum_i_ * sum_i_;
        if (spread <= 0) return NAN;
        const double seconds_per_frame = (n * sum_it_ - sum_i_ * sum_t_) / spread;
        return seconds_per_frame > 0 ? 1.0 / seconds_per_frame : NAN;
    }

    // How long the measurement has been running, in seconds.
    double span() const { return span_; }

private:
    std::chrono::steady_clock::time_point start_{};
    BMDTimeValue first_time_ = 0;
    bool timed_ = false;
    int64_t last_index_ = 0;
    uint64_t count_ = 0;
    double sum_i_ = 0, sum_t_ = 0, sum_ii_ = 0, sum_it_ = 0;
    double span_ = 0;
};

// Holds the card's HDMI EDID with the dynamic ranges dlcap asks for. The SDK keeps a
// changed EDID only while this interface is held; releasing it restores the card's
// default, which leaves out HLG.
class HdmiInputEdid {
public:
    HdmiInputEdid() = default;
    HdmiInputEdid(const HdmiInputEdid&) = delete;
    HdmiInputEdid& operator=(const HdmiInputEdid&) = delete;
    ~HdmiInputEdid() {
        if (edid_) edid_->Release();
    }

    void apply(IDeckLink* decklink, int64_t ranges, const std::string& description) {
        if (decklink->QueryInterface(IID_IDeckLinkHDMIInputEDID, reinterpret_cast<void**>(&edid_)) != S_OK || !edid_) {
            edid_ = nullptr;
            log_event("info", "this card's HDMI EDID can't be changed; it keeps its default dynamic ranges");
            return;
        }
        if (edid_->SetInt(bmdDeckLinkHDMIInputEDIDDynamicRange, ranges) != S_OK || edid_->WriteToEDID() != S_OK) {
            log_event("warning", "could not update the card's HDMI EDID; it keeps its default dynamic ranges");
            edid_->Release();
            edid_ = nullptr;
            return;
        }
        log_event("info", "the card's HDMI EDID offers " + description);
    }

private:
    IDeckLinkHDMIInputEDID* edid_ = nullptr;
};

class Capture final : public IDeckLinkInputCallback {
public:
    Capture(IDeckLinkInput* input, Options options)
        : input_(input), options_(std::move(options)), queue_(options_.queue_depth) {
        set_hold(options_.hold);
    }

    ~Capture() { stop(); }

    bool start() {
        // Any mode works as a starting point: format detection switches to the
        // real signal through VideoInputFormatChanged.
        const BMDDisplayMode initial_mode = bmdModeHD1080p6000;
        IDeckLinkDisplayMode* mode = nullptr;
        if (input_->GetDisplayMode(initial_mode, &mode) != S_OK || !mode) {
            error_event("mode", "the card does not report the 1080p60 start-up mode");
            return false;
        }
        {
            std::lock_guard<std::mutex> lock(state_mutex_);
            format_ = describe(mode, bmdFormat10BitYUV, false, 10);
        }
        mode->Release();

        if (input_->SetCallback(this) != S_OK) {
            error_event("callback", "could not register the capture callback");
            return false;
        }
        if (input_->EnableVideoInput(initial_mode, bmdFormat10BitYUV, bmdVideoInputEnableFormatDetection) != S_OK) {
            error_event("busy", "could not enable video input; is another application using the card?");
            return false;
        }
        enabled_mode_ = initial_mode;
        enabled_pixel_format_ = bmdFormat10BitYUV;

        writer_ = std::thread(&Capture::writer_loop, this);
        if (input_->StartStreams() != S_OK) {
            error_event("start", "could not start the capture stream");
            return false;
        }
        started_ = true;
        return true;
    }

    void stop() {
        stopping_ = true;
        if (started_) {
            input_->StopStreams();
            input_->DisableVideoInput();
            started_ = false;
        }
        input_->SetCallback(nullptr);
        if (writer_.joinable()) writer_.join();
        queue_.clear();
        std::lock_guard<std::mutex> lock(state_mutex_);
        remove_fifo_locked();
    }

    // Ends the current segment; the next valid frame opens a fresh FIFO.
    // Rows of the bars to move into the picture from the next frame on (see subs.hpp). Empty: none.
    void set_subtitle_moves(std::vector<subs::Move> moves) {
        std::lock_guard<std::mutex> lock(moves_mutex_);
        moves_ = std::move(moves);
    }

    // Frames to hold back between measuring a frame and writing it, so its peak is reported
    // that much sooner than mpv shows it. Taken up when the next segment starts, so a segment
    // never gains or loses frames mid-stream.
    void set_hold(int frames) { hold_requested_ = static_cast<size_t>(std::clamp(frames, 0, MAX_HOLD)); }

    void request_new_segment() {
        std::lock_guard<std::mutex> lock(state_mutex_);
        begin_new_segment_locked();
    }

    void emit_stats() {
        uint64_t segment;
        bool present;
        double source_fps, source_span;
        {
            std::lock_guard<std::mutex> lock(state_mutex_);
            segment = announce_pending_ ? 0 : generation_;
            present = signal_present_;
            source_fps = present ? timing_.fps() : NAN;
            source_span = present ? timing_.span() : 0;
        }
        const uint64_t waiting = stats_.queue_waiting.exchange(0);
        const uint64_t samples = stats_.queue_samples.exchange(0);
        emit(Json()
                 .str("event", "stats")
                 .integer("segment", static_cast<int64_t>(segment))
                 .boolean("signal", present)
                 .integer("captured", static_cast<int64_t>(stats_.captured))
                 .integer("written", static_cast<int64_t>(stats_.written))
                 .integer("segment_written", static_cast<int64_t>(stats_.segment_written))
                 // When these counts were taken, on the same clock as Python's time.monotonic(),
                 // so the supervisor can line them up with what mpv is showing.
                 .num("at", std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count())
                 .integer("no_signal", static_cast<int64_t>(stats_.no_signal))
                 .integer("dropped_queue", static_cast<int64_t>(stats_.dropped_queue))
                 .integer("dropped_at_cut", static_cast<int64_t>(stats_.dropped_at_cut))
                 // Frames per second the source runs ahead of the display, once learned (else null).
                 .num("ahead_rate", queue_.ahead_rate() > 0 ? queue_.ahead_rate() : NAN)
                 // How long frames have waited in the queue lately: above nothing, the source is ahead.
                 .num("queue_wait_ms", queue_.waiting_ms())
                 .integer("dropped_stale", static_cast<int64_t>(stats_.dropped_stale))
                 .integer("dropped_no_reader", static_cast<int64_t>(stats_.dropped_no_reader))
                 .integer("missed", static_cast<int64_t>(stats_.missed))
                 .integer("queue", static_cast<int64_t>(queue_.size()))
                 .integer("held", static_cast<int64_t>(hold_.load()))  // frames held back for look-ahead
                 .num("queue_avg", samples ? static_cast<double>(waiting) / static_cast<double>(samples) : NAN)
                 .num("source_fps", source_fps)
                 .num("source_span", source_span));
    }

    // IUnknown: the object is owned by main(), so reference counting is nominal.
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID, LPVOID* ppv) override {
        *ppv = nullptr;
        return E_NOINTERFACE;
    }
    ULONG STDMETHODCALLTYPE AddRef() override { return ++refs_; }
    ULONG STDMETHODCALLTYPE Release() override { return --refs_; }

    HRESULT STDMETHODCALLTYPE VideoInputFormatChanged(BMDVideoInputFormatChangedEvents,
                                                      IDeckLinkDisplayMode* mode,
                                                      BMDDetectedVideoInputFormatFlags flags) override {
        if (!mode) return S_OK;

        bool rgb = false;
        int bit_depth = 10;
        const BMDPixelFormat pixel_format = choose_pixel_format(flags, &rgb, &bit_depth);
        const BMDDisplayMode display_mode = mode->GetDisplayMode();

        // Only re-arm when something we capture with actually changed. This
        // also stops a 12-bit signal captured at 10 bits from looping.
        if (display_mode == enabled_mode_ && pixel_format == enabled_pixel_format_) return S_OK;

        input_->PauseStreams();
        if (input_->EnableVideoInput(display_mode, pixel_format, bmdVideoInputEnableFormatDetection) != S_OK) {
            error_event("enable", "could not switch the input to the detected format");
            input_->StartStreams();
            return S_OK;
        }
        input_->FlushStreams();
        input_->StartStreams();
        enabled_mode_ = display_mode;
        enabled_pixel_format_ = pixel_format;

        std::lock_guard<std::mutex> lock(state_mutex_);
        format_ = describe(mode, pixel_format, rgb, bit_depth);
        begin_new_segment_locked();
        log_event("info", "input format changed to " + format_.name + " " + pixel_format_name(pixel_format));
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE VideoInputFrameArrived(IDeckLinkVideoInputFrame* frame,
                                                     IDeckLinkAudioInputPacket*) override {
        if (!frame || stopping_) return S_OK;
        ++stats_.captured;

        std::unique_lock<std::mutex> lock(state_mutex_);

        if (frame->GetFlags() & bmdFrameHasNoInputSource) {
            ++stats_.no_signal;
            if (signal_present_ || !signal_reported_) {
                if (signal_present_) begin_new_segment_locked();
                signal_present_ = false;
                signal_reported_ = true;
                emit(Json().str("event", "signal").boolean("present", false));
            }
            return S_OK;
        }

        if (!signal_present_) {
            signal_present_ = true;
            signal_reported_ = true;
            emit(Json().str("event", "signal").boolean("present", true));
        }

        stats_.missed += timing_.arrived(std::chrono::steady_clock::now(), frame, format_.time_scale);
        const Colorimetry colorimetry = read_colorimetry(frame, format_);

        if (announce_pending_) {
            if (!announce_segment_locked(frame, colorimetry)) return S_OK;
        } else if (colorimetry != colorimetry_) {
            colorimetry_ = colorimetry;
            emit(Json()
                     .str("event", "colorimetry")
                     .integer("segment", static_cast<int64_t>(generation_))
                     .raw("colorimetry", colorimetry.json()));
        }

        const uint64_t generation = generation_;
        lock.unlock();

        const rows::CutDetector::Result shot = detect_cut(frame, generation);
        stats_.queue_waiting += queue_.size();
        ++stats_.queue_samples;
        const QueueDrops dropped = queue_.push(FrameRef(frame, generation, shot));
        stats_.dropped_queue += dropped.full;
        stats_.dropped_at_cut += dropped.at_cut;
        return S_OK;
    }

private:
    std::string fifo_path(uint64_t generation) const {
        return options_.fifo_dir + "/seg-" + std::to_string(generation) + ".fifo";
    }

    void remove_fifo_locked() {
        if (!fifo_path_.empty()) {
            ::unlink(fifo_path_.c_str());
            fifo_path_.clear();
        }
    }

    void begin_new_segment_locked() {
        timing_.reset();
        queue_.new_source({format_.width, format_.height, format_.frame_duration, format_.time_scale});
        ++generation_;
        active_generation_.store(generation_);
        announce_pending_ = true;
        remove_fifo_locked();  // a reader that already has it open keeps reading to EOF
    }

    bool announce_segment_locked(IDeckLinkVideoInputFrame* frame, const Colorimetry& colorimetry) {
        // Trust the frame over the mode table for geometry.
        format_.width = frame->GetWidth();
        format_.height = frame->GetHeight();
        const long row_bytes = frame->GetRowBytes();
        const int64_t frame_bytes = static_cast<int64_t>(row_bytes) * format_.height;

        const std::string path = fifo_path(generation_);
        ::unlink(path.c_str());
        if (::mkfifo(path.c_str(), 0660) != 0) {
            error_event("fifo", "mkfifo " + path + ": " + std::strerror(errno));
            return false;
        }
        fifo_path_ = path;
        segment_frame_bytes_.store(frame_bytes);
        colorimetry_ = colorimetry;
        announce_pending_ = false;

        emit(Json()
                 .str("event", "segment")
                 .integer("segment", static_cast<int64_t>(generation_))
                 .str("path", path)
                 .str("mode", format_.name)
                 .integer("width", format_.width)
                 .integer("height", format_.height)
                 .integer("row_bytes", row_bytes)
                 .integer("frame_bytes", frame_bytes)
                 .integer("fps_num", static_cast<int64_t>(format_.time_scale))
                 .integer("fps_den", static_cast<int64_t>(format_.frame_duration))
                 .str("field", field_name(format_.field))
                 .str("pixel_format", pixel_format_name(format_.pixel_format))
                 .str("signal", format_.rgb ? "rgb444" : "ycbcr422")
                 .integer("bit_depth", format_.bit_depth)
                 .raw("colorimetry", colorimetry.json()));
        return true;
    }

    // Opens the segment FIFO without blocking, waiting for mpv to start reading.
    // Gives up when the segment ends or dlcap shuts down.
    int open_writer(uint64_t generation) {
        const std::string path = fifo_path(generation);
        while (!g_quit && !stopping_ && active_generation_.load() == generation) {
            const int fd = ::open(path.c_str(), O_WRONLY | O_NONBLOCK | O_CLOEXEC);
            if (fd >= 0) {
                ::fcntl(fd, F_SETPIPE_SZ, options_.pipe_size);  // best effort
                return fd;
            }
            if (errno != ENXIO && errno != EINTR) return -1;  // ENXIO: no reader yet
            std::this_thread::sleep_for(5ms);
        }
        return -1;
    }

    enum class WriteResult { Ok, ReaderGone, Aborted, Skipped };

    WriteResult write_frame(int fd, const FrameRef& frame) {
        IDeckLinkVideoInputFrame* f = frame.get();
        const int64_t total = static_cast<int64_t>(f->GetRowBytes()) * f->GetHeight();
        if (total != segment_frame_bytes_.load()) return WriteResult::Skipped;

        FrameBytes bytes(f);
        if (!bytes.data()) return WriteResult::Skipped;

        std::vector<subs::Move> moves;
        {
            std::lock_guard<std::mutex> lock(moves_mutex_);
            moves = moves_;
        }
        rows::Layout layout;
        if (moves.empty() || !layout_of(f, layout)) {
            spans_.assign(1, subs::Span{bytes.data(), total});
        } else {
            held_moves_.clear();
            subs::apply(bytes.data(), static_cast<int>(f->GetWidth()), static_cast<int>(f->GetHeight()),
                        f->GetRowBytes(), layout, moves, moved_rows_, spans_, &held_moves_);
            for (const subs::Move& m : held_moves_) held_sides_ |= m.shift > 0 ? HELD_BOTTOM : HELD_TOP;
        }

        for (const subs::Span& span : spans_) {
            int64_t offset = 0;
            while (offset < span.bytes) {
                const ssize_t n = ::write(fd, span.data + offset, static_cast<size_t>(span.bytes - offset));
                if (n > 0) {
                    offset += n;
                    continue;
                }
                if (n < 0 && errno == EINTR) continue;
                if (n < 0 && errno == EAGAIN) {
                    if (g_quit || stopping_ || active_generation_.load() != frame.generation())
                        return WriteResult::Aborted;
                    pollfd p{fd, POLLOUT, 0};
                    ::poll(&p, 1, 50);
                    if (p.revents & POLLERR) return WriteResult::ReaderGone;
                    continue;
                }
                return WriteResult::ReaderGone;  // EPIPE or another hard error
            }
        }
        report_rows(f, bytes.data(), frame.generation());  // the card's frame, as it came
        return WriteResult::Ok;
    }

    static bool layout_of(IDeckLinkVideoInputFrame* f, rows::Layout& layout) {
        switch (f->GetPixelFormat()) {
        case bmdFormat10BitYUV: layout = rows::Layout::V210; return true;
        case bmdFormat8BitYUV: layout = rows::Layout::UYVY8; return true;
        case bmdFormat10BitRGB: layout = rows::Layout::R210; return true;
        case bmdFormat8BitBGRA: layout = rows::Layout::BGRA8; return true;
        default: return false;
        }
    }

    // Compares a frame that just arrived with the one before it (see rows.hpp), on the SDK's
    // callback thread, so the frame carries the result through the queue. A new segment starts
    // afresh: its first frame has nothing to differ from.
    rows::CutDetector::Result detect_cut(IDeckLinkVideoInputFrame* f, uint64_t generation) {
        rows::Layout layout;
        if (!layout_of(f, layout)) return {};
        if (generation != cut_generation_) {
            cuts_.reset();
            cut_generation_ = generation;
        }
        FrameBytes bytes(f);
        if (!bytes.data()) return {};
        std::vector<float> thumb = rows::thumbnail(bytes.data(), static_cast<int>(f->GetWidth()),
                                                   static_cast<int>(f->GetHeight()), f->GetRowBytes(), layout);
        const rows::Level level = rows::frame_level(thumb, layout);
        rows::CutDetector::Result shot = cuts_.add(std::move(thumb));
        shot.level = level;
        return shot;
    }

    // Measures a frame as the writer takes it from the queue (see rows.hpp): its peak and how
    // much it changed from the last, reported straight away and gathered for the next rows
    // report. `n` is its number in the segment: the frames before it are written first, in order.
    void measure_frame(const FrameRef& frame, uint64_t n) {
        IDeckLinkVideoInputFrame* f = frame.get();
        rows::Layout layout;
        if (!layout_of(f, layout)) return;
        FrameBytes bytes(f);
        if (!bytes.data()) return;
        const uint8_t* data = bytes.data();
        const rows::CutDetector::Result& shot = frame.shot();
        const int width = static_cast<int>(f->GetWidth()), height = static_cast<int>(f->GetHeight());
        const auto now = std::chrono::steady_clock::now();
        const int row_step = std::max(1, height / PEAK_ROWS);
        const rows::Peak peak = rows::peak(data, width, height, f->GetRowBytes(), layout, row_step);
        std::string top = "[";
        for (size_t i = 0; i < peak.top.size(); ++i) top += (i ? "," : "") + std::to_string(peak.top[i]);
        const std::string measured = Json()
                      .integer("n", static_cast<int64_t>(n))  // its number in the segment, from 0
                      .integer("samples", peak.samples)
                      .raw("top", top + "]")
                      .integer("change", std::lround(shot.change * 1000))  // from the frame before, per thousand
                      .boolean("cut", shot.cut)
                      // Average level of what isn't black, per ten thousand of the PQ scale, and how
                      // much of the frame that is, per thousand: what tone mapping spots scene changes by.
                      .integer("avg", std::lround(shot.level.average * 10000))
                      .integer("lit", std::lround(shot.level.lit * 1000))
                      .text();
        if (!peaks_.empty()) peaks_ += ',';
        peaks_ += measured;
        // And straight away on its own, stamped with when it was measured, so vproc has it while
        // the frame is still held here and in mpv: how far ahead is what tone mapping fixes can use.
        emit(Json()
                 .str("event", "frame")
                 .integer("segment", static_cast<int64_t>(frame.generation()))
                 .num("at", std::chrono::duration<double>(now.time_since_epoch()).count())
                 .raw("frame", measured));
    }

    // A few times a second, where the frame just written is lit, band by band, reported with the
    // frames measured since. Runs after the frame is in the FIFO, so it never delays the picture.
    void report_rows(IDeckLinkVideoInputFrame* f, const uint8_t* data, uint64_t generation) {
        rows::Layout layout;
        if (!layout_of(f, layout)) return;
        const int width = static_cast<int>(f->GetWidth()), height = static_cast<int>(f->GetHeight());
        const auto now = std::chrono::steady_clock::now();
        if (now < next_rows_) return;
        next_rows_ = now + ROWS_INTERVAL;
        const std::vector<rows::Band> bands = rows::analyse(data, width, height, f->GetRowBytes(), layout, ROW_BANDS);
        emit(Json()
                 .str("event", "rows")
                 .integer("segment", static_cast<int64_t>(generation))
                 .integer("width", width)
                 .integer("height", height)
                 .raw("lit", rows::json_array(bands, &rows::Band::lit))
                 .raw("bright", rows::json_array(bands, &rows::Band::bright))
                 .raw("left", rows::json_array(bands, &rows::Band::left))
                 .raw("right", rows::json_array(bands, &rows::Band::right))
                 // Bars whose subtitles weren't moved since the last report, as they reached over the picture.
                 .raw("held", std::string("[") + (held_sides_ & HELD_TOP ? "\"top\"" : "") +
                                  (held_sides_ == (HELD_TOP | HELD_BOTTOM) ? "," : "") +
                                  (held_sides_ & HELD_BOTTOM ? "\"bottom\"" : "") + "]")
                 .raw("frames", "[" + peaks_ + "]"));
        peaks_.clear();
        held_sides_ = 0;
    }

    void writer_loop() {
        int fd = -1;
        uint64_t fd_generation = 0;
        uint64_t abandoned_generation = 0;
        // Frames measured but not yet written (the look-ahead), and the segment they're counted in.
        std::deque<FrameRef> held;
        uint64_t measured_generation = 0, measured = 0;

        auto close_fd = [&] {
            if (fd >= 0) ::close(fd);
            fd = -1;
        };

        while (!g_quit && !stopping_) {
            std::optional<FrameRef> item = queue_.pop(100ms);
            const uint64_t active = active_generation_.load();

            // The segment ended: closing our end gives the reader a clean EOF, and what it held goes.
            if (fd >= 0 && fd_generation != active) close_fd();
            if (!held.empty() && held.front().generation() != active) {
                stats_.dropped_stale += held.size();
                held.clear();
            }
            if (!item) continue;

            FrameRef frame = std::move(*item);
            if (frame.generation() != active) {
                ++stats_.dropped_stale;
                continue;
            }
            if (frame.generation() == abandoned_generation) {
                ++stats_.dropped_no_reader;
                continue;
            }
            if (frame.generation() != measured_generation) {  // a new segment: the hold asked for starts now
                measured_generation = frame.generation();
                measured = 0;
                hold_ = hold_requested_.load();
            }
            measure_frame(frame, measured++);
            held.push_back(std::move(frame));
            if (held.size() <= hold_) continue;  // still filling the look-ahead
            frame = std::move(held.front());
            held.pop_front();

            if (fd < 0) {
                fd = open_writer(frame.generation());
                if (fd < 0) {
                    ++stats_.dropped_no_reader;
                    continue;
                }
                fd_generation = frame.generation();
                stats_.segment_written = 0;
            }

            switch (write_frame(fd, frame)) {
            case WriteResult::Ok:
                ++stats_.written;
                ++stats_.segment_written;
                break;
            case WriteResult::Skipped:
                ++stats_.dropped_stale;
                break;
            case WriteResult::Aborted:
                close_fd();
                break;
            case WriteResult::ReaderGone:
                // A FIFO can't be rejoined mid-stream; the supervisor asks for
                // a new segment when it wants to read again.
                emit(Json().str("event", "reader_gone").integer("segment", static_cast<int64_t>(fd_generation)));
                abandoned_generation = fd_generation;
                stats_.dropped_no_reader += held.size();
                held.clear();
                close_fd();
                break;
            }
        }
        close_fd();
    }

    static constexpr auto ROWS_INTERVAL = 200ms;  // how often the lit bands are reported
    static constexpr int ROW_BANDS = 216;          // bands per frame: 5 rows each at 1080 lines
    static constexpr int PEAK_ROWS = 540;          // rows read per frame for its peak: every 2nd at 1080 lines
    static constexpr int MAX_HOLD = 8;             // most frames held back for look-ahead

    rows::CutDetector cuts_;      // the callback thread's: finds the cuts between shots
    uint64_t cut_generation_ = 0;  // the segment cuts_ is following
    IDeckLinkInput* input_;
    Options options_;
    FrameQueue<FrameRef> queue_;
    Stats stats_;
    std::thread writer_;
    std::atomic<ULONG> refs_{1};
    std::atomic<bool> stopping_{false};
    bool started_ = false;
    std::chrono::steady_clock::time_point next_rows_{};  // the writer thread's alone
    std::atomic<size_t> hold_requested_{0};  // look-ahead asked for, from the next segment
    std::atomic<size_t> hold_{0};            // look-ahead of the segment being written
    std::string peaks_;  // frames' peaks since the last report, as JSON objects (the writer thread's alone)
    std::vector<uint8_t> moved_rows_;  // the rows subtitles were moved in (the writer thread's alone)
    std::vector<subs::Span> spans_;    // the frame being written, in runs (the writer thread's alone)
    std::vector<subs::Move> held_moves_;  // moves this frame left alone (the writer thread's alone)
    static constexpr int HELD_TOP = 1, HELD_BOTTOM = 2;
    int held_sides_ = 0;  // bars whose subtitles were left alone since the last rows report (writer thread)
    std::mutex moves_mutex_;
    std::vector<subs::Move> moves_;  // subtitles to move, as vproc last asked

    // Touched only from the SDK's format-change callback (and start()).
    BMDDisplayMode enabled_mode_ = bmdModeUnknown;
    BMDPixelFormat enabled_pixel_format_ = bmdFormat10BitYUV;

    std::mutex state_mutex_;
    SignalFormat format_;
    FrameTiming timing_;
    Colorimetry colorimetry_;
    uint64_t generation_ = 1;
    bool announce_pending_ = true;
    bool signal_present_ = false;
    bool signal_reported_ = false;
    std::string fifo_path_;

    std::atomic<uint64_t> active_generation_{1};
    std::atomic<int64_t> segment_frame_bytes_{0};
};

// ---------------------------------------------------------------------------
// Device discovery
// ---------------------------------------------------------------------------

struct Device {
    int index = 0;
    IDeckLink* decklink = nullptr;
    std::string name;
    std::string model;
    int64_t persistent_id = -1;
    bool can_capture = false;
    bool format_detection = false;
    bool hdr_metadata = false;
};

std::vector<Device> enumerate_devices(IDeckLinkIterator* iterator) {
    std::vector<Device> devices;
    IDeckLink* decklink = nullptr;
    while (iterator->Next(&decklink) == S_OK) {
        Device d;
        d.index = static_cast<int>(devices.size());
        d.decklink = decklink;

        const char* text = nullptr;
        if (decklink->GetDisplayName(&text) == S_OK) d.name = take_string(text);
        if (decklink->GetModelName(&text) == S_OK) d.model = take_string(text);

        IDeckLinkProfileAttributes* attributes = nullptr;
        if (decklink->QueryInterface(IID_IDeckLinkProfileAttributes, reinterpret_cast<void**>(&attributes)) == S_OK &&
            attributes) {
            int64_t value = 0;
            bool flag = false;
            if (attributes->GetInt(BMDDeckLinkPersistentID, &value) == S_OK) d.persistent_id = value;
            if (attributes->GetInt(BMDDeckLinkVideoIOSupport, &value) == S_OK)
                d.can_capture = (value & bmdDeviceSupportsCapture) != 0;
            if (attributes->GetFlag(BMDDeckLinkSupportsInputFormatDetection, &flag) == S_OK) d.format_detection = flag;
            if (attributes->GetFlag(BMDDeckLinkSupportsHDRMetadata, &flag) == S_OK) d.hdr_metadata = flag;
            attributes->Release();
        }
        devices.push_back(std::move(d));
    }
    return devices;
}

std::string device_json(const Device& d) {
    return Json()
        .integer("index", d.index)
        .str("name", d.name)
        .str("model", d.model)
        .integer("persistent_id", d.persistent_id)
        .boolean("can_capture", d.can_capture)
        .boolean("format_detection", d.format_detection)
        .boolean("hdr_metadata", d.hdr_metadata)
        .text();
}

std::string lower(std::string s) {
    for (auto& c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    return s;
}

// Accepts an index ("0"), a persistent ID ("id:12345") or part of the name.
const Device* select_device(const std::vector<Device>& devices, const std::string& spec) {
    if (spec.rfind("id:", 0) == 0) {
        const int64_t id = std::strtoll(spec.c_str() + 3, nullptr, 0);
        for (const auto& d : devices)
            if (d.persistent_id == id) return &d;
        return nullptr;
    }
    if (!spec.empty() && spec.find_first_not_of("0123456789") == std::string::npos) {
        const size_t index = std::strtoul(spec.c_str(), nullptr, 10);
        return index < devices.size() ? &devices[index] : nullptr;
    }
    const std::string needle = lower(spec);
    for (const auto& d : devices)
        if (lower(d.name).find(needle) != std::string::npos) return &d;
    return nullptr;
}

// ---------------------------------------------------------------------------
// Command channel
// ---------------------------------------------------------------------------

// The whole numbers in the array after "key" in a one-line JSON object: "bottom":[1880,2070,180].
std::vector<int> numbers_of(const std::string& line, const std::string& key) {
    std::vector<int> out;
    const size_t at = line.find("\"" + key + "\"");
    if (at == std::string::npos) return out;
    const size_t open = line.find('[', at), close = line.find(']', at);
    if (open == std::string::npos || close == std::string::npos || close < open) return out;
    const std::string inside = line.substr(open + 1, close - open - 1);
    size_t start = 0;
    while (start < inside.size()) {
        size_t end = inside.find(',', start);
        if (end == std::string::npos) end = inside.size();
        try {
            out.push_back(std::stoi(inside.substr(start, end - start)));
        } catch (const std::exception&) {
            return {};
        }
        start = end + 1;
    }
    return out;
}

// The whole number after "key" in a one-line JSON object, or 0: "frames":2.
int number_of(const std::string& line, const std::string& key) {
    const size_t at = line.find("\"" + key + "\"");
    if (at == std::string::npos) return 0;
    const size_t colon = line.find(':', at);
    if (colon == std::string::npos) return 0;
    try {
        return std::stoi(line.substr(colon + 1));
    } catch (const std::exception&) {
        return 0;
    }
}

// The moves in a "subtitles" command: the bottom band moved up, the top band moved down.
std::vector<subs::Move> moves_of(const std::string& line) {
    std::vector<subs::Move> moves;
    const std::vector<int> bottom = numbers_of(line, "bottom"), top = numbers_of(line, "top");
    if (bottom.size() == 3 && bottom[2] > 0) moves.push_back({bottom[0], bottom[1], bottom[2]});
    if (top.size() == 3 && top[2] > 0) moves.push_back({top[0], top[1], -top[2]});
    return moves;
}

// Extracts the "cmd" value from a one-line JSON object. The supervisor only ever
// sends {"cmd":"<word>"}, with a few arrays of numbers, so a full parser isn't warranted.
std::string command_of(const std::string& line) {
    const size_t key = line.find("\"cmd\"");
    if (key == std::string::npos) return {};
    const size_t open = line.find('"', line.find(':', key));
    if (open == std::string::npos) return {};
    const size_t close = line.find('"', open + 1);
    if (close == std::string::npos) return {};
    return line.substr(open + 1, close - open - 1);
}

void run_command_loop(Capture& capture) {
    std::string pending;
    auto next_stats = std::chrono::steady_clock::now() + 2s;
    char buf[1024];

    while (!g_quit) {
        pollfd p{STDIN_FILENO, POLLIN, 0};
        const int ready = ::poll(&p, 1, 250);
        if (ready > 0) {
            const ssize_t n = ::read(STDIN_FILENO, buf, sizeof buf);
            if (n == 0) break;  // supervisor went away
            if (n < 0 && errno != EINTR && errno != EAGAIN) break;
            if (n > 0) pending.append(buf, static_cast<size_t>(n));

            size_t newline;
            while ((newline = pending.find('\n')) != std::string::npos) {
                const std::string line = pending.substr(0, newline);
                const std::string cmd = command_of(line);
                pending.erase(0, newline + 1);
                if (cmd == "new_segment") capture.request_new_segment();
                else if (cmd == "subtitles") capture.set_subtitle_moves(moves_of(line));
                else if (cmd == "hold") capture.set_hold(number_of(line, "frames"));
                else if (cmd == "stats") capture.emit_stats();
                else if (cmd == "quit") g_quit = true;
                else if (!cmd.empty()) log_event("warning", "unknown command: " + cmd);
            }
        }
        if (std::chrono::steady_clock::now() >= next_stats) {
            capture.emit_stats();
            next_stats += 2s;
        }
    }
}

// ---------------------------------------------------------------------------
// main
// ---------------------------------------------------------------------------

// Parses "sdr,pq,hlg" into BMDDynamicRange bits and a readable description.
// "default" (or an empty list) means leave the card's EDID as it is: *ranges = -1.
bool parse_dynamic_ranges(const std::string& list, int64_t* ranges, std::string* description) {
    *ranges = -1;
    description->clear();
    if (list.empty() || list == "default") return true;
    struct Range { const char* name; int64_t bits; const char* label; };
    static const Range known[] = {
        {"sdr", bmdDynamicRangeSDR, "SDR"},
        {"pq", bmdDynamicRangeHDRStaticPQ, "HDR10 (PQ)"},
        {"hlg", bmdDynamicRangeHDRStaticHLG, "HLG"},
    };
    int64_t bits = 0;
    std::vector<std::string> labels;
    size_t start = 0;
    while (start <= list.size()) {
        size_t end = list.find(',', start);
        if (end == std::string::npos) end = list.size();
        const std::string item = list.substr(start, end - start);
        start = end + 1;
        const auto match = std::find_if(std::begin(known), std::end(known),
                                        [&](const Range& r) { return item == r.name; });
        if (match == std::end(known)) return false;
        bits |= match->bits;
        labels.emplace_back(match->label);
    }
    for (size_t i = 0; i < labels.size(); ++i)
        *description += (i == 0 ? "" : i + 1 == labels.size() ? " and " : ", ") + labels[i];
    *ranges = bits;
    return true;
}

void usage() {
    std::fprintf(stderr,
                 "usage: dlcap [--device SPEC] [--fifo-dir DIR] [--queue-depth N] [--hold N]\n"
                 "             [--hdmi-dynamic-range LIST] [--list]\n"
                 "  --device SPEC       index (0), persistent id (id:1234) or part of the name\n"
                 "  --fifo-dir DIR      where segment FIFOs are created (default /run/vproc)\n"
                 "  --queue-depth N     frames buffered for a slow reader (default 2)\n"
                 "  --hold N            frames held back after they're measured, so their peaks\n"
                 "                      are reported that much ahead of the picture (0-8, default 0)\n"
                 "  --hdmi-dynamic-range LIST\n"
                 "                      what the card's HDMI EDID offers: any of sdr,pq,hlg\n"
                 "                      (default sdr,pq,hlg), or 'default' to leave the EDID alone\n"
                 "  --list              print the devices and exit\n");
}

bool parse_options(int argc, char** argv, Options* opts) {
    static const option long_options[] = {
        {"device", required_argument, nullptr, 'd'},
        {"fifo-dir", required_argument, nullptr, 'f'},
        {"queue-depth", required_argument, nullptr, 'q'},
        {"hold", required_argument, nullptr, 'k'},
        {"hdmi-dynamic-range", required_argument, nullptr, 'r'},
        {"list", no_argument, nullptr, 'l'},
        {"help", no_argument, nullptr, 'h'},
        {nullptr, 0, nullptr, 0},
    };
    int c;
    while ((c = getopt_long(argc, argv, "d:f:q:k:r:lh", long_options, nullptr)) != -1) {
        switch (c) {
        case 'd': opts->device = optarg; break;
        case 'f': opts->fifo_dir = optarg; break;
        case 'q': opts->queue_depth = std::strtoul(optarg, nullptr, 10); break;
        case 'k': opts->hold = std::atoi(optarg); break;
        case 'r': opts->hdmi_dynamic_range = optarg; break;
        case 'l': opts->list_only = true; break;
        default: return false;
        }
    }
    int64_t ranges;
    std::string description;
    if (!parse_dynamic_ranges(opts->hdmi_dynamic_range, &ranges, &description)) {
        std::fprintf(stderr, "dlcap: --hdmi-dynamic-range takes 'default' or any of sdr,pq,hlg\n");
        return false;
    }
    return true;
}

void on_signal(int) { g_quit = true; }

}  // namespace

int main(int argc, char** argv) {
    Options opts;
    if (!parse_options(argc, argv, &opts)) {
        usage();
        return 64;
    }

    std::signal(SIGPIPE, SIG_IGN);
    std::signal(SIGTERM, on_signal);
    std::signal(SIGINT, on_signal);

    std::string driver_version = "unknown";
    if (IDeckLinkAPIInformation* info = CreateDeckLinkAPIInformationInstance()) {
        const char* text = nullptr;
        if (info->GetString(BMDDeckLinkAPIVersion, &text) == S_OK) driver_version = take_string(text);
        info->Release();
    }
    emit(Json()
             .str("event", "hello")
             .str("version", DLCAP_VERSION)
             .str("sdk", BLACKMAGIC_DECKLINK_API_VERSION_STRING)
             .str("driver", driver_version));

    IDeckLinkIterator* iterator = CreateDeckLinkIteratorInstance();
    if (!iterator) {
        error_event("driver", "libDeckLinkAPI.so could not be loaded; install Desktop Video on the host and mount it");
        return 2;
    }

    std::vector<Device> devices = enumerate_devices(iterator);
    std::string list;
    for (const auto& d : devices) list += (list.empty() ? "" : ",") + device_json(d);
    emit(Json().str("event", "devices").raw("devices", "[" + list + "]"));

    auto release_all = [&] {
        for (auto& d : devices) d.decklink->Release();
        iterator->Release();
    };

    if (opts.list_only) {
        release_all();
        return 0;
    }

    const Device* device = select_device(devices, opts.device);
    if (!device) {
        error_event("no_device", devices.empty() ? "no DeckLink devices found"
                                                 : "no DeckLink device matches '" + opts.device + "'");
        release_all();
        return 3;
    }
    if (!device->can_capture || !device->format_detection) {
        error_event("unsupported", device->name + " does not support capture with format detection");
        release_all();
        return 4;
    }

    IDeckLinkInput* input = nullptr;
    if (device->decklink->QueryInterface(IID_IDeckLinkInput, reinterpret_cast<void**>(&input)) != S_OK || !input) {
        error_event("no_input", device->name + " has no input interface");
        release_all();
        return 4;
    }

    if (::mkdir(opts.fifo_dir.c_str(), 0770) != 0 && errno != EEXIST) {
        error_event("fifo", "cannot create " + opts.fifo_dir + ": " + std::strerror(errno));
        input->Release();
        release_all();
        return 5;
    }

    emit(Json().str("event", "device").raw("device", device_json(*device)));

    // Held until dlcap exits: releasing it would put the card's default EDID back.
    HdmiInputEdid edid;
    int64_t ranges;
    std::string range_names;
    parse_dynamic_ranges(opts.hdmi_dynamic_range, &ranges, &range_names);
    if (ranges >= 0) edid.apply(device->decklink, ranges, range_names);

    int status = 0;
    {
        Capture capture(input, opts);
        if (capture.start()) {
            run_command_loop(capture);
        } else {
            status = 5;
        }
        capture.stop();
    }

    input->Release();
    release_all();
    emit(Json().str("event", "exit").integer("status", status));
    return status;
}
