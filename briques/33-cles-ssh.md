# Brique 33 — Gestion des clés SSH

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du socle (00) et du parcours **13** (qui installe la *première* clé et durcit sshd).
> S'intègre à la page **Sécurité** (brique 08), qui existe déjà et dont c'est le sujet.
>
> Besoin : le parcours 13 installe une clé, une fois. Ensuite, rien. Or deux situations
> arrivent à tout le monde : **« j'ai un nouveau PC »** et surtout **« j'ai perdu mon
> portable, je dois révoquer sa clé »**. Le second est urgent par nature — et c'est exactement
> le moment où l'on ne veut pas improviser dans `authorized_keys` à travers une connexion SSH
> qu'une fausse manœuvre peut couper définitivement.

## Découpage en lots (arrêté le 25/07/2026)

Dernière brique de la phase 3 « Exploitation ». Deux lots :

| Lot | Livrable |
|---|---|
| K | `core/cles_ssh.py` (§1) + `tests/test_cles_ssh.py`. Pur, sans Qt, entièrement testé — dont le **round-trip**, le test qui compte vraiment. |
| L | Le panneau « Clés SSH autorisées » dans `modules/securite.py` (§2), les commandes serveur et leurs fixtures, l'historique (§3). |

**La page Sécurité n'a aujourd'hui aucun accès réseau** : elle est 100 % locale, sans
`services.ssh`, sans connexion à `state_changed`, sans `refresh()`. Ce lot change sa nature —
introduire `self._ssh`, le branchement sur `state_changed`, un `refresh()` et une garde
`_require_connected()` (motif de `modules/sante.py`) fait partie du travail, ce n'est pas gratuit.

**Deux morceaux du travail existent déjà** dans `modules/installation.py` et sont directement
réutilisables plutôt que recopiés :

- la génération **locale** d'une paire Ed25519 via `cryptography` (pas `ssh-keygen`), avec
  `chmod 0600` et un commentaire dédié → c'est le bouton « Générer une paire de clés sur ce PC » ;
- le test de connexion par clé dans un `paramiko.SSHClient` **jetable**, lancé hors du thread UI
  et rendu par signal → c'est le bouton « Tester la connexion », sans perturber la connexion
  principale.

La part pure des deux (chemins, validation, message français) va dans `core/cles_ssh.py` au
lot K ; la part Qt reste dans les pages.

**Carte du panneau** : utiliser le `carte()` de `ui/helpers.py` introduit par le lot A de la
brique 21, sans toucher aux trois cartes existantes de la page (dont le style est aujourd'hui
recopié à l'identique trois fois).

**Rappel d'ordonnancement** : cette brique ne dépend que du socle et de la page Sécurité. Elle
passe devant tout le reste le jour où un appareil est perdu — c'est l'exception permanente
inscrite dans `PLAN.md`.

## La règle qui commande tout : ne jamais se verrouiller dehors

C'est la contrainte structurante de cette brique, comme l'ordre anti-verrouillage l'est pour le
parcours 13. Quatre gardes, toutes obligatoires :

1. **La clé de la connexion en cours est identifiée et protégée.** L'appli détermine quelle
   entrée d'`authorized_keys` sert à la session courante et **refuse** sa suppression — bouton
   grisé, motif affiché (« c'est la clé que vous utilisez en ce moment »), pas un message
   d'erreur après coup. Identification par empreinte : `ssh-keygen -lf` sur la clé locale du
   profil, comparée aux empreintes des clés du serveur.
2. **Jamais zéro clé.** Si la suppression demandée laisserait `authorized_keys` vide, refus net —
   et le refus explique la conséquence (« plus aucun accès par clé »), sans dramatiser.
3. **Écriture atomique, jamais de troncature.** Le fichier est réécrit via un temporaire dans le
   même dossier puis `mv` (renommage atomique) : une coupure réseau au mauvais moment ne laisse
   jamais un `authorized_keys` à moitié écrit. **Le contenu complet du nouveau fichier est
   affiché dans `confirm_action` avant écriture** — c'est le seul cas de l'appli où la
   confirmation montre un fichier plutôt qu'une commande, parce que c'est ça, le risque.
4. **Sauvegarde préalable systématique** : copie horodatée `authorized_keys.bak-<ts>` côté
   serveur avant toute modification, avec le chemin affiché à l'utilisateur. Aucune rotation
   automatique de ces copies (elles pèsent quelques octets ; les supprimer serait le seul geste
   risqué du lot).

Après toute modification, l'appli **propose de tester** une nouvelle connexion dans une session
séparée avant que l'utilisateur ne ferme quoi que ce soit — même principe que « la clé est
testée par une vraie connexion AVANT de couper le mot de passe » du parcours 13.

## À livrer

### 1. `core/cles_ssh.py` — pur, sans Qt

```python
@dataclass(frozen=True)
class CleAutorisee:
    ligne: str          # la ligne brute, conservée telle quelle
    type_cle: str       # "ssh-ed25519", "ssh-rsa"…
    empreinte: str      # SHA256:… (calculée côté serveur par ssh-keygen -lf)
    commentaire: str    # souvent "user@machine" — le seul indice d'identité
    options: str = ""   # préfixe éventuel (from="…", command="…", no-pty…)
    taille: int = 0     # bits, pour signaler une RSA trop courte
```

- `parser_authorized_keys(contenu) -> list[CleAutorisee]` : ignore les lignes vides et les
  commentaires `#`, **préserve** les options de préfixe (une clé restreinte par `from=` ne doit
  pas perdre sa restriction en repassant par l'appli — ce serait une régression de sécurité
  invisible), tolère les lignes inconnues en les gardant intactes.
- `valider_cle_publique(ligne) -> str | None` : format attendu, type dans une liste connue,
  refus d'une **clé privée** collée par erreur (détection de `BEGIN ... PRIVATE KEY` → message
  explicite « vous avez collé votre clé privée ; elle ne doit jamais quitter votre PC ») —
  l'erreur la plus fréquente et la plus grave, à traiter en premier.
- `construire_fichier(cles) -> str` : reconstruction, ordre stable, une ligne par clé,
  saut de ligne final.
- `retirer(cles, empreinte)`, `ajouter(cles, ligne)` (refus d'un doublon d'empreinte).
- `qualite(cle) -> str` : « ed25519 recommandée », « RSA 4096 correcte », « RSA < 3072 : à
  remplacer », « DSA : obsolète, à retirer ». Informatif — **aucune suppression automatique**.

### 2. Page Sécurité — panneau « Clés SSH autorisées »

La brique 08 a déjà la page ; on y ajoute un panneau, sans toucher au coffre.

- **Liste** des clés du serveur (`cat ~/.ssh/authorized_keys`, ou celui de l'utilisateur
  configuré) : type, commentaire, empreinte, qualité, et un **chip « cette session »** sur celle
  qui sert à la connexion en cours.
- **Ajouter une clé** : zone de collage de la clé **publique** + commentaire obligatoire (« PC
  bureau », « portable Yannis ») — obligatoire parce que sans commentaire, personne ne saura
  dans un an quelle clé révoquer. Validation, puis confirmation montrant le fichier complet.
- **Révoquer** : sélection → confirmation `danger=True` avec les quatre gardes ci-dessus.
- **Générer une paire de clés sur ce PC** (bouton optionnel) : `ssh-keygen -t ed25519` exécuté
  **localement** (pas sur le serveur), fichier écrit dans le dossier de données (brique 18),
  phrase de passe demandée et **jamais mémorisée**. La clé privée ne quitte jamais le PC : le
  dire explicitement à l'écran. Puis proposition d'ajouter la publique au serveur, et de
  renseigner `key_path` dans le profil actif.
- **Tester la connexion** avec une clé donnée, dans une **instance SSH dédiée** (comme la page
  Installation), pour ne pas perturber la connexion principale.

### 3. Historique

Chaque ajout/révocation écrit un événement (brique 24) : « Clé SSH ajoutée (PC bureau) »,
« Clé SSH révoquée (portable) ». **Jamais l'empreinte complète ni la ligne de clé** — une clé
publique n'est pas un secret, mais l'historique n'est pas l'endroit pour l'archiver.

## Ce que la brique ne fait pas

| Refus | Raison |
|---|---|
| Modifier `sshd_config` | le durcissement est le travail du parcours 13, dans le bon ordre et avec ses gardes ; le faire ici en doublon, c'est deux chemins pour se verrouiller dehors |
| Supprimer les `authorized_keys.bak-*` | ce sont des filets de sécurité ; l'appli les crée, l'utilisateur les nettoie |
| Gérer les clés d'un autre utilisateur que celui de la connexion | demanderait root et de deviner les dossiers `home` ; hors périmètre |
| Copier une clé privée sur le serveur | jamais, sous aucun prétexte |
| Utiliser `ssh-copy-id` | il suppose une authentification par mot de passe déjà ouverte ; l'appli écrit le fichier elle-même, avec ses gardes |

## Fixtures (mode `--fake`)

`authorized_keys.txt` (trois clés : une ed25519 « courante », une RSA 4096, une RSA 2048 avec
options `from=` — pour vérifier que les options survivent au round-trip),
`ssh_keygen_lf.txt` (empreintes), `cp_backup.txt`, `mv_atomique.txt`.
En `--fake`, la « clé de la session » est celle marquée dans la fixture.

## Tests — `tests/test_cles_ssh.py` (sans Qt)

- Parsing : clés simples, avec options `from=`/`command=`, commentaires contenant des espaces,
  lignes vides et `#`, ligne inconnue préservée telle quelle.
- **Round-trip** : parser puis reconstruire un fichier réel ne modifie **rien** (test de
  non-régression sur les options — le point qui, s'il casse, affaiblit silencieusement la
  sécurité).
- `valider_cle_publique` : clé valide, clé tronquée, **clé privée collée** → message dédié,
  type inconnu, ligne vide.
- `retirer` : empreinte inexistante ; **retrait de la dernière clé refusé** ; retrait de la clé
  de session refusé (le module reçoit l'empreinte courante en paramètre).
- `qualite` sur ed25519 / RSA 4096 / RSA 2048 / DSA.
- Aucune commande construite ne contient `rm -r`, ne touche `sshd_config`, ni n'écrit sans
  passer par le temporaire + `mv`.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- En `--fake` : les trois clés s'affichent avec leur qualité et le chip « cette session » ;
  ajouter une clé montre le fichier complet en confirmation ; révoquer la clé de session est
  impossible et le motif est visible **avant** le clic ; révoquer une autre clé crée la copie
  de sauvegarde puis l'événement d'historique.
- Coller une clé privée déclenche le message dédié et **rien** n'est envoyé au serveur.
- Une clé portant `from="192.168.1.0/24"` conserve son option après un ajout et une révocation.

## Hors périmètre

- Certificats SSH (autorité de certification), `AuthorizedKeysCommand`, agents et transfert
  d'agent, clés matérielles (YubiKey/FIDO2) — mentionnées comme piste, pas gérées.
- Gestion des clés côté **serveurs multiples** en une fois (chaque profil se gère seul).
- Rotation planifiée des clés.
