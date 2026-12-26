"""core/backup_config.py — archive de la configuration du serveur (brique 30).

Pur et testable (aucun Qt). Comble le trou de sauvegarde de la brique 17 : les
composes et `.env` de `/opt/stacks` — la définition complète du serveur — ne
figuraient dans aucune archive. Ce module construit LA commande shell qui
archive, côté serveur, les fichiers de configuration des stacks, une liste
FERMÉE de fichiers système, et un inventaire généré (docker ps, images, df…).

**Les données des stacks sont retenues dehors par LISTE BLANCHE, pas par
exclusion (revu le 25/08/2026).** La version précédente archivait le dossier
des stacks EN ENTIER puis retirait les sous-dossiers dont le nom ressemblait à
de la donnée (`EXCLUSIONS_DEFAUT`) — ça suppose de deviner à l'avance le nom
que CHAQUE application donne à son dossier de données, et une application qui
ne suit pas la convention (`donnees`, pas `data` — cas réel de SFTPGo)
passait au travers, silencieusement, et à l'inverse. Depuis cette date, seuls
les NOMS de `NOMS_FICHIERS_STACK` (composes + `.env`) sont retenus sous
`stacks_dir` (`build_find_config_files_cmd`, profondeur 2) — le reste n'est
simplement jamais regardé, quel que soit son nom, qu'il vienne d'un parcours
ou d'une stack installée à la main. `EXCLUSIONS_DEFAUT` reste appliqué
(défense en profondeur pour les chemins système) mais n'est plus ce qui
protège les données des stacks.

⚠️ L'archive produite contient des secrets (les `.env` portent les mots de
passe des bases). Règles non négociables, appliquées par les appelants :
destination = disque chiffré de la brique 10 sinon avertissement UNE fois ;
aucun secret ne transite par l'appli (tout est fait par `tar` côté serveur) ;
`umask 077` avant le tar ; le journal ne mentionne que le nom du fichier.

La commande est UN SEUL bloc `( … )` : préparation de l'inventaire dans un
dossier `mktemp -d`, un seul `tar` SANS pipe (code retour fiable, durcissement
de la brique 15), suppression fichier par fichier des sorties temporaires
(`rm` sur des chemins nommés — `rm -r` reste interdit), et code de sortie =
celui du tar. Le générateur de la brique 15 et la page Sauvegardes l'utilisent
telle quelle, comme n'importe quelle composante d'archive.
"""
from __future__ import annotations

import posixpath
import shlex

# Exclusions par défaut : défense en profondeur pour les CHEMINS SYSTÈME
# (`CHEMINS_SYSTEME`, inclus intégralement) et pour un `archive_hote`
# personnalisé qui viserait un dossier entier. Ne protège plus À ELLE SEULE
# les données des stacks : ce rôle revient à `NOMS_FICHIERS_STACK` (liste
# blanche, voir le docstring du module) depuis le 25/08/2026.
EXCLUSIONS_DEFAUT = ["*/db", "*/html", "*/data", "*/uploads", "*/media", "*.log"]

# Fichiers de CONFIGURATION reconnus à la racine de chaque dossier de stack
# (`stacks_dir/<app>/`, profondeur 2 — même repère que
# `core.updates.build_find_stacks_cmd`) : les noms que Docker Compose accepte
# lui-même, plus les `.env`. Volontairement une liste de NOMS, jamais un
# dossier entier : une application (installée par un parcours ou à la main)
# peut nommer son propre dossier de données comme elle veut — `data`, `db`,
# `fichiers`, `photos`… — sans jamais entrer dans cette archive légère.
NOMS_FICHIERS_STACK = (
    "compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml",
    ".env", "*.env",
)

# Nom du fichier temporaire (dans `$INV`) qui reçoit la sortie NUL-délimitée du
# `find` de `build_find_config_files_cmd`, consommée par `tar --null -T`.
NOM_LISTE_CONFIGS_STACK = "stack-configs.list"

# Fichiers système sauvegardés — liste FERMÉE et explicite, jamais /etc entier.
CHEMINS_SYSTEME = [
    "/etc/ssh/sshd_config",
    "/etc/ssh/sshd_config.d",
    "/etc/fail2ban/jail.local",
    "/etc/docker/daemon.json",
    "/etc/fstab",
    "/etc/hosts",
    "/etc/crontab",
    "/etc/apt/sources.list.d",
]

# Fichiers d'inventaire écrits dans le dossier temporaire puis inclus au tar.
# Noms FIXES : la suppression finale est un `rm -f` sur chaque nom (pas de -r).
FICHIERS_INVENTAIRE = ["inventaire.txt", "ufw-status.txt", "crontab-l.txt", "paquets-apt.txt"]

# Rétention par défaut de la source « configuration » : ces archives font
# quelques mégaoctets, un historique long est précisément ce qui sert après un
# incident (retrouver un compose d'il y a trois mois).
RETENTION_CONFIGURATION_DEFAUT = 10

SOURCE_CONFIGURATION_ID = "configuration"
SOURCE_CONFIGURATION_LIBELLE = "Configuration du serveur"

# Avertissement « secrets en clair » — énoncé UNE fois, sans dramatiser
# (règle de ton du projet), quand la destination n'est pas le disque chiffré.
AVERTISSEMENT_SECRETS = (
    "Cette archive contient des mots de passe en clair (les .env des stacks) : "
    "la destination recommandée est le disque chiffré."
)


def chemins_defaut() -> list[str]:
    """Chemins fixes (système) par défaut de la source « configuration ».

    Le dossier des stacks n'en fait plus partie : il est passé séparément, en
    `stacks_dir`, à `build_archive_config_cmd` (voir le docstring du module).
    """
    return list(CHEMINS_SYSTEME)


def stacks_dir_relatif(stacks_dir: str) -> str:
    """`stacks_dir` rendu relatif à `/` — même convention que les chemins système.

    Partagée par `build_archive_config_cmd` (qui écrit l'archive avec ce
    repère) et `modules.restauration` (brique 52, reconstruction automatique),
    qui doit retrouver EXACTEMENT les mêmes chemins dans le listing de
    l'archive pour savoir où les réextraire. Écrire cette normalisation deux
    fois aurait fini par diverger.
    """
    return posixpath.normpath(stacks_dir).lstrip("/") if stacks_dir else ""


def build_archive_stack_cmd(stacks_dir: str, nom_stack: str, dest: str,
                            avec_sudo: bool = True) -> str:
    """Archive les fichiers de configuration d'UNE stack (brique 74).

    Petite sœur de `build_archive_config_cmd`, restreinte à un dossier : même
    liste blanche (`NOMS_FICHIERS_STACK` — composes et `.env`, jamais le
    dossier de données, quel que soit son nom), même `umask 077`, même refus
    du pipe (le code retour doit être celui de `tar`, pas celui de `find`).

    Les chemins sont relatifs à `stacks_dir` et l'archive porte donc
    `<nom_stack>/compose.yaml` : elle se déplie telle quelle sous le
    `stacks_dir` de la machine d'arrivée, dont le chemin peut être différent.

    **Code 3 si aucun fichier de configuration n'est trouvé** : une archive
    vide qui réussit serait exactement le « faux truc de sauvegarde » qu'on
    passe la brique 73 à traquer — mieux vaut un échec net.

    `sudo` par défaut : un `.env` écrit par un parcours appartient à root et
    n'est lisible que par lui. Tout le script tient dans UN `sudo sh -c` (jamais
    un `sudo` par ligne), compatible avec `sudo -S` puisque rien n'est lu sur
    l'entrée standard.
    """
    script = (
        "umask 077; "
        f"cd {shlex.quote(stacks_dir)} || exit 1; "
        "L=$(mktemp) || exit 1; "
        f"find {shlex.quote(nom_stack)} -maxdepth 1 -type f -print0 "
        '> "$L" || { rm -f "$L"; exit 1; }; '
        "[ -s \"$L\" ] || { rm -f \"$L\"; exit 3; }; "
        f"tar czf {shlex.quote(dest)} --null -T \"$L\"; "
        "RC=$?; rm -f \"$L\"; exit $RC"
    )
    prefixe = "sudo " if avec_sudo else ""
    return f"{prefixe}sh -c {shlex.quote(script)}"


def build_find_config_files_cmd(stacks_dir_rel: str) -> str:
    """`find` (NUL-délimité) des fichiers de configuration sous une stack_dir
    déjà rendue RELATIVE à `/` (même convention que `rels`, plus bas).

    Limité à `-maxdepth 2` (`stacks_dir/<app>/<fichier>`, même repère que
    `core.updates.build_find_stacks_cmd`) et aux noms de `NOMS_FICHIERS_STACK` :
    jamais un dossier entier. `-print0` : ces chemins sont découverts À
    L'EXÉCUTION, donc jamais validés côté Python — contrairement à `chemins`,
    on ne peut pas supposer l'absence d'espace, d'où le NUL plutôt qu'un
    `for`/mot par mot (voir l'usage de `--null -T` dans l'appelant).
    """
    clauses = " -o ".join(f"-name {shlex.quote(n)}" for n in NOMS_FICHIERS_STACK)
    return (
        f"find {shlex.quote(stacks_dir_rel)} -maxdepth 2 -type f "
        f"\\( {clauses} \\) -print0"
    )


def build_archive_config_cmd(dest: str, chemins: list[str], exclusions: list[str],
                             inventaire: bool = True, avec_sudo: bool = False,
                             stacks_dir: str = "") -> str:
    """Commande shell complète de l'archive de configuration.

    Structure : `( umask 077 ; inventaire dans mktemp -d ; UN tar sans pipe ;
    rm fichier par fichier ; exit code_du_tar )`. Les chemins sont rendus
    RELATIFS à `/` (tar `-C /`) et passés par `shlex.quote`, chacun filtré par
    un test d'existence à l'exécution : un fichier optionnel absent (ex.
    `daemon.json`) ne doit pas mettre la sauvegarde en rouge.
    `--warning=no-file-changed` : sur un serveur vivant, un fichier modifié
    pendant l'archivage ferait sortir tar en code 1 alors que l'archive est
    utilisable — sans cette option on apprendrait à ignorer le rouge.
    `--ignore-failed-read` : même logique pour un fichier ILLISIBLE (cas réel :
    `letsencrypt/` de NPM appartient à root, l'utilisateur SSH ne peut pas le
    lire). Il reste signalé en avertissement dans la console, mais l'archive —
    complète pour tout le reste — n'est plus comptée en échec.

    `stacks_dir`, si fourni, ajoute à l'archive les fichiers trouvés SOUS ce
    dossier par `build_find_config_files_cmd` (liste blanche par nom) — au
    lieu d'ajouter le dossier entier et de compter sur `exclusions` pour en
    retirer les données applicatives (l'ancien comportement, dépendant du nom
    que chaque application donne à son propre dossier de données : voir le
    docstring du module). La liste trouvée est NUL-délimitée (`find -print0`,
    fichier temporaire dans `$INV`) et lue par `tar --null -T` — ces chemins,
    à la différence de `chemins`, ne sont pas validés côté Python et peuvent
    contenir des espaces. Chaîne vide (défaut) : comportement inchangé, aucun
    `find`, script identique à avant cette option.

    `avec_sudo` enveloppe le bloc entier en `sudo sh -c '…'`. C'est
    INDISPENSABLE sur un compte non-root : `sshd_config`, `jail.local` et les
    `.env` des stacks appartiennent à root en 0600, et `--ignore-failed-read`
    les ferait sauter **en silence** — une archive verte sans les secrets
    qu'elle est censée protéger. Un seul `sudo`, en tête, jamais un par ligne
    (règle du projet) ; le tout est quoté par `shlex`, donc illisible à l'œil
    mais exact — c'est cette commande-là que `confirm_action` doit montrer.

    Il reste à `False` pour le script cron de la brique 15, qui tourne sans
    terminal et ne peut donc saisir aucun mot de passe : là-bas l'archive se
    limite à ce que l'utilisateur peut lire, et la page le dit.

    Sous `avec_sudo`, l'archive est rendue à l'utilisateur SSH (`chown` vers
    `$SUDO_UID:$SUDO_GID`, posés par sudo) juste après le tar. Sans cela elle
    appartenait à root en 0600 (umask 077) : `stat` et `rm` passaient (le
    dossier est à l'utilisateur), mais tout ce qui la RELIT sans sudo échouait
    en « Permission denied » — contrôle d'intégrité de fin de sauvegarde
    (l'archive, pourtant bonne, était alors proposée à la suppression),
    « Extraire pour relecture », Restauration, copie hors site. Le mode 0600
    reste : seuls l'utilisateur et root la lisent, comme les dumps Postgres.
    Le code de sortie reste celui du tar.
    """
    rels = []
    for chemin in chemins:
        rel = posixpath.normpath(chemin).lstrip("/")
        if rel:
            rels.append(shlex.quote(rel))
    excl = " ".join(f"--exclude={shlex.quote(e)}" for e in exclusions)
    stacks_rel = stacks_dir_relatif(stacks_dir)

    parts: list[str] = ["umask 077"]
    if stacks_rel:
        # `find` reçoit un chemin RELATIF (comme `rels`) : il doit donc
        # s'exécuter depuis `/`, quel que soit le répertoire de la session SSH.
        parts.append("cd /")
    parts.append('INV=$(mktemp -d) || exit 1')
    if inventaire:
        inv = [
            '{ echo "== Inventaire du serveur =="; date; echo; '
            'echo "== uname -a =="; uname -a; echo; '
            'echo "== docker ps -a =="; docker ps -a; echo; '
            'echo "== docker images =="; docker images; echo; '
            'echo "== df -h =="; df -h; } > "$INV/inventaire.txt" 2>&1 || true',
            'ufw status numbered > "$INV/ufw-status.txt" 2>&1 || true',
            'crontab -l > "$INV/crontab-l.txt" 2>&1 || true',
            'apt-mark showmanual > "$INV/paquets-apt.txt" 2>&1 || true',
        ]
        parts.extend(inv)
    # Filtre d'existence à l'exécution ($C ne contient que nos chemins quotés,
    # sans espace — vérifié par la validation) : jamais de chemin concaténé brut.
    parts.append(
        "C=; for p in " + " ".join(rels)
        + '; do [ -e "/$p" ] && C="$C $p"; done'
    )
    if stacks_rel:
        parts.append(
            f"{build_find_config_files_cmd(stacks_rel)} "
            f'> "$INV/{NOM_LISTE_CONFIGS_STACK}" 2>/dev/null'
        )
    tar = (
        f"tar czf {shlex.quote(dest)} --warning=no-file-changed "
        f"--ignore-failed-read {excl} -C / $C"
    )
    if stacks_rel:
        tar += f' --null -T "$INV/{NOM_LISTE_CONFIGS_STACK}"'
    if inventaire:
        tar += ' -C "$INV" ' + " ".join(FICHIERS_INVENTAIRE)
    parts.append(tar)
    parts.append("RC=$?")
    if stacks_rel:
        parts.append(f'rm -f -- "$INV/{NOM_LISTE_CONFIGS_STACK}"')
    if inventaire:
        for nom in FICHIERS_INVENTAIRE:
            parts.append(f'rm -f -- "$INV/{nom}"')
    parts.append('rmdir -- "$INV" 2>/dev/null')
    if avec_sudo:
        # Rend l'archive à l'utilisateur qui a lancé sudo (voir docstring) ;
        # sans `SUDO_UID` (lancement direct en root), rien à faire.
        q_dest = shlex.quote(dest)
        parts.append(
            f'[ -n "$SUDO_UID" ] && [ -e {q_dest} ] '
            f'&& chown "$SUDO_UID:$SUDO_GID" {q_dest}'
        )
    parts.append("exit $RC")
    bloc = "( " + "; ".join(parts) + " )"
    return f"sudo sh -c {shlex.quote(bloc)}" if avec_sudo else bloc


def contient_avertissements_lecture(sortie_tar: str) -> bool:
    """Vrai si `sortie_tar` porte les avertissements attendus de `--ignore-failed-read`.

    L'archive de configuration lancée par cron (`avec_sudo=False`, voir
    `build_archive_config_cmd`) ne peut pas lire les fichiers appartenant à
    root (`.env` des stacks, certificats NPM, clé WireGuard…) : `tar` le
    signale sur sa sortie (« Permission denied ») sans faire échouer
    l'archive. Sert à distinguer, à l'affichage, ce cas NORMAL d'un vrai
    échec — sans quoi le journal montre des lignes qui ressemblent à des
    erreurs alors que le code de sortie est 0.
    """
    return "tar:" in (sortie_tar or "") and "Permission denied" in sortie_tar


def build_tar_list_cmd(archive_path: str) -> str:
    """Liste le contenu d'une archive (`tar tzf`) sans rien extraire."""
    return f"tar tzf {shlex.quote(archive_path)}"


def build_tar_extract_member_cmd(archive_path: str, membre: str) -> str:
    """Extrait UN membre de l'archive sur stdout (`-O`) — jamais sur le serveur.

    L'appelant écrit la sortie dans un fichier LOCAL (le cas réel : relire le
    compose de listmonk). Aucune écriture côté serveur : la remise en place
    d'un fichier de configuration reste un geste manuel et réfléchi.
    """
    return f"tar xzOf {shlex.quote(archive_path)} {shlex.quote(membre)}"


def parse_tar_listing(output: str) -> list[str]:
    """Membres d'une sortie `tar tzf` (une entrée par ligne, dossiers exclus)."""
    membres = []
    for line in (output or "").splitlines():
        line = line.strip()
        if line and not line.endswith("/"):
            membres.append(line)
    return membres


PROCEDURE_RESTAURATION = (
    "Remettre un fichier en place reste un geste MANUEL (règle du projet) :\n"
    "  1. Extraire le fichier vers ce PC et le relire ;\n"
    "  2. Le recopier sur le serveur à côté de l'original (jamais par-dessus) :\n"
    "     scp fichier serveur:/opt/stacks/…/compose.yaml.nouveau\n"
    "  3. Comparer (diff), puis remplacer en connaissance de cause.\n\n"
    "Rappel : restaurer sshd_config ou fstab peut rendre le serveur "
    "inaccessible — à ne faire qu'avec un accès physique disponible.\n\n"
    "Exception bornée (« Reconstruire automatiquement ») : sur un "
    "serveur reconstruit et VÉRIFIÉ vide, l'appli sait redéployer elle-même "
    "les compose/.env de chaque stack — jamais un fichier système, qui reste "
    "couvert par cette procédure manuelle dans tous les cas."
)


def build_verif_ecriture_cmd(directory: str) -> str:
    """Teste si l'utilisateur SSH peut ÉCRIRE dans `directory`.

    Crée puis supprime un fichier témoin. Exit 0 = écriture possible ; exit ≠ 0
    (avec un stderr explicite, « Permission denied ») = droits insuffisants —
    partagé entre le programmateur (brique 15, avant d'installer un cron voué
    à échouer chaque nuit) et la sauvegarde manuelle (pour diagnostiquer un
    échec après coup, même message qu'à l'installation).
    """
    d = shlex.quote(directory)
    temoin = shlex.quote(posixpath.join(directory, ".gs_test_ecriture"))
    return f"mkdir -p {d} && touch {temoin} && rm -f {temoin}"


def message_droits(directory: str, user: str, stderr: str = "") -> str:
    """Explication PÉDAGOGIQUE + commande de correction, quand la destination
    n'est pas accessible en écriture pour l'utilisateur SSH.

    Utilisé à l'installation de la planification (avant coup) et par une
    sauvegarde manuelle qui échoue en écriture (après coup) : même diagnostic,
    même commande de correction, pour ne pas faire deviner deux fois la même
    chose à l'utilisateur. L'appli ne corrige pas elle-même : `chown` exige
    `sudo` (action privilégiée que l'appli s'interdit). On explique le
    pourquoi et on donne la commande à lancer une seule fois.
    """
    user = user or "votre utilisateur"
    detail = ""
    lignes_err = [l.strip() for l in (stderr or "").splitlines() if l.strip()]
    if lignes_err:
        detail = f"\nLe serveur a répondu : « {lignes_err[0]} ».\n"
    return (
        f"Le dossier de sauvegarde « {directory} » existe, mais l'utilisateur avec "
        f"lequel l'appli se connecte (« {user} ») n'a pas le droit d'y ÉCRIRE. "
        "Inutile de programmer la sauvegarde automatique : elle échouerait à chaque "
        f"exécution.{detail}\n"
        "— Un peu de contexte —\n"
        "Sous Linux, chaque dossier a un PROPRIÉTAIRE et des DROITS, accordés à "
        "trois catégories (le propriétaire, le groupe, « les autres ») : lecture "
        f"(r), écriture (w) et traversée (x). Ici « {user} » tombe dans « les "
        "autres » et n'a que la lecture : il voit le dossier mais ne peut pas y "
        "créer de fichier.\n\n"
        "— Vérifier par vous-même —\n"
        f"    ls -ld {directory}\n"
        "« ls -ld » affiche les droits et le propriétaire du DOSSIER lui-même (le "
        "« -d » = le dossier, pas son contenu). Une sortie comme "
        f"« drwxr-xr-x root root {directory} » veut dire : propriétaire = root, et "
        "« les autres » n'ont que « r-x » (lecture + traversée, pas d'écriture « w »).\n\n"
        "— Corriger (une seule fois) —\n"
        f"    sudo chown -R {user} {directory}\n"
        "« chown » = « change owner » (changer le propriétaire) ; « -R » l'applique "
        "au dossier ET à tout son contenu ; « sudo » exécute en administrateur, car "
        "seul root peut redonner la propriété d'un dossier qui lui appartient.\n\n"
        "Une fois fait, revenez ici et relancez l'opération qui a échoué. L'appli ne "
        "lance pas cette commande à votre place : changer les droits d'un dossier "
        "système est une action d'administration à faire en connaissance de cause."
    )
