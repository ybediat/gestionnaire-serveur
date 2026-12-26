"""core/recharge_bases.py — rejouer un dump dans une base en service.

Fonctions pures (ni Qt ni SSH), communes à la page Restauration (dump rangé
dans un fichier) et à la restauration sur place depuis le coffre (dump lu en
flux, sans fichier intermédiaire : `core/coffre_sur_place.py`).
"""
from __future__ import annotations

import re
import shlex

from core.backup_manifest import build_gunzip_cmd


def tuyau_fiable(producteur: str, consommateur: str) -> str:
    """`producteur | consommateur`, mais un producteur qui casse en route
    (disque USB qui décroche, paquet illisible) fait échouer l'ensemble.

    Sans cela, le code rendu était celui du DERNIER maillon : un flux SQL
    coupé entre deux instructions laissait `psql`/`mariadb` finir en code 0,
    et la page annonçait « terminée sans erreur » pour une base à moitié
    chargée (relecture bêta du 21/12/2026, M5). Même patron `.rc` que
    `build_securite_cmd`, avec un fichier temporaire privé."""
    script = (
        "T=$(mktemp) || exit 1\n"
        f'{{ {producteur}; echo $? > "$T"; }} | {consommateur}\n'
        'R=$?; S=$(cat "$T" 2>/dev/null); rm -f -- "$T"\n'
        # Le consommateur d'abord : s'il s'arrête en route, le producteur
        # reçoit SIGPIPE, et c'est l'erreur du consommateur qui compte.
        '[ "$R" = 0 ] || exit "$R"\n'
        '[ "$S" = 0 ] || { echo "Lecture de la sauvegarde interrompue (code ${S:-?})" >&2; '
        "exit 1; }\n"
        'exit "$R"'
    )
    return f"sh -c {shlex.quote(script)}"


def _exec_pg_stdin(conteneur: str, inner: str, password_env: str = "") -> str:
    """`docker exec -i` (stdin OUVERT : fichier ou pipe) autour de psql/pg_restore.

    `password_env` : le mot de passe est résolu par le shell DU CONTENEUR
    (`$VAR`) — jamais de valeur de secret dans la commande (mêmes règles que la
    brique 11). Le mode « coffre/saisie » est REFUSÉ en restauration : le stdin
    est déjà pris par le fichier à restaurer.
    """
    if password_env:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", password_env):
            raise ValueError(f"nom de variable d'environnement invalide : {password_env!r}")
        inner = f'export PGPASSWORD="${password_env}"; ' + inner
    return f"docker exec -i {shlex.quote(conteneur)} sh -lc {shlex.quote(inner)}"


def _pg_user(user: str) -> str:
    return f"-U {shlex.quote(user)}" if user else '-U "${POSTGRES_USER:-postgres}"'


# Identifiant Postgres « simple » (non cité) : seul ce format se filtre de
# façon sûre par regex — un rôle au format inhabituel (guillemets, espace…)
# n'est pas filtré du tout (voir build_restore_dumpall_reel_cmd).
_ROLE_SIMPLE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def commandes_recharge_postgres(conteneur: str, user: str = "",
                                password_env: str = "") -> tuple[str, str]:
    """(fermer les connexions, rejouer un dump `pg_dumpall` lu sur stdin)."""
    connexion = f"psql {_pg_user(user)} -d postgres -q -v ON_ERROR_STOP=1"
    expulser = (
        connexion
        + " -c \"SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
          "WHERE pid <> pg_backend_pid();\""
    )
    # Le rôle de connexion est créé par l'image au premier démarrage. Un
    # pg_dumpall --clean tente de le DROP puis de le recréer, ce que PostgreSQL
    # refuse pour l'utilisateur courant. On ne retire QUE les lignes DROP/
    # CREATE/ALTER de CE rôle précis (revu le 11/09/2026 : filtrer TOUS les
    # rôles empêchait aussi de recréer les autres comptes déclarés — brique
    # 11, plusieurs comptes possibles par source) — résolu côté conteneur
    # comme `_pg_user` quand il n'est pas connu ici.
    if not user:
        role_sh = '"${POSTGRES_USER:-postgres}"'
    elif _ROLE_SIMPLE_RE.fullmatch(user):
        role_sh = shlex.quote(user)
    else:
        role_sh = ""
    if role_sh:
        motif = (
            r'/^(DROP|CREATE|ALTER) ROLE( IF (NOT )?EXISTS)? '
            r'\"?${role}\"?([[:space:];]|$)/d'
        )
        filtre = f'role={role_sh}; sed -E "{motif}"'
        rejoue = f"{filtre} | {connexion}"
    else:
        rejoue = connexion
    return (_exec_pg_stdin(conteneur, expulser, password_env),
            _exec_pg_stdin(conteneur, rejoue, password_env))


def build_restore_dumpall_reel_cmd(fichier: str, conteneur: str, user: str = "",
                                   password_env: str = "") -> str:
    """Rejoue un dump `pg_dumpall` (`all_*.sql.gz`).

    Depuis que `build_pg_dumpall_cmd` (brique 04/48) produit le dump avec
    `--clean --if-exists`, le fichier contient lui-même ses `DROP ... IF
    EXISTS` avant chaque `CREATE` : pas besoin d'équivalent de `pg_restore
    --clean --if-exists` ici, le script SQL rejoué est déjà auto-nettoyant,
    que le cluster cible soit vide ou déjà peuplé (test réel du 25/08/2026,
    incident listmonk : les vieux dumps sans ces flags laissaient tout
    « already exists »)."""
    expulser, rejouer = commandes_recharge_postgres(conteneur, user, password_env)
    return f"{expulser} && {tuyau_fiable(build_gunzip_cmd(fichier), rejouer)}"


def _exec_maria_stdin(conteneur: str, inner: str, password_env: str = "") -> str:
    """Jumeau réduit de `_exec_pg_stdin` pour MariaDB (brique 49).

    Même raison d'être : `password_env` résolu par le shell DU CONTENEUR,
    jamais de valeur de secret dans la commande.
    """
    if password_env:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", password_env):
            raise ValueError(f"nom de variable d'environnement invalide : {password_env!r}")
        inner = f'export MYSQL_PWD="${password_env}"; ' + inner
    return f"docker exec -i {shlex.quote(conteneur)} sh -lc {shlex.quote(inner)}"


def commande_recharge_maria(conteneur: str, user: str = "root", password_env: str = "") -> str:
    """Rejoue un dump `--all-databases` lu sur stdin."""
    inner = f"mariadb -u{shlex.quote(user or 'root')}"
    return _exec_maria_stdin(conteneur, inner, password_env)


def build_restore_maria_reel_cmd(fichier: str, conteneur: str, user: str = "root",
                                 password_env: str = "") -> str:
    """Restaure un dump `--all-databases` (brique 48) dans le MariaDB de PROD.

    Le dump embarque ses `DROP TABLE IF EXISTS`, mais pas de `DROP DATABASE` :
    les tables créées DEPUIS la sauvegarde restaient, mêlées à l'ancienne
    version (relecture bêta du 21/12/2026, M1). Comme la restauration directe
    depuis le coffre (`core/coffre_sur_place._supprimer_bases_maria`), les
    bases (non système) que le dump recrée sont d'abord supprimées ; celles
    qu'il ne contient pas ne sont pas touchées. La sauvegarde de sécurité est
    faite avant, et un échec laisse l'application arrêtée (page Restauration).
    """
    mariadb = commande_recharge_maria(conteneur, user, password_env)
    systeme = "|".join(BASES_SYSTEME_MARIA)
    supprimer = (
        "sed -n 's/^CREATE DATABASE[^`]*`\\([^`]*\\)`.*/\\1/p' | "
        f"grep -vxE '{systeme}' | grep -xE '[A-Za-z0-9_$.-]+' | "
        "sed 's/.*/DROP DATABASE IF EXISTS `&`;/'"
    )
    return (f"{tuyau_fiable(build_gunzip_cmd(fichier), supprimer + ' | ' + mariadb)} && "
            f"{tuyau_fiable(build_gunzip_cmd(fichier), mariadb)}")


# Bases système de MariaDB, jamais supprimées avant un rechargement.
BASES_SYSTEME_MARIA = ("mysql", "sys", "information_schema", "performance_schema")
