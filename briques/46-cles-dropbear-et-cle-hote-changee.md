# Brique 46 — Gérer les clés du déverrouillage distant + accepter une clé d'hôte changée

> **RÉALISÉE le 19/08/2026.** Minibrique de bilan (écrite après coup, comme convenu avec
> Yannis) : le travail a été fait directement, sans fichier de brique préalable. Deux sujets
> distincts, réunis ici parce que faits dans la même session et parce que le second a été
> demandé « tant qu'on touche au SSH ».
>
> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`). Le
> premier sujet dépend des briques **33** (clés SSH autorisées, dont il reprend le moteur) et
> **44/45** (redémarrage + dropbear-initramfs, dont il complète la carte Santé). Le second touche
> le socle SSH (**00**) seul.

## Sujet 1 — plusieurs clés pour le déverrouillage distant (jumelle de la 33)

**Constat de Yannis** : depuis la brique 45, une seule clé peut déverrouiller le disque chiffré à
distance — celle posée par le PC qui a fait le chapitre optionnel du parcours « Base saine »
(`modules.installation._action_poser_cle_dropbear`, un simple `>>` dans
`/etc/dropbear/initramfs/authorized_keys`). Aucune vue, aucune révocation, aucun moyen d'en
autoriser un second PC sans repasser par le parcours en entier.

**Décision** : réutiliser le moteur de la brique 33 (`core/cles_ssh.py` — parsing, validation,
round-trip, gardes) plutôt qu'écrire un second module quasi identique. Ses six constructeurs de
commande (`build_liste_cmd`, `build_empreintes_cmd`, `chemin_sauvegarde`, `build_sauvegarde_cmd`,
`build_ecriture_cmd`) ont été **paramétrés** par `fichier=`/`sudo=` (défauts inchangés =
`$HOME/.ssh/authorized_keys` sans sudo, donc **aucune régression** sur la brique 33) ; tout le
reste (modèle `CleAutorisee`, `ajouter`, `retirer`, `motif_refus_revocation`, `qualite`…) est
resté tel quel, sans un mot à changer. Nouvelle constante `FICHIER_CLES_DROPBEAR`
(`/etc/dropbear/initramfs/authorized_keys`), dupliquée depuis `parcours.base_saine` plutôt
qu'importée (`core/` ne dépend jamais du contenu pédagogique — même choix que
`core/redemarrage.py`).

Deux différences avec la brique 33, assumées et documentées dans le code :

- le fichier est **root, hors `$HOME`** → toute lecture ET toute écriture passent par `sudo`
  (`preparer_sudo`, jamais `sudo_si_disponible` : ce dialogue ne s'ouvre que sur un geste
  explicite, jamais une lecture automatique) ; les scripts multi-lignes (sauvegarde, écriture)
  s'enveloppent en `sudo sh -c '…'` (un seul `sudo`, comme `construire_depot_cle_dropbear`) ;
- pas de « clé de la session » à protéger (aucune session dropbear n'est ouverte ici) : la garde
  « jamais zéro clé » de `retirer` reste active telle quelle (coûte, au pire, un accès physique
  au prochain redémarrage chiffré — pas une session coupée), mais la clé de **cette machine**
  (`dropbear_key_path` du profil) n'est signalée que par un chip « cette machine » + un rappel :
  rien n'empêche de la révoquer, y compris depuis elle-même.

**Livré** :

- `core/cles_ssh.py` : constante `FICHIER_CLES_DROPBEAR`, six builders paramétrés (rétro-
  compatibles), scripts `_SCRIPT_SAUVEGARDE`/`_SCRIPT_ECRITURE` généralisés par placeholders
  `__FICHIER__`/`__DOSSIER__`.
- `modules/sante.py` : bouton « Gérer les clés du déverrouillage… » sur la carte « Redémarrer le
  serveur » (visible dès que le disque est détecté chiffré, même avant que ce PC ait sa propre
  clé configurée) → `DialogClesDropbear` (liste/ajout/révocation, calqué sur la carte « Clés SSH
  autorisées » de `securite.py`) + `_AjoutCleDropbearDialog` (copie allégée de
  `securite._AjoutCleDialog`, pour ne pas importer une classe privée d'un autre module).
- Aucune nouvelle fixture : les commandes générées retombent sur les fixtures génériques déjà en
  place pour la brique 33 (`ssh-keygen -lf`, `authorized_keys.bak-`,
  `GESTIONNAIRE_SERVEUR_CLES_EOF`, `cat .*authorized_keys`), vérifié explicitement.

**Vérifié** : `pytest` vert (1638, dont les 43 tests existants de `test_cles_ssh.py` inchangés) ;
`--fake --smoke` code 0 ; script `sh -c` généré exécuté réellement (hors app, dossier jetable)
pour confirmer le heredoc/quoting `shlex.quote` autour de `sudo sh -c '…'` ; dialogue construit et
piloté de bout en bout en Qt offscreen contre `FakeSshService` (lecture → 3 clés, ajout → écriture
→ relecture), sans exception.

**Hors périmètre** (comme la 33) : l'ancien chemin `/etc/dropbear-initramfs/` (repli lecture non
géré, comme `construire_depot_cle_dropbear`) ; toujours **à valider sur le vrai serveur**, ainsi
que le reste de la brique 45.

## Sujet 2 — accepter une clé d'hôte SSH changée sans éditer de fichier à la main

**Constat de Yannis** : quand la clé d'hôte mémorisée (TOFU, `core.ssh._KnownHostsStore`) diffère
de celle présentée par le serveur, l'appli refusait la connexion avec un message renvoyant à
éditer `known_hosts.json` à la main.

**Livré** (`core/ssh.py`) :

- `CleHoteChangee(paramiko.SSHException)`, avec `.hostname` — remplace le `SSHException` générique
  levé par `_KnownHostsStore.verify_or_add`, pour que l'appelant reconnaisse ce cas précis par le
  **type**, jamais en cherchant du texte dans le message.
- `_KnownHostsStore.oublier(hostname)` : efface l'entrée mémorisée (jamais appelé
  automatiquement).
- `SshService` : signal `cle_hote_changee(hostname, message)`, émis depuis `connect_to` — sans
  repli sur `alt_host` dans ce cas précis (un changement de clé d'hôte est une décision de
  sécurité, pas une histoire d'adresse injoignable) ; méthode `oublier_cle_hote(hostname)`.
  `FakeSshService` porte la même API (jamais émise), comme `sudo_refuse`.
- `ui/main_window.py` : `_sur_cle_hote_changee` — dialogue (défaut = Annuler) expliquant les deux
  causes possibles (réinstallation légitime / usurpation), et sur confirmation :
  `oublier_cle_hote` + événement d'historique + `request_connect()`.

**Vérifié** : nouveau `tests/test_known_hosts.py` (6 tests, purs, sans Qt) couvrant première
rencontre, clé changée (type et compatibilité `paramiko.SSHException`), `oublier` et son
étanchéité entre hôtes ; `pytest` vert ; `--fake --smoke` code 0.

## Statut

Les deux sujets sont marqués **faits** dans le tableau de `PLAN.md`. Rien d'autre n'a été touché.
