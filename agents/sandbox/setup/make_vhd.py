"""Turns Debian's cloud image (a .tar.xz holding disk.raw) into a fixed VHD, which Hyper-V can convert. The image is checked
against Debian's SHA512SUMS first; nothing is unpacked if it doesn't match. (Both come from Debian over HTTPS, so this
catches a damaged or mixed-up download, not a compromised Debian server.)
    python make_vhd.py debian-13-generic-amd64.tar.xz SHA512SUMS out.vhd"""
import hashlib, os, struct, sys, tarfile, time, uuid

MIB = 1024 * 1024


def footer(size):
    sectors = size // 512   # the geometry rule from Microsoft's VHD specification
    total = min(sectors, 65535 * 16 * 255)
    if total >= 65535 * 16 * 63:
        spt, heads, cth = 255, 16, total // 255
    else:
        spt = 17; cth = total // spt; heads = max(4, (cth + 1023) // 1024)
        if cth >= heads * 1024 or heads > 16:
            spt, heads = 31, 16; cth = total // spt
        if cth >= heads * 1024:
            spt, heads = 63, 16; cth = total // spt
    f = struct.pack(">8sIIQI4sI4sQQHBBI", b"conectix", 2, 0x00010000, 0xFFFFFFFFFFFFFFFF, int(time.time()) - 946684800, b"py  ", 0x000A0000, b"Wi2k",
                    size, size, cth // heads, heads, spt, 2)
    rest = uuid.uuid4().bytes + b"\0" * 428
    check = ~sum(f + b"\0\0\0\0" + rest) & 0xFFFFFFFF
    return f + struct.pack(">I", check) + rest


def verify(image, sums):
    name = os.path.basename(image)
    with open(sums, encoding="ascii") as f:
        want = [p[0] for p in (line.split() for line in f) if len(p) == 2 and p[1].lstrip("*") == name]
    h = hashlib.sha512()
    with open(image, "rb") as f:
        while b := f.read(MIB):
            h.update(b)
    if len(want) != 1 or h.hexdigest() != want[0].lower():
        sys.exit(f"{name} doesn't match SHA512SUMS; nothing was unpacked")


def convert(image, out):
    with tarfile.open(image, "r:xz") as t, open(out, "xb") as o:
        for m in t:
            if m.isfile() and os.path.basename(m.name) == "disk.raw":
                src = t.extractfile(m); n = 0
                while b := src.read(4 * MIB):
                    o.write(b); n += len(b)
                pad = -n % MIB
                o.write(b"\0" * pad); o.write(footer(n + pad))
                return n + pad
    os.remove(out)
    sys.exit("there's no disk.raw in that image")


if __name__ == "__main__":
    verify(sys.argv[1], sys.argv[2])
    print(f"checksum matches; wrote {convert(sys.argv[1], sys.argv[3]) // MIB} MiB")
