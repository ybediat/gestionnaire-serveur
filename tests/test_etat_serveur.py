"""Tests de core/etat_serveur.py — état du serveur rangé sur le serveur."""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess

import pytest

from core import etat_serveur as es
from core.profils import CHAMPS_CHEMIN_CLE, CHAMPS_OUBLIES, PROFIL_DEFAULTS

SH = shutil.which("sh")
sans_sh = pytest.mark.skipif(SH is None, reason="pas de shell POSIX sur ce PC")


# ---------------------------------------------------------------- répartition
def test_chaque_cle_du_profil_est_dans_une_seule_colonne():
    colonnes = [set(es.CLES_SERVEUR), set(es.CLES_DEDUITES), set(es.CLES_PC)]
    toutes = set().union(*colonnes)
    assert toutes == set(PROFIL_DEFAULTS), (
        "clé à ranger : " + ", ".join(sorted(set(PROFIL_DEFAULTS) ^ toutes)))
    assert sum(len(c) for c in colonnes) == len(toutes), "clé rangée deux fois"


def test_aucune_cle_de_ce_pc_ni_acces_sur_le_serveur():
    for cle in CHAMPS_CHEMIN_CLE + ("host", "port", "user", "remember_ssh_password"):
        assert cle not in es.CLES_SERVEUR


def test_historique_reste_sur_le_pc():
    assert "evenements.json" not in es.FICHIERS_SERVEUR.values()


def test_les_valeurs_par_defaut_passent_le_controle():
    for cle in es.CLES_SERVEUR:
        assert es.valeur_acceptable(cle, PROFIL_DEFAULTS[cle]), cle


# ------------------------------------------------------------------- contrôle
@pytest.mark.parametrize("cle, valeur", [
    ("backup_dir", "/srv/../etc"),
    ("backup_dir", "relatif"),
    ("backup_dir", "/srv/a\nb"),
    ("backup_remote_port", 0),
    ("backup_remote_port", True),
    ("backup_remote_port", "22"),
    ("apt_check_enabled", 1),
    ("crypt_mapper", "a b"),
    ("nextcloud_container", "nc;rm"),
    ("backup_target", "nuage"),
    ("auto_backup_days", "1,9"),
    ("auto_backup_hour", 24),
    ("kuma_push_url", "javascript:alert(1)"),
    ("backup_remote_user", "Root;"),
    ("voies_parcours", {"acces": 3}),
    ("disques_donnees_chiffres", ["ok", "pas bien"]),
])
def test_valeurs_refusees(cle, valeur):
    assert not es.valeur_acceptable(cle, valeur)


def test_valider_reglages_ignore_l_inconnu_et_liste_les_refus():
    acceptes, refusees = es.valider_reglages({
        "backup_dir": "/srv/sauvegardes",
        "backup_remote_port": 70000,
        "cle_future": "x",
        "host": "pirate.example",          # clé du PC : jamais reprise
    })
    assert acceptes == {"backup_dir": "/srv/sauvegardes"}
    assert refusees == ["backup_remote_port"]


def test_valider_fichiers():
    acceptes, refuses = es.valider_fichiers({
        "services": [{"nom": "x"}], "audit": "texte", "inconnu": {},
    })
    assert acceptes == {"services": [{"nom": "x"}]}
    assert refuses == ["audit"]


# -------------------------------------------------------------------- lecture
def test_analyser_absent():
    lecture = es.analyser_lecture("cle_distante=non\n--- etat absent\n")
    assert lecture is not None and not lecture.present and not lecture.cle_distante


def test_analyser_present():
    contenu = {"format": 1, "revision": 4, "id": "0123456789abcdef",
               "reglages": {}, "fichiers": {}}
    lecture = es.analyser_lecture("cle_distante=oui\n--- etat present\n" + json.dumps(contenu))
    assert lecture.present and lecture.cle_distante
    assert es.revision(lecture.contenu) == 4
    assert es.identifiant(lecture.contenu) == "0123456789abcdef"


def test_analyser_illisible():
    lecture = es.analyser_lecture("cle_distante=oui\n--- etat present\n{cassé")
    assert lecture.present and lecture.illisible and lecture.contenu is None
    lecture = es.analyser_lecture('cle_distante=oui\n--- etat present\n{"format": 99}')
    assert lecture.illisible


@pytest.mark.parametrize("sortie", ["", None, "Permission denied", "--- etat absent\n"])
def test_analyser_sortie_inattendue_ne_decide_rien(sortie):
    assert es.analyser_lecture(sortie) is None


def test_decider():
    present = es.Lecture(present=True, contenu={"format": 1})
    illisible = es.Lecture(present=True, illisible=True)
    absent = es.Lecture(present=False)
    assert es.decider(present, "") == es.ACTION_ADOPTER
    assert es.decider(illisible, "abc") == es.ACTION_ILLISIBLE
    assert es.decider(absent, "") == es.ACTION_MIGRER
    assert es.decider(absent, "0123456789abcdef") == es.ACTION_DEMANDER


def test_copie_hors_site_deduite_de_la_cle():
    # Le cas d'origine : un réglage resté « actif » alors que la clé n'existe plus.
    assert not es.deduire_copie_distante(False, "46.0.0.1")
    assert not es.deduire_copie_distante(True, "")
    assert es.deduire_copie_distante(True, "46.0.0.1")


# ---------------------------------------------------------------------- fusion
class _Config:
    def __init__(self, valeurs):
        self.valeurs = dict(PROFIL_DEFAULTS, **valeurs)

    def get(self, cle):
        return self.valeurs[cle]


def test_fusion_serveur_gagne_et_complete():
    local = es.instantane_local(_Config({"backup_dir": "/srv/a", "stacks_dir": "/opt/x"}),
                                lambda nom: {"local": nom} if nom == "audit" else None)
    cible = es.fusionner(local, {"backup_dir": "/srv/b"}, {"services": []})
    assert cible.reglages["backup_dir"] == "/srv/b"      # serveur
    assert cible.reglages["stacks_dir"] == "/opt/x"      # absent du serveur : local
    assert cible.fichiers == {"audit": {"local": "audit"}, "services": []}


def test_remise_a_zero_garde_adresses_et_chemins():
    valeurs = es.reglages_remis_a_zero()
    assert set(valeurs) <= set(CHAMPS_OUBLIES)
    assert "backup_remote_enabled" in valeurs and valeurs["backup_remote_enabled"] is False
    assert "backup_remote_host" not in valeurs
    assert "backup_dir" not in valeurs


# ------------------------------------------------- scripts réels (shell POSIX)
def _lancer(cmd, home, entree=""):
    """Exécute la commande comme le ferait le serveur, HOME = dossier de test."""
    env = dict(os.environ, HOME=str(home))
    return subprocess.run(cmd, shell=True, executable=SH, input=entree,
                          capture_output=True, text=True, env=env)


@sans_sh
def test_ecriture_avec_revision_et_relecture(tmp_path):
    lire = es.build_lire_cmd("~/.backup-distant/id_backup")
    res = _lancer(lire, tmp_path)
    assert res.returncode == 0
    lecture = es.analyser_lecture(res.stdout)
    assert lecture is not None and not lecture.present and not lecture.cle_distante

    inst = es.Instantane({"backup_dir": "/srv/a"}, {"services": []})
    contenu = es.contenu_a_ecrire(inst, "0123456789abcdef", 1, "14/12/2026 18:00")
    assert _lancer(es.build_ecrire_cmd(0), tmp_path, contenu).returncode == 0
    fichier = tmp_path / es.DOSSIER_SERVEUR / es.FICHIER_SERVEUR
    assert stat.S_IMODE(fichier.stat().st_mode) == 0o600
    assert not (tmp_path / es.DOSSIER_SERVEUR / "etat.json.tmp").exists()

    # Un autre PC croit encore la révision 0 : refusé, fichier intact.
    refus = _lancer(es.build_ecrire_cmd(0), tmp_path, "écrasé")
    assert refus.returncode == es.CODE_CONFLIT
    assert json.loads(fichier.read_text(encoding="utf-8"))["revision"] == 1

    contenu2 = es.contenu_a_ecrire(inst, "0123456789abcdef", 2, "14/12/2026 18:05")
    assert _lancer(es.build_ecrire_cmd(1), tmp_path, contenu2).returncode == 0

    # Clé d'envoi présente : la copie hors-site est vue.
    dossier_cle = tmp_path / ".backup-distant"
    dossier_cle.mkdir()
    (dossier_cle / "id_backup").write_text("cle")
    (dossier_cle / "known_hosts").write_text("hote")
    lecture = es.analyser_lecture(_lancer(lire, tmp_path).stdout)
    assert lecture.present and lecture.cle_distante
    assert es.revision(lecture.contenu) == 2
    assert lecture.contenu["reglages"] == {"backup_dir": "/srv/a"}


@sans_sh
def test_cle_sans_known_hosts_n_est_pas_en_place(tmp_path):
    dossier_cle = tmp_path / ".backup-distant"
    dossier_cle.mkdir()
    (dossier_cle / "id_backup").write_text("cle")
    res = _lancer(es.build_lire_cmd(str(dossier_cle / "id_backup")), tmp_path)
    assert not es.analyser_lecture(res.stdout).cle_distante


# --------------------------------------------------------------- mode simulé
def test_fixtures_du_mode_simulation():
    from core.ssh import FakeSshService
    trouve, corps, code = FakeSshService._match(es.build_lire_cmd("~/.backup-distant/id_backup"))
    assert trouve and code == 0
    lecture = es.analyser_lecture(corps)
    assert lecture is not None and lecture.present and lecture.contenu is not None
    assert es.decider(lecture, "") == es.ACTION_ADOPTER
    trouve, _, code = FakeSshService._match(es.build_ecrire_cmd(2))
    assert trouve and code == 0


# ------------------------------------------------- abonnés aux écritures JSON
def test_abonne_prevenu_apres_ecriture(tmp_path):
    from core import fichiers_proteges as fp
    vus = []
    fp.abonner_ecriture(vus.append)
    try:
        chemin = str(tmp_path / "audit.json")
        fp.ecrire_json(chemin, {"a": 1})
    finally:
        fp.desabonner_ecriture(vus.append)
    assert vus == [chemin]


# ---------------------------------- enveloppe chiffrée dans une enveloppe (PC réel)
def test_enveloppe_imbriquee_ouverte_et_reparee(tmp_path):
    from core import fichiers_proteges as fp
    if fp.mecanisme_actif() != fp.MECANISME_TROUSSEAU:
        pytest.skip("trousseau indisponible")
    donnees = [{"nom": "Mon service"}]
    interieure = {"_protege": "trousseau",
                  "donnees": fp._proteger_trousseau(json.dumps(donnees).encode())}
    exterieure = {"_protege": "trousseau",
                  "donnees": fp._proteger_trousseau(json.dumps(interieure).encode())}
    chemin = tmp_path / "services.json"
    chemin.write_text(json.dumps(exterieure), encoding="utf-8")
    assert fp.lire_json(str(chemin)) == donnees
    # Réparé sur disque : une seule enveloppe désormais.
    stocke = json.loads(chemin.read_text(encoding="utf-8"))
    assert fp._ouvrir_enveloppe(stocke) == donnees


def test_ecrire_une_enveloppe_ecrit_son_contenu(tmp_path):
    from core import fichiers_proteges as fp
    if fp.mecanisme_actif() != fp.MECANISME_TROUSSEAU:
        pytest.skip("trousseau indisponible")
    enveloppe = {"_protege": "trousseau",
                 "donnees": fp._proteger_trousseau(b'{"a": 1}')}
    chemin = str(tmp_path / "audit.json")
    fp.ecrire_json(chemin, enveloppe)
    assert fp.lire_json(chemin) == {"a": 1}


def test_enveloppe_jamais_envoyee_ni_reprise():
    enveloppe = {"_protege": "trousseau", "donnees": "gAAAA"}
    local = es.instantane_local(_Config({}), lambda nom: enveloppe)
    assert local.fichiers == {}
    acceptes, refuses = es.valider_fichiers({"services": enveloppe})
    assert acceptes == {} and refuses == ["services"]


@sans_sh
def test_revision_lue_meme_sur_une_seule_ligne(tmp_path):
    dossier = tmp_path / es.DOSSIER_SERVEUR
    dossier.mkdir(parents=True)
    (dossier / es.FICHIER_SERVEUR).write_text('{"format":1,"revision":5,"id":"x"}')
    assert _lancer(es.build_ecrire_cmd(4), tmp_path, "{}").returncode == es.CODE_CONFLIT
    assert _lancer(es.build_ecrire_cmd(5), tmp_path, "{}").returncode == 0
