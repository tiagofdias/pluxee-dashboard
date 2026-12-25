import json
import os
import unittest
from unittest.mock import patch

import app as dashboard
import pluxee_api
import realtime_alerts as alerts
from pluxee_crypto import decrypt, encrypt

BODY = {'session': 'fake-session', 'benefit': 456, 'token': 'fake-token'}


def tx(day='29/10/2026', amount=-5.5, **extra):
    return {'date': day, 'description': 'LOJA EXEMPLO', 'amount': amount, 'is_rejected': False, **extra}


class RealtimeAlertTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            'PLUXEE_BENEFIT_ID': encrypt('456'),
            'FIREBASE_SERVICE_ACCOUNT_JSON': json.dumps({'project_id': 'demo'})})
        self.env.start()
        self.start = patch.object(alerts, '_start'); self.start.start()
        alerts._registration = None
        alerts._checks.clear()
        self.client = dashboard.app.test_client()

    def tearDown(self):
        alerts._registration = None
        self.start.stop(); self.env.stop()

    def register(self, movements=(), **changes):
        with patch.object(pluxee_api, 'get_movements', return_value=list(movements)):
            return self.client.post('/api/alerts/register', json={**BODY, **changes})

    def poll(self, movements=None, error=None, push_error=None):
        with patch.object(pluxee_api, 'get_movements', return_value=movements, side_effect=error), \
             patch.object(alerts, 'send_push', side_effect=push_error) as push:
            try:
                alerts.check_once()
            except RuntimeError:
                pass
        return [call.args for call in push.call_args_list]

    def test_crypto_round_trip(self):
        self.assertEqual(decrypt(encrypt('456')), '456')

    def test_only_the_owner_can_register(self):
        with patch.object(pluxee_api, 'get_movements') as upstream:
            self.assertEqual(self.client.post('/api/alerts/register', json={**BODY, 'benefit': 457}).status_code, 403)
            upstream.assert_not_called()
            upstream.side_effect = pluxee_api.PluxeeAuthError()
            self.assertEqual(self.client.post('/api/alerts/register', json=BODY).status_code, 401)
        self.assertIsNone(alerts._registration)

    def test_unreadable_owner_setting_denies_everyone(self):
        for value in ('', 'not-encrypted'):
            with patch.dict(os.environ, {'PLUXEE_BENEFIT_ID': value}):
                self.assertEqual(self.register().status_code, 403)

    def test_plain_http_is_refused(self):
        result = self.client.post('/api/alerts/register', json=BODY, environ_base={'REMOTE_ADDR': '203.0.113.5'})
        self.assertEqual(result.status_code, 403)

    def test_new_movement_pushes_once_without_financial_data(self):
        self.assertEqual(self.register([tx()]).status_code, 200)
        self.assertEqual(self.poll([tx()]), [])
        self.assertEqual(self.poll([tx(), tx()]), [({'token': 'fake-token'}, 'movement')])
        self.assertEqual(self.poll([tx(), tx()]), [])

    def test_settlement_rejection_and_outage_are_silent(self):
        self.register([tx()])
        self.assertEqual(self.poll([tx(balance=99, effective_date='30/10/2026')]), [])
        self.assertEqual(self.poll([tx(), tx(amount=-9, is_rejected=True)]), [])
        self.assertEqual(self.poll([]), [])
        self.assertEqual(self.poll(error=pluxee_api.PluxeeConnectionError()), [])
        self.assertEqual(self.poll([tx()]), [])

    def test_failed_push_is_retried(self):
        self.register([tx()])
        self.assertEqual(len(self.poll([tx(), tx(amount=-9)], push_error=RuntimeError())), 1)
        self.assertEqual(len(self.poll([tx(), tx(amount=-9)])), 1)

    def test_expired_session_notifies_and_is_forgotten(self):
        self.register([tx()])
        self.assertEqual(self.poll(error=pluxee_api.PluxeeAuthError()), [({'token': 'fake-token'}, 'expired')])
        self.assertIsNone(alerts._registration)

    def test_renewal_keeps_baseline(self):
        self.register([tx()])
        self.register([tx(), tx(amount=-9)], session='renewed')
        self.assertEqual(len(self.poll([tx(), tx(amount=-9)])), 1)

    def test_uninstalled_app_and_unregister_forget_session(self):
        self.register()
        self.poll([tx()], push_error=alerts.DeviceGone())
        self.assertIsNone(alerts._registration)
        self.register()
        self.client.post('/api/alerts/unregister', json={'session': 'other'})
        self.assertIsNotNone(alerts._registration)
        self.client.post('/api/alerts/unregister', json={'session': 'fake-session'})
        self.assertIsNone(alerts._registration)


if __name__ == '__main__':
    unittest.main()
