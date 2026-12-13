"""DBOS trial: the same six nodes and three paths as the LangGraph trial, two separate processes.

usage:
  python trial_dbos.py 1 <out_dir> <port> [paths]   # start every path, let it reach its gate or fail, exit like a crash
  python trial_dbos.py 2 <out_dir> <port> [paths]   # fresh process: DBOS recovers pending workflows, then finish them

DBOS keeps a SQLite "system database" of recorded step outputs, so step bodies never run twice for one workflow.
Phase 1 ends with os._exit on purpose: no clean shutdown, which is what a crash looks like to DBOS.
"""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import flowkit  # noqa: E402
from dbos import DBOS, DBOSConfig, SetWorkflowID  # noqa: E402

PHASE, OUT, PORT = sys.argv[1], Path(sys.argv[2]), int(sys.argv[3])
ONLY = sys.argv[4].split(",") if len(sys.argv) > 4 else None
PATHS = ["normal", "timeout", "returned"]
ACTIVE = [path for path in PATHS if not ONLY or path in ONLY]
IO = flowkit.Io(OUT, PORT)


@DBOS.step(retries_allowed=True, max_attempts=2, interval_seconds=0.2)
def s_prepare(thread):
    return IO.prepare(thread)


@DBOS.step(retries_allowed=True, max_attempts=2, interval_seconds=0.2)
def s_local_extract(thread, payload):
    return IO.local_extract(thread, payload)


@DBOS.step(retries_allowed=True, max_attempts=2, interval_seconds=0.2)
def s_remote_review(thread, payload, extracted, feedback):
    return IO.remote_review(thread, payload, extracted, feedback)


@DBOS.step()
def s_validate(thread, report):
    return IO.validate(thread, report)


@DBOS.step()
def s_finalize(thread, report):
    return IO.finalize(thread, report)


@DBOS.workflow()
def review(thread):
    payload = s_prepare(thread)
    extracted = s_local_extract(thread, payload)
    report = s_remote_review(thread, payload, extracted, "")
    s_validate(thread, report)
    for _ in range(5):
        decision = DBOS.recv("review_decision", timeout_seconds=900)
        IO.log(thread, "await_review", "resumed", decision=decision.get("decision"))
        if decision.get("decision") == "approve":
            return s_finalize(thread, report)
        report = s_remote_review(thread, payload, extracted, decision.get("comment", ""))
        s_validate(thread, report)
    raise RuntimeError("review loop limit reached")


def last_event(thread):
    lines = [json.loads(line) for line in IO.events.read_text(encoding="utf-8").splitlines() if line.strip()]
    mine = [entry for entry in lines if entry["thread"] == thread]
    return f"{mine[-1]['node']}:{mine[-1]['event']}" if mine else ""


def wait_until(predicate, seconds=120):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(1)
    return False


def steps(thread):
    """What DBOS itself recorded in its system database: one entry per recorded step output."""
    return [[step["function_id"], step["function_name"].split(".")[-1]] for step in DBOS.list_workflow_steps(thread)]


def main():
    server = flowkit.start_stand_in(OUT / "remote_requests.jsonl", PORT)
    config: DBOSConfig = {"name": "sample-a-trial", "system_database_url": f"sqlite:///{(OUT / 'dbos.sqlite').resolve()}"}
    DBOS(config=config)
    DBOS.launch()
    summary = {"framework": "dbos", "phase": PHASE, "paths": {}}
    if PHASE == "1":
        flowkit.set_mode(PORT, mode="hang", threads=["timeout"])  # only the timeout path sees a hanging endpoint
        for path in ACTIVE:
            with SetWorkflowID(path):
                DBOS.start_workflow(review, path)
        wait_until(lambda: all(last_event(p) in ("validate:end", "remote_review:error") for p in ACTIVE))
        for path in ACTIVE:
            status = DBOS.get_workflow_status(path)
            summary["paths"][path] = {
                "status": getattr(status, "status", None),
                "last_event": last_event(path),
                "recorded_steps": [name for _, name in steps(path)],
                "artifacts_on_disk": IO.artifacts(path),
                "node_executions": IO.executions(path),
            }
        summary["leaks_sent_to_remote"] = IO.leaks_sent()
        (OUT / "summary_phase1.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=1))
        os._exit(0)  # crash on purpose: no DBOS.destroy(), so the workflows stay PENDING in the system database

    time.sleep(4)  # give the automatic recovery pass time to re-enter the wait from the last recorded step
    for path in ACTIVE:
        flowkit.set_mode(PORT, mode="ok")
        status = DBOS.get_workflow_status(path)
        if path == "timeout" and getattr(status, "status", None) == "ERROR":
            # A step that exhausted its retries left a recorded error. Rewinding to that step re-runs it and
            # everything after it; the steps recorded before it are returned from the system database.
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
