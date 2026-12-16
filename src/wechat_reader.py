"""Explicit, identity-scoped native read acknowledgements, never message sends."""
from __future__ import annotations

from copy import deepcopy
import threading
from typing import Callable


class ReadNotSupported(RuntimeError):
    pass


class ReadNotVisible(ReadNotSupported):
    pass


class ReadTargetChanged(RuntimeError):
    pass


class VerifiedReadMarker:
    """Bind visual selection to a fresh complete-contact identity mapping.

    The adapter may find and activate a verified row in the native list. Only the source session's
    authoritative unread_count == 0 can produce a confirmed result.
    """
    def __init__(self, context_loader: Callable[[dict], dict], adapter_factory: Callable[[], object]) -> None:
        self._context_loader, self._adapter_factory = context_loader, adapter_factory
        self._lock = threading.Lock()

    @staticmethod
    def _validate_request(request: object) -> dict:
        if not isinstance(request, dict):
            raise ReadNotSupported('缺少可核验的会话请求')
        for key in ('conversation_id', 'conversation', 'scope'):
            if not isinstance(request.get(key), str) or not request[key].strip() or len(request[key]) > 500:
                raise ReadNotSupported('会话身份或来源已变化，请刷新后重试')
        return deepcopy(request)

    def _target(self, request: dict) -> dict:
        target = self._context_loader(request)
        if not isinstance(target, dict) or not target.get('available'):
            raise ReadNotSupported('当前会话来源或身份无法核验，未切换微信聊天')
        if target.get('scope') != request['scope'] or target.get('conversation_id') != request['conversation_id']:
            raise ReadTargetChanged('微信账号、来源或所选会话已经变化')
        if not isinstance(target.get('account_id'), str) or not target['account_id']:
            raise ReadNotSupported('当前微信账号无法核验')
        if not target.get('unique_label') or not isinstance(target.get('label'), str) or not target['label'].strip():
            raise ReadNotSupported('当前会话名称存在歧义，不能安全同步已读')
        unread = target.get('unread_count')
        if target.get('unread_valid') is not True or isinstance(unread, bool) or not isinstance(unread, int) or unread < 0:
            raise ReadNotSupported('微信未读状态暂不可核验')
        return target

    @staticmethod
    def _identity(target: dict) -> tuple:
        return tuple(target.get(key) for key in ('scope', 'account_id', 'conversation_id', 'label', 'unique_label'))

    def perform(self, request: object) -> dict:
        if not self._lock.acquire(blocking=False):
            return {'ok': False, 'status': 'busy', 'confirmed': False, 'message': '另一个微信已读操作正在执行'}
        adapter = None
        activated = False
        target = None
        stage = 'resolve'
        try:
            request = self._validate_request(request)
            target = self._target(request)
            common = {'conversation_id': target['conversation_id'], 'scope': target['scope'],
                      'evidence': 'visual_unique_label', 'confirmed': False}
            if target['unread_count'] == 0:
                return {**common, 'ok': True, 'status': 'confirmed', 'confirmed': True,
                        'native_action': False, 'evidence': 'session_unread_zero',
                        'message': '微信来源已确认该会话没有未读消息'}
            adapter = self._adapter_factory()
            def guard():
                current = self._target(request)
                if self._identity(current) != self._identity(target):
                    raise ReadTargetChanged('微信账号、来源或会话名称在操作期间发生变化')
                return current
            adapter._source_guard = guard
            stage = 'inspect'
            witness = adapter.inspect(target)
            stage = 'verify'
            adapter.verify_target(witness, target)
            if guard()['unread_count'] == 0:
                return {**common, 'ok': True, 'status': 'confirmed', 'confirmed': True,
                        'native_action': False, 'evidence': 'session_unread_zero',
                        'message': '微信来源已确认该会话未读归零，无需再次切换'}
            activated = True
            stage = 'activate'
            adapter.activate(witness, target)
            stage = 'confirm'
            current = guard()
            if current['unread_count'] == 0:
                return {**common, 'ok': True, 'status': 'confirmed', 'confirmed': True,
                        'native_action': True, 'message': '已从微信来源确认该会话未读归零'}
            return {**common, 'ok': True, 'status': 'activated', 'native_action': True,
                    'message': '已打开经过核验的微信会话，等待微信未读状态同步'}
        except ReadNotVisible as error:
            return {'ok': False, 'status': 'not_visible', 'confirmed': False,
                    'message': str(error), 'native_action': activated, 'failure_stage': stage}
        except ReadNotSupported as error:
            return {'ok': False, 'status': 'not_supported', 'confirmed': False,
                    'message': str(error), 'native_action': activated, 'failure_stage': stage}
        except Exception as error:
            if activated and target is not None:
                try:
                    current = self._target(request)
                    if self._identity(current) == self._identity(target) and current['unread_count'] == 0:
                        return {'ok': True, 'status': 'confirmed', 'confirmed': True,
                                'conversation_id': target['conversation_id'], 'scope': target['scope'],
                                'native_action': True, 'evidence': 'session_unread_zero',
                                'message': '微信来源已确认该会话未读归零，无需重试'}
                except Exception:
                    pass  # A changed/unreadable source cannot confirm the action.
            return {'ok': False, 'status': 'unknown' if activated else 'rejected', 'confirmed': False,
                    'message': ('微信会话切换结果待核验，未读数仍以微信来源为准' if activated else
                                str(error) if isinstance(error, ReadTargetChanged) else
                                '当前窗口或会话来源已变化，未同步已读'),
                    'error_type': type(error).__name__, 'native_action': activated, 'failure_stage': stage}
        finally:
            if adapter is not None:
                try:
                    adapter.close()
                except Exception:
                    pass
            self._lock.release()
