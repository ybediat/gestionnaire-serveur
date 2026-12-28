"""tests/test_catalogue_logiciels.py — le catalogue de logiciels (sans Qt).

Deux familles : la logique pure (`core/catalogue_logiciels.py`) sur de petits
parcours inventés, et des garde-fous sur les fiches réellement livrées.
"""
from __future__ import annotations

import pytest

from core import catalogue_logiciels as cl
from core.bibliotheque_parcours import INCONNU, carte_reprendre, correspond, repere_reprise
from core.parcours import (
    Commande, Etape, Etat, Logiciel, Parcours, charger_tous_les_parcours,
)
from core.presentation_etape import barre_action, barre_fiche
from parcours import RAYONS

TOUS = [charge[0] for charge in charger_tous_les_parcours()]
FICHES = cl.fiches_du_catalogue(TOUS)
LOGICIELS = [f for f in FICHES if not f.logiciel.guide]


def _parcours(*logiciels, etapes=()):
    return Parcours("p", "P", "", tuple(etapes), presentation="catalogue",
                    logiciels=tuple(logiciels))


def _noms(rayons):
    return [r.nom for r in rayons]


# ============================================================================
#                                  RAYONS
# ============================================================================
def test_un_rayon_inconnu_se_cree_seul_juste_avant_autres():
    p = _parcours(Logiciel("a", "A"), Logiciel("b", "B", rayon="Maison connectée"),
                  Logiciel("c", "C", rayon="Films et musique"))
    rayons = cl.ranger_en_rayons(cl.fiches_du_catalogue([p]), ordre=("Films et musique",))
    assert _noms(rayons) == ["Films et musique", "Maison connectée", "Autres"]


def test_casse_accents_et_espaces_ne_creent_pas_de_doublon():
    p = _parcours(Logiciel("a", "A", rayon="FICHIERS\u00a0et  cloud"),
                  Logiciel("b", "B", rayon="Fichiers et cloud"))
    rayons = cl.ranger_en_rayons(cl.fiches_du_catalogue([p]), ordre=("Fichiers et cloud",))
    assert _noms(rayons) == ["Fichiers et cloud"]
    assert len(rayons[0].fiches) == 2


def test_un_rayon_vide_de_la_table_ne_s_affiche_pas():
    p = _parcours(Logiciel("a", "A", rayon="Un"))
    assert _noms(cl.ranger_en_rayons(cl.fiches_du_catalogue([p]), ordre=("Zéro", "Un"))) == ["Un"]


def test_guide_sans_rayon_apres_tout_le_reste():
    p = _parcours(Logiciel("g", "G", guide=True), Logiciel("a", "A"))
    rayons = cl.ranger_en_rayons(cl.fiches_du_catalogue([p]), ordre=())
    assert _noms(rayons) == ["Autres", ""]
    assert rayons[1].guides[0].logiciel.nom == "G"


def test_detection_de_deux_rayons_presque_identiques():
    assert cl.rayons_trop_proches(["Films et musique", "Film et musiques"])
    assert not cl.rayons_trop_proches(["Films et musique", "Fichiers et cloud"])


def test_les_rayons_livres_ne_se_ressemblent_pas_trop():
    """Une faute de frappe dans un rayon en créerait un second sans rien dire."""
    noms = _noms(r for r in cl.ranger_en_rayons(FICHES) if r.nom)
    assert cl.rayons_trop_proches(noms) == []
    assert cl.RAYON_AUTRES not in noms
    assert noms == list(RAYONS)


# ============================================================================
#                          LES FICHES LIVRÉES
# ============================================================================
def test_trente_et_un_logiciels_et_cles_uniques():
    assert len(LOGICIELS) == 31  # 31 depuis ntfy (28/12/2026)
    assert len({f.cle for f in FICHES}) == len(FICHES)
    assert len({f.logiciel.nom for f in FICHES}) == len(FICHES)


@pytest.mark.parametrize("fiche", LOGICIELS, ids=lambda f: f.cle)
def test_chaque_logiciel_est_complet(fiche):
    lg = fiche.logiciel
    etapes = cl.etapes_de_la_fiche(fiche.parcours, lg)
    assert lg.accroche and lg.rayon and cl.faits(lg)
    assert etapes.principale is not None
    connues = {e.etape_id for e in fiche.parcours.etapes}
    assert set(lg.avec) <= connues
    assert not lg.presentation or lg.presentation in connues
    if lg.a_installer and etapes.principale.type != "manuelle":
        assert etapes.principale.commandes
    if lg.foulee:
        # Seul un geste sans commande serveur peut partir « dans la foulée ».
        etape = next(e for e in etapes.apres if e.etape_id == lg.foulee)
        assert etape.type == "speciale" and not etape.sensible
    if lg.parcours:
        assert lg.parcours in {p.parcours_id for p in TOUS}
    if lg.temoin:
        pid, _, eid = lg.temoin.partition("/")
        assert eid in {e.etape_id for p in TOUS if p.parcours_id == pid for e in p.etapes}


@pytest.mark.parametrize("parcours", [p for p in TOUS if cl.est_catalogue(p)],
                         ids=lambda p: p.parcours_id)
def test_aucune_etape_ne_se_perd(parcours):
    """Chaque étape du parcours se lit depuis au moins une fiche, et chaque
    étiquette vise une fiche qui existe."""
    ids = {lg.logiciel_id for lg in parcours.logiciels}
    assert {e.logiciel for e in parcours.etapes if e.logiciel} <= ids
    montrees = {lg.presentation for lg in parcours.logiciels}
    for lg in parcours.logiciels:
        montrees |= {e.etape_id for e in cl.etapes_de_la_fiche(parcours, lg).toutes()}
    assert {e.etape_id for e in parcours.etapes} <= montrees


@pytest.mark.parametrize("fiche", LOGICIELS, ids=lambda f: f.cle)
def test_tout_ce_qui_est_exige_est_dans_la_fiche_et_avant(fiche):
    """Un `requiert` invisible bloquerait l'installation sans dire où aller."""
    etapes = cl.etapes_de_la_fiche(fiche.parcours, fiche.logiciel).toutes()
    rangs = {e.etape_id: i for i, e in enumerate(etapes)}
    for etape in etapes:
        for requis in etape.requiert:
            assert rangs[requis] < rangs[etape.etape_id]


def test_aucun_texte_ne_parle_encore_d_etape_suivante():
    for p in (p for p in TOUS if cl.est_catalogue(p)):
        for e in p.etapes:
            for texte in (e.essentiel, e.explication, e.aller_plus_loin, e.bilan, e.aide_echec):
                plat = " ".join(texte.split())
                assert "étape suivante" not in plat and "étape précédente" not in plat, e.etape_id


# ============================================================================
#                         ÉTATS, RECHERCHE, FILTRES
# ============================================================================
def _trouves(requete, **kw):
    rayons = cl.filtrer(cl.ranger_en_rayons(FICHES), kw.pop("etats", {}), requete=requete, **kw)
    return {f.logiciel.nom for r in rayons for f in r.fiches}


@pytest.mark.parametrize("requete, attendu", [
    ("Spotify", "Navidrome"), ("doodle", "Rallly"), ("google drive", "Nextcloud"),
    ("MOTS DE PASSE", "Vaultwarden"), ("mysql", "MariaDB"), ("plex", "Jellyfin"),
])
def test_on_cherche_aussi_par_ce_que_ca_remplace(requete, attendu):
    assert attendu in _trouves(requete)


def test_filtre_installes_et_a_installer():
    etats = {"catalogue": {"jellyfin": Etat.DEJA_FAIT, "nextcloud": Etat.A_FAIRE},
             "bases_de_donnees": {"redis": Etat.COCHEE, "mariadb_deploiement": Etat.REUSSIE},
             "postgresql": {"deployer_postgres": Etat.DEJA_FAIT}}
    # « Redis : présentation lue » n'est pas « Redis installé ».
    installes = {"Jellyfin", "MariaDB", "PostgreSQL"}
    assert _trouves("", etats=etats, filtre=cl.INSTALLES) == installes
    a_installer = _trouves("", etats=etats, filtre=cl.A_INSTALLER)
    assert not installes & a_installer
    assert "SQLite" not in a_installer and "Redis" in a_installer
    assert cl.compter(FICHES, etats) == (3, 31)


def test_filtre_par_rayon_insensible_a_la_casse():
    assert _trouves("", rayon="FILMS ET MUSIQUE") == {"Jellyfin", "Navidrome"}


def test_rayon_ouvert_par_un_lien_vers_un_parcours():
    par_id = {p.parcours_id: p for p in TOUS}
    assert cl.rayon_du_parcours(par_id["bases_de_donnees"]) == "Bases de données"
    assert cl.rayon_du_parcours(par_id["heberger_proches"]) == "Entre proches"
    assert cl.rayon_du_parcours(par_id["catalogue"]) == ""


# ============================================================================
#                            ÉTAPES D'UNE FICHE
# ============================================================================
def _ids(etapes):
    return [e.etape_id for e in etapes]


def _fiche(cle):
    return next(f for f in FICHES if f.cle == cle)


def test_etapes_de_nextcloud_et_mariadb_et_mumble():
    f = _fiche("catalogue/nextcloud")
    e = cl.etapes_de_la_fiche(f.parcours, f.logiciel)
    assert (_ids(e.avant), _ids(e.apres)) == (["dockge"], ["nextcloud_backup"])
    f = _fiche("bases_de_donnees/mariadb")
    e = cl.etapes_de_la_fiche(f.parcours, f.logiciel)
    assert (_ids(e.avant), _ids(e.apres)) == (["patrons_connexion", "reseau_bdd"], [])
    f = _fiche("heberger_proches/mumble")
    e = cl.etapes_de_la_fiche(f.parcours, f.logiciel)
    assert (_ids(e.avant), _ids(e.apres)) == (["responsabilites", "mumble_prep"], ["sauvegardes"])


def test_un_complement_non_concerne_emporte_ce_qu_il_etait_seul_a_exiger():
    """PostgreSQL : sans « Faire rejoindre… », ni le réseau `bdd` ni sa page
    de lecture ne restent dans « Avec PostgreSQL »."""
    f = _fiche("bases_de_donnees/postgresql")
    apres = cl.etapes_de_la_fiche(f.parcours, f.logiciel).apres
    assert _ids(apres) == ["patrons_connexion", "reseau_bdd", "postgresql_rejoindre_bdd"]
    tous = cl.complements_a_montrer(f.logiciel, apres, lambda _eid: Etat.NON_VERIFIEE)
    assert _ids(tous) == _ids(apres)
    sans = cl.complements_a_montrer(
        f.logiciel, apres,
        lambda eid: Etat.NON_CONCERNEE if eid == "postgresql_rejoindre_bdd" else Etat.A_FAIRE)
    assert sans == []
    # Un complément déclaré (`avec`) ou propre reste, même sans rien exiger.
    m = _fiche("heberger_proches/mumble")
    apres = cl.etapes_de_la_fiche(m.parcours, m.logiciel).apres
    assert _ids(cl.complements_a_montrer(m.logiciel, apres, lambda _eid: None)) == ["sauvegardes"]


def test_les_temoins_d_un_autre_parcours_sont_verifies_eux_seuls():
    assert cl.etapes_temoins(FICHES) == {"postgresql": ["deployer_postgres"]}


def test_une_seule_carte_dans_toute_la_bibliotheque():
    vitrine = cl.parcours_vitrine(FICHES)
    a = _parcours(Logiciel("a", "A"))
    b = Parcours("b", "B", "", (), presentation="catalogue")
    ordinaire = Parcours("o", "O", "", ())
    familles = cl.regrouper_familles({"un": [ordinaire], "deux": [a, ordinaire], "trois": [b]},
                                     vitrine)
    assert familles == {"un": [ordinaire], "deux": [vitrine, ordinaire], "trois": []}


def test_le_controle_automatique_ne_s_affiche_que_s_il_manque():
    dockge = _fiche("catalogue/nextcloud").parcours.etapes[0]
    assert not cl.a_montrer_avant(dockge, None)
    assert not cl.a_montrer_avant(dockge, Etat.DEJA_FAIT)
    assert cl.a_montrer_avant(dockge, Etat.A_FAIRE)
    assert cl.a_montrer_avant(Etape("lire", "Lire", "x", type="manuelle"), None)


def test_etape_presentee_porte_le_nom_du_logiciel_sans_toucher_au_parcours():
    f = _fiche("bases_de_donnees/mariadb")
    etape = cl.etapes_de_la_fiche(f.parcours, f.logiciel).principale
    vue = cl.etape_presentee(f.parcours, f.logiciel, etape)
    assert vue.titre == "MariaDB" and vue.etape_id == etape.etape_id
    assert vue.commandes == etape.commandes and vue.check == etape.check
    assert vue.essentiel.startswith("On présente") and etape.essentiel in vue.essentiel
    assert etape.titre == "Déployer un serveur MariaDB"


def test_titre_simple():
    assert cl.titre_simple("Installer Adminer (optionnel)") == "Installer Adminer"
    assert cl.titre_simple("Accélérer (GPU) Jellyfin") == "Accélérer (GPU) Jellyfin"


# ============================================================================
#                    BIBLIOTHÈQUE : CARTE UNIQUE, REPRENDRE
# ============================================================================
def test_une_seule_carte_a_la_place_des_trois():
    vitrine = cl.parcours_vitrine(FICHES)
    autres = [p for p in TOUS if not cl.est_catalogue(p)]
    regroupes = cl.regrouper(TOUS, vitrine)
    assert regroupes.count(vitrine) == 1
    assert [p for p in regroupes if p is not vitrine] == autres
    assert cl.ID_VITRINE not in {p.parcours_id for p in TOUS}
    assert correspond(vitrine, "spotify")


def test_resume_de_la_carte():
    resume = cl.resume_catalogue(FICHES, {"catalogue": {"jellyfin": Etat.DEJA_FAIT}})
    assert resume.avancement == INCONNU and resume.segments == ()
    assert resume.mention == "31 logiciels · 1 installé"


def test_reprendre_rouvre_le_logiciel_pas_une_prochaine_etape():
    par_id = {p.parcours_id: p for p in TOUS}

    def reprendre(etape, etats=None):
        return carte_reprendre(repere_reprise("h", "catalogue", etape), "h", par_id,
                               etats or {}, {})

    reprise = reprendre("jellyfin_gpu")
    assert (reprise.titre, reprise.etape_id, reprise.etape_titre) == ("Jellyfin", "jellyfin_gpu", "")
    assert reprendre("jellyfin", {"catalogue": {"jellyfin": Etat.DEJA_FAIT}}) is None
    assert reprendre("menage") is None and reprendre("inconnue") is None


# ============================================================================
#                              BARRE D'ACTION
# ============================================================================
_ETAPE = Etape("x", "Installer X (optionnel)", "e", optionnelle=True,
               commandes=(Commande("echo x", legende="Crée X."),))


def _barre(etat, etape=_ETAPE, **kw):
    kw = {"principale": True, **kw}
    return barre_fiche(barre_action(etape, etat), "X", **kw)


def test_barre_installer_sans_passer_ni_etape_suivante():
    barre = _barre(Etat.A_FAIRE)
    assert [b.role for b in barre.boutons] == ["verifier", "executer"]
    assert barre.principal().libelle == "Installer"
    assert barre.resume.startswith("Installer va :")


def test_barre_installe_puis_complement():
    barre = _barre(Etat.REUSSIE)
    assert "dernière étape" not in barre.resume + barre.detail
    assert barre.principal().role == "voir_app"
    barre = _barre(Etat.REUSSIE, principale=False)
    assert barre.principal().libelle == "Revenir à X"
    assert _barre(Etat.A_FAIRE, principale=False).principal().libelle == "Exécuter"


def test_barre_d_une_fiche_a_lire():
    assert _barre(Etat.A_FAIRE, lecture=True).boutons == ()
    barre = _barre(Etat.A_FAIRE, lecture=True, parcours_dedie=True)
    assert barre.principal().role == "ouvrir_parcours"
