"""modules/disque.py — page « Disque de sauvegarde » (brique 10).

Permet de dédier un disque du serveur — externe (USB) OU interne (SATA/NVMe
secondaire, ajout du 20/08/2026) — à l'écriture des sauvegardes, chiffré (LUKS)
ou en clair. Un disque « préparé » est un disque DÉDIÉ : le préparer l'efface
entièrement.

Révision du 27/09/2026 (avec Yannis, sur une VM Oracle) : la préparation ne
chiffre plus d'office. Le choix est proposé, avec un conseil calculé
(`core.montages.recommander_chiffrement`) :
  * système du serveur CHIFFRÉ → disque chiffré, que l'appli sait faire ouvrir
    TOUT SEUL après le déverrouillage du système (fichier-clé rangé sur le
    système chiffré + /etc/crypttab + /etc/fstab) — une seule passphrase au
    démarrage, l'originale restant valable en secours ;
  * système EN CLAIR → disque interne/cloud en clair, remonté par fstab (un
    chiffrement qui ne s'ouvre pas seul arrête les sauvegardes à chaque
    redémarrage) ; un disque USB qu'on emporte reste conseillé chiffré.
Depuis le 29/12/2026, l'onglet montre une ligne par emplacement possible, avec un
seul geste (`core.emplacements_sauvegarde`, `modules/emplacements_ui`). La ligne du
disque utilisé dit s'il reviendra seul au démarrage ; un disque configuré mais
absent déclenche une alerte (chip d'accueil `destination`, bandeau Sauvegardes) et
sa ligne propose de le remettre en service. Seul le disque système
(celui qui porte « / ») est exclu par construction ; tout autre disque, externe
ou interne, est sélectionnable — la brique 10 d'origine ne proposait que les
disques externes/amovibles (`TRAN=usb` ou `RM=1` ou `HOTPLUG=1`), ce qui
laissait de côté un disque interne additionnel resté libre.

Cycle de vie (toutes les commandes passent par SSH ; celles qui touchent aux
périphériques bloc — `cryptsetup`, `mkfs`, `mount`, `umount`, `mkdir` du point
de montage — exigent root et portent donc `sudo` en tête, préparé par
`ui.helpers.preparer_sudo`. Restent sans `sudo` les lectures `lsblk`, `findmnt`
et `mountpoint`, qui répondent en simple utilisateur) :
  * scanner (`lsblk`) et reconnaître externe / chiffré / monté ;
  * déverrouiller + monter un disque LUKS, ou monter un disque clair ;
  * PRÉPARER un disque dédié, chiffré ou en clair — l'une des deux seules
    commandes destructives de l'appli (l'autre : formater un disque depuis
    l'onglet Disques de la page Stockage, `core/montages.build_formater_cmd`,
    26/11/2026), lourdement gardée (cible
    explicite, jamais le disque système, double confirmation + saisie
    manuelle) ;
  * faire revenir le disque seul au démarrage (fstab, ou crypttab + fichier-clé
    sur un système chiffré) ;
  * démonter / verrouiller.

Une fois monté, le disque devient la destination des sauvegardes : la brique 04
lit `destination_sauvegarde(config)` et bascule dessus sans autre changement.

Sûreté (voir CLAUDE.md — exception gardée à l'interdiction des commandes
destructives, partagée avec le formatage d'un disque vierge de la brique 77) :
  * le disque système (celui qui porte « / ») est exclu des candidats ;
  * la passphrase n'est jamais en argument ni au journal (passée par stdin via
    `cryptsetup --key-file=-`), jamais en clair sur le disque ; sur un compte
    non-root, elle partage l'entrée standard avec le mot de passe sudo, qui la
    précède, suivi d'un repère (`preparer_sudo(..., entree_programme=passphrase)`) ;
  * avant d'écrire sur « Disque externe », on vérifie que le montage est actif.

Fonctions pures (sans Qt), testées par `tests/test_disque.py` : parsing
`lsblk`/`findmnt`, identification du disque système, filtrage des candidats,
état, construction des commandes, garde de préparation, `destination_sauvegarde`.

Le module expose `get_page()` : la fenêtre principale le découvre par importlib.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from common_styles import COLORS, FONT_PT_MOYEN, GAP_SM, apply_button_style_to_widget
from core.backup_storage import (
    Destination,
    build_mounted_source_check_cmd,
    build_mountpoint_cmd,
    destination_sauvegarde,
    mapper_path,
    noms_disque_sauvegarde,
)
from core import backup_sources, chemins_serveur, coffre_etat, coffre_restic, montages
from core import emplacements_sauvegarde as emplacements
from core import pg_accounts
from core.edition_fichier import (
    ErreurEdition,
    analyser_lecture,
    build_ecriture_cmd,
    build_lecture_cmd,
    empreinte,
    resume_diff,
    resume_ecriture,
)
from core.redemarrage import build_detect_luks_cmd, parse_luks_racine
from core.backup_distant import (
    build_list_cmd,
    build_pull_cmd,
    build_push_cmd,
    expliquer_echec_ssh,
    cible_distante,
    dossiers_a_repliquer,
    resume_sources_repliquees,
    build_lire_etat_envoi_cmd,
    libelle_etat_envoi,
    lire_etat_envoi,
    phrase_retention_a_reposer,
)
from modules.emplacements_ui import (
    CHANGER_DOSSIER,
    DEMARRAGE,
    DialogueChoix,
    ListeEmplacements,
)
from ui.champ_emplacement import demander_emplacement
from ui.helpers import (
    FlowLayout,
    StreamConsole,
    ZoneDefilante,
    adapter_dialogue_ecran,
    amorcer_sudo,
    bouton_copier,
    carte,
    confirm_action,
    preparer_sudo,
    show_error,
    texte_carte,
)

# ============================================================================
#                          FONCTIONS PURES (testables)
# ============================================================================
@dataclass
class Device:
    """Un périphérique bloc renvoyé par `lsblk -P` (disque, partition, mapper)."""

    name: str          # ex. "sdb", "sdb1", "sauvegardes" (mapper)
    pkname: str        # parent immédiat (ex. "sdb" pour "sdb1"), "" si aucun
    dtype: str         # "disk" | "part" | "crypt" | …
    size: int          # taille en octets (0 si inconnue)
    rm: bool           # amovible
    hotplug: bool      # branché à chaud
    tran: str          # transport ("usb", "sata", "nvme"…)
    fstype: str        # système de fichiers ("ext4", "crypto_LUKS", …)
    mountpoint: str    # point de montage ("" si non monté)
    model: str         # modèle (disques)
    serial: str        # numéro de série (disques)
    uuid: str          # UUID de la partition/FS
    # Nom NOYAU (« dm-0 », « nvme0n1p3 »). 26/11/2026 : lsblk donne le PARENT
    # (PKNAME) sous ce nom-là ; pour un volume LVM posé sur un volume chiffré,
    # le parent s'appelle « dm-0 » alors que lsblk affiche son nom de mapper
    # (« dm_crypt-0 »). Sans lui, la chaîne « / → disque » se cassait et le
    # disque système chiffré restait inconnu (tous les gestes grisés).
    kname: str = ""

    @property
    def path(self) -> str:
        if self.dtype == "crypt":
            return f"/dev/mapper/{self.name}"
        return dev_path(self.name)

    @property
    def is_external(self) -> bool:
        return self.tran == "usb" or self.rm or self.hotplug


_PAIR_RE = re.compile(r'(\w+)="([^"]*)"')


def dev_path(name: str) -> str:
    """Nom court `lsblk` → chemin `/dev/…` (idempotent si déjà un chemin)."""
    name = (name or "").strip()
    if name.startswith("/"):
        return name
    return f"/dev/{name}"


def _to_int(text: str) -> int:
    try:
        return int((text or "").strip())
    except (ValueError, TypeError):
        return 0


def parse_lsblk(output: str) -> list[Device]:
    """Parse une sortie `lsblk -b -P -o …` (une ligne = `CLÉ="valeur" …`)."""
    devices: list[Device] = []
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        fields = {key: value for key, value in _PAIR_RE.findall(line)}
        if "NAME" not in fields:
            continue
        devices.append(
            Device(
                name=fields.get("NAME", "").strip(),
                pkname=fields.get("PKNAME", "").strip(),
                dtype=fields.get("TYPE", "").strip(),
                size=_to_int(fields.get("SIZE", "0")),
                rm=fields.get("RM", "0").strip() == "1",
                hotplug=fields.get("HOTPLUG", "0").strip() == "1",
                tran=fields.get("TRAN", "").strip(),
                fstype=fields.get("FSTYPE", "").strip(),
                mountpoint=fields.get("MOUNTPOINT", "").strip(),
                model=fields.get("MODEL", "").strip(),
                serial=fields.get("SERIAL", "").strip(),
                uuid=fields.get("UUID", "").strip(),
                kname=fields.get("KNAME", "").strip(),
            )
        )
    return devices


def parse_findmnt_source(output: str) -> str:
    """Sortie de `findmnt -n -o SOURCE /` → device racine (ex. "/dev/sda2")."""
    for line in output.splitlines():
        line = line.strip()
        if line:
            return line
    return ""


def _short_name(source: str) -> str:
    """"/dev/sda2" → "sda2" ; "/dev/mapper/x" → "x" ; tolérant."""
    src = (source or "").strip()
    if not src:
        return ""
    return src.rsplit("/", 1)[-1]


def _by_name(devices: list[Device]) -> dict[str, Device]:
    """Index par nom affiché ET par nom noyau (voir `Device.kname`)."""
    index = {d.kname: d for d in devices if d.kname}
    index.update({d.name: d for d in devices})
    return index


def disk_of(devices: list[Device], name: str) -> str | None:
    """Remonte de `name` (partition/mapper) jusqu'au disque parent (TYPE=disk)."""
    index = _by_name(devices)
    seen: set[str] = set()
    current = _short_name(name)
    while current and current not in seen:
        seen.add(current)
        dev = index.get(current)
        if dev is None:
            return None
        if dev.dtype == "disk":
            return dev.name
        current = dev.pkname
    return None


def system_disk_name(devices: list[Device], root_source: str) -> str | None:
    """Nom du disque portant « / » (à exclure des candidats).

    26/11/2026 : la SOURCE donnée par findmnt ne porte pas toujours le nom que
    lsblk affiche : « /dev/root » (racine désignée par PARTUUID= au noyau),
    « /dev/sda2[/@] » (sous-volume btrfs), un lien /dev/disk/by-… Le disque
    système restait alors inconnu, et tous les gestes de la page Stockage
    étaient grisés. Repli : le volume que lsblk montre monté sur « / ».
    """
    source = (root_source or "").strip().split("[", 1)[0]
    disque = disk_of(devices, _short_name(source))
    if disque is not None:
        return disque
    racines = {disk_of(devices, d.name) for d in devices if d.mountpoint == "/"}
    racines.discard(None)
    # Une seule réponse possible, sinon rien : mieux vaut griser que deviner.
    return racines.pop() if len(racines) == 1 else None


def descendants(devices: list[Device], disk_name: str) -> list[Device]:
    """Toutes les partitions/mappers dont la chaîne de parenté atteint `disk_name`."""
    return [d for d in devices if d.name != disk_name and disk_of(devices, d.name) == disk_name]


def disk_candidates(devices: list[Device], system_disk: str | None) -> list[Device]:
    """Disques sélectionnables pour la sauvegarde — externes ET internes,
    jamais le disque système (seule exclusion : le préparer l'efface)."""
    return [
        d for d in devices
        if d.dtype == "disk" and d.name != system_disk
    ]


def external_disk_candidates(
    devices: list[Device], system_disk: str | None,
) -> list[Device]:
    """Supports externes proposés par l'assistant « Emporter ».

    La page Disque accepte aussi un disque interne secondaire, car il peut être
    dédié aux sauvegardes permanentes. Pour transporter ponctuellement une
    application, on ne montre que les supports USB/amovibles : moins de choix,
    et surtout aucune chance de désigner un disque interne par mégarde.
    """
    return [d for d in disk_candidates(devices, system_disk) if d.is_external]


def is_disk_encrypted(devices: list[Device], disk_name: str) -> bool:
    """Vrai si le disque lui-même OU une de ses partitions est un conteneur LUKS.

    L'appli chiffre le disque ENTIER (`luksFormat` sur `dev.path`, sans table
    de partitions — voir `build_luksformat_cmd`) : après une préparation,
    c'est le DISQUE qui porte `FSTYPE=crypto_LUKS`, pas une partition. Ne
    regarder que les descendants ratait ce cas (constaté le 25/08/2026) : le
    disque restait affiché « clair », ce qui activait à tort « Monter (non
    chiffré) » (échec `unknown filesystem type 'crypto_LUKS'`) et, surtout,
    désactivait le `luksClose` de `_unmount` (`if encrypted:`) — le mapper
    restait ouvert et le `luksFormat` suivant échouait avec
    « Cannot exclusively open /dev/sda, device in use »."""
    index = _by_name(devices)
    disk = index.get(disk_name)
    if disk is not None and disk.fstype == "crypto_LUKS":
        return True
    return any(d.fstype == "crypto_LUKS" for d in descendants(devices, disk_name))


def is_disk_mounted(devices: list[Device], disk_name: str) -> bool:
    """Vrai si le disque ou l'un de ses descendants (partition/mapper) est monté."""
    index = _by_name(devices)
    disk = index.get(disk_name)
    if disk is not None and disk.mountpoint:
        return True
    return any(d.mountpoint for d in descendants(devices, disk_name))


def disk_state_label(devices: list[Device], disk_name: str) -> str:
    """Libellé d'état lisible pour la liste (« chiffré, monté », « clair »…)."""
    bits = ["chiffré (LUKS)" if is_disk_encrypted(devices, disk_name) else "clair"]
    if is_disk_mounted(devices, disk_name):
        bits.append("monté")
    return ", ".join(bits)


def first_partition(devices: list[Device], disk_name: str) -> Device | None:
    """Première partition d'un disque (là où vit le FS/LUKS)."""
    parts = [d for d in devices if d.dtype == "part" and d.pkname == disk_name]
    parts.sort(key=lambda d: d.name)
    if parts:
        return parts[0]
    return None


def disk_mountpoint(devices: list[Device], disk_name: str) -> str:
    """Point de montage déjà actif d'un disque, ou chaîne vide.

    Un système de fichiers vit le plus souvent sur une partition ou un mapper
    LUKS, mais certains supports sont formatés directement sur le disque.
    """
    index = _by_name(devices)
    disk = index.get(disk_name)
    if disk is not None and disk.mountpoint:
        return disk.mountpoint
    mounted = sorted(
        (d for d in descendants(devices, disk_name) if d.mountpoint),
        key=lambda d: (d.dtype != "crypt", d.name),
    )
    return mounted[0].mountpoint if mounted else ""


def disk_mounted_source(devices: list[Device], disk_name: str) -> Device | None:
    """Volume effectivement monté d'un disque, seulement s'il est non ambigu.

    Un disque peut contenir plusieurs partitions montées. En choisir une « au
    hasard » est acceptable pour un affichage, jamais pour écrire ou démonter.
    Les parcours sensibles refusent donc ce cas et demandent à l'utilisateur de
    ne laisser montée que la partition qu'il veut utiliser.
    """
    index = _by_name(devices)
    disk = index.get(disk_name)
    mounted = []
    if disk is not None and disk.mountpoint:
        mounted.append(disk)
    mounted.extend(d for d in descendants(devices, disk_name) if d.mountpoint)
    return mounted[0] if len(mounted) == 1 else None


def disk_mounted_sources(devices: list[Device], disk_name: str) -> list[Device]:
    """Tous les volumes montés du disque, dans un ordre stable."""
    index = _by_name(devices)
    disk = index.get(disk_name)
    volumes = []
    if disk is not None and disk.mountpoint:
        volumes.append(disk)
    volumes.extend(d for d in descendants(devices, disk_name) if d.mountpoint)
    return sorted(volumes, key=lambda d: d.name)


def disk_mount_sources(devices: list[Device], disk_name: str) -> list[Device]:
    """Volumes clairs formatés que l'utilisateur peut choisir de monter."""
    index = _by_name(devices)
    disk = index.get(disk_name)
    volumes = [
        d for d in devices
        if d.dtype == "part" and d.pkname == disk_name
        and bool(d.fstype) and d.fstype != "crypto_LUKS"
    ]
    if (disk is not None and disk.fstype != "crypto_LUKS"
            and (disk.fstype or not volumes)):
        volumes.append(disk)
    return sorted(volumes, key=lambda d: d.name)


def disk_mount_source(devices: list[Device], disk_name: str) -> Device | None:
    """Volume à monter pour un support clair, seulement s'il est non ambigu."""
    volumes = disk_mount_sources(devices, disk_name)
    return volumes[0] if len(volumes) == 1 else None


def opened_mapper_for_disk(
    devices: list[Device], disk_name: str, mapper: str,
) -> Device | None:
    """Mapper LUKS déjà ouvert sous `mapper`, seulement s'il vient de ce disque.

    Après un démontage sans fermeture du mapper (ou une fermeture interrompue),
    relancer `luksOpen` rend le code 5 « existe déjà ». Reconnaître cet état rend
    le bouton de montage idempotent, sans risquer de réutiliser un mapper de
    même nom appartenant à un autre disque.
    """
    candidate = _by_name(devices).get(_short_name(mapper))
    if candidate is None or candidate.dtype != "crypt":
        return None
    return candidate if disk_of(devices, candidate.name) == disk_name else None


def luks_source(devices: list[Device], disk_name: str) -> Device | None:
    """Retourne le périphérique contenant le conteneur LUKS.

    LUKS peut être directement posé sur le disque entier (/dev/sdb)
    ou sur une partition (/dev/sdb1).
    """
    index = _by_name(devices)
    disk = index.get(disk_name)

    if disk is None:
        return None

    # LUKS directement sur le disque entier.
    if disk.fstype == "crypto_LUKS":
        return disk

    # LUKS sur une partition.
    parts = [
        d for d in devices
        if d.dtype == "part"
        and d.pkname == disk_name
        and d.fstype == "crypto_LUKS"
    ]
    parts.sort(key=lambda d: d.name)

    # Plusieurs conteneurs sur le même disque exigeraient un choix explicite ;
    # n'en déverrouillons jamais arbitrairement un ici.
    return parts[0] if len(parts) == 1 else None

def prepare_guard(devices: list[Device], disk_name: str, system_disk: str | None,
                  *, fstab: list | None = None, crypttab: list | None = None,
                  config=None, avec_demarrage: bool = False) -> str | None:
    """Refuse une préparation dangereuse. Retourne le motif de refus, ou None si OK.

    `avec_demarrage` (relecture bêta du 21/12/2026) : mêmes refus que l'onglet
    Disques (`montages.garde_formatage`) — encore déclaré dans fstab/crypttab,
    volume chiffré ouvert, ensemble LVM/RAID actif — et jamais un disque chiffré
    COMME DISQUE DE DONNÉES par l'onglet Disques (la médiathèque chiffrée
    ressemble trait pour trait à un disque de sauvegarde verrouillé)."""
    index = _by_name(devices)
    dev = index.get(disk_name)
    if dev is None or dev.dtype != "disk":
        return "Sélection invalide : ce n'est pas un disque."
    if system_disk is not None and disk_name == system_disk:
        return "Refus : c'est le disque système (celui qui porte « / »)."
    if is_disk_mounted(devices, disk_name):
        return "Refus : le disque (ou une de ses partitions) est monté. Démontez-le d'abord."
    if avec_demarrage:
        motif = montages.garde_formatage(devices, {}, disk_name, system_disk,
                                         fstab or [], crypttab)
        if motif:
            return motif
        if config is not None and montages.est_donnees_chiffre(config, devices, disk_name):
            return ("Refus : ce disque a été chiffré comme disque de DONNÉES (page "
                    "Stockage, onglet Disques). Pour l'effacer, passez par cet onglet.")
    return None


def build_garde_identite_disque_cmd(dev: Device) -> str:
    """Garde SERVEUR rejouée juste avant d'effacer un disque (« Préparer… »).

    La liste affichée vient d'un scan qui peut dater : si la clé USB a été
    remplacée depuis, un AUTRE disque porte souvent le même `/dev/sdX`, et la
    confirmation montrerait encore le modèle et la série de l'ancien. On
    revérifie donc, dans la même séquence que l'effacement : même taille au
    octet près, même numéro de série (quand le disque en a un), et rien de
    monté dessus (partition, volume LUKS ouvert, swap). Sans sudo : `lsblk`
    répond en simple utilisateur. Un écart = refus, rien n'est effacé.
    """
    q = shlex.quote(dev.path)
    morceaux = [
        f'taille=$(lsblk -dnbo SIZE {q} 2>/dev/null | tr -d " ")',
        f'if [ "$taille" != {shlex.quote(str(dev.size))} ]; then '
        'echo "Ce n’est plus le disque affiché (taille différente) : rescanne." >&2; '
        "exit 1; fi",
    ]
    serie = (dev.serial or "").replace(" ", "")
    if serie:
        morceaux += [
            f'serie=$(lsblk -dno SERIAL {q} 2>/dev/null | tr -d " ")',
            f'if [ "$serie" != {shlex.quote(serie)} ]; then '
            'echo "Ce n’est plus le disque affiché (numéro de série différent) : '
            'rescanne." >&2; exit 1; fi',
        ]
    morceaux.append(
        f"if lsblk -nro MOUNTPOINT {q} 2>/dev/null | grep -q .; then "
        'echo "Ce disque (ou une de ses partitions) est monté : démontez-le d’abord." >&2; '
        "exit 1; fi"
    )
    return "sh -c " + shlex.quote("; ".join(morceaux))


def human_size(n) -> str:
    """Taille lisible (règle commune de `core/tailles.py`) ; « — » si illisible."""
    from core.tailles import taille_lisible
    return taille_lisible(n, "—")


# --------------------------------------------------- constructeurs de commandes
def build_lsblk_cmd() -> str:
    return (
        "lsblk -b -P -o "
        "NAME,PKNAME,TYPE,SIZE,RM,HOTPLUG,TRAN,FSTYPE,MOUNTPOINT,MODEL,SERIAL,UUID,KNAME"
    )


def build_findmnt_root_cmd() -> str:
    return "findmnt -n -o SOURCE /"


def build_isluks_cmd(part_path: str) -> str:
    return f"sudo cryptsetup isLuks {shlex.quote(part_path)}"


def build_luksformat_cmd(disk_path: str) -> str:
    # -q : pas de question interactive ; --key-file=- : passphrase lue sur stdin.
    return f"sudo cryptsetup luksFormat -q --key-file=- {shlex.quote(disk_path)}"


def build_luksopen_cmd(part_path: str, mapper: str) -> str:
    return (f"sudo cryptsetup luksOpen --key-file=- "
            f"{shlex.quote(part_path)} {shlex.quote(mapper)}")


def build_tester_passphrase_cmd(part_path: str) -> str:
    """Le mot de passe ouvre-t-il ce disque ? N'ouvre rien ; il passe sur stdin."""
    return f"sudo cryptsetup open --test-passphrase --key-file=- {shlex.quote(part_path)}"


def build_luksclose_cmd(mapper: str) -> str:
    return f"sudo cryptsetup luksClose {shlex.quote(mapper)}"


def build_luksuuid_cmd(disk_path: str) -> str:
    return f"sudo cryptsetup luksUUID {shlex.quote(disk_path)}"


def build_mkfs_cmd(mapper: str) -> str:
    return f"sudo mkfs.ext4 -q {shlex.quote(mapper_path(mapper))}"


def build_mkdir_cmd(mount: str) -> str:
    return f"sudo mkdir -p {shlex.quote(mount)}"


def build_mount_cmd(source: str, mount: str) -> str:
    return f"sudo mount {shlex.quote(source)} {shlex.quote(mount)}"


# Systèmes de fichiers SANS propriétaire Unix : leur accessibilité pour le
# compte SSH se règle AU MONTAGE (options `uid=`/`gid=`, ci-dessous). Les
# systèmes Unix (ext4, xfs, btrfs…) gardent leur propriété SUR DISQUE — `mkfs`
# les laisse en `root:root` — un `chown` explicite après montage est donc
# nécessaire (`build_chown_mount_cmd`) ; jusqu'au 12/09/2026 rien ne le faisait,
# ce qui rendait tout disque ext4 fraîchement préparé illisible en écriture
# pour un compte SSH non-root (constaté en production sur `/mnt/sauvegardes`).
FSTYPES_SANS_PROPRIETAIRE_UNIX = {"vfat", "exfat", "ntfs", "ntfs3", "fuseblk"}


def build_mount_for_user_cmd(source: str, mount: str, fstype: str) -> str:
    """Montage d'un support de transport accessible au compte SSH.

    FAT/exFAT/NTFS ne stockent pas un propriétaire Unix : sans ces options, un
    montage manuel appartient à root et la sauvegarde échoue ensuite. Les
    systèmes Unix (ext4, xfs, btrfs…) gardent leur propriété sur disque et se
    montent donc normalement — leur appartenance se corrige APRÈS coup, par un
    `chown` (voir `necessite_chown_apres_montage`/`build_chown_mount_cmd`).
    """
    if (fstype or "").lower() in FSTYPES_SANS_PROPRIETAIRE_UNIX:
        return (
            "sudo mount -o uid=$(id -u),gid=$(id -g),umask=0077 "
            f"{shlex.quote(source)} {shlex.quote(mount)}"
        )
    return build_mount_cmd(source, mount)


def necessite_chown_apres_montage(fstype: str) -> bool:
    """Vrai si CE système de fichiers garde sa propriété SUR DISQUE (ext4, xfs,
    btrfs…) et a donc besoin d'un `chown` après montage — faux pour
    FAT/exFAT/NTFS, déjà réglés par les options `uid=`/`gid=` du montage lui-même.
    """
    return (fstype or "").lower() not in FSTYPES_SANS_PROPRIETAIRE_UNIX


def build_chown_mount_cmd(mount: str, user: str) -> str:
    """Donne au compte SSH la propriété d'un point de montage QUE L'APPLI VIENT
    DE MONTER OU FORMATER (disque neuf préparé par `_prepare`, ou disque
    désigné comme destination par `_mount_plain`) — jamais rejoué après coup
    sur un dossier existant qu'elle n'a pas créé elle-même : ce cas reste
    couvert par `core.backup_config.message_droits`, qui explique et laisse
    l'utilisateur corriger en connaissance de cause plutôt que de le faire
    silencieusement à sa place.
    """
    return f"sudo chown {shlex.quote(user)} {shlex.quote(mount)}"


def build_remount_for_user_cmd(source: str, mount: str, fstype: str) -> str | None:
    """Corrige les droits d'un FAT/exFAT/NTFS déjà monté par root.

    Ces formats n'ont pas de propriétaires Unix : ``chown`` ne peut donc rien
    réparer après coup. Un remount avec l'UID/GID du compte SSH est la manière
    fiable de rendre le support inscriptible sans changer son contenu.
    """
    if (fstype or "").lower() not in FSTYPES_SANS_PROPRIETAIRE_UNIX:
        return None
    return (
        "sudo mount -o remount,uid=$(id -u),gid=$(id -g),umask=0077 "
        f"{shlex.quote(source)} {shlex.quote(mount)}"
    )


def build_mount_target_free_cmd(mount: str) -> str:
    """Refuse d'empiler un nouveau montage sur un point déjà occupé."""
    q_mount = shlex.quote(mount)
    return (
        f"if mountpoint -q {q_mount}; then "
        "echo 'Le point de montage est déjà occupé.' >&2; exit 1; fi"
    )


def build_umount_cmd(mount: str) -> str:
    return f"sudo umount {shlex.quote(mount)}"


def build_safe_umount_cmd(source: str, mount: str) -> str:
    """Démonte `mount` seulement s'il contient encore NOTRE périphérique.

    Entre le scan, le montage et la fin d'une grosse copie, l'état peut changer.
    Cette garde évite qu'un nettoyage tardif démonte un autre support qui aurait
    entre-temps pris le même point de montage. Une vraie erreur de démontage est
    conservée : l'interface ne dira donc jamais à tort que l'on peut débrancher.
    """
    q_source = shlex.quote(source)
    q_mount = shlex.quote(mount)
    # Relecture bêta du 21/12/2026 : `umount` réussit sur l'hôte même quand un
    # conteneur garde le disque dans SON espace de montage — il continue alors
    # d'y écrire sans qu'on le voie. Après le démontage, on cherche le disque
    # dans les montages de tous les processus (comme « Éjecter ») ; s'il y est
    # encore, on le remonte tel qu'il était et on refuse.
    script = (
        f"actual=$(findmnt -n -o SOURCE --target {q_mount} 2>/dev/null); "
        f"if [ \"$(readlink -f \"$actual\")\" = \"$(readlink -f {q_source})\" ]; "
        f"then mm=$(mountpoint -d {q_mount}) || exit 1; "
        f"o=$(findmnt -n -o OPTIONS --target {q_mount}); "
        f"umount {q_mount} || exit 1; "
        "for f in /proc/[0-9]*/mountinfo; do "
        "if grep -qs -- \" $mm \" \"$f\"; then "
        f"mount -o \"$o\" {q_source} {q_mount}; "
        "echo 'Refus : une application (un conteneur) garde ce disque ouvert et "
        "continuerait d’y écrire sans qu’on le voie. Le disque a été remonté. "
        "Arrêtez les applications qui l’utilisent, puis recommencez.' >&2; exit 1; "
        "fi; done; "
        "elif [ -z \"$actual\" ]; then exit 0; "
        "else echo 'Le point de montage appartient à un autre support.' >&2; exit 1; fi"
    )
    return f"sudo sh -c {shlex.quote(script)}"


def destination_externe_visible(config, devices: list[Device]) -> bool:
    """État instantané du montage configuré d'après le dernier scan ``lsblk``."""
    mount = noms_disque_sauvegarde(config, avec_defauts=False).point
    if not mount:
        return False
    try:
        source = str(config.get("backup_target_source") or "")
    except (KeyError, AttributeError):
        source = ""
    candidats = [d for d in devices if d.mountpoint == mount]
    if not source:
        return len(candidats) == 1
    uuid_prefix = "/dev/disk/by-uuid/"
    if source.startswith(uuid_prefix):
        return (len(candidats) == 1
                and candidats[0].uuid == source[len(uuid_prefix):])
    return len(candidats) == 1 and candidats[0].path == source


def _date_du_jour() -> str:
    return datetime.now().strftime("%d/%m/%Y")


# ============================================================================
#                          ÉTAPE D'UNE SÉQUENCE (runtime)
# ============================================================================
@dataclass
class _Step:
    """Une commande d'une séquence (montage, préparation…)."""

    label: str
    cmd: str
    input_data: str | None = None
    # Ligne de journal qui remplace la commande (brique 70) : une écriture de
    # fichier embarque tout le fichier, illisible dans le dock Journal.
    resume: str | None = None


def _detail_echec_rsync(res) -> str:
    """Libellé d'historique pour un échec de rsync vers le second serveur :
    l'explication rédigée si le cas est connu, sinon le seul code de retour."""
    explication = expliquer_echec_ssh(res.stderr or "")
    if explication:
        # Première phrase seulement : l'historique reste une ligne courte.
        return explication.split("\n", 1)[0]
    return f"La copie a échoué (code {res.exit_code})."


class _ContenuDistantDialog(QDialog):
    """Sortie de `rsync --list-only` sur le second serveur (brique 62).

    Non-modal — c'est une consultation, pas un geste : l'utilisateur peut
    laisser cette fenêtre ouverte et continuer à travailler sur la page. Texte
    sélectionnable, monospace, bouton « Copier », comme les autres sorties
    serveur du projet (`_DetailDialog` de `ui/helpers.py`), sans le rouge
    d'erreur puisqu'ici tout va bien.
    """

    def __init__(self, parent, cible, listing: str):
        super().__init__(parent)
        self.setWindowTitle("Contenu du second serveur")
        self.setModal(False)
        self.setSizeGripEnabled(True)
        adapter_dialogue_ecran(self, 760, 460, largeur_min=360, hauteur_min=240)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        entete = QLabel(
            f"Fichiers présents sur {cible.user}@{cible.host}:{cible.dir} "
            "(lecture seule — rien n'a été déplacé)."
        )
        entete.setWordWrap(True)
        entete.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(entete)

        self._view = QPlainTextEdit()
        self._view.setReadOnly(True)
        self._view.setPlainText(listing.strip() or "(aucun fichier reçu pour l'instant)")
        self._view.setLineWrapMode(QPlainTextEdit.NoWrap)
        self._view.setFont(QFont("Consolas", 10))
        self._view.setStyleSheet(
            f"QPlainTextEdit {{ background:{COLORS['bg_alt']}; "
            f"color:{COLORS['text_primary']}; border:1px solid {COLORS['border']}; "
            f"border-radius:6px; padding:8px; }}"
        )
        layout.addWidget(self._view, 1)

        ligne = QHBoxLayout()
        ligne.addWidget(bouton_copier(self._view.toPlainText))
        wrap = QCheckBox("Retour à la ligne")
        wrap.toggled.connect(
            lambda on: self._view.setLineWrapMode(
                QPlainTextEdit.WidgetWidth if on else QPlainTextEdit.NoWrap
            )
        )
        ligne.addWidget(wrap)
        ligne.addStretch(1)
        fermer = QPushButton("Fermer")
        apply_button_style_to_widget(fermer, "secondary")
        fermer.clicked.connect(self.accept)
        fermer.setDefault(True)
        ligne.addWidget(fermer)
        layout.addLayout(ligne)


# ============================================================================
#                                  PAGE
# ============================================================================
# « Pousser » / « Récupérer » (rsync) : rsync n'écrit rien pendant qu'il
# copie, et le délai de `run_async` compte le SILENCE. Les 10 min d'avant
# coupaient toute première copie un peu volumineuse, annoncée alors en échec.
_TIMEOUT_RSYNC = 6 * 3600



class TransportPicker(QDialog):
    """Sélecteur partagé d'une clé USB / d'un disque externe côté serveur."""

    def __init__(self, parent, supports: list[Device], devices: list[Device], mode="ecrire"):
        super().__init__(parent)
        self.setWindowTitle("Choisir le support de transport")
        adapter_dialogue_ecran(self, 620, 480, largeur_min=360, hauteur_min=280)
        self._supports = supports

        action = (
            "celui qui contient le paquet à importer"
            if mode == "lire" else "celui qui recevra le paquet"
        )
        layout = QVBoxLayout(self)
        intro = QLabel(
            "Voici les supports externes actuellement branchés au serveur. "
            f"Choisis {action}.\n\n"
            "« Monter » signifie simplement rendre le contenu d'une clé accessible "
            "dans un dossier Linux. L'application s'en charge : vous n'avez aucun chemin "
            "ni aucune commande à connaître."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self._list = QListWidget()
        for dev in supports:
            mount = disk_mountpoint(devices, dev.name)
            chiffre = is_disk_encrypted(devices, dev.name)
            if mount:
                etat = f"déjà monté sur {mount}"
            elif chiffre:
                etat = "chiffré (LUKS) — une phrase secrète sera demandée"
            else:
                source = disk_mount_source(devices, dev.name)
                fs = source.fstype if source is not None and source.fstype else "non formaté"
                etat = f"prêt à être monté — {fs}"
            self._list.addItem(
                f"{dev.model or 'Support sans nom'}  —  {human_size(dev.size)}\n"
                f"{dev.path} · {etat}"
            )
        if supports:
            self._list.setCurrentRow(0)
        self._list.itemDoubleClicked.connect(lambda _item: self.accept())
        layout.addWidget(self._list, 1)

        note = QLabel(
            "Le disque système est volontairement absent de cette liste. Aucun support "
            "ne sera formaté ni effacé par cet assistant."
        )
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(note)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Utiliser ce support")
        buttons.button(QDialogButtonBox.Cancel).setText("Annuler")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @staticmethod
    def choisir(parent, supports: list[Device], devices: list[Device], mode="ecrire"):
        dialog = TransportPicker(parent, supports, devices, mode)
        if dialog.exec() != QDialog.Accepted:
            return None
        row = dialog._list.currentRow()
        return supports[row] if 0 <= row < len(supports) else None

    @staticmethod
    def choisir_volume(parent, devices: list[Device], disk_name: str, *, monte: bool):
        """Choisit une partition quand un disque en expose plusieurs."""
        volumes = (
            disk_mounted_sources(devices, disk_name)
            if monte else disk_mount_sources(devices, disk_name)
        )
        if not volumes:
            return None
        if len(volumes) == 1:
            return volumes[0]
        labels = [
            f"{v.path} — {v.fstype or 'système inconnu'} — {human_size(v.size)}"
            + (f" — monté sur {v.mountpoint}" if v.mountpoint else "")
            for v in volumes
        ]
        choix, ok = QInputDialog.getItem(
            parent, "Choisir la partition",
            "Ce disque contient plusieurs partitions. Laquelle utiliser ?",
            labels, 0, False,
        )
        if not ok:
            return None
        return volumes[labels.index(choix)]


class DisquePage(QWidget):
    """Page « Disque de sauvegarde » : scan, montage, préparation chiffrée."""

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._ssh = services.ssh
        self._config = services.config
        self._vault = getattr(services, "vault", None)

        self._devices: list[Device] = []
        self._system_disk: str | None = None
        self._busy = False
        # Révision du 27/09/2026 : ce qu'il faut pour dire si le disque de
        # sauvegarde reviendra seul au démarrage (lectures SANS sudo).
        self._scan_fait = False
        self._racine_chiffree: bool | None = None
        self._fstab: list = []
        self._fstab_lu = False   # la lecture a réussi (sinon : vide ≠ « rien de déclaré »)
        self._fstab_texte = ""   # texte brut de /etc/fstab (commentaires compris)
        self._crypttab: list | None = None
        self._apres_scan = None       # suite d'un geste, à lancer après relecture

        # Séquence en cours.
        self._cible_nom = ""          # disque de la ligne dont on a cliqué le bouton
        self._libres: dict = {}       # place libre par point de montage
        # Onglet Planning, posé par la page Sauvegardes (mise à jour du serveur
        # après un changement d'emplacement).
        self.planning = None
        self._steps: list[_Step] = []
        self._steps_i = 0
        self._on_steps_ok = None
        self._on_steps_echec = None

        self._build()
        self._ssh.state_changed.connect(self._on_ssh_state)
        self._refresh_destination_banner()

    # ------------------------------------------------------------------ UI
    def _build(self):
        # TOUTE la page défile (aide, bascule, bandeaux compris) : en dehors de la
        # zone défilante, ces blocs de texte étaient comprimés — texte coupé — dès
        # que la fenêtre était courte (écran de 11 pouces).
        enveloppe = QVBoxLayout(self)
        enveloppe.setContentsMargins(0, 0, 0, 0)
        scroll = ZoneDefilante()
        enveloppe.addWidget(scroll)
        layout = scroll.nouveau_contenu(marges=(20, 8, 20, 16), espacement=10)

        # Première copie : une ligne par endroit possible (29/12/2026). Avant,
        # un sélecteur « disque du serveur / disque dédié » vivait à côté d'une
        # liste de disques, et rien ne disait lequel des deux choisissait.
        entete = QHBoxLayout()
        entete.addWidget(self._titre_section("Première copie : sur ce serveur"), 1)
        self._scan_btn = QPushButton("Actualiser")
        apply_button_style_to_widget(self._scan_btn, "reload")
        self._scan_btn.clicked.connect(self.scan)
        entete.addWidget(self._scan_btn, 0, Qt.AlignTop)
        layout.addLayout(entete)
        layout.addWidget(self._sous_titre(
            "Un seul emplacement est utilisé à la fois. De préférence, pas le disque de "
            "vos applications."))
        self._liste = ListeEmplacements()
        self._liste.geste.connect(self._sur_geste)
        layout.addWidget(self._liste)

        # Suivi des opérations sur les disques : visible seulement s'il y en a eu.
        self._console = StreamConsole()
        self._console.setMinimumHeight(160)   # dans une zone défilante : sinon elle s'écrase
        layout.addWidget(self._console)
        self._console.setVisible(False)

        layout.addSpacing(GAP_SM)
        layout.addWidget(self._titre_section("Deuxième copie : ailleurs"))
        layout.addWidget(self._sous_titre(
            "Elle seule protège du vol, de l'incendie et d'une panne de tout le serveur. "
            "Les deux façons peuvent servir ensemble."))
        layout.addWidget(self._build_section_hors_site())
        layout.addWidget(self._build_renvoi_coffre())
        layout.addStretch(1)
        self._rendre_lignes()

    @staticmethod
    def _titre_section(texte: str) -> QLabel:
        label = QLabel(texte)
        label.setStyleSheet(f"font-size:{FONT_PT_MOYEN}px; font-weight:600;")
        return label

    @staticmethod
    def _sous_titre(texte: str) -> QLabel:
        label = QLabel(texte)
        label.setWordWrap(True)
        label.setStyleSheet(f"color:{COLORS['text_secondary']};")
        return label

    # ------------------------------------------------- cycle de vie de la page
    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_destination_banner()
        # La carte « Copie hors-site » lit les sources cochées « Répliquer
        # aussi vers le second serveur ». Elle n'était calculée qu'à la
        # construction de la page (préchargée dès la connexion) : une case
        # cochée ensuite dans l'onglet Sources n'y apparaissait jamais, et la
        # carte affirmait qu'aucune source n'était cochée. On la relit donc à
        # chaque affichage (lecture d'un fichier local, sans réseau).
        self._refresh_section_hors_site()
        if self._ssh.is_connected():
            self.scan()

    def _on_ssh_state(self, state: str):
        if state == "connecté":
            self.scan()
        else:
            self._scan_fait = False
            self._racine_chiffree = None
            self._libres = {}
            self._rendre_lignes()

    def refresh(self):
        """Pour le préchargement de la page Sauvegardes à la connexion : c'est
        ce qui fait apparaître l'alerte « disque non monté » sur l'Accueil."""
        self.scan()

    # ------------------------------------------------------------ scan
    def scan(self):
        if self._busy or not self._ssh.is_connected():
            return
        self._ssh.run_async(build_findmnt_root_cmd(), self._on_findmnt)
        # Lectures du « au démarrage », toutes SANS sudo (rafraîchissement
        # automatique : jamais de dialogue).
        self._ssh.run_async(build_detect_luks_cmd(), self._on_racine)
        self._ssh.run_async(montages.build_fstab_lecture_cmd(), self._on_fstab)
        self._ssh.run_async(montages.build_crypttab_lecture_cmd(), self._on_crypttab)
        self._ssh.run_async(montages.build_df_cmd(), self._on_df)
        self._ssh.run_async(coffre_restic.build_coffre_installe_cmd(), self._on_coffre)

    def _on_df(self, result):
        # `df` rend 1 si UN montage est illisible, en listant quand même les autres.
        self._libres = montages.parse_df(result.stdout)
        self._rendre_lignes()

    def _on_racine(self, result):
        self._racine_chiffree = (
            parse_luks_racine(result.stdout) if result.exit_code == 0 else None
        )
        self._rendre_lignes()

    def _on_fstab(self, result):
        self._fstab = montages.parse_fstab(result.stdout) if result.exit_code == 0 else []
        self._fstab_lu = result.exit_code == 0
        # Texte brut gardé : les commentaires « Disque de données » posés par
        # l'appli désignent les disques à ne jamais proposer comme destination.
        self._fstab_texte = result.stdout if result.exit_code == 0 else ""
        self._rendre_lignes()

    def _on_crypttab(self, result):
        self._crypttab = (
            montages.parse_crypttab(result.stdout) if result.exit_code == 0 else None
        )
        self._rendre_lignes()

    def _on_findmnt(self, result):
        root_source = parse_findmnt_source(result.stdout) if result.exit_code == 0 else ""
        self._pending_root = root_source
        self._ssh.run_async(build_lsblk_cmd(), self._on_lsblk)

    def _on_lsblk(self, result):
        if result.exit_code != 0:
            show_error(self, "Scan des disques",
                       result.stderr.strip() or "Impossible de lister les disques.")
            return
        self._devices = parse_lsblk(result.stdout)
        self._system_disk = system_disk_name(self._devices, getattr(self, "_pending_root", ""))
        self._stabiliser_source()
        self._scan_fait = True
        self._refresh_destination_banner()
        suite, self._apres_scan = self._apres_scan, None
        if suite is not None:
            suite()

    def _stabiliser_source(self):
        """Source retenue sous la forme /dev/sdX (anciens réglages, repli d'une
        préparation) : si CE périphérique est bien monté au point de la
        destination, la remplacer par son UUID, qui ne change jamais
        (relecture bêta du 21/12/2026). Sinon on n'y touche pas : on ne sait
        pas qui porte ce nom maintenant."""
        try:
            if str(self._config.get("backup_target")) != "disque_externe":
                return
            source = str(self._config.get("backup_target_source") or "")
        except KeyError:
            return
        nouvelle = montages.source_stable(source, self._devices,
                                          noms_disque_sauvegarde(self._config).point)
        if nouvelle and nouvelle != source:
            self._config.set("backup_target_source", nouvelle)

    # ------------------------------------------------- lignes et gestes
    def _emplacements(self) -> list:
        return emplacements.lister(
            self._config, self._devices, self._system_disk, self._fstab, self._crypttab,
            self._racine_chiffree, self._libres,
            lambda nom: self._reprise_possible(self._devices, nom) is not None)

    def _rendre_lignes(self):
        """Redessine les emplacements d'après la dernière lecture du serveur."""
        if self._scan_fait:
            self._liste.afficher(self._emplacements())
        else:
            self._liste.afficher([], "Lecture des disques…" if self._ssh.is_connected()
                                 else "Connectez-vous pour voir les disques du serveur.")
        self._update_actions()

    def _sur_geste(self, geste: str, cle: str):
        """Un bouton d'une ligne. Le disque visé est retenu : les gestes qui
        suivent (ouvrir, monter, préparer, démonter) travaillent dessus."""
        if self._busy or not self._require_connected():
            return
        if geste == CHANGER_DOSSIER:
            self._changer_dossier()
        elif geste == DEMARRAGE:
            self._geste_demarrage()
        elif geste == emplacements.UTILISER_DOSSIER:
            self._utiliser_dossier()
        elif geste == emplacements.REMETTRE:
            self._remonter_destination()
        elif geste == emplacements.RETIRER:
            self._cible_nom = cle
            self._retirer_disque()
        elif geste == emplacements.UTILISER_DISQUE:
            self._cible_nom = cle
            self._utiliser_disque()

    def _selected_device(self) -> Device | None:
        """Le disque de la ligne cliquée, tel que lu au dernier passage."""
        return next((d for d in self._devices
                     if d.name == self._cible_nom and d.dtype == "disk"), None)

    def _update_actions(self):
        self._liste.activer(not self._busy)
        self._scan_btn.setEnabled(not self._busy)

    def _utiliser_disque(self):
        """« Utiliser ce disque… » : une seule question, son contenu."""
        dev = self._selected_device()
        if dev is None:
            return
        chiffre = is_disk_encrypted(self._devices, dev.name)
        if is_disk_mounted(self._devices, dev.name):
            # Déjà en service sur le serveur : rien à choisir, rien à effacer.
            self._garder_disque(chiffre)
            return
        motif = self._refus_effacement(dev)
        choix, defaut = emplacements.choix_contenu(
            self._devices, dev, motif, self._racine_chiffree)
        contenu = choix[0].cle == emplacements.GARDER
        nom = " ".join((dev.model or dev.name).split())
        actuel = emplacements.noms_utilises(self._emplacements())
        reponse = DialogueChoix.demander(
            self, f"Utiliser « {nom} » pour les sauvegardes",
            f"Ce disque de {human_size(dev.size)} "
            + ("est chiffré. Que faire de son contenu ?" if chiffre
               else "contient déjà des fichiers. Que faire de son contenu ?" if contenu
               else "est à préparer. Tout ce qu'il porte sera effacé."),
            choix, defaut,
            (f"Les anciennes sauvegardes restent sur « {actuel} ». " if actuel else "")
            + "Le planning du serveur sera à mettre à jour ensuite : l'application vous "
              "le proposera.",
        )
        if reponse == emplacements.GARDER:
            self._garder_disque(chiffre)
        elif reponse:
            self._prepare(chiffrer=reponse == emplacements.CHIFFRER)

    def _garder_disque(self, chiffre: bool):
        if chiffre:
            self._unlock_and_mount()
        else:
            self._mount_plain()

    def _refus_effacement(self, dev: Device) -> str:
        """Pourquoi ce disque ne peut pas être effacé, "" s'il peut l'être."""
        if not self._fstab_lu:
            return ("/etc/fstab n'a pas pu être lu : impossible de vérifier que ce disque "
                    "n'est pas déclaré au démarrage. Actualisez la page.")
        return prepare_guard(self._devices, dev.name, self._system_disk,
                             fstab=self._fstab, crypttab=self._crypttab,
                             config=self._config, avec_demarrage=True) or ""

    def _utiliser_dossier(self):
        """Revenir au dossier du serveur. Le disque actuel reste en place."""
        dossier = str(self._config.get("backup_dir") or "")
        actuel = emplacements.noms_utilises(self._emplacements())
        if QMessageBox.question(
            self, "Utiliser ce dossier",
            f"Les prochaines sauvegardes iront dans {dossier}, sur le serveur lui-même : "
            "une panne de son disque emporterait aussi vos applications.\n\n"
            + (f"Les anciennes sauvegardes restent sur « {actuel} ».\n\n" if actuel else "")
            + "Continuer ?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        self._changer_destination({"backup_target": "interne"})

    def _changer_dossier(self):
        """Autre dossier du serveur pour les copies (aussi dans les Réglages)."""
        actuel = str(self._config.get("backup_dir") or "")
        utilise = destination_sauvegarde(self._config).kind == "interne"
        nouveau = demander_emplacement(
            self, "Changer de dossier",
            "Dossier du serveur où ranger les copies."
            + (f" Les anciennes sauvegardes restent dans {actuel}." if utilise else ""),
            actuel, usage=chemins_serveur.SAUVEGARDES, ssh=self._ssh,
            contexte=lambda: {"stacks_dir": str(self._config.get("stacks_dir") or "")},
            raccourcis=lambda: chemins_serveur.raccourcis(self._config))
        if nouveau and nouveau != actuel:
            self._changer_destination({"backup_dir": nouveau})

    def _changer_destination(self, reglages: dict):
        """Retient la destination, puis propose d'en avertir le serveur.

        Le programme de nuit garde l'ancienne tant qu'il n'est pas mis à jour :
        le proposer tout de suite évite des copies au mauvais endroit."""
        avant = destination_sauvegarde(self._config)
        for cle, valeur in reglages.items():
            if self._config.get(cle) != valeur:
                self._config.set(cle, valeur)
        apres = destination_sauvegarde(self._config)
        if (avant.dir, avant.check_cmd) != (apres.dir, apres.check_cmd):
            suite = self._apres_scan
            self._apres_scan = lambda: self._proposer_planning(suite)
        self._refresh_destination_banner()
        self.scan()

    def _proposer_planning(self, suite=None):
        """Met le planning du serveur d'accord avec la nouvelle destination, puis
        appelle `suite` (réglage « au démarrage » d'un disque neuf)."""
        def fin(_installe=False):
            if suite is not None:
                suite()

        planning = self.planning
        if planning is not None:
            planning.recharger_donnees_locales()
        if (planning is None or planning.occupe
                or not self._config.get("auto_backup_enabled")):
            fin()
            return
        if QMessageBox.question(
            self, "Mettre à jour le planning",
            "Les sauvegardes automatiques du serveur écrivent encore à l'ancien "
            f"emplacement.\n\nLes envoyer maintenant dans "
            f"{destination_sauvegarde(self._config).dir} ?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
        ) != QMessageBox.Yes:
            fin()
            return

        def installe(reussi: bool):
            if not reussi:
                show_error(self, "Planning pas mis à jour",
                           "Le serveur écrit encore à l'ancien emplacement. Le changement "
                           "reste à appliquer dans l'onglet Planning.")
            fin()

        planning.installer(set(), installe)

    # ------------------------------------------------- destination active
    def _refresh_destination_banner(self):
        """Pastille d'accueil et en-tête de la page Sauvegardes, puis les lignes."""
        # Seulement après une vraie lecture : avant, « non monté » serait une
        # fausse alerte.
        if self._scan_fait:
            texte, niveau = montages.resume_destination(
                self._config, self._devices, self._racine_chiffree
            )
            chip = getattr(self._services, "set_status_chip", None)
            if callable(chip):
                chip("destination", f"Sauvegardes : {texte}", niveau)
        self._rendre_lignes()

    # ------------------------------ au démarrage (révision du 27/09/2026)
    def _etat_demarrage(self):
        if not self._scan_fait:
            return None
        return montages.etat_demarrage_sauvegarde(
            self._config, self._devices, self._fstab, self._crypttab,
            self._racine_chiffree,
        )

    def _geste_demarrage(self):
        etat = self._etat_demarrage()
        if self._busy or etat is None or not self._require_connected():
            return
        if etat.geste == montages.GESTE_RENDRE_AUTOMATIQUE:
            self._rendre_automatique()
        elif etat.geste in (montages.GESTE_OUVRIR_AUTO, montages.GESTE_REPARER_OUVERTURE):
            # Même geste : une déclaration existante est gardée si elle est
            # juste, sinon commentée et remplacée (12/12/2026).
            self._ouvrir_automatiquement()
        elif etat.geste == montages.GESTE_CORRIGER_DEMARRAGE:
            self._corriger_demarrage(etat.ligne)

    def _points_reserves(self) -> list[str]:
        """Dossiers qu'un point de montage repris ne doit ni recouvrir ni
        englober : applications, montage temporaire, médiathèque."""
        reserves = []
        for cle in ("stacks_dir", "transport_dir", "mediatheque_dir"):
            try:
                reserves.append(str(self._config.get(cle) or "").strip())
            except KeyError:
                pass
        return [r for r in reserves if r]

    def _reprise_possible(self, devices, nom_disque: str):
        """`montages.noms_a_reprendre` avec tout ce que la page sait : dossiers
        réservés, disque système, points déclarés « Disque de données »."""
        return montages.noms_a_reprendre(
            self._config, devices, nom_disque, self._points_reserves(),
            disque_systeme=self._system_disk,
            points_donnees=montages.points_donnees_declares(
                getattr(self, "_fstab_texte", "")),
        )

    def _proposer_reprise(self, devices, nom_disque: str, relancer,
                          chiffre: bool) -> bool:
        """Disque déjà ouvert ou monté sur le serveur sous d'AUTRES noms que
        ceux retenus : proposer de les reprendre (choix de Yannis, 12/12/2026).

        Rien n'est modifié sur le serveur : seuls les réglages de CE serveur
        changent, puis le geste est relancé avec les noms repris.
        True : la suite est prise en charge ici (reprise, refus ou abandon).
        False : rien à reprendre, ou l'utilisateur préfère le geste habituel.
        """
        reprise = self._reprise_possible(devices, nom_disque)
        if reprise is None:
            return False
        if reprise.motif:
            show_error(self, "Disque déjà en service", reprise.motif)
            return True
        noms = noms_disque_sauvegarde(self._config)
        lignes = []
        if reprise.mapper:
            lignes.append(f"• il est ouvert sous le nom « {reprise.mapper} » "
                          f"(l'application attendait « {noms.mapper} ») ;")
        if reprise.point:
            lignes.append(f"• il est monté sur {reprise.point} "
                          f"(l'application attendait {noms.point}).")
        reponse = QMessageBox.question(
            self, "Disque déjà en service",
            "Ce disque est déjà en service sur le serveur :\n" + "\n".join(lignes)
            + "\n\nRetenir ces noms pour ce serveur ? Rien n'est modifié sur le "
            "serveur : les sauvegardes et le démarrage automatique utiliseront "
            "ces noms. Ses fichiers actuels restent en place.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
        )
        if reponse != QMessageBox.Yes:
            if reprise.mapper and chiffre:
                # Le geste habituel échouerait : un volume LUKS ne s'ouvre pas
                # deux fois sous deux noms.
                show_error(
                    self, "Disque déjà en service",
                    f"Tant que ce disque reste ouvert sous « {reprise.mapper} », "
                    f"l'application ne peut pas l'ouvrir sous « {noms.mapper} ». "
                    "Aucune action n'a été effectuée.",
                )
                return True
            if reprise.point:
                # Disque monté ailleurs : le monter une seconde fois sur le
                # point attendu donnerait deux montages du même disque.
                show_error(
                    self, "Disque déjà en service",
                    f"Ce disque reste monté sur {reprise.point} : l'application ne "
                    "le monte pas une seconde fois. Aucune action n'a été effectuée.",
                )
                return True
            return False
        if reprise.mapper:
            self._config.set("crypt_mapper", reprise.mapper)
            # Une source mémorisée sous l'ancien nom (/dev/mapper/…) suit.
            try:
                source = str(self._config.get("backup_target_source") or "")
            except KeyError:
                source = ""
            if source.startswith("/dev/mapper/"):
                self._config.set("backup_target_source", mapper_path(reprise.mapper))
        if reprise.point:
            self._config.set("crypt_mount", reprise.point)
        self._evenement("Noms du disque de sauvegarde repris du serveur", "info")
        relancer()
        return True

    def _remonter_destination(self):
        """« Remettre en service… » : rouvre et remonte LE disque configuré."""
        nom = montages.disque_sauvegarde_configure(self._config, self._devices)
        if nom is None:
            return
        self._cible_nom = nom
        if is_disk_encrypted(self._devices, nom):
            self._unlock_and_mount()
        else:
            self._mount_plain()

    def _volume_destination(self) -> tuple[Device | None, Device | None]:
        """(disque, volume monté sur le point de la destination)."""
        mount = noms_disque_sauvegarde(self._config).point
        nom = montages.disque_sauvegarde_configure(self._config, self._devices)
        disque = next((d for d in self._devices if d.name == nom), None)
        volume = next((d for d in self._devices if d.mountpoint == mount), None)
        return disque, volume

    def _rendre_automatique(self):
        disque, volume = self._volume_destination()
        mount = noms_disque_sauvegarde(self._config).point
        if disque is None or volume is None or not volume.uuid:
            show_error(self, "Au démarrage",
                       "Montez d'abord le disque de sauvegarde : l'appli a besoin de "
                       "lire son identifiant (UUID) pour le déclarer.")
            return
        options = montages.options_montage(disque.tran, volume.fstype)
        date = _date_du_jour()
        self._modifier_fichiers(
            "Remonter automatiquement au démarrage",
            f"Déclarer le disque de sauvegarde dans /etc/fstab pour qu'il soit remonté "
            f"sur {mount} à chaque démarrage. La ligne ajoutée, champ par champ :\n\n"
            + montages.explication_ligne(volume.uuid, mount, volume.fstype, options)
            + "\n\nPuis le disque est démonté et remonté par cette ligne : c'est elle "
            "qui est testée. (Si une sauvegarde est en cours, attendez qu'elle finisse.)",
            # 12/12/2026 : une ligne déjà là pour ce point (ancien disque) est
            # commentée et remplacée au lieu de bloquer le geste.
            [(montages.FSTAB, lambda texte: montages.declarer_point_fstab(
                texte, volume.uuid, mount, volume.fstype, options, date,
                "Disque de sauvegarde"), "fstab", False)],
            [],
            [_Step("Prise en compte par systemd", montages.build_daemon_reload_cmd()),
             _Step("Démontage puis remontage par /etc/fstab (preuve)",
                   montages.build_remonter_par_fstab_cmd(mount))],
            "Disque de sauvegarde : remonté automatiquement au démarrage",
        )

    def _corriger_demarrage(self, ligne):
        disque, volume = self._volume_destination()
        if ligne is None or disque is None or volume is None:
            show_error(self, "Au démarrage", "Montez d'abord le disque de sauvegarde.")
            return
        date = _date_du_jour()
        problemes = "\n".join(f"• {p}" for p in montages.problemes_ligne(ligne, disque.tran))
        self._modifier_fichiers(
            "Corriger la ligne de démarrage",
            f"La ligne {ligne.index + 1} de /etc/fstab est fragile :\n{problemes}\n\n"
            f"Correction : désigner le disque par son UUID ({volume.uuid}) et ajouter "
            "« nofail ». Les autres options sont conservées ; l'ancienne version reste "
            "juste au-dessus, en commentaire.",
            [(montages.FSTAB, lambda texte: montages.corriger_ligne(
                texte, ligne, volume.uuid, date, disque.tran), "fstab", False)],
            [],
            [_Step("Prise en compte par systemd", montages.build_daemon_reload_cmd()),
             _Step("Démontage puis remontage par /etc/fstab (preuve)",
                   montages.build_remonter_par_fstab_cmd(ligne.point))],
            "Disque de sauvegarde : déclaration de démarrage corrigée",
        )

    def _ouvrir_automatiquement(self):
        if self._racine_chiffree is not True:
            # Le bouton n'existe pas dans ce cas : garde de principe. Une clé sur
            # un système en clair serait un chiffrement de façade.
            show_error(self, "Au démarrage",
                       "Le système du serveur n'est pas chiffré : y poser la clé du "
                       "disque de sauvegarde annulerait son chiffrement.")
            return
        disque, _volume = self._volume_destination()
        mapper = noms_disque_sauvegarde(self._config).mapper
        mount = noms_disque_sauvegarde(self._config).point
        luks = luks_source(self._devices, disque.name) if disque is not None else None
        ouvert = next((d for d in self._devices
                       if d.dtype == "crypt" and d.name == mapper), None)
        if luks is None or ouvert is None or ouvert.mountpoint != mount or not ouvert.uuid:
            show_error(self, "Au démarrage",
                       "Déverrouillez et montez d'abord le disque de sauvegarde : l'appli "
                       "a besoin de le voir ouvert pour préparer son ouverture automatique.")
            return
        try:
            cle = montages.chemin_cle(mapper)
        except montages.ErreurMontage as exc:
            show_error(self, "Au démarrage", str(exc))
            return
        # La clé est-elle déjà autorisée (geste rejoué) ? Alors pas de luksAddKey,
        # et pas besoin de la passphrase.
        a_lancer, entree = preparer_sudo(
            self, montages.build_tester_cle_cmd(luks.path, cle), self._ssh
        )
        if a_lancer is None:
            return
        self._ssh.run_async(
            a_lancer,
            lambda result: self._ouvrir_auto_suite(
                result.exit_code == 0, luks, ouvert, mapper, mount, cle),
            input_data=entree,
        )

    def _ouvrir_auto_suite(self, deja_autorisee, luks, ouvert, mapper, mount, cle):
        passphrase = None
        if not deja_autorisee:
            passphrase = self._ask_passphrase(
                "Passphrase actuelle du disque de sauvegarde", confirm=False
            )
            if passphrase is None:
                return
        date = _date_du_jour()
        avant = [_Step("Création du fichier-clé", montages.build_fichier_cle_cmd(mapper))]
        if not deja_autorisee:
            avant.append(_Step("Autorisation du fichier-clé (luksAddKey)",
                               montages.build_ajouter_cle_cmd(luks.path, cle), passphrase))
        avant.append(_Step("Vérification du fichier-clé",
                           montages.build_tester_cle_cmd(luks.path, cle)))
        # 12/12/2026 : une déclaration déjà présente (essai interrompu, ligne
        # sans fichier-clé, ancien disque) ne bloque plus : gardée si elle est
        # juste, sinon commentée et remplacée. Refus seulement si elle vise un
        # autre disque encore branché. Le fichier est relu juste avant
        # l'écriture : l'analyse ci-dessous ne sert qu'à prévenir l'utilisateur.
        chemins_luks = [luks.path]
        presentes = montages.designations_presentes(self._devices)
        autres_fstab = (f"/dev/mapper/{mapper}",)
        fichiers = [(montages.CRYPTTAB, lambda texte: montages.declarer_ouverture_crypttab(
            texte, mapper, luks.uuid, chemins_luks, cle, date, presentes), "", True)]
        explication = montages.explication_crypttab(mapper, luks.uuid, cle)
        remarques = []
        if self._crypttab is not None:
            analyse = montages.analyser_crypttab_ouverture(
                self._crypttab, mapper, luks.uuid, chemins_luks, cle, presentes)
            if analyse.refus:
                show_error(self, "Au démarrage", analyse.refus)
                return
            remarques.append(montages.resume_remplacements(montages.CRYPTTAB, analyse))
        analyse_fstab = montages.analyser_fstab_point(
            self._fstab, ouvert.uuid, mount, autres_fstab)
        if analyse_fstab.garder is None or analyse_fstab.remplacer:
            options = montages.options_montage()
            fichiers.append((montages.FSTAB, lambda texte: montages.declarer_point_fstab(
                texte, ouvert.uuid, mount, ouvert.fstype, options, date,
                "Disque de sauvegarde", autres_fstab), "fstab", False))
            explication += "\n\n" + montages.explication_ligne(
                ouvert.uuid, mount, ouvert.fstype, options)
            remarques.append(montages.resume_remplacements(montages.FSTAB, analyse_fstab))
        remarques = "".join(f"\n\n{r}" for r in remarques if r)
        self._modifier_fichiers(
            "Ouvrir automatiquement au démarrage",
            "Le système du serveur est chiffré : on range un fichier-clé SUR lui "
            f"({cle}, lisible par root seulement). Au démarrage, une fois le système "
            "déverrouillé (dropbear ou clavier), le disque de sauvegarde s'ouvre avec "
            "cette clé, puis se monte — une seule passphrase à taper.\n\n"
            "Votre passphrase actuelle RESTE valable : c'est elle qui ouvrira le disque "
            "sur une autre machine si le serveur disparaît. Gardez-la précieusement.\n\n"
            + explication
            + remarques
            + "\n\nPreuve, sans redémarrer : le disque est démonté, refermé, rouvert par "
            "systemd avec la clé, puis remonté par /etc/fstab.",
            fichiers,
            avant,
            [_Step("Prise en compte par systemd", montages.build_daemon_reload_cmd()),
             _Step("Fermeture puis réouverture automatique (preuve)",
                   montages.build_preuve_ouverture_auto_cmd(mapper, mount))],
            "Disque de sauvegarde : ouverture automatique au démarrage activée",
        )

    def _modifier_fichiers(self, titre, description, fichiers, etapes_avant,
                           etapes_apres, evenement_ok):
        """Lit chaque fichier (avec son empreinte), transforme, montre les diffs,
        puis enchaîne : étapes préalables → écritures (moteur de la brique 70 :
        empreinte, copie .bak, validateur) → étapes finales. Si une étape échoue
        APRÈS une écriture, propose de remettre les versions précédentes.

        `fichiers` : [(chemin, transformer, validateur, lecture_sudo)].
        """
        lectures = []

        def lire(i):
            if i >= len(fichiers):
                preparer()
                return
            chemin, _t, _v, lecture_sudo = fichiers[i]
            try:
                cmd = build_lecture_cmd(chemin, sudo=lecture_sudo)
            except ErreurEdition as exc:
                show_error(self, titre, str(exc))
                return
            a_lancer, entree = preparer_sudo(self, cmd, self._ssh)
            if a_lancer is None:
                return

            def lu(result):
                lecture = analyser_lecture(result.stdout) if result.exit_code == 0 else None
                if lecture is None or lecture.etat not in ("ok", "absent"):
                    show_error(self, titre, f"Lecture de {chemin} impossible.\n\n"
                               + (result.stderr.strip() or f"Code {result.exit_code}."))
                    return
                lectures.append(lecture)
                lire(i + 1)

            self._ssh.run_async(a_lancer, lu, input_data=entree)

        def preparer():
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            ecrits = []   # (chemin, avant, apres, existait, validateur)
            ecritures = []
            apercus = []
            for (chemin, transformer, validateur, _s), lecture in zip(fichiers, lectures):
                existait = lecture.etat == "ok"
                avant = lecture.contenu if existait else ""
                try:
                    apres = transformer(avant)
                    if existait and apres == avant:
                        # Déclaration déjà juste (12/12/2026) : rien à écrire.
                        continue
                    cmd = build_ecriture_cmd(
                        chemin, apres, ts, sha_attendu=lecture.sha if existait else "",
                        existait=existait, sudo=True, validateur=validateur,
                    )
                except (montages.ErreurMontage, ErreurEdition) as exc:
                    show_error(self, titre, str(exc))
                    return
                ecrits.append((chemin, avant, apres, existait, validateur))
                ecritures.append(_Step(f"Écriture de {chemin}", cmd,
                                       resume=resume_ecriture(chemin, apres)))
                apercus.append(f"Modification de {chemin} :\n{resume_diff(avant, apres)}")
            commandes = "\n".join(e.cmd for e in etapes_avant + etapes_apres)
            apercu = (
                "\n\n".join(apercus)
                + "\n\nChaque original est copié (<fichier>.bak-<date>) avant d'être "
                "remplacé.\n\nCommandes :\n" + commandes
            ) if apercus else (
                "Aucun fichier à modifier : les déclarations sont déjà en place."
                "\n\nCommandes :\n" + commandes
            )
            if not confirm_action(self, titre, description, apercu):
                return
            steps = list(etapes_avant) + ecritures + list(etapes_apres)
            premier_ecrit = len(etapes_avant)

            def echec(index, _result):
                faits = [ecrits[k - premier_ecrit] for k in range(premier_ecrit, index)
                         if premier_ecrit <= k < premier_ecrit + len(ecrits)]
                self._evenement(f"{titre} : échec", "probleme")
                if not faits:
                    return
                reponse = QMessageBox.question(
                    self, titre,
                    "Les fichiers ont été écrits, mais une étape suivante a échoué "
                    "(voir la console). Les versions précédentes sont gardées en "
                    "copie (.bak-…).\n\nRemettre les versions précédentes maintenant ?",
                )
                if reponse == QMessageBox.Yes:
                    self._restaurer_fichiers(faits, titre)

            self._run_steps(
                steps, titre,
                lambda: self._evenement(evenement_ok, "reussite") or self.scan(),
                on_echec=echec,
            )

        lire(0)

    def _restaurer_fichiers(self, faits, titre):
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        steps = []
        for chemin, avant, apres, existait, validateur in faits:
            try:
                # Validation ignorée : c'est le fichier qui était là, on le remet.
                cmd = build_ecriture_cmd(
                    chemin, avant, ts, sha_attendu=empreinte(apres), existait=True,
                    sudo=True, validateur=validateur, ignorer_validation=True,
                )
            except ErreurEdition as exc:
                show_error(self, titre, str(exc))
                return
            steps.append(_Step(f"Remise de {chemin}", cmd, resume=resume_ecriture(chemin, avant)))
        steps.append(_Step("Prise en compte par systemd", montages.build_daemon_reload_cmd()))
        self._run_steps(steps, "Retour en arrière",
                        lambda: self._evenement(f"{titre} : versions précédentes remises",
                                                "info") or self.scan())

    def _evenement(self, titre: str, niveau: str):
        evenement = getattr(self._services, "evenement", None)
        if callable(evenement):
            evenement("sauvegardes", titre, niveau)

    def _build_renvoi_coffre(self) -> QWidget:
        """L'autre façon d'envoyer ses copies sur le second serveur. Le coffre
        garde sa propre page (choix de Yannis, 19/12/2026) : ici, un renvoi."""
        cadre = carte("Coffre hors-site")
        self._lbl_coffre = texte_carte("", secondaire=True)
        cadre.layout().addWidget(self._lbl_coffre)
        self._btn_coffre = QPushButton()
        apply_button_style_to_widget(self._btn_coffre, "secondary")
        self._btn_coffre.clicked.connect(self._ouvrir_coffre)
        cadre.layout().addWidget(self._btn_coffre, 0, Qt.AlignLeft)
        self._dire_coffre("Chiffré, n'envoie que ce qui a changé.", "Ouvrir ou installer")
        return cadre

    def _dire_coffre(self, texte: str, bouton: str, couleur: str = "text_secondary"):
        self._lbl_coffre.setText(texte)
        self._lbl_coffre.setStyleSheet(f"color:{COLORS[couleur]}; border:none;")
        self._btn_coffre.setText(bouton)
        self._btn_coffre.adjustSize()

    def _on_coffre(self, result):
        """Coffre en place ? Si oui, la date du dernier envoi."""
        if result.exit_code != 0:
            self._dire_coffre(
                "Pas installé. Chiffré, n'envoie que ce qui a changé : à préférer pour "
                "les applications volumineuses.", "Installer…")
            return
        if self._btn_coffre.text() != "Ouvrir le coffre":
            self._dire_coffre("Installé. Chiffré, n'envoie que ce qui a changé.",
                              "Ouvrir le coffre")
        self._ssh.run_async(coffre_etat.build_lire_etat_cmd(), self._on_etat_coffre)

    def _on_etat_coffre(self, result):
        if result.exit_code != 0:
            return
        phrase, niveau = coffre_etat.resume_dernier_envoi(
            coffre_etat.lire_etat(result.stdout))
        self._dire_coffre(f"{phrase} Chiffré, n'envoie que ce qui a changé.",
                          "Ouvrir le coffre",
                          "danger" if niveau == "probleme" else "text_secondary")

    def _ouvrir_coffre(self):
        """La page du coffre s'il est installé, sinon son parcours d'installation."""
        if not self._ssh.is_connected():
            show_error(self, "Non connecté", "Connectez-vous d'abord au serveur.")
            return

        def suite(result):
            if result.exit_code == 0 and self._services.page_exists("coffre"):
                self._services.open_page("coffre")
            else:
                self._services.open_page("installation", parcours_id="coffre_hors_site")

        self._ssh.run_async(coffre_restic.build_coffre_installe_cmd(), suite)

    # ---------------------------------------- copie hors-site (briques 59/62)
    def _build_section_hors_site(self) -> QWidget:
        """Carte « Copie hors-site » : état de la réplication, push manuel (59),
        et récupération depuis le second serveur (brique 62).

        `destination_sauvegarde`/`cible_distante` restent INDÉPENDANTES : la
        destination locale (Interne/Externe, ci-dessus) n'est jamais remplacée,
        seulement répliquée EN PLUS quand la réplication est active. « Voir le
        contenu » et « Récupérer » ne restaurent RIEN : ils rapatrient des
        fichiers dans la destination locale, d'où la page Restauration les voit.
        """
        cadre = carte("Copie vers le second serveur")
        self._lbl_hors_site = texte_carte("", secondaire=True)
        cadre.layout().addWidget(self._lbl_hors_site)

        ligne = FlowLayout(espacement=8)
        self._btn_installer_distant = QPushButton("Installer…")
        apply_button_style_to_widget(self._btn_installer_distant, "secondary")
        self._btn_installer_distant.clicked.connect(
            lambda _c=False: self._services.open_page(
                "installation", parcours_id="sauvegarde_distante"))
        ligne.addWidget(self._btn_installer_distant)
        self._btn_pousser = QPushButton("Pousser maintenant")
        apply_button_style_to_widget(self._btn_pousser, "secondary")
        self._btn_pousser.clicked.connect(self._pousser_maintenant)
        ligne.addWidget(self._btn_pousser)

        self._btn_voir_distant = QPushButton("Voir le contenu du second serveur")
        apply_button_style_to_widget(self._btn_voir_distant, "secondary")
        self._btn_voir_distant.clicked.connect(self._voir_contenu_distant)
        ligne.addWidget(self._btn_voir_distant)

        self._btn_recuperer = QPushButton("Récupérer depuis le second serveur")
        apply_button_style_to_widget(self._btn_recuperer, "secondary")
        self._btn_recuperer.clicked.connect(self._recuperer_depuis_distant)
        ligne.addWidget(self._btn_recuperer)
        cadre.layout().addLayout(ligne)

        self._dlg_distant = None  # référence gardée : dialogue non-modal
        self._refresh_section_hors_site()
        return cadre

    def _sources_hors_site(self) -> list:
        """Sources du registre — lecture directe, comme le fait déjà
        `modules/planificateur.py` à chaque geste (pas de cache local ici)."""
        comptes = pg_accounts.charger(pg_accounts.pg_accounts_json_path(self._config))
        return backup_sources.charger_pour_config(self._config, comptes)

    def _dossiers_hors_site(self) -> list[str]:
        """Sous-dossiers à répliquer (brique 60) : un par source cochée
        (`copie_distante`)."""
        dest = destination_sauvegarde(self._config)
        return dossiers_a_repliquer(dest.dir, self._sources_hors_site())

    def _refresh_section_hors_site(self):
        cible = cible_distante(self._config)
        # Couleur normale et lecture en cours périmée : l'état d'envoi est
        # relu (`_lire_etat_hors_site`) seulement quand la copie est active.
        self._gen_etat_hors_site = getattr(self, "_gen_etat_hors_site", 0) + 1
        self._lbl_hors_site.setStyleSheet(
            f"color:{COLORS['text_secondary']}; border:none;"
        )
        # « Voir le contenu » et « Récupérer » ne dépendent PAS des sources
        # cochées pour le push (brique 62) : l'historique sur B ne disparaît
        # jamais, on doit pouvoir le consulter et le rapatrier même si plus
        # aucune source n'est répliquée aujourd'hui. Seule condition : une
        # cible distante configurée.
        self._btn_voir_distant.setEnabled(cible is not None)
        self._btn_recuperer.setEnabled(cible is not None)
        # Pas installée : un seul bouton, pour l'installer.
        self._btn_installer_distant.setVisible(cible is None)
        for bouton in (self._btn_pousser, self._btn_voir_distant, self._btn_recuperer):
            bouton.setVisible(cible is not None)
        if cible is None:
            self._lbl_hors_site.setText(
                "Pas installée. Des sauvegardes entières, lisibles sans outil particulier."
            )
            self._btn_pousser.setEnabled(False)
        elif not self._dossiers_hors_site():
            self._lbl_hors_site.setText(
                f"Configurée vers {cible.user}@{cible.host}:{cible.dir}, mais aucune "
                "application n'est cochée « Copier aussi sur le second serveur » "
                "(onglet Mes applications). La récupération, elle, reste possible."
            )
            self._btn_pousser.setEnabled(False)
        else:
            # Liste des sources envoyées / gardées en local : évite d'ouvrir
            # chaque source pour savoir ce qui part vers le second serveur.
            envoyees, locales = resume_sources_repliquees(self._sources_hors_site())
            texte = (
                f"Active — répliquée vers {cible.user}@{cible.host}:{cible.dir}.\n"
                f"Envoyées : {', '.join(envoyees)}."
            )
            if locales:
                texte += f"\nGardées seulement en local : {', '.join(locales)}."
            texte += (
                "\nPour changer : onglet Mes applications, ouvrez l'application, puis "
                "« Modifier les réglages… »."
            )
            self._lbl_hors_site.setText(texte)
            self._btn_pousser.setEnabled(True)
            self._lire_etat_hors_site(cible, texte)

    def _lire_etat_hors_site(self, cible, texte: str):
        """Complète la carte, sans bloquer : résultat du dernier envoi
        AUTOMATIQUE (fichier écrit par le script cron) et script de nuit
        périmé (copie distante activée ou sources cochées après
        l'installation de la planification). Un échec d'envoi ne doit plus
        passer inaperçu : le second serveur finit par purger ses copies.
        """
        if not self._ssh.is_connected():
            return
        # Lecture plus récente arrivée entre-temps : on ignore l'ancienne.
        self._gen_etat_hors_site = getattr(self, "_gen_etat_hors_site", 0) + 1
        gen = self._gen_etat_hors_site
        # Import local : planificateur importe déjà ce module-ci.
        from modules.planificateur import build_lire_script_cmd, script_a_jour

        def apres_etat(res):
            if gen != self._gen_etat_hors_site or res.exit_code != 0:
                return
            phrase, echec = libelle_etat_envoi(lire_etat_envoi(res.stdout))
            complet = f"{texte}\n{phrase}"
            rappel = phrase_retention_a_reposer(self._config)
            if rappel:
                complet = f"{complet}\n{rappel}"
            self._lbl_hors_site.setText(complet)
            couleur = (COLORS["danger"] if echec
                       else COLORS["warning"] if rappel else COLORS["text_secondary"])
            self._lbl_hors_site.setStyleSheet(f"color:{couleur}; border:none;")
            self._ssh.run_async(
                build_lire_script_cmd(), lambda r: apres_script(r, complet)
            )

        def apres_script(res, complet):
            if gen != self._gen_etat_hors_site or res.exit_code != 0:
                return
            if not self._config.get("auto_backup_enabled"):
                return
            comptes = pg_accounts.charger(pg_accounts.pg_accounts_json_path(self._config))
            sources = backup_sources.charger_pour_config(self._config, comptes)
            a_jour = script_a_jour(
                res.stdout, self._config, destination_sauvegarde(self._config),
                sources, comptes,
            )
            if a_jour is False:
                self._lbl_hors_site.setText(
                    f"{complet}\nDes changements restent à appliquer au serveur : "
                    "onglet Planning."
                )

        self._ssh.run_async(build_lire_etat_envoi_cmd(cible.key_path), apres_etat)

    def _pousser_maintenant(self):
        if not self._require_connected():
            return
        cible = cible_distante(self._config)
        if cible is None:
            return
        dossiers = self._dossiers_hors_site()
        if not dossiers:
            return
        cmd = build_push_cmd(cible, dossiers)
        if not confirm_action(
            self,
            "Pousser vers le second serveur",
            f"Réplique {len(dossiers)} source(s) vers "
            f"{cible.user}@{cible.host}:{cible.dir} (rsync, sans suppression).",
            cmd,
        ):
            return
        self._btn_pousser.setEnabled(False)

        def apres(res):
            self._btn_pousser.setEnabled(True)
            echec = res.exit_code != 0
            if echec:
                brut = (res.stderr or "").strip()
                # Message rédigé pour les échecs SSH connus (identité du second
                # serveur changée, clé refusée…), sinon la sortie de rsync.
                detail = expliquer_echec_ssh(brut, cible) or brut or f"code {res.exit_code}"
                show_error(self, "Poussée échouée", detail)
            self._tracer_hors_site(echec, res)

        self._ssh.run_async(cmd, apres, timeout=_TIMEOUT_RSYNC)

    def _tracer_hors_site(self, echec: bool, res):
        """Historique (brique 24) : trace la poussée MANUELLE (bouton ci-dessus).

        Libellé rédigé uniquement (ni commande, ni sortie serveur). Une
        poussée déclenchée par le script cron se journalise déjà, elle, dans
        le log du script sur le serveur (`log()` du bloc ajouté par
        `modules/planificateur.py`) : sans callback vivant côté appli au
        moment où cron s'exécute, il n'y a rien d'autre à tracer ici pour ce
        cas — accès défensif comme partout depuis la brique 24.
        """
        evenement = getattr(self._services, "evenement", None)
        if evenement is None:
            return
        # Jamais de sortie serveur dans l'historique : un libellé rédigé seulement.
        detail = _detail_echec_rsync(res) if echec else ""
        evenement(
            "sauvegarde_distante",
            "Poussée manuelle vers le second serveur : "
            + ("échec" if echec else "réussie"),
            "probleme" if echec else "reussite",
            detail,
        )

    # ------------------------------------------- récupération (brique 62)
    def _voir_contenu_distant(self):
        """Liste ce que B a reçu — LECTURE SEULE, aucune confirmation (comme le
        Scanner de la page). La sortie s'ouvre dans une fenêtre dédiée non-modale.
        """
        if not self._require_connected():
            return
        cible = cible_distante(self._config)
        if cible is None:
            return
        cmd = build_list_cmd(cible)
        self._btn_voir_distant.setEnabled(False)

        def apres(res):
            self._btn_voir_distant.setEnabled(cible_distante(self._config) is not None)
            if res.exit_code != 0:
                brut = (res.stderr or "").strip()
                show_error(
                    self, "Lecture du second serveur",
                    expliquer_echec_ssh(brut, cible) or brut or f"code {res.exit_code}",
                )
                return
            self._dlg_distant = _ContenuDistantDialog(self, cible, res.stdout or "")
            self._dlg_distant.show()

        self._ssh.run_async(cmd, apres, timeout=120)

    def _recuperer_depuis_distant(self):
        """Rapatrie ce que B a reçu vers la destination locale — additif
        (`--ignore-existing`), jamais `--delete`. Ne restaure RIEN : dépose des
        fichiers, la page Restauration fait le reste avec ses garde-fous.
        """
        if not self._require_connected():
            return
        cible = cible_distante(self._config)
        if cible is None:
            return
        dest = destination_sauvegarde(self._config)
        if dest.check_cmd:
            # Relecture du 21/12/2026 : sans cette garde, un disque de
            # sauvegarde pas encore ouvert faisait écrire rsync dans le point
            # de montage vide, donc sur le disque système.
            def apres_verif(res):
                if res.exit_code != 0:
                    show_error(
                        self, "Récupérer depuis le second serveur",
                        "Le disque de sauvegarde n'est pas monté (ou ce n'est pas le bon "
                        "disque) : rien n'est récupéré, pour ne pas remplir le disque "
                        "système. Ouvrez d'abord le disque de sauvegarde.",
                    )
                    return
                self._confirmer_recuperation(cible, dest)

            self._ssh.run_async(dest.check_cmd, apres_verif)
            return
        self._confirmer_recuperation(cible, dest)

    def _confirmer_recuperation(self, cible, dest):
        """Suite de `_recuperer_depuis_distant`, destination vérifiée."""
        cmd = build_pull_cmd(cible, dest.dir)
        if not confirm_action(
            self,
            "Récupérer depuis le second serveur",
            f"Rapatrie dans {dest.dir} les fichiers présents sur "
            f"{cible.user}@{cible.host}:{cible.dir} et absents localement "
            "(rsync, sans suppression, sans écrasement d'un fichier déjà là). "
            "Ne restaure rien : les fichiers récupérés deviennent visibles "
            "dans la page Restauration.",
            cmd,
        ):
            return
        self._btn_recuperer.setEnabled(False)

        def apres(res):
            self._btn_recuperer.setEnabled(cible_distante(self._config) is not None)
            echec = res.exit_code != 0
            if echec:
                brut = (res.stderr or "").strip()
                detail = expliquer_echec_ssh(brut, cible) or brut or f"code {res.exit_code}"
                show_error(self, "Récupération échouée", detail)
            self._tracer_recuperation(echec, res)

        self._ssh.run_async(cmd, apres, timeout=_TIMEOUT_RSYNC)

    def _tracer_recuperation(self, echec: bool, res):
        """Historique (brique 24) : trace la récupération MANUELLE — même
        contrat que `_tracer_hors_site`, libellé rédigé uniquement."""
        evenement = getattr(self._services, "evenement", None)
        if evenement is None:
            return
        # Jamais de sortie serveur dans l'historique : un libellé rédigé seulement.
        detail = _detail_echec_rsync(res) if echec else ""
        evenement(
            "sauvegarde_distante",
            "Récupération depuis le second serveur : "
            + ("échec" if echec else "réussie"),
            "probleme" if echec else "reussite",
            detail,
        )

    # ------------------------------------------------- actions disque
    def _unlock_and_mount(self):
        dev = self._selected_device()
        if dev is None or not self._require_connected():
            return
        # État frais au moment du clic : le scan affiché peut précéder un
        # démontage interrompu ou une commande passée dans une autre console.
        # C'est précisément dans ce décalage que `luksOpen` répond « existe déjà ».
        self._busy = True
        self._update_actions()
        self._ssh.run_async(
            build_lsblk_cmd(),
            lambda result, name=dev.name: self._unlock_after_scan(name, result),
        )

    def _unlock_after_scan(self, disk_name: str, result):
        self._busy = False
        self._update_actions()
        if result.exit_code != 0:
            show_error(
                self, "Montage du disque",
                result.stderr.strip() or "Impossible de relire l'état des disques.",
            )
            return
        devices = parse_lsblk(result.stdout)
        dev = next(
            (d for d in devices if d.name == disk_name and d.dtype == "disk"), None
        )
        if dev is None:
            show_error(
                self, "Montage du disque",
                "Le disque sélectionné n'est plus présent. Vérifiez son branchement puis relancez la recherche.",
            )
            self.scan()
            return
        luks_dev = luks_source(devices, dev.name)
        # Déjà ouvert sous un autre nom (crypttab à la main, luks-<uuid>…) :
        # proposer de reprendre ce nom plutôt qu'un luksOpen voué à l'échec.
        if self._proposer_reprise(devices, dev.name, self._unlock_and_mount,
                                  chiffre=True):
            return
        if luks_dev is None:
            show_error(
                self,
                "Déverrouillage",
                "Aucun conteneur LUKS trouvé sur ce disque.",
            )
            return
        mapper = noms_disque_sauvegarde(self._config).mapper
        mount = noms_disque_sauvegarde(self._config).point
        mapper_ouvert = opened_mapper_for_disk(devices, dev.name, mapper)
        mapper_meme_nom = next(
            (d for d in devices if d.name == _short_name(mapper) and d.dtype == "crypt"),
            None,
        )
        # L'ancien disque de sauvegarde tient encore l'emplacement : il est
        # démonté et refermé d'abord.
        liberer = self._etapes_liberer(dev.name, devices)
        if liberer is None:
            return
        if mapper_meme_nom is not None and mapper_ouvert is None and not liberer:
            show_error(
                self, "Conflit de volume chiffré",
                f"Le nom /dev/mapper/{mapper} est déjà utilisé par un autre disque. "
                "Aucun montage n'a été tenté.",
            )
            return

        if mapper_ouvert is not None:
            montage_actuel = disk_mountpoint(devices, dev.name)
            if montage_actuel and montage_actuel != mount:
                show_error(
                    self, "Volume déjà monté",
                    f"Ce disque est déjà monté sur {montage_actuel}, et non sur "
                    f"le point attendu {mount}. Aucun second montage n'a été tenté.",
                )
                return
            if montage_actuel == mount:
                self._run_steps(
                    [_Step("Volume déjà monté — aucune action nécessaire",
                           build_mounted_source_check_cmd(mapper_path(mapper), mount))],
                    "Vérification du montage existant",
                    lambda: self._activate_external(
                        chiffre=True, source_path=mapper_path(mapper),
                        uuid_luks=luks_dev.uuid),
                )
                return
            steps = liberer + [
                _Step("Volume LUKS déjà déverrouillé — réutilisation",
                      f"test -b {shlex.quote(mapper_path(mapper))}"),
                _Step("Création du point de montage", build_mkdir_cmd(mount)),
                _Step("Vérification du point de montage", build_mount_target_free_cmd(mount)),
                _Step("Montage", build_mount_cmd(mapper_path(mapper), mount)),
                _Step("Vérification du support monté",
                      build_mounted_source_check_cmd(mapper_path(mapper), mount)),
            ]
            self._run_steps(
                steps, "Montage du volume déjà déverrouillé",
                lambda: self._activate_external(
                    chiffre=True, source_path=mapper_path(mapper),
                    uuid_luks=luks_dev.uuid),
            )
            return

        if liberer and not confirm_action(
            self, "Remplacer le disque de sauvegarde",
            "Le disque qui occupe l'emplacement des sauvegardes va être démonté, puis "
            "celui-ci prendra sa place. Rien n'est effacé, ni sur l'un ni sur l'autre. Si "
            "une sauvegarde est en cours, attendez qu'elle finisse.",
            "\n".join([e.cmd for e in liberer]
                      + [build_luksopen_cmd(luks_dev.path, mapper),
                         build_mount_cmd(mapper_path(mapper), mount)]),
        ):
            return
        # Le mot de passe mémorisé est celui du disque configuré, d'aucun autre.
        configure = montages.disque_sauvegarde_configure(self._config, devices) == dev.name
        passphrase = self._ask_passphrase("Déverrouiller le disque", confirm=False,
                                          memorisee=configure)
        if passphrase is None:
            return
        steps = []
        if liberer:
            # Mauvais mot de passe : le savoir AVANT de démonter l'ancien disque.
            steps.append(_Step("Vérification du mot de passe",
                               build_tester_passphrase_cmd(luks_dev.path), passphrase))
        steps += liberer + [
            _Step("Déverrouillage (LUKS)",
                  build_luksopen_cmd(luks_dev.path, mapper), passphrase),
            _Step("Création du point de montage", build_mkdir_cmd(mount)),
            _Step("Vérification du point de montage", build_mount_target_free_cmd(mount)),
            _Step("Montage", build_mount_cmd(mapper_path(mapper), mount)),
            _Step("Vérification du support monté",
                  build_mounted_source_check_cmd(mapper_path(mapper), mount)),
        ]

        def ouvert():
            self._activate_external(chiffre=True, source_path=mapper_path(mapper),
                                    uuid_luks=luks_dev.uuid)
            if not configure:
                self._maybe_remember_passphrase(passphrase)

        self._run_steps(steps, "Déverrouillage & montage", ouvert)

    def _etapes_liberer(self, disque: str, devices) -> list[_Step] | None:
        """Étapes qui libèrent le dossier et le nom du disque de sauvegarde quand
        l'ANCIEN les occupe encore. [] : rien à libérer. None : c'est un disque
        inconnu qui les tient, on n'y touche pas (l'utilisateur est prévenu)."""
        noms = noms_disque_sauvegarde(self._config)
        monte = next((d for d in devices if d.mountpoint == noms.point), None)
        ouvert = next((d for d in devices
                       if d.dtype == "crypt" and d.name == _short_name(noms.mapper)), None)
        occupants = {disk_of(devices, d.name) for d in (monte, ouvert) if d is not None}
        occupants.discard(disque)
        if not occupants:
            return []
        ancien = montages.disque_sauvegarde_configure(self._config, devices)
        if occupants != {ancien}:
            show_error(
                self, "Emplacement déjà occupé",
                f"Un autre disque que celui des sauvegardes occupe {noms.point}, ou le nom "
                f"« {noms.mapper} ». L'application ne le démonte pas. Aucune action n'a été "
                "effectuée.",
            )
            return None
        etapes = []
        if monte is not None and disk_of(devices, monte.name) == ancien:
            etapes.append(_Step("Démontage de l'ancien disque de sauvegarde",
                                build_safe_umount_cmd(monte.path, noms.point)))
        if ouvert is not None and disk_of(devices, ouvert.name) == ancien:
            etapes.append(_Step("Verrouillage de l'ancien disque de sauvegarde",
                                build_luksclose_cmd(noms.mapper)))
        return etapes

    def _mount_plain(self):
        dev = self._selected_device()
        if dev is None or not self._require_connected():
            return
        # Déjà monté ailleurs (/mnt/backup par fstab…) : reprendre ce point.
        if self._proposer_reprise(self._devices, dev.name, self._mount_plain,
                                  chiffre=False):
            return
        volume = TransportPicker.choisir_volume(
            self, self._devices, dev.name, monte=False,
        )
        if volume is None or not volume.fstype:
            show_error(
                self, "Support ambigu",
                "Ce disque contient plusieurs partitions utilisables. Par sécurité, "
                "l'application ne va pas en choisir une au hasard. Démontez les autres "
                "partitions ou utilisez un support avec une seule partition, puis réessayez.",
            )
            return
        liberer = self._etapes_liberer(dev.name, self._devices)
        if liberer is None:
            return
        # /dev/sdb1 peut devenir /dev/sdc1 après un rebranchement. L'UUID du
        # système de fichiers fournit une identité stable pour les sauvegardes
        # futures ; repli sur le chemin noyau pour les formats sans UUID.
        source = (f"/dev/disk/by-uuid/{volume.uuid}" if volume.uuid else volume.path)
        point = noms_disque_sauvegarde(self._config).point
        if volume.mountpoint and volume.mountpoint == point:
            # Déjà monté au bon endroit (par exemple après une reprise des
            # noms) : un second `mount` échouerait, on vérifie et on active.
            self._run_steps(
                [_Step("Volume déjà monté — aucune action nécessaire",
                       build_mounted_source_check_cmd(source, point))],
                "Vérification du montage existant",
                lambda: self._activate_external(chiffre=False, source_path=source),
            )
            return
        if not confirm_action(
            self,
            "Monter un disque non chiffré",
            "Ce disque n'est PAS chiffré : les sauvegardes qui y seront écrites ne "
            "seront pas protégées en cas de perte ou de vol. Continuer ?",
            "\n".join([e.cmd for e in liberer]
                      + [build_mount_cmd(source, noms_disque_sauvegarde(self._config).point)]),
            danger=True,
        ):
            return
        mount = noms_disque_sauvegarde(self._config).point
        steps = liberer + [
            _Step("Création du point de montage", build_mkdir_cmd(mount)),
            _Step("Vérification du point de montage", build_mount_target_free_cmd(mount)),
            _Step("Montage", build_mount_for_user_cmd(source, mount, volume.fstype)),
            _Step("Vérification du support monté",
                  build_mounted_source_check_cmd(source, mount)),
        ]
        if necessite_chown_apres_montage(volume.fstype):
            steps.append(_Step(
                "Attribution du dossier au compte SSH",
                build_chown_mount_cmd(mount, str(self._config.get("user"))),
            ))
        self._run_steps(steps, "Montage (non chiffré)",
                        lambda: self._activate_external(
                            chiffre=False, source_path=source))

    def _prepare(self, chiffrer: bool):
        """Efface le disque de la ligne cliquée et en fait le disque de sauvegarde."""
        dev = self._selected_device()
        if dev is None or not self._require_connected():
            return
        motif = self._refus_effacement(dev)
        if motif:
            show_error(self, "Préparation refusée", motif)
            return
        liberer = self._etapes_liberer(dev.name, self._devices)
        if liberer is None:
            return

        mapper = noms_disque_sauvegarde(self._config).mapper
        mount = noms_disque_sauvegarde(self._config).point
        # Relecture bêta du 21/12/2026 : même commande d'effacement que l'onglet
        # Disques — garde d'identité (taille, série, UUID vus au scan), rien de
        # monté ni d'ouvert, nom du volume chiffré libre, puis `wipefs` et
        # `mkfs`/`luksFormat`, LE TOUT dans une seule commande serveur.
        try:
            efface = montages.build_formater_cmd(
                dev.path, dev.size, dev.serial,
                noms_disque_sauvegarde(self._config).etiquette, chiffrer,
                mapper if chiffrer else "",
                montages.uuids_du_disque(self._devices, dev.name),
            )
            if liberer:
                # Un refus doit tomber AVANT de démonter l'ancien disque : sinon
                # les sauvegardes s'arrêtent pour rien.
                liberer.insert(0, _Step(
                    "Vérification du disque à effacer",
                    montages.build_verifier_effacement_cmd(
                        dev.path, dev.size, dev.serial,
                        montages.uuids_du_disque(self._devices, dev.name))))
        except montages.ErreurMontage as exc:
            show_error(self, "Préparation refusée", str(exc))
            return
        if chiffrer:
            apercu = "\n".join([
                *(e.cmd for e in liberer),
                efface,
                build_luksopen_cmd(dev.path, mapper),
                build_mkfs_cmd(mapper),
                build_mount_cmd(mapper_path(mapper), mount),
            ])
        else:
            apercu = "\n".join([
                *(e.cmd for e in liberer),
                efface,
                build_mount_cmd(dev.path, mount),
            ])
        taille = human_size(dev.size)
        portee = "externe (USB)" if dev.is_external else "interne (SATA/NVMe)"
        facon = "chiffré" if chiffrer else "formaté en clair (ext4)"
        desc = (
            f"Le disque {portee} « {dev.model or dev.name} » ({taille}, série "
            f"{dev.serial or '—'}) va être ENTIÈREMENT EFFACÉ et {facon}. "
            "Tout son contenu actuel sera définitivement perdu."
        )
        perdu = "\n".join(f"  • {ligne}" for ligne in
                          montages.resume_contenu(self._devices, {}, dev.name))
        desc += f"\n\nCe qui sera perdu :\n{perdu}"
        desc += self._avertissement_migration(dev)
        titre = "Préparer le disque (chiffré)" if chiffrer else "Préparer le disque (en clair)"
        if not confirm_action(self, titre, desc, apercu, danger=True):
            return

        # Deuxième garde : saisie manuelle pour tuer le clic réflexe. Un disque
        # qui porte quelque chose et n'est pas la destination actuelle : taper
        # SON NOM (relecture bêta du 21/12/2026) — EFFACER ne dit pas lequel.
        a_contenu = bool(dev.fstype) or any(
            v.fstype for v in descendants(self._devices, dev.name))
        destination = montages.disque_sauvegarde_configure(self._config, self._devices)
        if a_contenu and destination != dev.name:
            saisie, ok = QInputDialog.getText(
                self, "Confirmation",
                "Cette opération est IRRÉVERSIBLE et ce disque n'est pas vide.\n"
                f"Tape le nom du disque à effacer ({dev.name}) pour confirmer :",
            )
            if not ok or " ".join(saisie.split()).lower() != dev.name.lower():
                return
        else:
            saisie, ok = QInputDialog.getText(
                self, "Confirmation",
                "Cette opération est IRRÉVERSIBLE.\n"
                "Tapez EFFACER (en majuscules) pour confirmer :",
            )
            if not ok or saisie.strip() != "EFFACER":
                return

        if not chiffrer:
            self._preparer_clair(dev, mount, efface, liberer)
            return

        passphrase = self._ask_passphrase("Chiffrer le disque", confirm=True)
        if passphrase is None:
            return

        steps = liberer + [
            _Step("Vérification (c'est bien le disque affiché, rien n'y est monté), "
                  "effacement et chiffrement", efface, passphrase),
            _Step("Ouverture du volume", build_luksopen_cmd(dev.path, mapper), passphrase),
            _Step("Formatage ext4", build_mkfs_cmd(mapper)),
            _Step("Création du point de montage", build_mkdir_cmd(mount)),
            _Step("Vérification du point de montage", build_mount_target_free_cmd(mount)),
            _Step("Montage", build_mount_cmd(mapper_path(mapper), mount)),
            _Step("Vérification du support monté",
                  build_mounted_source_check_cmd(mapper_path(mapper), mount)),
            # ext4 (toujours le format ici, voir build_mkfs_cmd) garde sa
            # propriété sur disque : sans ce chown, le disque neuf reste
            # root:root et un compte SSH non-root ne peut rien y écrire.
            _Step("Attribution du dossier au compte SSH",
                  build_chown_mount_cmd(mount, str(self._config.get("user")))),
        ]
        self._run_steps(steps, "Préparation du disque chiffré",
                        lambda: self._after_prepare(dev.path))

    def _avertissement_migration(self, dev: Device) -> str:
        """Préparer le disque qui EST la destination actuelle efface les
        sauvegardes qu'il porte : le dire, et dire comment ne pas les perdre.
        Décision du 27/09/2026 : avertir et guider, pas de copie automatique."""
        if str(self._config.get("backup_target")) != "disque_externe":
            return ""
        if montages.disque_sauvegarde_configure(self._config, self._devices) != dev.name:
            return ""
        mount = noms_disque_sauvegarde(self._config).point
        return (
            "\n\n⚠ C'est le disque de sauvegarde ACTUEL : les sauvegardes qu'il "
            "contient seront effacées avec lui. Pour ne pas les perdre :\n"
            "• si la copie vers le second serveur est configurée (plus haut sur cette page), "
            "poussez-la d'abord ;\n"
            "• sinon, copiez-les ailleurs à la main, par exemple sur un disque de "
            f"données : sudo cp -a {mount}/. /mnt/donnees/sauvegardes-avant-migration/\n"
            "• et, juste après la préparation, lancez « Sauvegarder maintenant » "
            "pour repartir d'un exemplaire complet."
        )

    def _preparer_clair(self, dev: Device, mount: str, efface: str, liberer: list):
        steps = liberer + [
            _Step("Vérification (c'est bien le disque affiché, rien n'y est monté), "
                  "effacement et formatage ext4", efface),
            _Step("Création du point de montage", build_mkdir_cmd(mount)),
            _Step("Vérification du point de montage", build_mount_target_free_cmd(mount)),
            _Step("Montage", build_mount_cmd(dev.path, mount)),
            _Step("Vérification du support monté",
                  build_mounted_source_check_cmd(dev.path, mount)),
            _Step("Attribution du dossier au compte SSH",
                  build_chown_mount_cmd(mount, str(self._config.get("user")))),
        ]
        self._run_steps(steps, "Préparation du disque en clair",
                        lambda: self._apres_preparation_clair(dev.path))

    def _apres_preparation_clair(self, disk_path: str):
        """L'UUID du système de fichiers neuf devient la source attendue (stable,
        contrairement à /dev/sdX), puis on propose le remontage automatique."""
        def lu(result):
            uuid = result.stdout.strip() if result.exit_code == 0 else ""
            if not uuid:
                # Relecture bêta du 21/12/2026 : jamais /dev/sdX comme source
                # retenue — après un redémarrage, ce nom peut désigner un AUTRE
                # disque (pris alors pour le disque de sauvegarde, et celui-ci
                # pour un disque de données). Le disque est prêt et monté :
                # l'utilisateur le retient d'un clic après relecture.
                self._config.set("crypt_luks_uuid", "")
                self._evenement("Disque de sauvegarde préparé (en clair)", "reussite")
                show_error(
                    self, "Disque préparé",
                    "Le disque est formaté et monté, mais son identifiant (UUID) n'a "
                    "pas pu être lu. Actualisez la page, puis « Utiliser ce disque… » "
                    "pour en faire la destination des sauvegardes.")
                self.scan()
                return
            source = f"/dev/disk/by-uuid/{uuid}"
            self._config.set("crypt_luks_uuid", "")
            self._apres_scan = self._proposer_demarrage_apres_preparation
            self._activate_external(chiffre=False, source_path=source)
            self._evenement("Disque de sauvegarde préparé (en clair)", "reussite")

        self._ssh.run_async(montages.build_uuid_cmd(disk_path), lu)

    def _proposer_demarrage_apres_preparation(self):
        etat = self._etat_demarrage()
        if etat is None or etat.geste == montages.GESTE_AUCUN:
            return
        reponse = QMessageBox.question(
            self, "Au démarrage",
            "Le disque est prêt et monté.\n\n" + etat.message
            + "\n\nLe régler maintenant pour qu'il revienne seul après un redémarrage ?",
        )
        if reponse == QMessageBox.Yes:
            self._geste_demarrage()

    def _retirer_disque(self):
        """« Retirer ce disque… » : dire où iront les copies suivantes. Avant,
        elles revenaient sur le disque système sans que rien ne le dise."""
        dev = self._selected_device()
        if dev is None:
            return
        dossier = str(self._config.get("backup_dir") or "")
        reponse = DialogueChoix.demander(
            self, "Retirer le disque de sauvegarde",
            "Ce disque va être démonté, et verrouillé s'il est chiffré. Ses sauvegardes "
            "restent dessus. Où iront les prochaines ?",
            [emplacements.Choix(
                "attendre", "Nulle part tant qu'il n'est pas revenu",
                "Pour l'emporter quelque temps. Les sauvegardes s'arrêtent, et "
                "l'application le rappelle."),
             emplacements.Choix(
                "dossier", f"Dans le dossier {dossier} du serveur",
                "Les sauvegardes continuent, mais une panne du serveur emporterait vos "
                "applications et leurs copies.")],
            note="Pour passer directement à un autre disque : annulez, puis « Utiliser ce "
                 "disque… » sur sa ligne.")
        if reponse:
            self._unmount(vers_dossier=reponse == "dossier")

    def _unmount(self, vers_dossier: bool):
        dev = self._selected_device()
        if dev is None or not self._require_connected():
            return
        mapper = noms_disque_sauvegarde(self._config).mapper
        mount = noms_disque_sauvegarde(self._config).point
        volume = TransportPicker.choisir_volume(
            self, self._devices, dev.name, monte=True,
        )
        if volume is None or volume.mountpoint != mount:
            show_error(
                self, "Démontage refusé",
                "Le support sélectionné n'est pas l'unique volume monté au point "
                f"attendu ({mount}). L'application ne démontera pas un autre disque par erreur.",
            )
            return
        encrypted = is_disk_encrypted(self._devices, dev.name)
        steps = [_Step("Démontage", build_safe_umount_cmd(volume.path, mount))]
        if encrypted:
            if volume.dtype != "crypt" or volume.name != _short_name(mapper):
                show_error(
                    self, "Verrouillage refusé",
                    "Le volume monté ne correspond pas au mapper LUKS configuré. "
                    "Aucune action n'a été effectuée.",
                )
                return
            steps.append(_Step("Verrouillage (LUKS)", build_luksclose_cmd(mapper)))
        if not confirm_action(
            self, "Retirer le disque de sauvegarde",
            "Le disque pourra ensuite être débranché. Si une sauvegarde est en cours, "
            "attendez qu'elle finisse.", "\n".join(e.cmd for e in steps),
        ):
            return
        self._run_steps(steps, "Démontage",
                        self._deactivate_external if vers_dossier else self.scan)

    # ------------------------------------------------- suites d'activation
    def _activate_external(self, chiffre: bool, source_path: str = "", uuid_luks: str = ""):
        self._changer_destination({
            "backup_target_chiffre": bool(chiffre),
            "backup_target_source": source_path,
            # Identifiant du disque chiffré : celui d'un ancien disque le ferait
            # encore passer pour le disque de sauvegarde.
            "crypt_luks_uuid": uuid_luks if chiffre else "",
            "backup_target": "disque_externe",
        })

    def _after_prepare(self, disk_path: str):
        # Enregistre l'UUID LUKS pour retrouver le disque plus tard. `luksUUID`
        # lit l'en-tête du périphérique : root aussi. Le mot de passe sudo vient
        # d'être saisi pour la préparation, donc aucune invite supplémentaire.
        a_lancer, entree = preparer_sudo(self, build_luksuuid_cmd(disk_path), self._ssh)
        if a_lancer is not None:
            self._ssh.run_async(a_lancer, self._on_luksuuid, input_data=entree)
        # Système chiffré : proposer tout de suite l'ouverture automatique.
        self._apres_scan = self._proposer_demarrage_apres_preparation
        self._evenement("Disque de sauvegarde préparé (chiffré)", "reussite")
        self._activate_external(chiffre=True, source_path=mapper_path(
            noms_disque_sauvegarde(self._config).mapper))

    def _on_luksuuid(self, result):
        if result.exit_code == 0 and result.stdout.strip():
            self._config.set("crypt_luks_uuid", result.stdout.strip())

    def _deactivate_external(self):
        self._changer_destination({
            "backup_target": "interne",
            "backup_target_chiffre": False,
            "backup_target_source": "",
        })

    # ------------------------------------------------- passphrase
    def _ask_passphrase(self, titre: str, confirm: bool,
                        memorisee: bool = True) -> str | None:
        """Demande la passphrase (masquée). Coffre d'abord si mémorisation active.

        Retourne None si annulé. Pour `confirm=True`, exige une double saisie
        identique et non vide. `memorisee=False` : disque dont la passphrase
        gardée n'est pas la bonne, on la demande et on ne retient rien encore.
        """
        # Réutiliser la passphrase mémorisée (déverrouillage seulement).
        if not confirm and memorisee and self._vault_can_read():
            secret = self._vault.get_secret("disk_passphrase")
            if secret:
                return secret

        first, ok = QInputDialog.getText(self, titre, "Passphrase :", QLineEdit.Password)
        if not ok:
            return None
        if confirm:
            if not first:
                show_error(self, "Passphrase vide", "Choisissez une passphrase.")
                return None
            second, ok2 = QInputDialog.getText(
                self, titre, "Confirme la passphrase :", QLineEdit.Password
            )
            if not ok2:
                return None
            if first != second:
                show_error(self, "Confirmation", "Les deux passphrases diffèrent.")
                return None
        if memorisee:
            self._maybe_remember_passphrase(first)
        return first

    def _vault_can_read(self) -> bool:
        return (
            self._vault is not None
            and bool(self._config.get("remember_disk_passphrase"))
            and self._vault.is_enabled()
            and self._vault.is_unlocked()
        )

    def _maybe_remember_passphrase(self, passphrase: str):
        if not passphrase:
            return
        if self._vault_can_read():
            try:
                self._vault.set_secret("disk_passphrase", passphrase)
            except Exception:  # noqa: BLE001 — mémorisation non bloquante
                pass

    # ------------------------------------------------- séquence de commandes
    def _run_steps(self, steps: list[_Step], titre: str, on_ok, on_echec=None):
        # Mot de passe sudo demandé UNE fois, avant de commencer : sans cela,
        # l'invite tomberait au milieu d'une séquence déjà entamée (disque
        # chiffré puis formatage à moitié fait, par exemple).
        if not amorcer_sudo(self, [s.cmd for s in steps], self._ssh):
            show_error(
                self, "Droits insuffisants",
                "Ces commandes (cryptsetup, mount, mkfs) ne fonctionnent qu'en "
                "root : sans le mot de passe sudo, rien n'est lancé.",
            )
            return
        self._steps = steps
        self._steps_i = 0
        self._on_steps_ok = on_ok
        self._on_steps_echec = on_echec
        self._begin()
        self._console.clear()
        self._console.append_line(f"== {titre} ==")
        self._run_next_step()

    def _run_next_step(self):
        if self._steps_i >= len(self._steps):
            self._console.append_html(
                f"<span style='color:{COLORS['success_log']};'>✔ Terminé</span>"
            )
            self._end()
            if self._on_steps_ok is not None:
                self._on_steps_ok()
            return
        step = self._steps[self._steps_i]
        self._console.append_line(f"▶ {step.label}")
        # `entree_programme` : la passphrase LUKS suit le mot de passe sudo sur
        # la même entrée standard (voir `preparer_sudo`). Le mot de passe étant
        # déjà en mémoire (amorcé plus haut), aucune invite ne surgit ici.
        a_lancer, entree = preparer_sudo(self, step.cmd, self._ssh,
                                         entree_programme=step.input_data)
        if a_lancer is None:
            self._console.append_html(
                f"<span style='color:{COLORS['danger']};'>✖ {step.label} (annulé)</span>"
            )
            self._end()
            return
        self._ssh.run_async(a_lancer, self._on_step_done, input_data=entree,
                            resume=step.resume)

    def _on_step_done(self, result):
        step = self._steps[self._steps_i]
        if result.exit_code != 0:
            self._console.append_html(
                f"<span style='color:{COLORS['danger']};'>✖ {step.label} "
                f"(code {result.exit_code})</span>"
            )
            if result.stderr.strip():
                self._console.append_line(result.stderr.strip())
            self._end()
            show_error(self, "Opération interrompue",
                       f"« {step.label} » a échoué (voir la console et le journal).")
            if self._on_steps_echec is not None:
                self._on_steps_echec(self._steps_i, result)
            return
        self._console.append_html(
            f"<span style='color:{COLORS['success_log']};'>✔ {step.label}</span>"
        )
        self._steps_i += 1
        self._run_next_step()

    # ------------------------------------------------- état commun
    def geste_en_cours(self) -> str:
        """Libellé du geste qu'une fermeture couperait (contre-relecture du lot 4,
        N2) : une série d'étapes sur le disque de sauvegarde, pas une lecture."""
        if getattr(self, "_geste_actif", False):
            return "une opération sur le disque de sauvegarde (Sauvegardes → Où vont les copies)"
        return ""

    def _begin(self):
        self._busy = True
        self._geste_actif = True
        self._console.setVisible(True)
        self._console.set_running(True)
        self._update_actions()

    def _end(self):
        self._busy = False
        self._geste_actif = False
        self._console.set_running(False)
        self._update_actions()

    def _require_connected(self) -> bool:
        if self._ssh.is_connected():
            return True
        show_error(self, "Non connecté",
                   "Connectez-vous au serveur (menu Fichier → Se connecter) avant d'agir sur le disque.")
        return False


def get_page():
    """Descripteur de page pour la fenêtre principale (registre par importlib)."""
    from ui.main_window import PageDef

    return PageDef("disque", "Disque de sauvegarde", 45, DisquePage)
