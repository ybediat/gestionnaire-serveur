"""modules/sante.py — page « Santé serveur » (brique 06).

Voir l'état de la machine sans ouvrir de session SSH (uptime, RAM, disques,
espace occupé par Docker, taille des sauvegardes) et faire un ménage Docker
CIBLÉ et sûr : conteneurs arrêtés, images orphelines, cache de build. Chaque
ménage montre D'ABORD ce qui sera supprimé, puis demande confirmation.

Rappel (voir CLAUDE.md) : `docker system prune` reste interdit partout dans l'appli.
`docker volume prune` a une exception ciblée sur le tableau de bord (bouton dédié) mais
reste interdit ICI — cette page ne touche jamais aux volumes ni aux images actives.

Conventions respectées :
  * réseau jamais bloquant : tout passe par `ssh.run_async` ;
  * actions sensibles (les trois prunes) via `confirm_action` qui affiche la
    commande shell exacte ;
  * styles GUSH, couleurs via `COLORS` ; démontrable en `--fake`.

Fonctions pures (sans Qt), testées par `tests/test_sante.py` : les quatre
parseurs à contrat, les niveaux de RAM/disque, et les listes de ménage.

Le module expose `get_page()` : la fenêtre principale le découvre par importlib.
"""
from __future__ import annotations

import html
import os
import re
import shlex
from dataclasses import dataclass

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from common_styles import (
    COLORS,
    MONO_FAMILY,
    PAD_V,
    apply_button_style_to_widget,
    apply_title_style_to_label,
    get_table_style,
)
from core import apt, deverrouillage, fwupd, redemarrage, smart
from core.backup_storage import destination_sauvegarde
from core.fichiers_proteges import dossier_donnees
from core.profils import CHAMPS_CHEMIN_CLE
from parcours.base_saine import PORT_DROPBEAR
from core.cles_ssh import (
    CIBLE_DROPBEAR,
    ErreurCles,
    ajouter as ajouter_cle,
    chemin_sauvegarde_cible,
    commande_apres_ecriture,
    commande_ecriture,
    commande_liste,
    commande_sauvegarde,
    composer_ligne,
    cles_privees_des_dossiers,
    dossiers_cles_connus,
    construire_fichier,
    empreinte_cle_locale,
    empreintes_locales,
    horodatage,
    motif_refus_revocation,
    niveau_qualite,
    parser_authorized_keys,
    parser_sauvegarde,
    qualite,
    retirer as retirer_cle,
    valider_cle_publique,
)
# `DfLine` / `parse_df` vivent depuis la brique 31 dans `core/diagnostic.py` :
# le Dépannage et l'Audit lisent le même `df`, et un parseur recopié dans trois
# fichiers finit toujours par diverger. Ré-exportés ici, sous leurs noms
# historiques, pour ne rien casser de ce qui importait `modules.sante`.
from core.diagnostic import DfLine, SEUIL_LOG_MO, parse_df  # noqa: F401  (ré-export)
from core.docker_api import (
    ContainerState,
    containers_en_difficulte,
    conteneurs_arretes_volontairement,
    date_arret_fr,
    octets_docker,
    parse_docker_inspect,
)
from core.tailles import taille_lisible
from core.fail2ban import (
    IGNORE_FILE,
    build_ignore_list_cmd,
    build_status_cmd,
    build_unban_cmd,
    build_write_ignore_cmd,
    is_always_ignored,
    normalize_ip,
    parse_ignore_list,
    parse_status,
    recent_bans,
)
from core.journal import journal
from ui.helpers import (
    CarteRepliable,
    NIVEAU_COLORS,
    texte_carte,
    adapter_dialogue_ecran,
    confirm_action,
    preparer_sudo,
    show_error,
    sudo_si_disponible,
)

# Correspondance niveau → couleur GUSH (barres de progression, chip disque).
_LEVEL_COLOR = {
    "ok": COLORS["success"],
    "warning": COLORS["warning"],
    "danger": COLORS["danger"],
}

# Même échelle, mais pour du TEXTE sur fond clair : `success` est un vert pastel
# fait pour des fonds de bouton, illisible en lettres (cf. brique 24).
_LEVEL_TEXT_COLOR = {
    "ok": COLORS["success_log"],
    "warning": COLORS["warning"],
    "danger": COLORS["danger"],
}

# Traduction des types renvoyés par `docker system df` (interface en français).
_DOCKER_TYPE_FR = {
    "Images": "Images",
    "Containers": "Conteneurs",
    "Local Volumes": "Volumes locaux",
    "Build Cache": "Cache de build",
}

# Textes de la carte « Redémarrer le serveur » (brique 44), par cas (tableau
# §4 de la brique). Contenu français ici, à côté du widget qui l'affiche ; la
# LOGIQUE qui choisit le cas (`redemarrage.avertissement`) est pure et testée
# séparément, sans un mot de français dedans.
_REDEM_TEXTES = {
    redemarrage.CAS_CLAIR: (
        "Le serveur redémarrera et reviendra seul.", "ok"),
    redemarrage.CAS_PRET: (
        "Disque chiffré : vous devrez taper votre passphrase ici après le "
        "redémarrage. Sois joignable : même réseau local, ou VPN sur une "
        "autre machine que ce serveur.", "warning"),
    redemarrage.CAS_SANS_DROPBEAR: (
        "⚠ Le déverrouillage distant n'est pas configuré : après le "
        "redémarrage, le serveur attendra la passphrase et il faudra un "
        "accès physique. Mettez-le en place d'abord →", "danger"),
    redemarrage.CAS_CLE_ABSENTE: (
        "⚠ Le déverrouillage distant est en place sur le serveur, mais la clé "
        "de CE PC n'y figure pas (elle peut appartenir à un autre PC) : depuis "
        "ici, il faudrait un accès physique après le redémarrage. Ajoutez la "
        "clé de ce PC avec « Gérer les clés du déverrouillage… ».", "danger"),
    redemarrage.CAS_FICHIER_CLE_ABSENT: (
        "⚠ Le serveur autorise bien la clé de ce PC pour le déverrouillage "
        "distant, mais le fichier de la clé privée est introuvable sur ce PC "
        "(déplacé ou supprimé) : après le redémarrage, l'appli ne pourrait pas "
        "taper la passphrase. Remettez le fichier en place, ou ajoutez une "
        "nouvelle clé avec « Gérer les clés du déverrouillage… ».", "danger"),
    redemarrage.CAS_NON_VERIFIE: (
        "⚠ Disque chiffré : le déverrouillage distant n'a pas encore été "
        "vérifié, la lecture demande les droits root. Cliquez « Rafraîchir » "
        "en haut de la page pour saisir le mot de passe sudo (une fois par "
        "session).", "warning"),
}

# Rappels affichés dans `confirm_action` au clic « Redémarrer » : même
# répartition par cas, adaptée à l'instant de la confirmation (à l'impératif).
_REDEM_CONFIRMATIONS = {
    redemarrage.CAS_CLAIR: "Le serveur va redémarrer et revenir seul.",
    redemarrage.CAS_PRET: (
        "Le serveur va redémarrer. Le disque est chiffré : reste joignable "
        "(même réseau local, ou VPN depuis une autre machine que ce serveur) "
        "pour taper la passphrase ici quand l'appli vous la demandera."
    ),
    redemarrage.CAS_SANS_DROPBEAR: (
        "⚠ Le déverrouillage distant n'est pas configuré : après ce "
        "redémarrage, le serveur attendra la passphrase et un ACCÈS "
        "PHYSIQUE sera nécessaire pour le débloquer."
    ),
    redemarrage.CAS_CLE_ABSENTE: (
        "⚠ La clé de ce PC n'est pas autorisée par le déverrouillage distant "
        "du serveur : après ce redémarrage, l'appli ne pourra pas taper la "
        "passphrase. Il faudra un autre PC dont la clé est autorisée, ou un "
        "ACCÈS PHYSIQUE au serveur."
    ),
    redemarrage.CAS_FICHIER_CLE_ABSENT: (
        "⚠ Le fichier de la clé privée du déverrouillage distant est "
        "introuvable sur ce PC : après ce redémarrage, l'appli ne pourra pas "
        "taper la passphrase. Il faudra un autre PC dont la clé est autorisée, "
        "ou un ACCÈS PHYSIQUE au serveur."
    ),
    redemarrage.CAS_NON_VERIFIE: (
        "⚠ Le déverrouillage distant n'a pas pu être vérifié (droits root "
        "nécessaires, mot de passe sudo pas encore saisi). S'il n'est pas en "
        "place, le serveur attendra la passphrase après ce redémarrage et un "
        "ACCÈS PHYSIQUE sera nécessaire. Annulez et cliquez « Rafraîchir » pour "
        "vérifier d'abord."
    ),
}

# Complément quand tout est prêt SAUF la clé d'hôte du dropbear, que ce PC ne
# connaît pas encore (lecture impossible) : le déverrouillage reste possible,
# mais l'appli fera confirmer l'empreinte au démarrage.
_REDEM_NOTE_CLE_HOTE = (
    "La clé d'hôte du déverrouillage distant n'a pas pu être relue sur le "
    "serveur : au démarrage, l'appli vous montrera son empreinte à confirmer "
    "avant d'envoyer la passphrase."
)

# Couleur du texte de qualité dans `DialogClesDropbear` (brique 46) — même
# échelle que `modules/securite.py::_COULEURS_QUALITE`, redéfinie ici plutôt
# qu'importée : cette constante est privée au module qui la déclare.
_COULEURS_QUALITE_DROPBEAR = {
    "recommande": COLORS["success_log"],
    "correct": COLORS["text_secondary"],
    "faible": COLORS["warning"],
    "obsolete": COLORS["danger"],
    "inconnu": COLORS["text_light"],
}


# ============================================================================
#                          FONCTIONS PURES (testables)
# ============================================================================
@dataclass
class DockerDfLine:
    """Une ligne de `docker system df` (espace occupé par Docker)."""

    type: str          # Images / Containers / Local Volumes / Build Cache
    total: str         # nombre total
    active: str         # nombre actif
    size: str          # taille occupée (« 3.421GB »)
    reclaimable: str   # récupérable (« 1.203GB (35%) »)


@dataclass(frozen=True)
class DockerCleanupItem:
    """Objet Docker exactement identifié avant une suppression ciblée."""

    identifier: str
    label: str


def parse_free(output: str) -> tuple[int, int]:
    """Sortie de `free -m` → (utilisé_mo, total_mo) depuis la ligne « Mem: ».

    Sortie vide ou illisible → (0, 0), sans lever.
    """
    for line in output.splitlines():
        parts = line.split()
        if parts and parts[0].rstrip(":").lower() == "mem":
            # parts = ["Mem:", total, used, free, ...]
            try:
                return int(parts[2]), int(parts[1])
            except (IndexError, ValueError):
                return 0, 0
    return 0, 0


def parse_docker_df(output: str) -> list[DockerDfLine]:
    """Sortie texte de `docker system df` → liste de DockerDfLine.

    Découpe sur les suites de 2 espaces ou plus : nécessaire car les types
    « Local Volumes » / « Build Cache » et la colonne « 1.203GB (35%) »
    contiennent eux-mêmes des espaces. En-tête (« TYPE … ») ignoré.
    """
    lines: list[DockerDfLine] = []
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped or stripped.lower().startswith("type"):
            continue
        fields = re.split(r"\s{2,}", stripped)
        if len(fields) < 5:
            continue
        lines.append(
            DockerDfLine(
                type=fields[0],
                total=fields[1],
                active=fields[2],
                size=fields[3],
                reclaimable=fields[4],
            )
        )
    return lines


def parse_uptime(output: str) -> str:
    """Sortie de `uptime` → texte affichable, espaces compactés et strippés."""
    return " ".join(output.split())


# Ordre de gravité des alertes (le pire d'abord dans le bandeau de verdict).
_RANG_NIVEAU = {"danger": 0, "warning": 1}


def trier_alertes(alertes: dict) -> list[tuple[str, str, str]]:
    """{clé: (niveau, texte, onglet)} → liste triée, le plus grave d'abord.

    Les niveaux « ok » / inconnus sont ignorés : une alerte n'existe que si
    elle demande quelque chose. À gravité égale, ordre alphabétique du texte
    (stable d'un rafraîchissement à l'autre, le bandeau ne « danse » pas).
    """
    retenues = [v for v in alertes.values() if v[0] in _RANG_NIVEAU]
    return sorted(retenues, key=lambda v: (_RANG_NIVEAU[v[0]], v[1]))


_RE_UP = re.compile(r"\bup\s+(.*?),\s*\d+\s+users?", re.IGNORECASE)
_RE_UP_SANS_USERS = re.compile(r"\bup\s+(.*?),\s*load average", re.IGNORECASE)


def duree_allumage(sortie_uptime: str) -> str:
    """« 14:32:01 up 5 days, 3:12, 2 users, load… » → « 5 jours, 3 h 12 ».

    Texte illisible → chaîne vide (la ligne d'en-tête est alors masquée).
    """
    texte = " ".join(str(sortie_uptime or "").split())
    correspondance = _RE_UP.search(texte) or _RE_UP_SANS_USERS.search(texte)
    if correspondance is None:
        return ""
    morceaux = []
    for bout in correspondance.group(1).split(","):
        bout = bout.strip()
        jours = re.fullmatch(r"(\d+)\s+days?", bout)
        heures = re.fullmatch(r"(\d+):(\d{2})", bout)
        minutes = re.fullmatch(r"(\d+)\s+min", bout)
        if jours:
            n = int(jours.group(1))
            morceaux.append(f"{n} jour{'s' if n > 1 else ''}")
        elif heures:
            morceaux.append(f"{int(heures.group(1))} h {heures.group(2)}")
        elif minutes:
            morceaux.append(f"{int(minutes.group(1))} min")
    return ", ".join(morceaux)


def taille_df_fr(texte: str) -> str:
    """Taille de `df -h` en français : « 234G » → « 234 Go », « 1.2G » → « 1,2 Go ».

    Lecture normalisée (espaces insécables, casse, suffixe « i » ou « B »
    toléré). Texte inconnu : rendu tel quel plutôt que perdu.
    """
    brut = "".join(str(texte or "").replace("\u00a0", " ").split())
    m = re.fullmatch(r"(\d+(?:[.,]\d+)?)([KMGTP]?)(?:i?B)?", brut, re.IGNORECASE)
    if m is None:
        return brut or "—"
    nombre, unite = m.group(1).replace(".", ","), m.group(2).upper()
    return f"{nombre} {unite}o" if unite else f"{nombre} o"


def taille_docker_fr(texte: str) -> str:
    """Taille de `docker system df` au format de l'appli.

    « 3.421GB » → « 3,2 Go », « 890.4MB (41%) » → « 849,2 Mo (41 %) » : base
    1024 et virgule, comme partout ailleurs (core/tailles.py). Lecture
    normalisée (espaces insécables) ; texte illisible rendu tel quel.
    """
    brut = str(texte or "").replace("\u00a0", " ").strip()
    m = re.fullmatch(r"(\S+)\s*(?:\((\d+)\s*%\))?", brut)
    if m is None:
        return brut or "—"
    valeur = m.group(1)
    if not re.fullmatch(r"0+(?:[.,]0+)?[a-zA-Z]*|[0-9]+(?:[.,][0-9]+)?[a-zA-Z]+", valeur):
        return brut or "—"
    lisible = taille_lisible(octets_docker(valeur), vide=valeur)
    return f"{lisible} ({m.group(2)} %)" if m.group(2) else lisible


def parse_du_size(output: str) -> str:
    """Sortie de `du -sh <dir>` → la taille (premier champ). « — » si vide."""
    parts = output.split()
    return parts[0] if parts else "—"


def parse_lines(output: str) -> list[str]:
    """Une entrée par ligne non vide (conteneurs arrêtés, images orphelines)."""
    return [line.strip() for line in output.splitlines() if line.strip()]


def parse_cleanup_items(output: str) -> list[DockerCleanupItem]:
    """Sortie ``<id>|<libellé>`` → objets supprimables, sans donnée douteuse.

    Les identifiants viennent de Docker mais restent traités comme non fiables :
    seuls les IDs hexadécimaux courts ou complets sont conservés. Une sortie
    illisible ne doit jamais pouvoir devenir un argument de commande shell.
    """
    items: list[DockerCleanupItem] = []
    for raw in output.splitlines():
        identifier, separator, label = raw.strip().partition("|")
        identifier = identifier.strip().lower()
        label = label.strip()
        if not separator or not re.fullmatch(r"[0-9a-f]{12,64}", identifier):
            continue
        items.append(DockerCleanupItem(identifier, label or identifier[:12]))
    return items


def ram_level(pct: float) -> str:
    """Niveau de la barre RAM : ok < 70 %, warning < 90 %, danger au-delà."""
    if pct < 70:
        return "ok"
    if pct < 90:
        return "warning"
    return "danger"


def disk_level(pct: int) -> str:
    """Niveau d'un disque : ok ≤ 85 %, warning < 95 %, danger ≥ 95 %."""
    if pct <= 85:
        return "ok"
    if pct < 95:
        return "warning"
    return "danger"


def franchissement(precedent: str | None, actuel: str) -> str | None:
    """Niveau d'événement à tracer quand un seuil est franchi, ou None (brique 24).

    Strictement un FRANCHISSEMENT : rien n'est tracé tant que le niveau ne change
    pas, sinon l'historique se remplirait tout seul à chaque rafraîchissement. La
    toute première mesure (`precedent is None`) n'est pas un franchissement non
    plus — l'état courant, lui, est déjà porté par le chip de l'Accueil.
    """
    if precedent is None or precedent == actuel:
        return None
    return "reussite" if actuel == "ok" else "probleme"


def reclaimable_is_empty(reclaimable: str) -> bool:
    """Vrai si la colonne « récupérable » de docker system df vaut zéro.

    Extrait le nombre de tête (« 1.567GB (100%) » → 1.567). Illisible → vide.
    """
    token = reclaimable.strip().split()[0] if reclaimable.strip() else ""
    match = re.match(r"[\d.]+", token)
    if not match:
        return True
    try:
        return float(match.group()) == 0.0
    except ValueError:
        return True


def worst_level(levels) -> str:
    """Niveau le plus grave selon l'ordre métier, jamais l'ordre alphabétique."""
    rang = {"ok": 0, "warning": 1, "danger": 2}
    return max(levels, key=lambda niveau: rang.get(niveau, -1), default="ok")


# --------------------------------------------------- constructeurs de commandes
def build_uptime_cmd() -> str:
    return "uptime"


def build_free_cmd() -> str:
    return "free -m"


def build_df_cmd() -> str:
    return (
        "df -h -x tmpfs -x devtmpfs -x overlay -x efivarfs "
        "--output=target,size,used,avail,pcent"
    )


def build_docker_df_cmd() -> str:
    return "docker system df"


def build_du_cmd(backup_dir: str) -> str:
    # `--exclude=lost+found` : sur un disque ext4 formaté par l'appli, ce dossier
    # (root, droits 700) faisait sortir `du` en code 1 et la carte affichait
    # « — » au lieu de la taille. Il ne contient jamais de sauvegarde ; le
    # sauter ne fausse donc pas le total.
    return f"du -sh --exclude=lost+found --exclude=coffre-hors-site {shlex.quote(backup_dir)}"


def build_ps_exited_cmd() -> str:
    return (
        "docker ps -a --filter status=exited "
        "--no-trunc --format '{{.ID}}|{{.Names}} ({{.Image}})'"
    )


def build_image_dangling_cmd() -> str:
    return "docker image ls -f dangling=true --format '{{.ID}}|{{.ID}} {{.Size}}'"


# Suppressions CIBLÉES (jamais `system prune` ni `volume prune`). Les IDs sont
# ceux de l'aperçu confirmé : aucun objet apparu entre l'aperçu et le clic ne
# peut être emporté par une commande globale `prune`.
PRUNE_BUILDER_CMD = "docker builder prune -f"


def _build_remove_cmd(prefix: str, items: list[DockerCleanupItem]) -> str:
    ids = [item.identifier for item in items]
    if not ids or any(re.fullmatch(r"[0-9a-f]{12,64}", value) is None for value in ids):
        raise ValueError("Aucun identifiant Docker sûr à supprimer.")
    return prefix + " " + " ".join(shlex.quote(value) for value in ids)


def build_remove_containers_cmd(items: list[DockerCleanupItem]) -> str:
    # Sans `-f` : si un conteneur a redémarré depuis l'aperçu, Docker refuse
    # de le supprimer au lieu de l'arrêter de force.
    return _build_remove_cmd("docker container rm", items)


def build_remove_images_cmd(items: list[DockerCleanupItem]) -> str:
    # Même garde : une image redevenue utilisée doit faire échouer le geste.
    return _build_remove_cmd("docker image rm", items)


# ---------------------------------------------- santé des conteneurs (brique 41)
def build_daemon_cmd() -> str:
    """Le démon Docker est-il vivant ? (aucun sudo requis)."""
    return "systemctl is-active docker"


# Une seule inspection groupée : ce que `docker ps` ne remonte pas (redémarrages,
# OOM, code de sortie, santé). Le `[ -n "$ids" ]` évite l'erreur de `docker
# inspect` sans argument quand il n'y a aucun conteneur. Le dernier champ est
# `{{json .State}}` (objet State complet) et NON `{{if .State.Health}}…` : ce
# dernier plante sur les Docker où `.State` est une map stricte, dès qu'un
# conteneur n'a pas de HEALTHCHECK (constaté le 12/08/2026). Format et découpage
# documentés dans `core.docker_api` (parse_docker_inspect). La politique de
# redémarrage sert à reconnaître un arrêt voulu (console, Dockge ou appli).
_INSPECT_FORMAT = (
    "{{.Name}}|{{.RestartCount}}|{{.Id}}|{{.HostConfig.RestartPolicy.Name}}"
    "|{{json .State}}"
)
_NO_CONTAINERS_MARKER = "@@AUCUN_CONTENEUR"


def build_docker_inspect_cmd() -> str:
    return (
        'ids=$(docker ps -aq --no-trunc) || exit $?; '
        'if [ -n "$ids" ]; then '
        "docker inspect --format '" + _INSPECT_FORMAT + "' $ids; "
        f'else echo "{_NO_CONTAINERS_MARKER}"; fi'
    )


def build_container_logs_cmd() -> str:
    """Les 5 plus gros journaux de conteneurs (`json-file` sans rotation).

    Ce dossier appartient à root : `sudo sh -c '…'` comme pour fail2ban. `du -b`
    donne des octets (triables numériquement), `sort -rn | head` les 5 plus gros.
    """
    script = (
        "du -ab /var/lib/docker/containers/*/*-json.log 2>/dev/null "
        "| sort -rn | head -n 5"
    )
    return "sudo sh -c " + shlex.quote(script)


def parse_daemon_actif(output: str) -> bool:
    """`systemctl is-active docker` → True seulement si « active »."""
    return output.strip() == "active"


def parse_daemon_state(output: str) -> bool | None:
    """Distingue un démon arrêté d'une commande impossible à interpréter."""
    state = output.strip()
    if state == "active":
        return True
    if state in {"inactive", "failed", "deactivating"}:
        return False
    return None


def inspect_result_available(
    exit_code: int, output: str, states: list[ContainerState],
) -> bool:
    """Vrai seulement si l'inspection a fourni des états ou un zéro explicite."""
    return (
        exit_code == 0
        and bool(states or _NO_CONTAINERS_MARKER in (output or ""))
    )


def resume_arretes(states: list[ContainerState], limite: int = 3) -> str:
    """Phrase neutre sur les conteneurs arrêtés volontairement ("" s'il n'y en a pas).

    Un conteneur arrêté exprès (bouton Arrêter, `docker stop`, Dockge) n'est pas
    une difficulté : on le mentionne simplement, avec la date de l'arrêt quand
    Docker la donne. Au-delà de `limite` noms, on ne donne que le nombre.
    """
    arretes = conteneurs_arretes_volontairement(states)
    if not arretes:
        return ""
    n = len(arretes)
    debut = f"{n} arrêté{'s' if n > 1 else ''} volontairement"
    if n > limite:
        return debut + "."
    morceaux = []
    for etat in arretes:
        date = date_arret_fr(etat)
        morceaux.append(f"{etat.name} (depuis le {date})" if date else etat.name)
    return f"{debut} : " + ", ".join(morceaux) + "."


def _id_depuis_chemin_log(path: str) -> str:
    """/var/lib/docker/containers/<id>/<id>-json.log → <id> ("" si autre forme)."""
    marqueur = "/containers/"
    i = path.find(marqueur)
    if i == -1:
        return ""
    return path[i + len(marqueur):].split("/", 1)[0]


def parse_log_sizes(output: str) -> list[tuple[str, int]]:
    """Sortie de `du -ab …-json.log` (octets + chemin) → [(id_conteneur, octets)].

    L'ordre d'entrée (déjà trié décroissant par la commande) est conservé.
    Lignes vides/illisibles ignorées sans lever.
    """
    resultats: list[tuple[str, int]] = []
    for line in output.splitlines():
        parts = line.split(None, 1)
        if len(parts) < 2:
            continue
        try:
            octets = int(parts[0])
        except ValueError:
            continue
        cid = _id_depuis_chemin_log(parts[1].strip())
        if cid:
            resultats.append((cid, octets))
    return resultats


def humaniser_octets(n: int) -> str:
    """Octets → « 512.0 Mo » (affichage seulement)."""
    taille = float(n)
    for unite in ("o", "Ko", "Mo", "Go"):
        if taille < 1024:
            return f"{int(taille)} o" if unite == "o" else f"{taille:.1f} {unite}"
        taille /= 1024
    return f"{taille:.1f} To"


def log_level(octets: int) -> str:
    """Interprète la taille d'un journal `-json.log` en niveau (mêmes bornes que
    le Dépannage/Audit : `diagnostic.SEUIL_LOG_MO`).

    < 50 Mo → « ok » (aucun risque disque, cas courant) ; 50 Mo–1 Go → « warning »
    (au-delà de la rotation conseillée, 10m×3) ; > 1 Go → « danger » (remplit le
    disque à lui seul).
    """
    mo = octets / (1024 * 1024)
    if mo < SEUIL_LOG_MO:
        return "ok"
    if mo < 1024:  # 1 Go — le seuil « c'est ton problème de disque » du Dépannage
        return "warning"
    return "danger"


# ============================================================================
#                                  PAGE
# ============================================================================
_DISK_HEADERS = ["Montage", "Taille", "Utilisé", "Dispo", "Occupation"]
_DOCKER_HEADERS = ["Type", "Total", "Actifs", "Taille", "Récupérable"]
_CONT_HEADERS = ["Conteneur", "Problème", "Redémarrages"]
_LOGS_HEADERS = ["Conteneur", "Taille du journal"]
_F2B_HEADERS = ["IP", "Jail", "Banni le"]
_F2B_DIALOG_HEADERS = ["IP", "Jail", "Banni le", "Jusqu'à"]

# On n'affiche JAMAIS toute la liste des bannis (elle peut compter des milliers
# d'IP) : seulement les plus récents, la carte étant plus courte que la fenêtre.
_F2B_CARD_LIMIT = 5
_F2B_DIALOG_LIMIT = 50

# Hauteurs minimales des cartes : plutôt que d'écraser le contenu quand la
# fenêtre rétrécit, chaque carte garde une taille lisible et la page défile.
_MIN_CARD_SMALL = 120    # Système, Sauvegardes
_MIN_CARD_TABLE = 150    # Disques, Espace Docker (en-tête + ~4 lignes)
_MIN_CARD_CONT = 110     # État des conteneurs (résumé + tableaux au besoin)
_MIN_CARD_F2B = 78       # une ligne de résumé ; le tableau s'ajoute au besoin
_MIN_CARD_MENAGE = 110
_MIN_CARD_REDEM = 100    # avertissement + bouton, ou la ligne de progression
_MIN_CARD_SMART = 90     # résumé + une ligne par disque


def _fmt_dt(value) -> str:
    """Horodatage JJ/MM/AAAA HH:MM, « — » si inconnu."""
    return value.strftime("%d/%m/%Y %H:%M") if value else "—"


def _fit_tree_height(tree: QTreeWidget, rows: int) -> None:
    """Ajuste la hauteur d'un tableau à son contenu, et le MASQUE s'il est vide.

    Sans ça, un tableau sans ligne occupe quand même toute sa hauteur maximale :
    une bande de vide qui mange la page (cas courant de fail2ban sans banni).
    """
    if rows <= 0:
        tree.setVisible(False)
        return
    tree.setVisible(True)
    row_h = tree.sizeHintForRow(0)
    if row_h <= 0:
        row_h = 22  # repli si la métrique n'est pas encore disponible
    header_h = tree.header().sizeHint().height()
    tree.setFixedHeight(header_h + rows * row_h + 2 * tree.frameWidth() + 2)


class SantePage(QWidget):
    """Page Santé : cartes d'état (rafraîchies à l'ouverture) + ménage ciblé.

    `integree=True` (relooking 2026) : la page n'est plus affichée telle quelle.
    Elle construit ses cartes SANS les poser (dictionnaire `cartes`) et le
    Tableau de bord les range dans ses trois onglets. Toute la logique
    (lectures, seuils, historique, garde-fous) reste ici, inchangée ; c'est le
    Tableau de bord qui appelle `refresh()`.
    """

    # Émis quand la liste des points d'attention change (RAM, disques, état
    # physique, conteneurs en difficulté) : le bandeau de verdict se redessine.
    alertes_changees = Signal()
    # Émis à chaque lecture de la mémoire : (utilisé Mo, total Mo, %, niveau).
    memoire_lue = Signal(int, int, int, str)
    # Émis à chaque lecture de `df` : la liste des DfLine.
    disques_lus = Signal(list)
    # Émis à chaque lecture d'uptime : la durée d'allumage lisible.
    allumage_lu = Signal(str)
    # État physique des disques (EtatSmart, ou None + raison) : le tableau de
    # bord l'affiche dans la carte de chaque disque (section Disques).
    smart_change = Signal(object, str)

    def __init__(self, services, integree: bool = False):
        super().__init__()
        self._integree = integree
        self.cartes: dict[str, QWidget] = {}
        # Points d'attention en cours : {clé: (niveau, texte, onglet du tableau de bord)}.
        self._alertes: dict[str, tuple[str, str, str]] = {}
        self._services = services
        self._ssh = services.ssh
        self._config = services.config

        self._disks: list[DfLine] = []
        # Dernier niveau connu par mesure (« ram », « disque:/ ») : sert à ne
        # tracer qu'UNE fois chaque franchissement de seuil (brique 24).
        self._seuils_connus: dict[str, str] = {}
        self._exited: list[DockerCleanupItem] = []
        self._dangling: list[DockerCleanupItem] = []
        self._build_cache: DockerDfLine | None = None
        self._busy = False  # un prune est en cours
        self._f2b_bans: list = []       # bannissements connus (pour la fenêtre)
        self._f2b_installed = False

        # État physique des disques (S.M.A.R.T.). Lu UNE fois par connexion
        # (et sur un clic « Rafraîchir ») : l'usure d'un disque n'évolue pas à
        # la minute, et interroger un disque externe peut le réveiller.
        self._smart_lu = False
        self._smart_en_cours = False
        # Numéro de la connexion courante : une réponse S.M.A.R.T. partie sous
        # une connexion précédente (peut-être un autre serveur) est ignorée.
        self._smart_generation = 0
        # Serveur dont les niveaux « smart:sdX » de `_seuils_connus` sont issus.
        # Les noms sdX ne désignent pas les mêmes disques d'un serveur à l'autre.
        self._smart_serveur: tuple | None = None

        # Santé des conteneurs (brique 41).
        self._daemon_actif: bool | None = None
        self._inspect_disponible: bool | None = None
        self._cont_states: list[ContainerState] = []
        self._log_sizes: list[tuple[str, int]] = []
        # Conteneurs déjà connus en difficulté (nom → motif) : ne tracer qu'UNE
        # fois chaque entrée en difficulté dans l'historique, comme les seuils.
        self._diff_connus: dict[str, str] = {}
        self._inspect_vu = False  # la 1re inspection n'est pas un « franchissement »

        # Redémarrer le serveur (brique 44). Prudent par défaut (True) tant que
        # la détection n'a pas répondu : voir _render_redemarrage/CAS_SANS_DROPBEAR.
        # `_redem_dropbear_ok` est à trois états : None = pas encore vérifié
        # (CAS_NON_VERIFIE), jamais « non » tant qu'on n'a rien lu.
        self._redem_luks = True
        self._redem_dropbear_ok: bool | None = None
        self._redem_cle_pc_ok = False   # clé de CE PC présente côté serveur ?
        # Fichier de la clé PRIVÉE présent sur ce PC ? (le `.pub` seul suffit
        # à l'empreinte, pas à la connexion) — CAS_FICHIER_CLE_ABSENT.
        self._redem_fichier_cle_ok = True
        # Clé d'HÔTE du dropbear connue de ce PC (épinglée) ? Sinon simple
        # rappel : l'empreinte sera à confirmer au démarrage.
        self._redem_cle_hote_ok = True
        # Vérification d'avant redémarrage en cours (clic sur « Redémarrer »).
        self._redem_verif_en_cours = False
        self._redem_cas = redemarrage.CAS_SANS_DROPBEAR

        # Dernier état physique émis (EtatSmart ou None, raison) : la page
        # Stockage, construite plus tard, le reprend à son ouverture.
        self._dernier_smart: tuple = (None, "")
        self.smart_change.connect(self._memoriser_smart)

        self._build()
        self._ssh.state_changed.connect(self._on_ssh_state)

    def _memoriser_smart(self, etat, message: str):
        self._dernier_smart = (etat, message)

    def dernier_smart(self) -> tuple:
        """(EtatSmart ou None, raison) du dernier `smart_change` émis."""
        return self._dernier_smart

    # ------------------------------------------------------------------ UI
    def _build(self):
        if self._integree:
            # Cartes construites, pas posées : le Tableau de bord les range.
            # `_reload_btn` existe quand même (d'autres méthodes l'activent).
            self._reload_btn = QPushButton("Rafraîchir", self)
            self._reload_btn.hide()
            self.cartes = {
                "systeme": self._build_systeme_card(),
                "sauvegardes": self._build_backup_card(),
                "disques": self._build_disks_card(),
                "smart": self._build_smart_card(),
                "docker": self._build_docker_card(),
                "conteneurs": self._build_conteneurs_card(),
                "f2b": self._build_f2b_card(),
                "menage": self._build_menage_card(),
                "redemarrage": self._build_redemarrage_card(),
            }
            # Carte « Système » non posée (l'uptime et la RAM passent par les
            # signaux) : rattachée et cachée pour ne jamais flotter en fenêtre.
            # Idem « Disques » (df) et « état physique » : leur contenu est
            # repris disque par disque dans l'onglet Disques de la page
            # Stockage (« docker », « sauvegardes » et « menage » sont rangés
            # dans son onglet Docker). Leur logique (seuils, alertes, historique) continue ici.
            for cle in ("systeme", "disques", "smart"):
                self.cartes[cle].setParent(self)
                self.cartes[cle].hide()
            return
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 8, 20, 16)
        layout.setSpacing(10)

        top = QHBoxLayout()
        title = QLabel("Santé serveur")
        apply_title_style_to_label(title, "main")
        top.addWidget(title)
        top.addStretch(1)
        self._reload_btn = QPushButton("Rafraîchir")
        apply_button_style_to_widget(self._reload_btn, "reload")
        # `lambda` et non `self.refresh` : le signal `clicked` passe un booléen
        # (l'état coché), qui atterrirait dans `interactif` par hasard.
        self._reload_btn.clicked.connect(lambda: self.refresh(interactif=True))
        top.addWidget(self._reload_btn)
        layout.addLayout(top)

        # Contenu défilant : l'en-tête ci-dessus reste fixe, et les cartes
        # conservent leur hauteur minimale — une barre de défilement apparaît
        # si la fenêtre est trop petite, au lieu de tout comprimer.
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        content = QWidget()
        scroll.setWidget(content)
        cards = QVBoxLayout(content)
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setSpacing(10)
        layout.addWidget(scroll, 1)

        # Ligne : Système · Sauvegardes.
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(self._build_systeme_card(), 2)
        row.addWidget(self._build_backup_card(), 1)
        cards.addLayout(row)

        cards.addWidget(self._build_disks_card())
        cards.addWidget(self._build_smart_card())
        cards.addWidget(self._build_docker_card())
        cards.addWidget(self._build_conteneurs_card())
        cards.addWidget(self._build_f2b_card())
        cards.addWidget(self._build_menage_card())
        # En bas de page (brique 44) : action sensible, visuellement à part.
        cards.addWidget(self._build_redemarrage_card())
        cards.addStretch(1)

    def _build_systeme_card(self) -> QWidget:
        box = QGroupBox("Système")
        box.setMinimumHeight(_MIN_CARD_SMALL)
        v = QVBoxLayout(box)
        v.setSpacing(6)

        self._uptime_label = QLabel("Chargement…")
        self._uptime_label.setWordWrap(True)
        self._uptime_label.setStyleSheet(f"color:{COLORS['text_secondary']};")
        v.addWidget(self._uptime_label)

        ram_row = QHBoxLayout()
        ram_row.addWidget(QLabel("RAM"))
        self._ram_bar = QProgressBar()
        self._style_bar(self._ram_bar, 0, "ok")
        ram_row.addWidget(self._ram_bar, 1)
        self._ram_label = QLabel("—")
        self._ram_label.setStyleSheet(f"color:{COLORS['text_secondary']};")
        ram_row.addWidget(self._ram_label)
        v.addLayout(ram_row)
        return box

    def _build_backup_card(self) -> QWidget:
        box = QGroupBox("Sauvegardes")
        box.setMinimumHeight(_MIN_CARD_SMALL)
        v = QVBoxLayout(box)
        v.setSpacing(6)
        v.addWidget(QLabel("Espace occupé sur le serveur"))
        self._du_label = QLabel("—")
        self._du_label.setStyleSheet(
            f"color:{COLORS['primary']}; font-size:22px; font-weight:700;"
        )
        v.addWidget(self._du_label)
        v.addStretch(1)
        return box

    def _build_disks_card(self) -> QWidget:
        box = QGroupBox("Disques")
        box.setMinimumHeight(_MIN_CARD_TABLE)
        v = QVBoxLayout(box)
        self._disk_tree = self._make_tree(_DISK_HEADERS, stretch_col=0)
        v.addWidget(self._disk_tree)
        return box

    def _build_smart_card(self) -> QWidget:
        """« Disques (état physique) » : usure lue par `smartctl` (core/smart.py).

        La carte d'au-dessus dit si un disque est PLEIN ; celle-ci s'il S'USE.
        Lecture seule, jamais d'invite automatique : sans mot de passe sudo en
        mémoire, elle dit « indisponible », jamais « sain ».
        """
        box = QGroupBox("Disques (état physique)")
        box.setMinimumHeight(_MIN_CARD_SMART)
        self._smart_box = box
        v = QVBoxLayout(box)
        v.setSpacing(6)

        self._smart_resume = QLabel("Chargement…")
        self._smart_resume.setWordWrap(True)
        self._smart_resume.setStyleSheet(f"color:{COLORS['text_secondary']};")
        v.addWidget(self._smart_resume)

        # Commande d'installation de smartmontools : AFFICHÉE, jamais exécutée
        # (une installation de paquet appartient à un parcours, pas à une carte).
        self._smart_install = QLabel(smart.COMMANDE_INSTALLATION)
        self._smart_install.setTextFormat(Qt.PlainText)
        self._smart_install.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._smart_install.setStyleSheet(
            f"color:{COLORS['text_primary']}; background:{COLORS['bg_alt']}; "
            f"font-family:{MONO_FAMILY}; padding:{PAD_V}px;"
        )
        v.addWidget(self._smart_install)
        self._smart_install.setVisible(False)

        # Une ligne par disque, reconstruite à chaque lecture.
        self._smart_lignes = QWidget()
        self._smart_lignes_layout = QVBoxLayout(self._smart_lignes)
        self._smart_lignes_layout.setContentsMargins(0, 0, 0, 0)
        self._smart_lignes_layout.setSpacing(6)
        v.addWidget(self._smart_lignes)

        # Détail dépliable : les compteurs lus, chacun expliqué.
        # Un libellé par disque (reconstruits à chaque lecture), créés par
        # `texte_carte` pour ne pas hériter du cadre de la carte.
        self._smart_detail = CarteRepliable("Détail lu sur chaque disque (survolez une ligne pour une explication)")
        self._smart_detail_contenu = QWidget()
        self._smart_detail_contenu.setStyleSheet("border:none;")
        self._smart_detail_layout = QVBoxLayout(self._smart_detail_contenu)
        self._smart_detail_layout.setContentsMargins(0, 0, 0, 0)
        self._smart_detail.ajouter(self._smart_detail_contenu)
        v.addWidget(self._smart_detail)
        self._smart_detail.setVisible(False)

        # Phrase de prudence, une seule fois en bas de carte.
        self._smart_prudence = QLabel(smart.PHRASE_PRUDENCE)
        self._smart_prudence.setWordWrap(True)
        self._smart_prudence.setStyleSheet(f"color:{COLORS['text_light']};")
        v.addWidget(self._smart_prudence)
        self._smart_prudence.setVisible(False)
        return box

    def _build_docker_card(self) -> QWidget:
        box = QGroupBox("Espace Docker")
        box.setMinimumHeight(_MIN_CARD_TABLE)
        v = QVBoxLayout(box)
        self._docker_tree = self._make_tree(_DOCKER_HEADERS, stretch_col=0)
        # Colonnes chiffrées à la largeur de leur contenu : « Volumes locaux »
        # et « 849,2 Mo (41 %) » ne sont plus coupés sur un 13 pouces.
        entete = self._docker_tree.header()
        entete.setStretchLastSection(False)
        for colonne in range(1, len(_DOCKER_HEADERS)):
            entete.setSectionResizeMode(colonne, QHeaderView.ResizeToContents)
        v.addWidget(self._docker_tree)
        return box

    def _build_conteneurs_card(self) -> QWidget:
        """État applicatif des conteneurs (brique 41) : démon, difficultés, logs.

        Ce que la pastille du Tableau de bord et `docker system df` ne disent
        pas : un conteneur qui vit mais répond mal, qui boucle, qui a été tué,
        et les journaux qui gonflent en silence.
        """
        box = QGroupBox("État des conteneurs")
        box.setMinimumHeight(_MIN_CARD_CONT)
        v = QVBoxLayout(box)
        v.setSpacing(6)

        self._cont_summary = QLabel("Chargement…")
        self._cont_summary.setWordWrap(True)
        self._cont_summary.setStyleSheet(f"color:{COLORS['text_secondary']};")
        v.addWidget(self._cont_summary)

        self._cont_tree = self._make_tree(_CONT_HEADERS, stretch_col=0)
        self._cont_tree.setVisible(False)  # n'apparaît que s'il y a des difficultés
        v.addWidget(self._cont_tree)

        logs_title = QLabel("Journaux de conteneurs les plus volumineux")
        logs_title.setStyleSheet(f"color:{COLORS['text_light']}; margin-top:4px;")
        v.addWidget(logs_title)

        self._logs_label = QLabel("—")
        self._logs_label.setWordWrap(True)
        self._logs_label.setStyleSheet(f"color:{COLORS['text_secondary']};")
        v.addWidget(self._logs_label)

        self._logs_tree = self._make_tree(_LOGS_HEADERS, stretch_col=0)
        self._logs_tree.setVisible(False)
        v.addWidget(self._logs_tree)

        # Renvois vers les gestes existants (n'apparaissent que si un journal est
        # gros) : vider (Dépannage) pour le relief immédiat, rotation (Audit) pour
        # le correctif durable. On ne duplique aucun geste — chacun reste là où il
        # est expliqué.
        self._logs_routes = QWidget()
        routes = QHBoxLayout(self._logs_routes)
        routes.setContentsMargins(0, 0, 0, 0)
        # Visibilité (donc pertinence) décidée à chaque RENDU (`_render_logs`),
        # JAMAIS au build : Dépannage (order 64) et Audit (order 66) naissent
        # APRÈS Santé (order 60), donc `page_exists(...)` serait faux ICI et les
        # boutons resteraient masqués à jamais, même sur un gros journal — même
        # piège que le bouton « guide » du redémarrage (brique 44). Au moment
        # d'un rendu, toutes les pages sont en place et le verdict est juste.
        self._logs_vider_btn = QPushButton("Vider un journal (Dépannage)")
        apply_button_style_to_widget(self._logs_vider_btn, "secondary")
        self._logs_vider_btn.clicked.connect(
            lambda: self._services.open_page("depannage")
        )
        self._logs_vider_btn.setVisible(False)
        routes.addWidget(self._logs_vider_btn)
        self._logs_rotation_btn = QPushButton("Configurer la rotation (Audit)")
        apply_button_style_to_widget(self._logs_rotation_btn, "primary")
        self._logs_rotation_btn.clicked.connect(
            lambda: self._services.open_page("audit")
        )
        self._logs_rotation_btn.setVisible(False)
        routes.addWidget(self._logs_rotation_btn)
        routes.addStretch(1)
        self._logs_routes.setVisible(False)
        v.addWidget(self._logs_routes)
        return box

    def _build_f2b_card(self) -> QWidget:
        box = QGroupBox("fail2ban")
        box.setMinimumHeight(_MIN_CARD_F2B)
        v = QVBoxLayout(box)
        v.setSpacing(6)

        top = QHBoxLayout()
        self._f2b_summary = QLabel("Chargement…")
        self._f2b_summary.setWordWrap(True)
        self._f2b_summary.setStyleSheet(f"color:{COLORS['text_secondary']};")
        top.addWidget(self._f2b_summary, 1)
        self._f2b_btn = QPushButton("Gérer fail2ban…")
        apply_button_style_to_widget(self._f2b_btn, "secondary")
        self._f2b_btn.clicked.connect(self._open_f2b_dialog)
        self._f2b_btn.setEnabled(False)
        top.addWidget(self._f2b_btn)
        v.addLayout(top)

        self._f2b_tree = self._make_tree(_F2B_HEADERS, stretch_col=0)
        self._f2b_tree.setVisible(False)  # apparaît seulement s'il y a des bans
        v.addWidget(self._f2b_tree)
        return box

    def _build_menage_card(self) -> QWidget:
        box = QGroupBox("Faire le ménage (Docker)")
        box.setMinimumHeight(_MIN_CARD_MENAGE)
        v = QVBoxLayout(box)
        v.setSpacing(6)
        hint = QLabel(
            "Chaque bouton liste d'abord ce qui sera supprimé, puis demande "
            "confirmation. Les volumes et les images actives ne sont jamais touchés."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color:{COLORS['text_light']};")
        v.addWidget(hint)

        buttons = QHBoxLayout()
        self._btn_exited = QPushButton("Conteneurs arrêtés")
        apply_button_style_to_widget(self._btn_exited, "warning")
        self._btn_exited.clicked.connect(self._prune_exited)
        buttons.addWidget(self._btn_exited)

        self._btn_dangling = QPushButton("Images orphelines")
        apply_button_style_to_widget(self._btn_dangling, "warning")
        self._btn_dangling.clicked.connect(self._prune_dangling)
        buttons.addWidget(self._btn_dangling)

        self._btn_builder = QPushButton("Cache de build")
        apply_button_style_to_widget(self._btn_builder, "warning")
        self._btn_builder.clicked.connect(self._prune_builder)
        buttons.addWidget(self._btn_builder)
        buttons.addStretch(1)
        v.addLayout(buttons)

        # Désactivés tant qu'on n'a rien listé.
        for btn in (self._btn_exited, self._btn_dangling, self._btn_builder):
            btn.setEnabled(False)
            btn.setToolTip("rien à nettoyer")
        return box

    def _build_redemarrage_card(self) -> QWidget:
        """« Redémarrer le serveur » (brique 44) : reboot + déverrouillage piloté.

        L'avertissement affiché dépend d'une détection en LECTURE SEULE, sans
        sudo (jamais d'invite au chargement de la page) : racine chiffrée ?
        déverrouillage distant prêt ? Le clic fait `confirm_action` +
        `preparer_sudo` comme les autres actions sensibles de cette page, puis
        passe la main au contrôleur (`self._services.redemarrage`), qui pilote
        l'attente/le déverrouillage/la reconnexion et ne rend ici que la
        progression — voir `ui/redemarrage_controleur.py`.
        """
        box = QGroupBox("Redémarrer le serveur")
        box.setMinimumHeight(_MIN_CARD_REDEM)
        v = QVBoxLayout(box)
        v.setSpacing(6)

        self._redem_avertissement = QLabel("Chargement…")
        self._redem_avertissement.setWordWrap(True)
        self._redem_avertissement.setStyleSheet(f"color:{COLORS['text_secondary']};")
        v.addWidget(self._redem_avertissement)

        # « Redémarrage requis » après une mise à jour système (lu par `_on_apt`).
        # Ajouté au layout AVANT d'être masqué (règle de parentage).
        self._redem_maj = QLabel("")
        self._redem_maj.setTextFormat(Qt.PlainText)  # noms de paquets bruts
        self._redem_maj.setWordWrap(True)
        self._redem_maj.setStyleSheet(f"color:{COLORS['danger']}; font-weight:600;")
        v.addWidget(self._redem_maj)
        self._redem_maj.setVisible(False)

        self._redem_guide_btn = QPushButton("Mettre en place le déverrouillage distant →")
        apply_button_style_to_widget(self._redem_guide_btn, "secondary")
        self._redem_guide_btn.clicked.connect(
            lambda: self._services.open_page("installation", parcours_id="base_saine")
        )
        # Visibilité (donc pertinence) décidée à chaque RENDU, pas au build : la
        # page « installation » (order 80) naît APRÈS Santé (order 60), donc
        # `page_exists("installation")` serait faux ici et le bouton naîtrait
        # désactivé à tort — exactement le cas « chiffré sans dropbear ».
        # `_render_redemarrage` tranche une fois toutes les pages en place.
        self._redem_guide_btn.setVisible(False)  # seulement pour CAS_SANS_DROPBEAR
        v.addWidget(self._redem_guide_btn)

        # Adresse du dropbear, si différente de la connexion normale (le DHCP
        # de l'initramfs — busybox — peut obtenir une IP différente de celle
        # du système une fois démarré ; voir le chapitre du parcours « Base
        # saine »). Backend déjà prêt pour ça (`dropbear_host`, brique 44) :
        # ce bouton est le seul endroit de l'appli qui l'expose. DERNIER
        # recours dans la doc du parcours : l'IP fixe dans l'initramfs (étape
        # « Fixer l'adresse réseau »), éventuellement complétée par une
        # réservation DHCP dans la box, passe avant ; ce bouton n'entre en jeu
        # que si elles ne suffisent pas ET que
        # l'adresse observée est stable d'un redémarrage à l'autre.
        self._redem_ip_btn = QPushButton("Adresse du déverrouillage…")
        apply_button_style_to_widget(self._redem_ip_btn, "secondary")
        self._redem_ip_btn.setToolTip(
            "Dernier recours (chapitre « Base saine ») : seulement si le "
            "dropbear répond sur une IP différente mais STABLE, malgré l'IP "
            "fixe et la réservation DHCP. Hors réseau local "
            "(VPN, accès distant), une règle de renvoi du port doit aussi être "
            "ajoutée dans la box."
        )
        self._redem_ip_btn.clicked.connect(self._on_edit_dropbear_host)
        self._redem_ip_btn.setVisible(False)  # seulement si le déverrouillage est configuré
        v.addWidget(self._redem_ip_btn)

        # Gestion des clés du déverrouillage distant (brique 46) : jusqu'ici,
        # une SEULE clé pouvait déverrouiller à distance — celle posée par le
        # PC qui a fait le parcours « Base saine ». Ce bouton ouvre un
        # dialogue calqué sur « Clés SSH autorisées » de Sécurité (brique 33)
        # pour en autoriser d'autres (un autre PC) ou en révoquer. Visible dès
        # que le disque est chiffré : utile même AVANT que ce PC-ci ait sa
        # propre clé autorisée (`_redem_cle_pc_ok`), pour préparer ou
        # inspecter ce qu'un autre PC a déjà déposé.
        self._redem_cles_btn = QPushButton("Gérer les clés du déverrouillage…")
        apply_button_style_to_widget(self._redem_cles_btn, "secondary")
        self._redem_cles_btn.clicked.connect(self._on_gerer_cles_dropbear)
        self._redem_cles_btn.setVisible(False)  # seulement si le disque est chiffré
        v.addWidget(self._redem_cles_btn)

        self._redem_progress = QLabel("")
        self._redem_progress.setWordWrap(True)
        self._redem_progress.setVisible(False)  # seulement pendant une séquence en cours
        v.addWidget(self._redem_progress)

        row = QHBoxLayout()
        self._redem_btn = QPushButton("Redémarrer le serveur")
        apply_button_style_to_widget(self._redem_btn, "danger")
        self._redem_btn.clicked.connect(self._on_reboot_click)
        row.addWidget(self._redem_btn)
        row.addStretch(1)
        v.addLayout(row)

        controleur = getattr(self._services, "redemarrage", None)
        if controleur is not None:
            controleur.progression.connect(self._on_redem_progression)
            controleur.termine.connect(self._on_redem_termine)
        return box

    def _make_tree(self, headers: list[str], stretch_col: int) -> QTreeWidget:
        tree = QTreeWidget()
        tree.setColumnCount(len(headers))
        tree.setHeaderLabels(headers)
        tree.setStyleSheet(get_table_style())
        tree.setRootIsDecorated(False)
        tree.setSelectionMode(QAbstractItemView.NoSelection)
        tree.setFocusPolicy(Qt.NoFocus)
        tree.setMaximumHeight(190)
        header = tree.header()
        header.setSectionResizeMode(stretch_col, QHeaderView.Stretch)
        return tree

    def _style_bar(self, bar: QProgressBar, pct: int, level: str) -> None:
        """Configure une barre de progression colorée selon le niveau."""
        pct = max(0, min(100, int(pct)))
        bar.setRange(0, 100)
        bar.setValue(pct)
        bar.setFormat(f"{pct} %")
        bar.setTextVisible(True)
        color = _LEVEL_COLOR.get(level, COLORS["success"])
        # Barre fine en pilule, pourcentage écrit à droite HORS de la barre
        # (centré dessus, il devenait illisible sous le remplissage coloré).
        bar.setStyleSheet(
            f"QProgressBar {{ border:none; border-radius:4px; "
            f"background:{COLORS['bg_alt']}; text-align:right; "
            f"color:{COLORS['text_secondary']}; font-size:12px; "
            f"min-height:8px; max-height:8px; margin:5px 44px 5px 0px; }}"
            f"QProgressBar::chunk {{ background:{color}; border-radius:4px; }}"
        )

    # ------------------------------------------------- cycle de vie de la page
    def showEvent(self, event):
        super().showEvent(event)
        if not self._integree:
            self.refresh()

    # ------------------------------------------------ points d'attention
    def alertes(self) -> list[tuple[str, str, str]]:
        """Points d'attention triés : [(niveau, texte, onglet)], le pire d'abord."""
        return trier_alertes(self._alertes)

    def _noter_alerte(self, cle: str, niveau: str, texte: str, onglet: str) -> None:
        """Retient (ou oublie, niveau « ok ») un point d'attention ; signale le changement."""
        avant = self._alertes.get(cle)
        if niveau in _RANG_NIVEAU:
            self._alertes[cle] = (niveau, texte, onglet)
        else:
            self._alertes.pop(cle, None)
        if self._alertes.get(cle) != avant:
            self.alertes_changees.emit()

    def _on_ssh_state(self, state: str):
        # Coupure ou autre serveur : les points d'attention de l'ancienne
        # connexion ne doivent pas rester affichés dans le verdict.
        if self._alertes:
            self._alertes.clear()
            self.alertes_changees.emit()
        if state == "connecté":
            # Nouvelle connexion (peut-être un autre serveur) : l'état
            # physique des disques sera relu une fois. Une lecture restée en
            # vol sous l'ancienne connexion ne doit ni bloquer la nouvelle
            # (`_smart_en_cours`), ni s'afficher à sa place (génération).
            self._smart_lu = False
            self._smart_en_cours = False
            self._smart_generation += 1
            serveur = self._signature_serveur()
            if serveur != self._smart_serveur:
                # Autre serveur : « sdb » n'y est plus le même disque. On
                # oublie les niveaux connus, sans quoi un disque sain d'ici
                # « réparerait » dans l'historique le disque malade de là-bas.
                for cle in [c for c in self._seuils_connus if c.startswith("smart:")]:
                    del self._seuils_connus[cle]
                self._smart_serveur = serveur
            self.refresh()

    def _signature_serveur(self) -> tuple:
        """Identité du serveur connecté (hôte, port, compte), pour l'historique."""
        return (str(self._config.get("host") or ""),
                str(self._config.get("port") or ""),
                str(self._config.get("user") or ""))

    # ------------------------------------------------------------ rafraîchir
    def refresh(self, interactif: bool = False):
        """Relance toutes les commandes d'état (async). Ignoré si déconnecté.

        `interactif` = l'utilisateur a cliqué « Rafraîchir ». C'est la seule
        occasion où l'on s'autorise à demander le mot de passe sudo : à
        l'ouverture de la page ou à la reconnexion, un dialogue surgirait tout
        seul (et bloquerait `--fake --smoke`).
        """
        if not self._ssh.is_connected():
            return

        # Une nouvelle campagne ne conserve jamais un ancien vert pendant que
        # les deux lectures Docker sont encore en vol.
        self._daemon_actif = None
        self._inspect_disponible = None
        self._render_conteneurs()

        self._ssh.run_async(build_uptime_cmd(), self._on_uptime)
        self._ssh.run_async(build_free_cmd(), self._on_free)
        self._ssh.run_async(build_df_cmd(), self._on_df)
        self._ssh.run_async(build_docker_df_cmd(), self._on_docker_df)
        # Taille du dossier où les sauvegardes partent VRAIMENT (disque externe
        # compris) : le réglage interne brut donnait une taille fausse (12/12/2026).
        self._ssh.run_async(build_du_cmd(destination_sauvegarde(self._config).dir), self._on_du)
        self._ssh.run_async(build_ps_exited_cmd(), self._on_exited)
        self._ssh.run_async(build_image_dangling_cmd(), self._on_dangling)

        # Fail2ban : nécessite sudo (la commande porte déjà « sudo sh -c … »).
        # Sur un clic « Rafraîchir », on peut réclamer le mot de passe ; sur un
        # rafraîchissement automatique, jamais — la carte dit « indisponible »
        # tant que le mot de passe n'a pas été donné une fois dans la session.
        cmd = build_status_cmd()
        if interactif:
            a_lancer, entree = preparer_sudo(self, cmd, self._ssh)
        else:
            a_lancer, entree = sudo_si_disponible(cmd, self._ssh)
        if a_lancer is not None:
            self._ssh.run_async(a_lancer, self._on_f2b, input_data=entree)
        else:
            self._f2b_sans_droits()

        # Mises à jour système (brique 22) : lecture SANS sudo, donc jamais
        # d'invite. Plus de carte ici depuis le 08/11/2026 (le détail vit dans
        # la page Mises à jour, où mène la vignette d'accueil) : la lecture
        # sert la vignette, l'historique et l'alerte « redémarrage requis » de
        # la carte Redémarrer. Santé est préchargée à la connexion, c'est donc
        # elle qui fait apparaître la vignette sans ouvrir Mises à jour.
        if bool(self._config.get("apt_check_enabled")):
            self._ssh.run_async(apt.build_etat_cmd(), self._on_apt)
        else:
            self._redem_maj.setVisible(False)

        # Micrologiciels (brique 43) : lecture SANS sudo. On ne construit pas de
        # carte ici (elle vit dans la page Mises à jour), seulement le chip
        # d'accueil, jumeau de celui de l'APT. Gated par la même clé de profil.
        if bool(self._config.get("fwupd_check_enabled")):
            self._ssh.run_async(fwupd.build_etat_cmd(), self._on_fwupd)

        # État physique des disques (S.M.A.R.T.) : root obligatoire, même
        # motif que fail2ban — `preparer_sudo` sur un clic, `sudo_si_disponible`
        # en automatique. Une seule lecture automatique par connexion.
        self._lancer_smart(interactif)

        # Santé des conteneurs (brique 41). Démon et inspection : sans sudo.
        self._ssh.run_async(build_daemon_cmd(), self._on_daemon)
        self._ssh.run_async(build_docker_inspect_cmd(), self._on_inspect)

        # Redémarrer le serveur (brique 44) : détection LUKS SANS sudo, toujours
        # — même en automatique, jamais d'invite (voir la règle des lectures
        # automatiques, CLAUDE.md §Root/sudo).
        self._ssh.run_async(redemarrage.build_detect_luks_cmd(), self._on_detect_luks)

        # Détection dropbear : a besoin de sudo (dossier `install -d -m 700`,
        # constaté le 17/08/2026 — voir la docstring de
        # `build_detect_dropbear_cmd`), même motif que fail2ban/logs juste
        # au-dessus : `preparer_sudo` sur un clic, `sudo_si_disponible` en
        # automatique — jamais de dialogue surprise. Une détection ratée
        # retombe sur « pas prêt », déjà le côté prudent (voir
        # `redemarrage.avertissement`).
        cmd_dropbear = redemarrage.build_detect_dropbear_cmd()
        if interactif:
            a_lancer, entree = preparer_sudo(self, cmd_dropbear, self._ssh)
        else:
            a_lancer, entree = sudo_si_disponible(cmd_dropbear, self._ssh)
        if a_lancer is not None:
            self._ssh.run_async(a_lancer, self._on_detect_dropbear, input_data=entree)
        else:
            # Pas de sudo sans demander : on n'a RIEN lu, ce n'est pas un
            # « non ». Le confondre avec « pas en place » faisait afficher
            # « pas configuré » à chaque lancement de l'appli (29/10/2026).
            self._redem_dropbear_ok = None
            self._redem_cle_pc_ok = False
            self._render_redemarrage()

        # Taille des journaux : dossier root, donc même motif sudo que fail2ban —
        # `preparer_sudo` sur un clic (le mot de passe est déjà en mémoire si
        # fail2ban vient de le demander), `sudo_si_disponible` en automatique.
        cmd_logs = build_container_logs_cmd()
        if interactif:
            a_lancer, entree = preparer_sudo(self, cmd_logs, self._ssh)
        else:
            a_lancer, entree = sudo_si_disponible(cmd_logs, self._ssh)
        if a_lancer is not None:
            self._ssh.run_async(a_lancer, self._on_logs, input_data=entree)
        else:
            self._logs_indisponible()

    # -------------------------------------------- redémarrer le serveur (44)
    def _on_detect_luks(self, result):
        """Une détection qui a carrément ÉCHOUÉ (code ≠ 0) vaut « inconnu » —
        traité comme chiffré (le côté prudent, tableau §4 de la brique) : on
        ne rassure JAMAIS à tort avec « reviendra seul ». Un texte reçu mais
        ambigu retombe, lui, sur le défaut de `parse_luks_racine` (False) —
        voir sa docstring.
        """
        self._redem_luks = (
            True if result.exit_code != 0 else redemarrage.parse_luks_racine(result.stdout)
        )
        self._render_redemarrage()

    def _on_detect_dropbear(self, result):
        """Prêt seulement si le serveur ET la config de CE PC le sont.

        Le serveur peut porter dropbear-initramfs sans que ce PC ait la clé
        privée / le port correspondants (config non renseignée, ou brique 45
        pas encore passée) : sans ce second critère, la carte rassurerait à
        tort avec le message « tape ta passphrase ici » alors que
        l'orchestration ne pourrait pas s'y connecter.

        Contrôle croisé (plusieurs PC sur un même serveur) : l'empreinte de la
        clé du profil doit figurer parmi les clés lues sur le serveur. Sinon le
        déverrouillage existe, mais pour un autre poste — cas distinct
        (`CAS_CLE_ABSENTE`), avec son propre message.
        """
        pret_serveur = result.exit_code == 0 and redemarrage.parse_dropbear_pret(result.stdout)
        self._redem_dropbear_ok = pret_serveur
        if pret_serveur:
            self._completer_profil_dropbear(result.stdout)
            self._epingler_cles_dropbear(result.stdout)
        empreinte = ""
        chemin_cle = str(self._config.get("dropbear_key_path") or "").strip()
        if pret_serveur and deverrouillage.deverrouillage_configure(self._config):
            empreinte = empreinte_cle_locale(chemin_cle)
        self._redem_cle_pc_ok = redemarrage.cle_locale_autorisee(result.stdout, empreinte)
        # L'empreinte vient du `.pub` en priorité : elle peut correspondre alors
        # que la clé PRIVÉE, seule utile pour se connecter, a disparu du PC.
        self._redem_fichier_cle_ok = bool(chemin_cle) and os.path.isfile(chemin_cle)
        self._redem_cle_hote_ok = self._cle_hote_dropbear_connue()
        self._render_redemarrage()

    def _hotes_dropbear(self) -> list[str]:
        """Hôtes sous lesquels le dropbear peut être joint : celui réglé pour le
        déverrouillage, celui de la connexion ouverte, l'hôte et son repli."""
        hote_profil = str(self._config.get("host") or "")
        hotes = [deverrouillage.cible_depuis_config(self._config, hote_profil).host]
        obtenir = getattr(self._ssh, "cible_connectee", None)
        cible = obtenir() if callable(obtenir) else None
        if cible:
            hotes.append(deverrouillage.cible_depuis_config(self._config, cible[0]).host)
        # Toutes les adresses de ce serveur : au retour, dropbear est cherché
        # sur chacune (l'adresse publique hors de chez soi, la locale sinon).
        hotes += [hote_profil, str(self._config.get("alt_host") or "")]
        return [h.strip() for h in hotes if h and h.strip()]

    def _cle_hote_dropbear_connue(self) -> bool:
        """La clé d'hôte du dropbear est-elle déjà retenue sur ce PC ?"""
        from core.ssh import FakeSshService

        if isinstance(self._ssh, FakeSshService):
            return True   # simulation : le magasin réel de ce PC n'est pas lu
        port = int(self._config.get("dropbear_port") or 0)
        return deverrouillage.cle_hote_connue(self._hotes_dropbear(), port)

    def _epingler_cles_dropbear(self, sortie: str):
        """Retient les clés d'HÔTE de dropbear lues sur le serveur par la
        connexion normale (relecture sécurité du 21/12/2026) : le premier
        déverrouillage ne fait plus confiance à la première clé venue, il
        n'envoie la passphrase qu'à celle-ci. Écriture purement locale."""
        from core.ssh import FakeSshService

        if isinstance(self._ssh, FakeSshService):
            return   # simulation : ne jamais toucher au magasin réel de ce PC
        cles = redemarrage.parse_cles_hote_dropbear(sortie)
        port = int(self._config.get("dropbear_port") or 0)
        if not cles or port <= 0:
            return
        if deverrouillage.epingler_cles_hote(self._hotes_dropbear(), port, cles):
            journal.info("Clé d'hôte du déverrouillage distant relue sur le serveur et retenue.")

    def _completer_profil_dropbear(self, sortie: str):
        """Renseigne `dropbear_*` du profil si une clé de CE PC est autorisée.

        Cas « plusieurs PC » : sur le 2e PC, l'étape « Déposer votre clé dans
        l'initramfs » du parcours se croit déjà faite (le fichier du serveur
        n'est pas vide, grâce au 1er PC) et son action — la seule qui écrit
        `dropbear_key_path`/`dropbear_port` — n'est jamais exécutée. Même chose
        quand la clé est ajoutée depuis « Gérer les clés du déverrouillage… ».
        On cherche donc, parmi TOUTES les clés privées connues du profil, celle
        que dropbear autorise. Écriture purement locale (profil de ce PC), rien
        n'est envoyé au serveur.
        """
        # La clé déjà configurée passe en premier : on ne la remplace que si
        # elle n'est plus autorisée côté serveur.
        champs = ("dropbear_key_path",) + tuple(
            c for c in CHAMPS_CHEMIN_CLE if c != "dropbear_key_path"
        )
        chemins = [str(self._config.get(champ) or "") for champ in champs]
        # Puis les paires rangées sur ce PC sans être citées par le profil : une
        # clé générée depuis la page Sécurité pour le déverrouillage reste dans
        # son dossier sans toucher à `dropbear_key_path` (constaté le
        # 29/10/2026). Dossier neuf `~/.ssh/gestionnaire_serveur` d'abord, puis
        # les emplacements des anciennes versions. Seuls les `.pub` sont lus.
        chemins += cles_privees_des_dossiers(dossiers_cles_connus(dossier_donnees()))
        chemin = redemarrage.chemin_cle_autorisee(sortie, empreintes_locales(chemins))
        if not chemin:
            return
        port_actuel = int(self._config.get("dropbear_port") or 0)
        port = port_actuel or redemarrage.parse_dropbear_port(sortie) or PORT_DROPBEAR
        cle_actuelle = str(self._config.get("dropbear_key_path") or "").strip()
        if chemin == cle_actuelle and port == port_actuel:
            return
        self._config.set("dropbear_key_path", chemin)
        self._config.set("dropbear_port", port)
        evenement = getattr(self._services, "evenement", None)
        if callable(evenement):
            evenement(redemarrage.DESTINATION_REDEMARRAGE, "Déverrouillage distant reconnu pour ce PC",
                      "info", "La clé de ce PC est autorisée sur le serveur : le profil a été complété.")

    def _render_redemarrage(self):
        cas = redemarrage.avertissement(
            self._redem_luks, self._redem_dropbear_ok, self._redem_cle_pc_ok,
            self._redem_fichier_cle_ok,
        )
        self._redem_cas = cas
        texte, niveau = _REDEM_TEXTES[cas]
        if cas == redemarrage.CAS_PRET and not self._redem_cle_hote_ok:
            texte = f"{texte} {_REDEM_NOTE_CLE_HOTE}"
        self._redem_avertissement.setStyleSheet(
            f"color:{_LEVEL_TEXT_COLOR.get(niveau, COLORS['text_secondary'])};"
        )
        self._redem_avertissement.setText(texte)
        # Le renvoi n'apparaît que si la page « installation » existe vraiment
        # (elle est construite après Santé, cf. `_build_redemarrage_card`) :
        # mieux vaut pas de bouton qu'un bouton mort, l'avertissement dit déjà quoi faire.
        self._redem_guide_btn.setVisible(
            cas == redemarrage.CAS_SANS_DROPBEAR
            and self._services.page_exists("installation")
        )
        self._redem_ip_btn.setVisible(deverrouillage.deverrouillage_configure(self._config))
        # Contrairement à `_redem_ip_btn` (qui suppose déjà une clé configurée
        # sur CE PC), la gestion des clés a un sens dès que le disque est
        # chiffré — y compris pour préparer le déverrouillage AVANT que ce PC
        # ait sa propre clé (`_redem_cle_pc_ok`).
        self._redem_cles_btn.setVisible(self._redem_luks)

    def _on_gerer_cles_dropbear(self):
        if not self._require_connected():
            return
        evenement = getattr(self._services, "evenement", None)
        DialogClesDropbear(self, self._ssh, self._config,
                          evenement if callable(evenement) else None).exec()
        self.refresh(interactif=False)  # ré-exerce juste la détection LUKS/dropbear

    def _on_edit_dropbear_host(self):
        """Modifie `dropbear_host` (brique 44) : le seul recours si l'IP du
        dropbear-initramfs diffère de celle du système une fois démarré (DHCP
        de l'initramfs différent — voir le chapitre du parcours « Base
        saine »). Vide = même adresse que la connexion normale (comportement
        par défaut, inchangé).
        """
        host_normal = str(self._config.get("host") or "")
        actuel = (self._config.get("dropbear_host") or "").strip() or host_normal
        valeur, ok = QInputDialog.getText(
            self,
            "Adresse du déverrouillage distant",
            "IP ou nom d'hôte du dropbear-initramfs\n"
            "(vide, ou identique à la connexion normale, pour revenir au réglage par défaut) :",
            QLineEdit.Normal,
            actuel,
        )
        if not ok:
            return
        nouvelle = deverrouillage.normaliser_dropbear_host(valeur, host_normal)
        self._config.set("dropbear_host", nouvelle)
        evenement = getattr(self._services, "evenement", None)
        if callable(evenement):
            detail = f"→ {nouvelle}" if nouvelle else "réinitialisée (même adresse que la connexion normale)"
            evenement(redemarrage.DESTINATION_REDEMARRAGE, "Adresse du déverrouillage modifiée", "info", detail)

    def _on_reboot_click(self):
        """Vérifie le déverrouillage distant MAINTENANT, puis confirme.

        Avant le 24/12/2026, la confirmation reprenait le dernier état lu par
        un rafraîchissement de la page : périmé (clé retirée entre-temps), ou
        « pas encore vérifié » faute de sudo — on pouvait alors redémarrer un
        serveur chiffré sans savoir si ce PC saurait le déverrouiller. Le
        redémarrage demande de toute façon sudo : le mot de passe est saisi
        ICI (geste explicite), la détection est relancée avec, et la
        confirmation montre l'état tout juste lu (serveur prêt, clé de ce PC
        autorisée, fichier de la clé présent, clé d'hôte connue).
        """
        if not self._require_connected():
            return
        controleur = getattr(self._services, "redemarrage", None)
        if (controleur is not None and controleur.en_cours()) or self._redem_verif_en_cours:
            return
        cmd_dropbear = redemarrage.build_detect_dropbear_cmd()
        a_lancer, entree = preparer_sudo(self, cmd_dropbear, self._ssh)
        if a_lancer is None:
            return  # saisie du mot de passe sudo annulée : rien n'est lu ni envoyé

        self._redem_verif_en_cours = True
        self._redem_btn.setEnabled(False)
        self._redem_progress.setStyleSheet(f"color:{COLORS['text_secondary']};")
        self._redem_progress.setText("Vérification du déverrouillage distant avant le redémarrage…")
        self._redem_progress.setVisible(True)
        recus: dict[str, object] = {}

        def apres(nom: str, traiter):
            def rappel(result):
                traiter(result)
                recus[nom] = result
                if len(recus) == 2:
                    self._fin_verification_avant_redemarrage(a_lancer, recus["dropbear"])
            return rappel

        self._ssh.run_async(redemarrage.build_detect_luks_cmd(),
                            apres("luks", self._on_detect_luks))
        self._ssh.run_async(a_lancer, apres("dropbear", self._on_detect_dropbear),
                            input_data=entree)

    def _fin_verification_avant_redemarrage(self, cmd_dropbear: str, result_dropbear):
        """Les deux détections sont revenues : confirmer avec l'état frais.

        Une lecture qui n'a pas pu se faire (mot de passe sudo refusé,
        connexion coupée) n'est PAS un « non configuré » : on le dit et on
        s'arrête là, sans proposer de redémarrer sur un état inconnu.
        """
        from core.ssh import est_refus_sudo

        self._redem_verif_en_cours = False
        self._redem_btn.setEnabled(True)
        if not self._ssh.is_connected():
            self._redem_progress.setVisible(False)
            return  # connexion perdue pendant la vérification : rien n'est envoyé
        code = getattr(result_dropbear, "exit_code", -1)
        stderr = getattr(result_dropbear, "stderr", "") or ""
        if code == -1 or est_refus_sudo(cmd_dropbear, stderr):
            self._redem_dropbear_ok = None   # « je ne sais pas », pas « non »
            self._redem_cle_pc_ok = False
            self._render_redemarrage()
            self._redem_progress.setStyleSheet(f"color:{COLORS['danger']};")
            self._redem_progress.setText(
                "Vérification du déverrouillage distant impossible (mot de passe "
                "sudo refusé ou connexion interrompue) : le redémarrage n'a pas "
                "été envoyé. Réessayez."
            )
            return
        self._redem_progress.setVisible(False)
        self._confirmer_redemarrage()

    def _confirmer_redemarrage(self):
        controleur = getattr(self._services, "redemarrage", None)
        if controleur is not None and controleur.en_cours():
            return
        description = _REDEM_CONFIRMATIONS.get(
            self._redem_cas, _REDEM_CONFIRMATIONS[redemarrage.CAS_SANS_DROPBEAR]
        )
        if self._redem_cas == redemarrage.CAS_PRET and not self._redem_cle_hote_ok:
            description = f"{description}\n\n{_REDEM_NOTE_CLE_HOTE}"
        cmd = redemarrage.build_reboot_cmd()
        if not confirm_action(self, "Redémarrer le serveur", description, cmd, danger=True):
            return
        a_lancer, entree = preparer_sudo(self, cmd, self._ssh)
        if a_lancer is None:
            return  # saisie du mot de passe sudo annulée : rien n'est envoyé

        if controleur is None:
            # Socle défensif sans contrôleur : la commande part quand même,
            # simplement sans la suite pilotée (attente/déverrouillage/reconnexion).
            self._ssh.run_async(a_lancer, lambda _r: None, input_data=entree)
            return

        self._redem_btn.setEnabled(False)
        self._redem_avertissement.setVisible(False)
        self._redem_guide_btn.setVisible(False)
        self._redem_progress.setStyleSheet(f"color:{COLORS['text_secondary']};")
        self._redem_progress.setText("Envoi de la demande de redémarrage…")
        self._redem_progress.setVisible(True)
        controleur.lancer(a_lancer, entree,
                          tenter_deverrouillage=(self._redem_cas == redemarrage.CAS_PRET))

    def _on_redem_progression(self, niveau: str, texte: str):
        self._redem_progress.setStyleSheet(f"color:{NIVEAU_COLORS.get(niveau, COLORS['text_secondary'])};")
        self._redem_progress.setText(texte)

    def _on_redem_termine(self):
        self._redem_btn.setEnabled(True)
        self._redem_avertissement.setVisible(True)
        self._redem_progress.setVisible(False)
        self.refresh()  # ré-exerce la détection ; no-op silencieux si déconnecté

    # ------------------------------------------------- mises à jour système
    def _on_apt(self, result):
        """Pousse la vignette d'accueil APT et l'alerte « redémarrage requis ».

        Une sortie illisible reste « inconnu », pas « 0 ». Le détail (compteurs,
        fraîcheur de l'index, liste des paquets) est dans la page Mises à jour.
        """
        if result.exit_code != 0:
            self._redem_maj.setVisible(False)
            self._services.set_status_chip(
                "apt", "Système : lecture APT impossible", "warning"
            )
            return
        etat = apt.parse_etat(result.stdout)
        niveau = apt.niveau_chip(etat)

        # Alerte dans la carte « Redémarrer le serveur » : c'est là qu'est le
        # geste qui y répond. Les paquets en cause sont donnés en clair.
        if etat.reboot:
            paquets = ", ".join(etat.reboot_paquets)
            self._redem_maj.setText(
                "Une mise à jour système demande un redémarrage du serveur"
                + (f" ({paquets})." if paquets else ".")
            )
        self._redem_maj.setVisible(bool(etat.reboot))

        self._services.set_status_chip(
            "apt", f"Système : {apt.resume_court(etat)}", niveau
        )
        # Historique (brique 24) : le passage à « redémarrage requis » est un
        # fait marquant ; l'état stable, lui, ne se réécrit pas à chaque
        # rafraîchissement (même règle que les seuils disque/RAM).
        precedent = self._seuils_connus.get("apt_reboot")
        actuel = "probleme" if etat.reboot else "ok"
        self._seuils_connus["apt_reboot"] = actuel
        if precedent is not None and precedent != actuel and etat.reboot:
            evenement = getattr(self._services, "evenement", None)
            if evenement is not None:
                evenement(redemarrage.DESTINATION_REDEMARRAGE, "Redémarrage du serveur requis", "info",
                          "suite à une mise à jour système")

    def _on_fwupd(self, result):
        """Pousse le chip d'accueil « Firmware » (jumeau du chip APT, brique 43).

        Aucune carte sur la page Santé (elle vit dans Mises à jour) : seulement
        le badge. Sur un serveur sans fwupd (`outil_absent`), on n'affiche AUCUN
        chip — un « Firmware : inconnu » permanent serait du bruit inutile.
        """
        etat = fwupd.parse_etat(result.stdout)
        if etat.outil_absent:
            return
        self._services.set_status_chip(
            "firmware", f"Firmware : {fwupd.resume_court(etat)}",
            fwupd.niveau_chip(etat)
        )

    # -------------------------------------------------------- cartes d'état
    def memoire_recue(self, result):
        """Sortie de `free -m` lue par le sondage groupé du Tableau de bord."""
        self._on_free(result)

    def _on_uptime(self, result):
        if result.exit_code == 0:
            self._uptime_label.setText(parse_uptime(result.stdout) or "(vide)")
            self.allumage_lu.emit(duree_allumage(result.stdout))
        else:
            self._uptime_label.setText("uptime indisponible (voir le journal).")

    def _on_free(self, result):
        if result.exit_code != 0:
            self._ram_label.setText("indisponible")
            return
        used, total = parse_free(result.stdout)
        pct = int(round(used / total * 100)) if total else 0
        niveau = ram_level(pct)
        self._style_bar(self._ram_bar, pct, niveau)
        self._ram_label.setText(f"{used} / {total} Mo")
        self._suivre_seuil("ram", niveau, f"Mémoire vive à {pct} %")
        self._noter_alerte("ram", niveau, f"Mémoire vive utilisée à {pct} %", "vue")
        self.memoire_lue.emit(used, total, pct, niveau)

    def _on_df(self, result):
        if result.exit_code != 0:
            return
        self._disks = parse_df(result.stdout)
        self._rebuild_disk_tree()
        self._update_disk_chip()
        cibles = {f"disque:{d.target}" for d in self._disks}
        for cle in [c for c in self._alertes if c.startswith("disque:") and c not in cibles]:
            self._noter_alerte(cle, "ok", "", "stockage")
        for disque in self._disks:
            self._noter_alerte(f"disque:{disque.target}", disk_level(disque.pct),
                               f"Disque {disque.target} rempli à {disque.pct} %", "stockage")
        self.disques_lus.emit(list(self._disks))

    def _rebuild_disk_tree(self):
        self._disk_tree.clear()
        for disk in self._disks:
            item = QTreeWidgetItem(self._disk_tree)
            item.setText(0, disk.target)
            # Unités françaises : « 234G » de `df -h` devient « 234 Go ».
            for colonne, taille in ((1, disk.size), (2, disk.used), (3, disk.avail)):
                item.setText(colonne, taille_df_fr(taille))
            bar = QProgressBar()
            self._style_bar(bar, disk.pct, disk_level(disk.pct))
            self._disk_tree.setItemWidget(item, 4, bar)

    # --------------------------------------------------- historique (brique 24)
    def _suivre_seuil(self, cle: str, niveau: str, libelle: str):
        """Trace UNE ligne quand un seuil disque/RAM est franchi (dans un sens ou l'autre).

        Le dernier niveau connu est gardé en mémoire : sans cela, chaque
        rafraîchissement automatique rejouerait le même événement.
        """
        genre = franchissement(self._seuils_connus.get(cle), niveau)
        self._seuils_connus[cle] = niveau
        if genre is None:
            return
        evenement = getattr(self._services, "evenement", None)
        if evenement is None:
            return
        titre = f"{libelle} — retour à la normale" if genre == "reussite" else libelle
        evenement("sante", titre, genre,
                  "seuil d'alerte franchi" if genre == "probleme" else "")

    def _update_disk_chip(self):
        """Chip d'accueil sur le disque le plus rempli (ok si tout va bien)."""
        if not self._disks:
            return
        for disk in self._disks:
            self._suivre_seuil(f"disque:{disk.target}", disk_level(disk.pct),
                               f"Disque {disk.target} à {disk.pct} %")
        top = max(self._disks, key=lambda d: d.pct)
        level = disk_level(top.pct)
        if level == "ok":
            self._services.set_status_chip("disque", "Disques OK", "ok")
        else:
            self._services.set_status_chip(
                "disque", f"Disque {top.target} à {top.pct} %", level
            )

    def _on_docker_df(self, result):
        if result.exit_code != 0:
            return
        self._docker_tree.clear()
        self._build_cache = None
        for line in parse_docker_df(result.stdout):
            item = QTreeWidgetItem(self._docker_tree)
            item.setText(0, _DOCKER_TYPE_FR.get(line.type, line.type))
            item.setText(1, line.total)
            item.setText(2, line.active)
            item.setText(3, taille_docker_fr(line.size))
            item.setText(4, taille_docker_fr(line.reclaimable))
            if line.type.strip().lower().startswith("build cache"):
                self._build_cache = line
        self._update_builder_button()

    def _on_du(self, result):
        self._du_label.setText(
            taille_df_fr(parse_du_size(result.stdout)) if result.exit_code == 0 else "—"
        )

    # ---------------------------------------------- santé conteneurs (brique 41)
    def _on_daemon(self, result):
        # `systemctl is-active` rend normalement le code 3 pour `inactive` : la
        # sortie, pas le seul code retour, distingue donc l'arrêt d'une panne SSH.
        self._daemon_actif = parse_daemon_state(result.stdout)
        self._render_conteneurs()

    def _on_inspect(self, result):
        self._cont_states = (
            parse_docker_inspect(result.stdout) if result.exit_code == 0 else []
        )
        # Code 0 + sortie vide/illisible n'est pas une preuve de santé. La
        # commande produit un marqueur explicite dans le cas légitime « zéro ».
        self._inspect_disponible = inspect_result_available(
            result.exit_code, result.stdout, self._cont_states
        )
        if self._inspect_disponible:
            self._suivre_conteneurs_difficulte()
        self._render_conteneurs()
        self._render_logs()  # les noms des logs dépendent des états inspectés

    def _on_logs(self, result):
        if result.exit_code != 0 and not result.stdout.strip():
            self._log_sizes = []
            self._logs_tree.setVisible(False)
            self._logs_routes.setVisible(False)
            self._logs_label.setStyleSheet(f"color:{COLORS['text_secondary']};")
            self._logs_label.setText("taille des journaux indisponible (voir le journal).")
            return
        self._log_sizes = parse_log_sizes(result.stdout)
        if not self._log_sizes:
            self._logs_tree.setVisible(False)
            self._logs_routes.setVisible(False)
            self._logs_label.setStyleSheet(f"color:{_LEVEL_TEXT_COLOR['ok']};")
            self._logs_label.setText("aucun journal de conteneur volumineux — aucun risque disque.")
            return
        self._render_logs()

    def _logs_indisponible(self):
        """Compte non-root et mot de passe sudo pas encore saisi (cf. fail2ban)."""
        self._log_sizes = []
        self._logs_tree.setVisible(False)
        self._logs_routes.setVisible(False)
        self._logs_label.setStyleSheet(f"color:{COLORS['text_secondary']};")
        self._logs_label.setText(
            "taille des journaux indisponible : elle demande les droits root. "
            "Cliquez « Rafraîchir » pour saisir le mot de passe sudo (une fois par "
            "session)."
        )

    def _suivre_conteneurs_difficulte(self):
        """Trace UNE fois dans l'historique chaque conteneur qui ENTRE en difficulté.

        Même logique que les seuils disque/RAM : la première inspection n'est pas
        un franchissement (l'état courant est déjà porté par le chip d'accueil),
        et un conteneur déjà connu en difficulté ne réécrit pas d'événement à
        chaque rafraîchissement.
        """
        actuels = {
            etat.name: motif
            for etat, motif in containers_en_difficulte(self._cont_states)
        }
        evenement = getattr(self._services, "evenement", None)
        if self._inspect_vu and evenement is not None:
            for name, motif in actuels.items():
                if name not in self._diff_connus:
                    evenement("supervision", f"Conteneur « {name} » {motif}", "probleme", "")
        self._diff_connus = actuels
        self._inspect_vu = True
        for cle in [c for c in self._alertes if c.startswith("conteneur:")]:
            if cle.split(":", 1)[1] not in actuels:
                self._noter_alerte(cle, "ok", "", "supervision")
        for name, motif in actuels.items():
            self._noter_alerte(f"conteneur:{name}", "warning",
                               f"Conteneur « {name} » {motif}", "supervision")

    def _render_conteneurs(self):
        diff = containers_en_difficulte(self._cont_states)
        self._cont_tree.clear()
        for etat, motif in diff:
            item = QTreeWidgetItem(self._cont_tree)
            item.setText(0, etat.name)
            item.setText(1, motif)
            item.setText(2, str(etat.restart_count))
        _fit_tree_height(self._cont_tree, len(diff))

        if self._daemon_actif is None:
            self._cont_summary.setStyleSheet(f"color:{COLORS['text_secondary']};")
            self._cont_summary.setText("État du démon Docker en cours de lecture…")
            self._services.set_status_chip(
                "conteneurs", "Conteneurs : lecture en cours", "info"
            )
            return

        if self._daemon_actif is False:
            self._cont_summary.setStyleSheet(f"color:{COLORS['danger']};")
            self._cont_summary.setText(
                "⚠ Le démon Docker est à l'arrêt : aucun conteneur ne tourne."
            )
            self._services.set_status_chip("conteneurs", "Docker à l'arrêt", "danger")
            return

        if self._inspect_disponible is None:
            self._cont_summary.setStyleSheet(f"color:{COLORS['text_secondary']};")
            self._cont_summary.setText("Inspection des conteneurs en cours…")
            self._services.set_status_chip(
                "conteneurs", "Conteneurs : lecture en cours", "info"
            )
            return

        if self._inspect_disponible is False:
            self._cont_summary.setStyleSheet(f"color:{_LEVEL_TEXT_COLOR['warning']};")
            self._cont_summary.setText(
                "Inspection des conteneurs indisponible : leur santé ne peut pas "
                "être confirmée (voir le journal)."
            )
            self._services.set_status_chip(
                "conteneurs", "Santé des conteneurs indisponible", "warning"
            )
            return

        total = len(self._cont_states)
        # Les conteneurs arrêtés exprès sont cités à part, sans alerte.
        arretes = resume_arretes(self._cont_states)
        nb_arretes = len(conteneurs_arretes_volontairement(self._cont_states))
        if not diff:
            self._cont_summary.setStyleSheet(f"color:{COLORS['text_secondary']};")
            if not total:
                texte = "aucun conteneur en difficulté."
            elif arretes:
                texte = f"{total} conteneur(s), aucun en difficulté. {arretes}"
            else:
                texte = f"{total} conteneur(s) — tous sains."
            self._cont_summary.setText(texte)
            self._services.set_status_chip("conteneurs", "Conteneurs OK", "ok")
            return

        # Le pire cas gouverne la couleur : tué / en boucle = danger ; le reste
        # (mauvaise santé, arrêt sur erreur) = avertissement.
        grave = any(e.oom_killed or e.status == "restarting" for e, _ in diff)
        niveau = "danger" if grave else "warning"
        self._cont_summary.setStyleSheet(f"color:{_LEVEL_TEXT_COLOR[niveau]};")
        self._cont_summary.setText(
            f"{len(diff)} conteneur(s) en difficulté sur {total}"
            # Quand il y a des difficultés, seul le nombre d'arrêts voulus est
            # rappelé, pour ne pas noyer la liste qui suit.
            + (f", et {nb_arretes} arrêté(s) volontairement" if nb_arretes else "")
            + " :"
        )
        self._services.set_status_chip(
            "conteneurs", f"{len(diff)} conteneur(s) en difficulté", niveau
        )

    def _render_logs(self):
        if not self._log_sizes:
            return  # message d'état déjà posé par _on_logs / _logs_indisponible
        noms = {e.id: e.name for e in self._cont_states if e.id}

        def nom(cid: str) -> str:
            return noms.get(cid) or cid[:12]

        pire = worst_level(log_level(o) for _cid, o in self._log_sizes)

        # Cas courant et sain : aucun journal au-dessus du seuil. On RASSURE en une
        # ligne au lieu d'afficher un tableau qui inquiète sans dire quoi en faire.
        if pire == "ok":
            cid, octets = self._log_sizes[0]  # déjà trié décroissant
            self._logs_tree.setVisible(False)
            self._logs_routes.setVisible(False)
            self._logs_label.setStyleSheet(f"color:{_LEVEL_TEXT_COLOR['ok']};")
            self._logs_label.setText(
                f"Journaux OK — le plus gros : {nom(cid)} · "
                f"{humaniser_octets(octets)} — aucun risque disque."
            )
            return

        # Au moins un journal volumineux : lister les coupables (couleur selon le
        # niveau) et ouvrir la voie vers les deux gestes existants.
        gros = [(cid, o) for cid, o in self._log_sizes if log_level(o) != "ok"]
        self._logs_tree.clear()
        for cid, octets in gros:
            item = QTreeWidgetItem(self._logs_tree)
            item.setText(0, nom(cid))
            item.setText(1, humaniser_octets(octets))
            item.setForeground(1, QColor(_LEVEL_TEXT_COLOR[log_level(octets)]))
        _fit_tree_height(self._logs_tree, len(gros))
        # Un renvoi n'a de sens que si sa page existe. On tranche ICI, au rendu,
        # et non au build (`_build_conteneurs_card`) : à ce stade toutes les
        # pages sont construites, alors qu'au build Dépannage/Audit (order 64/66)
        # n'existaient pas encore — sinon les boutons resteraient masqués à tort.
        self._logs_vider_btn.setVisible(self._services.page_exists("depannage"))
        self._logs_rotation_btn.setVisible(self._services.page_exists("audit"))
        self._logs_routes.setVisible(True)
        self._logs_label.setStyleSheet(f"color:{_LEVEL_TEXT_COLOR[pire]};")
        self._logs_label.setText(
            f"{len(gros)} journal(aux) au-delà de {SEUIL_LOG_MO} Mo. Les vider "
            "libère l'espace tout de suite, mais ils repoussent à l'identique tant "
            "que la rotation n'est pas configurée — c'est ça, le correctif durable."
        )

    # ------------------------------------------- état physique des disques
    def _lancer_smart(self, interactif: bool):
        """Lance la lecture S.M.A.R.T. si elle est utile (voir `refresh`)."""
        actif = bool(self._config.get("smart_check_enabled"))
        self._smart_box.setVisible(actif)
        if not actif:
            self.smart_change.emit(None, "")
            return
        if self._smart_en_cours or (self._smart_lu and not interactif):
            return
        cmd = smart.build_etat_cmd()
        if interactif:
            a_lancer, entree = preparer_sudo(self, cmd, self._ssh)
        else:
            a_lancer, entree = sudo_si_disponible(cmd, self._ssh)
        if a_lancer is None:
            # Pas de mot de passe en mémoire : on le dit, sans jamais rien
            # afficher qui ressemble à un état. Si une lecture a déjà réussi,
            # on la garde à l'écran (un clic annulé n'efface rien).
            if not self._smart_lu:
                self._smart_indisponible(
                    "État indisponible : la lecture demande les droits root. "
                    "Cliquez sur « Rafraîchir » pour donner le mot de passe sudo "
                    "(une fois par session)."
                )
            return
        self._smart_en_cours = True
        generation = self._smart_generation
        self._ssh.run_async(a_lancer,
                            lambda result: self._on_smart(result, generation),
                            input_data=entree)

    def _vider_smart_lignes(self):
        for layout in (self._smart_lignes_layout, self._smart_detail_layout):
            while layout.count():
                item = layout.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()

    def _smart_indisponible(self, texte: str):
        """Aucun état affiché : seulement la raison (jamais « sain » par défaut)."""
        self._vider_smart_lignes()
        self._smart_install.setVisible(False)
        self._smart_detail.setVisible(False)
        self._smart_prudence.setVisible(False)
        self._smart_resume.setStyleSheet(f"color:{COLORS['text_secondary']};")
        self._smart_resume.setText(texte)
        self.smart_change.emit(None, texte)

    def _on_smart(self, result, generation: int | None = None):
        if generation is not None and generation != self._smart_generation:
            # Réponse d'une connexion précédente : ni affichée, ni comptée
            # (la nouvelle connexion a déjà relancé sa propre lecture).
            return
        self._smart_en_cours = False
        sortie = result.stdout or ""
        # Le script finit par `true` : un code non nul sans aucun marqueur veut
        # dire que la commande elle-même n'a pas pu tourner (sudo refusé…).
        if result.exit_code != 0 and "@@" not in sortie:
            self._smart_indisponible(
                "État indisponible : la lecture n'a pas abouti (voir le journal)."
            )
            return
        self._smart_lu = True
        etat = smart.parse_etat(sortie)
        self._rendre_smart(etat)
        self._suivre_smart(etat)

    def _rendre_smart(self, etat):
        self.smart_change.emit(etat, "")
        self._vider_smart_lignes()
        self._smart_install.setVisible(False)
        self._smart_detail.setVisible(False)
        self._smart_prudence.setVisible(False)
        self._smart_resume.setStyleSheet(f"color:{COLORS['text_secondary']};")

        # États neutres : outil absent, machine virtuelle, rien de lisible.
        if etat.outil_absent:
            self._smart_resume.setText(
                "smartmontools n'est pas installé sur ce serveur : l'état physique "
                "des disques ne peut pas être lu. Pour l'installer, tapez dans un "
                "terminal du serveur :"
            )
            self._smart_install.setVisible(True)
            return
        if etat.virtualise and not etat.lisibles:
            self._smart_resume.setText(smart.PHRASE_VM)
            return
        if not etat.disques:
            self._smart_resume.setText("Aucun disque n'a répondu.")
            return

        niveau = smart.niveau_global(etat)
        couleur = _LEVEL_TEXT_COLOR.get(niveau, COLORS["text_secondary"])
        self._smart_resume.setStyleSheet(f"color:{couleur}; font-weight:600;")
        self._smart_resume.setText(smart.resume_court(etat).capitalize())

        for disque in etat.disques:
            ligne = QLabel()
            ligne.setTextFormat(Qt.RichText)
            ligne.setWordWrap(True)
            ligne.setText(self._html_ligne_smart(disque))
            # Ajouté au layout (donc parenté) avant tout rendu.
            self._smart_lignes_layout.addWidget(ligne)

        # Un libellé en TEXTE BRUT par ligne : la hauteur d'un libellé riche
        # à plusieurs lignes était mal estimée (dernière ligne rognée).
        a_montrer = False
        for disque in etat.lisibles:
            compteurs = smart.compteurs_expliques(disque)
            vie = smart.details_vie(disque)
            if not (compteurs or vie or disque.autotests):
                continue
            a_montrer = True
            nom = texte_carte(disque.nom)
            nom.setTextFormat(Qt.PlainText)
            nom.setStyleSheet(f"color:{COLORS['text_primary']}; border:none; "
                              f"font-weight:600;")
            self._smart_detail_layout.addWidget(nom)
            # Compteurs jugés puis « sa vie » (affichée seulement) : même forme,
            # l'explication courte en ligne, la longue en infobulle.
            for libelle, valeur, explication in [*compteurs, *vie]:
                self._ligne_detail_smart(f"   • {libelle} : {valeur} — {explication}",
                                         smart.INFOBULLES.get(libelle, ""))
            if disque.autotests:
                self._ligne_detail_smart("   • autotests déjà faits par le disque :",
                                         smart.INFOBULLES["autotests"])
                for test in disque.autotests:
                    self._ligne_detail_smart(
                        "        – " + smart.ligne_autotest(test, disque.heures),
                        smart.INFOBULLES["autotests"])
        self._smart_detail.setVisible(a_montrer)
        if etat.lisibles:
            self._smart_prudence.setVisible(True)

    def _ligne_detail_smart(self, texte: str, infobulle: str):
        """Une ligne du détail S.M.A.R.T., texte brut, avec son infobulle."""
        ligne = texte_carte(texte, secondaire=True)
        ligne.setTextFormat(Qt.PlainText)
        if infobulle:
            ligne.setToolTip(infobulle)
        # Ajoutée au layout (donc parentée) avant tout rendu.
        self._smart_detail_layout.addWidget(ligne)

    @staticmethod
    def _html_ligne_smart(disque) -> str:
        """Nom + modèle, pastille, verdict, puis la ligne secondaire."""
        niveau = smart.niveau_disque(disque)
        couleur = _LEVEL_COLOR.get(niveau, COLORS["text_light"])
        titre = f"<b>{html.escape(disque.nom)}</b>"
        if disque.modele:
            titre += f" — {html.escape(disque.modele)}"
        texte = (
            f"<span style='color:{couleur};'>&#9679;</span> {titre}<br>"
            f"<span style='color:{COLORS['text_primary']};'>"
            f"{html.escape(smart.verdict_disque(disque))}</span>"
        )
        secondaire = smart.ligne_secondaire(disque)
        if secondaire:
            texte += (f"<br><span style='color:{COLORS['text_light']};'>"
                      f"{html.escape(secondaire)}</span>")
        return texte

    def _suivre_smart(self, etat):
        """Chip d'accueil et historique (au franchissement seulement).

        Comme le disque plein (`_suivre_seuil`), le dernier niveau connu vit
        en mémoire : la première lecture d'une session n'est pas un
        franchissement, l'état courant étant déjà porté par la vignette.
        Un disque non jugé (veille, illisible) ne met pas ce niveau à jour :
        un disque qui s'endort n'est ni une panne ni une guérison.
        """
        niveau = smart.niveau_global(etat)
        chip = getattr(self._services, "set_status_chip", None)
        if chip is not None and niveau != smart.NIVEAU_INCONNU:
            if niveau == "ok":
                chip("etat_disques", "État des disques OK", "ok")
            else:
                chip("etat_disques", f"État des disques : {smart.resume_court(etat)}",
                     niveau)

        evenement = getattr(self._services, "evenement", None)
        for disque in etat.disques:
            niveau_d = smart.niveau_disque(disque)
            if niveau_d == smart.NIVEAU_INCONNU:
                continue
            cle = f"smart:{disque.nom}"
            self._noter_alerte(cle, niveau_d, smart.titre_evenement(disque.nom, niveau_d),
                               "stockage")
            precedent = self._seuils_connus.get(cle)
            self._seuils_connus[cle] = niveau_d
            genre = franchissement(precedent, niveau_d)
            if genre is None or evenement is None:
                continue
            evenement("sante", smart.titre_evenement(disque.nom, niveau_d), genre,
                      "état physique du disque lu sur le serveur")

    # ------------------------------------------------------------- fail2ban
    def _f2b_sans_droits(self):
        """Compte non-root et mot de passe sudo pas encore saisi.

        On préfère « je ne sais pas » à un état faux : sans root,
        `fail2ban-client` ne répond rien et la carte afficherait « 0 jail,
        aucune IP bannie » — exactement ce qu'on lit quand tout va bien.
        """
        self._f2b_tree.clear()
        _fit_tree_height(self._f2b_tree, 0)
        self._f2b_bans = []
        self._f2b_installed = False
        self._f2b_btn.setEnabled(False)
        self._f2b_summary.setText(
            "état fail2ban indisponible : il demande les droits root. "
            "Cliquez « Rafraîchir » pour saisir le mot de passe sudo (une fois "
            "par session)."
        )

    def _on_f2b(self, result):
        self._f2b_tree.clear()
        _fit_tree_height(self._f2b_tree, 0)  # masqué tant qu'on n'a rien à montrer
        self._f2b_bans = []
        self._f2b_installed = False
        self._f2b_btn.setEnabled(False)
        # Repart d'une couleur neutre : un avertissement d'un rafraîchissement
        # précédent ne doit pas rester collé si l'état est redevenu sain.
        self._f2b_summary.setStyleSheet(f"color:{COLORS['text_secondary']};")

        if result.exit_code != 0 and not result.stdout.strip():
            self._f2b_summary.setText("état fail2ban indisponible (voir le journal).")
            return

        installed, jails, bans = parse_status(result.stdout)
        if not installed:
            self._f2b_summary.setText("fail2ban n'est pas installé sur ce serveur.")
            return

        self._f2b_installed = True
        self._f2b_bans = bans
        self._f2b_btn.setEnabled(True)
        total = sum(j.currently_banned for j in jails)
        noms = ", ".join(j.name for j in jails) or "aucune"

        # La jail sshd est le seul rempart qui compte pour l'accès au serveur.
        # Si fail2ban tourne mais qu'elle manque — cas connu d'Ubuntu 24.04+ :
        # backend systemd vs auth.log, ou démon qui n'expose aucune jail — la
        # carte ne doit PAS afficher un « aucune IP bannie » rassurant : SSH
        # n'est alors pas protégé. On le signale en orange plutôt que de le taire
        # (même prudence que le cas « droits root manquants »).
        if not any(j.name == "sshd" for j in jails):
            self._f2b_summary.setStyleSheet(f"color:{_LEVEL_TEXT_COLOR['warning']};")
            if jails:
                alerte = (
                    f"fail2ban tourne ({len(jails)} jail(s) : {noms}) mais la jail "
                    "sshd n'est pas active : SSH n'est pas protégé."
                )
            else:
                alerte = (
                    "fail2ban est installé mais n'expose aucune jail : SSH n'est "
                    "pas protégé (démon arrêté ou jail sshd en échec)."
                )
            self._f2b_summary.setText(
                alerte + " Vérifie la protection SSH dans la page Dépannage."
            )
            return

        if not bans:
            # Cas courant et sain : une seule ligne, pas de tableau vide.
            self._f2b_summary.setText(
                f"{len(jails)} jail(s) : {noms} — aucune IP bannie."
            )
            return

        montres = recent_bans(bans, _F2B_CARD_LIMIT)
        reste = total - len(montres)
        detail = f"les {len(montres)} plus récentes"
        if reste > 0:
            detail += f" (+ {reste} autre(s))"
        self._f2b_summary.setText(
            f"{len(jails)} jail(s) : {noms} — {total} IP bannie(s), {detail} :"
        )
        for ban in montres:
            item = QTreeWidgetItem(self._f2b_tree)
            item.setText(0, ban.ip)
            item.setText(1, ban.jail)
            item.setText(2, _fmt_dt(ban.since))
        _fit_tree_height(self._f2b_tree, len(montres))

    def _open_f2b_dialog(self):
        if not self._f2b_installed or not self._require_connected():
            return
        dialog = Fail2banDialog(self, self._ssh, self._f2b_bans)
        dialog.exec()
        self.refresh()  # l'état a pu changer (débannissement, liste verte)

    def _on_exited(self, result):
        self._exited = parse_cleanup_items(result.stdout) if result.exit_code == 0 else []
        self._update_menage_button(self._btn_exited, "Conteneurs arrêtés", len(self._exited))

    def _on_dangling(self, result):
        self._dangling = parse_cleanup_items(result.stdout) if result.exit_code == 0 else []
        self._update_menage_button(self._btn_dangling, "Images orphelines", len(self._dangling))

    # -------------------------------------------------------- boutons ménage
    def _update_menage_button(self, btn: QPushButton, label: str, count: int):
        enabled = count > 0 and not self._busy
        btn.setEnabled(enabled)
        btn.setText(f"{label} ({count})" if count else label)
        btn.setToolTip("" if count else "rien à nettoyer")

    def _update_builder_button(self):
        empty = self._build_cache is None or reclaimable_is_empty(self._build_cache.reclaimable)
        self._btn_builder.setEnabled(not empty and not self._busy)
        self._btn_builder.setToolTip("rien à nettoyer" if empty else "")

    def _refresh_menage_buttons(self):
        self._update_menage_button(self._btn_exited, "Conteneurs arrêtés", len(self._exited))
        self._update_menage_button(self._btn_dangling, "Images orphelines", len(self._dangling))
        self._update_builder_button()

    # -------------------------------------------------------- actions prune
    def _prune_exited(self):
        if not self._exited or not self._require_connected():
            return
        cmd = build_remove_containers_cmd(self._exited)
        preview = (
            "# conteneurs arrêtés à supprimer :\n"
            + "\n".join(item.label for item in self._exited)
            + f"\n\n{cmd}"
        )
        if confirm_action(
            self,
            "Supprimer les conteneurs arrêtés",
            f"Supprimer {len(self._exited)} conteneur(s) arrêté(s) ?",
            preview,
            danger=True,
        ):
            self._run_prune(cmd)

    def _prune_dangling(self):
        if not self._dangling or not self._require_connected():
            return
        cmd = build_remove_images_cmd(self._dangling)
        preview = (
            "# images orphelines à supprimer :\n"
            + "\n".join(item.label for item in self._dangling)
            + f"\n\n{cmd}"
        )
        if confirm_action(
            self,
            "Supprimer les images orphelines",
            f"Supprimer {len(self._dangling)} image(s) orpheline(s) ?",
            preview,
            danger=True,
        ):
            self._run_prune(cmd)

    def _prune_builder(self):
        if self._build_cache is None or not self._require_connected():
            return
        recuperable = self._build_cache.reclaimable
        preview = f"# cache de build récupérable : {recuperable}\n\n{PRUNE_BUILDER_CMD}"
        if confirm_action(
            self,
            "Vider le cache de build",
            f"Vider le cache de build Docker (récupérable : {recuperable}) ?",
            preview,
            danger=True,
        ):
            self._run_prune(PRUNE_BUILDER_CMD)

    def _run_prune(self, cmd: str):
        self._busy = True
        self._set_menage_enabled(False)
        self._ssh.run_async(cmd, self._on_prune_done)

    def _on_prune_done(self, result):
        self._busy = False
        if result.exit_code != 0:
            show_error(
                self,
                "Ménage Docker",
                result.stderr.strip() or f"Code de retour {result.exit_code}.",
            )
        self.refresh()  # recharge les listes et réactive les boutons pertinents

    def _set_menage_enabled(self, enabled: bool):
        self._reload_btn.setEnabled(enabled)
        if enabled:
            self._refresh_menage_buttons()
        else:
            for btn in (self._btn_exited, self._btn_dangling, self._btn_builder):
                btn.setEnabled(False)

    def _require_connected(self) -> bool:
        if self._ssh.is_connected():
            return True
        show_error(
            self,
            "Non connecté",
            "Connectez-vous au serveur (menu Fichier → Se connecter) avant de faire le ménage.",
        )
        return False


# ============================================================================
#                       FENÊTRE « GÉRER FAIL2BAN »
# ============================================================================
class Fail2banDialog(QDialog):
    """Débannir une IP et gérer la liste verte persistante.

    La liste verte est écrite dans un fichier drop-in appartenant à l'application
    (`core.fail2ban.IGNORE_FILE`) : la configuration existante n'est jamais
    modifiée, et le réglage survit au redémarrage de fail2ban.
    """

    def __init__(self, parent, ssh, bans):
        super().__init__(parent)
        self._ssh = ssh
        self._bans = list(bans)
        self._ignore_ips: list[str] = []
        self._busy = False
        self.setWindowTitle("Gérer fail2ban")
        adapter_dialogue_ecran(self, 760, 680, largeur_min=400, hauteur_min=360)
        self._build()
        self._fill_bans()
        self._load_ignore_list()

    # ------------------------------------------------------------------ UI
    def _build(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        # --- Bannissements récents ---
        bans_box = QGroupBox(f"Bannissements les plus récents (max {_F2B_DIALOG_LIMIT})")
        bv = QVBoxLayout(bans_box)
        self._bans_tree = QTreeWidget()
        self._bans_tree.setColumnCount(len(_F2B_DIALOG_HEADERS))
        self._bans_tree.setHeaderLabels(_F2B_DIALOG_HEADERS)
        self._bans_tree.setStyleSheet(get_table_style())
        self._bans_tree.setRootIsDecorated(False)
        self._bans_tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self._bans_tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        bv.addWidget(self._bans_tree, 1)

        row = QHBoxLayout()
        self._unban_btn = QPushButton("Débannir")
        apply_button_style_to_widget(self._unban_btn, "warning")
        self._unban_btn.clicked.connect(self._unban_selected)
        row.addWidget(self._unban_btn)
        self._wl_sel_btn = QPushButton("Mettre en liste verte")
        apply_button_style_to_widget(self._wl_sel_btn, "success")
        self._wl_sel_btn.clicked.connect(self._whitelist_selected)
        row.addWidget(self._wl_sel_btn)
        row.addStretch(1)
        bv.addLayout(row)
        layout.addWidget(bans_box, 1)

        # --- Liste verte ---
        wl_box = QGroupBox("Liste verte (persistante)")
        wv = QVBoxLayout(wl_box)
        hint = QLabel(
            "Ces adresses ne sont jamais bannies. Elles sont écrites dans "
            f"{IGNORE_FILE}, un fichier géré par l'application : il survit au "
            "redémarrage de fail2ban et n'altère pas votre configuration existante. "
            "La boucle locale est toujours conservée."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color:{COLORS['text_light']};")
        wv.addWidget(hint)

        self._wl_list = QListWidget()
        self._wl_list.setStyleSheet(get_table_style())
        wv.addWidget(self._wl_list, 1)

        add_row = QHBoxLayout()
        self._wl_edit = QLineEdit()
        self._wl_edit.setPlaceholderText(
            "IP ou réseau CIDR (ex. 192.168.1.50, 10.0.0.0/24, ::1)"
        )
        self._wl_edit.returnPressed.connect(self._whitelist_add)
        add_row.addWidget(self._wl_edit, 1)
        self._wl_add_btn = QPushButton("Ajouter")
        apply_button_style_to_widget(self._wl_add_btn, "success")
        self._wl_add_btn.clicked.connect(self._whitelist_add)
        add_row.addWidget(self._wl_add_btn)
        self._wl_del_btn = QPushButton("Retirer")
        apply_button_style_to_widget(self._wl_del_btn, "danger")
        self._wl_del_btn.clicked.connect(self._whitelist_remove)
        add_row.addWidget(self._wl_del_btn)
        wv.addLayout(add_row)
        layout.addWidget(wl_box, 1)

        self._status = QLabel("")
        self._status.setWordWrap(True)
        self._status.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(self._status)

        buttons = QDialogButtonBox()
        close = buttons.addButton("Fermer", QDialogButtonBox.AcceptRole)
        apply_button_style_to_widget(close, "secondary")
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)

    # ------------------------------------------------------- remplissage
    def _fill_bans(self):
        self._bans_tree.clear()
        for ban in recent_bans(self._bans, _F2B_DIALOG_LIMIT):
            item = QTreeWidgetItem(self._bans_tree)
            item.setText(0, ban.ip)
            item.setText(1, ban.jail)
            item.setText(2, _fmt_dt(ban.since))
            item.setText(3, _fmt_dt(ban.until))

    def _fill_ignore_list(self):
        self._wl_list.clear()
        for ip in self._ignore_ips:
            libelle = ip + ("   (toujours conservée)" if is_always_ignored(ip) else "")
            item = QListWidgetItem(libelle)
            item.setData(Qt.UserRole, ip)
            self._wl_list.addItem(item)

    def _selected_ban_ip(self) -> str | None:
        items = self._bans_tree.selectedItems()
        return items[0].text(0) if items else None

    def _selected_ignore_ip(self) -> str | None:
        item = self._wl_list.currentItem()
        return item.data(Qt.UserRole) if item is not None else None

    # ------------------------------------------------------------ chargement
    # Les deux lectures du dialogue passent par le socket de fail2ban, donc par
    # root. Le dialogue s'ouvre sur un geste explicite et le mot de passe est
    # déjà en mémoire (l'état de la carte l'a réclamé) : aucune invite en
    # pratique, mais le chemin est là si le compte n'est pas root.
    def _load_ignore_list(self):
        a_lancer, entree = preparer_sudo(self, build_ignore_list_cmd(), self._ssh)
        if a_lancer is None:
            self._status.setText("Liste verte non lue (mot de passe sudo refusé).")
            return
        self._ssh.run_async(a_lancer, self._on_ignore_list, input_data=entree)

    def _on_ignore_list(self, result):
        if result.exit_code != 0 and not result.stdout.strip():
            self._status.setText("Liste verte illisible (voir le journal).")
            return
        self._ignore_ips, _source = parse_ignore_list(result.stdout)
        self._fill_ignore_list()

    def _reload_bans(self):
        a_lancer, entree = preparer_sudo(self, build_status_cmd(), self._ssh)
        if a_lancer is None:
            return
        self._ssh.run_async(a_lancer, self._on_status, input_data=entree)

    def _on_status(self, result):
        if result.exit_code != 0 and not result.stdout.strip():
            return
        _installed, _jails, bans = parse_status(result.stdout)
        self._bans = bans
        self._fill_bans()

    # --------------------------------------------------------------- actions
    def _unban_selected(self):
        ip = self._selected_ban_ip()
        if not ip or self._busy:
            return
        cmd = build_unban_cmd(ip)
        if not confirm_action(
            self, "Débannir", f"Débannir {ip} de toutes les jails ?", cmd
        ):
            return
        self._run(cmd, f"{ip} débannie.")

    def _whitelist_selected(self):
        ip = self._selected_ban_ip()
        if ip:
            self._add_to_whitelist(ip)

    def _whitelist_add(self):
        self._add_to_whitelist(self._wl_edit.text())

    def _add_to_whitelist(self, raw: str):
        if self._busy:
            return
        ip = normalize_ip(raw)
        if ip is None:
            show_error(
                self,
                "Adresse invalide",
                f"« {raw.strip()} » n'est pas une adresse IP ni un réseau CIDR valide.",
            )
            return
        if ip in [normalize_ip(existing) for existing in self._ignore_ips]:
            show_error(self, "Déjà en liste verte", f"{ip} y figure déjà.")
            return

        cmd = build_write_ignore_cmd([*self._ignore_ips, ip])
        if not confirm_action(
            self,
            "Ajouter à la liste verte",
            f"Ajouter {ip} à la liste verte de façon permanente ? Le fichier est "
            "sauvegardé avant écriture, la configuration testée, et restaurée "
            "automatiquement si elle devenait invalide.",
            cmd,
        ):
            return
        self._wl_edit.clear()
        # La liste verte n'annule pas un bannissement en cours : on débannit ensuite.
        self._run(cmd, f"{ip} ajoutée à la liste verte.", then_unban=ip)

    def _whitelist_remove(self):
        ip = self._selected_ignore_ip()
        if not ip or self._busy:
            return
        if is_always_ignored(ip):
            show_error(
                self,
                "Entrée protégée",
                f"{ip} (boucle locale) est toujours conservée, pour éviter de "
                "bannir le serveur lui-même.",
            )
            return
        cmd = build_write_ignore_cmd([x for x in self._ignore_ips if x != ip])
        if not confirm_action(
            self,
            "Retirer de la liste verte",
            f"Retirer {ip} de la liste verte ? Elle pourra de nouveau être bannie.",
            cmd,
            danger=True,
        ):
            return
        self._run(cmd, f"{ip} retirée de la liste verte.")

    # ------------------------------------------------------------ exécution
    def _run(self, cmd: str, message: str, then_unban: str | None = None):
        # Les gestes fail2ban (unban, liste verte) exigent root : le compte SSH
        # ne l'étant pas forcément, tout passe par `preparer_sudo` (mot de passe
        # sur stdin, demandé une fois par session — CLAUDE.md §Root).
        a_lancer, entree = preparer_sudo(self, cmd, self._ssh)
        if a_lancer is None:
            return  # saisie annulée : rien n'a été désactivé
        self._busy = True
        self._set_enabled(False)
        self._status.setText("Opération en cours…")

        def on_done(result):
            if result.exit_code != 0:
                self._finish("")
                show_error(
                    self,
                    "Échec",
                    result.stderr.strip()
                    or result.stdout.strip()
                    or f"Code de retour {result.exit_code}.",
                )
                return
            if then_unban:
                # Même chemin sudo que le geste principal. Le mot de passe est
                # déjà en mémoire de session : aucun second dialogue.
                suite, entree2 = preparer_sudo(self, build_unban_cmd(then_unban),
                                               self._ssh)
                if suite is None:
                    self._finish(message)
                    return
                self._ssh.run_async(suite, lambda _r: self._finish(message),
                                    input_data=entree2)
            else:
                self._finish(message)

        self._ssh.run_async(a_lancer, on_done, input_data=entree)

    def _finish(self, message: str):
        self._busy = False
        self._set_enabled(True)
        self._status.setText(message)
        self._load_ignore_list()
        self._reload_bans()

    def _set_enabled(self, enabled: bool):
        for btn in (
            self._unban_btn,
            self._wl_sel_btn,
            self._wl_add_btn,
            self._wl_del_btn,
        ):
            btn.setEnabled(enabled)


# ============================================================================
#              FENÊTRE « CLÉS DU DÉVERROUILLAGE DISTANT » (brique 46)
# ============================================================================
def _chip_machine(texte: str) -> QLabel:
    """Pastille colorée (« cette machine ») — même style que securite._chip."""
    puce = QLabel(texte)
    puce.setStyleSheet(
        f"background:{COLORS['primary']}; color:{COLORS['card_bg']}; "
        f"border-radius:8px; padding:1px 8px; font-weight:700;"
    )
    return puce


class _AjoutCleDropbearDialog(QDialog):
    """Collage d'une clé PUBLIQUE + nom obligatoire.

    Copie allégée de `modules.securite._AjoutCleDialog` (même raison d'être :
    sans nom, personne ne saura dans un an quelle clé révoquer) plutôt qu'un
    import inter-module d'une classe privée à un autre fichier.
    """

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Ajouter une clé de déverrouillage")
        adapter_dialogue_ecran(self, 620, 420, largeur_min=360, hauteur_min=260)
        layout = QVBoxLayout(self)

        avertissement = QLabel(
            "Collez ici la clé <b>publique</b> du PC à autoriser — le contenu "
            "de son fichier « .pub », une seule ligne (souvent la MÊME clé "
            "que sa connexion SSH normale).<br>Ne collez jamais une clé "
            "privée : elle ne doit jamais quitter son PC."
        )
        avertissement.setWordWrap(True)
        avertissement.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(avertissement)

        self._cle = QPlainTextEdit()
        self._cle.setPlaceholderText("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5... utilisateur@machine")
        self._cle.setMinimumHeight(90)
        layout.addWidget(self._cle)

        form = QFormLayout()
        self._nom = QLineEdit()
        self._nom.setPlaceholderText("PC bureau, portable Yannis…")
        form.addRow("Nom de cette clé", self._nom)
        layout.addLayout(form)

        buttons = QDialogButtonBox()
        ok = buttons.addButton("Vérifier et continuer", QDialogButtonBox.AcceptRole)
        cancel = buttons.addButton("Annuler", QDialogButtonBox.RejectRole)
        apply_button_style_to_widget(ok, "success")
        apply_button_style_to_widget(cancel, "secondary")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @classmethod
    def demander(cls, parent) -> tuple[str, str] | None:
        dialog = cls(parent)
        if dialog.exec() != QDialog.Accepted:
            return None
        return dialog._cle.toPlainText().strip(), dialog._nom.text().strip()


class DialogClesDropbear(QDialog):
    """Clés PUBLIQUES autorisées à déverrouiller le disque à distance (brique 46).

    Jusqu'ici, une SEULE clé pouvait déverrouiller à distance : celle posée
    par le PC qui a fait le chapitre « Déverrouiller le disque chiffré à
    distance » du parcours « Base saine » (brique 45,
    `modules.installation._action_poser_cle_dropbear`, un simple `>>`). Ce
    dialogue, ouvert depuis la carte « Redémarrer le serveur », permet d'en
    autoriser d'autres (un deuxième PC) ou d'en révoquer — sur le MODÈLE de
    la carte « Clés SSH autorisées » de `modules/securite.py` (brique 33) :
    même moteur `core.cles_ssh` (parsing/validation/round-trip déjà testés),
    même geste sauvegarde-horodatée-puis-écriture-atomique.

    Deux différences structurantes avec la brique 33, documentées à côté du
    code qui les traite :

    * le fichier (`CIBLE_DROPBEAR.fichier`) est root, HORS `$HOME` — toute
      lecture ET toute écriture passent par `sudo`. Ce dialogue ne s'ouvre
      que sur un geste explicite (bouton de la carte Santé), donc
      `preparer_sudo` partout, jamais `sudo_si_disponible` — voir la règle
      des lectures automatiques, CLAUDE.md §Root/sudo ;
    * pas de « clé de la session » à protéger (aucune session dropbear
      n'est ouverte ici), et depuis la brique 63 la garde « jamais zéro clé »
      ne s'applique plus non plus (`CIBLE_DROPBEAR.permettre_vide`) : vider ce
      fichier ne coûte qu'un déplacement jusqu'au clavier du serveur au
      prochain démarrage chiffré, ce n'est pas se verrouiller dehors — la
      confirmation le dit en toutes lettres. La clé de CETTE machine
      (`dropbear_key_path` du profil actif) n'est, elle, signalée que par un
      chip et un rappel : rien n'empêche de la révoquer, y compris depuis
      elle-même — une autre machine qui a sa propre clé reste toujours en
      mesure de déverrouiller.

    Depuis la brique 63, les commandes ne sont plus construites ici mais
    demandées à la cible (`core.cles_ssh.commande_*`), partagée avec la page
    Sécurité qui expose le même fichier parmi ses trois cibles : les deux
    écrans ne peuvent plus diverger, et la reconstruction de l'initramfs —
    qui manquait — est faite des deux côtés.
    """

    def __init__(self, parent, ssh, config, evenement=None):
        super().__init__(parent)
        self._ssh = ssh
        self._config = config
        self._evenement = evenement
        self._cles: list = []
        self._empreinte_locale = empreinte_cle_locale(
            str(config.get("dropbear_key_path") or "")
        )
        self._occupe = False
        self._derniere_copie = ""
        self.setWindowTitle("Clés du déverrouillage distant")
        adapter_dialogue_ecran(self, 760, 560, largeur_min=400, hauteur_min=320)
        self._build()
        self.refresh()

    # ------------------------------------------------------------------ UI
    def _build(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        aide = QLabel(
            "Ces clés PUBLIQUES sont les seules autorisées à déverrouiller le "
            "disque chiffré à distance (dropbear-initramfs) — donc à "
            "redémarrer ce serveur depuis l'appli. Chaque PC qui doit pouvoir "
            "le faire a besoin de la sienne ici, en plus de sa clé SSH "
            "normale (page Sécurité)."
        )
        aide.setWordWrap(True)
        aide.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(aide)

        self._etat = QLabel("—")
        self._etat.setWordWrap(True)
        self._etat.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(self._etat)

        self._arbre = QTreeWidget()
        self._arbre.setHeaderLabels(["Clé", "Qualité", "Empreinte", ""])
        self._arbre.setStyleSheet(get_table_style())
        self._arbre.setRootIsDecorated(False)
        self._arbre.setSelectionMode(QAbstractItemView.SingleSelection)
        entete = self._arbre.header()
        entete.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        entete.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        entete.setSectionResizeMode(2, QHeaderView.Stretch)
        entete.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self._arbre.itemSelectionChanged.connect(self._maj_boutons)
        layout.addWidget(self._arbre, 1)

        # Le motif de refus (ou le rappel « c'est cette machine ») est affiché
        # EN PERMANENCE pour la clé sélectionnée — même principe que
        # `securite.SecuritePage._cles_motif` : un refus expliqué d'avance
        # vaut mieux qu'une erreur après le clic.
        self._motif = QLabel("")
        self._motif.setWordWrap(True)
        self._motif.setStyleSheet(f"color:{COLORS['text_light']};")
        layout.addWidget(self._motif)

        boutons = QHBoxLayout()
        self._btn_ajouter = QPushButton("Ajouter une clé…")
        apply_button_style_to_widget(self._btn_ajouter, "success")
        self._btn_ajouter.clicked.connect(self._ajouter)
        boutons.addWidget(self._btn_ajouter)

        self._btn_revoquer = QPushButton("Révoquer…")
        apply_button_style_to_widget(self._btn_revoquer, "danger")
        self._btn_revoquer.clicked.connect(self._revoquer)
        boutons.addWidget(self._btn_revoquer)

        self._btn_recharger = QPushButton("Rafraîchir")
        apply_button_style_to_widget(self._btn_recharger, "reload")
        self._btn_recharger.clicked.connect(self.refresh)
        boutons.addWidget(self._btn_recharger)
        boutons.addStretch(1)
        layout.addLayout(boutons)

        fermer_row = QDialogButtonBox()
        fermer = fermer_row.addButton("Fermer", QDialogButtonBox.AcceptRole)
        self._btn_fermer = fermer
        apply_button_style_to_widget(fermer, "secondary")
        fermer_row.accepted.connect(self.accept)
        layout.addWidget(fermer_row)

    # ----------------------------------------------------- lecture / état
    def refresh(self):
        self._etat.setText("Lecture de l'initramfs (nécessite les droits root)…")
        cmd = commande_liste(CIBLE_DROPBEAR)
        a_lancer, entree = preparer_sudo(self, cmd, self._ssh)
        if a_lancer is None:
            self._cles = []
            self._remplir_arbre()
            self._etat.setText("Lecture annulée : mot de passe sudo requis.")
            return
        self._ssh.run_async(a_lancer, self._on_liste, input_data=entree)

    def _on_liste(self, result):
        if result.exit_code != 0:
            self._cles = []
            self._remplir_arbre()
            self._etat.setText(
                "Aucun fichier lisible dans l'initramfs : dropbear-initramfs "
                "n'est probablement pas encore installé (parcours « Base "
                "saine ») ou aucune clé n'y a été déposée."
            )
            return
        self._cles = parser_authorized_keys(result.stdout or "")
        self._remplir_arbre()
        self._etat.setText(self._resume())

    def _resume(self) -> str:
        nombre = len(self._cles)
        if nombre == 0:
            return "Aucune clé n'autorise le déverrouillage distant."
        pluriel = "s" if nombre > 1 else ""
        return f"{nombre} clé{pluriel} autorisée{pluriel} pour le déverrouillage distant."

    def _remplir_arbre(self):
        self._arbre.clear()
        for cle in self._cles:
            item = QTreeWidgetItem([
                cle.commentaire or "(sans nom)",
                qualite(cle),
                cle.empreinte or "(illisible)",
                "",
            ])
            item.setData(0, Qt.UserRole, cle.empreinte)
            couleur = _COULEURS_QUALITE_DROPBEAR.get(niveau_qualite(cle))
            if couleur:
                item.setForeground(1, QBrush(QColor(couleur)))
            self._arbre.addTopLevelItem(item)
            if cle.reconnue and self._empreinte_locale and cle.empreinte == self._empreinte_locale:
                self._arbre.setItemWidget(item, 3, _chip_machine("cette machine"))
        self._maj_boutons()

    def _selection(self):
        item = self._arbre.currentItem()
        if item is None:
            return None
        empreinte = item.data(0, Qt.UserRole)
        indice = self._arbre.indexOfTopLevelItem(item)
        if 0 <= indice < len(self._cles):
            return self._cles[indice]
        return next((c for c in self._cles if c.empreinte == empreinte), None)

    def _maj_boutons(self):
        libre = not self._occupe
        self._btn_ajouter.setEnabled(libre)
        self._btn_recharger.setEnabled(libre)
        self._btn_fermer.setEnabled(libre)
        cle = self._selection()
        if cle is None:
            self._btn_revoquer.setEnabled(False)
            self._motif.setText("Sélectionne une clé pour la révoquer." if self._cles else "")
            return
        # Pas de fingerprint de session ici (voir la docstring de la classe) :
        # la seule garde qui bloque encore le bouton est « jamais zéro clé ».
        motif = motif_refus_revocation(
            self._cles, cle, "", CIBLE_DROPBEAR.permettre_vide
        )
        self._btn_revoquer.setEnabled(libre and motif is None)
        if motif is not None:
            self._motif.setText(f"Révocation impossible : {motif}")
        elif self._empreinte_locale and cle.empreinte == self._empreinte_locale:
            self._motif.setText(
                f"« {cle.commentaire or 'sans nom'} » est la clé de CETTE machine : "
                "la révoquer l'empêchera de déverrouiller ce serveur à distance "
                "(une autre machine avec sa propre clé le pourra toujours)."
            )
        else:
            self._motif.setText(f"« {cle.commentaire or 'sans nom'} » peut être révoquée.")

    def closeEvent(self, event):
        """Une écriture/initramfs lancée doit rester visible jusqu'à son terme."""
        if self._occupe:
            event.ignore()
            return
        super().closeEvent(event)

    # ------------------------------------------------------- ajout / retrait
    def _ajouter(self):
        saisie = _AjoutCleDropbearDialog.demander(self)
        if saisie is None:
            return
        collee, nom = saisie
        erreur = valider_cle_publique(collee)
        if erreur is not None:
            show_error(self, "Clé refusée", erreur)
            return
        try:
            nouvelles = ajouter_cle(self._cles, composer_ligne(collee, nom))
        except ErreurCles as exc:
            show_error(self, "Clé refusée", str(exc))
            return
        contenu = construire_fichier(nouvelles)
        description = (
            f"Autoriser la clé « {nom} » à déverrouiller le disque chiffré de "
            "ce serveur à distance (dropbear-initramfs).\n\n"
            "Voici le fichier tel qu'il sera écrit ; une copie horodatée de "
            "l'ancien est faite juste avant."
        )
        if not confirm_action(self, "Ajouter une clé de déverrouillage", description, contenu):
            return
        self._ecrire(nouvelles, f"Clé de déverrouillage ajoutée ({nom})", "ajoutée")

    def _revoquer(self):
        cle = self._selection()
        if cle is None:
            return
        nom = cle.commentaire or "sans nom"
        try:
            nouvelles = retirer_cle(
                self._cles, cle.empreinte, "", CIBLE_DROPBEAR.permettre_vide
            )
        except ErreurCles as exc:
            show_error(self, "Révocation impossible", str(exc))
            return
        contenu = construire_fichier(nouvelles)
        avertissement_machine = (
            "\n\n⚠ C'est la clé de CETTE machine : elle ne pourra plus "
            "déverrouiller ce serveur après un redémarrage chiffré."
            if self._empreinte_locale and cle.empreinte == self._empreinte_locale else ""
        )
        description = (
            f"Révoquer la clé « {nom} » : le PC qui la détient ne pourra plus "
            "déverrouiller ce serveur à distance après un redémarrage."
            f"{avertissement_machine}\n\n"
            + (
                f"Il restera {len(nouvelles)} clé(s) de déverrouillage.\n\n"
                if nouvelles else
                "PLUS AUCUNE clé de déverrouillage ne restera : le prochain "
                "démarrage chiffré demandera la phrase de passe sur place, au "
                "clavier du serveur.\n\n"
            )
            + f"{CIBLE_DROPBEAR.rappel}\n\n"
            "Voici le fichier tel qu'il sera écrit ; une copie horodatée de "
            "l'ancien est faite juste avant."
        )
        if not confirm_action(self, "Révoquer une clé de déverrouillage", description,
                              contenu, danger=True):
            return
        self._ecrire(nouvelles, f"Clé de déverrouillage révoquée ({nom})", "révoquée")

    def _ecrire(self, nouvelles: list, titre_evenement: str, verbe: str):
        """Sauvegarde horodatée PUIS écriture atomique — même ordre que la brique 33.

        Depuis la brique 63, les commandes viennent de la CIBLE
        (`core.cles_ssh.CIBLE_DROPBEAR`), partagée avec la page Sécurité : d'où
        la reconstruction de l'initramfs enchaînée après l'écriture, qui manquait
        ici — sans elle, une clé révoquée serait restée active au prochain
        démarrage, une sécurité qu'on croit appliquée.
        """
        contenu = construire_fichier(nouvelles)
        marque = horodatage()
        try:
            cmd_sauvegarde = commande_sauvegarde(marque, CIBLE_DROPBEAR)
            cmd_ecriture = commande_ecriture(contenu, marque, CIBLE_DROPBEAR)
        except ErreurCles as exc:
            show_error(self, "Écriture refusée", str(exc))
            return

        a_sauvegarde, entree_sauvegarde = preparer_sudo(self, cmd_sauvegarde, self._ssh)
        if a_sauvegarde is None:
            return  # saisie du mot de passe sudo annulée : rien n'est envoyé

        self._occupe = True
        self._maj_boutons()

        def terminer():
            self._occupe = False
            journal.info(f"Clés du déverrouillage distant mises à jour ({verbe}).")
            if self._evenement is not None:
                # Jamais l'empreinte ni la ligne de clé (voir CLAUDE.md
                # §Historique) : l'historique est persistant.
                self._evenement(
                    redemarrage.DESTINATION_REDEMARRAGE, titre_evenement, "reussite",
                    "sauvegarde du fichier faite avant modification",
                )
            self.refresh()

        def apres_initramfs(result):
            if result.exit_code != 0:
                self._occupe = False
                detail = (result.stderr or "").strip() or f"code {result.exit_code}"
                show_error(
                    self, "Image de démarrage non reconstruite",
                    "Le fichier de clés A BIEN été modifié, mais "
                    f"« {commande_apres_ecriture(CIBLE_DROPBEAR)} » a échoué "
                    f"({detail}).\n\nTant que l'image n'est pas reconstruite, le "
                    "changement ne prendra pas effet au prochain démarrage : "
                    "relance la commande à la main avant de redémarrer.",
                )
                self.refresh()
                self._maj_boutons()
                return
            terminer()

        def apres_ecriture(result):
            if result.exit_code != 0:
                self._occupe = False
                detail = (result.stderr or "").strip() or f"code {result.exit_code}"
                show_error(
                    self, "Écriture impossible",
                    f"Le fichier n'a PAS été modifié : {detail}\n\n"
                    f"La copie de sauvegarde reste disponible : {self._derniere_copie}",
                )
                self._maj_boutons()
                return
            suite = commande_apres_ecriture(CIBLE_DROPBEAR)
            a_suite, entree_suite = preparer_sudo(self, suite, self._ssh)
            if a_suite is None:
                self._occupe = False
                show_error(
                    self, "Image de démarrage non reconstruite",
                    "Le fichier de clés a bien été modifié, mais l'image de "
                    f"démarrage ne l'a pas été. Lance « {suite} » avant le "
                    "prochain redémarrage, sinon le changement restera sans effet.",
                )
                self.refresh()
                return
            self._etat.setText("Reconstruction de l'image de démarrage…")
            self._ssh.run_async(a_suite, apres_initramfs, input_data=entree_suite)

        def apres_sauvegarde(result):
            if result.exit_code != 0:
                self._occupe = False
                detail = (result.stderr or "").strip() or f"code {result.exit_code}"
                show_error(
                    self, "Sauvegarde impossible",
                    "Le fichier n'a PAS été modifié : la copie de sauvegarde "
                    f"préalable a échoué ({detail}).",
                )
                self._maj_boutons()
                return
            self._derniere_copie = (
                parser_sauvegarde(result.stdout or "")
                or chemin_sauvegarde_cible(marque, CIBLE_DROPBEAR)
            )
            a_ecriture, entree_ecriture = preparer_sudo(self, cmd_ecriture, self._ssh)
            if a_ecriture is None:
                self._occupe = False
                self._maj_boutons()
                return
            self._ssh.run_async(a_ecriture, apres_ecriture, input_data=entree_ecriture)

        self._derniere_copie = chemin_sauvegarde_cible(marque, CIBLE_DROPBEAR)
        self._ssh.run_async(a_sauvegarde, apres_sauvegarde, input_data=entree_sauvegarde)


def get_page():
    """Descripteur de page pour la fenêtre principale (registre par importlib)."""
    from ui.main_window import PageDef

    return PageDef("sante", "Santé serveur", 60, SantePage)
