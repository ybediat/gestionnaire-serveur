"""Tests de la brique 24 (historique & événements) — module pur, sans Qt.

Couvre : round-trip JSON et tolérance (absent, corrompu, champ manquant),
normalisation et troncature, déduplication de la réconciliation, filtres,
synthèse, dates lisibles, cloisonnement par profil, et la frontière
« le module n'échappe pas le HTML ».
"""
import json
from datetime import datetime, timedelta

import pytest

from core.evenements import (
    MAX_EVENEMENTS,
    MAX_TITRE,
    Evenement,
    ajouter,
    ajouter_si_absent,
    charger,
    creer,
    date_lisible,
    enregistrer,
    evenements_json_path,
    exporter_csv,
    exporter_texte,
    filtrer,
    resume,
    sources_presentes,
    trier,
)
from core.fichiers_proteges import lire_json

MAINTENANT = datetime(2026, 7, 25, 15, 0, 0)


def _evt(minutes_avant=0, source="backups", titre="Sauvegarde nextcloud réussie",
         niveau="reussite", detail=""):
    horodatage = (MAINTENANT - timedelta(minutes=minutes_avant)).strftime(
        "%Y-%m-%dT%H:%M:%S"
    )
    return Evenement(horodatage, source, titre, niveau, detail)


class _FakeConfig:
    """Config minimale sans profils : repli à côté de config.json."""

    def __init__(self, path):
        self.path = path


class _FakeConfigProfil:
    """Config avec profils : l'historique vit dans `profils/<id>/`."""

    def __init__(self, dossier):
        self.path = str(dossier / "config.json")
        self._dossier = dossier

    def chemin_donnees_profil(self):
        return str(self._dossier)


# ============================================================================
#                                  CHEMIN
# ============================================================================
def test_chemin_a_cote_du_config(tmp_path):
    cfg = _FakeConfig(str(tmp_path / "config.json"))
    assert evenements_json_path(cfg) == str(tmp_path / "evenements.json")


def test_cloisonnement_par_profil(tmp_path):
    """Deux profils = deux fichiers, aucun mélange d'événements."""
    dossier_a = tmp_path / "profils" / "aaa"
    dossier_b = tmp_path / "profils" / "bbb"
    dossier_a.mkdir(parents=True)
    dossier_b.mkdir(parents=True)
    cfg_a, cfg_b = _FakeConfigProfil(dossier_a), _FakeConfigProfil(dossier_b)

    chemin_a = evenements_json_path(cfg_a)
    chemin_b = evenements_json_path(cfg_b)
    assert chemin_a != chemin_b

    enregistrer(chemin_a, [_evt(titre="Serveur A")])
    enregistrer(chemin_b, [_evt(titre="Serveur B", niveau="probleme")])
    assert [e.titre for e in charger(chemin_a)] == ["Serveur A"]
    assert [e.titre for e in charger(chemin_b)] == ["Serveur B"]


# ============================================================================
#                          CHARGEMENT / ENREGISTREMENT
# ============================================================================
def test_round_trip(tmp_path):
    chemin = str(tmp_path / "evenements.json")
    evts = [_evt(0), _evt(30, source="updates", titre="Stack npm mise à jour",
                          detail="2 images")]
    enregistrer(chemin, evts)
    relus = charger(chemin)
    assert relus == evts


def test_fichier_absent_liste_vide(tmp_path):
    assert charger(str(tmp_path / "rien.json")) == []


def test_json_corrompu_liste_vide_sans_lever(tmp_path):
    chemin = tmp_path / "evenements.json"
    chemin.write_text("{ ceci n'est pas du JSON", encoding="utf-8")
    assert charger(str(chemin)) == []


def test_json_valide_mais_pas_une_liste(tmp_path):
    chemin = tmp_path / "evenements.json"
    chemin.write_text(json.dumps({"quoi": "un objet"}), encoding="utf-8")
    assert charger(str(chemin)) == []


def test_champs_manquants_tolerees(tmp_path):
    chemin = tmp_path / "evenements.json"
    chemin.write_text(
        json.dumps([{"titre": "Fait sans rien d'autre"}, "pas un dict", {}]),
        encoding="utf-8",
    )
    relus = charger(str(chemin))
    assert len(relus) == 2                      # la chaîne est ignorée
    assert relus[0].titre == "Fait sans rien d'autre"
    assert relus[0].niveau == "info"            # niveau absent → info
    assert relus[0].horodatage                  # jamais vide


def test_aucun_secret_ni_commande_dans_le_fichier(tmp_path):
    """Le fichier ne contient QUE ce que l'appelant a écrit (règle de sûreté).

    Le module ne filtre rien : le test documente qu'il n'ajoute rien non plus —
    ni commande, ni sortie serveur, ni champ caché.
    """
    chemin = str(tmp_path / "evenements.json")
    enregistrer(chemin, [_evt(titre="Sauvegarde postgres réussie", detail="1,2 Go")])
    brut = lire_json(chemin)
    assert list(brut[0]) == ["horodatage", "source", "titre", "niveau", "detail"]


# ============================================================================
#                                  AJOUT
# ============================================================================
def test_ajout_en_tete():
    evts = ajouter([], _evt(60, titre="Ancien"))
    evts = ajouter(evts, _evt(0, titre="Récent"))
    assert [e.titre for e in evts] == ["Récent", "Ancien"]


def test_troncature_garde_les_plus_recents():
    evts: list[Evenement] = []
    for i in range(250):
        evts = ajouter(evts, _evt(250 - i, titre=f"Fait {i}"))
    assert len(evts) == MAX_EVENEMENTS
    assert evts[0].titre == "Fait 249"                       # le plus récent en tête
    assert evts[-1].titre == f"Fait {250 - MAX_EVENEMENTS}"  # les vieux sont tombés


def test_niveau_inconnu_ramene_a_info():
    evts = ajouter([], _evt(niveau="catastrophe"))
    assert evts[0].niveau == "info"


def test_titre_et_detail_tronques():
    evts = ajouter([], _evt(titre="a" * 300, detail="b" * 900))
    assert len(evts[0].titre) == MAX_TITRE
    assert len(evts[0].detail) == 500


def test_ajouter_si_absent_dedoublonne():
    """Relancer l'appli dix fois ne doit pas créer dix lignes (réconciliation)."""
    evt = _evt(0, source="planificateur", titre="Sauvegarde automatique réussie")
    evts: list[Evenement] = []
    for _ in range(10):
        evts = ajouter_si_absent(evts, evt)
    assert len(evts) == 1


def test_ajouter_si_absent_distingue_source_et_horodatage():
    base = _evt(0, source="planificateur")
    evts = ajouter_si_absent([], base)
    evts = ajouter_si_absent(evts, Evenement(base.horodatage, "backups",
                                             base.titre, base.niveau))
    evts = ajouter_si_absent(evts, _evt(5, source="planificateur"))
    assert len(evts) == 3


def test_ajouter_ne_modifie_pas_la_liste_recue():
    origine = [_evt(10)]
    ajouter(origine, _evt(0))
    assert len(origine) == 1


# ============================================================================
#                              FILTRES / SYNTHÈSE
# ============================================================================
def _jeu():
    return [
        _evt(5, source="backups", niveau="reussite", titre="Sauvegarde OK"),
        _evt(60, source="updates", niveau="probleme", titre="MAJ échouée"),
        _evt(60 * 24 * 3, source="updates", niveau="info", titre="3 MAJ dispo"),
        _evt(60 * 24 * 20, source="sante", niveau="probleme", titre="Disque plein"),
    ]


def test_filtrer_par_niveau():
    retenus = filtrer(_jeu(), niveaux=["probleme"])
    assert [e.titre for e in retenus] == ["MAJ échouée", "Disque plein"]


def test_filtrer_par_source():
    assert len(filtrer(_jeu(), sources=["updates"])) == 2


def test_filtrer_par_periode():
    depuis = MAINTENANT - timedelta(days=7)
    assert len(filtrer(_jeu(), depuis=depuis)) == 3
    jusqu_a = MAINTENANT - timedelta(days=1)
    assert len(filtrer(_jeu(), depuis=depuis, jusqu_a=jusqu_a)) == 1


def test_filtrer_criteres_combines():
    retenus = filtrer(_jeu(), niveaux=["probleme"], sources=["updates"],
                      depuis=MAINTENANT - timedelta(days=7))
    assert [e.titre for e in retenus] == ["MAJ échouée"]


def test_filtrer_horodatage_illisible_reste_visible():
    casse = Evenement("pas une date", "backups", "Fait daté n'importe comment", "info")
    retenus = filtrer([casse], depuis=MAINTENANT - timedelta(days=1))
    assert retenus == [casse]


def test_resume_sur_la_periode():
    assert resume(_jeu(), MAINTENANT - timedelta(days=7)) == (1, 1, 1)
    assert resume(_jeu()) == (1, 1, 2)


def test_sources_presentes():
    assert sources_presentes(_jeu()) == ["backups", "sante", "updates"]


# ============================================================================
#                               DATE LISIBLE
# ============================================================================
@pytest.mark.parametrize(
    "ecart, attendu",
    [
        (timedelta(seconds=10), "à l'instant"),
        (timedelta(minutes=5), "il y a 5 min"),
        (timedelta(hours=3), "il y a 3 h"),
    ],
)
def test_date_lisible_relative(ecart, attendu):
    moment = (MAINTENANT - ecart).strftime("%Y-%m-%dT%H:%M:%S")
    assert date_lisible(moment, MAINTENANT) == attendu


def test_date_lisible_hier():
    assert date_lisible("2026-07-24T14:30:00", MAINTENANT) == "hier 14:30"


def test_date_lisible_dans_la_semaine():
    # 21/07/2026 est un mardi.
    assert date_lisible("2026-07-21T14:30:00", MAINTENANT) == "mardi 14:30"


def test_date_lisible_au_dela_de_sept_jours():
    """Format imposé par CLAUDE.md : JJ/MM/AAAA HH:MM."""
    assert date_lisible("2026-06-30T09:05:00", MAINTENANT) == "30/06/2026 09:05"


def test_date_lisible_horodatage_illisible():
    assert date_lisible("n'importe quoi", MAINTENANT) == "n'importe quoi"


# ============================================================================
#                         FRONTIÈRE D'ÉCHAPPEMENT
# ============================================================================
def test_le_module_n_echappe_pas_le_html(tmp_path):
    """L'échappement est la responsabilité de l'AFFICHAGE, pas du registre.

    Ce test documente la frontière : `<b>` traverse le module tel quel, et c'est
    `ui/main_window.py` qui appelle `html.escape` au moment de l'afficher.
    """
    chemin = str(tmp_path / "evenements.json")
    evt = creer("dashboard", "Conteneur <b>web</b> redémarré", "reussite")
    assert evt.titre == "Conteneur <b>web</b> redémarré"
    enregistrer(chemin, [evt])
    assert charger(chemin)[0].titre == "Conteneur <b>web</b> redémarré"


# ============================================================================
#                                  EXPORT
# ============================================================================
def test_export_texte_lisible():
    texte = exporter_texte([_evt(0, detail="2,3 Go en 4 min")])
    assert "25/07/2026 15:00" in texte
    assert "[réussite]" in texte
    assert "(2,3 Go en 4 min)" in texte


def test_export_csv_entete_et_lignes():
    lignes = exporter_csv(_jeu()).strip().splitlines()
    assert lignes[0] == "date;niveau;source;titre;detail"
    assert len(lignes) == 5


def test_trier_remet_un_evenement_reconcilie_a_sa_place():
    """Un résultat de cron relu à la connexion est plus vieux que ce qui précède."""
    evts = ajouter([], _evt(5, titre="Récent"))
    evts = ajouter_si_absent(evts, _evt(60 * 24, source="planificateur",
                                        titre="Cron d'hier"))
    assert evts[0].titre == "Cron d'hier"          # ajouter reste bête
    assert [e.titre for e in trier(evts)] == ["Récent", "Cron d'hier"]


def test_charger_renvoie_trie(tmp_path):
    chemin = str(tmp_path / "evenements.json")
    enregistrer(chemin, [_evt(60 * 24, titre="Vieux"), _evt(1, titre="Neuf")])
    assert [e.titre for e in charger(chemin)] == ["Neuf", "Vieux"]
