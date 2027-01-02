import os
import tempfile

from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.db import transaction
from django.test import TransactionTestCase, override_settings

from .models import Igazolas, IgazolasTipus, Profile


class KepekTests(TransactionTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        media = override_settings(MEDIA_ROOT=folder.name)
        media.enable()
        self.addCleanup(media.disable)
        self.user = User.objects.create_user('diak')
        self.tipus = IgazolasTipus.objects.create(nev='Teszt')
        self.profile = Profile.objects.create(user=self.user)

    def note(self):
        note = Igazolas(profile=self.profile, tipus=self.tipus, eleje='2026-12-01T08:00', vege='2026-12-01T09:00')
        note.image.save('papir.jpg', ContentFile(b'kep'))
        return note, note.image.path

    def test_a_kep_az_igazolassal_es_a_diakkal_is_torlodik(self):
        note, first = self.note()
        _, second = self.note()
        note.delete()
        self.assertFalse(os.path.exists(first))
        self.assertTrue(os.path.exists(second))
        self.user.delete()
        self.assertFalse(os.path.exists(second))

    def test_visszagorgetesnel_a_kep_megmarad(self):
        note, path = self.note()
        with self.assertRaises(RuntimeError), transaction.atomic():
            note.delete()
            raise RuntimeError
        self.assertTrue(os.path.exists(path))
