import textwrap
from pathlib import Path

from agent.rag.context import RepoContext
from agent.rag.java_adapter import JavaAdapter


def _write(root: Path, rel: str, src: str):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(src))


def _repo(root: Path) -> Path:
    _write(root, "src/main/java/app/TaskController.java", """
        package app;
        import org.springframework.web.bind.annotation.*;

        @RestController
        @RequestMapping("/tasks")
        public class TaskController {
            private final TaskRepository repo;
            public TaskController(TaskRepository repo) { this.repo = repo; }

            @GetMapping("/{id}")
            public Task get(@PathVariable Long id) { return repo.findById(id); }

            @PostMapping
            public Task create(@RequestBody TaskCreate req) { return helper(req); }

            @RequestMapping(value = "/all", method = RequestMethod.GET)
            public String all() { return "x"; }

            private Task helper(TaskCreate req) { return null; }
            public String getName() { return name; }
        }
    """)
    _write(root, "src/main/java/app/TaskRepository.java", """
        package app;
        public interface TaskRepository {}
    """)
    _write(root, "src/main/java/app/TaskCreate.java", """
        package app;
        public class TaskCreate { private String title; public String getTitle() { return title; } }
    """)
    _write(root, "src/main/java/app/AuthFilter.java", """
        package app;
        import jakarta.servlet.Filter;
        public class AuthFilter implements Filter {
            private static final String TOKEN = "t";
            public void doFilter() { }
        }
    """)
    return root


def test_routes_join_class_and_method_paths(tmp_path):
    handlers = JavaAdapter().find_handlers(_repo(tmp_path))
    assert sorted((h.method, h.path) for h in handlers) == [
        ("GET", "/tasks/all"), ("GET", "/tasks/{id}"), ("POST", "/tasks")]


def test_accessors_are_not_chunks_but_one_line_handlers_are(tmp_path):
    f = _repo(tmp_path) / "src/main/java/app/TaskController.java"
    chunks = {c.name for c in JavaAdapter().chunk(tmp_path, f)}
    assert "TaskController.get" in chunks          # one-line body, but mapped
    assert "TaskController.getName" not in chunks  # plain getter
    assert "TaskController.helper" in chunks


def test_context_has_filter_helper_and_injected_type(tmp_path):
    ctx = RepoContext.build(_repo(tmp_path))
    h = next(h for h in ctx.handlers if h.method == "POST")
    ids = {c.id.split("::")[1] for c in ctx.context_for(h)}
    assert {"AuthFilter", "AuthFilter.doFilter", "TaskController.helper",
            "TaskRepository", "TaskCreate"} <= ids