"""parcours/sauvegarde_distante.py — réplication des sauvegardes vers un second
serveur physique (brique 59).

Un parcours court, en quatre temps, tous décrits dans le détail de la brique :

1. **Clé et stockage** (sur A, le serveur déjà piloté) — une clé Ed25519 dédiée,
   sans passphrase, générée dans le dossier personnel du compte SSH (JAMAIS
   root, voir CLAUDE.md).
2. **Destination sur le second serveur** — chemin proposé à l'utilisateur,
   avec `/srv/sauvegardes-recues` comme valeur par défaut, et durée de
   conservation (`retention_distante`, indépendante de la rétention locale —
   ajoutée le 11/09/2026, un petit conteneur sauvegardé quotidiennement rend
   vite 30 jours ingérables).
3. **Compte sur le second serveur** (sur B, cible `"distant"`) — un compte
   système restreint, dont la clé n'autorise QUE `rrsync` vers un dossier fixe.
4. **Vérification puis bascule** (sur A) — un push de test, puis l'activation
   du réglage global qui fait entrer le bloc de push dans le script cron
   (`modules/planificateur.py`) et le bouton « Pousser maintenant »
   (`modules/disque.py`).

Les étapes qui dépendent d'une saisie ou de plusieurs connexions utilisent
`type="speciale"` — nécessaire, pas un choix de style :

- `choisir_dossier` et `retention_distante` recueillent et valident un réglage
  local avant toute création de dossier sur B ;
- `choisir_adresse` distingue l'adresse locale utilisée par l'interface de
  celle que le serveur principal peut réellement joindre ;
- `compte_distant` doit lire la clé PUBLIQUE générée sur A (étape précédente)
  puis l'injecter dans le script exécuté sur B. Une étape `"commandes"`
  ordinaire n'a aucun moyen de faire transiter une valeur d'une connexion SSH
  à l'autre — seul un callback Python le peut (voir `modules/installation.py`,
  qui s'inspire du câblage de `installer_cle_tunnel` sans le réutiliser tel
  quel : celui-ci ne sait lire une clé QUE sur ce PC Windows, jamais sur un
  serveur).
- `verifier_liaison` doit construire une vraie commande `rsync` à partir de
  réglages connus seulement à l'exécution (`backup_remote_*` — host, port,
  compte restreint, clé résolue). Le système de jetons `__X__` du moteur est
  fermé (`core/parcours.py` ne connaît aucun parcours en particulier) : on ne
  lui ajoute pas un jeton pour un seul parcours, on passe par une action ;
- `activer_bascule` enregistre localement l'activation après le test réussi.

La vérification ne rouvre pas de connexion vers B : `rsync`
tourne comme un CLIENT depuis A (`self._ssh`, cible `"primaire"`), exactement
comme le décrit la brique.
"""
from __future__ import annotations

from core.parcours import Commande, Etape, Parcours

CHEMIN_CLE = "~/.backup-distant/id_backup"


def get_parcours() -> Parcours:
    return Parcours(
        parcours_id="sauvegarde_distante",
        titre="Sauvegarde vers un second serveur",
        description=(
            "### Une deuxième copie, sur une deuxième machine\n\n"
            "Ce parcours copie automatiquement vos sauvegardes sur un **second "
            "serveur physique**. Cette copie complète votre sauvegarde habituelle "
            "sur le serveur principal ou sur un disque externe ; elle ne la remplace pas.\n\n"
            "Les fichiers sont envoyés par [rsync](lexique:rsync), au moyen d'une "
            "clé [SSH](lexique:ssh) réservée à cet usage. Cette clé est limitée au "
            "seul dossier de sauvegarde choisi sur le second serveur.\n\n"
            "Avant de commencer, renseignez et connectez la seconde machine dans "
            "l'onglet **« Second serveur »**, en haut à gauche.\n\n"
            "Comme dans les autres parcours, **survolez les mots en bleu** des "
            "commandes : chacun s'explique."
        ),
        etapes=(
            # ══ 1. Clé dédiée sur le primaire ═══════════════════════════════
            Etape(
                etape_id="cle_locale",
                titre="Générer la clé dédiée à la copie distante",
                cible="primaire",
                section="Clé et stockage",
                essentiel=(
                    "On crée sur le serveur principal une [clé SSH](lexique:cle-ssh) réservée"
                    " à l'envoi des sauvegardes. Une clé à part se retire sans toucher à vos "
                    "autres accès, et elle ne servira à rien d'autre."
                ),
                explication=(
                    "Une clé séparée peut être révoquée sans perturber vos autres connexions "
                    "SSH. Elle est créée sans phrase de passe afin que les sauvegardes "
                    "planifiées puissent fonctionner sans intervention.\n\n"
                    "**Contrepartie** : sans phrase de passe, la clé est utilisable par "
                    "quiconque lit ce fichier. C'est pourquoi elle est bridée sur le second "
                    "serveur (étape « Créer le compte restreint »).\n\n"
                    "La clé privée reste dans le dossier personnel de votre compte sur le "
                    "serveur principal. Seule sa partie publique sera installée sur le "
                    "second serveur, avec des droits strictement limités à la réception "
                    "des sauvegardes."
                ),
                aide_echec=(
                    "Si `ssh-keygen` échoue, vérifiez l'espace disque disponible et les "
                    "droits d'écriture dans le dossier personnel. La commande est "
                    "**rejouable** : une clé déjà présente n'est jamais régénérée."
                ),
                bilan=(
                    "La clé est prête sur le serveur principal. Sa partie privée ne "
                    "quittera pas ce serveur."
                ),
                check=f"test -f {CHEMIN_CLE}",
                commandes=(
                    Commande(
                        "mkdir -p ~/.backup-distant",
                        legende="Crée le dossier qui abrite la clé dédiée.",
                    ),
                    Commande(
                        f"test -f {CHEMIN_CLE} || ssh-keygen -t ed25519 -N \"\" "
                        f"-C backup-distant -f {CHEMIN_CLE}",
                        legende="Crée la clé Ed25519 dédiée, sans phrase de passe (rejouable).",
                    ),
                ),
                verification=f"test -f {CHEMIN_CLE}.pub",
            ),
            # ══ 2. Destination sur B ═══════════════════════════════════════
            Etape(
                etape_id="choisir_dossier",
                titre="Choisir le dossier de réception sur le second serveur",
                cible="distant",
                type="speciale",
                action_id="choisir_dossier_backup_distant",
                section="Clé et stockage",
                requiert=("cle_locale",),
                essentiel=(
                    "On choisit le dossier qui recevra les sauvegardes sur le second serveur."
                    " Sans préférence, gardez la valeur proposée : `/srv/sauvegardes-recues`."
                ),
                explication=(
                    "Si le second serveur possède un disque réservé aux sauvegardes, "
                    "indiquez un dossier situé sur ce disque, par exemple "
                    "`/mnt/disque-sauvegarde/archives`. Vous pouvez aussi choisir un "
                    "dossier déjà prévu pour les sauvegardes dans votre arborescence.\n\n"
                    "Le chemin doit être absolu, donc commencer par `/`. Votre choix sera "
                    "mémorisé et reproposé si vous relancez ce parcours."
                ),
                bilan="Le dossier de réception distant est enregistré.",
            ),
            # ══ 2bis. Rétention sur B ════════════════════════════════════════
            Etape(
                etape_id="retention_distante",
                titre="Choisir la durée de conservation sur le second serveur",
                cible="distant",
                type="speciale",
                action_id="choisir_retention_backup_distant",
                section="Clé et stockage",
                requiert=("choisir_dossier",),
                essentiel=(
                    "On choisit combien de jours de sauvegardes garder sur le second serveur "
                    "(30 par défaut). C'est ce qui l'empêche de se remplir au fil des mois."
                ),
                explication=(
                    "Cette durée est **indépendante** de la rétention locale (page "
                    "Sauvegardes → Où vont les copies) : un petit conteneur sauvegardé "
                    "quotidiennement peut vite devenir ingérable à 30 jours si chaque "
                    "sauvegarde pèse plusieurs gigaoctets. Réduisez-la si besoin.\n\n"
                    "Les **3 sauvegardes les plus récentes** de chaque service sont "
                    "toujours gardées, quel que soit leur âge : si les envois s'arrêtent "
                    "(panne, serveur principal perdu), le second serveur ne se vide pas.\n\n"
                    "Seules les sauvegardes plus récentes que cette durée sont envoyées : "
                    "une ancienne sauvegarde gardée sur le serveur principal ne fait donc "
                    "pas l'aller-retour chaque nuit.\n\n"
                    "La suppression des sauvegardes trop anciennes est programmée sur le "
                    "second serveur lui-même (étape « Créer le compte restreint »).\n\n"
                    "Vous pouvez revenir modifier ce réglage plus tard en rejouant cette "
                    "étape puis « Créer le compte restreint »."
                ),
                bilan="La durée de conservation sur le second serveur est enregistrée.",
            ),
            # ══ 3. Étape pédagogique : disque dédié sur B (facultatif) ═════
            Etape(
                etape_id="stockage_disque",
                titre="Utiliser un disque dédié sur le second serveur (facultatif)",
                type="manuelle",
                cible="distant",
                optionnelle=True,
                essentiel=(
                    "Si le dossier choisi est sur un disque réservé aux sauvegardes, on "
                    "prépare et on monte ce disque **avant de continuer**. Sinon, passez "
                    "cette étape."
                ),
                explication=(
                    "La préparation d'un disque peut effacer son contenu. Si le disque "
                    "n'est pas déjà prêt, suivez la documentation de votre distribution "
                    "pour le partitionner, créer un système de fichiers et, de préférence, "
                    "le [chiffrer avec LUKS](lexique:luks).\n\n"
                    "Sur le second serveur :\n\n"
                    "1. repérez le disque et son point de montage avec `lsblk` ;\n"
                    "2. montez-le sur le dossier choisi à l'étape précédente ;\n"
                    "3. ajoutez son montage à `/etc/fstab` pour le retrouver après un "
                    "redémarrage ;\n"
                    "4. vérifiez le montage avec `findmnt --target <dossier>` et l'espace "
                    "disponible avec `df -h <dossier>`.\n\n"
                    "Sans disque dédié, les sauvegardes seront stockées sur le disque qui "
                    "contient le dossier choisi."
                ),
                bilan="Le stockage choisi sur le second serveur est prêt.",
            ),
            # ══ 4. Adresse utilisée par le serveur principal ═══════════════
            Etape(
                etape_id="choisir_adresse",
                titre="Définir l'adresse accessible depuis le serveur principal",
                cible="distant",
                type="speciale",
                action_id="choisir_adresse_backup_distant",
                section="Connexion entre les deux serveurs",
                requiert=("choisir_dossier",),
                essentiel=(
                    "On choisit l'adresse par laquelle le serveur principal joindra le "
                    "second. Celle que l'application utilise n'est pas toujours joignable "
                    "depuis le serveur principal, par exemple si les deux machines sont dans "
                    "des maisons différentes."
                ),
                explication=(
                    "Si vous êtes connecté au second serveur par une adresse locale comme "
                    "`192.168.1.50`, le serveur principal distant ne peut pas utiliser "
                    "cette adresse. Le parcours vous demandera alors une **adresse "
                    "publique ou un nom de domaine**, ainsi que le port SSH publié par "
                    "votre box.\n\n"
                    "Si vous avez déjà renseigné une adresse publique ou un nom de domaine, "
                    "elle sera réutilisée automatiquement. Assurez-vous que la redirection "
                    "de port de votre box conduit bien au second serveur."
                ),
                aide_echec=(
                    "Depuis le serveur principal, l'adresse et le port indiqués doivent "
                    "permettre de joindre le service SSH du second serveur. Si votre accès "
                    "Internet est placé derrière un CGNAT, une redirection de port classique "
                    "peut être impossible ; utilisez alors un VPN reliant les deux machines."
                ),
                bilan="L'adresse utilisée pour envoyer les sauvegardes est enregistrée.",
            ),
            # ══ 5. Compte restreint sur le second serveur ══════════════════
            Etape(
                etape_id="compte_distant",
                titre="Créer le compte restreint sur le second serveur",
                cible="distant",
                type="speciale",
                action_id="installer_compte_backup_distant",
                section="Connexion entre les deux serveurs",
                sensible=True,
                requiert=("choisir_adresse", "retention_distante"),
                essentiel=(
                    "On crée sur le second serveur un compte réservé à la réception des "
                    "sauvegardes. Sa clé ne permet ni session, ni accès en dehors du dossier "
                    "choisi : même volée, elle ne pourrait rien faire d'autre."
                ),
                explication=(
                    "Un compte séparé limite les conséquences d'une clé compromise : "
                    "elle ne peut servir qu'à transférer des fichiers avec `rrsync`, la "
                    "version restreinte de [rsync](lexique:rsync).\n\n"
                    "**Ce que fait cette étape :**\n\n"
                    "1. récupère la partie publique de la clé créée sur le serveur principal ;\n"
                    "2. crée le compte de réception sur le second serveur et désactive son "
                    "mot de passe ;\n"
                    "3. crée le dossier choisi et autorise ce compte à y écrire ;\n"
                    "4. limite la clé à `rrsync` et à ce seul dossier, sans droit de "
                    "supprimer (ni, avec un rsync récent, d'écraser) un fichier reçu ;\n"
                    "5. programme sur le second serveur la suppression des sauvegardes "
                    "ayant dépassé la durée de conservation ;\n"
                    "6. lit l'identité SSH du second serveur par la connexion de "
                    "l'application et la mémorise sur le serveur principal, dans un "
                    "fichier réservé à la copie distante.\n\n"
                    "Grâce à ce dernier point, le serveur principal sait d'avance à quel "
                    "serveur il doit parler : une machine qui se ferait passer pour le "
                    "second serveur serait refusée. Si vous réinstallez le second "
                    "serveur, rejouez simplement cette étape.\n\n"
                    "La suppression des anciennes sauvegardes est exécutée localement par "
                    "le second serveur. La clé présente sur le serveur principal ne peut "
                    "ni la modifier ni effacer les sauvegardes déjà reçues : `rrsync` "
                    "refuse toute suppression. Si la version de rsync du second serveur "
                    "est trop ancienne pour ça, l'étape vous prévient."
                ),
                aide_echec=(
                    "Si le message indique « rrsync introuvable », installez le paquet "
                    "`rsync` sur le second serveur, puis relancez cette étape.\n\n"
                    "Si l'identité SSH du second serveur ne peut pas être lue, vérifiez "
                    "que les fichiers `/etc/ssh/ssh_host_*_key.pub` y existent.\n\n"
                    "Pour les autres erreurs, vérifiez que le second serveur est connecté (onglet "
                    "« Second serveur ») et que le mot de passe `sudo` fourni est correct. "
                    "L'étape est rejouable sans risque."
                ),
                bilan=(
                    "Le compte de réception est prêt sur le second serveur. Il ne peut "
                    "accéder qu'au dossier choisi, et la durée de conservation y est gérée "
                    "indépendamment du serveur principal."
                ),
            ),
            # ══ 4. Vérification d'un vrai push de test ═════════════════════
            Etape(
                etape_id="verifier_liaison",
                titre="Vérifier la liaison (envoi d'un fichier de test)",
                cible="primaire",
                type="speciale",
                action_id="verifier_liaison_backup_distant",
                # Écrit sur le serveur : fenêtre de confirmation avec l'aperçu
                # des commandes (`core/apercu_speciales.py`, 31/12/2026).
                sensible=True,
                section="Vérification et activation",
                requiert=("compte_distant",),
                essentiel=(
                    "On envoie un petit fichier de test du serveur principal vers le second, "
                    "exactement comme le fera une vraie sauvegarde. S'il arrive, toute la "
                    "chaîne fonctionne."
                ),
                explication=(
                    "Ce test vérifie ensemble la clé SSH, la connexion `rrsync` et les "
                    "droits d'écriture dans le dossier de réception. Le fichier temporaire "
                    "est supprimé du serveur principal après son envoi."
                ),
                aide_echec=(
                    "Le message ci-dessus indique la cause quand elle est connue. Les "
                    "plus courantes :\n\n"
                    "- **identité du second serveur différente** : normal après une "
                    "réinstallation du second serveur ; rejouez la création du compte "
                    "restreint, qui mémorise la nouvelle identité. Sinon, vérifiez que "
                    "l'adresse et le port mènent bien au second serveur ;\n"
                    "- **clé refusée** : rejouez la création du compte restreint ;\n"
                    "- **connexion refusée ou sans réponse** : vérifiez l'adresse, le port "
                    "et la redirection de la box ;\n"
                    "- **dossier indisponible** ou `rrsync` absent du second serveur.\n\n"
                    "Corrigez le problème, puis relancez d'abord la création du compte "
                    "restreint et ce test."
                ),
                bilan=(
                    "Le fichier de test a bien été reçu par le second serveur. La liaison "
                    "fonctionne de bout en bout ; il ne reste qu'à l'activer."
                ),
            ),
            # ══ 5. Activation du réglage global ═════════════════════════════
            Etape(
                etape_id="activer_bascule",
                titre="Activer la copie automatique",
                cible="primaire",
                type="speciale",
                action_id="activer_backup_distant",
                requiert=("verifier_liaison",),
                essentiel=(
                    "On active l'envoi automatique : après chaque sauvegarde réussie, une "
                    "copie part vers le second serveur. Si cet envoi échoue, la sauvegarde "
                    "locale reste valable."
                ),
                explication=(
                    "Une fois l'option activée :\n\n"
                    "- chaque sauvegarde locale réussie est ensuite envoyée au second serveur ;\n"
                    "- si cet envoi échoue, la sauvegarde locale reste valide et l'erreur "
                    "est inscrite dans l'historique ;\n"
                    "- la page **Sauvegardes → Où vont les copies** affiche l'état de la copie "
                    "distante, le résultat du dernier envoi automatique et propose le "
                    "bouton « Pousser maintenant » ;\n"
                    "- un envoi en échec passe le moniteur Uptime Kuma de la sauvegarde "
                    "en panne, s'il est configuré.\n\n"
                    "**À faire ensuite** : la sauvegarde automatique n'envoie sa copie "
                    "qu'une fois sa planification réinstallée (page **Sauvegardes → Planning** "
                    "→ « Installer / mettre à jour la planification »). Son bandeau le "
                    "rappelle tant que ce n'est pas fait.\n\n"
                    "Vous pourrez désactiver la copie distante depuis cette page sans "
                    "supprimer les sauvegardes déjà reçues."
                ),
                bilan=(
                    "La copie vers le second serveur est active. Mettez à jour la "
                    "planification (page Sauvegardes → Planning) pour que la sauvegarde "
                    "automatique l'envoie aussi, ou utilisez « Pousser maintenant »."
                ),
            ),
        ),
    )


# ── FAKE À ÉTAT ────────────────────────────────────────────────────────────
# Seule `cle_locale` passe par le flux normal (`commandes` via `stream()`) : les
# six autres étapes sont `speciale` et court-circuitent le mode simulation
# directement dans leur action (voir `modules/installation.py`), donc n'ont
# besoin d'aucune entrée ici.
FAKE_ETAT = [
    (r"ssh-keygen -t ed25519 -N \"\" -C backup-distant", "cle_locale_ok"),
]

FAKE_CHECKS = [
    # Le check ET la vérification de `cle_locale` partagent leur marqueur —
    # exactement le même principe que le compte pgtunnel du parcours postgresql.
    (r"test -f ~/\.backup-distant/id_backup\.pub$", "cle_locale_ok"),
    (r"test -f ~/\.backup-distant/id_backup$", "cle_locale_ok"),
]
