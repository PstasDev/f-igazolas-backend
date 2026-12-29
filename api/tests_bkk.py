import io
import os
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, override_settings

from . import bkk, bkk_menetrend
from .bkk import parse_delays
from .jwt_utils import generate_jwt_token


def stop(actual, scheduled=None, sequence=1, extra=''):
    plan = f'''      [realcity.stop_time_update] {{
        scheduled_arrival {{
          time: {scheduled}      # 2026-12-28 23:30:00 +0000
        }}
      }}
''' if scheduled is not None else ''
    return f'''    stop_time_update {{
      stop_sequence: {sequence}
{extra}      arrival {{
        time: {actual}      # 2026-12-28 23:31:50 +0000
        uncertainty: 30
      }}
{plan}    }}
'''


def trip(trip_id, *stops):
    return f'''entity {{
  id: "TripUpdate-{trip_id}"
  trip_update {{
    trip {{
      trip_id: "{trip_id}"
    }}
{"".join(stops)}  }}
}}
'''


FEED = (
    'header {\n  gtfs_realtime_version: "2.0"\n  timestamp: 1500      # 2026-12-28 23:25:00 +0000\n}\n'
    + trip('kesik', stop(1300, 1000), stop(1660, 1240), stop(2000, 1990))
    + trip('siet', stop(1000, 1120))
    + trip('nincsterv', stop(1000))
    + 'entity {\n  id: "Shape-1"\n  shape {\n    shape_id: "1"\n  }\n}\n'
)


@override_settings(BKK_MENETREND='')
class BkkDelayTests(TestCase):
    def setUp(self):
        bkk._saved.update(at=None, delays=({}, {}))
        user = User.objects.create_user('diak', 'diak@example.test', 'jelszo-1')
        self.headers = {'Authorization': f'Bearer {generate_jwt_token(user)}'}

    def test_parse(self):
        self.assertEqual(parse_delays(FEED), ({'kesik': 7, 'siet': -2}, {}))
        self.assertEqual(parse_delays(''), ({}, {}))

    def test_login_required(self):
        self.assertEqual(self.client.get('/api/bkk/delays').status_code, 401)

    def test_downloads_once_a_minute(self):
        with self.settings(BKK_TOKEN='x'), patch('api.bkk.requests.get', return_value=Mock(text=FEED)) as get:
            for _ in range(2):
                r = self.client.get('/api/bkk/delays', headers=self.headers)
                self.assertEqual((r.status_code, r.json()), (200, {'delays': {'kesik': 7, 'siet': -2}, 'shown': {}}))
        self.assertEqual(get.call_count, 1)

    @patch('api.views.fetch_bkk_delays', side_effect=requests.ConnectionError('https://go.bkk.hu/?key=titok'))
    def test_unavailable_does_not_leak_key(self, fetch):
        with self.assertLogs('api.views', 'ERROR') as logs:
            r = self.client.get('/api/bkk/delays', headers=self.headers)
        self.assertEqual(r.status_code, 502)
        self.assertNotIn('titok', r.content.decode() + ''.join(logs.output))


STOP_TIMES = (
    '\ufefftrip_id,stop_id,arrival_time,departure_time,stop_sequence\n'
    'A,x,08:00:00,08:00:00,1\nA,y,08:10:00,08:10:00,2\nB,x,24:30:00,24:30:00,1\n'
)


def archive():
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, 'w') as z:
        z.writestr('stop_times.txt', STOP_TIMES)
        z.writestr('routes.txt', 'route_id,route_short_name,route_type\n3060,6,0\n')
    return raw.getvalue()


def answer(status=200, etag='"1"', content=b''):
    response = Mock(status_code=status, headers={'ETag': etag})
    response.iter_content.return_value = [content]
    response.__enter__ = lambda r: r
    response.__exit__ = lambda *a: None
    return response


class BkkTimetableTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'menetrend.sqlite3'
        settings = override_settings(BKK_MENETREND=str(self.path))
        settings.enable()
        self.addCleanup(settings.disable)

    def refresh(self, response):
        with patch('api.bkk_menetrend.requests.get', return_value=response) as get:
            return bkk_menetrend.refresh(), get.call_args.kwargs['headers']

    def test_keeps_only_the_latest(self):
        self.assertEqual(self.refresh(answer(content=archive())), ('frissítve', {}))
        self.assertEqual(bkk_menetrend.routes(), {'3060': ['6', '0']})
        self.assertEqual(self.refresh(answer(304)), ('nem változott', {'If-None-Match': '"1"'}))
        self.assertEqual(self.refresh(answer(etag='"2"', content=archive()))[0], 'frissítve')
        self.assertEqual({p.name for p in self.path.parent.iterdir()}, {'menetrend.sqlite3', 'menetrend.sqlite3.lock'})

    def test_failed_download_keeps_the_old_one(self):
        self.refresh(answer(content=archive()))
        with self.assertRaises(zipfile.BadZipFile):
            self.refresh(answer(etag='"2"', content=b'hibas'))
        self.assertIn('A', bkk_menetrend.planned({'A': '20261217'}))

    def test_delay_is_measured_from_the_published_timetable(self):
        self.refresh(answer(content=archive()))
        at = lambda *clock: int(datetime(2026, 12, 17, *clock).timestamp())
        feed = f'header {{\n  timestamp: {at(8, 5)}\n}}\n' + ''.join(
            trip(key, *stops).replace('    }\n', '      start_date: "20261217"\n    }\n', 1) for key, stops in {
                # A BKK 8:10-ről 8:20-ra írta át az érkezést, így nála csak 2 perc a késés
                'A': [stop(at(8, 1), at(8, 0), 1), stop(at(8, 22), at(8, 20), 2)],
                # Éjfél utáni megálló, az élő adatban menetrendi idő nélkül
                'B': [stop(int(datetime(2026, 12, 18, 0, 36).timestamp()), None, 1)],
                'C': [stop(at(8, 9), at(8, 6), 1)],
                'D': [stop(at(8, 9), at(8, 9), 1, '      schedule_relationship: NO_DATA\n')],
            }.items())
        self.assertEqual(parse_delays(feed, bkk_menetrend.planned), ({'A': 12, 'B': 6, 'C': 3}, {'A': 2}))

    @patch('api.bkk_menetrend.subprocess.Popen')
    def test_starts_once_a_day(self, popen):
        bkk_menetrend.refresh_if_due()
        bkk_menetrend.refresh_if_due()
        self.assertEqual(popen.call_count, 1)
        self.refresh(answer(content=archive()))
        os.utime(f'{self.path}.lock', (0, 0))
        bkk_menetrend.refresh_if_due()
        self.assertEqual(popen.call_count, 1)
        os.utime(self.path, (0, 0))
        bkk_menetrend.refresh_if_due()
        self.assertEqual(popen.call_count, 2)
