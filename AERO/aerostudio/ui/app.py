"""
Aero Studio - Oberflaeche.

Aufruf:
    python -m aerostudio.ui.app
oder per Doppelklick auf "Aero Studio.bat" im Projektordner.

Zwei Entwurfsentscheidungen, die den Aufbau erklaeren:

1. Alle drei Ansichten stehen dauerhaft im Layout und werden nur ein- und
   ausgeblendet. Wuerden sie beim Reiterwechsel neu aufgebaut, verloeren die
   Bedienelemente ihre Werte, und Callbacks, die auf sie zeigen, liefen ins
   Leere - beides ist beim ersten Versuch genau so passiert.

2. Der Bearbeitungsstand steckt in einem einzigen dcc.Store, nicht verteilt
   ueber die Bedienelemente. Die Wahrheit auf der Platte ist die YAML-Datei;
   Speichern ist ein bewusster Schritt.

Die Callbacks bleiben duenn - sie nehmen Eingaben entgegen, rufen eine Funktion
aus aerostudio.* auf und geben das Ergebnis zurueck. Fachlogik steht hier keine.
"""

from __future__ import annotations

import base64
import io
import json
import math
import os
import tempfile
import traceback
import zipfile
import webbrowser
from pathlib import Path
from threading import Timer

from dash import (ALL, MATCH, Dash, Input, Output, State, callback_context,
                  dash_table,
                  dcc, html,
                  no_update)

from ..creo import starten as creo_starten
from ..formate import export, skelett
from .. import regeln
from .. import lizenz as _lizenz
from ..aero import entwurf as aero_entwurf
from ..aero import kaskade as aero_kaskade
from ..aero import generator as aero_generator
from ..aero import boden as aero_boden
from ..aero import kaskade3d as aero_kaskade3d
from ..aero import doe as aero_doe
from ..aero import unterboden as aero_unterboden
from ..aero import gesamt as aero_gesamt
from ..aero import paket as aero_paket
from ..geometrie import kaskade as geo_kaskade
from ..aero.profilpolare import verfuegbar as aero_verfuegbar
from ..aero import traglinie
from ..geometrie import endplatte as geo_endplatte
from ..geometrie import spannweite, verwindung
from ..geometrie.profil import (KATALOG, katalognotiz, katalogoptionen,
                                katalogprofile, profil_fuer)
from ..spec.modell import (Endplatte, Fahrzeuglage, Fertigung, Footplate,
                           Kaskadenstufe, ProfilAusDatei, ProfilNaca,
                           Spannweite, Stuetzstelle, Unterboden, Wirkrichtung,
                           vorgaben_fuer)
from ..spec import projekt
from ..spec.projekt import AeroSpec
from . import darstellung, meldungen

PROJEKT = Path(__file__).resolve().parents[2]

# --- Web-Modus -----------------------------------------------------------
# Gehostet (AEROSTUDIO_WEB=1) ist der Programmordner schreibgeschuetzt oder
# fluechtig, und Creo gibt es auf dem Server nicht. Geschrieben wird dann in
# eine eigene Ablage (AEROSTUDIO_ABLAGE, sonst ein Ordner im Temp-Verzeichnis);
# gelesen werden Beispiele, Profile und Regeln weiter aus dem Programmordner.
# Lokal ist die Ablage der Programmordner - es aendert sich nichts.
WEB = os.environ.get("AEROSTUDIO_WEB", "").strip().lower() not in ("", "0", "false", "nein")
WEB_ABLAGE = (Path(os.environ.get("AEROSTUDIO_ABLAGE")
                   or Path(tempfile.gettempdir()) / "aerostudio")
              if WEB else None)


def ablage() -> Path:
    """Wohin geschrieben wird: lokal der Programmordner, im Web die Ablage."""
    return WEB_ABLAGE if WEB_ABLAGE is not None else PROJEKT


def _finde(pfad) -> Path:
    """Eine relativ angegebene Datei: erst in der Ablage, dann im
    Programmordner (dort liegen die Beispiele)."""
    p = Path(pfad)
    if p.is_absolute():
        return p
    eigen = ablage() / p
    return eigen if eigen.exists() else PROJEKT / p


SPEC_VORGABE = (WEB_ABLAGE or PROJEKT) / "specs" / "aktuell.yaml"

FARBE_OK = "#2e7d32"
FARBE_HINWEIS = "#ef6c00"
FARBE_FEHLER = "#c62828"
FARBE_AKZENT = "#253494"


# ------------------------------------------------------------- Zahlenfeld

def wert(feld: str) -> dict:
    """Kennung eines Zahleneingabefelds.

    Als Wortverzeichnis, damit Minus, Plus und Eingabefeld desselben Feldes
    ueber MATCH zusammenfinden - sonst braeuchte jedes Feld eigene Callbacks.
    """
    return {"typ": "wert", "feld": feld}


# Schrittweite der Knoepfe je Feld. Bewusst NICHT im step-Attribut des
# Eingabefelds: Ein HTML-Zahlenfeld mit step="5" und min="10" erklaert alles
# ausser 10, 15, 20 ... fuer ungueltig - Kommazahlen erst recht. Mit
# step="any" laesst sich frei tippen, und die Knoepfe holen ihre Schrittweite
# von hier.
_SCHRITTE: dict[str, float] = {}

def _zahlenfeld(feld: str, vorgabe: float, schritt: float,
                minimum: float | None = None,
                maximum: float | None = None) -> html.Div:
    """Zahleneingabe mit eigenen Minus- und Plus-Schaltflaechen.

    Die Pfeilchen, die ein Browser bei einem Zahlenfeld von sich aus einblendet,
    sind winzig und verhalten sich je nach Browser anders. Eigene Schaltflaechen
    sind verlaesslich, gross genug und rechnen mit derselben Schrittweite, die
    auch die Tastatur benutzt.
    """
    _SCHRITTE[feld] = float(schritt)
    return html.Div([
        html.Button("−", id={"typ": "minus", "feld": feld}, n_clicks=0,
                    className="as-schritt", **{"aria-label": "verringern"}),
        dcc.Input(id=wert(feld), type="number", value=vorgabe, step="any",
                  min=minimum, max=maximum, debounce=False),
        html.Button("+", id={"typ": "plus", "feld": feld}, n_clicks=0,
                    className="as-schritt", **{"aria-label": "erhöhen"}),
    ], className="as-zahlenfeld")


# ------------------------------------------------------------------ Bausteine

def _feld(beschriftung: str, komponente, hinweis: str = "") -> html.Div:
    kinder = []
    if beschriftung:
        kinder.append(html.Label(beschriftung, className="as-beschriftung"))
    kinder.append(komponente)
    if hinweis:
        kinder.append(html.Div(hinweis, className="as-hinweis"))
    return html.Div(kinder, className="as-feld")


def _karte(kinder) -> html.Div:
    return html.Div(kinder, className="as-karte")


def _ueberschrift(text: str) -> html.H4:
    return html.H4(text)


def _logo():
    """Zeigt das Teamlogo, wenn eines im Assets-Ordner liegt.

    Erwartet logo.svg oder logo.png neben dieser Datei unter assets/. Fehlt es,
    bleibt nur die Wortmarke - ein Logo wird nicht erfunden.
    """
    ordner = Path(__file__).resolve().parent / "assets"
    for name in ("logo.svg", "logo.png", "logo.jpg"):
        if (ordner / name).is_file():
            return html.Img(src=f"/assets/{name}", className="as-logo",
                            alt="Rennschmiede Pforzheim")
    return None


_GRAPH = dict(config={"displaylogo": False, "displayModeBar": False})


# ------------------------------------------------------------------- Ansichten

def _leiste(titel: str, felder: list, spalten: str = "220px") -> html.Div:
    """Eine Karte, deren Felder NEBENEINANDER stehen statt untereinander.

    Der Grund ist praktisch: Standen die Regler in einer hohen Spalte links,
    lag die Haelfte davon unterhalb des sichtbaren Bereichs. Wer den
    Anstellwinkel aendern wollte, musste scrollen und sah dabei das Diagramm
    nicht mehr, das sich gerade aenderte. Nebeneinander passen dieselben
    Felder in zwei Zeilen und stehen gemeinsam mit der Zeichnung im Blick.

    auto-fit statt einer festen Spaltenzahl: Auf einem schmalen Bildschirm
    rutschen die Felder von selbst untereinander, statt zusammengequetscht
    zu werden.
    """
    return _karte([
        _ueberschrift(titel),
        html.Div(felder, className="as-leiste",
                 style={"gridTemplateColumns":
                        f"repeat(auto-fit, minmax({spalten}, 1fr))"}),
    ])


def _profilleiste() -> html.Div:
    return _leiste("Profil und Geometrie", [
        _feld("Name des Entwurfs", dcc.Input(
            id="entwurfsname", type="text", value="Frontfluegel Hauptelement",
            debounce=True, maxLength=60, className="as-textfeld"),
            "Steht im Dateinamen des Exports und im Kopf der IBL-Datei."),

        _feld("Quelle", dcc.RadioItems(
            id="quelle", value="datei",
            options=[{"label": " Katalog", "value": "datei"},
                     {"label": " NACA", "value": "naca"}],
            inline=True, style={"fontSize": "13px"}),
            "Fertiges Profil aus dem Katalog oder eines nach NACA-Formel."),

        html.Div(id="quelle-katalog", children=[
            _feld("Katalogprofil", dcc.Dropdown(
                id="katalogdatei", options=katalogoptionen(),
                value="e423.dat", clearable=False,
                style={"fontSize": "13px"}))]),

        html.Div(id="quelle-naca", children=[
            _feld("Wölbung [%]",
                  _zahlenfeld("naca-woelbung", 4.0, 0.5, -25.0, 25.0),
                  "Negativ wölbt nach unten. Über 9,5 % verlässt man die "
                  "Standard-NACA-Familie."),
            _feld("Wölbungslage [%]",
                  _zahlenfeld("naca-lage", 40.0, 5.0, 5.0, 95.0)),
            _feld("Dicke [%]", _zahlenfeld("naca-dicke", 12.0, 0.5, 1.0, 40.0)),
        ]),

        _feld("Wirkrichtung", dcc.RadioItems(
            id="wirkrichtung", value="abtrieb",
            options=[{"label": " Abtrieb", "value": "abtrieb"},
                     {"label": " Auftrieb (Bullwing)", "value": "auftrieb"}],
            style={"fontSize": "13px"}),
            "Katalogprofile sind für Auftrieb gezeichnet und werden für "
            "Abtrieb gespiegelt. Auftrieb wählt man für Bullwings."),

        _feld("Sehnenlänge [mm]", _zahlenfeld("sehne", 250.0, 5.0, 1.0, 5000.0),
              "Beliebige Zahl, auch mit Komma. Die Knöpfe springen in "
              "5-mm-Schritten."),

        _feld("Anstellwinkel [°]", _zahlenfeld("aoa", -4.0, 0.5, -60.0, 60.0),
              "Negativ = Nase nach unten."),
    ])


def _fertigungsleiste() -> html.Div:
    return _leiste("Fertigung", [
        _feld("Verfahren", dcc.Dropdown(
            id="verfahren", clearable=False, value="prepreg",
            options=["nasslaminat", "prepreg", "autoklav", "unbestimmt"],
            style={"fontSize": "13px"}),
            "Setzt die drei Werte daneben auf Startwerte. Änderst du sie, "
            "merkt sich das Werkzeug sie je Verfahren."),
        _feld("Wandstärke je Haut [mm]",
              _zahlenfeld("wandstaerke", 0.6, 0.1, 0.05, 20.0)),
        _feld("Kerndicke [mm]", _zahlenfeld("kern", 3.0, 0.5, 0.0, 100.0),
              "0 = keine. Der Kern kommt nur dorthin, wo er hineinpasst."),
        _feld("Klebespalt [mm]", _zahlenfeld("klebespalt", 0.2, 0.05, 0.0, 5.0),
              "Bestimmt zusammen mit der Wandstärke die gebaute Hinterkante."),
    ])


def _ansicht_profil() -> html.Div:
    # Die Profilleiste steht NICHT hier, sondern als gemeinsamer Block im
    # Layout - sie wird in den Reitern Profil UND Kaskade gezeigt.
    return html.Div([
        html.Div([
            html.Div(_karte([dcc.Graph(id="fig-kontur", **_GRAPH)]),
                     style={"flex": "2 1 0", "minWidth": 0,
                            "marginRight": "14px"}),
            html.Div([_karte([html.Div(id="ampel")]),
                      html.Div(id="katalog-notiz")],
                     style={"flex": "1 1 0", "minWidth": "300px"}),
        ], className="as-zeile"),
        _fertigungsleiste(),
        html.Div([
            html.Div(_karte([dcc.Graph(id="fig-dicke", **_GRAPH)]),
                     style={"flex": 1, "marginRight": "14px", "minWidth": 0}),
            html.Div(_karte([dcc.Graph(id="fig-kruemmung", **_GRAPH)]),
                     style={"flex": 1, "minWidth": 0}),
        ], className="as-zeile"),
        _karte([dcc.Graph(id="fig-zonen", **_GRAPH)]),
        _polarenkarte(),
    ])


def _polarenkarte() -> html.Div:
    """Polaren des Profils über mehrere Reynoldszahlen, wie bei Airfoil Tools
    - aber hier gerechnet, für genau das Profil im Editor."""
    return html.Div([
        _leiste("Polaren über die Reynoldszahl", [
            _feld("Reynoldszahlen", dcc.Input(
                id="polar-re", type="text", debounce=True,
                value="50k, 100k, 200k, 500k, 1M", className="as-textfeld"),
                "Mit Komma getrennt. 200000, 200k und 2e5 sind gleich. "
                "Bis zu acht."),
            _feld("Dazu aus Geschwindigkeit [m/s]", dcc.Input(
                id="polar-tempo", type="text", debounce=True, value="",
                placeholder="z. B. 10, 20", className="as-textfeld"),
                "Rechnet die Reynoldszahl aus Tempo und der Sehne oben - "
                "so sieht man die Polare, die im Betrieb wirklich gilt."),
            _feld("Anstellwinkel von [°]", dcc.Input(
                id="polar-von", type="number", value=-20.0, step="any",
                debounce=True, className="as-textfeld")),
            _feld("bis [°]", dcc.Input(
                id="polar-bis", type="number", value=20.0, step="any",
                debounce=True, className="as-textfeld"),
                "In Schritten von 0,5°."),
            _feld("Ncrit", dcc.Input(
                id="polar-ncrit", type="number", value=9.0, step="any",
                min=1, max=18, debounce=True, className="as-textfeld"),
                "Turbulenz der Anströmung wie in XFOIL: 9 ist der Standard "
                "(auch bei Airfoil Tools), kleiner = früherer Umschlag."),
            _feld("Netz", dcc.Dropdown(
                id="polar-modell", clearable=False, value="xlarge",
                options=[{"label": "xlarge (genauer)", "value": "xlarge"},
                         {"label": "medium (wie Flügelrechnung)",
                          "value": "medium"}],
                style={"fontSize": "13px"}),
                "Welche Größe des NeuralFoil-Netzes rechnet."),
            _feld("", html.Div([
                html.Button("Polaren als CSV", id="btn-polar-csv", n_clicks=0,
                            className="as-knopf as-knopf-leer"),
                dcc.Download(id="polar-csv"),
            ])),
        ], spalten="170px"),
        html.Div(id="polar-hinweis"),
        _karte([dcc.Loading(dcc.Graph(id="fig-polaren", **_GRAPH),
                            type="circle")]),
        _karte([html.Div(id="polar-tabelle")]),
    ])


SPALTEN = [
    {"id": "y", "name": "y [mm] ab Mitte", "type": "numeric"},
    {"id": "sehne", "name": "Sehne × Wurzel", "type": "numeric"},
    {"id": "verwindung", "name": "Eindrehen [°]", "type": "numeric"},
    {"id": "z", "name": "Höhenversatz [mm]", "type": "numeric"},
    {"id": "x", "name": "Längsversatz [mm]", "type": "numeric"},
]


def _tabellendaten(spannweite) -> list[dict]:
    return [{"y": round(st.y, 1), "sehne": round(st.sehne, 3),
             "verwindung": round(st.verwindung, 2), "z": round(st.z, 1),
             "x": round(st.x, 1)} for st in spannweite.stuetzstellen]


def _fluegelgeometrie() -> list:
    """Spannweite, Lage, Endplatten und Sektionen.

    Gemeinsamer Block der Reiter Flügel UND Kaskade: Dash erlaubt jedes
    Bedienelement nur einmal, und zwei synchron gehaltene Kopien laufen
    auseinander. Also steht es einmal da und wird in beiden Reitern gezeigt.
    """
    return [
        _leiste("Flügel über die Spannweite", [
            _feld("Vorgabe", html.Div([
                dcc.Dropdown(
                    id="verteilung", clearable=False, value="frontfluegel",
                    options=[{"label": "Frontflügel außen (Outwash innen)",
                              "value": "frontfluegel"},
                             {"label": "Gerader Flügel ohne Verwindung",
                              "value": "gerade"}],
                    style={"fontSize": "13px"}),
                html.Button("Vorgabe in die Tabelle laden", id="btn-vorgabe",
                            n_clicks=0, className="as-knopf as-knopf-leer"),
            ]),
                "Setzt die Tabelle unten auf einen Startpunkt. Danach ist die "
                "Tabelle maßgeblich — die Vorgabe überschreibt sie erst beim "
                "nächsten Klick."),
            _feld("Halbspannweite der Vorgabe [mm]",
                  _zahlenfeld("halbspannweite", 600.0, 25.0, 50.0, 900.0),
                  "Nur beim Laden der Vorgabe wirksam. Der äußerste Punkt des "
                  "Vorderrads liegt bei 695 mm."),
            _feld("Schnitte für den Export",
                  _zahlenfeld("schnittzahl", 13.0, 2.0, 2.0, 101.0),
                  "Wieviele Profilschnitte zwischen den Sektionen berechnet "
                  "werden. Mehr bilden die Verwindung feiner ab, kosten in "
                  "Creo aber Regenerationszeit."),
            _feld("Nase vor der Vorderachse [mm]",
                  _zahlenfeld("pos-x", 600.0, 25.0, -2000.0, 2000.0),
                  "Positiv = vor der Achse."),
            _feld("Höhe über Boden [mm]",
                  _zahlenfeld("pos-z", 90.0, 5.0, 0.0, 1500.0),
                  "Tiefster Punkt des ganzen Flügels samt Flaps, über alle "
                  "Schnitte — so misst das Reglement die Bodenfreiheit."),
            _feld("Endplatte",
                  dcc.Dropdown(id="endplattenart", clearable=False,
                               options=[
                                   {"label": "keine", "value": "keine"},
                                   {"label": "nur Höhe (Abschätzung)",
                                    "value": "hoehe"},
                                   {"label": "Geometrie", "value": "geometrie"},
                               ], value="keine"),
                  "Nur die Geometrie wird regelgeprüft und exportiert. "
                  "Die bloße Höhe geht ausschließlich in die "
                  "Abtriebsabschätzung ein."),
        ], spalten="240px"),

        _endplattenleiste(),

        _karte([
            _ueberschrift("Sektionen"),
            html.Div([
                "Jede Zeile ist eine Stützstelle über die Spannweite. Zwischen "
                "den Zeilen wird formerhaltend interpoliert, es entsteht also "
                "keine Sehne und kein Winkel, der größer wäre als beide "
                "Nachbarn. ",
                html.B("Eindrehen"), " wirkt additiv auf den Anstellwinkel aus "
                "dem Reiter Profil: −10° dort bedeutet zehn Grad weiter Nase "
                "nach unten als die Wurzel. ",
                html.B("Sehne"), " ist ein Faktor auf die Wurzelsehne.",
            ], className="as-hinweis", style={"marginBottom": "10px"}),
            dash_table.DataTable(
                id="stuetzstellen",
                columns=SPALTEN,
                data=_tabellendaten(Spannweite.frontfluegel_aussen()),
                editable=True, row_deletable=True,
                style_cell={"fontFamily": "Consolas, monospace",
                            "fontSize": "13px", "padding": "6px 10px",
                            "textAlign": "right"},
                style_header={"fontFamily": "Segoe UI, sans-serif",
                              "fontWeight": 600, "fontSize": "12px",
                              "textAlign": "right",
                              "backgroundColor": "#f4f5f7"},
                style_data_conditional=[
                    {"if": {"column_id": "verwindung"},
                     "backgroundColor": "#fffdf5"}],
            ),
            html.Div([
                html.Button("Sektion hinzufügen", id="btn-sektion", n_clicks=0,
                            className="as-knopf as-knopf-leer",
                            style={"width": "auto", "marginRight": "10px"}),
                html.Span("Zeilen lassen sich über das Kreuz rechts löschen.",
                          className="as-hinweis"),
            ], style={"marginTop": "10px", "display": "flex",
                      "alignItems": "center", "gap": "8px"}),
            html.Div(id="sektionen-meldung", style={"marginTop": "9px"}),
        ]),
    ]


def _endplattenleiste() -> html.Div:
    """Die Felder der Endplatte - zwei Blöcke, je nach gewählter Art.

    Beide liegen immer im Baum und werden nur ein- und ausgeblendet. Dash
    braucht seine Eingaben im Layout; wer sie herausnimmt, bekommt beim
    Umschalten Callbacks, die ins Leere greifen.
    """
    return html.Div([
        html.Div(
            _leiste("Endplatte — Abschätzung", [
                _feld("Höhe [mm]",
                      _zahlenfeld("endplatte", 150.0, 10.0, 0.0, 600.0),
                      "Geht nach Hoerner als wirksame Streckung in die "
                      "Abtriebsrechnung ein, AR·(1 + 1,9·h/b). Mehr nicht — "
                      "kein Bauraum, keine Regelprüfung, kein Export."),
            ], spalten="240px"),
            id="block-endplatte-hoehe", style={"display": "none"}),

        html.Div(
            _leiste("Endplatte — Geometrie", [
                _feld("Dicke [mm]",
                      _zahlenfeld("ep-dicke", 4.0, 0.5, 0.5, 50.0),
                      "Wird nach außen aufgetragen — das ist die übliche "
                      "Bauweise und der ungünstigere Fall für die "
                      "Breitengrenze T 8.2.2."),
                _feld("Überstand vorne [mm]",
                      _zahlenfeld("ep-vorne", 30.0, 5.0, 0.0, 500.0),
                      "Vor der vordersten Nase der Kaskade."),
                _feld("Überstand hinten [mm]",
                      _zahlenfeld("ep-hinten", 30.0, 5.0, 0.0, 500.0),
                      "Hinter der hintersten Hinterkante. Der Wert, der am "
                      "ehesten die Keep-out-Zone des Rads reißt."),
                _feld("Überstand oben [mm]",
                      _zahlenfeld("ep-oben", 40.0, 5.0, 0.0, 500.0)),
                _feld("Überstand unten [mm]",
                      _zahlenfeld("ep-unten", 20.0, 5.0, 0.0, 500.0),
                      "Der Boden begrenzt das — unter z = 0 wird nicht "
                      "gebaut."),
                _feld("Footplate-Breite [mm]",
                      _zahlenfeld("ep-fuss-breite", 0.0, 10.0, 0.0, 400.0),
                      "Nach innen, zur Fahrzeugmitte. 0 = keine Footplate."),
                _feld("Footplate-Höhe [mm]",
                      _zahlenfeld("ep-fuss-hoehe", 25.0, 5.0, 1.0, 300.0),
                      "Wie weit sie sich von der Unterkante der Endplatte "
                      "nach oben erstreckt."),
            ], spalten="200px"),
            id="block-endplatte-geometrie", style={"display": "none"}),

        html.Div(id="endplattenmasse"),
    ])


def _ansicht_fluegel() -> html.Div:
    return html.Div([
        html.Div([
            html.Div(_karte([_ueberschrift("Verlauf über die Spannweite"),
                             dcc.Graph(id="fig-verteilung", **_GRAPH)]),
                     style={"flex": "1 1 0", "minWidth": 0,
                            "marginRight": "14px"}),
            html.Div(_karte([
                _ueberschrift("Flügel räumlich"),
                dcc.RadioItems(
                    id="ansicht3d", value="flaeche",
                    options=[{"label": " Ganzer Flügel", "value": "flaeche"},
                             {"label": " Nur Schnitte", "value": "schnitte"},
                             {"label": " Beides", "value": "beides"}],
                    inline=True,
                    style={"fontSize": "12.5px", "marginBottom": "8px"}),
                html.Div("Bei „Nur Schnitte“ und „Beides“ lässt sich "
                         "jeder Schnitt über die Legende einzeln ein- und "
                         "ausblenden. Die Farbe läuft von dunkelrot innen "
                         "nach gelb außen.", className="as-hinweis",
                         style={"marginBottom": "8px"}),
                dcc.Graph(id="fig-fluegel3d", **_GRAPH)]),
                     style={"flex": "1 1 0", "minWidth": 0}),
        ], className="as-zeile"),

        _karte([
            _ueberschrift("Abtrieb — Abschätzung"),
            html.Div([
                _feld("Geschwindigkeit [m/s]",
                      _zahlenfeld("tempo", 15.0, 1.0, 3.0, 45.0),
                      "15 m/s sind 54 km/h — etwa das Mittel einer "
                      "Autocross-Runde."),
                html.Div([
                    html.Button("Abtrieb rechnen", id="btn-aero", n_clicks=0,
                                className="as-knopf as-knopf-voll"),
                    html.Div("Dauert ein paar Sekunden.", className="as-hinweis",
                             style={"marginTop": "6px"}),
                ]),
            ], className="as-leiste",
                style={"gridTemplateColumns": "240px 240px",
                       "marginBottom": "14px"}),
            dcc.Loading(html.Div(id="aero-ergebnis"), type="dot"),
        ]),

        _karte([
            _ueberschrift("Flügel zu einem Zielabtrieb vorschlagen"),
            html.Div("Die Verwindung aus der Tabelle oben bleibt erhalten — "
                     "gesucht werden Wurzelsehne, Halbspannweite, "
                     "Anstellwinkel und Einbauhöhe. Unter allem, was das Ziel "
                     "trifft und das Reglement einhält, gewinnt der beste "
                     "Wirkungsgrad. Gerechnet wird mit Endplattenhöhe und "
                     "Bodenkanal wie beim Abtrieb darüber; die Höhe meint den "
                     "tiefsten Punkt.", className="as-hinweis",
                     style={"marginBottom": "12px"}),
            html.Div([
                _feld("Zielabtrieb [N]",
                      _zahlenfeld("zielabtrieb", 60.0, 5.0, 1.0, 2000.0),
                      "Für den Flügel allein, bei der Geschwindigkeit darüber."),
                _feld("Sehne von … bis [mm]", html.Div([
                    _zahlenfeld("sehne-min", 120.0, 10.0, 30.0, 1000.0),
                    html.Div(style={"height": "6px"}),
                    _zahlenfeld("sehne-max", 400.0, 10.0, 30.0, 1000.0),
                ])),
                _feld("Halbspannweite von … bis [mm]", html.Div([
                    _zahlenfeld("weite-min", 300.0, 25.0, 50.0, 900.0),
                    html.Div(style={"height": "6px"}),
                    _zahlenfeld("weite-max", 695.0, 25.0, 50.0, 900.0),
                ]), "695 mm ist die Außenkante des Vorderrads."),
                _feld("Steilster Anstellwinkel [°]",
                      _zahlenfeld("winkel-min", -16.0, 1.0, -40.0, 0.0),
                      "Grenze für die Suche. Der Abriss begrenzt zusätzlich."),
                html.Div([
                    html.Button("Flügel vorschlagen", id="btn-vorschlag",
                                n_clicks=0, className="as-knopf as-knopf-voll"),
                    html.Div("Rechnet einige hundert Varianten durch, "
                             "etwa zehn Sekunden.", className="as-hinweis",
                             style={"marginTop": "6px"}),
                ]),
            ], className="as-leiste",
                style={"gridTemplateColumns": "repeat(auto-fit, minmax(210px, 1fr))",
                       "marginBottom": "14px"}),
            dcc.Loading(html.Div(id="vorschlag-ergebnis"), type="dot"),
            # Fest im Layout und nicht in der Vorschlagsliste: Stand es dort,
            # gab es die Kennung erst nach dem ersten Vorschlag, und Dash
            # meldete bei jedem Seitenaufruf "ID not found in layout".
            html.Div(id="uebernommen", style={"marginTop": "8px"}),
        ]),
    ])


KASKADENSPALTEN = [
    {"id": "profil", "name": "Profil", "presentation": "dropdown"},
    {"id": "sehne", "name": "Sehne × Hauptsehne", "type": "numeric"},
    {"id": "winkel", "name": "Winkel gegen Vorgänger [°]", "type": "numeric"},
    {"id": "spalt", "name": "Spalt × Hauptsehne", "type": "numeric"},
    {"id": "ueberlappung", "name": "Überlappung × Hauptsehne", "type": "numeric"},
    {"id": "y_von", "name": "von y [mm]", "type": "numeric"},
    {"id": "y_bis", "name": "bis y [mm]", "type": "numeric"},
    {"id": "winkel_aussen", "name": "Winkel außen [°]", "type": "numeric"},
    {"id": "drs_winkel", "name": "DRS offen [°]", "type": "numeric"},
]

# Analytische Flapprofile zusaetzlich zum Katalog - dieselbe Quelle, die der
# Reiter Profil fuer das Hauptelement anbietet.
NACA_FLAPS = ("NACA 2412", "NACA 4412", "NACA 6409", "NACA 6412", "NACA 8410")


def flapoptionen() -> list[dict]:
    return ([{"label": o["label"], "value": o["value"]}
             for o in katalogoptionen()]
            + [{"label": f"{n} (analytisch)", "value": n} for n in NACA_FLAPS])


def _ansicht_kaskade() -> html.Div:
    return html.Div([
        html.Div([
            html.B("Hauptelement: "),
            "Die Felder darüber sind dieselben wie in den Reitern Profil und "
            "Flügel — Profil, Wirkrichtung, Sehne, Anstellwinkel, Sektionen mit "
            "Verwindung, Lage und Endplatten gelten für das Hauptelement und "
            "damit für die ganze Kaskade. Eine Änderung hier ist eine Änderung "
            "dort.",
        ], className="as-hinweis", style={"margin": "0 0 12px 2px"}),
        _karte([
            _ueberschrift("Elemente hinter dem Hauptelement"),
            html.Div(_feld(
                "Geschwindigkeit [m/s]",
                _zahlenfeld("kaskadentempo", 15.0, 1.0, 3.0, 45.0),
                "Gilt für die Beiwerte, die Kraft und den Generator in diesem "
                "Reiter. 15 m/s sind 54 km/h. Vorher stand das Feld nur im "
                "Reiter Flügel und wurde hier unsichtbar mitgelesen."),
                style={"maxWidth": "320px", "marginBottom": "12px"}),
            html.Div([
                "Ein Formula-Student-Frontflügel ist fast nie ein einzelnes "
                "Profil. Der Gewinn kommt nicht aus mehr Fläche, sondern aus "
                "dem ", html.B("Spalt"), ": Die Luft beschleunigt zwischen den "
                "Elementen hindurch und hält die Strömung anliegend, wo ein "
                "einzelnes Profil längst abgerissen wäre. ",
                html.B("Überlappung"), " ist, wie weit die Nase des Flaps VOR "
                "der Hinterkante des Vorgängers steht. Übliche Werte: Spalt "
                "0,01 bis 0,02, Überlappung 0,01 bis 0,04.",
            ], className="as-hinweis", style={"marginBottom": "10px"}),
            html.Div([
                html.B("Teilflügel: "),
                "„von y“ und „bis y“ begrenzen ein Element auf einen Teil der "
                "Spannweite, in mm ab Fahrzeugmitte; leer heißt so weit wie das "
                "Hauptelement. ", html.B("Winkel außen"), " verdreht den Flap "
                "nach außen hin, linear dazwischen. So entsteht, was viele "
                "Teams bauen: innen vor dem Unterboden nur das Hauptelement "
                "oder flache Flaps, damit Luft in den Unterbodenkanal läuft — "
                "außen vor dem Reifen die steilsten Flaps. Fehlt an einer "
                "Stelle der Vorgänger, sitzt der Flap dort am nächsten "
                "vorhandenen Element.",
            ], className="as-hinweis", style={"marginBottom": "10px"}),
            dash_table.DataTable(
                id="kaskadentabelle", columns=KASKADENSPALTEN, data=[],
                editable=True, row_deletable=True,
                dropdown={"profil": {"options": flapoptionen()}},
                style_cell={"fontFamily": "Consolas, monospace",
                            "fontSize": "13px", "padding": "6px 10px",
                            "textAlign": "right"},
                style_cell_conditional=[
                    {"if": {"column_id": "profil"}, "textAlign": "left",
                     "minWidth": "240px"}],
                style_header={"fontFamily": "Segoe UI, sans-serif",
                              "fontWeight": 600, "fontSize": "12px",
                              "textAlign": "right",
                              "backgroundColor": "#f4f5f7"},
                style_data_conditional=[
                    {"if": {"column_id": "spalt"},
                     "backgroundColor": "#fffdf5"}],
            ),
            html.Div([
                html.Button("Element hinzufügen", id="btn-stufe", n_clicks=0,
                            className="as-knopf as-knopf-leer",
                            style={"width": "auto", "marginRight": "10px"}),
                html.Span("Zeilen über das Kreuz rechts löschen. Ohne Zeile "
                          "bleibt es beim einzelnen Profil.",
                          className="as-hinweis"),
            ], style={"marginTop": "10px", "display": "flex",
                      "alignItems": "center", "gap": "8px"}),
        ]),

        html.Div([
            html.Div(_karte([_ueberschrift("Die Kaskade im Schnitt"),
                             html.Div(_feld(
                                 "Schnitt bei y [mm] ab Mitte",
                                 _zahlenfeld("kaskaden-y", 0.0, 25.0, 0.0, 900.0),
                                 "Mit Teilflügeln sieht jede Stelle anders aus. "
                                 "Sehne, Verwindung und Höhe folgen der "
                                 "Sektionstabelle."),
                                 style={"maxWidth": "340px"}),
                             dcc.Graph(id="fig-kaskade", **_GRAPH),
                             # Der Druck am GLEICHEN Schnitt. Zusammen mit
                             # dem Schieber daruber ist das die Antwort auf
                             # die Frage, die man beim Verschieben hat:
                             # Wandert die Saugspitze nach aussen, oder
                             # bleibt sie, wo sie war?
                             dcc.Graph(id="fig-druckbild", **_GRAPH),
                             dcc.Graph(id="fig-druckverlauf", **_GRAPH),
                             html.Div(id="druck-hinweis",
                                      className="as-hinweis")]),
                     style={"flex": "3 1 0", "minWidth": 0,
                            "marginRight": "14px"}),
            html.Div(_karte([_ueberschrift("Beiwerte"),
                             dcc.Loading(html.Div(id="kaskaden-beiwerte"),
                                         type="dot")]),
                     style={"flex": "2 1 0", "minWidth": "320px"}),
        ], className="as-zeile"),

        _karte([
            _ueberschrift("Kaskade räumlich — Teilflügel und Durchdringung"),
            html.Div("Jedes Element als eigene Fläche, so wie es nach Creo "
                     "geht. Geprüft wird an jedem Schnitt UND dazwischen, ob "
                     "sich zwei Flächen schneiden — genau dort verbindet Creo "
                     "die Schnitte. Daneben die Fertigungsprüfung je Element "
                     "(wie im Reiter Profil) und die Regelprüfung der ganzen "
                     "Kaskade (wie im Reiter Creo).", className="as-hinweis",
                     style={"marginBottom": "8px"}),
            html.Div([
                html.Div(dcc.Loading(dcc.Graph(id="fig-kaskade3d", **_GRAPH),
                                     type="dot"),
                         style={"flex": "3 1 0", "minWidth": 0,
                                "marginRight": "14px"}),
                html.Div(html.Div(id="kaskade3d-pruefung"),
                         style={"flex": "2 1 0", "minWidth": "320px"}),
            ], className="as-zeile"),
        ]),

        _karte([
            _ueberschrift("Abtrieb der ganzen Kaskade — über die Spannweite"),
            html.Div("Rechnet die Kaskade an mehreren Stellen im Schnitt und "
                     "verteilt das mit der Traglinie über die Spannweite — "
                     "Teilflügel, verdrehte Flaps, Endplatten (Feld oben) und "
                     "der Kanal zwischen Flügel und Boden gehen ein.",
                     className="as-hinweis", style={"marginBottom": "12px"}),
            html.Div([
                _feld("Bodeneffekt", dcc.Checklist(
                    id="kanalwirkung", value=["an"],
                    options=[{"label": " Kanal unter dem Flügel einrechnen",
                              "value": "an"}],
                    style={"fontSize": "13px"}),
                    "Gilt auch für den Generator."),
                _feld("Abgleichfaktor",
                      _zahlenfeld("abgleich", 1.0, 0.05, 0.2, 3.0),
                      "1,0 = ungeändert. Liegt ein CFD- oder Messwert vor: "
                      "Messwert ÷ Rechenwert eintragen."),
                html.Div([
                    html.Button("Abtrieb räumlich rechnen", id="btn-kaskade3d",
                                n_clicks=0, className="as-knopf as-knopf-voll"),
                    html.Div("Dauert einige Sekunden.", className="as-hinweis",
                             style={"marginTop": "6px"}),
                ]),
            ], className="as-leiste",
                style={"gridTemplateColumns":
                       "repeat(auto-fit, minmax(220px, 1fr))",
                       "marginBottom": "14px"}),
            dcc.Loading(html.Div(id="kaskade3d-ergebnis"), type="dot"),
        ]),

        _karte([
            _ueberschrift("DRS — verstellbarer Flap"),
            html.Div("In der Tabelle oben die Spalte „DRS offen“ für den "
                     "beweglichen Flap füllen: der Winkel gegen den Vorgänger "
                     "bei offenem DRS. Die Spalte „Winkel“ ist der "
                     "geschlossene Zustand.", className="as-hinweis",
                     style={"marginBottom": "9px"}),
            html.Button("DRS vergleichen", id="btn-drs", n_clicks=0,
                        className="as-knopf as-knopf-voll"),
            html.Button("Familientabelle für Creo schreiben", id="btn-familie",
                        n_clicks=0, className="as-knopf as-knopf-leer"),
            dcc.Loading(html.Div(id="drs-ergebnis", style={"marginTop": "9px"}),
                        type="dot"),
        ]),

        _karte([
            _ueberschrift("Generator — Kombination mit dem größten Abtrieb"),
            html.Div("Probiert Profilpaarungen und Elementzahlen durch. "
                     "Spalt und Überlappung bleiben bei den Werten aus der "
                     "Tabelle oben. Mit Feinsuche werden die besten drei "
                     "Kombinationen danach räumlich gerechnet, jeweils mit "
                     "Teilflügeln und verdrehten Flaps, mit Endplatten und "
                     "Boden, und auf Durchdringung und Reglement geprüft.",
                     className="as-hinweis", style={"marginBottom": "12px"}),
            html.Div([
                _feld("Höchste Elementzahl",
                      _zahlenfeld("maxelemente", 3.0, 1.0, 1.0, 4.0)),
                _feld("Einlauf Unterboden: innen ohne Flaps [mm]",
                      _zahlenfeld("innenbereich", 0.0, 25.0, 0.0, 600.0),
                      "Ab der Wurzel des Hauptelements. 0 = keiner. Den Gewinn "
                      "am Unterboden rechnet das Werkzeug nicht — deshalb ist "
                      "das eine Vorgabe und kein Suchergebnis."),
                _feld("Feinsuche", dcc.Checklist(
                    id="feinsuche", value=["an"],
                    options=[{"label": " räumlich mit Teilflügeln",
                              "value": "an"}],
                    style={"fontSize": "13px"})),
                html.Div([
                    html.Button("Kombinationen durchrechnen", id="btn-generator",
                                n_clicks=0, className="as-knopf as-knopf-voll"),
                    html.Div("Ohne Feinsuche etwa eine halbe Minute, mit "
                             "Feinsuche ein bis zwei Minuten.",
                             className="as-hinweis", style={"marginTop": "6px"}),
                ]),
            ], className="as-leiste",
                style={"gridTemplateColumns":
                       "repeat(auto-fit, minmax(220px, 1fr))",
                       "marginBottom": "14px"}),
            dcc.Loading(html.Div(id="generator-ergebnis"), type="dot"),
            # Fest im Layout und nicht in der Ergebniskarte: Sonst meldet Dash
            # beim Start, das Ziel des Uebernehmen-Callbacks fehle.
            html.Div(id="kombination-uebernommen", style={"marginTop": "8px"}),
        ]),
    ])


def _fertigungsvorlagen() -> html.Div:
    """Die DXF-Karte — Rippen und Schablonen zum Zuschneiden.

    Bewusst eine eigene Karte und keine weitere Zeile in der
    IBL-Ausgabewahl: Das hier geht nicht nach Creo, sondern an den Laser.
    Wer beides in dieselbe Liste packt, lädt dazu ein, versehentlich eine
    Schnittvorlage nach Creo zu importieren.
    """
    return _leiste("Fertigungsvorlagen (DXF)", [
        _feld("Vorlage", dcc.RadioItems(
            id="dxf-art", value="rippe",
            options=[{"label": " Rippe mit Hohlraum", "value": "rippe"},
                     {"label": " Schablone (nur Außenkontur)",
                      "value": "schablone"},
                     {"label": " Rippensatz über die Spannweite",
                      "value": "satz"}],
            style={"fontSize": "13px"}),
            "Die Rippe ist das Teil im fertigen Flügel, die Schablone liegt "
            "auf der Form. Wo die Rippe hohl ist, folgt aus Wandstärke und "
            "Kern des gewählten Verfahrens — dieselbe Rechnung wie die "
            "Fertigungsampel im Reiter Profil."),
        _feld("Rippen im Satz",
              _zahlenfeld("dxf-stationen", 5.0, 1.0, 1.0, 25.0),
              "Nur beim Rippensatz. Je Station eine eigene Datei, damit "
              "sich die Teile beim Zuschnitt schachteln lassen."),
        _feld("Anstellwinkel übernehmen", dcc.Checklist(
            id="dxf-angestellt", value=["ja"],
            options=[{"label": " wie im Entwurf", "value": "ja"}],
            style={"fontSize": "13px"}),
            "Angestellt liegt die Vorlage so, wie das Bauteil später steht — "
            "richtig für eine Vorrichtung. Ohne Anstellung liegt sie flach, "
            "was beim Schachteln Material spart."),
        html.Div([
            html.Button("DXF schreiben", id="btn-dxf", n_clicks=0,
                        className="as-knopf as-knopf-leer"),
            html.Div(id="dxf-status", className="as-hinweis",
                     style={"marginTop": "9px"}),
        ]),
    ], spalten="250px")


def _ansicht_creo() -> html.Div:
    return html.Div([
        _leiste("Export nach Creo", [
            _feld("Ausgabe", dcc.RadioItems(
                id="ausgabe", value="kurve",
                options=[{"label": " Eine geschlossene Kurve", "value": "kurve"},
                         {"label": " Profil aus zwei Kurven", "value": "profil"},
                         {"label": " 3D-Flügel über die Spannweite",
                          "value": "fluegel"},
                         {"label": " Kaskade im Schnitt (zum Extrudieren)",
                          "value": "kaskade"},
                         {"label": " 3D-Kaskade über die Spannweite",
                          "value": "kaskadenfluegel"},
                         {"label": " Endplatte samt Footplate",
                          "value": "endplatte"}],
                style={"fontSize": "13px"}),
                "Eine geschlossene Kurve ist der Normalfall: EIN umlaufender "
                "Spline, aus dem sich sofort eine Skizze und daraus ein "
                "Extrudieren machen lässt. Profil liefert Ober- und Unterseite "
                "getrennt — die berühren sich nur, für Creo ist das keine "
                "geschlossene Kontur, dafür braucht diese Form etwa ein "
                "Drittel der Punkte. 3D-Flügel schreibt einen Schnittstapel "
                "über die Spannweite, aus dem in Creo ein Verbund wird. "
                "3D-Kaskade schreibt für jedes Element einen eigenen Stapel; "
                "die Schlitze bleiben dabei ausdrücklich offen. Endplatte "
                "schreibt nur die Platte — in Creo wird daraus ein eigenes "
                "Bauteil, das über Copy Geometry am Skelett hängt."),
            _feld("Toleranz [mm]",
                  _zahlenfeld("toleranz", 0.005, 0.001, 0.0005, 0.5),
                  "Creos Modellgenauigkeit liegt bei 0,010 mm."),
            _feld("Zielordner", dcc.Input(
                id="exportordner", type="text", value="export",
                className="as-textfeld"), "Relativ zum Projektordner."),
            _feld("Dateiname", dcc.Input(
                id="dateiname", type="text", value="", debounce=True,
                maxLength=80, placeholder="wie der Entwurf",
                className="as-textfeld"),
                "Leer lassen, dann heißt die Datei wie der Entwurf aus dem "
                "Reiter Profil. Die Endung .ibl kommt von selbst dazu; "
                "Umlaute und Sonderzeichen werden umgeschrieben."),
            _feld("Name des Skeletts", dcc.Input(
                id="skelettname", type="text", value="", debounce=True,
                maxLength=80, placeholder="Dateiname + „ Skelett\u201c",
                className="as-textfeld"),
                "Das Skelett bekommt eine eigene Datei — sie wird einmal "
                "importiert und bleibt dann stehen."),
            html.Div([
                html.Button("IBL schreiben", id="btn-export", n_clicks=0,
                            className="as-knopf as-knopf-voll"),
                # Im Web gibt es auf dem Server kein Creo - der Knopf bleibt im
                # Layout (Callbacks haengen daran), ist aber unsichtbar.
                html.Button("Schreiben und in Creo öffnen", id="btn-creo",
                            n_clicks=0, className="as-knopf as-knopf-leer",
                            style={"display": "none"} if WEB else None),
                html.Button("Skelett schreiben (nur Achsen)", id="btn-skelett",
                            n_clicks=0, className="as-knopf as-knopf-leer"),
                html.Div(id="creo-status", className="as-hinweis",
                         style={"marginTop": "9px"}),
                html.Div(id="skelett-status", className="as-hinweis",
                         style={"marginTop": "6px"}),
            ]),
        ], spalten="250px"),

        html.Div([
            html.Div(_karte([_ueberschrift("Diese Punkte gehen nach Creo"),
                             dcc.Graph(id="fig-export", **_GRAPH)]),
                     style={"flex": "2 1 0", "minWidth": 0,
                            "marginRight": "14px"}),
            html.Div(_karte([html.Div(id="export-info")]),
                     style={"flex": "1 1 0", "minWidth": "300px"}),
        ], className="as-zeile"),

        html.Div(id="regelkarte"),
        _karte([_ueberschrift("Vorschau der IBL-Datei"),
                html.Pre(id="ibl-vorschau", className="as-code",
                         style={"maxHeight": "300px"})]),

        _fertigungsvorlagen(),
    ])


def _ansicht_unterboden() -> html.Div:
    """Ansicht *Unterboden* — der größte aerodynamische Hebel (M8).

    Oben die Konstruktion und die Fahrzeuglage, darunter was daraus wird,
    ganz unten der DoE-Lauf mit seiner Pareto-Front. Ein Klick auf einen
    Frontpunkt setzt dessen Werte in die Felder oben — damit bleibt das Spec
    der einzige Zustand, und die Variante ist danach ein gewöhnlicher Entwurf.
    """
    return html.Div([
        _leiste("Unterboden", [
            _feld("", dcc.Checklist(
                id="ub-aktiv", value=[],
                options=[{"label": " Unterboden rechnen", "value": "ja"}],
                style={"fontSize": "13px"}),
                "Aus = kein Unterboden im Spec. Ältere Entwürfe behalten "
                "damit ihren Hash."),
            _feld("Vorderkante x [mm]", _zahlenfeld("ub-x", 250.0, 25.0, -500.0, 2000.0),
                  "Ab der Vorderachse, positiv nach hinten."),
            _feld("Kanalbreite [mm]", _zahlenfeld("ub-breite", 700.0, 25.0, 100.0, 1600.0),
                  "Beide Seiten zusammen."),
            _feld("Einlass: Länge [mm]", _zahlenfeld("ub-einlass-l", 150.0, 10.0, 10.0, 1000.0)),
            _feld("Einlass: Höhe [mm]", _zahlenfeld("ub-einlass-h", 110.0, 5.0, 10.0, 400.0)),
            _feld("Kehle: Länge [mm]", _zahlenfeld("ub-kehle-l", 750.0, 25.0, 10.0, 3000.0)),
            _feld("Kehle vorne [mm]", _zahlenfeld("ub-kehle-v", 55.0, 2.5, 5.0, 300.0)),
            _feld("Kehle hinten [mm]", _zahlenfeld("ub-kehle-h", 50.0, 2.5, 5.0, 300.0),
                  "Kleiner als vorne: Die Kehle läuft zusammen."),
            _feld("Diffusorwinkel [°]", _zahlenfeld("ub-diffusor-w", 10.0, 0.5, 0.0, 35.0),
                  "Ohne Rake. Über etwa 15° löst die Strömung ab."),
            _feld("Diffusorlänge [mm]", _zahlenfeld("ub-diffusor-l", 400.0, 25.0, 10.0, 1500.0)),
            _feld("Abdichtung", _zahlenfeld("ub-abdichtung", 0.7, 0.05, 0.05, 1.0),
                  "Seitliches Nachströmen, 1 = dicht. Geschätzt — der erste "
                  "Wert für den CFD-Abgleich."),
        ], spalten="190px"),

        _leiste("Fahrzeuglage — gilt für alle Aeroteile", [
            _feld("Rake [°]", _zahlenfeld("rake", 0.0, 0.1, -3.0, 5.0),
                  "Positiv = hinten höher. Macht den Diffusor steiler."),
            _feld("Drehpunkt x [mm]", _zahlenfeld("rake-x", 0.0, 50.0, -2000.0, 3000.0),
                  "Wo der Rake die Höhe nicht ändert. Um die Vorderachse "
                  "gedreht hebt sich die Kehle mit — der Gewinn schrumpft."),
            _feld("Geschwindigkeit [m/s]", _zahlenfeld("ub-tempo", 20.0, 1.0, 1.0, 60.0),
                  "Nur für die Rechnung, nicht Teil des Entwurfs."),
        ], spalten="220px"),

        html.Div(id="ub-ergebnis"),
        _karte([dcc.Graph(id="fig-ub-schnitt", **_GRAPH)]),
        html.Div([
            html.Div(_karte([dcc.Graph(id="fig-ub-druck", **_GRAPH)]),
                     style={"flex": "3 1 0", "minWidth": 0, "marginRight": "14px"}),
            html.Div(_karte([dcc.Graph(id="fig-ub-kennlinie", **_GRAPH)]),
                     style={"flex": "2 1 0", "minWidth": 0}),
        ], className="as-zeile"),

        _leiste("Versuchsplanung (DoE)", [
            _feld("Varianten", _zahlenfeld("doe-n", 200.0, 50.0, 10.0, 2000.0),
                  "Latin Hypercube über Einlass, Kehle, Diffusor und Rake. "
                  "200 Varianten rechnen in etwa zwei Sekunden."),
            _feld("Ergebnisdatei", dcc.Input(
                id="doe-datei", type="text", value="export/doe_unterboden.yaml",
                className="as-textfeld"),
                "Relativ zum Projektordner. Große Läufe gehören auf die "
                "Kommandozeile: python -m aerostudio.aero.doe"),
            html.Div([
                html.Button("DoE rechnen", id="btn-doe", n_clicks=0,
                            className="as-knopf as-knopf-voll"),
                html.Button("Datei anzeigen", id="btn-doe-laden", n_clicks=0,
                            className="as-knopf as-knopf-leer"),
                html.Div(id="doe-status", className="as-hinweis",
                         style={"marginTop": "9px"}),
            ]),
        ], spalten="240px"),
        _karte([dcc.Graph(id="fig-pareto", **_GRAPH),
                html.Div(id="doe-uebernommen", className="as-hinweis")]),
    ])


def _specs_auf_platte() -> list[Path]:
    """Alle Spec-Dateien unter specs/ - aus dem Programmordner und, im Web,
    aus der Ablage. Relativ zu ihrem Wurzelordner, ohne die Historie."""
    gefunden: dict[str, Path] = {}
    for wurzel in dict.fromkeys([PROJEKT, ablage()]):
        ordner = wurzel / "specs"
        if not ordner.is_dir():
            continue
        for p in sorted(ordner.rglob("*.yaml")):
            if ".historie" not in p.parts:
                gefunden.setdefault(str(p.relative_to(wurzel)), p)
    return [Path(k) for k in sorted(gefunden)]


def _spec_dateien() -> list[dict]:
    """Specs unter specs/ zum Dazunehmen.

    Ohne die Historie, ohne das Spec im Editor selbst (aktuell.yaml) und
    ohne gespeicherte Paketvarianten - die enthalten schon alle Fluegel,
    dazugenommen zaehlten Front- und Heckfluegel doppelt.
    """
    return [{"label": str(p.relative_to("specs")), "value": str(p)}
            for p in _specs_auf_platte()
            if "pakete" not in p.parts and p.name != SPEC_VORGABE.name]


def _ansicht_balance() -> html.Div:
    """Ansicht *Balance* — Frontflügel, Heckflügel und Unterboden zusammen.

    Das Spec im Editor ist immer dabei. Weitere Specs kommen dazu, weil
    Front- und Heckflügel meist in getrennten Dateien stehen. Rake und
    Unterboden kommen aus dem Spec im Editor; hat es keinen Unterboden, der
    erste aus den dazugenommenen.
    """
    return html.Div([
        _leiste("Gesamtfahrzeug", [
            _feld("Weitere Specs", dcc.Dropdown(
                id="bal-specs", multi=True, options=_spec_dateien(), value=[],
                placeholder="z. B. den Heckflügel dazunehmen"),
                "Das Spec im Editor ist immer dabei."),
            _feld("Geschwindigkeit [m/s]", _zahlenfeld("bal-tempo", 20.0, 1.0, 1.0, 60.0)),
            _feld("Zielbalance vorn [%]",
                  _zahlenfeld("bal-ziel", aero_gesamt.zielbalance_aus_datei(),
                              1.0, 0.0, 100.0),
                  "Vorbelegt mit der statischen Achslast vorn aus "
                  "vehicle_ref.yaml (fahrdynamik.achslast_vorne_prozent), "
                  "sobald sie dort steht."),
            html.Div([
                dcc.Checklist(id="bal-nicken", value=["ja"],
                              options=[{"label": " Nickwanderung ±0,5°",
                                        "value": "ja"}],
                              style={"fontSize": "13px"}),
                dcc.Checklist(id="bal-drs", value=[],
                              options=[{"label": " DRS offen (Gerade)",
                                        "value": "ja"}],
                              style={"fontSize": "13px", "marginBottom": "8px"}),
                html.Button("Balance rechnen", id="btn-balance", n_clicks=0,
                            className="as-knopf as-knopf-voll"),
                html.Div("Einige Sekunden je Fahrzustand — die Flügel laufen "
                         "durch die Traglinie.", className="as-hinweis"),
            ]),
        ], spalten="260px"),
        dcc.Loading(html.Div(id="bal-ergebnis"), type="dot"),
        _karte([dcc.Graph(id="fig-balance", **_GRAPH)]),
        _karte([dcc.Graph(id="fig-wanderung", **_GRAPH)]),

        _leiste("Paket optimieren (DoE)", [
            _feld("Varianten", _zahlenfeld("paket-n", 200.0, 50.0, 10.0, 5000.0),
                  "Anstellwinkel aller Flügel ±3°, Kehle, Diffusor und Rake. "
                  "Ziele: Abtrieb, Abstand zur Zielbalance, Nickwanderung."),
            _feld("", dcc.Checklist(
                id="paket-groesse", value=[],
                options=[{"label": " Flügelgröße mitoptimieren", "value": "ja"}],
                style={"fontSize": "13px"}),
                "Sehne −20/+25 %, Halbspannweite ±20 %. Die Kennfelder "
                "werden vierdimensional — die erste Rechnung dauert einige "
                "Minuten, danach Sekunden."),
            _feld("Ergebnisdatei", dcc.Input(
                id="paket-datei", type="text", value="export/doe_paket.yaml",
                className="as-textfeld"),
                "Kommandozeile: python -m aerostudio.aero.paket"),
            html.Div([
                html.Button("Paket optimieren", id="btn-paket", n_clicks=0,
                            className="as-knopf as-knopf-voll"),
                html.Button("Datei anzeigen", id="btn-paket-laden", n_clicks=0,
                            className="as-knopf as-knopf-leer"),
                html.Div("Beim ersten Mal etwa eine Minute: Jeder Flügel "
                         "bekommt ein Kennfeld aus der echten Rechnung. "
                         "Danach dauern die Varianten Sekunden.",
                         className="as-hinweis"),
            ]),
        ], spalten="260px"),
        dcc.Loading(html.Div(id="paket-status"), type="dot"),
        _karte([dcc.Graph(id="fig-paket", **_GRAPH),
                html.Div(id="paket-variante"),
                html.Button("Variante als Paket-Spec speichern",
                            id="btn-paket-speichern", n_clicks=0,
                            className="as-knopf as-knopf-leer",
                            style={"marginTop": "8px"}),
                html.Div(id="paket-gespeichert", className="as-hinweis")]),
        dcc.Store(id="paket-wahl"),
    ])


def _ansicht_regeln() -> html.Div:
    """Ansicht *Fahrzeug & Regeln* — das „Fertig, wenn" von M2.

    Die Fachlogik dahinter steht seit M2: `regeln/pruefung.py` prüft über den
    gesamten Fahrzustands-Envelope, und die Befunde erschienen bisher als
    Karte im Creo-Reiter. Was fehlte, war das Bild dazu. Eine Ampel sagt
    „250 mm überschritten", aber nicht, wo — und genau das ist die Frage,
    die sich stellt, sobald sie rot wird.
    """
    return html.Div([
        _leiste("Fahrzustand", [
            _feld("Ausfedern [mm]",
                  _zahlenfeld("zustand-hoch", 24.35, 2.5, 0.0, 120.0),
                  "Höchste Lage des Flügels. Hier werden die Höhengrenzen "
                  "kritisch. Vorgabe ist der Radhub vorne aus den "
                  "RSP26-Kinematikexporten."),
            _feld("Einfedern und Nicken [mm]",
                  _zahlenfeld("zustand-tief", 24.35, 2.5, 0.0, 120.0),
                  "Tiefste Lage. Hier wird die Bodenfreiheit kritisch. "
                  "Beim Bremsen kommt das Nicken dazu."),
            _feld("Regelstand", dcc.Dropdown(
                id="regelstand", clearable=False,
                options=[{"label": "FS Rules 2027 v1.0", "value": "2027"}],
                value=regeln.AKTUELL),
                "Der einzige Regelstand im Werkzeug. Original: "
                "AERO/FS_Rules_2027_v1.0.pdf."),
        ], spalten="240px"),

        html.Div(id="regelampel"),

        _karte([dcc.Graph(id="fig-seitenansicht", **_GRAPH)]),
        _karte([dcc.Graph(id="fig-draufsicht", **_GRAPH)]),
    ])


def _webbanner():
    if not WEB:
        return html.Div()
    return html.Div(
        "Web-Version: Gespeichertes und Exporte liegen nur vorübergehend auf "
        "dem Server und werden mit allen Nutzern geteilt. Entwürfe mit "
        "\u201eHerunterladen\u201c sichern und über Projekt \u2192 \u201eEntwurf "
        "öffnen\u201c wieder hochladen. Creo-Export: IBL-Dateien über "
        "\u201eExporte als ZIP\u201c laden.",
        className="as-status-hinweis",
        style={"padding": "8px 24px", "background": "#fff4e0", "fontSize": "13px"})


def _alle_specs() -> list[dict]:
    """Alle Specs unter specs/ zum Oeffnen - auch aktuell.yaml und Pakete."""
    return [{"label": str(p.relative_to("specs")), "value": str(p)}
            for p in _specs_auf_platte()]


def _ansicht_projekt() -> html.Div:
    return html.Div([
        _karte([_ueberschrift("Aktueller Stand"),
                html.Div(id="projekt-info", style={"fontSize": "13px"})]),

        _karte([
            _ueberschrift("Entwurf öffnen"),
            html.Div("Lädt ein gespeichertes Spec in alle Felder — den eigenen "
                     "Stand (aktuell.yaml), ein Beispiel oder eine "
                     "Paketvariante. Beim Start wird aktuell.yaml automatisch "
                     "geöffnet.", className="as-hinweis",
                     style={"marginBottom": "9px"}),
            dcc.Dropdown(id="oeffnen-datei", options=_alle_specs(),
                         placeholder="Spec wählen"),
            html.Button("Öffnen", id="btn-oeffnen", n_clicks=0,
                        className="as-knopf as-knopf-voll",
                        style={"marginTop": "8px"}),
            dcc.Upload(id="spec-hochladen", accept=".yaml,.yml",
                       children=html.Div(["Oder eine Spec-Datei hierher ziehen / ",
                                          html.A("vom Rechner wählen")]),
                       style={"marginTop": "10px", "padding": "12px",
                              "border": "1px dashed #c8ccd4", "borderRadius": "6px",
                              "textAlign": "center", "fontSize": "13px",
                              "cursor": "pointer"}),
            html.Div(id="oeffnen-status", className="as-hinweis",
                     style={"marginTop": "9px"}),
        ]),
        _karte([
            _ueberschrift("Exporte herunterladen"),
            html.Div("Alles, was das Werkzeug geschrieben hat — IBL, DXF, "
                     "Familientabelle, DoE-Ergebnisse, Reports — als eine "
                     "ZIP-Datei.", className="as-hinweis",
                     style={"marginBottom": "9px"}),
            html.Button("Exporte als ZIP", id="btn-export-zip", n_clicks=0,
                        className="as-knopf as-knopf-leer"),
            dcc.Download(id="export-zip"),
            html.Div(id="export-zip-status", className="as-hinweis",
                     style={"marginTop": "9px"}),
        ]),
        _karte([
            _ueberschrift("Frühere Stände"),
            html.Div("Jedes Speichern, bei dem sich etwas geändert hat, legt "
                     "den vorherigen Stand hier ab. Zurückholen lässt sich "
                     "wieder zurückholen — ein Fehlgriff ist also keiner.",
                     className="as-hinweis", style={"marginBottom": "9px"}),
            html.Div(id="historienliste"),
            html.Div(id="historien-status", className="as-hinweis",
                     style={"marginTop": "9px"}),
        ]),
        _karte([
            _ueberschrift("Report für Design-Jury und Technical Inspection"),
            html.Div("Ein PDF mit Regelkonformität, Geometrie, Aerodynamik, "
                     "Unterboden und Balance. Die im Reiter Balance gewählten "
                     "Specs, Geschwindigkeit und Zielbalance gehen mit ein. "
                     "Dauert mit Aerodynamik etwa eine Viertelminute je Flügel.",
                     className="as-hinweis", style={"marginBottom": "9px"}),
            dcc.Checklist(id="report-aero", value=["ja"],
                          options=[{"label": " mit Aerodynamik", "value": "ja"}],
                          style={"fontSize": "13px", "marginBottom": "8px"}),
            html.Button("Report als PDF", id="btn-report", n_clicks=0,
                        className="as-knopf as-knopf-voll"),
            dcc.Loading(html.Div(id="report-status", className="as-hinweis",
                                 style={"marginTop": "9px"}), type="dot"),
            dcc.Download(id="report-download"),
        ]),
        _karte([
            _ueberschrift("AeroSpec"),
            html.Div("Das hier ist der gesamte Zustand des Programms. Genau diese "
                     "Datei wird gespeichert und liegt im Git.",
                     className="as-hinweis", style={"marginBottom": "9px"}),
            html.Pre(id="spec-yaml", className="as-code",
                     style={"maxHeight": "500px"}),
        ]),
    ])


def layout() -> html.Div:
    marke = [k for k in (_logo(), html.Div([
        html.Div("Aero Studio", className="as-wortmarke"),
        html.Div("Rennschmiede Pforzheim", className="as-untertitel"),
    ])) if k is not None]

    return html.Div([
        dcc.Store(id="spec"),
        # Was ein geoeffnetes Spec mitbringt und kein Bedienfeld hat (siehe
        # _baue_spec). Leer, solange nichts geoeffnet wurde.
        dcc.Store(id="spec-basis"),
        # Beim Seitenaufruf: welche Datei automatisch geoeffnet wird.
        dcc.Store(id="spec-start", data=str(SPEC_VORGABE) if SPEC_VORGABE.is_file() else None),
        # Merkt sich je Verfahren die zuletzt benutzten Werte. Bewusst nur
        # Bedienkomfort und nicht Teil des Spec: Es beschreibt nicht den
        # Entwurf, sondern die Gewohnheit des Bearbeiters.
        dcc.Store(id="verfahrensspeicher", data={}),
        # Der zuletzt gerechnete Vorschlag, damit der Uebernehmen-Knopf
        # ihn anwenden kann, ohne noch einmal zu rechnen.
        dcc.Store(id="vorschlag"),
        # Die Kombinationen aus dem Generator, damit sich eine davon
        # uebernehmen laesst, ohne noch einmal zu rechnen.
        dcc.Store(id="kombinationen"),

        html.Div([
            html.Div(marke, className="as-marke"),
            html.Div([
                html.Span(id="kopf-status"),
                html.Span(id="kopf-hash", className="as-hash"),
                html.Button("Spec speichern", id="btn-speichern", n_clicks=0,
                            className="as-knopf as-knopf-klein"),
                html.Button("Herunterladen", id="btn-spec-download", n_clicks=0,
                            className="as-knopf as-knopf-klein",
                            title="Den Entwurf als YAML-Datei auf den eigenen "
                                  "Rechner laden"),
                dcc.Download(id="spec-download"),
            ], className="as-kopf-rechts"),
        ], className="as-kopf"),
        _webbanner(),
        html.Div(className="as-streifen"),

        dcc.Tabs(id="reiter", value="profil", className="as-reiter", children=[
            dcc.Tab(label="Profil", value="profil"),
            dcc.Tab(label="Flügel", value="fluegel"),
            dcc.Tab(label="Kaskade", value="kaskade"),
            dcc.Tab(label="Unterboden", value="unterboden"),
            dcc.Tab(label="Balance", value="balance"),
            dcc.Tab(label="Fahrzeug & Regeln", value="regeln"),
            dcc.Tab(label="Creo", value="creo"),
            dcc.Tab(label="Projekt", value="projekt"),
        ]),

        # Alle Ansichten stehen dauerhaft hier, der Reiter blendet nur um.
        html.Div([
            html.Div(_profilleiste(), id="block-profil"),
            html.Div(_ansicht_profil(), id="view-profil"),
            html.Div(_fluegelgeometrie(), id="block-geometrie"),
            html.Div(_ansicht_fluegel(), id="view-fluegel"),
            html.Div(_ansicht_kaskade(), id="view-kaskade"),
            html.Div(_ansicht_unterboden(), id="view-unterboden"),
            html.Div(_ansicht_balance(), id="view-balance"),
            html.Div(_ansicht_regeln(), id="view-regeln"),
            html.Div(_ansicht_creo(), id="view-creo"),
            html.Div(_ansicht_projekt(), id="view-projekt"),
        ], className="as-inhalt"),
    ])


# ------------------------------------------------------------------ Callbacks

def _sperrseite(status) -> html.Div:
    """Was ohne gueltige Lizenz statt der Oberflaeche erscheint."""
    zeilen = [html.Div(status.grund, className="as-status-fehler",
                       style={"fontSize": "15px", "marginBottom": "12px"})]
    if status.inhaber:
        zeilen.append(html.Div(f"Lizenzinhaber: {status.inhaber}",
                               className="as-hinweis"))
    if WEB:
        zeilen.append(html.P(
            "Diese Web-Version ist gesperrt, bis der Betreiber eine neue "
            "Lizenz hinterlegt.", style={"marginTop": "12px"}))
    else:
        zeilen += [
            html.P("So geht es weiter:", style={"marginTop": "14px",
                                               "fontWeight": 600}),
            html.Ol([
                html.Li("Eine neue Lizenzdatei beim Aero-Teamleiter anfordern."),
                html.Li(["Die Datei ", html.Code(_lizenz.DATEINAME),
                         " in diesen Ordner legen: ",
                         html.Code(str(_lizenz.PROGRAMMORDNER))]),
                html.Li("Diese Seite neu laden (F5)."),
            ]),
        ]
    return html.Div([
        html.Div(className="as-streifen"),
        html.Div(_karte([
            html.H2("Aero Studio ist gesperrt", style={"marginTop": 0}),
            *zeilen,
        ]), style={"maxWidth": "640px", "margin": "60px auto", "padding": "0 16px"}),
    ])


def _lizenzbanner(status):
    """Hinweis in den letzten Tagen vor dem Ablauf."""
    if not status.laeuft_bald_ab:
        return None
    return html.Div(
        f"{status.kurztext()}. Rechtzeitig eine neue Lizenz beim "
        f"Aero-Teamleiter anfordern - danach ist das Programm gesperrt.",
        className="as-status-fehler",
        style={"padding": "8px 24px", "background": "#fdecea", "fontSize": "13px"})


def _seite():
    """Die Seite je Aufruf: ohne gueltige Lizenz nur die Sperrseite.

    Bewusst bei JEDEM Seitenaufruf geprueft und nicht einmal beim Start -
    sonst liefe ein Server, der vor dem Ablauf gestartet wurde, einfach
    weiter.
    """
    status = _lizenz.pruefe()
    if not status.gueltig:
        return _sperrseite(status)
    banner = _lizenzbanner(status)
    return html.Div([banner, layout()]) if banner else layout()


app = Dash(__name__, title="Aero Studio")
# Einmal aufbauen, unabhaengig von der Lizenz: Dabei melden die Zahlenfelder
# ihre Schrittweiten an (_SCHRITTE). Frueher geschah das nebenbei, weil Dash
# das Layout beim Zuweisen einmal aufruft - ohne Lizenz kaeme dort aber nur
# die Sperrseite heraus.
layout()
app.layout = _seite


@app.server.before_request
def _lizenz_am_server():
    """Ohne Lizenz nimmt der Server keine Rechenauftraege an.

    Die Sperrseite allein reicht nicht: Wer die Oberflaeche aus einem
    frueheren Aufruf noch offen hat oder die Anfragen von Hand schickt,
    wuerde sonst weiter rechnen und exportieren.
    """
    from flask import request

    if request.method == "POST" and request.path.endswith("_dash-update-component"):
        status = _lizenz.pruefe()
        if not status.gueltig:
            return ({"fehler": f"Aero Studio ist gesperrt. {status.grund}"}, 403)
    return None


ANSICHTEN = ("profil", "fluegel", "kaskade", "unterboden", "balance", "regeln",
             "creo", "projekt")


# Gemeinsame Bloecke und die Reiter, in denen sie erscheinen. Die Kaskade
# braucht beides: Das Hauptelement ist Profil und Fluegel zugleich.
BLOECKE = {"block-profil": ("profil", "kaskade"),
           "block-geometrie": ("fluegel", "kaskade")}


@app.callback(*[Output(f"view-{r}", "style") for r in ANSICHTEN],
              *[Output(b, "style") for b in BLOECKE],
              Input("reiter", "value"))
def _reiter_umblenden(reiter):
    an, aus = {"display": "block"}, {"display": "none"}
    return (tuple(an if reiter == r else aus for r in ANSICHTEN)
            + tuple(an if reiter in reiter_liste else aus
                    for reiter_liste in BLOECKE.values()))


@app.callback(Output("quelle-katalog", "style"), Output("quelle-naca", "style"),
              Input("quelle", "value"))
def _quelle_umschalten(quelle):
    an, aus = {"display": "block"}, {"display": "none"}
    return (an, aus) if quelle == "datei" else (aus, an)


@app.callback(Output("block-endplatte-hoehe", "style"),
              Output("block-endplatte-geometrie", "style"),
              Input("endplattenart", "value"))
def _endplatte_umschalten(art):
    an, aus = {"display": "block"}, {"display": "none"}
    return (an if art == "hoehe" else aus,
            an if art == "geometrie" else aus)


@app.callback(Output("endplattenmasse", "children"), Input("spec", "data"))
def _endplattenmasse_zeigen(daten):
    """Was aus den Ueberstaenden wird - in Millimetern, nicht in Absichten.

    Die Felder geben Ueberstaende an, gebaut wird eine Platte mit konkreten
    Massen. Ohne diese Anzeige muesste man exportieren und in Creo nachmessen,
    um zu sehen, ob die Platte 120 oder 300 mm hoch geworden ist - und genau
    diese Hoehe ist es, mit der die Abtriebsrechnung arbeitet.
    """
    if not daten:
        return ""
    try:
        element = AeroSpec.model_validate(daten).elemente[0]
        if element.endplatte is None or element.spannweite is None:
            return ""

        stapel = _elementstapel(element)
        m = geo_endplatte.masse(stapel, element.endplatte)

        eintraege = [
            (f"{m.laenge:.0f} × {m.hoehe:.0f} mm", "Länge × Höhe"),
            (f"{m.z_unten:.0f} … {m.z_oben:.0f} mm", "Unterkante bis Oberkante"),
            (f"{m.flaeche / 100:.0f} cm²", "Seitenansicht"),
            (f"{m.y_aussen:.0f} mm", "äußerster Punkt, |y|"),
        ]
        if m.footplate_breite > 0.0:
            eintraege.append((f"{m.footplate_breite:.0f} mm",
                              "Footplate nach innen"))

        return _karte([
            _ueberschrift("Daraus wird gebaut"),
            html.Div([html.Div([html.Div(gross, className="as-grosszahl"),
                                html.Div(klein, className="as-hinweis")])
                      for gross, klein in eintraege],
                     className="as-leiste",
                     style={"gridTemplateColumns":
                            "repeat(auto-fit, minmax(160px, 1fr))"}),
            html.Div(f"Die Abtriebsrechnung arbeitet mit {m.hoehe:.0f} mm "
                     f"Endplattenhöhe — sie fällt aus dieser Geometrie ab und "
                     f"wird nicht getrennt eingegeben.",
                     className="as-hinweis", style={"marginTop": "8px"}),
        ])
    except Exception as fehler:
        return _fehlerkarte(fehler)


@app.callback(
    Output(wert(MATCH), "value"),
    Input({"typ": "minus", "feld": MATCH}, "n_clicks"),
    Input({"typ": "plus", "feld": MATCH}, "n_clicks"),
    State(wert(MATCH), "value"),
    State(wert(MATCH), "min"), State(wert(MATCH), "max"),
    prevent_initial_call=True)
def _schrittweise(_minus, _plus, aktuell, minimum, maximum):
    """Eine Schaltflaeche weiter oder zurueck - fuer alle Zahlenfelder zugleich."""
    ausloeser = callback_context.triggered_id
    if not isinstance(ausloeser, dict):
        return no_update
    schritt = _SCHRITTE.get(ausloeser.get("feld"), 1.0)
    return schritt_rechnen(aktuell, schritt, ausloeser["typ"], minimum, maximum)


def schritt_rechnen(aktuell, schritt, richtung: str,
                    minimum=None, maximum=None) -> float:
    """Einen Schritt weiter oder zurueck, begrenzt und ohne Gleitkommareste.

    Ohne das Runden entstehen beim wiederholten Klicken Werte wie
    0.30000000000000004, die dann so im Spec und in der IBL landen.
    """
    schritt = float(schritt or 1.0)
    neu = float(aktuell or 0.0) + (schritt if richtung == "plus" else -schritt)
    if minimum is not None:
        neu = max(neu, float(minimum))
    if maximum is not None:
        neu = min(neu, float(maximum))
    stellen = max(0, -int(math.floor(math.log10(abs(schritt))))) + 1
    return round(neu, stellen)


def kaskade_aus_tabelle(zeilen) -> list[Kaskadenstufe]:
    """Macht aus den Tabellenzeilen die Flapliste.

    Unvollstaendige Zeilen werden uebersprungen statt abgelehnt - wer eine
    Zeile hinzufuegt und noch tippt, soll keine Fehlermeldung sehen. Werte
    ausserhalb des Gueltigen werden geklemmt, damit ein Tippfehler nicht die
    ganze Oberflaeche in eine Fehlermeldung schickt.
    """
    stufen = []
    for zeile in (zeilen or []):
        profil = (zeile.get("profil") or "").strip()
        if not profil:
            continue

        def zahl(schluessel, vorgabe, unten, oben):
            try:
                return min(max(float(zeile.get(schluessel)), unten), oben)
            except (TypeError, ValueError):
                return vorgabe

        def wahlweise(schluessel, unten, oben):
            # Leer heisst: nicht begrenzt. Eine leere Zelle kommt als None
            # oder als leerer Text an.
            roh = zeile.get(schluessel)
            if roh is None or (isinstance(roh, str) and not roh.strip()):
                return None
            try:
                return min(max(float(roh), unten), oben)
            except (TypeError, ValueError):
                return None

        y_von = wahlweise("y_von", 0.0, 5000.0)
        y_bis = wahlweise("y_bis", 0.0, 5000.0)
        if y_von is not None and y_bis is not None and y_bis <= y_von:
            # Tippfehler: lieber bis ganz aussen als eine Fehlermeldung.
            y_bis = None

        stufen.append(Kaskadenstufe(
            profil=profil,
            sehne=zahl("sehne", 0.35, 0.05, 1.0),
            winkel=zahl("winkel", -20.0, -60.0, 60.0),
            spalt=zahl("spalt", 0.015, 0.002, 0.2),
            ueberlappung=zahl("ueberlappung", 0.02, -0.2, 0.2),
            y_von=y_von, y_bis=y_bis,
            winkel_aussen=wahlweise("winkel_aussen", -60.0, 60.0),
            drs_winkel=wahlweise("drs_winkel", -60.0, 60.0)))
    return stufen


def _kaskadendaten(stufen) -> list[dict]:
    return [{"profil": k.profil, "sehne": round(k.sehne, 3),
             "winkel": round(k.winkel, 1), "spalt": round(k.spalt, 4),
             "ueberlappung": round(k.ueberlappung, 4),
             "y_von": k.y_von, "y_bis": k.y_bis,
             "winkel_aussen": k.winkel_aussen,
             "drs_winkel": k.drs_winkel} for k in stufen]


def _vorgaben(stufen) -> list:
    """Aus den Spec-Stufen die Vorgaben fuer die Geometrie."""
    return [geo_kaskade.Kaskadenvorgabe(
        profil=profil_aus_datei(k.profil), sehne_faktor=k.sehne,
        winkel_relativ=k.winkel, spalt=k.spalt, ueberlappung=k.ueberlappung,
        name=f"Flap {i}", y_von=k.y_von, y_bis=k.y_bis,
        winkel_aussen=k.winkel_aussen)
        for i, k in enumerate(stufen, start=1)]


def profil_aus_datei(datei: str):
    """Laedt ein Flapprofil und spiegelt es fuer Abtrieb.

    Katalogdatei oder "NACA xxxx" - dieselben beiden Quellen wie im Reiter
    Profil. Gespiegelt, weil Katalogprofile aus dem Flugzeugbau stammen und
    fuer Auftrieb gezeichnet sind - am Rennwagen ist Abtrieb der Normalfall.
    """
    from ..geometrie.profil import Profil

    text = (datei or "").strip()
    if text.upper().startswith("NACA"):
        ziffern = "".join(z for z in text if z.isdigit())
        if len(ziffern) != 4:
            raise ValueError(f"„{datei}“ ist kein vierstelliges NACA-Profil.")
        woelbung, lage, dicke = int(ziffern[0]), int(ziffern[1]), int(ziffern[2:])
        return Profil.aus_naca(woelbung / 100.0, (lage or 4) / 10.0,
                               dicke / 100.0).gespiegelt()
    return Profil.aus_dat(KATALOG / text).gespiegelt()


# Versatz je Entwurf, damit nicht jeder Callback die ganze Kaskade neu baut.
_LAGE_ZWISCHENSPEICHER: dict[str, float] = {}


def tiefster_punkt(element) -> float:
    """Der tiefste Punkt des ganzen Fluegels bei Hoehenversatz null, in mm.

    Ueber alle Schnitte und alle Elemente samt Flaps. Bei einem angestellten,
    verwundenen Abtriebsfluegel liegt er selten an der Wurzelsehne - meist an
    einer Hinterkante irgendwo ueber die Spannweite, bei steilen Flaps an
    deren Hinterkante.
    """
    haupt = profil_fuer(element)
    vorgaben = _vorgaben(element.kaskade)
    if element.spannweite is None:
        elemente = geo_kaskade.platziere(haupt, element.sehne,
                                         element.anstellwinkel, vorgaben,
                                         punkte=80)
        return float(min(e.punkte[:, 1].min() for e in elemente))
    if vorgaben:
        stapel = spannweite.kaskadenschnitte(
            haupt, element.spannweite, element.sehne, element.anstellwinkel,
            vorgaben, 40)
        return float(min(s.hoehe_min for st in stapel for s in st))
    stapel = spannweite.schnitte(haupt, element.spannweite, element.sehne,
                                 element.anstellwinkel, 80)
    return float(min(s.hoehe_min for s in stapel))


def _lage(element) -> tuple[float, float, float]:
    """Die Lage fuer die Geometrie - `pos_z` meint den TIEFSTEN Punkt.

    Jannis: "die Hoehe ueber dem Boden waehlt nicht den tiefsten Punkt". Die
    Geometriefunktionen verschieben den Wurzelschnitt um `lage`. Hier wird der
    Versatz so bestimmt, dass der tiefste Punkt des ganzen Fluegels genau auf
    der eingegebenen Hoehe liegt - so misst auch das Reglement die
    Bodenfreiheit (T 2.2.1).
    """
    schluessel = json.dumps(element.model_dump(
        mode="json", include={"profil", "wirkrichtung", "sehne",
                              "anstellwinkel", "spannweite", "kaskade"}),
        sort_keys=True)
    if schluessel not in _LAGE_ZWISCHENSPEICHER:
        if len(_LAGE_ZWISCHENSPEICHER) > 64:
            _LAGE_ZWISCHENSPEICHER.clear()
        _LAGE_ZWISCHENSPEICHER[schluessel] = tiefster_punkt(element)
    return (element.pos_x, element.pos_y,
            element.pos_z - _LAGE_ZWISCHENSPEICHER[schluessel])


def spannweite_aus_tabelle(zeilen, schnitte: int = 13) -> Spannweite:
    """Macht aus den Tabellenzeilen eine gueltige Spannweitenverteilung.

    Leere und unvollstaendige Zeilen werden uebersprungen statt abgelehnt: Wer
    eine Zeile hinzufuegt und noch nicht ausgefuellt hat, soll nicht sofort
    eine Fehlermeldung sehen. Bleibt gar nichts uebrig, greift die Vorgabe.
    """
    stellen = []
    for zeile in (zeilen or []):
        try:
            y = float(zeile.get("y"))
        except (TypeError, ValueError):
            continue

        def zahl(schluessel, vorgabe):
            try:
                return float(zeile.get(schluessel))
            except (TypeError, ValueError):
                return vorgabe

        stellen.append(Stuetzstelle(
            y=abs(y), sehne=max(zahl("sehne", 1.0), 1e-3),
            verwindung=zahl("verwindung", 0.0),
            z=zahl("z", 0.0), x=zahl("x", 0.0)))

    # Doppelte Spannweitenpositionen faengt das Datenmodell ab. Hier wird die
    # spaetere Zeile bevorzugt - beim Tippen entsteht ein Duplikat sonst
    # sofort und macht die Tabelle unbenutzbar.
    einmalig = {}
    for st in stellen:
        einmalig[round(st.y, 6)] = st
    stellen = [einmalig[k] for k in sorted(einmalig)]

    if not stellen:
        return Spannweite.frontfluegel_aussen()
    if len(stellen) == 1:
        stellen.append(Stuetzstelle(y=stellen[0].y + 1.0, sehne=stellen[0].sehne,
                                    verwindung=stellen[0].verwindung,
                                    z=stellen[0].z, x=stellen[0].x))
    return Spannweite(stuetzstellen=stellen, schnitte=int(schnitte))


def _elementstapel(element, punkte: int = 40) -> list:
    """Die Schnittstapel aller Elemente, Hauptelement zuerst.

    Eine Kaskade wird ueber `kaskadenschnitte` gebaut, ein einzelnes Element
    ueber `schnitte`. Beide liefern dasselbe Format, damit alles Weitere
    nicht zwischen den Faellen unterscheiden muss.
    """
    profil = profil_fuer(element)
    if element.kaskade:
        # ueber _vorgaben und nicht direkt: Die Kaskadenstufen im Spec sind
        # ein anderes Datenmodell als die Vorgaben der Geometrie - sie nennen
        # das Flapprofil als DATEINAME, nicht als geladenes Profil. Ein
        # direkt durchgereichtes Spec-Objekt fliegt erst auf, wenn jemand
        # eine Kaskade anlegt, denn ohne Flaps ist die Liste leer.
        return spannweite.kaskadenschnitte(
            profil, element.spannweite, element.sehne, element.anstellwinkel,
            _vorgaben(element.kaskade), punkte, lage=_lage(element))
    return [spannweite.schnitte(
        profil, element.spannweite, element.sehne, element.anstellwinkel,
        punkte, lage=_lage(element))]


def _endplattenhoehe(element, stapel_je_element=None) -> float:
    """Die Endplattenhoehe, mit der gerechnet wird - aus einer Hand.

    Frueher zog jede Rechnung diese Zahl direkt aus dem Bedienfeld. Das war
    doppelt unschoen: Der Wert lebte nur im Widget und nicht im Spec, und mit
    der Geometrie gaebe es ihn jetzt an zwei Stellen. Hier faellt die
    Entscheidung einmal, und `geometrie.endplatte.wirksame_hoehe` trifft sie.

    Der Schnittstapel wird nur gebaut, wenn er gebraucht wird - ohne
    Geometrie kostet die Auskunft nichts.
    """
    if element.endplatte is None:
        return float(element.endplattenhoehe or 0.0)
    return geo_endplatte.wirksame_hoehe(
        element, stapel_je_element or _elementstapel(element))


def _endplatte_aus_feldern(art, dicke, vorne, hinten, oben, unten,
                           fuss_breite, fuss_hoehe) -> Endplatte | None:
    """Baut das Endplattenmodell aus den Bedienfeldern.

    Nur bei Art "geometrie" entsteht etwas. Bei "hoehe" und "keine" bleibt es
    None - die blosse Hoehe ist ein eigenes Feld am Element, weil sie eben
    KEINE Geometrie ist und auch nicht so tun soll.
    """
    if art != "geometrie":
        return None

    breite = float(fuss_breite or 0.0)
    return Endplatte(
        dicke=float(dicke or 4.0),
        ueberstand_vorne=float(0.0 if vorne is None else vorne),
        ueberstand_hinten=float(0.0 if hinten is None else hinten),
        ueberstand_oben=float(0.0 if oben is None else oben),
        ueberstand_unten=float(0.0 if unten is None else unten),
        footplate=(Footplate(breite=breite,
                             hoehe=float(25.0 if fuss_hoehe is None
                                         else fuss_hoehe))
                   if breite > 0.0 else None),
    )


def _baue_spec(quelle, katalogdatei, w, lage, dicke, wirkrichtung, sehne, aoa,
               verfahren, wandstaerke, kern, klebespalt, entwurfsname,
               stuetzstellen, schnittzahl, pos_x, pos_z,
               kaskadenzeilen,
               endplattenart, ep_dicke, ep_vorne, ep_hinten, ep_oben,
               ep_unten, ep_fuss_breite, ep_fuss_hoehe,
               endplattenhoehe,
               ub_aktiv, ub_x, ub_breite, ub_einlass_l, ub_einlass_h,
               ub_kehle_l, ub_kehle_v, ub_kehle_h, ub_diffusor_w,
               ub_diffusor_l, ub_abdichtung, rake, rake_x,
               basis=None) -> AeroSpec:
    """Sammelt die Bedienelemente zu einem gueltigen Spec.

    Einzige Stelle, an der aus Bedienelementen Fachdaten werden - alles Weitere
    arbeitet nur noch mit dem Spec.

    `basis` traegt, was ein geoeffnetes Spec mitbringt und wofuer es kein
    Bedienfeld gibt: Projektname und Bearbeiter, Exporteinstellungen, die
    Fertigungsdetails, id, pos_y und Fertigung des Elements. Ohne sie
    haette ein geoeffneter Entwurf einen anderen Spec-Hash als seine Datei.
    """
    spec = AeroSpec.beispiel()
    element = spec.elemente[0]
    basis = basis or {}
    if basis.get("meta"):
        spec.meta = type(spec.meta).model_validate(basis["meta"])
    if basis.get("export"):
        spec.export = type(spec.export).model_validate(basis["export"])
    if basis.get("element_id"):
        element.id = basis["element_id"]
    element.pos_y = float(basis.get("pos_y") or 0.0)
    if basis.get("element_fertigung"):
        element.fertigung = Fertigung.model_validate(basis["element_fertigung"])
    if quelle == "naca":
        element.profil = ProfilNaca(
            woelbung=(0.0 if w is None else w) / 100.0,
            woelbungslage=(lage or 40) / 100.0,
            dicke=(dicke or 12) / 100.0)
    else:
        element.profil = ProfilAusDatei(datei=katalogdatei or "e423.dat")
    element.name = (entwurfsname or "").strip()
    element.wirkrichtung = Wirkrichtung(wirkrichtung or "abtrieb")
    element.sehne = float(sehne or 250.0)
    element.anstellwinkel = float(0.0 if aoa is None else aoa)
    # Die Spannweite steht immer im Spec, auch wenn gerade nur eine Kurve
    # ausgegeben wird. So geht die Einstellung beim Umschalten nicht verloren
    # - und der Regelcheck kann rechnen, ohne dass man erst exportieren muss.
    element.spannweite = spannweite_aus_tabelle(stuetzstellen,
                                               int(schnittzahl or 13))
    element.kaskade = kaskade_aus_tabelle(kaskadenzeilen)
    # Im Werkzeug zeigt x nach hinten, im Bedienfeld wird nach VORNE gefragt -
    # "600 mm vor der Vorderachse" ist die Sprache, in der ein Aeroteam denkt.
    element.pos_x = -float(pos_x if pos_x is not None else 600.0)
    element.pos_z = float(pos_z if pos_z is not None else 90.0)

    element.endplatte = _endplatte_aus_feldern(
        endplattenart, ep_dicke, ep_vorne, ep_hinten, ep_oben, ep_unten,
        ep_fuss_breite, ep_fuss_hoehe)
    # Die blosse Hoehe wirkt nur in der Betriebsart "hoehe". In jeder
    # anderen steht im Spec eine Null - der eingetippte Wert bleibt im
    # Bedienfeld stehen und kommt beim Zurueckschalten von dort wieder.
    # (Der Kommentar behauptete bis zum 26.09.2026, der Wert stehe immer im
    # Spec. Er stand dort nicht, und das Spec ist die Wahrheit.)
    element.endplattenhoehe = (
        float(endplattenhoehe or 0.0) if endplattenart == "hoehe" else 0.0)

    # Unterboden nur, wenn angehakt. Sonst None - und damit behalten alle
    # Entwuerfe ohne Unterboden ihren Hash (siehe AeroSpec.hash).
    def zahl(wert, vorgabe):
        return float(vorgabe if wert is None else wert)

    if ub_aktiv:
        spec.unterboden = Unterboden(
            x_start=zahl(ub_x, 250.0), breite=zahl(ub_breite, 700.0),
            einlass_laenge=zahl(ub_einlass_l, 150.0),
            einlass_hoehe=zahl(ub_einlass_h, 110.0),
            kehle_laenge=zahl(ub_kehle_l, 750.0),
            kehle_hoehe_vorne=zahl(ub_kehle_v, 55.0),
            kehle_hoehe_hinten=zahl(ub_kehle_h, 50.0),
            diffusor_winkel=zahl(ub_diffusor_w, 10.0),
            diffusor_laenge=zahl(ub_diffusor_l, 400.0),
            abdichtung=zahl(ub_abdichtung, 0.7))
    spec.lage = Fahrzeuglage(rake_grad=zahl(rake, 0.0),
                             drehpunkt_x=zahl(rake_x, 0.0))

    spec.fertigung = Fertigung.model_validate({
        **(basis.get("fertigung") or {}),
        "verfahren": verfahren or "unbestimmt",
        "wandstaerke": float(wandstaerke or 0.6),
        "kern": float(0.0 if kern is None else kern),
        "klebespalt": float(0.0 if klebespalt is None else klebespalt)})
    return spec


def felder_aus_spec(spec: AeroSpec) -> tuple[list, dict, list[str]]:
    """Die Umkehrung von `_baue_spec`: Feldwerte in der Reihenfolge von
    `_EINGABEN` (ohne die Basis), die Basis und Hinweise auf alles, was der
    Editor nicht abbilden kann.

    Der Editor kennt EIN Element. Ein Paket-Spec mit Front- und Heckfluegel
    wird mit dem ersten geoeffnet - das sagt der Hinweis.
    """
    if not spec.elemente:
        raise ValueError("Das Spec enthält kein Element.")
    e = spec.elemente[0]
    hinweise = []
    if len(spec.elemente) > 1:
        hinweise.append(
            f"Das Spec enthält {len(spec.elemente)} Flügel. Der Editor zeigt "
            f"den ersten ({e.name or e.id}); die übrigen bleiben in der Datei "
            f"und lassen sich im Reiter Balance dazunehmen.")
    if e.spannweite is None:
        hinweise.append("Das Spec hat keine Spannweite. Der Editor ergänzt "
                        "die Vorgabe — damit ändert sich der Spec-Hash.")
    if isinstance(e.profil, ProfilNaca):
        quelle, datei = "naca", "e423.dat"
        w, lage, dicke = (e.profil.woelbung * 100.0, e.profil.woelbungslage * 100.0,
                          e.profil.dicke * 100.0)
    elif isinstance(e.profil, ProfilAusDatei):
        quelle, datei = "datei", e.profil.datei
        w, lage, dicke = 4.0, 40.0, 12.0
    else:
        raise ValueError("Das Profil dieses Specs (CST) lässt sich im Editor "
                         "nicht darstellen.")
    ep = e.endplatte
    art = "geometrie" if ep is not None else (
        "hoehe" if (e.endplattenhoehe or 0.0) > 0.0 else "keine")
    ub = spec.unterboden
    vorgabe_ub = Unterboden()
    q = ub or vorgabe_ub
    fuss = ep.footplate if ep is not None else None
    werte = [
        quelle, datei, round(w, 3), round(lage, 3), round(dicke, 3),
        e.wirkrichtung.value, e.sehne, e.anstellwinkel,
        spec.fertigung.verfahren, spec.fertigung.wandstaerke, spec.fertigung.kern,
        spec.fertigung.klebespalt, e.name,
        _tabellendaten(e.spannweite) if e.spannweite is not None
        else _tabellendaten(Spannweite.frontfluegel_aussen()),
        float(e.spannweite.schnitte if e.spannweite is not None else 13),
        -e.pos_x, e.pos_z,
        _kaskadendaten(e.kaskade),
        art,
        ep.dicke if ep else 4.0, ep.ueberstand_vorne if ep else 0.0,
        ep.ueberstand_hinten if ep else 0.0, ep.ueberstand_oben if ep else 0.0,
        ep.ueberstand_unten if ep else 0.0,
        fuss.breite if fuss else 0.0, fuss.hoehe if fuss else 25.0,
        float(e.endplattenhoehe or 0.0),
        ["ja"] if ub is not None else [],
        q.x_start, q.breite, q.einlass_laenge, q.einlass_hoehe, q.kehle_laenge,
        q.kehle_hoehe_vorne, q.kehle_hoehe_hinten, q.diffusor_winkel,
        q.diffusor_laenge, q.abdichtung,
        spec.lage.rake_grad, spec.lage.drehpunkt_x,
    ]
    basis = {"meta": spec.meta.model_dump(mode="json"),
             "export": spec.export.model_dump(mode="json"),
             "fertigung": spec.fertigung.model_dump(mode="json"),
             "element_id": e.id, "pos_y": e.pos_y,
             "element_fertigung": (e.fertigung.model_dump(mode="json")
                                   if e.fertigung is not None else None)}
    return werte, basis, hinweise


_EINGABEN = [
    Input("quelle", "value"), Input("katalogdatei", "value"),
    Input(wert("naca-woelbung"), "value"), Input(wert("naca-lage"), "value"),
    Input(wert("naca-dicke"), "value"), Input("wirkrichtung", "value"),
    Input(wert("sehne"), "value"), Input(wert("aoa"), "value"),
    Input("verfahren", "value"), Input(wert("wandstaerke"), "value"),
    Input(wert("kern"), "value"), Input(wert("klebespalt"), "value"),
    Input("entwurfsname", "value"),
    Input("stuetzstellen", "data"), Input(wert("schnittzahl"), "value"),
    Input(wert("pos-x"), "value"), Input(wert("pos-z"), "value"),
    Input("kaskadentabelle", "data"),
    Input("endplattenart", "value"),
    Input(wert("ep-dicke"), "value"), Input(wert("ep-vorne"), "value"),
    Input(wert("ep-hinten"), "value"), Input(wert("ep-oben"), "value"),
    Input(wert("ep-unten"), "value"),
    Input(wert("ep-fuss-breite"), "value"), Input(wert("ep-fuss-hoehe"), "value"),
    Input(wert("endplatte"), "value"),
    Input("ub-aktiv", "value"),
    Input(wert("ub-x"), "value"), Input(wert("ub-breite"), "value"),
    Input(wert("ub-einlass-l"), "value"), Input(wert("ub-einlass-h"), "value"),
    Input(wert("ub-kehle-l"), "value"), Input(wert("ub-kehle-v"), "value"),
    Input(wert("ub-kehle-h"), "value"), Input(wert("ub-diffusor-w"), "value"),
    Input(wert("ub-diffusor-l"), "value"), Input(wert("ub-abdichtung"), "value"),
    Input(wert("rake"), "value"), Input(wert("rake-x"), "value"),
    Input("spec-basis", "data"),
]


@app.callback(
    Output("spec", "data"), Output("ampel", "children"),
    Output("fig-kontur", "figure"), Output("fig-dicke", "figure"),
    Output("fig-kruemmung", "figure"), Output("fig-zonen", "figure"),
    *_EINGABEN)
def _profil_aktualisieren(*werte):
    try:
        spec = _baue_spec(*werte)
        element = spec.elemente[0]
        profil = profil_fuer(element)
        sehne = element.sehne
        fert = element.fertigung_wirksam(spec.fertigung)

        return (spec.model_dump(mode="json"),
                _ampel(profil, sehne, fert, profil.pruefe_fertigung(fert, sehne)),
                darstellung.kontur(profil, sehne, element.anstellwinkel, fert),
                darstellung.dickenverlauf(profil, sehne, fert),
                darstellung.kruemmung(profil),
                darstellung.zonenbalken(profil, sehne, fert))
    except Exception as fehler:
        leer = {"data": [], "layout": {"height": 200}}
        return no_update, _fehlerkarte(fehler), leer, leer, leer, leer


def _spec_oeffnen(pfad) -> tuple:
    """Feldwerte, Basis und Meldung fuer eine Spec-Datei."""
    datei = _finde(pfad)
    spec = AeroSpec.laden(datei)
    werte, basis, hinweise = felder_aus_spec(spec)
    meldung = [html.Div(f"Geöffnet: {datei.name} (Spec {spec.hash()})",
                        className="as-status-ok")]
    meldung += [html.Div(h, className="as-status-hinweis") for h in hinweise]
    return (*werte, basis, html.Div(meldung))


@app.callback(*[Output(i.component_id, i.component_property, allow_duplicate=True)
                for i in _EINGABEN],
              Output("oeffnen-status", "children"),
              Input("btn-oeffnen", "n_clicks"), Input("spec-start", "data"),
              State("oeffnen-datei", "value"),
              prevent_initial_call="initial_duplicate")
def _oeffnen(n, start, gewaehlt):
    """Oeffnet ein Spec: per Knopf das gewaehlte, beim Seitenaufruf
    aktuell.yaml. Die Felder werden gesetzt, das Spec entsteht daraus wie
    immer - der Editor bleibt die einzige Stelle, an der es gebaut wird."""
    leer = tuple(no_update for _ in _EINGABEN)
    pfad = gewaehlt if _ausgeloest_von("btn-oeffnen") else start
    if not pfad:
        return (*leer, no_update if not _ausgeloest_von("btn-oeffnen")
                else "Erst ein Spec wählen.")
    try:
        return _spec_oeffnen(pfad)
    except Exception as fehler:
        return (*leer, _fehlerkarte(fehler))


@app.callback(Output("spec-download", "data"),
              Input("btn-spec-download", "n_clicks"), State("spec", "data"),
              prevent_initial_call=True)
def _spec_herunterladen(n, daten):
    """Der Entwurf als YAML - im Web der einzige dauerhafte Speicher."""
    if not daten:
        return no_update
    spec = AeroSpec.model_validate(daten)
    name = "".join(z if z.isalnum() or z in "-_" else "_"
                   for z in (spec.meta.name or "entwurf"))[:60] or "entwurf"
    return dict(content=spec.als_yaml(), filename=f"{name}_{spec.hash()}.yaml")


@app.callback(*[Output(i.component_id, i.component_property, allow_duplicate=True)
                for i in _EINGABEN],
              Output("oeffnen-status", "children", allow_duplicate=True),
              Input("spec-hochladen", "contents"),
              State("spec-hochladen", "filename"),
              prevent_initial_call=True)
def _hochladen(inhalt, dateiname):
    """Eine Spec-Datei vom eigenen Rechner oeffnen - wie 'Oeffnen', nur
    dass die Datei aus dem Browser kommt und nicht von der Platte."""
    leer = tuple(no_update for _ in _EINGABEN)
    if not inhalt:
        return (*leer, no_update)
    try:
        import yaml
        _art, roh = inhalt.split(",", 1)
        text = base64.b64decode(roh).decode("utf-8")
        spec = AeroSpec.model_validate(yaml.safe_load(text))
        werte, basis, hinweise = felder_aus_spec(spec)
        meldung = [html.Div(f"Hochgeladen: {dateiname or 'Spec'} "
                            f"(Spec {spec.hash()})", className="as-status-ok")]
        meldung += [html.Div(h, className="as-status-hinweis") for h in hinweise]
        return (*werte, basis, html.Div(meldung))
    except Exception as fehler:
        return (*leer, _fehlerkarte(fehler))


@app.callback(Output("export-zip", "data"), Output("export-zip-status", "children"),
              Input("btn-export-zip", "n_clicks"), prevent_initial_call=True)
def _exporte_als_zip(n):
    ordner = ablage() / "export"
    dateien = sorted(p for p in ordner.rglob("*") if p.is_file()) \
        if ordner.is_dir() else []
    if not dateien:
        return no_update, "Noch keine Exporte vorhanden."
    puffer = io.BytesIO()
    with zipfile.ZipFile(puffer, "w", zipfile.ZIP_DEFLATED) as z:
        for d in dateien:
            z.write(d, d.relative_to(ordner))
    return (dcc.send_bytes(puffer.getvalue(), "aerostudio_exporte.zip"),
            f"{len(dateien)} Dateien.")


@app.callback(Output("katalog-notiz", "children"),
              Input("katalogdatei", "value"))
def _katalognotiz(datei):
    """Zeigt, wofuer das gewaehlte Profil taugt.

    Eigener Callback und nicht Teil der Ampel: Die Notiz haengt allein an der
    Profilauswahl. Waere sie im grossen Callback, wuerde sie bei jeder
    Sehnenaenderung mitgerechnet, ohne sich zu aendern.
    """
    notiz = katalognotiz(datei or "")
    if not notiz:
        return html.Div("Keine Notiz hinterlegt. Wer eine ergänzen möchte: "
                        "profile/katalog.yaml.", className="as-hinweis")

    teile = []
    if notiz.get("notiz"):
        teile.append(html.Div(notiz["notiz"].strip(), className="as-notiz-text"))
    if notiz.get("achtung"):
        teile.append(html.Div([html.B("Achtung: "), notiz["achtung"].strip()],
                              className="as-notiz-achtung"))
    return html.Div(teile, className="as-notiz")


def _ampel(profil, sehne, fertigung, befunde) -> html.Div:
    """Kennwerte und Pruefergebnisse als Ampel.

    Der Kopf sagt in einem Satz, ob sich das so bauen laesst. Darunter die
    Kennwerte, dann jede Pruefung mit Ist, Soll und - wo vorhanden - der
    Regelnummer. Ein Hinweis erscheint nur, wenn die Pruefung nicht besteht;
    sonst wuerde die Liste zulaufen und niemand liest sie mehr.
    """
    kennwerte = html.Div([
        html.Span([html.B(f"{profil.max_dicke*100:.1f} %"), " Dicke bei ",
                   html.B(f"{profil.max_dicke_bei*100:.0f} %")],
                  className="as-kennwert"),
        html.Span([html.B(f"{profil.max_woelbung*100:.1f} %"), " Wölbung"],
                  className="as-kennwert"),
        html.Span([html.B(f"{profil.nasenradius()*sehne:.1f} mm"), " Nasenradius"],
                  className="as-kennwert"),
        html.Span(f"{len(profil.punkte)} Punkte in der Quelle",
                  className="as-kennwert"),
    ], className="as-kennwerte")

    zeilen = []
    for bef in befunde:
        stufe = "ok" if bef.ok else bef.stufe
        zeichen = "✓" if bef.ok else ("✗" if bef.stufe == "fehler" else "!")
        kopf = [html.Span(zeichen, className=f"as-zeichen {stufe}"),
                html.Span(bef.pruefung, className="as-pruefung"),
                html.Span(f"  {bef.ist:.2f} {bef.einheit}  ·  gefordert ≥ "
                          f"{bef.soll:.2f}", className="as-messwert")]
        if bef.regel:
            kopf.append(html.Span(f"  {bef.regel}", className="as-regel"))
        eintrag = [html.Div(kopf)]
        if bef.hinweis and not bef.ok:
            eintrag.append(html.Div(bef.hinweis, className="as-befund-hinweis"))
        zeilen.append(html.Div(eintrag, className="as-befund"))

    blockiert = any(bef.blockiert for bef in befunde)
    return html.Div([
        html.Div("Nicht baubar in dieser Form" if blockiert
                 else "Regel- und fertigungskonform",
                 className=f"as-ampel-kopf {'fehl' if blockiert else 'ok'}"),
        kennwerte, html.Div(zeilen)])


def _fehlerkarte(fehler: Exception) -> html.Div:
    """Eine Ausnahme so zeigen, dass sie weiterhilft.

    Vorher stand hier "Das lässt sich so nicht berechnen" und darunter die
    rohe Python-Meldung. Der erste Satz sagt nichts, die zweite Zeile ist für
    jemanden ohne Python eine Sackgasse. Die Übersetzung steckt in
    `meldungen.uebersetze`; hier wird sie nur dargestellt.

    Die rohe Meldung bleibt IMMER erreichbar, auch bei erkannten Fehlern.
    Eine Oberfläche, die Fehler glattbügelt, ist schlimmer als eine, die sie
    roh zeigt: Beim Glattbügeln sucht der Anwender den Fehler bei sich.
    """
    m = meldungen.uebersetze(fehler)

    # Eine Fehleingabe und ein Programmfehler sehen verschieden aus. Beim
    # ersten ist der Anwender am Zug, beim zweiten wir - das soll man dem
    # Kasten ansehen, bevor man den Text liest.
    kinder = [html.Div(m.satz, className="as-status-fehler" if m.erkannt
                       else "as-status-hinweis")]
    if m.rat:
        kinder.append(html.Div(m.rat, style={"marginTop": "7px"}))

    kinder.append(html.Details(
        [html.Summary("Technische Einzelheiten"),
         html.Div(meldungen.technisch(fehler), className="as-hinweis",
                  style={"marginTop": "7px"}),
         html.Pre(traceback.format_exc(), className="as-code",
                  style={"marginTop": "7px"})],
        style={"marginTop": "9px"}))
    return html.Div(kinder, className="as-fehlerkarte")


@app.callback(Output("kopf-hash", "children"), Input("spec", "data"))
def _kopfzeile(daten):
    return f"Spec {AeroSpec.model_validate(daten).hash()}" if daten else ""


@app.callback(Output("spec-yaml", "children"), Output("projekt-info", "children"),
              Input("spec", "data"))
def _projektreiter(daten):
    if not daten:
        return "", ""
    spec = AeroSpec.model_validate(daten)
    info = html.Div([
        html.Div(f"Name: {spec.meta.name}"),
        html.Div(f"Fahrzeug: {spec.meta.fahrzeug}"),
        html.Div(f"Regelstand: {spec.meta.regelstand}"),
        html.Div(f"Hash: {spec.hash()}", style={"color": "#777"}),
        html.Div(f"Datei: {SPEC_VORGABE}",
                 style={"color": "#777", "fontSize": "12px"}),
    ])
    return spec.als_yaml(), info


@app.callback(Output("kopf-status", "children"),
              Input("btn-speichern", "n_clicks"), State("spec", "data"))
def _speichern(n, daten):
    if not n or not daten:
        return ""
    try:
        AeroSpec.model_validate(daten).speichern(SPEC_VORGABE)
        return html.Span(f"gespeichert: {SPEC_VORGABE.name}",
                         className="as-status-ok")
    except Exception as fehler:
        return html.Span(f"Speichern fehlgeschlagen: {fehler}",
                         className="as-status-fehler")


@app.callback(Output("historienliste", "children"),
              Input("spec", "data"), Input("historien-status", "children"),
              Input("kopf-status", "children"))
def _historie_zeigen(_daten, _status, _gespeichert):
    """Die Liste der frueheren Staende.

    Haengt auch am Speicherstatus: Ein neuer Stand entsteht beim SPEICHERN,
    und das aendert weder das Spec noch den Historienstatus. Ohne diesen
    dritten Ausloeser erschien der frische Eintrag erst, wenn zufaellig
    etwas anderes die Oberflaeche anfasste - der Docstring behauptete das
    Gegenteil.
    """
    try:
        staende = projekt.historie(SPEC_VORGABE)
    except Exception as fehler:
        return _fehlerkarte(fehler)

    if not staende:
        return html.Div("Noch keine früheren Stände — sie entstehen beim "
                        "Speichern, sobald sich etwas geändert hat.",
                        className="as-hinweis")

    zeilen = []
    for nr, stand in enumerate(staende):
        beschriftung = f"{stand.lesbar}   {stand.kennung}"
        if stand.name:
            beschriftung += f"   {stand.name}"
        zeilen.append(html.Div([
            html.Button("zurückholen",
                        id={"typ": "stand", "nr": nr}, n_clicks=0,
                        className="as-knopf as-knopf-klein"),
            html.Span(beschriftung, className="as-messwert",
                      style={"marginLeft": "10px"}),
        ], style={"marginBottom": "5px"}))
    return html.Div(zeilen)


@app.callback(Output("historien-status", "children"),
              Input({"typ": "stand", "nr": ALL}, "n_clicks"),
              prevent_initial_call=True)
def _stand_zurueckholen(klicks):
    if not klicks or not any(k for k in klicks):
        return no_update
    ausloeser = callback_context.triggered_id
    if not isinstance(ausloeser, dict):
        return no_update
    try:
        staende = projekt.historie(SPEC_VORGABE)
        nr = int(ausloeser.get("nr", 0))
        if nr >= len(staende):
            return html.Div("Diesen Stand gibt es nicht mehr.",
                            className="as-status-hinweis")
        stand = staende[nr]
        projekt.zurueck(SPEC_VORGABE, stand.datei)
        return html.Div(
            f"Stand vom {stand.lesbar} in {SPEC_VORGABE.name} zurückgeholt. "
            f"In die Felder kommt er über \u201eEntwurf öffnen\u201c "
            f"(aktuell.yaml) oder beim Neuladen der Seite.",
            className="as-status-ok")
    except Exception as fehler:
        return _fehlerkarte(fehler)


@app.callback(Output("export-info", "children"), Output("ibl-vorschau", "children"),
              Output("fig-export", "figure"),
              Output("creo-status", "children"), Output("regelkarte", "children"),
              Input("spec", "data"), Input(wert("toleranz"), "value"),
              Input("exportordner", "value"), Input("ausgabe", "value"),
              Input("dateiname", "value"),
              Input("btn-export", "n_clicks"), Input("btn-creo", "n_clicks"))
def _export(daten, toleranz, ordner, ausgabe, dateiname, n_export, n_creo):
    leer = {"data": [], "layout": {"height": 200}}
    if not daten:
        return "", "", leer, "", ""
    try:
        spec = AeroSpec.model_validate(daten)
        element = spec.elemente[0]
        profil = profil_fuer(element)

        if ausgabe == "endplatte":
            if element.endplatte is None:
                return (html.Div("Für diesen Entwurf ist keine Endplatte "
                                 "angelegt — im Reiter Flügel unter "
                                 "\u201eEndplatte\u201c auf \u201eGeometrie\u201c "
                                 "stellen.", className="as-hinweis"),
                        "", leer, "", "")
            plan = export.plane_endplatte(_elementstapel(element),
                                          element.endplatte)
        elif ausgabe == "kaskade":
            plan = export.plane_kaskade(
                profil, element.sehne, element.anstellwinkel,
                _vorgaben(element.kaskade), float(toleranz or 0.005))
        elif ausgabe == "kaskadenfluegel" and element.spannweite is not None:
            plan = export.plane_kaskadenfluegel(
                profil, element.spannweite, element.sehne,
                element.anstellwinkel, _vorgaben(element.kaskade),
                lage=_lage(element),
                toleranz_mm=float(toleranz or 0.005))
        elif ausgabe == "fluegel" and element.spannweite is not None:
            plan = export.plane_fluegel(
                profil, element.spannweite, element.sehne, element.anstellwinkel,
                lage=_lage(element),
                toleranz_mm=float(toleranz or 0.005))
        else:
            plan = export.plane_element(profil, element.sehne,
                                        element.anstellwinkel,
                                        float(toleranz or 0.005),
                                        geschlossen=(ausgabe != "profil"))
        # Die Endplatte bekommt einen eigenen Dateinamen. Ohne den Zusatz
        # schriebe sie ueber die Fluegeldatei - gleicher Entwurf, gleicher
        # Name - und wer danach den Fluegel importiert, bekaeme die Platte.
        name = _exportname(dateiname, element)
        if ausgabe == "endplatte":
            name += " Endplatte"
        ziel = ablage() / (ordner or "export") / export.dateiname(name)

        # Beide Schaltflaechen schreiben - die zweite oeffnet zusaetzlich Creo.
        nach_creo = _ausgeloest_von("btn-creo")
        geschrieben = None
        if _ausgeloest_von("btn-export") or nach_creo:
            export.schreibe(plan, ziel, kommentare=[
                f"Aero Studio - {element.anzeigename}",
                f"Profil {profil.name}, Sehne {element.sehne:.1f} mm, "
                f"Anstellwinkel {element.anstellwinkel:+.1f} Grad",
                "Kurvenform: " + (
                    f"Endplatte samt Footplate, {len(plan.sektionen)} "
                    f"geschlossene Umrisse"
                    if plan.ausgabe == "endplatte" else
                    f"Kaskade, {len(plan.sektionen)} geschlossene Kurven - "
                    f"eine je Element, Hauptelement zuerst"
                    if plan.ausgabe == "kaskade" else
                    f"3D-Kaskade, {len(element.kaskade) + 1} getrennte "
                    "Elemente über die Spannweite, Schlitze offen"
                    if plan.ausgabe == "kaskadenfluegel" else
                    "eine geschlossene Kurve" if plan.geschlossen
                    else "Ober- und Unterseite getrennt"),
                f"AERO_SPEC_HASH: {spec.hash()}",
            ])
            geschrieben = ziel

        status = _creo_oeffnen(ziel) if nach_creo else ""
        return (_exportinfo(plan, ziel, geschrieben), export.vorschau(plan),
                darstellung.exportpunkte(plan, profil.name), status,
                _regelkarte(plan))
    except Exception as fehler:
        return _fehlerkarte(fehler), "", leer, "", ""


@app.callback(Output("stuetzstellen", "data", allow_duplicate=True),
              Input("btn-vorgabe", "n_clicks"), Input("btn-sektion", "n_clicks"),
              State("verteilung", "value"),
              State(wert("halbspannweite"), "value"),
              State("stuetzstellen", "data"), prevent_initial_call=True)
def _tabelle_fuellen(n_vorgabe, n_sektion, verteilung, weite, daten):
    """Vorgabe laden oder eine Sektion anhaengen.

    Beides in EINEM Callback, weil Dash sonst zwei Schreiber auf dieselbe
    Tabelle haette und sich beschwert. Welcher Knopf gedrueckt wurde, sagt der
    Ausloeser.
    """
    if _ausgeloest_von("btn-vorgabe"):
        weite = float(weite or 600.0)
        vorgabe = (Spannweite.gerade(weite) if verteilung == "gerade"
                   else Spannweite.frontfluegel_aussen().skaliert(weite))
        return _tabellendaten(vorgabe)

    zeilen = list(daten or [])
    if not zeilen:
        return _tabellendaten(Spannweite.frontfluegel_aussen())

    # Neue Sektion hinter der aeussersten, mit deren Werten. So bleibt der
    # Fluegel beim Hinzufuegen unveraendert, bis jemand die Zeile bearbeitet -
    # eine Sektion mit Nullwerten wuerde ihn dagegen sofort verbiegen.
    letzte = max(zeilen, key=lambda z: float(z.get("y") or 0.0))
    neue = dict(letzte)
    neue["y"] = round(float(letzte.get("y") or 0.0) + 100.0, 1)
    return zeilen + [neue]


@app.callback(Output("sektionen-meldung", "children"),
              Output("fig-verteilung", "figure"),
              Output("fig-fluegel3d", "figure"),
              Input("spec", "data"), Input("ansicht3d", "value"))
def _fluegel_zeichnen(daten, ansicht):
    """Verlaeufe und Raumbild zum aktuellen Stand der Tabelle."""
    leer = {"data": [], "layout": {"height": 260}}
    if not daten:
        return "", leer, leer
    try:
        spec = AeroSpec.model_validate(daten)
        element = spec.elemente[0]
        profil = profil_fuer(element)
        stapel = spannweite.schnitte(
            profil, element.spannweite, element.sehne, element.anstellwinkel, 40,
            lage=_lage(element))

        anzahl = len(element.spannweite.stuetzstellen)
        werte = spannweite.huellwerte(stapel)
        zeilen = [html.Div(
            f"{anzahl} Sektionen, {element.spannweite.schnitte} Schnitte, "
            f"Halbspannweite {werte['spannweite']:.0f} mm, "
            f"Grundrissfläche je Seite {werte['flaeche'] / 100:.0f} cm².",
            className="as-hinweis")]

        # Abrisswinkel nur holen, wenn NeuralFoil da ist - ohne das Paket
        # bleibt die Ratenpruefung, die braucht keine Aerodynamik.
        abriss = None
        if aero_verfuegbar():
            try:
                from ..aero.profilpolare import polare, reynolds
                abriss = polare(profil, reynolds(15.0, element.sehne)).abriss_winkel
            except Exception:
                abriss = None

        for befund in verwindung.pruefe(element.spannweite,
                                        element.anstellwinkel, abriss):
            zeilen.append(html.Div([
                html.Span("!" if befund.stufe == "warnung" else "i",
                          className=f"as-zeichen "
                                    f"{'fehler' if befund.stufe == 'warnung' else 'hinweis'}"),
                html.Span(befund.text),
                html.Span(f"  {befund.ort}", className="as-regel") if befund.ort
                else html.Span(),
            ], className="as-befund-hinweis", style={"marginLeft": 0}))

        meldung = html.Div(zeilen)
        return (meldung, darstellung.spannweitenverlauf(stapel, element),
                darstellung.fluegel3d(stapel, profil.name,
                                      darstellung=ansicht or "flaeche"))
    except Exception as fehler:
        return _fehlerkarte(fehler), leer, leer


@app.callback(Output("aero-ergebnis", "children"),
              Input("btn-aero", "n_clicks"),
              State("spec", "data"), State(wert("tempo"), "value"),
              prevent_initial_call=True)
def _abtrieb_rechnen(n, daten, tempo):
    """Abtrieb abschaetzen. Auf Knopfdruck, nicht bei jeder Aenderung.

    Die Traglinienrechnung braucht ein paar Sekunden. Liefe sie bei jedem
    Reglerzug mit, waere die Oberflaeche unbenutzbar - und die Zahl ist eine
    Abschaetzung, die man bewusst abruft, kein Live-Messwert.
    """
    if not daten:
        return ""
    try:
        spec = AeroSpec.model_validate(daten)
        element = spec.elemente[0]
        profil = profil_fuer(element)
        stapel = spannweite.schnitte(
            profil, element.spannweite, element.sehne, element.anstellwinkel, 60,
            lage=_lage(element))
        v = float(tempo or 15.0)
        platte = _endplattenhoehe(element)
        ergebnis, wirkung = aero_boden.fluegel(stapel, profil, v,
                                               endplatte_mm=platte)
        kennlinie = aero_boden.kennlinie(
            stapel, profil, [40, 60, 80, 120, 200], geschwindigkeit=v,
            endplatte_mm=platte)
        return _aerokarte(ergebnis, kennlinie, wirkung)
    except Exception as fehler:
        return _fehlerkarte(fehler)


@app.callback(Output("vorschlag-ergebnis", "children"),
              Output("vorschlag", "data"),
              Output("uebernommen", "children", allow_duplicate=True),
              Input("btn-vorschlag", "n_clicks"),
              State("spec", "data"), State(wert("tempo"), "value"),
              State(wert("zielabtrieb"), "value"),
              State(wert("sehne-min"), "value"), State(wert("sehne-max"), "value"),
              State(wert("weite-min"), "value"), State(wert("weite-max"), "value"),
              State(wert("winkel-min"), "value"),
              prevent_initial_call=True)
def _vorschlag_rechnen(n, daten, tempo, ziel, sehne_min, sehne_max,
                       weite_min, weite_max, winkel_min):
    if not daten:
        return "", None, ""
    try:
        spec = AeroSpec.model_validate(daten)
        element = spec.elemente[0]
        profil = profil_fuer(element)

        grenzen = aero_entwurf.Grenzen(
            sehne=(float(sehne_min or 120.0), float(sehne_max or 400.0)),
            halbspannweite=(float(weite_min or 300.0), float(weite_max or 695.0)),
            anstellwinkel=(float(winkel_min or -16.0), 0.0),
            # Dieselben Zahlen wie beim Abtriebsknopf daneben - sonst
            # schlaegt die Suche Fluegel vor, die die Nachrechnung anders
            # bewertet.
            endplatte_mm=_endplattenhoehe(element))

        v = aero_entwurf.suche(
            float(ziel or 60.0), profil, element.spannweite,
            geschwindigkeit=float(tempo or 15.0),
            lage=_lage(element),
            grenzen=grenzen)
        # Die Suche setzt den Wurzelschnitt. Angezeigt und uebernommen wird -
        # wie im Feld - die Hoehe des tiefsten Punkts.
        for k in [v.treffer] + v.alternativen:
            if k is None:
                continue
            stapel = spannweite.schnitte(
                profil, element.spannweite.skaliert(k.halbspannweite),
                k.sehne, k.anstellwinkel, 40, lage=(0.0, 0.0, k.hoehe))
            k.hoehe = float(min(st.hoehe_min for st in stapel))
        # ALLE Vorschlaege merken, nicht nur den besten - der Anwender soll
        # auswaehlen koennen, welchen er uebernimmt.
        gemerkt = [{"sehne": k.sehne, "halbspannweite": k.halbspannweite,
                    "anstellwinkel": k.anstellwinkel, "hoehe": k.hoehe}
                   for k in ([v.treffer] + v.alternativen) if k is not None]
        # Eine alte "uebernommen"-Meldung gehoert zur alten Liste.
        return _vorschlagskarte(v), gemerkt, ""
    except Exception as fehler:
        return _fehlerkarte(fehler), None, ""


def _vorschlagskarte(v) -> html.Div:
    """Der Vorschlag, mit Begruendung und Alternativen."""
    if not v.gefunden:
        return html.Div([
            html.Div(f"{v.ziel:.0f} N sind in diesem Rahmen nicht erreichbar.",
                     className="as-ampel-kopf fehl"),
            html.Div([html.Div(b, style={"marginBottom": "5px"})
                      for b in v.begruendung], className="as-hinweis"),
        ])

    t = v.treffer
    kopf = html.Div(
        "Vorschlag" if t.regelkonform else "Vorschlag — hält das Reglement NICHT ein",
        className=f"as-ampel-kopf {'ok' if t.regelkonform else 'fehl'}")

    zahlen = html.Div([
        html.Div([html.Div(f"{t.sehne:.0f} mm", className="as-grosszahl"),
                  html.Div("Wurzelsehne", className="as-hinweis")]),
        html.Div([html.Div(f"{t.halbspannweite:.0f} mm", className="as-grosszahl"),
                  html.Div("Halbspannweite", className="as-hinweis")]),
        html.Div([html.Div(f"{t.anstellwinkel:+.1f}°", className="as-grosszahl"),
                  html.Div("Anstellwinkel", className="as-hinweis")]),
        html.Div([html.Div(f"{t.hoehe:.0f} mm", className="as-grosszahl"),
                  html.Div("tiefster Punkt über Boden",
                           className="as-hinweis")]),
        html.Div([html.Div(f"{t.abtrieb:.0f} N", className="as-grosszahl"),
                  html.Div("Abtrieb", className="as-hinweis")]),
        html.Div([html.Div(f"{t.wirkungsgrad:.1f}", className="as-grosszahl"),
                  html.Div("Abtrieb je Widerstand", className="as-hinweis")]),
    ], className="as-leiste",
        style={"gridTemplateColumns": "repeat(auto-fit, minmax(140px, 1fr))",
               "marginBottom": "14px"})

    teile = [kopf, zahlen,
             html.Div([
                 html.Button("Diesen Vorschlag übernehmen",
                             id={"typ": "uebernehmen", "nr": 0}, n_clicks=0,
                             className="as-knopf as-knopf-voll",
                             style={"width": "auto"}),
             ], style={"marginBottom": "14px"})]

    if t.verstoesse:
        teile.append(html.Div(
            [html.B("Verstöße: ")] + [html.Div(x) for x in t.verstoesse],
            className="as-status-fehler", style={"marginBottom": "10px"}))

    teile.append(html.Div([html.Div(b, style={"marginBottom": "5px"})
                           for b in v.begruendung], className="as-hinweis",
                          style={"marginBottom": "14px"}))

    if v.alternativen:
        teile.append(html.Div("Weitere Wege zum selben Ziel",
                              className="as-untertitel-dunkel"))
        teile.append(html.Table(
            [html.Tr([html.Th("Sehne"), html.Th("Halbspannw."),
                      html.Th("Winkel"), html.Th("Höhe"),
                      html.Th("Abtrieb"), html.Th("L/D"), html.Th("Regeln"),
                      html.Th("")])]
            + [html.Tr([html.Td(f"{k.sehne:.0f} mm"),
                        html.Td(f"{k.halbspannweite:.0f} mm"),
                        html.Td(f"{k.anstellwinkel:+.1f}°"),
                        html.Td(f"{k.hoehe:.0f} mm"),
                        html.Td(f"{k.abtrieb:.0f} N"),
                        html.Td(f"{k.wirkungsgrad:.1f}"),
                        html.Td("ok" if k.regelkonform else "Verstoß",
                                className="as-status-ok" if k.regelkonform
                                else "as-status-fehler"),
                        html.Td(html.Button(
                            "übernehmen",
                            id={"typ": "uebernehmen", "nr": i}, n_clicks=0,
                            className="as-knopf as-knopf-leer",
                            style={"width": "auto", "padding": "3px 10px",
                                   "fontSize": "11.5px", "marginTop": 0}))])
               for i, k in enumerate(v.alternativen, start=1)],
            className="as-tabelle"))

    teile.append(html.Div(
        "Übernehmen setzt Sehne, Anstellwinkel, Halbspannweite und Höhe. Die "
        "Verwindung aus der Sektionstabelle bleibt erhalten und wird nur auf "
        "die neue Spannweite gestreckt. Danach im Reiter Creo exportieren.",
        className="as-hinweis", style={"marginTop": "12px"}))
    return html.Div(teile)


@app.callback(Output(wert("sehne"), "value"), Output(wert("aoa"), "value"),
              Output(wert("halbspannweite"), "value"),
              Output(wert("pos-z"), "value"),
              Output("stuetzstellen", "data", allow_duplicate=True),
              Output("uebernommen", "children"),
              Input({"typ": "uebernehmen", "nr": ALL}, "n_clicks"),
              State("vorschlag", "data"), State("stuetzstellen", "data"),
              prevent_initial_call=True)
def _vorschlag_uebernehmen(klicks, vorschlaege, tabelle):
    """Schreibt den GEWAEHLTEN Vorschlag in die Bedienelemente.

    Jede Zeile der Vorschlagsliste hat einen eigenen Knopf. Welcher gedrueckt
    wurde, sagt der Ausloeser - deshalb Mustererkennung ueber ALL und nicht
    ein Knopf je fester Kennung: Die Zahl der Alternativen steht erst zur
    Laufzeit fest.

    Die Verwindung wird NICHT ueberschrieben, nur auf die neue Spannweite
    gestreckt - sie ist die Entwurfsabsicht des Anwenders, und die Suche hat
    sie ohnehin unangetastet gelassen.
    """
    leer = (no_update,) * 6
    if not vorschlaege or not klicks or not any(k for k in klicks):
        return leer

    ausloeser = callback_context.triggered_id
    if not isinstance(ausloeser, dict):
        return leer
    nummer = int(ausloeser.get("nr", 0))
    if nummer >= len(vorschlaege):
        return leer

    gewaehlt = vorschlaege[nummer]
    gestreckt = spannweite_aus_tabelle(tabelle).skaliert(
        float(gewaehlt["halbspannweite"]))
    bezeichnung = ("Der beste Vorschlag" if nummer == 0
                   else f"Alternative {nummer}")
    return (round(float(gewaehlt["sehne"]), 1),
            round(float(gewaehlt["anstellwinkel"]), 2),
            round(float(gewaehlt["halbspannweite"]), 1),
            round(float(gewaehlt["hoehe"]), 1),
            _tabellendaten(gestreckt),
            html.Div(f"{bezeichnung} ist übernommen: {gewaehlt['sehne']:.0f} mm "
                     f"Sehne, {gewaehlt['anstellwinkel']:+.1f} Grad, "
                     f"{gewaehlt['halbspannweite']:.0f} mm Halbspannweite, "
                     f"tiefster Punkt {gewaehlt['hoehe']:.0f} mm über Boden. "
                     f"Jetzt im Reiter Creo "
                     f"exportieren.", className="as-status-ok"))


def _aerokarte(e, kennlinie, wirkung=None) -> html.Div:
    """Das Ergebnis der Abschaetzung, mit den Grenzen daneben.

    Die Grenzen stehen bewusst NEBEN der Zahl und nicht im Kleingedruckten
    weiter unten. Eine Abtriebszahl ohne den Hinweis, was sie nicht enthaelt,
    wird als Messwert gelesen - und dann wird damit ausgelegt.
    """
    zahlen = html.Div([
        html.Div([html.Div(f"{e.abtrieb:.0f} N", className="as-grosszahl"),
                  html.Div("Abtrieb", className="as-hinweis")]),
        html.Div([html.Div(f"{e.widerstand:.1f} N", className="as-grosszahl"),
                  html.Div("Widerstand", className="as-hinweis")]),
        html.Div([html.Div(f"{e.wirkungsgrad:.1f}", className="as-grosszahl"),
                  html.Div("Abtrieb je Widerstand", className="as-hinweis")]),
        html.Div([html.Div(f"{e.cl:+.2f}", className="as-grosszahl"),
                  html.Div("CL auf die Grundrissfläche", className="as-hinweis")]),
        html.Div([html.Div(f"{e.streckung:.1f}", className="as-grosszahl"),
                  html.Div("Streckung", className="as-hinweis")]),
        html.Div([html.Div(f"×{e.endplattenfaktor:.2f}", className="as-grosszahl"),
                  html.Div("wirksame Streckung durch Endplatten",
                           className="as-hinweis")]),
    ], className="as-leiste",
        style={"gridTemplateColumns": "repeat(auto-fit, minmax(150px, 1fr))",
               "marginBottom": "14px"})

    warnungen = []
    if not e.konvergiert:
        warnungen.append("Die Rechnung ist nicht auskonvergiert — die Zahl ist "
                         "unsicher.")
    if e.abgerissen > 0.02:
        warnungen.append(f"Auf {e.abgerissen * 100:.0f} % der Fläche ist die "
                         f"Strömung abgerissen. Anstellwinkel oder Verwindung "
                         f"zurücknehmen.")
    if e.vertrauen < 0.85:
        warnungen.append(f"NeuralFoil ist sich bei diesem Arbeitspunkt selbst "
                         f"nur zu {e.vertrauen * 100:.0f} % sicher.")
    if wirkung is not None and wirkung.im_abfall:
        warnungen.append(wirkung.text)

    zeilen = [html.Div(w, className="as-status-hinweis",
                       style={"marginBottom": "5px"}) for w in warnungen]

    boden = html.Table([
        html.Tr([html.Th("Höhe über Boden"), html.Th("Abtrieb"), html.Th("CL"),
                 html.Th("Kanal")])
    ] + [
        html.Tr([html.Td(f"{h:.0f} mm"), html.Td(f"{k.abtrieb:.0f} N"),
                 html.Td(f"{k.cl:+.2f}"),
                 html.Td(f"×{rest[0].faktor:.2f}" if rest and rest[0] else "—")])
        for h, k, *rest in kennlinie
    ], className="as-tabelle")

    return html.Div([
        zahlen,
        html.Div(zeilen) if zeilen else html.Div(),
        html.Div([
            html.Div([
                html.Div("Über den Bodenabstand", className="as-untertitel-dunkel"),
                boden,
            ], style={"flex": "0 0 300px", "marginRight": "22px"}),
            html.Div([
                html.Div("Was diese Zahl ist — und was nicht",
                         className="as-untertitel-dunkel"),
                html.Div([
                    html.P("Gerechnet mit NeuralFoil für das Profil und einer "
                           "Traglinienrechnung mit Bodenspiegelung für die "
                           "Spannweite. Das ist eine Abschätzung zum Vergleich "
                           "von Entwürfen, kein CFD-Ersatz."),
                    html.P([html.B("Enthalten: "),
                            "Reynoldszahl aus Geschwindigkeit und Sehne, "
                            "Verwindung je Sektion, der induzierte Winkel über "
                            "die Spannweite, Abriss, der Bodeneinfluss auf die "
                            "induzierte Strömung, ",
                            html.B("Endplatten"), " nach Hoerner "
                            "(AR·(1 + 1,9·h/b), bis h/b = 0,4; Soso & Selig, "
                            "SAE 2002-01-3313) und die ",
                            html.B("Kanalwirkung"), " zwischen Flügel und "
                            "Boden aus dem Panelverfahren — bis 0,4 Sehnen "
                            "gerechnet, darunter vorsichtig festgehalten, unter "
                            "dem Abtriebsmaximum (h/c ≈ 0,1 laut Zerihan & "
                            "Zhang) zurückgenommen."]),
                    html.P([html.B("Nicht enthalten: "),
                            "Räder, der Aufstau vor dem Fahrzeug, der "
                            "Unterboden. Mehrere Elemente rechnet der Reiter "
                            "Kaskade."]),
                ], className="as-hinweis"),
            ], style={"flex": "1 1 0", "minWidth": 0}),
        ], className="as-zeile"),
    ])


# ------------------------------------------------------------ Polaren über Re

def _polarenreihe(daten, re_text, tempo_text, von, bis, ncrit, modell):
    """Rechnet die Polaren fuer das Profil im Editor.

    Gibt die Polaren, die Beschriftung je Reynoldszahl und das Profil
    zurueck. Gemeinsam fuer Diagramm und CSV, damit beide dasselbe zeigen.
    """
    import numpy as np

    from ..aero import profilpolare as pp

    spec = AeroSpec.model_validate(daten)
    element = spec.elemente[0]
    profil = profil_fuer(element)

    beschriftung = {}
    zahlen = pp.lies_reynolds(re_text)
    for teil in str(tempo_text or "").replace(";", ",").split(","):
        if not teil.strip():
            continue
        try:
            v = float(teil.strip().replace(" ", ""))
        except ValueError:
            raise ValueError(f"'{teil.strip()}' ist keine Geschwindigkeit.")
        if v <= 0:
            raise ValueError("Die Geschwindigkeit muss größer als 0 sein.")
        re = float(round(pp.reynolds(v, element.sehne)))
        zahlen.append(re)
        beschriftung[re] = (f"Re {re:,.0f}".replace(",", " ")
                            + f" ({v:g} m/s)")
    zahlen = sorted(set(zahlen))
    if not zahlen:
        raise ValueError("Keine Reynoldszahl angegeben.")
    if len(zahlen) > len(darstellung.FARBEN_REIHE):
        raise ValueError(f"{len(zahlen)} Reynoldszahlen sind zu viele zum "
                         f"Lesen - höchstens {len(darstellung.FARBEN_REIHE)}.")

    von = -20.0 if von is None else float(von)
    bis = 20.0 if bis is None else float(bis)
    if von > bis:
        von, bis = bis, von
    if bis - von < 1.0:
        raise ValueError("Der Winkelbereich muss mindestens 1° umfassen.")
    if max(abs(von), abs(bis)) > 45.0:
        raise ValueError("Mehr als ±45° rechnet NeuralFoil nicht sinnvoll.")
    alpha = np.arange(von, bis + 1e-9, 0.5)
    polaren = pp.polarenreihe(profil, zahlen, alpha=alpha,
                              modell=modell or "xlarge",
                              n_crit=float(ncrit or 9.0))
    return polaren, beschriftung, profil, element


def _grad(a: float) -> str:
    return f"{a:+.1f}°".replace(".", ",")


def _unsicherheitsmeldungen(polaren, beschriftung, element) -> list:
    """Klartext, wo NeuralFoil unsicher ist - die gestrichelte Linie allein
    uebersieht man zu leicht.

    Drei Stufen: der eingestellte Anstellwinkel liegt im unsicheren Bereich
    (rot, denn damit rechnet der Fluegel), eine Polare ist fast ueberall
    unsicher (rot, nicht zum Auslegen), oder sie ist nur an den Raendern
    unsicher (Hinweis mit den Winkelbereichen).
    """
    from ..aero import profilpolare as pp

    meldungen = []
    aoa = float(element.anstellwinkel)
    for p in polaren:
        name = beschriftung.get(p.reynolds,
                                f"Re {p.reynolds:,.0f}".replace(",", " "))
        if p.alpha[0] <= aoa <= p.alpha[-1]:
            v = float(p.vertrauen_bei(aoa))
            if v < pp.VERTRAUENSSCHWELLE:
                meldungen.append(html.Div(
                    f"⚠ {name}: Dein Anstellwinkel {_grad(aoa)} liegt im "
                    f"unsicheren Bereich - NeuralFoil ist sich dort nur zu "
                    f"{v * 100:.0f} % sicher. Die Werte an diesem "
                    f"Arbeitspunkt nicht ohne CFD oder Messung verwenden.",
                    className="as-status-fehler"))

        bereiche = pp.unsichere_bereiche(p)
        if not bereiche:
            continue
        anteil = pp.anteil_sicher(p)
        sicher = pp.sicherer_bereich(p)
        if anteil < 0.5:
            text = (f"⚠ {name}: NeuralFoil ist sich nur bei {anteil * 100:.0f} % "
                    f"der Winkel sicher"
                    + (f" (von {_grad(sicher[0])} bis {_grad(sicher[1])})"
                       if sicher else "")
                    + ". Diese Polare nicht zum Auslegen verwenden. Bei kleiner "
                      "Reynoldszahl ist das typisch: Die Laminarblase bildet "
                      "das Verfahren nur grob ab.")
            meldungen.append(html.Div(text, className="as-status-fehler"))
        else:
            teile = ", ".join(
                f"{_grad(a)} bis {_grad(b)} (bis {v * 100:.0f} %)"
                if a != b else f"{_grad(a)} ({v * 100:.0f} %)"
                for a, b, v in bereiche)
            meldungen.append(html.Div(
                f"{name}: unsicher bei α {teile}. Dort sind die Werte nur "
                f"grob - meist ist das der Bereich hinter dem Abriss.",
                className="as-status-hinweis"))
    return [html.Div(m.children, className=m.className,
                     style={"marginTop": "5px"}) for m in meldungen]


def _polarentabelle(polaren, beschriftung, abtrieb: bool) -> html.Table:
    from ..aero.profilpolare import kennwerte

    zeilen = [html.Tr([html.Th("Reynoldszahl"),
                       html.Th("CL max" if not abtrieb else "CL min (Abtrieb)"),
                       html.Th("bei α"), html.Th("beste |CL|/CD"),
                       html.Th("bei α"), html.Th("CD min"), html.Th("CL bei 0°"),
                       html.Th("CM bei 0°"), html.Th("NeuralFoil sicher")])]
    for nr, p in enumerate(polaren):
        k = kennwerte(p)
        if abtrieb:
            cl, a_cl = k["cl_min"], k["alpha_cl_min"]
            gz, a_gz = -k["gleitzahl_min"], k["alpha_gleitzahl_min"]
        else:
            cl, a_cl = k["cl_max"], k["alpha_cl_max"]
            gz, a_gz = k["gleitzahl_max"], k["alpha_gleitzahl_max"]
        name = beschriftung.get(p.reynolds,
                                f"Re {p.reynolds:,.0f}".replace(",", " "))
        sicher = k["sicher"]
        zeilen.append(html.Tr([
            html.Td([html.Span("■ ", style={
                "color": darstellung.FARBEN_REIHE[nr]}), name]),
            html.Td(f"{cl:+.2f}"), html.Td(f"{a_cl:+.1f}°"),
            html.Td(f"{gz:.0f}"), html.Td(f"{a_gz:+.1f}°"),
            html.Td(f"{k['cd_min']:.4f}"), html.Td(f"{k['cl_0']:+.2f}"),
            html.Td(f"{k['cm_0']:+.3f}"),
            html.Td("nirgends" if sicher is None
                    else f"{sicher[0]:+.1f}° bis {sicher[1]:+.1f}°")]))
    return html.Table(zeilen, className="as-tabelle")


@app.callback(Output("fig-polaren", "figure"), Output("polar-tabelle", "children"),
              Output("polar-hinweis", "children"),
              Input("spec", "data"), Input("polar-re", "value"),
              Input("polar-tempo", "value"), Input("polar-von", "value"),
              Input("polar-bis", "value"), Input("polar-ncrit", "value"),
              Input("polar-modell", "value"))
def _polaren_zeichnen(daten, re_text, tempo_text, von, bis, ncrit, modell):
    """Die fuenf Polarendiagramme, live zum Profil im Editor.

    NeuralFoil rechnet eine Reihe in Hundertstelsekunden, und die Polaren
    sind je Profil und Reynoldszahl gepuffert - Aenderungen an Sehne oder
    Winkel kosten also nichts, nur ein neues Profil rechnet neu.
    """
    leer = {"data": [], "layout": {"height": 200}}
    if not daten:
        return leer, "", ""
    if not aero_verfuegbar():
        return leer, "", html.Div(
            "Ohne NeuralFoil lassen sich keine Polaren rechnen.",
            className="as-hinweis")
    try:
        polaren, beschriftung, profil, element = _polarenreihe(
            daten, re_text, tempo_text, von, bis, ncrit, modell)
        richtung = getattr(element.wirkrichtung, "value", element.wirkrichtung)
        abtrieb = richtung == "abtrieb"
        hinweis = html.Div([
            html.Div(
                (f"{profil.name}, gespiegelt für Abtrieb: negatives CL ist "
                 f"Abtrieb, die Kurven stehen deshalb auf dem Kopf gegenüber "
                 f"Airfoil Tools. Wer dessen Ansicht will, stellt oben die "
                 f"Wirkrichtung auf Auftrieb." if abtrieb else
                 f"{profil.name}, wie gezeichnet (Auftrieb)."),
                className="as-hinweis"),
            html.Div(
                "Gerechnet mit NeuralFoil, einer Nachbildung von XFOIL für das "
                "einzelne Profil, ohne Boden und ohne Kaskade. Gestrichelt ist, "
                "wo NeuralFoil sich selbst unter 80 % sicher ist - meist "
                "hinter dem Abriss. Dort ist die Zahl eine Hausnummer.",
                className="as-hinweis", style={"marginTop": "4px"}),
            *_unsicherheitsmeldungen(polaren, beschriftung, element),
        ], style={"margin": "0 0 8px 2px"})
        return (darstellung.polarendiagramme(polaren, beschriftungen=beschriftung),
                _polarentabelle(polaren, beschriftung, abtrieb), hinweis)
    except Exception as fehler:
        return leer, "", _fehlerkarte(fehler)


@app.callback(Output("polar-csv", "data"), Input("btn-polar-csv", "n_clicks"),
              State("spec", "data"), State("polar-re", "value"),
              State("polar-tempo", "value"), State("polar-von", "value"),
              State("polar-bis", "value"), State("polar-ncrit", "value"),
              State("polar-modell", "value"), prevent_initial_call=True)
def _polaren_csv(n, daten, re_text, tempo_text, von, bis, ncrit, modell):
    from ..aero.profilpolare import als_csv

    if not daten:
        return no_update
    try:
        polaren, _b, profil, _e = _polarenreihe(daten, re_text, tempo_text,
                                                von, bis, ncrit, modell)
    except Exception:
        return no_update
    name = "".join(z if z.isalnum() or z in "-_" else "_"
                   for z in (profil.name or "profil"))[:40] or "profil"
    return dict(content=als_csv(polaren), filename=f"polaren_{name}.csv")


@app.callback(Output("dxf-status", "children"),
              Input("btn-dxf", "n_clicks"),
              State("spec", "data"), State("exportordner", "value"),
              State("dateiname", "value"), State("dxf-art", "value"),
              State(wert("dxf-stationen"), "value"),
              State("dxf-angestellt", "value"),
              prevent_initial_call=True)
def _dxf_schreiben(n, daten, ordner, dateiname, art, stationen, angestellt):
    """Schreibt eine Fertigungsvorlage. Nur auf Klick, wie jeder Export."""
    if not daten:
        return ""
    try:
        from ..formate import dxf as dxf_format

        spec = AeroSpec.model_validate(daten)
        element = spec.elemente[0]
        profil = profil_fuer(element)
        fertigung = element.fertigung_wirksam(spec.fertigung)
        winkel = element.anstellwinkel if (angestellt or []) else 0.0
        ziel_ordner = ablage() / (ordner or "export")
        name = _exportname(dateiname, element)

        if art == "satz":
            if element.spannweite is None:
                return html.Div("Ohne Sektionstabelle gibt es keine "
                                "Spannweite — ein Rippensatz braucht sie.",
                                className="as-hinweis")
            satz = dxf_format.schreibe_rippensatz(
                ziel_ordner, profil, element.spannweite, element.sehne,
                fertigung, stationen=int(stationen or 5),
                grundwinkel=winkel, name=name)
            voll = [b for _p, b in satz if not b.hat_hohlraum]
            zeilen = [html.Div(f"{len(satz)} Rippen geschrieben nach "
                               f"{ziel_ordner}", className="as-status-ok")]
            if voll:
                zeilen.append(html.Div(
                    f"{len(voll)} davon ohne Hohlraum — dort ist das Profil "
                    f"für die Wandstärke von {fertigung.wandstaerke:.1f} mm "
                    f"zu dünn. Das ist ein Befund, kein Fehler: Diese Rippen "
                    f"werden aus Vollmaterial.", className="as-hinweis"))
            return html.Div(zeilen)

        if art == "schablone":
            ziel = dxf_format.schreibe_schablone(
                ziel_ordner / export.dateiname(f"{name} Schablone", ".dxf"),
                profil, element.sehne, anstellwinkel=winkel)
            return html.Div(f"Schablone geschrieben: {ziel}",
                            className="as-status-ok")

        ziel, befund = dxf_format.schreibe_rippe(
            ziel_ordner / export.dateiname(f"{name} Rippe", ".dxf"),
            profil, element.sehne, fertigung, anstellwinkel=winkel)

        zeilen = [html.Div(f"Rippe geschrieben: {ziel}",
                           className="as-status-ok")]
        if befund.hat_hohlraum:
            zeilen.append(html.Div(
                f"Hohl von {befund.hohl_von * 100:.0f} % bis "
                f"{befund.hohl_bis * 100:.0f} % der Sehne, "
                f"{befund.vollmaterial_anteil * 100:.0f} % Vollmaterial. "
                f"Wandstärke {befund.wandstaerke:.1f} mm.",
                className="as-hinweis"))
        else:
            zeilen.append(html.Div(
                f"Kein Hohlraum — bei {element.sehne:.0f} mm Sehne ist das "
                f"Profil für {befund.wandstaerke:.1f} mm Wandstärke überall "
                f"zu dünn. Die Rippe wird aus Vollmaterial.",
                className="as-hinweis"))
        return html.Div(zeilen)
    except Exception as fehler:
        return _fehlerkarte(fehler)


@app.callback(Output("skelett-status", "children"),
              Input("btn-skelett", "n_clicks"),
              State("spec", "data"), State("exportordner", "value"),
              State("dateiname", "value"), State("skelettname", "value"),
              prevent_initial_call=True)
def _skelett_schreiben(n, daten, ordner, dateiname, skelettname):
    """Schreibt die Drehachsen statt der Flaechen.

    Eigener Knopf und eigene Datei: Das Skelett wird EINMAL importiert und
    bleibt dann stehen. Die Fluegel haengen daran und lassen sich in Creo
    ueber ihren Anstellwinkel verstellen, ohne dass etwas neu importiert
    werden muss - genau das ist der Zweck.
    """
    if not daten:
        return ""
    try:
        spec = AeroSpec.model_validate(daten)
        element = spec.elemente[0]
        profil = profil_fuer(element)
        achse = skelett.aus_element(
            element.model_copy(update={"pos_z": _lage(element)[2]}), profil)
        plan = skelett.plane_skelett([achse], regeln.Bezugsgeometrie.aus_datei())
        name = (skelettname or "").strip() or (
            _exportname(dateiname, element) + " Skelett")
        ziel = ablage() / (ordner or "export") / export.dateiname(name)
        skelett.schreibe(plan, ziel)
        return html.Div([
            html.Div(f"Skelett geschrieben: {ziel}", className="as-status-ok"),
            html.Div(f"{len(plan.sektionen)} Linien — Drehachse, Querlinie und "
                     f"die Bezugslinien des Reglements. Die Reihenfolge steht "
                     f"als Kommentar im Kopf der Datei.",
                     style={"marginTop": "4px"}),
        ])
    except Exception as fehler:
        return _fehlerkarte(fehler)


@app.callback(Output("kaskadentabelle", "data", allow_duplicate=True),
              Input("btn-stufe", "n_clicks"),
              State("kaskadentabelle", "data"), prevent_initial_call=True)
def _stufe_hinzufuegen(n, daten):
    """Ein weiteres Element anhaengen.

    Jedes weitere Element ist kuerzer und flacher als sein Vorgaenger - so
    bauen es alle, und so bleibt der Entwurf beim Hinzufuegen brauchbar.
    """
    zeilen = list(daten or [])
    if not zeilen:
        return [{"profil": "e58.dat", "sehne": 0.35, "winkel": -20.0,
                 "spalt": 0.015, "ueberlappung": 0.02}]
    letzte = zeilen[-1]
    return zeilen + [{
        "profil": letzte.get("profil", "e58.dat"),
        "sehne": round(max(float(letzte.get("sehne", 0.35)) - 0.07, 0.1), 3),
        "winkel": round(float(letzte.get("winkel", -20.0)) + 4.0, 1),
        "spalt": letzte.get("spalt", 0.015),
        "ueberlappung": letzte.get("ueberlappung", 0.02)}]


@app.callback(Output("fig-druckbild", "figure"),
              Output("fig-druckverlauf", "figure"),
              Output("druck-hinweis", "children"),
              Input("spec", "data"), Input(wert("kaskaden-y"), "value"))
def _druck_zeichnen(daten, y_schnitt=0.0):
    """Druckbild und cp-Verlauf am gewaehlten Schnitt.

    Eigener Callback und nicht an `_kaskade_zeichnen` angehaengt: Die
    Beiwerte dort brauchen NeuralFoil und einige Sekunden, die
    Druckverteilung nur das Panelverfahren und Millisekunden. Zusammen in
    einem Callback wuerde das Verschieben des Schnitts genauso lange
    dauern wie eine Beiwertrechnung - und genau das Verschieben soll
    fluessig sein.
    """
    leer = {"data": [], "layout": {"height": 340}}
    if not daten:
        return leer, leer, ""
    try:
        element = AeroSpec.model_validate(daten).elemente[0]
        elemente = _schnittelemente(element, y_schnitt)
        verlaeufe = aero_kaskade.druckverteilung(elemente,
                                                 element.anstellwinkel)

        spitzen = ", ".join(
            f"{v.name}: c_p {v.saugspitze:.2f} bei {v.saugspitze_bei * 100:.0f} % "
            f"der Sehne" for v in verlaeufe)
        hinweis = html.Div([
            html.Div(spitzen, style={"marginBottom": "5px"}),
            html.Div("Reibungsfrei gerechnet — das Panelverfahren kennt keine "
                     "Grenzschicht. Wo die Saugspitze sitzt und wie steil der "
                     "Druckanstieg dahinter ist, steht damit belastbar da; ob "
                     "die Strömung dort noch anliegt, beantwortet die "
                     "Abrissprüfung bei den Beiwerten. Der Ausschlag direkt "
                     "an der Nase ist eine numerische Spitze des Verfahrens "
                     "und keine echte — deshalb wird c_p_min erst ab 2 % "
                     "Sehne abgelesen."),
        ])
        return (darstellung.druckbild(elemente, verlaeufe),
                darstellung.druckverlauf(verlaeufe, float(y_schnitt or 0.0)),
                hinweis)
    except Exception as fehler:
        return leer, leer, _fehlerkarte(fehler)


def _schnittelemente(element, y_schnitt) -> list:
    """Die Kaskade im Schnitt an der Stelle y, oder eben der Schnitt selbst.

    Aus `_kaskade_zeichnen` herausgezogen, weil die Druckverteilung dieselbe
    Anordnung braucht. Zwei Kopien waeren zwei Stellen, an denen sich die
    Lage unterscheiden kann - und dann zeigte das Druckbild einen anderen
    Schnitt als die Zeichnung darueber.
    """
    haupt = profil_fuer(element)
    vorgaben = _vorgaben(element.kaskade)
    if element.spannweite is not None:
        return spannweite.kaskade_bei(
            haupt, element.spannweite, element.sehne, element.anstellwinkel,
            vorgaben, float(y_schnitt or 0.0),
            lage=(0.0, 0.0, _lage(element)[2]))
    return geo_kaskade.platziere(haupt, element.sehne, element.anstellwinkel,
                                 vorgaben, lage=(0.0, _lage(element)[2]))


@app.callback(Output("fig-kaskade", "figure"),
              Output("kaskaden-beiwerte", "children"),
              Input("spec", "data"), Input(wert("kaskadentempo"), "value"),
              Input(wert("kaskaden-y"), "value"))
def _kaskade_zeichnen(daten, tempo, y_schnitt=0.0):
    """Schnittbild und Beiwerte der Kaskade an der gewählten Stelle."""
    leer = {"data": [], "layout": {"height": 300}}
    if not daten:
        return leer, ""
    try:
        spec = AeroSpec.model_validate(daten)
        element = spec.elemente[0]
        elemente = _schnittelemente(element, y_schnitt)
        bild = darstellung.kaskadenschnitt(elemente, element.pos_z)

        if not aero_verfuegbar():
            return bild, html.Div(
                "Ohne NeuralFoil lassen sich keine Beiwerte rechnen. Die "
                "Geometrie steht trotzdem und laesst sich exportieren.",
                className="as-hinweis")

        # Der Boden bleibt in der Zeichnung sichtbar. In der 2D-Rechnung
        # wäre seine Spiegelung jedoch ohne Grenzschichtmodell unphysikalisch
        # stark; der tatsächliche Bodeneffekt muss später mit CFD abgeglichen
        # werden.
        beiwert = aero_kaskade.rechne(elemente, float(tempo or 15.0),
                                      mit_boden=False)
        return bild, _kaskadenkarte(
            elemente, beiwert, float(tempo or 15.0),
            max(st.y for st in element.spannweite.stuetzstellen)
            if element.spannweite is not None else 600.0)
    except Exception as fehler:
        return leer, _fehlerkarte(fehler)


def _kaskadenkarte(elemente, b, tempo: float = 15.0,
                   halbspannweite: float = 600.0) -> html.Div:
    """Die Beiwerte, mit der Unsicherheit daneben statt im Kleingedruckten.

    Der Beiwert allein beantwortet die Frage "wieviel Abtrieb" nicht - dafuer
    braucht es Geschwindigkeit und Flaeche. Beides steht jetzt dabei, samt
    der Reynoldszahl, ueber die die Geschwindigkeit auch in den Beiwert
    selbst eingeht.
    """
    from ..aero.profilpolare import DICHTE

    staudruck = 0.5 * DICHTE * tempo ** 2
    flaeche = b.gesamtsehne / 1000.0 * 2.0 * halbspannweite / 1000.0
    kraft_2d = -b.cl * staudruck * flaeche

    kopf = html.Div([
        html.Div([
            html.Div([html.Div(f"{b.cl:+.2f}", className="as-grosszahl"),
                      html.Div(f"CL auf die Gesamtsehne von "
                               f"{b.gesamtsehne:.0f} mm", className="as-hinweis")]),
            html.Div([html.Div(f"{kraft_2d:.0f} N", className="as-grosszahl"),
                      html.Div(f"bei {tempo:.1f} m/s ({tempo * 3.6:.0f} km/h), "
                               f"{2 * halbspannweite:.0f} mm Spannweite",
                               className="as-hinweis")]),
        ], className="as-leiste",
            style={"gridTemplateColumns": "repeat(auto-fit, minmax(150px, 1fr))"}),
        html.Div(f"Reynoldszahl {b.reynolds:,.0f}".replace(",", " ")
                 + " — die Geschwindigkeit geht auch darüber in den Beiwert "
                   "ein: Langsamer heißt dünnere Luftschicht am Profil und "
                   "früherer Abriss.", className="as-hinweis",
                 style={"marginTop": "6px"}),
        html.Div("Die Kraft ist ein Streifenwert über die ganze Spannweite, "
                 "ohne Verluste an den Flügelenden. Am endlichen Flügel liegt "
                 "sie rund ein Drittel darunter — „Abtrieb räumlich rechnen“ "
                 "weiter unten rechnet das mit Teilflügeln, Endplatten und "
                 "Boden.", className="as-hinweis",
                 style={"marginTop": "4px"}),
    ], style={"marginBottom": "10px"})

    zeilen = [html.Tr([html.Th("Element"), html.Th("Winkel"), html.Th("Spalt"),
                       html.Th("allein"), html.Th("im Verbund"), html.Th("Gewinn")])]
    for lage, e in zip(elemente, b.elemente):
        zeilen.append(html.Tr([
            html.Td(e.name), html.Td(f"{e.winkel:+.1f}°"),
            html.Td(f"{lage.spalt:.1f} mm" if lage.spalt else "—"),
            html.Td(f"{e.cl_allein:+.2f}"), html.Td(f"{e.cl_verbund:+.2f}"),
            html.Td(f"{e.gewinn:.2f}×",
                    className="as-status-ok" if e.gewinn > 1.05 else "")]))

    warnungen = []
    if b.abgerissen:
        betroffen = ", ".join(e.name for e in b.elemente if e.abgerissen)
        warnungen.append(
            f"Abriss gemeldet an: {betroffen}. Die Saugspitze übersteigt dort, "
            f"was die Grenzschicht des Profils trägt. Flachere Winkel oder ein "
            f"größerer Spalt helfen.")

    return html.Div([
        kopf,
        html.Table(zeilen, className="as-tabelle"),
        html.Div([html.Div(w, className="as-status-hinweis",
                           style={"marginTop": "8px"}) for w in warnungen]),
        html.Div([
            html.Div("Wie sicher ist das?", className="as-untertitel-dunkel",
                     style={"marginTop": "14px"}),
            html.Div([
                html.P([f"Reibungsfrei kämen {b.cl_reibungsfrei:+.2f} heraus. "
                        f"Der wahre Wert liegt dazwischen — das Modell rechnet "
                        f"die Grenzschicht über den Spalt hinweg nicht mit, "
                        f"und genau die hält die Strömung an."]),
                html.P("Für den VERGLEICH zweier Entwürfe ist das weniger "
                       "schlimm als für den Absolutwert: Der Fehler wirkt auf "
                       "beide in dieselbe Richtung."),
            ], className="as-hinweis"),
        ]),
    ])


@app.callback(Output("generator-ergebnis", "children"),
              Output("kombinationen", "data"),
              Input("btn-generator", "n_clicks"),
              State("spec", "data"), State(wert("kaskadentempo"), "value"),
              State(wert("maxelemente"), "value"),
              State(wert("innenbereich"), "value"),
              State("feinsuche", "value"), State("kanalwirkung", "value"),
              prevent_initial_call=True)
def _generator_rechnen(n, daten, tempo, maxelemente,
                       innenbereich=0.0, feinsuche=None, kanal=None):
    if not daten:
        return "", None
    try:
        spec = AeroSpec.model_validate(daten)
        element = spec.elemente[0]
        stufe = element.kaskade[0] if element.kaskade else Kaskadenstufe()

        ergebnis = aero_generator.suche(
            element.spannweite, element.sehne, element.anstellwinkel,
            float(tempo or 15.0),
            # Der Generator bekommt die Hoehe des TIEFSTEN Punkts und setzt
            # jede Variante selbst darauf - jedes Profil hat einen anderen.
            lage=(element.pos_x, element.pos_y, element.pos_z),
            elementzahlen=tuple(range(1, int(maxelemente or 3) + 1)),
            spalt=stufe.spalt, ueberlappung=stufe.ueberlappung,
            endplatte_mm=_endplattenhoehe(element),
            feinsuche=3 if feinsuche else 0,
            innenbereich_mm=float(innenbereich or 0.0),
            mit_boden=True if kanal is None else bool(kanal))

        # Jede Kombination so merken, wie die Tabellen sie brauchen: das
        # Hauptprofil fuer den Reiter Profil, die Flaps samt Teilfluegel-
        # Angaben fuer die Kaskadentabelle.
        gemerkt = [{"hauptprofil": b.hauptprofil,
                    "zeilen": [dict(z) for z in b.stufen]}
                   for b in [ergebnis.bester] + ergebnis.alternativen
                   if b is not None]
        return _generatorkarte(ergebnis), gemerkt
    except Exception as fehler:
        return _fehlerkarte(fehler), None


def _generatorkarte(e) -> html.Div:
    if e.bester is None:
        return html.Div([
            html.Div("Keine brauchbare Kombination gefunden.",
                     className="as-ampel-kopf fehl"),
            html.Div([html.Div(b) for b in e.begruendung],
                     className="as-hinweis"),
        ])

    zeilen = [html.Tr([html.Th("Elemente"), html.Th("Hauptprofil"),
                       html.Th("Flapprofil"), html.Th("Flapwinkel"),
                       html.Th("Variante"), html.Th("Abtrieb"), html.Th("L/D"),
                       html.Th("Sehne"), html.Th("Prüfung"), html.Th("")])]
    for i, b in enumerate([e.bester] + e.alternativen):
        zeilen.append(html.Tr([
            html.Td(str(b.elemente)), html.Td(b.hauptprofil.replace(".dat", "")),
            html.Td(b.flapprofil.replace(".dat", "")),
            html.Td(_flapbeschreibung(b)),
            html.Td(b.variante if b.raeumlich else "nur im Schnitt"),
            html.Td(f"{b.abtrieb:.0f} N"), html.Td(f"{b.wirkungsgrad:.1f}"),
            html.Td(f"{b.gesamtsehne:.0f} mm"), html.Td(_pruefzeichen(b)),
            html.Td(html.Button("übernehmen",
                                id={"typ": "kombination", "nr": i}, n_clicks=0,
                                className="as-knopf as-knopf-leer",
                                style={"width": "auto", "padding": "3px 10px",
                                       "fontSize": "11.5px", "marginTop": 0}))]))

    return html.Div([
        html.Div(f"{e.bester.abtrieb:.0f} N", className="as-grosszahl"),
        html.Div(f"mit {e.bester.elemente} Element(en): "
                 f"{e.bester.hauptprofil.replace('.dat', '')} + "
                 f"{e.bester.flapprofil.replace('.dat', '')}"
                 + (f" — {e.bester.variante}" if e.bester.raeumlich else ""),
                 className="as-hinweis", style={"marginBottom": "12px"}),
        html.Div([html.Div(h, className="as-status-hinweis",
                           style={"marginBottom": "4px"})
                  for h in e.bester.hinweise],
                 style={"marginBottom": "8px"}) if e.bester.hinweise
        else html.Div(),
        html.Table(zeilen, className="as-tabelle"),
        html.Div([html.Div(b, style={"marginTop": "5px"})
                  for b in e.begruendung],
                 className="as-hinweis", style={"marginTop": "12px"}),
        html.Div("Übernehmen setzt Hauptprofil und die Elemententabelle oben, "
                 "samt Teilflügel-Bereichen und Winkeln außen. Sehne, "
                 "Anstellwinkel und Spannweite bleiben, wie sie sind — der "
                 "Generator hat sie nicht verändert.",
                 className="as-hinweis", style={"marginTop": "10px"}),
    ])


def _flapbeschreibung(b) -> str:
    """Flapwinkel samt Teilfluegel-Angaben, knapp fuer eine Tabellenzelle."""
    if not b.stufen:
        return ", ".join(f"{w:+.0f}°" for w in b.flapwinkel) or "—"
    teile = []
    for z in b.stufen:
        text = f"{z['winkel']:+.0f}°"
        if z.get("winkel_aussen") is not None:
            text += f"→{z['winkel_aussen']:+.0f}°"
        if z.get("y_von") is not None:
            text += f" ab {z['y_von']:.0f}"
        if z.get("y_bis") is not None:
            text += f" bis {z['y_bis']:.0f}"
        teile.append(text)
    return ", ".join(teile)


def _pruefzeichen(b):
    if not b.raeumlich:
        return html.Span("—", className="as-hinweis")
    maengel = []
    if not b.brauchbar:
        maengel.append("Abriss")
    if b.durchdringungsfrei is False:
        maengel.append("Durchdringung")
    if b.regelkonform is False:
        maengel.append("Reglement")
    if not maengel:
        return html.Span("✓", className="as-status-ok")
    return html.Span("✗ " + ", ".join(maengel), className="as-status-hinweis")


@app.callback(Output("kaskadentabelle", "data", allow_duplicate=True),
              Output("katalogdatei", "value"),
              Output("kombination-uebernommen", "children"),
              Input({"typ": "kombination", "nr": ALL}, "n_clicks"),
              State("kombinationen", "data"), prevent_initial_call=True)
def _kombination_uebernehmen(klicks, kombinationen):
    """Setzt eine Kombination aus dem Generator als aktuellen Entwurf.

    Zwei Ziele auf einmal: das Hauptprofil im Reiter Profil und die
    Elemententabelle hier. Beides gehoert zusammen - eine Kombination ohne ihr
    Hauptprofil ist keine.

    Sehne, Anstellwinkel und Spannweite bleiben unangetastet: Der Generator
    hat sie als Vorgabe BEKOMMEN und nicht veraendert; sie jetzt zu
    ueberschreiben waere eine Aenderung, die niemand angefordert hat.
    """
    leer = (no_update,) * 3
    if not kombinationen or not klicks or not any(k for k in klicks):
        return leer

    ausloeser = callback_context.triggered_id
    if not isinstance(ausloeser, dict):
        return leer
    nummer = int(ausloeser.get("nr", 0))
    if nummer >= len(kombinationen):
        return leer

    gewaehlt = kombinationen[nummer]
    zeilen = gewaehlt["zeilen"]
    anzahl = len(zeilen) + 1
    meldung = (f"Übernommen: {anzahl} Element(e) mit "
               f"{gewaehlt['hauptprofil'].replace('.dat', '')} als "
               f"Hauptelement"
               + (f" und {len(zeilen)} Flap(s)." if zeilen else "."))
    return zeilen, gewaehlt["hauptprofil"], html.Div(
        meldung + " Die Elemententabelle oben ist gesetzt; das Schnittbild und "
        "die Beiwerte rechnen sich neu.", className="as-status-ok")


@app.callback(Output("fig-kaskade3d", "figure"),
              Output("kaskade3d-pruefung", "children"),
              Input("spec", "data"), Input("reiter", "value"))
def _kaskade_raeumlich(daten, reiter):
    """3D-Bild, Durchdringung, Fertigung und Reglement der ganzen Kaskade.

    Nur im Reiter Kaskade: Das kostet eine bis zwei Sekunden, und es soll
    nicht bei jedem Tippen im Reiter Profil mitlaufen.
    """
    leer = {"data": [], "layout": {"height": 300}}
    if not daten or reiter != "kaskade":
        return no_update, no_update
    try:
        spec = AeroSpec.model_validate(daten)
        element = spec.elemente[0]
        if element.spannweite is None:
            return leer, html.Div("Ohne Sektionstabelle gibt es keine "
                                  "Spannweite.", className="as-hinweis")
        haupt = profil_fuer(element)
        vorgaben = _vorgaben(element.kaskade)
        stapel = spannweite.kaskadenschnitte(
            haupt, element.spannweite, element.sehne, element.anstellwinkel,
            vorgaben, 30, lage=_lage(element))
        pruefung = spannweite.pruefe_kaskade_raeumlich(stapel, vorgaben,
                                                       element.spannweite)
        namen = ["Hauptelement"] + [
            f"Flap {i} ({k.profil.replace('.dat', '')})"
            for i, k in enumerate(element.kaskade, start=1)]
        profile = [haupt] + [v.profil for v in vorgaben]
        return (darstellung.kaskade3d(stapel, namen, pruefung.befunde),
                _raumkarte(pruefung, stapel, namen, profile,
                           element.fertigung_wirksam(spec.fertigung)))
    except Exception as fehler:
        return leer, _fehlerkarte(fehler)


def _raumkarte(pruefung, stapel, namen, profile, fertigung) -> html.Div:
    """Durchdringung, Fertigung je Element und Reglement, untereinander."""
    kopf = html.Div("Die Flächen schneiden sich nicht"
                    if pruefung.durchdringungsfrei
                    else "Flächen durchdringen sich",
                    className="as-ampel-kopf "
                    + ("ok" if pruefung.durchdringungsfrei else "fehl"))
    befunde = []
    for b in pruefung.befunde:
        zeichen = {"ok": "✓", "fehler": "✗"}.get(b.stufe, "!")
        klasse = {"ok": "ok", "fehler": "fehler"}.get(b.stufe, "hinweis")
        befunde.append(html.Div([html.Span(zeichen,
                                           className=f"as-zeichen {klasse}"),
                                 html.Span(b.text)], className="as-befund"))

    tabelle = [html.Tr([html.Th("Element"), html.Th("Schnitte"),
                        html.Th("kleinste Sehne"), html.Th("Fertigung")])]
    for name, profil, st in zip(namen, profile, stapel):
        if not st:
            tabelle.append(html.Tr([html.Td(name), html.Td("0"), html.Td("—"),
                                    html.Td("liegt außerhalb der Spannweite",
                                            className="as-status-hinweis")]))
            continue
        kleinste = min(s.sehne for s in st)
        geprueft = profil.pruefe_fertigung(fertigung, kleinste)
        harte = [b for b in geprueft if not b.ok and b.blockiert]
        weiche = [b for b in geprueft if not b.ok and not b.blockiert]
        if harte:
            zelle = html.Td("✗ " + "; ".join(
                f"{b.pruefung} {b.ist:.2f} statt ≥ {b.soll:.2f} {b.einheit}"
                for b in harte), className="as-status-hinweis")
        elif weiche:
            zelle = html.Td("! " + "; ".join(b.pruefung for b in weiche))
        else:
            zelle = html.Td("✓ baubar", className="as-status-ok")
        tabelle.append(html.Tr([html.Td(name), html.Td(str(len(st))),
                                html.Td(f"{kleinste:.0f} mm"), zelle]))

    alle = [s for st in stapel for s in st]
    return html.Div([
        kopf, html.Div(befunde),
        html.Div("Fertigung je Element, bei seiner kleinsten Sehne",
                 className="as-untertitel-dunkel", style={"marginTop": "12px"}),
        html.Table(tabelle, className="as-tabelle"),
        html.Div(_regelpruefung_karte(alle), style={"marginTop": "12px"})
        if alle else html.Div(),
    ])


@app.callback(Output("kaskade3d-ergebnis", "children"),
              Input("btn-kaskade3d", "n_clicks"),
              State("spec", "data"), State(wert("kaskadentempo"), "value"),
              State("kanalwirkung", "value"),
              State(wert("abgleich"), "value"), prevent_initial_call=True)
def _kaskade_abtrieb(n, daten, tempo, kanal, abgleich):
    """Abtrieb der ganzen Kaskade, auf Knopfdruck - dauert einige Sekunden."""
    if not daten:
        return ""
    try:
        spec = AeroSpec.model_validate(daten)
        element = spec.elemente[0]
        if element.spannweite is None:
            return html.Div("Ohne Sektionstabelle gibt es keine Spannweite.",
                            className="as-hinweis")
        if not aero_verfuegbar():
            return html.Div("Ohne NeuralFoil lässt sich kein Abtrieb rechnen.",
                            className="as-hinweis")
        ergebnis = aero_kaskade3d.rechne(
            profil_fuer(element), element.spannweite, element.sehne,
            element.anstellwinkel, _vorgaben(element.kaskade),
            float(tempo or 15.0),
            lage=_lage(element),
            endplatte_mm=_endplattenhoehe(element), mit_boden=bool(kanal),
            abgleich=float(abgleich or 1.0))
        return _kaskadenabtriebskarte(ergebnis, float(tempo or 15.0))
    except Exception as fehler:
        return _fehlerkarte(fehler)


def _kaskadenabtriebskarte(r, tempo: float = 15.0) -> html.Div:
    k = r.kraefte

    def zahl(wert, text):
        return html.Div([html.Div(wert, className="as-grosszahl"),
                         html.Div(text, className="as-hinweis")])

    zahlen = html.Div([
        zahl(f"{r.abtrieb:.0f} N", f"Abtrieb bei {tempo:.1f} m/s, "
                                   f"beide Seiten"),
        zahl(f"{r.widerstand:.1f} N", "Widerstand"),
        zahl(f"{r.wirkungsgrad:.1f}", "Abtrieb je Widerstand"),
        zahl(f"{k.cl:+.2f}", "CL auf die Grundrissfläche"),
        zahl(f"×{k.endplattenfaktor:.2f}", "wirksame Streckung durch Endplatten"),
    ], className="as-leiste",
        style={"gridTemplateColumns": "repeat(auto-fit, minmax(150px, 1fr))",
               "marginBottom": "12px"})

    warnungen = []
    if not k.konvergiert:
        warnungen.append("Die Rechnung ist nicht auskonvergiert — die Zahl ist "
                         "unsicher.")
    if k.abgerissen > 0.02:
        warnungen.append(f"Auf {k.abgerissen * 100:.0f} % der Fläche ist die "
                         f"Strömung abgerissen.")
    warnungen += r.hinweise

    stellen = [html.Tr([html.Th("y"), html.Th("Elemente"), html.Th("Gesamtsehne"),
                        html.Th("Winkel Haupt"), html.Th("CL im Schnitt"),
                        html.Th("Kanal"), html.Th("im Schnitt")])]
    for st in r.stuetzwerte:
        stellen.append(html.Tr([
            html.Td(f"{st.y:.0f} mm"), html.Td(", ".join(st.namen)),
            html.Td(f"{st.gesamtsehne:.0f} mm"), html.Td(f"{st.winkel:+.1f}°"),
            html.Td(f"{float(st.polare.cl_bei(st.winkel)):+.2f}"),
            html.Td(f"×{st.bodenwirkung.faktor:.2f}" if st.bodenwirkung else "—"),
            html.Td("abgerissen" if st.abgerissen else "anliegend",
                    className="as-status-hinweis" if st.abgerissen
                    else "as-status-ok")]))

    return html.Div([
        zahlen,
        html.Div([html.Div(w, className="as-status-hinweis",
                           style={"marginBottom": "5px"}) for w in warnungen]),
        html.Div("Die gerechneten Stellen", className="as-untertitel-dunkel",
                 style={"marginTop": "10px"}),
        html.Table(stellen, className="as-tabelle"),
        html.Div([
            html.P("An jeder Stelle wird die Kaskade im Schnitt gebaut und bei "
                   "fünf Anströmwinkeln gerechnet (Panelverfahren und "
                   "NeuralFoil). Die Traglinie verteilt das über die "
                   "Spannweite — innen und außen dürfen dabei verschiedene "
                   "Elemente arbeiten."),
            html.P([html.B("Endplatten: "), "nach Hoerner, AR·(1 + 1,9·h/b), "
                    "belegt bis h/b = 0,4 (Soso & Selig, SAE 2002-01-3313). ",
                    html.B("Boden: "), "Kanalwirkung aus dem Panelverfahren bis "
                    "0,4 Sehnen, darunter festgehalten; unter dem "
                    "Abtriebsmaximum — h/c ≈ 0,15 für Kaskaden, 0,1 für "
                    "Einzelflügel (Zerihan & Zhang) — zurückgenommen."]),
            html.P([html.B("Nicht enthalten: "), "Räder, Aufstau vor dem "
                    "Fahrzeug, Unterboden, und die Grenzschicht über den Spalt "
                    "— gut abgestimmte Kaskaden werden eher unterschätzt. Zum "
                    "Vergleich von Entwürfen, nicht als Messwert. Mit einem "
                    "CFD-Wert lässt sich über den Abgleichfaktor kalibrieren."]),
        ], className="as-hinweis", style={"marginTop": "12px"}),
    ])


def _regelkarte(plan) -> html.Div:
    """Prueft den Fluegel gegen beide Regelstaende und zeigt es nebeneinander.

    Nur beim 3D-Fluegel: Ein einzelner Profilschnitt hat keine Lage am
    Fahrzeug, und ohne Lage laesst sich keine einzige Regel aus T 8.2 pruefen.
    Eine Ampel, die dann trotzdem gruen meldet, waere schlimmer als keine.
    """
    if not plan.ist_fluegel or not plan.stapel:
        return html.Div()
    return _regelpruefung_karte(plan.stapel)


def _regelpruefung_karte(stapel) -> html.Div:
    """Die Regelpruefung fuer einen Schnittstapel - Fluegel oder Kaskade."""
    bezug = regeln.Bezugsgeometrie.aus_datei()
    vorne = max(0.0, -min(s.punkte[:, 0].min() for s in stapel))
    zustand = regeln.Fahrzustand.bremsend(vorne)

    spalten = []
    for satz in regeln.alle_staende():
        befunde = regeln.pruefe_fluegel(stapel, satz, bezug, zustand)
        schlecht = [b for b in befunde if not b.ok]
        harte = [b for b in schlecht if b.blockiert]

        kopf = ("Regelkonform" if not schlecht else
                (f"{len(harte)} Verstoß" if len(harte) == 1 else
                 f"{len(harte)} Verstöße") if harte else
                f"{len(schlecht)} Punkt(e) zu prüfen")
        spalten.append(html.Div([
            html.Div([
                html.Span(satz.version, style={"fontWeight": 700}),
                html.Span(" · Entwurf, nicht verbindlich" if satz.entwurf
                          else " · geltend", className="as-regel"),
            ], style={"marginBottom": "6px"}),
            html.Div(kopf, className="as-ampel-kopf "
                     + ("fehl" if harte else "ok"),
                     style={"fontSize": "13.5px"}),
            html.Div([_regelzeile(b) for b in befunde]),
        ], className="as-spalte-rechts", style={"minWidth": "340px"}))

    return _karte([
        _ueberschrift("Regelprüfung im Fahrzustand"),
        html.Div(f"Geprüft über den Federungs-Envelope, wie T 8.2.4 es "
                 f"verlangt: {zustand.hoch:.1f} mm höher beim Ausfedern, "
                 f"{zustand.tief:.1f} mm tiefer beim Bremsen "
                 f"({zustand.quelle}).", className="as-hinweis",
                 style={"marginBottom": "12px"}),
        html.Div(spalten, className="as-zeile", style={"gap": "24px"}),
    ])


def _regelzeile(b) -> html.Div:
    stufe = "ok" if b.ok else b.stufe
    zeichen = "✓" if b.ok else ("✗" if b.stufe == "fehler" else "!")
    pfeil = "≤" if b.richtung == "max" else "≥"
    zeilen = [html.Div([
        html.Span(zeichen, className=f"as-zeichen {stufe}"),
        html.Span(b.pruefung, className="as-pruefung"),
        html.Span(f"  {b.ist:.1f} {pfeil} {b.grenze:.1f} {b.einheit}",
                  className="as-messwert"),
        html.Span(f"  {b.regel}", className="as-regel"),
    ])]
    if b.ort and not b.ok:
        zeilen.append(html.Div(b.ort, className="as-befund-hinweis"))
    if b.hinweis and not b.ok:
        zeilen.append(html.Div(b.hinweis, className="as-befund-hinweis"))
    return html.Div(zeilen, className="as-befund")


@app.callback(Output("ub-ergebnis", "children"),
              Output("fig-ub-schnitt", "figure"),
              Output("fig-ub-druck", "figure"),
              Output("fig-ub-kennlinie", "figure"),
              Input("spec", "data"), Input(wert("ub-tempo"), "value"))
def _unterboden_rechnen(daten, tempo):
    """Live, weil das Kanalmodell Millisekunden braucht - anders als die
    Traglinie. Die Kennlinie rechnet sieben Zustaende, auch das ist schnell."""
    leer = {"data": [], "layout": {"height": 280}}
    if not daten:
        return "", leer, leer, leer
    try:
        spec = AeroSpec.model_validate(daten)
        if spec.unterboden is None:
            return (html.Div("Kein Unterboden im Entwurf — oben \u201eUnterboden "
                             "rechnen\u201c anhaken.", className="as-hinweis"),
                    leer, leer, leer)
        v = float(tempo or 20.0)
        e = aero_unterboden.rechne(spec.unterboden, spec.lage, v)
        k = aero_unterboden.kennlinie(spec.unterboden, spec.lage, v)
        befunde = aero_unterboden.pruefe(spec.unterboden, spec.lage,
                                         regeln.lade())
        return (_unterbodenkarte(e, k, befunde),
                darstellung.unterbodenschnitt(e, spec.unterboden),
                darstellung.bodendruck(e),
                darstellung.hoehenkennlinie(k))
    except Exception as fehler:
        return _fehlerkarte(fehler), leer, leer, leer


def _unterbodenkarte(e, k, befunde) -> html.Div:
    def zahl(wert, text):
        return html.Div([html.Div(wert, className="as-grosszahl"),
                         html.Div(text, className="as-hinweis")])

    kinder = [
        _ueberschrift(f"Bei {e.geschwindigkeit:.0f} m/s"),
        html.Div([
            zahl(f"{e.abtrieb:.0f} N", "Abtrieb"),
            zahl(f"{e.widerstand:.1f} N", "Widerstand"),
            zahl(f"{e.wirkungsgrad:.1f}", "Abtrieb je Widerstand"),
            zahl(f"{e.druckpunkt_x:.0f} mm", "Druckpunkt ab Vorderachse"),
            zahl(f"{e.diffusor_winkel_wirksam:.1f}°", "Diffusor wirksam, samt Rake"),
            zahl(f"{k.stabilitaet:.2f}", "Stabilität über ±15 mm Hub"),
        ], className="as-leiste",
            style={"gridTemplateColumns": "repeat(auto-fit, minmax(150px, 1fr))"}),
    ]
    for h in e.hinweise:
        kinder.append(html.Div(h, className="as-status-hinweis",
                               style={"marginTop": "7px"}))
    for b in befunde:
        kinder.append(html.Div([
            html.Span("✓" if b.ok else "✗",
                      className=f"as-zeichen {'ok' if b.ok else 'fehler'}"),
            html.Span(b.text, className="as-pruefung"),
            html.Span(f"  {b.ist:.1f} mm", className="as-messwert"),
            html.Span(f"  {b.regel}", className="as-regel"),
        ], style={"marginTop": "5px"}))
    kinder.append(html.Div(
        "Kanalmodell: Die Richtung jeder Änderung ist belastbar, die Newton "
        "sind es erst nach dem CFD-Abgleich — vor allem die Abdichtung ist "
        "geschätzt. Räder, Seitenkästen und der Nachlauf des Frontflügels "
        "fehlen.", className="as-hinweis", style={"marginTop": "9px"}))
    return _karte(kinder)


# Fluegelkraefte je Entwurf und Geschwindigkeit. Die Nickwanderung rechnet
# denselben Fluegel in fuenf Lagen; wer danach nur die Zielbalance aendert,
# soll nicht noch einmal warten.
_FLUEGEL_ZWISCHENSPEICHER: dict[str, object] = {}


def _fluegelkraefte(element, geschwindigkeit: float):
    """Abtrieb eines Fluegels auf demselben Weg wie in den Reitern Flügel
    und Kaskade - mit Kaskade die räumliche Kaskadenrechnung, sonst die
    Traglinie mit Kanalwirkung."""
    schluessel = json.dumps(element.model_dump(mode="json"), sort_keys=True) \
        + f"|{geschwindigkeit:.3f}"
    if schluessel in _FLUEGEL_ZWISCHENSPEICHER:
        return _FLUEGEL_ZWISCHENSPEICHER[schluessel]
    profil = profil_fuer(element)
    if element.kaskade:
        kraefte = aero_kaskade3d.rechne(
            profil, element.spannweite, element.sehne, element.anstellwinkel,
            _vorgaben(element.kaskade), geschwindigkeit, lage=_lage(element),
            endplatte_mm=_endplattenhoehe(element)).kraefte
    else:
        stapel = spannweite.schnitte(profil, element.spannweite, element.sehne,
                                     element.anstellwinkel, 60,
                                     lage=_lage(element))
        kraefte, _ = aero_boden.fluegel(stapel, profil, geschwindigkeit,
                                        endplatte_mm=_endplattenhoehe(element))
    if len(_FLUEGEL_ZWISCHENSPEICHER) > 128:
        _FLUEGEL_ZWISCHENSPEICHER.clear()
    _FLUEGEL_ZWISCHENSPEICHER[schluessel] = kraefte
    return kraefte


def _paket(spec: AeroSpec, weitere: list[str] | None) -> AeroSpec:
    """Das Spec im Editor plus die dazugenommenen, als ein Paket-Spec."""
    return aero_paket.bauen(spec, [AeroSpec.laden(_finde(pfad))
                                   for pfad in weitere or []])


def _regelverstoesse(element, lage=None) -> list[str]:
    """Harte Regelverstoesse eines Fluegels - fuer die Front des Paket-DoE.

    In der Fahrzeuglage der Variante: Rake hebt oder senkt den Fluegel und
    stellt ihn steiler, genau wie in der Balance-Rechnung. Gegen den
    Fahrzustand-Envelope wie im Reiter Fahrzeug & Regeln. Mit grobem
    Profilraster (12 Punkte) - fuer Hoehen, Breiten und Laengen reicht das,
    und die Pruefung bleibt bei einer halben Sekunde.
    """
    if lage is not None:
        x_ref = float(element.pos_x) + 0.25 * float(element.sehne)
        element = element.model_copy(update={
            "pos_z": float(element.pos_z) + lage.versatz(x_ref),
            "anstellwinkel": float(element.anstellwinkel) - lage.rake_grad})
    teile = _elementstapel(element, punkte=12)
    stapel = [s for teil in teile for s in teil]
    if element.endplatte is not None:
        stapel = stapel + geo_endplatte.schnitte(teile, element.endplatte)
    return [f"{b.regel} {b.pruefung}" for b in
            regeln.pruefe_fluegel(stapel, regeln.lade(), None, regeln.Fahrzustand())
            if b.blockiert]


def _gesamtfahrzeug(spec: AeroSpec, weitere: list[str] | None):
    """Fluegel und Unterboden aus dem Spec im Editor und den dazugenommenen."""
    p = _paket(spec, weitere)
    return aero_paket.fluegel_des_pakets(p), p.unterboden


@app.callback(Output("bal-ergebnis", "children"),
              Output("fig-balance", "figure"),
              Output("fig-wanderung", "figure"),
              Input("btn-balance", "n_clicks"),
              State("spec", "data"), State("bal-specs", "value"),
              State(wert("bal-tempo"), "value"), State(wert("bal-ziel"), "value"),
              State("bal-nicken", "value"), State("bal-drs", "value"),
              prevent_initial_call=True)
def _balance_rechnen(n, daten, weitere, tempo, ziel, nicken, drs_offen=None):
    leer = {"data": [], "layout": {"height": 280}}
    if not daten:
        return "", leer, leer
    try:
        if not aero_verfuegbar():
            return (html.Div("Ohne NeuralFoil lässt sich kein Flügelabtrieb "
                             "rechnen.", className="as-hinweis"), leer, leer)
        spec = AeroSpec.model_validate(daten)
        fluegel, unterboden = _gesamtfahrzeug(spec, weitere)
        if drs_offen:
            # Auf der Geraden: Die Balance springt beim Oeffnen nach vorn,
            # weil der Heckfluegel Abtrieb verliert. Wie weit, ist die Frage,
            # die sich beim Schliessen am Kurveneingang stellt.
            from ..aero import drs
            fluegel = [(n_, drs.element_offen(e)) for n_, e in fluegel]
        v = float(tempo or 20.0)
        radstand = regeln.Bezugsgeometrie.aus_datei().radstand
        ziel = float(ziel) if ziel not in (None, "") else None

        if nicken:
            reihe = aero_gesamt.wanderung(fluegel, unterboden, spec.lage,
                                          _fluegelkraefte, v, radstand)
            mitte = next(b for b in reihe if b.zustand.nick_grad == 0.0)
        else:
            mitte = aero_gesamt.bilanz(fluegel, unterboden, spec.lage,
                                       _fluegelkraefte, v, radstand)
            reihe = []
        karte = _balancekarte(mitte, reihe, ziel)
        if drs_offen:
            karte.children.insert(0, html.Div("DRS offen", className="as-status-hinweis"))
        return (karte,
                darstellung.balancebild(mitte, ziel),
                darstellung.wanderungsbild(reihe, ziel) if reihe else leer)
    except Exception as fehler:
        return _fehlerkarte(fehler), leer, leer


def _balancekarte(b, reihe, ziel) -> html.Div:
    def zahl(wert, text):
        return html.Div([html.Div(wert, className="as-grosszahl"),
                         html.Div(text, className="as-hinweis")])

    balance = 100.0 * b.balance_vorne
    zahlen = [
        zahl(f"{b.abtrieb:.0f} N", "Abtrieb gesamt"),
        zahl(f"{b.widerstand:.1f} N", "Widerstand gesamt"),
        zahl(f"{b.wirkungsgrad:.1f}", "Abtrieb je Widerstand"),
        zahl(f"{balance:.1f} %" if math.isfinite(balance) else "—",
             "Balance vorn"),
        zahl(f"{b.last_vorne:.0f} / {b.last_hinten:.0f} N",
             "Achslast vorn / hinten"),
    ]
    if reihe:
        empf = aero_gesamt.empfindlichkeit(reihe)
        zahlen.append(zahl(f"{empf:+.1f} %/°" if math.isfinite(empf) else "—",
                           "Wanderung je Grad Nicken"))

    kinder = [_ueberschrift(f"Bei {b.geschwindigkeit:.0f} m/s, "
                            f"Rake und Konstruktionslage"),
              html.Div(zahlen, className="as-leiste",
                       style={"gridTemplateColumns":
                              "repeat(auto-fit, minmax(150px, 1fr))"})]
    if ziel is not None and math.isfinite(balance):
        abweichung = balance - ziel
        kinder.append(html.Div(
            f"{abs(abweichung):.1f} Prozentpunkte "
            f"{'zu weit vorn' if abweichung > 0 else 'zu weit hinten'} "
            f"gegenüber dem Ziel von {ziel:.0f} %.",
            className="as-status-hinweis" if abs(abweichung) > 3
            else "as-hinweis", style={"marginTop": "7px"}))

    zeilen = [html.Tr([html.Th(t) for t in (
        "Teil", "Abtrieb [N]", "Widerstand [N]", "x [mm]", "Last vorn [N]", "")])]
    for t in b.beitraege:
        zeilen.append(html.Tr([
            html.Td(t.name), html.Td(f"{t.abtrieb:.0f}"),
            html.Td(f"{t.widerstand:.1f}" if math.isfinite(t.widerstand) else "—"),
            html.Td(f"{t.x:.0f}"), html.Td(f"{t.last_vorne(b.radstand):.0f}"),
            html.Td(t.hinweis, className="as-hinweis")]))
    kinder.append(html.Table(zeilen, className="as-tabelle",
                             style={"marginTop": "10px"}))
    for h in b.hinweise:
        kinder.append(html.Div(h, className="as-status-hinweis",
                               style={"marginTop": "7px"}))
    kinder.append(html.Div(
        "Die Teile werden einzeln gerechnet und addiert. Es fehlen Räder, "
        "Karosserie und jede Wechselwirkung, vor allem der Nachlauf des "
        "Frontflügels auf dem Unterboden. Rake und Nicken wirken hier auch "
        "auf die Flügel (Höhe und Anstellwinkel). Die Reiter Flügel und "
        "Kaskade rechnen ohne Rake.", className="as-hinweis",
        style={"marginTop": "9px"}))
    return _karte(kinder)


# Kennfelder je Paket, Geschwindigkeit und Raum. Wer denselben Lauf mit mehr
# Varianten wiederholt, soll die Minute fuer die Kennfelder nicht noch
# einmal warten.
_KENNFELD_ZWISCHENSPEICHER: dict[str, dict] = {}


def _paket_datei(datei: str | None) -> Path:
    return ablage() / (datei or "export/doe_paket.yaml")


@app.callback(Output("fig-paket", "figure"), Output("paket-status", "children"),
              Input("btn-paket", "n_clicks"), Input("btn-paket-laden", "n_clicks"),
              State("spec", "data"), State("bal-specs", "value"),
              State(wert("paket-n"), "value"), State(wert("bal-tempo"), "value"),
              State(wert("bal-ziel"), "value"), State("paket-datei", "value"),
              State("paket-groesse", "value"),
              prevent_initial_call=True)
def _paket_doe(n_rechnen, n_laden, daten, weitere, n, tempo, ziel, datei,
               groesse=None):
    leer = {"data": [], "layout": {"height": 400}}
    pfad = _paket_datei(datei)
    try:
        spec = AeroSpec.model_validate(daten) if daten else None
        if _ausgeloest_von("btn-paket"):
            if not aero_verfuegbar():
                return leer, html.Div("Ohne NeuralFoil lassen sich keine "
                                      "Flügelkennfelder rechnen.",
                                      className="as-status-hinweis")
            if ziel in (None, ""):
                return leer, html.Div("Erst eine Zielbalance eintragen.",
                                      className="as-status-hinweis")
            p = _paket(spec, weitere)
            v = float(tempo or 20.0)
            radstand = regeln.Bezugsgeometrie.aus_datei().radstand
            parameter = aero_paket.raum(p, groesse=bool(groesse))
            schluessel = f"{p.hash()}|{v:.3f}|" + "|".join(
                f"{q.pfad}:{q.von}:{q.bis}" for q in parameter)
            felder = _KENNFELD_ZWISCHENSPEICHER.get(schluessel)
            if felder is None:
                felder = aero_paket.kennfelder(p, parameter, _fluegelkraefte,
                                               v, radstand)
                if len(_KENNFELD_ZWISCHENSPEICHER) > 8:
                    _KENNFELD_ZWISCHENSPEICHER.clear()
                _KENNFELD_ZWISCHENSPEICHER[schluessel] = felder
            lauf, bewertung = aero_paket.laufen(
                p, _fluegelkraefte, float(ziel), int(n or 200),
                parameter=parameter, geschwindigkeit=v, radstand=radstand,
                regelsatz=regeln.lade(), felder=felder,
                pruefen=_regelverstoesse)
            lauf.speichern(pfad)
        else:
            if not pfad.is_file():
                return leer, html.Div(f"Keine Ergebnisdatei unter {pfad}.",
                                      className="as-status-hinweis")
            lauf, bewertung = aero_doe.Lauf.laden(pfad), None
        return darstellung.paketbild(lauf), _paketstatus(lauf, pfad, ziel,
                                                         bewertung)
    except Exception as fehler:
        return leer, _fehlerkarte(fehler)


def _paketstatus(lauf, pfad, ziel, bewertung) -> html.Div:
    gespeichert = lauf.zusatz.get("zielbalance")
    zeilen = [html.Div(f"{len(lauf.varianten)} Varianten, {lauf.gueltige} "
                       f"gültig, {len(lauf.front)} auf der Pareto-Front"
                       + (f", Zielbalance {gespeichert:.0f} % vorn"
                          if gespeichert is not None else "")
                       + f". Gespeichert in {pfad}.", className="as-status-ok")]
    if (gespeichert is not None and ziel not in (None, "")
            and abs(float(ziel) - gespeichert) > 1e-9):
        zeilen.append(html.Div(
            f"Der Lauf wurde auf {gespeichert:.0f} % optimiert, im Feld steht "
            f"{float(ziel):.0f} %. Balancefehler und Front beziehen sich auf "
            f"{gespeichert:.0f} %.", className="as-status-hinweis"))
    gueltig = [e for e in lauf.ergebnisse if e.get("gueltig")]
    if gueltig:
        bester = min(gueltig, key=lambda e: e["balancefehler"])
        if bester["balancefehler"] > 3.0:
            # Das ist die wichtigste Auskunft des ganzen Laufs, wenn sie
            # zutrifft: Mit Winkeln allein ist die Balance nicht zu retten.
            zeilen.append(html.Div(
                f"Die Zielbalance ist in diesem Raum nicht erreichbar: Am "
                f"nächsten kommt {bester['balance']:.1f} % vorn "
                f"({bester['balancefehler']:.1f} Prozentpunkte daneben). Mit "
                f"±3° Anstellwinkel allein geht es nicht — Flügelgröße, "
                f"Lage oder Elementzahl müssen sich ändern.",
                className="as-status-hinweis"))
    geprueft = lauf.zusatz.get("regeln_geprueft")
    if geprueft is not None:
        verletzt = sum(1 for e in lauf.ergebnisse if e.get("regeln") == "verletzt")
        zeilen.append(html.Div(
            f"Regelprüfung (FS Rules 2027 v1.0) auf der Front: {geprueft} "
            f"Varianten geprüft, {verletzt} wegen Verstoß aussortiert. "
            f"Varianten abseits der Front sind nicht geprüft.",
            className="as-hinweis"))
    if bewertung is not None and bewertung.ausserhalb:
        zeilen.append(html.Div(
            f"{bewertung.ausserhalb} Abfragen lagen außerhalb eines Kennfelds "
            f"und wurden am Rand abgeschnitten.", className="as-status-hinweis"))
    zeilen.append(html.Div(
        "Kennfeld-Werte: Winkel und Höhe linear zwischen Stützstellen der "
        "echten Rechnung. Der Widerstand steht in der Ergebnisdatei, ist "
        "aber kein Ziel — die Front über drei Ziele bleibt so überschaubar.",
        className="as-hinweis"))
    return html.Div(zeilen)


@app.callback(Output("paket-variante", "children"), Output("paket-wahl", "data"),
              Input("fig-paket", "clickData"), State("paket-datei", "value"),
              prevent_initial_call=True)
def _paket_zeigen(klick, datei):
    """Ein Frontpunkt zeigt seine Werte gegen den Ausgangsentwurf.

    Anders als beim Unterboden werden sie NICHT in die Felder gesetzt: Die
    Fluegel stehen meist in anderen Specs als dem im Editor. Wer die
    Variante will, speichert sie als Paket-Spec.
    """
    if not klick or not klick.get("points"):
        return no_update, no_update
    try:
        nr = klick["points"][0].get("customdata")
        if nr is None:
            return no_update, no_update
        lauf = aero_doe.Lauf.laden(_paket_datei(datei))
        werte, e = lauf.varianten[int(nr)], lauf.ergebnisse[int(nr)]
        namen = {q.pfad: q.name for q in lauf.raum}
        zeilen = [html.Tr([html.Th("Größe"), html.Th("Variante")])]
        zeilen += [html.Tr([html.Td(namen.get(pfad, pfad)),
                            html.Td(f"{wert_:.2f}")])
                   for pfad, wert_ in werte.items()]
        kopf = (f"Variante {nr}: {e.get('abtrieb') or 0:.0f} N, Balance "
                f"{e.get('balance') or 0:.1f} % vorn, Wanderung "
                f"{e.get('wanderung') or 0:.2f} %/°")
        kinder = [html.Div(kopf, className="as-untertitel-dunkel",
                           style={"marginTop": "8px"}),
                  html.Table(zeilen, className="as-tabelle")]
        if not e.get("gueltig"):
            kinder.append(html.Div(f"Ungültig: {e.get('grund', '')}",
                                   className="as-status-hinweis"))
        return html.Div(kinder), int(nr)
    except Exception as fehler:
        return _fehlerkarte(fehler), no_update


@app.callback(Output("paket-gespeichert", "children"),
              Input("btn-paket-speichern", "n_clicks"),
              State("paket-wahl", "data"), State("paket-datei", "value"),
              State("spec", "data"), State("bal-specs", "value"),
              prevent_initial_call=True)
def _paket_speichern(n, nr, datei, daten, weitere):
    if nr is None:
        return "Erst einen Punkt der Front anklicken."
    try:
        lauf = aero_doe.Lauf.laden(_paket_datei(datei))
        p = _paket(AeroSpec.model_validate(daten), weitere)
        if p.hash() != lauf.basis_hash:
            return ("Das Paket aus Editor und gewählten Specs ist nicht mehr "
                    "das, über das der Lauf ging (Basis-Hash weicht ab). "
                    "Erst neu optimieren.")
        variante = aero_doe.variante(p, lauf.varianten[int(nr)])
        variante.meta.name = f"{p.meta.name} — Paketvariante {nr}"
        ziel = ablage() / "specs" / "pakete" / f"paket_variante_{nr}.yaml"
        variante.speichern(ziel, historie=False)
        return (f"Gespeichert als {ziel.relative_to(ablage())} — alle Flügel, "
                f"Unterboden und Rake in einer Datei.")
    except Exception as fehler:
        return _fehlerkarte(fehler)


@app.callback(Output("report-download", "data"), Output("report-status", "children"),
              Input("btn-report", "n_clicks"),
              State("spec", "data"), State("bal-specs", "value"),
              State(wert("bal-tempo"), "value"), State(wert("bal-ziel"), "value"),
              State("report-aero", "value"), prevent_initial_call=True)
def _report(n, daten, weitere, tempo, ziel, aero):
    """Der M9-Report aus der Oberflaeche - dieselbe Funktion wie die
    Kommandozeile, nur mit den Einstellungen aus dem Reiter Balance."""
    from ..formate import report
    if not daten:
        return no_update, ""
    try:
        spec = AeroSpec.model_validate(daten)
        daten_ = report.sammeln(
            spec, [AeroSpec.laden(_finde(p)) for p in weitere or []],
            ["Editor", *(weitere or [])], float(tempo or 20.0),
            float(ziel) if ziel not in (None, "") else None, bool(aero))
        name = "".join(z if z.isalnum() else "_" for z in spec.meta.name)[:60]
        pfad = report.schreiben(daten_, ablage() / "export" / f"report_{name}.pdf")
        return dcc.send_file(str(pfad)), f"Geschrieben: {pfad}"
    except Exception as fehler:
        return no_update, _fehlerkarte(fehler)


@app.callback(Output("drs-ergebnis", "children"),
              Input("btn-drs", "n_clicks"), Input("btn-familie", "n_clicks"),
              State("spec", "data"), State(wert("kaskadentempo"), "value"),
              prevent_initial_call=True)
def _drs(n_vergleich, n_familie, daten, tempo):
    from ..aero import drs
    from ..formate import familientabelle
    if not daten:
        return ""
    try:
        spec = AeroSpec.model_validate(daten)
        element = spec.elemente[0]
        if not drs.hat_drs(element):
            return html.Div("Kein Flap mit DRS-Winkel — in der Tabelle die "
                            "Spalte „DRS offen“ füllen.",
                            className="as-status-hinweis")
        if _ausgeloest_von("btn-familie"):
            pfad = familientabelle.schreiben(
                spec, ablage() / spec.export.ordner / f"familientabelle_drs_"
                f"{familientabelle.praefix(element)}.txt")
            kopf, zeilen = familientabelle.tabelle(spec)
            return html.Div([
                html.Div(f"Geschrieben: {pfad}", className="as-status-ok"),
                html.Table([html.Tr([html.Th(k) for k in kopf])]
                           + [html.Tr([html.Td(z[0])]
                                      + [html.Td(f"{w:+.1f}") for w in z[1:]])
                              for z in zeilen], className="as-tabelle"),
                html.Div("Tabulatorgetrennt, zum Einfügen unter Familientabelle "
                         "> Bearbeiten in Excel. In Creo noch nicht geprüft; "
                         "die Parameter müssen dort per Relation den Flap drehen "
                         "(M5).", className="as-hinweis")])
        if element.spannweite is None:
            return html.Div("Ohne Sektionstabelle gibt es keine Spannweite.",
                            className="as-hinweis")
        if not aero_verfuegbar():
            return html.Div("Ohne NeuralFoil lässt sich kein Abtrieb rechnen.",
                            className="as-hinweis")
        v = drs.vergleich(element, _fluegelkraefte, float(tempo or 15.0))
        return _drskarte(v, float(tempo or 15.0))
    except Exception as fehler:
        return _fehlerkarte(fehler)


def _drskarte(v, tempo: float) -> html.Div:
    zeilen = [html.Tr([html.Th(""), html.Th("DRS zu"), html.Th("DRS offen"),
                       html.Th("Änderung")]),
              html.Tr([html.Td("Abtrieb [N]"), html.Td(f"{v.zu_abtrieb:.0f}"),
                       html.Td(f"{v.auf_abtrieb:.0f}"),
                       html.Td(f"−{100 * v.abtrieb_verlust:.0f} %")]),
              html.Tr([html.Td("Widerstand [N]"), html.Td(f"{v.zu_widerstand:.1f}"),
                       html.Td(f"{v.auf_widerstand:.1f}"),
                       html.Td(f"−{100 * v.widerstand_gewinn:.0f} %")])]
    return html.Div([
        html.Div(f"{v.name} bei {tempo:.0f} m/s", className="as-untertitel-dunkel"),
        html.Table(zeilen, className="as-tabelle"),
        html.Div("Der offene Flap wird wie jeder Flap über Spalt und Überlappung "
                 "angeordnet, als säße er neu justiert. Ein echtes DRS dreht um "
                 "ein Scharnier — dessen Kinematik gehört nach Creo.",
                 className="as-hinweis",
                 style={"marginTop": "6px"})])


def _doe_pfad(datei: str | None) -> Path:
    return ablage() / (datei or "export/doe_unterboden.yaml")


@app.callback(Output("fig-pareto", "figure"), Output("doe-status", "children"),
              Input("btn-doe", "n_clicks"), Input("btn-doe-laden", "n_clicks"),
              State("spec", "data"), State(wert("doe-n"), "value"),
              State(wert("ub-tempo"), "value"), State("doe-datei", "value"),
              prevent_initial_call=True)
def _doe(n_rechnen, n_laden, daten, n, tempo, datei):
    """Rechnet einen Lauf oder zeigt eine vorhandene Ergebnisdatei.

    Rechnen auf Knopfdruck und nur fuer ueberschaubare Laeufe - mit dem
    Kanalmodell sind das Sekunden. Sobald CFD in der Schleife haengt,
    dauert ein Lauf Stunden und gehoert auf die Kommandozeile.
    """
    leer = {"data": [], "layout": {"height": 400}}
    ziel = _doe_pfad(datei)
    try:
        if _ausgeloest_von("btn-doe"):
            spec = AeroSpec.model_validate(daten)
            if spec.unterboden is None:
                return leer, html.Div("Erst oben \u201eUnterboden rechnen\u201c "
                                      "anhaken — das DoE variiert ihn.",
                                      className="as-status-hinweis")
            lauf = aero_doe.laufen(spec, n=int(n or 200),
                                   geschwindigkeit=float(tempo or 20.0),
                                   regelsatz=regeln.lade())
            lauf.speichern(ziel)
        else:
            if not ziel.is_file():
                return leer, html.Div(f"Keine Ergebnisdatei unter {ziel}.",
                                      className="as-status-hinweis")
            lauf = aero_doe.Lauf.laden(ziel)

        status = [html.Div(f"{len(lauf.varianten)} Varianten, {lauf.gueltige} "
                           f"gültig, {len(lauf.front)} auf der Pareto-Front. "
                           f"Gespeichert in {ziel}.", className="as-status-ok")]
        if daten and lauf.basis_hash != AeroSpec.model_validate(daten).hash():
            status.append(html.Div(
                "Der Lauf gehört zu einem anderen Entwurf als dem aktuellen "
                "(Basis-Hash weicht ab). Übernommen werden nur die variierten "
                "Werte — alles andere kommt aus dem aktuellen Entwurf.",
                className="as-status-hinweis"))
        return darstellung.paretobild(lauf), html.Div(status)
    except Exception as fehler:
        return leer, _fehlerkarte(fehler)


# Welcher DoE-Pfad in welches Bedienfeld gehoert.
_DOE_FELDER = {
    "unterboden.einlass_hoehe": "ub-einlass-h",
    "unterboden.kehle_hoehe_vorne": "ub-kehle-v",
    "unterboden.kehle_hoehe_hinten": "ub-kehle-h",
    "unterboden.diffusor_winkel": "ub-diffusor-w",
    "unterboden.diffusor_laenge": "ub-diffusor-l",
    "lage.rake_grad": "rake",
}


@app.callback(*[Output(wert(f), "value", allow_duplicate=True)
                for f in _DOE_FELDER.values()],
              Output("doe-uebernommen", "children"),
              Input("fig-pareto", "clickData"), State("doe-datei", "value"),
              prevent_initial_call=True)
def _doe_uebernehmen(klick, datei):
    """Ein Punkt der Front wird zum Entwurf - ueber die Bedienfelder.

    Nicht direkt ins Spec: Das Spec entsteht aus den Feldern. Wer es hier
    am Feld vorbei setzte, haette zwei Wahrheiten, und die naechste
    Reglerbewegung wuerfe die Variante wieder weg.
    """
    leer = tuple(no_update for _ in _DOE_FELDER)
    if not klick or not klick.get("points"):
        return (*leer, no_update)
    try:
        nr = klick["points"][0].get("customdata")
        if nr is None:
            return (*leer, no_update)
        lauf = aero_doe.Lauf.laden(_doe_pfad(datei))
        werte = lauf.varianten[int(nr)]
        ergebnis = lauf.ergebnisse[int(nr)]
        aus = tuple(round(float(werte[p]), 2) if p in werte else no_update
                    for p in _DOE_FELDER)
        text = (f"Variante {nr} übernommen: {ergebnis.get('abtrieb', 0):.0f} N "
                f"Abtrieb, {ergebnis.get('widerstand', 0) or 0:.1f} N "
                f"Widerstand.")
        if not ergebnis.get("gueltig"):
            text += f" Achtung, ungültig: {ergebnis.get('grund', '')}"
        return (*aus, text)
    except Exception as fehler:
        return (*leer, _fehlerkarte(fehler))


@app.callback(Output("regelampel", "children"),
              Output("fig-seitenansicht", "figure"),
              Output("fig-draufsicht", "figure"),
              Input("spec", "data"), Input("regelstand", "value"),
              Input(wert("zustand-hoch"), "value"),
              Input(wert("zustand-tief"), "value"))
def _regelansicht(daten, stand, hoch, tief):
    """Ampel und die beiden Ansichten zum eingestellten Fahrzustand.

    Live und nicht auf Knopfdruck: Die Ampel muss beim Schieben eines
    Reglers sofort reagieren, sonst wird sie ignoriert. Das geht hier auch -
    die Regelpruefung ist ein paar Vergleiche auf einer Punktwolke und
    braucht Millisekunden, anders als die Traglinienrechnung.
    """
    leer = {"data": [], "layout": {"height": 380}}
    if not daten:
        return "", leer, leer
    try:
        spec = AeroSpec.model_validate(daten)
        element = spec.elemente[0]
        if element.spannweite is None:
            return (html.Div("Ohne Sektionstabelle gibt es keine Spannweite — "
                             "und ohne sie keine Regelprüfung.",
                             className="as-hinweis"), leer, leer)

        # Die Endplatte gehoert dazu: Sie ist der aeusserste und oft
        # kritischste Teil des Fluegels. Wer sie hier weglaesst, bekommt
        # eine gruene Ampel fuer einen Fluegel, den es so nicht gibt.
        # EINMAL bauen, nicht zweimal. Der Stapel kostet gut eine Viertel-
        # sekunde, und dieser Callback laeuft bei jedem Reglerzug - er ist
        # bewusst live, damit die Ampel sofort reagiert. Zweimal gebaut
        # halbierte genau die Eigenschaft, um derentwillen er live ist.
        teile = _elementstapel(element)
        stapel = [s for teil in teile for s in teil]
        if element.endplatte is not None:
            stapel = stapel + geo_endplatte.schnitte(teile, element.endplatte)

        bezug = regeln.Bezugsgeometrie.aus_datei()
        zustand = regeln.Fahrzustand(
            hoch=float(0.0 if hoch is None else hoch),
            tief=float(0.0 if tief is None else tief),
            quelle="im Reiter Fahrzeug & Regeln eingestellt")
        satz = regeln.lade(stand or regeln.AKTUELL)

        befunde = regeln.pruefe_fluegel(stapel, satz, bezug, zustand)
        return (_ampelkarte(befunde, satz, zustand, element),
                darstellung.seitenansicht(stapel, bezug, satz, zustand),
                darstellung.draufsicht(stapel, bezug, satz))
    except Exception as fehler:
        return _fehlerkarte(fehler), leer, leer


def _ampelkarte(befunde, satz, zustand, element) -> html.Div:
    """Die Ampel: erst das Urteil, dann die Verstoesse, dann der Rest.

    Reihenfolge nach Dringlichkeit und nicht nach Regelnummer - wer die
    Ampel aufmacht, will wissen, was NICHT geht, und nicht die vierzehn
    Punkte lesen, die in Ordnung sind.
    """
    schlecht = [b for b in befunde if not b.ok]
    harte = [b for b in schlecht if b.blockiert]
    warnungen = [b for b in schlecht if not b.blockiert]
    gut = [b for b in befunde if b.ok]

    if harte:
        kopf, klasse = f"{len(harte)} Verstoß" + ("e" if len(harte) > 1 else ""), "fehler"
    elif warnungen:
        kopf, klasse = f"{len(warnungen)} Hinweis" + ("e" if len(warnungen) > 1 else ""), "hinweis"
    else:
        kopf, klasse = "Regelkonform", "ok"

    kinder = [
        html.Div([
            html.Span("✗" if harte else ("!" if warnungen else "✓"),
                      className=f"as-zeichen {klasse}"),
            html.Span(kopf, className="as-pruefung"),
            html.Span(f"  Regelstand {satz.version}", className="as-regel"),
        ]),
        html.Div(f"Geprüft über den Fahrzustand: {zustand.hoch:.1f} mm "
                 f"ausgefedert, {zustand.tief:.1f} mm eingefedert. "
                 f"{len(gut)} von {len(befunde)} Prüfungen in Ordnung.",
                 className="as-hinweis", style={"marginBottom": "9px"}),
    ]

    if element.endplatte is None:
        kinder.append(html.Div(
            "Ohne Endplattengeometrie geprüft — sie ist oft der äußerste "
            "und kritischste Teil des Flügels. Im Reiter Flügel unter "
            "„Endplatte“ auf „Geometrie“ stellen.",
            className="as-befund-hinweis", style={"marginBottom": "9px"}))

    for b in harte + warnungen + gut:
        kinder.append(_regelzeile(b))

    return _karte([_ueberschrift("Regelampel")] + kinder)


def _creo_oeffnen(ziel: Path):
    """Startet Creo mit der Datei und macht das Ergebnis lesbar."""
    ergebnis = creo_starten.oeffne(ziel)
    klasse = "as-status-ok" if ergebnis.gestartet else "as-status-hinweis"
    teile = [html.Div(ergebnis.meldung, className=klasse)]
    if ergebnis.hinweis:
        teile.append(html.Div(ergebnis.hinweis, style={"marginTop": "4px"}))
    return html.Div(teile)


def _ausgeloest_von(kennung: str) -> bool:
    """Wurde der Callback von diesem Bedienelement ausgeloest?

    Faengt den Fall ab, dass die Funktion ausserhalb eines echten Callbacks
    aufgerufen wird - etwa in einem Test. Dash wirft dort beim Zugriff auf den
    Kontext, und ein Test soll nicht an Dash scheitern, sondern an der Sache.
    """
    try:
        return callback_context.triggered_id == kennung
    except Exception:
        return False


def _exportname(dateiname: str | None, element) -> str:
    """Welcher Name auf die Datei kommt.

    Zwei Namen mit verschiedenen Aufgaben: Der ENTWURFSNAME beschreibt, was
    das Ding ist, und steht im Kopf der IBL-Datei. Der DATEINAME bestimmt, wie
    sie heisst. Meistens sind beide gleich - deshalb faellt der Dateiname auf
    den Entwurfsnamen zurueck, wenn das Feld leer bleibt.

    Getrennt, weil beim Erproben mehrere Staende desselben Entwurfs
    nebeneinander liegen sollen: "Frontfluegel v3 Spalt 1.2" als Datei, im
    Kopf weiter "Frontfluegel Hauptelement".
    """
    eigen = (dateiname or "").strip()
    return eigen or element.anzeigename


def _exportinfo(plan, ziel: Path, geschrieben: Path | None) -> html.Div:
    # Die Endplatte ist ein Polygon aus geraden Kanten. Eine Toleranz gibt
    # es dort nicht zu treffen, und "berechnet fuer 0.0000 mm Toleranz"
    # waere schlicht falsch.
    ist_endplatte = plan.ausgabe == "endplatte"

    zeilen = [
        html.Div([html.Span("Punktzahl: ", style={"fontWeight": 600}),
                  html.Span(
                      f"{plan.punkte_gesamt} Punkte auf "
                      f"{len(plan.sektionen)} Umrissen — gerade Kanten, "
                      f"exakt getroffen"
                      if ist_endplatte else
                      f"{plan.punktzahl} je Seite, berechnet für "
                      f"{plan.toleranz_mm:.4f} mm Toleranz "
                      f"({plan.punkte_gesamt} Punkte gesamt"
                      + (f", {len(plan.sektionen[0])} je Schnitt)"
                         if plan.ist_fluegel else ")"))]),
        html.Div(f"Die geforderten {plan.toleranz_gefordert:.4f} mm waren nicht "
                 f"erreichbar — gerechnet wurde mit {plan.toleranz_mm:.4f} mm.",
                 className="as-status-hinweis", style={"marginTop": "5px"})
        if plan.gelockert else html.Div(),
        html.Div([html.Span("Kurvenform: ", style={"fontWeight": 600}),
                  html.Span(
                      f"Endplatte samt Footplate: {len(plan.sektionen)} "
                      "geschlossene Umrisse — in Creo ein eigenes Bauteil, "
                      "das über Copy Geometry am Skelett hängt"
                      if ist_endplatte else
                      f"Kaskade aus {len(plan.sektionen)} Elementen, je eine "
                      "geschlossene Kurve — in Creo jede einzeln projizieren "
                      "und extrudieren"
                      if plan.ausgabe == "kaskade" else
                      (f"3D-Kaskade aus {plan.elementanzahl} "
                       "getrennten Elementen — in Creo je Element ein eigener "
                       "Boundary Blend; die Schlitze nicht schließen"
                       if plan.ausgabe == "kaskadenfluegel" else
                       f"{len(plan.sektionen)} geschlossene Schnitte über die "
                       "Spannweite — in Creo als Verbund zu einem Volumen")
                      if plan.ist_fluegel else
                      "eine geschlossene Kurve — in Creo unmittelbar als "
                      "Skizze verwendbar und damit extrudierbar"
                      if plan.geschlossen else
                      f"{len(plan.sektionen)} getrennte Kurven für Ober- und "
                      "Unterseite — sie berühren sich nur, für Creo ist das "
                      "keine geschlossene Kontur")]),
        html.Div(f"{plan.ausgeduennt} Punkte entfernt, die enger beieinander "
                 f"lagen als Creos Modellgenauigkeit von 0,010 mm — Creo hätte "
                 f"sie für denselben Punkt gehalten.",
                 className="as-hinweis", style={"marginTop": "4px"})
        if plan.ausgeduennt else html.Div(),
        html.Div([html.Span("Koordinaten: ", style={"fontWeight": 600}),
                  html.Span("bereits in das System der Creo-Vorlage gedreht — "
                            "in Creo ist nichts vorzubereiten")]),
        html.Div([html.Span("Ziel: ", style={"fontWeight": 600}),
                  html.Span(str(ziel))], style={"color": "#777"}),
    ]
    if geschrieben:
        zeilen.append(html.Div(f"Geschrieben: {geschrieben}",
                               className="as-status-ok",
                               style={"marginTop": "9px"}))
    return html.Div(zeilen, style={"fontSize": "13px"})


@app.callback(
    Output(wert("wandstaerke"), "value"), Output(wert("kern"), "value"),
    Output(wert("klebespalt"), "value"),
    Input("verfahren", "value"), State("verfahrensspeicher", "data"))
def _verfahren_gewaehlt(verfahren, speicher):
    """Beim Wechsel des Verfahrens die passenden Werte einsetzen.

    Erst das, was zu diesem Verfahren zuletzt benutzt wurde; gibt es das noch
    nicht, die Startwerte aus dem Datenmodell. Ohne das war das Feld eine
    reine Beschriftung - es stand etwas anderes da, aber gerechnet wurde
    weiter mit denselben Zahlen.
    """
    gemerkt = (speicher or {}).get(verfahren)
    werte = gemerkt if gemerkt else vorgaben_fuer(verfahren)
    return werte["wandstaerke"], werte["kern"], werte["klebespalt"]


@app.callback(
    Output("verfahrensspeicher", "data"),
    Input(wert("wandstaerke"), "value"), Input(wert("kern"), "value"),
    Input(wert("klebespalt"), "value"),
    State("verfahren", "value"), State("verfahrensspeicher", "data"))
def _verfahren_merken(wandstaerke, kern, klebespalt, verfahren, speicher):
    """Haelt fest, was zu diesem Verfahren zuletzt eingestellt war."""
    if verfahren is None:
        return no_update
    speicher = dict(speicher or {})
    speicher[verfahren] = {"wandstaerke": wandstaerke, "kern": kern,
                           "klebespalt": klebespalt}
    return speicher


def starten(port: int = 8051, browser: bool = True) -> None:
    """Startet die Oberflaeche und uebersetzt auch Startfehler.

    Der haeufigste ist der belegte Port: Ein zweites Aero Studio laeuft
    schon, oft unbemerkt in einem anderen Fenster. Python meldet das als
    "OSError: [Errno 98] Address already in use" - und der Anwender schliesst
    das Fenster und versucht es noch einmal, mit demselben Ergebnis.
    """
    status = _lizenz.pruefe()
    print()
    print(f"  {status.kurztext()}")
    if not status.gueltig:
        print(f"  {_lizenz.anleitung_text()}")
    print()
    if browser:
        Timer(1.2, lambda: webbrowser.open(f"http://127.0.0.1:{port}")).start()
    try:
        app.run(debug=False, port=port)
    except OSError as fehler:
        # 98 ist Linux, 48 macOS, 10048 Windows (WSAEADDRINUSE). Windows
        # ist die Zielplattform, und dort ist die Meldung ausserdem
        # uebersetzt - auf "in use" zu pruefen greift genau da nicht, wo es
        # gebraucht wird. Deshalb zuerst die Nummer, und den Text nur noch
        # als Zugabe.
        belegt = (getattr(fehler, "errno", None) in (48, 98, 10048)
                  or getattr(fehler, "winerror", None) == 10048
                  or "in use" in str(fehler).lower()
                  or "wird bereits verwendet" in str(fehler).lower())
        if belegt:
            print()
            print(f"  Der Port {port} ist belegt.")
            print()
            print("  Meist laeuft Aero Studio schon - sieh nach, ob ein")
            print(f"  Browserfenster auf http://127.0.0.1:{port} offen ist,")
            print("  oder ein zweites schwarzes Fenster im Hintergrund.")
            print()
            print(f"  Sonst mit einem anderen Port starten, etwa {port + 1}.")
            print()
            raise SystemExit(1) from None
        raise


if __name__ == "__main__":
    starten()
