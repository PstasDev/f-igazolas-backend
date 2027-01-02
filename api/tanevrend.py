"""
A tanév rendje az SZLG+-ból (GET /api/v1/school-year/).

Az egész iskolára érvényes napokat az SZLG+ adminfelületén kell karbantartani, itt csak
az osztályok saját kivételei maradnak. A régebbi tanévek szünetei a helyi táblákból jönnek.
Ha az SZLG+ nem érhető el, az utoljára letöltött változat, annak híján a helyi táblák élnek.
"""
import logging
from datetime import date, timedelta

import requests
from django.conf import settings
from django.core.cache import cache

from .models import Override, TanitasiSzunet

logger = logging.getLogger(__name__)

KULCS = 'szlg_plusz_tanevrend'
FRISS = f'{KULCS}_friss'
FRISS_MP = 10 * 60
HIBA_UTAN_MP = 60
IDOKORLAT = (2, 3)

# A 2026/2027-es tanévtől az SZLG+ az egyetlen forrás, a korábbiak itt javíthatók
SZLG_PLUSZBOL = date(2026, 9, 1)
SZERKESZTES = (
    'Az egész iskolára érvényes tanévrendet az SZLG+ szolgálja ki, ott lehet módosítani: '
    'https://sso.szlg.info/admin/'
)


def _tipus(nev):
    nev = nev.lower()
    for reszlet, tipus in (
        ('őszi', TanitasiSzunet.TYPE_OSZI),
        ('téli', TanitasiSzunet.TYPE_TELI),
        ('tavaszi', TanitasiSzunet.TYPE_TAVASZI),
        ('nyári', TanitasiSzunet.TYPE_NYARI),
    ):
        if reszlet in nev:
            return tipus
    return None


def _nap(ertek):
    return date.fromisoformat(ertek)


def _atalakit(adat):
    """
    Az SZLG+ válasza a /tanev_rendje formájában.

    Ami nem a négy nagy szünet egyike, az naponként kivétel lesz, mert az appok csak ezeket
    a típusokat veszik szünetnek. A tanítás nélküli munkanapon nincs tanóra, de a jelenlét
    kötelező, a hiányzást igazolni kell.
    """
    elso, utolso = _nap(adat['first_day']), _nap(adat['last_day'])
    szunetek, kivetelek = [], []

    def szunet(tipus, nev, tol, ig):
        szunetek.append({
            'type': tipus, 'name': nev,
            'from_date': tol, 'to_date': ig, 'description': None,
        })

    def kivetel(nap, kotelezo, indok):
        kivetelek.append({
            'date': nap, 'is_required': kotelezo,
            'class_id': None, 'class_name': None, 'reason': indok,
        })

    for sor in adat['days_off']:
        tol, ig = _nap(sor['starts_on']), _nap(sor['ends_on'])
        tipus = _tipus(sor['name']) if sor['kind'] == 'break' else None
        if tipus:
            szunet(tipus, sor['name'], tol, ig)
            continue
        for eltolas in range((ig - tol).days + 1):
            kivetel(tol + timedelta(days=eltolas), sor['kind'] == 'no_lessons', sor['name'])
    for sor in adat['digital_periods']:
        szunet(TanitasiSzunet.TYPE_DIGITALIS, sor['name'], _nap(sor['starts_on']), _nap(sor['ends_on']))
    for sor in adat['extra_school_days']:
        nap = _nap(sor['date'])
        # A szünetbe eső rendkívüli tanítási nap az erősebb
        kivetelek[:] = [k for k in kivetelek if k['date'] != nap]
        kivetel(nap, True, sor['name'] or 'Tanítási nap')
    szunet(TanitasiSzunet.TYPE_NYARI, 'Nyári szünet', utolso + timedelta(days=1), date(utolso.year, 8, 31))
    return {'elso': elso, 'utolso': date(utolso.year, 8, 31), 'szunetek': szunetek, 'kivetelek': kivetelek}


def _kozponti():
    """Az SZLG+-ból eddig letöltött tanévek, az első napjuk szerint."""
    evek = cache.get(KULCS) or {}
    if cache.get(FRISS):
        return evek
    try:
        valasz = requests.get(settings.SZLG_PLUSZ_API_URL + '/school-year/', timeout=IDOKORLAT)
        valasz.raise_for_status()
        adat = _atalakit(valasz.json())
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as hiba:
        logger.warning('SZLG+ tanévrend nem tölthető le: %s', type(hiba).__name__)
        cache.set(FRISS, True, HIBA_UTAN_MP)
        return evek
    evek[adat['elso']] = adat
    cache.set(KULCS, evek, None)
    cache.set(FRISS, True, FRISS_MP)
    return evek


def _szunet_sor(szunet):
    return {
        'id': szunet.id, 'type': szunet.type, 'name': szunet.name,
        'from_date': szunet.from_date, 'to_date': szunet.to_date, 'description': szunet.description,
    }


def _kivetel_sor(kivetel):
    return {
        'id': kivetel.id, 'date': kivetel.date, 'is_required': kivetel.is_required,
        'class_id': kivetel.class_id.id if kivetel.class_id else None,
        'class_name': str(kivetel.class_id) if kivetel.class_id else None,
        'reason': kivetel.reason,
    }


def tanev_rendje(osztaly_idk, tol=None, ig=None):
    """A szünetek, valamint az iskola és a megadott osztályok kivételei, időrendben."""
    szunetek = [_szunet_sor(s) for s in TanitasiSzunet.objects.all()]
    iskolai = [_kivetel_sor(k) for k in Override.objects.filter(class_id__isnull=True)]
    osztalyok = Override.objects.filter(class_id__in=osztaly_idk).select_related('class_id')

    for kozponti in _kozponti().values():
        elso, utolso = kozponti['elso'], kozponti['utolso']
        szunetek = [s for s in szunetek if s['to_date'] < elso or s['from_date'] > utolso]
        szunetek += kozponti['szunetek']
        iskolai = [k for k in iskolai if not elso <= k['date'] <= utolso] + kozponti['kivetelek']

    # A negatív azonosító jelzi, hogy a sor az SZLG+-ból jön, és itt nem szerkeszthető
    for sorok in (szunetek, iskolai):
        sorok[:] = [{'id': -szam, **sor} for szam, sor in enumerate(sorok, 1)]
    kivetelek = iskolai + [_kivetel_sor(k) for k in osztalyok]
    return {
        'tanitasi_szunetek': sorted(
            (s for s in szunetek if (not tol or s['to_date'] >= tol) and (not ig or s['from_date'] <= ig)),
            key=lambda s: s['from_date'],
        ),
        'overrides': sorted(
            (k for k in kivetelek if (not tol or k['date'] >= tol) and (not ig or k['date'] <= ig)),
            key=lambda k: k['date'],
        ),
    }
