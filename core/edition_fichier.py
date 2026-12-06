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
4. **validation quand elle existe** : JSON, Docker Compose, sudoers et sshd sont
   contrôlés sur le fichier temporaire. Un outil absent ne bloque jamais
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
    propre = (chemin or "").strip()
    if not propre:
        raise ErreurEdition("Indiquez le chemin du fichier à ouvrir.")
    if propre.startswith("~"):
        raise ErreurEdition(
            "Écrivez le chemin en entier plutôt qu'avec « ~ » : par exemple "
            "/home/votre-compte/stacks/… — avec les droits root, « ~ » désignerait "
            "le dossier de root, donc un autre fichier que celui que vous visez."
        )
    if not propre.startswith("/"):
        raise ErreurEdition(
            "Donnez un chemin ABSOLU (il commence par « / »), par exemple "
            "/opt/stacks/wordpress/uploads.ini — un chemin relatif partirait du "
            "dossier de connexion, qui n'est pas forcément celui que vous croyez."
        )
    if any(caractere in propre for caractere in ("\n", "\r", "\x00")):
        raise ErreurEdition(
            "Un chemin de fichier ne contient ni saut de ligne ni octet nul."
        )
    return posixpath.normpath(propre)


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
    for ligne in lignes:
        cle, _, valeur = ligne.partition("|")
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
