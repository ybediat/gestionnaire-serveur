"""Règle « à jour ou en retard » du bandeau et de l'Audit (21/12/2026)."""
import json

import pytest

import regles_audit as ra
from core import coffre_etat as ce
from core import diagnostic
from core import fraicheur_sauvegarde as fr
from core.backup_sources import (
    ArchiveSpec, BaseSpec, SourceSauvegarde,
)

MAINTENANT = 1_800_000_000.0
JOUR = 86400


def _source(auto=True, **k):
    defaut = dict(id="opencloud", libelle="OpenCloud", auto=auto, archive=ArchiveSpec(
        conteneur="opencloud", chemins="etc/opencloud var/lib/opencloud", base="/"))
    return SourceSauvegarde(**{**defaut, **k})


def _sortie(rapport, chemins=("/etc/opencloud", "/var/lib/opencloud"), actif=True, bases=()):
    element = {"id": "opencloud", "libelle": "OpenCloud", "conteneur": "opencloud",
               "chemins": list(chemins), "mode": "arret", "bases": list(bases), "actif": actif}
    lignes = [json.dumps({"element": e, "partie": p, "code": c, "fin": int(MAINTENANT - age), "resume": None})
              for e, p, c, age in rapport]
    return (f"{ce._SECTION} elements.json\n" + json.dumps({"format": 1, "elements": [element]})
            + f"\n{ce._SECTION} dernier-envoi.jsonl\n" + "\n".join(lignes) + "\n")


def _etat(rapport, **k):
    return ce.lire_etat(_sortie(rapport, **k))


REUSSI = [("opencloud", "dossiers", 0, 8 * 3600)]


@pytest.mark.parametrize("jours, attendu", [
    ("1,4", 4), ("0", 7), ("0,1,2,3,4,5,6", 1), ("", 1), ([1, 3, 5], 3), ("6,0", 6),
])
def test_intervalle_max(jours, attendu):
    assert fr.intervalle_max_jours(jours) == attendu


def test_seuil_suit_la_planification_sauf_en_manuel():
    assert fr.seuil_jours(_source(), 3, "0") == 8
    assert fr.seuil_jours(_source(auto=False), 3, "0") == 3
    assert fr.seuil_jours(_source(), 3, None) == 3      # planification désactivée
    assert fr.seuil_jours(None, 3, "0") == 3            # dossier sans source


def test_hebdomadaire_reste_verte_puis_passe_en_retard():
    for age, niveau in ((7.2, "ok"), (8.1, "warning")):
        assert fr.juger(_source(), "opencloud", MAINTENANT - age * JOUR, MAINTENANT, 8).niveau == niveau


@pytest.mark.parametrize("mtime", [None, MAINTENANT - 40 * JOUR])
def test_coffre_recent_suffit(mtime):
    f = fr.juger(_source(), "opencloud", mtime, MAINTENANT, 8, _etat(REUSSI))
    assert (f.niveau, f.detail) == ("ok", "coffre hors-site, il y a 8 h")


@pytest.mark.parametrize("etat, motif", [
    (_etat([("opencloud", "dossiers", 1, 60)]), "échec"),
    (_etat([("opencloud", "dossiers", 3, 60)]), "incomplet"),
    (_etat([("tunnel", "ouverture", 1, 60)]), "échec"),
    (_etat([("opencloud", "preparation", 1, 60)]), "échec"),
    (_etat([]), "pas encore"),
    (_etat([("opencloud", "dossiers", 0, 3 * JOUR)]), "il y a 3 j"),
    (_etat(REUSSI, chemins=["/var/lib/opencloud"]), "une partie"),
])
def test_envoi_rate_ancien_ou_partiel_reste_signale(etat, motif):
    f = fr.juger(_source(), "opencloud", None, MAINTENANT, 8, etat)
    assert f.niveau == "warning" and motif in f.detail


def test_coffre_inconnu_ou_element_desactive():
    for etat in (None, ce.lire_etat(""), _etat(REUSSI, actif=False)):
        assert fr.juger(_source(), "opencloud", None, MAINTENANT, 8, etat).niveau == "danger"


def test_base_manquante_au_coffre_non_couverte():
    pg = {"type": "postgres", "conteneur": "pg", "utilisateur": "", "mdp_env": ""}
    avec_base = _source(base=BaseSpec(conteneur="pg"))
    assert fr.envoi_coffre(avec_base, "opencloud", _etat(REUSSI)).mtime is None
    complet = REUSSI + [("opencloud", "base-postgres-pg", 0, 7 * 3600)]
    envoi = fr.envoi_coffre(avec_base, "opencloud", _etat(complet, bases=[pg]))
    assert envoi.mtime == MAINTENANT - 8 * 3600        # la partie la plus ancienne
    # Une partie attendue absente du rapport : envoi coupé en route.
    assert fr.envoi_coffre(avec_base, "opencloud", _etat(REUSSI, bases=[pg])).mtime is None


def test_dossier_sans_source_declaree_reconnu_par_son_nom():
    assert fr.juger(None, "opencloud", None, MAINTENANT, 7, _etat(REUSSI)).niveau == "ok"


def test_resume_ne_cite_que_les_retards():
    ok, vieux = fr.Fraicheur("ok", "il y a 2 j"), fr.Fraicheur("warning", "il y a 12 j")
    assert fr.resumer([("a", ok), ("b", vieux)]) == ("Sauvegardes en retard — b : il y a 12 j", "warning")
    texte, niveau = fr.resumer([("a", ok)])
    assert niveau == "ok" and "a : il y a 2 j" in texte
    assert fr.resumer([])[1] == "ok"


def test_audit_compte_le_coffre_et_la_planification():
    from datetime import datetime

    class _Config:
        def get(self, cle, defaut=None):
            return {"backup_dir": "/srv/backups", "backup_warn_days": 3,
                    "auto_backup_enabled": True, "auto_backup_days": "0"}.get(cle, defaut)

    listing = f"{MAINTENANT - 7 * JOUR}|10|/srv/backups/app/app_20261214-043000.gsbackup\n"
    contexte = ra.contexte(_Config(), maintenant=datetime.fromtimestamp(MAINTENANT),
                           sources=[_source(), SourceSauvegarde(id="app", libelle="App", auto=True)])
    regle = ra.regle("sauvegardes_recentes")
    find = ra.Sortie(commande="find", stdout=listing, code=0)
    coffre = ra.Sortie(commande="coffre", stdout=_sortie(REUSSI), code=0)
    assert regle.evaluer([find, coffre], contexte).verdict == diagnostic.CONFORME
    assert regle.evaluer([find], contexte).verdict == diagnostic.PROBLEME


# ------------------------------------------- relecture du 21/12/2026
def _source_du_coffre(**k):
    return _source(**{**dict(id="coffre-opencloud", libelle="OpenCloud (coffre)", auto=False), **k})


def test_versions_du_coffre_ouvertes_pour_restaurer_non_jugees():
    assert not fr.a_juger("coffre-rapatrie", None)
    assert not fr.a_juger("coffre-opencloud", _source_du_coffre())
    assert not fr.a_juger("coffre-x", _source_du_coffre(id="coffre-x", libelle="X (coffre, base pg)"))
    # Restent jugées : une application ordinaire, même nommée `coffre-…`, et une
    # source du coffre que l'utilisateur sauvegarde désormais.
    assert fr.a_juger("opencloud", _source())
    assert fr.a_juger("coffre-fort", _source(id="coffre-fort", libelle="Coffre-fort", auto=False))
    assert fr.a_juger("coffre-opencloud", _source_du_coffre(auto=True))


def test_libelle_reel_d_un_rapatriement_reconnu():
    from core import coffre_rapatriement as rap
    from core import coffre_restic as cr

    pg, autre = (cr.BaseCoffre(type="postgres", conteneur=c) for c in ("pg", "pg2"))
    element = cr.ElementCoffre(id="app", libelle="App", conteneur="app", chemins=("/data",),
                               mode="arret", bases=(pg, autre))
    for source in (rap.source_depuis_element(element),
                   rap.source_depuis_element(element, (), pg, "coffre-app-postgres-abc123")):
        assert rap.est_source_rapatriee(source), source.libelle


def test_la_copie_la_plus_recente_est_citee():
    etat = _etat([("opencloud", "dossiers", 0, 30 * JOUR)])
    f = fr.juger(_source(), "opencloud", MAINTENANT - 9 * JOUR, MAINTENANT, 8, etat)
    assert (f.niveau, f.detail, f.grave) == ("warning", "il y a 9 j", False)
    f = fr.juger(_source(), "opencloud", MAINTENANT - 40 * JOUR, MAINTENANT, 8, etat)
    assert (f.detail, f.grave) == ("coffre hors-site, il y a 30 j", True)


def test_base_partagee_l_echec_d_une_voisine_ne_compte_pas():
    pg = {"type": "postgres", "conteneur": "pg", "utilisateur": "", "mdp_env": ""}
    elements = [{"id": i, "libelle": i, "conteneur": c, "chemins": d, "mode": "arret" if c else "", "bases": [pg],
                 "actif": True} for i, c, d in (("b", "b", ["/d"]), ("a", "", []))]

    def etat(code_a):
        rapport = [("a", "base-postgres-pg", code_a), ("b", "preparation", 1)]
        return ce.lire_etat(
            f"{ce._SECTION} elements.json\n" + json.dumps({"format": 1, "elements": elements})
            + f"\n{ce._SECTION} dernier-envoi.jsonl\n" + "\n".join(json.dumps(
                {"element": e, "partie": p, "code": c, "fin": int(MAINTENANT - 60), "resume": None})
                for e, p, c in rapport))

    source = SourceSauvegarde(id="a", libelle="A", base=BaseSpec(conteneur="pg"))
    assert fr.juger(source, "a", None, MAINTENANT, 7, etat(0)).niveau == "ok"
    assert fr.juger(source, "a", None, MAINTENANT, 7, etat(1)).niveau == "warning"


@pytest.mark.parametrize("age, verdict", [
    (3, diagnostic.A_AMELIORER), (5, diagnostic.PROBLEME)])
def test_audit_suit_le_bandeau_pour_une_application_au_coffre_seul(age, verdict):
    from datetime import datetime

    contexte = ra.contexte(maintenant=datetime.fromtimestamp(MAINTENANT),
                           sources=[_source(), _source_du_coffre()])
    sorties = [ra.Sortie(commande="find", stdout="", code=0),
               ra.Sortie(commande="coffre", code=0,
                         stdout=_sortie([("opencloud", "dossiers", 0, age * JOUR)]))]
    resultat = ra.regle("sauvegardes_recentes").evaluer(sorties, contexte)
    assert resultat.verdict == verdict
    assert "Coffre hors-site" in resultat.detail and "Automatisation" not in resultat.detail
    assert "(coffre)" not in resultat.detail      # la source ouverte n'est pas jugée
