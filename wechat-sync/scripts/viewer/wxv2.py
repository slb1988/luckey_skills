#!/usr/bin/env python3
"""Minimal offline parser/decoder for WeChat V2 image .dat files (macOS).

Design rules (per task boundaries):
- Never prints, logs, or persists key material. Keys exist only in memory.
- Pure local computation; no network, no keychain, no process inspection.
- Every structural claim is validated against real bytes; synthetic fixtures
  are built and round-tripped before any real file is trusted.

Supported V2 layout (other layouts must fail closed):

  [0:6]   signature  07 08 56 32 08 07  ("\x07\x08V2\x08\x07")
  [6:10]  aes_size   uint32 LE          (observed: always 1024)
  [10:14] xor_size   uint32 LE          (capped at 0x100000 = 1 MiB)
  [14]    flag       uint8              (observed: always 0x01)
  [15 : 15+A]        AES-128-ECB region (A = aes_size + 16, see below)
  [15+A : N-xor]     middle plaintext (may be empty)
  [N-xor : N]        single-byte XOR region

AES region detail: ciphertext length is aes_size + 16. The final 16 bytes
are identical across all observed files, consistent with a PKCS#7 full
padding block (16 x 0x10) encrypted under the same ECB key. Decrypting the
whole region and removing PKCS#7 padding yields exactly aes_size bytes of
plaintext. This is verified on real files by the strict image validators.
"""
from __future__ import annotations

import hashlib
import struct
import zlib
from dataclasses import dataclass

V2_SIG = b"\x07\x08V2\x08\x07"
HDR_LEN = 15
XOR_CAP = 0x100000  # 1 MiB, observed in the wild (supported tail limit)


class V2FormatError(ValueError):
    pass


@dataclass
class V2Layout:
    size: int
    aes_size: int
    xor_size: int
    flag: int
    aes_ct_start: int
    aes_ct_end: int      # exclusive; includes the +16 padding block
    mid_start: int
    mid_end: int         # exclusive
    xor_start: int
    xor_end: int         # exclusive, == size


def parse_layout(data: bytes) -> V2Layout:
    n = len(data)
    if n < HDR_LEN + 16:
        raise V2FormatError(f"too small: {n}")
    if data[:6] != V2_SIG:
        raise V2FormatError(f"bad signature: {data[:6].hex()}")
    aes_size, xor_size = struct.unpack_from("<II", data, 6)
    flag = data[14]
    if flag != 1 or xor_size > XOR_CAP:
        raise V2FormatError('Unsupported V2 flag/tail layout')
    if aes_size == 0 or aes_size % 16 != 0:
        raise V2FormatError(f"unexpected aes_size {aes_size}")
    aes_ct_start = HDR_LEN
    aes_ct_end = aes_ct_start + aes_size + 16  # +16 = PKCS#7 block
    xor_start = n - xor_size if xor_size else n
    mid_start, mid_end = aes_ct_end, xor_start
    if aes_ct_end > n or xor_start < aes_ct_end:
        raise V2FormatError(
            f"regions overlap: n={n} aes_ct_end={aes_ct_end} xor_start={xor_start}")
    return V2Layout(n, aes_size, xor_size, flag,
                    aes_ct_start, aes_ct_end, mid_start, mid_end,
                    xor_start, n)


def decrypt_v2(data: bytes, aes_key: bytes, xor_key: int) -> bytes:
    """Decode a V2 .dat payload to the plaintext image bytes."""
    from Crypto.Cipher import AES  # local import: stdlib-only for parse paths

    lay = parse_layout(data)
    ct = data[lay.aes_ct_start:lay.aes_ct_end]
    pt = AES.new(aes_key, AES.MODE_ECB).decrypt(ct)
    pad = pt[-1]
    if not (1 <= pad <= 16) or pt[-pad:] != bytes([pad]) * pad:
        raise V2FormatError(f"PKCS#7 unpad failed (pad={pad})")
    head = pt[:-pad]
    if len(head) != lay.aes_size:
        raise V2FormatError(f"head length {len(head)} != aes_size {lay.aes_size}")
    mid = data[lay.mid_start:lay.mid_end]
    if lay.xor_size:
        tail = bytes(b ^ xor_key for b in data[lay.xor_start:lay.xor_end])
    else:
        tail = b""
    return head + mid + tail


# ---------------------------------------------------------------------------
# strict validators (no external deps)
# ---------------------------------------------------------------------------

def sniff_image(b: bytes) -> str:
    if b.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if b.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if b.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if b.startswith(b"RIFF") and b[8:12] == b"WEBP":
        return "webp"
    if len(b) > 12 and b[4:8] == b"ftyp":
        return "heic-like"
    return "unknown"


def validate_jpeg(buf: bytes) -> dict:
    """Walk JPEG marker structure; report integrity. Strict but tolerant of
    trailing bytes after EOI (reported, not fatal)."""
    if not buf.startswith(b"\xff\xd8"):
        return {"ok": False, "reason": "no SOI"}
    i, n = 2, len(buf)
    info = {"ok": False, "markers": 0, "sos": 0, "eoi": False,
            "width": None, "height": None, "restart_bad": 0}
    while i < n:
        if buf[i] != 0xFF:
            # inside scan data this is handled below; here it's an error
            return {**info, "reason": f"expected marker at {i:#x}, got {buf[i]:#04x}"}
        while i < n and buf[i] == 0xFF:
            i += 1
        if i >= n:
            break
        m = buf[i]; i += 1
        if m == 0x00 or m == 0x01 or 0xD0 <= m <= 0xD8:
            continue  # stuffed/standalone
        if m == 0xD9:
            info["eoi"] = True
            info["ok"] = True
            info["trailing"] = n - i
            return info
        if i + 2 > n:
            return {**info, "reason": "truncated marker length"}
        seg = (buf[i] << 8) | buf[i + 1]
        if seg < 2 or i + seg > n:
            return {**info, "reason": f"bad segment length at {i-2:#x}"}
        if m == 0xDA:  # SOS: scan until next real marker
            info["sos"] += 1
            j = i + seg
            rst_expected = 0
            while j < n - 1:
                if buf[j] == 0xFF and buf[j + 1] != 0x00:
                    b2 = buf[j + 1]
                    if 0xD0 <= b2 <= 0xD7:
                        if b2 - 0xD0 != rst_expected % 8:
                            info["restart_bad"] += 1
                        rst_expected += 1
                        j += 2
                        continue
                    break
                j += 1
            i = j
            continue
        if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            info["height"] = (buf[i + 3] << 8) | buf[i + 4]
            info["width"] = (buf[i + 5] << 8) | buf[i + 6]
        info["markers"] += 1
        i += seg
    return {**info, "reason": "no EOI found"}


def validate_png(buf: bytes) -> dict:
    if not buf.startswith(b"\x89PNG\r\n\x1a\n"):
        return {"ok": False, "reason": "no PNG signature"}
    i, n = 8, len(buf)
    info = {"ok": False, "chunks": 0, "idat": 0, "crc_bad": [],
            "width": None, "height": None}
    seen_iend = False
    while i + 8 <= n:
        ln = int.from_bytes(buf[i:i + 4], "big")
        typ = buf[i + 4:i + 8]
        if i + 12 + ln > n:
            return {**info, "reason": f"chunk overruns at {i:#x}"}
        crc_got = int.from_bytes(buf[i + 8 + ln:i + 12 + ln], "big")
        crc_want = zlib.crc32(buf[i + 4:i + 8 + ln]) & 0xFFFFFFFF
        if crc_got != crc_want:
            info["crc_bad"].append(typ.decode("latin1", "replace"))
        if typ == b"IHDR":
            info["width"] = int.from_bytes(buf[i + 8:i + 12], "big")
            info["height"] = int.from_bytes(buf[i + 12:i + 16], "big")
        if typ == b"IDAT":
            info["idat"] += 1
        info["chunks"] += 1
        i += 12 + ln
        if typ == b"IEND":
            seen_iend = True
            break
    info["ok"] = seen_iend and not info["crc_bad"]
    info["trailing"] = n - i
    if not seen_iend:
        info["reason"] = "no IEND"
    return info


def validate_image(buf: bytes) -> dict:
    kind = sniff_image(buf)
    if kind == "jpeg":
        return {"format": "jpeg", **validate_jpeg(buf)}
    if kind == "png":
        return {"format": "png", **validate_png(buf)}
    return {"format": kind, "ok": False, "reason": "validator not implemented"}


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()
