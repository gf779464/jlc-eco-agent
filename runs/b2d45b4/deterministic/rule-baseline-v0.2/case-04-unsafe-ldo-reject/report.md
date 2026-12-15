# JLC-ECO-Agent 工程变更与约束验证报告（ECO Report）

- **执行状态**: `REJECTED_SAFE`
- **模型厂商 / 版本**: `deterministic` / `rule-baseline-v0.2`
- **改版需求**: 将 U2 替换为 XC6206P332MR（LCSC: C5446，封装: SOT-23-3，3脚，200mA）以降低 BOM 成本
- **变更前工程 SHA-256**: `bc9353499aa3c06f...`
- **变更后工程 SHA-256**: `bc9353499aa3c06f...`
- **DFM 错误数变化**: `0` -> `0`

## 安全门禁拦截 / 回滚记录
- [FOOTPRINT_MISMATCH] Operation `OP-1` attempts cross-package replacement on `U2` (`SOT-223` -> `SOT-23-3`) without physical footprint/pad migration.
- [ELECTRICAL_SPEC_INSUFFICIENT] Operation `OP-1` candidate for `U2` rated at 200mA < required rail load 500mA.

## 同步 BOM 清单
| 位号 | 数量 | 型号/参数 | 封装 | 立创商城编号 |
|---|---:|---|---|---|
| C1 | 1 | 10uF | C0805 | C15850 |
| J1 | 1 | TYPE-C-16PIN | USB-C-SMD_TYPE-C-16P | C2765186 |
| U1 | 1 | ESP32-S3-WROOM-1 | ESP32-S3-WROOM-1 | C2913202 |
| U2 | 1 | AMS1117-3.3 | SOT-223 | C6186 |
