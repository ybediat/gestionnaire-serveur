"""Relecture avant la bêta, lot 5 (interface et textes) — garde-fous sans Qt."""
import ast
import io
import re
import subprocess
import tokenize
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent

# Pronoms du tutoiement, en mot entier. Les jetons techniques (`<ton-…>`,
# chemins, options) sont écartés par les caractères qui les entourent.
_TUTOIEMENT = re.compile(
    r"(?i)(?<![\w\-`$/.<{])(?:tu|ton|ta|tes|toi|te)(?![\w\-`>}])"
    r"|(?<![\w])t['’](?=[aeiouéèêhy])"
    r"|(?i:\btoi-même\b|-toi\b)"
)
# Impératifs du tutoiement sans pronom, les plus fréquents dans l'appli.
_IMPERATIFS = re.compile(
    r"(?<![\w-])(?:Choisis|Saisis|Clique|Double-clique|Coche|Colle|Tape|Réessaie|"
    r"Rebranche|Reconnecte-toi|reconnecte-toi)(?![\w-])"
)


def _fichiers_python():
    sortie = subprocess.run(
        ["git", "ls-files", "*.py"], cwd=RACINE, capture_output=True, text=True,
    ).stdout.split()
    if not sortie:  # copie sans git : on parcourt le dossier
        sortie = [str(p.relative_to(RACINE)) for p in RACINE.rglob("*.py")
                  if ".venv" not in p.parts]
    return [f for f in sortie if not f.startswith("tests")]


def _chaines_visibles(fichier):
    """Littéraux de chaîne d'un fichier, docstrings exclues."""
    source = (RACINE / fichier).read_text(encoding="utf-8")
    docs = set()
    for noeud in ast.walk(ast.parse(source)):
        if isinstance(noeud, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
                              ast.ClassDef)) and noeud.body:
            premier = noeud.body[0]
            if (isinstance(premier, ast.Expr) and isinstance(premier.value, ast.Constant)
                    and isinstance(premier.value.value, str)):
                docs.add(premier.lineno)
    for jeton in tokenize.generate_tokens(io.StringIO(source).readline):
        if jeton.type == tokenize.STRING and jeton.start[0] not in docs:
            yield jeton.start[0], jeton.string


def test_l_appli_vouvoie_partout():
    """M1 : un seul ton, le « vous », sur tous les écrans."""
    fautes = []
    for fichier in _fichiers_python():
        for ligne, texte in _chaines_visibles(fichier):
            if _TUTOIEMENT.search(texte) or _IMPERATIFS.search(texte):
                fautes.append(f"{fichier}:{ligne}: {texte[:90]}")
    assert not fautes, "tutoiement visible :\n" + "\n".join(fautes)


def test_sauvegardes_ne_donne_plus_de_commandes_de_restauration():
    """G1 : on ne restaure que depuis la page Restauration."""
    racine = Path(__file__).resolve().parent.parent
    for fichier in ("modules/backups.py", "modules/mes_applications.py"):
        for _ligne, texte in _chaines_visibles(racine / fichier):
            for commande in ("pg_restore --clean", "mongorestore", "tar xzf"):
                assert commande not in texte, (fichier, commande)
    assert "Ouvre la page Restauration" in (
        racine / "modules/backups.py").read_text(encoding="utf-8")


def test_plus_de_renvoi_vers_des_boutons_disparus():
    """M2 : libellés renommés ou retirés, plus cités nulle part."""
    disparus = (
        "Ouvrir dans le navigateur (Tunnel SSH)",
        "Exporter en clair",
        "onglet « Serveur Réplica »",
        "(« Recharger »",
        "(page Sources",
        "Arrêter la redirection SSH",
    )
    for fichier in _fichiers_python():
        for _ligne, texte in _chaines_visibles(fichier):
            for libelle in disparus:
                assert libelle not in texte, (fichier, libelle)


def test_tailles_docker_au_format_de_l_appli():
    """M5 : « 3.421GB » de docker system df → « 3,2 Go », base 1024 et virgule."""
    from modules.sante import taille_docker_fr
    assert taille_docker_fr("3.421GB") == "3,2 Go"
    assert taille_docker_fr("890.4MB (41%)") == "849,2 Mo (41 %)"
    assert taille_docker_fr("0B (0%)") == "0 o (0 %)"
    assert taille_docker_fr("\u00a01.567GB\u00a0(100%)") == "1,5 Go (100 %)"
    # Illisible : rendu tel quel plutôt que perdu.
    assert taille_docker_fr("N/A") == "N/A"
    assert taille_docker_fr("") == "—"


def test_la_demo_montre_le_meme_disque_systeme_partout():
    """M4 : Tableau de bord, Stockage et Destination parlent du même disque."""
    from core import montages
    from modules.disque import parse_lsblk
    from modules.sante import parse_df

    fixtures = RACINE / "fixtures"
    lire = lambda nom: (fixtures / nom).read_text(encoding="utf-8")  # noqa: E731
    tableau = next(l for l in parse_df(lire("df_plein.txt")) if l.target == "/")
    stockage = montages.parse_df(lire("df_montages.txt"))["/"]
    systeme_stockage = next(d for d in parse_lsblk(lire("lsblk_montages.txt"))
                            if d.name == "sda")
    systeme_destination = next(d for d in parse_lsblk(lire("lsblk_disques.txt"))
                               if d.name == "sda")
    # Même taille de disque dans Stockage et Destination.
    assert systeme_stockage.size == systeme_destination.size
    # Même remplissage de « / » dans le Tableau de bord et dans Stockage.
    pct_stockage = round(100 * stockage.utilise / (stockage.utilise + stockage.libre))
    assert abs(pct_stockage - tableau.pct) <= 1
    assert tableau.size == "45G"


def test_installation_propose_le_serveur_de_l_application():
    """M8 : rien d'enregistré → on propose le serveur des Réglages, sans secret."""
    from modules.installation import connexion_preremplie

    reglages = {"install_host": "", "host": "\u00a0Serveur.local ", "port": 2222,
                "user": "admin", "key_path": "C:/cles/id_ed25519"}
    assert connexion_preremplie(reglages.get) == {
        "host": "Serveur.local", "port": "2222", "user": "admin",
        "key": "C:/cles/id_ed25519",
    }
    # Une connexion dédiée déjà enregistrée n'est jamais remplacée.
    assert connexion_preremplie({**reglages, "install_host": "10.0.0.9"}.get) is None
    # Pas d'hôte dans les Réglages : rien à proposer.
    assert connexion_preremplie({**reglages, "host": " "}.get) is None
    # Port illisible : 22 par défaut.
    assert connexion_preremplie({**reglages, "port": "abc"}.get)["port"] == "22"
