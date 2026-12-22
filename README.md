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
| `src/midas_opt/mapi_client.py` | MAPI HTTP 封装（重试/超时/错误翻译） |
| `src/midas_opt/model_intake.py` | 模型体检：读施工阶段与结构组，产出能力清单 |
| `src/midas_opt/simplify.py` | 复杂模型简化规则 + 保真校验 |
| `src/midas_opt/stage_plan.py` | 施工阶段筛选（事件阶段全留 + 推进阶段抽样） |
| `src/midas_opt/support_mapper.py` | 墩位 → 节点/支承组的映射与可行性判定 |
| `src/midas_opt/mct_doc.py` | MCT 模板只读解析：节点/单元/组/约束/边界组/施工阶段 |
| `src/midas_opt/launch_geometry.py` | 顶推坐标约定、尾部跨中与导梁/系梁纵向支承线识别 |
| `src/midas_opt/launch_stage_plan.py` | M2 几何驱动阶段规划：平移、顶推窗口、事件、阶段表和固定支座 |
| `src/midas_opt/launch_stage_viewer.py` / `launch_stage_viewer.html` | M2 本地网页看板的数据与模板 |
| `src/midas_opt/launch_population_viewer.py` / `launch_population_viewer.html` | 初始种群批量看板：50 条方案逐条生成/标记不合理，并在同一页面切换查看 |
| `src/midas_opt/mapi_model.py` | MAPI DB 读写与 API 模型快照（节点/单元/组/约束/阶段/梁荷载） |
| `src/midas_opt/launch_mapi_rebuild.py` | M3 API 模型重建：拼装/拆导梁阶段、临时支墩、插点拆梁、阶段写回 |
| `src/midas_opt/stress_metrics.py` | BeamStress 表格解析、六项应力聚合和 MPa 换算（纯计算） |
| `src/midas_opt/launch_eval.py` | M4 批量评价：逐案重建、求解、取数、进度边车和最终响应 |
| `src/midas_opt/launch_gui.py` | 联调界面后台：`.mcb` 校验、M4 后台执行器和自动启动控制 |
| `src/midas_opt/fea.py` | 旧通用评价编排；复用六项应力纯计算，M4 主流程不经过它 |
| `src/midas_opt/exchange.py` | JSON 收发层：`AnalysisRequest` / `AnalysisResponse` 的构造、校验与文件读写 |
| `src/CoordinateGeneration/` | 坐标生成子系统（合作开发版），包含以下模块 |
| `src/CoordinateGeneration/grid_modeling/` | 场地栅格建模：图纸导入、框选、2 控制点仿射标定、禁区标记、坐标导出（PyQt5） |
| `src/CoordinateGeneration/contracts/` | A/B 双方 JSON 数据契约：AnalysisRequest 构造与 AnalysisResponse 解析 |
| `src/CoordinateGeneration/optimization/` | 适应度函数（六个力学指标）与限值/权重配置 |
| `src/CoordinateGeneration/main.py` | 联合界面入口：上传 `.mcb` 后，B 生成初始种群会自动触发 A 的 M4 |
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
| `scripts/run_launch_request.py` | M4 批处理：默认启动 2 个专用 MIDAS 实例并行求解，支持 `--workers`，写出最终响应和进度边车 |
| `scripts/check_launch_eval.py` | M4 离线自检：应力口径与 B 侧最终响应/进度格式 |
| `scripts/check_parallel_m4.py` | 并行 M4 离线自检：worker 分发、重试、结果汇总和实例清理 |
| `scripts/benchmark_parallel_m4.py` | 真实 MIDAS 串行 / 多实例并行耗时对比与逐案结果一致性 |
| `docs/MIDAS_JSON_API_Spec_v1.1.md` | **两人对接契约**：AnalysisRequest / AnalysisResponse、六项应力指标、错误码（唯一一份，改契约前必读） |
| `docs/A_SIDE_DATA_WRITE_REQUIREMENTS.md` | B 侧规定的 A 侧回填格式、文件名、进度边车和错误码要求 |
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

默认在 `runs/exchange/` 写出 `AnalysisResponse_<task_id>.json` 和 `AnalysisResponse_<task_id>.progress.json`，并在 `runs/launch_eval/<task_id>/<case_id>/` 保存逐案 `.mcb`（`--no-save-models` 可关闭）。最终响应遵循 B 侧的 `docs/A_SIDE_DATA_WRITE_REQUIREMENTS.md`：逐 case 六项应力、失败错误码、进度边车，全部使用原子写；已有最终响应时拒绝覆盖，重算需新的 `task_id`。A 侧如实返回 MIDAS 算出的应力，不做参考限值筛选；超限或数值极大的方案由 B 侧 fitness 判为不可行并淘汰。离线自检（不需要 MIDAS）：

```bash
python scripts/check_launch_eval.py
```

M2 演示看板（不连 MIDAS，默认打开浏览器）：

```bash
python scripts/show_m2_viewer.py
```

M2 采用 B 的 `+X` 为顶推正向；如果模型在项目坐标里把导梁画在另一端，A 会按导梁朝向自动换算，不需要 B 反向提交坐标。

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

界面顶部有「上传模型 (.mcb)」和「并行实例」两个 A 侧输入：上传任意 `.mcb` 基础模型后，按 B 原来的方式在「建模与坐标生成」页生成并导出初始种群；导出完成后 A 会自动用该模型开始 M4 计算，无需再点运行按钮，进度和六项应力在「数据交换与计算进度」页显示。

A 上传模型时只校验路径，不预先占用 MIDAS；导出初始种群后，批处理按「并行实例」设置启动对应数量的独立专用 MIDAS 实例（默认 2），每个实例使用自己的临时 MAPI Key，算完只关闭本批启动的实例，不动用户已有 MIDAS，也不会残留本批专用窗口。单实例启动失败会重试，仍失败则由剩余实例继续；所有实例都失败时显示实际原因，不写出最终失败响应，已有最终响应仍按约定拒绝覆盖。启动/连接过程写到 `runs/logs/midas_session.log`。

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
- 自动重建引擎按模块推进：M1（模型规范、MCT 只读解析、支承梁几何）、M2（几何驱动顶推阶段规划及本地看板）、M3（通过 MIDAS API 重建模型）和 M4（逐案分析并回填六项应力）已加入。M2 阶段规划不读取旧模型顶推阶段、不区分系梁/导梁支墩、不生成初始阶段；M3 在 M2 阶段表前后补上 `拼主拱`、`拼导梁`、`拆导梁`（基础模型原阶段名 `拆除导梁`）阶段，阶段总数为 M2 实际阶段数 + 3，不写死数字。拼装阶段的临时支墩也按本次 B 坐标重算：拼主拱不含导梁支墩，拼导梁开始含导梁外侧 y 支墩。基础模型只提供上部结构、荷载和参考阶段；M3 会清空基础模型里的全部旧支座边界组与约束，承载吊索、横梁/面板等弹性或刚性连接的边界组及其阶段动作保留；所有支承（临时墩与永久墩）都按本次 B 的墩位坐标重建，不再沿用基础模型的落梁支座等永久约束；节点/单元、支座约束和阶段均通过 MAPI 写入，输出模型也是通过 API 另存的 `.mcb`，不产出 MCT。M4 读取 B 的 `AnalysisRequest`，逐案重建、求解，按 `docs/A_SIDE_DATA_WRITE_REQUIREMENTS.md` 写出最终响应与进度边车；历史大表接口仍留后续。
- 钢材型号的选择在现有实现下会被造价项主导（Q345 单价更高，而强度优势未进入真实响应），实际会收敛到 Q235。
- M4 默认启动 2 个专用 MIDAS 实例并行（界面和 CLI 的 `--workers` 可改），逐案模型保存和结果汇总格式保持不变；单实例失败可重试，跨任务缓存和自适应实例数尚未实现。

## 协作约定

- 改动走分支 + PR，不直接推 `main`；
- **基准目录只读**：`models/tjb/` 由模型负责人维护，其他人不修改；修正时同步更新 `MODEL.md` 的 SHA-256 指纹与变更记录；
- **允许新增模型**：新模型放入独立的 `models/<代号>/` 目录并自带 `MODEL.md`，不动别人的目录；新增不同目录不会产生合并冲突；
- **变体不进 `models/`**：优化产生的墩位方案输出到 `runs/`，不入库；
- 二进制文件无法三方合并，同一路径不能两人并行修改；改前先同步 `main`；
- `.bak` / `.CA1` / `.TD1` 是本地备份与缓存，已退出 git，可从提交历史恢复。

详细规则见 `models/README.md`。
