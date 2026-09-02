from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.send",
]


class Command(BaseCommand):
    help = "Autoriza o renueva la cuenta de Gmail usada por la sincronizacion."

    def handle(self, *args, **options):
        try:
            from google_auth_oauthlib.flow import InstalledAppFlow
        except ImportError as error:
            raise CommandError(
                "Faltan dependencias de Gmail. Instale requirements.txt."
            ) from error

        credentials_file = Path(settings.GMAIL_CREDENTIALS_FILE)
        token_file = Path(settings.GMAIL_TOKEN_FILE)

        if not credentials_file.exists():
            raise CommandError(
                "Falta config/google_client_secret.json. Descargue el cliente "
                "OAuth de Google Cloud y guardelo en esa ruta."
            )

        self.stdout.write("Se abrira el navegador para autorizar Gmail.")
        credentials = InstalledAppFlow.from_client_secrets_file(
            credentials_file,
            SCOPES,
        ).run_local_server(port=0)

        token_file.parent.mkdir(parents=True, exist_ok=True)
        token_file.write_text(credentials.to_json(), encoding="utf-8")
        self.stdout.write(self.style.SUCCESS("Autorizacion de Gmail guardada."))
