"""Minimal read-only Valve VPK v2 reader (stdlib). Used to pull Deadlock's own UI
fonts/styles from the user's install for a seamless look (never redistributed).

    python3 tools/vpk.py <pak01_dir.vpk> list [substring]
    python3 tools/vpk.py <pak01_dir.vpk> get <path/in/vpk> <out_file>
"""
import struct
import sys
from pathlib import Path


class VPK:
    def __init__(self, dir_path):
        self.dir_path = Path(dir_path)
        data = self.dir_path.read_bytes()
        sig, ver, tree_size = struct.unpack_from("<III", data, 0)
        if sig != 0x55AA1234:
            raise ValueError("not a VPK")
        self.header = 28 if ver == 2 else 12
        self.tree_end = self.header + tree_size
        self.data = data
        self.entries = {}
        pos = self.header

        def cstr():
            nonlocal pos
            end = data.index(b"\0", pos)
            s = data[pos:end].decode("utf-8", "replace")
            pos = end + 1
            return s
        while True:
            ext = cstr()
            if not ext:
                break
            while True:
                path = cstr()
                if not path:
                    break
                while True:
                    name = cstr()
                    if not name:
                        break
                    crc, pre, arch, off, length, term = struct.unpack_from("<IHHIIH", data, pos)
                    pos += 18
                    preload = data[pos:pos + pre]
                    pos += pre
                    full = (f"{path}/" if path != " " else "") + f"{name}.{ext}"
                    self.entries[full] = (arch, off, length, preload)

    def read(self, name):
        arch, off, length, preload = self.entries[name]
        if length == 0:
            return preload
        if arch == 0x7FFF:
            start = self.tree_end + off
            return preload + self.data[start:start + length]
        pak = self.dir_path.with_name(self.dir_path.name.replace("_dir", f"_{arch:03d}"))
        with open(pak, "rb") as f:
            f.seek(off)
            return preload + f.read(length)


if __name__ == "__main__":
    v = VPK(sys.argv[1])
    if sys.argv[2] == "list":
        sub = sys.argv[3] if len(sys.argv) > 3 else ""
        for k in sorted(v.entries):
            if sub in k:
                print(k)
    elif sys.argv[2] == "get":
        Path(sys.argv[4]).write_bytes(v.read(sys.argv[3]))
