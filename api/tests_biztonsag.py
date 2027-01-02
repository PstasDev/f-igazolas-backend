import io

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase

from . import login_guard
from .models import Igazolas, IgazolasTipus, Osztaly, Profile


class BiztonsagTests(TestCase):
    def setUp(self):
        cache.clear()
        self.tipus = IgazolasTipus.objects.create(nev='Egyéb teszt')
        self.diak = User.objects.create_user('valodi', 'valodi@example.test', 'helyes-jelszo', last_name='Valódi', first_name='Vera')
        self.tanar = User.objects.create_user('tanar', 'tanar@example.test', 'tanar-jelszo')
        Profile.objects.create(user=self.diak)
        self.osztaly = Osztaly.objects.create(tagozat='A', kezdes_eve=25)
        self.osztaly.tanulok.add(self.diak)
        self.osztaly.osztalyfonokok.add(self.tanar)

    def login(self, username, password):
        return self.client.post('/api/login', {'username': username, 'password': password}, content_type='application/json')

    def run_command(self, *args):
        out = io.StringIO()
        call_command(*args, stdout=out)
        return out.getvalue()

    def test_sok_hibas_belepes_utan_varni_kell(self):
        for _ in range(login_guard.LIMIT):
            self.assertEqual(self.login('valodi', 'rossz').status_code, 401)
        self.assertEqual(self.login('valodi', 'helyes-jelszo').status_code, 429)
        self.assertEqual(self.login('tanar', 'tanar-jelszo').status_code, 200)

    def test_sikeres_belepes_nullazza_a_szamlalot(self):
        for _ in range(login_guard.LIMIT - 1):
            self.login('valodi', 'rossz')
        self.assertEqual(self.login('valodi', 'helyes-jelszo').status_code, 200)
        self.assertEqual(self.login('valodi', 'rossz').status_code, 401)
        self.assertEqual(self.login('valodi', 'helyes-jelszo').status_code, 200)

    def test_uj_diaknak_nincs_kitalalhato_jelszava(self):
        token = self.login('tanar', 'tanar-jelszo').json()['token']
        r = self.client.post('/api/diakjaim', [{'last_name': 'Új', 'first_name': 'Diák', 'email': 'uj.diak@example.test'}],
                             content_type='application/json', headers={'Authorization': f'Bearer {token}'})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()['created_count'], 1)
        self.assertFalse(User.objects.get(username='uj.diak').has_usable_password())

    def test_apple_probafiok_csak_a_mintat_latja(self):
        Igazolas.objects.create(profile=self.diak.profile, tipus=self.tipus, eleje='2026-12-01T08:00', vege='2026-12-01T09:00')
        out = self.run_command('apple_proba')
        out = self.run_command('apple_proba')  # újrafuttatva is ugyanaz a minta
        password = out.strip().rsplit(' ', 1)[1]
        for name in ('apple.diak', 'apple.tanar'):
            auth = {'Authorization': 'Bearer ' + self.login(name, password).json()['token']}
            path = '/api/igazolas?mode=cached' if name == 'apple.tanar' else '/api/igazolas/my?mode=cached'
            notes = self.client.get(path, headers=auth).json()
            self.assertEqual({n['profile']['user']['username'] for n in notes}, {'apple.diak'})
            self.assertEqual(len(notes), 4)
            people = self.client.get('/api/profiles', headers=auth).json()
            self.assertEqual({p['user']['username'] for p in people}, {'apple.diak'})
        self.run_command('apple_proba', '--torol')
        self.assertFalse(User.objects.filter(username__startswith='apple.').exists())
        self.assertEqual(Igazolas.objects.count(), 1)
