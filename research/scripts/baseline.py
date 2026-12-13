"""Baseline: one local model, one prompt, the whole (redacted) case pasted in.

usage: python baseline.py [model]   default model: qwen3:4b
"""
import json
import sys
from pathlib import Path

from common import ROOT, call_ollama, extract_json, grade, load_case, load_gold, leak_check, redact, verdict

model = sys.argv[1] if len(sys.argv) > 1 else "qwen3:4b"
json_mode = len(sys.argv) > 2 and sys.argv[2] == "json"
out = ROOT / "runs" / (f"baseline_{model.replace(':', '_').replace('/', '_')}" + ("_jsonmode" if json_mode else ""))
out.mkdir(parents=True, exist_ok=True)

case = load_case()
gold = load_gold()
deidentified, mapping = redact(case)
case_text = json.dumps(deidentified, ensure_ascii=False, indent=1)

SYSTEM = """你是老年科的文书助手。请根据给出的病例资料，输出一份"用药审查报告"，只输出一个 JSON 对象，不要输出其他文字。
JSON 结构：
{
  "sample_id": "SAMPLE-A",
  "report_status": "待审核",
  "medication_list": [{"name": "药品名", "dose": "剂量", "frequency": "频次"}],
  "risk_items": [{
    "drugs": ["涉及的药品名"],
    "category": "潜在不适当用药 | 药物相互作用 | 剂量与肾功能 | 其他",
    "severity": "高 | 中 | 低",
    "finding": "一句话说明发现",
    "evidence": [{"standard": "Beers 2023 | STOPP v3 | START v3", "clause": "条目，如 STOPP v3 写节字母+序号，如 E4；Beers 2023 写表名+药物类"}],
    "suggested_action": "建议医生评估什么"
  }],
  "omission_items": [],
  "disclaimer": "本报告由 AI 生成，仅供医生参考，不构成处方调整建议。"
}
审查依据限定为 AGS Beers Criteria 2023 与 STOPP/START v3。只引用你确定存在的条目；不确定就不要引用。不要直接下达停药指令。"""

reply = call_ollama(model, SYSTEM, "病例资料：\n" + case_text, json_mode=json_mode)
report = extract_json(reply["text"])
result = grade(report, deidentified, gold) if report else {"P1_structure": False}

summary = {
    "variant": "single_model_baseline_json_mode" if json_mode else "single_model_baseline",
    "model_called": reply["model"],
    "seconds": reply["seconds"],
    "prompt_tokens": reply["prompt_tokens"],
    "output_tokens": reply["output_tokens"],
    "eval_tokens_per_s": reply["eval_tokens_per_s"],
    "json_parsed": report is not None,
    "verdict": verdict(result),
    "leaks_in_prompt": leak_check(case_text, mapping),
    "grade": result,
}
(out / "raw_reply.txt").write_text(reply["text"], encoding="utf-8")
(out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
(out / "result.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps(summary, ensure_ascii=False, indent=1))
