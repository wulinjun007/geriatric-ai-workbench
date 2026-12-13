"""Pydantic AI trial: both model calls go through pydantic-ai agents with typed outputs, and the run is made
durable by the framework's own DBOSDurability capability (StepConfig carries the retry and timeout policy).

usage:
  python trial_pydantic.py 1 <out_dir> <port> [paths]   # reach the gate (or fail), then exit like a crash
  python trial_pydantic.py 2 <out_dir> <port> [paths]   # fresh process: recover, rewind, return, finish

This is the same six nodes and three paths as trial_langgraph.py and trial_dbos.py. What differs is who does the
work: schema validation of the local model's output is pydantic-ai's output_type, and the remote step's retry and
timeout come from StepConfig instead of a hand-written retry.
"""
import json
import os
import sys
import time
from pathlib import Path
from typing import Literal

sys.path.insert(0, str(Path(__file__).parent))

import flowkit  # noqa: E402
from dbos import DBOS, DBOSConfig, SetWorkflowID  # noqa: E402
from pydantic import BaseModel, ConfigDict, Field  # noqa: E402
from pydantic_ai import Agent  # noqa: E402
from pydantic_ai.durable_exec.dbos import DBOSDurability, StepConfig  # noqa: E402
from pydantic_ai.models.openai import OpenAIChatModel  # noqa: E402
from pydantic_ai.models.ollama import OllamaModel  # noqa: E402
from pydantic_ai.providers.ollama import OllamaProvider  # noqa: E402
from pydantic_ai.providers.openai_compatible import OpenAICompatibleProvider  # noqa: E402

PHASE, OUT, PORT = sys.argv[1], Path(sys.argv[2]), int(sys.argv[3])
ONLY = sys.argv[4].split(",") if len(sys.argv) > 4 else None
PATHS = ["normal", "timeout", "returned"]
ACTIVE = [path for path in PATHS if not ONLY or path in ONLY]
IO = flowkit.Io(OUT, PORT)


class Extracted(BaseModel):
    """What the local model must return. Code then compares the names with the source list."""

    medications: list[dict[str, str]]
    falls_last_year: int
    identifiers_found: list[str]


class Citation(BaseModel):
    standard: str
    clause: str


class RiskItem(BaseModel):
    model_config = ConfigDict(extra="allow")

    drugs: list[str] = Field(default_factory=list)
    severity: Literal["高", "中", "低"] = "中"
    finding: str = ""
    evidence: list[Citation] = Field(default_factory=list)


class Report(BaseModel):
    """The shape a review must have before a human ever sees it."""

    model_config = ConfigDict(extra="allow")

    sample_id: str
    report_status: Literal["待审核"]
    medication_list: list[dict[str, str]]
    risk_items: list[RiskItem]
    omission_items: list[RiskItem] = Field(default_factory=list)
    disclaimer: str = ""


extractor = Agent(
    OllamaModel(model_name=flowkit.LOCAL_MODEL, provider=OllamaProvider(base_url="http://127.0.0.1:11434/v1")),
    name="extractor",
    output_type=Extracted,
    system_prompt="你是数据整理员。根据给出的资料输出结构化结果，不要解释。",
    retries=2,
    capabilities=[DBOSDurability(model_step_config=StepConfig(retries_allowed=True, max_attempts=2, interval_seconds=0.2, timeout_seconds=600))],
)
reviewer = Agent(
    OpenAIChatModel(flowkit.REMOTE_MODEL_NAME, provider=OpenAICompatibleProvider(name="stand-in", base_url=f"http://127.0.0.1:{PORT}/v1", api_key="none")),
    name="reviewer",
    output_type=Report,
    system_prompt="你是老年科用药审查助手。只输出 JSON。",
    model_settings={"timeout": flowkit.REMOTE_TIMEOUT_S, "max_retries": 0, "temperature": 0},
    capabilities=[DBOSDurability(model_step_config=StepConfig(retries_allowed=True, max_attempts=2, interval_seconds=0.2))],
)


@DBOS.step()
def s_prepare(thread):
    return IO.prepare(thread)


@DBOS.step()
def s_validate(thread, report):
    return IO.validate(thread, report)


@DBOS.step()
def s_finalize(thread, report):
    return IO.finalize(thread, report)


def local_extract(thread, payload):
    """Runs in the workflow body so the model request itself becomes a durable DBOS step."""
    IO.log(thread, "local_extract", "start")
    case = json.loads(payload)
    meds = [{"name": m["name"], "dose": m["dose"], "frequency": m["frequency"]} for m in case["medications"]]
    events = [e.get("event", "") for e in case.get("recent_events", [])]
    prompt = "用药清单：\n" + json.dumps(meds, ensure_ascii=False) + "\n\n近一年事件：\n" + "\n".join(events) + "\n\n自由文本：\n" + case.get("free_text_note", "")
    if os.environ.get("FAKE_LOCAL"):
        output = Extracted(medications=meds, falls_last_year=2, identifiers_found=[])
        seconds, usage = 0.0, None
    else:
        started = time.perf_counter()
        result = extractor.run_sync(prompt)
        seconds, usage, output = time.perf_counter() - started, result.usage(), result.output
    check = {"ok": [m["name"] for m in output.medications] == [m["name"] for m in case["medications"]], "expected": len(case["medications"]), "got": len(output.medications), "falls_last_year": output.falls_last_year, "seconds": round(seconds, 2), "output_tokens": getattr(usage, "output_tokens", None) if usage else None}
    (OUT / thread / "extracted.json").write_text(json.dumps({**output.model_dump(), "check": check}, ensure_ascii=False, indent=1), encoding="utf-8")
    IO.log(thread, "local_extract", "end", **check)
    if not check["ok"]:
        raise ValueError(f"local extraction failed validation: {check}")
    return {"medications": output.medications, "facts": {"falls_last_year": output.falls_last_year}, "identifiers_found": output.identifiers_found}


def remote_review(thread, payload, extracted, feedback=""):
    IO.log(thread, "remote_review", "start")
    try:
        result = reviewer.run_sync(
            flowkit.review_prompt(payload, extracted, feedback),
            model_settings={"extra_body": {"metadata": {"thread": thread}}},
        )
    except Exception as error:
        IO.log(thread, "remote_review", "error", error=type(error).__name__)
        raise
    report = result.output.model_dump()
    (OUT / thread / "draft_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    IO.log(thread, "remote_review", "end", returned=bool(feedback))
    return report


@DBOS.workflow()
def review(thread):
    payload = s_prepare(thread)
    extracted = local_extract(thread, payload)
    report = remote_review(thread, payload, extracted, "")
    s_validate(thread, report)
    for _ in range(5):
        decision = DBOS.recv("review_decision", timeout_seconds=900)
        IO.log(thread, "await_review", "resumed", decision=decision.get("decision"))
        if decision.get("decision") == "approve":
            return s_finalize(thread, report)
        report = remote_review(thread, payload, extracted, decision.get("comment", ""))
        s_validate(thread, report)
    raise RuntimeError("review loop limit reached")


def last_event(thread):
    lines = [json.loads(line) for line in IO.events.read_text(encoding="utf-8").splitlines() if line.strip()]
    mine = [entry for entry in lines if entry["thread"] == thread]
    return f"{mine[-1]['node']}:{mine[-1]['event']}" if mine else ""


def wait_until(predicate, seconds=240):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(1)
    return False


def steps(thread):
    return [[step["function_id"], step["function_name"].split(".")[-1]] for step in DBOS.list_workflow_steps(thread)]


def main():
    server = flowkit.start_stand_in(OUT / "remote_requests.jsonl", PORT)
    config: DBOSConfig = {"name": "sample-a-trial", "system_database_url": f"sqlite:///{(OUT / 'dbos.sqlite').resolve()}"}
    DBOS(config=config)
    DBOS.launch()
    summary = {"framework": "pydantic-ai+dbos", "phase": PHASE, "paths": {}}
    if PHASE == "1":
        flowkit.set_mode(PORT, mode="hang", threads=["timeout"])
        for path in ACTIVE:
            with SetWorkflowID(path):
                DBOS.start_workflow(review, path)
        wait_until(lambda: all(last_event(p) in ("validate:end", "remote_review:error", "local_extract:error") for p in ACTIVE))
        for path in ACTIVE:
            summary["paths"][path] = {"status": getattr(DBOS.get_workflow_status(path), "status", None), "last_event": last_event(path), "recorded_steps": [name for _, name in steps(path)], "artifacts_on_disk": IO.artifacts(path), "node_executions": IO.executions(path)}
        summary["leaks_sent_to_remote"] = IO.leaks_sent()
        (OUT / "summary_phase1.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=1))
        os._exit(0)

    time.sleep(4)
    for path in ACTIVE:
        flowkit.set_mode(PORT, mode="ok")
        status = DBOS.get_workflow_status(path)
        if getattr(status, "status", None) == "ERROR":
            failed = next(step for step in DBOS.list_workflow_steps(path) if step.get("error"))
            IO.log(path, "recover", "rewind", function_id=failed["function_id"], function_name=failed["function_name"].split(".")[-1])
            DBOS.rewind_workflow(path, start_step=failed["function_id"])
            wait_until(lambda: last_event(path) == "validate:end")
        if path == "returned":
            DBOS.send(path, {"decision": "return", "comment": "缺少奥美拉唑长期使用的评估，请补充"}, topic="review_decision")
            wait_until(lambda: IO.executions(path)["validate"] >= 2 and last_event(path) == "validate:end")
        DBOS.send(path, {"decision": "approve", "comment": "通过"}, topic="review_decision")
        wait_until(lambda: getattr(DBOS.get_workflow_status(path), "status", None) == "SUCCESS")
        summary["paths"][path] = {**IO.final_record(path), "status": getattr(DBOS.get_workflow_status(path), "status", None), "recorded_steps": steps(path)}
    summary["leaks_sent_to_remote"] = IO.leaks_sent()
    (OUT / "summary_phase2.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    DBOS.destroy()
    server.shutdown()


if __name__ == "__main__":
    main()
