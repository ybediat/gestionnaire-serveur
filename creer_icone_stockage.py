# Crée assets/icons/stockage.svg (le dossier partagé abîme les fichiers SVG transférés).
# À lancer une fois depuis la racine du projet : .venv\Scripts\python creer_icone_stockage.py
from pathlib import Path

CONTENU = (
    '<' 'svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
    'stroke="#000000" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
    '<rect x="3" y="4" width="18" height="7" rx="2"/>'
    '<rect x="3" y="13" width="18" height="7" rx="2"/>'
    '<path d="M7 7.5h.01M7 16.5h.01M11 7.5h6M11 16.5h6"/>'
    '</' 'svg>\n'
)

cible = Path(__file__).resolve().parent / "assets" / "icons" / "stockage.svg"
cible.write_text(CONTENU, encoding="utf-8")
print(f"Icône écrite : {cible}")
