"""core/edition_fichier.py — lire et réécrire un fichier texte du serveur (brique 70).

Pur et testable : aucun Qt, aucune connexion ouverte ici. Le module sait
*fabriquer* les deux commandes (lecture, écriture), *lire* la réponse de la
première et *refuser* ce qui n'a rien à faire dans un éditeur de texte ; c'est
`ui/editeur_fichier.py` qui les exécute.

Pourquoi ce module existe : la Console refuse `nano` et `vim` — ces programmes
pilotent l'écran par séquences ANSI qu'un `QPlainTextEdit` ne sait pas rendre
(voir `_PLEIN_ECRAN` dans `modules/console.py`). Le refus est juste, mais sans
alternative il renvoie le débutant vers une session SSH extérieure dès qu'un
`uploads.ini` doit être créé. D'où ce strict nécessaire : un chemin, un contenu.

**Le heredoc vit DANS le `sh -c` lancé par sudo.** C'est la règle de CLAUDE.md
(« sudo -S occupe stdin ») et le patron déjà éprouvé par `core/cles_ssh.py` et
`core.parcours.commande_ecrire_fichier_sudo` : le contenu part en argument,
l'entrée standard reste libre pour le mot de passe.

Conséquence directe, et c'est le plafond : le contenu voyage dans `argv`, donc
`PLAFOND` protège autant la mémoire de l'appli qu'`ARG_MAX` côté serveur. Autre
conséquence, moins visible : la commande contient le fichier, donc un `.env`
édité afficherait ses mots de passe au journal — l'appelant passe un `resume=`
à `run_async` (voir `core/ssh.py`), et c'est le résumé qui est tracé.

Cinq gardes, dans cet ordre :

1. **on ne remplace pas ce qu'on n'a pas lu** — l'empreinte SHA-256 vue à
   l'ouverture est re-vérifiée côté serveur juste avant d'écrire ; un fichier
   modifié entre-temps (par une autre session, par un conteneur) fait échouer
   l'écriture au lieu de l'écraser ;
2. **sauvegarde horodatée systématique** (copie privée vers
   `<fichier>.bak-<ts>`),
   avec rotation des dix versions les plus récentes ;
3. **écriture atomique** : temporaire dans le MÊME dossier puis `mv`, jamais de
   troncature en place — une coupure réseau laisse l'ancien fichier intact ;
4. **validation quand elle existe** : JSON, Docker Compose (et le `.env` d'une
   stack, par son compose voisin), sudoers, sshd et fstab sont contrôlés sur le
   fichier temporaire. Un outil absent ne bloque jamais
   l'écriture ; une configuration refusée demande une décision explicite ;
5. **métadonnées reprises, jamais inventées** : mode, propriétaire, groupe,
   ACL et attributs étendus sont recopiés sur le temporaire après l'écriture ;
   un fichier neuf reprend le propriétaire de son dossier. Sans ça, un
   fichier créé en root est illisible par le conteneur qui tourne en `www-data`
   — exactement le cas `uploads.ini` de WordPress qui a motivé la brique.

Ce module ne refuse aucun CHEMIN : la Console est « zéro friction » (brique 11)
et l'éditeur en est le prolongement. Il avertit (voir `motif_prudence`), il ne
bloque pas.
"""
from __future__ import annotations

import difflib
import hashlib
import os
import posixpath
import re
import shlex
from dataclasses import dataclass

from core.cles_ssh import horodatage  # noqa: F401  (ré-exporté : même horodatage partout)

# Plafond unique, lecture ET écriture. 256 Kio : un fichier de configuration
# n'en approche jamais, et le contenu part en argument de commande (voir
# l'en-tête) — au-delà on toucherait `ARG_MAX` sans prévenir.
PLAFOND = 256 * 1024

# Dix versions d'un fichier de configuration (lui-même borné à 256 Kio) donnent
# un filet utile sans laisser des centaines de `.bak` s'accumuler. La rotation
# ne touche que les noms produits par cet éditeur et n'arrive qu'après un
# remplacement réussi.
MAX_SAUVEGARDES = 10

# Marqueur de fin du heredoc. Un contenu qui le porterait couperait le document
# au milieu : refusé en amont (`build_ecriture_cmd`).
MARQUEUR_EOF = "GS_EDITION_EOF"

# Marqueurs de reconnaissance des deux scripts. Ils servent au mode `--fake`
# (table de `core/fake_fixtures.py`, testée par `re.search`) : le chemin change
# à chaque appel, pas eux.
MARQUEUR_LECTURE = "gs-edition-lecture"
MARQUEUR_ECRITURE = "gs-edition-ecriture"
MARQUEUR_VERIFICATION = "gs-edition-verification"

# Le caractère de remplacement d'un décodage raté (`run()` décode en
# `errors="replace"`) : sa présence dit « ce fichier n'est pas de l'UTF-8 ».
_REMPLACEMENT = "�"


@dataclass(frozen=True)
class ValidateurFichier:
    """Validateur distant applicable à un chemin de configuration."""

    identifiant: str
    nom: str
    test_disponibilite: str
    commande: str


_VALIDATEURS = {
    "json": ValidateurFichier(
        "json",
        "JSON",
        "command -v python3 >/dev/null 2>&1",
        'python3 -m json.tool "$T" >/dev/null',
    ),
    "compose": ValidateurFichier(
        "compose",
        "Docker Compose",
        (
            "command -v docker >/dev/null 2>&1 && "
            "docker compose version >/dev/null 2>&1"
        ),
        'docker compose --project-directory "$D" -f "$T" config --quiet',
    ),
    "sudoers": ValidateurFichier(
        "sudoers",
        "visudo",
        "command -v visudo >/dev/null 2>&1",
        'visudo -cf "$T" >/dev/null',
    ),
    "sshd": ValidateurFichier(
        "sshd",
        "sshd",
        "command -v sshd >/dev/null 2>&1",
        'sshd -t -f "$T"',
    ),
    # Un `.env` de stack change l'interpolation du compose voisin (étiquettes
    # d'image, ports…) : on valide CE compose en lui donnant le `.env` candidat.
    # `--env-file` remplace le `.env` du dossier pour l'interpolation ; les
    # `env_file:` des services, eux, lisent toujours le fichier réel (sans
    # effet sur `config --quiet`).
    "env_compose": ValidateurFichier(
        "env_compose",
        "Docker Compose (avec ce .env)",
        (
            "command -v docker >/dev/null 2>&1 && "
            "docker compose version >/dev/null 2>&1 && "
            '{ [ -f "$D/compose.yaml" ] || [ -f "$D/compose.yml" ] || '
            '[ -f "$D/docker-compose.yaml" ] || [ -f "$D/docker-compose.yml" ]; }'
        ),
        (
            "C=; for N in compose.yaml compose.yml docker-compose.yaml "
            'docker-compose.yml; do if [ -f "$D/$N" ]; then C="$D/$N"; break; fi; '
            'done; docker compose --project-directory "$D" --env-file "$T" '
            '-f "$C" config --quiet'
        ),
    ),
    # Brique 77 : une ligne fausse dans fstab peut bloquer le démarrage (et,
    # sur un serveur distant, l'accès SSH). `findmnt --verify` relit le
    # fichier CANDIDAT — sources introuvables, dossiers absents, types
    # inconnus — avant qu'il ne remplace l'original.
    "fstab": ValidateurFichier(
        "fstab",
        "findmnt --verify",
        "command -v findmnt >/dev/null 2>&1",
        'findmnt --verify --tab-file "$T"',
    ),
}


def validateur_pour(chemin: str) -> ValidateurFichier | None:
    """Retourne le contrôle adapté au nom de fichier, sans sonder le serveur."""
    cible = valider_chemin(chemin).lower()
    nom = posixpath.basename(cible)
    if nom in {"compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml"}:
        return _VALIDATEURS["compose"]
    if cible == "/etc/sudoers" or cible.startswith("/etc/sudoers.d/"):
        return _VALIDATEURS["sudoers"]
    if nom == "sshd_config" or cible.startswith("/etc/ssh/sshd_config.d/"):
        return _VALIDATEURS["sshd"]
    if cible == "/etc/fstab":
        return _VALIDATEURS["fstab"]
    if nom.endswith(".json"):
        return _VALIDATEURS["json"]
    if nom == ".env":
        return _VALIDATEURS["env_compose"]
    return None


# Validateurs qui contrôlent le fichier édité lui-même : un numéro de ligne cité
# dans leur erreur désigne une ligne de l'éditeur. Pour `env_compose`, l'erreur
# porte sur le compose voisin, pas sur le `.env` : on ne s'y fie pas.
_VALIDATEURS_LIGNE_FIABLE = {"json", "compose", "sudoers", "sshd", "fstab"}

# « line 12 » (YAML de Compose, json.tool, sshd, visudo), « ligne 12 » au cas
# où un outil serait traduit.
_MOTIF_LIGNE = re.compile(r"\b(?:line|ligne)\s+(\d+)", re.IGNORECASE)
_MOTIF_CHEMIN = re.compile(r"(?<![\w.])/[\w.@+-]+(?:/[\w.@+-]+)+")


def ligne_erreur(validateur: str, sortie: str) -> int | None:
    """Numéro de ligne (à partir de 1) cité par l'erreur d'un validateur.

    `None` si l'outil n'en cite pas, ou si l'erreur ne porte pas sur le fichier
    édité (voir `_VALIDATEURS_LIGNE_FIABLE`).
    """
    if validateur not in _VALIDATEURS_LIGNE_FIABLE:
        return None
    for texte in (sortie or "").splitlines():
        trouve = _MOTIF_LIGNE.search(texte)
        if not trouve:
            continue
        # Une erreur qui cite un AUTRE fichier (le `.env` voisin d'un compose,
        # un `Include` de sshd) ne désigne pas une ligne de l'éditeur. Les
        # temporaires de l'éditeur, eux, sont bien le texte affiché.
        chemins = [
            c for c in _MOTIF_CHEMIN.findall(texte)
            if ".gs-edition-" not in c and not c.startswith("/tmp/tmp.")
        ]
        if chemins:
            continue
        numero = int(trouve.group(1))
        return numero if numero >= 1 else None
    return None


def nom_validateur(identifiant: str) -> str:
    """Libellé stable destiné à l'interface, ou chaîne vide si inconnu."""
    validateur = _VALIDATEURS.get(identifiant or "")
    return validateur.nom if validateur else ""


class ErreurEdition(Exception):
    """Refus argumenté, à montrer tel quel à l'utilisateur."""


# ============================================================================
#                                  LECTURE
# ============================================================================
# Un SEUL script pour tout savoir : existence, type, taille, empreinte, droits
# d'écriture, contenu. Une seule commande = une seule fixture, et surtout une
# seule interrogation du serveur là où quatre `run_async` en cascade auraient
# multiplié les états intermédiaires de l'interface.
_SCRIPT_LECTURE = r"""
# __MARQUEUR__
F=__FICHIER__
D=__DOSSIER__
if [ -L "$F" ]; then printf 'LIEN|%s\n' "$(readlink -f -- "$F")"; exit 0; fi
__GARDE_RACINE__
__VALIDATEUR__
if [ -d "$F" ]; then printf 'DOSSIER\n'; exit 0; fi
if [ ! -e "$F" ]; then
  if [ -w "$D" ]; then printf 'ABSENT|oui\n'; else printf 'ABSENT|non\n'; fi
  exit 0
fi
if [ ! -r "$F" ]; then printf 'ILLISIBLE\n'; exit 0; fi
T=$(stat -c %s "$F")
if [ "$T" -gt __PLAFOND__ ]; then printf 'TROP_GROS|%s\n' "$T"; exit 0; fi
printf 'TAILLE|%s\n' "$T"
printf 'SHA|%s\n' "$(sha256sum < "$F" | cut -d' ' -f1)"
if [ -w "$F" ]; then printf 'INSCRIPTIBLE|oui\n'; else printf 'INSCRIPTIBLE|non\n'; fi
if [ -w "$D" ]; then printf 'DOSSIER_INSCRIPTIBLE|oui\n'; else printf 'DOSSIER_INSCRIPTIBLE|non\n'; fi
if [ -O "$F" ]; then printf 'PROPRIETAIRE|oui\n'; else printf 'PROPRIETAIRE|non\n'; fi
printf 'LIENS|%s\n' "$(stat -c %h "$F")"
N=0
for B in "$F".bak-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9][0-9][0-9]*; do
  [ -f "$B" ] && [ ! -L "$B" ] || continue
  N=$((N + 1))
  printf 'BAK|%s\n' "$B"
done
printf 'SAUVEGARDES|%s\n' "$N"
printf 'DEBUT\n'
cat -- "$F"
"""


@dataclass(frozen=True)
class LectureFichier:
    """Ce que le serveur a répondu, mis en forme.

    `etat` vaut « ok », « absent », « dossier », « lien », « illisible »,
    « trop_gros » ou « erreur ». Les autres champs n'ont de sens que pour « ok » (et
    `inscriptible` pour « absent » : peut-on créer le fichier dans ce dossier ?).
    """

    etat: str
    contenu: str = ""
    taille: int = 0
    sha: str = ""
    inscriptible: bool = False
    dossier_inscriptible: bool = False
    proprietaire: bool = True
    nb_liens: int = 1
    nb_sauvegardes: int = 0
    # Chemins des copies `.bak-<horodatage>` trouvées à côté du fichier, dans
    # l'ordre du shell (donc du plus ancien au plus récent).
    sauvegardes: tuple[str, ...] = ()
    cible_lien: str = ""
    chemin_reel: str = ""
    validateur: str = ""
    validateur_disponible: bool = False
    binaire: bool = False
    encodage_douteux: bool = False


def valider_chemin(chemin: str) -> str:
    """Chemin absolu, nettoyé de ses espaces. Lève `ErreurEdition` sinon.

    Un chemin relatif serait résolu depuis le dossier de connexion, qui n'est
    pas celui que l'utilisateur a en tête : mieux vaut le dire.

    Le `~` est refusé, et ce n'est pas de la pédanterie : cité pour le shell il
    ne s'étend plus (piège déjà rencontré en brique 59), et non cité il désigne
    le dossier de ROOT dès que la commande passe par `sudo sh -c` — on écrirait
    alors dans un tout autre fichier que celui affiché.
    """
    # Règle unique des emplacements (core/chemins_serveur.py, 22/12/2026),
    # usage FICHIER : le socle sans liste blanche (le chemin est cité par
    # shlex), « .. » résolu. Un fichier du système n'est qu'un avertissement,
    # affiché par l'éditeur lui-même.
    from core import chemins_serveur

    if not chemins_serveur.normaliser(chemin):
        raise ErreurEdition("Indiquez le chemin du fichier à ouvrir.")
    verdict = chemins_serveur.controler(chemin, chemins_serveur.FICHIER)
    if not verdict.accepte:
        raise ErreurEdition(verdict.message)
    return verdict.chemin


def dossier_parent(chemin: str) -> str:
    """Dossier contenant `chemin` (« / » pour un fichier à la racine)."""
    parent = chemin.rsplit("/", 1)[0]
    return parent or "/"


_GARDE_RACINE_LECTURE = r"""R=__RACINE__
RR=$(realpath -e -- "$R" 2>/dev/null) || {
  printf 'RACINE_INACCESSIBLE|%s\n' "$R"
  exit 0
}
if [ -e "$F" ] || [ -L "$F" ]; then
  RF=$(realpath -e -- "$F" 2>/dev/null) || {
    printf 'HORS_RACINE|%s\n' "$F"
    exit 0
  }
else
  RD=$(realpath -e -- "$D" 2>/dev/null) || {
    printf 'RACINE_INACCESSIBLE|%s\n' "$D"
    exit 0
  }
  RF="$RD/${F##*/}"
fi
if [ "$RR" != / ]; then
  case "$RF" in
    "$RR"|"$RR"/*) ;;
    *) printf 'HORS_RACINE|%s\n' "$RF"; exit 0 ;;
  esac
fi
printf 'CHEMIN_REEL|%s\n' "$RF"
F="$RF"
D=${RF%/*}
[ -n "$D" ] || D=/
"""


def build_lecture_cmd(
    chemin: str,
    sudo: bool = False,
    racine_autorisee: str = "",
) -> str:
    """Commande de lecture. `sudo=True` enveloppe le tout en `sudo sh -c '…'`.

    Un seul `sudo`, en tête : `preparer_sudo` ne réécrit que celui-là
    (CLAUDE.md, « Root, sudo, et l'entrée standard »).
    """
    cible = valider_chemin(chemin)
    garde_racine = ""
    if racine_autorisee:
        racine = valider_chemin(racine_autorisee)
        garde_racine = _GARDE_RACINE_LECTURE.replace(
            "__RACINE__", shlex.quote(racine)
        )
    validateur = validateur_pour(cible)
    detection_validateur = ""
    if validateur:
        detection_validateur = (
            f"if {validateur.test_disponibilite}; then\n"
            f"  printf 'VALIDATEUR|{validateur.identifiant}|oui\\n'\n"
            "else\n"
            f"  printf 'VALIDATEUR|{validateur.identifiant}|non\\n'\n"
            "fi"
        )
    script = (
        _SCRIPT_LECTURE.replace("__MARQUEUR__", MARQUEUR_LECTURE)
        .replace("__FICHIER__", shlex.quote(cible))
        .replace("__DOSSIER__", shlex.quote(dossier_parent(cible)))
        .replace("__GARDE_RACINE__", garde_racine)
        .replace("__VALIDATEUR__", detection_validateur)
        .replace("__PLAFOND__", str(PLAFOND))
        .strip()
    )
    return f"sudo sh -c {shlex.quote(script)}" if sudo else script


def analyser_lecture(stdout: str) -> LectureFichier:
    """Lit la réponse de `build_lecture_cmd`.

    L'en-tête s'arrête à la ligne « DEBUT » : tout ce qui suit est le fichier,
    verbatim — y compris une ligne qui ressemblerait à un en-tête. C'est la
    raison du séparateur, plutôt qu'un préfixe par ligne qu'il faudrait retirer.
    """
    texte = stdout or ""
    entete, separateur, contenu = texte.partition("DEBUT\n")
    lignes = [l for l in entete.splitlines() if l.strip()]
    validateur = ""
    validateur_disponible = False
    for ligne in lignes:
        if ligne.startswith("VALIDATEUR|"):
            _, _, valeurs = ligne.partition("|")
            validateur, _, disponible = valeurs.partition("|")
            validateur_disponible = disponible == "oui"
            break
    infos_validateur = {
        "validateur": validateur,
        "validateur_disponible": validateur_disponible,
    }

    for ligne in lignes:
        if ligne == "DOSSIER":
            return LectureFichier(etat="dossier")
        if ligne == "ILLISIBLE":
            return LectureFichier(etat="illisible")
        if ligne.startswith("LIEN|"):
            return LectureFichier(etat="lien", cible_lien=ligne.partition("|")[2])
        if ligne.startswith("HORS_RACINE|"):
            return LectureFichier(
                etat="hors_racine", chemin_reel=ligne.partition("|")[2]
            )
        if ligne.startswith("RACINE_INACCESSIBLE|"):
            return LectureFichier(
                etat="racine_inaccessible", chemin_reel=ligne.partition("|")[2]
            )
        if ligne.startswith("ABSENT|"):
            return LectureFichier(
                etat="absent",
                inscriptible=ligne.endswith("|oui"),
                **infos_validateur,
            )
        if ligne.startswith("TROP_GROS|"):
            return LectureFichier(etat="trop_gros", taille=_entier(ligne.split("|", 1)[1]))

    if not separateur:
        return LectureFichier(etat="erreur")

    champs = {}
    sauvegardes = []
    for ligne in lignes:
        cle, _, valeur = ligne.partition("|")
        if cle == "BAK":
            if valeur:
                sauvegardes.append(valeur)
            continue
        champs[cle] = valeur
    inscriptible = champs.get("INSCRIPTIBLE") == "oui"
    # Repli pour les anciennes fixtures : avant l'ajout de ce champ, un fichier
    # annoncé inscriptible était supposé vivre dans un dossier inscriptible.
    dossier_inscriptible = champs.get("DOSSIER_INSCRIPTIBLE")
    return LectureFichier(
        etat="ok",
        contenu=contenu,
        taille=_entier(champs.get("TAILLE", "0")),
        sha=champs.get("SHA", ""),
        inscriptible=inscriptible,
        dossier_inscriptible=(
            dossier_inscriptible == "oui"
            if dossier_inscriptible is not None
            else inscriptible
        ),
        proprietaire=champs.get("PROPRIETAIRE", "oui") == "oui",
        nb_liens=max(1, _entier(champs.get("LIENS", "1"))),
        nb_sauvegardes=max(0, _entier(champs.get("SAUVEGARDES", "0"))),
        sauvegardes=tuple(sauvegardes),
        chemin_reel=champs.get("CHEMIN_REEL", ""),
        **infos_validateur,
        binaire="\x00" in contenu,
        encodage_douteux=_REMPLACEMENT in contenu,
    )


def _entier(texte: str) -> int:
    try:
        return int((texte or "").strip())
    except ValueError:
        return 0


def normaliser(texte: str) -> tuple[str, bool]:
    """Ramène les fins de ligne à LF. Retourne (texte, « il y avait du CRLF »).

    On édite depuis Windows : un `QPlainTextEdit` rend des `\\n`, mais un
    copier-coller venu d'ailleurs, lui, peut apporter des `\\r`. Un fichier de
    configuration Linux qui en garde produit des pannes déroutantes (une valeur
    lue avec un retour chariot collé au bout).
    """
    if "\r" not in (texte or ""):
        return texte or "", False
    return texte.replace("\r\n", "\n").replace("\r", "\n"), True


# ============================================================================
#                                  ÉCRITURE
# ============================================================================
# Calqué sur `_SCRIPT_ECRITURE` de `core/cles_ssh.py` : mêmes gardes, même
# forme. Les jetons occupent une ligne entière quand ils sont optionnels, pour
# que leur retrait ne laisse pas de ligne vide.
_SCRIPT_ECRITURE = r"""
# __MARQUEUR__
set -e
umask 077
F=__FICHIER__
D=__DOSSIER__
if [ ! -d "$D" ]; then
  printf 'ERREUR|dossier absent : %s\n' "$D" >&2
  exit 4
fi
__GARDE_RACINE__
T=$(mktemp -- "$D/.gs-edition-__TS__-XXXXXXXX") || {
  printf 'ERREUR|temporaire impossible\n' >&2
  exit 8
}
B=
TERMINE=non
nettoyer() {
  rm -f -- "$T"
  if [ "$TERMINE" != oui ] && [ -n "$B" ]; then rm -f -- "$B"; fi
}
trap nettoyer EXIT
trap 'exit 130' HUP INT TERM
TI=$(stat -c %d:%i -- "$T" 2>/dev/null) || {
  printf 'ERREUR|temporaire impossible\n' >&2
  exit 8
}
__GARDE_SHA__
__PREPARER_TEMP__
__CORPS__
__VERIFIER_TEMP__
__VALIDATION__
__DROITS__
__GARDE_RACINE_FINALE__
__GARDE_FINALE__
__VERIFIER_TEMP__
mv "$T" "$F"
TERMINE=oui
__ROTATION__
printf 'SAUVEGARDE|%s\n' "$B"
printf 'ECRIT|%s\n' "$F"
"""

# Garde n°1 : le fichier n'a pas bougé depuis l'ouverture, et on en garde une
# copie. Les deux vont ensemble — la copie n'a de sens que si l'original est
# bien celui qu'on croit.
_GARDE_SHA = """if [ ! -f "$F" ] || [ -L "$F" ]; then
  printf 'CHANGE|fichier disparu ou type modifie\\n' >&2
  exit 3
fi
A=$(sha256sum 2>/dev/null < "$F") || {
  printf 'CHANGE|fichier devenu illisible\\n' >&2
  exit 3
}
A=${A%% *}
if [ "$A" != __SHA__ ]; then
  printf 'CHANGE|%s\\n' "$A" >&2
  exit 3
fi
BASE="$F.bak-__TS__"
I=1
while :; do
  if [ "$I" -eq 1 ]; then B="$BASE"; else B="$BASE-$I"; fi
  # `noclobber` réserve le nom sans fenêtre entre un test et sa création.
  if (set -C; : > "$B") 2>/dev/null; then break; fi
  I=$((I + 1))
  if [ "$I" -gt 999 ]; then
    printf 'ERREUR|sauvegarde impossible : trop de noms occupes\\n' >&2
    exit 5
  fi
done
if ! cat -- "$F" > "$B"; then
  printf 'ERREUR|sauvegarde impossible : %s\n' "$B" >&2
  exit 5
fi
AB=$(sha256sum 2>/dev/null < "$B") || {
  printf 'ERREUR|sauvegarde illisible : %s\\n' "$B" >&2
  exit 5
}
AB=${AB%% *}
if [ "$AB" != __SHA__ ]; then
  printf 'CHANGE|modification pendant la sauvegarde\\n' >&2
  exit 3
fi"""


_GARDE_FINALE_EXISTANT = """if [ ! -f "$F" ] || [ -L "$F" ]; then
  printf 'CHANGE|type modifie avant remplacement\\n' >&2
  exit 3
fi
A=$(sha256sum 2>/dev/null < "$F") || {
  printf 'CHANGE|fichier devenu illisible\\n' >&2
  exit 3
}
A=${A%% *}
if [ "$A" != __SHA__ ]; then
  printf 'CHANGE|modification avant remplacement\\n' >&2
  exit 3
fi"""

_GARDE_FINALE_NEUF = """if [ -e "$F" ] || [ -L "$F" ]; then
  printf 'CHANGE|apparu\\n' >&2
  exit 3
fi"""


_GARDE_RACINE_ECRITURE = r"""R=__RACINE__
if [ -L "$F" ]; then
  printf 'CHANGE|lien symbolique apparu\n' >&2
  exit 3
fi
RR=$(realpath -e -- "$R" 2>/dev/null) || {
  printf 'ERREUR|racine autorisee inaccessible : %s\n' "$R" >&2
  exit 6
}
if [ -e "$F" ] || [ -L "$F" ]; then
  RF=$(realpath -e -- "$F" 2>/dev/null) || {
    printf 'HORS_RACINE|%s\n' "$F" >&2
    exit 7
  }
else
  RD=$(realpath -e -- "$D" 2>/dev/null) || {
    printf 'ERREUR|confinement impossible : %s\n' "$D" >&2
    exit 6
  }
  RF="$RD/${F##*/}"
fi
if [ "$RR" != / ]; then
  case "$RF" in
    "$RR"|"$RR"/*) ;;
    *) printf 'HORS_RACINE|%s\n' "$RF" >&2; exit 7 ;;
  esac
fi
# Après la validation, toutes les opérations utilisent le chemin canonique :
# un dossier symbolique intermédiaire ne peut plus changer la cible en cours de route.
F="$RF"
D=${RF%/*}
[ -n "$D" ] || D=/"""


_PREPARER_TEMP_EXISTANT = r"""if ! cp --reflink=auto -- "$F" "$T"; then
  printf 'ERREUR|temporaire impossible\n' >&2
  exit 8
fi"""


# `mktemp` ferme son descripteur après avoir créé le fichier. Les dossiers de
# configuration sont normalement privés, mais l'éditeur accepte volontairement
# tout chemin absolu : avant chaque utilisation sensible du nom, on refuse donc
# qu'un autre compte ait remplacé le temporaire par un lien ou un autre objet.
_VERIFIER_TEMP = r"""if [ -L "$T" ] || [ ! -f "$T" ] || \
   [ "$(stat -c %d:%i -- "$T" 2>/dev/null)" != "$TI" ]; then
  printf 'ERREUR|temporaire compromis\n' >&2
  exit 8
fi"""


_RESTAURER_METADATA_EXISTANT = r"""if ! cp --attributes-only --preserve=mode,ownership,xattr -- "$F" "$T"; then
  printf 'ERREUR|metadonnees impossibles\n' >&2
  exit 8
fi"""


def _script_validation(identifiant: str, ignorer: bool) -> str:
    """Contrôle `$T`, mais laisse passer si l'exécutable a disparu."""
    if ignorer or not identifiant:
        return ""
    validateur = _VALIDATEURS.get(identifiant)
    if validateur is None:
        raise ErreurEdition(f"Validateur inconnu : {identifiant}.")
    return (
        f"if {validateur.test_disponibilite}; then\n"
        f"  if SORTIE_VALIDATION=$({{ {validateur.commande}; }} 2>&1); then\n"
        f"    printf 'VALIDATION|{validateur.identifiant}|ok\\n'\n"
        "  else\n"
        f"    printf 'VALIDATION|{validateur.identifiant}|echec\\n' >&2\n"
        "    [ -z \"$SORTIE_VALIDATION\" ] || "
        "printf '%s\\n' \"$SORTIE_VALIDATION\" >&2\n"
        "    exit 9\n"
        "  fi\n"
        "else\n"
        f"  printf 'VALIDATION|{validateur.identifiant}|indisponible\\n'\n"
        "fi"
    )


_ROTATION = r"""N=0
for X in "$F".bak-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9][0-9][0-9]*; do
  [ -f "$X" ] && [ ! -L "$X" ] || continue
  N=$((N + 1))
done
A_SUPPRIMER=$((N - __MAX_SAUVEGARDES__))
[ "$A_SUPPRIMER" -gt 0 ] || A_SUPPRIMER=0
SUPPRIMEES=0
if [ "$A_SUPPRIMER" -gt 0 ]; then
  for X in "$F".bak-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9][0-9][0-9]*; do
    [ -f "$X" ] && [ ! -L "$X" ] || continue
    [ "$A_SUPPRIMER" -gt 0 ] || break
    if rm -- "$X"; then
      A_SUPPRIMER=$((A_SUPPRIMER - 1))
      SUPPRIMEES=$((SUPPRIMEES + 1))
    else
      printf 'AVERTISSEMENT|ancienne sauvegarde non supprimée : %s\n' "$X" >&2
      break
    fi
  done
fi
printf 'ROTATION|%s|%s\n' "$SUPPRIMEES" "$A_SUPPRIMER"
"""


def chemin_sauvegarde(chemin: str, ts: str) -> str:
    """Chemin de la copie de sauvegarde, tel qu'affiché à l'utilisateur."""
    return f"{chemin}.bak-{ts}"


@dataclass(frozen=True)
class EcritureFichier:
    """Bilan non sensible renvoyé par le script après une écriture."""

    sauvegarde: str = ""
    sauvegardes_supprimees: int = 0
    sauvegardes_non_supprimees: int = 0
    validateur: str = ""
    validation: str = ""


def analyser_ecriture(stdout: str) -> EcritureFichier:
    """Extrait le chemin de copie et le bilan de rotation de la sortie serveur."""
    sauvegarde = ""
    supprimees = 0
    non_supprimees = 0
    validateur = ""
    validation = ""
    for ligne in (stdout or "").splitlines():
        if ligne.startswith("SAUVEGARDE|"):
            sauvegarde = ligne.partition("|")[2]
        elif ligne.startswith("ROTATION|"):
            _, _, valeurs = ligne.partition("|")
            supprimees_texte, _, non_supprimees_texte = valeurs.partition("|")
            supprimees = max(0, _entier(supprimees_texte))
            non_supprimees = max(0, _entier(non_supprimees_texte))
        elif ligne.startswith("VALIDATION|"):
            _, _, valeurs = ligne.partition("|")
            validateur, _, validation = valeurs.partition("|")
    return EcritureFichier(
        sauvegarde,
        supprimees,
        non_supprimees,
        validateur,
        validation,
    )


def mode_fichier_neuf(chemin: str) -> str:
    """Droits d'un fichier CRÉÉ par l'éditeur : 644, sauf secret probable.

    644 est le bon défaut : un fichier de configuration monté dans un conteneur
    doit être lisible par le compte du conteneur (`www-data`, uid 33), qui n'est
    ni root ni le propriétaire. Un `.env` ou un fichier caché, lui, porte
    typiquement un mot de passe : 600, comme le fait déjà le parcours listmonk.
    """
    nom = chemin.rsplit("/", 1)[-1]
    return "600" if nom.startswith(".") or nom.endswith(".env") else "644"


def contenu_ecrit(contenu: str) -> str:
    """Les octets qui atterriront VRAIMENT dans le fichier.

    Un fichier texte finit par un saut de ligne (le heredoc en pose un de toute
    façon) ; un contenu entièrement vide, lui, donne un fichier vide et non un
    fichier d'une ligne blanche. Cette fonction est la référence commune du
    script d'écriture et de l'empreinte recalculée après coup.
    """
    corps = (contenu or "").rstrip("\n")
    return corps + "\n" if corps else ""


def empreinte(contenu: str) -> str:
    """SHA-256 du contenu tel qu'il sera écrit — même valeur que `sha256sum`.

    Sert à rafraîchir la garde n°1 après un enregistrement réussi, sans relire
    le fichier : on peut enchaîner plusieurs enregistrements.
    """
    return hashlib.sha256(contenu_ecrit(contenu).encode("utf-8")).hexdigest()


def build_ecriture_cmd(
    chemin: str, contenu: str, ts: str, sha_attendu: str = "",
    existait: bool = True, sudo: bool = False, racine_autorisee: str = "",
    validateur: str = "", ignorer_validation: bool = False,
) -> str:
    """Réécrit `chemin` : sauvegarde, temporaire, `mv`. Jamais de troncature.

    `sha_attendu` est l'empreinte lue à l'ouverture ; laissée vide avec
    `existait=False`, elle dit « ce fichier n'existait pas » — le script échoue
    alors si quelqu'un l'a créé entre-temps, ce qui est le comportement voulu.
    """
    cible = valider_chemin(chemin)
    if MARQUEUR_EOF in contenu:
        raise ErreurEdition(
            f"Ce contenu porte le mot « {MARQUEUR_EOF} », qui sert de marqueur de "
            "fin à l'écriture : il couperait le fichier en deux. Renommez-le."
        )
    octets = len(contenu.encode("utf-8"))
    if octets > PLAFOND:
        raise ErreurEdition(
            f"Fichier trop gros pour cet éditeur ({octets // 1024} Kio, plafond "
            f"{PLAFOND // 1024} Kio). Il est fait pour la configuration, pas pour "
            "les données."
        )
    if not ts or "/" in ts or " " in ts:
        raise ErreurEdition("Horodatage invalide.")

    dossier = dossier_parent(cible)
    garde_racine = ""
    if racine_autorisee:
        racine = valider_chemin(racine_autorisee)
        garde_racine = _GARDE_RACINE_ECRITURE.replace(
            "__RACINE__", shlex.quote(racine)
        )
    # Contenu vide : `: > "$T"` plutôt qu'un heredoc, qui écrirait un saut de
    # ligne solitaire là où l'utilisateur a demandé un fichier vide.
    ecrit = contenu_ecrit(contenu)
    if ecrit:
        corps_script = (
            f"cat > \"$T\" <<'{MARQUEUR_EOF}'\n{ecrit}{MARQUEUR_EOF}"
        )
    else:
        corps_script = ': > "$T"'

    if existait:
        garde = _GARDE_SHA.replace("__SHA__", shlex.quote(sha_attendu or ""))
        garde_finale = _GARDE_FINALE_EXISTANT.replace(
            "__SHA__", shlex.quote(sha_attendu or "")
        )
        preparer_temp = _PREPARER_TEMP_EXISTANT
        droits = [_RESTAURER_METADATA_EXISTANT]
    else:
        # Rien à comparer, mais on refuse quand même d'écraser une création
        # concurrente : le fichier ne doit pas exister.
        garde = (
            'if [ -e "$F" ] || [ -L "$F" ]; then\n'
            "  printf 'CHANGE|apparu\\n' >&2\n"
            "  exit 3\n"
            "fi"
        )
        garde_finale = _GARDE_FINALE_NEUF
        preparer_temp = ""
        droits = [f'chmod {mode_fichier_neuf(cible)} "$T"']
        if sudo:
            droits.append('chown --reference="$D" "$T"')

    rotation = (
        _ROTATION.replace("__MAX_SAUVEGARDES__", str(MAX_SAUVEGARDES))
        if existait else ""
    )

    script = (
        _SCRIPT_ECRITURE.replace("__MARQUEUR__", MARQUEUR_ECRITURE)
        .replace("__GARDE_SHA__", garde)
        .replace("__GARDE_RACINE__", garde_racine)
        .replace("__PREPARER_TEMP__", preparer_temp)
        .replace("__CORPS__", corps_script)
        .replace("__VERIFIER_TEMP__", _VERIFIER_TEMP)
        .replace("__VALIDATION__", _script_validation(validateur, ignorer_validation))
        .replace("__DROITS__", "\n".join(droits))
        .replace("__GARDE_RACINE_FINALE__", garde_racine)
        .replace("__GARDE_FINALE__", garde_finale)
        .replace("__ROTATION__", rotation)
        .replace("__FICHIER__", shlex.quote(cible))
        .replace("__DOSSIER__", shlex.quote(dossier))
        .replace("__TS__", ts)
        .strip()
    )
    return f"sudo sh -c {shlex.quote(script)}" if sudo else script


def resume_ecriture(chemin: str, contenu: str) -> str:
    """Ligne de journal qui remplace la commande (elle contient le fichier).

    Voir l'en-tête : sans ce résumé, éditer un `.env` afficherait ses mots de
    passe dans le dock Journal.
    """
    return f"écriture de {chemin} ({len(contenu.encode('utf-8'))} o)"


# ============================================================================
#                       CE QU'ON MONTRE AVANT D'ÉCRIRE
# ============================================================================
def resume_diff(avant: str, apres: str, limite: int = 60) -> str:
    """Les lignes ajoutées/retirées, pour la confirmation.

    Montrer le diff apprend plus qu'afficher la commande : l'utilisateur voit
    ce qu'il change, pas un script shell de vingt lignes.
    """
    lignes = list(
        difflib.unified_diff(
            (avant or "").splitlines(),
            (apres or "").splitlines(),
            lineterm="", n=1,
        )
    )
    # Les trois premières lignes d'un diff unifié sont les en-têtes `---`/`+++`
    # (vides ici, faute de noms de fichiers) : elles n'apprennent rien.
    lignes = [l for l in lignes if not l.startswith(("---", "+++"))]
    if not lignes:
        return "(aucune modification)"
    if len(lignes) > limite:
        reste = len(lignes) - limite
        lignes = lignes[:limite] + [f"… et {reste} ligne(s) de plus"]
    return "\n".join(lignes)


# Fichiers que l'application gère elle-même (blocs à marqueurs) ou dont une
# faute de frappe coûte l'accès au serveur. On AVERTIT — décision du 06/09/2026
# avec Yannis : bloquer enverrait l'utilisateur le faire en SSH sans filet.
_PRUDENCE = (
    ("/etc/shadow", "Ce fichier porte les mots de passe du système. Une erreur de "
                    "syntaxe peut empêcher toute connexion."),
    ("/etc/passwd", "Ce fichier décrit les comptes du système. Une erreur de syntaxe "
                    "peut empêcher toute connexion."),
    ("/etc/sudoers", "Une erreur ici retire les droits root à tout le monde, sans "
                     "moyen de revenir en arrière. `visudo` existe pour ça."),
    ("/etc/fstab", "Une erreur ici peut empêcher le serveur de redémarrer."),
    ("authorized_keys", "C'est la liste des clés qui peuvent se connecter. La page "
                        "Sécurité la modifie avec des garde-fous — préférez-la."),
    ("sshd_config", "C'est la configuration du serveur SSH : une erreur peut fermer "
                    "la porte par laquelle cette application est connectée."),
    ("/etc/hosts", "L'application gère un bloc balisé dans ce fichier (Tableau de "
                   "bord → accès local) : ne touchez pas aux lignes entre les "
                   "marqueurs, elles sont réécrites automatiquement."),
)


def motif_prudence(chemin: str) -> str:
    """Avertissement à afficher pour ce chemin, ou "" s'il n'y a rien à dire.

    N'empêche jamais l'écriture (voir l'en-tête du module).
    """
    cible = (chemin or "").strip()
    base = os.path.basename(cible)
    for motif, texte in _PRUDENCE:
        if motif.startswith("/"):
            if cible == motif:
                return texte
        elif base == motif or base.startswith(motif):
            return texte
    return ""


# ============================================================================
#                     VÉRIFIER SANS ENREGISTRER (bouton « Vérifier »)
# ============================================================================
# Le texte part dans un temporaire de `mktemp` (dossier temporaire du système,
# privé grâce à `umask 077`), le validateur le contrôle, le temporaire est
# effacé. Le fichier du serveur n'est jamais touché : pas de sauvegarde, pas de
# confirmation. `$D` reste le dossier du fichier, pour que Compose résolve ses
# chemins relatifs et son `.env` comme à l'enregistrement.
_SCRIPT_VERIFICATION = r"""
# __MARQUEUR__
umask 077
F=__FICHIER__
D=__DOSSIER__
__GARDE_RACINE__
T=$(mktemp) || {
  printf 'ERREUR|temporaire impossible\n' >&2
  exit 8
}
trap 'rm -f -- "$T"' EXIT
__CORPS__
__VALIDATION__
"""


def build_verification_cmd(
    chemin: str, contenu: str, validateur: str,
    sudo: bool = False, racine_autorisee: str = "",
) -> str:
    """Valide `contenu` comme s'il remplaçait `chemin`, sans rien écrire."""
    cible = valider_chemin(chemin)
    if not validateur:
        raise ErreurEdition("Aucun contrôle n'est prévu pour ce type de fichier.")
    if MARQUEUR_EOF in contenu:
        raise ErreurEdition(
            f"Ce contenu porte le mot « {MARQUEUR_EOF} », qui sert de marqueur de "
            "fin à l'écriture. Renommez-le."
        )
    if len(contenu.encode("utf-8")) > PLAFOND:
        raise ErreurEdition(
            f"Texte trop gros pour cet éditeur (plafond {PLAFOND // 1024} Kio)."
        )
    garde_racine = ""
    if racine_autorisee:
        garde_racine = _GARDE_RACINE_ECRITURE.replace(
            "__RACINE__", shlex.quote(valider_chemin(racine_autorisee))
        )
    ecrit = contenu_ecrit(contenu)
    corps = (
        f"cat > \"$T\" <<'{MARQUEUR_EOF}'\n{ecrit}{MARQUEUR_EOF}"
        if ecrit else ': > "$T"'
    )
    script = (
        _SCRIPT_VERIFICATION.replace("__MARQUEUR__", MARQUEUR_VERIFICATION)
        .replace("__GARDE_RACINE__", garde_racine)
        .replace("__CORPS__", corps)
        .replace("__VALIDATION__", _script_validation(validateur, False))
        .replace("__FICHIER__", shlex.quote(cible))
        .replace("__DOSSIER__", shlex.quote(dossier_parent(cible)))
        .strip()
    )
    return f"sudo sh -c {shlex.quote(script)}" if sudo else script


def resume_verification(chemin: str) -> str:
    """Ligne de journal : la commande contient le texte (secrets d'un `.env`)."""
    return f"vérification de {chemin} (sans enregistrer)"


# ============================================================================
#                     APPLIQUER : REDÉMARRER LA STACK
# ============================================================================
_NOMS_COMPOSE = (
    "compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml",
)


_LABEL_PROJET = "com.docker.compose.project"
_LABEL_FICHIERS = "com.docker.compose.project.config_files"
_LABEL_DOSSIER = "com.docker.compose.project.working_dir"


def build_projet_stack_cmd(chemin: str) -> str:
    """Lecture : sous quel projet Compose tournent les conteneurs de ce dossier ?

    Une stack peut avoir été lancée sous un autre nom que celui de son dossier
    (Portainer range ses stacks dans `/data/compose/12/`, ou un `-p` à la main),
    et avec plusieurs fichiers (`compose.override.yaml`…). Les étiquettes que
    Compose pose sur chaque conteneur le disent : on les relit plutôt que de
    deviner, sinon `up -d` créerait un SECOND projet sur les mêmes dossiers.
    """
    dossier = dossier_parent(valider_chemin(chemin))
    filtre = shlex.quote(f"label={_LABEL_DOSSIER}={dossier}")
    return (
        f"docker ps -a --filter {filtre} --format "
        f"'{{{{.Label \"{_LABEL_PROJET}\"}}}}|{{{{.Label \"{_LABEL_FICHIERS}\"}}}}'"
    )


def analyser_projet_stack(sortie: str) -> tuple[str, str]:
    """(projet, fichiers séparés par des virgules), ou ("", "") si aucun conteneur.

    Lève `ErreurEdition` si le dossier porte plusieurs projets : redémarrer
    l'un ou l'autre au hasard serait pire que ne rien faire.
    """
    couples = []
    for ligne in (sortie or "").splitlines():
        projet, _, fichiers = ligne.strip().partition("|")
        couple = (projet.strip(), fichiers.strip())
        if couple[0] and couple not in couples:
            couples.append(couple)
    if not couples:
        return "", ""
    if len(couples) > 1:
        noms = ", ".join(sorted({p for p, _ in couples}))
        raise ErreurEdition(
            "Les conteneurs de ce dossier appartiennent à plusieurs projets "
            f"Docker Compose ({noms}). Redémarrez celui qui convient depuis la "
            "page Applications ou la Console."
        )
    return couples[0]


def build_redemarrage_stack_cmd(chemin: str, projet: str = "", fichiers: str = "") -> str:
    """`docker compose up -d --wait` pour la stack du fichier édité.

    `up -d` ne recrée que les conteneurs dont la configuration a changé, et
    télécharge l'image si l'étiquette est nouvelle : c'est « appliquer ce que je
    viens d'écrire ». `--wait` fait attendre que les conteneurs tournent (ou
    soient en bonne santé) : un conteneur qui redémarre en boucle fait échouer
    la commande au lieu d'annoncer un faux succès.

    `projet` / `fichiers` viennent de `analyser_projet_stack` : avec eux, la
    commande vise exactement le projet qui tourne (même construction que la
    page Mises à jour). Sans conteneur trouvé, Compose choisit lui-même ses
    fichiers dans le dossier (`compose.yaml` ET `compose.override.yaml`) : pas
    de `-f`, qui écarterait les surcharges.
    """
    dossier = dossier_parent(valider_chemin(chemin))
    if projet and fichiers:
        from core.updates import build_compose_up_cmd

        return build_compose_up_cmd(fichiers, dossier, project_name=projet)
    return (
        f"cd {shlex.quote(dossier)} && "
        "docker compose up -d --wait --wait-timeout 120"
    )


# ============================================================================
#                          VERSIONS PRÉCÉDENTES (.bak)
# ============================================================================
_MOTIF_BAK = re.compile(r"\.bak-(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})(?:-(\d+))?$")


def cle_sauvegarde(chemin_bak: str) -> tuple[str, int]:
    """Clé de tri chronologique d'une copie (horodatage, puis suffixe -2, -3…)."""
    trouve = _MOTIF_BAK.search(chemin_bak or "")
    if not trouve:
        return ("", 0)
    return ("".join(trouve.groups()[:6]), int(trouve.group(7) or 1))


def date_sauvegarde(chemin_bak: str) -> str:
    """« 29/12/2026 à 23:41:07 » d'après le nom de la copie, ou "" si illisible."""
    trouve = _MOTIF_BAK.search(chemin_bak or "")
    if not trouve:
        return ""
    a, m, j, h, mi, se, n = trouve.groups()
    texte = f"{j}/{m}/{a} à {h}:{mi}:{se}"
    return texte + (f" (n° {n})" if n else "")


def sauvegardes_recentes_d_abord(sauvegardes) -> list[str]:
    """Copies triées de la plus récente à la plus ancienne."""
    return sorted(
        (b for b in sauvegardes or () if cle_sauvegarde(b)[0]),
        key=cle_sauvegarde, reverse=True,
    )


# ============================================================================
#              FUSION : LE FICHIER A CHANGÉ PENDANT QU'ON L'ÉDITAIT
# ============================================================================
def _changements(base: list[str], autre: list[str]) -> list[tuple[int, int, list[str]]]:
    """Blocs (début, fin, lignes de remplacement) qui font passer `base` à `autre`."""
    sm = difflib.SequenceMatcher(None, base, autre, autojunk=False)
    return [
        (i1, i2, autre[j1:j2])
        for etiquette, i1, i2, j1, j2 in sm.get_opcodes()
        if etiquette != "equal"
    ]


def fusionner(base: str, mien: str, serveur: str) -> str | None:
    """Reporte « base → mien » sur « serveur ». `None` si les deux se touchent.

    Fusion à trois prudente : deux modifications qui portent sur les mêmes
    lignes, ou sur des lignes voisines, sont un conflit — on préfère demander
    que deviner. Une modification faite à l'identique des deux côtés n'en est
    pas un.
    """
    lignes_base = contenu_ecrit(base).splitlines(keepends=True)
    lignes_miennes = contenu_ecrit(mien).splitlines(keepends=True)
    lignes_serveur = contenu_ecrit(serveur).splitlines(keepends=True)
    a = _changements(lignes_base, lignes_miennes)
    b = _changements(lignes_base, lignes_serveur)
    retenus = list(b)
    for debut, fin, lignes in a:
        if (debut, fin, lignes) in b:
            continue  # même modification des deux côtés
        for debut_b, fin_b, _ in b:
            # Intervalles fermés : des blocs simplement adjacents comptent
            # comme un conflit (l'ordre des lignes insérées serait arbitraire).
            if debut <= fin_b and debut_b <= fin:
                return None
        retenus.append((debut, fin, lignes))
    resultat = list(lignes_base)
    for debut, fin, lignes in sorted(retenus, key=lambda c: (c[0], c[1]), reverse=True):
        resultat[debut:fin] = lignes
    return "".join(resultat)


# ============================================================================
#                 CARACTÈRES PIÈGES (collés depuis une page web)
# ============================================================================
# Invisibles à l'œil, ils cassent une configuration sans message clair : une
# espace insécable dans une indentation YAML, des guillemets typographiques
# autour d'une valeur, un « – » à la place du « - » d'une liste.
#
# Prudence (relecture de la PR 21) : un texte français a le droit d'avoir des
# apostrophes typographiques et des espaces insécables dans ses VALEURS et ses
# commentaires. On ne signale donc ces caractères qu'aux endroits où ils ne
# peuvent pas être voulus : indentation, juste après « : » ou « = », en tête
# ou en fin de valeur, marqueur de liste. Seuls les invisibles sont signalés
# partout.
_INVISIBLES = {
    "\u200b": ("caractère invisible", ""),
    "\u200c": ("caractère invisible", ""),
    "\u200d": ("caractère invisible", ""),
    "\u2060": ("caractère invisible", ""),
    "\ufeff": ("marque d'encodage invisible", ""),
}
_ESPACES = {
    "\u00a0": ("espace insécable", " "),
    "\u202f": ("espace fine insécable", " "),
    "\u2007": ("espace insécable", " "),
}
_GUILLEMETS = {
    "\u2018": ("apostrophe typographique", "'"),
    "\u2019": ("apostrophe typographique", "'"),
    "\u201c": ("guillemet typographique", '"'),
    "\u201d": ("guillemet typographique", '"'),
}
_TIRETS = {
    "\u2013": ("tiret typographique", "-"),
    "\u2014": ("tiret typographique", "-"),
}
_BLANCS = " \t" + "".join(_ESPACES) + "".join(_INVISIBLES)
# Fichiers de texte libre : seuls les invisibles y sont des pièges.
_PROSE = (".md", ".markdown", ".txt", ".rst", ".html", ".htm", ".xml")
# Début d'un bloc littéral YAML (`cle: |`, `- >-`…) : son contenu est du texte
# brut, tabulations comprises.
_DEBUT_BLOC_YAML = re.compile(r"(?:^|[:\-])[ \t]*[|>][-+0-9]*[ \t]*(?:#.*)?$")


@dataclass(frozen=True)
class Piege:
    """Un caractère piège : ligne et colonne comptées à partir de 0."""

    ligne: int
    colonne: int
    longueur: int
    nature: str
    remplacement: str


def _est_yaml(chemin: str) -> bool:
    return (chemin or "").lower().endswith((".yaml", ".yml"))


def _est_env(chemin: str) -> bool:
    nom = posixpath.basename((chemin or "").lower())
    return nom == ".env" or nom.endswith(".env")


def _est_commentaire(ligne: str) -> bool:
    return ligne.lstrip(_BLANCS).startswith(("#", ";"))


def _indentation(ligne: str) -> int:
    return len(ligne) - len(ligne.lstrip(_BLANCS))


def _debuts_de_valeur(ligne: str) -> set[int]:
    """Colonnes où commence une valeur : après « - », après « : » / « = »."""
    debuts = set()
    i = _indentation(ligne)
    if ligne[i:i + 1] in ("-", "\u2013", "\u2014") and ligne[i + 1:i + 2] in tuple(_BLANCS):
        i += 1
        while i < len(ligne) and ligne[i] in _BLANCS:
            i += 1
    debuts.add(i)
    for separateur in (":", "="):
        position = ligne.find(separateur, i)
        if position >= 0:
            j = position + 1
            while j < len(ligne) and ligne[j] in _BLANCS:
                j += 1
            debuts.add(j)
    return debuts


def caracteres_pieges(texte: str, chemin: str = "") -> list[Piege]:
    """Repère les caractères qui cassent une configuration sans se voir.

    Plus : les tabulations en début de ligne d'un YAML (interdites par le
    format, sauf dans un bloc littéral `|` / `>`) et les espaces en fin de
    ligne d'un `.env` (Compose les retire, d'autres programmes les gardent).
    """
    pieges: list[Piege] = []
    yaml = _est_yaml(chemin)
    env = _est_env(chemin)
    prose = (chemin or "").lower().endswith(_PROSE)
    bloc_parent = None  # indentation de la clé qui ouvre un bloc littéral YAML
    for numero, ligne in enumerate((texte or "").split("\n")):
        # Les invisibles d'abord : ils sont des pièges partout.
        for colonne, car in enumerate(ligne):
            if car in _INVISIBLES:
                nature, remplacement = _INVISIBLES[car]
                pieges.append(Piege(numero, colonne, 1, nature, remplacement))
        if prose:
            continue
        indentation = _indentation(ligne)
        if yaml and bloc_parent is not None:
            if not ligne.strip(_BLANCS) or indentation > bloc_parent:
                continue  # contenu du bloc littéral : texte brut, on n'y touche pas
            bloc_parent = None
        if _est_commentaire(ligne):
            continue
        if yaml and _DEBUT_BLOC_YAML.search(ligne.split(" #")[0].rstrip()):
            bloc_parent = indentation

        debuts = _debuts_de_valeur(ligne)
        fin = len(ligne.rstrip(_BLANCS)) - 1
        ouvre_guillemet = any(ligne[d:d + 1] in _GUILLEMETS for d in debuts)
        for colonne, car in enumerate(ligne):
            if car in _ESPACES:
                avant = ligne[colonne - 1] if colonne else ""
                if colonne < indentation or avant in (":", "=", ",", "-"):
                    nature, remplacement = _ESPACES[car]
                    pieges.append(Piege(numero, colonne, 1, nature, remplacement))
            elif car in _GUILLEMETS:
                if colonne in debuts or (ouvre_guillemet and colonne == fin):
                    nature, remplacement = _GUILLEMETS[car]
                    pieges.append(Piege(numero, colonne, 1, nature, remplacement))
            elif car in _TIRETS:
                # Marqueur de liste, ou option collée à un mot (« –force »).
                suivant = ligne[colonne + 1:colonne + 2]
                avant = ligne[colonne - 1] if colonne else " "
                if colonne == indentation or (avant in _BLANCS and suivant.isalpha()):
                    nature, remplacement = _TIRETS[car]
                    pieges.append(Piege(numero, colonne, 1, nature, remplacement))
        if yaml:
            tabs = len(ligne) - len(ligne.lstrip("\t"))
            if tabs:
                pieges.append(Piege(
                    numero, 0, tabs, "tabulation en début de ligne (interdite en YAML)",
                    "  " * tabs,
                ))
        if env:
            fin_texte = len(ligne.rstrip(" \t"))
            if fin_texte < len(ligne) and ligne.strip():
                pieges.append(Piege(
                    numero, fin_texte, len(ligne) - fin_texte,
                    "espace en fin de ligne (gardée par certains programmes)", "",
                ))
    return pieges


def corriger_pieges(texte: str, chemin: str = "") -> str:
    """Remplace exactement ce que `caracteres_pieges` signale, rien d'autre."""
    lignes = (texte or "").split("\n")
    # De la fin vers le début de chaque ligne, pour que les colonnes restent
    # justes ; un piège qui en recouvre un autre déjà traité est sauté.
    limite = {}
    for piege in sorted(
        caracteres_pieges(texte, chemin),
        key=lambda p: (p.ligne, p.colonne), reverse=True,
    ):
        if piege.colonne + piege.longueur > limite.get(piege.ligne, 10**9):
            continue
        limite[piege.ligne] = piege.colonne
        ligne = lignes[piege.ligne]
        lignes[piege.ligne] = (
            ligne[:piege.colonne] + piege.remplacement
            + ligne[piege.colonne + piege.longueur:]
        )
    return "\n".join(lignes)


def resume_pieges(pieges: list[Piege], limite: int = 4) -> str:
    """« 2 espaces insécables (lignes 3, 8), 1 guillemet typographique (ligne 5) »."""
    par_nature: dict[str, list[int]] = {}
    for piege in pieges:
        par_nature.setdefault(piege.nature, [])
        if piege.ligne + 1 not in par_nature[piege.nature]:
            par_nature[piege.nature].append(piege.ligne + 1)
    morceaux = []
    for nature, lignes in par_nature.items():
        nombre = sum(1 for p in pieges if p.nature == nature)
        numeros = ", ".join(str(n) for n in lignes[:limite])
        if len(lignes) > limite:
            numeros += "…"
        mot = "ligne" if len(lignes) == 1 else "lignes"
        morceaux.append(f"{nombre} × {nature} ({mot} {numeros})")
    return " ; ".join(morceaux)
