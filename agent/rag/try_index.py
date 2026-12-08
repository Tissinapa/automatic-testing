import sys
import time
from pathlib import Path

from .embedder import SentenceTransformerEmbedder
from .index import ChromaCodeIndex
from .python_adapter import PythonAdapter

root = Path(sys.argv[1]).resolve()
query = sys.argv[2] if len(sys.argv) > 2 else "verify authentication token"

a = PythonAdapter()
chunks = [c for f in a.source_files(root) for c in a.chunk(root, f)]
idx = ChromaCodeIndex(Path(".rag_cache"), root.name, SentenceTransformerEmbedder())

t = time.time()
print(idx.sync(chunks), f"{time.time() - t:.1f}s")
for c in idx.search(query, k=3):
    print("-", c.id, f"(lines {c.start_line}-{c.end_line})")