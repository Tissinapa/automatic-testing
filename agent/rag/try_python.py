import sys
from pathlib import Path
from .python_adapter import PythonAdapter

root = Path(sys.argv[1]).resolve()
a = PythonAdapter()
chunks = {c.id: c for f in a.source_files(root) for c in a.chunk(root, f)}
for h in a.find_handlers(root):
    print(h.method, h.path, "->", h.chunk_id, h.dependencies,
          "" if h.chunk_id in chunks else "  !! NO CHUNK")