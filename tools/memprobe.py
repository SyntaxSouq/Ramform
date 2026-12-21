"""Probe: establish which /proc/meminfo counters nest inside which others.

Empirical basis for the bucket formula in ramform.platform.linux. Run against a
live system; the conclusions are recorded as fixtures under tests/fixtures/.
"""

import os
import sys


def read_meminfo(path="/proc/meminfo"):
    out = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            key, _, val = line.partition(":")
            parts = val.split()
            if parts and parts[0].isdigit():
                out[key] = int(parts[0])
    return out


def read_vmstat(path="/proc/vmstat"):
    out = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            key, _, val = line.partition(" ")
            val = val.strip()
            if val.isdigit():
                out[key] = int(val)
    return out


def main():
    mi = read_meminfo()
    vs = read_vmstat()
    kb = os.sysconf("SC_PAGE_SIZE") // 1024

    def g(*names):
        for n in names:
            if n in vs:
                return vs[n] * kb
        return 0

    total = mi["MemTotal"]
    print(f"MemTotal       {total}")
    rows = [
        ("free", g("nr_free_pages"), mi["MemFree"]),
        ("anon", g("nr_anon_pages"), mi["AnonPages"]),
        ("file_pages", g("nr_file_pages"), mi["Cached"]),
        ("shmem", g("nr_shmem"), mi["Shmem"]),
        ("slab_reclaim", g("slab_reclaimable", "nr_slab_reclaimable"), mi["SReclaimable"]),
        ("slab_unreclaim", g("slab_unreclaimable", "nr_slab_unreclaimable"), mi["SUnreclaim"]),
        ("kernel_stack", g("kernel_stack"), mi["KernelStack"]),
        ("page_tables", g("page_table_pages"), mi["PageTables"]),
        ("unevictable", g("nr_unevictable"), mi.get("Unevictable", 0)),
        ("bounce", g("nr_bounce"), 0),
        ("shadow", g("nr_shadow"), 0),
        ("zonefs", g("nr_zonefs"), 0),
    ]
    for name, vmstat_val, meminfo_val in rows:
        delta = vmstat_val - meminfo_val
        print(f"  {name:14} vmstat={vmstat_val:>9}  meminfo={meminfo_val:>9}  d={delta:>8}")

    cached_plus_buffers = mi["Cached"] + mi["Buffers"]
    print(f"\nnr_file_pages  {g('nr_file_pages')}")
    print(f"Cached         {mi['Cached']}")
    print(f"Cached+Buffers {cached_plus_buffers}")
    file_pages = g("nr_file_pages")
    nested = abs(file_pages - cached_plus_buffers) < abs(file_pages - mi["Cached"])
    print(f"  -> Buffers nested in Cached? {nested}")
    print(f"  -> Shmem nested in Cached?  {mi['Cached'] >= mi['Shmem'] and g('nr_shmem') > 0}")

    explicit = [
        ("AnonPages", mi["AnonPages"]),
        ("Cached", mi["Cached"]),
        ("Buffers", mi["Buffers"]),
        ("SReclaimable", mi["SReclaimable"]),
        ("SUnreclaim", mi["SUnreclaim"]),
        ("KernelStack", mi["KernelStack"]),
        ("PageTables", mi["PageTables"]),
        ("Percpu", mi["Percpu"]),
        ("VmallocUsed", mi["VmallocUsed"]),
        ("MemFree", mi["MemFree"]),
    ]
    used = sum(v for _, v in explicit)
    print(f"\nexplicit sum {used}  residual {total - used} kB ({(total - used) * 100 / total:.2f}%)")
    for name, val in explicit:
        print(f"    {name:14}{val:>10}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
