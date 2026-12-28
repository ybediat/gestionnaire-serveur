"""« Mes applications » : qui est protégé, qui ne l'est pas."""
from __future__ import annotations

from dataclasses import dataclass

import pytest

from core import backup_sources as bs
from core import etat_applications as ea
from couverture_sauvegarde import (
    _conteneur_reel,
    calculer_couverture,
    sources_orphelines,
    specs_connues,
)

MAINTENANT = 1_800_000_000.0
JOUR = 86400.0


@dataclass
class Entree:
    category: str
    filename: str
    mtime: float
    complete: bool = True


def _inventaire(ps="", sources=(), entrees=(), **options):
    def complete(liste, ident):
        dates = [e.mtime for e in liste if e.category == ident and e.complete]
        return max(dates) if dates else None

    reglages = dict(
        sources=list(sources), entrees=list(entrees),
        conteneurs=None if ps is None else ea.lire_conteneurs(ps),
        maintenant=MAINTENANT, rappel_jours=7, derniere_complete=complete,
        calculer_couverture=calculer_couverture, sources_orphelines=sources_orphelines,
        conteneur_reel=_conteneur_reel, specs=specs_connues(),
    )
    return ea.construire(**{**reglages, **options})


def _source(ident, conteneur=None, **options):
    return bs.SourceSauvegarde(
        id=ident, libelle=ident.capitalize(),
        archive=bs.ArchiveSpec(conteneur or ident, "data", "/"), **options)


def _genres(inv):
    return {a.ident: a.genre for a in inv.applications}


def test_lecture_des_conteneurs_normalisee():
    lus = ea.lire_conteneurs("a|<no value>|Redis:7\r\n b |p |ghcr.io/x/Wiki:1@sha256:ff\r\n\n")
    assert [(c.nom, c.projet, c.image_courte) for c in lus] == [
        ("a", "", "redis"), ("b", "p", "wiki")]


def test_une_application_a_jour_est_protegee():
    inv = _inventaire("wiki|wiki|x/wiki", [_source("wiki")],
                      [Entree("wiki", "w", MAINTENANT - JOUR)])
    assert ea.phrase(inv) == ("1 application protégée sur 1", "ok")


def test_une_application_inconnue_empeche_de_dire_que_tout_va_bien():
    """L'ancien onglet Couverture affichait un ✔ alors qu'une application
    installée à la main n'était pas sauvegardée."""
    inv = _inventaire("wiki|wiki|x/wiki\nboutique-web-1|boutique|x/shop",
                      [_source("wiki")], [Entree("wiki", "w", MAINTENANT)])
    assert _genres(inv)["boutique-web-1"] == ea.INCONNUE
    assert inv.applications[0].libelle == "boutique"      # celles à protéger d'abord
    texte, niveau = ea.phrase(inv)
    assert "1 application protégée sur 2 : 1 sans sauvegarde" in texte and niveau == "danger"


def test_noms_par_defaut_de_compose_reconnus():
    inv = _inventaire("vaultwarden-app-1|vaultwarden|vaultwarden/server\n"
                      "npm-app-1|npm|jc21/nginx-proxy-manager:latest")
    apps = {a.ident: a for a in inv.applications}
    assert apps["vaultwarden"].genre == ea.A_PROTEGER
    # Reconnu par son image ; la recette vise le conteneur réel.
    assert apps["npm"].source.archive.conteneur == "npm-app-1"


def test_base_introuvable_demande_de_preciser():
    inv = _inventaire("listmonk-app-1|listmonk|listmonk/listmonk")
    app = inv.applications[0]
    assert app.genre == ea.INCONNUE and "listmonk-db" in app.avertissement
    complet = _inventaire("listmonk-app-1|listmonk|listmonk/listmonk\n"
                          "listmonk-db-1|listmonk|postgres:17").applications
    assert [(a.ident, a.genre) for a in complet] == [("listmonk", ea.A_PROTEGER)]


def test_base_et_cache_rattaches_a_leur_application():
    inv = _inventaire("blog-web-1|blog|x/blog\nblog-db-1|blog|postgres:17\n"
                      "blog-redis-1|blog|redis:7")
    assert len(inv.applications) == 1
    assert inv.applications[0].conteneurs == ("blog-web-1", "blog-db-1", "blog-redis-1")


def test_un_seul_compose_pour_tout_ne_cache_rien():
    """Un projet « maison » réunissant plusieurs applications : en protéger une
    ne doit pas faire disparaître les autres."""
    inv = _inventaire("maison-wiki-1|maison|x/wiki\nmaison-shop-1|maison|x/shop",
                      [_source("wiki", "maison-wiki-1")])
    assert _genres(inv) == {"wiki": ea.DECLAREE, "maison-shop-1": ea.INCONNUE}


def test_ecartees_et_sans_donnees_sont_dites_a_part():
    inv = _inventaire("shop|shop|x/shop\nwatchtower||containrrr/watchtower",
                      ignorees=["shop"])
    assert (inv.applications, inv.ecartees, inv.sans_donnees) == ([], ["shop"], ["watchtower"])


def test_sauvegarde_partielle_n_est_ni_a_jour_ni_absente():
    inv = _inventaire("wiki|wiki|x/wiki", [_source("wiki")],
                      [Entree("wiki", "w", MAINTENANT - 2 * JOUR, complete=False)])
    app = inv.applications[0]
    assert app.local == ("incomplète (il y a 2 j)", "warning") and not app.protegee


def test_lecture_docker_ratee_n_affirme_aucune_absence():
    inv = _inventaire(None, [_source("wiki")], [Entree("wiki", "w", MAINTENANT)])
    assert _genres(inv) == {"wiki": ea.DECLAREE}
    assert "non lues" in ea.phrase(inv)[0]


def test_application_retiree_et_vieux_fichiers():
    inv = _inventaire("autre|autre|x/redis-ui", [_source("wiki")],
                      [Entree("ancien", "a", MAINTENANT - 30 * JOUR)])
    assert _genres(inv)["wiki"] == ea.ORPHELINE
    assert _genres(inv)["ancien"] == ea.ANCIENNE
    assert [a.ident for a in inv.comptees] == ["autre"]


def test_hors_planning_signale():
    inv = _inventaire("wiki|wiki|x/wiki", [_source("wiki")],
                      [Entree("wiki", "w", MAINTENANT)], jours_programmes="1,4")
    assert "planning" in inv.applications[0].avertissement


@pytest.mark.parametrize("copie, attendu", [
    (None, ("aucune copie", "info")),
    ((), ("copie prévue, jamais faite", "warning")),
    ((True, MAINTENANT - JOUR), ("copiée il y a 1 j", "ok")),
    ((False, MAINTENANT - JOUR), ("copie en échec il y a 1 j", "warning")),
])
def test_etat_de_la_copie_sur_le_second_serveur(copie, attendu):
    inv = _inventaire("wiki|wiki|x/wiki", [_source("wiki", copie_distante=True)], copie=copie)
    assert inv.applications[0].distant == attendu


def test_base_hors_de_la_sauvegarde_reste_visible():
    """Relecture de la PR 12 (M2) : « 1 application protégée sur 1 » alors que la
    base de WordPress n'était copiée nulle part."""
    ps = ("wordpress|wordpress|wordpress\nwordpress-db|wordpress|mariadb:12\n"
          "wordpress-redis|wordpress|redis:7")
    copies = [Entree("wordpress", "w", MAINTENANT)]
    source = _source("wordpress", auto=True)
    inv = _inventaire(ps, [source], copies, jours_programmes="")
    assert _genres(inv) == {"wordpress": ea.DECLAREE, "wordpress-db": ea.INCONNUE}
    assert inv.applications[0].contenu == "base de données"
    assert ea.phrase(inv)[1] == "danger"
    # Prise par la sauvegarde, ou écartée par l'utilisateur : plus rien à dire.
    source.base_maria = bs.BaseMariaSpec("wordpress-db", "root", "MARIADB_ROOT_PASSWORD")
    assert ea.phrase(_inventaire(ps, [source], copies))[1] == "ok"
    source.base_maria = None
    assert _inventaire(ps, [source], copies, ignorees=["wordpress-db"]).ecartees == [
        "wordpress-db"]


def test_conteneur_renomme_propose_de_rattacher():
    """Relecture de la PR 12 (M3) : deux lignes « nextcloud », dont une introuvable."""
    source = _source("nextcloud", "nc-ancien",
                     base_maria=bs.BaseMariaSpec("nc-base", "root", "MARIADB_ROOT_PASSWORD"))
    inv = _inventaire("nextcloud|nextcloud|nextcloud:34\nnextcloud-db|nextcloud|mariadb:11",
                      [source], [Entree("nextcloud", "n", MAINTENANT)])
    assert _genres(inv) == {"nextcloud": ea.A_RATTACHER} and len(inv.applications) == 1
    app = inv.applications[0]
    assert (app.source.id, app.source.archive.conteneur, app.source.base_maria.conteneur) == (
        "nextcloud", "nextcloud", "nextcloud-db")
    assert source.archive.conteneur == "nc-ancien"       # rien n'est changé d'office
    assert ea.phrase(inv) == ("0 application protégée sur 1 : 1 à vérifier", "warning")


def test_chaque_ligne_a_sa_cle():
    """Un conteneur inconnu peut porter le nom d'une application déclarée."""
    inv = _inventaire("wiki|a|x/autre\nwiki2|b|x/wiki", [_source("wiki", "wiki2")])
    assert [a.ident for a in inv.applications] == ["wiki", "wiki"]
    assert len({a.cle for a in inv.applications}) == 2


def test_sans_planning_les_copies_manuelles_sont_dites():
    inv = _inventaire("wiki|wiki|x/wiki", [_source("wiki")], [Entree("wiki", "w", MAINTENANT)])
    assert "Aucun planning" in inv.applications[0].avertissement
