#!/usr/bin/env python3
"""
Patch drivers/gpu/drm/msm for end-to-end HDR (SMPTE ST.2084 PQ) + Hardware
White-Balance Aging Compensation + True Flicker-Free Hardware DC Dimming
on Samsung Galaxy S9+ (SDM845 DPU1 + DSI-1 S6E3HA8):

1. drivers/gpu/drm/msm/dsi/dsi_manager.c:
   Attach HDR_OUTPUT_METADATA and Colorspace (Default | BT2020_RGB) to DSI-1.
2. drivers/gpu/drm/msm/disp/dpu1/dpu_crtc.c:
   - Always allocate hardware DSPP blocks (DSPP_0..3) so GC/PCC are always live.
   - Detect HDR_OUTPUT_METADATA (EOTF == SMPTE_ST2084) on attached DSI connector.
   - Notify s6e3ha8_set_hdr_mode() to auto-boost panel into 700 nit HBM.
   - Compose exact 1024-entry 10-bit hardware DSPP GC LUT:
       * HDR PQ mode: PQ_EOTF(x) -> linear * wb_rgb -> (L/700)^(1/2.2)
       * SDR mode: linear * dc_scale * wb_rgb -> exact Gamma 2.2 preserved!
       * Seamlessly composes with any userspace CRTC GAMMA_LUT (e.g. DenialWM).
"""

import math
import sys
from pathlib import Path


def gen_lut_tables() -> str:
    # 1. Exact SMPTE ST.2084 PQ EOTF normalized to 700 cd/m^2, stored as 0..65535 (Q16)
    m1 = 2610.0 / 16384.0
    m2 = 2523.0 / 4096.0 * 128.0
    c1 = 3424.0 / 4096.0
    c2 = 2413.0 / 4096.0 * 32.0
    c3 = 2392.0 / 4096.0 * 32.0
    peak_nits = 700.0

    pq_lin = []
    for i in range(1024):
        v = i / 1023.0
        vp = v ** (1.0 / m2) if v > 0.0 else 0.0
        num = max(vp - c1, 0.0)
        den = c2 - c3 * vp
        nits = 10000.0 * ((num / den) ** (1.0 / m1)) if den > 0.0 else 10000.0
        rel = min(max(nits / peak_nits, 0.0), 1.0)
        pq_lin.append(int(round(rel * 65535.0)))

    # 2. Exact Linear (0..4095) -> Gamma 2.2 OETF (0..1023, 10-bit)
    lin_to_g22 = []
    for i in range(4096):
        v = i / 4095.0
        g = (v ** (1.0 / 2.2)) if v > 0.0 else 0.0
        lin_to_g22.append(int(round(min(max(g, 0.0), 1.0) * 1023.0)))

    # 3. Exact per-mille linear gain (0..1000) -> Gamma 2.2 multiplier (0..1024, Q10)
    #    In SDR Gamma 2.2 space: (gain * x^2.2)^(1/2.2) = gain^(1/2.2) * x !
    gain_g22_q10 = []
    for i in range(1001):
        g = (i / 1000.0) ** (1.0 / 2.2) if i > 0 else 0.0
        gain_g22_q10.append(int(round(g * 1024.0)))

    def fmt_arr(name: str, vals: list[int]) -> str:
        lines = []
        for idx in range(0, len(vals), 16):
            lines.append("\t" + ", ".join(str(x) for x in vals[idx:idx + 16]) + ",")
        return f"static const u16 {name}[{len(vals)}] = {{\n" + "\n".join(lines) + "\n};"

    return "\n\n".join([
        fmt_arr("dpu_s9p_pq_lin700_q16", pq_lin),
        fmt_arr("dpu_s9p_lin12_to_g22_10b", lin_to_g22),
        fmt_arr("dpu_s9p_gain_to_g22_q10", gain_g22_q10),
    ])


DSI_MGR_OLD = """\tret = drm_connector_attach_encoder(connector, encoder);
\tif (ret < 0)
\t\treturn ret;

\treturn 0;"""

DSI_MGR_NEW = """\tret = drm_connector_attach_encoder(connector, encoder);
\tif (ret < 0)
\t\treturn ret;

\t/* Expose HDR_OUTPUT_METADATA & Colorspace for internal HDR OLED PQ bridge */
\tdrm_connector_attach_hdr_output_metadata_property(connector);
\tif (!drm_mode_create_hdmi_colorspace_property(connector,
\t\t\tBIT(DRM_MODE_COLORIMETRY_DEFAULT) |
\t\t\tBIT(DRM_MODE_COLORIMETRY_BT2020_RGB)))
\t\tdrm_connector_attach_colorspace_property(connector);

\treturn 0;"""

DPU_CRTC_INC_OLD = '#include "dpu_core_perf.h"'
DPU_CRTC_INC_NEW = '''#include "dpu_core_perf.h"
#include <linux/hdmi.h>

extern void s6e3ha8_set_hdr_mode(bool hdr_on);
extern void s6e3ha8_get_dspp_params(u32 *wb_r, u32 *wb_g, u32 *wb_b,
\t\t\t\t    u32 *dc_scale, u32 *seq);
'''

DPU_CRTC_CP_OLD = """static void _dpu_crtc_setup_cp_blocks(struct drm_crtc *crtc)
{
\tstruct drm_crtc_state *state = crtc->state;
\tstruct dpu_crtc_state *cstate = to_dpu_crtc_state(crtc->state);
\tstruct dpu_crtc_mixer *mixer = cstate->mixers;
\tstruct dpu_hw_pcc_cfg cfg;
\tstruct dpu_hw_gc_lut *gc_lut;
\tstruct dpu_hw_ctl *ctl;
\tstruct dpu_hw_dspp *dspp;
\tint i;


\tif (!state->color_mgmt_changed && !drm_atomic_crtc_needs_modeset(state))
\t\treturn;

\tfor (i = 0; i < cstate->num_mixers; i++) {
\t\tctl = mixer[i].lm_ctl;
\t\tdspp = mixer[i].hw_dspp;

\t\tif (!dspp)
\t\t\tcontinue;

\t\tif (dspp->ops.setup_pcc) {
\t\t\tif (!state->ctm) {
\t\t\t\tdspp->ops.setup_pcc(dspp, NULL);
\t\t\t} else {
\t\t\t\t_dpu_crtc_get_pcc_coeff(state, &cfg);
\t\t\t\tdspp->ops.setup_pcc(dspp, &cfg);
\t\t\t}

\t\t\t/* stage config flush mask */
\t\t\tctl->ops.update_pending_flush_dspp(ctl,
\t\t\t\tmixer[i].hw_dspp->idx, DPU_DSPP_PCC);
\t\t}

\t\tif (dspp->ops.setup_gc) {
\t\t\tif (!state->gamma_lut) {
\t\t\t\tdspp->ops.setup_gc(dspp, NULL);
\t\t\t} else {
\t\t\t\tgc_lut = kzalloc_obj(*gc_lut);
\t\t\t\tif (!gc_lut)
\t\t\t\t\tcontinue;
\t\t\t\t_dpu_crtc_get_gc_lut(state, gc_lut);
\t\t\t\tdspp->ops.setup_gc(dspp, gc_lut);
\t\t\t\tkfree(gc_lut);
\t\t\t}

\t\t\t/* stage config flush mask */
\t\t\tctl->ops.update_pending_flush_dspp(ctl,
\t\t\t\tmixer[i].hw_dspp->idx, DPU_DSPP_GC);
\t\t}
\t}
}"""

DPU_CRTC_CP_NEW_PREFIX = gen_lut_tables() + r'''

static bool _dpu_crtc_check_dsi_hdr_pq(struct drm_crtc *crtc, bool *is_dsi)
{
	struct drm_connector *conn;
	struct drm_connector_list_iter iter;
	bool is_pq = false;

	*is_dsi = false;
	drm_connector_list_iter_begin(crtc->dev, &iter);
	drm_for_each_connector_iter(conn, &iter) {
		if (!conn->state || conn->state->crtc != crtc)
			continue;
		if (conn->connector_type != DRM_MODE_CONNECTOR_DSI)
			continue;
		*is_dsi = true;
		if (conn->state->hdr_output_metadata &&
		    conn->state->hdr_output_metadata->length >=
		    sizeof(struct hdr_output_metadata)) {
			const struct hdr_output_metadata *meta =
				conn->state->hdr_output_metadata->data;
			if (meta->metadata_type == HDMI_STATIC_METADATA_TYPE1 &&
			    meta->hdmi_metadata_type1.eotf == HDMI_EOTF_SMPTE_ST2084)
				is_pq = true;
		}
	}
	drm_connector_list_iter_end(&iter);

	return is_pq;
}

static void _dpu_crtc_build_s9p_gc_lut(struct drm_crtc_state *state,
				       struct dpu_hw_gc_lut *gc_lut,
				       bool hdr_pq,
				       u32 wb_r, u32 wb_g, u32 wb_b,
				       u32 dc_scale)
{
	const struct drm_color_lut *ulut = (state->gamma_lut &&
		drm_color_lut_size(state->gamma_lut) >= PGC_TBL_LEN * 2) ?
		(const struct drm_color_lut *)state->gamma_lut->data : NULL;
	u32 mult_r, mult_g, mult_b;
	int i;

	if (hdr_pq) {
		for (i = 0; i < PGC_TBL_LEN; i++) {
			int idx_e = i * 2;
			int idx_o = i * 2 + 1;
			u32 le = dpu_s9p_pq_lin700_q16[idx_e];
			u32 lo = dpu_s9p_pq_lin700_q16[idx_o];
			u32 ge_g = dpu_s9p_lin12_to_g22_10b[min_t(u32, (le * wb_g / 1000U) >> 4, 4095U)];
			u32 go_g = dpu_s9p_lin12_to_g22_10b[min_t(u32, (lo * wb_g / 1000U) >> 4, 4095U)];
			u32 ge_b = dpu_s9p_lin12_to_g22_10b[min_t(u32, (le * wb_b / 1000U) >> 4, 4095U)];
			u32 go_b = dpu_s9p_lin12_to_g22_10b[min_t(u32, (lo * wb_b / 1000U) >> 4, 4095U)];
			u32 ge_r = dpu_s9p_lin12_to_g22_10b[min_t(u32, (le * wb_r / 1000U) >> 4, 4095U)];
			u32 go_r = dpu_s9p_lin12_to_g22_10b[min_t(u32, (lo * wb_r / 1000U) >> 4, 4095U)];

			if (ulut) {
				ge_g = drm_color_lut_extract(ulut[ge_g].green, 10);
				go_g = drm_color_lut_extract(ulut[go_g].green, 10);
				ge_b = drm_color_lut_extract(ulut[ge_b].blue, 10);
				go_b = drm_color_lut_extract(ulut[go_b].blue, 10);
				ge_r = drm_color_lut_extract(ulut[ge_r].red, 10);
				go_r = drm_color_lut_extract(ulut[go_r].red, 10);
			}

			gc_lut->c0[i] = ge_g | (go_g << 16);
			gc_lut->c1[i] = ge_b | (go_b << 16);
			gc_lut->c2[i] = ge_r | (go_r << 16);
		}
		gc_lut->flags = 0;
		return;
	}

	/* SDR mode: exact linear gain in Gamma 2.2 domain -> zero gamma distortion! */
	mult_r = dpu_s9p_gain_to_g22_q10[clamp_t(u32, (wb_r * dc_scale) / 1000U, 0U, 1000U)];
	mult_g = dpu_s9p_gain_to_g22_q10[clamp_t(u32, (wb_g * dc_scale) / 1000U, 0U, 1000U)];
	mult_b = dpu_s9p_gain_to_g22_q10[clamp_t(u32, (wb_b * dc_scale) / 1000U, 0U, 1000U)];

	for (i = 0; i < PGC_TBL_LEN; i++) {
		u32 ve_g, vo_g, ve_b, vo_b, ve_r, vo_r;

		if (ulut) {
			ve_g = drm_color_lut_extract(ulut[i * 2].green, 10);
			vo_g = drm_color_lut_extract(ulut[i * 2 + 1].green, 10);
			ve_b = drm_color_lut_extract(ulut[i * 2].blue, 10);
			vo_b = drm_color_lut_extract(ulut[i * 2 + 1].blue, 10);
			ve_r = drm_color_lut_extract(ulut[i * 2].red, 10);
			vo_r = drm_color_lut_extract(ulut[i * 2 + 1].red, 10);
		} else {
			ve_g = ve_b = ve_r = i * 2;
			vo_g = vo_b = vo_r = i * 2 + 1;
		}

		ve_g = min_t(u32, (ve_g * mult_g + 512U) >> 10, 1023U);
		vo_g = min_t(u32, (vo_g * mult_g + 512U) >> 10, 1023U);
		ve_b = min_t(u32, (ve_b * mult_b + 512U) >> 10, 1023U);
		vo_b = min_t(u32, (vo_b * mult_b + 512U) >> 10, 1023U);
		ve_r = min_t(u32, (ve_r * mult_r + 512U) >> 10, 1023U);
		vo_r = min_t(u32, (vo_r * mult_r + 512U) >> 10, 1023U);

		gc_lut->c0[i] = ve_g | (vo_g << 16);
		gc_lut->c1[i] = ve_b | (vo_b << 16);
		gc_lut->c2[i] = ve_r | (vo_r << 16);
	}
	gc_lut->flags = 0;
}

static void _dpu_crtc_setup_cp_blocks(struct drm_crtc *crtc)
{
	struct drm_crtc_state *state = crtc->state;
	struct dpu_crtc_state *cstate = to_dpu_crtc_state(crtc->state);
	struct dpu_crtc_mixer *mixer = cstate->mixers;
	struct dpu_hw_pcc_cfg cfg;
	struct dpu_hw_gc_lut *gc_lut;
	struct dpu_hw_ctl *ctl;
	struct dpu_hw_dspp *dspp;
	static bool last_hdr_pq;
	static u32 last_dspp_seq;
	bool is_dsi = false, hdr_pq = false, need_gc, params_changed = false;
	u32 wb_r = 1000, wb_g = 1000, wb_b = 1000, dc_scale = 1000, seq = last_dspp_seq;
	int i;

	hdr_pq = _dpu_crtc_check_dsi_hdr_pq(crtc, &is_dsi);
	if (is_dsi) {
		s6e3ha8_get_dspp_params(&wb_r, &wb_g, &wb_b, &dc_scale, &seq);
		params_changed = (hdr_pq != last_hdr_pq) || (seq != last_dspp_seq);

		if (hdr_pq != last_hdr_pq) {
			last_hdr_pq = hdr_pq;
			s6e3ha8_set_hdr_mode(hdr_pq);
		}
	}

	if (!state->color_mgmt_changed && !drm_atomic_crtc_needs_modeset(state) &&
	    !params_changed)
		return;

	if (is_dsi)
		last_dspp_seq = seq;
	need_gc = hdr_pq || state->gamma_lut ||
		  (is_dsi && (wb_r != 1000 || wb_g != 1000 || wb_b != 1000 ||
			      dc_scale != 1000));

	for (i = 0; i < cstate->num_mixers; i++) {
		ctl = mixer[i].lm_ctl;
		dspp = mixer[i].hw_dspp;

		if (!dspp)
			continue;

		if (dspp->ops.setup_pcc) {
			if (!state->ctm) {
				dspp->ops.setup_pcc(dspp, NULL);
			} else {
				_dpu_crtc_get_pcc_coeff(state, &cfg);
				dspp->ops.setup_pcc(dspp, &cfg);
			}

			/* stage config flush mask */
			ctl->ops.update_pending_flush_dspp(ctl,
				mixer[i].hw_dspp->idx, DPU_DSPP_PCC);
		}

		if (dspp->ops.setup_gc) {
			if (!need_gc) {
				dspp->ops.setup_gc(dspp, NULL);
			} else {
				gc_lut = kzalloc_obj(*gc_lut);
				if (!gc_lut)
					continue;
				_dpu_crtc_build_s9p_gc_lut(state, gc_lut, hdr_pq,
							   wb_r, wb_g, wb_b,
							   dc_scale);
				dspp->ops.setup_gc(dspp, gc_lut);
				kfree(gc_lut);
			}

			/* stage config flush mask */
			ctl->ops.update_pending_flush_dspp(ctl,
				mixer[i].hw_dspp->idx, DPU_DSPP_GC);
		}
	}
}'''

DSPP_ALLOC_OLD = """\tif (crtc_state->ctm || crtc_state->gamma_lut)
\t\ttopology.num_dspp = topology.num_lm;"""

DSPP_ALLOC_NEW = """\t/* Always assign DSPP so HDR PQ, White-Balance & DC-dimming work glitch-free */
\ttopology.num_dspp = topology.num_lm;"""

DPU_ENC_INC_OLD = '#include "dpu_hw_merge3d.h"'
DPU_ENC_INC_NEW = '''#include "dpu_hw_merge3d.h"

extern u8 s6e3ha8_get_dither_mode(void);
'''

DPU_ENC_DITHER_OLD = """\tswitch (bpc) {
\tcase 6:
\t\tdither_cfg.c0_bitdepth = 6;
\t\tdither_cfg.c1_bitdepth = 6;
\t\tdither_cfg.c2_bitdepth = 6;
\t\tdither_cfg.c3_bitdepth = 6;
\t\tdither_cfg.temporal_en = 0;
\t\tbreak;
\tdefault:
\t\thw_pp->ops.setup_dither(hw_pp, NULL);
\t\treturn;
\t}"""

DPU_ENC_DITHER_NEW = """\tswitch (bpc) {
\tcase 6:
\t\tdither_cfg.c0_bitdepth = 6;
\t\tdither_cfg.c1_bitdepth = 6;
\t\tdither_cfg.c2_bitdepth = 6;
\t\tdither_cfg.c3_bitdepth = 6;
\t\tdither_cfg.temporal_en = 0;
\t\tbreak;
\tcase 8:
\tcase 10: {
\t\t/*
\t\t * Enable SDM845 PINGPONG 10-bit -> 8-bit hardware dithering
\t\t * downstream of 10-bit DSPP GC (HDR PQ / White-Balance / DC-dimming):
\t\t *   mode 0: off (8-bit truncated)
\t\t *   mode 1: 4x4 ordered Bayer spatial dither (OLED 60Hz CMD optimal)
\t\t *   mode 2: 4x4 spatial + temporal FRC
\t\t */
\t\tu8 dmode = s6e3ha8_get_dither_mode();

\t\tif (dmode == 0) {
\t\t\thw_pp->ops.setup_dither(hw_pp, NULL);
\t\t\treturn;
\t\t}
\t\tdither_cfg.c0_bitdepth = 8;
\t\tdither_cfg.c1_bitdepth = 8;
\t\tdither_cfg.c2_bitdepth = 8;
\t\tdither_cfg.c3_bitdepth = 8;
\t\tdither_cfg.temporal_en = (dmode >= 2) ? 1 : 0;
\t\tbreak;
\t}
\tdefault:
\t\thw_pp->ops.setup_dither(hw_pp, NULL);
\t\treturn;
\t}"""

DPU_ENC_KICKOFF_OLD = """\tdpu_encoder_resource_control(drm_enc, DPU_ENC_RC_EVENT_KICKOFF);

\t/* if any phys needs reset, reset all phys, in-order */"""

DPU_ENC_KICKOFF_NEW = """\tdpu_encoder_resource_control(drm_enc, DPU_ENC_RC_EVENT_KICKOFF);

\t/* Live-sync PP_DITHER mode when /sys/class/lcd/panel/dither_mode changes */
\tif (dpu_enc->disp_info.intf_type == INTF_DSI && dpu_enc->connector) {
\t\tstatic u8 last_dither_mode = 0xff;
\t\tu8 cur_mode = s6e3ha8_get_dither_mode();

\t\tif (cur_mode != last_dither_mode) {
\t\t\tunsigned bpc = dpu_enc->connector->display_info.bpc;

\t\t\tlast_dither_mode = cur_mode;
\t\t\tfor (i = 0; i < MAX_CHANNELS_PER_ENC; i++) {
\t\t\t\tif (dpu_enc->hw_pp[i])
\t\t\t\t\t_dpu_encoder_setup_dither(dpu_enc->hw_pp[i], bpc);
\t\t\t}
\t\t}
\t}

\t/* if any phys needs reset, reset all phys, in-order */"""


def main():
    if len(sys.argv) != 2:
        print(f"Usage: {sys.argv[0]} <kernel-src-dir>", file=sys.stderr)
        sys.exit(1)
    src = Path(sys.argv[1])

    dsi_mgr = src / "drivers/gpu/drm/msm/dsi/dsi_manager.c"
    t = dsi_mgr.read_text(encoding="utf-8")
    if "drm_connector_attach_hdr_output_metadata_property" not in t:
        assert DSI_MGR_OLD in t, "DSI_MGR_OLD anchor not found"
        t = t.replace(DSI_MGR_OLD, DSI_MGR_NEW, 1)
        dsi_mgr.write_text(t, encoding="utf-8")
        print(f"Patched {dsi_mgr}")

    dpu_crtc = src / "drivers/gpu/drm/msm/disp/dpu1/dpu_crtc.c"
    c = dpu_crtc.read_text(encoding="utf-8")
    if "dpu_s9p_pq_lin700_q16" not in c:
        assert DPU_CRTC_INC_OLD in c, "DPU_CRTC_INC_OLD anchor not found"
        assert DPU_CRTC_CP_OLD in c, "DPU_CRTC_CP_OLD anchor not found"
        assert DSPP_ALLOC_OLD in c, "DSPP_ALLOC_OLD anchor not found"
        c = c.replace(DPU_CRTC_INC_OLD, DPU_CRTC_INC_NEW, 1)
        c = c.replace(DPU_CRTC_CP_OLD, DPU_CRTC_CP_NEW_PREFIX, 1)
        c = c.replace(DSPP_ALLOC_OLD, DSPP_ALLOC_NEW, 1)
        dpu_crtc.write_text(c, encoding="utf-8")
        print(f"Patched {dpu_crtc}")

    dpu_enc = src / "drivers/gpu/drm/msm/disp/dpu1/dpu_encoder.c"
    e = dpu_enc.read_text(encoding="utf-8")
    if "s6e3ha8_get_dither_mode" not in e:
        assert DPU_ENC_INC_OLD in e, "DPU_ENC_INC_OLD anchor not found"
        assert DPU_ENC_DITHER_OLD in e, "DPU_ENC_DITHER_OLD anchor not found"
        assert DPU_ENC_KICKOFF_OLD in e, "DPU_ENC_KICKOFF_OLD anchor not found"
        e = e.replace(DPU_ENC_INC_OLD, DPU_ENC_INC_NEW, 1)
        e = e.replace(DPU_ENC_DITHER_OLD, DPU_ENC_DITHER_NEW, 1)
        e = e.replace(DPU_ENC_KICKOFF_OLD, DPU_ENC_KICKOFF_NEW, 1)
        dpu_enc.write_text(e, encoding="utf-8")
        print(f"Patched {dpu_enc} with 10->8bit hardware PP_DITHER")


if __name__ == "__main__":
    main()
