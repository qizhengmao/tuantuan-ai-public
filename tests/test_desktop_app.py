from __future__ import annotations

import unittest
import tempfile
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch
from types import SimpleNamespace

from desktop_app import (
    _env_flag,
    calculate_dock_rect,
    normalize_insert_request,
    scale_css_rect,
    server_bind_address,
)


class DesktopDockGeometryTests(unittest.TestCase):
    def test_sending_requires_one_time_preview_bound_to_identity_text_and_current_header(self):
        from desktop_app import StandaloneDesktopApi
        target = {"id": "test-person", "key": "测试甲", "name": "测试甲"}
        adapter = MagicMock()
        adapter.inspect.return_value = {"target": "synthetic"}
        backend = MagicMock()
        backend.assert_observation = MagicMock()
        backend.preview.return_value = ("data:image/png;base64,synthetic", ("header-token",))
        api = StandaloneDesktopApi(catalogue_loader=lambda: {"conversations": [target]}, adapter_factory=lambda: adapter)
        api._sender = MagicMock()
        api._sender.perform.return_value = {"status": "observed"}
        request = {"conversation_id": target["id"], "conversation": target["key"], "text": "仅模拟草稿"}
        self.assertEqual(api.send_wechat_text(request)["status"], "rejected")
        with patch("desktop_app.find_wechat_window", return_value=77), patch("src.wechat_visual_sender.WindowsVisualBackend", return_value=backend):
            for change in [{"conversation_id": "wrong"}, {"text": "改过草稿"}]:
                preview = api.preview_wechat_send(request)
                self.assertTrue(preview["ok"])
                result = api.send_wechat_text({**request, "preview_id": preview["preview_id"], **change})
                self.assertEqual(result["status"], "rejected")
            api._sender.perform.assert_not_called()
            preview = api.preview_wechat_send(request)
            result = api.send_wechat_text({**request, "preview_id": preview["preview_id"]})
            self.assertEqual(result["status"], "observed")
            backend.assert_observation.assert_called_with(("header-token",))
            self.assertEqual(api.send_wechat_text({**request, "preview_id": preview["preview_id"]})["status"], "rejected")
            self.assertEqual(api._sender.perform.call_count, 1)

    def test_changed_window_after_preview_cannot_reach_sender(self):
        from desktop_app import StandaloneDesktopApi
        api = StandaloneDesktopApi(catalogue_loader=lambda: {"conversations": [{"id": "a", "key": "甲", "name": "甲"}]}, adapter_factory=MagicMock)
        api._sender = MagicMock()
        backend = MagicMock()
        backend.assert_observation = MagicMock()
        backend.preview.return_value = ("data:image/png;base64,synthetic", ("header-a",))
        request = {"conversation_id": "a", "conversation": "甲", "text": "测试"}
        with patch("desktop_app.find_wechat_window", return_value=77), patch("src.wechat_visual_sender.WindowsVisualBackend", return_value=backend):
            preview = api.preview_wechat_send(request)
            backend.assert_observation.side_effect = ValueError("微信标题已变化")
            result = api.send_wechat_text({**request, "preview_id": preview["preview_id"]})
            self.assertEqual(result["status"], "rejected")
            api._sender.perform.assert_not_called()

    def test_internal_worker_failure_returns_nonzero_and_can_import_sibling(self):
        import sys
        from desktop_app import _run_internal_worker
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scripts = root / 'tools'
            scripts.mkdir()
            worker = scripts / 'worker.py'
            worker.write_text('raise RuntimeError("synthetic failure")', encoding='utf-8')
            original_path = sys.path[:]
            try:
                with patch('desktop_app.RUNTIME_ROOT', root), patch('sys.argv', ['app', '--internal-worker', str(worker)]):
                    with self.assertRaises(SystemExit) as failure:
                        _run_internal_worker()
                self.assertEqual(failure.exception.code, 1)
                self.assertEqual(sys.path[0], str(scripts))
                self.assertIn('synthetic failure', (root / 'internal_worker.error.log').read_text(encoding='utf-8'))
            finally:
                sys.path[:] = original_path

    def test_default_desktop_is_independent_and_never_attaches_wechat(self):
        from desktop_app import main
        from src.pet_desktop import PetDesktopApi
        webview = SimpleNamespace(create_window=MagicMock(), start=MagicMock(),
            screens=[SimpleNamespace(x=0, y=0, width=1920, height=1080)])
        loaded_event = webview.create_window.return_value.events.loaded
        closed_event = webview.create_window.return_value.events.closed
        with patch("sys.argv", ["desktop_app.py"]), patch("src.desktop_instance.DesktopInstance"), patch.dict("sys.modules", {"webview": webview}), patch(
            "desktop_app._prepare_runtime"
        ), patch("desktop_app._run_internal_worker", return_value=False), patch(
            "desktop_app._set_dpi_awareness"
        ), patch("desktop_app._prepare_pet_renderer"), patch("desktop_app.ensure_web_server", return_value=None), patch(
            "desktop_app.WeChatDockManager"
        ) as manager, patch("desktop_app.LocalWebServerMonitor") as monitor:
            main()
        monitor.return_value.start.assert_called_once_with()
        monitor.return_value.close.assert_called_once_with()
        manager.assert_not_called()
        self.assertIn("/pet?v=", webview.create_window.call_args.args[1])
        bridge = webview.create_window.call_args.kwargs["js_api"]
        self.assertIsInstance(bridge, PetDesktopApi)
        self.assertFalse(hasattr(bridge, "send_wechat_text"))
        self.assertTrue(webview.create_window.call_args.kwargs["transparent"])
        self.assertNotIn("x", webview.create_window.call_args.kwargs)
        self.assertNotIn("y", webview.create_window.call_args.kwargs)
        with patch.object(bridge, "place_initial") as place:
            loaded_event.__iadd__.call_args.args[0]()
        place.assert_called_once_with()
        closed_event.__iadd__.call_args.args[0]()
        self.assertEqual(monitor.return_value.close.call_count, 2)

    def test_server_bind_address_uses_requested_port(self) -> None:
        self.assertEqual(
            server_bind_address("http://127.0.0.1:8010"),
            ("127.0.0.1", 8010),
        )

    def test_env_flag_accepts_common_true_values(self) -> None:
        import os

        previous = os.environ.get("TEST_WORKBENCH_FLAG")
        try:
            for value in ("1", "true", "YES", "on"):
                os.environ["TEST_WORKBENCH_FLAG"] = value
                self.assertTrue(_env_flag("TEST_WORKBENCH_FLAG"))
        finally:
            if previous is None:
                os.environ.pop("TEST_WORKBENCH_FLAG", None)
            else:
                os.environ["TEST_WORKBENCH_FLAG"] = previous

    def test_env_flag_defaults_to_false(self) -> None:
        import os

        previous = os.environ.pop("TEST_WORKBENCH_FLAG", None)
        try:
            self.assertFalse(_env_flag("TEST_WORKBENCH_FLAG"))
        finally:
            if previous is not None:
                os.environ["TEST_WORKBENCH_FLAG"] = previous

    def test_dock_rect_matches_shell_split_and_toolbar(self) -> None:
        self.assertEqual(
            calculate_dock_rect((10, 20, 1910, 1120)),
            (1116, 72, 790, 1044),
        )

    def test_dock_rect_keeps_a_usable_minimum_size(self) -> None:
        self.assertEqual(
            calculate_dock_rect((0, 0, 800, 500)),
            (468, 52, 420, 444),
        )

    def test_css_rect_scales_to_physical_pixels(self) -> None:
        self.assertEqual(scale_css_rect((70, 0, 1116, 900), 120), (88, 0, 1395, 1125))

    def test_insert_request_preserves_confirmed_conversation(self) -> None:
        self.assertEqual(
            normalize_insert_request({"text": "  好的  ", "conversation": " 张三 "}),
            ("好的", "张三"),
        )

    def test_insert_request_keeps_legacy_text_payloads(self) -> None:
        self.assertEqual(normalize_insert_request("  收到  "), ("收到", ""))

    def test_insert_request_rejects_accidental_large_paste(self) -> None:
        with self.assertRaisesRegex(ValueError, "回复内容过长"):
            normalize_insert_request({"text": "x" * 10_001})


class LocalWebServerMonitorTests(unittest.TestCase):
    def make_monitor(self, *, owned=None, **kwargs):
        from desktop_app import LocalWebServerMonitor
        self.now = 0.0
        self.health = MagicMock(return_value=False)
        self.new_process = MagicMock()
        self.new_process.poll.return_value = None
        self.starter = MagicMock(return_value=self.new_process)
        return LocalWebServerMonitor("http://127.0.0.1:8765", owned,
            health_check=self.health, starter=self.starter,
            clock=lambda: self.now, **kwargs)

    def test_reused_server_is_recovered_only_after_consecutive_failures(self):
        monitor = self.make_monitor()
        monitor.check_once()
        monitor.check_once()
        self.starter.assert_not_called()
        self.health.return_value = True
        monitor.check_once()
        self.health.return_value = False
        monitor.check_once()
        monitor.check_once()
        self.starter.assert_not_called()
        monitor.check_once()
        self.starter.assert_called_once_with("http://127.0.0.1:8765")
        monitor.close()
        self.new_process.terminate.assert_called_once_with()

    def test_reused_external_server_remains_unowned_even_after_recovery_race(self):
        monitor = self.make_monitor(failure_threshold=1)
        self.starter.return_value = None  # Someone else restored the server.
        monitor.check_once()
        monitor.close()
        self.new_process.terminate.assert_not_called()
        self.assertIsNone(monitor._owned)

    def test_alive_owned_process_never_gets_a_duplicate_when_health_fails(self):
        owned = MagicMock()
        owned.poll.return_value = None
        monitor = self.make_monitor(owned=owned, failure_threshold=1)
        for _ in range(10):
            self.now += 60
            monitor.check_once()
        self.starter.assert_not_called()
        monitor.close()
        monitor.close()
        owned.terminate.assert_called_once_with()

    def test_exited_owned_process_is_replaced_without_terminating_old_handle(self):
        old = MagicMock()
        old.poll.return_value = 1
        monitor = self.make_monitor(owned=old, failure_threshold=1)
        monitor.check_once()
        self.starter.assert_called_once()
        old.terminate.assert_not_called()
        monitor.close()
        self.new_process.terminate.assert_called_once()

    def test_unknown_owned_process_state_does_not_start_duplicate(self):
        old = MagicMock()
        old.poll.side_effect = OSError("synthetic")
        monitor = self.make_monitor(owned=old, failure_threshold=1)
        monitor.check_once()
        self.starter.assert_not_called()
        monitor.close()

    def test_failed_restarts_back_off_with_a_cap_and_success_resets_delay(self):
        monitor = self.make_monitor(failure_threshold=1, interval=5, max_backoff=20)
        self.starter.side_effect = RuntimeError("synthetic startup failure")
        for instant, calls in ((0, 1), (4, 1), (5, 2), (14, 2), (15, 3), (34, 3), (35, 4), (54, 4), (55, 5)):
            self.now = instant
            monitor.check_once()
            self.assertEqual(self.starter.call_count, calls)
        self.health.return_value = True
        monitor.check_once()
        self.health.return_value = False
        self.now = 56
        monitor.check_once()
        self.assertEqual(self.starter.call_count, 6)
        self.assertEqual(monitor._next_retry, 61)

    def test_health_check_exception_is_a_failure_instead_of_killing_monitor(self):
        monitor = self.make_monitor(failure_threshold=1)
        self.health.side_effect = OSError("synthetic")
        monitor.check_once()
        self.starter.assert_called_once()
        monitor.close()

    def test_monitor_only_accepts_http_loopback_root_urls(self):
        from desktop_app import LocalWebServerMonitor
        for url in ("http://127.0.0.1:8765", "http://127.0.0.2/", "http://localhost:8765", "http://[::1]:8765"):
            with self.subTest(url=url):
                self.assertTrue(LocalWebServerMonitor._is_local_url(url))
        for url in ("http://example.com", "http://192.168.1.2", "https://localhost:8765", "/", "http://", "http://localhost:bad", "http://u:p@localhost", "http://localhost/api", "http://localhost/?x=1", "http://localhost/#x"):
            with self.subTest(url=url):
                health, starter = MagicMock(), MagicMock()
                monitor = LocalWebServerMonitor(url, health_check=health, starter=starter)
                monitor.start()
                monitor.check_once()
                monitor.close()
                health.assert_not_called()
                starter.assert_not_called()

    def test_close_during_pending_start_cleans_only_returned_owned_process(self):
        monitor = self.make_monitor(failure_threshold=1)
        entered, release = threading.Event(), threading.Event()
        def start(_):
            entered.set()
            self.assertTrue(release.wait(2))
            return self.new_process
        self.starter.side_effect = start
        worker = threading.Thread(target=monitor.check_once)
        worker.start()
        try:
            self.assertTrue(entered.wait(1))
            monitor.check_once()  # Concurrent health/retry must stay single-flight.
            self.starter.assert_called_once()
            monitor.close()  # Must not wait for the pending starter.
        finally:
            release.set()
            worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertIsNone(monitor._owned)
        self.new_process.terminate.assert_called_once()
        monitor.check_once()
        self.starter.assert_called_once()

    def test_close_during_health_check_cannot_start_service(self):
        monitor = self.make_monitor(failure_threshold=1)
        self.health.side_effect = lambda _: monitor.close() or False
        monitor.check_once()
        self.starter.assert_not_called()

    def test_monitor_worker_is_background_and_can_be_stopped(self):
        monitor = self.make_monitor(interval=.01, failure_threshold=1)
        checked = threading.Event()
        self.health.side_effect = lambda _: checked.set() or True
        monitor.start()
        thread = monitor._thread
        try:
            self.assertTrue(checked.wait(1))
            self.assertTrue(thread.daemon)
            monitor.start()
            self.assertIs(monitor._thread, thread)
        finally:
            monitor.close()
        self.assertFalse(thread.is_alive())
        self.starter.assert_not_called()

    def test_cancelled_pending_ensure_reaps_new_owned_process(self):
        from desktop_app import ensure_web_server
        stop = threading.Event()
        process = MagicMock()
        process.poll.side_effect = lambda: stop.set() or None
        with patch('desktop_app.IS_FROZEN', True), patch('desktop_app.EmbeddedWebServer', return_value=process), patch('desktop_app._url_available', return_value=False):
            with self.assertRaisesRegex(RuntimeError, '取消'):
                ensure_web_server('http://127.0.0.1:8765', stop_event=stop)
        process.terminate.assert_called_once()

    def test_pre_cancelled_ensure_never_starts_or_checks_a_server(self):
        from desktop_app import ensure_web_server
        stop = threading.Event()
        stop.set()
        with patch('desktop_app.EmbeddedWebServer') as constructor, patch('desktop_app._url_available') as health:
            with self.assertRaisesRegex(RuntimeError, '取消'):
                ensure_web_server('http://127.0.0.1:8765', stop_event=stop)
        constructor.assert_not_called()
        health.assert_not_called()

    def test_source_start_closes_parent_log_handles_and_returns_only_owned_process(self):
        from desktop_app import ensure_web_server
        process = MagicMock()
        process.poll.return_value = None
        with tempfile.TemporaryDirectory() as directory, patch('desktop_app.IS_FROZEN', False), patch('desktop_app.ROOT', Path(directory)), patch('desktop_app._url_available', side_effect=[False, True]), patch('desktop_app.subprocess.Popen', return_value=process) as spawn:
            self.assertIs(ensure_web_server('http://127.0.0.1:8765'), process)
            self.assertTrue(spawn.call_args.kwargs['stdout'].closed)
            self.assertTrue(spawn.call_args.kwargs['stderr'].closed)
        process.terminate.assert_not_called()
        with patch('desktop_app._url_available', return_value=True), patch('desktop_app.subprocess.Popen') as spawn:
            self.assertIsNone(ensure_web_server('http://127.0.0.1:8765'))
            spawn.assert_not_called()

    def test_main_cleans_owned_backend_if_renderer_preparation_fails(self):
        from desktop_app import main
        webview = SimpleNamespace()
        with patch('sys.argv', ['desktop_app.py']), patch.dict('sys.modules', {'webview': webview}), patch('desktop_app._prepare_runtime'), patch('desktop_app._run_internal_worker', return_value=False), patch('desktop_app._set_dpi_awareness'), patch('desktop_app.ensure_web_server', return_value=object()), patch('desktop_app.LocalWebServerMonitor') as monitor, patch('desktop_app._prepare_pet_renderer', side_effect=RuntimeError('synthetic renderer failure')):
            with patch('src.desktop_instance.DesktopInstance'), self.assertRaisesRegex(RuntimeError, 'synthetic'):
                main()
        monitor.return_value.start.assert_not_called()
        monitor.return_value.close.assert_called_once()


class EmbeddedServerShutdownTests(unittest.TestCase):
    def test_request_drain_has_a_timeout_and_owned_workers_stop_before_thread_join(self):
        from desktop_app import EmbeddedWebServer
        events = []
        capture = MagicMock()
        server = SimpleNamespace(should_exit=False, run=MagicMock())
        thread = MagicMock()
        config = MagicMock()
        uvicorn = SimpleNamespace(Config=config, Server=MagicMock(return_value=server))
        app_module = SimpleNamespace(app=object(), _LIVE_MEDIA_CAPTURE=capture)
        def stop():
            self.assertTrue(server.should_exit)
            events.append('workers-stopped')
        capture.stop.side_effect = stop
        thread.join.side_effect = lambda timeout: events.append('thread-joined')
        with patch.dict('sys.modules', {'uvicorn': uvicorn, 'web_app': app_module}), patch(
            'desktop_app.threading.Thread', return_value=thread
        ):
            embedded = EmbeddedWebServer('http://127.0.0.1:8765')
            embedded.terminate()
        self.assertEqual(config.call_args.kwargs['timeout_graceful_shutdown'], 2)
        self.assertEqual(events, ['workers-stopped', 'thread-joined'])
        thread.join.assert_called_once_with(timeout=5)
        capture.stop.assert_called_once_with()

    def test_server_join_still_occurs_when_worker_cleanup_reports_failure(self):
        from desktop_app import EmbeddedWebServer
        embedded = EmbeddedWebServer.__new__(EmbeddedWebServer)
        embedded._server = SimpleNamespace(should_exit=False)
        embedded._thread = MagicMock()
        capture = MagicMock()
        capture.stop.side_effect = RuntimeError('synthetic cleanup failure')
        with patch.dict('sys.modules', {'web_app': SimpleNamespace(_LIVE_MEDIA_CAPTURE=capture)}):
            with self.assertRaises(RuntimeError):
                embedded.terminate()
        self.assertTrue(embedded._server.should_exit)
        embedded._thread.join.assert_called_once_with(timeout=5)

    def test_server_without_media_capture_still_stops(self):
        from desktop_app import EmbeddedWebServer
        embedded = EmbeddedWebServer.__new__(EmbeddedWebServer)
        embedded._server = SimpleNamespace(should_exit=False)
        embedded._thread = MagicMock()
        with patch.dict('sys.modules', {'web_app': SimpleNamespace(_LIVE_MEDIA_CAPTURE=None)}):
            embedded.terminate()
        self.assertTrue(embedded._server.should_exit)
        embedded._thread.join.assert_called_once_with(timeout=5)


if __name__ == "__main__":
    unittest.main()
