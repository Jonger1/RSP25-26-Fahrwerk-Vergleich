"""
Lizenz mit Ablaufdatum: Signatur, Ablauf, Uhr, Sperre in Oberflaeche,
Server und Kommandozeile.
"""

import json
from datetime import date, timedelta

import pytest

from aerostudio import lizenz

HEUTE = date(2027, 3, 1)


def _text(pem, bis, inhaber="Max Muster") -> str:
    return json.dumps(lizenz.ausstellen(inhaber, bis, pem, ausgestellt=HEUTE))


def test_gueltig_bis_einschliesslich(gueltige_lizenz):
    t = _text(gueltige_lizenz, HEUTE)
    s = lizenz.pruefe_inhalt(t, heute=HEUTE)
    assert s.gueltig and s.inhaber == "Max Muster" and s.tage_rest == 0
    assert "heute letzter Tag" in s.kurztext()
    s = lizenz.pruefe_inhalt(t, heute=HEUTE + timedelta(days=1))
    assert not s.gueltig and "01.03.2027 abgelaufen" in s.grund


def test_veraendertes_datum_bricht_die_signatur(gueltige_lizenz):
    daten = json.loads(_text(gueltige_lizenz, HEUTE))
    daten["gueltig_bis"] = "2099-12-31"
    s = lizenz.pruefe_inhalt(json.dumps(daten), heute=HEUTE)
    assert not s.gueltig and "Signatur" in s.grund


def test_fremder_schluessel_wird_abgelehnt():
    fremd, _ = lizenz.schluesselpaar()
    s = lizenz.pruefe_inhalt(_text(fremd, HEUTE), heute=HEUTE)
    assert not s.gueltig and "Signatur" in s.grund


@pytest.mark.parametrize("text, grund", [
    ("kein json", "JSON"), ("[1, 2]", "JSON"), ('{"format": 99}', "Format"),
    ('{"format": 1, "signatur": "###"}', "Signatur"),
])
def test_kaputte_dateien(text, grund):
    s = lizenz.pruefe_inhalt(text, heute=HEUTE)
    assert not s.gueltig and grund in s.grund


def test_ohne_lizenz_gesperrt(monkeypatch, tmp_path):
    monkeypatch.delenv("AEROSTUDIO_LIZENZ")
    monkeypatch.setattr(lizenz, "PROGRAMMORDNER", tmp_path)
    monkeypatch.setattr(lizenz.Path, "home", lambda: tmp_path)
    s = lizenz.pruefe(HEUTE)
    assert not s.gueltig and "keine Lizenz" in s.grund


def test_lizenz_als_datei_und_die_neueste_gewinnt(monkeypatch, tmp_path, gueltige_lizenz):
    alt = tmp_path / "home" / ".aerostudio" / "lizenz.json"
    alt.parent.mkdir(parents=True)
    alt.write_text(_text(gueltige_lizenz, HEUTE - timedelta(days=10)))
    neu = tmp_path / "lizenz.json"
    neu.write_text(_text(gueltige_lizenz, HEUTE + timedelta(days=100), "Neu"))
    monkeypatch.delenv("AEROSTUDIO_LIZENZ")
    monkeypatch.setattr(lizenz, "PROGRAMMORDNER", tmp_path)
    monkeypatch.setattr(lizenz.Path, "home", lambda: tmp_path / "home")
    s = lizenz.pruefe(HEUTE)
    assert s.gueltig and s.inhaber == "Neu" and s.quelle == str(neu)
    # Ueber die Umgebungsvariable als Pfad
    monkeypatch.setenv("AEROSTUDIO_LIZENZ", str(alt))
    monkeypatch.setattr(lizenz, "PROGRAMMORDNER", tmp_path / "leer")
    monkeypatch.setattr(lizenz.Path, "home", lambda: tmp_path / "leer")
    assert "abgelaufen" in lizenz.pruefe(HEUTE).grund


def test_zurueckgestellte_uhr(monkeypatch, gueltige_lizenz):
    monkeypatch.setenv("AEROSTUDIO_LIZENZ", _text(gueltige_lizenz, HEUTE + timedelta(days=60)))
    assert lizenz.pruefe(HEUTE + timedelta(days=30)).gueltig
    # Ein Tag zurueck ist Toleranz (Zeitzonen), eine Woche nicht.
    assert lizenz.pruefe(HEUTE + timedelta(days=29)).gueltig
    s = lizenz.pruefe(HEUTE + timedelta(days=23))
    assert not s.gueltig and "Systemuhr" in s.grund


def test_vorwarnung(gueltige_lizenz):
    s = lizenz.pruefe_inhalt(_text(gueltige_lizenz, HEUTE + timedelta(days=5)), heute=HEUTE)
    assert s.laeuft_bald_ab and "noch 5 Tage" in s.kurztext()
    s = lizenz.pruefe_inhalt(_text(gueltige_lizenz, HEUTE + timedelta(days=40)), heute=HEUTE)
    assert not s.laeuft_bald_ab


def test_kommandozeile_ausstellen_und_pruefen(tmp_path, gueltige_lizenz, capsys):
    schluessel = tmp_path / "privat.key"
    schluessel.write_bytes(gueltige_lizenz)
    ziel = tmp_path / "l.json"
    assert lizenz.main(["ausstellen", "--inhaber", "Team", "--bis", "2099-01-01",
                        "--privat", str(schluessel), "--aus", str(ziel)]) == 0
    assert lizenz.main(["pruefen", str(ziel)]) == 0
    assert "Lizenz für Team, gültig bis 01.01.2099" in capsys.readouterr().out


def test_echter_oeffentlicher_schluessel_ist_lesbar():
    """Die Datei im Repository muss ein gueltiger Ed25519-Schluessel sein."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    roh = bytes.fromhex(lizenz.SCHLUESSELDATEI.read_text(encoding="ascii").split()[0])
    Ed25519PublicKey.from_public_bytes(roh)


def test_kein_privater_schluessel_im_repository():
    wurzel = lizenz.PROGRAMMORDNER.parent
    for datei in wurzel.rglob("*"):
        if ".git" in datei.parts or ".venv" in datei.parts or not datei.is_file():
            continue
        if datei.suffix in (".py", ".key", ".pem", ".txt", ".json", ".yaml", ".md"):
            # Zusammengesetzt, damit diese Zeile sich nicht selbst findet.
            assert "-----BEGIN " + "PRIVATE KEY" not in datei.read_text(errors="ignore"), datei


# ------------------------------------------------------ Sperre im Programm

def _ungueltig(monkeypatch, tmp_path):
    monkeypatch.delenv("AEROSTUDIO_LIZENZ")
    monkeypatch.setattr(lizenz, "PROGRAMMORDNER", tmp_path)
    monkeypatch.setattr(lizenz.Path, "home", lambda: tmp_path)


def test_oberflaeche_gesperrt(monkeypatch, tmp_path):
    from aerostudio.ui import app as UI

    offen = json.dumps(UI._seite().to_plotly_json(), default=str)
    assert "reiter" in offen and "gesperrt" not in offen
    _ungueltig(monkeypatch, tmp_path)
    zu = json.dumps(UI._seite().to_plotly_json(), default=str, ensure_ascii=False)
    assert "Aero Studio ist gesperrt" in zu and '"reiter"' not in zu


def test_server_nimmt_ohne_lizenz_nichts_an(monkeypatch, tmp_path):
    from aerostudio.ui import app as UI

    client = UI.app.server.test_client()
    anfrage = {"output": "x.children", "outputs": {"id": "x", "property": "children"},
               "inputs": [], "changedPropIds": []}
    offen = client.post("/_dash-update-component", json=anfrage)
    assert offen.status_code != 403
    _ungueltig(monkeypatch, tmp_path)
    zu = client.post("/_dash-update-component", json=anfrage)
    assert zu.status_code == 403 and "gesperrt" in zu.get_json()["fehler"]
    # Die Seite selbst wird weiter ausgeliefert - mit der Sperrseite darin.
    assert client.get("/").status_code == 200
    assert "gesperrt" in client.get("/_dash-layout").get_data(as_text=True)


def test_banner_kurz_vor_ablauf(monkeypatch, gueltige_lizenz):
    from aerostudio.ui import app as UI

    monkeypatch.setenv("AEROSTUDIO_LIZENZ",
                       _text(gueltige_lizenz, date.today() + timedelta(days=3)))
    seite = json.dumps(UI._seite().to_plotly_json(), default=str, ensure_ascii=False)
    assert "noch 3 Tage" in seite and "reiter" in seite


def test_kommandozeile_gesperrt(monkeypatch, tmp_path, capsys):
    from aerostudio.aero import doe

    _ungueltig(monkeypatch, tmp_path)
    with pytest.raises(SystemExit) as ende:
        doe.main(["--spec", "gibtsnicht.yaml"])
    assert ende.value.code == 3
    assert "gesperrt" in capsys.readouterr().err
