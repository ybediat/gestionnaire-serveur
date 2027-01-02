"""parcours/base_saine.py — parcours « Base saine » (brique 13).

Ubuntu vierge → serveur sécurisé : accès SSH par clé, mot de passe coupé, pare-feu,
fail2ban, mises à jour de sécurité automatiques. Cible **Ubuntu Server 26.04 LTS**
nominal, **tolérance bureau** (Kubuntu/Lubuntu détecté et géré).

Ce fichier n'ajoute que du CONTENU : le moteur (brique 12, `core/parcours.py`) n'est
pas modifié. Voir `parcours/demo.py` pour l'anatomie détaillée du format.

────────────────────────────────────────────────────────────────────────────────
ENJEU N°1 : NE JAMAIS SE COUPER L'ACCÈS
────────────────────────────────────────────────────────────────────────────────
L'ordre des étapes est une **garantie de sûreté**, pas une préférence :

  • la clé SSH est installée ET testée par une VRAIE seconde connexion (étape 6)
    AVANT de couper l'authentification par mot de passe (étape 7). Le check de
    l'étape 6 cherche la clé publique de CE PC (jeton `__CLE_PC__`), pas un simple
    commentaire commun à toutes les clés de l'appli ; et la page refait l'essai de
    connexion par clé juste avant d'exécuter l'étape 7 (revue sécurité du 10/11/2026) ;
  • l'étape 7 est OPTIONNELLE (cochée par défaut : « Enchaîner » la propose) ;
  • le port SSH réellement écouté (`sshd -T`) est autorisé AVANT `ufw enable`
    (étape 8) — plus `ufw allow OpenSSH`, qui n'ouvrait que le 22 ;
  • toute config sshd est validée par `sshd -t` AVANT `systemctl reload ssh`, et
    écrite dans un DROP-IN (retour arrière = supprimer un fichier).

Ces invariants sont verrouillés par `tests/test_base_saine.py` : réordonner casse
les tests.

Scénario `--fake` : le serveur simulé est un **Kubuntu fraîchement installé,
utilisateur `yannis`** (non-root) — le chemin `sudo -S` est exercé, et l'étape
« veille » est concernée (clin d'œil au premier vrai serveur). Le disque racine y
est simulé **chiffré** (fixture partagée avec la brique 44, `lsblk -snlo TYPE …
| grep -qx crypt` → exit 0 fixe) : le chapitre optionnel de déverrouillage distant
ci-dessous (brique 45) y est donc pleinement CONCERNÉ, pas « non concerné ».

────────────────────────────────────────────────────────────────────────────────
BRIQUE 45 : CHAPITRE OPTIONNEL « DÉVERROUILLER À DISTANCE »
────────────────────────────────────────────────────────────────────────────────
En fin de fichier, un chapitre entièrement `optionnelle=True` +
`condition=CONDITION_RACINE_CHIFFREE` (`core/redemarrage.py`) : sur un disque
en clair, chaque étape
s'affiche « non concernée » et rien ne s'exécute. Jumelle appli : la brique 44
(`core/redemarrage.py`, `core/deverrouillage.py`, carte Santé) exécute le
redémarrage et le déverrouillage ; CE chapitre pose côté SERVEUR ce dont elle a
besoin (`dropbear-initramfs`, port dédié, clé). Seul point d'intégration : l'action
spéciale `poser_cle_dropbear` (`modules/installation.py`) écrit les quatre clés
`dropbear_*` du profil actif (`core/profils.py`) — voir
`core.deverrouillage.deverrouillage_configure`.
"""
from __future__ import annotations

import re
import shlex

from core.parcours import BlocAColler, Commande, Etape, Parcours, commande_ecrire_fichier_sudo
from core.redemarrage import CONDITION_RACINE_CHIFFREE

# Drop-in sshd : un fichier à part (retour arrière = le supprimer), jamais une
# modification en place de /etc/ssh/sshd_config.
#
# Le préfixe « 10- » n'est PAS cosmétique. sshd inclut `sshd_config.d/*.conf` en
# TÊTE de sa config et retient la PREMIÈRE valeur trouvée pour chaque option, les
# fichiers étant lus par ordre alphabétique. Or une install Ubuntu Server par
# l'ISO dépose `50-cloud-init.conf` avec `PasswordAuthentication yes` : un fichier
# « 90- » serait lu APRÈS et perdrait — le mot de passe SSH resterait actif malgré
# nous. « 10- » passe avant « 50- », donc c'est notre `no` qui gagne. (Un « 99- »
# ne corrigerait rien : c'est le piège classique.)
_DROPIN_SSHD = "/etc/ssh/sshd_config.d/10-gestionnaire.conf"

# Même principe pour journald (étape « rotation_journal », plus bas) : un
# fichier à part sous `journald.conf.d/`, jamais une édition de
# `/etc/systemd/journald.conf` en place. La contrainte d'ORDRE de `_DROPIN_SSHD`
# ci-dessus ne s'applique pas ici — `journald.conf` est livré entièrement
# commenté par Ubuntu (rien à faire perdre), et systemd fait gagner le
# drop-in le PLUS RÉCEMMENT lu en cas de conflit (l'inverse de sshd). Le
# préfixe « 10- » suit donc seulement la même convention de nommage, pas une
# nécessité d'ordre.
_DOSSIER_DROPIN_JOURNALD = "/etc/systemd/journald.conf.d"
_DROPIN_JOURNALD = f"{_DOSSIER_DROPIN_JOURNALD}/10-gestionnaire.conf"

# Le compte SSH n'est pas forcément root (voir l'étape « durcir_sshd » plus bas) :
# `PermitRootLogin no` ne peut être écrit que s'il existe un AUTRE compte pour
# continuer à administrer le serveur — sur un compte déjà root, l'écrire couperait
# le seul accès disponible. D'où un script qui teste le compte à l'EXÉCUTION plutôt
# qu'une `condition` d'étape : sur un compte root, on coupe quand même le mot de
# passe (toujours sûr), au lieu de sauter l'étape entière comme avant le 16/08/2026.
#
# Le nom du compte arrive en PREMIER ARGUMENT (`$1`), lu par `id -un` AVANT sudo
# (relecture sécurité du 21/12/2026) : à l'intérieur de `sudo sh -c`, `id -un`
# répond toujours « root », et `PermitRootLogin no` n'était donc jamais écrit.
_SCRIPT_DURCIR_SSHD = (
    'if [ "$1" = root ]; then '
    f'printf "%s\\n" "PasswordAuthentication no" "KbdInteractiveAuthentication no" '
    f"> {_DROPIN_SSHD}; "
    "else "
    f'printf "%s\\n" "PasswordAuthentication no" "KbdInteractiveAuthentication no" '
    f'"PermitRootLogin no" > {_DROPIN_SSHD}; '
    "fi"
)

# Check de l'étape : mot de passe coupé partout ; root coupé aussi quand le
# compte connecté n'est pas root (le même test que le script, côté compte).
_CHECK_DURCIR_SSHD = (
    'sudo sshd -T 2>/dev/null | awk -v compte="$(id -un)" '
    "'/^passwordauthentication no$/ {p = 1} /^permitrootlogin no$/ {r = 1} "
    "END {exit !(p && (r || compte == \"root\"))}'"
)

# Pare-feu : autoriser le(s) port(s) où sshd écoute VRAIMENT (revue sécurité du
# 10/11/2026). `ufw allow OpenSSH` n'ouvre que le 22 : un SSH déplacé sur un autre
# port aurait été fermé par `ufw --force enable`, à la prochaine connexion.
# Deux sources, additionnées (relecture du 15/11/2026) :
#   • les lignes `listenaddress` de `sshd -T` : elles portent TOUJOURS le port
#     réellement écouté. Les lignes `port` ne suffisent pas : avec
#     `ListenAddress 0.0.0.0:2222`, `sshd -T` affiche « port 22 » alors que sshd
#     n'écoute que sur 2222 ;
#   • le port côté serveur de la connexion EN COURS (4e champ de
#     `$SSH_CONNECTION`), passé en `$1` : sudo efface cette variable, elle est
#     donc lue par le shell de l'utilisateur, AVANT sudo (voir la commande). Ce
#     n'est pas le port saisi dans l'appli : derrière une redirection de box
#     (2222 → 22), c'est bien 22, celui du serveur.
# Aucun port trouvé : on échoue SANS rien modifier (plus de repli supposé sur 22),
# et la commande suivante de l'étape ne part pas.
# Calcul partagé par le pare-feu ET fail2ban : les deux doivent viser les mêmes
# ports, sinon fail2ban bannirait sur un port où SSH n'écoute pas.
_CALCUL_PORTS_SSH = (
    "ports=$(sshd -T 2>/dev/null | awk '$1==\"listenaddress\"{sub(/.*:/,\"\",$2); print $2}'); "
    'case "$1" in ""|*[!0-9]*) ;; *) ports="$ports $1" ;; esac; '
    "ports=$(printf '%s\\n' $ports | sort -u); "
    '[ -n "$ports" ] || { echo "Port SSH introuvable : rien n\'a été modifié." >&2; exit 1; }; '
)

_SCRIPT_UFW_SSH = (
    _CALCUL_PORTS_SSH
    + 'for p in $ports; do ufw allow "$p/tcp" || exit 1; done'
)

# fail2ban : un fichier à part dans `jail.d`, lu APRÈS `jail.local`, qui ne
# fixe que les ports de la jail `sshd` (défaut de fail2ban : `ssh`, soit le 22
# seul). Relecture du 15/11/2026. Retour arrière = supprimer ce fichier.
_FICHIER_PORTS_FAIL2BAN = "/etc/fail2ban/jail.d/gestionnaire-ssh.local"
_SCRIPT_PORTS_FAIL2BAN = (
    _CALCUL_PORTS_SSH
    + 'liste=$(echo $ports | tr " " ","); '
    + 'printf "%s\\n" "# Ajouté par Gestionnaire Serveur : ports où SSH écoute." '
    + f'"[sshd]" "port = $liste" > {_FICHIER_PORTS_FAIL2BAN}'
)


def _commande_ports_ssh(script: str) -> str:
    """`sudo sh -c '<script>' sh <port de la connexion>`.

    `${SSH_CONNECTION##* }` (dernier champ = port côté serveur de la connexion
    en cours) est développé par le shell de l'utilisateur, AVANT sudo qui
    efface cette variable, puis transmis au script en `$1`. Un seul sudo, en
    tête (règle : un sudo par commande)."""
    return f'sudo sh -c {shlex.quote(script)} sh "${{SSH_CONNECTION##* }}"'


# ── Déverrouillage distant du disque chiffré (brique 45, chapitre optionnel) ──
# Port DÉDIÉ, distinct du SSH normal (22) : c'est ce qui permet à la brique 44 de
# savoir « c'est l'heure de déverrouiller » (ce port répond) plutôt qu'une
# connexion SSH normale. Constante PUBLIQUE : réutilisée par `modules/installation.py`
# (action spéciale `poser_cle_dropbear`) pour renseigner `dropbear_port` — un seul
# nombre à faire vivre aux deux endroits, jamais recopié.
PORT_DROPBEAR = 2222

# Emplacement RÉCENT de dropbear-initramfs (Ubuntu 26.04, cible nominale de ce
# parcours) — le même que teste en premier `core.redemarrage.build_detect_dropbear_cmd()`.
# Constantes PUBLIQUES : réutilisées par `modules/installation.py` pour construire
# la commande de dépôt de clé (étape spéciale `dropbear_cle`). L'ANCIEN emplacement
# (`/etc/dropbear-initramfs/`) n'est testé qu'en LECTURE (checks ci-dessous), par
# prudence sur d'autres versions ; l'ÉCRITURE ne vise que le récent — chemins à
# confirmer sur le vrai serveur (§À valider de la brique 45).
DROPBEAR_DOSSIER = "/etc/dropbear/initramfs"
DROPBEAR_AUTHORIZED_KEYS = f"{DROPBEAR_DOSSIER}/authorized_keys"
_DROPBEAR_CONF = f"{DROPBEAR_DOSSIER}/dropbear.conf"
_DROPBEAR_CONF_ANCIEN = "/etc/dropbear-initramfs/dropbear.conf"
_DROPBEAR_AUTHORIZED_KEYS_ANCIEN = "/etc/dropbear-initramfs/authorized_keys"

# Condition commune à TOUT le chapitre : racine chiffrée ? — la MÊME que la carte
# Redémarrer (brique 44), importée de `core.redemarrage`. Ce n'est plus « un
# /etc/crypttab non vide » (révision du 27/09/2026) : un disque de sauvegarde ouvert
# au démarrage y a sa ligne sans que la racine soit chiffrée. Sur un système en
# clair, exit != 0 → chaque étape du chapitre s'affiche « non concernée ».
_CONDITION_RACINE_CHIFFREE = CONDITION_RACINE_CHIFFREE
_SECTION_DROPBEAR = "Déverrouiller le disque chiffré à distance (optionnel)"

# Checks d'idempotence, partagés entre `check` et `verification` de chaque étape
# « commandes » du chapitre (une seule vérité, pas de risque de les faire diverger).
_CHECK_DROPBEAR_INSTALLE = "dpkg-query -W -f=. dropbear-initramfs 2>/dev/null"
# `sudo sh -c '...'`, PAS deux `sudo` séparés (règle : un seul `sudo` par
# commande, voir `reecrire_sudo`) : `dropbear.conf` est créé root-only (comme
# `authorized_keys`, voir plus bas), donc une lecture de SON CONTENU (`grep`,
# contrairement à `test -s`) échoue en « permission denied » (grep : code 2)
# pour un compte non-root — constaté sur le vrai serveur le 17/08/2026 : le
# check restait en échec en boucle alors que l'écriture avait bien réussi.
_CHECK_DROPBEAR_PORT = (
    "sudo sh -c "
    + shlex.quote(
        f'grep -q -- "-p {PORT_DROPBEAR}" {_DROPBEAR_CONF} 2>/dev/null || '
        f'grep -q -- "-p {PORT_DROPBEAR}" {_DROPBEAR_CONF_ANCIEN} 2>/dev/null'
    )
)
# Un seul `sudo sh -c '...'`, même raison que _CHECK_DROPBEAR_PORT juste au-dessus.
# `test -s` (pas `grep`, aucun besoin de lire le contenu) espérait se passer de
# sudo — l'hypothèse tenait pour le FICHIER (`authorized_keys` root-only), mais
# pas pour le DOSSIER qui le contient : `construire_depot_cle_dropbear`
# (`modules/installation.py`) le crée en `install -d -m 700`, donc même un
# `test -s` d'un compte non-root échoue dès qu'il doit TRAVERSER ce dossier —
# constaté sur le vrai serveur le 17/08/2026, même symptôme que le port : la
# clé est bien déposée, mais ce check la déclare absente. Voir aussi
# `core.redemarrage.build_detect_dropbear_cmd`, qui lit le même dossier et a le
# même correctif (sudo_si_disponible côté Santé, jamais de dialogue surprise).
_CHECK_DROPBEAR_CLE = (
    "sudo sh -c "
    + shlex.quote(
        f"test -s {DROPBEAR_AUTHORIZED_KEYS} || test -s {_DROPBEAR_AUTHORIZED_KEYS_ANCIEN}"
    )
)

# Étape « Fixer l'adresse réseau de l'initramfs » : ligne `IP=` dans
# `initramfs.conf`. Lu via `sudo sh -c` comme les autres checks du chapitre (un
# fichier de /etc/initramfs-tools peut être restreint selon l'installation).
_INITRAMFS_CONF = "/etc/initramfs-tools/initramfs.conf"

# Fragment COMMUN au check et à la commande : retrouve, côté serveur, l'adresse
# par laquelle l'appli est connectée, sa carte, son masque et la passerelle de
# CE réseau. Retour d'expérience du 11/11/2026 : l'ancienne méthode prenait « la
# première adresse et la première route par défaut ». Or une ligne `IP=` posée
# à l'installation est recopiée par l'initramfs d'Ubuntu dans /run/netplan à
# chaque démarrage : l'ancienne adresse restait sur la carte, devant celle de la
# box, et l'étape la relisait — la boucle se refermait sur une adresse morte.
#
# L'adresse vient de `$SSH_CONNECTION` (3ᵉ champ = adresse du serveur qui a reçu
# la connexion), passé en argument `$1` du `sh -c` : sudo efface l'environnement,
# il faut donc l'étendre AVANT sudo (côté shell de l'utilisateur). Aucun secret.
#
# Garde-fous (la variable `err` reçoit le motif, rien n'est écrit) :
#   • adresse publique ou hors réseaux privés (10/8, 172.16/12, 192.168/16) :
#     refus — couvre une IP publique et les VPN en 100.64/10 (Tailscale…) ;
#   • adresse absente des cartes du serveur : refus ;
#   • aucune route par défaut DE CETTE CARTE dont la passerelle est dans le
#     réseau de l'adresse : refus — couvre un VPN en adresse privée (wg0 n'a
#     pas de passerelle dans la table principale) et l'ancienne route morte.
# Pas d'apostrophe (le tout est entre apostrophes) ; arithmétique POSIX seule.
_FRAGMENT_ADRESSE_CONNEXION = (
    f"f={_INITRAMFS_CONF}; err=; ifc=; cidr=; gw=; m=; "
    # 3e champ de SSH_CONNECTION : « client port_client SERVEUR port_serveur ».
    'set -- $1; a=$3; '
    'case $a in '
    '10.*|192.168.*|172.1[6-9].*|172.2[0-9].*|172.3[01].*) ;; '
    '"") err="adresse de connexion inconnue";; '
    '*) err="connexion par $a, qui n est pas une adresse de reseau local (adresse publique ou VPN)";; '
    'esac; '
    # Carte qui porte l'adresse (2e mot de la ligne `ip -o`) et son préfixe.
    'if [ -z "$err" ]; then n=0; p=; '
    'for w in $(ip -4 -o addr show to "$a/32"); do n=$((n+1)); '
    '[ $n = 2 ] && ifc=${w%@*}; case $p in inet) cidr=$w;; esac; p=$w; done; '
    '[ -n "$ifc" ] && [ "${cidr%/*}" = "$a" ] || '
    'err="adresse $a introuvable sur les cartes du serveur"; fi; '
    # Masque depuis le préfixe (/24 → 255.255.255.0).
    'if [ -z "$err" ]; then q=${cidr#*/}; '
    'for i in 1 2 3 4; do '
    'if [ "$q" -ge 8 ]; then b=255; q=$((q-8)); '
    'elif [ "$q" -gt 0 ]; then b=$((256-(1<<(8-q)))); q=0; '
    'else b=0; fi; m="$m${m:+.}$b"; done; fi; '
    # res ADRESSE MASQUE → adresse du réseau (ET octet par octet).
    'res() { o="$IFS"; IFS=.; set -- $1 $2; IFS="$o"; '
    'echo $(($1&$5)).$(($2&$6)).$(($3&$7)).$(($4&$8)); }; '
    # Passerelle : la première route par défaut de la carte DANS ce réseau.
    'if [ -z "$err" ]; then r=$(res "$a" "$m"); p=; '
    'for w in $(ip -4 route show default dev "$ifc"); do '
    'if [ "$p" = via ] && [ -z "$gw" ] && [ "$(res "$w" "$m")" = "$r" ]; then gw=$w; fi; '
    'p=$w; done; '
    '[ -n "$gw" ] || '
    'err="aucune passerelle du reseau de $a sur $ifc (connexion par VPN ?)"; fi; '
)

# Check : la ligne `IP=` doit fixer l'adresse ET la passerelle de la connexion.
# Si elle ne correspond plus (box changée, adresse d'installation…), l'étape
# repasse « à faire » et la relancer répare. Si la connexion ne permet pas de
# juger (VPN, adresse publique), on se contente de la présence de la ligne :
# mieux vaut ne rien affirmer que réclamer une réparation impossible d'ici.
_CHECK_DROPBEAR_IP = "sudo sh -c " + shlex.quote(
    _FRAGMENT_ADRESSE_CONNEXION
    + 'if [ -z "$err" ]; then grep -q "^IP=$a:[^:]*:$gw:" "$f"; '
    'else grep -q "^IP=[0-9]" "$f"; fi'
) + ' gestionnaire "$SSH_CONNECTION"'

# UN seul `sudo sh -c '...'` (règle du `sudo` unique). Aucune écriture tant que
# le fragment ci-dessus n'a pas tout trouvé. Répare aussi un `initramfs.conf`
# supprimé à la main, depuis la copie `.bak-gestionnaire` (sans copie : refus).
_COMMANDE_DROPBEAR_IP = "sudo sh -c " + shlex.quote(
    _FRAGMENT_ADRESSE_CONNEXION
    + '[ -z "$err" ] || { echo "$err : rien n a ete modifie"; exit 1; }; '
    'if grep -qs "^IP=" /etc/initramfs-tools/conf.d/* 2>/dev/null; then '
    'echo "IP= deja definie dans conf.d : rien n a ete modifie"; exit 1; fi; '
    'b="$f.bak-gestionnaire"; '
    'if [ ! -e "$f" ]; then '
    'if [ -e "$b" ]; then cp -p "$b" "$f" || exit 1; '
    'echo "$f etait absent : remis depuis la copie $b"; '
    'else echo "$f absent et aucune copie : rien n a ete modifie"; exit 1; fi; fi; '
    '[ -e "$b" ] || cp -p "$f" "$b"; '
    'sed -i "/^IP=/d" "$f"; '
    'echo "IP=$a::$gw:$m::$ifc:none" >> "$f"; '
    'echo "Ligne posee : IP=$a::$gw:$m::$ifc:none"; '
    # Autres adresses sur la carte : souvent l'ancienne ligne IP= recopiée
    # au démarrage ; elle partira au prochain redémarrage (après reconstruction).
    'autres=; p=; for w in $(ip -4 -o addr show dev "$ifc" scope global); do '
    'case $p in inet) [ "${w%/*}" = "$a" ] || autres="$autres ${w%/*}";; esac; '
    'p=$w; done; '
    '[ -z "$autres" ] || echo "Note : $ifc porte aussi$autres. Si c est une ancienne '
    'adresse fixee, elle disparaitra au prochain redemarrage, une fois l initramfs reconstruit."'
) + ' gestionnaire "$SSH_CONNECTION"'


_CHECK_MAJ_AUTO = (
    "dpkg-query -W -f='${Status}' unattended-upgrades 2>/dev/null | grep -q 'ok installed' && "
    "apt-config dump | grep -qx 'APT::Periodic::Unattended-Upgrade \"1\";' && "
    "apt-config dump | grep -qx 'APT::Periodic::Update-Package-Lists \"1\";'"
)


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="base_saine",
        titre="1 - Base saine (Ubuntu → serveur sécurisé)",
        description=(
            "### D'un Ubuntu vierge à une base saine\n\n"
            "Ce parcours transforme une installation Ubuntu fraîche en un serveur "
            "**sécurisé** : accès par **clé SSH** (fini le mot de passe devinable), "
            "**pare-feu**, **fail2ban** contre le brute-force, et **mises à jour de "
            "sécurité automatiques**.\n\n"
            "**L'ordre compte** : chaque verrou n'est posé qu'une fois le suivant "
            "préparé, pour ne **jamais** vous couper l'accès. Suivez les étapes dans "
            "l'ordre — « Enchaîner » le fait pour vous et s'arrête aux moments "
            "délicats.\n\n"
            "Chaque étape dit ce qu'elle fait et pourquoi. Dans ses commandes, "
            "**survolez les mots en bleu** et les lignes surlignées des fichiers "
            "écrits : chacun s'explique.\n\n"
            "C'est le premier de trois parcours qui, ensemble, montent un serveur "
            "complet : viennent ensuite **« 2 - Débuter un serveur avec Docker »** "
            "(les applications), puis **« 3 - Accéder à ses services »** (y accéder "
            "depuis l'extérieur)."
        ),
        etapes=(
            # ══ 1. Installer Ubuntu (manuelle, pré-SSH) ════════════════════
            Etape(
                etape_id="installer_ubuntu",
                titre="Installer Ubuntu Server",
                section="Avant de commencer",
                type="manuelle",
                essentiel=(
                    "On installe Ubuntu Server sur la machine, devant elle, avec un écran et un "
                    "clavier. C'est le seul geste qui ne peut pas se faire à distance : tant "
                    "qu'Ubuntu et son serveur SSH ne sont pas en place, l'application n'a aucun "
                    "moyen de joindre la machine."
                ),
                explication=(
                    "### Pourquoi Ubuntu Server ?\n\n"
                    "C'est une version d'Ubuntu sans bureau graphique : plus légère, prévue pour "
                    "tourner jour et nuit. La mention [LTS](lexique:lts) signifie qu'elle reçoit "
                    "des correctifs de sécurité pendant au moins cinq ans.\n\n"

                    "### Installation d'Ubuntu\n\n"

                    "1. Téléchargez **Ubuntu Server 26.04 LTS** depuis le site officiel.\n"
                    "2. Créez une clé USB d'installation avec **balenaEtcher** ou **Rufus**.\n"
                    "3. Démarrez la machine sur cette clé USB.\n"
                    "4. Suivez l'assistant d'installation.\n\n"

                    "### Pendant l'installation, quatre points comptent\n\n"

                    "- **Installez OpenSSH** quand Ubuntu vous le propose. C'est le programme "
                    "qui laissera l'application parler au serveur.\n"

                    "- **Créez un utilisateur administrateur** : c'est ce compte qui pilotera le "
                    "serveur. Évitez le compte [root](lexique:root), qui a tous les droits sans "
                    "garde-fou.\n"

                    "- **Choisissez un mot de passe robuste** : une phrase longue que vous "
                    "retiendrez vaut mieux qu'un mot court plein de symboles. Il ne servira que "
                    "le temps de la mise en place, puis une clé le remplacera.\n"

                    "- **Chiffrer le disque ?** Ubuntu le propose. Faites-le si la machine peut "
                    "être volée : sans la phrase de passe, ses données sont illisibles. "
                    "Contrepartie : il faudra taper cette phrase à **chaque démarrage**. Le "
                    "chapitre optionnel en fin de parcours permet de le faire à distance.\n\n"

                    "### À noter pour la suite\n\n"

                    "Notez le **nom de l'utilisateur** créé et l'**[adresse IP](lexique:adresse-ip)** "
                    "du serveur. Si elle ne s'affiche pas, connectez-vous devant la machine et "
                    "tapez `ip -4 a` : c'est la ligne `inet` qui ne commence pas par `127.`.\n\n"

                    "### Réservez cette adresse dans la box\n\n"
                    "La box prête une adresse à chaque appareil, pour un temps : après une "
                    "coupure de courant ou un redémarrage, elle peut en donner une **autre** "
                    "au serveur. L'application chercherait alors à l'ancienne adresse, sans "
                    "le trouver.\n\n"
                    "Pour l'éviter, ouvrez la page d'administration de votre box (souvent "
                    "`192.168.1.1` ou `192.168.0.1` dans un navigateur), rubrique "
                    "« réservation DHCP », « bail statique » ou « IP fixe » selon la marque, "
                    "et associez le serveur (reconnaissable à son nom ou à son "
                    "[adresse MAC](lexique:adresse-mac)) à l'adresse notée. Ce réglage se fait "
                    "une fois pour toutes ; la fiche [Rendre son serveur accessible depuis "
                    "Internet](fiche:usage_box) le détaille."
                ),
                aller_plus_loin=(
                    "### Vous avez déjà Ubuntu installé ?\n\n"

                    "Il n'est pas nécessaire de réinstaller le système si vous utilisez déjà une "
                    "version de bureau (Ubuntu, Kubuntu, Lubuntu...).\n\n"

                    "Installez simplement le serveur SSH :\n\n"

                    "```bash\n"
                    "sudo apt-get update && sudo apt-get install -y openssh-server\n"
                    "```\n\n"

                    "Puis récupérez l'adresse IP du serveur :\n\n"

                    "```bash\n"
                    "ip -4 a\n"
                    "```\n\n"

                    "Lorsque le serveur SSH est installé et que vous connaissez l'adresse IP de la "
                    "machine, vous pouvez passer directement à l'étape suivante."
                ),
                bilan=(
                    "Le serveur est installé et prêt à accepter une connexion SSH. Vous disposez "
                    "maintenant de l'adresse IP et du compte utilisateur nécessaires pour établir "
                    "la première connexion."
                ),
            ),
            # ══ 2. Première connexion (manuelle) ═══════════════════════════
            Etape(
                etape_id="premiere_connexion",
                titre="Première connexion SSH",
                section="Avant de commencer",
                type="manuelle",
                essentiel=(
                    "On relie l'application au serveur, avec le mot de passe créé à "
                    "l'installation. C'est par cette connexion que passeront toutes les étapes "
                    "suivantes : sans elle, l'application ne peut rien faire."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "[SSH](lexique:ssh) (Secure Shell) est un protocole qui permet de contrôler un "
                    "ordinateur à distance de façon chiffrée. Au lieu d'avoir un écran, un clavier et une "
                    "souris branchés sur le serveur, vous lui envoyez des commandes depuis votre "
                    "ordinateur.\n\n"

                    "Toutes les étapes automatiques de ce parcours utiliseront cette connexion. "
                    "L'objectif est donc simplement de vérifier que le serveur est joignable et "
                    "que vos identifiants sont corrects.\n\n"

                    "### Renseignez les informations du serveur\n\n"

                    "- **Hôte / IP** : l'adresse IP notée à l'étape précédente ;\n"
                    "- **Utilisateur** : le compte créé pendant l'installation ;\n"
                    "- **Mot de passe** : le mot de passe associé à cet utilisateur.\n\n"

                    "Cliquez ensuite sur **Se connecter (serveur principal)**, puis sur **Tester**.\n\n"

                    "Si le test réussit, l'application peut désormais communiquer avec le serveur "
                    "et les étapes suivantes pourront être exécutées automatiquement."
                ),
                aller_plus_loin=(
                    "### Que fait exactement le bouton « Tester » ?\n\n"

                    "Le test ouvre une véritable connexion SSH vers le serveur. Il ne se contente "
                    "pas de vérifier que le serveur répond au réseau : il valide également que le "
                    "nom d'utilisateur et le mot de passe permettent bien d'ouvrir une session.\n\n"

                    "À ce stade, l'authentification repose encore sur un mot de passe. Plus loin "
                    "dans le parcours, celui-ci sera remplacé par une clé SSH, beaucoup plus "
                    "sécurisée."
                ),
                aide_echec=(
                    "Les causes les plus fréquentes sont :\n\n"

                    "- l'adresse IP est incorrecte ;\n"
                    "- le serveur n'est pas connecté au réseau ;\n"
                    "- le serveur SSH n'a pas été installé ;\n"
                    "- le nom d'utilisateur ou le mot de passe sont erronés ;\n"
                    "- votre PC et le serveur ne sont pas sur le même réseau (box différente, "
                    "Wi-Fi invité…) ;\n"
                    "- le pare-feu de votre PC bloque la connexion (celui du serveur n'est pas "
                    "encore activé à ce stade).\n\n"

                    "Tant que cette connexion ne fonctionne pas, les étapes suivantes ne pourront "
                    "pas être exécutées."
                ),
                bilan=(
                    "La connexion SSH fonctionne. L'application peut maintenant administrer le "
                    "serveur à distance et automatiser les prochaines étapes."
                ),
            ),            
            # ══ 3. Mises à jour système ════════════════════════════════════
            Etape(
                etape_id="mises_a_jour",
                titre="Mettre Ubuntu à jour",
                section="Préparer le serveur",
                essentiel=(
                    "On installe les dernières versions des logiciels d'Ubuntu. Même une "
                    "installation toute neuve a des correctifs en retard : on corrige les failles "
                    "déjà connues avant de construire quoi que ce soit dessus."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "Ubuntu reçoit sans cesse des correctifs : bugs réparés, failles de sécurité "
                    "découvertes après sa sortie. Même une installation toute neuve en a en "
                    "attente. On commence donc par là, avant de configurer quoi que ce soit.\n\n"

                    "Cette mise à jour ne concerne qu'**Ubuntu et ses logiciels**. Les "
                    "applications Docker des parcours suivants se mettent à jour autrement "
                    "(page **Mises à jour**).\n\n"

                    "### Vos premières commandes\n\n"

                    "Elles passent par [APT](lexique:apt), le gestionnaire de "
                    "[paquets](lexique:paquet) d'Ubuntu, en deux temps : `update` rafraîchit la "
                    "liste des versions disponibles, sans rien installer ; `upgrade` installe "
                    "ensuite les nouvelles versions.\n\n"

                    "Elles commencent par [sudo](lexique:sudo) : modifier le système demande les "
                    "droits d'administrateur, accordés le temps d'une commande. L'application "
                    "vous demandera votre mot de passe si besoin.\n\n"

                    "Dans « Ce qui va se passer », **survolez les mots en bleu** : chacun s'explique. "
                    "C'est vrai de toutes les commandes des parcours."
                ),
                aide_echec=(
                    "Les causes les plus fréquentes sont :\n\n"

                    "- le serveur n'a pas accès à Internet ;\n"
                    "- un [dépôt](lexique:depot) Ubuntu est momentanément indisponible ;\n"
                    "- une autre mise à jour est déjà en cours ;\n"
                    "- le gestionnaire de paquets est resté verrouillé après une interruption.\n\n"

                    "Cette étape est sans danger : une fois le problème résolu, vous pouvez la "
                    "relancer autant de fois que nécessaire."
                ),
                bilan=(
                    "Ubuntu est maintenant à jour. Les prochaines étapes de sécurisation "
                    "s'effectueront sur un système déjà corrigé.\n\n"
                    "Si la mise à jour contenait un nouveau [noyau](lexique:noyau), il ne sera "
                    "utilisé qu'après un redémarrage du serveur. Rien ne presse : vous pourrez le "
                    "faire depuis le **Tableau de bord**, onglet **Supervision**, carte "
                    "**« Redémarrer le serveur »**, une fois "
                    "ce parcours terminé."
                ),
                check='LANG=C sudo apt-get -s upgrade | grep -q "^0 upgraded"',
                # Avant / après (02/01/2027) : lu avant l'étape, puis après.
                constat="apt list --upgradable 2>/dev/null",
                constat_lecture=(
                    "**Avant**, chaque ligne est un paquet qui avait une version plus récente "
                    "à installer ; **après**, il ne reste que la première ligne (l'en-tête) : tout est à jour. "
                    "S'il reste quelques lignes, ce sont des mises à jour qu'Ubuntu "
                    "distribue par vagues : elles viendront d'elles-mêmes dans quelques jours. "
                    "Relancez cette commande de temps en temps pour voir ce qui attend."
                ),
                commandes=(
                    Commande(
                        "sudo apt-get update", timeout=300,
                        legende="Rafraîchit le catalogue des paquets disponibles, sans rien installer",
                    ),
                    Commande(
                        "sudo DEBIAN_FRONTEND=noninteractive apt-get -y upgrade",
                        timeout=900,
                        legende="Installe les nouvelles versions des logiciels déjà présents",
                    ),
                ),
            ),
            # ══ 4. Désactiver la veille (bureau uniquement) ════════════════

            Etape(
                etape_id="desactiver_veille",
                titre="Empêcher la mise en veille",
                essentiel=(
                    "On interdit à la machine de se mettre en veille. Un PC de bureau s'endort "
                    "quand personne ne l'utilise ; un serveur endormi, lui, ne répond plus à "
                    "rien. Cette étape ne concerne que les versions d'Ubuntu avec bureau."
                ),
                section="Préparer le serveur",
                condition="systemctl get-default | grep -q graphical",
                explication=(
                    "### Pourquoi ?\n\n"
                    "Les versions de bureau d'Ubuntu (Ubuntu Desktop, Kubuntu, Lubuntu…) "
                    "mettent la machine en veille quand personne ne s'en sert, pour économiser "
                    "l'énergie. Un serveur, lui, travaille même sans personne devant : il reçoit "
                    "des connexions, fait ses sauvegardes, lance ses tâches. Endormi, il ne fait "
                    "plus rien de tout cela.\n\n"

                    "### Comment ?\n\n"
                    "Linux connaît plusieurs façons de s'endormir (veille, hibernation…), "
                    "chacune gérée par [systemd](lexique:systemd). La commande les "
                    "« débranche » toutes (`mask`) : même si un programme demande une mise en "
                    "veille, elle est refusée. `systemctl unmask` les rebrancherait."
                ),
                aller_plus_loin=(
                    "### Pourquoi cette étape est-elle parfois ignorée ?\n\n"

                    "Ubuntu Server n'installe pas d'environnement graphique et n'active "
                    "généralement pas la mise en veille. Cette étape est donc automatiquement "
                    "marquée comme « Non concernée ».\n\n"

                    "Elle est surtout utile lorsqu'un ancien PC équipé de Lubuntu, Kubuntu ou "
                    "Ubuntu Desktop est réutilisé comme serveur."
                ),
                aide_echec=(
                    "Cette étape ne devrait concerner qu'une version d'Ubuntu avec bureau : sur "
                    "Ubuntu Server, elle s'affiche « non concernée ».\n\n"

                    "Si elle échoue quand même, relisez le message affiché sous la commande : le "
                    "plus souvent, le mot de passe `sudo` a été refusé. L'étape peut être relancée "
                    "sans risque."
                ),
                bilan=(
                    "La machine ne pourra plus se mettre en veille automatiquement. Le serveur "
                    "restera disponible en permanence, même après plusieurs heures d'inactivité."
                ),
                check="systemctl is-enabled sleep.target 2>/dev/null | grep -q masked",
                commandes=(
                    Commande(
                        "sudo systemctl mask sleep.target suspend.target "
                        "hibernate.target hybrid-sleep.target",
                        legende="Neutralise toutes les façons dont le système peut se mettre en veille",
                    ),
                ),
            ),

            # ══ 5. Fuseau horaire ══════════════════════════════════════════
            Etape(
                etape_id="fuseau_horaire",
                titre="Régler le fuseau horaire",
                section="Préparer le serveur",
                essentiel=(
                    "On règle le serveur sur le fuseau horaire de ce PC (`__FUSEAU__`). Ainsi, "
                    "les heures inscrites dans les journaux, les sauvegardes et les tâches "
                    "automatiques sont les vôtres, sans décalage à recalculer quand on cherche "
                    "ce qui s'est passé."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "Un serveur date tout ce qu'il note : connexions, erreurs, sauvegardes, "
                    "tâches planifiées. Avec un mauvais fuseau, ces heures sont décalées, et "
                    "retrouver ce qui s'est passé à 3 h du matin devient un calcul.\n\n"

                    "### Ce que ça change, et ce que ça ne change pas\n\n"
                    "Le fuseau ne touche pas à l'horloge du serveur, qui reste précise : il "
                    "change seulement la façon dont l'heure est affichée. Un fuseau comme "
                    "**Europe/Paris** gère aussi tout seul le passage à l'heure d'été et "
                    "d'hiver.\n\n"
                    "### D'où vient ce fuseau ?\n\n"
                    "L'application lit celui réglé sur ce PC (ici `__FUSEAU__`). Si ce PC "
                    "n'en a pas de précis (UTC), elle prend Europe/Paris. Vous voulez un "
                    "autre fuseau ? La même commande en accepte n'importe lequel (liste "
                    "complète : `timedatectl list-timezones`)."
                ),
                aller_plus_loin=(
                    "### UTC et fuseau horaire\n\n"

                    "Les serveurs professionnels utilisent souvent UTC comme référence interne afin "
                    "d'éviter les ambiguïtés entre différents pays.\n\n"

                    "Ubuntu sépare l'heure système et son affichage local : le fuseau horaire sert "
                    "simplement à convertir cette référence en heure lisible pour les utilisateurs."
                ),
                aide_echec=(
                    "Si cette étape échoue :\n\n"
                    "- vérifiez que la commande `timedatectl` est disponible ;\n"
                    "- vérifiez que vous disposez des droits administrateur "
                    "([sudo](lexique:sudo)) ;\n"
                    "- vérifiez que le système utilise bien [systemd](lexique:systemd).\n\n"

                    "Cette modification peut être appliquée plusieurs fois sans risque."
                ),
                bilan=(
                    "Le serveur utilise maintenant le fuseau horaire __FUSEAU__. Les journaux et "
                    "les tâches planifiées utiliseront des horaires cohérents avec votre contexte."
                ),
                # `__FUSEAU__` : fuseau IANA de ce PC, contrôlé (core/fuseau.py),
                # Europe/Paris à défaut. Jamais de saisie libre dans la commande.
                check="timedatectl show -p Timezone --value | grep -qx __FUSEAU__",
                constat="timedatectl",
                constat_lecture=(
                    "Regardez la ligne **Time zone** : elle est passée à __FUSEAU__, et "
                    "**Local time** donne maintenant la même heure que votre PC."
                ),
                commandes=(
                    Commande(
                        "sudo timedatectl set-timezone __FUSEAU__",
                        legende="Fixe le fuseau horaire du serveur sur celui de ce PC",
                    ),
                ),
            ),
            # ══ 6. Clé SSH (spéciale) — AVANT de couper le mot de passe ════
            Etape(
                etape_id="cle_ssh",
                titre="Installer une clé SSH",
                section="Sécuriser l'accès",
                type="speciale",
                action_id="installer_cle_ssh",
                # Écrit sur le serveur, sans fenêtre (pas de risque d'accès) : l'aperçu
                # des commandes se lit dans « Ce que l'appli va faire » (apercu_speciales).
                essentiel=(
                    "On crée une [clé SSH](lexique:cle-ssh) pour remplacer le mot de passe, puis "
                    "on vérifie qu'elle ouvre bien le serveur. Le mot de passe reste actif pendant "
                    "ce temps : on ne coupe jamais un accès avant d'avoir testé le suivant."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "Un mot de passe peut se deviner : des robots essaient en permanence des "
                    "milliers de combinaisons sur les serveurs joignables. Une clé, elle, ne se "
                    "devine pas.\n\n"

                    "**L'image à retenir** : la *clé publique* est un cadenas que l'on pose sur "
                    "la porte du serveur ; la *clé privée* est la seule clé qui l'ouvre, et elle "
                    "ne quitte jamais votre ordinateur. Voir le cadenas ne permet pas de "
                    "fabriquer la clé.\n\n"

                    "> On ne coupe jamais un moyen d'accès tant qu'on n'a pas testé le suivant.\n\n"

                    "C'est pourquoi le mot de passe reste actif jusqu'à l'étape suivante.\n\n"

                    "### Ce que fait cette étape\n\n"

                    "1. Elle crée la paire de clés sur votre ordinateur, si elle n'existe pas "
                    "déjà.\n"
                    "2. Elle pose le **cadenas** (la clé publique) sur le serveur.\n"
                    "3. Elle ouvre une **seconde** connexion avec la clé, pour vérifier qu'elle "
                    "marche vraiment, en gardant la première ouverte au cas où.\n\n"

                    "### Une clé par ordinateur\n\n"

                    "L'étape n'est « déjà faite » que si le cadenas de **cet** ordinateur est "
                    "posé sur le serveur. Depuis un second PC, un PC réinstallé ou un PC de "
                    "remplacement, elle reste donc à faire, même si un autre PC a déjà sa "
                    "clé : sans cela, l'étape suivante pourrait couper le mot de passe alors "
                    "que ce PC n'a aucune clé qui ouvre le serveur."
                ),
                aller_plus_loin=(
                    "### Comprendre les deux fichiers de clé\n\n"

                    "Ils sont rangés sur votre ordinateur dans le dossier "
                    "`~/.ssh/gestionnaire_serveur` (`~` désigne votre dossier personnel, "
                    "`C:\\Users\\<vous>` sous Windows), réservé à votre compte. Une clé "
                    "créée par une version d'avant le 27/12/2026 reste dans `~/.ssh` et "
                    "continue de servir :\n\n"

                    "- `id_gestionnaire` : la clé privée. Elle reste secrète et ne doit jamais "
                    "être copiée sur un serveur ou envoyée à quelqu'un.\n\n"

                    "- `id_gestionnaire.pub` : la clé publique. Elle peut être installée sur les "
                    "serveurs qui doivent vous autoriser.\n\n"

                    "Côté serveur, les clés publiques autorisées sont listées dans le fichier "
                    "`~/.ssh/authorized_keys` de l'utilisateur. Le serveur ne possède que la "
                    "partie publique et ne peut pas en déduire la clé privée.\n\n"

                    "### Pourquoi Ed25519 ?\n\n"

                    "Ed25519 est aujourd'hui un format recommandé pour les nouvelles clés SSH. "
                    "Il offre un bon niveau de sécurité avec une utilisation simple et rapide.\n\n"

                    "### Si vous le faisiez vous-même, dans un terminal\n\n"

                    "L'application fait ces trois gestes elle-même, sans commande à afficher. "
                    "À la main, ce serait :\n\n"

                    "1. **Créer la paire de clés** :\n"
                    "   `mkdir ~/.ssh/gestionnaire_serveur`, puis\n"
                    "   `ssh-keygen -t ed25519 -C gestionnaire-serveur -f ~/.ssh/gestionnaire_serveur/id_gestionnaire`\n"
                    "2. **Poser la clé publique sur le serveur** :\n"
                    "   `ssh-copy-id -i ~/.ssh/gestionnaire_serveur/id_gestionnaire.pub __USER__@__HOST__`\n"
                    "3. **Tester la connexion par clé** :\n"
                    "   `ssh -i ~/.ssh/gestionnaire_serveur/id_gestionnaire __USER__@__HOST__`\n\n"

                    "Une différence, volontaire : pendant le test, l'application garde sa "
                    "première connexion **ouverte**. Si la clé ne marchait pas, vous ne "
                    "perdriez pas l'accès."
                ),
                aide_echec=(
                    "La connexion par clé n'a pas pu être validée.\n\n"

                    "Ne désactivez pas encore le mot de passe SSH.\n\n"

                    "Vérifiez :\n\n"

                    "- que la connexion actuelle par mot de passe fonctionne toujours ;\n"
                    "- que le bon utilisateur a été utilisé ;\n"
                    "- que la clé publique a bien été ajoutée dans "
                    "`~/.ssh/authorized_keys` ;\n"
                    "- que les permissions du dossier `.ssh` permettent à SSH de lire la clé.\n\n"

                    "Vous pouvez relancer cette étape sans supprimer l'accès existant."
                ),
                bilan=(
                    "La connexion par clé SSH est opérationnelle. Le serveur dispose maintenant "
                    "d'un accès plus robuste qui pourra remplacer l'authentification par mot de "
                    "passe à l'étape suivante."
                ),
                # Revue sécurité du 10/11/2026 : l'ancien check (`grep -q
                # gestionnaire-serveur`) passait dès qu'UNE clé de l'appli était
                # posée — celle d'un autre PC suffisait, et l'étape suivante coupait
                # le mot de passe d'un PC sans clé. `__CLE_PC__` vaut « type + corps
                # base64 » de la clé publique de CE PC (posé par la page,
                # `modules/installation.py`), ou une valeur qui ne matche jamais
                # quand ce PC n'a pas de clé. `-F` : chaîne fixe, pas une regex
                # (le base64 contient `+` et `/`).
                check="grep -qF -- '__CLE_PC__' ~/.ssh/authorized_keys",
                # Rejouée après l'action : l'étape ne réussit que si le serveur
                # montre le résultat (02/01/2027).
                verification="grep -qF -- '__CLE_PC__' ~/.ssh/authorized_keys",
            ),
            # ══ 7. Durcir sshd (sensible, requiert la clé) ═════════════════
            Etape(
                etape_id="durcir_sshd",
                titre="Ne plus accepter que les clés SSH",
                section="Sécuriser l'accès",
                sensible=True,
                consequence=(
                    "Si la clé de ce PC était la seule à ouvrir le serveur et que vous le perdez, il faudra un écran et un clavier branchés sur le serveur pour rentrer."
                ),
                retour=(
                    "Supprimer le fichier /etc/ssh/sshd_config.d/10-gestionnaire.conf puis recharger SSH (sudo systemctl reload ssh) rend le mot de passe utilisable."
                ),
                # Optionnelle (revue du 10/11/2026), mais « cochée par défaut » :
                # « Enchaîner » la propose comme les autres (avec sa confirmation) ;
                # « Passer » la laisse de côté. Le choix appartient à l'utilisateur,
                # qui doit en connaître l'intérêt ET le prix (voir l'explication).
                optionnelle=True,
                requiert=("cle_ssh",),
                essentiel=(
                    "On interdit la connexion SSH par mot de passe : seule une clé, comme "
                    "celle testée à l'étape précédente, ouvrira désormais le serveur. "
                    "C'est recommandé, mais pas obligatoire : lisez l'intérêt et "
                    "l'inconvénient ci-dessous, puis exécutez l'étape ou passez-la."
                ),
                explication=(
                    "### L'intérêt\n\n"
                    "Les robots qui essaient des mots de passe au hasard n'ont plus rien à "
                    "deviner : sans la clé, on n'entre pas, même avec le bon mot de passe. "
                    "Un mot de passe faible, réutilisé ailleurs ou volé ne suffit plus pour "
                    "ouvrir le serveur.\n\n"

                    "### L'inconvénient\n\n"
                    "La clé devient la **seule** façon d'entrer à distance. Un ordinateur "
                    "sans clé (un second PC, un PC réinstallé, celui d'un ami) ne pourra "
                    "plus se connecter, même avec le mot de passe. Si vous perdez ce PC "
                    "sans avoir rangé de clé de secours, il faudra aller devant le serveur, "
                    "avec un écran et un clavier, pour reprendre la main.\n\n"

                    "### Faut-il le faire ?\n\n"
                    "Oui, si le serveur est joignable depuis Internet ou si vous voulez la "
                    "meilleure protection, **à condition** de ranger une clé de secours "
                    "(page Sécurité). Vous pouvez passer cette étape si le serveur reste "
                    "chez vous, sans port SSH ouvert sur la box, et que vous préférez "
                    "garder le mot de passe en secours : dans ce cas, choisissez-en un "
                    "long, que vous n'utilisez nulle part ailleurs. Vous pourrez revenir "
                    "l'exécuter plus tard.\n\n"

                    "### Pourquoi maintenant ?\n\n"
                    "Jusqu'ici, deux portes étaient ouvertes : la clé et le mot de passe. Le mot "
                    "de passe servait de secours pendant la mise en place. La clé ayant été "
                    "testée avec succès, on peut fermer cette seconde porte sans risque de "
                    "rester dehors.\n\n"

                    "Juste avant de couper, l'application **refait un essai** de connexion "
                    "avec la clé de ce PC. S'il échoue, rien n'est modifié. Elle garde aussi "
                    "sa connexion ouverte pendant toute l'étape : si quelque chose tournait "
                    "mal, elle aurait toujours la main pour corriger.\n\n"

                    "### Ce que font les trois commandes\n\n"

                    "1. **Écrire le réglage** dans un petit fichier à part, "
                    "`/etc/ssh/sshd_config.d/10-gestionnaire.conf`, sans toucher à la "
                    "configuration d'origine. Pour revenir en arrière, il suffit de supprimer "
                    "ce fichier.\n"
                    "2. **Vérifier** le réglage avec `sshd -t` (le *t* de *test*) : en cas "
                    "d'erreur, on s'arrête là et rien n'est appliqué.\n"
                    "3. **Appliquer** avec `systemctl reload ssh` : le service relit sa "
                    "configuration sans couper les connexions déjà ouvertes.\n\n"

                    "Le premier geste est un petit script, montré ligne par ligne et "
                    "commenté (la commande exacte est repliée dessous). Le sens de chaque réglage est "
                    "dans « Pour aller plus loin »."
                ),
                aller_plus_loin=(
                    "### Pourquoi ne pas modifier `/etc/ssh/sshd_config` directement ?\n\n"

                    "Ubuntu utilise aujourd'hui un système de fichiers de configuration "
                    "complémentaires (`sshd_config.d`).\n\n"

                    "Cela permet de garder les modifications locales séparées de la configuration "
                    "fournie par Ubuntu. C'est plus simple à maintenir et à annuler.\n\n"

                    "### Pourquoi le fichier commence-t-il par `10-` ?\n\n"

                    "SSH lit les fichiers de ce dossier **par ordre alphabétique** et retient "
                    "la **première** valeur rencontrée pour chaque réglage. Une installation "
                    "Ubuntu Server par l'ISO y dépose souvent `50-cloud-init.conf`, qui "
                    "**réactive** le mot de passe (`PasswordAuthentication yes`). En nommant "
                    "notre fichier `10-`, il est lu avant `50-` : c'est bien notre `no` qui "
                    "l'emporte. Un fichier `90-`, lu après, n'aurait servi à rien.\n\n"

                    "### Que font les réglages appliqués ?\n\n"

                    "- `PasswordAuthentication no` : interdit l'authentification SSH par mot de "
                    "passe, pour tous les comptes — **toujours** appliqué.\n\n"

                    "- `KbdInteractiveAuthentication no` : ferme une seconde voie "
                    "d'authentification par mot de passe (le dialogue « clavier-interactif » "
                    "de SSH), que certaines configurations PAM peuvent sinon laisser active "
                    "malgré la ligne précédente — **toujours** appliqué lui aussi.\n\n"

                    "- `PermitRootLogin no` : empêche une connexion directe avec le compte "
                    "administrateur système [root](lexique:root) — appliqué **seulement** si "
                    "vous n'êtes pas déjà connecté en root, pour ne jamais vous couper cet "
                    "accès sans compte de repli.\n\n"

                    "L'administration doit se faire avec un compte utilisateur normal utilisant "
                    "[sudo](lexique:sudo)."
                ),
                aide_echec=(
                    "Cette étape est protégée : la nouvelle configuration n'est appliquée qu'après "
                    "validation par SSH.\n\n"

                    "**Si le message parle d'une connexion par clé refusée, ou d'aucune clé "
                    "sur ce PC** : rien n'a été modifié, le mot de passe marche toujours. "
                    "La clé de ce PC n'ouvre pas (encore) le serveur. Reprenez l'étape "
                    "« Installer une clé SSH » depuis ce PC, ou vérifiez que la clé "
                    "indiquée dans la connexion est la bonne.\n\n"

                    "Si elle échoue plus loin :\n\n"

                    "- ne déconnectez pas l'application et ne la fermez pas : sa connexion "
                    "actuelle reste votre accès pour corriger ;\n"
                    "- lisez le message affiché sous la commande `sshd -t` ;\n"
                    "- supprimez éventuellement le fichier "
                    "`/etc/ssh/sshd_config.d/10-gestionnaire.conf` pour revenir à l'état "
                    "précédent.\n\n"

                    "La cause la plus fréquente est une erreur de syntaxe dans la configuration "
                    "SSH."
                ),
                bilan=(
                    "L'accès SSH par mot de passe est maintenant désactivé. Le serveur "
                    "accepte uniquement les connexions utilisant une clé SSH.\n\n"

                    "**À partir de maintenant, cette clé privée est le SEUL accès au "
                    "serveur.** Elle vit sur ce PC, en un exemplaire "
                    "(`~/.ssh/gestionnaire_serveur/id_gestionnaire`). Si ce PC est perdu, volé ou détruit, "
                    "l'accès l'est aussi — et l'export « en clair » de la page Sécurité "
                    "n'emporte PAS les clés privées par défaut.\n\n"

                    "Deux parades, à mettre en place tant que vous y pensez :\n\n"
                    "- une **clé de secours** rangée ailleurs (clé USB à part, "
                    "gestionnaire de mots de passe) : page Sécurité → « Créer une clé "
                    "de secours… » ;\n"
                    "- une **clé depuis un second appareil** : page Sécurité → "
                    "« Ajouter une clé… ».\n\n"

                    "Marche à suivre détaillée si le PC disparaît : fiche "
                    "[« Reprendre l'accès après avoir perdu son PC »](fiche:perte_du_pc)."
                ),
                check=_CHECK_DURCIR_SSHD,
                commandes=(
                    Commande(
                        # `"$(id -un)"` est lu par le compte connecté, AVANT sudo.
                        f'sudo sh -c {shlex.quote(_SCRIPT_DURCIR_SSHD)} sh "$(id -un)"',
                        lisible=(
                            "# Qui est connecté ? id -un, lu AVANT sudo, donne le nom du compte\n"
                            "# (sous sudo, il répondrait toujours root).\n"
                            'if [ "$(id -un)" = root ]; then\n'
                            "    # En root : couper seulement le mot de passe.\n"
                            "    # (Couper aussi root vous enfermerait dehors.)\n"
                            '    printf "%s\\n" "PasswordAuthentication no" \\\n'
                            '        "KbdInteractiveAuthentication no" \\\n'
                            f"        > {_DROPIN_SSHD}\n"
                            "else\n"
                            "    # Compte ordinaire : couper aussi la connexion directe en root.\n"
                            '    printf "%s\\n" "PasswordAuthentication no" \\\n'
                            '        "KbdInteractiveAuthentication no" "PermitRootLogin no" \\\n'
                            f"        > {_DROPIN_SSHD}\n"
                            "fi\n"
                            "# printf écrit une ligne par réglage ; > les range dans le fichier."
                        ),
                        legende=(
                            "Coupe le mot de passe SSH ; coupe aussi la connexion root "
                            "directe si vous n'êtes pas déjà connecté en root"
                        ),
                    ),
                    Commande(
                        "sudo sshd -t",
                        legende="Vérifie la syntaxe de la configuration SSH avant de l'appliquer",
                    ),
                    Commande(
                        "sudo systemctl reload ssh",
                        legende="Recharge SSH pour appliquer le réglage sans couper les sessions ouvertes",
                    ),
                ),
                verification=_CHECK_DURCIR_SSHD,
            ),
            # ══ 8. Pare-feu (sensible) — allow AVANT enable ════════════════
            Etape(
                etape_id="pare_feu",
                titre="Activer le pare-feu réseau",
                section="Protéger le serveur",
                sensible=True,
                consequence=(
                    "Si SSH n'était pas autorisé, l'application perdrait sa connexion et il faudrait un écran et un clavier branchés sur le serveur."
                ),
                retour=(
                    "La commande sudo ufw disable coupe le pare-feu."
                ),
                essentiel=(
                    "On active le [pare-feu](lexique:pare-feu) : il refuse toute connexion "
                    "entrante, sauf celles qu'on autorise. On autorise SSH **d'abord**, puis "
                    "on l'active, pour ne jamais fermer la porte par laquelle passe "
                    "l'application."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "Un serveur reçoit sans cesse des connexions d'autres machines : certaines "
                    "légitimes, d'autres non. Le pare-feu applique une règle simple : tout "
                    "refuser par défaut, et n'ouvrir que ce dont on a besoin. Un service qu'on "
                    "ne peut pas joindre ne peut pas être attaqué de l'extérieur.\n\n"

                    "### L'ordre est essentiel\n\n"

                    "Le pare-feu d'Ubuntu se pilote avec [ufw](lexique:ufw).\n\n"

                    "1. **Autoriser SSH**, sur le port où il écoute vraiment : 22 d'ordinaire, "
                    "un autre si vous l'avez déplacé. La commande le demande à SSH lui-même "
                    "(`sshd -T`) et ajoute le port de la connexion de l'application. Si elle "
                    "ne trouve aucun port, elle s'arrête sans rien changer. Sans cette règle, activer le pare-feu couperait la "
                    "connexion de l'application.\n"
                    "2. `ufw --force enable` **active le pare-feu**. `--force` répond d'avance "
                    "à la question « Cela peut couper les connexions SSH, continuer ? », qui "
                    "bloquerait sinon l'exécution : on peut y répondre oui, puisque SSH vient "
                    "d'être autorisé.\n\n"

                    "À partir de là, toute connexion entrante qui ne correspond à aucune règle "
                    "est refusée."
                ),
                aller_plus_loin=(
                    "### UFW, le pare-feu Ubuntu\n\n"

                    "Ubuntu utilise généralement [UFW](lexique:ufw) (*Uncomplicated Firewall*) "
                    "comme interface simplifiée au-dessus de `iptables`/`nftables`.\n\n"

                    "UFW permet d'écrire des règles simples sans manipuler directement les règles "
                    "réseau bas niveau.\n\n"

                    "Quelques exemples de règles :\n\n"

                    "- autoriser SSH : `ufw allow OpenSSH` ;\n"
                    "- voir les règles actives : `ufw status` ;\n"
                    "- autoriser un port spécifique : `ufw allow 443/tcp`.\n\n"

                    "Dans ce parcours, les ports ne sont ouverts qu'au moment où un service en a "
                    "réellement besoin.\n\n"

                    "### Une limite à connaître pour plus tard : Docker\n\n"

                    "Les [ports](lexique:port) qu'un [conteneur](lexique:conteneur) Docker "
                    "ouvre passent **au-dessus** d'UFW, qui ne les filtre pas. UFW protège donc "
                    "les programmes du serveur (SSH, notamment), pas les conteneurs : pour eux, "
                    "c'est l'[adresse d'écoute](lexique:adresse-ecoute) qui compte. Le parcours "
                    "« 2 - Débuter un serveur avec Docker » en tient compte et vous le montre."
                ),
                aide_echec=(
                    "Si l'activation échoue :\n\n"

                    "- relisez le message affiché sous la commande ;\n"
                    "- vérifiez que la règle SSH existe avec `sudo ufw status`.\n\n"

                    "Si l'application a perdu la connexion au serveur juste après, la règle SSH "
                    "manque : il faut alors aller devant la machine, avec un écran et un "
                    "clavier, et taper `sudo ufw allow 22/tcp` (remplacez 22 par votre port "
                    "SSH si vous l'avez changé)."
                ),
                bilan=(
                    "Le pare-feu est maintenant actif. SSH reste accessible et les futurs services "
                    "seront ajoutés progressivement avec uniquement les ports nécessaires."
                ),
                # LC_ALL=C : un serveur dont ufw est traduit répondrait « État : actif ».
                check='sudo env LC_ALL=C ufw status | grep -q "Status: active"',
                # LC_ALL=C comme le check : la leçon cite les mots anglais de ufw.
                constat="sudo env LC_ALL=C ufw status verbose",
                constat_lecture=(
                    "**Avant**, le pare-feu était inactif : tout port ouvert par un programme était "
                    "joignable. **Après**, il refuse par défaut ce qui entre (`deny (incoming)`), et "
                    "chaque ligne `ALLOW IN` est une exception voulue, ici SSH."
                ),
                commandes=(
                    Commande(
                        _commande_ports_ssh(_SCRIPT_UFW_SSH),
                        lisible=(
                            "# Sur quel(s) port(s) SSH écoute-t-il vraiment ?\n"
                            "# sshd -T affiche sa configuration effective ; chaque ligne\n"
                            "# « listenaddress adresse:port » donne un port écouté.\n"
                            "ports=$(sshd -T | awk '$1==\"listenaddress\"{sub(/.*:/,\"\",$2); print $2}')\n"
                            "# On ajoute le port de la connexion en cours (celle de l'application).\n"
                            'ports="$ports $PORT_DE_LA_CONNEXION"\n'
                            "# Aucun port trouvé ? On s'arrête sans toucher au pare-feu.\n"
                            '[ -n "$ports" ] || exit 1\n'
                            "# Une règle « autoriser » par port, en TCP.\n"
                            "for p in $ports; do\n"
                            '    ufw allow "$p/tcp"\n'
                            "done"
                        ),
                        legende="Autorise SSH à travers le pare-feu, sur le port où il écoute vraiment",
                    ),
                    Commande(
                        "sudo ufw --force enable",
                        legende="Active le pare-feu : tout le trafic entrant est bloqué sauf l'autorisé",
                    ),
                ),
            ),
            # ══ 9. fail2ban ════════════════════════════════════════════════
            Etape(
                etape_id="fail2ban",
                titre="Protéger SSH avec fail2ban",
                section="Protéger le serveur",
                essentiel=(
                    "On installe [fail2ban](lexique:fail2ban), un vigile qui lit le journal des "
                    "connexions SSH : une adresse qui échoue trop souvent est bloquée pour un "
                    "moment. Le [pare-feu](lexique:pare-feu) laisse passer SSH pour tout le "
                    "monde ; fail2ban écarte ceux qui s'acharnent."
                ),
                explication=(
                    "### Pourquoi, même avec les clés seules ?\n\n"
                    "Si vous n'acceptez plus que les clés, les robots n'ont plus aucune chance "
                    "d'entrer. Mais ils continuent d'essayer, des centaines de fois par jour : "
                    "cela encombre le journal et occupe le serveur pour rien. Fail2ban les fait "
                    "taire, et il servira aussi pour d'autres services ouverts plus tard. Si "
                    "vous avez gardé le mot de passe, il devient indispensable : c'est lui qui "
                    "empêche un robot d'essayer des milliers de mots de passe.\n\n"

                    "Par défaut, une adresse qui échoue **5 fois en 10 minutes** est bloquée "
                    "**10 minutes**. Une erreur de frappe ne vous enferme donc pas dehors "
                    "longtemps.\n\n"

                    "### Le déroulé\n\n"

                    "Installer fail2ban, lui écrire un réglage de trois lignes qui allume la "
                    "surveillance de SSH (le fichier `/etc/fail2ban/jail.local`, affiché en clair "
                    "dans « Ce qui va se passer »), lui indiquer les ports où SSH écoute "
                    "vraiment (les mêmes que ceux ouverts dans le pare-feu), puis le démarrer. Il lit les tentatives dans le "
                    "[journal](lexique:journal) du système, là où Ubuntu les écrit."
                ),
                aller_plus_loin=(
                    "### Voir qui est bloqué\n\n"

                    "Un bannissement est temporaire : une erreur ponctuelle ne condamne pas une "
                    "adresse. Pour voir les tentatives détectées et les adresses bloquées en ce "
                    "moment :\n\n"

                    "```bash\n"
                    "sudo fail2ban-client status sshd\n"
                    "```"
                ),
                aide_echec=(
                    "Si fail2ban ne démarre pas :\n\n"

                    "- vérifiez la syntaxe du fichier `/etc/fail2ban/jail.local` ;\n"
                    "- vérifiez que le service SSH est bien présent ;\n"
                    "- consultez les journaux avec :\n\n"

                    "```bash\n"
                    "sudo journalctl -u fail2ban\n"
                    "```\n\n"

                    "Une erreur de configuration empêchera généralement le service de démarrer."
                ),
                bilan=(
                    "Fail2ban surveille maintenant les tentatives de connexion SSH et bloque "
                    "automatiquement les comportements suspects."
                ),
                check="systemctl is-active --quiet fail2ban",
                constat="systemctl status fail2ban --no-pager --lines=0",
                constat_lecture=(
                    "**Avant**, le service n'existait pas. **Après**, `Loaded` dit qu'il "
                    "redémarrera avec le serveur (`enabled`) et `Active` qu'il tourne (`running`). "
                    "Pour voir les adresses bloquées : `sudo fail2ban-client status sshd`."
                ),
                commandes=(
                    Commande(
                        "sudo apt-get install -y fail2ban python3-systemd", timeout=300,
                        legende="Installe fail2ban et python3-systemd (lecture du journal systemd)",
                    ),
                    commande_ecrire_fichier_sudo(
                        "/etc/fail2ban/jail.local",
                        "[sshd]\n"
                        "enabled = true\n"
                        "backend = systemd\n",
                        legende="Écrit le réglage qui allume la surveillance de SSH",
                    ),
                    Commande(
                        _commande_ports_ssh(_SCRIPT_PORTS_FAIL2BAN),
                        lisible=(
                            "# Mêmes ports que ceux ouverts dans le pare-feu : ceux où SSH\n"
                            "# écoute vraiment, plus celui de la connexion de l'application.\n"
                            "ports=$(sshd -T | awk '$1==\"listenaddress\"{sub(/.*:/,\"\",$2); print $2}')\n"
                            'ports="$ports $PORT_DE_LA_CONNEXION"\n'
                            "# Aucun port trouvé ? On s'arrête sans rien changer.\n"
                            '[ -n "$ports" ] || exit 1\n'
                            "# Un petit fichier à part, lu après jail.local, ne fixe que les\n"
                            "# ports surveillés pour SSH (par exemple « port = 22,2222 »).\n"
                            "liste=$(echo $ports | tr ' ' ',')\n"
                            f'printf "[sshd]\\nport = %s\\n" "$liste" > {_FICHIER_PORTS_FAIL2BAN}'
                        ),
                        legende="Indique à fail2ban les ports où SSH écoute vraiment",
                    ),
                    Commande(
                        "sudo systemctl enable --now fail2ban",
                        legende="Démarre fail2ban et l'active à chaque démarrage du serveur",
                    ),
                ),
                verification="sudo fail2ban-client status sshd",
            ),
            # ══ 10. Mises à jour de sécurité automatiques ══════════════════
            Etape(
                etape_id="maj_auto",
                titre="Activer les mises à jour de sécurité automatiques",
                section="Maintenance automatique",
                essentiel=(
                    "On demande à Ubuntu d'installer seul, chaque jour, ses correctifs de "
                    "sécurité. Une faille découverte demain sera ainsi corrigée sans attendre "
                    "que vous pensiez à faire la mise à jour."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "Des failles sont découvertes chaque semaine, longtemps après "
                    "l'installation. Tant qu'un correctif n'est pas appliqué, la faille reste "
                    "ouverte. Le service **unattended-upgrades** d'Ubuntu les installe seul, "
                    "chaque jour : il suffit de l'installer et de l'allumer (le réglage de deux "
                    "lignes, affiché en clair dans « Ce qui va se passer »).\n\n"

                    "### Ce qu'il ne fait pas\n\n"

                    "- elle ne met pas à jour les applications installées avec Docker ;\n"
                    "- elle n'installe que les correctifs de **sécurité**, pas les autres "
                    "nouveautés : une mise à jour complète (étape « Mettre Ubuntu à jour ») "
                    "reste utile de temps en temps ;\n"
                    "- elle ne **redémarre pas** le serveur : un correctif du "
                    "[noyau](lexique:noyau) attend le prochain redémarrage pour s'appliquer ;\n"
                    "- elle ne modifie pas votre configuration."
                ),
                aller_plus_loin=(
                    "### Pourquoi pas tout mettre à jour automatiquement ?\n\n"

                    "Une mise à jour peut changer un comportement ou casser une compatibilité. "
                    "Les correctifs de sécurité d'Ubuntu sont faits pour s'installer sans "
                    "surveillance ; le reste mérite qu'on choisisse son moment."
                ),
                aide_echec=(
                    "Si cette étape échoue :\n\n"

                    "- vérifiez que le paquet `unattended-upgrades` peut être installé ;\n"
                    "- vérifiez que le système a accès aux dépôts Ubuntu ;\n"
                    "- vérifiez le contenu du fichier "
                    "`/etc/apt/apt.conf.d/20auto-upgrades`.\n\n"

                    "Cette étape peut être relancée sans risque."
                ),
                bilan=(
                    "Les correctifs de sécurité Ubuntu seront maintenant appliqués "
                    "automatiquement. Le serveur dispose d'un mécanisme de maintenance minimale "
                    "sans intervention quotidienne."
                ),
                # Lit la configuration EFFECTIVE d'apt (`apt-config dump`), pas un
                # fichier : l'ancien `grep -q '1'` passait dès qu'un « 1 »
                # apparaissait, même avec `Unattended-Upgrade "0"`, et ignorait un
                # réglage posé dans un autre fichier. Le paquet doit aussi être
                # installé — sans lui, le réglage ne fait rien.
                check=_CHECK_MAJ_AUTO,
                verification=_CHECK_MAJ_AUTO,
                constat="apt-config dump | grep Periodic",
                constat_lecture=(
                    "Les réglages `APT::Periodic` disent à Ubuntu quoi faire chaque jour : "
                    "`\"1\"` = une fois par jour. **Après**, il rafraîchit le catalogue "
                    "(`Update-Package-Lists`) et installe les correctifs de sécurité "
                    "(`Unattended-Upgrade`)."
                ),
                commandes=(
                    Commande(
                        "sudo apt-get install -y unattended-upgrades",
                        timeout=300,
                        legende="Installe le paquet qui applique seul les correctifs de sécurité",
                    ),
                    commande_ecrire_fichier_sudo(
                        "/etc/apt/apt.conf.d/20auto-upgrades",
                        'APT::Periodic::Update-Package-Lists "1";\n'
                        'APT::Periodic::Unattended-Upgrade "1";\n',
                        legende="Écrit le réglage qui active les mises à jour de sécurité automatiques",
                    ),
                ),
            ),
            # ══ 11. Borner le journal systemd ══════════════════════════════
            Etape(
                etape_id="rotation_journal",
                titre="Borner la taille du journal système",
                essentiel=(
                    "On limite la place que le [journal](lexique:journal) du système peut "
                    "prendre sur le disque : 500 Mo au plus. Le moment est idéal, car le "
                    "journal est encore presque vide."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "Le système note dans son journal tout ce qui se passe : connexions SSH, "
                    "démarrages de services, erreurs… Sans réglage, il s'autorise jusqu'à "
                    "**10 % du disque, plafonnés à 4 Go**. Sur un petit disque, ou une partition "
                    "système réduite, c'est beaucoup de place pour des lignes que personne ne "
                    "relira.\n\n"
                    "Poser la limite maintenant, c'est n'avoir rien à purger. Le parcours "
                    "suivant fera de même pour les journaux des applications Docker.\n\n"
                    "### Comment ?\n\n"
                    "Comme pour SSH, la limite est écrite dans un **petit fichier à part** "
                    "(affiché en clair dans « Ce qui va se passer »), sans toucher au réglage d'origine "
                    "d'Ubuntu : pour revenir en arrière, il suffit de le supprimer. Le service "
                    "qui tient le journal est ensuite redémarré pour l'appliquer tout de suite."
                ),
                aller_plus_loin=(
                    "### Pourquoi 500 Mo ?\n\n"
                    "C'est largement suffisant pour retrouver plusieurs semaines "
                    "d'historique sur un serveur domestique, tout en restant "
                    "négligeable face à la taille d'un disque moderne. Vous pouvez "
                    "ajuster cette valeur plus tard en modifiant le fichier "
                    "`10-gestionnaire.conf` créé ci-dessus.\n\n"
                    "### Lire le journal\n\n"
                    "`journalctl` affiche le journal ; `journalctl --disk-usage` dit "
                    "combien de place il occupe. La page **Audit** de l'application "
                    "vérifie aussi que cette limite est en place."
                ),
                aide_echec=(
                    "Si cette étape échoue :\n\n"
                    "- vérifiez que `/etc/systemd/journald.conf.d/` a bien pu être "
                    "créé ;\n"
                    "- vérifiez que le service a bien redémarré avec "
                    "`sudo systemctl status systemd-journald`.\n\n"
                    "Cette étape peut être relancée sans risque."
                ),
                bilan=(
                    "Le journal système est maintenant borné à 500 Mo. Avec la "
                    "limite des journaux Docker posée au parcours suivant, plus rien "
                    "ne pourra remplir le disque en silence au fil des mois."
                ),
                check=(
                    f"test -f {_DROPIN_JOURNALD} && "
                    f"grep -q 'SystemMaxUse=' {_DROPIN_JOURNALD}"
                ),
                constat=f"cat {_DROPIN_JOURNALD}",
                constat_lecture=(
                    "**Avant**, ce fichier n'existait pas : journald gardait ses réglages par "
                    "défaut. **Après**, il contient la limite `SystemMaxUse=500M`. La place "
                    "réellement occupée se lit avec `journalctl --disk-usage`."
                ),
                commandes=(
                    Commande(
                        f"sudo mkdir -p {_DOSSIER_DROPIN_JOURNALD}",
                        legende="Crée le dossier des réglages complémentaires de journald, s'il n'existe pas déjà",
                    ),
                    commande_ecrire_fichier_sudo(
                        _DROPIN_JOURNALD,
                        "[Journal]\nSystemMaxUse=500M\n",
                        legende="Écrit la limite dans un fichier séparé, sans toucher à journald.conf",
                    ),
                    Commande(
                        "sudo systemctl restart systemd-journald",
                        legende="Redémarre journald pour appliquer la limite immédiatement",
                    ),
                ),
                verification="systemctl is-active --quiet systemd-journald",
            ),
            # ════════════════════════════════════════════════════════════════
            # CHAPITRE OPTIONNEL — Déverrouiller le disque chiffré à distance
            # (brique 45, jumelle appli : brique 44). Toutes les étapes ci-dessous
            # sont `optionnelle=True` ET `condition=_CONDITION_RACINE_CHIFFREE` :
            # sur un disque en clair, elles s'affichent « non concernée » et rien
            # ne s'exécute. Seule l'étape « clé » (spéciale) écrit dans le profil.
            # ════════════════════════════════════════════════════════════════
            # ══ 12. Introduction (manuelle) ═════════════════════════════════
            Etape(
                etape_id="dropbear_intro",
                titre="Comprendre le déverrouillage à distance",
                section=_SECTION_DROPBEAR,
                type="manuelle",
                optionnelle=True,
                condition=_CONDITION_RACINE_CHIFFREE,
                essentiel=(
                    "Si vous avez choisi un disque **chiffré** à l'installation (étape "
                    "« Installer Ubuntu Server »), le "
                    "serveur réclame une phrase de passe **à chaque démarrage** — "
                    "normalement tapée au clavier, devant la machine. Ce chapitre "
                    "**optionnel** ajoute un accès distant à ce moment précis, pour "
                    "ne plus avoir à vous déplacer. Si vous n'avez pas chiffré le "
                    "disque, ce chapitre ne vous concerne pas : passez-le."
                ),
                explication=(
                    "### Pourquoi ce chapitre existe-t-il ?\n\n"
                    "Un disque chiffré ([LUKS](lexique:luks)) protège les données en "
                    "cas de vol du serveur, mais il a une conséquence pratique : au "
                    "démarrage, AVANT que Linux ne soit vraiment lancé, quelque chose "
                    "doit taper la phrase de passe pour déverrouiller le disque. Par "
                    "défaut, c'est un clavier branché sur la machine.\n\n"

                    "Ce chapitre installe un **mini-serveur SSH** "
                    "([dropbear](lexique:dropbear)) qui tourne à ce moment précis "
                    "(dans l'[initramfs](lexique:initramfs), l'image minimale "
                    "chargée avant le vrai système), pour pouvoir taper la phrase de "
                    "passe **à distance** depuis l'application — voir le "
                    "**Tableau de bord**, onglet **Supervision**, carte "
                    "**« Redémarrer le serveur »**.\n\n"

                    "### Ce que ça change, et ce que ça NE change PAS\n\n"

                    "- la **sécurité reste identique** : la phrase de passe LUKS "
                    "reste obligatoire, et c'est toujours vous qui la tapez — seul "
                    "le chemin change (réseau plutôt que clavier) ;\n"
                    "- ce n'est **pas automatique** : personne ne peut déverrouiller "
                    "le disque sans la phrase de passe, ce chapitre ne la mémorise "
                    "nulle part ;\n"
                    "- c'est **entièrement optionnel** : si vous préférez garder un "
                    "écran et un clavier branchés sur le serveur, passez ce "
                    "chapitre — rien d'autre n'en dépend.\n\n"

                    "**Un prérequis à connaître avant de continuer :** le "
                    "déverrouillage distant ne fonctionnera que si votre ordinateur "
                    "est **sur le même réseau local** que le serveur, ou connecté "
                    "au [VPN](lexique:vpn) **depuis une autre machine** que ce "
                    "serveur — on ne peut pas déverrouiller un serveur en passant "
                    "par un VPN qui tourne... sur ce même serveur, encore verrouillé."
                ),
                aller_plus_loin=(
                    "### Pourquoi ce chapitre n'apparaît-il pas toujours « à faire » ?\n\n"
                    "Il ne s'affiche « à faire » que si le disque **racine** de ce "
                    "serveur est chiffré. Sur une installation en clair, chaque "
                    "étape se marque automatiquement **« non concernée »** : il n'y "
                    "a rien à déverrouiller au démarrage, donc rien à préparer ici.\n\n"
                    "### Et si je chiffre le disque plus tard ?\n\n"
                    "Revenez simplement sur ce parcours : les étapes qui étaient "
                    "« non concernées » s'afficheront alors « à faire »."
                ),
                bilan=(
                    "Vous savez maintenant ce que ce chapitre met en place, et "
                    "pourquoi c'est sans risque pour la sécurité du disque. "
                    "Continuez pour l'installer."
                ),
            ),
            # ══ 13. Installer dropbear-initramfs (commandes) ════════════════
            Etape(
                etape_id="dropbear_installer",
                titre="Installer le mini-serveur SSH de démarrage",
                sous_titre="dropbear-initramfs",
                section=_SECTION_DROPBEAR,
                optionnelle=True,
                condition=_CONDITION_RACINE_CHIFFREE,
                essentiel=(
                    "`dropbear-initramfs` installe un mini-serveur SSH qui démarre "
                    "AVANT le système normal, juste le temps de réclamer la phrase "
                    "de passe du disque chiffré."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "Le SSH habituel (OpenSSH) ne peut pas répondre à ce moment-là : "
                    "il fait partie du système normal, qui est justement ce que le "
                    "disque chiffré empêche de démarrer tant que la phrase de passe "
                    "n'a pas été saisie. Il faut donc un second serveur SSH, "
                    "minimal, embarqué dans l'[initramfs](lexique:initramfs) — "
                    "l'image de démarrage chargée avant le disque déchiffré.\n\n"

                    "**[dropbear](lexique:dropbear)** est ce mini-serveur : "
                    "beaucoup plus léger qu'OpenSSH, conçu pour tenir dans un "
                    "espace de démarrage restreint. Le [paquet](lexique:paquet) "
                    "`dropbear-initramfs` l'installe et branche automatiquement son "
                    "démarrage sur l'initramfs.\n\n"

                    "### Et ensuite ?\n\n"
                    "Installé seul, ce paquet ne suffit pas : les étapes suivantes lui "
                    "donnent une adresse, un port dédié et votre clé, puis reconstruisent "
                    "l'initramfs pour qu'il les prenne en compte."
                ),
                aller_plus_loin=(
                    "### dropbear et OpenSSH cohabitent-ils ?\n\n"
                    "Oui, sans aucun conflit : dropbear ne tourne QUE dans "
                    "l'initramfs, avant que le système normal (et donc OpenSSH) ne "
                    "démarre. Une fois le disque déverrouillé et Linux lancé, "
                    "dropbear s'arrête et c'est de nouveau OpenSSH, sur le port 22, "
                    "qui répond — les deux ne sont jamais actifs en même temps."
                ),
                aide_echec=(
                    "Les causes les plus fréquentes sont les mêmes que pour toute "
                    "installation de [paquet](lexique:paquet) : pas d'accès "
                    "Internet, [dépôt](lexique:depot) momentanément indisponible, "
                    "gestionnaire de paquets verrouillé par une autre opération en "
                    "cours.\n\n"
                    "Cette étape est sans danger : vous pouvez la relancer autant "
                    "de fois que nécessaire."
                ),
                bilan=(
                    "Le mini-serveur dropbear est installé. Il ne répond pas "
                    "encore : il lui manque un port dédié et votre clé, posés par "
                    "les étapes suivantes."
                ),
                check=_CHECK_DROPBEAR_INSTALLE,
                commandes=(
                    Commande(
                        "sudo apt-get install -y dropbear-initramfs",
                        timeout=300,
                        legende="Installe le mini-serveur SSH embarqué dans l'initramfs",
                    ),
                ),
                verification=_CHECK_DROPBEAR_INSTALLE,
            ),
            # ══ 14. Adresse réseau de l'initramfs (commandes, sensible) ═════
            # Méthode 1 : fixer l'adresse avec `IP=` (la méthode des tutoriels
            # courants de dropbear-initramfs ; syntaxe : doc noyau « nfsroot »).
            # La réservation DHCP dans la box n'est qu'un COMPLÉMENT (étape
            # suivante) : retour d'expérience du 02/10/2026, il a fallu les deux.
            Etape(
                etape_id="dropbear_reseau",
                titre="Fixer l'adresse réseau de l'initramfs",
                section=_SECTION_DROPBEAR,
                sensible=True,
                consequence=(
                    "Une adresse fausse empêcherait de déverrouiller le serveur à distance au prochain redémarrage : il faudrait alors taper la phrase secrète devant lui."
                ),
                retour=(
                    "Rejouer l'étape depuis le réseau local ; l'ancien fichier est gardé en initramfs.conf.bak-gestionnaire."
                ),
                optionnelle=True,
                condition=_CONDITION_RACINE_CHIFFREE,
                essentiel=(
                    "Au démarrage, le disque est encore chiffré : seul "
                    "l'[initramfs](lexique:initramfs) tourne, et il lui faut une "
                    "adresse réseau pour que dropbear réponde. Cette étape prend "
                    "l'adresse par laquelle l'appli joint le serveur et la **fixe** dans "
                    "l'initramfs (ligne `IP=`). C'est la méthode que donnent les "
                    "tutoriels courants de dropbear-initramfs."
                ),
                explication=(
                    "### Pourquoi fixer l'adresse ?\n\n"
                    "Sans réglage, l'initramfs demande son adresse à la box par "
                    "[DHCP](lexique:dhcp) avec un petit client embarqué (pas celui du système "
                    "habituel). Rien ne garantit que la box lui réponde la même "
                    "adresse que d'habitude : dropbear peut alors répondre "
                    "ailleurs, et l'essai final échoue sans message clair. Fixer "
                    "l'adresse dans l'initramfs supprime cette incertitude.\n\n"

                    "### Ce que fait la commande\n\n"
                    "Elle part de l'adresse par laquelle l'appli est connectée au "
                    "serveur, retrouve la carte réseau qui la porte (l'*interface*), "
                    "le *masque* (la taille du réseau local) et la "
                    "[passerelle](lexique:passerelle) de **ce** réseau, puis :\n\n"
                    "1. garde une copie du fichier d'origine "
                    "(`initramfs.conf.bak-gestionnaire`, jamais écrasée) ;\n"
                    "2. remplace toute ligne `IP=` existante par la nouvelle, "
                    "au format `IP=adresse::passerelle:masque::interface:none` ;\n"
                    "3. **refuse d'écrire** si vous êtes connecté par un VPN ou par "
                    "une adresse publique (l'adresse du réseau local ne peut pas "
                    "être déduite de là), si la carte ou la passerelle n'est pas "
                    "trouvée, ou si un fichier de `/etc/initramfs-tools/conf.d/` "
                    "définit déjà `IP=` (il passerait avant le nôtre) ;\n"
                    "4. si le fichier a disparu, le remet depuis la copie avant "
                    "d'écrire (sans copie, elle refuse).\n\n"
                    "Connectez-vous donc depuis votre réseau local, avec l'adresse "
                    "locale du serveur, pour cette étape. "
                    "L'adresse posée est celle de la connexion **en ce moment** : "
                    "vérifiez dans la sortie que c'est bien celle qui doit rester "
                    "la sienne. Si elle est fausse, l'initramfs n'aura pas de "
                    "réseau au démarrage et il faudra un écran et un clavier "
                    "pour réparer. Le changement ne prend effet qu'après "
                    "« Reconstruire l'initramfs », plus bas.\n\n"

                    "### Et si l'essai échoue quand même ?\n\n"
                    "Certaines box refusent l'adresse imposée et en attribuent une "
                    "autre. Ajoutez alors la réservation dans la box (étape "
                    "suivante) : les deux ensemble. Si ni l'un ni l'autre ne "
                    "suffit, cherchez un tutoriel « dropbear-initramfs static "
                    "IP » : le comportement dépend de la carte réseau et de la "
                    "box."
                ),
                aller_plus_loin=(
                    "### Le format de la ligne\n\n"
                    "`IP=<adresse>:<serveur NFS>:<passerelle>:<masque>:<nom de "
                    "machine>:<interface>:<mode>` (doc du noyau, « nfsroot »). "
                    "Seuls les champs utiles sont remplis ; le mode `none` "
                    "désactive toute auto-configuration. Pour du DHCP explicite, "
                    "ce serait `IP=::::::dhcp`.\n\n"
                    "### Modifier ou annuler à la main\n\n"
                    "L'étape s'affiche « déjà faite » tant que la ligne fixe "
                    "l'adresse et la passerelle de la connexion. Si le serveur a "
                    "changé d'adresse (nouvelle box, adresse de l'installation), "
                    "elle repasse « à faire » : relancez-la, puis « Reconstruire "
                    "l'initramfs ». Connecté par un VPN, l'appli ne peut pas en "
                    "juger et se contente de vérifier que la ligne existe. Pour "
                    "l'éditer à la main : `sudo nano /etc/initramfs-tools/"
                    "initramfs.conf`. Pour revenir en "
                    "arrière, la copie `initramfs.conf.bak-gestionnaire` est dans "
                    "le même dossier.\n\n"
                    "### Une ancienne adresse qui revient toute seule\n\n"
                    "Au démarrage, Ubuntu recopie l'adresse de l'initramfs dans "
                    "le système (`/run/netplan/`). Une ligne `IP=` devenue fausse "
                    "laisse donc l'ancienne adresse sur la carte, à côté de celle "
                    "de la box, jusqu'à ce qu'elle soit corrigée ici puis "
                    "l'initramfs reconstruit et le serveur redémarré.\n\n"
                    "### Plusieurs interfaces\n\n"
                    "La commande prend la carte qui porte l'adresse de connexion. "
                    "Si dropbear doit répondre sur une autre, éditez la ligne à "
                    "la main et changez le nom de l'interface."
                ),
                aide_echec=(
                    "Si la commande refuse d'écrire :\n\n"
                    "- « pas une adresse de réseau local » ou « aucune passerelle "
                    "du réseau » : vous êtes connecté par un VPN, un tunnel ou "
                    "une adresse publique. Reconnectez l'appli depuis votre "
                    "réseau local, avec l'adresse locale du serveur ;\n"
                    "- « introuvable sur les cartes du serveur » : la connexion "
                    "passe par une redirection ; vérifiez avec `ip -4 a` ;\n"
                    "- « absent et aucune copie » : `initramfs.conf` a disparu "
                    "sans sauvegarde ; réinstallez-le avec `sudo apt install "
                    "--reinstall initramfs-tools-core` puis relancez ;\n"
                    "- « IP= déjà définie dans conf.d » : un fichier de ce "
                    "dossier impose déjà une adresse ; éditez-le plutôt que "
                    "d'ajouter une seconde ligne.\n\n"
                    "Rien n'a été modifié dans ces cas : relancez après "
                    "correction."
                ),
                bilan=(
                    "La ligne `IP=` est posée dans `/etc/initramfs-tools/"
                    "initramfs.conf`. Vérifiez dans la sortie que l'adresse, la "
                    "passerelle et l'interface sont les bonnes. Elle ne sera "
                    "prise en compte qu'après « Reconstruire l'initramfs »."
                ),
                check=_CHECK_DROPBEAR_IP,
                commandes=(
                    Commande(
                        _COMMANDE_DROPBEAR_IP,
                        lisible=(
                            f"f={_INITRAMFS_CONF}\n"
                            "# 1. Adresse de connexion (a) : 3e champ de $SSH_CONNECTION.\n"
                            "#    Adresse publique ou VPN (hors 10/8, 172.16/12, 192.168/16) :\n"
                            "#    message, rien n'est modifié.\n"
                            "# 2. Carte qui porte cette adresse (ifc) et son /24 → masque.\n"
                            "# 3. Passerelle (gw) : route par défaut de cette carte DANS ce réseau.\n"
                            "#    Introuvable (VPN, ancienne route) : message, rien n'est modifié.\n"
                            "# 4. Un fichier de /etc/initramfs-tools/conf.d définit déjà IP= ?\n"
                            "#    Message, rien n'est modifié (il passerait avant le nôtre).\n"
                            "# 5. initramfs.conf absent : le remettre depuis la copie (sinon refus).\n"
                            "#    Copier le fichier d'origine en .bak-gestionnaire (une seule fois).\n"
                            '# 6. Retirer l\'ancienne ligne IP= (sed -i "/^IP=/d"),\n'
                            "#    ajouter la nouvelle à la fin, et l'afficher :\n"
                            "IP=adresse::passerelle:masque::carte:none\n"
                            "# 7. Signaler les autres adresses de la carte (ancienne IP fixée ?)."
                        ),
                        legende="Fixe l'adresse de connexion du serveur dans l'initramfs (ligne IP=)",
                    ),
                ),
                verification=_CHECK_DROPBEAR_IP,
            ),
            # ══ 14bis. Réservation DHCP dans la box, en COMPLÉMENT (lecture seule) ══
            Etape(
                etape_id="dropbear_mac",
                titre="Réserver l'adresse dans la box (si l'essai échoue)",
                section=_SECTION_DROPBEAR,
                optionnelle=True,
                condition=_CONDITION_RACINE_CHIFFREE,
                essentiel=(
                    "Passez cette étape pour l'instant si vous avez déjà réservé "
                    "l'adresse à l'installation. Elle ne sert que si « Faire l'essai », "
                    "plus bas, échoue **alors que l'adresse est déjà fixée** (étape "
                    "précédente). Certaines box "
                    "refusent l'adresse imposée et en donnent une autre ; leur "
                    "faire réserver l'adresse pour ce serveur règle le problème. "
                    "Lit — sans rien modifier — l'adresse MAC, l'IP et la "
                    "passerelle, pour la page d'administration de la box. "
                    "L'[adresse MAC](lexique:adresse-mac) est ce qui permet à la "
                    "box de reconnaître le serveur."
                ),
                explication=(
                    "### Ce complément s'ajoute à l'IP fixe, il ne la remplace pas\n\n"
                    "Sur le serveur qui a servi à écrire ce parcours, fixer "
                    "l'adresse dans l'initramfs **et** la réserver dans la box "
                    "ont été nécessaires ensemble : la box refusait l'adresse "
                    "imposée et en attribuait une autre. Si votre essai a "
                    "fonctionné sans ça, passez cette étape.\n\n"

                    "### Ce que fait cette étape, et ce qu'elle ne fait PAS\n\n"
                    "Elle lit trois informations déjà connues du serveur "
                    "(`ip route`, `ip addr`, l'adresse MAC de l'interface) et les "
                    "affiche — **aucune écriture**, ni sur le serveur ni dans "
                    "l'application, donc rejouable sans risque à tout moment. "
                    "Aucun sudo n'est nécessaire.\n\n"
                    "Avec ces valeurs, ouvrez la page d'administration de votre "
                    "box, section réservation DHCP / bail statique, et associez "
                    "l'adresse MAC à l'IP affichée.\n\n"

                    "### Et si ça ne marche toujours pas ?\n\n"
                    "Cherchez un tutoriel « dropbear-initramfs static IP » : "
                    "aucune règle unique ne couvre toutes les cartes réseau et "
                    "toutes les box. En dernier recours, si dropbear répond sur "
                    "une adresse différente mais **toujours la même**, le "
                    "**Tableau de bord** → onglet **Supervision** → carte "
                    "**« Redémarrer le serveur »** → bouton "
                    "**« Adresse du déverrouillage… »** l'enregistre dans "
                    "l'application. Hors de chez vous, passez par un VPN qui ne "
                    "dépend pas de ce serveur (voir l'étape « Choisir un port dédié "
                    "pour dropbear ») plutôt que de rediriger ce port sur la box."
                ),
                bilan=(
                    "Ces trois valeurs sont celles à saisir dans la page de "
                    "réservation DHCP de la box."
                ),
                commandes=(
                    Commande(
                        # Partir de l'adresse de la connexion (3e champ de
                        # $SSH_CONNECTION) et non de « la première route par
                        # défaut » : une ancienne IP fixée peut rester sur la
                        # carte avec sa route morte (retour du 11/11/2026).
                        # Repli sur la route par défaut si elle est introuvable.
                        "set -- $SSH_CONNECTION; a=$3; "
                        "iface=$(ip -4 -o addr show to \"$a/32\" 2>/dev/null | awk '{print $2; exit}'); "
                        "[ -n \"$iface\" ] || iface=$(ip route show default | awk '{print $5; exit}'); "
                        "ip=$(ip -4 -o addr show to \"$a/32\" 2>/dev/null | awk '{print $4; exit}'); "
                        "[ -n \"$ip\" ] || ip=$(ip -4 -o addr show dev \"$iface\" scope global | "
                        "awk '{print $4; exit}'); "
                        "mac=$(cat /sys/class/net/$iface/address 2>/dev/null); "
                        "gw=$(ip -4 route show default dev \"$iface\" proto dhcp | awk '{print $3; exit}'); "
                        "[ -n \"$gw\" ] || gw=$(ip -4 route show default dev \"$iface\" | awk '{print $3; exit}'); "
                        "echo \"Interface reseau    : $iface\"; "
                        "echo \"Adresse IP actuelle  : $ip\"; "
                        "echo \"Adresse MAC          : $mac\"; "
                        "echo \"Passerelle           : $gw\"",
                        lisible=(
                            "# Rien n'est écrit : quatre lectures, puis leur affichage.\n"
                            "# L'adresse par laquelle l'appli est connectée (3e champ)\n"
                            "set -- $SSH_CONNECTION; a=$3\n"
                            "# La carte qui porte cette adresse, et l'adresse avec son masque\n"
                            "# (repli : la carte de la route par défaut)\n"
                            "iface=$(ip -4 -o addr show to \"$a/32\" | awk '{print $2; exit}')\n"
                            "ip=$(ip -4 -o addr show to \"$a/32\" | awk '{print $4; exit}')\n"
                            "# Son adresse MAC, que le système range dans un fichier\n"
                            "mac=$(cat /sys/class/net/$iface/address)\n"
                            "# La passerelle donnée par la box sur cette carte (sinon la première)\n"
                            "gw=$(ip -4 route show default dev \"$iface\" proto dhcp | awk '{print $3; exit}')\n"
                            "echo …   # affiche les quatre valeurs"
                        ),
                        legende="Lecture seule : interface, IP, adresse MAC, passerelle",
                    ),
                ),
            ),
            # ══ 15. Port dédié (commandes) ═══════════════════════════════════
            Etape(
                etape_id="dropbear_port",
                titre="Choisir un port dédié pour dropbear",
                section=_SECTION_DROPBEAR,
                optionnelle=True,
                condition=_CONDITION_RACINE_CHIFFREE,
                essentiel=(
                    f"dropbear doit répondre sur un [port](lexique:port) "
                    f"**différent** du SSH normal (22) : c'est ce qui permet à "
                    f"l'application de savoir si c'est le moment de déverrouiller "
                    f"le disque, ou une connexion normale. Port choisi ici : "
                    f"**{PORT_DROPBEAR}**."
                ),
                explication=(
                    "### Pourquoi un port différent, et pas le 22 ?\n\n"
                    "Après un redémarrage, l'application doit deviner si le "
                    "serveur est arrivé jusqu'au bout (SSH normal, port 22) ou "
                    "s'il attend encore la phrase de passe du disque (dropbear). "
                    "Si les deux répondaient sur le même port, impossible de "
                    "distinguer les deux situations. Un [port](lexique:port) "
                    f"dédié — **{PORT_DROPBEAR}** — lève l'ambiguïté : c'est lui "
                    "que la carte « Redémarrer le serveur » interroge pour savoir "
                    "quoi proposer.\n\n"

                    "La commande écrit ce réglage d'une ligne dans le fichier de "
                    "configuration de dropbear, affiché en clair dans « Ce qui va se passer »."
                ),
                aller_plus_loin=(
                    "### Faut-il ouvrir ce port dans le pare-feu ?\n\n"
                    "Non. Au moment où dropbear tourne, le système normal n'a pas "
                    "encore démarré, et le [pare-feu](lexique:pare-feu) (ufw) non "
                    "plus : aucune règle ne s'applique encore. Sur votre réseau "
                    "local, il n'y a donc rien à faire.\n\n"
                    "### Et depuis l'extérieur de chez vous ?\n\n"
                    "Passez par un [VPN](lexique:vpn) qui **ne tourne pas sur ce "
                    "serveur** : celui de votre box si elle en propose un, ou un VPN "
                    "installé sur une autre machine de la maison. Un VPN hébergé sur "
                    "ce serveur (comme celui du parcours « Accéder à ses services ») "
                    "est éteint tant que le disque n'est pas déverrouillé : il ne "
                    "peut pas servir à ce moment-là.\n\n"
                    "Évitez de rediriger le port "
                    f"{PORT_DROPBEAR} sur la box : à chaque redémarrage, dropbear "
                    "serait joignable par tout Internet, et c'est précisément le "
                    "moment où l'on tape la phrase de passe du disque.\n\n"
                    "### Pourquoi la commande commence-t-elle par `sudo sh -c` ?\n\n"
                    "Un simple `sudo cat > fichier` échouerait : la redirection "
                    "`>`, qui écrit le fichier, s'exécuterait avec vos droits à "
                    "vous, pas ceux de [root](lexique:root). `sudo sh -c '…'` "
                    "lance toute la ligne, écriture comprise, en administrateur."
                ),
                aide_echec=(
                    "Si l'écriture échoue, vérifiez que l'étape précédente "
                    "(installation de dropbear-initramfs) a bien réussi : c'est "
                    "elle qui crée le dossier de configuration. Cette étape peut "
                    "être relancée sans risque."
                ),
                bilan=(
                    f"dropbear est maintenant configuré pour répondre sur le port "
                    f"{PORT_DROPBEAR}. Il ne lui manque plus que votre clé."
                ),
                check=_CHECK_DROPBEAR_PORT,
                commandes=(
                    commande_ecrire_fichier_sudo(
                        _DROPBEAR_CONF,
                        f'DROPBEAR_OPTIONS="-p {PORT_DROPBEAR}"\n',
                        legende=f"Fixe le port d'écoute de dropbear sur {PORT_DROPBEAR}",
                    ),
                ),
                verification=_CHECK_DROPBEAR_PORT,
            ),
            # ══ 16. Déposer la clé (spéciale) ════════════════════════════════
            Etape(
                etape_id="dropbear_cle",
                titre="Déposer votre clé dans l'initramfs",
                section=_SECTION_DROPBEAR,
                type="speciale",
                action_id="poser_cle_dropbear",
                # Écrit sur le serveur, sans fenêtre (pas de risque d'accès) : l'aperçu
                # des commandes se lit dans « Ce que l'appli va faire » (apercu_speciales).
                optionnelle=True,
                condition=_CONDITION_RACINE_CHIFFREE,
                requiert=("cle_ssh",),
                essentiel=(
                    "L'initramfs n'a ni compte utilisateur ni mot de passe : "
                    "dropbear n'accepte QU'une connexion par clé. Cette étape "
                    "réutilise la clé posée plus haut (« Installer une clé SSH ») "
                    "— inutile d'en créer une seconde."
                ),
                explication=(
                    "### Pourquoi obligatoirement une clé, jamais un mot de passe ?\n\n"
                    "L'[initramfs](lexique:initramfs) est une image minimale : il "
                    "n'y a ni gestion des comptes ni `passwd`. dropbear n'a donc "
                    "techniquement AUCUN moyen de vérifier un mot de passe à ce "
                    "stade — seule l'authentification par "
                    "[clé SSH](lexique:cle-ssh) fonctionne, même si votre "
                    "connexion normale au serveur se fait par mot de passe.\n\n"

                    "### Ce que fait cette étape\n\n"
                    "1. elle relit la clé **publique** déjà générée par l'étape "
                    "« Installer une clé SSH » (`id_gestionnaire.pub`) — rien de "
                    "nouveau n'est créé ;\n\n"
                    f"2. elle l'ajoute dans `{DROPBEAR_AUTHORIZED_KEYS}`, le "
                    "fichier que [dropbear](lexique:dropbear) consulte au "
                    "démarrage ;\n\n"
                    "3. elle indique à l'application où se trouve désormais ce "
                    "point d'accès (port, clé) : c'est ce qui permet à la carte "
                    "**« Redémarrer le serveur »** (Tableau de bord, onglet "
                    "Supervision) de proposer "
                    "le déverrouillage à distance après un redémarrage.\n\n"

                    "Comme à l'étape « Installer une clé SSH », seule la clé "
                    "**publique** quitte votre PC : la clé privée n'est jamais "
                    "envoyée nulle part."
                ),
                aller_plus_loin=(
                    "### Pourquoi ne pas générer une clé séparée pour dropbear ?\n\n"
                    "Rien ne l'interdirait, mais cela ferait une clé de plus à "
                    "gérer (et à révoquer le jour venu) pour un bénéfice nul : la "
                    "clé privée de l'étape « Installer une clé SSH » ne quitte "
                    "jamais votre ordinateur, et la réutiliser ne réduit en rien "
                    "la sécurité."
                ),
                aide_echec=(
                    "Si le dépôt échoue :\n\n"
                    "- vérifiez que l'étape « Installer une clé SSH », plus haut, "
                    "est bien terminée (c'est un prérequis) ;\n"
                    "- vérifiez que la connexion SSH normale fonctionne toujours "
                    "— cette étape n'y touche pas, mais elle en a besoin pour "
                    "agir ;\n"
                    "- vous pouvez relancer cette étape sans risque : elle "
                    "n'efface jamais une clé déjà présente."
                ),
                bilan=(
                    "Votre clé publique est maintenant dans l'initramfs, et le "
                    "profil de ce serveur pointe vers ce point d'accès. Il reste "
                    "à reconstruire l'initramfs pour que ce réglage prenne effet "
                    "au prochain démarrage."
                ),
                check=_CHECK_DROPBEAR_CLE,
                # Rejouée après l'action : l'étape ne réussit que si le serveur
                # montre le résultat (02/01/2027).
                verification=_CHECK_DROPBEAR_CLE,
            ),
            # ══ 17. Reconstruire l'initramfs (commandes, sans fenêtre) ══════
            Etape(
                etape_id="dropbear_initramfs",
                titre="Reconstruire l'initramfs",
                section=_SECTION_DROPBEAR,
                optionnelle=True,
                condition=_CONDITION_RACINE_CHIFFREE,
                requiert=("dropbear_port", "dropbear_cle"),
                essentiel=(
                    "dropbear, le port choisi et votre clé ne prendront effet "
                    "qu'après avoir reconstruit l'image de démarrage qui les "
                    "embarque. C'est une opération courante et sans danger : "
                    "Ubuntu la refait lui-même à chaque mise à jour du noyau."
                ),
                explication=(
                    "### Pourquoi cette étape est-elle nécessaire ?\n\n"
                    "Les trois étapes précédentes (installation, port, clé) n'ont "
                    "modifié que des fichiers de configuration. "
                    "L'[initramfs](lexique:initramfs) lui-même — l'image "
                    "réellement chargée au démarrage — est un fichier figé "
                    "(`/boot/initrd.img-...`) : tant qu'il n'est pas régénéré, il "
                    "ne contient ni le dropbear installé, ni le port choisi, ni "
                    "votre clé.\n\n"

                    "La commande reconstruit l'image du noyau actuellement utilisé, "
                    "avec tous les réglages en place à cet instant.\n\n"

                    "### Est-ce risqué ?\n\n"
                    "Elle touche à ce qui sert à démarrer le serveur, mais le risque "
                    "réel est faible : c'est une opération standard, qu'Ubuntu "
                    "effectue lui-même après chaque mise à jour du noyau. Si elle "
                    "échoue, l'ancienne image reste en place. Le vrai contrôle "
                    "vient au redémarrage, avec l'étape « Faire l'essai »."
                ),
                aller_plus_loin=(
                    "### Pourquoi cette étape n'a-t-elle pas de coche verte "
                    "permanente ?\n\n"
                    "Contrairement aux autres étapes, celle-ci n'a pas de test "
                    "fiable pour savoir si elle est « déjà faite » : la seule "
                    "façon de vérifier sérieusement serait d'inspecter le contenu "
                    "de l'image de démarrage, ce qui est coûteux et resterait "
                    "ambigu (un ancien réglage pourrait avoir été embarqué, pas "
                    "forcément le dernier). Comme `update-initramfs -u` ne fait "
                    "aucun mal à être relancée, l'étape reste simplement « à "
                    "faire » : relancez-la après toute modification du port ou de "
                    "la clé, ci-dessus."
                ),
                aide_echec=(
                    "Si la reconstruction échoue, le disque n'est **pas** mis en "
                    "danger : l'ancienne image de démarrage reste en place tant "
                    "qu'une nouvelle n'a pas été générée avec succès.\n\n"
                    "Vérifiez l'espace disque disponible dans `/boot` — c'est la "
                    "cause la plus fréquente d'un échec de reconstruction."
                ),
                bilan=(
                    "L'initramfs embarque maintenant dropbear, son port dédié et "
                    "votre clé. Le déverrouillage à distance sera actif dès le "
                    "prochain redémarrage."
                ),
                commandes=(
                    Commande(
                        "sudo update-initramfs -u",
                        timeout=300,
                        legende="Reconstruit l'image de démarrage avec les réglages actuels",
                    ),
                ),
            ),
            # ══ 18. Faire l'essai (manuelle, renvoie vers Santé) ════════════
            Etape(
                etape_id="dropbear_essai",
                titre="Faire l'essai",
                section=_SECTION_DROPBEAR,
                type="manuelle",
                optionnelle=True,
                condition=_CONDITION_RACINE_CHIFFREE,
                essentiel=(
                    "Ce chapitre ne redémarre jamais le serveur lui-même : "
                    "l'essai se fait depuis le **Tableau de bord**, onglet "
                    "**Supervision**, carte **« Redémarrer le serveur »**, qui "
                    "vous demandera la phrase de "
                    "passe au bon moment."
                ),
                explication=(
                    "### Comment tester ce qui vient d'être mis en place ?\n\n"
                    "Rendez-vous dans le **Tableau de bord**, onglet "
                    "**Supervision**, puis utilisez la carte "
                    "**« Redémarrer le serveur »**. Si les étapes précédentes ont "
                    "réussi, elle affichera que le déverrouillage à distance est "
                    "**prêt** ; après le redémarrage, l'application vous "
                    "proposera de saisir la phrase de passe LUKS pour terminer le "
                    "démarrage — sans clavier ni écran branchés sur le serveur.\n\n"

                    "**Pourquoi pas directement ici ?** Ce parcours "
                    "d'installation ne redémarre jamais le serveur lui-même : "
                    "c'est un geste à part entière, avec sa propre confirmation "
                    "et son propre suivi, que le Tableau de bord prend en charge "
                    "spécifiquement.\n\n"

                    "**Rappel de prérequis :** pour que l'essai fonctionne, votre "
                    "ordinateur doit être sur le même réseau local que le "
                    "serveur, ou connecté au [VPN](lexique:vpn) depuis une "
                    "**autre** machine que ce serveur."
                ),
                aller_plus_loin=(
                    "### Et si je change plus tard le port ou la clé ?\n\n"
                    "Revenez sur les étapes concernées de ce chapitre : chacune "
                    "reste rejouable sans risque, et « Reconstruire l'initramfs » "
                    "doit simplement être relancée en dernier pour que le "
                    "changement prenne effet au prochain démarrage."
                ),
                aide_echec=(
                    "Si la carte « Redémarrer le serveur » indique que le "
                    "déverrouillage n'est « pas "
                    "prêt » : reprenez les étapes de ce chapitre depuis le début "
                    "et vérifiez-les (bouton **Vérifier**) une par une.\n\n"
                    "**Le déverrouillage est annoncé prêt, mais rien ne répond au "
                    "redémarrage.** Le plus souvent, dropbear a reçu une autre "
                    "adresse IP que celle du serveur une fois démarré. Dans "
                    "l'ordre :\n\n"
                    "1. vérifiez que **« Fixer l'adresse réseau de "
                    "l'initramfs »** est faite, et que **« Reconstruire "
                    "l'initramfs »** a été relancée après elle ;\n"
                    "2. si ça ne suffit pas, ajoutez la réservation dans la box "
                    "(étape **« Réserver l'adresse dans la box »** : adresse fixe "
                    "ET réservation ensemble) ;\n"
                    "3. si ça ne suffit toujours pas, cherchez un tutoriel "
                    "« dropbear-initramfs static IP » : le comportement dépend de "
                    "la carte réseau et de la box ;\n"
                    "4. en dernier recours, si dropbear répond sur une adresse "
                    "différente mais **toujours la même**, le bouton **« Adresse "
                    "du déverrouillage… »** de la carte « Redémarrer le serveur » "
                    "l'enregistre dans "
                    "l'application (depuis l'extérieur de votre réseau, passez "
                    "par un VPN qui ne tourne pas sur ce serveur, plutôt qu'une "
                    "redirection de port dans la box).\n\n"
                    "**La carte « Redémarrer le serveur » affiche « Authentication "
                    "failed ».** "
                    "dropbear répond, c'est donc la **clé** qui ne correspond "
                    "plus. Cas le plus courant : la clé a été redéposée (étape "
                    "**« Déposer votre clé dans l'initramfs »**) sans relancer "
                    "**« Reconstruire l'initramfs »** juste après. Rejouez cette "
                    "dernière, puis retentez un redémarrage."
                ),
                bilan=(
                    "Le déverrouillage à distance est en place. Gardez à l'esprit "
                    "qu'il faudra toujours être sur le réseau local (ou sur le "
                    "VPN, depuis une autre machine) au moment de redémarrer un "
                    "serveur au disque chiffré."
                ),
            ),
            # ══ 19. Brancher l'appli (spéciale) — avant le bilan ═══════════
            # Recopie la connexion de ce parcours dans les Réglages : avant le
            # 06/12/2026, le bilan demandait de la retaper à la main.
            Etape(
                etape_id="brancher_appli",
                titre="Brancher l'application sur ce serveur",
                section="Bilan",
                type="speciale",
                action_id="brancher_appli",
                essentiel=(
                    "On indique à l'application que c'est ce serveur qu'elle doit "
                    "suivre au quotidien : le Tableau de bord, les Logs, les Mises à "
                    "jour… L'adresse, le compte et la clé sont ceux de ce parcours ; "
                    "rien n'est à retaper."
                ),
                explication=(
                    "### Deux connexions, une seule saisie\n\n"
                    "Ce parcours a sa propre connexion, celle de l'écran **Préparer** : "
                    "on peut ainsi installer un nouveau serveur sans toucher à celui "
                    "que l'application suit déjà. Les autres pages, elles, utilisent "
                    "la connexion des **Réglages**.\n\n"
                    "Cette étape recopie dans les Réglages l'adresse, le port, "
                    "l'utilisateur et la clé `id_gestionnaire` créée à l'étape "
                    "« Installer une clé SSH », puis connecte l'application. Si les "
                    "Réglages visent déjà un autre serveur, elle vous demande avant "
                    "de les remplacer.\n\n"
                    "Rien n'est envoyé au serveur : tout se passe sur ce PC."
                ),
                bilan=(
                    "L'application suit ce serveur : ouvrez le **Tableau de bord** "
                    "pour le voir."
                ),
            ),
            # ══ 20. Bilan (manuelle) — en FIN de parcours, après le chapitre optionnel ═══════════════════════════════════════
            Etape(
                etape_id="bilan",
                titre="Bilan",
                type="manuelle",
                section="Bilan",
                essentiel=(
                    "Votre serveur est à jour, accessible par clé (seulement par clé si "
                    "vous n'avez pas passé cette étape), protégé par un pare-feu et "
                    "fail2ban, et il se corrige seul. L'application le suit désormais "
                    "au quotidien."
                ),
                explication=(
                    "### Ce qui est en place\n\n"
                    "- système à jour, et correctifs de sécurité installés chaque jour ;\n"
                    "- accès **par clé** ; mot de passe SSH coupé, sauf si vous avez passé "
                    "l'étape « Ne plus accepter que les clés SSH » ;\n"
                    "- **pare-feu** actif : seul SSH est ouvert aux programmes du serveur ;\n"
                    "- **fail2ban** contre ceux qui s'acharnent ;\n"
                    "- **journal système borné** à 500 Mo ;\n"
                    "- (si bureau) mise en veille neutralisée.\n\n"
                    "### L'application suit ce serveur\n\n"
                    "L'étape précédente a recopié sa connexion dans les **Réglages** : "
                    "le Tableau de bord, les Logs, les Mises à jour… le pilotent "
                    "désormais. Si vous l'avez passée, c'est dans les Réglages qu'on "
                    "renseigne l'hôte, l'utilisateur et la clé "
                    "`~/.ssh/gestionnaire_serveur/id_gestionnaire`.\n\n"
                    "### Et ensuite ?\n\n"
                    "Le parcours **« 2 - Débuter un serveur avec Docker »** installe "
                    "Docker, Dockge, puis vos premières applications. Une chose à savoir "
                    "avant d'y aller : le pare-feu ne protège pas les conteneurs, c'est "
                    "leur [adresse d'écoute](lexique:adresse-ecoute) qui compte. Le "
                    "parcours Docker vous le montre."
                ),
            ),
        ),
    )


# ── FAKE À ÉTAT ────────────────────────────────────────────────────────────
# Serveur simulé : Kubuntu neuf, utilisateur `yannis` (non-root). Chaque check
# part « à faire » ; l'action de l'étape pose son marqueur, le check bascule.
#
# Trois checks/conditions à réponse FIXE (dans core/fake_fixtures.py, pas ici) :
#   • `systemctl get-default`      → "graphical.target" (bureau présent → étape 4 concernée)
#   • `test "$(id -un)" != root`   → exit 0 (non-root → étape 7 concernée)
#   • `lsblk -snlo TYPE … crypt`   → exit 0 (racine chiffrée → chapitre 12-18 concerné,
#     brique 45 ; fixture PARTAGÉE avec la brique 44, `redemarrage_detect_luks.txt`,
#     pas dupliquée ici)
# Le marqueur `cle_ok` (étape 6, spéciale) est posé par l'action installer_cle_ssh,
# et `dropbear_cle_ok` (étape 16, spéciale) par poser_cle_dropbear : ni l'une ni
# l'autre n'exécute de commande serveur en --fake.
FAKE_ETAT = [
    (r"apt-get -y upgrade", "maj_faites"),
    (r"systemctl mask sleep.target", "veille_ok"),
    (r"timedatectl set-timezone", "fuseau_ok"),
    (r"systemctl reload ssh", "sshd_durci"),
    (r"ufw --force enable", "ufw_actif"),
    (r"enable --now fail2ban", "fail2ban_ok"),
    (r"cat > /etc/apt/apt.conf.d/20auto-upgrades", "maj_auto_ok"),
    # Marqueur posé par la DERNIÈRE commande de l'étape (le redémarrage, pas
    # l'écriture) : le script d'écriture contient lui-même « SystemMaxUse= »
    # mais aucun `grep`, donc ne matche pas le check ci-dessous (même piège
    # que la création des réseaux par famille dans docker_apps.py).
    (r"systemctl restart systemd-journald", "rotation_journal_ok"),
    # Déverrouillage distant du disque chiffré (brique 45, chapitre optionnel).
    # Verbes distincts de leurs checks respectifs (apt-get/dpkg-query, cat//grep,
    # update-initramfs/rien) : aucune de ces regex ne doit matcher l'action ET le
    # check d'une même étape, sous peine que `FakeParcoursSsh` intercepte l'action
    # comme si c'était un check (voir `core/parcours_fake.py`).
    (r"apt-get install -y dropbear-initramfs", "dropbear_installe"),
    (r"cat > /etc/dropbear/initramfs/dropbear\.conf", "dropbear_port_ok"),
    (r'sed -i "/\^IP=/d"', "dropbear_ip_ok"),  # écriture de la ligne IP= (étape dropbear_reseau)
    (r"update-initramfs -u", "dropbear_initramfs_ok"),  # posé, mais AUCUN check ne le lit (voir plus bas)
]

# Lectures avant / après (`Etape.constat`) : (regex, marqueur, sortie sans, sortie avec).
# Regex ancrées sur la commande exacte : elles passent AVANT les checks dans
# `FakeParcoursSsh.run`, elles ne doivent donc jamais attraper un check ni une
# commande (test_completude_fake le vérifie). Sorties courtes, calquées sur
# Ubuntu 24.04 ; noms de paquets et heures seulement indicatifs.
FAKE_CONSTATS = [
    (r"^apt list --upgradable 2>/dev/null$", "maj_faites",
     "Listing...\n"
     "curl/noble-updates 8.5.0-2ubuntu10.6 amd64 [upgradable from: 8.5.0-2ubuntu10.5]\n"
     "libssl3t64/noble-updates 3.0.13-0ubuntu3.5 amd64 [upgradable from: 3.0.13-0ubuntu3.4]\n"
     "openssh-server/noble-updates 1:9.6p1-3ubuntu13.8 amd64 [upgradable from: 1:9.6p1-3ubuntu13.5]",
     "Listing..."),
    (r"^timedatectl$", "fuseau_ok",
     "               Local time: Fri 2027-01-01 09:30:00 UTC\n"
     "           Universal time: Fri 2027-01-01 09:30:00 UTC\n"
     "                Time zone: Etc/UTC (UTC, +0000)\n"
     "System clock synchronized: yes\n"
     "              NTP service: active",
     "               Local time: Fri 2027-01-01 10:30:00 CET\n"
     "           Universal time: Fri 2027-01-01 09:30:00 UTC\n"
     "                Time zone: Europe/Paris (CET, +0100)\n"
     "System clock synchronized: yes\n"
     "              NTP service: active"),
    (r"ufw status verbose$", "ufw_actif",
     "Status: inactive",
     "Status: active\n"
     "Logging: on (low)\n"
     "Default: deny (incoming), allow (outgoing), deny (routed)\n"
     "New profiles: skip\n\n"
     "To                         Action      From\n"
     "--                         ------      ----\n"
     "22/tcp                     ALLOW IN    Anywhere\n"
     "22/tcp (v6)                ALLOW IN    Anywhere (v6)"),
    (r"^systemctl status fail2ban --no-pager --lines=0$", "fail2ban_ok",
     "Unit fail2ban.service could not be found.",
     "● fail2ban.service - Fail2Ban Service\n"
     "     Loaded: loaded (/usr/lib/systemd/system/fail2ban.service; enabled; preset: enabled)\n"
     "     Active: active (running) since Fri 2027-01-01 10:31:12 CET; 2s ago"),
    (r"^apt-config dump \| grep Periodic$", "maj_auto_ok",
     "",
     "APT::Periodic \"\";\n"
     "APT::Periodic::Update-Package-Lists \"1\";\n"
     "APT::Periodic::Unattended-Upgrade \"1\";"),
    (rf"^cat {re.escape(_DROPIN_JOURNALD)}$", "rotation_journal_ok",
     f"cat: {_DROPIN_JOURNALD}: No such file or directory",
     "[Journal]\nSystemMaxUse=500M"),
]

FAKE_CHECKS = [
    (r"apt-get -s upgrade", "maj_faites"),
    (r"is-enabled sleep.target", "veille_ok"),
    (r"timedatectl show -p Timezone", "fuseau_ok"),
    # Clé de CE PC dans authorized_keys (`__CLE_PC__` substitué avant l'envoi).
    (r"grep -qF -- .* ~/\.ssh/authorized_keys", "cle_ok"),
    (r"sshd -T", "sshd_durci"),
    (r"ufw status", "ufw_actif"),
    (r"is-active --quiet fail2ban", "fail2ban_ok"),
    (r"dpkg-query -W -f='\$\{Status\}' unattended-upgrades", "maj_auto_ok"),
    (r"grep -q 'SystemMaxUse=", "rotation_journal_ok"),
    # Déverrouillage distant du disque chiffré (brique 45, chapitre optionnel).
    (r"dpkg-query -W -f=\. dropbear-initramfs", "dropbear_installe"),
    (rf'grep -q -- "-p {PORT_DROPBEAR}"', "dropbear_port_ok"),
    (r"test -s /etc/dropbear/initramfs/authorized_keys", "dropbear_cle_ok"),
    (r'grep -q "\^IP=\[0-9\]"', "dropbear_ip_ok"),
    # Pas d'entrée pour `dropbear_initramfs` (étape 17) : elle n'a NI check NI
    # verification (« difficile à tester proprement », cf. la spec de la brique 45)
    # — sa seule preuve de succès est le code retour de `update-initramfs -u`.
]
