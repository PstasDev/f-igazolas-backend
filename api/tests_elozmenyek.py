from datetime import datetime, timedelta

from django.contrib.auth.models import User
from django.test import TestCase

from .elozmenyek import vegrehajto
from .jwt_utils import generate_jwt_token
from .models import Igazolas, IgazolasEsemeny, IgazolasTipus, Osztaly, Profile


class ElozmenyTests(TestCase):
    def setUp(self):
        self.diak = self.user('diak', 'Luca')
        self.tanar = self.user('tanar', 'Judit')
        self.masik = self.user('masik', 'Anna')
        self.masik_tanar = self.user('masiktanar', 'Pál')
        self.admin = self.user('admin', 'Dóra', is_superuser=True)
        osztaly = Osztaly.objects.create(tagozat='C', kezdes_eve=25)
        osztaly.tanulok.add(self.diak, self.masik)
        osztaly.osztalyfonokok.add(self.tanar)
        Osztaly.objects.create(tagozat='A', kezdes_eve=25).osztalyfonokok.add(self.masik_tanar)
        self.orvosi = IgazolasTipus.objects.create(nev='Orvosi Igazolás')
        self.egyeb = IgazolasTipus.objects.create(nev='Családi Okok')
        IgazolasEsemeny.objects.all().delete()

    def user(self, username, first_name, **extra):
        user = User.objects.create_user(username, f'{username}@example.test', 'jelszo-1', first_name=first_name, last_name='Teszt', **extra)
        Profile.objects.get_or_create(user=user)
        return user

    def call(self, user, method, path, data=None):
        return getattr(self.client, method)(
            f'/api{path}', data=data, content_type='application/json',
            headers={'Authorization': f'Bearer {generate_jwt_token(user)}'},
        )

    def create(self):
        r = self.call(self.diak, 'post', '/igazolas', {
            'eleje': '2026-12-17T11:15', 'vege': '2026-12-17T14:10', 'tipus': self.orvosi.id, 'megjegyzes_diak': 'Vizsgálat'})
        self.assertEqual(r.status_code, 201)
        return r.json()['id']

    def decide(self, id, action, **extra):
        r = self.call(self.tanar, 'post', f'/igazolas/{id}/quick-action', {'action': action, **extra})
        self.assertEqual(r.status_code, 200)

    def history(self, id, user=None):
        r = self.call(user or self.diak, 'get', f'/igazolas/{id}/elozmenyek')
        self.assertEqual(r.status_code, 200)
        return r.json()

    def test_full_cycle(self):
        id = self.create()
        self.decide(id, 'Hiánypótlásra visszaküldve', megjegyzes_tanar='Kérek fotót')
        r = self.call(self.diak, 'put', f'/igazolas/{id}', {
            'tipus': self.egyeb.id, 'eleje': '2026-12-17T12:20', 'vege': '2026-12-17T14:10', 'megjegyzes_diak': 'Vizsgálat'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.call(self.diak, 'post', f'/igazolas/{id}/resubmit').status_code, 200)
        self.decide(id, 'Elfogadva')
        events = self.history(id)
        self.assertEqual([e['esemeny'] for e in events], ['beadva', 'visszakuldve', 'modositva', 'ujrakuldve', 'elfogadva'])
        self.assertTrue(all(e['idopont'] for e in events))
        self.assertEqual([e['vegrehajto'] for e in events], ['Teszt Luca', 'Teszt Judit', 'Teszt Luca', 'Teszt Luca', 'Teszt Judit'])
        self.assertEqual(events[1]['megjegyzes'], 'Kérek fotót')
        self.assertEqual(set(events[2]['valtozasok']), {'ido', 'tipus'})
        self.assertEqual(events[2]['valtozasok']['tipus'], ['Orvosi Igazolás', 'Családi Okok'])
        self.assertEqual(events[2]['valtozasok']['ido'][0]['eleje'], '2026-12-17T11:15')
        self.assertEqual(self.history(id, self.tanar), events)

    def test_only_student_and_own_teacher(self):
        id = self.create()
        for user in (self.masik, self.masik_tanar, self.admin):
            self.assertEqual(self.call(user, 'get', f'/igazolas/{id}/elozmenyek').status_code, 404, user.username)

    def test_bulk_decision_logs_each(self):
        ids = [self.create(), self.create()]
        self.call(self.tanar, 'post', '/igazolas/quick-action/bulk', {'action': 'Elutasítva', 'ids': ids})
        for id in ids:
            self.assertEqual([e['esemeny'] for e in self.history(id)], ['beadva', 'elutasitva'])

    def test_unchanged_save_is_silent(self):
        id = self.create()
        self.call(self.diak, 'put', f'/igazolas/{id}', {
            'eleje': '2026-12-17T11:15:00', 'vege': '2026-12-17T14:10:00', 'megjegyzes_diak': 'Vizsgálat'})
        self.assertEqual(len(self.history(id)), 1)

    def test_withdraw_and_comment(self):
        id = self.create()
        self.call(self.tanar, 'put', f'/igazolas/{id}/teacher-comment', {'megjegyzes_tanar': 'Rendben lesz'})
        self.call(self.diak, 'post', f'/igazolas/{id}/undo')
        self.assertEqual([e['esemeny'] for e in self.history(id)], ['beadva', 'megjegyzes', 'visszavonva'])

    def test_older_note_has_only_its_day(self):
        note = Igazolas.objects.get(id=self.create())
        note.esemenyek.all().delete()
        self.decide(note.id, 'Elfogadva')
        first, second = self.history(note.id)
        self.assertEqual((first['esemeny'], first['idopont'], first['nap']), ('beadva', None, note.rogzites_datuma.isoformat()))
        self.assertEqual(second['esemeny'], 'elfogadva')

    def test_system_is_not_the_logged_in_teacher(self):
        id = self.create()
        with vegrehajto(self.tanar), vegrehajto(None):
            note = Igazolas.objects.get(id=id)
            note.vege += timedelta(minutes=45)
            note.save()
        self.assertEqual(self.history(id)[-1]['vegrehajto'], 'rendszer')

    def test_actor_does_not_leak_to_next_request(self):
        self.create()
        self.client.get('/api/igazolas-tipus')
        note = Igazolas.objects.create(
            profile=self.diak.profile, tipus=self.orvosi, eleje=datetime(2026, 12, 17, 8, 25), vege=datetime(2026, 12, 17, 9, 10))
        self.assertTrue(note.esemenyek.get().rendszer)
