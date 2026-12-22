"""core/apt.py — mises à jour système APT (brique 22). Pur, sans Qt.

Décision structurante : **lecture sans sudo, action avec sudo**. Rafraîchir
l'index APT demande root ; le *lire* ne demande rien, et Ubuntu le rafraîchit
tout seul (`apt-daily.timer`, ≈ 1×/jour). Toute la partie information de la
brique est donc en lecture seule, exécutable à tout moment sans mot de passe.

Conséquence obligatoire : puisqu'on lit un index qui peut dater, **la fraîcheur
de l'index s'affiche partout où le nombre de paquets s'affiche**. « 0 mise à
jour » sur un index vieux de deux semaines est un mensonge.

Seuls trois gestes demandent sudo, tous sur clic explicite : actualiser l'index,
appliquer les mises à jour, appliquer les mises à jour de sécurité seules.
Aucune composition libre de commande : une fonction par geste.

Hors périmètre assumé (et expliqué à l'utilisateur dans l'interface) :
`reboot`, `apt-get autoremove`, `--force-confnew`, `do-release-upgrade`.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from datetime import datetime

# Marqueurs de découpe de la commande d'état (parsing sans ambiguïté).
MARQUEUR_CHECK = "@@CHECK"
MARQUEUR_STAMP = "@@STAMP"
MARQUEUR_REBOOT = "@@REBOOT"

# Jeton écrit par la commande quand `apt-check` n'existe pas (non-Ubuntu, ou
# paquet `update-notifier-common` absent) : ce n'est PAS une erreur.
JETON_INDISPONIBLE = "INDISPONIBLE"

# Jeton écrit quand /var/run/reboot-required existe. Nécessaire : le fichier
# `.pkgs` qui l'accompagne peut manquer, et l'absence de paquets listés ne veut
# pas dire qu'aucun redémarrage n'est requis.
JETON_REBOOT = "OUI"

# Nom de paquet Debian/Ubuntu. Les noms viennent du PARSING d'une sortie
# serveur : ils sont traités comme non fiables et validés avant toute
# concaténation dans une commande.
# Le premier caractère est alphanumérique : un nom commençant par « - » serait
# lu par apt-get comme une OPTION, pas comme un paquet.
_NOM_PAQUET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+:-]*$")
# Une version Debian commence par un chiffre et n'emploie que ce sous-ensemble
# dans les sorties `apt-get` qui nous intéressent. La cible complète reste en
# plus passée par `shlex.quote` : validation métier et garde shell se cumulent.
_VERSION_PAQUET_RE = re.compile(r"^[0-9][A-Za-z0-9.+:~\-]*$")

# « 12 packages can be updated. » / « 1 package can be updated. » — forme
# historique.
_RE_TOTAL = re.compile(r"(\d+)\s+packages?\s+can\s+be\s+updated", re.IGNORECASE)
# « 0 updates can be applied immediately. » — forme récente d'`apt-check`,
# apparue avec l'intégration Ubuntu Pro/ESM (constatée en usage réel sur un
# serveur à jour, brique 22). Les deux formes sont tentées : l'historique
# d'abord, celle-ci en repli.
_RE_TOTAL_IMMEDIAT = re.compile(
    r"(\d+)\s+updates?\s+can\s+be\s+applied\s+immediately", re.IGNORECASE
)
# « 4 updates are security updates. » / « 1 update is a security update. »
# (forme historique) ou « 2 of these are security updates. » (forme récente).
_RE_SECURITE = re.compile(
    r"(\d+)\s+(?:updates?|of\s+these)\s+(?:are|is)\b.*?security", re.IGNORECASE
)
# « 71 additional security updates can be applied with ESM Apps. » — DÉLIBÉRÉMENT
# NON comptée dans `securite` : ces paquets ne sont pas actionnables sans
# abonnement Ubuntu Pro, ils n'apparaîtraient même pas dans un
# `apt-get dist-upgrade`. Les compter comme « sécurité, à appliquer » serait
# trompeur et l'appli ne gère pas l'abonnement Pro (hors périmètre).
# « Inst <nom> [<actuelle>] (<cible> <origine> [<arch>]) », d'éventuels groupes
# supplémentaires en fin de ligne étant ignorés.
_RE_INST = re.compile(
    r"^Inst\s+(?P<nom>\S+)\s+(?:\[(?P<actuelle>[^\]]*)\]\s+)?\((?P<reste>[^)]*)\)"
)


@dataclass(frozen=True)
class EtatApt:
    """Photo de l'état APT du serveur, telle que lue SANS sudo.

    `total` et `securite` valent **-1** quand l'information est inconnue
    (outil absent, sortie illisible) : zéro voudrait dire « rien à faire », ce
    qui serait un mensonge.
    """

    total: int = -1
    securite: int = -1
    index_epoch: int = 0            # date du dernier apt-get update réussi (0 = inconnue)
    reboot: bool = False            # /var/run/reboot-required présent
    reboot_paquets: tuple[str, ...] = ()
    outil_absent: bool = False      # apt-check indisponible


@dataclass(frozen=True)
class PaquetApt:
    """Un paquet en attente de mise à jour (ligne `Inst` d'une simulation)."""

    nom: str
    version_actuelle: str
    version_cible: str
    depot: str                      # ex. « noble-security »

    @property
    def securite(self) -> bool:
        return "-security" in self.depot


# ============================================================================
#                        COMMANDES DE LECTURE (sans sudo)
# ============================================================================
def build_etat_cmd() -> str:
    """Commande unique d'état : compteurs, fraîcheur de l'index, redémarrage.

    Chaque bloc est précédé d'un marqueur. Le `|| echo INDISPONIBLE` et le
    `true` final garantissent un **code 0 même sur un système sans
    `update-notifier-common`** : c'est le parsing qui décide, pas le code
    retour — sinon l'appli afficherait « erreur SSH » pour une simple absence
    d'outil.

    `LC_ALL=C` sur `apt-check` : ce script traduit son message selon la locale
    du serveur (« 12 paquets peuvent être mis à jour. » en français). Le
    parsing n'attend que l'anglais — sans ce forçage, un serveur en locale
    française retomberait systématiquement sur « inconnu », outil pourtant
    bel et bien installé.

    Le bloc redémarrage écrit un jeton AVANT de lister les paquets : le fichier
    `.pkgs` peut manquer alors qu'un redémarrage est bel et bien requis.
    """
    return (
        "sh -c '"
        f'echo "{MARQUEUR_CHECK}"; '
        f"LC_ALL=C /usr/lib/update-notifier/apt-check --human-readable 2>&1 "
        f"|| echo {JETON_INDISPONIBLE}; "
        f'echo "{MARQUEUR_STAMP}"; '
        "stat -c %Y /var/lib/apt/periodic/update-success-stamp 2>/dev/null "
        "|| stat -c %Y /var/cache/apt/pkgcache.bin 2>/dev/null; "
        f'echo "{MARQUEUR_REBOOT}"; '
        "if test -f /var/run/reboot-required; then "
        f'echo "{JETON_REBOOT}"; '
        "cat /var/run/reboot-required.pkgs 2>/dev/null; fi; "
        "true'"
    )


def build_liste_cmd() -> str:
    """Liste détaillée des mises à jour en attente, sans sudo et sans rien changer.

    `-s` = simulation (aucun droit requis) ; `Debug::NoLocking=1` évite l'échec
    si le timer APT tourne au même moment. On n'utilise PAS `apt list`, dont
    l'interface n'est explicitement pas garantie stable par Debian/Ubuntu.
    """
    return (
        "apt-get -s -o Debug::NoLocking=1 "
        "-o APT::Get::Show-User-Simulation-Note=0 dist-upgrade"
    )


# ============================================================================
#                          COMMANDES SUDO (trois gestes)
# ============================================================================
# Options communes des mises à jour : jamais de question posée à un shell non
# interactif, et surtout `--force-confold` = **ne jamais écraser un fichier de
# configuration modifié à la main**. `--no-remove` est un second filet dur : si
# la résolution d'un dist-upgrade exige une suppression, APT échoue au lieu de
# retirer silencieusement un paquet du serveur.
def _options_apt(action: str, interactif: bool = False) -> str:
    """Options communes, avec frontend Debconf adapté au transport choisi.

    Le mode interactif garde ``-y`` pour les confirmations ordinaires d'APT,
    mais ``readline`` laisse les scripts de paquets poser leurs rares questions
    dans le pseudo-terminal. Le repli sans pty reste strictement non interactif.
    """
    frontend = "readline" if interactif else "noninteractive"
    return (
        f"DEBIAN_FRONTEND={frontend} apt-get -y "
        "-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold "
        f"--no-remove {action}"
    )


def build_update_cmd() -> str:
    """Rafraîchit l'index APT (le seul geste qui touche l'index)."""
    return "sudo apt-get update"


def build_audit_dpkg_cmd() -> str:
    """Contrôle en lecture seule qu'aucun paquet n'est resté à moitié configuré."""
    return "dpkg --audit"


def build_reparation_dpkg_cmd(interactif: bool = False) -> str:
    """Reprend explicitement la configuration des paquets restés incomplets."""
    frontend = "readline" if interactif else "noninteractive"
    return (
        f"sudo DEBIAN_FRONTEND={frontend} dpkg "
        "--force-confdef --force-confold --configure -a"
    )


def build_upgrade_cmd(interactif: bool = False) -> str:
    """Applique toutes les mises à jour en attente."""
    return f"sudo {_options_apt('dist-upgrade', interactif)}"


def valider_noms(noms) -> list[str]:
    """Valide des noms de paquets issus du serveur. ValueError si l'un est douteux.

    Les noms viennent du parsing d'une sortie distante : ils ne sont jamais
    concaténés dans une commande sans être passés par ici. Une injection du
    genre `foo; rm -r /` est rejetée AVANT toute construction de commande.
    """
    propres: list[str] = []
    for nom in noms:
        nom = str(nom).strip()
        if not _NOM_PAQUET_RE.match(nom):
            raise ValueError(f"nom de paquet invalide : {nom!r}")
        propres.append(nom)
    if not propres:
        raise ValueError("aucun paquet à mettre à jour")
    return propres


def build_upgrade_securite_cmd(paquets, interactif: bool = False) -> str:
    """Construit une installation ciblée des versions de sécurité simulées.

    Il ne faut surtout pas ajouter des noms à ``dist-upgrade`` : APT installe
    alors ces paquets *puis effectue quand même la mise à jour globale*. Les
    versions sont épinglées pour qu'un changement d'index entre la simulation et
    le clic ne transforme pas une cible de sécurité en une autre candidate.
    """
    paquets = list(paquets)
    if not paquets:
        raise ValueError("aucun paquet à mettre à jour")

    noms = valider_noms(paquet.nom for paquet in paquets)
    cibles: list[str] = []
    for nom, paquet in zip(noms, paquets):
        if not paquet.securite:
            raise ValueError(f"paquet hors dépôt de sécurité : {nom!r}")
        version = str(paquet.version_cible or "").strip()
        if not _VERSION_PAQUET_RE.fullmatch(version):
            raise ValueError(f"version de paquet invalide : {version!r}")
        cibles.append(shlex.quote(f"{nom}={version}"))
    return f"sudo {_options_apt('install', interactif)} {' '.join(cibles)}"


# ============================================================================
#                                  PARSING
# ============================================================================
def _decouper(sortie: str) -> dict[str, list[str]]:
    """Découpe la sortie composée sur ses marqueurs → {marqueur: lignes}."""
    blocs: dict[str, list[str]] = {
        MARQUEUR_CHECK: [], MARQUEUR_STAMP: [], MARQUEUR_REBOOT: []
    }
    courant = None
    for ligne in (sortie or "").splitlines():
        nu = ligne.strip()
        if nu in blocs:
            courant = nu
            continue
        if courant is not None and nu:
            blocs[courant].append(nu)
    return blocs


def _premier_entier(lignes: list[str]) -> int:
    for ligne in lignes:
        try:
            return int(ligne.strip())
        except ValueError:
            continue
    return 0


def parse_etat(sortie: str) -> EtatApt:
    """Parse la sortie de `build_etat_cmd`. Jamais d'exception, jamais d'erreur.

    Une information illisible reste « inconnue » (-1) : elle ne devient jamais
    « zéro », qui se lirait « tout va bien ».
    """
    blocs = _decouper(sortie)
    check = "\n".join(blocs[MARQUEUR_CHECK])

    if JETON_INDISPONIBLE in check or not check.strip():
        total, securite, outil_absent = -1, -1, True
    else:
        outil_absent = False
        m_total = _RE_TOTAL.search(check) or _RE_TOTAL_IMMEDIAT.search(check)
        m_secu = _RE_SECURITE.search(check)
        total = int(m_total.group(1)) if m_total else -1
        securite = int(m_secu.group(1)) if m_secu else -1
        if total == -1 and securite == -1:
            outil_absent = True     # sortie inattendue : on ne prétend rien savoir

    lignes_reboot = blocs[MARQUEUR_REBOOT]
    reboot = bool(lignes_reboot) and lignes_reboot[0] == JETON_REBOOT
    paquets = tuple(lignes_reboot[1:]) if reboot else ()

    return EtatApt(
        total=total,
        securite=securite,
        index_epoch=_premier_entier(blocs[MARQUEUR_STAMP]),
        reboot=reboot,
        reboot_paquets=paquets,
        outil_absent=outil_absent,
    )


def parse_liste(sortie: str) -> list[PaquetApt]:
    """Extrait les lignes `Inst` d'une simulation `dist-upgrade`. Bruit ignoré."""
    paquets: list[PaquetApt] = []
    for ligne in (sortie or "").splitlines():
        m = _RE_INST.match(ligne.strip())
        if m is None:
            continue
        reste = m.group("reste").split("[")[0].split()
        cible = reste[0] if reste else ""
        origine = reste[1] if len(reste) > 1 else ""
        paquets.append(
            PaquetApt(
                nom=m.group("nom"),
                version_actuelle=(m.group("actuelle") or "").strip(),
                version_cible=cible,
                depot=origine.split("/")[-1],
            )
        )
    return paquets


# ============================================================================
#                          FRAÎCHEUR ET RÉSUMÉ
# ============================================================================
def index_age_heures(etat: EtatApt, maintenant: datetime | None = None) -> float | None:
    """Âge de l'index APT en heures. None si la date est inconnue."""
    if not etat.index_epoch:
        return None
    reference = (maintenant or datetime.now()).timestamp()
    return max(0.0, (reference - etat.index_epoch) / 3600.0)


def index_perime(etat: EtatApt, seuil_heures: float,
                 maintenant: datetime | None = None) -> bool:
    """L'index est-il trop vieux pour qu'on puisse se fier aux compteurs ?

    Date inconnue → **périmé**. On ne peut pas garantir la fraîcheur, donc on ne
    la promet pas : c'est le seul repli honnête (la carte se masque entièrement
    via `apt_check_enabled` sur un serveur qui n'est pas sous APT).
    """
    age = index_age_heures(etat, maintenant)
    return True if age is None else age > seuil_heures


def index_lisible(etat: EtatApt) -> str:
    """Date du dernier index réussi, au format JJ/MM/AAAA HH:MM (ou « inconnue »)."""
    if not etat.index_epoch:
        return "inconnue"
    return datetime.fromtimestamp(etat.index_epoch).strftime("%d/%m/%Y %H:%M")


def resume_court(etat: EtatApt) -> str:
    """Texte de la tuile Santé : « 12 paquets, dont 4 de sécurité », « à jour »…"""
    if etat.outil_absent or etat.total < 0:
        return "inconnu"
    if etat.total == 0:
        return "à jour"
    mot = "paquet" if etat.total == 1 else "paquets"
    texte = f"{etat.total} {mot} à mettre à jour"
    if etat.securite > 0:
        texte += f", dont {etat.securite} de sécurité"
    return texte


def niveau_chip(etat: EtatApt) -> str:
    """Niveau du chip de statut : ok / warning / danger (conventions du socle)."""
    if etat.outil_absent or etat.total < 0:
        return "warning"
    if etat.securite > 0:
        return "danger"
    return "warning" if etat.total > 0 else "ok"
