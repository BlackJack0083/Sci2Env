"""What node3 asks a model for, what each request may show it, and how each reply is checked.

Four requests, each with its own materials (the isolation of DualTrackSynthesizer):

  environment  env_requirements.md only                         -> Python version, exact package versions
  track_a      statement, method (solution.md), input files     -> solution/node3_solve.py
               never the criteria, reference values or examples
  track_b      statement, criteria (verification.md), reference files, the expert's examples
               never the solution                               -> tests/node3_checks.py (pytest + WEIGHTS)
  examples     statement, criteria, reference files             -> tests/examples/node3_<id>/..., and what
               never the solution, never the grader                each one earns (tests/node3_examples.json)

The grader and the examples are two independent readings of the same criteria: fixture_check runs one
against the other, and a reward that differs is a finding. Code a model wrote is checked here as text
(``ast``); it runs only inside the sandbox, never in node3's own process.

``ask`` is the one way to a backend: an answer a verified earlier run left in the task directory is used
again (so a second run changes nothing and costs nothing); a reply that fails its check is sent back
once with the reasons; after that it is a GenerationError, which becomes a ticket for the project team.
"""

from __future__ import annotations

import ast
import hashlib
import json
import posixpath
import re
from collections.abc import Callable
from pathlib import Path

from node3.agents import AgentBackend, AgentRequest, AgentResponse, OutputScopeError, ReplyError
from node3.pipeline.names import CHECKS, EXAMPLES, EXAMPLES_DIR, MANIFEST, SOLVER
from node3.schemas import GateReport, TaskSpecIR

AUTHOR_SECTION = re.compile(r"(?im)^## Author Information.*?(?=^##|\Z)", re.S)
ID = re.compile(r"[a-z0-9][a-z0-9_]{0,39}")
TEST = re.compile(r"test_[A-Za-z0-9_]+", re.ASCII)
PIN = re.compile(r"\d+(?:\.\d+){1,3}")
Check = Callable[[AgentResponse], "list[str]"]


class GenerationError(Exception):
    """The model answered, twice, with something node3 cannot use."""

    def __init__(self, role: str, problems: list[str]):
        super().__init__(f"{role}: " + "; ".join(problems))
        self.role, self.problems = role, problems


# ------------------------------------------------------------------ materials
def _statement(ir: TaskSpecIR) -> str:
    return AUTHOR_SECTION.sub("", ir.deliverables.instruction_md).strip()  # who wrote it is no part of the task


def _head(path: Path, lines: int = 12, chars: int = 1500) -> str:
    """The first lines of a text file; for anything else, what it is."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read(chars * 4)
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return f"(not text, {path.stat().st_size} bytes)"
    except OSError as exc:
        return f"(cannot be read: {exc})"
    return "\n".join(text.splitlines()[:lines])[:chars]


def _files(src: Path, ir: TaskSpecIR, visibility: str, whole: bool, limit: int = 12) -> list[dict]:
    """The files a container holds for this visibility, at their paths there. Inputs: the first lines.
    Reference files: all of the text, up to a size (the grader needs the values)."""
    from node3.pipeline.spec_compiler import iter_files  # spec_compiler imports this module

    out = []
    for d in ir.environment.data:
        base = src / d.source
        if d.visibility != visibility or not base.exists():
            continue
        for f in [base] if base.is_file() else iter_files(base):
            rel = "" if base.is_file() else f.relative_to(base).as_posix()
            entry = {"path": posixpath.join(d.target, rel) if rel else d.target, "bytes": f.stat().st_size}
            if len(out) < limit:
                entry["content" if whole else "first_lines"] = _head(f, 400, 8000) if whole else _head(f)
            out.append(entry)
    return out


def _software(base_image: str, pip: dict[str, str]) -> dict:
    return {"image": base_image, "python_packages": [f"{k}=={v}" for k, v in sorted(pip.items())] or "standard library only"}


def _hand_in(ir: TaskSpecIR) -> list[str]:
    return [a.path for a in ir.deliverables.artifacts]


# ------------------------------------------------------------------ the four requests
ENVIRONMENT_TASK = """\
An expert described, in free text, the software a scientific computing task needs. List what has to be installed.

Reply with one DATA block: {"pip": {"<name on PyPI, lower case>": "<exact version>"}, "apt": ["<Debian package>"]}

Rules:
- "pip": every Python package the text names, and no other. The version: the one the text gives; if it gives \
none, a stable release that you are certain exists on PyPI and has wheels for the Python version the text names \
(not the newest if you are unsure of it).
- "apt": Debian packages for the system software the text names (compilers, libraries), names only. Nothing the \
text does not name.
- Python itself, the operating system, CPU, GPU, memory and network are not packages: leave them out.
"""

SOLVER_TASK = """\
Write the reference solution of a scientific computing task: one Python program that does the task from the \
input files and writes what the task asks to be handed in.

You get the task statement as a solver sees it, the expert's description of the method, the input files \
(with the first lines of each text file) and the software that is installed.

Rules:
- Write exactly one file, {solver}. It is started as `python3 node3_solve.py` in the directory {workdir}; \
the input files are at the paths listed (the statement may name them relative to {workdir}). It must write: {hand_in}.
- Follow the expert's method. Where the statement and the method differ, the statement decides.
- Compute every result from the input files. Never write a result into the program as a number, also when the \
method text quotes one: those numbers are what the expert got, for a reader to compare with.
- Hand in exactly what the statement asks for: file name, keys or columns, order, units. Numbers as plain \
numbers (no NaN, no Infinity). What the statement asks for "for human readers" may be a short text field.
- Only the Python standard library and the packages listed under "software". No network. No randomness without \
a fixed seed: every run must write the same bytes.
- If an input is missing or the computation fails, end with a non-zero exit status and say why on stderr.
- Plain Python that also parses on Python 3.10, at most about 300 lines. A scientist will read it.
"""

GRADER_TASK = """\
Write the grader of a scientific computing task: one pytest file that checks what a solver handed in against \
the expert's acceptance criteria.

You get the task statement, the acceptance criteria, the reference files that exist in the grading container \
(if any) and the paths of the hand-in.

Rules:
- Write exactly one file, {checks}.
- One test function for each scoring item of the criteria, named test_<what_it_checks> (letters, digits, \
underscores). A scoring item is the smallest thing the criteria give points for: three values that get \
0.15 points each are three functions.
- At module level, WEIGHTS = {{"test_...": points, ...}}: a literal dict with one entry per test function and \
nothing else, holding the points the criteria give to that item. If the criteria give no points (all or \
nothing), give every function the same weight. The weights must add up to 1: if the criteria's points add up to \
something else, divide by their total.
- Take tolerances, reference values and rules from the criteria exactly as they are written. Do not tighten, \
loosen, round or add any. Where a reference file holds a value the criteria also quote, read the file.
- A test fails when its item is missing, is not a number where one is asked, is NaN or infinite, or is outside \
the tolerance. A malformed or missing hand-in makes tests fail; it must not break the import of the file. So: \
no reading of the hand-in at module level; a helper function that each test calls. One item being wrong must \
not make another item fail.
- No parametrize, no classes, no fixtures, no skip, no xfail, no decorators on the tests. Only the standard \
library, pytest and the packages listed under "software".
- The grader runs in its own container without network: the hand-in at the paths below, the files of tests/ \
under /tests. It sees no input data and nothing of any solution.
- Assertion messages name the item and say what is wrong with it; they do not print the reference value.
- Plain Python that also parses on Python 3.10.
"""

EXAMPLES_TASK = """\
Write example hand-ins for testing the grader of a scientific computing task. An example is what some solver \
might hand in, together with the points the expert's acceptance criteria give it.

You get the task statement, the acceptance criteria, the reference files (if any) and the names of the files a \
solver hands in.

Write 5 to 8 examples that together try every scoring item of the criteria:
1. if the criteria or the reference files give the reference values: one hand-in with exactly these values \
(full score);
2. one where a single scoring item is right and everything else is missing;
3. for every kind of scoring item, one where only that kind is wrong;
4. one with a value just inside its tolerance (half the tolerance away) and one with a value just outside \
(one and a half times the tolerance away);
5. one malformed hand-in that the criteria give nothing (text where numbers belong, the wrong structure).
Do not write an empty file or leave the hand-in out: both are tried separately.

For each example, go through the criteria item by item and list every scoring item it earns, with its points \
exactly as the criteria give them. Items that are wrong, missing or malformed earn nothing and are not listed.

Files:
- {examples_dir}/node3_<id>/<file name of the hand-in>, for each example and each file handed in \
(id: lower-case letters, digits, underscores);
- {examples}: {{"full_score": <the total of all points the criteria give>, "examples": [{{"id": "<id>", \
"note": "<one line: what is right, what is wrong>", "earned": [{{"item": "<scoring item>", "points": <number>}}]}}]}}
"""


def environment_request(env_text: str) -> AgentRequest:
    return AgentRequest(role="environment", task=ENVIRONMENT_TASK, context={"the expert's text (env_requirements.md)": env_text})


def solver_request(ir: TaskSpecIR, src: Path) -> AgentRequest:
    env = ir.environment
    return AgentRequest(
        role="track_a", allowed_outputs=[SOLVER],
        task=SOLVER_TASK.format(solver=SOLVER, workdir=env.workdir, hand_in=", ".join(_hand_in(ir))),
        context={"task statement (instruction.md)": _statement(ir),
                 "the expert's method (solution/solution.md)": ir.reference_solution.method_md.strip(),
                 "input files": _files(src, ir, "agent", whole=False),
                 "software": _software(env.base_image, env.pip)})


def _criteria(ir: TaskSpecIR, src: Path) -> dict:
    path = src / "tests" / "verification.md"
    text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ir.acceptance.verification_md
    return {"task statement (instruction.md)": _statement(ir),
            "acceptance criteria (tests/verification.md)": text.strip(),
            "reference files in the grading container": _files(src, ir, "verifier", whole=True) or "none",
            "hand-in": _hand_in(ir)}


def grader_request(ir: TaskSpecIR, src: Path) -> AgentRequest:
    examples = [{"path": "/" + f.path, "the expert expects": f.expect, "note": f.note,
                 "content": _head(src / f.path, 60, 2000) if (src / f.path).is_file() else "(a folder)"}
                for f in ir.acceptance.fixtures if f.path]
    context = {**_criteria(ir, src), "software": _software(ir.environment.base_image, ir.environment.verifier.pip)}
    if examples:
        context["the expert's examples"] = examples
    return AgentRequest(role="track_b", task=GRADER_TASK.format(checks=CHECKS), context=context, allowed_outputs=[CHECKS])


def examples_request(ir: TaskSpecIR, src: Path) -> AgentRequest:
    return AgentRequest(role="examples", task=EXAMPLES_TASK.format(examples=EXAMPLES, examples_dir=EXAMPLES_DIR),
                        context=_criteria(ir, src), allowed_outputs=[EXAMPLES, f"{EXAMPLES_DIR}/node3_*/*"])


# ------------------------------------------------------------------ checks of a reply
def check_environment(env_text: str) -> Check:
    squeezed = re.sub(r"[\s_\-]", "", env_text.lower())

    def check(resp: AgentResponse) -> list[str]:
        pip, apt = resp.data.get("pip", {}), resp.data.get("apt", [])
        if not isinstance(pip, dict) or not isinstance(apt, list):
            return ['the DATA block must be {"pip": {name: version}, "apt": [names]}']
        out = [f"pip {name}: {version!r} is not an exact version like 1.2.3" for name, version in pip.items()
               if not isinstance(version, str) or not PIN.fullmatch(version)]
        for name in [*pip, *apt]:
            if not isinstance(name, str) or re.sub(r"[\s_\-]", "", name.lower()) not in squeezed:
                out.append(f"{name!r} is not named in the text: list only what the text names")
        return out

    return check


def _tree(source: str, rel: str) -> tuple[ast.Module | None, list[str]]:
    try:
        return ast.parse(source), []
    except SyntaxError as exc:
        return None, [f"{rel} is not valid Python: line {exc.lineno}: {exc.msg}"]


def quoted_results(method_md: str, statement: str) -> list[str]:
    """Numbers of five or more significant digits that the method text quotes and the statement does not:
    what the expert got, not what the program is given."""
    found = []
    for number in re.findall(r"(?<![\w.])\d+\.\d+(?![\w.]*\d)", method_md):
        if len(number.replace(".", "").lstrip("0")) >= 5 and number not in statement and number not in found:
            found.append(number)
    return found


def check_solver(ir: TaskSpecIR) -> Check:
    results = quoted_results(ir.reference_solution.method_md, ir.deliverables.instruction_md)

    def check(resp: AgentResponse) -> list[str]:
        if set(resp.files) != {SOLVER}:
            return [f"the reply must hold exactly one file, {SOLVER} (it holds: {', '.join(sorted(resp.files)) or 'none'})"]
        tree, out = _tree(resp.files[SOLVER], SOLVER)
        if tree is None:
            return out
        literals = {repr(n.value) for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, float)}
        for number in results:
            if repr(float(number)) in literals:
                out.append(f"the program contains {number}, a result the method text quotes: compute it from the inputs")
        if "/tests" in resp.files[SOLVER] or "/solution" in resp.files[SOLVER]:
            out.append("the program names /tests or /solution: a solver has neither")
        return out

    return check


def read_weights(source: str) -> dict[str, float]:
    """WEIGHTS of a generated grader, read as a literal (the file is never imported). ValueError says what is wrong."""
    tree, problems = _tree(source, CHECKS)
    if tree is None:
        raise ValueError(problems[0])
    assigned = [n.value for n in tree.body if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "WEIGHTS" for t in n.targets)]
    if len(assigned) != 1:
        raise ValueError("WEIGHTS must be assigned exactly once, at module level")
    try:
        weights = ast.literal_eval(assigned[0])
    except ValueError:
        raise ValueError("WEIGHTS must be a literal dict: names in quotes, plain numbers") from None
    if not isinstance(weights, dict) or not weights or not all(
            isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool) for k, v in weights.items()):
        raise ValueError('WEIGHTS must be a dict like {"test_name": 0.25}')
    tests = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test")]
    names = [n.name for n in tests]
    if sorted(names) != sorted(weights) or len(set(names)) != len(names):
        raise ValueError(f"WEIGHTS must have exactly one entry per test function: functions {sorted(names)}, "
                         f"WEIGHTS {sorted(weights)}")
    bad = [n for n in names if not TEST.fullmatch(n)]
    if bad:
        raise ValueError(f"test names take letters, digits and underscores: {bad}")
    if any(n.decorator_list for n in tests) or any(isinstance(n, ast.ClassDef) and n.name.startswith("Test") for n in tree.body):
        raise ValueError("no decorators on the tests and no test classes")
    if min(weights.values()) < 0.001 or abs(sum(weights.values()) - 1.0) > 1e-6:
        raise ValueError(f"every weight must be at least 0.001 and the weights must add up to 1 (they add up to "
                         f"{sum(weights.values()):.6g})")
    return {k: float(v) for k, v in weights.items()}


def check_grader(resp: AgentResponse) -> list[str]:
    if set(resp.files) != {CHECKS}:
        return [f"the reply must hold exactly one file, {CHECKS} (it holds: {', '.join(sorted(resp.files)) or 'none'})"]
    try:
        read_weights(resp.files[CHECKS])
    except ValueError as exc:
        return [str(exc)]
    return ["the grader names /solution: it never sees a solution"] if "/solution" in resp.files[CHECKS] else []


def read_examples(text: str) -> list[dict]:
    """The examples of tests/node3_examples.json with the reward each one earns. ValueError says what is wrong."""
    try:
        index = json.loads(text)
        full, rows = float(index["full_score"]), index["examples"]
        out = []
        for row in rows:
            points = [float(e["points"]) for e in row.get("earned", [])]
            out.append({"id": str(row["id"]), "note": " ".join(str(row.get("note", "")).split())[:200],
                        "earned": [{"item": str(e["item"])[:120], "points": float(e["points"])} for e in row.get("earned", [])],
                        "reward": 1.0 if abs(sum(points) - full) < 1e-9 else round(sum(points) / full, 6) if full else -1.0,
                        "negative_points": any(p < 0 for p in points)})
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"{EXAMPLES} does not have the form asked for ({type(exc).__name__}: {exc})") from None
    if not full > 0:
        raise ValueError("full_score must be the positive total of all points the criteria give")
    return out


def normal_examples(text: str) -> str:
    """The index as node3 keeps it: what the model wrote, plus the reward of each example."""
    rows = [{k: e[k] for k in ("id", "reward", "note", "earned")} for e in read_examples(text)]
    return json.dumps({"format": "node3-examples/v1", "full_score": float(json.loads(text)["full_score"]), "examples": rows},
                      indent=2, ensure_ascii=False) + "\n"


def check_examples(ir: TaskSpecIR) -> Check:
    names = {a.path.rsplit("/", 1)[-1] for a in ir.deliverables.artifacts}

    def check(resp: AgentResponse) -> list[str]:
        if EXAMPLES not in resp.files:
            return [f"the reply holds no {EXAMPLES}"]
        try:
            rows = read_examples(resp.files[EXAMPLES])
        except ValueError as exc:
            return [str(exc)]
        out, ids = [], [r["id"] for r in rows]
        folders = {f.split("/")[2] for f in resp.files if f != EXAMPLES}
        if len(rows) < 3:
            out.append("at least three examples are needed")
        if len(set(ids)) != len(ids) or not all(ID.fullmatch(i) for i in ids):
            out.append("example ids must be unique and take lower-case letters, digits and underscores")
        if folders != {f"node3_{i}" for i in ids}:
            out.append(f"every example needs its files under {EXAMPLES_DIR}/node3_<id>/, and nothing else may be there "
                       f"(ids {sorted(ids)}, folders {sorted(folders)})")
        other = sorted(f for f in resp.files if f != EXAMPLES and f.rsplit("/", 1)[-1] not in names)
        if other:
            out.append(f"example files must be named like the hand-in ({', '.join(sorted(names))}): {', '.join(other[:4])}")
        for r in rows:
            if r["negative_points"] or not 0.0 <= r["reward"] <= 1.0:
                out.append(f"example {r['id']}: its points add up to more than full_score, or are negative")
        if rows and all(r["reward"] == 1.0 for r in rows):
            out.append("every example earns the full score: hand-ins that are partly or wholly wrong are needed")
        return out

    return check


# ------------------------------------------------------------------ asking
def request_key(request: AgentRequest) -> str:
    text = json.dumps([request.role, request.task, request.context], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def recall(src: Path | None, request: AgentRequest) -> AgentResponse | None:
    """The answer to this very request that an earlier run left in the task directory: only a verified run
    writes there. Its files must still be as node3 wrote them."""
    if src is None:
        return None
    try:
        manifest = json.loads((src / MANIFEST).read_text(encoding="utf-8"))
        entry = manifest["answers"][request_key(request)]
        files = {}
        for rel in entry["files"]:
            raw = (src / rel).read_bytes()
            if hashlib.sha256(raw).hexdigest() != manifest["generated"][rel]:
                return None
            files[rel] = raw.decode("utf-8")
        return AgentResponse(files=files, data=entry.get("data", {}), notes="from the task directory")
    except (OSError, ValueError, KeyError, TypeError):
        return None


def again(request: AgentRequest, files: dict[str, str], problems: list[str], why: str) -> AgentRequest:
    """The same request with the last answer and what is wrong with it."""
    context = dict(request.context)
    if files:
        context["your last answer"] = "\n\n".join(f"<<<FILE {rel}>>>\n{text.rstrip()}\n<<<END>>>" for rel, text in sorted(files.items()))
    context["what is wrong with it"] = "\n".join(f"- {p}" for p in problems)
    return request.model_copy(update={"context": context, "task": request.task.rstrip() + "\n\n" + why})


REJECTED = ("This is a second attempt: your last answer could not be used, for the reasons given at the end. "
            "Answer again, in full.")
FAILED = ("This is a further attempt: your last answer was run and did not hold, as described at the end. Find the "
          "cause, correct it, and send every file again in full. If you check and find that your answer was "
          "right, send it again unchanged.")


def ask(backend: AgentBackend, request: AgentRequest, check: Check, answers: dict, src: Path | None = None,
        first: AgentRequest | None = None) -> AgentResponse:
    """One checked answer. ``answers`` collects what was used, under the key of the first request (``first``,
    when ``request`` is already a further attempt), for the manifest."""
    key = request_key(first or request)
    known = recall(src, request)
    if known is not None and not check(known):
        answers[key] = {"role": request.role, "files": sorted(known.files), "data": known.data}
        return known
    current, problems = request, []
    for _ in range(2):
        try:
            response = backend.run(current)
            problems = check(response)
        except (OutputScopeError, ReplyError) as exc:
            response, problems = AgentResponse(), [str(exc)]
        if not problems:
            answers[key] = {"role": request.role, "files": sorted(response.files), "data": response.data}
            return response
        current = again(request, response.files, problems, REJECTED)
    raise GenerationError(request.role, problems)


# ------------------------------------------------------------------ what the gates say about generated files
def generated(ir: TaskSpecIR) -> dict[str, bool]:
    acc = ir.acceptance
    return {"track_a": ir.reference_solution.generated, "track_b": bool(acc.script and acc.script.generated),
            "examples": acc.examples_generated}


def feedback(rep: GateReport, ir: TaskSpecIR) -> dict[str, list[str]]:
    """Per role, what went wrong with the file a model wrote, in words that keep the isolation: the solution
    writer learns which checks failed, never a reference value; the example writer never sees the grader."""
    made, out = generated(ir), {}

    def tell(role: str, line: str) -> None:
        if made[role]:
            out.setdefault(role, []).append(line)

    gates = {g.gate: g for g in rep.gates}
    for f in gates["static_check"].findings if "static_check" in gates else []:
        if f.level == "FAIL" and f.path.endswith((SOLVER, CHECKS)):
            tell("track_a" if f.path.endswith(SOLVER) else "track_b", f"static check {f.rule_id}: {f.message}")
    fx = gates.get("fixture_check")
    if fx is not None and fx.status == "FAIL":
        for row in fx.evidence.get("matrix", []):
            if row.get("ok"):
                continue
            mine = str(row["id"]).startswith("node3_")
            want = f"reward {row['want']}" if row.get("want") is not None else f"to {row['expect']}"
            got = (f"the grader gave reward {row['reward']} (items failed: {', '.join(row['failed']) or 'none'})"
                   if row.get("reward") is not None else f"the grader gave no result: {row.get('note', '')}")
            tell("track_b", f"hand-in {row['id']} ({row.get('about', '')}) should get {want} by "
                            f"{'an independent reading of the criteria' if mine else 'the expert'}; {got}")
            if mine and row.get("reward") is not None:
                tell("examples", f"example {row['id'][6:]}: you worked out {want}; the grader, written independently "
                                 f"from the same criteria, gave reward {row['reward']} (it failed {len(row['failed'])} "
                                 "scoring item(s)). Go through the criteria item by item again")
        if fx.evidence.get("grader_repeat_identical") is False:
            tell("track_b", "grading the same hand-in twice gave two different results")
    oracle = gates.get("oracle")
    if oracle is not None and oracle.status == "FAIL":
        ev = oracle.evidence
        if ev.get("agent_rc"):
            tell("track_a", f"the program ended with exit status {ev['agent_rc']}. The end of its output:\n{ev.get('agent_log_tail', '')[-1500:]}")
        elif "reward" not in ev:
            tell("track_b", f"grading a real hand-in produced no result. The end of the grader's output:\n{ev.get('verifier_log_tail', '')[-1500:]}")
        else:
            failed = sorted(ev.get("failed", []))
            if made["track_a"]:
                tell("track_a", f"the program ran and wrote its files, but {len(failed)} acceptance check(s) did not pass: "
                                f"{', '.join(failed)}. Recheck how the statement defines these quantities")
            else:
                tell("track_b", f"the expert's own reference solution got reward {ev['reward']}; items failed: {', '.join(failed)}")
    nop = gates.get("nop")
    if nop is not None and nop.status == "FAIL":
        tell("track_b", f"with nothing handed in the reward must be exactly 0: {nop.summary}")
    det = gates.get("determinism")
    if det is not None and det.status == "FAIL":
        tell("track_a", "two runs of the program wrote different files: remove whatever depends on time, order or chance")
    last = gates.get("verifier_output")
    if last is not None and last.status == "FAIL":
        tell("track_b", f"the grader's output is not well-formed: {last.summary}")
    return out
