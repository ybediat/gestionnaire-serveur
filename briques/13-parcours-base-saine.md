# Brique 13 — Parcours « Base saine » (Ubuntu vierge → serveur sécurisé)

> Contexte : appli PySide6 pilotant un serveur via SSH (`PLAN.md`, `CLAUDE.md`). Dépend de
> la brique **12** (moteur de parcours) — cette brique n'ajoute **que du contenu** : un
> fichier `parcours/base_saine.py`, une action spéciale « clé SSH », des fixtures, des tests.
> Le moteur n'est modifié en rien.
>
> Besoin : partir d'une installation Ubuntu fraîche et aboutir à une base saine — accès SSH
> par clé, mot de passe coupé, pare-feu, fail2ban, mises à jour de sécurité automatiques —
> en expliquant chaque étape à un débutant. Cible : **Ubuntu Server 26.04 LTS** nominal,
> **tolérance bureau** (Kubuntu/Lubuntu détecté et géré).

## Enjeu n°1 : ne JAMAIS scier la branche

L'ordre des étapes est une **garantie de sûreté**, pas une préférence :

1. la clé SSH est installée **et testée par une vraie seconde connexion** AVANT de couper
   l'authentification par mot de passe ;
2. `ufw allow OpenSSH` passe AVANT `ufw enable` ;
3. toute modification de la config sshd est validée par `sshd -t` AVANT `systemctl reload ssh`,
   et écrite dans un **drop-in** (`/etc/ssh/sshd_config.d/10-gestionnaire.conf`, préfixe bas
   pour être lu AVANT `50-cloud-init.conf`) — retour arrière = supprimer un fichier ;
4. le durcissement sshd `requiert` l'étape clé, et sa fiche rappelle : « gardez cette
   fenêtre connectée, testez une nouvelle connexion avant de fermer ».

Ces invariants sont **testés** (voir Tests) : quiconque réordonne le parcours casse pytest.

## Les étapes (`parcours/base_saine.py` — ids et commandes exactes)

Cas nominal : connexion avec l'**utilisateur non-root créé par l'installateur Ubuntu**
(le moteur gère le `sudo -S` — brique 12). Toutes les explications sont rédigées pour un
débutant : d'abord *pourquoi*, ensuite *ce que fait chaque morceau de la commande*.

| # | etape_id | Type | Contenu |
|---|---|---|---|
| 1 | `installer_ubuntu` | manuelle | Télécharger Ubuntu Server 26.04 LTS, clé USB (balenaEtcher/Rufus), l'installateur écran par écran, **cocher « Install OpenSSH server »**, noter l'utilisateur créé et l'IP affichée. Encadré « **Vous avez déjà un Ubuntu avec bureau (Kubuntu/Lubuntu) ?** » : ouvrir le terminal du bureau, `sudo apt-get update && sudo apt-get install -y openssh-server`, IP via `ip -4 a`. |
| 2 | `premiere_connexion` | manuelle | Expliquer SSH (« un terminal à distance, chiffré »), remplir le bandeau Serveur cible (IP, utilisateur, mot de passe) et **Tester**. La case se coche quand l'utilisateur confirme que le test passe. |
| 3 | `mises_a_jour` | commandes | check `LANG=C sudo apt-get -s upgrade \| grep -q "^0 upgraded"`. Actions : `sudo apt-get update` (timeout 300) puis `sudo DEBIAN_FRONTEND=noninteractive apt-get -y upgrade` (timeout 900). Pourquoi : on ne construit pas sur des paquets troués. |
| 4 | `desactiver_veille` | commandes, **condition** `systemctl get-default \| grep -q graphical` | check `systemctl is-enabled sleep.target 2>/dev/null \| grep -q masked`. Action `sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target`. Pourquoi : un PC de bureau s'endort pour économiser l'énergie ; un serveur doit veiller — LE piège classique du serveur-sur-Kubuntu. Non concernée sur Server. |
| 5 | `fuseau_horaire` | commandes | check `timedatectl show -p Timezone --value \| grep -qx Europe/Paris`. Action `sudo timedatectl set-timezone Europe/Paris`. Pourquoi : logs et sauvegardes horodatés comme l'appli (JJ/MM/AAAA, Europe/Paris). |
| 6 | `cle_ssh` | **speciale** `installer_cle_ssh` | check `grep -q gestionnaire-serveur ~/.ssh/authorized_keys`. Voir « Action spéciale » ci-dessous. Pourquoi : une clé ne se devine pas, un mot de passe si. |
| 7 | `durcir_sshd` | commandes, **sensible**, `requiert=("cle_ssh",)`, **condition** `test "$(id -un)" != root` | check `sudo sshd -T 2>/dev/null \| grep -q "^passwordauthentication no"`. Actions : heredoc → `sudo tee` du drop-in (`PasswordAuthentication no` + `PermitRootLogin no`), puis `sudo sshd -t`, puis `sudo systemctl reload ssh`. Vérification = le check. Si connecté **root** : non concernée, l'explication dit pourquoi (l'étape vous déconnecterait) — cas des serveurs historiques pilotés en root, hors périmètre v1. |
| 8 | `pare_feu` | commandes, **sensible** | check `sudo ufw status \| grep -q "Status: active"`. Actions : `sudo ufw allow OpenSSH` **puis** `sudo ufw --force enable`. Pourquoi : tout fermer sauf ce qu'on ouvre ; l'ordre qui sauve ; les ports des applis seront ouverts par le parcours suivant, au moment où on en a besoin. |
| 9 | `fail2ban` | commandes | check `systemctl is-active --quiet fail2ban`. Actions : `sudo apt-get install -y fail2ban`, heredoc → `sudo tee /etc/fail2ban/jail.local` (`[sshd]` + `enabled = true`), `sudo systemctl enable --now fail2ban`. Vérification `sudo fail2ban-client status sshd`. Pourquoi : le brute-force permanent sur le port 22, le bannissement, où voir les IP bannies. |
| 10 | `maj_auto` | commandes | check `test -f /etc/apt/apt.conf.d/20auto-upgrades && grep -q '1' /etc/apt/apt.conf.d/20auto-upgrades`. Actions : `sudo apt-get install -y unattended-upgrades`, heredoc → `sudo tee /etc/apt/apt.conf.d/20auto-upgrades` (Update-Package-Lists 1, Unattended-Upgrade 1). L'explication assume que c'est **souvent déjà actif** sur Server (« on vérifie, c'est gratuit ») : sécurité auto, applicatif piloté depuis l'appli. |
| 11 | `bilan` | manuelle | Ce qui est en place (récap), renseigner **les Réglages principaux** de l'appli (host/user/clé) pour que toutes les pages pilotent ce serveur, et teaser du parcours « Docker + applis ». |

Règles de rédaction (héritées de la 12, testées) : un seul `sudo` par commande — les
heredocs s'écrivent `cat <<'EOF' | sudo tee /chemin >/dev/null` (et l'explication de
l'étape 7 raconte **pourquoi** `sudo tee` et pas `sudo … >` : la redirection s'exécuterait
en simple utilisateur).

## Action spéciale `installer_cle_ssh` (fournie par `modules/installation.py`)

Enregistrée dans le registre d'actions de la page (mécanisme brique 12) :

1. **Générer** une paire **Ed25519** via `cryptography` (déjà dépendance de paramiko),
   commentaire `gestionnaire-serveur`, fichiers `id_gestionnaire` / `.pub` dans
   `~/.ssh/gestionnaire_serveur/` du **PC** (répertoire utilisateur Windows ; `~/.ssh/`
   avant le 27/12/2026, une clé qui y est déjà reste réutilisée sur place). Si la clé
   existe déjà → la réutiliser (idempotence). Proposer aussi « J'ai déjà une clé » (sélecteur de fichier).
2. **Pousser** la clé publique — sans sudo (fichiers de l'utilisateur connecté), la clé
   passant par `input_data` :
   `mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys`.
3. **Tester réellement** : ouvrir une **seconde connexion** paramiko authentifiée par la
   clé (la session courante reste ouverte). Échec → étape ECHOUEE, rien d'autre ne change.
4. Succès → renseigner `install_key_path` (et proposer de basculer le bandeau sur la clé).
   C'est cette connexion réussie qui **autorise** moralement l'étape 7.

En `--fake` : aucune écriture dans le vrai `~/.ssh` du PC — la clé va dans le dossier
temporaire de l'appli, la « seconde connexion » est simulée (succès), le marqueur fake est
posé. À documenter dans le code de l'action.

## Scénario fake (fixtures + `FAKE_ETAT`/`FAKE_CHECKS`)

Le serveur simulé est un **Kubuntu fraîchement installé, utilisateur `yannis`** (non-root) :
le chemin `sudo -S` est exercé, et l'étape « veille » est **concernée** — le scénario le plus
riche, et un clin d'œil au premier vrai serveur.

- `FAKE_CHECKS` : chaque check/condition ci-dessus → marqueur (`maj_faites`, `veille_ok`,
  `fuseau_ok`, `cle_ok`, `sshd_durci`, `ufw_actif`, `fail2ban_ok`, `maj_auto_ok`).
  Exceptions : `systemctl get-default` → fixture fixe `graphical.target` (toujours vrai) ;
  `test "$(id -un)" != root` → exit 0 fixe.
- `FAKE_ETAT` : la dernière commande de chaque étape pose le marqueur correspondant.
- Fixtures (`fixtures/`) : `apt_update.txt`, `apt_upgrade.txt`, `apt_install_fail2ban.txt`,
  `apt_install_unattended.txt` (sorties apt réalistes), `ufw_allow.txt`, `ufw_enable.txt`,
  `fail2ban_status_sshd.txt`, `sshd_t.txt` ("" code 0), `timedatectl_tz.txt`,
  `systemctl_get_default.txt`. Attention à l'ordre dans `FIXTURES` (avant les regex
  génériques `\bmkdir -p\b`, `^\s*true\s*$`…).

## Tests — `tests/test_base_saine.py` (sans Qt, tests de DONNÉES)

Les garde-fous globaux de la 12 (un sudo/commande, commandes interdites, complétude fake)
couvrent déjà ce parcours automatiquement. En plus, **verrouiller les invariants de sûreté** :

- `durcir_sshd.requiert` contient `cle_ssh` ; `durcir_sshd.sensible` est vrai ;
- dans `pare_feu.commandes`, l'index de `ufw allow OpenSSH` < index de `ufw enable` ;
- `sshd -t` apparaît **avant** `systemctl reload ssh` dans `durcir_sshd` ;
- le drop-in contient `PasswordAuthentication no` et `PermitRootLogin no` ;
- l'étape 4 a bien une condition sur `graphical` ; l'étape 7 une condition non-root ;
- aucun mot de passe/jeton en clair dans le fichier du parcours (pas de `__ALEA__` ici).

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- `--fake` manuel, parcours « Base saine » : « Tout vérifier » → étapes 3-10 orange
  (rien d'installé), 4 **concernée** (bureau simulé) ; on coche 1 et 2 ; « Enchaîner »
  déroule 3-6 (sorties apt visibles, clé simulée) puis **s'arrête** sur la 7 (sensible) ;
  la confirmation montre le heredoc exact ; 7-10 passent au vert ; « Tout vérifier »
  relancé : tout vert ; tenter 7 **avant** 6 (parcours vierge) → refus « prérequis ».
  Le journal trace chaque commande, jamais aucun mot de passe.

## Hors périmètre

- Gestion complète depuis root (création d'un utilisateur d'administration + migration) —
  l'étape 7 se marque « non concernée » avec explication ; à traiter si le besoin émerge.
- Changement du port SSH : refus assumé, expliqué dans la fiche de l'étape 8 (gain marginal
  avec clé + fail2ban, source classique d'auto-verrouillage — on préfère l'expliquer que
  le proposer).
- IPv6, DynDNS, redirection de ports de la box : mentionnés dans les explications, jamais
  automatisés ici.
- Tout ce qui touche Docker (brique 14).
