"""LangGraph trial: three paths (normal / remote timeout / reviewer return), two separate processes.

usage:
  python trial_langgraph.py 1 <out_dir> <port>   # run every path up to its gate or failure, then exit
  python trial_langgraph.py 2 <out_dir> <port>   # fresh process: resume from the checkpoint DB and finish

Phase 2 is a new interpreter on purpose: it shows state surviving a process restart.
Execution counts come from an append-only event log written inside each node, not from what the
framework reports about itself.
"""
import json
import sys
import time
from pathlib import Path
from typing import TypedDict

sys.path.insert(0, str(Path(__file__).parent))

from openai import OpenAI  # noqa: E402

import flowkit  # noqa: E402
from langgraph.checkpoint.sqlite import SqliteSaver  # noqa: E402
from langgraph.graph import END, START, StateGraph  # noqa: E402
from langgraph.types import Command, RetryPolicy, interrupt  # noqa: E402

PHASE, OUT, PORT = sys.argv[1], Path(sys.argv[2]), int(sys.argv[3])
ONLY = sys.argv[4].split(",") if len(sys.argv) > 4 else None
OUT.mkdir(parents=True, exist_ok=True)
IO = flowkit.Io(OUT, PORT)
PATHS = ["normal", "timeout", "returned"]
ACTIVE = [path for path in PATHS if not ONLY or path in ONLY]
REMOTE_TIMEOUT_S = 4.0


class State(TypedDict, total=False):
    payload: str
    extracted: dict
    report: dict
    validation: dict
    decision: dict
    timeline: list
    outcome: str


def thread_of(config):
    return config["configurable"]["thread_id"]


def done(state, node):
    return {"timeline": [*state.get("timeline", []), {"t": round(time.time(), 3), "node": node}]}


def prepare(state, config):
    thread = thread_of(config)
    return {**done(state, "prepare"), "payload": IO.prepare(thread)}


def local_extract(state, config):
    thread = thread_of(config)
    return {**done(state, "local_extract"), "extracted": IO.local_extract(thread, state["payload"])}


def remote_review(state, config):
    thread = thread_of(config)
    report = IO.remote_review(thread, state["payload"], state["extracted"], (state.get("decision") or {}).get("comment", ""))
    return {**done(state, "remote_review"), "report": report}


def validate(state, config):
    thread = thread_of(config)
    return {**done(state, "validate"), "validation": IO.validate(thread, state.get("report") or {})}


def await_review(state, config):
    thread = thread_of(config)
    decision = interrupt({"type": "review_request", "validation": state["validation"]})
    IO.log(thread, "await_review", "resumed", decision=decision.get("decision"))
    return {**done(state, "await_review"), "decision": decision}


def finalize(state, config):
    thread = thread_of(config)
    return {**done(state, "finalize"), "outcome": "approved", "report": IO.finalize(thread, state["report"])}


def build_graph(db_path):
    builder = StateGraph(State)
    builder.add_node("prepare", prepare)
    builder.add_node("local_extract", local_extract, retry_policy=RetryPolicy(max_attempts=2, initial_interval=0.2))
    builder.add_node("remote_review", remote_review, retry_policy=RetryPolicy(max_attempts=2, initial_interval=0.2))
    builder.add_node("validate", validate)
    builder.add_node("await_review", await_review)
    builder.add_node("finalize", finalize)
    builder.add_edge(START, "prepare")
    builder.add_edge("prepare", "local_extract")
    builder.add_edge("local_extract", "remote_review")
    builder.add_edge("remote_review", "validate")
    builder.add_edge("validate", "await_review")
    builder.add_conditional_edges("await_review", lambda state: (state.get("decision") or {}).get("decision"), {"approve": "finalize", "return": "remote_review"})
    builder.add_edge("finalize", END)
    saver = SqliteSaver.from_conn_string(str(db_path))
    context = saver.__enter__()
    return builder.compile(checkpointer=context), saver


def events_for(thread):
    lines = [json.loads(line) for line in EVENTS.read_text(encoding="utf-8").splitlines() if line.strip()] if EVENTS.exists() else []
    return [entry for entry in lines if entry["thread"] == thread]


def main():
    server = flowkit.start_stand_in(OUT / "remote_requests.jsonl", PORT)
    graph, saver = build_graph(OUT / "checkpoints.sqlite")
    summary = {"framework": "langgraph", "phase": PHASE, "paths": {}}
    try:
        if PHASE == "1":
            for path in ACTIVE:
                config = {"configurable": {"thread_id": path}}
                flowkit.set_mode(PORT, mode="hang" if path == "timeout" else "ok")
                started = time.perf_counter()
                error = None
                try:
                    graph.invoke({}, config)
                except Exception as exception:  # the timeout path is expected to end here
                    error = type(exception).__name__
                state = graph.get_state(config)
                summary["paths"][path] = {"stopped_at": list(state.next), "error": error, "seconds": round(time.perf_counter() - started, 2), "recorded_nodes": sorted((state.values.get("timeline") or [{}])[i]["node"] for i in range(len(state.values.get("timeline") or []))), "artifacts_on_disk": IO.artifacts(path), "node_executions": IO.executions(path)}
        else:
            for path in ACTIVE:
                config = {"configurable": {"thread_id": path}}
                flowkit.set_mode(PORT, mode="ok")
                if path == "returned":
                    graph.invoke(Command(resume={"decision": "return", "comment": "缺少奥美拉唑长期使用的评估，请补充"}), config)
                elif path == "timeout":
                    graph.invoke(None, config)  # continue from the last checkpoint; finished nodes must not run again
                graph.invoke(Command(resume={"decision": "approve", "comment": "通过"}), config)
                summary["paths"][path] = IO.final_record(path)
        summary["leaks_sent_to_remote"] = IO.leaks_sent()
    finally:
        saver.__exit__(None, None, None)
        server.shutdown()
    (OUT / f"summary_phase{PHASE}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
