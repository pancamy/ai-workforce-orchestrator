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


@dataclass(frozen=True)
class ResourceRecommendation:
    """Conservative starting points, not guarantees of available memory or performance."""

    context_tokens: int
    num_threads: int


def recommend_resources(hardware: HardwareInfo) -> ResourceRecommendation:
    """Use physical RAM as a coarse hint; unknown resources get the smallest defaults."""
    gib = 1024 ** 3
    memory = hardware.memory_bytes
    if memory is not None and memory >= 16 * gib:
        context = 8192
    elif memory is not None and memory >= 8 * gib:
        context = 4096
    else:
        context = 2048
    cpus = hardware.cpu_count
    threads = min(4, cpus) if cpus is not None and cpus > 0 else 1
    return ResourceRecommendation(context_tokens=context, num_threads=threads)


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