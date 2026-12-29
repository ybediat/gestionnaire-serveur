"""core/montages.py — disques et montages de l'hôte (brique 77).

Logique PURE (sans Qt, sans réseau) de la section « Disques et montages » de
l'onglet Stockage du tableau de bord : on y lit les disques (`lsblk`), le
fichier `/etc/fstab`, le remplissage (`df`), et l'on en tire pour chaque disque
un RÔLE (système / sauvegarde / vierge / données) et, pour chaque volume de
données, un VERDICT qui est la vraie leçon de la brique :

  * « monté pour cette session seulement » — tout marche jusqu'au prochain
    redémarrage, puis les applications écrivent dans le dossier VIDE du disque
    système, qui se remplit en silence ;
  * « déclaré par /dev/sdX » — un nom attribué dans l'ordre de détection, qui
    peut changer d'un démarrage à l'autre ;
  * « déclaré sans nofail » — si le disque manque au démarrage, Ubuntu s'arrête
    en mode de secours, et sur une VM distante (Oracle) il n'y a plus de SSH.

L'analyse porte sur TOUTES les lignes de fstab, qu'elles aient été écrites par
l'appli ou à la main : c'est précisément le second cas qu'il faut savoir
corriger.

Les trois transformations de fstab (`ajouter_ligne`, `corriger_ligne`,
`desactiver_ligne`) rendent un NOUVEAU texte ; l'écriture sur le serveur passe
par le moteur de l'éditeur de fichier (brique 70, `core.edition_fichier`) —
empreinte revérifiée, copie `.bak-<ts>`, validateur `findmnt --verify`,
temporaire + `mv`. Il n'y a pas de second écrivain de fichier dans l'appli.

Les `Device` viennent de `modules.disque.parse_lsblk` (brique 10) : le parseur
n'est pas dupliqué ici. La commande `lsblk` est celle de la brique 10, étendue
de deux colonnes (`LABEL`, `PTTYPE`) lues à part par `parse_lsblk_extras`.

Règles de sûreté (voir CLAUDE.md) : toute écriture commence par `sudo` ; un
script multi-lignes s'enveloppe en `sudo sh -c '…'` ; jamais de `rm -r`, de
`mkfs -F`, de `wipefs` ni de `dd`. Le formatage (`build_mkfs_vierge_cmd`) rejoue
sa garde « disque vierge » CÔTÉ SERVEUR, dans la même commande : le disque peut
avoir changé depuis le scan.
"""
from __future__ import annotations

import posixpath
import re
import shlex
import unicodedata
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Iterable

from core.backup_storage import noms_disque_sauvegarde

if TYPE_CHECKING:  # pragma: no cover - annotations seulement
    from modules.disque import Device


class ErreurMontage(ValueError):
    """Refus motivé (point de montage invalide, ligne fstab introuvable…)."""


# ============================================================================
#                                LECTURES
# ============================================================================
_COLONNES_EXTRAS = "LABEL,PTTYPE"


def build_lsblk_cmd() -> str:
    """`lsblk` de la brique 10, + LABEL et PTTYPE.

    PTTYPE dit si un disque porte une table de partitions (même vide) : sans
    lui, un disque partitionné mais sans partition ressemblerait à un vierge.
    LABEL permet de reconnaître une ligne fstab `LABEL=…`.
    """
    from modules.disque import build_lsblk_cmd as lsblk_brique_10

    return f"{lsblk_brique_10()},{_COLONNES_EXTRAS}"


_PAIR_RE = re.compile(r'(\w+)="([^"]*)"')


def parse_lsblk_extras(sortie: str) -> dict[str, dict[str, str]]:
    """{nom: {"label": …, "pttype": …}} depuis la même sortie `lsblk -P`."""
    extras: dict[str, dict[str, str]] = {}
    for ligne in (sortie or "").splitlines():
        champs = dict(_PAIR_RE.findall(ligne))
        nom = champs.get("NAME", "").strip()
        if nom:
            extras[nom] = {
                "label": champs.get("LABEL", "").strip(),
                "pttype": champs.get("PTTYPE", "").strip(),
            }
    return extras


def build_fstab_lecture_cmd() -> str:
    """Lecture d'affichage : `/etc/fstab` est lisible par tous, pas de sudo."""
    return "cat /etc/fstab"


def build_df_cmd() -> str:
    """Remplissage de chaque système de fichiers monté, en octets."""
    return "df -B1 --output=target,size,used,avail"


def build_docker_root_cmd() -> str:
    """Dossier racine de Docker (images, volumes) — le groupe docker suffit."""
    return "docker info -f '{{.DockerRootDir}}'"


@dataclass(frozen=True)
class Remplissage:
    taille: int
    utilise: int
    libre: int

    @property
    def pourcentage(self) -> int:
        if self.taille <= 0:
            return 0
        return round(100 * self.utilise / self.taille)


def parse_df(sortie: str) -> dict[str, Remplissage]:
    """Sortie de `build_df_cmd` → {point de montage: Remplissage}.

    Les trois nombres sont pris à DROITE : un point de montage contenant une
    espace reste lisible.
    """
    resultat: dict[str, Remplissage] = {}
    for ligne in (sortie or "").splitlines():
        morceaux = ligne.rsplit(None, 3)
        if len(morceaux) != 4:
            continue
        point, taille, utilise, libre = morceaux
        try:
            resultat[point.strip()] = Remplissage(int(taille), int(utilise), int(libre))
        except ValueError:
            continue  # ligne d'en-tête « Mounted on 1B-blocks Used Avail »
    return resultat


def parse_docker_root(sortie: str) -> str:
    for ligne in (sortie or "").splitlines():
        ligne = ligne.strip()
        if ligne.startswith("/"):
            return posixpath.normpath(ligne)
    return ""


# ============================================================================
#                                 FSTAB
# ============================================================================
@dataclass(frozen=True)
class LigneFstab:
    """Une ligne ACTIVE de fstab (ni vide, ni commentaire)."""

    index: int                 # numéro de ligne dans le fichier (0 = première)
    source: str                # "UUID=…", "/dev/sdc", "LABEL=…"
    point: str                 # point de montage (échappements \040 décodés)
    fstype: str
    options: tuple[str, ...]
    brute: str                 # la ligne telle qu'écrite

    @property
    def a_nofail(self) -> bool:
        return "nofail" in self.options

    @property
    def a_netdev(self) -> bool:
        return "_netdev" in self.options


def _decoder_fstab(champ: str) -> str:
    """fstab échappe espace, tabulation et antislash en octal (`\\040`…)."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), champ)


def parse_fstab(texte: str) -> list[LigneFstab]:
    lignes: list[LigneFstab] = []
    for index, brute in enumerate((texte or "").splitlines()):
        propre = brute.strip()
        if not propre or propre.startswith("#"):
            continue
        champs = propre.split()
        if len(champs) < 2:
            continue
        options = tuple(
            o for o in (champs[3] if len(champs) > 3 else "defaults").split(",") if o
        )
        lignes.append(
            LigneFstab(
                index=index,
                source=champs[0],
                point=posixpath.normpath(_decoder_fstab(champs[1]))
                if champs[1].startswith("/") else champs[1],
                fstype=champs[2] if len(champs) > 2 else "auto",
                options=options,
                brute=brute,
            )
        )
    return lignes


# Noms attribués par le noyau dans l'ordre de détection : ils peuvent changer
# d'un démarrage à l'autre (un disque ajouté, un ordre de détection différent).
# Les chemins `/dev/disk/by-*`, `/dev/mapper/*` et `/dev/oracleoci/*` sont
# stables, eux.
_NOM_NOYAU_RE = re.compile(r"^/dev/(sd[a-z]+|vd[a-z]+|xvd[a-z]+|hd[a-z]+|nvme\d+n\d+)(p?\d+)?$")


def designation_fragile(source: str) -> bool:
    """Vrai si `source` désigne le disque par un nom qui peut changer."""
    return bool(_NOM_NOYAU_RE.match(source or ""))


# Types sans périphérique bloc : ils ne sont jamais « orphelins ».
_FSTYPES_VIRTUELS = {
    "swap", "tmpfs", "proc", "sysfs", "devpts", "devtmpfs", "none", "bind",
    "nfs", "nfs4", "cifs", "smb3", "sshfs", "fuse", "fuse.sshfs", "overlay",
    "efivarfs", "securityfs", "cgroup", "cgroup2", "debugfs", "hugetlbfs",
}


def _designe_un_bloc(ligne: LigneFstab) -> bool:
    if ligne.fstype in _FSTYPES_VIRTUELS or "bind" in ligne.options:
        return False
    return ligne.source.startswith(
        ("UUID=", "LABEL=", "PARTUUID=", "PARTLABEL=", "/dev/")
    )


def correspond(ligne: LigneFstab, volume: "Device", label: str = "") -> bool:
    """Cette ligne de fstab désigne-t-elle ce volume ?

    Par identifiant d'abord (UUID, LABEL, chemin), puis par point de montage :
    un chemin stable comme `/dev/oracleoci/oraclevdb` ne se résout pas depuis
    le PC, mais si le volume est monté là où la ligne le dit, c'est lui.
    """
    source = ligne.source
    if source.startswith("UUID="):
        if volume.uuid and source[5:].strip('"').lower() == volume.uuid.lower():
            return True
    elif source.startswith("LABEL="):
        if label and source[6:].strip('"') == label:
            return True
    elif source.startswith("/dev/disk/by-uuid/"):
        if volume.uuid and source.rsplit("/", 1)[-1].lower() == volume.uuid.lower():
            return True
    elif source.startswith("/dev/"):
        if source == volume.path:
            return True
    return bool(volume.mountpoint) and volume.mountpoint == ligne.point


# ============================================================================
#                           RÔLES DES DISQUES
# ============================================================================
ROLE_SYSTEME = "systeme"
ROLE_SAUVEGARDE = "sauvegarde"
ROLE_VIERGE = "vierge"
ROLE_DONNEES = "donnees"

LIBELLES_ROLE = {
    ROLE_SYSTEME: "Disque système",
    ROLE_SAUVEGARDE: "Disque de sauvegarde",
    ROLE_VIERGE: "Disque vierge",
    ROLE_DONNEES: "Disque de données",
}

# Formats Linux que l'appli sait monter et déclarer. Un format Windows
# (FAT/NTFS) n'a pas de propriétaire Unix et demande des options de montage
# propres : il reste affiché, sans geste.
FSTYPES_GERES = {"ext4", "ext3", "ext2", "xfs", "btrfs"}


def _cfg(config, cle: str, defaut=""):
    try:
        valeur = config.get(cle)
    except (KeyError, AttributeError):
        return defaut
    return defaut if valeur is None else valeur


def disques_sauvegarde(config, devices: list["Device"]) -> set[str]:
    """Disques gérés par la page Sauvegardes → Où vont les copies (brique 10).

    Reconnus par le point de montage de la destination, sa source déclarée,
    le mapper LUKS ou l'UUID LUKS retenus — et tout disque chiffré : l'appli ne
    sait déverrouiller un LUKS que depuis cette page-là.
    """
    from modules.disque import disk_of, is_disk_encrypted

    noms: set[str] = set()
    if _cfg(config, "backup_target") == "disque_externe":
        point = noms_disque_sauvegarde(config, avec_defauts=False).point
        source = str(_cfg(config, "backup_target_source"))
        for d in devices:
            if point and d.mountpoint == point:
                noms.add(disk_of(devices, d.name) or "")
            if source.startswith("/dev/disk/by-uuid/"):
                if d.uuid and d.uuid == source.rsplit("/", 1)[-1]:
                    noms.add(disk_of(devices, d.name) or "")
            elif source and d.path == source:
                noms.add(disk_of(devices, d.name) or "")
    mapper = noms_disque_sauvegarde(config, avec_defauts=False).mapper
    uuid_luks = str(_cfg(config, "crypt_luks_uuid"))
    for d in devices:
        if mapper and d.dtype == "crypt" and d.name == mapper:
            noms.add(disk_of(devices, d.name) or "")
        if uuid_luks and d.uuid == uuid_luks:
            noms.add(disk_of(devices, d.name) or "")
    # Tout AUTRE disque chiffré reste présumé « de sauvegarde » (c'est le seul
    # chiffrement que l'appli posait avant le 26/11/2026), sauf s'il a été
    # chiffré COMME DISQUE DE DONNÉES par l'onglet Disques : son UUID LUKS est
    # alors retenu dans `disques_donnees_chiffres`.
    donnees = luks_donnees(config)
    for d in devices:
        if d.dtype == "disk" and is_disk_encrypted(devices, d.name):
            if luks_du_disque(devices, d.name) in donnees:
                continue
            noms.add(d.name)
    noms.discard("")
    return noms


# Clé de configuration (par serveur, sans secret) : UUID LUKS des disques de
# DONNÉES chiffrés par l'onglet Disques de la page Stockage.
CLE_DONNEES_CHIFFRES = "disques_donnees_chiffres"


def _uuid_norme(uuid: str) -> str:
    """UUID comparable : minuscules, sans blancs ni guillemets."""
    return str(uuid or "").strip().strip('"').lower()


def luks_donnees(config) -> set[str]:
    """UUID LUKS (normalisés) des disques de données chiffrés par l'appli."""
    valeur = _cfg(config, CLE_DONNEES_CHIFFRES, [])
    if not isinstance(valeur, (list, tuple)):
        return set()
    return {u for u in (_uuid_norme(v) for v in valeur) if u}


def ajouter_luks_donnees(config, uuid_luks: str) -> list[str]:
    """Nouvelle liste (triée, sans doublon) avec `uuid_luks` en plus."""
    uuids = luks_donnees(config)
    norme = _uuid_norme(uuid_luks)
    if norme:
        uuids.add(norme)
    return sorted(uuids)


def luks_du_disque(devices: list["Device"], nom: str) -> str:
    """UUID (normalisé) du conteneur LUKS porté par ce disque, ou ""."""
    from modules.disque import luks_source

    source = luks_source(devices, nom)
    return _uuid_norme(source.uuid) if source is not None else ""


def est_donnees_chiffre(config, devices: list["Device"], nom: str) -> bool:
    """Disque de données chiffré par l'appli (UUID LUKS retenu en config)."""
    uuid = luks_du_disque(devices, nom)
    return bool(uuid) and uuid in luks_donnees(config)


def volume_chiffre_ouvert(devices: list["Device"], nom: str) -> "Device | None":
    """Le volume déverrouillé (`/dev/mapper/…`) de ce disque, s'il est ouvert."""
    from modules.disque import descendants

    return next((d for d in descendants(devices, nom) if d.dtype == "crypt"), None)


def est_vierge(devices: list["Device"], extras: dict, nom: str) -> bool:
    """Aucune partition, aucun système de fichiers, aucune table de partitions."""
    from modules.disque import descendants

    disque = next((d for d in devices if d.name == nom), None)
    if disque is None or disque.dtype != "disk":
        return False
    if disque.fstype or (extras.get(nom) or {}).get("pttype"):
        return False
    return not descendants(devices, nom)


def role_disque(
    devices: list["Device"], extras: dict, nom: str,
    disque_systeme: str | None, sauvegarde: set[str],
) -> str:
    if disque_systeme and nom == disque_systeme:
        return ROLE_SYSTEME
    if nom in sauvegarde:
        return ROLE_SAUVEGARDE
    if est_vierge(devices, extras, nom):
        return ROLE_VIERGE
    return ROLE_DONNEES


def disques(devices: list["Device"]) -> list["Device"]:
    """Les disques physiques (ni boucle, ni lecteur optique), dans l'ordre."""
    return sorted((d for d in devices if d.dtype == "disk"), key=lambda d: d.name)


# ============================================================================
#                 CAMEMBERT D'UN DISQUE (partitions, utilisé, libre)
# ============================================================================
GENRE_PARTITION = "partition"
GENRE_NON_ALLOUE = "non_alloue"
# Espace hors partitions ignoré sous ce seuil : l'alignement laisse toujours
# quelques Mo en tête et en fin de disque, sans intérêt pour l'utilisateur.
_SEUIL_NON_ALLOUE = 0.01


@dataclass(frozen=True)
class PartCamembert:
    """Une part du camembert d'un disque : une partition, ou l'espace libre de
    toute partition. `utilise` vaut None quand on ne sait pas (non montée,
    chiffrée fermée, swap, non allouée)."""

    libelle: str
    taille: int
    utilise: int | None = None
    genre: str = GENRE_PARTITION

    @property
    def pourcentage(self) -> int | None:
        if self.utilise is None or self.taille <= 0:
            return None
        return round(100 * self.utilise / self.taille)


def _enfants(devices: list["Device"], nom: str) -> list["Device"]:
    """Toute la descendance d'un périphérique (chiffrement, LVM…), en profondeur."""
    resultat = []
    a_voir = [nom]
    while a_voir:
        parent = a_voir.pop()
        # PKNAME est le nom NOYAU du parent (« dm-0 » sous un LVM chiffré) :
        # comparer aux deux noms (26/11/2026, voir `Device.kname`).
        noms = {parent} | {getattr(d, "kname", "") for d in devices if d.name == parent}
        noms.discard("")
        for d in devices:
            if d.pkname in noms and d not in resultat:
                resultat.append(d)
                a_voir.append(d.name)
    return resultat


def _part_de(devices, df: dict, porteur: "Device") -> PartCamembert:
    """Part d'une partition (ou du disque entier formaté) : son occupation est
    celle des systèmes de fichiers montés qu'elle porte, elle-même comprise
    (une partition chiffrée est montée par son mapper)."""
    points = []
    for d in [porteur, *_enfants(devices, porteur.name)]:
        point = (d.mountpoint or "").strip()
        if point and point not in points:
            points.append(point)
    remplis = [df[p] for p in points if p in df]
    utilise = None
    if remplis:
        taille_fs = sum(r.taille for r in remplis)
        if taille_fs > 0:
            # Proportion du système de fichiers rapportée à la taille de la
            # partition : `df` ne compte pas l'en-tête du système de fichiers.
            fraction = min(1.0, sum(r.utilise for r in remplis) / taille_fs)
            utilise = round(porteur.size * fraction)
    if points:
        libelle = ", ".join("swap" if p.upper() == "[SWAP]" else p for p in points)
    else:
        libelle = f"{porteur.name} (non montée)"
    return PartCamembert(libelle, max(0, porteur.size), utilise)


def parts_camembert(devices: list["Device"], df: dict, nom: str) -> list[PartCamembert]:
    """Parts du camembert du disque `nom`, dans l'ordre des partitions.

    Une part par partition (ou une seule pour un disque formaté sans table de
    partitions, chiffré ou non), puis l'espace non alloué s'il dépasse 1 % du
    disque. Disque inconnu ou de taille nulle : liste vide.
    """
    disque = next((d for d in devices if d.name == nom), None)
    if disque is None or disque.size <= 0:
        return []
    partitions = [d for d in devices if d.pkname == nom and d.dtype == "part"]
    if partitions:
        parts = [_part_de(devices, df, p) for p in partitions]
    elif disque.fstype or _enfants(devices, nom):
        parts = [_part_de(devices, df, disque)]
    else:
        parts = []  # disque vierge : tout est « non alloué »
    reste = disque.size - sum(p.taille for p in parts)
    if reste > disque.size * _SEUIL_NON_ALLOUE:
        parts.append(PartCamembert("Non alloué", reste, None, GENRE_NON_ALLOUE))
    return parts


def volumes_du_disque(devices: list["Device"], nom: str) -> list["Device"]:
    """Systèmes de fichiers portés par ce disque (partitions formatées, ou le
    disque entier quand il est formaté sans table de partitions)."""
    from modules.disque import descendants

    disque = next((d for d in devices if d.name == nom), None)
    volumes = [d for d in descendants(devices, nom) if d.fstype and d.dtype != "crypt"]
    if disque is not None and disque.fstype:
        volumes.insert(0, disque)
    return volumes


# ============================================================================
#                          VERDICT D'UN VOLUME
# ============================================================================
GESTE_MONTER = "monter"                 # monter pour cette session (choix du point)
GESTE_MONTER_FSTAB = "monter_fstab"     # monter ce que fstab déclare déjà
GESTE_DEMONTER = "demonter"
GESTE_PERMANENT = "permanent"           # ajouter une ligne fstab
GESTE_CORRIGER = "corriger"             # réécrire la ligne existante
GESTE_DESACTIVER = "desactiver"         # commenter la ligne existante
GESTE_EXPLORER = "explorer"

ETAT_OK = "ok"
ETAT_TEMPORAIRE = "temporaire"
ETAT_ABSENT = "declare_absent"
ETAT_A_CORRIGER = "a_corriger"
ETAT_INUTILISE = "inutilise"
ETAT_NON_GERE = "non_gere"

MSG_FRAGILE = (
    "Désigné au démarrage par un nom qui peut changer d'un démarrage à l'autre "
    "({source}) : le jour où l'ordre des disques change, c'est un AUTRE disque "
    "qui sera monté ici, ou aucun."
)
MSG_SANS_NOFAIL = (
    "Déclaré sans « nofail » : s'il manque au démarrage, le serveur ne "
    "redémarrera pas — et sur un serveur distant, vous perdrez l'accès SSH."
)
MSG_SANS_NETDEV = (
    "Disque réseau (iSCSI) déclaré sans « _netdev » : au démarrage, il peut être "
    "cherché avant que le réseau ne soit prêt."
)


@dataclass(frozen=True)
class Verdict:
    etat: str
    niveau: str                         # "ok" | "warning" | "info"
    message: str
    gestes: tuple[str, ...] = ()
    ligne: LigneFstab | None = None
    problemes: tuple[str, ...] = field(default_factory=tuple)


def problemes_ligne(ligne: LigneFstab, tran: str = "") -> list[str]:
    problemes = []
    if designation_fragile(ligne.source):
        problemes.append(MSG_FRAGILE.format(source=ligne.source))
    if not ligne.a_nofail:
        problemes.append(MSG_SANS_NOFAIL)
    if tran == "iscsi" and not ligne.a_netdev:
        problemes.append(MSG_SANS_NETDEV)
    return problemes


def analyser_volume(
    volume: "Device", fstab: list[LigneFstab], label: str = "", tran: str = "",
) -> Verdict:
    """Le verdict en une phrase — et les gestes qui y répondent."""
    if volume.fstype not in FSTYPES_GERES:
        gestes = (GESTE_EXPLORER,) if volume.mountpoint else ()
        return Verdict(
            ETAT_NON_GERE, "info",
            f"Système de fichiers « {volume.fstype or 'inconnu'} » : l'appli ne "
            "monte que les formats Linux (ext4, xfs, btrfs).",
            gestes,
        )
    lignes = [l for l in fstab if correspond(l, volume, label)]
    monte = bool(volume.mountpoint)
    if lignes:
        ligne = lignes[0]
        problemes = problemes_ligne(ligne, tran)
        if not monte:
            return Verdict(
                ETAT_ABSENT, "warning",
                f"Déclaré au démarrage sur {ligne.point}, mais pas monté : il n'a "
                "pas pu l'être, ou a été démonté depuis.",
                (GESTE_MONTER_FSTAB,) + ((GESTE_CORRIGER,) if problemes else ())
                + (GESTE_DESACTIVER,),
                ligne, tuple(problemes),
            )
        # « Corriger » ne répond qu'aux défauts de LA LIGNE : un disque monté
        # ailleurs que là où elle le place se règle en le démontant.
        corrigeable = bool(problemes)
        if volume.mountpoint != ligne.point:
            problemes.insert(
                0,
                f"Monté sur {volume.mountpoint} alors que le démarrage le place "
                f"sur {ligne.point} : au prochain redémarrage, il changera de place.",
            )
        gestes_communs = (GESTE_EXPLORER, GESTE_DEMONTER, GESTE_DESACTIVER)
        if problemes:
            return Verdict(
                ETAT_A_CORRIGER, "warning",
                "Monté et déclaré au démarrage, mais la déclaration est fragile.",
                ((GESTE_CORRIGER,) if corrigeable else ()) + gestes_communs,
                ligne, tuple(problemes),
            )
        return Verdict(
            ETAT_OK, "ok",
            "Monté, et remonté automatiquement à chaque démarrage.",
            gestes_communs, ligne,
        )
    if monte:
        return Verdict(
            ETAT_TEMPORAIRE, "warning",
            "Monté pour cette session seulement : au prochain redémarrage, il ne "
            "sera plus là — et ce qui écrit dans son dossier écrira sur le disque "
            "système.",
            (GESTE_PERMANENT, GESTE_EXPLORER, GESTE_DEMONTER),
        )
    return Verdict(
        ETAT_INUTILISE, "info",
        "Formaté, mais ni monté ni déclaré au démarrage.",
        (GESTE_MONTER,),
    )


def lignes_orphelines(
    fstab: list[LigneFstab], devices: list["Device"], extras: dict,
) -> list[LigneFstab]:
    """Lignes de fstab qui visent un disque introuvable.

    Sans `nofail`, c'est un redémarrage bloqué qui attend son heure. Une ligne
    dont le point est monté n'est jamais orpheline (les images cloud déclarent
    « / » par `LABEL=cloudimg-rootfs`, par exemple).
    """
    montes = {d.mountpoint for d in devices if d.mountpoint}
    orphelines = []
    for ligne in fstab:
        if not _designe_un_bloc(ligne) or ligne.point in montes:
            continue
        if any(correspond(ligne, d, (extras.get(d.name) or {}).get("label", ""))
               for d in devices):
            continue
        orphelines.append(ligne)
    return orphelines


# ============================================================================
#                       QUI UTILISE CE POINT DE MONTAGE
# ============================================================================
def sous(point: str, chemin: str) -> bool:
    """`chemin` est-il `point` ou à l'intérieur ? (`/mnt/donnees2` n'est PAS
    dans `/mnt/donnees`.)"""
    if not point or not chemin:
        return False
    point = posixpath.normpath(point)
    chemin = posixpath.normpath(chemin)
    if point == "/":
        return chemin.startswith("/")
    return chemin == point or chemin.startswith(point + "/")


@dataclass(frozen=True)
class Utilisateur:
    nom: str
    detail: str
    en_marche: bool = False
    bloquant: bool = False      # empêche le démontage à lui seul


def utilisateurs_du_montage(
    point: str, binds: Iterable = (), volumes: Iterable = (),
    conteneurs: Iterable = (), docker_root: str = "", destination: str = "",
) -> list[Utilisateur]:
    """Ce qui vit sous `point` : conteneurs (montages liés), volumes Docker,
    Docker lui-même, destination des sauvegardes."""
    en_marche = {c.name for c in conteneurs if getattr(c, "running", False)}
    resultat: list[Utilisateur] = []
    par_conteneur: dict[str, list[str]] = {}
    for b in binds:
        if sous(point, b.source):
            par_conteneur.setdefault(b.container, []).append(b.destination)
    for nom in sorted(par_conteneur):
        actif = nom in en_marche
        resultat.append(Utilisateur(
            nom, ", ".join(sorted(set(par_conteneur[nom]))), actif, actif,
        ))
    for v in volumes:
        if v.mountpoint and sous(point, v.mountpoint):
            resultat.append(Utilisateur(f"volume {v.name}", v.mountpoint))
    if docker_root and sous(point, docker_root):
        resultat.append(Utilisateur(
            "Docker", f"images et volumes ({docker_root})", True, True,
        ))
    if destination and sous(point, destination):
        resultat.append(Utilisateur("Sauvegardes", f"destination ({destination})"))
    return resultat


def resume_utilisateurs(utilisateurs: list[Utilisateur]) -> str:
    if not utilisateurs:
        return "Rien de connu n'utilise ce disque."
    morceaux = []
    for u in utilisateurs:
        etat = "" if not u.bloquant else " — en marche"
        morceaux.append(f"{u.nom} ({u.detail}){etat}")
    return "Utilisé par : " + " · ".join(morceaux)


def bloquants_demontage(utilisateurs: list[Utilisateur]) -> list[str]:
    return [u.nom for u in utilisateurs if u.bloquant]


# ============================================================================
#                          POINT DE MONTAGE
# ============================================================================
POINT_PAR_DEFAUT = "/mnt/donnees"


def valider_point_montage(point: str, reserves: Iterable[str] = ()) -> str:
    """Point de montage normalisé, ou `ErreurMontage` motivée.

    Uniquement SOUS `/mnt/` ou `/srv/` : monter par-dessus `/var`, `/home` ou
    `/etc` cacherait le système lui-même. `reserves` : chemins qu'on ne doit ni
    recouvrir ni englober (dossier des stacks, racine de Docker).
    """
    # Règle unique des emplacements (core/chemins_serveur.py, 22/12/2026) :
    # la même que le sélecteur de dossiers et la saisie à la main.
    from core import chemins_serveur

    verdict = chemins_serveur.controler(
        point, chemins_serveur.POINT_MONTAGE, reserves=tuple(reserves))
    if not verdict.accepte:
        raise ErreurMontage(verdict.message)
    return verdict.chemin


def point_deja_pris(point: str, devices: list["Device"], fstab: list[LigneFstab]) -> str:
    """Motif si un autre volume occupe ou revendique déjà ce point, sinon ""."""
    for d in devices:
        if d.mountpoint == point:
            return f"{point} est déjà le point de montage de {d.path}."
    for ligne in fstab:
        if ligne.point == point:
            return (f"{point} est déjà déclaré au démarrage (ligne {ligne.index + 1} "
                    "de /etc/fstab).")
    return ""


# ============================================================================
#                      TRANSFORMATIONS DE /etc/fstab
# ============================================================================
SIGNATURE = "Gestionnaire Serveur"


def options_montage(tran: str = "", fstype: str = "") -> str:
    """Options d'une ligne écrite par l'appli (voir `explication_ligne`)."""
    options = ["defaults", "nofail"]
    if (tran or "").lower() == "iscsi":
        options.append("_netdev")
    return ",".join(options)


def ligne_fstab(uuid: str, point: str, fstype: str, options: str) -> str:
    # fsck après le disque système (2) ; « / » seul prend 1. Pas de dump (0).
    return f"UUID={uuid}  {point}  {fstype}  {options}  0  2"


def explication_ligne(uuid: str, point: str, fstype: str, options: str) -> str:
    """Anatomie de la ligne, champ par champ — montrée avant d'écrire."""
    lignes = [
        ligne_fstab(uuid, point, fstype, options),
        "",
        f"• UUID={uuid} — l'identifiant écrit DANS le système de fichiers. Il ne "
        "change jamais, contrairement à /dev/sdX qui dépend de l'ordre de "
        "détection au démarrage.",
        f"• {point} — le dossier où le disque apparaîtra.",
        f"• {fstype} — le système de fichiers.",
        "• defaults — les réglages habituels (lecture/écriture…).",
        "• nofail — si le disque manque, le démarrage continue sans lui au lieu "
        "de s'arrêter en mode de secours (sans SSH).",
    ]
    if "_netdev" in options.split(","):
        lignes.append(
            "• _netdev — disque réseau (iSCSI) : attendre que le réseau soit prêt "
            "avant de le chercher."
        )
    lignes.append("• 0 2 — pas de sauvegarde « dump » ; vérification (fsck) après "
                  "le disque système.")
    return "\n".join(lignes)


def _avec_saut_final(texte: str) -> str:
    texte = texte or ""
    return texte if not texte or texte.endswith("\n") else texte + "\n"


def ajouter_ligne(
    texte: str, uuid: str, point: str, fstype: str, options: str, date: str,
    libelle: str = "Disque de données",
) -> str:
    """Ajoute la ligne (et son commentaire) en fin de fichier.

    Refuse si une ligne ACTIVE vise déjà ce UUID ou ce point de montage : deux
    lignes pour un même disque, c'est deux montages concurrents au démarrage.
    """
    if not uuid:
        raise ErreurMontage("Ce volume n'a pas d'UUID : impossible de le désigner de façon stable.")
    for ligne in parse_fstab(texte):
        source = ligne.source.replace('"', "").lower()
        if source == f"uuid={uuid}".lower() or source == f"/dev/disk/by-uuid/{uuid}".lower():
            raise ErreurMontage(
                f"Ce disque est déjà déclaré (ligne {ligne.index + 1} de /etc/fstab)."
            )
        if ligne.point == point:
            raise ErreurMontage(
                f"{point} est déjà déclaré (ligne {ligne.index + 1} de /etc/fstab)."
            )
    ajout = (
        f"# {libelle} — ajouté par {SIGNATURE} le {date}\n"
        f"{ligne_fstab(uuid, point, fstype, options)}\n"
    )
    base = _avec_saut_final(texte)
    return base + ("\n" if base and not base.endswith("\n\n") else "") + ajout


def _verifier_ligne(texte: str, ligne: LigneFstab) -> list[str]:
    lignes = (texte or "").splitlines()
    if ligne.index >= len(lignes) or lignes[ligne.index] != ligne.brute:
        raise ErreurMontage(
            "/etc/fstab a changé depuis la lecture : rafraîchissez puis recommencez."
        )
    return lignes


def corriger_ligne(
    texte: str, ligne: LigneFstab, uuid: str, date: str, tran: str = "",
) -> str:
    """Remplace `/dev/sdX` par `UUID=…` et ajoute `nofail` (et `_netdev` en
    iSCSI) DANS la ligne existante, sans toucher à ses autres options.

    L'ancienne ligne est conservée juste au-dessus, commentée : le retour en
    arrière est visible, et il apprend quelque chose.
    """
    lignes = _verifier_ligne(texte, ligne)
    morceaux = re.split(r"(\s+)", ligne.brute)
    # re.split garde les séparateurs : champs aux indices pairs, un éventuel
    # blanc de tête donne un premier champ vide.
    decalage = 0 if morceaux[0] else 2
    idx_source = decalage
    idx_options = decalage + 6
    if designation_fragile(ligne.source):
        if not uuid:
            raise ErreurMontage("Ce volume n'a pas d'UUID : impossible de le désigner de façon stable.")
        morceaux[idx_source] = f"UUID={uuid}"
    options = list(ligne.options)
    if "nofail" not in options:
        options.append("nofail")
    if (tran or "").lower() == "iscsi" and "_netdev" not in options:
        options.append("_netdev")
    nouvelles_options = ",".join(options)
    if idx_options < len(morceaux):
        morceaux[idx_options] = nouvelles_options
    else:
        # Ligne à trois champs (options absentes) : on complète.
        while len(morceaux) < idx_options:
            morceaux.append("  " if len(morceaux) % 2 else "auto")
        morceaux.append(nouvelles_options)
    nouvelle = "".join(morceaux)
    if nouvelle == ligne.brute:
        raise ErreurMontage("Cette ligne n'a rien à corriger.")
    lignes[ligne.index:ligne.index + 1] = [
        f"# Corrigé par {SIGNATURE} le {date} — avant : {ligne.brute.strip()}",
        nouvelle,
    ]
    return _avec_saut_final("\n".join(lignes))


def desactiver_ligne(texte: str, ligne: LigneFstab, date: str) -> str:
    """Commente la ligne, sans jamais la supprimer : on la réactive en retirant
    le « # » de tête."""
    lignes = _verifier_ligne(texte, ligne)
    lignes[ligne.index] = f"# [désactivé le {date} par {SIGNATURE}] {ligne.brute}"
    return _avec_saut_final("\n".join(lignes))


# ============================================================================
#                          DISQUE VIERGE → ext4
# ============================================================================
_ETIQUETTE_RE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")
ETIQUETTE_PAR_DEFAUT = "donnees"
CODE_REFUS_VIERGE = 21


def valider_etiquette(etiquette: str) -> str:
    etiquette = (etiquette or "").strip()
    if not _ETIQUETTE_RE.match(etiquette):
        raise ErreurMontage(
            "Étiquette : 1 à 16 caractères, lettres, chiffres, « _ » ou « - »."
        )
    return etiquette


def garde_disque_vierge(
    devices: list["Device"], extras: dict, nom: str,
    disque_systeme: str | None, sauvegarde: set[str],
) -> str | None:
    """Motif de refus du formatage, ou None si le disque est bien vierge."""
    from modules.disque import is_disk_mounted

    disque = next((d for d in devices if d.name == nom), None)
    if disque is None or disque.dtype != "disk":
        return "Sélection invalide : ce n'est pas un disque."
    if disque_systeme and nom == disque_systeme:
        return "Refus : c'est le disque système (celui qui porte « / »)."
    if nom in sauvegarde:
        return "Refus : c'est le disque de sauvegarde (géré par la page Sauvegardes)."
    if is_disk_mounted(devices, nom):
        return "Refus : ce disque est monté."
    if not est_vierge(devices, extras, nom):
        return ("Refus : ce disque n'est pas vierge (partitions, table de partitions "
                "ou système de fichiers). L'appli ne formate qu'un disque neuf.")
    return None


def build_mkfs_vierge_cmd(chemin_disque: str, etiquette: str) -> str:
    """Formate en ext4 un disque ENTIER, après avoir revérifié sur le serveur,
    au moment même, qu'il est vierge.

    `blkid -p` sonde le disque lui-même (pas le cache) : code 2 = rien trouvé.
    Tout autre code — signature trouvée, erreur, ambiguïté — est un refus.
    Jamais `-F` : si mkfs hésite, c'est qu'il y a quelque chose.
    """
    etiquette = valider_etiquette(etiquette)
    q = shlex.quote(chemin_disque)
    refus = CODE_REFUS_VIERGE
    script = (
        f"D={q}\n"
        f"[ -b \"$D\" ] || {{ echo \"$D n'est pas un disque.\" >&2; exit {refus}; }}\n"
        "if [ \"$(lsblk -nro NAME \"$D\" | wc -l)\" -ne 1 ]; then\n"
        f"  echo 'Refus : ce disque porte des partitions.' >&2; exit {refus}\n"
        "fi\n"
        "if findmnt -rn -S \"$D\" >/dev/null 2>&1; then\n"
        f"  echo 'Refus : ce disque est monté.' >&2; exit {refus}\n"
        "fi\n"
        "blkid -p \"$D\" >/dev/null 2>&1; R=$?\n"
        "if [ \"$R\" -ne 2 ]; then\n"
        "  echo 'Refus : ce disque porte déjà une signature (système de fichiers, "
        f"table de partitions…). Il n'est pas vierge.' >&2; exit {refus}\n"
        "fi\n"
        f"mkfs.ext4 -q -L {shlex.quote(etiquette)} \"$D\""
    )
    return f"sudo sh -c {shlex.quote(script)}"


# ============================================================================
#        FORMATER UN DISQUE (vierge ou non, en clair ou chiffré) — 26/11/2026
# ============================================================================
# Décision de Yannis (26/11/2026) : l'onglet Disques formate aussi un disque qui
# n'est PAS vierge, avec un simple avertissement — renforcé (saisie du nom)
# seulement pour le disque attendu comme disque de sauvegarde. Restent refusés,
# par la garde ci-dessous ET par la garde rejouée sur le serveur : le disque
# système, un disque monté ou dont un volume chiffré est ouvert, et un disque
# encore déclaré au démarrage (fstab / crypttab) — sans ce dernier refus, la
# ligne survivrait au formatage et viserait un UUID disparu.
CODE_REFUS_FORMATAGE = 22


def garde_formatage(
    devices: list["Device"], extras: dict, nom: str, disque_systeme: str | None,
    fstab: list[LigneFstab], crypttab: list | None,
) -> str | None:
    """Motif de refus du formatage, ou None si le disque peut être effacé."""
    from modules.disque import descendants, is_disk_encrypted, is_disk_mounted

    disque = next((d for d in devices if d.name == nom), None)
    if disque is None or disque.dtype != "disk":
        return "Sélection invalide : ce n'est pas un disque."
    if disque_systeme and nom == disque_systeme:
        return "Refus : c'est le disque système (celui qui porte « / »)."
    if is_disk_mounted(devices, nom):
        return "Refus : ce disque (ou une de ses partitions) est monté. Démontez-le d'abord."
    if any(d.dtype == "crypt" for d in descendants(devices, nom)):
        return "Refus : son volume chiffré est ouvert. Verrouillez-le d'abord."
    # LVM, RAID, multipath… actifs (relecture du 26/11/2026) : le disque porte
    # un ensemble qui le dépasse ; l'effacer casserait le groupe entier. Un
    # ancien membre INACTIF (aucun enfant visible) reste formatable, avec
    # l'avertissement habituel (son type apparaît dans « ce qui sera perdu »).
    autres = sorted({d.dtype for d in descendants(devices, nom)
                     if d.dtype not in _TYPES_FORMATABLES})
    if autres:
        return (
            f"Refus : ce disque sert à un ensemble actif ({', '.join(autres)} : LVM, "
            "RAID…). L'appli ne défait pas ces ensembles ; arrêtez-le d'abord."
        )
    # Relecture bêta du 21/12/2026 : /etc/crypttab illisible (droits 600…) ne
    # doit pas valoir « vide ». Un disque chiffré peut y être déclaré : sa ligne
    # survivrait au formatage et bloquerait le démarrage suivant.
    if crypttab is None and is_disk_encrypted(devices, nom):
        return (
            "Refus : /etc/crypttab n'a pas pu être lu, impossible de vérifier que ce "
            "disque chiffré n'y est pas déclaré. Relisez les disques."
        )
    volumes = [disque] + list(descendants(devices, nom))
    for ligne in fstab or []:
        for volume in volumes:
            label = (extras.get(volume.name) or {}).get("label", "")
            if volume.fstype and correspond(ligne, volume, label):
                return (
                    f"Refus : ce disque est encore déclaré au démarrage (ligne "
                    f"{ligne.index + 1} de /etc/fstab, {ligne.point}). Retirez-le "
                    "d'abord du démarrage, sinon la ligne viserait un disque disparu."
                )
    for ligne in crypttab or []:
        if crypttab_vise(ligne, devices, extras, nom):
            return (
                f"Refus : ce disque est déclaré dans /etc/crypttab (ligne "
                f"{ligne.index + 1}). Retirez d'abord cette ligne."
            )
    return None


# Types `lsblk` qu'un formatage peut effacer sans casser autre chose (« crypt »
# a son propre refus, plus parlant, juste au-dessus).
_TYPES_FORMATABLES = {"disk", "part", "crypt"}


def crypttab_vise(ligne, devices: list["Device"], extras: dict, nom: str) -> bool:
    """Cette ligne de /etc/crypttab désigne-t-elle le LUKS porté par ce disque ?

    Toutes les écritures admises par crypttab (relecture du 26/11/2026) :
    `UUID=…`, `/dev/disk/by-uuid/…`, `LABEL=…`, `/dev/disk/by-label/…`, et le
    chemin du disque ou de la partition (`/dev/sdX`, `/dev/sdX1`).
    """
    from modules.disque import descendants, luks_source

    source = (ligne.source or "").replace('"', "").strip()
    bas = source.lower()
    luks = luks_source(devices, nom)
    uuid = _uuid_norme(luks.uuid) if luks is not None else ""
    label = (extras.get(luks.name) or {}).get("label", "") if luks is not None else ""
    if uuid and bas in (f"uuid={uuid}", f"/dev/disk/by-uuid/{uuid}"):
        return True
    if label and source in (f"LABEL={label}", f"/dev/disk/by-label/{label}"):
        return True
    disque = next((d for d in devices if d.name == nom), None)
    chemins = {d.path for d in [disque, *descendants(devices, nom)] if d is not None}
    return source in chemins


def lignes_peut_etre_du_disque(
    devices: list["Device"], extras: dict, nom: str, fstab: list[LigneFstab],
) -> list[LigneFstab]:
    """Lignes de fstab qui POURRAIENT viser l'intérieur de ce disque verrouillé.

    Un disque chiffré et fermé ne laisse pas voir son système de fichiers :
    une ligne `UUID=…` qui le vise ne correspond à rien de visible, comme celle
    d'un disque débranché. On ne peut donc pas trancher : ces lignes
    « orphelines » sont montrées dans l'avertissement, et le formatage demande
    alors la saisie du nom (relecture du 26/11/2026). Vide si le disque n'est
    pas chiffré ou s'il est ouvert (la garde voit alors tout).
    """
    from modules.disque import descendants, is_disk_encrypted

    if not is_disk_encrypted(devices, nom):
        return []
    if any(d.dtype == "crypt" for d in descendants(devices, nom)):
        return []
    return lignes_orphelines(fstab or [], devices, extras)


def resume_contenu(devices: list["Device"], extras: dict, nom: str) -> list[str]:
    """Ce que le formatage va effacer, en phrases courtes (pour l'avertissement)."""
    from modules.disque import descendants

    disque = next((d for d in devices if d.name == nom), None)
    if disque is None:
        return []
    lignes = []
    pttype = (extras.get(nom) or {}).get("pttype", "")
    if pttype:
        lignes.append(f"table de partitions {pttype.upper()}")
    for volume in [disque] + list(descendants(devices, nom)):
        if not volume.fstype:
            continue
        label = (extras.get(volume.name) or {}).get("label", "")
        morceau = f"{volume.path} : {volume.fstype}"
        if label:
            morceau += f", étiquette « {label} »"
        lignes.append(morceau)
    if not lignes:
        lignes.append("rien de reconnu (disque vierge)")
    return lignes


def mapper_donnees(etiquette: str, reserve: str = "", pris=()) -> str:
    """Nom du volume ouvert d'un disque de données chiffré (/dev/mapper/…).

    Tiré de l'étiquette (validée : lettres, chiffres, « _ », « - »), préfixé
    pour ne jamais prendre le nom du disque de sauvegarde (`reserve`), et
    suffixé (-2, -3…) pour ne prendre aucun nom déjà ouvert (`pris`) : deux
    disques à l'étiquette par défaut « donnees » donnaient sinon le même nom,
    et l'ouverture échouait juste APRÈS l'effacement (relecture du 26/11/2026).
    """
    base = f"donnees-{valider_etiquette(etiquette)}"
    occupes = {str(p) for p in (pris or ())} | ({reserve} if reserve else set())
    nom, rang = base, 2
    while nom in occupes:
        nom, rang = f"{base}-{rang}", rang + 1
    return nom


def mappers_ouverts(devices: list["Device"]) -> set[str]:
    """Noms des volumes chiffrés ouverts (`/dev/mapper/<nom>`), tous disques."""
    return {d.name for d in devices if d.dtype == "crypt"}


def uuids_du_disque(devices: list["Device"], nom: str) -> list[str]:
    """UUID visibles sur ce disque (lui-même et ce qu'il porte), triés : une
    empreinte du contenu vu au scan, rejouée par la garde serveur."""
    from modules.disque import descendants

    disque = [d for d in devices if d.name == nom]
    return sorted({(d.uuid or "").strip().lower()
                   for d in disque + list(descendants(devices, nom)) if (d.uuid or "").strip()})


def _script_garde_identite(taille: int, serie: str, refus: int,
                           uuids: Iterable[str] | None = None) -> str:
    """Garde serveur : c'est bien le disque affiché, et rien n'y est ouvert.

    La liste affichée vient d'un scan qui peut dater (un disque USB remplacé
    prend souvent le même /dev/sdX) : même taille à l'octet près, même numéro
    de série quand il y en a un, rien de monté, aucun volume chiffré ouvert.
    `uuids` (relecture bêta du 21/12/2026) : les UUID vus au scan sur ce disque
    (`uuids_du_disque`). Sans numéro de série (VM, cloud, boîtiers USB), la
    taille seule ne distingue pas deux disques de même capacité : les UUID de
    leurs contenus, si.
    """
    morceaux = [
        "[ -b \"$D\" ] || { echo \"$D n'est pas un disque.\" >&2; exit %d; }" % refus,
        "T=$(lsblk -dnbo SIZE \"$D\" | tr -d ' ')",
        f"[ \"$T\" = {shlex.quote(str(int(taille)))} ] || {{ echo 'Refus : ce "
        f"n’est plus le disque affiché (taille différente). Relisez les disques.' >&2; "
        f"exit {refus}; }}",
    ]
    serie = (serie or "").replace(" ", "")
    if serie:
        morceaux.append(
            f"S=$(lsblk -dno SERIAL \"$D\" | tr -d ' '); [ \"$S\" = {shlex.quote(serie)} ] "
            f"|| {{ echo 'Refus : ce n’est plus le disque affiché (numéro de série "
            f"différent). Relisez les disques.' >&2; exit {refus}; }}"
        )
    if uuids is not None:
        attendu = " ".join(sorted({str(u).strip().lower() for u in uuids if str(u).strip()}))
        if not re.fullmatch(r"[0-9a-z -]*", attendu):
            raise ErreurMontage("Identifiant de disque inattendu : relisez les disques.")
        morceaux.append(
            "U=$(lsblk -nro UUID \"$D\" | grep . | tr 'A-Z' 'a-z' | LC_ALL=C sort -u "
            "| tr '\\n' ' ' | sed 's/ $//'); "
            f"[ \"$U\" = {shlex.quote(attendu)} ] || {{ echo 'Refus : le contenu du "
            "disque a changé depuis la lecture (ce n’est peut-être plus le même "
            f"disque). Relisez les disques.' >&2; exit {refus}; }}"
        )
    morceaux += [
        "if lsblk -nro MOUNTPOINT \"$D\" | grep -q .; then echo 'Refus : ce disque "
        f"(ou une de ses partitions) est monté.' >&2; exit {refus}; fi",
        "if lsblk -nro TYPE \"$D\" | grep -qx crypt; then echo 'Refus : son volume "
        f"chiffré est ouvert.' >&2; exit {refus}; fi",
        # LVM, RAID… actifs : tout type autre que disque / partition.
        "if lsblk -nro TYPE \"$D\" | grep -qvxE 'disk|part'; then echo 'Refus : ce "
        f"disque sert à un ensemble actif (LVM, RAID…).' >&2; exit {refus}; fi",
    ]
    return "\n".join(morceaux)


def build_verifier_effacement_cmd(chemin_disque: str, taille: int, serie: str,
                                  uuids: Iterable[str] | None = None) -> str:
    """La garde de `build_formater_cmd` seule, sans rien effacer : à jouer avant
    de démonter l'ancien disque. L'effacement la rejoue de toute façon."""
    script = (f"D={shlex.quote(chemin_disque)}\n"
              f"{_script_garde_identite(taille, serie, CODE_REFUS_FORMATAGE, uuids)}")
    return f"sudo sh -c {shlex.quote(script)}"


def build_formater_cmd(chemin_disque: str, taille: int, serie: str,
                       etiquette: str, chiffre: bool, mapper: str = "",
                       uuids: Iterable[str] | None = None) -> str:
    """Efface puis formate un disque ENTIER (sans table de partitions).

    Garde rejouée sur le serveur dans la même commande (voir
    `_script_garde_identite`), puis `wipefs -a` sur chaque partition et sur le
    disque : il efface les signatures (systèmes de fichiers, table GPT et sa
    copie de secours en fin de disque) que `mkfs` laisserait et qui rendraient
    le disque ambigu. Jamais `mkfs -F`, jamais `dd`.

    En clair : `mkfs.ext4` sur le disque. Chiffré : `cryptsetup luksFormat`
    (LUKS2, étiquette lisible dans lsblk), passphrase lue sur l'entrée standard
    (`--key-file=-`), jamais en argument ; le formatage ext4 se fait ensuite sur
    le volume ouvert (`build_mkfs_volume_cmd`). `mapper` : nom sous lequel il
    sera ouvert ; la garde vérifie qu'il est libre AVANT d'effacer — sinon
    l'ouverture échouerait sur un disque déjà effacé.
    """
    etiquette = valider_etiquette(etiquette)
    q = shlex.quote(chemin_disque)
    refus = CODE_REFUS_FORMATAGE
    garde_mapper = ""
    if chiffre and mapper:
        if not _MAPPER_RE.match(mapper):
            raise ErreurMontage(f"Nom de volume chiffré invalide : « {mapper} ».")
        garde_mapper = (
            f"\n[ ! -e {shlex.quote('/dev/mapper/' + mapper)} ] || {{ echo 'Refus : "
            f"le nom de volume {mapper} est déjà pris. Relisez les disques.' >&2; "
            f"exit {refus}; }}"
        )
    effacer = (
        "for P in $(lsblk -nrpo NAME \"$D\" | tail -n +2); do wipefs -a \"$P\" "
        ">/dev/null || exit 1; done\n"
        "wipefs -a \"$D\" >/dev/null || exit 1"
    )
    if chiffre:
        fin = (f"cryptsetup luksFormat -q --type luks2 --label {shlex.quote(etiquette)} "
               "--key-file=- \"$D\"")
    else:
        fin = f"mkfs.ext4 -q -L {shlex.quote(etiquette)} \"$D\""
    script = (f"D={q}\n{_script_garde_identite(taille, serie, refus, uuids)}{garde_mapper}\n"
              f"{effacer}\n{fin}")
    return f"sudo sh -c {shlex.quote(script)}"


def build_ouvrir_chiffre_cmd(chemin_luks: str, mapper: str) -> str:
    """Déverrouille un disque de données chiffré ; passphrase sur stdin."""
    if not _MAPPER_RE.match(mapper or ""):
        raise ErreurMontage(f"Nom de volume chiffré invalide : « {mapper} ».")
    return (f"sudo cryptsetup luksOpen --key-file=- "
            f"{shlex.quote(chemin_luks)} {shlex.quote(mapper)}")


def build_fermer_chiffre_cmd(mapper: str) -> str:
    """Reverrouille un volume chiffré NON monté (refusé sinon par cryptsetup)."""
    if not _MAPPER_RE.match(mapper or ""):
        raise ErreurMontage(f"Nom de volume chiffré invalide : « {mapper} ».")
    return f"sudo cryptsetup luksClose {shlex.quote(mapper)}"


def build_mkfs_volume_cmd(mapper: str, etiquette: str) -> str:
    """ext4 sur le volume chiffré tout juste ouvert (jamais `-F`)."""
    etiquette = valider_etiquette(etiquette)
    if not _MAPPER_RE.match(mapper or ""):
        raise ErreurMontage(f"Nom de volume chiffré invalide : « {mapper} ».")
    return f"sudo mkfs.ext4 -q -L {shlex.quote(etiquette)} {shlex.quote('/dev/mapper/' + mapper)}"


# ============================================================================
#                     COMMANDES DE MONTAGE / PRISE EN COMPTE
# ============================================================================
def build_mkdir_point_cmd(point: str) -> str:
    return f"sudo mkdir -p {shlex.quote(point)}"


def build_point_libre_cmd(point: str) -> str:
    """Refuse un point déjà monté, ou un dossier NON VIDE : monter par-dessus
    en cacherait le contenu sans rien dire (vécu le 06/09/2026, brique 74)."""
    q = shlex.quote(point)
    script = (
        f"if mountpoint -q {q}; then echo 'Ce dossier est déjà un point de "
        "montage.' >&2; exit 1; fi; "
        f"if [ -n \"$(find {q} -mindepth 1 -maxdepth 1 2>/dev/null | head -n 1)\" ]; "
        f"then echo 'Le dossier {point} n’est pas vide : monter par-dessus en "
        "cacherait le contenu.' >&2; exit 1; fi"
    )
    return f"sh -c {shlex.quote(script)}"


def build_mount_volume_cmd(source: str, point: str) -> str:
    return f"sudo mount {shlex.quote(source)} {shlex.quote(point)}"


def build_mount_fstab_cmd(point: str) -> str:
    """Monte ce que fstab déclare pour ce point : c'est LA LIGNE qui est testée."""
    return f"sudo mount {shlex.quote(point)}"


def build_remonter_par_fstab_cmd(point: str) -> str:
    """Démonte puis remonte par fstab : la preuve que la ligne fonctionne."""
    q = shlex.quote(point)
    return f"sudo sh -c {shlex.quote(f'umount {q} && mount {q}')}"


def build_mount_fake_cmd() -> str:
    """Relit tout fstab sans rien monter (`-f`) : preuve partielle, quand le
    disque est utilisé et qu'on ne peut pas le démonter pour tester."""
    return "sudo mount -fav"


def build_daemon_reload_cmd() -> str:
    """systemd garde une copie de fstab : sans ce rechargement, il continue
    d'obéir à l'ancienne version (et le signale à chaque `mount`)."""
    return "sudo systemctl daemon-reload"


def build_chown_point_cmd(point: str, utilisateur: str) -> str:
    """Seulement après un formatage PAR L'APPLI : `mkfs` laisse la racine à
    root. Jamais sur un disque existant, dont les droits ont une histoire."""
    return f"sudo chown {shlex.quote(utilisateur)} {shlex.quote(point)}"


def build_umount_cmd(source: str, point: str) -> str:
    from modules.disque import build_safe_umount_cmd

    return build_safe_umount_cmd(source, point)


# ============================================================================
#            DISQUE DE SAUVEGARDE : EN CLAIR OU CHIFFRÉ, ET AU DÉMARRAGE
# ============================================================================
# Révision du 27/09/2026 (briques 10/44/45, avec Yannis). La règle :
#   * système CHIFFRÉ → disque de sauvegarde chiffré, ouvert TOUT SEUL après le
#     déverrouillage du système par un fichier-clé rangé SUR le système chiffré
#     (une seule passphrase à taper : celle de dropbear ou du clavier) ; la
#     passphrase d'origine reste sur le disque, en secours ;
#   * système EN CLAIR → disque interne/cloud en clair (un chiffrement qui ne
#     peut pas s'ouvrir seul arrête les sauvegardes à chaque redémarrage, et une
#     clé posée sur un système en clair serait une façade) ; un disque USB qu'on
#     emporte reste chiffré, à rouvrir à la main après un redémarrage.
DOSSIER_CLES = "/etc/cryptsetup-keys.d"
FSTAB = "/etc/fstab"
CRYPTTAB = "/etc/crypttab"
_MAPPER_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def recommander_chiffrement(racine_chiffree: bool | None, externe: bool) -> tuple[bool, str]:
    """(chiffrer ?, pourquoi) pour un disque de sauvegarde neuf."""
    if racine_chiffree is None:
        return True, (
            "Impossible de savoir si le système du serveur est chiffré : chiffrer "
            "reste le choix prudent."
        )
    if racine_chiffree:
        return True, (
            "Le système du serveur est chiffré : le disque de sauvegarde le sera "
            "aussi, et pourra s'ouvrir tout seul après le déverrouillage du système "
            "— une seule passphrase à taper au démarrage."
        )
    if externe:
        return True, (
            "Disque amovible : c'est lui qui peut se perdre ou se faire voler, le "
            "chiffrement le protège. Contrepartie : le système n'étant pas chiffré, "
            "il faudra le déverrouiller depuis l'appli après chaque redémarrage."
        )
    return False, (
        "Le système du serveur n'est pas chiffré : un disque de sauvegarde chiffré "
        "ne pourrait pas s'ouvrir seul, et les sauvegardes s'arrêteraient à chaque "
        "redémarrage. Sur un volume cloud, le fournisseur chiffre déjà le stockage."
    )


@dataclass(frozen=True)
class NomsRepris:
    """Noms sous lesquels le disque de sauvegarde est DÉJÀ en service sur le
    serveur, quand ils diffèrent de ceux que l'appli a retenus (12/12/2026)."""

    mapper: str   # nom du volume chiffré ouvert ("" : même nom, ou disque en clair)
    point: str    # point de montage actuel ("" : même point, ou pas monté)
    motif: str    # refus motivé ("" : les noms peuvent être repris tels quels)


def noms_a_reprendre(config, devices: list["Device"], nom_disque: str,
                     reserves: Iterable[str] = (), disque_systeme: str | None = None,
                     points_donnees: Iterable[str] = ()) -> NomsRepris | None:
    """Le disque `nom_disque` est-il déjà ouvert ou monté sous d'AUTRES noms ?

    Choix de Yannis (12/12/2026) : quand le serveur a déjà ses propres noms
    (crypttab écrit à la main, `luks-<uuid>` ouvert par systemd, point de
    montage /mnt/backup…), l'appli les REPREND au lieu d'imposer
    « sauvegardes » / /mnt/sauvegardes : sinon `luksOpen` échoue (« déjà
    utilisé ») ou le disque passe pour absent. Lecture seule : rien n'est
    changé sur le serveur.

    None : rien à reprendre (disque fermé / non monté, ou mêmes noms, ou
    plusieurs volumes montés : impossible de savoir lequel est le bon), ou
    disque de DONNÉES connu de l'appli (relecture du 12/12/2026) : chiffré par
    l'onglet Disques, ou monté sur un point que /etc/fstab déclare « Disque de
    données » (`points_donnees`, voir `points_donnees_declares`). Sinon une
    réponse « Oui » enverrait les sauvegardes sur un disque de données.

    `disque_systeme` : les points de montage des AUTRES disques (hors disque
    système) sont aussi réservés — un point repris ne doit ni les recouvrir
    ni s'y loger.
    """
    from modules.disque import descendants, disk_mounted_sources, is_disk_encrypted

    if est_donnees_chiffre(config, devices, nom_disque):
        return None
    noms = noms_disque_sauvegarde(config)
    mapper = ""
    if is_disk_encrypted(devices, nom_disque):
        ouvert = volume_chiffre_ouvert(devices, nom_disque)
        if ouvert is None:
            return None
        if ouvert.name != noms.mapper:
            mapper = ouvert.name
        monte = (ouvert.mountpoint or "").strip()
    else:
        montes = disk_mounted_sources(devices, nom_disque)
        if len(montes) != 1:
            return None
        monte = (montes[0].mountpoint or "").strip()
    point = ""
    if monte and posixpath.normpath(monte) != noms.point:
        point = posixpath.normpath(monte)
    if not mapper and not point:
        return None
    if monte and posixpath.normpath(monte) in {
            posixpath.normpath(p) for p in points_donnees if p}:
        return None
    # Points des autres disques (données, transport…) : réservés eux aussi.
    reserves = list(reserves)
    for d in devices:
        if d.dtype != "disk" or d.name in (nom_disque, disque_systeme):
            continue
        for v in [d, *descendants(devices, d.name)]:
            mp = (v.mountpoint or "").strip()
            if mp.startswith(("/mnt/", "/srv/")):
                reserves.append(mp)
    motif = ""
    if mapper and not _MAPPER_RE.match(mapper):
        motif = (f"Ce disque est ouvert sous le nom « {mapper} », que l'application "
                 "ne sait pas manipuler sans risque. Refermez-le, puis montez-le "
                 "depuis cette page.")
    elif point:
        try:
            valider_point_montage(point, reserves)
        except ErreurMontage as exc:
            motif = (f"Ce disque est déjà monté sur {point}, qui ne peut pas servir "
                     f"de destination : {exc} Démontez-le, puis montez-le depuis "
                     "cette page.")
    return NomsRepris(mapper, point, motif)


def points_donnees_declares(texte_fstab: str) -> set[str]:
    """Points de montage que l'appli a déclarés comme « Disque de données »
    dans /etc/fstab (commentaire posé par `ajouter_ligne` juste au-dessus de
    la ligne). Sert à ne pas proposer un disque de données comme destination
    des sauvegardes (relecture du 12/12/2026)."""
    points: set[str] = set()
    precedente = ""
    for brute in (texte_fstab or "").splitlines():
        ligne = brute.strip()
        if ligne and not ligne.startswith("#") and precedente.startswith(
                "# Disque de données — ajouté par"):
            champs = ligne.split()
            if len(champs) >= 2:
                points.add(posixpath.normpath(_decoder_fstab(champs[1])))
        if ligne:
            precedente = ligne
    return points


def source_stable(source: str, devices: list["Device"], point: str) -> str:
    """`/dev/disk/by-uuid/<uuid>` pour une source retenue sous un nom noyau
    (`/dev/sdX…`, qui peut changer au redémarrage), si ce périphérique est
    monté au point de la destination et a un UUID ; sinon `source` telle
    quelle (relecture bêta du 21/12/2026)."""
    if not designation_fragile(source or "") or not point:
        return source
    for d in devices:
        if d.path == source and d.uuid and d.mountpoint == point:
            return f"/dev/disk/by-uuid/{d.uuid}"
    return source


def disque_sauvegarde_configure(config, devices: list["Device"]) -> str | None:
    """LE disque configuré comme destination (pas « tout disque chiffré »)."""
    from modules.disque import disk_of

    uuid_luks = str(_cfg(config, "crypt_luks_uuid"))
    source = str(_cfg(config, "backup_target_source"))
    mapper = noms_disque_sauvegarde(config, avec_defauts=False).mapper
    point = noms_disque_sauvegarde(config, avec_defauts=False).point
    for d in devices:
        if uuid_luks and d.uuid == uuid_luks:
            return disk_of(devices, d.name)
    for d in devices:
        if source.startswith("/dev/disk/by-uuid/"):
            if d.uuid and d.uuid == source.rsplit("/", 1)[-1]:
                return disk_of(devices, d.name)
        elif source and not source.startswith("/dev/mapper/") and d.path == source:
            return disk_of(devices, d.name)
    for d in devices:
        if mapper and d.dtype == "crypt" and d.name == mapper:
            return disk_of(devices, d.name)
        if point and d.mountpoint == point:
            return disk_of(devices, d.name)
    return None


def chemin_cle(mapper: str) -> str:
    if not _MAPPER_RE.match(mapper or ""):
        raise ErreurMontage(f"Nom de volume chiffré invalide : « {mapper} ».")
    return f"{DOSSIER_CLES}/{mapper}.key"


@dataclass(frozen=True)
class LigneCrypttab:
    index: int
    nom: str
    source: str
    cle: str
    options: tuple[str, ...]
    brute: str


def parse_crypttab(texte: str) -> list[LigneCrypttab]:
    lignes = []
    for index, brute in enumerate((texte or "").splitlines()):
        propre = brute.strip()
        if not propre or propre.startswith("#"):
            continue
        champs = propre.split()
        if len(champs) < 2:
            continue
        lignes.append(LigneCrypttab(
            index=index, nom=champs[0], source=champs[1],
            cle=champs[2] if len(champs) > 2 else "none",
            options=tuple(o for o in (champs[3] if len(champs) > 3 else "").split(",") if o),
            brute=brute,
        ))
    return lignes


def ligne_crypttab(mapper: str, uuid_luks: str, cle: str) -> str:
    return f"{mapper}  UUID={uuid_luks}  {cle}  luks,nofail"


def explication_crypttab(mapper: str, uuid_luks: str, cle: str) -> str:
    return "\n".join([
        ligne_crypttab(mapper, uuid_luks, cle),
        "",
        f"• {mapper} — le nom du volume ouvert (/dev/mapper/{mapper}).",
        f"• UUID={uuid_luks} — l'identifiant du conteneur chiffré, qui ne change jamais.",
        f"• {cle} — le fichier-clé, rangé sur le système chiffré : il n'est lisible "
        "qu'une fois le système déverrouillé.",
        "• luks — le format du chiffrement.",
        "• nofail — si le disque manque, le démarrage continue sans lui.",
    ])


def ajouter_ligne_crypttab(texte: str, mapper: str, uuid_luks: str, cle: str,
                           date: str) -> str:
    if not uuid_luks:
        raise ErreurMontage("UUID du conteneur chiffré inconnu : relisez les disques.")
    for ligne in parse_crypttab(texte):
        if ligne.nom == mapper:
            raise ErreurMontage(
                f"« {mapper} » est déjà déclaré (ligne {ligne.index + 1} de /etc/crypttab)."
            )
        if ligne.source.replace('"', "").lower() == f"uuid={uuid_luks}".lower():
            raise ErreurMontage(
                f"Ce disque est déjà déclaré (ligne {ligne.index + 1} de /etc/crypttab)."
            )
    ajout = (
        f"# Disque de sauvegarde — ajouté par {SIGNATURE} le {date}\n"
        f"{ligne_crypttab(mapper, uuid_luks, cle)}\n"
    )
    base = _avec_saut_final(texte)
    return base + ("\n" if base and not base.endswith("\n\n") else "") + ajout



# --- réparer une déclaration déjà présente (12/12/2026) ----------------------
# Cas vécu : « « sauvegardes » est déjà déclaré (ligne 4 de /etc/crypttab) » —
# une ligne au nom du volume existait (essai interrompu avant fstab, ligne sans
# fichier-clé, ou ligne d'un ancien disque reformaté/remplacé) et l'appli ne
# proposait aucun moyen d'en sortir. Désormais la ligne est lue : gardée si elle
# est déjà juste, sinon commentée (jamais supprimée) et remplacée ; refus
# seulement si elle désigne un AUTRE disque encore branché.
def _norme_source(source: str) -> str:
    """Désignation comparable : guillemets ôtés, préfixes UUID/LABEL en
    minuscules, UUID en minuscules (lsblk et blkid n'écrivent pas pareil)."""
    source = (source or "").replace('"', "").strip()
    bas = source.lower()
    if bas.startswith("uuid="):
        return "uuid=" + bas[5:]
    if bas.startswith("/dev/disk/by-uuid/"):
        return "uuid=" + bas.rsplit("/", 1)[-1]
    if bas.startswith("label="):
        return "label=" + source[6:]
    if bas.startswith("/dev/disk/by-label/"):
        return "label=" + source.rsplit("/", 1)[-1]
    return source


def _source_inverifiable(source_normee: str) -> bool:
    """Désignation que l'appli ne peut pas rapprocher d'un disque visible :
    étiquette, PARTUUID, PARTLABEL, /dev/disk/by-id|by-path|by-partuuid…
    (lsblk tel qu'il est lu ne donne que l'UUID et le chemin /dev/sdX).
    Relecture du 12/12/2026 : on ne peut pas dire qu'un tel disque est absent,
    donc sa ligne n'est jamais commentée d'office."""
    bas = (source_normee or "").lower()
    return (bas.startswith(("label=", "partuuid=", "partlabel="))
            or (bas.startswith("/dev/disk/by-") and not bas.startswith("/dev/disk/by-uuid/")))


def designations_presentes(devices: list["Device"]) -> set[str]:
    """Toutes les désignations (normées) des périphériques visibles : sert à
    savoir si une ligne vise un disque encore branché."""
    presentes = set()
    for d in devices:
        if d.uuid:
            presentes.add("uuid=" + d.uuid.lower())
        if d.path:
            presentes.add(d.path)
    return presentes


@dataclass(frozen=True)
class AnalyseDeclaration:
    """Lignes déjà présentes pour un disque, et ce qu'il faut en faire."""
    garder: object | None = None          # ligne déjà correcte, laissée telle quelle
    remplacer: tuple = ()                 # lignes à commenter puis remplacer
    refus: str = ""                       # non vide : on ne touche à rien


def analyser_crypttab_ouverture(
    lignes: list[LigneCrypttab], mapper: str, uuid_luks: str, chemins_luks: Iterable[str],
    cle: str, presentes: set[str],
) -> AnalyseDeclaration:
    """Que faire des lignes de crypttab au nom de `mapper` ou qui visent ce
    conteneur LUKS (`uuid_luks`, ou son chemin `/dev/sdX…`) ?

    • nom, disque, fichier-clé et « nofail » justes → gardée ;
    • elle vise ce disque, mais de travers (nom, clé `none`, sans nofail) → remplacée ;
    • elle porte le nom mais vise un disque absent (ancien disque) → remplacée ;
    • elle porte le nom et vise un AUTRE disque branché, ou une étiquette
      (invérifiable depuis l'appli) → refus.
    """
    cible = {"uuid=" + (uuid_luks or "").lower(), *(c for c in chemins_luks if c)}
    garder, remplacer = None, []
    for ligne in lignes:
        source = _norme_source(ligne.source)
        vise = source in cible
        if not vise and ligne.nom != mapper:
            continue                                   # une autre déclaration
        if not vise:
            if _source_inverifiable(source) or source in presentes:
                return AnalyseDeclaration(refus=(
                    f"« {mapper} » est déjà déclaré pour un autre disque (ligne "
                    f"{ligne.index + 1} de /etc/crypttab : {ligne.source}), qui est "
                    "encore branché ou que l'application ne peut pas identifier. "
                    "Elle n'y touche pas : vérifiez cette ligne, et si ce disque "
                    "n'est plus utilisé, mettez un « # » devant pour la désactiver."
                ))
            remplacer.append(ligne)                    # ancien disque, absent
            continue
        juste = (ligne.nom == mapper and ligne.cle == cle and "nofail" in ligne.options)
        if juste and garder is None:
            garder = ligne
        else:
            remplacer.append(ligne)
    return AnalyseDeclaration(garder, tuple(remplacer))


def _commenter_lignes(texte: str, index: Iterable[int], date: str) -> list[str]:
    """Commente les lignes données (jamais supprimées : retirer le « # » de tête
    les réactive)."""
    lignes = (texte or "").splitlines()
    for i in index:
        lignes[i] = f"# [remplacé le {date} par {SIGNATURE}] {lignes[i]}"
    return lignes


def declarer_ouverture_crypttab(
    texte: str, mapper: str, uuid_luks: str, chemins_luks: Iterable[str], cle: str,
    date: str, presentes: set[str],
) -> str:
    """Comme `ajouter_ligne_crypttab`, mais répare une déclaration existante au
    lieu de la refuser (voir `analyser_crypttab_ouverture`). Rend le texte
    inchangé si la bonne ligne est déjà là."""
    if not uuid_luks:
        raise ErreurMontage("UUID du conteneur chiffré inconnu : relisez les disques.")
    analyse = analyser_crypttab_ouverture(
        parse_crypttab(texte), mapper, uuid_luks, list(chemins_luks), cle, presentes)
    if analyse.refus:
        raise ErreurMontage(analyse.refus)
    if not analyse.remplacer:
        if analyse.garder is not None:
            return texte                               # déjà juste
        return ajouter_ligne_crypttab(texte, mapper, uuid_luks, cle, date)
    lignes = _commenter_lignes(texte, (l.index for l in analyse.remplacer), date)
    base = _avec_saut_final("\n".join(lignes))
    if analyse.garder is not None:
        return base
    ajout = (
        f"# Disque de sauvegarde — ajouté par {SIGNATURE} le {date}\n"
        f"{ligne_crypttab(mapper, uuid_luks, cle)}\n"
    )
    return base + ("\n" if not base.endswith("\n\n") else "") + ajout


def _fstab_vise(ligne: LigneFstab, uuid: str, autres: Iterable[str]) -> bool:
    """Cette ligne de fstab désigne-t-elle ce système de fichiers (par son UUID,
    ou par l'un des chemins donnés, ex. `/dev/mapper/sauvegardes`) ?"""
    source = _norme_source(ligne.source)
    return (bool(uuid) and source == "uuid=" + uuid.lower()) or source in set(autres)


def analyser_fstab_point(
    lignes: list[LigneFstab], uuid: str, point: str, autres: Iterable[str] = (),
) -> AnalyseDeclaration:
    """Lignes de fstab pour ce point de montage ou ce système de fichiers.

    Gardée : celle qui monte CE volume sur CE point avec « nofail ». Toute autre
    (ancien disque sur ce point, ce volume déclaré ailleurs, ligne sans nofail)
    est à remplacer : le volume est monté sur ce point en ce moment, c'est donc
    lui que le démarrage doit y remettre.
    """
    autres = [a for a in autres if a]
    garder, remplacer = None, []
    for ligne in lignes:
        vise = _fstab_vise(ligne, uuid, autres)
        if not vise and ligne.point != point:
            continue
        if vise and ligne.point == point and "nofail" in ligne.options and garder is None:
            garder = ligne
        else:
            remplacer.append(ligne)
    return AnalyseDeclaration(garder, tuple(remplacer))


def declarer_point_fstab(
    texte: str, uuid: str, point: str, fstype: str, options: str, date: str,
    libelle: str = "Disque de données", autres: Iterable[str] = (),
) -> str:
    """Comme `ajouter_ligne`, mais une déclaration déjà présente est gardée si
    elle est juste, sinon commentée et remplacée. Texte inchangé si rien à faire."""
    if not uuid:
        raise ErreurMontage("Ce volume n'a pas d'UUID : impossible de le désigner de façon stable.")
    analyse = analyser_fstab_point(parse_fstab(texte), uuid, point, autres)
    if not analyse.remplacer:
        if analyse.garder is not None:
            return texte
        return ajouter_ligne(texte, uuid, point, fstype, options, date, libelle)
    lignes = _commenter_lignes(texte, (l.index for l in analyse.remplacer), date)
    base = _avec_saut_final("\n".join(lignes))
    if analyse.garder is not None:
        return base
    return ajouter_ligne(base, uuid, point, fstype, options, date, libelle)


def resume_remplacements(fichier: str, analyse: AnalyseDeclaration) -> str:
    """Phrase pour la confirmation : quelles lignes seront commentées."""
    if not analyse.remplacer:
        return ""
    numeros = ", ".join(str(l.index + 1) for l in analyse.remplacer)
    pluriel = "s" if len(analyse.remplacer) > 1 else ""
    return (f"Ligne{pluriel} {numeros} de {fichier} : déjà présente{pluriel} mais "
            "incomplète ou visant un autre disque (ancien disque ?). Elle"
            f"{'s seront commentées' if pluriel else ' sera commentée'} — jamais "
            "supprimée" + pluriel + " — et remplacée" + pluriel + " par la bonne "
            "déclaration.")

# --- état « au démarrage » ---------------------------------------------------
GESTE_RENDRE_AUTOMATIQUE = "rendre_automatique"
GESTE_OUVRIR_AUTO = "ouvrir_automatiquement"
GESTE_CORRIGER_DEMARRAGE = "corriger"
# Même geste qu'« ouvrir automatiquement », sur une déclaration existante.
GESTE_REPARER_OUVERTURE = "reparer_ouverture"
GESTE_AUCUN = "aucun"


@dataclass(frozen=True)
class EtatDemarrage:
    niveau: str            # "ok" | "warning" | "danger" | "info"
    message: str
    geste: str = GESTE_AUCUN
    ligne: LigneFstab | None = None


def etat_demarrage_sauvegarde(
    config, devices: list["Device"], fstab: list[LigneFstab],
    crypttab: list[LigneCrypttab] | None, racine_chiffree: bool | None,
) -> EtatDemarrage | None:
    """Le disque de sauvegarde reviendra-t-il seul après un redémarrage ?

    None si aucune destination externe n'est configurée (rien à dire).
    `crypttab=None` : fichier illisible, état inconnu côté chiffré.
    """
    from modules.disque import is_disk_encrypted, luks_source

    if _cfg(config, "backup_target") != "disque_externe":
        return None
    nom = disque_sauvegarde_configure(config, devices)
    point = noms_disque_sauvegarde(config, avec_defauts=False).point
    if nom is None:
        return EtatDemarrage(
            "danger",
            "Le disque de sauvegarde configuré n'est pas visible sur le serveur "
            "(détaché, débranché ?).",
        )
    ligne_fstab = next((l for l in fstab if l.point == point), None)
    if not is_disk_encrypted(devices, nom):
        if ligne_fstab is None:
            return EtatDemarrage(
                "warning",
                "Ne revient pas seul après un redémarrage : tant qu'il n'est pas "
                "remonté, les sauvegardes échouent.",
                GESTE_RENDRE_AUTOMATIQUE,
            )
        disque = next(d for d in devices if d.name == nom)
        # La ligne d'un ANCIEN disque au même endroit ne ramène pas celui-ci
        # (29/12/2026). Une désignation qu'on ne sait pas résoudre d'ici
        # (LABEL=, chemin stable d'un hébergeur) n'est pas remise en cause.
        monte = next((d for d in devices if point and d.mountpoint == point), None)
        if (monte is not None and monte.uuid
                and re.match(r"UUID=|/dev/disk/by-uuid/", ligne_fstab.source)
                and not _fstab_vise(ligne_fstab, monte.uuid, ())):
            return EtatDemarrage(
                "warning",
                "Ne revient pas seul après un redémarrage : la déclaration en place vise "
                "un autre disque (l'ancien ?).",
                GESTE_RENDRE_AUTOMATIQUE,
            )
        problemes = problemes_ligne(ligne_fstab, disque.tran)
        if problemes:
            return EtatDemarrage("warning", " ".join(problemes),
                                 GESTE_CORRIGER_DEMARRAGE, ligne_fstab)
        return EtatDemarrage("ok", "Remonté automatiquement au démarrage.")

    mapper = noms_disque_sauvegarde(config, avec_defauts=False).mapper
    luks = luks_source(devices, nom)
    uuid_luks = luks.uuid if luks is not None else ""
    cible = {"uuid=" + uuid_luks.lower()} if uuid_luks else set()
    if luks is not None and luks.path:
        cible.add(luks.path)
    # 12/12/2026 : la ligne doit viser CE conteneur LUKS (avant, le nom seul
    # suffisait : une ligne d'un ancien disque passait pour « ok »).
    entree = None
    a_reparer = None
    for l in crypttab or []:
        vise = _norme_source(l.source) in cible
        # « nofail » exigé comme dans `analyser_crypttab_ouverture` (relecture
        # du 12/12/2026) : sans lui, un disque absent bloque le démarrage.
        if (l.nom == mapper and vise and l.cle not in ("none", "-", "")
                and "nofail" in l.options and entree is None):
            entree = l
        elif (l.nom == mapper or vise) and a_reparer is None:
            a_reparer = l
    # La ligne fstab doit monter le volume ouvert (s'il l'est : fermé, son
    # système de fichiers est invisible et on s'en tient à la présence).
    ouvert = next((d for d in devices if d.dtype == "crypt" and d.name == mapper), None)
    fstab_juste = ligne_fstab is not None and ligne_fstab.a_nofail and (
        ouvert is None or not ouvert.uuid
        or _fstab_vise(ligne_fstab, ouvert.uuid, (f"/dev/mapper/{mapper}",))
    )
    if entree is not None and fstab_juste:
        return EtatDemarrage(
            "ok",
            "S'ouvre et se remonte seul après le déverrouillage du système "
            f"(fichier-clé {entree.cle}).",
        )
    if racine_chiffree:
        if entree is not None or a_reparer is not None or ligne_fstab is not None:
            # Une déclaration existe mais ne suffit pas : on le dit, et le même
            # geste la répare (ligne commentée puis remplacée)… sauf si le geste
            # refuserait (ligne d'un autre disque branché ou non identifiable) :
            # alors on n'offre pas de bouton voué à l'échec (relecture 12/12/2026).
            refus = ""
            if crypttab is not None and uuid_luks:
                try:
                    cle = chemin_cle(mapper)
                except ErreurMontage:
                    cle = ""
                refus = analyser_crypttab_ouverture(
                    crypttab, mapper, uuid_luks, [luks.path] if luks else [], cle,
                    designations_presentes(devices)).refus
            if refus:
                return EtatDemarrage("warning", "Ne s'ouvre pas seul au démarrage. " + refus)
            return EtatDemarrage(
                "warning",
                "Ne s'ouvre pas seul au démarrage : une déclaration existe mais elle "
                "est incomplète ou vise un autre disque (ancien disque ?). L'appli "
                "peut la réparer, sans nouvelle passphrase à taper au démarrage.",
                GESTE_REPARER_OUVERTURE,
            )
        return EtatDemarrage(
            "warning",
            "Ne s'ouvre pas seul au démarrage : il faut le déverrouiller à la main "
            "après chaque redémarrage. Le système étant chiffré, l'appli peut le "
            "faire ouvrir automatiquement, sans nouvelle passphrase à taper.",
            GESTE_OUVRIR_AUTO,
        )
    if racine_chiffree is None:
        # On ne sait pas si le système est chiffré (la carte du tableau de bord
        # ne fait pas cette détection) : ne rien affirmer de plus que ce qu'on voit.
        if crypttab is None:
            return EtatDemarrage(
                "info",
                "Disque chiffré : état au démarrage inconnu (voir Sauvegardes → Où vont les copies).",
            )
        return EtatDemarrage(
            "warning",
            "Aucune ouverture automatique déclarée : à déverrouiller après chaque "
            "redémarrage (réglable dans Sauvegardes → Où vont les copies).",
        )
    disque = next(d for d in devices if d.name == nom)
    conseil = "" if disque.is_external else (
        " Sur un disque interne ou un volume cloud, un disque de sauvegarde en "
        "clair serait plus simple (« Utiliser ce disque… » → sans chiffrer)."
    )
    return EtatDemarrage(
        "warning",
        "Chiffré sur un système qui ne l'est pas : il ne peut pas s'ouvrir seul (la "
        "clé serait en clair sur le serveur). À déverrouiller après chaque "
        "redémarrage." + conseil,
    )


# --- commandes -----------------------------------------------------------------
def build_crypttab_lecture_cmd() -> str:
    """Absent = vide (code 0) ; illisible = code ≠ 0 (état inconnu)."""
    return "sh -c 'test -e /etc/crypttab || exit 0; cat /etc/crypttab'"


def build_fichier_cle_cmd(mapper: str) -> str:
    """Crée le fichier-clé SEULEMENT s'il n'existe pas : jamais écrasé (il peut
    déjà ouvrir un disque)."""
    cle = shlex.quote(chemin_cle(mapper))
    script = (
        "umask 077; "
        f"mkdir -p {DOSSIER_CLES} && chmod 700 {DOSSIER_CLES} && "
        f"{{ [ -e {cle} ] || head -c 64 /dev/urandom > {cle}; }} && chmod 400 {cle}"
    )
    return f"sudo sh -c {shlex.quote(script)}"


def build_tester_cle_cmd(luks_dev: str, cle: str) -> str:
    return (f"sudo cryptsetup open --test-passphrase --key-file "
            f"{shlex.quote(cle)} {shlex.quote(luks_dev)}")


def build_ajouter_cle_cmd(luks_dev: str, cle: str) -> str:
    """La passphrase EXISTANTE arrive sur stdin (`--key-file=-`) ; la nouvelle
    clé est le fichier. La passphrase reste valable : c'est le secours."""
    return (f"sudo cryptsetup luksAddKey --key-file=- "
            f"{shlex.quote(luks_dev)} {shlex.quote(cle)}")


def build_preuve_ouverture_auto_cmd(mapper: str, point: str) -> str:
    """Rejoue la chaîne du démarrage sans redémarrer : démonter, fermer, laisser
    systemd rouvrir avec le fichier-clé, remonter par fstab."""
    chemin_cle(mapper)  # valide le nom
    m = shlex.quote(mapper)
    p = shlex.quote(point)
    script = (
        f"umount {p} && cryptsetup close {m} && "
        f"systemctl start \"systemd-cryptsetup@$(systemd-escape {m}).service\" && "
        f"mount {p}"
    )
    return f"sudo sh -c {shlex.quote(script)}"


def build_preparer_clair_cmd(chemin_disque: str, etiquette: str = "sauvegardes") -> str:
    # `etiquette` : passer `noms_disque_sauvegarde(config).etiquette` (12/12/2026),
    # « sauvegardes » n'est que le repli des appels sans configuration.
    """Disque de sauvegarde EN CLAIR (brique 10, révision du 27/09/2026).

    `wipefs -a` d'abord : il efface toutes les signatures, y compris la copie de
    secours de la table GPT en fin de disque, que `mkfs` laisserait (et qui
    rendrait le disque ambigu pour `blkid`). Autorisé ICI seulement, derrière
    la garde de la page (disque dédié, saisie EFFACER) et la garde serveur
    ci-dessous (rien de monté sur ce disque).
    """
    etiquette = valider_etiquette(etiquette)
    q = shlex.quote(chemin_disque)
    script = (
        f"D={q}\n"
        "[ -b \"$D\" ] || { echo \"$D n'est pas un disque.\" >&2; exit 21; }\n"
        "if lsblk -nro MOUNTPOINT \"$D\" | grep -q .; then\n"
        "  echo 'Refus : ce disque (ou une de ses partitions) est monté.' >&2; exit 21\n"
        "fi\n"
        "wipefs -a \"$D\" >/dev/null && "
        f"mkfs.ext4 -q -L {shlex.quote(etiquette)} \"$D\""
    )
    return f"sudo sh -c {shlex.quote(script)}"


def resume_destination(config, devices: list["Device"],
                       racine_chiffree: bool | None) -> tuple[str, str]:
    """(texte, niveau) de la destination après un scan — chip d'accueil
    `destination` et ligne « Où ? » du bandeau Sauvegardes.

    Un disque en clair n'est plus un ⚠ d'office : sur un système en clair, avec
    un disque interne ou cloud, c'est le choix CONSEILLÉ (voir
    `recommander_chiffrement`).
    """
    from core.backup_storage import destination_sauvegarde
    from modules.disque import destination_externe_visible

    destination = destination_sauvegarde(config)
    if not destination.kind.startswith("externe"):
        dossier = destination.dir or ""
        return (f"Interne ({dossier})" if dossier else "Interne", "ok")
    if not destination_externe_visible(config, devices):
        return ("Disque de sauvegarde NON MONTÉ — les sauvegardes échouent", "danger")
    if destination.kind == "externe_chiffre":
        return ("Disque de sauvegarde chiffré, monté", "ok")
    nom = disque_sauvegarde_configure(config, devices)
    disque = next((d for d in devices if d.name == nom), None)
    externe = bool(disque is not None and disque.is_external)
    chiffrer, _raison = recommander_chiffrement(racine_chiffree, externe)
    if not chiffrer:
        return ("Disque de sauvegarde en clair, monté (conseillé sur ce serveur)", "ok")
    return ("⚠ Disque de sauvegarde NON CHIFFRÉ, monté", "warning")


def build_uuid_cmd(chemin: str) -> str:
    """UUID d'un système de fichiers fraîchement créé (udev, sans sudo)."""
    return f"lsblk -dno UUID {shlex.quote(chemin)}"


# ═══════════════════════════════════════════ Docker attend les disques
# (26/11/2026, choix de Yannis) Un disque de données déclaré avec « nofail »
# peut manquer au démarrage, ou arriver après Docker, ou rester verrouillé
# (chiffré) : Jellyfin, les *arr… écrivent alors dans le dossier VIDE, sur le
# disque système, et Jellyfin peut vider sa bibliothèque au scan suivant.
# Remède : un complément systemd de docker.service, `RequiresMountsFor=`, qui
# fait attendre Docker et l'empêche de démarrer si l'un de ces montages échoue.
# Seuls les points DÉCLARÉS dans /etc/fstab ont un sens (sans ligne, systemd
# n'a aucun montage à attendre). L'appli n'écrit que SON fichier, jamais les
# compléments posés à la main, et ne le supprime jamais : une liste vide laisse
# un fichier sans directive, sans effet.

DOSSIER_COMPLEMENTS_DOCKER = "/etc/systemd/system/docker.service.d"
FICHIER_ATTENTE_DOCKER = f"{DOSSIER_COMPLEMENTS_DOCKER}/gestionnaire-disques.conf"

# État de docker.service selon `systemctl is-active`.
DOCKER_ACTIF = "actif"
DOCKER_DEMARRAGE = "demarrage"      # « activating » : il attend peut-être un disque
DOCKER_ARRETE = "arrete"            # « inactive » ou « failed »
_ETATS_DOCKER = {
    "active": DOCKER_ACTIF,
    "reloading": DOCKER_ACTIF,
    "activating": DOCKER_DEMARRAGE,
    "inactive": DOCKER_ARRETE,
    "failed": DOCKER_ARRETE,
    "deactivating": DOCKER_ARRETE,
}


@dataclass
class AttenteDocker:
    """Ce que l'appli a demandé à Docker d'attendre, et l'état du démon."""
    etat: str = ""                  # DOCKER_* ; "" = inconnu (pas de systemd ?)
    points: list = field(default_factory=list)


def _texte_norme(texte: str) -> str:
    """Lecture normalisée : espaces insécables et compatibilités Unicode."""
    return unicodedata.normalize("NFKC", str(texte or "")).replace("\r", "")


def build_attente_docker_lecture_cmd() -> str:
    """Lecture automatique, sans sudo (le fichier est lisible par tous).
    Toujours code 0 : un fichier absent veut dire « rien n'est attendu »."""
    script = (
        'printf "etat=%s\\n" "$(systemctl is-active docker.service 2>/dev/null)"; '
        f"cat {FICHIER_ATTENTE_DOCKER} 2>/dev/null; exit 0"
    )
    return f"sh -c {shlex.quote(script)}"


def parse_attente_docker(texte: str) -> AttenteDocker:
    attente = AttenteDocker()
    for brute in _texte_norme(texte).split("\n"):
        ligne = brute.strip()
        if not ligne or ligne[0] in "#;":
            continue
        cle, egal, valeur = ligne.partition("=")
        if not egal:
            continue
        cle = cle.strip().lower()
        if cle == "etat":
            attente.etat = _ETATS_DOCKER.get(valeur.strip().lower(), "")
        elif cle == "requiresmountsfor":
            for point in valeur.split():
                point = posixpath.normpath(point)
                if point not in attente.points:
                    attente.points.append(point)
    return attente


def points_attente_modifies(points: Iterable[str], point: str, attendre: bool) -> list[str]:
    """Nouvelle liste après avoir ajouté (ou retiré) `point`, ordre conservé."""
    point = posixpath.normpath(_texte_norme(point).strip())
    liste = [posixpath.normpath(p) for p in points if p]
    liste = [p for p in liste if p != point]
    if attendre:
        liste.append(point)
    return liste


def contenu_attente_docker(points: Iterable[str]) -> list[str]:
    """Lignes du fichier, une liste propre (dédoublonnée, points validés)."""
    propres: list[str] = []
    for point in points:
        valide = valider_point_montage(point)
        if valide not in propres:
            propres.append(valide)
    lignes = [
        # Pas d'apostrophe : la commande affichée reste lisible.
        "# Écrit par Gestionnaire Serveur (page Stockage, onglet Disques).",
        "# Docker attend ces disques ; si un disque manque, Docker ne démarre pas.",
        "[Unit]",
    ]
    if propres:
        lignes.append("RequiresMountsFor=" + " ".join(propres))
    else:
        lignes.append("# Aucun disque attendu.")
    return lignes


def build_attente_docker_ecriture_cmd(points: Iterable[str]) -> str:
    """Réécrit le complément (fichier temporaire puis `mv`, jamais à moitié
    écrit) et fait relire systemd. Ne redémarre PAS Docker : la règle vaut au
    prochain démarrage du démon."""
    contenu = contenu_attente_docker(points)
    # Guillemets doubles dans le script (lisible dans la confirmation, sans
    # cascade d'échappements) : sûr, car aucune ligne ne porte « " $ ` \ »
    # (points validés, commentaires fixes) — vérifié ici quand même.
    if any(c in l for l in contenu for c in '"$`\\'):
        raise ErreurMontage("Contenu inattendu pour le réglage de Docker.")
    lignes = " ".join(f'"{l}"' for l in contenu)
    tmp = FICHIER_ATTENTE_DOCKER + ".tmp"
    script = (
        "set -e\n"
        f"mkdir -p {DOSSIER_COMPLEMENTS_DOCKER}\n"
        f'printf "%s\\n" {lignes} > {tmp}\n'
        f"mv -f {tmp} {FICHIER_ATTENTE_DOCKER}\n"
        "systemctl daemon-reload"
    )
    return f"sudo sh -c {shlex.quote(script)}"


def build_demarrer_docker_cmd() -> str:
    return "sudo systemctl start docker.service"


def points_attendus(attente: AttenteDocker | None, fstab: list[LigneFstab]) -> list[str]:
    """Points attendus qui ont encore une ligne active dans /etc/fstab : un
    point retiré du démarrage n'a plus de montage que systemd puisse attendre
    (il est ignoré, et disparaît à la prochaine écriture du réglage)."""
    if attente is None:
        return []
    declares = {l.point for l in fstab}
    return [p for p in attente.points if p in declares]


def points_attendus_absents(attente: AttenteDocker | None, devices: list["Device"],
                            fstab: list[LigneFstab]) -> list[str]:
    """Points attendus par Docker qui ne sont pas montés en ce moment."""
    montes = {posixpath.normpath(d.mountpoint) for d in devices if d.mountpoint}
    return [p for p in points_attendus(attente, fstab) if p not in montes]


def docker_bloque_par_disque(attente: AttenteDocker | None, devices: list["Device"],
                             fstab: list[LigneFstab]) -> bool:
    """Docker arrêté (ou figé au démarrage) alors qu'un disque attendu manque."""
    return bool(
        attente is not None
        and attente.etat in (DOCKER_ARRETE, DOCKER_DEMARRAGE)
        and points_attendus_absents(attente, devices, fstab)
    )


# ═══════════════════════════════════════════ Éjecter un disque externe
# (26/11/2026, choix de Yannis) Débrancher un disque USB sans risque : démonter
# ses volumes, refermer son volume chiffré, vider les caches, puis le mettre
# hors tension. La dernière commande rejoue côté serveur la garde d'identité
# du formatage (même taille, même numéro de série, plus rien de monté ni
# d'ouvert) : un autre disque branché entre-temps sous le même nom n'est
# jamais coupé. Rien n'est effacé : le disque se rebranche tel quel.
CODE_REFUS_EJECTION = 23
_NOM_DISQUE_EJECTABLE_RE = re.compile(r"^sd[a-z]{1,3}$")


def build_ejecter_cmd(chemin_disque: str, taille: int, serie: str) -> str:
    nom = posixpath.basename(chemin_disque or "")
    if chemin_disque != f"/dev/{nom}" or not _NOM_DISQUE_EJECTABLE_RE.match(nom):
        raise ErreurMontage(
            f"« {chemin_disque} » : seul un disque /dev/sdX peut être éjecté ici."
        )
    script = (
        f"D={shlex.quote(chemin_disque)}\n"
        f"{_script_garde_identite(taille, serie, CODE_REFUS_EJECTION)}\n"
        # Relecture du 26/11/2026 : lsblk ne voit que les montages de l'hôte.
        # Un conteneur démarré depuis la dernière lecture garde le système de
        # fichiers ouvert dans SON espace de montage (le `umount` de l'hôte
        # réussit quand même) : chercher le disque et ses partitions dans les
        # montages de tous les processus, conteneurs compris.
        "for mm in $(lsblk -nro MAJ:MIN \"$D\"); do "
        "if grep -qs -- \" $mm \" /proc/[0-9]*/mountinfo; then "
        "echo 'Refus : ce disque est encore utilisé (par un conteneur ?). "
        "Arrêtez les applications qui s’en servent, relisez les disques, puis "
        f"recommencez.' >&2; exit {CODE_REFUS_EJECTION}; fi; done\n"
        "sync\n"
        # udisks coupe aussi l'alimentation du port quand il le peut ; sinon le
        # noyau « oublie » le disque, ce qui suffit pour le débrancher.
        "{ command -v udisksctl >/dev/null 2>&1 && "
        "udisksctl power-off -b \"$D\" --no-user-interaction 2>/dev/null; } || "
        f"echo 1 > /sys/block/{nom}/device/delete"
    )
    return f"sudo sh -c {shlex.quote(script)}"


def etapes_ejection(devices: list["Device"], nom: str) -> list[tuple[str, str]]:
    """(libellé, commande) dans l'ordre : démonter tout ce qui est monté sur le
    disque, refermer ses volumes chiffrés ouverts, puis l'éjecter."""
    from modules.disque import descendants

    disque = next((d for d in devices if d.name == nom and d.dtype == "disk"), None)
    if disque is None:
        raise ErreurMontage(f"Disque « {nom} » introuvable : relisez les disques.")
    tous = [disque] + list(descendants(devices, nom))
    etapes: list[tuple[str, str]] = []
    # Les volumes chiffrés d'abord (ils sont au plus profond), puis le reste.
    for volume in sorted((v for v in tous if v.mountpoint),
                         key=lambda v: v.dtype != "crypt"):
        etapes.append((f"démontage de {volume.mountpoint}",
                       build_umount_cmd(volume.path, volume.mountpoint)))
    for volume in (v for v in tous if v.dtype == "crypt"):
        etapes.append((f"verrouillage de {volume.path}",
                       build_fermer_chiffre_cmd(volume.name)))
    etapes.append(("mise hors tension",
                   build_ejecter_cmd(disque.path, disque.size, disque.serial)))
    return etapes


def points_du_disque(devices: list["Device"], nom: str) -> list[str]:
    """Points de montage actuels du disque et de tout ce qu'il porte."""
    from modules.disque import descendants

    tous = [d for d in devices if d.name == nom] + list(descendants(devices, nom))
    return [posixpath.normpath(v.mountpoint) for v in tous if v.mountpoint]
