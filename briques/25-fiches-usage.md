# Brique 25 — Fiches d'usage (« maintenant, comment je m'en sers ? »)

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Dépend du moteur de parcours (**12**) et suit les parcours **13/14**. Aucune nouvelle
> mécanique : cette brique est presque entièrement du **contenu**, plus une petite évolution
> du moteur (§1).
>
> Besoin : la brique 14 met explicitement hors périmètre « la configuration **dans** les applis
> déployées : comptes admin, hôtes proxy NPM, domaines, certificats ». Personne ne reprend le
> relais. L'utilisateur finit le parcours avec cinq conteneurs qui tournent, cinq interfaces web
> à `http://IP:port`… et aucune idée de quoi en faire. **Installer n'est pas savoir s'en servir.**

## Principe : une fiche = un parcours d'usage

Une fiche est un **parcours** au sens de la brique 12 — même modèle, même moteur, même page.
La différence est de nature, pas de mécanique : ses étapes sont majoritairement `manuelle`
(« va dans l'interface web, clique ici, remplis ça »), ponctuellement `commandes` (ouvrir un
port, tester une résolution DNS). C'est le choix le moins cher et le plus honnête : zéro
nouveau moteur, zéro nouvelle page, et les fiches profitent gratuitement de l'idempotence, du
mode fake et des substitutions `__HOST__` / `__USER__`.

**Format court, assumé** : 3 à 7 étapes, une fiche se lit en cinq minutes. Une fiche qui
dépasse dix étapes est en réalité un parcours d'installation — elle n'a rien à faire ici.

## 1. Évolution du moteur (`core/parcours.py`) — minimale

Un champ sur `Parcours` :

```python
categorie: str = "installation"   # "installation" | "usage"
```

Le sélecteur de la page Installation **groupe** les deux catégories (deux sous-titres :
« Installer un serveur » / « Apprendre à s'en servir »), au lieu de mélanger « Base saine » et
« Publier un site avec NPM » dans une même liste plate où rien ne distingue les deux.

Conséquence sur le libellé de la page : la barre latérale affiche désormais **« Installation &
guides »** (`PageDef` mis à jour). C'est le seul changement d'interface.

Rien d'autre ne bouge : `Etape`, les états, `FAKE_ETAT`/`FAKE_CHECKS`, la page — inchangés.
Les fiches restent des fichiers `parcours/<id>.py` déclarés dans `PARCOURS_IDS`.

## 2. Les fiches à écrire

### `parcours/usage_npm.py` — « Publier un service sur Internet avec NPM »

La fiche la plus utile : NPM est installé par la 14, et sans elle il ne sert à rien.

| # | Étape | Contenu |
|---|---|---|
| 1 | *manuelle* | **Le pourquoi d'un reverse proxy.** Sans NPM : une IP et des ports à retenir (`:8080`, `:9000`), aucun HTTPS, tout est en clair. Avec NPM : un nom par service, un certificat automatique, un seul point d'entrée (80/443). Schéma en texte : navigateur → box → NPM → conteneur. |
| 2 | *manuelle* | **Avoir un nom de domaine.** Ce qu'est un enregistrement A/AAAA, pourquoi une IP résidentielle change (→ DNS dynamique), et l'alternative gratuite (sous-domaine chez un fournisseur de DDNS). Sans nom de domaine, pas de certificat : le dire tout de suite. |
| 3 | *commandes* | **Vérifier que le nom pointe bien ici** : `getent hosts <domaine>` puis comparaison avec l'IP publique (`curl -s https://api.ipify.org`). Explique pourquoi cette vérification évite 90 % des échecs de certificat. |
| 4 | *manuelle* | **Créer l'hôte proxy dans NPM** (http://__HOST__:81) : Domain Names, Scheme `http`, Forward Hostname = **le nom du conteneur** (pas `localhost` — expliquer le réseau Docker : NPM et la cible doivent partager un réseau), Forward Port = le port **interne**. |
| 5 | *manuelle* | **Le certificat** : onglet SSL → Request a new certificate → Force SSL → HTTP/2. Comment Let's Encrypt valide (il vient frapper sur le port 80 **depuis Internet** : si 80 n'est pas redirigé, ça échoue), et le renouvellement automatique. |
| 6 | *commandes, optionnelle* | **Refermer le port direct** : `sudo ufw delete allow 8080/tcp`. Le pourquoi : une fois le service derrière NPM, laisser le port direct ouvert, c'est garder une porte sans serrure à côté de la porte blindée. |
| 7 | *manuelle* | **Vérifier** : ouvrir `https://<domaine>`, cadenas présent. En cas d'échec, les trois causes par ordre de fréquence (DNS pas propagé, port 80 non redirigé, mauvais Forward Hostname). |

### `parcours/usage_box.py` — « Rendre son serveur accessible depuis Internet »

La fiche que tu as décrite. Elle est **entièrement manuelle** (l'appli ne pilote pas une box) et
c'est celle qui demande le plus de prudence rédactionnelle.

| # | Étape | Contenu |
|---|---|---|
| 1 | *manuelle* | **Réserver l'IP locale du serveur** dans la box (bail DHCP statique par adresse MAC). Sans ça, toutes les redirections tombent le jour où l'IP change. À faire **avant** le reste. |
| 2 | *manuelle* | **Comprendre la redirection de port** : la box a une seule IP publique ; rediriger `port externe → IP locale:port interne`. Trois exemples concrets, et le vocabulaire selon les marques (« NAT/PAT », « redirection de ports », « virtual server »). |
| 3 | *manuelle* | **Ouvrir 80 et 443 vers le serveur** — les deux, et pourquoi 80 est nécessaire **même si tout est en HTTPS** (validation Let's Encrypt + redirection automatique vers HTTPS). |
| 4 | *manuelle* | **DNS dynamique** : l'IP publique résidentielle change ; soit le service DDNS de la box, soit un client sur le serveur. Mentionner le **CGNAT** : chez certains opérateurs (surtout en 4G/5G ou fibre d'entrée de gamme), aucune redirection ne fonctionnera — comment le détecter (l'IP WAN affichée par la box est en `100.64.x.x` ⇒ CGNAT) et quoi faire (demander une IP publique, ou passer par un tunnel/VPN). Ne pas laisser quelqu'un chercher pendant deux heures une redirection qui ne peut pas marcher. |
| 5 | *manuelle, optionnelle* | **SSH sur un port non standard** — voir l'encadré ci-dessous. |
| 6 | *commandes* | **Vérifier depuis l'extérieur** : `curl -s https://api.ipify.org` (IP publique), et rappel qu'un test depuis le réseau local ne prouve rien (beaucoup de box ne bouclent pas sur elles-mêmes — le fameux « ça marche depuis mon téléphone en 4G mais pas depuis le salon »). |
| 7 | *manuelle* | **Ce que vous venez d'exposer**, et donc : mots de passe solides sur toutes les interfaces web, mises à jour suivies (page Mises à jour), sauvegardes vérifiées (page Restauration). Une machine exposée est scannée en continu — c'est un fait, pas une menace. |

**Encadré « SSH sur un port non standard » — rédaction imposée, ne pas édulcorer.**

La fiche propose de rediriger un **port externe quelconque** (ex. `1312`) vers le **22 interne**,
et doit dire exactement ceci :

- **Ce que ça fait** : les scans automatisés balayent le port 22 en masse ; sur un autre port,
  le journal d'authentification devient nettement plus calme.
- **Ce que ça ne fait pas** : ce n'est **pas** une protection. Un scan complet trouve le port en
  quelques secondes. C'est du confort de journal, pas de la sécurité.
- **Ce qui protège vraiment**, et qui est déjà en place si le parcours 13 a été suivi :
  authentification **par clé** avec mot de passe désactivé, **fail2ban**, **UFW**.
- **Pourquoi on le fait côté box et pas côté serveur** : rediriger `1312 → 22` sur la box ne
  touche **ni `sshd_config`, ni UFW, ni la configuration de l'appli**. Aucun risque de se
  verrouiller dehors, et le port 22 reste utilisable normalement depuis le réseau local. Changer
  le `Port` dans `sshd_config` obligerait à modifier UFW dans le bon ordre, à recharger sshd, et
  offrirait une belle occasion de perdre l'accès — l'appli refuse d'apprendre ce geste-là.
- **Conséquence pratique** : depuis l'extérieur, la connexion devient `ssh -p 1312 …` ; le
  **profil** de l'appli (brique 16) doit alors utiliser `port = 1312`, ou mieux, `alt_host` déjà
  prévu pour ce cas (IP locale à la maison, IP publique ailleurs).
- **La vraie alternative, à mentionner** : ne pas exposer SSH du tout et passer par un VPN
  (WireGuard, Tailscale). Plus sûr que n'importe quel changement de port. La fiche le dit sans
  en faire une étape (hors périmètre).

### `parcours/usage_nextcloud.py` — « Premiers pas dans Nextcloud »

Compte admin (et pourquoi ne pas s'en servir au quotidien), `trusted_domains` quand on passe
derrière NPM — l'erreur n°1 après la mise en place du proxy, avec la commande `occ` exacte et
un renvoi vers la page Nextcloud de l'appli —, client de synchronisation, et **où sont les
données** (le volume `./html`, donc la sauvegarde de la brique 17).

### `parcours/usage_uptime_kuma.py` — « Surveiller ses services »

Créer un moniteur HTTP, choisir l'intervalle, brancher une notification (mail ou ntfy), et le
piège classique : surveiller depuis le serveur lui-même ne détecte pas une panne du serveur —
un moniteur externe ou un « heartbeat » est nécessaire. Fiche courte (4 étapes).

### `parcours/usage_dockge.py` — « Modifier une stack sans tout casser »

Éditer un `compose.yaml` dans Dockge, ce que fait vraiment « Update », pourquoi un volume nommé
survit à un `down` mais pas à un `down -v` (renvoi vers l'interdit du projet), et la règle d'or :
**toujours une sauvegarde à jour avant de toucher à une stack en production**.

## 3. Point d'entrée depuis les autres pages (petit, mais c'est lui qui rend les fiches utiles)

Une fiche que personne ne trouve ne sert à rien. Chaque page concernée reçoit un lien
« **Guide : … ** » qui ouvre la page Installation & guides sur la bonne fiche :

- Tableau de bord / Mises à jour, sur une stack `npm` → « Guide : publier un service avec NPM » ;
- page Nextcloud → « Guide : premiers pas dans Nextcloud » ;
- Accueil, si le serveur n'est joignable qu'en local → « Guide : accès depuis Internet ».

Mécanique : `open_page("installation", parcours_id="usage_npm")` — `open_page` accepte déjà des
paramètres (`**params`, `AppServices`). Il faut que la page Installation **honore** ce paramètre
en sélectionnant le parcours demandé ; c'est la seule ligne de code à ajouter côté page.
Toujours protégé par `page_exists` : si le module `installation` est absent, aucun lien.

## Fixtures (mode `--fake`)

Peu de choses : ces fiches sont surtout manuelles. Prévoir tout de même
`getent_hosts.txt`, `curl_ip_publique.txt`, `ufw_delete.txt`, et les entrées `FAKE_ETAT` /
`FAKE_CHECKS` de chaque fiche pour que les pastilles évoluent — une fiche doit se dérouler
entièrement en simulation, comme les autres parcours.

## Tests — `tests/test_fiches_usage.py` (tests de **données**, sans Qt)

Sur le modèle de `tests/test_docker_apps.py` :

- Chaque fiche se charge, `parcours_id` unique, `categorie == "usage"`, 3 ≤ étapes ≤ 10.
- Chaque étape a une `explication` non vide **et de plus de 200 caractères** : une fiche
  pédagogique dont une étape n'explique rien est un bug, et ce test l'empêche.
- Règle des parcours respectée : **au plus un `sudo` par commande** (test déjà générique dans
  la 12 — vérifier qu'il couvre bien les nouveaux fichiers).
- Aucune commande interdite (`rm -r`, `prune`), aucune commande qui modifie `sshd_config` ni le
  port SSH (garantit l'encadré ci-dessus : le changement de port se fait côté box, pas côté
  serveur — c'est une règle, pas une intention).
- La fiche `usage_box` contient bien les mots-clés du discours honnête : présence de la mise en
  garde « ce n'est pas une protection » dans l'étape du port SSH. Test un peu inhabituel, mais
  c'est le point où la tentation d'édulcorer est la plus forte.

## Critères d'acceptation

- `pytest` vert ; `python main.py --fake --smoke` → code 0.
- La page s'appelle « Installation & guides » ; le sélecteur montre deux groupes distincts.
- En `--fake`, chaque fiche se déroule de bout en bout, pastilles comprises.
- Depuis la page Nextcloud, le lien « Guide » ouvre directement la bonne fiche.
- Relecture à voix haute de l'encadré SSH : rien n'y laisse croire qu'un port exotique protège.

## Hors périmètre

- Piloter la box (aucune API standard, et ce serait un nouveau protocole réseau à gérer).
- Installer un client DDNS ou un VPN (candidats pour la brique 26, en optionnel).
- Fiches pour des applis non installées par le parcours 14.
- Traduction, capture d'écran, vidéo : les fiches sont du texte markdown.
