# 变更记录

## 2026-10-12：脱氧渣六组分与 100:1 自动换算

- 需求：保持 100g 钢液基准，初始渣为 1g；六项质量份自动换算，并校验异常输入。
- 原实现：只有 CaO/Al₂O₃/SiO₂ 三项克数输入，脱氧预设合计 3g；没有固定 10:1 的代码常量。
- 变更：新增 `slag_parts`，入队前校验并复制为实际 `slag` 克数；历史读取不缩放；脱硫不改配比。六项质量份与换算值保存在同一任务 JSON 内，无数据库迁移。
- 模板：保留原 `.equi` / 原宏；非零 MnO/FeO/MgO 使用官方 SET REACTANT ADD/MASS 扩展宏。MgO 场景补充 FToxid 物种和相选择；不手改旧 `.equi` 的物种编号。真实结果必须通过初始质量和钢液目标核对。
- 默认配比：保留旧 CaO:Al₂O₃:SiO₂ = 1.5:0.5:1 的相对比例，新增三项默认 0；自动换算为合计 1g，不预设未经确认的工艺配方。
- 回归：质量份按比例缩放结果一致；拒绝缺项、负数、空值、非数字、NaN/Inf、全零、溢出/下溢、钢液质量不符；核对历史兼容、液渣 MgO 解析、API 入队及宏传值。测试使用隔离的临时数据库与工作目录。
- 本地结果：`python -m pytest backend/tests -q` 为 53 passed；`node --check frontend/js/app.js` 通过。Edge 浏览器验证六项提交、前端异常拦截、新历史质量份与克数回显、旧历史保留 3g，以及脱硫仍为 5g；900px 视口无横向溢出。浏览器与测试结果均为 Mock/合成 XML。
- 边界：本地 Mock / 合成 XML 测试不证明现场 FactSage 相平衡正确。现场须核对 MgO、尖晶石及其他固相、Al/Si 目标约束，与手工 Equilib 结果对照。
- 代码恢复点：标签 `backup/factsage-before-slag100-20261012`，提交 `5bc1503714abd8ce46ffd3e16c0dfba314acd48e`。不包含被 Git 忽略的运行数据库、work 或 dist。
- 恢复代码：先保存后续改动，再执行 `git switch -c codex/restore-before-slag100 backup/factsage-before-slag100-20261012`。保留本次开发分支，可随时切回，不使用 reset 或覆盖历史。
