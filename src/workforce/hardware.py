from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass


@dataclass(frozen=True)
class HardwareInfo:
    """Host physical memory and CPUs available to this process, if detectable."""

    memory_bytes: int | None
    cpu_count: int | None


def detect_hardware() -> HardwareInfo:
    memory: int | None = None
    if sys.platform == "darwin":
        try:
            result = subprocess.run(
                ["/usr/sbin/sysctl", "-n", "hw.memsize"], capture_output=True,
                text=True, check=True, timeout=2,
            )
            memory = int(result.stdout.strip())
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    else:
        try:
            memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        except (AttributeError, OSError, ValueError):
            pass
    if memory is not None and memory <= 0:
        memory = None

    try:
        cpus = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        cpus = os.cpu_count()
    return HardwareInfo(memory_bytes=memory, cpu_count=cpus if cpus and cpus > 0 else None)