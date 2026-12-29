"""File unique de la connexion SSH et lectures partagées (29/12/2026)."""
import threading
import time

import pytest

import core.ssh as cs
from core import file_ssh as fs


def _occuper(file, genre, nombre):
    recues = []
    for _ in range(nombre):
        file.demander(genre, lambda: recues.append(1))
    return len(recues)


def test_plafond_de_chaque_genre():
    assert _occuper(fs.FileSsh(), fs.AUTO, 10) == fs.MAX_AUTO
    assert _occuper(fs.FileSsh(), fs.GESTE, 10) == fs.MAX_COMMANDES
    assert _occuper(fs.FileSsh(), fs.LONG, 10) == fs.MAX_LONG


def test_un_clic_trouve_une_place_malgre_suivis_et_sondages():
    file = fs.FileSsh()
    _occuper(file, fs.LONG, 10)
    _occuper(file, fs.AUTO, 10)
    assert _occuper(file, fs.GESTE, 1) == 1
    assert len(file._occupees) <= fs.PLACES


def test_un_clic_passe_devant_les_sondages_en_attente():
    file, ordre = fs.FileSsh(), []
    prises = [file.demander(fs.GESTE, lambda: None) for _ in range(fs.MAX_COMMANDES)]
    file.demander(fs.AUTO, lambda: ordre.append("sondage"))
    file.demander(fs.GESTE, lambda: ordre.append("clic 1"))
    file.demander(fs.GESTE, lambda: ordre.append("clic 2"))
    for prise in prises[:3]:
        file.rendre(prise)
        file.rendre(prise)          # rejouable : ne libère pas deux places
    assert ordre == ["clic 1", "clic 2", "sondage"]


def test_places_perdues_puis_retrouvees():
    heure = [0.0]
    file = fs.FileSsh(horloge=lambda: heure[0])
    for _ in range(fs.PLACES):
        file.penaliser()
    # Plafonnées : les sondages ralentissent, sans jamais s'arrêter.
    assert len(file._penalites) == fs.MAX_PENALITES
    assert _occuper(file, fs.AUTO, 1) == 1
    _occuper(file, fs.LONG, fs.MAX_LONG)
    assert _occuper(file, fs.GESTE, 3) == 1      # jamais bloqué tout à fait
    file.oublier_penalites()                     # connexion neuve
    assert len(file._occupees) == 9 and file.en_attente() == 1
    file.penaliser()
    heure[0] = fs.DUREE_PENALITE + 1
    file.demander(fs.GESTE, lambda: None)
    assert file._penalites == []


def test_attente_annulee_ou_sortie():
    file = fs.FileSsh()
    _occuper(file, fs.LONG, fs.MAX_LONG)
    assert file.attendre(fs.LONG, annule=lambda: True) is None
    assert file.en_attente() == 0
    fini = threading.Thread(target=lambda: file.attendre(fs.LONG))
    fini.start()
    file.fermer()
    fini.join(2)
    assert not fini.is_alive()


# ------------------------------------------------------ lectures partagées
class _Client:
    def get_transport(self):
        return type("T", (), {"is_active": lambda _s: True})()


@pytest.fixture
def service(monkeypatch):
    """Vrai service, dont seule l'exécution distante est remplacée."""
    s = cs.SshService()
    s._client, s._connected = _Client(), True
    s.lancees, s.feu, s.recus = [], threading.Event(), []

    def executer(_client, _start, cmd, *_a):
        s.lancees.append(cmd)
        s.feu.wait(5)
        return cs.CommandResult(0, f"réponse {len(s.lancees)}", "", 0.0)

    monkeypatch.setattr(s, "_executer_commande", executer)
    # Livraison directe : pas de boucle Qt dans les tests.
    monkeypatch.setattr(s, "_async_ready",
                        type("S", (), {"emit": lambda _s, f, r: f(r)})())
    yield s
    s.feu.set()
    s._pool.waitForDone(5000)


def _attendre(condition):
    fin = time.monotonic() + 5
    while not condition() and time.monotonic() < fin:
        time.sleep(0.01)
    assert condition()


def _demander(service, cmd, auto=True):
    service.run_async(cmd, service.recus.append, auto=auto)


def test_meme_lecture_automatique_lancee_une_seule_fois(service):
    _demander(service, "df")
    _attendre(lambda: service.lancees == ["df"])
    _demander(service, "df")
    _demander(service, "df")
    service.feu.set()
    _attendre(lambda: len(service.recus) == 3)
    assert service.lancees == ["df"]
    assert len({id(r) for r in service.recus}) == 3     # une copie chacun
    assert service._lectures == {}


def test_un_clic_obtient_une_lecture_partie_apres_lui(service):
    _demander(service, "docker ps")
    _attendre(lambda: len(service.lancees) == 1)
    _demander(service, "docker ps", auto=False)
    _attendre(lambda: len(service.lancees) == 2)


def test_apres_une_modification_la_lecture_repart(service):
    _demander(service, "docker ps")
    _attendre(lambda: len(service.lancees) == 1)
    _demander(service, "docker stop web", auto=False)
    _attendre(lambda: len(service.lancees) == 2)
    _demander(service, "docker ps")
    _attendre(lambda: service.lancees.count("docker ps") == 2)


def test_une_modification_n_est_jamais_dedoublonnee(service):
    _demander(service, "docker restart web", auto=False)
    _demander(service, "docker restart web", auto=False)
    _attendre(lambda: len(service.lancees) == 2)


def test_lecture_en_attente_rejointe_par_un_clic_passe_devant(service):
    prises = [service._file.demander(fs.GESTE, lambda: None)
              for _ in range(fs.MAX_COMMANDES)]
    _demander(service, "docker ps")
    _demander(service, "docker ps", auto=False)
    assert service._lectures["docker ps", 60].demande.genre == fs.GESTE
    service.feu.set()
    service._file.rendre(prises[0])
    _attendre(lambda: len(service.recus) == 2)
    assert service.lancees == ["docker ps"]


def test_lecture_qui_plante_repond_quand_meme(service, monkeypatch):
    def planter(*_a):
        raise RuntimeError("imprévu")

    monkeypatch.setattr(service, "_executer_commande", planter)
    _demander(service, "df")
    _attendre(lambda: len(service.recus) == 1)
    assert service.recus[0].exit_code == -1
    assert service._lectures == {} and service._file._occupees == []


def test_commande_demandee_sans_connexion_ne_part_pas_sur_la_suivante(service):
    resultat = service.run("docker stop web", _client_vise=None)
    assert resultat.exit_code == -1 and service.lancees == []
