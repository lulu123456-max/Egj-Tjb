# MetricTrace 逐事件六项指标旁路契约 v1.0

> 状态：**A/B 双方已确认口径（A 侧 2026-12-29 答复 Q1–Q11，B 侧 2026-12-29 确认接受 Q2），作为双方存档；待 A 侧提供 1 个真实 case 样例用于联调**
> 适用范围：`临时支墩布置优化程序 B` 与 `MIDAS 分析程序 A` 之间，用于保留每个候选方案在顶推关键事件处的六项力学指标，供优化结束后查看推荐方案 / 力学最优方案 / 支墩最少方案随顶推进程的指标变化。
> 与 `MIDAS_JSON_API_Spec_v1.1.md`（下称"主契约"）**完全独立**：本文不修改主契约的 `AnalysisRequest` / `AnalysisResponse` 任何必填字段、`schema_version`、`result_definition` 与校验规则，也不要求双方按主契约顺序升级。

---

## 1. 定位与独立性

| 项目 | 主契约（v1.1） | 本契约（MetricTrace v1.0） |
|---|---|---|
| 文件 | `AnalysisRequest_<task_id>.json` / `AnalysisResponse_<task_id>.json` | `MetricTrace_<task_id>.jsonl` |
| 版本字段 | `schema_version = "1.1"`（严格校验） | `trace_version = "1.0"`（仅本文档内校验） |
| 内容 | 每个方案六个**顶推全过程最大绝对值**指标（单值，统计全部施工阶段） | 每个方案在**每个关键事件**处的六个指标（序列） |
| 用途 | GA 适应度计算、方案成败判定 | 优化结束后三个推荐方案的逐事件指标展示 |
| 缺失容忍 | 必需 | **可选**：文件或行缺失时 B 端退化为"无逐事件数据"，主流程不受影响 |
| 经济指标 | 不包含 | 不包含 |

职责边界：

- **A 端**：在按主契约逐个方案完成 MIDAS 计算的过程中，把每个关键事件（梁体上墩 / 梁体脱离）处的六项指标追加写入 `MetricTrace_<task_id>.jsonl`。A 端不做方案筛选、不做优化。
- **B 端**：优化全程保留该文件（按 `case_id` 建索引）；优化结束选出推荐方案 / 力学最优 / 支墩最少后，按 `case_id` 取出三条轨迹用于展示。

---

## 2. 术语与事件定义

| 术语 | 定义 |
|---|---|
| 关键事件 | 顶推过程中梁体与支墩发生接触状态变化的时刻，只有两类：`on`（梁体上墩）与 `off`（梁体脱离）。 |
| `distance` | 顶推进程（m）：从顶推起点（d=0）起算，沿顶推方向由小到大；A 侧不由阶段名反推，而由 B 端墩位 x 与模型前/后支承线几何算出：上墩 `d_on = 墩 x − 前支承线`，脱离 `d_off = 墩 x − 后支承线`，阶段名中的数字即该 d；保留 3 位小数。 |
| `pier_id` | 请求 `piers[].pier_id` 原值（如 `P01`、`F01`），用于把事件与方案坐标一一对应。 |
| `pier_no` | 墩号（顶推进程序号）：把一个方案请求中的全部墩（临时墩与永久墩统一）按 `x` 升序、同 `x` 按 `y` 升序、再按 `pier_id` 升序排序后的 1 基序号；沿顶推进程由小到大递增。 |
| `seq` | 事件在本文轨迹中的顺序号，从 1 开始连续递增。 |

**事件顺序（硬性规则）**：

1. 事件按顶推进程由小到大推进：`events[]` 必须按 `distance` **升序**排列，且 `seq` 随数组顺序 1、2、3… 连续递增；
2. `distance` 相同时（同一 `x` 处的多根墩同时发生上墩/脱离），按 `pier_no` 升序排列；
3. 同一根墩最多两条事件：`on` 在 `off` 之前；
4. 每根墩各自成一条事件；同一 `x` 的上下两排墩分别出事件（`distance` 相同、`pier_id` 不同）；
5. 发生在顶推窗口之外的事件（`distance <= 0` 或 `distance >= launch_end`）不写入，这与"初始已压在该墩上 / 终态仍未脱离"的物理情况一致；因此一根墩可以有 0、1 或 2 条事件；
6. 不写拼装、拆除、最终状态等非"梁体上下墩"事件。

**同距离共享工况（A 侧答复 Q2，B 侧已确认接受）**：同一 `distance` 同时发生上墩与脱离时，A 侧只有一个合并 after 工况（如 `顶推41.92-上墩+脱离`），该距离下各墩事件共用这一工况的六项指标，不再按单墩区分先后；B 端按此口径展示曲线。A 侧内部规划按同距离合并为事件组，输出时展开为逐墩事件（答复 Q11）。

---

## 3. 文件命名与写入方式

| 项目 | 约定 |
|---|---|
| 路径 | 与主契约相同的交换目录（默认 `runs/exchange/`） |
| 文件名 | `MetricTrace_<task_id>.jsonl`，`task_id` 必须与同批 `AnalysisRequest` / `AnalysisResponse` 完全一致 |
| 编码 | UTF-8，无 BOM；换行 LF 或 CRLF 均可 |
| 格式 | **JSON Lines**：一行一个 case 的轨迹 JSON 对象，行内不得换行 |
| 写入时机 | 每个任务开始时创建空文件（若已存在同名文件则清空覆盖，避免重试产生重复行）；**每个成功 case 计算完成后立即追加一行并 flush**，不必等整批结束；并行时由 A 侧主进程集中追加，避免并发写冲突 |
| 原子性 | 追加写；B 端解析时忽略无法解析的末行（读到半行视为未写完） |
| 禁止 | 不得写成 `MetricTrace_<task_id>_v2.jsonl`、`trace_<task_id>.json` 等其他文件名；不得对同一任务重复追加同一 `case_id`（重试时先清空重写） |

---

## 4. 单行字段定义

一行 = 一个 `case` 的轨迹对象。

### 4.1 顶层字段

| 字段 | 类型 | 必填 | 说明 |
|---|---|---:|---|
| `trace_version` | string | 是 | 固定 `"1.0"` |
| `task_id` | string | 是 | 同批任务号，必须与 `AnalysisRequest_<task_id>` 一致 |
| `case_id` | string | 是 | 必须与请求中该 case 的 `case_id` 一致 |
| `status` | string | 是 | `"success"` 或 `"failed"`（A 侧按答复 Q6 对失败 case 不写行，以主响应为准；B 端容忍读到失败行并忽略） |
| `units` | object | 是 | 固定 `{"distance": "m", "stress": "MPa"}` |
| `launch` | object | 是 | `launch.launch_end`：顶推总里程（m，正数），用于横轴归一化 |
| `events` | array | 是 | 事件数组，按 §2 顺序规则排列；`status = "failed"` 时为 `[]` |
| `envelope` | object 或 null | 是 | 六项指标在本轨迹全部事件上的包络（逐指标取非 null 最大值），**仅统计事件后工况，与主响应的全过程最大绝对值不是同一口径**（见 §7.2）；`status = "failed"` 时为 `null` |
| `error` | object 或 null | 是 | 失败时 `{"code": "...", "message": "..."}`；成功时为 `null` |
| `generation` | integer | 否 | 对应请求中的 `generation`，便于排查 |
| `individual_id` | integer | 否 | 对应请求中的 `individual_id`，便于排查 |

### 4.2 `events[]` 单项字段

| 字段 | 类型 | 必填 | 说明 |
|---|---|---:|---|
| `seq` | integer | 是 | 事件序号，从 1 连续递增，与数组下标 +1 一致 |
| `pier_id` | string | 是 | 请求 `piers[].pier_id` 原值 |
| `pier_no` | integer | 是 | 墩号（按 §2 规则计算的顶推进程序号，1 基） |
| `pier_type` | string | 否 | `"temporary"` / `"permanent"`，与请求 `pier_type` 一致 |
| `event` | string | 是 | `"on"`（梁体上墩）或 `"off"`（梁体脱离） |
| `distance` | number | 是 | 该事件发生时的顶推进程（m），保留 3 位小数，≥ 0 且 < `launch.launch_end` |
| `metrics` | object | 是 | 六项指标，键名与取值见 §4.3；六个键**必须全部出现**，无有效值时写 `null` |
| `stage_name` | string | 是 | A 侧 MIDAS 中该事件对应的 after 工况名，如 `顶推41.92-上墩`、`顶推96.7-脱离`；同距离混合事件为 `顶推d-上墩+脱离`，仅用于追溯（答复 Q8） |

### 4.3 `metrics` 的六个键（与 B 端 `fitness_config.metrics[].key` 一一对应）

| 键 | 含义 | 对应主契约路径 |
|---|---|---|
| `guide_combined` | 导梁组合应力 | `mechanics.guide_beam.combined_stress_max_abs_mpa.value` |
| `guide_shear` | 导梁剪应力 | `mechanics.guide_beam.shear_stress_max_abs_mpa.value` |
| `arch_combined` | 主拱组合应力 | `mechanics.main_girder.main_arch.combined_stress_max_abs_mpa.value` |
| `arch_shear` | 主拱剪应力 | `mechanics.main_girder.main_arch.shear_stress_max_abs_mpa.value` |
| `tie_combined` | 系梁组合应力 | `mechanics.main_girder.tie_beam.combined_stress_max_abs_mpa.value` |
| `tie_shear` | 系梁剪应力 | `mechanics.main_girder.tie_beam.shear_stress_max_abs_mpa.value` |

取值口径：

- **事件状态**：取该事件**发生完成后**的工况（上墩后 / 脱离后，答复 Q2），不是事件发生前的工况；同一 `distance` 同时有上墩与脱离时，A 侧只有一个合并 after 工况（`顶推d-上墩+脱离`），该距离下各墩事件共用其六项指标；
- **范围内取值**：对应结构组全部单元在该工况下，按主契约 §5 相同分量取绝对值最大值：
  - 组合应力：`Cb(min/max)`、`Cb1(-y+z)`、`Cb2(+y+z)`、`Cb3(+y-z)`、`Cb4(-y-z)`；
  - 剪应力：`Shear-y`、`Shear-z`；
- **单位**：MPa（MIDAS 输出为 kN/m² 时乘 1e-3 换算，与主契约一致）；
- **数值**：有限非负 JSON number，保留 3 位小数；不得用字符串、`NaN` 或 `Infinity`；
- **空值**：该事件时对应结构组不存在（如导梁尚未安装或已拆除）时写 `null`，**不得写 0**（答复 Q4）；A 侧正常 M3 模型在事件阶段三组（导梁、主拱、系梁）均存在，若某组整阶段无结果，按 `RESULT_EXTRACT_FAILED` 判该 case 失败，不写假值。

---

## 5. 样例

### 5.1 成功 case（实际文件为一行，这里换行仅为阅读）

```json
{
  "trace_version": "1.0",
  "task_id": "TASK-GA-INIT-20261228-162436-G001",
  "case_id": "G0001_I001",
  "status": "success",
  "units": {"distance": "m", "stress": "MPa"},
  "launch": {"launch_end": 620.5},
  "events": [
    {
      "seq": 1, "pier_id": "P01", "pier_no": 1, "pier_type": "temporary",
      "event": "on", "distance": 41.92, "stage_name": "顶推41.92-上墩",
      "metrics": {
        "guide_combined": 120.15, "guide_shear": 55.2,
        "arch_combined": 168.4, "arch_shear": 99.8,
        "tie_combined": 150.2, "tie_shear": 71.3
      }
    },
    {
      "seq": 2, "pier_id": "P02", "pier_no": 2, "pier_type": "temporary",
      "event": "on", "distance": 41.92, "stage_name": "顶推41.92-上墩",
      "metrics": {
        "guide_combined": 121.03, "guide_shear": 56.4,
        "arch_combined": 169.1, "arch_shear": 100.5,
        "tie_combined": 149.7, "tie_shear": 72.0
      }
    },
    {
      "seq": 3, "pier_id": "P01", "pier_no": 1, "pier_type": "temporary",
      "event": "off", "distance": 96.7, "stage_name": "顶推96.7-脱离",
      "metrics": {
        "guide_combined": 188.79, "guide_shear": 71.04,
        "arch_combined": 153.9, "arch_shear": 127.56,
        "tie_combined": 141.11, "tie_shear": 73.88
      }
    },
    {
      "seq": 4, "pier_id": "F01", "pier_no": 12, "pier_type": "permanent",
      "event": "on", "distance": 385.62, "stage_name": "顶推385.62-上墩",
      "metrics": {
        "guide_combined": null, "guide_shear": null,
        "arch_combined": 130.22, "arch_shear": 88.4,
        "tie_combined": 132.7, "tie_shear": 64.15
      }
    }
  ],
  "envelope": {
    "guide_combined": 188.79, "guide_shear": 71.04,
    "arch_combined": 169.1, "arch_shear": 127.56,
    "tie_combined": 150.2, "tie_shear": 73.88
  },
  "error": null
}
```

> 上述样例为节选（仅列 4 条事件示意排序与空值写法），实际文件应包含该方案全部关键事件；实际文件中每个 case 的整行 JSON 必须压成一行。

### 5.2 失败 case

```json
{"trace_version":"1.0","task_id":"TASK-GA-INIT-20261228-162436-G001","case_id":"G0001_I007","status":"failed","units":{"distance":"m","stress":"MPa"},"launch":{"launch_end":620.5},"events":[],"envelope":null,"error":{"code":"MODEL_REBUILD_FAILED","message":"Temporary pier P03 coordinate is outside model range"}}
```

> 注：A 侧按答复 Q6 对失败 case **不写轨迹行**，以主响应为准；本节样例仅表示 B 端解析容忍此类行。

---

## 6. 校验规则（B 端解析时执行，A 端写入前应自检）

1. 文件按行读取，忽略空行和无法解析的末行（未写完）；其余行必须是 JSON 对象；
2. 同一文件内 `case_id` 不得重复；`case_id` 必须在同批请求 `cases` 中存在；
3. `trace_version` 必须为 `"1.0"`；不支持的版本整文件忽略并记日志，不影响主流程；
4. `status="success"` 时：`events` 非空；`seq` 等于数组下标 +1；`distance` 非递减；`distance` 相同时 `pier_no` 递增；
5. 每条事件的 `pier_id` 必须在请求 `piers` 中存在；`pier_no` 必须等于按 §2 规则计算的排名；`event` 只能是 `on` / `off`；同一 `(pier_id, event)` 不得重复；同一墩若有 `on`、`off`，则 `on.distance <= off.distance`；
6. `metrics` 六个键必须齐全；值必须是有限非负数或 `null`；若某键所有事件均为 `null`，该键在 `envelope` 中也为 `null`；
7. `envelope[k]` 必须等于所有事件 `metrics[k]` 的非 null 最大值，允许 0.001 MPa 舍入容差；`metrics` 全 null 时 `envelope[k]` 为 `null`；
8. 不满足 4~7 的行：记日志并整行丢弃（该 case 视为"无逐事件数据"），不报错、不阻断主流程。

---

## 7. 与主契约的关系

1. **主响应仍是唯一权威**：方案成功/失败、GA 适应度、推荐结果均以 `AnalysisResponse` 为准；本文件只用于展示逐事件曲线，不参与优化决策。
2. **与主响应的口径差异（A 侧答复 Q9）**：主响应六值按主契约 v1.1 取「顶推全过程最大绝对值」，统计**全部施工阶段**（拼主拱、拼导梁、各事件前/后、最终状态、拆导梁）；本轨迹 `envelope` 只统计关键事件 after 工况，因此 `envelope[k]` 一般**小于**主响应对应值。现成例子：`TASK-GA-INIT-20261225-143838-G001` 的 `G0001_I001`（40 个阶段）中，导梁组合应力最大值在第 39 阶段（最终状态），导梁剪应力、主拱剪应力、系梁剪应力分别在事件前的第 27、19、31 阶段，六项里只有两项落在事件后的第 38 阶段。**不做 `envelope` 与主响应相等（0.001 MPa）的校验**；仅当出现 `envelope[k] > 主响应值 + 0.001` 时记日志提示核查（理论上轨迹应为主响应统计范围的子集）。主响应仍是唯一权威。
3. **缺失回退**：旧任务没有 `MetricTrace_<task_id>.jsonl`，或某个 case 无对应行时，B 端界面提示"该方案未记录逐事件数据"，不影响现有任何功能。
4. **B 端选取三方案**：优化结束时 B 端用推荐方案 / 力学最优 / 支墩最少各自的 `case_id` 在本文件中查对应行；查不到则该方案曲线留空。

---

## 8. 版本与扩展

- 新增可选字段不升级版本；B 端忽略未知字段；
- 已有字段类型或语义发生不兼容变化时升级 `trace_version`（如 `"1.1"`），并按 §6.3 处理；
- 本契约不包含任何经济指标字段（造价、钢材用量等）；
- 变更需 A/B 双方确认并在本文档变更记录中登记。

### 变更记录

| 版本 | 日期 | 说明 |
|---|---|---|
| 1.0 | 2026-12-29 | 初稿：旁路 JSONL、按关键事件（梁体上墩/脱离）逐事件记录六项指标、事件按墩号沿顶推进程由小到大排序 |
| 1.0（修订） | 2026-12-29 | 按 A 侧 Q1–Q11 答复修订：明确 Q2 同距离共享合并 after 工况（B 侧已确认接受）、Q5 `distance` 几何定义、Q8 `stage_name` 必填、Q6 失败 case 不写行、Q9 `envelope` 与主响应全过程最大值口径不同且不做相等校验 |
