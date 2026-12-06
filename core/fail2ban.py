"""core/fail2ban.py — état fail2ban et liste verte persistante (page Santé).

Pur et testable (aucun Qt) : construction des commandes serveur et parsing de
leurs sorties. Aucun effet de bord ici.

Trois besoins :
  * **État** — jails actives, compteurs, et les bannissements les plus RÉCENTS.
    `fail2ban-client status <jail>` ne donne que la liste brute (potentiellement
    des milliers d'IP, sans date) : on utilise donc
    `fail2ban-client get <jail> banip --with-time` (fail2ban ≥ 0.10) qui horodate
    chaque ban → on trie par récence et on tronque. Tout tient dans UNE commande
    (boucle shell côté serveur) pour ne pas ouvrir un canal SSH par jail.
  * **Débannir** — `fail2ban-client unban <ip>` (toutes jails).
  * **Liste verte PERSISTANTE** — plutôt que d'éditer `jail.local` (fragile :
    `ignoreip` peut être absent, dupliqué par jail, ou continué sur plusieurs
    lignes), l'appli gère son PROPRE fichier drop-in dans `/etc/fail2ban/jail.d/`.
    On ne touche jamais à la configuration existante, et comme le fichier nous
    appartient on peut le réécrire entièrement sans risque.

Garde-fous de l'écriture (voir `build_write_ignore_cmd`) : sauvegarde `.bak`,
écriture atomique (`.tmp` + `mv`), validation `fail2ban-client -t`, rollback
automatique si la configuration devient invalide, puis `reload`.

Toutes les IP passent par `normalize_ip` (module `ipaddress`) avant d'être
écrites : seules des adresses/réseaux valides atteignent le shell.
"""
from __future__ import annotations

import ipaddress
import re
import shlex
from dataclasses import dataclass
from datetime import datetime

# Fichier drop-in géré par l'application. Le préfixe « zz- » le fait charger en
# dernier (les fichiers de jail.d sont lus dans l'ordre alphabétique).
IGNORE_FILE = "/etc/fail2ban/jail.d/zz-gestionnaire-ignoreip.conf"

# Toujours réinjectées dans la liste verte : sans elles, un `ignoreip` vide
# écraserait le défaut de fail2ban et on pourrait bannir la boucle locale.
ALWAYS_IGNORED = ["127.0.0.1/8", "::1"]

_DT_FORMAT = "%Y-%m-%d %H:%M:%S"

# Ligne de `banip --with-time` : « IP <tab> 2026-07-18 10:23:45 + 600 = 2026-07-18 10:33:45 »
_BAN_RE = re.compile(
    r"^(?P<ip>\S+)\s+(?P<since>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})"
    r"(?:\s*\+\s*-?\d+\s*=\s*(?P<until>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}))?"
)


# ============================================================================
#                                  MODÈLE
# ============================================================================
@dataclass
class F2bJail:
    """Une jail active et ses compteurs."""

    name: str
    currently_banned: int
    total_banned: int


@dataclass
class F2bBan:
    """Un bannissement en cours. `since`/`until` valent None si non horodaté."""

    ip: str
    jail: str
    since: datetime | None = None
    until: datetime | None = None


# ============================================================================
#                          COMMANDES SERVEUR
# ============================================================================
# Une seule commande pour tout l'état : sortie en lignes préfixées, sans
# ambiguïté de parsing. `F2B|absent` si fail2ban n'est pas installé (la page
# doit se dégrader proprement, pas planter).
_STATUS_SCRIPT = r"""
if ! command -v fail2ban-client >/dev/null 2>&1; then
    echo 'F2B|absent'
    exit 0
fi

JAILS=$(fail2ban-client status 2>/dev/null \
    | sed -n 's/.*Jail list:[[:space:]]*//p' \
    | tr ',' ' ')

for j in $JAILS; do
    fail2ban-client status "$j" 2>/dev/null \
        | awk -v j="$j" '
            /Currently banned:/ { c=$NF }
            /Total banned:/     { t=$NF }
            END {
                print "JAIL|" j "|" c "|" t
            }
        '

    fail2ban-client get "$j" banip --with-time 2>/dev/null \
        | awk -v j="$j" '
            NF {
                print "BAN|" j "|" $0
            }
        '
done
"""

# Liste verte courante : notre fichier fait foi s'il existe, sinon on lit la
# liste EFFECTIVE d'une jail pour ne rien perdre lors du premier ajout.
_IGNORE_LIST_SCRIPT = r"""
F='__FICHIER__'
if [ -f "$F" ]; then
  sed -n 's/^[[:space:]]*ignoreip[[:space:]]*=[[:space:]]*//p' "$F" | head -n 1 | tr ' ' '\n' | awk 'NF{print "IGNORE|" $0}'
  echo 'SOURCE|fichier'
else
  j=$(fail2ban-client status 2>/dev/null | sed -n 's/.*Jail list:[[:space:]]*//p' | tr ',' ' ' | awk '{print $1}')
  if [ -n "$j" ]; then
    fail2ban-client get "$j" ignoreip 2>/dev/null | sed -n 's/^[|`]- *//p' | awk 'NF{print "IGNORE|" $0}'
  fi
  echo 'SOURCE|effectif'
fi
"""

# Écriture du drop-in : sauvegarde, écriture atomique, test de conf, rollback.
_WRITE_IGNORE_SCRIPT = r"""
set -e
D='/etc/fail2ban/jail.d'
F='__FICHIER__'
mkdir -p "$D"
if [ -f "$F" ]; then cp -a "$F" "$F.bak"; fi
cat > "$F.tmp" <<'GESTIONNAIRE_SERVEUR_EOF'
# Fichier géré par Gestionnaire Serveur — liste verte fail2ban.
# Réécrit par l'application : toute modification manuelle sera perdue.
[DEFAULT]
ignoreip = __IGNOREIP__
GESTIONNAIRE_SERVEUR_EOF
mv "$F.tmp" "$F"
if fail2ban-client -t >/dev/null 2>&1; then
  fail2ban-client reload >/dev/null
  echo 'OK liste verte appliquee'
else
  if [ -f "$F.bak" ]; then mv "$F.bak" "$F"; else rm -f "$F"; fi
  echo 'ERREUR: configuration fail2ban invalide, modification annulee' >&2
  exit 1
fi
"""


def build_status_cmd() -> str:
    script = _STATUS_SCRIPT.strip()

    return "sudo sh -c " + shlex.quote(script)


def build_ignore_list_cmd() -> str:
    """Lit la liste verte courante (notre fichier, sinon la liste effective).

    `sudo sh -c '…'` : le repli interroge le socket de fail2ban, réservé à
    root. Sans lui, un compte ordinaire lirait une liste VIDE et le premier
    ajout effacerait les `ignoreip` existants — un silence coûteux.
    """
    script = _IGNORE_LIST_SCRIPT.replace("__FICHIER__", IGNORE_FILE).strip()
    return "sudo sh -c " + shlex.quote(script)


def build_unban_cmd(ip: str) -> str:
    """Débannit une IP de toutes les jails.

    `sudo` en tête : parler au socket de fail2ban demande root, et le compte
    SSH ne l'est pas forcément (CLAUDE.md §Root). L'appelant fait passer la
    commande par `ui.helpers.preparer_sudo`.
    """
    return f"sudo fail2ban-client unban {shlex.quote(ip)}"


def build_write_ignore_cmd(ips: list[str]) -> str:
    """Réécrit le drop-in de liste verte avec `ips` (+ boucle locale toujours).

    Chaque entrée est normalisée par `ipaddress` : les valeurs invalides sont
    écartées, donc seules des adresses/réseaux valides atteignent le shell.
    """
    script = _WRITE_IGNORE_SCRIPT.replace("__FICHIER__", IGNORE_FILE).replace(
        "__IGNOREIP__", " ".join(sanitize_ignore_list(ips))
    ).strip()
    # `sudo sh -c '<script>'` : écrire dans /etc/fail2ban demande root, et
    # `preparer_sudo` ne réécrit que le `sudo` de TÊTE (CLAUDE.md §Root). Le
    # here-document du script est interne au `sh -c` cité : il se construit
    # depuis le texte du script, pas depuis l'entrée standard — il ne mange
    # donc pas le mot de passe que `sudo -S` y lira.
    return "sudo sh -c " + shlex.quote(script)


# ============================================================================
#                                  PARSING
# ============================================================================
def _to_int(value: str) -> int:
    try:
        return int(value.strip())
    except (ValueError, AttributeError):
        return 0


def _to_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, _DT_FORMAT)
    except ValueError:
        return None


def parse_status(output: str) -> tuple[bool, list[F2bJail], list[F2bBan]]:
    """Parse la sortie de `build_status_cmd`.

    Retourne (installé, jails, bans). Les lignes inattendues sont ignorées ;
    une sortie vide donne (True, [], []) — à l'appelant de gérer le code retour.
    """
    installed = True
    jails: list[F2bJail] = []
    bans: list[F2bBan] = []
    for raw in output.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line == "F2B|absent":
            installed = False
            continue
        if line.startswith("JAIL|"):
            parts = line.split("|")
            if len(parts) >= 2 and parts[1]:
                jails.append(
                    F2bJail(
                        name=parts[1],
                        currently_banned=_to_int(parts[2]) if len(parts) > 2 else 0,
                        total_banned=_to_int(parts[3]) if len(parts) > 3 else 0,
                    )
                )
        elif line.startswith("BAN|"):
            parts = line.split("|", 2)
            if len(parts) == 3:
                ban = _parse_ban(parts[2], parts[1])
                if ban is not None:
                    bans.append(ban)
    return installed, jails, bans


def _parse_ban(text: str, jail: str) -> F2bBan | None:
    """Une ligne de `banip --with-time` → F2bBan (IP seule si non horodatée)."""
    stripped = text.strip()
    if not stripped:
        return None
    match = _BAN_RE.match(stripped)
    if match is None:
        return F2bBan(ip=stripped.split()[0], jail=jail)
    return F2bBan(
        ip=match.group("ip"),
        jail=jail,
        since=_to_dt(match.group("since")),
        until=_to_dt(match.group("until")),
    )


def parse_ignore_list(output: str) -> tuple[list[str], str]:
    """Parse la sortie de `build_ignore_list_cmd` → (ips, source).

    `source` vaut « fichier » (drop-in déjà géré par l'appli) ou « effectif »
    (liste lue depuis fail2ban, notre fichier n'existe pas encore).
    """
    ips: list[str] = []
    source = ""
    for raw in output.splitlines():
        line = raw.strip()
        if line.startswith("IGNORE|"):
            value = line[len("IGNORE|"):].strip()
            if value and value not in ips:
                ips.append(value)
        elif line.startswith("SOURCE|"):
            source = line[len("SOURCE|"):].strip()
    return ips, source


# ============================================================================
#                              UTILITAIRES
# ============================================================================
def recent_bans(bans: list[F2bBan], limit: int) -> list[F2bBan]:
    """Les `limit` bannissements les plus récents (non horodatés en dernier)."""
    ordered = sorted(bans, key=lambda b: b.since or datetime.min, reverse=True)
    return ordered[: max(0, limit)]


def normalize_ip(text: str) -> str | None:
    """Valide une IP ou un réseau CIDR → forme normalisée, None si invalide."""
    candidate = (text or "").strip()
    if not candidate:
        return None
    try:
        if "/" in candidate:
            return str(ipaddress.ip_network(candidate, strict=False))
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def sanitize_ignore_list(ips: list[str]) -> list[str]:
    """Liste verte finale : boucle locale d'abord, puis les entrées valides."""
    result: list[str] = []
    for entry in [*ALWAYS_IGNORED, *ips]:
        normalized = normalize_ip(entry)
        if normalized and normalized not in result:
            result.append(normalized)
    return result


def is_always_ignored(ip: str) -> bool:
    """Vrai si l'entrée fait partie de la boucle locale (non retirable)."""
    normalized = normalize_ip(ip)
    return normalized is not None and normalized in sanitize_ignore_list([])
