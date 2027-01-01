"""Onglet « Ce que l'appli va faire » : chaque commande de parcours s'y lit (31/12/2026).

Garde-fous sur l'usage des outils d'affichage de `Commande` (`parcours/GUIDE.md`) :

* une légende pour chaque commande ;
* un script `sh -c` a sa version commentée (`lisible`) ou s'affiche comme le
  fichier qu'il écrit (`fichier`) : sinon la page ne montre qu'un bloc entre
  apostrophes, que le décorticage ne sait pas ouvrir ;
* un fichier de réglages écrit en clair a au moins une ligne expliquée au
  survol (règles partagées ou `annotations`). Les programmes et pages web
  (`.py`, `.html`) portent leurs propres commentaires : exclus.
"""
from __future__ import annotations

from core.decorticage import decortiquer, expliquer_lignes
from core.parcours import Parcours, charger_tous_les_parcours


def _commandes():
    for x in charger_tous_les_parcours():
        for p in (x if isinstance(x, tuple) else (x,)):
            if not isinstance(p, Parcours):
                continue
            for e in p.etapes:
                for i, c in enumerate(e.commandes, 1):
                    yield f"{p.parcours_id}/{e.etape_id}/{i}", c


def test_chaque_commande_a_une_legende():
    sans = [ou for ou, c in _commandes() if not c.legende.strip()]
    assert not sans, sans


def test_chaque_script_sh_c_a_une_version_lisible():
    sans = [
        ou for ou, c in _commandes()
        if "sh -c" in c.shell and not c.lisible and not c.fichier
    ]
    assert not sans, sans


def test_chaque_fichier_de_reglages_a_une_ligne_expliquee():
    sans = []
    for ou, c in _commandes():
        if not c.fichier or c.fichier.endswith((".py", ".html")):
            continue
        lignes = expliquer_lignes(c.contenu_fichier, c.annotations)
        utiles = [l for l, _ in lignes if l.strip() and not l.lstrip().startswith(("#", ";"))]
        if utiles and not any(t for l, t in lignes if l.strip()):
            sans.append(ou)
    assert not sans, sans


def test_le_programme_lance_dans_un_conteneur_est_explique():
    """`docker exec <conteneur> psql -U …` : `-U` est une option de psql, plus de docker."""
    mots = dict(
        (m, t) for m, t in decortiquer(
            "sudo docker exec -i postgres-metier psql -U postgres -v ON_ERROR_STOP=1"
        ) if t
    )
    assert "conteneur" in mots["postgres-metier"]
    assert "PostgreSQL" in mots["psql"]
    assert "rôle" in mots["-U"]
    assert "première erreur" in mots["ON_ERROR_STOP=1"]


def test_une_option_de_docker_exec_a_valeur_n_est_pas_le_conteneur():
    mots = dict(
        (m, t) for m, t in decortiquer(
            "docker exec --env-file /x/admin.env ntfy ntfy user add"
        ) if t
    )
    assert "variables" in mots["--env-file"]
    assert "conteneur" in mots["ntfy"]
