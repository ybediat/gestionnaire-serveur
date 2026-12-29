"""La fiche « Ce qui est programmé sur le serveur » : lue dans le vrai script."""
from __future__ import annotations

import hashlib
from dataclasses import replace
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from core import backup_sources as bs
from core import programme_serveur as ps
from core.reprise_programme import empreinte
from core.backup_storage import build_mounted_source_check_cmd
from core.pg_accounts import PgAccount
from modules import planificateur
from modules.fiche_programme import texte_fiche
from modules.planificateur import (
    MARQUEUR,
    bloc_texte,
    comparer_programme,
    generer_script,
    script_a_jour,
)

DEST = SimpleNamespace(dir="/mnt/sauvegardes", kind="disque_externe", check_cmd="")
BASE = {
    "host": "192.168.1.20",
    "nextcloud_container": "nextcloud",
    "postgres_container": "postgres",
}
COPIE = {
    **BASE,
    "backup_remote_enabled": True, "backup_remote_host": "10.0.0.2",
    "backup_remote_port": 22, "backup_remote_user": "sauveur",
    "backup_remote_dir": "/srv/recues",
    "backup_remote_key_path": "/home/admin/.backup-distant/id_backup",
}


def _sources():
    return [
        bs.SourceSauvegarde(
            id="nextcloud", libelle="Nextcloud « l'équipe »", auto=True, copie_distante=True,
            maintenance="nextcloud", retention_archive=5, retention_base=5,
            archive=bs.ArchiveSpec("nextcloud", "config data"),
            base_maria=bs.BaseMariaSpec("nextcloud-db", "root", "MARIADB_ROOT_PASSWORD"),
        ),
        bs.SourceSauvegarde(
            id="vaultwarden", libelle="Vaultwarden", auto=True,
            archive=bs.ArchiveSpec("vaultwarden", "data", "/", mode="arret"),
        ),
    ]


def test_lit_les_applications_du_script():
    p = ps.lire_script(generer_script(COPIE, DEST, _sources(), []))
    assert p.destination == "/mnt/sauvegardes"
    assert [(s.id, s.libelle) for s in p.sources] == [
        ("nextcloud", "Nextcloud « l'équipe »"), ("vaultwarden", "Vaultwarden")]
    assert p.sources[0].garder == 5
    assert ps.decrire_contenu(p.sources[0].source) == "fichiers et base de données"
    assert ps.decrire_contenu(p.sources[1].source) == "fichiers"
    assert "10.0.0.2" in p.copie_vers
    assert p.copie_de == ("nextcloud",)
    assert p.commande_copie and not p.alerte_kuma


def test_un_autre_pc_par_une_autre_adresse_n_est_pas_un_ecart():
    """28/12/2026 : le second PC annonçait à tort une planification à refaire."""
    installe = generer_script(BASE, DEST, _sources(), [])
    ici = {**BASE, "host": "10.8.0.1"}
    assert installe != generer_script(ici, DEST, _sources(), [])
    assert comparer_programme(installe, ici, DEST, _sources(), []) == (ps.IDENTIQUE, [])
    assert script_a_jour(installe, ici, DEST, _sources(), []) is True


def _corrige(script, version):
    """Le même programme, tel qu'une autre version de l'appli l'écrirait."""
    return script.replace("set -u\n", "set -u\n: autre version\n", 1).replace(
        ps.LIGNE_VERSION, f"#  Version du programme : {version}")


def test_un_programme_plus_ancien_est_a_reinstaller():
    """Une correction du générateur n'arrive sur le serveur qu'en réinstallant."""
    attendu = generer_script(BASE, DEST, _sources(), [])
    assert ps.lire_script(attendu).version == ps.VERSION_PROGRAMME
    for ancien in (_corrige(attendu, 0), _corrige(attendu, ps.VERSION_PROGRAMME),
                   _corrige(attendu, 0).replace("#  Version du programme : 0\n", "")):
        assert ps.comparer(ancien, attendu) == (ps.DIFFERENT, [ps.ECART_PROGRAMME])
        assert script_a_jour(ancien, BASE, DEST, _sources(), []) is False


def test_un_programme_plus_recent_ne_pousse_pas_a_revenir_en_arriere():
    attendu = generer_script(BASE, DEST, _sources(), [])
    recent = _corrige(attendu, ps.VERSION_PROGRAMME + 1)
    assert ps.comparer(recent, attendu) == (ps.AUTRE_VERSION, [])
    # Un vrai écart de réglage reste dit, même alors.
    assert ps.comparer(recent, generer_script(BASE, DEST, _sources()[:1], []))[0] == ps.DIFFERENT


def test_sans_numero_mais_meme_programme_rien_a_refaire():
    """Un script installé juste avant ce numéro ne doit pas être signalé."""
    attendu = generer_script(BASE, DEST, _sources(), [])
    assert ps.comparer(attendu.replace(ps.LIGNE_VERSION + "\n", ""), attendu) == (
        ps.IDENTIQUE, [])


def test_renommer_une_application_n_est_pas_un_ecart():
    installe = generer_script(BASE, DEST, _sources(), [])
    renommees = [replace(_sources()[0], libelle="Mon cloud"), _sources()[1]]
    assert comparer_programme(installe, BASE, DEST, renommees, [])[0] == ps.IDENTIQUE


@pytest.mark.parametrize("prevue", [
    SimpleNamespace(dir="/mnt/sauvegardes", kind="disque_externe", check_cmd=""),
    SimpleNamespace(dir="/mnt/sauvegardes", kind="externe_chiffre",
                    check_cmd=build_mounted_source_check_cmd(
                        "/dev/mapper/sauvegardes", "/mnt/sauvegardes")),
])
def test_meme_dossier_mais_disque_non_verifie_est_une_alerte(prevue):
    """Relecture de la PR 12 (G1) : installé quand /mnt/sauvegardes était un simple
    dossier, le script écrirait sur le disque système un soir sans disque."""
    interne = SimpleNamespace(dir="/mnt/sauvegardes", kind="interne", check_cmd="")
    installe = generer_script(BASE, interne, _sources(), [])
    assert "test -w" in ps.lire_script(installe).garde
    # Même écrit par une version plus récente.
    for script in (installe, _corrige(installe, ps.VERSION_PROGRAMME + 1)):
        assert comparer_programme(script, BASE, prevue, _sources(), []) == (
            ps.DIFFERENT, [ps.ECART_GARDE])
    assert script_a_jour(installe, BASE, prevue, _sources(), []) is False


def test_compte_postgres_ou_conteneur_nextcloud_change_est_une_alerte():
    """Relecture de la PR 12 (M1) : ces réglages ne sont pas dans le manifeste."""
    source = bs.SourceSauvegarde(id="pg", libelle="Bases", auto=True,
                                 base=bs.BaseSpec("postgres", "admin"))
    avant, apres = (PgAccount(id="admin", libelle="Admin", user=u, mdp_env=env)
                    for u, env in (("postgres", "POSTGRES_PASSWORD"), ("admin", "AUTRE")))
    installe = generer_script(BASE, DEST, [source], [avant])
    assert comparer_programme(installe, BASE, DEST, [source], [avant])[0] == ps.IDENTIQUE
    assert comparer_programme(installe, BASE, DEST, [source], [apres])[0] == ps.DIFFERENT
    nextcloud = [replace(_sources()[0], maintenance="nextcloud_occ")]
    installe = generer_script(BASE, DEST, nextcloud, [])
    ici = {**BASE, "nextcloud_container": "nextcloud-app-1"}
    assert comparer_programme(installe, ici, DEST, nextcloud, [])[0] == ps.DIFFERENT


def _programme_de_reference():
    """Tout ce que le générateur sait écrire : chaque base, la configuration du
    serveur, Nextcloud, la copie distante, Kuma, disque et simple dossier."""
    compte = PgAccount(id="admin", libelle="Admin", user="admin", requiert_mdp=True,
                       mdp_env="POSTGRES_PASSWORD")
    config = {**COPIE, "kuma_push_url": "https://k.example/api/push/abc123"}
    toutes = [
        replace(_sources()[0], maintenance="nextcloud_occ"), _sources()[1],
        bs.SourceSauvegarde(id="pg", libelle="Pg", auto=True,
                            base=bs.BaseSpec("postgres", "admin")),
        bs.SourceSauvegarde(id="mongo", libelle="Mongo", auto=True,
                            base_mongo=bs.BaseMongoSpec("mongo")),
        bs.SourceSauvegarde(id="redis", libelle="Redis", auto=True,
                            base_redis=bs.BaseRedisSpec("redis")),
        bs.SourceSauvegarde(id="influx", libelle="Influx", auto=True,
                            base_influx=bs.BaseInfluxSpec("influx")),
        bs.SourceSauvegarde(id="configuration", libelle="Configuration", auto=True,
                            archive_hote=bs.ArchiveHoteSpec(["/etc/fstab"], "/opt/stacks")),
    ]
    interne = SimpleNamespace(dir="/srv/x", kind="interne", check_cmd="")
    return (generer_script(config, DEST, toutes, [compte])
            + generer_script(BASE, interne, _sources()[1:], []))


# Une ligne par version, JAMAIS modifiée une fois publiée : c'est ce qui permet à
# un PC en retard de savoir qu'il l'est.
EMPREINTES = {
    1: "0d4e8820c2884bc2",
}


def test_changer_le_generateur_impose_de_changer_sa_version():
    script = _programme_de_reference()
    for outil in ("pg_dumpall", "mariadb-dump", "mongodump", "redis-cli", "influx backup",
                  "maintenance:mode", "/etc/fstab", "rsync", "api/push", "test -w"):
        assert outil in script, outil
    empreinte = hashlib.sha256(ps.neutraliser(script).encode()).hexdigest()[:16]
    assert EMPREINTES.get(ps.VERSION_PROGRAMME) == empreinte, (
        "generer_script a changé : augmentez VERSION_PROGRAMME (core/programme_serveur.py) "
        f"et AJOUTEZ sa ligne {empreinte!r} dans EMPREINTES, sans toucher aux précédentes.")
    assert max(EMPREINTES) == ps.VERSION_PROGRAMME
    assert len(set(EMPREINTES.values())) == len(EMPREINTES)


def test_disque_encore_attendu_alors_qu_un_dossier_suffit():
    """Contre-relecture (N3) : ce sens-là ne menace pas le disque système."""
    interne = SimpleNamespace(dir=DEST.dir, kind="interne", check_cmd="")
    installe = generer_script(BASE, DEST, _sources(), [])
    assert comparer_programme(installe, BASE, interne, _sources(), []) == (
        ps.DIFFERENT, [ps.ECART_DISQUE_ATTENDU])


@pytest.mark.parametrize("config", [BASE, COPIE])
def test_l_ordre_des_applications_n_est_pas_un_ecart(config):
    copiees = [replace(s, copie_distante=True) for s in _sources()]
    installe = generer_script(config, DEST, copiees, [])
    assert comparer_programme(installe, config, DEST, copiees[::-1], []) == (ps.IDENTIQUE, [])


@pytest.mark.parametrize("version, accepte, installe", [
    (ps.VERSION_PROGRAMME, None, True),          # rien à demander
    (ps.VERSION_PROGRAMME + 1, False, False),
    (ps.VERSION_PROGRAMME + 1, True, True),
])
def test_un_pc_en_retard_ne_remet_pas_l_ancien_programme_sans_accord(
        monkeypatch, version, accepte, installe):
    """Contre-relecture (N1) : « Installer » comme « Protéger… » passent par là."""
    questions, suites = [], []
    monkeypatch.setattr(planificateur, "confirm_action",
                        lambda *a, **k: questions.append(k.get("danger")) or accepte)
    page = SimpleNamespace(
        _console=SimpleNamespace(append_line=lambda _t: None), _pending_sources=_sources(),
        _config={},
        _fin_installation=lambda ok: suites.append(("fin", ok)),
        _finalize_install=lambda *_a: suites.append(("ecrit", True)))
    script = _corrige(generer_script(BASE, DEST, _sources(), []), version)
    planificateur.PlanificateurPage._on_script_avant_install(
        page, SimpleNamespace(exit_code=0, stdout=script), "/home/x", DEST)
    assert questions == ([] if accepte is None else [True])
    assert suites == ([("ecrit", True)] if installe else [("fin", False)])


@pytest.mark.parametrize("ici, retiree, accepte, questions_attendues, ecrit", [
    (2, False, False, 0, True),        # tout est connu : rien à demander
    (1, False, False, 1, False),
    (1, False, True, 1, True),
    (1, True, False, 0, True),         # « Ne plus protéger » : déjà décidé
])
def test_une_application_inconnue_ici_n_est_pas_retiree_sans_accord(
        monkeypatch, ici, retiree, accepte, questions_attendues, ecrit):
    questions, suites = [], []
    monkeypatch.setattr(planificateur, "confirm_action",
                        lambda *a, **k: questions.append(a[2]) or accepte)
    page = SimpleNamespace(
        _console=SimpleNamespace(append_line=lambda _t: None),
        _pending_sources=_sources()[:ici],
        _fin_installation=lambda ok: suites.append(ok),
        _finalize_install=lambda *_a: suites.append("ecrit"))
    script = generer_script(BASE, DEST, _sources(), [])
    page._config = {"programme_reference": empreinte(script)} if retiree else {}
    planificateur.PlanificateurPage._on_script_avant_install(
        page, SimpleNamespace(exit_code=0, stdout=script), "/home/x", DEST)
    assert len(questions) == questions_attendues
    assert all(_sources()[1].libelle in q for q in questions)
    assert suites == (["ecrit"] if ecrit else [False])


def test_la_fiche_ne_conseille_pas_de_reinstaller_un_programme_plus_recent():
    cron = bloc_texte("0 3 * * 1,4 /bin/sh /home/admin/x.sh", MARQUEUR)
    script = _corrige(generer_script(BASE, DEST, _sources(), []), ps.VERSION_PROGRAMME + 1)
    ecarts = texte_fiche(cron, script, None, None, None, ["x"], ps.DIFFERENT)[1]
    assert "Mettez à jour l'application sur ce PC" in ecarts
    assert "Pour appliquer les réglages" not in ecarts


@pytest.mark.parametrize("config, dest, change, attendu", [
    (BASE, DEST, lambda s: s[:1], "« Vaultwarden »"),
    (BASE, DEST, lambda s: [replace(s[0], retention_archive=9), s[1]], "9 versions gardées au lieu de 5"),
    (BASE, DEST, lambda s: [replace(s[0], base_maria=None), s[1]], "à copier changent"),
    (BASE, SimpleNamespace(dir="/srv/x", kind="interne", check_cmd=""), lambda s: s, "/srv/x"),
    (COPIE, DEST, lambda s: s, "second serveur"),
    ({**BASE, "kuma_push_url": "https://k.example/api/push/abc123"}, DEST, lambda s: s, "Kuma"),
])
def test_un_vrai_ecart_est_dit_en_clair(config, dest, change, attendu):
    installe = generer_script(BASE, DEST, _sources(), [])
    verdict, ecarts = comparer_programme(installe, config, dest, change(_sources()), [])
    assert verdict == ps.DIFFERENT
    assert any(attendu in e for e in ecarts), ecarts


def test_script_absent_ou_etranger():
    assert ps.lire_script("") is None
    assert ps.lire_script("#!/bin/sh\necho bonjour\n") is None
    attendu = generer_script(BASE, DEST, _sources(), [])
    assert ps.comparer("", attendu) is None
    # Présent mais étranger : c'est à dire, pas à taire.
    assert ps.comparer("echo", attendu) == (ps.DIFFERENT, [ps.ECART_INCONNU])


def test_fiche_ne_confond_pas_illisible_et_rien_de_programme():
    assert "Pas encore lu" in texte_fiche(None, None, None, None, None, [], None)[0]
    assert "Aucune sauvegarde" in texte_fiche("", "", None, None, None, [], None)[0]
    cron = bloc_texte("0 3 * * 1,4 /bin/sh /home/admin/x.sh", MARQUEUR)
    assert "introuvable" in texte_fiche(cron, "", None, None, None, [], None)[0]
    assert "non reconnu" in texte_fiche(cron, "echo", None, None, None, [], None)[0]
    assert "en cours" in texte_fiche(cron, None, None, None, None, [], None)[0]
    assert "pas pu être lu" in texte_fiche(cron, None, None, None, None, [], None, True)[0]
    script = generer_script(BASE, DEST, [replace(_sources()[1], libelle="A <b>")], [])
    fiche, ecarts = texte_fiche(cron, script, None, None, None, ["x"], ps.DIFFERENT)
    assert "03:00" in fiche and "A &lt;b&gt;" in fiche and "pas encore appliqués" in ecarts
