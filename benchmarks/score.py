import json
import sys
from pathlib import Path

seed_file = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).with_name("seeded_python.json")
print(f"Seeds: {seed_file}\n")
spec = json.loads(seed_file.read_text(encoding="utf-8"))
bugs = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["bugs"]


def text(b: dict) -> str:
    return " ".join(str(b.get(k, "")) for k in ("verdict", "reasoning", "rationale")).lower()


def matches(seed: dict, b: dict) -> bool:
    where = f'{b["method"]} {b["endpoint"]}'
    # endpoints ("GET /tasks") must match exactly; file names match by substring
    if not any(w == where or (not w.split(" ")[0].isupper() and w in where) for w in seed["where"]):
        return False
    t = text(b)
    if not all(k in t for k in seed.get("all", [])):
        return False
    return not seed.get("any") or any(k in t for k in seed["any"])


used, found, missed = set(), [], []
for s in spec:
    if not s.get("active", True):
        continue
    hits = [i for i, b in enumerate(bugs) if matches(s, b)]
    used.update(hits)
    (found if hits else missed).append(s["id"])
    print(f'{s["id"]:4} {"FOUND " if hits else "MISSED"} {s["desc"]}')
    for i in hits:
        print("        <-", bugs[i]["verdict"])

extras = [b for i, b in enumerate(bugs) if i not in used]
print(f"\nRecall: {len(found)}/{len(found) + len(missed)}   missed: {missed}")
print(f"Findings not matching a seeded bug: {len(extras)} of {len(bugs)}")
for b in extras:
    print(f'   {b["method"]} {b["endpoint"]} - {b["verdict"]}')