# Brique 16 — Profils de serveurs (multi-serveurs, bascule)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du socle (00) ; tient compte des briques 07 (services.json), 08 (coffre),
> 10 (disque), 11 (comptes Postgres, historique console) et 15 (planification) dont les
> données et secrets deviennent « par serveur » — sans modifier leur code.
>
> Besoin utilisateur : gérer **plusieurs serveurs** depuis la même appli — un second serveur
> à soi, un ancien et un nouveau qui coexistent le temps d'une migration, ou les serveurs
> d'autres utilisateurs (projet destiné à l'open source). **Un seul serveur actif à la
> fois** : on bascule d'un profil à l'autre en deux clics. Les connexions simultanées
> (fenêtres multiples) et la vue d'ensemble « santé de tous mes serveurs » sont des idées
> futures, hors périmètre.

## Principe

Un **profil** = un serveur complet : connexion SSH, chemins, conteneurs, disque de
sauvegarde, planification, données locales (`services.json`, `pg_accounts.json`) et secrets
du coffre. Le routage se fait **entièrement dans le socle** : `Config` et `Vault` gardent
leur API exacte mais lisent/écrivent dans le profil actif. **Aucun module métier
(`modules/*.py`) n'est modifié** — c'est le critère de réussite architectural.

## À livrer

1. **`core/profils.py`** — logique pure, sans Qt, testable :
   ```python
   PROFIL_DEFAULTS: dict   # clés par serveur (voir répartition ci-dessous)
   GLOBAL_DEFAULTS: dict   # refresh_seconds, backup_warn_days, backup_stall_seconds
   def nouveau_id() -> str                       # uuid4().hex[:8], stable, jamais dérivé du nom
   def valider_nom(nom, profils) -> list[str]    # non vide, unique (messages en français)
   def migrer_v1(donnees: dict) -> dict          # config plate v1 → structure v2 (pur)
   def secret_key(profil_id, cle) -> str         # "srv:<id>:<cle>"
   ```
   **Répartition des clés actuelles** — par profil : `host`, `alt_host`, `port`, `user`,
   `key_path`, `stacks_dir`, `backup_dir`, `nextcloud_container`, `postgres_container`,
   `nextcloud_db`, `nextcloud_backup_paths`, `pg_account_postgres`, `pg_account_nextcloud`,
   `remember_ssh_password`, `backup_target`, `backup_target_chiffre`, `crypt_mount`,
   `crypt_mapper`, `crypt_luks_uuid`, `remember_disk_passphrase`, `auto_backup_*`.
   Globales : `refresh_seconds`, `backup_warn_days`, `backup_stall_seconds`.

2. **`core/config.py`** — nouveau format `config.json` **version 2** :
   ```json
   { "version": 2, "profil_actif": "a1b2c3d4",
     "global": { "refresh_seconds": 10, "…": "…" },
     "profils": [ { "id": "a1b2c3d4", "nom": "Mon serveur", "host": "…", "…": "…" } ] }
   ```
   - `get`/`set` **inchangés en signature et en comportement d'erreur** (KeyError sur clé
     inconnue) : ils routent vers le profil actif ou le bloc global selon la clé.
   - Nouvelles méthodes : `profils() -> list[dict]` (id + nom au minimum),
     `profil_actif_id()`, `nom_profil_actif()`, `activer(id)`, `creer(nom, depuis_id=None)`
     (vierge ou duplication — la duplication copie les réglages, **jamais** les secrets ni
     les données locales), `renommer(id, nom)`, `supprimer(id)` (refusé sur le profil actif
     et sur le dernier profil), `chemin_donnees_profil() -> str` (dossier
     `profils/<id_actif>/` à côté de `config.json`, créé à la demande).
   - **Migration automatique au chargement** : fichier v1 (sans `"version"`) → copie de
     sûreté `config.json.bak-v1`, puis `migrer_v1` : clés globales extraites, le reste
     devient un profil unique « Mon serveur » (id généré, marqueur `"secrets_v1": true`),
     et les fichiers `services.json` / `pg_accounts.json` existants sont **déplacés** dans
     `profils/<id>/`. Fichier absent → v2 vierge avec un profil « Mon serveur » vide.
     Fichier v2 → chargement direct. Migration idempotente et sans perte.

3. **`core/vault.py`** — namespacing transparent des secrets : `get_secret(cle)` /
   `set_secret(cle, valeur)` préfixent en interne avec `secret_key(profil_actif, cle)`.
   Les appelants existants (`ssh_password`, `disk_passphrase`, `pg_password:<id>`,
   `console_history`) deviennent par profil **sans changer une ligne chez eux** ;
   l'historique console par serveur est un comportement voulu. Migration : dans
   `unlock()`, après succès, si le profil actif porte `secrets_v1`, renommer les clés
   nues connues (`ssh_password`, `disk_passphrase`, `console_history`, `pg_password:*`)
   vers leur forme préfixée puis effacer le marqueur — idempotent, silencieux.

4. **Chemins de données par profil** : `services_perso.services_json_path(config)` et
   `pg_accounts.pg_accounts_json_path(config)` retournent désormais
   `<config.chemin_donnees_profil()>/…` (seul changement hors socle : ces deux fonctions,
   signatures intactes).

5. **`core/ssh.py`** — `stop_all_streams()` sur les DEUX services : stoppe proprement les
   flux vivants (`_live_streams`). Indispensable à la bascule : en `--fake`, un flux
   `follow` tourne sinon indéfiniment après destruction des pages.

6. **`ui/main_window.py`** — l'interface de bascule :
   - **Sélecteur de serveur** en haut de la barre latérale (sous « Serveur ») :
     `SafeComboBox` (custom_widgets) listant les profils par nom, entrée
     « Gérer les serveurs… » en dernière position.
   - **Bascule** : si connecté ou flux en cours → fenêtre à trois choix (29/12/2026,
     `_demander_bascule`) : « Vous allez être déconnecté de <actuel>. Voulez-vous : »
     **Se connecter à <nom>** (bascule puis `request_connect()`), **Voir <nom>**
     (bascule sans connexion), **Annuler** (Échap, défaut si un geste serait coupé :
     les deux autres boutons passent alors en rouge) ; puis
     `stop_all_streams()` + `disconnect()` + `config.activer(id)` + purge du cache mot de
     passe (`_password_cache`) + **reconstruction complète des pages** (vider le stack et
     la nav, `deleteLater`, re-dérouler `_load_pages()` — même mécanique qu'au démarrage) +
     retour à l'Accueil. Connexion au nouveau serveur seulement sur « Se connecter »
     (déconnecté au départ : bascule sans question ni connexion). Une commande mise
     en file sous l'ancienne connexion n'est jamais envoyée sur la nouvelle
     (`run_async` relève le client visé). Journal : « Bascule vers le serveur <nom>. »
   - **Dialogue « Gérer les serveurs… »** : liste, Ajouter (vierge ou « dupliquer le
     serveur actuel »), Renommer, Supprimer. Suppression = confirmation **danger**
     explicite : efface le profil de `config.json`, ses secrets du coffre (si
     déverrouillé), et le dossier local `profils/<id>/` (uniquement ce dossier, sur le PC —
     le serveur n'est jamais touché). Refus poli sur profil actif / dernier profil.
   - **Titre et statut** : titre « Gestionnaire Serveur — <nom> » ; chip SSH
     « SSH : <état> — <nom> (<host>) ». Le `SettingsDialog` affiche en tête le nom du
     profil édité (« Réglages du serveur : <nom> ») — le reste du dialogue est inchangé.

7. **Mode `--fake`** : la bascule est purement locale, **aucune nouvelle fixture**. Le
   scénario de démo : créer « Serveur 2 », basculer, vérifier que tout suit, revenir.

## Tests

`tests/test_profils.py` : `migrer_v1` (valeurs conservées, répartition global/profil,
marqueur `secrets_v1`) ; routage `get`/`set` (profil vs global, KeyError intact) ;
`activer` change les valeurs lues ; `creer`/duplication (secrets non copiés) ;
`supprimer` refusé sur actif/dernier ; `valider_nom` ; `secret_key` ; namespacing et
migration des secrets sur un faux vault (dict) — idempotence ; chemins de données qui
suivent le profil actif ; chargement d'un fichier v2 existant et d'un fichier absent.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0 avec un `config.json` v1,
  v2, et absent (les trois cas).
- `--fake` manuel : le sélecteur montre « Mon serveur » (issu de la migration, réglages
  intacts — vérifier `host` et `stacks_dir` à l'écran) ; créer « Serveur 2 », basculer
  (confirmation si connecté), le titre, les Réglages et le tableau de bord suivent ;
  re-basculer : les réglages du premier sont intacts ; supprimer « Serveur 2 » (inactif)
  avec confirmation ; `services.json` d'origine retrouvé dans `profils/<id>/` et la page
  « Mes services » fonctionne comme avant.
- `config.json.bak-v1` présent après migration ; aucun module de `modules/` modifié.

## Hors périmètre

Connexions simultanées (fenêtres multiples), vue d'ensemble multi-serveurs sur l'Accueil,
import/export de profils, partage de secrets entre profils, migration retour v2→v1.
