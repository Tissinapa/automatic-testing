from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

@dataclass(frozen=True)
class CodeChunk:
    id: str 
    path: str
    language: str
    name: str
    kind: str
    start_line: int
    end_line: int
    text: str
    imports: str = "" # file level imports, used as context later
    is_test: bool = False
    refs: tuple[str, ...] = ()
    
@dataclass(frozen=True)
class Handler:
    method: str
    path: str
    chunk_id: str
    dependencies: tuple[str, ...] = () # names found in Depends()
    
class LanguageAdapter(Protocol):
    language: str
    
    def source_files(self, root: Path) -> list[Path]: ...
    def chunk(self, root: Path) -> list[CodeChunk]: ...
    def find_handlers(self, root: Path) -> list[Handler]: ...
    