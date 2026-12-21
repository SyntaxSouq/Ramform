"""Platform adapter seam.

An adapter's job is to turn OS-specific text/binary into a :class:`Snapshot`. The
parsing half is pure and fixture-testable from any machine; only ``capture()`` touches
the OS. Keeping that line sharp is what makes Windows and macOS code reviewable from a
Linux box.

Two members are optional extensions rather than part of the contract, both because Linux
taught us that the expensive read is the per-process one:

- ``prime()`` — do the slow per-process work now instead of spreading it over ticks. A
  one-shot ``ramform snapshot`` calls it so the board is measured rather than estimated;
  adapters whose detail read is cheaper than a frame can omit it entirely.
- ``cost`` — a record of what the last tick spent, which the Technical view publishes.

Callers must read both with ``getattr``, so an adapter is never forced to grow methods it
does not need.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ramform.model import Cap, Snapshot


@runtime_checkable
class MemorySource(Protocol):
    """Reads the current memory state for one platform."""

    name: str
    capabilities: frozenset[Cap]

    def capture(self) -> Snapshot:
        """Return an immutable snapshot. Must not raise on a healthy system."""
        ...


def caps(*items: Cap) -> frozenset[Cap]:
    return frozenset(items)
