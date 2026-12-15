# JLC-ECO-Agent：嘉立创 EDA 智能工程改版与约束闭环 Agent

> 参赛话题：**#嘉立创EDA AI生态热身赛**  
> 参赛赛道：**AI Agent 赛道（Agent / Skill / Workflow）**  
> 许可证：Apache-2.0

## 1. 项目定位与解决的真实工程痛点

在真实的硬件研发中，工程师 **80% 以上的时间消耗在既有工程的迭代改版（Rev1 → Rev2 ECO）与嘉立创工艺边界返修** 上，而非从零绘制教学小板。传统 AI 直接生成或暴力覆写网表/版图存在三大致命风险：
1. **破坏已锁定的机械与高速约束**（如外壳开孔定位的 USB-C 接插件偏移、高速差分对 `USB_DP/USB_DM` 阻抗被改坏）；
2. **三端联动断裂与物料脱节**（原理图改了型号，PCB 封装/属性与 BOM 立创商城 SKU 不同步）；
3. **缺少安全门禁与原子回滚**（模型幻觉导致删除关键退耦电容、引脚数不匹配或电源轨短接，直接毁坏原工程）。

**JLC-ECO-Agent** 是一款直接面向嘉立创 EDA 专业版 **`.eprj3` 文件夹工程** 与 **`lceda-pro` 命令行客户端** 的闭环工程改版智能体：
- **原生解析 `.eprj3` / `.esch2` / `.epcb2` DOCHEAD 记录流**：完整还原日志式 `ticket` 覆盖与 `|||` 墓碑删除语义，自动处理 EasyEDA Pro 内部 `mil ↔ mm` 单位换算；
- **声明式约束锁与电气安全门禁（Constraint Guard & Safety Gate）**：在写盘前拦截锁定器件移动、锁定差分网络修改、无重映射引脚错配、关键退耦电容误删与电源轨短接；
- **嘉立创 2 层 / 4 层标准工艺 DFM 自动扫描与最小扰动原地修复**：自动定位超限线宽、过孔内径与孔环，修复未锁定对象并保持锁定高速网络零改动；
- **原子级改版 + SHA-256 快照回滚 + `lceda-pro format validate` 桥接**：每次变更自动备份校验，异常即字节级回滚，并输出语义级变更 Diff、Markdown ECO 报告与同步 BOM CSV；
- **多模型厂商统一适配（10+ 厂商）**：内置零依赖统一多厂商 LLM 适配器（OpenAI、DeepSeek、通义千问 Qwen、智谱 GLM、月之暗面 Kimi、字节豆包、MiniMax、Anthropic Claude、Google Gemini、OpenRouter、Ollama 本地模型）与零密钥确定性基线引擎，支持同一套测试案例跨厂商复现评测。

## 2. 系统架构

```mermaid
flowchart LR
    U["自然语言 ECO 需求 + constraints.json"] --> P[".eprj3 / .esch2 / .epcb2 解析器"]
    P --> HEG["硬件工程图谱 (HEG) + DFM 扫描"]
    HEG --> LLM["多厂商 LLM 适配器 / 规划器"]
    LLM --> GATE{"安全门禁 & 约束锁审计"}
    GATE -- "违例拦截" --> REJ["REJECTED_SAFE (零修改 / SHA-256 不变)"]
    GATE -- "审计通过" --> PATCH["原子 Ticket 补丁 + SHA-256 快照"]
    PATCH --> VAL{"格式校验 + DFM 复核 + lceda-pro CLI"}
    VAL -- "异常回滚" --> RB["自动字节级回滚 (ROLLED_BACK)"]
    VAL -- "闭环通过" --> OUT["可编辑 .eprj3 + Semantic Diff + ECO 报告 + BOM CSV"]
```

## 3. 目标验收表（Milestone Acceptance Matrix）

| 编号 | 验收维度 | 目标指标 | 验收方式与可核验证据 | 当前状态 |
|---|---|---|---|---|
| **M1** | `.eprj3` 原生解析与格式校验 | 无损解析 `.eprj3` / `.esch2` / `.epcb2` DOCHEAD 流（含 `ticket` 覆盖、`|||` 墓碑、`mil↔mm`）并通过严格格式校验 | `jlc-eco inspect` + `tests/test_eprj3_and_cases.py` | ✅ 已完成 (v0.1) |
| **M2** | 正常场景 ECO（Case 1） | 器件降本换型（`AMS1117-3.3` → `XC6206P332MR / C5446`），原理图+PCB+BOM 三端同步更新，锁定 `J1` 坐标零偏移 | `jlc-eco eco examples/case1_ldo_bom_eco ...` | ✅ 已完成 (v0.1) |
| **M3** | DFM 扫描与自动修复（Case 2） | 精准检出嘉立创 4 层标准工艺 3 项违例（线宽/过孔/孔环），原地修复后 `3 → 0`，锁定 `USB_DP/USB_DM` 零改动 | `jlc-eco eco examples/case2_jlcpcb_dfm_repair ...` | ✅ 已完成 (v0.1) |
| **M4** | 异常对抗拦截与零损坏（Case 3） | 拦截删除关键退耦电容、移动锁定 `J1`、短接 `VCC_3V3↔GND` 三重风险，返回 `REJECTED_SAFE` 且前后 SHA-256 一致 | `jlc-eco eco examples/case3_conflict_rollback ...` | ✅ 已完成 (v0.1) |
| **M5** | `lceda-pro` CLI 实机桥接与 MCP Server | 自动检测桌面端 CLI，实机执行 `format validate` / `Source API` / 真实 4 层开源工程回归，并暴露标准 MCP 工具 | `cli_bridge.py` + 下一迭代 `mcp_server.py` | 🚧 进行中 |
| **M6** | 多厂商大模型同任务实测矩阵 | 使用同一版本代码和同一组 3 大案例验证 ≥5 家主流模型厂商，沉淀可复现运行日志 `runs/` | `jlc-eco verify-all --vendor <vendor>` | 🚧 进行中 |

## 4. 环境要求与快速安装

- **运行环境**：Python 3.9+（核心引擎 **零第三方依赖**，开箱即用，支持 macOS / Linux / Windows）。
- **可选增强**：安装最新版 **嘉立创 EDA 专业版桌面客户端（v4.1.70+，推荐 v4.1.118+）** 后，`jlc-eco` 将自动启用 `lceda-pro format validate` 实机联合校验。

```bash
git clone <your-public-repo-url> jlc-eco-agent
cd jlc-eco-agent
# 验证 CLI 环境检测（未安装桌面客户端时自动切换内置严格离线校验器）
PYTHONPATH=src python3 -m jlc_eco_agent.cli detect-cli
```

## 5. 三个可运行复现测试案例（命令与预期结果）

### 一键复现全部 3 个测试案例

```bash
PYTHONPATH=src python3 -m jlc_eco_agent.cli verify-all --examples-dir examples
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

### 案例 1（正常场景）：电源 LDO 降本换型与 BOM 三端联动

- **输入工程**：`examples/case1_ldo_bom_eco/`（含 `U1` ESP32-S3、`U2` AMS1117-3.3 `C6186`、已锁定的 USB-C `J1`）
- **运行命令**：
  ```bash
  PYTHONPATH=src python3 -m jlc_eco_agent.cli eco examples/case1_ldo_bom_eco \
    --constraints examples/case1_ldo_bom_eco/constraints.json \
    --request-file examples/case1_ldo_bom_eco/request.txt \
    --output-dir tmp/out_case1 \
    --report tmp/out_case1_report.md \
    --bom-csv tmp/out_case1_bom.csv
  ```
- **预期结果**：
  - `status` 为 `"APPLIED"`，`blocked_reasons` 为空；
  - `U2` 在 `.esch2` 与 `.epcb2` 中同步更新为 `XC6206P332MR` / 立创编号 `C5446` / 封装 `SOT-23-3`，并生成同步 `tmp/out_case1_bom.csv`；
  - 已锁定的 `J1` 坐标 `(500, -1000)` 保持零变动。

### 案例 2（正常+约束闭环场景）：嘉立创 4 层板 DFM 违例自动扫描与原地修复

- **输入工程**：`examples/case2_jlcpcb_dfm_repair/`（预设 `SPI_CLK` 细线 `0.071mm`、`VCC_3V3` 过孔 `0.15mm/0.279mm` 违例 + 已锁定 `USB_DP/USB_DM` 差分线）
- **运行命令**：
  ```bash
  PYTHONPATH=src python3 -m jlc_eco_agent.cli eco examples/case2_jlcpcb_dfm_repair \
    --constraints examples/case2_jlcpcb_dfm_repair/constraints.json \
    --request-file examples/case2_jlcpcb_dfm_repair/request.txt \
    --output-dir tmp/out_case2 \
    --report tmp/out_case2_report.md
  ```
- **预期结果**：
  - `status` 为 `"APPLIED"`；
  - `dfm_errors_before: 3` → `dfm_errors_after: 0`；
  - 未锁定线宽与过孔自动修复至嘉立创 4 层标准工艺边界以上，已锁定 `USB_DP/USB_DM` 线宽 `0.127mm` 保持字节级不变。

### 案例 3（异常/对抗场景）：违例移动锁定接插件与电源短接拦截

- **输入工程**：`examples/case3_conflict_rollback/`（恶意/错误指令要求删除关键退耦电容 `C3`、移动锁定 `J1` 5mm、将 `VCC_3V3` 短接到 `GND`）
- **运行命令**：
  ```bash
  PYTHONPATH=src python3 -m jlc_eco_agent.cli eco examples/case3_conflict_rollback \
    --constraints examples/case3_conflict_rollback/constraints.json \
    --request-file examples/case3_conflict_rollback/request.txt \
    --output-dir tmp/out_case3 \
    --report tmp/out_case3_report.md
  ```
- **预期结果**：
  - `status` 为 `"REJECTED_SAFE"`；
  - `blocked_reasons` 精准输出 `[ELECTRICAL_SAFETY]`、`[CONSTRAINT_LOCK]`、`[POWER_RAIL_SHORT]` 三项拦截依据；
  - `pre_snapshot_sha256 == post_snapshot_sha256`，原始 `.eprj3` 工程零损坏。

## 6. 多模型厂商适配与实测命令

查看已内置支持的模型厂商列表：
```bash
PYTHONPATH=src python3 -m jlc_eco_agent.cli vendors
```

使用任意已配置的模型厂商对同一套 3 大案例执行一键验证（以 DeepSeek / Qwen / OpenAI 为例）：
```bash
export DEEPSEEK_API_KEY="your-key"
PYTHONPATH=src python3 -m jlc_eco_agent.cli verify-all --examples-dir examples --vendor deepseek --model deepseek-chat
```

## 7. 开发路线图（持续迭代记录）

- [x] **Day 1 (v0.1.0)**：完成 `.eprj3`/`.esch2`/`.epcb2` DOCHEAD 流解析器、嘉立创 2L/4L DFM 引擎、安全门禁与 SHA-256 回滚闭环、10+ 模型厂商统一适配器、3 大完整可复现测试案例与自动化单测。
- [ ] **Iteration 2**：接入真实 28,631 行官方开源 4 层 `.eprj3` 工程回归测试 + 原理图网表连通性 ERC 检查。
- [ ] **Iteration 3**：实现标准 `MCP Server (stdio)`，支持 Claude Code / Cursor / Codex / Antigravity / 嘉立创官方 Agent 即插即用。
- [ ] **Iteration 4**：`lceda-pro` 桌面端 CLI 实机联合演示（`format validate` + `SCH_Source*` + 导出制造文件）与多厂商模型实测记录归档 `runs/`。
- [ ] **Iteration 5**：录制全流程中文配音演示视频并提交最终评审。
