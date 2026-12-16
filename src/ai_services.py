"""User-owned compatible AI services protected by the current OS account."""
from __future__ import annotations

import base64
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import sys
import threading
import time
from urllib.parse import urlsplit
import uuid

import httpx
from src.retention import safe_managed_path

_LOCK = threading.RLock()
_CACHE = {}
_ID = re.compile(r"[a-f0-9]{24}\Z")
_BALANCE_ERRORS = {
    "authentication_failed": "余额认证失败，请检查 API Key。",
    "permission_denied": "服务商拒绝余额查询，请检查密钥权限。",
    "insufficient_balance": "服务商提示余额不足。",
    "model_not_found": "服务商未找到余额接口，请检查查询地址。",
    "rate_limited": "余额查询过于频繁，请稍后更新。",
    "timeout": "服务商余额查询超时，请稍后更新。",
    "connection_failed": "未能连接服务商余额接口，请检查网络。",
    "key_unavailable": "本机无法读取已保存的密钥，请重新填写。",
    "invalid_balance": "服务商返回了无效余额，请检查余额字段。",
    "invalid_response": "服务商余额返回格式无法识别，请检查查询设置。",
    "query_failed": "余额查询失败，请稍后更新。",
}


class ServiceError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _url(value):
    if not isinstance(value, str) or len(value) > 2048:
        raise ServiceError("invalid_url")
    value = value.strip().rstrip("/")
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in ("https", "http") or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment
                or any(ord(c) < 33 for c in value) or "\\" in value):
            raise ValueError()
        if parsed.scheme == "http" and parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError()
        parsed.port
    except ValueError:
        raise ServiceError("invalid_url") from None
    return value


def _origin(value):
    parsed = urlsplit(value)
    return parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)


def _amount(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or abs(amount) > Decimal("1e12"):
            raise ValueError()
        return format(amount.quantize(Decimal("0.0001")), "f").rstrip("0").rstrip(".") or "0"
    except (InvalidOperation, ValueError):
        raise ServiceError("invalid_balance") from None


class DPAPI:
    def protect(self, value):
        try:
            import win32crypt
            return base64.b64encode(win32crypt.CryptProtectData(value.encode(), "Chat companion AI key", None, None, None, 1)).decode()
        except Exception:
            raise ServiceError("storage_error") from None

    def unprotect(self, value):
        try:
            import win32crypt
            return win32crypt.CryptUnprotectData(base64.b64decode(value, validate=True), None, None, None, 1)[1].decode()
        except Exception:
            raise ServiceError("key_unavailable") from None


class MacKeychain:
    """Use a random local wrapping key in the non-synchronizing user Keychain.

    Only the authenticated ciphertext goes in services.json. The wrapping
    key is shared by this app's profiles, so edits leave no stale API keys.
    """
    storage = "macos-keychain"
    service = "com.qizhengmao.tuantuan.public.ai"

    def _key(self, create=False):
        import secrets
        import Security as sec
        from Foundation import NSData
        query = {sec.kSecClass: sec.kSecClassGenericPassword,
                 sec.kSecAttrService: self.service, sec.kSecAttrAccount: "local-v1",
                 sec.kSecAttrSynchronizable: False}
        status, data = sec.SecItemCopyMatching({**query, sec.kSecReturnData: True}, None)
        if status == sec.errSecItemNotFound and create:
            raw = secrets.token_bytes(32)
            status, _ = sec.SecItemAdd({**query, sec.kSecAttrLabel: "团团 AI · 本机加密",
                sec.kSecValueData: NSData.dataWithBytes_length_(raw, len(raw))}, None)
            if status == sec.errSecDuplicateItem:
                return self._key(False)
            if status == sec.errSecSuccess:
                return raw
        if status != sec.errSecSuccess or not data or len(bytes(data)) != 32:
            raise ServiceError("key_unavailable")
        return bytes(data)

    def protect(self, value):
        try:
            from Crypto.Cipher import AES
            cipher = AES.new(self._key(True), AES.MODE_GCM)
            cipher.update(self.service.encode())
            encrypted, tag = cipher.encrypt_and_digest(value.encode())
            return "mac1." + base64.b64encode(cipher.nonce + tag + encrypted).decode()
        except Exception:
            raise ServiceError("storage_error") from None

    def unprotect(self, value):
        try:
            from Crypto.Cipher import AES
            if not value.startswith("mac1."):
                raise ValueError
            data = base64.b64decode(value[5:], validate=True)
            cipher = AES.new(self._key(), AES.MODE_GCM, nonce=data[:16])
            cipher.update(self.service.encode())
            return cipher.decrypt_and_verify(data[32:], data[16:32]).decode()
        except Exception:
            raise ServiceError("key_unavailable") from None


def _fetch_json(url, *, key, payload=None, transport=None):
    """Bounded response; never return an upstream error body or follow redirects."""
    started = time.monotonic()
    headers = {"Accept": "application/json", "Authorization": "Bearer " + (key or "local")}
    try:
        with httpx.Client(timeout=httpx.Timeout(12, connect=5), follow_redirects=False, transport=transport) as client:
            with client.stream("POST" if payload is not None else "GET", url, headers=headers, json=payload) as response:
                if response.status_code != 200:
                    code = {401: "authentication_failed", 403: "permission_denied", 402: "insufficient_balance", 404: "model_not_found", 429: "rate_limited"}.get(response.status_code, "invalid_response")
                    raise ServiceError(code)
                body = bytearray()
                for chunk in response.iter_bytes():
                    if time.monotonic() - started > 20:
                        raise ServiceError("timeout")
                    body.extend(chunk)
                    if len(body) > 131072:
                        raise ServiceError("invalid_response")
                data = json.loads(body)
                if not isinstance(data, dict):
                    raise ServiceError("invalid_response")
                return data
    except ServiceError:
        raise
    except httpx.TimeoutException:
        raise ServiceError("timeout") from None
    except (httpx.HTTPError, OSError):
        raise ServiceError("connection_failed") from None
    except (ValueError, UnicodeError):
        raise ServiceError("invalid_response") from None


class AiServiceStore:
    def __init__(self, root, *, protector=None, transport=None):
        self.root = Path(root).resolve()
        self.directory = self.root / "data" / "ai"
        self.path = self.directory / "services.json"
        self.protector = protector or (MacKeychain() if sys.platform == "darwin" else DPAPI())
        self.transport = transport

    def _safe(self, path):
        try:
            return safe_managed_path(self.directory, path, allow_root=True)
        except ValueError:
            raise ServiceError("storage_error") from None

    def _load(self):
        try:
            data = json.loads(self._safe(self.path).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"version": 1, "active_id": None, "services": []}
        except (OSError, ValueError):
            raise ServiceError("storage_error") from None
        if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("services"), list):
            raise ServiceError("storage_error")
        if len(data["services"]) > 20 or any(not isinstance(s, dict) or not _ID.fullmatch(str(s.get("id", ""))) for s in data["services"]):
            raise ServiceError("storage_error")
        return data

    def _write(self, data):
        try:
            self._safe(self.directory).mkdir(parents=True, exist_ok=True)
            temporary = self._safe(self.path.with_suffix(".tmp"))
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(self._safe(self.path))
        except OSError:
            raise ServiceError("storage_error") from None

    def public(self):
        with _LOCK:
            data = self._load()
            rows = [{k: s.get(k) for k in ("id", "name", "base_url", "model", "balance", "updated_at")} | {"has_key": bool(s.get("secret"))} for s in data["services"]]
            return {"ok": True, "active_id": data.get("active_id"), "services": rows,
                    "storage": getattr(self.protector, "storage", "dpapi-current-user")}

    def _prepare(self, value, data):
        if not isinstance(value, dict):
            raise ServiceError("invalid_request")
        identity = value.get("id")
        old = next((s for s in data["services"] if s["id"] == identity), None)
        if identity and old is None:
            raise ServiceError("not_found")
        base_url = _url(value.get("base_url", old.get("base_url", "") if old else ""))
        name = str(value.get("name") or (old.get("name") if old else None) or urlsplit(base_url).hostname).strip()
        model = value.get("model", old.get("model", "") if old else "")
        if not name or len(name) > 80 or any(ord(c) < 32 for c in name):
            raise ServiceError("invalid_name")
        if not isinstance(model, str) or not model.strip() or len(model) > 200 or any(ord(c) < 32 for c in model):
            raise ServiceError("invalid_model")
        key = value.get("api_key")
        if key is not None and (not isinstance(key, str) or len(key) > 4096 or any(ord(c) < 33 for c in key)):
            if key != "":
                raise ServiceError("invalid_key")
        if key:
            secret = self.protector.protect(key)
        elif old:
            if _origin(old["base_url"]) != _origin(base_url):
                raise ServiceError("key_required_on_origin_change")
            secret = old.get("secret", "")
        elif urlsplit(base_url).hostname in ("127.0.0.1", "localhost", "::1"):
            secret = ""
        else:
            raise ServiceError("key_required")
        balance = value.get("balance", old.get("balance", {}) if old else {})
        if not isinstance(balance, dict):
            raise ServiceError("invalid_balance")
        mode = balance.get("mode", "auto")
        if mode not in ("auto", "manual", "custom", "off"):
            raise ServiceError("invalid_balance")
        currency = str(balance.get("currency") or "CNY").strip()
        if len(currency) > 12 or any(ord(c) < 32 for c in currency):
            raise ServiceError("invalid_balance")
        cleaned = {"mode": mode, "currency": currency}
        if mode == "manual":
            cleaned["amount"] = _amount(balance.get("amount", ""))
        if mode == "custom":
            cleaned["url"] = _url(balance.get("url", ""))
            if _origin(cleaned["url"]) != _origin(base_url):
                raise ServiceError("balance_origin_mismatch")
            field = balance.get("path", "")
            if not isinstance(field, str) or not re.fullmatch(r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+){0,12}", field):
                raise ServiceError("invalid_balance_path")
            cleaned["path"] = field
        return {"id": identity or uuid.uuid4().hex[:24], "name": name, "base_url": base_url, "model": model.strip(),
                "secret": secret, "balance": cleaned, "updated_at": datetime.now(timezone.utc).isoformat()}

    def save(self, value):
        with _LOCK:
            data = self._load()
            entry = self._prepare(value, data)
            if not value.get("id") and len(data["services"]) >= 20:
                raise ServiceError("service_limit")
            data["services"] = [s for s in data["services"] if s["id"] != entry["id"]] + [entry]
            self._write(data)
            return self.public() | {"saved_id": entry["id"]}

    def activate(self, identity):
        with _LOCK:
            data = self._load()
            if identity is not None and not any(s["id"] == identity for s in data["services"]):
                raise ServiceError("not_found")
            data["active_id"] = identity
            self._write(data)
            return self.public()

    def delete(self, identity):
        with _LOCK:
            data = self._load()
            if not any(s["id"] == identity for s in data["services"]):
                raise ServiceError("not_found")
            data["services"] = [s for s in data["services"] if s["id"] != identity]
            if data.get("active_id") == identity:
                data["active_id"] = None
            self._write(data)
            return self.public()

    def overlay(self, base):
        with _LOCK:
            data = self._load()
            selected = next((s for s in data["services"] if s["id"] == data.get("active_id")), None)
        if not selected:
            return base
        result = deepcopy(base)
        key_error = False
        try:
            key = self.protector.unprotect(selected["secret"]) if selected.get("secret") else "local"
        except ServiceError:
            key, key_error = "", True
        provider = "saved_api_" + selected["id"]
        ai = result.setdefault("ai", {})
        ai["default_provider"] = provider
        ai.setdefault("providers", {})[provider] = {"base_url": selected["base_url"], "model": selected["model"],
            "api_key": key, "managed_service": True, "key_error": key_error, "timeout_seconds": 120}
        return result

    def test(self, value):
        with _LOCK:
            entry = self._prepare(value, self._load())
        key = self.protector.unprotect(entry["secret"]) if entry["secret"] else "local"
        result = _fetch_json(entry["base_url"] + "/chat/completions", key=key,
            payload={"model": entry["model"], "messages": [{"role": "user", "content": "Reply with only OK."}]}, transport=self.transport)
        if not isinstance(result.get("choices"), list) or not result["choices"]:
            raise ServiceError("invalid_response")
        return {"ok": True}

    def balance(self, force=False):
        with _LOCK:
            data = self._load()
            entry = next((s for s in data["services"] if s["id"] == data.get("active_id")), None)
        if not entry:
            return {"status": "unconfigured", "label": "配置 AI", "items": []}
        policy = entry.get("balance", {"mode": "auto"})
        common = {"service_id": entry["id"], "items": []}
        mode = policy.get("mode", "auto")
        if mode == "off":
            return common | {"status": "hidden", "label": ""}
        if mode == "manual":
            return common | {"status": "manual", "label": "手动余额", "updated_at": entry["updated_at"],
                "items": [{"amount": policy["amount"], "currency": policy["currency"]}]}
        url, field = None, None
        if mode == "auto" and _origin(entry["base_url"]) == ("https", "api.deepseek.com", 443):
            url = "https://api.deepseek.com/user/balance"
        elif mode == "custom":
            url, field = policy.get("url"), policy.get("path")
            if _origin(url) != _origin(entry["base_url"]):
                raise ServiceError("balance_origin_mismatch")
        if not url:
            return common | {"status": "unsupported", "label": "余额未提供接口"}
        cache_key = (str(self.root), hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest())
        with _LOCK:
            cached = _CACHE.get(cache_key)
            if not force and cached and time.monotonic() - cached[0] < 180:
                return deepcopy(cached[1])
        try:
            key = self.protector.unprotect(entry["secret"]) if entry.get("secret") else "local"
            raw = _fetch_json(url, key=key, transport=self.transport)
            if field:
                value = raw
                for part in field.split("."):
                    value = value[int(part)] if isinstance(value, list) and part.isdigit() else value[part]
                items = [{"amount": _amount(value), "currency": policy["currency"]}]
            else:
                items = [{"amount": _amount(row["total_balance"]), "currency": row["currency"]}
                    for row in raw.get("balance_infos", []) if row.get("currency") in ("CNY", "USD")]
                if not items:
                    raise ServiceError("invalid_response")
            result = common | {"status": "ready", "label": "余额", "items": items,
                "updated_at": datetime.now(timezone.utc).isoformat()}
        except ServiceError as error:
            code = error.code if error.code in _BALANCE_ERRORS else "query_failed"
            result = common | {"status": "error", "label": _BALANCE_ERRORS[code], "error_code": code}
        except (KeyError, IndexError, TypeError, ValueError, AttributeError):
            result = common | {"status": "error", "label": _BALANCE_ERRORS["invalid_response"], "error_code": "invalid_response"}
        with _LOCK:
            if result["status"] == "ready":
                if len(_CACHE) > 64:
                    _CACHE.clear()
                _CACHE[cache_key] = (time.monotonic(), deepcopy(result))
            else:
                # Never keep a failed refresh (or the stale success it replaced)
                # for three minutes after the connection has recovered.
                _CACHE.pop(cache_key, None)
        return result
