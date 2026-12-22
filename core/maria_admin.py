"""core/maria_admin.py — enveloppe `docker exec` pour le dump MariaDB, sans Qt.

Brique 48. Jumelle réduite de `core.postgres_admin` : MariaDB n'a ici qu'UN
mode d'authentification utile, le mot de passe root dans l'ENVIRONNEMENT du
conteneur (`MYSQL_ROOT_PASSWORD`/`MARIADB_ROOT_PASSWORD`, injectée par le
compose depuis le `.env`) — chaque stack de ce catalogue a un conteneur
MariaDB dédié à une seule application, avec un unique rôle root. Pas de mode
« mot de passe sur stdin » : `mariadb-dump` écrit le dump SUR stdout, qui est
déjà pris par la redirection vers le fichier de destination.
"""
from __future__ import annotations

import shlex

from core.postgres_admin import ENV_NAME_RE


def maria_exec(conteneur: str, inner: str, password_env: str) -> str:
    """Enveloppe une commande `mariadb-dump` dans `docker exec`.

    `password_env` vide = connexion locale en confiance (rôle root sans mot de
    passe, rare mais possible sur une image reconfigurée à la main).
    """
    if password_env:
        if not ENV_NAME_RE.fullmatch(password_env):
            raise ValueError(
                f"nom de variable d'environnement invalide : {password_env!r}"
            )
        wrapped = f'export MYSQL_PWD="${password_env}"; ' + inner
        return f"docker exec {shlex.quote(conteneur)} sh -lc {shlex.quote(wrapped)}"
    return f"docker exec {shlex.quote(conteneur)} sh -lc {shlex.quote(inner)}"
