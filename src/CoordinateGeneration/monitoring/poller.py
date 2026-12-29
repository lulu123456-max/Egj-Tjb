# -*- coding: utf-8 -*-
"""后台轮询器：定时扫描交换目录，通过信号把快照推给监控界面。"""
from __future__ import annotations

import atexit
from pathlib import Path

from PyQt5.QtCore import (
    QCoreApplication, QObject, QThread, QTimer, pyqtSignal, pyqtSlot,
)

from .progress_model import TaskSnapshot, build_snapshot

try:
    from ..qt_runtime import configure_qt_environment  # noqa: F401
except (ImportError, ValueError):  # pragma: no cover
    pass


class _ScanWorker(QObject):
    """常驻后台线程中的扫描工作对象。

    主线程通过 request 信号投递扫描任务；完成后用 finished 把
    TaskSnapshot 发回主线程。线程本身一直存活，不再反复创建/销毁。
    """

    request = pyqtSignal(str, object, object)  # task_id, exchange_dir, fitness_config
    finished = pyqtSignal(object)              # TaskSnapshot

    def __init__(self, parent=None):
        super().__init__(parent)
        self.request.connect(self.run_scan)

    @pyqtSlot(str, object, object)
    def run_scan(self, task_id: str, exchange_dir, fitness_config=None):
        try:
            snapshot = build_snapshot(task_id, exchange_dir, fitness_config)
        except Exception as exc:  # 后台线程绝不把异常抛给界面
            snapshot = TaskSnapshot(task_id=task_id)
            snapshot.warnings.append("扫描失败：{}".format(exc))
        self.finished.emit(snapshot)


class ProgressPoller(QObject):
    """定时器 + 常驻工作线程，周期扫描一个任务的进度。

    用法：
        poller = ProgressPoller(interval_ms=2000)
        poller.snapshot_ready.connect(monitor_tab.on_snapshot)
        poller.watch(task_id, exchange_dir)   # 开始
        poller.stop()                          # 停止

    设计要点：
    - 线程懒启动：只有在 watch() 后才创建，避免测试/空界面启动无用线程。
    - 单线程复用：每次扫描只是往工作线程投递一次 request，不再新建 QThread。
    - 停止/退出时统一 shutdown()，防止 "QThread: Destroyed while running"。
    """

    snapshot_ready = pyqtSignal(object)  # TaskSnapshot

    def __init__(self, interval_ms: int = 2000, parent=None):
        super().__init__(parent)
        self.interval_ms = interval_ms
        self._task_id: str | None = None
        self._exchange_dir: Path | str | None = None
        self._fitness_config: dict | None = None
        self._scanning = False
        self._thread: QThread | None = None
        self._worker: _ScanWorker | None = None

        self._timer = QTimer(self)
        self._timer.timeout.connect(self.scan_once)

        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)
        # 单元测试不会启动 Qt 事件循环，aboutToQuit 不触发；atexit 兜底。
        atexit.register(self.shutdown)

    # ---------------- 生命周期 ----------------
    def _ensure_thread(self):
        if self._thread is not None:
            return
        self._thread = QThread(self)
        self._worker = _ScanWorker()
        self._worker.moveToThread(self._thread)
        self._worker.finished.connect(self._on_scan_finished)
        self._thread.start()

    def shutdown(self):
        """停止定时器并回收线程；aboutToQuit / closeEvent / atexit 均会调用。"""
        try:
            self.stop()
            thread = self._thread
            if thread is not None:
                thread.quit()
                thread.wait(2000)
        except Exception:  # 解释器退出阶段 Qt 对象可能已释放，此处只求不抛异常
            pass
        finally:
            self._worker = None
            self._thread = None

    # ---------------- 对外接口 ----------------
    def watch(
        self,
        task_id: str,
        exchange_dir: Path | str | None = None,
        fitness_config: dict | None = None,
    ):
        """开始监视某任务；会先停掉旧任务，并立即扫描一次。

        fitness_config 为用户界面输入的适应度配置，透传给 build_snapshot，
        保证监控页与求解器用同一份限值/权重计算 score。
        """
        self.stop()
        self._task_id = task_id
        self._exchange_dir = exchange_dir
        self._fitness_config = fitness_config
        self._ensure_thread()
        self._timer.start(self.interval_ms)
        self.scan_once()

    def stop(self):
        """停止监视，但保留工作线程以便下次 watch() 复用。"""
        self._timer.stop()
        self._task_id = None
        self._exchange_dir = None
        self._scanning = False

    def freeze(self, task_id: str | None = None):
        """暂停定时扫描但保留当前监视目标（任务已完成或优化已终止）。

        与 stop() 不同，冻结期间在途扫描的结果仍会回调，界面保留最后一份
        快照；「更新时间」因此停在最后一次扫描时刻，不再每 2 秒跳动。
        之后由 watch() 或 resume() 重新启动定时器。
        传入 ``task_id`` 时仅当仍在监视该任务才冻结，避免误停刚切换的新任务。
        """
        if task_id is not None and self._task_id != task_id:
            return
        self._timer.stop()

    def resume(self):
        """恢复被 freeze() 暂停的定时扫描；仅当仍保留监视目标且未在跑时生效。"""
        if not self._task_id or self._timer.isActive():
            return
        self._timer.start(self.interval_ms)
        self.scan_once()

    @pyqtSlot()
    def scan_once(self):
        if not self._task_id or self._scanning:
            return
        if self._worker is None:
            self._ensure_thread()
        self._scanning = True
        self._worker.request.emit(
            self._task_id, self._exchange_dir, self._fitness_config
        )

    @pyqtSlot(object)
    def _on_scan_finished(self, snapshot: TaskSnapshot):
        self._scanning = False
        if self._task_id and snapshot.task_id == self._task_id:
            self.snapshot_ready.emit(snapshot)
        elif self._task_id:
            # 切换任务期间收到了旧任务结果，立即补扫当前任务
            self.scan_once()
