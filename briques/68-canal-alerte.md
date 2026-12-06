# Brique 68 — Le canal d'alerte : déclarer une notification dans Kuma

> Contexte : appli PySide6 pilotant un serveur Docker via SSH (`PLAN.md`, `CLAUDE.md`).
> Suite directe de la **65** (`core/kuma.py`, section « Supervision automatique » de
> `parcours/docker_apps.py`, fiche `parcours/usage_uptime_kuma.py`). Ne touche ni au
> catalogue, ni au compose d'AutoKuma, ni au script de sauvegarde.
>
> Besoin né de la revue de code du 04/09/2026 : la brique 65 pose les moniteurs et le
> battement de cœur, mais son propre texte reconnaît qu'elle « ne configure AUCUN canal
> d'alerte — c'est un geste que vous seul pouvez faire, dans l'interface de Kuma ». Un
> serveur peut donc être tout vert dans l'Audit avec un Kuma qui n'a **aucun moyen de
> prévenir qui que ce soit**. C'est la dernière marche, et c'est celle sur laquelle on
> trébuche.

## Le vrai trou

| Ce que la 65 a livré | Ce qui manque |
|---|---|
| Moniteurs HTTP posés automatiquement | ils n'alertent personne |
| Moniteur Push + battement de cœur du script cron | il n'alerte personne non plus |
| Fiche `usage_uptime_kuma` qui explique le geste | rien ne vérifie qu'il a été fait |
| — | aucune preuve qu'une alerte **arrive** |

La différence entre « le canal existe » et « l'alerte arrive » est tout le sujet. Une
brique qui déclare le canal sans le prouver ne fait que déplacer le trou.

## Ce qui a été vérifié avant d'écrire cette brique (04/09/2026, serveur de test)

Trois constatations, toutes obtenues sur le vrai serveur — rien n'est déduit d'une
documentation.

**1. Le binaire `kuma` est livré dans l'image AutoKuma.** Son `Dockerfile` copie deux
binaires, `autokuma` (l'`ENTRYPOINT`) et `/usr/local/bin/kuma`, un CLI complet avec
`notification add | edit | list | get | delete`.

**2. Il s'authentifie tout seul depuis l'intérieur du conteneur.** C'est la
constatation qui débloque tout :

```
$ sudo docker exec autokuma kuma notification list --pretty
[]
```

Aucun drapeau, aucune variable ajoutée : le CLI lit les `AUTOKUMA__KUMA__*` déjà
posées par la 65. **Le mot de passe Kuma n'a donc jamais à traverser l'appli** — ni en
argument, ni en configuration, ni en mémoire. Il reste dans le `.env` que l'utilisateur
a tapé à la main à l'étape `autokuma_identifiants`, et c'est le conteneur qui va le
chercher. Même principe que `psql` exécuté dans le conteneur postgres (brique 21).

Conséquence directe : **cette brique ne modifie pas le compose d'AutoKuma.** Une
version antérieure de ce plan prévoyait d'y ajouter des variables `KUMA__*`, ce qui
aurait posé un problème de migration (le `check` de l'étape `autokuma` est
`test -f …/compose.yaml`, donc une installation existante serait restée verte sans
jamais réécrire le fichier). Le problème n'existe plus.

**3. `notification add` prend un FICHIER, pas des drapeaux.**

```
Usage: kuma notification add [OPTIONS] [FILE]...
```

Le sujet ntfy n'a donc aucune raison de passer en argument de commande : il va dans un
fichier, jamais dans le journal.

**4. Le gabarit exact d'une notification ntfy**, relevé par `notification list` sur une
notification créée à la main dans l'interface :

```json
{
  "id": 1,
  "name": "Ma notification Ntfy numéro (1)",
  "active": true,
  "isDefault": true,
  "config": {
    "isDefault": true,
    "name": "Ma notification Ntfy numéro (1)",
    "ntfyAuthenticationMethod": "accessToken",
    "ntfyPriority": 5,
    "ntfyaccesstoken": "",
    "ntfyserverurl": "https://ntfy.sh",
    "ntfytopic": "…",
    "type": "ntfy"
  }
}
```

Trois pièges à reproduire au caractère près :

* `config` **redouble** `name` et `isDefault` — le blob est le formulaire entier de
  Kuma, pas un sous-ensemble ;
* la casse est irrégulière : `ntfyAuthenticationMethod` en camel, mais `ntfyaccesstoken`,
  `ntfyserverurl` et `ntfytopic` tout en minuscules ;
* `id` est attribué par Kuma — on l'omet à la création.

## Ce que la brique ajoute

### 1. `core/kuma.py` — deux fonctions pures de plus

**`notification_ntfy(nom, serveur, sujet, *, priorite=5, jeton="") -> str`**
Le JSON ci-dessus, `id` omis, `isDefault` aux deux niveaux. Aucune invention : les
clés sont celles relevées sur le serveur. Un jeton d'accès vide reste écrit (`""`),
comme le fait Kuma pour un sujet public.

**`build_declaration_notification_cmd(dossier_data, contenu) -> tuple[str, str]`**
Rend le couple `(commande d'écriture, commande de déclaration)` :

```sh
# 1. écriture, côté hôte — même technique que build_ecriture_moniteurs_cmd
sudo sh -c 'cat > /opt/stacks/autokuma/data/.alerte.json <<'EOF'
…
EOF
chmod 600 /opt/stacks/autokuma/data/.alerte.json'

# 2. déclaration puis effacement — commande purement Docker, donc SANS sudo
docker exec autokuma kuma notification add /data/.alerte.json
```

Le fichier est écrit dans `./data`, **déjà monté** sur `/data` par le compose de la
65 : aucun montage nouveau, donc toujours aucune modification du compose. Il n'est
délibérément **pas** écrit dans `./monitors`, qu'AutoKuma scrute — un fichier de
notification y serait lu comme un moniteur.

Pourquoi côté hôte et pas un `docker exec -i … sh -c 'cat > …'` avec le JSON sur
l'entrée standard, qui serait plus court ? Parce que rien ne garantit qu'un shell
existe dans l'image AutoKuma. La voie hôte fonctionne quelle que soit l'image ; la
variante stdin est notée en « À valider », et si elle passe, elle simplifiera.

L'effacement du fichier est un **troisième temps séparé**, jamais chaîné par `&&` à la
déclaration : un `add` en échec ne doit pas emporter la trace qui permettra de
comprendre pourquoi.

### 2. Une étape spéciale du parcours 14

`declarer_alerte_kuma`, `type="speciale"`, placée **après `generer_moniteurs_kuma`** et
avant `bilan`, `requiert=("generer_moniteurs_kuma",)`. Rejouable (aucun `check`, comme
sa voisine).

L'action, dans `modules/installation.py` :

1. une boîte demande **le serveur ntfy** (défaut `https://ntfy.sh`) et **le sujet** ;
2. `confirm_action` montre les deux commandes exactes — le contenu du fichier y figure,
   sujet compris : c'est ce que l'appli s'apprête à écrire, on ne le cache pas ;
3. écriture, puis `docker exec … notification add`, puis effacement ;
4. **preuve** : `docker exec autokuma kuma notification list` doit maintenant contenir
   le nom déclaré. L'étape ne passe au vert que là — pas au code retour d'`add` ;
5. un événement `evenement("installation", "Canal d'alerte déclaré", "reussite", …)`
   sans jamais le sujet (règle de la brique 24 : aucun libellé ne porte de valeur).

Le `bilan` de l'étape dit les deux choses que l'appli ne peut pas faire à la place de
l'utilisateur : **cliquer « Test » dans Kuma** pour vérifier que ça arrive vraiment sur
son téléphone, et cocher **« Appliquer à tous les moniteurs existants »** — `isDefault`
ne vaut que pour les moniteurs créés **ensuite**, donc pas pour ceux que la 65 a déjà
posés.

### 3. Fiche `usage_uptime_kuma` — un paragraphe

Comment changer de sujet, en ajouter un second (une notification par destinataire), et
pourquoi un sujet ntfy se traite comme un mot de passe : qui le connaît peut vous
notifier **et lire vos alertes**. Le dire une fois, sans dramatiser.

### 4. Fixtures `--fake`

Deux commandes nouvelles, donc deux entrées (CLAUDE.md) : `notification add` (sortie
vide, code 0) et `notification list` (fixture rendant une notification nommée, ce qui
fait passer la preuve de l'étape 4 en simulation).

## Décisions

**Le sujet ntfy n'est stocké nulle part sur le PC.** Ni `config.json`, ni coffre, ni
profil. L'appli en a besoin le temps d'un appel ; Kuma le garde ensuite. C'est la
différence avec `kuma_push_url` (brique 65), que le script cron doit relire à chaque
exécution et qui doit donc être mémorisé. Appliquer le critère de CLAUDE.md — « est-ce
que ça donne PLUS que ce dont on dispose déjà ? » — donne ici la réponse la plus simple
possible : ne rien écrire, il n'y a rien à protéger.

**On ne remplace pas Kuma, on le configure puis on s'efface** — décision de la 65,
inchangée. L'appli ne devient pas un émetteur de notifications ; elle remplit le
formulaire que l'utilisateur aurait rempli à la main, et va vérifier qu'il est rempli.

**La preuve est une lecture, pas un code retour.** `add` peut sortir en 0 sans que rien
n'ait été créé (mauvais gabarit accepté silencieusement, par exemple). Seul
`notification list` prouve. Même réflexe que la brique 33, où l'écriture d'un
`authorized_keys` est suivie d'une relecture.

**Aucun geste dans l'Audit pour l'instant.** La règle « une alerte peut-elle sortir de
ce serveur ? » est notée en suite possible (§ suivant), pas dans cette brique : elle a
besoin d'une date de dernier test, donc du bouton « Test » de Kuma, que l'appli ne sait
pas déclencher aujourd'hui.

## Ce que la brique NE fait PAS

* elle **n'envoie aucune notification elle-même** — aucun `curl` ntfy dans le script de
  sauvegarde. C'était le repli discuté le 04/09/2026 ; il ne sert plus si cette voie
  tient, et le ressortir ferait deux branches de notification à maintenir ;
* elle ne configure **ni mail ni SMTP** : un mot de passe SMTP passerait dans le fichier
  de déclaration, ce qui demanderait un tout autre traitement. ntfy seulement, c'est
  assumé ;
* elle ne touche **ni au compose d'AutoKuma, ni à `AUTOKUMA__DEFAULT_SETTINGS`** — sauf
  si le point 1 d'« À valider » tombe.

## À valider sur le vrai serveur (dans cet ordre)

1. **`isDefault: true` s'applique-t-il aux moniteurs créés par AutoKuma ?** Le test :
   déclarer la notification, puis relancer « Générer les moniteurs de base » sur un
   conteneur neuf, et regarder si le moniteur créé porte la notification. **Si non**,
   repli : `AUTOKUMA__DEFAULT_SETTINGS` avec `*.notification_name_list` dans le
   compose — et alors le problème de migration du `check` revient, à traiter par un
   `grep -q` sur le compose.
2. **L'issue [#72](https://github.com/BigBoot/AutoKuma/issues/72) nous rattrape-t-elle ?**
   Ouverte, et sur ntfy précisément : `invalid request: actions invalid; parameter 'url'
   is required for action 'view'` sur les moniteurs créés par AutoKuma, alors que le
   même moniteur créé à la main fonctionne. Test décisif : après la déclaration, forcer
   un moniteur en échec et vérifier que la notification part. **Si elle ne part pas**,
   cette brique s'arrête là et le `curl` direct depuis le script de sauvegarde
   redevient la réponse — il ne dépend ni d'AutoKuma ni de Kuma.
3. **Aller-retour du gabarit** : reprendre la sortie de `notification list`, retirer
   `id`, la redonner à `notification add` — une seconde notification doit apparaître.
   C'est la preuve la moins chère que ce que `list` imprime est bien ce qu'`add`
   accepte.
4. **Existe-t-il un shell dans l'image AutoKuma ?** (`docker exec autokuma sh -c true`)
   Si oui, la variante `docker exec -i … sh -c 'cat > … && kuma notification add …'`
   remplace les deux commandes par une, et le sujet ne touche jamais le disque de
   l'hôte.
5. **Une commande de test d'envoi existe-t-elle dans le CLI ?** (`kuma --help`) Si oui,
   l'étape peut prouver l'arrivée de l'alerte, et non seulement l'existence du canal —
   ce serait le chaînon qui manque à toute la chaîne depuis la 65.

## Suite possible (hors périmètre)

Règle d'audit « une alerte peut-elle sortir de ce serveur ? », de la famille de
`porte_de_secours` : aucun geste, elle constate et renvoie. Elle lirait le canal par
`notification list` et la **date du dernier test reçu** dans l'historique — exactement
le patron de `restauration_testee`, qui lit déjà sa date dans les événements de la
brique 24. Dépend du point 5 ci-dessus.

## Critères d'acceptation

* `pytest` vert (**code de sortie 0**, pas seulement « N passed ») et
  `python main.py --fake --smoke` code 0 ;
* `notification_ntfy` produit un JSON dont les clés sont **exactement** celles relevées
  au § « vérifié », `id` en moins — testé par comparaison au gabarit ;
* le sujet ntfy n'apparaît **dans aucun** fichier local après l'opération : test qui
  relit `config.json` et le dossier du profil ;
* la commande de déclaration ne porte le sujet **ni en argument ni dans le journal** —
  test sur la chaîne construite ;
* un seul `sudo` dans la commande d'écriture (`sudo sh -c`), aucun dans la commande
  `docker exec` ;
* l'effacement du fichier n'est pas chaîné par `&&` à la déclaration ;
* l'étape reste rouge si `notification list` ne contient pas le nom déclaré, même quand
  `add` sort en 0 ;
* ligne 68 de `PLAN.md` passée à « ✅ faite » — dernière étape de la brique.
