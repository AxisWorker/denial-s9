#!/usr/bin/env python3
"""
Automated Spectrophotometric OLED Aging & D65 Calibration Suite
for Samsung Galaxy S9+ (S6E3HA8) using X-Rite ColorMunki (spectro-rs on Mac Mini).
"""
import json, math, os, subprocess, sys, time

OUT_JSON = "/Users/xnu/.gemini/antigravity/brain/255e2b9c-3e4b-470f-909d-2086b4abf880/scratch/oled_aging_data.json"
D65_XY = (0.31271, 0.32902)
D65_XYZ_UNIT = (D65_XY[0] / D65_XY[1], 1.0, (1.0 - D65_XY[0] - D65_XY[1]) / D65_XY[1])

def solve3x3(M, b):
    def det3(A):
        return (A[0][0]*(A[1][1]*A[2][2]-A[1][2]*A[2][1])
               -A[0][1]*(A[1][0]*A[2][2]-A[1][2]*A[2][0])
               +A[0][2]*(A[1][0]*A[2][1]-A[1][1]*A[2][0]))
    D = det3(M)
    out = []
    for c in range(3):
        A = [[b[r] if j == c else M[r][j] for j in range(3)] for r in range(3)]
        out.append(det3(A) / D)
    return out

def s9_run(cmd):
    r = subprocess.run(["ssh", "-o", "ConnectTimeout=8", "s9plus", cmd],
                       capture_output=True, text=True, timeout=25)
    if r.returncode != 0:
        raise RuntimeError(f"s9plus cmd failed ({r.returncode}): {r.stderr.strip()}")
    return r.stdout.strip()

def set_panel(bl=572, acl=0, dc=0, hbm=0, poc=0, wb=(1000, 1000, 1000), rgb=(255, 255, 255), apl=100):
    r, g, b = rgb
    wr, wg, wb_v = wb
    script = f"""
DPMS=$(cat /sys/class/drm/card0-DSI-1/dpms)
if [ "$DPMS" != "On" ]; then
  sudo -n python3 -c 'import struct,time; fd=open("/dev/input/event0","wb",buffering=0); t=lambda a,b,c: fd.write(struct.pack("<qqHHi",int(time.time()),int((time.time()%1)*1e6),a,b,c)); t(1,116,1); t(0,0,0); time.sleep(0.05); t(1,116,0); t(0,0,0); fd.close()'
  sleep 0.8
fi
[ "$(cat /sys/class/lcd/panel/poc_onoff)" != "{poc}" ] && echo {poc} | sudo -n tee /sys/class/lcd/panel/poc_onoff >/dev/null || true
[ "$(cat /sys/class/lcd/panel/acl_mode)" != "{acl}" ] && echo {acl} | sudo -n tee /sys/class/lcd/panel/acl_mode >/dev/null || true
[ "$(cat /sys/class/lcd/panel/dc_dimming)" != "{dc}" ] && echo {dc} | sudo -n tee /sys/class/lcd/panel/dc_dimming >/dev/null || true
[ "$(cat /sys/class/lcd/panel/hbm_mode)" != "{hbm}" ] && echo {hbm} | sudo -n tee /sys/class/lcd/panel/hbm_mode >/dev/null || true
echo "{wr} {wg} {wb_v}" | sudo -n tee /sys/class/lcd/panel/white_balance >/dev/null
echo {bl} | sudo -n tee /sys/class/backlight/*/brightness >/dev/null
python3 -c 'import socket; s=socket.socket(socket.AF_UNIX); s.settimeout(5); s.connect("/tmp/oled_patch.sock"); s.sendall(b"{r} {g} {b} {apl}"); print(s.recv(128).decode().strip())'
"""
    out = s9_run(script)
    time.sleep(0.35)
    return out

def spectro_measure(tm30=False):
    flags = "--mode emissive --json" + (" --tm30" if tm30 else "")
    exp = f"""
log_user 1
set timeout 60
spawn ssh -o StrictHostKeyChecking=no drie@192.168.31.17 "/tmp/spectro-rs measure {flags} 2>/dev/null"
expect {{
  -re {{[Pp]assword:}} {{ send "123qweRTY\\r"; exp_continue }}
  eof
}}
"""
    r = subprocess.run(["expect", "-c", exp], capture_output=True, text=True, timeout=70)
    txt = r.stdout
    i = txt.find("{")
    j = txt.rfind("}")
    if i == -1 or j == -1:
        raise RuntimeError(f"No JSON from spectro-rs: {txt[:300]} | err={r.stderr[:200]}")
    obj = json.loads(txt[i:j+1])
    if obj.get("status") != "ok":
        raise RuntimeError(f"spectro-rs error: {obj}")
    return obj["data"]

def uv_prime(x, y):
    d = -2.0 * x + 12.0 * y + 3.0
    return (4.0 * x / d, 9.0 * y / d)

def delta_uv_d65(xy):
    u1, v1 = uv_prime(xy[0], xy[1])
    u0, v0 = uv_prime(D65_XY[0], D65_XY[1])
    return math.hypot(u1 - u0, v1 - v0)

def xy_to_lab_rel(xyz, white_y=None):
    # Relative to D65 with reference white Y = white_y (or xyz['y'] if testing white point chromaticity only!)
    Y = xyz["y"]
    if white_y is None:
        white_y = max(Y, 1e-6)
    Xn, Yn, Zn = (v * white_y for v in D65_XYZ_UNIT)
    def f(t):
        return t ** (1.0 / 3.0) if t > 0.008856 else 7.787 * t + 16.0 / 116.0
    fx, fy, fz = f(xyz["x"] / Xn), f(Y / Yn), f(xyz["z"] / Zn)
    return (116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz))

def ciede2000(lab1, lab2):
    L1, a1, b1 = lab1
    L2, a2, b2 = lab2
    C1, C2 = math.hypot(a1, b1), math.hypot(a2, b2)
    Cbar = 0.5 * (C1 + C2)
    G = 0.5 * (1.0 - math.sqrt((Cbar**7) / (Cbar**7 + 25.0**7)))
    a1p, a2p = (1.0 + G) * a1, (1.0 + G) * a2
    C1p, C2p = math.hypot(a1p, b1), math.hypot(a2p, b2)
    def hp(ap, b):
        if ap == 0 and b == 0: return 0.0
        h = math.degrees(math.atan2(b, ap))
        return h if h >= 0 else h + 360.0
    h1p, h2p = hp(a1p, b1), hp(a2p, b2)
    dLp = L2 - L1
    dCp = C2p - C1p
    if C1p * C2p == 0:
        dhp = 0.0
    elif abs(h2p - h1p) <= 180.0:
        dhp = h2p - h1p
    elif h2p - h1p > 180.0:
        dhp = h2p - h1p - 360.0
    else:
        dhp = h2p - h1p + 360.0
    dHp = 2.0 * math.sqrt(C1p * C2p) * math.sin(math.radians(dhp / 2.0))
    Lbarp = 0.5 * (L1 + L2)
    Cbarp = 0.5 * (C1p + C2p)
    if C1p * C2p == 0:
        hbarp = h1p + h2p
    elif abs(h1p - h2p) <= 180.0:
        hbarp = 0.5 * (h1p + h2p)
    elif h1p + h2p < 360.0:
        hbarp = 0.5 * (h1p + h2p + 360.0)
    else:
        hbarp = 0.5 * (h1p + h2p - 360.0)
    T = (1.0 - 0.17 * math.cos(math.radians(hbarp - 30.0))
             + 0.24 * math.cos(math.radians(2.0 * hbarp))
             + 0.32 * math.cos(math.radians(3.0 * hbarp + 6.0))
             - 0.20 * math.cos(math.radians(4.0 * hbarp - 63.0)))
    dtheta = 30.0 * math.exp(-(((hbarp - 275.0) / 25.0) ** 2))
    RC = 2.0 * math.sqrt((Cbarp**7) / (Cbarp**7 + 25.0**7))
    SL = 1.0 + (0.015 * (Lbarp - 50.0)**2) / math.sqrt(20.0 + (Lbarp - 50.0)**2)
    SC = 1.0 + 0.045 * Cbarp
    SH = 1.0 + 0.015 * Cbarp * T
    RT = -math.sin(math.radians(2.0 * dtheta)) * RC
    return math.sqrt((dLp / SL)**2 + (dCp / SC)**2 + (dHp / SH)**2 + RT * (dCp / SC) * (dHp / SH))

def record(results, key, cfg, tm30=False):
    set_panel(**cfg)
    d = spectro_measure(tm30=tm30)
    xy = d["chromaticity_xy"]
    y = d["xyz"]["y"]
    cct = d.get("cct", 0.0)
    duv_p = d["tm30"]["duv"] if "tm30" in d and d["tm30"] else None
    de_wp = ciede2000(xy_to_lab_rel(d["xyz"]), (100.0, 0.0, 0.0))
    results[key] = {"cfg": cfg, "data": d, "de2000_d65_wp": de_wp, "duv_d65": delta_uv_d65(xy)}
    extra = f" duv={duv_p:+.4f}" if duv_p is not None else ""
    print(f"[{key:22s}] Y={y:6.2f} nit  xy=({xy[0]:.4f},{xy[1]:.4f})  CCT={cct:6.0f}K  dE00(D65)={de_wp:5.2f}  peak={d['peak_wavelength_nm']:.0f}nm{extra}", flush=True)
    return d

def main():
    results = {}
    print("=== BLOCK A: NATIVE UNCORRECTED PRIMARIES & WHITE (BL=572, ACL=0, WB=1000 1000 1000) ===", flush=True)
    record(results, "white_sdr100_acl0", dict(bl=572, acl=0, dc=0, hbm=0, poc=0, wb=(1000,1000,1000), rgb=(255,255,255), apl=100), tm30=True)
    dR = record(results, "red_sdr100",   dict(bl=572, acl=0, dc=0, hbm=0, poc=0, wb=(1000,1000,1000), rgb=(255,0,0),     apl=100))
    dG = record(results, "green_sdr100", dict(bl=572, acl=0, dc=0, hbm=0, poc=0, wb=(1000,1000,1000), rgb=(0,255,0),     apl=100))
    dB = record(results, "blue_sdr100",  dict(bl=572, acl=0, dc=0, hbm=0, poc=0, wb=(1000,1000,1000), rgb=(0,0,255),     apl=100))
    record(results, "white_sdr10_apl",   dict(bl=572, acl=0, dc=0, hbm=0, poc=0, wb=(1000,1000,1000), rgb=(255,255,255), apl=10))
    record(results, "white_sdr100_acl1", dict(bl=572, acl=1, dc=0, hbm=0, poc=0, wb=(1000,1000,1000), rgb=(255,255,255), apl=100))
    record(results, "white_sdr100_poc1", dict(bl=572, acl=0, dc=0, hbm=0, poc=1, wb=(1000,1000,1000), rgb=(255,255,255), apl=100))

    print("\n=== BLOCK B: HBM PEAK LUMINANCE (hbm_mode=1, BL=584, ACL=0) ===", flush=True)
    record(results, "white_hbm100", dict(bl=584, acl=0, dc=0, hbm=1, poc=0, wb=(1000,1000,1000), rgb=(255,255,255), apl=100))
    record(results, "white_hbm10",  dict(bl=584, acl=0, dc=0, hbm=1, poc=0, wb=(1000,1000,1000), rgb=(255,255,255), apl=10))

    print("\n=== BLOCK C: GRAYSCALE EOTF / GAMMA & PWM vs HARDWARE DC DIMMING ===", flush=True)
    record(results, "gray75_sdr100_pwm", dict(bl=572, acl=0, dc=0, hbm=0, poc=0, wb=(1000,1000,1000), rgb=(191,191,191), apl=100))
    record(results, "gray50_sdr100_pwm", dict(bl=572, acl=0, dc=0, hbm=0, poc=0, wb=(1000,1000,1000), rgb=(128,128,128), apl=100))
    record(results, "gray25_sdr100_pwm", dict(bl=572, acl=0, dc=0, hbm=0, poc=0, wb=(1000,1000,1000), rgb=(64,64,64),    apl=100))
    record(results, "white_bl286_pwm",   dict(bl=286, acl=0, dc=0, hbm=0, poc=0, wb=(1000,1000,1000), rgb=(255,255,255), apl=100))
    record(results, "white_bl143_pwm",   dict(bl=143, acl=0, dc=0, hbm=0, poc=0, wb=(1000,1000,1000), rgb=(255,255,255), apl=100))
    record(results, "white_bl286_dc",    dict(bl=286, acl=0, dc=1, hbm=0, poc=0, wb=(1000,1000,1000), rgb=(255,255,255), apl=100))
    record(results, "gray50_bl286_dc",   dict(bl=286, acl=0, dc=1, hbm=0, poc=0, wb=(1000,1000,1000), rgb=(128,128,128), apl=100))
    record(results, "white_bl143_dc",    dict(bl=143, acl=0, dc=1, hbm=0, poc=0, wb=(1000,1000,1000), rgb=(255,255,255), apl=100))

    print("\n=== BLOCK D: CLOSED-LOOP EXACT D65 CALIBRATION FROM MEASURED RGB XYZ MATRIX ===", flush=True)
    M = [
        [dR["xyz"]["x"], dG["xyz"]["x"], dB["xyz"]["x"]],
        [dR["xyz"]["y"], dG["xyz"]["y"], dB["xyz"]["y"]],
        [dR["xyz"]["z"], dG["xyz"]["z"], dB["xyz"]["z"]],
    ]
    w_raw = solve3x3(M, D65_XYZ_UNIT)
    mx = max(w_raw)
    w_norm = [v / mx for v in w_raw]
    wb1 = tuple(int(round(max(200, min(1000, v * 1000.0)))) for v in w_norm)
    print(f"Matrix-solved D65 WB iter1 = {wb1} (raw ratios = {[round(float(x),4) for x in w_norm]})", flush=True)

    d_cal1 = record(results, "white_cal_iter1", dict(bl=572, acl=0, dc=0, hbm=0, poc=0, wb=wb1, rgb=(255,255,255), apl=100), tm30=True)
    # 1-step closed-loop Newton correction using M^-1 on measured white vs target D65
    cur_xyz = [d_cal1["xyz"]["x"], d_cal1["xyz"]["y"], d_cal1["xyz"]["z"]]
    cur_w = solve3x3(M, cur_xyz)
    tgt_w = solve3x3(M, [v * d_cal1["xyz"]["y"] for v in D65_XYZ_UNIT])
    w2 = [wb1[i] * (tgt_w[i] / max(cur_w[i], 1e-6)) for i in range(3)]
    mx2 = max(w2)
    wb2 = tuple(int(round(max(200, min(1000, (v / mx2) * 1000.0)))) for v in w2)
    print(f"Closed-loop refined D65 WB iter2 = {wb2}", flush=True)

    record(results, "white_cal_final",     dict(bl=572, acl=0, dc=0, hbm=0, poc=0, wb=wb2, rgb=(255,255,255), apl=100), tm30=True)
    record(results, "gray50_cal_final",    dict(bl=572, acl=0, dc=0, hbm=0, poc=0, wb=wb2, rgb=(128,128,128), apl=100))
    record(results, "white_cal_bl286_pwm", dict(bl=286, acl=0, dc=0, hbm=0, poc=0, wb=wb2, rgb=(255,255,255), apl=100), tm30=True)
    record(results, "white_cal_bl286_dc",  dict(bl=286, acl=0, dc=1, hbm=0, poc=0, wb=wb2, rgb=(255,255,255), apl=100), tm30=True)

    # Restore comfortable viewing state with newly calibrated D65 white balance & quit patch overlay
    set_panel(bl=286, acl=1, dc=0, hbm=0, poc=0, wb=wb2, rgb=(255,255,255), apl=100)
    s9_run('python3 -c \'import socket; s=socket.socket(socket.AF_UNIX); s.connect("/tmp/oled_patch.sock"); s.sendall(b"QUIT"); print(s.recv(64).decode().strip())\' || true')

    results["_meta"] = {
        "wb_iter1": wb1,
        "wb_final": wb2,
        "M_rgb_xyz": M,
    }
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    print(f"\nALL_DONE -> saved to {OUT_JSON}", flush=True)

if __name__ == "__main__":
    main()
