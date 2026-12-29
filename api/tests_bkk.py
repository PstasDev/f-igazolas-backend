from unittest.mock import Mock, patch

import requests
from django.contrib.auth.models import User
from django.test import TestCase

from . import bkk
from .bkk import parse_delays
from .jwt_utils import generate_jwt_token


def stop(actual, scheduled=None):
    plan = f'''      [realcity.stop_time_update] {{
        scheduled_arrival {{
          time: {scheduled}      # 2026-12-28 23:30:00 +0000
        }}
      }}
''' if scheduled is not None else ''
    return f'''    stop_time_update {{
      arrival {{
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


class BkkDelayTests(TestCase):
    def setUp(self):
        bkk._saved.update(at=None, delays={})
        user = User.objects.create_user('diak', 'diak@example.test', 'jelszo-1')
        self.headers = {'Authorization': f'Bearer {generate_jwt_token(user)}'}

    def test_parse(self):
        self.assertEqual(parse_delays(FEED), {'kesik': 7, 'siet': -2})
        self.assertEqual(parse_delays(''), {})

    def test_login_required(self):
        self.assertEqual(self.client.get('/api/bkk/delays').status_code, 401)

    def test_downloads_once_a_minute(self):
        with self.settings(BKK_TOKEN='x'), patch('api.bkk.requests.get', return_value=Mock(text=FEED)) as get:
            for _ in range(2):
                r = self.client.get('/api/bkk/delays', headers=self.headers)
                self.assertEqual((r.status_code, r.json()), (200, {'delays': {'kesik': 7, 'siet': -2}}))
        self.assertEqual(get.call_count, 1)

    @patch('api.views.fetch_bkk_delays', side_effect=requests.ConnectionError('https://go.bkk.hu/?key=titok'))
    def test_unavailable_does_not_leak_key(self, fetch):
        with self.assertLogs('api.views', 'ERROR') as logs:
            r = self.client.get('/api/bkk/delays', headers=self.headers)
        self.assertEqual(r.status_code, 502)
        self.assertNotIn('titok', r.content.decode() + ''.join(logs.output))
