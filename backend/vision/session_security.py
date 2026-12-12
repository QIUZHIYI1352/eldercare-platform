"""Shared safety limits and session-scoped image capabilities."""
import os
import secrets
import threading

MAX_ACTIVE_SESSIONS = max(1, int(os.environ.get("MAX_ACTIVE_VISION_SESSIONS", "8")))
MAX_ACTIVE_SESSIONS_PER_USER = max(1, int(os.environ.get("MAX_ACTIVE_SESSIONS_PER_USER", "2")))
COMPLETED_SESSION_RETENTION_SECONDS = 300


class SessionLimitError(RuntimeError):
    """Raised when a user or the server has reached the active session cap."""


class FrameTokenStore:
    """Unforgeable capability tokens scoped to one session and one viewer."""

    def __init__(self):
        self._lock = threading.Lock()
        self._tokens = {}       # (session_id, user_id) -> token
        self._owners = {}       # token -> (session_id, user_id)

    def issue(self, session_id, user_id):
        key = (session_id, user_id)
        with self._lock:
            token = self._tokens.get(key)
            if token:
                return token
            token = secrets.token_urlsafe(32)
            self._tokens[key] = token
            self._owners[token] = key
            return token

    def valid(self, token, session_id):
        if not token:
            return False
        with self._lock:
            owner = self._owners.get(token)
            return bool(owner and owner[0] == session_id)

    def revoke_session(self, session_id):
        with self._lock:
            for key in [k for k in self._tokens if k[0] == session_id]:
                token = self._tokens.pop(key, None)
                if token:
                    self._owners.pop(token, None)


frame_tokens = FrameTokenStore()


def resolve_device_source(device_id, devices_repo):
    """Resolve only a registered device; raw URLs and filesystem paths are rejected."""
    device_id = (device_id or "0").strip()
    if device_id in ("", "0"):
        return "0"
    row = devices_repo.get(device_id)
    if not row:
        raise ValueError("视频设备不存在，请先由教师或管理员登记")
    source = str(row.get("url") or "").strip()
    if not source:
        raise ValueError("该设备没有配置视频源")
    # The trusted configuration is still restricted to supported network schemes
    # or a numeric local camera index. User requests never supply an arbitrary URL.
    if source.isdigit() or source.lower().startswith(("rtsp://", "rtsps://", "http://", "https://")):
        return source
    raise ValueError("设备视频源只支持摄像头编号、RTSP 或 HTTP(S) 地址")


def resolve_request_source(device_id, legacy_source, devices_repo):
    """Compatibility accepts only the historical local camera default."""
    if legacy_source not in (None, "", "0"):
        raise ValueError("请先在监控设备管理中登记视频源，再选择对应设备")
    return resolve_device_source(device_id, devices_repo)
