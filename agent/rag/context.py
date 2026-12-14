import ast
import textwrap
from dataclasses import dataclass
from pathlib import Path

from .index import CodeIndex
from .python_adapter import PythonAdapter
from .types import CodeChunk, Handler


MAX_CONTEXT_CHARS = 24_000   # ~6k tokens of code per endpoint
MAX_DEPTH = 2                # hops of "function calls function"
MAX_AMBIGUOUS = 3            # a name matching more chunks than this (get, add...) is noise

def _called_names(chunk: CodeChunk) -> list[str]:
    try:
        tree = ast.parse(textwrap.dedent(chunk.text))
    except SyntaxError:
        return []
    names = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
            names.append(n.id)
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
            names.append(n.func.attr)
    return list(dict.fromkeys(names))


@dataclass
class RepoContext:
    root: Path
    chunks: dict[str, CodeChunk]
    by_name: dict[str, list[CodeChunk]]
    handlers: list[Handler]
    index: CodeIndex | None = None

    @classmethod
    def build(cls, root: Path, adapter=None, index: CodeIndex | None = None) -> "RepoContext":
        adapter = adapter or PythonAdapter()
        chunks: dict[str, CodeChunk] = {}
        for f in adapter.source_files(root):
            for c in adapter.chunk(root, f):
                chunks[c.id] = c
        by_name: dict[str, list[CodeChunk]] = {}
        for c in chunks.values():
            if not c.is_test:
                by_name.setdefault(c.name.split(".")[-1], []).append(c)
        if index:
            index.sync(list(chunks.values()))
        return cls(root, chunks, by_name, adapter.find_handlers(root), index)

    def _resolve(self, name: str) -> list[CodeChunk]:
        found = self.by_name.get(name, [])
        return found if 0 < len(found) <= MAX_AMBIGUOUS else []

    def context_for(self, h: Handler, max_chars: int = MAX_CONTEXT_CHARS) -> list[CodeChunk]:
        root_chunk = self.chunks.get(h.chunk_id)
        if root_chunk is None:
            return []
        selected: dict[str, CodeChunk] = {root_chunk.id: root_chunk}
        used = len(root_chunk.text)
        queue: list[tuple[CodeChunk, int]] = [(root_chunk, 0)]

        def add(c: CodeChunk, depth: int):
            nonlocal used
            if c.id in selected or used + len(c.text) > max_chars:
                return
            selected[c.id] = c
            used += len(c.text)
            queue.append((c, depth))

        for dep in h.dependencies:           # auth/db dependencies come first
            for c in self._resolve(dep):
                add(c, 0)

        while queue:
            chunk, depth = queue.pop(0)
            if depth >= MAX_DEPTH:
                continue
            for name in _called_names(chunk):
                for c in self._resolve(name):
                    add(c, depth + 1)
        
        for c in list(selected.values()):
            m = self.chunks.get(f"{c.path}::<module>")
            if m:
                add(m, MAX_DEPTH)   # depth MAX_DEPTH: included but not expanded
                
        return list(selected.values())


def render(chunks: list[CodeChunk]) -> str:
    return "\n\n".join(
        f"### {c.path}:{c.start_line}-{c.end_line} ({c.name})\n{c.text}" for c in chunks)
    