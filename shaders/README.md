# Shaders

GLSL shaders that picture settings can load into mpv. Those from other projects are copied here
unchanged, with their licenses, so the container works offline; `vproc/` holds vproc's own.

| Folder | Shader | Author | License | Source |
|---|---|---|---|---|
| `cfl/` | Chroma from Luma (CfL) prediction: `CfL_Prediction.glsl`, `CfL_Prediction_Lite.glsl` | João Chrisóstomo (Artoriuz) | MIT (`cfl/LICENSE`) | https://github.com/Artoriuz/glsl-chroma-from-luma-prediction at commit `066dff9` |
| `vproc/` | NLS (non-linear stretch): `nls.glsl`, loaded while NLS or widening is on | vproc | MIT (the project's own) | this repository |
| `vproc/` | Subtitle mover: `subs.glsl`, loaded while *Subtitles in the bars* is on *Move* | vproc | MIT (the project's own) | this repository |

To update a shader from another project, copy the new upstream files over the old ones and update the commit above.
