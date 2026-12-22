# Brique 63 — Gestion des clés par cible (tunnel PostgreSQL, Dropbear)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend de la **33** (page Sécurité + `core/cles_ssh.py`), de la **45/46** (déverrouillage
> distant, clés Dropbear) et de la **19** (compte `pgtunnel` du parcours PostgreSQL).
>
> Besoin né en usage réel le 29/08/2026 : Yannis distribue son logiciel métier sur
> plusieurs postes, chacun avec sa propre clé sur le compte `pgtunnel`, et veut pouvoir
> **révoquer poste par poste**. Aujourd'hui la page Sécurité ne connaît que
> `~/.ssh/authorized_keys` du compte de connexion : révoquer une clé de tunnel se fait au
> `sed` dans un terminal SSH, sans sauvegarde préalable ni garde-fou — précisément ce que
> la brique 33 avait construit pour l'autre fichier.

## Principe

**Le moteur sait déjà tout faire ; c'est la page qui ne sait viser qu'un fichier.**
`core/cles_ssh.py` porte déjà `fichier=` **et** `sudo=` sur tous ses constructeurs de
commande (`build_liste_cmd`, `build_empreintes_cmd`, `build_sauvegarde_cmd`,
`build_ecriture_cmd`, `chemin_sauvegarde`) — le jeton `__FICHIER__` sert déjà à Dropbear.
`modules/securite.py` les appelle simplement avec les valeurs par défaut.

La brique consiste donc à **exposer un sélecteur de cible** et à rendre les gardes
conscientes de cette cible. Pas de nouveau mécanisme d'écriture, pas de nouveau parsing.

## Les trois cibles

| Cible | Fichier | `sudo` | Fichier vidé = |
|---|---|---|---|
| Compte SSH (défaut, brique 33) | `$HOME/.ssh/authorized_keys` | non | **plus aucun accès au serveur** → interdit |
| Tunnel PostgreSQL (19) | `/home/pgtunnel/.ssh/authorized_keys` | oui | plus d'accès distant à la base → légitime |
| Déverrouillage distant (45/46) | `/etc/dropbear/initramfs/authorized_keys` | oui | plus de déverrouillage à distance → légitime, mais à dire |

Les constantes existent déjà, éparpillées : `FICHIER_CLES` et `FICHIER_CLES_DROPBEAR`
(`core/cles_ssh.py`), `CIBLE_CLE_TUNNEL` (`modules/installation.py`). Les rassembler en une
seule vérité — une `CibleCles(libelle, fichier, sudo, permettre_vide)` dans `core/cles_ssh.py`
— plutôt que d'en recopier une quatrième fois le chemin.

## Le cœur : les gardes deviennent conditionnelles à la cible

Deux gardes de la brique 33 supposent « ce fichier est le seul accès au serveur ». Vrai
pour le compte SSH, **faux** pour les deux autres :

- `motif_refus_revocation` refuse de retirer la **dernière** clé (`len(cles) <= 1`) ;
- `build_ecriture_cmd` refuse tout contenu vide, avec le message « il ne resterait plus
  aucun accès par clé à ce serveur ».

Or vider les clés du tunnel est une opération **normale** : c'est ce qu'on fait le jour où
plus personne ne doit joindre la base. Ces deux gardes prennent donc un paramètre
(`permettre_vide: bool`), **sans changer leur défaut** : la brique 33 continue de se
comporter exactement comme aujourd'hui.

`empreinte_session` (« c'est la clé que tu utilises en ce moment ») reste inchangée : sur
les deux nouvelles cibles la comparaison ne matchera jamais, la clé de la session
d'administration ne s'y trouvant pas. Rien à faire, mais il faut l'avoir vérifié plutôt que
de le supposer.

## Deux spécificités à ne pas rater

### Tunnel : rendre le fichier à son propriétaire

`build_ecriture_cmd` écrit un temporaire puis `mv` — **en root**, donc le fichier final
appartient à `root`. Le dépôt existant (`construire_depot_cle_tunnel`,
`modules/installation.py`) prend soin, lui, de refaire `chown pgtunnel:pgtunnel` et
`chmod 600`. Après une écriture sur la cible tunnel, il faut donc **restaurer propriétaire
et mode**, faute de quoi `sshd` (StrictModes) peut refuser la clé — et le tunnel tombe sans
message compréhensible.

### Dropbear : sans `update-initramfs`, l'écriture ne sert à rien

La clé Dropbear vit dans l'**image de démarrage**, pas seulement dans le fichier.
`parcours/base_saine.py` en fait une étape distincte (`sudo update-initramfs -u`). Une
révocation faite ici sans reconstruction laisserait la clé révoquée **toujours active au
prochain démarrage** : le pire des cas, une sécurité qu'on croit appliquée. La page doit
donc enchaîner `update-initramfs -u` après écriture sur cette cible, et le dire dans
l'aperçu. (Un initramfs non reconstruit est déjà soupçonné dans les pannes de la 46 : ne
pas rejouer le même piège.)

## Retouches

- `core/cles_ssh.py` : `CibleCles` + `CIBLES` (les trois ci-dessus) ; paramètre
  `permettre_vide` sur `motif_refus_revocation`, `retirer` et `build_ecriture_cmd`.
- `modules/securite.py` : un sélecteur en tête de la carte des clés (`SafeComboBox` ou
  `SegmentedSwitch` de `custom_widgets.py` — les regarder avant d'en écrire un). Tout le
  reste du flux existant est réutilisé **tel quel** : lecture, empreintes, sauvegarde
  horodatée préalable, écriture atomique, aperçu avant écriture.
- `modules/installation.py` : `CIBLE_CLE_TUNNEL` pointe vers la constante commune. Les
  dépôts guidés des parcours (`construire_depot_cle_tunnel`, `construire_depot_cle_dropbear`)
  **ne sont pas remplacés** : ils restent le chemin d'*ajout* pendant l'installation. Cette
  brique ajoute l'*administration après coup*, ce qui n'existe pas.

## Mode fake

Une fixture de liste et d'empreintes **par cible** (`/home/pgtunnel/…`,
`/etc/dropbear/initramfs/…`), sinon basculer le sélecteur retombe en code 127. Deux clés
dans le fichier tunnel, pour que la révocation de l'une soit démontrable — et testable.

## Tests

- Les gardes par cible : dernière clé du compte SSH → refus motivé ; dernière clé du
  tunnel → autorisée ; `build_ecriture_cmd` avec contenu vide → refus sur le compte SSH,
  accepté sur les deux autres.
- La séquence d'écriture de la cible tunnel contient `chown` et `chmod 600`.
- La séquence d'écriture de la cible Dropbear contient `update-initramfs -u`.
- Les trois cibles pointent des fichiers distincts, avec le bon drapeau `sudo`.

## Critères d'acceptation

- `pytest` vert (code 0) et `python main.py --fake --smoke` code 0.
- `--fake` manuel : basculer entre les trois cibles affiche trois listes de clés
  différentes ; révoquer une clé du tunnel passe par la même sauvegarde préalable et le
  même aperçu que la brique 33 ; la dernière clé du compte SSH reste irrévocable, avec son
  motif affiché **avant** le clic.

## Hors périmètre

- Saisie libre d'un chemin de fichier : trois cibles connues, pas un explorateur.
- Expiration de clé, révocation datée, restriction par IP.
- **Couper les sessions déjà ouvertes.** Une révocation vaut pour les **nouvelles**
  connexions ; un tunnel en cours survit jusqu'à sa fermeture. La page doit le **dire**
  (une phrase sous le bouton, et le rappel de `sudo pkill -u pgtunnel`), surtout pas
  l'automatiser : tuer des processus d'un compte système sort du périmètre d'un logiciel
  d'apprentissage, et personne ne veut couper une session par surprise.
