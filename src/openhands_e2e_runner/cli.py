#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from uuid import uuid4


def _utc_ts() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _run(cmd: list[str], cwd: Path, *, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(cwd), text=True, capture_output=True, check=check)


def _has_git(cwd: Path) -> bool:
    return (cwd / ".git").exists()


def _ensure_env(name: str) -> str:
    val = os.getenv(name, "")
    if not val:
        raise SystemExit(f"Missing env var: {name}")
    return val


def _metrics_path_from_args_or_env(arg_val: Optional[str]) -> Optional[Path]:
    if arg_val:
        return Path(arg_val).resolve()
    env_val = os.getenv("ROUTER_METRICS_PATH", "").strip()
    if env_val:
        return Path(env_val).resolve()
    return None


def _normalize_model_for_litellm_probe(model: str) -> str:
    # OpenHands convention: litellm_proxy/<model>. LiteLLM expects <model>.
    if model.startswith("litellm_proxy/"):
        return model.split("/", 1)[1]
    return model


def normalize_model_name_for_openhands(model: str) -> str:
    """
    Normalize OpenHands model names so LiteLLM (python) will route via LLM_BASE_URL.

    - Strip prefixes like "litellm_proxy/<model>"
    - Force provider for proxy-only alias "smart-router" using "openai/smart-router"
      (LiteLLM python needs an explicit provider).
    """
    m = model or ""
    if m.startswith("litellm_proxy/"):
        m = m.split("/", 1)[1]
    if m == "smart-router":
        return "openai/smart-router"
    return m


def _probe_chat_completion(base_url: str, api_key: str, model: str, user_msg: str) -> tuple[dict[str, str], dict, float]:
    url = base_url.rstrip("/") + "/v1/chat/completions"
    model = _normalize_model_for_litellm_probe(model)

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "Return a single word: OK"},
            {"role": "user", "content": user_msg},
        ],
        "max_tokens": 16,
        "temperature": 0,
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
    )

    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = resp.read().decode("utf-8")
            headers = {k.lower(): v for (k, v) in resp.headers.items()}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        headers = {k.lower(): v for (k, v) in e.headers.items()} if e.headers else {}
        raise RuntimeError(f"Probe failed: HTTP {e.code} - {body[:300]}") from e
    t1 = time.monotonic()

    obj = json.loads(body)
    return headers, obj, (t1 - t0)


def _snapshot(cwd: Path, snapshot_dir: Path, tag: str) -> None:
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    status = _run(["git", "status", "--porcelain=v1"], cwd=cwd).stdout
    diff = _run(["git", "diff"], cwd=cwd).stdout
    diffstat = _run(["git", "diff", "--stat"], cwd=cwd).stdout
    (snapshot_dir / f"{tag}.status.txt").write_text(status, encoding="utf-8")
    (snapshot_dir / f"{tag}.diff").write_text(diff, encoding="utf-8")
    (snapshot_dir / f"{tag}.diffstat.txt").write_text(diffstat, encoding="utf-8")


def _git_restore_keep(cwd: Path, keep_paths: list[str]) -> None:
    args = ["git", "restore", "-SW", "--", "."]
    for p in keep_paths:
        args.append(f":(exclude){p}")
    _run(args, cwd=cwd)


def _run_verify_cmds(cwd: Path, cmds: list[str]) -> tuple[bool, str]:
    if not cmds:
        return True, "no verify-cmd"
    for c in cmds:
        proc = subprocess.run(c, cwd=str(cwd), shell=True, text=True, capture_output=True)
        if proc.returncode != 0:
            msg = (proc.stdout + "\n" + proc.stderr).strip()
            return False, f"verify-cmd failed: {c}\n{msg[:400]}"
    return True, "verify-cmd pass"


def _parse_dataset_md(path: Path) -> dict[str, dict]:
    """
    Markdown dataset format:

    ### T-001
    - title: ...
    - complexity_expected: SIMPLE
    - baseline_model: litellm_proxy/gpt-5-mini
    - verify_cmds:
      - test -f foo
    - success_criteria:
      - ...
    """
    lines = path.read_text(encoding="utf-8").splitlines()
    idxs: list[tuple[int, str]] = []
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("### "):
            tid = s[4:].strip()
            if tid.startswith("T-"):
                idxs.append((i, tid))

    tickets: dict[str, dict] = {}
    for pos, (start, tid) in enumerate(idxs):
        end = idxs[pos + 1][0] if pos + 1 < len(idxs) else len(lines)
        block = lines[start:end]

        title = tid
        expected = ""
        baseline = ""
        criteria: list[str] = []
        verify_cmds: list[str] = []

        in_criteria = False
        in_verify_cmds = False
        for raw in block:
            s = raw.strip()
            if s.startswith("- title:"):
                title = s.split(":", 1)[1].strip()
            elif s.startswith("- complexity_expected:"):
                expected = s.split(":", 1)[1].strip()
            elif s.startswith("- baseline_model:"):
                baseline = s.split(":", 1)[1].strip()
            elif s.startswith("- verify_cmds:"):
                in_verify_cmds = True
                in_criteria = False
            elif s.startswith("- success_criteria:"):
                in_criteria = True
                in_verify_cmds = False
            elif in_verify_cmds and raw.startswith("  - "):
                verify_cmds.append(s[2:].strip())
            elif in_criteria:
                if s.startswith("- "):
                    criteria.append(s[2:].strip())
                elif s.startswith("### "):
                    in_criteria = False

        if not baseline:
            baseline = "litellm_proxy/gpt-5-mini"
        if not criteria:
            criteria = ["Deliver the requested change and verify it."]

        tickets[tid] = {
            "ticket_id": tid,
            "title": title,
            "expected_complexity": expected,
            "baseline_model": baseline,
            "success_criteria": criteria,
            "verify_cmds": verify_cmds,
        }

    return tickets


def _task_from_dataset(ticket: dict) -> str:
    criteria = ticket.get("success_criteria") or []
    criteria_lines = "\n".join([f"{i+1}) {c}" for i, c in enumerate(criteria)])
    expected = ticket.get("expected_complexity") or ""
    expected_line = f"Expected complexity: {expected}\n" if expected else ""

    verify_cmds = ticket.get("verify_cmds") or []
    verify_hint = ""
    if verify_cmds:
        verify_hint = "Verification commands (must pass):\n" + "\n".join([f"- {c}" for c in verify_cmds]) + "\n\n"

    return (
        f"Ticket: {ticket.get('ticket_id')}\n"
        f"Title: {ticket.get('title')}\n"
        f"{expected_line}\n"
        "Acceptance criteria:\n"
        f"{criteria_lines}\n\n"
        f"{verify_hint}"
        "Instrucciones:\n"
        "- Cambios mínimos y enfocados.\n"
        "- Al final, ejecuta verificaciones básicas relevantes y muestra la salida.\n"
        "- IMPORTANTE: cuando llames a cualquier tool, incluye siempre security_risk: \"low\".\n"
        "- Reporta PASS/FAIL por criterio.\n"
    )


@dataclass
class RunResult:
    ticket_id: str
    mode: str
    model: str
    baseline_model: str
    expected_complexity: str
    execution_id: str
    status: str
    duration_min: str
    routed_tier: str
    routed_model: str
    router_score: str
    latency_s: str
    total_cost_usd: str
    notes: str


def _write_csv_row(path: Path, row: RunResult) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    exists = path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if not exists:
            w.writerow(
                [
                    "timestamp",
                    "ticket_id",
                    "mode",
                    "expected_complexity",
                    "routed_tier",
                    "routed_model",
                    "baseline_model",
                    "duration_min",
                    "latency_p95_s",
                    "total_cost_usd",
                    "status",
                    "tests_result",
                    "quality_score_1_5",
                    "decision",
                    "notes",
                ]
            )
        w.writerow(
            [
                _utc_ts(),
                row.ticket_id,
                row.mode,
                row.expected_complexity,
                row.routed_tier,
                row.routed_model,
                row.baseline_model,
                row.duration_min,
                row.latency_s,
                row.total_cost_usd,
                row.status,
                "",
                "",
                "",
                row.notes,
            ]
        )


def _read_metrics_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _sum_cost_for_execution(metrics_path: Path, execution_id: str) -> tuple[str, str, str]:
    """
    Returns: (total_cost_usd, calls, total_tokens)
    """
    rows = _read_metrics_jsonl(metrics_path)
    calls = 0
    total_tokens = 0
    cost = 0.0
    any_cost = False
    for r in rows:
        if (r.get("execution_id") or "") != execution_id:
            continue
        calls += 1
        t = r.get("total_tokens")
        if isinstance(t, int):
            total_tokens += t
        c = r.get("cost_usd")
        if isinstance(c, (int, float)):
            cost += float(c)
            any_cost = True
    cost_s = f"{cost:.6f}" if any_cost else ""
    return cost_s, str(calls), str(total_tokens)


def _run_openhands(
    workspace: Path,
    *,
    model: str,
    task: str,
    ticket_id: str,
    execution_id: str,
    execution_mode: str,
    use_terminal: bool = True,
) -> None:
    from openhands.sdk import Agent, Conversation, LLM, Tool  # type: ignore
    from openhands.tools.file_editor import FileEditorTool  # type: ignore
    from openhands.tools.terminal import TerminalTool  # type: ignore

    model_norm = normalize_model_name_for_openhands(model)
    llm = LLM(
        model=model_norm,
        api_key=os.getenv("LLM_API_KEY"),
        base_url=os.getenv("LLM_BASE_URL"),
        usage_id=execution_id,
        litellm_extra_body={
            "metadata": {
                "ticket_id": ticket_id,
                "execution_id": execution_id,
                "execution_mode": execution_mode,
            }
        },
    )
    tools = [Tool(name=FileEditorTool.name)]
    if use_terminal:
        tools.insert(0, Tool(name=TerminalTool.name))
    agent = Agent(llm=llm, tools=tools)
    conversation = Conversation(agent=agent, workspace=str(workspace))
    conversation.send_message(task)
    conversation.run()


def _one_run(
    *,
    workspace: Path,
    ticket_id: str,
    mode: str,
    model: str,
    task: str,
    probe: bool,
    verify_cmds: list[str],
    snapshot_dir: Optional[Path],
    keep_paths: list[str],
    use_terminal: bool,
    metrics_path: Optional[Path],
    baseline_model: str,
    expected_complexity: str,
) -> RunResult:
    execution_id = f"{_utc_ts()}-{mode}-{uuid4().hex[:8]}"
    t0 = time.monotonic()
    try:
        _run_openhands(
            workspace,
            model=model,
            task=task,
            ticket_id=ticket_id,
            execution_id=execution_id,
            execution_mode=mode,
            use_terminal=use_terminal,
        )
    except OSError as e:
        if use_terminal and "out of pty devices" in str(e).lower():
            _run_openhands(
                workspace,
                model=model,
                task=task,
                ticket_id=ticket_id,
                execution_id=execution_id,
                execution_mode=mode,
                use_terminal=False,
            )
        else:
            raise
    t1 = time.monotonic()

    ok_verify, verify_msg = _run_verify_cmds(workspace, verify_cmds)
    status = "PASS" if ok_verify else "FAIL"

    routed_tier = ""
    routed_model = ""
    router_score = ""
    latency_s = ""
    notes = verify_msg

    if probe:
        try:
            headers, _resp, lat = _probe_chat_completion(
                base_url=_ensure_env("LLM_BASE_URL"),
                api_key=_ensure_env("LLM_API_KEY"),
                model=model,
                user_msg=f"{ticket_id}: {task[:120]}",
            )
            latency_s = f"{lat:.3f}"
            routed_tier = headers.get("x-router-tier", "")
            router_score = headers.get("x-router-score", "")
            routed_model = headers.get("x-router-model", "") or _normalize_model_for_litellm_probe(model)
        except Exception as e:  # noqa: BLE001
            notes = f"{notes} | probe_error={str(e)[:180]}"

    total_cost_usd = ""
    if metrics_path:
        cost_s, calls, tokens = _sum_cost_for_execution(metrics_path, execution_id)
        total_cost_usd = cost_s
        notes = f"{notes} (calls={calls} tokens={tokens})"

    duration_min = f"{(t1 - t0) / 60.0:.2f}"

    if snapshot_dir and _has_git(workspace):
        _snapshot(workspace, snapshot_dir, f"{ticket_id}-{mode}")

    if _has_git(workspace):
        _git_restore_keep(workspace, keep_paths)

    return RunResult(
        ticket_id=ticket_id,
        mode=mode,
        model=model,
        baseline_model=baseline_model,
        expected_complexity=expected_complexity,
        execution_id=execution_id,
        status=status,
        duration_min=duration_min,
        routed_tier=routed_tier,
        routed_model=routed_model,
        router_score=router_score,
        latency_s=latency_s,
        total_cost_usd=total_cost_usd,
        notes=notes,
    )


def cmd_run(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).resolve()
    if not workspace.exists():
        raise SystemExit(f"Workspace not found: {workspace}")

    _ensure_env("LLM_BASE_URL")
    _ensure_env("LLM_API_KEY")

    metrics_path = _metrics_path_from_args_or_env(args.metrics_path)

    res = _one_run(
        workspace=workspace,
        ticket_id=args.ticket_id or "TASK",
        mode="single",
        model=args.model,
        task=args.task,
        probe=args.probe,
        verify_cmds=args.verify_cmd or [],
        snapshot_dir=Path(args.snapshot_dir).resolve() if args.snapshot_dir else None,
        keep_paths=args.keep_path or [],
        use_terminal=not args.no_terminal,
        metrics_path=metrics_path,
        baseline_model="",
        expected_complexity="",
    )

    if args.results_csv:
        _write_csv_row(Path(args.results_csv).resolve(), res)

    print(f"{res.mode}: {res.status} (duration_min={res.duration_min}, cost_usd={res.total_cost_usd})")
    return 0 if res.status == "PASS" else 1


def cmd_compare(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).resolve()
    if not workspace.exists():
        raise SystemExit(f"Workspace not found: {workspace}")

    _ensure_env("LLM_BASE_URL")
    _ensure_env("LLM_API_KEY")

    snapshot_dir = Path(args.snapshot_dir).resolve() if args.snapshot_dir else None
    keep_paths = args.keep_path or []
    metrics_path = _metrics_path_from_args_or_env(args.metrics_path)

    smart = _one_run(
        workspace=workspace,
        ticket_id=args.ticket_id or "TASK",
        mode="smart-router",
        model=args.smart_model,
        task=args.task,
        probe=args.probe,
        verify_cmds=args.verify_cmd or [],
        snapshot_dir=snapshot_dir,
        keep_paths=keep_paths,
        use_terminal=not args.no_terminal,
        metrics_path=metrics_path,
        baseline_model=args.baseline_model,
        expected_complexity="",
    )

    base = _one_run(
        workspace=workspace,
        ticket_id=args.ticket_id or "TASK",
        mode="baseline",
        model=args.baseline_model,
        task=args.task,
        probe=args.probe,
        verify_cmds=args.verify_cmd or [],
        snapshot_dir=snapshot_dir,
        keep_paths=keep_paths,
        use_terminal=not args.no_terminal,
        metrics_path=metrics_path,
        baseline_model=args.baseline_model,
        expected_complexity="",
    )

    if args.results_csv:
        out = Path(args.results_csv).resolve()
        _write_csv_row(out, smart)
        _write_csv_row(out, base)

    print(
        f"smart-router: {smart.status} (duration_min={smart.duration_min}, cost_usd={smart.total_cost_usd}, tier={smart.routed_tier})"
    )
    print(f"baseline: {base.status} (duration_min={base.duration_min}, cost_usd={base.total_cost_usd})")
    return 0 if (smart.status == "PASS" and base.status == "PASS") else 1


def cmd_dataset_compare(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).resolve()
    dataset = Path(args.dataset).resolve()
    if not workspace.exists():
        raise SystemExit(f"Workspace not found: {workspace}")
    if not dataset.exists():
        raise SystemExit(f"Dataset not found: {dataset}")

    _ensure_env("LLM_BASE_URL")
    _ensure_env("LLM_API_KEY")

    tickets = _parse_dataset_md(dataset)
    if args.ticket not in tickets:
        raise SystemExit(f"Ticket not found in dataset: {args.ticket}")
    ticket = tickets[args.ticket]

    task = _task_from_dataset(ticket)
    baseline_model = args.baseline_model or ticket.get("baseline_model") or "litellm_proxy/gpt-5-mini"
    verify_cmds = args.verify_cmd or ticket.get("verify_cmds") or []
    expected_complexity = ticket.get("expected_complexity") or ""

    snapshot_dir = Path(args.snapshot_dir).resolve() if args.snapshot_dir else None
    keep_paths = args.keep_path or []
    metrics_path = _metrics_path_from_args_or_env(args.metrics_path)

    smart = _one_run(
        workspace=workspace,
        ticket_id=args.ticket,
        mode="smart-router",
        model=args.smart_model,
        task=task,
        probe=args.probe,
        verify_cmds=verify_cmds,
        snapshot_dir=snapshot_dir,
        keep_paths=keep_paths,
        use_terminal=not args.no_terminal,
        metrics_path=metrics_path,
        baseline_model=baseline_model,
        expected_complexity=expected_complexity,
    )

    base = _one_run(
        workspace=workspace,
        ticket_id=args.ticket,
        mode="baseline",
        model=baseline_model,
        task=task,
        probe=args.probe,
        verify_cmds=verify_cmds,
        snapshot_dir=snapshot_dir,
        keep_paths=keep_paths,
        use_terminal=not args.no_terminal,
        metrics_path=metrics_path,
        baseline_model=baseline_model,
        expected_complexity=expected_complexity,
    )

    if args.results_csv:
        out = Path(args.results_csv).resolve()
        _write_csv_row(out, smart)
        _write_csv_row(out, base)

    print(f"smart-router: {smart.status} (cost_usd={smart.total_cost_usd}, exec_id={smart.execution_id})")
    print(f"baseline: {base.status} (cost_usd={base.total_cost_usd}, exec_id={base.execution_id})")
    return 0 if (smart.status == "PASS" and base.status == "PASS") else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="oh-run", description="Generic OpenHands E2E runner.")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Run a single task once")
    p_run.add_argument("--workspace", required=True)
    p_run.add_argument("--task", required=True)
    p_run.add_argument("--model", required=True)
    p_run.add_argument("--ticket-id", default=None)
    p_run.add_argument("--probe", action="store_true", help="Capture routing evidence via LiteLLM headers")
    p_run.add_argument("--verify-cmd", action="append", default=[], help="Command to verify success (repeatable)")
    p_run.add_argument("--results-csv", default=None)
    p_run.add_argument("--snapshot-dir", default=None)
    p_run.add_argument("--keep-path", action="append", default=[], help="Path to keep across git restore (repeatable)")
    p_run.add_argument("--no-terminal", action="store_true", help="Disable Terminal tool (avoid PTY usage)")
    p_run.add_argument("--metrics-path", default=None, help="Path to router_metrics.jsonl (for cost aggregation)")
    p_run.set_defaults(func=cmd_run)

    p_cmp = sub.add_parser("compare", help="Run smart-router and baseline back-to-back")
    p_cmp.add_argument("--workspace", required=True)
    p_cmp.add_argument("--task", required=True)
    p_cmp.add_argument("--smart-model", required=True)
    p_cmp.add_argument("--baseline-model", required=True)
    p_cmp.add_argument("--ticket-id", default=None)
    p_cmp.add_argument("--probe", action="store_true")
    p_cmp.add_argument("--verify-cmd", action="append", default=[])
    p_cmp.add_argument("--results-csv", default=None)
    p_cmp.add_argument("--snapshot-dir", default=None)
    p_cmp.add_argument("--keep-path", action="append", default=[])
    p_cmp.add_argument("--no-terminal", action="store_true")
    p_cmp.add_argument("--metrics-path", default=None)
    p_cmp.set_defaults(func=cmd_compare)

    p_ds_cmp = sub.add_parser("dataset-compare", help="Run smart-router and baseline for a dataset ticket")
    p_ds_cmp.add_argument("--workspace", required=True)
    p_ds_cmp.add_argument("--dataset", required=True)
    p_ds_cmp.add_argument("--ticket", required=True)
    p_ds_cmp.add_argument("--smart-model", required=True)
    p_ds_cmp.add_argument("--baseline-model", default=None, help="Override baseline model (defaults to dataset)")
    p_ds_cmp.add_argument("--probe", action="store_true")
    p_ds_cmp.add_argument("--verify-cmd", action="append", default=[])
    p_ds_cmp.add_argument("--results-csv", default=None)
    p_ds_cmp.add_argument("--snapshot-dir", default=None)
    p_ds_cmp.add_argument("--keep-path", action="append", default=[])
    p_ds_cmp.add_argument("--no-terminal", action="store_true")
    p_ds_cmp.add_argument("--metrics-path", default=None)
    p_ds_cmp.set_defaults(func=cmd_dataset_compare)

    return p


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

