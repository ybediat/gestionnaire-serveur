"""core/reseaux.py — Les familles de réseaux Docker partagées par les parcours.

Décision du 12/10/2026 (remplace l'ancien réseau unique `proxy`) : les applications
publiables sont rangées par **famille**, un réseau Docker externe par famille. Une
application ne voit que les membres de sa famille ; seuls le reverse proxy (NPM, ou
Gerbil/Traefik pour Pangolin) et Uptime Kuma rejoignent TOUTES les familles, pour
publier et surveiller chaque application par son nom.

Pourquoi : sur un réseau unique, une application piratée atteint tous les autres
conteneurs sur leurs ports internes (Glances sans mot de passe, Dockge qui pilote
Docker…). Les outils d'administration (Dockge, pgAdmin, wg-easy…) ne rejoignent
aucune famille : ils n'écoutent que sur 127.0.0.1 et s'ouvrent par le tunnel SSH.

La liste est FIXE et créée une fois (parcours Docker, étape « réseaux par
famille ») : NPM et Kuma les rejoignent toutes dès leur installation, donc ajouter
une application ne demande jamais de redéployer NPM. Ajouter une famille, en
revanche, demande de redéployer NPM, Pangolin et Kuma — d'où une liste courte.
"""
from __future__ import annotations

# (nom du réseau, ce qu'on y range) — l'ordre est celui de l'affichage.
FAMILLES: tuple[tuple[str, str], ...] = (
    ("fichiers", "Nextcloud, OpenCloud, SFTPGo, Paperless"),
    ("bureautique", "Etherpad, Trilium, Stirling PDF, LanguageTool, Rallly…"),
    ("medias", "Jellyfin, Navidrome"),
    ("web", "WordPress, site statique, GoToSocial, listmonk, Homepage"),
    ("coffre", "Vaultwarden, Authelia : ce qui garde des secrets"),
    ("mail", "Mailpit et ntfy, rejoints seulement par les applications qui "
              "envoient des mails ou des alertes"),
    ("supervision", "Glances, AutoKuma : la surveillance du serveur"),
)

NOMS_FAMILLES: tuple[str, ...] = tuple(nom for nom, _ in FAMILLES)


def commande_creer_familles(noms: tuple[str, ...] = NOMS_FAMILLES) -> str:
    """Script idempotent qui crée les réseaux manquants (à passer à `sh -c`).

    Sans `sudo` ni guillemets simples : l'appelant l'enrobe (`sudo sh -c '…'`,
    une seule élévation). Un réseau existant est laissé tel quel."""
    liste = " ".join(noms)
    return (
        f"for r in {liste}; do "
        'docker network inspect "$r" >/dev/null 2>&1 || docker network create "$r" >/dev/null; '
        "done"
    )


def commande_verifier_familles(noms: tuple[str, ...] = NOMS_FAMILLES) -> str:
    """Code 0 seulement si TOUTES les familles existent (lecture seule)."""
    return " && ".join(f"docker network inspect {nom} >/dev/null 2>&1" for nom in noms)


def yaml_reseaux_service(noms: tuple[str, ...], *, avec_default: bool = False,
                         indent: int = 6) -> str:
    """Lignes `- <réseau>` sous le `networks:` d'un service."""
    pad = " " * indent
    lignes = ([f"{pad}- default"] if avec_default else []) + [f"{pad}- {n}" for n in noms]
    return "\n".join(lignes) + "\n"


def yaml_reseaux_externes(noms: tuple[str, ...]) -> str:
    """Bloc `networks:` de fin de compose : chaque famille déclarée externe."""
    return "networks:\n" + "".join(f"  {n}:\n    external: true\n" for n in noms)
