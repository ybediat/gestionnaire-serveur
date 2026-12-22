"""Fiche d'application (page App') : mesures, débits et textes traduits."""

from core.docker_api import ContainerStats, octets_docker, paire_octets_docker, parse_docker_stats
from core.stats_application import (
    Echantillon,
    HistoriqueStats,
    date_docker_fr,
    debit_lisible,
    depuis_docker_fr,
    echantillon_application,
    octets_lisibles,
    ports_lisibles,
)
from ui.helpers import initiales_application


def test_octets_docker_unites_decimales_et_binaires():
    assert octets_docker("880kB") == 880_000
    assert octets_docker("1.02MB") == 1_020_000
    assert octets_docker("48.2MiB") == int(48.2 * 1024 ** 2)
    assert octets_docker(" 0B ") == 0
    assert octets_docker("--") == 0
    assert paire_octets_docker("1.2GB / 2.1GB") == (1_200_000_000, 2_100_000_000)
    assert paire_octets_docker("") == (0, 0)


def test_parse_docker_stats_lit_les_compteurs_cumules():
    ligne = ('{"BlockIO":"12.3MB / 4.56MB","CPUPerc":"0.15%","MemPerc":"1.20%",'
             '"MemUsage":"48.2MiB / 3.84GiB","Name":"dockge","NetIO":"1.02MB / 880kB"}')
    s = parse_docker_stats(ligne)["dockge"]
    assert (s.net_recu, s.net_envoye) == (1_020_000, 880_000)
    assert (s.disque_lu, s.disque_ecrit) == (12_300_000, 4_560_000)
    assert s.mem_octets == int(48.2 * 1024 ** 2)


def _stat(nom, cpu=1.0, mem=100, net=0, disque=0):
    return ContainerStats(nom, cpu, "", 0.0, mem_octets=mem, net_recu=net,
                          net_envoye=0, disque_lu=disque, disque_ecrit=0)


def test_echantillon_additionne_les_conteneurs_connus_seulement():
    stats = {"a": _stat("a", 1.5, 100), "b": _stat("b", 0.5, 50)}
    e = echantillon_application(0.0, stats, ["a", "b", "absent"])
    assert (e.cpu_pct, e.mem_octets) == (2.0, 150)
    # Application arrêtée : pas de point (plutôt qu'un faux zéro).
    assert echantillon_application(0.0, stats, ["absent"]) is None


def test_debits_et_remise_a_zero_apres_redemarrage():
    h = HistoriqueStats()
    for t, net in ((0, 1000), (10, 6000), (20, 500)):   # 500 < 6000 : conteneur redémarré
        h.ajouter("app", Echantillon(t, 0.0, 0, net, 0, 0, 0))
    series = h.series("app")
    assert series.reseau == [500.0, 0.0]


def test_historique_borne_et_doublon_rapproche():
    h = HistoriqueStats(nb_points=3)
    for t in (0, 10, 20, 30):
        h.ajouter("x", Echantillon(t, float(t), 0, 0, 0, 0, 0))
    h.ajouter("x", Echantillon(30.5, 99.0, 0, 0, 0, 0, 0))   # même instant : remplace
    assert h.series("x").cpu == [10.0, 20.0, 99.0]
    h.oublier_tout()
    assert h.series("x").cpu == []


def test_textes_en_francais():
    assert depuis_docker_fr("Up 2 weeks (healthy)") == "2 semaines"
    assert depuis_docker_fr("Up About an hour") == "environ 1 heure"
    assert depuis_docker_fr("Up 1 day") == "1 jour"
    assert depuis_docker_fr("Exited (0) 3 hours ago") == "arrêté il y a 3 heures"
    assert depuis_docker_fr("Created") == "jamais démarré"
    assert date_docker_fr("2026-07-01 09:12:03 +0200 CEST") == "01/07/2026"
    assert date_docker_fr("") == "—"
    assert octets_lisibles(151.6 * 1024 ** 2) == "151,6 Mio"
    assert debit_lisible(12_345) == "12,3 Ko/s"
    assert debit_lisible(None) == "—"


def test_ports_lisibles_sans_doublon_ipv6():
    assert ports_lisibles("0.0.0.0:80->80/tcp, [::]:80->80/tcp, 5432/tcp") == [
        "0.0.0.0:80 → 80/tcp", "5432/tcp"]
    assert ports_lisibles("") == []


def test_initiales_application():
    assert initiales_application("Nextcloud") == "N"
    assert initiales_application("paperless-ngx") == "PN"
    assert initiales_application("  ") == "?"
