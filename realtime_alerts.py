"""Near real-time movement alerts for the owner's Android app.

Pluxee offers no webhook, so this polls it and wakes the phone through Firebase
Cloud Messaging. Pushes never contain financial data: the app fetches the movement
from Pluxee itself. The registered session lives only in this process's memory.
"""
import hmac
import json
import logging
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import quote, unquote

import requests
from flask import Blueprint, jsonify, request

import pluxee_api
from cloud_store import setting
from pluxee_crypto import decrypt, encrypt

log = logging.getLogger('pluxee-alerts')
blueprint = Blueprint('realtime_alerts', __name__)

FCM_SCOPE = 'https://www.googleapis.com/auth/firebase.messaging'
# Phones subscribe to this so a restarted server can ask them to register again.
RESTART_TOPIC = 'server-restarted'
MAX_CHECKS = 20  # Upstream verifications per 15 minutes.


class DeviceGone(Exception):
    """The app was uninstalled or its push token was replaced."""


@dataclass(repr=False)
class Registration:
    session_id: str = field(repr=False)
    benefit_id: int = field(repr=False)
    push_token: str = field(repr=False)
    seen: Counter = field(default_factory=Counter, repr=False)


_lock = threading.RLock()
_registration = None
_thread = None
_checks = []
_credentials = None


def _service_account():
    try:
        info = json.loads(setting('FIREBASE_SERVICE_ACCOUNT_JSON') or 'null')
    except ValueError:
        log.error('FIREBASE_SERVICE_ACCOUNT_JSON is not valid JSON')
        return None
    return info if isinstance(info, dict) and info.get('project_id') else None


def _owner_benefit():
    value = setting('PLUXEE_BENEFIT_ID')
    try:
        return int(decrypt(unquote(value))) if value else None
    except ValueError:
        log.error('PLUXEE_BENEFIT_ID cannot be read')
        return None


def send_push(target, kind):
    """target is {'token': ...} or {'topic': ...}. Raises on failure."""
    global _credentials
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account
    info = _service_account()
    if not info:
        raise RuntimeError('Firebase is not configured')
    if _credentials is None:
        _credentials = service_account.Credentials.from_service_account_info(info, scopes=[FCM_SCOPE])
    if not _credentials.valid:
        _credentials.refresh(Request())
    message = {**target, 'data': {'kind': kind}, 'android': {'priority': 'HIGH', 'collapse_key': kind}}
    response = requests.post(f"https://fcm.googleapis.com/v1/projects/{info['project_id']}/messages:send",
                             headers={'Authorization': 'Bearer ' + _credentials.token},
                             json={'message': message}, timeout=15)
    if response.status_code == 404:
        raise DeviceGone()
    if not response.ok:
        raise RuntimeError(f'FCM HTTP {response.status_code}')


def _movements(session_id, benefit_id):
    rows = pluxee_api.get_movements(encrypt(session_id), quote(encrypt(str(benefit_id)), safe=''), num=100)
    # Settlement metadata may change later; identical genuine purchases are counted.
    return Counter((tx['date'], tx['description'].strip().lower(), round(tx['amount'], 2))
                   for tx in rows if not tx['is_rejected'])


def _drop(registration):
    global _registration
    with _lock:
        if _registration is registration:
            _registration = None


def check_once():
    """Poll once and push when a movement was not there before."""
    with _lock:
        current = _registration
    if current is None:
        return
    try:
        fresh = _movements(current.session_id, current.benefit_id)
    except pluxee_api.PluxeeAuthError:
        log.info('Pluxee session expired; asking the phone to sign in again')
        try:
            send_push({'token': current.push_token}, 'expired')
        except DeviceGone:
            pass
        _drop(current)  # A failed push raises above, so it is retried next time.
        return
    except pluxee_api.PluxeeApiError:
        return
    if not fresh and current.seen:
        return  # Pluxee returns empty data during outages.
    if fresh - current.seen:
        try:
            send_push({'token': current.push_token}, 'movement')
        except DeviceGone:
            _drop(current)
            return
        log.info('Movement alert sent')
    current.seen = fresh | current.seen


def _loop():
    while True:
        try:
            check_once()
        except Exception as error:
            # Only the type: messages could contain request details.
            log.warning('Alert check failed: %s', type(error).__name__)
        try:
            interval = int(setting('POLL_INTERVAL_SECONDS', '60'))
        except ValueError:
            interval = 60
        time.sleep(max(30, interval))


def _start():
    global _thread
    with _lock:
        if _thread is None:
            _thread = threading.Thread(target=_loop, daemon=True, name='pluxee-alerts')
            _thread.start()


def announce_restart():
    """Sessions are memory-only: ask the owner's phone to register again."""
    if not _service_account():
        return

    def announce():
        try:
            send_push({'topic': RESTART_TOPIC}, 'register')
        except Exception as error:
            log.warning('Restart announcement failed: %s', type(error).__name__)
    threading.Thread(target=announce, daemon=True).start()


def _allow_check():
    now = time.monotonic()
    with _lock:
        _checks[:] = [at for at in _checks if now - at < 900]
        if len(_checks) >= MAX_CHECKS:
            return False
        _checks.append(now)
        return True


def _text(data, key, limit):
    value = data.get(key)
    return value if isinstance(value, str) and 0 < len(value) <= limit else None


@blueprint.post('/api/alerts/register')
def register():
    global _registration
    if not request.is_secure and request.remote_addr not in ('127.0.0.1', '::1'):
        return jsonify(error='HTTPS obrigatório.'), 403
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    session_id, push_token = _text(data, 'session', 2048), _text(data, 'token', 4096)
    benefit_id, owner = data.get('benefit'), _owner_benefit()
    if not session_id or not push_token or type(benefit_id) is not int or owner is None or benefit_id != owner:
        return jsonify(error='Alertas indisponíveis para esta conta.'), 403
    if not _service_account():
        return jsonify(error='Alertas não configurados no servidor.'), 503
    with _lock:
        current = _registration
    if current and hmac.compare_digest(current.session_id.encode(), session_id.encode()) \
            and hmac.compare_digest(current.push_token.encode(), push_token.encode()):
        return jsonify(success=True)
    if not _allow_check():
        return jsonify(error='Demasiados pedidos.'), 429
    try:
        # Knowing a benefit id is not enough: the session must be able to read it.
        seen = _movements(session_id, benefit_id)
    except pluxee_api.PluxeeAuthError:
        return jsonify(error='A sessão Pluxee expirou.'), 401
    except pluxee_api.PluxeeApiError:
        return jsonify(error='A Pluxee está temporariamente indisponível.'), 503
    with _lock:
        # Keep the baseline on renewal so a movement in between still alerts.
        _registration = Registration(session_id, benefit_id, push_token,
                                     _registration.seen if _registration else seen)
    _start()
    return jsonify(success=True)


@blueprint.post('/api/alerts/unregister')
def unregister():
    data = request.get_json(silent=True)
    session_id = _text(data, 'session', 2048) if isinstance(data, dict) else None
    if not session_id:
        return jsonify(error='Pedido inválido.'), 403
    with _lock:
        current = _registration
        if current and hmac.compare_digest(current.session_id.encode(), session_id.encode()):
            _drop(current)
    return jsonify(success=True)
