"""Voie d'un parcours à embranchement : celle du serveur VISÉ, repérée par
nom OU image (26/12/2026) — sans widgets.

Constat de Yannis : sur un serveur où NPM est installé, le parcours « Accéder à
ses services » partait d'office sur Pangolin. La voie venait du profil de
l'appli (un autre serveur), et le repérage ne connaissait que le nom exact du
conteneur.
"""
from __future__ import annotations

import json

from PySide6.QtCore import QCoreApplication

from core import etat_serveur as es
from core.parcours import (
    CMD_CONTENEURS_IMAGES, DeroulementParcours, Embranchement, Etape, Parcours, Voie,
    charger_parcours, nom_image, voie_installee,
)
from core.ssh import CommandResult
from test_parcours import _Config, _SshSync
from ui.etat_parcours_magasin import MODE_DISTANT, MODE_PROFIL, MagasinEtatParcours

_app = QCoreApplication.instance() or QCoreApplication([])

VOIES = (
    Voie("pangolin", "Pangolin", conteneurs=("pangolin",), images=("fosrl/pangolin",),
         detection="detect-pangolin"),
    Voie("modulaire", "NPM", conteneurs=("nginx-proxy-manager",),
         images=("jc21/nginx-proxy-manager",), detection="detect-npm"),
    Voie("vpn", "VPN", conteneurs=("wg-easy",), images=("wg-easy",), detection="detect-vpn"),
)
PARCOURS = Parcours("acces", "Accès", "d", (Etape("a", "A", "e"),),
                    embranchement=Embranchement("?", VOIES))


# ------------------------------------------------------------- images
def test_nom_image_sans_registre_tag_ni_casse():
    assert nom_image("docker.io/jc21/nginx-proxy-manager:latest") == "jc21/nginx-proxy-manager"
    assert nom_image("JC21/Nginx-Proxy-Manager:2.12.1") == "jc21/nginx-proxy-manager"
    assert nom_image("ghcr.io/wg-easy/wg-easy:15") == "wg-easy/wg-easy"
    assert nom_image("localhost:5000/fosrl/pangolin@sha256:abc") == "fosrl/pangolin"
    assert nom_image("library/nginx:1.27") == "nginx"
    assert nom_image("") == ""


def test_voie_installee_par_nom_ou_par_image():
    assert voie_installee("npm-app-1 jc21/nginx-proxy-manager:latest\n", VOIES) == "modulaire"
    assert voie_installee("nginx-proxy-manager quelconque:1\n", VOIES) == "modulaire"
    assert voie_installee("Pangolin fosrl/pangolin:1.3\n", VOIES) == "pangolin"
    assert voie_installee("vpn-1 ghcr.io/wg-easy/wg-easy:15\n", VOIES) == "vpn"
    # Ordre des voies : la voie modulaire contient aussi wg-easy.
    assert voie_installee("wg wg-easy/wg-easy\nnpm jc21/nginx-proxy-manager\n", VOIES) == "modulaire"
    # Ni un nom voisin ni une image d'un autre éditeur.
    assert voie_installee("npm-pangolin autre/nginx-proxy-manager-fork\n", VOIES) == ""
    assert voie_installee("", VOIES) == ""


def test_le_parcours_reel_repere_par_image():
    parcours = charger_parcours("acces_services")[0]
    images = {v.voie_id: v.images for v in parcours.embranchement.voies}
    assert images["modulaire"] == ("jc21/nginx-proxy-manager",)
    assert images["pangolin"] == ("fosrl/pangolin",)
    assert voie_installee("npm-app-1 jc21/nginx-proxy-manager:2\n",
                          parcours.embranchement.voies) == "modulaire"


# ------------------------------------------------------------- moteur
def _detecter(ssh):
    moteur = DeroulementParcours(PARCOURS, ssh, _Config(), user="root", host="srv", actions={})
    trouve = []
    moteur.detecter_voie(trouve.append)
    return trouve


def test_detection_en_une_lecture():
    ssh = _SshSync(reponses=[(r"\{\{\.Image\}\}", 0, "npm-app-1 jc21/nginx-proxy-manager:2\n", "")])
    assert _detecter(ssh) == ["modulaire"]
    assert [cmd for cmd, _i in ssh.executees] == [CMD_CONTENEURS_IMAGES]


def test_rien_d_installe_pas_de_repli_inutile():
    ssh = _SshSync(reponses=[(r"\{\{\.Image\}\}", 0, "dockge louislam/dockge:1\n", "")], defaut=1)
    assert _detecter(ssh) == [""]
    assert len(ssh.executees) == 1


def test_liste_illisible_repli_sur_les_commandes():
    ssh = _SshSync(reponses=[(r"\{\{\.Image\}\}", 1, "", "permission denied"),
                             (r"detect-npm", 0, "", "")], defaut=1)
    assert _detecter(ssh) == ["modulaire"]
    assert [cmd for cmd, _i in ssh.executees][1:] == ["detect-pangolin", "detect-npm"]


def test_simulation_repond_a_la_lecture():
    from core.ssh import FakeSshService
    res = FakeSshService(None).run(CMD_CONTENEURS_IMAGES)
    assert res.exit_code == 0 and "dockge" in res.stdout
    assert voie_installee(res.stdout, charger_parcours("acces_services")[0].embranchement.voies) == ""


# ------------------------------------------------------------- serveur visé
class _ConfigProfil:
    def __init__(self, **valeurs):
        self.d = {"host": "serveur-appli", "user": "yannis", "port": 22, "etat_parcours": {},
                  "voies_parcours": {"acces": "pangolin"}, **valeurs}

    def get(self, cle):
        return self.d.get(cle)

    def set(self, cle, valeur):
        self.d[cle] = valeur


class _Ssh:
    def __init__(self, reglages):
        contenu = {"format": es.FORMAT, "revision": 3, "id": "abcdef0123456789",
                   "reglages": reglages, "fichiers": {}}
        self.lecture = f"cle_distante=non\n--- etat present\n{json.dumps(contenu)}\n"
        self.ecrits = []

    def is_connected(self):
        return True

    def run_async(self, cmd, on_done, timeout=60, input_data=None, resume=None):
        if es.MARQUEUR_LECTURE in cmd:
            on_done(CommandResult(0, self.lecture, "", 0.0))
        else:
            self.ecrits.append(json.loads(input_data))
            on_done(CommandResult(0, "", "", 0.0))


def test_serveur_de_l_appli_garde_la_cle_du_profil():
    config = _ConfigProfil()
    magasin = MagasinEtatParcours(config)
    magasin.viser("serveur-appli", "yannis", None, False)
    assert magasin.mode == MODE_PROFIL
    assert magasin.voie(PARCOURS) == "pangolin"
    magasin.choisir_voie(PARCOURS, "modulaire")
    assert config.d["voies_parcours"] == {"acces": "modulaire"}


def test_autre_serveur_a_sa_propre_voie_pas_celle_du_profil():
    config = _ConfigProfil()
    ssh = _Ssh({"voies_parcours": {"acces": "modulaire"}, "backup_dir": "/srv"})
    magasin = MagasinEtatParcours(config)
    magasin.viser("bureau", "rsrh", ssh, True)
    assert magasin.mode == MODE_DISTANT
    assert magasin.voie(PARCOURS) == "modulaire"          # pas « pangolin » du profil


def test_autre_serveur_sans_voie_propose_le_choix():
    ssh = _Ssh({"backup_dir": "/srv"})
    magasin = MagasinEtatParcours(_ConfigProfil())
    magasin.viser("bureau", "rsrh", ssh, True)
    assert magasin.voie(PARCOURS) == ""


def test_choix_sur_un_autre_serveur_ecrit_dans_son_fichier():
    config = _ConfigProfil()
    ssh = _Ssh({"voies_parcours": {"demo": "vim"}, "backup_dir": "/srv"})
    magasin = MagasinEtatParcours(config)
    magasin.viser("bureau", "rsrh", ssh, True)
    magasin.choisir_voie(PARCOURS, "modulaire")
    assert magasin.voie(PARCOURS) == "modulaire"          # tout de suite, avant l'écriture
    magasin.envoyer()
    ecrit = ssh.ecrits[-1]["reglages"]
    assert ecrit["voies_parcours"] == {"demo": "vim", "acces": "modulaire"}
    assert ecrit["backup_dir"] == "/srv"                  # le reste tel quel
    assert config.d["voies_parcours"] == {"acces": "pangolin"}   # profil intact
    assert not magasin.attendre()
    # « Changer de voie » : le choix est effacé sur ce serveur.
    magasin.choisir_voie(PARCOURS, "")
    magasin.envoyer()
    assert ssh.ecrits[-1]["reglages"]["voies_parcours"] == {"demo": "vim"}


def test_voies_invalides_ignorees():
    ssh = _Ssh({"voies_parcours": {"acces": 3}})
    magasin = MagasinEtatParcours(_ConfigProfil())
    magasin.viser("bureau", "rsrh", ssh, True)
    assert magasin.voie(PARCOURS) == ""


def test_fichier_parcours_seul_peut_porter_les_voies():
    contenu = {"format": es.FORMAT, "revision": 1, "fichiers": {},
               "reglages": {"etat_parcours": {}, "voies_parcours": {"acces": "vpn"}}}
    assert es.parcours_seul(contenu)
