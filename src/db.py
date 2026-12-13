"""SQLite-forbindelser. Hvert område har sin egen databasefil:
fundament.db (brugere og roller) og loyalitet.db (kunder i kundeklubben, klip, gavekort, samtykke).
"""
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

DK = ZoneInfo("Europe/Copenhagen")


def nu() -> datetime:
    return datetime.now(timezone.utc)


def iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec="seconds")


def nu_iso() -> str:
    return iso(nu())


def plus_maaneder(t: datetime, maaneder: int) -> datetime:
    aar, md = divmod(t.month - 1 + maaneder, 12)
    aar += t.year
    md += 1
    dag = min(t.day, [31, 29 if aar % 4 == 0 and (aar % 100 or aar % 400 == 0) else 28,
                      31, 30, 31, 30, 31, 31, 30, 31, 30, 31][md - 1])
    return t.replace(year=aar, month=md, day=dag)


def dansk_tid(v: str | None, kun_dato: bool = False) -> str:
    if not v:
        return ""
    t = datetime.fromisoformat(v).astimezone(DK)
    return t.strftime("%d-%m-%Y") if kun_dato else t.strftime("%d-%m-%Y %H:%M")


class Database:
    def __init__(self, sti: Path, skema: str):
        self.sti = sti
        sti.parent.mkdir(parents=True, exist_ok=True)
        with self.forbindelse() as c:
            c.executescript(skema)

    @contextmanager
    def forbindelse(self):
        c = sqlite3.connect(self.sti, timeout=10, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        c.execute("PRAGMA journal_mode = WAL")
        try:
            yield c
        finally:
            c.close()

    @contextmanager
    def transaktion(self):
        """BEGIN IMMEDIATE låser databasen for skrivning, så to ekspeditioner ikke kan indløse samme gavekort."""
        with self.forbindelse() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                yield c
                c.execute("COMMIT")
            except Exception:
                c.execute("ROLLBACK")
                raise


__all__ = ["Database", "nu", "iso", "nu_iso", "plus_maaneder", "dansk_tid", "timedelta"]
