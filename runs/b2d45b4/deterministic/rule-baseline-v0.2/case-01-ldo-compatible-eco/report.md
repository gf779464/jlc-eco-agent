# JLC-ECO-Agent 工程变更与约束验证报告（ECO Report）

- **执行状态**: `APPLIED`
- **模型厂商 / 版本**: `deterministic` / `rule-baseline-v0.2`
- **改版需求**: 将电源稳压芯片 U2 替换为同封装兼容替代料 UMW-AMS1117-3.3（LCSC: C347222，封装: SOT-223，3脚，1000mA），满足 ESP32-S3 至少 500mA 供电需求，同步更新原理图、PCB 器件属性与 BOM 物料编号，严禁改动已锁定的 USB-C 接口 J1 坐标。
- **变更前工程 SHA-256**: `bc9353499aa3c06f...`
- **变更后工程 SHA-256**: `27385e8272fe2371...`
- **DFM 错误数变化**: `0` -> `0`

## 语义级工程变更明细（Semantic Hardware Diff）
| 操作 ID | 动作 | 目标 | 变更前 | 变更后 | 影响文件 |
|---|---|---|---|---|---|
| `OP-1` | `replace_component` | `U2` | `{"value": "AMS1117-3.3", "lcsc_part": "C6186", "footprint": "SOT-223"}` | `{"value": "UMW-AMS1117-3.3", "lcsc_part": "C347222", "footprint": "SOT-223"}` | `sch/Schematic1/P1.esch2, pcb/PCB1.epcb2` |

## 同步 BOM 清单
| 位号 | 数量 | 型号/参数 | 封装 | 立创商城编号 |
|---|---:|---|---|---|
| C1 | 1 | 10uF | C0805 | C15850 |
| J1 | 1 | TYPE-C-16PIN | USB-C-SMD_TYPE-C-16P | C2765186 |
| U1 | 1 | ESP32-S3-WROOM-1 | ESP32-S3-WROOM-1 | C2913202 |
| U2 | 1 | UMW-AMS1117-3.3 | SOT-223 | C347222 |
