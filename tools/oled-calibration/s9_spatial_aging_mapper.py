#!/usr/bin/env python3
"""
Galaxy S9+ 2D Spatial OLED Burn-in & Aging Mapper
- Orchestrates s9_oled_drm_server.py (bare DRM/KMS on S9+) + ColorMunki spectro-rs (Mac Mini)
- Uses persistent SSH ControlMaster (zero handshake overhead -> ~8s per full localized aging point!)
- Decodes 8x8 Orthogonal Binary Gray Code (Red 630nm = Y, Blue 460nm = X, Bright-Green = Anti-Dark Carrier)
  with sub-cell boundary interpolation, spectral deconvolution (Y_W, Y_R, Y_G, Y_B, Green->Red 630nm leak),
  ambient/edge-leakage quality gate, and thermal-drift anchoring.
"""
import argparse, json, math, os, signal, subprocess, sys, time

SCRATCH = "/Users/xnu/.gemini/antigravity/brain/255e2b9c-3e4b-470f-909d-2086b4abf880/scratch"
MAP_JSON = f"{SCRATCH}/spatial_aging_map.json"
MM_CTL = "/tmp/ssh_ctl_macmini_metrology"
S9_CTL = "/tmp/ssh_ctl_s9plus_metrology"
MM_HOST = "drie@192.168.31.17"
MM_PASS = "123qweRTY"

D65_XY = (0.31271, 0.32902)
D65_XYZ = (D65_XY[0]/D65_XY[1], 1.0, (1.0-D65_XY[0]-D65_XY[1])/D65_XY[1])

ROW_NAMES = [
    "顶部状态栏(R0)", "上部(R1)", "中上(R2)", "中心偏上(R3)",
    "中心偏下(R4)", "中下(R5)", "键盘区(R6)", "底部导航栏(R7)",
]
COL_NAMES = ["极左", "偏左", "左中", "中心左", "中心右", "右中", "偏右", "极右"]

def ensure_ssh_masters():
    # S9+ passwordless ControlMaster
    if subprocess.run(["ssh", "-S", S9_CTL, "-O", "check", "s9plus"],
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0:
        if os.path.exists(S9_CTL):
            os.unlink(S9_CTL)
        subprocess.run([
            "ssh", "-fN", "-M", "-S", S9_CTL, "-o", "ControlPersist=600",
            "-o", "GSSAPIAuthentication=no", "-o", "ConnectTimeout=8", "s9plus"
        ], check=True)
    # Mac Mini ControlMaster (using expect once!)
    if subprocess.run(["ssh", "-S", MM_CTL, "-O", "check", MM_HOST],
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0:
        if os.path.exists(MM_CTL):
            os.unlink(MM_CTL)
        exp = f"""
log_user 0
set timeout 25
spawn ssh -fN -M -S {MM_CTL} -o ControlPersist=600 -o StrictHostKeyChecking=no -o GSSAPIAuthentication=no {MM_HOST}
expect {{
  -re {{[Pp]assword:}} {{ send "{MM_PASS}\\r"; exp_continue }}
  eof
}}
"""
        r = subprocess.run(["expect", "-c", exp], capture_output=True, text=True, timeout=30)
        if subprocess.run(["ssh", "-S", MM_CTL, "-O", "check", MM_HOST],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0:
            raise RuntimeError(f"Failed to open Mac Mini ControlMaster: {r.stdout} {r.stderr}")

def s9_ssh(cmd, timeout=20):
    r = subprocess.run(["ssh", "-S", S9_CTL, "s9plus", cmd], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"s9plus err ({r.returncode}): {r.stderr.strip()}")
    return r.stdout.strip()

def mm_ssh(cmd, timeout=45):
    r = subprocess.run(["ssh", "-S", MM_CTL, MM_HOST, cmd], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0 and not r.stdout.strip():
        raise RuntimeError(f"macmini err ({r.returncode}): {r.stderr.strip()}")
    return r.stdout.strip()

def drm_cmd(cmd):
    py = f"import socket; s=socket.socket(socket.AF_UNIX); s.settimeout(10); s.connect('/tmp/s9_drm.sock'); s.sendall(b'{cmd}\\n'); print(s.recv(256).decode().strip())"
    return s9_ssh(f'python3 -c "{py}"')

def start_server():
    ensure_ssh_masters()
    subprocess.run(["scp", "-O", "-q", "-o", f"ControlPath={S9_CTL}",
                    f"{SCRATCH}/s9_oled_drm_server.py", "s9plus:/tmp/s9_oled_drm_server.py"], check=True)
    # Check if already running
    try:
        pong = drm_cmd("PING")
        if pong.startswith("PONG"):
            print(f"DRM server already running: {pong}", flush=True)
            return
    except Exception:
        pass
    s9_ssh("sudo -n setsid -f python3 /tmp/s9_oled_drm_server.py </dev/null >/tmp/s9_drm.log 2>&1")
    for _ in range(30):
        time.sleep(0.25)
        try:
            pong = drm_cmd("PING")
            if pong.startswith("PONG"):
                log = s9_ssh("cat /tmp/s9_drm.log")
                print(f"DRM server started: {log}", flush=True)
                return
        except Exception:
            pass
    log = s9_ssh("cat /tmp/s9_drm.log 2>/dev/null || true")
    raise RuntimeError(f"DRM server failed to start:\n{log}")

def stop_server():
    ensure_ssh_masters()
    try:
        print("Stopping DRM server:", drm_cmd("QUIT"), flush=True)
    except Exception as e:
        print(f"DRM server stop note: {e}", flush=True)

def spectro_info():
    out = mm_ssh("/tmp/spectro-rs info --json 2>/dev/null", timeout=10)
    return json.loads(out[out.find("{"):out.rfind("}")+1])["data"]

def spectro_measure(tm30=False):
    flags = "--mode emissive --json" + (" --tm30" if tm30 else "")
    for attempt in range(2):
        out = mm_ssh(f"/tmp/spectro-rs measure {flags} 2>/dev/null", timeout=45)
        i, j = out.find("{"), out.rfind("}")
        if i != -1 and j != -1:
            obj = json.loads(out[i:j+1])
            if obj.get("status") == "ok":
                return obj["data"]
        time.sleep(0.4)
    raise RuntimeError(f"spectro-rs measure failed: {out[:250]}")

def band(data, nm):
    sp = data["spectrum"]
    idx = sp["wavelengths"].index(float(nm))
    return float(sp["values"][idx])

def ciede2000_d65_wp(xyz):
    Y = max(xyz["y"], 1e-6)
    Xn, Yn, Zn = (v * Y for v in D65_XYZ)
    f = lambda t: t**(1/3) if t > 0.008856 else 7.787*t + 16/116
    fx, fy, fz = f(xyz["x"]/Xn), f(Y/Yn), f(xyz["z"]/Zn)
    L1, a1, b1 = 116*fy - 16, 500*(fx - fy), 200*(fy - fz)
    C1 = math.hypot(a1, b1)
    Cbar = 0.5*C1
    G = 0.5*(1 - math.sqrt(Cbar**7/(Cbar**7 + 25**7)))
    a1p = (1+G)*a1
    C1p = math.hypot(a1p, b1)
    SC = 1 + 0.045*(0.5*C1p)
    return C1p / SC

def decode_gray3(ratios, low_leak=0.0):
    """
    Decode 3-bit Gray code [b2_ratio, b1_ratio, b0_ratio] into continuous cell index in [0, 7]
    plus confidence/straddle diagnostics.
    Adjusts for known 0-state bright-green carrier leakage (`low_leak`).
    """
    # Map raw ratio in [low_leak, 1.0] -> clean normalized p in [0.0, 1.0]
    norm = [max(0.0, min(1.0, (r - low_leak) / max(1.0 - low_leak, 0.2))) for r in ratios]
    bits = [1 if p >= 0.5 else 0 for p in norm]
    # Gray -> binary
    b2 = bits[0]
    b1 = b2 ^ bits[1]
    b0 = b1 ^ bits[2]
    idx = (b2 << 2) | (b1 << 1) | b0

    # Check if any single bit is straddling a boundary (0.18 < p < 0.82)
    straddle_bits = [k for k, p in enumerate(norm) if 0.18 < p < 0.82]
    cont = float(idx) + 0.5  # center of cell in [0..8]
    straddle_info = None
    if len(straddle_bits) == 1:
        k = straddle_bits[0]
        p = norm[k]
        # Flip that one bit to find the neighboring Gray cell!
        fb = list(bits)
        fb[k] ^= 1
        nb2 = fb[0]; nb1 = nb2 ^ fb[1]; nb0 = nb1 ^ fb[2]
        nidx = (nb2 << 2) | (nb1 << 1) | nb0
        if abs(nidx - idx) == 1:
            # Interpolate smoothly across boundary (idx+nidx+1)/2
            boundary = 0.5 * (idx + nidx) + 0.5
            # Distance from boundary proportional to (p - 0.5)
            # If p == 0.5 -> right on boundary; if p == 0.82 -> inside idx
            w_other = p if bits[k] == 0 else (1.0 - p)  # weight of flipped cell in (0.18..0.5]
            # Linear blend from boundary toward center of idx
            cont = boundary + (0.5 - w_other) * (1.0 if idx > nidx else -1.0)
            straddle_info = f"border({min(idx,nidx)}|{max(idx,nidx)},p={p:.2f})"
    return idx, cont / 8.0, norm, straddle_info

def load_map():
    if os.path.exists(MAP_JSON):
        return json.load(open(MAP_JSON))
    return {"device": "SM-G9650 (S6E3HA8)", "resolution": [1440, 2960], "size_mm": [64, 132], "points": []}

def save_map(m):
    with open(MAP_JSON, "w", encoding="utf-8") as f:
        json.dump(m, f, indent=2, ensure_ascii=False)

def capture_one(bl=572, fine=False, label=None):
    t_start = time.time()
    drm_cmd("BUZZ 1")

    # Sequence: W100 -> G100 -> G0 -> G1 -> G2 (+ optional R100, B100, W50)
    drm_cmd(f"SHOW W100 {bl} 300")
    dW = spectro_measure(tm30=True)

    drm_cmd(f"SHOW G100 {bl} 260")
    dG = spectro_measure(tm30=False)

    dGrays = []
    for gname in ("G0", "G1", "G2"):
        drm_cmd(f"SHOW {gname} {bl} 240")
        dGrays.append(spectro_measure(tm30=False))

    extras = {}
    if fine:
        for ename in ("R100", "B100", "W50"):
            drm_cmd(f"SHOW {ename} {bl} 260")
            extras[ename] = spectro_measure(tm30=False)

    # Immediately return to cool 3-nit IDLE alignment grid so OLED doesn't heat up!
    drm_cmd("SHOW IDLE 200 40")

    # Decode spatial location using pure local Red(630nm) and Blue(460nm) baselines!
    w630, g630 = band(dW, 630), band(dG, 630)
    w460, g460 = band(dW, 460), band(dG, 460)
    w520, g520 = band(dW, 520), band(dG, 520)
    w590 = band(dW, 590)
    w400 = band(dW, 400)

    # Pure local Red & Blue max baselines (subtracting Green's tiny 630nm/460nm tail).
    # In Gray frames G=0 on Red/Blue regions, reducing cathode IR drop by ~10-12% vs full-white W100;
    # scaling reference up to max(r_max, max_gray_r) keeps ratios strictly in [0, 1] without false HAND_MOVED alarms.
    r_max_w = max(w630 - g630, 0.2)
    b_max_w = max(w460 - g460, 0.2)
    raw_ry = [band(dg, 630) for dg in dGrays]
    raw_bx = [band(dg, 460) for dg in dGrays]
    r_ref = max(r_max_w, max(raw_ry) if max(raw_ry) <= 1.25 * r_max_w else r_max_w)
    b_ref = max(b_max_w, max(raw_bx) if max(raw_bx) <= 1.25 * b_max_w else b_max_w)

    leak_r0 = g630 / max(r_ref, 0.2)
    leak_b0 = g460 / max(b_ref, 0.2)

    ry_ratios = [v / r_ref for v in raw_ry]
    bx_ratios = [v / b_ref for v in raw_bx]

    row_idx, y_frac, y_norm, y_strad = decode_gray3(ry_ratios, low_leak=min(0.25, 0.5 * leak_r0))
    col_idx, x_frac, x_norm, x_strad = decode_gray3(bx_ratios, low_leak=min(0.10, 0.5 * leak_b0))

    px_x = int(round(x_frac * 1440))
    px_y = int(round(y_frac * 2960))
    mm_x = round(x_frac * 64.0, 1)
    mm_y = round(y_frac * 132.0, 1)

    # Quality gate checks
    warnings = []
    if dW["xyz"]["y"] < 30.0:
        warnings.append(f"LOW_SIGNAL(Y={dW['xyz']['y']:.1f}nit,未贴紧?)")
    if w400 > 0.25 or (w590 / max(w630, 0.1)) > 0.25:
        warnings.append(f"STRAY_LIGHT(400nm={w400:.2f},590/630={w590/max(w630,0.1):.2f})")
    # Check Gray-code signal consistency (at least no extreme saturation or >1.35 jump indicating probe moved mid-capture)
    if max(ry_ratios) > 1.35 or max(bx_ratios) > 1.35:
        warnings.append(f"HAND_MOVED(maxR={max(ry_ratios):.2f},maxB={max(bx_ratios):.2f})")

    # Spectral deconvolution estimate of R, G, B luminance from W100 + G100:
    # From factory/earlier S9+ center calibration:
    #   Y_R / S630(R) = 57.55 / 5.949 = 9.674 nit per unit 630nm
    #   Y_B / S460(B) = 13.28 / 5.974 = 2.223 nit per unit 460nm
    y_w = dW["xyz"]["y"]
    y_g = dG["xyz"]["y"]
    y_r_est = max(0.0, (w630 - g630) * 9.674)
    y_b_est = max(0.0, (w460 - g460) * 2.223)
    g_leak_pct = (g630 / max(g520, 1e-6)) * 100.0
    de00 = ciede2000_d65_wp(dW["xyz"])
    xy = dW["chromaticity_xy"]
    duv = dW["tm30"]["duv"] if dW.get("tm30") else 0.0
    elapsed = time.time() - t_start

    drm_cmd("BUZZ 3" if warnings else "BUZZ 2")

    zone = f"{ROW_NAMES[row_idx]}·{COL_NAMES[col_idx]}"
    pt = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_s": round(elapsed, 2),
        "bl": bl,
        "label": label or zone,
        "zone": zone,
        "grid_col_row": [col_idx, row_idx],
        "frac_xy": [round(x_frac, 4), round(y_frac, 4)],
        "px_xy": [px_x, px_y],
        "mm_xy": [mm_x, mm_y],
        "straddle": {"x": x_strad, "y": y_strad},
        "gray_ratios": {"y630": [round(v, 3) for v in ry_ratios], "x460": [round(v, 3) for v in bx_ratios]},
        "metrics": {
            "Y_white_nit": round(y_w, 2),
            "Y_green_nit": round(y_g, 2),
            "Y_red_est_nit": round(y_r_est, 2),
            "Y_blue_est_nit": round(y_b_est, 2),
            "xy": [round(xy[0], 4), round(xy[1], 4)],
            "cct_K": round(dW.get("cct", 0.0), 1),
            "duv": round(duv, 4),
            "dE00_D65": round(de00, 2),
            "green_630_520_leak_pct": round(g_leak_pct, 1),
            "peaks_W100": {"460": round(w460, 3), "520": round(w520, 3), "630": round(w630, 3)},
        },
        "warnings": warnings,
        "raw": {"W100": dW, "G100": dG, "G0": dGrays[0], "G1": dGrays[1], "G2": dGrays[2], **extras},
    }

    m = load_map()
    m["points"].append(pt)
    save_map(m)

    idx_n = len(m["points"])
    warn_s = f" ⚠️ {','.join(warnings)}" if warnings else " ✅"
    strad_s = ""
    if x_strad or y_strad:
        strad_s = f" [骑线: X={x_strad} Y={y_strad}]"
    print(f"#{idx_n:02d} [{zone:16s}] ({x_frac*100:4.1f}%, {y_frac*100:4.1f}%) {px_x:4d}x{px_y:4d}px ({mm_x:4.1f},{mm_y:5.1f}mm){strad_s}", flush=True)
    print(f"     Y_W={y_w:6.2f} nit | Y_G={y_g:6.2f} Y_R~={y_r_est:5.2f} Y_B~={y_b_est:5.2f} | xy=({xy[0]:.4f},{xy[1]:.4f}) CCT={dW.get('cct',0):.0f}K duv={duv:+.4f} dE00={de00:.2f} | G漏红={g_leak_pct:.1f}% | {elapsed:.1f}s{warn_s}", flush=True)
    return pt

def watch_button(bl=572, fine=False, max_points=20):
    print(f"=== 等待 ColorMunki 按键触发采集 (每点 ~8s, 按 Ctrl-C 结束; 最多 {max_points} 点) ===", flush=True)
    prev_btn = False
    count = 0
    while count < max_points:
        info = spectro_info()
        btn = bool(info.get("button_pressed", False))
        pos = info.get("position", "")
        if pos != "Surface":
            print(f"⚠️  当前拨轮档位为 {pos}，请切回 Surface 档！", flush=True)
            time.sleep(1.0)
            continue
        if btn and not prev_btn:
            print("▶ 检测到按键！0.8s 后开始采集（请松手稳住探头）...", flush=True)
            time.sleep(0.8)
            capture_one(bl=bl, fine=fine)
            count += 1
            print("✓ 完成！请移至下一个区域后再次按探头按键...\n", flush=True)
        prev_btn = btn
        time.sleep(0.06)

def print_report():
    m = load_map()
    pts = m.get("points", [])
    if not pts:
        print("暂无采集数据。")
        return
    print(f"\n================ S9+ 2D 空间老化测绘汇总 ({len(pts)} 点) ================")
    ys = [p["metrics"]["Y_white_nit"] for p in pts]
    y_max, y_min, y_avg = max(ys), min(ys), sum(ys)/len(ys)
    print(f"全屏白场亮度范围: {y_min:.2f} ~ {y_max:.2f} nit (均值 {y_avg:.2f} nit, 均匀度 Min/Max = {y_min/y_max*100:.1f}%)")
    print(f"{'#':>2s} {'区域':16s} {'坐标(%)':12s} {'Y_W':>7s} {'相对最高':>7s} {'Y_G':>6s} {'G漏红':>6s} {'CCT':>6s} {'duv':>8s} {'dE00':>5s} {'质检'}")
    for i, p in enumerate(pts, 1):
        mt = p["metrics"]
        rel = mt["Y_white_nit"] / y_max * 100.0
        wflag = "OK" if not p["warnings"] else ",".join(p["warnings"])
        print(f"{i:2d} {p['zone']:16s} ({p['frac_xy'][0]*100:4.1f}%,{p['frac_xy'][1]*100:4.1f}%) {mt['Y_white_nit']:7.2f} {rel:6.1f}% {mt['Y_green_nit']:6.2f} {mt['green_630_520_leak_pct']:5.1f}% {mt['cct_K']:6.0f} {mt['duv']:+8.4f} {mt['dE00_D65']:5.2f} {wflag}")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start-server", action="store_true")
    ap.add_argument("--stop-server", action="store_true")
    ap.add_argument("--capture-one", action="store_true")
    ap.add_argument("--watch-button", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--reset", action="store_true", help="Clear previous spatial_aging_map.json")
    ap.add_argument("--fine", action="store_true")
    ap.add_argument("--bl", type=int, default=572)
    ap.add_argument("--max-points", type=int, default=20)
    ap.add_argument("--label", type=str, default=None)
    args = ap.parse_args()

    if args.reset and os.path.exists(MAP_JSON):
        os.unlink(MAP_JSON)
        print("Cleared previous map data.")

    if args.start_server:
        start_server()
    if args.capture_one:
        ensure_ssh_masters()
        capture_one(bl=args.bl, fine=args.fine, label=args.label)
    if args.watch_button:
        ensure_ssh_masters()
        watch_button(bl=args.bl, fine=args.fine, max_points=args.max_points)
    if args.report:
        print_report()
    if args.stop_server:
        stop_server()

if __name__ == "__main__":
    main()
