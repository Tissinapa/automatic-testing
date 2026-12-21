import json
import re
from agent.rag.context import RepoContext, render
from agent.rag.types import Handler
from langchain_anthropic import ChatAnthropic
from agent.models import AgentState, ApiTestCase, EvaluationResult
from pathlib import Path




PROMPT_PATH = Path(__file__).parent.parent / "prompts" / "white_box_prompt.txt"

COMPONENT_PROMPT_PATH = Path(__file__).parent.parent / "prompts" / "white_box_component_prompt.txt"

ENDPOINT_PROMPT_PATH = Path(__file__).parent.parent / "prompts" / "white_box_endpoint_prompt.txt"
_CTX: dict[str, RepoContext] = {}
_METHODS = {"GET", "POST", "PUT", "DELETE", "PATCH"}


def _get_context(repo_path: str) -> RepoContext:
    if repo_path not in _CTX:
        _CTX[repo_path] = RepoContext.build(Path(repo_path).resolve())
    return _CTX[repo_path]


def _build_endpoint_prompt(h: Handler, code: str, requirements: str | None, known: str) -> str:
    return ENDPOINT_PROMPT_PATH.read_text().format(
        method=h.method, path=h.path, handler_id=h.chunk_id, source_code=code,
        requirements=requirements or "No requirements provided.", known=known)


def _load_findings(raw: str) -> list[dict]:
    try:
        data = json.loads(_extract_json(raw))
    except json.JSONDecodeError as e:
        print(f"Warning: white-box JSON failed: {e}")
        return []
    if isinstance(data, dict):
        data = data.get("findings", [])
    return [f for f in data if isinstance(f, dict)] if isinstance(data, list) else []


def _words(s: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", s.lower()))


def _loc(f: dict) -> str:
    return str(f.get("location", "")).split("::")[-1].strip().lower()


def _same(a: dict, b: dict) -> bool:
    if _loc(a) != _loc(b):
        return False
    wa, wb = _words(a.get("title", "")), _words(b.get("title", ""))
    return bool(wa and wb) and len(wa & wb) / len(wa | wb) >= 0.5


def _dedupe(found: list[tuple[str, str, dict]]) -> list[tuple[str, str, dict]]:
    kept: list[tuple[str, str, dict]] = []
    for item in found:
        if not any(_same(item[2], k[2]) for k in kept):
            kept.append(item)
    return kept


def _to_result(endpoint: str, method: str, f: dict, i: int) -> EvaluationResult:
    tc = ApiTestCase(
        id=f"WB-{i + 1:03d}", endpoint=endpoint, method=method, headers={}, payload=None,
        expected_status=200,
        rationale=f"White-box: {f.get('type', 'issue')} in {f.get('location', '')}")
    return EvaluationResult(
        test_case=tc, status_received=0, passed=False, bug_detected=True,
        verdict=f.get("title", "Issue found"), reasoning=f.get("description", ""),
        severity=f.get("severity"), recommendation=f.get("recommendation"))


async def _analyze_repo(state: AgentState) -> AgentState:
    cfg = state["config"]
    ctx = _get_context(cfg.repo_path)
    llm = ChatAnthropic(model="claude-sonnet-4-6", max_tokens=2000)
    #reqs = state.get("requirements") or "No requirements provided."
    tokens = state["token_usage"]
    found: list[tuple[str, str, dict]] = []
    shared: dict[str, dict[str, object]] = {}   # file -> {chunk id: chunk}
    handler_ids = {h.chunk_id for h in ctx.handlers}
    handler_files = {cid.split("::")[0] for cid in handler_ids}
    

        # 0) plan (free): which shared code does each endpoint use?
    plan = []
    for h in ctx.handlers:
        if h.method not in _METHODS:
            continue
        chunks = ctx.context_for(h)
        plan.append((h, chunks))
        for c in chunks:
            if c.id not in handler_ids:
                shared.setdefault(c.path, {})[c.id] = c

    # 1) component pass first: each shared file once (handler files are covered per endpoint)
    for path, by_id in shared.items():
        if path in handler_files:
            continue
        if tokens >= cfg.token_budget:
            print("Token budget exhausted, remaining shared files skipped")
            break
        print(f"White-box shared {path}: {list(by_id)}")
        prompt = COMPONENT_PROMPT_PATH.read_text().format(
            path=path, source_code=render(list(by_id.values())))
        response = await llm.ainvoke(prompt)
        tokens += _count_tokens(response)
        found += [(path, "GET", f) for f in _load_findings(response.content)]

    known = "\n".join(f"- {f.get('title')} ({f.get('location')})" for _, _, f in found) or "None"

    # 2) per endpoint: findings in the handler itself
    for h, chunks in plan:
        if tokens >= cfg.token_budget:
            print("Token budget exhausted, remaining endpoints skipped")
            break
        print(f"White-box {h.method} {h.path}: {[c.id for c in chunks]}")
        response = await llm.ainvoke(
            _build_endpoint_prompt(h, render(chunks), state.get("requirements"), known))
        tokens += _count_tokens(response)
        found += [(h.path, h.method, f) for f in _load_findings(response.content)]

    found = _dedupe(found)
    results = [_to_result(e, m, f, i) for i, (e, m, f) in enumerate(found)]
    print(f"White-box analysis found {len(results)} issues")
    return {**state, "evaluations": state["evaluations"] + results, "token_usage": tokens}


def _build_prompt(state: AgentState) -> str:
    template = PROMPT_PATH.read_text()
    return template.format(
        source_code = state.get("source_code") or "",
        requirements = state.get("requirements") or "No requirements provided.",
    )
    
def _count_tokens(response) -> int:
    return (
        response.usage_metadata.get("input_tokens",0) +
        response.usage_metadata.get("output_tokens",0)
    )

def _extract_json(raw: str) -> str:
        # Extract json array from llm response
    
    '''
    Created tests looks like this
    ```json
    [
        {
            "id": "TC-001",
            "endpoint": "/tasks",
            "method": "POST",
            ...
        }
    ]
    ```
    '''
    raw = raw.strip()
    if "```json" in raw:
        raw = raw.split("```json")[1].split("```")[0].strip()
    elif "```" in raw:
        raw = raw.split("```")[1].split("```")[0].strip()
    
    # Try object first then array
    obj_start, obj_end = raw.find("{"), raw.rfind("}")
    arr_start, arr_end = raw.find("["), raw.rfind("]")
    
    if obj_start != -1 and obj_end != -1:
        if arr_start != -1 and arr_start < obj_start:
            return raw[arr_start:arr_end+1]
        return raw[obj_start:obj_end+1]
    elif arr_start != -1 and arr_end != -1:
        return raw[arr_start:arr_end+1]
    return raw

def _parse_findings(raw: str) -> list[EvaluationResult]:
    findings = []
    try:
        extracted = _extract_json(raw)
        data=json.loads(_extract_json(raw))
        # Handle both array and object responses
        if isinstance(data, list):
            findings_data = data
        elif isinstance(data, dict):
            findings_data = data.get("findings", [])
        else:
            print(f"Warning: unexpected JSON structure")
            return []
        for i , finding in enumerate(findings_data):
            try:
                tc = ApiTestCase(
                    id=f"WB-{str(i+1).zfill(3)}",
                    endpoint=finding.get("location", "source_code"),
                    method="GET",
                    headers={},
                    payload=None,
                    expected_status=200,
                    rationale=f"White-box: {finding.get('type', 'issue')}"
                )
                findings.append(EvaluationResult(
                        test_case=tc,
                        status_received=0,
                        passed=False,
                        bug_detected=True,
                        verdict=finding.get("title", "Issue found"),
                        reasoning=finding.get("description", ""),
                        severity=finding.get("severity"),
                        recommendation=finding.get("recommendation"),
                )) 
            except Exception as e:
                print(f"Warning: skipping findings: {e}")        
        
    except json.JSONDecodeError as e:
        print(f"Warning: white-box analysis JSON failed: {e}")
    
    return findings

async def white_box_analyzer_node(state: AgentState ) -> AgentState:
    if state["config"].repo_path:
        return await _analyze_repo(state)
    if not state.get("source_code"):
        print("Warning: White-box mode requires source code")
        return state
    if state["token_usage"] >= state["config"].token_budget:
        print(f"Token budget exhausted before white-box analysis")
        return state
    
    llm = ChatAnthropic(model ="claude-sonnet-4-6", max_tokens = 4000)
    response = await llm.ainvoke(_build_prompt(state))
    findings = _parse_findings(response.content)
    
    print(f"White-box analysis found {len(findings)} issues")
    
    return {
        **state,
        "evaluations": state["evaluations"] + findings,
        "token_usage": state["token_usage"] + _count_tokens(response),
    }