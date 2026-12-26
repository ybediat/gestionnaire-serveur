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


def test_fichier_parcours_seul_compte_comme_absent():
    # Posé par la page des parcours sur une machine neuve : la question
    # « serveur recréé ? » doit toujours être posée si ce PC connaissait un
    # autre serveur, et une migration normale a lieu sinon.
    contenu = {"format": es.FORMAT, "revision": 2,
               "reglages": {"etat_parcours": {"p": {"etapes": {"a": "en_place"}}}},
               "fichiers": {}}
    assert es.parcours_seul(contenu)
    lecture = es.Lecture(present=True, contenu=contenu)
    assert es.decider(lecture, "0123456789abcdef") == es.ACTION_DEMANDER
    assert es.decider(lecture, "") == es.ACTION_MIGRER
    # Avec un identifiant ou d'autres réglages : un vrai fichier de l'appli.
    assert not es.parcours_seul({**contenu, "id": "0123456789abcdef"})
    assert not es.parcours_seul({**contenu, "reglages": {"backup_dir": "/srv"}})
    assert es.decider(es.Lecture(present=True, contenu={**contenu, "id": "0123456789abcdef"}),
                      "fedcba9876543210") == es.ACTION_ADOPTER


def test_contenu_sans_identifiant():
    texte = es.contenu_a_ecrire(es.Instantane({"etat_parcours": {}}, {}), "", 1, "x")
    assert "\"id\"" not in texte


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
    assert cible.fichiers == {"audit": {"local": "audit"}, "services": [],
                              "backup_sources": None, "pg_accounts": None}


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

    def rappel(chemin, cree):
        vus.append((chemin, cree))

    fp.abonner_ecriture(rappel)
    try:
        chemin = str(tmp_path / "audit.json")
        fp.ecrire_json(chemin, {"a": 1})
        fp.ecrire_json(chemin, {"a": 2})
    finally:
        fp.desabonner_ecriture(rappel)
    # Première écriture = création, la suivante non.
    assert vus == [(chemin, True), (chemin, False)]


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
    assert local.fichiers == {nom: None for nom in es.FICHIERS_SERVEUR}
    acceptes, refuses = es.valider_fichiers({"services": enveloppe})
    assert acceptes == {} and refuses == ["services"]


@sans_sh
def test_revision_lue_meme_sur_une_seule_ligne(tmp_path):
    dossier = tmp_path / es.DOSSIER_SERVEUR
    dossier.mkdir(parents=True)
    (dossier / es.FICHIER_SERVEUR).write_text('{"format":1,"revision":5,"id":"x"}')
    assert _lancer(es.build_ecrire_cmd(4), tmp_path, "{}").returncode == es.CODE_CONFLIT
    assert _lancer(es.build_ecrire_cmd(5), tmp_path, "{}").returncode == 0


# ------------------------------------------- relecture du 14/12/2026 (78d5605)
def _inst(reglages=None, fichiers=None):
    base_reglages = {cle: PROFIL_DEFAULTS[cle] for cle in es.CLES_SERVEUR}
    base_reglages.update(reglages or {})
    base_fichiers = {nom: None for nom in es.FICHIERS_SERVEUR}
    base_fichiers.update(fichiers or {})
    return es.Instantane(base_reglages, base_fichiers)


def test_valeur_changee_ici_depuis_la_base_l_emporte():
    """G1 : réglage fait hors connexion / pas encore envoyé → gardé."""
    base = _inst({"backup_dir": "/srv/a", "stacks_dir": "/opt/s"})
    local = _inst({"backup_dir": "/srv/pc", "stacks_dir": "/opt/s"})
    cible, gardees = es.fusionner_trois(
        local, base, {"backup_dir": "/srv/a", "stacks_dir": "/opt/autre-pc"}, {})
    assert cible.reglages["backup_dir"] == "/srv/pc"        # changé ici
    assert cible.reglages["stacks_dir"] == "/opt/autre-pc"  # changé ailleurs
    assert gardees == ["backup_dir"]


def test_sans_base_le_serveur_gagne():
    local = _inst({"backup_dir": "/srv/pc"})
    cible, gardees = es.fusionner_trois(local, None, {"backup_dir": "/srv/a"}, {})
    assert cible.reglages["backup_dir"] == "/srv/a" and gardees == []


def test_conflit_des_deux_cotes_ce_pc_gagne():
    base = _inst({"backup_dir": "/srv/a"})
    local = _inst({"backup_dir": "/srv/pc"})
    cible, gardees = es.fusionner_trois(local, base, {"backup_dir": "/srv/autre"}, {})
    assert cible.reglages["backup_dir"] == "/srv/pc" and gardees == ["backup_dir"]


def test_section_retiree_se_propage():
    """M1 : un fichier retiré sur un PC est retiré sur l'autre, pas ressuscité."""
    base = _inst(fichiers={"services": [{"nom": "x"}]})
    local = _inst(fichiers={"services": [{"nom": "x"}]})
    cible, gardees = es.fusionner_trois(local, base, {}, {"services": None})
    assert cible.fichiers["services"] is None and gardees == []


def test_fichier_ecrit_ici_l_emporte():
    """Une section que CE PC a réellement écrite depuis la base l'emporte."""
    base = _inst(fichiers={"services": [{"nom": "x"}]})
    local = _inst(fichiers={"services": [{"nom": "x"}, {"nom": "y"}]})
    cible, gardees = es.fusionner_trois(local, base, {}, {"services": [{"nom": "x"}]},
                                        fichiers_ecrits={"services"})
    assert cible.fichiers["services"] == [{"nom": "x"}, {"nom": "y"}]
    assert gardees == ["services"]


def test_fichier_perdu_ou_recree_ne_gagne_pas():
    """Relecture 08af354 (G1) : un fichier illisible (absent de l'instantané),
    disparu (None) ou recréé par défaut sans écriture notée ne remplace JAMAIS
    la version du serveur : c'est elle qui le répare."""
    liste = [{"id": "configuration"}, {"id": "nextcloud"}, {"id": "immich"}]
    base = _inst(fichiers={"backup_sources": liste})
    serveur = {"backup_sources": liste}
    # Disparu (mis de côté) : None, pas d'écriture notée.
    cible, gardees = es.fusionner_trois(_inst(), base, {}, serveur)
    assert cible.fichiers["backup_sources"] == liste and gardees == []
    # Recréé par défaut (création non notée car le serveur le portait).
    local = _inst(fichiers={"backup_sources": [{"id": "configuration"}]})
    cible, gardees = es.fusionner_trois(local, base, {}, serveur)
    assert cible.fichiers["backup_sources"] == liste and gardees == []
    # Illisible : section absente de l'instantané local → prise du serveur.
    local = _inst()
    del local.fichiers["backup_sources"]
    cible, gardees = es.fusionner_trois(local, base, {}, serveur,
                                        fichiers_ecrits={"backup_sources"})
    assert cible.fichiers["backup_sources"] == liste and gardees == []


def test_apres_oubli_seul_l_oublie_l_emporte():
    """L'état remis à zéro remplace celui du serveur, mais seulement sur ce
    que l'oubli remet à zéro (relecture 08af354, M2) : un dossier changé
    depuis un autre PC est repris."""
    local = _inst({"stacks_dir": "/opt/stacks"})
    cible, gardees = es.fusionner_trois(
        local, None, {"backup_target": "disque_externe", "stacks_dir": "/opt/autre"},
        {"audit": {"a": 1}}, prioritaires=es.prioritaires_apres_oubli())
    assert cible.reglages["backup_target"] == "interne"
    assert cible.reglages["stacks_dir"] == "/opt/autre"
    assert cible.fichiers["audit"] is None
    assert gardees == ["audit", "backup_target"]


def test_valeur_d_oubli_porte_la_revision():
    assert es.valeur_oubli("0123456789abcdef", 7) == "0123456789abcdef@7"
    assert es.analyser_oubli("0123456789abcdef@7") == ("0123456789abcdef", 7)
    # Ancien format (sans révision) ou révision inconnue : pas de priorité.
    assert es.analyser_oubli("0123456789abcdef") == ("0123456789abcdef", None)
    assert es.valeur_oubli("0123456789abcdef", None) == "0123456789abcdef"
    assert es.valeur_oubli("", 3) == ""


def test_revision_de_la_base():
    inst = _inst()
    donnees = es.base_vers_json("0123456789abcdef", inst, 4)
    assert es.revision_base(donnees, "0123456789abcdef") == 4
    assert es.revision_base(donnees, "fedcba9876543210") is None
    assert es.revision_base(es.base_vers_json("0123456789abcdef", inst), "0123456789abcdef") is None


def test_valider_fichiers_accepte_null():
    acceptes, refuses = es.valider_fichiers({"services": None})
    assert acceptes == {"services": None} and refuses == []


def test_base_liee_au_meme_fichier_serveur():
    inst = _inst({"backup_dir": "/srv/a"})
    donnees = es.base_vers_json("0123456789abcdef", inst)
    assert es.base_depuis_json(donnees, "0123456789abcdef") == inst
    assert es.base_depuis_json(donnees, "fedcba9876543210") is None
    assert es.base_depuis_json(donnees, "") is None
    assert es.base_depuis_json({"id": "x"}, "x") is None


@pytest.mark.parametrize("chemin, ok", [
    ("/srv/backups", True),
    ("/mnt/sauvegardes-2_b+c@d", True),
    ("/srv/mes sauvegardes", False),          # espace : refusé (choix du 14/12/2026)
    ("/srv/a'b", False),
    ("/srv/$(id)", False),
    ("/srv/a;b", False),
    ("/srv/é", False),
    ("/srv/../etc", False),
    ("srv", False),
    ("", False),
])
def test_chemin_serveur_valide(chemin, ok):
    assert es.chemin_serveur_valide(chemin) is ok


def test_url_push_sans_caractere_de_shell():
    assert es.valeur_acceptable("kuma_push_url", "https://kuma.lan:3001/api/push/AbC-12")
    assert not es.valeur_acceptable("kuma_push_url", "https://kuma/api/push/x'$(id)")


def test_contenu_long_accepte():
    acceptes, refuses = es.valider_fichiers({"services": [{"commande": "x" * 10000}]})
    assert refuses == [] and "services" in acceptes


def test_duplication_ne_copie_pas_l_identifiant():
    from core.profils import dupliquer, profil_vierge
    source = profil_vierge("A")
    source.update(id_serveur="0123456789abcdef", oubli_id_serveur="0123456789abcdef",
                  backup_dir="/srv/x")
    copie = dupliquer(source, "B")
    assert copie["id_serveur"] == "" and copie["oubli_id_serveur"] == ""
    assert copie["backup_dir"] == "/srv/x"


def test_duplication_ne_copie_pas_l_etat_des_parcours():
    # Un serveur dupliqué n'a encore rien d'installé : ni voie choisie, ni
    # étape en place, ni parcours à reprendre.
    from core.profils import dupliquer, profil_vierge
    source = profil_vierge("A")
    source.update(voies_parcours={"acces_services": "pangolin"},
                  etat_parcours={"acces_services": {"etapes": {}, "verifie_le": ""}},
                  parcours_reprise={"parcours_id": "acces_services"})
    copie = dupliquer(source, "B")
    vierge = profil_vierge("B")
    for cle in ("voies_parcours", "etat_parcours", "parcours_reprise"):
        assert copie[cle] == vierge[cle]


def test_enveloppe_interieure_illisible_mise_de_cote(tmp_path, monkeypatch):
    from core import fichiers_proteges as fp
    interieure = {"_protege": fp.MECANISME_TROUSSEAU, "donnees": "illisible"}
    exterieure = {"_protege": fp.MECANISME_TROUSSEAU, "donnees": "dehors"}
    monkeypatch.setattr(fp, "_ouvrir_enveloppe",
                        lambda env: interieure if env.get("donnees") == "dehors" else None)
    chemin = tmp_path / "audit.json"
    chemin.write_text(json.dumps(exterieure), encoding="utf-8")
    assert fp.lire_json(str(chemin)) is None
    assert not chemin.exists()               # mis de côté, plus écrasable
    assert any(p.name.startswith("audit.json.illisible-") for p in tmp_path.iterdir())


def test_enveloppe_illisible_est_une_erreur_de_fichier(monkeypatch):
    from core import fichiers_proteges as fp
    monkeypatch.setattr(fp, "_ouvrir_enveloppe", lambda env: None)
    with pytest.raises(OSError):
        fp.ecrire_json("inutile.json", {"_protege": fp.MECANISME_TROUSSEAU, "donnees": "x"})


@sans_sh
def test_ecriture_avec_verrou(tmp_path):
    """Le verrou flock (s'il existe) ne gêne pas une écriture normale."""
    assert _lancer(es.build_ecrire_cmd(0), tmp_path, "{}\n").returncode == 0
    assert (tmp_path / es.DOSSIER_SERVEUR / es.FICHIER_SERVEUR).read_text() == "{}\n"


def test_ecriture_json_atomique_garde_l_ancien_fichier(tmp_path, monkeypatch):
    """Relecture 08af354 : un échec en cours d'écriture laisse l'ancien
    fichier intact (fichier temporaire puis remplacement), sans reste."""
    from core import fichiers_proteges as fp
    chemin = tmp_path / "audit.json"
    fp.ecrire_json(str(chemin), {"a": 1})

    def remplacement_rate(*_a, **_k):
        raise OSError("disque plein")

    monkeypatch.setattr(fp.os, "replace", remplacement_rate)
    with pytest.raises(OSError):
        fp.ecrire_json(str(chemin), {"a": 2})
    monkeypatch.undo()
    assert fp.lire_json(str(chemin)) == {"a": 1}
    assert [p.name for p in tmp_path.iterdir()] == ["audit.json"]
