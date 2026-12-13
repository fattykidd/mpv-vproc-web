// vproc 8-point geometry. MIT licence, part of vproc.
//
// Moves the finished picture's four corners and the middles of its four edges by a few display
// pixels each (vproc's Geometry, in the Picture menu), and the picture between them follows. Across
// the picture, (u, v) runs from -1 to 1 each way, and a point's move spreads over it by the usual
// eight-point (serendipity) quadratic: along an edge a curve through its three points, inside a
// blend of the edges. A pixel moved to p came from q with q + move(q) = p; a few rounds of
// q = p - move(q) find q closely, as the moves are small beside the picture. What's moved in from
// beyond the picture's edge is black.

//!PARAM geo_tl_x
//!DESC Top left: display pixels across (right +)
//!TYPE float
//!MINIMUM -200.0
//!MAXIMUM 200.0
0.0

//!PARAM geo_tl_y
//!DESC Top left: display pixels down (down +)
//!TYPE float
//!MINIMUM -200.0
//!MAXIMUM 200.0
0.0

//!PARAM geo_t_x
//!DESC Top: display pixels across (right +)
//!TYPE float
//!MINIMUM -200.0
//!MAXIMUM 200.0
0.0

//!PARAM geo_t_y
//!DESC Top: display pixels down (down +)
//!TYPE float
//!MINIMUM -200.0
//!MAXIMUM 200.0
0.0

//!PARAM geo_tr_x
//!DESC Top right: display pixels across (right +)
//!TYPE float
//!MINIMUM -200.0
//!MAXIMUM 200.0
0.0

//!PARAM geo_tr_y
//!DESC Top right: display pixels down (down +)
//!TYPE float
//!MINIMUM -200.0
//!MAXIMUM 200.0
0.0

//!PARAM geo_r_x
//!DESC Right: display pixels across (right +)
//!TYPE float
//!MINIMUM -200.0
//!MAXIMUM 200.0
0.0

//!PARAM geo_r_y
//!DESC Right: display pixels down (down +)
//!TYPE float
//!MINIMUM -200.0
//!MAXIMUM 200.0
0.0

//!PARAM geo_br_x
//!DESC Bottom right: display pixels across (right +)
//!TYPE float
//!MINIMUM -200.0
//!MAXIMUM 200.0
0.0

//!PARAM geo_br_y
//!DESC Bottom right: display pixels down (down +)
//!TYPE float
//!MINIMUM -200.0
//!MAXIMUM 200.0
0.0

//!PARAM geo_b_x
//!DESC Bottom: display pixels across (right +)
//!TYPE float
//!MINIMUM -200.0
//!MAXIMUM 200.0
0.0

//!PARAM geo_b_y
//!DESC Bottom: display pixels down (down +)
//!TYPE float
//!MINIMUM -200.0
//!MAXIMUM 200.0
0.0

//!PARAM geo_bl_x
//!DESC Bottom left: display pixels across (right +)
//!TYPE float
//!MINIMUM -200.0
//!MAXIMUM 200.0
0.0

//!PARAM geo_bl_y
//!DESC Bottom left: display pixels down (down +)
//!TYPE float
//!MINIMUM -200.0
//!MAXIMUM 200.0
0.0

//!PARAM geo_l_x
//!DESC Left: display pixels across (right +)
//!TYPE float
//!MINIMUM -200.0
//!MAXIMUM 200.0
0.0

//!PARAM geo_l_y
//!DESC Left: display pixels down (down +)
//!TYPE float
//!MINIMUM -200.0
//!MAXIMUM 200.0
0.0

//!HOOK OUTPUT
//!BIND HOOKED
//!DESC vproc geometry

// The move at (u, v), in display pixels.
vec2 moved_by(vec2 uv) {
    float u = uv.x, v = uv.y;
    vec2 m = vec2(0.0);
    // Corners: (1 + u ui)(1 + v vi)(u ui + v vi - 1) / 4.
    m += vec2(geo_tl_x, geo_tl_y) * (1.0 - u) * (1.0 - v) * (-u - v - 1.0) / 4.0;
    m += vec2(geo_tr_x, geo_tr_y) * (1.0 + u) * (1.0 - v) * (u - v - 1.0) / 4.0;
    m += vec2(geo_br_x, geo_br_y) * (1.0 + u) * (1.0 + v) * (u + v - 1.0) / 4.0;
    m += vec2(geo_bl_x, geo_bl_y) * (1.0 - u) * (1.0 + v) * (-u + v - 1.0) / 4.0;
    // Edges' middles: (1 - u^2)(1 + v vi) / 2, and (1 + u ui)(1 - v^2) / 2.
    m += vec2(geo_t_x, geo_t_y) * (1.0 - u * u) * (1.0 - v) / 2.0;
    m += vec2(geo_b_x, geo_b_y) * (1.0 - u * u) * (1.0 + v) / 2.0;
    m += vec2(geo_l_x, geo_l_y) * (1.0 - u) * (1.0 - v * v) / 2.0;
    m += vec2(geo_r_x, geo_r_y) * (1.0 + u) * (1.0 - v * v) / 2.0;
    return m;
}

vec4 hook() {
    vec2 size = HOOKED_size;
    vec2 p = HOOKED_pos * size;
    vec2 q = p;
    for (int i = 0; i < 4; ++i)
        q = p - moved_by(q / size * 2.0 - 1.0);
    if (q.x < 0.0 || q.y < 0.0 || q.x > size.x || q.y > size.y)
        return vec4(0.0, 0.0, 0.0, 1.0);
    return HOOKED_tex(q / size);
}
