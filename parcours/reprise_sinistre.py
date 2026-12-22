"""parcours/reprise_sinistre.py — fiche d'usage « Reprendre après avoir perdu
son serveur » (brique 51).

Ne fait rien de nouveau techniquement : c'est une fiche d'**ordonnancement**,
presque entièrement manuelle, qui enchaîne des outils déjà écrits (assistant
Installation, page Restauration §§49/50) dans le bon ordre, au bon moment,
avec le pourquoi à chaque étape. Perdre un serveur est un moment stressant ;
improviser l'ordre des opérations dans ce moment-là l'est encore plus. Aucune
étape ne réimplémente une vérification qui vit déjà ailleurs (Santé,
Dépannage) — la fiche pointe vers le bon outil plutôt que de le dupliquer.

Ton : risques et enjeux dits une fois, factuellement, jamais répétés ni
dramatisés (même règle que les briques 28/29) — un texte qui fait peur n'est
pas un texte prudent, surtout ici.

Relecture du 08/11/2026 : vouvoiement comme dans tous les autres parcours,
renvois aux vrais titres des parcours (« 1 - Base saine », « 2 - Débuter un
serveur avec Docker »), chemin des stacks par le jeton `__STACKS_DIR__`, et
mention de l'alerte « clé d'hôte modifiée », attendue sur une machine
réinstallée.
"""
from __future__ import annotations

from core.parcours import Commande, Etape, Parcours


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="reprise_sinistre",
        titre="Reprendre après avoir perdu son serveur",
        categorie="usage",
        description=(
            "### Reprendre après un incident\n\n"
            "Panne matérielle, disque mort, mise à jour qui a mal tourné : si vous "
            "avez des sauvegardes, vos données ne sont pas perdues. Cette fiche ne "
            "fait rien de nouveau : elle donne l'**ordre** dans lequel utiliser ce "
            "que l'application sait déjà faire, pour ne pas avoir à l'improviser "
            "dans un moment stressant.\n\n"
            "Suivez les étapes dans l'ordre, une à la fois. Rien ici ne s'exécute "
            "tout seul : chaque étape vous renvoie vers la bonne page, au bon "
            "moment."
        ),
        etapes=(
            # ── Avant de commencer ─────────────────────────────────────────
            Etape(
                etape_id="respire",
                titre="Ce que vous avez encore",
                type="manuelle",
                section="Avant de commencer",
                essentiel=(
                    "On commence par un point de repère : si vos sauvegardes "
                    "existent, seule la machine est perdue, pas les données. La "
                    "suite est mécanique : reconstruire, puis restaurer, étape par "
                    "étape."
                ),
                explication=(
                    "### Pourquoi commencer par là ?\n\n"
                    "Dans un incident, ce qui manque d'abord, c'est un point de "
                    "repère. Le voici : tant que le disque de sauvegarde, ou sa "
                    "copie sur un second serveur, est intact, tout ce qu'il "
                    "contient peut revenir. Un compose, une base, un fichier : un "
                    "par un, à votre rythme.\n\n"
                    "### Ce que cette fiche ne fait pas\n\n"
                    "Elle n'installe, ne restaure et ne démarre rien à votre place. "
                    "Elle enchaîne les bonnes pages, dans le bon ordre. Chaque "
                    "action réelle reste un clic conscient, sur la page qui la fait "
                    "déjà bien."
                ),
            ),
            Etape(
                etape_id="localiser_sauvegardes",
                titre="Retrouver vos sauvegardes",
                type="manuelle",
                section="Avant de commencer",
                essentiel=(
                    "On repère où sont encore vos sauvegardes : sur le disque de "
                    "sauvegarde du serveur, ou sur le second serveur si vous en "
                    "aviez un. Sans au moins l'un des deux, il n'y a rien à "
                    "restaurer."
                ),
                explication=(
                    "### Deux endroits possibles\n\n"
                    "- **Le disque de sauvegarde du serveur.** Si la panne est "
                    "logicielle (une mise à jour, un disque système mort), il a "
                    "souvent survécu : il suffira de le rebrancher sur le serveur "
                    "reconstruit. S'il était [chiffré](lexique:luks), vérifiez que "
                    "vous avez bien sa phrase de passe.\n"
                    "- **Le second serveur**, si vous aviez fait le parcours "
                    "« Sauvegarde vers un second serveur ». Il garde une copie de "
                    "tout ce qui y a été envoyé, même si la machine principale a "
                    "disparu. Si c'est un **coffre hors-site**, il vous faut aussi "
                    "son mot de passe (64 caractères), celui que vous avez rangé "
                    "hors des deux serveurs.\n\n"
                    "Tant que vous n'avez mis la main sur aucun des deux, inutile "
                    "d'aller plus loin : la suite n'aurait rien à restaurer."
                ),
                bilan=(
                    "Vous savez où sont vos sauvegardes et vous pouvez y accéder. "
                    "Passez à la reconstruction du serveur."
                ),
            ),
            # ── Reconstruire le socle ───────────────────────────────────────
            Etape(
                etape_id="reinstaller_base",
                titre="Réinstaller un serveur de base",
                type="manuelle",
                section="Reconstruire le socle",
                essentiel=(
                    "On reconstruit le socle comme pour un serveur neuf : parcours "
                    "« 1 - Base saine », puis « 2 - Débuter un serveur avec "
                    "Docker ». Rien de propre à une reprise à ce stade."
                ),
                explication=(
                    "### Pourquoi repartir de zéro ?\n\n"
                    "Un système qui a subi une panne est rarement dans un état "
                    "qu'on veut garder comme fondation. Reconstruire proprement "
                    "prend le même temps qu'une première installation, et vous "
                    "savez exactement ce qu'il y a dedans.\n\n"
                    "### Ce que ça installe\n\n"
                    "Ubuntu, [Docker](lexique:docker), le pare-feu, la connexion "
                    "[SSH](lexique:ssh) par clé : le socle que l'application sait "
                    "piloter. Aucune de vos applications n'est encore restaurée, "
                    "c'est la suite de cette fiche.\n\n"
                    "### Une alerte attendue\n\n"
                    "À la première connexion, l'application vous prévient que la "
                    "**clé d'hôte** du serveur a changé. Sur une machine "
                    "réinstallée, c'est normal : chaque installation tire une "
                    "nouvelle identité. Acceptez-la seulement si vous venez bien "
                    "de réinstaller ce serveur."
                ),
                bilan=(
                    "Le serveur de base et Docker sont en place. L'étape suivante "
                    "reconnecte vos sauvegardes."
                ),
            ),
            Etape(
                etape_id="reconnecter_disque_sauvegarde",
                titre="Reconnecter le disque de sauvegarde",
                type="manuelle",
                section="Reconstruire le socle",
                essentiel=(
                    "On rebranche le disque qui porte vos sauvegardes sur le "
                    "serveur reconstruit, depuis la page **Sauvegardes**, onglet "
                    "**Destination (disque)**. Sans lui, la page Restauration n'aura rien à "
                    "vous proposer."
                ),
                explication=(
                    "### Le disque\n\n"
                    "L'onglet Destination sait déjà détecter un disque de "
                    "sauvegarde et, s'il est chiffré, le déverrouiller : c'est lui "
                    "qui fait ce geste, pas cette fiche. Une fois le disque "
                    "reconnu, vos sauvegardes apparaissent sur la page "
                    "**Restauration**.\n\n"
                    "### Si vos sauvegardes sont sur un second serveur\n\n"
                    "La clé qui envoyait les sauvegardes vivait sur le serveur "
                    "perdu. Rejouez donc le parcours « Sauvegarde vers un second "
                    "serveur » sur le serveur reconstruit : il crée une nouvelle "
                    "clé et l'autorise sur le second serveur, sans rien effacer de "
                    "ce qui s'y trouve. Rapatriez ensuite les fichiers avec "
                    "« Récupérer depuis le second serveur » (même onglet "
                    "Destination), avant de passer à la restauration.\n\n"
                    "### Si vous avez un coffre hors-site\n\n"
                    "Rejouez le parcours « Coffre hors-site » : il trouve le coffre "
                    "existant, le rebranche avec son mot de passe et retrouve la "
                    "liste des applications. Puis, page **Restauration**, « Restaurer "
                    "directement depuis le coffre… » remet chaque application, une à "
                    "la fois : compose, `.env`, fichiers et base. Vous pouvez alors "
                    "sauter les deux étapes suivantes et aller à « Voir ce qui "
                    "tourne »."
                ),
                bilan=(
                    "Le disque de sauvegarde est monté. Vos anciennes sauvegardes "
                    "apparaissent maintenant sur la page Restauration."
                ),
            ),
            # ── Remettre en place la configuration ──────────────────────────
            Etape(
                etape_id="config_zone_relecture",
                titre="Remettre en place la configuration",
                type="manuelle",
                section="Remettre en place la configuration",
                essentiel=(
                    "On récupère vos anciens [compose](lexique:compose) et `.env` : "
                    "page **Restauration**, sauvegarde « Configuration du "
                    "serveur », bouton **Extraire pour relecture…**. Ils arrivent "
                    "sur ce PC, et rien n'est réappliqué automatiquement."
                ),
                explication=(
                    "### Pourquoi ce n'est pas automatique\n\n"
                    "Cette archive contient des fichiers système sensibles et des "
                    "secrets, et le nouveau serveur n'est pas forcément organisé "
                    "comme l'ancien. Les réappliquer d'un bloc pourrait écraser un "
                    "réglage que vous venez de poser.\n\n"
                    "### Ce qu'il reste à faire\n\n"
                    "Relisez chaque `compose.yaml` et `.env` dont vous avez "
                    "besoin, recopiez-le dans `__STACKS_DIR__/<application>/` sur "
                    "le nouveau serveur, puis démarrez la stack depuis Dockge. Une "
                    "stack à la fois, pas toutes ensemble : vous repérez plus vite "
                    "celle qui bloque."
                ),
                bilan=(
                    "Les stacks dont vous avez besoin tournent, sans leurs données "
                    "pour l'instant : c'est l'étape suivante."
                ),
            ),
            # ── Remettre en place chaque application ────────────────────────
            Etape(
                etape_id="restaurer_par_application",
                titre="Restaurer chaque application, une par une",
                type="manuelle",
                section="Remettre en place chaque application",
                essentiel=(
                    "On restaure les données de chaque application, fichiers et "
                    "base, depuis la page **Restauration** : **une application à "
                    "la fois**, jamais toutes ensemble."
                ),
                explication=(
                    "### Pourquoi une par une\n\n"
                    "Si quelque chose se passe mal, vous savez aussitôt quelle "
                    "application est en cause, au lieu de démêler plusieurs "
                    "restaurations mélangées.\n\n"
                    "### Pour chaque application\n\n"
                    "Si vous en avez le temps, commencez par **Tester cette "
                    "sauvegarde** : un essai dans un bac à sable, sans risque, qui "
                    "confirme qu'elle est saine. Sinon, restaurez directement : "
                    "l'application demande une confirmation et fait d'abord "
                    "elle-même une sauvegarde de sécurité. Vérifiez le service "
                    "avec la liste affichée en fin de restauration avant de passer "
                    "au suivant.\n\n"
                    "### Si l'application vient d'un autre serveur\n\n"
                    "Pour un déménagement plutôt qu'une reprise, le chemin est "
                    "différent. Sur le serveur de départ, page Sauvegardes, "
                    "« Emporter cette application… » écrit un paquet complet sur "
                    "un support (données, base, compose et `.env`). Ici, page "
                    "Restauration, « Importer une application depuis un "
                    "support… » le remet en place. Le `.env` d'origine compte : la "
                    "base restaurée contient les comptes du serveur de départ, "
                    "qu'un `.env` neuf ne connaîtrait pas."
                ),
                bilan=(
                    "Revenez à cette étape autant de fois que nécessaire, une "
                    "application après l'autre."
                ),
            ),
            Etape(
                etape_id="etat_des_lieux",
                titre="Voir ce qui tourne",
                type="commandes",
                section="Remettre en place chaque application",
                essentiel=(
                    "On fait le point entre deux restaurations : la liste des "
                    "conteneurs actifs montre d'un coup d'œil ce qui est déjà "
                    "revenu."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "Rien de propre à la reprise ici : c'est la même liste que "
                    "celle du Tableau de bord. Elle sert à recompter, entre deux "
                    "restaurations, ce qu'il reste à faire sans changer de page. "
                    "Un conteneur absent, ou dont l'état n'est pas « Up », est le "
                    "prochain à regarder."
                ),
                commandes=(
                    Commande(
                        "docker ps --format 'table {{.Names}}\\t{{.Status}}'",
                        legende="Liste les conteneurs actifs et leur état.",
                    ),
                ),
            ),
            # ── Vérifier et clore ────────────────────────────────────────────
            Etape(
                etape_id="rappel_checklist",
                titre="La liste de vérification de chaque restauration",
                type="manuelle",
                section="Vérifier et clore",
                essentiel=(
                    "On vérifie chaque service avec la liste que la page "
                    "Restauration affiche après chaque restauration : navigateur, "
                    "fichiers récents et anciens, comptes, journaux."
                ),
                explication=(
                    "### Pourquoi une vérification à la main ?\n\n"
                    "L'application sait dire qu'une restauration s'est terminée "
                    "sans erreur. Elle ne peut pas juger à votre place qu'un "
                    "service fonctionne vraiment : que la page s'ouvre, que vos "
                    "fichiers récents sont là, que vous pouvez vous connecter. "
                    "Seule cette vérification, service par service, le confirme. "
                    "Inutile d'apprendre une nouvelle liste : suivez celle qui "
                    "s'affiche."
                ),
            ),
            Etape(
                etape_id="garder_les_securites",
                titre="Gardez les sauvegardes de sécurité",
                type="manuelle",
                section="Vérifier et clore",
                essentiel=(
                    "On garde les sauvegardes de sécurité (`securite_*`) créées "
                    "avant chaque restauration : c'est votre seul retour en "
                    "arrière tant que tout n'est pas validé."
                ),
                explication=(
                    "### Pourquoi ?\n\n"
                    "Avant chaque restauration réelle, l'application a sauvegardé "
                    "l'état du moment. Si un service restauré se révèle moins bon "
                    "que ce qu'il remplaçait, c'est par elle que vous revenez en "
                    "arrière. Aucun ménage automatique ne les supprime : seulement "
                    "vous, quand tous les services sont vérifiés. Prenez le temps."
                ),
            ),
            Etape(
                etape_id="fin",
                titre="C'est fait",
                type="manuelle",
                section="Vérifier et clore",
                essentiel=(
                    "On termine en reprenant une habitude : tester vos sauvegardes "
                    "de temps en temps (page Restauration, **Tester cette "
                    "sauvegarde**). C'est ce qui rend la prochaine reprise aussi "
                    "mécanique que celle-ci."
                ),
                explication=(
                    "### Et maintenant ?\n\n"
                    "Une fois tous les services vérifiés, le plus dur est "
                    "derrière vous. Pensez à relancer les sauvegardes "
                    "automatiques sur le nouveau serveur (page Sauvegardes, onglet "
                    "« Automatisation & rotation ») : elles appartenaient à "
                    "l'ancien. Cette fiche reste disponible "
                    "dans l'assistant si vous en avez besoin à nouveau."
                ),
            ),
        ),
    )


# `docker ps` a déjà sa fixture générique (core/fake_fixtures.py) : aucun état
# supplémentaire n'est nécessaire — cette fiche est presque entièrement
# manuelle, comme usage_box.py.
FAKE_ETAT: list[tuple[str, str]] = []
FAKE_CHECKS: list[tuple[str, str]] = []
