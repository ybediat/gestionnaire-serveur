"""core/cles_ssh.py — clés SSH autorisées : modèle, validation, commandes (brique 33).

Pur et testable : aucun Qt, aucune connexion ouverte ici. Le module sait
*décrire* les clés, *refuser* les gestes dangereux et *fabriquer* les commandes
serveur ; c'est la page Sécurité qui les exécute.

La règle qui commande tout : **ne jamais se verrouiller dehors**. Quatre gardes,
réparties entre ce module et la page :

1. la clé de la session en cours est identifiée et sa révocation refusée
   (`motif_refus_revocation`, re-vérifié dans `retirer`) ;
2. jamais zéro clé — un `authorized_keys` vide, c'est plus aucun accès par clé
   (refusé ici *et* par une garde shell dans le script d'écriture) ;
3. écriture atomique : temporaire dans le même dossier puis `mv`, jamais de
   troncature du fichier en place (`build_ecriture_cmd`) ;
4. sauvegarde horodatée systématique avant toute modification
   (`build_sauvegarde_cmd`), jamais supprimée par l'application.

**Les options de préfixe sont sacrées.** Une clé restreinte par `from="…"` qui
perdrait sa restriction en repassant par l'appli serait une régression de
sécurité invisible : `parser_authorized_keys` conserve la ligne brute telle
quelle et `construire_fichier` la recopie sans la retoucher. C'est le
round-trip, et c'est le test qui compte vraiment dans `tests/test_cles_ssh.py`.

**Écart assumé à la spec de la brique** — l'empreinte SHA256 est calculée
*localement* (`hashlib` sur le blob décodé), pas lue dans la sortie de
`ssh-keygen -lf`. Même valeur, mais l'association ligne ↔ empreinte devient
exacte au lieu d'être positionnelle : une ligne illisible ne décale plus toutes
les suivantes, et la fonction reste testable sans serveur. `ssh-keygen -lf` est
tout de même exécuté, en **contrôle croisé** (`controler_empreintes`) : il dit
ce que le serveur, lui, sait lire — une clé qu'il ignore est une clé qui ne
fonctionnera pas, et l'utilisateur doit le savoir.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import shlex
import subprocess
from dataclasses import dataclass
from datetime import datetime

# ============================================================================
#                        EMPLACEMENTS ET CONSTANTES
# ============================================================================
# Toujours le `~` de l'utilisateur de la connexion : la brique ne gère pas les
# clés d'un autre compte (il faudrait root et deviner les dossiers `home`).
DOSSIER_SSH = "$HOME/.ssh"
FICHIER_CLES = "$HOME/.ssh/authorized_keys"

# Emplacement dédié à dropbear-initramfs (brique 46, sur le modèle de la 33) :
# racine, HORS $HOME — d'où les paramètres `fichier=`/`sudo=` des builders
# ci-dessous, absents à l'origine (brique 33 ne connaissait que `$HOME`).
# Dupliqué depuis `parcours.base_saine.DROPBEAR_AUTHORIZED_KEYS` plutôt
# qu'importé : `core/` ne dépend jamais du contenu pédagogique (même choix
# que `core/redemarrage.py`, qui connaît déjà ce chemin pour sa détection).
# C'est le SEUL chemin géré ici en écriture — celui, et le seul, que
# `construire_depot_cle_dropbear` (modules/installation.py, brique 45) écrit ;
# l'éventuel ancien chemin (`/etc/dropbear-initramfs/`, versions plus
# anciennes) reste hors périmètre, comme pour cette même fonction.
FICHIER_CLES_DROPBEAR = "/etc/dropbear/initramfs/authorized_keys"

# Compte du tunnel PostgreSQL (brique 19) et son fichier de clés (brique 63).
# Dupliqué depuis `parcours.postgresql.COMPTE_TUNNEL` pour la même raison que
# le chemin dropbear juste au-dessus : `core/` ne dépend jamais du contenu
# pédagogique. `tests/test_cles_cibles.py` vérifie que les deux ne divergent
# pas, et `modules/installation.py` importe désormais celui-ci (plus de
# quatrième copie du chemin).
COMPTE_TUNNEL_PG = "pgtunnel"
FICHIER_CLES_TUNNEL = f"/home/{COMPTE_TUNNEL_PG}/.ssh/authorized_keys"

# Options indissociables d'une clé du compte pgtunnel. `restrict` ferme tout,
# puis les deux options suivantes ne rouvrent que le tunnel PostgreSQL local.
# Cette constante vit ici (et est réexportée par `parcours.postgresql`) car la
# page Sécurité administre aussi cette même cible.
OPTIONS_CLE_TUNNEL = 'restrict,port-forwarding,permitopen="127.0.0.1:5432"'

# Marqueur du document ici (heredoc) du script d'écriture. Volontairement long
# et improbable : un contenu qui le porterait casserait le script, donc
# `build_ecriture_cmd` refuse d'écrire dans ce cas.
MARQUEUR_EOF = "GESTIONNAIRE_SERVEUR_CLES_EOF"

# Marqueur de la fixture `--fake` : la clé qui suit cette ligne de commentaire
# est celle qui « sert à la session ». En simulation il n'y a pas de vraie clé
# locale, c'est le seul moyen d'exercer la garde n°1 (voir la brique 33).
MARQUEUR_SESSION = "# gestionnaire-serveur:session"

# Types acceptés. L'ordre compte : les plus longs d'abord, sinon
# `sk-ssh-ed25519@openssh.com` serait coupé sur `ssh-ed25519`.
TYPES_CONNUS: tuple[str, ...] = (
    "sk-ssh-ed25519@openssh.com",
    "sk-ecdsa-sha2-nistp256@openssh.com",
    "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521",
    "ssh-ed25519",
    "ssh-rsa",
    "ssh-dss",
)

# En deçà, une clé RSA est à remplacer (recommandation ANSSI/NIST courante).
RSA_MINIMUM = 3072


class ErreurCles(ValueError):
    """Refus explicite. Le message est déjà rédigé pour l'utilisateur."""


# ============================================================================
#                          CIBLES (brique 63)
# ============================================================================
# Trois fichiers `authorized_keys` vivent sur ce serveur, et la page Sécurité
# doit pouvoir les administrer tous les trois — pas seulement celui du compte
# de connexion. Ce qui les distingue tient en quatre champs ; tout le reste
# (parsing, gardes, sauvegarde, écriture atomique) est rigoureusement commun.
#
# `permettre_vide` porte le raisonnement de la brique : vider le fichier du
# compte de connexion, c'est se verrouiller dehors — interdit ; vider celui du
# tunnel ou du déverrouillage distant, c'est le geste NORMAL du jour où plus
# personne ne doit y accéder — autorisé, et dit à l'écran.
@dataclass(frozen=True)
class CibleCles:
    """Un fichier `authorized_keys` administrable, et ce qu'il implique."""

    identifiant: str          # clé stable (config, tests) — jamais affichée
    libelle: str              # ce que lit l'utilisateur dans le sélecteur
    fichier: str              # chemin distant
    sudo: bool = False        # le fichier est hors $HOME, donc root
    permettre_vide: bool = False   # zéro clé est-il un état légitime ?
    proprietaire: str = ""    # `chown` à refaire après écriture ("user:group")
    apres_ecriture: str = ""  # commande à enchaîner APRÈS l'écriture
    resume: str = ""          # à quoi sert ce fichier, en une phrase
    consequence: str = ""     # ce que perd celui dont la clé est révoquée
    rappel: str = ""          # avertissement permanent sous la liste

    @property
    def compte_de_session(self) -> bool:
        """Vrai si ce fichier est celui de la session d'administration en cours.

        Seule cette cible peut contenir « la clé que tu utilises en ce moment » :
        ailleurs, `empreinte_session` ne matchera jamais (vérifié, pas supposé —
        voir `tests/test_cles_cibles.py`).
        """
        return self.identifiant == "compte"


CIBLE_COMPTE = CibleCles(
    identifiant="compte",
    libelle="Compte SSH (connexion de l'appli)",
    fichier=FICHIER_CLES,
    resume=(
        "Les clés autorisées à ouvrir une session SSH sur ce serveur — dont "
        "celle de cette application."
    ),
    consequence="l'appareil qui la détient ne pourra plus se connecter à ce serveur",
)

CIBLE_TUNNEL = CibleCles(
    identifiant="tunnel",
    libelle=f"Tunnel PostgreSQL (compte {COMPTE_TUNNEL_PG})",
    fichier=FICHIER_CLES_TUNNEL,
    sudo=True,
    permettre_vide=True,
    # `build_ecriture_cmd` écrit un temporaire puis `mv`, en root : le fichier
    # final appartiendrait à root. `sshd` (StrictModes) refuserait alors la clé,
    # et le tunnel tomberait sans message compréhensible.
    proprietaire=f"{COMPTE_TUNNEL_PG}:{COMPTE_TUNNEL_PG}",
    resume=(
        "Les clés autorisées à ouvrir le tunnel SSH vers la base de données — "
        "un poste métier par clé, révocable indépendamment des autres."
    ),
    consequence="le poste qui la détient ne pourra plus joindre la base par le tunnel",
    rappel=(
        "Une révocation vaut pour les NOUVELLES connexions : un tunnel déjà "
        f"ouvert survit jusqu'à sa fermeture. Pour le couper tout de suite, "
        f"c'est à la main : sudo pkill -u {COMPTE_TUNNEL_PG}"
    ),
)

CIBLE_DROPBEAR = CibleCles(
    identifiant="dropbear",
    libelle="Déverrouillage distant (dropbear-initramfs)",
    fichier=FICHIER_CLES_DROPBEAR,
    sudo=True,
    permettre_vide=True,
    # La clé vit dans l'IMAGE DE DÉMARRAGE, pas seulement dans le fichier :
    # sans reconstruction, une clé révoquée reste active au prochain démarrage.
    # Le pire des cas — une sécurité qu'on croit appliquée.
    apres_ecriture="sudo update-initramfs -u",
    resume=(
        "Les clés autorisées à déverrouiller le disque chiffré à distance, au "
        "démarrage du serveur (avant que le système ne soit monté)."
    ),
    consequence=(
        "le PC qui la détient ne pourra plus déverrouiller ce serveur après un "
        "redémarrage chiffré"
    ),
    rappel=(
        "Cette clé vit dans l'image de démarrage : l'application reconstruit "
        "l'initramfs après chaque modification, sans quoi le changement ne "
        "prendrait effet… jamais."
    ),
)

# Ordre du sélecteur : le compte de connexion d'abord (cible par défaut, la
# seule qui ne demande pas root).
CIBLES: tuple[CibleCles, ...] = (CIBLE_COMPTE, CIBLE_TUNNEL, CIBLE_DROPBEAR)


def cible_par_id(identifiant: str) -> CibleCles:
    """Retrouve une cible par son identifiant ; le compte SSH par défaut."""
    for cible in CIBLES:
        if cible.identifiant == identifiant:
            return cible
    return CIBLE_COMPTE


# ============================================================================
#                                  MODÈLE
# ============================================================================
@dataclass(frozen=True)
class CleAutorisee:
    """Une entrée d'`authorized_keys`.

    `ligne` est la ligne brute, seule source de vérité pour la réécriture : tous
    les autres champs n'existent que pour l'affichage et les gardes.
    """

    ligne: str          # la ligne brute, conservée telle quelle
    type_cle: str       # "ssh-ed25519", "ssh-rsa"… ("" si ligne non reconnue)
    empreinte: str      # "SHA256:…" ("" si la ligne n'a pas pu être lue)
    commentaire: str    # souvent "user@machine" — le seul indice d'identité
    options: str = ""   # préfixe éventuel (from="…", command="…", no-pty…)
    taille: int = 0     # bits, pour signaler une RSA trop courte

    @property
    def reconnue(self) -> bool:
        """Vrai si la ligne a pu être lue (donc identifiable par empreinte)."""
        return bool(self.type_cle and self.empreinte)


# ============================================================================
#                          LECTURE DU FORMAT SSH
# ============================================================================
_RE_LIGNE = re.compile(
    r"^(?:(?P<options>\S.*?)\s+)?"
    r"(?P<type>" + "|".join(re.escape(t) for t in TYPES_CONNUS) + r")"
    r"\s+(?P<blob>[A-Za-z0-9+/]+={0,3})"
    r"(?:\s+(?P<commentaire>.*\S))?\s*$"
)

_RE_PRIVEE = re.compile(r"BEGIN [A-Z0-9 ]*PRIVATE KEY")

# Ligne de `ssh-keygen -lf` : « 256 SHA256:xxx yannis@pc-bureau (ED25519) »
_RE_EMPREINTE = re.compile(r"^(\d+)\s+(SHA256:\S+|MD5:\S+)\s+(.*?)\s+\(([A-Za-z0-9@.-]+)\)\s*$")


def _champs_blob(donnees: bytes, maximum: int = 6) -> list[bytes]:
    """Découpe un blob SSH (suite de chaînes préfixées de leur longueur)."""
    champs: list[bytes] = []
    position = 0
    while position + 4 <= len(donnees) and len(champs) < maximum:
        taille = int.from_bytes(donnees[position:position + 4], "big")
        position += 4
        if taille > len(donnees) - position:
            break
        champs.append(donnees[position:position + taille])
        position += taille
    return champs


def _blob_complet(donnees: bytes) -> bool:
    """Vrai si le blob se lit entièrement, sans octet en trop ni en moins.

    C'est ce qui distingue une clé tronquée d'une clé valide : un copier-coller
    coupé décode souvent très bien en base64, et son premier champ annonce
    toujours le bon type — seule la structure trahit la coupure.
    """
    position = 0
    champs = 0
    while position < len(donnees):
        if position + 4 > len(donnees):
            return False
        taille = int.from_bytes(donnees[position:position + 4], "big")
        position += 4
        if taille > len(donnees) - position:
            return False
        position += taille
        champs += 1
        if champs > 16:
            return False
    return champs >= 2


def empreinte_blob(blob_b64: str) -> str:
    """Empreinte « SHA256:… » d'une clé, exactement comme `ssh-keygen -lf`.

    (SHA256 du blob binaire, en base64 sans le remplissage `=`.)
    """
    try:
        brut = base64.b64decode(blob_b64, validate=True)
    except Exception:  # noqa: BLE001 — base64 invalide = clé illisible
        return ""
    if not brut:
        return ""
    digest = hashlib.sha256(brut).digest()
    return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")


def _taille_bits(type_cle: str, blob_b64: str) -> int:
    """Taille en bits, lue dans le blob pour RSA/DSA, déduite du type sinon."""
    if type_cle in ("ssh-ed25519", "sk-ssh-ed25519@openssh.com"):
        return 256
    if type_cle.startswith("ecdsa-sha2-nistp") or type_cle.startswith("sk-ecdsa"):
        chiffres = re.search(r"nistp(\d+)", type_cle)
        return int(chiffres.group(1)) if chiffres else 0
    try:
        brut = base64.b64decode(blob_b64, validate=True)
    except Exception:  # noqa: BLE001
        return 0
    champs = _champs_blob(brut)
    # ssh-rsa : [type, e, n] → taille du module n. ssh-dss : [type, p, …] → p.
    index = 2 if type_cle == "ssh-rsa" else 1
    if len(champs) <= index:
        return 0
    valeur = champs[index].lstrip(b"\x00")
    return len(valeur) * 8 - (8 - valeur[0].bit_length()) if valeur else 0


def _ligne_vers_cle(ligne: str) -> CleAutorisee:
    """Une ligne (déjà nettoyée) → CleAutorisee. Ligne inconnue = gardée intacte."""
    correspondance = _RE_LIGNE.match(ligne)
    if correspondance is None:
        return CleAutorisee(ligne=ligne, type_cle="", empreinte="", commentaire="")
    type_cle = correspondance.group("type")
    blob = correspondance.group("blob")
    return CleAutorisee(
        ligne=ligne,
        type_cle=type_cle,
        empreinte=empreinte_blob(blob),
        commentaire=(correspondance.group("commentaire") or "").strip(),
        options=(correspondance.group("options") or "").strip(),
        taille=_taille_bits(type_cle, blob),
    )


def decouper_ligne(ligne: str) -> tuple[str, str, str, str] | None:
    """(options, type, base64, commentaire) — None si ce n'est pas une clé lisible."""
    correspondance = _RE_LIGNE.match((ligne or "").strip())
    if correspondance is None:
        return None
    return (
        (correspondance.group("options") or "").strip(),
        correspondance.group("type"),
        correspondance.group("blob"),
        (correspondance.group("commentaire") or "").strip(),
    )


# ============================================================================
#                          PARSING / RECONSTRUCTION
# ============================================================================
def parser_authorized_keys(contenu: str) -> list[CleAutorisee]:
    """Lit un `authorized_keys` → liste de clés, dans l'ordre du fichier.

    Lignes vides et commentaires `#` ignorés ; une ligne non reconnue est
    conservée telle quelle (mieux vaut une ligne qu'on n'affiche pas bien qu'une
    ligne qu'on perd).
    """
    cles: list[CleAutorisee] = []
    for brute in (contenu or "").splitlines():
        ligne = brute.strip()
        if not ligne or ligne.startswith("#"):
            continue
        cles.append(_ligne_vers_cle(ligne))
    return cles


def construire_fichier(cles: list[CleAutorisee]) -> str:
    """Reconstruit le fichier : une ligne par clé, ordre stable, saut final.

    Les lignes de commentaire d'origine ne sont pas conservées — c'est aussi
    pour cela que la confirmation montre le fichier complet avant écriture.
    """
    if not cles:
        return ""
    return "\n".join(cle.ligne for cle in cles) + "\n"


def parser_empreintes(sortie: str) -> list[tuple[int, str, str, str]]:
    """Sortie de `ssh-keygen -lf` → [(bits, empreinte, commentaire, type)]."""
    resultats: list[tuple[int, str, str, str]] = []
    for brute in (sortie or "").splitlines():
        correspondance = _RE_EMPREINTE.match(brute.strip())
        if correspondance is None:
            continue
        resultats.append((
            int(correspondance.group(1)),
            correspondance.group(2),
            correspondance.group(3).strip(),
            correspondance.group(4),
        ))
    return resultats


def controler_empreintes(cles: list[CleAutorisee], sortie: str) -> list[str]:
    """Contrôle croisé avec le `ssh-keygen` du serveur → anomalies à afficher.

    Sortie vide (ssh-keygen absent, fichier illisible) → aucune anomalie : on ne
    fabrique pas d'alerte à partir d'une absence d'information.
    """
    vues_serveur = {empreinte for _, empreinte, _, _ in parser_empreintes(sortie)}
    if not vues_serveur:
        return []
    anomalies: list[str] = []
    nôtres = {cle.empreinte for cle in cles if cle.reconnue}
    for cle in cles:
        if not cle.reconnue:
            anomalies.append(
                "Une ligne du fichier n'a pas pu être lue par l'application : "
                "elle est conservée telle quelle, mais ni affichée ni révocable ici."
            )
        elif cle.empreinte not in vues_serveur:
            anomalies.append(
                f"Le serveur ne reconnaît pas la clé « {cle.commentaire or cle.type_cle} » : "
                "elle ne permet probablement pas de se connecter."
            )
    if vues_serveur - nôtres:
        anomalies.append(
            "Le serveur voit une clé que l'application n'a pas su lire — "
            "vérifie le fichier à la main avant toute modification."
        )
    return anomalies


# ============================================================================
#                          VALIDATION D'UNE SAISIE
# ============================================================================
def valider_cle_publique(ligne: str) -> str | None:
    """Valide une clé publique collée. None si valide, sinon le message d'erreur.

    L'erreur la plus fréquente — et de loin la plus grave — est le collage d'une
    clé *privée* : elle est traitée en premier, avant tout le reste.
    """
    texte = (ligne or "").strip()
    if not texte:
        return "Collez la clé publique : le contenu du fichier « .pub », en une seule ligne."
    if _RE_PRIVEE.search(texte):
        return (
            "Vous avez collé votre clé PRIVÉE : elle ne doit jamais quitter ce PC, et rien "
            "n'a été envoyé au serveur. Collez le fichier « .pub » — une seule ligne, "
            "qui commence par « ssh-ed25519 » ou « ssh-rsa »."
        )
    if len(texte.splitlines()) > 1:
        return (
            "Collez une seule ligne. Une clé publique tient sur une ligne ; "
            "plusieurs lignes, c'est en général une clé privée ou un copier-coller "
            "qui a ramené du texte en trop."
        )
    morceaux = texte.split()
    if len(morceaux) < 2:
        return "Ligne incomplète : il manque la partie chiffrée de la clé."
    decoupe = decouper_ligne(texte)
    if decoupe is None:
        connus = ", ".join(TYPES_CONNUS[:6])
        return (
            f"Format non reconnu. Une clé publique s'écrit « type base64 commentaire » ; "
            f"types acceptés : {connus}…"
        )
    _, type_cle, blob, _ = decoupe
    try:
        brut = base64.b64decode(blob, validate=True)
    except Exception:  # noqa: BLE001
        return "La clé semble tronquée : sa partie chiffrée n'est pas lisible."
    if not _blob_complet(brut):
        return "La clé semble tronquée : sa partie chiffrée s'arrête au milieu."
    champs = _champs_blob(brut, maximum=2)
    annonce = champs[0].decode("ascii", "replace")
    if type_cle in ("ssh-ed25519", "sk-ssh-ed25519@openssh.com") and len(champs[1]) != 32:
        return "La clé semble tronquée : sa partie chiffrée n'a pas la bonne taille."
    if annonce != type_cle:
        return (
            f"Clé incohérente : la ligne annonce « {type_cle} » mais contient "
            f"une clé « {annonce} ». Recopie la ligne complète du fichier « .pub »."
        )
    return None


def composer_ligne(ligne: str, commentaire: str) -> str:
    """Réécrit la ligne avec le commentaire donné (options et clé inchangées).

    Le commentaire est obligatoire côté interface : sans lui, personne ne saura
    dans un an quelle clé révoquer.
    """
    decoupe = decouper_ligne(ligne)
    if decoupe is None:
        raise ErreurCles("Cette ligne n'est pas une clé publique lisible.")
    options, type_cle, blob, _ = decoupe
    propre = " ".join((commentaire or "").split())
    if not propre:
        raise ErreurCles(
            "Donne un nom à cette clé (« PC bureau », « portable Yannis ») : "
            "c'est ce qui permettra de la révoquer sans hésiter le jour venu."
        )
    prefixe = f"{options} " if options else ""
    return f"{prefixe}{type_cle} {blob} {propre}"


def composer_ligne_pour_cible(
    ligne: str, commentaire: str, cible: CibleCles,
) -> str:
    """Prépare une nouvelle ligne pour une cible administrée.

    Les clés du compte de tunnel ne doivent jamais dépendre d'un préfixe saisi
    à la main : quelle que soit la ligne publique collée ou générée, elles sont
    limitées à ``127.0.0.1:5432``. Les options éventuellement collées sont
    donc remplacées, plutôt que de risquer une clé plus large ou incohérente.
    Les clés déjà présentes ne passent jamais par cette fonction : elles sont
    conservées exactement telles quelles lors d'une réécriture du fichier.
    """
    composee = composer_ligne(ligne, commentaire)
    if cible.identifiant != "tunnel":
        return composee
    decoupe = decouper_ligne(composee)
    if decoupe is None:  # Défensif : `composer_ligne` a déjà validé ce cas.
        raise ErreurCles("Cette ligne n'est pas une clé publique lisible.")
    _options, type_cle, blob, propre = decoupe
    return f"{OPTIONS_CLE_TUNNEL} {type_cle} {blob} {propre}"


# ============================================================================
#                          GESTES SUR LA LISTE
# ============================================================================
def ajouter(cles: list[CleAutorisee], ligne: str) -> list[CleAutorisee]:
    """Ajoute une clé en fin de liste. Refuse un doublon d'empreinte."""
    erreur = valider_cle_publique(ligne)
    if erreur is not None:
        raise ErreurCles(erreur)
    nouvelle = _ligne_vers_cle(ligne.strip())
    for cle in cles:
        if cle.empreinte and cle.empreinte == nouvelle.empreinte:
            nom = cle.commentaire or "sans nom"
            raise ErreurCles(
                f"Cette clé est déjà autorisée, sous le nom « {nom} ». "
                "Rien à faire."
            )
    return [*cles, nouvelle]


def motif_refus_revocation(
    cles: list[CleAutorisee], cle: CleAutorisee, empreinte_session: str = "",
    permettre_vide: bool = False,
) -> str | None:
    """Motif de refus de révocation, connu **avant** le clic. None si autorisé.

    C'est ce que la page affiche à côté du bouton grisé : un refus expliqué
    d'avance vaut mieux qu'un message d'erreur après coup.

    `permettre_vide=True` (brique 63) lève la seule garde qui n'a de sens que
    pour le compte de connexion : retirer la dernière clé du tunnel ou du
    déverrouillage distant est un geste normal, pas un verrouillage dehors. Le
    défaut ne change pas — la brique 33 se comporte exactement comme avant.
    """
    if not cle.reconnue:
        return (
            "Cette ligne n'a pas pu être lue par l'application : elle est conservée "
            "telle quelle, mais doit être retirée à la main."
        )
    if empreinte_session and cle.empreinte == empreinte_session:
        return "C'est la clé que vous utilisez en ce moment : la retirer couperait votre connexion."
    if len(cles) <= 1 and not permettre_vide:
        return (
            "C'est la dernière clé autorisée : la retirer supprimerait tout accès "
            "par clé à ce serveur."
        )
    return None


def retirer(
    cles: list[CleAutorisee], empreinte: str, empreinte_session: str = "",
    permettre_vide: bool = False,
) -> list[CleAutorisee]:
    """Retire la clé portant cette empreinte. Refus motivé si une garde s'y oppose.

    Les gardes sont re-vérifiées ici et pas seulement dans l'interface : c'est
    la dernière barrière avant la construction du fichier.
    """
    if not empreinte:
        raise ErreurCles("Aucune clé sélectionnée.")
    cible = next((cle for cle in cles if cle.empreinte == empreinte), None)
    if cible is None:
        raise ErreurCles("Aucune clé autorisée ne porte cette empreinte.")
    motif = motif_refus_revocation(cles, cible, empreinte_session, permettre_vide)
    if motif is not None:
        raise ErreurCles(motif)
    return [cle for cle in cles if cle.empreinte != empreinte]


def qualite(cle: CleAutorisee) -> str:
    """Appréciation lisible du type et de la taille. Purement informatif.

    Aucune suppression automatique n'en découle : c'est l'utilisateur qui
    décide, l'appli se contente de dire ce qu'elle voit.
    """
    if cle.type_cle == "ssh-ed25519":
        return "Ed25519 — recommandée"
    if cle.type_cle == "sk-ssh-ed25519@openssh.com":
        return "Ed25519 sur clé matérielle — recommandée"
    if cle.type_cle == "ssh-dss":
        return "DSA — obsolète, à retirer"
    if cle.type_cle == "ssh-rsa":
        if cle.taille >= 4096:
            return f"RSA {cle.taille} — correcte"
        if cle.taille >= RSA_MINIMUM:
            return f"RSA {cle.taille} — acceptable"
        return f"RSA {cle.taille} — trop courte (< {RSA_MINIMUM}), à remplacer"
    if cle.type_cle.startswith("ecdsa-") or cle.type_cle.startswith("sk-ecdsa"):
        return f"ECDSA {cle.taille} — acceptable"
    return "type non reconnu — ligne conservée telle quelle"


def niveau_qualite(cle: CleAutorisee) -> str:
    """Niveau pour la couleur de l'interface : recommande/correct/faible/obsolete."""
    if cle.type_cle in ("ssh-ed25519", "sk-ssh-ed25519@openssh.com"):
        return "recommande"
    if cle.type_cle == "ssh-dss":
        return "obsolete"
    if cle.type_cle == "ssh-rsa":
        return "correct" if cle.taille >= RSA_MINIMUM else "faible"
    if cle.type_cle.startswith("ecdsa-") or cle.type_cle.startswith("sk-ecdsa"):
        return "correct"
    return "inconnu"


# ============================================================================
#                      IDENTIFICATION DE LA CLÉ DE SESSION
# ============================================================================
def cle_privee_chiffree(chemin_prive: str) -> bool:
    """La clé privée est-elle protégée par une phrase de passe ?

    Sert à la connexion (relecture sécurité du 21/12/2026) : une clé protégée
    n'était jamais ouverte par l'appli, faute de lui passer la phrase — on la
    demande désormais une fois par session. False si le fichier est absent ou
    illisible : la connexion dira alors elle-même ce qui ne va pas.
    """
    chemin = (chemin_prive or "").strip()
    if not chemin or not os.path.isfile(chemin):
        return False
    try:
        from cryptography.hazmat.primitives import serialization

        with open(chemin, "rb") as fichier:
            donnees = fichier.read()
        if b"OPENSSH PRIVATE KEY" in donnees:
            serialization.load_ssh_private_key(donnees, password=None)
        else:
            serialization.load_pem_private_key(donnees, password=None)
    except TypeError:
        return True     # « Password was not given but private key is encrypted »
    except Exception:  # noqa: BLE001 — format inconnu : pas notre affaire ici
        return False
    return False


def phrase_cle_correcte(chemin_prive: str, phrase: str) -> bool:
    """La phrase ouvre-t-elle la clé ? Vrai aussi pour une clé NON protégée
    (la phrase est alors ignorée) ou illisible ici : seule une phrase
    réellement fausse rend False, pour la redemander au lieu d'échouer."""
    if not cle_privee_chiffree(chemin_prive):
        return True
    from cryptography.hazmat.primitives import serialization

    try:
        with open(chemin_prive, "rb") as fichier:
            donnees = fichier.read()
        mdp = (phrase or "").encode("utf-8")
        if b"OPENSSH PRIVATE KEY" in donnees:
            serialization.load_ssh_private_key(donnees, password=mdp)
        else:
            serialization.load_pem_private_key(donnees, password=mdp)
    except (ValueError, TypeError):
        return False
    except Exception:  # noqa: BLE001
        return True
    return True


def charger_cle_privee(chemin_prive: str, phrase: str | None = None):
    """Charge la clé privée pour paramiko (`pkey=`), avec des erreurs lisibles.

    Remplace `key_filename=` (25/12/2026) : paramiko essaie alors le fichier
    comme RSA, puis ECDSA, puis Ed25519, et ne garde que la DERNIÈRE erreur.
    Une clé RSA refusée par le serveur ressortait en « Invalid key » : l'appli
    ne savait pas qu'il s'agissait d'un refus, et ne le disait pas.

    Lève `CleLocaleInutilisable` (fichier absent, illisible, phrase fausse).
    """
    import paramiko

    chemin = (chemin_prive or "").strip()
    if not os.path.isfile(os.path.expanduser(chemin)):
        raise CleLocaleInutilisable(
            f"Clé SSH introuvable sur ce PC : {chemin or '(aucun fichier)'}. "
            "Vérifiez son emplacement dans les Réglages."
        )
    try:
        return paramiko.PKey.from_path(
            chemin, phrase.encode("utf-8") if phrase and cle_privee_chiffree(chemin) else None)
    except TypeError as exc:
        raise CleLocaleInutilisable(
            "Clé SSH protégée par une phrase de passe, qui n'a pas été donnée."
        ) from exc
    except Exception as exc:  # noqa: BLE001 — format inconnu, droits, phrase fausse
        raise CleLocaleInutilisable(
            f"Clé SSH illisible sur ce PC ({os.path.basename(chemin)}) : fichier abîmé, "
            "format non pris en charge ou phrase de passe fausse."
        ) from exc


class CleLocaleInutilisable(Exception):
    """La clé privée de ce PC ne peut pas servir : le serveur n'y est pour rien."""


def empreinte_cle_locale(chemin_prive: str) -> str:
    """Empreinte de la clé privée du profil (via son `.pub`, sinon la privée).

    Chaîne vide si le profil se connecte par mot de passe (`key_path` vide), si
    le fichier est absent, ou si la clé est protégée par une phrase de passe :
    dans ces cas il n'y a simplement pas de « clé de cette session » à afficher.
    `SshService` ouvre ses connexions avec `allow_agent=False` et
    `look_for_keys=False` — il n'existe donc aucune clé implicite.
    """
    chemin = (chemin_prive or "").strip()
    if not chemin:
        return ""
    public = chemin + ".pub"
    if os.path.isfile(public):
        try:
            with open(public, "r", encoding="utf-8", errors="replace") as fichier:
                for brute in fichier:
                    ligne = brute.strip()
                    if ligne and not ligne.startswith("#"):
                        return _ligne_vers_cle(ligne).empreinte
        except OSError:
            return ""
    if not os.path.isfile(chemin):
        return ""
    try:
        from cryptography.hazmat.primitives import serialization

        with open(chemin, "rb") as fichier:
            privee = serialization.load_ssh_private_key(fichier.read(), password=None)
        publique = privee.public_key().public_bytes(
            serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
        ).decode("ascii")
    except Exception:  # noqa: BLE001 — clé chiffrée, format exotique, illisible
        return ""
    return _ligne_vers_cle(publique).empreinte


def empreintes_locales(chemins: list[str]) -> dict[str, str]:
    """Empreintes des clés privées que CE PC détient → ``{empreinte: chemin}``.

    Enveloppe tolérante de `empreinte_cle_locale` (brique 66) : un chemin vide,
    un fichier absent ou une clé chiffrée sans `.pub` voisin sont ignorés
    (`empreinte_cle_locale` rend déjà `""` dans ces cas). Alimente la règle
    d'audit « porte de secours » **par le contexte** — jamais une lecture de
    fichier dans une règle.
    """
    trouvees: dict[str, str] = {}
    for brut in chemins or []:
        chemin = (brut or "").strip()
        if not chemin:
            continue
        empreinte = empreinte_cle_locale(chemin)
        if empreinte and empreinte not in trouvees:
            trouvees[empreinte] = chemin
    return trouvees


def cles_privees_des_dossiers(dossiers: list[str]) -> list[str]:
    """Clés privées rangées dans ces dossiers (celles qui ont leur `.pub` voisin).

    Sert à reconnaître une clé de CE PC que le profil ne cite nulle part : une
    paire générée depuis la page Sécurité pour le déverrouillage distant reste
    dans `cles/` sans que `dropbear_key_path` soit mis à jour (constaté le
    29/10/2026). Seul le `.pub` est lu ensuite (`empreinte_cle_locale`) ; un
    dossier absent ou illisible est ignoré. Ordre stable (tri par nom).
    """
    trouvees: list[str] = []
    for dossier in dossiers or []:
        try:
            noms = sorted(os.listdir(dossier))
        except OSError:
            continue
        for nom in noms:
            if nom.endswith(".pub"):
                continue
            chemin = os.path.join(dossier, nom)
            if os.path.isfile(chemin) and os.path.isfile(chemin + ".pub"):
                trouvees.append(chemin)
    return trouvees


def empreinte_session_simulee(contenu: str) -> str:
    """Empreinte de la clé marquée dans la fixture — mode `--fake` uniquement.

    En simulation il n'y a pas de vraie clé locale ; sans ce marqueur, la garde
    n°1 ne serait jamais exercée au démarrage automatique.
    """
    marque = False
    for brute in (contenu or "").splitlines():
        ligne = brute.strip()
        if not ligne:
            continue
        if ligne.startswith("#"):
            marque = marque or ligne == MARQUEUR_SESSION
            continue
        if marque:
            return _ligne_vers_cle(ligne).empreinte
    return ""


# ============================================================================
#                       GÉNÉRATION LOCALE D'UNE PAIRE
# ============================================================================
def _executer_windows_sans_fenetre(arguments: list[str]) -> subprocess.CompletedProcess:
    """Exécute un outil système Windows sans faire apparaître de console."""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(
        arguments,
        capture_output=True,
        text=True,
        # Sortie redirigée = page de codes de la console (« oem », cp850 en
        # France) : sans elle, les messages d'icacls arrivaient mal décodés.
        encoding="oem" if os.name == "nt" else None,
        errors="replace",
        check=False,
        creationflags=creationflags,
    )


_RE_SID = re.compile(r"\bS-1-\d+(?:-\d+)+\b")


def _identite_windows_courante() -> str:
    """Compte du jeton Windows réel, sans se fier à USERNAME, sous forme de SID.

    L'environnement peut désigner le compte de la session alors que le processus
    tourne sous un autre jeton (bac à sable, tâche planifiée, élévation). `whoami`
    donne le principal auquel il faut réellement laisser lire la clé.

    Le SID (`*S-1-5-21-…` pour icacls) plutôt que le nom (relecture bêta lot 4,
    M5) : la sortie de `whoami` est dans la page de codes de la console, mal
    décodée par Python ; un compte « Hélène » devenait un nom inconnu d'icacls.
    Le SID, lui, n'a que des chiffres.
    """
    try:
        resultat = _executer_windows_sans_fenetre(["whoami.exe", "/user", "/fo", "csv", "/nh"])
    except OSError as exc:
        raise ErreurCles(
            "Impossible d'identifier le compte Windows pour protéger la clé privée."
        ) from exc
    trouve = _RE_SID.search(resultat.stdout or "")
    if resultat.returncode != 0 or trouve is None:
        detail = (resultat.stderr or "").strip()
        raise ErreurCles(
            "Impossible d'identifier le compte Windows pour protéger la clé privée"
            + (f" ({detail})" if detail else ".")
        )
    return f"*{trouve.group(0)}"


def verrouiller_permissions_cle_privee(chemin_prive: str) -> None:
    """Réserve la lecture de la clé privée à l'utilisateur courant.

    Sur POSIX, le mode 0600 suffit. Sous Windows, `os.chmod(0o600)` ne retire
    pas les ACL héritées et OpenSSH répond alors « UNPROTECTED PRIVATE KEY
    FILE ». On ajoute d'abord un droit explicite au compte du processus, puis
    on coupe l'héritage en supprimant les anciennes entrées. Cet ordre évite de
    rendre le fichier illisible si la seconde commande échoue.
    """
    if os.name != "nt":
        os.chmod(chemin_prive, 0o600)
        return

    identite = _identite_windows_courante()
    commandes = (
        ["icacls.exe", chemin_prive, "/grant:r", f"{identite}:(F)"],
        ["icacls.exe", chemin_prive, "/inheritance:r"],
    )
    for commande in commandes:
        try:
            resultat = _executer_windows_sans_fenetre(commande)
        except OSError as exc:
            raise ErreurCles(
                "Windows n'a pas pu appliquer les permissions privées à la clé SSH."
            ) from exc
        if resultat.returncode != 0:
            detail = (resultat.stderr or resultat.stdout or "").strip()
            raise ErreurCles(
                "Windows n'a pas pu appliquer les permissions privées à la clé SSH"
                + (f" ({detail})" if detail else ".")
            )


# ------------------------------------------------ dossier des clés de ce PC
# Depuis le 27/12/2026, les NOUVELLES clés créées par l'application vivent
# toutes dans un seul dossier : `~/.ssh/gestionnaire_serveur/` (`~` = dossier
# personnel, `C:\Users\<nom>` sous Windows). Avant, il y en avait deux : le
# parcours d'installation écrivait `~/.ssh/id_gestionnaire`, et la page Sécurité
# comme la clé du tunnel PostgreSQL le dossier `cles/` du programme. Ce dernier
# suit l'exécutable : il partait avec une réinstallation ou une copie du dossier
# du logiciel, et sa protection dépendait de l'endroit où l'exe était posé.
#
# Les clés déjà créées NE SONT PAS déplacées : les profils citent leur chemin
# (connexion, Dropbear, tunnel), et une clé déplacée peut couper l'accès au
# serveur ou le déverrouillage au démarrage. `dossiers_cles_connus()` et
# `cle_deja_presente()` servent à les retrouver et à les réutiliser.
NOM_DOSSIER_CLES = "gestionnaire_serveur"


def dossier_cles_application(personnel: str | None = None) -> str:
    """`~/.ssh/gestionnaire_serveur`, sans le créer (`personnel` : pour les tests)."""
    base = personnel if personnel is not None else os.path.expanduser("~")
    return os.path.join(base, ".ssh", NOM_DOSSIER_CLES)


def dossiers_cles_connus(dossier_donnees: str, personnel: str | None = None) -> list[str]:
    """Tous les dossiers où l'application a pu ranger une clé, le neuf d'abord :
    `~/.ssh/gestionnaire_serveur`, puis `<données>/cles` et `~/.ssh` (versions
    d'avant le 27/12/2026). Sert à reconnaître une clé de ce PC que le profil
    ne cite pas (Dropbear) — jamais à en déplacer une."""
    base = personnel if personnel is not None else os.path.expanduser("~")
    return [
        dossier_cles_application(base),
        os.path.join(dossier_donnees, "cles"),
        os.path.join(base, ".ssh"),
    ]


def cle_deja_presente(nom: str, dossiers: list[str]) -> str:
    """Premier `<dossier>/<nom>` qui existe (clé privée), ou "".

    Le parcours et le tunnel réutilisent leur clé d'un passage à l'autre et
    d'un serveur à l'autre : une clé créée par une ancienne version, à
    l'ancien emplacement, doit être retrouvée plutôt que doublée."""
    for dossier in dossiers or []:
        chemin = os.path.join(dossier, nom)
        if os.path.isfile(chemin):
            return chemin
    return ""


def chemin_cle_libre(dossier: str, nom: str) -> str:
    """`<dossier>/<nom>`, ou `<nom>_2`, `<nom>_3`… si le nom est déjà pris
    (clé privée OU `.pub`). Pour PROPOSER un chemin : une seconde paire (autre
    serveur, autre usage) ne tombe jamais sur la première. L'écrasement, lui,
    reste de toute façon refusé par `generer_paire_ed25519`."""
    candidat = os.path.join(dossier, nom)
    index = 2
    while os.path.exists(candidat) or os.path.exists(candidat + ".pub"):
        candidat = os.path.join(dossier, f"{nom}_{index}")
        index += 1
    return candidat


def _verrouiller_dossier_windows(dossier: str) -> None:
    """Dossier lisible par le seul compte courant ; les fichiers créés dedans
    en héritent (`(OI)(CI)`). Même ordre que pour une clé : le droit explicite
    d'abord, la coupure de l'héritage ensuite."""
    identite = _identite_windows_courante()
    for commande in (
        ["icacls.exe", dossier, "/grant:r", f"{identite}:(OI)(CI)(F)"],
        ["icacls.exe", dossier, "/inheritance:r"],
    ):
        resultat = _executer_windows_sans_fenetre(commande)
        if resultat.returncode != 0:
            raise ErreurCles("Windows n'a pas pu protéger le dossier des clés.")


def preparer_dossier_cles(dossier: str | None = None) -> str:
    """Crée le dossier des clés s'il manque, réservé au compte courant → son chemin.

    POSIX : `~/.ssh` en 0700 s'il faut le créer (un `~/.ssh` existant n'est pas
    retouché), le dossier de l'application en 0700. Windows : `~/.ssh` hérite du
    dossier personnel, déjà privé ; seul notre dossier perd l'héritage.

    La protection du dossier est un renfort : chaque clé privée est de toute
    façon verrouillée une à une (`verrouiller_permissions_cle_privee`), et
    c'est ce verrou-là qui fait échouer la génération s'il ne prend pas. Un
    échec ici ne bloque donc rien.
    """
    dossier = os.path.abspath(dossier or dossier_cles_application())
    parent = os.path.dirname(dossier)
    if not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
        if os.name != "nt":
            os.chmod(parent, 0o700)
    os.makedirs(dossier, exist_ok=True)
    try:
        if os.name != "nt":
            os.chmod(dossier, 0o700)
        else:
            _verrouiller_dossier_windows(dossier)
    except (OSError, ErreurCles):
        pass  # renfort seulement, voir la docstring
    return dossier


def _publique_depuis_privee(chemin_prive: str, commentaire: str) -> str:
    """Reconstruit la ligne publique à partir de la clé privée (fichier `.pub` perdu)."""
    from cryptography.hazmat.primitives import serialization

    try:
        with open(chemin_prive, "rb") as fichier:
            privee = serialization.load_ssh_private_key(fichier.read(), password=None)
        brut = privee.public_key().public_bytes(
            serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
        ).decode("ascii")
    except Exception as exc:  # noqa: BLE001
        raise ErreurCles(
            f"La clé privée {chemin_prive} existe mais son fichier « .pub » est "
            f"absent et n'a pas pu être reconstruit ({exc})."
        ) from exc
    return f"{brut} {' '.join((commentaire or '').split()) or 'gestionnaire-serveur'}"


def motif_cle_publique(ligne: str) -> str:
    """« type corps-base64 » d'une ligne de clé publique, sans options ni
    commentaire — ou "" si la ligne n'est pas une clé lisible.

    C'est ce qui identifie UNE clé : le commentaire (`gestionnaire-serveur`) est
    le même pour toutes les clés créées par l'application, il ne distingue donc
    pas le PC qui la détient (revue sécurité du 10/11/2026)."""
    morceaux = decouper_ligne(ligne)
    if morceaux is None:
        return ""
    _options, type_cle, blob, _commentaire = morceaux
    return f"{type_cle} {blob}"


def lire_publique_existante(chemin_prive: str) -> str:
    """Ligne publique de la clé `chemin_prive`, SANS jamais rien créer → "" si
    la clé privée n'existe pas, ou si sa partie publique est introuvable.

    Lit le `.pub` voisin ; à défaut, la reconstruit depuis la privée (seulement
    possible sans phrase de passe), sans écrire de fichier."""
    if not chemin_prive or not os.path.isfile(chemin_prive):
        return ""
    public = chemin_prive + ".pub"
    try:
        if os.path.isfile(public):
            with open(public, "r", encoding="utf-8") as fichier:
                return fichier.read().strip()
        return _publique_depuis_privee(chemin_prive, "")
    except (OSError, ErreurCles):
        return ""


def generer_paire_ed25519(
    chemin_prive: str,
    commentaire: str = "gestionnaire-serveur",
    passphrase: str = "",
    reutiliser: bool = False,
) -> tuple[str, str]:
    """Génère une paire Ed25519 **sur ce PC** → (chemin privé, ligne publique).

    Aucune commande n'est envoyée au serveur et `ssh-keygen` n'est pas requis :
    la paire est produite par `cryptography`, la clé privée écrite en 0600 et
    elle ne quitte jamais le PC. La phrase de passe, si elle est donnée, chiffre
    le fichier — elle n'est jamais mémorisée nulle part.

    `reutiliser=True` renvoie la paire existante au lieu d'en créer une : c'est
    ce dont le parcours d'installation (brique 13) a besoin. Sans lui, un
    fichier déjà présent fait échouer l'appel — on n'écrase jamais une clé
    privée existante, ce serait irréversible.
    """
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    prive = os.path.abspath(chemin_prive)
    public = prive + ".pub"
    if os.path.isfile(prive):
        # Une clé privée existante n'est JAMAIS écrasée, même en `reutiliser` :
        # ce serait irréversible, et l'accès qu'elle ouvre serait perdu.
        if not reutiliser:
            raise ErreurCles(
                f"Un fichier existe déjà ici :\n{prive}\n\n"
                "L'application n'écrase jamais une clé privée. Choisissez un autre nom."
            )
        # Répare également les clés créées par les anciennes versions : sous
        # Windows leur `chmod(0600)` ne retirait pas les ACL héritées.
        verrouiller_permissions_cle_privee(prive)
        if os.path.isfile(public):
            with open(public, "r", encoding="utf-8") as fichier:
                return prive, fichier.read().strip()
        # `.pub` perdu : on le RECONSTRUIT depuis la privée, jamais l'inverse.
        ligne = _publique_depuis_privee(prive, commentaire)
        with open(public, "w", encoding="utf-8", newline="\n") as fichier:
            fichier.write(ligne + "\n")
        return prive, ligne

    # Le dossier des clés de l'application est créé avec ses droits restreints,
    # quel que soit l'écran qui génère (parcours, Sécurité, tunnel) ; un autre
    # dossier choisi par l'utilisateur est seulement créé.
    parent = os.path.dirname(prive) or "."
    if os.path.normcase(parent) == os.path.normcase(os.path.abspath(dossier_cles_application())):
        preparer_dossier_cles(parent)
    os.makedirs(parent, exist_ok=True)
    cle = Ed25519PrivateKey.generate()
    chiffrement = (
        serialization.BestAvailableEncryption(passphrase.encode("utf-8"))
        if passphrase
        else serialization.NoEncryption()
    )
    octets_prives = cle.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, chiffrement
    )
    brut_public = cle.public_key().public_bytes(
        serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
    ).decode("ascii")
    ligne_publique = f"{brut_public} {' '.join((commentaire or '').split()) or 'gestionnaire-serveur'}"

    with open(prive, "wb") as fichier:
        fichier.write(octets_prives)
    verrouiller_permissions_cle_privee(prive)
    with open(public, "w", encoding="utf-8", newline="\n") as fichier:
        fichier.write(ligne_publique + "\n")
    return prive, ligne_publique


def essai_connexion_cle(
    host: str,
    port: int,
    user: str,
    chemin_prive: str,
    passphrase: str = "",
    message_succes: str = "Connexion par clé réussie.",
) -> tuple[bool, str]:
    """Teste une clé dans un client paramiko **jetable** → (ok, message).

    Bloquant : à appeler depuis un worker, jamais depuis le thread interface.
    La connexion principale de l'application n'est pas touchée — c'est tout
    l'intérêt : on vérifie qu'une clé fonctionne *avant* de fermer quoi que ce
    soit. `allow_agent`/`look_for_keys` désactivés, sans quoi le test pourrait
    réussir grâce à une autre clé que celle qu'on croit tester.
    """
    import paramiko

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(
            hostname=host,
            port=int(port or 22),
            username=user,
            pkey=charger_cle_privee(chemin_prive, passphrase),
            timeout=15,
            allow_agent=False,
            look_for_keys=False,
        )
        client.close()
        return True, message_succes
    except Exception as exc:  # noqa: BLE001 — toute erreur = test négatif
        return False, f"Connexion par clé refusée : {exc}"


# ============================================================================
#                            COMMANDES SERVEUR
# ============================================================================
# Sauvegarde préalable (garde n°4). Jamais de rotation : ces copies pèsent
# quelques octets et les supprimer serait le seul geste risqué du lot.
#
# `__FICHIER__` : `$HOME/.ssh/authorized_keys` par défaut (brique 33),
# `FICHIER_CLES_DROPBEAR` pour le déverrouillage distant (brique 46) — un
# simple remplacement de texte, la structure du script ne change pas.
_SCRIPT_SAUVEGARDE = r"""
set -e
F="__FICHIER__"
B="__FICHIER__.bak-__TS__"
if [ -f "$F" ]; then
  cp -p "$F" "$B"
  printf 'SAUVEGARDE|%s\n' "$B"
else
  printf 'ABSENT|%s\n' "$F"
fi
"""

# Écriture atomique (garde n°3) : temporaire dans le MÊME dossier, puis `mv`.
# Une coupure réseau au mauvais moment laisse donc soit l'ancien fichier intact,
# soit le nouveau complet — jamais un fichier à moitié écrit.
#
# `install -d -m 700` et `printf` ne sont pas des coquetteries : `mkdir -p` et
# `echo` sont captés par des regex antérieures de la table du mode `--fake`
# (voir le bloc « brique 33 » de core/fake_fixtures.py).
_SCRIPT_ECRITURE = r"""
set -e
D="__DOSSIER__"
F="__FICHIER__"
T="$D/.gs-ecriture-__TS__"
install -d -m 700 "$D"
cat > "$T" <<'__EOF__'
__CONTENU__
__EOF__
chmod 600 "$T"
__GARDE_VIDE__
mv "$T" "$F"
__PROPRIETAIRE__
printf 'ECRIT|%s\n' "$F"
"""

# Garde shell « jamais zéro clé » (garde n°2), doublon volontaire du contrôle
# Python : retirée du script pour les cibles où le fichier vide est légitime
# (`permettre_vide`, brique 63), jamais autrement.
_GARDE_VIDE = """if ! grep -q '[^[:space:]]' "$T"; then
  rm -f "$T"
  printf 'ERREUR: contenu vide, ecriture annulee\\n' >&2
  exit 1
fi"""

# Le `mv` se fait en root : sans ces deux lignes, le fichier final appartient à
# root et `sshd` (StrictModes) refuse la clé — le tunnel tombe sans message
# compréhensible. Le dossier est repris aussi, comme le fait le parcours 19.
_RENDRE_PROPRIETAIRE = """chown __PROPRIETAIRE__ "$D" "$F"
chmod 600 "$F\""""


def horodatage(maintenant: datetime | None = None) -> str:
    """Horodatage triable pour les noms de fichiers : « 20260725-143012 »."""
    return (maintenant or datetime.now()).strftime("%Y%m%d-%H%M%S")


def build_liste_cmd(fichier: str = FICHIER_CLES, sudo: bool = False) -> str:
    """Lit `authorized_keys`.

    `sudo=True` (brique 46, dropbear) : le fichier est root, hors `$HOME` —
    même un compte du groupe `docker` n'a pas accès en lecture au dossier
    (`install -d -m 700`, voir `core.redemarrage.build_detect_dropbear_cmd`).
    `preparer_sudo`/`sudo_si_disponible` savent réécrire le `sudo` de tête.
    """
    prefixe = "sudo " if sudo else ""
    return f'{prefixe}cat "{fichier}"'


def build_empreintes_cmd(fichier: str = FICHIER_CLES, sudo: bool = False) -> str:
    """Empreintes vues par le serveur lui-même (contrôle croisé)."""
    prefixe = "sudo " if sudo else ""
    return f'{prefixe}ssh-keygen -lf "{fichier}"'


def chemin_sauvegarde(ts: str, fichier: str = FICHIER_CLES) -> str:
    """Chemin de la copie de sauvegarde, tel qu'affiché à l'utilisateur."""
    affichage = fichier.replace("$HOME", "~", 1)
    return f"{affichage}.bak-{ts}"


def build_sauvegarde_cmd(ts: str, fichier: str = FICHIER_CLES, sudo: bool = False) -> str:
    """Copie horodatée d'`authorized_keys`, avant toute modification.

    `sudo=True` enveloppe le script en `sudo sh -c '…'` (un seul `sudo`, en
    tête — CLAUDE.md « Root, sudo, et l'entrée standard » : jamais un `sudo`
    par ligne d'un script multi-lignes).
    """
    if not re.fullmatch(r"[0-9-]{8,}", ts or ""):
        raise ErreurCles("Horodatage invalide.")
    script = _SCRIPT_SAUVEGARDE.replace("__FICHIER__", fichier).replace("__TS__", ts).strip()
    return f"sudo sh -c {shlex.quote(script)}" if sudo else script


def build_ecriture_cmd(
    contenu: str, ts: str, fichier: str = FICHIER_CLES, sudo: bool = False,
    permettre_vide: bool = False, proprietaire: str = "",
) -> str:
    """Réécrit `authorized_keys` : temporaire + `mv`, jamais de troncature.

    Refuse un contenu vide (garde n°2, doublée d'un contrôle shell) et un
    contenu qui porterait le marqueur de fin du document ici. `sudo=True` :
    même enveloppe `sudo sh -c '…'` que `build_sauvegarde_cmd`.

    Brique 63 : `permettre_vide=True` lève la garde n°2 — les deux contrôles,
    Python et shell — pour les cibles où plus aucune clé est un état légitime ;
    `proprietaire="user:group"` rend le fichier à son compte après le `mv`.
    """
    if not re.fullmatch(r"[0-9-]{8,}", ts or ""):
        raise ErreurCles("Horodatage invalide.")
    if not (contenu or "").strip() and not permettre_vide:
        raise ErreurCles(
            "Refus d'écrire un fichier vide : il ne resterait plus aucun accès "
            "par clé à ce serveur."
        )
    if MARQUEUR_EOF in contenu:
        raise ErreurCles("Contenu inattendu : une clé ne peut pas contenir ce texte.")
    dossier = fichier.rsplit("/", 1)[0]
    # Les deux jetons occupent une ligne entière : on remplace la ligne AVEC son
    # saut, sinon le script garderait une ligne vide là où la garde ou le
    # `chown` ne s'appliquent pas. (Pas de « nettoyage » des lignes vides après
    # coup : le contenu des clés passe par le même texte.)
    script = (
        _SCRIPT_ECRITURE.replace("__EOF__", MARQUEUR_EOF)
        .replace(
            "__GARDE_VIDE__\n",
            "" if permettre_vide else _GARDE_VIDE + "\n",
        )
        .replace(
            "__PROPRIETAIRE__\n",
            _RENDRE_PROPRIETAIRE.replace("__PROPRIETAIRE__", proprietaire) + "\n"
            if proprietaire else "",
        )
        .replace("__DOSSIER__", dossier)
        .replace("__FICHIER__", fichier)
        .replace("__TS__", ts)
        .replace("__CONTENU__", contenu.rstrip("\n"))
        .strip()
    )
    return f"sudo sh -c {shlex.quote(script)}" if sudo else script


# ----------------------------------------------------------------------------
# Les mêmes commandes, dites en fonction d'une CIBLE (brique 63).
#
# C'est le SEUL endroit qui sait qu'une cible implique root, un `chown`, une
# reconstruction d'initramfs ou un fichier vide autorisé : la page Sécurité et
# le dialogue « Clés du déverrouillage distant » (modules/sante.py) passent
# tous deux par ici, donc ils ne peuvent plus diverger.
# ----------------------------------------------------------------------------
def commande_liste(cible: CibleCles) -> str:
    """Lecture du fichier de la cible."""
    return build_liste_cmd(cible.fichier, sudo=cible.sudo)


def commande_empreintes(cible: CibleCles) -> str:
    """Contrôle croisé `ssh-keygen -lf` sur le fichier de la cible."""
    return build_empreintes_cmd(cible.fichier, sudo=cible.sudo)


def commande_sauvegarde(ts: str, cible: CibleCles) -> str:
    """Copie horodatée préalable — obligatoire, quelle que soit la cible."""
    return build_sauvegarde_cmd(ts, cible.fichier, sudo=cible.sudo)


def commande_ecriture(contenu: str, ts: str, cible: CibleCles) -> str:
    """Écriture atomique, avec les particularités de la cible."""
    return build_ecriture_cmd(
        contenu, ts, cible.fichier, sudo=cible.sudo,
        permettre_vide=cible.permettre_vide, proprietaire=cible.proprietaire,
    )


def commande_apres_ecriture(cible: CibleCles) -> str:
    """Commande à enchaîner APRÈS l'écriture ("" s'il n'y en a pas).

    Volontairement une commande à part, et non deux lignes de plus dans le
    script d'écriture : `update-initramfs` peut échouer alors que le fichier,
    lui, est bien écrit. L'appelant doit pouvoir le dire exactement.
    """
    return cible.apres_ecriture


def chemin_sauvegarde_cible(ts: str, cible: CibleCles) -> str:
    """Chemin de la copie de sauvegarde, tel qu'affiché à l'utilisateur."""
    return chemin_sauvegarde(ts, cible.fichier)


def parser_sauvegarde(sortie: str) -> str:
    """Chemin renvoyé par `build_sauvegarde_cmd` ("" si le fichier n'existait pas)."""
    for brute in (sortie or "").splitlines():
        ligne = brute.strip()
        if ligne.startswith("SAUVEGARDE|"):
            return ligne.split("|", 1)[1].strip()
    return ""
