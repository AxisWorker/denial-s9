#!/usr/bin/env python3
"""
Patch Denial-S9-SMG9600-Public-Preview-1-boot.img (starqltechn) for
Samsung Galaxy S9+ SM-G9650 (star2qltechn) without recompiling the kernel.

Fixes two SM-G9650 GPU initialization blockers in the FIT image's FDT:
  1. Updates /soc@0/gpu@5000000/zap-shader/firmware-name from
     "qcom/sdm845/Samsung/starqltechn/a630_zap.mbn" to "a630_zap.mbn"
     (using IEEE 1275 FDT_NOP padding to preserve exact DTB/FIT size),
     bypassing the SM-G9600 a630_zap blobs compiled into CONFIG_EXTRA_FIRMWARE
     so the kernel loads this phone's own a630_zap.{mbn,b00..b02} mapped by
     s9-firmware at /run/ztos-firmware/target/.
  2. Updates three PIL reserved-memory regions to match SM-G9650 (STAR2QLTE
     CHN Rev14) stock TrustZone layout:
       - ipa-fw:  0x8c400000 -> 0x8dae9000 (0x10000)
       - ipa-gsi: 0x8c410000 -> 0x8daf9000 (0x5000)
       - gpu:     0x8c415000 -> 0x8dafe000 (0x2000)
  3. Recomputes the FIT /images/fdt/hash SHA-1 digest.

Usage:
  python3 patch_boot_sm_g9650.py <input-boot.img> <output-boot.img>
"""

import hashlib
import struct
import sys
from pathlib import Path

FDT_MAGIC = 0xD00DFEED
FDT_BEGIN_NODE = 1
FDT_END_NODE = 2
FDT_PROP = 3
FDT_NOP = 4
FDT_END = 9

EXPECTED_INPUT_SHA256 = (
    "ad359593b3659c19b2d41052e6379178917818664fa142002e200bf7f47ec694"
)

MEM_PATCHES = [
    ("ipa-fw@8c400000", 0x8C400000, 0x8DAE9000, 0x10000),
    ("ipa-gsi@8c410000", 0x8C410000, 0x8DAF9000, 0x5000),
    ("gpu@8c415000", 0x8C415000, 0x8DAFE000, 0x2000),
]


def read_cstr(buf: bytes, off: int) -> str:
    end = buf.index(b"\x00", off)
    return buf[off:end].decode("ascii", errors="replace")


def patch_fdt(fdt_bytes: bytes) -> bytes:
    fdt = bytearray(fdt_bytes)
    magic, totalsize, off_struct, off_strings, _, _, _, _, _, sz_struct = (
        struct.unpack(">10I", fdt[:40])
    )
    if magic != FDT_MAGIC:
        raise ValueError(f"Invalid FDT magic: 0x{magic:08x}")

    pos = off_struct
    path: list[str] = []
    mem_patched = 0
    fw_patched = False

    while pos < off_struct + sz_struct:
        prop_start = pos
        tag = struct.unpack(">I", fdt[pos : pos + 4])[0]
        pos += 4
        if tag == FDT_BEGIN_NODE:
            name = read_cstr(fdt, pos)
            pos += (len(name) + 1 + 3) & ~3
            path.append(name)
        elif tag == FDT_END_NODE:
            path.pop()
        elif tag == FDT_PROP:
            plen, nameoff = struct.unpack(">II", fdt[pos : pos + 8])
            pos += 8
            data_pos = pos
            padded_len = (plen + 3) & ~3
            pdata = bytes(fdt[pos : pos + plen])
            pos += padded_len
            pname = read_cstr(fdt, off_strings + nameoff)
            pstr = "/".join(path)

            for node_name, old_addr, new_addr, exp_sz in MEM_PATCHES:
                if (
                    pstr == f"/reserved-memory/{node_name}"
                    and pname == "reg"
                    and plen == 16
                ):
                    cur_addr, cur_sz = struct.unpack(">QQ", pdata)
                    if cur_addr != old_addr or cur_sz != exp_sz:
                        raise ValueError(
                            f"Unexpected {pstr}: 0x{cur_addr:x} (size 0x{cur_sz:x})"
                        )
                    fdt[data_pos : data_pos + 16] = struct.pack(
                        ">QQ", new_addr, cur_sz
                    )
                    mem_patched += 1

            if (
                pstr == "/soc@0/gpu@5000000/zap-shader"
                and pname == "firmware-name"
            ):
                expected = b"qcom/sdm845/Samsung/starqltechn/a630_zap.mbn\x00"
                if pdata != expected:
                    raise ValueError(f"Unexpected firmware-name: {pdata!r}")
                new_bytes = b"a630_zap.mbn\x00"
                new_plen = len(new_bytes)
                new_padded = (new_plen + 3) & ~3
                old_total = 12 + padded_len
                new_total = 12 + new_padded
                nop_bytes = old_total - new_total
                assert nop_bytes > 0 and nop_bytes % 4 == 0
                replacement = (
                    struct.pack(">III", FDT_PROP, new_plen, nameoff)
                    + new_bytes
                    + b"\x00" * (new_padded - new_plen)
                    + struct.pack(">I", FDT_NOP) * (nop_bytes // 4)
                )
                assert len(replacement) == old_total
                fdt[prop_start : prop_start + old_total] = replacement
                fw_patched = True
        elif tag == FDT_NOP:
            pass
        elif tag == FDT_END:
            break
        else:
            raise ValueError(f"Unexpected FDT tag {tag} at 0x{prop_start:x}")

    if mem_patched != len(MEM_PATCHES) or not fw_patched:
        raise RuntimeError(
            f"Patch incomplete: mem_patched={mem_patched}/{len(MEM_PATCHES)}, fw_patched={fw_patched}"
        )

    # Full structural + overlap verification pass
    result = bytes(fdt)
    pos = off_struct
    path = []
    regions = []
    verified_fw = None
    hit_end = False
    while pos < off_struct + sz_struct:
        tag = struct.unpack(">I", result[pos : pos + 4])[0]
        pos += 4
        if tag == FDT_BEGIN_NODE:
            name = read_cstr(result, pos)
            pos += (len(name) + 1 + 3) & ~3
            path.append(name)
        elif tag == FDT_END_NODE:
            path.pop()
        elif tag == FDT_PROP:
            plen, nameoff = struct.unpack(">II", result[pos : pos + 8])
            pos += 8
            pdata = result[pos : pos + plen]
            pos += (plen + 3) & ~3
            pname = read_cstr(result, off_strings + nameoff)
            pstr = "/".join(path)
            if (
                pstr == "/soc@0/gpu@5000000/zap-shader"
                and pname == "firmware-name"
            ):
                verified_fw = pdata
            if (
                pstr.startswith("/reserved-memory/")
                and pname == "reg"
                and plen == 16
            ):
                addr, sz = struct.unpack(">QQ", pdata)
                regions.append((addr, addr + sz, pstr.split("/", 2)[2]))
        elif tag == FDT_NOP:
            pass
        elif tag == FDT_END:
            hit_end = True
            break
        else:
            raise ValueError(f"Verify failed: bad FDT tag {tag}")

    assert hit_end and not path and verified_fw == b"a630_zap.mbn\x00"
    regions.sort()
    for (a1, e1, n1), (a2, e2, n2) in zip(regions, regions[1:]):
        if e1 > a2:
            raise ValueError(
                f"Reserved-memory overlap: {n1} (0x{a1:x}..0x{e1:x}) vs {n2} (0x{a2:x}..0x{e2:x})"
            )

    return result


def patch_boot_image(src_path: Path, dst_path: Path) -> None:
    boot = bytearray(src_path.read_bytes())
    in_sha256 = hashlib.sha256(boot).hexdigest()
    if in_sha256 != EXPECTED_INPUT_SHA256:
        print(
            f"Warning: input SHA-256 ({in_sha256}) differs from Public Preview 1 ({EXPECTED_INPUT_SHA256})",
            file=sys.stderr,
        )

    if boot[:8] != b"ANDROID!":
        raise ValueError("Not an Android boot image")

    k_sz, _, r_sz, _, _, _, _, page_sz, _, _ = struct.unpack("<10I", boot[8:48])
    align = lambda x: ((x + page_sz - 1) // page_sz) * page_sz
    r_off = page_sz + align(k_sz)
    fit = bytearray(boot[r_off : r_off + r_sz])

    magic, _, off_s, off_str, _, _, _, _, _, sz_s = struct.unpack(
        ">10I", fit[:40]
    )
    if magic != FDT_MAGIC:
        raise ValueError(f"Ramdisk slot is not a FIT image (magic=0x{magic:08x})")

    pos = off_s
    path: list[str] = []
    fdt_pos = fdt_len = hash_pos = None
    orig_fdt = None
    while pos < off_s + sz_s:
        tag = struct.unpack(">I", fit[pos : pos + 4])[0]
        pos += 4
        if tag == FDT_BEGIN_NODE:
            name = read_cstr(fit, pos)
            pos += (len(name) + 1 + 3) & ~3
            path.append(name)
        elif tag == FDT_END_NODE:
            path.pop()
        elif tag == FDT_PROP:
            plen, nameoff = struct.unpack(">II", fit[pos : pos + 8])
            pos += 8
            dpos = pos
            pdata = bytes(fit[pos : pos + plen])
            pos += (plen + 3) & ~3
            pname = read_cstr(fit, off_str + nameoff)
            pstr = "/".join(path)
            if pstr == "/images/fdt" and pname == "data":
                fdt_pos, fdt_len, orig_fdt = dpos, plen, pdata
            elif pstr == "/images/fdt/hash" and pname == "value":
                assert plen == 20
                hash_pos = dpos
        elif tag == FDT_END:
            break

    if fdt_pos is None or hash_pos is None or orig_fdt is None:
        raise RuntimeError("Could not locate /images/fdt data and sha1 hash in FIT")

    new_fdt = patch_fdt(orig_fdt)
    assert len(new_fdt) == fdt_len
    new_fdt_sha1 = hashlib.sha1(new_fdt).digest()

    fit[fdt_pos : fdt_pos + fdt_len] = new_fdt
    fit[hash_pos : hash_pos + 20] = new_fdt_sha1
    boot[r_off : r_off + r_sz] = fit

    dst_path.write_bytes(boot)
    print(f"Wrote {dst_path} ({len(boot)} bytes)")
    print(f"  Patched FDT SHA-1: {new_fdt_sha1.hex()}")
    print(f"  Output SHA-256:    {hashlib.sha256(boot).hexdigest()}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(f"Usage: {sys.argv[0]} <DenialBoot-S9.img> <output-g9650-boot.img>")
    patch_boot_image(Path(sys.argv[1]), Path(sys.argv[2]))
