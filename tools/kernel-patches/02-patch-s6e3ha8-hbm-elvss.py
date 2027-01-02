#!/usr/bin/env python3
"""
Clean stateful drivers/gpu/drm/panel/panel-samsung-s6e3ha8.c upgrade for
Samsung Galaxy S9+ (SM-G9650 / S6E3HA8_AMB622NP01):
  - Pure factory-neutral SDR 0xCA (zero voltage-ladder distortion)
  - Dynamic 14-step ELVSS (0xB5) + VINT (0xF4) + AOR (0xB1) across SDR 0..572
  - True 12-step HBM (573..584 -> 443..700+ nit) via factory 0xB3 MTP + 8% ACL
  - 256-byte Virtual CTA-861 HDR + DCI-P3 EDID attached to DSI-1 connector
    (unlocks denialctl color icc AND denialctl color hdr!)
  - Hardware white-balance aging correction (/sys/class/lcd/panel/white_balance)
    applied cleanly in DPU1 10-bit DSPP GC LUT (zero hue twist, zero 0xCA hack)
  - True flicker-free hardware DC dimming (/sys/class/lcd/panel/dc_dimming):
    locks panel AOR at 0x000c (99.6% duty cycle) and scales linear luminance in
    DPU1 10-bit DSPP GC LUT (preserves exact Gamma 2.2 & white balance!)
  - Auto-HBM callback for DPU1 HDR (ST.2084 PQ) mode
  - Preserves all /dev/poc, poc_onoff, poc_mca, alpm_mode, acl_mode, hbm_mtp
"""

import struct
import sys
from pathlib import Path


def build_s9p_hdr_edid() -> bytes:
    """Construct a spec-compliant 256-byte EDID 1.4 + CTA-861 HDR+DCI-P3 block
    using Samsung Galaxy S9+ S6E3HA8_AMB622NP01 factory primaries & 1440x2960@60."""
    blk0 = bytearray(128)
    # Header
    blk0[0:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
    # Manufacturer ID "SAM" (S=19, A=1, M=13) -> big-endian 16-bit
    mfg = ((19 & 0x1f) << 10) | ((1 & 0x1f) << 5) | (13 & 0x1f)
    struct.pack_into(">H", blk0, 8, mfg)
    struct.pack_into("<H", blk0, 10, 0x3a80)  # Product code S6E3HA8
    struct.pack_into("<I", blk0, 12, 0x00000965)  # Serial SM-G9650
    blk0[16] = 10  # Week 10
    blk0[17] = 28  # Year 1990 + 28 = 2018
    blk0[18] = 1   # EDID 1.4
    blk0[19] = 4
    # Basic Display Parameters: Digital, 10-bit color depth (0x30 -> 10bpc), DisplayPort/DSI
    blk0[20] = 0xB5  # Digital (0x80) | 10bpc (0x30) | DP-like (0x05)
    blk0[21] = 6     # ~64mm -> 6 cm
    blk0[22] = 13    # ~132mm -> 13 cm
    blk0[23] = 120   # Gamma 2.20 ((2.20*100)-100 = 120)
    blk0[24] = 0x06  # RGB 4:4:4 + Preferred timing in DTD1 + continuous freq

    # Exact Samsung S9+ S6E3HA8_AMB622NP01 DCI-P3 + D65 chromaticity (10-bit: round(v*1024))
    rx, ry = 696, 328   # (0.680, 0.320)
    gx, gy = 271, 707   # (0.265, 0.690)
    bx, by = 154, 61    # (0.150, 0.060)
    wx, wy = 320, 337   # (0.3127, 0.3290)
    blk0[25] = ((rx & 3) << 6) | ((ry & 3) << 4) | ((gx & 3) << 2) | (gy & 3)
    blk0[26] = ((bx & 3) << 6) | ((by & 3) << 4) | ((wx & 3) << 2) | (wy & 3)
    blk0[27] = rx >> 2
    blk0[28] = ry >> 2
    blk0[29] = gx >> 2
    blk0[30] = gy >> 2
    blk0[31] = bx >> 2
    blk0[32] = by >> 2
    blk0[33] = wx >> 2
    blk0[34] = wy >> 2

    # Standard timings unused (0x01 0x01)
    for i in range(38, 54, 2):
        blk0[i] = 0x01
        blk0[i + 1] = 0x01

    # DTD 1 (bytes 54..71): 1440x2960 @ 60 Hz (pixel clock 338.91 MHz -> 33891 * 10kHz)
    pclk = 33891
    hactive, hblank = 1440, 280
    vactive, vblank = 2960, 324
    hsync_off, hsync_w = 116, 44
    vsync_off, vsync_w = 120, 80  # clamp vsync_off to 6-bit max 63 in DTD if needed, panel mode overrides
    vsync_off_dtd, vsync_w_dtd = 60, 15
    h_mm, v_mm = 64, 132
    struct.pack_into("<H", blk0, 54, pclk)
    blk0[56] = hactive & 0xff
    blk0[57] = hblank & 0xff
    blk0[58] = ((hactive >> 8) << 4) | ((hblank >> 8) & 0x0f)
    blk0[59] = vactive & 0xff
    blk0[60] = vblank & 0xff
    blk0[61] = ((vactive >> 8) << 4) | ((vblank >> 8) & 0x0f)
    blk0[62] = hsync_off & 0xff
    blk0[63] = hsync_w & 0xff
    blk0[64] = ((vsync_off_dtd & 0x0f) << 4) | (vsync_w_dtd & 0x0f)
    blk0[65] = (((hsync_off >> 8) & 3) << 6) | (((hsync_w >> 8) & 3) << 4) | \
               (((vsync_off_dtd >> 4) & 3) << 2) | ((vsync_w_dtd >> 4) & 3)
    blk0[66] = h_mm & 0xff
    blk0[67] = v_mm & 0xff
    blk0[68] = ((h_mm >> 8) << 4) | ((v_mm >> 8) & 0x0f)
    blk0[69] = 0
    blk0[70] = 0
    blk0[71] = 0x18  # Digital separate sync

    # Descriptor 2 (bytes 72..89): Monitor Name "S9+ S6E3HA8"
    blk0[72:77] = b"\x00\x00\x00\xfc\x00"
    blk0[77:90] = b"S9+ S6E3HA8\n "

    # Descriptor 3 (bytes 90..107): Dummy descriptor
    blk0[90:95] = b"\x00\x00\x00\x10\x00"
    # Descriptor 4 (bytes 108..125): Dummy descriptor
    blk0[108:113] = b"\x00\x00\x00\x10\x00"

    blk0[126] = 1  # 1 CTA-861 extension block
    blk0[127] = (256 - (sum(blk0[:127]) % 256)) % 256

    # Block 1: CTA-861 Extension v3 with Colorimetry (BT2020_RGB + DCI-P3) + HDR Static Metadata (PQ 700 nit)
    blk1 = bytearray(128)
    blk1[0] = 0x02  # CTA-861 tag
    blk1[1] = 0x03  # Revision 3
    blk1[3] = 0x00  # Underscan/basic audio flags

    pos = 4
    # Colorimetry Data Block (Extended tag 0x05): tag=7, len=3
    # Byte 2: BT2020_RGB (bit 7 = 0x80) | BT2020_YCC (bit 6 = 0x40)
    # Byte 3: DCI-P3 (bit 7 = 0x80)
    cdb = bytes([0xE3, 0x05, 0xC0, 0x80])
    blk1[pos:pos + len(cdb)] = cdb
    pos += len(cdb)

    # HDR Static Metadata Data Block (Extended tag 0x06): tag=7, len=6
    # EOTF = 0x05 (SDR Gamma + SMPTE ST 2084 PQ)
    # Static Metadata Type 1 = 0x01
    # Max Lum = 122 -> 50 * 2^(122/32) = 702.4 cd/m^2 (~700 nit HBM)
    # Max FALL = 64 -> 50 * 2^(64/32) = 200.0 cd/m^2
    # Min Lum = 1   -> ~0.0001 cd/m^2 (OLED true black)
    hdr_db = bytes([0xE6, 0x06, 0x05, 0x01, 122, 64, 1])
    blk1[pos:pos + len(hdr_db)] = hdr_db
    pos += len(hdr_db)

    blk1[2] = pos  # DTD start offset
    blk1[127] = (256 - (sum(blk1[:127]) % 256)) % 256

    assert sum(blk0) % 256 == 0
    assert sum(blk1) % 256 == 0
    return bytes(blk0) + bytes(blk1)


EDID_BYTES = build_s9p_hdr_edid()
EDID_C_ARRAY = ",\n".join(
    "\t" + ", ".join(f"0x{b:02x}" for b in EDID_BYTES[i:i + 16])
    for i in range(0, len(EDID_BYTES), 16)
)

INCLUDE_OLD = "#include <drm/drm_panel.h>"
INCLUDE_NEW = """#include <drm/drm_edid.h>
#include <drm/drm_panel.h>
#include <linux/workqueue.h>

/* Shared hooks consumed by drivers/gpu/drm/msm/disp/dpu1/{dpu_crtc,dpu_encoder}.c */
void s6e3ha8_set_hdr_mode(bool hdr_on);
void s6e3ha8_get_dspp_params(u32 *wb_r, u32 *wb_g, u32 *wb_b,
\t\t\t     u32 *dc_scale, u32 *seq);
u8 s6e3ha8_get_dither_mode(void);"""

STRUCT_OLD = """\tbool poc_enabled;
\tbool poc_erased;
\tu8 *poc_buf;
};"""

STRUCT_NEW = """\tbool poc_enabled;
\tbool poc_erased;
\tu8 *poc_buf;
\t/* Stateful HBM / ELVSS / ACL / ALPM / HDR / WB / DC-dimming */
\tbool acl_enabled;
\tbool dc_dimming;
\tbool hdr_active;
\tbool hdr_target;
\tstruct work_struct hdr_work;
\tunsigned int saved_sdr_bl;
\tu8 hbm_level;
\tu8 alpm_mode;
\tbool aod_keep_on;
\tbool in_aod;
\tbool resumed_from_aod;
\tu8 aod_alpm_level;
\tbool hbm_mtp_valid;
\tu8 hbm_mtp[34];
\tbool elvss_otp_valid;
\tu8 elvss_otp;
\tu32 wb_r;
\tu32 wb_g;
\tu32 wb_b;
\tu32 dc_scale;
\tu32 dspp_seq;
\tu8 dither_mode;
};"""

BRIGHTNESS_OLD = """static int s6e3ha8_send_brightness(struct s6e3ha8 *priv, unsigned int level)
{
\tstruct mipi_dsi_multi_context ctx = { .dsi = priv->dsi };
\tu8 b1[3] = { 0xb1 };
\tu16 aor;

\tif (level >= S6E3HA8_BL_LEVELS)
\t\tlevel = S6E3HA8_BL_LEVELS - 1;
\taor = s6e3ha8_aor_table[level];
\tb1[1] = aor >> 8;
\tb1[2] = aor & 0xff;

\ts6e3ha8_test_key_on_lvl2(&ctx);
\tmipi_dsi_dcs_write_buffer_multi(&ctx, b1, sizeof(b1));
\tmipi_dsi_dcs_write_seq_multi(&ctx, 0xf7, 0x03);\t/* latch on the next frame */
\ts6e3ha8_test_key_off_lvl2(&ctx);

\treturn ctx.accum_err;
}"""

BRIGHTNESS_NEW = f"""#define S6E3HA8_HBM_STEPS\t\t12
#define S6E3HA8_MAX_BL\t\t\t(S6E3HA8_BL_LEVELS - 1 + S6E3HA8_HBM_STEPS)

static struct s6e3ha8 *g_s6e3ha8_priv;

/* Static 256-byte Virtual CTA-861 HDR + DCI-P3 EDID for SM-G9650 S6E3HA8 */
static const u8 s6e3ha8_virtual_edid[256] = {{
{EDID_C_ARRAY}
}};

/* Samsung S6E3HA8_AMB622NP01 14-step SDR ELVSS byte[3] (dim -> 420 nit) */
static const u8 s6e3ha8_sdr_elvss[14] = {{
\t0x23, 0x22, 0x21, 0x20, 0x1f, 0x1e, 0x1d,
\t0x1c, 0x1b, 0x1a, 0x19, 0x18, 0x17, 0x16,
}};

/* Samsung S6E3HA8_AMB622NP01 12-step HBM ELVSS byte[3] (443 -> 700 nit) */
static const u8 s6e3ha8_hbm_elvss[S6E3HA8_HBM_STEPS] = {{
\t0x24, 0x22, 0x21, 0x20, 0x1e, 0x1d,
\t0x1c, 0x1b, 0x1a, 0x19, 0x17, 0x16,
}};

/* Factory-neutral Gamma 2.2 register table (never distorted in SDR) */
static const u8 s6e3ha8_sdr_gamma[35] = {{
\t0xca,
\t0x07, 0x00, 0x00, 0x00,
\t0x80, 0x80, 0x80, 0x80, 0x80, 0x80,
\t0x80, 0x80, 0x80, 0x80, 0x80, 0x80,
\t0x80, 0x80, 0x80, 0x80, 0x80, 0x80,
\t0x80, 0x80, 0x80, 0x80, 0x80, 0x80,
\t0x80, 0x80, 0x80, 0x00, 0x00, 0x00,
}};

static int s6e3ha8_read_hbm_mtp_locked(struct s6e3ha8 *priv)
{{
\tstruct mipi_dsi_device *dsi = priv->dsi;
\tu8 key_on[3] = {{ 0xf0, 0x5a, 0x5a }};
\tu8 key_off[3] = {{ 0xf0, 0xa5, 0xa5 }};
\tu8 gpara_b3[2] = {{ 0xb0, 0x02 }};
\tu8 gpara_b5[2] = {{ 0xb0, 0x16 }};
\tint ret;

\tif (priv->hbm_mtp_valid)
\t\treturn 0;
\tif (!priv->on)
\t\treturn -EAGAIN;

\tmipi_dsi_dcs_write_buffer(dsi, key_on, sizeof(key_on));
\tmipi_dsi_dcs_write_buffer(dsi, gpara_b3, sizeof(gpara_b3));
\tret = mipi_dsi_dcs_read(dsi, 0xb3, priv->hbm_mtp, sizeof(priv->hbm_mtp));
\tif (ret >= (int)sizeof(priv->hbm_mtp)) {{
\t\tpriv->hbm_mtp_valid = true;
\t\tret = 0;
\t}} else {{
\t\tret = ret < 0 ? ret : -EIO;
\t}}

\tif (!priv->elvss_otp_valid) {{
\t\tu8 otp = 0;

\t\tmipi_dsi_dcs_write_buffer(dsi, gpara_b5, sizeof(gpara_b5));
\t\tif (mipi_dsi_dcs_read(dsi, 0xb5, &otp, 1) == 1) {{
\t\t\tpriv->elvss_otp = otp;
\t\t\tpriv->elvss_otp_valid = true;
\t\t}}
\t}}

\tmipi_dsi_dcs_write_buffer(dsi, key_off, sizeof(key_off));
\treturn ret;
}}

static int s6e3ha8_apply_acl_locked(struct s6e3ha8 *priv, bool in_hbm)
{{
\tstruct mipi_dsi_multi_context ctx = {{ .dsi = priv->dsi }};
\tu8 b4[17] = {{
\t\t0xb4, 0x00, 0x55, 0x40, 0xff, 0x26, 0x00, 0x63,
\t\t0x55, 0x55, 0x55, 0x3f, 0xb7, 0x12, 0x00, 0x00, 0x20,
\t}};
\tu8 acl_val;

\tif (in_hbm) {{
\t\tb4[3] = 0x80;
\t\tb4[4] = 0x65;
\t\tb4[6] = priv->acl_enabled ? 0x26 : 0x00;
\t\tacl_val = priv->acl_enabled ? 0x02 : 0x00;
\t}} else {{
\t\tb4[2] = priv->acl_enabled ? 0x55 : 0x44;
\t\tacl_val = priv->acl_enabled ? 0x02 : 0x00;
\t}}

\t{{
\t\tu8 acl_cmd[2] = {{ 0x55, acl_val }};

\t\ts6e3ha8_test_key_on_lvl2(&ctx);
\t\tmipi_dsi_dcs_write_buffer_multi(&ctx, b4, sizeof(b4));
\t\tmipi_dsi_dcs_write_buffer_multi(&ctx, acl_cmd, sizeof(acl_cmd));
\t\ts6e3ha8_test_key_off_lvl2(&ctx);
\t}}

\treturn ctx.accum_err;
}}

static int s6e3ha8_send_brightness(struct s6e3ha8 *priv, unsigned int level)
{{
\tstruct mipi_dsi_multi_context ctx = {{ .dsi = priv->dsi }};
\tu8 b1[3] = {{ 0xb1 }};
\tu8 b5[24] = {{
\t\t0xb5, 0x19, 0xdc, 0x16, 0x01, 0x34, 0x67, 0x9a,
\t\t0xcd, 0x01, 0x22, 0x33, 0x44, 0x00, 0x00, 0x05,
\t\t0x55, 0xcc, 0x0c, 0x01, 0x11, 0x11, 0x10, 0x00,
\t}};
\tu8 vint = 0x28;

\tif (level > S6E3HA8_MAX_BL)
\t\tlevel = S6E3HA8_MAX_BL;

\tif (level >= S6E3HA8_BL_LEVELS) {{
\t\t/* HBM region: 12 steps (443 -> 700 nit) */
\t\tunsigned int step = level - S6E3HA8_BL_LEVELS;
\t\tu8 hbm_ca[35];
\t\tint i;

\t\tif (step >= S6E3HA8_HBM_STEPS)
\t\t\tstep = S6E3HA8_HBM_STEPS - 1;

\t\tmutex_lock(&priv->poc_lock);
\t\ts6e3ha8_read_hbm_mtp_locked(priv);
\t\tmutex_unlock(&priv->poc_lock);

\t\tpriv->hbm_level = step + 1;
\t\tif (priv->dc_scale != 1000) {{
\t\t\tpriv->dc_scale = 1000;
\t\t\tpriv->dspp_seq++;
\t\t}}

\t\thbm_ca[0] = 0xca;
\t\tif (priv->hbm_mtp_valid) {{
\t\t\tint num = (int)(step + 1);
\t\t\tint den = S6E3HA8_HBM_STEPS;
\t\t\tint sdr_v255[3], hbm_v255[3], cur_v255[3];

\t\t\t/*
\t\t\t * Match Samsung smart_dimming hbm_interpolation_init():
\t\t\t *  - bytes[0..3]: V255 9-bit R/G/B (MSB bits 2,1,0 in byte[0])
\t\t\t *  - bytes[4..30]: V203..V1 8-bit unsigned values
\t\t\t *  - bytes[31..33]: packed 4-bit nibbles (V0_R|V0_G, V0_B|VT_R, VT_G|VT_B)
\t\t\t *    Interpolate each 4-bit nibble independently so high-nibble division
\t\t\t *    never bleeds into VT_R (which caused the 99% brightness red flash!).
\t\t\t */
\t\t\tsdr_v255[0] = s6e3ha8_sdr_gamma[2] | ((s6e3ha8_sdr_gamma[1] & BIT(2)) ? 256 : 0);
\t\t\tsdr_v255[1] = s6e3ha8_sdr_gamma[3] | ((s6e3ha8_sdr_gamma[1] & BIT(1)) ? 256 : 0);
\t\t\tsdr_v255[2] = s6e3ha8_sdr_gamma[4] | ((s6e3ha8_sdr_gamma[1] & BIT(0)) ? 256 : 0);

\t\t\thbm_v255[0] = priv->hbm_mtp[1] | ((priv->hbm_mtp[0] & BIT(2)) ? 256 : 0);
\t\t\thbm_v255[1] = priv->hbm_mtp[2] | ((priv->hbm_mtp[0] & BIT(1)) ? 256 : 0);
\t\t\thbm_v255[2] = priv->hbm_mtp[3] | ((priv->hbm_mtp[0] & BIT(0)) ? 256 : 0);

\t\t\tfor (i = 0; i < 3; i++)
\t\t\t\tcur_v255[i] = sdr_v255[i] + ((hbm_v255[i] - sdr_v255[i]) * num) / den;

\t\t\thbm_ca[1] = ((cur_v255[0] & 0x100) ? BIT(2) : 0) |
\t\t\t\t    ((cur_v255[1] & 0x100) ? BIT(1) : 0) |
\t\t\t\t    ((cur_v255[2] & 0x100) ? BIT(0) : 0);
\t\t\thbm_ca[2] = cur_v255[0] & 0xff;
\t\t\thbm_ca[3] = cur_v255[1] & 0xff;
\t\t\thbm_ca[4] = cur_v255[2] & 0xff;

\t\t\tfor (i = 4; i < 31; i++) {{
\t\t\t\tint sdr_v = s6e3ha8_sdr_gamma[i + 1];
\t\t\t\tint hbm_v = priv->hbm_mtp[i];

\t\t\t\thbm_ca[i + 1] = sdr_v + ((hbm_v - sdr_v) * num) / den;
\t\t\t}}

\t\t\tfor (i = 31; i < 34; i++) {{
\t\t\t\tint s_hi = (s6e3ha8_sdr_gamma[i + 1] >> 4) & 0x0f;
\t\t\t\tint s_lo = s6e3ha8_sdr_gamma[i + 1] & 0x0f;
\t\t\t\tint h_hi = (priv->hbm_mtp[i] >> 4) & 0x0f;
\t\t\t\tint h_lo = priv->hbm_mtp[i] & 0x0f;
\t\t\t\tint c_hi = s_hi + ((h_hi - s_hi) * num) / den;
\t\t\t\tint c_lo = s_lo + ((h_lo - s_lo) * num) / den;

\t\t\t\thbm_ca[i + 1] = ((c_hi & 0x0f) << 4) | (c_lo & 0x0f);
\t\t\t}}
\t\t}} else {{
\t\t\tmemcpy(hbm_ca, s6e3ha8_sdr_gamma, sizeof(hbm_ca));
\t\t}}

\t\tb1[1] = 0x00;
\t\tb1[2] = 0x0c;
\t\tb5[3] = s6e3ha8_hbm_elvss[step];
\t\tb5[23] = priv->elvss_otp_valid ? priv->elvss_otp : 0x00;

\t\ts6e3ha8_test_key_on_lvl2(&ctx);
\t\tmipi_dsi_dcs_write_buffer_multi(&ctx, hbm_ca, sizeof(hbm_ca));
\t\tmipi_dsi_dcs_write_buffer_multi(&ctx, b1, sizeof(b1));
\t\tmipi_dsi_dcs_write_buffer_multi(&ctx, b5, sizeof(b5));
\t\tmipi_dsi_dcs_write_seq_multi(&ctx, 0xf4, 0xeb, 0x28);
\t\ts6e3ha8_test_key_off_lvl2(&ctx);

\t\ts6e3ha8_apply_acl_locked(priv, true);

\t\ts6e3ha8_test_key_on_lvl2(&ctx);
\t\tmipi_dsi_dcs_write_seq_multi(&ctx, 0xf7, 0x03);
\t\ts6e3ha8_test_key_off_lvl2(&ctx);
\t\treturn ctx.accum_err;
\t}}

\t/*
\t * SDR region: 0..572 (2..420 nit)
\t * Always keep 0xCA at exact factory-neutral Gamma 2.2 (zero color shift).
\t * When dc_dimming == 1: keep panel AOR locked at 0x000c (99.6% duty cycle,
\t * zero 240Hz flicker) and dim smoothly in DPU1 10-bit hardware DSPP GC LUT!
\t */
\t{{
\t\tbool was_hbm = priv->hbm_level != 0;
\t\tu16 aor;
\t\tunsigned int elvss_idx;
\t\tu32 new_dc_scale = 1000;

\t\tpriv->hbm_level = 0;
\t\tif (priv->dc_dimming && !priv->hdr_active) {{
\t\t\taor = 0x000c; /* 99.6% duty cycle: zero 240Hz PWM bands */
\t\t\telvss_idx = ARRAY_SIZE(s6e3ha8_sdr_elvss) - 1;
\t\t\tvint = 0x28;
\t\t\t/* Perceptual linear scale 8..1000 (~3.3..420 nit) in 10-bit DPU1 DSPP GC */
\t\t\tnew_dc_scale = 8 + ((level * level * 992ULL) / (572ULL * 572ULL));
\t\t}} else {{
\t\t\taor = s6e3ha8_aor_table[level];
\t\t\telvss_idx = (level * (ARRAY_SIZE(s6e3ha8_sdr_elvss) - 1)) /
\t\t\t\t    (S6E3HA8_BL_LEVELS - 1);
\t\t\tvint = level < 120 ? 0x23 : 0x28;
\t\t}}

\t\tif (priv->dc_scale != new_dc_scale) {{
\t\t\tpriv->dc_scale = new_dc_scale;
\t\t\tpriv->dspp_seq++;
\t\t}}

\t\tb1[1] = aor >> 8;
\t\tb1[2] = aor & 0xff;
\t\tb5[3] = s6e3ha8_sdr_elvss[elvss_idx];
\t\tb5[23] = priv->elvss_otp_valid ? priv->elvss_otp : 0x00;

\t\ts6e3ha8_test_key_on_lvl2(&ctx);
\t\tif (was_hbm) {{
\t\t\tmipi_dsi_dcs_write_seq_multi(&ctx, 0x53, 0x00);
\t\t\tmipi_dsi_dcs_write_buffer_multi(&ctx, s6e3ha8_sdr_gamma,
\t\t\t\t\t\t\tsizeof(s6e3ha8_sdr_gamma));
\t\t}}
\t\t{{
\t\t\tu8 f4[3] = {{ 0xf4, 0xeb, vint }};

\t\t\tmipi_dsi_dcs_write_buffer_multi(&ctx, b1, sizeof(b1));
\t\t\tmipi_dsi_dcs_write_buffer_multi(&ctx, b5, sizeof(b5));
\t\t\tmipi_dsi_dcs_write_buffer_multi(&ctx, f4, sizeof(f4));
\t\t\tmipi_dsi_dcs_write_seq_multi(&ctx, 0xf7, 0x03);
\t\t}}
\t\ts6e3ha8_test_key_off_lvl2(&ctx);

\t\tif (was_hbm)
\t\t\ts6e3ha8_apply_acl_locked(priv, false);
\t}}

\treturn ctx.accum_err;
}}

static void s6e3ha8_hdr_work_fn(struct work_struct *work)
{{
\tstruct s6e3ha8 *priv = container_of(work, struct s6e3ha8, hdr_work);
\tbool hdr_on = READ_ONCE(priv->hdr_target);

\tif (priv->hdr_active == hdr_on)
\t\treturn;

\tpriv->hdr_active = hdr_on;
\tif (!priv->on)
\t\treturn;

\tif (hdr_on) {{
\t\tpriv->saved_sdr_bl = priv->bl ? min_t(unsigned int,
\t\t\t\t\t\t      priv->bl->props.brightness,
\t\t\t\t\t\t      S6E3HA8_BL_LEVELS - 1)
\t\t\t\t\t      : (S6E3HA8_BL_LEVELS - 1);
\t\ts6e3ha8_send_brightness(priv, S6E3HA8_MAX_BL);
\t\tif (priv->bl)
\t\t\tpriv->bl->props.brightness = S6E3HA8_MAX_BL;
\t\tdev_info(&priv->dsi->dev, "HDR PQ active: boosted panel to 700 nit HBM\\n");
\t}} else {{
\t\tunsigned int restore = priv->saved_sdr_bl ? priv->saved_sdr_bl
\t\t\t\t\t\t\t  : (S6E3HA8_BL_LEVELS - 1);
\t\ts6e3ha8_send_brightness(priv, restore);
\t\tif (priv->bl)
\t\t\tpriv->bl->props.brightness = restore;
\t\tdev_info(&priv->dsi->dev, "HDR PQ exited: restored SDR bl=%u\\n", restore);
\t}}
}}

void s6e3ha8_set_hdr_mode(bool hdr_on)
{{
\tstruct s6e3ha8 *priv = g_s6e3ha8_priv;

\tif (!priv || READ_ONCE(priv->hdr_target) == hdr_on)
\t\treturn;

\tWRITE_ONCE(priv->hdr_target, hdr_on);
\tschedule_work(&priv->hdr_work);
}}
EXPORT_SYMBOL_GPL(s6e3ha8_set_hdr_mode);

void s6e3ha8_get_dspp_params(u32 *wb_r, u32 *wb_g, u32 *wb_b,
\t\t\t     u32 *dc_scale, u32 *seq)
{{
\tstruct s6e3ha8 *priv = g_s6e3ha8_priv;

\tif (!priv) {{
\t\t*wb_r = 1000;
\t\t*wb_g = 1000;
\t\t*wb_b = 1000;
\t\t*dc_scale = 1000;
\t\t*seq = 0;
\t\treturn;
\t}}
\t*wb_r = priv->wb_r;
\t*wb_g = priv->wb_g;
\t*wb_b = priv->wb_b;
\t*dc_scale = (priv->hdr_active || READ_ONCE(priv->aod_keep_on) || priv->alpm_mode)
\t\t    ? 1000 : priv->dc_scale;
\t*seq = priv->dspp_seq;
}}
EXPORT_SYMBOL_GPL(s6e3ha8_get_dspp_params);

u8 s6e3ha8_get_dither_mode(void)
{{
\tstruct s6e3ha8 *priv = g_s6e3ha8_priv;

\treturn priv ? READ_ONCE(priv->dither_mode) : 1;
}}
EXPORT_SYMBOL_GPL(s6e3ha8_get_dither_mode);

/*
 * Low-level hardware ALPM/HLPM writer — caller must ensure DSI host is powered.
 * Modes: 0=Normal, 1=2nit ALPM (0x53=0x03), 2=10nit HLPM (0x53=0x02),
 *        3=30nit HLPM (0x53=0x02), 4=60nit HLPM (0x53=0x02).
 */
static int s6e3ha8_write_alpm_locked(struct s6e3ha8 *priv, u8 mode)
{{
\tstruct mipi_dsi_multi_context ctx = {{ .dsi = priv->dsi }};
\tstatic const u8 bb_2nit[]  = {{ 0xbb, 0x07, 0x0c, 0xbb, 0x4f, 0x4f, 0x84 }};
\tstatic const u8 bb_10nit[] = {{ 0xbb, 0x07, 0x0c, 0x9b, 0xee, 0x4f, 0x84 }};
\tstatic const u8 bb_30nit[] = {{ 0xbb, 0x07, 0x0c, 0x6b, 0x3f, 0x4f, 0x84 }};
\tstatic const u8 bb_60nit[] = {{ 0xbb, 0x07, 0x0c, 0x0b, 0x10, 0x4f, 0x04 }};
\tstatic const u8 *const bb_tbl[4] = {{ bb_2nit, bb_10nit, bb_30nit, bb_60nit }};

\ts6e3ha8_test_key_on_lvl2(&ctx);
\tif (mode == 0) {{
\t\tmipi_dsi_dcs_write_seq_multi(&ctx, 0x53, 0x00);
\t\tmipi_dsi_dcs_write_seq_multi(&ctx, 0xbb, 0x03);
\t\tmipi_dsi_dcs_write_seq_multi(&ctx, 0xf7, 0x03);
\t\ts6e3ha8_test_key_off_lvl2(&ctx);
\t\tpriv->alpm_mode = 0;
\t\tpriv->dspp_seq++;
\t\treturn ctx.accum_err;
\t}}

\tif (mode > 4)
\t\tmode = 4;
\t{{
\t\tu8 m53[2] = {{ 0x53, mode == 1 ? 0x03 : 0x02 }};

\t\tmipi_dsi_dcs_write_buffer_multi(&ctx, m53, sizeof(m53));
\t}}
\tmipi_dsi_dcs_write_buffer_multi(&ctx, bb_tbl[mode - 1], 7);
\tmipi_dsi_dcs_write_seq_multi(&ctx, 0xf7, 0x03);
\ts6e3ha8_test_key_off_lvl2(&ctx);
\tmipi_dsi_msleep(&ctx, 20); /* allow 0xF7 latch on next Vsync before DSI sleep */
\tpriv->alpm_mode = mode;
\tpriv->dspp_seq++;

\treturn ctx.accum_err;
}}

static int s6e3ha8_set_alpm_mode(struct s6e3ha8 *priv, u8 mode)
{{
\tint ret;

\tif (!priv->on)
\t\treturn -EAGAIN;

\tret = s6e3ha8_write_alpm_locked(priv, mode);
\tif (!ret && mode == 0 && priv->bl)
\t\ts6e3ha8_send_brightness(priv, backlight_get_brightness(priv->bl));

\treturn ret;
}}"""

BL_UPDATE_OLD = """static int s6e3ha8_bl_update_status(struct backlight_device *bl)
{
\tstruct s6e3ha8 *priv = bl_get_data(bl);

\t/* off, or not yet initialised: the level goes out at the next power-on */
\tif (!priv->on || backlight_is_blank(bl))
\t\treturn 0;
\treturn s6e3ha8_send_brightness(priv, backlight_get_brightness(bl));
}"""

BL_UPDATE_NEW = """static int s6e3ha8_bl_update_status(struct backlight_device *bl)
{
\tstruct s6e3ha8 *priv = bl_get_data(bl);

\t/* off, not yet initialised, or locked in hardware ALPM/HLPM */
\tif (!priv->on || backlight_is_blank(bl) || priv->alpm_mode)
\t\treturn 0;
\treturn s6e3ha8_send_brightness(priv, backlight_get_brightness(bl));
}"""

LIFECYCLE_OLD = """static int s6e3ha8_enable(struct drm_panel *panel)
{
\tstruct s6e3ha8 *priv = to_s6e3ha8_amb577px01_wqhd(panel);
\tstruct mipi_dsi_device *dsi = priv->dsi;
\tstruct mipi_dsi_multi_context ctx = { .dsi = dsi };

\ts6e3ha8_test_key_on_lvl1(&ctx);
\tmipi_dsi_dcs_set_display_on_multi(&ctx);
\ts6e3ha8_test_key_off_lvl1(&ctx);
\tif (ctx.accum_err)
\t\treturn ctx.accum_err;

\tpriv->on = true;
\tif (priv->bl && !backlight_is_blank(priv->bl))
\t\treturn s6e3ha8_send_brightness(priv, backlight_get_brightness(priv->bl));
\treturn 0;
}

static int s6e3ha8_disable(struct drm_panel *panel)
{
\tstruct s6e3ha8 *priv = to_s6e3ha8_amb577px01_wqhd(panel);
\tstruct mipi_dsi_device *dsi = priv->dsi;
\tstruct mipi_dsi_multi_context ctx = { .dsi = dsi };

\tpriv->on = false;
\ts6e3ha8_test_key_on_lvl1(&ctx);
\tmipi_dsi_dcs_set_display_off_multi(&ctx);
\ts6e3ha8_test_key_off_lvl1(&ctx);
\tmipi_dsi_msleep(&ctx, 20);

\ts6e3ha8_test_key_on_lvl2(&ctx);
\ts6e3ha8_afc_off(&ctx);
\ts6e3ha8_test_key_off_lvl2(&ctx);

\tmipi_dsi_msleep(&ctx, 160);

\treturn ctx.accum_err;
}

static int s6e3ha8_amb577px01_wqhd_prepare(struct drm_panel *panel)
{
\tstruct s6e3ha8 *priv = to_s6e3ha8_amb577px01_wqhd(panel);
\tstruct mipi_dsi_device *dsi = priv->dsi;
\tstruct mipi_dsi_multi_context ctx = { .dsi = dsi };
\tstruct drm_dsc_picture_parameter_set pps;
\tint ret;

\tret = regulator_bulk_enable(ARRAY_SIZE(s6e3ha8_supplies), priv->supplies);"""

LIFECYCLE_NEW = """static int s6e3ha8_enable(struct drm_panel *panel)
{
\tstruct s6e3ha8 *priv = to_s6e3ha8_amb577px01_wqhd(panel);
\tstruct mipi_dsi_device *dsi = priv->dsi;
\tstruct mipi_dsi_multi_context ctx = { .dsi = dsi };

\tif (priv->resumed_from_aod) {
\t\tpriv->resumed_from_aod = false;
\t\tpriv->on = true;
\t\tif (!READ_ONCE(priv->aod_keep_on) && !priv->alpm_mode &&
\t\t    priv->bl && !backlight_is_blank(priv->bl))
\t\t\treturn s6e3ha8_send_brightness(priv, backlight_get_brightness(priv->bl));
\t\treturn 0;
\t}

\ts6e3ha8_test_key_on_lvl1(&ctx);
\tmipi_dsi_dcs_set_display_on_multi(&ctx);
\ts6e3ha8_test_key_off_lvl1(&ctx);
\tif (ctx.accum_err)
\t\treturn ctx.accum_err;

\tpriv->on = true;
\tif (priv->bl && !backlight_is_blank(priv->bl))
\t\treturn s6e3ha8_send_brightness(priv, backlight_get_brightness(priv->bl));
\treturn 0;
}

static int s6e3ha8_disable(struct drm_panel *panel)
{
\tstruct s6e3ha8 *priv = to_s6e3ha8_amb577px01_wqhd(panel);
\tstruct mipi_dsi_device *dsi = priv->dsi;
\tstruct mipi_dsi_multi_context ctx = { .dsi = dsi };

\tif (READ_ONCE(priv->aod_keep_on)) {
\t\tu8 lvl = READ_ONCE(priv->aod_alpm_level);
\t\tbool entered = (lvl && priv->alpm_mode != lvl);

\t\tif (entered)
\t\t\ts6e3ha8_write_alpm_locked(priv, lvl);
\t\tpriv->in_aod = true;
\t\tpriv->on = false;
\t\tif (entered)
\t\t\tdev_info(&dsi->dev, "AOD self-refresh active (alpm_level=%u)\\n", lvl);
\t\treturn 0;
\t}

\tif (priv->alpm_mode)
\t\ts6e3ha8_write_alpm_locked(priv, 0);

\tpriv->in_aod = false;
\tpriv->on = false;
\ts6e3ha8_test_key_on_lvl1(&ctx);
\tmipi_dsi_dcs_set_display_off_multi(&ctx);
\ts6e3ha8_test_key_off_lvl1(&ctx);
\tmipi_dsi_msleep(&ctx, 20);

\ts6e3ha8_test_key_on_lvl2(&ctx);
\ts6e3ha8_afc_off(&ctx);
\ts6e3ha8_test_key_off_lvl2(&ctx);

\tmipi_dsi_msleep(&ctx, 160);

\treturn ctx.accum_err;
}

static int s6e3ha8_amb577px01_wqhd_prepare(struct drm_panel *panel)
{
\tstruct s6e3ha8 *priv = to_s6e3ha8_amb577px01_wqhd(panel);
\tstruct mipi_dsi_device *dsi = priv->dsi;
\tstruct mipi_dsi_multi_context ctx = { .dsi = dsi };
\tstruct drm_dsc_picture_parameter_set pps;
\tint ret;

\tif (priv->in_aod) {
\t\tpriv->in_aod = false;
\t\tpriv->resumed_from_aod = true;
\t\tdsi->mode_flags |= MIPI_DSI_MODE_LPM;
\t\tif (!READ_ONCE(priv->aod_keep_on) && priv->alpm_mode) {
\t\t\tret = s6e3ha8_write_alpm_locked(priv, 0);
\t\t\tdev_info(&dsi->dev, "AOD exited to normal mode (ret=%d)\\n", ret);
\t\t}
\t\treturn 0;
\t}

\tpriv->resumed_from_aod = false;
\tpriv->alpm_mode = 0;

\tret = regulator_bulk_enable(ARRAY_SIZE(s6e3ha8_supplies), priv->supplies);"""

UNPREPARE_OLD = """static int s6e3ha8_amb577px01_wqhd_unprepare(struct drm_panel *panel)
{
\tstruct s6e3ha8 *priv = to_s6e3ha8_amb577px01_wqhd(panel);

\treturn regulator_bulk_disable(ARRAY_SIZE(s6e3ha8_supplies), priv->supplies);
}"""

UNPREPARE_NEW = """static int s6e3ha8_amb577px01_wqhd_unprepare(struct drm_panel *panel)
{
\tstruct s6e3ha8 *priv = to_s6e3ha8_amb577px01_wqhd(panel);

\tif (priv->in_aod)
\t\treturn 0;

\treturn regulator_bulk_disable(ARRAY_SIZE(s6e3ha8_supplies), priv->supplies);
}"""

REMOVE_OLD = """\ts6e3ha8_poc_exit(priv);

\tret = mipi_dsi_detach(dsi);"""

REMOVE_NEW = """\tif (priv->in_aod) {
\t\tregulator_bulk_disable(ARRAY_SIZE(s6e3ha8_supplies), priv->supplies);
\t\tpriv->in_aod = false;
\t}
\ts6e3ha8_poc_exit(priv);

\tret = mipi_dsi_detach(dsi);"""

GET_MODES_OLD = """static int s6e3ha8_amb577px01_wqhd_get_modes(struct drm_panel *panel,
\t\t\t\t\t     struct drm_connector *connector)
{
\treturn drm_connector_helper_get_modes_fixed(connector, &s6e3ha8_amb577px01_wqhd_mode);
}"""

GET_MODES_NEW = """static int s6e3ha8_amb577px01_wqhd_get_modes(struct drm_panel *panel,
\t\t\t\t\t     struct drm_connector *connector)
{
\tconst struct drm_edid *drm_edid;

\tdrm_edid = drm_edid_alloc(s6e3ha8_virtual_edid, sizeof(s6e3ha8_virtual_edid));
\tif (drm_edid) {
\t\tdrm_edid_connector_update(connector, drm_edid);
\t\tdrm_edid_free(drm_edid);
\t}
\treturn drm_connector_helper_get_modes_fixed(connector, &s6e3ha8_amb577px01_wqhd_mode);
}"""

BL_PROPS_OLD = """\t\tconst struct backlight_properties props = {
\t\t\t.type = BACKLIGHT_RAW,
\t\t\t.max_brightness = S6E3HA8_BL_LEVELS - 1,
\t\t\t/* what the on sequence sets (AID 0%) */
\t\t\t.brightness = S6E3HA8_BL_LEVELS - 1,
\t\t\t.scale = BACKLIGHT_SCALE_NON_LINEAR,
\t\t};"""

BL_PROPS_NEW = """\t\tconst struct backlight_properties props = {
\t\t\t.type = BACKLIGHT_RAW,
\t\t\t.max_brightness = S6E3HA8_MAX_BL,
\t\t\t/* boot at normal SDR 100% (420 nit), HBM is 573..584 */
\t\t\t.brightness = S6E3HA8_BL_LEVELS - 1,
\t\t\t.scale = BACKLIGHT_SCALE_NON_LINEAR,
\t\t};
\t\tpriv->acl_enabled = true;
\t\tpriv->wb_r = 1000;
\t\tpriv->wb_g = 1000;
\t\tpriv->wb_b = 1000;
\t\tpriv->dc_scale = 1000;
\t\tpriv->dspp_seq = 1;
\t\tpriv->dither_mode = 1; /* default: 10->8bit 4x4 spatial Bayer dither */
\t\tpriv->aod_alpm_level = 2; /* default: 10 nit hardware HLPM (0x53=0x02) */
\t\tINIT_WORK(&priv->hdr_work, s6e3ha8_hdr_work_fn);
\t\tg_s6e3ha8_priv = priv;"""

ATTRS_OLD = """static struct attribute *s6e3ha8_poc_attrs[] = {
\t&dev_attr_poc.attr,
\t&dev_attr_poc_onoff.attr,
\t&dev_attr_poc_mca.attr,
\tNULL,
};"""

ATTRS_NEW = """static ssize_t hbm_mode_show(struct device *dev, struct device_attribute *attr, char *buf)
{
\tstruct s6e3ha8 *priv = dev_get_drvdata(dev);
\treturn sysfs_emit(buf, "%u\\n", priv->hbm_level);
}

static ssize_t hbm_mode_store(struct device *dev, struct device_attribute *attr,
\t\t\t      const char *buf, size_t count)
{
\tstruct s6e3ha8 *priv = dev_get_drvdata(dev);
\tunsigned int lvl;
\tint ret;

\tret = kstrtouint(buf, 0, &lvl);
\tif (ret || lvl > S6E3HA8_HBM_STEPS)
\t\treturn -EINVAL;
\tif (!priv->on)
\t\treturn -EAGAIN;

\tif (lvl == 0) {
\t\tunsigned int sdr = priv->bl ? min_t(unsigned int, priv->bl->props.brightness,
\t\t\t\t\t\t    S6E3HA8_BL_LEVELS - 1)
\t\t\t\t\t    : (S6E3HA8_BL_LEVELS - 1);
\t\tret = s6e3ha8_send_brightness(priv, sdr);
\t\tif (!ret && priv->bl)
\t\t\tpriv->bl->props.brightness = sdr;
\t} else {
\t\tunsigned int target = S6E3HA8_BL_LEVELS - 1 + lvl;
\t\tret = s6e3ha8_send_brightness(priv, target);
\t\tif (!ret && priv->bl)
\t\t\tpriv->bl->props.brightness = target;
\t}
\treturn ret ? ret : count;
}
static DEVICE_ATTR_RW(hbm_mode);

static ssize_t acl_mode_show(struct device *dev, struct device_attribute *attr, char *buf)
{
\tstruct s6e3ha8 *priv = dev_get_drvdata(dev);
\treturn sysfs_emit(buf, "%u\\n", priv->acl_enabled ? 1 : 0);
}

static ssize_t acl_mode_store(struct device *dev, struct device_attribute *attr,
\t\t\t      const char *buf, size_t count)
{
\tstruct s6e3ha8 *priv = dev_get_drvdata(dev);
\tbool en;
\tint ret;

\tret = kstrtobool(buf, &en);
\tif (ret)
\t\treturn ret;
\tpriv->acl_enabled = en;
\tif (priv->on)
\t\tret = s6e3ha8_apply_acl_locked(priv, priv->hbm_level != 0);
\treturn ret ? ret : count;
}
static DEVICE_ATTR_RW(acl_mode);

static ssize_t alpm_mode_show(struct device *dev, struct device_attribute *attr, char *buf)
{
\tstruct s6e3ha8 *priv = dev_get_drvdata(dev);
\treturn sysfs_emit(buf, "%u\\n", priv->alpm_mode);
}

static ssize_t alpm_mode_store(struct device *dev, struct device_attribute *attr,
\t\t\t       const char *buf, size_t count)
{
\tstruct s6e3ha8 *priv = dev_get_drvdata(dev);
\tunsigned int mode;
\tint ret;

\tif (count >= 1 && (buf[0] == 'Y' || buf[0] == 'y')) {
\t\tu8 lvl = READ_ONCE(priv->aod_alpm_level);
\t\tmode = lvl ? lvl : 2;
\t} else if (count >= 1 && (buf[0] == 'N' || buf[0] == 'n')) {
\t\tmode = 0;
\t} else {
\t\tret = kstrtouint(buf, 0, &mode);
\t\tif (ret || mode > 4)
\t\t\treturn -EINVAL;
\t}
\tret = s6e3ha8_set_alpm_mode(priv, (u8)mode);
\treturn ret ? ret : count;
}
static DEVICE_ATTR_RW(alpm_mode);

static ssize_t aod_keep_on_show(struct device *dev, struct device_attribute *attr, char *buf)
{
\tstruct s6e3ha8 *priv = dev_get_drvdata(dev);
\treturn sysfs_emit(buf, "%c\\n", READ_ONCE(priv->aod_keep_on) ? 'Y' : 'N');
}

static ssize_t aod_keep_on_store(struct device *dev, struct device_attribute *attr,
\t\t\t\t const char *buf, size_t count)
{
\tstruct s6e3ha8 *priv = dev_get_drvdata(dev);
\tbool en;
\tint ret;

\tret = kstrtobool(buf, &en);
\tif (ret)
\t\treturn ret;
\tWRITE_ONCE(priv->aod_keep_on, en);
\tif (!en && priv->on && priv->alpm_mode)
\t\tret = s6e3ha8_set_alpm_mode(priv, 0);
\treturn ret ? ret : count;
}
static DEVICE_ATTR_RW(aod_keep_on);

static ssize_t aod_alpm_level_show(struct device *dev, struct device_attribute *attr, char *buf)
{
\tstruct s6e3ha8 *priv = dev_get_drvdata(dev);
\treturn sysfs_emit(buf, "%u\\n", READ_ONCE(priv->aod_alpm_level));
}

static ssize_t aod_alpm_level_store(struct device *dev, struct device_attribute *attr,
\t\t\t\t    const char *buf, size_t count)
{
\tstruct s6e3ha8 *priv = dev_get_drvdata(dev);
\tunsigned int lvl;
\tint ret;

\tret = kstrtouint(buf, 0, &lvl);
\tif (ret || lvl > 4)
\t\treturn -EINVAL;
\tWRITE_ONCE(priv->aod_alpm_level, (u8)lvl);
\treturn count;
}
static DEVICE_ATTR_RW(aod_alpm_level);

static ssize_t dc_dimming_show(struct device *dev, struct device_attribute *attr, char *buf)
{
\tstruct s6e3ha8 *priv = dev_get_drvdata(dev);
\treturn sysfs_emit(buf, "%u\\n", priv->dc_dimming ? 1 : 0);
}

static ssize_t dc_dimming_store(struct device *dev, struct device_attribute *attr,
\t\t\t\tconst char *buf, size_t count)
{
\tstruct s6e3ha8 *priv = dev_get_drvdata(dev);
\tbool en;
\tint ret;

\tret = kstrtobool(buf, &en);
\tif (ret)
\t\treturn ret;
\tpriv->dc_dimming = en;
\tif (priv->on && priv->bl)
\t\tret = s6e3ha8_send_brightness(priv, backlight_get_brightness(priv->bl));
\treturn ret ? ret : count;
}
static DEVICE_ATTR_RW(dc_dimming);

static ssize_t white_balance_show(struct device *dev, struct device_attribute *attr, char *buf)
{
\tstruct s6e3ha8 *priv = dev_get_drvdata(dev);
\treturn sysfs_emit(buf, "%u %u %u\\n", priv->wb_r, priv->wb_g, priv->wb_b);
}

static ssize_t white_balance_store(struct device *dev, struct device_attribute *attr,
\t\t\t\t   const char *buf, size_t count)
{
\tstruct s6e3ha8 *priv = dev_get_drvdata(dev);
\tunsigned int r, g, b;

\tif (sscanf(buf, "%u %u %u", &r, &g, &b) != 3)
\t\treturn -EINVAL;
\tif (r < 250 || r > 1000 || g < 250 || g > 1000 || b < 250 || b > 1000)
\t\treturn -EINVAL;

\tpriv->wb_r = r;
\tpriv->wb_g = g;
\tpriv->wb_b = b;
\tpriv->dspp_seq++;
\treturn count;
}
static DEVICE_ATTR_RW(white_balance);

static ssize_t dither_mode_show(struct device *dev, struct device_attribute *attr, char *buf)
{
\tstruct s6e3ha8 *priv = dev_get_drvdata(dev);
\treturn sysfs_emit(buf, "%u\\n", READ_ONCE(priv->dither_mode));
}

static ssize_t dither_mode_store(struct device *dev, struct device_attribute *attr,
\t\t\t\t const char *buf, size_t count)
{
\tstruct s6e3ha8 *priv = dev_get_drvdata(dev);
\tunsigned int mode;
\tint ret;

\tret = kstrtouint(buf, 0, &mode);
\tif (ret || mode > 2)
\t\treturn -EINVAL;

\tWRITE_ONCE(priv->dither_mode, (u8)mode);
\tpriv->dspp_seq++;
\treturn count;
}
static DEVICE_ATTR_RW(dither_mode);

static ssize_t hbm_mtp_show(struct device *dev, struct device_attribute *attr, char *buf)
{
\tstruct s6e3ha8 *priv = dev_get_drvdata(dev);
\tint i, off = 0, ret;

\tmutex_lock(&priv->poc_lock);
\tret = s6e3ha8_read_hbm_mtp_locked(priv);
\tmutex_unlock(&priv->poc_lock);
\tif (ret)
\t\treturn ret;

\tfor (i = 0; i < (int)sizeof(priv->hbm_mtp); i++)
\t\toff += sysfs_emit_at(buf, off, "%02x%s", priv->hbm_mtp[i],
\t\t\t\t     i == (int)sizeof(priv->hbm_mtp) - 1 ? "\\n" : " ");
\treturn off;
}
static DEVICE_ATTR_RO(hbm_mtp);

static struct attribute *s6e3ha8_poc_attrs[] = {
\t&dev_attr_poc.attr,
\t&dev_attr_poc_onoff.attr,
\t&dev_attr_poc_mca.attr,
\t&dev_attr_hbm_mode.attr,
\t&dev_attr_acl_mode.attr,
\t&dev_attr_alpm_mode.attr,
\t&dev_attr_aod_keep_on.attr,
\t&dev_attr_aod_alpm_level.attr,
\t&dev_attr_dc_dimming.attr,
\t&dev_attr_white_balance.attr,
\t&dev_attr_dither_mode.attr,
\t&dev_attr_hbm_mtp.attr,
\tNULL,
};"""


def main():
    if len(sys.argv) != 2:
        print(f"Usage: {sys.argv[0]} <kernel-src-dir>", file=sys.stderr)
        sys.exit(1)
    target = Path(sys.argv[1]) / "drivers/gpu/drm/panel/panel-samsung-s6e3ha8.c"
    text = target.read_text(encoding="utf-8")

    if "s6e3ha8_virtual_edid" in text:
        print("panel-samsung-s6e3ha8.c: HDR/EDID/WB already patched")
        return

    for label, old, new in [
        ("includes", INCLUDE_OLD, INCLUDE_NEW),
        ("struct s6e3ha8", STRUCT_OLD, STRUCT_NEW),
        ("s6e3ha8_send_brightness", BRIGHTNESS_OLD, BRIGHTNESS_NEW),
        ("s6e3ha8_bl_update_status", BL_UPDATE_OLD, BL_UPDATE_NEW),
        ("s6e3ha8_lifecycle", LIFECYCLE_OLD, LIFECYCLE_NEW),
        ("s6e3ha8_unprepare", UNPREPARE_OLD, UNPREPARE_NEW),
        ("s6e3ha8_remove", REMOVE_OLD, REMOVE_NEW),
        ("get_modes", GET_MODES_OLD, GET_MODES_NEW),
        ("backlight_properties", BL_PROPS_OLD, BL_PROPS_NEW),
        ("s6e3ha8_poc_attrs", ATTRS_OLD, ATTRS_NEW),
    ]:
        if old not in text:
            print(f"ERROR: anchor '{label}' not found in {target}", file=sys.stderr)
            sys.exit(1)
        text = text.replace(old, new, 1)

    target.write_text(text, encoding="utf-8")
    print(f"Patched {target} with Virtual HDR EDID + HBM + clean DSPP DC-dimming + White-Balance")


if __name__ == "__main__":
    main()
