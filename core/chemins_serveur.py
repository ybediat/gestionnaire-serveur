"""Règle unique des emplacements sur un serveur (22/12/2026).

Avant ce module, neuf fonctions contrôlaient un chemin, chacune à sa façon :
des listes blanches de caractères différentes, deux listes de dossiers système
qui ne disaient pas la même chose, et des trous (« / » ou `/etc` acceptés
comme dossier des stacks). Ici, une seule règle, en deux temps :

1. un SOCLE commun à tous les usages : chemin Linux absolu, pas de « ~ », pas
   de « \\ », pas de « .. », pas la racine, une seule liste blanche de
   caractères (`A-Z a-z 0-9 . _ / + @ -`), barres de tête ramenées à une
   seule (« //etc » est « /etc » pour Linux, voir `propre`) ;
2. des contraintes propres à l'USAGE (dossier des stacks, point de montage,
   dossier du second serveur…), décrites dans la table `_REGLES`.

Les anciennes fonctions (`montages.valider_point_montage`,
`backup_distant.normaliser_dossier_distant`, etc.) restent, mais ne sont plus
que des appels à ce module. Le sélecteur de dossiers du serveur
(`ui/selecteur_dossier_serveur.py`) s'en sert aussi pour griser les dossiers
interdits : qu'on tape le chemin ou qu'on le choisisse, la règle est la même.

Sans Qt et sans réseau : testé par `tests/test_chemins_serveur.py`.
"""
from __future__ import annotations

import posixpath
import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable

# ============================================================================
#                                 USAGES
# ============================================================================
STACKS = "stacks"                    # dossier des applications (Réglages)
SAUVEGARDES = "sauvegardes"          # dossier des sauvegardes (Réglages)
DONNEES = "donnees"                  # racine des données volumineuses (Installation)
POINT_MONTAGE = "point_montage"      # où un disque apparaîtra (Stockage → Disques)
RECEPTION_SECOND = "reception_second"  # réception des copies sur le second serveur
COFFRE_SECOND = "coffre_second"      # coffre Restic sur le second serveur
PILE = "pile"                        # dossier d'une stack (compose et .env), lu seulement
FICHIER = "fichier"                  # fichier à ouvrir dans l'éditeur

USAGES = (STACKS, SAUVEGARDES, DONNEES, POINT_MONTAGE, RECEPTION_SECOND,
          COFFRE_SECOND, PILE, FICHIER)

# Niveaux d'un verdict.
OK = "ok"
AVERTIR = "avertir"
REFUSER = "refuser"

# ============================================================================
#                          LISTES COMMUNES (une seule fois)
# ============================================================================
# Caractères admis dans un chemin. Ces chemins finissent dans des commandes
# `sudo sh -c`, des Compose et des scripts de cron : une liste blanche courte
# évite d'avoir à raisonner sur chaque citation. Le fichier d'état du serveur
# (core/etat_serveur.py) lit les chemins avec la même liste.
CARACTERES_ADMIS = "A-Za-z0-9._/+@-"
RE_CHEMIN = re.compile(rf"/[{CARACTERES_ADMIS}]*")
LONGUEUR_MAX = 512

# Arborescences du système : on n'y crée pas de dossier d'application, on n'y
# monte pas de disque, on n'y reçoit pas de sauvegardes. Les sous-dossiers sont
# refusés aussi (`/etc/opencloud`, `/usr/share/stacks`…). Fusion des deux
# listes qui existaient (copie vers le second serveur, suppression d'un
# stockage).
RACINES_SYSTEME = (
    "/bin", "/boot", "/dev", "/etc", "/lib", "/lib32", "/lib64", "/libx32",
    "/proc", "/root", "/run", "/sbin", "/snap", "/sys", "/tmp", "/usr",
    "/var/cache", "/var/lib", "/var/log", "/var/mail", "/var/spool",
    "/var/tmp", "/var/www", "/lost+found",
)

# Dossiers qui en contiennent d'autres (comptes, disques montés, logiciels) :
# acceptés seulement par leurs SOUS-dossiers quand l'usage le demande.
DOSSIERS_TROP_LARGES = ("/home", "/srv", "/mnt", "/media", "/opt", "/var")

# Points de montage : uniquement sous ces dossiers.
RACINES_POINT_MONTAGE = ("/mnt", "/srv")


@dataclass(frozen=True)
class _Regle:
    """Ce qu'un usage ajoute au socle."""
    liste_blanche: bool = True           # False : l'éditeur cite le chemin lui-même
    systeme: bool = True                 # refuser les arborescences système
    trop_larges: tuple[str, ...] = DOSSIERS_TROP_LARGES
    dossier_personnel: bool = False      # refuser /home/<compte> lui-même
    sous_racines: tuple[str, ...] = ()   # obligatoirement SOUS l'un de ces dossiers
    nom_de_stack: bool = False           # le dernier nom doit être un nom de stack
    # Sous-dossiers de /root admis (jamais /root lui-même) : un compte SSH root
    # range souvent ses stacks et ses sauvegardes dans /root/stacks, /root/backups.
    sous_root: bool = False
    # Refuser tout nom commençant par « . » (.ssh, .config…) : le compte
    # restreint deviendrait propriétaire d'un dossier de configuration.
    caches_refuses: bool = False
    # Texte pris tel quel (bords seulement) : pas de NFC ni d'insécables
    # remplacés, car le nom d'un fichier existant doit rester exact.
    texte_exact: bool = False


_REGLES: dict[str, _Regle] = {
    STACKS: _Regle(sous_root=True),
    SAUVEGARDES: _Regle(sous_root=True),
    # Le nom de l'application est ajouté à la racine (/mnt/data → /mnt/data/opencloud) :
    # /mnt ou /srv conviennent donc comme racine, pas /home ni /var.
    DONNEES: _Regle(trop_larges=("/home", "/var")),
    POINT_MONTAGE: _Regle(trop_larges=(), sous_racines=RACINES_POINT_MONTAGE),
    # Le compte restreint devient propriétaire du dossier choisi : un dossier
    # personnel lui donnerait de quoi déposer un .ssh/authorized_keys.
    RECEPTION_SECOND: _Regle(dossier_personnel=True, caches_refuses=True),
    COFFRE_SECOND: _Regle(dossier_personnel=True, caches_refuses=True),
    # Lu seulement (compose et .env envoyés au coffre) : pas de refus système.
    PILE: _Regle(systeme=False, trop_larges=(), nom_de_stack=True),
    # Outil d'utilisateur averti : socle seulement, avertissement dans le système.
    FICHIER: _Regle(liste_blanche=False, systeme=False, trop_larges=(),
                    texte_exact=True),
}

_RE_NOM_STACK = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

# Espaces qu'un copier-coller depuis un document ou une page web apporte.
_ESPACES_SPECIAUX = {"\u00a0": " ", "\u2007": " ", "\u202f": " ", "\u2009": " ",
                     "\ufeff": "", "\u200b": ""}


@dataclass(frozen=True)
class Verdict:
    """Résultat d'un contrôle : `niveau` (ok / avertir / refuser), une phrase
    à afficher telle quelle, et le chemin normalisé (vide si refusé)."""
    niveau: str
    message: str = ""
    chemin: str = ""

    @property
    def accepte(self) -> bool:
        return self.niveau != REFUSER


# ============================================================================
#                                OUTILS
# ============================================================================
def normaliser(texte) -> str:
    """Texte tapé ou collé → chaîne propre : NFC, espaces insécables remplacés,
    espaces de début et de fin retirés. Ne valide rien."""
    brut = unicodedata.normalize("NFC", str(texte or ""))
    for special, remplacement in _ESPACES_SPECIAUX.items():
        brut = brut.replace(special, remplacement)
    return brut.strip()


def propre(chemin: str) -> str:
    """`posixpath.normpath`, plus les barres de tête ramenées à une seule.

    POSIX autorise `normpath` à garder DEUX barres au début (« //etc » reste
    « //etc ») alors que Linux y voit « /etc » : sans cette ligne, « //etc »,
    « //root » ou « // » passaient toutes les interdictions (contre-relecture
    du 22/12/2026)."""
    normal = posixpath.normpath(str(chemin or ""))
    if normal.startswith("//"):
        normal = "/" + normal.lstrip("/")
    return normal


def sous(chemin: str, dossier: str) -> bool:
    """`chemin` est `dossier` ou se trouve dedans (chemins normalisés)."""
    chemin = propre(chemin)
    dossier = propre(dossier)
    if dossier == "/":
        return True
    return chemin == dossier or chemin.startswith(dossier + "/")


def racine_systeme(chemin: str, *, sous_root: bool = False) -> str:
    """Arborescence système qui contient `chemin`, sinon "".

    `sous_root` : un SOUS-dossier de /root n'est pas compté comme système
    (/root lui-même l'est toujours)."""
    net = propre(chemin)
    for racine in RACINES_SYSTEME:
        if sous(net, racine):
            if sous_root and racine == "/root" and net != "/root":
                continue
            return racine
    return ""


# ============================================================================
#                                 SOCLE
# ============================================================================
def _erreur_socle(brut: str, liste_blanche: bool) -> str:
    """Motif de refus commun à tous les usages, ou "" si le chemin passe."""
    if not brut:
        return "Indiquez un emplacement."
    if "\\" in brut or re.match(r"^[A-Za-z]:", brut):
        return ("C'est un chemin Windows : sur le serveur, les chemins s'écrivent "
                "avec des « / », par exemple /srv/sauvegardes.")
    if brut.startswith("~"):
        return ("Écrivez le chemin en entier plutôt qu'avec « ~ » (par exemple "
                "/home/votre-compte/…) : avec les droits root, « ~ » désignerait "
                "le dossier de root.")
    if not brut.startswith("/"):
        return ("Donnez un chemin complet, qui commence par « / » (par exemple "
                "/srv/sauvegardes).")
    if any(unicodedata.category(c) == "Cc" for c in brut):
        return "Le chemin contient un caractère invisible (saut de ligne, tabulation…)."
    if len(brut) > LONGUEUR_MAX:
        return f"Le chemin est trop long ({LONGUEUR_MAX} caractères au plus)."
    # « .. » : refusé partout, sauf dans l'éditeur (liste blanche levée) où le
    # chemin est résolu et affiché tel qu'il sera ouvert.
    if liste_blanche and ".." in brut.split("/"):
        return "« .. » n'est pas accepté dans un chemin."
    if liste_blanche and not RE_CHEMIN.fullmatch(brut):
        if " " in brut:
            return "Pas d'espace dans ce chemin : utilisez « - » ou « _ » à la place."
        return ("Lettres sans accent, chiffres et . _ / + @ - seulement : pas "
                "d'accent, d'espace, de guillemet ni de signe du shell.")
    if propre(brut) == "/":
        return "La racine « / » ne peut pas servir ici : choisissez un dossier."
    return ""


def syntaxe_valide(chemin) -> bool:
    """Le socle seul (liste blanche comprise), sans règle d'usage. Sert à relire
    des chemins déjà enregistrés (fichier d'état du serveur) : la valeur est
    prise telle quelle, sans normalisation, car c'est elle qui sera utilisée."""
    return not _erreur_socle(str(chemin or ""), liste_blanche=True)


def valider_socle(chemin) -> str:
    """Le socle seul, chemin normalisé ou `ValueError` : pour un chemin que
    l'application a construit elle-même (dossier par défaut d'une stack)."""
    brut = normaliser(chemin)
    erreur = _erreur_socle(brut, liste_blanche=True)
    if erreur:
        raise ValueError(erreur)
    return propre(brut)


# ============================================================================
#                              CONTRÔLE COMPLET
# ============================================================================
def controler(chemin, usage: str, *, reserves: Iterable[str] = (),
              stacks_dir: str = "") -> Verdict:
    """Verdict pour `chemin` selon `usage`.

    `reserves` : chemins qu'un point de montage ne doit ni recouvrir ni
    englober (dossier des stacks, racine Docker, disque de sauvegarde…).
    `stacks_dir` : dossier des applications, pour l'avertissement « sauvegardes
    rangées avec les applications ».
    """
    regle = _REGLES.get(usage)
    if regle is None:
        raise ValueError(f"usage inconnu : {usage}")
    brut = (str(chemin or "").strip(" \t\r\n") if regle.texte_exact
            else normaliser(chemin))
    erreur = _erreur_socle(brut, regle.liste_blanche)
    if erreur:
        return Verdict(REFUSER, erreur)
    net = propre(brut)

    if regle.systeme:
        racine = racine_systeme(net, sous_root=regle.sous_root)
        if racine:
            lieu = (f"{net} appartient au système" if net == racine else
                    f"{net} se trouve dans {racine}, qui appartient au système")
            return Verdict(REFUSER, (
                f"{lieu} : choisissez plutôt un dossier sous /srv, /mnt ou /opt."))
    if net in regle.trop_larges:
        return Verdict(REFUSER, (
            f"« {net} » est trop large, il contient déjà d'autres choses : "
            f"choisissez un sous-dossier dédié, par exemple {net}/{_exemple(usage)}."))
    if regle.dossier_personnel and posixpath.dirname(net) == "/home":
        return Verdict(REFUSER, (
            "Un dossier personnel ne peut pas recevoir les sauvegardes : le compte "
            "restreint en deviendrait propriétaire. Choisissez par exemple "
            "/srv/sauvegardes-recues."))
    if regle.caches_refuses and any(nom.startswith(".") for nom in net.split("/")):
        return Verdict(REFUSER, (
            "Pas de dossier caché (nom commençant par « . », comme .ssh) : le compte "
            "restreint en deviendrait propriétaire. Choisissez par exemple "
            "/srv/sauvegardes-recues."))
    if regle.sous_racines and not any(
            net.startswith(r + "/") for r in regle.sous_racines):
        return Verdict(REFUSER, (
            "Choisissez un dossier SOUS /mnt/ ou /srv/ (par exemple /mnt/donnees) : "
            "ailleurs, le disque recouvrirait une partie du système."))
    for reserve in reserves:
        if not reserve:
            continue
        reserve = propre(reserve)
        if sous(net, reserve) or sous(reserve, net):
            return Verdict(REFUSER, (
                f"{net} recouvrirait {reserve}, que l'application ou Docker "
                "utilisent déjà : choisissez un autre dossier."))
    if regle.nom_de_stack and not _RE_NOM_STACK.fullmatch(posixpath.basename(net)):
        return Verdict(REFUSER, (
            f"« {posixpath.basename(net)} » n'est pas un nom de stack valable "
            "(lettres, chiffres, . _ -)."))

    # -- avertissements : le chemin est accepté, mais mérite une phrase.
    if usage == SAUVEGARDES and stacks_dir and sous(net, stacks_dir):
        return Verdict(AVERTIR, (
            "Ce dossier est dans celui des applications : une application supprimée "
            "ou un disque en panne emporterait aussi ses sauvegardes."), net)
    if usage == FICHIER and racine_systeme(net):
        return Verdict(AVERTIR, (
            "Fichier du système : une erreur ici peut empêcher un service, voire le "
            "serveur, de démarrer. Gardez une copie avant d'enregistrer."), net)
    return Verdict(OK, "", net)


def valider(chemin, usage: str, **contexte) -> str:
    """Chemin normalisé, ou `ValueError` avec la phrase de refus."""
    verdict = controler(chemin, usage, **contexte)
    if not verdict.accepte:
        raise ValueError(verdict.message)
    return verdict.chemin


def _exemple(usage: str) -> str:
    """Nom de sous-dossier proposé dans le message « trop large »."""
    return {
        STACKS: "stacks",
        SAUVEGARDES: "sauvegardes",
        DONNEES: "donnees",
        RECEPTION_SECOND: "sauvegardes-recues",
        COFFRE_SECOND: "coffre-hors-site",
    }.get(usage, "dossier")


def point_de_depart(usage: str, stacks_dir: str = "") -> str:
    """Dossier où ouvrir le sélecteur pour cet usage."""
    if usage == PILE and stacks_dir:
        return propre(stacks_dir)
    if usage == STACKS and stacks_dir:
        return posixpath.dirname(propre(stacks_dir)) or "/"
    if usage in (POINT_MONTAGE, DONNEES):
        return "/mnt"
    return "/srv"


_RE_NOM_DOSSIER = re.compile(r"[A-Za-z0-9._+@-]+")


def joindre_sous_dossier(base: str, nom) -> str:
    """`base` + un sous-dossier à créer plus tard (sélecteur de dossiers).

    Un seul nom, sans « / », avec la même liste blanche que les chemins : le
    sélecteur ne crée rien, l'étape qui suit fera le `mkdir -p`. Nom vide =
    `base` elle-même. `ValueError` avec une phrase à afficher sinon.
    """
    nom_net = normaliser(nom)
    if not nom_net:
        return propre(base)
    if "/" in nom_net or "\\" in nom_net:
        raise ValueError("Un seul nom de dossier, sans « / ».")
    if nom_net in (".", ".."):
        raise ValueError("« . » et « .. » ne sont pas des noms de dossier.")
    if not _RE_NOM_DOSSIER.fullmatch(nom_net):
        if " " in nom_net:
            raise ValueError("Pas d'espace dans le nom : utilisez « - » ou « _ ».")
        raise ValueError("Lettres sans accent, chiffres et . _ + @ - seulement.")
    return posixpath.join(propre(base), nom_net)


def raccourcis(config, utilisateur: str = "") -> list[tuple[str, str]]:
    """Raccourcis du sélecteur pour le serveur principal : (libellé, chemin).

    `config` : objet à méthode `get` (profil actif). Un raccourci vide ou en
    double est retiré. Rien n'est lu sur le serveur : un raccourci qui n'existe
    pas encore affiche simplement « n'existe pas (encore) ».
    """
    def lire(cle: str) -> str:
        try:
            return str(config.get(cle) or "")
        except (KeyError, AttributeError):
            return ""

    sauvegardes = ""
    try:
        from core.backup_storage import destination_sauvegarde

        sauvegardes = destination_sauvegarde(config).dir
    except Exception:  # noqa: BLE001 — profil incomplet : raccourci omis
        sauvegardes = lire("backup_dir")
    compte = utilisateur or lire("user")
    personnel = "/root" if compte == "root" else (f"/home/{compte}" if compte else "")
    candidats = [
        ("Applications", lire("stacks_dir")),
        ("Sauvegardes", sauvegardes),
        ("Médiathèque", lire("mediatheque_dir")),
        ("Dossier personnel", personnel),
        ("/srv", "/srv"),
        ("/mnt", "/mnt"),
        ("/opt", "/opt"),
        ("Racine « / »", "/"),
    ]
    vus, resultat = set(), []
    for libelle, chemin in candidats:
        if not chemin or not chemin.startswith("/"):
            continue
        chemin = propre(chemin)
        if chemin in vus:
            continue
        vus.add(chemin)
        resultat.append((libelle, chemin))
    return resultat


def commande_sans_root(commande: str) -> str:
    """La même lecture, avec les droits du compte SSH : le sélecteur de dossiers
    ne demande jamais de mot de passe tout seul (règle « une lecture
    automatique ne demande rien »)."""
    return commande[len("sudo "):] if commande.startswith("sudo ") else commande
