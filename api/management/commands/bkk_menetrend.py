from django.core.management.base import BaseCommand

from api.bkk_menetrend import refresh


class Command(BaseCommand):
    help = 'Frissíti a BKK közzétett menetrendjének kivonatát. Naponta magától is lefut.'

    def handle(self, *args, **options):
        self.stdout.write(refresh())
