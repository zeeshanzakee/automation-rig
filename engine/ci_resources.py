"""Bounded resource observations for CI scheduling, not a performance promise."""
from __future__ import annotations
import os
from pathlib import Path
import platform
import re
import subprocess

GIB=1024**3

def _sysctl(key):
    return int(subprocess.check_output(["sysctl","-n",key],text=True,timeout=5).strip())

def observe():
    system=platform.system()
    cpu=os.cpu_count()
    try:
        cpu=min(cpu or 1,len(os.sched_getaffinity(0)))
    except (AttributeError,OSError):pass
    available=total=None
    source="unavailable"
    try:
        if system=="Linux":
            rows={k:int(v.split()[0])*1024 for k,v in (line.split(":",1) for line in Path("/proc/meminfo").read_text().splitlines()) if v.strip().split() and v.strip().split()[0].isdigit()}
            available,total=rows.get("MemAvailable"),rows.get("MemTotal")
            source="linux_meminfo"
            # Respect cgroup v2 constraints when exposed (not assume host RAM).
            cg=Path("/sys/fs/cgroup")
            try:
                quota,period=(cg/"cpu.max").read_text().split()
                if quota!="max":cpu=min(cpu or 1,max(1,int(quota)//int(period)))
            except (OSError,ValueError,ZeroDivisionError):pass
            try:
                limit=(cg/"memory.max").read_text().strip()
                if limit!="max":
                    cap=int(limit);remaining=max(0,cap-int((cg/"memory.current").read_text()))
                    available=min(available,remaining) if available is not None else remaining
                    total=min(total,cap) if total is not None else cap
                    source="linux_meminfo_cgroup"
            except (OSError,ValueError):pass
        elif system=="Darwin":
            total=_sysctl("hw.memsize")
            out=subprocess.check_output(["vm_stat"],text=True,timeout=5)
            page=int(re.search(r"page size of (\d+) bytes",out).group(1))
            values={k:int(v) for k,v in re.findall(r"^Pages ([^:]+):\s+(\d+)\.",out,re.M)}
            available=min(total,page*sum(values.get(k,0) for k in ("free","inactive","speculative")))
            source="macos_vm_stat_reclaimable_estimate"
    except (OSError,ValueError,AttributeError,subprocess.SubprocessError):pass
    try: load=round(os.getloadavg()[0],2)
    except (AttributeError,OSError):load=None
    return {"logical_cpu_capacity":cpu,"memory_total_bytes":total,"memory_available_bytes":available,"memory_source":source,"load_average_1m":load}

def choose_workers(observed,maximum=5):
    if type(maximum) is not int or not 1<=maximum<=5:raise ValueError("invalid_worker_ceiling")
    cpu=observed.get("logical_cpu_capacity")
    memory=observed.get("memory_available_bytes")
    cpu_limit=max(1,cpu) if type(cpu) is int else 1
    # 1 GiB reserve and 1.5 GiB per subprocess; heuristic, not a sandbox limit.
    memory_limit=max(1,int((memory-GIB)//(1.5*GIB))) if type(memory) is int else 1
    return min(maximum,cpu_limit,memory_limit)
