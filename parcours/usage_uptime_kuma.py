"""parcours/usage_uptime_kuma.py — fiche d'usage « Surveiller ses services » (brique 25).

Uptime Kuma est installé par le parcours 14. Fiche courte (5 étapes), entièrement
manuelle : ce que l'appli a déjà posé (brique 65), créer un moniteur, régler
l'intervalle, brancher une notification, et comprendre le piège de la
surveillance depuis le serveur lui-même.
"""
from __future__ import annotations

from core.parcours import Etape, Parcours


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="usage_uptime_kuma",
        titre="Surveiller ses services avec Uptime Kuma",
        categorie="usage",
        description=(
            "### Surveiller ses services\n\n"
            "Uptime Kuma vous prévient quand un service tombe, avant que vos "
            "utilisateurs ne le remarquent. Cinq étapes pour un premier moniteur "
            "utile — et pour éviter le piège classique de l'auto-surveillance."
        ),
        etapes=(
            # ── 1 ──────────────────────────────────────────────────────────
            Etape(
                etape_id="creer_moniteur",
                titre="Créer un moniteur HTTP",
                type="manuelle",
                section="Un premier moniteur",
                essentiel=(
                    "Un moniteur **HTTP(s)** interroge régulièrement l'URL d'un "
                    "service et note s'il répond. C'est le type le plus courant."
                ),
                explication=(
                    "Dans Uptime Kuma, cliquez sur **Add New Monitor** :\n\n"
                    "- **Monitor Type** : `HTTP(s)` ;\n"
                    "- **Friendly Name** : un nom parlant (`Nextcloud`) ;\n"
                    "- **URL** : l'adresse publique du service "
                    "(`https://cloud.__DOMAINE__`).\n\n"
                    "Kuma considérera le service « en ligne » tant que l'URL répond "
                    "un code de succès. Pour un service qui expose une page de santé "
                    "dédiée, pointez-la plutôt que la page d'accueil."
                ),
                bilan=(
                    "Votre premier moniteur interroge le service : Uptime Kuma sait "
                    "désormais dire, en continu, s'il répond ou non."
                ),
            ),
            # ── 2 ──────────────────────────────────────────────────────────
            Etape(
                etape_id="intervalle",
                titre="Choisir l'intervalle",
                type="manuelle",
                section="Un premier moniteur",
                essentiel=(
                    "L'intervalle est le délai entre deux vérifications. Un bon "
                    "compromis courant : 60 secondes."
                ),
                explication=(
                    "Trop court (5 s), vous multipliez les requêtes et le risque de "
                    "fausse alerte sur un simple hoquet réseau. Trop long (10 min), "
                    "vous apprenez la panne tard.\n\n"
                    "Réglez le **Heartbeat Interval** autour de 60 secondes pour "
                    "commencer, et augmentez le nombre de tentatives avant alerte "
                    "(**Retries**) si votre lien est un peu instable : Kuma "
                    "n'alertera qu'après plusieurs échecs consécutifs, ce qui évite "
                    "le réveil pour rien."
                ),
                bilan=(
                    "L'intervalle et les tentatives sont réglés : la surveillance est "
                    "réactive sans crier au loup au premier hoquet réseau."
                ),
            ),
            # ── 3 (brique 65) ────────────────────────────────────────────
            Etape(
                etape_id="ce_que_l_appli_a_pose",
                titre="Ce que l'appli a déjà posé pour vous",
                type="manuelle",
                section="Ce que l'appli a déjà fait",
                essentiel=(
                    "Si vous arrivez ici depuis le parcours d'installation : "
                    "l'étape « Générer les moniteurs de base » a déjà créé un "
                    "moniteur par application installée, plus un battement de "
                    "cœur pour la sauvegarde automatique. Ouvrez Kuma — ils y "
                    "sont déjà."
                ),
                explication=(
                    "## Ce qu'AutoKuma a fait, et pourquoi\n\n"
                    "L'appli déploie [AutoKuma](https://github.com/BigBoot/"
                    "AutoKuma) en mode **lecture de fichiers uniquement** : il "
                    "n'a JAMAIS accès au socket Docker, et il ne touche jamais "
                    "un moniteur créé à la main dans Kuma — ceux qu'il pose "
                    "portent une étiquette `autokuma` qui les distingue "
                    "immédiatement des vôtres.\n\n"
                    "Un moniteur **HTTP** par application qui publie un port, "
                    "ciblant l'INTÉRIEUR du réseau du serveur — jamais votre "
                    "nom de domaine public. C'est voulu : Kuma tourne sur le "
                    "serveur lui-même, et une box grand public ne sait "
                    "généralement pas renvoyer vers l'intérieur du réseau une "
                    "requête adressée à sa propre adresse publique (le même "
                    "problème que la fiche [Publier un service avec "
                    "NPM](fiche:usage_npm) explique). Un moniteur sur "
                    "l'adresse publique afficherait donc vos services « en "
                    "panne » alors qu'ils vont très bien.\n\n"
                    "Un moniteur **Push** (battement de cœur) pour la "
                    "sauvegarde automatique, si elle est configurée (page "
                    "**Sauvegardes → Automatisation & rotation**) : c'est le "
                    "SERVEUR qui prévient Kuma après chaque sauvegarde — "
                    "réussie ou non — et l'absence de signal alerte aussi, si "
                    "le script ne tourne plus du tout.\n\n"
                    "## Ce qui reste À VOUS\n\n"
                    "Un moniteur sans notification est muet : rien de tout "
                    "cela ne vous préviendra sans l'étape suivante. Et une "
                    "application qui ne publie aucun port — listmonk, "
                    "volontairement caché derrière NPM — n'a pas de moniteur "
                    "automatique ; ajoutez-le vous-même si vous le souhaitez, "
                    "avec les étapes ci-dessus."
                ),
                aide_echec=(
                    "Aucun moniteur visible ? L'étape « Générer les moniteurs "
                    "de base » n'a peut-être pas encore été jouée (parcours "
                    "« Docker + applis », toute fin), ou AutoKuma n'a pas "
                    "encore ses identifiants — voir l'étape « Donner à "
                    "AutoKuma le compte Kuma » du même parcours."
                ),
                bilan=(
                    "Vous savez ce que l'appli a déjà posé, et pourquoi ces "
                    "moniteurs visent l'intérieur du réseau plutôt que votre "
                    "adresse publique. Reste à les rendre utiles : une "
                    "notification."
                ),
            ),
            # ── 4 ──────────────────────────────────────────────────────────
            Etape(
                etape_id="notification",
                titre="Brancher une notification",
                type="manuelle",
                section="Être prévenu",
                essentiel=(
                    "Un moniteur ne sert que s'il vous **prévient**. Reliez-le à une "
                    "notification : e-mail, ou une application comme ntfy sur le "
                    "téléphone."
                ),
                explication=(
                    "Dans **Settings → Notifications → Setup Notification**, "
                    "choisissez un type. Deux options simples :\n\n"
                    "- **Email (SMTP)** : renseignez le serveur d'envoi de votre "
                    "fournisseur ;\n"
                    "- **ntfy** : une notification poussée sur le téléphone. "
                    "Installez-le chez vous depuis le [catalogue de "
                    "logiciels](fiche:catalogue) : sa fiche donne les réglages à "
                    "saisir ici. Le service public ntfy.sh marche aussi, sans "
                    "compte, mais n'importe qui peut y lire un sujet dont il "
                    "devine le nom.\n\n"
                    "Testez la notification avec le bouton dédié, puis **associez-la "
                    "au moniteur** (elle ne s'applique pas toute seule). Sans ce "
                    "lien, Kuma verra la panne mais restera muet."
                ),
                aide_echec=(
                    "Pas de notification reçue ? Vérifiez qu'elle est bien **cochée "
                    "sur le moniteur** (et pas seulement créée dans les réglages), et "
                    "relancez le test d'envoi."
                ),
                bilan=(
                    "Le moniteur est relié à une notification testée : une panne vous "
                    "parviendra vraiment, au lieu de rester affichée sur un écran que "
                    "personne ne regarde."
                ),
            ),
            # ── 5 ──────────────────────────────────────────────────────────
            Etape(
                etape_id="piege_auto_surveillance",
                titre="Le piège : ne pas surveiller depuis soi-même",
                type="manuelle",
                section="Le piège à connaître",
                essentiel=(
                    "Uptime Kuma tourne **sur votre serveur**. Si le serveur tombe, "
                    "Kuma tombe avec lui et ne peut prévenir personne. C'est le piège "
                    "à connaître."
                ),
                explication=(
                    "Kuma détecte parfaitement la panne d'**un service** (un "
                    "conteneur planté, un [certificat](lexique:certificat) expiré). "
                    "Mais il ne peut pas signaler la panne de **la machine qui "
                    "l'héberge** : plus de courant, plus de réseau, et l'alerte ne "
                    "part jamais.\n\n"
                    "Deux réponses complémentaires :\n\n"
                    "1. un **moniteur externe** (un second Kuma ailleurs, ou un "
                    "service en ligne gratuit) qui surveille votre serveur de "
                    "l'extérieur ;\n"
                    "2. un **heartbeat** (*Push Monitor*) : c'est le serveur qui "
                    "signale « je suis vivant » à intervalle régulier ; l'absence de "
                    "signal déclenche l'alerte. L'inverse de la surveillance "
                    "habituelle, et exactement ce qu'il faut ici."
                ),
                bilan=(
                    "Vous connaissez la limite de l'outil : Kuma seul ne signale pas "
                    "la chute de son propre serveur. Un moniteur externe ou un "
                    "heartbeat comble ce trou — la surveillance ne ment plus par "
                    "omission."
                ),
            ),
        ),
    )


# Fiche entièrement manuelle : aucune commande serveur, donc aucune fixture.
FAKE_ETAT: list[tuple[str, str]] = []
FAKE_CHECKS: list[tuple[str, str]] = []
