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


@app.after_request
def cache_cdn(resp):
    """Les fichiers JavaScript/CSS de Dash (adresses avec empreinte de version) sont gardés par le CDN de Vercel :
    après le premier visiteur, ils ne réveillent plus la fonction Python et arrivent beaucoup plus vite."""
    from flask import request
    if resp.status_code == 200 and request.method == "GET":
        if request.path.startswith("/_dash-component-suites/"):
            resp.headers["Vercel-CDN-Cache-Control"] = "public, max-age=31536000, immutable"
        elif request.path.startswith("/assets/"):
            resp.headers["Vercel-CDN-Cache-Control"] = "public, max-age=3600"
    return resp


if __name__ == "__main__":      # en local : python app.py, puis http://127.0.0.1:8050
    dash_app.run(host="127.0.0.1", port=8050, debug=False)
