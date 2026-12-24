"""Searches with customers' patterns in a child process that can be stopped."""

from __future__ import annotations

import json
from collections.abc import Collection
from pathlib import Path

from foundation.infrastructure.children import run_child

CHILD = Path(__file__).with_name("pattern_child.py")
SECONDS = 45
MEMORY_MB = 400


class ChildProcessPatterns:
    async def search(self, pairs: Collection[tuple[str, str]]) -> dict[tuple[str, str], bool | None]:
        if not pairs:
            return {}
        patterns, texts = (list(dict.fromkeys(values)) for values in zip(*pairs, strict=True))
        places = {p: i for i, p in enumerate(patterns)}, {t: i for i, t in enumerate(texts)}
        work = {"patterns": patterns, "texts": texts, "pairs": [(places[0][p], places[1][t]) for p, t in pairs]}
        ended = await run_child(CHILD, data=json.dumps(work).encode(), seconds=SECONDS, memory_mb=MEMORY_MB)
        found = json.loads(ended.output) if ended.code == 0 else [None] * len(pairs)
        return dict(zip(pairs, found, strict=True))
