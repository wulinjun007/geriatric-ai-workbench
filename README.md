# 一份病例，二十个工作台

把一份 82 岁老人、13 种用药的**虚构**病例，交给 GitHub 上 20 个 AI 工作流：先立金标准，再逐项取证，最后在本机试跑，看谁接得住、谁看得清、断了能不能续。

- 站点：本站根目录（GitHub Pages）
- 设计说明：[DESIGN.md](./DESIGN.md)
- 可复现材料：`research/` — 金标准、试跑脚本、事件日志、每个项目的取证文件

## 这不是医疗器械

样例病人是虚构的；金标准没有经过临床医生审定；试跑里的“审核员”是 AI。任何内容都不能用于调整真实患者的用药。

## 数据来源

- 国家统计局《2022—2025 年国民经济和社会发展统计公报》
- 国家卫健委《2025 年我国卫生健康事业发展统计公报》
- 民政部、全国老龄办《2025 年度国家老龄事业发展公报》
- AGS Beers Criteria 2023（DOI 10.1111/jgs.18372）
- STOPP/START criteria v3（DOI 10.1007/s41999-023-00777-y）

检索日期 2026-12-13。GitHub 星标、版本与许可取自 GitHub API；许可以 LICENSE 原文为准。

## 复现

```bash
cd research
python scripts/build_site_data.py        # 由 scoring.json + 取证文件生成站点数据
python scripts/trial_langgraph.py 1 runs/langgraph 18767
python scripts/trial_langgraph.py 2 runs/langgraph 18767
python scripts/trial_dbos.py 1 runs/dbos 18775
python scripts/trial_dbos.py 2 runs/dbos 18775
```

试跑需要本机 Ollama 与 `qwen3:4b`；“远程模型”由一个会记录请求的本地替身端点扮演（无付费凭证）。
