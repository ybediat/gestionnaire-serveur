"""parcours/usage_nextcloud.py — fiche d'usage « Premiers pas dans Nextcloud » (brique 25).

Nextcloud est installé par le parcours 14 ; cette fiche couvre les tout premiers
gestes une fois l'interface web ouverte, et surtout l'erreur n°1 après le passage
derrière NPM : les `trusted_domains`. Entièrement manuelle.
"""
from __future__ import annotations

from core.parcours import Etape, Parcours


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="usage_nextcloud",
        titre="Premiers pas dans Nextcloud",
        categorie="usage",
        description=(
            "### Premiers pas dans Nextcloud\n\n"
            "Votre Nextcloud est installé. Cette fiche vous accompagne dans les "
            "premières étapes importantes : comprendre votre installation, créer "
            "vos comptes, utiliser la synchronisation, configurer l'accès derrière "
            "un [reverse proxy](lexique:reverse-proxy) et protéger vos données."
        ),
        etapes=(
            Etape(
                etape_id="comprendre_installation",
                titre="Comprendre votre installation",
                type="manuelle",
                section="Prise en main",
                essentiel=(
                    "Nextcloud n'est pas un simple dossier partagé : c'est une "
                    "application composée de plusieurs services Docker. "
                    "Comprendre où vivent les données évite les mauvaises manipulations."
                ),
                explication=(
                    "Votre installation repose sur plusieurs composants :\n\n"
                    "- **Nextcloud** : l'application web que vous utilisez ;\n"
                    "- **MariaDB** : la base qui conserve les informations de l'application ;\n"
                    "- **Redis** : le cache utilisé pour améliorer les performances.\n\n"
                    "Les conteneurs Docker ne contiennent pas vos données importantes. "
                    "Celles-ci sont stockées dans des [volumes](lexique:volume) "
                    "persistants.\n\n"
                    "Supprimer un conteneur ne supprime donc pas forcément vos données, "
                    "mais supprimer les volumes associés peut les détruire."
                ),
                bilan=(
                    "Vous savez que Nextcloud est une stack (application + MariaDB + "
                    "Redis) et que vos données vivent dans les volumes, pas dans les "
                    "conteneurs. C'est le socle pour ne rien manipuler à l'aveugle."
                ),
            ),
            Etape(
                etape_id="premier_lancement",
                titre="Effectuer le premier lancement de Nextcloud",
                type="manuelle",
                section="Prise en main",
                essentiel=(
                    "Au premier accès, Nextcloud lance son assistant de configuration. "
                    "Cette étape crée le compte administrateur initial et prépare "
                    "l'application pour son utilisation."
                ),
                explication=(
                    "## Une application Docker prête, mais pas encore configurée\n\n"
                    "Le conteneur Nextcloud peut être démarré correctement sans que "
                    "l'application soit encore utilisable. Comme beaucoup d'applications "
                    "web, Nextcloud possède une phase d'initialisation qui se déroule "
                    "dans le navigateur.\n\n"

                    "**Par où l'ouvrir ?** Nextcloud ne publie aucun port sur le "
                    "serveur : on l'atteint par son nom, à travers "
                    "[Nginx Proxy Manager](fiche:usage_npm). Créez d'abord son hôte "
                    "proxy (conteneur `nextcloud`, port `80`, avec certificat), puis "
                    "ouvrez **https://cloud.__DOMAINE__** (votre nom à vous).\n\n"
                    "Faites ce premier accès **par ce nom-là** : Nextcloud retient "
                    "l'adresse de sa première visite comme nom autorisé. Le compose "
                    "lui indique aussi qu'il est derrière un proxy en HTTPS "
                    "(`OVERWRITEPROTOCOL`, `TRUSTED_PROXIES`) : il fabrique ainsi des "
                    "liens en `https://`, ceux qu'attendent les applications de "
                    "synchronisation.\n\n"

                    "La base de données est déjà renseignée par le compose et son "
                    "fichier `.env` : l'assistant ne vous demande que le **nom** et le "
                    "**mot de passe** du premier compte administrateur.\n\n"

                    "## Après la création du compte\n\n"
                    "Connectez-vous à l'interface et vérifiez que la page d'accueil "
                    "Nextcloud s'affiche correctement.\n\n"
                    "Vous pourrez ensuite créer des comptes utilisateurs dédiés."
                ),
                bilan=(
                    "Nextcloud est initialisé et possède son premier compte administrateur. "
                    "L'application est maintenant prête à être personnalisée."
                ),
                aide_echec=(
                    "Si l'assistant ne s'affiche pas :\n\n"
                    "- vérifiez que les conteneurs Nextcloud, MariaDB et Redis sont démarrés ;\n"
                    "- consultez les logs de la stack dans Dockge ;\n"
                    "- erreur 502 : l'hôte proxy de NPM vise un mauvais nom ou un "
                    "mauvais port (le bon : conteneur `nextcloud`, port `80`), ou NPM "
                    "n'a pas rejoint le réseau `fichiers` ;\n"
                    "- au tout premier démarrage, l'initialisation prend quelques "
                    "minutes : patientez puis rechargez la page."
                ),
            ),
            Etape(
                etape_id="compte_admin",
                titre="Créer son compte utilisateur",
                type="manuelle",
                section="Prise en main",
                essentiel=(
                    "Le compte créé pendant l'installation possède les droits "
                    "**administrateur**. Utilisez plutôt un compte normal au quotidien."
                ),
                explication=(
                    "Un compte administrateur peut gérer toute l'installation : "
                    "utilisateurs, applications et paramètres système.\n\n"
                    "Pour limiter les risques de mauvaise manipulation, créez un "
                    "compte utilisateur classique :\n\n"
                    "1. Ouvrez le menu administrateur ;\n"
                    "2. Allez dans **Utilisateurs** ;\n"
                    "3. Créez votre compte quotidien.\n\n"
                    "Gardez le compte administrateur uniquement pour les opérations "
                    "d'administration."
                ),
                bilan=(
                    "Vous avez un compte quotidien distinct de l'administrateur : les "
                    "opérations courantes ne se font plus avec les pleins pouvoirs, et "
                    "une fausse manipulation a beaucoup moins de portée."
                ),
            ),

            Etape(
                etape_id="trusted_domains",
                titre="Autoriser un nouveau domaine",
                type="manuelle",
                section="Accès externe",
                essentiel=(
                    "Nextcloud ne répond qu'aux noms de domaine qu'il connaît. On "
                    "ajoute un nom à sa liste chaque fois qu'on lui en donne un "
                    "nouveau derrière le [reverse proxy](lexique:reverse-proxy)."
                ),
                explication=(
                    "Nextcloud utilise la liste `trusted_domains` pour éviter qu'un "
                    "site malveillant puisse utiliser votre installation avec un "
                    "nom inattendu.\n\n"
                    "Le nom de votre première visite (`cloud.__DOMAINE__`) y est "
                    "déjà. Si vous donnez **un autre nom** à Nextcloud plus tard (un "
                    "second sous-domaine, un nouveau domaine), il le refuse avec le "
                    "message « Accès par un domaine non approuvé » tant que ce nom "
                    "n'est pas ajouté à la liste.\n\n"
                    "Pour l'ajouter : page **App'** → **Applications**, choisissez "
                    "Nextcloud, puis dans son champ de commande `occ` libre : "
                    "`config:system:set trusted_domains 1 --value=nouveau.nom.fr` "
                    "(augmentez le `1` pour chaque nom supplémentaire)."
                ),
                aide_echec=(
                    "Si l'accès est refusé, vérifiez que le domaine configuré dans "
                    "Nginx Proxy Manager correspond exactement au domaine déclaré "
                    "dans Nextcloud."
                ),
                bilan=(
                    "Le nouveau nom est autorisé : Nextcloud y répond au lieu de "
                    "refuser la connexion. C'est l'erreur n°1 quand on change de nom, "
                    "réglée."
                ),
            ),

            Etape(
                etape_id="client_sync",
                titre="Synchroniser ses fichiers",
                type="manuelle",
                section="Au quotidien",
                essentiel=(
                    "Le client Nextcloud synchronise un dossier local avec votre "
                    "serveur afin de retrouver vos fichiers sur plusieurs appareils."
                ),
                explication=(
                    "Installez le client Nextcloud sur votre ordinateur ou votre "
                    "mobile.\n\n"
                    "Connectez-vous avec votre compte utilisateur et indiquez "
                    "l'adresse de votre serveur.\n\n"
                    "Le dossier choisi sera synchronisé automatiquement :\n\n"
                    "- un fichier ajouté localement est envoyé au serveur ;\n"
                    "- un fichier ajouté sur le serveur apparaît sur vos appareils.\n\n"
                    "Sur mobile, l'envoi automatique des photos est souvent la "
                    "fonction la plus utile."
                ),
                bilan=(
                    "Vos fichiers se synchronisent entre vos appareils et le serveur : "
                    "vous avez un cloud personnel, disponible partout, sans dépendre "
                    "d'un service tiers."
                ),
            ),

            Etape(
                etape_id="applications",
                titre="Choisir ses applications Nextcloud",
                type="manuelle",
                section="Au quotidien",
                essentiel=(
                    "Nextcloud peut être étendu avec des applications. Installez "
                    "uniquement celles dont vous avez réellement besoin."
                ),
                explication=(
                    "Nextcloud possède son propre catalogue d'applications :\n\n"
                    "- agenda ;\n"
                    "- contacts ;\n"
                    "- tâches ;\n"
                    "- notes ;\n"
                    "- collaboration documentaire.\n\n"
                    "Chaque application ajoute des fonctionnalités mais aussi de "
                    "la complexité. Une installation simple est généralement plus "
                    "facile à maintenir."
                ),
                bilan=(
                    "Vous n'avez activé que les applications utiles : l'installation "
                    "reste légère et facile à maintenir, sans fonctions inutiles à "
                    "surveiller."
                ),
            ),

            Etape(
                etape_id="sauvegarde",
                titre="Sauvegarder correctement Nextcloud",
                type="manuelle",
                section="Maintenance",
                essentiel=(
                    "Une sauvegarde Nextcloud doit protéger les fichiers, la base "
                    "de données et la configuration."
                ),
                explication=(
                    "Une erreur fréquente est de sauvegarder uniquement les fichiers.\n\n"
                    "Une restauration complète nécessite plusieurs éléments :\n\n"
                    "- les données utilisateurs ;\n"
                    "- la base MariaDB ;\n"
                    "- les fichiers de configuration ;\n"
                    "- le fichier `.env` contenant les paramètres de la stack.\n\n"
                    "La page **Sauvegardes** de l'application permet d'automatiser "
                    "cette protection.\n\n"
                    "Testez régulièrement une restauration : une sauvegarde jamais "
                    "restaurée reste une promesse, pas une garantie."
                ),
                bilan=(
                    "Vous savez ce qu'une sauvegarde Nextcloud doit couvrir (données "
                    "+ base MariaDB + configuration + `.env`) et qu'elle ne vaut que "
                    "testée. La page **Sauvegardes** automatise tout cela."
                ),
            ),
        ),
    )


# Fiche entièrement manuelle : aucune commande serveur, donc aucune fixture ni
# marqueur d'état. Les étapes passent au vert par « C'est fait ».
FAKE_ETAT: list[tuple[str, str]] = []
FAKE_CHECKS: list[tuple[str, str]] = []
