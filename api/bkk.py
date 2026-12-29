"""BKK GTFS-RT feldolgozás. A nyers adat több megabájt, a kliens csak a kivonatát kapja meg."""
import re
import time

import requests

from .bkk_menetrend import planned, refresh_if_due

TRIP_UPDATES_URL = 'https://go.bkk.hu/api/query/v1/ws/gtfs-rt/full/TripUpdates.txt'

_ENTITY = re.compile(r'^entity \{.*?^\}', re.M | re.S)
_TRIP = re.compile(r'\btrip_id: "([^"]+)"')
_STOP = re.compile(r'stop_time_update \{.*?^    \}', re.M | re.S)
_ACTUAL = re.compile(r'\barrival \{[^}]*?\btime: (\d+)')
_FEED_TIME = re.compile(r'^  timestamp: (\d+)', re.M)
_DATE = re.compile(r'\bstart_date: "(\d{8})"')
_SEQUENCE = re.compile(r'\bstop_sequence: (\d+)')
_SCHEDULED = re.compile(r'\bscheduled_arrival \{[^}]*?\btime: (\d+)')


def parse_delays(text: str, planned=lambda trips: {}) -> tuple:
    """Menetenként a mostani eltérés percben, negatív, ha a jármű siet, és külön az, ahol a BKK mást mutat.

    A közzétett menetrendhez mérünk, ha a menet szerepel benne, különben az élő adatban közölt menetrendhez.
    A következő megálló számít. A menet átlaga eltüntetné a késést, mert a BKK előrejelzése
    a végállomásig rendszerint behozza: egy most 15 percet késő busz átlaga 2 perc alatt is lehet.
    """
    feed_time = _FEED_TIME.search(text)
    now = int(feed_time[1]) if feed_time else time.time()
    trips, dates = {}, {}
    for entity in _ENTITY.findall(text):
        trip, day = _TRIP.search(entity), _DATE.search(entity)
        if not trip:
            continue
        stops = []
        for stop in _STOP.findall(entity):
            actual, scheduled, sequence = _ACTUAL.search(stop), _SCHEDULED.search(stop), _SEQUENCE.search(stop)
            # NO_DATA: nincs élő mérés, az érkezés csak a menetrend másolata
            if actual and 'NO_DATA' not in stop:
                stops.append((int(actual[1]), scheduled and int(scheduled[1]), sequence and int(sequence[1])))
        if stops:
            trips[trip[1]] = stops
            if day:
                dates[trip[1]] = day[1]

    published = planned(dates)
    delays, shown = {}, {}
    for trip, stops in trips.items():
        plan = published.get(trip, {})
        known = [(actual, plan.get(sequence, scheduled), scheduled) for actual, scheduled, sequence in stops
                 if plan.get(sequence, scheduled) is not None]
        if not known:
            continue
        actual, due, scheduled = next((s for s in known if s[0] >= now), known[-1])
        delays[trip] = round((actual - due) / 60)
        if scheduled is not None and round((actual - scheduled) / 60) != delays[trip]:
            shown[trip] = round((actual - scheduled) / 60)
    return delays, shown


# Folyamatonként a memóriában: a percenkénti egy letöltéshez nem kell közös gyorsítótár
KEEP_SECONDS = 60
_saved = {'at': None, 'delays': ({}, {})}


def fetch_bkk_delays(token: str) -> tuple:
    if _saved['at'] is not None and time.monotonic() - _saved['at'] < KEEP_SECONDS:
        return _saved['delays']
    if not token:
        raise requests.RequestException('BKK token not configured')
    refresh_if_due()
    response = requests.get(TRIP_UPDATES_URL, params={'key': token}, timeout=30)
    response.raise_for_status()
    response.encoding = 'utf-8'
    _saved.update(at=time.monotonic(), delays=parse_delays(response.text, planned))
    return _saved['delays']
