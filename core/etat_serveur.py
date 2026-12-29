"""core/etat_serveur.py — état du serveur rangé SUR le serveur, logique sans Qt.

Pourquoi (14/12/2026). Jusqu'ici, tout ce que l'appli savait d'un serveur
vivait dans le profil de CE PC. Deux PC voyaient donc deux vérités, et un
réglage périmé restait affiché sans fin (cas réel : une « copie hors-site
prévue » alors que la clé d'envoi n'existait plus sur le serveur).

Règle de tri, une seule colonne par réglage (un test le vérifie) :

* **reste sur le PC** (`CLES_PC`) : ce qu'il faut pour se connecter, les
  chemins de clés de ce PC, les préférences liées au coffre, les seuils
  d'alerte. Aucun secret ne quitte jamais le PC ;
* **déduit du serveur** (`CLES_DEDUITES`) : relu à chaque connexion dans la
  réalité (clé d'envoi présente, crontab, dropbear) — jamais stocké ;
* **rangé sur le serveur** (`CLES_SERVEUR` + `FICHIERS_SERVEUR`) : choix et
  état d'installation que rien ne trahit. Fichier JSON en clair (lisible pour
  dépanner à la main), droits 600, dans le dossier du compte SSH :
  `~/.config/gestionnaire-serveur/etat.json`.

Le profil local garde une COPIE de ces valeurs (les pages les lisent sans
attendre le réseau) ; le contrôleur `ui/etat_serveur_controleur.py` la remplace
par le contenu du serveur à chaque connexion, et renvoie toute modification.

Confiance : un fichier lu sur le serveur est une donnée externe. Chaque valeur
est contrôlée (`valider_reglages`) avant d'entrer dans le profil ; une valeur
refusée est ignorée et signalée, jamais utilisée.

Écritures concurrentes (deux PC) : le fichier porte une `revision`. L'écriture
n'a lieu que si la révision sur le serveur est encore celle qu'on a lue
(`build_ecrire_cmd`), sinon le contrôleur relit le serveur.

Modifications pas encore envoyées (relecture du 14/12/2026) : le PC garde une
« base », copie de ce que le serveur portait à la dernière synchronisation
réussie. À la lecture suivante, une valeur que CE PC a changée depuis la base
l'emporte sur le serveur (`fusionner_trois`, choix de Yannis) : un réglage fait
hors connexion, pendant une lecture ratée ou juste avant de fermer l'appli
n'est plus écrasé en silence.
"""
from __future__ import annotations

import json
import re
import secrets
import shlex
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from core import chemins_serveur
from core import etat_parcours
from core.fichiers_proteges import est_enveloppe
from core.profils import CHAMPS_OUBLIES, PROFIL_DEFAULTS

# ============================================================================
#                              EMPLACEMENT
# ============================================================================
# Dans le dossier du compte SSH : lisible et modifiable SANS sudo (une lecture
# automatique ne demande jamais rien). Choix de Yannis du 14/12/2026.
DOSSIER_SERVEUR = ".config/gestionnaire-serveur"
FICHIER_SERVEUR = "etat.json"
FORMAT = 1

# Marqueurs des scripts : reconnus par le mode simulation et par l'analyse.
MARQUEUR_LECTURE = "gs-etat-serveur-lecture"
MARQUEUR_ECRITURE = "gs-etat-serveur-ecriture"
_SEPARATEUR = "--- etat "
# Code de sortie du script d'écriture quand un autre PC a écrit entre-temps.
CODE_CONFLIT = 3

# ============================================================================
#                          RÉPARTITION DES CLÉS
# ============================================================================
# Rangées sur le serveur : ce qu'un autre PC doit voir pareil.
CLES_SERVEUR: tuple[str, ...] = (
    # Organisation des dossiers et noms des conteneurs du serveur.
    "stacks_dir", "backup_dir", "transport_dir",
    "nextcloud_container", "postgres_container",
    # Images de la stack de test de restauration (vide = détectée).
    "restore_pg_image", "restore_maria_image", "restore_mongo_image",
    "restore_redis_image", "restore_influx_image",
    # Cartes masquées pour CE serveur (machine sans APT, virtuelle…).
    "apt_check_enabled", "fwupd_check_enabled", "smart_check_enabled",
    # Disque de sauvegarde et disques de données.
    "backup_target", "backup_target_chiffre", "backup_target_source",
    "crypt_mount", "crypt_mapper", "crypt_luks_uuid",
    "disques_donnees_chiffres",
    # Applications écartées de la page Sauvegardes (« Pas besoin »).
    "sauvegarde_ignorees",
    # Script de sauvegarde dont les réglages sont partis (commun aux PC).
    "programme_reference", "programme_non_reprises",
    # Médiathèque, et déplacement en cours (un autre PC doit le savoir).
    "mediatheque_dir", "mediatheque_deplacement",
    # Horaire voulu des sauvegardes automatiques (la crontab dit s'il est posé).
    "auto_backup_days", "auto_backup_hour", "auto_backup_minute",
    # Cible de la copie hors-site (la clé d'envoi dit si elle est en place).
    "backup_remote_host", "backup_remote_port", "backup_remote_user",
    "backup_remote_dir", "backup_remote_key_path", "backup_remote_retention_jours",
    "backup_remote_retention_posee",
    # Moniteur Push d'Uptime Kuma et choix faits dans les parcours.
    "kuma_push_url", "voies_parcours",
    # État des parcours, étape par étape (24/12/2026, `core/etat_parcours.py`).
    "etat_parcours",
    "install_domaine", "install_apps_data_external", "install_apps_data_root",
)

# Relues dans la réalité du serveur, jamais stockées :
# - backup_remote_enabled : clé d'envoi + known_hosts dédiés présents (ici) ;
# - auto_backup_enabled : crontab (page Sauvegardes → Planning, déjà en place) ;
# - dropbear_port : config de dropbear-initramfs (Tableau de bord, déjà en place).
CLES_DEDUITES: tuple[str, ...] = (
    "backup_remote_enabled", "auto_backup_enabled", "dropbear_port",
)

# Restent sur le PC.
CLES_PC: tuple[str, ...] = (
    "host", "alt_host", "port", "alt_port", "user", "key_path",
    "remember_ssh_password", "ask_sudo_on_connect", "remember_disk_passphrase",
    "apt_index_warn_hours", "fwupd_metadata_warn_days", "restore_test_keep",
    "install_host", "install_port", "install_user", "install_key_path",
    "install_second_host", "install_second_port", "install_second_user",
    "install_second_key_path",
    # Carte « Reprendre » de la bibliothèque des parcours : propre à ce PC.
    "parcours_reprise",
    "dropbear_host", "dropbear_user", "dropbear_key_path",
    # Identifiant du serveur tel que ce PC l'a vu en dernier, et celui noté
    # par « Oublier ce serveur ».
    "id_serveur", "oubli_id_serveur",
)

# Fichiers du dossier du profil rangés sur le serveur (nom de section → nom de
# fichier local). L'historique (`evenements.json`) reste sur chaque PC, et le
# cache des courbes (`glances_historique.json`) aussi.
# Une section vaut `null` quand le fichier n'existe pas sur le PC : ainsi un
# fichier retiré (« Repartir de zéro ») l'est aussi sur les autres PC, au lieu
# d'être recomplété par leur ancienne copie.
FICHIERS_SERVEUR: dict[str, str] = {
    "backup_sources": "backup_sources.json",
    "pg_accounts": "pg_accounts.json",
    "services": "services.json",
    "audit": "audit.json",
}


# ============================================================================
#                              CHEMINS SHELL
# ============================================================================
def _chemin_dossier_shell() -> str:
    return f'"$HOME"/{DOSSIER_SERVEUR}'


def _chemin_fichier_shell() -> str:
    return f'"$HOME"/{DOSSIER_SERVEUR}/{FICHIER_SERVEUR}'


def _chemin_distant_shell(chemin: str) -> str:
    """Chemin cité, `~/` développé par le shell distant (comme backup_distant)."""
    chemin = str(chemin or "")
    if chemin.startswith("~/"):
        return '"$HOME"/' + shlex.quote(chemin[2:])
    return shlex.quote(chemin)


# ============================================================================
#                                LECTURE
# ============================================================================
def build_lire_cmd(cle_distante: str) -> str:
    """Lit l'état rangé sur le serveur ET la présence de la clé d'envoi.

    Une seule commande, sans sudo, à chaque connexion. La sortie :

        cle_distante=oui|non
        --- etat present      (suivi du fichier)   ou   --- etat absent

    `cle_distante` : clé privée ET known_hosts dédié (même dossier) non vides ;
    sans l'un des deux, aucun envoi ne peut réussir.
    """
    cle = _chemin_distant_shell(cle_distante)
    dossier_cle = cle_distante.rsplit("/", 1)[0] if "/" in cle_distante else "."
    known = _chemin_distant_shell(f"{dossier_cle}/known_hosts")
    script = (
        f": {MARQUEUR_LECTURE}\n"
        f"f={_chemin_fichier_shell()}\n"
        f"if test -s {cle} && test -s {known}; then echo cle_distante=oui; "
        "else echo cle_distante=non; fi\n"
        f'if [ -f "$f" ]; then echo "{_SEPARATEUR}present"; cat -- "$f"; '
        f'else echo "{_SEPARATEUR}absent"; fi\n'
    )
    return f"sh -c {shlex.quote(script)}"


@dataclass
class Lecture:
    """Résultat analysé de `build_lire_cmd`."""
    cle_distante: bool = False
    present: bool = False
    # Contenu valide : None si absent ou illisible.
    contenu: dict | None = None
    # Fichier présent mais illisible (JSON cassé, format inconnu).
    illisible: bool = False


def analyser_lecture(sortie: str | None) -> Lecture | None:
    """None si la sortie ne ressemble pas à notre script (erreur, coupure) :
    on ne prend alors AUCUNE décision (surtout pas « fichier absent »)."""
    texte = str(sortie or "")
    lignes = texte.split("\n")
    lecture = Lecture()
    vu_cle = False
    for index, ligne in enumerate(lignes):
        propre = ligne.strip()
        if propre.startswith("cle_distante="):
            lecture.cle_distante = propre.split("=", 1)[1].strip().casefold() == "oui"
            vu_cle = True
        elif propre == f"{_SEPARATEUR}absent":
            return lecture if vu_cle else None
        elif propre == f"{_SEPARATEUR}present":
            if not vu_cle:
                return None
            lecture.present = True
            brut = "\n".join(lignes[index + 1:])
            try:
                donnees = json.loads(brut)
            except ValueError:
                lecture.illisible = True
                return lecture
            if not isinstance(donnees, dict) or donnees.get("format") != FORMAT:
                lecture.illisible = True
                return lecture
            lecture.contenu = donnees
            return lecture
    return None


def revision(contenu: dict | None) -> int:
    """Révision d'un contenu lu (0 si absent ou invalide)."""
    if not isinstance(contenu, dict):
        return 0
    valeur = contenu.get("revision")
    if isinstance(valeur, bool) or not isinstance(valeur, int) or valeur < 0:
        return 0
    return valeur


def identifiant(contenu: dict | None) -> str:
    """Identifiant du serveur porté par le fichier ("" si absent ou invalide)."""
    if not isinstance(contenu, dict):
        return ""
    valeur = contenu.get("id")
    if isinstance(valeur, str) and re.fullmatch(r"[0-9a-f]{8,64}", valeur):
        return valeur
    return ""


def nouvel_identifiant() -> str:
    """Tiré au sort à la première écriture : un serveur recréé n'a plus le sien."""
    return secrets.token_hex(8)


# ============================================================================
#                          CONTRÔLE DES VALEURS LUES
# ============================================================================
_CLES_CHEMIN = {
    "stacks_dir", "backup_dir", "transport_dir", "crypt_mount",
    "mediatheque_dir", "backup_remote_dir", "backup_remote_key_path",
    "install_apps_data_root", "backup_target_source",
}
_CLES_PORT = {"backup_remote_port"}
_CLES_CONTENEUR = {"nextcloud_container", "postgres_container"}
_CLES_IMAGE = {
    "restore_pg_image", "restore_maria_image", "restore_mongo_image",
    "restore_redis_image", "restore_influx_image",
}
_BORNES = {
    "auto_backup_hour": (0, 23),
    "auto_backup_minute": (0, 59),
    "backup_remote_retention_jours": (1, 3650),
    "backup_remote_retention_posee": (0, 3650),
}
_RE_CONTENEUR = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_RE_IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:@-]{0,254}")
_RE_MAPPER = re.compile(r"[A-Za-z0-9_-]{1,64}")
_RE_IDENTIFIANT = re.compile(r"[A-Za-z0-9_.:-]{0,128}")
_RE_HOTE = re.compile(r"[A-Za-z0-9.:_-]{1,253}")
_RE_JOURS = re.compile(r"[0-6](,[0-6]){0,6}")
# Chemins (relecture du 14/12/2026) : liste blanche stricte, SANS espace. Ces
# chemins sont substitués tels quels dans des commandes `sudo` (jetons des
# parcours) : un `'`, un `;` ou un `$(` venus du fichier du serveur
# s'exécuteraient en root. La liste vit désormais dans core/chemins_serveur.py
# (règle unique du 22/12/2026), partagée avec la fenêtre Réglages.
# URL Push de Kuma : mêmes raisons (elle finit dans le script de sauvegarde).
_RE_URL_PUSH = re.compile(r"https?://[A-Za-z0-9._~:/@%+-]+")
# Contenu des fichiers rangés : bornes larges (une commande de bouton peut être
# longue), mais bornées.
_TEXTE_MAX = 65536
_ELEMENTS_MAX = 5000
_PROFONDEUR_MAX = 10


def _texte_sain(valeur: str, longueur: int = 512) -> bool:
    """Ni caractère de contrôle (saut de ligne compris), ni texte démesuré."""
    if len(valeur) > longueur:
        return False
    return not any(unicodedata.category(c) == "Cc" for c in valeur)


def chemin_serveur_valide(valeur: str) -> bool:
    """Chemin absolu fait seulement de `A-Z a-z 0-9 . _ / + @ -`, sans `..` ni
    la racine seule : le socle de `core.chemins_serveur`, sans règle d'usage.

    Sert au contrôle du fichier d'état : un chemin déjà enregistré y est relu
    tel quel. La saisie (Réglages, parcours) passe par `chemins_serveur.controler`,
    plus stricte (dossiers système, dossiers trop larges).
    """
    return chemins_serveur.syntaxe_valide(valeur)


def _chemin_sain(valeur: str) -> bool:
    return valeur == "" or chemin_serveur_valide(valeur)


def _json_sain(valeur: Any, profondeur: int = 0) -> bool:
    """Dict/list/str/nombre/bool/None seulement, profondeur bornée."""
    if profondeur > _PROFONDEUR_MAX:
        return False
    if valeur is None or isinstance(valeur, (bool, int, float)):
        return True
    if isinstance(valeur, str):
        return _texte_sain(valeur, _TEXTE_MAX)
    if isinstance(valeur, list):
        return len(valeur) <= _ELEMENTS_MAX and all(
            _json_sain(v, profondeur + 1) for v in valeur)
    if isinstance(valeur, dict):
        return len(valeur) <= _ELEMENTS_MAX and all(
            isinstance(k, str) and _texte_sain(k, 256) and _json_sain(v, profondeur + 1)
            for k, v in valeur.items()
        )
    return False


def valeur_acceptable(cle: str, valeur: Any) -> bool:
    """La valeur lue sur le serveur peut-elle entrer dans le profil ?"""
    defaut = PROFIL_DEFAULTS.get(cle)
    if cle not in CLES_SERVEUR:
        return False
    # Même type que le défaut (un booléen n'est jamais un entier ici).
    if isinstance(defaut, bool):
        return isinstance(valeur, bool)
    if isinstance(defaut, int):
        if isinstance(valeur, bool) or not isinstance(valeur, int):
            return False
        if cle in _CLES_PORT:
            return 1 <= valeur <= 65535
        bas, haut = _BORNES.get(cle, (0, 10**9))
        return bas <= valeur <= haut
    if isinstance(defaut, dict):
        if not isinstance(valeur, dict) or not _json_sain(valeur):
            return False
        if cle == etat_parcours.CLE:
            return etat_parcours.valide(valeur)
        if cle == "voies_parcours":
            return all(isinstance(v, str) for v in valeur.values())
        return True
    if isinstance(defaut, list):
        return (isinstance(valeur, list) and _json_sain(valeur)
                and all(isinstance(v, str) and _RE_IDENTIFIANT.fullmatch(v) for v in valeur))
    if not isinstance(valeur, str) or not _texte_sain(valeur):
        return False
    if cle in _CLES_CHEMIN:
        return _chemin_sain(valeur)
    if cle in _CLES_CONTENEUR:
        return bool(_RE_CONTENEUR.fullmatch(valeur))
    if cle in _CLES_IMAGE:
        return valeur == "" or bool(_RE_IMAGE.fullmatch(valeur))
    if cle == "crypt_mapper":
        return bool(_RE_MAPPER.fullmatch(valeur))
    if cle == "crypt_luks_uuid":
        return bool(_RE_IDENTIFIANT.fullmatch(valeur))
    if cle == "backup_remote_host":
        return valeur == "" or bool(_RE_HOTE.fullmatch(valeur))
    if cle == "backup_remote_user":
        return bool(re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", valeur))
    if cle == "backup_target":
        return valeur in ("interne", "disque_externe")
    if cle == "programme_reference":
        return bool(re.fullmatch(r"([0-9a-f]{64})?", valeur))
    if cle == "auto_backup_days":
        return bool(_RE_JOURS.fullmatch(valeur))
    if cle == "kuma_push_url":
        return valeur == "" or bool(_RE_URL_PUSH.fullmatch(valeur))
    if cle == "install_domaine":
        return valeur == "" or bool(re.fullmatch(r"[A-Za-z0-9.-]{1,253}", valeur))
    return True


def valider_reglages(brut: Any) -> tuple[dict, list[str]]:
    """(réglages acceptés, clés refusées). Une clé inconnue est ignorée sans bruit
    (fichier écrit par une version plus récente)."""
    acceptes: dict[str, Any] = {}
    refusees: list[str] = []
    if not isinstance(brut, dict):
        return acceptes, refusees
    for cle, valeur in brut.items():
        if cle not in CLES_SERVEUR:
            continue
        if valeur_acceptable(cle, valeur):
            acceptes[cle] = valeur
        else:
            refusees.append(cle)
    return acceptes, sorted(refusees)


def valider_fichiers(brut: Any) -> tuple[dict, list[str]]:
    """(sections acceptées, sections refusées). Le contenu fin est relu ensuite
    par chaque module, avec ses propres contrôles tolérants."""
    acceptes: dict[str, Any] = {}
    refusees: list[str] = []
    if not isinstance(brut, dict):
        return acceptes, refusees
    for nom, valeur in brut.items():
        if nom not in FICHIERS_SERVEUR:
            continue
        # Une enveloppe chiffrée n'a rien à faire sur le serveur : seul le PC
        # qui l'a écrite saurait l'ouvrir. `None` = fichier retiré.
        if valeur is None or (isinstance(valeur, (dict, list))
                              and not est_enveloppe(valeur) and _json_sain(valeur)):
            acceptes[nom] = valeur
        else:
            refusees.append(nom)
    return acceptes, sorted(refusees)


# ============================================================================
#                              FUSION
# ============================================================================
@dataclass
class Instantane:
    """Ce que le PC sait et que le serveur doit porter."""
    reglages: dict = field(default_factory=dict)
    fichiers: dict = field(default_factory=dict)

    def __eq__(self, autre) -> bool:
        return (isinstance(autre, Instantane)
                and self.reglages == autre.reglages
                and self.fichiers == autre.fichiers)


def instantane_local(config, lire_fichier) -> Instantane:
    """Valeurs locales des clés serveur + TOUTES les sections de fichiers
    (`lire_fichier(nom)` rend le contenu ou None ; None = fichier absent)."""
    reglages = {cle: config.get(cle) for cle in CLES_SERVEUR}
    fichiers = {}
    for nom in FICHIERS_SERVEUR:
        contenu = lire_fichier(nom)
        fichiers[nom] = None if est_enveloppe(contenu) else contenu
    return Instantane(reglages, fichiers)


def fusionner(local: Instantane, reglages_serveur: dict, fichiers_serveur: dict) -> Instantane:
    """Le serveur l'emporte ; une clé qu'il ne porte pas (fichier plus ancien)
    garde la valeur locale, qui sera renvoyée pour compléter le fichier."""
    reglages = dict(local.reglages)
    reglages.update(reglages_serveur)
    fichiers = dict(local.fichiers)
    fichiers.update(fichiers_serveur)
    return Instantane(reglages, fichiers)


def fusionner_trois(local: Instantane, base: Instantane | None,
                    reglages_serveur: dict, fichiers_serveur: dict,
                    prioritaires=frozenset(),
                    fichiers_ecrits=frozenset()) -> tuple[Instantane, list[str]]:
    """Fusion à trois : (cible, valeurs de CE PC gardées contre le serveur).

    `base` = ce que le serveur portait à la dernière synchronisation réussie
    (None si inconnue). Pour chaque clé et chaque section :
    - le serveur ne la porte pas (fichier plus ancien, valeur refusée) : locale ;
    - ce PC l'a modifiée depuis la base : locale (pas encore envoyée, elle
      l'emporte : choix de Yannis du 14/12/2026) ;
    - sinon : celle du serveur.

    Pour une SECTION de fichier, « modifiée ici » exige en plus que ce PC ait
    réellement écrit le fichier depuis la base (`fichiers_ecrits`, relecture
    du 14/12/2026) : un fichier illisible, mis de côté ou recréé par défaut au
    chargement d'une page diffère aussi de la base, mais ce n'est pas un choix
    de l'utilisateur ; il ne doit jamais effacer la version du serveur. Une
    section absente de `local.fichiers` (fichier présent mais illisible) prend
    toujours la valeur du serveur.

    `prioritaires` : noms (clés ou sections) où le local l'emporte d'office
    (après « Oublier ce serveur » : seulement ce que l'oubli a remis à zéro).
    """
    gardees: list[str] = []

    def choisir(nom, valeur_locale, serveur: dict, base_dict: dict | None,
                ecrit_ici: bool):
        if nom not in serveur:
            return valeur_locale
        valeur_serveur = serveur[nom]
        if valeur_serveur == valeur_locale:
            return valeur_locale
        if nom == etat_parcours.CLE and nom not in prioritaires:
            # Fusion plus fine, étape par étape : deux PC qui vérifient deux
            # parcours différents ne s'écrasent pas (core/etat_parcours.py).
            fusion, garde = etat_parcours.fusionner(
                valeur_locale, base_dict.get(nom) if base_dict is not None else None,
                valeur_serveur)
            if garde:
                gardees.append(nom)
            return fusion
        modifiee_ici = nom in prioritaires or (
            ecrit_ici and base_dict is not None and nom in base_dict
            and base_dict[nom] != valeur_locale)
        if modifiee_ici:
            gardees.append(nom)
            return valeur_locale
        return valeur_serveur

    base_reglages = base.reglages if base is not None else None
    base_fichiers = base.fichiers if base is not None else None
    reglages = {cle: choisir(cle, valeur, reglages_serveur, base_reglages, True)
                for cle, valeur in local.reglages.items()}
    fichiers = {nom: choisir(nom, valeur, fichiers_serveur, base_fichiers,
                             nom in fichiers_ecrits)
                for nom, valeur in local.fichiers.items()}
    # Section illisible sur ce PC : la copie du serveur la remplace (réparation).
    for nom, valeur in fichiers_serveur.items():
        if nom in FICHIERS_SERVEUR and nom not in fichiers:
            fichiers[nom] = valeur
    return Instantane(reglages, fichiers), sorted(gardees)


def prioritaires_apres_oubli() -> frozenset:
    """Ce que « Oublier ce serveur » remet à zéro, côté fichier d'état : les clés
    oubliées rangées sur le serveur et toutes les sections de fichiers (le
    dossier du profil est vidé). Les clés conservées (dossiers, horaire…) ne
    sont pas forcées : un autre PC a pu les changer depuis."""
    return frozenset({c for c in CHAMPS_OUBLIES if c in CLES_SERVEUR}
                     | set(FICHIERS_SERVEUR))


# ============================================================================
#                      BASE (dernière synchronisation)
# ============================================================================
# Gardée sur le PC, dans le dossier du profil (protégée comme les autres).
FICHIER_BASE = "etat_serveur_base.json"
# Sections écrites par CE PC depuis la dernière synchronisation (liste de noms).
FICHIER_ECRITS = "etat_serveur_ecrits.json"


def base_vers_json(id_serveur: str, instantane: Instantane, revision: int = 0) -> dict:
    return {"id": id_serveur, "revision": int(revision),
            "reglages": instantane.reglages, "fichiers": instantane.fichiers}


def base_depuis_json(donnees: Any, id_serveur: str) -> Instantane | None:
    """Base utilisable seulement si elle vient du MÊME fichier serveur (même id)."""
    if not isinstance(donnees, dict) or not id_serveur:
        return None
    if donnees.get("id") != id_serveur:
        return None
    reglages = donnees.get("reglages")
    fichiers = donnees.get("fichiers")
    if not isinstance(reglages, dict) or not isinstance(fichiers, dict):
        return None
    return Instantane(dict(reglages), dict(fichiers))


def revision_base(donnees: Any, id_serveur: str) -> int | None:
    """Révision du fichier serveur notée avec la base (None si inconnue)."""
    if base_depuis_json(donnees, id_serveur) is None:
        return None
    rev = donnees.get("revision")
    return rev if isinstance(rev, int) and not isinstance(rev, bool) and rev > 0 else None


# « Oublier ce serveur » note `id@revision` du fichier d'état : à la connexion
# suivante, l'état remis à zéro ne l'emporte que si le serveur porte encore CE
# fichier, à CETTE révision (personne n'y a touché depuis l'oubli).
def valeur_oubli(id_serveur: str, revision: int | None) -> str:
    if not id_serveur:
        return ""
    return f"{id_serveur}@{revision}" if revision else id_serveur


def analyser_oubli(valeur: Any) -> tuple[str, int | None]:
    texte = str(valeur or "").strip()
    ident, _sep, rev = texte.partition("@")
    return ident, (int(rev) if rev.isdigit() and int(rev) > 0 else None)


def contenu_a_ecrire(instantane: Instantane, id_serveur: str, rev: int,
                     horodatage: str) -> str:
    """JSON lisible (une clé par ligne). Le script d'écriture relit `revision`
    avec `grep`, sans python côté serveur."""
    donnees = {
        "format": FORMAT,
        "revision": rev,
        "id": id_serveur,
        "ecrit_le": horodatage,
        "note": "Géré par Gestionnaire serveur. Modifiable à la main avec prudence.",
        "reglages": instantane.reglages,
        "fichiers": instantane.fichiers,
    }
    if not id_serveur:
        # Sans identifiant (fichier posé par la page des parcours sur une
        # machine que l'appli n'a pas encore vue) : c'est le contrôleur de
        # l'appli qui le tirera au sort, à sa première connexion.
        del donnees["id"]
    return json.dumps(donnees, indent=1, ensure_ascii=False, sort_keys=False) + "\n"


# ============================================================================
#                                ÉCRITURE
# ============================================================================
def build_ecrire_cmd(revision_attendue: int) -> str:
    """Écrit le contenu reçu sur stdin, seulement si personne n'a écrit depuis.

    - dossier 700, fichier 600 (umask 077) : rien de secret, mais rien à
      montrer aux autres comptes non plus ;
    - comparaison de révision (`CODE_CONFLIT` si elle a bougé) ;
    - écriture atomique : fichier temporaire puis `mv` (jamais de demi-fichier) ;
    - verrou `flock` quand il existe (util-linux) : deux PC qui écrivent à la
      même milliseconde ne passent pas tous deux le contrôle de révision.
    Le contenu passe par stdin (`input_data`), pas en argument.
    """
    attendue = int(revision_attendue)
    script = (
        f": {MARQUEUR_ECRITURE}\n"
        "umask 077\n"
        f"d={_chemin_dossier_shell()}\n"
        f"f={_chemin_fichier_shell()}\n"
        'mkdir -p -- "$d" || exit 1\n'
        'chmod 700 -- "$d" || exit 1\n'
        # Verrou facultatif : fd 9 sur un fichier voisin, attente 10 s maximum.
        'if command -v flock >/dev/null 2>&1; then exec 9>"$f.verrou" && '
        "flock -w 10 9 || exit 1; fi\n"
        "actuelle=0\n"
        'if [ -f "$f" ]; then '
        # grep -o : trouve la révision même si le fichier a été remis sur
        # une seule ligne à la main.
        "actuelle=$(grep -o '\"revision\": *[0-9][0-9]*' \"$f\" | head -n 1 | grep -o '[0-9][0-9]*$'); "
        "fi\n"
        f'if [ "${{actuelle:-0}}" != "{attendue}" ]; then '
        f'echo "conflit revision=$actuelle"; exit {CODE_CONFLIT}; fi\n'
        'cat > "$f.tmp" || exit 1\n'
        'mv -f -- "$f.tmp" "$f"\n'
    )
    return f"sh -c {shlex.quote(script)}"


# ============================================================================
#                              DÉCISION
# ============================================================================
# Que faire après la lecture ? (le contrôleur exécute, ce module décide)
ACTION_ADOPTER = "adopter"            # fichier présent : le serveur l'emporte
ACTION_MIGRER = "migrer"              # première fois : on pousse le profil local
ACTION_DEMANDER = "demander"          # fichier disparu alors qu'on le connaissait
ACTION_ILLISIBLE = "illisible"        # fichier présent mais cassé : on n'écrase pas


def parcours_seul(contenu: dict | None) -> bool:
    """Fichier posé par la page des parcours seule, sur une machine que l'appli
    n'avait pas encore enregistrée : sans identifiant, il ne porte que l'état
    des parcours et leurs voies choisies. Pour l'appli, c'est encore « pas de fichier » (première
    connexion ou serveur recréé), mais avec un état des parcours à reprendre."""
    if not isinstance(contenu, dict) or identifiant(contenu):
        return False
    reglages = contenu.get("reglages")
    fichiers = contenu.get("fichiers")
    return (isinstance(reglages, dict)
            and set(reglages) <= {"etat_parcours", "voies_parcours"}
            and not fichiers)


def decider(lecture: Lecture, id_local: str) -> str:
    if lecture.present and not parcours_seul(lecture.contenu):
        return ACTION_ILLISIBLE if lecture.contenu is None else ACTION_ADOPTER
    # Absent : jamais vu (migration) ou disparu (serveur recréé, autre compte SSH,
    # dossier effacé). Dans le second cas, on demande avant de toucher à rien.
    # Un fichier « parcours seul » compte comme absent : sinon une machine neuve
    # préparée par la page des parcours serait adoptée sans la question.
    return ACTION_DEMANDER if str(id_local or "").strip() else ACTION_MIGRER


def deduire_copie_distante(cle_presente: bool, hote: str) -> bool:
    """La copie hors-site est « en place » si la clé d'envoi existe sur le
    serveur ET qu'une cible est connue. Sinon : non configurée (plus de fantôme)."""
    return bool(cle_presente and str(hote or "").strip())


def reglages_remis_a_zero() -> dict:
    """Serveur recréé, réponse « Repartir de zéro » : mêmes clés que « Oublier ce
    serveur » (état installé de l'ancienne machine), limitées à l'état du
    serveur. Adresses, chemins choisis et préférences restent."""
    valeurs = {
        cle: PROFIL_DEFAULTS[cle]
        for cle in CHAMPS_OUBLIES
        if cle in CLES_SERVEUR or cle in CLES_DEDUITES
    }
    # Copies neuves : jamais un dict/list partagé avec les défauts.
    return json.loads(json.dumps(valeurs))
