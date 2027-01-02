"""parcours/demo.py — parcours de DÉMONSTRATION (brique 12).

Ce fichier n'a aucun but réel : il **exerce le moteur** de bout en bout et sert de
**documentation vivante du format** des parcours. Les briques 13 et 14 copieront ce
gabarit pour écrire de vrais parcours d'installation — sans jamais toucher au moteur.

────────────────────────────────────────────────────────────────────────────────
ANATOMIE D'UN FICHIER DE PARCOURS
────────────────────────────────────────────────────────────────────────────────

Un fichier de parcours expose trois choses :

  • get_parcours() -> Parcours    : le contenu (titre, description, étapes).
  • FAKE_ETAT   : list[(regex, marqueur)]  — quelle commande d'ACTION pose quel
                  marqueur d'état simulé quand elle réussit (mode --fake).
  • FAKE_CHECKS : list[(regex, marqueur)]  — quel CHECK/CONDITION renvoie exit 0
                  quand tel marqueur est posé (exit 1 sinon).

Ensemble, FAKE_ETAT et FAKE_CHECKS forment le « fake à état » : au départ les
checks échouent (étapes orange = à faire) ; on exécute une action, elle pose son
marqueur ; le check correspondant réussit alors (étape verte = faite). C'est ce qui
rend la démo réaliste et permet de re-vérifier (« Tout vérifier ») pour confirmer.

RÈGLES DE RÉDACTION (héritées de la brique 12, TESTÉES automatiquement) :
  • Au plus UN `sudo` par commande (un pipe à deux `sudo -S` se disputerait stdin).
    Besoin de plusieurs privilèges ? → `sudo sh -c '…'`.
  • Aucune commande interdite (`docker system prune`, `rm -r`, `mkfs`, `dd`…).
  • Chaque commande doit avoir une réponse en `--fake` (FIXTURES, FAKE_ETAT ou
    FAKE_CHECKS) — sinon le test de complétude échoue.

VOIES (parcours à embranchement, 12/10/2026) — facultatif :
  `Parcours(embranchement=Embranchement(question, voies=(Voie(...), ...),
  recommandee="..."))` pose un CHOIX en tête du parcours. Une étape avec
  `voie="<voie_id>"` ne s'affiche (et ne s'exécute) que si cette voie est choisie ;
  une étape sans `voie` est le tronc commun, toujours visible. Le choix est
  mémorisé par serveur ; la `detection` d'une voie (commande SANS sudo, exit 0 =
  déjà installée) permet de la signaler d'office. Changer de voie ne touche à rien
  sur le serveur. Exemple ci-dessous : les étapes 6a / 6b.

JETONS (substitués avant AFFICHAGE et EXÉCUTION, jamais collision avec {{.Names}}) :
  __USER__, __HOST__ (connexion cible), __HOST_LAN__ (IP LAN réelle du serveur,
  retombe sur __HOST__ si inconnue — pour une adresse de service LAN-only, jamais
  __HOST__ qui peut être une adresse distante), __STACKS_DIR__, __BACKUP_DIR__
  (config), __ALEA__ (aléa hexadécimal stable par étape — mots de passe de BDD,
  brique 14).
"""
from __future__ import annotations

from core.parcours import Commande, Embranchement, Etape, Parcours, Voie


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="demo",
        titre="Démonstration",
        description=(
            "### Parcours de démonstration\n\n"
            "Ce parcours **n'installe rien d'utile** : il sert à découvrir "
            "l'assistant et à vérifier que tout fonctionne en mode simulation.\n\n"
            "Chaque étape explique d'abord **le pourquoi**, puis montre **la "
            "commande exacte** qui sera exécutée. Utilisez **Tout vérifier** pour "
            "voir l'état de chaque étape, puis **Exécuter** (ou **Enchaîner**)."
        ),
        # ── Choix de voie : deux façons d'arriver au même but ───────────────
        embranchement=Embranchement(
            question=(
                "**Quel éditeur de texte voulez-vous sur le serveur ?** Les deux "
                "font l'affaire ; seule l'étape de la voie choisie s'affichera. "
                "Vous pourrez changer d'avis plus tard."
            ),
            voies=(
                Voie("nano", "Nano", "Simple, les raccourcis sont affichés à l'écran.",
                     detection="command -v nano"),
                Voie("vim", "Vim", "Puissant, mais il faut apprendre ses modes.",
                     detection="command -v vim"),
            ),
            recommandee="nano",
        ),
        etapes=(
            # ── 1. MANUELLE ────────────────────────────────────────────────
            # Pas de commande : une consigne à suivre hors de l'appli, avec une
            # case « C'est fait ». Sert de checklist (ex. brancher l'écran, lancer
            # l'installateur Ubuntu) avant que SSH ne prenne le relais.
            Etape(
                etape_id="bienvenue",
                titre="Bienvenue",
                type="manuelle",
                explication=(
                    "**Pourquoi cette étape ?**\n\n"
                    "Un *parcours* est une suite d'étapes ordonnées qui vous mène "
                    "d'un point A à un point B en expliquant chaque geste. Les "
                    "étapes **manuelles** comme celle-ci n'exécutent aucune "
                    "commande : elles vous demandent de faire quelque chose "
                    "vous-même (brancher un écran, lancer un installateur…), puis "
                    "de cocher **« C'est fait »** pour continuer.\n\n"
                    "Cochez la case ci-dessous pour démarrer."
                ),
                essentiel="Ce parcours montre les trois niveaux d'explication. L'essentiel (ce texte) est toujours visible et explique brièvement le but.",
                aller_plus_loin=(
                    "Le texte « pour aller plus loin » est replié par défaut. Il "
                    "s'adresse aux curieux qui veulent comprendre les détails "
                    "techniques sans polluer la lecture principale.\n\n"
                    "Les termes soulignés comme [SSH](lexique:ssh) ouvrent le "
                    "panneau **Lexique** en bas de cette colonne : cliquez pour "
                    "voir la définition, sans quitter la page."
                ),
            ),
            # ── 2. COMMANDES (chemin sudo nominal) ─────────────────────────
            # check   : « déjà fait ? » — exit 0 → l'étape est verte, on n'agit pas.
            # commande: le `sudo` est écrit VISIBLE (le moteur le réécrit en
            #           `sudo -S -p ''` et fournit le mot de passe par stdin).
            # verif   : re-teste après coup ; exit != 0 → ECHOUEE malgré tout.
            Etape(
                etape_id="installer_htop",
                titre="Installer htop",
                section="Outils de base",
                explication=(
                    "**Pourquoi ?**\n\n"
                    "`htop` est un moniteur système interactif, bien plus lisible "
                    "que `top` : on y voit d'un coup d'œil la charge CPU, la "
                    "mémoire et les processus. C'est le premier outil qu'on "
                    "installe sur un serveur qu'on veut surveiller.\n\n"
                    "**Ce que fait la commande :** `apt-get install -y htop` "
                    "télécharge le paquet depuis les [dépôts](lexique:depot) "
                    "d'Ubuntu et l'installe ; le `-y` répond « oui » automatiquement. "
                    "Le `sudo` visible sera exécuté avec votre mot de passe fourni "
                    "de façon sécurisée (jamais affiché, jamais journalisé)."
                ),
                aide_echec="Pas de réseau ? Dépôt indisponible ? Vérifiez que le serveur a bien accès à Internet (ex: `ping 8.8.8.8`).",
                bilan="L'outil htop est maintenant disponible sur le serveur. Vous pourrez le lancer en SSH pour surveiller la charge.",
                check="command -v htop",
                commandes=(
                    Commande("sudo apt-get install -y htop", timeout=300, legende="Installe htop en répondant oui aux demandes"),
                ),
                verification="command -v htop",
            ),
            # ── 3. COMMANDES CONDITIONNELLE ────────────────────────────────
            # condition : exit != 0 → l'étape devient NON_CONCERNEE (grisée) et
            # n'est jamais exécutée. En --fake, le marqueur de la condition n'est
            # jamais posé → la démo montre une étape « qui ne vous concerne pas ».
            Etape(
                etape_id="veille_bureau",
                titre="Désactiver la veille (bureau uniquement)",
                explication=(
                    "**Pourquoi ?**\n\n"
                    "Un serveur installé sur une machine de **bureau** "
                    "(Kubuntu/Lubuntu) risque de se mettre en veille et de couper "
                    "l'accès — piège classique. On masque alors les cibles de "
                    "veille.\n\n"
                    "**Cette étape est *conditionnelle* :** elle ne s'applique "
                    "qu'à un système avec environnement graphique. En simulation, "
                    "la condition est fausse : l'étape se marque donc "
                    "**« non concernée »** et ne s'exécute pas — exactement ce qui "
                    "se passerait sur un vrai Ubuntu Server sans bureau."
                ),
                condition="systemctl get-default | grep -q graphical",
                check="test -f /etc/demo-veille-desactivee",
                commandes=(
                    Commande(
                        "echo 'veille désactivée (démonstration)'",
                        legende="Affiche un message, sans rien changer (démonstration).",
                    ),
                ),
            ),
            # ── 4. COMMANDES SENSIBLE + OPTIONNELLE ────────────────────────
            # sensible=True    → la PAGE demande confirmation (confirm_action) en
            #                    montrant la commande exacte, AVANT d'exécuter.
            # optionnelle=True → le bouton « Passer » est mis en avant.
            Etape(
                etape_id="redemarrer_cron",
                titre="Redémarrer le planificateur cron",
                section="Configuration système",
                sensible=True,
                consequence=(
                    "Le planificateur s'arrête une seconde : une tâche prévue à cet instant précis pourrait être sautée."
                ),
                retour=(
                    "Rien à défaire : cron repart tout seul."
                ),
                optionnelle=True,
                explication=(
                    "**Pourquoi ?**\n\n"
                    "Redémarrer un service prend effet immédiatement mais "
                    "**interrompt brièvement** ce qu'il faisait : c'est une action "
                    "*sensible*. L'assistant vous fera donc **confirmer** en "
                    "affichant la commande exacte avant de l'exécuter.\n\n"
                    "Cette étape est aussi **optionnelle** : le bouton "
                    "**« Passer »** est proposé si vous préférez ne rien toucher. "
                    "Ici, redémarrer `cron` est parfaitement anodin — c'est juste "
                    "l'occasion de voir la confirmation et le bouton « Passer »."
                ),
                check="systemctl is-active --quiet cron",
                commandes=(
                    Commande(
                        "sudo systemctl restart cron",
                        legende="Redémarre le service cron, qui lance les tâches planifiées.",
                    ),
                ),
                verification="systemctl is-active --quiet cron",
            ),
            # ── 5. SPÉCIALE ────────────────────────────────────────────────
            # type="speciale" : aucune commande serveur — la PAGE exécute le
            # callback nommé `action_id` (ici « demo_locale »), enregistré dans son
            # registre d'actions. L'action pilote l'état final via
            # engine.marquer_reussie / marquer_echouee. En brique 13, c'est ce
            # mécanisme qui génère et pousse la clé SSH.
            Etape(
                etape_id="action_locale",
                titre="Action spéciale (locale)",
                type="speciale",
                action_id="demo_locale",
                explication=(
                    "**Pourquoi ?**\n\n"
                    "Certaines étapes ne sont pas de simples commandes shell : "
                    "générer une clé SSH sur votre PC, ouvrir une seconde connexion "
                    "pour la tester… Ce sont des étapes **spéciales**, dont le code "
                    "vit dans la page de l'assistant.\n\n"
                    "Celle-ci ne fait qu'afficher un message de confirmation — "
                    "juste de quoi montrer le mécanisme. Cliquez sur "
                    "**« Exécuter »** pour la déclencher."
                ),
            ),
            # ── 6a / 6b. ÉTAPES D'UNE VOIE ─────────────────────────────────
            # `voie="..."` : visible et exécutable seulement si cette voie est
            # choisie en tête du parcours (voir `embranchement` plus haut).
            Etape(
                etape_id="editeur_nano",
                titre="Installer nano",
                voie="nano",
                section="Votre éditeur",
                explication=(
                    "**Pourquoi ?** Un éditeur simple pour modifier un fichier de "
                    "configuration sur le serveur, en cas de besoin."
                ),
                check="command -v nano",
                commandes=(Commande("sudo apt-get install -y nano", timeout=300,
                                    legende="Installe nano"),),
                verification="command -v nano",
            ),
            Etape(
                etape_id="editeur_vim",
                titre="Installer vim",
                voie="vim",
                section="Votre éditeur",
                explication=(
                    "**Pourquoi ?** Un éditeur puissant pour modifier un fichier de "
                    "configuration sur le serveur, une fois ses modes appris."
                ),
                check="command -v vim",
                commandes=(Commande("sudo apt-get install -y vim", timeout=300,
                                    legende="Installe vim"),),
                verification="command -v vim",
            ),
        ),
    )


# ── FAKE À ÉTAT ────────────────────────────────────────────────────────────
# FAKE_ETAT : la dernière commande de chaque étape (l'ACTION) pose son marqueur
# quand elle réussit en --fake.
FAKE_ETAT = [
    (r"apt-get install -y htop", "htop_installe"),
    (r"systemctl restart cron", "cron_redemarre"),
    (r"apt-get install -y nano", "nano_installe"),
    (r"apt-get install -y vim", "vim_installe"),
]

# FAKE_CHECKS : chaque check/condition renvoie exit 0 si son marqueur est posé.
#  • "htop_installe"  : posé par l'étape 2 → son check ET sa vérification passent.
#  • "a_un_bureau"    : JAMAIS posé → la condition de l'étape 3 échoue toujours
#                       → étape « non concernée » (démonstration).
#  • "veille_demo"    : check de l'étape 3, inatteignable ici (étape non concernée).
#  • "cron_redemarre" : posé par l'étape 4 → son check et sa vérification passent.
FAKE_CHECKS = [
    (r"command -v htop", "htop_installe"),
    (r"systemctl get-default", "a_un_bureau"),
    (r"/etc/demo-veille-desactivee", "veille_demo"),
    (r"is-active --quiet cron", "cron_redemarre"),
    (r"command -v nano", "nano_installe"),
    (r"command -v vim", "vim_installe"),
]
