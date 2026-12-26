# Brique 39 — Migration pédagogique des parcours existants

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend des briques **34 Support pédagogique** et **35 Lexique cliquable**.
>
> Besoin : les briques 34 et 35 ont doté le moteur et l'interface de toutes les capacités
> pédagogiques modernes (explications à 3 niveaux : `essentiel` / `explication` / `aller_plus_loin`,
> organisation par chapitres `section`, légendes de commande `legende`, retours contextuels
> `aide_echec` et `bilan`, et liens lexique cliquables `[terme](lexique:terme)`).
> Jusqu'à présent, seul le parcours de démonstration `parcours/demo.py` tirait parti de ces
> fonctionnalités. Cette brique migre la totalité des parcours réels existants (`base_saine.py`,
> `docker_apps.py`, `postgresql.py`, `postgresql_replica.py`) et enrichit la banque de définitions
> `parcours/lexique.py`.

> **Note (13/08/2026).** `postgresql_replica.py` a depuis été **fusionné** dans
> `parcours/postgresql.py` (partie « Ajouter un réplica »). La migration décrite ici reste
> valable ; elle s'applique désormais aux étapes réplica au sein du parcours « postgresql ».

## Principe

- **Compatibilité absolue** : la logique d'exécution (`commandes`, `check`, `condition`, `verification`,
  `sensible`, `optionnelle`, `type`, `action_id`) et les chaînes de commande restent **strictement inchangées**.
  Seule la métadonnée pédagogique (textes et légendes) est enrichie.
- **Organisation en chapitres** : chaque parcours est découpé en grands chapitres thématiques
  grâce au champ `section` des étapes pour clarifier la lisibilité de la liste latérale.
- **Pédagogie par couches** :
  - `essentiel` : 2-4 phrases concises toujours visibles (pourquoi cette étape et ce qu'elle apporte).
  - `explication` : le détail opérationnel (inchangé ou affiné, déplié par défaut).
  - `aller_plus_loin` : approfondissements techniques (replié par défaut).
  - `legende` : une ligne sous chaque `Commande` ("Ce que fait cette commande").
  - `aide_echec` : conseils de dépannage ciblés si l'étape passe à l'état `ECHOUEE`.
  - `bilan` : ce qui vient d'être accompli une fois l'étape `REUSSIE` ou `DEJA_FAIT`.
- **Maillage du lexique** : chaque terme technique pertinent est lié avec la syntaxe `[terme](lexique:terme)`.
  Tous les termes référencés doivent posséder une entrée dans `parcours/lexique.py`.

## À livrer

### 1. `parcours/lexique.py` — Enrichissement du dictionnaire

Compléter le dictionnaire `LEXIQUE` avec les définitions courtes (3-6 phrases markdown) des termes utilisés dans l'ensemble des parcours, notamment :
- **Réseau & Sécurité** : `ssh`, `ufw`, `fail2ban`, `pare-feu`, `port`, `cle-ssh`, `sudo`, `root`.
- **Système & Paquets** : `apt`, `depot`, `systemd`, `cron`, `paquet`.
- **Conteneurs & Applis** : `docker`, `conteneur`, `image`, `stack`, `dockge`, `reverse-proxy`, `npm`, `nextcloud`.
- **Bases de données & Stockage** : `postgresql`, `dump`, `wal`, `replication`, `primary`, `replica`, `luks`.

### 2. `parcours/base_saine.py` — Migration du parcours Base Saine

- **Chapitres (`section`)** :
  - "1. Préparation & Accès" (étapes `installer_ubuntu`, `premiere_connexion`).
  - "2. Authentification SSH" (étapes `creer_cle_ssh`, `copier_cle_ssh`, `tester_connexion_cle`, `desactiver_mot_de_passe`).
  - "3. Protection & Pare-feu" (étapes `installer_ufw`, `configurer_ufw`, `activer_ufw`, `installer_fail2ban`).
  - "4. Maintenance automatique" (étape `mises_a_jour_auto`).
- **Niveaux de lecture** :
  - Ajouter `essentiel`, `aller_plus_loin`, `aide_echec`, `bilan` et les légendes sur chaque commande.
  - Insérer les liens `[terme](lexique:terme)`.

### 3. `parcours/docker_apps.py` — Migration du parcours Docker & Applications

- **Chapitres (`section`)** :
  - "1. Moteur de conteneurs" (installation Docker & dépendances).
  - "2. Gestionnaire de stacks" (déploiement de Dockge).
  - "3. Applications initiales" (déploiement NPM, Uptime Kuma, Nextcloud, etc.).
- **Enrichissement** :
  - `essentiel`, `aller_plus_loin`, `aide_echec`, `bilan`, `legende` et liens lexique sur toutes les étapes.

### 4. `parcours/postgresql.py` — Migration du parcours PostgreSQL

- **Chapitres (`section`)** :
  - "1. Vérification du cluster"
  - "2. Opérations d'entretien & Optimisations"
  - "3. Sécurisation des accès"
- **Enrichissement** :
  - `essentiel`, `aller_plus_loin`, `aide_echec`, `bilan`, `legende` et liens lexique sur toutes les étapes.

### 5. `parcours/postgresql_replica.py` — Migration du parcours Réplication PostgreSQL

- **Chapitres (`section`)** :
  - "1. Préparation du primaire"
  - "2. Configuration du réplica"
  - "3. Synchronisation & Validation"
- **Enrichissement** :
  - `essentiel`, `aller_plus_loin`, `aide_echec`, `bilan`, `legende` et liens lexique sur toutes les étapes.

## Mode `--fake`

- Tester la navigation dans tous les parcours (`python main.py --fake`).
- S'assurer que les cartes d'explication, les chapitres dans la colonne de gauche, les légendes sous les commandes et le panneau de lexique s'affichent correctement pour chacun des parcours migrés.
- Exécuter le smoke test : `python main.py --fake --smoke` → code 0.

## Tests — `tests/test_parcours.py` & `tests/test_lexique.py`

- Le test automatique anti-lien-mort dans `tests/test_lexique.py` valide que **chaque lien `[terme](lexique:terme)`** présent dans n'importe quel parcours ou dans n'importe quelle définition du lexique pointe vers une clé existante dans `LEXIQUE`.
- Le garde-fou global dans `tests/test_parcours.py` s'assure qu'aucun nouveau champ texte ne contient de commande interdite et qu'aucune `legende` ne contient de saut de ligne `\n`.

## Critères d'acceptation

- `pytest` vert (code 0) ; `python main.py --fake --smoke` → code 0.
- Tous les parcours dans `parcours/*.py` utilisent les champs `section`, `essentiel`, `legende`, `aide_echec`, `bilan` et comportent des liens vers le lexique.
- `parcours/lexique.py` contient des définitions valides pour l'ensemble des clés référencées.
- `PLAN.md` : ligne de la brique 39 passée à « ✅ faite » (ou « ⬜ à faire » si l'implémentation est faite par la suite).

## Hors périmètre

- Toute modification de la logique d'exécution du moteur ou des commandes SSH sous-jacentes.
- Modification des pages hors assistant d'installation.
