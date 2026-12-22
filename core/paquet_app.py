"""core/paquet_app.py — « paquet d'application » : emporter une appli d'un
serveur à un autre sur un support amovible (brique 74).

Pur et testable (aucun Qt, aucune connexion). Le paquet n'invente aucun format
de sauvegarde : c'est un DOSSIER `<support>/<id>/` qui contient les fichiers
que la brique 17 produit déjà — l'archive des données et le dump de la base —
plus deux nouveautés qui manquaient pour qu'ils voyagent :

  * `<id>_<ts>.stack.tar.gz` : les fichiers de la stack (`compose.yaml`,
    `.env`, fichiers montés) de CETTE application, via la liste blanche de
    `core.backup_config.NOMS_FICHIERS_STACK` — jamais son dossier de données.
    Sans le `.env`, la migration est cassée d'avance : un dump
    `--all-databases` transporte les COMPTES de la base du serveur d'origine,
    face auxquels le `.env` régénéré du serveur d'arrivée ne correspond plus
    (constaté par Yannis le 06/09/2026 sur WordPress). Effet de bord moins
    visible du même écart : les futures sauvegardes du serveur d'arrivée
    échouent, l'appli dumpant en lisant `$MYSQL_ROOT_PASSWORD` dans le
    conteneur.
  * `<id>_<ts>.manifest.json` : la carte d'identité du paquet. Ce que sont ces
    fichiers — quel conteneur, quel dossier de `tar`, quel moteur de base —
    ne vivait que dans le `backup_sources.json` du serveur d'ORIGINE ; sur la
    machine d'arrivée, il fallait le redeviner à la main.

**Un dossier, pas une archive unique** : chaque fichier reste restaurable tel
quel par les chemins existants (brique 20), sans dépaquetage côté serveur —
donc sans dossier temporaire ni `rm -r` (interdit par CLAUDE.md).

**Aucun secret dans le manifeste** : il porte la source telle que
`core.backup_sources.en_dict` la sérialise (des NOMS de variables
d'environnement, jamais leurs valeurs), des noms de conteneurs et des tags
d'images. Les secrets, eux, sont dans l'archive de stack — d'où
l'avertissement affiché à l'export, celui de la brique 30, dit une fois.

**Ce que le paquet ne fait PAS** : démarrer la stack sur la machine d'arrivée.
Décision de Yannis (06/09/2026) : selon l'application, le (re)démarrage est un
moment sensible, qui se fait dans Dockge, à l'œil. L'import s'arrête donc à
« les fichiers sont là, la source est déclarée ».
"""
from __future__ import annotations

import json
import posixpath
import re
import shlex

from core import backup_sources
from core.backup_storage import ELAGUER_LOST_FOUND

# Version du format. Un paquet écrit par une version future de l'appli ne doit
# pas être lu de travers : `lire_manifeste` refuse ce qu'il ne connaît pas.
FORMAT = "gestionnaire-serveur/paquet-application"
VERSION = 1

# Suffixes des deux fichiers propres au paquet. Les deux autres (données et
# dump) gardent EXACTEMENT le nommage de la brique 17 : c'est ce qui les rend
# restaurables sans aucun code nouveau une fois recopiés dans la destination.
SUFFIXE_STACK = ".stack.tar.gz"
SUFFIXE_MANIFESTE = ".manifest.json"
SUFFIXE_EMPREINTES = ".sha256"

# Un nom de conteneur/dossier de stack sûr : ni chemin, ni caractère de shell.
_NOM_SIMPLE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_SOURCE_ID = re.compile(r"[a-z0-9][a-z0-9-]*")
_HORODATAGE = re.compile(r"\d{8}-\d{6}")
_ROLES_FICHIERS = ("donnees", "base", "stack")


def nom_stack_archive(source_id: str, ts: str) -> str:
    return f"{source_id}_{ts}{SUFFIXE_STACK}"


def nom_manifeste(source_id: str, ts: str) -> str:
    return f"{source_id}_{ts}{SUFFIXE_MANIFESTE}"


def nom_empreintes(source_id: str, ts: str) -> str:
    return f"{source_id}_{ts}{SUFFIXE_EMPREINTES}"


def id_et_ts_depuis_manifeste(nom: str) -> tuple[str, str]:
    """(`id`, `ts`) d'un nom de manifeste, ("", "") si le nom ne suit pas le
    nommage. Sert à retrouver les fichiers frères d'un paquet."""
    m = re.fullmatch(r"([a-z0-9][a-z0-9-]*)_(\d{8}-\d{6})"
                     + re.escape(SUFFIXE_MANIFESTE), nom)
    return (m.group(1), m.group(2)) if m else ("", "")


# ============================================================================
#                                 MANIFESTE
# ============================================================================
def construire_manifeste(source, *, ts: str, serveur: str, dossier_stack: str,
                         images: dict, fichiers: dict, empreintes: str = "") -> dict:
    """Le manifeste d'un paquet, prêt à être écrit en JSON.

    `images` : {conteneur réel: tag d'image} — c'est ce qui permet à l'import
    de prévenir AVANT plutôt qu'après qu'un dump de MariaDB 11 ne se restaure
    pas dans un MariaDB 10. `fichiers` : {rôle: nom de fichier} pour que
    l'import sache quoi chercher sans deviner.
    """
    manifeste = {
        "format": FORMAT,
        "version": VERSION,
        "horodatage": ts,
        "serveur_origine": serveur,
        "dossier_stack": dossier_stack,
        "images": dict(images),
        "fichiers": dict(fichiers),
        "source": backup_sources.en_dict(source),
    }
    if empreintes:
        manifeste["empreintes"] = empreintes
    return manifeste


def manifeste_json(manifeste: dict) -> str:
    """JSON lisible (un humain doit pouvoir l'ouvrir sur la clé USB)."""
    return json.dumps(manifeste, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def lire_manifeste(texte: str) -> dict | None:
    """Parse un manifeste. `None` si illisible, d'un autre format, ou d'une
    version plus récente que celle qu'on sait lire — jamais une lecture
    approximative : on restaure derrière ce fichier."""
    try:
        data = json.loads(texte or "")
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        return None
    try:
        version = int(data.get("version", 0))
    except (TypeError, ValueError):
        return None
    if version < 1 or version > VERSION:
        return None
    source = backup_sources.depuis_dict(data.get("source"))
    if source is None or not _SOURCE_ID.fullmatch(source.id or ""):
        return None
    ts = data.get("horodatage")
    if not isinstance(ts, str) or not _HORODATAGE.fullmatch(ts):
        return None
    dossier_stack = data.get("dossier_stack")
    if not isinstance(dossier_stack, str) or not dossier_stack.startswith("/"):
        return None
    if posixpath.normpath(dossier_stack) != dossier_stack:
        return None
    if not _NOM_SIMPLE.fullmatch(posixpath.basename(dossier_stack)):
        return None
    fichiers = data.get("fichiers")
    if not isinstance(fichiers, dict) or not fichiers:
        return None
    if any(role not in _ROLES_FICHIERS for role in fichiers):
        return None
    noms = []
    for role, nom in fichiers.items():
        if not isinstance(nom, str) or not _NOM_SIMPLE.fullmatch(nom):
            return None
        if posixpath.basename(nom) != nom or nom.startswith("-") or ts not in nom:
            return None
        noms.append(nom)
    if len(noms) != len(set(noms)):
        return None
    attendu_stack = nom_stack_archive(source.id, ts)
    if "stack" in fichiers and fichiers["stack"] != attendu_stack:
        return None
    empreintes = data.get("empreintes", "")
    if empreintes:
        if (not isinstance(empreintes, str)
                or empreintes != nom_empreintes(source.id, ts)):
            return None
    return data


def source_du_manifeste(manifeste: dict):
    """La `SourceSauvegarde` transportée (None si le manifeste est vide/faux).

    Passe par `backup_sources.depuis_dict` : le registre et le manifeste sont
    lus par le MÊME code, ils ne peuvent donc pas diverger.
    """
    if not manifeste:
        return None
    return backup_sources.depuis_dict(manifeste.get("source"))


def fichiers_du_paquet(manifeste: dict) -> list[str]:
    """Noms des fichiers annoncés par le manifeste, dans un ordre stable.

    Le manifeste lui-même n'en fait pas partie : il reste sur le support, il
    n'a rien à faire dans la destination de sauvegarde.
    """
    fichiers = (manifeste or {}).get("fichiers") or {}
    noms = []
    for role in _ROLES_FICHIERS:
        nom = str(fichiers.get(role) or "")
        if nom and nom not in noms:
            noms.append(nom)
    return noms


# ============================================================================
#                       LECTURE DU SERVEUR (commandes)
# ============================================================================
def build_inspect_stack_cmd(conteneurs: list[str]) -> str:
    """Une ligne par conteneur : `<nom>|<image>|<dossier de la stack>`.

    Le dossier de la stack n'est pas deviné à partir de l'id de la source : il
    est LU sur le conteneur, dans le label que Docker Compose y écrit lui-même
    (`com.docker.compose.project.working_dir`). Un dossier renommé, une stack
    posée à la main ailleurs, un `container_name` qui ne ressemble pas au
    dossier : tous les cas tombent juste, ou rendent un champ vide qu'on sait
    traiter — jamais un chemin inventé, qu'on archiverait de travers.
    """
    if not conteneurs:
        raise ValueError("aucun conteneur à inspecter")
    args = " ".join(shlex.quote(c) for c in conteneurs)
    fmt = ('{{.Name}}|{{.Config.Image}}|'
           '{{index .Config.Labels "com.docker.compose.project.working_dir"}}')
    return f"docker inspect -f '{fmt}' {args}"


def parse_inspect_stack(sortie: str) -> tuple[dict, str]:
    """(`{conteneur: image}`, dossier de stack) d'après `build_inspect_stack_cmd`.

    Le dossier retenu est le PREMIER non vide : les conteneurs d'une même
    application partagent le même `working_dir`. Vide si aucun ne le porte
    (stack créée sans Compose) — l'appelant demande alors le dossier.
    """
    images: dict = {}
    dossier = ""
    for ligne in (sortie or "").splitlines():
        morceaux = ligne.strip().split("|")
        if len(morceaux) < 3:
            continue
        nom = morceaux[0].strip().lstrip("/")
        if not nom:
            continue
        images[nom] = morceaux[1].strip()
        if not dossier and morceaux[2].strip():
            dossier = posixpath.normpath(morceaux[2].strip())
    return images, dossier


def build_ecrire_manifeste_cmd(chemin: str) -> str:
    """Écrit le manifeste depuis l'entrée standard.

    Par stdin et non par un `echo` : le contenu ne passe pas par la ligne de
    commande, donc ni par le journal — même règle que partout ailleurs, même
    si ce fichier-ci ne contient aucun secret.
    """
    return f"cat > {shlex.quote(chemin)}"


def build_ecrire_empreintes_cmd(dossier: str, fichiers: list[str], chemin: str) -> str:
    """Écrit atomiquement les SHA-256 des fichiers du paquet."""
    noms = [posixpath.basename(f) for f in fichiers]
    if (not noms or any(not _NOM_SIMPLE.fullmatch(n or "") for n in noms)
            or posixpath.dirname(chemin) != dossier):
        raise ValueError("fichiers d'empreintes invalides")
    final = posixpath.basename(chemin)
    temporaire = "." + final + ".part"
    args = " ".join(shlex.quote(n) for n in noms)
    script = (
        f"cd {shlex.quote(dossier)} && umask 077 && "
        f"sha256sum -- {args} > {shlex.quote(temporaire)} && "
        f"mv -- {shlex.quote(temporaire)} {shlex.quote(final)}"
    )
    return f"sh -c {shlex.quote(script)}"


def build_lister_paquets_cmd(support: str, absent_permis: bool = False) -> str:
    """Manifestes présents sur un support (profondeur 2 : `<support>/<id>/`).

    SANS pipe (leçon de la brique 73) : le code retour doit rester celui de
    `find`, pour qu'un dossier illisible se voie au lieu de rendre une liste
    partielle jugée complète. Le support est souvent un disque ext4 : son
    `lost+found` (root 700) est élagué, sinon la liste sortait toujours en
    code 1 (voir `core.backup_storage.ELAGUER_LOST_FOUND`).

    `absent_permis` : un dossier qui n'existe pas encore est une liste vide
    (code 0), pas une erreur de lecture.
    """
    garde = f"[ -e {shlex.quote(support)} ] || exit 0; " if absent_permis else ""
    return (f"{garde}find {shlex.quote(support)} -maxdepth 2 {ELAGUER_LOST_FOUND} "
            f"-type f -name {shlex.quote('*' + SUFFIXE_MANIFESTE)} -printf '%p\\n'")


def build_lire_paquet_cmd(chemin: str) -> str:
    return f"cat {shlex.quote(chemin)}"


def build_copier_paquet_cmd(fichiers: list[str], dest_dir: str) -> str:
    """Recopie les fichiers du paquet dans la destination de sauvegarde locale.

    C'est le geste qui rend l'import inutile au-delà de lui-même : une fois
    ces fichiers dans `<destination>/<id>/`, la page Restauration les traite
    EXACTEMENT comme ceux produits ici (cible déduite du dossier, brique 73),
    avec toutes ses gardes. `cp` et non `mv` : le support garde son exemplaire
    — c'est souvent le seul autre qui existe.
    """
    if not fichiers:
        raise ValueError("aucun fichier à copier")
    if any(not _NOM_SIMPLE.fullmatch(posixpath.basename(f) or "") for f in fichiers):
        raise ValueError("nom de fichier invalide")
    d = shlex.quote(dest_dir)
    controles = " && ".join(
        f"test ! -e {shlex.quote(posixpath.join(dest_dir, posixpath.basename(f)))}"
        for f in fichiers
    )
    copies = []
    for source in fichiers:
        nom = posixpath.basename(source)
        final = posixpath.join(dest_dir, nom)
        temporaire = posixpath.join(dest_dir, f".{nom}.import-part")
        copies.append(
            f"cp -- {shlex.quote(source)} {shlex.quote(temporaire)} && "
            f"mv -- {shlex.quote(temporaire)} {shlex.quote(final)}"
        )
    return (
        f"mkdir -p {d} && test ! -L {d} && {controles} && "
        + " && ".join(copies)
    )


def build_verifier_paquet_cmd(fichiers: list[str], archive_stack: str,
                               nom_stack: str, empreintes: str = "") -> str:
    """Contrôle le contenu du support avant copie ou extraction.

    Chaque entrée doit être un fichier ordinaire (jamais un lien symbolique),
    les flux gzip sont relus entièrement et l'archive de stack ne peut annoncer
    aucun membre hors de son dossier attendu.
    """
    if not fichiers or not _NOM_SIMPLE.fullmatch(nom_stack or ""):
        raise ValueError("paquet incomplet")
    checks = []
    for chemin in fichiers:
        q = shlex.quote(chemin)
        checks.append(f"test -f {q} && test ! -L {q}")
        if chemin.endswith(".gz"):
            checks.append(f"gzip -t {q}")
    if archive_stack:
        q_archive = shlex.quote(archive_stack)
        root = shlex.quote(nom_stack + "/")
        script = (
            f"listing=$(tar tzf {q_archive}) || exit 1; "
            f"printf '%s\\n' \"$listing\" | awk -v root={root} "
            "'($0 != substr(root,1,length(root)-1) && index($0,root) != 1) "
            "|| $0 ~ /(^|\\/)\\.\\.(\\/|$)/ { bad=1 } END { exit bad }' || exit 1; "
            f"verbose=$(tar tvzf {q_archive}) || exit 1; "
            "printf '%s\\n' \"$verbose\" | awk "
            "'substr($1,1,1) != \"-\" && substr($1,1,1) != \"d\" { bad=1 } "
            "END { exit bad }'"
        )
        checks.append(f"sh -c {shlex.quote(script)}")
    if empreintes:
        q_empreintes = shlex.quote(empreintes)
        checks.append(f"test -f {q_empreintes} && test ! -L {q_empreintes}")
        dossier = posixpath.dirname(empreintes)
        checksum = posixpath.basename(empreintes)
        checks.append(
            f"cd {shlex.quote(dossier)} && sha256sum -c {shlex.quote(checksum)}"
        )
    return " && ".join(checks)


def build_verifier_espace_cmd(fichiers: list[str], destination: str) -> str:
    """Refuse une copie si l'espace libre est inférieur à la taille du paquet."""
    if not fichiers or not destination:
        raise ValueError("contrôle d'espace incomplet")
    args = " ".join(shlex.quote(f) for f in fichiers)
    script = (
        "need=0; "
        f"for f in {args}; do n=$(stat -c %s -- \"$f\") || exit 1; "
        "need=$((need+n)); done; "
        f"table=$(df -PB1 -- {shlex.quote(destination)}) || exit 1; "
        "avail=$(printf '%s\\n' \"$table\" | awk 'END { print $4 }'); "
        "[ -n \"$avail\" ] && [ \"$avail\" -ge \"$need\" ] || { "
        "echo 'Espace libre insuffisant dans la destination.' >&2; exit 1; }"
    )
    return f"sh -c {shlex.quote(script)}"


def build_deplier_stack_cmd(archive: str, stacks_dir: str, nom_stack: str,
                            ts: str, avec_sudo: bool = True) -> str:
    """Déplie l'archive de stack sous `stacks_dir`, en gardant l'existant.

    Deux précautions, parce que l'application est peut-être DÉJÀ installée sur
    la machine d'arrivée (cas nominal d'une migration : on l'installe pour
    créer ses volumes, puis on remplace sa configuration par celle d'origine) :

      * chaque fichier que l'archive va REMPLACER est d'abord copié en
        `<fichier>.bak-<ts>` — même filet que l'éditeur de fichiers (brique
        70), pour qu'un `.env` neuf ne disparaisse pas sans retour possible.
        La liste vient de l'archive elle-même : un `Caddyfile` est protégé
        comme un `.env`. Copie impossible = rien n'est déplié ;
      * `tar` n'extrait QUE le membre `<nom_stack>/` (jamais l'archive
        entière), sur le modèle de `build_extraire_stack_cmd` (brique 52) : un
        chemin système ne peut pas sortir de là.

    `sudo` par défaut : `/opt/stacks` et les `.env` en 0600 appartiennent à
    root. Le script entier passe dans UN `sudo sh -c` (jamais un `sudo` par
    ligne) — règle de CLAUDE.md.
    """
    if not _NOM_SIMPLE.fullmatch(nom_stack or ""):
        raise ValueError(f"nom de stack invalide : {nom_stack!r}")
    script = (
        f"cd {shlex.quote(stacks_dir)} || exit 1; "
        # Lue d'abord dans une variable : une archive illisible s'arrête ici.
        f"L=$(tar tzf {shlex.quote(archive)}) || exit 1; "
        "printf '%s\\n' \"$L\" | while IFS= read -r f; do "
        f'case "$f" in {shlex.quote(nom_stack)}/*) ;; *) continue ;; esac; '
        '[ -f "$f" ] || continue; '
        f'cp -a -- "$f" "$f.bak-{ts}" || exit 1; done || exit 1; '
        f"tar xzf {shlex.quote(archive)} {shlex.quote(nom_stack)}"
    )
    return f"sudo sh -c {shlex.quote(script)}" if avec_sudo else f"sh -c {shlex.quote(script)}"


# ============================================================================
#                      CE QU'IL FAUT DIRE À L'IMPORT
# ============================================================================
def alertes_migration(manifeste: dict, images_locales: dict) -> list[str]:
    """Les pièges d'une migration, dits AVANT de restaurer — et seulement ceux
    qui s'appliquent à ce paquet-ci.

    Aucun n'est bloquant : ce sont des faits, pas des interdictions (règle de
    ton du projet — dire une fois, sans dramatiser).
    """
    alertes: list[str] = []
    if not (manifeste or {}).get("empreintes"):
        alertes.append(
            "Ce paquet ancien ne contient pas d'empreintes SHA-256. Les archives "
            "seront contrôlées intégralement, mais leur identité ne peut pas être "
            "comparée à celle calculée lors de l'export."
        )
    source = source_du_manifeste(manifeste)
    attendues = (manifeste or {}).get("images") or {}
    for conteneur, image in sorted(attendues.items()):
        locale = (images_locales or {}).get(conteneur)
        if locale and image and locale != image:
            alertes.append(
                f"Image différente pour « {conteneur} » : {image} à l'origine, "
                f"{locale} ici. Une base ne se restaure pas toujours dans une "
                "version majeure différente — aligne l'image dans le compose "
                "avant de restaurer la base."
            )
    avec_pile = "stack" in ((manifeste or {}).get("fichiers") or {})
    if not avec_pile:
        # Paquet venu du coffre hors-site : il porte les données, pas la pile.
        alertes.append(
            "Ce paquet ne contient ni compose ni .env : l'application doit déjà être "
            "installée sur ce serveur, sous le même nom de conteneur, avant la restauration."
        )
    if source is not None and (
        source.base is not None or source.base_maria is not None
        or source.base_mongo is not None or source.base_influx is not None
    ):
        if avec_pile:
            alertes.append(
                "Le dump porte les COMPTES de la base du serveur d'origine (il est "
                "toujours pris sur l'instance entière). Après restauration, ce sont "
                "eux qui font foi : c'est pourquoi le `.env` d'origine voyage dans "
                "ce paquet — remettez-le en place, sinon l'application ne pourra plus "
                "se connecter à sa propre base, et les sauvegardes d'ici échoueront "
                "aussi (elles lisent le mot de passe dans le conteneur)."
            )
        else:
            alertes.append(
                "Le dump porte les COMPTES de la base du serveur d'origine (il est "
                "toujours pris sur l'instance entière). Après restauration, ce sont "
                "eux qui font foi : si le `.env` de cette application a changé depuis, "
                "remettez celui d'origine, sinon elle ne pourra plus se connecter à sa "
                "propre base, et les sauvegardes d'ici échoueront aussi."
            )
    alertes.append(
        "Si l'application publie un site, son adresse est souvent stockée DANS "
        "sa base (WordPress : `wp_options.siteurl` et `home`). Donnez-lui la même "
        "adresse qu'à l'origine, ou corrigez ces valeurs après restauration."
    )
    return alertes


def resume_paquet(manifeste: dict, chemin: str) -> str:
    """Texte affiché avant tout geste : ce qu'il y a dans ce paquet, sans jargon."""
    source = source_du_manifeste(manifeste)
    nom = (getattr(source, "libelle", "") or getattr(source, "id", "")) if source else "?"
    lignes = [
        f"Application : {nom}",
        f"Prise le : {(manifeste or {}).get('horodatage', '?')}",
        f"Serveur d'origine : {(manifeste or {}).get('serveur_origine') or '?'}",
        f"Dossier de la stack à l'origine : {(manifeste or {}).get('dossier_stack') or '?'}",
        f"Manifeste : {chemin}",
        "",
        "Fichiers du paquet :",
    ]
    lignes += [f"  • {f}" for f in fichiers_du_paquet(manifeste)] or ["  (aucun)"]
    images = (manifeste or {}).get("images") or {}
    if images:
        lignes.append("")
        lignes.append("Images à l'origine :")
        lignes += [f"  • {c} → {i}" for c, i in sorted(images.items())]
    return "\n".join(lignes)
