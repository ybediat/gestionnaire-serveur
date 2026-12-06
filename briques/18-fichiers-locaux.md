# Brique 18 — Fichiers locaux : emplacement des données et protection DPAPI

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du socle (00) ; conçue pour la structure de la **brique 16** (profils,
> `profils/<id>/`) et couvre aussi `backup_sources.json` de la **brique 17** si présente.
> Si 16/17 ne sont pas encore réalisées, brancher simplement les fichiers existants.
>
> Besoin utilisateur : après la brique 17, les JSON locaux décrivent précisément le serveur
> (adresse, conteneurs, chemins, recettes de sauvegarde). Objectif : que quelqu'un qui
> récupère ces fichiers **par opportunité** (clé USB, sauvegarde cloud, disque revendu) ne
> lise pas la cartographie d'un double-clic. On ne se défend PAS contre un attaquant
> déterminé ayant accès à la session Windows — les secrets, eux, restent dans le coffre
> (brique 08). Second besoin : distribution prévue en **PyInstaller onefile** — l'exécutable
> se déballe dans un dossier temporaire, les données ne peuvent plus vivre « à côté de
> `main.py` » ; il faut un vrai dossier de données utilisateur.

## Décisions actées (discussion du 20/07/2026)

- **Mécanisme : DPAPI Windows** (`CryptProtectData` / `CryptUnprotectData` via `ctypes`,
  aucune dépendance nouvelle). Le chiffrement est lié au compte Windows : transparent pour
  l'utilisateur (aucun mot de passe), illisible une fois les fichiers copiés ailleurs.
- **Toujours active** sous Windows — pas d'interrupteur.
- **Hors Windows** (Linux/macOS) : repli en clair + message d'information à la **première
  ouverture seulement** (« ce système n'est pas Windows : les fichiers de configuration
  seront stockés en clair »). L'appli fonctionne normalement.
- Migration vers un autre PC : **export en clair** depuis la page Sécurité (voir § 4) ;
  pas d'import dédié — déposer les fichiers exportés dans le dossier de données du nouveau
  PC suffit, la re-protection est transparente au chargement suivant.

## Fichiers concernés

Tout JSON local qui décrit le serveur : `config.json`, `config.json.bak-v1` (copie de
migration de la brique 16, en clair aujourd'hui), `known_hosts.json`, et les fichiers de
données (`services.json`, `pg_accounts.json`, `backup_sources.json`) — à la racine des
données ou dans `profils/<id>/` selon l'état du projet. `vault.meta` / `vault.enc` ne
changent pas (déjà chiffrés par le mot de passe maître, format brique 08).

## À livrer

### 1. `core/fichiers_proteges.py` (pur, sans Qt, testable)

```python
def dossier_donnees() -> str          # où vivent config.json & co (créé à la demande)
def protection_disponible() -> bool   # DPAPI utilisable ? (Windows + crypt32 répond)
def ecrire_json(chemin, donnees)      # protégé si disponible, sinon clair
def lire_json(chemin) -> Any | None   # enveloppe OU clair ; None si absent/illisible
```

- **`dossier_donnees()`** :
  - non gelé (développement, `sys.frozen` absent) : **racine du projet**, comme
    aujourd'hui — rien ne bouge pour le dev, `--fake` et les tests ;
  - gelé (PyInstaller) : `%APPDATA%\GestionnaireServeur` sous Windows,
    `$XDG_CONFIG_HOME/gestionnaire-serveur` (défaut `~/.config/gestionnaire-serveur`)
    ailleurs. Dossier créé au premier accès.
- **Enveloppe** sur disque (fichier `.json` au même nom qu'avant) :
  `{"_protege": "dpapi", "donnees": "<base64 de CryptProtectData(json UTF-8)>"}`.
  À la lecture : dict porteur de `_protege` → déchiffrer ; sinon JSON clair (ancien
  format). **Migration transparente** : un fichier lu en clair alors que
  `protection_disponible()` est ré-écrit protégé immédiatement après chargement réussi
  (pas seulement au prochain `save()`) ; couvre aussi `config.json.bak-v1`.
- **Enveloppe illisible** (fichier copié depuis un autre compte/PC, blob corrompu) :
  ne JAMAIS écraser silencieusement — renommer en `<nom>.illisible-JJ-MM-AAAA`, journaliser,
  retourner `None` (l'appelant retombe sur ses défauts, comme pour un JSON corrompu
  aujourd'hui). Au lancement, si un renommage a eu lieu, une boîte d'information explique
  la cause probable et pointe vers l'export en clair depuis l'ancien PC.
- DPAPI : appels `ctypes` à `crypt32.CryptProtectData` / `CryptUnprotectData`
  (portée utilisateur, sans entropie supplémentaire) ; `LocalFree` sur les blobs retournés.

### 2. Branchements (signatures intactes partout)

- `core/config.py` : `_DEFAULT_CONFIG_PATH` construit via `dossier_donnees()` ;
  `load()`/`save()` passent par `lire_json`/`ecrire_json`.
- `core/services_perso.py`, `core/pg_accounts.py` (et `core/backup_sources.py` si la 17
  est réalisée) : lecture/écriture via le module — les chemins « à côté de `config.json` »
  suivent déjà `config.path`, donc rien d'autre à changer.
- `core/ssh.py` : `known_hosts.json` via `dossier_donnees()` + `lire_json`/`ecrire_json`.
- Le coffre (`vault.py`) déduit déjà son dossier de celui de `config.json` : il suit
  automatiquement. Ne pas toucher à son format.
- Clé de config **globale** `avertissement_fichiers_clair` (défaut `False`) : passe à
  `True` après l'affichage unique du message hors Windows.

### 3. Message première ouverture hors Windows

Dans `main.py`/`main_window`, après chargement de la config : si
`not protection_disponible()` et `avertissement_fichiers_clair` est `False` → boîte
d'information (pas un avertissement bloquant), puis mémoriser. Jamais réaffiché ensuite.

### 4. Page Sécurité — section « Fichiers locaux »

- État en une ligne : « Protégés par votre compte Windows (DPAPI) » ou « Stockés en
  clair (système non Windows) », + chemin du dossier de données et bouton
  « Ouvrir le dossier » (`QDesktopServices.openUrl`).
- Bouton **« Exporter en clair… »** : `confirm_action` (danger) listant les fichiers
  concernés, puis zip `gestionnaire-export-JJ-MM-AAAA.zip` à l'emplacement choisi
  (`QFileDialog`), contenant les JSON **déchiffrés** (arborescence `profils/` préservée)
  et `vault.meta`/`vault.enc` copiés tels quels (leur protection par mot de passe maître
  voyage avec eux). Petit texte sous le bouton expliquant la procédure de migration
  (dézipper dans le dossier de données du nouveau PC, relancer).

## Fixtures (mode `--fake`)

Aucune : rien ne touche le serveur. Vérifier seulement que la page Sécurité montre la
nouvelle section et que `--fake` reste pleinement fonctionnel.

## Tests (`tests/test_fichiers_proteges.py`)

- Aller-retour `ecrire_json`/`lire_json` protégé (DPAPI réel, sur le poste Windows).
- Fichier écrit en clair → `lire_json` le lit, et la ré-écriture le protège (relire
  le fichier brut : enveloppe présente, plus de valeurs en clair).
- `protection_disponible()` forcé à `False` (monkeypatch) → écriture en clair, lecture OK.
- Enveloppe corrompue (base64 invalide, blob altéré) → renommage `.illisible-…`,
  retour `None`, fichier d'origine préservé sous son nouveau nom.
- `dossier_donnees()` : dev → racine projet ; gelé simulé (monkeypatch `sys.frozen` +
  plateforme) → chemin APPDATA/XDG attendu.
- Export : le zip contient des JSON en clair fidèles aux données chargées.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- Manuel (`--fake`) : après lancement, ouvrir `config.json` dans un éditeur → enveloppe
  illisible (plus aucun hôte/chemin en clair) ; idem pour les autres JSON présents ;
  export en clair → zip lisible ; supprimer les fichiers protégés et dézipper l'export à
  la place → l'appli recharge tout et re-protège.
- Aucun changement de comportement fonctionnel : réglages, services, comptes et sources
  identiques avant/après migration transparente.

## Hors périmètre

- Chiffrement des fichiers de config par le **mot de passe maître** (le coffre reste le
  seul emplacement des secrets ; ici on protège la *cartographie*, sans friction).
- ~~Équivalent DPAPI sous Linux/macOS (libsecret, Keychain) : repli en clair assumé.~~
  **Révisé le 05/12/2026** (voir l'amendement ci-dessous).
- Interface d'import (le dépôt manuel dans le dossier de données suffit).
- Effacement sûr des anciens fichiers en clair (le renommage/la ré-écriture suffisent
  face à une attaque d'opportunité).

## Amendement du 05/12/2026 — trousseau du système

Pour que l'appli tourne aussi sous Linux, la protection passe par une clé Fernet rangée
dans le trousseau du système (`keyring` : Gestionnaire d'identifiants Windows, Secret
Service sous Linux). Enveloppe `{"_protege": "trousseau", "donnees": "<jeton Fernet>"}`.
- Les enveloppes `dpapi` restent lues et sont ré-écrites au format trousseau à la
  première lecture (et par `proteger_existants`) : aucune perte.
- Sous Windows, DPAPI reste le repli d'écriture si le trousseau ne répond pas.
- Une erreur du trousseau ne crée jamais de nouvelle clé (seule une entrée absente).
- Sans trousseau ni DPAPI : repli en clair + message unique, comme avant.
- Les tests ne touchent jamais le vrai trousseau (trousseau factice dans `conftest.py`).
