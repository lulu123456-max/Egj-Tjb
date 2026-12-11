# Midas_Api —— 辅助墩位置优化与 MIDAS Civil 建模

连续梁桥**辅助墩布设位置优化**的研究代码与计算模型。核心思路：把"辅助墩能摆在桥长的哪一段"变成带地面约束的可行域，再用遗传算法搜出一组让结构响应最优的墩位。

## 目录结构

| 路径 | 内容 |
| --- | --- |
| `辅助墩优化算法/main_LixueTianjia.py` | 优化主程序（遗传算法 + 地面约束） |
| `Midas_Project/1/` | MIDAS Civil 计算模型（TJB 系列 .mcb/.mct/.TD1 等） |
| `辅助墩优化思路.docx` | 算法思路与公式推导 |
| `说明.txt` | 备注（待补充） |

## 算法组成

- `GroundConstraint`：把桥长离散成网格，标出不可布墩的约束区（如既有道路、河道），提供可行性判断与"离可行区距离"惩罚值。
- `PierGeneticAlgorithm`：以墩位组合为个体的遗传算法，适应度 = 结构响应 + 约束惩罚。
- `optimize_pier_locations()`：对外入口，输入桥长、墩数、约束区间，输出最优墩位。
- `validate_pier_locations()`：结果校验（最小墩间距、越界、落点是否在约束区）。

## 运行

```bash
pip install numpy
python 辅助墩优化算法/main_LixueTianjia.py
```

## 关于大文件

MIDAS 的分析结果文件（`*.CA6`、`*.OUT`，单个可达 3 GB 以上）超过 GitHub 单文件上限，已在 `.gitignore` 中排除；模型源文件（`.mcb` / `.mct` / `.TD1`）照常入库。需要复现结果时，在 MIDAS Civil 中打开模型重新运行分析即可。
