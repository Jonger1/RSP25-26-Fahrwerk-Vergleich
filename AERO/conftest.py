"""Macht das Paket `aerostudio` fuer pytest auffindbar.

Ohne diese Datei laufen die Tests nur, wenn man pytest aus dem Ordner AERO
heraus startet. Mit ihr gehen sie aus dem Projektwurzelverzeichnis genauso -
und damit auch in jeder spaeteren automatischen Pruefung.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))


import json
from datetime import date, timedelta

import pytest


@pytest.fixture(scope="session")
def _testschluessel():
    """Ein Schluesselpaar nur fuer die Tests - der echte private Schluessel
    liegt beim Lizenzgeber und nie im Repository."""
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    from aerostudio import lizenz

    pem, _hex = lizenz.schluesselpaar()
    return pem, load_pem_private_key(pem, password=None).public_key()


@pytest.fixture(autouse=True)
def gueltige_lizenz(monkeypatch, tmp_path_factory, _testschluessel):
    """Jeder Test laeuft mit einer gueltigen Lizenz, sonst verweigern die
    Kommandozeilen den Dienst. test_lizenz.py prueft die Sperre selbst."""
    from aerostudio import lizenz

    pem, oeffentlich = _testschluessel
    monkeypatch.setattr(lizenz, "_oeffentlicher_schluessel", lambda: oeffentlich)
    text = json.dumps(lizenz.ausstellen("Testlauf", date.today() + timedelta(days=365), pem))
    monkeypatch.setenv("AEROSTUDIO_LIZENZ", text)
    monkeypatch.setenv("AEROSTUDIO_LIZENZ_STAND",
                       str(tmp_path_factory.mktemp("lizenz") / "stand"))
    return pem
