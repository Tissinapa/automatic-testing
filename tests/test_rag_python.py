import textwrap
from pathlib import Path

from agent.rag.context import RepoContext
from agent.rag.python_adapter import PythonAdapter


def _write(root: Path, rel: str, src: str):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(src))


def _repo(root: Path) -> Path:
    _write(root, "app/auth.py", """
        SECRET = "x"
        def verify(token: str = ""):
            return token == SECRET
    """)
    _write(root, "app/routers/tasks.py", """
        from fastapi import APIRouter, Depends
        from app.auth import verify
        router = APIRouter(prefix="/tasks")
        @router.get("/{task_id}", dependencies=[Depends(verify)])
        def get_task(task_id: int):
            return {}
    """)
    _write(root, "app/main.py", """
        from fastapi import FastAPI
        from app.routers import tasks
        app = FastAPI()
        app.include_router(tasks.router, prefix="/api")
    """)
    return root


def test_routes_prefixes_and_decorator_dependencies(tmp_path):
    handlers = PythonAdapter().find_handlers(_repo(tmp_path))
    assert [(h.method, h.path) for h in handlers] == [("GET", "/api/tasks/{task_id}")]
    assert handlers[0].dependencies == ("verify",)


def test_context_includes_dependency_and_module_constants(tmp_path):
    ctx = RepoContext.build(_repo(tmp_path))
    ids = {c.id for c in ctx.context_for(ctx.handlers[0])}
    assert "app/auth.py::verify" in ids
    assert "app/auth.py::<module>" in ids 
def test_annotated_alias_dependency_is_followed(tmp_path):
    _write(tmp_path, "app/deps.py", """
        from typing import Annotated
        from fastapi import Depends
        def get_current_user(): ...
        CurrentUser = Annotated[object, Depends(get_current_user)]
    """)
    _write(tmp_path, "app/routes.py", """
        from fastapi import APIRouter
        from app.deps import CurrentUser
        router = APIRouter()
        @router.get("/me")
        def me(user: CurrentUser):
            return user
    """)
    ctx = RepoContext.build(tmp_path)
    ids = {c.id for c in ctx.context_for(ctx.handlers[0])}
    assert "app/deps.py::CurrentUser" in ids
    assert "app/deps.py::get_current_user" in ids# SECRET lives here