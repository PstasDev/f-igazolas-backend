"""Próbafiókok az Apple ellenőreinek: egy diák és egy osztályfőnök egy külön, kitalált osztályban.

Az osztályban csak ez a két fiók van, így valódi diák adatát egyik sem látja. Újrafuttatva a minta visszaáll.
A jelszót csak ez a parancs írja ki, az App Store Connect ellenőri megjegyzésébe kell beírni.
"""
import secrets
from datetime import date, datetime, time, timedelta

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from api.models import Igazolas, IgazolasTipus, Osztaly, Profile

# Ilyen tagozat és évfolyam nincs az iskolában
TAGOZAT, EV = 'X', 0
DIAK, TANAR = 'apple.diak', 'apple.tanar'
NOTES = [
    # hány hete, kezdés, vége, típus, indok, állapot, tanári megjegyzés
    (1, '07:30', '09:10', 'Közlekedés', 'Kimaradt a villamos.', 'Függőben', None),
    (1, '11:15', '14:10', 'Családi Okok', 'Családi program.', 'Hiánypótlásra visszaküldve', 'Kérek egy aláírt papírt.'),
    (2, '08:25', '11:05', 'Verseny', 'Kerületi matekverseny.', 'Elfogadva', None),
    (3, '14:20', '16:00', 'Egyéb', 'Elaludtam.', 'Elutasítva', None),
]


class Command(BaseCommand):
    help = 'Létrehozza vagy visszaállítja az Apple ellenőreinek próbafiókjait. --torol: eltávolítja őket.'

    def add_arguments(self, parser):
        parser.add_argument('--torol', action='store_true')

    @transaction.atomic
    def handle(self, *args, **options):
        school_class = Osztaly.objects.filter(tagozat=TAGOZAT, kezdes_eve=EV).first()
        members = {DIAK, TANAR}
        if school_class:
            people = [*school_class.tanulok.all(), *school_class.osztalyfonokok.all()]
            if any(u.username not in members for u in people):
                raise CommandError('A próbaosztályban más is van, előbb őt kell kivenni belőle.')
        if options['torol']:
            User.objects.filter(username__in=members).delete()
            if school_class:
                school_class.delete()
            self.stdout.write('A próbafiókok és a próbaosztály törölve.')
            return

        password = secrets.token_urlsafe(12)
        school_class = school_class or Osztaly.objects.create(tagozat=TAGOZAT, kezdes_eve=EV)
        # E-mail-cím nélkül, hogy értesítés se menjen sehova
        student = self.person(DIAK, 'Minta', 'Anna', password)
        teacher = self.person(TANAR, 'Példa', 'Judit', password)
        school_class.tanulok.set([student])
        school_class.osztalyfonokok.set([teacher])

        profile = student.profile
        Igazolas.objects.filter(profile=profile).delete()
        today = date.today()
        monday = today - timedelta(days=today.weekday())
        types = {t.nev: t for t in IgazolasTipus.objects.all()}
        if not types:
            raise CommandError('Nincs egyetlen igazolástípus sem.')
        for i, (weeks, start, end, kind, reason, state, comment) in enumerate(NOTES):
            day = monday - timedelta(weeks=weeks) + timedelta(days=i)
            at = [datetime.combine(day, time.fromisoformat(t)) for t in (start, end)]
            Igazolas.objects.create(
                profile=profile, tipus=types.get(kind) or next(iter(types.values())), eleje=at[0], vege=at[1],
                megjegyzes_diak=reason, allapot=state, megjegyzes_tanar=comment)
        self.stdout.write(f'Diák: {DIAK}\nOsztályfőnök: {TANAR}\nKözös jelszó (csak most látszik): {password}')

    def person(self, username, last, first, password):
        user, _ = User.objects.update_or_create(username=username, defaults={
            'last_name': last, 'first_name': first, 'email': '', 'is_active': True, 'is_staff': False, 'is_superuser': False})
        user.set_password(password)
        user.save()
        Profile.objects.get_or_create(user=user)
        return user
