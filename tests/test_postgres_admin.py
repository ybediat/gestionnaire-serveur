"""tests/test_postgres_admin.py — brique 21, lot B.

Couvre `core/postgres_admin.py` : enveloppe `docker exec` (déplacée depuis
`modules/backups.py`), construction des commandes psql, quoting/validation des
noms d'objet, découpage des sorties et les trois seuls ordres d'écriture.

Aucun Qt, aucun serveur. Les tests sur fixtures réelles arrivent avec le lot D
(les fichiers `fixtures/pg_*.txt` n'existent pas encore).
"""
import pytest

from core.postgres_admin import (
    SEP_CHAMP,
    SEP_LIGNE,
    build_psql_query_cmd,
    build_psql_script_cmd,
    masquer_mot_de_passe,
    parse_resultat,
    pg_exec,
    pg_user_flag,
    quote_ident,
    quote_literal,
    remplir_gabarit,
    sql_creer_base,
    sql_creer_role,
    sql_donner_droits,
    valider_nom_objet,
    valider_pid,
)

# Nom d'objet hostile de référence : tente de fermer l'identifiant, d'enchaîner
# un ordre destructeur et de commenter la fin de la requête.
NOM_HOSTILE = 'toto"; DROP DATABASE x; --'


# ------------------------------------------------------------------ quoting
def test_quote_ident_double_les_guillemets():
    assert quote_ident("ma_base") == '"ma_base"'
    assert quote_ident('a"b') == '"a""b"'


def test_quote_literal_double_les_apostrophes():
    assert quote_literal("secret") == "'secret'"
    assert quote_literal("l'été") == "'l''été'"


def test_quote_ident_neutralise_un_nom_hostile():
    """Seconde barrière : même si la validation était contournée, le nom
    hostile reste UN identifiant et non une suite d'ordres SQL."""
    cite = quote_ident(NOM_HOSTILE)
    assert cite.startswith('"') and cite.endswith('"')
    # Le `"` qui devait fermer l'identifiant a été doublé : il ne ferme plus rien.
    assert cite == '"toto""; DROP DATABASE x; --"'


# --------------------------------------------------------------- validation
@pytest.mark.parametrize("nom", ["metier", "app_1", "_interne", "a" * 63])
def test_valider_nom_objet_accepte(nom):
    assert valider_nom_objet(nom) is None


@pytest.mark.parametrize(
    "nom",
    [
        "",
        "ma base",          # espace
        "base;drop",        # point-virgule
        "base--commentaire",
        "Base",             # majuscule : imposerait des guillemets pour toujours
        "1base",            # commence par un chiffre
        "a" * 64,           # au-delà de NAMEDATALEN
        NOM_HOSTILE,
        "café",             # hors liste blanche
    ],
)
def test_valider_nom_objet_refuse(nom):
    message = valider_nom_objet(nom)
    assert message, f"{nom!r} aurait dû être refusé"
    assert message[0].isupper(), "message d'erreur destiné à l'écran, en français"


# --------------------------------------------------- commande de lecture
def _cmd(**kw):
    return build_psql_query_cmd("pg", "admin", "SELECT 1", **kw)


def test_build_psql_query_cmd_options_obligatoires():
    cmd = _cmd()
    assert " -X " in cmd                       # ignore le .psqlrc de l'image
    assert "ON_ERROR_STOP=1" in cmd            # code retour fiable
    assert " -t " in cmd                       # pas d'en-tête ni de pied
    assert "-A" in cmd                         # sortie non alignée
    assert SEP_CHAMP in cmd and SEP_LIGNE in cmd
    assert "-U admin" in cmd
    assert "-d postgres" in cmd


def test_build_psql_query_cmd_base_personnalisee():
    assert "-d metier" in build_psql_query_cmd("pg", "admin", "SELECT 1", base="metier")


def test_pg_user_flag_sans_compte_retombe_sur_le_defaut_du_conteneur():
    assert pg_user_flag("") == '-U "${POSTGRES_USER:-postgres}"'
    assert pg_user_flag("app") == "-U app"


def test_mode_sans_mot_de_passe():
    cmd = _cmd()
    assert cmd.startswith("docker exec pg sh -lc")
    assert "PGPASSWORD" not in cmd
    assert "docker exec -i" not in cmd


def test_mode_variable_denvironnement_resout_dans_le_conteneur():
    """Le nom de la variable circule, jamais sa valeur : c'est le shell du
    conteneur qui la résout."""
    cmd = _cmd(password_env="POSTGRES_PASSWORD")
    assert 'export PGPASSWORD="$POSTGRES_PASSWORD"' in cmd
    assert "$(cat)" not in cmd
    assert "docker exec -i" not in cmd


def test_mode_stdin_ouvre_lentree_standard():
    cmd = _cmd(with_password=True)
    assert 'export PGPASSWORD="$(cat)"' in cmd
    assert cmd.startswith("docker exec -i pg")


def test_aucune_valeur_de_secret_dans_la_commande_quel_que_soit_le_mode():
    """Le mot de passe n'est même pas un paramètre de construction : il arrive
    par l'environnement du conteneur ou par stdin. Ce test verrouille le fait
    qu'aucun chemin ne le fasse entrer dans la chaîne de commande."""
    for kw in ({}, {"password_env": "POSTGRES_PASSWORD"}, {"with_password": True}):
        cmd = _cmd(**kw)
        assert "s3cr3t" not in cmd
        assert "PASSWORD '" not in cmd


def test_nom_de_variable_denvironnement_hostile_refuse():
    with pytest.raises(ValueError):
        pg_exec("pg", "psql", False, "VAR; rm -rf /")


# ------------------------------------------------- commande d'écriture (stdin)
def test_build_psql_script_cmd_lit_le_sql_sur_stdin():
    cmd = build_psql_script_cmd("pg", "admin")
    assert "-f -" in cmd
    assert "ON_ERROR_STOP=1" in cmd
    assert " -X " in cmd
    # Pas de `-c` : rien du SQL ne passe en argument, donc rien au journal.
    assert " -c " not in cmd


@pytest.mark.parametrize("kwargs", [{}, {"password_env": "POSTGRES_PASSWORD"}])
def test_build_psql_script_cmd_ouvre_bien_stdin_du_conteneur(kwargs):
    """RÉGRESSION (bug constaté le 29/08/2026 sur le vrai serveur de Yannis).

    `-i` n'était posé que dans la branche « mot de passe sur stdin », parce que
    c'est là qu'un secret transitait — alors que `psql -f -` lit son SQL sur
    stdin lui aussi. Sans `-i`, `docker exec` ne transmet RIEN au conteneur :
    psql lit une entrée vide, n'exécute aucun ordre, et **sort en code 0**.
    L'appli annonçait « Rôle créé » sans qu'aucun rôle n'existe — le pire genre
    de panne, celle qui se félicite.
    """
    cmd = build_psql_script_cmd("pg", "admin", **kwargs)
    assert cmd.startswith("docker exec -i "), cmd


def test_toute_commande_alimentee_par_stdin_a_le_drapeau_i():
    """La garde générale, pour que le prochain constructeur qui lit stdin ne
    puisse pas refaire la même erreur : `-i` dès que quelque chose doit
    atteindre l'entrée standard du conteneur, secret OU script."""
    alimentees = [
        build_psql_script_cmd("pg", "admin"),
        build_psql_script_cmd("pg", "admin", password_env="POSTGRES_PASSWORD"),
        build_psql_query_cmd("pg", "admin", "SELECT 1", with_password=True),
        pg_exec("pg", "psql", False, stdin_ouvert=True),
    ]
    for cmd in alimentees:
        assert "docker exec -i " in cmd, cmd
    # Et l'inverse : une commande qui n'attend rien sur stdin ne l'ouvre pas.
    assert "docker exec -i " not in build_psql_query_cmd("pg", "admin", "SELECT 1")


def test_build_psql_script_cmd_ne_prend_jamais_stdin_pour_le_mot_de_passe():
    """stdin est déjà pris par le script : le mode `$(cat)` serait un conflit
    silencieux (le mot de passe serait lu comme du SQL)."""
    cmd = build_psql_script_cmd("pg", "admin", password_env="POSTGRES_PASSWORD")
    assert "$(cat)" not in cmd
    assert 'export PGPASSWORD="$POSTGRES_PASSWORD"' in cmd


# ------------------------------------------------------------- parse_resultat
def test_parse_resultat_sortie_vide():
    assert parse_resultat("") == []
    assert parse_resultat(SEP_LIGNE) == []


def test_parse_resultat_une_ligne():
    sortie = f"metier{SEP_CHAMP}412 MB{SEP_LIGNE}\n"
    assert parse_resultat(sortie) == [["metier", "412 MB"]]


def test_parse_resultat_plusieurs_lignes():
    sortie = (
        f"a{SEP_CHAMP}1{SEP_LIGNE}"
        f"b{SEP_CHAMP}2{SEP_LIGNE}"
        f"c{SEP_CHAMP}3{SEP_LIGNE}\n"
    )
    assert parse_resultat(sortie) == [["a", "1"], ["b", "2"], ["c", "3"]]


def test_parse_resultat_valeur_contenant_un_espace():
    """Le point de la manœuvre : `412 MB` ou `idle in transaction` ne doivent
    pas être coupés — d'où des séparateurs qui ne sont pas l'espace."""
    sortie = f"12345{SEP_CHAMP}idle in transaction{SEP_CHAMP}12 min{SEP_LIGNE}\n"
    assert parse_resultat(sortie) == [["12345", "idle in transaction", "12 min"]]


def test_parse_resultat_null_devient_chaine_vide():
    sortie = f"metier{SEP_CHAMP}{SEP_CHAMP}UTF8{SEP_LIGNE}\n"
    assert parse_resultat(sortie) == [["metier", "", "UTF8"]]


def test_parse_resultat_conserve_une_ligne_vide_au_milieu():
    """Une colonne unique valant NULL produit un enregistrement vide : seule la
    ligne vide FINALE (celle que psql ajoute toujours) doit disparaître."""
    sortie = f"a{SEP_LIGNE}{SEP_LIGNE}c{SEP_LIGNE}\n"
    assert parse_resultat(sortie) == [["a"], [""], ["c"]]


# ----------------------------------------------------------- SQL d'écriture
def test_sql_creer_base():
    sql = sql_creer_base("demo", "demo_app")
    assert sql == 'CREATE DATABASE "demo" OWNER "demo_app" ENCODING \'UTF8\''


@pytest.mark.parametrize("fabrique", [
    lambda: sql_creer_base(NOM_HOSTILE, "postgres"),
    lambda: sql_creer_base("demo", NOM_HOSTILE),
    lambda: sql_creer_role(NOM_HOSTILE, "mdp"),
    lambda: sql_donner_droits(NOM_HOSTILE, "app", True),
    lambda: sql_donner_droits("demo", NOM_HOSTILE, False),
])
def test_nom_hostile_refuse_par_la_validation(fabrique):
    """Première barrière : la construction du SQL échoue, elle ne produit pas
    un ordre « échappé mais absurde »."""
    with pytest.raises(ValueError):
        fabrique()


def test_sql_creer_role_ne_contient_jamais_superuser():
    for kw in ({}, {"createdb": True}, {"login": False}):
        sql = sql_creer_role("demo_app", "mdp", **kw)
        assert "SUPERUSER" not in sql.upper()


def test_sql_creer_role_options():
    assert sql_creer_role("demo_app", "mdp") == (
        "CREATE ROLE \"demo_app\" LOGIN PASSWORD 'mdp'"
    )
    assert "CREATEDB" in sql_creer_role("demo_app", "mdp", createdb=True)
    assert "LOGIN" not in sql_creer_role("demo_app", "mdp", login=False)


def test_sql_creer_role_echappe_le_mot_de_passe():
    sql = sql_creer_role("demo_app", "aujourd'hui")
    assert "PASSWORD 'aujourd''hui'" in sql


def test_sql_donner_droits_deux_modes():
    assert sql_donner_droits("demo", "app", True) == 'ALTER DATABASE "demo" OWNER TO "app"'
    assert sql_donner_droits("demo", "app", False) == (
        'GRANT ALL PRIVILEGES ON DATABASE "demo" TO "app"'
    )


# ------------------------------------------------------------------ masquage
def test_masquer_mot_de_passe():
    sql = sql_creer_role("demo_app", "s3cr3t")
    masque = masquer_mot_de_passe(sql)
    assert "s3cr3t" not in masque
    assert "PASSWORD '••••••'" in masque
    # Le reste de l'ordre reste lisible : c'est ce qu'on confirme.
    assert 'CREATE ROLE "demo_app" LOGIN' in masque


def test_masquer_mot_de_passe_gere_une_apostrophe_doublee():
    masque = masquer_mot_de_passe(sql_creer_role("demo_app", "aujourd'hui"))
    assert "aujourd" not in masque
    # Il ne reste que les deux apostrophes encadrant le masque : le doublement
    # interne a bien été avalé par le motif, pas coupé en son milieu.
    assert masque.count("'") == 2


def test_masquer_mot_de_passe_laisse_passer_le_reste():
    sql = sql_creer_base("demo", "app")
    assert masquer_mot_de_passe(sql) == sql


# ------------------------------------------------------------- garde générale
_INTERDITS = ["rm -r", "system prune", "volume prune", "down -v", "DROP ", "VACUUM FULL"]


def test_aucune_commande_interdite_produite_par_le_module():
    """Le module n'a aucun chemin vers une suppression : ni commande shell
    destructrice, ni `DROP`, ni `VACUUM FULL` (voir §Ce qu'on refuse)."""
    produits = [
        build_psql_query_cmd("pg", "admin", "SELECT 1"),
        build_psql_query_cmd("pg", "", "SELECT 1", password_env="POSTGRES_PASSWORD"),
        build_psql_script_cmd("pg", "admin"),
        sql_creer_base("demo", "app"),
        sql_creer_role("demo_app", "mdp", createdb=True),
        sql_donner_droits("demo", "app", True),
        sql_donner_droits("demo", "app", False),
    ]
    for texte in produits:
        for interdit in _INTERDITS:
            assert interdit not in texte, f"{interdit!r} trouvé dans {texte!r}"


# ============================================================================
#                    CATALOGUE ET FICHES (lot C)
# ============================================================================
from postgres_fiches import FICHES, REFUS, REQUETES, fiche, requete, texte_fiche  # noqa: E402


def test_identifiants_uniques():
    assert len(FICHES) == 15
    assert len(REQUETES) == 11


@pytest.mark.parametrize("req", list(REQUETES.values()), ids=lambda r: r.requete_id)
def test_chaque_fiche_id_reference_une_fiche_existante(req):
    if req.fiche_id:
        assert req.fiche_id in FICHES, f"{req.requete_id} pointe une fiche inconnue"


@pytest.mark.parametrize("req", list(REQUETES.values()), ids=lambda r: r.requete_id)
def test_toute_ecriture_est_expliquee(req):
    """Garantit qu'on n'ajoute pas une action sans dire pourquoi on la ferait :
    c'est l'intention de la brique, réduite à une assertion."""
    if req.ecriture:
        assert req.fiche_id, f"{req.requete_id} modifie le serveur sans fiche"


@pytest.mark.parametrize("f", list(FICHES.values()), ids=lambda f: f.fiche_id)
def test_les_fiches_sont_substantielles(f):
    assert f.titre
    assert len(f.texte) > 300, f"fiche {f.fiche_id} trop courte pour expliquer"


def test_le_catalogue_ne_contient_aucun_geste_destructeur():
    """Le périmètre est modeste par construction : pas de DROP, pas de
    suppression de données, pas de VACUUM FULL."""
    for req in REQUETES.values():
        haut = req.sql.upper()
        for interdit in ("DROP ", "DELETE ", "UPDATE ", "TRUNCATE", "VACUUM FULL"):
            assert interdit not in haut, f"{req.requete_id} : {interdit!r}"


def test_le_catalogue_ne_contient_pas_de_superuser():
    for req in REQUETES.values():
        assert "SUPERUSER" not in req.sql.upper()


def test_colonnes_declarees_pour_les_lectures():
    """`-t` supprime l'en-tête : les colonnes sont connues côté appli, c'est le
    contrat. Une lecture sans colonnes déclarées serait illisible."""
    for req in REQUETES.values():
        if not req.ecriture:
            assert req.colonnes, f"{req.requete_id} ne déclare pas ses colonnes"


def test_les_lectures_de_l_interieur_d_une_base_sont_marquees():
    """Une base est un univers isolé : schémas, tables et extensions ne se
    lisent que depuis la base concernée, pas depuis `postgres`."""
    for requete_id in ("schemas", "tables", "extensions"):
        assert REQUETES[requete_id].sur_base_selectionnee
    assert not REQUETES["bases"].sur_base_selectionnee
    assert not REQUETES["apercu"].sur_base_selectionnee


def test_les_lectures_filtrent_les_bases_inaccessibles():
    """Sans ce filtre, `pg_database_size` sur une base interdite lève une erreur
    et ON_ERROR_STOP fait échouer TOUTE la requête pour un compte non
    superutilisateur — le cas nominal de la brique 11."""
    for requete_id in ("apercu", "bases"):
        assert "has_database_privilege" in REQUETES[requete_id].sql


def test_les_trous_de_gabarit_sont_connus():
    """Les seuls trous admis sont ceux que `core.postgres_admin` sait remplir en
    validant : un `{quelquechose}` inconnu passerait un jour une saisie brute."""
    import re as _re

    for req in REQUETES.values():
        for trou in _re.findall(r"\{(\w+)\}", req.sql):
            assert trou in ("ident", "pid"), f"{req.requete_id} : trou {trou!r}"


def test_acces_tolerant_aux_identifiants_inconnus():
    assert fiche("nexistepas") is None
    assert requete("nexistepas") is None
    assert texte_fiche("nexistepas") == ""
    assert texte_fiche("vacuum").startswith("PostgreSQL ne modifie jamais")


def test_chaque_refus_est_motive():
    """Un geste absent doit être visible et expliqué, jamais une absence
    silencieuse (§Ce qu'on refuse)."""
    assert len(REFUS) == 6
    for libelle, motif, fiche_id in REFUS:
        assert libelle and len(motif) > 30
        if fiche_id:
            assert fiche_id in FICHES


# ---------------------------------------------------------- remplir_gabarit
def test_remplir_gabarit_ident():
    sql = remplir_gabarit(REQUETES["reindex"].sql, ident="metier")
    assert sql == 'REINDEX DATABASE "metier"'


def test_remplir_gabarit_ident_hostile_refuse():
    with pytest.raises(ValueError):
        remplir_gabarit(REQUETES["reindex"].sql, ident=NOM_HOSTILE)


def test_remplir_gabarit_pid():
    sql = remplir_gabarit(REQUETES["terminer_session"].sql, pid="4821")
    assert sql == "SELECT pg_terminate_backend(4821)"


@pytest.mark.parametrize("pid", ["", "0", "-3", "4821; DROP DATABASE x", None, "abc"])
def test_valider_pid_refuse(pid):
    with pytest.raises(ValueError):
        valider_pid(pid)


def test_remplir_gabarit_laisse_le_sql_sans_trou_intact():
    assert remplir_gabarit(REQUETES["bases"].sql) == REQUETES["bases"].sql


# ============================================================================
#              SORTIES RÉELLES DU MODE SIMULATION (lot D)
# ============================================================================
# Les fixtures ne servent pas qu'à la démo : ce sont les seules sorties au
# format du contrat (\x1f / \x1e) dont on dispose, donc le vrai jeu de test de
# `parse_resultat`.
from conftest import lire_fixture  # noqa: E402


def test_fixture_bases_se_decoupe():
    lignes = parse_resultat(lire_fixture("pg_bases.txt"))
    assert len(lignes) == 3
    assert lignes[0] == ["nextcloud", "nextcloud", "UTF8", "826 MB", "2"]
    # Le tri par taille décroissante de la requête est respecté par la fixture.
    assert [l[0] for l in lignes] == ["nextcloud", "metier", "postgres"]


def test_fixture_bases_valeur_avec_espace_non_coupee():
    lignes = parse_resultat(lire_fixture("pg_bases.txt"))
    assert lignes[2][3] == "7981 kB"


def test_fixture_apercu_ligne_unique():
    lignes = parse_resultat(lire_fixture("pg_apercu.txt"))
    assert len(lignes) == 1
    version, uptime, taille, connexions, maximum, cache = lignes[0]
    assert version == "16.9"
    assert uptime == "12 days 04:31:07"
    assert int(connexions) < int(maximum)
    assert float(cache) == 99.4


def test_fixture_activite_champs_vides_et_requete_longue():
    lignes = parse_resultat(lire_fixture("pg_activite.txt"))
    assert len(lignes) == 5
    assert all(len(l) == 7 for l in lignes), "7 colonnes sur chaque ligne"
    # Processus système : base, rôle, état et requête vides — c'est le cas qui
    # casse un découpage naïf, et celui qui doit griser le bouton d'interruption.
    systeme = [l for l in lignes if l[5] != "client backend"]
    assert len(systeme) == 2
    assert systeme[0][1] == "" and systeme[0][6] == ""
    # Une session sans `state_change` remonte -1 seconde, pas une erreur.
    assert any(l[4] == "-1" for l in lignes)


def test_fixture_activite_contient_la_session_a_surveiller():
    """Le cas pédagogique de la fiche `connexions` : une transaction laissée
    ouverte depuis plus de cinq minutes."""
    lignes = parse_resultat(lire_fixture("pg_activite.txt"))
    suspectes = [l for l in lignes if l[3] == "idle in transaction" and int(l[4]) > 300]
    assert len(suspectes) == 1
    assert suspectes[0][0] == "4821"


def test_fixture_tables_lignes_mortes():
    lignes = parse_resultat(lire_fixture("pg_tables.txt"))
    assert len(lignes) == 5
    morts = {l[1]: int(l[4]) for l in lignes}
    assert morts["evenements"] > 400000, "la table qui justifie la fiche VACUUM"
    assert morts["migrations"] == 0


def test_fixture_terminate():
    assert parse_resultat(lire_fixture("pg_terminate.txt")) == [["t"]]


@pytest.mark.parametrize(
    "nom", ["pg_apercu.txt", "pg_bases.txt", "pg_schemas.txt", "pg_tables.txt",
            "pg_extensions.txt", "pg_activite.txt", "pg_terminate.txt",
            "pg_roles.txt"])
def test_les_fixtures_respectent_le_contrat_de_colonnes(nom):
    """Toutes les lignes d'une fixture ont le même nombre de champs : une
    fixture bancale ferait passer au vert un découpage faux."""
    lignes = parse_resultat(lire_fixture(nom))
    assert lignes
    largeurs = {len(l) for l in lignes}
    assert len(largeurs) == 1, f"{nom} : largeurs {largeurs}"


def test_completude_du_mode_simulation():
    """Chaque requête du catalogue a une réponse factice, et c'est BIEN celle
    qu'on croit : `--fake --smoke` ne doit rien faire exploser au parsing, et
    une regex trop gourmande d'une autre brique se verrait ici.
    """
    import re as _re

    from core.fake_fixtures import FIXTURES

    attendu = {
        "apercu": "pg_apercu.txt",
        "bases": "pg_bases.txt",
        "schemas": "pg_schemas.txt",
        "tables": "pg_tables.txt",
        "extensions": "pg_extensions.txt",
        "roles": "pg_roles.txt",
        "activite": "pg_activite.txt",
        "terminer_session": "pg_terminate.txt",
        "analyze": "",
        "vacuum": "",
        "reindex": "",
    }
    for requete_id, req in REQUETES.items():
        sql = remplir_gabarit(req.sql, ident="metier", pid=4821)
        cmd = build_psql_query_cmd("postgres-metier", "postgres", sql, base="metier")
        trouve = next(
            (spec for motif, spec, _ in FIXTURES if _re.search(motif, cmd)), None
        )
        assert trouve is not None, f"{requete_id} n'a aucune réponse en simulation"
        cible = attendu[requete_id]
        attendu_spec = f"fichier:{cible}" if cible else ""
        assert trouve == attendu_spec, (
            f"{requete_id} est capté par la mauvaise entrée : {trouve!r}"
        )

    # Les trois écritures du volet « Créer » passent par la commande stdin, qui
    # est identique pour les trois : une seule entrée les couvre.
    cmd_ecriture = build_psql_script_cmd("postgres-metier", "postgres", base="metier")
    assert any(_re.search(motif, cmd_ecriture) for motif, _, _ in FIXTURES)


# ============================================================================
#        PRÉPARER UNE BASE POUR UNE APPLICATION (brique 64)
# ============================================================================
from postgres_fiches import EXTENSIONS, extension  # noqa: E402

from core.postgres_admin import (  # noqa: E402
    NIVEAUX_SCHEMA,
    assembler_script,
    meta_connecter,
    ordres_droits_schema,
    script_compte_lecture,
    script_preparer_base,
    sql_changer_mot_de_passe,
    sql_chemin_de_recherche,
    sql_creer_schema,
    sql_installer_extension,
    sql_reserver_base,
    valider_nom_extension,
)


# --------------------------------------------------------- ordres unitaires
def test_sql_creer_schema_porte_un_proprietaire():
    """Sans AUTHORIZATION, le schéma appartiendrait au compte d'administration
    et l'application ne pourrait rien y créer."""
    assert sql_creer_schema("facturation", "metier_app") == (
        'CREATE SCHEMA "facturation" AUTHORIZATION "metier_app"'
    )


def test_sql_reserver_base_ne_touche_que_public():
    sql = sql_reserver_base("metier")
    assert sql == 'REVOKE ALL ON DATABASE "metier" FROM PUBLIC'
    assert "DROP" not in sql


def test_sql_chemin_de_recherche_garde_public_en_second():
    """`public` reste joignable : les extensions s'y installent par défaut et
    leurs fonctions doivent rester trouvables."""
    sql = sql_chemin_de_recherche("metier_app", "metier", "facturation")
    assert sql == (
        'ALTER ROLE "metier_app" IN DATABASE "metier" '
        'SET search_path = "facturation", public'
    )


def test_sql_changer_mot_de_passe_est_masquable():
    sql = sql_changer_mot_de_passe("metier_app", "s3cr3t")
    assert sql == "ALTER ROLE \"metier_app\" PASSWORD 's3cr3t'"
    assert "s3cr3t" not in masquer_mot_de_passe(sql)


@pytest.mark.parametrize("fabrique", [
    lambda: sql_creer_schema(NOM_HOSTILE, "app"),
    lambda: sql_creer_schema("s", NOM_HOSTILE),
    lambda: sql_changer_mot_de_passe(NOM_HOSTILE, "mdp"),
    lambda: sql_reserver_base(NOM_HOSTILE),
    lambda: sql_chemin_de_recherche(NOM_HOSTILE, "b", "s"),
    lambda: meta_connecter(NOM_HOSTILE),
    lambda: ordres_droits_schema(NOM_HOSTILE, "app", "lecture"),
    lambda: ordres_droits_schema("s", NOM_HOSTILE, "lecture"),
    lambda: ordres_droits_schema("s", "app", "lecture", NOM_HOSTILE),
    lambda: sql_installer_extension(NOM_HOSTILE),
    lambda: script_preparer_base(NOM_HOSTILE, "app", "mdp"),
    lambda: script_compte_lecture("b", "s", NOM_HOSTILE, "mdp", "app"),
])
def test_brique_64_refuse_tout_nom_hostile(fabrique):
    """Même barrière que la brique 21 : la construction échoue, elle ne produit
    pas un ordre « échappé mais absurde »."""
    with pytest.raises(ValueError):
        fabrique()


# ------------------------------------------------------- droits sur un schéma
def test_ordres_droits_schema_proprietaire_et_creation():
    assert ordres_droits_schema("public", "metier_app", "proprietaire") == [
        'ALTER SCHEMA "public" OWNER TO "metier_app"'
    ]
    assert ordres_droits_schema("public", "metier_app", "creation") == [
        'GRANT USAGE, CREATE ON SCHEMA "public" TO "metier_app"'
    ]


def test_ordres_droits_schema_lecture_couvre_les_tables_futures():
    """LE piège de la fiche `privileges_par_defaut` : `ON ALL TABLES` ne vaut
    que pour l'existant, il faut le second ordre pour la suite."""
    ordres = ordres_droits_schema("public", "rapport", "lecture", "metier_app")
    assert any("ON ALL TABLES IN SCHEMA" in o for o in ordres)
    defaut = [o for o in ordres if o.startswith("ALTER DEFAULT PRIVILEGES")]
    assert len(defaut) == 2, "tables ET séquences"
    # `FOR ROLE` désigne le CRÉATEUR des futures tables, pas le bénéficiaire.
    assert all('FOR ROLE "metier_app"' in o for o in defaut)
    assert all(o.endswith('TO "rapport"') for o in defaut)


def test_ordres_droits_schema_lecture_ne_donne_aucune_ecriture():
    ordres = ordres_droits_schema("public", "rapport", "lecture", "metier_app")
    for interdit in ("INSERT", "UPDATE", "DELETE", "CREATE"):
        assert not any(interdit in o for o in ordres), interdit


def test_ordres_droits_schema_ecriture_ne_donne_pas_la_creation():
    """« Lit et modifie » n'est pas « crée ses propres tables » : sans CREATE
    sur le schéma, le rôle ne peut pas en ajouter."""
    ordres = ordres_droits_schema("public", "app", "ecriture", "metier_app")
    assert any("INSERT" in o for o in ordres)
    assert not any("CREATE" in o for o in ordres)


def test_ordres_droits_schema_sans_proprietaire_omet_les_defauts():
    """Propriétaire inconnu : on pose ce qu'on sait poser, sans inventer le rôle
    créateur — un `ALTER DEFAULT PRIVILEGES` au mauvais nom réussit et ne sert
    à rien, ce qui est pire que son absence."""
    ordres = ordres_droits_schema("public", "rapport", "lecture")
    assert not any(o.startswith("ALTER DEFAULT PRIVILEGES") for o in ordres)


def test_ordres_droits_schema_niveau_inconnu():
    with pytest.raises(ValueError):
        ordres_droits_schema("public", "app", "superadmin")


def test_les_quatre_niveaux_sont_constructibles():
    for niveau in NIVEAUX_SCHEMA:
        assert ordres_droits_schema("public", "app", niveau, "metier_app")


# ------------------------------------------------------------- extensions
def test_extension_avec_tiret_acceptee_mais_pas_par_valider_nom_objet():
    """`uuid-ossp` est un nom d'extension légitime que `valider_nom_objet`
    refuse à juste titre pour une base : d'où la liste blanche séparée."""
    assert valider_nom_objet("uuid-ossp") is not None
    assert valider_nom_extension("uuid-ossp") is None
    assert sql_installer_extension("uuid-ossp") == (
        'CREATE EXTENSION IF NOT EXISTS "uuid-ossp"'
    )


def test_sql_installer_extension_est_rejouable():
    assert "IF NOT EXISTS" in sql_installer_extension("pgcrypto")


@pytest.mark.parametrize("nom", ["", "PgCrypto", "pg crypto", "1extension", "a;b"])
def test_valider_nom_extension_refuse(nom):
    assert valider_nom_extension(nom) is not None


def test_catalogue_extensions_utilisable_tel_quel():
    """Chaque extension proposée doit produire un ordre valide : c'est ce qui
    garantit qu'ajouter une ligne de donnée suffit à en proposer une nouvelle."""
    assert EXTENSIONS
    noms = [e.nom for e in EXTENSIONS]
    assert len(noms) == len(set(noms))
    for ext in EXTENSIONS:
        assert valider_nom_extension(ext.nom) is None
        assert len(ext.resume) > 30, f"{ext.nom} : résumé trop court pour choisir"
        assert sql_installer_extension(ext.nom)
    assert extension("uuid-ossp") is not None
    assert extension("postgis") is None, "non « de confiance » : hors liste"


# -------------------------------------------------------- assemblage du script
def test_assembler_script_une_ligne_par_ordre():
    assert assembler_script(["SELECT 1", "SELECT 2"]) == "SELECT 1;\nSELECT 2;"


def test_assembler_script_ne_met_jamais_de_point_virgule_a_une_meta_commande():
    r"""`\c metier;` ferait échouer psql avec un message incompréhensible."""
    script = assembler_script([meta_connecter("metier"), "SELECT 1"])
    assert script == '\\c "metier"\nSELECT 1;'


def test_assembler_script_ignore_le_vide_et_ne_double_pas_le_separateur():
    assert assembler_script(["SELECT 1;", "", "  ", "SELECT 2"]) == "SELECT 1;\nSELECT 2;"


# ------------------------------------------------------------ les deux recettes
def test_script_preparer_base_ordre_des_ordres():
    """L'ordre n'est pas décoratif : le rôle avant la base (il en devient
    propriétaire), la base avant le `\\c` (on n'entre pas dans ce qui n'existe
    pas), le schéma après (il vit DANS la base)."""
    ordres = script_preparer_base("metier", "metier_app", "mdp", schema="facturation")
    assert ordres[0].startswith("CREATE ROLE")
    assert ordres[1].startswith("CREATE DATABASE")
    assert ordres[2].startswith("\\c")
    assert ordres[3].startswith("CREATE SCHEMA")
    assert ordres[4].startswith("ALTER ROLE")


def test_script_preparer_base_sur_public_ouvre_la_creation():
    """Sans schéma dédié, le rôle reçoit CREATE sur `public` : depuis
    PostgreSQL 15, il ne l'a plus d'office (fiche `schema_public`)."""
    ordres = script_preparer_base("metier", "metier_app", "mdp")
    assert not any(o.startswith("CREATE SCHEMA") for o in ordres)
    assert 'GRANT USAGE, CREATE ON SCHEMA "public" TO "metier_app"' in ordres
    # Aucun search_path : le défaut de PostgreSQL convient déjà.
    assert not any("search_path" in o for o in ordres)


def test_script_preparer_base_droits_lecture_laisse_la_base_a_l_admin():
    ordres = script_preparer_base("metier", "metier_app", "mdp",
                                  schema="facturation", droits="lecture")
    assert ordres[1] == 'CREATE DATABASE "metier" ENCODING \'UTF8\''
    assert 'GRANT CONNECT ON DATABASE "metier" TO "metier_app"' in ordres
    assert 'CREATE SCHEMA "facturation"' in ordres
    assert 'GRANT SELECT ON ALL TABLES IN SCHEMA "facturation" TO "metier_app"' in ordres
    assert ('ALTER DEFAULT PRIVILEGES IN SCHEMA "facturation" '
            'GRANT SELECT ON TABLES TO "metier_app"') in ordres
    assert not any("OWNER" in o or "AUTHORIZATION" in o for o in ordres)


def test_script_preparer_base_droits_ecriture_sur_public():
    ordres = script_preparer_base("metier", "metier_app", "mdp", droits="ecriture")
    assert ('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES '
            'IN SCHEMA "public" TO "metier_app"') in ordres
    assert not any("CREATE ON SCHEMA" in o for o in ordres)


def test_script_preparer_base_createrole():
    assert "CREATEROLE" not in script_preparer_base("m", "m_app", "mdp")[0]
    ordres = script_preparer_base("m", "m_app", "mdp", createrole=True)
    assert ordres[0].startswith('CREATE ROLE "m_app" LOGIN CREATEROLE PASSWORD')


def test_script_preparer_base_droits_inconnus():
    with pytest.raises(ValueError):
        script_preparer_base("metier", "metier_app", "mdp", droits="root")


def test_script_preparer_base_options():
    ordres = script_preparer_base(
        "metier", "metier_app", "mdp",
        extensions=("pgcrypto", "uuid-ossp"), reserver=True,
    )
    assert any(o.startswith("REVOKE ALL ON DATABASE") for o in ordres)
    # Les extensions viennent APRÈS le \c : elles s'installent base par base.
    index_c = next(i for i, o in enumerate(ordres) if o.startswith("\\c"))
    extensions = [i for i, o in enumerate(ordres) if o.startswith("CREATE EXTENSION")]
    assert len(extensions) == 2
    assert min(extensions) > index_c


def test_script_preparer_base_ne_supprime_jamais_rien():
    ordres = script_preparer_base("metier", "metier_app", "mdp", schema="facturation",
                                  extensions=("pgcrypto",), reserver=True)
    script = assembler_script(ordres)
    for interdit in ("DROP", "TRUNCATE", "DELETE", "SUPERUSER"):
        assert interdit not in script.upper(), interdit


def test_script_preparer_base_masque_le_mot_de_passe_a_l_affichage():
    """Ce qui s'affiche dans `confirm_action` ne doit pas être copiable au
    presse-papiers avec le secret dedans."""
    script = assembler_script(script_preparer_base("metier", "metier_app", "s3cr3t"))
    assert "s3cr3t" in script, "le script réellement envoyé n'est pas modifié"
    assert "s3cr3t" not in masquer_mot_de_passe(script)


def test_script_compte_lecture_couvre_les_quatre_droits():
    ordres = script_compte_lecture("metier", "public", "rapport", "mdp", "metier_app")
    script = assembler_script(ordres)
    assert 'GRANT CONNECT ON DATABASE "metier" TO "rapport"' in script
    assert 'GRANT USAGE ON SCHEMA "public" TO "rapport"' in script
    assert "GRANT SELECT ON ALL TABLES" in script
    assert "ALTER DEFAULT PRIVILEGES" in script


def test_script_compte_lecture_donne_bien_de_la_lecture_seule():
    script = assembler_script(
        script_compte_lecture("metier", "public", "rapport", "mdp", "metier_app")
    )
    for interdit in ("INSERT", "UPDATE", "DELETE", "DROP", "CREATE SCHEMA"):
        assert interdit not in script.upper(), interdit
    # Le GRANT CONNECT est un ordre de niveau cluster : il précède le \c.
    assert script.index("GRANT CONNECT") < script.index("\\c")


def test_brique_64_ne_produit_aucune_commande_interdite():
    produits = [
        assembler_script(script_preparer_base(
            "metier", "app", "mdp", schema="s", extensions=("pgcrypto",), reserver=True)),
        assembler_script(script_compte_lecture("metier", "public", "r", "mdp", "app")),
        sql_creer_schema("s", "app"),
        sql_changer_mot_de_passe("app", "mdp"),
        sql_installer_extension("pgcrypto"),
        sql_reserver_base("metier"),
        sql_chemin_de_recherche("app", "metier", "s"),
        *ordres_droits_schema("s", "app", "ecriture", "proprio"),
    ]
    for texte in produits:
        for interdit in _INTERDITS:
            assert interdit not in texte, f"{interdit!r} trouvé dans {texte!r}"
        assert "SUPERUSER" not in texte.upper()


def test_les_ecritures_de_la_64_ont_une_reponse_en_simulation():
    """Tout passe par la commande stdin déjà en table — encore faut-il l'avoir
    vérifié, et vérifié que sa réponse n'est pas VIDE : la page traite une
    sortie vide comme « le script n'est jamais arrivé jusqu'à psql » (le bug du
    29/08/2026). Une fixture vide ferait échouer en simulation ce qui réussit
    en vrai — le pire genre de fixture."""
    import re as _re

    from core.fake_fixtures import FIXTURES

    cmd = build_psql_script_cmd("postgres-metier", "postgres", base="metier")
    spec = next((s for motif, s, _ in FIXTURES if _re.search(motif, cmd)), None)
    assert spec, "aucune réponse factice pour le chemin script"
    assert spec.startswith("fichier:"), spec
    from conftest import lire_fixture as _lire

    assert _lire(spec.split(":", 1)[1]).strip(), "la fixture du chemin script est vide"


def test_les_cinq_fiches_de_la_64_existent():
    """Un bouton sans fiche est un bug (règle de la brique 21) : chaque geste
    ajouté par la 64 pointe une fiche, et elle doit exister."""
    for fiche_id in ("preparer_base", "schema_public", "privileges_par_defaut",
                     "extensions_de_confiance", "mot_de_passe_role"):
        assert fiche_id in FICHES
        assert len(texte_fiche(fiche_id)) > 300
