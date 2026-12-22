"""core/diagnostic.py — moteur d'interprétation et parseurs partagés (briques 31/32).

Pur et testable (aucun Qt), sur le modèle de `core/apt.py` et `core/fail2ban.py` :
constantes et regex compilées en tête, dataclasses de résultat, constructeurs de
commandes purs, parseurs qui ne lèvent JAMAIS, fonctions de jugement en fin de
fichier.

Ce module est le point de mutualisation des deux briques d'exploitation :

  * le **Dépannage** (31) part d'un symptôme et enchaîne des vérifications en
    lecture seule jusqu'à confirmer ou écarter une piste ;
  * l'**Audit** (32) part d'un serveur qui marche et cherche ce qui le fera
    tomber plus tard.

Les deux lisent les MÊMES sorties (`df`, `docker inspect`, `openssl x509`,
`journalctl`, `systemctl`, `daemon.json`) : les parseurs sont écrits une fois,
ici, et les fixtures qui les nourrissent sont partagées.

RÈGLE CARDINALE DU MOTEUR — un **code retour non nul donne INDETERMINE**, jamais
« problème ». `dmesg` refusé, `journalctl` absent, `openssl` non installé : ce
sont des trous d'information, pas des pannes. Annoncer « c'est probablement ça »
parce qu'une commande manque serait le pire service à rendre à quelqu'un qui
cherche déjà dans le noir.

Les NIVEAUX rendus à l'interface restent les trois de la brique 24
(`info` / `reussite` / `probleme`) : pas de quatrième palette.
"""
from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass, field
from datetime import datetime, timezone

# ============================================================================
#                              VOCABULAIRE
# ============================================================================
# Les quatre états d'une piste de dépannage. Volontairement distincts du couple
# « réussi / échoué » du moteur de parcours (brique 12) : une vérification qui
# répond « le disque est plein » n'est ni réussie ni échouée, elle est
# INFORMATIVE.
CONFIRMEE = "confirmee"        # c'est probablement ça
ECARTEE = "ecartee"            # cette piste est écartée
SUSPECTE = "suspecte"          # ni l'un ni l'autre : à regarder de plus près
INDETERMINE = "indetermine"    # on n'a pas pu savoir (commande absente, refusée)
INFORMATIF = "informatif"      # cette vérification ne juge pas — voir ci-dessous

# INFORMATIF, ajouté le 28/07/2026, répare un défaut de conception, pas une
# coquille. Une vérification comme `disque` RÉPOND à la question du symptôme :
# « occupation > 90 % », c'est oui ou non. Un extrait de journal ne répond à
# rien — c'est une pièce à conviction. On lui demandait quand même de trancher,
# via un motif générique (`level=error`), et il annonçait donc « piste
# confirmée » dès qu'une ligne d'erreur traînait, sans rapport avec le symptôme
# : quatre délais d'attente DNS en trois jours suffisaient à faire dire à la
# page « le disque est plein, piste confirmée ». Pour qui débute, c'est le pire
# des résultats — une fausse piste avec un tampon d'autorité dessus. Resserrer
# le motif n'y aurait rien changé : ça n'aurait déplacé que le seuil du faux
# positif. Une telle vérification montre, surligne, explique, et se tait.
ETATS = (CONFIRMEE, ECARTEE, SUSPECTE, INDETERMINE, INFORMATIF)

LIBELLES_ETAT = {
    CONFIRMEE: "piste confirmée",
    ECARTEE: "piste écartée",
    SUSPECTE: "à vérifier",
    INDETERMINE: "indéterminé",
    INFORMATIF: "pour information",
}

# Niveau brique 24 correspondant à chaque état (aucune quatrième couleur).
_NIVEAU_PAR_ETAT = {
    CONFIRMEE: "probleme",
    ECARTEE: "reussite",
    SUSPECTE: "info",
    INDETERMINE: "info",
    INFORMATIF: "info",
}

# Verdicts de l'audit (brique 32). Quatre valeurs, mais **trois couleurs** :
# « à améliorer » et « non applicable » retombent sur `info`.
CONFORME = "conforme"
A_AMELIORER = "a_ameliorer"
PROBLEME = "probleme"
NON_APPLICABLE = "non_applicable"

VERDICTS_AUDIT = (CONFORME, A_AMELIORER, PROBLEME, NON_APPLICABLE)

LIBELLES_AUDIT = {
    CONFORME: "conforme",
    A_AMELIORER: "à améliorer",
    PROBLEME: "problème",
    NON_APPLICABLE: "non applicable",
}

_NIVEAU_PAR_VERDICT = {
    CONFORME: "reussite",
    A_AMELIORER: "info",
    PROBLEME: "probleme",
    NON_APPLICABLE: "info",
}

# Marqueur écrit par les commandes qui lisent un fichier pouvant ne pas exister
# (`daemon.json`, `journald.conf`) : sans lui, « fichier absent » et « fichier
# vide » seraient indiscernables, alors que ce n'est pas le même diagnostic.
MARQUEUR_ABSENT = "@@ABSENT"

# Politiques de redémarrage Docker qui ramènent un conteneur après une coupure.
POLITIQUES_SURES = ("always", "unless-stopped")

# Seuils par défaut, tous relus par les briques 31/32 (jamais recopiés).
SEUIL_DISQUE_PCT = 90          # au-delà, le disque est la piste n°1
SEUIL_INODES_PCT = 90          # « disque plein » alors qu'il reste des Go
SEUIL_REDEMARRAGES = 3         # au-delà, c'est une boucle, pas un incident
SEUIL_LOG_MO = 50              # -json.log volumineux : la rotation conseillée
                               # borne à 10m×3=30 Mo, donc dépasser 50 Mo = rotation
                               # non suivie (brique 32 ; abaissé de 100 le 13/08/2026)
SEUIL_JOURNAL_GO = 1.0         # journal systemd qui n'a jamais été borné
CERT_JOURS_PROBLEME = 7        # certificat : rouge en deçà
CERT_JOURS_AVERTISSEMENT = 21  # certificat : « à améliorer » en deçà
HTTP_TIMEOUT_DEFAUT = 10       # accessibilité : au-delà, on considère injoignable

# --------------------------------------------------------------- regex
# `df` : l'en-tête de `df -h` porte « Use% », celui de `df -i » « IUse% ».
_RE_ENTETE_DF = re.compile(r"i?use%|^mounted", re.IGNORECASE)

# Multiplicateurs des tailles lisibles (`du -sh`, `journalctl --disk-usage`).
_UNITES = {"": 1, "B": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "T": 1024 ** 4}
_RE_TAILLE = re.compile(r"^([\d]+(?:[.,]\d+)?)\s*([KMGTB]?)i?B?$", re.IGNORECASE)

# « Archived and active journals take up 3.8G in the file system. »
_RE_JOURNAL_USAGE = re.compile(
    r"take\s+up\s+([\d]+(?:[.,]\d+)?)\s*([KMGT]?)i?B?\b", re.IGNORECASE
)

# « Out of memory: Killed process 24815 (php-fpm) total-vm:… »
_RE_OOM = re.compile(
    r"killed process\s+(?P<pid>\d+)\s*\((?P<nom>[^)]*)\)", re.IGNORECASE
)

# `openssl x509 -noout -enddate` → « notAfter=Jul 30 08:15:00 2026 GMT ».
_RE_ENDDATE = re.compile(r"notAfter\s*=\s*(?P<date>.+?)\s*$", re.IGNORECASE | re.MULTILINE)
_FORMAT_ENDDATE = "%m %d %H:%M:%S %Y"
# Abréviations anglaises d'OpenSSL → numéro du mois (indépendant de la langue du PC).
_MOIS_OPENSSL = {nom: rang for rang, nom in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun",
     "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}

# `ss -lntp` : « LISTEN 0 4096 0.0.0.0:80 0.0.0.0:* users:(("docker-proxy",…)) »
_RE_SS = re.compile(
    r"^LISTEN\s+\S+\s+\S+\s+(?P<adresse>\S+):(?P<port>\d+)\s", re.IGNORECASE
)
_RE_SS_PROCESSUS = re.compile(r'users:\(\("(?P<nom>[^"]+)"')

# `ufw status numbered` : « [ 3] 80/tcp ALLOW IN Anywhere »
_RE_UFW = re.compile(r"^\[\s*\d+\]\s+(?P<cible>\S+)\s+(?P<action>ALLOW|DENY|REJECT|LIMIT)\b")

# Ports publiés par Docker : « 0.0.0.0:8080->80/tcp », « [::]:80-81->80-81/tcp ».
_RE_PORT_PUBLIE = re.compile(r"(?P<adresse>[\d.]+|\[[^\]]+\]):(?P<port>\d+)(?:-(?P<fin>\d+))?->")

# Seuil d'une vérification : « disque>90 », « jours<21 », « redemarrages>3 ».
_RE_SEUIL = re.compile(r"^\s*(?P<mesure>[a-z_]+)\s*(?P<op>>=|<=|>|<)\s*(?P<valeur>-?[\d.]+)\s*$")


# ============================================================================
#                          DATACLASSES DE RÉSULTAT
# ============================================================================
@dataclass(frozen=True)
class Verdict:
    """Interprétation d'une sortie de commande.

    `mesure` porte la valeur numérique retenue quand un seuil était demandé
    (occupation en %, nombre de redémarrages, jours restants) — c'est elle qu'on
    affiche, pas la sortie brute.
    """

    etat: str = INDETERMINE
    resume: str = ""
    mesure: float | None = None

    @property
    def niveau(self) -> str:
        """Niveau brique 24 (`info` / `reussite` / `probleme`)."""
        return _NIVEAU_PAR_ETAT.get(self.etat, "info")

    @property
    def libelle(self) -> str:
        return LIBELLES_ETAT.get(self.etat, self.etat)


@dataclass(frozen=True)
class LigneDf:
    """Une ligne de `df` : point de montage et occupation (espace OU inodes)."""

    target: str   # point de montage (« / », « /srv »…)
    size: str     # total lisible (« 916G », « 15M » d'inodes)
    used: str
    avail: str
    pct: int      # pourcentage d'occupation (0–100)


# Nom historique de la brique 06, conservé : `modules/sante.py` l'exporte encore
# et `tests/test_sante.py` l'importe sous ce nom.
DfLine = LigneDf


@dataclass(frozen=True)
class PolitiqueConteneur:
    """Un conteneur et sa politique de redémarrage (`docker inspect`)."""

    nom: str
    politique: str

    @property
    def sure(self) -> bool:
        """Vrai si le conteneur revient tout seul après un redémarrage."""
        return self.politique in POLITIQUES_SURES


@dataclass(frozen=True)
class EtatDaemonJson:
    """Lecture de `/etc/docker/daemon.json` (rotation des logs, brique 32).

    `etat` ∈ absent / vide / invalide / sans_log_opts / correct. Quatre cas
    distincts et non un booléen : « absent » se corrige en écrivant le fichier,
    « invalide » demande à l'utilisateur d'aller voir lui-même, et écraser un
    fichier qu'on n'a pas su lire serait la pire réponse possible.
    """

    etat: str
    max_size: str = ""
    max_file: str = ""
    contenu: dict = field(default_factory=dict)

    @property
    def rotation_active(self) -> bool:
        return self.etat == "correct"


@dataclass(frozen=True)
class FichierLog:
    """Un fichier `-json.log` et sa taille (sortie de `du -sh`)."""

    chemin: str
    taille_lisible: str
    octets: int

    @property
    def mega_octets(self) -> float:
        return self.octets / (1024 ** 2)


@dataclass(frozen=True)
class PortEcoute:
    """Un port en écoute sur le serveur (`ss -lntp`)."""

    adresse: str
    port: int
    processus: str = ""

    @property
    def public(self) -> bool:
        """Vrai si le port est joignable depuis l'extérieur de la machine."""
        return self.adresse not in ("127.0.0.1", "::1", "[::1]")


@dataclass(frozen=True)
class ProjetCompose:
    """Un projet compose actif (`docker compose ls --format json`)."""

    nom: str
    statut: str
    fichier: str = ""


# ============================================================================
#                     CONSTRUCTEURS DE COMMANDES (lecture seule)
# ============================================================================
# Toutes ces commandes sont en LECTURE SEULE : c'est ce qui permet de lancer un
# diagnostic ou un audit complet sans réfléchir. Les tests des deux briques
# passent une liste noire (`rm`, `restart`, `stop`, `truncate`, `>`, tout
# `sudo systemctl` autre que `is-active`) sur chacune d'elles.
def build_df_cmd() -> str:
    """Occupation en espace, hors pseudo-systèmes de fichiers."""
    return (
        "df -h -x tmpfs -x devtmpfs -x overlay -x efivarfs "
        "--output=target,size,used,avail,pcent"
    )


def build_df_inodes_cmd() -> str:
    """Occupation en **inodes** — le « disque plein » avec des Go disponibles.

    Panne classique et parfaitement incompréhensible sans cette commande : un
    dossier qui accumule des millions de petits fichiers épuise la table
    d'inodes bien avant l'espace, et tout ce que l'utilisateur voit est
    « No space left on device » avec un `df -h` rassurant à 60 %.
    """
    # `--output` SANS `-i` (les deux s'excluent : « mutually exclusive ») ; les
    # champs i* donnent les inodes. Avec `-i` seul, le point de montage serait en
    # DERNIÈRE colonne et `_lignes_df` (cible d'abord) ne lirait rien.
    return ("df -x tmpfs -x devtmpfs -x overlay -x efivarfs "
            "--output=target,itotal,iused,iavail,ipcent")

def build_restart_count_cmd(conteneur: str) -> str:
    """Nombre de redémarrages d'un conteneur (le signe d'une boucle)."""
    return f"docker inspect --format '{{{{.RestartCount}}}}' {_quote(conteneur)}"


def build_restart_policies_cmd() -> str:
    """Politique de redémarrage de TOUS les conteneurs, un par ligne."""
    return (
        "docker inspect --format '{{.Name}} {{.HostConfig.RestartPolicy.Name}}' "
        "$(docker ps -aq)"
    )


def build_enddate_cmd(domaine: str) -> str:
    """Date d'expiration du certificat TLS d'un domaine.

    `echo |` ferme l'entrée standard : sans lui, `s_client` reste ouvert et la
    commande ne rend jamais la main.
    """
    d = _quote(domaine)
    return (
        f"echo | openssl s_client -connect {d}:443 -servername {d} "
        "| openssl x509 -noout -enddate"
    )


def build_http_status_cmd(domaine: str, timeout: int = HTTP_TIMEOUT_DEFAUT) -> str:
    """Code HTTP renvoyé par le service publié sur `https://<domaine>`.

    Là où `build_enddate_cmd` lit le CERTIFICAT, celle-ci lit la RÉPONSE de
    l'application. C'est l'angle mort de tout le reste : NPM termine le TLS, donc
    un certificat peut être parfaitement valide pendant que le conteneur derrière
    renvoie un `502`. Aucune autre vérification ne le voit — « conteneur en cours
    d'exécution » (Tableau de bord) ne prouve pas que l'appli répond, et
    `openssl` obtient son certificat même sur un `502`.

    Forme volontairement robuste et sans ambiguïté de parsing :

    - `-o /dev/null` jette le corps (lecture seule, aucun `>` de redirection) ;
    - `-w 'HTTP … TEMPS …'` étiquette les deux valeurs pour `parse_http_status` ;
    - `; echo " EXIT $?"` ajoute le **code de sortie de curl**, ce qui distingue
      « le proxy a répondu 502 » (EXIT 0, HTTP 502) de « rien n'a répondu » (EXIT
      28 : délai dépassé, 6 : DNS, 7 : connexion refusée, 35/60 : TLS). Le `;`
      garantit que `echo` s'exécute même quand curl échoue, et la commande sort
      donc toujours en 0 : c'est `EXIT` qui porte le verdict, pas le code shell.

    On ne suit PAS les redirections (`-L` absent) : une 301/302 est une réponse
    saine du proxy, pas un échec.
    """
    d = _quote(domaine)
    t = int(timeout) if int(timeout) > 0 else HTTP_TIMEOUT_DEFAUT
    return (
        f"curl -s -o /dev/null --max-time {t} "
        f"-w 'HTTP %{{http_code}} TEMPS %{{time_total}}' https://{d}"
        '; echo " EXIT $?"'
    )


def build_journal_usage_cmd() -> str:
    """Taille du journal systemd.

    `sudo` : sans lui, un compte ordinaire ne voit que SON propre journal
    utilisateur, donc quelques mégaoctets — la règle conclurait « tout va
    bien » sur un serveur dont le journal pèse plusieurs gigaoctets.
    """
    return "sudo journalctl --disk-usage"


def build_journald_conf_cmd() -> str:
    """Contenu de `journald.conf` ET de ses drop-in `journald.conf.d/*.conf`.

    Même motif que `ssh_durci` (`sshd_config` + `sshd_config.d/*.conf`) : un
    réglage peut vivre dans un drop-in plutôt que dans le fichier principal —
    c'est justement ce que pose le parcours « Base saine » (étape
    `rotation_journal`), pour ne jamais éditer un fichier existant à l'aveugle.
    Sans lire aussi le dossier, cette règle verrait un `journald.conf` vierge
    et crierait au problème sur un serveur pourtant déjà borné.

    Pas de `2>/dev/null` (même choix que `ssh_durci`) : une redirection `>`
    est justement ce que `tests/test_audit.py` interdit à toute règle
    d'audit, lecture seule par construction. Si le dossier `journald.conf.d`
    n'existe pas encore, `*.conf` ne se développe pas et `cat` râle sur ce nom
    littéral en stderr — sans conséquence, `_juger_journal_systemd` ne lit
    que le stdout produit par les fichiers qui, eux, existent bien.
    """
    return (
        "cat /etc/systemd/journald.conf "
        "/etc/systemd/journald.conf.d/*.conf"
    )


def build_daemon_json_cmd() -> str:
    """Contenu de `daemon.json`, ou le marqueur « absent » (jamais d'erreur)."""
    return (
        "if test -f /etc/docker/daemon.json; then cat /etc/docker/daemon.json; "
        f"else echo '{MARQUEUR_ABSENT}'; fi"
    )


# Script d'écriture de `log-opts` dans `/etc/docker/daemon.json`, en CONSERVANT
# les clés déjà présentes : sauvegarde horodatée, fichier temporaire, validation
# JSON (`python3 -m json.tool`), déplacement atomique. Si le résultat produit
# est invalide, rien n'est remplacé. Partagé par l'Audit (32, geste
# `ecrire_daemon_json`) et le parcours « Docker + applis » (14, étape
# `rotation_logs`) : une seule version à faire vivre.
#
# ÉCRIRE DANS /etc/docker DEMANDE LES DROITS ROOT, donc `sudo`, et cela dicte
# toute la forme du script :
#
#   * la commande commence par `sudo` pour que `ui.helpers.preparer_sudo` la
#     reconnaisse et fabrique le couple `sudo -S -p '' …` + mot de passe sur
#     l'entrée standard (CLAUDE.md : un seul endroit sait faire ça) ;
#   * l'entrée standard est donc PRISE par le mot de passe : le programme
#     python ne peut pas arriver par un heredoc, il passe en argument de
#     `python3 -c` ;
#   * un seul `sudo` dans toute la commande : `preparer_sudo` ne réécrit que le
#     premier, et les suivants réclameraient un terminal qui n'existe pas. D'où
#     `sudo sh -c '<script entier>'` plutôt qu'un `sudo` par ligne.
_PROGRAMME_ECRIRE_DAEMON_JSON = """import json, os, sys
source, cible = sys.argv[1], sys.argv[2]
donnees = {}
if os.path.exists(source):
    with open(source, encoding="utf-8") as fh:
        contenu = fh.read().strip()
    if contenu:
        try:
            donnees = json.loads(contenu)
        except ValueError as erreur:
            raise SystemExit(
                "ERREUR|Le fichier daemon.json actuel n'est pas du JSON valide "
                "(%s). Rien n'a ete modifie : corrigez-le d'abord." % erreur
            )
if not isinstance(donnees, dict):
    raise SystemExit(
        "ERREUR|daemon.json ne contient pas un objet JSON. Rien n'a ete modifie."
    )
options = donnees.get("log-opts")
if not isinstance(options, dict):
    options = {}
options.setdefault("max-size", "10m")
options.setdefault("max-file", "3")
donnees["log-opts"] = options
donnees.setdefault("log-driver", "json-file")
donnees.setdefault("default-address-pools", [{"base": "172.16.0.0/12", "size": 24}])
try:
    with open(cible, "w", encoding="utf-8") as fh:
        json.dump(donnees, fh, indent=2)
        fh.write("\\n")
except OSError as erreur:
    raise SystemExit(
        "ERREUR|Ecriture impossible dans /etc/docker (%s). Il faut les droits "
        "root : verifiez que votre compte a les droits d'administration." % erreur
    )
"""

_CORPS_ECRIRE_DAEMON_JSON = (
    "set -e\n"
    "F=/etc/docker/daemon.json\n"
    'B="$F.bak-$(date +%Y%m%d-%H%M%S)"\n'
    'T="$F.tmp-$$"\n'
    'if test -f "$F"; then cp -p "$F" "$B"; echo "SAUVEGARDE|$B";'
    ' else echo "ABSENT|$F"; fi\n'
    f"python3 -c {shlex.quote(_PROGRAMME_ECRIRE_DAEMON_JSON)} \"$F\" \"$T\"\n"
    'python3 -m json.tool "$T" > /dev/null\n'
    'chmod 644 "$T"\n'
    'mv "$T" "$F"\n'
    'echo "ECRIT|$F"\n'
)


def build_daemon_json_ecrire_cmd() -> str:
    """Commande complète qui active la rotation des logs dans `daemon.json`."""
    return "sudo sh -c " + shlex.quote(_CORPS_ECRIRE_DAEMON_JSON)


def build_is_active_cmd(unite: str) -> str:
    """`systemctl is-active` — lecture seule, sans sudo, code ≠ 0 si inactif."""
    return f"systemctl is-active {_quote(unite)}"


def build_is_enabled_cmd(unite: str) -> str:
    """`systemctl is-enabled` — l'unité démarre-t-elle au boot ?"""
    return f"systemctl is-enabled {_quote(unite)}"


def build_dmesg_oom_cmd() -> str:
    """Journal du noyau, où le tueur de mémoire laisse ses traces.

    Volontairement SANS `| grep` ni redirection : filtrer côté serveur
    remplacerait le code retour de `dmesg` par celui de `grep`, qui vaut 1
    quand il ne trouve rien. « Aucun processus tué » deviendrait alors un
    échec de commande, donc un INDETERMINE, alors que c'est une excellente
    nouvelle qu'on veut afficher en vert. Le filtrage se fait au parsing
    (`parse_dmesg_oom`), où l'on garde le code retour intact.

    `sudo` : Ubuntu pose `kernel.dmesg_restrict=1` par défaut, donc le journal
    du noyau est illisible pour un compte ordinaire. Sans lui, la vérification
    la plus utile du lot — « le conteneur a-t-il été tué faute de mémoire ? » —
    rendrait « indéterminé » sur la plupart des serveurs.
    """
    return "sudo dmesg -T"


def build_du_logs_docker_cmd() -> str:
    """Taille des fichiers `-json.log`, du plus gros au plus petit.

    `sudo` : /var/lib/docker est en 0710 root:root. Appartenir au groupe
    `docker` donne accès au démon, pas à ses fichiers — sans sudo, `du`
    ne renvoie que des « Permission denied ».
    """
    # `sh -c` : le glob doit être développé PAR root. Sinon c'est le shell de
    # l'utilisateur qui le développe, ne peut pas lister le dossier et laisse le
    # motif littéral (« No such file or directory »). Sans `-json.log` (pilote
    # `local`), `du` n'écrit rien sur stdout : sortie vide = zéro log, la
    # plainte de `du` (stderr) n'est pas lue.
    return ("sudo sh -c 'du -sh /var/lib/docker/containers/*/*-json.log'"
            " | sort -rh | head -n 20")


def build_compose_ls_cmd() -> str:
    """Projets compose actuellement lancés (format JSON, stable et documenté)."""
    return "docker compose ls --format json"


def build_du_services_cmd(dossier_stacks: str) -> str:
    """Taille de chaque dossier de stack, en OCTETS (brique 71).

    `-b` plutôt que `-h` : un seuil se compare à un nombre, et repasser par les
    multiplicateurs de `taille_en_octets` pour retrouver ce que `du` savait déjà
    n'ajouterait que des arrondis. L'affichage, lui, repasse par
    `taille_lisible` — l'utilisateur ne lit jamais les octets bruts.

    `sudo` : les dossiers de stacks sont créés en root par les parcours
    (`sudo mkdir -p __STACKS_DIR__/…`). Sans lui, `du` ne rend que des
    « Permission denied » — la page Audit sait retomber sans sudo, et
    `parse_du_octets` exploite alors ce qui a pu être lu.
    """
    return f"sudo du -b --max-depth=1 {_quote(dossier_stacks)}"


def parse_du_octets(sortie: str, racine: str = "") -> list[tuple[str, int]]:
    """`du -sb --max-depth=1` → [(nom du service, octets)], du plus gros au plus petit.

    La ligne du dossier RACINE (le total) est écartée : elle ne désigne aucun
    service, et la garder mettrait toujours un faux « plus gros » en tête.

    Volontairement tolérante : `du` sort en code 1 dès qu'un sous-dossier lui
    est refusé, **après avoir imprimé tout le reste**. Comme le repli sans sudo
    de la page Audit provoque exactement ça, refuser une sortie partielle
    reviendrait à n'afficher jamais rien sur un compte non-root.
    """
    mesures: list[tuple[str, int]] = []
    cible = (racine or "").rstrip("/")
    for ligne in (sortie or "").splitlines():
        # `du` sépare la taille du chemin par une TABULATION ; un chemin peut
        # contenir des espaces, jamais une tabulation.
        octets_txt, _, chemin = ligne.partition("\t")
        chemin = chemin.strip().rstrip("/")
        if not chemin:
            continue
        try:
            octets = int(octets_txt.strip())
        except ValueError:
            continue                       # ligne d'erreur, en-tête, bruit
        if cible and chemin == cible:
            continue                       # le total du dossier de stacks
        nom = chemin.rsplit("/", 1)[-1]
        mesures.append((nom, octets))
    mesures.sort(key=lambda couple: couple[1], reverse=True)
    return mesures


def _quote(valeur: str) -> str:
    """Quoting POSIX minimal (la commande part sur un serveur Linux).

    `shlex.quote` importé localement au besoin ; ici on refuse simplement tout
    ce qui n'est pas un nom raisonnable, car ces valeurs viennent de la saisie
    utilisateur (nom de conteneur, domaine) et finissent dans un shell distant.
    """
    import shlex

    return shlex.quote((valeur or "").strip())


# ============================================================================
#                                  PARSEURS
# ============================================================================
# Aucun de ces parseurs ne lève : une sortie vide, tronquée ou d'un format
# inattendu rend une valeur neutre (liste vide, None). C'est le moteur qui
# décide ensuite, et l'absence d'information vaut INDETERMINE, pas « problème ».
def _lignes_df(sortie: str) -> list[LigneDf]:
    """Corps commun de `df -h` et `df -i`.

    Les quatre dernières colonnes numériques sont interprétées comme :
    total, utilisé, disponible, pourcentage.
    Le reste est conservé comme identifiant de cible.


    Le reste formant le point de montage : robuste si un montage
    contient un espace. En-tête et lignes incomplètes ignorés.
    """
    lignes: list[LigneDf] = []
    for brute in (sortie or "").splitlines():
        nue = brute.strip()
        if not nue or _RE_ENTETE_DF.search(nue):
            continue
        jetons = nue.split()
        if len(jetons) < 5:
            continue
        try:
            pct = int(jetons[-1].rstrip("%"))
        except ValueError:
            continue
        lignes.append(
            LigneDf(
                target=" ".join(jetons[:-4]),
                size=jetons[-4],
                used=jetons[-3],
                avail=jetons[-2],
                pct=pct,
            )
        )
    return lignes


def parse_df(sortie: str) -> list[LigneDf]:
    """Sortie de `build_df_cmd` → lignes d'occupation en espace.

    Déplacé ici depuis `modules/sante.py` (brique 06), qui continue de
    l'exporter : les briques 31 et 32 en avaient besoin toutes les deux, et un
    parseur de `df` recopié dans trois fichiers finit toujours par diverger.
    """
    return _lignes_df(sortie)


def parse_df_inodes(sortie: str) -> list[LigneDf]:
    """Sortie de `build_df_inodes_cmd` → lignes d'occupation en inodes.

    Même forme que `parse_df` — c'est `df` qui change de colonnes, pas de
    grammaire. Fonction distincte quand même : l'appelant doit savoir laquelle
    des deux il lit, et un `pct` d'inodes ne se compare pas à un `pct` d'espace.
    """
    return _lignes_df(sortie)


def pire_occupation(lignes: list[LigneDf]) -> LigneDf | None:
    """La ligne la plus remplie (celle qui décide du verdict). None si vide."""
    return max(lignes, key=lambda l: l.pct) if lignes else None


def parse_restart_count(sortie: str) -> int | None:
    """Sortie de `build_restart_count_cmd` → entier, ou None si illisible."""
    for ligne in (sortie or "").splitlines():
        nue = ligne.strip()
        if nue.isdigit():
            return int(nue)
    return None


def parse_restart_policies(sortie: str) -> list[PolitiqueConteneur]:
    """Sortie de `build_restart_policies_cmd` → (nom, politique) par conteneur.

    `docker inspect` préfixe les noms d'un « / » : il est retiré ici, une fois,
    plutôt que dans chaque affichage. Une politique vide vaut « no » — c'est ce
    que Docker écrit pour un conteneur créé sans `restart:`.
    """
    politiques: list[PolitiqueConteneur] = []
    for ligne in (sortie or "").splitlines():
        jetons = ligne.strip().split()
        if not jetons:
            continue
        nom = jetons[0].lstrip("/")
        if not nom:
            continue
        politique = jetons[1].strip() if len(jetons) > 1 else "no"
        politiques.append(PolitiqueConteneur(nom=nom, politique=politique or "no"))
    return politiques


def parse_enddate(sortie: str) -> datetime | None:
    """`notAfter=Jul 30 08:15:00 2026 GMT` → datetime **naïf en UTC**.

    Les certificats sont toujours datés en GMT par OpenSSL (le suffixe fait
    partie du format, pas de l'information). On le retire et on garde un
    datetime naïf : la comparaison se fait ensuite avec `datetime.utcnow()`,
    donc dans le même repère. Passer par le fuseau local ici ferait varier le
    nombre de jours selon l'heure d'été, pour rien.
    """
    correspondance = _RE_ENDDATE.search(sortie or "")
    if correspondance is None:
        return None
    brut = correspondance.group("date").strip()
    # Retire le fuseau final (« GMT », « UTC ») et compacte les espaces doubles
    # de `openssl` sur les jours à un chiffre (« Apr  3 »).
    brut = re.sub(r"\s+(GMT|UTC)$", "", brut, flags=re.IGNORECASE)
    brut = " ".join(brut.split())
    # Mois anglais traduits à la main : `%b` suit la langue du PC, et sous
    # Linux Qt applique celle du bureau (« juil. ») — la date d'OpenSSL,
    # toujours en anglais, n'était alors jamais lue (relecture bêta lot 4, M7).
    morceaux = brut.split(" ", 1)
    mois = _MOIS_OPENSSL.get(morceaux[0].casefold()) if len(morceaux) == 2 else None
    if mois is None:
        return None
    try:
        return datetime.strptime(f"{mois:02d} {morceaux[1]}", _FORMAT_ENDDATE)
    except ValueError:
        return None


def jours_restants(fin: datetime | None, maintenant: datetime | None = None) -> int | None:
    """Jours avant expiration. **Négatif si le certificat est déjà expiré.**

    Différence de DATES et non d'instants : « il reste 5 jours » doit vouloir
    dire la même chose qu'on regarde le matin ou le soir, sinon le seuil de 7
    jours bascule tout seul en cours de journée. Un certificat expiré rend un
    nombre négatif — surtout pas 0, qui se lirait « expire aujourd'hui ».
    """
    if fin is None:
        return None
    # `utcnow()` est déprécié depuis Python 3.12 : on prend l'heure UTC
    # consciente du fuseau, puis on retire le fuseau pour rester dans le même
    # repère naïf que `parse_enddate` (les dates OpenSSL sont toujours en GMT).
    reference = maintenant or datetime.now(timezone.utc).replace(tzinfo=None)
    return (fin.date() - reference.date()).days


def taille_en_octets(texte: str) -> int | None:
    """« 2.4G », « 180M », « 4.0K » → octets. None si illisible."""
    correspondance = _RE_TAILLE.match((texte or "").strip())
    if correspondance is None:
        return None
    try:
        nombre = float(correspondance.group(1).replace(",", "."))
    except ValueError:
        return None
    return int(nombre * _UNITES.get(correspondance.group(2).upper(), 1))


def taille_lisible(octets: float | None) -> str:
    """Taille lisible (règle commune de `core/tailles.py`) ; « ? » si inconnue."""
    from core.tailles import taille_lisible as _commune
    return _commune(octets, "?")


def parse_journal_usage(sortie: str) -> int | None:
    """`journalctl --disk-usage` → octets occupés. None si illisible."""
    correspondance = _RE_JOURNAL_USAGE.search(sortie or "")
    if correspondance is None:
        return None
    return taille_en_octets(f"{correspondance.group(1)}{correspondance.group(2)}")


def parse_daemon_json(sortie: str) -> EtatDaemonJson:
    """Lit `/etc/docker/daemon.json` → état de la rotation des logs.

    Quatre issues distinctes, parce qu'elles appellent quatre réponses
    différentes : fichier absent (on peut l'écrire), vide (idem), invalide (on
    ne touche à RIEN et on renvoie l'utilisateur vers son fichier), ou présent
    sans `log-opts` (on complète en gardant les clés existantes).
    """
    texte = (sortie or "").strip()
    if not texte or MARQUEUR_ABSENT in texte:
        return EtatDaemonJson(etat="absent")
    try:
        contenu = json.loads(texte)
    except (json.JSONDecodeError, ValueError):
        return EtatDaemonJson(etat="invalide")
    if not isinstance(contenu, dict):
        return EtatDaemonJson(etat="invalide")
    if not contenu:
        return EtatDaemonJson(etat="vide", contenu={})
    options = contenu.get("log-opts")
    if not isinstance(options, dict) or not options.get("max-size"):
        return EtatDaemonJson(etat="sans_log_opts", contenu=contenu)
    return EtatDaemonJson(
        etat="correct",
        max_size=str(options.get("max-size", "")),
        max_file=str(options.get("max-file", "")),
        contenu=contenu,
    )


def parse_systemctl(sortie: str) -> str:
    """`is-active` / `is-enabled` → le mot rendu (« active », « disabled »…).

    Sortie vide → chaîne vide. Le code retour, lui, est traité par `evaluer` :
    `is-enabled` rend 1 pour « disabled », ce qui n'est pas une erreur mais une
    réponse — d'où le `motif_ok` explicite des règles qui l'utilisent.
    """
    for ligne in (sortie or "").splitlines():
        nue = ligne.strip()
        if nue:
            return nue.split()[0]
    return ""


def parse_dmesg_oom(sortie: str) -> list[str]:
    """Lignes OOM → noms des processus tués (dans l'ordre d'apparition)."""
    noms: list[str] = []
    for correspondance in _RE_OOM.finditer(sortie or ""):
        nom = correspondance.group("nom").strip()
        if nom:
            noms.append(nom)
    return noms


def parse_du_logs(sortie: str) -> list[FichierLog]:
    """Sortie de `build_du_logs_docker_cmd` → fichiers de log mesurés.

    Trié du plus gros au plus petit (le `sort -rh` distant peut manquer si la
    commande a été recomposée ailleurs : on ne s'en remet pas au shell).
    """
    fichiers: list[FichierLog] = []
    for ligne in (sortie or "").splitlines():
        jetons = ligne.strip().split(None, 1)
        if len(jetons) < 2:
            continue
        octets = taille_en_octets(jetons[0])
        if octets is None:
            continue
        fichiers.append(
            FichierLog(chemin=jetons[1].strip(), taille_lisible=jetons[0], octets=octets)
        )
    return sorted(fichiers, key=lambda f: f.octets, reverse=True)


def parse_ss_ports(sortie: str) -> list[PortEcoute]:
    """`ss -lntp` → ports en écoute. Lignes non-LISTEN et en-tête ignorés."""
    ports: list[PortEcoute] = []
    for ligne in (sortie or "").splitlines():
        nue = ligne.strip()
        correspondance = _RE_SS.match(nue)
        if correspondance is None:
            continue
        processus = _RE_SS_PROCESSUS.search(nue)
        ports.append(
            PortEcoute(
                adresse=correspondance.group("adresse"),
                port=int(correspondance.group("port")),
                processus=processus.group("nom") if processus else "",
            )
        )
    return ports


# « Status: inactive », ou « État : inactif » (espace insécable) quand ufw est
# traduit (paquet de langue installé, ou Debian) — relecture bêta lot 4, G1.
_RE_UFW_INACTIF = re.compile(
    r"(?im)^\s*(?:status|[ée]tat)\s*:\s*(?:inactive|inactif)\s*$")


def ufw_inactif(sortie) -> bool:
    """`ufw status` dit-il que le pare-feu est éteint ? (anglais ou français)"""
    return _RE_UFW_INACTIF.search(str(sortie or "")) is not None


def parse_ufw_ports(sortie: str) -> list[int]:
    """`ufw status numbered` → ports TCP explicitement autorisés.

    Les règles nommées (« OpenSSH ») n'ont pas de numéro de port : elles sont
    ignorées ici, ce qui est volontaire — l'audit ne signale QUE des ports
    ouverts sans conteneur derrière, et se taire sur ce qu'il ne comprend pas
    vaut mieux qu'accuser une règle légitime.
    """
    ports: list[int] = []
    for ligne in (sortie or "").splitlines():
        correspondance = _RE_UFW.match(ligne.strip())
        if correspondance is None:
            continue
        cible = correspondance.group("cible")
        numero = cible.split("/")[0]
        if numero.isdigit():
            valeur = int(numero)
            if valeur not in ports:
                ports.append(valeur)
    return sorted(ports)


def parse_ports_publies(sortie: str) -> list[int]:
    """Ports HÔTE publiés par Docker (`docker ps --format '{{.Ports}}'`).

    Les plages (« 0.0.0.0:80-81->80-81/tcp ») sont développées : sans ça,
    l'audit croirait le port 81 orphelin dans UFW.
    """
    ports: list[int] = []
    for correspondance in _RE_PORT_PUBLIE.finditer(sortie or ""):
        debut = int(correspondance.group("port"))
        fin = int(correspondance.group("fin") or debut)
        for valeur in range(debut, max(debut, fin) + 1):
            if valeur not in ports:
                ports.append(valeur)
    return sorted(ports)


def parse_compose_ls(sortie: str) -> list[ProjetCompose]:
    """`docker compose ls --format json` → projets actifs. Illisible → []."""
    try:
        donnees = json.loads((sortie or "").strip() or "[]")
    except (json.JSONDecodeError, ValueError):
        return []
    if not isinstance(donnees, list):
        return []
    projets: list[ProjetCompose] = []
    for item in donnees:
        if not isinstance(item, dict):
            continue
        nom = str(item.get("Name", "") or "")
        if not nom:
            continue
        projets.append(
            ProjetCompose(
                nom=nom,
                statut=str(item.get("Status", "") or ""),
                fichier=str(item.get("ConfigFiles", "") or ""),
            )
        )
    return projets


def parse_sshd_config(sortie: str) -> dict[str, str]:
    """`sshd -T` (ou un `grep` de `sshd_config`) → dictionnaire clé → valeur.

    Les clés sont ramenées en minuscules : `sshd -T` les écrit ainsi, un
    `sshd_config` écrit à la main non.
    """
    reglages: dict[str, str] = {}
    for ligne in (sortie or "").splitlines():
        nue = ligne.strip()
        if not nue or nue.startswith("#"):
            continue
        jetons = nue.replace("=", " ").split(None, 1)
        if len(jetons) < 2:
            continue
        reglages.setdefault(jetons[0].lower(), jetons[1].strip())
    return reglages


# ============================================================================
#                       MESURES NOMMÉES (pour les seuils)
# ============================================================================
# Une `Verification` (brique 31) ou une règle (brique 32) exprime son seuil en
# texte — « disque>90 », « jours<7 » — et c'est `evaluer` qui va chercher la
# mesure correspondante dans cette table. Le contenu des deux briques reste
# ainsi de la DONNÉE : ajouter une vérification ne demande pas de code.
def _mesure_disque(sortie: str) -> float | None:
    pire = pire_occupation(parse_df(sortie))
    return float(pire.pct) if pire else None


def _mesure_inodes(sortie: str) -> float | None:
    pire = pire_occupation(parse_df_inodes(sortie))
    return float(pire.pct) if pire else None


def _mesure_redemarrages(sortie: str) -> float | None:
    valeur = parse_restart_count(sortie)
    return float(valeur) if valeur is not None else None


def _mesure_jours(sortie: str) -> float | None:
    valeur = jours_restants(parse_enddate(sortie))
    return float(valeur) if valeur is not None else None


def _mesure_taille_log_mo(sortie: str) -> float | None:
    fichiers = parse_du_logs(sortie)
    if fichiers:
        return fichiers[0].mega_octets
    # Sortie vide = aucun `-json.log` sur le serveur : mesure connue, égale à 0.
    return 0.0 if not (sortie or "").strip() else None


def _mesure_journal_go(sortie: str) -> float | None:
    octets = parse_journal_usage(sortie)
    return octets / _UNITES["G"] if octets is not None else None


def _mesure_oom(sortie: str) -> float | None:
    # Toujours définie (0 = aucun processus tué), pour que « pas d'OOM » soit
    # une piste ÉCARTÉE et non un indéterminé.
    return float(len(parse_dmesg_oom(sortie)))


MESURES = {
    "disque": _mesure_disque,
    "inodes": _mesure_inodes,
    "redemarrages": _mesure_redemarrages,
    "jours": _mesure_jours,
    "taille_log_mo": _mesure_taille_log_mo,
    "journal_go": _mesure_journal_go,
    "oom": _mesure_oom,
}


def _comparer(valeur: float, operateur: str, reference: float) -> bool:
    if operateur == ">":
        return valeur > reference
    if operateur == ">=":
        return valeur >= reference
    if operateur == "<":
        return valeur < reference
    return valeur <= reference


# ============================================================================
#                      MOTEUR D'INTERPRÉTATION (jugement)
# ============================================================================
def evaluer(sortie: str, code: int, motif_probleme: str = "", motif_ok: str = "",
            seuil: str = "", pour_information: bool = False,
            libelle_motif: str = "", codes_valides: tuple[int, ...] = (0,),
            etat_vide: str = "") -> Verdict:
    """Interprète une sortie de commande → `Verdict`.

    L'ordre des tests n'est pas indifférent :

    1. **code retour inattendu → INDETERMINE**, et rien d'autre. Par défaut seul
       0 est attendu. Certaines commandes utilisent cependant leur code retour
       pour porter une réponse normale : `systemctl is-active` rend notamment 3
       pour « inactive » et 4 pour « unknown ». L'appelant les déclare alors
       explicitement dans `codes_valides`. Un refus de droits ou une commande
       absente restent des trous d'information, jamais une panne inventée.
    2. **sortie vide → INDETERMINE** : il n'y a rien à lire, donc rien à
       conclure. (Les vérifications dont l'absence de sortie EST la réponse
       portent un seuil — voir `oom`, toujours défini.)
    3. **seuil** s'il y en a un : la mesure décide seule, les motifs ne sont pas
       consultés. Une mesure introuvable rend INDETERMINE.
    4. `motif_probleme` trouvé → CONFIRMEE ; `motif_ok` trouvé → ECARTEE.
    5. aucun des deux → SUSPECTE : on a lu quelque chose, on n'en tire rien.

    `pour_information` court-circuite tout cela : la vérification rend
    INFORMATIF, quoi que contienne la sortie (voir la note sur cet état, en tête
    de fichier). Son motif ne sert alors plus qu'à **surligner** les lignes
    notables dans l'extrait, et `libelle_motif` dit en français ce qu'on a
    cherché — pour que le lecteur puisse conclure lui-même « j'ai bien une
    erreur, mais ce n'est pas mon problème ».

    Un motif de regex invalide est ignoré (jamais d'exception) : le contenu des
    deux briques est de la donnée, et une coquille dans une regex ne doit pas
    faire tomber un diagnostic entier.
    """
    codes_acceptes = tuple(codes_valides or (0,))
    if pour_information and code in codes_acceptes:
        return _verdict_informatif(sortie or "", motif_probleme, libelle_motif)
    if code not in codes_acceptes:
        return Verdict(
            INDETERMINE,
            f"la commande n'a pas abouti (code {code}) — information indisponible, "
            "pas un problème constaté",
        )

    texte = sortie or ""
    seuil = (seuil or "").strip()

    if seuil:
        return _evaluer_seuil(texte, seuil)

    if not texte.strip() and etat_vide in ETATS:
        return Verdict(etat_vide, "aucune sortie : cette absence constitue la réponse")
    if not texte.strip():
        return Verdict(INDETERMINE, "aucune sortie : rien à interpréter")

    if motif_probleme and _cherche(motif_probleme, texte):
        return Verdict(CONFIRMEE, "le motif recherché est présent dans la sortie")
    if motif_ok and _cherche(motif_ok, texte):
        return Verdict(ECARTEE, "la sortie porte le signe que tout est normal")
    return Verdict(SUSPECTE, "sortie lisible mais sans signe franc : à regarder")


def _verdict_informatif(sortie: str, motif: str, libelle_motif: str) -> Verdict:
    """Verdict d'une vérification qui montre au lieu de juger.

    Le résumé nomme **ce qu'on a cherché**, en français, et dit que le trouver
    ne désigne pas la panne. C'est la phrase qui permet à quelqu'un qui débute
    de se dire « j'ai bien une erreur, mais ce n'est pas mon problème » — au
    lieu de partir sur une fausse piste parce qu'une ligne rouge l'a impressionné.
    """
    cherche = libelle_motif or "les lignes notables"
    if not sortie.strip():
        return Verdict(INFORMATIF, "aucune sortie : rien à montrer ici")
    marquees = _lignes_marquees(motif, sortie.splitlines(), 0)
    if not marquees:
        return Verdict(
            INFORMATIF,
            f"rien à signaler dans cet extrait : on y a cherché {cherche}, "
            "sans en trouver",
        )
    nombre = len(marquees)
    return Verdict(
        INFORMATIF,
        f"{nombre} ligne{_s(nombre)} surlignée{_s(nombre)} ci-dessous : "
        f"on a cherché {cherche}. Ce n'est PAS un verdict — un journal en "
        "contient presque toujours, et cette vérification ne sait pas si ces "
        "lignes-là ont un rapport avec ce que vous constatez. Elles ne comptent "
        "pour une piste que si leur heure et leur contenu collent à votre panne",
    )


def _evaluer_seuil(sortie: str, seuil: str) -> Verdict:
    """Applique un seuil nommé (« disque>90 ») à une sortie."""
    correspondance = _RE_SEUIL.match(seuil)
    if correspondance is None:
        return Verdict(INDETERMINE, f"seuil illisible : « {seuil} »")
    mesure = MESURES.get(correspondance.group("mesure"))
    if mesure is None:
        return Verdict(INDETERMINE, f"mesure inconnue : « {seuil} »")
    try:
        valeur = mesure(sortie)
    except Exception:  # noqa: BLE001 — un parseur ne doit jamais faire tomber une page
        valeur = None
    if valeur is None:
        return Verdict(INDETERMINE, "la valeur n'a pas pu être lue dans la sortie")
    reference = float(correspondance.group("valeur"))
    depasse = _comparer(valeur, correspondance.group("op"), reference)
    nombre = f"{valeur:.0f}" if float(valeur).is_integer() else f"{valeur:.1f}"
    return Verdict(
        CONFIRMEE if depasse else ECARTEE,
        f"valeur mesurée : {nombre} (seuil {seuil})",
        mesure=valeur,
    )


def extrait_pertinent(sortie: str, motif: str = "", lignes_max: int = 25,
                      contexte: int = 1) -> str:
    """Tronque une sortie verbeuse **sans jeter la preuve**.

    Garder les 25 premières lignes est le bon réflexe pour `docker ps` ou `df`,
    où l'entête porte le sens. C'est le mauvais pour un journal : `journalctl`
    rend les dernières lignes dans l'ordre chronologique, donc l'incident est à
    la fin — on affichait alors le bruit du dernier démarrage pendant que les
    lignes `level=error` qui déclenchent le verdict tombaient dans la
    troncature. Une page qui conclut « problème confirmé » en montrant une
    sortie où rien ne cloche est pire que muette : elle décrédibilise le
    diagnostic (constaté le 28/07/2026 sur `journal_docker`).

    Donc : les lignes qui **correspondent à `motif`** sont retenues d'abord, avec
    `contexte` lignes autour ; le budget restant va au début de la sortie ; les
    trous sont annoncés. Sans motif — ou si aucune ligne ne correspond — on
    retombe sur le comportement historique (le début).
    """
    lignes = (sortie or "").rstrip().splitlines()
    if len(lignes) <= lignes_max:
        return "\n".join(lignes)

    marquees = _lignes_marquees(motif, lignes, contexte)
    if not marquees:
        reste = len(lignes) - lignes_max
        return "\n".join(lignes[:lignes_max]
                         + [f"… ({reste} ligne{_s(reste)} de plus)"])

    # Si les lignes marquées débordent déjà du budget, on garde les plus
    # récentes : dans un journal, c'est le dernier incident qui compte.
    retenues = set(sorted(marquees)[-lignes_max:])
    budget = lignes_max - len(retenues)
    for rang in range(len(lignes)):
        if budget <= 0:
            break
        if rang not in retenues:
            retenues.add(rang)
            budget -= 1

    morceaux: list[str] = []
    precedent = -1
    for rang in sorted(retenues):
        saut = rang - precedent - 1
        if saut > 0:
            morceaux.append(f"… ({saut} ligne{_s(saut)} masquée{_s(saut)})")
        morceaux.append(lignes[rang])
        precedent = rang
    saut = len(lignes) - precedent - 1
    if saut > 0:
        morceaux.append(f"… ({saut} ligne{_s(saut)} masquée{_s(saut)})")
    return "\n".join(morceaux)


def _lignes_marquees(motif: str, lignes: list[str], contexte: int) -> set[int]:
    """Indices des lignes correspondant à `motif`, élargis de `contexte`."""
    if not motif:
        return set()
    try:
        expression = re.compile(motif, re.IGNORECASE)
    except re.error:
        return set()
    marquees: set[int] = set()
    for rang, ligne in enumerate(lignes):
        if expression.search(ligne):
            debut = max(0, rang - contexte)
            fin = min(len(lignes), rang + contexte + 1)
            marquees.update(range(debut, fin))
    return marquees


def _cherche(motif: str, texte: str) -> bool:
    """`re.search` tolérant : une regex invalide ne trouve rien, sans lever."""
    try:
        return re.search(motif, texte, re.IGNORECASE | re.MULTILINE) is not None
    except re.error:
        return False


def synthese(verdicts) -> tuple[int, int, int, int]:
    """(confirmées, suspectes, écartées, indéterminées) — la ligne de tête."""
    etats = [v.etat for v in verdicts]
    return (
        etats.count(CONFIRMEE),
        etats.count(SUSPECTE),
        etats.count(ECARTEE),
        etats.count(INDETERMINE),
    )


def compter_informatifs(verdicts) -> int:
    """Les vérifications qui ne jugent pas — hors des quatre compteurs."""
    return [v.etat for v in verdicts].count(INFORMATIF)


def niveau_synthese(verdicts) -> str:
    """Niveau brique 24 de l'ensemble : une seule piste confirmée suffit."""
    etats = [v.etat for v in verdicts]
    if CONFIRMEE in etats:
        return "probleme"
    if SUSPECTE in etats or INDETERMINE in etats:
        return "info"
    if not etats or all(etat == INFORMATIF for etat in etats):
        # Rien que de l'informatif : on n'a écarté aucune piste, donc pas de
        # vert — annoncer « tout va bien » sur la foi d'un extrait de journal
        # serait exactement le travers qu'INFORMATIF corrige.
        return "info"
    return "reussite"


def texte_synthese(verdicts) -> str:
    """« 2 pistes confirmées, 1 suspecte, 5 écartées » — sans les zéros.

    Les vérifications informatives sont comptées **à part** : sans elles, six
    vérifications qui totalisent quatre ressemblerait à un bug.
    """
    confirmees, suspectes, ecartees, indetermines = synthese(verdicts)
    informatifs = compter_informatifs(verdicts)
    morceaux = []
    if confirmees:
        morceaux.append(f"{confirmees} piste{_s(confirmees)} confirmée{_s(confirmees)}")
    if suspectes:
        morceaux.append(f"{suspectes} suspecte{_s(suspectes)}")
    if ecartees:
        morceaux.append(f"{ecartees} écartée{_s(ecartees)}")
    if indetermines:
        morceaux.append(f"{indetermines} indéterminée{_s(indetermines)}")
    if informatifs:
        morceaux.append(f"{informatifs} pour information")
    return ", ".join(morceaux) if morceaux else "aucune vérification"


def _s(nombre: int) -> str:
    return "s" if nombre > 1 else ""


# ---------------------------------------------------------------- audit (32)
def niveau_audit(verdict: str) -> str:
    """Verdict d'audit → niveau brique 24 (`info` / `reussite` / `probleme`)."""
    return _NIVEAU_PAR_VERDICT.get(verdict, "info")


@dataclass(frozen=True)
class StatutHttp:
    """Réponse HTTP d'un service publié (sortie de `build_http_status_cmd`)."""

    code: int = 0                    # code HTTP, 0 si aucune réponse (curl a échoué)
    temps: float | None = None       # durée totale en secondes, None si illisible
    erreur_curl: int | None = None   # code de sortie de curl (0 = requête aboutie)


_RE_HTTP_CODE = re.compile(r"HTTP\s+(\d{3})")
_RE_HTTP_TEMPS = re.compile(r"TEMPS\s+([\d.]+)")
_RE_HTTP_EXIT = re.compile(r"EXIT\s+(\d+)")


def parse_http_status(sortie: str) -> StatutHttp:
    """Sortie étiquetée `HTTP … TEMPS … EXIT …` → `StatutHttp`. Ne lève jamais.

    Un `HTTP 000` (curl n'a obtenu aucune réponse) et un token HTTP absent
    (curl introuvable, par ex.) valent tous deux `code = 0` : dans les deux cas
    aucune application n'a répondu, et le verdict est le même.
    """
    texte = sortie or ""
    m_code = _RE_HTTP_CODE.search(texte)
    m_temps = _RE_HTTP_TEMPS.search(texte)
    m_exit = _RE_HTTP_EXIT.search(texte)
    code = int(m_code.group(1)) if m_code else 0
    temps: float | None = None
    if m_temps:
        try:
            temps = float(m_temps.group(1))
        except ValueError:
            temps = None
    erreur_curl = int(m_exit.group(1)) if m_exit else None
    return StatutHttp(code=code, temps=temps, erreur_curl=erreur_curl)


# Codes de sortie de curl que l'on sait nommer (les autres → message générique).
_MESSAGES_CURL = {
    6: "nom de domaine introuvable (DNS)",
    7: "connexion refusée",
    28: "délai dépassé — aucune réponse",
    35: "échec de la connexion TLS",
    51: "certificat du serveur non vérifiable",
    60: "certificat TLS invalide ou expiré",
}


def message_curl(erreur_curl: int | None) -> str:
    """Code de sortie curl → phrase courte en français (cause de l'injoignable)."""
    if not erreur_curl:
        return ""
    return _MESSAGES_CURL.get(erreur_curl, "service injoignable")


def verdict_accessibilite(code: int, erreur_curl: int | None) -> str:
    """Code HTTP + code de sortie curl → verdict d'audit.

    RÈGLE CARDINALE (comme partout dans ce moteur) : une impossibilité de
    CONNEXION ne donne jamais « problème ». La commande s'exécute sur le SERVEUR,
    et une box domestique ne renvoie pas toujours vers l'intérieur une requête
    dirigée sur son IP publique (absence de « NAT hairpin ») : le service serait
    alors parfaitement joignable par les visiteurs tout en paraissant mort depuis
    le serveur. On dégrade donc en « non applicable », exactement comme la règle
    des certificats. Seule une VRAIE réponse HTTP permet de juger.

    - curl a échoué (DNS, connexion, TLS, délai) → **non applicable** : on ne
      peut pas conclure depuis le serveur (hairpin, ou service réellement à
      terre — c'est à Uptime Kuma / un test externe de trancher) ;
    - 2xx / 3xx → **conforme** : le service répond (une redirection est saine) ;
    - 401 / 403 / 429 → **conforme** : il répond, protégé par authentification ou
      limité en débit — c'est un service vivant, pas une panne ;
    - 5xx → **problème** : le proxy a répondu mais l'application derrière est en
      erreur (le cas « 502 derrière un certificat valide », que rien d'autre ne
      voit) ;
    - autres 4xx → **à améliorer** : il répond mais renvoie une erreur à la
      racine, ce qui peut être normal selon le service (404 d'une API, par ex.).
    """
    if erreur_curl:
        return NON_APPLICABLE
    if code in (401, 403, 429):
        return CONFORME
    if 200 <= code < 400:
        return CONFORME
    if 500 <= code < 600:
        return PROBLEME
    if 400 <= code < 500:
        return A_AMELIORER
    return NON_APPLICABLE


def verdict_certificat(jours: int | None) -> str:
    """Jours restants → verdict d'audit. None (domaine injoignable) → indéterminé.

    Un certificat expiré et un certificat à 3 jours donnent le même verdict —
    dans les deux cas, le navigateur hurle ou va hurler, et le geste est le même.
    """
    if jours is None:
        return NON_APPLICABLE
    if jours < CERT_JOURS_PROBLEME:
        return PROBLEME
    if jours < CERT_JOURS_AVERTISSEMENT:
        return A_AMELIORER
    return CONFORME


def synthese_audit(verdicts) -> tuple[int, int, int, int]:
    """(conformes, à améliorer, problèmes, non applicables)."""
    valeurs = list(verdicts)
    return (
        valeurs.count(CONFORME),
        valeurs.count(A_AMELIORER),
        valeurs.count(PROBLEME),
        valeurs.count(NON_APPLICABLE),
    )


def texte_synthese_audit(verdicts) -> str:
    """« 9 règles conformes, 3 à améliorer » — honnête, sans note sur 100.

    Pondérer douze règles hétérogènes pour en tirer un score serait arbitraire,
    et un serveur « à 100 % » n'existe pas : on compte, on ne note pas.
    """
    conformes, a_ameliorer, problemes, non_applicables = synthese_audit(verdicts)
    morceaux = []
    if conformes:
        morceaux.append(f"{conformes} règle{_s(conformes)} conforme{_s(conformes)}")
    if a_ameliorer:
        morceaux.append(f"{a_ameliorer} à améliorer")
    if problemes:
        morceaux.append(f"{problemes} problème{_s(problemes)}")
    if non_applicables:
        morceaux.append(f"{non_applicables} non applicable{_s(non_applicables)}")
    return ", ".join(morceaux) if morceaux else "aucune règle évaluée"


def niveau_synthese_audit(verdicts) -> str:
    """Niveau brique 24 de l'audit complet."""
    valeurs = list(verdicts)
    if PROBLEME in valeurs:
        return "probleme"
    if A_AMELIORER in valeurs:
        return "info"
    return "reussite" if valeurs else "info"
