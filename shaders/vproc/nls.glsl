// vproc NLS (non-linear stretch). MIT licence, part of vproc.
//
// Fits more of an enlarged picture's width on screen by squeezing in only its sides. vproc
// scales the frame so that a span of it, nls_v * squeeze either side of nls_cx, fills the
// screen's width; this shader fills that span so the middle shows the picture at its own
// scale and the outer parts are squeezed in, steadily more towards the edges.
//
// Across the span, x runs from 0 in the middle to 1 at the screen's edge. A texel at x shows
// the picture at nls_v * f(x) from the middle: f(x) = x while x < nls_a, untouched, and after
// that a - ln(1 - k (x - a)) / k, as the scale falls by nls_k per unit of x. At the edge
// f(1) is the squeeze, so the span's ends show the picture's own ends of it: nothing jumps.
// nls_k = 0 changes nothing; below 0 the scale rises instead, widening a 4:3 picture. Rows are never touched, so the picture keeps its true shape
// top to bottom, and the bars and subtitles in them are left as they are.

//!PARAM nls_cx
//!DESC The picture's middle column, as a share of the frame's width from the left
//!TYPE float
//!MINIMUM 0.0
//!MAXIMUM 1.0
0.5

//!PARAM nls_v
//!DESC Half the width that would fill the screen without NLS, as a share of the frame's width
//!TYPE float
//!MINIMUM 0.01
//!MAXIMUM 0.5
0.5

//!PARAM nls_a
//!DESC The share of each half of the screen, from the middle, shown untouched
//!TYPE float
//!MINIMUM 0.0
//!MAXIMUM 1.0
1.0

//!PARAM nls_k
//!DESC How fast the scale falls after that, per unit of x (0: none; below 0 it rises, widening)
//!TYPE float
//!MINIMUM -50.0
//!MAXIMUM 50.0
0.0

//!HOOK MAIN
//!BIND HOOKED
//!DESC vproc NLS
vec4 hook() {
    vec2 pos = HOOKED_pos;
    if (abs(nls_k) > 1e-6) {
        float shown = nls_a - log(1.0 - nls_k * (1.0 - nls_a)) / nls_k;
        float span = nls_v * shown;
        float d = pos.x - nls_cx;
        float x = abs(d) / span;
        if (x < 1.0) {
            float f = x < nls_a ? x : nls_a - log(1.0 - nls_k * (x - nls_a)) / nls_k;
            pos.x = nls_cx + sign(d) * nls_v * f;
        }
    }
    return HOOKED_tex(pos);
}
