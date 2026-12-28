"""Az igazolások előzményei: ki, mikor, mit módosított.

Minden mentés átmegy itt (post_save), így egy új végpont sem maradhat ki a naplózásból. A mentés előtti
értékeket az adatbázisból betöltött példány őrzi. Aki belépve kér valamit, az a végrehajtó, minden más
(például az FTV Sync) a rendszer. Tömeges QuerySet.update() nem kerül naplóba.
"""
from contextlib import contextmanager
from contextvars import ContextVar

from django.core.signals import request_started
from django.db.models.signals import post_init, post_save
from django.dispatch import receiver

from .models import Igazolas, IgazolasEsemeny, IgazolasTipus

_vegrehajto = ContextVar('igazolas_vegrehajto', default=None)

FIELDS = (
    'eleje', 'vege', 'reszletes_idopontok', 'tipus_id', 'megjegyzes_diak', 'megjegyzes_tanar',
    'imgDriveURL', 'bkk_verification', 'sub_form_data', 'image', 'allapot', 'undoed',
    'diak_extra_ido_elotte', 'diak_extra_ido_utana',
)
DECISIONS = {
    'Elfogadva': IgazolasEsemeny.ELFOGADVA,
    'Elutasítva': IgazolasEsemeny.ELUTASITVA,
    'Hiánypótlásra visszaküldve': IgazolasEsemeny.VISSZAKULDVE,
    'Függőben': IgazolasEsemeny.FUGGOBEN,
}


def set_vegrehajto(user):
    _vegrehajto.set(user)


@contextmanager
def vegrehajto(user):
    """A blokkon belüli módosítások végrehajtója. None: a rendszer."""
    token = _vegrehajto.set(user)
    try:
        yield
    finally:
        _vegrehajto.reset(token)


@receiver(request_started, dispatch_uid='elozmenyek_uj_keres')
def _reset(**kwargs):
    # A szálak több kérést is kiszolgálnak, az előző felhasználó nem maradhat bennük
    _vegrehajto.set(None)


def _snapshot(igazolas):
    # A késleltetve betöltött mezőket kihagyjuk, hogy ne indítsunk miattuk lekérdezést
    values = {name: igazolas.__dict__[name] for name in FIELDS if name in igazolas.__dict__}
    if 'image' in values:
        # A fájl neve nem számít. Új feltöltéskor a név változik, ebből látszik a csere.
        values['image'] = str(values['image'] or '')
    return values


def _plain(value):
    return value.isoformat(timespec='minutes') if hasattr(value, 'isoformat') else value


def _same(a, b):
    if hasattr(a, 'isoformat') and hasattr(b, 'isoformat'):
        return a.replace(tzinfo=None, second=0, microsecond=0) == b.replace(tzinfo=None, second=0, microsecond=0)
    return (a or None) == (b or None)


@receiver(post_init, sender=Igazolas, dispatch_uid='elozmenyek_init')
def _remember(instance, **kwargs):
    instance._elozo = _snapshot(instance)


@receiver(post_save, sender=Igazolas, dispatch_uid='elozmenyek_mentes')
def _log(instance, created, raw=False, update_fields=None, **kwargs):
    if raw:
        return
    before = instance._elozo
    now = _snapshot(instance)
    if update_fields is not None:
        # Csak az kerülhetett az adatbázisba, amit ténylegesen mentettek
        saved = {'tipus_id' if f == 'tipus' else f for f in update_fields}
        now = {**now, **{f: before[f] for f in before if f not in saved}}
    instance._elozo = now

    user = _vegrehajto.get()
    base = {'igazolas': instance, 'vegrehajto': user, 'rendszer': user is None}
    if created:
        IgazolasEsemeny.objects.create(**base, esemeny=IgazolasEsemeny.BEADVA, uj_allapot=instance.allapot)
        return

    changed = {f for f in FIELDS if f in before and f in now and not _same(before[f], now[f])}
    comment = 'megjegyzes_tanar' in changed
    fields = {}
    if changed & {'eleje', 'vege', 'reszletes_idopontok'}:
        time = lambda v: {k: _plain(v.get(k)) for k in ('eleje', 'vege', 'reszletes_idopontok')}  # noqa: E731
        fields['ido'] = [time(before), time(now)]
    if 'tipus_id' in changed:
        names = dict(IgazolasTipus.objects.filter(id__in=[before['tipus_id'], now['tipus_id']]).values_list('id', 'nev'))
        fields['tipus'] = [names.get(before['tipus_id']), names.get(now['tipus_id'])]
    if 'megjegyzes_diak' in changed:
        fields['megjegyzes_diak'] = [before['megjegyzes_diak'], now['megjegyzes_diak']]
    if changed & {'image', 'imgDriveURL'}:
        # A régi kép törlődik, ezért csak az marad meg, hogy volt-e
        fields['kep'] = [bool(before.get('image') or before.get('imgDriveURL')), bool(now.get('image') or now.get('imgDriveURL'))]
    if changed & {'bkk_verification', 'sub_form_data', 'diak_extra_ido_elotte', 'diak_extra_ido_utana'}:
        fields['egyeb'] = [None, None]

    if fields:
        IgazolasEsemeny.objects.create(**base, esemeny=IgazolasEsemeny.MODOSITVA, valtozasok=fields)
    if 'undoed' in changed and now['undoed']:
        IgazolasEsemeny.objects.create(**base, esemeny=IgazolasEsemeny.VISSZAVONVA)
    if 'allapot' in changed:
        event = DECISIONS.get(now['allapot'], IgazolasEsemeny.FUGGOBEN)
        own = user is not None and instance.profile.user_id == user.id
        if own and event == IgazolasEsemeny.FUGGOBEN:
            event = IgazolasEsemeny.UJRAKULDVE
        IgazolasEsemeny.objects.create(
            **base, esemeny=event, regi_allapot=before['allapot'], uj_allapot=now['allapot'],
            # Visszaküldésnél mindig látszik, mit kért, akkor is, ha a szöveg ugyanaz maradt
            megjegyzes=now['megjegyzes_tanar'] if comment or event == IgazolasEsemeny.VISSZAKULDVE else None,
        )
    elif comment:
        IgazolasEsemeny.objects.create(**base, esemeny=IgazolasEsemeny.MEGJEGYZES, megjegyzes=now['megjegyzes_tanar'])


def elozmenyek(igazolas):
    """Időrendben. A funkció előtti igazolásoknál a beadásnak csak a napja ismert."""
    events = [
        {
            'esemeny': e.esemeny,
            'idopont': e.idopont,
            'nap': e.idopont.date(),
            'vegrehajto': 'rendszer' if e.rendszer else (
                None if e.vegrehajto is None else f'{e.vegrehajto.last_name} {e.vegrehajto.first_name}'.strip() or e.vegrehajto.username
            ),
            'megjegyzes': e.megjegyzes,
            'valtozasok': e.valtozasok or {},
        }
        for e in igazolas.esemenyek.select_related('vegrehajto')
    ]
    if not events or events[0]['esemeny'] != IgazolasEsemeny.BEADVA:
        events.insert(0, {
            'esemeny': IgazolasEsemeny.BEADVA, 'idopont': None, 'nap': igazolas.rogzites_datuma,
            'vegrehajto': None, 'megjegyzes': None, 'valtozasok': {},
        })
    return events
