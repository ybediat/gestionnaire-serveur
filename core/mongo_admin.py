"""core/mongo_admin.py — enveloppe `docker exec` pour le dump MongoDB, sans Qt.

Brique 54. Jumelle de `core.maria_admin` (brique 48), avec une différence de
fond : `mariadb-dump`/`pg_dump` savent lire leur mot de passe dans une
variable d'ENVIRONNEMENT du client (`MYSQL_PWD`/`PGPASSWORD`) — `mongodump`
ne le prend qu'en ARGUMENT (`--password`). Le nom de variable (`mdp_env`,
injectée par le compose depuis le `.env`, ex. `MONGO_INITDB_ROOT_PASSWORD`)
est donc inséré comme RÉFÉRENCE `"$VAR"` DANS l'argument par
`build_mongodump_stream_cmd` (`modules/backups.py`), jamais recopié : c'est le
shell DU CONTENEUR qui la résout à l'exécution — l'appli ne voit jamais le
secret, rien ne transite par stdin. Chaque conteneur MongoDB de ce catalogue
est un serveur dédié à une seule application, avec un unique compte
administrateur (pas de registre de comptes séparé, comme MariaDB).
"""
from __future__ import annotations

import shlex


def mongo_exec(conteneur: str, inner: str) -> str:
    """Enveloppe une commande `mongodump`/`mongosh` dans `docker exec`."""
    return f"docker exec {shlex.quote(conteneur)} sh -lc {shlex.quote(inner)}"
