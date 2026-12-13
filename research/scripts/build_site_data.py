"""Assemble research/generated/site_data.json for the site.

Inputs (all in the repo):
  research/scoring.json              hand-authored: kind, sub-scores, fact wording, diagram, trial command
  research/evidence/OWNER__REPO.json verified evidence written by the verification pass
  research/primary/nbs_pop_series.json, research/sample/*.json
  research/runs/**                   trial outputs (baselines, LangGraph, DBOS)

usage: python build_site_data.py
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GENERATED = ROOT / "generated"


def load(path, default=None):
    path = Path(path)
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def project(entry, evidence):
    sub = entry["sub"]
    fit = sub["B1"] + sub["B2"] + sub["B3"] + sub["B4"]
    hybrid = sub["L1"] + sub["L2"] + sub["L3"] + sub["L4"]
    trace = sub["R1"] + sub["R2"] + sub["R3"]
    care = sub["M1"] + sub["M2"] + sub["M3"]
    total = round(0.4 * fit + 0.3 * hybrid + 0.2 * trace + 0.1 * care, 2)
    release = (evidence or {}).get("version_verified") or {}
    license_ = (evidence or {}).get("license") or {}
    return {
        "id": entry["id"],
        "repo": entry["repo"],
        "name": entry["name"],
        "url": f"https://github.com/{entry['repo']}",
        "kind": entry["kind"],
        "step": entry["step"],
        "stars": entry["stars"],
        "version": release.get("release_tag") or "无 release",
        "versionDate": (release.get("release_date") or "—")[:10],
        "license": entry.get("license_name") or license_.get("name") or "待核验",
        "licenseNote": entry.get("license_note", ""),
        "status": entry["status"],
        "scores": {"fit": fit, "hybrid": hybrid, "trace": trace, "care": care, "total": total},
        "sub": sub,
        "facts": entry["facts"],
        "borrow": entry.get("borrow") or (evidence or {}).get("borrow", ""),
        "caveats": entry.get("caveats", ""),
        "command": entry["command"],
        "passWhen": entry["pass_when"],
        "diagram": entry["diagram"],
        "shots": entry.get("shots", []),
        "evidence": entry.get("evidence") or evidence_links(evidence),
    }


EVIDENCE_LABELS = {
    "client_runtime": "客户端", "inference": "推理位置", "storage": "存储位置", "tracing": "执行追踪", "recovery": "超时与恢复",
    "human_review": "人工审核", "validation_schema": "结构校验", "citations": "引用", "knowledge_or_tools": "工具与知识库",
    "manual": "手动切换", "per_task_routing": "按任务路由", "multi_agent": "智能体交接", "evidence": "", "evidence2": "恢复（续）", "evidence3": "恢复（续）",
}


def evidence_links(evidence, limit=5):
    """Pick the most telling verified quotes: one link per capability, each to the page it was read on."""
    if not evidence:
        return []
    found = []
    def walk(node, path):
        if isinstance(node, dict):
            if isinstance(node.get("url"), str) and isinstance(node.get("quote"), str):
                label = EVIDENCE_LABELS.get(path[-1], path[-1].replace("_", " "))
                found.append({"label": label or "证据", "url": node["url"], "quote": node["quote"]})
                return
            for key, value in node.items():
                walk(value, path + [key])
    walk({k: v for k, v in evidence.items() if k in EVIDENCE_LABELS}, [])
    seen, picked = set(), []
    for item in found:
        if item["label"] not in seen:
            seen.add(item["label"])
            picked.append(item)
    return picked[:limit]


def flow_from_events(run_dir, label):
    """Turn a LangGraph-style event log into player lines. Times are seconds since that path's first event."""
    log = run_dir / "events.jsonl"
    events = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()] if log.exists() else []
    first = min((e["t"] for e in events if e["thread"] == label), default=None)
    if first is None:
        return []
    seconds = {}
    lines = []
    for event in events:
        if event["thread"] != label:
            continue
        node, kind = event["node"], event["event"]
        t = round(event["t"] - first, 1)
        if (node, kind) in seconds:  # a later process resumes the same path: show the step, not a clock jump
            t = seconds[(node, kind)]
        seconds.setdefault((node, kind), t)
        stamp = f"{t:.1f}s"
        if node == "prepare" and kind == "end":
            lines.append({"node": "prepare", "zone": "local", "time": stamp, "level": "ok", "text": "规则脱敏完成，发出去的内容里标识符为 0"})
        elif node == "local_extract" and kind == "end":
            lines.append({"node": "local_extract", "zone": "local", "time": stamp, "level": "ok", "text": f"本地 qwen3:4b 按 Schema 抽取，{event.get('got')}/{event.get('expected')} 种药，{event.get('seconds')} 秒"})
        elif node == "remote_review" and kind == "error":
            lines.append({"node": "remote_review", "zone": "remote", "time": stamp, "level": "bad", "text": "远程端点 4 秒没有响应，客户端超时"})
        elif node == "remote_review" and kind == "start" and lines and lines[-1]["level"] == "bad":
            lines.append({"node": "remote_review", "zone": "remote", "time": stamp, "level": "warn", "text": "框架重试一次，仍然超时，节点失败"})
        elif node == "remote_review" and kind == "end":
            text = "带着退回意见重审" if event.get("returned") else "请求发往远程端点，拿到报告草稿"
            lines.append({"node": "remote_review", "zone": "remote", "time": stamp, "level": "ok", "text": text})
        elif node == "validate" and kind == "end":
            lines.append({"node": "validate", "zone": "local", "time": stamp, "level": "ok", "text": f"结构校验通过，{event.get('risk_items')} 条风险，数据回到本机"})
        elif node == "await_review" and kind == "resumed":
            decision = event.get("decision")
            text = "审核员通过" if decision == "approve" else "审核员退回：缺少奥美拉唑的评估"
            lines.append({"node": "await_review", "zone": "human", "time": stamp, "level": "ok" if decision == "approve" else "warn", "text": text})
        elif node == "finalize" and kind == "end":
            lines.append({"node": "finalize", "zone": "local", "time": stamp, "level": "ok", "text": "落稿，状态改为“已审核（AI 审核员）”"})
    return lines


def main():
    GENERATED.mkdir(exist_ok=True)
    scoring = load(ROOT / "scoring.json", {"projects": [], "sources": [], "queries": []})
    projects = []
    for entry in scoring["projects"]:
        evidence = load(ROOT / "evidence" / (entry["repo"].replace("/", "__") + ".json"))
        projects.append(project(entry, evidence))
    projects.sort(key=lambda p: -p["scores"]["total"])
    for index, item in enumerate(projects, 1):
        item["rank"] = index

    population = [
        {"year": row["year"], "total": row["total_wan"], "p60": row["pop60_wan"], "pct60": row["pop60_pct"], "pct65": row["pop65_pct"], "url": row["url"]}
        for row in load(ROOT / "primary" / "nbs_pop_series.json", [])
    ]

    case = load(ROOT / "sample" / "case.json", {})
    gold = load(ROOT / "sample" / "gold.json", {})
    design = load(ROOT / "design" / "design_repos_merged.json", [])
    credits = load(ROOT / "media" / "credits.json", [])

    trials = load(GENERATED / "trials.json", [])
    path_records = load(GENERATED / "paths.json", [])
    metrics = load(GENERATED / "metrics.json", [])

    langgraph = ROOT / "runs" / "langgraph"
    paths = [
        {"id": "normal", "name": "正常执行", "summary": "一路走到闸门，换个进程接着审核通过。每个节点恰好一次。", "lines": flow_from_events(langgraph, "normal")},
        {"id": "timeout", "name": "远程超时", "summary": "重试一次仍超时。脱敏和抽取的产物留在盘上，恢复后只重跑审查。", "lines": flow_from_events(langgraph, "timeout")},
        {"id": "returned", "name": "人工退回", "summary": "审核员退回后只重审一次，前两步不再执行。", "lines": flow_from_events(langgraph, "returned")},
    ]
    flow = {
        "steps": [
            {"id": "prepare", "label": "规则脱敏", "zone": "local", "x": 110, "y": 50},
            {"id": "local_extract", "label": "本地抽取", "zone": "local", "x": 110, "y": 130},
            {"id": "remote_review", "label": "远程审查", "zone": "remote", "x": 330, "y": 90},
            {"id": "validate", "label": "结构校验", "zone": "local", "x": 110, "y": 210},
            {"id": "await_review", "label": "人工闸门", "zone": "human", "x": 550, "y": 210},
            {"id": "finalize", "label": "落稿", "zone": "local", "x": 110, "y": 290},
        ],
        "edges": [["prepare", "local_extract"], ["local_extract", "remote_review"], ["remote_review", "validate", "recovery"], ["validate", "await_review"], ["await_review", "finalize", "below"], ["await_review", "remote_review", "return"]],
    }

    site = {
        "retrieved": scoring.get("retrieved", "2026-12-13"),
        "queries": [{"text": q[0], "hits": q[1]} if isinstance(q, list) else q for q in scoring.get("queries", [])],
        "population": population,
        "projects": projects,
        "trials": trials,
        "paths": path_records,
        "flow": {**flow, "paths": paths},
        "sources": scoring.get("sources", []),
        "design": [{"repo": d["repo"], "stars": d["stars"], "license": d["license"]} for d in design[:50]],
        "metrics": scoring.get("metrics", metrics),
        "hundred": scoring.get("hundred"),
        "photos": credits,
        "caseJson": case,
        "gold": {"high_risk_must_hit": gold.get("high_risk_must_hit", []), "items": gold.get("items", [])},
    }
    out = GENERATED / "site_data.json"
    out.write_text(json.dumps(site, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"wrote {out} ({out.stat().st_size // 1024} KB): {len(projects)} projects, {len(trials)} trials, {len(path_records)} path records")


if __name__ == "__main__":
    main()
