# JLC-ECO-Agent 多厂商实测验收汇总（Benchmark Summary）

- **已归档实测记录数**：`1`
- **实测全通过的独立大模型厂商数（可计入赛事兼容性加分）**：`0` （待接入真实模型 API Key 运行补齐）

> 说明：严格区分「独立大模型厂商（Direct LLM Vendor）」与「零密钥离线确定性基线（Offline CI Baseline）」，离线基线仅用于 CI 回归，不计入多厂商兼容性加分。

| Commit | 厂商 | 类型 | 模型版本 | 通过案例 | 自修复触发 | 全量通过 | 复现命令 |
|---|---|---|---|---:|---|---|---|
| `b2d45b4` | `deterministic` | 离线基线/网关 | `rule-baseline-v0.2` | 4/4 | ✅ | ✅ PASS | `PYTHONPATH=src python3 -m jlc_eco_agent.cli benchmark --vendor deterministic --model rule-baseline-v0.2 --examples-dir examples --runs-dir runs` |
