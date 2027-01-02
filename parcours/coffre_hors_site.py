"""parcours/coffre_hors_site.py — Mettre en place le coffre hors-site : une
copie chiffrée, dédupliquée et en « ajout seulement » des gros services
(fichiers d'OpenCloud, de Nextcloud, de SFTPGo, et les bases) vers le second
serveur, avec restic.

Système À PART de « Sauvegarde vers un second serveur » (copie rsync) : autre
compte sur le second serveur (`resticdrop`), autre clé, autre dossier, autre
planification. Rien de la copie rsync n'est lu ni modifié.

Presque toutes les étapes sont `speciale` : elles font passer une valeur
d'un serveur à l'autre (clé publique, identité SSH, mots de passe tirés au
sort) ou dépendent des réglages rangés sur le principal, que le système de
jetons du moteur ne connaît pas. Leurs actions vivent dans
`modules/coffre_parcours.py` ; leur `check` ne sert qu'à l'affichage « déjà
en place » (voir `core/parcours.py`).

La restauration n'est pas dans ce parcours : elle viendra dans un second temps.
"""
from __future__ import annotations

from core import coffre_installation as ci
from core import coffre_restic as cr
from core import coffre_scripts as cs
from core.parcours import Commande, Etape, Parcours

_DOSSIER = cr.DOSSIER                       # ~/.coffre-hors-site
_CLE = f"{_DOSSIER}/{cr.FICHIER_CLE}"


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="coffre_hors_site",
        titre="Coffre hors-site (copie chiffrée vers le second serveur)",
        description=(
            "### Un coffre chiffré sur le second serveur\n\n"
            "Ce parcours met en place une copie **chiffrée** et **dédupliquée** de vos "
            "gros services (fichiers d'OpenCloud, de Nextcloud, de SFTPGo, bases de "
            "données) sur le second serveur, avec [restic](lexique:restic). Chaque nuit, "
            "seules les différences partent : un service de plusieurs centaines de "
            "gigaoctets ne repart pas en entier.\n\n"
            "Le second serveur reçoit les données en **ajout seulement** : même un "
            "serveur principal piraté ne pourrait pas effacer ce qui est déjà au coffre.\n\n"
            "C'est un système **à part** de « Sauvegarde vers un second serveur » : "
            "vous pouvez utiliser l'un, l'autre ou les deux. Rien de la copie actuelle "
            "n'est modifié.\n\n"
            "Avant de commencer, connectez la seconde machine dans l'onglet "
            "**« Second serveur »**, en haut à gauche. La récupération des données "
            "depuis le coffre viendra dans une prochaine version."
        ),
        etapes=(
            # ══ 1. Outils ══════════════════════════════════════════════════
            Etape(
                etape_id="outils_principal",
                titre="Préparer le serveur principal",
                section="Préparer les deux serveurs",
                cible="primaire",
                essentiel=(
                    "On vérifie que le serveur principal a Docker et les petits outils "
                    "dont le coffre a besoin (téléchargement, décompression, verrou)."
                ),
                explication=(
                    "`curl` télécharge restic, `bzip2` le décompresse, `flock` empêche "
                    "deux envois de se lancer en même temps et `ssh` ouvre le tunnel "
                    "vers le second serveur. Docker doit déjà être installé : le coffre "
                    "lit les dossiers des applications à travers leurs conteneurs."
                ),
                aide_echec=(
                    "Si Docker manque, suivez d'abord le parcours "
                    "[Docker et Dockge](fiche:docker_apps)."
                ),
                check=(
                    "command -v curl >/dev/null && command -v bzip2 >/dev/null && "
                    "command -v flock >/dev/null && command -v ssh >/dev/null && "
                    "command -v docker >/dev/null"
                ),
                commandes=(
                    Commande(
                        "sudo apt-get install -y curl bzip2 util-linux openssh-client",
                        timeout=600,
                        legende="Installe les outils de téléchargement, de décompression et de verrou.",
                    ),
                ),
                verification=(
                    "command -v curl >/dev/null && command -v bzip2 >/dev/null && "
                    "command -v flock >/dev/null && command -v ssh >/dev/null && "
                    "command -v docker >/dev/null"
                ),
            ),
            Etape(
                etape_id="outils_second",
                titre="Préparer le second serveur",
                section="Préparer les deux serveurs",
                cible="distant",
                essentiel=(
                    "On installe sur le second serveur l'outil `jq`, qui sert à repérer "
                    "de fausses versions avant chaque nettoyage. Docker doit y être installé."
                ),
                explication=(
                    "Le nettoyage du coffre tourne sur le second serveur. Avant d'effacer "
                    "quoi que ce soit, il lit la liste des versions avec `jq` et s'arrête "
                    "s'il en voit de suspectes (datées dans le futur, ou en rafale). Sans "
                    "`jq`, il refuse de nettoyer.\n\n"
                    "Le récepteur du coffre tourne dans Docker, avec `docker compose`."
                ),
                aide_echec=(
                    "Si Docker manque sur le second serveur, installez-le avec le parcours "
                    "[Docker et Dockge](fiche:docker_apps) en vous connectant à cette machine."
                ),
                check="command -v jq >/dev/null && command -v docker >/dev/null",
                commandes=(
                    Commande(
                        "sudo apt-get install -y jq",
                        timeout=300,
                        legende="Installe jq, qui lit la liste des versions avant chaque nettoyage.",
                    ),
                ),
                verification="command -v jq >/dev/null && command -v docker >/dev/null",
            ),
            Etape(
                etape_id="reglages",
                titre="Choisir le second serveur",
                section="Préparer les deux serveurs",
                cible="primaire",
                type="speciale",
                action_id="choisir_reglages_coffre",
                # Écrit sur le serveur, sans fenêtre (pas de risque d'accès) : l'aperçu
                # des commandes se lit dans « Ce que l'appli va faire » (apercu_speciales).
                requiert=("outils_principal",),
                essentiel=(
                    "On indique l'adresse par laquelle le serveur principal joint le second, "
                    "et le dossier qui accueillera le coffre sur le second serveur."
                ),
                explication=(
                    "L'adresse est celle **vue du serveur principal** : une adresse locale "
                    "si les deux machines sont chez vous, sinon une adresse publique, un nom "
                    "de domaine ou une adresse VPN. Si vous avez déjà mis en place la "
                    "sauvegarde vers le second serveur, son adresse est proposée.\n\n"
                    f"Le dossier proposé est `{ci.DOSSIER_SECOND_DEFAUT}`. Si le second "
                    "serveur a un disque réservé aux sauvegardes, choisissez plutôt un "
                    "dossier sur ce disque, **déjà monté**.\n\n"
                    "Ces réglages sont rangés sur le serveur principal : tout PC qui le "
                    "pilote les retrouve."
                ),
                bilan="Le second serveur et le dossier du coffre sont enregistrés.",
                check=f"test -s {_DOSSIER}/{ci.FICHIER_REGLAGES}",
                # Rejouée après l'action : l'étape ne réussit que si le serveur
                # montre le résultat (02/01/2027).
                verification=f"test -s {_DOSSIER}/{ci.FICHIER_REGLAGES}",
            ),
            Etape(
                etape_id="cle_tunnel",
                titre="Générer la clé du tunnel",
                section="Préparer les deux serveurs",
                cible="primaire",
                requiert=("reglages",),
                essentiel=(
                    "On crée sur le serveur principal une [clé SSH](lexique:cle-ssh) "
                    "réservée au coffre. Elle ne servira qu'à ouvrir un tunnel vers le "
                    "récepteur du second serveur."
                ),
                explication=(
                    "Cette clé est différente de celle de la copie rsync : chacune se "
                    "retire sans toucher à l'autre. Elle n'a pas de phrase de passe pour "
                    "que l'envoi de nuit tourne seul ; c'est pourquoi le second serveur la "
                    "bride (étape « Créer le compte du tunnel »)."
                ),
                bilan="La clé du tunnel est prête. Sa partie privée ne quitte pas le serveur principal.",
                check=f"test -f {_CLE}",
                commandes=(
                    Commande(
                        f"umask 077 && mkdir -p {_DOSSIER} && chmod 700 {_DOSSIER}",
                        legende="Crée le dossier du coffre, lisible par votre seul compte.",
                    ),
                    Commande(
                        f"test -f {_CLE} || ssh-keygen -t ed25519 -N \"\" "
                        f"-C coffre-hors-site -f {_CLE}",
                        legende="Crée la clé Ed25519 du tunnel, sans phrase de passe (rejouable).",
                    ),
                ),
                verification=f"test -f {_CLE}.pub",
            ),
            # ══ 2. Second serveur ═════════════════════════════════════════
            Etape(
                etape_id="recepteur",
                titre="Installer le récepteur",
                section="Le second serveur",
                cible="distant",
                type="speciale",
                action_id="installer_recepteur_coffre",
                requiert=("outils_second", "reglages"),
                essentiel=(
                    "On installe sur le second serveur le récepteur du coffre, en mode "
                    "**ajout seulement** : il accepte de nouvelles versions et refuse "
                    "toute suppression venant du serveur principal."
                ),
                explication=(
                    "Le récepteur est `rest-server`, le serveur officiel de restic, dans "
                    "un conteneur. Il n'écoute que sur `127.0.0.1` : personne ne le joint "
                    "depuis le réseau, seul le tunnel du serveur principal y arrive.\n\n"
                    "**Ce que fait cette étape :**\n\n"
                    "1. crée le dossier du coffre (lisible par root seul) et y écrit le "
                    "`compose.yaml` du récepteur ;\n"
                    "2. tire au sort le mot de passe du récepteur et l'écrit, par "
                    "l'entrée standard, dans son fichier de comptes ;\n"
                    "3. démarre le récepteur ;\n"
                    "4. range ce même mot de passe sur le serveur principal, dans le "
                    "dossier du coffre (lisible par votre seul compte).\n\n"
                    "Rejouer l'étape tire un nouveau mot de passe et met les deux "
                    "serveurs à jour : sans risque pour les versions déjà reçues. Pour "
                    "seulement changer de version, sans toucher au mot de passe, passez "
                    "plutôt par la carte « Versions du coffre » de la page « Coffre reçu »."
                ),
                aller_plus_loin=(
                    "Si le dossier du coffre est sur un disque qui n'est pas monté au "
                    "démarrage, le récepteur écrirait sur le disque système à la place. "
                    "Vérifiez que ce disque est déclaré au démarrage (page Stockage)."
                ),
                aide_echec=(
                    "Vérifiez que le second serveur est connecté (onglet « Second "
                    "serveur »), que Docker y tourne et que le mot de passe `sudo` est "
                    "correct. Le premier passage télécharge l'image du récepteur : il "
                    "faut un accès à Internet."
                ),
                bilan="Le récepteur est en marche sur le second serveur, en mode ajout seulement.",
                check=ci.build_recepteur_en_place_cmd(ci.DOSSIER_SECOND_DEFAUT),
                # Rejouée après l'action : l'étape ne réussit que si le serveur
                # montre le résultat (02/01/2027).
                verification=ci.build_recepteur_en_place_cmd(ci.DOSSIER_SECOND_DEFAUT),
            ),
            Etape(
                etape_id="compte_tunnel",
                titre="Créer le compte du tunnel",
                section="Le second serveur",
                cible="distant",
                type="speciale",
                action_id="installer_compte_coffre",
                requiert=("cle_tunnel", "recepteur"),
                essentiel=(
                    f"On crée sur le second serveur un compte `{cr.UTILISATEUR_TUNNEL}` "
                    "dont la clé n'ouvre **que** le tunnel vers le récepteur : ni session, "
                    "ni commande, ni autre port."
                ),
                explication=(
                    "**Ce que fait cette étape :**\n\n"
                    "1. lit la partie publique de la clé du tunnel sur le serveur principal ;\n"
                    f"2. crée le compte `{cr.UTILISATEUR_TUNNEL}` sur le second serveur, "
                    "sans mot de passe ni shell ;\n"
                    "3. n'autorise sa clé qu'à rediriger vers le récepteur "
                    f"(`permitopen=\"127.0.0.1:{cr.PORT_REST}\"`) ;\n"
                    "4. lit l'identité SSH du second serveur par la connexion de "
                    "l'application et la mémorise sur le serveur principal : une machine "
                    "qui se ferait passer pour le second serveur serait refusée.\n\n"
                    "Ce compte est **distinct** de celui de la copie rsync, qui réécrit "
                    "ses propres clés à chaque passage : les deux systèmes ne se gênent pas.\n\n"
                    "Après une réinstallation du second serveur, rejouez simplement cette étape."
                ),
                aide_echec=(
                    "Si votre configuration SSH limite les comptes autorisés "
                    f"(`AllowUsers`), ajoutez-y `{cr.UTILISATEUR_TUNNEL}`. Si elle "
                    "interdit les redirections (`AllowTcpForwarding no`), le tunnel ne "
                    "pourra pas s'ouvrir."
                ),
                bilan="Le compte du tunnel est prêt et l'identité du second serveur est mémorisée.",
                check=f"id -u {cr.UTILISATEUR_TUNNEL} >/dev/null 2>&1",
                # Rejouée après l'action : l'étape ne réussit que si le serveur
                # montre le résultat (02/01/2027).
                verification=f"id -u {cr.UTILISATEUR_TUNNEL} >/dev/null 2>&1",
            ),
            # ══ 3. Serveur principal ══════════════════════════════════════
            Etape(
                etape_id="restic",
                titre="Installer restic sur le serveur principal",
                section="Le serveur principal",
                cible="primaire",
                requiert=("outils_principal", "cle_tunnel"),
                essentiel=(
                    f"On installe restic {cr.VERSION_RESTIC} sur le serveur principal, "
                    "dans le dossier du coffre, après avoir vérifié son empreinte."
                ),
                explication=(
                    "restic sert sous deux formes :\n\n"
                    "- **son conteneur officiel**, qui lit les dossiers des applications "
                    "à travers leurs conteneurs, en lecture seule ;\n"
                    "- **son programme**, rangé dans le dossier du coffre, qui envoie les "
                    "bases de données en flux, sans fichier intermédiaire.\n\n"
                    "Le programme est téléchargé depuis la page officielle de restic, puis "
                    "comparé à l'empreinte SHA-256 publiée avec la version : un fichier "
                    "abîmé ou remplacé est refusé. La version est fixée : une mise à jour "
                    "se fera volontairement, jamais toute seule, depuis la carte « Version "
                    "de restic » de la page « Coffre hors-site »."
                ),
                aide_echec=(
                    "Le serveur principal doit pouvoir joindre github.com. Un message "
                    "« Processeur non pris en charge » indique une machine qui n'est ni "
                    "x86_64 ni ARM."
                ),
                bilan=f"restic {cr.VERSION_RESTIC} est installé et vérifié.",
                check=ci.build_binaire_en_place_cmd(),
                commandes=(
                    Commande(
                        ci.build_installer_binaire_cmd(),
                        timeout=600,
                        legende="Télécharge le programme restic, vérifie son empreinte et le range dans le dossier du coffre.",
                        lisible=ci.script_installer_binaire(),
                    ),
                    Commande(
                        f"docker pull {cr.IMAGE_RESTIC}",
                        timeout=600,
                        legende="Télécharge le conteneur officiel de restic, à la même version.",
                    ),
                ),
                verification=ci.build_binaire_en_place_cmd(),
            ),
            Etape(
                etape_id="depot",
                titre="Créer le dépôt chiffré",
                section="Le serveur principal",
                cible="primaire",
                type="speciale",
                action_id="creer_depot_coffre",
                requiert=("restic", "compte_tunnel"),
                essentiel=(
                    "On crée le coffre chiffré sur le second serveur. Son mot de passe est "
                    "tiré au sort et **vous sera montré une fois : rangez-le hors des deux "
                    "serveurs.** Sans lui, les versions sont illisibles."
                ),
                explication=(
                    "**Ce que fait cette étape :**\n\n"
                    "1. tire au sort le mot de passe du coffre (ou garde celui qui existe "
                    "déjà : il n'est jamais remplacé) ;\n"
                    "2. le range sur le serveur principal (lisible par votre seul compte) "
                    "et sur le second serveur (root seul), qui en a besoin pour faire le "
                    "ménage dans les anciennes versions ;\n"
                    "3. crée le coffre à travers le tunnel ;\n"
                    "4. vous montre le mot de passe, avec une case « Je l'ai rangé en lieu "
                    "sûr ». L'étape ne se termine qu'une fois la case cochée.\n\n"
                    "Si le coffre à secrets de l'application est ouvert, une copie y est "
                    "aussi gardée.\n\n"
                    "**Serveur principal reconstruit ?** Si un coffre existe déjà sur le "
                    "second serveur, rien n'est créé : l'étape vous demande le mot de passe "
                    "que vous aviez rangé, vérifie qu'il ouvre le coffre, puis le remet sur "
                    "le serveur principal. Les anciennes versions redeviennent lisibles. "
                    "Elle propose aussi de remettre la liste de vos applications, gardée "
                    "dans le coffre."
                ),
                aide_echec=(
                    "Si le tunnel ne s'ouvre pas, vérifiez l'adresse et le port choisis, "
                    "puis rejouez « Créer le compte du tunnel ». Si vous avez fermé la "
                    "fenêtre du mot de passe, rejouez simplement cette étape : le même "
                    "mot de passe vous sera remontré."
                ),
                bilan="Le coffre chiffré est créé et son mot de passe est rangé en lieu sûr.",
                check=ci.build_depot_en_place_cmd(),
                # Rejouée après l'action : l'étape ne réussit que si le serveur
                # montre le résultat (02/01/2027).
                verification=ci.build_depot_en_place_cmd(),
            ),
            Etape(
                etape_id="tester",
                titre="Tester le coffre",
                section="Le serveur principal",
                cible="primaire",
                type="speciale",
                action_id="tester_coffre",
                # Écrit sur le serveur, sans fenêtre (pas de risque d'accès) : l'aperçu
                # des commandes se lit dans « Ce que l'appli va faire » (apercu_speciales).
                requiert=("depot",),
                essentiel=(
                    "On envoie une petite version d'essai, on la relit, puis on essaie de "
                    "l'effacer depuis le serveur principal : le second serveur **doit "
                    "refuser**."
                ),
                explication=(
                    "Ce test vérifie toute la chaîne : tunnel, récepteur, mot de passe du "
                    "coffre, et surtout la protection « ajout seulement ». Si la "
                    "suppression était acceptée, l'étape le signale en échec.\n\n"
                    "La version d'essai reste au coffre comme les autres, puis le "
                    "nettoyage la retire avec le temps. Évitez de rejouer ce test des "
                    "dizaines de fois le même jour : une rafale de versions passe pour "
                    "suspecte et suspend le nettoyage."
                ),
                aide_echec="Le message ci-dessus indique l'étape à rejouer.",
                bilan="Le coffre fonctionne et le second serveur refuse toute suppression venant du principal.",
            ),
            # ══ 4. Automatisation ═════════════════════════════════════════
            Etape(
                etape_id="nettoyage",
                titre="Installer le nettoyage sur le second serveur",
                section="Automatiser",
                cible="distant",
                type="speciale",
                action_id="installer_nettoyage_coffre",
                requiert=("depot",),
                essentiel=(
                    "On programme sur le second serveur, chaque jour, le ménage dans les "
                    "anciennes versions et, le dimanche, un contrôle d'intégrité du coffre."
                ),
                explication=(
                    "Le serveur principal ne peut rien effacer : c'est le second serveur "
                    "qui fait lui-même le ménage, directement sur ses fichiers.\n\n"
                    "Par défaut, il garde **une version par jour pendant 7 jours, une par "
                    "semaine pendant 4 semaines et une par mois pendant 6 mois**. Les "
                    "durées sont comptées en jours : de fausses versions ajoutées par un "
                    "serveur principal piraté ne peuvent pas pousser les bonnes dehors.\n\n"
                    "Avant chaque nettoyage, la liste des versions est examinée. Une "
                    "version datée dans le futur, ou une rafale de versions en un jour, "
                    "**suspend le nettoyage** : rien n'est effacé, et la page du coffre "
                    "vous prévient.\n\n"
                    "Le dimanche, le coffre est contrôlé ; le premier dimanche du mois, "
                    "5 % des données sont aussi relues."
                ),
                aide_echec=(
                    "Le message ci-dessus indique l'étape à rejouer (mot de passe du "
                    "coffre absent, ou jq manquant)."
                ),
                bilan="Le nettoyage et le contrôle du coffre sont programmés sur le second serveur.",
                check=f"test -f {cs.FICHIER_CRON_NETTOYAGE}",
                # Rejouée après l'action : l'étape ne réussit que si le serveur
                # montre le résultat (02/01/2027).
                verification=f"test -f {cs.FICHIER_CRON_NETTOYAGE}",
            ),
            Etape(
                etape_id="envoi",
                titre="Installer l'envoi de nuit",
                section="Automatiser",
                cible="primaire",
                type="speciale",
                action_id="installer_envoi_coffre",
                requiert=("tester",),
                essentiel=(
                    "On installe sur le serveur principal l'envoi automatique, chaque nuit "
                    "à 4h30, de ce que vous aurez choisi d'envoyer au coffre."
                ),
                explication=(
                    "Chaque nuit, pour chaque élément choisi, l'envoi :\n\n"
                    "1. met Nextcloud en maintenance, ou arrête l'application si elle doit "
                    "l'être pour une copie cohérente ;\n"
                    "2. envoie ses dossiers et ses bases de données ;\n"
                    "3. la remet en service, **même si l'envoi échoue**.\n\n"
                    "L'heure est décalée de la sauvegarde habituelle, qui garde sa propre "
                    "planification. Le choix des éléments à envoyer se fait depuis la page "
                    "**« Coffre hors-site »**, qui apparaît une fois le coffre en place ; "
                    "chaque changement y réinstalle l'envoi."
                ),
                aide_echec=(
                    "Si la lecture de la crontab échoue, rien n'est changé : vos autres "
                    "tâches planifiées sont intactes. Relancez l'étape."
                ),
                bilan=(
                    "L'envoi de nuit est installé. Choisissez maintenant ce qu'il envoie "
                    "depuis la page « Coffre hors-site »."
                ),
                check=ci.build_envoi_en_place_cmd(),
                # Rejouée après l'action : l'étape ne réussit que si le serveur
                # montre le résultat (02/01/2027).
                verification=ci.build_envoi_en_place_cmd(),
            ),
            Etape(
                etape_id="kuma",
                titre="Brancher l'alerte Uptime Kuma (facultatif)",
                section="Automatiser",
                cible="primaire",
                type="speciale",
                action_id="brancher_kuma_coffre",
                # Écrit sur le serveur, sans fenêtre (pas de risque d'accès) : l'aperçu
                # des commandes se lit dans « Ce que l'appli va faire » (apercu_speciales).
                optionnelle=True,
                requiert=("envoi",),
                essentiel=(
                    "Si vous utilisez Uptime Kuma, chaque envoi de nuit peut le prévenir : "
                    "un envoi en échec, ou pas d'envoi du tout, vous alerte."
                ),
                explication=(
                    "Dans Uptime Kuma, créez un moniteur de type **Push** nommé par exemple "
                    "« Coffre hors-site », avec un intervalle de 25 heures. Copiez l'adresse "
                    "qu'il vous donne, puis lancez cette étape et collez-la.\n\n"
                    "Cette alerte est à part de celle de la sauvegarde habituelle. Voir "
                    "aussi la fiche [Uptime Kuma](fiche:usage_uptime_kuma)."
                ),
                bilan="L'alerte du coffre est branchée sur Uptime Kuma.",
                check=f"grep -q '\"url_kuma\": \"http' {_DOSSIER}/{ci.FICHIER_REGLAGES}",
                # Rejouée après l'action : l'étape ne réussit que si le serveur
                # montre le résultat (02/01/2027).
                verification=f"grep -q '\"url_kuma\": \"http' {_DOSSIER}/{ci.FICHIER_REGLAGES}",
            ),
        ),
    )


# ── FAKE À ÉTAT ────────────────────────────────────────────────────────────
# Les étapes `speciale` posent leur marqueur directement dans leur action
# (`modules/coffre_parcours.py`, MARQUEURS_FAKE) ; leurs checks les lisent ici.
FAKE_ETAT = [
    (r"apt-get install -y curl bzip2 util-linux openssh-client", "coffre_outils_principal_ok"),
    (r"apt-get install -y jq$", "coffre_outils_second_ok"),
    (r"-C coffre-hors-site -f ~/\.coffre-hors-site/id_tunnel", "coffre_cle_ok"),
    (r"^docker pull restic/restic:", "coffre_restic_ok"),
]

FAKE_CHECKS = [
    (r"^command -v curl >/dev/null && command -v bzip2", "coffre_outils_principal_ok"),
    (r"^command -v jq >/dev/null && command -v docker", "coffre_outils_second_ok"),
    (r"^test -s ~/\.coffre-hors-site/reglages\.json$", "coffre_reglages_ok"),
    (r"^test -f ~/\.coffre-hors-site/id_tunnel(\.pub)?$", "coffre_cle_ok"),
    (r"^docker ps --filter 'name=\^gs-coffre-rest-server\$'", "coffre_recepteur_ok"),
    (r"^id -u resticdrop", "coffre_compte_ok"),
    (r"/\.coffre-hors-site/bin/restic'? version", "coffre_restic_ok"),
    (r"/\.coffre-hors-site/mdp-recopie'?\s*\]$", "coffre_depot_ok"),
    (r"^test -f /etc/cron\.d/gestionnaire-serveur-coffre$", "coffre_nettoyage_ok"),
    (r"envoi-nuit\.sh'? \] && crontab -l", "coffre_envoi_ok"),
    (r"^grep -q '\"url_kuma\": \"http'", "coffre_kuma_ok"),
]
