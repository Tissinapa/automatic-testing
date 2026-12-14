import hashlib
import re
import chromadb
from pathlib import Path
from typing import Protocol
from .embedder import Embedder
from .types import CodeChunk

class CodeIndex(Protocol):
    def sync(self, chunks: list[CodeChunk]) -> dict: ...
    def get(self, chunk_id: str) -> CodeChunk | None: ...
    def search(self, query: str, k: int = 5, include_tests: bool = False) -> list[CodeChunk]: ...

def _hash(c: CodeChunk) -> str:
    return hashlib.sha256(f"{c.path}\n{c.text}".encode()).hexdigest()


def _embed_text(c: CodeChunk) -> str:
    return f"# {c.path} :: {c.name}\n{c.text}"


def _meta(c: CodeChunk) -> dict:
    return {"path": c.path, "language": c.language, "name": c.name, "kind": c.kind,
            "start_line": c.start_line, "end_line": c.end_line, "imports": c.imports,
            "is_test": c.is_test, "hash": _hash(c)}


def _chunk(id_: str, doc: str, m: dict) -> CodeChunk:
    return CodeChunk(id=id_, path=m["path"], language=m["language"], name=m["name"],
                     kind=m["kind"], start_line=m["start_line"], end_line=m["end_line"],
                     text=doc, imports=m["imports"], is_test=m["is_test"])
    
class ChromaCodeIndex:
    def __init__(self, persist_dir: Path, repo_name: str, embedder: Embedder):
        self.embedder = embedder
        client = chromadb.PersistentClient(path=str(persist_dir))
        suffix = hashlib.sha1(embedder.name.encode()).hexdigest()[:8]
        safe = re.sub(r"[^a-zA-Z0-9]", "_", repo_name)[:40].strip("_") or "repo"
        # one collection per (repo, embedding model): vectors from different models can't mix
        self.col = client.get_or_create_collection(
            f"{safe}_{suffix}", metadata={"hnsw:space": "cosine"})
    
    def sync(self, chunks: list[CodeChunk]) -> dict:
        new = {c.id: c for c in chunks}  # dedupes ids (e.g. a function defined twice)
        got = self.col.get(include=["metadatas"])
        existing = {i: m["hash"] for i, m in zip(got["ids"], got["metadatas"])}

        todo = [c for c in new.values() if existing.get(c.id) != _hash(c)]
        gone = [i for i in existing if i not in new]
        if gone:
            self.col.delete(ids=gone)
        for i in range(0, len(todo), 64):
            b = todo[i:i + 64]
            self.col.upsert(
                ids=[c.id for c in b],
                embeddings=self.embedder.embed([_embed_text(c) for c in b]),
                documents=[c.text for c in b],
                metadatas=[_meta(c) for c in b],
            )
        return {"embedded": len(todo), "removed": len(gone),
                "unchanged": len(new) - len(todo)}

    def get(self, chunk_id: str) -> CodeChunk | None:
        r = self.col.get(ids=[chunk_id], include=["documents", "metadatas"])
        if not r["ids"]:
            return None
        return _chunk(r["ids"][0], r["documents"][0], r["metadatas"][0])

    def search(self, query: str, k: int = 5, include_tests: bool = False) -> list[CodeChunk]:
        r = self.col.query(
            query_embeddings=self.embedder.embed([query]), n_results=k,
            where=None if include_tests else {"is_test": False})
        return [_chunk(i, d, m) for i, d, m in
                zip(r["ids"][0], r["documents"][0], r["metadatas"][0])]