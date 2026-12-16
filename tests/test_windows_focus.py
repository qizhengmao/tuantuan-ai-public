from types import SimpleNamespace

import pytest

from src import windows_focus
from src.windows_focus import WindowActivationError, activate_window


class FocusAPI:
    def __init__(self):
        self.fg = 100
        self.roots = {100: 100, 101: 100, 200: 200, 201: 200, 300: 300}
        self.threads = {100: (11, 1), 101: (11, 1), 200: (20, 2), 201: (20, 2), 300: (30, 3)}
        self.owned = {1, 4}
        self.attempts = []
        self.on_activate = None
        self.on_owns = None

    def foreground(self):
        return self.fg

    def root(self, hwnd):
        return self.roots.get(hwnd, 0)

    def thread_process(self, hwnd):
        return self.threads[hwnd]

    def owns_process(self, pid):
        if self.on_owns:
            self.on_owns()
        return pid in self.owned

    def activate(self, hwnd):
        self.attempts.append(hwnd)
        if self.on_activate:
            return self.on_activate()
        return False


@pytest.fixture
def api(monkeypatch):
    value = FocusAPI()
    monkeypatch.setattr(windows_focus, '_WindowsAPI', lambda: value)
    return value


@pytest.fixture
def clock(monkeypatch):
    state = SimpleNamespace(now=0.0, sleeps=[], after_sleep=None)
    def sleep(seconds):
        state.sleeps.append(seconds)
        state.now += seconds
        if state.after_sleep:
            state.after_sleep()
    monkeypatch.setattr(windows_focus.time, 'monotonic', lambda: state.now)
    monkeypatch.setattr(windows_focus.time, 'sleep', sleep)
    return state


def test_already_foreground_root_does_not_call_activation(api, clock):
    api.fg = 201
    activate_window(201)
    assert api.attempts == [] and clock.sleeps == []


def test_normal_activation_needs_no_wait(api, clock):
    api.on_activate = lambda: setattr(api, 'fg', 200)
    activate_window(200)
    assert api.attempts == [200] and clock.sleeps == []


def test_api_exception_after_real_activation_is_still_success(api, clock):
    def activate():
        api.fg = 201
        raise RuntimeError('synthetic error zero')
    api.on_activate = activate
    activate_window(200)
    assert api.attempts == [200] and clock.sleeps == []


@pytest.mark.parametrize('owner', [1, 4])
def test_delayed_activation_from_app_or_webview_succeeds_without_retry(api, clock, owner):
    api.threads[100] = (11, owner)
    def delayed():
        if clock.now >= 0.03:
            api.fg = 200
    clock.after_sleep = delayed
    activate_window(200)
    assert api.attempts == [200]
    assert 0.03 <= clock.now < 0.5


def test_false_api_return_and_no_focus_change_fail_after_half_second(api, clock):
    with pytest.raises(WindowActivationError, match='尚未成为前台'):
        activate_window(200)
    assert api.attempts == [200]
    assert clock.now == pytest.approx(0.5)


def test_null_foreground_during_activation_waits_until_target_without_retry(api, clock):
    api.on_activate = lambda: setattr(api, 'fg', 0)
    def delayed():
        if clock.now >= 0.03:
            api.fg = 200
    clock.after_sleep = delayed
    activate_window(200)
    assert api.attempts == [200]
    assert 0.03 <= clock.now < 0.5


def test_continuously_null_foreground_times_out_without_success(api, clock):
    api.on_activate = lambda: setattr(api, 'fg', 0)
    with pytest.raises(WindowActivationError, match='尚未成为前台'):
        activate_window(200)
    assert api.attempts == [200] and clock.now == pytest.approx(0.5)


def test_null_transition_followed_by_third_party_stops_immediately(api, clock):
    api.on_activate = lambda: setattr(api, 'fg', 0)
    clock.after_sleep = lambda: setattr(api, 'fg', 300)
    with pytest.raises(WindowActivationError, match='已经变化'):
        activate_window(200)
    assert api.attempts == [200] and clock.now == pytest.approx(0.01)


def test_null_foreground_before_activation_is_still_a_strict_identity_change(api, clock):
    calls = 0
    def foreground():
        nonlocal calls
        calls += 1
        if calls == 2:
            api.fg = 0
        return api.fg
    api.foreground = foreground
    with pytest.raises(WindowActivationError, match='已经变化'):
        activate_window(200)
    assert api.attempts == [] and clock.sleeps == []


def test_true_api_return_is_not_proof_of_actual_foreground(api, clock):
    api.on_activate = lambda: True
    with pytest.raises(WindowActivationError, match='尚未成为前台'):
        activate_window(200)
    assert api.attempts == [200] and clock.now == pytest.approx(0.5)


@pytest.mark.parametrize('foreground', [0, 300])
def test_unknown_or_third_party_foreground_never_enters_wait_or_retry(api, clock, foreground):
    api.fg = foreground
    with pytest.raises(WindowActivationError, match='手动打开微信'):
        activate_window(200)
    assert api.attempts == [200] and clock.sleeps == []


def test_user_switch_before_request_prevents_activation(api, clock):
    calls = 0
    def foreground():
        nonlocal calls
        calls += 1
        if calls == 2:
            api.fg = 300
        return api.fg
    api.foreground = foreground
    with pytest.raises(WindowActivationError, match='已经变化'):
        activate_window(200)
    assert api.attempts == [] and clock.sleeps == []


@pytest.mark.parametrize('change', ['hwnd', 'thread', 'process'])
def test_user_focus_change_during_wait_stops_immediately_without_second_request(api, clock, change):
    def changed():
        if change == 'hwnd':
            api.fg = 300
        else:
            api.threads[100] = (12, 1) if change == 'thread' else (11, 4)
    clock.after_sleep = changed
    with pytest.raises(WindowActivationError, match='已经变化'):
        activate_window(200)
    assert api.attempts == [200] and clock.now == pytest.approx(0.01)


def test_target_replacement_during_wait_is_rejected(api, clock):
    clock.after_sleep = lambda: api.threads.update({200: (21, 5)})
    with pytest.raises(WindowActivationError, match='微信窗口已经变化'):
        activate_window(200)
    assert api.attempts == [200] and clock.now == pytest.approx(0.01)


def test_foreground_change_during_process_ownership_check_is_rejected(api, clock):
    api.on_owns = lambda: setattr(api, 'fg', 300)
    with pytest.raises(WindowActivationError, match='已经变化'):
        activate_window(200)
    assert api.attempts == [200] and clock.sleeps == []


def test_recursive_child_process_ownership_lookup_without_gui(monkeypatch):
    import psutil
    observed = []
    def children(*, recursive):
        observed.append(recursive)
        return [SimpleNamespace(pid=4), SimpleNamespace(pid=5)]
    monkeypatch.setattr(psutil, 'Process', lambda pid: SimpleNamespace(children=children))
    native = windows_focus._WindowsAPI.__new__(windows_focus._WindowsAPI)
    native.pid = 1
    assert native.owns_process(1) and native.owns_process(5)
    assert not native.owns_process(9)
    assert observed == [True, True]


def test_closed_target_never_calls_activation(api, clock):
    with pytest.raises(WindowActivationError, match='窗口已关闭'):
        activate_window(999)
    assert api.attempts == [] and clock.sleeps == []


def test_api_initialization_failure_has_only_fixed_public_error(monkeypatch):
    def unavailable():
        raise ImportError('synthetic environment detail')
    monkeypatch.setattr(windows_focus, '_WindowsAPI', unavailable)
    with pytest.raises(WindowActivationError, match='无法安全切换') as raised:
        activate_window(200)
    assert 'synthetic' not in str(raised.value)
