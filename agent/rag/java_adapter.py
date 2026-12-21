import os
import re
from pathlib import Path

import tree_sitter_java
from tree_sitter import Language, Parser

from .types import CodeChunk, Handler

SKIP_DIRS = {".git", ".idea", ".gradle", ".mvn", "target", "build", "out",
             "node_modules", "generated-sources", "generated"}
MAPPINGS = {"GetMapping": "GET", "PostMapping": "POST", "PutMapping": "PUT",
            "DeleteMapping": "DELETE", "PatchMapping": "PATCH"}
CONTROLLER_ANNOTATIONS = {"RestController", "Controller"}
FILTER_TYPES = {"Filter", "OncePerRequestFilter", "GenericFilterBean", "HandlerInterceptor"}
TYPE_NODES = {"class_declaration", "interface_declaration", "enum_declaration", "record_declaration"}
# getX() { return x; }   setX(v) { this.x = v; }
ACCESSOR = re.compile(r"^\{\s*(return\s+(this\.)?\w+\s*;|(this\.)?\w+\s*=\s*\w+\s*;)\s*\}$")

_PARSER = Parser(Language(tree_sitter_java.language()))


def _txt(node) -> str:
    return node.text.decode("utf-8", errors="replace")


def _annotations(node) -> list[tuple[str, str]]:
    """(annotation name, argument text) for every annotation in node's modifiers."""
    out = []
    for ch in node.children:
        if ch.type == "modifiers":
            for a in ch.children:
                if a.type in ("annotation", "marker_annotation"):
                    name = a.child_by_field_name("name")
                    args = a.child_by_field_name("arguments")
                    out.append((_txt(name).split(".")[-1] if name else "", _txt(args) if args else ""))
    return out


def _path_of(args: str) -> str:
    """Path from @GetMapping("/x"), @RequestMapping(value = "/x", ...) or @PostMapping(path = {"/x"})."""
    m = re.search(r'\b(?:value|path)\s*=\s*\{?\s*"([^"]*)"', args)
    if m:
        return m.group(1)
    m = re.match(r'\(\s*\{?\s*"([^"]*)"', args)   # positional argument
    return m.group(1) if m else ""


def _types(node, prefix: str = ""):
    """(qualified name, node) for every type declaration under node, nested ones included."""
    for n in node.children:
        if n.type in TYPE_NODES:
            qual = prefix + _txt(n.child_by_field_name("name"))
            yield qual, n
            body = n.child_by_field_name("body")
            if body is not None:
                yield from _types(body, qual + ".")


def _is_accessor(m) -> bool:
    body = m.child_by_field_name("body")
    name = _txt(m.child_by_field_name("name"))
    if (body is None or not name.startswith(("get", "set", "is"))
            or not ACCESSOR.match(_txt(body).strip())):
        return False
    # a mapped method is a handler even if it is one line long
    return not any(a in MAPPINGS or a == "RequestMapping" for a, _ in _annotations(m))


def _members(type_node) -> list[tuple[str, object]]:
    """(name, node) of non-accessor methods; overloads become name, name#2, name#3."""
    body = type_node.child_by_field_name("body")
    if body is None:
        return []
    seen: dict[str, int] = {}
    out = []
    for m in body.children:
        if m.type != "method_declaration" or _is_accessor(m):
            continue
        name = _txt(m.child_by_field_name("name"))
        seen[name] = seen.get(name, 0) + 1
        out.append((name if seen[name] == 1 else f"{name}#{seen[name]}", m))
    return out


def _refs(nodes) -> tuple[str, ...]:
    """Type names, called method names and method references inside nodes."""
    names: list[str] = []
    stack = list(nodes)
    while stack:
        n = stack.pop()
        if n.type == "type_identifier":
            names.append(_txt(n))
        elif n.type == "method_invocation":
            nm = n.child_by_field_name("name")
            if nm is not None:
                names.append(_txt(nm))
        elif n.type == "method_reference":
            ids = [c for c in n.children if c.type == "identifier"]
            if ids:
                names.append(_txt(ids[-1]))
        stack.extend(n.children)
    return tuple(dict.fromkeys(names))


def _class_parts(t) -> list:
    """Fields and constructors of a class: its shape without method bodies."""
    body = t.child_by_field_name("body")
    return [c for c in body.children if c.type in ("field_declaration", "constructor_declaration")]


def _is_filter(t) -> bool:
    heads = [_txt(c) for c in t.children if c.type in ("superclass", "super_interfaces")]
    words = set(re.findall(r"\w+", " ".join(heads)))
    return bool(words & FILTER_TYPES) or any(a == "EnableWebSecurity" for a, _ in _annotations(t))


def _is_test(rel: str) -> bool:
    p = Path(rel)
    return ("test" in p.parts or "tests" in p.parts
            or p.stem.endswith(("Test", "Tests", "IT")))


class JavaAdapter:
    language = "java"

    def source_files(self, root: Path) -> list[Path]:
        out = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            out += [Path(dirpath) / f for f in filenames if f.endswith(".java")]
        return sorted(out)

    def _parse(self, file: Path):
        src = file.read_bytes()
        return src, _PARSER.parse(src)

    def chunk(self, root: Path, file: Path) -> list[CodeChunk]:
        src, tree = self._parse(file)
        rel = file.relative_to(root).as_posix()
        imports = "\n".join(_txt(c) for c in tree.root_node.children if c.type == "import_declaration")
        test = _is_test(rel)
        out: list[CodeChunk] = []

        def emit(qual: str, kind: str, node, text: str, ref_nodes):
            out.append(CodeChunk(
                id=f"{rel}::{qual}", path=rel, language=self.language, name=qual, kind=kind,
                start_line=node.start_point[0] + 1, end_line=node.end_point[0] + 1,
                text=text[:6000], imports=imports, is_test=test, refs=_refs(ref_nodes)))

        for qual, t in _types(tree.root_node):
            if t.type != "class_declaration":        # interfaces, enums, records: one chunk each
                emit(qual, "class", t, _txt(t), [t])
                continue
            body = t.child_by_field_name("body")
            header = src[t.start_byte:body.start_byte].decode("utf-8", errors="replace").rstrip()
            parts = _class_parts(t)
            emit(qual, "class", t,
                 header + " {\n  " + "\n  ".join(_txt(p) for p in parts) + "\n}", parts)
            for name, m in _members(t):
                emit(f"{qual}.{name}", "method", m, _txt(m), [m])
        return out

    def find_handlers(self, root: Path) -> list[Handler]:
        parsed = []
        filter_ids: list[str] = []     # filters/interceptors/security config see every request
        for f in self.source_files(root):
            _, tree = self._parse(f)
            rel = f.relative_to(root).as_posix()
            parsed.append((rel, tree))
            for qual, t in _types(tree.root_node):
                if t.type == "class_declaration" and _is_filter(t):
                    filter_ids.append(f"{rel}::{qual}")
                    filter_ids += [f"{rel}::{qual}.{n}" for n, _ in _members(t)]

        handlers: list[Handler] = []
        for rel, tree in parsed:
            for qual, t in _types(tree.root_node):
                ann = dict(_annotations(t))
                if t.type != "class_declaration" or not (set(ann) & CONTROLLER_ANNOTATIONS):
                    continue
                base = _path_of(ann.get("RequestMapping", ""))
                injected = _refs([c for c in _class_parts(t) if c.type == "field_declaration"])
                for name, m in _members(t):
                    for aname, args in _annotations(m):
                        method = MAPPINGS.get(aname)
                        if aname == "RequestMapping":
                            rm = re.search(r"RequestMethod\.(\w+)", args)
                            method = rm.group(1) if rm else "ANY"   # "ANY" is skipped by the analyzer
                        if method is None:
                            continue
                        sub = _path_of(args)
                        path = (base if base.startswith("/") or not base else "/" + base)
                        path += sub if sub.startswith("/") or not sub else "/" + sub
                        handlers.append(Handler(
                            method=method, path=path or "/", chunk_id=f"{rel}::{qual}.{name}",
                            dependencies=injected + tuple(filter_ids)))
                        break
        return handlers