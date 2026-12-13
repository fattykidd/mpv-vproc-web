// vproc NLS (non-linear stretch). MIT licence, part of vproc.
//
// vproc stretches an enlarged picture evenly by mpv's video-scale. This shader bends the
// picture first, inside its own rows (and columns), so that once stretched the middle keeps
// its true shape and the stretch is taken up towards the edges, where it shows least.
//
// Across the picture, t runs from -1 at one edge to 1 at the other. Each texel at t shows
// the source at  t * (c + (1 - c) * t^2): the edges stay where they are, and the middle is
// drawn 1/c as large, which undoes c of the even stretch there. c = 1 changes nothing; c
// above 1.5 would fold the picture, so vproc keeps it at or below that.
//
// The bars around the picture are left as they are, subtitles in them included.

//!PARAM nls_cy
//!DESC The picture's middle row, as a share of the frame's height from the top
//!TYPE float
//!MINIMUM 0.0
//!MAXIMUM 1.0
0.5

//!PARAM nls_hy
//!DESC Half the picture's height, as a share of the frame's height
//!TYPE float
//!MINIMUM 0.0
//!MAXIMUM 0.5
0.5

//!PARAM nls_y
//!DESC How much of the stretch upwards and downwards the middle gives back (1: none)
//!TYPE float
//!MINIMUM 1.0
//!MAXIMUM 1.5
1.0

//!PARAM nls_cx
//!DESC The picture's middle column, as a share of the frame's width from the left
//!TYPE float
//!MINIMUM 0.0
//!MAXIMUM 1.0
0.5

//!PARAM nls_hx
//!DESC Half the picture's width, as a share of the frame's width
//!TYPE float
//!MINIMUM 0.0
//!MAXIMUM 0.5
0.5

//!PARAM nls_x
//!DESC How much of the stretch sideways the middle gives back (1: none)
//!TYPE float
//!MINIMUM 1.0
//!MAXIMUM 1.5
1.0

//!HOOK MAIN
//!BIND HOOKED
//!DESC vproc NLS
vec4 hook() {
    vec2 pos = HOOKED_pos;
    float ty = (pos.y - nls_cy) / max(nls_hy, 1e-4);
    if (nls_y > 1.0 && abs(ty) < 1.0)
        pos.y = nls_cy + nls_hy * ty * (nls_y + (1.0 - nls_y) * ty * ty);
    float tx = (pos.x - nls_cx) / max(nls_hx, 1e-4);
    if (nls_x > 1.0 && abs(tx) < 1.0)
        pos.x = nls_cx + nls_hx * tx * (nls_x + (1.0 - nls_x) * tx * tx);
    return HOOKED_tex(pos);
}
