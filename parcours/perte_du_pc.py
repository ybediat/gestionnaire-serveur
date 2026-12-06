"""parcours/perte_du_pc.py — fiche d'usage « Reprendre l'accès après avoir
perdu son PC » (brique 66).

Le jumeau, côté PC, de `reprise_sinistre` (51) qui traite la perte du SERVEUR.
Deux sinistres différents, deux fiches : on ne les vit jamais en même temps, et
les gestes n'ont rien en commun. Ici, le serveur va bien — c'est la machine qui
le pilotait qui a disparu, avec ses clés privées, le coffre et les profils.

Fiche d'**ordonnancement**, entièrement manuelle : elle ne fait rien de
nouveau, elle dit dans quel ordre passer les portes, de la plus confortable à
la dernière. Ton : enjeux dits une fois, factuellement, jamais dramatisés
(même règle que les briques 28/29/51).

Relecture du 08/11/2026, trois affirmations corrigées d'après le code :
- la clé de réplication vers le second serveur vit SUR LE SERVEUR
  (`core/backup_distant.chemin_cle_distante`), pas sur le PC : la réplication
  continue après la perte du PC, il n'y a rien à rejouer ;
- l'export se fait dans Réglages → Application → « Exporter… » (pas sur la
  page Sécurité), en un fichier `.gs-export` protégé par un mot de passe, qui
  se réimporte avec « Importer un export… » (plus de dézippage à la main) ;
- sans mot de passe maître, le coffre se réinitialise avec « Désactiver le
  verrou » (même onglet), pas en supprimant ses fichiers à la main.
"""
from __future__ import annotations

from core.parcours import Etape, Parcours


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="perte_du_pc",
        titre="Reprendre l'accès après avoir perdu son PC",
        categorie="usage",
        description=(
            "### Le serveur va bien, c'est le PC qui a disparu\n\n"
            "Vol, panne, disque mort, PC oublié quelque part : le serveur, lui, "
            "tourne toujours. Ce qui manque, c'est le moyen d'y entrer : la clé "
            "SSH vivait sur cette machine. Cette fiche liste les portes "
            "possibles, de la plus simple à la dernière, puis explique comment "
            "remonter un PC de pilotage propre.\n\n"
            "Rien ici ne s'exécute tout seul : chaque étape est une consigne à "
            "suivre, avec le pourquoi. Le jumeau de cette fiche pour la perte "
            "du serveur lui-même est [« Reprendre après avoir perdu son "
            "serveur »](fiche:reprise_sinistre)."
        ),
        etapes=(
            # ── Comprendre ─────────────────────────────────────────────────
            Etape(
                etape_id="ce_qui_meurt",
                titre="Ce qui disparaît avec le PC",
                type="manuelle",
                section="Comprendre",
                essentiel=(
                    "On fait d'abord le tri : avec le PC partent ses clés privées "
                    "[SSH](lexique:ssh), le coffre des mots de passe mémorisés et "
                    "la liste de vos serveurs. Le serveur, ses données et ses "
                    "sauvegardes ne sont pas touchés."
                ),
                explication=(
                    "### Les clés parties avec le PC\n\n"
                    "Selon ce que vous aviez configuré, jusqu'à quatre clés "
                    "privées vivaient sur ce PC : la connexion principale au "
                    "serveur, les deux connexions de l'assistant d'installation "
                    "(serveur à installer et second serveur), et le "
                    "déverrouillage à distance d'un disque "
                    "[chiffré](lexique:luks). Souvent en un seul exemplaire.\n\n"
                    "### Ce qui est intact\n\n"
                    "Le serveur tourne, ses applications et ses bases sont là, le "
                    "disque de sauvegarde aussi. Si vous envoyiez vos sauvegardes "
                    "vers un second serveur, cela continue : la clé de cet envoi "
                    "vit sur le serveur, pas sur le PC. Le seul problème est "
                    "l'**accès** : il faut une clé autorisée, ou un autre chemin "
                    "d'entrée.\n\n"
                    "### Ce que le coffre emportait\n\n"
                    "Les mots de passe que l'application mémorisait pour vous (le "
                    "mot de passe SSH si vous l'aviez coché, la phrase de passe "
                    "du disque de sauvegarde). Il faudra les ressaisir sur le "
                    "nouveau PC : ayez-les sous la main avant de commencer."
                ),
            ),
            # ── Reprendre l'accès ─────────────────────────────────────────
            Etape(
                etape_id="porte_cle_secours",
                titre="Porte 1 : la clé de secours rangée ailleurs",
                type="manuelle",
                section="Reprendre l'accès (dans cet ordre)",
                essentiel=(
                    "On essaie d'abord la clé de secours, si vous en aviez créé "
                    "une (page **Sécurité**, « Créer une clé de secours… ») et "
                    "rangée hors du PC. C'est la voie la plus rapide : elle est "
                    "déjà autorisée sur le serveur."
                ),
                explication=(
                    "### Pourquoi c'est la meilleure porte\n\n"
                    "Rien à configurer sur le serveur : il connaît déjà cette clé. "
                    "Il suffit de récupérer la partie privée là où vous l'avez "
                    "rangée (clé USB, gestionnaire de mots de passe) et de la "
                    "donner à un client SSH.\n\n"
                    "### Sans PC de pilotage encore prêt\n\n"
                    "N'importe quel poste avec un client SSH suffit : "
                    "`ssh -i chemin/vers/id_secours utilisateur@serveur`. Depuis "
                    "ce poste, vous pouvez déjà autoriser une nouvelle clé pour "
                    "votre futur PC, en ajoutant sa ligne publique au fichier "
                    "`~/.ssh/authorized_keys` du serveur.\n\n"
                    "### Pas de clé de secours ?\n\n"
                    "Passez à la porte 2. Une fois l'accès repris, l'étape "
                    "« Refaire une porte de secours » existe précisément pour que "
                    "la prochaine fois se règle ici."
                ),
            ),
            Etape(
                etape_id="porte_second_appareil",
                titre="Porte 2 : une clé depuis un second appareil",
                type="manuelle",
                section="Reprendre l'accès (dans cet ordre)",
                essentiel=(
                    "On passe par un autre appareil qui a déjà une clé autorisée "
                    "sur le serveur (portable, poste de travail, téléphone avec un "
                    "client SSH) : on entre avec lui, puis on autorise la clé du "
                    "nouveau PC."
                ),
                explication=(
                    "### Le cas courant\n\n"
                    "Vous aviez installé l'application, ou un simple client SSH, "
                    "sur deux machines, chacune avec sa clé. La seconde machine "
                    "est votre porte d'entrée.\n\n"
                    "### Une fois connecté depuis ce second appareil\n\n"
                    "Créez la paire de clés du nouveau PC (sur le nouveau PC, page "
                    "Sécurité, « Générer une paire sur ce PC… », ou `ssh-keygen`). "
                    "Ajoutez ensuite sa clé **publique** aux clés autorisées du "
                    "serveur : depuis l'application sur le second appareil (page "
                    "Sécurité, « Ajouter une clé… »), ou à la main dans "
                    "`~/.ssh/authorized_keys`.\n\n"
                    "### Testez avant de fermer\n\n"
                    "Vérifiez que le nouveau PC se connecte **avant** de fermer la "
                    "session du second appareil. C'est la précaution du parcours "
                    "« 1 - Base saine » quand il coupe le mot de passe : on ne "
                    "ferme jamais la porte par laquelle on est entré tant que la "
                    "suivante n'a pas été essayée."
                ),
            ),
            Etape(
                etape_id="porte_console",
                titre="Porte 3 : la console physique",
                type="manuelle",
                section="Reprendre l'accès (dans cet ordre)",
                essentiel=(
                    "En dernier recours, si aucune clé n'existe ailleurs, on se "
                    "branche directement sur le serveur : un clavier et un écran, "
                    "et le mot de passe d'un compte du serveur."
                ),
                explication=(
                    "### Ce qu'il faut\n\n"
                    "Un accès console (écran et clavier, ou la console à distance "
                    "de la machine si elle en a une, comme IPMI ou iDRAC) et le "
                    "mot de passe d'un compte Linux du serveur. Ce mot de passe "
                    "n'a rien à voir avec les clés SSH : il n'a jamais été stocké "
                    "sur le PC perdu, il vit sur le serveur.\n\n"
                    "### Une fois connecté en console\n\n"
                    "Ajoutez la clé publique du nouveau PC à "
                    "`~/.ssh/authorized_keys`. À défaut, réactivez "
                    "temporairement `PasswordAuthentication yes` dans "
                    "`/etc/ssh/sshd_config.d/`, le temps de reprendre la main par "
                    "le réseau, puis recoupez-le aussitôt.\n\n"
                    "### Si le disque du serveur est chiffré\n\n"
                    "Si le système est sur un disque [chiffré](lexique:luks), un "
                    "redémarrage demande la phrase de passe avant même l'invite de "
                    "connexion. Sans elle, la console ne sert plus à rien après "
                    "un redémarrage. N'éteignez donc pas le serveur pour « voir » "
                    ": tant qu'il tourne, le disque est déjà déverrouillé."
                ),
            ),
            # ── Remonter un PC ───────────────────────────────────────────
            Etape(
                etape_id="remonter_pc",
                titre="Remonter un PC de pilotage depuis l'export",
                type="manuelle",
                section="Remonter un PC de pilotage",
                essentiel=(
                    "On remonte le nouveau PC à partir de votre export, si vous "
                    "en aviez fait un (Réglages, onglet **Application**, "
                    "« Exporter… ») et rangé ailleurs : installez l'application, "
                    "« Importer un export… », puis redémarrez-la."
                ),
                explication=(
                    "### Ce que l'export contient\n\n"
                    "Un fichier `.gs-export`, protégé par le mot de passe choisi "
                    "au moment de l'export. Il contient la description de vos "
                    "serveurs (adresses, chemins, conteneurs), le coffre, et, "
                    "seulement si vous aviez coché « Inclure mes clés privées "
                    "SSH », les clés privées. Sur le nouveau PC : Réglages, onglet "
                    "Application, « Importer un export… », le mot de passe, puis "
                    "un redémarrage de l'application. Les fichiers sont "
                    "reprotégés automatiquement.\n\n"
                    "### Sans les clés, ou sans export\n\n"
                    "C'est le cas par défaut. Recréez le profil à la main dans les "
                    "Réglages (adresse, compte, port), puis choisissez comme clé "
                    "celle que vous venez d'autoriser par l'une des trois portes.\n\n"
                    "### Le mot de passe maître du coffre\n\n"
                    "Il n'est stocké nulle part et ne se récupère pas. Sans lui, "
                    "utilisez « Désactiver le verrou » (même onglet) : le coffre "
                    "est vidé et vous ressaisissez ses secrets. Vous ne perdez que "
                    "ce que l'application mémorisait pour vous, pas l'accès au "
                    "serveur."
                ),
            ),
            # ── Et après ────────────────────────────────────────────────
            Etape(
                etape_id="refaire_porte",
                titre="Refaire une porte de secours",
                type="manuelle",
                section="Et après",
                essentiel=(
                    "On termine en recréant une clé de secours, rangée ailleurs "
                    "que sur le PC, dès que l'accès est repris. C'est ce qui rend "
                    "la prochaine fois aussi simple que la porte 1."
                ),
                explication=(
                    "### Comment\n\n"
                    "Page Sécurité, « Créer une clé de secours… ». L'application "
                    "crée une paire de clés, l'autorise sur le serveur, essaie une "
                    "vraie connexion, puis vous fait sortir la clé du PC et "
                    "propose d'en effacer la copie locale. Rangez la clé privée "
                    "sur une clé USB gardée ailleurs, ou dans un gestionnaire de "
                    "mots de passe.\n\n"
                    "### Pourquoi vraiment ailleurs\n\n"
                    "Deux clés dans le même tiroir ne font qu'une porte. Si la clé "
                    "de secours reste sur le même PC que la clé principale, le "
                    "prochain sinistre les emporte toutes les deux.\n\n"
                    "### Les autres accès\n\n"
                    "Pensez aux clés qui servaient aux connexions secondaires "
                    "(assistant d'installation, déverrouillage à distance) : "
                    "elles sont à recréer de la même façon si vous vous en "
                    "servez. L'envoi vers un second serveur, lui, n'a pas bougé. "
                    "La règle « porte de secours » de la page **Audit** vous dira "
                    "quand tout est en ordre."
                ),
            ),
        ),
    )


# Fiche entièrement manuelle (comme `usage_box` / `reprise_sinistre`) : aucune
# commande exécutée, donc rien à simuler.
FAKE_ETAT: list[tuple[str, str]] = []
FAKE_CHECKS: list[tuple[str, str]] = []
