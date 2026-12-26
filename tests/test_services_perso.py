"""Tests de la brique 07 (Mes services) — logique pure, sans widgets Qt.

Couvre : le round-trip charger/enregistrer, la validation (id dupliqué, variable
inconnue, commande interdite → messages), le rendu de commande (variables +
formats Docker préservés), le chemin de sauvegarde, et la logique « étape finale
toujours exécutée ».
"""
import re

import pytest

from core.services_perso import (
    BoutonDef,
    RoutineDef,
    SauvegardeDef,
    ServiceDef,
    charger,
    chemin_sauvegarde,
    enregistrer,
    etapes_executees,
    render_command,
    valider,
)


class _FakeConfig:
    """Config minimale : juste ce que `chemin_sauvegarde` interroge."""

    def __init__(self, backup_dir="/srv/backups", **values):
        self._backup_dir = backup_dir
        self._values = values

    def get(self, key):
        if key == "backup_dir":
            return self._backup_dir
        if key in self._values:
            return self._values[key]
        raise KeyError(key)


def _service_demo() -> ServiceDef:
    return ServiceDef(
        id="glance",
        nom="Glance",
        conteneur="glance",
        boutons=[
            BoutonDef("Bonjour", "echo bonjour depuis {conteneur}"),
            BoutonDef("Redémarrer", "docker restart {conteneur}", danger=True),
        ],
        routines=[
            RoutineDef("Démo", ["echo un", "echo deux"], etape_finale="echo fin"),
        ],
        sauvegarde=SauvegardeDef(
            "docker exec {conteneur} tar cf - /app | gzip > {fichier}", ".tar.gz"
        ),
    )


# ------------------------------------------------------------- round-trip JSON
def test_round_trip_charger_enregistrer(tmp_path):
    path = str(tmp_path / "services.json")
    services = [_service_demo()]
    enregistrer(path, services)
    recharges = charger(path)
    assert recharges == services


def test_charger_fichier_absent_donne_liste_vide(tmp_path):
    assert charger(str(tmp_path / "absent.json")) == []


# -------------------------------------------------------------------- valider
def test_valider_service_correct_sans_erreur():
    assert valider([_service_demo()]) == []


def test_valider_id_duplique():
    a = _service_demo()
    b = _service_demo()
    erreurs = valider([a, b])
    assert any("unique" in e for e in erreurs)


def test_valider_variable_inconnue():
    service = ServiceDef(
        id="x", nom="X", conteneur="c",
        boutons=[BoutonDef("Test", "echo {truc}")],
    )
    erreurs = valider([service])
    assert any("truc" in e and "inconnue" in e for e in erreurs)


def test_valider_commande_interdite():
    service = ServiceDef(
        id="x", nom="X", conteneur="c",
        boutons=[BoutonDef("Nettoyer", "docker system prune -a")],
    )
    erreurs = valider([service])
    assert any("docker system prune" in e for e in erreurs)


def test_valider_rm_recursif_interdit():
    service = ServiceDef(
        id="x", nom="X", conteneur="c",
        boutons=[BoutonDef("Vider", "rm -rf /tmp/cache")],
    )
    assert any("rm -r" in e for e in valider([service]))


def test_valider_sauvegarde_sans_fichier():
    service = ServiceDef(
        id="x", nom="X", conteneur="c",
        sauvegarde=SauvegardeDef("docker exec {conteneur} tar cf - /app"),
    )
    assert any("{fichier}" in e for e in valider([service]))


def test_valider_id_non_slug():
    service = ServiceDef(id="Mon Service", nom="X", conteneur="c")
    assert any("slug" in e for e in valider([service]))


# ---------------------------------------------------------------- render_command
def test_render_command_remplace_les_variables():
    ctx = {"conteneur": "glance", "backup_dir": "/srv/backups", "date": "20260718-120000"}
    rendu = render_command("echo bonjour depuis {conteneur}", ctx)
    assert rendu == "echo bonjour depuis glance"


def test_render_command_preserve_les_formats_docker():
    ctx = {"conteneur": "glance", "backup_dir": "/srv/backups", "date": "d"}
    rendu = render_command("docker inspect --format '{{.State.Running}}' {conteneur}", ctx)
    assert rendu == "docker inspect --format '{{.State.Running}}' glance"


def test_render_command_leve_si_variable_inconnue():
    with pytest.raises(ValueError):
        render_command("echo {inconnu}", {"conteneur": "glance"})


# -------------------------------------------------------------- chemin_sauvegarde
def test_chemin_sauvegarde_format():
    service = _service_demo()
    chemin = chemin_sauvegarde(_FakeConfig(), service, ".tar.gz")
    assert re.fullmatch(
        r"/srv/backups/glance/glance_\d{8}-\d{6}\.tar\.gz", chemin
    )


def test_chemin_sauvegarde_respecte_le_disque_actif():
    service = _service_demo()
    config = _FakeConfig(
        backup_target="disque_externe",
        backup_target_chiffre=True,
        backup_target_source="/dev/mapper/sauvegardes",
        crypt_mount="/mnt/sauvegardes",
    )
    chemin = chemin_sauvegarde(config, service, ".tar.gz")
    assert chemin.startswith("/mnt/sauvegardes/glance/glance_")


# --------------------------------------------------------------- etapes_executees
def test_etapes_executees_sans_echec():
    resultat = etapes_executees(["a", "b", "c"], "fin", echec_a=None)
    assert resultat == ["a", "b", "c", "fin"]


def test_etapes_executees_echec_au_milieu_finale_toujours_la():
    # b (indice 1) échoue → c est sautée, mais l'étape finale est tentée.
    resultat = etapes_executees(["a", "b", "c"], "fin", echec_a=1)
    assert resultat == ["a", "b", "fin"]


def test_etapes_executees_sans_finale():
    resultat = etapes_executees(["a", "b"], "", echec_a=None)
    assert resultat == ["a", "b"]
