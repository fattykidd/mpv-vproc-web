// vproc subtitle mover. MIT licence, part of vproc.
//
// Moves subtitles out of the black bars and into the picture, so an enlarged picture can keep its
// full size and its subtitles still show. vproc gives a band of rows in the bottom bar (sub_b0 to
// sub_b1, shares of the frame's height from the top) and how far up to move it (sub_bd), and the
// same for a band in the top bar, moved down (sub_t0, sub_t1, sub_td). A distance of 0 leaves that
// band where it is.
//
// The band is copied over the picture only where it holds text: wherever anything lit is within a
// few pixels, so each letter brings its dark outline with it and stays readable on a bright picture.
// The bar's black is left out. Where the band was, the bar is made black, so the subtitle never
// shows twice. The frame is still in its own encoding here (before linearisation), so "lit" is a
// level above the bars' black in SDR and HDR alike.

//!PARAM sub_b0
//!DESC The bottom band's first row, as a share of the frame's height
//!TYPE float
//!MINIMUM 0.0
//!MAXIMUM 1.0
1.0

//!PARAM sub_b1
//!DESC The bottom band's last row
//!TYPE float
//!MINIMUM 0.0
//!MAXIMUM 1.0
1.0

//!PARAM sub_bd
//!DESC How far up the bottom band moves (0: it stays)
//!TYPE float
//!MINIMUM 0.0
//!MAXIMUM 1.0
0.0

//!PARAM sub_t0
//!DESC The top band's first row
//!TYPE float
//!MINIMUM 0.0
//!MAXIMUM 1.0
0.0

//!PARAM sub_t1
//!DESC The top band's last row
//!TYPE float
//!MINIMUM 0.0
//!MAXIMUM 1.0
0.0

//!PARAM sub_td
//!DESC How far down the top band moves (0: it stays)
//!TYPE float
//!MINIMUM 0.0
//!MAXIMUM 1.0
0.0

//!HOOK MAIN
//!BIND HOOKED
//!DESC vproc subtitle mover

const float LIT_FROM = 0.12;  // a level above the bars' black, in the frame's own encoding
const float LIT_FULL = 0.25;
const float REACH = 4.0;      // pixels around a lit one taken with it: the letters' outline

float level(vec2 pos) {
    return dot(HOOKED_tex(pos).rgb, vec3(0.2126, 0.7152, 0.0722));
}

// How much of the moved band shows at pos, read from where it came from (from).
float text_at(vec2 from) {
    float most = 0.0;
    for (float dy = -REACH; dy <= REACH; dy += 2.0)
        for (float dx = -REACH; dx <= REACH; dx += 2.0)
            most = max(most, level(from + vec2(dx, dy) * HOOKED_pt));
    return smoothstep(LIT_FROM, LIT_FULL, most);
}

vec4 moved(vec4 colour, vec2 pos, float b0, float b1, float shift) {
    vec2 from = pos + vec2(0.0, shift);
    if (from.y < b0 || from.y > b1)
        return colour;
    return mix(colour, HOOKED_tex(from), text_at(from));
}

vec4 hook() {
    vec2 pos = HOOKED_pos;
    vec4 colour = HOOKED_tex(pos);
    if (sub_bd > 0.0 && pos.y >= sub_b0 && pos.y <= sub_b1)
        colour = vec4(0.0, 0.0, 0.0, colour.a);  // where the band was: bar again
    if (sub_td > 0.0 && pos.y >= sub_t0 && pos.y <= sub_t1)
        colour = vec4(0.0, 0.0, 0.0, colour.a);
    if (sub_bd > 0.0)
        colour = moved(colour, pos, sub_b0, sub_b1, sub_bd);
    if (sub_td > 0.0)
        colour = moved(colour, pos, sub_t0, sub_t1, -sub_td);
    return colour;
}
