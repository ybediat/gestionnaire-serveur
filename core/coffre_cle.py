"""core/coffre_cle.py — clé du tunnel du coffre hors-site (page « Coffre hors-site »).

La clé est en deux morceaux :
- la clé PRIVÉE sur le serveur principal (`~/.coffre-hors-site/id_tunnel`),
  utilisée chaque nuit par le script d'envoi pour ouvrir le tunnel ;
- sa clé PUBLIQUE dans l'authorized_keys du compte `resticdrop` du SECOND
  serveur, avec ses restrictions (redirection vers 127.0.0.1:8000 seulement,
  `cr.ligne_authorized_keys`).

Trois gestes, tous lancés depuis la page :
- **voir / vérifier** : empreinte de la clé du principal, et ce qu'accepte
  vraiment le second serveur (même clé, autre clé, aucune = coupée) ;
- **changer** : nouvelle clé à côté de l'ancienne, les DEUX acceptées le temps
  de l'essai, essai de la nouvelle, bascule sous le verrou de l'envoi (jamais
  pendant un envoi), puis l'ancienne est retirée. Chaque échec revient à
  l'ancienne clé : le coffre n'est jamais laissé sans clé qui marche ;
- **couper** : vide l'authorized_keys de `resticdrop` (urgence : principal
  compromis). Plus aucun envoi ne passe ; « Changer la clé » le rétablit.

Ici seulement des commandes et des lectures (testées sans Qt) ; l'interface
vit dans `modules/coffre.py`. La page Sécurité n'est pas concernée : sa liste
de clés poserait une clé SANS ses restrictions.
"""
from __future__ import annotations

import shlex
from dataclasses import dataclass

from core import coffre_restic as cr
from core.cles_ssh import empreinte_blob

# Nouvelle clé, posée à côté de l'ancienne le temps de l'essai.
FICHIER_CLE_NEUVE = cr.FICHIER_CLE + ".neuve"
# Fichier des clés autorisées du compte du tunnel, sur le second serveur.
FICHIER_AUTORISEES = f"/home/{cr.UTILISATEUR_TUNNEL}/.ssh/authorized_keys"

# Code de `ssh` quand la connexion ou l'authentification échoue. Toute autre
# valeur veut dire « clé acceptée » : la ligne du coffre impose
# `command="/bin/false"` (et le compte a `nologin`), donc une connexion
# ACCEPTÉE se termine aussitôt par le code 1, jamais par 255.
CODE_SSH_REFUSE = 255
# Code rendu par la bascule quand un envoi tient le verrou (`flock -n`).
CODE_ENVOI_EN_COURS = cr.CODE_DEJA_EN_COURS

_SECTION = "@@@COFFRE-CLE"


def _chemin(nom: str) -> str:
    return cr._shell(cr.chemin(nom))


# ============================================================================
#                         PRINCIPAL : LIRE LA CLÉ
# ============================================================================
def build_lire_cle_cmd() -> str:
    """Partie publique et date de création de la clé du tunnel (aucun secret :
    la clé privée n'est jamais lue)."""
    pub = _chemin(cr.FICHIER_CLE + ".pub")
    prive = _chemin(cr.FICHIER_CLE)
    return (
        f"echo {_SECTION} pub; cat {pub} 2>/dev/null; echo; "
        f"echo {_SECTION} date; stat -c %Y {prive} 2>/dev/null; "
        f"echo {_SECTION} neuve; [ -e {_chemin(FICHIER_CLE_NEUVE)} ] && echo oui || echo non"
    )


@dataclass(frozen=True)
class CleTunnel:
    publique: str = ""          # « ssh-ed25519 AAAA… commentaire », "" si absente
    empreinte: str = ""         # « SHA256:… », "" si illisible
    epoch: int | None = None    # date de la clé privée
    neuve_restee: bool = False  # reste d'un changement de clé interrompu


def _sections(sortie) -> dict[str, str]:
    sections: dict[str, list[str]] = {}
    courante = None
    for ligne in cr._nettoyer_sortie(sortie).split("\n"):
        if ligne.startswith(_SECTION + " "):
            courante = ligne[len(_SECTION) + 1:].strip()
            sections[courante] = []
        elif courante is not None:
            sections[courante].append(ligne)
    return {nom: "\n".join(c).strip() for nom, c in sections.items()}


def blob_cle(texte) -> str:
    """Le blob base64 d'une clé ed25519 trouvée dans `texte` (ligne
    d'authorized_keys avec ou sans options, ou fichier .pub), "" sinon."""
    mots = cr._normaliser(texte).split()
    for i, mot in enumerate(mots[:-1]):
        if mot == "ssh-ed25519" and cr._blob_ed25519_valide(mots[i + 1]):
            return mots[i + 1]
    return ""


def empreinte(texte) -> str:
    blob = blob_cle(texte)
    if not blob:
        return ""
    try:
        return empreinte_blob(blob)
    except ValueError:
        return ""


def lire_cle(sortie) -> CleTunnel:
    sections = _sections(sortie)
    publique = ""
    for ligne in sections.get("pub", "").split("\n"):
        if blob_cle(ligne):
            publique = cr._normaliser(ligne)
            break
    date = sections.get("date", "").strip()
    return CleTunnel(
        publique=publique,
        empreinte=empreinte(publique),
        epoch=int(date) if date.isdigit() else None,
        neuve_restee=sections.get("neuve", "") == "oui",
    )


# ============================================================================
#                    SECOND SERVEUR : CE QUI EST ACCEPTÉ
# ============================================================================
def build_lire_autorisees_cmd() -> str:
    """Clés acceptées par le compte du tunnel (dossier en 700 : root)."""
    return f"sudo cat {shlex.quote(FICHIER_AUTORISEES)}"


def blobs_autorises(sortie) -> list[str]:
    """Blobs des clés ed25519 de l'authorized_keys (lignes commentées ignorées)."""
    blobs = []
    for ligne in cr._nettoyer_sortie(sortie).split("\n"):
        ligne = ligne.strip()
        if not ligne or ligne.startswith("#"):
            continue
        blob = blob_cle(ligne)
        if blob and blob not in blobs:
            blobs.append(blob)
    return blobs


def verdict_second(cle: CleTunnel, code: int, sortie) -> tuple[str, str]:
    """(phrase, niveau) : la clé du principal est-elle celle qu'accepte le
    second serveur ? `code` 1 avec un fichier absent = aucune clé."""
    # Fichier absent, en anglais ou en français (serveur traduit).
    absent = any(m in (sortie or "") for m in ("No such file", "Aucun fichier ou dossier"))
    if code != 0 and not absent:
        return "Lecture impossible sur le second serveur.", "probleme"
    blobs = blobs_autorises(sortie if code == 0 else "")
    if not blobs:
        return ("Clé coupée : le second serveur n'accepte plus aucune clé. "
                "Aucun envoi ne passe ; « Changer la clé » le rétablit."), "probleme"
    mienne = blob_cle(cle.publique)
    if mienne and blobs == [mienne]:
        return "Le second serveur accepte cette clé, et seulement elle.", "reussite"
    if mienne and mienne in blobs:
        return ("Le second serveur accepte cette clé, mais aussi une autre "
                "(reste d'un changement de clé interrompu ?) : changez la clé "
                "pour n'en garder qu'une."), "info"
    return ("Le second serveur accepte une AUTRE clé que celle du principal : "
            "les envois échouent. Changez la clé."), "probleme"


def build_ecrire_autorisees_cmd(cles_publiques) -> str:
    """Remplace l'authorized_keys de `resticdrop` par la ligne restreinte de
    chaque clé donnée (aucune = clé coupée). Fichier temporaire puis `mv` :
    jamais de fichier à moitié écrit. Propriétaire et droits remis, sinon sshd
    (StrictModes) refuserait la clé."""
    u = cr.UTILISATEUR_TUNNEL
    q = shlex.quote
    lignes = "".join(cr.ligne_authorized_keys(c) for c in cles_publiques)
    tmp = FICHIER_AUTORISEES + ".tmp"
    script = (
        "set -e\n"
        f"id -u {u} >/dev/null 2>&1\n"
        f"install -d -m 700 -o {u} -g {u} {q(FICHIER_AUTORISEES.rsplit('/', 1)[0])}\n"
        f"printf '%s' {q(lignes)} > {q(tmp)}\n"
        f"chown {u}:{u} {q(tmp)}\n"
        f"chmod 600 {q(tmp)}\n"
        f"mv -f {q(tmp)} {q(FICHIER_AUTORISEES)}"
    )
    return f"sudo sh -c {q(script)}"


def build_couper_cmd() -> str:
    """Urgence : le second serveur n'accepte plus aucune clé du coffre."""
    return build_ecrire_autorisees_cmd([])


# ============================================================================
#                      PRINCIPAL : CHANGER DE CLÉ
# ============================================================================
def build_generer_neuve_cmd() -> str:
    """Nouvelle paire ed25519 à côté de l'ancienne (un reste d'essai précédent
    est d'abord retiré), puis sa partie publique."""
    neuve = _chemin(FICHIER_CLE_NEUVE)
    neuve_pub = _chemin(FICHIER_CLE_NEUVE + ".pub")
    return (
        f"umask 077 && rm -f -- {neuve} {neuve_pub} && "
        f'ssh-keygen -q -t ed25519 -N "" -C coffre-hors-site -f {neuve} && '
        f"cat {neuve_pub}"
    )


def build_tester_cle_cmd(cible: cr.CibleCoffre, neuve: bool) -> str:
    """Essaie une connexion au compte du tunnel avec la clé (neuve ou en
    place). Acceptée → code 1 (commande forcée `/bin/false`) ; refusée ou
    injoignable → 255 (`CODE_SSH_REFUSE`). Rien n'est redirigé, rien ne reste
    ouvert."""
    options = cr._options_ssh(cible)
    if neuve:
        options = options.replace(
            f"-i {_chemin(cr.FICHIER_CLE)} ", f"-i {_chemin(FICHIER_CLE_NEUVE)} ", 1
        )
    return f"ssh {options} -o ConnectTimeout=15 -T {cr._destination_ssh(cible)} true"


def cle_acceptee(code: int) -> bool:
    return code != CODE_SSH_REFUSE


def build_basculer_cmd() -> str:
    """La nouvelle clé prend la place de l'ancienne, SOUS le verrou de
    l'envoi : jamais pendant un envoi (code `CODE_ENVOI_EN_COURS`)."""
    verrou = _chemin(cr.FICHIER_VERROU)
    prive, pub = _chemin(cr.FICHIER_CLE), _chemin(cr.FICHIER_CLE + ".pub")
    neuve, neuve_pub = _chemin(FICHIER_CLE_NEUVE), _chemin(FICHIER_CLE_NEUVE + ".pub")
    return (
        f"exec 9>{verrou} && {{ flock -n 9 || exit {CODE_ENVOI_EN_COURS}; }} && "
        f"mv -f -- {neuve} {prive} && mv -f -- {neuve_pub} {pub}"
    )


def build_abandonner_neuve_cmd() -> str:
    """Retire la nouvelle clé d'un changement abandonné."""
    return f"rm -f -- {_chemin(FICHIER_CLE_NEUVE)} {_chemin(FICHIER_CLE_NEUVE + '.pub')}"
