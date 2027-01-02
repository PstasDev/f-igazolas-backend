import unicodedata

from django.db import migrations, models


def orvosi_igazolas_kep_nelkul(apps, schema_editor):
    IgazolasTipus = apps.get_model('api', 'IgazolasTipus')
    for tipus in IgazolasTipus.objects.all().only('id', 'nev'):
        name = unicodedata.normalize('NFKD', tipus.nev)
        name = ''.join(c for c in name if not unicodedata.combining(c)).casefold().strip()
        if name == 'orvosi igazolas':
            tipus.kep_tiltva = True
            tipus.save(update_fields=['kep_tiltva'])


class Migration(migrations.Migration):

    dependencies = [
        ('api', '0036_mulasztas_elrejtve'),
    ]

    operations = [
        migrations.AddField(
            model_name='igazolastipus',
            name='kep_tiltva',
            field=models.BooleanField(
                default=False,
                help_text='Ehhez a típushoz a diák nem csatolhat képet. A korábban feltöltött képek megmaradnak.',
                verbose_name='Kép csatolása tiltva',
            ),
        ),
        migrations.RunPython(orvosi_igazolas_kep_nelkul, migrations.RunPython.noop),
    ]
