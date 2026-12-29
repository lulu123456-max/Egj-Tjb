# -*- coding: utf-8 -*-
"""无 MIDAS 一键预览「查看方案细节」弹窗（使用模拟 MetricTrace 数据）。

用法（推荐项目专用虚拟环境）：
    "E:\\00_工作\\8.课题\\5下承式钢箱系杆拱桥整体顶推施工关键技术研究\\临时支墩生成软件\\.venv\\Scripts\\python.exe" scripts/preview_scheme_detail_mock.py
    ... \\python.exe scripts/preview_scheme_detail_mock.py --metric tie_shear
    ... \\python.exe scripts/preview_scheme_detail_mock.py --screenshot preview.png
也可直接双击项目根目录的 preview_mock_detail.bat。

每次打开都会按固定快照自动重建轨迹文件，无需手工准备数据。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    parser = argparse.ArgumentParser(description="预览查看方案细节弹窗（模拟数据）")
    parser.add_argument("--screenshot", help="离屏渲染并保存为 PNG，不弹出窗口")
    parser.add_argument("--only-recommended", action="store_true",
                        help="默认只勾选推荐方案（默认三方案全选）")
    parser.add_argument("--metric", default="guide_combined",
                        help="默认显示的单项指标（默认 guide_combined 导梁组合应力）")
    args = parser.parse_args()

    if args.screenshot:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"

    from src.CoordinateGeneration.qt_runtime import configure_qt_environment
    from src.CoordinateGeneration.ui_theme import apply_theme
    from src.CoordinateGeneration.monitoring import metric_trace as mt
    from src.CoordinateGeneration.monitoring.scheme_detail_dialog import SchemeDetailDialog
    from PyQt5.QtWidgets import QApplication

    configure_qt_environment()
    app = QApplication(sys.argv)
    apply_theme(app)

    # 使用固定快照，避免运行中的程序刷新 exports 下推荐结果导致轨迹失配
    reco_path = ROOT / "examples" / "metric_trace_mock_recommendation.json"
    exchange_dir = ROOT / "runs" / "exchange"
    if not reco_path.is_file():
        raise SystemExit("缺少模拟推荐结果快照：{}".format(reco_path))
    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import generate_mock_metric_trace as mock_gen
    mock_gen.main()
    payload = json.loads(reco_path.read_text(encoding="utf-8"))

    metric_key = args.metric if args.metric in mt.METRIC_KEYS else mt.METRIC_KEYS[0]
    selection = {
        "scheme_indices": [0] if args.only_recommended
                          else list(range(len(payload.get("schemes") or []))),
        "metric_keys": [metric_key],
    }
    dialog = SchemeDetailDialog(
        payload, exchange_dir, ROOT / "exports", selection=selection)
    if args.screenshot:
        dialog.show()
        app.processEvents()
        target = Path(args.screenshot)
        if not dialog.grab().save(str(target)):
            raise SystemExit("截图保存失败：{}".format(target))
        print("已保存预览图：{}".format(target))
        return 0
    dialog.exec_()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
