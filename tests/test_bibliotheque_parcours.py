"""tests/test_bibliotheque_parcours.py — logique de la bibliothèque des parcours
(écran d'accueil de la page Installation & guides) : familles, recherche,
bandeau de connexion, carte « Reprendre », résumé d'un parcours."""
from __future__ import annotations

from core import bibliotheque_parcours as bp
from core.parcours import Embranchement, Etape, Etat, Parcours, Voie, charger_tous_les_parcours
from parcours import FAMILLES_PARCOURS, PARCOURS_IDS


def _parcours(pid="p", titre="Titre", description="Desc.", etapes=None, categorie="installation",
              embranchement=None):
    if etapes is None:
        etapes = (Etape("a", "A", "x", section="Chap 1"), Etape("b", "B", "x", section="Chap 1"),
                  Etape("c", "C", "x", section="Chap 2"))
    return Parcours(pid, titre, description, tuple(etapes), categorie=categorie,
                    embranchement=embranchement)


# ------------------------------------------------------------------ familles
def test_table_des_familles_ne_cite_que_des_parcours_connus_et_une_seule_fois():
    cites = [pid for ids in FAMILLES_PARCOURS.values() for pid in ids]
    assert len(cites) == len(set(cites))
    assert set(cites) <= set(PARCOURS_IDS)


def test_monter_son_serveur_dans_l_ordre_conseille():
    charges = [p for p, _e, _c in charger_tous_les_parcours()]
    ranges = bp.ranger_parcours(charges, fake=False)
    assert [p.parcours_id for p in ranges[bp.FAMILLE_MONTER]] == [
        "base_saine", "docker_apps", "acces_services"]
    assert [p.parcours_id for p in ranges[bp.FAMILLE_PROTEGER]] == [
        "sauvegarde_distante", "coffre_hors_site"]
    assert all(p.categorie == "usage" for p in ranges[bp.FAMILLE_FICHES])


def test_chaque_parcours_livre_a_une_seule_place():
    charges = [p for p, _e, _c in charger_tous_les_parcours()]
    ranges = bp.ranger_parcours(charges, fake=True)
    places = [p.parcours_id for liste in ranges.values() for p in liste]
    assert sorted(places) == sorted(p.parcours_id for p in charges)


def test_demo_seulement_en_simulation():
    charges = [p for p, _e, _c in charger_tous_les_parcours()]
    reel = [p.parcours_id for liste in bp.ranger_parcours(charges, fake=False).values() for p in liste]
    fake = [p.parcours_id for liste in bp.ranger_parcours(charges, fake=True).values() for p in liste]
    assert "demo" not in reel
    assert "demo" in fake


def test_parcours_absent_de_la_table_va_dans_ajouter():
    inconnu = _parcours("tout_nouveau")
    assert bp.famille_du_parcours(inconnu, {"monter": ("base_saine",)}) == bp.FAMILLE_AJOUTER
    fiche = _parcours("base_saine", categorie="usage")
    assert bp.famille_du_parcours(fiche, {"monter": ("base_saine",)}) == bp.FAMILLE_FICHES


def test_numero_dans_monter():
    assert bp.numero_dans_famille("base_saine") == 1
    assert bp.numero_dans_famille("acces_services") == 3
    assert bp.numero_dans_famille("catalogue") == 0


# ------------------------------------------------------------------ recherche
def test_recherche_sans_accents_ni_majuscules():
    p = _parcours(titre="Sécuriser l'accès", description="Un **pare-feu** et [Fail2ban](lexique:fail2ban).")
    assert bp.correspond(p, "securiser")
    assert bp.correspond(p, "ACCÈS")
    assert bp.correspond(p, "fail2ban pare-feu")
    assert not bp.correspond(p, "nextcloud")
    assert bp.correspond(p, "   ")


def test_recherche_tous_les_mots():
    p = _parcours(titre="Sauvegarde vers un second serveur")
    assert bp.correspond(p, "second sauvegarde")
    assert not bp.correspond(p, "second coffre")


def test_normaliser():
    assert bp.normaliser("  Éléphant   ROSE ") == "elephant rose"


def test_accroche_prend_le_premier_intertitre():
    p = _parcours(description="### D'un Ubuntu vierge à une base saine\n\nCe parcours…")
    assert bp.accroche(p) == "D'un Ubuntu vierge à une base saine"
    assert bp.accroche(_parcours(description="Première phrase. Seconde.")) == "Première phrase."


def test_chaque_parcours_livre_a_une_accroche():
    for p, _e, _c in charger_tous_les_parcours():
        assert bp.accroche(p).strip(), p.parcours_id


# ------------------------------------------------------------------ résumé
def test_resume_inconnu_sans_etat():
    r = bp.resume_parcours(_parcours(), None)
    assert r.avancement == bp.INCONNU
    assert r.mention == "3 étapes"
    assert r.segments == (("Chap 1", 0, 2), ("Chap 2", 0, 1))
    assert r.prochaine == ("a", "A")


def test_resume_en_cours_puis_fait():
    p = _parcours()
    r = bp.resume_parcours(p, {"a": Etat.DEJA_FAIT, "b": Etat.A_FAIRE, "c": Etat.NON_VERIFIEE})
    assert r.avancement == bp.EN_COURS
    assert r.mention == "1/3 en place"
    assert r.prochaine == ("b", "B")
    r = bp.resume_parcours(p, {"a": Etat.DEJA_FAIT, "b": Etat.REUSSIE, "c": Etat.NON_CONCERNEE})
    assert r.avancement == bp.FAIT
    assert r.prochaine is None


def test_resume_pas_commence():
    r = bp.resume_parcours(_parcours(), {"a": Etat.A_FAIRE, "b": Etat.A_FAIRE, "c": Etat.A_FAIRE})
    assert r.avancement == bp.PAS_COMMENCE


def test_resume_voies_au_choix():
    voies = (Voie("v1", "V1"), Voie("v2", "V2"), Voie("v3", "V3"))
    etapes = (Etape("t", "Tronc", "x"), Etape("x1", "X1", "x", voie="v1"), Etape("x2", "X2", "x", voie="v2"))
    p = _parcours(etapes=etapes, embranchement=Embranchement("?", voies))
    assert bp.resume_parcours(p, None).mention == "3 voies au choix"
    choisie = bp.resume_parcours(p, None, "v1")
    assert choisie.voies_au_choix == 0
    assert choisie.total == 2


def test_acces_services_propose_trois_voies():
    charges = {p.parcours_id: p for p, _e, _c in charger_tous_les_parcours()}
    assert bp.resume_parcours(charges["acces_services"], None).mention == "3 voies au choix"


# ------------------------------------------------------------------ reprendre
def _catalogue():
    return {"p": _parcours(titre="1 - Base saine")}


def test_reprendre_masquee_sans_repere_ou_autre_serveur():
    assert bp.carte_reprendre(None, "srv", _catalogue(), {}, {}) is None
    repere = bp.repere_reprise("Srv.Local.", "p", "b")
    assert bp.carte_reprendre(repere, "", _catalogue(), {}, {}) is None
    assert bp.carte_reprendre(repere, "autre", _catalogue(), {}, {}) is None
    assert bp.carte_reprendre(bp.repere_reprise("srv", "disparu", ""), "srv", _catalogue(), {}, {}) is None


def test_reprendre_derniere_etape_si_rien_n_est_connu():
    repere = bp.repere_reprise("Srv.Local.", "p", "b")
    carte = bp.carte_reprendre(repere, "srv.local", _catalogue(), {}, {})
    assert carte == bp.Reprise("p", "Base saine", "b", "B", "3 étapes")


def test_reprendre_prochaine_etape_non_faite_si_connue():
    repere = bp.repere_reprise("srv", "p", "a")
    etats = {"p": {"a": Etat.DEJA_FAIT, "b": Etat.DEJA_FAIT, "c": Etat.A_FAIRE}}
    carte = bp.carte_reprendre(repere, "srv", _catalogue(), etats, {})
    assert (carte.etape_id, carte.etape_titre, carte.mention) == ("c", "C", "2/3 en place")


def test_reprendre_masquee_quand_le_parcours_est_fini():
    repere = bp.repere_reprise("srv", "p", "c")
    etats = {"p": {"a": Etat.DEJA_FAIT, "b": Etat.DEJA_FAIT, "c": Etat.REUSSIE}}
    assert bp.carte_reprendre(repere, "srv", _catalogue(), etats, {}) is None


def test_repere_sans_secret():
    assert set(bp.repere_reprise("h", "p", "e")) == {"hote", "parcours", "etape"}


# ------------------------------------------------------------------ bandeau
def _bandeau(**kw):
    base = dict(etat="connecte", hote="srv.local", user="yannis", nom_profil="Maison",
                hote_appli="SRV.local", user_appli="yannis")
    base.update(kw)
    return bp.bandeau_connexion(**base)


def test_bandeau_meme_serveur():
    b = _bandeau()
    assert len(b.lignes) == 1
    ligne = b.lignes[0]
    assert ligne.niveau == "meme"
    assert ligne.texte == ("Les parcours s'exécutent sur Maison · yannis@srv.local · "
                           "le même serveur que le reste de l'appli")
    assert ligne.bouton == ""
    assert b.libelle_autre == "Autre serveur…"


def test_bandeau_autre_serveur_propose_d_y_revenir():
    ligne = _bandeau(hote="192.168.1.60").lignes[0]
    assert ligne.niveau == "autre"
    assert "pas le serveur du reste de l'appli (Maison)" in ligne.texte
    assert (ligne.bouton, ligne.libelle_bouton) == ("revenir", "Revenir à Maison")


def test_meme_serveur_hote_compte_et_port():
    assert bp.meme_serveur("Srv.Local.", "yannis", "22", "srv.local", "yannis", 22)
    assert bp.meme_serveur("srv", "", "", "srv", "root", None)     # défauts : root, 22
    assert not bp.meme_serveur("srv", "yannis", 22, "srv", "root", 22)
    assert not bp.meme_serveur("srv", "yannis", 2222, "srv", "yannis", 22)
    assert not bp.meme_serveur("autre", "yannis", 22, "srv", "yannis", 22)
    assert not bp.meme_serveur("", "", 22, "", "", 22)


def test_bandeau_meme_machine_autre_compte_ou_port_n_est_pas_vert():
    ligne = _bandeau(user="root").lignes[0]
    assert ligne.niveau == "autre"
    assert "pas le même compte ou port que le reste de l'appli" in ligne.texte
    assert _bandeau(port=2222).lignes[0].niveau == "autre"
    assert _bandeau(port="22", port_appli=22).lignes[0].niveau == "meme"


def test_bandeau_sans_connexion():
    b = _bandeau(etat="deconnecte")
    ligne = b.lignes[0]
    assert ligne.niveau == "aucun"
    assert ligne.texte.startswith("Pas encore connecté")
    assert (ligne.bouton, ligne.libelle_bouton) == ("se_connecter", "Se connecter…")
    assert b.libelle_autre == ""


def test_bandeau_appli_sans_serveur_n_est_pas_autre():
    assert _bandeau(hote_appli="", nom_profil="").lignes[0].niveau == "meme"


def test_bandeau_deux_serveurs():
    b = _bandeau(multicible=True, etat_second="deconnecte")
    assert [l.niveau for l in b.lignes] == ["meme", "aucun"]
    assert b.lignes[0].texte == ("Serveur principal : Maison · yannis@srv.local · "
                                 "le même serveur que le reste de l'appli")
    aucun = _bandeau(etat="deconnecte", multicible=True).lignes[0].texte
    assert aucun.startswith("Serveur principal : pas encore connecté")
    assert (b.lignes[1].bouton, b.lignes[1].libelle_bouton) == ("second", "Connecter le second serveur")
    b = _bandeau(multicible=True, etat_second="connecte", hote_second="nas", user_second="sauve")
    assert b.lignes[1].texte == "Second serveur : sauve@nas"
    assert b.lignes[1].bouton == ""


def test_bandeau_erreur_et_connexion():
    assert _bandeau(etat="connexion").lignes[0].niveau == "connexion"
    erreur = _bandeau(etat="erreur").lignes[0]
    assert erreur.niveau == "erreur"
    assert erreur.bouton == "se_connecter"


# ------------------------------------------------------------------ champs optionnels
def test_champs_optionnels_demandes_une_fois():
    besoins = {"domaine", "donnees"}
    assert bp.champs_optionnels_a_demander(besoins, domaine="", racine_donnees="", deja_demande=False) == besoins
    assert bp.champs_optionnels_a_demander(besoins, domaine="ex.fr", racine_donnees="/mnt/data",
                                           deja_demande=False) == set()
    assert bp.champs_optionnels_a_demander(besoins, domaine="", racine_donnees="", deja_demande=True) == set()
    assert bp.champs_optionnels_a_demander(set(), domaine="", racine_donnees="", deja_demande=False) == set()


# ------------------------------------------------------------------ agencement
def test_agencement_bibliotheque():
    assert bp.agencement_bibliotheque(1600) == bp.AgencementBibliotheque(True, True)
    assert bp.agencement_bibliotheque(1000) == bp.AgencementBibliotheque(True, False)
    assert bp.agencement_bibliotheque(800) == bp.AgencementBibliotheque(False, False)


def test_colonnes_grille():
    assert bp.colonnes_grille(1000, 6) == 4
    assert bp.colonnes_grille(1000, 2) == 2
    assert bp.colonnes_grille(100, 6) == 1
    assert bp.colonnes_grille(1000, 0) == 1
