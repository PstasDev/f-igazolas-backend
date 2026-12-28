"""Tartós munkamenet az új apphoz (iOS, Android, web).

A rövid életű JWT mellé az app kér egy visszavonható munkamenetet, amellyel új JWT-t
kaphat. Natív app a munkamenet kulcsát a válaszban kapja meg (session="token"), böngésző
HttpOnly sütiben (session="cookie"), így azt oldalon futó kód nem tudja kiolvasni.
A régi weboldal egyiket sem kéri, rá semmi sem változik.
"""
import hashlib
import secrets
from datetime import timedelta
from typing import Literal, Optional
from urllib.parse import urlsplit

from django.conf import settings
from django.http import HttpResponse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from ninja import Schema

from .jwt_utils import decode_jwt_token, generate_jwt_token
from .models import AppSession
from .schemas import ErrorResponse, TokenResponse

COOKIE_NAME = 'igazolas_session'
COOKIE_PATH = '/api/auth/session'

SessionKind = Literal['token', 'cookie']


class SessionRequest(Schema):
    refresh_token: Optional[str] = None


def _hash(raw_token):
    return hashlib.sha256(raw_token.encode('utf-8')).hexdigest()


def _lifetime():
    return timedelta(days=settings.APP_SESSION_DAYS)


def _is_app_origin(request):
    """Sütit csak az app saját webcíméről fogadunk el, a CORS-beállítástól függetlenül."""
    origin = request.headers.get('Origin')
    allowed = set()
    for url in settings.SSO_RETURN_URLS:
        parts = urlsplit(url)
        if parts.scheme in ('http', 'https'):
            allowed.add(f'{parts.scheme}://{parts.netloc}')
    return bool(origin) and origin in allowed


def _set_cookie(response, raw_token):
    response.set_cookie(
        COOKIE_NAME,
        raw_token,
        max_age=int(_lifetime().total_seconds()),
        path=COOKIE_PATH,
        secure=not settings.DEBUG,
        httponly=True,
        samesite='Strict',
    )


def start_session(request, response, user, kind: Optional[SessionKind]):
    """Munkamenetet nyit, és natív appnak visszaadja a kulcsát. Kérés nélkül nem csinál semmit."""
    if kind is None or (kind == 'cookie' and not _is_app_origin(request)):
        return None
    now = timezone.now()
    AppSession.objects.filter(expires_at__lte=now).delete()
    raw_token = secrets.token_urlsafe(48)
    AppSession.objects.create(
        token_hash=_hash(raw_token),
        user=user,
        auth_hash=user.get_session_auth_hash(),
        expires_at=now + _lifetime(),
    )
    if kind == 'cookie':
        _set_cookie(response, raw_token)
        return None
    return raw_token


def token_payload(user, refresh_token=None):
    token = generate_jwt_token(user)
    claims = decode_jwt_token(token)
    return {
        'token': token,
        'user_id': user.id,
        'username': user.username,
        'iat': claims['iat'],
        'exp': claims['exp'],
        'refresh_token': refresh_token,
    }


def _presented_token(request, data):
    """A bemutatott kulcs, és hogy sütiből jött-e."""
    if data.refresh_token:
        return data.refresh_token, False
    if _is_app_origin(request):
        return request.COOKIES.get(COOKIE_NAME), True
    return None, False


def register_session_endpoints(api):
    @api.post(
        '/auth/session/refresh',
        response={200: TokenResponse, 401: ErrorResponse},
        auth=None,
        tags=['Authentication'],
    )
    def refresh_session(request, response: HttpResponse, data: SessionRequest):
        raw_token, from_cookie = _presented_token(request, data)
        session = None
        if raw_token:
            session = AppSession.objects.select_related('user').filter(
                token_hash=_hash(raw_token), expires_at__gt=timezone.now()
            ).first()
        # A jelszó változása vagy a fiók letiltása minden korábbi munkamenetet lezár.
        if session and not (
            session.user.is_active
            and constant_time_compare(session.auth_hash, session.user.get_session_auth_hash())
        ):
            session.delete()
            session = None
        if session is None:
            return 401, {'error': 'Unauthorized', 'detail': 'A munkamenet lejárt. Lépj be újra.'}

        session.expires_at = timezone.now() + _lifetime()
        session.save(update_fields=['expires_at'])
        if from_cookie:
            _set_cookie(response, raw_token)
        return 200, token_payload(session.user)

    @api.post('/auth/session/end', response={204: None}, auth=None, tags=['Authentication'])
    def end_session(request, response: HttpResponse, data: SessionRequest):
        raw_token, _ = _presented_token(request, data)
        if raw_token:
            AppSession.objects.filter(token_hash=_hash(raw_token)).delete()
        response.delete_cookie(COOKIE_NAME, path=COOKIE_PATH, samesite='Strict')
        return 204, None
