"""Initialisiert das PostgreSQL-Schema (idempotent). Start: python -m scripts.init_db"""
from __future__ import annotations

from app.config import get_settings
from app.db import create_db_engine, init_db


def main() -> None:
    settings = get_settings()
    if not settings.database_url:
        raise SystemExit("DATABASE_URL ist nicht gesetzt.")
    engine = create_db_engine(settings.database_url, echo=settings.db_echo)
    try:
        init_db(engine)
        print("PostgreSQL-Tabellen erfolgreich initialisiert.")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
