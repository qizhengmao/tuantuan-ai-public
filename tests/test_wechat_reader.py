from copy import deepcopy

from src.wechat_reader import ReadNotVisible, ReadTargetChanged, VerifiedReadMarker


REQUEST = {'conversation_id': 'wxid_alice', 'conversation': 'Alice', 'scope': 'source-scope-1'}
CONTEXT = {'available': True, 'scope': 'source-scope-1', 'account_id': 'wxid_self',
           'conversation_id': 'wxid_alice', 'label': 'Alice', 'unique_label': True,
           'unread_count': 3, 'unread_valid': True}


class Adapter:
    def __init__(self, state, *, after_inspect=None, unavailable=False, fail_after_activate=False, confirm=True):
        self.state = state
        self.after_inspect = after_inspect
        self.unavailable = unavailable
        self.fail_after_activate = fail_after_activate
        self.confirm = confirm
        self.activated = self.closed = self.draft_writes = self.sends = 0

    def inspect(self, target):
        if self.unavailable:
            raise ReadNotVisible('当前可见微信列表没有唯一目标会话')
        if self.after_inspect:
            self.after_inspect()
        return {'target': deepcopy(target), 'evidence': 'visual_unique_label'}

    def verify_target(self, witness, target):
        assert witness['target'] == target

    def activate(self, witness, target):
        self._source_guard()
        self.activated += 1
        if self.fail_after_activate:
            raise ReadTargetChanged('窗口变化')
        if self.confirm:
            self.state['unread_count'] = 0

    def close(self):
        self.closed += 1


def reader(state, **options):
    adapter = Adapter(state, **options)
    return VerifiedReadMarker(lambda request: deepcopy(state), lambda: adapter), adapter


def test_already_read_is_confirmed_from_source_without_native_actions():
    state = {**CONTEXT, 'unread_count': 0}
    service, adapter = reader(state)
    result = service.perform(REQUEST)
    assert result['status'] == 'confirmed' and result['confirmed']
    assert not result['native_action']
    assert adapter.activated == adapter.draft_writes == adapter.sends == adapter.closed == 0


def test_activation_is_confirmed_only_when_target_source_unread_becomes_zero():
    state = deepcopy(CONTEXT)
    service, adapter = reader(state)
    result = service.perform(REQUEST)
    assert result['status'] == 'confirmed' and result['confirmed']
    assert result['conversation_id'] == REQUEST['conversation_id']
    assert result['scope'] == REQUEST['scope']
    assert result['evidence'] == 'visual_unique_label'
    assert adapter.activated == adapter.closed == 1
    assert adapter.draft_writes == adapter.sends == 0


def test_successful_native_selection_alone_is_not_read_confirmation():
    service, adapter = reader(deepcopy(CONTEXT), confirm=False)
    result = service.perform(REQUEST)
    assert result['status'] == 'activated' and not result['confirmed']
    assert adapter.activated == 1


def test_read_elsewhere_during_observation_does_not_toggle_the_chat_again():
    state = deepcopy(CONTEXT)
    service, adapter = reader(state, after_inspect=lambda: state.update(unread_count=0))
    result = service.perform(REQUEST)
    assert result['status'] == 'confirmed'
    assert adapter.activated == 0


def test_imported_or_unavailable_source_never_touches_native_ui():
    for fields in ({'available': False}, {'unread_valid': False}, {'account_id': ''},
                   {'unread_count': None}, {'unread_count': -1}, {'unread_count': True}):
        service, adapter = reader({**CONTEXT, **fields})
        assert service.perform(REQUEST)['status'] == 'not_supported'
        assert adapter.activated == adapter.closed == 0


def test_duplicate_labels_and_missing_scope_are_rejected_without_selection():
    service, adapter = reader({**CONTEXT, 'unique_label': False})
    assert service.perform(REQUEST)['status'] == 'not_supported'
    service, adapter = reader(deepcopy(CONTEXT))
    assert service.perform({**REQUEST, 'scope': ''})['status'] == 'not_supported'
    assert adapter.activated == 0


def test_wrong_scope_and_wrong_stable_id_are_never_selected():
    for fields in ({'scope': 'other-source'}, {'conversation_id': 'wxid_other'}):
        service, adapter = reader({**CONTEXT, **fields})
        assert service.perform(REQUEST)['status'] == 'rejected'
        assert adapter.activated == 0


def test_account_or_label_change_after_observation_prevents_click():
    for field, changed in (('account_id', 'other-account'), ('label', 'Renamed')):
        state = deepcopy(CONTEXT)
        service, adapter = reader(state, after_inspect=lambda: state.update({field: changed}))
        result = service.perform(REQUEST)
        assert result['status'] == 'rejected'
        assert result['failure_stage'] == 'verify'
        assert '操作期间发生变化' in result['message']
        assert adapter.activated == 0


def test_unexpected_error_diagnostic_does_not_expose_private_exception_text():
    service, adapter = reader(deepcopy(CONTEXT))
    def broken_inspection(target):
        raise RuntimeError('synthetic private conversation and account details')
    adapter.inspect = broken_inspection
    result = service.perform(REQUEST)
    assert result['status'] == 'rejected'
    assert result['failure_stage'] == 'inspect'
    assert result['error_type'] == 'RuntimeError'
    assert 'synthetic private' not in result['message']
    assert not result['native_action']


def test_not_visible_does_not_fall_back_to_name_search_or_chat_typing():
    service, adapter = reader(deepcopy(CONTEXT), unavailable=True)
    result = service.perform(REQUEST)
    assert result['status'] == 'not_visible' and not result['confirmed']
    assert adapter.activated == adapter.draft_writes == adapter.sends == 0
    assert adapter.closed == 1


def test_post_click_failure_is_unknown_not_confirmed_or_automatically_retried():
    service, adapter = reader(deepcopy(CONTEXT), fail_after_activate=True)
    result = service.perform(REQUEST)
    assert result['status'] == 'unknown' and not result['confirmed']
    assert adapter.activated == 1


def test_badge_repaint_after_click_can_be_confirmed_from_same_native_source():
    state = deepcopy(CONTEXT)
    service, adapter = reader(state)
    def repaint(witness, target):
        adapter.activated += 1
        state['unread_count'] = 0
        raise ReadTargetChanged('badge repainted after successful native selection')
    adapter.activate = repaint
    result = service.perform(REQUEST)
    assert result['confirmed'] and result['evidence'] == 'session_unread_zero'
    assert adapter.activated == 1


def test_zero_from_different_account_after_visual_error_never_confirms_old_target():
    state = deepcopy(CONTEXT)
    service, adapter = reader(state)
    def account_changed(witness, target):
        state.update(account_id='new-account', unread_count=0)
        raise ReadTargetChanged('account changed')
    adapter.activate = account_changed
    result = service.perform(REQUEST)
    assert result['status'] == 'unknown' and not result['confirmed']


def test_observation_cannot_race_another_read_operation():
    state = deepcopy(CONTEXT)
    service, adapter = reader(state)
    service._lock.acquire()
    try:
        assert service.perform(REQUEST)['status'] == 'busy'
        assert adapter.activated == 0
    finally:
        service._lock.release()


def test_desktop_bridge_shares_native_lock_and_uses_only_read_context():
    import desktop_app
    state = deepcopy(CONTEXT)
    adapter = Adapter(state)
    bridge = desktop_app.StandaloneDesktopApi(read_context_loader=lambda request: deepcopy(state),
                                             read_adapter_factory=lambda: adapter)
    bridge._native_lock.acquire()
    try:
        assert bridge.mark_wechat_read(REQUEST)['status'] == 'busy'
        assert adapter.activated == 0
    finally:
        bridge._native_lock.release()
    assert bridge.mark_wechat_read(REQUEST)['status'] == 'confirmed'
    assert adapter.activated == 1
    assert adapter.draft_writes == adapter.sends == 0
