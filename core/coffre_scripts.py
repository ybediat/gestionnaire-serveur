"""core/coffre_scripts.py — scripts générés du coffre hors-site.

Deux scripts shell, produits par des fonctions PURES (aucun Qt, aucun SSH),
sur le modèle de `generer_script` de la sauvegarde automatique, qu'ils ne
modifient pas (le coffre est un système à part, choix de Yannis du
19/12/2026) :

  * `generer_script_envoi` : l'envoi de nuit sur le PRINCIPAL. Verrou, tunnel,
    puis pour chaque élément : maintenance ou arrêt, envoi des dossiers par le
    conteneur restic, envoi des bases en flux par le binaire, remise en
    service garantie par `trap`. Il écrit un rapport (une ligne JSON par
    envoi), l'état `<code> <epoch>` et prévient Kuma ;
  * `generer_script_nettoyage` : sur le SECOND SERVEUR, en root. Il lit les
    versions, REFUSE de nettoyer s'il repère de fausses versions (datées dans
    le futur, rafales : même règle que `coffre_restic.anomalies_versions`),
    puis `forget --prune`, et le contrôle d'intégrité le dimanche.

Aucun secret dans ces scripts : ils lisent les fichiers chmod 600 du coffre.
La mise en maintenance de Nextcloud et l'arrêt à froid sont RÉÉCRITS ici
plutôt que tirés du script de la sauvegarde automatique, pour ne pas toucher
à ce dernier (duplication voulue, couverte par `tests/test_coffre_scripts.py`).
"""
from __future__ import annotations

import posixpath
import re
import shlex
from dataclasses import dataclass

from core import coffre_restic as cr
from core.backup_storage import (  # noqa: F401 (réexport pour les tests)
    ATTENTE_APPLICATIONS_S,
    VERROU_APPLICATIONS_REL,
    lignes_verrou_applications,
)
from core.kuma import bloc_heartbeat

# ============================================================================
#                                CONSTANTES
# ============================================================================
# Marqueur du bloc cron du principal : DIFFÉRENT de celui de la sauvegarde
# automatique, pour que l'un ne lise ni ne réécrive jamais l'autre.
MARQUEUR_CRON_ENVOI = "gestionnaire-serveur : coffre hors-site (ne pas éditer)"

SCRIPT_ENVOI = "envoi-nuit.sh"
JOURNAL_ENVOI = "envoi-nuit.log"
FICHIER_RAPPORT = "dernier-envoi.jsonl"   # une ligne JSON par envoi de la nuit

# Horaires par défaut : l'envoi après la sauvegarde locale (3 h par défaut),
# le nettoyage en fin de matinée, loin de l'envoi. L'envoi attend jusqu'à
# 30 min un verrou du nettoyage (`--retry-lock`), l'inverse est inutile.
HEURE_ENVOI_DEFAUT = (4, 30)          # (heure, minute)
HEURE_NETTOYAGE_DEFAUT = (11, 0)

# Second serveur : fichiers dans le dossier du coffre (root, 700).
SCRIPT_NETTOYAGE = "nettoyage.sh"
JOURNAL_NETTOYAGE = "nettoyage.log"
FICHIER_ETAT_NETTOYAGE = "dernier-nettoyage"   # `<code> <epoch> <étape>`
FICHIER_ANOMALIES = "anomalies.txt"
FICHIER_CONTROLE = "dernier-controle"          # `<epoch>` du dernier check réussi
FICHIER_CRON_NETTOYAGE = "/etc/cron.d/gestionnaire-serveur-coffre"

# Code du nettoyage refusé pour cause de fausses versions.
CODE_ANOMALIES = 2


# Délai laissé à une application arrêtée pour l'envoi (`docker stop -t`) :
# OpenCloud vide ses files en s'éteignant, les 10 s par défaut le coupaient en
# pleine écriture (relecture du 21/12/2026 ; même valeur que la sauvegarde à
# froid locale et la restauration sur place).
ARRET_ENVOI_S = 60


# Restauration sur place (`core/coffre_sur_place.py`) : résultat de la dernière,
# et marque d'une application restée à moitié restaurée (que l'envoi saute).
FICHIER_ETAT_SUR_PLACE = "dernier-sur-place"
PREFIXE_INACHEVE = "sur-place-inacheve-"


def _commentaire(texte) -> str:
    """Texte sûr dans un commentaire shell : une seule ligne, sans contrôle."""
    return " ".join(str(texte or "").replace("\x00", " ").split())


def _heure(valeur, defaut: tuple[int, int]) -> tuple[int, int]:
    try:
        heure, minute = int(valeur[0]), int(valeur[1])
    except (TypeError, ValueError, IndexError):
        return defaut
    if not (0 <= heure <= 23 and 0 <= minute <= 59):
        return defaut
    return heure, minute


# ============================================================================
#                     SCRIPT DE NUIT DU PRINCIPAL (ENVOI)
# ============================================================================
def _commande_occ(conteneur: str, etat: str) -> str:
    """Même commande que `modules.nextcloud.build_occ_cmd` (réécrite ici : ce
    module-là importe Qt, et le coffre ne doit pas dépendre de la page
    Nextcloud)."""
    return (
        f"docker exec -u www-data {shlex.quote(conteneur)} php occ "
        f"maintenance:mode {shlex.quote('--' + etat)}"
    )


def _nom_partie_base(base: cr.BaseCoffre) -> str:
    """Nom de partie sûr pour un fichier et pour le JSON du rapport."""
    return f"base-{base.type}-{base.conteneur}"


def generer_script_envoi(
    cible: cr.CibleCoffre,
    elements: list[cr.ElementCoffre],
    *,
    limite_envoi_kio: int = 0,
    url_kuma: str | None = None,
) -> str:
    """Script complet de l'envoi de nuit (à poser dans
    `~/.coffre-hors-site/envoi-nuit.sh`, lancé par cron ou par « Envoyer
    maintenant », détaché de la connexion SSH : voir
    `core.coffre_etat.build_envoyer_maintenant_cmd`).

    Sûreté :
      * un seul accès au coffre à la fois (`flock`) : l'envoi attend la fin d'un
        rapatriement, puis renonce en le notant (code 75) ;
      * chaque service arrêté ou mis en maintenance est remis en marche par
        `remettre_en_service`, appelée après chaque élément ET par le `trap`
        de sortie (échec, signal) ; un conteneur déjà arrêté avant l'envoi
        n'est jamais démarré ;
      * si la préparation d'un élément échoue (maintenance refusée, arrêt
        impossible), ses fichiers ne partent pas à chaud : l'élément est noté
        en échec et la nuit continue avec les suivants ;
      * le tunnel est refermé en sortie quoi qu'il arrive.

    Code final (`$CODE`) : 0 tout bon, 3 au moins un envoi incomplet, 1 au
    moins un échec. Kuma passe en « down » sur un échec, ou sur un code 3 dû
    à un dossier introuvable (erreur de réglage qui se répéterait chaque nuit).
    """
    actifs = [e for e in elements if e.actif]
    lignes: list[str] = []
    add = lignes.append
    barre = "# " + "=" * 62
    add("#!/bin/sh")
    add(barre)
    add("#  Coffre hors-site : envoi de nuit — Gestionnaire Serveur")
    add("#  Fichier GÉNÉRÉ AUTOMATIQUEMENT — NE PAS ÉDITER À LA MAIN.")
    add("#  (Réinstaller l'envoi depuis l'application remplace ce fichier.)")
    contenu = ", ".join(_commentaire(e.libelle) for e in actifs) or "(rien)"
    add(f"#  Éléments : {contenu}.")
    add("#  Aucun mot de passe ici : ils sont lus dans ~/.coffre-hors-site/ (chmod 600).")
    add(barre)
    add("set -u")
    add("umask 077")
    add(f"mkdir -p {cr._shell(cr.DOSSIER)} || exit 1")
    add(cr.debut_script_verrou_envoi())
    # Pas en même temps que la sauvegarde locale de nuit (mêmes applications).
    for ligne in lignes_verrou_applications(
        echec=(f'echo "{cr.CODE_DEJA_EN_COURS} $(date +%s)" > '
               f'{cr._shell(cr.chemin(cr.FICHIER_ETAT))}; exit {cr.CODE_DEJA_EN_COURS}'),
        attente=("echo \"[$(date '+%d/%m/%Y %H:%M:%S')] Sauvegarde locale en cours : "
                 "attente de sa fin\""),
    ):
        add(ligne)
    add("")
    add('COFFRE="$HOME/.coffre-hors-site"')
    add(f'RAPPORT="$COFFRE/{FICHIER_RAPPORT}"')
    add("CODE=0")
    add("ALERTE=0")
    add("log() { echo \"[$(date '+%d/%m/%Y %H:%M:%S')] $*\"; }")
    add("")
    add("# Une ligne JSON par envoi : élément, partie, code, fin, résumé de restic.")
    add("# Seuls des identifiants sûrs (a-z, 0-9, -, _, .) y sont écrits.")
    add("noter() {")
    add('    resume=$(tail -n 1 "$4" 2>/dev/null)')
    add('    case "$resume" in "{"*"}") ;; *) resume=null ;; esac')
    add("    printf '{\"element\":\"%s\",\"partie\":\"%s\",\"code\":%s,\"fin\":%s,\"resume\":%s}\\n' \\")
    add('        "$1" "$2" "$3" "$(date +%s)" "$resume" >> "$RAPPORT.tmp"')
    add("}")
    add("")
    add("# Garde le pire résultat : 0 < 3 (incomplet) < 1 (échec).")
    add("gravite() {")
    add('    case "$1" in')
    add("        0) ;;")
    add('        3) [ "$CODE" = 0 ] && CODE=3 ;;')
    add("        *) CODE=1 ;;")
    add("    esac")
    add("}")
    add("")
    add("# Marque d'une restauration sur place : périmée si l'application a")
    add("# démarré DEPUIS (même règle que la restauration). Elle a alors pu servir,")
    add("# ses données d'aujourd'hui doivent partir au coffre (M7).")
    add("marque_perimee() {")
    add('    C=$2')
    add('    set -- $(cat "$1" 2>/dev/null)')
    add('    case "${1:-}" in vide|coupee) shift ;; esac')
    add('    case "${1:-}" in ""|*[!0-9]*) return 1 ;; esac')
    add("    D=$(docker inspect -f '{{.State.StartedAt}}' \"$C\" 2>/dev/null) || return 1")
    add('    D=$(date -d "$D" +%s 2>/dev/null) || return 1')
    add('    [ "$D" -gt "$1" ]')
    add("}")
    add("")

    # --- Remise en service : une variable par service préparé ---
    add("# Remet en service ce que CE script a arrêté ou mis en maintenance.")
    for n, element in enumerate(actifs, 1):
        if element.mode:
            add(f"PREPARE_{n}=0")
    add("remettre_en_service() {")
    vide = True
    for n, element in enumerate(actifs, 1):
        nom = _commentaire(element.libelle)
        if element.mode == "maintenance_nextcloud":
            vide = False
            add(f'    if [ "$PREPARE_{n}" = 1 ]; then')
            add(f"        if {_commande_occ(element.conteneur, 'off')} >/dev/null 2>&1; then")
            add(f'            PREPARE_{n}=0; log "{nom} : maintenance terminée"')
            add("        else")
            add(f'            log "ERREUR : {nom} reste en maintenance"; CODE=1')
            add("        fi")
            add("    fi")
        elif element.mode == "arret":
            vide = False
            add(f'    if [ "$PREPARE_{n}" = 1 ]; then')
            add(f"        if docker start {shlex.quote(element.conteneur)} >/dev/null 2>&1; then")
            add(f'            PREPARE_{n}=0; log "{nom} : redémarré"')
            add("        else")
            add(f'            log "ERREUR : {nom} n\'a pas redémarré"; CODE=1')
            add("        fi")
            add("    fi")
    if vide:
        add("    :")
    add("}")
    add("")

    # --- Sortie : toujours exécutée ---
    add("fin() {")
    add("    remettre_en_service")
    add(f"    {cr.build_fermer_tunnel_cmd(cible)}")
    add('    [ -f "$RAPPORT.tmp" ] && mv -f "$RAPPORT.tmp" "$RAPPORT"')
    add(f'    echo "$CODE $(date +%s)" > "$COFFRE/{cr.FICHIER_ETAT}" 2>/dev/null || true')
    add('    if [ "$CODE" = 0 ] || { [ "$CODE" = 3 ] && [ "$ALERTE" = 0 ]; }; then CODE_KUMA=0; else CODE_KUMA=1; fi')
    kuma = bloc_heartbeat(url_kuma)
    if kuma:
        add("    # Sous-shell : le battement de cœur lit $CODE, qu'il ne doit pas modifier.")
        add('    ( CODE="$CODE_KUMA"; REPLI=0')
        for ligne in kuma.rstrip("\n").split("\n"):
            add("      " + ligne)
        add("    )")
    add('    log "Fin de l\'envoi, code $CODE"')
    # Une remise en service ratée dans cette fonction doit se voir dans le
    # code de sortie du script (pas seulement dans `dernier-envoi`).
    add('    exit "$CODE"')
    add("}")
    add("trap fin EXIT")
    add("trap 'CODE=1; exit 130' INT TERM HUP")
    add("")
    add(': > "$RAPPORT.tmp"')
    add('log "Début de l\'envoi"')
    # Accolades indispensables : la commande d'ouverture est une LISTE
    # (« { ancien tunnel refermé; }; ssh … ») et `if ! a; b` ne nierait que `a`.
    add(f"if ! {{ {cr.build_ouvrir_tunnel_cmd(cible)}; }}; then")
    add('    log "ERREUR : impossible d\'ouvrir le tunnel vers le second serveur"')
    add("    noter tunnel ouverture 1 /dev/null")
    add("    CODE=1")
    add("    exit 1")
    add("fi")
    add("# Verrous laissés par un envoi coupé net (seuls les verrous périmés partent).")
    add(f'{cr.build_unlock_cmd()} >/dev/null 2>&1 || log "AVERTISSEMENT : verrous non vérifiés"')
    add("")

    if elements:
        # En premier : même si la suite échoue, la liste est au coffre.
        add("# --- Liste des applications (pour un serveur reconstruit) ---")
        add(f'{{ {cr.build_backup_liste_cmd(limite_envoi_kio)} 2>"$COFFRE/derniere-nuit-liste.err"; '
            'echo $? > "$COFFRE/.rc"; } | tail -n 1 > "$COFFRE/.resume"')
        add('RC=$(cat "$COFFRE/.rc" 2>/dev/null || echo 1)')
        add(f'noter {cr.ELEMENT_LISTE} liste "$RC" "$COFFRE/.resume"')
        add('gravite "$RC"')
        add('log "Liste des applications : envoi terminé, code $RC"')
        add("")

    for n, element in enumerate(actifs, 1):
        nom = _commentaire(element.libelle)
        mode = cr.LIBELLES_MODES.get(element.mode, element.mode)
        add(f"# --- {n}. {nom} ({mode}) ---")
        add(f"PRET_{n}=1; RAISON=preparation")
        # Restauration sur place coupée : des données à moitié restaurées ne
        # doivent pas devenir la dernière version du coffre.
        marque = f'"$COFFRE/{PREFIXE_INACHEVE}{element.id}"'
        if element.conteneur:
            add(f"if [ -e {marque} ] && marque_perimee {marque} {shlex.quote(element.conteneur)}; then")
            add(f'    rm -f -- {marque} && log "{nom} : a redémarré depuis une restauration '
                'inachevée, sa marque est retirée"')
            add("fi")
        add(f'if [ -e {marque} ]; then')
        add(f'    PRET_{n}=0; RAISON=inachevee; '
            f'log "ERREUR : {nom} attend la fin d\'une restauration, rien n\'est envoyé"')
        if element.mode == "maintenance_nextcloud":
            add(f"elif {_commande_occ(element.conteneur, 'on')} >/dev/null 2>&1; then")
            add(f'    PREPARE_{n}=1; log "{nom} : maintenance activée"')
            add("else")
            add(f'    PRET_{n}=0; log "ERREUR : {nom} refuse la maintenance, rien n\'est envoyé"')
        elif element.mode == "arret":
            conteneur = shlex.quote(element.conteneur)
            add(f"elif [ \"$(docker inspect -f '{{{{.State.Running}}}}' {conteneur} 2>/dev/null)\" = true ]; then")
            add(f"    if docker stop -t {ARRET_ENVOI_S} {conteneur} >/dev/null 2>&1; then")
            add(f'        PREPARE_{n}=1; log "{nom} : arrêté pour l\'envoi"')
            add("    else")
            add(f'        PRET_{n}=0; log "ERREUR : {nom} ne s\'arrête pas, rien n\'est envoyé"')
            add("    fi")
        add("fi")
        add(f'if [ "$PRET_{n}" = 1 ]; then')
        parties: list[tuple[str, str]] = []
        if element.chemins:
            parties.append(("dossiers", cr.build_backup_dossiers_cmd(element, limite_envoi_kio)))
        for base in element.bases:
            parties.append((
                _nom_partie_base(base),
                cr.build_backup_base_cmd(element, base, limite_envoi_kio),
            ))
        if element.pile:
            # Compose, `.env` et fichiers de la pile : un serveur reconstruit
            # retrouve ainsi la configuration d'origine.
            parties.append(("pile", cr.build_backup_pile_cmd(element, limite_envoi_kio)))
        for partie, commande in parties:
            erreurs = f'"$COFFRE/derniere-nuit-{element.id}-{partie}.err"'
            add(f'    log "{nom} : envoi ({partie})"')
            add(f'    {{ {commande} 2>{erreurs}; echo $? > "$COFFRE/.rc"; }} '
                f'| tail -n 1 > "$COFFRE/.resume"')
            add('    RC=$(cat "$COFFRE/.rc" 2>/dev/null || echo 1)')
            add(f'    noter {element.id} {partie} "$RC" "$COFFRE/.resume"')
            add('    gravite "$RC"')
            if partie == "dossiers":
                add(f"    grep -q 'does not exist' {erreurs} 2>/dev/null && ALERTE=1")
            add(f'    log "{nom} : {partie} terminé, code $RC"')
        add("else")
        add(f'    noter {element.id} "$RAISON" 1 /dev/null')
        add("    CODE=1")
        add("fi")
        add("remettre_en_service")
        add("")
    add('rm -f -- "$COFFRE/.rc" "$COFFRE/.resume"')
    add('exit "$CODE"')
    script = "\n".join(lignes) + "\n"
    verifier_script_principal(script)
    return script


def verifier_script_principal(script: str) -> str:
    """Relit le script de nuit ENTIER avec la garde du principal
    (`cr.verifier_commande_principal`) : aucune commande qui oublie ou efface
    ne doit pouvoir s'y glisser, même par un élément mal formé ou une erreur
    de code. Les lignes de commentaire sont écartées avant : une apostrophe
    (« l'envoi ») y ouvrirait une citation sans fin pour le découpage du
    shell. Lève ValueError si le script est refusé ; le renvoie sinon."""
    commandes = "\n".join(
        ligne for ligne in script.split("\n") if not ligne.lstrip().startswith("#")
    )
    cr.verifier_commande_principal(commandes)
    return script


def chemins_envoi(home: str) -> dict:
    """Chemins absolus du script et du journal, à partir du `$HOME` résolu
    (cron n'accepte pas `~` de façon fiable)."""
    base = posixpath.join(home, cr.DOSSIER[2:])
    return {
        "dossier": base,
        "script": posixpath.join(base, SCRIPT_ENVOI),
        "journal": posixpath.join(base, JOURNAL_ENVOI),
    }


def ligne_cron_envoi(script: str, journal: str, horaire=HEURE_ENVOI_DEFAUT) -> str:
    """Ligne de la crontab du compte SSH, posée entre les marqueurs du coffre
    (`modules.planificateur.injecter_bloc` avec `MARQUEUR_CRON_ENVOI`)."""
    heure, minute = _heure(horaire, HEURE_ENVOI_DEFAUT)
    return f"{minute} {heure} * * * {shlex.quote(script)} >> {shlex.quote(journal)} 2>&1"


# ============================================================================
#                 SCRIPT DU SECOND SERVEUR (NETTOYAGE, CONTRÔLE)
# ============================================================================
# Filtre jq des fausses versions : même règle que
# `coffre_restic.anomalies_versions` (versions datées de plus d'une heure dans
# le futur ; versions antidatées, arrivées après une version de leur série qui
# se dit plus récente — `coffre_restic.versions_antidatees` ; plus de SEUIL
# versions d'une même série — élément + chemins — dans les dernières 24
# heures). Une ligne par anomalie, sans texte libre : « futur <nombre> »,
# « antidatee <nombre> » ou « rafale <élément> <nombre> ». La date d'arrivée
# (`arrivee`) est ajoutée à la liste par `commande_versions_datees`. Les dates de restic
# portent leur fuseau (`+01:00`), que `fromdateiso8601` ne lit pas : il est
# retiré puis compensé à la main. Une date illisible est ignorée, comme dans
# `anomalies_versions`.
FILTRE_ANOMALIES_JQ = r"""
def epoque:
  capture("^(?<d>[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(\\.[0-9]+)?(?<z>Z|[+-][0-9]{2}:[0-9]{2})$") as $c
  | ($c.d + "Z" | fromdateiso8601)
    - (if $c.z == "Z" then 0
       else (($c.z[0:1] + "1") | tonumber)
            * (($c.z[1:3] | tonumber) * 3600 + ($c.z[4:6] | tonumber) * 60)
       end);
@@RETARD@@ as $retard
| [ .[] | {
    e: ((.tags // []) | map(select(startswith("source:")) | ltrimstr("source:")) | (.[0] // "")),
    p: ((.paths // []) | join("\n")),
    t: ((.time // "") | (try epoque catch null)),
    a: (.arrivee // null)
  } ]
| ( [ .[] | select(.t != null and (.t - $maintenant) > $tolerance) ] | length ) as $futur
| ( [ group_by([.e, .p])[] as $s | $s[] | select(.t != null and .a != null) | . as $v
      | select(any($s[]; .t != null and .a != null
                   and .t > $v.t + $retard and .a + $retard < $v.a)) ] | length ) as $antidate
| ( if $futur > 0 then "futur \($futur)" else empty end ),
  ( if $antidate > 0 then "antidatee \($antidate)" else empty end ),
  ( [ .[] | select(.t != null and ($maintenant - .t) >= 0 and ($maintenant - .t) <= 86400) ]
    | group_by([.e, .p]) | .[] | select(length > $seuil)
    | "rafale \(if .[0].e == "" then "-" else .[0].e end) \(length)" )
""".strip().replace("@@RETARD@@", str(cr.TOLERANCE_ARRIVEE_S))


# Ajoute à chaque version (`snapshots --json`, fichier `$v`) sa date
# d'ARRIVÉE sur le second serveur, lue dans la liste « <id> <epoch> » des
# fichiers du dépôt (entrée brute). Une version sans fichier garde `null`.
FILTRE_ARRIVEES_JQ = r"""
(split("\n") | map(select(length > 0) | split(" ") | select(length == 2)
   | {key: .[0], value: (.[1] | tonumber | floor)}) | from_entries) as $a
| $v[0] | map(. + {arrivee: ($a[.id] // null)})
""".strip()


def commande_versions_datees(snapshots: str, variable_dossier: str, depot: str) -> str:
    """Liste des versions (JSON, une ligne) enrichie de leur date d'arrivée.

    Lancée en root SUR LE SECOND SERVEUR, dans un script où
    `$<variable_dossier>` désigne le dossier du coffre. La date d'arrivée est
    celle du fichier `donnees/<dépôt>/snapshots/<id>`, écrit par rest-server à
    la réception : le principal ne peut pas la choisir, contrairement à la date
    annoncée de la version (voir `coffre_restic.versions_antidatees`). jq est
    requis ; fichiers de travail laissés dans le dossier du coffre (root, 700).
    """
    if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", variable_dossier):
        raise ValueError("Variable de dossier invalide.")
    if not cr._RE_UTILISATEUR.fullmatch(depot):
        raise ValueError("Nom de dépôt invalide.")
    d = '"$' + variable_dossier + '"'
    return (
        f"{snapshots} > {d}/versions.brut.tmp && "
        f"find {d}/donnees/{shlex.quote(depot)}/snapshots -maxdepth 1 -type f "
        f"-printf '%f %T@\\n' > {d}/arrivees.tmp && "
        f"jq -c -R -s --slurpfile v {d}/versions.brut.tmp "
        f"{shlex.quote(FILTRE_ARRIVEES_JQ)} {d}/arrivees.tmp"
    )


def _dossier_second(dossier) -> str:
    propre = posixpath.normpath(str(dossier or "").strip())
    if not re.fullmatch(r"/[A-Za-z0-9._/+@-]*", propre) or propre == "/":
        raise ValueError("Dossier du coffre invalide sur le second serveur.")
    return propre


def generer_script_nettoyage(dossier: str, depot: str, retention: cr.Retention) -> str:
    """Script complet du second serveur (à poser dans
    `<dossier>/nettoyage.sh`, root, 700, lancé par `/etc/cron.d`).

    Ordre, chaque étape notée dans `dernier-nettoyage` (`<code> <epoch> <étape>`) :
      1. lire les versions (`snapshots --json`) ;
      2. chercher les fausses versions (jq). S'il y en a : AUCUN nettoyage,
         code 2, détail dans `anomalies.txt`. Mieux vaut un disque qui se
         remplit qu'un nettoyage qui effacerait les bonnes versions ;
      3. `forget --prune` avec la rétention par durées ;
      4. le dimanche : `check`, avec relecture de 5 % des données le premier
         dimanche du mois.
    Sans jq, le nettoyage est refusé (code 1, étape `jq-absent`) : le
    contrôle des fausses versions n'est jamais sauté en silence.
    """
    base = _dossier_second(dossier)
    q = shlex.quote
    lignes: list[str] = []
    add = lignes.append
    barre = "# " + "=" * 62
    add("#!/bin/sh")
    add(barre)
    add("#  Coffre hors-site : nettoyage et contrôle — Gestionnaire Serveur")
    add("#  Fichier GÉNÉRÉ AUTOMATIQUEMENT — NE PAS ÉDITER À LA MAIN.")
    add("#  Seul endroit où d'anciennes versions sont oubliées : le serveur")
    add("#  principal, lui, ne peut qu'en ajouter (append-only).")
    add(f"#  Rétention : une par jour pendant {retention.quotidiennes} jours, "
        f"une par semaine pendant {retention.hebdomadaires} semaines, "
        f"une par mois pendant {retention.mensuelles} mois.")
    add(barre)
    add("set -u")
    add("umask 077")
    add(f"DOSSIER={q(base)}")
    add(f'ETAT="$DOSSIER/{FICHIER_ETAT_NETTOYAGE}"')
    add('exec 9>"$DOSSIER/nettoyage.lock" && flock -n 9 || exit 75')
    add("log() { echo \"[$(date '+%d/%m/%Y %H:%M:%S')] $*\"; }")
    add('etat() { echo "$1 $(date +%s) $2" > "$ETAT"; log "étape $2 : code $1"; }')
    add("")
    add("if ! command -v jq >/dev/null 2>&1; then")
    add('    etat 1 jq-absent; exit 1')
    add("fi")
    add("")
    add("# 1. Versions présentes")
    snapshots = cr.commande_restic_second(["--json", "snapshots"], base, depot)
    # Avec la date d'arrivée de chacune : seule preuve d'une version antidatée.
    datees = commande_versions_datees(snapshots, "DOSSIER", depot)
    add(f'if ! {{ {datees}; }} > "$DOSSIER/versions.json.tmp" 2>"$DOSSIER/nettoyage.err"; then')
    add("    etat 1 lecture; exit 1")
    add("fi")
    add('mv -f "$DOSSIER/versions.json.tmp" "$DOSSIER/versions.json"')
    add("")
    add("# 2. Fausses versions ? Si oui, on ne nettoie pas.")
    add(f"FILTRE={q(FILTRE_ANOMALIES_JQ)}")
    add('if ! ANOMALIES=$(jq -r --argjson maintenant "$(date +%s)" '
        f"--argjson seuil {cr.SEUIL_VERSIONS_PAR_JOUR} "
        f"--argjson tolerance {cr.TOLERANCE_FUTUR_S} "
        '"$FILTRE" "$DOSSIER/versions.json" 2>>"$DOSSIER/nettoyage.err"); then')
    add("    etat 1 analyse; exit 1")
    add("fi")
    add(f'printf \'%s\\n\' "$ANOMALIES" | sed \'/^$/d\' > "$DOSSIER/{FICHIER_ANOMALIES}"')
    add(f'if [ -s "$DOSSIER/{FICHIER_ANOMALIES}" ]; then')
    add(f"    etat {CODE_ANOMALIES} anomalies; exit {CODE_ANOMALIES}")
    add("fi")
    add("")
    add("# 3. Oubli des versions hors rétention, puis libération de la place")
    nettoyage = cr.build_nettoyage_cmd(retention, base, depot)
    add(f'if ! {nettoyage} > "$DOSSIER/dernier-nettoyage.json" 2>>"$DOSSIER/nettoyage.err"; then')
    add("    etat 1 nettoyage; exit 1")
    add("fi")
    add("# États « avant restauration » : tous gardés un temps après le plus récent.")
    filets = cr.build_nettoyage_filets_cmd(base, depot)
    add(f'if ! {filets} > "$DOSSIER/dernier-nettoyage-filets.json" 2>>"$DOSSIER/nettoyage.err"; then')
    add("    etat 1 nettoyage; exit 1")
    add("fi")
    add("")
    add("# 4. Contrôle d'intégrité le dimanche ; relecture de 5 % le premier du mois")
    add('if [ "$(date +%u)" = 7 ]; then')
    add('    if [ "$(date +%d)" -le 7 ]; then')
    add(f"        CONTROLE={q(cr.build_controle_cmd(base, depot, relecture=True))}")
    add("    else")
    add(f"        CONTROLE={q(cr.build_controle_cmd(base, depot))}")
    add("    fi")
    add('    if ! sh -c "$CONTROLE" >> "$DOSSIER/nettoyage.err" 2>&1; then')
    add("        etat 1 controle; exit 1")
    add("    fi")
    add(f'    date +%s > "$DOSSIER/{FICHIER_CONTROLE}"')
    add("fi")
    add("etat 0 termine")
    add("exit 0")
    return "\n".join(lignes) + "\n"


def contenu_cron_nettoyage(dossier: str, horaire=HEURE_NETTOYAGE_DEFAUT) -> str:
    """Contenu de `/etc/cron.d/gestionnaire-serveur-coffre` (champ utilisateur
    `root` : le dépôt appartient à root)."""
    base = _dossier_second(dossier)
    heure, minute = _heure(horaire, HEURE_NETTOYAGE_DEFAUT)
    script = shlex.quote(posixpath.join(base, SCRIPT_NETTOYAGE))
    journal = shlex.quote(posixpath.join(base, JOURNAL_NETTOYAGE))
    return (
        "# Coffre hors-site : nettoyage et contrôle — Gestionnaire Serveur (ne pas éditer)\n"
        "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n"
        f"{minute} {heure} * * * root {script} >> {journal} 2>&1\n"
    )


# ============================================================================
#                       LECTURE DES RÉSULTATS PAR L'APPLI
# ============================================================================
@dataclass(frozen=True)
class EtatNettoyage:
    code: int
    epoch: int
    etape: str


def lire_etat_nettoyage(sortie) -> EtatNettoyage | None:
    """`dernier-nettoyage` (`<code> <epoch> <étape>`), `None` si absent."""
    morceaux = cr._nettoyer_sortie(sortie).split()
    if len(morceaux) < 3:
        return None
    try:
        return EtatNettoyage(int(morceaux[0]), int(morceaux[1]), morceaux[2])
    except ValueError:
        return None


_LIBELLES_ETAPES = {
    "termine": "Nettoyage réussi.",
    "anomalies": "Nettoyage SUSPENDU : de fausses versions ont été repérées "
                 "dans le coffre. Rien n'a été effacé.",
    "jq-absent": "Nettoyage impossible : l'outil jq manque sur le second "
                 "serveur. Rejouez la mise en place du coffre.",
    "lecture": "Nettoyage impossible : le coffre n'a pas pu être lu sur le second serveur.",
    "analyse": "Nettoyage impossible : la liste des versions n'a pas pu être analysée.",
    "nettoyage": "Le nettoyage des anciennes versions a échoué.",
    "controle": "Le contrôle d'intégrité du coffre a signalé un problème.",
}


def libelle_etat_nettoyage(etat: EtatNettoyage | None) -> tuple[str, bool]:
    """(phrase rédigée, en échec ?) ; date JJ/MM/AAAA à l'heure de ce PC."""
    from datetime import datetime

    if etat is None:
        return "Aucun nettoyage enregistré sur le second serveur pour l'instant.", False
    try:
        quand = datetime.fromtimestamp(etat.epoch).strftime("%d/%m/%Y à %H:%M")
    except (OverflowError, OSError, ValueError):
        quand = "à une date illisible"
    texte = _LIBELLES_ETAPES.get(etat.etape, f"Nettoyage terminé (code {etat.code}).")
    return f"{texte} ({quand})", etat.code != 0


def lire_anomalies_nettoyage(texte) -> list[str]:
    """Messages rédigés d'après `anomalies.txt` (mêmes phrases que
    `coffre_restic.anomalies_versions`). Les lignes inconnues sont ignorées :
    rien du fichier n'est recopié tel quel, sauf l'identifiant validé."""
    messages: list[str] = []
    for ligne in cr._nettoyer_sortie(texte).split("\n"):
        morceaux = ligne.split()
        if len(morceaux) == 2 and morceaux[0] == "futur" and morceaux[1].isdigit():
            messages.append(
                f"{morceaux[1]} version(s) datée(s) dans le futur : le serveur "
                "principal a peut-être été piraté."
            )
        elif len(morceaux) == 2 and morceaux[0] == "antidatee" and morceaux[1].isdigit():
            messages.append(
                f"{morceaux[1]} version(s) antidatée(s) : arrivées après des versions qui "
                "se disent plus récentes. Le serveur principal a peut-être été piraté, "
                "ou son horloge a reculé."
            )
        elif len(morceaux) == 3 and morceaux[0] == "rafale" and morceaux[2].isdigit():
            ident = morceaux[1] if re.fullmatch(r"[a-z0-9-]{1,48}", morceaux[1]) else "sans élément"
            messages.append(
                f"« {ident} » : {morceaux[2]} versions en 24 heures, bien plus "
                "qu'une par nuit."
            )
    return messages


@dataclass(frozen=True)
class LigneRapport:
    element: str
    partie: str
    code: int
    fin: int
    resume: cr.ResumeEnvoi | None


def lire_rapport(texte) -> list[LigneRapport]:
    """Lignes de `dernier-envoi.jsonl`, dans l'ordre de la nuit. Une ligne
    illisible est ignorée."""
    import json

    lignes: list[LigneRapport] = []
    for brute in cr._nettoyer_sortie(texte).split("\n"):
        brute = brute.strip()
        if not brute.startswith("{"):
            continue
        try:
            objet = json.loads(brute)
        except ValueError:
            continue
        if not isinstance(objet, dict):
            continue
        try:
            code = int(objet.get("code"))
            fin = int(objet.get("fin") or 0)
        except (TypeError, ValueError):
            continue
        resume = objet.get("resume")
        lignes.append(LigneRapport(
            element=str(objet.get("element") or ""),
            partie=str(objet.get("partie") or ""),
            code=code,
            fin=fin,
            resume=cr.lire_resume_envoi(json.dumps(resume)) if isinstance(resume, dict) else None,
        ))
    return lignes
