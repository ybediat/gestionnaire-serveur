"""Tests du rapatriement d'une version du coffre (core/coffre_rapatriement.py).

Purs, sauf le dernier groupe : le script généré est exécuté pour de vrai
(`sh`, `flock`, `gzip`, `sha256sum`) avec le VRAI binaire restic sur un dépôt
local, un faux `ssh` (le tunnel n'existe pas ici : le dépôt est un dossier).
Ces essais sont sautés quand `restic` n'est pas installé (poste Windows).
"""
from __future__ import annotations

import gzip
import os
import shutil
import subprocess
import tarfile
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core import backup_manifest as bm
from core import avancement as av
from core import backup_sources
from core import coffre_restic as cr
from core import coffre_rapatriement as rap
from core import paquet_app

SH = shutil.which("sh")
RESTIC = shutil.which("restic")
OUTILS = SH is not None and RESTIC is not None and shutil.which("flock") is not None

BASE = datetime(2026, 12, 20, 4, 30, tzinfo=timezone.utc)


def _element(**plus):
    valeurs = dict(
        id="app", libelle="Mon appli", conteneur="app-conteneur",
        chemins=("/etc/app", "/var/lib/app"), mode="arret",
        bases=(cr.BaseCoffre("postgres", "app-db", "app"),),
    )
    valeurs.update(plus)
    return cr.ElementCoffre(**valeurs)


def _version(ident, heure, chemins, element="app"):
    return cr.Version(ident, ident[:8], heure, element, tuple(chemins), "serveur-principal")


D1 = _version("1" * 64, BASE, ("/etc/app", "/var/lib/app"))
B1 = _version("2" * 64, BASE + timedelta(minutes=2), ("/app/postgres-app-db.sql",))
D0 = _version("3" * 64, BASE - timedelta(days=1), ("/etc/app", "/var/lib/app"))
B0 = _version("4" * 64, BASE - timedelta(days=1, minutes=-2), ("/app/postgres-app-db.sql",))
TOUTES = [D1, B1, D0, B0]


# --------------------------------------------------------------------------- #
#                           Choix des versions                                #
# --------------------------------------------------------------------------- #
def test_choisir_depuis_les_dossiers_prend_la_base_la_plus_proche():
    retenues, erreurs = rap.choisir_versions(TOUTES, D1, _element())
    assert (retenues, erreurs) == ({"donnees": D1, "base": B1}, [])
    retenues, erreurs = rap.choisir_versions(TOUTES, D0, _element())
    assert retenues == {"donnees": D0, "base": B0}


def test_choisir_depuis_la_base_prend_les_dossiers_les_plus_proches():
    retenues, erreurs = rap.choisir_versions(TOUTES, B0, _element())
    assert (retenues, erreurs) == ({"donnees": D0, "base": B0}, [])


def test_une_ligne_par_application_et_par_envoi():
    element = _element(pile="/opt/stacks/app")
    p1 = _version("5" * 64, BASE + timedelta(minutes=3), ("/app/pile.tar.gz",))
    envois = rap.grouper_versions([B0, p1, D1, B1, D0], [element])
    assert [set(e.versions) for e in envois] == [{D1, B1, p1}, {D0, B0}]
    assert envois[0].choisie is D1 and envois[0].complet
    assert envois[0].contenu == "Fichiers + base de données + compose et .env"
    assert not envois[1].complet and "absent de cet envoi : compose et .env" in envois[1].contenu


def test_un_envoi_relance_garde_sa_propre_base():
    # Premier envoi sans base (dump raté), relancé une heure plus tard.
    b2 = _version("6" * 64, BASE + timedelta(hours=1), ("/app/postgres-app-db.sql",))
    d2 = _version("7" * 64, BASE + timedelta(hours=1, minutes=1), ("/etc/app", "/var/lib/app"))
    envois = rap.grouper_versions([D1, b2, d2], [_element()])
    assert [set(e.versions) for e in envois] == [{d2, b2}, {D1}]
    assert "base de données" in envois[1].contenu and not envois[1].complet


def test_les_lignes_particulieres_restent_separees_et_expliquees():
    liste = _version("8" * 64, BASE, ("/liste-du-coffre/elements.json",), cr.ELEMENT_LISTE)
    avant = replace(D1, id="9" * 64, filet="etat")
    brut = replace(B1, id="a" * 64, filet="brut")
    envois = rap.grouper_versions([liste, avant, brut, D1, B1], [_element()])
    assert len(envois) == 4 and all(e.contenu for e in envois)
    # Application retirée des réglages : toujours une seule ligne.
    assert [set(e.versions) for e in rap.grouper_versions([D1, B1], [])] == [{D1, B1}]


def test_plusieurs_bases_une_ligne_chacune_et_aucune_version_perdue():
    element = _element(bases=(cr.BaseCoffre("postgres", "app-db", "app"),
                              cr.BaseCoffre("mariadb", "autre-db")))
    mb = _version("c" * 64, BASE + timedelta(minutes=4), ("/app/mariadb-autre-db.sql",))
    envois = rap.grouper_versions([D1, B1, mb], [element])
    assert len(envois) == 3 and not any(e.complet for e in envois)
    assert any("autre-db" in e.contenu for e in envois)


def test_une_base_trop_eloignee_est_refusee():
    # Pas de dump du jour : on ne range jamais un dump de la veille à côté
    # des fichiers du jour.
    retenues, erreurs = rap.choisir_versions([D1, D0, B0], D1, _element())
    assert retenues == {} and "base" in erreurs[0]


def test_element_sans_base_ou_sans_dossier():
    sans_base = _element(bases=())
    assert rap.choisir_versions([D1], D1, sans_base) == ({"donnees": D1}, [])
    seulement_base = _element(chemins=(), conteneur="", mode="")
    assert rap.choisir_versions([B1], B1, seulement_base) == ({"base": B1}, [])


def test_ecart_trop_grand_accepte_seulement_sur_demande():
    retenues, erreurs = rap.choisir_versions([D1, D0, B0], D1, _element(), accepter_ecart=True)
    assert (retenues, erreurs) == ({"donnees": D1, "base": B0}, [])
    plan, _e = rap.construire_plan([D1, D0, B0], D1, _element(), "/mnt/s", accepter_ecart=True)
    # Les deux dates sont dites à l'utilisateur.
    assert cr.formater_date(D1.date) in rap.contenu_du_plan(plan)
    assert cr.formater_date(B0.date) in rap.contenu_du_plan(plan)
    # Sans aucun dump, l'accepter n'invente rien.
    assert rap.choisir_versions([D1], D1, _element(), accepter_ecart=True)[1]


DEUX = (cr.BaseCoffre("postgres", "app-db", "app"), cr.BaseCoffre("mariadb", "autre-db"))
BM = _version("c" * 64, BASE + timedelta(minutes=4), ("app/mariadb-autre-db.sql",))


def test_plusieurs_bases_un_paquet_par_base_et_un_pour_les_dossiers():
    deux = _element(bases=DEUX, pile="/opt/stacks/app")
    versions = TOUTES + [P1, BM]
    plans = {}
    for nom, choisie in (("dossiers", D1), ("postgres", B1), ("mariadb", BM)):
        plan, erreurs = rap.construire_plan(versions, choisie, deux, "/mnt/s")
        assert erreurs == [], nom
        plans[nom] = plan
        assert backup_sources.valider([plan.source], []) == []
        assert bm.lire(rap.manifeste_du_plan(plan)) is not None
    assert set(plans["dossiers"].fichiers) == {"donnees", "stack"}
    assert plans["dossiers"].source.base is None
    assert set(plans["postgres"].fichiers) == {"base"}
    assert plans["postgres"].source.base.conteneur == "app-db"
    assert plans["postgres"].source.archive is None
    assert plans["mariadb"].source.base_maria.conteneur == "autre-db"
    script = rap.generer_script_rapatriement(cr.CibleCoffre("h"), plans["mariadb"])
    assert "/app/mariadb-autre-db.sql" in script and "postgres-app-db" not in script
    # Trois sources distinctes : importer l'une ne remplace pas l'autre.
    assert len({p.id for p in plans.values()}) == 3
    assert "chaque base" in rap.rappel_bases(deux) and "arrêtez" in rap.rappel_bases(deux)
    assert rap.rappel_bases(_element()) == ""


def test_plusieurs_bases_sans_dossiers_la_ligne_compose_ne_suffit_pas():
    deux = _element(bases=DEUX, chemins=(), conteneur="", mode="", pile="/opt/stacks/app")
    assert "choisissez la ligne" in rap.choisir_versions(TOUTES + [P1], P1, deux)[1][0]
    retenues, _e = rap.choisir_versions([B1, P1], B1, deux)
    assert retenues == {"base": B1, "pile": P1}


def test_version_d_un_autre_element_refusee():
    autre = _version("5" * 64, BASE, ("/x",), element="autre")
    assert rap.choisir_versions(TOUTES + [autre], autre, _element())[1]


def test_version_sans_date_refusee():
    sans_date = cr.Version("6" * 64, "66666666", None, "app", ("/etc/app",), "h")
    assert rap.choisir_versions(TOUTES, sans_date, _element())[1]


P1 = _version("8" * 64, BASE + timedelta(minutes=3), ("/app/pile.tar.gz",))
P0 = _version("9" * 64, BASE - timedelta(days=1, minutes=-3), ("/app/pile.tar.gz",))


def test_la_pile_est_prise_avec_les_autres_parties():
    el = _element(pile="/opt/stacks/app")
    retenues, erreurs = rap.choisir_versions(TOUTES + [P1, P0], D1, el)
    assert (retenues, erreurs) == ({"donnees": D1, "base": B1, "pile": P1}, [])
    # Choisie depuis la pile : les autres parties viennent de la même nuit.
    retenues, _e = rap.choisir_versions(TOUTES + [P1, P0], P0, el)
    assert retenues == {"donnees": D0, "base": B0, "pile": P0}


def test_la_pile_est_facultative_mais_pas_les_dossiers_ni_la_base():
    el = _element(pile="/opt/stacks/app")
    # Pas de version de pile à moins de 6 h : paquet sans pile, pas d'erreur.
    retenues, erreurs = rap.choisir_versions(TOUTES + [P0], D1, el)
    assert erreurs == [] and set(retenues) == {"donnees", "base"}


def test_une_version_de_pile_n_est_pas_prise_pour_des_dossiers():
    el = _element(pile="/opt/stacks/app")
    assert rap.partie_version(P1, el) == "pile"
    assert rap.partie_version(B1, el) == "base"
    assert rap.partie_version(D1, el) == "donnees"
    # Réglage retiré depuis : toujours pas des dossiers, et refusé en clair.
    assert rap.partie_version(P1, _element()) == "pile"
    assert "compose et .env" in rap.choisir_versions(TOUTES + [P1], P1, _element())[1][0]


def test_le_dump_d_une_base_retiree_n_est_pas_pris_pour_des_dossiers():
    renommee = _element(bases=(cr.BaseCoffre("postgres", "nouveau-nom", "app"),))
    for version in (B1, _version("e" * 64, BASE, ("app/postgres-app-db.sql",))):
        assert rap.partie_version(version, renommee) == "ancienne_base"
        retenues, erreurs = rap.choisir_versions(TOUTES, version, renommee)
        assert retenues == {} and "n'est plus dans les réglages" in erreurs[0]
    # Avec ou sans « / » en tête, c'est le même dump.
    assert rap.partie_version(_version("e" * 64, BASE, ("app/postgres-app-db.sql",)),
                              _element()) == "base"


def test_la_source_declare_les_dossiers_de_la_version_pas_ceux_d_aujourd_hui():
    """La sauvegarde de sécurité copie les chemins déclarés : ceux d'aujourd'hui
    laisseraient écraser sans filet un dossier de l'ancienne version."""
    change = _element(chemins=("/etc/app",))
    plan, erreurs = rap.construire_plan(TOUTES, D1, change, "/mnt/s")
    assert erreurs == []
    assert plan.source.archive.chemins == "etc/app var/lib/app"
    assert plan.id != "coffre-app" and plan.id.startswith("coffre-app-")
    assert plan.source.id == plan.id
    # Identifiant stable d'une nuit à l'autre, et manifeste relisible.
    autre, _e = rap.construire_plan(TOUTES, D0, change, "/mnt/s")
    assert autre.id == plan.id
    assert bm.lire(rap.manifeste_du_plan(plan)) is not None
    piege = _version("f" * 64, BASE, ("/etc/app; rm",))
    assert rap.construire_plan([piege, B1], piege, _element(), "/mnt/s")[0] is None


# --------------------------------------------------------------------------- #
#                        Plan, source, manifeste                              #
# --------------------------------------------------------------------------- #
def test_plan_avec_pile_ajoute_l_archive_de_stack():
    el = _element(pile="/opt/stacks/app")
    plan, erreurs = rap.construire_plan(TOUTES + [P1], D1, el, "/mnt/sauvegardes")
    assert erreurs == []
    assert plan.fichiers["stack"] == f"coffre-app_{plan.ts}.stack.tar.gz"
    manifeste = bm.lire(rap.manifeste_du_plan(plan))
    assert manifeste["dossier_stack"] == "/opt/stacks/app"
    assert bm.stack_embarquee(manifeste) == (plan.fichiers["stack"], "app")
    script = rap.generer_script_rapatriement(cr.CibleCoffre("h"), plan)
    assert "compose et .env" in script and plan.fichiers["stack"] in script
    assert "/app/pile.tar.gz" in script


def test_plan_noms_et_dossier():
    plan, erreurs = rap.construire_plan(TOUTES, D1, _element(), "/mnt/sauvegardes")
    assert erreurs == []
    ts = plan.ts
    # Un fichier par version : une autre date n'est jamais « déjà rapatriée ».
    assert plan.paquet == f"/mnt/sauvegardes/coffre-rapatrie/coffre-app_{ts}.gsbackup"
    assert plan.dossier_partiel == f"/mnt/sauvegardes/coffre-rapatrie/.coffre-app_{ts}.rapatrie-part"
    autre, _e = rap.construire_plan(TOUTES, D0, _element(), "/mnt/sauvegardes")
    assert autre.paquet != plan.paquet
    assert plan.fichiers == {"donnees": f"coffre-app_{ts}.tar.gz", "base": f"all_{ts}.sql.gz"}


def test_plan_mariadb_nomme_le_dump_comme_la_page_sauvegardes():
    el = _element(bases=(cr.BaseCoffre("mariadb", "app-db", "root", "MYSQL_ROOT_PASSWORD"),))
    base = _version("7" * 64, BASE, ("/app/mariadb-app-db.sql",))
    plan, _e = rap.construire_plan([D1, base], D1, el, "/mnt/sauvegardes")
    assert plan.fichiers["base"].startswith("maria-all_")


def test_libelle_d_un_paquet_a_l_import():
    chemin = "/mnt/s/coffre-rapatrie/coffre-app_20261220-043000/coffre-app_20261220-043000.manifest.json"
    assert rap.libelle_paquet(chemin) == "app — 20/12/2026 à 04:30"
    assert rap.libelle_paquet("coffre-app_20261220-043000.gsbackup") == "app — 20/12/2026 à 04:30"
    assert rap.libelle_paquet("/mnt/s/autre.json") == "/mnt/s/autre.json"


@pytest.mark.parametrize("dossier", ["", "/", "relatif", "/mnt/avec espace", "/mnt/a;b"])
def test_plan_refuse_une_destination_douteuse(dossier):
    plan, erreurs = rap.construire_plan(TOUTES, D1, _element(), dossier)
    assert plan is None and erreurs


def test_plan_refuse_un_identifiant_de_version_non_hexadecimal():
    mauvaise = _version("x; rm -rf /", BASE, ("/etc/app",))
    plan, erreurs = rap.construire_plan([mauvaise, B1], mauvaise, _element(), "/mnt/s")
    assert plan is None and erreurs


def test_source_du_paquet_est_valide_et_distincte_de_l_ancienne():
    source = rap.source_depuis_element(_element())
    assert source.id == "coffre-app"            # jamais « app » : pas d'écrasement
    assert backup_sources.valider([source], []) == []
    assert source.archive.base == "/"
    assert source.archive.chemins == "etc/app var/lib/app"
    assert source.archive.mode == "arret"
    assert source.base.conteneur == "app-db"


def test_source_exec_et_mariadb():
    el = _element(mode="", bases=(cr.BaseCoffre("mariadb", "db", "", ""),))
    source = rap.source_depuis_element(el)
    assert source.archive.mode == "exec"
    assert source.base_maria.user == "root"
    assert source.base_maria.mdp_env == "MYSQL_ROOT_PASSWORD"
    assert backup_sources.valider([source], []) == []


def test_source_nextcloud_garde_la_maintenance():
    el = _element(mode="maintenance_nextcloud")
    assert rap.source_depuis_element(el).maintenance == "nextcloud_occ"


def test_manifeste_d_une_sauvegarde_ordinaire():
    plan, _e = rap.construire_plan(TOUTES, D1, _element(), "/mnt/sauvegardes")
    manifeste = bm.lire(rap.manifeste_du_plan(plan))
    assert manifeste is not None
    assert manifeste["source"]["id"] == "coffre-app"
    assert [a["fichier"] for a in manifeste["artefacts"]] == [
        plan.fichiers["donnees"], plan.fichiers["base"]]
    assert bm.stack_embarquee(manifeste) == ("", "")
    membres = [*plan.fichiers.values(), plan.nom_empreintes, plan.nom_manifeste]
    assert bm.valider_membres_manifeste(manifeste, membres, plan.nom_manifeste)


def test_manifeste_avec_compose():
    plan, _e = rap.construire_plan(TOUTES, D1, _element(pile="/opt/stacks/mon-app"), "/mnt/s")
    plan = replace(plan, fichiers={**plan.fichiers, "stack": f"{plan.id}_{plan.ts}.stack.tar.gz"})
    manifeste = bm.lire(rap.manifeste_du_plan(plan))
    assert bm.stack_embarquee(manifeste) == (plan.fichiers["stack"], "mon-app")
    # Jamais proposé comme une sauvegarde à restaurer.
    assert bm.noms_restaurables(manifeste) == {plan.fichiers["donnees"], plan.fichiers["base"]}
    manifeste["dossier_stack"] = "/opt/stacks/.."
    assert bm.stack_embarquee(manifeste) == ("", "")


def test_manifeste_avec_apostrophe_dans_le_libelle():
    plan, _e = rap.construire_plan(
        TOUTES, D1, _element(libelle="L'agenda d'Yannis"), "/mnt/sauvegardes")
    assert bm.lire(rap.manifeste_du_plan(plan)) is not None


# --------------------------------------------------------------------------- #
#                         Commandes et garde du principal                     #
# --------------------------------------------------------------------------- #
def test_commandes_de_lecture_seulement():
    for commande in (rap.commande_dump_dossiers(D1),
                     rap.commande_dump_base(B1, _element()),
                     rap.commande_taille(D1)):
        assert cr.verifier_commande_principal(commande) == commande
        assert "forget" not in commande and "prune" not in commande
    assert "dump --archive tar " + D1.id + " /" in rap.commande_dump_dossiers(D1)
    assert "/app/postgres-app-db.sql" in rap.commande_dump_base(B1, _element())
    assert "--mode restore-size" in rap.commande_taille(D1)


def _plan():
    plan, erreurs = rap.construire_plan(TOUTES, D1, _element(), "/mnt/sauvegardes")
    assert not erreurs
    return plan


def _script():
    return rap.generer_script_rapatriement(cr.CibleCoffre("192.168.1.20"), _plan())


def test_script_syntaxe_sh(tmp_path):
    if SH is None:
        pytest.skip("sh absent")
    fichier = tmp_path / "s.sh"
    fichier.write_text(_script(), encoding="utf-8", newline="\n")
    res = subprocess.run([SH, "-n", str(fichier)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def test_script_verrou_en_tete_et_aucun_secret():
    script = _script()
    assert cr.debut_script_verrou() in script
    for secret in ("RESTIC_REST_PASSWORD", "RESTIC_PASSWORD="):
        assert secret not in script


def test_script_dit_qu_il_tourne_et_date_lisible():
    script = _script()
    marque = f'echo "{rap.CODE_EN_COURS} $(date +%s) coffre-app"'
    assert script.index(cr.debut_script_verrou()) < script.index(marque)
    assert rap.date_horodatage(_plan().ts) in script
    assert "la version du 2026" not in script


def test_script_n_efface_rien_du_depot_et_pas_de_rm_r():
    script = _script()
    cr.verifier_commande_principal("\n".join(
        l for l in script.split("\n") if not l.lstrip().startswith("#")))
    assert " rm -r" not in script and "rm -fr" not in script


def test_script_refuse_un_plan_vide():
    plan = _plan()
    vide = rap.PlanRapatriement(plan.element, plan.ts, None, None,
                                plan.paquet, {})
    with pytest.raises(ValueError):
        rap.generer_script_rapatriement(cr.CibleCoffre("h"), vide)


def test_etat_et_messages():
    assert rap.lire_etat_rapatriement("0 1766200000 coffre-app\n") == rap.EtatRapatriement(
        0, 1766200000, "coffre-app")
    assert rap.lire_etat_rapatriement("") is None
    assert rap.lire_etat_rapatriement("n'importe quoi") is None
    assert rap.message_fin_rapatriement(0)[1] == "reussite"
    assert rap.message_fin_rapatriement(rap.CODE_PLACE_INSUFFISANTE)[1] == "probleme"
    assert rap.message_fin_rapatriement(rap.CODE_DEJA_RAPATRIE)[1] == "info"
    assert rap.message_fin_rapatriement(cr.CODE_DEJA_EN_COURS)[1] == "probleme"
    assert rap.message_fin_rapatriement(-1)[1] == "info"
    assert rap.message_fin_rapatriement(1)[1] == "probleme"
    assert rap.message_fin_rapatriement("?")[1] == "probleme"


def test_avancement_lignes_et_phrases():
    a = av.lire_avance("@@@AVANCE 1 5 13207024435 80530636800 300 lecture des fichiers")
    assert a.pourcent == 16
    texte = av.phrase(a, cr.taille_lisible)
    assert "Étape 1 sur 5" in texte and "12,3 Go sur 75,0 Go" in texte and "42,0 Mo/s" in texte
    assert "environ 25 min" in texte
    # Total dépassé (en-têtes d'archive) ou inconnu : jamais 100 %, jamais d'erreur.
    assert av.lire_avance("@@@AVANCE 1 5 200 100 30 x").pourcent == 99
    assert av.lire_avance("@@@AVANCE 1 5 200 0 30 x").pourcent is None
    seule = av.lire_avance("@@@AVANCE 5 5 0 0 0 calcul des empreintes")
    assert not seule.mesuree and av.phrase(seule, cr.taille_lisible).endswith("empreintes")
    assert av.lire_avance("[20/12/2026] Lecture") is None and av.lire_avance("@@@AVANCE x") is None
    assert av.duree_restante(5400) == "environ 1 h 30"


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_suivi_mesure_sans_toucher_au_resultat(tmp_path):
    """Vrai script `sh`, avec un faux /proc : mesure écrite, code de sortie et
    données intacts, et rien ne reste derrière."""
    faux = tmp_path / "io"
    faux.write_text("rchar: 4242\nwchar: 1\n", encoding="utf-8", newline="\n")
    script = (
        "set -u\nCOFFRE=.\n"
        + av.fonctions_sh().replace("/proc/$P/io", "io")
        + "\nsuivre 1 3 9999 'lecture des fichiers'\n"
        "{ echo abc; sleep 3; echo def; } | avec_pid cat > sortie\nA=$?\nfin_suivi\n"
        "suivre 2 3 0 'controle'\navec_pid sh -c 'exit 7'\nB=$?\nfin_suivi\n"
        "echo \"codes $A $B\"\n[ ! -e .pid ] && echo propre\n")
    (tmp_path / "s.sh").write_text(script, encoding="utf-8", newline="\n")
    res = subprocess.run([SH, "s.sh"], cwd=tmp_path, capture_output=True, text=True,
                         encoding="utf-8", timeout=30)
    assert "@@@AVANCE 1 3 4242 9999 " in res.stdout, res.stdout + res.stderr
    assert "codes 0 7" in res.stdout and "propre" in res.stdout
    assert (tmp_path / "sortie").read_text() == "abc\ndef\n"


def test_lancer_detache_comme_l_envoi():
    commande = rap.build_lancer_cmd()
    assert "setsid -w nohup" in commande and "tail -n +1" in commande
    assert rap.SCRIPT_RAPATRIEMENT in commande


# --------------------------------------------------------------------------- #
#      Script exécuté avec de faux restic, ssh et flock (sans vrai dépôt)     #
# --------------------------------------------------------------------------- #
def _jouer_avec_faux_outils(tmp_path: Path, plan, *, verrou_pris=False, dump_code=0):
    bin_ = tmp_path / "outils"
    home = tmp_path / "home"
    coffre = home / ".coffre-hors-site"
    if not bin_.exists():
        bin_.mkdir()
        (coffre / "bin").mkdir(parents=True)
    temoin = coffre / "etat-pendant"
    outils = {
        bin_ / "ssh": "exit 0\n",
        bin_ / "flock": f"exit {1 if verrou_pris else 0}\n",
        # L'état « en cours » est relevé PENDANT la lecture.
        coffre / "bin" / "restic": (
            'case "$*" in\n'
            "  *stats*) echo '{\"total_size\":2048}' ;;\n"
            f"  *dump*) cat \"$HOME/.coffre-hors-site/{rap.FICHIER_ETAT_RAPATRIEMENT}\" > "
            f'"{temoin.as_posix()}"; echo contenu; exit {dump_code} ;;\n'
            "esac\n"),
    }
    for fichier, corps in outils.items():
        fichier.write_text("#!/bin/sh\n" + corps, encoding="utf-8", newline="\n")
        fichier.chmod(0o755)
    (coffre / "acces-depot").write_text("", encoding="utf-8")
    (coffre / "mdp-depot").write_text("mdp", encoding="utf-8")
    (coffre / rap.MANIFESTE_RAPATRIEMENT).write_text(rap.manifeste_du_plan(plan), encoding="utf-8")
    script = tmp_path / "rapatriement.sh"
    script.write_text(rap.generer_script_rapatriement(cr.CibleCoffre("h"), plan),
                      encoding="utf-8", newline="\n")
    env = dict(os.environ, HOME=home.as_posix(),
               PATH=f"{bin_}{os.pathsep}{os.environ.get('PATH', '')}")
    res = subprocess.run([SH, script.as_posix()], env=env, capture_output=True, text=True,
                         encoding="utf-8", timeout=60, cwd=tmp_path)
    return res, coffre


def _deplier(paquet: Path, dossier: Path) -> Path:
    """Contenu du `.gsbackup`, extrait par Python : un tar valide pour tous."""
    with tarfile.open(paquet) as archive:
        archive.extractall(dossier, filter="data")
    return dossier


def _plan_relatif(choisie=D1):
    """Destination relative au dossier d'essai (un chemin Windows n'est pas
    une destination valide) : le plan est fait puis déplacé."""
    plan, erreurs = rap.construire_plan(TOUTES, choisie, _element(), "/mnt/sauvegardes")
    assert not erreurs
    return replace(plan, paquet=plan.paquet.removeprefix("/mnt/"))


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_deux_versions_rapatriees_cote_a_cote(tmp_path):
    (tmp_path / "sauvegardes").mkdir()
    for choisie in (D1, D0):
        plan = _plan_relatif(choisie)
        res, coffre = _jouer_avec_faux_outils(tmp_path, plan)
        assert res.returncode == 0, res.stdout + res.stderr
        paquet = _deplier(tmp_path / plan.paquet, tmp_path / plan.ts)
        assert sorted(p.name for p in paquet.iterdir()) == sorted(
            [*plan.fichiers.values(), plan.nom_manifeste, plan.nom_empreintes])
        assert gzip.open(paquet / plan.fichiers["donnees"]).read() == b"contenu\n"
        assert not list(coffre.glob(".entete*")) and not (coffre / ".sommes").exists()
        assert not (tmp_path / plan.dossier_partiel).exists()
        pendant = rap.lire_etat_rapatriement((coffre / "etat-pendant").read_text())
        assert pendant.code == rap.CODE_EN_COURS and pendant.identifiant == "coffre-app"
        fin = rap.lire_etat_rapatriement((coffre / rap.FICHIER_ETAT_RAPATRIEMENT).read_text())
        assert fin.code == 0
    # La même version une seconde fois : refusée, rien d'écrasé.
    res, _c = _jouer_avec_faux_outils(tmp_path, _plan_relatif(D1))
    assert res.returncode == rap.CODE_DEJA_RAPATRIE


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_paquet_lu_sur_place_sans_extraction(tmp_path):
    """Les commandes de la page Restauration, jouées sur le vrai fichier."""
    (tmp_path / "sauvegardes").mkdir()
    plan = _plan_relatif()
    res, _c = _jouer_avec_faux_outils(tmp_path, plan)
    assert res.returncode == 0, res.stdout + res.stderr

    def sh(cmd):
        return subprocess.run([SH, "-c", cmd], cwd=tmp_path, capture_output=True, text=True,
                              encoding="utf-8", timeout=30)

    for nom in plan.fichiers.values():
        chemin = f"{plan.paquet}/{nom}"
        assert sh(bm.build_gunzip_cmd(chemin)).stdout == "contenu\n"
        assert sh(bm.build_verifier_membre_cmd(chemin)).returncode == 0
        assert sh(bm.build_donner_en_entree_cmd("gzip -t", chemin)).returncode == 0
    # Un octet abîmé au milieu du premier fichier : refusé.
    fichier = tmp_path / plan.paquet
    octets = bytearray(fichier.read_bytes())
    octets[520] ^= 0xFF
    fichier.write_bytes(octets)
    nom = plan.fichiers["donnees"]
    assert sh(bm.build_verifier_membre_cmd(f"{plan.paquet}/{nom}")).returncode != 0
    assert sh(bm.build_verifier_membre_cmd(f"{plan.paquet}/absent.gz")).returncode != 0


def test_membre_de_paquet_ou_fichier_ordinaire():
    assert bm.separer_membre("/s/a/a_1.tar.gz") == ("", "")
    assert bm.separer_membre("/s/x.gsbackup") == ("", "")
    assert bm.separer_membre("/s/x.gsbackup/all.sql.gz") == ("/s/x.gsbackup", "all.sql.gz")
    assert bm.build_gunzip_cmd("/s/a.gz") == "gunzip -c /s/a.gz"
    assert bm.build_donner_en_entree_cmd("tar xf -", "/s/a") == "tar xf - < /s/a"
    for mauvais in ("a;b", "-x", "a b"):
        with pytest.raises(ValueError):
            bm.build_lire_membre_cmd(f"/s/x.gsbackup/{mauvais}")


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_reste_d_un_essai_coupe_net(tmp_path):
    plan = _plan_relatif()
    reste = tmp_path / plan.dossier_partiel
    reste.mkdir(parents=True)
    (reste / Path(plan.paquet).name).write_bytes(b"moitie")
    res, _c = _jouer_avec_faux_outils(tmp_path, plan)
    assert res.returncode == 0, res.stdout + res.stderr     # nettoyé puis refait
    # Un fichier inconnu dans ce dossier : jamais effacé, et c'est dit.
    plan = _plan_relatif(D0)
    reste = tmp_path / plan.dossier_partiel
    reste.mkdir(parents=True)
    (reste / "inconnu").write_text("?", encoding="utf-8")
    res, _c = _jouer_avec_faux_outils(tmp_path, plan)
    assert res.returncode == 1 and "dossier de travail" in res.stdout
    assert (reste / "inconnu").exists()


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_lecture_en_echec_ou_coffre_occupe(tmp_path):
    (tmp_path / "sauvegardes").mkdir()
    plan = _plan_relatif()
    res, coffre = _jouer_avec_faux_outils(tmp_path, plan, dump_code=1)
    assert res.returncode == 1 and not (tmp_path / plan.paquet).exists()
    etat = coffre / rap.FICHIER_ETAT_RAPATRIEMENT
    assert rap.lire_etat_rapatriement(etat.read_text()).code == 1
    avant = etat.read_text()
    res, _c = _jouer_avec_faux_outils(tmp_path, plan, verrou_pris=True)
    # Refusé par le verrou : l'état de l'accès en cours n'est pas touché.
    assert res.returncode == cr.CODE_DEJA_EN_COURS and etat.read_text() == avant


# --------------------------------------------------------------------------- #
#         Exécution RÉELLE : vrai restic, dépôt local, faux ssh               #
# --------------------------------------------------------------------------- #
def _monter(tmp_path: Path):
    """Dépôt restic local rempli comme le fait l'envoi de nuit : une version
    pour les dossiers (tag source:app) et une pour le dump de la base."""
    env = dict(os.environ, RESTIC_PASSWORD="mdp", RESTIC_REPOSITORY=str(tmp_path / "depot"),
               HOME=str(tmp_path / "h-restic"))
    (tmp_path / "h-restic").mkdir()
    subprocess.run([RESTIC, "init", "-q"], env=env, check=True)
    donnees = tmp_path / "conteneur"
    (donnees / "etc" / "app").mkdir(parents=True)
    (donnees / "var" / "lib" / "app").mkdir(parents=True)
    (donnees / "etc" / "app" / "a.conf").write_text("reglage=1\n", encoding="utf-8")
    (donnees / "var" / "lib" / "app" / "d.bin").write_bytes(b"\x00\x01" * 100)
    subprocess.run(
        [RESTIC, "backup", "-q", "--host", cr.HOTE_VERSIONS, "--tag", "source:app",
         str(donnees / "etc" / "app"), str(donnees / "var" / "lib" / "app")],
        env=env, check=True)
    subprocess.run(
        [RESTIC, "backup", "-q", "--host", cr.HOTE_VERSIONS, "--tag", "source:app",
         "--stdin", "--stdin-filename", "app/postgres-app-db.sql"],
        env=env, input=b"CREATE TABLE t (id int);\n", check=True)
    sortie = subprocess.run([RESTIC, "snapshots", "--json"], env=env, check=True,
                            capture_output=True, text=True).stdout
    return cr.lire_versions(sortie), env


# Faux `docker run` de la lecture de compose et .env : le programme est joué
# sur l'hôte, dans un dossier où la pile est liée comme elle serait montée.
_FAUX_DOCKER = """#!/bin/sh
while [ "$1" != --mount ]; do shift; done
SRC=${2#*source=}; SRC=${SRC%%,*}; CIBLE=${2#*target=}; CIBLE=${CIBLE%%,*}
while [ "$1" != -c ]; do shift; done
R=$(mktemp -d); mkdir -p "$R/pile"; ln -s "$SRC" "$R$CIBLE"
exec sh -c "$(printf '%s' "$2" | sed "s#cd /pile#cd $R/pile#")"
"""


def _avec_faux_docker(tmp_path: Path, env: dict) -> dict:
    outils = tmp_path / "faux-docker"
    outils.mkdir()
    (outils / "docker").write_text(_FAUX_DOCKER, encoding="utf-8", newline="\n")
    (outils / "docker").chmod(0o755)
    return dict(env, PATH=f"{outils}:{env.get('PATH', '')}")


def _preparer_home(tmp_path: Path, plan, env, *, ssh_code=0):
    faux = tmp_path / "faux"
    faux.mkdir()
    ssh = faux / "ssh"
    ssh.write_text(f"#!/bin/sh\nexit {ssh_code}\n", encoding="utf-8", newline="\n")
    ssh.chmod(0o755)
    home = tmp_path / "home"
    coffre = home / ".coffre-hors-site"
    (coffre / "bin").mkdir(parents=True)
    (coffre / "bin" / "restic").symlink_to(RESTIC)
    (coffre / "acces-depot").write_text(
        f"RESTIC_REPOSITORY={env['RESTIC_REPOSITORY']}\n", encoding="utf-8")
    (coffre / "mdp-depot").write_text("mdp", encoding="utf-8")
    (coffre / rap.MANIFESTE_RAPATRIEMENT).write_text(
        rap.manifeste_du_plan(plan), encoding="utf-8")
    return home, faux


def _lancer(tmp_path, plan, env, **options):
    home, faux = _preparer_home(tmp_path, plan, env, **options)
    script = tmp_path / "rapatriement.sh"
    script.write_text(rap.generer_script_rapatriement(cr.CibleCoffre("h"), plan),
                      encoding="utf-8", newline="\n")
    env_script = dict(os.environ, HOME=str(home), PATH=f"{faux}:{os.environ['PATH']}")
    res = subprocess.run([SH, str(script)], env=env_script, capture_output=True,
                         text=True, timeout=120)
    return res, home / ".coffre-hors-site"


@pytest.mark.skipif(not OUTILS, reason="sh, flock ou restic absent")
def test_rapatriement_reel_de_bout_en_bout(tmp_path):
    versions, env = _monter(tmp_path)
    app = _element(chemins=("/etc/app", "/var/lib/app"), mode="")
    choisie = next(v for v in versions if not rap._est_version_base(v, app))
    destination = tmp_path / "sauvegardes"
    destination.mkdir()
    plan, erreurs = rap.construire_plan(versions, choisie, app, str(destination))
    assert not erreurs, erreurs
    res, coffre = _lancer(tmp_path, plan, env)
    assert res.returncode == 0, res.stdout + res.stderr
    # La taille a bien été lue dans le dépôt (sinon la place ne serait pas vérifiée).
    assert "Taille inconnue" not in res.stdout, res.stdout
    paquet = _deplier(Path(plan.paquet), tmp_path / "deplie")
    assert sorted(p.name for p in paquet.iterdir()) == sorted([
        plan.fichiers["donnees"], plan.fichiers["base"],
        plan.nom_manifeste, plan.nom_empreintes])
    # Le dossier de travail a disparu : le paquet est apparu d'un coup.
    assert not Path(plan.dossier_partiel).exists()
    # Les données sont dans l'archive, chemins relatifs à `/`.
    with tarfile.open(paquet / plan.fichiers["donnees"]) as archive:
        noms = archive.getnames()
    assert any(n.endswith("etc/app/a.conf") for n in noms)
    assert any(n.endswith("var/lib/app/d.bin") for n in noms)
    assert not any(n.startswith("/") for n in noms)
    # Le dump est celui qui a été envoyé.
    assert gzip.open(paquet / plan.fichiers["base"]).read() == b"CREATE TABLE t (id int);\n"
    # Les empreintes sont justes (ce que l'import relit).
    verif = subprocess.run(["sha256sum", "-c", plan.nom_empreintes], cwd=paquet,
                           capture_output=True, text=True)
    assert verif.returncode == 0, verif.stdout + verif.stderr
    # Un manifeste lisible, et un état « réussi » pour la page.
    assert bm.lire((paquet / plan.nom_manifeste).read_text(encoding="utf-8"))
    etat = rap.lire_etat_rapatriement((coffre / rap.FICHIER_ETAT_RAPATRIEMENT).read_text())
    assert etat.code == 0 and etat.identifiant == plan.id
    # Rien n'a été écrit dans le dépôt : toujours les deux versions.
    apres = subprocess.run([RESTIC, "snapshots", "--json"], env=env, capture_output=True,
                           text=True).stdout
    assert len(cr.lire_versions(apres)) == 2


@pytest.mark.skipif(not OUTILS, reason="sh, flock ou restic absent")
def test_rapatriement_reel_avec_la_pile_compose_et_env(tmp_path):
    """La pile part avec la VRAIE commande d'envoi (`--stdin-from-command` +
    tar), revient en `<id>_<ts>.stack.tar.gz` dont tous les membres sont sous
    le nom du dossier de la pile (ce que l'import contrôle), sans les données."""
    versions, env = _monter(tmp_path)
    pile = tmp_path / "stacks" / "monappli"
    (pile / "data").mkdir(parents=True)
    (pile / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    (pile / ".env").write_text("MOT_DE_PASSE=secret\n", encoding="utf-8")
    (pile / ".env").chmod(0o600)
    (pile / "data" / "gros.bin").write_bytes(b"x" * 1000)
    app = _element(mode="", pile=str(pile))
    commande = cr.build_backup_pile_cmd(app)
    envoi = _avec_faux_docker(tmp_path, dict(env, HOME=str(tmp_path / "home-envoi")))
    coffre = Path(envoi["HOME"]) / ".coffre-hors-site"
    (coffre / "bin").mkdir(parents=True)
    (coffre / "bin" / "restic").symlink_to(RESTIC)
    (coffre / "acces-depot").write_text(
        f"RESTIC_REPOSITORY={env['RESTIC_REPOSITORY']}\n", encoding="utf-8")
    (coffre / "mdp-depot").write_text("mdp", encoding="utf-8")
    res = subprocess.run(["sh", "-c", commande], env=envoi, capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr
    sortie = subprocess.run([RESTIC, "snapshots", "--json"], env=env, check=True,
                            capture_output=True, text=True).stdout
    versions = cr.lire_versions(sortie)
    choisie = next(v for v in versions if rap.partie_version(v, app) == "donnees")
    destination = tmp_path / "sauvegardes"
    destination.mkdir()
    plan, erreurs = rap.construire_plan(versions, choisie, app, str(destination))
    assert not erreurs and "stack" in plan.fichiers, erreurs
    resultat, _c = _lancer(tmp_path, plan, env)
    assert resultat.returncode == 0, resultat.stdout + resultat.stderr
    paquet = _deplier(Path(plan.paquet), tmp_path / "deplie")
    with tarfile.open(paquet / plan.fichiers["stack"]) as archive:
        noms = sorted(archive.getnames())
        droits = {m.name: m.mode & 0o777 for m in archive.getmembers()}
    assert noms == ["monappli/.env", "monappli/compose.yaml"]   # pas de data/
    assert droits["monappli/.env"] == 0o600
    # Ce que l'import vérifie (racine unique, aucun membre hors du dossier).
    verif = subprocess.run(
        ["sh", "-c", paquet_app.build_verifier_paquet_cmd(
            [str(paquet / n) for n in plan.fichiers.values()],
            str(paquet / plan.fichiers["stack"]), "monappli",
            str(paquet / plan.nom_empreintes))],
        capture_output=True, text=True)
    assert verif.returncode == 0, verif.stdout + verif.stderr


@pytest.mark.skipif(not OUTILS, reason="sh, flock ou restic absent")
def test_envoi_de_la_pile_sans_fichier_ne_cree_aucune_version(tmp_path):
    _versions, env = _monter(tmp_path)
    vide = tmp_path / "stacks" / "vide"
    (vide / "data").mkdir(parents=True)          # un dossier, aucun fichier ordinaire
    app = _element(mode="", pile=str(vide))
    envoi = _avec_faux_docker(tmp_path, dict(env, HOME=str(tmp_path / "home-envoi")))
    coffre = Path(envoi["HOME"]) / ".coffre-hors-site"
    (coffre / "bin").mkdir(parents=True)
    (coffre / "bin" / "restic").symlink_to(RESTIC)
    (coffre / "acces-depot").write_text(
        f"RESTIC_REPOSITORY={env['RESTIC_REPOSITORY']}\n", encoding="utf-8")
    (coffre / "mdp-depot").write_text("mdp", encoding="utf-8")
    avant = len(cr.lire_versions(subprocess.run(
        [RESTIC, "snapshots", "--json"], env=env, capture_output=True, text=True).stdout))
    res = subprocess.run(["sh", "-c", cr.build_backup_pile_cmd(app)], env=envoi,
                         capture_output=True, text=True)
    assert res.returncode != 0
    apres = len(cr.lire_versions(subprocess.run(
        [RESTIC, "snapshots", "--json"], env=env, capture_output=True, text=True).stdout))
    assert apres == avant


@pytest.mark.skipif(not OUTILS, reason="sh, flock ou restic absent")
def test_rapatriement_reel_n_ecrase_jamais_un_paquet_existant(tmp_path):
    versions, env = _monter(tmp_path)
    app = _element(mode="")
    choisie = next(v for v in versions if not rap._est_version_base(v, app))
    destination = tmp_path / "sauvegardes"
    destination.mkdir()
    plan, _e = rap.construire_plan(versions, choisie, app, str(destination))
    Path(plan.paquet).parent.mkdir(parents=True)
    Path(plan.paquet).write_text("à moi", encoding="utf-8")
    res, _c = _lancer(tmp_path, plan, env)
    assert res.returncode == rap.CODE_DEJA_RAPATRIE
    assert Path(plan.paquet).read_text(encoding="utf-8") == "à moi"


@pytest.mark.skipif(not OUTILS, reason="sh, flock ou restic absent")
def test_rapatriement_reel_dossier_de_sauvegarde_absent(tmp_path):
    versions, env = _monter(tmp_path)
    app = _element(mode="")
    choisie = next(v for v in versions if not rap._est_version_base(v, app))
    plan, _e = rap.construire_plan(versions, choisie, app, str(tmp_path / "disque-debranche"))
    res, _c = _lancer(tmp_path, plan, env)
    assert res.returncode == 1
    assert not (tmp_path / "disque-debranche").exists()   # jamais créé à la place du disque


@pytest.mark.skipif(not OUTILS, reason="sh, flock ou restic absent")
def test_rapatriement_reel_tunnel_ferme_ne_laisse_rien(tmp_path):
    versions, env = _monter(tmp_path)
    app = _element(mode="")
    choisie = next(v for v in versions if not rap._est_version_base(v, app))
    destination = tmp_path / "sauvegardes"
    destination.mkdir()
    plan, _e = rap.construire_plan(versions, choisie, app, str(destination))
    res, coffre = _lancer(tmp_path, plan, env, ssh_code=255)
    assert res.returncode == 1
    assert list(destination.rglob("*")) == []
    assert rap.lire_etat_rapatriement((coffre / rap.FICHIER_ETAT_RAPATRIEMENT).read_text()).code == 1


@pytest.mark.skipif(not OUTILS, reason="sh, flock ou restic absent")
def test_rapatriement_reel_version_introuvable_ne_laisse_rien(tmp_path):
    versions, env = _monter(tmp_path)
    app = _element(mode="")
    choisie = next(v for v in versions if not rap._est_version_base(v, app))
    destination = tmp_path / "sauvegardes"
    destination.mkdir()
    plan, _e = rap.construire_plan(versions, choisie, app, str(destination))
    # Une version qui n'existe pas dans le dépôt : restic échoue, le dump est
    # vide, et AUCUN fichier ne doit rester (ni dossier de travail).
    faux = rap.PlanRapatriement(
        plan.element, plan.ts, _version("a" * 64, BASE, ("/etc/app",)),
        plan.base_version, plan.paquet, plan.fichiers)
    res, _c = _lancer(tmp_path, faux, env)
    assert res.returncode == 1
    assert list(destination.rglob("*")) == [] or all(
        p.is_dir() for p in destination.rglob("*")) and not Path(plan.paquet).exists()
    assert not Path(plan.dossier_partiel).exists()
    assert not Path(plan.paquet).exists()


@pytest.mark.skipif(not OUTILS, reason="sh, flock ou restic absent")
def test_rapatriement_reel_place_insuffisante_n_ecrit_rien(tmp_path):
    versions, env = _monter(tmp_path)
    app = _element(mode="")
    choisie = next(v for v in versions if not rap._est_version_base(v, app))
    destination = tmp_path / "sauvegardes"
    destination.mkdir()
    plan, _e = rap.construire_plan(versions, choisie, app, str(destination))
    home, faux = _preparer_home(tmp_path, plan, env)
    # Faux `df` : disque plein.
    df = faux / "df"
    df.write_text("#!/bin/sh\necho Filesystem 1024-blocks Used Available Capacity Mounted\n"
                  "echo x 10 10 0 100% /\n", encoding="utf-8", newline="\n")
    df.chmod(0o755)
    script = tmp_path / "rapatriement.sh"
    script.write_text(rap.generer_script_rapatriement(cr.CibleCoffre("h"), plan),
                      encoding="utf-8", newline="\n")
    res = subprocess.run([SH, str(script)], capture_output=True, text=True, timeout=120,
                         env=dict(os.environ, HOME=str(home), PATH=f"{faux}:{os.environ['PATH']}"))
    assert res.returncode == rap.CODE_PLACE_INSUFFISANTE, res.stdout + res.stderr
    assert list(destination.rglob("*")) == []
