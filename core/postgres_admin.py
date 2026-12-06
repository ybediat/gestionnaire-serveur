"""core/postgres_admin.py — commandes et SQL Postgres, sans Qt.

Deux rôles, réunis ici parce qu'ils partagent le même échappement :

1. **L'enveloppe `docker exec`** (`pg_exec`, `pg_user_flag`), déplacée depuis
   `modules/backups.py` où elle était privée. Les constructeurs de sauvegarde
   (`build_pg_dump_cmd`, `build_pg_dumpall_cmd`…) restent dans `backups.py` et
   l'importent d'ici : leur comportement est inchangé, aucun appelant à modifier.
2. **La lecture et l'écriture d'administration** de la page Postgres (brique 21) :
   `build_psql_query_cmd`, le quoting SQL, et les rares ordres d'écriture.

DEUX BARRIÈRES, TOUJOURS LES DEUX. Un nom d'objet fourni par l'utilisateur passe
d'abord par `valider_nom_objet` (liste blanche stricte), puis par `quote_ident`.
La validation seule laisserait passer un jour un cas oublié ; le quoting seul
accepterait des noms absurdes. Aucune fonction de ce module ne concatène du SQL
venu d'une saisie sans faire les deux.

Le SQL exécuté vient EXCLUSIVEMENT du catalogue interne de l'appli : il n'y a
pas, et il ne doit pas y avoir, de chemin par lequel une requête saisie à
l'écran arrive ici. Qui veut du SQL libre a la page Console (brique 11).
"""
from __future__ import annotations

import re
import shlex

# ============================================================================
#                    ENVELOPPE docker exec (ex-modules/backups.py)
# ============================================================================

# Nom de variable d'environnement (POSIX) : inséré tel quel dans la commande
# shell du conteneur, d'où le contrôle strict avant toute interpolation.
ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def pg_user_flag(user: str) -> str:
    """Option `-U` de psql/pg_dump : rôle explicite, ou défaut du conteneur.

    `user` vide → `${POSTGRES_USER:-postgres}` (comportement historique, sans
    compte sélectionné). `user` renseigné → `-U <rôle>` échappé.
    """
    return f"-U {shlex.quote(user)}" if user else '-U "${POSTGRES_USER:-postgres}"'


def pg_exec(
    pg_container: str,
    inner: str,
    with_password: bool,
    password_env: str = "",
    *,
    stdin_ouvert: bool = False,
) -> str:
    """Enveloppe une commande psql/pg_dump dans `docker exec`.

    Trois modes d'authentification :
      * `password_env` (prioritaire) : le mot de passe vit DANS l'environnement
        du conteneur (ex. `POSTGRES_PASSWORD` injectée par le compose). `$VAR`
        est résolu par le shell du conteneur à l'exécution — l'appli ne voit
        jamais le secret et rien ne transite par stdin, donc ce mode convient
        aussi au script cron de la brique 15 ;
      * `with_password` : mot de passe lu sur STDIN (`export PGPASSWORD="$(cat)"`,
        `docker exec -i`) : le secret n'apparaît jamais en argument ni au journal
        (même canal que la passphrase LUKS). L'appelant le fournit via
        `input_data` de `run_async` ;
      * sinon : connexion locale en confiance, sans mot de passe.

    `stdin_ouvert` est une question SÉPARÉE de l'authentification, et les
    confondre a coûté un bug silencieux (constaté le 29/08/2026, sur le vrai
    serveur) : `-i` n'était posé que dans la branche `with_password`, parce que
    c'est là qu'un secret transitait. Or `psql -f -` lit son SQL sur stdin lui
    aussi. Sans `-i`, `docker exec` ne transmet RIEN au conteneur : psql lit une
    entrée vide, n'exécute aucun ordre… **et sort en code 0**. L'appli annonçait
    donc « Rôle créé » sans qu'aucun rôle n'existe.

    Règle à retenir : **`-i` dès que quelque chose doit atteindre l'entrée
    standard du conteneur**, que ce soit un secret ou un script.
    """
    interactif = "-i " if (with_password or stdin_ouvert) else ""
    if password_env:
        if not ENV_NAME_RE.fullmatch(password_env):
            raise ValueError(
                f"nom de variable d'environnement invalide : {password_env!r}"
            )
        wrapped = f'export PGPASSWORD="${password_env}"; ' + inner
        return (
            f"docker exec {interactif}{shlex.quote(pg_container)} "
            f"sh -lc {shlex.quote(wrapped)}"
        )
    if with_password:
        wrapped = 'export PGPASSWORD="$(cat)"; ' + inner
        return f"docker exec -i {shlex.quote(pg_container)} sh -lc {shlex.quote(wrapped)}"
    return (
        f"docker exec {interactif}{shlex.quote(pg_container)} "
        f"sh -lc {shlex.quote(inner)}"
    )


# ============================================================================
#                    LECTURE : requête → sortie exploitable
# ============================================================================

# Séparateurs de champ et d'enregistrement : caractères de contrôle ASCII
# « unit separator » et « record separator ». Choisis parce qu'ils ne peuvent
# PAS apparaître dans un nom de base, de rôle ou de table — contrairement à `|`,
# qui casserait le découpage au premier commentaire SQL contenant une barre.
SEP_CHAMP = "\x1f"
SEP_LIGNE = "\x1e"


def build_psql_query_cmd(
    conteneur: str,
    user: str,
    sql: str,
    *,
    base: str = "postgres",
    with_password: bool = False,
    password_env: str = "",
) -> str:
    """Construit la commande d'une requête de LECTURE du catalogue.

    Les options ne sont pas cosmétiques :
      * `-X` ignore le `.psqlrc` de l'image — un `\\timing` ou un `\\pset` traîné
        là par quelqu'un d'autre changerait le format de sortie et casserait le
        parsing ;
      * `-v ON_ERROR_STOP=1` rend le code retour fiable : sans lui, psql sort en
        0 après une erreur SQL et l'appli afficherait « rien à voir » ;
      * `-t` retire l'en-tête et le pied : les colonnes sont connues côté appli,
        c'est le contrat de chaque requête du catalogue ;
      * `-A` (non aligné) + `-F`/`-R` produisent une sortie machine stable.

    `sql` vient du catalogue interne, jamais d'une saisie. Les valeurs variables
    qu'il contient ont déjà traversé `valider_nom_objet` + `quote_ident`.
    """
    inner = (
        f"psql {pg_user_flag(user)} -d {shlex.quote(base or 'postgres')} "
        f"-X -A -F {shlex.quote(SEP_CHAMP)} -R {shlex.quote(SEP_LIGNE)} -t "
        f"-v ON_ERROR_STOP=1 -c {shlex.quote(sql)}"
    )
    return pg_exec(conteneur, inner, with_password, password_env)


def build_psql_script_cmd(
    conteneur: str,
    user: str,
    *,
    base: str = "postgres",
    password_env: str = "",
) -> str:
    """Construit la commande d'un ordre d'ÉCRITURE, lu sur l'entrée standard.

    `psql -f -` : le SQL arrive par stdin, jamais en argument. C'est ce qui
    permet à un `CREATE ROLE … PASSWORD '…'` de ne laisser aucune trace du mot de
    passe dans la ligne de commande, donc ni dans `ps`, ni au journal (le journal
    n'enregistre que cette commande-ci, sans son entrée standard).

    Conséquence à respecter côté appelant : le mode « mot de passe sur stdin »
    (`with_password`) est INCOMPATIBLE avec cette commande — stdin est déjà pris
    par le script. Un compte qui exige un mot de passe saisi ne peut donc pas
    servir aux écritures ; `password_env` et la connexion en confiance, si.

    `stdin_ouvert=True` n'est PAS un détail : sans lui, `docker exec` n'a pas
    `-i`, le script n'atteint jamais le conteneur, et psql sort en 0 sans avoir
    rien fait (voir `pg_exec`).
    """
    inner = (
        f"psql {pg_user_flag(user)} -d {shlex.quote(base or 'postgres')} "
        f"-X -v ON_ERROR_STOP=1 -f -"
    )
    return pg_exec(conteneur, inner, False, password_env, stdin_ouvert=True)


def parse_resultat(sortie: str) -> list[list[str]]:
    """Découpe une sortie `build_psql_query_cmd` en lignes de champs.

    psql écrit un séparateur d'enregistrement APRÈS chaque ligne, y compris la
    dernière, puis un saut de ligne final : le dernier morceau est donc toujours
    vide et ne doit pas devenir une ligne fantôme.

    Un NULL sort comme une chaîne vide (effet de `-t -A`) et reste une chaîne
    vide ici : c'est à l'affichage de montrer « — ». Le distinguer d'une chaîne
    réellement vide demanderait un `COALESCE` dans chaque requête, pour un gain
    nul à l'écran.
    """
    if not sortie:
        return []
    morceaux = sortie.split(SEP_LIGNE)
    # Ne retirer que les enregistrements vides de FIN : une ligne réellement
    # vide au milieu (colonne unique valant NULL) doit être conservée.
    while morceaux and not morceaux[-1].strip("\r\n"):
        morceaux.pop()
    return [morceau.strip("\r\n").split(SEP_CHAMP) for morceau in morceaux]


# ============================================================================
#                       QUOTING ET VALIDATION DES NOMS
# ============================================================================

# Liste blanche volontairement étroite : minuscules, chiffres, `_`, ne commence
# pas par un chiffre, 63 caractères au plus (limite `NAMEDATALEN` de Postgres).
# Refuser les majuscules n'est pas une coquetterie : un identifiant créé entre
# guillemets doit ensuite TOUJOURS être cité, y compris dans les chaînes de
# connexion des applis — c'est une source d'ennuis permanente pour un débutant.
_NOM_OBJET_RE = re.compile(r"[a-z_][a-z0-9_]{0,62}")


def valider_nom_objet(nom: str) -> str | None:
    """Valide un nom de base, de rôle ou de schéma saisi par l'utilisateur.

    Returns:
        `None` si le nom est acceptable, sinon le message d'erreur en français
        à afficher tel quel dans le dialogue.
    """
    if not nom:
        return "Le nom est vide."
    if len(nom) > 63:
        return "Le nom dépasse 63 caractères (limite de PostgreSQL)."
    if nom[0].isdigit():
        return "Le nom ne peut pas commencer par un chiffre."
    if _NOM_OBJET_RE.fullmatch(nom) is None:
        return (
            "Le nom ne peut contenir que des minuscules, des chiffres et « _ », "
            "et doit commencer par une lettre ou « _ »."
        )
    return None


def quote_ident(nom: str) -> str:
    """Cite un identifiant SQL (base, rôle, schéma, table).

    Les guillemets doubles internes sont doublés, puis le tout est encadré :
    c'est la règle de PostgreSQL, et elle rend inoffensif un nom qui aurait
    échappé à la validation.
    """
    return '"' + str(nom).replace('"', '""') + '"'


def quote_literal(valeur: str) -> str:
    """Cite une chaîne SQL. Les apostrophes internes sont doublées."""
    return "'" + str(valeur).replace("'", "''") + "'"


# ============================================================================
#                   ÉCRITURES : les trois seuls ordres proposés
# ============================================================================
# Périmètre volontairement minuscule, et ce qui n'y est pas ne s'y ajoute pas
# sans y repenser : pas de DROP, pas de modification de données, pas de
# SUPERUSER. Voir `briques/21-postgres.md`, §« Ce qu'on refuse ».

_MASQUE = "••••••"
# Repère un `PASSWORD '…'` (apostrophes internes doublées comprises) pour
# l'affichage. Sert UNIQUEMENT à masquer ; jamais à découper du SQL.
_PASSWORD_RE = re.compile(r"(PASSWORD\s+)'(?:[^']|'')*'", re.IGNORECASE)


def _exiger_nom(nom: str, quoi: str) -> str:
    """Valide puis cite. Lève `ValueError` — un nom refusé ne doit jamais
    atteindre la construction du SQL, même par un chemin d'appel oublié."""
    erreur = valider_nom_objet(nom)
    if erreur is not None:
        raise ValueError(f"{quoi} invalide : {erreur}")
    return quote_ident(nom)


def sql_creer_base(nom: str, proprietaire: str) -> str:
    """`CREATE DATABASE … OWNER … ENCODING 'UTF8'`.

    Note : si le `template1` du cluster n'est pas en UTF8, PostgreSQL refuse
    explicitement l'ordre. C'est un message clair, pas un piège silencieux, et
    le cas ne se présente pas sur les images officielles `postgres`.
    """
    proprio = (
        f"OWNER {_exiger_nom(proprietaire, 'Nom du propriétaire')} "
        if proprietaire else ""
    )
    return f"CREATE DATABASE {_exiger_nom(nom, 'Nom de base')} {proprio}ENCODING 'UTF8'"


def sql_creer_role(
    nom: str, mot_de_passe: str, *, login: bool = True, createdb: bool = False,
    createrole: bool = False,
) -> str:
    """`CREATE ROLE … LOGIN PASSWORD '…'`.

    `SUPERUSER` n'est pas un paramètre, et ne doit pas le devenir : c'est le
    contraire du moindre privilège, et l'appli ne propose pas de le donner
    (fiche `roles_moindre_privilege`).
    """
    morceaux = [f"CREATE ROLE {_exiger_nom(nom, 'Nom du rôle')}"]
    if login:
        morceaux.append("LOGIN")
    if createdb:
        morceaux.append("CREATEDB")
    if createrole:
        morceaux.append("CREATEROLE")
    morceaux.append(f"PASSWORD {quote_literal(mot_de_passe)}")
    return " ".join(morceaux)


def sql_donner_droits(base: str, role: str, proprietaire: bool) -> str:
    """Droits d'un rôle sur une base.

    `proprietaire=True` → `ALTER DATABASE … OWNER TO …` : contrôle total, y
    compris la suppression de la base. `False` → `GRANT ALL PRIVILEGES` : le rôle
    s'en sert sans la posséder. La différence est expliquée à l'écran.
    """
    b = _exiger_nom(base, "Nom de base")
    r = _exiger_nom(role, "Nom du rôle")
    if proprietaire:
        return f"ALTER DATABASE {b} OWNER TO {r}"
    return f"GRANT ALL PRIVILEGES ON DATABASE {b} TO {r}"


def valider_pid(pid) -> int:
    """Valide un pid avant de l'insérer dans `pg_terminate_backend(...)`.

    Le pid vient de la sortie du serveur et non d'une saisie, mais il finit
    malgré tout concaténé dans du SQL : on le repasse par un entier, ce qui rend
    la question close quelle que soit la tête de la sortie.
    """
    try:
        valeur = int(str(pid).strip())
    except (TypeError, ValueError):
        raise ValueError(f"pid invalide : {pid!r}") from None
    if valeur <= 0:
        raise ValueError(f"pid invalide : {pid!r}")
    return valeur


def remplir_gabarit(sql: str, *, ident: str = "", pid=None) -> str:
    """Remplit les trous d'une requête du catalogue (`postgres_fiches.py`).

    Deux trous seulement, et chacun passe par sa validation : `{ident}` par
    `valider_nom_objet` + `quote_ident`, `{pid}` par `valider_pid`. C'est le seul
    point où une valeur variable entre dans du SQL — le garder unique est ce qui
    rend la garantie vérifiable.
    """
    if "{ident}" in sql:
        sql = sql.replace("{ident}", _exiger_nom(ident, "Nom de base"))
    if "{pid}" in sql:
        sql = sql.replace("{pid}", str(valider_pid(pid)))
    return sql


def masquer_mot_de_passe(sql: str) -> str:
    """Remplace la valeur d'un `PASSWORD '…'` par des points, pour l'affichage.

    `confirm_action` montre la commande exacte — sauf ce mot de passe-là, qui
    resterait à l'écran le temps du dialogue et serait copiable par le bouton
    « Copier ». Le SQL réellement envoyé, lui, n'est pas modifié.
    """
    return _PASSWORD_RE.sub(rf"\1'{_MASQUE}'", sql)


# ============================================================================
#           PRÉPARER UNE BASE POUR UNE APPLICATION (brique 64)
# ============================================================================
# Tout ce qui suit sert un seul besoin, constaté en usage réel : initialiser
# proprement une base AVANT de lancer un logiciel métier, sans avoir à installer
# un gestionnaire de base pour un unique geste. Le périmètre reste celui de la
# brique 21 — on ajoute, on donne des droits, on ne supprime jamais rien.
#
# Ces ordres partent TOUS par l'entrée standard (`build_psql_script_cmd`) et
# jamais par `-c`, pour une raison technique et non de style : `CREATE DATABASE`
# ne peut pas s'exécuter dans un bloc de transaction, or `psql -c "a; b"` envoie
# ses ordres en une seule transaction implicite. Un script lu sur stdin, lui,
# valide chaque ordre l'un après l'autre.

# Un nom d'extension n'est PAS un nom d'objet : `uuid-ossp` contient un tiret,
# que `valider_nom_objet` refuse à juste titre pour une base ou un rôle. D'où
# une liste blanche à part — toujours suivie de `quote_ident`, les deux
# barrières restent en place.
_NOM_EXTENSION_RE = re.compile(r"[a-z][a-z0-9_-]{0,62}")

# Les quatre niveaux de droits proposés sur un schéma, du plus fort au plus
# faible. Les libellés et les explications vivent dans `postgres_fiches.py` ;
# ici on ne garde que ce qui construit du SQL.
NIVEAUX_SCHEMA = ("proprietaire", "creation", "ecriture", "lecture")

# Droits du rôle créé par l'assistant « Préparer une base ».
DROITS_BASE = ("proprietaire", "ecriture", "lecture")


def valider_nom_extension(nom: str) -> str | None:
    """Valide un nom d'extension. `None` si acceptable, sinon le message."""
    if not nom:
        return "Le nom de l'extension est vide."
    if _NOM_EXTENSION_RE.fullmatch(nom) is None:
        return (
            "Un nom d'extension ne peut contenir que des minuscules, des "
            "chiffres, « _ » et « - »."
        )
    return None


def meta_connecter(base: str) -> str:
    r"""Méta-commande `\c` : entrer dans une base au milieu d'un script.

    Nécessaire parce qu'une base est un univers isolé : `CREATE SCHEMA` ne peut
    pas s'exécuter depuis `postgres` pour une autre base. Ce n'est pas du SQL
    mais une commande de psql, d'où l'absence de « ; » (voir
    `assembler_script`). Avec `ON_ERROR_STOP=1`, un `\c` qui échoue arrête le
    script au lieu de laisser les ordres suivants frapper la mauvaise base.
    """
    return "\\c " + _exiger_nom(base, "Nom de base")


def assembler_script(ordres: list[str]) -> str:
    r"""Assemble une suite d'ordres en un script prêt pour `psql -f -`.

    Une ligne par ordre, pour que le script affiché par `confirm_action` se
    lise. Les méta-commandes psql (`\c`) ne prennent jamais de « ; » — l'ajouter
    ferait échouer psql avec un message incompréhensible.
    """
    lignes: list[str] = []
    for ordre in ordres:
        texte = (ordre or "").strip()
        if not texte:
            continue
        lignes.append(texte if texte.startswith("\\") else texte.rstrip(";") + ";")
    return "\n".join(lignes)


# ------------------------------------------------------------------ schémas
def sql_creer_schema(schema: str, proprietaire: str) -> str:
    """`CREATE SCHEMA … AUTHORIZATION …` : un tiroir dans la base, avec un
    propriétaire dès la création — sinon il appartient à celui qui l'a créé,
    c'est-à-dire au compte d'administration, et l'application n'y peut rien."""
    return (
        f"CREATE SCHEMA {_exiger_nom(schema, 'Nom du schéma')} "
        f"AUTHORIZATION {_exiger_nom(proprietaire, 'Nom du propriétaire')}"
    )


def ordres_droits_schema(
    schema: str, role: str, niveau: str, proprietaire: str = ""
) -> list[str]:
    """Droits d'un rôle sur un schéma, du plus fort au plus faible.

    Quatre niveaux (`NIVEAUX_SCHEMA`) :

    * `proprietaire` — `ALTER SCHEMA … OWNER TO` : le rôle possède le tiroir.
      C'est la réponse au cas le plus courant sur PostgreSQL 15 et suivants, où
      `public` n'appartient plus à personne d'utile et n'est plus ouvert en
      écriture à tout le monde ;
    * `creation` — le rôle crée ses propres tables dans le schéma. C'est ce dont
      a besoin un logiciel métier qui pose ses tables au premier démarrage ;
    * `ecriture` / `lecture` — le rôle se sert des tables existantes.

    Le paramètre `proprietaire` n'est utile qu'aux deux derniers, et c'est le
    piège que cette fonction existe pour éviter : un `GRANT … ON ALL TABLES` ne
    porte que sur les tables **déjà là**. Les tables créées demain seraient
    invisibles. `ALTER DEFAULT PRIVILEGES FOR ROLE <propriétaire>` répare ça —
    et il faut y nommer le rôle qui CRÉERA ces tables, pas le bénéficiaire.
    """
    if niveau not in NIVEAUX_SCHEMA:
        raise ValueError(f"niveau de droits inconnu : {niveau!r}")
    s = _exiger_nom(schema, "Nom du schéma")
    r = _exiger_nom(role, "Nom du rôle")

    if niveau == "proprietaire":
        return [f"ALTER SCHEMA {s} OWNER TO {r}"]
    if niveau == "creation":
        return [f"GRANT USAGE, CREATE ON SCHEMA {s} TO {r}"]

    ordres = [f"GRANT USAGE ON SCHEMA {s} TO {r}"]
    if niveau == "lecture":
        tables, sequences = "SELECT", "SELECT"
    else:
        tables, sequences = "SELECT, INSERT, UPDATE, DELETE", "USAGE, SELECT"
    ordres.append(f"GRANT {tables} ON ALL TABLES IN SCHEMA {s} TO {r}")
    ordres.append(f"GRANT {sequences} ON ALL SEQUENCES IN SCHEMA {s} TO {r}")
    if proprietaire:
        p = _exiger_nom(proprietaire, "Nom du propriétaire")
        ordres.append(
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {p} IN SCHEMA {s} "
            f"GRANT {tables} ON TABLES TO {r}"
        )
        ordres.append(
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {p} IN SCHEMA {s} "
            f"GRANT {sequences} ON SEQUENCES TO {r}"
        )
    return ordres


# -------------------------------------------------------------------- rôles
def sql_changer_mot_de_passe(role: str, mot_de_passe: str) -> str:
    """`ALTER ROLE … PASSWORD '…'`.

    Le mot de passe est cité comme partout ailleurs, et `masquer_mot_de_passe`
    le cache à l'affichage : le motif reconnaît ce `PASSWORD '…'` comme celui de
    `CREATE ROLE`.
    """
    return (
        f"ALTER ROLE {_exiger_nom(role, 'Nom du rôle')} "
        f"PASSWORD {quote_literal(mot_de_passe)}"
    )


# --------------------------------------------------------------- extensions
def sql_installer_extension(nom: str) -> str:
    """`CREATE EXTENSION IF NOT EXISTS …`, dans la base courante.

    `IF NOT EXISTS` rend le geste rejouable : réinstaller une extension déjà
    posée ne doit pas faire échouer un script d'initialisation entier.

    Une extension s'installe **base par base** : c'est la surprise n°1 (fiche
    `extensions`). Et toutes ne s'installent pas sans être superutilisateur —
    voir la fiche `extensions_de_confiance`.
    """
    erreur = valider_nom_extension(nom)
    if erreur is not None:
        raise ValueError(f"Nom d'extension invalide : {erreur}")
    return f"CREATE EXTENSION IF NOT EXISTS {quote_ident(nom)}"


# --------------------------------------------------------------------- base
def sql_reserver_base(base: str) -> str:
    """`REVOKE ALL ON DATABASE … FROM PUBLIC` : fermer la base aux autres rôles.

    Par défaut, PostgreSQL laisse TOUT rôle du cluster se connecter à TOUTE
    base : il n'y verra pas grand-chose sans droit sur les tables, mais il en
    verra la structure. Ce REVOKE ne touche pas le propriétaire, qui tient ses
    droits de sa qualité de propriétaire et non d'un GRANT.
    """
    return f"REVOKE ALL ON DATABASE {_exiger_nom(base, 'Nom de base')} FROM PUBLIC"


def sql_chemin_de_recherche(role: str, base: str, schema: str) -> str:
    """`ALTER ROLE … IN DATABASE … SET search_path = …`.

    Sans ça, une application qui utilise un schéma dédié doit préfixer chaque
    table de son nom de schéma — ce qu'aucun logiciel métier ne fait tout seul.
    Le réglage est posé pour CE rôle dans CETTE base seulement : les autres
    bases et les autres rôles ne changent pas de comportement.

    `public` reste en second : les extensions s'installent là par défaut, et
    leurs fonctions doivent rester trouvables.
    """
    return (
        f"ALTER ROLE {_exiger_nom(role, 'Nom du rôle')} "
        f"IN DATABASE {_exiger_nom(base, 'Nom de base')} "
        f"SET search_path = {_exiger_nom(schema, 'Nom du schéma')}, public"
    )


# --------------------------------------------------------- les deux recettes
def script_preparer_base(
    base: str,
    role: str,
    mot_de_passe: str,
    *,
    schema: str = "",
    extensions: tuple[str, ...] = (),
    reserver: bool = False,
    droits: str = "proprietaire",
    createrole: bool = False,
) -> list[str]:
    """La recette complète : de rien à une base prête pour un logiciel métier.

    `droits` : ce que le rôle obtient sur la base (`DROITS_BASE`). `proprietaire`
    (défaut) : il possède base et schéma, c'est ce qu'exige un logiciel qui crée
    ses tables. `ecriture` / `lecture` : la base reste au compte d'administration,
    le rôle reçoit `CONNECT` puis les droits sur les tables — présentes et à venir
    (`ALTER DEFAULT PRIVILEGES` sans `FOR ROLE` : il vise celui qui exécute le
    script, donc le futur créateur des tables).

    L'ordre n'est pas décoratif : le rôle avant la base (il en devient
    propriétaire à la création), la base avant le `\\c` (on n'entre pas dans ce
    qui n'existe pas), le schéma après (il vit DANS la base).

    `schema` vide = on reste sur `public`, et le rôle y reçoit alors les droits
    de création : depuis PostgreSQL 15, `public` n'est plus ouvert en écriture à
    tout le monde (fiche `schema_public`). Le GRANT est sans effet néfaste sur
    les versions antérieures, où il ne fait que confirmer un droit déjà acquis.
    """
    if droits not in DROITS_BASE:
        raise ValueError(f"droits inconnus : {droits!r}")
    complet = droits == "proprietaire"
    ordres = [
        sql_creer_role(role, mot_de_passe, createrole=createrole),
        sql_creer_base(base, role if complet else ""),
    ]
    if reserver:
        ordres.append(sql_reserver_base(base))
    if not complet:
        ordres.append(
            f"GRANT CONNECT ON DATABASE {_exiger_nom(base, 'Nom de base')} "
            f"TO {_exiger_nom(role, 'Nom du rôle')}"
        )
    ordres.append(meta_connecter(base))
    if schema:
        if complet:
            ordres.append(sql_creer_schema(schema, role))
        else:
            ordres.append(f"CREATE SCHEMA {_exiger_nom(schema, 'Nom du schéma')}")
        ordres.append(sql_chemin_de_recherche(role, base, schema))
    elif complet:
        ordres.extend(ordres_droits_schema("public", role, "creation"))
    if not complet:
        cible = schema or "public"
        ordres.extend(ordres_droits_schema(cible, role, droits))
        tables, sequences = (
            ("SELECT", "SELECT") if droits == "lecture"
            else ("SELECT, INSERT, UPDATE, DELETE", "USAGE, SELECT")
        )
        s, r = _exiger_nom(cible, "Nom du schéma"), _exiger_nom(role, "Nom du rôle")
        ordres.append(f"ALTER DEFAULT PRIVILEGES IN SCHEMA {s} GRANT {tables} ON TABLES TO {r}")
        ordres.append(
            f"ALTER DEFAULT PRIVILEGES IN SCHEMA {s} GRANT {sequences} ON SEQUENCES TO {r}"
        )
    for extension in extensions:
        ordres.append(sql_installer_extension(extension))
    return ordres


def script_compte_lecture(
    base: str,
    schema: str,
    role: str,
    mot_de_passe: str,
    proprietaire: str,
) -> list[str]:
    """Un second rôle qui LIT la base sans pouvoir rien y casser.

    Le cas d'usage : un outil de rapport, un tableau de bord, une extraction
    comptable. Trois droits suffisent — se connecter à la base, ouvrir le
    schéma, lire ses tables — plus le quatrième que tout le monde oublie : les
    privilèges par défaut, sans lesquels le compte perdrait de vue chaque table
    créée après aujourd'hui.
    """
    b = _exiger_nom(base, "Nom de base")
    r = _exiger_nom(role, "Nom du rôle")
    return [
        sql_creer_role(role, mot_de_passe),
        f"GRANT CONNECT ON DATABASE {b} TO {r}",
        meta_connecter(base),
    ] + ordres_droits_schema(schema, role, "lecture", proprietaire)
