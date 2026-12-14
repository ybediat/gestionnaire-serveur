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
"""
from __future__ import annotations

import json
import re
import secrets
import shlex
import unicodedata
from dataclasses import dataclass, field
from typing import Any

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
    # Médiathèque, et déplacement en cours (un autre PC doit le savoir).
    "mediatheque_dir", "mediatheque_deplacement",
    # Horaire voulu des sauvegardes automatiques (la crontab dit s'il est posé).
    "auto_backup_days", "auto_backup_hour", "auto_backup_minute",
    # Cible de la copie hors-site (la clé d'envoi dit si elle est en place).
    "backup_remote_host", "backup_remote_port", "backup_remote_user",
    "backup_remote_dir", "backup_remote_key_path", "backup_remote_retention_jours",
    # Moniteur Push d'Uptime Kuma et choix faits dans les parcours.
    "kuma_push_url", "voies_parcours",
    "install_domaine", "install_apps_data_external", "install_apps_data_root",
)

# Relues dans la réalité du serveur, jamais stockées :
# - backup_remote_enabled : clé d'envoi + known_hosts dédiés présents (ici) ;
# - auto_backup_enabled : crontab (page Sauvegardes auto, déjà en place) ;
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
    "dropbear_host", "dropbear_user", "dropbear_key_path",
    # Identifiant du serveur tel que ce PC l'a vu en dernier.
    "id_serveur",
)

# Fichiers du dossier du profil rangés sur le serveur (nom de section → nom de
# fichier local). L'historique (`evenements.json`) reste sur chaque PC, et le
# cache des courbes (`glances_historique.json`) aussi.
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
}
_RE_CONTENEUR = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_RE_IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:@-]{0,254}")
_RE_MAPPER = re.compile(r"[A-Za-z0-9_-]{1,64}")
_RE_IDENTIFIANT = re.compile(r"[A-Za-z0-9_.:-]{0,128}")
_RE_HOTE = re.compile(r"[A-Za-z0-9.:_-]{1,253}")
_RE_JOURS = re.compile(r"[0-6](,[0-6]){0,6}")


def _texte_sain(valeur: str, longueur: int = 512) -> bool:
    """Ni caractère de contrôle (saut de ligne compris), ni texte démesuré."""
    if len(valeur) > longueur:
        return False
    return not any(unicodedata.category(c) == "Cc" for c in valeur)


def _chemin_sain(valeur: str) -> bool:
    if valeur == "":
        return True
    if not valeur.startswith("/") or not _texte_sain(valeur):
        return False
    return ".." not in valeur.split("/")


def _json_sain(valeur: Any, profondeur: int = 0) -> bool:
    """Dict/list/str/nombre/bool/None seulement, profondeur bornée."""
    if profondeur > 6:
        return False
    if valeur is None or isinstance(valeur, (bool, int, float)):
        return True
    if isinstance(valeur, str):
        return _texte_sain(valeur, 4096)
    if isinstance(valeur, list):
        return len(valeur) <= 500 and all(_json_sain(v, profondeur + 1) for v in valeur)
    if isinstance(valeur, dict):
        return len(valeur) <= 500 and all(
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
    if cle == "auto_backup_days":
        return bool(_RE_JOURS.fullmatch(valeur))
    if cle == "kuma_push_url":
        return valeur == "" or bool(re.fullmatch(r"https?://[^\s?#]+", valeur))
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


def _est_enveloppe(valeur: Any) -> bool:
    """Enveloppe chiffrée du PC (`core.fichiers_proteges`) au lieu de données."""
    return isinstance(valeur, dict) and "_protege" in valeur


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
        # qui l'a écrite saurait l'ouvrir.
        if (isinstance(valeur, (dict, list)) and not _est_enveloppe(valeur)
                and _json_sain(valeur)):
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
    """Valeurs locales des clés serveur + fichiers présents (`lire_fichier(nom)`
    rend le contenu ou None)."""
    reglages = {cle: config.get(cle) for cle in CLES_SERVEUR}
    fichiers = {}
    for nom in FICHIERS_SERVEUR:
        contenu = lire_fichier(nom)
        if contenu is not None and not _est_enveloppe(contenu):
            fichiers[nom] = contenu
    return Instantane(reglages, fichiers)


def fusionner(local: Instantane, reglages_serveur: dict, fichiers_serveur: dict) -> Instantane:
    """Le serveur l'emporte ; une clé qu'il ne porte pas (fichier plus ancien)
    garde la valeur locale, qui sera renvoyée pour compléter le fichier."""
    reglages = dict(local.reglages)
    reglages.update(reglages_serveur)
    fichiers = dict(local.fichiers)
    fichiers.update(fichiers_serveur)
    return Instantane(reglages, fichiers)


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
    return json.dumps(donnees, indent=1, ensure_ascii=False, sort_keys=False) + "\n"


# ============================================================================
#                                ÉCRITURE
# ============================================================================
def build_ecrire_cmd(revision_attendue: int) -> str:
    """Écrit le contenu reçu sur stdin, seulement si personne n'a écrit depuis.

    - dossier 700, fichier 600 (umask 077) : rien de secret, mais rien à
      montrer aux autres comptes non plus ;
    - comparaison de révision (`CODE_CONFLIT` si elle a bougé) ;
    - écriture atomique : fichier temporaire puis `mv` (jamais de demi-fichier).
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


def decider(lecture: Lecture, id_local: str) -> str:
    if lecture.present:
        return ACTION_ILLISIBLE if lecture.contenu is None else ACTION_ADOPTER
    # Absent : jamais vu (migration) ou disparu (serveur recréé, autre compte SSH,
    # dossier effacé). Dans le second cas, on demande avant de toucher à rien.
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
