## 这个 PR 做什么

## 改动类型

- [ ] 新功能 feat
- [ ] 修 bug fix
- [ ] 文档 docs
- [ ] 重构 refactor
- [ ] 其他：\____

## 改了哪些文件

- `src/CoordinateGeneration/grid_modeling/grid_model.py`：改 y 值生成逻辑为 ±a
- `scripts/check_row_points.py`：更新测试断言

## 为什么这样改

## 怎么验证

- [ ] 运行 `python scripts/check_ga.py`，结果：\____
- [ ] GUI 冒烟测试通过
- [ ] MIDAS 分析结果合理（六项指标无异常量级）

## 影响范围

- 关联 issue：#____
- 是否改动公共文件：是 / 否（是的话请说明已和谁沟通过）

## 合并前自查（请逐项勾选）

- [ ] 没有直接改 `models/tjb/` 基准模型；如改了，已同步更新 `MODEL.md` 的 SHA-256 指纹和变更记录
- [ ] 没有把 `runs/`、`exports/`、`.out`/`.bak`/`.CA1` 等运行产物提交进来
- [ ] 新增模型放在独立的 `models/<代号>/` 目录，且自带 `MODEL.md`
- [ ] 没有大二进制文件（点云、BIM 模型）直接入 Git
- [ ] 提交信息符合 `类型: 说明` 格式
- [ ] CI 检查全部绿勾（如有红叉请说明原因）

## 截图 / 数据（可选）
