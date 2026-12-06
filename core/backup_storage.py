"""Résolution centrale du stockage principal des sauvegardes.

Cette logique ne dépend d'aucune page Qt : sauvegardes manuelles, cron,
restauration et services personnalisés doivent tous obtenir leur destination ici.
Les anciens noms de configuration sont conservés pour une migration sans rupture.
"""
from __future__ import annotations

import shlex
from dataclasses import dataclass


AVERTISSEMENT_DISQUE_CLAIR = (
    "⚠ Destination : disque externe NON CHIFFRÉ. Les sauvegardes ne seront pas "
    "protégées si le disque est perdu ou volé."
)


# Fragment `find` qui écarte le dossier `lost+found` (05/12/2026).
# Un disque formaté en ext4 par l'appli (page Sauvegardes → Destination, onglet
# Disques) porte à sa racine un `lost+found` appartenant à root, en droits 700.
# Un `find` lancé par le compte SSH s'y voit refuser l'entrée et rend le code 1 :
# toutes les listes « sans pipe » (qui gardent volontairement le code de `find`
# pour signaler un dossier illisible) se croyaient alors PARTIELLES à chaque
# fois — bandeau « liste incomplète », rotation refusée, audit indéterminé — alors
# que ce dossier ne contient jamais de sauvegarde. On l'élague (`-prune` : find
# n'essaie même pas d'y entrer) plutôt que de masquer les erreurs avec
# `2>/dev/null` ou d'accepter le code 1 : un VRAI dossier illisible (copie
# déposée par root) doit continuer à se signaler.
# À placer juste après les options globales (`-maxdepth`) et avant le test
# principal, qui doit être précédé de `-o`, par exemple :
#   find DIR -maxdepth 2 <ELAGUER_LOST_FOUND> -type f -printf …
# Incompatible avec `-delete` (qui impose `-depth`, sous lequel `-prune` est sans
# effet) : ne pas s'en servir dans une commande de suppression.
ELAGUER_LOST_FOUND = "-type d -name lost+found -prune -o"


@dataclass(frozen=True)
class Destination:
    """Stockage principal effectif sur le serveur piloté."""

    dir: str
    kind: str
    avert: str | None = None
    check_cmd: str | None = None


def mapper_path(mapper: str) -> str:
    return f"/dev/mapper/{mapper}"


def build_mountpoint_cmd(mount: str) -> str:
    """Garde non privilégiée utilisable aussi depuis cron."""
    return f"mountpoint -q {shlex.quote(mount)}"


def build_mounted_source_check_cmd(source: str, mount: str) -> str:
    """Vérifie que le point de montage appartient toujours au support attendu."""
    q_source = shlex.quote(source)
    q_mount = shlex.quote(mount)
    script = (
        f"actual=$(findmnt -n -o SOURCE --target {q_mount} 2>/dev/null) || exit 1; "
        f'[ "$(readlink -f "$actual")" = "$(readlink -f {q_source})" ] || {{ '
        "echo 'Le support attendu n’est plus monté à cet emplacement.' >&2; exit 1; }"
    )
    return f"sh -c {shlex.quote(script)}"


def destination_sauvegarde(config) -> Destination:
    """Retourne l'unique stockage principal effectif pour le profil actif."""
    try:
        target = config.get("backup_target")
    except (KeyError, AttributeError):
        target = "interne"
    if target == "disque_externe":
        mount = str(config.get("crypt_mount"))
        try:
            source = str(config.get("backup_target_source") or "")
        except (KeyError, AttributeError):
            source = ""
        chiffre = bool(config.get("backup_target_chiffre"))
        if not source and chiffre:
            try:
                source = mapper_path(str(config.get("crypt_mapper")))
            except (KeyError, AttributeError):
                source = ""
        check = (
            build_mounted_source_check_cmd(source, mount)
            if source else build_mountpoint_cmd(mount)
        )
        if chiffre:
            return Destination(mount, "externe_chiffre", None, check)
        return Destination(mount, "externe_clair", AVERTISSEMENT_DISQUE_CLAIR, check)
    return Destination(str(config.get("backup_dir")), "interne", None, None)
