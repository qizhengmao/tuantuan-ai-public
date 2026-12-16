"""Qt surface and GUI dispatch tests: no QApplication or native windows."""
from __future__ import annotations

import argparse
import ast
from pathlib import Path
import queue
import sys
import threading
import types

import pytest

from src.pet_surface_qt import initialize_qt_surface, QtDispatchTimeout, QtSurfaceError


@pytest.fixture
def fake_qt(monkeypatch):
    pending = queue.Queue()
    gui_thread = threading.get_ident()

    class BoundSignal:
        def connect(self, slot, connection):
            assert connection == 'queued'
            self.slot = slot
        def emit(self, request):
            pending.put((self.slot, request))

    class Signal:
        def __init__(self, *args): pass
        def __set_name__(self, owner, name): self.name = name
        def __get__(self, instance, owner):
            if instance is None: return self
            return instance.__dict__.setdefault('_signal_' + self.name, BoundSignal())

    class QObject:
        def __init__(self, parent=None):
            self._parent = parent
            self._thread = parent.thread() if parent else threading.get_ident()
        def thread(self): return self._thread

    app = QObject()
    core = types.SimpleNamespace(QObject=QObject, Signal=Signal, Slot=lambda *args: lambda fn: fn,
        QCoreApplication=types.SimpleNamespace(instance=lambda: app),
        QThread=types.SimpleNamespace(currentThread=threading.get_ident),
        Qt=types.SimpleNamespace(WindowType=types.SimpleNamespace(FramelessWindowHint=1),
            WidgetAttribute=types.SimpleNamespace(WA_TranslucentBackground='translucent'),
            ConnectionType=types.SimpleNamespace(QueuedConnection='queued')))

    class Color:
        def __init__(self, *rgba): self.rgba = rgba
        def alpha(self): return self.rgba[3]

    class Page:
        def __init__(self): self.color = Color(255,255,255,255); self.reject = False
        def setBackgroundColor(self, color):
            assert threading.get_ident() == gui_thread
            if not self.reject: self.color = color
        def backgroundColor(self): return self.color

    class Native(QObject):
        def __init__(self):
            super().__init__()
            self.attributes = {}
            self.reject = False
            self.flags = 1
            self.page = Page()
            self.webview = types.SimpleNamespace(page=lambda: self.page)
        def __setattr__(self, name, value):
            assert name not in {'BackColor','TransparencyKey','AllowTransparency'}
            object.__setattr__(self, name, value)
        def windowFlags(self): return self.flags
        def setAttribute(self, attribute, value):
            assert threading.get_ident() == gui_thread
            if not self.reject: self.attributes[attribute] = value
        def testAttribute(self, attribute): return self.attributes.get(attribute, False)

    module = types.ModuleType('qtpy')
    module.QtCore, module.QtGui = core, types.SimpleNamespace(QColor=Color)
    monkeypatch.setitem(sys.modules, 'qtpy', module)
    return types.SimpleNamespace(core=core, pending=pending, Native=Native, gui_thread=gui_thread)


def make_surface(fake_qt, timeout=10):
    native = fake_qt.Native()
    window = types.SimpleNamespace(native=native)
    return native, initialize_qt_surface(window, timeout_seconds=timeout)


def run_worker(function):
    outcome = {}
    def run():
        try: outcome['value'] = function()
        except BaseException as error: outcome['error'] = error
    worker = threading.Thread(target=run)
    worker.start()
    return worker, outcome


def test_alpha_is_set_on_actual_page_and_owned_dispatcher(fake_qt):
    native, dispatcher = make_surface(fake_qt)
    assert native.testAttribute('translucent')
    assert native.page.backgroundColor().rgba == (0,0,0,0)
    assert isinstance(dispatcher, fake_qt.core.QObject)
    assert dispatcher._parent is native and dispatcher.is_gui_thread()


def test_gui_call_runs_inline_without_a_signal_or_wait(fake_qt):
    _, dispatcher = make_surface(fake_qt)
    assert dispatcher.call(lambda: (threading.get_ident(), 19)) == (fake_qt.gui_thread, 19)
    assert fake_qt.pending.empty()


def test_worker_call_waits_until_queued_gui_operation_finishes(fake_qt):
    _, dispatcher = make_surface(fake_qt)
    operations = []
    worker, outcome = run_worker(lambda: dispatcher.call(
        lambda: operations.append(threading.get_ident()) or {'geometry':'updated'}))
    slot, request = fake_qt.pending.get(timeout=1)
    assert worker.is_alive() and operations == [] and outcome == {}
    slot(request)
    worker.join(timeout=1)
    assert not worker.is_alive()
    assert outcome == {'value': {'geometry':'updated'}}
    assert operations == [fake_qt.gui_thread]


def test_queued_exception_returns_to_worker_and_does_not_escape_slot(fake_qt):
    _, dispatcher = make_surface(fake_qt)
    error = ValueError('synthetic invalid geometry')
    def fail(): raise error
    worker, outcome = run_worker(lambda: dispatcher.call(fail))
    slot, request = fake_qt.pending.get(timeout=1)
    slot(request)
    worker.join(timeout=1)
    assert outcome.get('error') is error


def test_timeout_cancels_unstarted_operation_instead_of_moving_later(fake_qt):
    _, dispatcher = make_surface(fake_qt, timeout=.02)
    operations = []
    worker, outcome = run_worker(lambda: dispatcher.call(lambda: operations.append('move')))
    slot, request = fake_qt.pending.get(timeout=1)
    worker.join(timeout=1)
    assert isinstance(outcome.get('error'), QtDispatchTimeout)
    slot(request)
    assert operations == [] and request.function is None


def test_worker_does_not_report_gui_thread(fake_qt):
    _, dispatcher = make_surface(fake_qt)
    worker, outcome = run_worker(dispatcher.is_gui_thread)
    worker.join(timeout=1)
    assert outcome == {'value':False}


def test_initialization_on_worker_is_rejected_before_any_surface_write(fake_qt):
    native = fake_qt.Native()
    worker, outcome = run_worker(lambda: initialize_qt_surface(types.SimpleNamespace(native=native)))
    worker.join(timeout=1)
    assert isinstance(outcome.get('error'), QtSurfaceError)
    assert native.attributes == {} and native.page.backgroundColor().alpha() == 255


@pytest.mark.parametrize('invalid', ['no_window','no_app','non_gui_native','not_frameless','attribute_rejected','page_rejected'])
def test_invalid_surface_never_returns_a_successful_dispatcher(fake_qt, invalid):
    native = fake_qt.Native()
    window = types.SimpleNamespace(native=native)
    if invalid == 'no_window': window.native = None
    elif invalid == 'no_app': fake_qt.core.QCoreApplication.instance = lambda: None
    elif invalid == 'non_gui_native': native._thread = -1
    elif invalid == 'not_frameless': native.flags = 0
    elif invalid == 'attribute_rejected': native.reject = True
    elif invalid == 'page_rejected': native.page.reject = True
    with pytest.raises(QtSurfaceError): initialize_qt_surface(window)


@pytest.mark.parametrize('timeout', [0,-1,float('nan'),float('inf')])
def test_invalid_timeout_is_rejected(fake_qt, timeout):
    with pytest.raises(ValueError): make_surface(fake_qt, timeout)


def test_noncallable_dispatch_is_rejected(fake_qt):
    _, dispatcher = make_surface(fake_qt)
    with pytest.raises(TypeError): dispatcher.call(None)
    assert fake_qt.pending.empty()


def test_desktop_main_initializes_surface_before_show_and_forces_qt_only_for_pet(tmp_path, monkeypatch):
    """Execute the launch functions with fakes, never import desktop_app/WinForms."""
    import src.pet_desktop as pet_module
    import src.desktop_instance as instance_module

    source = Path(__file__).resolve().parents[1] / 'desktop_app.py'
    tree = ast.parse(source.read_text(encoding='utf-8'))
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                 and node.name in {'main', '_run_window'}]
    isolated = ast.fix_missing_locations(ast.Module(body=functions, type_ignores=[]))
    trace = []
    roles = []
    class Instance:
        def __init__(self, root, url, role):
            assert root == tmp_path
            roles.append(role)
        def claim(self): return True
        def listen(self, callback): assert callable(callback)
        def close(self): trace.append('released')
    monkeypatch.setattr(instance_module, 'DesktopInstance', Instance)

    class Event:
        def __init__(self): self.callbacks = []
        def __iadd__(self, callback): self.callbacks.append(callback); return self
        def emit(self):
            for callback in self.callbacks: callback()

    window = types.SimpleNamespace(events=types.SimpleNamespace(
        before_show=Event(), loaded=Event(), closed=Event()), native=None)

    class API:
        def __init__(self, *args, **kwargs): pass
        def get_pet_settings(self): return {'settings': {'always_on_top': True}}
        def attach(self, value): self.window = value; trace.append('attach')
        def _initialize_surface(self):
            assert self.window.native is not None
            trace.append('surface')
        def _initialize_tray(self): trace.append('tray')
        def place_initial(self): trace.append('place')
        def _mark_tray_ready(self): trace.append('tray_ready')
        def _start_reminders(self, url): trace.append('reminders')
        def _stop_reminders(self): trace.append('stop')
        def _show_existing(self): trace.append('revived')

    monkeypatch.setattr(pet_module, 'PetDesktopApi', API)
    module = types.ModuleType('webview')
    options = []
    def create_window(*args, **kwargs):
        options.append(kwargs)
        return window
    def start(**kwargs):
        options.append(kwargs)
        window.native = object()
        window.events.before_show.emit()
        trace.append('show')
        window.events.loaded.emit()
        window.events.closed.emit()
    module.create_window, module.start = create_window, start
    monkeypatch.setitem(sys.modules, 'webview', module)
    monkeypatch.setattr(sys, 'argv', ['desktop_app.py'])
    from urllib.parse import urlparse
    def monitor(*args):
        return types.SimpleNamespace(start=lambda: None, close=lambda: None)
    monitor._is_local_url = lambda url: url == 'http://127.0.0.1:8766'
    env = {'_prepare_runtime': lambda: None, '_run_internal_worker': lambda: False,
        '_set_dpi_awareness': lambda: None, '_prepare_pet_renderer': lambda: None, 'ensure_web_server': lambda _: None,
        'LocalWebServerMonitor': monitor, 'urlparse': urlparse,
        'argparse': argparse, 'DEFAULT_URL': 'http://127.0.0.1:8766',
        'RUNTIME_ROOT': tmp_path, 'ROOT': tmp_path, 'time': types.SimpleNamespace(time=lambda: 1),
        '_write_clipboard_text': lambda _: None, 'HOST_TITLE': 'test',
        'StandaloneDesktopApi': API, '_workbench_opener': lambda _: lambda: True}
    exec(compile(isolated, str(source), 'exec'), env)
    env['main']()
    assert trace == ['attach', 'surface', 'tray', 'show', 'place', 'tray_ready',
                     'reminders', 'stop', 'released']
    assert options[0]['transparent'] and options[0]['frameless']
    assert 'x' not in options[0] and 'y' not in options[0]
    assert options[1]['gui'] == 'qt'
    trace.clear(); options.clear()
    window.events = types.SimpleNamespace(before_show=Event(), loaded=Event(), closed=Event())
    monkeypatch.setattr(sys, 'argv', ['desktop_app.py', '--workbench'])
    env['main']()
    assert trace == ['show', 'released']
    assert roles == ['pet', 'workbench']
    assert 'gui' not in options[1]
