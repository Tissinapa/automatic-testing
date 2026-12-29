import sys
from collections import Counter
from pathlib import Path

from .context import RepoContext

root = Path(sys.argv[1]).resolve()
if not root.is_dir():
    sys.exit(f"Not a folder: {root}")

ctx = RepoContext.build(root)
if ctx.skipped:
    print(f"# WARNING: {len(ctx.skipped)} files could not be parsed: {ctx.skipped[:5]}")
    
langs = Counter(c.language for c in ctx.chunks.values())
print(f"# {root}: {len(ctx.chunks)} chunks {dict(langs)}, {len(ctx.handlers)} handlers")
for h in ctx.handlers:
    chunks = ctx.context_for(h)
    print(f"{h.method} {h.path}  ({sum(len(c.text) for c in chunks)} chars)")
    for c in chunks:
        print("    ", c.id)