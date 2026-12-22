# MIDAS API 对接 JSON 使用说明 v1.1

## 1. 文档目的

本文件用于约束“临时支墩布置优化程序 B”与“MIDAS 分析程序/API 负责人 A”之间的数据交换格式。

> **v1.1 相对 v1.0 的变更**：`piers[]` 增加可选字段 `pier_type`（`temporary` / `permanent`，缺省 `temporary`），用于区分临时墩与永久墩；新增错误码 `INVALID_PIER_TYPE`。`schema_version` 固定为 `"1.1"`，**严格校验，不兼容 `schema_version="1.0"` 的历史报文**（老报文按 `INVALID_SCHEMA_VERSION` 拒绝）。A 端须先于 B 端升级，否则老 A 端只认 v1.0 报文。

本版本只传递力学指标，**不含工程造价、钢材用量、费用等经济指标**。B 端负责场地约束、格栅化、遗传算法和优化决策；A 端只负责根据 B 提供的支墩坐标完成 MIDAS 模型重构、顶推全过程分析和力学结果回传。

数据流向如下：

```text
B：格栅化 / 生成候选支墩坐标 / 遗传算法
        │
        │  AnalysisRequest：支墩坐标方案 JSON
        ▼
A：MIDAS 模型重构 / 顶推全过程分析 / 结果提取
        │
        │  AnalysisResponse：六个力学指标 JSON
        ▼
B：适应度评价 / 约束惩罚 / 选择与进化 / 下一代坐标
```

JSON 报文可通过本地文件交换，也可通过 HTTP 接口传输；两种方式使用相同的数据结构。

---

## 2. 总体约定

### 2.1 基本约定

| 项目 | 约定 |
|---|---|
| JSON 版本 | `schema_version = "1.1"`（严格校验，不接受 `"1.0"` 历史报文） |
| 编码 | UTF-8，建议无 BOM |
| 数值格式 | 数值必须使用 JSON number，不得用字符串表示 |
| 时间格式 | ISO 8601，例如 `2026-12-15T12:00:00+08:00` |
| 坐标单位 | `m` |
| 应力单位 | `MPa`；MIDAS 中 `N/mm²` 与 `MPa` 数值相同 |
| 应力取值 | 顶推全过程最大绝对值 |
| 任务标识 | `task_id` 表示一次批量分析任务 |
| 方案标识 | `case_id` 表示一套支墩坐标方案 |
| 结果匹配 | 必须以 `case_id` 匹配，不建议按数组顺序匹配 |
| 未知字段 | 接收方可忽略，但建议记录日志 |
| 经济指标 | 当前版本不设置 `cost`、`price`、`steel_weight` 等字段 |

### 2.2 A 端职责边界

A 端不处理以下内容：

- 场地边界、铁路建筑限界、管线禁区、边坡禁区；
- 支墩最小间距、支墩轴线平行度等布置约束；
- 遗传算法、适应度函数、Pareto 或优化筛选；
- 经济指标计算。

A 端只完成：

1. 读取支墩坐标；
2. 更新 MIDAS 模型中临时支墩位置；
3. 执行顶推全过程分析；
4. 提取六个力学指标；
5. 按本说明返回 JSON。

---

## 3. B → A 请求格式：`AnalysisRequest`

### 3.1 请求示例

```json
{
  "schema_version": "1.1",
  "message_type": "AnalysisRequest",
  "task_id": "TASK-20261215-0001",
  "project_id": "TiedArchBridge_Push_01",
  "sender": "B",
  "receiver": "A",
  "created_at": "2026-12-15T12:00:00+08:00",
  "units": {
    "coordinate": "m",
    "stress": "MPa"
  },
  "coordinate_system": "PROJECT_XY",
  "model_config": {
    "midas_model_version": "MIDAS_V1.0",
    "analysis_scope": "full_launch_process",
    "launch_direction": {
      "x": 1.0,
      "y": 0.0
    }
  },
  "result_definition": {
    "stress_value": "max_absolute_over_all_stages"
  },
  "cases": [
    {
      "case_id": "G0012_I003",
      "generation": 12,
      "individual_id": 3,
      "piers": [
        {
          "pier_id": "P01",
          "x": 125.36,
          "y": 18.5,
          "grid_row": 36,
          "grid_col": 12,
          "pier_type": "permanent"
        },
        {
          "pier_id": "P02",
          "x": 145.36,
          "y": 18.5,
          "grid_row": 36,
          "grid_col": 13,
          "pier_type": "temporary"
        },
        {
          "pier_id": "P03",
          "x": 165.36,
          "y": 18.5,
          "grid_row": 36,
          "grid_col": 14
        }
      ]
    }
  ]
}
```

### 3.2 请求顶层字段说明

| 字段 | 类型 | 必填 | 说明 |
|---|---:|---:|---|
| `schema_version` | string | 是 | 协议版本，v1.1 固定为 `"1.1"`；严格校验，`"1.0"` 历史报文按 `INVALID_SCHEMA_VERSION` 拒绝 |
| `message_type` | string | 是 | 固定为 `"AnalysisRequest"` |
| `task_id` | string | 是 | 批量分析任务唯一编号 |
| `project_id` | string | 是 | 项目或模型编号 |
| `sender` | string | 是 | 发送方，固定为 `"B"` |
| `receiver` | string | 是 | 接收方，固定为 `"A"` |
| `created_at` | string | 是 | 请求生成时间 |
| `units` | object | 是 | 单位说明 |
| `units.coordinate` | string | 是 | 坐标单位，固定为 `"m"` |
| `units.stress` | string | 是 | 应力单位，固定为 `"MPa"` |
| `coordinate_system` | string | 是 | 工程平面坐标系名称，例如 `"PROJECT_XY"` |
| `model_config` | object | 是 | MIDAS 模型和顶推分析配置 |
| `model_config.midas_model_version` | string | 是 | MIDAS 基准模型版本 |
| `model_config.analysis_scope` | string | 是 | 分析范围，当前固定为 `"full_launch_process"` |
| `model_config.launch_direction.x` | number | 是 | 顶推方向向量 x 分量 |
| `model_config.launch_direction.y` | number | 是 | 顶推方向向量 y 分量 |
| `result_definition` | object | 是 | 结果取值规则 |
| `result_definition.stress_value` | string | 是 | 当前固定为 `"max_absolute_over_all_stages"` |
| `cases` | array | 是 | 候选方案数组，至少包含 1 个方案 |

### 3.3 `cases` 字段说明

| 字段 | 类型 | 必填 | 说明 |
|---|---:|---:|---|
| `case_id` | string | 是 | 单套坐标方案唯一编号，响应中必须原样回传 |
| `generation` | integer | 否 | 遗传算法代数 |
| `individual_id` | integer | 否 | 当前代个体编号 |
| `piers` | array | 是 | 支墩坐标数组（含临时墩与永久墩） |

### 3.4 `piers` 字段说明

| 字段 | 类型 | 必填 | 说明 |
|---|---:|---:|---|
| `pier_id` | string | 是 | 支墩编号，例如 `P01` |
| `x` | number | 是 | 工程平面坐标 x，单位 m |
| `y` | number | 是 | 工程平面坐标 y，单位 m |
| `grid_row` | integer | 否 | B 端栅格行号，A 端可忽略 |
| `grid_col` | integer | 否 | B 端栅格列号，A 端可忽略 |
| `section_id` | string | 否 | 支墩截面规格编号；若截面参与优化则建议启用 |
| `pier_type` | string | 否 | 墩位类型：`temporary`（临时墩，缺省）/ `permanent`（永久墩） |

> A 侧定位支承时，若 `y` 没有落在模型纵向支承线上，会把它固定到同侧最近的系梁支承线；
> 导梁段仍按原有规则映射到导梁外侧支承线。这样 B 侧手工标记的永久墩位置不需要精确落在支承线上。

> 如果支墩截面规格当前固定，可不传 `section_id`。  
> 如果支墩截面规格参与优化，则必须随坐标一起传入，否则 A 端无法按候选方案重构 MIDAS 模型。
>
> **墩位类型语义（v1.1）**：`pier_type` 为可选字段，省略时按 `temporary`（临时墩）处理，与 v1.0 写法一致。
> `permanent`（永久墩）是 B 预先设计、位置固定、不参与优化的辅助墩；顶推过程中也参与受力，成桥后继续作为正式桥墩承担后续受力。
> 基础模型只保留上部结构（可含荷载和参考阶段），**不得携带任何基础支座约束**；A 端按 B 传来的全部 `piers[]` 坐标重建顶推全过程支承，临时墩和永久墩均参与计算，不保留或复用基础模型中的落梁支座等永久支座。非法取值按 `INVALID_PIER_TYPE` 拒绝。

---

## 4. A → B 响应格式：`AnalysisResponse`

### 4.1 响应示例

```json
{
  "schema_version": "1.1",
  "message_type": "AnalysisResponse",
  "task_id": "TASK-20261215-0001",
  "project_id": "TiedArchBridge_Push_01",
  "sender": "A",
  "receiver": "B",
  "created_at": "2026-12-15T12:05:30+08:00",
  "status": "completed",
  "units": {
    "stress": "MPa"
  },
  "error": null,
  "results": [
    {
      "case_id": "G0012_I003",
      "status": "success",
      "mechanics": {
        "guide_beam": {
          "combined_stress_max_abs_mpa": {
            "value": 154.32,
            "critical_stage": 18,
            "critical_section": "GB-S07"
          },
          "shear_stress_max_abs_mpa": {
            "value": 46.78,
            "critical_stage": 20,
            "critical_section": "GB-S09"
          }
        },
        "main_girder": {
          "main_arch": {
            "combined_stress_max_abs_mpa": {
              "value": 132.45,
              "critical_stage": 22,
              "critical_section": "MA-S12"
            },
            "shear_stress_max_abs_mpa": {
              "value": 38.1,
              "critical_stage": 17,
              "critical_section": "MA-S09"
            }
          },
          "tie_beam": {
            "combined_stress_max_abs_mpa": {
              "value": 141.23,
              "critical_stage": 21,
              "critical_section": "TB-S10"
            },
            "shear_stress_max_abs_mpa": {
              "value": 29.87,
              "critical_stage": 19,
              "critical_section": "TB-S06"
            }
          }
        }
      },
      "analysis_info": {
        "stage_count": 36,
        "model_rebuild_success": true,
        "solver": "MIDAS/Civil",
        "runtime_seconds": 326.5
      },
      "error": null
    }
  ],
  "failed_case_ids": []
}
```

### 4.2 响应顶层字段说明

| 字段 | 类型 | 必填 | 说明 |
|---|---:|---:|---|
| `schema_version` | string | 是 | 协议版本，v1.1 固定为 `"1.1"`；严格校验，`"1.0"` 历史报文按 `INVALID_SCHEMA_VERSION` 拒绝 |
| `message_type` | string | 是 | 固定为 `"AnalysisResponse"` |
| `task_id` | string | 是 | 必须等于请求中的 `task_id` |
| `project_id` | string | 是 | 必须等于请求中的 `project_id` |
| `sender` | string | 是 | 固定为 `"A"` |
| `receiver` | string | 是 | 固定为 `"B"` |
| `created_at` | string | 是 | 响应生成时间 |
| `status` | string | 是 | 总体状态：`completed` / `partial_completed` / `failed` |
| `units` | object | 是 | 结果单位说明 |
| `units.stress` | string | 是 | 固定为 `"MPa"` |
| `error` | object 或 null | 是 | 任务级错误；无错误时为 `null` |
| `results` | array | 是 | 计算结果数组 |
| `failed_case_ids` | array | 是 | 失败的方案编号数组；无失败时为空数组 |

### 4.3 `results` 字段说明

| 字段 | 类型 | 必填 | 说明 |
|---|---:|---:|---|
| `case_id` | string | 是 | 与原请求中的 `case_id` 一致 |
| `status` | string | 是 | 单个方案状态：`success` / `failed` |
| `mechanics` | object 或 null | 是 | 成功时为力学指标对象；失败时为 `null` |
| `analysis_info` | object | 否 | 分析过程信息 |
| `analysis_info.stage_count` | integer | 否 | 实际计算的顶推工况数 |
| `analysis_info.model_rebuild_success` | boolean | 否 | 模型是否重构成功 |
| `analysis_info.solver` | string | 否 | 求解器名称 |
| `analysis_info.runtime_seconds` | number | 否 | 该方案计算耗时，单位 s |
| `error` | object 或 null | 是 | 单个方案错误；无错误时为 `null` |

---

## 5. 六个力学指标定义

### 5.1 指标路径

| 序号 | 指标 | JSON 路径 |
|---:|---|---|
| 1 | 导梁组合应力 | `mechanics.guide_beam.combined_stress_max_abs_mpa.value` |
| 2 | 导梁剪应力 | `mechanics.guide_beam.shear_stress_max_abs_mpa.value` |
| 3 | 主拱组合应力 | `mechanics.main_girder.main_arch.combined_stress_max_abs_mpa.value` |
| 4 | 主拱剪应力 | `mechanics.main_girder.main_arch.shear_stress_max_abs_mpa.value` |
| 5 | 系梁组合应力 | `mechanics.main_girder.tie_beam.combined_stress_max_abs_mpa.value` |
| 6 | 系梁剪应力 | `mechanics.main_girder.tie_beam.shear_stress_max_abs_mpa.value` |

### 5.2 指标对象字段

每个指标均为对象，结构如下：

| 字段 | 类型 | 必填 | 说明 |
|---|---:|---:|---|
| `value` | number | 是 | 顶推全过程最大绝对值，单位 MPa |
| `critical_stage` | integer | 否 | 最大值出现的顶推工况编号 |
| `critical_section` | string | 否 | 最大值出现的构件截面或单元编号 |

> B 端遗传算法只需要读取 `value`。  
> `critical_stage` 和 `critical_section` 用于结果追踪、超限原因分析和后期报告生成，建议保留。

---

## 6. 单个方案失败响应示例

有限元自动调用中可能出现模型重构失败、工况缺失或求解失败。此时不要返回虚假的力学值，应返回 `status = "failed"` 和 `mechanics = null`。

```json
{
  "case_id": "G0012_I007",
  "status": "failed",
  "mechanics": null,
  "analysis_info": {
    "stage_count": 0,
    "model_rebuild_success": false,
    "solver": "MIDAS/Civil",
    "runtime_seconds": 5.2
  },
  "error": {
    "code": "MODEL_BUILD_FAILED",
    "message": "Temporary pier P03 coordinate is outside model range",
    "detail": "x=999.000, y=18.500",
    "recoverable": false
  }
}
```

B 端遇到失败方案时，建议给该个体赋予较大惩罚值，避免其进入下一代。

---

## 7. 错误码建议

| 错误码 | 含义 |
|---|---|
| `INVALID_JSON` | JSON 格式错误 |
| `INVALID_SCHEMA_VERSION` | 协议版本不支持 |
| `INVALID_TASK_ID` | 任务编号缺失或重复 |
| `DUPLICATE_CASE_ID` | 同一任务中存在重复 `case_id` |
| `INVALID_COORDINATE` | 坐标字段缺失、非数值或超出合理范围 |
| `INVALID_PIER_TYPE` | 墩位类型非法（`pier_type` 只能是 `temporary` 或 `permanent`） |
| `EMPTY_PIERS` | 支墩数组为空 |
| `MODEL_REBUILD_FAILED` | MIDAS 模型重构失败 |
| `LOAD_CASE_MISSING` | 顶推分析工况缺失 |
| `SOLVER_FAILED` | MIDAS 求解失败 |
| `RESULT_EXTRACT_FAILED` | 力学结果提取失败 |
| `UNKNOWN_ERROR` | 其他未分类错误 |

`error` 对象格式：

```json
{
  "code": "SOLVER_FAILED",
  "message": "MIDAS solver did not converge",
  "detail": "case_id=G0012_I009, stage=23",
  "recoverable": false
}
```

---

## 8. A 端推荐处理流程

1. 解析请求 JSON，检查 `schema_version` 和 `message_type`；
2. 校验 `task_id`、`cases`、`case_id` 是否完整且唯一；
3. 对每个 `case`：
   - 根据 `piers[].pier_id` 和坐标更新临时支墩位置；
   - 如存在 `section_id`，同步更新支墩截面；
   - 执行顶推全过程分析；
   - 提取六个力学指标；
4. 将结果写入 `results` 数组；
5. 对失败方案写入 `error`，并将 `case_id` 加入 `failed_case_ids`；
6. 设置响应 `status`：
   - 所有方案成功：`completed`；
   - 部分方案成功：`partial_completed`；
   - 所有方案失败或任务级失败：`failed`；
7. 返回 `AnalysisResponse`。

---

## 9. B 端读取规则

1. 使用 `task_id` 判断响应是否对应当前任务；
2. 按 `case_id` 将响应结果与候选方案一一匹配；
3. 对 `status = "success"` 的方案，读取六个 `value`；
4. 对 `status = "failed"` 的方案，按失败或超限处理；
5. 不读取经济指标字段，因为本版本不设置；
6. 如后续需要分析超限原因，再读取 `critical_stage` 和 `critical_section`。

---

## 10. 扩展字段建议

以下字段当前不是必填，但后续如需增强模型可逐步加入：

| 字段 | 位置 | 用途 |
|---|---|---|
| `section_id` | `piers[]` | 支墩截面规格编号 |
| `pier_type` | `piers[]` | 墩位类型（v1.1 已纳入正文，见 §3.4；缺省 `temporary`） |
| `section_params` | `piers[]` | 截面详细参数，如截面尺寸、材料、弹性模量 |
| `pier_z` | `piers[]` | 支墩顶标高或基础标高 |
| `result_file` | `results[]` | MIDAS 原始结果文件路径 |
| `model_file` | `results[]` | 本次候选方案对应的 MIDAS 模型文件路径 |
| `warnings` | `results[]` | 非致命警告信息 |

扩展原则：

- 新增字段建议使用可选字段；
- 老版本程序可以忽略未知字段；
- 不允许删除或重命名已定义的必填字段；
- 如必须变更字段含义，应升级 `schema_version`。

---

## 11. 对接验收清单

正式联调前建议逐项确认：

- [ ] A 端能正确解析请求 JSON；
- [ ] A 端能按 `case_id` 逐个处理候选方案；
- [ ] A 端能根据 `piers` 坐标重构 MIDAS 模型；
- [ ] A 端能接收 `pier_type`；基础模型的旧边界组/约束全部清空，临时墩和永久墩都按 B 的 `piers[]` 坐标在本阶段模型中重建并参与顶推全过程计算；
- [ ] A 端能完成顶推全过程分析；
- [ ] A 端能提取六个应力指标；
- [ ] 六个指标均为 MPa，且为全过程最大绝对值；
- [ ] 响应中 `task_id` 和 `case_id` 能正确回传；
- [ ] 部分方案失败时，A 端仍返回其他成功方案结果；
- [ ] B 端能按 `case_id` 匹配结果；
- [ ] B 端能对失败方案施加惩罚；
- [ ] 双方文件中不含经济指标字段；
- [ ] 双方日志中保留请求、响应和错误信息，便于复现。

---

## 12. 文件命名建议

若采用本地文件交换，建议命名如下：

```text
AnalysisRequest_TASK-20261215-0001.json
AnalysisResponse_TASK-20261215-0001.json
```

若采用 HTTP 接口，建议路径如下：

```text
POST /api/v1/midas/analysis
```

返回体即本说明中的 `AnalysisResponse`。
