# JSON 交互方案：墩位 → 应力结果（v1.1.0）

> 代码：`src/midas_opt/exchange.py`，契约：`src/midas_opt/contracts.py`。
> 测试：`tests/test_exchange.py`。演示：`python scripts/exchange_demo.py`，产物在 `runs/exchange/`。

## 1. 结论

**两套文件（批量 JSONL + 单次 JSON），一个请求一个回包，字段固定。**

- B → A：临时墩二维坐标 `(x, y)` + 规格 + 要哪些指标/明细。
- A → B：8 项汇总指标（含主梁拉压应力、导梁根部应力）+ 可选应力明细（逐阶段极值、最不利单元）。

不选 Excel/CSV（嵌套一压就失真）、不选 pickle（跨版本炸、不可读）、不建数据库（两个人不值当）。

## 2. 目录与文件

```
runs/exchange/
  requests.jsonl              B → A 队列，一行一条
  results.jsonl               A → B 回填，一行一条
  single/r-001.request.json   单次对照（与 jsonl 内容一致）
  single/r-001.result.json
```

`runs/` 已在 `.gitignore` 里，不入库。

## 3. 请求格式（B → A）

```json
{
  "v": "1.1.0",
  "kind": "request",
  "request_id": "r-001",
  "layout_id": "bf4f873aa24d9de8",
  "model": {
    "fingerprint": "a1b2c3d4e5f60718",
    "coordinates": "continuous"
  },
  "layout": {
    "piers": [
      {"x": 12.0, "y": 3.0, "spec": "Q235"},
      {"x": 36.0, "y": 3.0, "spec": "Q345"}
    ]
  },
  "options": {"stage_mode": "key", "timeout_s": 900.0},
  "need": {
    "metrics": ["max_pos_stress", "max_neg_stress", "defl_z", "defl_y",
                "guide_defl", "guide_root_stress", "pier_reaction", "pier_tilt"],
    "details": ["main_stress", "guide_stress"]
  }
}
```

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `v` | 是 | 交互层版本，主版本不同直接拒收 |
| `kind` | 是 | 固定 `"request"` |
| `request_id` | 否 | 缺省等于 `layout_id`；批量时用它对齐结果 |
| `layout_id` | 是 | 坐标算出，接收方**必须重算比对** |
| `model.fingerprint` | 是 | 模型指纹，防止拿旧结果对错模型 |
| `model.coordinates` | 否 | `continuous`（A 生成阶段）/ `discrete`（只能选候选位） |
| `layout.piers[].x/y` | 是 | 工程大地坐标，单位 m，保留 3 位（mm） |
| `layout.piers[].spec` | 否 | 缺省 `Q235`，必须在 `SPEC_REGISTRY` 内 |
| `options.stage_mode` | 否 | `all` / `key` / `sampled`，缺省 `key` |
| `options.timeout_s` | 否 | 单方案超时，缺省 900 s |
| `need.metrics` | 否 | 要哪些汇总指标，缺省全部 8 项 |
| `need.details` | 否 | 要哪些应力明细：`main_stress`（主梁）、`guide_stress`（导梁），缺省两项都要 |

## 4. 结果格式（A → B）

成功：

```json
{
  "v": "1.1.0",
  "kind": "result",
  "request_id": "r-001",
  "layout_id": "bf4f873aa24d9de8",
  "status": "ok",
  "metrics": {
    "max_pos_stress":    {"value": 168.2, "unit": "MPa", "stage": "顶推45m", "entity": "E1024"},
    "max_neg_stress":    {"value": -142.0, "unit": "MPa", "stage": "顶推52m", "entity": "E778"},
    "defl_z":            {"value": 61.3, "unit": "mm", "stage": "顶推45m", "entity": "N1024"},
    "defl_y":            {"value": 8.4, "unit": "mm", "stage": "顶推45m", "entity": "N1024"},
    "guide_defl":        {"value": 92.1, "unit": "mm", "stage": "顶推60m", "entity": "N900"},
    "guide_root_stress": {"value": 201.5, "unit": "MPa", "stage": "顶推60m", "entity": "E901"},
    "pier_reaction":     {"value": 2480.0, "unit": "kN", "stage": "顶推45m", "entity": "N301"},
    "pier_tilt":         {"value": 12.6, "unit": "mm", "stage": "顶推45m", "entity": "N301"}
  },
  "details": {
    "main_stress": {
      "component": "Cb(max)",
      "unit": "MPa",
      "series": [
        {"stage": "顶推45m", "max": 168.2, "min": -142.0},
        {"stage": "顶推52m", "max": 180.5, "min": -150.1}
      ],
      "top": [
        {"element": "E1024", "part": "I", "value": 180.5,
         "stage": "顶推52m", "sign": "tension"}
      ]
    },
    "guide_stress": {
      "component": "Cb(max)",
      "unit": "MPa",
      "series": [{"stage": "顶推60m", "max": 201.5, "min": -88.4}],
      "top": [
        {"element": "E901", "part": "I", "value": 201.5,
         "stage": "顶推60m", "sign": "tension"}
      ]
    }
  },
  "cost": 25000.0,
  "elapsed_s": 43.2,
  "cached": false,
  "diagnostics": {"stages_used": 18, "stages_total": 73},
  "contract_version": "1.1.0"
}
```

失败（任何非 `ok` 都带 `error`）：

```json
{
  "v": "1.1.0", "kind": "result", "request_id": "r-002",
  "layout_id": "0f0e0d0c0b0a0908", "status": "unsupported_layout",
  "metrics": {}, "details": {}, "cost": null, "elapsed_s": 0.4, "cached": false,
  "diagnostics": {"unsupported_indices": [1]},
  "error": {"code": "unsupported_layout", "message": "模型无法在该坐标布置支墩", "detail": {}}
}
```

## 5. 应力结果怎么分两层

B 侧优化只需要**标量**（8 项汇总指标），但复核和写报告要看**明细**。所以分两层：

| 层 | 在哪 | 给谁 | 大小 |
| --- | --- | --- | --- |
| 汇总 | `metrics` | 优化器（每代都要） | 几百字 |
| 明细 | `details` | 人工复核、报告 | 每分组几条到几十条 |

**主梁应力**和**导梁应力**的对应关系固定：

| 明细分组 | 对应汇总指标 | 含义 |
| --- | --- | --- |
| `main_stress` | `max_pos_stress` / `max_neg_stress` | 主梁最大拉应力 / 最大压应力 |
| `guide_stress` | `guide_root_stress` | 导梁根部应力 |

每个分组里：

- `component`：取的是哪一列（`Cb(max)`、`Bend(+z)` 等），说明口径；
- `series`：逐阶段极值，`stage / max / min`，按阶段顺序；
- `top`：绝对值最大的 N 个单元，`element / part / value / stage / sign`，能直接回模型定位。

**不传 `need` 时默认两项都返回**；批量优化时把 `need.details` 传空数组，回包就只剩 8 项标量，跑得快。

## 6. A 怎么从坐标生成施工阶段

`coordinates="continuous"` 时，A 按下面的规则把一组 (x,y) 变成阶段序列：

1. 按 `x` 升序排序，得到支墩沿推进方向的次序；
2. 同一个 `x`、不同 `y` 的视为**同一断面的双排**，同一阶段激活；
3. 阶段按推进里程推进，遇支墩位置时切换到该支承，形成 `advance → support_switch → advance` 序列；
4. 步距、阶段命名、是否保留落梁/张拉阶段，来自**模型级配置**（一次定好），不在每条请求里传。

## 7. 防错（这些检查不做，出错时查三天）

| 检查 | 不做会怎样 |
| --- | --- |
| 重算 `layout_id` 比对 | 手改坐标后结果对不上，静默错 |
| 校验 `model.fingerprint` | 换了模型还用旧结果，结论全废 |
| `spec` 必须在登记表 | 造价按 0 计，优化器会疯狂选未知规格 |
| 指标键与单位白名单 | 单位从 mm 变成 m，优化目标直接失真 |
| 明细分组必须在 `STRESS_GROUPS` | 传错分组名，B 解析到一半才发现 |
| 版本主号比对 | 字段改名后旧文件静默解析成错值 |

这些在 `parse_request` / `parse_result` 里都会抛 `ExchangeError`，不会"尽量解析"。

## 8. 两侧怎么用

**B 侧提交**

```python
from src.midas_opt.exchange import ExchangePaths, build_request, submit

paths = ExchangePaths(root="runs/exchange")
record = build_request(layout, model_fingerprint=fp, request_id="r-001",
                       need_details=("main_stress", "guide_stress"))
submit(record, paths)                      # 追加一行
```

只想要标量提速时：`need_details=()`。

**A 侧处理**

```python
from src.midas_opt.exchange import (append_jsonl, build_result, parse_request,
                                    pending, read_jsonl)

for rid in pending(paths):
    record = next(r for r in read_jsonl(paths.requests) if r["request_id"] == rid)
    parsed = parse_request(record)
    result = evaluator.evaluate(parsed.layout, timeout_s=parsed.timeout_s)
    append_jsonl(paths.results, build_result(result, request_id=rid, model_fingerprint=fp))
```

**B 侧取回**

```python
index = collect(read_jsonl(paths.results))   # {request_id: record}
result = parse_result(index["r-001"])
result.metrics["max_pos_stress"].value       # 标量：给优化器
result.details["main_stress"]["series"]      # 明细：给人看
```

## 9. 失败与重试

- `status != ok` 也照常回填，带 `error.code`，B 侧不需要猜"为什么没结果"。
- `pending()` 只按 id 判断有没有回填，所以 A 崩了重启能接着跑。
- 重试策略由 B 定：`timeout` 可加长重提，`fea_failed` 不建议原样重试，`model_not_ready` 应整体暂停。

## 10. 变更规则

- 加字段：向后兼容，升 minor；接收方忽略未知字段。
- 改字段含义/删字段/改单位：升 major，两侧同 PR。
- 改 `layout_id` 算法：视同 major，且必须清 `runs/cache/`，否则全部缓存失配。
