# JLC-ECO-Agent：面向已有硬件工程的可验证增量改版 Agent

> 参赛话题：**#嘉立创EDA AI生态热身赛**  
> 参赛赛道：**AI Agent 赛道（Agent / Skill / Workflow）**  
> 公开仓库：`https://github.com/gf779464/jlc-eco-agent` · 许可证：Apache-2.0 · 演示脚本：[`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md)

### 实测效果一览（局部铜间距自修复闭环 & 官方 RA6E2 真板渲染）

![局部铜间距自修复闭环对比](docs/assets/self_repair_clearance_loop.svg)

![官方 RA6E2 PCB1 作用域 ECO 与 PAD_NET 铜皮渲染](docs/assets/ra6e2_pcb1_eco_diff.svg)

## 1. 核心定位与差异化价值

在硬件研发中，大量高频工作集中在既有板卡的**增量改版（Rev1 → Rev2 ECO）**与**面向制造工艺边界的局部返修**。直接让大模型修改网表或版图面临三个工程难题：
1. **误伤既有设计约束**：改版时无意偏移已锁定的外壳开孔接插件、破坏高速差分对，或在多板工程中因重复图元 ID 误改另一块 PCB；
2. **电气与物理兼容性缺位**：仅修改文字属性却忽略封装/焊盘差异或器件额定电流不足（如在 ESP32-S3 500mA 供电轨上错误换入 200mA LDO）；
3. **缺少独立验证与回滚保障**：无法区分“成功执行”与“空操作/未命中/引入新违例”，异常写入后难以恢复原工程。

**JLC-ECO-Agent** 聚焦 **“验证改版是否正确，并证明没有破坏原设计”**：
- **多 `DOCHEAD` 作用域无损解析与写回**：原生解析嘉立创 EDA 专业版 `.eprj3` / `.esch2` / `.epcb2` / `.ecfg` 日志式记录流（支持 `SCH_PAGE`、`DEVICE`、`SYMBOL`、`FOOTPRINT`、`PCB` 文档作用域、子 `ATTR` 读写、`ticket` 墓碑语义及未修改字节原样保留）；
- **强安全门禁与电气/封装兼容审计**：拦截锁定器件（含 `update_attr` 绕过）、跨封装无迁移替换、额定电流低于供电轨要求、多板重复 ID 歧义操作、不支持动作、走线/过孔缩窄、关键退耦电容删除与电源轨短接；
- **严格成功判据与全目录 SHA-256 回滚**：空操作返回 `NO_CHANGE`（绝不假报 `APPLIED`），禁止 `--output-dir` 覆盖源目录或其祖先目录；写盘后若出现格式回归、新增 DFM 违例、受保护对象变化或 `lceda-pro` CLI 校验失败，自动字节级回滚至变更前快照；
- **多厂商模型统一适配与离线基线分离**：内置 OpenAI / DeepSeek / 通义千问 Qwen / 智谱 GLM / Kimi / 豆包 / MiniMax / Anthropic Claude / Google Gemini 等协议适配器（明确区分直接模型厂商、聚合网关与零密钥离线 CI 基线）。

## 2. 系统架构

```mermaid
flowchart LR
    U["自然语言 ECO 需求 + constraints.json"] --> P[".eprj3 多 DOCHEAD 无损解析器"]
    P --> HEG["作用域对象索引 + 工艺 DFM 扫描"]
    HEG --> LLM["多厂商 LLM 规划器 / 离线 CI 基线"]
    LLM --> GATE{"安全门禁 & 封装/电流/锁审计"}
    GATE -- "空操作" --> NC["NO_CHANGE"]
    GATE -- "拦截" --> REJ["REJECTED_SAFE (零修改)"]
    GATE -- "通过" --> PATCH["隔离候选工程最小补丁 + 全目录快照"]
    PATCH --> VAL{"格式校验 + DFM 无回归 + 受保护对象核验 + lceda-pro CLI"}
    VAL -- "任一失败" --> RB["自动字节级回滚 (ROLLED_BACK)"]
    VAL -- "全部通过" --> OUT["候选 .eprj3 + Semantic Diff + ECO 报告 + BOM CSV"]
```

## 3. 目标验收表（诚实区分当前验证层级）

| 编号 | 验收维度 | 目标指标 | 当前验证层级与状态 |
|---|---|---|---|
| **M1** | `.eprj3` 多 `DOCHEAD` 无损解析与安全门禁 | 作用域隔离、未改字节保留、空计划/锁绕过/路径重叠/故障注入回滚全拦截 | ✅ 夹具 + 故障注入单测通过 |
| **M2** | 兼容器件替换与不兼容拒绝（Case 1） | 同封装/足额电流替换（`UMW-AMS1117-3.3 / C347222`）三端联动；200mA/跨封装 `XC6206P332MR` 明确拦截 | ✅ 夹具闭环通过（离线基线） |
| **M3** | 嘉立创 4 层工艺 DFM 修复（Case 2） | 检出 4 项工艺违例（线宽/孔径/外径/孔环）并修复至 0，锁定 `USB_DP`/`USB_DM` 零变动 | ✅ 夹具闭环通过（离线基线） |
| **M4** | 冲突拦截与写后故障回滚（Case 3） | 拦截删除关键退耦电容、移动锁定 `J1`、电源轨短接；注入 CLI 失败/文件损坏触发全目录回滚 | ✅ 夹具 + 故障注入通过 |
| **M5** | 官方真实开源工程（RA6E2）回归 | 固定上游 Commit 的多板真实工程：零改动往返字节一致、子 `ATTR` 修改 `R1`、跨板 `e1002` 歧义拦截与作用域隔离 | ✅ 官方真实工程回归通过 |
| **M6** | 连通性图谱 + 局部间距回归 + 自修复 Agent + stdio MCP | `PAD_NET` 连通性不变量核验、邻近异网铜间距计算、首轮撞间距回滚→次轮自修复闭环、7 工具标准 stdio MCP Server | ✅ 17/17 自动化测试通过（含 RA6E2 真板 + MCP 进程实测） |
| **M7** | 真实大模型同任务实测归档 + 实机 `lceda-pro` + 演示视频 | 真实独立厂商实测日志 `runs/`（已完成 **Google Gemini `gemini-3-flash-preview` 4/4 全通过**）；待补齐实机 `lceda-pro` 截图与 90~120 秒演示视频 | 🚧 进行中（已验证 1 家独立厂商：Google Gemini） |

## 4. 环境要求与快速开始

- **运行环境**：Python 3.9+（核心引擎零第三方依赖，支持 macOS / Linux / Windows）。
- **可选增强**：安装最新版 **嘉立创 EDA 专业版桌面客户端（v4.1.70+，推荐 v4.1.118+）** 后自动启用 `lceda-pro format validate` 实机联合校验。

```bash
PYTHONPATH=src python3 -m jlc_eco_agent.cli detect-cli
# 下载并校验固定的官方 RA6E2-eprj3 回归样例（缓存至 gitignored tmp/benchmarks/）
python3 scripts/fetch_ra6e2_benchmark.py
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m jlc_eco_agent.cli verify-all --examples-dir examples
# 启动标准 stdio MCP Server（暴露 7 个工程工具）
PYTHONPATH=src python3 -m jlc_eco_agent.mcp_server
```

## 5. 内置测试案例运行命令与预期输出

> 注意：CLI 默认拒绝原地修改源工程，推荐始终传入独立的 `--output-dir`（程序会严格校验输出目录与源工程目录不重叠、非父子关系）。

### 案例 1（正常兼容替换 + 电气不兼容拒绝对照）
```bash
PYTHONPATH=src python3 -m jlc_eco_agent.cli eco examples/case1_ldo_bom_eco \
  --constraints examples/case1_ldo_bom_eco/constraints.json \
  --request-file examples/case1_ldo_bom_eco/request.txt \
  --output-dir tmp/out_case1 \
  --report tmp/out_case1_report.md \
  --bom-csv tmp/out_case1_bom.csv
```
- **预期结果**：`status == "APPLIED"`，`U2` 在 `.esch2` 与 `.epcb2` 及 BOM CSV 中同步更新为 `UMW-AMS1117-3.3` / `C347222` / `SOT-223`，锁定 `J1` 坐标与料号零变化；若改请求换入 200mA `SOT-23-3` 的 `XC6206P332MR`，则触发 `[FOOTPRINT_MISMATCH]` + `[ELECTRICAL_SPEC_INSUFFICIENT]` 安全拒绝。

### 案例 2（嘉立创 4 层标准工艺 DFM 扫描与约束内修复）
```bash
PYTHONPATH=src python3 -m jlc_eco_agent.cli eco examples/case2_jlcpcb_dfm_repair \
  --constraints examples/case2_jlcpcb_dfm_repair/constraints.json \
  --request-file examples/case2_jlcpcb_dfm_repair/request.txt \
  --output-dir tmp/out_case2 \
  --report tmp/out_case2_report.md
```
- **预期结果**：`status == "APPLIED"`，`dfm_errors_before: 4 → dfm_errors_after: 0`，仅写入 `pcb/PCB1.epcb2`（原理图零改动），锁定 `USB_DP`/`USB_DM` 保持不变。

### 案例 3（异常/对抗指令拦截与全目录 SHA-256 零损坏）
```bash
PYTHONPATH=src python3 -m jlc_eco_agent.cli eco examples/case3_conflict_rollback \
  --constraints examples/case3_conflict_rollback/constraints.json \
  --request-file examples/case3_conflict_rollback/request.txt \
  --output-dir tmp/out_case3 \
  --report tmp/out_case3_report.md
```
- **预期结果**：`status == "REJECTED_SAFE"`，拦截 `[CONSTRAINT_LOCK]`、`[ELECTRICAL_SAFETY]`、`[POWER_RAIL_SHORT]`，前后全目录 SHA-256 一致。

## 6. 多厂商同任务一键评测与 `runs/` 审计归档

对同一 Commit 版本和同一组 4 大旗舰案例（兼容换型、拥挤邻线 DFM 自修复闭环、危险指令拦截、200mA 不兼容 LDO 拦截）执行评测并归档全部运行证据至 `runs/<commit>/<vendor>/<model>/`：

```bash
# 零密钥离线基线归档（用于 CI 回归，不计入多厂商加分）
PYTHONPATH=src python3 -m jlc_eco_agent.cli benchmark --vendor deterministic --runs-dir runs

# 独立大模型厂商实测归档（示例：DeepSeek / Qwen / GLM / Kimi / OpenAI / Gemini）
export DEEPSEEK_API_KEY="your-key"
PYTHONPATH=src python3 -m jlc_eco_agent.cli benchmark --vendor deepseek --model deepseek-chat --runs-dir runs
```

实测汇总自动生成于 [`runs/BENCHMARK_SUMMARY.md`](runs/BENCHMARK_SUMMARY.md)。
