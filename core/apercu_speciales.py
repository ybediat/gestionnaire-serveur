"""core/apercu_speciales.py — Aperçu des commandes des étapes « spéciales »
sensibles, pour la fenêtre de confirmation des parcours.

Pourquoi ce fichier (31/12/2026) : une étape `speciale` n'a pas de commandes
écrites dans sa fiche ; un bout de code les fabrique pendant l'exécution, parce
qu'il doit faire passer une valeur d'un serveur à l'autre (clé publique,
identité SSH, mot de passe tiré au sort). La fenêtre « Vérifiez la commande »
n'avait donc rien à montrer, et affirmait même « aucune commande envoyée au
serveur » — ce qui était faux.

Ici, chaque étape spéciale SENSIBLE a un fabricant d'aperçu (`APERCUS`, clé =
`action_id`), qui liste dans l'ordre les commandes que l'action enverra, sur
quel serveur, et ce qui passera par l'entrée standard. Les commandes sont
construites par les MÊMES fonctions `build_*` que l'action : une commande
modifiée là-bas l'est aussi dans l'aperçu.

Règles :
- jamais de secret dans un aperçu : un mot de passe est remplacé par une
  mention « ‹ … › » qui dit ce qu'il est et par où il passe ;
- une valeur lue sur un serveur pendant l'étape (clé publique, réglages) est
  lue AVANT la fenêtre par la page (lecture seule, sans sudo) et passée ici ;
  si la lecture a échoué, l'aperçu le dit et s'arrête là où l'étape s'arrêtera ;
- un embranchement (coffre déjà là ou non…) est annoncé par un commentaire
  « Si … » au-dessus des commandes qu'il concerne.

Le test `tests/test_apercu_speciales.py` refuse toute étape spéciale sensible
d'un parcours qui n'aurait pas d'aperçu ici.

Module sans Qt.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass

from core import coffre_installation as ci
from core import coffre_restic as cr
from core import coffre_scripts as cs
from core.backup_distant import (
    CMD_LIRE_CLES_HOTE,
    build_ecrire_known_hosts_cmd,
    construire_script_compte_distant,
)

# Clé publique ed25519 d'exemple (32 octets nuls), syntaxiquement valide :
# aperçu du mode simulation et tests. N'ouvre rien, n'est écrite nulle part.
CLE_EXEMPLE_ED25519 = "ssh-ed25519 " + base64.b64encode(
    b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(32)).decode()

# Délai (s) des lectures faites avant la fenêtre : court, pour qu'une
# connexion qui flanche ne laisse pas attendre une minute sans rien voir (le
# défaut de `run_async` est 60 s). Échue, la lecture donne l'aperçu « l'étape
# s'arrêtera… », sans rien bloquer.
DELAI_LECTURE_APERCU = 15

# Mention ajoutée en tête d'un aperçu du mode simulation.
NOTE_SIMULATION = ("Mode simulation : valeurs d'exemple, rien ne sera envoyé "
                   "à un serveur.")

# Libellés des deux serveurs, en tête de chaque groupe de commandes.
PRINCIPAL = "principal"
SECOND = "second"
SERVEUR = "serveur"          # parcours à un seul serveur
_TITRES_CIBLES = {
    PRINCIPAL: "Sur le serveur principal",
    SECOND: "Sur le second serveur",
    SERVEUR: "Sur le serveur",
}


@dataclass(frozen=True)
class Envoi:
    """Une commande de l'aperçu.

    `entree` : ce qui passe par l'entrée standard, décrit en clair (jamais la
    valeur d'un secret). `si` : condition d'un embranchement, "" si la
    commande est toujours envoyée."""

    cible: str
    commande: str
    entree: str = ""
    si: str = ""


def formater(envois: list[Envoi], notes: tuple[str, ...] = ()) -> str:
    """Texte de la zone de commande : groupes « Sur le … serveur », conditions
    et entrées standard en commentaires `#`, commandes telles quelles."""
    lignes: list[str] = [f"# {note}" for note in notes]
    if any(e.commande.lstrip().startswith("sudo ") for e in envois):
        lignes.append("# Le mot de passe sudo, s'il est demandé, passe par l'entrée "
                      "standard : il n'apparaît jamais dans une commande.")
    cible_courante = None
    for envoi in envois:
        if envoi.cible != cible_courante:
            if lignes:
                lignes.append("")
            lignes.append(f"# ── {_TITRES_CIBLES.get(envoi.cible, envoi.cible)} ──")
            cible_courante = envoi.cible
        if envoi.si:
            lignes.append(f"# Si {envoi.si} :")
        lignes.append(envoi.commande)
        if envoi.entree:
            lignes.append(f"#   entrée standard : ‹ {envoi.entree} ›")
    return "\n".join(lignes)


def _lire_reglages() -> Envoi:
    return Envoi(PRINCIPAL, cr.build_lire_fichier_cmd(ci.FICHIER_REGLAGES))


def _sans_reglages() -> str:
    """Réglages du coffre illisibles : l'étape s'arrêtera aussitôt."""
    return formater(
        [_lire_reglages()],
        ("Réglages du coffre introuvables sur le serveur principal : l'étape "
         "s'arrêtera après cette lecture, sans rien modifier. Rejouez d'abord "
         "« Choisir le second serveur ».",),
    )


# ============================================================================
#                         COFFRE HORS-SITE (8 étapes)
# ============================================================================
def apercu_recepteur(reglages: ci.ReglagesCoffre | None) -> str:
    """« Installer le récepteur » (`ActionsCoffre.installer_recepteur`)."""
    if reglages is None:
        return _sans_reglages()
    d = reglages.dossier_second
    return formater([
        _lire_reglages(),
        Envoi(SECOND, ci.build_preparer_recepteur_cmd(d)),
        Envoi(SECOND, ci.build_compte_rest_cmd(d),
              entree="mot de passe du récepteur, tiré au sort par l'application"),
        Envoi(SECOND, ci.build_demarrer_recepteur_cmd(d)),
        Envoi(PRINCIPAL, cr.build_ecrire_fichier_cmd(cr.FICHIER_ACCES),
              entree="adresse du récepteur et ce même mot de passe"),
    ])


def apercu_compte_tunnel(cle_publique: str | None) -> str:
    """« Créer le compte du tunnel » (`ActionsCoffre.installer_compte`).
    `cle_publique` : partie publique de la clé du tunnel, lue sur le principal
    (None ou invalide : l'étape s'arrêtera après la lecture)."""
    lecture = Envoi(PRINCIPAL, ci.build_lire_cle_tunnel_cmd())
    try:
        compte = ci.build_compte_tunnel_cmd(cle_publique or "")
    except ValueError:
        return formater(
            [lecture],
            ("Clé du tunnel introuvable sur le serveur principal : l'étape "
             "s'arrêtera après cette lecture, sans rien modifier. Rejouez d'abord "
             "« Générer la clé du tunnel ».",),
        )
    return formater([
        lecture,
        Envoi(SECOND, compte),
        Envoi(SECOND, CMD_LIRE_CLES_HOTE),
        Envoi(PRINCIPAL, cr.build_ecrire_fichier_cmd(cr.FICHIER_KNOWN_HOSTS),
              entree="identité SSH du second serveur, lue juste avant"),
    ])


def apercu_depot(reglages: ci.ReglagesCoffre | None) -> str:
    """« Créer le dépôt chiffré » (`ActionsCoffre.creer_depot`)."""
    if reglages is None:
        return _sans_reglages()
    d = reglages.dossier_second
    cible = reglages.cible
    return formater(
        [
            _lire_reglages(),
            Envoi(PRINCIPAL, ci.build_mdp_present_cmd()),
            Envoi(PRINCIPAL, ci.build_relire_mdp_cmd(),
                  si="le mot de passe du dépôt est déjà sur le principal (il est conservé)"),
            Envoi(SECOND, ci.build_depot_second_existe_cmd(d, cible.depot)),
            Envoi(PRINCIPAL, ci.build_verifier_depot_cmd(cible),
                  si="le coffre existe déjà et le principal a un mot de passe : on vérifie "
                     "qu'il l'ouvre"),
            Envoi(PRINCIPAL, cr.build_ecrire_fichier_cmd(cr.FICHIER_MDP_DEPOT),
                  entree="nouveau mot de passe du dépôt, tiré au sort",
                  si="ni coffre ni mot de passe : premier passage"),
            Envoi(SECOND, ci.build_ecrire_mdp_second_cmd(d),
                  entree="mot de passe du dépôt (pour le nettoyage du second serveur)"),
            Envoi(PRINCIPAL, ci.build_init_depot_cmd(cible)),
            Envoi(PRINCIPAL, ci.build_mdp_recopie_cmd(),
                  entree="date à laquelle vous cochez « Je l'ai rangé en lieu sûr »"),
        ] + _envois_rebrancher(reglages),
        ("Si le coffre existe déjà sans mot de passe qui l'ouvre ici, les "
         "commandes de la fin de la liste (à partir de « Si le coffre existe déjà "
         "sans mot de passe… ») remplacent les écritures du premier passage : le "
         "second serveur n'est alors pas touché.",),
    )


# Condition du chemin « rebrancher » de `ActionsCoffre._rebrancher` (relecture
# du 31/12/2026 : ses commandes n'étaient résumées que par une note).
_SI_REBRANCHER = ("le coffre existe déjà sans mot de passe qui l'ouvre ici (principal "
                  "reconstruit) : vous saisissez son mot de passe")


def _envois_rebrancher(reglages: ci.ReglagesCoffre) -> list[Envoi]:
    """Commandes de `_rebrancher`, `_rebrancher_fin` et `_retrouver_liste`."""
    return [
        Envoi(PRINCIPAL, ci.build_ecrire_mdp_essai_cmd(),
              entree="mot de passe que vous saisissez, posé à l'essai à côté du fichier définitif",
              si=_SI_REBRANCHER),
        Envoi(PRINCIPAL, ci.build_verifier_depot_cmd(reglages.cible, essai=True),
              si="ce mot de passe d'essai est posé : on vérifie qu'il ouvre le coffre "
                 "(rangé à sa place définitive s'il l'ouvre, retiré sinon)"),
        Envoi(PRINCIPAL, ci.build_mdp_recopie_cmd(),
              entree="date du jour (le mot de passe vient de votre lieu sûr)",
              si="il ouvre le coffre"),
        Envoi(PRINCIPAL, cr.build_lire_fichier_cmd(cr.FICHIER_ELEMENTS),
              si="il ouvre le coffre : on relit la liste des applications"),
        Envoi(PRINCIPAL, cr.build_ecrire_fichier_cmd(cr.FICHIER_ELEMENTS),
              entree="liste des applications retrouvée dans le coffre",
              si="vous acceptez de la remettre (une fenêtre de confirmation de plus)"),
    ]


def rappeler(rappel, fabriquer) -> None:
    """Appelle `rappel(fabriquer())`, ou `rappel(None)` si la fabrication de
    l'aperçu échoue (fichier illisible, réglage abîmé, sortie inattendue).

    Sans ce garde-fou, une exception laissait la page attendre un aperçu qui
    ne venait jamais : plus aucune fenêtre de confirmation ne s'ouvrait pour
    le parcours (relecture du 31/12/2026). Avec `None`, la fenêtre s'ouvre
    quand même et dit que les commandes se liront pendant l'exécution.
    L'exception éventuelle de `rappel` lui-même n'est PAS avalée."""
    try:
        texte = fabriquer()
    except Exception:  # noqa: BLE001 — aperçu impossible : la fenêtre le dit
        texte = None
    rappel(texte)


def apercu_nettoyage(reglages: ci.ReglagesCoffre | None) -> str:
    """« Installer le nettoyage sur le second serveur »
    (`ActionsCoffre.installer_nettoyage`)."""
    if reglages is None:
        return _sans_reglages()
    return formater([
        _lire_reglages(),
        Envoi(SECOND, ci.build_installer_nettoyage_cmd(reglages)),
    ])


def _envois_installer_envoi() -> list[Envoi]:
    """Commandes de `ci.installer_envoi`, partagées par « Installer l'envoi de
    nuit » et « Brancher l'alerte Uptime Kuma »."""
    return [
        Envoi(PRINCIPAL, cr.build_lire_fichier_cmd(cr.FICHIER_ELEMENTS)),
        Envoi(PRINCIPAL, 'printf %s "$HOME"'),
        Envoi(PRINCIPAL, cr.build_ecrire_fichier_cmd(cs.SCRIPT_ENVOI),
              entree="script de nuit, régénéré d'après la liste des applications "
                     "et les réglages du coffre"),
        Envoi(PRINCIPAL, f"chmod 700 {cr._shell(cr.chemin(cs.SCRIPT_ENVOI))}"),
        Envoi(PRINCIPAL, "crontab -l"),
        Envoi(PRINCIPAL, "crontab -",
              entree="votre crontab actuelle, avec la ligne du coffre posée entre "
                     "ses marqueurs (les autres tâches sont gardées)"),
    ]


def apercu_envoi(reglages: ci.ReglagesCoffre | None) -> str:
    """« Installer l'envoi de nuit » (`ci.installer_envoi`)."""
    if reglages is None:
        return _sans_reglages()
    return formater([_lire_reglages()] + _envois_installer_envoi())


def apercu_reglages() -> str:
    """« Choisir le second serveur » (`ActionsCoffre.choisir_reglages`). Les
    valeurs sont choisies dans les fenêtres qui suivent la confirmation : elles
    passent par l'entrée standard, la commande ne change pas."""
    return formater([
        _lire_reglages(),
        Envoi(PRINCIPAL, cr.build_preparer_dossier_cmd()),
        Envoi(PRINCIPAL, cr.build_ecrire_fichier_cmd(ci.FICHIER_REGLAGES),
              entree="réglages du coffre : adresse, port et dossier que vous allez "
                     "choisir dans les fenêtres suivantes (aucun secret)"),
    ], ("Rien n'est écrit si vous annulez l'une des fenêtres de choix.",))


def apercu_tester(reglages: ci.ReglagesCoffre | None) -> str:
    """« Tester le coffre » (`ActionsCoffre.tester`) : une version d'essai
    est envoyée et reste au coffre (sa suppression doit être refusée)."""
    if reglages is None:
        return _sans_reglages()
    return formater([
        _lire_reglages(),
        Envoi(PRINCIPAL, ci.build_test_liaison_cmd(reglages.cible)),
    ], ("La version d'essai (la date du jour) reste au coffre : la tentative de "
        "suppression doit justement être refusée par le second serveur.",))


def apercu_kuma(reglages: ci.ReglagesCoffre | None) -> str:
    """« Brancher l'alerte Uptime Kuma » (`ActionsCoffre.brancher_kuma`)."""
    if reglages is None:
        return _sans_reglages()
    return formater([
        _lire_reglages(),
        Envoi(PRINCIPAL, cr.build_ecrire_fichier_cmd(ci.FICHIER_REGLAGES),
              entree="réglages du coffre, avec l'adresse « Push » que vous allez saisir"),
    ] + _envois_installer_envoi(),
        ("Rien n'est écrit si vous annulez la fenêtre de saisie.",))


# ============================================================================
#                COPIE HORS-SITE (rsync) : COMPTE RESTREINT
# ============================================================================
def apercu_compte_backup_distant(chemin_cle: str, cle_ligne: str | None,
                                 chemin_cle_resolu: str | None, compte: str,
                                 dossier: str, jours: int) -> str:
    """« Créer le compte restreint sur le second serveur »
    (`InstallationPage._action_installer_compte_backup_distant`).

    `cle_ligne` : `<type> <blob> backup-distant`, faite de la clé publique lue
    sur le principal ; `chemin_cle_resolu` : sortie de `readlink -f`. L'un ou
    l'autre absent : l'étape s'arrêtera après les lectures."""
    lectures = [
        Envoi(PRINCIPAL, f"cat {chemin_cle}.pub"),
        Envoi(PRINCIPAL, f"readlink -f {chemin_cle}"),
    ]
    if not cle_ligne or not chemin_cle_resolu:
        return formater(
            lectures,
            ("Clé de sauvegarde introuvable sur le serveur principal : l'étape "
             "s'arrêtera après ces lectures, sans rien modifier. Rejouez d'abord "
             "l'étape qui crée cette clé.",),
        )
    return formater(lectures + [
        Envoi(SECOND, construire_script_compte_distant(compte, dossier, cle_ligne, jours)),
        Envoi(SECOND, CMD_LIRE_CLES_HOTE),
        Envoi(PRINCIPAL, build_ecrire_known_hosts_cmd(chemin_cle_resolu),
              entree="identité SSH du second serveur, lue juste avant"),
    ])


# ============================================================================
#                              REGISTRES
# ============================================================================
# Étapes du coffre (`modules/coffre_parcours.ActionsCoffre.apercus`) :
# action_id → fabricant qui ne demande que les réglages relus sur le principal.
APERCUS = {
    "installer_recepteur_coffre": apercu_recepteur,
    "creer_depot_coffre": apercu_depot,
    "installer_nettoyage_coffre": apercu_nettoyage,
    "installer_envoi_coffre": apercu_envoi,
    "tester_coffre": apercu_tester,
    "brancher_kuma_coffre": apercu_kuma,
}
APERCUS_AVEC_REGLAGES = tuple(APERCUS)

# Les autres étapes du coffre, à fabricant propre.
APERCUS_COFFRE = APERCUS_AVEC_REGLAGES + ("installer_compte_coffre", "choisir_reglages_coffre")

# Étapes de la page Installation : action_id → nom de la méthode de
# `InstallationPage` qui fournit l'aperçu (`fournisseur(etape, rappel)`). Le
# registre des aperçus de la page est construit d'après cette table.
APERCUS_PAGE = {
    "installer_compte_backup_distant": "_apercu_compte_backup_distant",
    "verifier_liaison_backup_distant": "_apercu_verifier_liaison_backup_distant",
    "installer_cle_ssh": "_apercu_installer_cle_ssh",
    "poser_cle_dropbear": "_apercu_poser_cle_dropbear",
    "installer_cle_tunnel": "_apercu_installer_cle_tunnel",
    "autoriser_cle_replica": "_apercu_autoriser_cle_replica",
    "generer_moniteurs_kuma": "_apercu_generer_moniteurs_kuma",
}

ACTIONS_AVEC_APERCU = frozenset(APERCUS_COFFRE) | frozenset(APERCUS_PAGE)

# Étapes spéciales qui n'ÉCRIVENT RIEN sur un serveur : elles n'ont pas besoin
# de la fenêtre de confirmation (relevé du 31/12/2026). Une action ajoutée ici
# doit le mériter : le test refuse toute étape spéciale qui n'est ni sensible
# ni dans cette table.
ACTIONS_SANS_ECRITURE_SERVEUR = {
    "demo_locale": "message de démonstration",
    "declarer_backup_dockge": "réglage de ce PC (sources de sauvegarde)",
    "declarer_backup_uptime_kuma": "réglage de ce PC (sources de sauvegarde)",
    "declarer_backup_sftpgo": "réglage de ce PC (sources de sauvegarde)",
    "declarer_backup_sftp": "réglage de ce PC (sources de sauvegarde)",
    "declarer_backup_npm": "réglage de ce PC (sources de sauvegarde)",
    "declarer_backup_postgres_metier": "réglage de ce PC (sources de sauvegarde)",
    "declarer_backup_nextcloud": "réglage de ce PC (sources de sauvegarde)",
    "declarer_backup_opencloud": "réglage de ce PC (sources de sauvegarde)",
    "choisir_dossier_backup_distant": "réglage de ce PC",
    "choisir_retention_backup_distant": "réglage de ce PC",
    "choisir_adresse_backup_distant": "réglage de ce PC",
    "activer_backup_distant": "réglage de ce PC",
    "brancher_appli": "réglages de connexion de ce PC, puis connexion",
    "reconnecter_appli": "nouvelle connexion, sans commande",
    "verifier_protection_authelia": "lectures seules (portail, requêtes anonymes)",
}

# Étapes qui écrivent mais montrent DÉJÀ leur propre fenêtre de confirmation,
# avec la commande, après leur formulaire : une seconde fenêtre ferait doublon.
ACTIONS_CONFIRMEES_PAR_ELLES_MEMES = {
    "installer_pangolin": "formulaire puis confirm_action avec la commande",
    "installer_authelia": "formulaire puis confirm_action avec la commande",
}
