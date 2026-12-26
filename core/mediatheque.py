"""Déplacer la médiathèque vers un autre disque (26/11/2026) — logique pure.

Choix de Yannis : COPIER puis basculer, l'ancienne médiathèque reste intacte
(il la supprime lui-même après vérification ; l'appli ne supprime jamais un
dossier entier). Déroulé, depuis l'onglet Disques de la page Stockage :

  1. arrêter les conteneurs qui utilisent la médiathèque (Jellyfin, *arr,
     qBittorrent, SFTPGo…) : plus rien n'y écrit pendant la copie ;
  2. copier avec `rsync -aHAX` dans une unité systemd TRANSITOIRE
     (`systemd-run`) : la copie, qui peut durer des heures, survit à une
     coupure SSH ou à la fermeture de l'appli ; son code de retour est noté
     dans /run ; l'appli suit l'avancement par le remplissage du disque ;
  3. vérifier : un `rsync -n` (simulation) ne doit plus rien trouver à copier ;
  4. remplacer le chemin dans le compose (et le .env) de chaque stack
     concernée — copie `.avant-deplacement-mediatheque` d'abord — puis
     `docker compose up -d` ;
  5. retenir le nouveau chemin (clé de profil `mediatheque_dir`) : les
     parcours d'installation suivants l'utilisent.

Les chemins dans les conteneurs (/media, /data, /srv/mediatheque) ne changent
pas : Jellyfin et les *arr retrouvent leur bibliothèque sans réglage.
"""
from __future__ import annotations

import posixpath
import re
import shlex
import unicodedata
from dataclasses import dataclass, field
from typing import Iterable

from core.montages import ErreurMontage, sous, valider_point_montage

CLE_MEDIATHEQUE = "mediatheque_dir"
# Déplacement en cours (source, destination, conteneurs, stacks) : survit à la
# fermeture de l'appli pour reprendre la suite. Aucun secret.
CLE_DEPLACEMENT = "mediatheque_deplacement"
NOM_DOSSIER = "mediatheque"
UNITE = "gs-mediatheque"
FICHIER_CODE = f"/run/{UNITE}.code"
SUFFIXE_AVANT = ".avant-deplacement-mediatheque"
CODE_REFUS = 24

# Chemins acceptés dans les scripts (guillemets doubles, sed) : aucun
# caractère qui aurait un sens pour le shell ou pour sed.
_CHEMIN_RE = re.compile(r"^/[A-Za-z0-9._/-]+$")


class ErreurMediatheque(ErreurMontage):
    pass


def _norme(texte) -> str:
    return unicodedata.normalize("NFKC", str(texte or "")).strip()


def chemin_sur(chemin) -> str:
    """Chemin absolu normalisé, sans caractère risqué, sinon `ErreurMediatheque`."""
    brut = _norme(chemin)
    if not _CHEMIN_RE.match(brut):
        raise ErreurMediatheque(
            f"Chemin refusé : « {brut} » (lettres, chiffres, « . _ - / » seulement)."
        )
    propre = posixpath.normpath(brut)
    if propre == "/" or ".." in brut.split("/"):
        raise ErreurMediatheque(f"Chemin refusé : « {brut} ».")
    return propre


def _get(config, cle, defaut=None):
    try:
        valeur = config.get(cle)
    except KeyError:
        return defaut
    return defaut if valeur is None else valeur


def mediatheque_deplacee(config) -> str:
    """Le chemin retenu après un déplacement, ou "" (jamais déplacée)."""
    try:
        return chemin_sur(_get(config, CLE_MEDIATHEQUE, ""))
    except ErreurMediatheque:
        return ""


def chemin_mediatheque(config) -> str:
    """Où vit la médiathèque : le chemin retenu après un déplacement, sinon
    celui que les parcours d'installation ont utilisé (racine des données des
    applications, ou à côté des stacks)."""
    from core.parcours import chemin_donnees_application

    deplacee = mediatheque_deplacee(config)
    if deplacee:
        return deplacee
    stacks = str(_get(config, "stacks_dir", "") or "").rstrip("/")
    return chemin_donnees_application(
        bool(_get(config, "install_apps_data_external", False)),
        str(_get(config, "install_apps_data_root", "") or ""),
        NOM_DOSSIER, f"{stacks}/{NOM_DOSSIER}",
    )


# ------------------------------------------------------------ qui l'utilise
@dataclass
class Utilisation:
    conteneurs: list = field(default_factory=list)       # noms
    en_marche: list = field(default_factory=list)        # noms, à arrêter
    stacks: list = field(default_factory=list)           # (compose_file, compose_dir)
    hors_compose: list = field(default_factory=list)     # noms : refus


def utilisation(source: str, binds: Iterable, conteneurs: Iterable) -> Utilisation:
    """Conteneurs dont un montage lié est la médiathèque ou à l'intérieur."""
    resultat = Utilisation()
    noms = sorted({b.container.lstrip("/") for b in binds if sous(source, b.source)})
    par_nom = {c.name.lstrip("/"): c for c in conteneurs}
    for nom in noms:
        resultat.conteneurs.append(nom)
        c = par_nom.get(nom)
        if c is not None and c.running:
            resultat.en_marche.append(nom)
        if c is None or not c.compose_dir or not c.compose_file:
            resultat.hors_compose.append(nom)
            continue
        stack = (c.compose_file, c.compose_dir)
        if stack not in resultat.stacks:
            resultat.stacks.append(stack)
    return resultat


def destination_pour(point: str) -> str:
    return posixpath.join(valider_point_montage(point), NOM_DOSSIER)


def garde_destination(source: str, point: str) -> str | None:
    """Motif de refus, ou None. Le disque d'arrivée ne doit ni contenir la
    médiathèque ni être contenu dedans."""
    try:
        source = chemin_sur(source)
        point = valider_point_montage(point)
    except ErreurMontage as exc:
        return str(exc)
    if sous(point, source) or sous(source, point):
        return f"La médiathèque est déjà sur {point}."
    return None


# ------------------------------------------------------------ commandes
def build_mesure_cmd(source: str, point: str) -> str:
    """Taille de la médiathèque, place libre et occupée à l'arrivée (octets),
    une valeur par ligne. Lecture sur geste explicite : sudo (du lit tout)."""
    s, p = chemin_sur(source), valider_point_montage(point)
    script = (f'du -sb -- "{s}" | cut -f1; '
              f'df -B1 --output=avail,used -- "{p}" | tail -1')
    return f"sudo sh -c {shlex.quote(script)}"


@dataclass
class Mesure:
    taille: int = 0
    libre: int = 0
    utilise: int = 0


def parse_mesure(texte: str) -> Mesure | None:
    nombres = re.findall(r"\d+", _norme(texte))
    if len(nombres) < 3:
        return None
    return Mesure(int(nombres[0]), int(nombres[1]), int(nombres[2]))


# Marge : rsync, inodes, fichiers temporaires. 5 % de la taille, 1 Go au moins.
def place_suffisante(mesure: Mesure) -> bool:
    marge = max(mesure.taille // 20, 1 << 30)
    return mesure.libre >= mesure.taille + marge


def build_arret_cmd(noms: Iterable[str]) -> str:
    noms = list(noms)
    return "docker stop " + " ".join(shlex.quote(n) for n in noms) if noms else ""


def build_redemarrage_cmd(noms: Iterable[str]) -> str:
    noms = list(noms)
    return "docker start " + " ".join(shlex.quote(n) for n in noms) if noms else ""


def point_declare_de(source: str, points: Iterable[str]) -> str:
    """Le point de montage déclaré (fstab) qui contient `source`, le plus
    profond, ou "" (source sur le disque système). Relecture bêta du
    21/12/2026 : si ce disque manque, `source` n'est qu'un dossier vide (ou
    recréé par Docker) du disque système — le copier ne copierait rien."""
    meilleur = ""
    for point in points or ():
        point = posixpath.normpath(_norme(point))
        if point != "/" and sous(point, source) and len(point) > len(meilleur):
            meilleur = point
    return meilleur


def _garde_source_montee(point_source: str) -> str:
    """Ligne de garde : le disque qui porte la médiathèque est bien monté."""
    if not point_source:
        return ""
    ps = chemin_sur(point_source)
    return (f'mountpoint -q "{ps}" || {{ echo "Refus : le disque de la médiathèque '
            f'n’est pas monté sur {ps} (le dossier est vide ou ne contient que ce '
            f'qui a été écrit en son absence)." >&2; exit {CODE_REFUS}; }}')


def _script_copie(s: str, d: str, p: str, reprise: bool, ignorer: str = "",
                  monte_source: bool = False, point_source: str = "") -> str:
    """Garde puis copie en arrière-plan (unité transitoire) de `s/` vers `d/`,
    `d` étant sur le disque monté en `p`. `ignorer` : nom toléré dans une
    arrivée « vide » (lost+found d'un ext4 neuf). `point_source` : point
    déclaré du disque qui porte `s`, qui doit être monté."""
    r = CODE_REFUS
    # Sans guillemets internes : déjà entre guillemets doubles, et les chemins
    # sont sûrs (`chemin_sur`, `valider_point_montage`).
    copie = (f"rsync -aHAX --numeric-ids {s}/ {d}/; "
             f"echo \\$? > {FICHIER_CODE}")
    contenu = f'ls -A "{d}"' + (f" | grep -vx {ignorer}" if ignorer else "")
    return "\n".join(ligne for ligne in [
        f'command -v rsync >/dev/null || {{ echo "Refus : rsync n’est pas installé '
        f'(sudo apt install rsync)." >&2; exit {r}; }}',
        f'[ -d "{s}" ] || {{ echo "Refus : {s} introuvable." >&2; exit {r}; }}',
        (f'mountpoint -q "{s}" || {{ echo "Refus : aucun disque monté sur {s}." >&2; '
         f'exit {r}; }}') if monte_source else "",
        _garde_source_montee(point_source),
        f'mountpoint -q "{p}" || {{ echo "Refus : aucun disque monté sur {p}." >&2; exit {r}; }}',
        "" if reprise else (
            f'if [ -e "{d}" ] && [ -n "$({contenu})" ]; then '
            f'echo "Refus : {d} n’est pas vide." >&2; exit {r}; fi'),
        f"if systemctl is-active --quiet {UNITE}.service; then "
        f'echo "Refus : une copie est déjà en cours." >&2; exit {r}; fi',
        f"rm -f {FICHIER_CODE}",
        f'mkdir -p "{d}"',
        f'systemd-run --unit={UNITE} --collect --quiet sh -c "{copie}"',
    ] if ligne)


def build_copie_cmd(source: str, point: str, reprise: bool = False,
                    point_source: str = "") -> str:
    """Lance la copie en arrière-plan (unité transitoire), après la garde :
    source = un dossier, arrivée = un disque monté, dossier d'arrivée absent
    ou vide, aucune copie déjà en cours. Rend la main tout de suite.

    `reprise` : relance après une copie interrompue — le dossier d'arrivée
    contient alors NOTRE copie partielle, rsync complète ce qui manque."""
    s = chemin_sur(source)
    p = valider_point_montage(point)
    script = _script_copie(s, destination_pour(p), p, reprise, point_source=point_source)
    return f"sudo sh -c {shlex.quote(script)}"


def build_suivi_cmd(point: str) -> str:
    """État de la copie (lecture sans sudo, toutes les quelques secondes) :
    unité active ?, code de fin s'il existe, place occupée à l'arrivée."""
    p = valider_point_montage(point)
    script = (
        f'printf "etat=%s\\n" "$(systemctl is-active {UNITE}.service 2>/dev/null)"; '
        f'printf "code=%s\\n" "$(cat {FICHIER_CODE} 2>/dev/null)"; '
        f'printf "utilise=%s\\n" "$(df -B1 --output=used -- "{p}" | tail -1 | tr -d " ")"; '
        "exit 0"
    )
    return f"sh -c {shlex.quote(script)}"


EN_COURS, REUSSIE, ECHOUEE = "en_cours", "reussie", "echouee"


@dataclass
class Suivi:
    etat: str = ""          # EN_COURS, REUSSIE, ECHOUEE, "" (inconnu)
    code: int | None = None
    utilise: int = 0


def parse_suivi(texte: str) -> Suivi:
    valeurs = {}
    for ligne in _norme(texte).replace("\r", "").split("\n"):
        cle, egal, valeur = ligne.partition("=")
        if egal:
            valeurs[cle.strip().lower()] = valeur.strip()
    suivi = Suivi()
    try:
        suivi.utilise = int(valeurs.get("utilise") or 0)
    except ValueError:
        suivi.utilise = 0
    code = valeurs.get("code", "")
    if code.isdigit():
        suivi.code = int(code)
        suivi.etat = REUSSIE if suivi.code == 0 else ECHOUEE
    elif valeurs.get("etat", "").lower() in ("active", "activating"):
        suivi.etat = EN_COURS
    elif valeurs.get("etat"):
        # Unité finie sans code noté (arrêtée, machine redémarrée) : échec.
        suivi.etat = ECHOUEE
    return suivi


def build_verification_cmd(source: str, point: str, point_source: str = "") -> str:
    """Simulation rsync (`-n`) : elle ne doit plus rien trouver à copier.
    Échoue (code 1) en citant les premiers écarts sinon. `point_source` : le
    disque de départ doit être monté — sinon une source vide « vérifie » tout."""
    s, d = chemin_sur(source), destination_pour(point)
    garde = _garde_source_montee(point_source)
    script = (
        f'ecarts=$(rsync -aHAXn --numeric-ids --itemize-changes "{s}/" "{d}/") || exit 1; '
        + (garde + "; " if garde else "")
        + 'if [ -n "$ecarts" ]; then echo "Copie incomplète, par exemple :" >&2; '
        'printf "%s\\n" "$ecarts" | head -5 >&2; exit 1; fi'
    )
    return f"sudo sh -c {shlex.quote(script)}"


def build_bascule_cmd(compose_file: str, compose_dir: str, source: str, point: str) -> str:
    """Remplace le chemin de la médiathèque dans le(s) compose de la stack et
    dans son .env, chacun copié d'abord en `<fichier>.avant-deplacement-
    mediatheque` (jamais écrasé). Seuls « <source>/… » et « <source>:… » sont
    remplacés, ou le chemin en fin de ligne (.env) : /x/mediatheque2 n'est
    pas /x/mediatheque."""
    s, d = chemin_sur(source), destination_pour(point)
    dossier = chemin_sur(compose_dir)
    fichiers = [chemin_sur(f) for f in str(compose_file).split(",") if f.strip()]
    if not fichiers:
        raise ErreurMediatheque("Fichier compose inconnu.")
    fichiers.append(posixpath.join(dossier, ".env"))
    lignes = ["set -e"]
    for f in fichiers:
        lignes.append(
            f'if [ -f "{f}" ] && grep -qE "{_motif_grep(s)}" "{f}"; then '
            f'[ -e "{f}{SUFFIXE_AVANT}" ] || cp -p "{f}" "{f}{SUFFIXE_AVANT}"; '
            f'sed -i -E "{_substitution(s, d)}" "{f}"; fi'
        )
    return f"sudo sh -c {shlex.quote(chr(10).join(lignes))}"


def build_retour_cmd(compose_file: str, compose_dir: str, source: str, point: str) -> str:
    """Inverse de `build_bascule_cmd` (abandon après une bascule partielle,
    relecture du 26/11/2026) : remet le chemin d'origine là où le nouveau a
    été écrit. Pas de copie « .avant- » restaurée : elle peut dater d'un
    ancien déplacement et effacerait des modifications faites depuis. Le
    dossier d'arrivée est neuf : aucun compose ne le citait avant."""
    s, d = chemin_sur(source), destination_pour(point)
    dossier = chemin_sur(compose_dir)
    fichiers = [chemin_sur(f) for f in str(compose_file).split(",") if f.strip()]
    if not fichiers:
        raise ErreurMediatheque("Fichier compose inconnu.")
    fichiers.append(posixpath.join(dossier, ".env"))
    lignes = ["set -e"]
    for f in fichiers:
        lignes.append(
            f'if [ -f "{f}" ] && grep -qE "{_motif_grep(d)}" "{f}"; then '
            f'sed -i -E "{_substitution(d, s)}" "{f}"; fi'
        )
    return f"sudo sh -c {shlex.quote(chr(10).join(lignes))}"


# Caractères qui prolongent un chemin : devant la médiathèque, l'un d'eux veut
# dire qu'on est au milieu d'un AUTRE chemin (/srv/x/mediatheque n'est pas
# /x/mediatheque). Relecture du 26/11/2026 : la borne de gauche manquait.
_CAR_CHEMIN = "A-Za-z0-9._/-"


def _motif_sed(chemin: str) -> str:
    # Le « . » est le seul caractère autorisé qui compte pour une regex.
    return chemin.replace(".", "\\.")


def _motif_grep(chemin: str) -> str:
    return f"(^|[^{_CAR_CHEMIN}]){_motif_sed(chemin)}([:/]|$)"


def _substitution(avant: str, apres: str) -> str:
    """Expression sed -E : `avant` remplacé par `apres`, bornes gardées."""
    return f"s#(^|[^{_CAR_CHEMIN}]){_motif_sed(avant)}([:/]|$)#\\1{apres}\\2#g"


def resume_plan(source: str, point: str, usage: Utilisation, mesure: Mesure | None) -> str:
    from modules.disque import human_size

    def taille(octets: int) -> str:
        return human_size(octets).replace(".", ",")      # virgule française

    d = destination_pour(point)
    morceaux = [f"Copier la médiathèque {source} vers {d}"]
    if mesure is not None:
        morceaux[0] += f" ({taille(mesure.taille)})"
    morceaux[0] += "."
    if usage.en_marche:
        morceaux.append(
            f"Pendant la copie, {', '.join(usage.en_marche)} sont arrêtés : plus rien "
            "n'y écrit. Une copie longue continue sur le serveur même si l'appli "
            "est fermée ou la connexion coupée."
        )
    morceaux.append(
        "Ensuite : vérification de la copie, remplacement du chemin dans le "
        "compose des stacks concernées (une copie « .avant-deplacement-"
        "mediatheque » est gardée), puis redémarrage des applications. Dans les "
        "conteneurs, rien ne change (/media, /data…) : Jellyfin et les *arr "
        "retrouvent leur bibliothèque."
    )
    morceaux.append(
        f"L'ancienne médiathèque {source} reste intacte : supprimez-la vous-même "
        "quand vous aurez vérifié que tout fonctionne."
    )
    return "\n\n".join(morceaux)


# ═══════════════════════════════ Remplacer un disque de données par un autre
# (26/11/2026, idée de Yannis) Quand la médiathèque (ou toute autre donnée) a
# son PROPRE disque, le plus simple est la substitution : copier tout le
# disque sur le nouveau, démonter les deux, déclarer le nouveau au même point
# de montage (l'ancienne ligne de fstab est commentée, jamais supprimée).
# Aucun compose ne change, et l'ancien disque reste intact : c'est une copie de
# sécurité jusqu'à ce qu'on le reformate. Même unité de copie et même suivi
# que le déplacement de la médiathèque (une seule copie à la fois).
MODE_REMPLACEMENT = "remplacement"


def garde_remplacement(source: str, cible: str) -> str | None:
    """Deux points de montage distincts, ni l'un dans l'autre."""
    try:
        source = valider_point_montage(source)
        cible = valider_point_montage(cible)
    except ErreurMontage as exc:
        return str(exc)
    if sous(source, cible) or sous(cible, source):
        return "Le nouveau disque ne peut pas être monté dans l'ancien (ni l'inverse)."
    return None


def build_copie_disque_cmd(source: str, cible: str, reprise: bool = False) -> str:
    """Copie tout le contenu du disque monté en `source` vers celui monté en
    `cible`, qui doit être vide (à part lost+found)."""
    motif = garde_remplacement(source, cible)
    if motif:
        raise ErreurMediatheque(motif)
    s, c = valider_point_montage(source), valider_point_montage(cible)
    script = _script_copie(s, c, c, reprise, ignorer="lost+found", monte_source=True)
    return f"sudo sh -c {shlex.quote(script)}"


def build_verification_disque_cmd(source: str, cible: str) -> str:
    s, c = valider_point_montage(source), valider_point_montage(cible)
    script = (
        f'ecarts=$(rsync -aHAXn --numeric-ids --itemize-changes "{s}/" "{c}/") || exit 1; '
        'if [ -n "$ecarts" ]; then echo "Copie incomplète, par exemple :" >&2; '
        'printf "%s\\\\n" "$ecarts" | head -5 >&2; exit 1; fi'
    )
    return f"sudo sh -c {shlex.quote(script)}"


def build_demarrer_conteneurs_cmd(noms: Iterable[str]) -> str:
    """Docker d'abord (il a pu s'arrêter s'il attendait l'ancien disque), puis
    les conteneurs arrêtés pour la copie. Sans effet sur ce qui tourne déjà."""
    noms = list(noms)
    cmd = "sudo systemctl start docker.service"
    if noms:
        cmd += " && " + build_redemarrage_cmd(noms)
    return cmd


# Reprise d'un remplacement dont les deux disques ont été démontés (relecture
# du 26/11/2026) : entre-temps, le serveur a pu redémarrer (l'ancien disque est
# alors remonté par sa ligne, et des applications y ont peut-être écrit), ou
# quelqu'un a remonté un disque à la main. Jamais de montage par-dessus.
REPRISE_DECLARER = "declarer"              # fstab vise l'ancien, rien de monté
REPRISE_MONTER = "monter_relancer"         # fstab vise le nouveau, rien de monté
REPRISE_RELANCER = "relancer"              # fstab vise le nouveau, déjà monté
REPRISE_DEMONTER = "demonter_nouveau"      # seul le nouveau a été remonté
REPRISE_RECOPIER = "recopier"              # l'ancien a été remonté : recopier
REPRISE_REFUS = "refus"                    # autre chose est monté sur le point


def decision_reprise(fstab_vise_nouveau: bool, uuid_sur_source: str | None,
                     uuid_nouveau: str, cible_montee: bool) -> str:
    """`uuid_sur_source` : UUID de ce qui est monté sur le point de l'ancien
    disque (None : rien, "" : inconnu). `cible_montee` : quelque chose est
    monté sur le point provisoire du nouveau disque."""
    nouveau = _norme(uuid_nouveau).lower()
    sur_source = None if uuid_sur_source is None else _norme(uuid_sur_source).lower()
    if fstab_vise_nouveau:
        if sur_source is None:
            return REPRISE_MONTER
        if nouveau and sur_source == nouveau:
            return REPRISE_RELANCER
        return REPRISE_REFUS
    if sur_source is None:
        # L'ancien est resté démonté : personne n'a pu y écrire depuis la
        # vérification. Seul le nouveau, remonté, est à redémonter.
        return REPRISE_DEMONTER if cible_montee else REPRISE_DECLARER
    return REPRISE_RECOPIER


def ligne_fstab_vise(source_fstab: str, uuid: str) -> bool:
    """La source d'une ligne de fstab (`UUID=…`, `/dev/disk/by-uuid/…`)
    désigne-t-elle ce UUID ?"""
    uuid = _norme(uuid).lower()
    source = _norme(source_fstab).replace('"', "").lower()
    return bool(uuid) and source in (f"uuid={uuid}", f"/dev/disk/by-uuid/{uuid}")


def retablir_ligne(texte: str, brute: str, signature: str, date: str) -> str:
    """Remet en fin de fichier une copie de l'ancienne ligne (abandon d'un
    remplacement déjà déclaré). La ligne du nouveau disque doit avoir été
    commentée avant : deux lignes actives sur un même point, jamais."""
    from core.montages import _avec_saut_final, parse_fstab

    brute = _norme(brute)
    lignes = parse_fstab(brute + "\n")
    if len(lignes) != 1:
        raise ErreurMediatheque("L'ancienne ligne de /etc/fstab est illisible.")
    point = lignes[0].point
    for ligne in parse_fstab(texte):
        if ligne.point == point:
            raise ErreurMediatheque(
                f"{point} est déjà déclaré (ligne {ligne.index + 1} de /etc/fstab)."
            )
    ajout = f"# Ancien disque rétabli par {signature} le {date}\n{brute}\n"
    base = _avec_saut_final(texte)
    return base + ("\n" if base and not base.endswith("\n\n") else "") + ajout
