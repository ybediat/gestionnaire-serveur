"""tests/test_couverture_sauvegarde.py — brique 53 (couverture des sauvegardes).

Fonctions pures uniquement (aucun Qt) : `conteneurs_requis`,
`noms_conteneurs_actifs` et surtout `calculer_couverture`, la fonction la
plus testée du module (pendant de `verifier_serveur_vide` de la brique 52).

Brique 65 : `sources_orphelines`, le sens inverse (déclaré sans installé).
Ses cas limites sont ceux qui feraient proposer un retrait à tort — source
sans conteneur, application à moitié retirée, nommage Compose par défaut.
"""
import couverture_sauvegarde as cs
from core.backup_sources import (
    ArchiveHoteSpec,
    ArchiveSpec,
    BaseInfluxSpec,
    BaseMariaSpec,
    BaseMongoSpec,
    BaseRedisSpec,
    BaseSpec,
    SourceSauvegarde,
)


def _ligne(nom: str) -> str:
    """Une ligne de `docker ps -a --format '{{.Names}}'` : le nom, rien d'autre."""
    return nom


# --------------------------------------------------------------- specs_connues
def test_specs_connues_couvre_les_recettes_actuelles():
    """8 de la brique 47 (déclarées aussi à l'installation) + 20 de l'extension
    du 25/08/2026 (dont AdGuard Home, ajouté ensuite), en deux temps :
    bases_de_donnees/arr_stack/acces_services (7), puis le reste du catalogue et
    heberger_proches (13) — jamais déclarées à l'installation, voir le docstring
    du module."""
    specs = cs.specs_connues()
    # + serveur SFTP (brique 78, déclaré à l'installation) + Etherpad et Rallly
    # (06/10/2026). + Bazarr (parcours *arr, 15/11/2026). + Seerr (06/12/2026).
    assert len(specs) == 34
    # ids uniques : une collision casserait silencieusement la déclaration.
    assert len({s.id for s in specs}) == len(specs)


def test_specs_connues_contient_l_extension_du_25_08():
    ids = {s.id for s in cs.specs_connues()}
    assert ids >= {
        "mariadb-bdd", "prowlarr", "qbittorrent", "sonarr", "radarr",
        "homepage", "authelia", "pgadmin", "adguardhome", "radicale",
        "wordpress", "vaultwarden", "jellyfin", "navidrome", "stirling-pdf",
        "trilium", "paperless", "mumble", "gotosocial", "minecraft",
    }


# ------------------------------------------------------------------ note_pour
def test_note_pour_arr_stack_mentionne_mediatheque():
    for spec_id in ("prowlarr", "qbittorrent", "sonarr", "radarr", "bazarr"):
        assert "mediatheque" in cs.note_pour(spec_id)


def test_note_pour_sans_avertissement():
    assert cs.note_pour("dockge") == ""
    assert cs.note_pour("id-inconnu") == ""


def test_note_pour_jellyfin_mentionne_media():
    assert "médias" in cs.note_pour("jellyfin")


def test_note_pour_navidrome_mentionne_musique():
    assert "musicale" in cs.note_pour("navidrome")


def test_paperless_couvert_entierement_sans_note():
    """Base `paperless-db` dumpée depuis le 23/09/2026 : plus rien à avertir."""
    assert cs.note_pour("paperless") == ""
    spec = next(s for s in cs.specs_connues() if s.id == "paperless")
    assert cs.conteneurs_requis(spec) == ["paperless", "paperless-db"]


# ------------------------------------------------------------ conteneurs_requis
def test_conteneurs_requis_une_seule_composante():
    spec = SourceSauvegarde(id="x", libelle="X", archive=ArchiveSpec(conteneur="x-app"))
    assert cs.conteneurs_requis(spec) == ["x-app"]


def test_conteneurs_requis_archive_et_base():
    spec = SourceSauvegarde(
        id="x", libelle="X",
        archive=ArchiveSpec(conteneur="x-app"),
        base=BaseSpec(conteneur="x-db"),
    )
    assert cs.conteneurs_requis(spec) == ["x-app", "x-db"]


def test_conteneurs_requis_dedupliques():
    spec = SourceSauvegarde(
        id="x", libelle="X",
        archive=ArchiveSpec(conteneur="x-app"),
        base_maria=BaseMariaSpec(conteneur="x-app"),
    )
    assert cs.conteneurs_requis(spec) == ["x-app"]


def test_conteneurs_requis_aucune_composante():
    spec = SourceSauvegarde(id="x", libelle="X")
    assert cs.conteneurs_requis(spec) == []


# -------------------------------------------------------- noms_conteneurs_actifs
def test_noms_conteneurs_actifs_plusieurs_lignes():
    sortie = _ligne("dockge") + "\n" + _ligne("nextcloud")
    assert cs.noms_conteneurs_actifs(sortie) == ["dockge", "nextcloud"]


def test_noms_conteneurs_actifs_sortie_vide():
    assert cs.noms_conteneurs_actifs("") == []


def test_noms_conteneurs_actifs_lignes_vides_et_espaces_ignorees():
    assert cs.noms_conteneurs_actifs("\n  \ndockge\n\n  nextcloud  \n") == [
        "dockge", "nextcloud",
    ]


# ----------------------------------------------------------- calculer_couverture
_SPEC_A = SourceSauvegarde(id="a", libelle="Appli A", archive=ArchiveSpec(conteneur="a-app"))
_SPEC_B = SourceSauvegarde(
    id="b", libelle="Appli B",
    archive=ArchiveSpec(conteneur="b-app"),
    base_maria=BaseMariaSpec(conteneur="b-db"),
)
_SPECS_TEST = (_SPEC_A, _SPEC_B)


def test_calculer_couverture_manque_conteneur_present_id_absent():
    manques, couvertes = cs.calculer_couverture(_ligne("a-app"), [], specs=_SPECS_TEST)
    assert [s.id for s in manques] == ["a"]
    assert couvertes == []


def test_calculer_couverture_couverte_id_deja_declare():
    declaree = SourceSauvegarde(id="a", libelle="Appli A (modifiée)")
    manques, couvertes = cs.calculer_couverture(_ligne("a-app"), [declaree], specs=_SPECS_TEST)
    assert manques == []
    assert [s.id for s in couvertes] == ["a"]


def test_calculer_couverture_conteneur_absent_ignoree():
    """Aucun conteneur de la recette présent : ni manque, ni couverte — pas
    installée, rien à signaler."""
    manques, couvertes = cs.calculer_couverture(_ligne("autre-chose"), [], specs=_SPECS_TEST)
    assert manques == []
    assert couvertes == []


def test_calculer_couverture_un_seul_conteneur_sur_deux_suffit():
    """Appli B référence deux conteneurs (archive + base_maria) : la présence
    d'UN SEUL suffit à la considérer installée (ex. base pas encore montée)."""
    manques, _couvertes = cs.calculer_couverture(_ligne("b-app"), [], specs=_SPECS_TEST)
    assert [s.id for s in manques] == ["b"]


def test_calculer_couverture_conteneur_partage_par_deux_recettes():
    """Cas théorique (aucune recette réelle ne le fait aujourd'hui) : si deux
    recettes référençaient le même conteneur, les deux sont candidates."""
    spec_a = SourceSauvegarde(id="a", libelle="A", archive=ArchiveSpec(conteneur="commun"))
    spec_b = SourceSauvegarde(id="b", libelle="B", archive=ArchiveSpec(conteneur="commun"))
    manques, _couvertes = cs.calculer_couverture(
        _ligne("commun"), [], specs=(spec_a, spec_b)
    )
    assert {s.id for s in manques} == {"a", "b"}


def test_calculer_couverture_plusieurs_specs_melangees():
    sortie = _ligne("a-app") + "\n" + _ligne("b-app") + "\n" + _ligne("b-db")
    declaree_b = SourceSauvegarde(id="b", libelle="Appli B")
    manques, couvertes = cs.calculer_couverture(sortie, [declaree_b], specs=_SPECS_TEST)
    assert [s.id for s in manques] == ["a"]
    assert [s.id for s in couvertes] == ["b"]


# ------------------------------------------------------------- _conteneur_reel
# Ajouté le 25/08/2026 : sur le vrai serveur de Yannis, la quasi-totalité des
# applis catalogue tournent avec le nommage PAR DÉFAUT de Compose V2
# (`<projet>-<service>-<n>`), pas le `container_name:` de la recette — soit
# déployées avant son ajout, soit collées à la main. Sans repli, le scanner ne
# détectait quasiment rien de réel.
def test_conteneur_reel_exact():
    assert cs._conteneur_reel("vaultwarden", {"vaultwarden"}) == "vaultwarden"


def test_conteneur_reel_nommage_compose_par_defaut():
    actifs = {"vaultwarden-vaultwarden-1"}
    assert cs._conteneur_reel("vaultwarden", actifs) == "vaultwarden-vaultwarden-1"


def test_conteneur_reel_nom_requis_contenant_un_tiret():
    """`stirling-pdf` a déjà un tiret : le nommage par défaut donne
    `stirlingpdf-stirling-pdf-1` — le repli doit quand même le reconnaître."""
    actifs = {"stirlingpdf-stirling-pdf-1"}
    assert cs._conteneur_reel("stirling-pdf", actifs) == "stirlingpdf-stirling-pdf-1"


def test_conteneur_reel_aucune_correspondance():
    assert cs._conteneur_reel("vaultwarden", {"autre-chose"}) is None


def test_conteneur_reel_exact_prefere_au_nommage_par_defaut():
    actifs = {"vaultwarden", "vaultwarden-vaultwarden-1"}
    assert cs._conteneur_reel("vaultwarden", actifs) == "vaultwarden"


# ------------------------------------------------------------------- resoudre
def test_resoudre_remplace_par_le_nom_reel():
    spec = SourceSauvegarde(id="v", libelle="V", archive=ArchiveSpec(conteneur="vaultwarden"))
    resolu = cs.resoudre(spec, {"vaultwarden-vaultwarden-1"})
    assert resolu.archive.conteneur == "vaultwarden-vaultwarden-1"
    assert resolu.id == "v"  # le reste de la spec est inchangé


def test_resoudre_garde_le_nom_d_origine_si_rien_ne_correspond():
    spec = SourceSauvegarde(id="v", libelle="V", archive=ArchiveSpec(conteneur="vaultwarden"))
    resolu = cs.resoudre(spec, set())
    assert resolu.archive.conteneur == "vaultwarden"


def test_resoudre_deux_composantes_independamment():
    spec = SourceSauvegarde(
        id="n", libelle="N",
        archive=ArchiveSpec(conteneur="nextcloud"),
        base_maria=BaseMariaSpec(conteneur="nextcloud-db"),
    )
    resolu = cs.resoudre(spec, {"nextcloud-nextcloud-1", "nextcloud-db"})
    assert resolu.archive.conteneur == "nextcloud-nextcloud-1"
    assert resolu.base_maria.conteneur == "nextcloud-db"  # exact, inchangé


def test_calculer_couverture_manque_porte_le_nom_reel_detecte():
    """C'est ce spec-là que « Déclarer automatiquement » enregistrerait —
    avec le nom de conteneur d'origine, la source ne trouverait jamais rien."""
    spec = SourceSauvegarde(id="v", libelle="Vaultwarden", archive=ArchiveSpec(conteneur="vaultwarden"))
    manques, _couvertes = cs.calculer_couverture(
        _ligne("vaultwarden-vaultwarden-1"), [], specs=(spec,)
    )
    assert manques[0].archive.conteneur == "vaultwarden-vaultwarden-1"


# ============================================================================
#          SOURCES ORPHELINES — le sens inverse (brique 65)
# ============================================================================
_DECLAREE_A = SourceSauvegarde(
    id="a", libelle="Appli A", archive=ArchiveSpec(conteneur="a-app"),
)
_DECLAREE_B = SourceSauvegarde(
    id="b", libelle="Appli B",
    archive=ArchiveSpec(conteneur="b-app"),
    base_maria=BaseMariaSpec(conteneur="b-db"),
)


def test_orphelines_conteneur_disparu():
    """Le cas nominal : l'application a été retirée, sa déclaration est restée."""
    orphelines = cs.sources_orphelines(_ligne("autre-chose"), [_DECLAREE_A])
    assert [s.id for s in orphelines] == ["a"]


def test_orphelines_conteneur_toujours_la():
    assert cs.sources_orphelines(_ligne("a-app"), [_DECLAREE_A]) == []


def test_orphelines_un_seul_conteneur_sur_deux_suffit_a_ne_pas_l_etre():
    """Application à moitié retirée : c'est le pire moment pour cesser de la
    sauvegarder — il reste des données, et plus pour longtemps."""
    assert cs.sources_orphelines(_ligne("b-db"), [_DECLAREE_B]) == []


def test_orphelines_les_deux_conteneurs_disparus():
    orphelines = cs.sources_orphelines(_ligne("dockge"), [_DECLAREE_B])
    assert [s.id for s in orphelines] == ["b"]


def test_orphelines_source_sans_conteneur_jamais_orpheline():
    """La source « configuration » (brique 30) archive des chemins de l'hôte :
    aucun conteneur à comparer, donc aucun verdict possible — et surtout pas
    « orpheline », qui la ferait proposer au retrait à chaque scan."""
    config = SourceSauvegarde(
        id="configuration", libelle="Configuration du serveur",
        archive_hote=ArchiveHoteSpec(chemins=["/etc/fstab"], exclusions=[]),
    )
    assert cs.sources_orphelines("", [config]) == []


def test_orphelines_nommage_compose_par_defaut_reconnu():
    """Même repli que `calculer_couverture` : sans lui, toute source déclarée
    avec le nom de convention passerait pour orpheline."""
    declaree = SourceSauvegarde(
        id="v", libelle="Vaultwarden", archive=ArchiveSpec(conteneur="vaultwarden"),
    )
    sortie = _ligne("vaultwarden-vaultwarden-1")
    assert cs.sources_orphelines(sortie, [declaree]) == []


def test_orphelines_ne_depend_pas_des_recettes_connues():
    """Une source déclarée à la main, qu'aucune recette du catalogue ne
    connaît, est jugée elle aussi — c'est toute la différence avec
    `calculer_couverture`, qui ne boucle que sur `specs_connues()`."""
    maison = SourceSauvegarde(
        id="ma-stack-perso", libelle="Ma stack perso",
        archive=ArchiveSpec(conteneur="truc-a-moi"),
    )
    assert [s.id for s in cs.sources_orphelines("", [maison])] == ["ma-stack-perso"]


def test_orphelines_plusieurs_sources_melangees():
    presente = SourceSauvegarde(
        id="p", libelle="Présente", archive=ArchiveSpec(conteneur="p-app"),
    )
    sortie = "\n".join([_ligne("p-app"), _ligne("dockge")])
    orphelines = cs.sources_orphelines(sortie, [presente, _DECLAREE_A, _DECLAREE_B])
    assert [s.id for s in orphelines] == ["a", "b"]


def test_orphelines_registre_vide():
    assert cs.sources_orphelines(_ligne("dockge"), []) == []


# ------------------------------------- conteneurs_requis : les six composantes
def test_conteneurs_requis_couvre_mongo_redis_influx():
    """Brique 65 : ces trois composantes (54/55) manquaient à l'appel. Sans
    elles, une source déclarée sur un dump Mongo/Redis/Influx aurait une liste
    vide — et serait donc traitée comme la source « configuration », c'est-à-dire
    jamais orpheline, même son conteneur disparu."""
    spec = SourceSauvegarde(
        id="x", libelle="X",
        base_mongo=BaseMongoSpec(conteneur="x-mongo"),
        base_redis=BaseRedisSpec(conteneur="x-redis"),
        base_influx=BaseInfluxSpec(conteneur="x-influx"),
    )
    assert cs.conteneurs_requis(spec) == ["x-mongo", "x-redis", "x-influx"]
    assert [s.id for s in cs.sources_orphelines("", [spec])] == ["x"]
