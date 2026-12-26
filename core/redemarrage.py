"""core/redemarrage.py — redémarrage piloté du serveur (brique 44). Pur, sans Qt.

Le geste `sudo reboot` est trivial ; ce module porte ce qui ne l'est pas :

  * la DÉTECTION préalable, en lecture seule et SANS sudo (jamais d'invite
    surprise sur un rafraîchissement automatique) — le disque racine est-il
    chiffré (LUKS) ? si oui, le déverrouillage distant (dropbear-initramfs,
    brique 45) est-il en place côté serveur ?
  * les COMMANDES d'action, une fonction par geste, sans composition libre ;
  * le CHOIX du message d'avertissement affiché par la carte (`avertissement`),
    fonction pure testée séparément de tout texte français (le texte lui-même
    vit dans `modules/sante.py`, à côté du widget qui l'affiche).

Rien ici n'écrit sur le serveur hors `build_reboot_cmd` (qui, lui, EST un
`sudo`, cf. §5 de la brique — CLAUDE.md « Root, sudo, et l'entrée standard »).
Aucune commande interdite : ni `shutdown`/`poweroff` (décision structurante
n°3 de la brique — un reboot revient toujours, une extinction resterait
injoignable), ni `rm -r`, ni les `prune`.

L'orchestration « attente → déverrouillage → reconnexion » et la connexion
transitoire vers dropbear vivent ailleurs (`ui/redemarrage_controleur.py` et
`core/deverrouillage.py` respectivement) : ce module ne fait QUE construire
des commandes et lire leurs sorties.
"""
from __future__ import annotations

import re
import shlex

from core.cles_ssh import parser_authorized_keys

# Id de page à passer à `open_page` pour amener l'utilisateur à la carte
# « Redémarrer le serveur ». La carte vit dans le Tableau de bord, onglet
# Supervision, depuis la fusion de l'ancienne page Santé (22/11/2026) :
# `ui/main_window.py` (`_ALIAS_PAGES`) traduit cet id en page + onglet + carte.
# Sert aussi de source aux événements de l'historique liés au redémarrage,
# pour qu'un clic sur l'un d'eux mène au même endroit.
DESTINATION_REDEMARRAGE = "redemarrage"

# ============================================================================
#                    DÉTECTION (lecture seule, SANS sudo)
# ============================================================================
# La racine est chiffrée si un maillon `crypt` figure dans la chaîne des
# périphériques qui portent « / ». Révision du 27/09/2026 : l'indice
# « /etc/crypttab non vide » a été RETIRÉ — un disque de sauvegarde ouvert au
# démarrage (brique 10 révisée) y a sa ligne sans que la racine soit chiffrée,
# ce qui aurait fait attendre dropbear à la carte Redémarrer et proposé le
# chapitre dropbear à tort. `-s` remonte les PARENTS (sans lui, une racine LVM
# sur LUKS — l'installation chiffrée par défaut d'Ubuntu — ne montrerait que
# `lvm`) ; `findmnt -v` retire le suffixe `[/@]` d'un sous-volume btrfs.
_CHAINE_RACINE = 'lsblk -snlo TYPE "$(findmnt -nvo SOURCE / 2>/dev/null)" 2>/dev/null'

# Condition partagée avec le chapitre dropbear de « Base saine » (brique 45) :
# une seule vérité sur « la racine est-elle chiffrée ? ».
CONDITION_RACINE_CHIFFREE = f"{_CHAINE_RACINE} | grep -qx crypt"


def build_detect_luks_cmd() -> str:
    """Le disque racine est-il chiffré (LUKS) ? — voir `_CHAINE_RACINE`.

    Chemins et comportement exacts À VALIDER sur le vrai serveur (Ubuntu
    26.04) — voir « À valider » de la brique.
    """
    return f"sh -c {shlex.quote(_CHAINE_RACINE)}"


def parse_luks_racine(sortie: str) -> bool:
    """`build_detect_luks_cmd()` → la racine est-elle chiffrée ?

    Vrai si `crypt` apparaît comme type de périphérique dans la sortie de
    `lsblk` (le marqueur CRYPTTAB des anciennes versions reste toléré). Une sortie vide ou illisible
    (ni l'un ni l'autre) rend False, SANS exception : c'est aussi ce que
    produit un disque réellement en clair — impossible de distinguer les deux
    depuis ce seul texte. Le côté prudent pour une détection qui aurait
    carrément ÉCHOUÉ (aucune sortie exploitable, commande en erreur) est de la
    responsabilité de l'appelant (`modules/sante.py`), pas de ce parseur : le
    tableau §4 de la brique traite ce cas comme « LUKS sans dropbear », donc
    plus prudent qu'un simple False — voir la docstring d'`avertissement`.
    """
    if not sortie:
        return False
    if "CRYPTTAB" in sortie:
        return True
    return re.search(r"\bcrypt\b", sortie) is not None


def build_detect_dropbear_cmd() -> str:
    """Le déverrouillage distant (dropbear-initramfs) est-il en place ?

    Le paquet doit être installé ET une clé publique déjà déposée dans
    l'initramfs (sans clé, la connexion échouerait de toute façon — l'auth par
    clé est obligatoire, dropbear-initramfs n'a pas de mot de passe). Les DEUX
    emplacements connus d'`authorized_keys` sont testés : le nom du dossier a
    changé entre versions de dropbear-initramfs (`/etc/dropbear/initramfs/`
    récent, `/etc/dropbear-initramfs/` ancien).

    UN SEUL `sudo`, en tête (`sudo sh -c '...'`) : constaté sur le vrai serveur
    le 17/08/2026, le dossier récent est créé `install -d -m 700` par
    `construire_depot_cle_dropbear` (`modules/installation.py`), donc même un
    `test -s` d'un compte non-root échoue à la traversée du dossier — pas
    seulement à la lecture du fichier. L'appelant (`modules/sante.py`) doit
    passer par `sudo_si_disponible`/`preparer_sudo`, jamais lancer cette
    commande telle quelle : voir la règle des lectures automatiques (CLAUDE.md
    §Root/sudo) — un rafraîchissement silencieux ne doit jamais faire surgir de
    dialogue.

    Après « PRET », le CONTENU des clés publiques suit (`cat`, rien de secret) :
    il sert à vérifier que la clé de CE PC y figure (`cle_locale_autorisee`).
    Sans ce contrôle croisé, un serveur qui porte la clé d'un AUTRE PC passait
    pour « prêt » ici, et l'échec n'apparaissait qu'après le redémarrage, serveur
    bloqué à l'invite LUKS. Le `|| true` garde le code 0 quand un seul des deux
    emplacements existe (cas normal : `cat` râle sur l'autre).

    Une ligne « PORT <n> » (option `-p` de `dropbear.conf`) précède les clés :
    elle permet à l'appli de compléter le profil d'un PC dont la clé est déjà
    autorisée mais qui n'a jamais exécuté l'étape de dépôt (voir
    `chemin_cle_autorisee`).

    `dpkg-query -f=.` écrit un point SANS saut de ligne : laissé sur stdout, il
    collait au marqueur (« .PRET ») et la détection échouait toujours sur le
    vrai serveur alors que le code retour valait 0 (constaté le 29/10/2026 — la
    fixture, elle, n'avait pas ce point). D'où le `>/dev/null` : seul le code
    retour de `dpkg-query` compte ici.
    """
    script = (
        "dpkg-query -W -f=. dropbear-initramfs >/dev/null 2>&1 && "
        "{ test -s /etc/dropbear/initramfs/authorized_keys || "
        "test -s /etc/dropbear-initramfs/authorized_keys; } && echo PRET && "
        "{ grep -hoE -- '-p *[0-9]+' /etc/dropbear/initramfs/dropbear.conf "
        "/etc/dropbear-initramfs/dropbear.conf 2>/dev/null "
        "| head -n 1 | sed 's/^-p */PORT /' || true; } && "
        "{ cat /etc/dropbear/initramfs/authorized_keys "
        "/etc/dropbear-initramfs/authorized_keys 2>/dev/null || true; } && "
        # Clés d'HÔTE de dropbear (relecture sécurité du 21/12/2026), préfixées
        # « HOTE » : lues ici, par la connexion SSH normale déjà vérifiée, elles
        # sont épinglées AVANT le premier déverrouillage. Sans cela, la première
        # connexion à l'initramfs acceptait n'importe quelle clé et lui envoyait
        # la passphrase du disque.
        "{ for f in /etc/dropbear/initramfs/dropbear_*_host_key "
        "/etc/dropbear-initramfs/dropbear_*_host_key; do "
        "[ -f \"$f\" ] && dropbearkey -y -f \"$f\" 2>/dev/null "
        "| grep -E '^(ssh-|ecdsa-)' | sed 's/^/HOTE /'; done; true; }"
    )
    return f"sudo sh -c {shlex.quote(script)}"


# Types de clé d'hôte que dropbear sait présenter.
_TYPES_CLE_HOTE = ("ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384",
                   "ecdsa-sha2-nistp521", "ssh-rsa")
_RE_BLOB = re.compile(r"[A-Za-z0-9+/]+={0,2}")


def parse_cles_hote_dropbear(sortie: str) -> list[tuple[str, str]]:
    """Clés d'hôte de dropbear lues par la détection (lignes « HOTE <type> <blob> »).

    Rend une liste de (type, blob base64), sans doublon. Une ligne mal formée
    est ignorée : elle ne doit jamais devenir une clé acceptée.
    """
    cles: list[tuple[str, str]] = []
    for ligne in (sortie or "").splitlines():
        morceaux = ligne.strip().split()
        if len(morceaux) < 3 or morceaux[0] != "HOTE":
            continue
        type_cle, blob = morceaux[1], morceaux[2]
        if type_cle in _TYPES_CLE_HOTE and _RE_BLOB.fullmatch(blob) and (type_cle, blob) not in cles:
            cles.append((type_cle, blob))
    return cles


def parse_dropbear_pret(sortie: str) -> bool:
    """`build_detect_dropbear_cmd()` → déverrouillage distant prêt côté serveur ?

    « PRET » doit être une LIGNE entière : les clés qui suivent portent un
    commentaire libre (« user@machine ») qui pourrait contenir ce mot.
    Les points de tête sont tolérés (`_est_marqueur_pret`).
    """
    return any(_est_marqueur_pret(ligne) for ligne in (sortie or "").splitlines())


def _est_marqueur_pret(ligne: str) -> bool:
    """Ligne « PRET », éventuellement précédée du point de `dpkg-query -f=.`.

    Normalisation défensive : la commande ne laisse plus passer ce point (voir
    `build_detect_dropbear_cmd`), mais une sortie « .PRET » ne doit plus jamais
    se lire comme « pas prêt ».
    """
    return ligne.strip().lstrip(".") == "PRET"


def cle_locale_autorisee(sortie: str, empreinte_locale: str) -> bool:
    """La clé de CE PC figure-t-elle parmi les clés de dropbear sur le serveur ?

    `sortie` est celle de `build_detect_dropbear_cmd()`, `empreinte_locale`
    celle de `core.cles_ssh.empreinte_cle_locale(dropbear_key_path)`. Une
    empreinte locale vide (clé absente du PC, protégée par une phrase de passe,
    illisible) rend False : la connexion de déverrouillage, qui charge cette clé
    sans phrase de passe, échouerait de la même façon — mieux vaut le dire avant
    le redémarrage qu'après.
    """
    if not empreinte_locale:
        return False
    return bool(chemin_cle_autorisee(sortie, {empreinte_locale: "x"}))


def _lignes_de_cles(sortie: str) -> str:
    """Retire de la sortie de détection les lignes qui ne sont pas des clés."""
    return "\n".join(
        ligne for ligne in (sortie or "").splitlines()
        if not _est_marqueur_pret(ligne) and not ligne.strip().startswith(("PORT ", "HOTE "))
    )


def chemin_cle_autorisee(sortie: str, empreintes_locales: dict[str, str]) -> str:
    """Parmi les clés de CE PC, laquelle dropbear autorise-t-il ?

    `empreintes_locales` vient de `core.cles_ssh.empreintes_locales` (empreinte
    → chemin de la clé privée). Rend le CHEMIN de la première clé locale qui
    figure côté serveur, ou "" si aucune. Sert au cas « plusieurs PC » : un PC
    qui arrive après un autre trouve l'étape de dépôt déjà validée (le fichier
    n'est pas vide), son profil n'a donc jamais reçu `dropbear_key_path` — on
    le retrouve ici à partir des clés qu'il possède déjà.
    """
    if not empreintes_locales or not parse_dropbear_pret(sortie):
        return ""
    for cle in parser_authorized_keys(_lignes_de_cles(sortie)):
        if cle.empreinte and cle.empreinte in empreintes_locales:
            return empreintes_locales[cle.empreinte]
    return ""


def parse_dropbear_port(sortie: str) -> int:
    """Port de dropbear lu par la détection (ligne « PORT <n> »), 0 si inconnu."""
    for ligne in (sortie or "").splitlines():
        morceaux = ligne.strip().split()
        if len(morceaux) == 2 and morceaux[0] == "PORT" and morceaux[1].isdigit():
            return int(morceaux[1])
    return 0


# ============================================================================
#                    ACTIONS (une fonction par geste)
# ============================================================================
def build_reboot_cmd() -> str:
    """Redémarrage — et RIEN d'autre.

    Écrit hors Docker (arrêt du système) → `sudo` en tête, comme l'exige
    CLAUDE.md §« Root, sudo, et l'entrée standard ». Jamais de `shutdown` ni
    `poweroff` : un serveur éteint resterait injoignable (décision
    structurante n°3 de la brique) — seul un reboot est proposé.
    """
    return "sudo reboot"


def build_cryptroot_unlock_cmd() -> str:
    """Déverrouillage du disque racine, à lancer DANS la session dropbear.

    Le dropbear de l'initramfs tourne déjà en root (il n'y a pas d'autre
    compte dans l'initramfs, ni de `sudo`) : contrairement à
    `build_reboot_cmd`, cette commande ne porte JAMAIS `sudo`.
    """
    return "cryptroot-unlock"


# ============================================================================
#              AVERTISSEMENT DE LA CARTE (tableau §4 de la brique)
# ============================================================================
# Trois messages possibles ; le texte français lui-même vit dans
# modules/sante.py (à côté du QLabel qui l'affiche) — ce module ne choisit que
# le CAS, comme le reste du projet sépare la donnée pédagogique de la logique.
CAS_CLAIR = "clair"                    # racine non chiffrée : reviendra seul
CAS_PRET = "pret"                      # chiffrée + déverrouillage distant prêt
CAS_SANS_DROPBEAR = "sans_dropbear"    # chiffrée SANS déverrouillage prêt
CAS_CLE_ABSENTE = "cle_absente"        # chiffrée, dropbear prêt, mais pas la clé de CE PC
# Chiffrée, dropbear prêt, clé de CE PC autorisée côté serveur… mais le
# fichier de la clé PRIVÉE n'est plus sur ce PC (seul le `.pub` reste, ou le
# chemin du profil pointe dans le vide) : l'empreinte correspond, pourtant la
# connexion à dropbear échouerait au démarrage. Constaté possible le
# 24/12/2026 : `empreinte_cle_locale` lit le `.pub` en priorité.
CAS_FICHIER_CLE_ABSENT = "fichier_cle_absent"
# Chiffrée, mais la détection dropbear n'a PAS PU tourner : elle a besoin de
# sudo et une lecture automatique ne demande jamais le mot de passe. Cas
# fréquent juste après le lancement de l'appli (mot de passe pas encore saisi).
# Constaté le 29/10/2026 : ce cas était confondu avec CAS_SANS_DROPBEAR, et la
# carte affirmait « pas configuré » sur un serveur où tout était en place.
CAS_NON_VERIFIE = "non_verifie"


def avertissement(luks: bool, dropbear: bool | None, cle_pc: bool = True,
                  fichier_cle: bool = True) -> str:
    """Choisit le cas d'avertissement de la carte « Redémarrer le serveur ».

    Le 4e cas du tableau §4 de la brique — « détection illisible » — n'a pas
    de branche ICI : cette fonction ne reçoit que des booléens déjà résolus.
    C'est à l'APPELANT (`modules/sante.py`) de représenter une détection LUKS
    qui aurait carrément échoué en passant `luks=True` (le côté prudent,
    documenté dans `parse_luks_racine`) : ça retombe naturellement ici sur
    CAS_SANS_DROPBEAR, jamais sur le message rassurant « reviendra seul ». Côté
    dropbear, une détection ratée retombe déjà sur False sans aide (« pas prêt »
    est déjà le côté prudent), donc rien à faire de spécial pour elle.

    `cle_pc` : la clé de CE PC est-elle autorisée côté serveur
    (`cle_locale_autorisee`) ? Ne compte que si dropbear est prêt : c'est le
    cas de plusieurs PC sur un même serveur, où le déverrouillage existe bien
    mais pour un autre poste — le guide « mets-le en place » serait faux, il
    faut seulement ajouter la clé de ce PC.

    `dropbear=None` : la détection n'a pas été lancée faute de droits root
    (mot de passe sudo pas encore saisi). « Je ne sais pas » n'est pas « non » :
    CAS_NON_VERIFIE, qui invite à rafraîchir au lieu d'affirmer une absence.

    `fichier_cle` : le fichier de la clé PRIVÉE configurée existe-t-il sur ce
    PC ? Ne compte que si la clé est autorisée côté serveur (sinon c'est déjà
    CAS_CLE_ABSENTE) : CAS_FICHIER_CLE_ABSENT.
    """
    if not luks:
        return CAS_CLAIR
    if dropbear is None:
        return CAS_NON_VERIFIE
    if not dropbear:
        return CAS_SANS_DROPBEAR
    if not cle_pc:
        return CAS_CLE_ABSENTE
    return CAS_PRET if fichier_cle else CAS_FICHIER_CLE_ABSENT
