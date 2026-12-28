"""parcours/usage_dockge.py — fiche d'usage « Modifier une stack sans tout casser » (brique 25).

Dockge est installé par le parcours 14. Fiche entièrement manuelle, en quatre
temps : le modèle mental (le `compose.yaml` décrit, Docker exécute), l'anatomie du
compose, la page Compose et ses gestes (dont ce que fait vraiment « Update »), puis
les opérations à risque — la différence cruciale entre `down` et `down -v`, le
retrait complet d'une application (brique 65), et la règle d'or de la sauvegarde
préalable.

Brique 65 : `retirer_une_stack` est la seule étape qui parle de ce que Dockge
NE fait PAS. C'est volontairement une checklist et non un geste automatisé —
l'appli ne peut pas la jouer à votre place (`rm -r` et `down -v` lui sont
interdits hors du test de restauration, voir CLAUDE.md), et la liste des
traces à nettoyer EST la leçon.
"""
from __future__ import annotations

from core.parcours import BlocAColler, Etape, Parcours


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="usage_dockge",
        titre="Utilisation de Dockge",
        categorie="usage",
        description=(
            "### Comprendre et modifier une stack Docker\n\n"
            "[Dockge](lexique:dockge) est une interface de gestion de projets "
            "[Docker Compose](lexique:compose). Cette fiche explique le rôle du "
            "fichier `compose.yaml`, la différence entre "
            "[conteneurs](lexique:conteneur) et données persistantes, et les "
            "opérations qui peuvent modifier ou **supprimer** une stack — sans se "
            "tromper de geste."
        ),
        etapes=(
            # ══ 1. Le modèle mental ════════════════════════════════════════
            Etape(
                etape_id="modele_mental_dockge",
                titre="Comprendre ce que gère Dockge",
                type="manuelle",
                section="Comprendre Dockge",
                essentiel=(
                    "Dockge gère des **stacks [Docker Compose](lexique:compose)** : le "
                    "fichier `compose.yaml` décrit les services à créer, et les "
                    "[conteneurs](lexique:conteneur) sont générés à partir de cette "
                    "définition."
                ),
                explication=(
                    "Une stack Dockge correspond à un projet Docker Compose. Le "
                    "fichier `compose.yaml` contient l'**état souhaité** : les "
                    "[images](lexique:image) utilisées, les ports, les variables "
                    "d'environnement, les réseaux, et les [volumes](lexique:volume) "
                    "qui conservent les données.\n\n"
                    "Quand Dockge applique une modification, il ne bricole pas un "
                    "conteneur existant : il demande à Docker de **recréer** "
                    "l'environnement pour qu'il corresponde au fichier. Le conteneur "
                    "est donc une instance jetable ; la configuration vit dans le "
                    "compose, et les données importantes dans les volumes.\n\n"
                    "Cette distinction est toute la fiche : on peut détruire et "
                    "recréer un conteneur sans risque **tant que les données sont dans "
                    "un volume**, et c'est là que se cachent les seuls vrais dangers."
                ),
                aide_echec=(
                    "Si un comportement semble incompréhensible, commencez par "
                    "regarder le `compose.yaml`. Dans Docker Compose, le fichier "
                    "décrit la réalité attendue ; le conteneur n'en est que la "
                    "conséquence."
                ),
                bilan=(
                    "Le bon réflexe est posé : **le compose décrit, Docker exécute, "
                    "les données vivent dans les volumes.** Tout le reste en découle."
                ),
            ),
            # ══ 2. Anatomie du compose ═════════════════════════════════════
            Etape(
                etape_id="anatomie_compose",
                titre="Ce que contient un compose.yaml",
                type="manuelle",
                section="Le fichier compose.yaml",
                essentiel=(
                    "Un `compose.yaml` décrit toute la stack : quels "
                    "[conteneurs](lexique:conteneur) créer, avec quelle "
                    "[image](lexique:image), quels ports, quelles variables et quels "
                    "[volumes](lexique:volume) pour les données."
                ),
                explication=(
                    "Un fichier Compose s'organise autour de quelques clés. Les "
                    "connaître suffit à relire n'importe quelle stack :\n\n"
                    "- **`services`** : la liste des conteneurs à créer. Chaque service "
                    "est généralement un composant (une application web, une base "
                    "PostgreSQL, un cache Redis…).\n"
                    "- **`image`** : l'[image](lexique:image) Docker utilisée. "
                    "`postgres:17` signifie « PostgreSQL, version 17 ».\n"
                    "- **`ports`** : les ports publiés sur le serveur. `8080:80` "
                    "envoie le port 8080 **de l'hôte** vers le port 80 **du "
                    "conteneur**. (C'est cette ligne qu'on retire quand un service "
                    "passe derrière NPM — voir la fiche NPM.)\n"
                    "- **`environment`** : les variables passées au conteneur "
                    "(identifiants, options). Ces valeurs sont souvent **sensibles**.\n"
                    "- **`volumes`** : où sont rangées les **données persistantes** — "
                    "bases, fichiers utilisateurs, configurations. C'est le contenu "
                    "précieux.\n"
                    "- **`networks`** : les réseaux Docker par lesquels les services "
                    "se parlent (c'est ce réseau partagé qui permet à NPM de joindre "
                    "un conteneur par son nom)."
                ),
                aide_echec=(
                    "En cas de doute, comparez votre modification à la version "
                    "précédente du fichier. Les erreurs les plus fréquentes : une "
                    "**indentation** de travers, un **nom de volume** changé (les "
                    "données semblent « disparues » alors qu'elles sont juste dans "
                    "l'ancien volume), ou une variable d'environnement oubliée."
                ),
                bilan=(
                    "Vous savez lire un compose : `services`, `image`, `ports`, "
                    "`environment`, `volumes`, `networks`. C'est la carte à garder en "
                    "tête avant toute modification."
                ),
            ),
            # ══ 3. La page Compose et ses gestes ═══════════════════════════
            Etape(
                etape_id="page_compose_dockge",
                titre="La page Compose : éditer, enregistrer, déployer",
                type="manuelle",
                section="Le fichier compose.yaml",
                essentiel=(
                    "La page Compose montre le `compose.yaml` et permet d'agir dessus. "
                    "Le point clé : **enregistrer** ne touche pas encore Docker ; "
                    "c'est **déployer** qui applique réellement."
                ),
                explication=(
                    "La page Compose est le centre de gestion d'une stack. Ses gestes, "
                    "du plus anodin au plus engageant :\n\n"
                    "- **Save** enregistre vos changements dans le fichier. À ce "
                    "stade, **Docker n'a rien vu** : seule la définition a changé, les "
                    "conteneurs tournent encore comme avant.\n"
                    "- **Deploy / Update** applique le fichier enregistré. Dockge "
                    "demande alors à Docker Compose de télécharger les images "
                    "nécessaires (`pull`) puis de créer / recréer les conteneurs "
                    "(`up`) pour coller à la nouvelle définition.\n"
                    "- **Restart** redémarre les conteneurs sans changer leur "
                    "configuration (utile après un blocage).\n"
                    "- **Stop** arrête les conteneurs ; les [volumes](lexique:volume) "
                    "et leurs données restent intacts.\n\n"
                    "Le geste qui engage, c'est donc **Deploy/Update** : un conteneur "
                    "existant peut y être supprimé puis remplacé. Ce n'est "
                    "normalement pas un problème (les données sont dans les volumes) — "
                    "**mais** une mise à jour d'application peut déclencher une "
                    "**migration interne** des données (base SQL, application web) : "
                    "revenir en arrière à l'ancienne image n'est alors pas toujours "
                    "possible. D'où la règle de sauvegarde, plus loin."
                ),
                aide_echec=(
                    "Au moment du **Deploy**, Dockge affiche la **sortie en direct** "
                    "de Docker Compose (téléchargement des images, création des "
                    "conteneurs) : c'est **là** qu'un message d'erreur apparaît, "
                    "lisez-le en premier — il pointe presque toujours la cause. "
                    "Ensuite, si la stack ne fonctionne plus, comparez le compose "
                    "actuel à la dernière version qui marchait. Une erreur dans "
                    "l'éditeur ne devient réelle qu'une fois **déployée** : tant que "
                    "vous n'avez pas cliqué Deploy, Docker tourne encore sur "
                    "l'ancienne définition."
                ),
                bilan=(
                    "Vous distinguez les quatre gestes : **Save** (définition seule), "
                    "**Deploy/Update** (applique, peut recréer les conteneurs), "
                    "**Restart**, **Stop**. C'est « Deploy » qui engage."
                ),
            ),
            # ══ 4. Modifier prudemment ═════════════════════════════════════

            # ══ 4. Modifier prudemment ═════════════════════════════════════
            Etape(
                etape_id="editer_sans_casser",
                titre="Mettre a jour une version épinglée",
                type="manuelle",
                section="Modifier prudemment",
                essentiel=(
                    "Avant de déployer, vérifiez ce qui va changer. Pour une mise à "
                    "jour d'image, contrôlez la version cible, les notes de version "
                    "et les éventuelles migrations, puis modifiez le **tag**, "
                    "enregistrez et déployez."
                ),
                explication=(
                    "Les changements courants sont simples : une nouvelle version "
                    "d'[image](lexique:image), une variable d'environnement, un port, "
                    "un [volume](lexique:volume). Mais une modification simple à "
                    "écrire n'est pas forcément une modification sans conséquence.\n\n"

                    "### Avant de modifier\n\n"
                    "Pour une **mise à jour d'image**, commencez par vérifier :\n\n"
                    "1. **La version cible existe.** Consultez la documentation ou "
                    "le registre de l'application pour identifier le tag exact à "
                    "utiliser.\n"
                    "2. **Les notes de version.** Recherchez les changements "
                    "importants, les incompatibilités, les changements de "
                    "configuration et les prérequis. Une mise à jour majeure peut "
                    "nécessiter une procédure particulière.\n"
                    "3. **Les migrations de données.** Certaines applications "
                    "modifient leur base de données ou leur format de stockage au "
                    "premier démarrage. Une sauvegarde est alors indispensable "
                    "avant le déploiement, et le retour à l'ancienne version peut "
                    "ne plus être possible.\n"
                    "4. **La sauvegarde.** Vérifiez qu'une sauvegarde récente et "
                    "exploitable existe avant une mise à jour importante.\n"
                    "5. **La configuration actuelle.** Vérifiez que vous ne "
                    "modifiez pas accidentellement un `volume`, un réseau, une "
                    "variable ou un port en même temps que l'image. Une mise à "
                    "jour doit rester aussi ciblée que possible.\n\n"
                    " "
                    "### Mettre à jour une image à tag fixe\n\n"
                    "Une image dont le tag est fixe ne change pas de version toute "
                    "seule. Par exemple, avec `postgres:17`, la stack continuera "
                    "à utiliser `postgres:17` tant que vous ne modifiez pas le "
                    "compose.\n\n"
                    "La mise à jour consiste donc à **changer explicitement le "
                    "tag**. Par exemple :\n\n"
                    "`postgres:17` → `postgres:18`\n\n"
                    "Dans Dockge :\n\n"
                    "1. modifiez le tag dans `compose.yaml` ;\n"
                    "2. cliquez sur **Save** ;\n"
                    "3. relisez la modification et vérifiez que seul le changement "
                    "prévu a été effectué ;\n"
                    "4. cliquez sur **Deploy / Update** ;\n"
                    "5. surveillez la sortie de Docker Compose et vérifiez ensuite "
                    "que l'application fonctionne correctement.\n\n"
                     
                    "Lors du déploiement, Docker récupère l'image correspondant au "
                    "nouveau tag si elle n'est pas déjà disponible localement, puis "
                    "Compose recrée le conteneur concerné avec cette image. Les "
                    "[volumes](lexique:volume) ne sont normalement pas supprimés : "
                    "les données restent donc disponibles au nouveau conteneur.\n\n"
                     
                    "### Pourquoi ne pas utiliser `latest` ?\n\n"
                    "Avec `latest`, le contenu associé au tag peut changer sans que "
                    "le fichier `compose.yaml` change. Un simple redéploiement peut "
                    "alors introduire une nouvelle version sans modification "
                    "visible dans la configuration.\n\n"
                    "Avec un **tag fixe**, le changement de version est volontaire "
                    "et visible dans le compose. On sait donc ce qui a été demandé : "
                    "`1.4.2` → `1.4.3`, par exemple. C'est particulièrement utile "
                    "pour comprendre un incident et revenir à la définition "
                    "précédente si cela reste compatible avec les migrations "
                    "effectuées.\n\n"
                     
                    "La bonne boucle est donc : **vérifier la version cible → "
                    "sauvegarder → modifier le tag → Save → relire → Deploy / "
                    "Update → vérifier le fonctionnement**.\n\n"
                    " \n\n"
                    "Pour une mise à jour majeure ou une application qui manipule "
                    "une base de données, ne considérez pas le changement de tag "
                    "comme une simple mise à jour technique : lisez toujours la "
                    "procédure de migration fournie par l'éditeur."
                ),
                aide_echec=(
                    "Si la nouvelle version ne démarre plus, commencez par lire la "
                    "sortie du **Deploy** dans Dockge. Vérifiez ensuite la "
                    "documentation de la version installée, notamment les migrations "
                    "et les changements de configuration.\n\n"
                    "Si vous devez revenir en arrière, remettez l'ancien tag dans "
                    "le `compose.yaml` puis redéployez. **Attention :** si la "
                    "nouvelle version a effectué une migration de la base de données "
                    "ou des données applicatives, l'ancienne image peut ne pas être "
                    "compatible avec ces données. C'est précisément pourquoi la "
                    "sauvegarde doit être faite avant la mise à jour."
                ),
                bilan=(
                    "Une image à tag fixe ne se met pas à jour toute seule : la "
                    "version change lorsque vous modifiez explicitement son tag. "
                    "Avant une mise à jour, vérifiez la version cible, les notes de "
                    "version, les migrations et la sauvegarde. Puis **modifiez → "
                    "Save → Deploy → vérifiez**."
                ),
            ),

            # ══ 5. La suppression : down vs down -v ════════════════════════
            Etape(
                etape_id="down_vs_down_v",
                titre="Comprendre la suppression d'une stack",
                type="manuelle",
                section="Opérations à risque",
                essentiel=(
                    "`down` supprime les [conteneurs](lexique:conteneur) mais "
                    "**conserve** les [volumes](lexique:volume). `down -v` supprime "
                    "**aussi** les volumes — donc les données."
                ),
                explication=(
                    "Docker sépare volontairement les conteneurs et les données :\n\n"
                    "- `docker compose down` : arrêt puis suppression des conteneurs "
                    "et des réseaux temporaires. Les volumes nommés, eux, **restent** "
                    "— on peut tout recréer sans rien perdre.\n\n"
                    "- `docker compose down -v` : la même chose, **plus** la "
                    "suppression des volumes associés. Les données qu'ils contenaient "
                    "**disparaissent**.\n\n"
                    "Pour une base PostgreSQL, un Nextcloud, ou tout service à données "
                    "utilisateurs, le `-v` est **potentiellement destructeur et "
                    "irréversible**. C'est la seule petite différence de frappe qui "
                    "sépare « je recrée ma stack » de « j'ai tout effacé »."
                ),
                bilan=(
                    "Vous connaissez la seule commande vraiment destructrice de "
                    "Dockge : `down -v` efface les [volumes](lexique:volume), donc les "
                    "données ; `down` seul, non. À ne jamais confondre."
                ),
            ),
            # ══ 6. Retirer une stack pour de bon ═══════════════════════════
            Etape(
                etape_id="retirer_une_stack",
                titre="Retirer une stack pour de bon",
                type="manuelle",
                section="Opérations à risque",
                essentiel=(
                    "Supprimer une stack dans Dockge retire les "
                    "[conteneurs](lexique:conteneur) et le dossier de la stack. Tout "
                    "ce qui a été configuré **autour** — accès, supervision, "
                    "sauvegarde — reste en place, parce que Dockge n'en sait rien. "
                    "Retirer une application proprement est une **checklist**, pas un "
                    "bouton."
                ),
                explication=(
                    "Apprendre en s'auto-hébergeant, c'est essayer des logiciels — donc "
                    "en retirer. Le geste lui-même est simple ; ce qui trompe, c'est "
                    "tout ce qu'il ne fait pas.\n\n"

                    "### Ce que Dockge supprime\n\n"
                    "**Delete** sur une stack lance un `docker compose down`, puis "
                    "retire le dossier de la stack — `compose.yaml` et `.env` compris. "
                    "Ce dossier était votre seule copie de la configuration : si vous "
                    "pensez réinstaller un jour, gardez-en une copie avant (ou vérifiez "
                    "que la source de sauvegarde « configuration » de cette appli l'a "
                    "déjà pris).\n\n"
                    "Ce qui **reste**, volontairement : les [volumes](lexique:volume) — "
                    "donc les données. C'est le filet de l'étape précédente, et c'est "
                    "une bonne nouvelle **à condition de le savoir** : sans geste "
                    "supplémentaire, la place n'est pas rendue.\n\n"

                    "### Ce que Dockge ne peut pas savoir\n\n"
                    "Une application, ce n'est pas seulement sa stack. Autour d'elle, "
                    "vous avez configuré des choses que Dockge n'a jamais vues :\n\n"
                    "**Sur le serveur**\n\n"
                    "- les **volumes** de la stack, qui occupent le disque tant qu'on "
                    "ne les retire pas ;\n"
                    "- l'**[image](lexique:image)** téléchargée (page Stockage, onglet "
                    "Docker : ménage des images orphelines) ;\n"
                    "- le **réseau Docker partagé** (`bdd`, réseau du proxy…) si cette "
                    "stack en était la dernière utilisatrice.\n\n"
                    "**Les accès**\n\n"
                    "- l'**hôte proxy dans NPM** et son certificat, qui continuera de "
                    "se renouveler pour un service qui n'existe plus ;\n"
                    "- la **règle du pare-feu** et, le cas échéant, la **redirection de "
                    "port sur la box**. Un port ouvert vers rien aujourd'hui est un "
                    "port ouvert vers ce qui prendra sa place demain ;\n"
                    "- l'**enregistrement DNS** ou le sous-domaine que vous aviez créé.\n\n"
                    "**Ce qui le surveillait**\n\n"
                    "- le **moniteur Uptime Kuma**, sinon il vous alertera à vie pour "
                    "un service que vous avez retiré vous-même ;\n"
                    "- la **source de sauvegarde déclarée** dans cette appli : sans "
                    "quoi la sauvegarde échoue chaque nuit sur un conteneur disparu. "
                    "L'onglet « Sauvegardes → Mes applications » la signale et propose de "
                    "retirer la déclaration ;\n"
                    "- l'entrée que vous aviez peut-être créée dans l'onglet « Mes services » de la page « App' ».\n\n"

                    "### L'ordre qui évite les mauvaises surprises\n\n"
                    "1. **Débrancher les accès d'abord** (NPM, DNS, pare-feu). Si "
                    "quelqu'un utilisait encore le service, vous le saurez maintenant, "
                    "pendant qu'il est encore là — pas après.\n"
                    "2. **Vérifier la sauvegarde**, ou en faire une : c'est le dernier "
                    "moment où les données existent encore.\n"
                    "3. **Supprimer la stack** dans Dockge, et vérifier qu'elle a bien "
                    "disparu de la liste.\n"
                    "4. **Retirer la déclaration de sauvegarde et le moniteur**, "
                    "sinon ils crieront pour rien.\n"
                    "5. **Les volumes en dernier**, et un par un : "
                    "`docker volume ls` pour les voir, `docker volume rm <nom>` pour "
                    "en retirer un que vous avez identifié. Jamais de nettoyage en "
                    "masse — ce qui est irréversible se désigne à la main.\n\n"
                    "Rien ne vous oblige à finir le jour même. Laisser les volumes "
                    "quelques semaines, le temps d'être sûr, est une décision "
                    "raisonnable : ils ne coûtent que de la place."
                ),
                blocs=(
                    BlocAColler(
                        titre="Voir ce qui reste après la suppression",
                        destination="Console de l'appli (ou une session SSH)",
                        langage="bash",
                        explication=(
                            "Trois commandes de **lecture seule** : elles ne "
                            "suppriment rien, elles montrent ce que la suppression de "
                            "la stack a laissé derrière elle."
                        ),
                        contenu=(
                            "docker volume ls\n"
                            "docker images\n"
                            "docker network ls\n"
                        ),
                    ),
                ),
                aide_echec=(
                    "Les signes d'un retrait incomplet, et où regarder :\n\n"
                    "- le domaine affiche encore une erreur de passerelle → l'hôte "
                    "proxy existe toujours dans NPM ;\n"
                    "- une alerte tombe toutes les cinq minutes → le moniteur Uptime "
                    "Kuma n'a pas été supprimé ;\n"
                    "- la sauvegarde signale une erreur chaque nuit → la source est "
                    "toujours déclarée (« Sauvegardes → Mes applications ») ;\n"
                    "- le disque n'a pas récupéré de place → c'est normal : les "
                    "volumes et l'image sont encore là."
                ),
                bilan=(
                    "Retirer une application, c'est une dizaine d'endroits, pas un "
                    "bouton. Un seul geste est irréversible — la suppression d'un "
                    "[volume](lexique:volume) — et c'est celui qu'on garde pour la "
                    "fin, nommément, une fois la sauvegarde vérifiée."
                ),
            ),
            # ══ 7. La règle d'or ═══════════════════════════════════════════
            Etape(
                etape_id="regle_d_or",
                titre="La règle avant toute modification importante",
                type="manuelle",
                section="Opérations à risque",
                essentiel=(
                    "Une modification d'infrastructure doit toujours pouvoir être "
                    "annulée : **sauvegarde vérifiée avant intervention**."
                ),
                explication=(
                    "Docker facilite énormément les changements — et donc aussi les "
                    "erreurs rapides. Une stack se recrée en quelques secondes, mais "
                    "des données supprimées ne reviennent pas par magie, malgré "
                    "l'optimisme presque religieux des administrateurs fatigués.\n\n"
                    "Avant une modification importante :\n\n"
                    "- vérifier qu'une **sauvegarde récente** existe (page "
                    "« Sauvegardes ») ;\n"
                    "- savoir quels [volumes](lexique:volume) la stack utilise ;\n"
                    "- noter la version précédente des images ;\n"
                    "- éviter les commandes destructrices sans nécessité.\n\n"
                    "La restauration doit rester une action **volontaire et "
                    "contrôlée**, jamais un réflexe de panique."
                ),
                bilan=(
                    "La règle est posée : une sauvegarde récente **vérifiée** avant "
                    "toute modification importante. C'est ce qui transforme une erreur "
                    "en simple retour en arrière."
                ),
            ),
        ),
    )


# Fiche entièrement manuelle : aucune commande serveur, donc aucune fixture.
FAKE_ETAT: list[tuple[str, str]] = []
FAKE_CHECKS: list[tuple[str, str]] = []
