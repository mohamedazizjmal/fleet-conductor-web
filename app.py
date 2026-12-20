"""Point d'entrée Vercel : Vercel charge la variable Flask « app » de ce fichier."""
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(ROOT)                       # les chemins du projet (data/, results/) sont relatifs à la racine
sys.path.insert(0, ROOT)
os.environ.setdefault("VERCEL", "1")

from dashboard.store import Store    # noqa: E402
from dashboard.app import build_app  # noqa: E402

store = Store(os.path.join(ROOT, "results"))
dash_app = build_app(store)
app = dash_app.server
