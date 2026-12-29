"""A BKK közzétett menetrendjének (GTFS) kivonata: menetenként a megállók menetrendi ideje.

A késést ehhez mérjük, mert az élő adatban sok menetnél nincs menetrendi idő, és ami van, az napközben változhat.
Naponta egyszer, külön folyamatban frissül, és mindig csak a legfrissebb kivonat marad meg.
"""
import csv
import fcntl
import io
import os
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import date, datetime
from itertools import groupby
from operator import itemgetter
from pathlib import Path

import requests
from django.conf import settings

URL = 'https://go.bkk.hu/api/static/v1/public-gtfs/budapest_gtfs.zip'
MAX_BYTES = 300 * 1024 * 1024
RETRY_SECONDS = 3600
_STOP = struct.Struct('<HI')


def _path():
    return Path(settings.BKK_MENETREND) if settings.BKK_MENETREND else None


def _seconds(clock: str) -> int:
    """A szolgálati nap elejétől. Éjfél után 24 fölötti óra is lehet: 25:10:00."""
    h, m, s = clock.split(':')
    return int(h) * 3600 + int(m) * 60 + int(s)


def build(archive, target: Path, etag: str):
    """Soronként olvas: a kicsomagolva 400 MB-os fájl nem kerül sem a memóriába, sem a lemezre."""
    db = sqlite3.connect(target)
    try:
        db.execute('PRAGMA journal_mode=OFF')
        db.execute('CREATE TABLE meta (etag TEXT)')
        db.execute('INSERT INTO meta VALUES (?)', (etag,))
        db.execute('CREATE TABLE trips (id TEXT PRIMARY KEY, stops BLOB) WITHOUT ROWID')
        db.execute('CREATE TABLE routes (id TEXT PRIMARY KEY, name TEXT, type TEXT)')
        with zipfile.ZipFile(archive) as z, z.open('routes.txt') as raw, z.open('stop_times.txt') as times:
            db.executemany('INSERT OR REPLACE INTO routes VALUES (?, ?, ?)', (
                (r['route_id'], r['route_short_name'], r['route_type'])
                for r in csv.DictReader(io.TextIOWrapper(raw, 'utf-8-sig')) if r['route_short_name']
            ))
            rows = csv.reader(io.TextIOWrapper(times, 'utf-8-sig'))
            head = next(rows)
            trip, sequence, arrival = (head.index(n) for n in ('trip_id', 'stop_sequence', 'arrival_time'))
            db.executemany('INSERT OR REPLACE INTO trips VALUES (?, ?)', (
                (key, b''.join(_STOP.pack(int(r[sequence]), _seconds(r[arrival])) for r in stops if r[arrival]))
                for key, stops in groupby(rows, itemgetter(trip))
            ))
        if not db.execute('SELECT 1 FROM trips LIMIT 1').fetchone():
            raise ValueError('Üres menetrend')
        db.commit()
    finally:
        db.close()


def _saved_etag(path: Path) -> str:
    try:
        db = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
        try:
            return db.execute('SELECT etag FROM meta').fetchone()[0]
        finally:
            db.close()
    except (sqlite3.Error, TypeError):
        return ''


def refresh() -> str:
    """Letölti, ha változott. A régi kivonat addig él, amíg az új el nem készült."""
    path = _path()
    with open(f'{path}.lock', 'w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 'már fut'
        etag = _saved_etag(path)
        with requests.get(URL, headers={'If-None-Match': etag} if etag else {}, stream=True, timeout=60) as response:
            if response.status_code == 304 or (etag and response.headers.get('ETag') == etag):
                os.utime(path)
                return 'nem változott'
            response.raise_for_status()
            with tempfile.TemporaryDirectory(dir=path.parent, prefix='.bkk-') as folder:
                size = 0
                with open(Path(folder) / 'gtfs.zip', 'w+b') as archive:
                    for chunk in response.iter_content(1024 * 1024):
                        size += len(chunk)
                        if size > MAX_BYTES:
                            raise ValueError('Túl nagy menetrendfájl')
                        archive.write(chunk)
                    archive.seek(0)
                    fresh = Path(folder) / 'kivonat.sqlite3'
                    build(archive, fresh, response.headers.get('ETag', ''))
                os.replace(fresh, path)
    return 'frissítve'


def refresh_if_due():
    """A nap első lekérése külön, alacsony elsőbbségű folyamatot indít, a kérés nem vár rá."""
    path = _path()
    if path is None:
        return
    if path.exists() and date.fromtimestamp(path.stat().st_mtime) == date.today():
        return
    tried = Path(f'{path}.lock')
    if tried.exists() and time.time() - tried.stat().st_mtime < RETRY_SECONDS:
        return
    tried.touch()
    python = Path(sys.prefix) / 'bin' / 'python3'
    subprocess.Popen(
        ['nice', '-n', '19', str(python), '-m', 'django', 'bkk_menetrend'],
        cwd=settings.BASE_DIR,
        env={**os.environ, 'DJANGO_SETTINGS_MODULE': settings.SETTINGS_MODULE},
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
    )


def routes() -> dict:
    """{járatazonosító: [név, GTFS járműtípus]}"""
    path = _path()
    if path is None or not path.exists():
        return {}
    try:
        db = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
        try:
            return {key: [name, kind] for key, name, kind in db.execute('SELECT id, name, type FROM routes')}
        finally:
            db.close()
    except sqlite3.Error:
        return {}


def planned(trips: dict) -> dict:
    """{menet: 'ÉÉÉÉHHNN'} alapján {menet: {megálló sorszáma: menetrendi időpont}}. Ami nincs meg, kimarad."""
    path = _path()
    if path is None or not path.exists():
        return {}
    found = {}
    ids = list(trips)
    try:
        db = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
        try:
            for i in range(0, len(ids), 500):
                part = ids[i:i + 500]
                for key, stops in db.execute(f"SELECT id, stops FROM trips WHERE id IN ({','.join('?' * len(part))})", part):
                    # A GTFS a dél előtti 12. órától számol, így az óraátállítás napján is pontos
                    start = int(datetime.strptime(trips[key] + '12', '%Y%m%d%H').timestamp()) - 12 * 3600
                    found[key] = {sequence: start + seconds for sequence, seconds in _STOP.iter_unpack(stops)}
        finally:
            db.close()
    except (sqlite3.Error, ValueError):
        return {}
    return found
