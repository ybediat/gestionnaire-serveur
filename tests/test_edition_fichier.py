"""tests/test_edition_fichier.py — éditeur de fichiers (brique 70), sans Qt.

Ce qui se joue ici tient en une phrase : **le contenu du fichier ne doit jamais
partir sur l'entrée standard**, parce que `sudo -S` l'occupe déjà (CLAUDE.md,
« Root, sudo, et l'entrée standard »). D'où les tests de forme sur le script —
heredoc à l'intérieur du `sh -c`, un seul `sudo` en tête — qui verrouillent ce
qu'une simplification bien intentionnée casserait sans que rien ne le dise.

Les autres tests portent sur les quatre gardes du module : empreinte
re-vérifiée, sauvegarde, écriture atomique, droits repris.
"""
import hashlib
import re
import shlex

import pytest

from core.edition_fichier import (
    MARQUEUR_EOF,
    MAX_SAUVEGARDES,
    PLAFOND,
    ErreurEdition,
    analyser_ecriture,
    analyser_lecture,
    build_ecriture_cmd,
    build_lecture_cmd,
    chemin_sauvegarde,
    contenu_ecrit,
    dossier_parent,
    empreinte,
    mode_fichier_neuf,
    motif_prudence,
    nom_validateur,
    normaliser,
    resume_diff,
    resume_ecriture,
    valider_chemin,
    validateur_pour,
)


def script_de(cmd: str) -> str:
    """Le script shell, débarrassé de son enveloppe `sudo sh -c '…'`.

    `shlex.quote` échappe les apostrophes du heredoc (`<<'EOF'` devient
    `<<'"'"'EOF'"'"'`) : chercher le texte brut dans la commande enveloppée ne
    prouverait rien. On désenveloppe donc comme le ferait le shell distant.
    """
    if cmd.startswith("sudo sh -c "):
        return shlex.split(cmd)[3]
    return cmd


TS = "20260906-101500"
CIBLE = "/opt/stacks/wordpress/uploads.ini"
CONTENU = "file_uploads = On\nupload_max_filesize = 256M\n"
SHA = "a" * 64


# ============================================================================
#                                  CHEMINS
# ============================================================================
@pytest.mark.parametrize(
    "mauvais",
    ["", "   ", "stacks/uploads.ini", "./x", "/tmp/a\rb", "/tmp/a\x00b"],
)
def test_un_chemin_relatif_est_refuse(mauvais):
    with pytest.raises(ErreurEdition):
        valider_chemin(mauvais)


def test_le_tilde_est_refuse_avec_son_motif():
    """`~` cité ne s'étend pas, et non cité il désigne le HOME de root.

    Les deux erreurs sont silencieuses à l'écran : on écrirait dans un autre
    fichier que celui affiché. D'où le refus, plutôt qu'une expansion devinée.
    """
    with pytest.raises(ErreurEdition) as erreur:
        valider_chemin("~/stacks/compose.yaml")
    assert "root" in str(erreur.value)


def test_dossier_parent():
    assert dossier_parent("/etc/hosts") == "/etc"
    assert dossier_parent("/hosts") == "/"


def test_le_chemin_est_normalise_avant_envoi_au_serveur():
    assert valider_chemin("/srv/apps/outil/../outil/config") == "/srv/apps/outil/config"


@pytest.mark.parametrize(
    "chemin, identifiant",
    [
        ("/srv/app/config.json", "json"),
        ("/srv/app/compose.yaml", "compose"),
        ("/srv/app/docker-compose.yml", "compose"),
        ("/etc/sudoers", "sudoers"),
        ("/etc/sudoers.d/administrateurs", "sudoers"),
        ("/etc/ssh/sshd_config", "sshd"),
        ("/etc/ssh/sshd_config.d/durcissement.conf", "sshd"),
    ],
)
def test_le_validateur_est_choisi_selon_le_chemin(chemin, identifiant):
    validateur = validateur_pour(chemin)
    assert validateur is not None
    assert validateur.identifiant == identifiant
    assert nom_validateur(identifiant)


def test_un_fichier_ordinaire_n_a_pas_de_validateur():
    assert validateur_pour("/srv/app/config.ini") is None


# ============================================================================
#                                  LECTURE
# ============================================================================
def test_la_commande_de_lecture_porte_son_marqueur_et_cite_le_chemin():
    cmd = build_lecture_cmd("/etc/mon fichier.conf")
    assert "gs-edition-lecture" in cmd
    assert "'/etc/mon fichier.conf'" in cmd
    assert str(PLAFOND) in cmd


def test_la_lecture_verifie_le_chemin_reel_dans_la_racine_autorisee():
    cmd = build_lecture_cmd(
        "/srv/apps/outil/config.ini",
        racine_autorisee="/srv/apps/outil",
    )
    assert "realpath -e" in cmd
    assert "HORS_RACINE|" in cmd
    assert "CHEMIN_REEL|" in cmd
    assert "/srv/apps/outil" in cmd


def test_la_lecture_sonde_le_validateur_adapte_sur_le_serveur():
    json = build_lecture_cmd("/srv/app/config.json")
    assert "command -v python3" in json
    assert "VALIDATEUR|json|oui" in json

    compose = build_lecture_cmd("/srv/app/compose.yaml")
    assert "docker compose version" in compose
    assert "VALIDATEUR|compose|non" in compose

    ordinaire = build_lecture_cmd("/srv/app/config.ini")
    assert "VALIDATEUR|" not in ordinaire


def test_la_lecture_root_a_un_seul_sudo_en_tete():
    """`preparer_sudo` ne réécrit que le `sudo` de DÉBUT (CLAUDE.md)."""
    cmd = build_lecture_cmd(CIBLE, sudo=True)
    assert cmd.startswith("sudo sh -c ")
    assert cmd.count("sudo") == 1


def test_analyser_un_fichier_normal():
    lecture = analyser_lecture(
        "TAILLE|42\nSHA|abc123\nINSCRIPTIBLE|oui\n"
        "DOSSIER_INSCRIPTIBLE|non\nPROPRIETAIRE|non\nLIENS|3\n"
        "SAUVEGARDES|12\nCHEMIN_REEL|/srv/demo/config\n"
        "DEBUT\nligne 1\nligne 2\n"
    )
    assert lecture.etat == "ok"
    assert lecture.taille == 42
    assert lecture.sha == "abc123"
    assert lecture.inscriptible is True
    assert lecture.dossier_inscriptible is False
    assert lecture.proprietaire is False
    assert lecture.nb_liens == 3
    assert lecture.nb_sauvegardes == 12
    assert lecture.chemin_reel == "/srv/demo/config"
    assert lecture.contenu == "ligne 1\nligne 2\n"
    assert lecture.binaire is False


def test_analyser_la_disponibilite_du_validateur():
    lecture = analyser_lecture(
        "VALIDATEUR|json|oui\nTAILLE|3\nSHA|abc\n"
        "INSCRIPTIBLE|oui\nDEBUT\n{}\n"
    )
    assert lecture.validateur == "json"
    assert lecture.validateur_disponible is True

    absent = analyser_lecture("VALIDATEUR|sshd|non\nABSENT|oui\n")
    assert absent.validateur == "sshd"
    assert absent.validateur_disponible is False


def test_une_ligne_du_fichier_qui_ressemble_a_un_entete_reste_du_contenu():
    """Le séparateur `DEBUT` existe précisément pour ce cas.

    Un `.env` peut très bien contenir `SHA|…` ou `DEBUT` : sans séparateur
    franc, l'analyse relirait ces lignes comme des en-têtes et tronquerait le
    fichier à l'affichage — donc à l'enregistrement.
    """
    lecture = analyser_lecture(
        "TAILLE|9\nSHA|vrai\nINSCRIPTIBLE|non\nDEBUT\nSHA|faux\nDEBUT\n"
    )
    assert lecture.sha == "vrai"
    assert lecture.inscriptible is False
    assert lecture.contenu == "SHA|faux\nDEBUT\n"


@pytest.mark.parametrize(
    "sortie, etat",
    [
        ("DOSSIER\n", "dossier"),
        ("ILLISIBLE\n", "illisible"),
        ("LIEN|/vraie/cible\n", "lien"),
        ("HORS_RACINE|/etc/passwd\n", "hors_racine"),
        ("RACINE_INACCESSIBLE|/srv/apps\n", "racine_inaccessible"),
        ("ABSENT|oui\n", "absent"),
        ("TROP_GROS|999999\n", "trop_gros"),
        ("n'importe quoi\n", "erreur"),
    ],
)
def test_les_etats_particuliers(sortie, etat):
    assert analyser_lecture(sortie).etat == etat


def test_absent_dit_si_le_dossier_est_inscriptible():
    assert analyser_lecture("ABSENT|oui\n").inscriptible is True
    assert analyser_lecture("ABSENT|non\n").inscriptible is False


def test_trop_gros_rapporte_la_taille():
    assert analyser_lecture("TROP_GROS|999999\n").taille == 999999


def test_un_binaire_et_un_encodage_douteux_sont_signales():
    """Ni l'un ni l'autre ne s'édite : les rouvrir puis les écrire les abîme."""
    binaire = analyser_lecture("TAILLE|3\nSHA|x\nINSCRIPTIBLE|oui\nDEBUT\na\x00b")
    assert binaire.binaire is True
    douteux = analyser_lecture("TAILLE|3\nSHA|x\nINSCRIPTIBLE|oui\nDEBUT\nca�st")
    assert douteux.encodage_douteux is True


# ============================================================================
#                            FINS DE LIGNE, CONTENU
# ============================================================================
def test_normaliser_ramene_les_fins_de_ligne_windows():
    texte, avait = normaliser("a\r\nb\rc\n")
    assert texte == "a\nb\nc\n"
    assert avait is True


def test_normaliser_ne_touche_pas_un_texte_propre():
    texte, avait = normaliser("a\nb\n")
    assert (texte, avait) == ("a\nb\n", False)


def test_le_contenu_ecrit_finit_par_un_saut_de_ligne_sauf_s_il_est_vide():
    assert contenu_ecrit("abc") == "abc\n"
    assert contenu_ecrit("abc\n\n\n") == "abc\n"
    assert contenu_ecrit("\n\n") == ""


def test_l_empreinte_est_celle_de_sha256sum():
    """Elle sert à re-verrouiller la garde n°1 sans relire le fichier."""
    attendu = hashlib.sha256(b"abc\n").hexdigest()
    assert empreinte("abc") == attendu


# ============================================================================
#                                  ÉCRITURE
# ============================================================================
def test_le_heredoc_est_dans_le_sh_c_pas_sur_l_entree_standard():
    """LE test de la brique : `sudo -S` occupe stdin, le contenu part en argv.

    Si un jour quelqu'un « simplifie » en envoyant le fichier par `input_data`,
    la commande n'aura plus de heredoc et ce test tombera — avant que le mot de
    passe sudo n'aille se faire écrire dans le fichier de l'utilisateur.
    """
    cmd = build_ecriture_cmd(CIBLE, CONTENU, TS, sha_attendu=SHA, sudo=True)
    assert cmd.startswith("sudo sh -c ")
    assert cmd.count("sudo") == 1
    script = script_de(cmd)
    assert f"<<'{MARQUEUR_EOF}'" in script
    assert "upload_max_filesize = 256M" in script


def test_l_ecriture_sauvegarde_puis_deplace():
    """Gardes n°2 et n°3 : copie horodatée d'abord, `mv` atomique ensuite."""
    cmd = build_ecriture_cmd(CIBLE, CONTENU, TS, sha_attendu=SHA)
    assert 'cat -- "$F" > "$B"' in cmd
    assert cmd.index('cat -- "$F" > "$B"') < cmd.index('mv "$T" "$F"')
    # Le temporaire vit dans le MÊME dossier que la cible, sinon `mv` traverse
    # les systèmes de fichiers et cesse d'être atomique.
    assert 'mktemp -- "$D/.gs-edition-' in cmd
    assert "XXXXXXXX" in cmd
    assert "-$$" not in cmd


def test_le_temporaire_est_imprevisible_et_reverifie_avant_son_usage():
    cmd = build_ecriture_cmd(CIBLE, CONTENU, TS, sha_attendu=SHA, sudo=True)
    assert cmd.count("ERREUR|temporaire compromis") == 2
    assert '[ -L "$T" ]' in cmd
    assert 'TI=$(stat -c %d:%i -- "$T"' in cmd
    assert 'stat -c %d:%i -- "$T"' in cmd
    assert cmd.rindex("ERREUR|temporaire compromis") < cmd.index('mv "$T" "$F"')


def test_la_sauvegarde_privee_ne_tente_pas_de_preserver_le_proprietaire():
    """Un membre du groupe peut écrire sans avoir le droit de chown vers root."""
    cmd = build_ecriture_cmd(CIBLE, CONTENU, TS, sha_attendu=SHA)
    assert "umask 077" in cmd
    assert 'cat -- "$F" > "$B"' in cmd
    assert "cp -p" not in cmd
    assert "ERREUR|sauvegarde impossible" in cmd


def test_le_temporaire_reprend_les_metadonnees_avancees_apres_le_contenu():
    cmd = build_ecriture_cmd(CIBLE, CONTENU, TS, sha_attendu=SHA)
    creation = 'cp --reflink=auto -- "$F" "$T"'
    restauration = (
        'cp --attributes-only --preserve=mode,ownership,xattr -- "$F" "$T"'
    )
    assert creation in cmd
    assert restauration in cmd
    assert cmd.index(creation) < cmd.index(f"<<'{MARQUEUR_EOF}'")
    assert cmd.index(restauration) > cmd.index(f"<<'{MARQUEUR_EOF}'")
    assert "ERREUR|metadonnees impossibles" in cmd


@pytest.mark.parametrize(
    "chemin, identifiant, fragment",
    [
        ("/srv/app/config.json", "json", "python3 -m json.tool"),
        ("/srv/app/compose.yaml", "compose", "config --quiet"),
        ("/etc/sudoers", "sudoers", "visudo -cf"),
        ("/etc/ssh/sshd_config", "sshd", "sshd -t -f"),
    ],
)
def test_l_ecriture_valide_le_temporaire_avant_remplacement(
    chemin, identifiant, fragment
):
    cmd = build_ecriture_cmd(
        chemin,
        CONTENU,
        TS,
        sha_attendu=SHA,
        validateur=identifiant,
    )
    assert fragment in cmd
    assert f"VALIDATION|{identifiant}|echec" in cmd
    assert f"VALIDATION|{identifiant}|indisponible" in cmd
    assert cmd.index(fragment) > cmd.index(f"<<'{MARQUEUR_EOF}'")
    assert cmd.index(fragment) < cmd.index('mv "$T" "$F"')


def test_un_validateur_disparu_ne_bloque_pas_l_ecriture():
    cmd = build_ecriture_cmd(
        "/srv/app/config.json",
        CONTENU,
        TS,
        sha_attendu=SHA,
        validateur="json",
    )
    assert "if command -v python3" in cmd
    assert "VALIDATION|json|indisponible" in cmd
    assert cmd.index("VALIDATION|json|indisponible") < cmd.index('mv "$T" "$F"')


def test_l_utilisateur_peut_explicitement_ignorer_la_validation():
    cmd = build_ecriture_cmd(
        "/srv/app/config.json",
        CONTENU,
        TS,
        sha_attendu=SHA,
        validateur="json",
        ignorer_validation=True,
    )
    assert "python3 -m json.tool" not in cmd
    assert "VALIDATION|" not in cmd


def test_l_ecriture_reverifie_deux_fois_le_confinement_reel():
    cmd = build_ecriture_cmd(
        "/srv/apps/outil/config.ini",
        CONTENU,
        TS,
        sha_attendu=SHA,
        racine_autorisee="/srv/apps/outil",
    )
    assert cmd.count("R=/srv/apps/outil") == 2
    assert cmd.count("HORS_RACINE|") >= 2
    assert cmd.count("realpath -e") >= 4
    assert cmd.rindex("HORS_RACINE|") < cmd.index('mv "$T" "$F"')
    assert 'BASE="$F.bak-' in cmd


def test_un_nom_de_sauvegarde_deja_pris_n_est_pas_ecrase():
    cmd = build_ecriture_cmd(CIBLE, CONTENU, TS, sha_attendu=SHA)
    assert "set -C" in cmd
    assert 'I=$((I + 1))' in cmd


def test_la_garde_sha_est_reverifiee_juste_avant_le_mv():
    cmd = build_ecriture_cmd(CIBLE, CONTENU, TS, sha_attendu=SHA)
    assert cmd.count("sha256sum") >= 3  # original, copie, original une seconde fois
    assert cmd.rindex("sha256sum") < cmd.index('mv "$T" "$F"')


def test_une_creation_reverifie_l_absence_juste_avant_le_mv():
    cmd = build_ecriture_cmd(CIBLE, CONTENU, TS, existait=False)
    assert cmd.count("CHANGE|apparu") == 2
    assert cmd.rindex("CHANGE|apparu") < cmd.index('mv "$T" "$F"')


def test_le_temporaire_et_la_copie_sont_nettoyes_si_l_ecriture_echoue():
    cmd = build_ecriture_cmd(CIBLE, CONTENU, TS, sha_attendu=SHA)
    assert "trap nettoyer EXIT" in cmd
    assert "trap 'exit 130' HUP INT TERM" in cmd
    assert 'rm -f -- "$T"' in cmd
    assert 'if [ "$TERMINE" != oui ]' in cmd


def test_analyser_le_bilan_d_ecriture():
    bilan = analyser_ecriture(
        "ROTATION|3|1\nSAUVEGARDE|/etc/demo.bak-20260912-120000-2\nECRIT|/etc/demo\n"
    )
    assert bilan.sauvegarde.endswith("-2")
    assert bilan.sauvegardes_supprimees == 3
    assert bilan.sauvegardes_non_supprimees == 1


def test_analyser_le_bilan_de_validation():
    bilan = analyser_ecriture("VALIDATION|compose|ok\n")
    assert bilan.validateur == "compose"
    assert bilan.validation == "ok"

    echec = analyser_ecriture("VALIDATION|sshd|echec\nerreur ligne 12\n")
    assert echec.validateur == "sshd"
    assert echec.validation == "echec"


def test_un_bilan_de_rotation_ne_peut_pas_annoncer_un_reste_negatif():
    bilan = analyser_ecriture("ROTATION|0|-9\n")
    assert bilan.sauvegardes_non_supprimees == 0


def test_la_rotation_est_bornee_et_arrive_apres_le_remplacement():
    cmd = build_ecriture_cmd(CIBLE, CONTENU, TS, sha_attendu=SHA)
    assert f"N - {MAX_SAUVEGARDES}" in cmd
    assert 'A_SUPPRIMER" -gt 0 ] || A_SUPPRIMER=0' in cmd
    assert cmd.index('mv "$T" "$F"') < cmd.index("A_SUPPRIMER=")
    # Seuls les noms horodatés produits par l'éditeur entrent dans la rotation.
    assert '"$F".bak-[0-9][0-9]' in cmd


def test_l_ecriture_verifie_l_empreinte_avant_de_remplacer():
    """Garde n°1 : on ne remplace pas un fichier qu'on n'a pas lu."""
    cmd = build_ecriture_cmd(CIBLE, CONTENU, TS, sha_attendu=SHA)
    assert "sha256sum" in cmd
    assert SHA in cmd
    assert "CHANGE|" in cmd


def test_un_fichier_neuf_refuse_une_creation_concurrente():
    cmd = build_ecriture_cmd(CIBLE, CONTENU, TS, existait=False)
    assert "sha256sum" not in cmd
    assert "CHANGE|apparu" in cmd


def test_les_droits_sont_repris_pas_inventes():
    """Sans ça, un fichier créé en root est illisible par le conteneur.

    C'est le cas `uploads.ini` de WordPress qui a motivé la brique : le
    conteneur tourne en `www-data`, ni root ni propriétaire.
    """
    existant = build_ecriture_cmd(CIBLE, CONTENU, TS, sha_attendu=SHA, sudo=True)
    assert "--preserve=mode,ownership,xattr" in existant

    neuf = build_ecriture_cmd(CIBLE, CONTENU, TS, existait=False, sudo=True)
    assert 'chmod 644 "$T"' in neuf
    # Le parent, puisque le fichier n'existe pas encore.
    assert 'chown --reference="$D" "$T"' in neuf


def test_un_fichier_neuf_ne_tente_pas_de_chown_sans_root():
    """Un `chown` sans root ferait tomber tout le script (`set -e`)."""
    cmd = build_ecriture_cmd(CIBLE, CONTENU, TS, existait=False)
    assert "chown" not in cmd
@pytest.mark.parametrize(
    "chemin, mode",
    [
        ("/opt/stacks/wp/uploads.ini", "644"),
        ("/opt/stacks/wp/.env", "600"),
        ("/opt/stacks/wp/.htpasswd", "600"),
    ],
)
def test_un_fichier_de_secret_naît_fermé(chemin, mode):
    assert mode_fichier_neuf(chemin) == mode


def test_un_contenu_vide_donne_un_fichier_vide():
    """Un heredoc vide écrirait une ligne blanche, ce qui n'est pas la même chose."""
    cmd = build_ecriture_cmd(CIBLE, "", TS, sha_attendu=SHA)
    assert ': > "$T"' in cmd
    assert MARQUEUR_EOF not in cmd


def test_le_dossier_parent_manquant_est_dit_pas_cree():
    cmd = build_ecriture_cmd(CIBLE, CONTENU, TS, sha_attendu=SHA)
    assert 'if [ ! -d "$D" ]' in cmd
    assert "mkdir" not in cmd


def test_un_contenu_portant_le_marqueur_est_refuse():
    """Il couperait le heredoc en deux, donc le fichier."""
    with pytest.raises(ErreurEdition):
        build_ecriture_cmd(CIBLE, f"a\n{MARQUEUR_EOF}\nb", TS, sha_attendu=SHA)


def test_un_contenu_trop_gros_est_refuse():
    """Le contenu part en argument : au-delà, c'est `ARG_MAX` qui trancherait."""
    with pytest.raises(ErreurEdition):
        build_ecriture_cmd(CIBLE, "x" * (PLAFOND + 1), TS, sha_attendu=SHA)


def test_un_horodatage_invalide_est_refuse():
    with pytest.raises(ErreurEdition):
        build_ecriture_cmd(CIBLE, CONTENU, "hier soir", sha_attendu=SHA)


# ============================================================================
#                        CE QU'ON MONTRE, CE QU'ON TRACE
# ============================================================================
def test_le_diff_montre_les_lignes_changees():
    diff = resume_diff("a\nb\n", "a\nc\n")
    assert "-b" in diff
    assert "+c" in diff


def test_le_diff_dit_quand_rien_ne_change():
    assert resume_diff("a\n", "a\n") == "(aucune modification)"


def test_le_diff_est_borne():
    diff = resume_diff("", "\n".join(str(i) for i in range(500)), limite=10)
    assert len(diff.splitlines()) <= 11
    assert "de plus" in diff


def test_le_resume_de_journal_ne_contient_pas_le_fichier():
    """La commande contient le fichier ; la ligne de journal, non.

    Sans ce résumé, éditer un `.env` afficherait ses mots de passe dans le dock
    Journal — c'est la limite qui avait fait écarter copyparty (brique 69).
    """
    resume = resume_ecriture(CIBLE, "POSTGRES_PASSWORD=tr0p-secret\n")
    assert "tr0p-secret" not in resume
    assert CIBLE in resume
    assert "30 o" in resume


def test_les_fichiers_delicats_sont_signales_pas_bloques():
    """On avertit, on ne bloque pas (décision du 06/09/2026)."""
    assert motif_prudence("/etc/fstab")
    assert motif_prudence("/home/yannis/.ssh/authorized_keys")
    assert motif_prudence("/etc/ssh/sshd_config")
    assert motif_prudence("/opt/stacks/wordpress/uploads.ini") == ""
    # Aucune de ces commandes n'est refusée pour autant.
    assert build_ecriture_cmd("/etc/fstab", "x\n", TS, sha_attendu=SHA)


# ============================================================================
#          NON-RÉGRESSION DU MODE --fake : chaque commande a SA fixture
# ============================================================================
def _resoudre(cmd: str):
    """Reproduit la résolution de FakeSshService : première regex qui matche."""
    from core.fake_fixtures import FIXTURES

    for motif, spec, code in FIXTURES:
        if re.search(motif, cmd):
            return spec, code
    return None, 127


def test_les_commandes_tombent_sur_leur_fixture():
    """Verrouille l'ordre de la table.

    Les deux scripts contiennent `cat`, `printf`, `chmod` et `mv` : plusieurs
    regex génériques plus bas les capteraient s'ils n'étaient pas en tête.
    """
    attendus = {
        build_lecture_cmd(CIBLE): "fichier:edition_lecture.txt",
        build_lecture_cmd(CIBLE, sudo=True): "fichier:edition_lecture.txt",
        build_ecriture_cmd(CIBLE, CONTENU, TS, sha_attendu=SHA): "ECRIT|",
        build_ecriture_cmd(CIBLE, CONTENU, TS, existait=False, sudo=True): "ECRIT|",
    }
    for commande, debut in attendus.items():
        spec, code = _resoudre(commande)
        assert spec is not None, f"aucune fixture pour : {commande.splitlines()[0]}"
        assert spec.startswith(debut), f"mauvaise fixture pour : {commande[:60]}"
        assert code == 0


def test_la_fixture_de_lecture_est_analysable(fixture_texte):
    """Une fixture qui dérive du format réel ferait passer au vert un bug."""
    lecture = analyser_lecture(fixture_texte("edition_lecture.txt"))
    assert lecture.etat == "ok"
    assert lecture.inscriptible is True
    assert "upload_max_filesize" in lecture.contenu
