"""core/restauration_suivi.py — une restauration classique ne se coupe plus
au milieu sans laisser de trace (relecture bêta du 21/12/2026, G1/M3/M8).

La page Restauration enchaîne ses étapes depuis le PC. L'étape qui ÉCRIT les
données (tar, rechargement d'une base) tournait dans la session SSH : fermer
l'application, perdre le Wi-Fi ou cliquer sur Stop la tuait en route, et
rien sur le serveur ne disait qu'elle était à moitié faite.

Désormais cette étape :
  * tourne DÉTACHÉE de la connexion (`setsid -w nohup`, suivie par
    `tail --pid`, même patron que la restauration directe depuis le coffre) ;
  * pose une MARQUE côté serveur avant d'écrire
    (`~/.local/share/gestionnaire-serveur/restauration/inachevee-<id>`) :
    ce qu'on restaure, ce qu'il faudra relancer, où est la sauvegarde de
    sécurité. La page la relit à chaque ouverture et l'affiche ;
  * pose une marque PAR CONTENEUR touché
    (`~/.local/share/gestionnaire-serveur/restauration-inachevee/<conteneur>`) :
    la sauvegarde automatique locale saute ces conteneurs, pour ne pas
    enregistrer des données à moitié restaurées (et faire tourner les bonnes
    hors de la rotation). La restauration directe depuis le coffre pose les
    mêmes.

Les marques ne partent que quand TOUTE la séquence a réussi (redémarrages
compris), ou quand l'utilisateur dit qu'il a vérifié lui-même.

Fonctions pures (ni Qt ni SSH). Aucun secret : des noms de conteneurs, un
libellé rédigé et un chemin de fichier.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from datetime import datetime

# Relatifs au $HOME du compte SSH (même racine que la sauvegarde locale,
# `modules/planificateur.SERVER_BASE_REL`).
DOSSIER_MARQUES = ".local/share/gestionnaire-serveur/restauration"
PREFIXE_MARQUE = "inachevee-"
DOSSIER_CONTENEURS = ".local/share/gestionnaire-serveur/restauration-inachevee"
JOURNAL = "ecriture.log"

# Code rendu par l'écriture quand une AUTRE restauration écrit encore dans un
# des mêmes conteneurs (contre-relecture du lot 1, M3) : rien n'a été écrit.
# Choisi hors des codes de tar, psql, mariadb et docker.
CODE_AUTRE_ECRITURE = 87

_RE_CONTENEUR = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_RE_ID = re.compile(r"[0-9]{8}-[0-9]{6}-[a-f0-9]{6}")
_SECTION = "@@@MARQUE"


def nouvel_identifiant(maintenant: datetime | None = None, aleatoire: str = "") -> str:
    """`AAAAMMJJ-HHMMSS-xxxxxx` : une marque par écriture, jamais écrasée par
    la suivante (la reconstruction en enchaîne plusieurs)."""
    import uuid
    moment = (maintenant or datetime.now()).strftime("%Y%m%d-%H%M%S")
    suffixe = (aleatoire or uuid.uuid4().hex)[:6].lower()
    if not re.fullmatch(r"[a-f0-9]{6}", suffixe):
        raise ValueError("identifiant de marque invalide")
    return f"{moment}-{suffixe}"


def _conteneurs_valides(conteneurs) -> list[str]:
    noms = [c for c in dict.fromkeys(conteneurs or ()) if c]
    if any(not _RE_CONTENEUR.fullmatch(c) for c in noms):
        raise ValueError("nom de conteneur inattendu")
    return noms


@dataclass(frozen=True)
class Suivi:
    """Ce que la marque dit d'une écriture."""

    libelle: str                              # nom de l'application ou du fichier
    conteneurs: tuple[str, ...] = ()          # touchés : sauvegarde locale suspendue
    relancer: tuple[str, ...] = ()            # arrêtés par la séquence, à relancer
    maintenance: str = ""                     # conteneur Nextcloud laissé en maintenance
    securite: str = ""                        # sauvegarde de sécurité (retour arrière)
    identifiant: str = field(default_factory=nouvel_identifiant)


def _ligne(cle: str, valeur: str) -> str:
    # Une seule ligne par clé : les retours à la ligne d'un libellé sont aplatis.
    texte = " ".join(str(valeur or "").split())
    return f"printf '%s\\n' {shlex.quote(f'{cle}={texte}')}"


def envelopper_ecriture(commande: str, suivi: Suivi) -> str:
    """La commande d'écriture, lancée détachée et encadrée de ses marques.

    Code rendu : celui de la commande (suivi jusqu'au bout), ou celui de
    `tail` si la connexion tombe : la commande, elle, continue sur le serveur
    et note elle-même son résultat dans la marque (`etat=ecrite` ou
    `etat=echec <code>`).
    """
    if not _RE_ID.fullmatch(suivi.identifiant):
        raise ValueError("identifiant de marque invalide")
    conteneurs = _conteneurs_valides(suivi.conteneurs)
    relancer = _conteneurs_valides(suivi.relancer)
    if suivi.maintenance:
        _conteneurs_valides([suivi.maintenance])
    q = shlex.quote
    marque = f'"$D"/{q(DOSSIER_MARQUES)}/{q(PREFIXE_MARQUE + suivi.identifiant)}'
    journal = f'"$D"/{q(DOSSIER_MARQUES)}/{q(JOURNAL)}'
    # Le programme détaché : la commande, puis son résultat dans la marque.
    interne = (
        'echo "pid=$$" >> "$1"\n'
        f"sh -c {q(commande)}\n"
        "R=$?\n"
        'if [ "$R" = 0 ]; then E=ecrite; else E="echec $R"; fi\n'
        'sed -i "s/^etat=.*/etat=$E/" "$1"\n'
        'exit "$R"'
    )
    lignes = [
        "umask 077",
        'D="$HOME"',
        f'mkdir -p "$D"/{q(DOSSIER_MARQUES)} "$D"/{q(DOSSIER_CONTENEURS)} || exit 1',
    ]
    if conteneurs:
        # Une écriture encore vivante (connexion perdue, puis restauration
        # relancée) sur l'un des mêmes conteneurs : refus, rien n'est écrit.
        lignes.append(
            f'for o in "$D"/{q(DOSSIER_MARQUES)}/{PREFIXE_MARQUE}*; do '
            '[ -f "$o" ] || continue; '
            f'[ "${{o##*/}}" = {q(PREFIXE_MARQUE + suivi.identifiant)} ] && continue; '
            "P=$(sed -n 's/^pid=//p' \"$o\" | head -n 1); "
            '[ -n "$P" ] && kill -0 "$P" 2>/dev/null || continue; '
            f'for c in {" ".join(q(c) for c in conteneurs)}; do '
            "if sed -n 's/^conteneurs=//p' \"$o\" | tr ' ' '\\n' | grep -qxF -- \"$c\"; then "
            "echo \"Refus : une autre restauration écrit encore dans $c. Attendez sa fin "
            "(page Restauration), puis recommencez.\" >&2; "
            f"exit {CODE_AUTRE_ECRITURE}; fi; done; done")
    lignes += [
        "{ "
        + "; ".join([
            _ligne("etat", "en-cours"),
            "printf 'date=%s\\n' \"$(date +%s)\"",
            _ligne("libelle", suivi.libelle),
            _ligne("conteneurs", " ".join(conteneurs)),
            _ligne("relancer", " ".join(relancer)),
            _ligne("maintenance", suivi.maintenance),
            _ligne("securite", suivi.securite),
        ])
        + f"; }} > {marque} || exit 1",
    ]
    if conteneurs:
        lignes.append(
            f'for c in {" ".join(q(c) for c in conteneurs)}; do '
            f': > "$D"/{q(DOSSIER_CONTENEURS)}/"$c" || exit 1; done')
    lignes += [
        f": > {journal} || exit 1",
        f"setsid -w nohup sh -c {q(interne)} sh {marque} > {journal} 2>&1 < /dev/null &",
        "P=$!",
        f'tail -n +1 --pid="$P" -f {journal}',
        'wait "$P"',
    ]
    return f"sh -c {q(chr(10).join(lignes))}"


def build_marquer_preparation_cmd(suivi: Suivi) -> str:
    """Pose la marque AVANT les premiers gestes qui modifient le serveur
    (arrêt à froid, maintenance, arrêt des clients), avec `etat=preparation`.

    Contre-relecture du lot 1 (M4) : la marque n'était posée qu'au début de
    l'écriture. Fermer l'application pendant la sauvegarde de sécurité (aussi
    longue qu'une archive) laissait l'application arrêtée ou en maintenance,
    sans rien sur la page. L'écriture réécrit ensuite la même marque (même
    identifiant). Aucune marque par conteneur : les données ne sont pas encore
    touchées, la sauvegarde de nuit peut les copier."""
    if not _RE_ID.fullmatch(suivi.identifiant):
        raise ValueError("identifiant de marque invalide")
    relancer = _conteneurs_valides(suivi.relancer)
    if suivi.maintenance:
        _conteneurs_valides([suivi.maintenance])
    q = shlex.quote
    marque = f'"$HOME"/{q(DOSSIER_MARQUES)}/{q(PREFIXE_MARQUE + suivi.identifiant)}'
    script = "\n".join([
        "umask 077",
        f'mkdir -p "$HOME"/{q(DOSSIER_MARQUES)} || exit 1',
        "{ " + "; ".join([
            _ligne("etat", "preparation"),
            "printf 'date=%s\\n' \"$(date +%s)\"",
            _ligne("libelle", suivi.libelle),
            _ligne("conteneurs", ""),
            _ligne("relancer", " ".join(relancer)),
            _ligne("maintenance", suivi.maintenance),
            _ligne("securite", ""),
        ]) + f"; }} > {marque}",
    ])
    return f"sh -c {q(script)}"


def build_effacer_cmd(identifiant: str, conteneurs) -> str:
    """Retire UNE marque et les marques de ses conteneurs (fichiers vides,
    noms exacts : jamais de motif, jamais de dossier)."""
    if not _RE_ID.fullmatch(identifiant or ""):
        raise ValueError("identifiant de marque invalide")
    q = shlex.quote
    fichiers = [f'"$HOME"/{q(DOSSIER_MARQUES)}/{q(PREFIXE_MARQUE + identifiant)}']
    fichiers += [f'"$HOME"/{q(DOSSIER_CONTENEURS)}/{q(c)}'
                 for c in _conteneurs_valides(conteneurs)]
    return "rm -f -- " + " ".join(fichiers)


def build_lire_cmd() -> str:
    """Lecture seule : chaque marque, et si son écriture tourne encore."""
    script = (
        f'for m in "$HOME"/{shlex.quote(DOSSIER_MARQUES)}/{PREFIXE_MARQUE}*; do\n'
        '    [ -f "$m" ] || continue\n'
        f'    echo "{_SECTION} ${{m##*/{PREFIXE_MARQUE}}}"\n'
        '    cat "$m"\n'
        "    P=$(sed -n 's/^pid=//p' \"$m\" | head -n 1)\n"
        '    [ -n "$P" ] && kill -0 "$P" 2>/dev/null && echo "vivant=oui"\n'
        "done\n"
        "exit 0"
    )
    return f"sh -c {shlex.quote(script)}"


@dataclass(frozen=True)
class Marque:
    identifiant: str
    etat: str                     # en-cours, ecrite, echec <n>
    date: int | None
    libelle: str
    conteneurs: tuple[str, ...]
    relancer: tuple[str, ...]
    maintenance: str
    securite: str
    vivante: bool


def lire_marques(sortie) -> list[Marque]:
    """Marques lues ; une marque illisible est ignorée (jamais inventée)."""
    blocs: dict[str, dict] = {}
    courant = None
    for ligne in str(sortie or "").replace("\r", "").split("\n"):
        if ligne.startswith(_SECTION + " "):
            ident = ligne[len(_SECTION) + 1:].strip()
            courant = blocs.setdefault(ident, {}) if _RE_ID.fullmatch(ident) else None
        elif courant is not None and "=" in ligne:
            cle, _, valeur = ligne.partition("=")
            courant.setdefault(cle.strip(), valeur.strip())
    marques = []
    for ident, valeurs in blocs.items():
        try:
            date = int(valeurs.get("date", ""))
        except ValueError:
            date = None
        try:
            conteneurs = tuple(_conteneurs_valides(valeurs.get("conteneurs", "").split()))
            relancer = tuple(_conteneurs_valides(valeurs.get("relancer", "").split()))
        except ValueError:
            continue
        marques.append(Marque(
            ident, valeurs.get("etat", "en-cours"), date, valeurs.get("libelle", ""),
            conteneurs, relancer, valeurs.get("maintenance", ""),
            valeurs.get("securite", ""), valeurs.get("vivant") == "oui"))
    return sorted(marques, key=lambda m: m.identifiant)


def _date(epoch) -> str:
    try:
        return datetime.fromtimestamp(int(epoch)).strftime("%d/%m/%Y à %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return "date inconnue"


def message_marque(marque: Marque) -> str:
    """Phrase rédigée pour le bandeau de la page."""
    quoi = f"La restauration de « {marque.libelle or '?'} », lancée le {_date(marque.date)},"
    if marque.vivante:
        return (f"{quoi} tourne encore sur le serveur. Attendez sa fin, puis rouvrez "
                "cette page.")
    if marque.etat == "preparation":
        debut = (f"{quoi} a été interrompue AVANT d'écrire les données (application "
                 "fermée ou connexion perdue) : rien n'a été restauré, mais la séquence "
                 "avait commencé.")
    elif marque.etat == "ecrite":
        debut = (f"{quoi} a écrit les données, mais la suite (redémarrage, sortie "
                 "de maintenance) n'a pas été faite, car l'application a été fermée ou la "
                 "connexion perdue.")
    elif marque.etat.startswith("echec"):
        debut = (f"{quoi} a échoué en pleine écriture : les données sont à moitié restaurées. "
                 "L'application a été laissée arrêtée.")
    else:
        debut = (f"{quoi} a été coupée net (serveur redémarré ?) : les données sont peut-être "
                 "à moitié restaurées.")
    suite = []
    if marque.relancer and marque.etat == "preparation":
        suite.append("Peut-être arrêtés, à relancer vous-même s'ils le sont : "
                     + ", ".join(marque.relancer) + ".")
    elif marque.relancer:
        suite.append("Arrêtés, à relancer vous-même après vérification : "
                     + ", ".join(marque.relancer) + ".")
    if marque.maintenance:
        suite.append(f"Nextcloud ({marque.maintenance}) est peut-être encore en maintenance.")
    if marque.securite:
        suite.append(f"Retour arrière possible : sauvegarde de sécurité {marque.securite}.")
    if marque.conteneurs:
        suite.append("La sauvegarde automatique saute ces conteneurs tant que cet avertissement "
                     "n'est pas effacé.")
    return " ".join([debut, *suite])


# ---------------------------------------------------------------------------
#  Sauvegarde automatique locale : sauter les conteneurs marqués (M8)
# ---------------------------------------------------------------------------
_COMPOSANTES = ("archive", "base", "base_maria", "base_mongo", "base_redis", "base_influx")


def conteneurs_source(source) -> list[str]:
    """Les conteneurs dont une source de sauvegarde lit les données."""
    noms = []
    for cle in _COMPOSANTES:
        nom = getattr(getattr(source, cle, None), "conteneur", "") or ""
        if nom and nom not in noms and _RE_CONTENEUR.fullmatch(nom):
            noms.append(nom)
    return noms


# Délai après le démarrage de Docker pendant lequel un démarrage de conteneur
# est celui de Docker lui-même (redémarrage du serveur, mise à jour de
# Docker), pas un geste de l'utilisateur.
DELAI_DEMARRAGE_DOCKER_S = 300


def fonction_shell_debut_docker() -> str:
    """Fonction shell `debut_docker` : epoch du démarrage du démon Docker
    (`ps -o etimes` de dockerd), à défaut celui du serveur (`/proc/uptime`).
    Rien de lisible : « maintenant », donc aucune marque ne se périme."""
    return "\n".join([
        "debut_docker() {",
        "    P=$(pidof dockerd 2>/dev/null | cut -d' ' -f1)",
        '    E=""',
        '    [ -n "$P" ] && E=$(ps -o etimes= -p "$P" 2>/dev/null | tr -d \' \')',
        '    [ -n "$E" ] || E=$(cut -d. -f1 /proc/uptime 2>/dev/null)',
        '    case "$E" in ""|*[!0-9]*) E=0 ;; esac',
        '    echo $(( $(date +%s) - E ))',
        "}",
    ])


def fonction_shell_marque() -> str:
    """Fonction `restauration_inachevee <conteneur>…` du script de nuit :
    vraie si l'un d'eux porte une marque encore valable.

    Une marque est PÉRIMÉE si le conteneur a démarré après elle (même règle
    que la restauration directe depuis le coffre) : quelqu'un s'en sert à
    nouveau, ses données doivent repartir en sauvegarde. Elle est alors
    retirée.

    Contre-relecture du lot 1 (22/12/2026) : un redémarrage du serveur relance
    tous les conteneurs, sans que personne ait vérifié la restauration. Un
    démarrage dans les `DELAI_DEMARRAGE_DOCKER_S` qui suivent celui de Docker
    ne périme donc pas la marque. Conteneur absent ou date illisible : la
    marque reste (`date -d ""` rendait minuit du jour, et la retirait)."""
    dossier = '"$HOME"/' + shlex.quote(DOSSIER_CONTENEURS)
    return "\n".join([
        fonction_shell_debut_docker(),
        "restauration_inachevee() {",
        '    for c in "$@"; do',
        f'        m={dossier}/"$c"',
        '        [ -e "$m" ] || continue',
        "        D=$(docker inspect -f '{{.State.StartedAt}}' \"$c\" 2>/dev/null) || return 0",
        '        [ -n "$D" ] || return 0',
        '        D=$(date -d "$D" +%s 2>/dev/null) || return 0',
        '        M=$(stat -c %Y "$m" 2>/dev/null) || return 0',
        '        if [ "$D" -gt "$M" ] && '
        f'[ "$D" -gt $(( $(debut_docker) + {DELAI_DEMARRAGE_DOCKER_S} )) ]; then',
        '            rm -f -- "$m"; continue',
        "        fi",
        "        return 0",
        "    done",
        "    return 1",
        "}",
    ])
