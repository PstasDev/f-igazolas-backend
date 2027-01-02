from datetime import date
from unittest.mock import Mock, patch

import requests
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings

from .jwt_utils import generate_jwt_token
from .models import Osztaly, Override, Profile, TanitasiSzunet

SZLG = {
    'first_day': '2026-09-01', 'last_day': '2027-06-18',
    'days_off': [
        {'name': 'Téli szünet', 'kind': 'break', 'starts_on': '2026-12-19', 'ends_on': '2027-01-03'},
        {'name': 'Pünkösdhétfő', 'kind': 'holiday', 'starts_on': '2027-05-17', 'ends_on': '2027-05-17'},
        {'name': 'Diáknapok', 'kind': 'no_lessons', 'starts_on': '2027-02-04', 'ends_on': '2027-02-05'},
    ],
    'digital_periods': [{'name': 'Érettségi hét', 'starts_on': '2027-05-03', 'ends_on': '2027-05-07'}],
    'extra_school_days': [{'date': '2026-11-21', 'name': 'Szalagavató', 'weekday': None}],
}


@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'tanevrend'}})
class TanevrendTests(TestCase):
    def setUp(self):
        cache.clear()
        self.diak = self.user('diak')
        self.admin = self.user('admin', is_superuser=True)
        self.osztaly = Osztaly.objects.create(tagozat='C', kezdes_eve=25)
        self.osztaly.tanulok.add(self.diak)
        self.masik = Osztaly.objects.create(tagozat='A', kezdes_eve=25)
        TanitasiSzunet.objects.create(type='teli', name='Tavalyi', from_date=date(2025, 12, 20), to_date=date(2026, 1, 4))
        self.helyi = TanitasiSzunet.objects.create(
            type='teli', name='Helyi téli', from_date=date(2026, 12, 21), to_date=date(2027, 1, 3))
        self.iskolai = Override.objects.create(date=date(2027, 3, 1), is_required=False, reason='Helyi')
        self.sajat = Override.objects.create(date=date(2027, 3, 2), is_required=False, class_id=self.osztaly, reason='Kirándulás')
        Override.objects.create(date=date(2027, 3, 3), is_required=False, class_id=self.masik)

    def user(self, username, **extra):
        user = User.objects.create_user(username, f'{username}@example.test', 'jelszo-1', **extra)
        Profile.objects.get_or_create(user=user)
        return user

    def call(self, user, method, path, data=None):
        return getattr(self.client, method)(
            f'/api{path}', data=data, content_type='application/json',
            headers={'Authorization': f'Bearer {generate_jwt_token(user)}'},
        )

    def rend(self, get, query=''):
        with patch('api.tanevrend.requests.get', get):
            valasz = self.call(self.diak, 'get', '/tanev_rendje' + query)
        self.assertEqual(valasz.status_code, 200)
        return valasz.json()

    def test_az_iskolai_napok_az_szlg_pluszbol_jonnek(self):
        get = Mock(return_value=Mock(json=Mock(return_value=SZLG)))
        rend = self.rend(get)
        self.assertEqual(
            [(s['type'], s['name'], s['from_date'], s['to_date']) for s in rend['tanitasi_szunetek']],
            [
                ('teli', 'Tavalyi', '2025-12-20', '2026-01-04'),
                ('teli', 'Téli szünet', '2026-12-19', '2027-01-03'),
                ('digitalis', 'Érettségi hét', '2027-05-03', '2027-05-07'),
                ('nyari', 'Nyári szünet', '2027-06-19', '2027-08-31'),
            ],
        )
        self.assertEqual(
            [(k['date'], k['is_required'], k['reason'], k['class_id']) for k in rend['overrides']],
            [
                ('2026-11-21', True, 'Szalagavató', None),
                ('2027-02-04', False, 'Diáknapok', None),
                ('2027-02-05', False, 'Diáknapok', None),
                ('2027-03-02', False, 'Kirándulás', self.osztaly.id),
                ('2027-05-17', False, 'Pünkösdhétfő', None),
            ],
        )
        sorok = rend['tanitasi_szunetek'] + rend['overrides']
        self.assertEqual([s['id'] > 0 for s in sorok], [s.get('name') == 'Tavalyi' or s.get('reason') == 'Kirándulás' for s in sorok])
        szurt = self.rend(get, '?from_date=2027-05-01&to_date=2027-05-31')
        self.assertEqual((len(szurt['tanitasi_szunetek']), len(szurt['overrides'])), (1, 1))
        get.assert_called_once()

    def test_kieseskor_az_utolso_valtozat_majd_a_helyi_tabla_el(self):
        hiba = Mock(side_effect=requests.ConnectionError)
        rend = self.rend(hiba)
        self.assertEqual([s['name'] for s in rend['tanitasi_szunetek']], ['Tavalyi', 'Helyi téli'])
        self.assertEqual([k['reason'] for k in rend['overrides']], ['Helyi', 'Kirándulás'])
        cache.delete('szlg_plusz_tanevrend_friss')
        jo = self.rend(Mock(return_value=Mock(json=Mock(return_value=SZLG))))
        cache.delete('szlg_plusz_tanevrend_friss')
        self.assertEqual(self.rend(hiba), jo)

    def test_az_iskolai_napok_itt_mar_nem_szerkeszthetok(self):
        nap = {'date': '2027-04-20', 'is_required': False}
        szunet = {'type': 'egyeb', 'from_date': '2027-04-20', 'to_date': '2027-04-20'}
        for method, path, data in (
            ('post', '/override/global', nap),
            ('put', f'/override/global/{self.iskolai.id}', nap),
            ('put', f'/override/global/{self.sajat.id}', {'class_id': None}),
            ('delete', f'/override/global/{self.iskolai.id}', None),
            ('post', '/tanitasi-szunet', szunet),
            ('put', f'/tanitasi-szunet/{self.helyi.id}', {'name': 'x'}),
            ('delete', f'/tanitasi-szunet/{self.helyi.id}', None),
        ):
            with self.subTest(method=method, path=path):
                valasz = self.call(self.admin, method, path, data)
                self.assertEqual(valasz.status_code, 400)
                self.assertIn('SZLG+', valasz.json()['detail'])
        self.assertEqual(self.call(self.admin, 'post', '/override/global', {**nap, 'class_id': self.masik.id}).status_code, 201)
        self.assertEqual(self.call(self.admin, 'delete', f'/override/global/{self.sajat.id}').status_code, 200)
