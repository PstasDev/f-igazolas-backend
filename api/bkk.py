"""BKK GTFS-RT feldolgozás. A nyers adat több megabájt, a kliens csak a kivonatát kapja meg."""
import re
import time

import requests

TRIP_UPDATES_URL = 'https://go.bkk.hu/api/query/v1/ws/gtfs-rt/full/TripUpdates.txt'

_ENTITY = re.compile(r'^entity \{.*?^\}', re.M | re.S)
_TRIP = re.compile(r'\btrip_id: "([^"]+)"')
_STOP = re.compile(r'stop_time_update \{.*?^    \}', re.M | re.S)
_ACTUAL = re.compile(r'\barrival \{[^}]*?\btime: (\d+)')
_FEED_TIME = re.compile(r'^  timestamp: (\d+)', re.M)
_SCHEDULED = re.compile(r'\bscheduled_arrival \{[^}]*?\btime: (\d+)')


def parse_delays(text: str) -> dict:
    """Menetenként a mostani eltérés a menetrendtől, percben. Negatív, ha a jármű siet.

    A következő megálló számít. A menet átlaga eltüntetné a késést, mert a BKK előrejelzése
    a végállomásig rendszerint behozza: egy most 15 percet késő busz átlaga 2 perc alatt is lehet.
    """
    feed_time = _FEED_TIME.search(text)
    now = int(feed_time[1]) if feed_time else time.time()
    delays = {}
    for entity in _ENTITY.findall(text):
        trip = _TRIP.search(entity)
        if not trip:
            continue
        current = None
        for stop in _STOP.findall(entity):
            actual, scheduled = _ACTUAL.search(stop), _SCHEDULED.search(stop)
            if actual and scheduled:
                current = int(actual[1]) - int(scheduled[1])
                if int(actual[1]) >= now:
                    break
        if current is not None:
            delays[trip[1]] = round(current / 60)
    return delays


# Folyamatonként a memóriában: a percenkénti egy letöltéshez nem kell közös gyorsítótár
KEEP_SECONDS = 60
_saved = {'at': None, 'delays': {}}


def fetch_bkk_delays(token: str) -> dict:
    if _saved['at'] is not None and time.monotonic() - _saved['at'] < KEEP_SECONDS:
        return _saved['delays']
    if not token:
        raise requests.RequestException('BKK token not configured')
    response = requests.get(TRIP_UPDATES_URL, params={'key': token}, timeout=30)
    response.raise_for_status()
    response.encoding = 'utf-8'
    _saved.update(at=time.monotonic(), delays=parse_delays(response.text))
    return _saved['delays']
