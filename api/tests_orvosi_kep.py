import importlib
import shutil
import tempfile

from django.apps import apps
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from .models import Igazolas, IgazolasTipus, Osztaly, Profile

MEDIA = tempfile.mkdtemp()
IDO = {'eleje': '2026-12-17T08:25', 'vege': '2026-12-17T09:10'}


@override_settings(MEDIA_ROOT=MEDIA)
class OrvosiKepTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.orvosi = IgazolasTipus.objects.create(nev='Orvosi Igazolás', kep_tiltva=True)
        self.egyeb = IgazolasTipus.objects.create(nev='Verseny teszt')
        diak = User.objects.create_user('diak', 'diak@example.test', 'jelszo')
        self.profile = Profile.objects.create(user=diak)
        Osztaly.objects.create(tagozat='A', kezdes_eve=25).tanulok.add(diak)
        token = self.client.post('/api/login', {'username': 'diak', 'password': 'jelszo'}, content_type='application/json').json()['token']
        self.auth = {'Authorization': f'Bearer {token}'}

    def note(self, tipus, **kw):
        return Igazolas.objects.create(profile=self.profile, tipus=tipus, eleje='2026-12-17T08:25', vege='2026-12-17T09:10', **kw)

    def upload(self, note):
        return self.client.post(f'/api/igazolas/{note.id}/image', {'image': SimpleUploadedFile('k.jpg', b'kep', 'image/jpeg')}, headers=self.auth)

    def edit(self, note, **data):
        return self.client.put(f'/api/igazolas/{note.id}', data, content_type='application/json', headers=self.auth)

    def test_orvosihoz_nem_tolthet_fel_kepet(self):
        note = self.note(self.orvosi)
        r = self.upload(note)
        self.assertEqual(r.status_code, 400)
        self.assertIn('eKrétán', r.json()['detail'])
        note.refresh_from_db()
        self.assertFalse(note.image)
        self.assertEqual(self.upload(self.note(self.egyeb)).status_code, 200)

    def test_orvosi_beadhato_de_link_nelkul(self):
        post = lambda **kw: self.client.post(  # noqa: E731
            '/api/igazolas', {**IDO, 'tipus': self.orvosi.id, **kw}, content_type='application/json', headers=self.auth)
        self.assertEqual(post().status_code, 201)
        self.assertEqual(post(imgDriveURL='https://example.test/kep').status_code, 400)

    def test_regi_kep_megmarad_es_nem_cserelheto(self):
        note = self.note(self.orvosi, image='igazolas_images/regi.jpg', imgDriveURL='https://example.test/regi')
        self.assertEqual(self.upload(note).status_code, 400)
        self.assertEqual(self.edit(note, tipus=self.orvosi.id, megjegyzes_diak='Javítva').status_code, 200)
        self.assertEqual(self.edit(note, imgDriveURL='https://example.test/regi').status_code, 200)
        self.assertEqual(self.edit(note, imgDriveURL='https://example.test/uj').status_code, 400)
        note.refresh_from_db()
        self.assertEqual(note.image.name, 'igazolas_images/regi.jpg')

    def test_keppel_nem_irhato_at_orvosira(self):
        self.assertEqual(self.edit(self.note(self.egyeb, image='igazolas_images/a.jpg'), tipus=self.orvosi.id).status_code, 400)
        self.assertEqual(self.edit(self.note(self.egyeb), tipus=self.orvosi.id).status_code, 200)

    def test_a_tipuslista_jelzi_a_tiltast(self):
        for path in ('/api/igazolas-tipus', '/api/igazolas-tipus/most-used'):
            self.note(self.orvosi)
            rows = {t['nev']: t['kep_tiltva'] for t in self.client.get(path, headers=self.auth).json()}
            self.assertTrue(rows['Orvosi Igazolás'], path)
        self.assertFalse(rows.get('Verseny teszt', False))

    def test_a_migracio_csak_az_orvosi_igazolast_tiltja(self):
        IgazolasTipus.objects.update(kep_tiltva=False)
        importlib.import_module('api.migrations.0037_igazolastipus_kep_tiltva').orvosi_igazolas_kep_nelkul(apps, None)
        self.assertEqual(list(IgazolasTipus.objects.filter(kep_tiltva=True)), [self.orvosi])
