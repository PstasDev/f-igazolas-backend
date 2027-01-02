"""A jelszavas belépés fékje: 10 hibás próbálkozás után az a felhasználónév 15 percig vár.

Felhasználónévre számol, nem IP-címre, mert az iskolából sokan ugyanarról a címről lépnek be.
Az SZLG+ belépést nem érinti, így akit valaki szándékosan kizárna, az is be tud lépni.
"""
import hashlib
import logging

from django.core.cache import cache
from django.db import DatabaseError

logger = logging.getLogger(__name__)

LIMIT = 10
WINDOW = 15 * 60


def _key(username):
    return 'login-hiba:' + hashlib.sha256(username.strip().lower().encode('utf-8')).hexdigest()


def _count(username):
    # Ha a cache_table hiányzik vagy zárolt, a belépés attól még menjen
    try:
        return cache.get(_key(username), 0)
    except DatabaseError:
        logger.error('A belépés fékje nem működik: a gyorsítótár nem érhető el (createcachetable).')
        return 0


def blocked(username):
    return _count(username) >= LIMIT


def failed(username):
    try:
        cache.set(_key(username), _count(username) + 1, WINDOW)
    except DatabaseError:
        pass


def succeeded(username):
    try:
        cache.delete(_key(username))
    except DatabaseError:
        pass
