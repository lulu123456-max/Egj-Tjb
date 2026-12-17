# GitHub 开发要求

> 固化日期：2026-12-17
> 适用范围：`Egj-Tjb` 仓库全体协作开发人员

---

## 一、分支管理

1. **命名**：按类型使用前缀 `feature/`（新功能）、`fix/`（修缺陷）、`doc/`（文档），后接 `姓名代号-功能简述`，例如 `feature/cx-genetic-algorithm`、`fix/cx-y-coordinate-generation`；英文小写 + 连字符。
2. **生命周期**：从最新 `main` 切出 → 开发 → 提 PR → 合并后立即删除本地和远程分支。
3. **一个分支只做一件事**：做完就合并删掉，不把好几个功能攒在一起。
4. **每天开工先同步**：开始当天工作前，先把本地 `main` 更新到最新，再切出新分支或同步当前分支：

   ```bash
   git switch main
   git pull --rebase origin main
   git switch -
   git rebase main
   ```

## 二、提交与 PR

1. **提交信息**：格式为 `<类型>: <简短说明>`，类型为 `feat` / `fix` / `docs` / `test` / `refactor` / `chore`；一次提交只做一件事，例如 `git commit -m "feat: 新增监控页"`。
2. **PR 填写**：正文按 `.github/pull_request_template.md` 模板逐项填写；若本 PR 依赖另一个尚未合并的 PR，须在正文中注明依赖关系和建议合并顺序。
3. **提 PR 前的验收门槛**：自检脚本通过、全量测试通过、工作区干净（`git status` 无未提交改动），三者满足后方可发起 PR。

## 三、内容管理

1. **自检脚本**：每个功能尽量配备相应的自检脚本，放在 `scripts/check_xxx.py`。
2. **自检标准**：自检与测试使用 `unittest`（`python -m unittest discover -s tests`）；涉及 GUI 的测试设置 `QT_QPA_PLATFORM=offscreen`，避免无界面环境报错。自检脚本与测试结果须在 PR 中写明。
3. **产物不入库**：`runs/`、`exports/`、`*.out`、`*.bak`、`*.CA1` 等运行产物和缓存统一写入 `.gitignore`，不执行 `git add`。
