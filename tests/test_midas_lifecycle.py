# -*- coding: utf-8 -*-
"""准备 MIDAS 实例归属记录与清理生命周期测试。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import psutil

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt import midas_session  # noqa: E402
from src.midas_opt.config import MapiConfig  # noqa: E402
from src.midas_opt.midas_session import MidasSession  # noqa: E402


class _FakeProcess:
    def __init__(self, name: str, created: float) -> None:
        self._name = name
        self._created = created
        self.terminated = 0
        self.killed = 0

    def name(self) -> str:
        return self._name

    def create_time(self) -> float:
        return self._created

    def is_running(self) -> bool:
        return True

    def terminate(self) -> None:
        self.terminated += 1

    def kill(self) -> None:
        self.killed += 1

    def wait(self, timeout=None) -> int:
        return 0


def _fake_process_factory(table):
    def factory(pid):
        if pid not in table:
            raise psutil.NoSuchProcess(pid)
        return table[pid]

    return factory


def _record(owner_pid, owner_created, midas_pid, midas_created):
    return {
        "owner_pid": owner_pid,
        "owner_create_time": owner_created,
        "midas_pid": midas_pid,
        "midas_create_time": midas_created,
    }


class TestMidasLifecycle(unittest.TestCase):
    def test_records_owned_process_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "owned.json"
            process = Mock()
            process.pid = 7001
            session = MidasSession(ownership_path=path)
            with patch.object(
                midas_session,
                "_process_create_time",
                side_effect=lambda pid: 100.0 if pid == os.getpid() else 200.0,
            ):
                session._record_owned_process_locked(process)

            self.assertEqual(
                midas_session._load_owned_instances(path),
                [_record(os.getpid(), 100.0, 7001, 200.0)],
            )

    def test_ensure_cleans_owned_records_before_reuse(self):
        config = MapiConfig(key="connected-key")
        session = MidasSession(
            config_loader=lambda: config,
            client_factory=lambda item: Mock(),
        )
        session._cleanup_orphaned_owned_instances_locked = Mock()
        session._is_connected = Mock(return_value=True)

        self.assertEqual(session.ensure_connected(), config)

        session._cleanup_orphaned_owned_instances_locked.assert_called_once()

    def test_cleanup_kills_only_dead_owner_owned_midas(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "owned.json"
            midas_session._save_owned_instances(path, [
                _record(900001, 100.0, 7001, 200.0),
                _record(900002, 100.0, 7002, 200.0),
                _record(900003, 100.0, 7003, 200.0),
            ])
            live_owner = _FakeProcess("python.exe", 100.0)
            orphan_midas = _FakeProcess("CVLw.exe", 200.0)
            live_midas = _FakeProcess("CVLw.exe", 200.0)
            foreign_midas = _FakeProcess("notepad.exe", 200.0)
            table = {
                900002: live_owner,
                7001: orphan_midas,
                7002: live_midas,
                7003: foreign_midas,
            }
            session = MidasSession(ownership_path=path)
            with patch.object(
                midas_session.psutil, "Process",
                side_effect=_fake_process_factory(table),
            ):
                session._cleanup_orphaned_owned_instances_locked()

            self.assertEqual(orphan_midas.terminated, 1)
            self.assertEqual(live_midas.terminated, 0)
            self.assertEqual(foreign_midas.terminated, 0)
            remaining = midas_session._load_owned_instances(path)
            self.assertEqual([item["midas_pid"] for item in remaining], [7002])

    def test_cleanup_keeps_current_process_active_instance(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "owned.json"
            midas_session._save_owned_instances(path, [
                _record(os.getpid(), 100.0, 7002, 200.0),
                _record(os.getpid(), 100.0, 7004, 200.0),
            ])
            stale_midas = _FakeProcess("CVLw.exe", 200.0)
            process = Mock()
            process.pid = 7002
            process.poll.return_value = None
            session = MidasSession(ownership_path=path)
            session._process = process
            with patch.object(
                midas_session.psutil, "Process",
                side_effect=_fake_process_factory({7004: stale_midas}),
            ):
                session._cleanup_orphaned_owned_instances_locked()

            self.assertEqual(stale_midas.terminated, 1)
            remaining = midas_session._load_owned_instances(path)
            self.assertEqual([item["midas_pid"] for item in remaining], [7002])

    def test_shutdown_terminates_owned_process_and_removes_record(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "owned.json"
            midas_session._save_owned_instances(path, [
                _record(os.getpid(), 100.0, 7002, 200.0),
            ])
            process = Mock()
            process.pid = 7002
            process.poll.return_value = None
            session = MidasSession(ownership_path=path)
            session._process = process

            session.shutdown()

            process.terminate.assert_called_once()
            process.wait.assert_called_once()
            self.assertIsNone(session._process)
            self.assertEqual(midas_session._load_owned_instances(path), [])

    def test_close_dedicated_instance_skips_orphan_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "owned.json"
            midas_session._save_owned_instances(path, [
                _record(os.getpid(), 100.0, 7002, 200.0),
            ])
            process = Mock()
            process.pid = 7002
            process.poll.return_value = None
            session = MidasSession(ownership_path=path)
            session._process = process
            session._cleanup_orphaned_owned_instances_locked = Mock()

            session.close_dedicated_instance()

            process.terminate.assert_called_once()
            session._cleanup_orphaned_owned_instances_locked.assert_not_called()
            self.assertIsNone(session._process)
            self.assertEqual(midas_session._load_owned_instances(path), [])

    def test_lost_connection_closes_old_owned_instance_before_relaunch(self):
        old = MapiConfig(key="old-key")
        new = MapiConfig(key="new-key")
        session = MidasSession(
            config_loader=lambda: old,
            client_factory=lambda config: Mock(),
        )
        process = Mock()
        process.pid = 7002
        process.poll.return_value = None
        session._process = process
        session._config = old
        session._is_connected = Mock(side_effect=[False, False])
        session._launch_new_instance = Mock(return_value=new)

        self.assertEqual(session.ensure_connected(), new)

        process.terminate.assert_called_once()
        session._launch_new_instance.assert_called_once()

    def test_corrupt_ownership_file_does_not_break_prepare(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "owned.json"
            path.write_text("{not valid json", encoding="utf-8")
            session = MidasSession(ownership_path=path)
            session._cleanup_orphaned_owned_instances_locked()
            self.assertEqual(path.read_text(encoding="utf-8"), "{not valid json")

    def test_shared_session_shutdown_hook_is_safe(self):
        fake = Mock()
        with patch.object(midas_session, "_SESSION", fake):
            midas_session._shutdown_shared_session()
        fake.shutdown.assert_called_once()

    def test_shared_session_owns_state_file_and_registers_exit_hook(self):
        fake_session = Mock()
        with patch.object(midas_session, "_SESSION", None), \
                patch.object(
                    midas_session, "MidasSession",
                    return_value=fake_session,
                ) as constructor, \
                patch.object(midas_session.atexit, "register") as register:
            self.assertIs(
                midas_session.get_midas_session(), fake_session
            )

        constructor.assert_called_once_with(
            ownership_path=midas_session.OWNED_INSTANCES_PATH
        )
        register.assert_called_once_with(
            midas_session._shutdown_shared_session
        )


if __name__ == "__main__":
    unittest.main()
