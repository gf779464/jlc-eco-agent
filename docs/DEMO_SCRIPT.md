# JLC-ECO-Agent 演示视频分镜与配音脚本（90–120 秒）

> **发布必填话题（标题/简介/标签均须原样保留）**：`#嘉立创EDA AI生态热身赛`  
> **推荐平台**：哔哩哔哩（公开可访问，无需露脸，macOS `Shift+Cmd+5` 录屏 + 剪映 AI 配音即可）  
> **参考标题**：`JLC-ECO-Agent：可验证的嘉立创EDA增量改版与DFM自修复闭环Agent #嘉立创EDA AI生态热身赛`

---

## 一键录屏前准备

```bash
cd /Users/ultra/.t3/projects/project-10/jlc_ai_eda_ecosystem/jlc-eco-agent
# 1. 确保官方 RA6E2 真板样例已缓存
python3 scripts/fetch_ra6e2_benchmark.py
# 2. 用浏览器/预览打开两张对比图，录屏时切换展示：
open docs/assets/self_repair_clearance_loop.svg docs/assets/ra6e2_pcb1_eco_diff.svg
# 3. 终端运行一键演示脚本（或加 GEMINI_API_KEY 演示真实 Gemini 3 Flash 调用）
PYTHONPATH=src python3 scripts/run_demo_walkthrough.py
```

---

## 分镜脚本（总计约 105 秒）

### 00:00 – 00:15｜痛点与项目定位（展示 GitHub README 首屏 + 两张 PCB 对比图）
- **画面**：打开 `https://github.com/gf779464/jlc-eco-agent` 首屏，依次扫过架构图和两张 SVG 铜皮对比图。
- **配音**：
  > 大家好，这是参加嘉立创 EDA AI 生态热身赛的作品 **JLC-ECO-Agent**。平时硬件工程师做板卡 Rev1 到 Rev2 增量改版时，最怕 AI 直接改图破坏已锁定的接插件、高速差分对，或者在多板工程里误改另一块 PCB。JLC-ECO-Agent 专注解决一个核心问题：**不仅能自动改版，还能独立验证改版正确、并证明没有破坏原设计**。

### 00:15 – 00:35｜核心技术一：真实官方多板 RA6E2 工程无损解析与跨板隔离（展示 `ra6e2_pcb1_eco_diff.svg` + Scene 4）
- **画面**：展示官方开源 5.6MB 多板工程 `RA6E2-eprj3` 的 `PCB1.epcb2` 渲染图，以及终端 Scene 4 输出。
- **配音**：
  > 我们直接针对嘉立创官方开源多板工程 **RA6E2** 做无损解析。真实 `.eprj3` 里两份 PCB 存在 485 个重复图元 ID。如果直接指定修改 `e1002`，系统立刻识别歧义并安全拦截；加上作用域 `pcb/PCB1.epcb2::e1002` 后，精准加宽目标走线，同时保证 `PCB1_1` 与全部 350 多个 `PAD_NET` 焊盘连接零改动，未触及文件字节 100% 一致。

### 00:35 – 01:05｜核心技术二（高光）：拥挤邻线 DFM 撞间距回滚 → 次轮自修复闭环（展示 `self_repair_clearance_loop.svg` + Scene 2）
- **画面**：切到三栏对比图 `self_repair_clearance_loop.svg`，并展示终端 Scene 2 的 `attempts` 轨迹。
- **配音**：
  > 这是最体现 Agent 价值的闭环场景。4 层板 `SPI_CLK` 细线只有 0.071 毫米，低于嘉立创 0.09 毫米标准工艺，但旁边仅 0.198 毫米就是异网 `I2C_SDA`。第一轮规划尝试按常规加宽到 0.127 毫米，局部铜间距引擎立刻算出净间距跌到 0.0838 毫米，触发原子回滚并给出精确安全上界 0.1146 毫米；第二轮 Agent 读取几何证据，自动收敛到 0.112 毫米，DFM 错误从 4 降为 0、净间距达标 0.0913 毫米，且已锁定的 `USB_DP/USB_DM` 高速差分对零改动。

### 01:05 – 01:25｜核心技术三：异常对抗与电气规格安全门禁（展示 Scene 3 + Case 4）
- **画面**：终端展示 Scene 3 与 Case 4 拦截输出。
- **配音**：
  > 面对危险或错误指令——比如要求删除主电源退耦电容、移动锁定 USB-C 接插件、短接 3.3V 与 GND，或者给需要 500 毫安的 ESP32-S3 换入仅 200 毫安且跨封装的 LDO——安全门禁会全部精准拦截、绝不重试绕过，全目录 SHA-256 哈希前后完全一致，原工程零损坏。

### 01:25 – 01:45｜生态交付与实测总结（展示 `BENCHMARK_SUMMARY.md` + `SKILL.md` + 18/18 单测）
- **画面**：切到 [runs/BENCHMARK_SUMMARY.md](../runs/BENCHMARK_SUMMARY.md) 展示 Google `gemini-3-flash-preview` 4/4 全通过记录，以及 7 工具 stdio MCP Server 列表。
- **配音**：
  > 项目零第三方依赖，支持 CLI、SKILL 和 7 工具标准 stdio MCP Server，已用 Google Gemini 3 Flash 跑通全部 4 大旗舰案例并归档完整审计日志，18 项自动化回归测试全部通过。欢迎前往 GitHub 仓库一键复现试用，谢谢观看！
