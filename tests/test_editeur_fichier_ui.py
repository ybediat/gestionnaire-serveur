"""Comportements d'état du dialogue d'édition, avec SSH différé."""
from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

import ui.editeur_fichier as editeur


class _SshDiffere:
    def __init__(self):
        self.appels = []

    def is_connected(self):
        return True

    def run_async(self, cmd, callback, **kwargs):
        self.appels.append((cmd, callback, kwargs))


def _resultat(stdout="", stderr="", code=0):
    return SimpleNamespace(stdout=stdout, stderr=stderr, exit_code=code)


def _sortie_fichier(
    contenu="abc\n", liens=1, validateur="", disponible=False
):
    ligne_validateur = (
        f"VALIDATEUR|{validateur}|{'oui' if disponible else 'non'}\n"
        if validateur
        else ""
    )
    return (
        ligne_validateur
        + f"TAILLE|{len(contenu.encode('utf-8'))}\n"
        "SHA|empreinte\n"
        "INSCRIPTIBLE|oui\n"
        "DOSSIER_INSCRIPTIBLE|oui\n"
        "PROPRIETAIRE|oui\n"
        f"LIENS|{liens}\n"
        "SAUVEGARDES|2\n"
        "DEBUT\n"
        f"{contenu}"
    )


def _ouvrir(
    dialogue,
    ssh,
    chemin="/srv/apps/outil/config.ini",
    contenu="abc\n",
    validateur="",
    disponible=False,
):
    dialogue._champ_chemin.setText(chemin)
    dialogue._ouvrir()
    _, callback, _ = ssh.appels[-1]
    callback(
        _resultat(
            _sortie_fichier(
                contenu,
                validateur=validateur,
                disponible=disponible,
            )
        )
    )


def test_tab_complete_jusqu_au_prochain_taquet(qapp):
    zone = editeur._ZoneEdition()
    zone.setPlainText("ab")
    zone.moveCursor(QTextCursor.End)

    QTest.keyClick(zone, Qt.Key_Tab)

    assert zone.toPlainText() == "ab  "
    zone.deleteLater()


def test_tab_et_maj_tab_indentent_une_selection_multiligne(qapp):
    zone = editeur._ZoneEdition()
    original = "un\n  deux\ntrois"
    zone.setPlainText(original)
    curseur = zone.textCursor()
    curseur.setPosition(0)
    curseur.setPosition(len("un\n  deux"), QTextCursor.KeepAnchor)
    zone.setTextCursor(curseur)

    QTest.keyClick(zone, Qt.Key_Tab)
    assert zone.toPlainText() == "    un\n      deux\ntrois"

    QTest.keyClick(zone, Qt.Key_Tab, Qt.ShiftModifier)
    assert zone.toPlainText() == original
    zone.deleteLater()


def test_maj_tab_desindente_la_ligne_courante_sans_selection(qapp):
    zone = editeur._ZoneEdition()
    zone.setPlainText("    cle: valeur")
    zone.moveCursor(QTextCursor.End)

    QTest.keyClick(zone, Qt.Key_Tab, Qt.ShiftModifier)

    assert zone.toPlainText() == "cle: valeur"
    zone.deleteLater()


def test_le_badge_indique_un_validateur_disponible(qapp):
    ssh = _SshDiffere()
    dialogue = editeur.EditeurFichier(None, ssh)
    _ouvrir(
        dialogue,
        ssh,
        chemin="/srv/apps/outil/config.json",
        validateur="json",
        disponible=True,
    )

    assert dialogue._badge_validateur.isHidden() is False
    assert dialogue._badge_validateur.text() == "● Validateur disponible — JSON"
    assert editeur.COLORS["success_log"] in dialogue._badge_validateur.styleSheet()
    dialogue.deleteLater()


def test_le_badge_indique_un_validateur_indisponible_sans_bloquer(qapp):
    ssh = _SshDiffere()
    dialogue = editeur.EditeurFichier(None, ssh)
    _ouvrir(
        dialogue,
        ssh,
        chemin="/srv/apps/outil/compose.yaml",
        validateur="compose",
        disponible=False,
    )

    assert "Validateur indisponible — Docker Compose" in (
        dialogue._badge_validateur.text()
    )
    assert editeur.COLORS["warning"] in dialogue._badge_validateur.styleSheet()
    assert "n'empêchera pas" in dialogue._badge_validateur.toolTip()
    dialogue.deleteLater()


def test_un_echec_de_validation_peut_etre_explicitement_ignore(
    qapp, monkeypatch
):
    monkeypatch.setattr(editeur, "confirm_action", lambda *_a, **_k: True)
    questions = []

    def accepter(_parent, titre, message, *_args):
        questions.append((titre, message))
        return QMessageBox.Yes

    monkeypatch.setattr(editeur.QMessageBox, "question", accepter)
    ssh = _SshDiffere()
    dialogue = editeur.EditeurFichier(None, ssh)
    _ouvrir(
        dialogue,
        ssh,
        chemin="/srv/apps/outil/config.json",
        validateur="json",
        disponible=True,
    )
    dialogue._zone.setPlainText('{"incomplet":\n')

    dialogue._enregistrer()
    premiere_commande, premier_rappel, _ = ssh.appels[-1]
    assert "python3 -m json.tool" in premiere_commande

    premier_rappel(
        _resultat(
            stderr="VALIDATION|json|echec\nExpecting value: line 2 column 1\n",
            code=9,
        )
    )

    assert questions[-1][0] == "Configuration invalide"
    assert "Expecting value" in questions[-1][1]
    assert len(ssh.appels) == 3
    commande_forcee, rappel_force, _ = ssh.appels[-1]
    assert "python3 -m json.tool" not in commande_forcee
    assert "VALIDATION|" not in commande_forcee

    rappel_force(_resultat("ROTATION|0|0\nECRIT|/srv/apps/outil/config.json\n"))
    assert dialogue._est_modifie() is False
    dialogue.deleteLater()


def test_une_lecture_verrouille_le_dialogue_et_capture_son_chemin(qapp):
    ssh = _SshDiffere()
    dialogue = editeur.EditeurFichier(None, ssh)
    dialogue._champ_chemin.setText("/srv/apps/outil/a.ini")

    dialogue._ouvrir()

    assert dialogue._busy is True
    assert dialogue._champ_chemin.isEnabled() is False
    assert dialogue._btn_fermer.isEnabled() is False
    dialogue._ouvrir()  # une seconde requête ne part pas pendant la première
    assert len(ssh.appels) == 1

    # Même une modification programmatique ne change pas la cible capturée.
    dialogue._champ_chemin.setText("/srv/apps/outil/b.ini")
    ssh.appels[0][1](_resultat(_sortie_fichier()))

    assert dialogue._busy is False
    assert dialogue._chemin == "/srv/apps/outil/a.ini"
    assert dialogue._champ_chemin.text() == "/srv/apps/outil/a.ini"
    dialogue.deleteLater()


def test_changer_le_champ_chemin_desactive_la_sauvegarde_du_texte_charge(qapp):
    ssh = _SshDiffere()
    dialogue = editeur.EditeurFichier(None, ssh)
    _ouvrir(dialogue, ssh)
    dialogue._zone.setPlainText("modifié\n")
    assert dialogue._btn_enregistrer.isEnabled() is True

    dialogue._champ_chemin.setText("/srv/apps/outil/autre.ini")
    assert dialogue._btn_enregistrer.isEnabled() is False

    dialogue._champ_chemin.setText("/srv/apps/outil/config.ini")
    assert dialogue._btn_enregistrer.isEnabled() is True
    dialogue.deleteLater()


def test_fermer_demande_confirmation_si_le_texte_est_modifie(
    qapp, monkeypatch
):
    ssh = _SshDiffere()
    dialogue = editeur.EditeurFichier(None, ssh)
    _ouvrir(dialogue, ssh)
    dialogue._zone.setPlainText("modifié\n")
    dialogue.show()
    qapp.processEvents()

    monkeypatch.setattr(
        editeur.QMessageBox, "question", lambda *_a, **_k: QMessageBox.No
    )
    dialogue.reject()
    assert dialogue.isVisible() is True
    assert "modifié" in dialogue.windowTitle()

    monkeypatch.setattr(
        editeur.QMessageBox, "question", lambda *_a, **_k: QMessageBox.Yes
    )
    dialogue.reject()
    assert dialogue.isVisible() is False
    dialogue.deleteLater()


def test_un_lien_physique_est_signale_dans_le_bandeau(qapp):
    ssh = _SshDiffere()
    dialogue = editeur.EditeurFichier(None, ssh)
    dialogue._champ_chemin.setText("/srv/apps/outil/config.ini")
    dialogue._ouvrir()
    ssh.appels[-1][1](_resultat(_sortie_fichier(liens=3)))

    assert dialogue._prudence.isHidden() is False
    assert "3 liens physiques" in dialogue._prudence.text()
    dialogue.deleteLater()


def test_le_serveur_peut_refuser_un_parent_symbolique_hors_racine(
    qapp, monkeypatch
):
    erreurs = []
    monkeypatch.setattr(
        editeur,
        "show_error",
        lambda _parent, titre, message: erreurs.append((titre, message)),
    )
    ssh = _SshDiffere()
    dialogue = editeur.EditeurFichier(
        None, ssh, racine_autorisee="/srv/apps/outil"
    )
    dialogue._champ_chemin.setText("/srv/apps/outil/lien/config.ini")
    dialogue._ouvrir()
    assert "realpath -e" in ssh.appels[-1][0]
    ssh.appels[-1][1](_resultat("HORS_RACINE|/etc/config.ini\n"))

    assert dialogue._charge is False
    assert erreurs and erreurs[-1][0] == "Sortie du stockage refusée"
    dialogue.deleteLater()


def test_l_enregistrement_verrouille_le_dialogue_et_nettoie_l_etat_sale(
    qapp, monkeypatch
):
    monkeypatch.setattr(editeur, "confirm_action", lambda *_a, **_k: True)
    ssh = _SshDiffere()
    dialogue = editeur.EditeurFichier(
        None, ssh, racine_autorisee="/srv/apps/outil"
    )
    _ouvrir(dialogue, ssh)
    dialogue._zone.setPlainText("nouveau\n")

    dialogue._enregistrer()

    assert len(ssh.appels) == 2
    assert dialogue._busy is True
    assert dialogue._zone.isReadOnly() is True
    assert dialogue._btn_fermer.isEnabled() is False
    assert ssh.appels[-1][0].count("realpath -e") >= 4

    ssh.appels[-1][1](
        _resultat(
            "ROTATION|0|0\n"
            "SAUVEGARDE|/srv/apps/outil/config.ini.bak-20260912-120000\n"
            "ECRIT|/srv/apps/outil/config.ini\n"
        )
    )

    assert dialogue._busy is False
    assert dialogue._est_modifie() is False
    assert dialogue._btn_enregistrer.isEnabled() is False
    dialogue.deleteLater()


# ============================================================================
#                       Ajouts du 30/12/2026
# ============================================================================
def _sortie_avec_copies(contenu, copies=(), sha="empreinte", validateur="", disponible=False):
    lignes = "".join(f"BAK|{c}\n" for c in copies)
    sortie = _sortie_fichier(contenu, validateur=validateur, disponible=disponible)
    sortie = sortie.replace("SHA|empreinte\n", f"SHA|{sha}\n")
    return sortie.replace("SAUVEGARDES|2\n", lignes + f"SAUVEGARDES|{len(copies)}\n")


def test_une_espace_insecable_n_est_ni_perdue_ni_prise_pour_une_modification(qapp):
    ssh = _SshDiffere()
    dialogue = editeur.EditeurFichier(None, ssh)
    _ouvrir(dialogue, ssh, contenu="cle:\u00a0valeur\n")

    assert dialogue._est_modifie() is False
    assert "\u00a0" in dialogue._zone.texte()
    dialogue._actualiser_pieges()
    assert dialogue._bandeau_pieges.isHidden() is False
    assert "espace insécable" in dialogue._texte_pieges.text()

    dialogue._corriger_pieges()
    assert dialogue._zone.texte() == "cle: valeur\n"
    assert dialogue._bandeau_pieges.isHidden() is True
    assert dialogue._est_modifie() is True
    dialogue.deleteLater()


def test_aller_a_pose_le_curseur_sur_la_ligne_de_l_image(qapp):
    ssh = _SshDiffere()
    dialogue = editeur.EditeurFichier(None, ssh, aller_a="IMAGE: nginx")
    _ouvrir(
        dialogue, ssh, chemin="/opt/stacks/web/compose.yaml",
        contenu="services:\n  web:\n    image:  nginx:1.27\n",
    )
    curseur = dialogue._zone.textCursor()
    assert curseur.blockNumber() == 2
    assert curseur.positionInBlock() == 4
    dialogue.deleteLater()


def test_aller_a_un_numero_de_ligne(qapp):
    ssh = _SshDiffere()
    dialogue = editeur.EditeurFichier(None, ssh, aller_a=2)
    _ouvrir(dialogue, ssh, contenu="un\ndeux\ntrois\n")
    assert dialogue._zone.textCursor().blockNumber() == 1
    dialogue.deleteLater()


def test_un_compose_enregistre_propose_de_redemarrer_la_stack(qapp, monkeypatch):
    monkeypatch.setattr(editeur, "confirm_action", lambda *_a, **_k: True)
    evenements = []
    services = SimpleNamespace(evenement=lambda *a: evenements.append(a))
    ssh = _SshDiffere()
    dialogue = editeur.EditeurFichier(None, ssh, services=services)
    _ouvrir(
        dialogue, ssh, chemin="/opt/stacks/web/compose.yaml",
        contenu="services: {}\n", validateur="compose", disponible=True,
    )
    assert dialogue._btn_verifier.isHidden() is False
    assert dialogue._btn_appliquer.isHidden() is True

    dialogue._zone.setPlainText("services:\n  web:\n    image: nginx:1.28\n")
    dialogue._enregistrer()
    ssh.appels[-1][1](_resultat(
        "VALIDATION|compose|ok\nROTATION|0|0\n"
        "SAUVEGARDE|/opt/stacks/web/compose.yaml.bak-20261230-001500\n"
        "ECRIT|/opt/stacks/web/compose.yaml\n"
    ))
    assert dialogue.a_enregistre is True
    assert dialogue._btn_appliquer.isHidden() is False
    assert dialogue._btn_versions.isHidden() is False  # la copie vient d'être créée

    dialogue._redemarrer_stack()
    # 1er temps : lire le projet Compose des conteneurs du dossier.
    lecture, rappel_lecture, _ = ssh.appels[-1]
    assert "com.docker.compose.project.working_dir=/opt/stacks/web" in lecture
    rappel_lecture(_resultat(
        "web|/opt/stacks/web/compose.yaml,/opt/stacks/web/compose.override.yaml\n"
    ))
    # 2e temps : la commande vise CE projet, avec tous ses fichiers.
    commande, rappel, options = ssh.appels[-1]
    assert "--project-name web" in commande
    assert "-f /opt/stacks/web/compose.override.yaml" in commande
    assert "up -d --wait" in commande
    assert options.get("timeout", 0) >= 600
    rappel(_resultat("", code=0))
    assert dialogue._btn_appliquer.isHidden() is True
    assert evenements[-1][2] == "reussite"
    # Ni commande brute ni sortie serveur dans l'historique.
    assert "docker" not in evenements[-1][1] + evenements[-1][3]
    dialogue.deleteLater()


def test_verifier_ramene_l_erreur_a_sa_ligne(qapp, monkeypatch):
    erreurs = []
    monkeypatch.setattr(editeur, "show_error", lambda _p, t, m: erreurs.append((t, m)))
    ssh = _SshDiffere()
    dialogue = editeur.EditeurFichier(None, ssh)
    _ouvrir(
        dialogue, ssh, chemin="/opt/stacks/web/compose.yaml",
        contenu="services:\n  web:\n    image: nginx\n", validateur="compose",
        disponible=True,
    )
    dialogue._verifier()
    commande, rappel, options = ssh.appels[-1]
    assert "gs-edition-verification" in commande
    assert options["resume"].startswith("vérification de")
    rappel(_resultat(
        stderr="VALIDATION|compose|echec\nyaml: line 3: mapping values are not allowed\n",
        code=9,
    ))
    assert dialogue._zone.textCursor().blockNumber() == 2
    assert erreurs and "ligne 3" in erreurs[-1][1]
    assert dialogue.a_enregistre is False
    dialogue.deleteLater()


def test_un_fichier_change_entre_temps_garde_mes_changements(qapp, monkeypatch):
    monkeypatch.setattr(editeur, "confirm_action", lambda *_a, **_k: True)
    infos = []
    monkeypatch.setattr(
        editeur.QMessageBox, "information", lambda _p, t, m: infos.append((t, m))
    )
    ssh = _SshDiffere()
    dialogue = editeur.EditeurFichier(None, ssh)
    base = "a=1\nb=2\nc=3\nd=4\ne=5\n"
    _ouvrir(dialogue, ssh, contenu=base)
    dialogue._zone.setPlainText("a=MIEN\nb=2\nc=3\nd=4\ne=5\n")

    dialogue._enregistrer()
    ssh.appels[-1][1](_resultat(stderr="CHANGE|autre\n", code=3))
    # Relecture automatique de la version du serveur.
    commande, rappel, _ = ssh.appels[-1]
    assert "gs-edition-lecture" in commande
    rappel(_resultat(_sortie_avec_copies(
        "a=1\nb=2\nc=3\nd=4\ne=SERVEUR\n", sha="nouvelle"
    )))

    assert dialogue._zone.texte() == "a=MIEN\nb=2\nc=3\nd=4\ne=SERVEUR\n"
    assert dialogue._sha == "nouvelle"
    assert dialogue._reference == "a=1\nb=2\nc=3\nd=4\ne=SERVEUR\n"
    assert infos and "reportés" in infos[-1][1]
    assert dialogue._btn_enregistrer.isEnabled() is True
    dialogue.deleteLater()


def test_les_versions_precedentes_sont_listees_de_la_plus_recente(qapp):
    ssh = _SshDiffere()
    dialogue = editeur.EditeurFichier(None, ssh)
    dialogue._champ_chemin.setText("/srv/apps/outil/config.ini")
    dialogue._ouvrir()
    ssh.appels[-1][1](_resultat(_sortie_avec_copies("abc\n", copies=(
        "/srv/apps/outil/config.ini.bak-20261228-100000",
        "/srv/apps/outil/config.ini.bak-20261229-100000",
    ))))
    assert dialogue._btn_versions.isHidden() is False

    versions = editeur._DialogueVersions(
        dialogue, ssh, dialogue._sauvegardes, "abc\n"
    )
    assert versions._liste.item(0).text() == "29/12/2026 à 10:00:00"
    commande, rappel, _ = ssh.appels[-1]
    assert "config.ini.bak-20261229-100000" in commande
    rappel(_resultat(_sortie_avec_copies("ancien\n")))
    assert versions._btn_reprendre.isEnabled() is True
    versions._reprendre()
    assert versions.contenu_choisi == "ancien\n"
    versions.deleteLater()
    dialogue.deleteLater()


def test_tout_remplacer_reste_annulable(qapp):
    zone = editeur._ZoneEdition()
    zone.setPlainText("image: app:1\nautre: app:1\n")
    barre = editeur._BarreRecherche(zone)
    barre.champ.setText("APP:1")
    barre.remplacement.setText("app:2")
    assert barre.tout_remplacer() == 2
    assert zone.texte() == "image: app:2\nautre: app:2\n"
    zone.undo()
    assert zone.texte() == "image: app:1\nautre: app:1\n"
    barre.deleteLater()
    zone.deleteLater()
