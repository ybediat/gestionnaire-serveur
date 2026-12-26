"""core/fwupd.py — mises à jour de micrologiciels (firmware, fwupd). Pur, sans Qt.

Jumelle de `core/apt.py` (brique 22), pour un **troisième** canal de mise à jour,
distinct d'APT et des images Docker : les firmwares des appareils du serveur,
gérés par le démon **fwupd** et le dépôt **LVFS**. C'est ce que signale le MOTD
« *Une mise à jour de micrologiciel est disponible pour N appareils* » — que
`apt-check` ignore complètement.

Décision structurante, la même que la 22 : **lecture sans sudo, action avec
sudo**. Le démon fwupd répond aux consultations sans authentification
(`fwupdmgr get-upgrades`), donc lister ne demande aucun mot de passe. Seuls
l'actualisation des métadonnées LVFS (`refresh`) et l'application (`update`)
demandent root — via `sudo`, car une session SSH sans agent polkit ne peut pas
élever ses droits autrement.

Prudence propre au firmware (et pas à APT) : un flash raté — surtout une base
Secure Boot UEFI (`dbx`/`db`/`KEK`) ou un firmware système — peut empêcher le
serveur de redémarrer, et l'appli pilote une machine **distante** qu'elle ne peut
pas rallumer. Conséquences inscrites dans les commandes (voir plus bas) :

- `update` porte **`--no-reboot-check`** : fwupd ne doit JAMAIS tenter de
  redémarrer ni le proposer. Les mises à jour système sont mises en attente et
  s'appliquent au prochain redémarrage **décidé par l'utilisateur** ;
- aucune commande d'`activate` (appliquer une mise à jour déjà en attente),
  aucun downgrade, aucun `reboot` — voir la brique 43.

Le schéma JSON lu ici a été **fixé sur la vraie sortie** d'un serveur de Yannis
(`fwupdmgr get-upgrades --json`, fwupd 2.x) : chaque appareil porte `Name`,
`Version` (version installée), `Flags` (dont `needs-reboot`) et une liste
`Releases` triée, la plus récente en tête → `Releases[0].Version` est la cible.
Un appareil n'apparaît dans `get-upgrades` que s'il a une mise à jour : le nombre
d'appareils EST le nombre de mises à jour en attente.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime

# Marqueurs de découpe de la commande d'état (parsing sans ambiguïté).
MARQUEUR_ABSENT = "@@ABSENT"
MARQUEUR_UPGRADES = "@@UPGRADES"
MARQUEUR_RESULTAT = "@@RESULTAT"
MARQUEUR_META = "@@META"


@dataclass(frozen=True)
class Micrologiciel:
    """Un appareil ayant une mise à jour de firmware en attente."""

    nom: str
    version_actuelle: str
    version_cible: str
    redemarrage: bool               # la MAJ de cet appareil exige un redémarrage
    device_id: str = ""             # identifiant fwupd (mise à jour ciblée éventuelle)


@dataclass(frozen=True)
class EtatFwupd:
    """Photo de l'état firmware du serveur, telle que lue SANS sudo.

    `outil_absent` distingue « fwupd n'est pas installé » (information neutre,
    cadre masqué) de « fwupd installé, aucune mise à jour » (`appareils` vide) :
    ne jamais confondre les deux, l'un n'est pas « à jour ».
    """

    appareils: tuple[Micrologiciel, ...] = ()
    metadata_epoch: int = 0         # date du dernier refresh LVFS réussi (0 = inconnue)
    outil_absent: bool = False      # fwupdmgr absent sur le serveur
    lecture_valide: bool = False    # commande exécutée : 0=MAJ trouvées, 2=rien à faire

    @property
    def total(self) -> int:
        return len(self.appareils)

    @property
    def redemarrage_requis(self) -> bool:
        return any(a.redemarrage for a in self.appareils)


# ============================================================================
#                        COMMANDE DE LECTURE (sans sudo)
# ============================================================================
def build_etat_cmd() -> str:
    """Commande unique d'état : présence de l'outil, mises à jour, fraîcheur LVFS.

    - `command -v fwupdmgr || @@ABSENT` : sur un serveur SANS fwupd (fréquent),
      on le dit proprement au lieu d'afficher « erreur SSH ». Le cadre se masque.
    - `get-upgrades --json` **retourne un code non nul (2) quand il n'y a rien à
      faire** : comme `apt-check`, on force `|| true` et **c'est le parsing qui
      décide**, jamais le code retour. `2>/dev/null` écarte le message « No
      updates available » que fwupd écrit sur stderr dans ce cas.
    - `@@META` : mtime du fichier de métadonnées LVFS = date du dernier refresh.
      Le chemin exact (`lvfs`, `lvfs-testing`…) varie → glob + `tail -1`.

    Le `true` final garantit un **code 0** quoi qu'il arrive : la page ne doit
    jamais afficher « erreur SSH » pour une absence d'outil ou de métadonnées.
    """
    return (
        "sh -c '"
        "command -v fwupdmgr >/dev/null 2>&1 || { echo \"" + MARQUEUR_ABSENT + "\"; exit 0; }; "
        "echo \"" + MARQUEUR_UPGRADES + "\"; "
        "fwupdmgr get-upgrades --json 2>/dev/null; code=$?; "
        "echo \"" + MARQUEUR_RESULTAT + "\"; echo \"$code\"; "
        "echo \"" + MARQUEUR_META + "\"; "
        "stat -c %Y /var/lib/fwupd/metadata/*/metadata.xml* 2>/dev/null | sort -n | tail -1; "
        "true'"
    )


# ============================================================================
#                          COMMANDES SUDO (deux gestes)
# ============================================================================
def build_refresh_cmd() -> str:
    """Actualise les métadonnées LVFS (équivalent d'`apt-get update`).

    `--force` = rafraîchir même si récent ; c'est un geste explicite de
    l'utilisateur, pas une lecture automatique.
    """
    return "sudo fwupdmgr refresh --force"


def build_update_cmd() -> str:
    """Applique toutes les mises à jour de firmware en attente.

    `-y` : aucune question interactive (pas de terminal utile derrière un flux
    sudo sans pty). `--no-reboot-check` : **fwupd ne redémarre jamais et ne le
    propose pas** — c'est la garantie centrale de la brique 43, l'appli pilotant
    un serveur distant qu'elle ne peut pas rallumer.
    """
    return "sudo fwupdmgr update -y --no-reboot-check"


# ============================================================================
#                                  PARSING
# ============================================================================
def _decouper(sortie: str) -> dict[str, str]:
    """Découpe la sortie composée sur ses marqueurs → {marqueur: texte brut}.

    Le bloc `@@UPGRADES` est du JSON multi-lignes : on garde le texte tel quel
    (jointure par sauts de ligne) pour le passer à `json.loads`.
    """
    blocs: dict[str, list[str]] = {
        MARQUEUR_ABSENT: [], MARQUEUR_UPGRADES: [],
        MARQUEUR_RESULTAT: [], MARQUEUR_META: []
    }
    courant = None
    for ligne in (sortie or "").splitlines():
        if ligne.strip() in blocs:
            courant = ligne.strip()
            continue
        if courant is not None:
            blocs[courant].append(ligne)
    return {marqueur: "\n".join(lignes) for marqueur, lignes in blocs.items()}


def _premier_entier(texte: str) -> int:
    for ligne in texte.splitlines():
        try:
            return int(ligne.strip())
        except ValueError:
            continue
    return 0


def _appareil_depuis_json(device: dict) -> Micrologiciel | None:
    """Convertit un objet `Devices[i]` en Micrologiciel. None si inexploitable.

    Tolérant par principe : les champs viennent d'une sortie serveur qui peut
    évoluer d'une version de fwupd à l'autre. Un appareil sans nom ni cible est
    ignoré plutôt que de faire échouer toute la lecture.
    """
    if not isinstance(device, dict):
        return None
    nom = str(device.get("Name") or "").strip()
    releases = device.get("Releases")
    cible = ""
    if isinstance(releases, list) and releases and isinstance(releases[0], dict):
        cible = str(releases[0].get("Version") or "").strip()
    # Sans version cible, il n'y a rien à installer : ce n'est pas une mise à
    # jour en attente. On l'ignore plutôt que d'afficher un appareil « → rien ».
    if not cible:
        return None
    flags = device.get("Flags")
    redemarrage = isinstance(flags, list) and "needs-reboot" in flags
    return Micrologiciel(
        nom=nom or "(appareil sans nom)",
        version_actuelle=str(device.get("Version") or "").strip(),
        version_cible=cible,
        redemarrage=bool(redemarrage),
        device_id=str(device.get("DeviceId") or "").strip(),
    )


def parse_etat(sortie: str) -> EtatFwupd:
    """Parse la sortie de `build_etat_cmd`. Jamais d'exception, jamais d'erreur.

    Un JSON illisible reste « aucun appareil » (et non « à jour » explicite) sans
    prétendre que fwupd est absent : `outil_absent` n'est vrai que si le serveur
    a répondu `@@ABSENT`.
    """
    blocs = _decouper(sortie)
    if MARQUEUR_ABSENT in (sortie or ""):
        # Le marqueur n'apparaît QUE si `command -v fwupdmgr` a échoué.
        return EtatFwupd(outil_absent=True, lecture_valide=True)

    # fwupdmgr documente 0 pour une lecture réussie avec résultat et 2 quand
    # la commande a réussi mais n'a aucune action à proposer. Tout autre code
    # (ou marqueur absent) est une panne, jamais une preuve que le serveur est à jour.
    code = _premier_entier(blocs[MARQUEUR_RESULTAT])
    resultat_present = bool(blocs[MARQUEUR_RESULTAT].strip())
    appareils: list[Micrologiciel] = []
    brut = blocs[MARQUEUR_UPGRADES].strip()
    data = None
    if brut:
        try:
            data = json.loads(brut)
        except (ValueError, TypeError):
            data = None
        devices = data.get("Devices") if isinstance(data, dict) else None
        if isinstance(devices, list):
            for device in devices:
                appareil = _appareil_depuis_json(device)
                if appareil is not None:
                    appareils.append(appareil)

    # Le code 2 signifie explicitement « rien à faire ». Avec le code 0,
    # on exige le schéma JSON attendu : un succès accompagné d'une sortie
    # tronquée ne doit jamais devenir un faux verdict « à jour ».
    lecture_valide = bool(
        resultat_present
        and (code == 2 or (code == 0 and isinstance(data, dict)
                           and isinstance(data.get("Devices"), list)))
    )

    return EtatFwupd(
        appareils=tuple(appareils),
        metadata_epoch=_premier_entier(blocs[MARQUEUR_META]),
        outil_absent=False,
        lecture_valide=lecture_valide,
    )


# ============================================================================
#                          FRAÎCHEUR ET RÉSUMÉ
# ============================================================================
def metadata_age_jours(etat: EtatFwupd, maintenant: datetime | None = None) -> float | None:
    """Âge des métadonnées LVFS en jours. None si la date est inconnue."""
    if not etat.metadata_epoch:
        return None
    reference = (maintenant or datetime.now()).timestamp()
    return max(0.0, (reference - etat.metadata_epoch) / 86400.0)


def metadata_perime(etat: EtatFwupd, seuil_jours: float,
                    maintenant: datetime | None = None) -> bool:
    """Les métadonnées LVFS sont-elles trop vieilles ?

    Date inconnue → **périmé** : on ne peut pas garantir la fraîcheur, donc on ne
    la promet pas (même repli honnête que l'index APT de la brique 22).
    """
    age = metadata_age_jours(etat, maintenant)
    return True if age is None else age > seuil_jours


def metadata_lisible(etat: EtatFwupd) -> str:
    """Date du dernier refresh LVFS, au format JJ/MM/AAAA HH:MM (ou « inconnue »)."""
    if not etat.metadata_epoch:
        return "inconnue"
    return datetime.fromtimestamp(etat.metadata_epoch).strftime("%d/%m/%Y %H:%M")


def resume_court(etat: EtatFwupd) -> str:
    """Texte du résumé : « 3 appareils à mettre à jour », « à jour », « inconnu »."""
    if etat.outil_absent:
        return "inconnu"
    if not etat.lecture_valide:
        return "information indisponible"
    if etat.total == 0:
        return "à jour"
    mot = "appareil" if etat.total == 1 else "appareils"
    return f"{etat.total} {mot} à mettre à jour"


def niveau_chip(etat: EtatFwupd) -> str:
    """Niveau du chip de statut : ok / warning (conventions du socle).

    Pas de niveau `danger` : contrairement aux mises à jour de sécurité APT (qui
    corrigent un système déjà en ligne), un firmware en attente n'est pas une
    urgence — et le sur-alerter pousserait à un flash risqué sur un serveur
    distant, exactement ce que la brique cherche à tempérer.
    """
    if etat.outil_absent or not etat.lecture_valide:
        return "warning"
    return "warning" if etat.total > 0 else "ok"
