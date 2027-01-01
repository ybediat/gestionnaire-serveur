"""core/fake_fixtures.py — table des réponses factices du mode --fake.

Chaque entrée associe une **regex** (testée avec `re.search` sur la commande
shell complète) à une réponse. La réponse est soit un fichier du dossier
`fixtures/` (préfixe ``fichier:``), soit un texte littéral. Le 3e champ est le
code retour simulé.

La première regex qui matche gagne (ordre du haut vers le bas). Une commande
sans correspondance renvoie exit 127 (voir FakeSshService).

Une fixture dont le code retour est ≠ 0 voit son corps livré sur **stderr**
(et non stdout), pour simuler fidèlement un échec serveur (message d'erreur qui
remonte alors au journal, comme pour le service réel).

Convention pour les briques suivantes : quand une brique introduit une nouvelle
commande serveur, elle ajoute son fichier dans `fixtures/` + une ligne ici.
"""
from __future__ import annotations

import os
import re

# Dossier des fichiers de fixtures (à la racine du projet).
FIXTURES_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fixtures"
)

# --------------------------------------------------------------------------
# État simulé des mises à jour système (brique 22)
# --------------------------------------------------------------------------
# Les deux gestes d'installation ont des effets distincts : la commande ciblée
# retire seulement les quatre mises à jour de sécurité de l'état factice, tandis
# que le dist-upgrade non destructif applique les douze mises à jour.
_ETAT_APT = {"etat": "initial"}

# Le geste qui bascule l'état : la mise à jour RÉELLE (`-y`), pas la simulation
# `-s` de la liste ni le simple rafraîchissement d'index.
_RE_APT_UPGRADE = re.compile(r"apt-get -y .*dist-upgrade")
_RE_APT_SECURITE = re.compile(r"apt-get -y .*--no-remove install .*=")

# Même logique pour les micrologiciels (brique 43) : un `fwupdmgr update` simulé
# doit avoir un EFFET, sinon la console déroule une mise à jour complète puis le
# cadre annonce toujours « 3 appareils à mettre à jour ». Après l'update, l'état
# bascule sur la fixture « à jour » (aucun appareil).
_ETAT_FWUPD = {"a_jour": False}
_RE_FWUPD_UPDATE = re.compile(r"fwupdmgr update")


def fixture_etat_apt() -> str:
    """Corps de la fixture d'état APT, selon l'état simulé du serveur factice.

    Une troisième fixture existe, `apt_etat_absent.txt` (serveur sans
    `update-notifier-common`) : elle n'est pas servie ici — c'est
    `tests/test_apt.py` qui la consomme. Le cas est ainsi couvert par un test
    plutôt que par un basculement à faire à la main pour le voir une fois.
    """
    nom = {
        "initial": "apt_etat.txt",
        "securite": "apt_etat_sans_securite.txt",
        "a_jour": "apt_etat_ajour.txt",
    }[_ETAT_APT["etat"]]
    return load_fixture_body(f"fichier:{nom}")


def fixture_liste_apt() -> str:
    """Liste cohérente avec l'effet d'une éventuelle mise à jour de sécurité."""
    nom = (
        "apt_liste_sans_securite.txt"
        if _ETAT_APT["etat"] == "securite"
        else "apt_liste.txt"
    )
    return load_fixture_body(f"fichier:{nom}")


def fixture_etat_fwupd() -> str:
    """Corps de la fixture d'état firmware, selon l'état simulé (brique 43).

    Comme pour l'APT, `fwupd_etat_absent.txt` (serveur sans fwupd) n'est pas
    servi ici : c'est `tests/test_fwupd.py` qui le consomme, pour couvrir le cas
    par un test plutôt que par un basculement manuel.
    """
    nom = "fwupd_etat_ajour.txt" if _ETAT_FWUPD["a_jour"] else "fwupd_etat.txt"
    return load_fixture_body(f"fichier:{nom}")


def appliquer_effets(cmd: str, code: int) -> None:
    """Fait évoluer l'état simulé après une commande qui a réussi."""
    if code == 0 and _RE_APT_UPGRADE.search(cmd):
        _ETAT_APT["etat"] = "a_jour"
    elif code == 0 and _RE_APT_SECURITE.search(cmd):
        _ETAT_APT["etat"] = "securite"
    if code == 0 and _RE_FWUPD_UPDATE.search(cmd):
        _ETAT_FWUPD["a_jour"] = True


def reinitialiser_etat() -> None:
    """Remet l'état simulé à zéro (tests, et rien d'autre)."""
    _ETAT_APT["etat"] = "initial"
    _ETAT_FWUPD["a_jour"] = False


# Préfixe optionnel à mettre devant une regex ANCRÉE (`^…`) dont la commande
# peut porter `sudo`. Trois formes arrivent ici, et il faut les trois :
# la commande nue (compte root, ou repli `sans_sudo` après un refus),
# `sudo …` (aperçu de `confirm_action`) et `sudo -S -p '' …` (ce que
# `preparer_sudo` lance réellement). Sans lui, ajouter un `sudo` à une brique
# ferait retomber toutes ses commandes en « code 127, sans fixture ».
SUDO = r"^(?:sudo (?:-S -p '' )?)?"

# (regex, "fichier:<nom>.txt" | texte littéral | fonction sans argument, exit_code)
FIXTURES: list[tuple[str, object, int]] = [
    # ── Parcours Docker : garde de version Kuma / AutoKuma (31/12/2026) ──
    # EN TÊTE : son `sh -c`, son `docker inspect -f` et son `grep` seraient
    # captés plus bas. Réponse : versions accordées (rien à dire, code 0). Vaut
    # aussi pour le `check` de l'étape, qui commence par l'état de la stack.
    (SUDO + r"sh -c [\s\S]*autokuma/compose\.yaml\s+img=\$\(docker inspect -f .{0,12}"
     r"\{\{\.Config\.Image\}\}.{0,12} uptime-kuma", "", 0),
    # ── Éditeur de fichiers : projet Compose des conteneurs d'un dossier ──
    # EN TÊTE (un `docker ps` générique le capterait). Réponse vide = aucun
    # conteneur : « Redémarrer la stack » retombe sur `cd <dossier> && up -d`.
    (r"^docker ps -a --filter '?label=com\.docker\.compose\.project\.working_dir=", "", 0),
    # ── Test complet de restauration (core/essai_restauration.py) ──
    # EN TÊTE : `docker ps -a`, `docker inspect -f`, `sh -c` et `docker run`
    # sont captés plus bas par des motifs génériques.
    (r"^sh -c 'L=\$\(\{ docker ps -a --format ", "nextcloud\n", 0),
    (r"^docker compose version --short$", "2.29.7\n", 0),
    (r"^docker inspect -f '\{\{\.Name\}\}\|\{\{index \.Config\.Labels \"com\.docker\.compose\.project\"\}\}",
     "fichier:essai_inspection.txt", 0),
    (r"^docker ps -a --filter '?label=com\.docker\.compose\.project=[a-z0-9_-]+'? "
     r"--format '\{\{\.Label \"com\.docker\.compose\.service\"\}\}\|\{\{\.Image\}\}'$",
     "app|nextcloud:31-apache\ncron|nextcloud:31-apache\ndb|postgres:17\n", 0),
    (r"^docker compose -p (?!gs-test-)\S+ --project-directory .* config --format json$",
     "fichier:essai_compose_config.json", 0),
    (r"^sh -c 'for p in \"\$@\"; do if \[ -S", "fichier:essai_classement.txt", 0),
    (r"^sh -c 'stat -c %s -- ", "1048576\n53687091200\n", 0),
    (r"^\{ sh -c 'n=0; ok=0; L=", "gs-test-restauration-20260101-000000-app-1|running|Up 20 seconds\n"
     "CODE=0\n", 0),
    (r"^\{ docker run --rm --label \S+ --network gs-test-restauration-", "HTTP/1.1 302 Found\nCODE=0\n", 0),
    (r"^docker run --rm --label \S+ --network none --volumes-from gs-test-restauration-\S+ \S+ sh -c 'cd ",
     "1520\n204800\n", 0),
    (r"^docker exec gs-test-restauration-\S+ sh -lc .*pg_database_size", "nextcloud|52428800\n", 0),
    (r"^docker exec gs-test-restauration-\S+ sh -lc .*data_length", "wordpress|10485760\n", 0),
    (r"docker (start|exec) gs-test-restauration-", "", 0),
    # Mémoire : disponible (Kio) puis service|usage de la vraie stack.
    (r"^sh -c 'awk '\"'\"'/\^MemAvailable:/", "6291456\napp|412.5MiB / 7.6GiB\ndb|96MiB / 7.6GiB\n", 0),
    (r"^nohup setsid sh -c 'P=gs-test-restauration-", "filet\n", 0),
    (r"^I=\$\(docker ps -aq --filter label=com\.docker\.compose\.project=gs-test-", "n|3\n", 0),
    (r"^A=\$\(hostname -I 2>/dev/null\)", "", 0),
    (r"^docker ps -aq --filter label=com\.docker\.compose\.project=gs-test-restauration-", "", 0),
    (r"^mkdir -p \S+/essai-\d{8}-\d{6} && chmod 700 ", "", 0),
    (r"^rm -f -- \S+/essai-\d{8}-\d{6}/copie\.override\.yaml; rmdir", "", 0),
    # ── Restauration suivie côté serveur (relecture bêta du 21/12/2026) ──
    # EN TÊTE aussi : `sh -c`, `umask 077` et `docker inspect` sont captés
    # plus bas par des motifs génériques.
    (r"^sh -c 'umask 077\nD=\"\$HOME\"\nmkdir -p \"\$D\"/\.local/share/gestionnaire-serveur/restauration ",
     "", 0),
    (r"^sh -c 'umask 077\nmkdir -p \"\$HOME\"/\.local/share/gestionnaire-serveur/restauration ", "", 0),
    (r"^sh -c 'for m in \"\$HOME\"/\.local/share/gestionnaire-serveur/restauration/inachevee-", "", 0),
    (r"^rm -f -- \"\$HOME\"/\.local/share/gestionnaire-serveur/restauration/inachevee-", "", 0),
    (r"^sh -c 'T=\$\(mktemp\)", "", 0),
    (r"^docker inspect -f '\{\{range \.Mounts\}\}\{\{\.Destination\}\}\|\{\{\.RW\}\}",
     "/var/www/html|true\n/var/lib/opencloud|true\n/etc/opencloud|true\n", 0),
    (r"^sh -c 'echo @@@PAQUET ", "", 0),
    (r"^sh -c 'mkdir -p \S+ \|\| exit 1; N=\$\(stat -c %s -- ", "", 0),
    (r"^sh -c 'cd \S+ \|\| exit 1\nL=\$\(docker compose ps -a ", "", 0),
    (r"^cd \S+ && docker compose up --no-start$", "", 0),
    # Intégrité d'un fichier lu DANS un paquet (paquets lus sur place, G3).
    (r"^S=\$\( tar --occurrence=1 -xOf \S+\.gsbackup -- ", "", 0),
    # ── Coffre hors-site, parcours (19/12/2026) ──
    # EN TÊTE : ces commandes contiennent `umask 077`, `mkdir -p` et `sh -c`,
    # que des motifs génériques plus bas captent. Les étapes `speciale` du
    # parcours ne lancent rien en simulation (marqueurs posés par l'action).
    # Mise à jour des programmes du coffre (27/12/2026) : chaque script porte
    # son repère en première ligne (`core/coffre_mise_a_jour.py`).
    (SUDO + r"sh -c '# gs-coffre-maj (recepteur|retour-recepteur|nettoyage|retour-nettoyage)\n",
     "COFFRE_MAJ_OK\n", 0),
    (r"^sh -c '# gs-coffre-maj (principal|retour-principal)\n", "COFFRE_MAJ_OK\n", 0),
    # « Vérifier la liaison » (page Coffre hors-site) : version d'essai reçue,
    # effacement refusé par le second serveur.
    (r"^sh -c 'exec 9>[^\n]*envoi\.lock[\s\S]*source:essai-liaison",
     "COFFRE_VERSION 5e1f0a2b\nCOFFRE_SUPPRESSION_REFUSEE\nCOFFRE_VERSION_PRESENTE\n", 0),
    # Dernière version publiée (même script que la page Mises à jour) : les
    # versions retenues par l'appli, pour que la simulation dise « à jour ».
    (r"gs-latest-version[\s\S]* restic/rest-server:latest ", "0.15.0\n", 0),
    (r"gs-latest-version[\s\S]* restic/restic:latest ", "0.20.0\n", 0),
    (SUDO + r"apt-get install -y curl bzip2 util-linux openssh-client$", "", 0),
    (SUDO + r"apt-get install -y jq$", "", 0),
    (r"^umask 077 && mkdir -p ~/\.coffre-hors-site && chmod 700", "", 0),
    (r"^test -f ~/\.coffre-hors-site/id_tunnel \|\| ssh-keygen", "", 0),
    (r"^sh -c 'set -e\numask 077\nmkdir -p \"\$HOME\"/\.coffre-hors-site/bin",
     "restic 0.20.0 compiled with go1.25.4 on linux/amd64\n", 0),
    (r"^docker pull restic/restic:0\.20\.0$", "", 0),
    # Page « Coffre hors-site » (19/12/2026). La page n'apparaît que si les
    # fichiers du coffre sont là : en simulation, le coffre est installé.
    (r'^\[ -s "\$HOME"/\.coffre-hors-site/mdp-depot \] && \[ -s "\$HOME"/\.coffre-hors-site/acces-depot',
     "", 0),
    # Restauration directe depuis le coffre (page Restauration, 20/12/2026) :
    # état de l'application, essai à blanc, script détaché dont on suit le
    # journal ; serveur vide : compose et .env, puis conteneurs créés.
    (r"^sh -c 'echo @@@SUR-PLACE conteneurs\n", "fichier:coffre_sur_place_reco.txt", 0),
    (r"^sh -c 'COFFRE=[\s\S]*echo @@@SUR-PLACE code", "fichier:coffre_sur_place_essai.txt", 0),
    (r"^sh -c 'umask 077\n: > \"\$HOME\"/\.coffre-hors-site/sur-place-demande\.log",
     "fichier:coffre_sur_place.txt", 0),
    (r"^sh -c 'exec 9>.*envoi\.lock[\s\S]* dump .*/pile\.tar\.gz", "", 0),
    (r"^sh -c 'tar tvzf \S+/pile-[a-z0-9-]+\.tar\.gz \| awk", "", 0),
    (r'^umask 077 && echo "vide \$\(date \+%s\)" > "\$HOME"/\.coffre-hors-site/sur-place-inacheve-', "", 0),
    (r"^rm -f -- \S+/\.coffre-hors-site/pile-[a-z0-9-]+\.tar\.gz$", "", 0),
    (SUDO + r"sh -c 'cd \S+ \|\| exit 1\nn=0\n[\s\S]*docker compose up --no-start", "Conteneurs créés.\n", 0),
    # Versions rapatriées : liste avec tailles, puis suppression de l'une d'elles.
    (r"^sh -c '\[ -e \S*/coffre-rapatrie \] \|\| exit 0\ncd ", "fichier:coffre_paquets.txt", 0),
    (r"^sh -c 'exec 9>.*envoi\.lock[\s\S]*\ncd \S*/coffre-rapatrie \|\| exit 1\n[\s\S]*-delete && rmdir ", "", 0),
    (r"^sh -c 'exec 9>.*envoi\.lock[\s\S]*\ncd \S*/coffre-rapatrie \|\| exit 1\n[^\n]*\nrm -f -- \./coffre-\S+\.gsbackup'$", "", 0),
    # Liste des applications relue dans le coffre, mot de passe vérifié par le
    # tunnel, dossier de compose et .env contrôlé avant d'être enregistré.
    (r"^sh -c 'exec 9>.*envoi\.lock[\s\S]* dump .*liste-du-coffre/elements\.json",
     "fichier:coffre_elements.json", 0),
    (r"^sh -c 'exec 9>.*envoi\.lock[\s\S]*COFFRE_MDP_REFUSE", "COFFRE_DEPOT_EXISTANT\n", 0),
    (r"^docker run --rm --network none --mount type=bind,source=\S+,target=/pile/", "", 0),
    (r"^echo @@@COFFRE-HORS-SITE reglages\.json;", "fichier:coffre_etat.txt", 0),
    # Même contenu, relu par le bandeau des sauvegardes et par l'Audit.
    (r"^echo @@@COFFRE-HORS-SITE elements\.json;", "fichier:coffre_etat.txt", 0),
    (r"@@@COFFRE-STATS", "fichier:coffre_versions.txt", 0),
    (r'^cat "\$HOME"/\.coffre-hors-site/elements\.json ', "fichier:coffre_elements.json", 0),
    (r'^cat "\$HOME"/\.coffre-hors-site/mdp-depot$', "exemple-de-mot-de-passe-du-coffre-en-simulation\n", 0),
    (r'&& cat > "\$HOME"/\.coffre-hors-site/[a-z.-]+\.tmp && mv -f ', "", 0),
    # « Envoyer maintenant » : script détaché (setsid) dont on suit le journal.
    (r"^sh -c 'umask 077\n: > \"\$HOME\"/\.coffre-hors-site/envoi-demande\.log",
     "fichier:coffre_envoi.txt", 0),
    # « Rapatrier cette version » : même principe (script détaché, journal suivi).
    (r"^sh -c 'umask 077\n: > \"\$HOME\"/\.coffre-hors-site/rapatriement-demande\.log",
     "fichier:coffre_rapatriement.txt", 0),
    (r"^printf %s \"\$HOME\"$", "/home/admin", 0),
    (r"^docker inspect -f '\{\{range \.Mounts\}\}\{\{\.Destination\}\}", "fichier:coffre_montages.txt", 0),
    # « Trouver la base » et essai de lecture d'une base (21/12/2026).
    (r"^docker ps -aq \| xargs -r docker inspect -f ", "fichier:coffre_conteneurs_bases.txt", 0),
    (r"^docker exec \S+ sh -lc .* --(no-data|schema-only)\S* > /dev/null$", "", 0),
    # Clé du tunnel du coffre (page « Coffre hors-site », 20/12/2026). Le
    # second serveur est un service factice comme le principal : mêmes motifs.
    # L'essai d'une clé ACCEPTÉE rend 1 (commande forcée /bin/false).
    (r"^echo @@@COFFRE-CLE pub;", "fichier:coffre_cle.txt", 0),
    (SUDO + r"cat /home/resticdrop/\.ssh/authorized_keys$", "fichier:coffre_cle_autorisees.txt", 0),
    (SUDO + r"sh -c 'set -e\nid -u resticdrop >/dev/null 2>&1\ninstall -d", "", 0),
    (r'^umask 077 && rm -f -- "\$HOME"/\.coffre-hors-site/id_tunnel\.neuve ', "fichier:coffre_cle_neuve.txt", 0),
    (r"^ssh -i .*-T resticdrop@\S+ true$", "", 1),
    (r'^exec 9>"\$HOME"/\.coffre-hors-site/envoi\.lock && \{ flock -n 9', "", 0),
    (r'^rm -f -- "\$HOME"/\.coffre-hors-site/id_tunnel\.neuve ', "", 0),
    # Page « Coffre reçu » (second serveur, 20/12/2026). En simulation, le
    # serveur factice porte aussi le nettoyage du coffre : la page apparaît.
    (r"^\[ -f /etc/cron\.d/gestionnaire-serveur-coffre \]$", "", 0),
    (SUDO + r"sh -c 'C=/etc/cron\.d/gestionnaire-serveur-coffre\n", "fichier:coffre_recu.txt", 0),
    # Supprimer les versions d'une application : lecture (versions, puis liste
    # des applications encore envoyées), et l'oubli avec sa garde.
    (SUDO + r"sh -c 'set -u\nD=/\S+\nexec 9>[\s\S]*echo @@@LISTE-DU-COFFRE\n",
     lambda: "\n".join((
         load_fixture_body("fichier:coffre_versions.txt").split("@@@COFFRE-STATS")[0],
         "@@@LISTE-DU-COFFRE",
         load_fixture_body("fichier:coffre_elements.json").replace('"nextcloud"', '"agenda"'))), 0),
    (SUDO + r"sh -c 'set -u\nD=/\S+\nexec 9>[^\n]*\nL=\$\( docker run [\s\S]* forget( [0-9a-f]{8,64})+ \|\| exit", "", 0),
    # Gestes de la page sous le verrou du nettoyage (`sh -c 'set -u\nD=…'`) :
    # « Écarter » (forget puis liste réécrite) AVANT « Lire les versions ».
    (SUDO + r"sh -c 'set -u\nD=/\S+\nexec 9>[^\n]*\ndocker run --rm --name gs-coffre-restic-page .* forget( [0-9a-f]{8,64})+ \|\| exit", "", 0),
    (SUDO + r"sh -c 'set -u\nD=/\S+\nexec 9>[^\n]*\nif command -v jq >/dev/null 2>&1; then\n"
            r"[^\n]*docker run --rm --name gs-coffre-restic-page [^\n]*--json snapshots [\s\S]*?\n"
            r"else\n[^\n]*--json snapshots\nfi'$",
     lambda: load_fixture_body("fichier:coffre_versions.txt").split("@@@COFFRE-STATS")[0], 0),
    (SUDO + r"sh -c '/[A-Za-z0-9._/+@-]+/nettoyage\.sh >> ", "", 0),
    (SUDO + r"sh -c 'set -e\nif \[ -s /home/resticdrop/", "", 0),
    (SUDO + r"sh -c 'set -e\n\[ -s /", "", 0),
    (SUDO + r"docker (stop|start) gs-coffre-rest-server$", "", 0),
    # ── État du serveur rangé sur le serveur (14/12/2026) ──
    # EN TÊTE : ces scripts contiennent `cat`, `sed` et `mkdir -p`, que des
    # motifs génériques plus bas captent volontiers. On les reconnaît à leur
    # marqueur. Lecture : un fichier présent sans aucun réglage (la copie du
    # profil de simulation est donc gardée, puis renvoyée) et une clé d'envoi
    # hors-site présente. Écriture : réussite silencieuse.
    (r"gs-etat-serveur-lecture", "fichier:etat_serveur.txt", 0),
    (r"gs-etat-serveur-ecriture", "", 0),
    # ── Explorateur du serveur (27/11/2026) ──
    # EN TÊTE : ces scripts gardés contiennent `docker ps` et `echo`, que des
    # motifs génériques plus bas captent volontiers. Rien à dire = réussite.
    # Préparer un téléchargement (un ou plusieurs éléments) : chemin du
    # fichier temporaire privé, au format validé par l'explorateur.
    (SUDO + r"sh -c .*mktemp /tmp/gestionnaire-stockage\.XXXXXX",
     "/tmp/gestionnaire-stockage.FAKE01\n", 0),
    # `(?s)` : ces scripts tiennent sur plusieurs lignes.
    ("(?s)" + SUDO + r"sh -c .*mkdir -- \"\$t\"", "", 0),   # nouveau dossier
    ("(?s)" + SUDO + r"sh -c .*rmdir -- \"\$r\"", "", 0),   # dossier vide (et sélection)
    ("(?s)" + SUDO + r"sh -c .*rm -f -- \"\$r\"", "", 0),   # fichier(s) sélectionné(s)
    # ── État physique des disques (S.M.A.R.T.) ──
    # EN TÊTE : le script de `core/smart.py` contient `lsblk`, `echo` et
    # `awk`, que des motifs génériques plus bas captent volontiers. On le
    # reconnaît à `smartctl ` (avec ou sans `sudo`, voir `SUDO`). Quatre
    # disques, ceux de `lsblk_disques.txt` : sda et sdd sains, sdb « à
    # surveiller » (8 secteurs réalloués), sdc derrière un boîtier USB muet.
    (SUDO + r"sh -c .*smartctl ", "fichier:smart_etat.txt", 0),
    # ── Éditeur de fichiers (brique 70) ──
    # EN TÊTE, et ce n'est pas un détail : les deux scripts de
    # `core/edition_fichier.py` contiennent `cat`, `printf`, `chmod` et `mv`,
    # que plusieurs regex génériques plus bas captent volontiers. Ils portent
    # chacun un marqueur unique — c'est LUI qu'on reconnaît, pas le chemin, qui
    # change à chaque ouverture. `test_edition_fichier.py` verrouille le fait
    # que ces commandes tombent bien ici.
    # /etc/fstab (brique 77) : même marqueur, mais c'est le fichier que la
    # section « Disques et montages » réécrit — il lui faut SA lecture (une
    # empreinte qui correspond à `fstab_donnees.txt`) et une copie `.bak`.
    (r"(?s)gs-edition-lecture.*\nF=/etc/fstab\n", "fichier:edition_lecture_fstab.txt", 0),
    (r"(?s)gs-edition-ecriture.*\nF=/etc/fstab\n",
     "SAUVEGARDE|/etc/fstab.bak-20260927-120000\nECRIT|/etc/fstab\n", 0),
    # /etc/crypttab d'un système chiffré (révision du 27/09/2026 de la brique
    # 10) : la ligne de la racine, sans fichier-clé — celle qu'on ne touche pas.
    (r"(?s)gs-edition-lecture.*\nF=/etc/crypttab\n",
     "fichier:edition_lecture_crypttab.txt", 0),
    # Compose de vaultwarden (épinglé 1.37.1) : bouton « Passer en 1.37.2… »
    # de la page Mises à jour (core/version_epinglee.py).
    (r"(?s)gs-edition-lecture.*\nF=/opt/stacks/vaultwarden/compose\.yaml\n",
     "fichier:edition_lecture_compose_vaultwarden.txt", 0),
    (r"gs-edition-lecture", "fichier:edition_lecture.txt", 0),
    (r"gs-edition-ecriture", "ECRIT|/opt/stacks/demo/uploads.ini\n", 0),
    # Bouton « Vérifier » : validation d'un temporaire, rien n'est écrit.
    (r"gs-edition-verification", "VALIDATION|compose|ok\n", 0),
    # ── Disques et montages (brique 77) ──
    # EN TÊTE aussi : `lsblk` générique (brique 10), `mkdir -p`, `mount ` et
    # `findmnt` captent ces commandes plus bas. Le `lsblk` de la 77 porte deux
    # colonnes de plus (LABEL, PTTYPE) et sa propre fixture — un disque Oracle
    # typique : système, sauvegarde LUKS, données iSCSI déclarées « à la main »
    # (`/dev/sdc` sans nofail) et un volume neuf vierge. Fixture distincte de
    # `lsblk_disques.txt` : y ajouter un disque changerait les candidats de la
    # page Disque de sauvegarde, que `tests/test_disque.py` verrouille.
    (r"^lsblk .*,LABEL,PTTYPE$", "fichier:lsblk_montages.txt", 0),
    (r"^cat /etc/fstab$", "fichier:fstab_donnees.txt", 0),
    (r"^df -B1 --output=target,size,used,avail$", "fichier:df_montages.txt", 0),
    (r"^docker info -f '\{\{\.DockerRootDir\}\}'$", "fichier:docker_root_dir.txt", 0),
    (SUDO + r"sh -c .*blkid -p .*mkfs\.ext4", "", 0),          # formatage d'un vierge
    (r"^sh -c .*mountpoint -q .*-mindepth 1", "", 0),          # point libre et vide
    (SUDO + r"sh -c .*umount .* && mount ", "", 0),            # preuve par fstab
    (SUDO + r"mount -fav$", "", 0),                            # relecture de fstab
    # Disque de sauvegarde en clair ou chiffré (révision du 27/09/2026).
    (r"^sh -c 'test -e /etc/crypttab", "", 0),                 # crypttab absent = vide
    # Docker attend les disques (26/11/2026) : EN TÊTE de `systemctl
    # is-active` générique plus bas. Lecture = état du démon + complément de
    # l'appli (/mnt/donnees attendu) ; écriture et démarrage sans sortie.
    (r"gestionnaire-disques\.conf 2>/dev/null; exit 0'$",
     "fichier:docker_attente_disques.txt", 0),
    (SUDO + r"sh -c 'set -e\nmkdir -p /etc/systemd/system/docker\.service\.d\n", "", 0),
    (SUDO + r"systemctl start docker\.service$", "", 0),
    # Remplacement d'un disque (26/11/2026) : Docker puis les conteneurs.
    (SUDO + r"systemctl start docker\.service && docker start ", "", 0),
    # Déplacer la médiathèque (26/11/2026) : mesure (taille, libre, occupé),
    # lancement de la copie en arrière-plan, suivi (copie déjà finie, code 0),
    # vérification (aucun écart), nouveau chemin dans les compose, arrêt et
    # relance des conteneurs.
    (SUDO + r"sh -c 'du -sb -- ", "fichier:mediatheque_mesure.txt", 0),
    (SUDO + r"sh -c '[\s\S]*systemd-run --unit=gs-mediatheque ", "", 0),
    (r"^sh -c 'printf \"etat=%s\\n\" \"\$\(systemctl is-active gs-mediatheque",
     "fichier:mediatheque_suivi.txt", 0),
    (SUDO + r"sh -c 'ecarts=\$\(rsync -aHAXn ", "", 0),
    (SUDO + r"sh -c 'set -e\nif \[ -f [\s\S]*avant-deplacement-mediatheque", "", 0),
    # Abandon après une bascule partielle (relecture du 26/11/2026) : l'ancien
    # chemin remis dans les compose (sed seul, sans copie « .avant- »).
    (SUDO + r"sh -c 'set -e\nif \[ -f [\s\S]*grep -qE [\s\S]*sed -i -E ", "", 0),
    (r"^docker (?:stop|start) ", "", 0),
    (r"^lsblk -dno UUID ", "7c1e5a9d-2b4f-4e8a-9c3d-1f2e3a4b5c6d\n", 0),
    # Garde d'identité avant « Préparer… » (29/09/2026) : muette si c'est bien
    # le disque affiché. En tête : le `^lsblk\b` générique ne la capte pas (elle
    # commence par `sh -c`), mais d'autres `sh -c` plus bas pourraient.
    (r"^sh -c .*lsblk -dnbo SIZE", "", 0),
    # Extraction d'un fichier d'archive vers le PC, en base64 (29/09/2026) :
    # en tête, sinon les `tar xzOf` plus bas rendraient du texte non encodé.
    (r"tar xzOf .*\| base64 -w0$", "fichier:tar_xzf_member_b64.txt", 0),
    (SUDO + r"sh -c .*wipefs -a .*mkfs\.ext4", "", 0),         # préparation en clair
    # Formatage d'un disque par la page Stockage (26/11/2026) : script sur
    # plusieurs lignes (garde, wipefs, puis mkfs ou luksFormat), d'où `[\s\S]`.
    (SUDO + r"sh -c 'D=[\s\S]*wipefs -a [\s\S]*(?:mkfs\.ext4|cryptsetup luksFormat)", "", 0),
    # La même garde, seule, avant de démonter l'ancien disque.
    (SUDO + r"sh -c 'D=[\s\S]*ensemble actif", "", 0),
    # Éjection d'un disque externe (26/11/2026) : garde puis mise hors tension.
    (SUDO + r"sh -c 'D=[\s\S]*udisksctl power-off ", "", 0),
    (SUDO + r"sh -c .*cryptsetup-keys\.d", "", 0),             # fichier-clé
    # Fichier-clé déjà autorisé : le fake ne garde pas d'état entre deux
    # commandes, et la vérification APRÈS luksAddKey doit passer. Il simule donc
    # un geste rejoué (pas de luksAddKey) ; le premier passage est couvert par
    # tests/test_sauvegarde_demarrage.py.
    (SUDO + r"cryptsetup open --test-passphrase", "", 0),
    (SUDO + r"cryptsetup luksAddKey", "", 0),                  # autorisation de la clé
    (SUDO + r"sh -c .*systemd-cryptsetup@", "", 0),            # preuve d'ouverture auto
    # ── Paquet de sauvegarde unique « .gsbackup » (briques 73/74, 11/09/2026) ──
    # EN TÊTE, comme le bloc « éditeur de fichiers » juste au-dessus : sans ça,
    # `umask 077` (générique, plus bas) absorbe déjà par accident l'écriture des
    # empreintes/du manifeste/du paquet (exit 0, mais avec le contenu d'une
    # AUTRE commande) et `mkdir -p` (générique) absorbe l'extraction — masquant
    # l'absence de vraie fixture. Motifs du plus spécifique au plus général.
    # Version rapatriée du coffre : lue sur place, membre par membre.
    (r"^tar -tf \S*/coffre-rapatrie/\S+\.gsbackup$", "fichier:coffre_paquet_listing.txt", 0),
    (r"^tar -xOf \S*/coffre-rapatrie/\S+\.gsbackup -- \S+\.backup\.json$",
     "fichier:coffre_paquet_manifeste.json", 0),
    (r"^S=\$\( tar --occurrence=1 -xOf \S*/coffre-rapatrie/", "", 0),
    (r"^umask 077 && mkdir -p \S+ && tar --occurrence=1 -xOf \S*/coffre-rapatrie/", "", 0),
    (r"^tar --occurrence=1 -xOf \S*/coffre-rapatrie/\S+ -- \S+ \| tar tzf -$",
     "var/lib/opencloud/\nvar/lib/opencloud/storage/\nvar/lib/opencloud/storage/notes.txt\n", 0),
    (r"^tar --occurrence=1 -xOf \S*/coffre-rapatrie/", "", 0),
    (r"sha256sum -c -- ", "", 0),                                  # vérifie les empreintes
    (r"sha256sum -- .* > \S+\.part && mv", "", 0),                 # écrit les empreintes
    (r"^test -s \S+\.(sha256|json)$", "", 0),                      # empreintes / manifeste non vides
    (r"cat > \S+\.backup\.json\.part && mv", "", 0),               # écrit le manifeste
    (r"tar -cf \S+\.part -- .* && tar -tf", "", 0),                # assemble + vérifie le paquet
    (r"tar -xOf ", "fichier:gsbackup_manifest_demo.json", 0),      # lit le manifeste embarqué
    (r"tar -tf \S+\.gsbackup", "fichier:gsbackup_listing_demo.txt", 0),  # liste le paquet
    (r"tar tf \S+\.gsbackup", "", 0),                              # contrôle d'intégrité (brique 30)
    (r"tar -xf \S+\.gsbackup", "", 0),                             # extrait le paquet importé
    # ── Fiches d'usage (brique 25) ──
    # EN TÊTE, motifs très spécifiques : ils ne captent que les commandes des
    # fiches (`api.ipify.org`, `ufw delete allow`) et rien d'autre. `getent hosts`
    # n'est PAS repris ici : sa fixture existe déjà pour le Dépannage (31), et les
    # fiches la réutilisent telle quelle.
    (r"api\.ipify\.org", "fichier:curl_ip_publique.txt", 0),
    (SUDO + r"ufw delete allow \d+/tcp", "fichier:ufw_delete.txt", 0),
    # ── Détection des domaines Nginx Proxy Manager (utilitaire hosts local) ──
    # Motif très spécifique (aucune autre commande de l'appli ne lit
    # /data/nginx/proxy_host) : en tête, sans risque de collision. La fixture
    # inclut un catch-all `server_name _;` et une ligne à deux domaines, pour que
    # tests/test_npm_domaines.py vérifie le filtrage et le multi-domaines.
    (r"grep -rhs server_name /data/nginx/proxy_host", "fichier:npm_server_names.txt", 0),
    # Même utilitaire, voie Pangolin : l'API locale de Traefik (port 8080 dans
    # le conteneur). Motif propre à cette commande, sans collision possible.
    (r"wget -qO- http://127\.0\.0\.1:8080/api/http/routers", "fichier:traefik_routers.json", 0),
    # ── Parcours VPN d'accès distant (brique 27) ──
    # `docker --version` (prérequis) et `ufw allow 51820/udp` (ouverture du seul
    # port du tunnel) : deux motifs spécifiques, sans collision. Le `/udp` échappe
    # volontairement au générique `ufw allow \d+/tcp` plus bas — d'où cette entrée
    # dédiée, sans quoi le marqueur `ufw_wg_ok` ne serait jamais posé (étape rouge).
    # Le reste des commandes du parcours retombe sur l'existant : `mkdir -p`,
    # `cat > …/compose.yaml`, `docker compose -f … up -d`, `curl -fsS`, et le check
    # `grep -q 51820` (via FAKE_CHECKS du parcours).
    (r"docker --version", "fichier:docker_version.txt", 0),
    # Module noyau WireGuard chargé côté hôte (étape Prérequis) : présent dans le
    # scénario fake pour que `lsmod | grep -q '^wireguard '` (vérification) passe.
    (r"modprobe wireguard", "", 0),
    (r"cat > /etc/modules-load\.d/wireguard\.conf", "", 0),
    (r"^lsmod", "wireguard              53248  1\n", 0),
    (SUDO + r"ufw allow 51820/udp", "fichier:ufw_allow_port.txt", 0),
    # ── Catalogue : serveur SFTP (atmoz/sftp, brique 78) ──
    # Deux `sh -c` propres à cette étape : la création des clés d'hôte, et
    # l'écriture de `users.conf` (variante « sans écraser » du heredoc). Le reste
    # retombe sur l'existant (`mkdir -p`, `chown`, `cat > …/compose.yaml`, `up -d`).
    (SUDO + r"sh -c .*ssh-keygen -q -t ed25519", "", 0),
    (SUDO + r"(?s:sh -c .*cat > \S+/sftp/users\.conf)", "", 0),
    (SUDO + r"chmod 600 \S+/sftp/users\.conf", "", 0),
    # Fiche « Ouvrir ses services » : page de test du site statique (écriture sans écraser).
    (SUDO + r"(?s:sh -c .*cat > \S+/www/index\.html)", "", 0),
    (SUDO + r"chown 1001:1001 \S+", "", 0),
    # Drive SFTPGo (parcours « Accéder à ses services », 15/11/2026) : ajout de
    # l'entrée drive au compose (script reconnaissable à sa copie `.avant-drive`).
    # La condition « SFTPGo installé » partage l'entrée du parcours *arr, plus
    # bas ; le `up -d`, le check et la vérification passent par
    # FAKE_ETAT/FAKE_CHECKS du parcours.
    (r"avant-drive", "", 0),
    # ── Parcours « Contribuer à Tor » (brique 28) ──
    # EN TÊTE, motifs spécifiques : l'écriture du `torrc` (aucune autre commande de
    # l'appli n'écrit ce fichier), la lecture des journaux du maillon (avant le
    # `docker logs --tail 50 (?!-)` du Dépannage, plus bas, et avant le `docker logs`
    # générique), et la vérification qui cherche la ligne « reachable » (phrase
    # unique, sans collision — mais placée avant le `docker logs` générique). Le
    # reste retombe sur l'existant : `mkdir -p`, `cat > …/compose.yaml`,
    # `docker compose -f … up -d`, et `ufw allow \d+/tcp` (ports 9001/9002).
    (r"cat > \S+/torrc", "", 0),
    (r"docker logs --tail 50 tor-", "fichier:tor_logs.txt", 0),
    (r"Self-testing indicates your ORPort is reachable", "", 0),
    # Étape `relais` (installation native, sans Docker, 17/08/2026) : détection
    # d'architecture (la `condition` de l'étape) puis dépôt apt officiel du
    # projet Tor. Motifs spécifiques, sans collision avec le reste de la table —
    # notamment `apt-get install -y ca-certificates` (brique 14, prérequis d'un
    # autre dépôt) qui ne capte pas nos paquets `apt-transport-https gnupg`.
    (r"dpkg --print-architecture", "fichier:dpkg_architecture.txt", 0),
    (r"apt-get install -y apt-transport-https gnupg", "", 0),
    (r"sources\.list\.d/tor\.sources", "", 0),          # déclaration du dépôt
    (r"gpg --dearmor", "", 0),                           # clé de signature du dépôt
    (r"apt-get install -y tor deb\.torproject\.org-keyring",
     "fichier:apt_install_tor.txt", 0),
    (r"systemctl enable tor@default", "", 0),
    (r"systemctl restart tor@default", "", 0),           # + FAKE_ETAT relais_installe (tor_relais.py)
    # ── Parcours « Héberger pour ses proches » (brique 29) ──
    # Mumble ouvre son port SANS suffixe /tcp (il écoute en TCP ET UDP) : le
    # générique `ufw allow \d+/tcp` plus bas ne le capterait pas. Minecraft (25565/tcp)
    # et GoToSocial (via NPM, aucun port propre) retombent sur l'existant, comme les
    # `mkdir -p`, `cat > …/compose.yaml` et `docker compose -f … up -d`.
    (SUDO + r"ufw allow 64738", "fichier:ufw_allow_port.txt", 0),
    # ── Parcours *arr stack (Prowlarr/qBittorrent/Sonarr/Radarr) ──
    # Le port P2P de qBittorrent s'ouvre en TCP ET en UDP : le `/udp` échappe au
    # générique `ufw allow \d+/tcp` plus bas, même raison que WireGuard ci-dessus.
    (SUDO + r"ufw allow 6881/udp", "fichier:ufw_allow_port.txt", 0),
    # Configuration de départ de qBittorrent, `.env` PUID/PGID de chaque stack,
    # `chown` de la médiathèque au compte SSH (numéros calculés côté serveur) et
    # présence d'Uptime Kuma (condition de l'étape facultative « Surveiller ») :
    # aucune sortie, succès.
    (r"cat > \S+/qBittorrent\.conf", "", 0),
    (r"PUID=%s", "", 0),
    (r'chown -R "\$u:\$g" ', "", 0),
    (r'chown "\$u:\$g" ', "", 0),          # médiathèque préparée par Jellyfin (catalogue)
    (r"docker inspect uptime-kuma >/dev/null", "", 0),
    # Garde de l'étape Seerr (parcours *arr) : Jellyfin présent, pas d'ancien
    # Jellyseerr. Aucune sortie, succès.
    (r"docker inspect jellyfin >/dev/null 2>&1 \|\| \{ echo 'Jellyfin introuvable", "", 0),
    # Branchement d'Uptime Kuma sur `arr` : AVANT le `\buptime\b` générique (brique 06).
    (r"docker network connect arr uptime-kuma", "", 0),
    # Médiathèque ajoutée au compose de SFTPGo (parcours *arr, étape facultative) :
    # le script et la condition « SFTPGo installé ».
    (r"avant-mediatheque", "", 0),
    (r"chown 1000:1000 \S+/perso ", "", 0),                    # dossier perso pour SFTPGo
    (r"test -f \S+/sftpgo/compose\.yaml$", "", 0),
    # ── Catalogue de logiciels (brique 26) — étape `adguard` ──
    # AdGuard Home ouvre le port DNS 53 en TCP ET en UDP : le `/udp` échappe au
    # générique `ufw allow \d+/tcp` plus bas, même raison que WireGuard. Le
    # `53/tcp` et le port console `3000/tcp` retombent, eux, sur ce générique ;
    # le marqueur `adguard_ok` est posé par la DERNIÈRE commande de l'étape
    # (`ufw allow 3000/tcp`, cf. FAKE_ETAT de catalogue.py). mkdir / cat > compose
    # / `up -d` retombent sur l'existant.
    (SUDO + r"ufw allow 53/udp", "fichier:ufw_allow_port.txt", 0),
    # ── Catalogue de logiciels (brique 26) — étape `pgstats` ──
    # Deux fragments SQL propres à cette étape (aucune autre commande de l'appli
    # ne les contient) : la commande de restart, elle, retombe plus bas sur le
    # générique `\bdocker (start|stop|restart) \S+\b` (aucune fixture dédiée
    # nécessaire). Le CHECK/VÉRIFICATION de cette étape (`extname=`) passe, lui,
    # par FAKE_CHECKS du parcours — jamais par cette table.
    (r"ALTER SYSTEM SET shared_preload_libraries", "ALTER SYSTEM\n", 0),
    (r"CREATE EXTENSION IF NOT EXISTS pg_stat_statements", "CREATE EXTENSION\n", 0),
    # ── Catalogue de logiciels (brique 26) — corrections de composes ──
    # Plusieurs stacks donnent leur dossier de données à l'utilisateur interne du
    # conteneur (pgAdmin uid 5050, Trilium uid 1000, SFTPGo uid 1000) faute de
    # quoi il ne peut pas y écrire. La fixture `chown` couvre n'importe quel
    # couple uid:gid — sortie vide, exit 0. Sans elle, ces commandes sortiraient
    # en 127 et l'étape resterait ROUGE en --fake
    # (cf. test_chaque_etape_se_deroule…).
    (r"chown -R \d+:\d+", "", 0),
    # Fiche « accès depuis Internet » (usage_box) — étape `installer_ddclient`
    # (déplacée du catalogue). Sans cette entrée, l'installation de ddclient retombe
    # en 127 (aucun apt-get install générique en table) : son marqueur `ddclient_ok`
    # ne serait jamais posé (le marqueur n'est posé que si la commande renvoie 0),
    # l'étape resterait ROUGE en --fake. Aucune autre commande de l'appli n'installe
    # ddclient : motif spécifique, sans risque.
    (r"apt-get install -y ddclient", "", 0),
    # Catalogue, étape `languagetool` : installation d'unzip, puis téléchargement
    # et décompression des n-grams (`sh -c`). Motifs spécifiques, sortie vide.
    (r"apt-get install -y unzip", "", 0),
    (SUDO + r"sh -c .*ngram-data/ngrams-fr", "", 0),
    # Catalogue, étape `rallly` : la clé de session (32 octets) est tirée sur le
    # serveur et AJOUTÉE au .env (`>>`). Aucune autre commande de l'appli ne lit
    # `/dev/urandom` avec `od` : motif spécifique, sortie vide.
    (SUDO + r"sh -c .*od -An -N32 -tx1 /dev/urandom", "", 0),
    # Catalogue, accélération matérielle de Jellyfin (02/12/2026). La démo a une
    # puce Intel (condition `renderD128` → 0) et pas de carte NVIDIA (→ 1). Les
    # deux scripts sont sur plusieurs lignes : `(?s)` pour que `.*` les traverse.
    # vainfo : sortie d'un HD 530 (Skylake, pilote iHD), courte ; le résumé du
    # script de réglages est celui que ce même vainfo produit (cf.
    # tests/test_jellyfin_gpu.py, qui exécute le vrai script).
    (r"/sys/class/drm/renderD\*", "", 0),
    (r"/sys/bus/pci/devices/\*.*0x10de", "", 1),
    ("(?s)" + SUDO + r"sh -c .*group_add", "Puce graphique ajoutée au compose (groupe render : 993).\n", 0),
    # vainfo est précédé de la recherche du nœud de rendu (`sh -c`, sans sudo) ;
    # `^sh` l'empêche de prendre le script des réglages (`sudo sh -c`).
    (r"(?s)^sh -c .*jellyfin-ffmpeg/vainfo", "fichier:vainfo_jellyfin.txt", 0),
    ("(?s)" + SUDO + r"sh -c .*HardwareAccelerationType",
     "Mode de transcodage : qsv\n"
     "Formats décodés par la puce : h264 hevc mpeg2video vc1 vp8\n"
     "Encodage par la puce : oui ; en HEVC : oui\n"
     "Encodeurs basse consommation : H.264 non, HEVC non\n"
     "Vidéos HDR converties par la puce (tone mapping) : non\n", 0),
    (r"docker compose -f \S+ start \S+$", "", 0),
    # ── Assistant d'installation — parcours « Docker + applis » (brique 14) ──
    # EN TÊTE DE TABLE, et ce n'est pas cosmétique. Deux collisions réelles :
    #   • `\buptime\b` (brique 06) matche « uptime-kuma » — le tiret est une
    #     frontière de mot — et capterait le compose de la stack ;
    #   • `docker compose -f` (brique 05) capterait nos `up -d`.
    # Inversement, nos regex exigent ` up -d` / ` run --rm` IMMÉDIATEMENT après le
    # fichier compose : les commandes de la brique 05, qui intercalent
    # ` --project-directory …`, ne matchent pas et gardent leur propre fixture
    # (non-régression verrouillée par tests/test_docker_apps.py).
    # Le check `docker ps … grep -qx dockge` passe, lui, par FAKE_CHECKS.
    # Familles de réseaux (core/reseaux.py) : création idempotente par chaque
    # entrée du catalogue et des parcours qui en rejoignent une. Le
    # `inspect || create` est une seule commande ; cette entrée la fait réussir
    # (exit 0) dans les deux cas.
    # « arr » est le même mécanisme pour le parcours *arr stack (Prowlarr/qBittorrent/
    # Sonarr/Radarr) : ces quatre stacks vivent chacune dans leur propre compose et
    # doivent pourtant se joindre par nom de conteneur. « bdd » est le même mécanisme
    # pour le parcours *bases_de_donnees* (MariaDB/Redis/MongoDB/InfluxDB, plus le
    # raccordement d'un PostgreSQL existant via `docker network connect bdd
    # postgres-metier` — cette même entrée fait réussir la commande composée, dont
    # `connect` fait partie, puisque `inspect bdd` y apparaît aussi).
    (r"docker network (create|inspect) (fichiers|bureautique|medias|web|coffre|mail|supervision|arr|bdd)\b", "", 0),
    (r"docker compose -f \S+ up -d", "fichier:compose_up_generique.txt", 0),
    (r"docker compose up -d", "fichier:compose_up_dockge.txt", 0),
    # Redémarrage d'un service déjà déployé sans réécrire son compose (catalogue,
    # étape opencloud_radicale : dépose un fichier de config puis redémarre).
    (r"docker compose -f \S+ restart \S+", "", 0),
    (r"docker run --rm hello-world", "fichier:docker_hello_world.txt", 0),
    (r"apt-get install -y ca-certificates", "", 0),
    (r"install -m 0755 -d", "", 0),
    (r"curl -fsS", "", 0),                                   # clé GPG + ping Dockge
    (r"chmod a\+r", "", 0),
    (r"sources\.list\.d/docker\.list", "", 0),               # dépôt Docker
    (r"apt-get install -y docker-ce", "fichier:apt_install_docker.txt", 0),
    (r"usermod -aG docker", "", 0),
    (r"cat > \S+/compose\.yaml", "", 0),                     # écriture des composes
    (r"cat > \S+/homepage/config/(?:settings|services)\.yaml", "", 0),
    (r"cat > \S+/glance\.yml", "", 0),                       # config Glance
    (r"cat > \S+/\.env", "", 0),                             # fichier .env (Nextcloud, brique 14)
    (r"cat > \S+/uploads\.ini", "", 0),                      # limites PHP de WordPress (catalogue)
    (r"cat > \S+/radicale/config", "", 0),                   # config ini Radicale (catalogue)
    (r"cat > \S+/mailpit/ui-auth", "", 0),                   # mot de passe de l'interface Mailpit (catalogue)
    (r"cat > \S+/ntfy/admin\.env", "", 0),                   # mot de passe du compte admin ntfy (catalogue)
    # Création du compte admin ntfy (catalogue) : sortie réelle de `ntfy user add`.
    (r"docker exec --env-file \S+/ntfy/admin\.env ntfy ntfy user add",
     "user admin added with role admin\n", 0),
    (r"cat > \S+/opencloud/config/proxy\.yaml", "", 0),      # routes caldav/carddav (catalogue)
    (r"cat > \S+/collecte\.py", "", 0),                      # script du collecteur (brique 75)
    # Lecture de l'historique du collecteur (brique 75, format ligne par ligne
    # depuis le 08/12/2026 : `core.glances.commande_lecture_historique_serveur`).
    # Même réponse pour la lecture complète et l'incrémentale (rien de neuf).
    # Regex spécifique AVANT toute regex `cat` générique qui la capterait sinon.
    (r"glances/historique/historique\.jsonl \]; then",
     "fichier:glances_historique_serveur_jsonl.txt", 0),
    # .env des stacks du catalogue : root:docker en 640 — `docker compose`,
    # lancé sans sudo, doit le lire (un 600 root donnait « permission denied »).
    (r"chgrp docker \S*\.env", "", 0),
    (r"chmod 640 \S*\.env", "", 0),
    # Fichier de mot de passe de l'interface Mailpit : même traitement.
    (r"chgrp docker \S*/mailpit/ui-auth", "", 0),
    (r"chmod 640 \S*/mailpit/ui-auth", "", 0),
    (r"ufw allow \d+/tcp", "fichier:ufw_allow_port.txt", 0),
    # Sauvegarde de la configuration (brique 30). La commande d'archive est un
    # bloc « ( umask 077; … ) » qui CONTIENT uname/docker ps/df/crontab : sa
    # regex doit passer AVANT toutes celles-là pour ne pas être captée.
    (r"umask 077", "fichier:tar_config.txt", 0),
    # Détection du compte à la connexion (`core/ssh.py`). Un UID non nul : le
    # mode simulation exerce ainsi le chemin `sudo`, qui est le plus complexe
    # des deux — un serveur factice en root ne testerait rien.
    (r"^id -u$", "1000\n", 0),
    # Détection de l'IP LAN à la connexion (`core/ssh.py`, jeton `__HOST_LAN__`
    # de `core/parcours.py`). Volontairement différente de l'hôte de connexion
    # utilisé par les tests (`config_test`, souvent `serveur.local` ou une IP
    # de test) : un fake qui reprendrait la même valeur masquerait un bug de
    # substitution (les deux jetons seraient toujours égaux en simulation).
    (r"ip -4 -o addr show scope global up", "192.168.1.50\n", 0),
    # ── Dépannage (31) et Audit (32) : le jeu « serveur malade / mal réglé » ──
    # EN AMONT du bloc Postgres et de TOUT ce qui suit, et ce n'est pas
    # cosmétique : quatre regex déjà en table capteraient ces commandes neuves.
    #   • `docker inspect --format` (brique 05) prendrait nos quatre `--format`
    #     spécifiques → chaque regex est ancrée sur le format EXACT demandé ;
    #   • `\bdocker logs\b` (brique 02) prendrait `docker logs --tail 50` ;
    #   • `\bdu -sh\b` (brique 04) prendrait le `du` des `-json.log` ;
    #   • `\becho\b` (générique) prendrait `echo | openssl s_client …` et la
    #     lecture de `daemon.json`, qui contient un `echo` de repli.
    # Symétriquement, nos regex sont ancrées pour ne RIEN capter de ce qui suit :
    #   • `^timedatectl\s*$` et non `timedatectl` — sinon le `set-timezone` du
    #     parcours 13 (plus bas) recevrait la sortie de `timedatectl` nue ;
    #   • `systemctl is-active` / `is-enabled` et non `systemctl` — sinon les
    #     `enable --now fail2ban`, `reload ssh`, `restart cron` des parcours ;
    #   • `PermitRootLogin` et non `sshd_config` — sinon le `tee
    #     /etc/ssh/sshd_config.d` du parcours 13 ;
    #   • `df --output=…itotal` (inodes) distinct de `df -h`, qui garde son entrée plus bas pour la
    #     Console (un `df -h` tapé à la main rend toujours `df.txt`).
    # `tests/test_diagnostic.py::test_completude_du_mode_simulation` verrouille
    # tout cela : il résout chaque commande dans CETTE table et vérifie qu'elle
    # reçoit bien la fixture attendue, pas seulement qu'elle en reçoit une.
    #
    # Conteneur (31) — l'état d'un conteneur, sa boucle, sa sortie, ses logs.
    (r"docker ps -a --filter name=", "fichier:docker_ps_conteneur.txt", 0),
    (r"docker inspect --format '\{\{\.RestartCount\}\}'",
     "fichier:docker_inspect_restartcount.txt", 0),
    (r"docker inspect --format '\{\{\.State\.ExitCode\}\}",
     "fichier:docker_inspect_etat.txt", 0),
    (r"docker inspect --format '\{\{if \.State\.Health\}\}",
     "fichier:docker_health.txt", 0),
    (r"docker logs --tail 50 (?!-)", "fichier:docker_logs_erreur.txt", 0),
    (r"\bdocker port\b", "fichier:docker_port.txt", 0),
    # Système (31) — disque plein à 96 %, inodes à 100 %, OOM killer, horloge.
    (r"df -h -x tmpfs .*--output=", "fichier:df_plein.txt", 0),
    (r"df -x tmpfs.*itotal", "fichier:df_inodes.txt", 0),
    (SUDO + r"dmesg -T", "fichier:dmesg_oom.txt", 0),
    (r"^timedatectl\s*$", "fichier:timedatectl.txt", 0),
    # Docker et journal systemd (31/32).
    (r"systemctl is-active", "fichier:systemctl_is_active.txt", 0),
    (r"systemctl is-enabled", "fichier:systemctl_is_enabled.txt", 0),
    (r"du -sh /var/lib/docker/containers", "fichier:du_docker_logs.txt", 0),
    (r"journalctl --disk-usage", "fichier:journalctl_disk_usage.txt", 0),
    (r"journalctl -u ssh", "fichier:journalctl_ssh.txt", 0),
    (r"journalctl -u docker", "fichier:journalctl_docker.txt", 0),
    # Réseau / HTTPS (31). Le certificat est à 5 jours dans la fixture partagée.
    (SUDO + r"ss -lntp", "fichier:ss_lntp.txt", 0),
    (r"getent hosts", "fichier:getent_hosts.txt", 0),
    (r"openssl s_client", "fichier:openssl_enddate.txt", 0),
    (r"curl -s -o /dev/null", "fichier:curl_http_status.txt", 0),
    # Parcours à voies « Accéder à ses services » (12/10/2026). Le serveur
    # simulé n'a aucune voie installée : la détection ne trouve rien et les
    # étapes « Quitter l'ancienne voie » sont non concernées (exit 1) ; leur
    # boucle d'arrêt réussit si on la lance quand même.
    (r"^docker ps --format '\{\{\.Names\}\}' \| grep -qx (pangolin|nginx-proxy-manager|wg-easy)$", "", 1),
    # Même serveur simulé, repérage par nom ou image (CMD_CONTENEURS_IMAGES) :
    # aucun conteneur des trois voies, le carrefour ne met rien en avant.
    (r"^docker ps --format '\{\{\.Names\}\} \{\{\.Image\}\}'$",
     "fichier:docker_ps_noms_images.txt", 0),
    (r"^! noms=\$\(docker ps -a --format '\{\{\.Names\}\}'\) \|\| ", "", 1),
    (r'docker compose -f "\$f" stop', "", 0),
    # Gestes de réparation (31) : succès silencieux, aucun effet simulé.
    (r"docker compose --project-directory \S+ restart", "", 0),
    (r"fail2ban-client unban", "", 0),
    (r"truncate -s 0", "", 0),
    (r"systemctl restart docker", "", 0),
    (r"systemctl restart systemd-journald", "", 0),
    # Audit (32) — le jeu « serveur mal réglé ». La regex du parc complet passe
    # avant celle d'un conteneur seul (leurs formats ne se recouvrent pas, mais
    # l'ordre du plus spécifique au plus général reste la règle de la table).
    (r"docker inspect --format '\{\{\.Name\}\} \{\{\.HostConfig\.RestartPolicy\.Name\}\}'",
     "fichier:docker_inspect_restart.txt", 0),
    (r"docker inspect --format '\{\{\.HostConfig\.RestartPolicy\.Name\}\}'",
     "fichier:docker_inspect_policy_un.txt", 0),
    (r"docker compose ls", "fichier:compose_ls.txt", 0),
    # Gestes de l'audit. Le script d'écriture de `daemon.json` passe AVANT la
    # lecture : il contient lui aussi « daemon.json », et la regex de lecture le
    # capterait — le mode simulation répondrait alors « voici le fichier » à une
    # demande d'écriture.
    # Ancrage sur `python3 -m json.tool`, l'étape de validation : elle
    # n'appartient qu'au script d'écriture. (Auparavant on ancrait sur le
    # marqueur du here-document ; celui-ci a disparu quand le script est passé
    # sous `sudo`, l'entrée standard servant désormais au mot de passe.)
    (r"python3 -m json\.tool", "ECRIT|/etc/docker/daemon.json\n", 0),
    (r"systemctl enable docker", "", 0),
    (r"daemon\.json", "fichier:daemon_json.txt", 0),
    (r"journald\.conf", "fichier:journald_conf.txt", 0),
    (r"docker ps --format '\{\{\.Ports\}\}'", "fichier:docker_ps_ports.txt", 0),
    # Couverture des sauvegardes (brique 53) — un nom par ligne, RIEN d'autre
    # (voir `couverture_sauvegarde.CMD_DOCKER_PS`) : ancrée sur `-a --format`
    # pour ne jamais capter la variante SANS `-a` des checks de parcours
    # (`docker ps --format '{{.Names}}' | grep -qx dockge`), qui passe par
    # `FAKE_CHECKS`, pas par cette table.
    # « Mes applications » : nom, projet Compose et image (`etat_applications`).
    (r"^docker ps -a --format '\{\{\.Names\}\}\|\{\{\.Label", "fichier:docker_ps_projets.txt", 0),
    (r"docker ps -a --format '\{\{\.Names\}\}'", "fichier:docker_ps_noms.txt", 0),
    (r"PermitRootLogin", "fichier:sshd_config.txt", 0),
    # ── Santé des conteneurs — état applicatif (brique 41) ──
    # EN AMONT du `\bdocker ps\b` générique (plus bas) et du `docker inspect
    # --format` de la brique 05 : nos deux commandes sont ancrées sur leur forme
    # exacte, sans collision.
    #   • l'inspection groupée commence par `{{.Name}}|{{.RestartCount}}` — aucun
    #     autre `--format` de l'appli ne débute ainsi (la 05 fait `{{.Config...`,
    #     la 32 `{{.Name}} {{.HostConfig...` avec une ESPACE, pas un « | ») ;
    #   • les journaux `json-file` les plus gros utilisent `du -ab`, distinct du
    #     `du -sh` de la 04 et du `du -sh /var/lib/docker/containers` d'un seul
    #     conteneur (31).
    # Le démon (`systemctl is-active docker`) retombe VOLONTAIREMENT sur la
    # fixture partagée `systemctl_is_active.txt` (« active »), déjà en table (31).
    (r"docker inspect --format '\{\{\.Name\}\}\|\{\{\.RestartCount\}\}",
     "fichier:docker_inspect_sante.txt", 0),
    (r"du -ab /var/lib/docker/containers", "fichier:du_container_logs.txt", 0),
    # ── Page Postgres (brique 21) ──
    # EN AMONT du bloc restauration ci-dessous, et ce n'est pas cosmétique : la
    # requête « bases » et la requête « tables » contiennent `pg_size_pretty`,
    # qui est justement la regex du contrôle de restauration (brique 20). Sans
    # cette antériorité, elles recevraient la sortie `pg_bases_tailles.txt`, au
    # mauvais format et sans les séparateurs \x1f/\x1e.
    # Chaque regex est ancrée sur un fragment SQL propre à une seule requête du
    # catalogue de `postgres_fiches.py`.
    (r"pg_postmaster_start_time", "fichier:pg_apercu.txt", 0),
    (r"pg_encoding_to_char", "fichier:pg_bases.txt", 0),
    (r"FROM pg_namespace n WHERE", "fichier:pg_schemas.txt", 0),
    (r"pg_stat_user_tables", "fichier:pg_tables.txt", 0),
    (r"FROM pg_extension e", "fichier:pg_extensions.txt", 0),
    (r"FROM pg_roles r", "fichier:pg_roles.txt", 0),
    (r"FROM pg_stat_activity a ORDER BY", "fichier:pg_activite.txt", 0),
    (r"pg_terminate_backend", "fichier:pg_terminate.txt", 0),
    # Entretien : psql n'écrit rien sur ces trois ordres. `VACUUM (ANALYZE)`
    # avant `ANALYZE` par principe, même si les deux motifs ne se recouvrent pas.
    (r"VACUUM \(ANALYZE\)", "", 0),
    (r"-c ANALYZE", "", 0),
    (r"REINDEX DATABASE", "", 0),
    # Écritures par script (volet « Créer », brique 21 ; volet « Préparer » et
    # gestes de schéma, brique 64) : le SQL part sur l'entrée standard, donc la
    # commande est LA MÊME quel que soit l'ordre exécuté. Une seule entrée les
    # couvre — inutile d'écrire une fixture par geste que le mode simulation
    # serait de toute façon incapable de distinguer.
    #
    # Mais elle ne peut PAS rendre une sortie vide, et c'est nouveau (29/08/2026) :
    # psql écrit une étiquette par ordre exécuté, et la page traite désormais une
    # sortie vide comme « le script n'est jamais arrivé jusqu'à psql » — le
    # symptôme du bug `docker exec` sans `-i`. Une fixture vide ferait donc
    # échouer en simulation ce qui réussit en vrai.
    (r"ON_ERROR_STOP=1 -f -", "fichier:psql_script.txt", 0),
    # Restauration (brique 20). Les regex SPÉCIFIQUES avant les génériques ;
    # `Config.Image` avant le `docker inspect --format` de la brique 05.
    (r"^gzip -t", "", 0),                                    # intégrité gzip
    (r"pg_restore --list", "", 0),                           # intégrité .dump (sortie → /dev/null)
    (r"\bpg_restore\b", "", 0),                              # restauration (test et réelle)
    (r"tar tzf .*nextcloud_", "fichier:tar_nextcloud.txt", 0),
    (r"tar xzOf .* config/config\.php", "fichier:nextcloud_config_php.txt", 0),
    (r"docker inspect --format '\{\{\.Config\.Image\}\}'", "postgres:16\n", 0),
    (r"docker compose -p gs-test-restauration", "", 0),      # up -d / down -v du bac à sable
    (r"cat > .*compose\.yaml", "", 0),                       # écriture du compose de test
    (r"^gunzip -c", "", 0),                                  # chargements psql / tar
    (r"\bcreatedb\b", "", 0),
    (r"pg_size_pretty", "fichier:pg_bases_tailles.txt", 0),  # contrôle bases + tailles
    (r"SELECT count\(\*\) FROM pg_tables", "17\n", 0),       # contrôle nombre de tables
    # Restauration MariaDB (brique 49) — jumeau réduit du bloc Postgres
    # ci-dessus. Les deux requêtes spécifiques AVANT le `mariadb -u` générique
    # (chargement bac à sable ET restauration réelle) : les deux commandes se
    # chevauchent sinon (mêmes mots-clés `mariadb -uroot`).
    (r"CONCAT\(table_schema", "fichier:maria_bases_tailles.txt", 0),
    (r"SELECT count\(\*\) FROM information_schema\.tables", "17\n", 0),
    (r"mariadb-admin ping", "", 0),                          # attente du bac à sable
    (r"mariadb -u", "", 0),                                  # chargement / restauration réelle
    # Restauration Mongo/Redis/Influx (brique 58) — jumelles réduites du bloc
    # MariaDB ci-dessus. Les attentes (mongosh/redis-cli/influx ping) et les
    # dumps de sécurité (mongodump/redis-cli SAVE/influx backup) réutilisent
    # déjà les fixtures génériques posées plus bas dans cette table (54/55) ;
    # seules les commandes propres à la restauration manquent ici.
    (r"\bmongorestore\b", "", 0),                            # chargement / restauration réelle
    (r"listDatabases.*\.length", "3\n", 0),                  # contrôle : bases MongoDB restaurées
    (r"redis-cli.*DBSIZE", "42\n", 0),                       # contrôle : clés Redis restaurées
    (r"^docker restart\b", "", 0),                           # Redis : rechargement du RDB au démarrage
    (r"\binflux restore\b", "", 0),                          # chargement / restauration réelle
    # Reconstruction automatique après un serveur neuf (brique 52). Le
    # `docker ps -a` NU (sans --filter/--format) est distinct de tous les
    # autres motifs `docker ps` de la table — ancré (`^…$`) pour ne jamais
    # capter une variante plus spécifique déjà présente ailleurs.
    (r"^docker ps -a$", "fichier:docker_ps_a_vide.txt", 0),
    (r"find \S+ -mindepth 1 -maxdepth 1 -type d -printf", "", 0),
    (r"tar xzf \S+ -C / ", "", 0),                           # extraction d'une stack
    # Archive « à froid » (ArchiveSpec.mode="arret", OpenCloud) : conteneur
    # jetable tar GNU sur `--volumes-from`, en sauvegarde (script sh -c qui
    # contient AUSSI le `docker inspect` ci-dessous — d'où sa place avant lui)
    # comme en restauration. Sortie redirigée vers un fichier : rien à rendre.
    (r"--volumes-from \S+ debian:bookworm-slim tar --xattrs", "", 0),
    (r"docker inspect -f '\{\{\.State\.Running\}\}'", "true\n", 0),
    # Sauvegarde de la configuration (brique 30) — suite.
    (r"tar tzf", "fichier:tar_tzf_config.txt", 0),
    (r"tar xzOf", "fichier:tar_xzf_member.txt", 0),
    (r"ufw status numbered", "fichier:ufw_status_numbered.txt", 0),
    (r"apt-mark showmanual", "fichier:apt_mark_showmanual.txt", 0),
    # ── Mises à jour système APT (brique 22) ──
    # EN AMONT des regex `apt` des parcours 13/14, et ce n'est pas cosmétique :
    #   • la commande d'état contient des `echo` → elle serait captée par le
    #     `\becho\b` générique du bas de table ;
    #   • `apt-get -y … dist-upgrade` doit passer avant `apt-get -y upgrade`.
    # Inversement, nos regex sont assez spécifiques (`apt-check`, ` -s `, ` -y `)
    # pour ne capter aucune commande des parcours (non-régression : les tests
    # test_base_saine / test_docker_apps restent verts).
    (r"apt-check --human-readable", fixture_etat_apt, 0),
    (r"apt-get -s .*dist-upgrade", fixture_liste_apt, 0),
    (r"apt-get -y .*dist-upgrade", "fichier:apt_dist_upgrade.txt", 0),
    (r"apt-get -y .*--no-remove install .*=", "fichier:apt_upgrade_securite.txt", 0),
    (r"dpkg --audit", "fichier:dpkg_audit_ok.txt", 0),
    (r"dpkg .*--configure -a", "fichier:dpkg_configure_reprise.txt", 0),
    # `sudo apt-get update` n'a pas de fixture dédiée : la commande est
    # EXACTEMENT celle du parcours 13, et sa fixture `apt_update.txt` est déjà
    # une sortie `Hit:`/`Get:` fidèle. En ajouter une seconde, inatteignable,
    # aurait été un mensonge de plus à maintenir.
    # ── Micrologiciels (firmware, fwupd — brique 43) ──
    # EN AMONT du `\becho\b` générique du bas de table : la commande d'état
    # (`build_etat_cmd`) contient `echo "@@UPGRADES"` etc., qui serait capté
    # sinon. Les fixtures d'état portent DÉJÀ les marqueurs @@UPGRADES/@@META
    # (comme `apt_etat.txt`), car le mode --fake sert le stdout composé entier.
    # Les trois sous-commandes fwupd sont des sous-chaînes distinctes (aucune
    # collision entre elles ni avec le reste de la table).
    (r"fwupdmgr get-upgrades", fixture_etat_fwupd, 0),   # lecture (fake à état)
    (r"fwupdmgr refresh", "fichier:fwupd_refresh.txt", 0),
    (r"fwupdmgr update", "fichier:fwupd_update.txt", 0),  # + bascule « à jour »
    # Détection de l'OS — utilisé par « Tester la connexion » des Réglages.
    (r"\buname\b", "fichier:uname.txt", 0),
    # Tableau de bord (brique 01). `docker stats` avant `docker ps` pour éviter
    # que la regex `ps` n'attrape la commande stats. L'inspection groupée des
    # bind mounts est ancrée sur `json .Mounts`, absent de toute autre commande
    # de l'appli — aucune collision avec l'inspection santé de la brique 41
    # (`{{.Name}}|{{.RestartCount}}`).
    (r"docker inspect --format '\{\{\.Name\}\}\|\{\{json \.Mounts\}\}",
     "fichier:docker_inspect_mounts.txt", 0),
    # Commande EXACTE du tableau de bord (`--no-trunc --format '{{json .}}'`) :
    # fixture dédiée, distincte de `docker_ps.txt` (partagée par ailleurs et
    # comptée à 8 conteneurs dans plusieurs tests), avec un conteneur
    # `nicolargo/glances` en plus pour démontrer la supervision avancée
    # (marge dashboard). Avant la fixture générique `\bdocker ps\b` plus bas.
    (r"docker ps -a --no-trunc --format '\{\{json \.\}\}'",
     "fichier:docker_ps_dashboard.txt", 0),
    # Supervision Glances (marge dashboard) : un seul aller-retour groupé
    # (plugins utiles, API 5 puis 4) via `docker exec … python3 -c "…"`, même
    # idiome que les boutons de `core/services_exemples.py::_GLANCES`. `(?s)` :
    # le script passé à python3 tient sur plusieurs lignes.
    # Compteurs réseau du serveur (tuile « Réseau » du Tableau de bord). Réponse
    # figée : en simulation, le débit calculé reste à 0, ce qui est juste.
    (r"^cat /proc/uptime /proc/net/dev$", "fichier:proc_net_dev.txt", 0),
    # Historique en mémoire de Glances 5 (lu sans collecteur) : AVANT l'entrée
    # générique ci-dessous, qui le capterait sinon.
    (r"(?s)docker exec glances python3 -c.*/history",
     "fichier:glances_historique_memoire.json", 0),
    (r"(?s)docker exec glances python3 -c.*61208/api/",
     "fichier:glances_api_all.txt", 0),
    # Page Applications : résolution et lectures strictement passives du
    # stockage sélectionné. À placer avant les `df`/`du` génériques plus bas.
    # Page Stockage, onglet Docker : liste des volumes (courte, trois volumes
    # au format réel de `docker volume ls --format '{{json .}}'`).
    (r"docker volume ls --format '\{\{json \.\}\}'",
     "fichier:docker_volume_ls.txt", 0),
    (r"docker volume inspect --format '\{\{\.Mountpoint\}\}'",
     "fichier:docker_volume_mountpoint.txt", 0),
    (r"du -sh -- .*__DF__", "fichier:app_storage_analysis.txt", 0),
    (r"find .* -mindepth 1 -maxdepth 1 .*base64 -w0",
     "fichier:app_storage_list.txt", 0),
    (r"\bdocker stats\b", "fichier:docker_stats.txt", 0),
    # ── Redémarrer le serveur (brique 44) ──
    # Détections en lecture seule (jamais de sudo). La fixture LUKS porte les
    # DEUX marqueurs (CRYPTTAB + un maillon `crypt`) pour que, combinée à la
    # fixture dropbear (PRET), le mode simulation exerce le cas « LUKS +
    # dropbear prêt » de la carte (le plus riche des quatre du tableau §4).
    # `reboot` est un no-op : FakeSshService ne coupe pas vraiment la connexion
    # — la brique assume que --fake ne rejoue pas le cycle complet
    # chute→dropbear→déverrouillage→reboot (réseau réel, seconde connexion
    # paramiko, clé d'hôte : non simulables utilement, voir §Fixtures).
    # Racine chiffrée ? (brique 44, revue le 27/09/2026 : chaîne `lsblk -s`, plus
    # `/etc/crypttab`) — détection de la carte ET condition du chapitre dropbear.
    (r"lsblk -snlo TYPE", "fichier:redemarrage_detect_luks.txt", 0),
    (r"dpkg-query -W -f=\. dropbear-initramfs", "fichier:redemarrage_detect_dropbear.txt", 0),
    (SUDO + r"reboot$", "", 0),
    # Santé serveur (brique 06). Placé AVANT `docker ps` pour que la liste des
    # conteneurs arrêtés ne soit pas captée par la fixture du tableau de bord.
    (r"docker ps -a --filter status=exited", "fichier:ps_exited.txt", 0),
    (r"docker system df", "fichier:docker_system_df.txt", 0),
    (r"docker image ls -f dangling=true", "fichier:image_dangling.txt", 0),
    (r"docker container rm", "", 0),
    (r"docker image rm", "", 0),
    (r"docker builder prune", "", 0),
    (r"\buptime\b", "fichier:uptime.txt", 0),
    # Console intégrée (brique 11) : démo de commande arbitraire en --fake.
    (r"\bwhoami\b", "fichier:whoami.txt", 0),
    (r"\bfree -m\b", "fichier:free.txt", 0),
    (r"\bdf -h\b", "fichier:df.txt", 0),
    # Taille des services (brique 71). `-sb` (octets) ne croise pas le `-sh`
    # ci-dessous, mais l'entrée reste au-dessus pour que l'ordre dise l'intention.
    (r"du -b --max-depth=1", "fichier:du_stacks.txt", 0),
    (r"\bdu -sh\b", "fichier:du_backups.txt", 0),
    (r"\bdocker ps\b", "fichier:docker_ps.txt", 0),
    # Visionneuse de logs (brique 02). Avec ` -f`, FakeSshService garde le flux
    # ouvert après avoir égrené les lignes (voir _FakeStreamReader.follow).
    # Avec `--timestamps` (option « Date et heure », cochée d'office), les mêmes
    # lignes précédées de l'horodatage UTC en nanosecondes que Docker ajoute.
    (r"\bdocker logs\b.*--timestamps", "fichier:docker_logs_horodates.txt", 0),
    (r"\bdocker logs\b", "fichier:docker_logs.txt", 0),
    (r"\bdocker compose\b.*\blogs\b", "fichier:docker_stack_logs.txt", 0),
    (r"\bjournalctl\b.*--unit=ssh\.service", "fichier:ssh_logs.txt", 0),
    # Mises à jour (brique 05). Le digest nextcloud (différent du local → MAJ
    # dispo) est placé AVANT le digest générique (identique → à jour). Ce sont
    # des digests d'INDEX, de même nature que les RepoDigests locaux : c'est
    # toute la correction du 27/07/2026 (voir core.updates.parse_index_digest).
    (r"docker compose .*\bconfig --format json\b", "fichier:compose_config_stopped.json", 0),
    (r"docker compose .*\b(?:pull|up)\b", "fichier:compose_update.txt", 0),
    (r"find .* -name 'compose", "fichier:find_stacks.txt", 0),
    (r"for img in .*docker image inspect --format", "fichier:inspect_digests_batch.txt", 0),
    (r"docker image inspect --format", "fichier:inspect_digests.txt", 0),
    (r"docker inspect --format '\{\{\.Name\}\}\|\{\{\.Image\}\}'",
     "fichier:runtime_image_ids_batch.txt", 0),
    (r"docker inspect --format '\{\{\.Image\}\}'", "fichier:runtime_image_ids.txt", 0),
    (r"docker buildx imagetools inspect .*nextcloud",
     "fichier:buildx_digest_nextcloud.txt", 0),
    (r"docker buildx imagetools inspect", "fichier:buildx_digest_generic.txt", 0),
    # Numéro lu sur `:latest` (simulation : vaultwarden 1.37.1 épinglé, latest
    # republié en 1.37.2 → « version plus récente dispo »).
    (r"gs-latest-version", "1.37.2\n", 0),
    # Sonde du plugin buildx : présente en simulation (code 0), donc la campagne
    # se déroule normalement. Les deux entrées suivantes ne servent qu'au cas
    # contraire — elles existent pour que rien ne plante si on le simule.
    (r"docker buildx version", "fichier:buildx_version.txt", 0),
    (r"apt-cache policy docker-buildx", "fichier:apt_policy_buildx.txt", 0),
    (r"apt-get install -y docker-buildx", "fichier:apt_install_buildx.txt", 0),
    # Panneau Nextcloud (brique 03) — occ. Du plus spécifique au plus général :
    # le statut est en JSON (précédé d'avertissements pour tester le parsing),
    # puis maintenance on/off, l'ajout d'index, et un fourre-tout occ générique.
    (r"php occ status", "fichier:occ_status.json", 0),
    (r"php occ maintenance:mode --on", "fichier:occ_maintenance_on.txt", 0),
    (r"php occ maintenance:mode --off", "fichier:occ_maintenance_off.txt", 0),
    (r"php occ db:add-missing-indices", "fichier:occ_indices.txt", 0),
    (r"php occ ", "fichier:occ_generic.txt", 0),
    # Emporter / importer une application (brique 74). AVANT le `find … -printf`
    # générique (historique des sauvegardes) et le `tar czf -` de l'archive :
    # ces commandes-ci sont plus spécifiques et seraient sinon absorbées.
    (r"docker inspect -f '\{\{\.Name\}\}\|\{\{\.Config\.Image\}\}",
     "fichier:inspect_stack.txt", 0),                         # image + dossier de la stack
    (r"-name '\*\.manifest\.json'", "fichier:paquets_manifestes.txt", 0),   # paquets du support
    (r"cat > \S+\.manifest\.json", "", 0),                   # écriture du manifeste
    (r"cat /\S+\.manifest\.json", "fichier:paquet_manifest.json", 0),      # lecture du manifeste
    (r"tar czf \S+ --null -T", "", 0),                        # archive des fichiers de la stack
    (r"tar xzf \S+\.stack\.tar\.gz", "", 0),                 # remise en place compose/.env
    (r"\bcp -f\b", "", 0),                                    # copie du paquet vers la destination
    (r"^test -d ", "", 0),                                    # le dossier du support existe-t-il
    # Sauvegardes (brique 04). Du plus spécifique au plus général ; les dumps et
    # l'archive n'ont pas de sortie (redirection vers un fichier côté serveur),
    # la progression passe par `stat -c %s` et le récap par `ls -lh`.
    (r"SELECT datname", "fichier:psql_datnames.txt", 0),      # lister les bases
    (r"\bpg_dumpall\b", "", 0),                               # dump global
    (r"\bpg_dump\b", "", 0),                                  # dump d'une base
    (r"\bmariadb-dump\b", "", 0),                              # dump MariaDB (brique 48)
    (r"\bmongodump\b", "", 0),                                # dump MongoDB (brique 54)
    (r"redis-cli.*SAVE\b", "", 0),                            # dump Redis (brique 55)
    (r"\binflux backup\b", "", 0),                            # dump InfluxDB (brique 55)
    (r"tar czf -", "", 0),                                    # archive Nextcloud (compression dans le conteneur)
    (r"stat -c %s", "89128960", 0),                           # progression : 85 Mo
    (r"\bls -lh\b", "fichier:ls_lh.txt", 0),                  # récap fin de dump
    (r"find .* -printf", "fichier:find_backups.txt", 0),      # historique
    (r"\bmkdir -p\b", "", 0),                                 # création des dossiers
    # Envoi d'un fichier dans une stack (explorateur de stockage) : dossier privé
    # temporaire, puis mise en place gardée, puis ménage (`rm -f … ; rmdir …`).
    (r"^mktemp -d /tmp/gestionnaire-envoi\.", "/tmp/gestionnaire-envoi.FAKE01\n", 0),
    (SUDO + r"sh -c .*gestionnaire-envoi\.", "", 0),
    # Envoi d'un dossier : vérification préalable de la place libre (rien à dire = assez).
    (SUDO + r"sh -c .*df -Pk -- /tmp", "", 0),
    # Renommage d'un fichier ou d'un dossier d'une stack.
    (SUDO + r"sh -c .*mv -T -n -- ", "", 0),
    (r"^rm -f -- /tmp/gestionnaire-envoi\.", "", 0),
    (r"^rm ", "", 0),                                         # suppression / ménage
    # Disque de sauvegarde chiffré (brique 10). `luksFormat` en fake = no-op :
    # aucun disque réel n'est touché, la séquence destructive est démontrable.
    # `isLuks /dev/sdc` (0 = chiffré) AVANT le générique (1 = pas LUKS).
    # Ces commandes portent `sudo` depuis le passage au compte non-root : les
    # regex `cryptsetup …` ne sont pas ancrées et l'absorbent, celles qui le
    # sont passent par `SUDO`. `lsblk`, `findmnt` et `mountpoint` restent nus.
    (r"^lsblk\b", "fichier:lsblk_disques.txt", 0),           # scan des disques
    (r"^sh -c .*findmnt -n -o SOURCE --target", "", 0),   # identité exacte d'un montage
    (r"findmnt -n -o SOURCE --target.*\bumount\b", "", 0), # démontage gardé du transport
    (r"^findmnt\b", "fichier:findmnt_root.txt", 0),          # disque système (/)
    (r"cryptsetup isLuks /dev/sdc", "", 0),                  # sdc = conteneur LUKS
    (r"cryptsetup isLuks", "", 1),                           # les autres : pas LUKS
    (r"cryptsetup luksFormat", "", 0),                       # chiffrement (no-op fake)
    (r"cryptsetup luksOpen", "", 0),                         # ouverture du volume
    (r"cryptsetup luksClose", "", 0),                        # verrouillage
    (r"cryptsetup luksUUID", "99999999-8888-7777-6666-555555555555", 0),
    (SUDO + r"mkfs", "", 0),                                 # formatage ext4
    (r"^mountpoint -q", "", 0),                              # vérif « disque monté »
    (SUDO + r"mount ", "", 0),                               # montage
    (SUDO + r"umount ", "", 0),                              # démontage
    (SUDO + r"chown \S+ /", "", 0),                          # propriété du point de montage (ext4)
    # Sauvegardes automatiques (brique 15). `echo "$HOME"` résout le dossier de
    # l'appli côté serveur : à placer AVANT le `echo` générique plus bas.
    (r'echo "\$HOME"', "/home/admin\n", 0),                   # résolution de $HOME
    (r"crontab -l", "fichier:crontab_actuel.txt", 0),        # crontab existante (sans notre bloc)
    (r"crontab -", "", 0),                                   # écriture de la crontab (stdin) — APRÈS -l
    (r"cat > .*sauvegarde\.sh", "", 0),                      # écriture du script (stdin)
    (r"^chmod ", "", 0),                                     # chmod 700 du script
    (r"tail -n .* .*sauvegarde\.log", "fichier:auto_log.txt", 0),  # « Voir le journal »
    (r"cat .*derniere\.json", "fichier:derniere.json", 0),  # statut de la dernière exécution
    # Script installé, relu par la fiche « Ce qui est programmé sur le serveur » :
    # un vrai texte de `generer_script`. AVANT le motif d'exécution ci-dessous.
    (r'^cat "\$HOME"/\S*sauvegarde\.sh 2>/dev/null', "fichier:script_sauvegarde_auto.txt", 0),
    (r"sauvegarde\.sh", "fichier:run_auto.txt", 0),         # exécution du script (« Lancer maintenant »)
    # Assistant d'installation — parcours « Base saine » (brique 13). Serveur
    # simulé : Kubuntu neuf, utilisateur `yannis` non-root (sudo → `sudo -S -p ''`,
    # d'où des regex SANS le préfixe sudo). Les checks/conditions à MARQUEUR passent
    # par FAKE_CHECKS/FAKE_ETAT du parcours ; ici, seules figurent les réponses des
    # ACTIONS et les deux checks à valeur FIXE (get-default, id -un).
    (r"systemctl get-default", "fichier:systemctl_get_default.txt", 0),  # bureau présent
    (r'test "\$\(id -un\)" != root', "", 0),                             # non-root (exit 0)
    (r"\bapt-get update\b", "fichier:apt_update.txt", 0),
    (r"apt-get -y upgrade", "fichier:apt_upgrade.txt", 0),               # + FAKE_ETAT maj_faites
    (r"systemctl mask sleep.target", "", 0),                            # + FAKE_ETAT veille_ok
    (r"timedatectl set-timezone", "", 0),                               # + FAKE_ETAT fuseau_ok
    (r"cat > /etc/ssh/sshd_config.d", "", 0),                           # drop-in sshd
    (r"\bsshd -t\b", "", 0),                                            # validation config
    (r"systemctl reload ssh", "", 0),                                   # + FAKE_ETAT sshd_durci
    # Pare-feu : une règle par port où sshd écoute (`listenaddress` de `sshd -T`
    # + port de la connexion en cours).
    (r'ufw allow "\$p/tcp"', "fichier:ufw_allow.txt", 0),
    (r"ufw --force enable", "fichier:ufw_enable.txt", 0),               # + FAKE_ETAT ufw_actif
    (r"apt-get install -y fail2ban", "fichier:apt_install_fail2ban.txt", 0),
    (r"cat > /etc/fail2ban/jail.local", "", 0),                        # jail.local
    (r"> /etc/fail2ban/jail\.d/gestionnaire-ssh\.local", "", 0),       # ports SSH de fail2ban
    (r"enable --now fail2ban", "", 0),                                 # + FAKE_ETAT fail2ban_ok
    # Carte Santé : `build_status_cmd` (core/fail2ban.py) émet un script au format
    # `JAIL|…`/`BAN|…`. Ancré sur `banip --with-time`, propre à ce script, il PASSE
    # AVANT le générique `fail2ban-client status` ci-dessous (qui rend le détail
    # d'une seule jail, format incompatible avec `parse_status`). La fixture inclut
    # la jail `sshd` : sans elle, la carte afficherait à tort « SSH n'est pas protégé ».
    (r"banip --with-time", "fichier:fail2ban_status_carte.txt", 0),      # carte Santé
    (r"fail2ban-client status", "fichier:fail2ban_status_sshd.txt", 0),  # vérification
    (r"apt-get install -y unattended-upgrades", "fichier:apt_install_unattended.txt", 0),
    (r"cat > /etc/apt/apt.conf.d/20auto-upgrades", "", 0),             # + FAKE_ETAT maj_auto_ok
    (r"cat > /etc/apt/apt\.conf\.d/51gestionnaire-docker", "", 0),     # dépôt Docker (parcours Docker)
    # Déverrouillage distant du disque chiffré (brique 45, chapitre optionnel de
    # "Base saine"). Les checks/conditions à MARQUEUR (installé ?, port ok ?, clé
    # ok ?) passent par FAKE_CHECKS du parcours, comme ci-dessus ; la condition
    # commune du chapitre (`CONDITION_RACINE_CHIFFREE`) réutilise TELLE QUELLE la
    # fixture fixe de la brique 44 ("redemarrage_detect_luks.txt", plus haut dans
    # cette table), jamais dupliquée ici. Ici : uniquement les réponses des
    # ACTIONS (étapes "commandes") et du dépôt de clé réel (étape spéciale,
    # jamais exécutée en --fake, mais couverte par prudence pour le mode réel).
    (r"apt-get install -y dropbear-initramfs", "fichier:apt_install_dropbear.txt", 0),
    (r"cat > /etc/dropbear/initramfs/dropbear\.conf", "", 0),          # + FAKE_ETAT dropbear_port_ok
    (r"update-initramfs -u", "fichier:update_initramfs.txt", 0),       # + FAKE_ETAT dropbear_initramfs_ok
    (r"install -d -m 700 /etc/dropbear/initramfs", "", 0),             # depot de cle reel (poser_cle_dropbear)
    (r"Interface reseau", "fichier:dropbear_reseau_infos.txt", 0),      # étape dropbear_mac (lecture seule)
    # Assistant d'installation — parcours « Bases de données » : health-checks
    # génériques pour les moteurs sans parcours dédié (Postgres et MariaDB ont
    # déjà leurs fixtures ping ci-dessous / plus haut). Réponse inconditionnelle,
    # comme pg_isready et mariadb-admin ping : ces commandes ne construisent
    # aucun état, elles constatent juste qu'un serveur répond.
    (r"redis-cli.*ping", "PONG\n", 0),
    (r"mongosh.*ping", "1\n", 0),
    (r"influx ping", "", 0),
    # Assistant d'installation — parcours « PostgreSQL seul ». Le fake à état du
    # parcours decide si les checks sont deja verts ; ici, on fournit les sorties
    # des actions et des preuves affichees.
    (r"apt-get install -y postgresql postgresql-contrib", "fichier:apt_install_postgresql.txt", 0),
    (r"systemctl enable --now postgresql", "", 0),
    (r"SELECT version\(\)", "fichier:psql_version.txt", 0),
    (r"\bpg_lsclusters\b", "fichier:pg_lsclusters.txt", 0),
    (r"\bpg_isready\b", "/var/run/postgresql:5432 - accepting connections\n", 0),
    (r"install -d -m 0755 /etc/postgresql/\*/main/conf\.d", "", 0),
    (r"tee /etc/postgresql/\*/main/conf\.d/90-gestionnaire-primary\.conf", "", 0),
    (r"systemctl restart postgresql", "", 0),
    (r"SELECT name \|\| '=' \|\| setting FROM pg_settings", "fichier:psql_replica_settings.txt", 0),
    # Accès distant à la base par tunnel SSH (compte `pgtunnel` + rôle en lecture
    # seule). Les checks/vérifications à marqueur passent par FAKE_CHECKS du
    # parcours ; ici, seules les COMMANDES et la vérification du rôle.
    (r"\buseradd\b", "", 0),                                  # + FAKE_ETAT pgtunnel_ok
    (r"passwd --lock", "fichier:passwd_lock.txt", 0),
    (r"install -d -m 700 -o pgtunnel", "", 0),
    (r"getent passwd", "fichier:getent_passwd_pgtunnel.txt", 0),
    (r"91-pgtunnel\.conf", "", 0),                             # drop-in sshd du compte
    # Ancré sur le `>>` du dépôt (brique 19) : sans cette ancre, la regex
    # capterait AUSSI la lecture et l'écriture de la cible « tunnel » de la
    # page Sécurité (brique 63), qui portent le même chemin — et rendrait une
    # liste vide, code 0. Une fixture qui répond à côté est pire qu'une absente.
    (r">> /home/pgtunnel/\.ssh/authorized_keys", "", 0),        # dépôt de la clé restreinte
    # psql SANS requête en argument (13/10/2026) : la requête et son mot de passe
    # arrivent par l'entrée standard, que le fake ignore. Création du rôle de
    # consultation et « ALTER sinon CREATE » de `replicator` passent toutes deux
    # par cette commande ; ancrée en fin de ligne pour ne capter qu'elle.
    (r"docker exec -i postgres-metier psql -U postgres -v ON_ERROR_STOP=1$", "", 0),
    (r"GRANT CONNECT ON DATABASE", "GRANT\n", 0),
    # + FAKE_ETAT tunnel_role_ok : trois ordres en une commande, trois lignes.
    (r"GRANT USAGE ON SCHEMA public", "GRANT\nGRANT\nALTER DEFAULT PRIVILEGES\n", 0),
    (r"\brolsuper\b", "fichier:psql_role_consultation.txt", 0),
    # Tunnel de réplication PostgreSQL (partie réplica du parcours « postgresql »). La clé du
    # tunnel se génère dans le ~/.ssh de l'utilisateur du réplica ; l'unité systemd
    # porte le tunnel permanent. Les checks/vérifications à marqueur passent par
    # FAKE_CHECKS du parcours ; ici, seules les COMMANDES et l'affichage de la clé.
    (r"install -d -m 700 /etc/pg-replica-tunnel", "", 0),     # dossier root de la clé
    (r"ssh-keygen -t ed25519 -N", "", 0),                     # génération de la clé du tunnel
    (r"cat /etc/pg-replica-tunnel/id_tunnel\.pub",
     "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILfakereplicatunnelkey00000000000000000000 pg-replica-tunnel\n", 0),
    # Essai à blanc du tunnel (`ssh -W`) : il DOIT réussir avant qu'on installe le
    # service, c'est tout l'objet de l'étape `essai_tunnel_replica`. Une sortie
    # vide et un code 0, comme le vrai `-W` qui reçoit une fin de fichier.
    (r"-W 127\.0\.0\.1:5432", "", 0),                         # + FAKE_ETAT essai_tunnel_ok
    (r"cat > /etc/systemd/system/pg-replica-tunnel", "", 0),  # écriture de l'unité systemd
    (r"systemctl daemon-reload", "", 0),                      # prise en compte de l'unité
    (r"systemctl enable --now pg-replica-tunnel", "", 0),     # + FAKE_ETAT tunnel_systemd_ok
    # Commandes SQL et clone de la partie réplica. Sans ces fixtures, elles
    # sortiraient en 127 (aucune correspondance) : le déroulement complet en --fake
    # échouerait. Le clone `pg_basebackup` tourne dans un conteneur jetable.
    (r"SELECT pg_reload_conf", " pg_reload_conf \n----------------\n t\n(1 row)\n", 0),
    (r"pg_basebackup -h", "", 0),                             # + FAKE_ETAT basebackup_ok
    # Affichage seul (le check de l'étape passe, lui, par `grep -qx true$`).
    (r"SELECT pg_is_in_recovery", " pg_is_in_recovery \n-------------------\n t\n(1 row)\n", 0),
    # ── Réplication hors-site vers un second serveur (briques 59/60/62) ──
    # ORDRE IMPORTANT : `--list-only` (voir le contenu) et `--ignore-existing`
    # (récupérer, brique 62) AVANT le push (brique 59), car la commande de pull
    # porte elle aussi `--no-perms`. Aucune n'est destructive (jamais `--delete`
    # ni `--remove-source-files`, garde testée dans test_backup_distant.py).
    # Résultat du dernier envoi automatique (fichier écrit par le cron).
    (r"^cat \S*\.backup-distant/dernier-envoi", "fichier:etat_envoi_distant.txt", 0),
    (r"rsync -e .*--list-only", "fichier:rsync_list_distant.txt", 0),
    (r"rsync -e .*--ignore-existing", "", 0),
    (r"rsync -e .*--no-perms", "", 0),
    # Identité du second serveur (11/12/2026) : lecture de ses clés d'hôte
    # publiques, puis écriture du known_hosts dédié sur le primaire.
    (r"^cat /etc/ssh/ssh_host_\*_key\.pub$", "fichier:cles_hote_second_serveur.txt", 0),
    (r"umask 077 && mkdir -p .*\.backup-distant.* && cat > .*known_hosts\.tmp", "", 0),
    # Assistant d'installation — parcours de démonstration (brique 12). Placé
    # AVANT les génériques (`^\s*true`, `\becho\b`). `command -v htop`, la
    # condition `systemctl get-default` et le check `is-active cron` passent, eux,
    # par le fake à état du parcours (FAKE_CHECKS/FAKE_ETAT), pas par cette table.
    (r"apt-get install -y htop", "fichier:apt_install_htop.txt", 0),
    (r"\bsystemctl restart cron\b", "", 0),
    # Actions sur un conteneur (start/stop/restart) : succès silencieux.
    (r"\bdocker (start|stop|restart) \S+", "", 0),
    # Ping applicatif générique.
    (r"\becho\b", "fichier:echo_ok.txt", 0),
    # `true` : commande qui réussit sans sortie (santé de connexion).
    (r"^\s*true\s*$", "", 0),
    # ── Clés SSH autorisées (brique 33) ──
    # EN FIN DE TABLE, sans collision : les commandes de `core/cles_ssh.py` ont
    # été écrites pour n'en croiser aucune des regex ci-dessus. Deux détails ne
    # sont donc PAS cosmétiques dans le script d'écriture :
    #   • `install -d -m 700` plutôt que `mkdir -p` + `chmod` — le `\bmkdir -p\b`
    #     de la brique 04 capterait tout le script ;
    #   • `printf` plutôt que `echo` — le `\becho\b` générique ferait de même.
    # Le test `test_cles_ssh.py::test_les_commandes_tombent_sur_leur_fixture`
    # verrouille cette non-régression : il résout chaque commande dans CETTE
    # table et vérifie qu'elle reçoit bien la fixture attendue.
    # Brique 63 : trois cibles, donc trois fichiers DIFFÉRENTS. Les entrées par
    # cible passent avant les génériques de la brique 33 (première regex qui
    # matche), sans quoi basculer le sélecteur afficherait trois fois la même
    # liste — une démonstration qui ment, et un contrôle croisé d'empreintes
    # qui crierait à l'anomalie sur deux cibles sur trois.
    (r"ssh-keygen -lf .*pgtunnel", "fichier:ssh_keygen_lf_tunnel.txt", 0),
    (r"ssh-keygen -lf .*dropbear", "fichier:ssh_keygen_lf_dropbear.txt", 0),
    (r"ssh-keygen -lf", "fichier:ssh_keygen_lf.txt", 0),
    (r"authorized_keys\.bak-", "fichier:cp_backup.txt", 0),
    (r"GESTIONNAIRE_SERVEUR_CLES_EOF", "fichier:mv_atomique.txt", 0),
    (r"cat .*pgtunnel/\.ssh/authorized_keys", "fichier:authorized_keys_tunnel.txt", 0),
    (r"cat .*dropbear/initramfs/authorized_keys",
     "fichier:authorized_keys_dropbear.txt", 0),
    (r"cat .*authorized_keys", "fichier:authorized_keys.txt", 0),
]


def load_fixture_body(spec) -> str:
    """Résout la 2e colonne d'une fixture en texte.

    `fichier:nom.txt` -> contenu du fichier ; une fonction -> son résultat
    (fixture à état, brique 22) ; sinon le texte est renvoyé tel quel.
    Fichier manquant -> chaîne vide (le développeur verra le fichier absent).
    """
    if callable(spec):
        return spec()
    if spec.startswith("fichier:"):
        name = spec[len("fichier:"):]
        path = os.path.join(FIXTURES_DIR, name)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return fh.read()
        except OSError:
            return ""
    return spec
