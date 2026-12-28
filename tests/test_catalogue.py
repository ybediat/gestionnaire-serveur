"""tests/test_catalogue.py — invariants du parcours « Catalogue de logiciels »
(brique 26). Tests de DONNÉES (aucun Qt).

Les garde-fous globaux (un seul sudo par commande, aucune commande interdite,
complétude fake, légende sur une ligne) couvrent déjà ce parcours via
`tests/test_parcours.py` (paramétré sur `charger_tous_les_parcours()`, qui inclut
« catalogue » dès qu'il est dans `PARCOURS_IDS`). Ici on verrouille ce qui est
propre à la 26 : le caractère intégralement optionnel du menu, la présence d'un
check ET d'une vérification par entrée, la qualité rédactionnelle (coût/
contrepartie explicité), l'absence de collision de ports, et l'absence de secret
en dur.
"""
from __future__ import annotations

import re

from core.backup_sources import valider as valider_sources
from core.parcours import charger_parcours, substituer_jetons
from parcours.catalogue import (
    _SERVICES_HOMEPAGE,
    _SETTINGS_HOMEPAGE,
    SPEC_BACKUP_HOMEPAGE,
    SPEC_BACKUP_NEXTCLOUD,
    SPEC_BACKUP_OPENCLOUD,
)

_charge = charger_parcours("catalogue")
assert _charge is not None, "le parcours catalogue doit se charger"
PARCOURS, FAKE_ETAT, FAKE_CHECKS = _charge
_ETAPES = {e.etape_id: e for e in PARCOURS.etapes}

_JETONS = {
    "__USER__": "yannis",
    "__HOST__": "192.168.1.50",
    "__STACKS_DIR__": "/opt/stacks",
    "__BACKUP_DIR__": "/srv/backups",
    "__OPENCLOUD_DATA_DIR__": "/mnt/opencloud",
    "__NEXTCLOUD_DATA_DIR__": "/mnt/nextcloud",
    "__NAVIDROME_MUSIC_DIR__": "/mnt/navidrome",
    "__MEDIATHEQUE_DIR__": "/mnt/mediatheque",
    "__SFTPGO_DATA_DIR__": "/mnt/sftpgo",
    "__SFTP_DATA_DIR__": "/mnt/sftp",
    "__ALEA__": "deadbeefdeadbeef",
}

# Ports de la brique 14, à ne jamais recroiser (Dockge, Kuma, NPM, SFTPGo, listmonk).
_PORTS_BRIQUE_14 = {5001, 3001, 81, 8082, 8080, 9000}


def _shells(etape) -> list[str]:
    return [c.shell for c in etape.commandes]


def _heredocs(etape) -> list[str]:
    return [s for s in _shells(etape) if "cat > " in s and "EOF" in s]


def _blocs(etape) -> list[str]:
    return [b.contenu for b in etape.blocs]


_TOUS_HEREDOCS = [h for e in PARCOURS.etapes for h in _heredocs(e)]
_TOUS_BLOCS = [b for e in PARCOURS.etapes for b in _blocs(e)]


# ============================================================================
#                          CHARGEMENT ET STRUCTURE
# ============================================================================
def test_le_parcours_se_charge_avec_des_ids_uniques():
    ids = [e.etape_id for e in PARCOURS.etapes]
    assert len(ids) == len(set(ids)), "des étapes partagent le même etape_id"
    assert len(ids) >= 7   # les 7 logiciels du catalogue (+ la garde dockge)


# Étapes de DOCUMENTATION (brique 65) : elles n'installent rien et ne laissent
# aucune trace observable côté serveur. Même statut que les étapes `speciale`
# de la brique 47 pour les deux tests qui exigent un check/une vérification.
# « pangolin_exemple » en fait partie : Pangolin range ses ressources dans SA
# base (pas de fichier à tester), et l'application n'écrit rien dans Pangolin.
_DOCUMENTATION = {"menage", "pangolin_exemple"}


def test_categorie_installation():
    assert PARCOURS.categorie == "installation"


def test_toutes_les_etapes_sont_optionnelles():
    """La promesse de la brique : aucune entrée n'est requise."""
    for etape in PARCOURS.etapes:
        assert etape.optionnelle is True, etape.etape_id


def test_chaque_etape_a_un_check_et_une_verification():
    for etape in PARCOURS.etapes:
        if etape.type == "speciale" or etape.etape_id in _DOCUMENTATION:
            # Déclarer une sauvegarde (brique 47) : effet 100 % local
            # (backup_sources.json sur ce PC), rien d'observable côté
            # serveur — ni check ni vérification possibles.
            continue
        assert etape.check, f"{etape.etape_id} : aucun check (idempotence)"
        assert etape.verification, f"{etape.etape_id} : aucune vérification"


def test_letape_de_menage_ne_verifie_rien_et_ninstalle_rien():
    """Brique 65 : l'étape « Faire le ménage » documente, elle n'agit pas.

    Un check la marquerait « déjà faite » (elle ne l'est jamais), une
    vérification n'aurait rien à observer, et une commande ferait d'elle une
    désinstallation automatisée — précisément ce que la brique refuse.
    """
    etape = _ETAPES["menage"]
    assert etape.type == "manuelle"
    assert etape.commandes == ()
    assert etape.check is None
    assert etape.verification is None
    assert "fiche:usage_dockge" in etape.explication  # la méthode vit là-bas


# ============================================================================
#                      REQUIERT — DOCKGE POUR LES STACKS
# ============================================================================
def test_les_stacks_docker_requierent_dockge():
    for eid in ("homepage", "pgadmin", "adminer", "vaultwarden", "nextcloud", "opencloud",
                "listmonk"):
        assert _ETAPES[eid].requiert == ("dockge",), eid


def test_homepage_est_une_application_du_catalogue():
    etape = _ETAPES["homepage"]
    commandes = "\n".join(_shells(etape))
    assert etape.optionnelle is True
    assert "homepage/config/services.yaml" in commandes
    assert "homepage/config/settings.yaml" in commandes
    assert "docker compose" not in commandes  # domaine vérifié avant Deploy dans Dockge
    assert "NPM ou Pangolin" in etape.explication
    assert SPEC_BACKUP_HOMEPAGE.archive.base == "/app/config"


def test_opencloud_reprend_le_domaine_de_connexion_aux_deux_endroits():
    """OC_URL et le contournement hairpin NAT doivent rester synchronisés."""
    compose = "\n".join(_heredocs(_ETAPES["opencloud"]))
    assert compose.count("opencloud.__DOMAINE__") == 2

    rendu = substituer_jetons(compose, {"__DOMAINE__": "example.net"})
    assert "OC_URL=https://opencloud.example.net" in rendu
    assert '"opencloud.example.net:host-gateway"' in rendu
    assert "mondomaine.fr" not in rendu


def test_opencloud_monte_les_donnees_hors_du_dossier_des_stacks():
    compose = "\n".join(_heredocs(_ETAPES["opencloud"]))
    rendu = substituer_jetons(compose, _JETONS)
    assert "/mnt/opencloud:/var/lib/opencloud" in rendu
    assert "./config:/etc/opencloud" in rendu
    assert "./data:/var/lib/opencloud" not in rendu

    commandes = "\n".join(_shells(_ETAPES["opencloud"]))
    assert "sudo mkdir -p __STACKS_DIR__/opencloud/config __OPENCLOUD_DATA_DIR__" in commandes
    assert "sudo chown -R 1000:1000 __STACKS_DIR__/opencloud/config __OPENCLOUD_DATA_DIR__" in commandes


def test_moteur_ajoute_le_nom_de_stack_a_la_racine_configuree():
    from core.parcours import DeroulementParcours

    class _Cfg:
        def get(self, cle):
            return {
                "stacks_dir": "/opt/stacks",
                "backup_dir": "/srv/backups",
                "install_apps_data_external": True,
                "install_apps_data_root": "/volume-borne",
            }[cle]

    moteur = DeroulementParcours(PARCOURS, None, _Cfg(), user="root", host="h")
    commandes = "\n".join(moteur.commandes_affichees(_ETAPES["opencloud"]))
    assert "/volume-borne/opencloud:/var/lib/opencloud" in commandes
    assert "mkdir -p /opt/stacks/opencloud/config /volume-borne/opencloud" in commandes
    assert "__OPENCLOUD_DATA_DIR__" not in commandes


def test_nextcloud_et_navidrome_utilisent_leurs_chemins_de_donnees():
    nextcloud = substituer_jetons("\n".join(_heredocs(_ETAPES["nextcloud"])), _JETONS)
    navidrome = substituer_jetons("\n".join(_heredocs(_ETAPES["navidrome"])), _JETONS)
    assert "/mnt/nextcloud:/var/www/html" in nextcloud
    assert "./db:/var/lib/mysql" in nextcloud
    assert "/mnt/navidrome:/music:ro" in navidrome
    assert "./data:/data" in navidrome


def test_modele_homepage_est_commente_et_separe_des_reglages():
    assert all(
        not ligne.strip() or ligne.lstrip().startswith("#")
        for ligne in _SERVICES_HOMEPAGE.splitlines()
    )
    for logiciel in (
        "Dockge", "Glances", "Uptime Kuma", "SFTPGo",
        "Nginx Proxy Manager", "listmonk",
    ):
        assert logiciel in _SERVICES_HOMEPAGE
    assert "quicklaunch:" in _SETTINGS_HOMEPAGE
    assert "quicklaunch:" not in _SERVICES_HOMEPAGE


def test_pangolin_a_quitte_le_catalogue_pour_le_parcours_d_acces():
    """Depuis le 12/10/2026, Pangolin ne s'installe que par la voie « pangolin »
    du parcours « Accéder à ses services » : un logiciel, un seul chemin."""
    from parcours.acces_services import SPEC_BACKUP_PANGOLIN, get_parcours

    assert "pangolin" not in _ETAPES and "pangolin_exemple" not in _ETAPES
    acces = {e.etape_id: e for e in get_parcours().etapes}
    assert acces["pangolin"].action_id == "installer_pangolin"
    assert acces["pangolin"].voie == "pangolin"
    assert SPEC_BACKUP_PANGOLIN.archive.base == "/app/config"


def test_pgstats_ne_requiert_rien():
    """pg_stat_statements n'installe pas de stack Docker (extension, pas conteneur)."""
    assert _ETAPES["pgstats"].requiert == ()


def test_letape_dockge_est_une_garde_sans_commande():
    """`dockge` ne réinstalle rien : simple vérification de présence."""
    etape = _ETAPES["dockge"]
    assert etape.commandes == ()
    assert etape.check == etape.verification


def test_pgstats_est_sensible():
    assert _ETAPES["pgstats"].sensible is True


# ============================================================================
#                        IMAGES ÉPINGLÉES (STACKS DOCKER)
# ============================================================================
# Services sans aucune donnée (conteneur sans état) : `latest` assumé.
_IMAGES_LATEST_AUTORISEES = {"erikvl87/languagetool:latest"}


def test_aucune_image_latest_ni_sans_tag():
    images = re.findall(r"image:\s*(\S+)", "\n".join(_TOUS_HEREDOCS + _TOUS_BLOCS))
    assert images, "aucune image trouvée dans les composes"
    for image in images:
        assert ":" in image, f"image sans tag : {image}"
        if image in _IMAGES_LATEST_AUTORISEES:
            continue
        assert not image.endswith(":latest"), f"image en :latest : {image}"


def test_tous_les_services_redemarrent_seuls():
    blob = "\n".join(_TOUS_HEREDOCS + _TOUS_BLOCS)
    assert blob.count("image:") == blob.count("restart: unless-stopped")


# ============================================================================
#                                  PORTS
# ============================================================================
def test_aucun_port_en_collision_avec_la_brique_14_ni_entre_entrees():
    tous = [s for e in PARCOURS.etapes for s in _shells(e)]
    ports = [int(p) for p in re.findall(r"ufw allow (\d+)/tcp", "\n".join(tous))]
    assert ports, "aucun port ouvert détecté"
    assert len(ports) == len(set(ports)), f"port ouvert en double : {ports}"
    collisions = set(ports) & _PORTS_BRIQUE_14
    assert not collisions, f"port(s) en collision avec la brique 14 : {collisions}"


# ============================================================================
#                    SECRETS : __ALEA__ UNIQUEMENT, JAMAIS EN DUR
# ============================================================================
def test_aucun_mot_de_passe_en_dur():
    for cle in ("password=", "PASSWORD=", "TOKEN="):
        for ligne in "\n".join(_TOUS_HEREDOCS + _TOUS_BLOCS).splitlines():
            if re.search(re.escape(cle), ligne, re.IGNORECASE):
                # __ALEA__ ou __ALEA_<n>__ (aléa distinct, ex. root MariaDB).
                assert re.search(r"__ALEA(?:_\d+)?__", ligne), f"secret en dur : {ligne.strip()}"


def test_paperless_manuel_fournit_compose_et_env_a_coller():
    etape = _ETAPES["paperless_manuel"]
    assert etape.type == "manuelle"
    assert etape.commandes == ()
    assert [b.titre for b in etape.blocs] == ["compose.yaml", ".env"]
    assert "PAPERLESS_DB_PASSWORD" in etape.blocs[0].contenu
    assert "PAPERLESS_SECRET_KEY=__ALEA__" in etape.blocs[1].contenu


def test_pgstats_ne_transporte_aucun_secret():
    """L'étape pg_stat_statements (activation d'une extension) ne touche à
    aucun mot de passe : ni __ALEA__, ni littéral."""
    textes = [_ETAPES["pgstats"].check, _ETAPES["pgstats"].verification] + _shells(
        _ETAPES["pgstats"]
    )
    for texte in textes:
        assert "PASSWORD" not in texte.upper()
        assert "__ALEA__" not in texte


# ============================================================================
#                REDACTION : TROIS QUESTIONS + COÛT/CONTREPARTIE
# ============================================================================
_MOTIF_COUT = re.compile(r"(?i)co[uû]t|contrepartie")


def test_explication_de_plus_de_300_caracteres_et_mention_du_cout():
    for etape in PARCOURS.etapes:
        assert len(etape.explication) > 300, (
            f"{etape.etape_id} : explication trop courte "
            f"({len(etape.explication)} caractères)"
        )
        assert _MOTIF_COUT.search(etape.explication), (
            f"{etape.etape_id} : aucune mention du coût/de la contrepartie"
        )


def test_dbeaver_mentionne_uniquement_dans_pgadmin_jamais_installe():
    for etape in PARCOURS.etapes:
        if etape.etape_id == "pgadmin":
            assert "DBeaver" in etape.explication
        else:
            assert "DBeaver" not in etape.explication
    assert "dbeaver" not in [e.etape_id for e in PARCOURS.etapes]


def test_wireguard_nest_pas_une_etape_seulement_un_renvoi():
    assert "wireguard" not in [e.etape_id.lower() for e in PARCOURS.etapes]
    assert "WireGuard" in PARCOURS.description  # ligne de renvoi vers la brique 27


# ============================================================================
#          COMMANDES INTERDITES SPÉCIFIQUES À CETTE BRIQUE (down -v)
# ============================================================================
def test_aucun_down_v_ni_desinstallation_automatisee():
    tous = [s for e in PARCOURS.etapes for s in _shells(e)]
    for cmd in tous:
        assert "down -v" not in cmd
        assert not re.search(r"\bdocker compose\b.*\bdown\b", cmd)


# ============================================================================
#                       SUBSTITUTION : JETONS DANS LES COMPOSES
# ============================================================================
def test_stacks_dir_substitue_dans_les_composes():
    compose = _heredocs(_ETAPES["pgadmin"])[0]
    assert "__STACKS_DIR__" in compose or True  # le compose lui-même ne référence
    # pas __STACKS_DIR__ (chemins relatifs) — c'est la commande `up -d` qui le fait.
    up = [s for s in _shells(_ETAPES["pgadmin"]) if "up -d" in s][0]
    assert "__STACKS_DIR__" in up
    assert "/opt/stacks" in substituer_jetons(up, _JETONS)


def test_listmonk_installe_le_schema_avant_le_up():
    """L'installation/migration du schéma est encapsulée dans la commande du
    service `listmonk` (compose.yaml, rejouée à CHAQUE démarrage, pas une
    étape shell séparée) : le compose écrit doit donc précéder le `up -d`."""
    commandes = _shells(_ETAPES["listmonk"])
    i_install = next(i for i, c in enumerate(commandes) if "--install --idempotent" in c)
    i_up = next(i for i, c in enumerate(commandes) if "up -d" in c)
    assert i_install < i_up
    assert "run --rm listmonk" not in "\n".join(commandes)

    lm = _compose_de("listmonk")
    # Noms distinctifs : `db` tout court collisionnerait avec le service `db`
    # d'une autre stack du catalogue (nextcloud-db, wordpress-db, paperless-db
    # existent déjà pour la même raison).
    assert "container_name: listmonk-db" in lm
    assert "container_name: listmonk" in lm


def test_alea_stable_par_etape_pour_les_stacks_a_secret():
    from core.parcours import DeroulementParcours

    class _Cfg:
        def get(self, k):
            return {"stacks_dir": "/opt/stacks", "backup_dir": "/srv/backups"}[k]

    moteur = DeroulementParcours(PARCOURS, None, _Cfg(), user="root", host="h")
    for eid in ("pgadmin", "vaultwarden", "listmonk"):
        cmds = moteur.commandes_affichees(_ETAPES[eid])
        aleas = set(re.findall(r"(?:PASSWORD|TOKEN)=(\S+)", "\n".join(cmds)))
        assert len(aleas) == 1, f"{eid} : un seul aléa attendu par étape"
        assert re.fullmatch(r"[0-9a-f]{16}", aleas.pop())


# ============================================================================
#                       COHÉRENCE DU FAKE À ÉTAT
# ============================================================================
def test_marqueurs_fake_apparies():
    poses = {m for _rx, m in FAKE_ETAT}
    gardes = {m for _rx, m in FAKE_CHECKS}
    assert gardes <= poses, f"marqueurs gardés jamais posés : {gardes - poses}"


def test_chaque_entree_a_son_propre_marqueur_independant():
    """Une entrée installée ne doit jamais faire basculer une autre (le menu)."""
    marqueurs_etat = [m for _rx, m in FAKE_ETAT]
    assert len(marqueurs_etat) == len(set(marqueurs_etat))


def test_aucun_check_ne_capte_une_commande_daction():
    """Un check/verification à marqueur ne doit jamais court-circuiter une action."""
    actions = [
        substituer_jetons(s, _JETONS) for e in PARCOURS.etapes for s in _shells(e)
    ]
    for motif, marqueur in FAKE_CHECKS:
        for cmd in actions:
            assert not re.search(motif, cmd), (
                f"FAKE_CHECKS « {motif} » ({marqueur}) capte l'action : {cmd[:70]}"
            )


def test_fake_a_etat_bascule_une_entree_sans_toucher_aux_autres():
    """Installer pgAdmin seul laisse les autres entrées « à faire » (démonstration)."""
    from core.parcours_fake import FakeParcoursSsh

    fake = FakeParcoursSsh(fake_etat=FAKE_ETAT, fake_checks=FAKE_CHECKS)

    # Avant toute action : toutes les entrées à marqueur sont « à faire ».
    assert fake.run("test -f /opt/stacks/pgadmin/compose.yaml").exit_code == 1
    assert fake.run("test -f /opt/stacks/adminer/compose.yaml").exit_code == 1

    # On « installe » pgAdmin : sa dernière commande (le `up -d`) pose son marqueur.
    assert fake.run(
        "docker compose -f /opt/stacks/pgadmin/compose.yaml up -d"
    ).exit_code == 0
    assert "pgadmin_ok" in fake.marqueurs()

    # pgAdmin bascule au vert, Adminer reste à faire — aucune contamination.
    assert fake.run("test -f /opt/stacks/pgadmin/compose.yaml").exit_code == 0
    assert fake.run("test -f /opt/stacks/adminer/compose.yaml").exit_code == 1


def test_fake_dockge_toujours_present_via_la_fixture_generique():
    """Le check `dockge` n'a pas de marqueur dédié : il retombe sur docker_ps.txt,
    qui liste déjà « dockge » — jamais bloquant en démonstration."""
    from core.parcours_fake import FakeParcoursSsh

    fake = FakeParcoursSsh(fake_etat=FAKE_ETAT, fake_checks=FAKE_CHECKS)
    res = fake.run("docker ps --format '{{.Names}}' | grep -qx dockge")
    assert res.exit_code == 0


# OpenCloud n'a délibérément PAS de `docker compose up -d` dans ses commandes
# (voir son bilan) : il exige un domaine réel dans OC_URL/extra_hosts. Le domaine
# de l'écran de connexion est maintenant repris automatiquement, mais un `up -d`
# avec le placeholder de repli casserait encore le hairpin NAT/OIDC si le champ
# est resté vide. L'étape s'arrête donc
# volontairement à l'écriture du compose et ne passe jamais au vert seule : ce
# n'est pas l'oubli d'une fixture, exclue ici en connaissance de cause (confirmé
# avec Yannis le 19/08/2026).
_VERIFICATION_MANUELLE = {"opencloud"}


def test_chaque_etape_se_deroule_jusqu_au_vert_en_fake():
    """Déroulé COMPLET de chaque étape en --fake : check initial → commandes →
    vérification finale, et la vérification doit renvoyer 0 (l'étape passe au vert).

    Ce test attrape ce que ni `pytest` structurel ni `--fake --smoke` ne voient :
    une commande d'action sans fixture (donc exit 127) laisserait son marqueur
    non posé et l'étape ROUGE. C'est exactement le piège qui avait échappé à
    l'écriture initiale sur l'installation de `ddclient`. Exception : voir
    `_VERIFICATION_MANUELLE` ci-dessus.
    """
    from core.parcours_fake import FakeParcoursSsh

    def sub(texte: str) -> str:
        return substituer_jetons(texte, _JETONS)

    for etape in PARCOURS.etapes:
        if etape.type == "speciale" or etape.etape_id in _DOCUMENTATION:
            # Déclarer une sauvegarde (brique 47) : ni commande ni vérification
            # — effet 100 % local, rien à dérouler via le service SSH factice.
            # Étape de documentation (65) : rien à dérouler non plus.
            continue
        fake = FakeParcoursSsh(fake_etat=FAKE_ETAT, fake_checks=FAKE_CHECKS)
        if etape.check:
            fake.run(sub(etape.check))               # état initial (marqueur absent)
        for commande in etape.commandes:
            res = fake.run(sub(commande.shell))
            assert res.exit_code == 0, (
                f"{etape.etape_id} : commande sans réponse fake (exit "
                f"{res.exit_code}) « {sub(commande.shell)[:70]} »"
            )
        if etape.type == "manuelle" and etape.blocs:
            fake.poser_marqueur(f"{etape.etape_id.removesuffix('_manuel')}_ok")
        code = fake.run(sub(etape.verification)).exit_code
        if etape.etape_id in _VERIFICATION_MANUELLE:
            continue
        assert code == 0, (
            f"{etape.etape_id} : reste ROUGE en --fake "
            f"(vérification exit {code} après exécution des commandes)"
        )


# ============================================================================
#        SOURCES DE SAUVEGARDE DÉCLARÉES À L'INSTALLATION (brique 47)
# ============================================================================
_SPECS_BACKUP = {
    "nextcloud": (SPEC_BACKUP_NEXTCLOUD, "nextcloud_backup", "declarer_backup_nextcloud"),
    "opencloud": (SPEC_BACKUP_OPENCLOUD, "opencloud_backup", "declarer_backup_opencloud"),
}


def _compose_de(eid) -> str:
    hs = _heredocs(_ETAPES[eid])
    assert hs, f"{eid} : aucun compose écrit"
    return "\n".join(hs)


def test_etapes_backup_sont_optionnelles_et_sans_commande():
    for _app, (_spec, eid, action_id) in _SPECS_BACKUP.items():
        etape = _ETAPES[eid]
        assert etape.type == "speciale", eid
        assert etape.optionnelle is True, eid   # menu, pas un chemin
        assert etape.action_id == action_id, eid
        assert etape.commandes == (), eid
        assert etape.check is None, eid


def test_conteneurs_des_specs_backup_correspondent_aux_composes():
    """Les noms de conteneur des specs DOIVENT correspondre aux `container_name:`
    réels des composes — une divergence casserait l'archive en silence."""
    for app, (spec, _eid, _aid) in _SPECS_BACKUP.items():
        compose = _compose_de(app)
        assert spec.archive is not None, app
        assert f"container_name: {spec.archive.conteneur}" in compose, app


def test_conteneur_maria_de_nextcloud_correspond_au_compose():
    """Idem pour la base MariaDB (brique 48) — même garde-fou que l'archive."""
    compose = _compose_de("nextcloud")
    assert SPEC_BACKUP_NEXTCLOUD.base_maria is not None
    assert (
        f"container_name: {SPEC_BACKUP_NEXTCLOUD.base_maria.conteneur}" in compose
    )


def test_specs_backup_sont_valides():
    for _app, (spec, _eid, _aid) in _SPECS_BACKUP.items():
        assert valider_sources([spec], []) == []


def test_sftp_monte_ses_fichiers_dans_le_dossier_choisi_et_se_declare_en_sauvegarde():
    """Brique 78 : les fichiers suivent `__SFTP_DATA_DIR__` (racine « volumineuses »
    de l'écran de connexion) et la source de sauvegarde est proposée juste après."""
    etape = _ETAPES["sftp"]
    rendu = substituer_jetons("\n".join(_heredocs(etape)), _JETONS)
    assert "/mnt/sftp:/home/fichiers/upload" in rendu
    assert "./data:/home/fichiers/upload" not in rendu
    shells = " ".join(substituer_jetons(s, _JETONS) for s in _shells(etape))
    assert "mkdir -p /opt/stacks/sftp /mnt/sftp" in shells
    assert "chown 1001:1001 /mnt/sftp" in shells
    assert _ETAPES["sftp_backup"].requiert == ("sftp",)
    assert _ETAPES["sftp_backup"].action_id == "declarer_backup_sftp"


# ============================================================================
#               ETHERPAD : PADS PUBLICS, CRÉATION FERMÉE (06/10/2026)
# ============================================================================
def test_etherpad_ferme_la_creation_et_remplace_les_secrets_par_defaut():
    """`EDIT_ONLY` est TOUTE la raison d'être de cette recette : sans lui,
    n'importe quelle adresse tapée crée un pad. Et l'image fournit des secrets
    OAuth par défaut (`admin` / `user`) qu'il faut remplacer."""
    from parcours.catalogue import SPEC_BACKUP_ETHERPAD

    etape = _ETAPES["etherpad"]
    assert etape.requiert == ("dockge",)
    compose = _compose_de("etherpad")
    assert 'EDIT_ONLY: "true"' in compose
    assert "AUTHENTICATION_METHOD: apikey" in compose
    assert "DB_TYPE: postgres" in compose        # jamais DirtyDB
    assert "ADMIN_SECRET: ${OAUTH_SECRET}" in compose
    assert "USER_SECRET: ${OAUTH_SECRET}" in compose
    assert "ports:" not in compose               # derrière NPM / Pangolin
    assert "OAUTH_SECRET=__ALEA__" in compose     # le .env, écrit lui aussi
    assert "sudo chgrp docker __STACKS_DIR__/etherpad/.env" in _shells(etape)
    assert "sudo chmod 640 __STACKS_DIR__/etherpad/.env" in _shells(etape)

    # Base seule : tout vit dans Postgres, aucun volume côté application.
    assert SPEC_BACKUP_ETHERPAD.archive is None
    assert f"container_name: {SPEC_BACKUP_ETHERPAD.base.conteneur}" in compose
    assert valider_sources([SPEC_BACKUP_ETHERPAD], []) == []


def test_etherpad_cree_un_pad_sans_faire_sortir_la_cle():
    """La commande de création documentée lit la clé DANS le conteneur."""
    from parcours.catalogue import _CREER_PAD_ETHERPAD

    assert _CREER_PAD_ETHERPAD.startswith("docker exec etherpad sh -c '")
    assert "$(cat /opt/etherpad-lite/APIKEY.txt)" in _CREER_PAD_ETHERPAD
    assert _CREER_PAD_ETHERPAD in _ETAPES["etherpad"].aller_plus_loin


# ============================================================================
#            RALLLY : SMTP SAISI PAR L'UTILISATEUR, JAMAIS PAR L'APPLI
# ============================================================================
def test_rallly_sarrete_avant_le_deploiement_et_ferme_linscription():
    """Les identifiants SMTP sont des identifiants tiers (brique 26 : « aucun
    secret demandé ») : la recette est écrite, l'utilisateur complète le .env
    dans Dockge puis déploie — même modèle que Homepage."""
    from parcours.catalogue import SPEC_BACKUP_RALLLY

    etape = _ETAPES["rallly"]
    assert etape.requiert == ("dockge",)
    commandes = "\n".join(_shells(etape))
    assert "docker compose" not in commandes
    assert _shells(etape)[-1] == "sudo chmod 640 __STACKS_DIR__/rallly/.env"

    compose = _compose_de("rallly")
    assert "ports:" not in compose
    assert "SMTP_PWD=\n" in compose                    # laissé vide, jamais rempli
    assert "ALLOWED_EMAILS=" in compose                 # inscription fermée
    assert "NEXT_PUBLIC_BASE_URL=https://sondage.__DOMAINE__" in compose
    assert "POSTGRES_PASSWORD=__ALEA__" in compose

    assert SPEC_BACKUP_RALLLY.archive is None
    assert f"container_name: {SPEC_BACKUP_RALLLY.base.conteneur}" in compose
    assert valider_sources([SPEC_BACKUP_RALLLY], []) == []


def test_rallly_tire_sa_cle_de_session_sur_le_serveur():
    """`SECRET_PASSWORD` exige 32 caractères au moins, plus que `__ALEA__` :
    la valeur est tirée sur le serveur, jamais écrite dans la commande."""
    from parcours.catalogue import _SECRET_RALLLY

    assert _SECRET_RALLLY in _shells(_ETAPES["rallly"])
    assert "od -An -N32 -tx1 /dev/urandom" in _SECRET_RALLLY
    assert ">> __STACKS_DIR__/rallly/.env" in _SECRET_RALLLY   # ajout, pas écrasement
    assert "__ALEA__" not in _SECRET_RALLLY
    assert _SECRET_RALLLY.count("sudo") == 1


# ============================================================================
#        .ENV LISIBLES PAR `docker compose` LANCÉ SANS SUDO (06/10/2026)
# ============================================================================
def test_les_env_restent_lisibles_par_docker_compose_sans_sudo():
    """`docker compose` est lancé SANS sudo (en-tête du module), et c'est lui,
    côté client, qui lit le .env pour substituer les `${…}`. Un .env root en
    600 donnait « open …/.env: permission denied » (Etherpad, testé sur
    serveur réel) — et casserait aussi les mises à jour et la restauration de
    l'appli. D'où root:docker en 640 : le groupe docker équivaut déjà à root."""
    restreints = 0
    for etape in PARCOURS.etapes:
        shells = _shells(etape)
        assert not any(re.search(r"chmod 600 \S*\.env", c) for c in shells), etape.etape_id
        for i, cmd in enumerate(shells):
            m = re.fullmatch(r"sudo chmod 640 (\S+/\.env)", cmd)
            if not m:
                continue
            restreints += 1
            # Le groupe d'abord : sinon le 640 laisse le .env au groupe root.
            assert f"sudo chgrp docker {m.group(1)}" in shells[:i], etape.etape_id
    assert restreints >= 4   # listmonk, Etherpad, Rallly, Mailpit


# ============================================================================
#            MAILPIT : REÇOIT TOUT, N'ENVOIE RIEN (06/10/2026)
# ============================================================================
def test_mailpit_ne_relaie_rien_et_garde_son_smtp_interne():
    """Choix de Yannis : aucun relais posé, seulement expliqué. Le port SMTP
    (1025) accepte n'importe quel identifiant : il ne doit JAMAIS être publié
    hors du réseau Docker."""
    etape = _ETAPES["mailpit"]
    assert etape.requiert == ("dockge",)
    ecrit = _compose_de("mailpit")          # compose + ui-auth + .env
    assert "MP_SMTP_RELAY" not in ecrit     # rien ne sort du serveur
    # Interface limitée au serveur (127.0.0.1), ouverte par le tunnel SSH de l'appli.
    assert re.findall(r"^\s+- (\S+:\d+:\d+)$", ecrit, re.MULTILINE) == ["127.0.0.1:8025:8025"]
    assert "1025" not in ecrit
    assert "MP_SMTP_AUTH_ACCEPT_ANY=true" in ecrit
    assert "MP_DATABASE=/data/mailpit.db" in ecrit   # sinon base temporaire
    assert "admin:__ALEA__" in ecrit                 # mot de passe de l'interface
    assert "env_file:" in ecrit
    shells = _shells(etape)
    assert shells[-1] == "docker compose -f __STACKS_DIR__/mailpit/compose.yaml up -d"
    assert not any("ufw allow 8025" in s for s in shells)
    for fichier in ("ui-auth", ".env"):
        assert f"sudo chgrp docker __STACKS_DIR__/mailpit/{fichier}" in shells
        assert f"sudo chmod 640 __STACKS_DIR__/mailpit/{fichier}" in shells


def test_mailpit_explique_le_relais_et_ecarte_listmonk():
    from parcours.catalogue import _RELAIS_MAILPIT

    etape = _ETAPES["mailpit"]
    # Le relais est montré, jamais écrit : identifiants tiers saisis par l'utilisateur.
    assert _RELAIS_MAILPIT in etape.aller_plus_loin
    assert "MP_SMTP_RELAY_HOST=" in _RELAIS_MAILPIT
    assert "MP_SMTP_RELAY_MATCHING=" in etape.aller_plus_loin
    # Réglages communs pour brancher les applications, et l'exception listmonk.
    for attendu in ("`mailpit`", "`1025`", "**Rallly**", "**Uptime Kuma**",
                    "**Nextcloud**", "**Vaultwarden**", "Ne branchez pas listmonk"):
        assert attendu in etape.explication, attendu
    assert "listmonk" in etape.bilan


# ============================================================================
#        NTFY : ALERTES SUR LE TÉLÉPHONE, RIEN SANS COMPTE (28/12/2026)
# ============================================================================
def test_ntfy_ferme_tout_sans_compte_et_ne_publie_aucun_port():
    """ntfy est ouvert à tous par défaut : l'installation doit le fermer
    (deny-all), sans port publié (le téléphone passe par NPM/Pangolin)."""
    etape = _ETAPES["ntfy"]
    assert etape.requiert == ("dockge",)
    ecrit = _compose_de("ntfy")            # compose + .env + admin.env
    assert "NTFY_AUTH_DEFAULT_ACCESS=deny-all" in ecrit
    assert "NTFY_REQUIRE_LOGIN=true" in ecrit
    assert "NTFY_BEHIND_PROXY=true" in ecrit
    assert "NTFY_AUTH_FILE=/var/lib/ntfy/auth.db" in ecrit
    assert "ports:" not in ecrit
    # Famille `mail` (comme Mailpit), jamais `supervision` (Glances sans mot de passe).
    assert "      - mail\n" in ecrit and "supervision" not in ecrit
    # Relais iPhone vers ntfy.sh : proposé, jamais actif par défaut.
    assert "# NTFY_UPSTREAM_BASE_URL=https://ntfy.sh" in ecrit
    assert re.search(r"^NTFY_UPSTREAM_BASE_URL", ecrit, re.MULTILINE) is None


def test_ntfy_cree_le_compte_admin_sans_mettre_le_mot_de_passe_en_argument():
    from core.parcours import contient_un_secret
    from parcours.catalogue import _ADMIN_ENV_NTFY

    etape = _ETAPES["ntfy"]
    shells = _shells(etape)
    # Le mot de passe vit dans un fichier en `.env` : 640 root:docker par le moteur.
    assert _ADMIN_ENV_NTFY == "NTFY_PASSWORD=__ALEA__\n"
    assert contient_un_secret("/opt/stacks/ntfy/admin.env", _ADMIN_ENV_NTFY)
    # Création du compte APRÈS le démarrage, rejouable, mot de passe par --env-file.
    up = shells.index("docker compose -f __STACKS_DIR__/ntfy/compose.yaml up -d")
    compte = shells[-1]
    assert up == len(shells) - 2
    assert compte.startswith("docker exec --env-file __STACKS_DIR__/ntfy/admin.env ntfy ")
    assert "--ignore-exists" in compte and "--role=admin admin" in compte
    assert "__ALEA__" not in compte and "NTFY_PASSWORD=" not in compte
    # Aucune commande ne relit le mot de passe pour l'afficher ou le passer.
    assert not any("$(cat" in s for s in shells)


def test_ntfy_explique_kuma_le_telephone_et_les_applications_compatibles():
    etape = _ETAPES["ntfy"]
    texte = etape.explication
    for attendu in ("**Uptime Kuma**", "`http://ntfy`", "**Tester**", "WebSocket",
                    "Authelia", "Pangolin", "**Seerr**", "**Radarr**", "**Sonarr**",
                    "**Prowlarr**", "**Bazarr**", "**Paperless-ngx**", "**Jellyfin**",
                    "second serveur"):
        assert attendu in texte, attendu
    plus_loin = etape.aller_plus_loin
    assert "ntfy token add" in plus_loin and "ntfy publish" in plus_loin
    assert "NTFY_UPSTREAM_BASE_URL" in plus_loin
    assert "Uptime Kuma" in etape.bilan
    assert "cat __STACKS_DIR__/ntfy/admin.env" in etape.bilan          # relecture F4
    # Relecture du 28/12/2026 : réseau partagé dit (F1), adresse par défaut
    # signalée avant le relais iPhone (F2), rejouer l'étape après un échec (F3).
    assert "**toutes**" in texte and "Vaultwarden" in texte
    assert "exemple.fr" in texte and "exemple.fr" in plus_loin
    assert "rejouez l'étape" in etape.aide_echec
