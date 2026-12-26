# Brique 31 — Module « Dépannage » (diagnostic guidé)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du socle (00) et lit ce que produisent les autres pages. **Nouvelle page**, pas un
> parcours (voir la justification ci-dessous).
>
> Besoin : tous les parcours vont du vide vers un serveur qui marche. Aucun ne part d'un serveur
> **qui marchait et ne marche plus** — alors que c'est le moment où on a le plus besoin d'aide
> et le moins de sang-froid. Ce module apprend à **chercher** plutôt qu'à taper : symptôme →
> vérifications ordonnées → interprétation → réparation proposée.

## Découpage en lots (arrêté le 25/07/2026)

Deuxième brique de la phase 3, à écrire **d'affilée avec la 32** : les deux partagent le code
couleur, le rapport, et surtout les mêmes commandes de lecture (`openssl s_client`, `df`,
`docker inspect`, `systemctl`).

| Lot | Livrable |
|---|---|
| F | **Socle diagnostic partagé 31↔32.** Dans `ui/helpers.py` : `pastille(niveau)` (extraction du privé de `main_window`), `BandeauVerdict` (généralisation de `verdict_test` / `_afficher_verdict` de `modules/restauration.py`), `bouton_copier(fournisseur)` (extraction du motif presse-papiers de `confirm_action`). Dans `core/diagnostic.py` (neuf) : le moteur d'interprétation et **tous les parseurs communs aux deux briques**. Plus les fixtures « serveur malade / mal réglé », écrites une seule fois. |
| G | `diagnostics.py` : les `Verification`, `Geste` et `Symptome` (§1-3) + `tests/test_diagnostics.py`. |
| H | `modules/depannage.py` (§4), `MODULE_IDS`, rapport, événement d'historique, entrée depuis le Tableau de bord. |

**Le lot F est le point de mutualisation de la phase** — c'est lui qui évite d'écrire deux fois
le même parsing. Contenu de `core/diagnostic.py`, sur le modèle de `core/apt.py` /
`core/fail2ban.py` (constantes et regex compilées en tête, dataclasses de résultat, parseurs qui
ne lèvent jamais, fonctions de jugement en fin de fichier) :

- `evaluer(sortie, code, motif_probleme, motif_ok, seuil) -> Verdict`, quatre états
  (`CONFIRMEE` / `ECARTEE` / `SUSPECTE` / `INDETERMINE`) ; **code retour non nul → `INDETERMINE`**,
  jamais « problème » : une commande absente n'est pas une panne.
- Parseurs partagés avec la 32 : `df -h`, `df -i`, `docker inspect` (`RestartCount` **et**
  `RestartPolicy.Name`), `openssl x509 -noout -enddate` → jours restants (le calcul à tester
  sérieusement, certificat déjà expiré compris), `journalctl --disk-usage`, `daemon.json`,
  `systemctl is-active|is-enabled`, `dmesg` OOM.
- `modules/sante.py` a déjà un `parse_df` pour `df -h` : le déplacer ici ou l'appeler, pas le
  refaire.
- Le niveau rendu reste celui de la brique 24 (`info` / `reussite` / `probleme`) — pas de
  quatrième palette.

**Commandes neuves à couvrir dans `FakeSshService`** : `journalctl`, `openssl s_client`, `df -i`
et `systemctl is-active|is-enabled` **n'existent nulle part dans le code aujourd'hui**. Chacune
doit avoir sa ligne dans la table (première regex qui matche gagne). `docker inspect --format`
et `df -h` ont déjà des entrées : vérifier qu'elles ne captent pas les nouvelles.

**Ordre de la page** : `order=64` (voir la correction de numérotation notée dans
`briques/21-postgres.md` — les briques 21 et 31 réclamaient toutes deux « juste après `sante` »).

**Réutilisations déjà en place**, à ne pas réécrire : `substituer_jetons` de `core/parcours.py`
pour `__STACKS_DIR__` / `__BACKUP_DIR__` ; le mécanisme `open_page` + `set_params` de
`ui/main_window.py` (implémentation de référence dans `modules/logs.py`, appel gardé par
`page_exists` dans `modules/dashboard.py`) ; la liste noire de commandes de
`tests/test_parcours.py`, à étendre ici à `restart`, `stop`, `truncate`, `>` et tout
`sudo systemctl` autre que `is-active`.

## Pourquoi un module et pas un parcours

Trois raisons, dont deux techniques et une pédagogique :

1. **La cible n'est pas la même.** La page Installation pilote une connexion SSH **dédiée** vers
   un serveur à installer. Un dépannage porte sur le **serveur actif** de l'appli, avec sa config,
   ses chemins, ses conteneurs. Réutiliser la page Installation obligerait à s'y reconnecter.
2. **Un diagnostic n'est pas linéaire.** Un parcours est une suite ordonnée d'étapes idempotentes
   avec un test « déjà fait ? ». Un diagnostic est un arbre : le résultat d'une vérification
   décide de la suivante. Le moteur de la 12 ne sait pas brancher, et le tordre pour ça
   l'abîmerait.
3. **L'état recherché n'est pas « fait »**, c'est « compris ». Une vérification qui répond
   « le disque est plein » n'est ni réussie ni échouée : elle est **informative**. Les états du
   moteur de parcours ne veulent rien dire ici.

## Principe : symptôme → pistes → geste

La page présente une liste de **symptômes** en langage d'utilisateur, pas de technicien :

- « Un service ne répond plus »
- « Le serveur est lent »
- « Il n'y a plus de place sur le disque »
- « Un conteneur redémarre en boucle »
- « Je n'arrive plus à me connecter en SSH »
- « Un site en HTTPS affiche une erreur de certificat »

On choisit un symptôme → le module exécute une **suite de vérifications en lecture seule**, dans
un ordre qui va du plus fréquent au plus rare, et affiche pour chacune : ce qu'elle regarde, la
commande exacte, le résultat, et **son interprétation** (vert = écarté, orange = suspect,
rouge = c'est probablement ça). Quand une piste est confirmée, un **geste de réparation** est
proposé — jamais exécuté automatiquement, toujours derrière `confirm_action`.

## Le cas « SSH ne répond plus » — l'honnêteté d'abord

Une appli qui a besoin de SSH ne peut pas diagnostiquer une panne de SSH. Ce symptôme est donc
**une checklist locale**, sans aucune commande : vérifier que le PC a du réseau, tester le ping,
tester le port (`Test-NetConnection` côté Windows, donné à copier), distinguer les trois causes
par ordre de fréquence (IP du serveur changée — d'où le bail statique de la fiche 25 ; UFW ou
fail2ban qui a banni **votre** IP après des essais ratés ; sshd arrêté), et le recours final :
un écran et un clavier sur la machine. Avec la commande de déban fail2ban à taper sur place.

Le dire franchement plutôt que de proposer un bouton qui ne peut pas marcher — c'est la même
règle que le mode fake absent de la brique 23.

## À livrer

### 1. `diagnostics.py` (racine) — le contenu, en donnée

Même philosophie que `postgres_fiches.py` (brique 21) et `parcours/*.py` : contribuable sans
toucher au moteur.

```python
@dataclass(frozen=True)
class Verification:
    verif_id: str
    libelle: str              # « Le conteneur tourne-t-il ? »
    commande: str             # avec les jetons __STACKS_DIR__, __BACKUP_DIR__… de la brique 12
    explication: str          # ce qu'on regarde et pourquoi c'est la première question
    interpretation: str       # comment lire la sortie : quel motif = quel diagnostic
    motif_probleme: str = ""  # regex ; trouvée dans la sortie → piste CONFIRMEE
    motif_ok: str = ""        # regex ; trouvée → piste ECARTEE
    seuil: str = ""           # pour les vérifications numériques (ex. "disque>90")
    geste_id: str = ""        # réparation proposée si confirmée

@dataclass(frozen=True)
class Geste:
    geste_id: str
    libelle: str              # « Redémarrer le conteneur »
    commande: str
    explication: str          # ce que ça fait, ce que ça ne répare pas, ce que ça coupe
    sensible: bool = True     # par défaut oui : on répare un serveur en panne

@dataclass(frozen=True)
class Symptome:
    symptome_id: str
    titre: str                # en langage d'utilisateur
    description: str
    verifications: tuple[str, ...]   # ids, dans l'ordre
    manuel: bool = False             # True = checklist locale (cas SSH)
```

**Règle de rédaction, testée** : toute `commande` d'une `Verification` est en **lecture seule**.
Aucune vérification ne modifie quoi que ce soit — c'est ce qui permet de lancer un diagnostic
complet sans réfléchir. Les modifications vivent exclusivement dans les `Geste`.

### 2. Les vérifications à écrire

Regroupées par domaine, réutilisables entre symptômes (c'est tout l'intérêt de les indexer
par id) :

- **Conteneur** : existe (`docker ps -a`), tourne, code de sortie, **nombre de redémarrages**
  (`docker inspect --format '{{.RestartCount}}'` — le signe d'une boucle), dernières lignes de
  log (`docker logs --tail 50`), port publié (`docker port`), santé (`Health.Status` si définie).
- **Système** : disque (`df -h`, seuil 90 %), **inodes** (`df -i` — le disque « plein » alors
  qu'il reste de la place, panne classique et incompréhensible sans ça), RAM et swap,
  charge (`uptime`), **OOM killer** (`dmesg | grep -i "killed process"` — le conteneur qui
  disparaît sans raison), heure système (`timedatectl` : une horloge décalée casse les
  certificats et rend les logs illisibles).
- **Docker** : démon vivant (`systemctl is-active docker`), espace pris par les logs de
  conteneurs (`du` sur `/var/lib/docker/containers/*/*-json.log` — voir brique 32), images
  orphelines.
- **Journal systemd** — la page Logs ne lit que `docker logs` ; ici on lit
  `journalctl -u ssh -n 50 --no-pager`, `journalctl -u docker`, et `fail2ban-client status sshd`.
  C'est le complément qui manquait, et sa place naturelle est le dépannage.
- **Réseau / HTTPS** : port en écoute (`ss -lntp`), résolution DNS (`getent hosts`),
  **date d'expiration d'un certificat** (`openssl s_client … | openssl x509 -noout -enddate`),
  règles UFW (`ufw status numbered`).

### 3. Les gestes de réparation

Volontairement peu nombreux, tous derrière `confirm_action`, tous expliqués — dont **ce qu'ils
ne réparent pas** :

- redémarrer un conteneur (« si la cause est un disque plein, ça ne tiendra pas cinq minutes ») ;
- redémarrer une stack (`docker compose restart`) ;
- débannir une IP dans fail2ban ;
- ouvrir un port UFW manquant ;
- purger les logs d'un conteneur précis (`truncate -s 0` sur son fichier `-json.log`) ;
- relancer le démon Docker (`sudo systemctl restart docker` — **très sensible** : coupe tous les
  conteneurs sans `restart:` adéquat, lien vers la brique 32).

Interdits ici comme partout : `prune`, `rm -r`, `down -v`, suppression de données. Un dépannage
qui supprime, c'est un incident qui en devient deux.

### 4. `modules/depannage.py` — la page

`PageDef("depannage", "Dépannage", ordre juste après `sante`)`, ajouté à `MODULE_IDS`.

- Colonne gauche : les symptômes. Colonne droite : le déroulé des vérifications, chacune en
  ligne repliable (pastille de couleur, libellé, commande en monospace, sortie, interprétation).
- Bouton **« Diagnostiquer »** : enchaîne les vérifications du symptôme, en `run_async`, sans
  jamais bloquer l'interface. Un bouton **« Tout vérifier »** exécute **toutes** les
  vérifications lecture seule des symptômes non manuels : c'est le bilan de santé complet, utile
  même quand rien ne va mal.
- **Synthèse en tête** : « 2 pistes confirmées, 1 suspecte » avec le même code couleur que la
  brique 24 (`info` gris / `reussite` vert / `probleme` rouge brique) — ne pas réinventer une
  quatrième palette.
- **Rapport** : bouton « Copier le rapport » (texte : symptôme, commandes, sorties, conclusions).
  C'est ce qu'on colle sur un forum pour demander de l'aide — et ça évite le « ça marche pas »
  sans information. **Avertir** que le rapport peut contenir des noms de domaine et des chemins,
  et qu'il faut le relire avant de le publier.
- Un diagnostic lancé écrit **un** événement dans l'historique (brique 24) : le résultat, pas
  chaque vérification.
- Depuis le Tableau de bord, un conteneur arrêté ou en boucle propose « Diagnostiquer » →
  `open_page("depannage", symptome_id="conteneur_boucle", conteneur=…)`.

## Fixtures — pour `pytest` d'abord, pour la démo ensuite

**Cadrage du 24/07/2026** (voir `CLAUDE.md`, §Mode fake) : ces sorties « serveur malade » ont
beaucoup plus de valeur comme **données de test** que comme démo cliquable. Elles sont donc
écrites une fois, dans `fixtures/`, et consommées **par `pytest`** pour vérifier le moteur
d'interprétation (§Tests) : disque à 96 % → piste confirmée, `RestartCount` à 47 → boucle
détectée, certificat à 5 jours → alerte. C'est ce qui ne se dégrade pas avec le temps.

Fixtures à écrire : `docker_inspect_restartcount.txt`, `docker_logs_erreur.txt`, `df_plein.txt`,
`df_inodes.txt`, `dmesg_oom.txt`, `journalctl_ssh.txt`, `journalctl_docker.txt`, `ss_lntp.txt`,
`openssl_enddate.txt`, `timedatectl.txt`, `systemctl_is_active.txt`. Les brancher aussi dans la
table de `FakeSshService` (obligation minimale : `--fake --smoke` doit passer, aucune
vérification ne doit exploser au parsing). Réutiliser `df.txt`, `free.txt`, `uptime.txt`,
`docker_ps.txt`, `fail2ban_status_sshd.txt` là où elles suffisent.

**Abandonné** : le sélecteur de scénario « tout va bien / serveur malade » dans la page. C'était
du travail d'interface au service d'une démo que personne ne regarde. Le jeu branché dans le
fake est celui du serveur malade — il est plus utile de voir des pistes confirmées au smoke test
que des vérifications toutes vertes.

## Tests — `tests/test_diagnostics.py` (sans Qt)

- **Toutes** les `Verification.commande` sont en lecture seule : aucune ne contient `rm`,
  `restart`, `stop`, `truncate`, `>`, `sudo systemctl` autre que `is-active`… (liste noire
  testée). C'est la garantie du bouton « Tout vérifier ».
- Aucune commande interdite dans les `Geste` (`prune`, `rm -r`, `down -v`) ; tous les gestes ont
  `sensible=True` sauf exception justifiée par un commentaire.
- Chaque `Symptome.verifications` référence des ids existants ; chaque `geste_id` existe.
- Chaque `explication` et `interpretation` non vide et > 150 caractères.
- Le moteur d'interprétation : `motif_probleme` trouvé → CONFIRMEE ; `motif_ok` → ECARTEE ;
  aucun des deux → SUSPECTE ; sortie vide ; code retour non nul (commande absente sur le
  serveur → l'interprétation doit être « indéterminé », pas « problème »).
- **Interprétation sur les fixtures réelles** (c'est ici que passe la valeur des fichiers
  « serveur malade ») : `df_plein.txt` → disque confirmé ; `df_inodes.txt` → inodes confirmés
  alors que l'espace paraît disponible ; `docker_inspect_restartcount.txt` → boucle détectée ;
  `dmesg_oom.txt` → OOM confirmé ; `openssl_enddate.txt` → nombre de jours restants exact, avec
  un cas de certificat déjà expiré. Chaque fixture est lue par au moins un test.
- Le symptôme SSH est `manuel=True` et n'a **aucune** commande.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- En `--fake` : « Un conteneur redémarre en boucle » conclut avec le compteur de redémarrages et
  propose le geste ; « plus de place » remonte le disque **et** les inodes ; « Tout vérifier »
  donne la synthèse « N pistes confirmées ». (Vérification manuelle ponctuelle — l'essentiel de
  ces cas est couvert par `pytest` sur les mêmes fixtures.)
- Le symptôme SSH affiche sa checklist sans exécuter la moindre commande.
- « Copier le rapport » produit un texte lisible et complet.
- Aucune vérification ne modifie le serveur (relecture + test).

## Hors périmètre

- Diagnostic automatique en arrière-plan, alertes, notifications.
- Réparation automatique (jamais : le module propose, l'utilisateur décide).
- Analyse de performance fine (profilage, `perf`, requêtes lentes — c'est la brique 21).
- Diagnostic réseau côté box ou fournisseur d'accès.
