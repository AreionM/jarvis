"""Summarise a Windows crash dump without a debugger: exception, faulting thread's likely call chain
(return addresses on its stack that land in a loaded module), and the same for every other thread.
Prints only module names, offsets and versions: no memory contents.

Run: uv run --with minidump python crashstack.py <path to .dmp>
"""

import ntpath
import struct
import sys

from minidump.minidumpfile import MinidumpFile
from minidump.streams.ContextStream import CONTEXT

NOISE = {"ntdll.dll", "kernelbase.dll", "kernel32.dll", "ucrtbase.dll", "vcruntime140.dll", "msvcp140.dll"}


def version(mod):
    try:
        vi = mod.versioninfo
        ms, ls = vi.dwFileVersionMS, vi.dwFileVersionLS
        return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
    except Exception:
        return "?"


def main(path):
    md = MinidumpFile.parse(path)
    reader = md.get_reader()
    mods = sorted(((m.baseaddress, m.endaddress, ntpath.basename(m.name), m) for m in md.modules.modules))

    def where(addr):
        for lo, hi, name, _ in mods:
            if lo <= addr < hi:
                return name, addr - lo
        return None

    def read(addr, size):
        try:
            br = reader.get_buffered_reader()
            br.move(addr)
            return br.read(size)
        except Exception:
            return b""

    def scan(lo, hi, limit):
        """Module hits among the qwords of [lo, hi), in stack order (innermost first)."""
        hits = []
        data = read(lo, hi - lo)
        if not data:  # read what we can in pages
            data = b"".join(read(a, 0x1000) or b"\0" * 0x1000 for a in range(lo, hi, 0x1000))
        for i in range(0, len(data) - 7, 8):
            (q,) = struct.unpack_from("<Q", data, i)
            w = where(q)
            if w:
                hits.append(w)
                if len(hits) >= limit:
                    break
        return hits

    print(f"Dump: {ntpath.basename(path)}  full memory: {reader.is_fulldump}")
    print("\n== Modules (non-system, with versions) ==")
    for lo, hi, name, m in mods:
        print(f"  {name:40s} {version(m):18s} 0x{lo:x}-0x{hi:x}")

    stacks = {t.ThreadId: t for t in md.threads.threads}
    fault_tid = None
    if md.exception:
        for rec in md.exception.exception_records:
            er = rec.ExceptionRecord
            fault_tid = rec.ThreadId
            print("\n== Exception ==")
            print(f"  thread 0x{rec.ThreadId:x} ({rec.ThreadId})  code {er.ExceptionCode_raw:#x}  at {er.ExceptionAddress:#x} "
                  f"{where(er.ExceptionAddress)}")
            print("  params:", [hex(p) for p in er.ExceptionInformation[: er.NumberParameters]])
            try:
                md.file_handle.seek(rec.ThreadContext.Rva)
                ctx = CONTEXT.parse(md.file_handle)
                print(f"  rip {ctx.Rip:#x} {where(ctx.Rip)}  rsp {ctx.Rsp:#x}")
                t = stacks.get(rec.ThreadId)
                top = (t.Stack.StartOfMemoryRange + t.Stack.DataSize) if t else ctx.Rsp + 0x10000
                print("\n== Faulting thread: return addresses on its stack, innermost first ==")
                for name, off in scan(ctx.Rsp, min(top, ctx.Rsp + 0x40000), 120):
                    print(f"  {name}+0x{off:x}")
            except Exception as e:
                print("  (couldn't read the exception context:", e, ")")

    print("\n== Every thread: first non-system modules on its stack ==")
    for t in md.threads.threads:
        try:
            rsp = t.ContextObject.Rsp
            top = t.Stack.StartOfMemoryRange + t.Stack.DataSize
            hits = scan(rsp, min(top, rsp + 0x40000), 400)
        except Exception as e:
            print(f"  thread {t.ThreadId}: ({e})")
            continue
        names = []
        for name, off in hits:
            if name.lower() in NOISE:
                continue
            label = f"{name}+0x{off:x}"
            if not names or not names[-1].startswith(name + "+"):
                names.append(label)
            if len(names) >= 10:
                break
        mark = "  <== FAULT" if t.ThreadId == fault_tid else ""
        print(f"  thread {t.ThreadId}{mark}: {' > '.join(names) or '(only system modules)'}")


if __name__ == "__main__":
    main(sys.argv[1])
