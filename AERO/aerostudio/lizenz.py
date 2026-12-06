"""
Lizenz mit Ablaufdatum.

Eine Lizenz ist eine kleine JSON-Datei mit Inhaber und Ablaufdatum, signiert
mit Ed25519. Der oeffentliche Schluessel steht in `lizenz_schluessel.pub`
neben dieser Datei und ist Teil des Programms; der private Schluessel liegt
NUR beim Lizenzgeber. Wer ihn nicht hat, kann keine gueltige Lizenz
erzeugen - eine geaenderte Jahreszahl in der Datei macht die Signatur
ungueltig.

Ohne gueltige Lizenz ist das Werkzeug gesperrt: Die Oberflaeche zeigt nur
eine Sperrseite, der Server nimmt keine Rechenauftraege an, und die
Kommandozeilen verweigern den Dienst.

**Was das schuetzt und was nicht:** Das Repository ist oeffentlich und das
Programm ist Python-Quelltext. Wer Python kann, kann die Pruefung lokal
herausnehmen. Die Lizenz haelt also normale Nutzer an das Ablaufdatum, aber
keinen entschlossenen Programmierer. Wirklich durchsetzen laesst sie sich
nur in der gehosteten Web-Version, denn dort kommt niemand an den Code.

Wo die Lizenz gesucht wird, in dieser Reihenfolge:

1. Umgebungsvariable AEROSTUDIO_LIZENZ - entweder der Pfad zur Datei oder
   der JSON-Inhalt selbst (so setzt man sie beim Hosting als Geheimnis).
2. `lizenz.json` im Programmordner (AERO/), von Git ignoriert.
3. `~/.aerostudio/lizenz.json` im Benutzerordner.

Lizenzen ausstellen (nur mit dem privaten Schluessel):

    python -m aerostudio.lizenz ausstellen --inhaber "Max Muster" \\
        --bis 2027-09-30 --privat lizenz_privat.key --aus lizenz.json
    python -m aerostudio.lizenz pruefen lizenz.json
    python -m aerostudio.lizenz schluessel --privat lizenz_privat.key

Der letzte Befehl erzeugt ein NEUES Schluesselpaar und ersetzt den
oeffentlichen Schluessel im Programm. Danach sind alle alten Lizenzen
ungueltig - gedacht fuer den Fall, dass der private Schluessel verloren
oder in falsche Haende geraten ist.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

FORMAT = 1
SCHLUESSELDATEI = Path(__file__).with_name("lizenz_schluessel.pub")
PROGRAMMORDNER = Path(__file__).resolve().parents[1]
DATEINAME = "lizenz.json"

# So viele Tage vor dem Ablauf erscheint ein Hinweis.
VORWARNUNG_TAGE = 14
# Um so viele Tage darf die Uhr hinter dem zuletzt gesehenen Datum liegen,
# bevor die Lizenz als manipuliert gilt (Zeitzonen, Reisen).
UHR_TOLERANZ_TAGE = 1


@dataclass
class Status:
    """Ergebnis einer Lizenzpruefung."""

    gueltig: bool
    grund: str
    inhaber: str | None = None
    gueltig_bis: date | None = None
    quelle: str | None = None
    heute: date | None = None

    @property
    def tage_rest(self) -> int | None:
        if self.gueltig_bis is None or self.heute is None:
            return None
        return (self.gueltig_bis - self.heute).days

    @property
    def laeuft_bald_ab(self) -> bool:
        rest = self.tage_rest
        return self.gueltig and rest is not None and rest < VORWARNUNG_TAGE

    def kurztext(self) -> str:
        if not self.gueltig:
            return f"Lizenz ungültig: {self.grund}"
        rest = self.tage_rest
        tage = "heute letzter Tag" if rest == 0 else (
            "noch 1 Tag" if rest == 1 else f"noch {rest} Tage")
        return (f"Lizenz für {self.inhaber}, gültig bis "
                f"{self.gueltig_bis:%d.%m.%Y} ({tage})")


# ---------------------------------------------------------------- Signatur

def _nutzdaten(lizenz: dict) -> bytes:
    """Der signierte Teil: alles ausser der Signatur, in fester Form."""
    teile = {k: v for k, v in lizenz.items() if k != "signatur"}
    return json.dumps(teile, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def _oeffentlicher_schluessel():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    roh = bytes.fromhex(SCHLUESSELDATEI.read_text(encoding="ascii").split()[0])
    return Ed25519PublicKey.from_public_bytes(roh)


def _privater_schluessel(pem: bytes):
    from cryptography.hazmat.primitives import serialization

    return serialization.load_pem_private_key(pem, password=None)


def schluesselpaar() -> tuple[bytes, str]:
    """Neues Schluesselpaar: (privater Schluessel als PEM, oeffentlicher als Hex)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    privat = Ed25519PrivateKey.generate()
    pem = privat.private_bytes(serialization.Encoding.PEM,
                               serialization.PrivateFormat.PKCS8,
                               serialization.NoEncryption())
    oeffentlich = privat.public_key().public_bytes(serialization.Encoding.Raw,
                                                   serialization.PublicFormat.Raw)
    return pem, oeffentlich.hex()


def ausstellen(inhaber: str, gueltig_bis: date, privat_pem: bytes,
               ausgestellt: date | None = None, hinweis: str = "") -> dict:
    """Eine signierte Lizenz. Das Ablaufdatum zaehlt einschliesslich."""
    inhaber = (inhaber or "").strip()
    if not inhaber:
        raise ValueError("Eine Lizenz braucht einen Inhaber.")
    lizenz = {"format": FORMAT, "programm": "Aero Studio", "inhaber": inhaber,
              "ausgestellt": (ausgestellt or date.today()).isoformat(),
              "gueltig_bis": gueltig_bis.isoformat()}
    if hinweis:
        lizenz["hinweis"] = hinweis
    signatur = _privater_schluessel(privat_pem).sign(_nutzdaten(lizenz))
    lizenz["signatur"] = base64.b64encode(signatur).decode("ascii")
    return lizenz


# ------------------------------------------------------------------ Pruefung

def _quellen() -> list[tuple[str, str]]:
    """(Beschreibung, Inhalt) jeder gefundenen Lizenz, in Suchreihenfolge."""
    gefunden = []
    umgebung = os.environ.get("AEROSTUDIO_LIZENZ", "").strip()
    if umgebung:
        if umgebung.startswith("{"):
            gefunden.append(("Umgebungsvariable AEROSTUDIO_LIZENZ", umgebung))
        else:
            pfad = Path(umgebung).expanduser()
            if pfad.is_file():
                gefunden.append((str(pfad), pfad.read_text(encoding="utf-8")))
    for pfad in (PROGRAMMORDNER / DATEINAME,
                 Path.home() / ".aerostudio" / DATEINAME):
        if pfad.is_file():
            gefunden.append((str(pfad), pfad.read_text(encoding="utf-8")))
    return gefunden


def pruefe_inhalt(text: str, heute: date | None = None,
                  quelle: str | None = None) -> Status:
    """Prueft eine Lizenz aus ihrem Text, ohne Uhrabgleich."""
    from cryptography.exceptions import InvalidSignature

    heute = heute or date.today()
    try:
        lizenz = json.loads(text)
        if not isinstance(lizenz, dict):
            raise ValueError
    except ValueError:
        return Status(False, "Die Lizenzdatei ist kein gültiges JSON.",
                      quelle=quelle, heute=heute)
    if lizenz.get("format") != FORMAT or "signatur" not in lizenz:
        return Status(False, "Die Lizenzdatei hat ein unbekanntes Format.",
                      quelle=quelle, heute=heute)
    try:
        signatur = base64.b64decode(lizenz["signatur"], validate=True)
        _oeffentlicher_schluessel().verify(signatur, _nutzdaten(lizenz))
    except (InvalidSignature, ValueError, TypeError):
        return Status(False, "Die Signatur stimmt nicht - die Lizenz ist "
                             "verändert oder nicht für dieses Programm "
                             "ausgestellt.", quelle=quelle, heute=heute)
    inhaber = str(lizenz.get("inhaber", ""))
    try:
        bis = date.fromisoformat(str(lizenz["gueltig_bis"]))
    except (KeyError, ValueError):
        return Status(False, "Die Lizenz hat kein lesbares Ablaufdatum.",
                      inhaber=inhaber, quelle=quelle, heute=heute)
    if heute > bis:
        return Status(False, f"Die Lizenz ist am {bis:%d.%m.%Y} abgelaufen.",
                      inhaber=inhaber, gueltig_bis=bis, quelle=quelle,
                      heute=heute)
    return Status(True, "gültig", inhaber=inhaber, gueltig_bis=bis,
                  quelle=quelle, heute=heute)


def _standdatei() -> Path:
    eigen = os.environ.get("AEROSTUDIO_LIZENZ_STAND", "").strip()
    return Path(eigen) if eigen else Path.home() / ".aerostudio" / "lizenz_stand"


def _uhr_abgleichen(heute: date) -> str | None:
    """Merkt sich das spaeteste gesehene Datum. Liegt die Uhr deutlich davor,
    wurde sie zurueckgestellt - dann gibt es einen Grund zurueck.

    Laesst sich die Datei nicht schreiben (schreibgeschuetzter Server), wird
    der Abgleich still uebersprungen; die Signatur bleibt die eigentliche
    Pruefung.
    """
    datei = _standdatei()
    zuletzt = None
    try:
        zuletzt = date.fromisoformat(datei.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        pass
    if zuletzt is not None and (zuletzt - heute).days > UHR_TOLERANZ_TAGE:
        return (f"Die Systemuhr steht auf dem {heute:%d.%m.%Y}, das Programm "
                f"lief aber schon am {zuletzt:%d.%m.%Y}. Bitte Datum und "
                f"Uhrzeit des Rechners richtig stellen.")
    if zuletzt is None or heute > zuletzt:
        try:
            datei.parent.mkdir(parents=True, exist_ok=True)
            datei.write_text(heute.isoformat(), encoding="ascii")
        except OSError:
            pass
    return None


def pruefe(heute: date | None = None) -> Status:
    """Sucht die Lizenz und prueft sie samt Uhrabgleich.

    Liegen mehrere Lizenzen herum, zaehlt die erste gueltige - eine alte,
    abgelaufene Datei im Benutzerordner soll eine neue im Programmordner
    nicht verdecken.
    """
    heute = heute or date.today()
    try:
        import cryptography  # noqa: F401
    except ImportError:
        return Status(False, "Das Paket 'cryptography' fehlt, ohne das sich "
                             "die Lizenz nicht prüfen lässt. Aero Studio über "
                             "'Aero Studio.bat' neu starten - der Starter "
                             "installiert es nach.", heute=heute)
    quellen = _quellen()
    if not quellen:
        return Status(False, "Es ist keine Lizenz hinterlegt.", heute=heute)
    ergebnisse = [pruefe_inhalt(text, heute, quelle) for quelle, text in quellen]
    gueltige = [s for s in ergebnisse if s.gueltig]
    if not gueltige:
        return ergebnisse[0]
    beste = max(gueltige, key=lambda s: s.gueltig_bis)
    uhr = _uhr_abgleichen(heute)
    if uhr:
        return Status(False, uhr, inhaber=beste.inhaber,
                      gueltig_bis=beste.gueltig_bis, quelle=beste.quelle,
                      heute=heute)
    return beste


def pflicht(was: str = "Aero Studio") -> Status:
    """Fuer die Kommandozeilen: ohne gueltige Lizenz mit Meldung beenden."""
    status = pruefe()
    if not status.gueltig:
        print(f"{was} ist gesperrt. {status.grund}", file=sys.stderr)
        print(anleitung_text(), file=sys.stderr)
        raise SystemExit(3)
    return status


def anleitung_text() -> str:
    return ("Eine neue Lizenz gibt es beim Aero-Teamleiter. Die Datei "
            f"'{DATEINAME}' in den Ordner {PROGRAMMORDNER} legen und Aero "
            "Studio neu laden.")


# ------------------------------------------------------------ Kommandozeile

def main(argv: list[str] | None = None) -> int:
    teil = argparse.ArgumentParser(prog="python -m aerostudio.lizenz",
                                   description="Lizenzen fuer Aero Studio.")
    befehle = teil.add_subparsers(dest="befehl", required=True)

    a = befehle.add_parser("ausstellen", help="Lizenz erzeugen (privater Schluessel noetig)")
    a.add_argument("--inhaber", required=True)
    a.add_argument("--bis", required=True, help="letzter gueltiger Tag, JJJJ-MM-TT")
    a.add_argument("--privat", required=True, type=Path, help="privater Schluessel (PEM)")
    a.add_argument("--aus", type=Path, default=Path(DATEINAME))
    a.add_argument("--hinweis", default="")

    p = befehle.add_parser("pruefen", help="Lizenz pruefen")
    p.add_argument("datei", nargs="?", type=Path,
                   help="ohne Angabe: die Lizenz, die das Programm findet")

    s = befehle.add_parser("schluessel",
                           help="NEUES Schluesselpaar - alle alten Lizenzen werden ungueltig")
    s.add_argument("--privat", required=True, type=Path,
                   help="hierhin kommt der private Schluessel (nicht ins Repository!)")

    args = teil.parse_args(argv)

    if args.befehl == "ausstellen":
        bis = date.fromisoformat(args.bis)
        lizenz = ausstellen(args.inhaber, bis, args.privat.read_bytes(),
                            hinweis=args.hinweis)
        args.aus.write_text(json.dumps(lizenz, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
        status = pruefe_inhalt(args.aus.read_text(encoding="utf-8"),
                               quelle=str(args.aus))
        print(f"Geschrieben: {args.aus}")
        print(status.kurztext())
        return 0 if status.gueltig else 1

    if args.befehl == "pruefen":
        if args.datei:
            status = pruefe_inhalt(args.datei.read_text(encoding="utf-8"),
                                   quelle=str(args.datei))
        else:
            status = pruefe()
        print(status.kurztext())
        if status.quelle:
            print(f"Quelle: {status.quelle}")
        return 0 if status.gueltig else 1

    if args.befehl == "schluessel":
        if args.privat.exists():
            print(f"{args.privat} gibt es schon - wird nicht ueberschrieben.",
                  file=sys.stderr)
            return 1
        pem, oeffentlich = schluesselpaar()
        args.privat.write_bytes(pem)
        try:
            os.chmod(args.privat, 0o600)
        except OSError:
            pass
        SCHLUESSELDATEI.write_text(
            f"{oeffentlich}\n# Oeffentlicher Schluessel fuer Aero-Studio-Lizenzen "
            f"(Ed25519), erzeugt {datetime.now():%d.%m.%Y}.\n", encoding="ascii")
        print(f"Privater Schluessel: {args.privat} - sicher aufbewahren, nie ins "
              f"Repository.")
        print(f"Oeffentlicher Schluessel eingetragen in {SCHLUESSELDATEI}. "
              f"Committen und pushen, sonst kennt das Programm ihn nicht.")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
