# Midas_Api —— 辅助墩位置优化与 MIDAS Civil 建模

顶推施工桥梁**临时支墩（辅助墩）布设位置与钢材型号**的优化研究。核心思路：把“支墩能摆在桥长的哪一段”变成带地面约束的可行域，再用遗传算法搜出一组结构与经济综合最优的墩位。

> 术语说明：本项目的“辅助墩”指顶推施工阶段的临时支墩，不是成桥后的永久辅助墩。

## 目录结构

| 路径 | 内容 |
| --- | --- |
| `models/tjb/` | TJB 基准模型：`TJB.mcb`（权威源）+ `TJB.mct`（文本导出），说明见 `models/tjb/MODEL.md` |
| `models/tjb_simplify/` | TJB 优化用简化模型（35 阶段、事件前后版），`MODEL.md` 记录简化规则与指纹 |
| `src/midas_opt/optimizer.py` | 优化主程序原型（遗传算法 + 地面约束），当前为单文件 |
| `src/midas_opt/contracts.py` | **契约常量**：六项应力指标表、错误码、内部对象与状态翻译 |
| `src/midas_opt/mock.py` | Mock 评价器：不连 MIDAS 也能跑通全流程 |
| `src/midas_opt/config.py` | MAPI Key 与 base_url 的唯一来源 |
| `src/midas_opt/mapi_client.py` | MAPI HTTP 封装（等待心跳/重试日志/超时/错误翻译） |
| `src/midas_opt/model_intake.py` | 模型体检：读施工阶段与结构组，产出能力清单 |
| `src/midas_opt/simplify.py` | 复杂模型简化规则 + 保真校验 |
| `src/midas_opt/stage_plan.py` | 施工阶段筛选（事件阶段全留 + 推进阶段抽样） |
| `src/midas_opt/support_mapper.py` | 墩位 → 节点/支承组的映射与可行性判定 |
| `src/midas_opt/mct_doc.py` | MCT 模板只读解析：节点/单元/组/约束/边界组/施工阶段 |
| `src/midas_opt/launch_geometry.py` | 顶推坐标约定、尾部跨中与导梁/系梁纵向支承线识别 |
| `src/midas_opt/launch_stage_plan.py` | M2 几何驱动阶段规划：桥尾 x=0、顶推窗口、事件、阶段表和固定支座 |
| `src/midas_opt/launch_stage_viewer.py` / `launch_stage_viewer.html` | M2 本地网页看板的数据与模板 |
| `src/midas_opt/launch_population_viewer.py` / `launch_population_viewer.html` | 初始种群批量看板：50 条方案逐条生成/标记不合理，并在同一页面切换查看 |
| `src/midas_opt/mapi_model.py` | MAPI DB 读写与 API 模型快照（节点/单元/组/约束/阶段/梁荷载） |
| `src/midas_opt/launch_mapi_rebuild.py` | M3 API 模型重建：拼装/拆导梁阶段、临时支墩、插点拆梁、阶段写回 |
| `src/midas_opt/stress_metrics.py` | BeamStress 表格解析、六项应力聚合和 MPa 换算（纯计算） |
| `src/midas_opt/launch_eval.py` | M4 批量评价：逐案重建、求解、取数、进度边车和最终响应 |
| `src/midas_opt/launch_gui.py` | 联调界面后台：`.mcb` 校验、M4 后台执行器和自动启动控制 |
| `src/midas_opt/midas_desktop.py` | 从 MIDAS 主窗口标题识别当前 `.mcb`，并打开/前置 MIDAS；不读取最近项目 |
| `src/midas_opt/fea.py` | 旧通用评价编排；复用六项应力纯计算，M4 主流程不经过它 |
| `src/midas_opt/exchange.py` | JSON 收发层：`AnalysisRequest` / `AnalysisResponse` 的构造、校验与文件读写 |
| `src/CoordinateGeneration/` | 坐标生成子系统（合作开发版），包含以下模块 |
| `src/CoordinateGeneration/grid_modeling/` | 场地栅格建模：图纸导入、框选、2 控制点仿射标定、禁区标记、坐标导出（PyQt5） |
| `src/CoordinateGeneration/contracts/` | A/B 双方 JSON 数据契约：AnalysisRequest 构造与 AnalysisResponse 解析 |
| `src/CoordinateGeneration/optimization/` | 适应度函数（六个力学指标）与限值/权重配置 |
| `src/CoordinateGeneration/main.py` | 联合界面入口：读取 MIDAS 当前打开的 `.mcb`，B 生成初始种群后自动触发 A 的 M4 |
| `scripts/probe_mapi.py` | MAPI 能力探针（连不上时先跑它） |
| `scripts/exchange_demo.py` | JSON 联调演示（B 提交 → A 回填 → B 按 case_id 取回） |
| `scripts/mct_outline.py` | 打印 `.mct` 骨架与基线指纹（纯文本解析，不需要 MIDAS） |
| `scripts/demo_pipeline.py` | 用 Mock 跑通端到端演示 |
| `scripts/run_grid_tool.py` | 启动 B/A 联合调试界面 |
| `scripts/generate_samples.py` | 生成请求/响应/配置样例 JSON（输出到 `examples/`） |
| `scripts/show_m2_viewer.py` | 生成 M2 顶推阶段规划本地看板（浏览器打开） |
| `scripts/show_m2_population_viewer.py` | 批量模拟 AnalysisRequest 中的全部方案，生成可切换编号的种群看板 |
| `scripts/check_launch_geometry.py` | M1 自检：模型读取、支承线和支墩落点 |
| `scripts/check_launch_stage_plan.py` | M2 自检：演示布局的阶段、事件和固定支座 |
| `scripts/check_launch_mapi_rebuild.py` | M3 自检/执行：通过 MIDAS API 重建模型（默认只读预检） |
| `scripts/run_launch_request.py` | M4 批处理：读 B 的请求，逐案求解并写出最终响应、进度边车和 MetricTrace 旁路轨迹 |
| `scripts/check_launch_eval.py` | M4 离线自检：应力口径与 B 侧最终响应/进度格式 |
| `scripts/check_metric_trace.py` | MetricTrace 旁路契约离线自检：事件/排序/空值/包络/追加写 |
| `scripts/check_auto_open_model.py` | A 侧模型来源自检：当前 MIDAS 窗口识别、未运行/无模型提示、排除程序临时副本 |
| `docs/MIDAS_JSON_API_Spec_v1.1.md` | **两人对接契约**：AnalysisRequest / AnalysisResponse、六项应力指标、错误码（唯一一份，改契约前必读） |
| `docs/A_SIDE_DATA_WRITE_REQUIREMENTS.md` | B 侧规定的 A 侧回填格式、文件名、进度边车和错误码要求 |
| `docs/MetricTrace_JSON_Contract_v1.0.md` | 逐事件六项指标旁路契约（`MetricTrace_<task_id>.jsonl`，与主契约独立） |
| `docs/A_SIDE_METRIC_TRACE_REQUIREMENTS.md` | MetricTrace 的 A 侧对接要求与联调验收清单 |
| `docs/拱桥顶推模型规范_v1.0.md` | 自动重构引擎所需模型组名、坐标、事件和固定支座规则 |
| `docs/技术路线.md` | 六阶段实施路线 |
| `docs/分工计划.md` | 两人分工与功能点 |
| `docs/算法说明.md` | 算法组成、编码、适应度与当前实现状态 |
| `docs/reference/` | 参考资料（`辅助墩优化思路.docx`，内容为拱桥施工控制摘录） |
| `examples/` | JSON 接口样例（AnalysisRequest / AnalysisResponse / fitness_config） |
| `runs/` | 运行产物：缓存、简化模型、日志、栅格工具中间产物（不入库） |

## 运行

```bash
pip install -r requirements.txt
```

契约测试（两侧改动后都要跑）：

```bash
python -m unittest discover -s tests -t .
```

M1/M2 自检：

```bash
python scripts/check_launch_geometry.py
python scripts/check_launch_stage_plan.py
```

M3 通过 MIDAS API 自检（需先在 MIDAS 里打开一个模型文件，切到基础/Base Stage，再点 Apps > Connect；默认只读预检，加 `--apply` 才写模型）：

```bash
python scripts/check_launch_mapi_rebuild.py --model models/tjb_simplify/TJB_S35_beams.mcb --demo
python scripts/check_launch_mapi_rebuild.py --model models/tjb_simplify/TJB_S35_beams.mcb --demo --apply --output runs/launch_api/demo.mcb
```

`--apply --output` 保存后会重新打开生成的 `.mcb`，核对阶段和边界组能读回。注意 MAPI 的节点/单元查询会按当前显示施工阶段过滤（显示拆导梁阶段时看不到导梁），所以不能用它判断文件是否完整；M3 已在读取基础模型时检查结构组引用是否齐全。

换桥或换墩位时，用 B 的请求文件并指定方案（不再用演示墩位）：

```bash
python scripts/check_launch_mapi_rebuild.py --model path/to/other_bridge.mcb --request runs/exchange/AnalysisRequest_xxx.json --case-id G0012_I003 --apply --output runs/launch_api/other_bridge_G0012_I003.mcb
```

脚本不会默认使用演示墩位；`--request` 和 `--demo` 必须明确选一个。M3 只负责单案重建；批量求解由 M4 的 `run_launch_request.py` 完成。

M4 批量求解并回填（同样要求 MIDAS 打开基础模型、停在 Base Stage 并 Connect）：

```bash
python scripts/run_launch_request.py --model models/tjb_simplify/TJB_S35_beams.mcb --request runs/exchange/AnalysisRequest_xxx.json
```

默认在 `runs/exchange/` 写出 `AnalysisResponse_<task_id>.json`、`AnalysisResponse_<task_id>.progress.json` 和 `MetricTrace_<task_id>.jsonl`，并在 `runs/launch_eval/m4_state/cases/<task_id>/<case_id>/` 保存逐案 `.mcb` 和分析完成标记（`--no-save-models` 可关闭）。任务写出最终响应并关闭本批专用 MIDAS 实例后，会自动删除该任务各 case 目录下的 `model.CA6` 求解临时文件（单算例通常约 0.5–2 GB），保留 `model.mcb`、`analysis.json`、任务检查点和最终结果；取消、中断或实例等待恢复等尚未写出最终响应的任务仍保留缓存，供同一 `task_id` 断点续算；自动清理失败只记日志，不影响已保存的结果。M4 还会把每个 case 的结果原子写入 `runs/launch_eval/m4_state/tasks/<task_id>.json`；同一 task 在最终响应尚未写出时重跑会跳过成功 case，并优先对已有分析结果的 case 只重新取数，不重跑 M3 重建和求解。同一 task 同时只允许一个 A 侧进程运行；已有最终响应时仍拒绝覆盖，重算需新的 `task_id`。最终响应遵循 B 侧的 `docs/A_SIDE_DATA_WRITE_REQUIREMENTS.md`：逐 case 六项应力、失败错误码、进度边车，全部使用原子写。`MetricTrace_<task_id>.jsonl` 按 `docs/MetricTrace_JSON_Contract_v1.0.md` 为每个成功 case 写一行，只记录上下墩事件发生后（after 工况）的六项应力；失败 case 不写行；轨迹 envelope 只统计事件后工况，与主响应的全过程最大值口径不同，不做相等校验。A 侧如实返回 MIDAS 算出的应力，不做参考限值筛选；超限或数值极大的方案由 B 侧 fitness 判为不可行并淘汰。离线自检（不需要 MIDAS）：

```bash
python scripts/check_launch_eval.py
```

M2 演示看板（不连 MIDAS，默认打开浏览器）：

```bash
python scripts/show_m2_viewer.py
```

M2 采用 B 的 `+X` 为顶推正向；如果模型在项目坐标里把导梁画在另一端，A 会按导梁朝向自动换算，不需要 B 反向提交坐标。

有 `permanent` 永久墩时，M2 的最终顶推距改由“主桥实体（不含导梁）中心线对齐永久墩纵向中线”确定，并计算永久墩跨距是否超过主桥实体长度减两侧边距（默认每侧 1m）。超出时由 B 侧在首次提交 A 前提示用户选择继续或更改参数，A 不因该项直接失败；B 侧同一次自动优化运行只检查一次。没有永久墩的旧报文保留原终点规则。详见 `docs/拱桥顶推模型规范_v1.0.md` 第 3 节。

也可以从 B 的请求中挑一个方案查看看板：

```bash
python scripts/show_m2_viewer.py --request runs/exchange/AnalysisRequest_xxx.json --case-id G0012_I003
```

不连 MIDAS 的端到端演示：

```bash
python scripts/demo_pipeline.py
```

按 Spec v1.0 走一遍 JSON 联调（产物写到 `runs/exchange/`）：

```bash
python scripts/exchange_demo.py
```

连 MIDAS 前先做能力探针：

```bash
python scripts/probe_mapi.py --model models/tjb/TJB.mcb
```

启动 B/A 联合调试界面（需 PyQt5，建议使用虚拟环境解释器）：

```bash
python scripts/run_grid_tool.py
```

界面顶部不再提供“上传模型”按钮、模型路径输入框或文件选择对话框。A 侧唯一的基础模型来源是 **MIDAS 当前活动窗口已经打开的 `.mcb`**：用户打开 MIDAS 和模型后，程序会自动识别并准备；识别不到、MIDAS 未运行、MIDAS 没打开模型，或同时有多个 MIDAS 窗口且无法区分当前活动模型时，只给出明确提示，不读取最近项目或历史路径、不猜模型。程序自己生成的准备/M4 临时模型副本（`midas_prepare_*`、`runs/launch_eval` 下）不会被当成用户模型。

「数据交换与计算进度」页的“进入Midas”按钮只负责打开 MIDAS 或将已打开的 MIDAS 切到前台，不代用户选择或打开模型。用户在 MIDAS 中自行打开模型后，程序会自动检测并进入现有准备流程；B 生成初始种群后自动开始 A 侧 M4，无需再点运行按钮，进度和六项应力在监控页显示。

检测到模型后程序后台准备 MIDAS：已有 API 连接时复用；没有连接时按现有流程申请临时 MAPI Key、启动一个独立的专用 MIDAS 实例并打开该模型的干净副本，原 MIDAS 窗口不关闭，因此可能多出一个 MIDAS 窗口。专用实例不依赖当前窗口停在哪个显示阶段，不需要手工点 Connect 或切 Base Stage。准备或计算失败时会显示实际原因，并把启动/连接过程写到 `runs/logs/midas_session.log`；A 预检失败不会写出最终失败响应，已有最终响应仍按约定拒绝覆盖。并行 M4 中，某个专用实例出现 MAPI 客户端掉线时，A 会关闭该实例、启动替换实例并把当前方案重新排队，其他实例继续处理；后续方案不会再派给已掉线的实例。每个 worker 默认最多重启 3 次，重启不计入方案的重试次数。实例启动等待期间遇到 502/503 或临时网络错误会继续等待，不立即判失败。若全部实例都暂时不可用且仍有未完成方案，进度保持“排队中”，不写最终失败响应，也不把剩余方案记成失败；后台按退避间隔自动重建实例，默认最长等待 30 分钟，已完成的方案从任务检查点直接复用，恢复后只继续未完成方案。等待窗口用尽后任务仍未写出最终响应，连接恢复后可重试同一 task_id 继续运行。

长时 M4 求解期间，程序会声明 Windows 系统执行状态，阻止系统因闲置进入睡眠/休眠；显示器仍可按原设置在空闲后熄灭，计算线程和网络连接保持运行。该保护仅覆盖本程序发起的 M4 批次，取消、完成或异常退出时自动清除。M4 专用实例的 MAPI 长请求默认每 30 秒在 `runs/logs/midas_session.log` 写一条等待心跳，包含操作、第几次请求、已等待时间和最长等待上限；分析期间同时观察该案 `model.OUT`、`model.CA6`、`model.CA1`、`model.TD1` 的大小和修改时间，输出有变化即视为仍在推进并继续等待。默认只有连续 30 分钟没有输出进展才中止（`run_launch_request.py --analysis-stall-timeout` 可覆盖），单次请求最长等待上限默认 4 小时（`--analysis-timeout` 可覆盖）；中止的算例由批处理关闭并更换专用实例后重新排队。网络异常、HTTP 429/5xx、重试成功及最终失败仍会记录尝试次数、耗时和下次重试等待，底层对普通网络错误默认最多尝试 3 次。单代自动优化的响应等待上限仍为 12 小时，仅作为异常兜底，常规 A 侧失败由 M4 失败信号立即上报。超时或 A 侧批次失败后，只要存在当前代请求或检查点，界面会保留“继续自动优化”按钮：本代响应已落盘时直接回填并继续进化；响应尚未落盘时重新提交同一 task_id，A 侧从检查点跳过已成功算例，只补算剩余算例。失败后监控轮询不冻结，若 A 侧在本代超时后才写出完整响应，界面检测到后会自动恢复当前代并继续运行。如果本地分析输出已经写完（`model.OUT` 尾部出现 `TOTAL ELAPSED TIME` 且 `model.CA6` 非空）并连续 20 秒不再变化，即使 `/doc/Anal` 仍没有返回，也按分析完成继续导表；随后由 `/POST/TABLE` 的实际结果校验本次分析。长分析请求使用独立 Session 并开启 TCP keepalive，挂起请求不会占用后续导表使用的连接。

原型算法仍是交互式输入：`python src/midas_opt/optimizer.py`。

## 模型

`models/tjb/` 是团队唯一基准模型，**保持只读**：

- `TJB.mcb` 是权威源，只能由 MIDAS Civil 打开或 Civil API 驱动；
- `TJB.mct` 是它的文本导出，供 M1/M2 离线几何与阶段规则读取；M3 模型重建只用 MAPI 操作 `.mcb`，不生成 MCT；
- 修改模型只改 `.mcb`，改完重新导出 `.mct`，随同一个提交；
- 方案变体不放进 `models/`，由脚本生成到 `runs/`。

基线指纹（节点 5444 / 单元 6566 / 施工阶段 73）与校验方法见 `models/tjb/MODEL.md`。

## 当前状态

- 对外接口以 `docs/MIDAS_JSON_API_Spec_v1.1.md` 为准：B→A 发 `AnalysisRequest`，A→B 回 `AnalysisResponse`，只传六项应力指标（导梁、主拱、系梁的组合/剪应力，MPa，全过程最大绝对值），按 `case_id` 匹配，不含经济指标。
- 旧原型 `src/midas_opt/optimizer.py` 里的 8 项指标仍由随机函数生成（尚未接入 MIDAS），仅作历史参考；六项应力纯计算已抽到 `stress_metrics.py`，M4 由 `launch_eval.py` 驱动。
- 场地栅格建模工具（`src/CoordinateGeneration/`，PR #5 合入）与 A 侧评价链路并存；依赖 PyQt5。
- 自动重建引擎按模块推进：M1（模型规范、MCT 只读解析、支承梁几何）、M2（几何驱动顶推阶段规划及本地看板）、M3（通过 MIDAS API 重建模型）和 M4（逐案分析并回填六项应力）已加入。M2 阶段规划不读取旧模型顶推阶段、不区分系梁/导梁支墩、不生成初始阶段；M3 在 M2 阶段表前后补上 `拼主拱`、`拼导梁`、`拆导梁`（基础模型原阶段名 `拆除导梁`）阶段，阶段总数为 M2 实际阶段数 + 3，不写死数字。拼装阶段的临时支墩也按本次 B 坐标重算：拼主拱不含导梁支墩，拼导梁开始含导梁外侧 y 支墩。所有临时支墩边界组按阶段重建，非临时边界组（控制弹性/刚性连接、永久支座等）保留；节点/单元、支座约束和阶段均通过 MAPI 写入，输出模型也是通过 API 另存的 `.mcb`，不产出 MCT。M4 读取 B 的 `AnalysisRequest`，逐案重建、求解，按 `docs/A_SIDE_DATA_WRITE_REQUIREMENTS.md` 写出最终响应与进度边车；历史大表接口仍留后续。
- 钢材型号的选择在现有实现下会被造价项主导（Q345 单价更高，而强度优势未进入真实响应），实际会收敛到 Q235。
- M4 默认逐案串行并保存逐案模型；历史大表导出、跨任务缓存和并发尚未实现。

## 协作约定

- 改动走分支 + PR，不直接推 `main`；
- **基准目录只读**：`models/tjb/` 由模型负责人维护，其他人不修改；修正时同步更新 `MODEL.md` 的 SHA-256 指纹与变更记录；
- **允许新增模型**：新模型放入独立的 `models/<代号>/` 目录并自带 `MODEL.md`，不动别人的目录；新增不同目录不会产生合并冲突；
- **变体不进 `models/`**：优化产生的墩位方案输出到 `runs/`，不入库；
- 二进制文件无法三方合并，同一路径不能两人并行修改；改前先同步 `main`；
- `.bak` / `.CA1` / `.TD1` 是本地备份与缓存，已退出 git，可从提交历史恢复。

详细规则见 `models/README.md`。
