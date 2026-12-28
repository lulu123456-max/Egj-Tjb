# MIDAS API 使用笔记

> 来源：`midas-civil-api` 技能文件（2026-12-09）、旧比赛脚本 `C:\Users\wang\Desktop\try_midas_api\API_try.py`（2026-10-27）、以及本项目近期确认的约定。
> 比赛时的对话本身没有进长期记忆，本笔记由这些留档整理而来。

## 1. 两种调用方式

### 方式 A：HTTP 直连（项目当前采用）

```python
import requests
base = "https://moa-engineers.midasit.cn:443/civil"
headers = {"Content-Type": "application/json", "MAPI-Key": "<key>"}
requests.post(base + "/doc/open", headers=headers, json={"Argument": r"D:\...\模型.mcb"})
```

Key 不写进仓库：优先环境变量 `MAPI_KEY`，其次注册表
`HKCU\Software\MIDAS\CVLwNX_CH\CONNECTION\Key`。
完整读取顺序是：显式参数 > 环境变量 `MAPI_KEY` > 注册表 > 本地文件
`_mapi_key.txt`；空白值会继续尝试下一级。联调界面启动时只显示来源和脱敏
后的 Key，不显示完整 Key；需要时点“刷新 MAPI Key”重新读取注册表。

### 方式 B：`midas-civil` Python 包

- 解释器：`D:\python\python.exe`；包装在项目 `lib/`（`pip install --target lib --no-deps ...`）。
- `config.py` 把 `lib` 加进 `sys.path` 并完成连接；脚本开头 `import config; config.connect()`。
- 建模顺序：`Model.new()` → `Model.units('KN','M')` → 材料/截面/节点/单元/边界/荷载 → `Model.create()` → `Model.save(path)` → `Model.analyse()`。
- 结果：`Result.TABLE(...)` 返回 Polars DataFrame，常用 `REACTIONG/DISPLACEMENTG/BEAMFORCE/BEAMSTRESS/TRUSSFORCE`。

## 2. 连接前提（两种方式都一样）

1. Civil NX 已启动（本机 `D:\软件安装\Midas Civil NX\CVLw.exe`），并且**已经打开一个模型文件**；不能停在开始页。
2. 在菜单 **Apps > Connect** 连上云端（注册表 `STARTUP=1` 时会尝试自连）。
3. 联网，地址固定为 `https://moa-engineers.midasit.cn:443/civil`。

报 **`client does not exist`** = 云端没有连上的客户端（没开模型、没点 Connect、Key 不匹配或软件没开），不是网络问题。

联合调试界面（`src/CoordinateGeneration/main.py`）不再提供模型上传或文件选择；模型来源只认 MIDAS 当前活动窗口已打开的 `.mcb`（从 MIDAS 主窗口标题读取，MAPI 没有返回当前文件路径的接口）。MIDAS 未运行、没有打开模型、多个窗口无法确定当前活动模型时只提示，不读取最近项目或历史路径。监控页的“进入Midas”按钮只打开或前置 MIDAS，模型由用户在 MIDAS 中自行打开。

检测到当前模型后，若发现没有已连接的 MAPI 客户端，程序会按现有流程申请一个临时 Key、启动独立 MIDAS 实例并打开该模型的干净副本，再把临时 Key 交给本次会话使用；原 MIDAS 窗口不关闭。直接运行 HTTP/CLI 脚本时仍遵循上面的连接前提。

如果先打开了联调界面、之后才打开 MIDAS 并 Connect，可点“刷新 MAPI Key”重新读取，
无需重启；如果上次准备 MIDAS 或 M4 因缺少 Key 失败，刷新后会再次尝试准备，
并重新提交还没写回最终响应的 M4 任务。
联调界面正常关闭时会自动删除注册表里的 `Key` 值（不删其他注册表项，也不改
环境变量或 `_mapi_key.txt`）；下次运行前需要重新打开 MIDAS、打开模型并点
`Apps > Connect`，再启动界面或点“刷新 MAPI Key”。如果关闭时后台任务仍在运行，
界面会拒绝关闭，也不会提前删 Key。

## 3. HTTP 端点速查（已验证）

| 用途 | 请求 |
| --- | --- |
| 打开模型 | `POST /doc/open`，body `{"Argument": "绝对路径.mcb"}` |
| 运行分析 | `POST /doc/Anal`，body `{}` |
| 施工阶段 | `GET /db/STAG`，取 `STAG[*].NO`、`STAG[*].NAME`（`NO` 不连续，需按 NO 排序） |
| 结构组 | `GET /db/GRUP`，取 `NAME`、`N_LIST`、`E_LIST` |
| 节点/单元/支承 | `GET /db/NODE`、`/db/ELEM`、`/db/CONS`（其余 `/db/*` 不要乱试，批测全 404） |
| 导结果表 | `POST /POST/TABLE`，body `{"Argument": {...}}` |

`/POST/TABLE` 的常用参数：

- `TABLE_NAME` / `TABLE_TYPE`：如 `"Displacements(Global)"` / `"DISPLACEMENTG"`、`"BeamStress"` / `"BEAMSTRESS"`。
- `NODE_ELEMS.KEYS`：节点号或单元号列表（来自结构组的 `N_LIST` / `E_LIST`）。
- `LOAD_CASE_NAMES`：施工阶段结果用 `["合计(CS)"]`，并设 `OPT_CS: true`。
- `STAGE_STEP`：阶段筛选。旧脚本里见过两种写法——直接传 `/db/STAG` 的对象，或传阶段名列表（带 `:001(最后)` 后缀）；正式使用前以真机实测为准。
- `DISP_OPT: "Accumulative"`：位移取累计值。
- `UNIT`：显式指定力/长度单位；应力单位注意 N/mm² 与 MPa 数值相同。
- `EXPORT_PATH`：可选，结果写到本地 JSON；也见过响应里直接带 `DATA`。

`BEAMSTRESS` 的组件列：`Elem, Load, Stage, Step, Part, Axial, Shear-y, Shear-z, Bend(+y), Bend(-y), Bend(+z), Bend(-z), Cb(min/max), Cb1(-y+z), Cb2(+y+z), Cb3(+y-z), Cb4(-y-z)`。

## 4. 结果取数与指标口径（本项目约定）

- 主拱、系梁、导梁在模型里都是梁单元，用 `BEAMSTRESS` 取。
- 组合应力：取 `Cb(min/max)` 或 `Cb1~Cb4` 的最大绝对值。
- 剪应力：取 `Shear-y`、`Shear-z` 的最大绝对值。
- 范围：在对应结构组内遍历**所有单元、所有施工阶段**，取最大绝对值；记录出现时的阶段与单元。
- 实际 `/POST/TABLE` 响应是 `"BeamStress": {"HEAD": [...], "DATA": [[...], ...]}`，不是逐行对象；`DATA` 里还混有 `Stage=最小/最大` 的汇总行，必须先按当前 `STAG` 名称过滤。M4 的 `src/midas_opt/stress_metrics.py` 负责解析和聚合。
- `Axial`、`Bend(*y/*z)` 不得混入组合应力；`Cb` 列和剪应力列从 `kN/m²` 除以 1000 得到 MPa。`critical_stage` 写 `STAG.NO`，`critical_section` 写 `Elem`。
- 不做经济指标；A 不判断场地合法性（禁布、最小间距由 B 负责）。

## 5. 与 B 的对接约定（当前进展）

- 坐标：相对**尾部跨中**的平面坐标；x 沿顶推方向为正，y 取横桥向。A 收到后换算到模型节点。
- 每根支墩是一条记录、一个支撑点；**数量可变**，每个方案重建支承（先清旧、再按新坐标建）。
- 节点吸附容差 0.5 m，超过判失败（`INVALID_COORDINATE`）。
- B 发来的规范文件 `MIDAS_JSON_API_Spec_v1.1.md` 定义了 `AnalysisRequest` / `AnalysisResponse`、按 `case_id` 匹配、失败方案要回填错误。六个指标是：导梁组合/剪应力、主拱组合/剪应力、系梁组合/剪应力；每个值带 `critical_stage`、`critical_section`。
- 项目里的 JSON 收发层已统一到该 Spec：`src/midas_opt/exchange.py` 负责 `AnalysisRequest` / `AnalysisResponse` 的构造、校验与文件读写；原 8 项指标版契约（`docs/接口契约.md`、`docs/json交互方案.md`）已删除。
- M4 入口是 `scripts/run_launch_request.py`：逐案 M3 重建并运行 `/doc/Anal`，默认在 `runs/exchange/` 写 `AnalysisResponse_<task_id>.json` 和 `AnalysisResponse_<task_id>.progress.json`。完整格式和失败码按 `docs/A_SIDE_DATA_WRITE_REQUIREMENTS.md`；最终响应已存在时不能覆盖。
- A 侧不做应力参考限值筛选：MIDAS 返回的超限值或极端值按原样写入响应，由 B 侧 fitness 判为不可行并在遗传优化中淘汰。

## 6. 模型简化思路（自动简化）

1. 体检：读节点、单元、结构组、阶段、工况，标出非受力、重复、无关内容。
2. 规则化简（可配置、逐条可回退）：保留主梁/主拱/系梁/导梁/临时支墩等受力主体；删减附属；板壳与局部细部按影响简化；合并无变化阶段、保留支承切换和关键事件、推进段抽样；关闭温度、收缩徐变等无关分析。
3. 形成基准简化模板：简化做一次，后续每个方案只改支墩坐标和数量。
4. 保真校验：原模型与简化模型同跑 3～5 套方案，六项应力偏差 ≤5% 才接受，否则回退该规则。
5. 留痕：简化动作与偏差写日志，原模型只读。

## 7. 易踩坑

- `Model.analyse()` 前先 `Model.save(path)`（包方式），否则可能弹保存框卡住。
- 单位必须显式；材料/截面优先用 `Material.USER` / `Section.VALUE`，别依赖国别规范代号。
- 多模型用 `MIDAS_Model(key)`，否则全局状态串。
- 求解失败/发散/超时要判废并写状态，不能返回假值；单个失败不影响其他方案。
- 响应 JSON 必须用原子写；A 侧不修改或重命名 B 的请求文件，也不覆盖已有最终响应；需要重算时换用新的 `task_id`。进度边车使用 `queued/running/success/failed` 四种 case 状态。
- 旧脚本里的 Key 是明文写死的，后续统一从环境变量或注册表读，不进仓库。
- 进程残留会导致重复计算，批量运行要清理。
- 施工阶段模式下，`GET /db/NODE`、`GET /db/ELEM` 可能只反映当前显示施工阶段已激活的构件（例如停在“拆导梁”时看不到导梁），但 `.mcb` 文件本身仍完整。要读取完整基础模型，先切到基础/Base Stage；M3 会在读取时检查结构组引用是否齐全。

## 8. 旧资料位置

- `C:\Users\wang\.agents\skills\midas-civil-api\SKILL.md`：包方式完整用法。
- `C:\Users\wang\Desktop\try_midas_api\API_try.py`、`API_try2.ipynb`：HTTP 直连旧脚本。
- `C:\Users\wang\Desktop\try_midas_api\数据提取.xlsx`、`Disp_DL.txt`、`Foc_XL.txt`：比赛时提取的结果。
