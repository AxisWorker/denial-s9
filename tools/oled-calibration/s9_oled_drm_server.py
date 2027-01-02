#!/usr/bin/env python3
"""
Samsung Galaxy S9+ (SM-G9650 / DSI-1 1440x2960) Bare DRM/KMS Metrology Server
- Takes exclusive DRM master on VT2 (zero lockscreen, zero DPMS blanking, zero compositor/status-bar occlusion)
- Pre-renders all 1440x2960 XRGB8888 test & 8x8 orthogonal Gray-code buffers in VRAM (~0.3s startup)
- Hardware VSync page flip (<16ms), locks all panel optical controls, silences front RGB LED,
  and provides zero-light haptic vibration cues via max77693-haptic.
"""
import ctypes, fcntl, mmap, os, signal, socket, struct, sys, time

VT_GETSTATE   = 0x5603
VT_ACTIVATE   = 0x5606
VT_WAITACTIVE = 0x5607

DRM_IOCTL_MODE_CREATE_DUMB  = 0xC02064B2
DRM_IOCTL_MODE_MAP_DUMB     = 0xC01064B3
DRM_IOCTL_MODE_DESTROY_DUMB = 0xC00464B4

EVIOCSFF  = 0x40304580
EVIOCRMFF = 0x40044581

SOCK_PATH = "/tmp/s9_drm.sock"
PANEL_DIR = "/sys/class/lcd/panel"
BL_DIR    = "/sys/class/backlight/ae94000.dsi.0"
LED_RGB   = "/sys/class/leds/rgb:status/brightness"

drm = ctypes.CDLL("libdrm.so.2")

class drmModeRes(ctypes.Structure):
    _fields_ = [
        ("count_fbs", ctypes.c_int), ("fbs", ctypes.POINTER(ctypes.c_uint32)),
        ("count_crtcs", ctypes.c_int), ("crtcs", ctypes.POINTER(ctypes.c_uint32)),
        ("count_connectors", ctypes.c_int), ("connectors", ctypes.POINTER(ctypes.c_uint32)),
        ("count_encoders", ctypes.c_int), ("encoders", ctypes.POINTER(ctypes.c_uint32)),
        ("min_width", ctypes.c_uint32), ("max_width", ctypes.c_uint32),
        ("min_height", ctypes.c_uint32), ("max_height", ctypes.c_uint32),
    ]

class drmModeModeInfo(ctypes.Structure):
    _fields_ = [
        ("clock", ctypes.c_uint32),
        ("hdisplay", ctypes.c_uint16), ("hsync_start", ctypes.c_uint16), ("hsync_end", ctypes.c_uint16), ("htotal", ctypes.c_uint16), ("hskew", ctypes.c_uint16),
        ("vdisplay", ctypes.c_uint16), ("vsync_start", ctypes.c_uint16), ("vsync_end", ctypes.c_uint16), ("vtotal", ctypes.c_uint16), ("vscan", ctypes.c_uint16),
        ("vrefresh", ctypes.c_uint32), ("flags", ctypes.c_uint32), ("type", ctypes.c_uint32),
        ("name", ctypes.c_char * 32),
    ]

class drmModeConnector(ctypes.Structure):
    _fields_ = [
        ("connector_id", ctypes.c_uint32), ("encoder_id", ctypes.c_uint32),
        ("connector_type", ctypes.c_uint32), ("connector_type_id", ctypes.c_uint32),
        ("connection", ctypes.c_int),
        ("mmWidth", ctypes.c_uint32), ("mmHeight", ctypes.c_uint32),
        ("subpixel", ctypes.c_int),
        ("count_modes", ctypes.c_int), ("modes", ctypes.POINTER(drmModeModeInfo)),
        ("count_props", ctypes.c_int), ("props", ctypes.POINTER(ctypes.c_uint32)), ("prop_values", ctypes.POINTER(ctypes.c_uint64)),
        ("count_encoders", ctypes.c_int), ("encoders", ctypes.POINTER(ctypes.c_uint32)),
    ]

class drmVBlankReq(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("sequence", ctypes.c_uint32), ("signal", ctypes.c_ulong)]

class drmVBlankReply(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("sequence", ctypes.c_uint32), ("tval_sec", ctypes.c_long), ("tval_usec", ctypes.c_long)]

class drmVBlank(ctypes.Union):
    _fields_ = [("request", drmVBlankReq), ("reply", drmVBlankReply)]

drm.drmModeGetResources.argtypes = [ctypes.c_int]
drm.drmModeGetResources.restype = ctypes.POINTER(drmModeRes)
drm.drmModeGetConnector.argtypes = [ctypes.c_int, ctypes.c_uint32]
drm.drmModeGetConnector.restype = ctypes.POINTER(drmModeConnector)
drm.drmModeAddFB.argtypes = [ctypes.c_int, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint8, ctypes.c_uint8, ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)]
drm.drmModeAddFB.restype = ctypes.c_int
drm.drmModeSetCrtc.argtypes = [ctypes.c_int, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.c_int, ctypes.POINTER(drmModeModeInfo)]
drm.drmModeSetCrtc.restype = ctypes.c_int
drm.drmModeRmFB.argtypes = [ctypes.c_int, ctypes.c_uint32]
drm.drmSetMaster.argtypes = [ctypes.c_int]
drm.drmSetMaster.restype = ctypes.c_int
drm.drmDropMaster.argtypes = [ctypes.c_int]
drm.drmDropMaster.restype = ctypes.c_int
drm.drmIsMaster.argtypes = [ctypes.c_int]
drm.drmIsMaster.restype = ctypes.c_int
drm.drmWaitVBlank.argtypes = [ctypes.c_int, ctypes.POINTER(drmVBlank)]
drm.drmWaitVBlank.restype = ctypes.c_int

def read_sys(p, default=""):
    try:
        return open(p).read().strip()
    except Exception:
        return default

def write_sys(p, v):
    try:
        with open(p, "w") as f:
            f.write(str(v))
    except Exception:
        pass

def find_bl_dir():
    if os.path.isdir(BL_DIR):
        return BL_DIR
    base = "/sys/class/backlight"
    for name in os.listdir(base):
        return os.path.join(base, name)
    return BL_DIR

def buzz(count=1, ms=70):
    try:
        hfd = os.open("/dev/input/event3", os.O_RDWR)
        eff = bytearray(struct.pack("<HhHHHHHHH", 0x50, -1, 0, 0, 0, ms, 0, 0x9000, 0) + b"\x00" * 30)
        fcntl.ioctl(hfd, EVIOCSFF, eff)
        eff_id = struct.unpack("<h", eff[2:4])[0]
        for i in range(count):
            now = time.time(); s = int(now); u = int((now - s) * 1e6)
            os.write(hfd, struct.pack("<qqHHi", s, u, 0x15, eff_id, 1))
            time.sleep(ms / 1000.0 + 0.08)
        fcntl.ioctl(hfd, EVIOCRMFF, eff_id)
        os.close(hfd)
    except Exception:
        pass

def xrgb(r, g, b):
    return bytes((b, g, r, 0))

def build_solid(W, H, pitch, r, g, b):
    row = xrgb(r, g, b) * W + b"\x00" * (pitch - W * 4)
    return row * H

def build_idle_grid(W, H, pitch):
    # Cool ~3 nit alignment guide showing 4x8 zones (8x8 sub-grid with subtle ticks)
    bg_px = xrgb(12, 12, 12)
    grid_px = xrgb(38, 38, 38)
    sub_px = xrgb(22, 22, 22)
    pad = b"\x00" * (pitch - W * 4)

    # Normal row with vertical lines at 180px (subtle) and 360px (major)
    normal_row = bytearray(bg_px * W)
    for x in range(180, W, 180):
        px = grid_px if (x % 360 == 0) else sub_px
        for dx in (-1, 0, 1):
            xx = x + dx
            if 0 <= xx < W:
                normal_row[xx*4:xx*4+4] = px
    # Border outline
    for x in (0, 1, 2, W-3, W-2, W-1):
        normal_row[x*4:x*4+4] = grid_px
    normal_row_b = bytes(normal_row) + pad
    horiz_row_b = grid_px * W + pad

    h_lines = set()
    for r in range(1, 8):
        y = (r * H) // 8
        for dy in (-1, 0, 1):
            h_lines.add(y + dy)
    for y in (0, 1, 2, H-3, H-2, H-1):
        h_lines.add(y)

    # Center crosshair accent
    cx, cy = W // 2, H // 2
    cross_px = xrgb(65, 65, 65)
    out = bytearray()
    for y in range(H):
        if y in h_lines:
            out += horiz_row_b
        elif abs(y - cy) <= 1:
            row = bytearray(normal_row_b)
            for x in range(cx - 40, cx + 41):
                row[x*4:x*4+4] = cross_px
            out += row
        elif abs(y - cy) <= 40:
            row = bytearray(normal_row_b)
            for x in (cx - 1, cx, cx + 1):
                row[x*4:x*4+4] = cross_px
            out += row
        else:
            out += normal_row_b
    return bytes(out)

def build_gray_frame(W, H, pitch, bit_idx):
    """
    8x8 Orthogonal Binary Gray Code with Bright-Green Anti-Dark Carrier:
      - Row r in 0..7 -> gray3(r) bit `bit_idx` (2=MSB, 1=MID, 0=LSB) drives RED (630nm)
      - Col c in 0..7 -> gray3(c) bit `bit_idx` drives BLUE (460nm)
      - Pixel color for (ry, bx):
          (1, 1) -> (255,   0, 255)  Magenta
          (1, 0) -> (255,   0,   0)  Red
          (0, 1) -> (  0,   0, 255)  Blue
          (0, 0) -> (  0, 255,   0)  Bright-Green anti-dark carrier (keeps ColorMunki <= 0.18s!)
      - Every frame G0/G1/G2 has exact 50% Red, 50% Blue, 25% Green screen area -> constant APL!
    """
    pad = b"\x00" * (pitch - W * 4)
    col_bits = [((c ^ (c >> 1)) >> bit_idx) & 1 for c in range(8)]
    row_bits = [((r ^ (r >> 1)) >> bit_idx) & 1 for r in range(8)]

    def make_row(ry):
        row = bytearray()
        for c in range(8):
            x0 = (c * W) // 8
            x1 = ((c + 1) * W) // 8
            bx = col_bits[c]
            if ry and bx:
                px = xrgb(255, 0, 255)
            elif ry and not bx:
                px = xrgb(255, 0, 0)
            elif not ry and bx:
                px = xrgb(0, 0, 255)
            else:
                px = xrgb(0, 255, 0)
            row += px * (x1 - x0)
        row += pad
        return bytes(row)

    row0 = make_row(0)
    row1 = make_row(1)
    out = bytearray()
    for r in range(8):
        y0 = (r * H) // 8
        y1 = ((r + 1) * H) // 8
        out += (row1 if row_bits[r] else row0) * (y1 - y0)
    return bytes(out)

class DrmServer:
    def __init__(self):
        self.bl_dir = find_bl_dir()
        self.saved = {}
        self.tty = -1
        self.orig_vt = 1
        self.fd = -1
        self.fbs = {}  # name -> (fb_id, handle)
        self.conn_id = 0
        self.crtc_id = 0
        self.mode = None
        self.W = 1440
        self.H = 2960
        self.mmW = 64
        self.mmH = 132

    def save_optical(self):
        self.saved = {
            "bl": read_sys(f"{self.bl_dir}/brightness", "286"),
            "acl": read_sys(f"{PANEL_DIR}/acl_mode", "1"),
            "dc": read_sys(f"{PANEL_DIR}/dc_dimming", "0"),
            "hbm": read_sys(f"{PANEL_DIR}/hbm_mode", "0"),
            "poc": read_sys(f"{PANEL_DIR}/poc_onoff", "0"),
            "wb": read_sys(f"{PANEL_DIR}/white_balance", "1000 1000 1000"),
            "led": read_sys(LED_RGB, "0"),
        }

    def restore_optical(self):
        if not self.saved:
            return
        write_sys(f"{PANEL_DIR}/hbm_mode", self.saved["hbm"])
        write_sys(f"{PANEL_DIR}/dc_dimming", self.saved["dc"])
        write_sys(f"{PANEL_DIR}/acl_mode", self.saved["acl"])
        write_sys(f"{PANEL_DIR}/poc_onoff", self.saved["poc"])
        write_sys(f"{PANEL_DIR}/white_balance", self.saved["wb"])
        write_sys(f"{self.bl_dir}/brightness", self.saved["bl"])
        write_sys(LED_RGB, self.saved["led"])

    def lock_optical(self, bl=572, wb="1000 1000 1000"):
        write_sys(LED_RGB, "0")
        if read_sys(f"{PANEL_DIR}/poc_onoff") != "0":
            write_sys(f"{PANEL_DIR}/poc_onoff", "0")
        if read_sys(f"{PANEL_DIR}/acl_mode") != "0":
            write_sys(f"{PANEL_DIR}/acl_mode", "0")
        if read_sys(f"{PANEL_DIR}/dc_dimming") != "0":
            write_sys(f"{PANEL_DIR}/dc_dimming", "0")
        if read_sys(f"{PANEL_DIR}/hbm_mode") != "0":
            write_sys(f"{PANEL_DIR}/hbm_mode", "0")
        if read_sys(f"{PANEL_DIR}/white_balance") != wb:
            write_sys(f"{PANEL_DIR}/white_balance", wb)
        write_sys(f"{self.bl_dir}/brightness", str(bl))

    def alloc_fb(self, name, pixel_bytes, pitch):
        creq = bytearray(struct.pack("<IIIIIIQ", self.H, self.W, 32, 0, 0, 0, 0))
        fcntl.ioctl(self.fd, DRM_IOCTL_MODE_CREATE_DUMB, creq)
        _, _, _, _, handle, p, size = struct.unpack("<IIIIIIQ", creq)
        fb_id = ctypes.c_uint32(0)
        rc = drm.drmModeAddFB(self.fd, self.W, self.H, 24, 32, p, handle, ctypes.byref(fb_id))
        if rc != 0:
            raise RuntimeError(f"drmModeAddFB({name}) failed: {rc}")
        mreq = bytearray(struct.pack("<IIQ", handle, 0, 0))
        fcntl.ioctl(self.fd, DRM_IOCTL_MODE_MAP_DUMB, mreq)
        _, _, offset = struct.unpack("<IIQ", mreq)
        mm = mmap.mmap(self.fd, size, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE, offset=offset)
        mm[0:len(pixel_bytes)] = pixel_bytes
        mm.close()
        self.fbs[name] = (fb_id.value, handle)

    def wait_vblank(self, n=2):
        for _ in range(n):
            vb = drmVBlank()
            vb.request.type = 1  # DRM_VBLANK_RELATIVE
            vb.request.sequence = 1
            drm.drmWaitVBlank(self.fd, ctypes.byref(vb))

    def show(self, name, bl=None, settle_ms=280):
        if name not in self.fbs:
            raise ValueError(f"Unknown pattern: {name}")
        if bl is not None:
            self.lock_optical(bl=bl)
        fb_id, _ = self.fbs[name]
        cid_arr = (ctypes.c_uint32 * 1)(self.conn_id)
        rc = drm.drmModeSetCrtc(self.fd, self.crtc_id, fb_id, 0, 0, cid_arr, 1, ctypes.byref(self.mode))
        if rc != 0:
            raise RuntimeError(f"drmModeSetCrtc({name}) rc={rc}")
        self.wait_vblank(2)
        if settle_ms > 0:
            time.sleep(settle_ms / 1000.0)
        act_bl = read_sys(f"{self.bl_dir}/actual_brightness", "?")
        dpms = read_sys("/sys/class/drm/card0-DSI-1/dpms", "?")
        return f"OK {name} bl={act_bl} dpms={dpms}"

    def start(self):
        self.save_optical()
        self.tty = os.open("/dev/tty0", os.O_RDWR)
        buf = bytearray(8)
        fcntl.ioctl(self.tty, VT_GETSTATE, buf)
        self.orig_vt = struct.unpack("<H", buf[:2])[0]
        fcntl.ioctl(self.tty, VT_ACTIVATE, 2)
        fcntl.ioctl(self.tty, VT_WAITACTIVE, 2)
        time.sleep(0.45)

        self.fd = os.open("/dev/dri/card0", os.O_RDWR | os.O_CLOEXEC)
        if not drm.drmIsMaster(self.fd):
            rc = drm.drmSetMaster(self.fd)
            if rc != 0:
                raise RuntimeError(f"drmSetMaster failed rc={rc}")

        res = drm.drmModeGetResources(self.fd)
        self.conn_id = res.contents.connectors[0]
        self.crtc_id = res.contents.crtcs[0]
        conn = drm.drmModeGetConnector(self.fd, self.conn_id)
        self.mode = conn.contents.modes[0]
        self.W = self.mode.hdisplay
        self.H = self.mode.vdisplay
        self.mmW = conn.contents.mmWidth or 64
        self.mmH = conn.contents.mmHeight or 132

        # Probe pitch once
        creq = bytearray(struct.pack("<IIIIIIQ", self.H, self.W, 32, 0, 0, 0, 0))
        fcntl.ioctl(self.fd, DRM_IOCTL_MODE_CREATE_DUMB, creq)
        _, _, _, _, h0, pitch, _ = struct.unpack("<IIIIIIQ", creq)
        fcntl.ioctl(self.fd, DRM_IOCTL_MODE_DESTROY_DUMB, bytearray(struct.pack("<I", h0)))

        t0 = time.time()
        self.alloc_fb("IDLE", build_idle_grid(self.W, self.H, pitch), pitch)
        self.alloc_fb("W100", build_solid(self.W, self.H, pitch, 255, 255, 255), pitch)
        self.alloc_fb("G100", build_solid(self.W, self.H, pitch, 0, 255, 0), pitch)
        self.alloc_fb("R100", build_solid(self.W, self.H, pitch, 255, 0, 0), pitch)
        self.alloc_fb("B100", build_solid(self.W, self.H, pitch, 0, 0, 255), pitch)
        self.alloc_fb("W50",  build_solid(self.W, self.H, pitch, 128, 128, 128), pitch)
        self.alloc_fb("G0",   build_gray_frame(self.W, self.H, pitch, 2), pitch)
        self.alloc_fb("G1",   build_gray_frame(self.W, self.H, pitch, 1), pitch)
        self.alloc_fb("G2",   build_gray_frame(self.W, self.H, pitch, 0), pitch)
        dt = time.time() - t0

        self.lock_optical(bl=200)
        self.show("IDLE", bl=200, settle_ms=50)
        print(f"DRM_READY {self.W}x{self.H} {self.mmW}x{self.mmH}mm fbs={len(self.fbs)} prep={dt:.2f}s", flush=True)

    def stop(self):
        self.restore_optical()
        if self.fd >= 0:
            for name, (fb_id, handle) in list(self.fbs.items()):
                try: drm.drmModeRmFB(self.fd, fb_id)
                except Exception: pass
                try: fcntl.ioctl(self.fd, DRM_IOCTL_MODE_DESTROY_DUMB, bytearray(struct.pack("<I", handle)))
                except Exception: pass
            self.fbs.clear()
            try: drm.drmDropMaster(self.fd)
            except Exception: pass
            os.close(self.fd)
            self.fd = -1
        if self.tty >= 0:
            try:
                fcntl.ioctl(self.tty, VT_ACTIVATE, self.orig_vt)
                fcntl.ioctl(self.tty, VT_WAITACTIVE, self.orig_vt)
            except Exception:
                pass
            os.close(self.tty)
            self.tty = -1

def main():
    srv_obj = DrmServer()
    running = True
    def handle_sig(*_):
        nonlocal running
        running = False
    signal.signal(signal.SIGTERM, handle_sig)
    signal.signal(signal.SIGINT, handle_sig)

    sock = None
    try:
        srv_obj.start()
        if os.path.exists(SOCK_PATH):
            os.unlink(SOCK_PATH)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(SOCK_PATH)
        os.chmod(SOCK_PATH, 0o666)
        sock.listen(4)
        sock.settimeout(0.5)

        while running:
            try:
                conn, _ = sock.accept()
            except socket.timeout:
                continue
            try:
                line = conn.recv(256).decode().strip()
                parts = line.split()
                if not parts:
                    conn.sendall(b"ERR empty\n")
                elif parts[0] == "PING":
                    conn.sendall(f"PONG {srv_obj.W}x{srv_obj.H} {srv_obj.mmW}x{srv_obj.mmH}mm\n".encode())
                elif parts[0] == "SHOW":
                    name = parts[1]
                    bl = int(parts[2]) if len(parts) >= 3 else None
                    settle = int(parts[3]) if len(parts) >= 4 else 280
                    resp = srv_obj.show(name, bl=bl, settle_ms=settle)
                    conn.sendall((resp + "\n").encode())
                elif parts[0] == "BUZZ":
                    cnt = int(parts[1]) if len(parts) >= 2 else 1
                    buzz(cnt)
                    conn.sendall(b"OK BUZZ\n")
                elif parts[0] == "QUIT":
                    conn.sendall(b"BYE\n")
                    running = False
                else:
                    conn.sendall(f"ERR unknown {parts[0]}\n".encode())
            except Exception as e:
                conn.sendall(f"ERR {e}\n".encode())
            finally:
                conn.close()
    finally:
        if sock:
            sock.close()
        if os.path.exists(SOCK_PATH):
            try: os.unlink(SOCK_PATH)
            except Exception: pass
        srv_obj.stop()

if __name__ == "__main__":
    main()
