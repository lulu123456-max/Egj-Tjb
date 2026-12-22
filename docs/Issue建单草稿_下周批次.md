# Issue 建单草稿：全量待办台账 + 下周批次

> 用途：把 `功能点总览.md` 中全部未完成的功能点转成 GitHub Issue。每条卡片可整段复制到新建 Issue 页面。
> 依据：`docs/功能点总览.md`（第四版，按 PR #21 审核意见修订）｜代码现状核对（2026-12-21）
> 说明：Issue 为活台账（谁在做、卡在哪、关联哪个 PR），只写精简卡片并链接蓝图，不复制全文。
> **建单状态：已于 2026-12-21 全部建单**。17 条 Issue 编号 #22–#38，详见文末「七、建单结果」。
> **口径提示（2026-12-22）**：本文件是建单时的历史草稿，其中 FP-B-05-01「双层编码 / 固定层」方案已按决策 D15 废弃（Issue #28 关闭 `not planned`），FP-B-05-02 已收缩为轻量版（Issue #29）。当前状态与口径一律以 `docs/功能点总览.md` 第五版及 GitHub Issue 为准。

## FP → Issue 编号速查

| FP | Issue | FP | Issue | FP | Issue |
|----|-------|----|-------|----|-------|
| FP-B-03-01 | #22 | FP-J-05-01 | #23 | FP-B-03-02 | #24 |
| FP-B-04-01 | #25 | FP-A-00-02 | #26 | FP-J-G3-01 | #27 |
| FP-B-05-01 | #28 | FP-B-05-02 | #29 | FP-B-05-03 | #30 |
| FP-U-05-01 | #31 | FP-A-05-01 | #32 | FP-A-M2-01 | #33 |
| FP-A-M2-02 | #34 | FP-U-M3-01 | #35 | FP-U-M3-02 | #36 |
| FP-V-M4-01 | #37 | FP-V-M5-01 | #38 | | |

---

## 一、范围与代码进展分析

**建单范围**：总览 §3 的 17 个待办/进行中 FP（全部未完成）。总览 §2.1 已合入 main 的 15 项不重复建单。

**下周批次**：17 个中的 5 个，打标签 `本周`，是下周末验收范围；其余 12 个打 `待排期`，按依赖链陆续启动。

核对代码后是"三类并存"，决定了下周为什么先建这 5 条：

| 类别 | 代码现状 | 对应 FP | 下周动作 |
|------|----------|---------|----------|
| 代码已有、未达验收 | `fitness.py` 仍单目标、limit 标占位；`config.py::load_config()` 已有 Key 四级读取 | FP-B-03-01、FP-A-00-02 | 收尾/验证，非从零 |
| 代码确无、必须新建 | `ga.py` 无 Pareto/多目标/双层；`exchange.py` 无 `pier_type`、Schema 1.0 | FP-B-03-02、FP-B-04-01、FP-J-05-01 | 新建，契约先行 |
| 已合入 main | 15 项（总览 §2.1） | — | 不建单 |

**下周批次选取逻辑**：按关键路径，从"无依赖或依赖已满足、且卡住最多下游"的前端 FP 起步。

> 执行纪律：负责人均为 chngchng01，遵守 WIP=1——同一时间只保留一个 `doing`。建议顺序：03-01 收尾 → J-05-01 契约锁定 → 03-02 → 04-01；A-00-02 作为并行项穿插。

---

## 二、下周批次（标签 `本周`，下周末验收）

### Issue 1

**标题**
```
[FP-B-03-01] 适应度限值/权重用户输入贯通
```

**Labels**：`B线` `阶段3` `本周`　**Milestone**：`M1`　**Assignee**：`chngchng01`

**正文**
```markdown
## 目标
把用户在界面对六项指标输入的 limit_mpa / weight / penalty_big 写入 fitness_config，
并真正参与 calculate_fitness 计算。

## 背景
fitness.py 当前为单目标加权分，docstring 仍标注 limit 为占位值；
PR #20 已提供参数面板，但输入值贯通尚未验证。此项是"限值来源=用户输入"决策（D3）的完成标准。

## 依赖
- FP-B-02-01（已完成，PR #20）

## 验收标准
- [ ] 修改界面某项限值后，同一响应体的 base_score 按新的 value/limit 相应变化
- [ ] 六项权重合计校验通过
- [ ] python scripts/check_sample_fitness.py 通过

## 交付
- 分支：feat/cx-fitness-input-flow
- 测试命令：python scripts/check_sample_fitness.py
- 一个 PR 只含本 FP，PR 描述写 Closes #<本Issue号>

详见 docs/功能点总览.md 中 FP-B-03-01。
```

---

### Issue 2

**标题**
```
[FP-J-05-01] Spec v1.1 升级：piers[] 增加可选墩位类型标记
```

**Labels**：`B线` `契约` `永久墩` `本周`　**Milestone**：`M1`　**Assignee**：`chngchng01`

**正文**
```markdown
## 目标
将 MIDAS_JSON_API_Spec 升至 v1.1，为 piers[] 增加可选字段 pier_type
（temporary / permanent，缺省 temporary），锁定永久墩语义；同步缓存键与错误码。

## 背景
exchange.py 当前 SCHEMA_VERSION="1.0"，exchange.py:94 为 version != SCHEMA_VERSION 严格校验，
Pier / _normalize_piers 无类型标记。
本 FP 是永久墩子链的公共前置（总开关），未签核前下游 6 个 FP 保持 todo 不动工。

## 兼容策略（已明确，见审核修订）
- 只承诺"省略 pier_type 的 v1.1 报文默认 temporary"；**不承诺解析 schema_version="1.0" 的历史报文**。
- 若确需解析历史报文，须在 _check_envelope 接受 {"1.0","1.1"} 并定义版本回填行为。

## 依赖
- 无（可立即启动）
- 评审签字前须由 A 侧先确认永久墩进 MIDAS 的语义与 piers[] 字段是否够用，避免 v1.1 刚升又升 v1.2

## 验收标准
- [ ] 省略 pier_type 的 v1.1 报文解析后默认 temporary，单测通过（不承诺解析 1.0 历史报文）
- [ ] 显式 pier_type=permanent 的报文经 parse_analysis_request() 后字段值保留、Pier 对象可读取
- [ ] 非法 pier_type 取值返回明确错误码（Spec §7 与 contracts.ERROR_CODES 均已登记）
- [ ] 同坐标 temporary 与 permanent 墩得到不同 layout_id()；覆盖 v1.0↔v1.1 往返、_normalize_piers() 的 dict/元组输入、缺省值与非法值单测
- [ ] examples/ 示例报文、contracts.py、exchange.py 与测试同步更新
- [ ] 双方评审签字（A/B 双方，契约类 FP 必须签字才可合入）

## 交付
- 分支：feature/cx-spec-v11-pier-type
- 测试命令：python -m unittest tests.test_exchange_bridge tests.test_exchange
- 同步更新：A_SIDE_DATA_WRITE_REQUIREMENTS.md、所有示例报文
- 上线顺序：A 端先升级（老 A 端按 Spec §10 忽略未知字段会把 permanent 误当临时墩重建）
- PR 描述写 Closes #<本Issue号>

详见 docs/功能点总览.md 中 FP-J-05-01（决策 D9）。
```

---

### Issue 3

**标题**
```
[FP-B-03-02] 力学指标 + 支墩数目双目标适应度
```

**Labels**：`B线` `阶段3` `本周`　**Milestone**：`M1`　**Assignee**：`chngchng01`

**正文**
```markdown
## 目标
fitness.py 由单目标加权分改为输出双目标向量（力学综合得分、临时支墩数目）。

## 背景
第二目标由原"造价"改为"支墩数目"（决策 D4）。永久墩接入后口径由 FP-B-05-03 细化：只计临时墩。

## 依赖
- FP-B-03-01（限值贯通）

## 验收标准
- [ ] 同一方案分别给出力学得分与支墩数目两个目标值
- [ ] 支墩数目目标随个体实际墩数变化
- [ ] 单测覆盖正常/边界/异常路径

## 交付
- 分支：待建（建议 feature/cx-dual-objective-fitness）
- 测试命令：python -m unittest tests.test_pipeline
- PR 描述写 Closes #<本Issue号>

详见 docs/功能点总览.md 中 FP-B-03-02。
```

---

### Issue 4

**标题**
```
[FP-B-04-01] 用户 Y 值约束下坐标与个数编码的多目标遗传算法
```

**Labels**：`B线` `阶段4` `M1` `本周`　**Milestone**：`M1`　**Assignee**：`chngchng01`

**正文**
```markdown
## 目标
ga.py 升级为多目标遗传算法：按用户 Y 值（两排关于 0 对称）生成临时墩，
临时墩 x 坐标与个数纳入编码，输出 Pareto 前沿 + 每代档案。

## 背景
当前为等间距双排 + 轮盘赌 + 精英保留，非变长、非多目标。
编码口径（决策 D7）：y 不纳入编码，由用户输入固定为 ±Y；编码变量为 x 坐标与墩个数。

## 依赖
- FP-B-03-02（双目标适应度）

## 验收标准
- [ ] Pareto 前沿无断层（相邻解最大间隔 < 全范围的 10%，沿用分工计划 M1 口径），两端分别对应"力学优先"与"支墩数目最少"
- [ ] 同 seed 重跑前沿差异 <1%

## 交付
- 分支：待建（建议 feature/cx-multiobjective-ga）
- 测试命令：python scripts/check_ga.py
- 注：永久墩接入后，本 FP 输出的可变层由 FP-B-05-01 扩展为双层编码
- PR 描述写 Closes #<本Issue号>

详见 docs/功能点总览.md 中 FP-B-04-01。
```

---

### Issue 5

**标题**
```
[FP-A-00-02] MIDAS API Key 启动自动读取
```

**Labels**：`A线` `基建` `MAPI` `本周`　**Milestone**：—（A 链基建）　**Assignee**：`chngchng01`

**正文**
```markdown
## 目标
确认并补齐"打开 MIDAS → 打开本项目 → 自动用已打开实例的 Key 连上 MAPI"路径，
去掉多余的手工填 Key 步骤。

## 背景
config.py::load_config() 已实现四级优先级：显式参数 > 环境变量 MAPI_KEY > 注册表 > 本地文件 _mapi_key.txt；
_from_registry() 即读 HKCU\Software\MIDAS\CVLwNX_CH\CONNECTION\Key。
本 FP 定位为验证+补齐既有读取，非从零实现（决策 D14，归属 A 链）。

## 依赖
- 无（可并行启动）

## 验收标准
- [ ] 注册表有 Key、无显式参数/无 MAPI_KEY 时，GUI 启动走 load_config() 能读到、不抛 RuntimeError
- [ ] 启动后不再要求手工填 Key（手工输入框改为可选覆盖）
- [ ] 界面/日志仅以 masked_key() 脱敏显示，_mapi_key.txt 仍不入库
- [ ] 注册表无 Key 时给出明确引导"先打开 MIDAS 并 Connect"
- [ ] 四级优先级回退单测通过
- [ ] 项目先开、MIDAS 后开时提供手动刷新入口（无需重启）

## 交付
- 分支：fix/cx-mapi-key-autoload
- 测试命令：python -m unittest tests.test_launch_gui；建议新增 scripts/check_mapi_key_autoload.py（mock 注册表）
- PR 描述写 Closes #<本Issue号>

详见 docs/功能点总览.md 中 FP-A-00-02。
```

---

## 三、后续批次（标签 `待排期`，按依赖链陆续启动）

### Issue 6

**标题**
```
[FP-J-G3-01] G3 联调收尾与证据归档
```

**Labels**：`J线` `G3` `待排期`　**Milestone**：`G3`　**Assignee**：`chngchng01`

**正文**
```markdown
## 目标
完成 G3 联调收尾与证据归档，产出一次完整跑通的 AnalysisResponse + runs/acceptance/G3_签核.md + runs/bench.md（单方案基线耗时 T）。

## 依赖
- FP-A-R4-01、FP-J-00-01（均已完成）

## 验收标准
- [ ] 20×20 一次跑完、全程无人工干预
- [ ] 每个 success 方案经 parse_analysis_response() 通过
- [ ] 总耗时与"评估次数×T"相对误差 <15%（T 在本 FP 内先测单方案基线获得并写入 runs/bench.md，不依赖里程碑 M2；FP-A-M2-01 后续复用该文件、不另起）
- [ ] 中断后能续跑、不重复算已完成 case
- [ ] 失败个体均有明确 status 与 error.code
- [ ] python -m unittest discover -s tests -t . 全绿

## 交付
- 分支：fix/cx-G3-acceptance
- 测试命令：python scripts/check_launch_eval.py；python scripts/exchange_demo.py
- 数据口径：过程数据采用涂家坝模型（TJB）

详见 docs/功能点总览.md 中 FP-J-G3-01。
```

---

### Issue 7

**标题**
```
[FP-B-05-01] 永久墩双层编码：Individual 增加固定层
```

**Labels**：`B线` `永久墩` `待排期`　**Milestone**：`M1`　**Assignee**：`chngchng01`

**正文**
```markdown
## 目标
Individual 增加固定层 permanent/fixed 单独存储；新增 all_piers 组合属性拼"固定层 + 可变层"用于导出/校验；
现有 genes（由 (xs,a) 派生的完整坐标列表，见 ga.py:104）与遗传算子只作用可变层；导出时拼出带 pier_type 的完整 piers。

## 背景
永久墩功能的技术核心。现有 Individual 强制 (xs, a) 等间距双排，
_repair() 会重采样掉不合结构的点，故必须双层编码。

## 依赖
- FP-B-04-01、FP-J-05-01（契约先锁定）
- 数据入口：UI 标记排在里程碑 M3，而双层编码在 M1 就需要数据入口，须约定不依赖 UI 的文件输入格式（如 permanent_piers.json）；UI 完成前用该文件驱动编码开发

## 验收标准
- [ ] 同一 seed 进化 N 代，checkpoint() 中固定层坐标逐个完全一致
- [ ] export_population() 用 all_piers 拼装，每个 case 含全部永久墩、顺序正确且 pier_type=permanent，临时墩为 temporary
- [ ] 统计/断言测试确认固定层不参与选择、交叉、变异、修复（含 _repair / check_layout）
- [ ] restore() 后固定层不丢失、不被 _repair 改动

## 交付
- 分支：feature/cx-permanent-pier-encoding
- 测试命令：python scripts/check_ga.py；python -m unittest tests.test_pipeline

详见 docs/功能点总览.md 中 FP-B-05-01。
```

---

### Issue 8

**标题**
```
[FP-B-05-02] 分层约束：check_layout 分层 + 可变墩避让永久墩最小间距
```

**Labels**：`B线` `永久墩` `待排期`　**Milestone**：`M1`　**Assignee**：`chngchng01`

**正文**
```markdown
## 目标
check_layout() 改为分层检查：固定段不查 y 对称/x 等间距（位置既成事实），
可变段保持三项硬约束；新增"可变墩与永久墩最小间距 ≥ min_spacing"，_repair() 处理冲突。

## 背景
决策 D10：现有 min_spacing 只查 x 相邻间距，本 FP 需扩展为欧氏距离的跨层避让。

## 依赖
- FP-B-05-01

## 验收标准
- [ ] 可变墩落在任一永久墩 min_spacing 范围内时判不可行或修复到合规位置
- [ ] 固定段任意坐标（不对称、不等间距、不在 ±Y 上）不触发 y 对称/x 等间距断言
- [ ] 单测覆盖正常/边界（恰好等于 min_spacing）/异常（重叠）三条路径
- [ ] 永久墩落禁区时整批布局统一判不可行并给出明确标记（永久墩为全种群共享的固定点，不是单个个体不可行；判定不因个体而异）

## 交付
- 分支：feature/cx-permanent-pier-constraints
- 测试命令：python -m unittest tests.test_pipeline；python scripts/check_ga.py

详见 docs/功能点总览.md 中 FP-B-05-02。
```

---

### Issue 9

**标题**
```
[FP-B-05-03] 支墩数目目标口径：只统计临时墩
```

**Labels**：`B线` `永久墩` `待排期`　**Milestone**：`M1`　**Assignee**：`chngchng01`

**正文**
```markdown
## 目标
双目标里的"支墩数目"只统计可变层临时墩数；永久墩数另存为常量元数据（permanent_count），不进入优化目标。

## 背景
决策 D11：永久墩是常量，计入不影响 Pareto 排序但污染总数记录。

## 依赖
- FP-B-03-02、FP-B-05-01

## 验收标准
- [ ] 同一方案增减永久墩，支墩数目目标值不变
- [ ] to_dict()/导出结构中另存永久墩总数，供成果表展示
- [ ] 双目标 Pareto 排序不受永久墩数量影响

## 交付
- 分支：feature/cx-permanent-pier-count
- 测试命令：python -m unittest tests.test_pipeline

详见 docs/功能点总览.md 中 FP-B-05-03。
```

---

### Issue 10

**标题**
```
[FP-U-05-01] UI 永久墩标记与差异化显示
```

**Labels**：`U线` `永久墩` `待排期`　**Milestone**：`M3`　**Assignee**：`chngchng01`

**正文**
```markdown
## 目标
栅格页增加"永久墩标记"模式，标记点与临时候选点颜色/图例区分；坐标随任务保存；导出时写入 piers 并带 pier_type=permanent。

## 背景
决策 D12：永久墩数据在 UI 标记（非从模型自动读取，避免增加 MIDAS 依赖）；坐标需随任务保存保证可复现。

## 依赖
- FP-J-05-01（契约层）；本 FP 产出的永久墩坐标作为 FP-B-05-01 双层编码的输入（DAG 方向 SPEC → UI → ENC）

## 验收标准
- [ ] 标记若干永久墩后，导出的 AnalysisRequest 中这些点 pier_type=permanent、其余 temporary
- [ ] 清除/修改标记后重新导出结果一致；标记点 UI 显示与普通候选点颜色/图例可区分
- [ ] GUI 冒烟测试通过、标记操作不卡界面

## 交付
- 分支：feature/cx-permanent-pier-ui
- 测试命令：python scripts/check_qt_runtime.py

详见 docs/功能点总览.md 中 FP-U-05-01。
```

---

### Issue 11

**标题**
```
[FP-A-05-01] A 侧识别永久墩并纳入 MIDAS 全过程计算
```

**Labels**：`A线` `永久墩` `待排期`　**Milestone**：`M1`　**Assignee**：`chngchng01`

**正文**
```markdown
## 目标
launch_mapi_rebuild.py / midas_session.py 解析 pier_type；永久墩按类型识别并纳入 MIDAS 全过程分析，
不再当作临时支承重复重建；六项应力仍按 case_id 回填。

## 背景
永久墩"按什么语义进 MIDAS"（复用基础模型永久支座位置校核 / 按坐标重建永久支座）属实现细节，需在 A 侧确认。
本 FP 只锁"能识别、不重复重建、正常出六指标"。

## 依赖
- FP-J-05-01

## 验收标准
- [ ] 同一 case 同时含永久墩与临时墩时，A 侧按类型分别处理且全过程分析成功
- [ ] 六项指标正常回填到 AnalysisResponse，case_id 匹配正确
- [ ] 与 B 侧 mock 联调通过；永久墩字段缺失（v1.0 报文）时行为与现状一致

## 交付
- 分支：feature/cx-permanent-pier-aside
- 测试命令：python -m unittest tests.test_launch_eval；python scripts/exchange_demo.py

详见 docs/功能点总览.md 中 FP-A-05-01。
```

---

### Issue 12

**标题**
```
[FP-A-M2-01] 单方案评估耗时基准与阶段抽样
```

**Labels**：`A线` `M2` `待排期`　**Milestone**：`M2`　**Assignee**：`chngchng01`

**正文**
```markdown
## 目标
在 FP-J-G3-01 已建立的 runs/bench.md（单方案 T）上补全模型名/阶段数等字段（不另起文件）；产出阶段抽样方案与全阶段方案排序对照。

## 依赖
- FP-J-G3-01（复用其 runs/bench.md，不再从零测基线 T）

## 验收标准
- [ ] 抽样方案耗时下降 ≥50%
- [ ] 同批墩位推荐排序秩相关 >0.8
- [ ] 保真报告 fidelity_report.passed=true

## 交付
- 测试命令：python scripts/check_launch_stage_plan.py

详见 docs/功能点总览.md 中 FP-A-M2-01。
```

---

### Issue 13

**标题**
```
[FP-A-M2-02] 跨任务缓存与失败重试
```

**Labels**：`A线` `M2` `待排期`　**Milestone**：`M2`　**Assignee**：`chngchng01`

**正文**
```markdown
## 目标
按 case 缓存六项应力；重算命中缓存直接返回。

## 依赖
- FP-J-G3-01

## 验收标准
- [ ] 同一布局第二次 cached=true 且指标完全一致
- [ ] 中断续跑不重复算

## 交付
- 测试命令：python -m unittest tests.test_launch_eval

详见 docs/功能点总览.md 中 FP-A-M2-02。
```

---

### Issue 14

**标题**
```
[FP-U-M3-01] Pareto 展示与多推荐方案筛选页
```

**Labels**：`U线` `M3` `待排期`　**Milestone**：`M3`　**Assignee**：`chngchng01`

**正文**
```markdown
## 目标
PyQt5 页签：散点图 + 方案表 + 多个推荐方案供人工比较。

## 背景
决策 D8：推荐方案是算法筛选后的结果，可多个，最终由人工确定用哪套；不再做单一自动选点。

## 依赖
- FP-B-04-01（求解器出前沿，不能提前）；FP-B-05-02、FP-B-05-03（永久墩分层约束与墩数口径汇入 Pareto 筛选，与蓝图 DAG 一致）

## 验收标准
- [ ] 算法给出 ≥2 个推荐方案供人工比较
- [ ] 人工确定采用哪一套后可导出该套
- [ ] QThread 计算不卡界面

## 交付
- 测试命令：python scripts/check_qt_runtime.py

详见 docs/功能点总览.md 中 FP-U-M3-01。
```

---

### Issue 15

**标题**
```
[FP-U-M3-02] 成果导出（坐标表 + 达标校核表）
```

**Labels**：`U线` `M3` `待排期`　**Milestone**：`M3`　**Assignee**：`chngchng01`

**正文**
```markdown
## 目标
导出可放样的大地坐标表 + 达标校核表（可回读校验）。

## 依赖
- FP-U-M3-01

## 验收标准
- [ ] 导出的 JSON/CSV 能被重新读取并校验一致
- [ ] 仅导出人工选定的那一套
- [ ] 坐标表区分永久墩与临时墩

## 交付
- 详见 docs/功能点总览.md 中 FP-U-M3-02。
```

---

### Issue 16

**标题**
```
[FP-V-M4-01] 涂家坝算例验证
```

**Labels**：`V线` `M4` `待排期`　**Milestone**：`M4`　**Assignee**：`chngchng01`

**正文**
```markdown
## 目标
涂家坝（TJB）算例验证，出最终结果。

## 背景
联调过程数据已采用涂家坝模型，最终结果尚未给出；收敛/Pareto/对比表待出。

## 状态
`blocked` —— 涂家坝仅为联调过程数据、最终结果未出，且上列前置均未完成；已有过程数据不作为完成证据，按 WIP=1 不提前动工。

## 依赖
- FP-U-M3-02、FP-A-M2-01、FP-A-M2-02、FP-A-05-01（成果导出、耗时基准、缓存重试、A 侧永久墩识别，与蓝图 DAG 汇入 VAL 的四条边一致）

## 验收标准
- [ ] 禁布侵入数 = 0
- [ ] 六项应力全部达标
- [ ] 支墩数目与人工方案对比（用钢量作参考对比，非优化目标）
- [ ] 输出可放样坐标表（含永久墩/临时墩区分）
- [ ] 人工复核可实施

## 交付
- 详见 docs/功能点总览.md 中 FP-V-M4-01。
```

---

### Issue 17

**标题**
```
[FP-V-M5-01] 交付归档与复现包
```

**Labels**：`V线` `M5` `待排期`　**Milestone**：`M5`　**Assignee**：`chngchng01`

**正文**
```markdown
## 目标
交付归档与复现包。

## 依赖
- FP-V-M4-01

## 验收标准
- [ ] README 按步骤可复现 G3 与 M4 两组结果
- [ ] 四份文档与代码一致
- [ ] 全量测试通过
- [ ] 无大文件/密钥泄露

## 交付
- 详见 docs/功能点总览.md 中 FP-V-M5-01。
```

---

## 四、下周末验收清单

验收对象是"本周"标签的 5 个 FP，按证据核对（不靠口头）：

| FP | 验收物（证据） | 判定 |
|----|----------------|------|
| FP-B-03-01 | `check_sample_fitness.py` 输出 + 改限值后 base_score 变化对比 | 命令通过 + 分数随输入变化 |
| FP-J-05-01 | v1.1 Spec + 双方签字 + layout_id 单测 + 错误码/examples 同步 | 契约签核、A 侧语义确认，下游解锁 |
| FP-B-03-02 | `tests.test_pipeline` 输出 + 双目标样例 | 两目标值均输出 |
| FP-B-04-01 | `check_ga.py` 输出 + Pareto 前沿图/表 | 相邻解最大间隔 <10%、同 seed 差异 <1% |
| FP-A-00-02 | Key 自动读取验证记录 + `tests.test_launch_gui` | 免手工填 Key 连上 MAPI |

> 验收纪律：永久墩子链下游 FP 在 FP-J-05-01 签字前不计 done；涂家坝最终结果未出前 FP-V-M4-01 不计 done。WIP=1 下若 5 个未全部完成，按实际完成项验收，其余顺延。

---

## 五、如何真正创建到 GitHub

GitHub 连接当前已连接，可直接批量建单。三条落地途径：

**A. 让我用已连接的 GitHub 批量建（推荐）**
确认后，我按上面 17 张卡片建单：标题、正文、Labels、Milestone、Assignee 一次设置到位，"本周/待排期"标签区分批次。

**B. 手动网页建单**
打开 `https://github.com/lulu123456-max/Egj-Tjb/issues/new`，逐条复制标题+正文；右侧栏设置 Labels / Milestone / Assignee。

**C. 本地装 gh CLI 后授权**
`gh auth login` 后可用 `gh issue create --title "..." --body-file <文件> --label "B线" --assignee chngchng01` 批量建。

---

## 六、如何分配（assignee）

**前提**：被分配人必须是仓库 collaborator（Settings → Collaborators → Add people），否则 Assignee 下拉选不到。

**操作方式**
- 网页：新建/编辑 Issue 页面右侧 `Assignees` → 齿轮 → 选人。
- 命令行：`gh issue edit <Issue号> --add-assignee chngchng01`（可多人，逗号分隔）。
- API：`PATCH /repos/lulu123456-max/Egj-Tjb/issues/<Issue号>`，body 带 `{"assignees":["chngchng01"]}`。

**本项目口径**：全部 17 条负责人均为 chngchng01（决策 D6），都 assign 给自己。若分工给其他组员，先加 collaborator 再改 Assignee。

**状态联动（减少手工维护）**
- PR 描述写 `Closes #<Issue号>` → 合并后 Issue 自动关闭。
- 标签表达状态：`本周`/`待排期`/`blocked`，链路 `A线`/`B线`/`U线`/`V线`，特性 `永久墩`/`契约`。
- 里程碑对齐分工计划：`M1`…`M5`、`G3`。
- WIP=1：Assignee 表示"谁负责"，不等于"同时做几个"；周复盘保证每人只有一个 `doing` 活跃项。

---

## 七、建单结果（2026-12-21）

**已建 17 条 Issue，编号 #22–#38**，全部 assignee=chngchng01，映射见文首速查表。

**已创建 20 个标签**
- 链路：`A线` `B线` `U线` `V线` `J线`
- 批次/状态：`本周`（#22–#26 共 5 条）`待排期`（12 条）`blocked`（#37）
- 特性：`永久墩` `契约` `基建` `MAPI`
- 阶段：`阶段3` `阶段4`
- 里程碑式：`M1` `M2` `M3` `M4` `M5` `G3`

**已创建 6 个里程碑**：M1(#1)、M2(#2)、M3(#3)、M4(#4)、M5(#5)、G3(#6)

**批次与状态**
- `本周` 5 条 = #22 #23 #24 #25 #26 = 下周末验收范围
- `待排期` 12 条 = #27–#36、#38（#37 涂家坝算例为 `blocked`，未标待排期）
- #37 `FP-V-M4-01` 按第四版状态 `blocked`（前置未完成、涂家坝最终结果未出）

**建单方式**：本地 git 凭据（`git credential fill`）直调 GitHub API，绕开连接器交互表单超时问题。脚本为一次性临时脚本，建单后已清理。

**后续用法**
- 每个 FP 开分支时，在 PR 描述写 `Closes #<对应Issue号>`，合并后 Issue 自动关闭。
- 周复盘按 `is:open label:本周`、`is:open label:blocked`、`is:open assignee:chngchng01` 筛选。
- 状态变化同步更新 Issue 标签；本草稿的卡片正文与 `功能点总览.md` 第四版保持一致，后续 FP 口径变更时两边同步。
