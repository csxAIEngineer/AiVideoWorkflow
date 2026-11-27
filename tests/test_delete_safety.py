"""Deleting a project must stop its worker and never let it resurrect.

Covers the tombstone in write_project, the render stop signal, waiting for the
worker to exit before removing files, and the OSS reference-URL presign fix.
"""

import base64
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import end.db as db
import end.render_loop as rl
import end.server as server
from end.image_store import OssImageStore
from end.image_store import store as store_module

PID = "fffdd6d6b188"


class _Isolated(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = self.root / "projects"
        db.DB_PATH = self.root / "safety.db"
        db._CONN = None
        db.DATA.mkdir()
        db.clear_deleted(PID)
        rl.clear_stop(PID)
        rl._GATES.pop(PID, None)
        rl._THREADS.pop(PID, None)
        rl._RPC_COUNTS.pop(PID, None)

    def tearDown(self):
        # clear_deleted persists now: run it while the temp paths are still set,
        # never against the restored real DB path.
        db.clear_deleted(PID)
        conn = db._CONN
        db.DATA, db.DB_PATH, db._CONN = self._old
        if conn is not None and conn is not self._old[2]:
            conn.close()
        rl.clear_stop(PID)
        rl._GATES.pop(PID, None)
        rl._THREADS.pop(PID, None)
        rl._RPC_COUNTS.pop(PID, None)
        self.tmp.cleanup()

    def _project(self, title="t"):
        return {
            "id": PID,
            "brief": "b",
            "title": title,
            "status": "rendering",
            "stage": "",
            "messages": [],
            "events": [],
            "tasks": [],
            "progress": {},
        }


class TombstoneTest(_Isolated):
    def test_write_project_skips_a_deleted_row(self):
        db.write_project(self._project("original"))
        self.assertEqual(db.read_project(PID)["title"], "original")
        db.mark_deleted(PID)
        db.write_project(self._project("resurrected"))
        self.assertEqual(db.read_project(PID)["title"], "original")

    def test_delete_tombstones_and_blocks_resurrection(self):
        project = self._project()
        db.write_project(project)
        self.assertTrue(db.project_dir(PID).is_dir())
        self.assertTrue(db.delete_project(PID))
        self.assertIsNone(db.read_project(PID))
        self.assertFalse(db.project_dir(PID).exists())
        # A winding-down worker upsert must not bring the row or folder back.
        db.write_project(project)
        self.assertIsNone(db.read_project(PID))
        self.assertFalse(db.project_dir(PID).exists())

    def test_clear_deleted_reallows_a_fresh_write(self):
        db.mark_deleted(PID)
        db.write_project(self._project())
        self.assertIsNone(db.read_project(PID))
        db.clear_deleted(PID)
        db.write_project(self._project())
        self.assertIsNotNone(db.read_project(PID))


class StopSignalTest(_Isolated):
    def test_request_stop_unblocks_gate_and_sleep_raises(self):
        gate = rl.gate_for(PID)
        gate.pause("paused")
        self.assertFalse(gate.is_running())
        rl.request_stop(PID)
        self.assertTrue(gate.is_running())
        self.assertTrue(rl.render_stopped(PID))
        ctx = rl.RenderContext(work_dir=self.root, project_id=PID)
        with self.assertRaises(rl.RenderCancelled):
            ctx.sleep(0.01)
        with self.assertRaises(rl.RenderCancelled):
            ctx.block_while_paused()

    def test_wait_render_exit_returns_after_worker_stops(self):
        ctx = rl.RenderContext(work_dir=self.root, project_id=PID)
        done = threading.Event()

        def worker():
            rl.register_thread(PID)
            try:
                while True:
                    ctx.sleep(0.02)
            except rl.RenderCancelled:
                done.set()

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.assertTrue(rl.thread_alive(PID))
        rl.request_stop(PID)
        self.assertTrue(rl.wait_render_exit(PID, timeout=3))
        self.assertTrue(done.is_set())
        self.assertFalse(rl.thread_alive(PID))


class DeleteRpcTest(_Isolated):
    def test_delete_stops_worker_and_leaves_no_resurrection(self):
        project = self._project()
        db.write_project(project)
        ctx = rl.RenderContext(work_dir=db.project_dir(PID), project_id=PID)
        exited = threading.Event()

        def worker():
            rl.register_thread(PID)
            try:
                while True:
                    ctx.sleep(0.02)
            except rl.RenderCancelled:
                exited.set()

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.assertTrue(rl.thread_alive(PID))

        result = server.rpc_delete_project({"id": PID})
        self.assertEqual(result, {"ok": True, "id": PID})
        self.assertTrue(exited.is_set())
        self.assertFalse(rl.thread_alive(PID))
        self.assertIsNone(db.read_project(PID))
        self.assertFalse(db.project_dir(PID).exists())

        # Even a late write from the dead worker's context cannot resurrect.
        db.write_project(project)
        self.assertIsNone(db.read_project(PID))
        self.assertFalse(db.project_dir(PID).exists())


class StopProtocolTest(_Isolated):
    def test_unregister_clears_only_own_registration(self):
        rl.register_thread(PID)
        self.assertTrue(rl.thread_alive(PID))
        rl.unregister_thread(PID)
        self.assertFalse(rl.thread_alive(PID))
        # A different thread's registration must survive another thread's unregister.
        other = threading.Thread(target=lambda: None)
        rl.register_thread(PID, other)
        rl.unregister_thread(PID)
        self.assertIs(rl._THREADS.get(PID), other)
        rl._THREADS.pop(PID, None)

    def test_delete_waits_for_queue_and_retries(self):
        db.write_project(self._project())
        busy = {"worker_state": "running", "worker_kind": "write"}
        with patch.object(server, "agent_queue") as queue:
            queue.return_value.state_for.return_value = busy
            with self.assertRaises(server.RpcError) as caught:
                server.rpc_delete_project({"id": PID})
        self.assertEqual(caught.exception.code, 409)
        # Tombstone stays; files stay; a retry after the queue drains completes.
        self.assertTrue(db.is_deleted(PID))
        self.assertTrue(db.project_dir(PID).is_dir())
        with patch.object(server, "agent_queue") as queue:
            queue.return_value.state_for.return_value = {"worker_state": "", "worker_kind": ""}
            result = server.rpc_delete_project({"id": PID})
        self.assertEqual(result, {"ok": True, "id": PID})
        self.assertFalse(db.project_dir(PID).exists())

    def test_forget_project_clears_registries(self):
        rl.stop_event_for(PID).set()
        rl.gate_for(PID)
        rl.project_lock(PID)
        rl.register_thread(PID)
        rl.forget_project(PID)
        self.assertFalse(rl.render_stopped(PID))
        self.assertNotIn(PID, rl._GATES)
        self.assertNotIn(PID, rl._LOCKS)
        self.assertNotIn(PID, rl._THREADS)

    def test_save_run_state_and_log_skip_deleted_project(self):
        db.write_project(self._project())
        folder = db.project_dir(PID)
        db.mark_deleted(PID)
        rl.request_stop(PID)
        rl.save_run_state(folder, {"phase": "done"})
        rl._append_render_log(folder, "late failure")
        self.assertFalse((folder / "run_state.json").exists())
        self.assertFalse((folder / "outputs" / "render.log").exists())

    def test_fail_project_does_not_recreate_deleted_folder(self):
        db.write_project(self._project())
        db.delete_project(PID)
        server.fail_project(PID, RuntimeError("late"))
        self.assertFalse(db.project_dir(PID).exists())


class ReferenceUrlPresignTest(_Isolated):
    def test_publish_step_url_presigns_own_canonical_reference(self):
        store = OssImageStore(
            bucket="demo-bucket",
            domain="https://demo-bucket.oss-cn-hangzhou.aliyuncs.com",
            root=self.root,
            access_key_id="id",
            access_key_secret="secret",
        )
        canonical = "https://demo-bucket.oss-cn-hangzhou.aliyuncs.com/projects/%s/images/U1.png" % PID
        signed = canonical + "?OSSAccessKeyId=id&Expires=1795802558&Signature=abc%3D"
        ctx = rl.RenderContext(work_dir=self.root, project_id=PID)
        step = {"public_url": canonical, "output_file": "images/U1.png"}
        with patch.object(rl, "get_image_store", return_value=store), patch.object(
            store_module, "_oss_presign_get", return_value=signed
        ):
            url = rl._publish_step_url(ctx, "U1", step)
        self.assertEqual(url, signed)
        self.assertNotEqual(url, canonical)


class ReplaceStopTest(_Isolated):
    """AL-4a: replace=True must stop the old worker before overwriting it."""

    def test_replace_stops_old_worker_before_new_start(self):
        db.write_project(self._project())
        ctx = rl.RenderContext(work_dir=db.project_dir(PID), project_id=PID)
        order = []
        old_exited = threading.Event()

        def old_worker():
            rl.register_thread(PID)
            try:
                while True:
                    ctx.sleep(0.02)
            except rl.RenderCancelled:
                order.append("old-exit")
                old_exited.set()

        old = threading.Thread(target=old_worker, daemon=True)
        old.start()
        self.addCleanup(old.join, 3)
        self.assertTrue(rl.thread_alive(PID))

        def fake_render(project_id, video_submit_mode="generate"):
            order.append("new-start")

        with patch.object(server, "execute_render", side_effect=fake_render):
            self.assertTrue(server.start_render_thread(PID, replace=True))
            deadline = time.monotonic() + 3
            while rl.thread_alive(PID) and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertTrue(old_exited.is_set())
        self.assertEqual(order, ["old-exit", "new-start"])
        # The fresh render must not inherit the stop signal we set for the old one.
        self.assertFalse(rl.render_stopped(PID))

    def test_replace_refuses_when_old_worker_wont_exit(self):
        manual = threading.Event()

        def stubborn():
            rl.register_thread(PID)
            while not manual.is_set():
                time.sleep(0.01)

        old = threading.Thread(target=stubborn, daemon=True)
        old.start()
        self.addCleanup(old.join, 3)
        self.addCleanup(manual.set)
        deadline = time.monotonic() + 3
        while not rl.thread_alive(PID) and time.monotonic() < deadline:
            time.sleep(0.01)
        with patch.object(server, "wait_render_exit", return_value=False) as wait:
            self.assertFalse(server.start_render_thread(PID, replace=True))
        wait.assert_called_once_with(PID, timeout=10.0)
        # Stop was requested, but the registration was NOT overwritten.
        self.assertTrue(rl.render_stopped(PID))
        self.assertIs(rl._THREADS.get(PID), old)
        self.assertTrue(old.is_alive())

    def test_replace_refuses_deleted_project(self):
        db.write_project(self._project())
        db.mark_deleted(PID)
        self.assertFalse(server.start_render_thread(PID, replace=True))
        self.assertFalse(server.start_render_thread(PID))
        self.assertFalse(rl.thread_alive(PID))

    def test_replace_by_handoff_owner_does_not_stop_itself(self):
        # end/rerun.py _worker_busy lets the handoff owner continue into a
        # rerun: replace must not stop-and-wait on the calling thread itself.
        db.write_project(self._project())
        rl.register_thread(PID)  # the caller (this thread) owns the handoff
        started = threading.Event()

        def fake_render(project_id, video_submit_mode="generate"):
            started.set()

        with patch.object(server, "execute_render", side_effect=fake_render):
            self.assertTrue(server.start_render_thread(PID, replace=True))
            self.assertTrue(started.wait(3))
            deadline = time.monotonic() + 3
            while rl.thread_alive(PID) and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertFalse(rl.render_stopped(PID))
        self.assertFalse(rl.thread_alive(PID))


class PersistentTombstoneTest(_Isolated):
    """AL-5: SQLite tombstones survive a restart, same contract as PG deleted_at."""

    def _restart(self):
        conn = db._CONN
        db._CONN = None
        db._DELETED.clear()
        if conn is not None:
            conn.close()
        db.connect()

    def test_delete_survives_restart(self):
        db.write_project(self._project("original"))
        self.assertTrue(db.delete_project(PID))
        self._restart()
        self.assertTrue(db.is_deleted(PID))
        db.write_project(self._project("resurrected"))
        self.assertIsNone(db.read_project(PID))
        self.assertFalse(db.project_dir(PID).exists())

    def test_mark_deleted_window_survives_restart(self):
        # 409 retry window: tombstone set, row and files still present.
        db.write_project(self._project("original"))
        db.mark_deleted(PID)
        self._restart()
        self.assertTrue(db.is_deleted(PID))
        db.write_project(self._project("resurrected"))
        self.assertEqual(db.read_project(PID)["title"], "original")

    def test_clear_deleted_survives_restart(self):
        db.mark_deleted(PID)
        db.clear_deleted(PID)
        self._restart()
        self.assertFalse(db.is_deleted(PID))
        db.write_project(self._project())
        self.assertIsNotNone(db.read_project(PID))

    def test_write_project_guard_sees_other_connection_tombstone(self):
        db.write_project(self._project("original"))
        db.mark_deleted(PID)
        # Stale in-process cache: only the persistent table knows the tombstone.
        db._DELETED.discard(PID)
        self.assertTrue(db.is_deleted(PID))
        other = db.connect(db_path=db.DB_PATH)
        try:
            db.write_project(self._project("resurrected"), conn=other)
        finally:
            other.close()
        self.assertEqual(db.read_project(PID)["title"], "original")

    def test_should_resume_project_skips_tombstoned(self):
        project = self._project()
        db.write_project(project)
        folder = db.project_dir(PID)
        (folder / "spec.json").write_text("{}", encoding="utf-8")
        self.assertTrue(rl.should_resume_project(project, folder))
        db.mark_deleted(PID)
        self.assertFalse(rl.should_resume_project(project, folder))
        db.clear_deleted(PID)
        self.assertTrue(rl.should_resume_project(project, folder))


class LateWriteGuardTest(_Isolated):
    """AL-4b: after forget_project clears the stop flag, the tombstone still blocks."""

    def test_save_run_state_and_log_skip_after_forget(self):
        db.write_project(self._project())
        folder = db.project_dir(PID)
        db.delete_project(PID)
        rl.request_stop(PID)
        rl.forget_project(PID)
        self.assertFalse(rl.render_stopped(PID))
        rl.save_run_state(folder, {"phase": "done"})
        rl._append_render_log(folder, "late failure")
        self.assertFalse(folder.exists())


class RpcTombstoneTest(_Isolated):
    """AL-4c: mutating RPC entry points reject tombstoned projects."""

    def _upload_params(self, mode=None):
        params = {
            "id": PID,
            "asset_id": "U1",
            "data_base64": base64.b64encode(b"fake-image").decode("ascii"),
        }
        if mode:
            params["mode"] = mode
        return params

    def test_set_asset_image_rejects_deleted_project(self):
        db.write_project(self._project())
        db.delete_project(PID)
        for mode in (None, "reference"):
            with patch.object(server, "_png_bytes", return_value=b"\x89PNG-fake"):
                with self.assertRaises(server.RpcError) as caught:
                    server.rpc_set_asset_image(self._upload_params(mode))
            self.assertEqual(caught.exception.code, 404)
            self.assertFalse(db.project_dir(PID).exists())

    def test_set_asset_image_rejects_tombstoned_window(self):
        # Row still exists (delete inside its retry window): still rejected.
        db.write_project(self._project())
        db.mark_deleted(PID)
        with patch.object(server, "_png_bytes", return_value=b"\x89PNG-fake"):
            with self.assertRaises(server.RpcError) as caught:
                server.rpc_set_asset_image(self._upload_params("reference"))
        self.assertEqual(caught.exception.code, 404)

    def test_request_project_rejects_tombstoned(self):
        db.write_project(self._project())
        db.mark_deleted(PID)
        with self.assertRaises(server.RpcError) as caught:
            server.rpc_get_project({"id": PID})
        self.assertEqual(caught.exception.code, 404)

    def test_save_content_rejects_deleted(self):
        db.write_project(self._project())
        db.delete_project(PID)
        with self.assertRaises(server.RpcError) as caught:
            server.rpc_save_content({"id": PID, "script": "late edit"})
        self.assertEqual(caught.exception.code, 404)
        self.assertFalse(db.project_dir(PID).exists())


class DeleteWaitsRpcTest(_Isolated):
    """AL-4c: delete drains in-flight mutating RPCs before removing files."""

    def _start_long_rpc(self):
        entered = threading.Event()
        release = threading.Event()

        def long_rpc():
            with rl.track_project_rpc(PID):
                entered.set()
                release.wait(5)

        thread = threading.Thread(target=long_rpc, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(release.set)
        self.assertTrue(entered.wait(2))
        return release, thread

    def test_delete_waits_for_in_flight_rpc(self):
        db.write_project(self._project())
        release, rpc_thread = self._start_long_rpc()
        waiting = threading.Event()
        real_wait = rl.wait_rpc_exit

        def spy_wait(project_id, timeout=10.0):
            waiting.set()
            return real_wait(project_id, timeout)

        result = {}

        def do_delete():
            try:
                result["ok"] = server.rpc_delete_project({"id": PID})
            except server.RpcError as error:
                result["error"] = error

        with patch.object(server, "wait_rpc_exit", side_effect=spy_wait):
            delete_thread = threading.Thread(target=do_delete, daemon=True)
            delete_thread.start()
            self.assertTrue(waiting.wait(2))
            self.assertTrue(rl.rpc_in_flight(PID))
            release.set()
            delete_thread.join(12)
        self.assertFalse(delete_thread.is_alive())
        self.assertEqual(result.get("ok"), {"ok": True, "id": PID})
        self.assertIsNone(db.read_project(PID))
        self.assertFalse(db.project_dir(PID).exists())

    def test_delete_409_when_rpc_does_not_drain_then_retry_succeeds(self):
        db.write_project(self._project())
        release, rpc_thread = self._start_long_rpc()
        with patch.object(server, "wait_rpc_exit", return_value=False):
            with self.assertRaises(server.RpcError) as caught:
                server.rpc_delete_project({"id": PID})
        self.assertEqual(caught.exception.code, 409)
        # Tombstone stays; files stay; a retry after the RPC drains completes.
        self.assertTrue(db.is_deleted(PID))
        self.assertTrue(db.project_dir(PID).is_dir())
        release.set()
        rpc_thread.join(3)
        self.assertEqual(server.rpc_delete_project({"id": PID}), {"ok": True, "id": PID})
        self.assertFalse(db.project_dir(PID).exists())

    def test_rpc_call_tracks_project_rpcs(self):
        seen = {}

        def stub(params):
            seen["in_flight"] = rl.rpc_in_flight(PID)
            return {"ok": True}

        with patch.object(server, "_auth_active", return_value=False), patch.object(
            server, "rpc_set_asset_image", side_effect=stub
        ):
            result = server.rpc_call("projects.set_asset_image", {"id": PID})
        self.assertEqual(result, {"ok": True})
        self.assertTrue(seen["in_flight"])
        self.assertFalse(rl.rpc_in_flight(PID))

    def test_rpc_call_delete_does_not_track_itself(self):
        seen = {}

        def stub(params):
            seen["in_flight"] = rl.rpc_in_flight(PID)
            return {"ok": True, "id": PID}

        with patch.object(server, "_auth_active", return_value=False), patch.object(
            server, "rpc_delete_project", side_effect=stub
        ):
            result = server.rpc_call("projects.delete", {"id": PID})
        self.assertEqual(result, {"ok": True, "id": PID})
        self.assertFalse(seen["in_flight"])


if __name__ == "__main__":
    unittest.main()
