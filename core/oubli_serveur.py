"""core/oubli_serveur.py — « Oublier ce serveur » (Réglages), logique sans Qt.

Cas d'usage : on recrée en boucle la même machine (tests). À chaque fois,
l'appli garde des traces de l'ancienne : clés d'hôte mémorisées (TOFU), mot de
passe du coffre, données locales du profil, réglages « état installé ». Ce module
efface tout cela d'un coup pour le profil ACTIF, et garde ce qui ne change pas
d'une recréation à l'autre (adresses, ports, comptes, chemins serveur, préférences).

Action 100 % LOCALE : aucune commande n'est envoyée au serveur. Les chemins des
clés privées SSH sont oubliés, mais les FICHIERS de clés présents sur ce PC ne
sont JAMAIS supprimés (perdre une clé, c'est perdre un accès : voir la brique 66).

Chaque étape est isolée : si l'une échoue, les suivantes sont tout de même
tentées et l'erreur est remontée dans `ResultatOubli.erreurs`.
"""
from __future__ import annotations

import os
import shutil
import unicodedata
from dataclasses import dataclass, field

from core import etat_serveur as es
from core.cles_hote import magasin_normalise
from core.fichiers_proteges import ecrire_json, lire_json


# ============================================================================
#                              NORMALISATION
# ============================================================================
def normaliser_hote(texte) -> str:
    """Forme comparable d'un nom d'hôte : sans espace (insécable compris),
    sans crochets IPv6, en minuscules, NFKC."""
    brut = unicodedata.normalize("NFKC", str(texte or ""))
    brut = "".join(brut.split())          # supprime espaces, tabulations, U+00A0…
    return brut.strip("[]").casefold()


def normaliser_index(index) -> str:
    """Forme comparable d'une clé de magasin « hôte:port »."""
    hote, separateur, port = str(index or "").rpartition(":")
    if not separateur:                    # pas de port : on ne compare que l'hôte
        return normaliser_hote(port)
    return f"{normaliser_hote(hote)}:{''.join(port.split())}"


def _entier(valeur) -> int:
    try:
        return int(valeur)
    except (TypeError, ValueError):
        return 0


# ============================================================================
#                      ADRESSES DONT ON OUBLIE LA CLÉ
# ============================================================================
def adresses_ssh(profil: dict) -> list[tuple[str, int]]:
    """Couples (hôte, port) du profil dont la clé d'hôte est mémorisée dans
    `known_hosts.json` : connexion principale, repli, cible d'installation,
    second serveur et serveur de sauvegarde distante."""
    candidats = (
        ("host", "port"),
        ("alt_host", "alt_port"),
        ("install_host", "install_port"),
        ("install_second_host", "install_second_port"),
        ("backup_remote_host", "backup_remote_port"),
    )
    trouvees: list[tuple[str, int]] = []
    vus: set[str] = set()
    for cle_hote, cle_port in candidats:
        hote = str(profil.get(cle_hote) or "").strip()
        port = _entier(profil.get(cle_port)) or 22
        if not hote:
            continue
        index = normaliser_index(f"{hote}:{port}")
        if index not in vus:
            vus.add(index)
            trouvees.append((hote, port))
    return trouvees


def adresses_deverrouillage(profil: dict) -> list[tuple[str, int]]:
    """Couples (hôte, port) du dropbear-initramfs (`known_hosts_unlock.json`).

    Vide si le déverrouillage distant n'est pas configuré (port 0). L'hôte du
    dropbear vaut celui de la connexion normale quand `dropbear_host` est vide.
    """
    port = _entier(profil.get("dropbear_port"))
    if port <= 0:
        return []
    trouvees: list[tuple[str, int]] = []
    vus: set[str] = set()
    for cle in ("dropbear_host", "host", "alt_host"):
        hote = str(profil.get(cle) or "").strip()
        index = normaliser_index(f"{hote}:{port}")
        if hote and index not in vus:
            vus.add(index)
            trouvees.append((hote, port))
    return trouvees


def retirer_entrees(chemin_magasin: str, adresses: list[tuple[str, int]]) -> list[str]:
    """Retire d'un magasin JSON « hôte:port » les entrées des `adresses`.

    Comparaison normalisée (casse, espaces, espace insécable). Retourne les
    clés effectivement retirées, telles qu'elles étaient écrites. Magasin absent
    ou illisible → rien à faire. Une erreur d'écriture est propagée (`OSError`).
    """
    donnees = lire_json(chemin_magasin)
    if not isinstance(donnees, dict) or not adresses:
        return []
    donnees = magasin_normalise(donnees)
    cibles = {normaliser_index(f"{hote}:{port}") for hote, port in adresses}
    retirees = [cle for cle in donnees if normaliser_index(cle) in cibles]
    for cle in retirees:
        del donnees[cle]
    if retirees:
        ecrire_json(chemin_magasin, donnees)
    return retirees


# ============================================================================
#                              DONNÉES LOCALES
# ============================================================================
def vider_dossier_profil(config) -> bool:
    """Supprime le dossier local `profils/<id>/` du profil actif, puis le recrée vide.

    Garde-fou : le dossier doit être un sous-dossier DIRECT de `profils/` et l'id
    ne doit pas être vide — sinon on viderait `profils/` en entier. Retourne True
    si quelque chose a été supprimé.
    """
    profil_id = config.profil_actif_id()
    dossier = os.path.abspath(config.chemin_donnees(profil_id))
    racine = os.path.abspath(config.dossier_profils())
    if not profil_id or os.path.dirname(dossier) != racine:
        raise ValueError("dossier de données du serveur invalide, rien n'a été effacé")
    if not os.path.isdir(dossier):
        return False
    avait_du_contenu = bool(os.listdir(dossier))
    shutil.rmtree(dossier)
    os.makedirs(dossier, exist_ok=True)
    return avait_du_contenu


def _revision_synchronisee(config, id_serveur: str) -> int | None:
    """Révision du fichier d'état du serveur à la dernière synchronisation de
    ce PC (base gardée dans le dossier du profil) ; None si inconnue."""
    if not id_serveur:
        return None
    try:
        chemin = os.path.join(config.chemin_donnees_profil(), es.FICHIER_BASE)
        return es.revision_base(lire_json(chemin), id_serveur)
    except Exception:  # noqa: BLE001 - base illisible : révision inconnue
        return None


# ============================================================================
#                              ORCHESTRATION
# ============================================================================
@dataclass
class ResultatOubli:
    """Ce qui a été effacé, pour le compte rendu à l'utilisateur."""

    cles_hote: list[str] = field(default_factory=list)       # entrées known_hosts*.json retirées
    secrets_purges: bool = False                              # coffre purgé (False = rien à purger)
    donnees_locales: bool = False                             # dossier du profil vidé
    reglages: list[str] = field(default_factory=list)        # clés de config remises à zéro
    erreurs: list[str] = field(default_factory=list)         # étapes qui ont échoué


def coffre_bloque(vault) -> bool:
    """Vrai si un coffre existe mais est verrouillé : ses secrets ne seraient pas purgés."""
    if vault is None:
        return False
    return bool(vault.is_enabled()) and not vault.is_unlocked()


def oublier_serveur_actif(config, vault, magasin_ssh: str | None = None,
                          magasin_deverrouillage: str | None = None) -> ResultatOubli:
    """Efface les traces locales du profil actif (voir le module).

    Les adresses sont lues AVANT la remise à zéro des réglages (le port du
    dropbear, par exemple, y est remis à 0). Les chemins des deux magasins de
    clés d'hôte sont ceux de l'appli par défaut ; les tests passent les leurs.
    """
    if magasin_ssh is None:
        from core.ssh import _KNOWN_HOSTS_PATH as magasin_ssh
    if magasin_deverrouillage is None:
        from core.deverrouillage import _MAGASIN_PATH as magasin_deverrouillage

    resultat = ResultatOubli()
    profil_id = config.profil_actif_id()
    profil = next((p for p in config.profils() if p["id"] == profil_id), {})

    # 1. Clés d'hôte mémorisées (connexion normale, puis dropbear-initramfs).
    for chemin, adresses in ((magasin_ssh, adresses_ssh(profil)),
                             (magasin_deverrouillage, adresses_deverrouillage(profil))):
        try:
            resultat.cles_hote += retirer_entrees(chemin, adresses)
        except OSError as exc:
            resultat.erreurs.append(f"clés d'hôte ({os.path.basename(chemin)}) : {exc}")

    # 2. Secrets du coffre (mot de passe SSH, passphrase, historique de console…).
    if vault is not None and vault.is_enabled():
        try:
            if not vault.is_unlocked():
                raise RuntimeError("coffre verrouillé")
            vault.purger_profil(profil_id)
            resultat.secrets_purges = True
        except Exception as exc:  # noqa: BLE001 — on continue les autres étapes
            resultat.erreurs.append(f"secrets du coffre : {exc}")

    # Révision du fichier d'état notée à la dernière synchronisation : lue AVANT
    # que le dossier du profil (qui la garde) soit vidé. Voir l'étape 4.
    try:
        ancien_id = str(config.get("id_serveur") or "")
    except KeyError:
        ancien_id = ""
    revision_oubli = _revision_synchronisee(config, ancien_id)

    # 3. Données locales du profil (historique, services, comptes Postgres…).
    try:
        resultat.donnees_locales = vider_dossier_profil(config)
    except (OSError, ValueError) as exc:
        resultat.erreurs.append(f"données locales : {exc}")

    # 4. Réglages « état installé » (les adresses et préférences restent).
    # L'identifiant du fichier d'état du serveur est noté AVANT d'être oublié :
    # à la prochaine connexion, si le serveur porte encore CE fichier, l'état
    # remis à zéro de ce PC l'emporte et y est recopié (choix de Yannis du
    # 14/12/2026). Un fichier d'un autre id (serveur recréé puis enregistré
    # par un autre PC), ou modifié depuis (révision différente), est repris
    # normalement : l'oubli ne défait pas le travail fait ailleurs entre-temps.
    try:
        resultat.reglages = config.oublier_reglages_appris()
        if ancien_id:
            config.set("oubli_id_serveur", es.valeur_oubli(ancien_id, revision_oubli))
    except OSError as exc:
        resultat.erreurs.append(f"réglages : {exc}")

    return resultat
