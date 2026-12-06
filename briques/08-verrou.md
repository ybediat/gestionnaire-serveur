# Brique 08 — Verrou de l'application

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> S'appuie sur le socle (00). L'appli donne un accès root au serveur : on veut pouvoir la
> verrouiller par un mot de passe maître — optionnel, activable après coup sans rien casser,
> comme demandé par l'utilisateur (« pas urgent mais facilement ajoutable »).

## Objectif

Un mot de passe maître optionnel demandé au lancement, et un petit coffre chiffré qui permet
enfin de mémoriser le mot de passe SSH entre les sessions (jusqu'ici mémoire seulement).

## À livrer

1. **Dépendance** : ajouter `cryptography` à `requirements.txt`.
2. **`core/vault.py`** (pur, testable) :
   ```python
   class Vault:
       def is_enabled(self) -> bool                 # fichiers présents ?
       def enable(self, password: str)              # crée salt + vérificateur + coffre vide
       def unlock(self, password: str) -> bool      # False si mauvais mot de passe
       def disable(self)                            # supprime les fichiers (confirmation en amont)
       def change_password(self, old, new) -> bool
       def get_secret(self, key) -> str | None ; def set_secret(self, key, value)
   ```
   - Dérivation : `scrypt` (sel aléatoire) → clé Fernet ; vérificateur = hash séparé du même
     mot de passe (jamais la clé elle-même). Fichiers `vault.meta` + `vault.enc` à côté de
     `config.json`, ajoutés au `.gitignore`. Aucun secret ni clé en clair sur le disque.
3. **Au lancement** (`main.py` / main_window) : si `vault.is_enabled()` → dialogue mot de passe
   (masqué) AVANT d'afficher la fenêtre ; 3 échecs → l'appli se ferme. En `--fake`/`--smoke`,
   ignorer le verrou (développement).
4. **`modules/securite.py`** — `get_page()` → PageDef("securite", "Sécurité", 70, …) :
   - État du verrou (activé/désactivé) + boutons Activer / Changer le mot de passe /
     Désactiver (confirmation danger : supprime aussi les secrets mémorisés).
   - Activation : saisie double du mot de passe, refus si vide ou différent.
   - `ToggleSwitch` « Mémoriser le mot de passe SSH (chiffré) » — actif seulement si verrou
     activé. Coché : au prochain login SSH réussi par mot de passe, le stocker via
     `set_secret("ssh_password", …)`. Décoché : effacer le secret.
5. **Intégration connexion** (retouche minimale du point de connexion du socle) : avant de
   demander le mot de passe SSH à l'utilisateur, tenter `vault.get_secret("ssh_password")`
   si le coffre est déverrouillé.

## Fixtures

Aucune (rien ne touche le serveur). Vérifier seulement que la page s'affiche en `--fake`.

## Tests

`tests/test_vault.py` : enable → unlock bon/mauvais mot de passe, round-trip d'un secret,
change_password conserve les secrets, disable supprime les fichiers, coffre verrouillé →
`get_secret` lève ou renvoie None (choisir et documenter).

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0 (verrou ignoré en fake).
- Manuel (sans `--fake`, sans se connecter) : activer le verrou, relancer → mot de passe
  demandé, mauvais → refus, bon → ouverture ; désactiver → plus de dialogue et fichiers
  supprimés.
- Commit « Brique 08 : verrou de l'application ».

## Hors périmètre

Multi-utilisateurs, verrouillage automatique après inactivité, agent SSH / clés chiffrées
(la clé privée reste gérée par l'utilisateur).
