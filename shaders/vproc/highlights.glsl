// vproc highlight roll-off. MIT licence, part of vproc.
//
// For a frame whose brightest part would land above the tone curve's peak, vproc rolls off only
// the part of the picture above a knee, so that part ends at the curve's peak instead of past it,
// and the tone mapping can show it whole instead of clipping it. Everything below the knee is left
// exactly as it is, so a bright spot is brought down without dimming the rest of the picture.
//
// The image is still PQ-encoded here (the MAIN hook runs before the tone mapping linearises it).
// A pixel's level is its brightest channel, as the tone mapping's own peak measurement takes it.
// Between the knee and the frame's peak, a level at t (0 at the knee, 1 at the peak) moves to
// hl_knee + (hl_top - hl_knee) * s t / (1 + (s - 1) t), where s = (hl_peak - hl_knee) / (hl_top -
// hl_knee): it leaves the knee at the slope it came in with, so there's no visible edge, and ends
// at hl_top. The pixel's light is scaled by the same amount in all three channels, in linear light,
// so its colour stays as it was. With hl_top at or above hl_peak nothing changes.

//!PARAM hl_knee
//!DESC Where the roll-off starts (PQ signal)
//!TYPE float
//!MINIMUM 0.0
//!MAXIMUM 1.0
1.0

//!PARAM hl_top
//!DESC Where the frame's peak should land (PQ signal)
//!TYPE float
//!MINIMUM 0.0
//!MAXIMUM 1.0
1.0

//!PARAM hl_peak
//!DESC The frame's own peak (PQ signal)
//!TYPE float
//!MINIMUM 0.0
//!MAXIMUM 1.0
1.0

//!HOOK MAIN
//!BIND HOOKED
//!DESC vproc highlight roll-off
const float M1 = 2610.0 / 16384.0;
const float M2 = 2523.0 / 4096.0 * 128.0;
const float C1 = 3424.0 / 4096.0;
const float C2 = 2413.0 / 4096.0 * 32.0;
const float C3 = 2392.0 / 4096.0 * 32.0;

float pq_to_linear(float e) {
    float p = pow(max(e, 0.0), 1.0 / M2);
    return pow(max(p - C1, 0.0) / (C2 - C3 * p), 1.0 / M1);
}

float linear_to_pq(float y) {
    float p = pow(max(y, 0.0), M1);
    return pow((C1 + C2 * p) / (1.0 + C3 * p), M2);
}

vec4 hook() {
    vec4 color = HOOKED_tex(HOOKED_pos);
    if (hl_top >= hl_peak || hl_top <= hl_knee)
        return color;
    float level = max(color.r, max(color.g, color.b));
    if (level <= hl_knee)
        return color;
    float s = (hl_peak - hl_knee) / (hl_top - hl_knee);
    float t = (level - hl_knee) / (hl_peak - hl_knee);
    float rolled = hl_knee + (hl_top - hl_knee) * s * t / (1.0 + (s - 1.0) * t);
    float scale = pq_to_linear(rolled) / max(pq_to_linear(level), 1e-9);
    color.r = linear_to_pq(pq_to_linear(color.r) * scale);
    color.g = linear_to_pq(pq_to_linear(color.g) * scale);
    color.b = linear_to_pq(pq_to_linear(color.b) * scale);
    return color;
}
