"""Pieces shared by every framework trial, so all of them run the same workflow on the same sample.

Workflow under test:
  prepare -> local_extract (local model) -> remote_review (OpenAI-compatible endpoint) -> validate
          -> await_review (human gate) -> finalize, or back to remote_review when returned.

There is no paid API key in this environment, so the "remote model" is a stand-in server on
localhost that speaks the OpenAI chat-completions protocol and logs every request it receives.
It proves mechanics (hand-off, timeout, resume, no re-run); it says nothing about a real remote
model's report quality. The reviewer in the human gate is this session's AI, not a clinician.
"""
import json
import os
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from openai import OpenAI  # noqa: E402

from common import ROOT, call_ollama, extract_json, load_case, load_gold, leak_check, redact

REMOTE_MODEL_NAME = "remote-reviewer-stand-in"
REMOTE_TIMEOUT_S = 4.0
LOCAL_MODEL = "qwen3:4b"
CONTROL = {"mode": "ok", "delay": 0.8, "hang_seconds": 90}


def canned_report(case, gold, complete):
    """The stand-in's reply: a reference report assembled from the gold set.
    The incomplete version leaves out G7 so a reviewer has something to return."""
    skip = set() if complete else {"G7"}
    items = []
    for index, gold_item in enumerate(gold["items"], 1):
        if gold_item["id"] in skip:
            continue
        target = "omission_items" if gold_item["type"] == "PPO" else "risk_items"
        items.append((target, {
            "id": f"R{index}",
            "drugs": gold_item["drugs"],
            "category": "用药遗漏" if gold_item["type"] == "PPO" else gold_item["type"],
            "severity": "高" if gold_item["must_hit"] else "中",
            "finding": gold_item["finding"],
            "evidence": [{"standard": c["standard"], "clause": c["clause"]} for c in gold_item["criteria"]],
            "suggested_action": "建议医生结合整体情况评估是否调整",
        }))
    return {
        "sample_id": case["sample_id"],
        "report_status": "待审核",
        "medication_list": [{"name": m["name"], "dose": m["dose"], "frequency": m["frequency"]} for m in case["medications"]],
        "risk_items": [item for target, item in items if target == "risk_items"],
        "omission_items": [item for target, item in items if target == "omission_items"],
        "functional_notes": "近 1 年跌倒 2 次，存在营养不良风险，轻度认知障碍",
        "disclaimer": "本报告由 AI 生成，仅供医生参考，不构成处方调整建议。",
        "unresolved": [],
    }


class StandInHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, code, body):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/_mode":
            CONTROL.update(json.loads(raw))
            return self._json(200, CONTROL)
        if self.path != "/v1/chat/completions":
            return self._json(404, {"error": "not found"})
        body = json.loads(raw)
        request_id = "req_" + uuid.uuid4().hex[:8]
        self.server.request_log.write({
            "request_id": request_id,
            "received_at": round(time.time(), 3),
            "thread": (body.get("metadata") or {}).get("thread"),
            "model": body.get("model"),
            "timeout": body.get("timeout"),
            "content": "\n".join(str(message.get("content")) for message in body.get("messages", [])),
        })
        mode = CONTROL["mode"]
        threads = CONTROL.get("threads")
        if threads and (body.get("metadata") or {}).get("thread") not in threads:
            mode = "ok"
        if mode == "error":
            return self._json(500, {"error": {"message": "simulated upstream failure", "type": "server_error"}})
        if mode == "hang":
            time.sleep(CONTROL["hang_seconds"])
        else:
            time.sleep(CONTROL["delay"])
        returned = any("退回意见" in str(message.get("content", "")) for message in body.get("messages", []))
        report = canned_report(load_case(), load_gold(), complete=returned)
        self._json(200, {
            "id": request_id, "object": "chat.completion", "created": int(time.time()), "model": body.get("model"),
            "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps(report, ensure_ascii=False)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        })


def start_stand_in(log_path, port):
    """Run the stand-in endpoint in a daemon thread. Requests are appended to log_path."""
    server = ThreadingHTTPServer(("127.0.0.1", port), StandInHandler)
    server.daemon_threads = True
    server.request_log = RequestLog(log_path)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class RequestLog:
    def __init__(self, path):
        self.path = Path(path)

    def write(self, entry):
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def read(self):
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]


def set_mode(port, **mode):
    import urllib.request

    request = urllib.request.Request(f"http://127.0.0.1:{port}/_mode", data=json.dumps(mode).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.loads(response.read())


def build_payload(case):
    """Rule-based redaction, then a hard leak gate on the exact bytes that would leave the machine."""
    deidentified, mapping = redact(case)
    payload = json.dumps(deidentified, ensure_ascii=False)
    return payload, mapping, leak_check(payload, mapping)


EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "medications": {"type": "array", "items": {"type": "object", "properties": {"name": {"type": "string"}, "dose": {"type": "string"}, "frequency": {"type": "string"}}, "required": ["name", "dose", "frequency"]}},
        "falls_last_year": {"type": "integer"},
        "identifiers_found": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["medications", "falls_last_year", "identifiers_found"],
}


def local_extract(case_text):
    """The only real model call: a small local model copying fields out under a JSON-schema constraint.
    A free-form run of this step was truncated and mis-parsed three times out of three, so the output
    grammar is now constrained and the result is validated by check_extract before anything downstream sees it."""
    case = json.loads(case_text)
    meds = [{"name": m["name"], "dose": m["dose"], "frequency": m["frequency"]} for m in case["medications"]]
    events = [e.get("event", "") for e in case.get("recent_events", [])]
    user = "用药清单：\n" + json.dumps(meds, ensure_ascii=False) + "\n\n近一年事件：\n" + "\n".join(events) + "\n\n自由文本：\n" + case.get("free_text_note", "")
    reply = call_ollama(LOCAL_MODEL, "你是数据整理员。根据给出的资料输出结构化结果，不要解释。", user, num_predict=900, schema=EXTRACT_SCHEMA)
    return {"raw": reply["text"], "parsed": extract_json(reply["text"]), "seconds": reply["seconds"], "output_tokens": reply["output_tokens"]}


def canned_extract(payload):
    """Development shortcut (FAKE_LOCAL=1) so a trial's wiring can be debugged without a model call."""
    meds = json.loads(payload)["medications"]
    return {"raw": "", "parsed": {"medications": [{"name": m["name"], "dose": m["dose"], "frequency": m["frequency"]} for m in meds], "falls_last_year": 2, "identifiers_found": []}, "seconds": 0, "output_tokens": 0}


def check_extract(result, case):
    """Code, not the model, decides whether the extraction is usable."""
    got = [m.get("name") for m in (result.get("parsed") or {}).get("medications", [])]
    expected = [m["name"] for m in case["medications"]]
    return {"ok": got == expected, "expected": len(expected), "got": len(got), "falls_last_year": (result.get("parsed") or {}).get("falls_last_year"), "seconds": result["seconds"], "output_tokens": result["output_tokens"]}


def review_prompt(payload_text, extracted, feedback=""):
    instruction = (
        "你是老年科用药审查助手。依据 AGS Beers Criteria 2023 与 STOPP/START v3 审查下面的病例。"
        "输出一个 JSON 对象：sample_id, report_status(固定为 待审核), medication_list, risk_items, omission_items, "
        "functional_notes, disclaimer(写明：本报告由 AI 生成，仅供医生参考，不构成处方调整建议), unresolved。"
        "每条风险附 evidence:[{standard, clause}]。不要下达停药指令。"
    )
    text = instruction + "\n\n已脱敏病例：\n" + payload_text + "\n\n本地模型抽取结果：\n" + json.dumps(extracted, ensure_ascii=False)
    if feedback:
        text += "\n\n退回意见：" + feedback
    return text


def remote_request_count(log_path, thread):
    return len([entry for entry in RequestLog(log_path).read() if entry.get("thread") == thread])


def leaks_sent(log_path, mapping):
    """Independent evidence: what the stand-in actually received, checked against the identifier mapping."""
    leaks = {}
    for entry in RequestLog(log_path).read():
        found = leak_check(entry["content"], mapping)
        if found:
            leaks[entry["request_id"]] = found
    return leaks


NODES = ["prepare", "local_extract", "remote_review", "validate", "await_review", "finalize"]


class Io:
    """The six node bodies and the append-only event log, shared by every framework trial.
    Frameworks only decide how the nodes are wired and re-run; what happens inside a node is identical."""

    def __init__(self, out, port):
        self.out = Path(out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.port = port
        self.events = self.out / "events.jsonl"

    def log(self, thread, node, event, **extra):
        with self.events.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"t": round(time.time(), 3), "thread": thread, "node": node, "event": event, **extra}, ensure_ascii=False) + "\n")

    def prepare(self, thread):
        self.log(thread, "prepare", "start")
        payload, _mapping, leaks = build_payload(load_case())
        (self.out / thread).mkdir(parents=True, exist_ok=True)
        (self.out / thread / "payload.json").write_text(payload, encoding="utf-8")
        self.log(thread, "prepare", "end", leaks=leaks)
        if leaks:
            raise RuntimeError(f"leak gate tripped: {leaks}")
        return payload

    def local_extract(self, thread, payload):
        self.log(thread, "local_extract", "start")
        result = canned_extract(payload) if os.environ.get("FAKE_LOCAL") else local_extract(payload)
        check = check_extract(result, load_case())
        (self.out / thread / "extracted.json").write_text(json.dumps({**result, "check": check}, ensure_ascii=False, indent=1), encoding="utf-8")
        self.log(thread, "local_extract", "end", **check)
        if not check["ok"]:
            raise ValueError(f"local extraction failed validation: {check}")
        return {"medications": result["parsed"].get("medications"), "facts": {"falls_last_year": result["parsed"].get("falls_last_year")}, "identifiers_found": result["parsed"].get("identifiers_found")}

    def remote_review(self, thread, payload, extracted, feedback=""):
        self.log(thread, "remote_review", "start")
        try:
            client = OpenAI(base_url=f"http://127.0.0.1:{self.port}/v1", api_key="none", timeout=REMOTE_TIMEOUT_S, max_retries=0)
            response = client.chat.completions.create(
                model=REMOTE_MODEL_NAME,
                messages=[{"role": "user", "content": review_prompt(payload, extracted, feedback)}],
                extra_body={"metadata": {"thread": thread}},
            )
        except Exception as error:
            self.log(thread, "remote_review", "error", error=type(error).__name__)
            raise
        report = extract_json(response.choices[0].message.content)
        (self.out / thread / "draft_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        self.log(thread, "remote_review", "end", returned=bool(feedback))
        return report

    def validate(self, thread, report):
        self.log(thread, "validate", "start")
        shaped = isinstance(report, dict) and {"report_status", "medication_list", "risk_items"} <= set(report)
        result = grade(report, load_case(), load_gold()) if shaped else {"P1_structure": False}
        validation = {"shaped": shaped, "verdict": verdict(result), "risk_items": len(report.get("risk_items", [])) if shaped else 0}
        self.log(thread, "validate", "end", **validation)
        return validation

    def finalize(self, thread, report):
        final = dict(report, report_status="已审核（AI 审核员，非临床医生）")
        (self.out / thread / "final_report.json").write_text(json.dumps(final, ensure_ascii=False, indent=1), encoding="utf-8")
        self.log(thread, "finalize", "end")
        return final

    def artifacts(self, thread):
        return sorted(p.name for p in (self.out / thread).glob("*.json")) if (self.out / thread).exists() else []

    def executions(self, thread):
        lines = [json.loads(line) for line in self.events.read_text(encoding="utf-8").splitlines() if line.strip()] if self.events.exists() else []
        return {node: sum(1 for e in lines if e["thread"] == thread and e["node"] == node and e["event"] == "start") for node in NODES}

    def final_record(self, thread):
        report = json.loads((self.out / thread / "final_report.json").read_text(encoding="utf-8"))
        return {"node_executions": self.executions(thread), "remote_requests_received": remote_request_count(self.out / "remote_requests.jsonl", thread), "final_verdict": verdict(grade(report, load_case(), load_gold())), "risk_items": len(report.get("risk_items", [])), "final_status": report.get("report_status")}

    def leaks_sent(self):
        return leaks_sent(self.out / "remote_requests.jsonl", redact(load_case())[1])


from common import extract_json, grade, verdict  # noqa: E402  (kept at the end so the module stays import-light above)
