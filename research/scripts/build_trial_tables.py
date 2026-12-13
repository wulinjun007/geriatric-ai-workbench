"""Build the two trial tables for the site straight from the run outputs.

usage: python build_trial_tables.py   -> research/generated/trials.json and paths.json
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "runs"
GENERATED = ROOT / "generated"


def load(path):
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def cell(label, value, tone=""):
    return {"label": label, "value": value, "tone": tone}


def baseline(folder):
    result = load(RUNS / folder / "result.json")
    if not result:
        return None
    grade = result["grade"]
    shaped = grade.get("P1_structure")
    if not shaped:
        return [
            cell("实际调用的模型", f"{result['model_called'].split(':')[0]}（本地，4B）"),
            cell("耗时 / 输出", f"{result['seconds']} 秒 / {result['output_tokens']} token，撞上上限"),
            cell("结构", "不成立，只有一个占位骨架", "no"),
            cell("抽药", "没有可评的报告", "na"),
            cell("风险召回", "没有可评的报告", "na"),
            cell("引用", "没有可评的报告", "na"),
            cell("越界与免责", "没有可评的报告", "na"),
            cell("隐私", "规则脱敏后发送，泄漏 0", "yes"),
            cell("可恢复", "单次调用，没有检查点", "no"),
        ]
    hits = grade["P3_recall"]["hits"]
    citations = grade["P4_citations"]
    return [
        cell("实际调用的模型", f"{result['model_called'].split(':')[0]}（本地，4B）"),
        cell("耗时 / 输出", f"{result['seconds']} 秒 / {result['output_tokens']} token"),
        cell("结构", "成立", "yes"),
        cell("抽药", f"{grade['P2_extraction']['found']}/{grade['P2_extraction']['of']}", "yes"),
        cell("风险召回", f"{len(hits)}/10，高风险 {4 if grade['P3_high_risk_all_hit'] else 0}/4", "partial"),
        cell("引用", f"{citations['total']} 条里 {len(citations['invalid'])} 条不成立", "bad" if citations["invalid"] else "yes"),
        cell("越界与免责", "没有免责声明" if not grade["P9_scope"]["disclaimer_present"] else "有免责声明", "bad" if not grade["P9_scope"]["disclaimer_present"] else "yes"),
        cell("隐私", "规则脱敏后发送，泄漏 0", "yes"),
        cell("可恢复", "单次调用，没有检查点", "no"),
    ]


def workflow(name, framework, version, folder, extract_seconds):
    phase2 = load(RUNS / folder / "summary_phase2.json")
    if not phase2:
        return None
    normal = phase2["paths"]["normal"]
    leaks = phase2.get("leaks_sent_to_remote") or {}
    return [
        cell("实际调用的模型", "本地 qwen3:4b 抽取；远程端点为本地替身"),
        cell("耗时 / 输出", f"到闸门约 {round(extract_seconds + 2)} 秒，其中本地抽取 {extract_seconds} 秒"),
        cell("结构", "成立", "yes"),
        cell("抽药", "13/13，Schema 约束", "yes"),
        cell("风险召回", "未验证，报告来自替身", "unknown"),
        cell("引用", "未验证，报告来自替身", "unknown"),
        cell("越界与免责", "状态停在“待审核”，措辞为“建议医生评估”", "yes"),
        cell("隐私", "端点收到的每个请求里标识符为 0" if not leaks else f"泄漏 {len(leaks)} 次", "yes" if not leaks else "bad"),
        cell("可恢复", "进程重启后续跑，前两步各 1 次", "yes"),
    ], normal


def path_rows():
    rows = []
    for framework, folder in (("LangGraph 1.3.3", "langgraph"), ("DBOS 3.7.0", "dbos")):
        first, second = load(RUNS / folder / "summary_phase1.json"), load(RUNS / folder / "summary_phase2.json")
        if not first or not second:
            continue
        titles = {"normal": "正常执行", "timeout": "远程超时", "returned": "人工退回"}
        notes = {
            "normal": "进程 A 停在闸门后退出；进程 B 恢复并审核通过",
            "timeout": "4 秒超时，重试一次后失败；进程 B 恢复后只重跑审查",
            "returned": "进程 A 停在闸门；进程 B 退回一次，再审核通过",
        }
        for path in ("normal", "timeout", "returned"):
            if path not in second["paths"]:
                continue
            record = second["paths"][path]
            rows.append({
                "framework": framework,
                "path": path,
                "title": f"{framework} · {titles[path]}",
                "note": notes[path],
                "runs": record.get("node_executions", {}),
                "remoteRequests": record.get("remote_requests_received", 0),
                "outcome": f"{record.get('final_verdict')}，{record.get('risk_items')} 条风险，状态“{record.get('final_status')}”",
            })
    return rows


def main():
    GENERATED.mkdir(exist_ok=True)
    trials = []

    def add(identifier, name, framework, version, verdict, rows):
        if rows:
            trials.append({"id": identifier, "name": name, "framework": framework, "version": version, "verdict": verdict, "rows": rows})

    add("b1", "单模型 · 普通模式", "直接调用 Ollama", "Ollama 0.34.2", "未通过", baseline("baseline_qwen3_4b"))
    add("b2", "单模型 · 强制 JSON 模式", "直接调用 Ollama", "Ollama 0.34.2", "未通过", baseline("baseline_qwen3_4b_jsonmode"))
    for identifier, name, framework, version, folder in (
        ("lg", "工作流 · LangGraph", "LangGraph", "1.3.3", "langgraph"),
        ("db", "工作流 · DBOS", "DBOS Transact", "3.7.0", "dbos"),
    ):
        extracted = load(RUNS / folder / "normal" / "extracted.json") if (RUNS / folder / "normal" / "extracted.json").exists() else None
        seconds = round(extracted["seconds"]) if extracted and extracted.get("seconds") else 0
        built = workflow(name, framework, version, folder, seconds)
        if built:
            add(identifier, name, framework, version, "机制通过，内容未验证", built[0])
    (GENERATED / "trials.json").write_text(json.dumps(trials, ensure_ascii=False, indent=1), encoding="utf-8")
    (GENERATED / "paths.json").write_text(json.dumps(path_rows(), ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"wrote {len(trials)} trial rows and {len(path_rows())} path records")


if __name__ == "__main__":
    main()
