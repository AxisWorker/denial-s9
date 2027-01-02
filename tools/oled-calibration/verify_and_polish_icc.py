#!/usr/bin/env python3
"""
Closed-loop ColorMunki verification & 1-pass refinement of DenialWM ICC+vcgt profile
(`s9plus-colormunki-d65.icc`) through the REAL DenialWM compositor + CRTC 86 GAMMA_LUT pipeline!
"""
import json, math, os, subprocess, sys, time

SCRATCH = "/Users/xnu/.gemini/antigravity/brain/255e2b9c-3e4b-470f-909d-2086b4abf880/scratch"
sys.path.insert(0, SCRATCH)
import s9_spatial_aging_mapper as m
import build_s9p_icc as icc_gen

ICC_LOCAL = f"{SCRATCH}/s9plus-colormunki-d65.icc"
ICC_BACKUP = "/Users/xnu/Downloads/s9/s9plus-colormunki-d65.icc"
ICC_REMOTE = "/home/hej/.config/denial/s9plus-colormunki-d65.icc"
OUT_JSON = f"{SCRATCH}/icc_verify_results.json"

D65_XY = (0.31271, 0.32902)
D65_XYZ = (D65_XY[0]/D65_XY[1], 1.0, (1.0-D65_XY[0]-D65_XY[1])/D65_XY[1])
SRGB_PRIM = {"R": (0.6400, 0.3300), "G": (0.3000, 0.6000), "B": (0.1500, 0.0600)}

def start_x11_patch():
    out = m.s9_ssh('''
DPMS=$(cat /sys/class/drm/card0-DSI-1/dpms)
if [ "$DPMS" != "On" ]; then
  sudo -n python3 -c 'import struct,time; fd=open("/dev/input/event0","wb",buffering=0); t=lambda a,b,c: fd.write(struct.pack("<qqHHi",int(time.time()),int((time.time()%1)*1e6),a,b,c)); t(1,116,1); t(0,0,0); time.sleep(0.05); t(1,116,0); t(0,0,0); fd.close()'
  sleep 1.0
fi
ps -eo pid,args | awk "/^ *[0-9]+ python3 \\/tmp\\/oled_patch\\.py/{print \\$1}" | xargs -r kill -9 2>/dev/null || true
rm -f /tmp/oled_patch.sock
SDL_VIDEODRIVER=x11 DISPLAY=:0 setsid -f python3 /tmp/oled_patch.py </dev/null >/tmp/oled_patch.log 2>&1
sleep 1.0
echo "DPMS=$(cat /sys/class/drm/card0-DSI-1/dpms) $(cat /tmp/oled_patch.log)"
''')
    print(f"X11 patch server: {out}", flush=True)

def stop_x11_patch():
    try:
        m.s9_ssh('python3 -c \'import socket; s=socket.socket(socket.AF_UNIX); s.settimeout(3); s.connect("/tmp/oled_patch.sock"); s.sendall(b"QUIT"); print(s.recv(64).decode().strip())\' || true')
    except Exception:
        pass

def set_patch(rgb, bl=572, dc=0, acl=0):
    r, g, b = rgb
    m.s9_ssh(f'''
echo 0 | sudo -n tee /sys/class/leds/rgb:status/brightness >/dev/null 2>&1 || true
[ "$(cat /sys/class/lcd/panel/acl_mode)" != "{acl}" ] && echo {acl} | sudo -n tee /sys/class/lcd/panel/acl_mode >/dev/null || true
[ "$(cat /sys/class/lcd/panel/dc_dimming)" != "{dc}" ] && echo {dc} | sudo -n tee /sys/class/lcd/panel/dc_dimming >/dev/null || true
[ "$(cat /sys/class/lcd/panel/hbm_mode)" != "0" ] && echo 0 | sudo -n tee /sys/class/lcd/panel/hbm_mode >/dev/null || true
[ "$(cat /sys/class/lcd/panel/white_balance)" != "1000 1000 1000" ] && echo "1000 1000 1000" | sudo -n tee /sys/class/lcd/panel/white_balance >/dev/null || true
echo {bl} | sudo -n tee /sys/class/backlight/*/brightness >/dev/null
python3 -c 'import socket; s=socket.socket(socket.AF_UNIX); s.settimeout(5); s.connect("/tmp/oled_patch.sock"); s.sendall(b"{r} {g} {b} 100"); print(s.recv(128).decode().strip())'
''')
    time.sleep(0.35)

def load_icc(wr, wg, wb, gr, gg, gb):
    primaries = [(0.6689, 0.3158), (0.2541, 0.6973), (0.1505, 0.0582)]
    icc_gen.build_icc(ICC_LOCAL, primaries, [wr, wg, wb], [gr, gg, gb], target_gamma=2.2)
    subprocess.run(["cp", ICC_LOCAL, ICC_BACKUP], check=True)
    subprocess.run(["scp", "-O", "-q", "-o", f"ControlPath={m.S9_CTL}", ICC_LOCAL, f"s9plus:{ICC_REMOTE}"], check=True)
    out = m.s9_ssh(f"export XDG_RUNTIME_DIR=/run/user/1000; denialctl color icc DSI-1 load {ICC_REMOTE}")
    time.sleep(0.4)
    print(f"Reloaded ICC: {out}", flush=True)

def meas_point(label, rgb, bl=572, dc=0, tm30=True):
    set_patch(rgb, bl=bl, dc=dc)
    d = m.spectro_measure(tm30=tm30)
    xy = d["chromaticity_xy"]
    y = d["xyz"]["y"]
    cct = d.get("cct", 0.0)
    duv = d["tm30"]["duv"] if d.get("tm30") else 0.0
    de = m.ciede2000_d65_wp(d["xyz"])
    print(f"  [{label:16s}] Y={y:6.2f} nit | xy=({xy[0]:.4f},{xy[1]:.4f}) | CCT={cct:5.0f}K | duv={duv:+.4f} | dE00(D65)={de:5.2f}", flush=True)
    return d

def solve3(M, b):
    return icc_gen.mat_vec(icc_gen.mat_inv(M), b)

def run_suite(tag, include_primaries=True):
    print(f"\n=== {tag} ===", flush=True)
    res = {}
    d100 = meas_point("W100 (255)", (255,255,255), bl=572, dc=0, tm30=True)
    res["W100"] = d100
    if d100["xyz"]["y"] < 20.0:
        raise RuntimeError(f"PROBE_NOT_ON_SCREEN (W100 Y={d100['xyz']['y']:.2f} nit) — please place ColorMunki on screen center!")

    d75 = meas_point("W75  (191)", (191,191,191), bl=572, dc=0, tm30=True)
    d50 = meas_point("W50  (128)", (128,128,128), bl=572, dc=0, tm30=True)
    d25 = meas_point("W25   (64)", (64,64,64),    bl=572, dc=0, tm30=True)
    res["W75"], res["W50"], res["W25"] = d75, d50, d25

    y100 = d100["xyz"]["y"]
    for nm, code, d in [("W75", 191, d75), ("W50", 128, d50), ("W25", 64, d25)]:
        g_eff = math.log(max(d["xyz"]["y"], 1e-4) / y100) / math.log(code / 255.0)
        print(f"    -> Effective Gamma @ {nm}: {g_eff:.3f} (target 2.200)", flush=True)

    res["BL286_PWM"] = meas_point("BL286 PWM", (255,255,255), bl=286, dc=0, tm30=True)
    res["BL286_DC"]  = meas_point("BL286 DC",  (255,255,255), bl=286, dc=1, tm30=True)

    if include_primaries:
        for ch, rgb in [("R100", (255,0,0)), ("G100", (0,255,0)), ("B100", (0,0,255))]:
            res[ch] = meas_point(f"sRGB {ch}", rgb, bl=572, dc=0, tm30=False)
    return res

def main():
    m.ensure_ssh_masters()
    # Initial ICC v1 params (from build_s9p_icc.py)
    w_cur = [0.5121, 1.0000, 0.8009]
    g_cur = [2.927, 3.288, 2.787]
    primaries = [(0.6689, 0.3158), (0.2541, 0.6973), (0.1505, 0.0582)]
    M_unit = [
        [p[0]/p[1] for p in primaries],
        [1.0, 1.0, 1.0],
        [(1.0-p[0]-p[1])/p[1] for p in primaries],
    ]
    # Primary luminances at bare panel max (for XYZ -> linear R,G,B decomposition)
    Ys = [66.28, 97.74, 13.47]
    M_bare = [[M_unit[r][c]*Ys[c] for c in range(3)] for r in range(3)]

    all_out = {}
    start_x11_patch()
    try:
        r1 = run_suite("PASS 1: VERIFY INITIAL ICC v1 (W100..W25 + PWM/DC + sRGB R/G/B)", include_primaries=True)
        all_out["pass1"] = r1

        # Compute closed-loop correction for BOTH w_c (from W100 chromaticity) AND gamma_c (from W50 per-channel linear light!)
        def xyz_to_rgb_lin(d):
            v = [d["xyz"]["x"], d["xyz"]["y"], d["xyz"]["z"]]
            return [max(x, 1e-6) for x in solve3(M_bare, v)]

        rgb100 = xyz_to_rgb_lin(r1["W100"])
        tgt100 = xyz_to_rgb_lin({"xyz": {"x": D65_XYZ[0]*r1["W100"]["xyz"]["y"], "y": r1["W100"]["xyz"]["y"], "z": D65_XYZ[2]*r1["W100"]["xyz"]["y"]}})
        de100 = m.ciede2000_d65_wp(r1["W100"]["xyz"])

        rgb50 = xyz_to_rgb_lin(r1["W50"])
        de50 = m.ciede2000_d65_wp(r1["W50"]["xyz"])
        # Target ratio rgb50_c / rgb100_c = (128/255)^2.2 = 0.2195
        tgt_ratio50 = (128.0 / 255.0) ** 2.2
        meas_ratios50 = [rgb50[c] / rgb100[c] for c in range(3)]
        # Current LUT sent vcgt(0.5) = (w_c * 0.5^2.2)^(1/g_cur[c]), panel raised it to g_true[c]:
        #   meas_ratio50[c] = (0.5^2.2)^(g_true[c] / g_cur[c])
        #   => g_true[c] = g_cur[c] * log(meas_ratio50[c]) / log(0.5^2.2)
        g_true = [max(1.8, min(4.2, g_cur[c] * math.log(max(meas_ratios50[c], 1e-4)) / math.log(tgt_ratio50))) for c in range(3)]

        # Also update w_c using exact measured W100 error (damped 0.9)
        w_new = [w_cur[c] * ((tgt100[c] / rgb100[c]) ** 0.9) for c in range(3)]
        mx = max(w_new)
        w_new = [v / mx for v in w_new]

        print(f"\n=== CLOSED-LOOP RESIDUAL ANALYSIS ===", flush=True)
        print(f"  Pass 1 dE00: W100={de100:.2f}, W50={de50:.2f}", flush=True)
        print(f"  Measured W50/W100 per-channel ratios = {[round(v,4) for v in meas_ratios50]} (target {tgt_ratio50:.4f})", flush=True)
        print(f"  True physical panel gammas deduced   = {[round(v,3) for v in g_true]}", flush=True)
        print(f"  Refined D65 linear gains w_rgb       = {[round(v,4) for v in w_new]}", flush=True)

        if de100 > 1.2 or de50 > 1.8 or any(abs(g_true[c] - g_cur[c]) > 0.08 for c in range(3)):
            load_icc(w_new[0], w_new[1], w_new[2], g_true[0], g_true[1], g_true[2])
            r2 = run_suite("PASS 2: VERIFY POLISHED ICC v2 (CLOSED-LOOP LOCKED!)", include_primaries=True)
            all_out["pass2"] = r2
            all_out["final_params"] = {"w_rgb": w_new, "gammas": g_true}

            # Optional Pass 3 micro-polish if W100 still > 1.2 dE00!
            de100_2 = m.ciede2000_d65_wp(r2["W100"]["xyz"])
            de50_2 = m.ciede2000_d65_wp(r2["W50"]["xyz"])
            if de100_2 > 1.2 or de50_2 > 1.8:
                rgb100_2 = xyz_to_rgb_lin(r2["W100"])
                tgt100_2 = xyz_to_rgb_lin({"xyz": {"x": D65_XYZ[0]*r2["W100"]["xyz"]["y"], "y": r2["W100"]["xyz"]["y"], "z": D65_XYZ[2]*r2["W100"]["xyz"]["y"]}})
                rgb50_2 = xyz_to_rgb_lin(r2["W50"])
                mr50_2 = [rgb50_2[c] / rgb100_2[c] for c in range(3)]
                g3 = [max(1.8, min(4.2, g_true[c] * (math.log(max(mr50_2[c], 1e-4)) / math.log(tgt_ratio50))**0.85)) for c in range(3)]
                w3 = [w_new[c] * ((tgt100_2[c] / rgb100_2[c]) ** 0.85) for c in range(3)]
                mx3 = max(w3); w3 = [v / mx3 for v in w3]
                print(f"\n  Pass 3 micro-polish: w_rgb={[round(v,4) for v in w3]}, gammas={[round(v,3) for v in g3]}", flush=True)
                load_icc(w3[0], w3[1], w3[2], g3[0], g3[1], g3[2])
                r3 = run_suite("PASS 3: FINAL VERIFICATION", include_primaries=True)
                all_out["pass3"] = r3
                all_out["final_params"] = {"w_rgb": w3, "gammas": g3}
        else:
            all_out["final_params"] = {"w_rgb": w_cur, "gammas": g_cur}
    finally:
        set_patch((255,255,255), bl=286, dc=0, acl=1)
        stop_x11_patch()

    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(all_out, f, indent=2)
    print(f"\nICC_VERIFY_DONE -> {OUT_JSON}", flush=True)

if __name__ == "__main__":
    main()
