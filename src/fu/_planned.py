"""How unbuilt functionality says so.

A function that is planned but not built raises ``NotImplementedError`` naming the
roadmap milestone that delivers it. It never returns a zero, an empty frame or any
other plausible-looking default: a silently wrong number is the worst failure this
package can have (CLAUDE.md).
"""

from __future__ import annotations

from typing import NoReturn


def planned(milestone: str, what: str) -> NoReturn:
    """Raise ``NotImplementedError`` for ``what``, delivered in ``milestone``."""
    raise NotImplementedError(
        f"{what} is not built yet: it is delivered in milestone {milestone} (see ROADMAP.md)."
    )
