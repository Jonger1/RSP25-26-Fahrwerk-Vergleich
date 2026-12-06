"""
Einstieg fuer das Hosting (gunicorn, Vercel, Render, Hugging Face Spaces ...).

    gunicorn wsgi:server

Schaltet den Web-Modus ein (siehe aerostudio/ui/app.py, WEB): geschrieben
wird in eine eigene Ablage, Creo-Knoepfe sind ausgeblendet. Lokal startet man
weiter mit "Aero Studio.bat" bzw. python -m aerostudio.ui.app.

Lizenz: Ohne gueltige Lizenz zeigt auch die Web-Version nur die Sperrseite.
Beim Hosting den INHALT der lizenz.json als geheime Umgebungsvariable
AEROSTUDIO_LIZENZ hinterlegen (siehe aerostudio/lizenz.py).
"""

import os

os.environ.setdefault("AEROSTUDIO_WEB", "1")

from aerostudio.ui.app import app as dash_app  # noqa: E402

server = dash_app.server
# Manche Plattformen (Vercel) suchen nach "app", andere nach "application".
app = application = server
