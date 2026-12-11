"""core/backup_distant.py — réplication des sauvegardes vers un second serveur (brique 59).

Fonctions PURES (aucun Qt, aucun SSH) : construction de la commande de push
`rsync` et de la ligne de rétention posée une fois sur B. Consommées par le
parcours `sauvegarde_distante` (étape de vérification), `modules/planificateur.py`
(bloc ajouté en fin de script cron) et `modules/disque.py` (bouton « Pousser
maintenant ») — un seul endroit qui sait construire la commande de push, comme
`destination_sauvegarde` (`modules/disque.py`) est le seul endroit qui sait
construire un chemin de destination locale.

Réplication PAR SOURCE (brique 60) : `build_push_cmd` prend une LISTE de
dossiers plutôt que la destination entière — `dossiers_a_repliquer` la
construit à partir de `backup_sources.json` (`copie_distante` par source),
seul endroit qui sait traduire « quelles sources répliquer » en chemins.

RÉCUPÉRATION (brique 62) : `build_list_cmd` (voir le contenu de B) et
`build_pull_cmd` (rapatrier, `--ignore-existing`, jamais `--delete`) — le
compte restreint de la 59 peut LIRE ce qu'il sait écrire (même clé, même
confinement `rrsync`). Ces deux commandes ne restaurent RIEN : elles
déposent des fichiers dans la destination locale, d'où la page Restauration
les voit ensuite. `garde_cle_distante_reconstruction` refuse une
reconstruction automatique (brique 52) tant que la clé de réplication n'a
pas été régénérée sur un serveur neuf.

Sécurité (voir la brique 59, §"Sécurité") : `build_push_cmd` ne contient JAMAIS
`--delete` ni `--remove-source-files` — une clé de A compromise ne permet donc
de créer que des fichiers neufs sur B, jamais d'effacer l'historique déjà reçu.
Testé dans `tests/test_backup_distant.py`, au même titre que les commandes
interdites de `CLAUDE.md`.
"""
from __future__ import annotations

import ipaddress
import posixpath
import shlex
from dataclasses import dataclass

# Défauts partagés avec `core/profils.py` (PROFIL_DEFAULTS) — une seule vérité
# pour le compte restreint et le chemin conventionnel sur B.
UTILISATEUR_DISTANT_DEFAUT = "backupdrop"
DOSSIER_DISTANT_DEFAUT = "/srv/sauvegardes-recues"

# Emplacement conventionnel de la clé privée de réplication SUR LE SERVEUR,
# généré par le parcours `sauvegarde_distante` (`CHEMIN_CLE` de ce parcours).
# Utilisé quand le réglage `backup_remote_key_path` est vide.
CHEMIN_CLE_DISTANTE_DEFAUT = "~/.backup-distant/id_backup"

_RACINES_DISTANTES_INTERDITES = (
    "/boot", "/dev", "/etc", "/proc", "/run", "/sys", "/usr",
)


@dataclass(frozen=True)
class CibleDistante:
    host: str
    port: int
    user: str
    dir: str
    key_path: str


def normaliser_dossier_distant(valeur: str | None) -> str:
    """Valide et normalise le dossier de réception choisi sur le serveur B."""
    brut = str(valeur or "").strip() or DOSSIER_DISTANT_DEFAUT
    if "\\" in brut:
        raise ValueError("Utilisez un chemin Linux avec des « / », pas des « \\\\ ».")
    if "'" in brut or '"' in brut:
        raise ValueError("Les guillemets ne sont pas autorisés dans ce chemin.")
    if any(ord(caractere) < 32 or ord(caractere) == 127 for caractere in brut):
        raise ValueError("Le chemin contient un caractère de contrôle interdit.")
    if not brut.startswith("/"):
        raise ValueError("Le dossier doit être un chemin Linux absolu commençant par « / ».")

    chemin = posixpath.normpath(brut)
    if chemin == "/":
        raise ValueError("La racine « / » ne peut pas servir de dossier de sauvegarde.")
    if any(
        chemin == racine or chemin.startswith(racine + "/")
        for racine in _RACINES_DISTANTES_INTERDITES
    ):
        raise ValueError(
            "Ce chemin appartient à une arborescence système sensible. "
            "Choisissez par exemple /srv/sauvegardes-recues ou un dossier sous /mnt."
        )
    return chemin


def normaliser_hote_distant(valeur: str | None) -> str:
    """Valide une adresse SSH nue : nom DNS ou adresse IP, sans URL ni port."""
    hote = str(valeur or "").strip()
    if hote.startswith("[") and hote.endswith("]"):
        hote = hote[1:-1].strip()
    if not hote:
        raise ValueError("Indiquez une adresse IP publique ou un nom de domaine.")
    if "://" in hote or "/" in hote or "@" in hote:
        raise ValueError(
            "Indiquez seulement l'adresse ou le nom de domaine, sans protocole, compte ni chemin."
        )
    if any(caractere.isspace() for caractere in hote):
        raise ValueError("L'adresse ne doit pas contenir d'espace.")
    if ":" in hote:
        try:
            ipaddress.ip_address(hote)
        except ValueError as exc:
            raise ValueError("Le port doit être renseigné dans le champ séparé.") from exc
    return hote.rstrip(".")


def hote_connexion_est_local(valeur: str | None) -> bool:
    """Vrai si l'hôte saisi désigne manifestement une adresse locale/non publique."""
    hote = str(valeur or "").strip().strip("[]").lower().rstrip(".")
    if not hote:
        return False
    if hote == "localhost" or "." not in hote:
        return True
    if hote.endswith((".local", ".lan", ".home", ".internal")):
        return True
    try:
        return not ipaddress.ip_address(hote).is_global
    except ValueError:
        # Un nom DNS complet peut avoir une résolution différente selon le réseau
        # (DNS scindé) : on le conserve sans tenter de le résoudre depuis ce PC.
        return False


# ── Identité (clé d'hôte) du second serveur ─────────────────────────────────
# Bug réel du 11/12/2026 : le second serveur avait été réinstallé, et le
# `~/.ssh/known_hosts` PERSONNEL du compte SSH du primaire gardait l'ancienne
# clé d'hôte pour `[hôte]:port` (laissée par un essai manuel). OpenSSH refusait
# alors la liaison avec son long avertissement « REMOTE HOST IDENTIFICATION
# HAS CHANGED », recopié tel quel dans l'appli.
#
# Désormais la réplication a son PROPRE fichier known_hosts, à côté de sa clé
# (`~/.backup-distant/known_hosts`), et ne lit plus jamais celui de
# l'utilisateur. Ce fichier est écrit par le parcours avec les clés d'hôte LUES
# PAR LA CONNEXION DE L'APPLI au second serveur — connexion dont la clé est
# déjà vérifiée par l'appli (known_hosts.json) : ce n'est donc pas une
# confiance aveugle à la première connexion depuis le primaire. Un serveur
# atteint à l'adresse publique qui ne présenterait pas l'une de ces clés
# (redirection de port vers une autre machine, interception) est refusé.
#
# `HostKeyAlias` : l'entrée porte un nom fixe plutôt que `[IP]:port`. Une box
# dont l'IP publique change ne fait donc pas échouer la vérification, et
# l'identité reste attachée au serveur, pas à son adresse du moment.
ALIAS_CLE_HOTE = "second-serveur-sauvegardes"
NOM_KNOWN_HOSTS = "known_hosts"

# Types de clé d'hôte acceptés (ceux qu'OpenSSH génère dans /etc/ssh).
_TYPES_CLE_HOTE = (
    "ssh-ed25519",
    "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521",
    "ssh-rsa",
)

# Lecture des clés d'hôte publiques du second serveur (lisibles par tous :
# aucun sudo). Lancée par la connexion de l'appli au second serveur.
CMD_LIRE_CLES_HOTE = "cat /etc/ssh/ssh_host_*_key.pub"


def chemin_known_hosts(key_path: str) -> str:
    """Fichier known_hosts dédié : dans le même dossier que la clé privée de
    réplication (`~/.backup-distant/` par défaut). `~` éventuel conservé tel
    quel : OpenSSH le développe lui-même dans `UserKnownHostsFile`."""
    cle = str(key_path or "").strip() or CHEMIN_CLE_DISTANTE_DEFAUT
    dossier = posixpath.dirname(cle) or "."
    return f"{dossier}/{NOM_KNOWN_HOSTS}"


def _commande_ssh(cible: CibleDistante, *, stricte: bool = False) -> str:
    """Commande `ssh` passée à `rsync -e` — une seule fabrique pour le push,
    le listing et la récupération.

    - `UserKnownHostsFile` dédié : le known_hosts personnel du compte n'est
      jamais lu ni modifié (voir plus haut) ;
    - `HostKeyAlias` : entrée indépendante de l'adresse et du port ;
    - `CheckHostIP=no` : pas d'entrée parasite par adresse IP (défaut des
      OpenSSH récents, explicite pour les plus anciens) ;
    - `StrictHostKeyChecking` : `accept-new` par défaut — une clé DIFFÉRENTE
      de celle mémorisée est toujours refusée ; seule une installation
      antérieure à ce fichier dédié l'apprend à sa première connexion, comme
      avant. `yes` (`stricte=True`) pour le test du parcours : le fichier
      vient d'y être écrit, il doit suffire.
    """
    kh = chemin_known_hosts(cible.key_path)
    verification = "yes" if stricte else "accept-new"
    return (
        f"ssh -i {shlex.quote(cible.key_path)} -p {cible.port} "
        f"-o UserKnownHostsFile={shlex.quote(kh)} "
        f"-o HostKeyAlias={ALIAS_CLE_HOTE} "
        "-o CheckHostIP=no "
        f"-o StrictHostKeyChecking={verification}"
    )


def lire_cles_hote(sortie: str | None) -> list[tuple[str, str]]:
    """Analyse la sortie de `CMD_LIRE_CLES_HOTE` : liste de (type, blob).

    Lecture normalisée : fins de ligne Windows, espaces insécables et blancs
    multiples tolérés ; une ligne d'un type inconnu ou dont le blob n'est pas
    du base64 valide est ignorée ; doublons retirés, ordre conservé.
    """
    import base64
    import binascii

    cles: list[tuple[str, str]] = []
    texte = str(sortie or "").replace("\r", "").replace("\u00a0", " ")
    for ligne in texte.split("\n"):
        morceaux = ligne.split()
        if len(morceaux) < 2:
            continue
        type_cle, blob = morceaux[0].strip().lower(), morceaux[1].strip()
        if type_cle not in _TYPES_CLE_HOTE:
            continue
        try:
            base64.b64decode(blob, validate=True)
        except (binascii.Error, ValueError):
            continue
        if (type_cle, blob) not in cles:
            cles.append((type_cle, blob))
    return cles


def empreinte_sha256(blob: str) -> str:
    """Empreinte au format d'OpenSSH (`SHA256:…`, base64 sans `=`), celle
    qu'affiche `ssh` dans ses messages : permet de comparer à l'œil."""
    import base64
    import hashlib

    brut = hashlib.sha256(base64.b64decode(blob)).digest()
    return "SHA256:" + base64.b64encode(brut).decode("ascii").rstrip("=")


def contenu_known_hosts(cles: list[tuple[str, str]]) -> str:
    """Contenu du fichier known_hosts dédié : une ligne par clé d'hôte, sous
    l'alias fixe (voir `_commande_ssh`)."""
    return "".join(f"{ALIAS_CLE_HOTE} {type_cle} {blob}\n" for type_cle, blob in cles)


def build_ecrire_known_hosts_cmd(key_path: str) -> str:
    """Commande (sur le PRIMAIRE) qui remplace le known_hosts dédié par le
    contenu reçu sur l'entrée standard (`input_data`).

    Écriture dans un fichier temporaire puis `mv` : une coupure en cours de
    route ne laisse jamais un fichier à moitié écrit. `umask 077` : fichier
    lisible par le seul compte, comme la clé à côté. Le known_hosts personnel
    (`~/.ssh/known_hosts`) n'est jamais touché.
    """
    kh = chemin_known_hosts(key_path)
    fichier = _chemin_shell(kh)
    temporaire = _chemin_shell(kh + ".tmp")
    dossier = _chemin_shell(posixpath.dirname(kh))
    return (
        f"umask 077 && mkdir -p {dossier} && cat > {temporaire} && "
        f"mv -f {temporaire} {fichier}"
    )


def _chemin_shell(chemin: str) -> str:
    """Chemin cité pour le shell, `~/` en tête développé via `$HOME` (un `~`
    entre guillemets simples ne l'est pas)."""
    if chemin.startswith("~/"):
        return '"$HOME"/' + shlex.quote(chemin[2:])
    return shlex.quote(chemin)


def expliquer_echec_ssh(sortie: str | None, cible: CibleDistante | None = None) -> str | None:
    """Traduit en français un échec de connexion SSH de `rsync` vers le second
    serveur, ou `None` si la sortie ne correspond à aucun cas connu (le
    message brut reste alors affiché par l'appelant).

    La comparaison se fait sur un texte normalisé (minuscules, blancs
    écrasés) : la formulation d'OpenSSH varie légèrement selon les versions.
    """
    texte = " ".join(str(sortie or "").replace("\u00a0", " ").lower().split())
    if not texte:
        return None
    adresse = f"{cible.host}:{cible.port}" if cible else "l'adresse enregistrée"

    if "remote host identification has changed" in texte or "has changed and you have requested strict" in texte:
        return (
            f"Le serveur joint à {adresse} ne présente pas l'identité mémorisée "
            "pour le second serveur.\n\n"
            "Si le second serveur a été réinstallé ou si sa clé SSH a été "
            "régénérée, c'est normal : rejouez l'étape « Créer le compte "
            "restreint sur le second serveur » du parcours « Sauvegarde vers un "
            "second serveur ». Elle relit l'identité du second serveur par la "
            "connexion de l'application et la mémorise à nouveau.\n\n"
            "Sinon, vérifiez que cette adresse et ce port mènent bien au second "
            "serveur (redirection de port de la box) : la liaison reste refusée "
            "tant que l'identité ne correspond pas."
        )
    # Après le cas précédent : « Host key verification failed » termine aussi
    # le message d'une clé changée.
    if ("host key is known" in texte) or ("host key verification failed" in texte):
        return (
            "L'identité du second serveur n'est pas encore mémorisée sur le "
            "serveur principal.\n\n"
            "Rejouez l'étape « Créer le compte restreint sur le second serveur » "
            "du parcours « Sauvegarde vers un second serveur », puis relancez "
            "ce test."
        )
    if "permission denied (publickey" in texte:
        return (
            "Le second serveur refuse la clé du serveur principal. Rejouez "
            "l'étape « Créer le compte restreint sur le second serveur » pour "
            "l'autoriser à nouveau, puis relancez."
        )
    if "connection refused" in texte:
        return (
            f"Connexion refusée à {adresse} : aucun service SSH n'écoute à "
            "cette adresse et ce port. Vérifiez le port SSH du second serveur "
            "et la redirection de la box."
        )
    if "timed out" in texte or "no route to host" in texte or "network is unreachable" in texte:
        return (
            f"Le second serveur ne répond pas à {adresse} depuis le serveur "
            "principal. Vérifiez qu'il est allumé, l'adresse publique et la "
            "redirection de port de la box."
        )
    if "could not resolve hostname" in texte or "name or service not known" in texte:
        nom = f"« {cible.host} »" if cible else "du second serveur"
        return (
            f"Le nom {nom} est introuvable depuis le serveur principal. "
            "Vérifiez l'adresse saisie dans le parcours."
        )
    return None


def _destination_rsync(cible: CibleDistante, suffixe: str = "") -> str:
    """Destination rsync, avec crochets obligatoires autour d'une IPv6 littérale."""
    hote = f"[{cible.host}]" if ":" in cible.host else cible.host
    return f"{cible.user}@{hote}:{suffixe}"


def cible_distante(config) -> CibleDistante | None:
    """Cible de réplication active, ou `None` si la réplication n'est pas configurée.

    `None` si la bascule globale (`backup_remote_enabled`) est fausse ou si
    l'hôte est vide (parcours pas encore mené à son terme) : dans les deux cas,
    aucun push ne doit être tenté.
    """
    try:
        actif = bool(config.get("backup_remote_enabled"))
    except (KeyError, AttributeError):
        return None
    if not actif:
        return None
    host = str(config.get("backup_remote_host") or "").strip()
    if not host:
        return None
    return CibleDistante(
        host=host,
        port=int(config.get("backup_remote_port") or 22),
        user=str(config.get("backup_remote_user") or UTILISATEUR_DISTANT_DEFAUT),
        dir=str(config.get("backup_remote_dir") or DOSSIER_DISTANT_DEFAUT),
        key_path=str(config.get("backup_remote_key_path") or ""),
    )


def build_push_cmd(
    cible: CibleDistante, chemins: list[str], *, stricte: bool = False
) -> str:
    """Commande `rsync` qui pousse chaque dossier de `chemins` vers la cible.

    JAMAIS `--delete` ni `--remove-source-files` (garde testée) : tous les
    fichiers produits par l'appli portent déjà un horodatage, donc rien n'a
    besoin d'être remplacé — une repousse ne fait qu'ajouter. `--no-perms` :
    les droits Unix de A n'ont aucun sens à reproduire sur le compte restreint
    de B (dont c'est justement le `umask` qui doit trancher).

    Chaque chemin doit être un dossier ABSOLU, jamais un `~` littéral : il
    passe par `shlex.quote`, qui l'entourerait de guillemets simples et
    empêcherait ainsi son développement par le shell (piège déjà noté dans
    CLAUDE.md pour la clé privée de cette même brique). Chaque chemin est
    passé SANS `/` final : rsync copie alors le dossier lui-même (pas
    seulement son contenu), ce qui préserve sur B le même sous-dossier par
    source qu'en local (brique 60, `<destination>/<id>/`) — y compris quand
    plusieurs sources sont poussées dans la même commande.

    Destination SANS `cible.dir` (juste `user@host:`) — quatrième bug réel,
    constaté le 27/08/2026 : `rrsync <dir>` (voir `construire_script_compte_
    distant`) fait déjà un `chdir(<dir>)` côté serveur avant de lancer le
    vrai `rsync --server` ; redonner ce même chemin côté client le fait
    ajouter UNE SECONDE FOIS (`mkdir ".../srv/sauvegardes-recues/srv/
    sauvegardes-recues" failed`). `cible.dir` reste utile ailleurs (construire
    `command="rrsync <dir>"`, afficher l'état) mais n'a plus sa place ici :
    c'est `rrsync`, côté serveur, qui SAIT déjà où écrire.

    `stricte=True` (test de liaison du parcours) : refuse aussi un second
    serveur dont l'identité n'a pas encore été mémorisée, voir `_commande_ssh`.
    """
    ssh_cmd = _commande_ssh(cible, stricte=stricte)
    sources = " ".join(shlex.quote(chemin.rstrip("/")) for chemin in chemins)
    destination = _destination_rsync(cible)
    return (
        f"rsync -e {shlex.quote(ssh_cmd)} -az --no-perms "
        f"{sources} {shlex.quote(destination)}"
    )


def build_list_cmd(cible: CibleDistante) -> str:
    """Commande `rsync -r --list-only` : montre ce que B a reçu, SANS rien
    déplacer (brique 62, cas « A est vivant »).

    Lecture seule pure — le pendant inverse de `build_push_cmd`, avec la MÊME
    `CibleDistante` (même clé, même confinement `rrsync`, qui autorise le
    listing au même titre que la réception). Aucune confirmation à demander
    avant de la lancer, comme le Scanner de la page Disque (brique 10).

    Destination SANS `cible.dir` — même raison que `build_push_cmd` (quatrième
    bug de la brique 59) : `rrsync <dir>` fait déjà le `chdir(<dir>)` côté
    serveur ; le redonner ici doublerait le chemin.
    """
    ssh_cmd = _commande_ssh(cible)
    destination = _destination_rsync(cible)
    return f"rsync -e {shlex.quote(ssh_cmd)} -r --list-only {shlex.quote(destination)}"


def build_pull_cmd(
    cible: CibleDistante, dest_dir: str, sous_dossier: str | None = None
) -> str:
    """Commande `rsync` INVERSE du push : rapatrie ce que B a reçu dans la
    destination locale `dest_dir` (brique 62).

    JAMAIS `--delete` ni `--remove-source-files`, comme le push (garde testée).
    `--ignore-existing` EN PLUS, propre au sens pull : un fichier déjà présent
    en local n'est jamais réécrit — le rapatriement est aussi strictement
    additif que le push l'est déjà sur B. `--no-perms` pour la même raison que
    le push (les droits Unix de l'autre machine n'ont pas de sens à reproduire).

    Cette commande NE RESTAURE RIEN : elle ne fait que déposer des fichiers
    dans `dest_dir`, d'où la page Restauration les verra ensuite — avec toutes
    ses garde-fous, strictement inchangées (brique 20).

    `sous_dossier` (un `source.id`, même arborescence que `dossiers_a_repliquer`
    de la 60) restreint le rapatriement au seul dossier de cette source, des
    DEUX côtés (`<host>:<id>/` → `<dest_dir>/<id>/`). `None` récupère TOUT ce
    que B a reçu — y compris l'historique de sources dont « Répliquer aussi » a
    depuis été décoché : le pull répond à « qu'est-ce qui existe pour de vrai
    sur B », pas à « quoi répliquer à l'avenir », donc il ne filtre jamais par
    `copie_distante`.

    Destination distante SANS `cible.dir`, comme `build_push_cmd`/`build_list_cmd`.
    """
    ssh_cmd = _commande_ssh(cible)
    base = dest_dir.rstrip("/")
    if sous_dossier:
        distant = _destination_rsync(cible, f"{sous_dossier}/")
        local = f"{base}/{sous_dossier}/"
    else:
        distant = _destination_rsync(cible)
        local = f"{base}/"
    return (
        f"rsync -e {shlex.quote(ssh_cmd)} -az --no-perms --ignore-existing "
        f"{shlex.quote(distant)} {shlex.quote(local)}"
    )


def dossiers_a_repliquer(dest_dir: str, sources) -> list[str]:
    """Sous-dossiers de `dest_dir` à répliquer (brique 60) : un par source
    portant `copie_distante=True` — les fichiers d'une source non cochée, même
    voisins dans la même destination, ne sont jamais lus ni poussés.
    """
    base = dest_dir.rstrip("/")
    return [f"{base}/{source.id}" for source in sources if source.copie_distante]


def build_retention_distante_cmd(remote_dir: str, jours: int) -> str:
    """Ligne crontab COMPLÈTE (planification + commande), posée UNE FOIS sur B,
    dans le crontab du compte restreint.

    `4h00` chaque jour — un horaire creux, décalé de la sauvegarde locale par
    défaut de A (3h00, brique 15) pour ne jamais tourner en même temps qu'un
    push tout juste arrivé. Sans les 5 champs de planification en tête,
    `crontab -` refuse la ligne (`"-":0: bad minute` — constaté le 27/08/2026 :
    seule la commande était écrite, cron lisait `find` comme le champ minute).

    Indépendante de tout ce que la clé poussée depuis A peut faire (§"Sécurité"
    de la brique) : même une clé volée ne peut pas purger l'historique reçu.
    """
    # Les archives vivent dans ``<remote_dir>/<source_id>/``. Deux niveaux
    # couvrent ce format et les anciens fichiers éventuellement posés à la racine.
    find_cmd = f"find {shlex.quote(remote_dir)} -maxdepth 2 -type f -mtime +{int(jours)} -delete"
    return f"0 4 * * * {find_cmd}"


def construire_script_compte_distant(
    user: str, remote_dir: str, cle_ligne: str, retention_jours: int
) -> str:
    """Script `sudo sh -c '…'` qui crée/complète le compte restreint sur B.

    Toujours rejouable (un compte déjà là n'est pas recréé, l'écriture de
    `authorized_keys` REMPLACE plutôt qu'elle n'ajoute — un seul poste A parle
    à ce compte, pas plusieurs comme pour `pgtunnel`). `cle_ligne` est la ligne
    `<type> <blob> <commentaire>` d'une clé publique, SANS options : celles-ci
    sont ajoutées ici, forcées sur `rrsync <remote_dir>` — la clé ne permet
    donc ni shell, ni lecture/écriture hors de ce seul dossier.

    `rrsync` (fourni par le paquet `rsync`) est un **exécutable normal sur le
    `PATH`** depuis un moment — `/usr/bin/rrsync` (confirmé le 27/08/2026 sur
    deux serveurs Ubuntu réels de Yannis, `dpkg -L rsync`). `command -v rrsync`
    le trouve donc directement, sans dépendre d'un chemin précis. Deux essais
    précédents avaient deviné un chemin FAUX (`/usr/share/rsync/scripts/…` puis
    `/usr/share/doc/rsync/scripts/…`, l'ancienne convention « script de contrib
    compressé » de très vieilles versions Debian) : `command -v` règle le
    problème à la racine plutôt que de rejouer à devine-chemin à chaque nouvelle
    version d'Ubuntu. La liste de chemins ne sert plus qu'en dernier repli, pour
    une machine où `rrsync` ne serait vraiment pas sur le `PATH`. La rétention
    est posée dans le crontab du compte restreint via un pipe (`echo | crontab
    -u … -`) et non un here-doc ou `input_data` : `sudo -S` lit déjà le mot de
    passe sur l'entrée standard (CLAUDE.md), un pipe interne au script ne s'y
    heurte pas.

    **Le compte a un VRAI shell (`/bin/sh`), pas `nologin`** — troisième bug
    réel, constaté le 27/08/2026 (« protocol version mismatch -- is your shell
    clean? »). `pgtunnel` (parcours postgresql) utilise `nologin` parce qu'il ne
    fait QUE du port-forwarding, sans jamais exécuter de commande. Ici,
    `command=` dans `authorized_keys` force sshd à exécuter `rrsync` via
    `$SHELL -c "<commande forcée>"` — et `nologin` REFUSE ça : il ignore tout
    argument, affiche son message de refus et quitte, quel que soit `command=`.
    Ce message pollue le flux attendu par `rsync`, d'où l'erreur de protocole.
    Donner un shell normal à ce compte ne l'ouvre PAS pour autant : `command=`
    dans `authorized_keys` outrepasse TOUJOURS ce que le client demande (même
    une simple connexion interactive `ssh backupdrop@host` exécuterait quand
    même `rrsync`, jamais un shell) — c'est cette ligne, pas le shell du
    compte, qui porte la restriction. `usermod --shell` est répété
    inconditionnellement (pas seulement dans le `useradd` initial) pour
    corriger aussi un compte déjà créé avec `nologin` lors d'un essai
    précédent.

    **Pas de drop-in sshd pour couper MOTD/dernière connexion** — contrairement
    à `pgtunnel` (parcours postgresql), qui pose un bloc `Match User` valide
    (`AllowTcpForwarding`, `PermitOpen`, `ForceCommand`… tous autorisés dans un
    `Match`). Un essai précédent l'avait fait ici avec `PrintMotd no` /
    `PrintLastLog no` : **cinquième bug réel**, constaté le 11/09/2026 —
    `sshd -t` rejette ces deux directives dans un bloc `Match`
    (« Directive … is not allowed within a Match block »), sur *toute* version
    d'OpenSSH, pas seulement une ancienne. Comme cette ligne n'est pas la
    dernière du script et qu'il n'y a pas de `set -e`, l'échec de `sshd -t`
    passait inaperçu (le script continuait et finissait quand même en succès),
    laissant un fichier invalide dans `/etc/ssh/sshd_config.d/` qui ne se
    découvrait qu'au *prochain* `sshd -t` — potentiellement bien après, et
    bloquant alors un rechargement sans rapport (vécu : ça a bloqué l'ajout de
    `backupdrop` à un `AllowUsers` existant). `.hushlogin` seul (déjà posé
    ci-dessous) suffit à couper MOTD et dernière connexion via PAM — inutile
    de toucher à sshd pour ça, et CLAUDE.md le déconseille déjà par ailleurs.

    **Traversée des dossiers parents** — sixième bug réel, constaté le
    11/09/2026 (`rrsync`/`os.open` : `Permission denied` sur le dossier choisi,
    pourtant chowné à `{u}`) : `chown` sur le seul dossier final ne suffit pas,
    il faut aussi que CHAQUE dossier parent soit traversable par `backupdrop`.
    Un dossier choisi sous un point de montage dédié aux sauvegardes
    (`/mnt/backup/…`) hérite typiquement des droits stricts posés par
    l'administrateur sur ce point de montage (ex. `750 admin:admin`), qui
    bloquent tout autre compte avant même d'atteindre le dossier final. On pose
    donc `chmod o+x` sur chaque ancêtre du chemin choisi — jamais `o+r` : `+x`
    seul autorise à *entrer* dans un dossier dont on connaît déjà le nom
    d'enfant, sans permettre d'en lister le contenu (`ls` y reste refusé).
    Idempotent, et borné aux seuls ancêtres du dossier choisi par
    l'utilisateur : `normaliser_dossier_distant` a déjà écarté toute racine
    système sensible, donc ses ancêtres le sont aussi.
    """
    remote_dir = normaliser_dossier_distant(remote_dir)
    u = shlex.quote(user)
    home = f"/home/{user}"
    d = shlex.quote(remote_dir)
    cle = shlex.quote(cle_ligne)
    retention = shlex.quote(build_retention_distante_cmd(remote_dir, retention_jours))

    ancetres = []
    parent = posixpath.dirname(remote_dir)
    while parent not in ("/", ""):
        ancetres.append(parent)
        parent = posixpath.dirname(parent)
    lignes_traversee = "".join(
        f"chmod o+x {shlex.quote(ancetre)}\n" for ancetre in reversed(ancetres)
    )

    script = (
        f"id -u {u} >/dev/null 2>&1 || useradd --create-home --shell /bin/sh "
        f"--comment 'Compte restreint - reception des sauvegardes distantes' {u}\n"
        # Répété inconditionnellement (pas seulement dans le useradd ci-dessus) :
        # corrige aussi un compte créé lors d'un essai précédent avec `nologin`,
        # qui refuse d'exécuter la commande forcée (voir la docstring).
        f"usermod --shell /bin/sh {u}\n"
        f"passwd --lock {u}\n"
        f"install -d -m 700 -o {u} -g {u} {shlex.quote(home + '/.ssh')}\n"
        f"touch {shlex.quote(home + '/.hushlogin')} && chown {u}:{u} "
        f"{shlex.quote(home + '/.hushlogin')}\n"
        f"mkdir -p {d} && chown {u}:{u} {d}\n"
        f"{lignes_traversee}"
        'RRSYNC="$(command -v rrsync 2>/dev/null)"\n'
        'if [ -z "$RRSYNC" ]; then\n'
        '    for CAND in /usr/share/doc/rsync/scripts/rrsync '
        '/usr/share/doc/rsync/scripts/rrsync.gz '
        '/usr/share/rsync/scripts/rrsync /usr/share/rsync/scripts/rrsync.gz; do\n'
        '        [ -e "$CAND" ] && { RRSYNC="$CAND"; break; }\n'
        '    done\n'
        'fi\n'
        '[ -n "$RRSYNC" ] || { echo "rrsync introuvable (paquet rsync absent ?)" >&2; exit 1; }\n'
        'case "$RRSYNC" in\n'
        '    *.gz) gunzip -k "$RRSYNC"; RRSYNC="${RRSYNC%.gz}" ;;\n'
        'esac\n'
        '[ -x "$RRSYNC" ] || chmod +x "$RRSYNC" 2>/dev/null\n'
        '[ -f "$RRSYNC" ] || { echo "rrsync introuvable apres decompression" >&2; exit 1; }\n'
        f'printf \'command="%s %s",no-pty,no-agent-forwarding,no-X11-forwarding,'
        f'no-port-forwarding %s\\n\' "$RRSYNC" {d} {cle} '
        f'> {shlex.quote(home + "/.ssh/authorized_keys")}\n'
        f'chown {u}:{u} {shlex.quote(home + "/.ssh/authorized_keys")}\n'
        f'chmod 600 {shlex.quote(home + "/.ssh/authorized_keys")}\n'
        f"echo {retention} | crontab -u {u} -"
    )
    return f"sudo sh -c {shlex.quote(script)}"


def chemin_cle_distante(config) -> str:
    """Chemin de la clé privée de réplication SUR LE SERVEUR : le réglage
    `backup_remote_key_path` s'il est renseigné, sinon l'emplacement
    conventionnel où le parcours `sauvegarde_distante` la génère
    (`~/.backup-distant/id_backup`).

    Rendu tel quel, `~` compris : le shell distant le développe (comme le
    `check` du parcours). Ne pas passer par `shlex.quote`, qui empêcherait ce
    développement.
    """
    try:
        regle = str(config.get("backup_remote_key_path") or "").strip()
    except (KeyError, AttributeError):
        regle = ""
    return regle or CHEMIN_CLE_DISTANTE_DEFAUT


def garde_cle_distante_reconstruction(
    backup_remote_host: str, cle_locale_presente: bool
) -> str | None:
    """Message BLOQUANT (brique 62) si un lien de réplication existait sur
    l'ancien serveur (`backup_remote_host` recopié depuis sa config) mais que
    la clé privée est absente du serveur ACTUEL — jamais de reconstruction
    automatique avec un historique hors-site potentiellement plus frais resté
    inaccessible. `None` si rien à signaler (pas de lien configuré, ou clé
    bien présente).

    Cohérent avec le principe de la brique 52 : une garde qui **refuse et
    explique**, elle n'avertit pas après coup. Le geste qui manque n'est pas
    une commande à taper : c'est de rejouer le parcours « Sauvegarde vers un
    second serveur » (rejouable par construction — l'écriture
    d'`authorized_keys` sur B REMPLACE plutôt qu'elle n'ajoute), qui régénère
    une clé et la réautorise sur B sans rien perdre de ce qui y est déjà, puis
    de rapatrier avec « Récupérer depuis le second serveur ».
    """
    if not (backup_remote_host or "").strip():
        return None
    if cle_locale_presente:
        return None
    return (
        "L'ancien serveur répliquait ses sauvegardes vers un second serveur, "
        "mais la clé qui servait à s'y connecter a disparu avec lui : elle est "
        "absente de ce serveur reconstruit.\n\n"
        "Avant de reconstruire, rejoue le parcours « Sauvegarde vers un second "
        "serveur » (Installation & guides) : il régénère une clé et la "
        "réautorise sur le second serveur sans rien perdre de ce qui y est "
        "déjà. Récupère ensuite les données depuis « Récupérer depuis le "
        "second serveur » (page Sauvegardes → onglet Destination).\n\n"
        "Si tu es certain que tes sauvegardes locales sont complètes, utilise "
        "plutôt la reprise manuelle : fiche « Reprendre après avoir perdu son "
        "serveur »."
    )
