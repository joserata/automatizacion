from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/drive"]

CONFIG_DIR = Path(__file__).resolve().parent / "config"
CLIENT_SECRET = CONFIG_DIR / "google_client_secret.json"
TOKEN_PATH = CONFIG_DIR / "google_drive_token.json"


def main():
    if not CLIENT_SECRET.exists():
        raise SystemExit(f"No se encontró {CLIENT_SECRET}")

    if TOKEN_PATH.exists():
        TOKEN_PATH.unlink()
        print(f"Token anterior eliminado: {TOKEN_PATH.name}")

    flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET), SCOPES)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")

    TOKEN_PATH.write_text(creds.to_json(), encoding="utf-8")
    print(f"Token guardado en {TOKEN_PATH}")
    print("refresh_token presente:", bool(creds.refresh_token))


if __name__ == "__main__":
    main()