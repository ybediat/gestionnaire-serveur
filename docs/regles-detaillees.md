# Règles détaillées — Gestionnaire Serveur

Version longue des conventions résumées dans `CLAUDE.md`, avec leur historique et leur
raisonnement. À lire **avant de toucher** au sujet concerné : flux SSH/QThread, sudo, secrets,
historique, commandes destructrices, disques, restauration, mode fake. Ne pas « simplifier »
une règle sans avoir lu pourquoi elle existe.

Sommaire : [Flux à joindre](#un-flux-se-joint-dès-quil-ny-a-plus-de-boucle-dévénements) ·
[Root, sudo et stdin](#root-sudo-et-lentrée-standard) · [Modes de stream](#les-trois-modes-de-stream-à-ne-pas-fusionner) ·
[Historique](#historique-brique-24) · [Actions sensibles](#actions-sensibles) ·
[Supprimer un stockage](#supprimer-un-stockage--rm--rf-dans-une-stack-et-nulle-part-ailleurs) ·
[Formater un disque](#formater-un-disque--deux-mkfs-pas-un-de-plus) · [Fichier-clé LUKS](#fichier-clé-luks) ·
[Restauration](#restauration-brique-20) · [Mode fake](#mode-fake) · [Tests](#tests)

---

## Un flux se JOINT dès qu'il n'y a plus de boucle d'événements

(constaté le 27/07/2026)

`stream()` démarre un vrai QThread, et `handle.stop()` ne fait que *demander* l'arrêt : la
terminaison passe par `reader.done → thread.quit`, une connexion **queued vers le thread de
l'interface**. Sans boucle pour la délivrer, le thread tourne toujours quand l'objet est
détruit — et Qt tue le processus sur-le-champ (« QThread: Destroyed while thread is still
running », `qFatal` → **0xC0000409** sous Windows). Le symptôme est déroutant : « 1218 passed »
puis un code de sortie non nul, sans aucun test en échec, parce que le plantage arrive *après*
la fin des tests. Donc :

- dans l'interface, `stop()` reste la bonne réponse (elle ne bloque pas) ;
- **partout ailleurs — un test, la sortie du programme — c'est `handle.attendre_fin()`**
  (ou `ssh.attendre_fin_des_flux()` pour tout le registre, ce que fait `main.py` après
  `app.exec()`). Un test qui ouvre un flux le libère dans un `finally` ;
- ne jamais « régler » un code de sortie parasite en le forçant : chercher le thread. Le même
  piège vaut pour tout QThread, pas seulement ceux de `core/ssh.py`.

## Root, sudo, et l'entrée standard

(revu le 26/07/2026, étendu à toutes les briques le 27/07/2026)

Le compte SSH **n'est pas forcément root** : le supposer a cassé tous les gestes des briques
31/32, puis toute la page Disque. Règles :

- une commande qui écrit hors de Docker (`/etc`, `/var/lib/docker`, systemd, ufw, fail2ban)
  **ou qui touche un périphérique bloc** (`cryptsetup`, `mkfs`, `mount`, `umount`) s'écrit
  **avec `sudo` en tête** — c'est la vérité, et `confirm_action` la montre. Les commandes
  purement Docker n'en ont pas besoin : le groupe `docker` suffit ;
- `preparer_sudo` ne réécrit que le `sudo` de **début** de commande. Un script multi-lignes
  s'enveloppe donc en `sudo sh -c '<script>'`, jamais un `sudo` par ligne ;
- **`sudo -S` occupe stdin.** Un here-document ou un programme lu sur l'entrée standard y est
  donc incompatible : les programmes embarqués passent en argument (`python3 -c '<prog>'`).
  Même conflit que `psql -f -` (brique 21) et `crontab -` (brique 15) ;
- **sauf un cas, et un seul** : quand le programme lit lui-même un secret sur stdin
  (`cryptsetup --key-file=-`, brique 10), les deux se suivent sur la même entrée standard —
  `preparer_sudo(…, entree_programme=passphrase)` rend `"<mdp sudo>\n<repère>\n<passphrase>"`
  et lance le programme derrière un petit `sh` qui saute tout jusqu'au repère
  (`core.ssh.ENVELOPPE_ENTREE`, revu le 26/11/2026). Sans ce repère, quand sudo ne lit pas sa
  ligne (règle NOPASSWD, identifiants en cache), le mot de passe sudo devenait partie de la
  passphrase LUKS. Le mode fake retire l'enveloppe avant de chercher sa fixture. Ne pas
  généraliser : pour un script, c'est `sudo sh -c` qui reste la réponse ;
- **une lecture automatique ne demande jamais rien.** Un rafraîchissement de page qui appelle
  `preparer_sudo` fait surgir un dialogue modal tout seul (et bloque `--fake --smoke`) :
  utiliser `ui.helpers.sudo_si_disponible`, qui n'ouvre aucun dialogue et rend `(None, None)`
  quand root manque — la page affiche alors « indisponible », jamais un état faux. Le mot de
  passe se demande sur un **geste explicite** (bouton), et sert ensuite à tout le reste ;
- une **série** de gestes (routine, séquence de la page Disque) appelle `amorcer_sudo` AVANT
  de commencer : une invite au milieu d'une séquence déjà entamée est le pire moment ;
- `core/ssh.py` détecte le compte à la connexion (`id -u`, propriété `est_root`). Sur un
  compte déjà root, `preparer_sudo` ne demande aucun mot de passe ;
- **le mot de passe SSH EST le mot de passe sudo** dans le cas nominal (même compte Ubuntu) :
  à la connexion, `main_window` le réutilise via `ui.helpers.semer_mot_de_passe_sudo` — aucune
  seconde saisie, et aucun secret nouveau écrit nulle part. En authentification **par clé**, il
  n'y a rien à réutiliser : il est alors demandé une fois par session ;
- ce qu'on n'écrit pas sur le disque, et **pourquoi** (règle revue le 27/07/2026 — le critère
  n'est pas « c'est un mot de passe sudo » mais **« est-ce que ça donne PLUS que ce dont on
  dispose déjà ? »**) : en connexion par mot de passe, le coffre peut déjà contenir le mot de
  passe SSH, qui est le même secret — refuser d'y mettre le sudo serait une fausse sécurité,
  d'où la réutilisation ci-dessus. En connexion par clé, le coffre ne contient rien qui donne
  un shell : y écrire le mot de passe sudo ferait passer qui l'ouvre de rien à root, donc
  mémoire vive uniquement. Ne pas « simplifier » cette asymétrie : elle est le raisonnement ;
- le mot de passe sudo est gardé en **mémoire vive**, vidé dès que l'état SSH quitte
  « connecté », ce qui couvre aussi le changement de profil :
  `ui.helpers.oublier_mot_de_passe_sudo`, appelée depuis `main_window` et nulle part ailleurs ;
- **un mot de passe refusé est oublié automatiquement.** `core.ssh.est_refus_sudo(cmd, texte)`
  reconnaît le refus de `sudo -S` (messages VO et français) et `SshService` émet
  `sudo_refuse` ; `main_window` vide alors la mémoire, appelle `bloquer_semis_sudo` (ce
  serveur ne veut pas du mot de passe de connexion : ne pas le rejouer indéfiniment) et le dit
  **une seule fois**. Sans cela, une faute de frappe condamne la session : le mauvais mot de
  passe reste en mémoire et toutes les actions root échouent ensuite sans explication. La
  détection exige `sudo -S` dans la commande — sinon la sortie d'un autre programme (un `psql`
  qui refuse une connexion) ferait oublier un mot de passe valide. Réglages → « Droits root
  (sudo) » permet aussi de le saisir d'avance ou de l'oublier à la main.

## Les trois modes de `stream`, à ne pas fusionner

Par défaut : pty simple (suivis, sorties verbeuses). Avec `input_data` (brique 22) : **sans
pty** — l'appli écrit le secret avant que `sudo` n'ait pu couper l'écho, un pty le ré-afficherait
dans le flux. Avec `interactif=True` (brique 23) : **pty obligatoire**, la saisie arrive au fil
de l'eau via `StreamHandle.send()` et c'est le programme distant qui coupe l'écho lui-même. Les
deux derniers s'excluent (`ValueError`) : les unifier réintroduirait la fuite. Les saisies ne
sont jamais journalisées, seulement leur longueur.

## Historique (brique 24)

Le journal (`core/journal.py`) est technique et vidé à chaque lancement ; l'**historique** garde
les faits marquants, datés, dans un fichier par profil. Une page trace son résultat **au moment
où il est connu** par `services.evenement(source, titre, niveau, detail)` (niveaux : `info` /
`reussite` / `probleme`, pas de quatrième). Accès défensif —
`getattr(self._services, "evenement", None)` — pour qu'un socle sans historique ne casse rien.
**Un événement ne contient JAMAIS de commande brute ni de sortie serveur** : seulement un
libellé rédigé. C'est ce qui garantit qu'aucun mot de passe (sudo, LUKS, Postgres) ne se
retrouve dans un fichier persistant ; `ajouter` ne filtre rien, la responsabilité est à
l'appelant. L'historique est purement informatif : aucune action, aucune écriture distante.

## Actions sensibles

Tout ce qui modifie le serveur (stop/restart, update, suppression de fichier de sauvegarde,
prune) passe par `ui.helpers.confirm_action(...)` qui affiche la commande shell exacte.
Commandes interdites : `docker system prune`, `rm -r` — leur périmètre n'est pas borné à des
objets que Docker connaît, donc rien ne les empêche de toucher plus que prévu.
`docker volume prune` fait exception, **et seulement lui** (règle revue le 20/08/2026, à la
demande de Yannis) : Docker refuse de son propre chef un volume encore rattaché à un conteneur,
ce qui borne le pire cas à un volume anonyme orphelin — un bouton dédié du tableau de bord peut
donc l'exposer, toujours derrière `confirm_action`. Cette exception ne vaut que pour le code de
l'appli : dans les boutons personnalisés (`core/services_perso.py`) et les parcours
pédagogiques, les trois commandes restent interdites — quelqu'un qui en est à taper lui-même un
prune n'a plus besoin d'un logiciel d'apprentissage, il a besoin d'un terminal.

**Parcours : une fenêtre seulement pour un vrai risque** (règle du 02/01/2027, choisie par
Yannis). Dans un parcours, chaque commande est montrée AVANT le clic (onglet « Ce que l'appli va
faire ») et pendant (console) : c'est là que vaut « commande exacte affichée ». La fenêtre de
confirmation (`sensible=True`) est réservée aux étapes qui peuvent couper l'accès au serveur,
interrompre un service ou se rattrapent mal ; elle dit le risque (`consequence`) et le retour
arrière (`retour`), la commande y est repliée, à un clic. Les autres étapes, coffre compris, ont à
la place une vraie vérification après coup. Raison : une fenêtre sur chaque écriture n'est plus
lue au bout de quelques clics, et celle qui comptait passe inaperçue.

## Supprimer un stockage : `rm -rf` dans une stack, et nulle part ailleurs

(règle du 28/09/2026, à la demande de Yannis)

L'explorateur de stockage de la vue Applications (`modules/applications_v1.py`) garde son
bouton « Supprimer » : pour un débutant, un geste accompagné vaut mieux qu'un `rm` tapé seul
dans un terminal. Mais un dossier de l'hôte n'y est supprimable qu'**à l'intérieur** du dossier
d'une stack (`<stacks_dir>/<stack>/…`, jamais la stack elle-même) — `motif_suppression_refusee`
l'explique à l'écran sinon — et jamais tant qu'un conteneur **en marche** monte ce dossier, un
parent ou un sous-dossier (message pédagogique : arrêter l'application d'abord). Ces gardes sont
**rejouées côté serveur dans la même commande** (`realpath -e` identique au chemin demandé,
zone, conteneurs en marche), puis confirmation + saisie. Un volume Docker passe par
`docker volume rm`, que Docker refuse de lui-même pour un volume encore rattaché. Hors de ce
cas, `rm -r` reste interdit.

Depuis le 27/11/2026 (avec l'accord de Yannis), l'explorateur peut aussi supprimer un **dossier
vide** (`rmdir`, jamais `rm -r`) et plusieurs éléments d'un coup, dans les mêmes zones que la
suppression d'un fichier (dossier d'une stack, ou disque de données ouvert en écriture depuis
Stockage → Disques). Chaque élément repasse par ses gardes côté serveur ; un dossier qui
contient quoi que ce soit (fichiers cachés compris) est refusé, et la série s'arrête au premier
refus.

## Formater un disque : deux endroits, pas un de plus

(règle du 27/09/2026, brique 77 ; revue le même jour pour la brique 10 ; élargie le 26/11/2026
avec l'accord de Yannis)

Deux endroits formatent, et seulement eux :

- la page Sauvegardes → Où vont les copies (brique 10, `modules/disque.py`) : le disque de sauvegarde,
  chiffré OU en clair, avec un conseil calculé, derrière EFFACER (ou la saisie du nom du disque
  s'il porte quelque chose et n'est pas la destination actuelle). Depuis le 21/12/2026, mêmes
  refus que l'onglet Disques (`garde_formatage`) plus « disque chiffré comme disque de
  données », et même commande d'effacement (`build_formater_cmd`) ;
- l'onglet Disques de la page Stockage (`modules/stockage_disques.py`,
  `core/montages.build_formater_cmd`) : n'importe quel disque qui n'est pas le disque système —
  vierge, de données, ou même le disque attendu comme disque de sauvegarde —, en clair (conseillé)
  ou chiffré LUKS2. Un **simple avertissement** (commande exacte + ce qui sera perdu) pour un
  disque vierge ou de données ; la **saisie du nom du disque** en plus pour le disque de
  sauvegarde.

Toujours refusés, par la garde de l'appli (`garde_formatage`) : le disque système, un disque
monté, un disque dont un volume chiffré est ouvert, un disque qui sert à un ensemble actif
(LVM, RAID…), un disque encore déclaré dans `/etc/fstab` ou `/etc/crypttab` (toutes les
écritures de crypttab : `UUID=`, `/dev/disk/by-uuid/`, `LABEL=`, chemin ; la ligne survivrait et
viserait un UUID disparu — on le retire d'abord du démarrage). Un disque chiffré **verrouillé**
ne laisse pas voir son système de fichiers : les lignes de fstab « orphelines » sont alors
montrées dans l'avertissement et la saisie du nom devient obligatoire. `/etc/crypttab` illisible
vaut refus pour un disque chiffré (jamais « vide »). La garde est **rejouée
côté serveur dans la même commande** : même taille à l'octet près, même numéro de série, mêmes
UUID que ceux vus au scan (`uuids_du_disque` : ce qui distingue deux disques sans série), rien
de monté, aucun volume chiffré ouvert, rien d'autre que disque / partitions, et (chiffré) nom
de volume `/dev/mapper/…` libre — le disque peut avoir changé depuis le scan. Puis `wipefs -a` sur chaque partition et sur le disque (il efface aussi la
copie de secours de la table GPT que `mkfs` laisserait), et `mkfs.ext4` ou `cryptsetup
luksFormat` sur le disque ENTIER, sans table de partitions. Jamais `mkfs -F` ni `dd`. La
passphrase LUKS passe sur l'entrée standard (`--key-file=-`, après le mot de passe sudo,
`preparer_sudo(entree_programme=…)`), jamais en argument. Un disque de données chiffré est
reconnu par son UUID LUKS, retenu dans la clé de profil `disques_donnees_chiffres` (sans
secret) **juste après le chiffrement**, avant les étapes suivantes ; tout autre disque chiffré
reste présumé « de sauvegarde ». Reformater le disque de sauvegarde oublie aussitôt ce qui le
désignait (`backup_target_source`, `crypt_luks_uuid`) et le dit dans l'historique ; le type de
destination est gardé, pour que les sauvegardes échouent franchement au lieu de partir ailleurs.

`/etc/fstab` et `/etc/crypttab` ne s'écrivent que par le moteur de l'éditeur (brique 70 :
empreinte, `.bak`, validateur `findmnt --verify` pour fstab), et une ligne n'est jamais
supprimée, seulement commentée. `_INTERDITS` des parcours reste inchangé.

## Docker attend les disques

(26/11/2026, choix de Yannis)

L'onglet Disques peut faire attendre Docker sur un disque de données déclaré dans fstab (sous
/mnt ou /srv) : un seul fichier, `/etc/systemd/system/docker.service.d/gestionnaire-disques.conf`
(`RequiresMountsFor=`), que l'appli réécrit en entier (fichier temporaire, `mv`, puis
`daemon-reload`) et ne supprime jamais ; elle ne touche à aucun autre complément de
docker.service. Effet voulu : si un disque attendu manque, **Docker ne démarre pas du tout**,
plutôt que des applications qui écrivent dans le dossier vide du disque système. Le réglage ne
redémarre pas Docker ; « Démarrer Docker » (`systemctl start`) se propose seulement quand tous
les disques attendus sont montés. Un point retiré de fstab n'est plus attendu (systemd n'a plus
de montage à attendre) et sort de la liste à la prochaine écriture.

## Éjecter un disque, déplacer la médiathèque

(26/11/2026, choix de Yannis)

**Démonter** (tout démontage gardé, `build_safe_umount_cmd`, 21/12/2026) : après le `umount`,
le disque est cherché dans les montages de tous les processus ; un conteneur qui le garde
(il continuerait d'y écrire sans qu'on le voie) fait remonter le disque et refuser.

**Explorer** un disque de données en écriture : refusé (lecture seule) s'il porte aussi Docker,
un volume Docker, la destination des sauvegardes ou un autre disque monté dedans.

**Éjecter** (onglet Disques, disque de données ou vierge externe seulement) : démonter, refermer
le volume chiffré, `sync`, puis `udisksctl power-off` ou `/sys/block/sdX/device/delete`. La
dernière commande rejoue la garde d'identité du formatage. Refusé si une application en marche
utilise le disque, ou s'il est déclaré au démarrage sans `nofail`.

**Déplacer la médiathèque** (`core/mediatheque.py`) : COPIER, jamais déplacer ni supprimer.
`rsync -aHAX` sans `--delete` ni `--remove-source-files`, lancé par `systemd-run` (unité
transitoire `gs-mediatheque`, code de fin dans `/run`) pour survivre à une coupure SSH ; arrivée
= `<disque de données monté>/mediatheque`, absente ou vide (sauf reprise d'une copie lancée par
l'appli). Si la médiathèque est sous un point déclaré dans fstab, ce disque doit être monté pour
copier ET pour vérifier (sinon une source vide « vérifie » tout). Avant de basculer : simulation `rsync -n` sans aucun écart. La bascule ne touche que
le(s) compose et le `.env` des stacks qui montent la médiathèque, copie
`.avant-deplacement-mediatheque` d'abord, et seulement `<source>/`, `<source>:` ou `<source>` en
fin de ligne. L'ancienne médiathèque reste intacte : l'utilisateur la supprime lui-même. Le
déplacement en cours est retenu dans le profil (`mediatheque_deplacement`), le nouveau chemin
aussi (`mediatheque_dir`, repris par `__MEDIATHEQUE_DIR__` dans les parcours).

**Remplacer un disque de données** (même module, même unité `gs-mediatheque`) : le nouveau disque
est monté pour la session seulement (pas chiffré), sur un point distinct, ni dans l'ancien ni
l'inverse. Copie de toute la racine (arrivée vide sauf `lost+found`, ancien point vérifié monté),
vérification `rsync -n`, démontage des deux, puis par l'éditeur de fstab : l'ancienne ligne
COMMENTÉE, la nouvelle (UUID, `nofail`) au même point, preuve par `mount <point>`. Enfin
`systemctl start docker.service` puis `docker start` des conteneurs arrêtés. Aucun compose ne
change ; l'ancien disque n'est jamais effacé. Abandon : l'ancien est remonté par sa ligne.

## Fichier-clé LUKS

(révision du 27/09/2026 de la brique 10)

Un disque de sauvegarde chiffré peut s'ouvrir seul au démarrage grâce à un fichier-clé
(`/etc/cryptsetup-keys.d/<mapper>.key`, 400, jamais écrasé) déclaré dans `/etc/crypttab` —
**uniquement sur un système lui-même chiffré** : la clé n'est alors lisible qu'une fois le
système déverrouillé (dropbear ou clavier). Sur un système en clair, ce serait un chiffrement de
façade : le bouton n'existe pas, et la méthode refuse. La passphrase d'origine reste TOUJOURS
valable (`luksAddKey` ajoute un emplacement, n'en retire aucun) : c'est elle qui ouvre le disque
sur une autre machine si le serveur disparaît. Corollaire : « la racine est-elle chiffrée ? » ne
se lit plus dans `/etc/crypttab` (qui peut ne porter que le disque de sauvegarde) mais dans la
chaîne `lsblk -s` de « / » — `core.redemarrage.CONDITION_RACINE_CHIFFREE`, partagée par la carte
Redémarrer (44) et le chapitre dropbear (45).

## Coffre hors-site : effacer des versions, seulement sur le second serveur

Le coffre (Restic + rest-server en `--append-only`) n'oublie des versions qu'à un seul endroit :
le script de nettoyage du **second serveur** (`core/coffre_scripts.generer_script_nettoyage`,
lancé en root par `/etc/cron.d/gestionnaire-serveur-coffre`), qui lit le dépôt sur disque, hors
de rest-server. C'est le seul `forget --prune` du programme (`cr.build_nettoyage_cmd`) ;
la seule autre exception est décrite plus bas (« Écarter », sans `--prune`).
- Côté **principal**, `forget`, `prune`, `--remove-all`, `--delete…` et `rm -r…` sont refusés
  mot par mot (`cr.verifier_commande_principal`), commande par commande ET sur le script de
  nuit entier (`cs.verifier_script_principal`) ; les arguments de restic refusent en plus
  `key`, `rewrite`, `tag`, `repair` et `migrate` (`cr._arguments`). Et l'append-only du second
  serveur refuse de toute façon d'effacer : une clé volée sur le principal ne peut qu'ajouter.
  Seule exception, l'essai du parcours, qui VÉRIFIE qu'un `forget` est bien refusé.
- Rétention par durée (`--keep-within-*`, groupée par hôte, chemins et étiquette), jamais par
  nombre : en ajout seul, de fausses versions datées dans le futur ou en rafale pourraient
  sinon pousser les vraies dehors. Le nettoyage repère ces anomalies (filtre jq, `jq`
  obligatoire sur le second serveur) et se **suspend** au lieu d'effacer (code 2).
- **Seconde exception, bornée : « Écarter les versions datées dans le futur »** (page « Coffre
  reçu », connectée au second serveur seulement, `core/coffre_recu.build_ecarter_cmd`). Un
  `forget` par identifiant, **sans `--prune`** (la place se libère au nettoyage suivant), limité
  aux versions que la page juge datées dans le futur (`versions_futures`, même tolérance que le
  nettoyage). Identifiants hexadécimaux validés un par un, jamais de politique de rétention,
  `confirm_action` avec la liste des versions, sous le verrou du nettoyage (`nettoyage.lock`,
  code 75 s'il tourne). La liste et les anomalies lues par la page sont réécrites aussitôt
  après.
- **Troisième exception, bornée : « Supprimer les versions d'une application… »** (même page, même
  serveur, `core/coffre_recu.build_supprimer_application_cmd`). Un `forget` par identifiant, sans
  `--prune` ni politique de rétention, de toutes les versions d'UNE application que le principal
  **n'envoie plus**. La dernière liste des applications rangée au coffre est relue sous le verrou,
  juste avant l'oubli : application encore dedans (code 47) ou liste invérifiable (code 48, `jq`
  compris) = rien n'est supprimé. Refus aussi s'il y a des versions datées dans le futur (la
  « dernière » liste pourrait en être une). `confirm_action`, puis nom de l'application à saisir ;
  définitif. Aucun autre geste de la page n'efface de version.
- La page « Coffre hors-site » ne restaure rien. **Rapatrier n'est pas restaurer** : « Rapatrier cette version… »
  (page « Coffre hors-site », `core/coffre_rapatriement.py`) lit une version par le tunnel
  (`dump`, `stats` : lecture seule, jamais d'écriture dans le dépôt) et en fait UN fichier,
  `<destination>/coffre-rapatrie/coffre-<élément>_<date>.gsbackup` (format des autres sauvegardes,
  compose et `.env` en plus), écrit d'une traite dans un dossier caché (jamais deux fois la place)
  puis renommé, sans jamais écraser un fichier existant, sous le
  verrou de l'envoi de nuit (code 75). Le paquet porte l'identifiant `coffre-<élément>` :
  son ouverture ne remplace donc jamais la source de l'ancien système. Ses chemins déclarés sont ceux
  de la VERSION, jamais ceux des réglages actuels (la sauvegarde de sécurité d'une restauration
  copie les chemins déclarés) ; s'ils diffèrent, ou si le paquet ne porte qu'une des bases de
  l'élément, l'identifiant reçoit un suffixe propre. La page Restauration le
  liste directement : ouvert, il est lu SUR PLACE (chemin `<paquet>.gsbackup/<membre>`,
  `core/backup_manifest.separer_membre`), sans extraction ; chaque fichier est comparé à son
  empreinte avant tout test ou toute restauration, avec toutes les gardes (règle ci-dessous).
  Compose et `.env` : question à part, confirmation à part, fichiers actuels gardés en `.bak`,
  application jamais démarrée. Aucune rotation ne touche `coffre-rapatrie/` (ce n'est le dossier
  d'aucune source). « Importer une ancienne version rapatriée… » ne sert plus qu'aux dossiers
  d'avant le 21/12/2026.

- **Versions de rest-server et de restic** (`core/coffre_mise_a_jour.py`, cartes de
  `modules/coffre_versions_ui.py`, 27/12/2026). Elles sont fixées dans `core/coffre_restic.py` ;
  leur compose et leurs scripts vivent dans le dossier du coffre, ni Dockge ni la page Mises à
  jour ne les voient. Changer la constante ne met rien à jour : la carte « Versions du coffre »
  (page « Coffre reçu ») et la carte « Version de restic » (page « Coffre hors-site ») le font.
  Règles : on n'avance que vers la version validée, jamais en arrière (une appli en retard ne
  propose rien) ; « Chercher une version plus récente » informe seulement, avec le lien des notes
  de version. Chaque nouvelle `IMAGE_REST_SERVER` a sa phrase dans `NOTES_VALIDEES` (test). Copie
  `*.precedent` avant toute réécriture ; jamais `.htpasswd`, mot de passe, dépôt ni `down`. Côté
  second serveur : verrou du nettoyage (75) et aucun processus du compte du tunnel (76, accès du
  principal en cours) ; l'image est téléchargée AVANT tout changement (80 = rien n'a changé) ; le
  compose est réécrit par `ci.compose_rest_server`, puis vérifié (en marche, bonne image,
  `--append-only` ET `--private-repos` dans `OPTIONS` ET sur la ligne de commande du programme
  qui tourne, `docker top -o pid,args`, sortie lue entière, sans filtre ; sans réponse de `docker top`, la réussite dit que seule
  « Vérifier la liaison » le prouve), sinon l'ancien est remis tout seul (81). Le script de
  nettoyage ne change que d'étiquette de restic (`sed`). Côté principal : verrou du coffre (75),
  image d'abord (80 = rien n'a changé), binaire seulement s'il n'est pas déjà à la version
  validée (sinon une mise à jour relancée écraserait `restic.precedent`), par
  `ci.script_installer_binaire` (empreinte), script de nuit régénéré (`ci.installer_envoi`),
  puis l'essai de liaison ; la page annonce ce geste à la fermeture et au changement de serveur
  (`geste_en_cours`). Retour en arrière : la copie gardée, revérifiée (protections présentes
  pour le récepteur) ; pour le récepteur, le compose d'avant le retour est gardé
  (`compose.yaml.apres`) et remis si la copie ne repart pas (87), 85 seulement si aucun ne
  repart. Autres gardes (relecture des points faibles) : `pgrep` absent = refus (89) ; le
  compose n'est réécrit que s'il monte `$D/donnees` et que le conteneur en marche aussi (90 :
  le réécrire ferait repartir le récepteur sur un dossier vide) ; l'ancien compose remis après
  un échec est revérifié (88 si lui non plus ne passe pas) ; « Revenir » n'est proposé que vers
  une version plus ANCIENNE. Écart entre les deux serveurs : la page « Coffre reçu » compare le
  restic du nettoyage à celui du dernier envoi (`program_version` de la liste des versions).

- **Restaurer directement depuis le coffre** (page Restauration seulement,
  `core/coffre_sur_place.py`) : une application à la fois, sans copie intermédiaire. Quatre règles
  du projet y sont ADAPTÉES, et nulle part ailleurs :
  - la sauvegarde de sécurité est un envoi au coffre (étiquette `avant-restauration`), fait
    application arrêtée ; échec, même partiel (code 3 de restic) = rien n'est restauré. Elle
    n'est sautée que dans deux cas : restauration coupée en route SANS redémarrage de
    l'application depuis (sinon la marque est ignorée), ou application réinstallée dont TOUS
    les dossiers et toutes les bases sont vides (`envoi_prealable`). Dans le doute, elle part ;
  - ces états sont tous gardés au coffre 30 jours après le plus récent de leur série
    (`--keep-tag` puis second `forget` du nettoyage) : la règle « un par jour » perdrait le
    premier de deux restaurations du même jour ;
  - `restic restore --delete` est admis dans les seules commandes reconnues au caractère près
    (`verifier_script`) : dossiers de la version (`--include` de chacun), et fichiers bruts d'une
    base (`--include` de son dossier de données, pris dans `DOSSIERS_BASE`) ; `--delete` reste
    refusé partout ailleurs. Refus si un dossier n'est pas dans un volume inscriptible ou si des
    fichiers d'un montage imbriqué seraient supprimés. Un dossier vide ou absent alors que la
    version y a des fichiers (disque débranché ?) est soumis à une question à part, « Non » par
    défaut ;
  - une base qui ne répond pas (réseau ou socket, attente prolongée tant qu'elle démarre) ou dont
    le dump échoue part en fichiers bruts (`fichiers-bruts`, `base:<conteneur>`). Son dossier
    n'est vidé (`find -mindepth 1 -delete`, jamais hors de `DOSSIERS_BASE`) que si l'utilisateur
    l'a autorisé à la confirmation ; sinon rien n'est restauré (code 44). Ces fichiers bruts se
    remettent par le même geste, version « état avant une restauration » ;
  - le script prend aussi le verrou de la sauvegarde automatique locale (code 45 si elle tourne),
    arrête l'application telle qu'elle est au lancement (`docker stop -t 60`), et passe
    `restart: always` à `unless-stopped` le temps de la restauration ;
  - coupée en pleine restauration, l'application RESTE ARRÊTÉE (au lieu d'être relancée) : marque
    `sur-place-inacheve-<élément>`, l'envoi de nuit la saute, la reprise ne refait pas de filet.
  Un essai à blanc (volumes en lecture seule) mesure les changements et la place AVANT la double
  confirmation et la saisie. Une base partagée par deux applications du coffre est refusée ; les
  bases que contient le serveur de bases sont listées dans la confirmation. MariaDB : les bases
  que le dump recrée sont supprimées avant le rechargement. Serveur vide : compose et `.env`
  remis, conteneurs créés SANS démarrer, puis le même geste, confirmé à part.
  Conteneurs présents mais compose disparu : compose et `.env` sont remis d'abord (confirmation à
  part), sans recréer les conteneurs ; un compose absent ou vide dans l'archive arrête tout.
- **Supprimer une version rapatriée** (carte « Versions rapatriées », `core/coffre_paquets.py`) :
  jamais automatique, une seule à la fois, `confirm_action`, sous le verrou du coffre. Pas de
  `rm -r` : le seul fichier `.gsbackup` choisi (nom exact) ou, ancien format, les fichiers que le
  rapatriement écrivait (noms exacts, à la date du
  dossier), directement dans `coffre-rapatrie/coffre-…` ; tout autre contenu
  (sous-dossier, lien, fichier inconnu, deux dates) fait refuser l'ensemble. Le dépôt du coffre
  et les copies importées ne sont pas touchés.
- **Mot de passe du coffre** : le remplacer par un autre rend les versions illisibles. Un mot de
  passe saisi va dans un fichier d'essai (`mdp-depot.essai`), et c'est le script serveur qui a
  ouvert le dépôt avec lui qui le met à sa place définitive. Si un dépôt existe déjà sur le
  second serveur, le mot de passe du principal est vérifié AVANT d'être recopié là-bas. Seul le
  code 12 de restic accuse le mot de passe.
- **Un seul accès au coffre à la fois** : tout script qui ouvre le tunnel prend le verrou
  `envoi.lock` (code 75 sinon), car ouvrir un tunnel referme celui qui est ouvert. L'envoi de
  nuit, lui, attend jusqu'à 2 h, puis note la nuit sautée.
- **Liste des applications** (`elements.json`, aucun secret) : envoyée au coffre à chaque envoi
  (étiquette `source:liste-du-coffre`, identifiant réservé), proposée au rebranchement et depuis
  la page. Un élément déjà réglé n'est jamais remplacé par celui de la liste.
- **Bases d'une application** (`core/coffre_bases.py`) : trouvées dans sa stack à partir du
  conteneur choisi. Seuls les NOMS des variables sortent du serveur, jamais leurs valeurs. Une
  base d'une autre stack est signalée, jamais ajoutée d'office (elle peut être partagée). Valider
  la fenêtre essaie de lire la base (commande de l'envoi, sans les données) ; un échec s'explique
  par une phrase rédigée, sans la sortie du serveur.
- **Compose et .env** sont lus par un conteneur jetable (dossier monté en lecture seule, sans
  réseau) : un `.env` appartenant à root n'est pas lisible par le compte SSH.

## Restauration (brique 20)

**Interdite en automatique** : jamais de cron, de routine, ni d'aucun déclenchement autre qu'un
clic explicite. Autorisée **uniquement** depuis la page Restauration, avec contrôle d'intégrité
préalable, **sauvegarde de sécurité obligatoire**, double confirmation et saisie manuelle.
Depuis le coffre hors-site, cette sauvegarde est un envoi au coffre (section précédente).
`docker compose down -v` est autorisé **uniquement** sur le projet temporaire de test de
restauration (préfixe dédié, vérifié par une garde). Le **test complet** (`core/essai_restauration.py`) monte sous ce même préfixe une
copie de l'application avec les fichiers compose de la vraie stack plus une surcharge
(`!reset`/`!override`, Compose 2.24.4 minimum) : aucun port, réseau interne sans accès au
serveur (`inhibit_ipv4`, contrôlé avant tout démarrage), étiquettes et privilèges retirés,
limite de mémoire par service, aucun dossier de la vraie stack en écriture, jamais un socket
ni un dossier système ou contenant un socket. Son nettoyage n'utilise **jamais** `docker
compose` : seulement `docker rm -f` / `volume rm` / `network rm` des objets portant
l'étiquette du projet de test (conteneurs jetables compris). Un nettoyage différé, détaché
sur le serveur, rattrape une coupure : il supprime la copie après une heure sans aucun
processus qui la nomme (`INACTIVITE_FILET_S`), jamais pendant un long dépliage ; la page
signale les copies restées et dit si ce nettoyage tourne. Après une restauration, l'appli doit
toujours rappeler à l'utilisateur d'aller **vérifier lui-même** que le service fonctionne (voir
brique 20).

## Mode fake

(périmètre revu le 24/07/2026)

Le mode `--fake` n'est plus là pour *démontrer* l'appli (personne ne clique dedans : l'appli
tourne contre le vrai serveur), mais pour la **faire tourner automatiquement**. C'est le seul
dispositif qui construit les widgets Qt avec des données réelles — `pytest` n'en instancie
aucun, par convention. Un `--fake --smoke` attrape donc ce que rien d'autre n'attrape : page qui
ne se construit pas, parsing qui explose, `None` déréférencé dans un remplissage d'arbre.
(`--smoke` **sans** `--fake` ne construirait que des pages vides : c'est le couple qui a de la
valeur.)

**Obligatoire** : toute nouvelle commande serveur a *une* réponse factice — fichier dans
`fixtures/` + entrée (regex → fichier, code retour) dans la table de `FakeSshService`. Même
minimale, même générique : le but est que rien ne plante.

**Plus obligatoire** : rendre la page « pleinement démontrable » en `--fake`. Les fixtures
scénarisées, jeux d'état et scénarios de panne se décident au cas par cas, et seulement
s'ils servent. On peut même renoncer au fake, en le motivant (précédent : brique 23).

**Mieux qu'une démo** : quand une fonctionnalité a besoin de sorties riches (cas de panne,
seuils, formats de date), **faire consommer ces mêmes fichiers par `pytest`** plutôt que par
l'œil. Même travail d'écriture, valeur bien supérieure, et ça ne se dégrade pas avec le temps.

**Piège** : une fixture qui dérive de la réalité est pire que pas de fixture — elle fait passer
au vert ce qui échouera sur le vrai serveur. En cas de doute sur une sortie, préférer une
fixture courte et sûre à une longue et inventée.

## Tests

pytest sur la logique sans Qt (parsing `docker_api`, construction de commandes, config). Pas de
tests de widgets Qt. Avant de conclure un travail : `pytest` vert **et**
`python main.py --fake --smoke` code 0. « Vert » veut dire **code de sortie 0**, pas seulement
« N passed » : lire les deux (voir la règle sur les flux à joindre, plus haut).
