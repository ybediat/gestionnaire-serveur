"""Où la page range l'état des parcours (ui/etat_parcours_magasin.py).

Sans widgets : un QCoreApplication suffit (minuterie, signaux). Le point de
sécurité : sur un AUTRE serveur, seule la clé `etat_parcours` du fichier d'état
change ; tout le reste est réécrit tel quel, et un fichier illisible n'est
jamais écrasé.
"""
from __future__ import annotations

import json

from PySide6.QtCore import QCoreApplication

from core import etat_parcours as ep
from core import etat_serveur as es
from core.ssh import CommandResult
from ui.etat_parcours_magasin import MODE_DISTANT, MODE_PROFIL, MagasinEtatParcours

_app = QCoreApplication.instance() or QCoreApplication([])


class _Config:
    def __init__(self, **valeurs):
        self.d = {"host": "serveur-appli", "user": "yannis", "etat_parcours": {}, **valeurs}

    def get(self, cle):
        return self.d.get(cle)

    def set(self, cle, valeur):
        self.d[cle] = valeur


class _Ssh:
    """Réponses immédiates ; garde les commandes et ce qui passe sur stdin."""

    def __init__(self, lecture: str, code_ecriture: int = 0):
        self.lecture = lecture
        self.code_ecriture = code_ecriture
        self.ecrits: list[tuple[str, str]] = []
        self.connecte = True

    def is_connected(self):
        return self.connecte

    def run_async(self, cmd, on_done, timeout=60, input_data=None, resume=None):
        if es.MARQUEUR_LECTURE in cmd:
            on_done(CommandResult(0, self.lecture, "", 0.0))
        else:
            self.ecrits.append((cmd, input_data))
            on_done(CommandResult(self.code_ecriture, "", "", 0.0))


def _fichier(reglages: dict, fichiers: dict | None = None, revision: int = 4) -> str:
    contenu = {"format": 1, "revision": revision, "id": "abcdef0123456789",
               "ecrit_le": "20/12/2026 10:00", "reglages": reglages,
               "fichiers": fichiers or {}}
    return f"cle_distante=non\n--- etat present\n{json.dumps(contenu)}\n"


def test_meme_hote_mais_autre_compte_ou_port_est_un_autre_serveur():
    magasin = MagasinEtatParcours(_Config(port=22))
    magasin.viser("Serveur-Appli.", "yannis", None, False, port="22")
    assert magasin.mode == MODE_PROFIL                 # casse et point final
    magasin.viser("serveur-appli", "root", None, False)
    assert magasin.mode == MODE_DISTANT                # autre compte
    magasin.viser("serveur-appli", "yannis", None, False, port=2222)
    assert magasin.mode == MODE_DISTANT                # autre port


def test_fichier_absent_ecrit_sans_identifiant_tire_au_sort():
    ssh = _Ssh("cle_distante=non\n--- etat absent\n")
    magasin = MagasinEtatParcours(_Config())
    magasin.viser("machine-neuve", "admin", ssh, True)
    magasin.noter("p", {"a": ep.EN_PLACE}, "2026-12-24T10:00:00Z")
    magasin.envoyer()
    cmd, stdin = ssh.ecrits[0]
    assert cmd == es.build_ecrire_cmd(0)
    ecrit = json.loads(stdin)
    assert "id" not in ecrit and ecrit["fichiers"] == {}
    assert set(ecrit["reglages"]) == {"etat_parcours"}
    assert es.parcours_seul(ecrit)


def test_changements_gardes_par_serveur_et_renvoyes_a_la_reconnexion():
    ssh = _Ssh(_fichier({}))
    magasin = MagasinEtatParcours(_Config())
    magasin.viser("machine-a", "admin", ssh, True)
    ssh.connecte = False
    magasin.viser("machine-a", "admin", ssh, False)
    magasin.noter("p", {"a": ep.EN_PLACE}, "2026-12-24T10:00:00Z")
    magasin.envoyer()                                  # pas de connexion : gardé
    assert ssh.ecrits == []
    # On vise une autre machine : rien n'y part, ni vers A par cette connexion.
    ssh.connecte = True
    magasin.viser("machine-b", "admin", ssh, True)
    assert ssh.ecrits == [] and magasin.etat() == {}
    # Retour sur A : relu puis renvoyé tout de suite, sans attendre un geste.
    magasin.viser("machine-a", "admin", ssh, True)
    assert len(ssh.ecrits) == 1
    assert json.loads(ssh.ecrits[0][1])["reglages"]["etat_parcours"]["p"]["etapes"] == {
        "a": "en_place"}
    assert not magasin.attendre()


def test_serveur_de_l_appli_passe_par_le_profil():
    config = _Config()
    magasin = MagasinEtatParcours(config)
    magasin.viser("serveur-appli", "yannis", None, True)
    assert magasin.mode == MODE_PROFIL
    magasin.noter("p", {"a": ep.EN_PLACE}, "2026-12-24T10:00:00Z")
    magasin.noter("p", {"b": ep.A_FAIRE}, "2026-12-24T10:00:01Z")
    assert config.d["etat_parcours"] == {}            # regroupé : pas encore écrit
    assert magasin.etat()["p"]["etapes"] == {"a": "en_place", "b": "a_faire"}
    magasin.envoyer()
    assert config.d["etat_parcours"]["p"]["etapes"] == {"a": "en_place", "b": "a_faire"}


def test_autre_serveur_ne_change_que_l_etat_des_parcours():
    lecture = _fichier(
        {"backup_dir": "/srv/sauvegardes", "cle_future": [1, 2],
         "etat_parcours": {"q": {"etapes": {"x": "cochee"}}}},
        {"services": {"nextcloud": True}},
    )
    ssh = _Ssh(lecture)
    magasin = MagasinEtatParcours(_Config())
    magasin.viser("192.168.1.60", "admin", ssh, True)
    assert magasin.mode == MODE_DISTANT
    assert magasin.etat() == {"q": {"etapes": {"x": "cochee"}}}
    assert magasin.statut().startswith("État lu sur le serveur le ")

    magasin.noter("p", {"a": ep.EN_PLACE}, "2026-12-24T10:00:00Z")
    magasin.envoyer()
    assert len(ssh.ecrits) == 1
    cmd, stdin = ssh.ecrits[0]
    assert cmd == es.build_ecrire_cmd(4)                 # révision lue : contrôlée
    ecrit = json.loads(stdin)
    assert ecrit["revision"] == 5 and ecrit["id"] == "abcdef0123456789"
    assert ecrit["reglages"]["backup_dir"] == "/srv/sauvegardes"
    assert ecrit["reglages"]["cle_future"] == [1, 2]     # inconnue : gardée telle quelle
    assert ecrit["fichiers"] == {"services": {"nextcloud": True}}
    assert ecrit["reglages"]["etat_parcours"] == {
        "q": {"etapes": {"x": "cochee"}},
        "p": {"etapes": {"a": "en_place"}, "verifie_le": "2026-12-24T10:00:00Z"},
    }
    assert not magasin.attendre()

    # Écriture suivante : révision suivante.
    magasin.noter("p", {"a": ep.A_FAIRE}, "2026-12-24T11:00:00Z")
    magasin.envoyer()
    assert ssh.ecrits[1][0] == es.build_ecrire_cmd(5)


def test_fichier_illisible_jamais_ecrase():
    ssh = _Ssh("cle_distante=non\n--- etat present\n{ pas du json\n")
    magasin = MagasinEtatParcours(_Config())
    magasin.viser("192.168.1.60", "admin", ssh, True)
    magasin.noter("p", {"a": ep.EN_PLACE}, "2026-12-24T10:00:00Z")
    magasin.envoyer()
    assert ssh.ecrits == []
    assert not magasin.enregistre()
    assert "illisible" in magasin.statut()
    # Gardé en mémoire pour l'affichage de la session.
    assert magasin.etat()["p"]["etapes"] == {"a": "en_place"}


def test_etat_invalide_sur_l_autre_serveur_est_ignore():
    ssh = _Ssh(_fichier({"etat_parcours": {"p": {"etapes": {"a": "rm -rf /"}}}}))
    magasin = MagasinEtatParcours(_Config())
    magasin.viser("192.168.1.60", "admin", ssh, True)
    assert magasin.etat() == {}


def test_conflit_relit_puis_reapplique_une_fois():
    ssh = _Ssh(_fichier({}), code_ecriture=es.CODE_CONFLIT)
    magasin = MagasinEtatParcours(_Config())
    magasin.viser("192.168.1.60", "admin", ssh, True)
    magasin.noter("p", {"a": ep.EN_PLACE}, "2026-12-24T10:00:00Z")
    magasin.envoyer()
    # Premier conflit : relecture, nouvel essai ; second conflit : on s'arrête.
    assert len(ssh.ecrits) == 2
    assert "erreur" in magasin.statut()
    assert magasin.etat()["p"]["etapes"] == {"a": "en_place"}   # rien de perdu ici
