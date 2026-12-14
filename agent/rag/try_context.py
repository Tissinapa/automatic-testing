import sys
from pathlib import Path

from .context import RepoContext

ctx = RepoContext.build(Path(sys.argv[1]).resolve())
for h in ctx.handlers:
    chunks = ctx.context_for(h)
    print(f"{h.method} {h.path}  ({sum(len(c.text) for c in chunks)} chars)")
    for c in chunks:
        print("    ", c.id)