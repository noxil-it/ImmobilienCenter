from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Alle Einstellungen kommen aus der Umgebung bzw. aus .env (siehe .env.example)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    log_level: str = "INFO"
    database_url: str
    # Schlüssel für die Kennwörter der Speicherorte (mindestens 32 Zeichen, nur in .env)
    settings_key: str = ""

    # Ablage für hochgeladene Dokumente und erzeugte Abrechnungen (Pfad im Container)
    upload_dir: str = "/data/uploads"
    upload_max_mb: int = 100
    request_max_mb: int = 20  # Anfragen ohne Datei (Formulare, JSON)
    upload_request_max_mb: int = 512  # ganze Anfrage, auch bei mehreren Dateien auf einmal

    # Anmeldung
    admin_username: str = "admin"
    admin_password: str = ""  # nur für die Erstanlage; danach ohne Wirkung
    password_min_length: int = 10
    session_hours: int = 12  # so lange nach der Anmeldung endet die Sitzung, auch wenn sie genutzt wird
    # Die Anwendung steht hinter einem Reverse-Proxy mit HTTPS: Cookies gehen nur über HTTPS, Aufrufe über HTTP
    # leitet sie um. Nur ohne HTTPS (Entwicklung, Test im eigenen Netz) ausschalten.
    https: bool = True
    csp_enabled: bool = True
    hsts_max_age: int = 31536000  # Sekunden, für die sich Browser „nur noch HTTPS“ merken; 0: nicht senden
    login_max_failures: int = 5  # Fehlversuche je Name und Adresse bis zur Sperre
    login_name_failures: int = 50  # Fehlversuche je Name über alle Adressen (verteiltes Raten); 0: nicht zählen
    login_lock_minutes: int = 5
    login_address_failures: int = 20  # Fehlversuche je Minute und Adresse; 0: nicht zählen

    # Speicherorte: nur verschlüsselte Verbindungen zu den Dateiservern (SMB 3). Ohne das signiert, nicht verschlüsselt
    smb_encrypt: bool = False

    # Änderungsprotokoll
    audit_keep_days: int = 730  # ältere Zeilen werden gelöscht; 0: nie löschen

    # Indexer
    ocr_enabled: bool = True
    ocr_langs: str = "deu+eng"
    ocr_max_pages: int = 40  # so viele Seiten eines Scans bekommen Texterkennung; der Rest bleibt ohne Text
    index_max_mb: int = 200  # größere Dateien werden aufgeführt, aber nicht gelesen
    index_batch: int = 20  # so viele Dateien je Durchlauf, bevor wieder nach fälligen Abgleichen gesehen wird
    index_idle_seconds: int = 10
    parse_timeout_s: int = 300


@lru_cache
def get_settings() -> Settings:
    return Settings()
