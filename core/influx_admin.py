"""core/influx_admin.py — enveloppe `docker exec` pour le dump InfluxDB, sans Qt.

Brique 55. `influx backup` (CLI v2) écrit dans un DOSSIER, pas sur stdout —
contrairement à `mongodump`/`mariadb-dump`/`pg_dumpall`. `build_influx_backup_cmd`
(`modules/backups.py`) sauvegarde donc dans un dossier temporaire DANS le
conteneur, le compresse avec `tar czf -` (même patron que l'archive de
configuration, `core.backup_config.build_archive_config_cmd`), puis nettoie —
cette enveloppe reste un simple wrapper `docker exec ... sh -lc`, jumelle de
`core.mongo_admin.mongo_exec`.
"""
from __future__ import annotations

import shlex


def influx_exec(conteneur: str, inner: str) -> str:
    """Enveloppe une commande `influx`/`tar` dans `docker exec`."""
    return f"docker exec {shlex.quote(conteneur)} sh -lc {shlex.quote(inner)}"
