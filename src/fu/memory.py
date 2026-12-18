"""Giving freed memory back to the system (fu#45).

A run allocates and frees panels of a few hundred megabytes per monthly chunk, from two
allocators: Arrow's (the reads) and the C library's (numpy and Python). Left at their
defaults, both keep what they free:

- Arrow's default pool (mimalloc or jemalloc in the wheels) holds freed pages for its
  own later use, so memory a read released is not available to numpy.
- glibc raises its threshold for serving an allocation by ``mmap`` each time a large
  block is freed (up to 32 MB), so the next chunk's panels come from the heap, which
  fragments and is not returned to the system.

On the synthetic fixture shaped like the warehouse's reads this kept about 0.9 GB that
nothing used, and the resident memory grew from one chunk to the next: the host's
February run was killed at its cap after January's had finished
(docs/performance-budgets.md, fu#45). :func:`configure` puts Arrow on the system
allocator and fixes glibc's threshold, so a freed panel goes back at once;
:func:`release` trims what the heap still holds after a chunk. Neither changes a
computed value. An operator can still choose otherwise: ``ARROW_DEFAULT_MEMORY_POOL``
and ``MALLOC_MMAP_THRESHOLD_`` in the environment are left as set.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
from typing import Any

#: glibc's ``mallopt`` parameter number for the mmap threshold (``malloc.h``).
_M_MMAP_THRESHOLD = -3

#: Allocations from this size up are served by ``mmap`` and returned when freed:
#: glibc's own starting value, held fixed instead of growing.
MMAP_THRESHOLD = 128 * 1024

_libc: Any = None


def _c_library() -> Any:
    """glibc, or None where it is not the C library (``mallopt`` is glibc's)."""
    global _libc
    if _libc is None:
        name = ctypes.util.find_library("c")
        try:
            lib: Any = ctypes.CDLL(name or "libc.so.6")
            if not (hasattr(lib, "mallopt") and hasattr(lib, "malloc_trim")):
                lib = False
        except (OSError, AttributeError):
            lib = False
        _libc = lib
    return _libc or None


def configure() -> dict[str, Any]:
    """Return freed memory promptly from here on; what was set, for a log."""
    import pyarrow as pa

    done: dict[str, Any] = {}
    if "ARROW_DEFAULT_MEMORY_POOL" not in os.environ:
        if pa.default_memory_pool().backend_name != "system":
            pa.set_memory_pool(pa.system_memory_pool())
        done["arrow_pool"] = "system"
    libc = _c_library()
    if (
        libc is not None
        and "MALLOC_MMAP_THRESHOLD_" not in os.environ
        and libc.mallopt(_M_MMAP_THRESHOLD, MMAP_THRESHOLD) == 1
    ):
        done["mmap_threshold"] = MMAP_THRESHOLD
    return done


def release() -> None:
    """Give the heap's free memory back to the system (after a chunk)."""
    libc = _c_library()
    if libc is not None:
        libc.malloc_trim(0)
