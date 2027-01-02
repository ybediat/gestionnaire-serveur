"""Tests de `core/apercu_speciales.py` et de `DeroulementParcours.preparer_apercu`.

Le défaut corrigé le 31/12/2026 : la fenêtre de confirmation d'une étape
spéciale sensible (« Installer le récepteur », « Créer le compte du tunnel »…)
disait « Vérifiez la commande » sans en montrer aucune, puis « aucune commande
envoyée au serveur », alors que l'étape en envoie plusieurs sur deux serveurs.
"""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication

from core import apercu_speciales as ap
from core import coffre_installation as ci
from core import coffre_restic as cr
from core.backup_distant import CMD_LIRE_CLES_HOTE
from core.parcours import (
    Commande,
    DeroulementParcours,
    Etape,
    Parcours,
    charger_tous_les_parcours,
)

# QObject/signaux du moteur : une QCoreApplication suffit (pas de widgets).
_app = QCoreApplication.instance() or QCoreApplication([])

REGLAGES = ci.ReglagesCoffre(host="second.lan", dossier_second="/srv/coffre-hors-site")


def _tous_les_parcours() -> list[Parcours]:
    resultat = []
    for charge in charger_tous_les_parcours():
        elements = charge if isinstance(charge, tuple) else (charge,)
        resultat.extend(p for p in elements if isinstance(p, Parcours))
    return resultat


def _dans_l_ordre(texte: str, commandes: list[str]) -> bool:
    """Vrai si chaque commande (même sur plusieurs lignes) figure dans
    `texte`, dans cet ordre."""
    position = 0
    for commande in commandes:
        trouve = texte.find(commande, position)
        if trouve < 0:
            return False
        position = trouve + len(commande)
    return True


def _commandes(texte: str) -> list[str]:
    """Lignes exécutables d'un aperçu (hors commentaires et lignes vides)."""
    return [ligne for ligne in texte.splitlines() if ligne.strip() and not ligne.startswith("#")]


# ============================================================================
#                 AUCUNE ÉTAPE SENSIBLE SANS APERÇU (garde-fou)
# ============================================================================
def test_toute_etape_speciale_sensible_a_un_apercu():
    """Une étape spéciale sensible doit fournir son aperçu ici, sinon sa
    fenêtre de confirmation n'aurait rien à montrer."""
    sans_apercu = [
        f"{p.parcours_id}/{e.etape_id} ({e.action_id})"
        for p in _tous_les_parcours()
        for e in p.etapes
        if e.type == "speciale" and e.sensible and e.action_id not in ap.ACTIONS_AVEC_APERCU
    ]
    assert not sans_apercu, f"Étapes sensibles sans aperçu : {sans_apercu}"


def test_toute_etape_speciale_est_classee():
    """Une étape spéciale qui écrit sur un serveur a un aperçu de ses commandes
    (lu dans l'onglet « Ce que l'appli va faire », et dans la fenêtre si elle
    est à risque) ; sinon elle est déclarée sans écriture, ou confirmée par sa
    propre fenêtre. Une nouvelle action qui n'est dans aucun cas fait échouer
    ce test : il faut décider (règle du 02/01/2027, qui remplace « toute
    spéciale qui écrit est sensible » du 31/12/2026)."""
    non_classees = [
        f"{p.parcours_id}/{e.etape_id} ({e.action_id})"
        for p in _tous_les_parcours()
        for e in p.etapes
        if e.type == "speciale"
        and e.action_id not in ap.ACTIONS_AVEC_APERCU
        and e.action_id not in ap.ACTIONS_SANS_ECRITURE_SERVEUR
        and e.action_id not in ap.ACTIONS_CONFIRMEES_PAR_ELLES_MEMES
    ]
    assert not non_classees, f"Étapes spéciales à classer : {non_classees}"


def test_pas_de_double_fenetre():
    """Pangolin et Authelia demandent leur propre confirmation : pas sensibles."""
    doublons = [
        f"{p.parcours_id}/{e.etape_id}"
        for p in _tous_les_parcours()
        for e in p.etapes
        if e.sensible and e.action_id in ap.ACTIONS_CONFIRMEES_PAR_ELLES_MEMES
    ]
    assert not doublons
    assert not set(ap.ACTIONS_SANS_ECRITURE_SERVEUR) & ap.ACTIONS_AVEC_APERCU


def test_les_fournisseurs_de_la_page_existent():
    """La page construit ses aperçus d'après `ap.APERCUS_PAGE` (getattr) : une
    méthode absente ferait planter l'ouverture d'un parcours."""
    from modules.coffre_parcours import ActionsCoffre
    from modules.installation import InstallationPage

    manquantes = [m for m in ap.APERCUS_PAGE.values() if not callable(getattr(InstallationPage, m, None))]
    assert not manquantes
    assert set(ActionsCoffre(None).apercus()) == set(ap.APERCUS_COFFRE)


def test_le_releve_couvre_bien_les_etapes_connues():
    """Le relevé du 31/12/2026 : les quinze étapes spéciales qui écrivent sur
    un serveur ont toutes un aperçu de leurs commandes (aucune n'est à risque
    d'accès depuis le 02/01/2027 : plus de fenêtre, l'aperçu est dans l'onglet)."""
    trouvees = {
        (p.parcours_id, e.etape_id)
        for p in _tous_les_parcours()
        for e in p.etapes
        if e.type == "speciale" and e.action_id in ap.ACTIONS_AVEC_APERCU
    }
    assert {
        ("coffre_hors_site", "recepteur"),
        ("coffre_hors_site", "compte_tunnel"),
        ("coffre_hors_site", "depot"),
        ("coffre_hors_site", "nettoyage"),
        ("coffre_hors_site", "envoi"),
        ("sauvegarde_distante", "compte_distant"),
        ("sauvegarde_distante", "verifier_liaison"),
        ("coffre_hors_site", "reglages"),
        ("coffre_hors_site", "tester"),
        ("coffre_hors_site", "kuma"),
        ("base_saine", "cle_ssh"),
        ("base_saine", "dropbear_cle"),
        ("postgresql", "cle_tunnel"),
        ("postgresql", "autoriser_cle_tunnel"),
        ("docker_apps", "generer_moniteurs_kuma"),
    } <= trouvees


def test_aucune_etape_ne_melange_commandes_ecrites_et_action_speciale():
    """Une étape spéciale ignore ses `commandes` : en écrire donnerait un
    aperçu trompeur (des commandes montrées, d'autres envoyées)."""
    melangees = [
        f"{p.parcours_id}/{e.etape_id}"
        for p in _tous_les_parcours()
        for e in p.etapes
        if e.type == "speciale" and e.commandes
    ]
    assert not melangees


# ============================================================================
#                              LES APERÇUS
# ============================================================================
def test_recepteur_montre_les_commandes_de_l_action_sur_les_deux_serveurs():
    texte = ap.apercu_recepteur(REGLAGES)
    d = REGLAGES.dossier_second
    assert _dans_l_ordre(texte, [
        cr.build_lire_fichier_cmd(ci.FICHIER_REGLAGES),
        ci.build_preparer_recepteur_cmd(d),
        ci.build_compte_rest_cmd(d),
        ci.build_demarrer_recepteur_cmd(d),
        cr.build_ecrire_fichier_cmd(cr.FICHIER_ACCES),
    ])
    assert "# ── Sur le second serveur ──" in texte
    assert "# ── Sur le serveur principal ──" in texte
    assert "entrée standard : ‹ mot de passe du récepteur" in texte


def test_compte_tunnel_montre_la_cle_lue_et_l_identite():
    texte = ap.apercu_compte_tunnel(ap.CLE_EXEMPLE_ED25519)
    assert _dans_l_ordre(texte, [
        ci.build_lire_cle_tunnel_cmd(),
        ci.build_compte_tunnel_cmd(ap.CLE_EXEMPLE_ED25519),
        CMD_LIRE_CLES_HOTE,
        cr.build_ecrire_fichier_cmd(cr.FICHIER_KNOWN_HOSTS),
    ])
    assert 'permitopen=' in texte


def test_compte_tunnel_sans_cle_s_arrete_a_la_lecture():
    texte = ap.apercu_compte_tunnel(None)
    assert _commandes(texte) == [ci.build_lire_cle_tunnel_cmd()]
    assert "s'arrêtera" in texte


def test_reglages_illisibles_l_apercu_le_dit():
    for action_id in ap.APERCUS_AVEC_REGLAGES:
        texte = ap.APERCUS[action_id](None)
        assert _commandes(texte) == [cr.build_lire_fichier_cmd(ci.FICHIER_REGLAGES)], action_id
        assert "Choisir le second serveur" in texte


def test_chaque_apercu_avec_reglages_montre_des_commandes():
    for action_id in ap.APERCUS_AVEC_REGLAGES:
        texte = ap.APERCUS[action_id](REGLAGES)
        assert len(_commandes(texte)) >= 2, action_id


def test_depot_annonce_ses_embranchements():
    texte = ap.apercu_depot(REGLAGES)
    assert "# Si ni coffre ni mot de passe : premier passage :" in texte
    assert ci.build_init_depot_cmd(REGLAGES.cible) in texte


def test_compte_backup_distant():
    texte = ap.apercu_compte_backup_distant(
        "~/.backup-distant/id_backup",
        ap.CLE_EXEMPLE_ED25519.split()[0] + " " + ap.CLE_EXEMPLE_ED25519.split()[1] + " backup-distant",
        "/home/admin/.backup-distant/id_backup", "backupdrop", "/srv/backups/recu", 30,
    )
    commandes = _commandes(texte)
    assert commandes[:2] == ["cat ~/.backup-distant/id_backup.pub",
                             "readlink -f ~/.backup-distant/id_backup"]
    assert CMD_LIRE_CLES_HOTE in commandes
    assert "# ── Sur le second serveur ──" in texte


def test_compte_backup_distant_sans_cle():
    texte = ap.apercu_compte_backup_distant("~/.backup-distant/id_backup", None, None,
                                            "backupdrop", "/srv/backups/recu", 30)
    assert len(_commandes(texte)) == 2
    assert "s'arrêtera" in texte


def test_formater_note_sudo_et_entree():
    texte = ap.formater([
        ap.Envoi(ap.SECOND, "sudo true", entree="un secret décrit"),
        ap.Envoi(ap.PRINCIPAL, "true", si="tout va bien"),
    ])
    assert "Le mot de passe sudo" in texte
    assert "#   entrée standard : ‹ un secret décrit ›" in texte
    assert "# Si tout va bien :" in texte


def test_formater_sans_sudo_pas_de_note():
    assert "sudo" not in ap.formater([ap.Envoi(ap.PRINCIPAL, "true")])


# ============================================================================
#                          LE MOTEUR : preparer_apercu
# ============================================================================
class _Config:
    def get(self, key):
        return None


class _SshMuet:
    def run_async(self, *a, **k):  # pragma: no cover — jamais appelé ici
        raise AssertionError("aucune commande ne doit partir pour un aperçu")


def _parcours(*etapes) -> Parcours:
    return Parcours(parcours_id="essai", titre="Essai", description="", etapes=tuple(etapes))


def _recueillir(moteur, etape):
    recu = []
    moteur.preparer_apercu(etape, recu.append)
    return recu


def test_moteur_etape_ordinaire_rend_ses_commandes():
    etape = Etape(etape_id="a", titre="A", explication="", sensible=True,
                  commandes=(Commande("sudo touch /etc/x"), Commande("echo fin")))
    moteur = DeroulementParcours(_parcours(etape), _SshMuet(), _Config())
    assert _recueillir(moteur, etape) == ["sudo touch /etc/x\necho fin"]


def test_moteur_etape_speciale_sans_fournisseur_rend_none():
    etape = Etape(etape_id="b", titre="B", explication="", type="speciale",
                  action_id="inconnue", sensible=True)
    moteur = DeroulementParcours(_parcours(etape), _SshMuet(), _Config())
    assert _recueillir(moteur, etape) == [None]


def test_moteur_etape_speciale_avec_fournisseur():
    etape = Etape(etape_id="c", titre="C", explication="", type="speciale",
                  action_id="mon_action", sensible=True)
    appels = []

    def fournisseur(e, rappel):
        appels.append(e.etape_id)
        rappel("sudo true")

    moteur = DeroulementParcours(_parcours(etape), _SshMuet(), _Config(),
                                 apercus={"mon_action": fournisseur})
    assert _recueillir(moteur, etape) == ["sudo true"]
    assert appels == ["c"]


def test_reglages_du_coffre_commandes_fixes():
    texte = ap.apercu_reglages()
    assert cr.build_ecrire_fichier_cmd(ci.FICHIER_REGLAGES) in texte
    assert "entrée standard" in texte


def test_tester_et_kuma():
    assert ci.build_test_liaison_cmd(REGLAGES.cible) in ap.apercu_tester(REGLAGES)
    texte = ap.apercu_kuma(REGLAGES)
    assert _dans_l_ordre(texte, [cr.build_ecrire_fichier_cmd(ci.FICHIER_REGLAGES), "crontab -l", "crontab -"])


def test_cible_unique_serveur():
    assert "# ── Sur le serveur ──" in ap.formater([ap.Envoi(ap.SERVEUR, "true")])


# ============================================================================
#                 CORRECTIONS DE LA RELECTURE DU 31/12/2026
# ============================================================================
def test_rappeler_une_fabrication_qui_echoue_donne_none():
    """Une exception pendant la fabrication ne laisse jamais la page attendre :
    le rappel reçoit None (fenêtre sans aperçu)."""
    recu = []

    def casse():
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "illisible")

    ap.rappeler(recu.append, casse)
    ap.rappeler(recu.append, lambda: "echo ok")
    assert recu == [None, "echo ok"]


def test_rappeler_n_avale_pas_l_erreur_du_rappel():
    """L'erreur de ce qui suit la fenêtre (si_oui…) n'est pas la nôtre."""
    def rappel(_texte):
        raise RuntimeError("après la fenêtre")

    try:
        ap.rappeler(rappel, lambda: "echo ok")
    except RuntimeError:
        pass
    else:  # pragma: no cover
        raise AssertionError("l'erreur du rappel a été avalée")


def test_depot_montre_aussi_le_chemin_rebrancher():
    texte = ap.apercu_depot(REGLAGES)
    assert _dans_l_ordre(texte, [
        ci.build_init_depot_cmd(REGLAGES.cible),
        ci.build_ecrire_mdp_essai_cmd(),
        ci.build_verifier_depot_cmd(REGLAGES.cible, essai=True),
        cr.build_ecrire_fichier_cmd(cr.FICHIER_ELEMENTS),
    ])
    assert "# Si le coffre existe déjà sans mot de passe qui l'ouvre ici" in texte
    # Le mot de passe saisi n'est décrit que par une mention.
    assert "entrée standard : ‹ mot de passe que vous saisissez" in texte


def test_les_lectures_d_apercu_ont_un_delai_court():
    assert 0 < ap.DELAI_LECTURE_APERCU < 60
