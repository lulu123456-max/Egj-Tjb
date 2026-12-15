# Midas_Api —— 辅助墩位置优化与 MIDAS Civil 建模

顶推施工桥梁**临时支墩（辅助墩）布设位置与钢材型号**的优化研究。核心思路：把“支墩能摆在桥长的哪一段”变成带地面约束的可行域，再用遗传算法搜出一组结构与经济综合最优的墩位。

> 术语说明：本项目的“辅助墩”指顶推施工阶段的临时支墩，不是成桥后的永久辅助墩。

## 目录结构

| 路径 | 内容 |
| --- | --- |
| `models/tjb/` | TJB 基准模型：`TJB.mcb`（权威源）+ `TJB.mct`（文本导出），说明见 `models/tjb/MODEL.md` |
| `src/midas_opt/optimizer.py` | 优化主程序（遗传算法 + 地面约束），当前为单文件原型 |
| `src/midas_opt/contracts.py` | **两人对接契约**：数据结构、状态码、指标表、服务协议 |
| `src/midas_opt/mock.py` | Mock 评价器：不连 MIDAS 也能跑通全流程 |
| `src/midas_opt/config.py` | MAPI Key 与 base_url 的唯一来源 |
| `src/midas_opt/mapi_client.py` | MAPI HTTP 封装（重试/超时/错误翻译） |
| `src/midas_opt/model_intake.py` | 模型体检：读施工阶段与结构组，产出能力清单 |
| `src/midas_opt/simplify.py` | 复杂模型简化规则 + 保真校验 |
| `src/midas_opt/stage_plan.py` | 施工阶段筛选（事件阶段全留 + 推进阶段抽样） |
| `src/midas_opt/support_mapper.py` | 墩位 → 节点/支承组的映射与可行性判定 |
| `src/midas_opt/fea.py` | 评价编排：求解、导表、聚合成 8 项指标、缓存 |
| `src/midas_opt/exchange.py` | JSON 交互层：请求/结果的读写、校验、JSONL 队列 |
| `scripts/probe_mapi.py` | MAPI 能力探针（连不上时先跑它） |
| `scripts/exchange_demo.py` | JSON 交互演示（B 提交 → A 回填 → B 取回） |
| `scripts/mct_outline.py` | 打印 `.mct` 骨架与基线指纹（纯文本解析，不需要 MIDAS） |
| `scripts/demo_pipeline.py` | 用 Mock 跑通端到端演示 |
| `docs/接口契约.md` | 两人对接说明书（改契约前必读） |
| `docs/json交互方案.md` | 墩位 ↔ 计算结果的 JSON 格式与用法 |
| `docs/技术路线.md` | 六阶段实施路线 |
| `docs/分工计划.md` | 两人分工与功能点 |
| `docs/算法说明.md` | 算法组成、编码、适应度与当前实现状态 |
| `docs/reference/` | 参考资料（`辅助墩优化思路.docx`，内容为拱桥施工控制摘录） |
| `runs/` | 运行产物：缓存、简化模型、日志（不入库） |

## 运行

```bash
pip install -r requirements.txt

# 契约测试（两侧改动后都要跑）
python -m unittest discover -s tests -t .

# 不连 MIDAS 的端到端演示
python scripts/demo_pipeline.py

# 连 MIDAS 前先做能力探针
python scripts/probe_mapi.py --model models/tjb/TJB.mcb
```

原型算法仍是交互式输入：`python src/midas_opt/optimizer.py`。

## 模型

`models/tjb/` 是团队唯一基准模型，**保持只读**：

- `TJB.mcb` 是权威源，只能由 MIDAS Civil 打开或 Civil API 驱动；
- `TJB.mct` 是它的文本导出，脚本读写以它为准；
- 修改模型只改 `.mcb`，改完重新导出 `.mct`，随同一个提交；
- 方案变体不放进 `models/`，由脚本生成到 `runs/`。

基线指纹（节点 5444 / 单元 6566 / 施工阶段 73）与校验方法见 `models/tjb/MODEL.md`。

## 当前状态

- 适应度中的 8 项力学指标目前由随机函数生成（`_generate_mechanical_indicators`），**尚未接入 MIDAS 分析结果**，因此现阶段优化结果只对几何与经济项有参考意义。
- 钢材型号的选择在现有实现下会被造价项主导（Q345 单价更高，而强度优势未进入真实响应），实际会收敛到 Q235。
- 无随机种子、无结果落盘、交互式输入，尚不支持批量运行。

## 协作约定

- 改动走分支 + PR，不直接推 `main`；
- **基准目录只读**：`models/tjb/` 由模型负责人维护，其他人不修改；修正时同步更新 `MODEL.md` 的 SHA-256 指纹与变更记录；
- **允许新增模型**：新模型放入独立的 `models/<代号>/` 目录并自带 `MODEL.md`，不动别人的目录；新增不同目录不会产生合并冲突；
- **变体不进 `models/`**：优化产生的墩位方案输出到 `runs/`，不入库；
- 二进制文件无法三方合并，同一路径不能两人并行修改；改前先同步 `main`；
- `.bak` / `.CA1` / `.TD1` 是本地备份与缓存，已退出 git，可从提交历史恢复。

详细规则见 `models/README.md`。
