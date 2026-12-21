# A 侧数据写入要求（MIDAS → B）

> 适用协议：`MIDAS_JSON_API_Spec_v1.1.md`
> 依据代码：`src/midas_opt/exchange.py`、`src/midas_opt/contracts.py`、`src/CoordinateGeneration/monitoring/progress_model.py`
> 本文只规定 **A 侧（MIDAS 分析程序）写回文件** 的要求；请求格式以 SPEC 为准。

---

> ## ⚠️ A 侧重点注意（v1.1 升级，请优先阅读）
>
> 1. **协议版本严格化**：`schema_version` 固定 `"1.1"`，**不接受 `"1.0"` 历史报文**（按 `INVALID_SCHEMA_VERSION` 拒绝）；A 端写回 `AnalysisResponse` 也必须用 `"1.1"`。
> 2. **新增 `pier_type`**：`piers[]` 可带可选字段 `pier_type`（`temporary` 临时墩，缺省 / `permanent` 永久墩）。基础模型只提供上部结构，**不得带任何基础支座约束**；A 端按 B 传来的全部 `piers[]` 坐标重建顶推全过程支承，临时墩和永久墩均参与计算，不入基础模型落梁支座。非法取值按 `INVALID_PIER_TYPE` 拒绝。
> 3. **上线顺序（关键）**：**A 端必须先于 B 端升级**。老 A 端只认 `schema_version="1.0"`，会拒绝 v1.1 报文；B 端须等 A 端能接收 v1.1 后再发。
> 4. **永久墩语义（已明确）**：永久墩是 B 预先设计、位置固定、不参与优化的辅助墩；顶推过程中也参与受力，成桥后继续作为正式桥墩受力。A 端按坐标生成支承，不再从基础模型复用永久支座。
> 5. **评审签字**：按验收标准，本契约类 FP 须 A/B 双方评审签字后方可关闭；签字前下游永久墩系列 FP 保持 `todo`。

---

## 1. 数据流向

```text
B（优化程序）  --AnalysisRequest_<task_id>.json-->  A（MIDAS）
B（优化程序） <--AnalysisResponse_<task_id>.json--  A（MIDAS）
```

- B 负责生成请求文件，**不修改** A 写回的响应文件。
- A 负责读取请求、执行 MIDAS 分析、写回结果。
- 两侧必须使用**同一个 `task_id`**；响应 JSON 体内的 `task_id` 必须与文件名中的 `task_id` 一致。
- 结果匹配以 **`case_id`** 为准，**不允许按数组顺序匹配**。

### 1.1 墩位类型（`pier_type`，Spec v1.1）

A 端读取请求时，`piers[]` 可带可选字段 `pier_type`：

| 取值 | 含义 | A 端处理 |
|---|---|---|
| `temporary`（缺省） | B 优化生成的临时支墩 | 按坐标生成临时支承，参与顶推全过程计算 |
| `permanent` | B 预先设计、位置固定、不参与优化的永久墩 | 按坐标生成支承，参与顶推全过程计算；成桥后继续承担后续受力。基础模型不提供永久支座，A 端不得复用基础模型落梁支座 |

- `pier_type` 缺省时按 `temporary` 处理；非法取值按 `INVALID_PIER_TYPE` 拒绝。
- 响应格式（`AnalysisResponse`）本身不含 `pier_type`，六项指标仍按 `case_id` 回填。
- **基础模型约定**：只保留上部结构（可含荷载和参考阶段），不得有基础支座约束；A 端重建时清空全部旧边界组/约束，所有支承按 B 的 `piers[]` 坐标生成。
- **上线顺序**：A 端须先于 B 端升级；老 A 端只认 `schema_version="1.0"`，会拒绝 v1.1 报文。

---

## 2. 交换目录与文件命名

默认交换目录为项目根目录下的：

```text
runs/exchange/
```

文件命名规则如下：

| 文件 | 命名 | 谁写 | 说明 |
|---|---|---|---|
| 请求 | `AnalysisRequest_<task_id>.json` | B | B 生成的待分析坐标方案 |
| 最终响应 | `AnalysisResponse_<task_id>.json` | A | A 写回的六项力学指标 / 失败原因 |
| 进度边车 | `AnalysisResponse_<task_id>.progress.json` | A（可选） | A 逐 case 写入的中间进度 |

示例：

```text
AnalysisRequest_TASK-GA-INIT-20261217-143000.json
AnalysisResponse_TASK-GA-INIT-20261217-143000.json
AnalysisResponse_TASK-GA-INIT-20261217-143000.progress.json
```

**禁止**写入其他文件名，例如：

```text
result_20261217.json
AnalysisResponse_TASK-..._v2.json
```

B 端监控只按上表前缀 + `task_id` 拼路径扫描；命名不一致时，界面会一直显示“等待 A 侧回填 AnalysisResponse_<task>.json”，且所有 case 保持排队/计算中。

---

## 3. `AnalysisResponse` 顶层字段

A 写回的 JSON 顶层必须包含以下字段：

| 字段 | 类型 | 必填 | 要求 |
|---|---|---:|---|
| `schema_version` | string | 是 | 固定 `"1.1"`（严格校验，不接受 `"1.0"` 历史报文） |
| `message_type` | string | 是 | 固定 `"AnalysisResponse"` |
| `task_id` | string | 是 | 原样回传请求中的 `task_id` |
| `project_id` | string | 是 | 原样回传请求中的 `project_id` |
| `sender` | string | 是 | 固定 `"A"` |
| `receiver` | string | 是 | 固定 `"B"` |
| `created_at` | string | 是 | ISO 8601 时间，例如 `2026-12-17T15:00:00+08:00` |
| `status` | string | 是 | `completed` / `partial_completed` / `failed` |
| `units` | object | 是 | 必须含 `"stress": "MPa"` |
| `error` | object / null | 是 | 任务级错误；无错误时传 `null` |
| `results` | array | 是 | 每个请求 case 对应一项 |
| `failed_case_ids` | array | 是 | 失败 case 的 `case_id` 数组；无失败时为空数组 |

任务级 `status` 判定：

- 无失败 case 且无任务级错误 → `completed`
- 部分失败 → `partial_completed`
- 全部失败或存在任务级错误 → `failed`

---

## 4. `results[]` 单项字段

每个 `results[]` 元素代表一个方案：

| 字段 | 类型 | 必填 | 要求 |
|---|---|---:|---|
| `case_id` | string | 是 | 必须与请求中的 `case_id` 原样一致 |
| `status` | string | 是 | `success` 或 `failed` |
| `mechanics` | object / null | 是 | 成功时填六项指标；失败时传 `null` |
| `analysis_info` | object | 是 | 至少含 `runtime_seconds`；建议含 `stage_count`、`model_rebuild_success`、`solver` |
| `error` | object / null | 是 | 失败时必填，成功时传 `null` |

**重要：**

- 请求里出现的每个 `case_id` 都必须出现在最终 `results[]` 中。
- 缺失的 case 会被 B 侧按失败处理（错误码 `UNKNOWN_ERROR`），但不是合规做法。
- 顺序可以不同，B 侧按 `case_id` 匹配。

---

## 5. 六项力学指标（`mechanics`）

成功 case 的 `mechanics` 必须包含以下六项，结构为嵌套对象：

| 指标路径 | 含义 | B 侧限值（仅用于评分，不需写入 JSON） |
|---|---|---:|
| `guide_beam.combined_stress_max_abs_mpa.value` | 导梁组合应力最大值 | 275 MPa |
| `guide_beam.shear_stress_max_abs_mpa.value` | 导梁剪应力最大值 | 160 MPa |
| `main_girder.main_arch.combined_stress_max_abs_mpa.value` | 主拱组合应力最大值 | 275 MPa |
| `main_girder.main_arch.shear_stress_max_abs_mpa.value` | 主拱剪应力最大值 | 160 MPa |
| `main_girder.tie_beam.combined_stress_max_abs_mpa.value` | 系梁组合应力最大值 | 275 MPa |
| `main_girder.tie_beam.shear_stress_max_abs_mpa.value` | 系梁剪应力最大值 | 160 MPa |

每一项的结构：

```json
{
  "value": 154.32,
  "critical_stage": 18,
  "critical_section": "GB-S07"
}
```

要求：

- `value` 必须是 JSON number，**不得用字符串**；单位为 MPa。
- 取顶推全过程最大绝对值。
- `critical_stage` / `critical_section` 可缺省，但建议填写，便于追溯。
- 不得写入 `cost`、`price`、`steel_weight` 等经济指标字段。

---

## 6. 失败 case 与错误码

失败 case 必须满足：

- `status = "failed"`
- `mechanics = null`
- `error` 为对象，至少含：

```json
{
  "code": "SOLVER_FAILED",
  "message": "求解不收敛",
  "detail": null,
  "recoverable": false
}
```

同时将 `case_id` 加入顶层 `failed_case_ids`。

允许使用的 `error.code`（与 SPEC 第 7 节一致）：

| code | 含义 |
|---|---|
| `INVALID_JSON` | JSON 格式错误 |
| `INVALID_SCHEMA_VERSION` | 协议版本不支持 |
| `INVALID_TASK_ID` | 任务编号缺失或重复 |
| `DUPLICATE_CASE_ID` | 同一任务中存在重复 case_id |
| `INVALID_COORDINATE` | 坐标缺失、非数值或超出合理范围 |
| `INVALID_PIER_TYPE` | 墩位类型非法（只能 temporary / permanent） |
| `EMPTY_PIERS` | 支墩数组为空 |
| `MODEL_REBUILD_FAILED` | MIDAS 模型重构失败 |
| `LOAD_CASE_MISSING` | 顶推分析工况缺失 |
| `SOLVER_FAILED` | MIDAS 求解失败 |
| `RESULT_EXTRACT_FAILED` | 力学结果提取失败 |
| `UNKNOWN_ERROR` | 其他未分类错误 |

---

## 7. 进度边车文件（可选，推荐）

为了在最终响应写出前让 B 侧看到“计算中”，A 可定期写：

```text
AnalysisResponse_<task_id>.progress.json
```

结构：

```json
{
  "task_id": "TASK-GA-INIT-20261217-143000",
  "updated_at": "2026-12-17T15:00:05+08:00",
  "cases": [
    {
      "case_id": "G0012_I003",
      "status": "running",
      "elapsed_s": 12.5
    }
  ]
}
```

要求：

- `cases[].status` 只能是 `queued` / `running` / `success` / `failed`。
- B 侧只把边车状态用于“排队中 / 计算中”展示，**不会用边车覆盖最终响应里的完成态**。
- 全部 case 完成后仍应写最终 `AnalysisResponse_<task_id>.json`；边车不能替代最终响应。

---

## 8. 文件写入规范

1. **编码**：UTF-8，建议无 BOM。
2. **数值**：数值一律使用 JSON number，不得写成字符串。
3. **时间**：ISO 8601，带时区更优。
4. **原子写**：先写同目录临时文件，再 `os.replace` / 重命名，避免 B 侧读到半截 JSON。
5. **不要重命名请求文件**，也不要把结果写回请求文件。
6. **不要修改或删除**已写出的最终响应文件；如需重算，应与 B 侧确认后使用新的 `task_id`。

---

## 9. A 侧自检清单

写回前请逐项确认：

- [ ] 文件名是 `AnalysisResponse_<请求中的 task_id>.json`
- [ ] JSON 体内 `task_id` 与文件名一致
- [ ] `message_type = "AnalysisResponse"`，`schema_version = "1.1"`
- [ ] `sender = "A"`，`receiver = "B"`
- [ ] 请求中的每个 `case_id` 都在 `results[]` 中出现且只出现一次
- [ ] 成功 case 的 `mechanics` 含六项指标，且 `value` 为数值
- [ ] 失败 case 有 `error`，且 `case_id` 已进入 `failed_case_ids`
- [ ] `units.stress = "MPa"`
- [ ] 没有 `cost` / `price` / `steel_weight` 等经济字段
- [ ] 使用原子写，写入过程中不会出现半截 JSON

满足以上要求后，B 侧监控页即可正确显示：排队 / 计算中 / 完成 / 失败、六项力学指标、适应度与失败原因。
