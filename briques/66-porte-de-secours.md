# Brique 66 — Ne pas perdre l'accès en même temps que le PC

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend de la **13** (parcours « base saine », qui coupe le mot de passe SSH), de la
> **18** (fichiers locaux + export en clair), de la **32** (page Audit) et de la
> **33/63** (`core/cles_ssh.py`, page Sécurité).
>
> Besoin relevé le 02/09/2026 en relisant l'appli du point de vue d'un débutant : la
> chaîne « base saine coupe le mot de passe → la clé privée devient le seul accès →
> l'export censé faire changer de PC ne l'emporte pas » ferme la porte sans que rien ne
> le dise. Aucun bug : trois comportements corrects qui, mis bout à bout, verrouillent
> dehors.

## Le mécanisme, en trois faits

1. `parcours/base_saine.py` écrit `PasswordAuthentication no` (ligne 81). C'est la bonne
   pratique, au bon endroit, avec ses gardes. À partir de là, **la clé privée est le seul
   accès**.
2. Cette clé vit sur le PC en un exemplaire, à un emplacement qui dépend du chemin par
   lequel elle est née : `~/.ssh/id_gestionnaire` par le parcours
   (`modules/installation.py`, `_generer_ou_lire_cle`), `<données>/cles/id_gestionnaire`
   par la page Sécurité (`modules/securite.py`, `_generer_paire`). **Depuis le
   27/12/2026**, toute nouvelle clé (parcours, Sécurité, tunnel `pgtunnel`) naît dans
   `~/.ssh/gestionnaire_serveur/` (`core/cles_ssh.dossier_cles_application`) ; les deux
   anciens emplacements restent lus, rien n'est déplacé.
3. `fichiers_locaux()` (`core/fichiers_proteges.py`) couvre les JSON racine,
   `profils/<id>/*.json` et le coffre — **pas `cles/`**. L'export en clair ne les emporte
   donc pas.

Ce qui transforme ça en piège, c'est le texte d'aide de l'export
(`modules/securite.py`, `_build_fichiers_card`) :

> « L'export sert à changer de PC […] Sur le nouveau PC, dézippe le contenu dans le
> dossier de données puis relance l'application. »

Qui suit cette phrase à la lettre obtient une appli qui connaît son serveur, affiche le
bon `key_path`… et pointe un fichier absent. Le zip ne ment pas sur son contenu — il le
liste — mais la promesse d'usage ne tient pas.

## Ce n'est pas une clé, c'en est cinq

Un profil porte **cinq** chemins de clé privée (`core/profils.py`) :

| Champ | Ce qu'on perd avec le PC |
|---|---|
| `key_path` | la connexion principale au serveur |
| `backup_remote_key_path` | **le second serveur de sauvegarde** (59/60) |
| `install_key_path`, `install_second_key_path` | les cibles de l'assistant d'installation |
| `dropbear_key_path` | le déverrouillage LUKS à distance (44/45/46) |

La deuxième ligne est la plus grave, et elle est passée inaperçue jusqu'ici : la
réplication hors-site est exactement ce vers quoi on se tourne après un sinistre, et sa
clé meurt sur le même PC que celle du serveur principal. Un sinistre qui emporte les deux
machines emporte aussi le moyen d'atteindre la seconde.

## Principe

**Le moteur sait déjà tout faire ; personne ne pose la question.**

`core/cles_ssh.py` a déjà `empreinte_cle_locale()`, `generer_paire_ed25519()`,
`essai_connexion_cle()`, `composer_ligne_pour_cible()` et `commande_liste(cible)`.
`core/diagnostic.parse_sshd_config` lit déjà `PasswordAuthentication` pour `ssh_durci`.
Les fixtures `authorized_keys.txt` (3 clés) et `sshd_config.txt` existent.

La brique **assemble** : elle n'ajoute ni parseur, ni fixture, ni mécanisme d'écriture.
Elle ajoute une question — « existe-t-il un accès qui ne dépende pas de cette machine ? »
— et les deux gestes qui permettent d'y répondre oui.

---

## Lot 1 — L'export dit la vérité

### `core/fichiers_proteges.py`

```python
def cles_locales(chemins: list[str]) -> list[tuple[str, str]]
def exporter_en_clair(destination_zip, dossier=None, *, cles=None) -> list[str]
```

`cles_locales(chemins)` prend une liste de chemins de clés privées et rend
`[(chemin absolu, chemin dans le zip)]`, en ajoutant le `.pub` voisin quand il existe.
Elle **ne lit ni la config ni les profils** : `core/config.py` importe déjà
`core/fichiers_proteges`, l'inverse ferait un cycle d'import. C'est l'appelant qui
rassemble les chemins.

Destination dans le zip : `cles/<nom de fichier>`. Deux clés homonymes venant de dossiers
différents (`~/.ssh/id_gestionnaire` et `<données>/cles/id_gestionnaire`) se
désambiguïsent par un suffixe — jamais d'écrasement silencieux.

`exporter_en_clair` garde **exactement** son comportement actuel quand `cles` vaut `None`
(test de non-régression obligatoire).

### `modules/securite.py`

- Rassembler les chemins : les cinq champs de **chaque** profil, pas seulement l'actif —
  quelqu'un qui change de PC emmène tous ses serveurs. Doublons éliminés, chemins vides
  et fichiers absents ignorés en silence.
- Une case **décochée par défaut** : « inclure mes clés privées (N fichiers) ».
- Le récapitulatif de `confirm_action` liste ce que le zip emporte **et ce qu'il
  n'emporte pas**.
- Le texte d'aide corrigé : décochée, il dit que la connexion ne fonctionnera pas sur le
  nouveau PC tant que les clés n'auront pas été recopiées à la main, et où les trouver.

Pourquoi décochée par défaut : un zip en clair contenant une clé privée qui ouvre un
shell est un objet nettement plus dangereux que la cartographie du serveur. Et il ne
résout pas le cas qui compte — si le PC a brûlé, le zip a brûlé avec. L'inclure est un
service rendu à qui migre volontairement ; **ce n'est pas la parade.**

---

## Lot 2 — La règle d'audit « porte de secours »

### `core/cles_ssh.py`

```python
def empreintes_locales(chemins: list[str]) -> dict[str, str]   # {empreinte: chemin}
```

Enveloppe de `empreinte_cle_locale`, tolérante : un chemin vide, un fichier absent ou une
clé chiffrée sans `.pub` voisin sont ignorés (`empreinte_cle_locale` rend déjà `""`).

### `regles_audit.py` — `Regle(regle_id="porte_de_secours", domaine=DOMAINE_EXPOSITION)`

Deux commandes, toutes deux déjà utilisées ailleurs :

1. `cles_ssh.commande_liste(cles_ssh.CIBLE_COMPTE)` — les clés autorisées du compte ;
2. le `grep` de `sshd_config` de la règle `ssh_durci`, mot pour mot.

Les empreintes locales arrivent par le **contexte**, jamais par une lecture directe :
`ra.contexte(..., empreintes_locales=...)`, alimenté par `modules/audit.py` depuis les
cinq champs du profil actif. C'est la convention posée par la docstring de `contexte` —
« les règles n'accèdent jamais à un fichier elles-mêmes ».

Jugement :

```
portes = (clés autorisées dont ce PC n'a pas le fichier)
       + (1 si PasswordAuthentication est actif)
```

| Verdict | Condition | Résumé |
|---|---|---|
| `CONFORME` | `portes ≥ 1` | au moins un accès ne dépend pas de cette machine |
| `A_AMELIORER` | `portes == 0` | tout l'accès à ce serveur tient sur ce PC |
| indéterminé | une des deux lectures échoue | ne rien affirmer |

**Le détail ne qualifie jamais les empreintes inconnues.** Une clé autorisée que ce PC ne
détient pas n'est pas forcément une porte de secours à soi : ce peut être une vieille clé
oubliée ou celle de quelqu'un d'autre. La règle les **liste** et demande « tu les
reconnais ? ». C'est honnête, et c'est un contrôle de sécurité gratuit au passage.

**Aucun `Geste`**, comme `ssh_durci` et pour la même raison : le remède se joue en
plusieurs temps et hors du serveur. `Geste` ne sait porter qu'une commande shell derrière
`confirm_action`. La règle renvoie donc vers la page Sécurité, où vit le lot 2b.

---

## Lot 2b — « Créer une clé de secours… » (page Sécurité)

Un bouton dans la carte « Clés SSH autorisées », qui enchaîne des morceaux existants :

1. `_generer_paire` — une paire Ed25519, commentaire `gestionnaire-serveur:secours` ;
2. `_ajouter_ligne_directe` — la publique dans `authorized_keys` (sauvegarde horodatée,
   écriture atomique, aperçu du fichier complet : rien de nouveau) ;
3. `_tester_connexion` — une **vraie** seconde connexion. Tant qu'elle n'a pas abouti, la
   séquence ne conclut pas et ne propose rien de plus ;
4. **puis, et c'est le point** : faire sortir la clé du PC. Ouvrir le dossier, rappeler
   les destinations possibles (clé USB rangée ailleurs, gestionnaire de mots de passe —
   Vaultwarden est au catalogue), et proposer d'**effacer la copie locale** une fois la
   recopie faite.

Sans l'étape 4, la parade est théorique : deux clés dans le même tiroir ne font qu'une
porte. C'est aussi ce qui rend la règle du lot 2 vérifiable — elle ne passe au vert que
quand le fichier local a disparu, ce que l'appli peut réellement constater. Elle ne peut
pas savoir que la clé est ailleurs ; elle peut savoir qu'elle n'est plus ici.

Le revers, à écrire noir sur blanc dans le dialogue : pour retester la clé de secours
plus tard, il faudra la remettre le temps du test.

Effacement : `confirm_action`, un seul fichier nommé, la paire générée à l'instant et
elle seule. Jamais une liste, jamais un motif.

---

## Lot 3 — Le rappel au moment où il compte

### `parcours/base_saine.py`

Un `bilan` sur l'étape qui coupe le mot de passe. Le GUIDE le prévoit exactement pour ça :
le bilan d'une étape fraîchement réussie surgit en popup copiable, « le bon endroit pour
un rappel qu'on ne veut pas voir manqué ».

Contenu : à partir de maintenant cette clé est le seul accès ; où elle se trouve ; les
deux parades (une clé de secours rangée ailleurs, ou une clé depuis un second appareil
via « Ajouter une clé… »), et le renvoi vers la nouvelle fiche.

### `parcours/perte_du_pc.py` — fiche d'usage (catégorie `usage`)

Le jumeau, côté PC, de `reprise_sinistre` (51) qui traite la perte du serveur. Deux
scénarios différents, deux fiches : on ne les vit jamais en même temps, et les gestes
n'ont rien en commun.

Plan : ce qui meurt avec le PC (les cinq clés, le coffre, les profils) · les trois portes
possibles, de la plus confortable à la dernière (clé de secours rangée ailleurs → clé
depuis un second appareil → console physique, qui suppose qu'un mot de passe local existe
encore et, sur disque chiffré, que la passphrase LUKS soit accessible) · remonter un PC
neuf depuis l'export · et, une fois rentré, refaire une porte de secours.

Ne pas oublier son ajout à `PARCOURS_IDS` (`parcours/__init__.py`).

---

## Mode fake

**Aucune fixture nouvelle.** La règle consomme `authorized_keys.txt` (3 clés) et
`sshd_config.txt` (`PasswordAuthentication yes`) : en simulation elle rend `CONFORME`, ce
qui exerce le chemin nominal au `--fake --smoke`. Les deux autres verdicts se testent en
unitaire sur des sorties synthétiques, comme le fait déjà `tests/test_audit.py`.

## Tests

- `test_fichiers_proteges.py` : export sans `cles=` **identique** à aujourd'hui ; avec,
  le zip contient `cles/…` ; deux clés homonymes ne s'écrasent pas ; un chemin vide ou
  absent est ignoré sans lever.
- `test_cles_ssh.py` : `empreintes_locales` sur une paire réelle générée par le test, sur
  un chemin absent, sur une liste vide.
- `test_audit.py` : les trois verdicts ; le détail liste les empreintes inconnues sans
  les qualifier ; la règle n'expose aucun geste ; les commandes émises ne modifient rien
  (le test global de la 32 doit continuer à passer).
- `test_base_saine.py` : l'étape qui coupe le mot de passe porte un `bilan` mentionnant la
  parade.
- `test_fiches_usage.py` / `test_liens_fiches.py` : `perte_du_pc` se charge, ses liens
  `lexique:` et `fiche:` pointent tous quelque part.

## Critères d'acceptation

- `pytest` vert (**code de sortie 0**) et `python main.py --fake --smoke` code 0.
- L'export décoché produit le même zip qu'avant la brique ; coché, il emporte les clés et
  le récapitulatif dit lesquelles.
- Le texte d'aide de l'export ne promet plus une migration que le zip ne permet pas.
- La règle « porte de secours » apparaît dans le domaine « Certificats et exposition »,
  rend un verdict en `--fake`, et son détail nomme les fichiers de clé que ce PC détient.
- La séquence « clé de secours » ne propose l'effacement local qu'**après** une connexion
  de test réussie.
- Ligne 66 de `PLAN.md` passée à « ✅ faite » (dernière étape de la brique).

## Hors périmètre

- **Sauvegarder les clés privées sur le serveur, ou dans la réplication hors-site.** La
  clé qui ouvre le serveur n'a rien à faire sur le serveur qu'elle ouvre.
- **Mettre les clés privées dans le coffre.** Le coffre vit sur le même PC : ça protège
  contre la lecture opportuniste, pas contre la perte de la machine — le problème traité
  ici. Et ça ferait dépendre l'accès au serveur du mot de passe maître.
- **Déplacer les clés existantes** pour unifier les deux emplacements.
  `~/.ssh/id_gestionnaire` sert aussi à `ssh` en ligne de commande hors de l'appli : la
  déménager serait hostile. L'appli apprend à les **trouver toutes les deux**, elle ne
  range pas derrière l'utilisateur.
- **Rotation, expiration, ou révocation datée des clés.**
- **Vérifier que la clé de secours est effectivement ailleurs.** Impossible, et le
  prétendre serait pire que se taire.
