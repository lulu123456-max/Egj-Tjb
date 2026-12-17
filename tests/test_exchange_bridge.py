# -*- coding: utf-8 -*-
"""exchange_bridge 薄适配层测试。

覆盖 B 侧 JSON 交互的全部职责：请求构造、响应解析、case_id 对齐、
成功/失败 case 映射（失败记 INF 不可行）、文件原子读写、
以及 GA 端到端「导出 → 回填 → 进化一代」闭环。全部离线，不依赖 MIDAS。

exchange 自身的报文校验由 tests/test_exchange.py 覆盖；这里验证的是
"复用 midas_opt.exchange 完整实现 + B 侧适配"这条链路正确。
"""
from __future__ import annotations

import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.CoordinateGeneration.optimization.exchange_bridge import (  # noqa: E402
    SCHEMA_VERSION,
    build_analysis_case,
    build_analysis_request,
    case_result_to_fitness_item,
    export_analysis_request,
    parse_analysis_response,
    read_json,
    results_by_case_id,
    write_json,
)
from src.CoordinateGeneration.optimization.fitness import calculate_fitness  # noqa: E402
from src.CoordinateGeneration.optimization.ga import GeneticSolver  # noqa: E402
from src.CoordinateGeneration.grid_modeling.grid_model import GridModel  # noqa: E402

EXAMPLES = ROOT / "examples"
REQ_SAMPLE = EXAMPLES / "analysis_request_sample.json"
RESP_SAMPLE = EXAMPLES / "analysis_response_sample.json"


def _mechanics(value=10.0):
    """六项指标的合法 mechanics 嵌套对象。"""
    metric = {"value": value, "critical_stage": 1, "critical_section": "E1"}
    return {
        "guide_beam": {
            "combined_stress_max_abs_mpa": dict(metric),
            "shear_stress_max_abs_mpa": dict(metric),
        },
        "main_girder": {
            "main_arch": {
                "combined_stress_max_abs_mpa": dict(metric),
                "shear_stress_max_abs_mpa": dict(metric),
            },
            "tie_beam": {
                "combined_stress_max_abs_mpa": dict(metric),
                "shear_stress_max_abs_mpa": dict(metric),
            },
        },
    }


def _response(case_results, task_id="TASK-BRIDGE"):
    """构造一份合法 AnalysisResponse。"""
    failed = [c["case_id"] for c in case_results if c.get("status") != "success"]
    return {
        "schema_version": SCHEMA_VERSION,
        "message_type": "AnalysisResponse",
        "task_id": task_id,
        "project_id": "TiedArchBridge_Push_01",
        "sender": "A",
        "receiver": "B",
        "status": "completed",
        "units": {"stress": "MPa"},
        "error": None,
        "results": case_results,
        "failed_case_ids": failed,
    }


def _grid():
    grid = GridModel(0.0, -30.0, 120.0, 60.0, grid_size=1.0)
    return grid


class TestBuildRequest(unittest.TestCase):
    def test_build_case_and_request(self):
        case = build_analysis_case(
            "G0001_I001",
            [(125.36, 15.8), (165.36, 15.8)],
            generation=1,
            individual_id=1,
        )
        self.assertEqual(case["case_id"], "G0001_I001")
        req = build_analysis_request("TASK-1", "P1", [case])
        self.assertEqual(req["schema_version"], SCHEMA_VERSION)
        self.assertEqual(req["message_type"], "AnalysisRequest")
        self.assertEqual(req["cases"][0]["case_id"], "G0001_I001")
        # 坐标被完整版规范化为含 pier_id 的对象，x/y 保留
        piers = req["cases"][0]["piers"]
        self.assertEqual(len(piers), 2)
        self.assertAlmostEqual(piers[0]["x"], 125.36)
        self.assertAlmostEqual(piers[0]["y"], 15.8)

    def test_duplicate_case_id_rejected(self):
        one = build_analysis_case("DUP", [(1.0, 15.8)])
        with self.assertRaises(Exception):
            build_analysis_request("TASK-2", "P1", [one, one])

    def test_empty_piers_rejected(self):
        with self.assertRaises(Exception):
            build_analysis_request("TASK-3", "P1", [build_analysis_case("E1", [])])


class TestResponseAdapter(unittest.TestCase):
    def test_success_case_maps_to_fitness_dict(self):
        resp = _response([{
            "case_id": "G0001_I001",
            "status": "success",
            "mechanics": _mechanics(20.0),
            "analysis_info": {"stage_count": 5},
            "error": None,
        }])
        items = results_by_case_id(resp)
        self.assertIn("G0001_I001", items)
        item = items["G0001_I001"]
        self.assertEqual(item["status"], "success")
        self.assertIn("mechanics", item)
        # 扁平 CaseResult.metrics 已还原成 fitness 可读的嵌套路径
        f = calculate_fitness(item)
        self.assertTrue(math.isfinite(f["score"]), f)
        self.assertTrue(f["feasible"])
        self.assertEqual(set(f["values"]), {
            "guide_combined", "guide_shear", "arch_combined",
            "arch_shear", "tie_combined", "tie_shear",
        })

    def test_failed_case_maps_inf_infeasible(self):
        resp = _response([{
            "case_id": "G0001_I002",
            "status": "failed",
            "error": {"code": "SOLVER_FAILED", "message": "不收敛",
                      "detail": None, "recoverable": False},
        }])
        items = results_by_case_id(resp)
        item = items["G0001_I002"]
        self.assertEqual(item["status"], "failed")
        self.assertIsNone(item["mechanics"])
        f = calculate_fitness(item)
        self.assertEqual(f["score"], math.inf)
        self.assertFalse(f["feasible"])

    def test_case_id_order_independent(self):
        """按 case_id 匹配，不依赖 results 数组顺序。"""
        a = {
            "case_id": "C_A", "status": "success",
            "mechanics": _mechanics(10.0), "error": None,
        }
        b = {
            "case_id": "C_B", "status": "success",
            "mechanics": _mechanics(99.0), "error": None,
        }
        items = results_by_case_id(_response([b, a]))
        self.assertLess(calculate_fitness(items["C_A"])["score"],
                        calculate_fitness(items["C_B"])["score"])

    def test_sample_response_parses(self):
        data = json.loads(RESP_SAMPLE.read_text(encoding="utf-8"))
        items = results_by_case_id(data)
        self.assertTrue(items)
        first = next(iter(items.values()))
        self.assertEqual(first["status"], "success")
        self.assertTrue(math.isfinite(calculate_fitness(first)["score"]))

    def test_case_result_to_item_success_and_failure(self):
        parsed = parse_analysis_response(_response([{
            "case_id": "C1", "status": "success",
            "mechanics": _mechanics(5.0), "error": None,
        }]))
        item = case_result_to_fitness_item(parsed.results[0])
        self.assertEqual(item["case_id"], "C1")
        self.assertEqual(item["status"], "success")
        self.assertIn("guide_beam", item["mechanics"])


class TestFileIO(unittest.TestCase):
    def test_write_read_roundtrip(self):
        payload = build_analysis_request("TASK-IO", "P1",
                                         [build_analysis_case("I1", [(1.0, 15.8)])])
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "nested" / "request.json"
            written = export_analysis_request(path, payload)
            self.assertTrue(Path(written).is_file())
            self.assertEqual(read_json(path), payload)

    def test_invalid_json_raises(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "bad.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(Exception):
                read_json(path)


class TestGAEndToEnd(unittest.TestCase):
    """适配层接入 GA 后的完整一代闭环。"""

    GA = {
        "pop_size": 6, "max_gen": 5, "elite": 2,
        "pc": 0.9, "pm": 0.5, "n_min": 3, "n_max": 6,
        "min_spacing": 10.0, "sigma_y": 0.0, "sigma_x": 4.0,
        "seed": 7, "y_amp": 15.8,
    }

    def test_export_apply_step(self):
        solver = GeneticSolver(_grid(), ga=self.GA)
        request = solver.export_population(generation=0, task_id="TASK-E2E")
        self.assertEqual(request["message_type"], "AnalysisRequest")
        self.assertEqual(len(request["cases"]), self.GA["pop_size"])

        results = []
        for case in request["cases"]:
            results.append({
                "case_id": case["case_id"],
                "status": "success",
                "mechanics": _mechanics(20.0),
                "error": None,
            })
        applied = solver.apply_response(_response(results, task_id="TASK-E2E"))
        self.assertEqual(applied["applied"], self.GA["pop_size"])
        self.assertEqual(applied["missing"], [])
        best_before = solver.best_individual()
        self.assertIsNotNone(best_before)
        solver.step()
        self.assertEqual(solver.gen, 1)
        self.assertTrue(all(ind.fitness >= 0 or math.isinf(ind.fitness)
                            for ind in solver.pop))

    def test_missing_case_marked_infeasible(self):
        solver = GeneticSolver(_grid(), ga=self.GA)
        request = solver.export_population(generation=0)
        # 只回传一半 case，其余按缺失处理 -> inf
        half = request["cases"][:self.GA["pop_size"] // 2]
        results = [{
            "case_id": c["case_id"], "status": "success",
            "mechanics": _mechanics(15.0), "error": None,
        } for c in half]
        applied = solver.apply_response(_response(results))
        self.assertEqual(len(applied["missing"]), self.GA["pop_size"] - len(half))
        for case_id in applied["missing"]:
            idx = solver._case_to_index[case_id]
            self.assertEqual(solver.pop[idx].fitness, math.inf)
            self.assertFalse(solver.pop[idx].feasible)


if __name__ == "__main__":
    unittest.main(verbosity=2)
