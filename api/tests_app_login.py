import base64
import hashlib
from datetime import timedelta
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from .app_sessions import COOKIE_NAME
from .models import AppSession, SSOLoginFlow, SSOLoginTicket

WEB = 'https://uj.example.test'
APP_URL = 'igazolaskezelo://belepes'
VERIFIER = 'v' * 64
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b'=').decode()
METADATA = {
    'issuer': 'https://sso.example.test/o',
    'authorization_endpoint': 'https://sso.example.test/o/authorize/',
    'token_endpoint': 'https://sso.example.test/o/token/',
    'jwks_uri': 'https://sso.example.test/o/jwks/',
}


@override_settings(
    SSO_ISSUER='https://sso.example.test/o',
    SSO_CLIENT_ID='test-client',
    SSO_CLIENT_SECRET='',
    SSO_TOKEN_AUTH_METHOD='none',
    SSO_FRONTEND_URL='https://regi.example.test/login',
    SSO_RETURN_URLS=[APP_URL, f'{WEB}/belepes'],
    APP_SESSION_DAYS=60,
    DEBUG=False,
)
class AppLoginTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('diak1', 'diak1@example.test', 'jelszo-1')

    def post(self, path, data, **headers):
        return self.client.post(f'/api{path}', data=data, content_type='application/json', headers=headers)

    def start(self, **params):
        with patch('api.sso._get_provider_metadata', return_value=METADATA):
            return self.client.get('/api/auth/sso/start', params)

    def ticket_from_login(self, **params):
        state = parse_qs(urlparse(self.start(**params)['Location']).query)['state'][0]
        token_response = Mock(ok=True, status_code=200)
        token_response.json.return_value = {'id_token': 'signed'}
        claims = {'sub': 's-1', 'email': self.user.email, 'email_verified': True}
        with (
            patch('api.sso._get_provider_metadata', return_value=METADATA),
            patch('api.sso.requests.post', return_value=token_response),
            patch('api.sso._validate_id_token', return_value=claims),
        ):
            location = self.client.get('/api/auth/sso/callback', {'code': 'c', 'state': state})['Location']
        return location, parse_qs(urlparse(location).query)['sso_ticket'][0]

    # SZLG+ belépés

    def test_only_listed_return_addresses_with_a_challenge_are_accepted(self):
        for params in (
            {'return_to': 'https://rossz.example.test/belepes', 'challenge': CHALLENGE},
            {'return_to': f'{WEB}/belepes/../mas', 'challenge': CHALLENGE},
            {'return_to': APP_URL},
            {'return_to': APP_URL, 'challenge': 'rovid'},
            {'challenge': CHALLENGE},
        ):
            with self.subTest(params):
                location = self.start(**params)['Location']
                self.assertTrue(location.startswith('https://regi.example.test/login?'))
                self.assertIn('sso_invalid_request', location)
        self.assertFalse(SSOLoginFlow.objects.exists())

    def test_ticket_returns_to_the_app_and_works_only_with_its_verifier(self):
        location, ticket = self.ticket_from_login(return_to=APP_URL, challenge=CHALLENGE)
        self.assertTrue(location.startswith(f'{APP_URL}?'))
        stolen = self.post('/auth/sso/exchange', {'ticket': ticket, 'session': 'token'})
        self.assertEqual(stolen.status_code, 400)
        self.assertFalse(AppSession.objects.exists())
        # A sikertelen próba is elhasználja a jegyet
        self.assertEqual(self.post('/auth/sso/exchange', {'ticket': ticket, 'verifier': VERIFIER}).status_code, 400)

        _, ticket = self.ticket_from_login(return_to=APP_URL, challenge=CHALLENGE)
        done = self.post('/auth/sso/exchange', {'ticket': ticket, 'verifier': VERIFIER, 'session': 'token'})
        self.assertEqual(done.status_code, 200)
        self.assertTrue(done.json()['refresh_token'])
        self.assertFalse(SSOLoginTicket.objects.exists())

    def test_cancelled_login_returns_to_the_app(self):
        state = parse_qs(urlparse(self.start(return_to=APP_URL, challenge=CHALLENGE)['Location']).query)['state'][0]
        location = self.client.get('/api/auth/sso/callback', {'error': 'access_denied', 'state': state})['Location']
        self.assertTrue(location.startswith(f'{APP_URL}?sso_error=sso_cancelled'))

    def test_old_website_flow_is_unchanged(self):
        location, ticket = self.ticket_from_login()
        self.assertTrue(location.startswith('https://regi.example.test/login?sso_ticket='))
        self.assertEqual(self.post('/auth/sso/exchange', {'ticket': ticket}).status_code, 200)
        self.assertFalse(AppSession.objects.exists())

    # Munkamenet

    def login(self, session=None, **headers):
        return self.post('/login', {'username': 'diak1', 'password': 'jelszo-1', 'session': session}, **headers)

    def test_password_login_without_session_is_unchanged(self):
        response = self.post('/login', {'username': 'diak1', 'password': 'jelszo-1'})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()['refresh_token'])
        self.assertNotIn(COOKIE_NAME, response.cookies)
        self.assertFalse(AppSession.objects.exists())

    @override_settings(JWT_EXPIRATION_DELTA=300)
    def test_token_lifetime_does_not_depend_on_the_server_time_zone(self):
        claims = self.login().json()
        self.assertAlmostEqual(claims['iat'], timezone.now().timestamp(), delta=5)
        self.assertEqual(claims['exp'] - claims['iat'], 300)

    def test_token_session_renews_and_extends_then_ends(self):
        key = self.login('token').json()['refresh_token']
        self.assertFalse(AppSession.objects.filter(token_hash=key).exists())
        AppSession.objects.update(expires_at=timezone.now() + timedelta(days=1))
        renewed = self.post('/auth/session/refresh', {'refresh_token': key})
        self.assertEqual(renewed.status_code, 200)
        self.assertEqual(renewed.json()['username'], 'diak1')
        self.assertGreater(AppSession.objects.get().expires_at, timezone.now() + timedelta(days=59))
        self.assertEqual(self.post('/auth/session/end', {'refresh_token': key}).status_code, 204)
        self.assertEqual(self.post('/auth/session/refresh', {'refresh_token': key}).status_code, 401)

    def test_expired_disabled_and_changed_password_sessions_are_refused(self):
        def refresh_after(change):
            key = self.login('token').json()['refresh_token']
            change()
            return self.post('/auth/session/refresh', {'refresh_token': key}).status_code

        self.assertEqual(refresh_after(
            lambda: AppSession.objects.update(expires_at=timezone.now() - timedelta(seconds=1))), 401)
        self.assertEqual(refresh_after(lambda: User.objects.update(is_active=False)), 401)
        User.objects.update(is_active=True)

        def change_password():
            self.user.set_password('jelszo-2')
            self.user.save()
        self.assertEqual(refresh_after(change_password), 401)

    def test_cookie_session_is_hidden_from_scripts_and_bound_to_the_app_origin(self):
        response = self.login('cookie', origin=WEB)
        self.assertIsNone(response.json()['refresh_token'])
        cookie = response.cookies[COOKIE_NAME]
        self.assertTrue(cookie['httponly'] and cookie['secure'])
        self.assertEqual((cookie['samesite'], cookie['path']), ('Strict', '/api/auth/session'))

        self.assertEqual(self.post('/auth/session/refresh', {}, origin='https://mas.example.test').status_code, 401)
        self.assertEqual(self.post('/auth/session/refresh', {}).status_code, 401)
        self.assertEqual(self.post('/auth/session/refresh', {}, origin=WEB).status_code, 200)

        self.assertEqual(self.post('/auth/session/end', {}, origin=WEB).status_code, 204)
        self.assertFalse(AppSession.objects.exists())

    def test_cookie_session_is_not_opened_for_other_origins(self):
        response = self.login('cookie', origin='https://mas.example.test')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(COOKIE_NAME, response.cookies)
        self.assertFalse(AppSession.objects.exists())
