from dataclasses import dataclass, field
from pathlib import Path

from .index import CodeIndex
from .java_adapter import JavaAdapter
from .python_adapter import PythonAdapter
from .types import CodeChunk, Handler

MAX_CONTEXT_CHARS = 24_000   # ~6k tokens of code per endpoint
MAX_DEPTH = 2                # hops of "function calls function"
MAX_AMBIGUOUS = 3            # a name matching more chunks than this (get, add...) is noise


@dataclass
class RepoContext:
    root: Path
    chunks: dict[str, CodeChunk]
    by_name: dict[str, list[CodeChunk]]
    handlers: list[Handler]
    index: CodeIndex | None = None
    skipped: list[str] = field(default_factory=list)   # files no adapter could parse

    @classmethod
    def build(cls, root: Path, adapters=None, index: CodeIndex | None = None) -> "RepoContext":
        adapters = adapters or [PythonAdapter(), JavaAdapter()]   # languages absent from the repo yield nothing
        chunks: dict[str, CodeChunk] = {}
        handlers: list[Handler] = []
        for adapter in adapters:
            for f in adapter.source_files(root):
                for c in adapter.chunk(root, f):
                    chunks[c.id] = c
            handlers += adapter.find_handlers(root)
        by_name: dict[str, list[CodeChunk]] = {}
        for c in chunks.values():
            if not c.is_test:
                short = c.name.split(".")[-1].split("#")[0]   # "Svc.run#2" -> "run"
                by_name.setdefault(short, []).append(c)
        if index:
            index.sync(list(chunks.values()))
        skipped = [s for a in adapters for s in getattr(a, "skipped", [])]
        return cls(root, chunks, by_name, handlers, index, skipped)

    def _resolve(self, name: str) -> list[CodeChunk]:
        if name in self.chunks:                  # dependencies may be exact chunk ids
            return [self.chunks[name]]
        if "." in name:                          # "crud.create_user": prefer the module named crud
            mod, short = name.rsplit(".", 1)
            found = self.by_name.get(short, [])
            in_mod = [c for c in found if Path(c.path).stem == mod]
            if in_mod:
                return in_mod if len(in_mod) <= MAX_AMBIGUOUS else []
            return found if len(found) == 1 else []   # alias or unknown module: only if unambiguous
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
            for name in chunk.refs:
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