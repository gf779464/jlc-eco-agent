# JLC-ECO-Agent 工程变更与约束验证报告（ECO Report）

- **执行状态**: `APPLIED`
- **模型厂商 / 版本**: `deterministic` / `rule-baseline-v0.2`
- **改版需求**: 按嘉立创 4 层标准工艺（最小线宽 0.09mm、最小过孔内径 0.20mm、最小孔环 0.075mm）扫描整板 DFM 违例并自动原地修复，严禁改动已锁定的 USB_DP / USB_DM 高速差分网络。
- **变更前工程 SHA-256**: `8608c8cff1b015b5...`
- **变更后工程 SHA-256**: `c256fb8d3116f81c...`
- **DFM 错误数变化**: `4` -> `0`

## 语义级工程变更明细（Semantic Hardware Diff）
| 操作 ID | 动作 | 目标 | 变更前 | 变更后 | 影响文件 |
|---|---|---|---|---|---|
| `OP-1` | `widen_track` | `pcb/PCB1.epcb2::tr_spi_clk` | `{"width_mm": 0.0711}` | `{"width_mm": 0.112}` | `pcb/PCB1.epcb2` |
| `OP-2` | `upgrade_via` | `pcb/PCB1.epcb2::via_pwr_1` | `{"hole_mm": 0.1499, "diameter_mm": 0.2794}` | `{"hole_mm": 0.2, "diameter_mm": 0.4}` | `pcb/PCB1.epcb2` |

## 同步 BOM 清单
| 位号 | 数量 | 型号/参数 | 封装 | 立创商城编号 |
|---|---:|---|---|---|
| J1 | 1 | TYPE-C-16PIN | USB-C-SMD_TYPE-C-16P | C2765186 |
| U1 | 1 | STM32G431CBU6 | UFQFPN-48 | C529332 |
