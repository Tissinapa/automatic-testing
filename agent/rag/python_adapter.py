import ast
import os
import textwrap
from pathlib import Path

from .types import CodeChunk, Handler

SKIP_DIRS = {".git", ".venv", "venv", "env", "node_modules", "__pycache__",
             "build", "dist", ".tox", "site-packages", ".mypy_cache"}
HTTP_METHODS = {"get", "post", "put", "delete", "patch", "options", "head"}
FUNC_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef)


def _str(node) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _kw(call: ast.Call, name: str):
    for k in call.keywords:
        if k.arg == name:
            return k.value
    return None

def _depends_in(node) -> list[str]:
    """Names inside every Depends(...) call under node."""
    names = []
    for n in ast.walk(node):
        if (isinstance(n, ast.Call) and n.args
                and getattr(n.func, "id", getattr(n.func, "attr", "")) == "Depends"):
            a = n.args[0]
            names.append(a.id if isinstance(a, ast.Name) else getattr(a, "attr", ""))
    return [x for x in names if x]


def _is_test(rel: str) -> bool:
    p = Path(rel)
    return "tests" in p.parts or p.name.startswith("test_") or p.name.endswith("_test.py")

def _references(text: str) -> tuple[str, ...]:
    """Names a chunk refers to: every loaded name (types, functions) and called attributes."""
    try:
        tree = ast.parse(textwrap.dedent(text))
    except SyntaxError:
        return ()
    names = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
            names.append(n.id)
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
            names.append(n.func.attr)
    return tuple(dict.fromkeys(names))
class PythonAdapter:
    language = "python"

    def source_files(self, root: Path) -> list[Path]:
        out = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]  # prune, don't walk
            out += [Path(dirpath) / f for f in filenames if f.endswith(".py")]
        return sorted(out)

    def chunk(self, root: Path, file: Path) -> list[CodeChunk]:
        src = file.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(src)
        except SyntaxError:
            return []
        rel = file.relative_to(root).as_posix()
        lines = src.splitlines()
        imports = "\n".join(
            ast.get_source_segment(src, n) or ""
            for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))
        )
        chunks: list[CodeChunk] = []

        def emit(qual: str, kind: str, start: int, end: int, text: str):
            text = text[:6000]
            chunks.append(CodeChunk(
                id=f"{rel}::{qual}", path=rel, language=self.language, name=qual,
                kind=kind, start_line=start, end_line=end, text=text,
                imports=imports, is_test=_is_test(rel), refs=_references(text),
            ))

        def seg(n) -> str:
            return "\n".join(lines[n.lineno - 1:n.end_lineno])

        def add_func(node, qual: str, kind: str):
            start = min([node.lineno] + [d.lineno for d in node.decorator_list])
            emit(qual, kind, start, node.end_lineno, "\n".join(lines[start - 1:node.end_lineno]))

        for node in tree.body:
            if isinstance(node, FUNC_TYPES):
                add_func(node, node.name, "function")
            elif isinstance(node, ast.ClassDef):
                for sub in node.body:
                    if isinstance(sub, FUNC_TYPES):
                        add_func(sub, f"{node.name}.{sub.name}", "method")
                # fields only (schemas, ORM columns); methods are separate chunks
                fields = [n for n in node.body if not isinstance(n, FUNC_TYPES)]
                if fields:
                    emit(node.name, "class", node.lineno, node.end_lineno,
                         lines[node.lineno - 1] + "\n" + "\n".join(seg(n) for n in fields))

        # constants, router/app setup, config: one chunk per file
        mod = [n for n in tree.body
               if not isinstance(n, (ast.Import, ast.ImportFrom, ast.ClassDef) + FUNC_TYPES)]
        if mod:
            emit("<module>", "module", mod[0].lineno, mod[-1].end_lineno,
                 "\n".join(seg(n) for n in mod))

        # module-level aliases and singletons, so a name like CurrentUser can be followed:
        #   CurrentUser = Annotated[User, Depends(get_current_user)]   settings = Settings()
        for n in tree.body:
            if (isinstance(n, ast.Assign) and len(n.targets) == 1
                    and isinstance(n.targets[0], ast.Name) and not isinstance(n.value, ast.Constant)):
                emit(n.targets[0].id, "variable", n.lineno, n.end_lineno, seg(n))
            elif (isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)
                    and n.value is not None and not isinstance(n.value, ast.Constant)):
                emit(n.target.id, "variable", n.lineno, n.end_lineno, seg(n))
        return chunks

    def find_handlers(self, root: Path) -> list[Handler]:
        routers: dict[tuple[str, str], str] = {}   # (module, var) -> own prefix
        includes: dict[tuple[str, str], str] = {}  # (module, var) -> include prefix
        raw: list[tuple[tuple[str, str], str, str, str, tuple[str, ...]]] = []

        for file in self.source_files(root):
            try:
                tree = ast.parse(file.read_text(encoding="utf-8", errors="replace"))
            except SyntaxError:
                continue
            stem = file.stem
            rel = file.relative_to(root).as_posix()

            # alias -> (module, original name) for "from x.y import router as r"
            from_alias: dict[str, tuple[str, str]] = {}
            mod_alias: dict[str, str] = {}
            for n in ast.walk(tree):
                if isinstance(n, ast.ImportFrom) and n.module:
                    for a in n.names:
                        from_alias[a.asname or a.name] = (n.module.split(".")[-1], a.name)
                elif isinstance(n, ast.Import):
                    for a in n.names:
                        mod_alias[a.asname or a.name.split(".")[-1]] = a.name.split(".")[-1]

            def resolve(expr) -> tuple[str, str] | None:
                if isinstance(expr, ast.Name):
                    return from_alias.get(expr.id, (stem, expr.id))
                if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
                    return (mod_alias.get(expr.value.id, expr.value.id), expr.attr)
                return None

            for n in ast.walk(tree):
                # router = APIRouter(prefix="/x")
                if (isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                        and isinstance(n.value.func, (ast.Name, ast.Attribute))):
                    fname = n.value.func.id if isinstance(n.value.func, ast.Name) else n.value.func.attr
                    if fname in ("APIRouter", "FastAPI") and isinstance(n.targets[0], ast.Name):
                        routers[(stem, n.targets[0].id)] = _str(_kw(n.value, "prefix")) or ""
                # app.include_router(x.router, prefix="/y")
                if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                        and n.func.attr == "include_router" and n.args):
                    key = resolve(n.args[0])
                    if key:
                        includes[key] = _str(_kw(n, "prefix")) or ""

            for node in ast.walk(tree):
                if not isinstance(node, FUNC_TYPES):
                    continue
                for dec in node.decorator_list:
                    if (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
                            and dec.func.attr in HTTP_METHODS
                            and isinstance(dec.func.value, ast.Name) and dec.args):
                        path = _str(dec.args[0])
                        if path is None:
                            continue
                        
                        extra = _kw(dec, "dependencies")
                        deps = tuple(dict.fromkeys(
                            self._depends(node) + tuple(_depends_in(extra) if extra else [])
                        ))
                        raw.append(((stem, dec.func.value.id), dec.func.attr.upper(),
                                    path, f"{rel}::{node.name}", deps))

        return [
            Handler(method=m, path=includes.get(key, "") + routers.get(key, "") + p,
                    chunk_id=cid, dependencies=deps)
            for key, m, p, cid, deps in raw
        ]

    @staticmethod
    def _depends(fn) -> tuple[str, ...]:
        return tuple(_depends_in(fn.args))