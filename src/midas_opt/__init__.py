# -*- coding: utf-8 -*-
"""midas_opt：辅助墩布置优化。

子模块（按侧划分）：
- A 侧（仿真链路）：config / mapi_client / model_intake / simplify / stage_plan / support_mapper / fea
- A 侧（自动重建基础）：mct_doc / launch_geometry
- A 侧（自动重建阶段规划）：launch_stage_plan / launch_stage_viewer / launch_population_viewer
- A 侧（M3 API 模型重建）：mapi_model / launch_mapi_rebuild
- A 侧（M4 批量求解与应力回填）：stress_metrics / launch_eval
- A 侧（联调桌面）：midas_desktop（当前模型识别、打开/前置 MIDAS）
- B 侧（生成优化）：grid / fitness / ga / cli / ui
- 共用：contracts（唯一契约）、mock（解耦用假实现）
"""
