# Brique 19 — Assistant multi-cibles & Parcours Réplica PostgreSQL

> Contexte : appli PySide6 pilotant des serveurs Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend de la brique **12** (moteur de parcours) et **14** / `postgresql.py` (PostgreSQL Docker).
>
> Besoin : étendre le moteur d'assistant pour gérer **deux connexions SSH cibles simultanées**
> (un serveur Primaire et un serveur Réplica), afin de dérouler un parcours complet de réplication
> PostgreSQL haute disponibilité sous Docker sans manipulation manuelle de fichiers de configuration.

> **Mise à jour (13/08/2026) — la réplication passe désormais par un tunnel SSH.**
> Le moteur multi-cibles décrit ici est inchangé, mais le *contenu* du parcours a été
> retravaillé : plus aucun port n'est ouvert sur le réseau. Le réplica rejoint le primaire
> par un **tunnel SSH permanent** (service systemd, compte restreint `pgtunnel` réutilisé),
> le primaire reste sur `127.0.0.1`, `pg_hba.conf` autorise `samenet` (connexion tunnelée)
> au lieu de l'IP du réplica, et le port SSH du primaire est injecté via le jeton
> `__PRIMARY_SSH_PORT__`. Les paragraphes ci-dessous mentionnant la réouverture du port et
> l'autorisation par `__REPLICA_HOST__` décrivent l'**ancienne** approche : la vérité est
> dans le code.
>
> **Fusion (13/08/2026).** Le parcours `postgresql_replica.py` **n'existe plus** : son contenu
> a été fusionné dans `parcours/postgresql.py` (partie 2, « Ajouter un réplica », après l'étape
> de couture `jalon_replica`). Le moteur multi-cibles reste identique ; la page ne réclame la
> **seconde connexion** (onglet Réplica) qu'au moment d'exécuter une étape `cible="replica"`.
> Les tests correspondants vivent dans `tests/test_parcours_replica.py` et ciblent « postgresql ».

## Principe

Jusqu'à la brique 18, le moteur `DeroulementParcours` pilote un **seul serveur cible** (`self._ssh`).
Pour mettre en place un réplica PostgreSQL (ou toute architecture distribuée), l'assistant doit pouvoir :

1. Maintenir **deux connexions SSH distinctes** : `primaire` (source) et `replica` (destination).
2. Spécifier sur quelle cible chaque étape (ou chaque commande) s'exécute (`cible="primaire"` ou `cible="replica"`).
3. Transmettre automatiquement les informations croisées entre les cibles : IP du primaire (`__PRIMARY_HOST__`), IP du réplica (`__REPLICA_HOST__`) et secret de réplication (`__REPLICA_PASSWORD__`).
4. Effectuer un bootstrap propre avec `pg_basebackup` sous Docker (avec l'option `-R` qui génère automatiquement `standby.signal` et `postgresql.auto.conf`).

---

## 1. Évolutions de l'Architecture & du Moteur

### A. Modèle d'étape étendu (`core/parcours.py`)

Ajout du champ `cible` dans la dataclass `Etape` :

```python
@dataclass(frozen=True)
class Etape:
    etape_id: str
    titre: str
    explication: str
    type: str = "commandes"           # "commandes" | "manuelle" | "speciale"
    cible: str = "primaire"           # "primaire" | "replica" | "locale"
    condition: str | None = None
    check: str | None = None
    commandes: tuple[Commande, ...] = ()
    verification: str | None = None
    requiert: tuple[str, ...] = ()
    sensible: bool = False
    optionnelle: bool = False
    action_id: str = ""
```

* `cible="primaire"` : exécute le check/condition/commandes/vérification sur le serveur Primaire.
* `cible="replica"` : exécute les commandes sur le serveur Réplica.
* `cible="locale"` : exécute des traitements locaux (ex. génération de clés SSH ou jetons).

### B. Moteur multi-SSH (`DeroulementParcours`)

Le moteur n'accepte plus une instance SSH unique, mais un dictionnaire de connexions cibles :

```python
class DeroulementParcours(QObject):
    def __init__(
        self,
        parcours: Parcours,
        services_ssh: dict[str, SshService],  # {"primaire": ssh1, "replica": ssh2}
        config,
        *,
        targets_info: dict[str, dict[str, str]],  # ip, user, etc. par cible
        actions: dict[str, Callable] | None = None,
        demander_sudo: Callable[[str], str | None] | None = None,
    ):
        ...
```

* Lors de l'exécution d'une étape, `DeroulementParcours` sélectionne `self._services_ssh[etape.cible]`.
* Demande de mot de passe `sudo` : `demander_sudo(cible_id)` permet de demander et mémoriser indépendamment les mots de passe sudo pour le primaire et le réplica.

### C. Jetons croisés dynamiques

Pour les étapes multi-cibles, le moteur fournit un ensemble de jetons substitués automatiquement :

* `__PRIMARY_HOST__` : IP / hôte du serveur primaire.
* `__REPLICA_HOST__` : IP / hôte du serveur réplica.
* `__REPLICA_USER__` : Utilisateur de réplication PostgreSQL (`replicator`).
* `__REPLICA_PASSWORD__` : Secret fort généré dynamiquement par le moteur (jeton `__ALEA__` partagé entre les deux cibles).

---

## 2. Évolutions de l'Interface Graphique (`modules/installation.py`)

La zone haute de la page d'installation s'adapte lorsque le parcours sélectionné nécessite plusieurs cibles :

1. **Onglets / Bandeaux Cibles** :
   * Carte **Serveur Primaire** (Connexion SSH #1).
   * Carte **Serveur Réplica** (Connexion SSH #2).
2. **Indicateurs d'état** : Pastilles de connexion distinctes pour chaque serveur.
3. **Affichage dans la liste des étapes** : Un badge visuel (`[Primaire]` / `[Réplica]`) indique sur quelle machine l'étape va agir.

---

## 3. Contenu du Parcours Réplica (`parcours/postgresql_replica.py`)

Le parcours déroule la séquence exacte de mise en place de la réplication physique (Streaming Replication) sous Docker :

```python
_COMPOSE_REPLICA = """\
services:
  db-replica:
    image: postgres:17-alpine
    container_name: postgres-replica
    restart: unless-stopped
    ports:
      - 5432:5432
    volumes:
      - ./data:/var/lib/postgresql/data
    environment:
      - POSTGRES_PASSWORD=__ALEA__
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U postgres"]
      interval: 5s
      timeout: 5s
      retries: 5
"""
```

### Étapes du Parcours Réplica :

#### Étape 1 : `verifier_primaire` (Cible: Primaire)
* **Description** : S'assure que PostgreSQL Docker est actif sur le primaire et configuré en `wal_level = replica`.
* **Check** : `sudo docker exec postgres-db psql -U postgres -tAc "SHOW wal_level;" | grep -qx replica`

#### Étape 2 : `creer_role_replication` (Cible: Primaire)
* **Description** : Crée l'utilisateur PostgreSQL `replicator` doté du privilège `REPLICATION`.
* **Commande** :
  ```bash
  sudo docker exec postgres-db psql -U postgres -c "CREATE ROLE replicator WITH REPLICATION LOGIN PASSWORD '__REPLICA_PASSWORD__';"
  ```
* **Check** : `sudo docker exec postgres-db psql -U postgres -tAc "SELECT 1 FROM pg_roles WHERE rolname='replicator';" | grep -qx 1`

#### Étape 3 : `autoriser_ip_replica` (Cible: Primaire, Sensible)
* **Description** : Ajoute une règle d'accès dans `pg_hba.conf` du conteneur primaire autorisant l'IP du Réplica (`__REPLICA_HOST__`) à se connecter en mode réplication, et ouvre le pare-feu UFW sur le port 5432 pour cette IP uniquement.
* **Commandes** :
  ```bash
  sudo docker exec postgres-db sh -c 'echo "host replication replicator __REPLICA_HOST__/32 md5" >> /var/lib/postgresql/data/pg_hba.conf'
  sudo docker exec postgres-db psql -U postgres -c "SELECT pg_reload_conf();"
  sudo ufw allow from __REPLICA_HOST__ to any port 5432 comment 'PostgreSQL Replication'
  ```

#### Étape 4 : `preparer_dossier_replica` (Cible: Réplica)
* **Description** : Prépare le dossier de la stack `__STACKS_DIR__/postgres-replica` sur le serveur réplica et crée le fichier `compose.yaml`.
* **Commandes** :
  ```bash
  sudo mkdir -p __STACKS_DIR__/postgres-replica/data
  ```

#### Étape 5 : `bootstrap_pg_basebackup` (Cible: Réplica)
* **Description** : Exécute `pg_basebackup` depuis le réplica vers le primaire pour copier l'intégralité des données et générer automatiquement le fichier `standby.signal`.
* **Commande** :
  ```bash
  sudo docker run --rm -v __STACKS_DIR__/postgres-replica/data:/var/lib/postgresql/data postgres:17-alpine pg_basebackup -h __PRIMARY_HOST__ -p 5432 -U replicator -D /var/lib/postgresql/data -Fp -Xs -P -R
  ```
  *(Le mot de passe `__REPLICA_PASSWORD__` est transmis via `PGPASSWORD=__REPLICA_PASSWORD__` en variable d'environnement du conteneur temporaire).*

#### Étape 6 : `demarrer_replica` (Cible: Réplica)
* **Description** : Démarre le conteneur PostgreSQL Réplica sous Docker Compose.
* **Commande** :
  ```bash
  sudo docker compose -f __STACKS_DIR__/postgres-replica/compose.yaml up -d
  ```

#### Étape 7 : `verifier_streaming_replication` (Cible: Primaire)
* **Description** : Interroge le primaire pour confirmer que le réplica est connecté et en train de streamer les journaux WAL en temps réel.
* **Verification** :
  ```bash
  sudo docker exec postgres-db psql -U postgres -c "SELECT client_addr, state, sync_state FROM pg_stat_replication;"
  ```
* **Check** : `sudo docker exec postgres-db psql -U postgres -tAc "SELECT count(*) FROM pg_stat_replication;" | grep -qv 0`

#### Étape 8 : `verifier_etat_standby` (Cible: Réplica)
* **Description** : Vérifie que le serveur réplica répond bien `true` à `pg_is_in_recovery()` (mode lecture seule / Standby).
* **Verification** :
  ```bash
  sudo docker exec postgres-replica psql -U postgres -tAc "SELECT pg_is_in_recovery();" | grep -qx true
  ```

---

## 4. Tests et Simulation (`--fake`)

* **Support Fake multi-cibles** : Le composant `FakeParcoursSsh` est instancié séparément pour `primaire` et `replica`, maintenant deux ensembles de marqueurs distincts.
* **Tests unitaires (`tests/test_parcours_replica.py`)** :
  - Validation de la transmission du mot de passe de réplication `__REPLICA_PASSWORD__`.
  - Validation de l'isolation des commandes entre les deux cibles SSH.
  - Test d'interruption si le primaire ou le réplica échoue à une étape.

---

## Critères d'acceptation

1. `pytest` passe au vert sur les tests du moteur multi-cibles et du parcours réplica.
2. En mode `--fake`, l'utilisateur peut renseigner deux hôtes cibles, lancer le parcours réplica et observer le passage en vert successif des étapes sur le Primaire puis sur le Réplica.
3. Sur un vrai serveur, la commande `SELECT pg_is_in_recovery();` sur le réplica renvoie `true` et `pg_stat_replication` sur le primaire affiche la connexion active.
