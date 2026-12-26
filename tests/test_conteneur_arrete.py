"""Conteneur arrêté volontairement ≠ conteneur en mauvaise santé.

Docker passe lui-même la santé à « unhealthy » quand on arrête un conteneur qui
a un HEALTHCHECK : l'appli ne doit plus le signaler comme malade, ni signaler
comme « arrêté sur erreur » un code laissé par un simple `docker stop`.
Importer `modules.sante` charge PySide6 mais n'instancie aucun widget.
"""
from datetime import datetime, timezone

from core.docker_api import (
    ContainerState,
    arret_demande,
    containers_en_difficulte,
    conteneurs_arretes_volontairement,
    date_arret_fr,
    parse_docker_inspect,
)
from modules.sante import build_docker_inspect_cmd, resume_arretes

# Le cas de départ : un Postgres arrêté avec le bouton Arrêter. Docker a laissé
# « unhealthy » dans State.Health et un code 0 (arrêt propre).
_POSTGRES_ARRETE = (
    '/postgres-db-1|0|e5f6|unless-stopped|{"Status":"exited","Running":false,'
    '"ExitCode":0,"OOMKilled":false,"FinishedAt":"2026-11-24T10:12:03.518230411Z",'
    '"Health":{"Status":"unhealthy","FailingStreak":0}}\n'
)


def _etat(status="exited", code=0, oom=False, health="", politique="", erreur=""):
    return ContainerState("x", 0, code, oom, health, status, "", politique, erreur=erreur)


# Démarrage raté au redémarrage du serveur : le disque de données (chiffré) n'est
# pas encore monté, Docker refuse de lancer le conteneur et le laisse à l'arrêt,
# avec un message dans State.Error, malgré `unless-stopped`.
_DEMARRAGE_RATE = (
    '/jellyfin|0|a1a1|unless-stopped|{"Status":"exited","Running":false,'
    '"ExitCode":255,"OOMKilled":false,"Error":"error while creating mount source '
    'path: no such file or directory","FinishedAt":"2026-11-24T06:00:00Z"}\n'
)


# ------------------------------------------------------------- lecture inspect
def test_parse_lit_politique_et_date_d_arret():
    (etat,) = parse_docker_inspect(_POSTGRES_ARRETE)
    assert etat.name == "postgres-db-1"
    assert etat.restart_policy == "unless-stopped"
    assert etat.finished_at.startswith("2026-11-24T10:12:03")
    assert etat.health == "unhealthy"  # valeur brute de Docker, conservée


def test_parse_accepte_encore_l_ancien_format_a_quatre_champs():
    (etat,) = parse_docker_inspect(
        '/x|0|id0|{"Status":"running","ExitCode":0,"OOMKilled":false}\n'
    )
    assert etat.status == "running"
    assert etat.restart_policy == ""


def test_parse_normalise_la_politique():
    (etat,) = parse_docker_inspect(
        '/x|0|id0| Unless-Stopped |{"Status":"exited","ExitCode":1}\n'
    )
    assert etat.restart_policy == "unless-stopped"


def test_commande_demande_la_politique_de_redemarrage():
    assert "{{.HostConfig.RestartPolicy.Name}}|{{json .State}}" in build_docker_inspect_cmd()


# ---------------------------------------------------------- arrêt voulu ou pas
def test_postgres_arrete_n_est_plus_en_mauvaise_sante():
    etats = parse_docker_inspect(_POSTGRES_ARRETE)
    assert containers_en_difficulte(etats) == []
    assert conteneurs_arretes_volontairement(etats) == etats


def test_mauvaise_sante_compte_toujours_quand_il_tourne():
    (_, motif), = containers_en_difficulte([_etat("running", health="unhealthy")])
    assert motif == "en mauvaise santé"


def test_pause_n_est_pas_une_mauvaise_sante():
    # Docker passe aussi la santé à « unhealthy » sur une mise en pause.
    assert containers_en_difficulte([_etat("paused", health="unhealthy")]) == []


def test_codes_d_un_docker_stop_sont_des_arrets_voulus():
    for code in (0, 130, 143):
        assert arret_demande(_etat(code=code, politique="no")), code
        assert containers_en_difficulte([_etat(code=code, politique="no")]) == []


def test_politique_de_relance_prouve_un_arret_manuel():
    # Docker aurait relancé un conteneur `unless-stopped` arrêté tout seul.
    assert arret_demande(_etat(code=1, politique="unless-stopped"))
    assert arret_demande(_etat(code=1, politique="always"))


def test_code_137_seul_ne_prouve_pas_un_arret_voulu():
    # kill -9 ou noyau à court de mémoire (OOMKilled resté faux) : même code.
    (_, motif), = containers_en_difficulte([_etat(code=137, politique="no")])
    assert motif == "arrêté sur erreur (code 137)"
    # Avec une politique de relance, Docker l'aurait relancé : arrêt manuel.
    assert arret_demande(_etat(code=137, politique="unless-stopped"))


def test_demarrage_rate_n_est_jamais_un_arret_voulu():
    etats = parse_docker_inspect(_DEMARRAGE_RATE)
    assert etats[0].erreur.startswith("error while creating mount source")
    assert not arret_demande(etats[0])
    assert conteneurs_arretes_volontairement(etats) == []
    (_, motif), = containers_en_difficulte(etats)
    assert motif == "arrêté sur erreur (code 255)"
    # Même avec un code « propre », une erreur de Docker l'emporte.
    assert not arret_demande(_etat(code=0, politique="always", erreur="échec"))


def test_conteneur_cree_jamais_demarre():
    # Créé mais pas lancé : ni arrêté volontairement, ni en difficulté.
    cree = _etat("created", politique="unless-stopped")
    assert not arret_demande(cree)
    assert containers_en_difficulte([cree]) == []
    assert resume_arretes([cree]) == ""
    # Créé et lancement refusé par Docker (port déjà pris) : signalé.
    rate = _etat("created", code=128, politique="unless-stopped",
                 erreur="port is already allocated")
    assert not arret_demande(rate)
    (_, motif), = containers_en_difficulte([rate])
    assert motif == "n'a pas pu démarrer"


def test_vrai_plantage_reste_signale():
    (_, motif), = containers_en_difficulte([_etat(code=1, politique="no")])
    assert motif == "arrêté sur erreur (code 1)"
    # on-failure arrêté avec un code d'erreur = relances épuisées.
    (_, motif), = containers_en_difficulte([_etat(code=2, politique="on-failure")])
    assert motif == "arrêté sur erreur (code 2)"


def test_manque_de_memoire_jamais_un_arret_voulu():
    etat = _etat(code=137, oom=True, politique="unless-stopped")
    assert not arret_demande(etat)
    (_, motif), = containers_en_difficulte([etat])
    assert motif == "tué (mémoire saturée)"


def test_conteneur_qui_tourne_n_est_pas_arrete():
    assert not arret_demande(_etat("running"))
    assert not arret_demande(_etat("restarting", code=1, politique="always"))


# ------------------------------------------------------------------ affichage
def test_date_d_arret_au_format_francais():
    etat = _etat()
    etat.finished_at = "2026-11-24T10:12:03.518230411Z"
    attendu = (
        datetime(2026, 11, 24, 10, 12, 3, tzinfo=timezone.utc)
        .astimezone().strftime("%d/%m/%Y")
    )
    assert date_arret_fr(etat) == attendu
    etat.finished_at = "0001-01-01T00:00:00Z"  # jamais arrêté
    assert date_arret_fr(etat) == ""
    etat.finished_at = "n'importe quoi"
    assert date_arret_fr(etat) == ""


def test_resume_arretes():
    etats = parse_docker_inspect(_POSTGRES_ARRETE)
    texte = resume_arretes(etats)
    assert texte.startswith("1 arrêté volontairement : postgres-db-1 (depuis le ")
    assert "/2026)" in texte
    assert resume_arretes([_etat("running")]) == ""
    # Au-delà de la limite, seulement le nombre.
    assert resume_arretes([_etat() for _ in range(4)]) == "4 arrêtés volontairement."
