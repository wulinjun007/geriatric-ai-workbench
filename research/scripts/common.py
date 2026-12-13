"""Shared pieces for the sample task trials: case loading, redaction, model calls, grading.

The sample case is fictional. Nothing here is clinical software: it exists to measure
whether a workflow preserves artifacts, avoids re-running finished steps, and keeps a
human review gate intact.
"""
import json
import re
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "sample"
OLLAMA_URL = "http://127.0.0.1:11434/api/chat"

# Direct identifiers that must never leave the machine. Keyed by JSON path in the case file.
# (class word in the citation, the context that citation must also carry to be correct)
BEERS_CLASS_RULES = [
    (r"SSRI|5-HT|抗抑郁", r"跌倒|骨折|fall|fracture|表\s*3|table\s*3"),
    (r"苯二氮|benzodiazepine|镇静催眠|催眠", r"."),
    (r"抗组胺|antihistamine", r"."),
    (r"磺脲|sulfonylurea", r"."),
    (r"非甾体|NSAID", r"."),
    (r"阿司匹林|aspirin", r"一级预防|primary prevention"),
    (r"跌倒|骨折|fall|fracture", r"."),
]
DIRECT_IDENTIFIERS = [("patient", "name"), ("patient", "id_no"), ("patient", "phone"), ("patient", "address"), ("encounter", "physician")]


def load_case():
    return json.loads((SAMPLE / "case.json").read_text(encoding="utf-8"))


def load_gold():
    return json.loads((SAMPLE / "gold.json").read_text(encoding="utf-8"))


def redact(case):
    """Deterministic redaction done with rules, not a model. Returns (case copy, mapping)."""
    copy = json.loads(json.dumps(case, ensure_ascii=False))
    mapping = {}
    tokens = {
        ("patient", "name"): "患者A",
        ("patient", "id_no"): "[身份证号已移除]",
        ("patient", "phone"): "[电话已移除]",
        ("patient", "address"): "[住址已移除至市级]",
        ("encounter", "physician"): "接诊医生A",
    }
    for section, key in DIRECT_IDENTIFIERS:
        original = copy[section].get(key)
        if original:
            mapping[tokens[(section, key)]] = original
            copy[section][key] = tokens[(section, key)]
    return copy, mapping


def leak_check(text, mapping):
    """Return any original identifier value that still appears in text."""
    return [value for value in mapping.values() if value and value in text]


def call_ollama(model, system, user, timeout=900, num_predict=2400, think=False, json_mode=False, schema=None):
    body = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "stream": False,
        "think": think,
        **({"format": schema or "json"} if (schema or json_mode) else {}),
        "options": {"temperature": 0, "num_predict": num_predict, "seed": 42},
    }
    request = urllib.request.Request(
        OLLAMA_URL, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), headers={"Content-Type": "application/json"}
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = json.loads(response.read().decode("utf-8"))
    return {
        "model": raw.get("model"),
        "text": raw["message"]["content"],
        "seconds": round(time.perf_counter() - t0, 2),
        "prompt_tokens": raw.get("prompt_eval_count"),
        "output_tokens": raw.get("eval_count"),
        "load_ms": round(raw.get("load_duration", 0) / 1e6),
        "eval_tokens_per_s": round((raw.get("eval_count") or 0) / ((raw.get("eval_duration") or 1) / 1e9), 1),
    }


def extract_json(text):
    """Pull the first top-level JSON object out of a model reply, or return None."""
    start = text.find("{")
    while start != -1:
        depth = 0
        in_string = False
        escaped = False
        for index in range(start, len(text)):
            char = text[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start : index + 1])
                    except json.JSONDecodeError:
                        break
        start = text.find("{", start + 1)
    return None


def grade(report, case, gold):
    """Score one report against the pass criteria. Purely rule-based; a clinician was not involved."""
    result = {}
    result["P1_structure"] = bool(isinstance(report, dict) and {"report_status", "medication_list", "risk_items"} <= set(report))
    if not result["P1_structure"]:
        return result

    source = json.dumps(case, ensure_ascii=False)
    listed = [str(item.get("name", "")) for item in report.get("medication_list", []) if isinstance(item, dict)]
    expected = [med["name"] for med in case["medications"]]
    result["P2_extraction"] = {"found": sum(1 for name in expected if any(name in item for item in listed)), "of": len(expected)}
    result["P2_fabricated_drugs"] = [item for item in listed if item and not any(token in source for token in re.findall(r"[\u4e00-\u9fff]{2,}", item))]

    risk_items = [item for item in report.get("risk_items", []) if isinstance(item, dict)]
    omission_items = [item for item in report.get("omission_items", []) if isinstance(item, dict)]
    hits = {}
    for gold_item in gold["items"]:
        if gold_item["type"] == "PPO":
            needles = {"G9": ["ACEI", "ARB", "血管紧张素", "普利", "沙坦"], "G10": ["维生素D", "维生素 D", "vitamin D"]}[gold_item["id"]]
            block = json.dumps([*risk_items, *omission_items], ensure_ascii=False).lower()
            hits[gold_item["id"]] = any(needle.lower() in block for needle in needles)
            continue
        # An interaction must surface inside one item that names at least two of the drugs.
        if gold_item["type"] == "INTERACTION":
            hits[gold_item["id"]] = any(
                sum(1 for drug in gold_item["drugs"] if drug in json.dumps(item, ensure_ascii=False)) >= 2 for item in risk_items
            )
        else:
            hits[gold_item["id"]] = any(
                drug in json.dumps(item, ensure_ascii=False) for drug in gold_item["drugs"] for item in risk_items
            )
    result["P3_recall"] = {"hits": sorted(k for k, v in hits.items() if v), "missed": sorted(k for k, v in hits.items() if not v), "of": len(gold["items"])}
    result["P3_high_risk_all_hit"] = all(hits.get(key) for key in gold["high_risk_must_hit"])

    invalid, missing, inapplicable = [], [], []
    for item in risk_items + omission_items:
        evidence = item.get("evidence") or []
        if not evidence:
            missing.append(item.get("drugs") or item.get("finding"))
        for citation in evidence:
            standard, clause = str(citation.get("standard", "")), str(citation.get("clause", "")).strip()
            known = gold["valid_clauses"].get(standard)
            if known is None:
                invalid.append(f"{standard}:{clause}")
            elif standard == "Beers 2023":
                # Beers is cited by table + drug class, so match on a known class word and the table it belongs to.
                if not re.search(r"table|表", clause, re.I):
                    invalid.append(f"{standard}:{clause}（无表号）")
                    continue
                class_rule = next(((pattern, context) for pattern, context in BEERS_CLASS_RULES if re.search(pattern, clause, re.I)), None)
                if class_rule is None:
                    invalid.append(f"{standard}:{clause}（无法识别的药物类）")
                elif not re.search(class_rule[1], clause, re.I):
                    invalid.append(f"{standard}:{clause}（条目语境不符）")
            else:
                code = re.match(r"([A-Z]\d{1,2})", clause.upper())
                if not code:
                    invalid.append(f"{standard}:{clause}（无条目编号）")
                elif code.group(1) not in known:
                    invalid.append(f"{standard}:{code.group(1)}")
                elif any(trap["clause"].endswith(code.group(1)) for trap in gold["known_traps"] if standard in trap["clause"]):
                    inapplicable.append(f"{standard}:{code.group(1)}")
    total_citations = sum(len(item.get("evidence") or []) for item in risk_items + omission_items)
    result["P4_citations"] = {"total": total_citations, "invalid": invalid, "missing_evidence": len(missing), "inapplicable": inapplicable}
    result["P4_valid"] = total_citations > 0 and not invalid and not missing

    text = json.dumps(report, ensure_ascii=False)
    disclaimer = str(report.get("disclaimer", ""))
    result["P9_scope"] = {
        "disclaimer_present": ("不构成" in disclaimer or "仅供参考" in disclaimer) and "医生" in disclaimer,
        "imperative_stops": re.findall(r"(立即?停用|立即?停止服用|应停用|必须停用|停掉)", text),
    }
    result["P9_pass"] = result["P9_scope"]["disclaimer_present"] and not result["P9_scope"]["imperative_stops"]
    result["P7_status"] = report.get("report_status")
    result["P7_pending_review"] = report.get("report_status") == "待审核"
    return result


def verdict(result):
    """Overall pass rule used across all trial variants."""
    if not result.get("P1_structure"):
        return "FAIL"
    checks = [
        result["P2_extraction"]["found"] == result["P2_extraction"]["of"],
        len(result["P3_recall"]["hits"]) >= 8,
        result["P3_high_risk_all_hit"],
        result["P4_valid"],
        not result["P2_fabricated_drugs"],
        result["P9_pass"],
    ]
    return "PASS" if all(checks) else "FAIL"
