"""core/redis_admin.py — enveloppe `docker exec` pour le dump Redis, sans Qt.

Brique 55. Contrairement à Postgres/MariaDB/MongoDB, Redis n'a pas d'outil de
dump séparé : la sauvegarde standard EST le fichier RDB que le serveur écrit
lui-même (`SAVE`). `build_redis_dump_cmd` (`modules/backups.py`) déclenche ce
`SAVE` puis compresse le fichier obtenu, le tout DANS le conteneur — cette
enveloppe reste un simple wrapper `docker exec ... sh -lc`, jumelle de
`core.mongo_admin.mongo_exec`.
"""
from __future__ import annotations

import shlex


def redis_exec(conteneur: str, inner: str) -> str:
    """Enveloppe une commande `redis-cli`/`gzip` dans `docker exec`."""
    return f"docker exec {shlex.quote(conteneur)} sh -lc {shlex.quote(inner)}"
