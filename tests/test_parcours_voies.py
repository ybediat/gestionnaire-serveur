"""tests/test_parcours_voies.py — Parcours à embranchement (choix de voie, 12/10/2026).

Un parcours peut proposer en tête un choix entre plusieurs voies ; seules les
étapes de la voie choisie s'affichent et s'exécutent, plus le tronc commun. Le
choix est mémorisé par profil (serveur), une voie déjà installée est détectée sans
sudo, et changer de voie ne touche à rien sur le serveur.
"""
from __future__ import annotations

import re

from PySide6.QtCore import QCoreApplication

from core.parcours import (
    Commande,
    DeroulementParcours,
    Embranchement,
    Etape,
    Etat,
    Parcours,
    Voie,
    memoriser_voie,
    pages_fiche,
    voie_memorisee,
)
from core.ssh import CommandResult
from conftest import stream_synchrone

_app = QCoreApplication.instance() or QCoreApplication([])


class _Config:
    """Config minimale avec `voies_parcours`, comme un profil."""

    def __init__(self, voies=None):
        self._d = {"stacks_dir": "/opt/stacks", "backup_dir": "/srv/backups",
                   "voies_parcours": voies if voies is not None else {}}
        self.sauvegardes = 0

    def get(self, key):
        return self._d[key]

    def set(self, key, value):
        self._d[key] = value

    def save(self):
        self.sauvegardes += 1


class _SshSync:
    def __init__(self, reponses=None, defaut=0):
        self._reponses = reponses or []
        self._defaut = defaut
        self.executees: list[str] = []

    def _code(self, cmd):
        for rx, code in self._reponses:
            if re.search(rx, cmd):
                return code
        return self._defaut

    def run_async(self, cmd, on_done, timeout=60, input_data=None):
        self.executees.append(cmd)
        on_done(CommandResult(self._code(cmd), "", "", 0.0))

    def stream(self, cmd, input_data=None, interactif=False):
        self.executees.append(cmd)
        return stream_synchrone("", "", self._code(cmd))


_EMB = Embranchement(
    question="Pour qui ?",
    voies=(
        Voie("vpn", "VPN seul", "Pour vous seul.", detection="docker ps | grep -qx wg-easy"),
        Voie("pangolin", "Pangolin", "Tout-en-un.", detection="docker ps | grep -qx pangolin"),
        Voie("modulaire", "NPM + VPN + Authelia", "À assembler."),
    ),
    recommandee="vpn",
)

_PARCOURS = Parcours(
    "acces", "Accès", "desc",
    (
        Etape("decider", "Décider", "e", type="manuelle"),
        Etape("wg", "WireGuard", "e", voie="vpn", check="test -f /wg",
              commandes=(Commande("echo wg"),)),
        Etape("pango", "Pangolin", "e", voie="pangolin", check="test -f /pango",
              commandes=(Commande("echo pango"),)),
        Etape("npm", "NPM", "e", voie="modulaire", check="test -f /npm",
              commandes=(Commande("echo npm"),)),
        Etape("box", "Contrôler la box", "e", type="manuelle"),
    ),
    embranchement=_EMB,
)


def _moteur(ssh=None, voie=""):
    return DeroulementParcours(_PARCOURS, ssh or _SshSync(), _Config(), user="root",
                               host="srv", voie=voie)


# ============================================================================
#                                VISIBILITÉ
# ============================================================================
def test_sans_voie_seul_le_tronc_commun_est_visible():
    m = _moteur()
    assert [e.etape_id for e in m.etapes_visibles()] == ["decider", "box"]


def test_la_voie_choisie_ajoute_ses_etapes_et_rien_d_autre():
    m = _moteur(voie="pangolin")
    assert [e.etape_id for e in m.etapes_visibles()] == ["decider", "pango", "box"]
    assert not m.etape_visible("wg")
    assert not m.etape_visible("npm")


def test_une_voie_inconnue_vaut_aucune_voie():
    assert _moteur(voie="inexistante").voie == ""


def test_parcours_sans_embranchement_tout_est_visible():
    p = Parcours("t", "T", "d", (Etape("a", "A", "e", voie="x"),))
    m = DeroulementParcours(p, _SshSync(), _Config(), user="root", host="srv")
    assert m.etape_visible("a")


def test_changer_de_voie_emet_et_ne_lance_rien_sur_le_serveur():
    ssh = _SshSync()
    m = _moteur(ssh)
    recues = []
    m.voie_change.connect(recues.append)
    m.choisir_voie("modulaire")
    m.choisir_voie("")
    assert recues == ["modulaire", ""]
    assert ssh.executees == []


# ============================================================================
#                         VÉRIFICATION, EXÉCUTION, PROGRESSION
# ============================================================================
def test_tout_verifier_ne_sonde_que_les_etapes_visibles():
    ssh = _SshSync(defaut=1)
    m = _moteur(ssh, voie="vpn")
    m.verifier_tout()
    assert any("test -f /wg" in c for c in ssh.executees)
    assert not any("/pango" in c or "/npm" in c for c in ssh.executees)


def test_une_etape_d_une_autre_voie_ne_s_execute_jamais():
    ssh = _SshSync(defaut=1)
    m = _moteur(ssh, voie="vpn")
    m.executer("pango")
    assert ssh.executees == []
    assert m.etat("pango") == Etat.NON_VERIFIEE


def test_la_progression_ne_compte_que_les_etapes_visibles():
    m = _moteur(voie="vpn")
    vues = []
    m.progression.connect(lambda fait, total: vues.append((fait, total)))
    m.cocher_manuelle("decider")
    assert vues[-1] == (1, 3)          # decider, wg, box
    m.choisir_voie("")
    assert vues[-1] == (1, 2)          # decider, box


# ============================================================================
#                              DÉTECTION
# ============================================================================
def test_detection_trouve_la_voie_installee_sans_sudo():
    ssh = _SshSync(reponses=[(r"grep -qx pangolin", 0)], defaut=1)
    trouvee = []
    _moteur(ssh).detecter_voie(trouvee.append)
    assert trouvee == ["pangolin"]
    assert all("sudo" not in c for c in ssh.executees)


def test_detection_sans_voie_installee_rend_vide():
    trouvee = []
    _moteur(_SshSync(defaut=1)).detecter_voie(trouvee.append)
    assert trouvee == [""]


# ============================================================================
#                         MÉMORISATION PAR PROFIL
# ============================================================================
def test_memoriser_puis_relire_la_voie():
    config = _Config()
    memoriser_voie(config, _PARCOURS, "pangolin")
    assert voie_memorisee(config, _PARCOURS) == "pangolin"
    assert config.sauvegardes == 1
    memoriser_voie(config, _PARCOURS, "")
    assert voie_memorisee(config, _PARCOURS) == ""


def test_memoriser_ne_modifie_jamais_le_dict_en_place():
    """La valeur par défaut du profil est partagée : on écrit toujours un nouveau dict."""
    defaut: dict = {}
    config = _Config(voies=defaut)
    memoriser_voie(config, _PARCOURS, "vpn")
    assert defaut == {}


def test_lecture_normalisee_valeurs_inattendues():
    assert voie_memorisee(_Config(voies="pas un dict"), _PARCOURS) == ""
    assert voie_memorisee(_Config(voies={"acces": "supprimee"}), _PARCOURS) == ""

    class _SansCle:
        def get(self, key):
            raise KeyError(key)

    assert voie_memorisee(_SansCle(), _PARCOURS) == ""


# ============================================================================
#                              LECTURE (FICHE)
# ============================================================================
def test_la_fiche_en_lecture_annonce_le_choix_et_nomme_la_voie_de_chaque_page():
    pages = dict(pages_fiche(_PARCOURS))
    assert "Choisir sa voie" in pages["Introduction"]
    assert "Pangolin (Pangolin)" in pages
    assert "*Voie : NPM + VPN + Authelia*" in pages["NPM (NPM + VPN + Authelia)"]


def test_une_etape_partagee_par_deux_voies_s_affiche_dans_chacune():
    p = Parcours("p", "P", "d", (Etape("wg", "WG", "e", voie="vpn, modulaire"),), embranchement=_EMB)
    for voie, attendu in (("vpn", True), ("modulaire", True), ("pangolin", False), ("", False)):
        m = DeroulementParcours(p, _SshSync(), _Config(), user="root", host="srv", voie=voie)
        assert m.etape_visible("wg") is attendu, voie
    titre, corps = pages_fiche(p)[1]
    assert titre == "WG (VPN seul / NPM + VPN + Authelia)"
