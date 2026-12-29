"""modules/restauration_essai.py — « Test complet » de la page Restauration.

Démarre une COPIE de l'application avec les données d'un paquet `.gsbackup`,
vérifie qu'elle repart (conteneurs stables, réponse web, fichiers et base
présents), puis la détruit. Toute la logique et les gardes sont dans
`core/essai_restauration.py` (testé sans Qt) ; ici, l'enchaînement des étapes
dans la console de la page, la confirmation et le verdict.

Deux temps :
  1. une ANALYSE en lecture seule (paquet, vraie stack, place, restes d'un
     test précédent) qui fabrique le plan de la copie ;
  2. après confirmation (commande exacte affichée), la copie : création sans
     démarrage, données, bases, démarrage, contrôles, puis nettoyage TOUJOURS,
     même après un échec ou un arrêt demandé.

Jamais automatique : seulement ce clic (règle « Restauration » de CLAUDE.md).
La vraie application n'est ni arrêtée ni touchée.
"""
from __future__ import annotations

import posixpath
import shlex
from datetime import datetime

from PySide6.QtWidgets import QMessageBox

from core import backup_manifest, backup_sources, pg_accounts
from core import essai_restauration as essai
from core.recharge_bases import build_restore_dumpall_reel_cmd, build_restore_maria_reel_cmd
from modules.backups import IMAGE_TAR_XATTRS, format_timestamp
from modules.restauration import (
    DOSSIER_TRAVAIL_REL,
    _Etape,
    build_restore_archive_a_froid_cmd,
    build_verif_integrite_cmd,
    build_conteneur_running_cmd,
)
from ui.helpers import confirm_action, show_error

try:
    from modules.nextcloud import build_occ_cmd, parse_occ_status
except ImportError:  # pragma: no cover - dépend de la présence de la page Nextcloud
    build_occ_cmd = None
    parse_occ_status = None

TITRE_EVENEMENT = "Test de restauration complet"


def _non_bloquant(cmd: str) -> str:
    """La commande rend toujours 0 ; son vrai code est écrit en dernière ligne
    (`CODE=n`). Pour un contrôle dont le résultat se lit, pas une étape qui
    doit arrêter la séquence."""
    return f"{{ {cmd}; }} 2>&1; echo \"CODE=$?\""


def _code(sortie: str) -> tuple[int, str]:
    """(code, sortie sans la ligne CODE=)."""
    lignes = (sortie or "").replace("\r", "").rstrip("\n").split("\n")
    if lignes and lignes[-1].startswith("CODE="):
        try:
            return int(lignes[-1][5:]), "\n".join(lignes[:-1])
        except ValueError:
            pass
    return -1, "\n".join(lignes)


def _port_ssh(page) -> int:
    try:
        port = int(page._config.get("port") or 22)
    except (TypeError, ValueError):
        return 22
    return port if 0 < port < 65536 else 22


# ============================================================================
#                                ENTRÉE
# ============================================================================
def lancer(page, entry) -> None:
    """Bouton « Test complet » : `entry` est un paquet `.gsbackup` de la liste."""
    if page._busy or not page._require_connected():
        return
    ts = format_timestamp(datetime.now())
    ctx = {
        "entry": entry, "ts": ts, "projet": essai.nom_projet_test(ts),
        "reserves": [], "erreurs": [],
    }
    page._ensure_home(lambda home: _analyser(page, ctx, home))


# ============================================================================
#                        1. ANALYSE (lecture seule)
# ============================================================================
def _analyser(page, ctx: dict, home: str) -> None:
    entry = ctx["entry"]
    dossier = posixpath.join(home, DOSSIER_TRAVAIL_REL, "essai-" + ctx["ts"])
    ctx.update(dossier=dossier, surcharge=posixpath.join(dossier, "copie.override.yaml"))
    page._ctx = ctx
    q = shlex.quote(entry.path)

    def lire_listing(out, c):
        try:
            c["membres"], c["nom_manifeste"] = backup_manifest.valider_listing_paquet(out)
        except ValueError as exc:
            return f"paquet illisible : {exc}"
        return None

    def lire_manifeste(out, c):
        manifeste = backup_manifest.lire(out)
        if manifeste is None:
            return "la recette du paquet est invalide"
        try:
            backup_manifest.valider_membres_manifeste(manifeste, c["membres"], c["nom_manifeste"])
        except ValueError as exc:
            return str(exc)
        source = backup_sources.depuis_dict(manifeste["source"])
        if source is None:
            return "la recette du paquet est invalide"
        composantes = essai.composantes_du_manifeste(manifeste, source)
        conteneurs = essai.conteneurs_de_la_source(source, composantes)
        if not conteneurs:
            return ("ce paquet ne contient ni dossiers d'application ni base que le test "
                    "complet sache remettre (configuration du serveur, ou autre moteur)")
        try:
            c["zones"] = essai.zones_restaurees(source) if composantes.archive else []
        except ValueError as exc:
            return str(exc)
        c.update(manifeste=manifeste, source=source, composantes=composantes,
                 conteneurs=conteneurs)
        for nom in composantes.ignorees:
            c["reserves"].append(f"« {nom} » n'est pas encore rechargé par le test complet.")
        page._console.append_line(f"… application : {source.libelle or source.id}")
        return None

    def lire_restes(out, c):
        restes = essai.lire_restes(out)
        if restes:
            c["restes"] = restes
            c["etats_restes"] = essai.lire_etat_restes(out)
            return "une copie d'un test précédent est encore sur le serveur"
        return None

    def lire_version(out, c):
        ok, version = essai.version_compose_suffisante(out)
        try:
            c["version_compose"] = tuple(int(x) for x in version.split("."))
        except ValueError:
            c["version_compose"] = essai.VERSION_COMPOSE_MINIMALE
        page._console.append_line(f"… Docker Compose {version or 'inconnu'}")
        if not ok:
            mini = ".".join(str(n) for n in essai.VERSION_COMPOSE_MINIMALE)
            return (f"Docker Compose {mini} ou plus récent est nécessaire pour monter une copie "
                    "isolée (mettez Docker à jour depuis la page Mises à jour)")
        return None

    def lire_stack(out, c):
        try:
            c["stack"] = essai.lire_inspection(out, c["conteneurs"])
        except ValueError as exc:
            return str(exc)
        page._console.append_line(f"… stack : {c['stack'].dossier}")
        return None

    def lire_images(out, c):
        c["images"] = essai.lire_images(out)
        return None

    def lire_memoire(out, c):
        limites, total, dispo = essai.limites_memoire(out, sorted(c["services"]))
        c["memoire"] = limites
        page._console.append_line(
            f"… mémoire disponible : {essai.taille_lisible(dispo) if dispo >= 0 else 'illisible'}"
            f" (la copie peut en prendre jusqu'à {essai.taille_lisible(total)})")
        if not essai.memoire_suffisante(total, dispo):
            return ("pas assez de mémoire libre pour faire tourner une copie de l'application "
                    "à côté de la vraie : le serveur pourrait arrêter la vraie pour faire de "
                    "la place")
        return None

    def lire_config(out, c):
        try:
            c["services"], c["volumes_pris"], c["reseaux_pris"] = essai.lire_config(out)
        except ValueError as exc:
            return str(exc)
        page._console.append_line("… services : " + ", ".join(sorted(c["services"])))
        return None

    def lire_natures(out, c):
        c["natures"] = essai.lire_classement(out)
        return None

    def lire_place(out, c):
        ok, besoin, libre = essai.place_suffisante(out)
        page._console.append_line(
            f"… place libre pour Docker : {essai.taille_lisible(libre)} "
            f"(il en faut environ {essai.taille_lisible(besoin)})")
        if not ok:
            return ("pas assez de place sur le disque de Docker pour une copie de "
                    "l'application")
        return None

    etapes = [
        _Etape("Lecture du paquet", f"tar -tf {q}", traiter=lire_listing),
        _Etape("Lecture de la recette",
               preparer=lambda c: f"tar -xOf {q} -- {shlex.quote(c['nom_manifeste'])}",
               traiter=lire_manifeste),
        _Etape("Restes d'un test précédent", essai.build_restes_cmd(), traiter=lire_restes),
        _Etape("Version de Docker Compose", essai.CMD_VERSION_COMPOSE, traiter=lire_version),
        _Etape("Stack de l'application",
               preparer=lambda c: essai.build_inspecter_cmd(c["conteneurs"]),
               traiter=lire_stack,
               pourquoi="La copie est lancée avec les fichiers compose de la vraie stack, "
                        "lus sur ses conteneurs."),
        _Etape("Images de l'application",
               preparer=lambda c: essai.build_images_cmd(c["stack"].projet),
               traiter=lire_images),
        _Etape("Configuration de la stack",
               preparer=lambda c: essai.build_config_cmd(c["stack"]),
               traiter=lire_config),
        _Etape("Mémoire du serveur",
               preparer=lambda c: essai.build_memoire_cmd(c["stack"].projet),
               traiter=lire_memoire, timeout=120,
               pourquoi="Chaque service de la copie reçoit une limite de mémoire : s'il "
                        "en manque, c'est lui qui s'arrête, jamais la vraie application."),
        _Etape("Dossiers montés par la stack",
               preparer=lambda c: essai.build_classer_cmd(essai.binds_a_classer(c["services"])),
               traiter=lire_natures),
        _Etape("Place disque", essai.build_place_cmd(entry.path), traiter=lire_place),
    ]
    page._run_suite(etapes, f"Test complet — {entry.filename}",
                    lambda echec: _fin_analyse(page, ctx, echec))


def _fin_analyse(page, ctx: dict, echec) -> None:
    if echec and ctx.get("restes"):
        _proposer_nettoyage(page, ctx["restes"], ctx.get("etats_restes"))
        return
    if echec:
        page._afficher_verdict("danger", [f"✖ Test complet impossible : {echec}"])
        return
    source = ctx["source"]
    stack = ctx["stack"]
    service_archive = (stack.services.get(source.archive.conteneur, "")
                       if ctx["composantes"].archive else "")
    try:
        plan = essai.plan_copie(
            ctx["services"], ctx.get("natures") or {}, ctx.get("images") or {},
            ctx["zones"], service_archive, ctx["volumes_pris"], ctx["reseaux_pris"],
            memoire=ctx.get("memoire"),
            version_compose=ctx.get("version_compose", essai.VERSION_COMPOSE_MINIMALE))
    except ValueError as exc:
        page._afficher_verdict("danger", [f"✖ Test complet impossible : {exc}"])
        return
    ctx["plan"] = plan
    ctx["service_archive"] = service_archive
    ctx["reserves"] = list(ctx["reserves"]) + list(plan.reserves)
    etapes = _etapes_copie(page, ctx)
    projet = ctx["projet"]
    libelle = source.libelle or source.id
    commandes = "\n\n".join(
        f"# {e.label}\n{e.cmd}" for e in etapes if e.cmd and e.preparer is None)
    description = (
        f"Une copie de « {libelle} » va être montée à part sous le nom « {projet} », "
        f"avec les données de la sauvegarde du {_date(ctx['entry'])}.\n\n"
        "La vraie application continue de tourner : la copie n'a aucun port ouvert, "
        "aucun accès à internet ni au serveur lui-même (vérifié avant qu'elle démarre), "
        "aucun dossier de la vraie application en écriture, et une limite de mémoire. "
        "Elle est supprimée à la fin, même en cas d'échec. Si la connexion tombe en "
        "route, le serveur la supprime de lui-même une heure après la fin de toute "
        "activité.\n\n"
        "Cela peut prendre du temps (le temps de remettre toutes les données) et "
        "occupe de la place sur le disque de Docker pendant le test."
        + ("\n\nNon reproduit dans la copie :\n• " + "\n• ".join(ctx["reserves"])
           if ctx["reserves"] else ""))
    commande = (f"# Fichier de surcharge écrit dans {ctx['surcharge']}\n{plan.surcharge}\n"
                + commandes)
    if not confirm_action(page, "Test complet de restauration", description, commande):
        page._console.append_line("— test complet annulé, rien n'a été lancé —")
        return
    page._run_suite(etapes, f"Copie de test — {libelle}",
                    lambda e: _fin_copie(page, ctx, e), clear=False)


def _date(entry) -> str:
    try:
        return datetime.fromtimestamp(entry.mtime).strftime("%d/%m/%Y à %H:%M")
    except (OSError, OverflowError, ValueError, TypeError):
        return "?"


# ============================================================================
#                         2. LA COPIE ET SES CONTRÔLES
# ============================================================================
def _etapes_copie(page, ctx: dict) -> list:
    entry = ctx["entry"]
    source = ctx["source"]
    composantes = ctx["composantes"]
    stack = ctx["stack"]
    plan = ctx["plan"]
    projet = ctx["projet"]
    surcharge = ctx["surcharge"]
    dossier = ctx["dossier"]
    ctx.update(demarree=False, nettoyee=False, http=None, fichiers=None, bases=None,
               nextcloud=None)

    def membre(nom: str) -> str:
        return posixpath.join(entry.path, nom)

    def cont(conteneur_reel: str) -> str:
        return essai.conteneur_essai(projet, stack.services[conteneur_reel])

    etapes: list = []
    for nom, type_ in ((composantes.archive, "archive"), (composantes.postgres, "dumpall"),
                       (composantes.maria, "maria")):
        if nom:
            etapes.append(_Etape(f"Intégrité — {nom}", build_verif_integrite_cmd(membre(nom), type_),
                                 longue=True,
                                 pourquoi="Relue en entier et comparée à son empreinte."))
    etapes += [
        _Etape("Filet de sécurité sur le serveur", essai.build_filet_cmd(projet),
               pourquoi="Si la connexion tombe pendant le test, le serveur supprime la copie "
                        "de lui-même, une heure après la fin de toute activité (un long "
                        "dépliage n'est jamais coupé)."),
        _Etape("Écriture de la copie (surcharge)",
               f"mkdir -p {shlex.quote(dossier)} && chmod 700 {shlex.quote(dossier)} && "
               f"cat > {shlex.quote(surcharge)}",
               input_data=plan.surcharge,
               pourquoi="Remplace ports, réseaux, dossiers et étiquettes de la vraie stack "
                        "pour la copie seulement."),
        _Etape("Création de la copie (sans démarrage)",
               essai.build_creer_cmd(projet, stack, surcharge), longue=True,
               traiter=lambda _out, c: c.update(creee=True),
               pourquoi="Conteneurs et volumes neufs, rien ne tourne encore : l'application "
                        "ne s'initialise pas à vide avant d'avoir ses données."),
        _Etape("Le serveur est-il injoignable depuis la copie ?",
               essai.build_hote_injoignable_cmd(projet, IMAGE_TAR_XATTRS,
                                                _port_ssh(page)),
               timeout=300,
               pourquoi="Avant tout démarrage : depuis le réseau de la copie, aucune adresse "
                        "du serveur ne doit répondre (ni SSH, ni le web)."),
    ]
    if composantes.archive:
        spec = source.archive
        etapes.append(_Etape(
            "Remise des fichiers dans la copie",
            essai.etiqueter(build_restore_archive_a_froid_cmd(
                membre(composantes.archive), cont(spec.conteneur), spec.base), projet),
            longue=True,
            pourquoi="Les dossiers sauvegardés sont dépliés dans les volumes de la copie."))
    compte = backup_manifest.compte_postgres(ctx["manifeste"])
    if compte is None and source.base is not None:
        compte = pg_accounts.trouver(getattr(page, "_accounts", []) or [], source.base.compte)
    user_pg = compte.user if compte else ""
    env_pg = compte.mdp_env if compte else ""
    if composantes.postgres:
        c_pg = cont(source.base.conteneur)
        etapes += [
            _Etape("Démarrage de la base PostgreSQL de la copie",
                   essai.build_demarrer_base_cmd(c_pg, essai.attente_postgres(c_pg)),
                   timeout=180,
                   pourquoi="Elle s'initialise à vide, puis la sauvegarde y est rechargée."),
            _Etape("Rechargement de la base PostgreSQL",
                   build_restore_dumpall_reel_cmd(membre(composantes.postgres), c_pg,
                                                  user_pg, env_pg),
                   longue=True),
        ]
    if composantes.maria:
        spec_m = source.base_maria
        c_m = cont(spec_m.conteneur)
        etapes += [
            _Etape("Démarrage de la base MariaDB de la copie",
                   essai.build_demarrer_base_cmd(c_m, essai.attente_maria(c_m)),
                   timeout=180),
            _Etape("Rechargement de la base MariaDB",
                   build_restore_maria_reel_cmd(membre(composantes.maria), c_m,
                                                spec_m.user or "root", spec_m.mdp_env or ""),
                   longue=True),
        ]

    def lire_stabilite(out, c):
        code, texte = _code(out)
        for nom, statut in essai.lire_etats(texte):
            page._console.append_line(f"    {nom} : {statut}")
        if code == 0:
            c["demarree"] = True
            return None
        if code == 2:
            return "un conteneur de la copie s'est arrêté en erreur ou se déclare malade"
        if code == 3:
            return "la copie n'a pas fini de démarrer en 5 minutes"
        return "état des conteneurs de la copie illisible"

    etapes += [
        _Etape("Démarrage de la copie", essai.build_demarrer_cmd(projet, stack, surcharge),
               longue=True),
        _Etape("La copie tourne-t-elle de façon stable ?",
               _non_bloquant(essai.build_attendre_stabilite_cmd(projet)),
               longue=True, capturer=True, traiter=lire_stabilite,
               pourquoi="Trois relevés de suite sans conteneur arrêté, en boucle ou malade."),
    ]

    service_archive = ctx.get("service_archive") or ""
    if (composantes.archive and source.maintenance == "nextcloud_occ"
            and build_occ_cmd is not None and parse_occ_status is not None):
        c_nc = cont(source.archive.conteneur)

        def lire_nextcloud(out, c):
            _code_occ, texte = _code(out)
            etat = parse_occ_status(texte)
            if etat.get("installed") and etat.get("maintenance") is False:
                c["nextcloud"] = (f"✔ Nextcloud se déclare installé (version "
                                  f"{etat.get('version') or '?'}), hors maintenance.")
            else:
                c["nextcloud"] = "✖ Nextcloud ne se déclare pas installé et prêt."
            return None

        etapes.append(_Etape(
            "Nextcloud : sortie de maintenance puis état",
            _non_bloquant(
                build_occ_cmd(page._config, ["maintenance:mode", "--off"], c_nc)
                + " >/dev/null 2>&1; " + build_occ_cmd(page._config, ["status", "--output=json"],
                                                       c_nc)),
            longue=True, capturer=True, traiter=lire_nextcloud,
            pourquoi="La sauvegarde a été prise en maintenance : la copie en sort, comme le "
                     "ferait une vraie restauration."))

    cible_http = essai.service_web(ctx["services"], service_archive)
    ports = ctx["services"][cible_http].ports if cible_http else []
    if cible_http and ports:
        def lire_http(out, c):
            _c, texte = _code(out)
            c["http"] = essai.code_http(texte)
            page._console.append_line(f"… réponse : {texte.strip() or 'aucune'}")
            return None

        etapes.append(_Etape(
            f"L'application répond-elle ? ({cible_http}, port {ports[0]})",
            _non_bloquant(essai.build_sonde_http_cmd(projet, cible_http, ports[0],
                                                     IMAGE_TAR_XATTRS)),
            longue=True, capturer=True, traiter=lire_http,
            pourquoi="Interrogée depuis le réseau interne de la copie : aucun port n'est ouvert."))
    if composantes.archive:
        chemins = shlex.split(source.archive.chemins or "")

        def lire_fichiers(out, c):
            nombre, kio = essai.lire_compte_fichiers(out)
            if nombre >= 0:
                c["fichiers"] = (nombre, kio)
            return None

        etapes.append(_Etape(
            "Fichiers retrouvés dans la copie",
            essai.build_compter_fichiers_cmd(cont(source.archive.conteneur), source.archive.base,
                                             chemins, IMAGE_TAR_XATTRS, projet),
            timeout=1800, traiter=lire_fichiers))

    def lire_bases(out, c):
        c["bases"] = (c.get("bases") or []) + essai.lire_bases(out)
        for nom, taille in essai.lire_bases(out):
            page._console.append_line(f"    {nom} : {essai.taille_lisible(taille)}")
        return None

    if composantes.postgres:
        etapes.append(_Etape(
            "Bases PostgreSQL de la copie",
            essai.build_bases_postgres_cmd(cont(source.base.conteneur), user_pg, env_pg),
            traiter=lire_bases))
    if composantes.maria:
        etapes.append(_Etape(
            "Bases MariaDB de la copie",
            essai.build_bases_maria_cmd(cont(source.base_maria.conteneur),
                                        source.base_maria.user or "root",
                                        source.base_maria.mdp_env or ""),
            traiter=lire_bases))

    def lire_nettoyage(_out, c):
        c["nettoyee"] = True
        return None

    def lire_diagnostic(out, c):
        nombre, oom = essai.lire_diagnostic(out)
        if nombre == 0 and c.get("creee"):
            c["disparue"] = True
        if oom:
            c["oom"] = oom
        return None

    etapes += [
        _Etape("Diagnostic de l'échec",
               preparer=lambda c: essai.build_diagnostic_cmd(projet) if page._echec else "",
               toujours=True, traiter=lire_diagnostic,
               pourquoi="La copie existe-t-elle encore ? Un conteneur a-t-il manqué de "
                        "mémoire ? Dans ces deux cas, la sauvegarde n'est pas en cause."),
        _Etape("Journaux de la copie (seulement après un échec)",
               preparer=lambda c: (essai.build_journaux_cmd(projet, stack, surcharge)
                                   if page._echec else ""),
               longue=True, toujours=True),
        _Etape("Suppression de la copie de test",
               essai.build_nettoyage_cmd(projet),
               timeout=600, toujours=True, traiter=lire_nettoyage,
               pourquoi="Conteneurs, volumes et réseau du projet de test, et eux seuls "
                        "(garde du nom de projet vérifiée)."),
        _Etape("Fichier de travail", essai.build_effacer_surcharge_cmd(dossier, surcharge),
               toujours=True),
    ]
    return etapes


def _fin_copie(page, ctx: dict, echec) -> None:
    resultats = {
        "demarree": ctx.get("demarree"), "echec": echec or "",
        "http": ctx.get("http"), "fichiers": ctx.get("fichiers"), "bases": ctx.get("bases"),
        "nextcloud": ctx.get("nextcloud"), "reserves": ctx.get("reserves"),
        "nettoyee": ctx.get("nettoyee"),
        "disparue": ctx.get("disparue"), "oom": ctx.get("oom"),
    }
    niveau, lignes = essai.verdict(resultats)
    page._afficher_verdict(niveau, lignes)
    page._console.append_line("")
    for ligne in lignes:
        page._console.append_line(ligne)
    source = ctx.get("source")
    libelle = (source.libelle or source.id) if source is not None else "application"
    # Seul un test qui a abouti compte pour l'Audit (titre « Test de
    # restauration… ») : un échec ne prouve rien, il a son propre titre.
    if niveau == "danger" and (ctx.get("disparue") or ctx.get("oom")):
        page._evenement(f"Échec du test complet de restauration : {libelle}", "probleme",
                        "test non concluant (copie supprimée en route ou manque de "
                        "mémoire) — voir la page Restauration")
    elif niveau == "danger":
        page._evenement(f"Échec du test complet de restauration : {libelle}", "probleme",
                        "la copie n'a pas redémarré correctement — voir la page Restauration")
    else:
        page._evenement(
            f"{TITRE_EVENEMENT} : {libelle}",
            "reussite" if niveau == "ok" else "info",
            "l'application a redémarré à part avec la sauvegarde"
            + ("" if niveau == "ok" else ", avec des réserves"))


# ============================================================================
#                     RESTES D'UN TEST INTERROMPU
# ============================================================================
def nettoyer_restes(page, restes: list[str], etats: dict | None = None) -> None:
    """Supprime des copies restées (bandeau de la page ou début d'un test).

    `etats` (`essai.lire_etat_restes`) : une copie sur laquelle un processus du
    serveur travaille encore est sans doute un test en cours depuis un AUTRE
    PC : avertissement et « Non » par défaut."""
    if page._busy or not page._require_connected():
        return
    etats = etats or {}
    etapes = []
    for projet in restes:
        try:
            etapes.append(_Etape(f"Suppression de « {projet} »",
                                 essai.build_nettoyage_cmd(projet), timeout=600))
        except ValueError:
            continue
    if not etapes:
        return
    actifs = [p for p in restes if etats.get(p, {}).get("actif")]
    texte = ("Une copie de test est encore sur le serveur : " + ", ".join(restes) + ".")
    defaut = QMessageBox.Yes
    if actifs:
        texte += ("\n\nAttention : le serveur travaille encore sur " + ", ".join(actifs)
                  + ". Un test complet est sans doute en cours depuis un autre PC : la "
                  "supprimer le ferait échouer. Elle se supprimera de toute façon une heure "
                  "après la fin de toute activité.")
        defaut = QMessageBox.No
    texte += ("\n\nLa supprimer maintenant ? Cela ne touche qu'aux conteneurs, volumes et "
              "réseaux de ce projet de test, jamais à la vraie application.")
    if QMessageBox.question(page, "Copie de test restée sur le serveur", texte,
                            QMessageBox.Yes | QMessageBox.No, defaut) != QMessageBox.Yes:
        return
    commande = "\n\n".join(e.cmd for e in etapes)
    if not confirm_action(page, "Supprimer la copie de test",
                          "Suppression des seuls objets Docker du projet de test.", commande):
        return

    def fin(echec):
        if echec:
            show_error(page, "Copie de test", f"Suppression incomplète : {echec}")
        else:
            page._afficher_verdict("ok", [
                "✔ La copie restée d'un test complet est supprimée."])
        page.refresh()

    page._run_suite(etapes, "Suppression d'une copie de test restée", fin)


def _proposer_nettoyage(page, restes: list[str], ctx_etats: dict | None = None) -> None:
    page._afficher_verdict("warning", [
        "⚠ Test complet non lancé : la copie d'un test précédent est encore sur le serveur."])
    nettoyer_restes(page, restes, ctx_etats)
