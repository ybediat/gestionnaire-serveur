# Brique 78 — Client de fichiers FTP / FTPS / SFTP

> Demandée par Yannis le 01/10/2026 : « un truc qui se connecte à un serveur FTP », à tester
> sur un compte d'hébergement OVH. Si le client plaît, une brique suivante proposera un
> **parcours d'installation d'un serveur SFTP/FTP** (conteneur `atmoz/sftp`, etc.).

## Pourquoi

L'appli pilote un serveur Docker par SSH, mais n'avait aucun moyen de **déposer ou récupérer
des fichiers sur un autre espace** (hébergement mutualisé, NAS, second serveur). Un client
FileZilla à côté de l'appli, c'est exactement ce que ce projet cherche à éviter.

## Livré

- `core/fichiers_distants.py` — logique pure, sans Qt : `Connexion` (donnée), chemins POSIX,
  parsing de listings (MLSD, repli `LIST` Unix), `ClientFtp` (FTP / FTPS explicite, `ftplib`),
  `ClientSftp` (`paramiko`), `ClientFactice` (mémoire, pour `--fake` et les tests).
- `modules/fichiers.py` — page « Fichiers » (ordre 28, sans dépendance à la connexion SSH :
  ajoutée à `_PAGES_SANS_CONNEXION`).
- Clé **globale** `fichiers_connexions` (`GLOBAL_DEFAULTS`, `core/profils.py`) : les comptes sont communs à tous les serveurs, icône `assets/icons/fichiers.svg`.
- `FakeSshService.fichiers_factices` : capacité lue par la page (jamais d'`isinstance`).
- `tests/test_fichiers_distants.py`.

## Décisions à ne pas « simplifier »

- **Une connexion par transfert**, la navigation gardant la sienne (sous verrou). `ftplib`
  n'est pas réentrant, et un transfert annulé laisse la connexion de contrôle incertaine.
- **Écriture atomique** des deux côtés : `<fichier>.part` puis renommage. Annulation ou erreur
  → le `.part` est supprimé, le vrai nom n'est jamais à moitié écrit.
- **Pas de suppression récursive.** Un dossier ne se supprime que vide (même règle que `rm -r`
  ailleurs : on ne borne pas ce qu'on n'a pas vu). Téléchargement/envoi de dossier entier : non
  pris en charge, signalé à l'utilisateur.
- **Mot de passe** : jamais dans `config.json`. Coffre (`global:fichiers_mdp:<id>`, clé transversale : jamais préfixée par profil ni purgée avec lui)
  seulement s'il est déverrouillé ET demandé ; sinon mémoire vive. Un mot de passe refusé est
  oublié. Aucun message d'erreur ne le contient.
- **Sécurité du transport** : FTPS vérifie le certificat (case à décocher, avec explication,
  pour les hébergements dont le certificat porte un autre nom) ; SFTP passe par
  `_KnownHostsStore` (TOFU, `known_hosts.json`) ; FTP en clair reste possible mais affiche un
  bandeau rouge permanent.
- **Historique** : la page trace ses faits marquants (`services.evenement("fichiers", …)`) avec
  un libellé rédigé — jamais de sortie serveur brute.

## Hors périmètre (suites possibles)

Transfert de dossiers entiers, renommer/déplacer, reprise d'un transfert interrompu, édition
d'un fichier distant, synchronisation, clé SSH pour SFTP (mot de passe seulement pour l'instant),
FTPS implicite (port 990), parcours d'installation d'un serveur de fichiers.

## Critères d'acceptation

- [x] `pytest` vert (2756 passed, code 0) ; `python main.py --fake --smoke` code 0.
- [x] En `--fake` : connexion à l'espace « Démo », navigation, envoi et téléchargement réels
      (vérifiés par un essai hors-écran).
- [ ] **À vérifier par Yannis sur le compte OVH** : connexion FTPS (21) et/ou SFTP, listing,
      envoi, téléchargement, suppression — le réseau réel n'a pas pu être testé ici.

## Révision du 26/11/2026

La page « Fichiers » devient l'onglet **FTP / SFTP** de la page Stockage
(`FichiersPage(services, integree=True)`, sans titre ni marge) ; l'identifiant `fichiers`
est redirigé (`_ALIAS_PAGES`). Contrats inchangés.

## Révision du 27/11/2026

La liste utilise l'affichage commun `ui/vue_fichiers.VueFichiers` (comme l'explorateur du
serveur) : fil d'Ariane, tri, recherche, raccourcis, clic droit, glisser-déposer. Bouton
« Remonter » à la place de « ⬆ Dossier parent ». `Entree` gagne `proprietaire` et `droits`
(SFTP : identifiant numérique et mode ; MLSD : `unix.owner`/`unix.mode` si le serveur les
donne ; `LIST` Unix : colonnes lues) — colonnes masquées quand le serveur ne les fournit pas.
Dates remises au format JJ/MM/AAAA par `core.liste_fichiers.date_fr` (un format inconnu reste
tel quel). Gestes et garde-fous inchangés.
