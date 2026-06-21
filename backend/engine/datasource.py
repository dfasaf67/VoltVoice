"""DataSource-Schnittstelle (B34) — Mockup jetzt, Live-System später per Config.

Der Datenkontrakt bleibt models.py. Module lesen Stammdaten über get_datasource()
statt direkt über die JSON-Dateien, damit das integrierte Gesamtsystem eine
LiveDataSource (echte BDEW/MaLuIdent-Schnittstelle) OHNE Code-Änderung einsetzen kann:

    DATASOURCE=live   -> LiveDataSource (vom Gesamtsystem implementiert)
    (default / mock)  -> MockDataSource (engine.store / data/*.json)

So bleibt der einzige Swap-Punkt diese Datei + die Implementierung der LiveDataSource.
"""
from __future__ import annotations

import os
from typing import Optional, Protocol, runtime_checkable

from engine import store


@runtime_checkable
class DataSource(Protocol):
    """Lese-Schnittstelle auf die Stammdaten (Kontrakt = models.py)."""
    name: str

    def customers(self) -> list[dict]: ...
    def customer(self, customer_id: str) -> Optional[dict]: ...
    def malu_records(self) -> list[dict]: ...
    def find_malo(self, malo_id: str) -> Optional[dict]: ...
    def bdew_partners(self) -> list[dict]: ...
    def find_partner(self, bdew_code: str) -> Optional[dict]: ...


class MockDataSource:
    """Mockup-Quelle: synthetische data/*.json über engine.store (Hackathon/Demo)."""
    name = "mock"

    def customers(self) -> list[dict]:
        return store.get_customers()

    def customer(self, customer_id: str) -> Optional[dict]:
        return store.get_customer(customer_id)

    def malu_records(self) -> list[dict]:
        return store.get_malu()

    def find_malo(self, malo_id: str) -> Optional[dict]:
        for r in store.get_malu():
            if r.get("malo_id") == malo_id:
                return r
        return None

    def bdew_partners(self) -> list[dict]:
        return store.get_bdew()

    def find_partner(self, bdew_code: str) -> Optional[dict]:
        for p in store.get_bdew():
            if p.get("bdew_code") == bdew_code:
                return p
        return None


class LiveDataSource:
    """Platzhalter für die echte Schnittstelle des Gesamtsystems.

    Das integrierte System reicht hier die echten BDEW/MaLuIdent-Daten herein —
    gleiche Methodensignaturen, gleicher Datenkontrakt (models.py). Bis zur
    Implementierung bewusst inaktiv (klare Fehlermeldung statt stiller Fehlfunktion).
    """
    name = "live"

    def __init__(self, client=None):
        self._client = client  # vom Gesamtsystem injiziert (DB/API-Client)

    def _na(self):
        raise NotImplementedError(
            "LiveDataSource: echte BDEW/MaLuIdent-Schnittstelle im Gesamtsystem "
            "implementieren (gleiche Methoden wie MockDataSource)."
        )

    def customers(self) -> list[dict]: self._na()
    def customer(self, customer_id: str): self._na()
    def malu_records(self) -> list[dict]: self._na()
    def find_malo(self, malo_id: str): self._na()
    def bdew_partners(self) -> list[dict]: self._na()
    def find_partner(self, bdew_code: str): self._na()


_INSTANCE: Optional[DataSource] = None


def get_datasource() -> DataSource:
    """Singleton-Factory. DATASOURCE=live wählt die echte Quelle, sonst Mock."""
    global _INSTANCE
    if _INSTANCE is None:
        kind = os.getenv("DATASOURCE", "mock").lower()
        _INSTANCE = LiveDataSource() if kind == "live" else MockDataSource()
    return _INSTANCE


def set_datasource(ds: DataSource) -> None:
    """Erlaubt dem Gesamtsystem, die Quelle programmatisch zu setzen."""
    global _INSTANCE
    _INSTANCE = ds
