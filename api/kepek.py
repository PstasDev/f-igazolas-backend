"""Ha egy igazolás törlődik (önállóan vagy a diákkal együtt), a csatolt kép fájlja se maradjon a szerveren.

A Django magától csak a rekordot törli. A fájl a tranzakció lezárása után törlődik, így visszagörgetésnél megmarad.
"""
import logging

from django.db import transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver

from .models import Igazolas

logger = logging.getLogger(__name__)


@receiver(post_delete, sender=Igazolas, dispatch_uid='kepek_torlese')
def _delete_image(instance, using, **kwargs):
    if not instance.image:
        return
    storage, name = instance.image.storage, instance.image.name

    def remove():
        try:
            storage.delete(name)
        except OSError as e:
            logger.error('Egy törölt igazolás képe a szerveren maradt: %s', type(e).__name__)

    transaction.on_commit(remove, using=using)
