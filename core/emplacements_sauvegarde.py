"""core/emplacements_sauvegarde.py — les endroits où ranger la première copie.

Onglet « Où vont les copies » (refait le 29/12/2026) : une ligne par endroit
possible, dont une seule est utilisée, avec un seul geste par ligne. Ce module
décide de ce que dit chaque ligne et du geste proposé ; il n'affiche rien et ne
lance rien (ni Qt ni SSH), et les gardes des gestes restent dans la page.
"""
from __future__ import annotations

import posixpath
from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterable

from core import montages
from core.backup_storage import noms_disque_sauvegarde
from core.tailles import taille_lisible

if TYPE_CHECKING:
    from modules.disque import Device

# Gestes d'une ligne.
UTILISER_DISQUE = "utiliser_disque"
RETIRER = "retirer"
REMETTRE = "remettre"              # le disque choisi n'est pas ouvert ou pas monté
UTILISER_DOSSIER = "utiliser_dossier"

LIBELLES = {
    UTILISER_DISQUE: "Utiliser ce disque…",
    RETIRER: "Retirer ce disque…",
    REMETTRE: "Remettre en service…",
    UTILISER_DOSSIER: "Utiliser ce dossier…",
}

DOSSIER = "dossier"                # clé de la ligne « dossier du serveur »
ABSENT = "absent"                  # clé du disque choisi, mais invisible

# Contenus qu'on ne peut pas monter tels quels.
_SANS_FICHIERS = {"", "crypto_LUKS", "swap", "LVM2_member", "linux_raid_member",
                  "zfs_member"}


@dataclass
class Emplacement:
    cle: str                       # nom du disque (« sdb »), DOSSIER ou ABSENT
    titre: str
    precision: str = ""            # taille du disque, ou chemin du dossier
    etat: str = ""
    niveau: str = "info"           # "ok" | "info" | "warning" | "danger"
    utilise: bool = False
    geste: str = ""                # "" : rien à proposer
    pris: bool = False             # grisé : sert à autre chose
    demarrage: str = ""            # geste « au démarrage » (montages.GESTE_…)


def lister(config, devices: list["Device"], disque_systeme: str | None,
           fstab, crypttab, racine_chiffree: bool | None,
           libres: dict | None = None, reprise=None) -> list[Emplacement]:
    """Les emplacements, l'utilisé d'abord, les disques déjà pris à la fin.

    `libres` : {point de montage: `montages.Remplissage`} ; `reprise(nom)` : ce
    disque monté sous d'autres noms peut-il servir (`montages.noms_a_reprendre`) ?
    """
    libres = libres or {}
    externe = str(config.get("backup_target") or "") == "disque_externe"
    choisi = montages.disque_sauvegarde_configure(config, devices) if externe else None
    lignes = [_dossier(config, devices, disque_systeme, libres, utilise=not externe)]
    if externe and choisi is None:
        lignes.append(Emplacement(
            ABSENT, "Disque de sauvegarde", utilise=True, niveau="danger",
            etat="Pas visible sur le serveur : débranché ? Les sauvegardes sont bloquées "
                 "jusqu'à son retour."))
    for disque in (d for d in devices if d.dtype == "disk" and d.name != disque_systeme):
        if disque.name == choisi:
            lignes.append(_disque_choisi(config, devices, disque, fstab, crypttab,
                                         racine_chiffree, libres))
        else:
            lignes.append(_autre_disque(config, devices, disque, fstab, reprise))
    # Deux disques du même modèle : le nom que leur donne le serveur les départage.
    titres = [e.titre for e in lignes if e.cle not in (DOSSIER, ABSENT)]
    for e in lignes:
        if titres.count(e.titre) > 1:
            e.precision += f" ({e.cle})" if e.cle != DOSSIER else ""
    # Tri stable : utilisé, disques utilisables, dossier, disques pris.
    return sorted(lignes, key=lambda e: (
        0 if e.utilise else 3 if e.pris else 2 if e.cle == DOSSIER else 1))


def _nom(disque: "Device") -> str:
    return " ".join((disque.model or "").split()) or f"Disque {disque.name}"


def _place(libres: dict, point: str) -> str:
    libre = libres.get(point)
    return f" {taille_lisible(libre.libre)} libres." if libre is not None else ""


def porteur(devices: list["Device"], chemin: str) -> tuple[str, str]:
    """(disque, point de montage) qui portent ce dossier, ("", "") si inconnu."""
    from modules.disque import disk_of

    montes = [d for d in devices if d.mountpoint
              and montages.sous(d.mountpoint, chemin)]
    if not montes:
        return "", ""
    volume = max(montes, key=lambda d: len(posixpath.normpath(d.mountpoint)))
    return disk_of(devices, volume.name) or "", volume.mountpoint


def _dossier(config, devices, disque_systeme, libres, utilise: bool) -> Emplacement:
    chemin = str(config.get("backup_dir") or "")
    nom, point = porteur(devices, chemin)
    ailleurs = next((d for d in devices if d.name == nom and nom != disque_systeme), None)
    if ailleurs is not None:
        titre = _nom(ailleurs)
        etat = "Un dossier de ce disque, sans vérifier qu'il est branché avant chaque copie."
    else:
        titre = "Disque du système"
        etat = "En cas de panne, vos applications et leurs copies seraient perdues ensemble."
    return Emplacement(
        DOSSIER, titre, f"dossier {chemin}", etat + _place(libres, point),
        niveau="warning" if utilise else "info", utilise=utilise,
        geste="" if utilise else UTILISER_DOSSIER)


def _disque_choisi(config, devices, disque, fstab, crypttab, racine_chiffree,
                   libres) -> Emplacement:
    from modules.disque import destination_externe_visible, is_disk_encrypted

    ligne = Emplacement(disque.name, _nom(disque), taille_lisible(disque.size), utilise=True)
    chiffre = is_disk_encrypted(devices, disque.name)
    if not destination_externe_visible(config, devices):
        ligne.etat = ("Verrouillé : son mot de passe est demandé pour l'ouvrir. "
                      if chiffre else "Branché, mais pas monté. ")
        ligne.etat += "Les sauvegardes sont bloquées en attendant."
        ligne.niveau, ligne.geste = "danger", REMETTRE
        return ligne
    ligne.geste, ligne.niveau = RETIRER, "ok"
    if chiffre:
        ligne.etat = "Chiffré, prêt."
    else:
        ligne.etat = "Non chiffré, prêt."
        if montages.recommander_chiffrement(racine_chiffree, disque.is_external)[0]:
            ligne.etat = "Prêt, mais non chiffré : perdu ou volé, il se lit sans mot de passe."
            ligne.niveau = "warning"
    ligne.etat += _place(libres, noms_disque_sauvegarde(config).point)
    demarrage = montages.etat_demarrage_sauvegarde(
        config, devices, fstab, crypttab, racine_chiffree)
    if demarrage is not None:
        ligne.etat += " " + demarrage.message
        ligne.demarrage = demarrage.geste
        if demarrage.niveau in ("warning", "danger"):
            ligne.niveau = demarrage.niveau
    return ligne


def _autre_disque(config, devices, disque, fstab, reprise) -> Emplacement:
    from modules.disque import disk_mounted_sources, is_disk_encrypted

    ligne = Emplacement(disque.name, _nom(disque), taille_lisible(disque.size))
    point = noms_disque_sauvegarde(config).point
    montes = [d.mountpoint for d in disk_mounted_sources(devices, disque.name)]
    if montes and montes != [point] and not (reprise and reprise(disque.name)):
        ligne.pris = True
        ligne.etat = "Déjà pris par vos données : " + ", ".join(sorted(montes))
        return ligne
    motif = _reserve(config, devices, disque, fstab, point)
    if motif:
        ligne.pris, ligne.etat = True, motif
        return ligne
    ligne.geste = UTILISER_DISQUE
    if montes:
        ligne.etat = f"Monté sur {montes[0]}, pas utilisé pour les sauvegardes."
    elif is_disk_encrypted(devices, disque.name):
        ligne.etat = "Chiffré, verrouillé."
    elif contient_fichiers(devices, disque.name):
        ligne.etat = "Contient déjà des fichiers."
    elif montages.est_vierge(devices, {}, disque.name):
        ligne.etat = "Vide."
    else:
        ligne.etat = "Contenu non reconnu."
    return ligne


def _reserve(config, devices, disque, fstab, point: str) -> str:
    """Pourquoi ce disque non monté sert déjà à autre chose, "" sinon."""
    from modules.disque import descendants

    if montages.est_donnees_chiffre(config, devices, disque.name):
        return "Réservé à vos données (chiffré depuis la page Stockage)."
    enfants = list(descendants(devices, disque.name))
    if any(d.dtype not in ("part", "crypt") for d in enfants):
        return "Sert à un ensemble de disques (LVM, RAID…)."
    for volume in [disque, *enfants]:
        for ligne in fstab or []:
            if volume.fstype and ligne.point != point and montages.correspond(ligne, volume):
                return f"Réservé à vos données : {ligne.point}, pas monté pour l'instant."
    return ""


def contient_fichiers(devices: list["Device"], nom: str) -> bool:
    """Au moins un système de fichiers lisible, donc un contenu à garder."""
    from modules.disque import disk_mount_sources

    return any(v.fstype not in _SANS_FICHIERS for v in disk_mount_sources(devices, nom))


# ============================================================================
#                    CE QU'ON PEUT FAIRE DU CONTENU D'UN DISQUE
# ============================================================================
GARDER = "garder"
CHIFFRER = "chiffrer"
CLAIR = "clair"


@dataclass(frozen=True)
class Choix:
    cle: str
    titre: str
    detail: str
    refus: str = ""                # non vide : choix grisé, avec sa raison


def choix_contenu(devices: list["Device"], disque: "Device", motif_refus: str,
                  racine_chiffree: bool | None) -> tuple[list[Choix], str]:
    """(choix proposés, choix coché d'avance) pour un disque pas encore utilisé.

    `motif_refus` : la garde d'effacement de la page (`prepare_guard`). Garder le
    contenu est toujours coché d'avance quand c'est possible."""
    from modules.disque import is_disk_encrypted

    chiffre = is_disk_encrypted(devices, disque.name)
    conseil, raison = montages.recommander_chiffrement(racine_chiffree, disque.is_external)
    choix = []
    if chiffre or contient_fichiers(devices, disque.name):
        choix.append(Choix(
            GARDER, "Garder ses fichiers",
            ("Le mot de passe du disque est demandé. " if chiffre else "")
            + "Les sauvegardes s'ajoutent dans leurs propres dossiers. Rien n'est effacé."))
    # Un conseil seulement s'il n'y a rien à perdre : effacer n'est jamais
    # « conseillé » à côté de « garder ses fichiers ».
    vide = not choix
    marque, suite = (" (conseillé)", f" {raison}") if vide else ("", "")
    choix.append(Choix(
        CHIFFRER, "Tout effacer et chiffrer le disque" + (marque if conseil else ""),
        "Volé, il reste illisible. Un mot de passe est à choisir. Contenu perdu "
        "définitivement." + (suite if conseil else ""), motif_refus))
    choix.append(Choix(
        CLAIR, "Tout effacer, sans chiffrer" + ("" if conseil else marque),
        "Se remonte seul au démarrage. Contenu perdu définitivement."
        + ("" if conseil else suite), motif_refus))
    if choix[0].cle == GARDER:
        return choix, GARDER
    return choix, "" if motif_refus else (CHIFFRER if conseil else CLAIR)


def noms_utilises(lignes: Iterable[Emplacement]) -> str:
    """« WD Elements » : le nom de l'emplacement en service, "" si aucun."""
    return next((e.titre for e in lignes if e.utilise), "")
