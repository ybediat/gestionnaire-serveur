# Brique 70 — Éditer un fichier du serveur

> Écrite **après** réalisation (06/09/2026), à la demande de Yannis : le travail
> a été cadré en mode plan, cette fiche garde ce qui compte pour la suite.
>
> Livré : `core/edition_fichier.py` (pur, testé), `ui/editeur_fichier.py` (le
> dialogue), un `resume=` au journal dans `core/ssh.py`, un bouton dans la
> Console, un champ `chemin_serveur` sur `BlocAColler`, deux fixtures `--fake`,
> `tests/test_edition_fichier.py` (43 tests). Puis, sur demande de Yannis dans la
> foulée : le `uploads.ini` monté d'office dans la recette WordPress.

## Pourquoi

Yannis a dû ouvrir une session SSH à la main pour créer un `uploads.ini` de
trois lignes (limite d'envoi de WordPress). La Console de l'appli refuse `nano`
et `vim` — à raison : ces programmes dessinent leur écran par déplacements du
curseur, qu'un `QPlainTextEdit` ne sait pas rendre ; les afficher voudrait dire
écrire un émulateur de terminal. Le refus était juste, **l'alternative
manquait** : un débutant se retrouvait renvoyé hors de l'appli au premier
fichier de configuration à créer.

## Décisions

- **Un dialogue, pas une page.** Pas de navigateur de fichiers : un chemin, un
  contenu. Une page « Fichiers » reste une brique à part si le besoin se
  confirme.
- **Deux portes d'entrée**, pas de lien `editer:` générique (le mécanisme reste
  ouvert dans `_on_lien_clique` si on le veut un jour).
- **On avertit, on ne bloque pas** — l'éditeur prolonge la Console, qui assume le
  « zéro friction » (brique 11). `motif_prudence` affiche un bandeau sur
  `/etc/fstab`, `sudoers`, `sshd_config`, `authorized_keys`, `hosts`… et laisse
  passer. Bloquer enverrait l'utilisateur le faire en SSH, sans filet.
- **On n'écrase jamais en douce.** Si le fichier existe, c'est SON contenu qui
  s'affiche — le contenu proposé par un parcours attend derrière un bouton.
- La recette WordPress (`parcours/catalogue.py`) devait rester hors périmètre ;
  Yannis a demandé de la corriger dans la foulée (voir plus bas).

## Le contrat du script d'écriture (à ne pas « simplifier »)

Le contenu du fichier part **en argument**, dans un heredoc placé DANS le
`sudo sh -c '…'` — jamais sur l'entrée standard, que `sudo -S` occupe déjà
(CLAUDE.md, « Root, sudo, et l'entrée standard »). Même patron que
`core/cles_ssh.py` et `core.parcours.commande_ecrire_fichier_sudo`.
`test_le_heredoc_est_dans_le_sh_c_pas_sur_l_entree_standard` verrouille ce point.

Quatre gardes, dans l'ordre du script :

1. **empreinte re-vérifiée** — le `sha256sum` vu à l'ouverture est recalculé
   côté serveur avant d'écrire ; s'il a changé, sortie `CHANGE|…` et rien n'est
   touché. Un fichier neuf a sa variante : il ne doit pas avoir été créé
   entre-temps ;
2. **sauvegarde horodatée** `cp -p` vers `<fichier>.bak-<ts>`, jamais supprimée ;
3. **écriture atomique** — temporaire dans le MÊME dossier puis `mv` ;
4. **droits repris, jamais inventés** — `chmod`/`chown --reference` sur le
   fichier existant, sur le **dossier parent** quand il est neuf. Sans ça, un
   fichier créé en root est illisible par un conteneur qui tourne en
   `www-data` : c'est exactement le cas `uploads.ini` qui a motivé la brique. Un
   fichier neuf naît en 644, ou 600 s'il s'appelle `.env` ou commence par un
   point (il porte alors probablement un secret).

Le dossier parent absent est **dit**, pas créé (`mkdir` volontairement absent).

## Le `resume=` du journal, et ce qu'il débloque

`SshService.run/run_async` (et leurs jumeaux factices) acceptent désormais
`resume=` : la ligne tracée au journal remplace la commande. Nécessaire ici,
puisque la commande CONTIENT le fichier — un `.env` édité afficherait ses mots
de passe dans le dock Journal.

C'est précisément la limite qui avait fait écarter **copyparty** en brique 69
(« son mot de passe admin vit dans un fichier de config, que l'appli ne peut pas
écrire »). Elle n'est plus une fatalité : une étape de parcours qui doit déposer
un fichier porteur de secret peut passer par ce mécanisme. La décision SFTPGo
n'est pas rouverte pour autant — elle tient sur d'autres arguments (quota natif,
assistant dans le navigateur).

Côté **historique** (brique 24), on ne trace que le fait :
`Fichier modifié : <chemin>`. Jamais de contenu, jamais de commande.

## Pièges rencontrés

- **`~` refusé, et c'est délibéré.** Cité par `shlex.quote` il ne s'étend plus ;
  non cité, il désigne le HOME de **root** dès qu'on passe par `sudo sh -c` —
  on écrirait alors un autre fichier que celui affiché. Les deux erreurs sont
  muettes à l'écran : mieux vaut un refus explicite (même piège qu'en brique 59).
- **`shlex.quote` ne quote que si nécessaire** : un SHA hexadécimal ou un chemin
  sans espace ressortent nus. Les tests qui cherchaient `'<sha>'` étaient faux,
  pas le code.
- **Plafond 256 Kio**, lecture comme écriture : le contenu passant en `argv`,
  c'est `ARG_MAX` qui trancherait sans prévenir au-delà.
- **CRLF** : on édite depuis Windows. Tout est ramené en LF, et l'utilisateur en
  est informé plutôt que de découvrir un `key = value\r` incompris par son
  programme.
- **Le séparateur `DEBUT`** dans la réponse de lecture n'est pas décoratif : un
  `.env` peut contenir une ligne `SHA|…`, qui serait relue comme un en-tête et
  tronquerait le fichier à l'affichage — donc à l'enregistrement.
- **Le bouton de la Console suit `_set_busy`** : sans ça, il restait ouvrable
  alors que le portillon du coffre (mot de passe maître) n'était pas franchi.
- **`clicked` livre un booléen** : sans lambda, il arrivait dans le paramètre
  `sudo` / `chemin`.

## Critères d'acceptation (vérifiés le 06/09/2026)

- `pytest` : 2176 passed, **code de sortie 0** ;
- `python main.py --fake --smoke` : **code 0** ;
- déroulé manuel en `--fake` (script jetable) : ouverture → contenu affiché et
  empreinte retenue, enregistrement → succès et empreinte rafraîchie, second
  enregistrement sans modification → « rien à enregistrer » ;
- l'étape WordPress (voir plus bas) reste verte en `--fake` :
  `test_chaque_etape_se_deroule_jusqu_au_vert_en_fake` exécute sa nouvelle
  commande d'écriture et exige un code 0.

**Reste à valider sur le vrai serveur** (c'est à Yannis) : créer `uploads.ini`
dans la stack WordPress depuis le dialogue, puis vérifier la présence du
`.bak-<ts>`, les droits du fichier créé, et que le conteneur le lit bien.

## Le trou d'origine, bouché : `uploads.ini` dans la recette WordPress

`parcours/catalogue.py`, étape `wordpress`. PHP limite les envois à **2 Mo** par
défaut : la médiathèque refuse la moindre photo de téléphone, avec un message qui
ne dit pas quoi faire — c'est ce qui a envoyé Yannis dans une session SSH.

- `_UPLOADS_INI_WORDPRESS` : 128 Mo (`upload_max_filesize` **et**
  `post_max_size`, PHP retenant la plus petite des deux), `memory_limit` 256 Mo
  au-dessus, `max_execution_time`/`max_input_time` à 300 s. 128 Mo est un
  compromis assumé : de quoi publier photos, documents et une vidéo courte, sans
  laisser une extension mal réglée saturer le disque en une requête ;
- monté **en lecture seule** dans `/usr/local/etc/php/conf.d/` (l'image
  officielle dérive de `php:apache`, qui lit tout ce dossier) ;
- écrit **avant** le `up -d`. C'est l'ordre qui compte : si le fichier n'existe
  pas au premier démarrage, Docker crée un **dossier** à sa place et PHP
  l'ignore. `commande_ecrire_fichier_sudo` sait défaire ce cas (`rmdir`), mais
  autant ne pas le provoquer ;
- une fixture `--fake` (`cat > \S+/uploads\.ini`) — sans elle,
  `test_chaque_etape_se_deroule_jusqu_au_vert_en_fake` verrait l'étape rouge ;
- et le « comment » qui va avec (règle de pédagogie du projet) :
  `aller_plus_loin` dit où est le fichier, qu'on l'ouvre par **Console → « Éditer
  un fichier… »**, qu'il faut **redémarrer la stack** (PHP ne relit sa
  configuration qu'au démarrage), et où vérifier le résultat (**Outils → Santé du
  site → Informations → Serveur**).

## Suites possibles

- Faire porter `chemin_serveur` par les blocs à coller existants qui visent un
  vrai fichier (aucun parcours n'a été modifié : le champ est vide partout).
- Un lien `[texte](editer:/chemin)` dans les explications de parcours, si le
  besoin se présente.
