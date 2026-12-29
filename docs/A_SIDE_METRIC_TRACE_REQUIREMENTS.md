# A 侧对接要求：逐事件六项指标轨迹（MetricTrace v1.0）

> 适用契约：`docs/MetricTrace_JSON_Contract_v1.0.md`（**独立于** `docs/MIDAS_JSON_API_Spec_v1.1.md`）
> 读者：A 侧（MIDAS 分析程序）开发与对接人员
> 目的：请 A 侧确认本文与契约草案中的口径、字段与写入方式；确认后按本文实现。

---

## 1. 目标与边界

- **目标**：A 侧在按主契约逐个方案完成 MIDAS 计算时，把每个**关键事件（梁体上墩 / 梁体脱离）**处的六项力学指标保留下来，写入独立旁路文件 `MetricTrace_<task_id>.jsonl`，一行一个方案。优化结束后 B 侧从中取出推荐方案 / 力学最优 / 支墩最少三个方案的轨迹用于展示。
- **不改主契约**：`AnalysisRequest` / `AnalysisResponse` / `schema_version="1.1"` / `result_definition` 全部保持现状；现有主链路的成功判定、六指标单值、失败码与进度边车也不变。
- **不增加求解**：指标取自 A 侧当前已经计算的关键事件工况，只是把每个事件的值多导出一份；**不要求** A 侧为逐事件曲线新增 MIDAS 求解或补算全阶段工况。
- **A 侧不参与优化**：不做方案筛选、不算适应度、不判断推荐方案。

---

## 2. 文件与写入时机

| 项目 | 要求 |
|---|---|
| 路径 | 与请求/响应同一个交换目录（默认 `runs/exchange/`） |
| 文件名 | `MetricTrace_<task_id>.jsonl`，`task_id` 与同批 `AnalysisRequest` 完全一致 |
| 格式 | UTF-8（无 BOM），JSON Lines：一行 = 一个 case 的轨迹对象（字段见契约 §4） |
| 初始化 | 任务开始处理请求时，**新建空文件（同名已存在则清空覆盖）**，防止重试导致重复行 |
| 追加时机 | 每个 case 计算完成（成功或失败）后**立即追加一行并 flush**；不要等整批结束再一次性写 |
| 写入失败 | 记日志即可，**不得**影响主响应写回与 case 状态；主响应仍是唯一成功判定依据 |
| 失败 case | 可写一行 `status="failed"`、`events=[]`、`envelope=null`、带 `error`；也可不写，B 端以主响应对应状态为准 |
| 禁止 | 不得使用其他文件名（如 `MetricTrace_<task>_v2.jsonl`、`trace_<task>.json`） |

**伪代码：**

```text
trace_path = exchange_dir / f"MetricTrace_{task_id}.jsonl"
open(trace_path, "w", encoding="utf-8").close()        # 任务开始：清空/新建

for case in request.cases:
    result = run_midas_and_extract(case)               # 主流程（含关键事件计算）
    line = build_trace_line(request, case, result)     # 见 §3
    with open(trace_path, "a", encoding="utf-8") as fp:
        fp.write(json.dumps(line, ensure_ascii=False, separators=(",", ":")) + "\n")
        fp.flush()
```

---

## 3. A 侧处理逻辑（逐步）

### 步骤 1：给每个 case 的墩排墩号（`pier_no`）

对一个 case 的**全部墩**（请求 `piers[]` 中的临时墩与永久墩统一处理）：

1. 排序键：`x` 升序 → `y` 升序 → `pier_id` 升序；
2. 排序后的 1 基序号即 `pier_no`（沿顶推进程由小到大递增）；
3. `pier_id` 沿用请求原值，`pier_type` 沿用请求原值（缺省 `temporary`）。

> 目的：请求里临时墩 `P01…` 基本按 x 递增，但永久墩 `F01…` 是追加在末尾的，字面墩号不等于里程顺序；`pier_no` 保证“事件按墩号沿顶推进程由小到大推进”有唯一、可校验的定义。

### 步骤 2：生成/确认关键事件清单

- 事件类型只有两种：`on`（梁体上墩）、`off`（梁体脱离）；
- 每个墩最多两条：`on` 在前、`off` 在后；
- 只保留发生在顶推窗口内的事件：`0 < distance < launch_end`（窗口外不写，例如初始状态已经压在墩上的不写 `on`，终态仍未脱离的不写 `off`）；
- 同一 `x` 的上下两排墩同时上墩/脱离时，**每根墩各出一条事件**（`distance` 相同，`pier_no` 连续）；
- 不写拼装、拆除、最终状态等非"梁体上下墩"事件；
- `events[]` 按 `distance` 升序排列，`distance` 相同按 `pier_no` 升序，`seq` 从 1 连续递增。

### 步骤 3：每个事件取六项指标

在**该事件发生完成后的工况**（上墩后 / 脱离后）读取对应结构组的 BeamStress：

| 指标键 | 结构组（模型组名） | 分量 | 取值 |
|---|---|---|---|
| `guide_combined` | 导梁 | `Cb(min/max)`、`Cb1(-y+z)`、`Cb2(+y+z)`、`Cb3(+y-z)`、`Cb4(-y-z)` | 全组单元绝对值最大 |
| `guide_shear` | 导梁 | `Shear-y`、`Shear-z` | 全组单元绝对值最大 |
| `arch_combined` | 主拱 | 同组合应力分量 | 全组单元绝对值最大 |
| `arch_shear` | 主拱 | 同剪应力分量 | 全组单元绝对值最大 |
| `tie_combined` | 系梁 | 同组合应力分量 | 全组单元绝对值最大 |
| `tie_shear` | 系梁 | 同剪应力分量 | 全组单元绝对值最大 |

- 单位 MPa（MIDAS 输出为 kN/m² 时乘 `1e-3`，与主契约一致）；
- 数值四舍五入保留 **3 位小数**，必须是 JSON number（不得用字符串、`NaN`、`Infinity`）；
- 某结构组在该事件时不存在（如导梁尚未安装或已拆除）→ 对应键写 `null`，**不得写 0**；
- `metrics` 六个键必须全部出现。

### 步骤 4：计算包络 `envelope`

- 对六个指标键分别取该轨迹所有事件中**非 null 值的最大值**；
- 某键在所有事件中均为 null → `envelope` 中该键为 `null`。

### 步骤 5：与主响应核对（A 侧自检）

- 若主响应该 case 的六项指标同样是关键事件包络（当前 A 侧口径），则应有：

  `envelope[k] ≈ AnalysisResponse.results[].mechanics.*.value`（容差 0.001 MPa）

- 不一致时记录日志（写明 `case_id`、指标键、两个值），仍按实际轨迹写出；
- `status="failed"` 的 case：`events=[]`、`envelope=null`，不计算指标。

### 步骤 6：写出一行 JSONL

- 字段完整性与顺序规则按契约 §4、§6 自检；
- 实际文件每行必须是**单个 JSON 对象、无换行**；
- 示例（节选，完整示例见契约 §5）：

```json
{"trace_version":"1.0","task_id":"TASK-GA-INIT-20261228-162436-G001","case_id":"G0001_I001","status":"success","units":{"distance":"m","stress":"MPa"},"launch":{"launch_end":620.5},"events":[{"seq":1,"pier_id":"P01","pier_no":1,"pier_type":"temporary","event":"on","distance":41.92,"metrics":{"guide_combined":120.15,"guide_shear":55.2,"arch_combined":168.4,"arch_shear":99.8,"tie_combined":150.2,"tie_shear":71.3}}],"envelope":{"guide_combined":120.15,"guide_shear":55.2,"arch_combined":168.4,"arch_shear":99.8,"tie_combined":150.2,"tie_shear":71.3},"error":null}
```

---

## 4. B 侧如何使用（供 A 侧了解上下文）

1. 优化全程不读取该文件，仅保留在交换目录；
2. 优化结束得到三方案后，按各方案 `case_id` 读取对应行；
3. 界面以 `distance` 为横轴（可切换阶段序号），展示三方案六项指标的折线/表格；
4. 若某方案无对应行：界面显示"该方案未记录逐事件数据"，不报错；
5. 该文件不参与适应度、不改变推荐结果。

---

## 5. 验收清单（联调时逐项确认）

- [ ] 同一 task 能生成 `MetricTrace_<task_id>.jsonl`，命名与 `task_id` 完全一致；
- [ ] 每个成功 case 恰有一行；`case_id` 与请求一致且不重复；`trace_version="1.0"`；
- [ ] `events` 非空，`seq` 从 1 连续，`distance` 升序，同 distance 时 `pier_no` 升序；
- [ ] 每条事件都带 `pier_id`、`pier_no`（按 §3 步骤 1 排序）、`event`（`on`/`off`）、`distance`；
- [ ] `metrics` 六个键齐全，值为 JSON number 或 `null`，单位 MPa、3 位小数；
- [ ] 结构组不存在的阶段为 `null` 而非 0；
- [ ] `envelope` 等于各事件对应列的非 null 最大值（容差 0.001 MPa）；
- [ ] 与主响应六值核对一致（若主响应为关键事件包络）；
- [ ] 重试同一 task 时文件被重新清空，不产生重复 `case_id` 行；
- [ ] 追加写失败只记日志，不影响主响应与 case 状态；
- [ ] 任务运行中可读到已完成的若干行（逐 case 追加已生效）。

---

## 6. 请 A 侧确认的问题

| 编号 | 问题 | 草案默认口径 | A 侧回复 |
|---:|---|---|---|
| Q1 | 关键事件是否只有"梁体上墩 / 梁体脱离"两类？是否包含拼装、拆除、最终状态？ | 仅 `on` / `off`，其余不写 | |
| Q2 | 每个事件的六项指标取"事件发生后的工况"还是"事件前后两个工况的包络"？ | 事件发生完成后的工况 | |
| Q3 | 同一 `x` 的上下两排墩，是每根墩各出一条事件（同 `distance`），还是合并为一条？ | 每根墩各一条，`distance` 相同 | |
| Q4 | 结构组在该事件不存在时写 `null` 是否可行？是否存在 A 侧无法判断"不存在"只能给 0 的情况？ | 写 `null`，不得写 0 | |
| Q5 | `distance` 的原点与计算方式是否与 B 坐标一致（顶推起点 d=0，沿顶推方向增大）？A 侧现有 `d` 如何得到？ | 顶推起点 0，沿顶推方向增大，保留 3 位小数 | |
| Q6 | A 侧是否方便逐 case 追加写 JSONL 并 flush？还是只能整批结束后一次性写文件？ | 逐 case 追加；若只能整批写，再协商改为任务级覆盖写但仍为 JSONL | |
| Q7 | 事件枚举用英文 `on`/`off` 是否可以？是否需要中文/其他命名？ | `on` / `off` | |
| Q8 | 是否需要保留 `stage_name`（A 侧工况名）与 `analysis_info` 其他字段？ | `stage_name` 可选，建议保留 | |
| Q9 | 主响应六项指标是否就是这些关键事件的包络？若两者口径不同，请说明差异 | 认为是同一包络，要求 `envelope` 与主响应一致 | |
| Q10 | 是否需要一份 A 侧真实样例（1 个 case 的完整轨迹行）用于 B 端联调前校验？ | 需要，确认后请提供 1 行样例 | |
| Q11 | 事件排序：按 `distance` 升序（同距离按 `pier_no` 升序），同一根墩的 `on`、`off` 会与其他墩事件在时序上交错，而不是同一墩两条相邻。是否符合 A 侧计算顺序与 B 侧展示预期？ | 按 `distance` 升序，交错排列 | |

---

## 7. 联调步骤建议

1. A 侧按本要求提供 1 个真实 case 的轨迹行 + 对应主响应 `results[]`；
2. B 侧按契约 §6 校验通过（排序、键名、`envelope` 与主响应一致）；
3. 小批量联调（1 个任务、1 代 case），确认逐 case 追加与 B 端读取；
4. 全量优化跑通后，核对推荐/力学最优/支墩最少三方案轨迹可查、界面曲线与关键事件对应；
5. 双方确认后再决定是否合入仓库文档与实现。
