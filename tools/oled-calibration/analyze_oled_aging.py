#!/usr/bin/env python3
import json, math

d = json.load(open("/Users/xnu/.gemini/antigravity/brain/255e2b9c-3e4b-470f-909d-2086b4abf880/scratch/oled_aging_data.json"))
D65_XY = (0.31271, 0.32902)
D65_XYZ = (D65_XY[0]/D65_XY[1], 1.0, (1.0-D65_XY[0]-D65_XY[1])/D65_XY[1])

def uv_p(xy):
    x, y = xy
    den = -2*x + 12*y + 3
    return (4*x/den, 9*y/den)

def duv_from_d65(xy):
    u1, v1 = uv_p(xy)
    u0, v0 = uv_p(D65_XY)
    return math.hypot(u1 - u0, v1 - v0)

print("=== FULL METROLOGY SUMMARY ===")
keys = [
    "white_sdr100_acl0", "white_sdr10_apl", "white_sdr100_acl1", "white_sdr100_poc1",
    "white_hbm100", "white_hbm10",
    "red_sdr100", "green_sdr100", "blue_sdr100",
    "gray75_sdr100_pwm", "gray50_sdr100_pwm", "gray25_sdr100_pwm",
    "white_bl286_pwm", "white_bl143_pwm",
    "white_bl286_dc", "gray50_bl286_dc", "white_bl143_dc",
    "d65_lock_iter1", "d65_lock_iter2", "d65_lock_iter3",
    "d65_locked_bl286_pwm", "d65_locked_bl286_dc", "d65_locked_gray50",
]
for k in keys:
    if k not in d:
        continue
    rec = d[k]["data"]
    xy = rec["chromaticity_xy"]
    y = rec["xyz"]["y"]
    cct = rec.get("cct", 0.0)
    duv_pl = rec["tm30"]["duv"] if rec.get("tm30") else None
    rf = rec["tm30"]["rf"] if rec.get("tm30") else None
    rg = rec["tm30"]["rg"] if rec.get("tm30") else None
    duv65 = duv_from_d65(xy)
    s = f"{k:22s} | Y={y:6.2f} nit | xy=({xy[0]:.4f},{xy[1]:.4f}) | CCT={cct:6.0f}K | duv(D65)={duv65:.4f}"
    if duv_pl is not None:
        s += f" | duv(Pl)={duv_pl:+.4f} Rf={rf:.1f} Rg={rg:.1f}"
    print(s)

print("\n=== SPECTRAL KEY BANDS (White Raw vs White Calibrated vs Green 100%) ===")
for k in ["white_sdr100_acl0", "d65_lock_iter3", "green_sdr100"]:
    if k not in d: continue
    sp = d[k]["data"]["spectrum"]
    wl, val = sp["wavelengths"], sp["values"]
    # Sample every 20nm from 420 to 680 + key peaks 450,460,520,530,620,630
    pts = [f"{int(w)}:{v:.2f}" for w, v in zip(wl, val) if w in (440,450,460,470,500,510,520,530,540,560,590,610,620,630,640,660)]
    print(f"  {k}: " + " ".join(pts))

print("\n=== META ===", json.dumps(d.get("_meta", {}), indent=2))
