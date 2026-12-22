"""core/coffre_installation.py — Mise en place du coffre hors-site.

Ce que le parcours « Mettre en place le coffre hors-site » écrit sur les deux
serveurs, en fonctions pures (ni Qt ni SSH), sauf `installer_envoi` qui
enchaîne quelques `run_async` et sert aussi à la page du coffre.

Rappel de l'architecture (voir `core/coffre_restic.py`) :

* second serveur : rest-server `--append-only --private-repos`, publié sur
  127.0.0.1 seulement, dans `<dossier>/` (compose, `donnees/`, mot de passe du
  dépôt pour le nettoyage local) ; compte `resticdrop` dont la clé n'ouvre que
  la redirection vers ce port ; nettoyage + contrôle par `/etc/cron.d` ;
* serveur principal : `~/.coffre-hors-site/` (clé du tunnel, identité du second
  serveur, accès rest-server, mot de passe du dépôt, binaire restic, réglages,
  éléments, script de nuit), une ligne de crontab entre marqueurs à part.

Tout est indépendant de la sauvegarde actuelle (local + rsync) : aucun fichier
ni réglage de celle-ci n'est lu ou écrit ici.
"""
from __future__ import annotations

import json
import posixpath
import re
import shlex
from dataclasses import dataclass, field, replace

from core import coffre_restic as cr
from core import coffre_scripts as cs
from core import chemins_serveur
from core.backup_distant import normaliser_hote_distant
from core.backup_storage import DOSSIER_COFFRE_RECU
from core.kuma import normaliser_url_push

# ============================================================================
#                                CONSTANTES
# ============================================================================
DOSSIER_SECOND_DEFAUT = "/srv/coffre-hors-site"
NOM_CONTENEUR_REST = "gs-coffre-rest-server"
FICHIER_REGLAGES = "reglages.json"       # sur le principal, lisible (pas de secret)
FICHIER_MDP_RECOPIE = "mdp-recopie"      # `<epoch>` : la case « rangé » a été cochée
CLE_TROUSSEAU_MDP = "coffre_hors_site_mdp_depot"

# Version d'essai envoyée par « Tester la liaison » : une série à part, que la
# rétention du second serveur fait vieillir comme les autres.
ELEMENT_ESSAI = "essai-liaison"

# Marqueurs écrits par les scripts et lus par l'appli (jamais montrés).
MARQUE_TUNNEL_KO = "COFFRE_TUNNEL_KO"
MARQUE_DEPOT_CREE = "COFFRE_DEPOT_CREE"
MARQUE_DEPOT_EXISTANT = "COFFRE_DEPOT_EXISTANT"
MARQUE_VERSION = "COFFRE_VERSION"
MARQUE_SUPPRESSION_REFUSEE = "COFFRE_SUPPRESSION_REFUSEE"
MARQUE_SUPPRESSION_ACCEPTEE = "COFFRE_SUPPRESSION_ACCEPTEE"
MARQUE_VERSION_PRESENTE = "COFFRE_VERSION_PRESENTE"
MARQUE_MDP_ABSENT = "COFFRE_MDP_ABSENT"
MARQUE_JQ_ABSENT = "COFFRE_JQ_ABSENT"
MARQUE_MDP_REFUSE = "COFFRE_MDP_REFUSE"   # le dépôt existe mais ne s'ouvre pas avec ce mot de passe
CODE_MDP_REFUSE = cr.CODE_MAUVAIS_MDP     # 12, le code de restic lui-même
# Mot de passe saisi, pas encore vérifié : jamais dans le fichier définitif.
FICHIER_MDP_ESSAI = "mdp-depot.essai"


# ============================================================================
#                                  RÉGLAGES
# ============================================================================
@dataclass(frozen=True)
class ReglagesCoffre:
    """Réglages du coffre, rangés sur le PRINCIPAL (`reglages.json`) pour que
    tout PC lise la même chose. Aucun secret dedans."""

    host: str                                   # adresse du second serveur VUE DU PRINCIPAL
    port: int = 22
    dossier_second: str = DOSSIER_SECOND_DEFAUT
    horaire_envoi: tuple[int, int] = cs.HEURE_ENVOI_DEFAUT
    horaire_nettoyage: tuple[int, int] = cs.HEURE_NETTOYAGE_DEFAUT
    retention: cr.Retention = field(default_factory=cr.Retention)
    limite_envoi_kio: int = 0
    url_kuma: str = ""

    @property
    def cible(self) -> cr.CibleCoffre:
        return cr.CibleCoffre(self.host, self.port)


FORMAT_REGLAGES = 1


def valider_port(valeur) -> int:
    try:
        port = int(str(valeur).strip())
    except (TypeError, ValueError):
        raise ValueError("Le port SSH doit être un nombre.") from None
    if not 1 <= port <= 65535:
        raise ValueError("Le port SSH doit être compris entre 1 et 65535.")
    return port


def valider_dossier_second(valeur) -> str:
    """Dossier du coffre sur le second serveur. Règle unique
    (core/chemins_serveur.py, usage COFFRE_SECOND) : chemin absolu sans espace
    (il finit dans des scripts et dans le compose), hors des arborescences
    système, ni dossier trop large ni dossier personnel."""
    brut = cr._normaliser(valeur) or DOSSIER_SECOND_DEFAUT
    return chemins_serveur.valider(brut, chemins_serveur.COFFRE_SECOND)


def avertissement_nom_dossier(dossier) -> str:
    """Phrase d'avertissement si le dossier du coffre ne s'appelle pas
    `coffre-hors-site`, "" sinon. Les pages qui parcourent le dossier des
    sauvegardes du second serveur (taille, liste des archives, audit) ne
    reconnaissent le coffre (root, 700, illisible pour le compte SSH) qu'à ce
    nom : ailleurs, elles le prendraient pour un dossier illisible."""
    nom = posixpath.basename(posixpath.normpath(str(dossier or "")))
    if nom == DOSSIER_COFFRE_RECU:
        return ""
    return (
        f"Le dossier ne s'appelle pas « {DOSSIER_COFFRE_RECU} ». S'il se trouve dans le "
        "dossier des sauvegardes du second serveur, les pages Sauvegardes et Audit de ce "
        "serveur ne le reconnaîtront pas : sa taille s'afficherait « — » et la liste des "
        f"archives serait jugée incomplète. Nommez-le plutôt « …/{DOSSIER_COFFRE_RECU} »."
    )


def _horaire(brut, defaut: tuple[int, int]) -> tuple[int, int]:
    try:
        heure, minute = int(brut[0]), int(brut[1])
    except (TypeError, ValueError, IndexError, KeyError):
        return defaut
    if 0 <= heure <= 23 and 0 <= minute <= 59:
        return heure, minute
    return defaut


def reglages_depuis_dict(brut) -> ReglagesCoffre:
    """Lecture tolérante : un champ abîmé reprend sa valeur par défaut, sauf
    l'adresse, sans laquelle rien ne peut marcher (ValueError)."""
    if not isinstance(brut, dict):
        raise ValueError("Réglages du coffre illisibles.")
    host = normaliser_hote_distant(cr._normaliser(brut.get("host")))
    if not host:
        raise ValueError("Adresse du second serveur absente des réglages.")
    try:
        port = valider_port(brut.get("port", 22))
    except ValueError:
        port = 22
    try:
        dossier = valider_dossier_second(brut.get("dossier_second"))
    except ValueError:
        dossier = DOSSIER_SECOND_DEFAUT
    try:
        limite = max(0, int(brut.get("limite_envoi_kio") or 0))
    except (TypeError, ValueError):
        limite = 0
    return ReglagesCoffre(
        host=host,
        port=port,
        dossier_second=dossier,
        horaire_envoi=_horaire(brut.get("horaire_envoi"), cs.HEURE_ENVOI_DEFAUT),
        horaire_nettoyage=_horaire(brut.get("horaire_nettoyage"), cs.HEURE_NETTOYAGE_DEFAUT),
        retention=cr.valider_retention(brut.get("retention")),
        limite_envoi_kio=limite,
        url_kuma=normaliser_url_push(brut.get("url_kuma")) or "",
    )


def reglages_en_dict(reglages: ReglagesCoffre) -> dict:
    return {
        "format": FORMAT_REGLAGES,
        "host": reglages.host,
        "port": reglages.port,
        "dossier_second": reglages.dossier_second,
        "horaire_envoi": list(reglages.horaire_envoi),
        "horaire_nettoyage": list(reglages.horaire_nettoyage),
        "retention": {
            "quotidiennes": reglages.retention.quotidiennes,
            "hebdomadaires": reglages.retention.hebdomadaires,
            "mensuelles": reglages.retention.mensuelles,
        },
        "limite_envoi_kio": reglages.limite_envoi_kio,
        "url_kuma": reglages.url_kuma,
    }


def lire_reglages(texte) -> ReglagesCoffre | None:
    """`reglages.json` du principal ; None si absent ou illisible."""
    brut = cr._nettoyer_sortie(texte).strip()
    if not brut:
        return None
    try:
        return reglages_depuis_dict(json.loads(brut))
    except ValueError:
        return None


def ecrire_reglages(reglages: ReglagesCoffre) -> str:
    """Contenu de `reglages.json` (envoyé par stdin avec
    `cr.build_ecrire_fichier_cmd(FICHIER_REGLAGES)`)."""
    return json.dumps(reglages_en_dict(reglages), ensure_ascii=False, indent=2) + "\n"


def avec_url_kuma(reglages: ReglagesCoffre, url) -> ReglagesCoffre:
    """Copie des réglages avec une adresse Kuma validée ("" = aucune)."""
    texte = cr._normaliser(url)
    if not texte:
        return replace(reglages, url_kuma="")
    propre = normaliser_url_push(texte)
    if not propre:
        raise ValueError(
            "Adresse Kuma invalide : collez l'adresse « Push » donnée par Uptime "
            "Kuma (elle commence par http:// ou https://)."
        )
    return replace(reglages, url_kuma=propre)


# ============================================================================
#                SECOND SERVEUR : RÉCEPTEUR (rest-server)
# ============================================================================
def compose_rest_server(dossier) -> str:
    """compose.yaml du récepteur. Publié sur 127.0.0.1 seulement : il n'est
    joignable que par le tunnel SSH du compte `resticdrop`."""
    d = valider_dossier_second(dossier)
    return (
        "# Coffre hors-site : récepteur des versions chiffrées (Gestionnaire Serveur)\n"
        "# --append-only : le serveur principal peut ajouter, jamais effacer.\n"
        "# --private-repos : chaque compte n'atteint que son propre dépôt.\n"
        "services:\n"
        "  rest-server:\n"
        f"    image: {cr.IMAGE_REST_SERVER}\n"
        f"    container_name: {NOM_CONTENEUR_REST}\n"
        "    restart: unless-stopped\n"
        "    ports:\n"
        f'      - "127.0.0.1:{cr.PORT_REST}:8000"\n'
        "    environment:\n"
        '      - "OPTIONS=--append-only --private-repos"\n'
        "    volumes:\n"
        f"      - {d}/donnees:/data\n"
    )


def build_preparer_recepteur_cmd(dossier) -> str:
    """Crée le dossier du coffre (root, 700) et écrit le compose. Ne démarre
    rien : le compte rest-server est écrit juste après, puis le service est
    (re)créé par `build_demarrer_recepteur_cmd`."""
    d = valider_dossier_second(dossier)
    q = shlex.quote
    script = (
        "set -e\n"
        "umask 077\n"
        # Pas de lien symbolique dans le chemin : `chmod 700` suivrait le lien
        # (vers /etc par exemple). Garde rejouée côté serveur.
        f"if [ \"$(realpath -m -- {q(d)})\" != {q(d)} ]; then\n"
        "    echo \"Refus : le dossier du coffre passe par un lien symbolique.\" >&2; exit 1\n"
        "fi\n"
        f"mkdir -p {q(d + '/donnees')}\n"
        f"chmod 700 {q(d)} {q(d + '/donnees')}\n"
        f"printf '%s' {q(compose_rest_server(d))} > {q(d + '/compose.yaml.tmp')}\n"
        f"mv -f {q(d + '/compose.yaml.tmp')} {q(d + '/compose.yaml')}"
    )
    return f"sudo sh -c {q(script)}"


def build_compte_rest_cmd(dossier, depot: str = "principal") -> str:
    """Écrit le compte rest-server (`.htpasswd`, bcrypt) avec l'outil fourni
    par l'image elle-même ; le mot de passe arrive sur l'ENTRÉE STANDARD
    (`htpasswd -i`), jamais en argument. `-c` : un seul compte, recréé à
    chaque passage (l'étape est rejouable)."""
    d = valider_dossier_second(dossier)
    if not cr._RE_UTILISATEUR.fullmatch(depot):
        raise ValueError("Nom de dépôt invalide.")
    return (
        f"sudo docker run --rm -i --entrypoint htpasswd "
        f"-v {shlex.quote(d + '/donnees:/data')} {cr.IMAGE_REST_SERVER} "
        f"-B -i -c /data/.htpasswd {shlex.quote(depot)}"
    )


def build_demarrer_recepteur_cmd(dossier) -> str:
    """(Re)crée le récepteur : il relit ainsi le compte qu'on vient d'écrire."""
    d = valider_dossier_second(dossier)
    return (
        f"sudo docker compose -f {shlex.quote(d + '/compose.yaml')} "
        "up -d --force-recreate"
    )


def build_recepteur_en_place_cmd(dossier) -> str:
    """Code 0 si le récepteur tourne (lecture sans sudo : `docker ps`)."""
    valider_dossier_second(dossier)
    return (
        f"docker ps --filter {shlex.quote('name=^' + NOM_CONTENEUR_REST + '$')} "
        "--format '{{.Names}}' "
        f"| grep -qx {NOM_CONTENEUR_REST}"
    )


def build_ecrire_mdp_second_cmd(dossier) -> str:
    """Mot de passe du dépôt sur le second serveur (pour son nettoyage local),
    depuis l'ENTRÉE STANDARD, root, chmod 600."""
    d = valider_dossier_second(dossier)
    q = shlex.quote
    script = (
        "umask 077 && "
        f"cat > {q(d + '/mdp-depot.tmp')} && "
        f"[ -s {q(d + '/mdp-depot.tmp')} ] && "
        f"mv -f {q(d + '/mdp-depot.tmp')} {q(d + '/mdp-depot')}"
    )
    return f"sudo sh -c {q(script)}"


# ============================================================================
#                SECOND SERVEUR : COMPTE DU TUNNEL (resticdrop)
# ============================================================================
def build_compte_tunnel_cmd(cle_publique) -> str:
    """Crée (ou complète) le compte `resticdrop` et REMPLACE son
    authorized_keys par la seule ligne du coffre (`cr.ligne_authorized_keys` :
    redirection vers 127.0.0.1:8000 et rien d'autre).

    Compte à part de `backupdrop` : l'étape « Créer le compte restreint » de
    la copie rsync réécrit tout l'authorized_keys de son compte et effacerait
    la clé du coffre. Shell `nologin` : la clé ne lance jamais de commande
    (`ssh -N`), comme le compte du tunnel PostgreSQL."""
    ligne = cr.ligne_authorized_keys(cle_publique)
    u = cr.UTILISATEUR_TUNNEL
    home = f"/home/{u}"
    q = shlex.quote
    script = (
        "set -e\n"
        'NOLOGIN="$(command -v nologin 2>/dev/null || echo /usr/sbin/nologin)"\n'
        f"id -u {u} >/dev/null 2>&1 || useradd --create-home --shell \"$NOLOGIN\" "
        f"--comment 'Compte restreint - tunnel du coffre hors-site' {u}\n"
        f"usermod --shell \"$NOLOGIN\" {u}\n"
        f"passwd --lock {u} >/dev/null\n"
        f"install -d -m 700 -o {u} -g {u} {q(home + '/.ssh')}\n"
        f"printf '%s' {q(ligne)} > {q(home + '/.ssh/authorized_keys')}\n"
        f"chown {u}:{u} {q(home + '/.ssh/authorized_keys')}\n"
        f"chmod 600 {q(home + '/.ssh/authorized_keys')}"
    )
    return f"sudo sh -c {q(script)}"


def build_lire_cle_tunnel_cmd() -> str:
    """Partie PUBLIQUE de la clé du tunnel, sur le principal."""
    return f"cat {cr._shell(cr.chemin(cr.FICHIER_CLE + '.pub'))}"


# ============================================================================
#                  PRINCIPAL : BINAIRE RESTIC VÉRIFIÉ
# ============================================================================
def script_installer_binaire() -> str:
    """Télécharge le binaire officiel de restic (dumps en flux), vérifie son
    empreinte SHA-256 publiée avec la version, puis le range dans
    `~/.coffre-hors-site/bin/restic`. Aucun droit root : tout reste dans le
    dossier du compte SSH. `set -e` : la moindre étape ratée arrête tout et
    l'ancien binaire (s'il existe) reste en place."""
    v = cr.VERSION_RESTIC
    url = cr.URL_PUBLICATION
    return (
        "set -e\n"
        "umask 077\n"
        f'mkdir -p "$HOME"/{cr.DOSSIER[2:]}/bin\n'
        f'cd "$HOME"/{cr.DOSSIER[2:]}/bin\n'
        'case "$(uname -m)" in\n'
        "  x86_64|amd64) A=amd64 ;;\n"
        "  aarch64|arm64) A=arm64 ;;\n"
        "  armv7l|armv6l) A=arm ;;\n"
        '  *) echo "Processeur non pris en charge : $(uname -m)" >&2; exit 1 ;;\n'
        "esac\n"
        f'F="restic_{v}_linux_$A.bz2"\n'
        f"curl -fsSL -o SHA256SUMS.tmp {url}/SHA256SUMS\n"
        f'curl -fsSL -o "$F" "{url}/$F"\n'
        '# Empreinte publiée avec la version : un fichier abîmé ou remplacé est refusé.\n'
        'grep " $F\\$" SHA256SUMS.tmp | sha256sum -c - >/dev/null\n'
        'bunzip2 -c "$F" > restic.tmp\n'
        "chmod 700 restic.tmp\n"
        "mv -f restic.tmp restic\n"
        'rm -f "$F" SHA256SUMS.tmp\n'
        "./restic version"
    )


def build_installer_binaire_cmd() -> str:
    return f"sh -c {shlex.quote(script_installer_binaire())}"


def build_binaire_en_place_cmd() -> str:
    """Code 0 si le binaire de la bonne version ET l'image sont présents."""
    version = re.escape(cr.VERSION_RESTIC)
    return (
        f"{cr._shell(cr.chemin(cr.BINAIRE))} version 2>/dev/null "
        f"| grep -q '^restic {version} ' && "
        f"docker image inspect {cr.IMAGE_RESTIC} >/dev/null 2>&1"
    )


# ============================================================================
#                       PRINCIPAL : DÉPÔT ET ESSAI
# ============================================================================
def build_mdp_present_cmd() -> str:
    """`oui` si le mot de passe du dépôt existe déjà sur le principal (il ne
    doit JAMAIS être remplacé : le dépôt deviendrait illisible)."""
    return f"[ -s {cr._shell(cr.chemin(cr.FICHIER_MDP_DEPOT))} ] && echo oui || echo non"


def build_relire_mdp_cmd() -> str:
    """Relit le mot de passe du dépôt pour l'afficher (case « rangé en lieu
    sûr » pas encore cochée) ou le recopier sur le second serveur réinstallé.
    Sortie jamais affichée ni écrite dans l'historique par l'appli."""
    return f"cat {cr._shell(cr.chemin(cr.FICHIER_MDP_DEPOT))}"


def build_mdp_recopie_cmd() -> str:
    """Note que la case « Je l'ai rangé en lieu sûr » a été cochée."""
    return cr.build_ecrire_fichier_cmd(FICHIER_MDP_RECOPIE)


def build_depot_second_existe_cmd(dossier, depot: str) -> str:
    """Écrit `oui` / `non` selon qu'un dépôt est déjà rangé sur le second
    serveur (fichier `config` du dépôt, dossier lisible par root seulement).

    Sert au « rebranchement » d'un principal reconstruit : le coffre est
    toujours là, c'est le mot de passe qui est perdu. Rien n'est affiché si
    `sudo` échoue (l'appelant le traite comme une erreur de lecture)."""
    d = valider_dossier_second(dossier)
    if not cr._RE_UTILISATEUR.fullmatch(depot):
        raise ValueError("Nom de dépôt invalide.")
    q = shlex.quote
    script = (
        f"if [ -f {q(d + '/donnees/' + depot + '/config')} ]; "
        "then echo oui; else echo non; fi"
    )
    return f"sudo sh -c {q(script)}"


def build_ecrire_mdp_essai_cmd() -> str:
    """Dépose (par stdin) un mot de passe À VÉRIFIER, à côté du définitif."""
    return cr.build_ecrire_fichier_cmd(FICHIER_MDP_ESSAI)


def build_depot_en_place_cmd() -> str:
    """Code 0 si le dépôt a été créé ET le mot de passe noté comme recopié
    (lecture des fichiers seulement, sans ouvrir le tunnel)."""
    return (
        f"[ -s {cr._shell(cr.chemin(cr.FICHIER_MDP_DEPOT))} ] && "
        f"[ -s {cr._shell(cr.chemin(FICHIER_MDP_RECOPIE))} ]"
    )


def _encadrer_tunnel(cible: cr.CibleCoffre, corps: str) -> str:
    """Ouvre le tunnel, exécute `corps`, le referme quoi qu'il arrive. Code 75
    si un envoi ou un rapatriement est en cours."""
    return (
        # Le même verrou que l'envoi : ouvrir un tunnel referme celui qui est
        # ouvert, donc couperait un envoi ou un rapatriement en cours.
        f"{cr.debut_script_verrou()}\n"
        # Accolades : l'ouverture est une liste, `if ! a; b` ne nierait que `a`.
        f"if ! {{ {cr.build_ouvrir_tunnel_cmd(cible)}; }}; then echo {MARQUE_TUNNEL_KO}; exit 1; fi\n"
        f"trap {shlex.quote(cr.build_fermer_tunnel_cmd(cible))} EXIT\n"
        f"{corps}"
    )


def script_init_depot(cible: cr.CibleCoffre) -> str:
    """Crée le dépôt, ou constate qu'il existe déjà et s'ouvre avec ce mot de
    passe (`cat config`). Rejouable : jamais de second `init` sur un dépôt."""
    lire = cr.commande_restic_hote(["cat", "config"])
    init = cr.build_init_cmd()
    corps = (
        f"if {lire} >/dev/null 2>&1; then echo {MARQUE_DEPOT_EXISTANT}; exit 0; fi\n"
        f"{init} >/dev/null || exit $?\n"
        f"echo {MARQUE_DEPOT_CREE}"
    )
    return _encadrer_tunnel(cible, corps)


def script_verifier_depot(cible: cr.CibleCoffre, essai: bool = False) -> str:
    """Ouvre le dépôt EXISTANT par le tunnel (`cat config`). Jamais d'`init` :
    un mauvais mot de passe ne doit pas pouvoir créer un second dépôt.

    `essai` : c'est le mot de passe saisi (`FICHIER_MDP_ESSAI`) qui est
    vérifié. Il ne prend la place du définitif qu'APRÈS avoir ouvert le
    dépôt, dans ce même script : une connexion perdue en route ne laisse
    jamais un mot de passe non vérifié là où les envois et l'étape suivante le
    prendraient pour bon. Un essai raté est retiré.

    Code : 0 ouvert, 12 mot de passe refusé, 75 coffre occupé, sinon celui de
    restic (récepteur arrêté, compte refusé, dépôt absent)."""
    fichier = FICHIER_MDP_ESSAI if essai else cr.FICHIER_MDP_DEPOT
    lire = cr.commande_restic_hote(["cat", "config"], fichier)
    q_essai = cr._shell(cr.chemin(FICHIER_MDP_ESSAI))
    q_final = cr._shell(cr.chemin(cr.FICHIER_MDP_DEPOT))
    garder = f"mv -f {q_essai} {q_final} || exit 1; " if essai else ""
    retirer = f"rm -f -- {q_essai}\n" if essai else ""
    corps = (
        f"{lire} >/dev/null 2>&1\n"
        "RC=$?\n"
        f'if [ "$RC" = 0 ]; then {garder}echo {MARQUE_DEPOT_EXISTANT}; exit 0; fi\n'
        f"{retirer}"
        f'[ "$RC" != {CODE_MDP_REFUSE} ] || echo {MARQUE_MDP_REFUSE}\n'
        'exit "$RC"'
    )
    return _encadrer_tunnel(cible, corps)


def build_verifier_depot_cmd(cible: cr.CibleCoffre, essai: bool = False) -> str:
    return f"sh -c {shlex.quote(script_verifier_depot(cible, essai))}"


def expliquer_verification(code, sortie) -> str:
    """Pourquoi le coffre existant ne s'est pas ouvert. Seul le code 12 de
    restic accuse le mot de passe : dire « mauvais mot de passe » quand le
    récepteur est arrêté ferait douter du bon."""
    texte = cr._nettoyer_sortie(sortie)
    if MARQUE_TUNNEL_KO in texte:
        return ("Le tunnel vers le second serveur ne s'ouvre pas : vérifiez l'adresse et le "
                "port, puis rejouez « Créer le compte du tunnel ».")
    if MARQUE_MDP_REFUSE in texte:
        return "Ce mot de passe n'ouvre pas le coffre existant. Vérifiez-le puis rejouez l'étape."
    if code == cr.CODE_DEJA_EN_COURS:
        return ("Le coffre est occupé (envoi ou rapatriement en cours) : rejouez l'étape "
                "quand ce sera terminé.")
    if code == cr.CODE_DEPOT_ABSENT:
        return ("Le récepteur répond, mais le coffre n'y est pas : vérifiez le dossier choisi "
                "dans « Choisir le second serveur ».")
    if code == -1:
        return "Connexion perdue ou délai dépassé pendant la vérification : rejouez l'étape."
    return ("Le récepteur du second serveur ne répond pas ou refuse le compte : rejouez "
            "« Installer le récepteur », puis cette étape. Le mot de passe n'est pas en cause.")


def script_lire_liste(cible: cr.CibleCoffre, version: str = "latest") -> str:
    """Relit dans le coffre la liste des applications (stdout = le JSON).
    Aucune liste au coffre : code de restic, non nul."""
    return _encadrer_tunnel(cible, cr.commande_lire_liste(version) + " 2>/dev/null")


def build_lire_liste_cmd(cible: cr.CibleCoffre, version: str = "latest") -> str:
    return f"sh -c {shlex.quote(script_lire_liste(cible, version))}"


def build_init_depot_cmd(cible: cr.CibleCoffre) -> str:
    return f"sh -c {shlex.quote(script_init_depot(cible))}"


def _commande_essai_suppression(variable_id: str) -> str:
    """`forget` de la version d'essai, que rest-server DOIT refuser.

    Seule exception volontaire à la garde « jamais d'oubli côté principal »
    (`cr.verifier_commande_principal`) : c'est la preuve que l'append-only
    tient. Bornée à la version d'essai qu'on vient de créer (identifiant
    contrôlé dans le script). Si la garde du second serveur manquait, seule
    cette version d'essai disparaîtrait, et l'étape le signale."""
    return (
        f"( set -a && . {cr._shell(cr.chemin(cr.FICHIER_ACCES))} && set +a && "
        f"RESTIC_PASSWORD_FILE={cr._shell(cr.chemin(cr.FICHIER_MDP_DEPOT))} "
        f"RESTIC_CACHE_DIR={cr._shell(cr.chemin(cr.CACHE_HOTE))} "
        f"exec {cr._shell(cr.chemin(cr.BINAIRE))} forget \"${variable_id}\" )"
    )


def script_test_liaison(cible: cr.CibleCoffre) -> str:
    """Envoie une petite version d'essai (la date du jour), relit son
    identifiant, essaie de l'oublier (doit être refusé) puis vérifie qu'elle
    est toujours là. Une ligne marquée par résultat, lue par
    `lire_test_liaison`."""
    envoi = cr.commande_restic_hote([
        "--json", "backup", "--host", cr.HOTE_VERSIONS,
        "--tag", f"source:{ELEMENT_ESSAI}",
        "--stdin-filename", f"{ELEMENT_ESSAI}.txt",
        "--stdin-from-command", "--", "date",
    ])
    # `__ID__` n'a que des caractères sûrs : `shlex.quote` le laisse nu, et on
    # le remplace par la variable du script après la garde.
    relire = cr.commande_restic_hote(["cat", "snapshot", "__ID__"]).replace("__ID__", '"$ID"')
    corps = (
        # Espace après « $( » : collé à la parenthèse du sous-shell, « $(( »
        # serait lu comme un calcul.
        f"ID=$( {envoi} 2>/dev/null | tail -n 1 "
        "| sed -n 's/.*\"snapshot_id\":\"\\([0-9a-f]*\\)\".*/\\1/p')\n"
        'case "$ID" in ????????*) ;; *) exit 1 ;; esac\n'
        'case "$ID" in *[!0-9a-f]*) exit 1 ;; esac\n'
        f'echo "{MARQUE_VERSION} $ID"\n'
        f"if {_commande_essai_suppression('ID')} >/dev/null 2>&1; then "
        f"echo {MARQUE_SUPPRESSION_ACCEPTEE}; else echo {MARQUE_SUPPRESSION_REFUSEE}; fi\n"
        f"{relire} >/dev/null 2>&1 && echo {MARQUE_VERSION_PRESENTE}\n"
        "exit 0"
    )
    return _encadrer_tunnel(cible, corps)


def build_test_liaison_cmd(cible: cr.CibleCoffre) -> str:
    return f"sh -c {shlex.quote(script_test_liaison(cible))}"


@dataclass(frozen=True)
class ResultatTest:
    reussi: bool
    message: str
    version: str = ""


def lire_test_liaison(code: int, sortie) -> ResultatTest:
    """Message rédigé d'après les marqueurs de `script_test_liaison`."""
    lignes = [l.strip() for l in cr._nettoyer_sortie(sortie).split("\n")]
    if MARQUE_TUNNEL_KO in lignes:
        return ResultatTest(False, (
            "Le tunnel vers le second serveur ne s'ouvre pas : vérifiez l'adresse "
            "et le port, puis rejouez « Créer le compte du tunnel »."
        ))
    version = ""
    for ligne in lignes:
        if ligne.startswith(MARQUE_VERSION + " "):
            candidat = ligne.split()[1]
            if re.fullmatch(r"[0-9a-f]{8,64}", candidat):
                version = candidat[:8]
    if not version:
        return ResultatTest(False, (
            f"L'envoi d'essai a échoué (code {code}) : le récepteur ne répond pas "
            "ou refuse le compte. Rejouez « Installer le récepteur » puis « Créer "
            "le dépôt chiffré »."
        ))
    if MARQUE_SUPPRESSION_ACCEPTEE in lignes or MARQUE_VERSION_PRESENTE not in lignes:
        return ResultatTest(False, (
            "DANGER : le second serveur a accepté d'effacer la version d'essai. "
            "La protection « ajout seulement » du récepteur n'est pas active : "
            "rejouez « Installer le récepteur » avant toute autre étape."
        ), version)
    return ResultatTest(True, (
        f"Version d'essai {version} envoyée et relue. Le second serveur a bien "
        "refusé de l'effacer : le serveur principal ne peut qu'ajouter des versions."
    ), version)


# ============================================================================
#                 SECOND SERVEUR : NETTOYAGE PLANIFIÉ
# ============================================================================
def build_installer_nettoyage_cmd(reglages: ReglagesCoffre, depot: str = "principal") -> str:
    """Écrit `<dossier>/nettoyage.sh` (700) et la ligne de `/etc/cron.d`
    (644). Refuse si le mot de passe du dépôt n'est pas encore sur place ou
    si jq manque (le script le refuserait chaque jour)."""
    d = valider_dossier_second(reglages.dossier_second)
    q = shlex.quote
    script = cs.generer_script_nettoyage(d, depot, reglages.retention)
    cron = cs.contenu_cron_nettoyage(d, reglages.horaire_nettoyage)
    final = cs.FICHIER_CRON_NETTOYAGE
    # Fichier temporaire AVEC un point : cron ignore ces noms dans /etc/cron.d.
    temporaire = final + ".tmp"
    corps = (
        "set -e\n"
        f"[ -s {q(d + '/mdp-depot')} ] || {{ echo {MARQUE_MDP_ABSENT}; exit 3; }}\n"
        f"command -v jq >/dev/null 2>&1 || {{ echo {MARQUE_JQ_ABSENT}; exit 4; }}\n"
        "umask 077\n"
        f"printf '%s' {q(script)} > {q(d + '/' + cs.SCRIPT_NETTOYAGE + '.tmp')}\n"
        f"chmod 700 {q(d + '/' + cs.SCRIPT_NETTOYAGE + '.tmp')}\n"
        f"mv -f {q(d + '/' + cs.SCRIPT_NETTOYAGE + '.tmp')} {q(d + '/' + cs.SCRIPT_NETTOYAGE)}\n"
        "umask 022\n"
        f"printf '%s' {q(cron)} > {q(temporaire)}\n"
        f"chmod 644 {q(temporaire)}\n"
        f"mv -f {q(temporaire)} {q(final)}"
    )
    return f"sudo sh -c {q(corps)}"


def build_nettoyage_en_place_cmd(dossier) -> str:
    """Code 0 si le script et sa ligne cron sont posés (lecture sans sudo)."""
    d = valider_dossier_second(dossier)
    return (
        f"test -f {shlex.quote(cs.FICHIER_CRON_NETTOYAGE)} && "
        f"grep -q {shlex.quote(d + '/' + cs.SCRIPT_NETTOYAGE)} "
        f"{shlex.quote(cs.FICHIER_CRON_NETTOYAGE)}"
    )


def expliquer_echec_nettoyage(sortie) -> str:
    texte = cr._nettoyer_sortie(sortie)
    if MARQUE_MDP_ABSENT in texte:
        return ("Le mot de passe du dépôt n'est pas encore sur le second serveur : "
                "rejouez « Créer le dépôt chiffré ».")
    if MARQUE_JQ_ABSENT in texte:
        return ("L'outil jq manque sur le second serveur : rejouez « Préparer le "
                "second serveur ».")
    return "L'écriture du nettoyage sur le second serveur a échoué."


# ============================================================================
#                   PRINCIPAL : ENVOI DE NUIT (script + cron)
# ============================================================================
def build_envoi_en_place_cmd() -> str:
    """Code 0 si le script de nuit existe et que la crontab porte le bloc du
    coffre (le bloc de la sauvegarde actuelle n'est pas regardé)."""
    script = cr._shell(cr.chemin(cs.SCRIPT_ENVOI))
    marqueur = shlex.quote(f"# >>> {cs.MARQUEUR_CRON_ENVOI} >>>")
    return f"[ -x {script} ] && crontab -l 2>/dev/null | grep -qxF {marqueur}"


def installer_envoi(ssh, reglages: ReglagesCoffre, on_fin, on_sortie=None) -> None:
    """Régénère le script de nuit d'après `elements.json` et les réglages,
    puis pose sa ligne de crontab entre les marqueurs du coffre.

    Enchaînement asynchrone (`run_async`, jamais bloquant) : lecture des
    éléments → `$HOME` → écriture du script → chmod 700 → `crontab -l` →
    `crontab -`. `on_fin(reussi: bool, message: str)` est appelé une fois.
    Partagé par le parcours et la page du coffre : un changement d'élément
    ou de réglage repasse toujours par ici.
    """
    # Import local : modules/planificateur importe Qt ; ce module reste
    # chargeable sans interface tant qu'on n'installe rien.
    from modules.planificateur import crontab_actuelle, injecter_bloc

    def dire(texte: str) -> None:
        if on_sortie is not None:
            on_sortie(texte)

    def apres_elements(res):
        if res.exit_code != 0:
            on_fin(False, "Lecture de la liste des éléments impossible sur le serveur principal.")
            return
        elements, erreurs = cr.lire_elements(res.stdout)
        for erreur in erreurs:
            dire(f"Élément ignoré : {erreur}")
        try:
            script = cs.generer_script_envoi(
                reglages.cible, elements,
                limite_envoi_kio=reglages.limite_envoi_kio,
                url_kuma=reglages.url_kuma or None,
            )
        except ValueError as exc:
            on_fin(False, f"Script de nuit impossible à préparer : {exc}")
            return
        actifs = [e for e in elements if e.actif]
        dire(f"Éléments envoyés chaque nuit : {len(actifs)}.")
        ssh.run_async('printf %s "$HOME"', lambda r: apres_home(r, script, len(actifs)))

    def apres_home(res, script, nombre):
        home = (res.stdout or "").strip()
        if res.exit_code != 0 or not home.startswith("/") or any(c.isspace() for c in home):
            on_fin(False, "Dossier personnel du compte SSH introuvable sur le serveur principal.")
            return
        chemins = cs.chemins_envoi(home)
        ligne = cs.ligne_cron_envoi(chemins["script"], chemins["journal"], reglages.horaire_envoi)
        ssh.run_async(
            cr.build_ecrire_fichier_cmd(cs.SCRIPT_ENVOI),
            lambda r: apres_script(r, ligne, nombre),
            input_data=script,
            resume=f"(écriture du script de nuit du coffre dans {chemins['script']})",
        )

    def apres_script(res, ligne, nombre):
        if res.exit_code != 0:
            on_fin(False, "Écriture du script de nuit impossible sur le serveur principal.")
            return
        ssh.run_async(
            f"chmod 700 {cr._shell(cr.chemin(cs.SCRIPT_ENVOI))}",
            lambda r: apres_chmod(r, ligne, nombre),
        )

    def apres_chmod(res, ligne, nombre):
        if res.exit_code != 0:
            on_fin(False, "Droits du script de nuit impossibles à poser.")
            return
        ssh.run_async("crontab -l", lambda r: apres_lecture_cron(r, ligne, nombre))

    def apres_lecture_cron(res, ligne, nombre):
        actuelle = crontab_actuelle(res.exit_code, res.stdout, res.stderr)
        if actuelle is None:
            # Lecture ratée : réécrire maintenant effacerait les autres tâches.
            on_fin(False, "Lecture de la crontab impossible : rien n'a été changé.")
            return
        nouvelle = injecter_bloc(actuelle, ligne, cs.MARQUEUR_CRON_ENVOI)
        ssh.run_async("crontab -", lambda r: apres_ecriture_cron(r, nombre),
                      input_data=nouvelle)

    def apres_ecriture_cron(res, nombre):
        if res.exit_code != 0:
            on_fin(False, "Écriture de la crontab impossible.")
            return
        heure, minute = reglages.horaire_envoi
        if nombre:
            on_fin(True, f"Envoi de nuit installé : chaque jour à {heure:02d}h{minute:02d}.")
        else:
            on_fin(True, (
                f"Envoi de nuit installé (chaque jour à {heure:02d}h{minute:02d}), "
                "mais aucun élément n'est encore choisi : ajoutez-en depuis la page "
                "« Coffre hors-site »."
            ))

    ssh.run_async(cr.build_lire_fichier_cmd(cr.FICHIER_ELEMENTS), apres_elements)
