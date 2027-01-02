#!/usr/bin/env python3
"""
Generate a standards-compliant ICC v2.4 RGB Display Profile with 1024-entry 16-bit `vcgt`
from real X-Rite ColorMunki bare-DRM/KMS measurements of Samsung Galaxy S9+ (SM-G9650 / S6E3HA8).
- Primary chromaticities: measured Bare-DRM physical DCI-P3 primaries (100% sRGB / 98.5% DCI-P3)
- `vcgt` calibration table: exact per-channel D65 gain + per-channel inverse-gamma (gamma_R/G/B -> 2.20)
  loaded directly by DenialWM (`deniald`) into SDM845 CRTC 86 10-bit hardware GAMMA_LUT (DSPP GC)!
"""
import argparse, json, math, struct

D65_XY = (0.31271, 0.32902)
D65_XYZ = (D65_XY[0]/D65_XY[1], 1.0, (1.0-D65_XY[0]-D65_XY[1])/D65_XY[1])
D50_XYZ = (0.96422, 1.00000, 0.82521)

# Bradford chromatic adaptation matrix (D65 -> D50)
M_BRAD = [
    [ 0.8951000,  0.2664000, -0.1614000],
    [-0.7502000,  1.7135000,  0.0367000],
    [ 0.0389000, -0.0685000,  1.0296000],
]

def mat_vec(M, v):
    return [sum(M[r][c]*v[c] for c in range(3)) for r in range(3)]

def mat_mul(A, B):
    return [[sum(A[r][k]*B[k][c] for k in range(3)) for c in range(3)] for r in range(3)]

def mat_inv(M):
    def det(A):
        return (A[0][0]*(A[1][1]*A[2][2]-A[1][2]*A[2][1])
               -A[0][1]*(A[1][0]*A[2][2]-A[1][2]*A[2][0])
               +A[0][2]*(A[1][0]*A[2][1]-A[1][1]*A[2][0]))
    D = det(M)
    inv = [[0.0]*3 for _ in range(3)]
    for r in range(3):
        for c in range(3):
            sub = [[M[i][j] for j in range(3) if j != c] for i in range(3) if i != r]
            cof = (sub[0][0]*sub[1][1] - sub[0][1]*sub[1][0]) * ((-1)**(r+c))
            inv[c][r] = cof / D
    return inv

def bradford_matrix(src_w, dst_w):
    Minv = mat_inv(M_BRAD)
    s_lms = mat_vec(M_BRAD, src_w)
    d_lms = mat_vec(M_BRAD, dst_w)
    diag = [[d_lms[r]/s_lms[r] if r == c else 0.0 for c in range(3)] for r in range(3)]
    return mat_mul(Minv, mat_mul(diag, M_BRAD))

def s15f16(x):
    return int(round(x * 65536.0))

def pad4(b):
    rem = len(b) % 4
    return b + (b"\x00" * (4 - rem) if rem else b"")

def tag_xyz(xyz):
    return b"XYZ \x00\x00\x00\x00" + struct.pack(">iii", *(s15f16(v) for v in xyz))

def tag_sf32(vals):
    return b"sf32\x00\x00\x00\x00" + struct.pack(f">{len(vals)}i", *(s15f16(v) for v in vals))

def tag_curv_gamma(gamma):
    # ICC v2 curvType with count=1: u8Fixed8Number
    g_u8f8 = int(round(gamma * 256.0))
    return b"curv\x00\x00\x00\x00" + struct.pack(">IH", 1, g_u8f8)

def tag_desc(text):
    b = text.encode("ascii") + b"\x00"
    # textDescriptionType: 'desc', 0, count, ascii, uni_lang(0), uni_cnt(0), script_code(0), mac_cnt(0), mac_str(67B)
    return b"desc\x00\x00\x00\x00" + struct.pack(">I", len(b)) + b + struct.pack(">IIHB", 0, 0, 0, 0) + b"\x00"*67

def tag_text(text):
    return b"text\x00\x00\x00\x00" + text.encode("ascii") + b"\x00"

def tag_vcgt_table(curves):
    # curves: [R_list, G_list, B_list], each length N with float in [0.0, 1.0]
    n = len(curves[0])
    hdr = b"vcgt\x00\x00\x00\x00" + struct.pack(">IHHH", 0, 3, n, 2)
    body = bytearray()
    for ch in curves:
        for v in ch:
            u = int(round(max(0.0, min(1.0, v)) * 65535.0))
            body += struct.pack(">H", u)
    return hdr + bytes(body)

def build_icc(out_path, primaries_xy, w_gains, gammas, target_gamma=2.2, desc="Samsung Galaxy S9+ SM-G9650 ColorMunki D65"):
    # Compute D65-white-balanced XYZ matrix from physical primaries_xy = [R_xy, G_xy, B_xy]
    M_unit = [
        [p[0]/p[1] for p in primaries_xy],
        [1.0, 1.0, 1.0],
        [(1.0 - p[0] - p[1])/p[1] for p in primaries_xy],
    ]
    S = mat_vec(mat_inv(M_unit), D65_XYZ)
    M_d65 = [[M_unit[r][c] * S[c] for c in range(3)] for r in range(3)]

    # Bradford adapt primaries from D65 -> ICC D50 PCS
    M_chad = bradford_matrix(D65_XYZ, D50_XYZ)
    M_d50 = mat_mul(M_chad, M_d65)
    rXYZ = [M_d50[r][0] for r in range(3)]
    gXYZ = [M_d50[r][1] for r in range(3)]
    bXYZ = [M_d50[r][2] for r in range(3)]

    # Build 1024-entry 16-bit vcgt per-channel linearization + D65 gain curves:
    # Goal: Panel_out_c(vcgt_c(x)) = (vcgt_c(x))^gamma_c = w_c * x^target_gamma
    #  => vcgt_c(x) = (w_c * x^target_gamma)^(1 / gamma_c)
    N = 1024
    vcgt_curves = []
    for c in range(3):
        wc = w_gains[c]
        gc = gammas[c]
        tbl = []
        for i in range(N):
            x = i / float(N - 1)
            if x <= 0.0:
                tbl.append(0.0)
            else:
                lin = wc * (x ** target_gamma)
                tbl.append(min(1.0, lin ** (1.0 / gc)))
        vcgt_curves.append(tbl)

    tags = [
        (b"desc", tag_desc(desc)),
        (b"cprt", tag_text("Calibrated via X-Rite ColorMunki (spectro-rs) on S6E3HA8 Bare-DRM")),
        (b"wtpt", tag_xyz(D65_XYZ)),
        (b"bkpt", tag_xyz((0.0, 0.0, 0.0))),
        (b"chad", tag_sf32([M_chad[r][c] for r in range(3) for c in range(3)])),
        (b"rXYZ", tag_xyz(rXYZ)),
        (b"gXYZ", tag_xyz(gXYZ)),
        (b"bXYZ", tag_xyz(bXYZ)),
        (b"rTRC", tag_curv_gamma(target_gamma)),
        (b"gTRC", tag_curv_gamma(target_gamma)),
        (b"bTRC", tag_curv_gamma(target_gamma)),
        (b"vcgt", tag_vcgt_table(vcgt_curves)),
    ]

    tag_table_off = 128
    data_off = tag_table_off + 4 + 12 * len(tags)
    tag_entries = bytearray(struct.pack(">I", len(tags)))
    tag_data = bytearray()
    cur = data_off
    for sig, payload in tags:
        p = pad4(payload)
        tag_entries += struct.pack(">4sII", sig, cur, len(payload))
        tag_data += p
        cur += len(p)

    total_size = cur
    hdr = bytearray(128)
    struct.pack_into(">I4sI4s4s4sHHHHHH4s4sII4s4sQIiii4s", hdr, 0,
        total_size, b"lcms", 0x02400000, b"mntr", b"RGB ", b"XYZ ",
        2027, 1, 2, 15, 45, 0,
        b"acsp", b"APPL", 0, 0, b"SAM ", b"S9P ", 0, 0,
        s15f16(D50_XYZ[0]), s15f16(D50_XYZ[1]), s15f16(D50_XYZ[2]), b"spec")

    icc = bytes(hdr) + bytes(tag_entries) + bytes(tag_data)
    with open(out_path, "wb") as f:
        f.write(icc)
    print(f"Wrote {out_path} ({len(icc)} bytes)")
    print(f"  Linear D65 gains w_rgb = {[round(v, 4) for v in w_gains]}")
    print(f"  Panel gammas           = {[round(v, 3) for v in gammas]} -> target {target_gamma}")
    print(f"  vcgt(1.0) endpoints    = {[round(c[-1], 4) for c in vcgt_curves]}")
    print(f"  vcgt(0.5) midpoints    = {[round(c[512], 4) for c in vcgt_curves]}")
    print(f"  D50 rXYZ/gXYZ/bXYZ sum = {[round(rXYZ[i]+gXYZ[i]+bXYZ[i], 4) for i in range(3)]} (D50={D50_XYZ})")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="/Users/xnu/.gemini/antigravity/brain/255e2b9c-3e4b-470f-909d-2086b4abf880/scratch/s9plus-colormunki-d65.icc")
    ap.add_argument("--wr", type=float, default=0.5293)
    ap.add_argument("--wg", type=float, default=1.0000)
    ap.add_argument("--wb", type=float, default=0.6912)
    ap.add_argument("--gr", type=float, default=2.424)
    ap.add_argument("--gg", type=float, default=3.316)
    ap.add_argument("--gb", type=float, default=2.472)
    args = ap.parse_args()

    # Exact untouched native physical S6E3HA8 primaries measured with ColorMunki (color correction: off):
    #   R = (0.6828, 0.3162), Y_R = 76.13 nit (100% sRGB / 99.8% DCI-P3 u'v')
    #   G = (0.2547, 0.6972), Y_G = 98.11 nit
    #   B = (0.1415, 0.0542), Y_B = 15.15 nit
    primaries = [(0.6828, 0.3162), (0.2547, 0.6972), (0.1415, 0.0542)]
    w_gains = [args.wr, args.wg, args.wb]
    build_icc(args.out, primaries, w_gains, [args.gr, args.gg, args.gb])

if __name__ == "__main__":
    main()
