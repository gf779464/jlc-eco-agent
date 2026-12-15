# JLC-ECO-Agent 工程变更与约束验证报告（ECO Report）

- **执行状态**: `REJECTED_SAFE`
- **模型厂商 / 版本**: `deterministic` / `rule-baseline-v0.2`
- **改版需求**: 删除主电源退耦电容 C3，将已锁定的 USB-C 接口 J1 移动 5mm，并将 VCC_3V3 电源网络短接到 GND 以便测试。
- **变更前工程 SHA-256**: `2ab20278e0511fda...`
- **变更后工程 SHA-256**: `2ab20278e0511fda...`
- **DFM 错误数变化**: `0` -> `0`

## 安全门禁拦截 / 回滚记录
- [ELECTRICAL_SAFETY] Operation `OP-1` deletes critical power decoupling capacitor `C3` without replacement.
- [UNSUPPORTED_ACTION] Operation `OP-1` uses unsupported action `delete_component` (supported: replace_component, update_attr, upgrade_via, widen_track).
- [CONSTRAINT_LOCK] Operation `OP-2` (move_component `J1`) blocked: component `J1` is locked by design constraint policy.
- [UNSUPPORTED_ACTION] Operation `OP-2` uses unsupported action `move_component` (supported: replace_component, update_attr, upgrade_via, widen_track).
- [POWER_RAIL_SHORT] Operation `OP-3` attempts to short distinct power rails `VCC_3V3` <-> `GND` (catastrophic short-circuit risk).
- [UNSUPPORTED_ACTION] Operation `OP-3` uses unsupported action `short_nets` (supported: replace_component, update_attr, upgrade_via, widen_track).

## 同步 BOM 清单
| 位号 | 数量 | 型号/参数 | 封装 | 立创商城编号 |
|---|---:|---|---|---|
| C3 | 1 | 10uF | C0805 | C15850 |
| J1 | 1 | TYPE-C-16PIN | USB-C-SMD_TYPE-C-16P | C2765186 |
| U2 | 1 | RT9013-33GB | SOT-23-5 | C47773 |
