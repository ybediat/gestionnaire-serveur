"""Ajouts du 30/12/2026 à l'éditeur : logique sans Qt.

Fusion à trois, vérification sans enregistrer, versions `.bak`, caractères
pièges, ligne citée par un validateur, redémarrage de la stack. Les scripts
shell sont aussi exécutés pour de vrai quand `sh` existe (sautés sinon, comme
sous Windows).
"""
import re
import shutil
import subprocess

import pytest

from core.edition_fichier import (
    MARQUEUR_VERIFICATION,
    ErreurEdition,
    analyser_projet_stack,
    build_projet_stack_cmd,
    analyser_ecriture,
    analyser_lecture,
    build_lecture_cmd,
    build_redemarrage_stack_cmd,
    build_verification_cmd,
    caracteres_pieges,
    corriger_pieges,
    date_sauvegarde,
    fusionner,
    ligne_erreur,
    resume_pieges,
    resume_verification,
    sauvegardes_recentes_d_abord,
    validateur_pour,
)

SH = shutil.which("sh")
sans_sh = pytest.mark.skipif(SH is None, reason="pas de sh sur ce poste")


def _sh(script: str):
    return subprocess.run(
        [SH, "-c", script], capture_output=True, text=True, timeout=60
    )


# ============================================================================
#                                  FUSION
# ============================================================================
def test_fusion_de_changements_sur_des_lignes_eloignees():
    base = "a\nb\nc\nd\ne\n"
    mien = "A\nb\nc\nd\ne\n"
    serveur = "a\nb\nc\nd\nE\n"
    assert fusionner(base, mien, serveur) == "A\nb\nc\nd\nE\n"


def test_fusion_refuse_deux_changements_sur_la_meme_ligne():
    assert fusionner("a\nb\n", "A\nb\n", "X\nb\n") is None


def test_fusion_refuse_des_changements_voisins():
    # Lignes adjacentes : l'ordre du résultat serait arbitraire, on demande.
    assert fusionner("a\nb\nc\n", "A\nb\nc\n", "a\nB\nc\n") is None


def test_fusion_accepte_la_meme_modification_des_deux_cotes():
    base = "image: app:1\nport: 80\nnom: x\nfin: 1\n"
    mien = "image: app:2\nport: 80\nnom: x\nfin: 1\n"
    serveur = "image: app:2\nport: 80\nnom: x\nfin: 2\n"
    assert fusionner(base, mien, serveur) == "image: app:2\nport: 80\nnom: x\nfin: 2\n"


def test_fusion_garde_les_ajouts_du_serveur_et_les_miens():
    base = "un\ndeux\ntrois\nquatre\ncinq\n"
    mien = "un\ndeux\ntrois\nquatre\ncinq\nsix\n"
    serveur = "zero\nun\ndeux\ntrois\nquatre\ncinq\n"
    assert fusionner(base, mien, serveur) == "zero\nun\ndeux\ntrois\nquatre\ncinq\nsix\n"


# ============================================================================
#                       VALIDATEURS ET LIGNE D'ERREUR
# ============================================================================
def test_le_env_d_une_stack_est_valide_par_son_compose():
    assert validateur_pour("/opt/stacks/vault/.env").identifiant == "env_compose"
    assert validateur_pour("/opt/stacks/vault/app.env") is None
    assert validateur_pour("/opt/stacks/vault/compose.yaml").identifiant == "compose"


def test_la_lecture_annonce_le_validateur_du_env():
    cmd = build_lecture_cmd("/opt/stacks/vault/.env")
    assert "VALIDATEUR|env_compose|" in cmd
    assert '"$D/compose.yaml"' in cmd


def test_ligne_erreur_lit_les_messages_des_outils():
    assert ligne_erreur("compose", "yaml: line 12: did not find expected key") == 12
    assert ligne_erreur("json", "Expecting value: line 3 column 5 (char 20)") == 3
    assert ligne_erreur("sshd", "/tmp/tmp.Ab12Cd line 7: Bad configuration option") == 7
    assert ligne_erreur(
        "sshd", "/etc/ssh/.gs-edition-20261230-010000-AbCd line 2: Bad option"
    ) == 2
    assert ligne_erreur("compose", "service \"web\" refers to undefined network") is None


def test_ligne_erreur_ignore_une_erreur_d_un_autre_fichier():
    # Le .env voisin d'un compose, un Include de sshd : pas une ligne de l'éditeur.
    assert ligne_erreur("compose", "failed to read /opt/stacks/a/.env: line 4: bad") is None
    assert ligne_erreur(
        "sshd", "/etc/ssh/sshd_config.d/10-x.conf line 3: Bad configuration option"
    ) is None


def test_ligne_erreur_ignore_le_compose_voisin_d_un_env():
    # L'erreur porte sur le compose, pas sur le .env édité.
    assert ligne_erreur("env_compose", "yaml: line 4: mapping values") is None


# ============================================================================
#                          VÉRIFIER SANS ENREGISTRER
# ============================================================================
def test_la_verification_n_ecrit_jamais_le_fichier():
    cmd = build_verification_cmd("/opt/stacks/a/compose.yaml", "services: {}\n", "compose")
    assert MARQUEUR_VERIFICATION in cmd
    assert "mktemp" in cmd and 'rm -f -- "$T"' in cmd
    assert 'mv "$T"' not in cmd and ".bak-" not in cmd
    assert "docker compose --project-directory" in cmd


def test_la_verification_en_sudo_garde_le_texte_hors_de_l_entree_standard():
    cmd = build_verification_cmd("/etc/ssh/sshd_config", "Port 22\n", "sshd", sudo=True)
    assert cmd.startswith("sudo sh -c ")
    assert "Port 22" in cmd  # dans l'argument, pas sur stdin (sudo -S l'occupe)


def test_le_journal_ne_voit_pas_le_texte_verifie():
    assert "MOT_DE_PASSE" not in resume_verification("/opt/stacks/a/.env")


@sans_sh
@pytest.mark.skipif(shutil.which("python3") is None, reason="pas de python3")
def test_verification_json_reelle(tmp_path):
    cible = tmp_path / "config.json"
    cible.write_text('{"ok": true}\n', encoding="utf-8")
    bon = _sh(build_verification_cmd(cible.as_posix(), '{"ok": false}\n', "json"))
    assert bon.returncode == 0
    assert analyser_ecriture(bon.stdout).validation == "ok"
    mauvais = _sh(build_verification_cmd(cible.as_posix(), '{"ok":\n', "json"))
    assert mauvais.returncode == 9
    echec = analyser_ecriture(mauvais.stderr)
    assert echec.validation == "echec"
    assert ligne_erreur("json", mauvais.stderr) == 2
    # Le fichier réel n'a pas bougé, aucun .bak créé.
    assert cible.read_text(encoding="utf-8") == '{"ok": true}\n'
    assert list(tmp_path.iterdir()) == [cible]


def _compose_disponible() -> bool:
    if shutil.which("docker") is None:
        return False
    return subprocess.run(
        ["docker", "compose", "version"], capture_output=True
    ).returncode == 0


@sans_sh
@pytest.mark.skipif(not _compose_disponible(), reason="docker compose absent")
def test_verification_d_un_env_par_le_compose_voisin(tmp_path):
    (tmp_path / "compose.yaml").write_text(
        "services:\n  app:\n    image: nginx:${TAG:?TAG manquant}\n", encoding="utf-8"
    )
    env = (tmp_path / ".env").as_posix()
    bon = _sh(build_verification_cmd(env, "TAG=1.27\n", "env_compose"))
    assert analyser_ecriture(bon.stdout).validation == "ok", bon.stderr
    mauvais = _sh(build_verification_cmd(env, "AUTRE=1\n", "env_compose"))
    assert analyser_ecriture(mauvais.stderr).validation == "echec"
    assert "TAG manquant" in mauvais.stderr


# ============================================================================
#                              VERSIONS .bak
# ============================================================================
def test_la_lecture_liste_les_copies():
    sortie = (
        "TAILLE|4\nSHA|x\nINSCRIPTIBLE|oui\n"
        "BAK|/s/.env.bak-20261229-101500\n"
        "BAK|/s/.env.bak-20261230-090000-2\n"
        "SAUVEGARDES|2\nDEBUT\nA=1\n"
    )
    lecture = analyser_lecture(sortie)
    assert lecture.sauvegardes == (
        "/s/.env.bak-20261229-101500", "/s/.env.bak-20261230-090000-2",
    )
    assert lecture.contenu == "A=1\n"


@sans_sh
def test_le_script_de_lecture_liste_vraiment_les_copies(tmp_path):
    cible = tmp_path / "compose.yaml"
    cible.write_text("services: {}\n", encoding="utf-8")
    (tmp_path / "compose.yaml.bak-20261229-101500").write_text("a\n", encoding="utf-8")
    (tmp_path / "compose.yaml.bak-pas-une-copie").write_text("b\n", encoding="utf-8")
    lecture = analyser_lecture(_sh(build_lecture_cmd(cible.as_posix())).stdout)
    assert lecture.etat == "ok"
    assert lecture.sauvegardes == ((tmp_path / "compose.yaml.bak-20261229-101500").as_posix(),)


def test_dates_des_copies_au_format_francais_et_tri():
    assert date_sauvegarde("/s/a.bak-20261229-234107") == "29/12/2026 à 23:41:07"
    assert date_sauvegarde("/s/a.bak-20261229-234107-3") == "29/12/2026 à 23:41:07 (n° 3)"
    assert date_sauvegarde("/s/a.bak-rien") == ""
    assert sauvegardes_recentes_d_abord([
        "/s/a.bak-20261229-234107", "/s/a.bak-20261230-000001",
        "/s/a.bak-20261229-234107-2",
    ]) == [
        "/s/a.bak-20261230-000001", "/s/a.bak-20261229-234107-2",
        "/s/a.bak-20261229-234107",
    ]


# ============================================================================
#                           CARACTÈRES PIÈGES
# ============================================================================
def test_pieges_d_un_compose_colle_depuis_le_web():
    texte = "services:\n\tapp:\n    image:\u00a0\u201cnginx\u201d\n"
    pieges = caracteres_pieges(texte, "/opt/stacks/a/compose.yaml")
    natures = {p.nature for p in pieges}
    assert "espace insécable" in natures
    assert "guillemet typographique" in natures
    assert any("tabulation" in n for n in natures)
    assert corriger_pieges(texte, "/opt/stacks/a/compose.yaml") == (
        "services:\n  app:\n    image: \"nginx\"\n"
    )


def test_un_commentaire_francais_n_est_pas_un_piege():
    texte = "# L\u2019application écoute\u00a0: 8080\nPORT=8080\n"
    assert caracteres_pieges(texte, "/opt/stacks/a/.env") == []


def test_espace_en_fin_de_ligne_d_un_env():
    pieges = caracteres_pieges("MOT=secret  \nAUTRE=1\n", "/opt/stacks/a/.env")
    assert [(p.ligne, p.nature) for p in pieges] == [
        (0, "espace en fin de ligne (gardée par certains programmes)")
    ]
    assert corriger_pieges("MOT=secret  \nAUTRE=1\n", "/opt/stacks/a/.env") == (
        "MOT=secret\nAUTRE=1\n"
    )
    # Hors .env, une espace finale n'est pas signalée.
    assert caracteres_pieges("cle = 1  \n", "/etc/app.ini") == []


def test_le_francais_des_valeurs_n_est_pas_un_piege():
    texte = (
        "services:\n  app:\n    labels:\n"
        "      titre: \"L\u2019atelier d\u2019Anne\u00a0: ouvert \u2013 lundi\"\n"
        "    command: sh -c 'echo ok'  # l\u2019essai\u00a0!\n"
    )
    assert caracteres_pieges(texte, "/opt/stacks/a/compose.yaml") == []


def test_un_bloc_litteral_yaml_garde_ses_tabulations():
    texte = "configs:\n  script:\n    content: |\n      a\tb\n      \tc\u2019est\u00a0: \u201cx\u201d\nautre:\n\tcle: 1\n"
    pieges = caracteres_pieges(texte, "/s/compose.yaml")
    # Seule la tabulation HORS du bloc (ligne 7) est signalée.
    assert [(p.ligne, p.colonne) for p in pieges] == [(6, 0)]


def test_un_fichier_de_texte_libre_ne_signale_que_les_invisibles():
    texte = "\u201cBonjour\u201d \u2013 l\u2019\u00e9quipe\u200b\n"
    pieges = caracteres_pieges(texte, "/srv/site/README.md")
    assert [p.nature for p in pieges] == ["caractère invisible"]


def test_tiret_typographique_d_une_liste_ou_d_une_option():
    pieges = caracteres_pieges("cmd:\n  \u2013 \u2013force\n", "/s/compose.yml")
    assert [(p.ligne, p.colonne) for p in pieges] == [(1, 2), (1, 4)]


def test_caracteres_invisibles_signales_meme_en_commentaire():
    pieges = caracteres_pieges("\ufeff# titre\nA=1\u200b\n", "/s/.env")
    assert len(pieges) == 2
    assert corriger_pieges("\ufeff# titre\nA=1\u200b\n", "/s/.env") == "# titre\nA=1\n"


def test_resume_des_pieges_lisible():
    texte = "a:\u00a01\nb:\u00a02\nc: \u201cx\u201d\n"
    resume = resume_pieges(caracteres_pieges(texte, "/s/compose.yml"))
    assert "2 × espace insécable (lignes 1, 2)" in resume
    assert "2 × guillemet typographique (ligne 3)" in resume


# ============================================================================
#                          REDÉMARRER LA STACK
# ============================================================================
def test_redemarrage_sans_conteneur_laisse_compose_choisir_ses_fichiers():
    # Pas de -f : compose.override.yaml reste pris en compte.
    assert build_redemarrage_stack_cmd("/opt/stacks/mon app/docker-compose.yml") == (
        "cd '/opt/stacks/mon app' && docker compose up -d --wait --wait-timeout 120"
    )
    assert build_redemarrage_stack_cmd("/opt/stacks/vault/.env") == (
        "cd /opt/stacks/vault && docker compose up -d --wait --wait-timeout 120"
    )


def test_redemarrage_reprend_le_projet_et_les_fichiers_des_conteneurs():
    # Stack Portainer : dossier numéroté, projet « nextcloud », deux fichiers.
    lecture = build_projet_stack_cmd("/data/compose/12/docker-compose.yml")
    assert "label=com.docker.compose.project.working_dir=/data/compose/12" in lecture
    projet, fichiers = analyser_projet_stack(
        "nextcloud|/data/compose/12/docker-compose.yml,/data/compose/12/o.yml\n" * 2
    )
    cmd = build_redemarrage_stack_cmd("/data/compose/12/docker-compose.yml", projet, fichiers)
    assert "--project-name nextcloud" in cmd
    assert "-f /data/compose/12/docker-compose.yml -f /data/compose/12/o.yml" in cmd
    assert "--project-directory /data/compose/12" in cmd
    assert cmd.endswith("up -d --wait --wait-timeout 120")
    assert analyser_projet_stack("") == ("", "")


def test_deux_projets_dans_un_dossier_bloquent_le_redemarrage():
    with pytest.raises(ErreurEdition):
        analyser_projet_stack("a|/s/compose.yaml\nb|/s/compose.yaml\n")


def test_les_nouvelles_commandes_ont_leur_fixture():
    from core.fake_fixtures import FIXTURES

    def resoudre(cmd):
        for motif, spec, _code in FIXTURES:
            if re.search(motif, cmd):
                return spec
        return None

    assert resoudre(build_verification_cmd(
        "/opt/stacks/a/compose.yaml", "services: {}\n", "compose"
    )).startswith("VALIDATION|")
    assert resoudre(build_redemarrage_stack_cmd("/opt/stacks/a/compose.yaml"))
    assert resoudre(build_redemarrage_stack_cmd("/opt/stacks/a/.env"))
    assert resoudre(build_redemarrage_stack_cmd(
        "/opt/stacks/a/compose.yaml", "a", "/opt/stacks/a/compose.yaml"
    ))
    # Lecture du projet : réponse vide (aucun conteneur), donc repli sûr.
    assert resoudre(build_projet_stack_cmd("/opt/stacks/a/compose.yaml")) == ""
