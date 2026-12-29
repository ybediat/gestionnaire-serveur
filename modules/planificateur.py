"""modules/planificateur.py — page « Sauvegardes », onglet « Planning » (brique 15).

L'appli est une GUI, pas un démon : elle ne peut pas lancer les sauvegardes
elle-même à intervalle régulier. L'automatisation vit donc SUR LE SERVEUR :

  1. l'appli GÉNÈRE un script shell de sauvegarde (à partir de la config, en
     réutilisant les constructeurs de la brique 04) et l'INSTALLE côté serveur ;
  2. l'appli gère UNE entrée cron de l'utilisateur SSH qui lance ce script ;
  3. l'appli MONTRE l'état : planifié ou non, horaire, dernière exécution.

Le script tourne en tant que l'utilisateur SSH, écrit sur la destination active
(brique 10, sinon `backup_dir`) et REFUSE d'écrire si elle n'est pas montée.

Contenu couvert (brique 17) : les SOURCES DE SAUVEGARDE cochées du registre
(`core/backup_sources.py`) — pour chacune : maintenance nommée éventuelle,
archive de fichiers, dump global Postgres (`pg_dumpall`, comptes de la
brique 11) et/ou UNE composante « autre base » (MariaDB/MongoDB/Redis/
InfluxDB, briques 48/54/55, unifiées derrière `composante_autre_base` par la
brique 56/57), avec rétentions PAR COMPOSANTE. Règle absolue : le
script tourne sans surveillance et le coffre de secrets reste sur le PC — sont
acceptés (`refus_compte_auto`, Postgres uniquement) un compte SANS mot de
passe (confiance locale via `docker exec`) ou un compte dont le mot de passe
est lu dans l'ENVIRONNEMENT DU CONTENEUR (`mdp_env`, ex. `POSTGRES_PASSWORD`
injectée par le compose : le secret y vit déjà, `$VAR` est résolu par le
shell du conteneur). Les quatre moteurs de l'« autre base » suivent le même
principe SANS l'équivalent — leur `mdp_env`/`token_env` n'a pas d'autre
source que l'environnement du conteneur, donc rien à refuser (Mongo/Redis le
passent en argument `--password`/`-a "$VAR"`, faute de variable dédiée comme
`MYSQL_PWD`/`PGPASSWORD` — même garantie : jamais vu par l'appli). Dans tous
les cas, aucun secret n'est jamais écrit côté serveur ni dans la crontab ;
les dumps Postgres dont le mot de passe ne vit que dans le coffre restent
possibles MANUELLEMENT (brique 04, secret fourni par stdin au moment du clic).

Sûreté (reprend la brique 04) : maintenance toujours rétablie (`trap … EXIT`),
aucune commande interdite (`rm -r`, `prune`), contrôle du montage avant écriture,
verrou `flock` contre les exécutions simultanées (cron × « Lancer maintenant »),
codes retour fiables malgré les pipelines (tar czf sans pipe ; code de
`pg_dumpall` capturé dans un fichier), intégrité `gzip -t`, rétention par
catégorie SEULEMENT si sa sauvegarde vient de réussir, installation du script +
modification de crontab passées par `confirm_action` montrant le contenu exact.
La crontab de l'appli vit dans un bloc délimité par marqueurs : on ne touche
QUE notre bloc.

Fonctions pures (sans Qt), testées par `tests/test_planificateur.py`.

Le module expose `get_page()` : la fenêtre principale le découvre par importlib.
"""
from __future__ import annotations

import json
import posixpath
import shlex
from collections import namedtuple
from dataclasses import dataclass
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from common_styles import COLORS, apply_button_style_to_widget
from ui.helpers import (
    FlowLayout, StreamConsole, ZoneDefilante, carte, confirm_action,
    show_error, texte_carte,
)

# Constructeurs réutilisés de la brique 04 (dépendance dure de la brique 15),
# comptes Postgres de la brique 11 et registre des sources de la brique 17.
from core import backup_config, backup_manifest, backup_sources, kuma, pg_accounts
from core import programme_serveur, reprise_programme, restauration_suivi
from modules import fiche_programme
from core import fraicheur_sauvegarde
from core.backup_config import build_verif_ecriture_cmd, message_droits
from core.backup_distant import (
    build_push_cmd,
    cible_distante,
    dossiers_a_repliquer,
    ligne_ecrire_etat_envoi,
)
from modules.backups import (
    all_filename,
    autre_base_filename,
    build_autre_base_dump_stream_cmd,
    build_find_cmd,
    build_archive_source_cmd,
    build_mariadb_dump_stream_cmd,
    build_pg_dumpall_stream_cmd,
    build_rm_cmd,
    composante_autre_base,
    is_within_backup_dir,
    libelle_moteur_autre_base,
    maria_filename,
    parse_find_listing,
    regles_rotation,
    rotation_a_supprimer,
)
from core.fraicheur_sauvegarde import MARGE_JOURS, intervalle_max_jours
from core.backup_storage import (
    build_dossier_interne_check_cmd,
    destination_sauvegarde,
    lignes_verrou_applications,
)

# Pilotage de la maintenance Nextcloud — brique 03. Absente : pas de maintenance.
try:
    from modules.nextcloud import build_occ_cmd
except ImportError:  # pragma: no cover - dépend de la présence de la brique 03
    build_occ_cmd = None

# Vue minimale d'une destination (compatible avec disque.Destination).
_Dest = namedtuple("_Dest", "dir kind avert check_cmd")

# Emplacements serveur (résolus à l'installation ; `$HOME` obtenu via echo "$HOME").
SERVER_BASE_REL = ".local/share/gestionnaire-serveur"
SCRIPT_NAME = "sauvegarde.sh"
LOG_NAME = "sauvegarde.log"
STATUT_NAME = "derniere.json"

# Marqueur du bloc géré dans la crontab (identique en tête et en pied : l'appli
# ne touche QUE ce bloc, sans jamais écraser les autres lignes de l'utilisateur).
MARQUEUR = "gestionnaire-serveur : sauvegarde auto (ne pas éditer)"

# Jeton de destination : les constructeurs de la 04 passent `dest` par
# `shlex.quote`, ce qui empêcherait l'expansion d'une variable shell (`$NC_DEST`).
# On leur donne donc un jeton neutre (aucun métacaractère → non quoté), qu'on
# remplace ensuite par la variable shell voulue.
_TOKEN_NC_DEST = "PLACEHOLDERNCDEST"

# Jours de la semaine (libellé, numéro cron : dim=0 … sam=6) dans l'ordre d'affichage.
_JOURS = [("Lun", 1), ("Mar", 2), ("Mer", 3), ("Jeu", 4), ("Ven", 5), ("Sam", 6), ("Dim", 0)]
_JOURS_FR = {0: "dim", 1: "lun", 2: "mar", 3: "mer", 4: "jeu", 5: "ven", 6: "sam"}
# Ordre « lun→dim » pour la mise en forme lisible.
_ORDRE_SEMAINE = [1, 2, 3, 4, 5, 6, 0]

# Bandeau affiché quand le journal ou une exécution manuelle du script auto
# porte les avertissements attendus de `--ignore-failed-read` (voir
# `core.backup_config.contient_avertissements_lecture`). Le script auto — que
# ce soit via cron ou via « Lancer maintenant » sur CETTE page — tourne
# TOUJOURS sans sudo (pas de terminal pour saisir un mot de passe) : ce
# bandeau pointe donc vers l'autre page (Sauvegardes → Mes applications), seul endroit
# qui demande le mot de passe sudo pour cette archive.
_BANDEAU_AVERTISSEMENT_LECTURE = (
    f"<span style='color:{COLORS['warning']};'>⚠ Les lignes « tar: … Permission "
    "denied » ci-dessus sont attendues : ce script tourne sans sudo (cron n'a pas de "
    "terminal pour saisir un mot de passe), donc les fichiers appartenant à root "
    "(.env des stacks, certificats NPM, clé WireGuard…) ne peuvent pas être lus — "
    "l'archive de configuration reste incomplète mais le résultat OK est correct. "
    "« Lancer maintenant » sur CETTE page rejoue ce même script sans sudo : pour une "
    "archive complète, allez sur la page Sauvegardes, onglet Mes applications, "
    "ligne « Configuration du serveur », bouton « Sauvegarder » : cette action-là "
    "demande le mot de passe sudo.</span>"
)


# ============================================================================
#                          FONCTIONS PURES (testables)
# ============================================================================
@dataclass
class Statut:
    """Dernière exécution lue dans `derniere.json` (date lisible + code retour)."""

    date: str
    code: int | None


def _jours_liste(jours) -> list[int]:
    """Normalise des jours (chaîne « 1,4 » ou itérable d'entiers) → liste triée.

    Ignore les valeurs illisibles et hors 0-6, déduplique et trie.
    """
    if isinstance(jours, str):
        items = [p.strip() for p in jours.split(",") if p.strip()]
    else:
        items = list(jours)
    nums: list[int] = []
    for it in items:
        try:
            n = int(it)
        except (ValueError, TypeError):
            continue
        if 0 <= n <= 6:
            nums.append(n)
    return sorted(set(nums))


def _jours_cron(jours) -> str:
    """Champ « jour de semaine » d'une expression cron (« * » si aucun jour)."""
    nums = _jours_liste(jours)
    return ",".join(str(n) for n in nums) if nums else "*"


def expression_cron(minute, heure, jours) -> str:
    """Expression cron « minute heure * * jours » (ex. « 0 3 * * 1,4 »)."""
    return f"{int(minute)} {int(heure)} * * {_jours_cron(jours)}"


def format_jours_fr(jours) -> str:
    """Jours lisibles pour le bandeau (« lun + jeu », « tous les jours »)."""
    nums = _jours_liste(jours)
    if not nums:
        return "tous les jours"
    return " + ".join(_JOURS_FR[n] for n in _ORDRE_SEMAINE if n in nums)


def _mountpoint_cmd(directory: str) -> str:
    """Contrôle « répertoire monté » de repli quand la destination n'en fournit pas."""
    return f"mountpoint -q {shlex.quote(directory)}"


def refus_compte_auto(compte) -> str | None:
    """Motif (français) empêchant d'utiliser ce compte Postgres SANS surveillance.

    None = compte utilisable en sauvegarde automatique : aucun compte (rôle par
    défaut du conteneur), compte sans mot de passe (confiance locale), ou compte
    dont le mot de passe est lu dans l'ENVIRONNEMENT DU CONTENEUR (`mdp_env` —
    le secret y vit déjà, rien de nouveau n'est écrit côté serveur). Refusé :
    un compte dont le secret ne vit que dans le coffre du PC — le script cron
    tourne seul sur le serveur, fournir ce secret imposerait de l'écrire en
    clair côté serveur, ce que l'appli s'interdit.
    """
    if compte is None or not compte.requiert_mdp or compte.mdp_env:
        return None
    return (
        f"Le compte Postgres « {compte.libelle or compte.id} » exige un mot de "
        "passe mémorisé seulement sur ce PC : impossible en sauvegarde automatique "
        "sans stocker ce secret en clair sur le serveur (les mots de passe mémorisés restent "
        "sur ce PC et le script cron tourne seul, appli fermée).\n\n"
        "Deux solutions : choisissez un compte en confiance locale (sans mot de "
        "passe), ou renseignez sur le compte la « variable d'environnement » du "
        "conteneur qui contient déjà ce mot de passe (ex. POSTGRES_PASSWORD "
        "définie par votre compose) — le secret reste alors dans le conteneur. "
        "Les dumps avec mot de passe saisi restent possibles manuellement."
    )


def _sources_actives(sources) -> list:
    """Sources cochées pour la sauvegarde automatique (champ `auto`)."""
    return [s for s in sources if s.auto]


def _resume_composante_autre(source) -> list[str]:
    """« dump MariaDB »/« dump MongoDB »/… pour le résumé en tête du script,
    ou liste vide si la source n'a pas de composante « autre base » (brique 56)."""
    moteur, _ = composante_autre_base(source)
    return [f"dump {libelle_moteur_autre_base(moteur)}"] if moteur is not None else []


def motifs_morceaux(source) -> list[str]:
    """Motifs des fichiers qu'un jeu de cette source produit AVANT le paquet.

    Ils ne survivent seuls que si le jeu est resté incomplet : c'est sur eux
    que joue la rétention « morceaux orphelins » du script. Mêmes noms que ceux
    écrits par `generer_script` (et par la page Sauvegardes).
    """
    motifs: list[str] = []
    if source.archive is not None or source.archive_hote is not None:
        motifs.append(f"{source.id}_*.tar.gz")
    if source.base is not None:
        motifs.append(all_filename("*"))
    moteur, _spec = composante_autre_base(source)
    if moteur is not None:
        motifs.append(autre_base_filename(moteur, "*"))
    return motifs


def _pour_commentaire(texte: str) -> str:
    """Texte libre rendu sûr dans un commentaire `#` du script : un retour à
    la ligne en sortirait et deviendrait une commande."""
    return " ".join(str(texte).splitlines())


def generer_script(config, destination, sources, comptes) -> str:
    """Produit le texte du script `/bin/sh` de sauvegarde automatique.

    Structure : en-tête « ne pas éditer », `set -u`, verrou `flock` puis rotation
    du journal AVANT le `trap` (un abandon pour verrou occupé ne doit pas écraser
    `derniere.json`), résolution de l'horodatage À L'EXÉCUTION (`date` — sinon
    toutes les archives auraient le même nom et la rétention n'aurait aucun
    sens), contrôle du montage de la destination (refus si absente), puis UN BLOC
    PAR SOURCE ACTIVE (brique 17) : maintenance ON (si définie) → archive → dump
    global Postgres → dump « autre base » (brique 57 : MariaDB/MongoDB/Redis/
    InfluxDB via `composante_autre_base`, une source n'en portant jamais plus
    d'une) → maintenance OFF, pour que fichiers et base d'une même application
    restent cohérents. Rétention « garder N » PAR COMPOSANTE (archive / dumps —
    Postgres ET l'« autre base » PARTAGENT `retention_base`, une source
    n'ayant en pratique qu'un seul des deux) et SEULEMENT si sa sauvegarde
    vient de réussir, puis écriture de `derniere.json` via `trap … EXIT`.

    Codes retour fiables : `tar czf` dans le conteneur (aucun pipe) et code de
    `pg_dumpall`/`mariadb-dump` capturé dans un fichier (celui du pipeline
    serait celui de gzip) ; MongoDB/Redis/InfluxDB n'ont pas ce problème (pas
    de pipe externe, leur propre code retour suffit — voir
    `build_autre_base_dump_stream_cmd`). Intégrité vérifiée par `gzip -t` dans
    tous les cas, fichier partiel supprimé en échec.

    `sources` : les SourceSauvegarde du registre (seules celles avec `auto` sont
    prises) ; `comptes` : les PgAccount de la brique 11. Une source dont le
    compte n'est pas utilisable sans surveillance est REFUSÉE (`ValueError`) :
    aucun secret ne doit jamais figurer dans ce script (`refus_compte_auto`).
    """
    dest_dir = destination.dir
    # Destination interne : un dossier ordinaire, jamais un point de montage
    # (`mountpoint -q` y échouait chaque nuit). Les autres sans garde fournie
    # gardent le contrôle de montage.
    if destination.check_cmd:
        check_cmd = destination.check_cmd
    elif getattr(destination, "kind", "") == "interne":
        check_cmd = build_dossier_interne_check_cmd(dest_dir)
    else:
        check_cmd = _mountpoint_cmd(dest_dir)
    actives = _sources_actives(sources)

    # Contrôle des comptes AVANT toute écriture : sans mot de passe ou mdp_env.
    for source in actives:
        if source.base is not None and source.base.compte:
            compte = pg_accounts.trouver(comptes, source.base.compte)
            refus = refus_compte_auto(compte)
            if refus:
                raise ValueError(f"Source « {source.libelle or source.id} » — {refus}")

    occ_on = build_occ_cmd(config, ["maintenance:mode", "--on"]) if build_occ_cmd else ""
    occ_off = build_occ_cmd(config, ["maintenance:mode", "--off"]) if build_occ_cmd else ""

    contenu = " + ".join(
        (s.libelle or s.id)
        + " ("
        + " + ".join(
            (["archive"] if (s.archive is not None or s.archive_hote is not None) else [])
            + (["dump global"] if s.base is not None else [])
            + _resume_composante_autre(s)
        )
        + ")"
        for s in actives
    ) or "(aucune source)"

    lignes: list[str] = []
    add = lignes.append
    barre = "# " + "=" * 62
    add("#!/bin/sh")
    add(barre)
    add("#  Sauvegarde automatique — Gestionnaire Serveur")
    add("#  Fichier GÉNÉRÉ AUTOMATIQUEMENT — NE PAS ÉDITER À LA MAIN.")
    add("#  (Réinstaller la planification depuis l'appli remplace ce fichier.)")
    add(programme_serveur.LIGNE_VERSION)
    add(f"#  Sources : {_pour_commentaire(contenu)}.")
    add("#  Postgres/MariaDB : compte en confiance locale ou mot de passe résolu DANS")
    add("#  le conteneur ($VAR) — aucune valeur de secret n'est écrite dans ce fichier.")
    add(barre)
    add("set -u")
    add("")
    add(f"DEST={shlex.quote(dest_dir)}")
    add('BASE="$HOME/' + SERVER_BASE_REL + '"')
    add(f'STATUT="$BASE/{STATUT_NAME}"')
    add(f'LOGF="$BASE/{LOG_NAME}"')
    add('TS="$(date +%Y%m%d-%H%M%S)"   # même format que format_timestamp')
    add("CODE=0")
    add("MAINT_ON=0")
    add("")
    add("log() { echo \"[$(date '+%d/%m/%Y %H:%M:%S')] $*\"; }")
    add("")
    add("# Remet Nextcloud hors maintenance (seulement si on l'y a mis).")
    add("maintenance_off() {")
    if occ_off:
        # Relecture du 21/12/2026 : `|| true` affichait « maintenance OFF »
        # même quand Nextcloud y restait. L'échec se dit et compte.
        add('    if [ "$MAINT_ON" = 1 ]; then')
        add("        MAINT_ON=0")
        add(f"        if {occ_off}; then")
        add('            log "Nextcloud : maintenance OFF"')
        add("        else")
        add('            log "ERREUR : Nextcloud reste en maintenance"')
        add("            CODE=1")
        add("        fi")
        add("    fi")
    else:
        add("    :")
    add("}")
    add("")
    add("# Exécuté à la sortie (normale, échec OU signal) : maintenance rétablie")
    add("# et statut écrit dans tous les cas.")
    add("finish() {")
    add("    ec=$?")
    add("    maintenance_off")
    add('    printf \'{"date": "%s", "code": %s}\\n\' "$(date \'+%d/%m/%Y %H:%M\')" "$ec" > "$STATUT" 2>/dev/null || true')
    add("}")
    add("")
    add('mkdir -p "$BASE" 2>/dev/null || true')
    add("")
    add("# --- Verrou anti-chevauchement (cron × « Lancer maintenant ») ---")
    add("# Avant le trap : un abandon ici ne doit PAS écraser derniere.json.")
    add('exec 9> "$BASE/sauvegarde.lock"')
    add("if ! flock -n 9; then")
    add(f'    log "{MESSAGE_DEJA_EN_COURS}"')
    add("    exit 0")
    add("fi")
    add("")
    add("# --- Rotation du journal (cron écrit en append, jamais purgé sinon) ---")
    add('if [ -f "$LOGF" ] && [ "$(wc -c < "$LOGF")" -gt 1048576 ]; then')
    add('    cp -f "$LOGF" "$LOGF.old" 2>/dev/null || true')
    add('    : > "$LOGF" 2>/dev/null || true')
    add("fi")
    add("")
    add("trap finish EXIT")
    add("trap 'exit 130' INT TERM HUP")
    add("")
    add('log "== Démarrage de la sauvegarde automatique =="')
    add("")
    add("# --- Pas en même temps que l'envoi au coffre hors-site (mêmes applications) ---")
    for ligne in lignes_verrou_applications(
        echec=('log "ERREUR : l\'envoi au coffre occupe encore les applications. '
               'Rien n\'est sauvegardé." ; exit 1'),
        attente='log "Envoi au coffre hors-site en cours : attente de sa fin."',
    ):
        add(ligne)
    add("")
    add("# --- Contrôle du montage de la destination (refus si absente) ---")
    add(f"if ! {check_cmd}; then")
    add('    log "ERREUR : destination « $DEST » non montée ou non accessible en écriture. '
        'Rien n\'est écrit."')
    add("    exit 1")
    add("fi")
    add("")
    if actives:
        add("# --- Rétention : garder les N fichiers les plus récents, par ---")
        add("# --- composante, et SEULEMENT si sa sauvegarde vient de réussir ---")
        add("# Restreinte au sous-dossier de la source ET au motif de nommage.")
        add("retention() {")
        add('    d="$1"; motif="$2"; keep="$3"')
        add('    ls -1t "$d"/$motif 2>/dev/null | tail -n +$((keep + 1)) | while IFS= read -r f; do')
        add('        [ -f "$f" ] && rm -f -- "$f" && log "Rétention : suppression $(basename "$f")"')
        add("    done")
        add("}")
        add("")
        # Données à moitié restaurées : ni copiées, ni comptées dans la
        # rotation (sinon les bonnes sauvegardes partiraient) — relecture bêta M8.
        add("# --- Restauration inachevée : la source est sautée ---")
        for ligne in restauration_suivi.fonction_shell_marque().split("\n"):
            add(ligne)
        add("")
    for n, source in enumerate(actives, start=1):
        nom = source.libelle or source.id
        # Le libellé est saisi librement : jamais collé tel quel dans une
        # ligne exécutable (un `"` casserait tout le script, un `$(…)` serait
        # exécuté par cron). Il vit dans UNE variable citée par shlex.quote,
        # et les `log` ne font que la développer — le contenu d'une variable
        # développée n'est jamais réinterprété par le shell.
        nom_log = f"$NOM_{n}"
        nom_commentaire = _pour_commentaire(nom)
        occ = source.maintenance == "nextcloud_occ" and bool(occ_on)
        artefacts_manifest: list[dict] = []
        fichiers_manifest: list[str] = []
        codes_manifest: list[str] = []
        add("# " + "=" * 62)
        add(f"#  Source « {nom_commentaire} » (id {source.id})")
        add("# " + "=" * 62)
        add(f'DIR_{n}="$DEST/{source.id}"')
        add(f"NOM_{n}={shlex.quote(nom)}")
        add(f'mkdir -p "$DIR_{n}"')
        marques = restauration_suivi.conteneurs_source(source)
        if marques:
            add(f"if restauration_inachevee {' '.join(shlex.quote(c) for c in marques)}; then")
            add(f'    log "ERREUR : {nom_log} attend la fin d\'une restauration, rien n\'est sauvegardé"')
            add("    CODE=1")
            add("else")
        if occ:
            # Relecture du 21/12/2026 : `|| true` laissait la copie se faire
            # Nextcloud en marche, notée réussie. Maintenance refusée = source
            # sautée et notée en échec (comme l'envoi au coffre).
            add("MAINT_ON=1")
            add(f"if {occ_on}; then")
            add(f'    log "{nom_log} : maintenance ON"')
            add(f"    PRET_{n}=1")
            add("else")
            add("    MAINT_ON=0")
            add(f'    log "ERREUR : {nom_log} refuse la maintenance, rien n\'est sauvegardé"')
            add(f"    PRET_{n}=0")
            add("    CODE=1")
            add("fi")
            add(f'if [ "$PRET_{n}" = 1 ]; then')
        if source.archive is not None or source.archive_hote is not None:
            arc_name = f"{source.id}_${{TS}}.tar.gz"
            if source.archive is not None:
                chemins = shlex.split(source.archive.chemins or "config data") or ["config", "data"]
                tar_cmd = build_archive_source_cmd(
                    source.archive, _TOKEN_NC_DEST
                ).replace(_TOKEN_NC_DEST, f'"$ARC_DEST_{n}"')
                add(f"# --- Archive « {nom_commentaire} » "
                    f"({_pour_commentaire(' '.join(chemins))}) ---")
                if source.archive.mode == "arret":
                    add("# À froid : conteneur arrêté pendant l'archive, relancé par le")
                    add("# script lui-même (trap), tar GNU avec les attributs étendus.")
            else:
                # Archive de chemins hôte (brique 30) : même bloc que les autres
                # archives, seule la commande change (umask 077, inventaire,
                # exclusions — construite par core/backup_config).
                # SANS `sudo`, contrairement à la même archive lancée depuis la
                # page Sauvegardes : cron n'a pas de terminal, donc pas de mot
                # de passe possible. Sur un compte non-root, les fichiers que
                # l'utilisateur ne peut pas lire manquent — le commentaire
                # ci-dessous le dit dans le script lui-même.
                tar_cmd = backup_config.build_archive_config_cmd(
                    _TOKEN_NC_DEST,
                    source.archive_hote.chemins,
                    source.archive_hote.exclusions,
                    source.archive_hote.inventaire,
                    stacks_dir=source.archive_hote.stacks_dir,
                ).replace(_TOKEN_NC_DEST, f'"$ARC_DEST_{n}"')
                add(f"# --- Archive « {nom_commentaire} » (chemins hôte — contient des secrets) ---")
                add("# Lancée par cron, donc sans sudo : les fichiers lisibles par root")
                add("# seul (sshd_config, jail.local, .env en 0600) ne seront PAS dedans.")
                add("# Pour une archive complète, lancer la source depuis la page Sauvegardes.")
            add(f'ARC_DEST_{n}="$DIR_{n}/{arc_name}"')
            role_archive = ("fichiers" if source.archive is not None
                            else "configuration-serveur")
            artefacts_manifest.append({
                "role": role_archive, "format": "tar.gz",
                "fichier": arc_name.replace("${TS}", "__GS_TS__"),
            })
            fichiers_manifest.append(arc_name)
            codes_manifest.append(f'"$CODE_ARC_{n}" = 0')
            add(f"CODE_ARC_{n}=1")
            add(f'log "Archive {nom_log} → $ARC_DEST_{n}"')
            add("# gzip -t : une archive tronquée ne doit jamais passer pour bonne")
            add("# ni pousser une bonne archive hors de la rétention.")
            add(f'if {tar_cmd} && gzip -t "$ARC_DEST_{n}" 2>/dev/null; then')
            add(f'    log "Archive {nom_log} : OK"')
            add(f"    CODE_ARC_{n}=0")
            add("else")
            add(f'    log "ERREUR : archive {nom_log} (fichier partiel supprimé)"')
            add(f'    rm -f -- "$ARC_DEST_{n}"')
            add("    CODE=1")
            add("fi")
        if source.base is not None:
            compte = pg_accounts.trouver(comptes, source.base.compte)
            pg_user = compte.user if compte else ""
            pg_base = (compte.base_connexion or "postgres") if compte else "postgres"
            pg_env = compte.mdp_env if compte else ""
            pg_stream = build_pg_dumpall_stream_cmd(
                source.base.conteneur, pg_user,
                with_password=False, base=pg_base, password_env=pg_env,
            )
            pg_name = all_filename("${TS}")   # all_${TS}.sql.gz
            add(f"# --- Dump global Postgres « {nom_commentaire} » (aucun secret dans ce script) ---")
            if occ:
                add("# Pendant la maintenance : fichiers et base restent cohérents.")
            add(f'PG_DEST_{n}="$DIR_{n}/{pg_name}"')
            artefacts_manifest.append({
                "role": "base", "format": "postgres-sql.gz",
                "fichier": pg_name.replace("${TS}", "__GS_TS__"),
            })
            fichiers_manifest.append(pg_name)
            codes_manifest.append(f'"$CODE_PG_{n}" = 0')
            add(f'RC_PG_{n}="$BASE/.pg_rc_{n}"')
            add(f"CODE_PG_{n}=1")
            add(f'log "Dump Postgres {nom_log} → $PG_DEST_{n}"')
            add("# Le code de pg_dumpall est capturé dans un fichier : celui du")
            add("# pipeline serait celui de gzip, aveugle à un échec du dump.")
            add(f'if {{ {pg_stream}; echo $? > "$RC_PG_{n}"; }} | gzip > "$PG_DEST_{n}" '
                f'&& [ "$(cat "$RC_PG_{n}" 2>/dev/null)" = 0 ] '
                f'&& gzip -t "$PG_DEST_{n}" 2>/dev/null; then')
            add(f'    log "Dump Postgres {nom_log} : OK"')
            add(f"    CODE_PG_{n}=0")
            add("else")
            add(f'    log "ERREUR : dump Postgres {nom_log} (fichier partiel supprimé)"')
            add(f'    rm -f -- "$PG_DEST_{n}"')
            add("    CODE=1")
            add("fi")
            add(f'rm -f -- "$RC_PG_{n}"')
        if source.base_maria is not None:
            maria_stream = build_mariadb_dump_stream_cmd(
                source.base_maria.conteneur, source.base_maria.user,
                password_env=source.base_maria.mdp_env,
            )
            maria_name = maria_filename("${TS}")   # maria-all_${TS}.sql.gz
            add(f"# --- Dump MariaDB « {nom_commentaire} » (aucun secret dans ce script) ---")
            if occ:
                add("# Pendant la maintenance : fichiers et base restent cohérents.")
            add(f'MARIA_DEST_{n}="$DIR_{n}/{maria_name}"')
            artefacts_manifest.append({
                "role": "base", "format": "maria",
                "fichier": maria_name.replace("${TS}", "__GS_TS__"),
            })
            fichiers_manifest.append(maria_name)
            codes_manifest.append(f'"$CODE_MARIA_{n}" = 0')
            add(f'RC_MARIA_{n}="$BASE/.maria_rc_{n}"')
            add(f"CODE_MARIA_{n}=1")
            add(f'log "Dump MariaDB {nom_log} → $MARIA_DEST_{n}"')
            add("# Le code de mariadb-dump est capturé dans un fichier : celui du")
            add("# pipeline serait celui de gzip, aveugle à un échec du dump.")
            add(f'if {{ {maria_stream}; echo $? > "$RC_MARIA_{n}"; }} | gzip > "$MARIA_DEST_{n}" '
                f'&& [ "$(cat "$RC_MARIA_{n}" 2>/dev/null)" = 0 ] '
                f'&& gzip -t "$MARIA_DEST_{n}" 2>/dev/null; then')
            add(f'    log "Dump MariaDB {nom_log} : OK"')
            add(f"    CODE_MARIA_{n}=0")
            add("else")
            add(f'    log "ERREUR : dump MariaDB {nom_log} (fichier partiel supprimé)"')
            add(f'    rm -f -- "$MARIA_DEST_{n}"')
            add("    CODE=1")
            add("fi")
            add(f'rm -f -- "$RC_MARIA_{n}"')
        # MongoDB/Redis/InfluxDB (brique 57) : un seul bloc générique — les
        # trois compressent DÉJÀ leur propre flux (`--gzip`/`gzip -c`/
        # `tar czf -`), donc aucun pipe externe et un code retour directement
        # fiable, contrairement à Postgres/MariaDB ci-dessus (capture par
        # fichier `.rc`, seule façon de voir un pipeline `| gzip` échouer).
        moteur, spec_autre = composante_autre_base(source)
        if moteur is not None and moteur != "maria":
            prefixe_var = moteur.upper()
            libelle_autre = libelle_moteur_autre_base(moteur)
            stream_autre = build_autre_base_dump_stream_cmd(moteur, spec_autre)
            nom_autre = autre_base_filename(moteur, "${TS}")
            add(f"# --- Dump {libelle_autre} « {nom_commentaire} » (aucun secret dans ce script) ---")
            if occ:
                add("# Pendant la maintenance : fichiers et base restent cohérents.")
            add(f'{prefixe_var}_DEST_{n}="$DIR_{n}/{nom_autre}"')
            artefacts_manifest.append({
                "role": "base", "format": moteur,
                "fichier": nom_autre.replace("${TS}", "__GS_TS__"),
            })
            fichiers_manifest.append(nom_autre)
            codes_manifest.append(f'"$CODE_{prefixe_var}_{n}" = 0')
            add(f"CODE_{prefixe_var}_{n}=1")
            add(f'log "Dump {libelle_autre} {nom_log} → ${prefixe_var}_DEST_{n}"')
            add(f"# {libelle_autre} compresse lui-même son flux (pas de pipe externe")
            add("# comme pour pg_dumpall/mariadb-dump) : code retour directement fiable.")
            add(f'if {stream_autre} > "${prefixe_var}_DEST_{n}" '
                f'&& gzip -t "${prefixe_var}_DEST_{n}" 2>/dev/null; then')
            add(f'    log "Dump {libelle_autre} {nom_log} : OK"')
            add(f"    CODE_{prefixe_var}_{n}=0")
            add("else")
            add(f'    log "ERREUR : dump {libelle_autre} {nom_log} (fichier partiel supprimé)"')
            add(f'    rm -f -- "${prefixe_var}_DEST_{n}"')
            add("    CODE=1")
            add("fi")
        if occ:
            add("maintenance_off")
        if fichiers_manifest:
            # Le motif (empreintes → manifeste → paquet) reste retapé ici plutôt
            # que d'appeler build_ecrire_empreintes_cmd/build_creer_paquet_cmd
            # de backup_manifest.py : ces derniers CITENT leurs arguments
            # (`shlex.quote`) pour des VALEURS déjà connues, alors qu'ici ce
            # sont des RÉFÉRENCES shell (`$DIR_n`, `$TS`) qui doivent rester
            # non citées pour être développées à l'exécution du cron — les
            # citer romprait la substitution. Seul le motif de nommage
            # (`motif_paquet`, sans risque de citation) est donc partagé.
            nom_sha = backup_manifest.nom_empreintes(source.id, "${TS}")
            nom_manifest = backup_manifest.nom_manifeste(source.id, "${TS}")
            compte_manifest = (
                pg_accounts.trouver(comptes, source.base.compte)
                if source.base is not None else None
            )
            try:
                serveur_origine = str(config.get("host") or "")
            except (KeyError, AttributeError, TypeError):
                # Les anciens profils (et les configurations minimales) ne
                # renseignent pas toujours l'hôte. Le manifeste reste valide :
                # ce champ est informatif, jamais requis pour restaurer.
                serveur_origine = ""
            manifeste = backup_manifest.construire(
                source,
                horodatage="__GS_TS__",
                serveur=serveur_origine,
                artefacts=artefacts_manifest,
                empreintes=nom_sha.replace("${TS}", "__GS_TS__"),
                compte=compte_manifest,
            )
            json_modele = shlex.quote(backup_manifest.en_json(manifeste))
            condition = " ] && [ ".join(codes_manifest)
            args_sha = " ".join(f'"{nom_fichier}"' for nom_fichier in fichiers_manifest)
            nom_paquet = backup_manifest.nom_paquet(source.id, "${TS}")
            args_paquet = args_sha + f' "$SHA_NAME_{n}" "$MANIFEST_NAME_{n}"'
            retention_paquet = regles_rotation(source)[0].garder
            add("# Manifeste portable : publié seulement si tout le jeu est valide.")
            add(f'SHA_NAME_{n}="{nom_sha}"')
            add(f'MANIFEST_NAME_{n}="{nom_manifest}"')
            add(f'BUNDLE_NAME_{n}="{nom_paquet}"')
            add(f'if [ {condition} ]; then')
            add(f'    if (cd "$DIR_{n}" && umask 077 && sha256sum -- {args_sha} '
                f'> ".$SHA_NAME_{n}.part" && mv -- ".$SHA_NAME_{n}.part" "$SHA_NAME_{n}" '
                f'&& printf %s {json_modele} | sed "s/__GS_TS__/$TS/g" '
                f'> ".$MANIFEST_NAME_{n}.part" && mv -- ".$MANIFEST_NAME_{n}.part" '
                f'"$MANIFEST_NAME_{n}"); then')
            add(f'        log "Manifeste {nom_log} : OK"')
            add(f'        if (cd "$DIR_{n}" && tar -cf ".$BUNDLE_NAME_{n}.part" -- '
                f'{args_paquet} && tar -tf ".$BUNDLE_NAME_{n}.part" > /dev/null '
                f'&& mv -- ".$BUNDLE_NAME_{n}.part" "$BUNDLE_NAME_{n}" '
                f'&& {{ rm -f -- {args_paquet} || true; }}); then')
            add(f'            log "Paquet unique {nom_log} : OK"')
            add(f'            retention "$DIR_{n}" "{backup_manifest.motif_paquet(source.id)}" '
                f'{retention_paquet}')
            add("        else")
            add(f'            log "ERREUR : paquet unique {nom_log}"')
            add(f'            rm -f -- "$DIR_{n}/.$BUNDLE_NAME_{n}.part"')
            add("            CODE=1")
            add("        fi")
            add("    else")
            add(f'        log "ERREUR : manifeste {nom_log}"')
            add(f'        rm -f -- "$DIR_{n}/.$SHA_NAME_{n}.part" '
                f'"$DIR_{n}/.$MANIFEST_NAME_{n}.part"')
            add("        CODE=1")
            add("    fi")
            add("fi")
            # Jeu incomplet (une composante a échoué) : les morceaux réussis
            # restent hors paquet, sous leur nom d'origine. Personne ne les
            # tournait — le disque se remplissait nuit après nuit. Même
            # rétention que les paquets, motif par motif ; les `securite_*` et
            # les `.dump` faits à la main n'ont pas ces noms.
            add("# Morceaux d'un jeu incomplet restés hors paquet : même rétention.")
            for motif in motifs_morceaux(source):
                add(f'retention "$DIR_{n}" "{motif}" {retention_paquet}')
        if occ:
            add("fi")
        if marques:
            add("fi")
        add("")
    # Les applications ne sont plus touchées après ce point : le verrou commun
    # avec l'envoi au coffre est rendu AVANT la copie vers le second serveur,
    # qui peut durer des heures (contre-relecture du lot 1, 22/12/2026 : le
    # coffre attendait 2 h puis renonçait, chaque nuit).
    add("# --- Applications sauvegardées : l'envoi au coffre peut commencer ---")
    add("exec 8>&-")
    add("")
    # --- Réplication vers un second serveur (facultative, brique 59) ---
    # APRÈS toutes les sources, une fois la sauvegarde locale déjà écrite :
    # un échec ici est journalisé mais NE TOUCHE JAMAIS $CODE — une sauvegarde
    # locale réussie ne doit pas être signalée en échec pour un souci réseau
    # vers le second serveur (même logique que la brique 52 pour les applis).
    # Par SOURCE (brique 60) : seuls les sous-dossiers des sources cochées
    # (`copie_distante`) sont poussés, jamais la destination entière.
    cible = cible_distante(config)
    dossiers = dossiers_a_repliquer(dest_dir, sources) if cible is not None else []
    if cible is not None and dossiers:
        push_cmd = build_push_cmd(cible, dossiers)
        add("# --- Réplication vers un second serveur (facultative) ---")
        add(f'if {push_cmd}; then')
        add("    REPLI=0")
        add(f'    log "Réplication vers {cible.user}@{cible.host} : OK"')
        add("else")
        # `$?` dans le `else` = code de la condition (le push).
        add("    REPLI=$?")
        add(
            f'    log "ERREUR : réplication vers {cible.user}@{cible.host} '
            '(sauvegarde locale conservée)"'
        )
        add("fi")
        # Résultat noté sur le primaire, lu par la carte « Copie hors-site »,
        # et `$REPLI` repris par le battement de cœur Kuma : un envoi en
        # panne ne passe plus inaperçu (sans jamais toucher `$CODE`).
        add(ligne_ecrire_etat_envoi(cible.key_path))
        add("")
    # --- Battement de cœur vers Uptime Kuma (facultatif, brique 65) ---
    # APRÈS toute la sauvegarde (locale ET réplication), même logique que la
    # réplication ci-dessus : NE TOUCHE JAMAIS $CODE — un battement de cœur non
    # transmis est un avertissement journalisé, pas un échec de sauvegarde.
    heartbeat = kuma.bloc_heartbeat(kuma.url_push(config))
    if heartbeat:
        add(heartbeat.rstrip("\n"))
        add("")
    add('log "== Fin (code $CODE) =="')
    add("exit $CODE")
    return "\n".join(lignes) + "\n"


# Ligne du journal quand le verrou est déjà pris : le script sort en 0 (cron
# ne doit pas signaler d'échec), « Lancer maintenant » la repère pour ne pas
# afficher « Sauvegarde terminée » alors que rien n'a été fait.
MESSAGE_DEJA_EN_COURS = "Une sauvegarde est déjà en cours — abandon."


def sortie_deja_en_cours(lignes: list[str]) -> bool:
    """Vrai si la sortie du script montre l'abandon pour verrou pris.
    Lecture normalisée (espaces insécables, casse, CRLF)."""
    cible = MESSAGE_DEJA_EN_COURS.casefold()
    for ligne in lignes or []:
        propre = " ".join(str(ligne).replace("\u00a0", " ").split()).casefold()
        if cible in propre:
            return True
    return False


def _debut(marqueur: str) -> str:
    return f"# >>> {marqueur} >>>"


def _fin(marqueur: str) -> str:
    return f"# <<< {marqueur} <<<"


def bloc_texte(ligne: str, marqueur: str) -> str:
    """Le bloc géré complet (marqueurs + ligne cron), pour l'aperçu de confirmation."""
    return f"{_debut(marqueur)}\n{ligne}\n{_fin(marqueur)}"


def bloc_present(crontab: str, marqueur: str) -> bool:
    """Vrai si le bloc géré (marqueur de tête) est déjà présent dans la crontab."""
    debut = _debut(marqueur)
    return any(l.strip() == debut for l in (crontab or "").splitlines())


def injecter_bloc(crontab: str, ligne: str, marqueur: str) -> str:
    """Insère ou REMPLACE le bloc délimité, sans toucher aux autres lignes.

    Idempotent : réinstaller remplace le bloc existant (pas de doublon). Si le
    bloc est absent, il est ajouté à la fin.
    """
    debut, fin = _debut(marqueur), _fin(marqueur)
    bloc = [debut, ligne, fin]
    lignes = (crontab or "").splitlines()
    out: list[str] = []
    remplace = False
    i = 0
    while i < len(lignes):
        if lignes[i].strip() == debut:
            out.extend(bloc)
            remplace = True
            i += 1
            while i < len(lignes) and lignes[i].strip() != fin:
                i += 1
            if i < len(lignes):   # saute la ligne de fin
                i += 1
            continue
        out.append(lignes[i])
        i += 1
    if not remplace:
        out.extend(bloc)
    return "\n".join(out) + "\n"


def retirer_bloc(crontab: str, marqueur: str) -> str:
    """Retire le bloc délimité en préservant toutes les autres lignes.

    Crontab vidée de tout contenu → chaîne vide (pas de crontab).
    """
    debut, fin = _debut(marqueur), _fin(marqueur)
    lignes = (crontab or "").splitlines()
    out: list[str] = []
    i = 0
    while i < len(lignes):
        if lignes[i].strip() == debut:
            i += 1
            while i < len(lignes) and lignes[i].strip() != fin:
                i += 1
            if i < len(lignes):   # saute la ligne de fin
                i += 1
            continue
        out.append(lignes[i])
        i += 1
    texte = "\n".join(out)
    return texte + "\n" if texte else ""


def crontab_actuelle(code: int, sortie: str, erreur: str) -> str | None:
    """Contenu actuel de la crontab d'après `crontab -l`, ou None si illisible.

    `crontab -l` rend 1 avec « no crontab for <compte> » quand il n'y en a pas
    encore : c'est une crontab VIDE, on peut en créer une. Tout autre échec
    (coupure SSH, délai dépassé = -1, droits) est une lecture RATÉE — la
    traiter comme vide ferait réécrire par `crontab -` une crontab réduite à
    notre bloc, et effacerait toutes les autres tâches de l'utilisateur.
    Le message de cron n'est pas traduit (Debian/Ubuntu comme cronie).
    """
    if code == 0:
        return sortie or ""
    if code == 1 and "no crontab for" in (erreur or "").lower():
        return ""
    return None


def lire_planification(crontab: str, marqueur: str) -> tuple[bool, tuple[int, int, str] | None]:
    """(bloc présent ?, (minute, heure, jours) de sa ligne) d'après la crontab.

    Sert à afficher l'état RÉEL du serveur plutôt que la config locale du PC
    (qui ne sait rien d'une installation faite depuis un autre poste). Jours
    au format de la config : « 1,4 », ou « » pour tous les jours (`*`).
    Horaire à None si la ligne du bloc n'est pas de la forme que l'appli écrit
    (`m h * * jours`) — on ne réinterprète pas une ligne retouchée à la main.
    """
    lignes = (crontab or "").splitlines()
    debut, fin = _debut(marqueur), _fin(marqueur)
    for i, ligne in enumerate(lignes):
        if ligne.strip() != debut:
            continue
        for suite in lignes[i + 1:]:
            if suite.strip() == fin:
                return True, None
            champs = suite.split()
            if len(champs) < 6 or champs[2:4] != ["*", "*"]:
                return True, None
            try:
                minute, heure = int(champs[0]), int(champs[1])
            except ValueError:
                return True, None
            jours = "" if champs[4] == "*" else ",".join(
                str(n) for n in _jours_liste(champs[4])
            )
            if not (0 <= minute <= 59 and 0 <= heure <= 23):
                return True, None
            return True, (minute, heure, jours)
        return True, None
    return False, None


class ConfigSurchargee:
    """Vue d'une config où quelques clés sont remplacées (lecture seule).

    L'installation génère le script et la ligne cron avec les réglages SAISIS
    sans les écrire dans la config : ils n'y entrent qu'une fois la crontab
    effectivement mise à jour.
    """

    def __init__(self, config, surcharges: dict):
        self._config = config
        self._surcharges = dict(surcharges)

    def get(self, cle):
        if cle in self._surcharges:
            return self._surcharges[cle]
        return self._config.get(cle)


def ligne_cron(config, script_path: str, log_path: str) -> str:
    """Ligne cron : « <expression> <script> >> <log> 2>&1 »."""
    expr = expression_cron(
        config.get("auto_backup_minute"),
        config.get("auto_backup_hour"),
        config.get("auto_backup_days"),
    )
    return f"{expr} {shlex.quote(script_path)} >> {shlex.quote(log_path)} 2>&1"


def parser_statut(texte: str) -> Statut:
    """Parse `derniere.json` de façon tolérante (défauts sûrs si vide/illisible)."""
    try:
        data = json.loads(texte)
    except (ValueError, TypeError):
        return Statut("", None)
    if not isinstance(data, dict):
        return Statut("", None)
    date = str(data.get("date", "") or "")
    raw = data.get("code")
    try:
        code = int(raw) if raw is not None else None
    except (ValueError, TypeError):
        code = None
    return Statut(date, code)


def jours_de_retard(date_fr: str, jours_programmes, maintenant: datetime | None = None) -> int:
    """Jours écoulés depuis la dernière exécution QUAND elle est en retard sur
    la planification (plus long écart prévu + `MARGE_JOURS`), sinon 0.

    Relecture du 21/12/2026 : « dernière : <date> ✔ » restait vert même si
    cron ne tournait plus depuis dix jours. Date illisible → 0 (rien à dire).
    """
    try:
        quand = datetime.strptime(str(date_fr or "").strip(), "%d/%m/%Y %H:%M")
    except ValueError:
        return 0
    maintenant = maintenant or datetime.now()
    ecart = (maintenant - quand).total_seconds() / 86400.0
    seuil = intervalle_max_jours(jours_programmes) + MARGE_JOURS
    return int(ecart) if ecart > seuil else 0


def horodatage_statut(date_fr: str) -> str:
    """« JJ/MM/AAAA HH:MM » (écrit par le script serveur) → ISO 8601 (brique 24).

    Sert de CLÉ STABLE de déduplication : la sauvegarde automatique tourne sans
    l'appli, et son résultat est relu à chaque connexion. Sans clé stable,
    relancer l'appli dix fois créerait dix lignes identiques dans l'historique.
    Date illisible → chaîne vide (l'appelant renonce alors à tracer).
    """
    try:
        return datetime.strptime(date_fr.strip(), "%d/%m/%Y %H:%M").strftime(
            "%Y-%m-%dT%H:%M:%S"
        )
    except (ValueError, AttributeError):
        return ""


def chemins_serveur(home: str) -> dict:
    """Chemins absolus (base, script, log, statut) à partir du `$HOME` résolu."""
    base = posixpath.join(home, SERVER_BASE_REL)
    return {
        "base": base,
        "script": posixpath.join(base, SCRIPT_NAME),
        "log": posixpath.join(base, LOG_NAME),
        "statut": posixpath.join(base, STATUT_NAME),
    }


def build_lire_script_cmd() -> str:
    """Lecture seule du script installé (absent → sortie vide, code 0).

    `$HOME` développé par le shell : utilisable sans avoir résolu le dossier
    personnel (carte « Copie hors-site » de la page Disque)."""
    chemin = posixpath.join(SERVER_BASE_REL, SCRIPT_NAME)
    return f'cat "$HOME"/{shlex.quote(chemin)} 2>/dev/null || true'


def script_a_jour(script_installe: str | None, config, destination, sources, comptes):
    """Le script installé correspond-il aux réglages ACTUELS ?

    Le script est figé à « Installer / mettre à jour la planification » :
    activer la copie distante (parcours), cocher « Copier aussi » sur une
    source ou un correctif de la commande d'envoi ne le réécrivent pas. Sans
    ce contrôle, la copie de nuit gardait silencieusement l'ancienne commande
    (cas réel du 11/12/2026 : identité du second serveur).

    `True`/`False`, ou `None` quand on ne peut rien affirmer (script absent
    ou vide, réglages refusés par `generer_script`). Un script qui fait la
    même chose, mais écrit depuis un PC passant par une autre adresse, est à
    jour (28/12/2026 : fausse alerte depuis un second PC)."""
    verdict = comparer_programme(script_installe, config, destination, sources, comptes)
    return None if verdict is None else verdict[0] != programme_serveur.DIFFERENT


def comparer_programme(script_installe, config, destination, sources, comptes):
    """(verdict, écarts) de `programme_serveur.comparer`, ou `None`."""
    if not str(script_installe or "").strip():
        return None
    # Même ordre que sur le serveur : l'ordre des applications ne change rien à
    # ce qui est sauvegardé, il ne doit pas passer pour un écart.
    rangs = programme_serveur.ordre_du_script(script_installe)
    sources = sorted(sources, key=lambda s: rangs.get(s.id, len(rangs)))
    try:
        attendu = generer_script(config, destination, sources, comptes)
    except (ValueError, KeyError, AttributeError, TypeError):
        return None
    return programme_serveur.comparer(script_installe, attendu)


def horaire_fr(horaire) -> str:
    """(minute, heure, jours) → « lun + jeu à 03:00 »."""
    minute, heure, jours = horaire
    return f"{format_jours_fr(jours)} à {heure:02d}:{minute:02d}"


# ============================================================================
#                                  PAGE
# ============================================================================
class PlanificateurPage(QWidget):
    """Page « Sauvegardes auto » : réglages, installation cron, run manuel, journal."""

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._ssh = services.ssh
        self._config = services.config
        self._busy = False
        self._home: str | None = None
        # Dernières lectures du serveur : la fiche et la comparaison se refont
        # sans relire quand les réglages de ce PC changent.
        self._crontab_lue: str | None = None
        self._script_lu: str | None = None
        self._script_illisible = False     # dernière lecture ratée (coupure)
        self._coffre_lu = None
        self._lu_a: datetime | None = None
        self._ecarts: list[str] = []
        self._planif_perimee = False
        self._repris: list[str] = []       # réglages repris du serveur, à dire
        self._premiere_reprise = False     # aucun programme de référence jusque-là
        self._non_repris: list[str] = []   # ce que les réglages n'ont pas pu reprendre
        self._verdict = None
        self._annulation = None            # reprise qui effacerait les changements d'ici
        # Rappel posé par la page Sauvegardes : les autres onglets se relisent.
        self.apres_reprise = None
        self._apres_installation = None    # rappel unique, voir `installer`
        self._reglages_charges = None      # état des champs au dernier chargement
        self._saisie_en_attente: dict = {}  # saisie mise de côté par `installer`
        self._current_stream = None
        self._pending_cron_line = ""
        self._pending_script = ""         # script en cours d'installation
        self._pending_sources = []        # sources (auto à jour) pour l'installation en cours
        self._pending_comptes = []        # comptes PgAccount validés pour cette installation
        self._pending_reglages: dict = {}  # réglages saisis, enregistrés à la réussite seulement
        self._dernier_statut: Statut | None = None   # dernier derniere.json lu (bandeau)
        self._day_checks: dict[int, QCheckBox] = {}
        self._source_checks: dict[str, QCheckBox] = {}
        # Rotation (brique 36) : spins par source + file de suppressions séquentielles.
        self._rotation_spins: dict[str, tuple] = {}
        self._rotation_queue: list = []
        self._rotation_supprimes = 0
        self._rotation_echecs: list[str] = []

        self._build()
        self._ssh.state_changed.connect(self._on_ssh_state)

    # ------------------------------------------------------------------ UI
    def _build(self):
        # Pour permettre le redimensionnement de la fenêtre sur les petits écrans,
        # on place tout le contenu dans une zone défilante.
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = ZoneDefilante()
        outer.addWidget(scroll)
        layout = scroll.nouveau_contenu(marges=(20, 8, 20, 16), espacement=10)

        # Bandeau d'état.
        self._bandeau = QLabel("Chargement…")
        self._bandeau.setWordWrap(True)
        layout.addWidget(self._bandeau)
        # L'en-tête de la page Sauvegardes affiche déjà cette phrase.
        self._bandeau.setVisible(False)

        # Ce que le serveur fait vraiment, lu sur lui (28/12/2026).
        layout.addWidget(self._build_fiche_serveur())

        # Réglages.
        aide = QLabel(
            "Ci-dessous, les réglages en place sur le serveur. Changez ce qui ne vous "
            "convient pas : rien n'est modifié là-bas tant que vous ne cliquez pas sur "
            "« Installer / mettre à jour la "
            "planification ». La sauvegarde tourne ensuite toute seule, même ce PC éteint."
        )
        aide.setWordWrap(True)
        aide.setStyleSheet(f"color:{COLORS['text_secondary']};")
        layout.addWidget(aide)
        layout.addWidget(self._build_settings_panel())

        # Rotation (brique 36) : un seul lieu pour voir et régler « combien on garde ».
        layout.addWidget(self._build_rotation_panel())

        # Supervision Uptime Kuma (brique 65) : battement de cœur en fin de script.
        layout.addWidget(self._build_supervision_panel())

        # Actions.
        actions_holder = QWidget()
        actions = FlowLayout(actions_holder, marge=0, espacement=8)
        self._install_btn = QPushButton("Installer / mettre à jour la planification")
        apply_button_style_to_widget(self._install_btn, "success")
        self._install_btn.clicked.connect(self._install)
        actions.addWidget(self._install_btn)

        self._disable_btn = QPushButton("Arrêter les sauvegardes automatiques")
        apply_button_style_to_widget(self._disable_btn, "danger")
        self._disable_btn.clicked.connect(self._disable)
        actions.addWidget(self._disable_btn)

        self._run_btn = QPushButton("Lancer maintenant")
        apply_button_style_to_widget(self._run_btn, "primary")
        self._run_btn.clicked.connect(self._run_now)
        actions.addWidget(self._run_btn)

        self._log_btn = QPushButton("Voir le journal")
        apply_button_style_to_widget(self._log_btn, "secondary")
        self._log_btn.clicked.connect(self._view_log)
        actions.addWidget(self._log_btn)
        layout.addWidget(actions_holder)

        # Console des opérations.
        self._console = StreamConsole()
        self._console.stop_requested.connect(self._request_stop)
        layout.addWidget(self._console, 1)

        self._load_settings_to_ui()

    def _build_fiche_serveur(self) -> QWidget:
        """Fiche en lecture seule : le programme lu SUR LE SERVEUR. Les réglages
        de l'application en partent ; dessous, seulement ce que l'utilisateur a
        changé depuis sans l'appliquer (29/12/2026)."""
        cadre = carte("Ce qui est programmé sur le serveur")
        self._fiche_texte = texte_carte("Connectez-vous pour lire le serveur.")
        self._fiche_texte.setTextFormat(Qt.RichText)
        self._fiche_texte.setTextInteractionFlags(Qt.TextSelectableByMouse)
        cadre.layout().addWidget(self._fiche_texte)
        self._fiche_ecarts = texte_carte("")
        self._fiche_ecarts.setTextFormat(Qt.RichText)
        cadre.layout().addWidget(self._fiche_ecarts)
        self._fiche_ecarts.setVisible(False)
        self._fiche_gestes = QWidget(cadre)
        gestes = FlowLayout(self._fiche_gestes, marge=0, espacement=8)
        self._appliquer_btn = QPushButton("Appliquer au serveur…")
        apply_button_style_to_widget(self._appliquer_btn, "success")
        self._appliquer_btn.clicked.connect(self._install)
        gestes.addWidget(self._appliquer_btn)
        self._annuler_btn = QPushButton("Annuler ces changements")
        apply_button_style_to_widget(self._annuler_btn, "secondary")
        self._annuler_btn.clicked.connect(self._annuler_changements)
        gestes.addWidget(self._annuler_btn)
        cadre.layout().addWidget(self._fiche_gestes)
        self._fiche_gestes.setVisible(False)
        return cadre

    def _build_settings_panel(self) -> QWidget:
        box = QGroupBox("Réglages de la planification")
        v = QVBoxLayout(box)
        v.setSpacing(8)

        # Jours.
        jours_holder = QWidget()
        jours_row = FlowLayout(jours_holder, marge=0, espacement=8)
        jours_row.addWidget(QLabel("Jours :"))
        for libelle, num in _JOURS:
            chk = QCheckBox(libelle)
            self._day_checks[num] = chk
            jours_row.addWidget(chk)
        v.addWidget(jours_holder)

        # Heure / minute.
        heure_row = QHBoxLayout()
        heure_row.addWidget(QLabel("Heure :"))
        self._hour_spin = QSpinBox()
        self._hour_spin.setRange(0, 23)
        heure_row.addWidget(self._hour_spin)
        heure_row.addWidget(QLabel("Minute :"))
        self._minute_spin = QSpinBox()
        self._minute_spin.setRange(0, 59)
        heure_row.addWidget(self._minute_spin)
        heure_row.addStretch(1)
        v.addLayout(heure_row)

        # Contenu : les sources du registre (brique 17), une case par source.
        # Leur rotation se règle juste en dessous (panneau « Rotation », brique 36).
        v.addWidget(QLabel("Applications à sauvegarder :"))
        self._sources_holder = QWidget()
        self._sources_layout = QVBoxLayout(self._sources_holder)
        self._sources_layout.setContentsMargins(4, 0, 4, 0)
        self._sources_layout.setSpacing(2)
        v.addWidget(self._sources_holder)

        return box

    def _build_rotation_panel(self) -> QWidget:
        box = QGroupBox("Nombre de versions gardées")
        v = QVBoxLayout(box)
        v.setSpacing(6)

        texte = QLabel(
            "Pour chaque application, les versions les plus récentes sont gardées, les "
            "plus anciennes supprimées après une sauvegarde réussie. Les copies faites "
            "avant une restauration ne sont jamais supprimées."
        )
        texte.setWordWrap(True)
        texte.setStyleSheet(f"color:{COLORS['text_secondary']};")
        v.addWidget(texte)

        # Tableau : une ligne par source, spins « archives » / « dumps » (brique 36).
        self._rotation_holder = QWidget()
        self._rotation_grid = QGridLayout(self._rotation_holder)
        self._rotation_grid.setContentsMargins(4, 0, 4, 0)
        self._rotation_grid.setHorizontalSpacing(12)
        self._rotation_grid.setVerticalSpacing(4)
        v.addWidget(self._rotation_holder)

        self._rotation_btn = QPushButton("Supprimer les versions en trop maintenant")
        apply_button_style_to_widget(self._rotation_btn, "danger")
        self._rotation_btn.clicked.connect(self._apply_rotation)
        v.addWidget(self._rotation_btn)
        return box

    def _build_supervision_panel(self) -> QWidget:
        """URL du battement de cœur Uptime Kuma (brique 65) — un champ, pas deux.

        Se remplit tout seul via l'étape « Générer les moniteurs de base » du
        parcours « Docker + applis » ; reste éditable pour un collage manuel
        depuis l'interface de Kuma (repli si le jeton du moniteur Push ne
        s'avère pas réglable par fichier statique). Vide = aucun battement de
        cœur dans le script généré (`core.kuma.bloc_heartbeat`).
        """
        box = QGroupBox("Supervision (Uptime Kuma)")
        v = QVBoxLayout(box)
        v.setSpacing(6)

        texte = QLabel(
            "Chaque sauvegarde automatique peut prévenir Uptime Kuma de son "
            "résultat (réussite ou échec) via un moniteur Push. Laissez vide "
            "pour ne rien envoyer.\n"
            "Collez l'URL telle que Kuma l'affiche : tout ce qui suit le « ? » "
            "n'est qu'un exemple d'appel, l'appli le retire et compose le sien."
        )
        texte.setWordWrap(True)
        texte.setStyleSheet(f"color:{COLORS['text_secondary']};")
        v.addWidget(texte)

        ligne = QHBoxLayout()
        ligne.addWidget(QLabel("URL du moniteur Push :"))
        self._kuma_url_input = QLineEdit()
        self._kuma_url_input.setPlaceholderText(
            "http://192.168.1.50:3001/api/push/<jeton> (facultatif)"
        )
        ligne.addWidget(self._kuma_url_input, 1)
        v.addLayout(ligne)
        return box

    def _rebuild_rotation_table(self):
        """(Re)construit le tableau des rétentions depuis le registre (fichier qui fait foi).

        Une ligne par source ; la colonne d'une composante absente est grisée.
        Toute modification d'un spin réécrit `backup_sources.json` (brique 17).
        """
        while self._rotation_grid.count():
            item = self._rotation_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._rotation_spins = {}
        comptes = pg_accounts.charger(pg_accounts.pg_accounts_json_path(self._config))
        sources = backup_sources.charger_pour_config(self._config, comptes)
        if not sources:
            vide = QLabel("Aucune application déclarée : commencez par l'onglet « Mes applications ».")
            vide.setStyleSheet(f"color:{COLORS['text_secondary']};")
            self._rotation_grid.addWidget(vide, 0, 0, 1, 2)
            self._rotation_btn.setEnabled(False)
            return
        self._rotation_btn.setEnabled(not self._busy)
        for col, titre in enumerate(("Application", "Versions à garder")):
            entete = QLabel(titre)
            entete.setStyleSheet("font-weight:600;")
            self._rotation_grid.addWidget(entete, 0, col)
        for ligne, source in enumerate(sources, start=1):
            self._rotation_grid.addWidget(QLabel(source.libelle or source.id), ligne, 0)
            active = bool(regles_rotation(source))
            spin = self._make_rotation_spin(
                max(source.retention_archive, source.retention_base), active
            )
            spin.valueChanged.connect(
                lambda val, sid=source.id: self._on_rotation_changed(sid, val)
            )
            self._rotation_grid.addWidget(spin, ligne, 1)
            self._rotation_spins[source.id] = spin

    @staticmethod
    def _make_rotation_spin(valeur, actif: bool) -> QSpinBox:
        """Un spin de rétention (1-99). Grisé si la source n'a pas la composante.

        La valeur est posée AVANT toute connexion `valueChanged` (par l'appelant),
        pour qu'initialiser le tableau ne déclenche aucune écriture parasite.
        """
        spin = QSpinBox()
        spin.setRange(1, 99)
        spin.setValue(max(1, min(99, int(valeur))))
        spin.setEnabled(actif)
        if not actif:
            spin.setToolTip("Cette source n'a pas cette composante.")
        return spin

    def _on_rotation_changed(self, source_id: str, valeur: int):
        """Écrit la nouvelle rétention dans `backup_sources.json`.

        Le fichier fait foi : on recharge, on modifie la SEULE rétention touchée,
        on réécrit — sans risquer d'écraser une autre modification faite ailleurs.
        """
        comptes = pg_accounts.charger(pg_accounts.pg_accounts_json_path(self._config))
        sources = backup_sources.charger_pour_config(self._config, comptes)
        source = backup_sources.trouver(sources, source_id)
        if source is None:
            return
        source.retention_archive = int(valeur)
        source.retention_base = int(valeur)
        backup_sources.enregistrer(
            backup_sources.backup_sources_json_path(self._config), sources
        )
        self._reevaluer_programme()       # à appliquer au serveur

    # ------------------------------------------------- application de la rotation
    def _apply_rotation(self):
        """Applique la rotation À L'ÉTAT CONSTATÉ (geste manuel, sous les yeux).

        Différence assumée avec le cron : le script ne rotate une composante que
        si sa sauvegarde vient de réussir ; ici on liste, on confirme, on supprime.
        """
        if self._busy or not self._require_connected():
            return
        destination = self._destination()
        # Précondition : disque externe monté (comme la page Sauvegardes).
        if getattr(destination, "check_cmd", None):
            self._ssh.run_async(
                destination.check_cmd,
                lambda r: self._rotation_after_mount(r, destination),
            )
        else:
            self._rotation_list(destination)

    def _rotation_after_mount(self, result, destination):
        if result.exit_code != 0:
            show_error(self, "Disque non monté",
                       "Le disque de sauvegarde n'est pas monté : rotation impossible.")
            return
        self._rotation_list(destination)

    def _rotation_list(self, destination):
        self._ssh.run_async(
            build_find_cmd(destination.dir),
            lambda r: self._on_rotation_listing(r, destination),
        )

    def _on_rotation_listing(self, result, destination):
        # Depuis la brique 73, ce code retour est celui de `find` lui-même (le
        # `| sort` qui le masquait a sauté) : non nul = un dossier n'a pas pu
        # être lu. La rotation SUPPRIME des fichiers en gardant les N plus
        # récents ; sur une liste amputée, les plus récents peuvent être
        # justement ceux qu'on ne voit pas. On refuse, on ne devine pas.
        if result.exit_code != 0:
            show_error(self, "Rotation",
                       "Le dossier de sauvegardes n'a pas pu être lu en entier "
                       "— rotation refusée : supprimer des fichiers sur une liste "
                       "incomplète reviendrait à jeter le mauvais exemplaire.\n\n"
                       + (result.stderr.strip() or f"code {result.exit_code}"))
            return
        entries = parse_find_listing(result.stdout, destination.dir)
        comptes = pg_accounts.charger(pg_accounts.pg_accounts_json_path(self._config))
        sources = backup_sources.charger_pour_config(self._config, comptes)
        a_supprimer = [
            e for e in rotation_a_supprimer(entries, sources)
            if is_within_backup_dir(e.path, destination.dir)
        ]
        if not a_supprimer:
            show_error(self, "Rotation",
                       "Rien à supprimer : la rotation est déjà respectée.")
            return
        listing = "\n".join(build_rm_cmd(e.path) for e in a_supprimer)
        if not confirm_action(
            self, "Appliquer la rotation",
            f"Supprimer {len(a_supprimer)} fichier(s) au-delà de la rotation réglée "
            "(les plus récents sont conservés) ?",
            listing, danger=True,
        ):
            return
        self._rotation_queue = list(a_supprimer)
        self._rotation_supprimes = 0
        self._rotation_echecs = []
        self._begin()
        self._console.clear()
        self._console.append_line("== Application de la rotation ==")
        self._rotation_next(destination)

    def _rotation_next(self, destination):
        if not self._rotation_queue:
            self._end()
            echecs = list(self._rotation_echecs)
            if echecs:
                self._console.append_html(
                    f"<span style='color:{COLORS['danger']};'>✖ Rotation incomplète : "
                    f"{self._rotation_supprimes} fichier(s) supprimé(s), "
                    f"{len(echecs)} refusé(s)</span>"
                )
                show_error(
                    self, "Rotation incomplète",
                    f"{len(echecs)} fichier(s) n'ont pas pu être supprimés "
                    "(voir la console) — souvent un fichier appartenant à root, "
                    "écrit par une sauvegarde lancée avec sudo.",
                )
            else:
                self._console.append_html(
                    f"<span style='color:{COLORS['success_log']};'>✔ Rotation appliquée : "
                    f"{self._rotation_supprimes} fichier(s) supprimé(s)</span>"
                )
            self._tracer_rotation(self._rotation_supprimes, len(echecs))
            self._refresh_state()
            return
        entry = self._rotation_queue.pop(0)
        # Garde-fou répété juste avant CHAQUE rm (comme la page Sauvegardes).
        if not is_within_backup_dir(entry.path, destination.dir):
            self._rotation_next(destination)
            return
        self._console.append_line(f"▶ Suppression {entry.filename}")

        def apres(result, e=entry):
            # Compter ce que le serveur a VRAIMENT supprimé, pas ce qu'on a demandé.
            if result.exit_code == 0:
                self._rotation_supprimes += 1
            else:
                self._rotation_echecs.append(e.filename)
                self._console.append_line(
                    f"  ✖ refusé : {(result.stderr or '').strip() or f'code {result.exit_code}'}"
                )
            self._rotation_next(destination)

        self._ssh.run_async(build_rm_cmd(entry.path), apres)

    def _tracer_rotation(self, n: int, echecs: int = 0):
        """Historique (brique 24) : libellé rédigé, aucun chemin ni sortie serveur."""
        evenement = getattr(self._services, "evenement", None)
        if evenement is None:
            return
        if echecs:
            evenement(
                "planificateur",
                f"Rotation incomplète : {n} fichier(s) supprimé(s), {echecs} refusé(s)",
                "probleme",
            )
            return
        evenement(
            "planificateur",
            f"Rotation appliquée : {n} fichier(s) supprimé(s)",
            "info",
        )

    # ------------------------------------------------- cycle de vie de la page
    def showEvent(self, event):
        super().showEvent(event)
        self._load_settings_to_ui()
        self.refresh()

    def _on_ssh_state(self, state: str):
        # Un autre profil, c'est un autre serveur, peut-être un autre compte :
        # le $HOME mémorisé ne vaut plus (sinon script et statut seraient
        # cherchés chez l'ancien serveur).
        self._home = None
        self._crontab_lue = self._script_lu = self._coffre_lu = self._lu_a = None
        self._script_illisible = False
        self._dernier_statut = None
        self._repris = []
        self._reevaluer_programme()
        if state == "connecté":
            self.refresh()

    def refresh(self):
        """Rafraîchit le bandeau/chip d'état (F5 et à la connexion)."""
        self._refresh_state()

    def recharger_donnees_locales(self):
        """Relit les données du profil gardées en mémoire (état du serveur
        relu à la connexion, 14/12/2026) : sinon le prochain enregistrement
        de cette page réécrirait l'ancienne version. Aucune lecture réseau."""
        self._load_settings_to_ui()
        self._reevaluer_programme()

    # ------------------------------------------------- réglages ⇄ config
    def _load_settings_to_ui(self, garder_saisie: bool = True):
        """Recharge les champs. Ce que l'utilisateur a changé sans l'installer
        est remis par-dessus : changer d'onglet ne doit pas le perdre."""
        saisie = self._saisie_non_installee() if garder_saisie else {}
        self._afficher_horaire()
        self._kuma_url_input.setText(str(self._config.get("kuma_push_url") or ""))
        self._rebuild_source_checks()
        self._rebuild_rotation_table()
        self._reglages_charges = self._etat_champs()
        self._remettre_saisie(saisie)

    def _etat_champs(self) -> dict:
        """Valeur de chaque champ, clé par clé (`serveur` : à qui ils sont)."""
        etat = {("jour", n): c.isChecked() for n, c in self._day_checks.items()}
        etat |= {("source", i): c.isChecked() for i, c in self._source_checks.items()}
        etat["heure"] = self._hour_spin.value()
        etat["minute"] = self._minute_spin.value()
        etat["kuma"] = self._kuma_url_input.text()
        etat["serveur"] = str(self._config.get("host") or "")
        return etat

    def _saisie_non_installee(self) -> dict:
        """Champs changés à la main depuis le dernier chargement, `{}` si aucun
        ou si l'on est passé à un autre serveur."""
        charges, etat = self._reglages_charges, self._etat_champs()
        if charges is None or charges["serveur"] != etat["serveur"]:
            return {}
        return {cle: v for cle, v in etat.items() if cle in charges and charges[cle] != v}

    def _remettre_saisie(self, saisie: dict):
        for cle, valeur in saisie.items():
            if cle == "heure":
                self._hour_spin.setValue(valeur)
            elif cle == "minute":
                self._minute_spin.setValue(valeur)
            elif cle == "kuma":
                self._kuma_url_input.setText(valeur)
            elif isinstance(cle, tuple):
                cases = self._day_checks if cle[0] == "jour" else self._source_checks
                if cle[1] in cases:
                    cases[cle[1]].setChecked(valeur)

    def _rebuild_source_checks(self):
        """(Re)construit la liste des sources cochables depuis le registre.

        Le fichier fait foi (la page Sauvegardes peut avoir modifié les sources
        entre deux affichages) ; le premier accès déclenche la migration depuis
        les anciennes clés de config (brique 17).
        """
        comptes = pg_accounts.charger(pg_accounts.pg_accounts_json_path(self._config))
        sources = backup_sources.charger_pour_config(self._config, comptes)
        while self._sources_layout.count():
            item = self._sources_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._source_checks = {}
        if not sources:
            vide = QLabel("Aucune application déclarée : commencez par l'onglet « Mes applications ».")
            vide.setStyleSheet(f"color:{COLORS['text_secondary']};")
            self._sources_layout.addWidget(vide)
            return
        for source in sources:
            contenu = programme_serveur.decrire_contenu(source)
            chk = QCheckBox(f"{source.libelle or source.id} ({contenu})")
            chk.setToolTip(programme_serveur.detail_contenu(source))
            chk.setChecked(source.auto)
            self._source_checks[source.id] = chk
            self._sources_layout.addWidget(chk)

    def _reglages_depuis_ui(self) -> dict:
        """Réglages saisis, SANS les enregistrer : ils ne sont écrits dans la
        config qu'une fois la crontab effectivement mise à jour (sinon le
        bandeau afficherait un horaire que le serveur n'a jamais reçu)."""
        jours = sorted(num for num, chk in self._day_checks.items() if chk.isChecked())
        return {
            "auto_backup_days": ",".join(str(n) for n in jours),
            "auto_backup_hour": int(self._hour_spin.value()),
            "auto_backup_minute": int(self._minute_spin.value()),
            # Normalisée à l'enregistrement (et pas seulement à la lecture) :
            # c'est ce qui fait que le champ RÉAFFICHE l'URL réellement
            # utilisée. Kuma présente son URL Push avec un exemple d'appel
            # derrière un « ? » — collée telle quelle, elle ferait passer les
            # échecs pour des succès (voir `core.kuma.normaliser_url_push`).
            "kuma_push_url": kuma.normaliser_url_push(self._kuma_url_input.text()),
        }

    # ------------------------------------------------- destination (brique 10)
    def _destination(self):
        if destination_sauvegarde is not None:
            return destination_sauvegarde(self._config)
        return _Dest(str(self._config.get("backup_dir")), "interne", None, None)

    # ------------------------------------------------- résolution de $HOME
    def _ensure_home(self, then, sinon=None):
        """Résout `$HOME` côté serveur (une fois, mis en cache) puis appelle `then(home)`."""
        if self._home:
            then(self._home)
            return
        if not self._require_connected():
            if sinon is not None:
                sinon()
            return

        def on_home(result):
            home = result.stdout.strip() if result.exit_code == 0 else ""
            self._home = home or None
            if self._home is None:
                show_error(self, "Dossier serveur",
                           "Impossible de résoudre le dossier personnel ($HOME) sur le serveur.")
                if sinon is not None:
                    sinon()
                return
            then(self._home)

        self._ssh.run_async('echo "$HOME"', on_home)

    # ------------------------------------------------- état / bandeau / chip
    def _refresh_state(self):
        text, color = self._bandeau_texte(self._dernier_statut)
        self._set_bandeau(text, color)
        if self._ssh.is_connected():
            # La crontab du SERVEUR fait foi, pas la config de ce PC : depuis un
            # second poste, la planification installée ailleurs doit se voir.
            self._ssh.run_async("crontab -l", self._on_crontab_etat)
            self._ensure_home(self._fetch_statut)
            self._ssh.run_async(build_lire_script_cmd(), self._on_script_installe)

    def _on_script_installe(self, result):
        """Garde le script lu sur le serveur, puis le compare aux réglages."""
        self._script_illisible = result.exit_code != 0
        if self._script_illisible:
            self._rendre_fiche()       # une lecture précédente reste affichée, datée
            return
        self._script_lu = result.stdout
        self._lu_a = datetime.now()
        self._reevaluer_programme()

    def _reevaluer_programme(self):
        """Aligne les réglages sur le script lu s'il a changé sur le serveur,
        puis dit ce que l'utilisateur a changé depuis. Sans relecture.

        Refait quand les réglages changent : à la connexion, le script peut
        arriver avant les réglages rangés sur le serveur, et le verdict rendu
        sur les anciens restait affiché (28/12/2026)."""
        self._ecarts = []
        self._non_repris = []
        self._planif_perimee = False
        self._verdict = None
        self._annulation = None
        if self._script_lu is None:
            self._rendre_fiche()
            return
        if self._peut_reprendre() and reprise_programme.a_reprendre(
                self._script_lu, self._config):
            self._reprendre_du_serveur()
        comptes, sources = self._registre()
        comparaison = comparer_programme(
            self._script_lu, self._config, self._destination(), sources, comptes
        )
        if comparaison is not None:
            self._verdict, self._ecarts = comparaison
            self._planif_perimee = self._verdict == programme_serveur.DIFFERENT
        if self._planif_perimee:
            self._annulation = reprise_programme.preparer(
                self._script_lu, self._config, sources, comptes)
            reste = reprise_programme.non_repris(
                self._script_lu, self._config, sources, comptes)
            self._non_repris = reste.messages
            self._ecarts = [e for e in self._ecarts
                            if getattr(e, "cle", ()) not in reste.ecarts]
            if reste.applications and not self._ecarts and not reste.destination:
                # Rien n'a été changé ici : « Appliquer » arrêterait la
                # sauvegarde d'une application sans qu'on l'ait demandé.
                self._planif_perimee = False
        text, color = self._bandeau_texte(self._dernier_statut)
        self._set_bandeau(text, color)
        self._rendre_fiche()

    def _registre(self):
        """(comptes, applications) enregistrés pour ce serveur."""
        comptes = pg_accounts.charger(pg_accounts.pg_accounts_json_path(self._config))
        return comptes, backup_sources.charger_pour_config(self._config, comptes)

    def _peut_reprendre(self) -> bool:
        """Le moment est-il bon pour aligner les réglages sur le serveur ?

        Pas avant la lecture des réglages rangés sur le serveur (ils disent de
        quel script on est parti), ni pendant une installation, ni pour un
        script que la crontab ne lance pas."""
        pret = getattr(self._services, "etat_serveur_pret", None)
        if self._busy or self._apres_installation is not None or not self._ssh.is_connected():
            return False
        if self._crontab_lue is None or not bloc_present(self._crontab_lue, MARQUEUR):
            return False
        return pret is None or bool(pret())

    def _reprendre_du_serveur(self):
        """Le serveur fait foi : les réglages partent de ce qu'il exécute.

        Rien n'est écrit sur le serveur, seuls les réglages changent ; ce qui a
        été repris est dit dans la fiche."""
        marque = reprise_programme.empreinte(self._script_lu)
        self._premiere_reprise = not self._config.get(reprise_programme.CLE_REFERENCE)
        ecarts_avant = self._ecarts_repris()
        if self._ecrire_reprise(marque):
            restants = set(self._ecarts_repris())
            self._repris = [e for e in ecarts_avant if e not in restants]
            evenement = getattr(self._services, "evenement", None)
            if self._repris and evenement is not None:
                evenement("planificateur", "Réglages des sauvegardes repris du serveur", "info",
                          "Première lecture : les réglages partent de ceux du serveur."
                          if self._premiere_reprise else
                          "Le planning avait été modifié sur le serveur.")

    def _ecarts_repris(self) -> list[str]:
        """Ce que le script du serveur change par rapport aux réglages."""
        comptes, sources = self._registre()
        rangs = programme_serveur.ordre_du_script(self._script_lu)
        sources = sorted(sources, key=lambda s: rangs.get(s.id, len(rangs)))
        try:
            ici = generer_script(self._config, self._destination(), sources, comptes)
        except (ValueError, KeyError, AttributeError, TypeError):
            return []
        comparaison = programme_serveur.comparer(ici, self._script_lu)
        propres = {programme_serveur.ECART_GARDE, programme_serveur.ECART_DISQUE_ATTENDU,
                   programme_serveur.ECART_PROGRAMME}
        return [e for e in comparaison[1] if e not in propres] if comparaison else []

    def _ecrire_reprise(self, marque: str) -> bool:
        """Écrit dans les réglages ce que dit le script lu. Vrai si l'un d'eux
        a changé."""
        comptes, sources = self._registre()
        reprise = reprise_programme.preparer(self._script_lu, self._config, sources, comptes)
        for cle, valeur in reprise.reglages.items():
            self._config.set(cle, valeur)
        if reprise.sources is not None:
            backup_sources.enregistrer(
                backup_sources.backup_sources_json_path(self._config), reprise.sources)
        self._noter_non_reprises(reprise_programme.non_reprises(
            self._script_lu, sources if reprise.sources is None else reprise.sources, comptes))
        # En dernier : une écriture interrompue sera refaite à la prochaine lecture.
        if self._config.get(reprise_programme.CLE_REFERENCE) != marque:
            self._config.set(reprise_programme.CLE_REFERENCE, marque)
        if not reprise:
            return False
        self._load_settings_to_ui()
        if callable(self.apres_reprise):
            QTimer.singleShot(0, self, self.apres_reprise)
        return True

    def _noter_non_reprises(self, idents: list[str]):
        if list(self._config.get(reprise_programme.CLE_NON_REPRISES) or []) != idents:
            self._config.set(reprise_programme.CLE_NON_REPRISES, idents)

    def _annuler_changements(self):
        """Revient à ce que le serveur exécute, à la demande de l'utilisateur."""
        if self._busy or self._script_lu is None or not self._annulation:
            return
        if QMessageBox.question(
            self, "Annuler ces changements",
            "Revenir aux réglages en place sur le serveur ? Ces changements seront "
            "oubliés :\n\n" + "\n".join(f"• {e}" for e in self._ecarts),
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        self._ecrire_reprise(reprise_programme.empreinte(self._script_lu))
        self._load_settings_to_ui(garder_saisie=False)
        self._repris = []
        self._reevaluer_programme()

    def _on_coffre_lu(self, result):
        """Applications envoyées au coffre hors-site (planning à part)."""
        self._coffre_lu = (
            fiche_programme.lire_coffre(result.stdout) if result.exit_code == 0 else None
        )
        self._rendre_fiche()

    def _rendre_fiche(self):
        """Écrit la fiche à partir des seules lectures du serveur."""
        texte, ecarts = fiche_programme.texte_fiche(
            self._crontab_lue, self._script_lu, self._coffre_lu,
            self._dernier_statut, self._lu_a, self._ecarts,
            self._verdict, self._script_illisible, self._repris,
            self._non_repris, self._premiere_reprise,
        )
        self._fiche_texte.setText(texte)
        self._fiche_ecarts.setText(ecarts)
        self._fiche_ecarts.setVisible(bool(ecarts))
        programmee = self._crontab_lue is not None and bloc_present(
            self._crontab_lue, MARQUEUR)
        self._appliquer_btn.setEnabled(not self._busy)
        # Rien à annuler quand seul le programme est à remettre à jour.
        self._annuler_btn.setVisible(bool(self._annulation))
        self._annuler_btn.setEnabled(not self._busy)
        plus_recent = programme_serveur.version_script(self._script_lu) > (
            programme_serveur.VERSION_PROGRAMME)
        self._fiche_gestes.setVisible(
            programmee and self._planif_perimee and not plus_recent)

    def _on_crontab_etat(self, result):
        crontab = crontab_actuelle(result.exit_code, result.stdout, result.stderr)
        if crontab is None:
            return   # lecture ratée : on garde ce que la config sait, sans deviner
        self._crontab_lue = crontab
        if fiche_programme.coffre_programme(crontab):
            self._ssh.run_async(
                fraicheur_sauvegarde.build_lire_envois_cmd(), self._on_coffre_lu)
        else:
            self._coffre_lu = None
        present, horaire = lire_planification(crontab, MARQUEUR)
        self._config.set("auto_backup_enabled", present)
        if horaire is not None:
            minute, heure, jours = horaire
            change = (
                int(self._config.get("auto_backup_minute")) != minute
                or int(self._config.get("auto_backup_hour")) != heure
                or _jours_liste(self._config.get("auto_backup_days")) != _jours_liste(jours)
            )
            if change:
                self._config.set("auto_backup_minute", minute)
                self._config.set("auto_backup_hour", heure)
                self._config.set("auto_backup_days", jours)
                if not self._busy:
                    self._afficher_horaire()
                    if self._reglages_charges is not None:
                        # L'horaire du serveur devient la référence ; les autres
                        # champs modifiés à la main le restent.
                        self._reglages_charges |= {
                            c: v for c, v in self._etat_champs().items()
                            if c in ("heure", "minute") or c[0] == "jour"}
        # Le script a pu arriver avant la crontab, qui dit s'il est lancé.
        self._reevaluer_programme()
        text, color = self._bandeau_texte(self._dernier_statut)
        self._set_bandeau(text, color)

    def _afficher_horaire(self):
        """Recale jours/heure/minute sur la config (horaire lu sur le serveur)."""
        jours = _jours_liste(self._config.get("auto_backup_days"))
        for num, chk in self._day_checks.items():
            chk.setChecked(num in jours)
        self._hour_spin.setValue(int(self._config.get("auto_backup_hour")))
        self._minute_spin.setValue(int(self._config.get("auto_backup_minute")))

    def _fetch_statut(self, home):
        paths = chemins_serveur(home)
        self._ssh.run_async(f"cat {shlex.quote(paths['statut'])}", self._on_statut)

    def _on_statut(self, result):
        statut = parser_statut(result.stdout) if result.exit_code == 0 else Statut("", None)
        self._dernier_statut = statut
        text, color = self._bandeau_texte(statut)
        self._set_bandeau(text, color)
        self._rendre_fiche()
        self._tracer_derniere_execution(statut)

    def _tracer_derniere_execution(self, statut: Statut):
        """Réconciliation (brique 24) : le cron tourne sans l'appli, on relit son verdict.

        Déduplication sur (source, horodatage) via `unique=True` : relire dix
        fois `derniere.json` ne crée qu'une ligne. Accès défensif au service.
        """
        evenement = getattr(self._services, "evenement", None)
        if evenement is None or statut is None or statut.code is None:
            return
        horodatage = horodatage_statut(statut.date)
        if not horodatage:
            return
        reussi = statut.code == 0
        evenement(
            "planificateur",
            "Sauvegarde automatique réussie" if reussi
            else "Sauvegarde automatique en échec",
            "reussite" if reussi else "probleme",
            f"exécution du {statut.date}",
            horodatage=horodatage,
            unique=True,
        )

    def _bandeau_texte(self, statut: Statut | None):
        """(texte, couleur GUSH) du bandeau + met à jour le chip d'accueil."""
        enabled = bool(self._config.get("auto_backup_enabled"))
        # Rien à arrêter ni à lancer tant que rien n'est programmé.
        self._disable_btn.setEnabled(enabled and not self._busy)
        self._run_btn.setEnabled(enabled and not self._busy)
        jours = format_jours_fr(self._config.get("auto_backup_days"))
        h = int(self._config.get("auto_backup_hour"))
        m = int(self._config.get("auto_backup_minute"))
        horaire = f"{jours} à {h:02d}:{m:02d}"

        if not enabled:
            self._services.set_status_chip(
                "auto_backup", "Aucune sauvegarde automatique", "warning"
            )
            return ("Aucune sauvegarde automatique n'est programmée.", COLORS["text_secondary"])

        texte = f"Sauvegarde automatique : {horaire}"
        couleur = COLORS["success"]
        niveau = "ok"
        if statut is not None and statut.date:
            retard = jours_de_retard(statut.date, self._config.get("auto_backup_days"))
            if statut.code == 0 and retard:
                texte += (
                    f" · aucune depuis {retard} jours (la dernière : {statut.date}), "
                    "serveur éteint ou planning arrêté ?"
                )
                couleur = COLORS["warning"]
                niveau = "warning"
            elif statut.code == 0:
                texte += f" · dernière : {statut.date} ✔"
            else:
                texte += f" · dernière : {statut.date} — échec (code {statut.code})"
                couleur = COLORS["danger"]
                niveau = "danger"
        else:
            texte += " · aucune exécution encore"
        if getattr(self, "_planif_perimee", False):
            texte += (
                " · des changements restent à appliquer (onglet Planning)"
            )
            if niveau == "ok":
                couleur = COLORS["warning"]
                niveau = "warning"

        self._services.set_status_chip("auto_backup", texte, niveau)
        return (texte, couleur)

    def _set_bandeau(self, texte: str, couleur: str):
        self._bandeau.setText(texte)
        self._bandeau.setStyleSheet(
            f"background:{COLORS['bg_alt']}; color:{couleur}; font-weight:600; "
            f"border:1px solid {couleur}; border-radius:6px; padding:8px;"
        )

    # ------------------------------------------------- installation
    def horaire_lisible(self) -> str:
        """« lun + jeu à 03:00 », pour la fenêtre « Protéger »."""
        return horaire_fr((int(self._config.get("auto_backup_minute")),
                            int(self._config.get("auto_backup_hour")),
                            self._config.get("auto_backup_days")))

    @property
    def occupe(self) -> bool:
        """Installation, sauvegarde ou nettoyage en cours dans cet onglet."""
        return self._busy

    def installer(self, idents: set[str], suite):
        """Ajoute ces applications au planning, puis appelle `suite(installé ?)`
        une seule fois, quelle que soit l'issue (refus, annulation, échec).

        Une saisie pas encore installée dans cet onglet n'est ni appliquée en
        douce ni perdue : elle est remise dans les champs à la fin."""
        if self._busy or not self._ssh.is_connected():
            suite(False)
            return
        self._apres_installation = suite
        self._saisie_en_attente = {
            cle: v for cle, v in self._saisie_non_installee().items()
            if cle not in {("source", ident) for ident in idents}}
        self._load_settings_to_ui(garder_saisie=False)
        for ident in idents:
            case = self._source_checks.get(ident)
            if case is not None:
                case.setChecked(True)
        self._install()

    def _fin_installation(self, installe: bool):
        suite, self._apres_installation = self._apres_installation, None
        saisie, self._saisie_en_attente = self._saisie_en_attente, {}
        if installe:
            self._reglages_charges = self._etat_champs()
        elif suite is not None:
            # Les cases cochées pour « Protéger… » ne sont pas une saisie.
            self._load_settings_to_ui(garder_saisie=False)
        self._remettre_saisie(saisie)
        if suite is not None:
            # Hors de la pile d'appels : `suite` peut ouvrir une fenêtre.
            QTimer.singleShot(0, self, lambda: suite(installe))

    def _install(self):
        if self._busy or not self._require_connected():
            self._fin_installation(False)
            return
        # Rien n'est enregistré ici : réglages et cases cochées ne deviennent
        # vrais (config + champ `auto` des sources) qu'à la réussite de
        # l'écriture de la crontab — voir `_on_crontab_written_install`.
        reglages = self._reglages_depuis_ui()
        comptes = pg_accounts.charger(pg_accounts.pg_accounts_json_path(self._config))
        sources = backup_sources.charger_pour_config(self._config, comptes)
        for source in sources:
            chk = self._source_checks.get(source.id)
            if chk is not None:
                source.auto = chk.isChecked()
        actives = [s for s in sources if s.auto]
        if not actives:
            show_error(
                self, "Rien à sauvegarder",
                "Cochez au moins une application : la sauvegarde automatique n'a rien "
                "à écrire pour l'instant.",
            )
            self._fin_installation(False)
            return
        # Postgres sans surveillance = compte sans mot de passe ou mdp_env :
        # on refuse AVANT toute écriture, avec l'explication complète.
        for source in actives:
            if source.base is not None and source.base.compte:
                compte = pg_accounts.trouver(comptes, source.base.compte)
                refus = refus_compte_auto(compte)
                if refus:
                    show_error(
                        self,
                        "Compte Postgres inutilisable en automatique",
                        f"« {source.libelle or source.id} » : {refus}",
                    )
                    self._fin_installation(False)
                    return
        self._pending_sources = sources
        self._pending_comptes = comptes
        self._pending_reglages = reglages
        self._ensure_home(self._do_install, lambda: self._fin_installation(False))

    def _do_install(self, home):
        # Contrôle préalable des droits SUR LA DESTINATION : inutile de programmer
        # un cron qui échouerait chaque nuit faute de pouvoir écrire les fichiers.
        # (Le script, lui, vit dans le $HOME de l'utilisateur, toujours accessible.)
        destination = self._destination()
        self._console_prep_install()
        self._ssh.run_async(
            build_verif_ecriture_cmd(destination.dir),
            lambda r: self._on_dest_writable(r, home, destination),
        )

    def _console_prep_install(self):
        self._console.clear()
        self._console.append_line("== Installation de la planification ==")
        self._console.append_line("▶ Vérification des droits sur le dossier de sauvegarde")

    def _on_dest_writable(self, result, home, destination):
        if result.exit_code != 0:
            # Message écrit DANS la console (non bloquant + texte sélectionnable /
            # copiable), pas dans une boîte modale : on doit pouvoir copier la
            # commande de correction et aller la lancer sans fermer l'appli.
            self._console.append_html(
                f"<span style='color:{COLORS['danger']};'>✖ Droits insuffisants sur "
                f"« {destination.dir} » — planification NON installée</span>"
            )
            self._console.append_line("")
            self._console.append_line(
                message_droits(destination.dir, str(self._config.get("user")), result.stderr)
            )
            self._fin_installation(False)
            return
        self._console.append_html(
            f"<span style='color:{COLORS['success_log']};'>✔ Droits OK</span>"
        )
        # Relu à l'instant : l'autre PC a pu réinstaller depuis l'affichage.
        self._ssh.run_async(
            build_lire_script_cmd(),
            lambda r: self._on_script_avant_install(r, home, destination),
        )

    def _on_script_avant_install(self, result, home, destination):
        """Un PC en retard ne remet pas son ancien programme sans le dire."""
        if result.exit_code != 0:
            self._fail_install("lecture du programme déjà installé", result)
            return
        if (programme_serveur.version_script(result.stdout)
                > programme_serveur.VERSION_PROGRAMME) and not confirm_action(
            self,
            "Programme plus récent sur le serveur",
            "La sauvegarde du serveur a été programmée par une version plus récente de "
            "l'application. Continuer remettrait l'ancien programme et perdrait ses "
            "corrections.\n\nIl vaut mieux annuler, puis mettre à jour l'application sur "
            "ce PC. Remettre quand même l'ancien programme ?",
            "# Programme du serveur : version "
            f"{programme_serveur.version_script(result.stdout)}\n"
            f"# Programme de ce PC : version {programme_serveur.VERSION_PROGRAMME}",
            danger=True,
        ):
            self._console.append_line(
                "— annulé : mettez d'abord l'application à jour sur ce PC —")
            self._fin_installation(False)
            return
        perdues = reprise_programme.inconnues(
            result.stdout, self._pending_sources, self._config)
        if perdues and not confirm_action(
            self,
            "Applications inconnues ici",
            "Le serveur sauvegarde aussi " + ", ".join(f"« {n} »" for n in perdues)
            + ", que cette application ne connaît pas sur ce PC. Continuer arrêterait "
            "leur sauvegarde automatique. Les copies déjà faites restent.\n\n"
            "Pour les garder, annulez et ajoutez-les d'abord dans « Mes applications ». "
            "Continuer quand même ?",
            "# Retirées du programme de sauvegarde : " + ", ".join(perdues),
            danger=True,
        ):
            self._console.append_line("— annulé : le programme du serveur n'a pas changé —")
            self._fin_installation(False)
            return
        self._finalize_install(home, destination)


    def _finalize_install(self, home, destination):
        paths = chemins_serveur(home)
        # Le script et la ligne cron voient les réglages SAISIS, la config
        # enregistrée ne change pas encore.
        config_prevue = ConfigSurchargee(self._config, self._pending_reglages)
        script_text = generer_script(
            config_prevue, destination, self._pending_sources, self._pending_comptes
        )
        self._pending_script = script_text
        cron_line = ligne_cron(config_prevue, paths["script"], paths["log"])
        apercu = (
            f"# Script installé dans {paths['script']}\n"
            f"{script_text}\n"
            "# --- Bloc ajouté à la crontab ---\n"
            f"{bloc_texte(cron_line, MARQUEUR)}"
        )
        prefix = ""
        if getattr(destination, "avert", None):
            prefix = destination.avert + "\n\n"
        if not confirm_action(
            self,
            "Installer / mettre à jour la planification",
            prefix + "Écrire le script de sauvegarde sur le serveur et programmer "
            "son exécution automatique par cron ?",
            apercu,
        ):
            self._fin_installation(False)
            return
        self._begin()
        self._console.append_line("▶ Création du dossier applicatif")
        self._ssh.run_async(
            f"mkdir -p {shlex.quote(paths['base'])}",
            lambda _r: self._write_script(paths, script_text, cron_line),
        )

    def _write_script(self, paths, script_text, cron_line):
        self._console.append_line("▶ Écriture du script de sauvegarde")
        self._ssh.run_async(
            f"cat > {shlex.quote(paths['script'])}",
            lambda r: self._after_write_script(r, paths, cron_line),
            input_data=script_text,
        )

    def _after_write_script(self, result, paths, cron_line):
        if result.exit_code != 0:
            self._fail_install("écriture du script", result)
            return
        self._console.append_line("▶ Droits d'exécution (chmod 700)")
        self._ssh.run_async(
            f"chmod 700 {shlex.quote(paths['script'])}",
            lambda r: self._after_chmod(r, cron_line),
        )

    def _after_chmod(self, result, cron_line):
        if result.exit_code != 0:
            self._fail_install("chmod du script", result)
            return
        self._console.append_line("▶ Mise à jour de la crontab")
        self._pending_cron_line = cron_line
        self._ssh.run_async("crontab -l", self._on_crontab_read_install)

    def _on_crontab_read_install(self, result):
        current = crontab_actuelle(result.exit_code, result.stdout, result.stderr)
        if current is None:
            # Lecture ratée (coupure, délai…) : réécrire maintenant écraserait
            # les autres tâches cron de l'utilisateur.
            self._fail_install("lecture de la crontab", result)
            return
        nouveau = injecter_bloc(current, self._pending_cron_line, MARQUEUR)
        self._ssh.run_async("crontab -", self._on_crontab_written_install, input_data=nouveau)

    def _on_crontab_written_install(self, result):
        self._end()
        if result.exit_code != 0:
            self._fail_install("écriture de la crontab", result)
            return
        # Le serveur a reçu la planification : c'est maintenant, et seulement
        # maintenant, que réglages et cases cochées deviennent la référence.
        for cle, valeur in self._pending_reglages.items():
            self._config.set(cle, valeur)
        self._enregistrer_cases_auto(self._pending_sources)
        self._config.set("auto_backup_enabled", True)
        # Les réglages partent désormais de ce script-là, qui vient d'eux.
        self._noter_non_reprises([])
        self._config.set(reprise_programme.CLE_REFERENCE,
                         reprise_programme.empreinte(self._pending_script))
        # C'est aussi ce que le serveur exécute : en attendant la relecture,
        # l'ancien script passerait pour un changement fait ailleurs, et les
        # réglages repartiraient en arrière.
        self._script_lu = self._pending_script
        self._lu_a = datetime.now()
        self._script_illisible = False
        self._planif_perimee = False
        self._repris = []
        self._console.append_html(
            f"<span style='color:{COLORS['success_log']};'>✔ Planification installée</span>"
        )
        self._refresh_state()
        self._fin_installation(True)

    def _enregistrer_cases_auto(self, sources_installees):
        """Reporte le champ `auto` des sources installées dans le registre.

        Le fichier est relu juste avant : seul `auto` est repris de
        l'installation, pour ne pas écraser une source modifiée ailleurs
        (rétention, libellé) pendant que la confirmation était ouverte.
        """
        auto_par_id = {s.id: s.auto for s in sources_installees}
        comptes = pg_accounts.charger(pg_accounts.pg_accounts_json_path(self._config))
        sources = backup_sources.charger_pour_config(self._config, comptes)
        for source in sources:
            if source.id in auto_par_id:
                source.auto = auto_par_id[source.id]
        backup_sources.enregistrer(
            backup_sources.backup_sources_json_path(self._config), sources
        )

    def _fail_install(self, etape: str, result):
        self._end()
        self._console.append_html(
            f"<span style='color:{COLORS['danger']};'>✖ Échec : {etape} "
            f"(code {result.exit_code})</span>"
        )
        show_error(self, "Installation interrompue",
                   f"« {etape} » a échoué (voir la console et le journal).")
        self._fin_installation(False)

    # ------------------------------------------------- désactivation
    def _disable(self):
        if self._busy or not self._require_connected():
            return
        if not confirm_action(
            self,
            "Désactiver la planification",
            "Retirer la sauvegarde automatique de la crontab ? Le script reste en "
            "place sur le serveur (inoffensif), seul le déclenchement cron est retiré.",
            f"# Retrait du bloc « {MARQUEUR} » de la crontab :\n"
            "crontab -l | (retrait du bloc géré) | crontab -",
            danger=True,
        ):
            return
        self._begin()
        self._console.clear()
        self._console.append_line("== Désactivation de la planification ==")
        self._console.append_line("▶ Mise à jour de la crontab")
        self._ssh.run_async("crontab -l", self._on_crontab_read_disable)

    def _on_crontab_read_disable(self, result):
        current = crontab_actuelle(result.exit_code, result.stdout, result.stderr)
        if current is None:
            # Même raison qu'à l'installation : sur une lecture ratée, `crontab -`
            # recevrait une crontab vide et effacerait tout.
            self._fail_install("lecture de la crontab", result)
            return
        nouveau = retirer_bloc(current, MARQUEUR)
        self._ssh.run_async("crontab -", self._on_crontab_written_disable, input_data=nouveau)

    def _on_crontab_written_disable(self, result):
        self._end()
        if result.exit_code != 0:
            self._fail_install("écriture de la crontab", result)
            return
        self._config.set("auto_backup_enabled", False)
        self._console.append_html(
            f"<span style='color:{COLORS['success_log']};'>✔ Planification désactivée</span>"
        )
        self._refresh_state()

    # ------------------------------------------------- lancer maintenant
    def _run_now(self):
        if self._busy or not self._require_connected():
            return
        self._ensure_home(self._do_run_now)

    def _do_run_now(self, home):
        paths = chemins_serveur(home)
        self._begin()
        self._console.clear()
        self._console.append_line("== Exécution manuelle de la sauvegarde ==")
        self._console.append_html(
            f"<span style='color:{COLORS['text_secondary']};'>Lance EXACTEMENT le script "
            "que cron exécute la nuit, sans sudo (pour vérifier qu'il tourne bien tel "
            "quel) — pas d'archive de configuration complète ici, voir plus bas si des "
            "avertissements « Permission denied » apparaissent.</span>"
        )
        # Flux SANS plafond de temps ; le pty permet à .stop() de tuer le script.
        self._run_now_lines: list[str] = []
        handle = self._ssh.stream(shlex.quote(paths["script"]))
        self._current_stream = handle
        handle.line_received.connect(self._on_run_now_line)
        handle.finished.connect(self._on_run_finished)

    def geste_en_cours(self) -> str:
        """Libellé du geste qu'une fermeture couperait (contre-relecture du lot 4,
        N2) : le script lancé par « Lancer maintenant » tourne dans un pty, il
        s'arrête avec la connexion."""
        if self._current_stream is not None:
            return "la sauvegarde lancée à la main (Planification), qui serait interrompue"
        return ""

    def _on_run_now_line(self, line: str) -> None:
        self._run_now_lines.append(line)
        self._console.append_line(line)

    def _on_run_finished(self, code: int):
        self._current_stream = None
        self._end()
        if backup_config.contient_avertissements_lecture("\n".join(self._run_now_lines)):
            self._console.append_html(_BANDEAU_AVERTISSEMENT_LECTURE)
        if code == 0 and sortie_deja_en_cours(self._run_now_lines):
            self._console.append_html(
                f"<span style='color:{COLORS['warning']};'>⚠ Une sauvegarde tournait "
                "déjà : rien n'a été lancé. Réessayez quand elle sera finie.</span>"
            )
        elif code == 0:
            self._console.append_html(
                f"<span style='color:{COLORS['success_log']};'>✔ Sauvegarde terminée</span>"
            )
        elif code == -1:
            self._console.append_line("— exécution interrompue —")
        else:
            self._console.append_html(
                f"<span style='color:{COLORS['danger']};'>✖ Sauvegarde en échec (code {code})</span>"
            )
        self._refresh_state()

    # ------------------------------------------------- journal
    def _view_log(self):
        if self._busy or not self._require_connected():
            return
        self._ensure_home(self._do_view_log)

    def _do_view_log(self, home):
        paths = chemins_serveur(home)
        self._ssh.run_async(f"tail -n 200 {shlex.quote(paths['log'])}", self._on_log)

    def _on_log(self, result):
        self._console.clear()
        self._console.append_line("== Journal de la sauvegarde automatique ==")
        if result.exit_code == 0:
            texte = result.stdout.rstrip()
            if backup_config.contient_avertissements_lecture(texte):
                self._console.append_html(_BANDEAU_AVERTISSEMENT_LECTURE)
            self._console.append_line(texte or "(journal vide)")
        else:
            self._console.append_line(
                result.stderr.strip() or "Journal introuvable (aucune exécution encore ?)."
            )

    # ------------------------------------------------- Stop
    def _request_stop(self):
        if self._current_stream is not None:
            self._console.append_line("— arrêt demandé —")
            self._current_stream.stop()

    # ------------------------------------------------- état commun
    def _begin(self):
        self._busy = True
        self._console.set_running(True)
        self._set_controls_enabled(False)

    def _end(self):
        self._busy = False
        self._console.set_running(False)
        self._set_controls_enabled(True)

    def _set_controls_enabled(self, enabled: bool):
        for btn in (self._install_btn, self._disable_btn, self._run_btn,
                    self._log_btn, self._rotation_btn,
                    self._appliquer_btn, self._annuler_btn):
            btn.setEnabled(enabled)
        actif = enabled and bool(self._config.get("auto_backup_enabled"))
        self._disable_btn.setEnabled(actif)
        self._run_btn.setEnabled(actif)

    def _require_connected(self) -> bool:
        if self._ssh.is_connected():
            return True
        show_error(self, "Non connecté",
                   "Connectez-vous au serveur (menu Fichier → Se connecter) avant de gérer la planification.")
        return False

    def minimumSizeHint(self) -> QSize:
        from PySide6.QtCore import QSize
        # Le contenu vit dans une QScrollArea et ses groupes d'actions savent
        # revenir à la ligne : il n'est plus nécessaire d'imposer 600×450 à
        # toute la page composite.
        return QSize(280, 80)


def get_page():
    """Descripteur de page pour la fenêtre principale (registre par importlib)."""
    from ui.main_window import PageDef

    return PageDef("planificateur", "Sauvegardes auto", 48, PlanificateurPage)
