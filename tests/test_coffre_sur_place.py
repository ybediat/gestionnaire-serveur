"""Tests de la restauration sur place depuis le coffre (core/coffre_sur_place.py).

Le script généré est exécuté pour de vrai par `sh`, avec de faux `docker`,
`restic`, `ssh` et `flock` qui notent leurs appels : on vérifie l'ORDRE des
gestes et ce qui se passe quand l'un d'eux échoue. Le comportement de restic
lui-même est vérifié à part, quand il est installé.
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from core import coffre_etat as ce
from core import coffre_rapatriement as rap
from core import coffre_restic as cr
from core import coffre_scripts as cs
from core import coffre_sur_place as sp

SH = shutil.which("sh")
RESTIC = shutil.which("restic")
CIBLE = cr.CibleCoffre("192.168.1.20", 22)
BASE = datetime(2026, 12, 20, 4, 30, tzinfo=timezone.utc)
PG = cr.BaseCoffre("postgres", "app-db", "app")


def _element(**plus):
    valeurs = dict(id="app", libelle="Mon appli", conteneur="app-web",
                   chemins=("/var/lib/app",), bases=(PG,), pile="/opt/stacks/app")
    valeurs.update(plus)
    return cr.ElementCoffre(**valeurs)


def _version(lettre, minutes, chemins, filet=""):
    return cr.Version(lettre * 64, lettre * 8, BASE + timedelta(minutes=minutes), "app",
                      tuple(chemins), "serveur-principal", filet)


D1 = _version("1", 0, ["/var/lib/app"])
B1 = _version("2", 2, ["/app/postgres-app-db.sql"])
P1 = _version("3", 3, ["/app/pile.tar.gz"])
DF = _version("4", 60, ["/var/lib/app"], "etat")
BF = _version("5", 61, ["/app/postgres-app-db.sql"], "etat")
BRUT = _version("6", 1, ["/var/lib/postgresql/data"], "brut")
TOUTES = [D1, B1, P1, DF, BF, BRUT]


def _plan(element=None, **plus):
    plan, erreurs = sp.construire_plan(TOUTES, D1, element or _element(), **plus)
    assert erreurs == []
    return plan


RECO = """@@@SUR-PLACE conteneurs
app-web|running|app
app-cron|running|app
app-vieux|exited|app
app-db|running|app
autre|running|autre
@@@SUR-PLACE montages app-web
/var/lib/app|true|/srv/app
@@@SUR-PLACE montages app-db
/var/lib/postgresql/data|true|/var/lib/docker/volumes/app_db/_data
@@@SUR-PLACE stack
oui
@@@SUR-PLACE volumes
app_db
@@@SUR-PLACE inacheve
"""


def _situation(texte=RECO, plan=None, elements=()):
    return sp.lire_situation(texte, plan or _plan(), elements)


# --------------------------------------------------------------------------- #
#                               Choix de la version                           #
# --------------------------------------------------------------------------- #
def test_plan_ne_melange_pas_envoi_normal_et_retour_arriere():
    plan = _plan()
    assert (plan.donnees, plan.bases, plan.pile) == (D1, ((PG, B1),), P1)
    retour, erreurs = sp.construire_plan(TOUTES, DF, _element())
    assert erreurs == [] and retour.donnees == DF and retour.bases == ((PG, BF),)


def test_plan_exige_toutes_les_parties():
    plan, erreurs = sp.construire_plan([D1, P1], D1, _element())
    assert plan is None and "app-db" in erreurs[0]
    loin = _version("7", 60 * 8, ["/app/postgres-app-db.sql"])
    assert sp.construire_plan([D1, loin], D1, _element())[0] is None
    assert sp.construire_plan([D1, loin], D1, _element(), accepter_ecart=True)[0] is not None


def test_plan_refuse_des_dossiers_differents_des_reglages():
    plan, erreurs = sp.construire_plan(TOUTES, D1, _element(chemins=("/var/lib/app", "/etc/app")))
    assert plan is None and "Rapatrier" in erreurs[0]


def test_versions_proposables_une_ligne_par_envoi():
    assert sp.versions_proposables(_element(), TOUTES) == [D1, DF]
    # Sans dossier : la base, en dump ou en fichiers bruts d'un état « avant ».
    sans_dossier = _element(conteneur="", chemins=())
    assert sp.versions_proposables(sans_dossier, TOUTES) == [B1, BF, BRUT]
    assert "fichiers bruts" in sp.libelle_version(BRUT)


def test_etiquettes_du_retour_arriere_relues_et_jamais_rapatriees_avec_une_nuit():
    versions = cr.lire_versions(
        '[{"time":"2026-12-20T10:00:00Z","id":"' + "a" * 64 + '","paths":["/x"],'
        '"tags":["source:app","avant-restauration"]},'
        '{"time":"2026-12-20T10:00:00Z","id":"' + "b" * 64 + '","paths":["/x"],'
        '"tags":["source:app","avant-restauration","fichiers-bruts"]}]')
    assert sorted(v.filet for v in versions) == ["brut", "etat"]
    retenues, _ = rap.choisir_versions(TOUTES, D1, _element())
    assert retenues["base"] == B1
    assert rap.choisir_versions(TOUTES, BRUT, _element())[0] == {}


# --------------------------------------------------------------------------- #
#                             État du serveur                                 #
# --------------------------------------------------------------------------- #
def test_situation_arrete_tout_le_projet_sauf_la_base():
    s = _situation()
    assert s.refus == [] and s.cas == "presente"
    assert s.arreter == s.relancer == ("app-cron", "app-web")
    assert s.dossiers_base == {"app-db": "/var/lib/postgresql/data"}


def test_situation_refuse_une_base_partagee():
    autre = cr.ElementCoffre("autre", "Autre", bases=(PG,))
    assert "Autre" in _situation(elements=[_element(), autre]).refus[0]


@pytest.mark.parametrize("ligne,mot", [
    ("/ailleurs|true|/srv/app", "volume"),
    ("/var/lib/app|false|/srv/app", "lecture seule"),
])
def test_situation_refuse_un_dossier_hors_volume_ou_en_lecture_seule(ligne, mot):
    refus = _situation(RECO.replace("/var/lib/app|true|/srv/app", ligne)).refus
    assert len(refus) == 1 and mot in refus[0]


def test_situation_repere_un_montage_imbrique():
    s = _situation(RECO.replace("/srv/app\n", "/srv/app\n/var/lib/app/media|true|/mnt/media\n"))
    assert s.refus == [] and s.imbriques == ("/var/lib/app/media",)


ARRETES = RECO.replace("app-web|running", "app-web|exited").replace("app-cron|running", "app-cron|exited")
DEMARRAGES = ("@@@SUR-PLACE demarrages\n/app-web|{web}\n/app-cron|2026-12-20T04:00:00Z\n"
              "/app-vieux|0001-01-01T00:00:00Z\n/app-db|2026-12-20T09:00:00Z\n")
# Marque posée le 20/12/2026 à 08:00 UTC.
MARQUE = 1797753600


def _reprise(marque="coupee", web="2026-12-20T04:00:00.123456789Z", texte=ARRETES):
    return _situation(texte.replace("@@@SUR-PLACE inacheve\n", DEMARRAGES.format(web=web)
                                    + f"@@@SUR-PLACE inacheve\n{marque} {MARQUE} app-web app-cron\n"))


def test_situation_reprise_relance_les_conteneurs_notes():
    s = _reprise()
    assert s.reprise and s.marque == "coupee" and s.arreter == ()
    assert s.relancer == ("app-cron", "app-web") and s.membres == ("app-cron", "app-vieux", "app-web")
    # Ancienne forme de la marque : encore lue.
    ancienne = _situation(ARRETES.replace("@@@SUR-PLACE inacheve\n", DEMARRAGES.format(
        web="2026-12-20T04:00:00Z") + f"@@@SUR-PLACE inacheve\n{MARQUE} app-web\n"))
    assert ancienne.reprise and ancienne.relancer == ("app-web",)


def test_marque_ignoree_si_l_application_a_redemarre():
    """G1 : une application relancée après une coupure a pu servir."""
    for s in (_reprise(web="2026-12-20T10:00:00Z"), _reprise(texte=RECO),
              _situation(ARRETES + f"coupee {MARQUE}\n")):    # démarrages illisibles
        assert not s.reprise and s.marque_perimee
        assert sp.envoi_prealable(s, None)


def test_envoi_prealable_sauf_application_vraiment_vide():
    """G1 : serveur réinstallé, disque de données intact = envoi au coffre."""
    s = _reprise(marque="vide")
    assert s.reprise and s.marque == "vide"
    vide = sp.Essai(etats=("vide",), bases_vides={"app-db": True})
    assert sp.envoi_prealable(s, vide) is False
    assert sp.envoi_prealable(s, sp.Essai(etats=("plein",), bases_vides={"app-db": True}))
    assert sp.envoi_prealable(s, sp.Essai(etats=("absent",), bases_vides={"app-db": False}))
    assert sp.envoi_prealable(s, sp.Essai(etats=("vide",)))      # base inconnue
    assert sp.envoi_prealable(s, None)
    assert sp.envoi_prealable(_reprise(), None) is False         # coupée : déjà au coffre
    script = sp.generer_script(CIBLE, _plan(), s, sp.Essai(etats=("plein",)))
    assert "avant-restauration" in script and "app-web" not in script.split("RELANCER=")[1][:3]


def test_situation_serveur_vide():
    vide = ("@@@SUR-PLACE conteneurs\nautre|running|autre\n@@@SUR-PLACE stack\n"
            "@@@SUR-PLACE volumes\n@@@SUR-PLACE inacheve\n")
    s = _situation(vide)
    assert s.cas == "absente" and s.refus == []
    assert _situation(vide.replace("volumes\n", "volumes\napp_db\n")).refus
    assert _situation(vide.replace("stack\n", "stack\noui\n")).refus
    repris = _situation(vide.replace("stack\n", "stack\noui\n") + "1797650760\n")
    assert repris.cas == "a_creer" and repris.refus == []


def test_conteneurs_presents_mais_compose_disparu():
    # Essai réel du 21/12/2026 : données ramenées, compose absent, sans un mot.
    s = _situation(RECO.replace("@@@SUR-PLACE volumes", "@@@SUR-PLACE compose\nabsent\n@@@SUR-PLACE volumes"))
    assert s.cas == "presente" and s.refus == [] and s.compose_absent
    assert not _situation().compose_absent


def test_dossier_sans_compose_ni_conteneur_se_reinstalle():
    texte = ("@@@SUR-PLACE conteneurs\n@@@SUR-PLACE stack\noui\n@@@SUR-PLACE compose\nabsent\n"
             "@@@SUR-PLACE volumes\n@@@SUR-PLACE inacheve\n")
    s = _situation(texte)
    assert s.cas == "absente" and s.refus == []


@pytest.mark.skipif(SH is None, reason="sh absent")
def test_script_compose_absent_execute(tmp_path):
    racine = tmp_path.as_posix()
    element = _element(pile=f"{racine}/ailleurs/app")

    def lire():
        return subprocess.run([SH, "-c", sp._script_compose_absent(element, f"{racine}/stacks/app")],
                              capture_output=True, text=True).stdout.strip()

    (tmp_path / "stacks").mkdir()
    assert lire() == "absent"
    (tmp_path / "stacks" / "app" / "config").mkdir(parents=True)
    assert lire() == "absent"
    (tmp_path / "stacks" / "app" / "compose.yaml").write_text("services: {}")
    assert lire() == ""
    (tmp_path / "stacks" / "app" / "compose.yaml").unlink()
    (tmp_path / "ailleurs" / "app").mkdir(parents=True)
    (tmp_path / "ailleurs" / "app" / "docker-compose.yml").write_text("services: {}")
    assert lire() == ""


@pytest.mark.skipif(SH is None, reason="sh absent")
@pytest.mark.parametrize("nom, contenu, code", [
    ("compose.yaml", "services: {}", 0), ("compose.yaml", "", 1), (".env", "A=1", 1)])
def test_archive_sans_compose_rempli_refusee(tmp_path, nom, contenu, code):
    dossier = tmp_path / ".coffre-hors-site"
    dossier.mkdir()
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / nom).write_text(contenu)
    # Chemins relatifs : `C:` serait lu comme une machine distante par tar.
    subprocess.run([SH, "-c", "tar czf .coffre-hors-site/pile-app.tar.gz app/" + nom],
                   cwd=tmp_path, check=True)
    res = subprocess.run([SH, "-c", sp.build_verifier_compose_cmd(_element(), ".")],
                         cwd=tmp_path, capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == code, res.stderr


def test_situation_illisible_est_un_refus():
    assert _situation("").refus


# --------------------------------------------------------------------------- #
#                                  Gardes                                     #
# --------------------------------------------------------------------------- #
def test_delete_reste_interdit_partout_ailleurs():
    plan = _plan()
    admise = sp.commande_restaurer_dossiers(plan)
    for commande in (admise, sp.commande_essai_dossiers(plan)):
        with pytest.raises(ValueError):
            cr.verifier_commande_principal(commande)
        assert "--include /var/lib/app " in commande
    assert "app-web:ro" in sp.commande_essai_dossiers(plan)
    script = sp.generer_script(CIBLE, plan, _situation())
    with pytest.raises(ValueError):
        sp.verifier_script(script + "\nrestic restore x --target / --delete\n", admise)
    with pytest.raises(ValueError):
        sp.verifier_script(script + admise + "\n", admise)


def test_seul_un_dossier_de_base_connu_peut_etre_vide():
    with pytest.raises(ValueError):
        sp._commande_vider(PG, "/srv")


def test_script_refuse_une_situation_refusee():
    s = _situation()
    s.refus.append("non")
    with pytest.raises(ValueError):
        sp.generer_script(CIBLE, _plan(), s)


# --------------------------------------------------------------------------- #
#                             Lecture de l'essai                              #
# --------------------------------------------------------------------------- #
def _essai(nouveaux=1000, libre=10_000, place="plein", plus="", code=0, reprise=False):
    plan = _plan()
    s = _situation()
    s.reprise = reprise
    s.imbriques = ("/var/lib/app/media",)
    return sp.lire_essai(
        f"@@@SUR-PLACE essai\nexemple /var/lib/app/n\\u00e9 \nnouveaux 2 {nouveaux}\n"
        f"modifies 1 50\nsupprimes 3 0\nbesoin 1 {nouveaux}\n{plus}"
        f"@@@SUR-PLACE place\n{libre} /dev/sda1 {place}\n@@@SUR-PLACE base 1\ntaille 500\nlibre 9\n"
        f"@@@SUR-PLACE code {code}\n", plan, s)


def test_essai_lu():
    e = _essai()
    assert e.refus == [] and e.nouveaux == (2, 1000) and e.supprimes == 3
    assert e.exemples[0].startswith("/var/lib/app/né")


def test_essai_refus():
    assert "place" in _essai(nouveaux=20_000_000).refus[0]
    # Dossier vide ici mais plein dans la version : à faire confirmer.
    douteux = _essai(place="vide")
    assert douteux.refus == [] and "/var/lib/app est vide" in douteux.douteux[0]
    assert "/dev/sda1" in douteux.douteux[0]
    assert _essai(place="absent").douteux and not _essai().douteux
    assert "media" in _essai(plus="imbrique 1\n").refus[0]
    assert "occupé" in _essai(code=75).refus[0]
    assert sp.lire_essai("", _plan(), _situation()).refus


# --------------------------------------------------------------------------- #
#                     Scripts exécutés avec de faux outils                    #
# --------------------------------------------------------------------------- #
FAUX_DOCKER = r"""#!/bin/sh
A="$*"
note() { echo "$1" >> "$HOME/appels"; }
case "$A" in
  *" restore "*--dry-run*) note essai
     printf '%s\n' '{"message_type":"verbose_status","action":"restored","item":"/var/lib/app","size":0}' \
       '{"message_type":"verbose_status","action":"restored","item":"/var/lib/app/a \"size\":9 b","size":700}' \
       '{"message_type":"verbose_status","action":"updated","item":"/var/lib/app/c","size":30}' \
       '{"message_type":"verbose_status","action":"unchanged","item":"/var/lib/app/d","size":5}' \
       '{"message_type":"verbose_status","action":"deleted","item":"/var/lib/app/media/film","size":0}' \
       '{"message_type":"summary","total_files":4}' ;;
  *" restore "*) note restore; [ ! -e "$HOME/ko-restore" ] || exit 1 ;;
  *fichiers-bruts*) note brut; [ ! -e "$HOME/ko-brut" ] || exit 1 ;;
  *" backup "*) note filet-dossiers; [ ! -e "$HOME/ko-filet" ] || exit 3 ;;
  *"-mindepth 1 -delete"*) note vider; rm -f "$HOME/ko-base" ;;
  *"df -Pk"*) note place; echo "5000 /dev/sda1 plein" ;;
  *RestartPolicy*) [ -e "$HOME/always" ] && echo always || echo no ;;
  "inspect "*app-vieux*) echo false ;;
  "inspect "*) [ -e "$HOME/tout-arrete" ] && echo false || echo true ;;
  "stop "*|"start "*|"restart "*|"update "*) note "$A" ;;
  *pg_isready*) [ ! -e "$HOME/ko-base" ] ;;
  *pg_terminate_backend*) note expulser ;;
  *psql*) cat > "$HOME/recharge"; note recharge; [ ! -e "$HOME/ko-psql" ] || exit 1 ;;
  *) note "INCONNU $A" ;;
esac
"""
FAUX_RESTIC = r"""#!/bin/sh
case "$*" in
  *" backup "*) echo filet-base >> "$HOME/appels"; [ ! -e "$HOME/ko-dump" ] || exit 1 ;;
  *" dump "*) echo "SELECT 1;"; [ -e "$HOME/ko-fin" ] || echo "-- PostgreSQL database cluster dump complete" ;;
  *" stats "*) echo '{"total_size":4096}' ;;
esac
"""


@pytest.fixture
def faux(tmp_path):
    if SH is None:
        pytest.skip("sh absent")
    coffre = tmp_path / ".coffre-hors-site"
    (coffre / "bin").mkdir(parents=True)
    outils = tmp_path / "outils"
    outils.mkdir()

    def ecrire(chemin, texte):
        chemin.write_text(texte, encoding="utf-8", newline="\n")
        chemin.chmod(0o755)

    ecrire(outils / "docker", FAUX_DOCKER)
    for nom in ("ssh", "sleep"):
        ecrire(outils / nom, "#!/bin/sh\nexit 0\n")
    # Le verrou de la sauvegarde locale (descripteur 8) peut être « pris ».
    ecrire(outils / "flock", '#!/bin/sh\n[ "$2" != 8 ] || [ ! -e "$HOME/ko-local" ]\n')
    ecrire(coffre / "bin" / "restic", FAUX_RESTIC)
    (coffre / "acces-depot").write_text("", encoding="utf-8")

    class Faux:
        dossier = tmp_path

        def poser(self, nom):
            (tmp_path / nom).write_text("", encoding="utf-8")

        def lancer(self, texte):
            fichier = tmp_path / "script.sh"
            fichier.write_text(texte, encoding="utf-8", newline="\n")
            accueil = tmp_path.as_posix()
            # Chemin fait par sh lui-même : fonctionne aussi sous Git Bash.
            return subprocess.run(
                [SH, "-c", 'HOME=$(cd "$1" && pwd); export HOME; PATH="$HOME/outils:$PATH"; '
                           'export PATH; exec sh "$HOME/script.sh"', "sh", accueil],
                capture_output=True, text=True, encoding="utf-8", timeout=120, env=dict(os.environ))

        @property
        def appels(self):
            f = tmp_path / "appels"
            return f.read_text(encoding="utf-8").splitlines() if f.exists() else []

        @property
        def marque(self):
            return (coffre / "sur-place-inacheve-app").exists()

        def restauration(self, situation=None, plan=None, **options):
            res = self.lancer(sp.generer_script(CIBLE, plan or _plan(),
                                                situation or _situation(), **options))
            etat = (coffre / "dernier-sur-place").read_text(encoding="utf-8").split()
            assert int(etat[0]) == res.returncode and etat[2] == "app", res.stdout + res.stderr
            return res.returncode

    return Faux()


STOP, START = "stop -t 60 app-cron app-web", "start app-cron app-web"


def test_execution_complete_dans_l_ordre(faux):
    assert faux.restauration() == 0
    assert faux.appels == [STOP, "filet-dossiers", "filet-base", "restore",
                           "expulser", "recharge", START]
    assert "SELECT 1;" in (faux.dossier / "recharge").read_text(encoding="utf-8")
    assert not faux.marque


def test_execution_dump_incomplet_ne_touche_a_rien(faux):
    faux.poser("ko-fin")
    assert faux.restauration() == sp.CODE_DUMP
    assert faux.appels == []


def test_execution_filet_refuse_relance_l_application(faux):
    faux.poser("ko-filet")
    assert faux.restauration() == sp.CODE_FILET
    assert faux.appels == [STOP, "filet-dossiers", START]
    assert not faux.marque


@pytest.mark.parametrize("panne", ["ko-restore", "ko-psql"])
def test_execution_coupee_laisse_l_application_arretee(faux, panne):
    faux.poser(panne)
    assert faux.restauration() == sp.CODE_INACHEVE
    assert START not in faux.appels and faux.marque


def test_execution_base_morte_bruts_puis_dossier_vide(faux):
    faux.poser("ko-base")
    assert faux.restauration(vider_bases=True) == 0
    assert faux.appels == [STOP, "filet-dossiers", "stop -t 60 app-db", "brut", "restore", "vider",
                           "start app-db", "expulser", "recharge", START]


def test_execution_base_morte_sans_accord_ne_restaure_rien(faux):
    faux.poser("ko-base")
    assert faux.restauration() == sp.CODE_BASE
    assert "brut" in faux.appels and "vider" not in faux.appels and "restore" not in faux.appels
    assert faux.appels[-2:] == ["start app-db", START] and not faux.marque


def test_execution_base_morte_sans_bruts_ne_vide_rien(faux):
    faux.poser("ko-base")
    faux.poser("ko-brut")
    assert faux.restauration() == sp.CODE_FILET
    assert "vider" not in faux.appels and "restore" not in faux.appels
    assert faux.appels[-2:] == ["start app-db", START]


def test_execution_dump_de_securite_impossible(faux):
    """Base qui répond mais refuse son dump : fichiers bruts au coffre, puis
    vidée et rechargée seulement si c'est autorisé."""
    faux.poser("ko-dump")
    assert faux.restauration() == sp.CODE_BASE
    assert "brut" in faux.appels and "restore" not in faux.appels
    (faux.dossier / "appels").unlink()
    assert faux.restauration(vider_bases=True) == 0
    assert faux.appels.index("brut") < faux.appels.index("vider") < faux.appels.index("recharge")


def test_execution_reprise_sans_nouveau_filet(faux):
    s = _situation()
    s.reprise, s.marque, s.arreter, s.relancer = True, "coupee", (), ("app-web",)
    faux.poser("tout-arrete")
    faux.poser("ko-restore")
    (faux.dossier / ".coffre-hors-site" / "sur-place-inacheve-app").write_text("1 app-web")
    assert faux.restauration(s) == sp.CODE_INACHEVE and faux.marque
    (faux.dossier / "ko-restore").unlink()
    assert faux.restauration(s) == 0
    assert "filet-dossiers" not in faux.appels and "filet-base" not in faux.appels
    assert faux.appels[-1] == "start app-web" and not faux.marque


def test_execution_reprise_base_morte_sans_fichiers_bruts_envoyes(faux):
    """M6 (relecture bêta) : à la reprise, les fichiers à moitié rechargés
    d'une base ne partent PAS au coffre comme « état d'avant »."""
    s = _situation()
    s.reprise, s.marque, s.arreter, s.relancer = True, "coupee", (), ("app-web",)
    faux.poser("tout-arrete")
    faux.poser("ko-base")
    (faux.dossier / ".coffre-hors-site" / "sur-place-inacheve-app").write_text("1 app-web")
    assert faux.restauration(s) == sp.CODE_BASE
    assert "brut" not in faux.appels and "restore" not in faux.appels
    (faux.dossier / "appels").unlink()
    assert faux.restauration(s, vider_bases=True) == 0
    assert "brut" not in faux.appels and "vider" in faux.appels


def test_marques_par_conteneur_pour_la_sauvegarde_locale(faux):
    """M8 : coupée, les conteneurs touchés portent une marque que la
    sauvegarde de nuit locale lit ; réussie, elles partent."""
    dossier = faux.dossier / ".local/share/gestionnaire-serveur/restauration-inachevee"
    faux.poser("ko-restore")
    assert faux.restauration() == sp.CODE_INACHEVE
    assert (dossier / "app-web").exists() and (dossier / "app-db").exists()
    (faux.dossier / "ko-restore").unlink()
    s = _situation()
    s.reprise, s.marque, s.arreter, s.relancer = True, "coupee", (), ("app-web",)
    faux.poser("tout-arrete")
    assert faux.restauration(s) == 0
    assert not (dossier / "app-web").exists() and not (dossier / "app-db").exists()


def test_essai_execute_et_relu(faux):
    plan, s = _plan(), _situation()
    s.imbriques = ("/var/lib/app/media",)
    commande = sp.build_essai_cmd(CIBLE, plan, s)
    res = faux.lancer(commande)
    essai = sp.lire_essai(res.stdout, plan, s)
    assert essai.nouveaux == (1, 700) and essai.modifies == (1, 30) and essai.supprimes == 1, res
    assert essai.exemples == ["/var/lib/app/media/film"]
    assert len(essai.refus) == 1 and "media" in essai.refus[0]


# --------------------------------------------------------------------------- #
#                      Serveur vide, envoi de nuit, état                      #
# --------------------------------------------------------------------------- #
def test_creer_conteneurs_cree_le_reseau_partage_absent(faux):
    docker = faux.dossier / "outils" / "docker"
    docker.write_text(
        '#!/bin/sh\necho "$*" >> "$HOME/appels"\ncase "$*" in\n'
        '"network create "*) : > "$HOME/reseau" ;;\n'
        '*) [ -e "$HOME/reseau" ] || { echo "network web declared as external, but could not be '
        'found" >&2; exit 1; } ;;\nesac\n', encoding="utf-8", newline="\n")
    (faux.dossier / "app").mkdir()
    commande = sp.build_creer_conteneurs_cmd(_element(), "/opt/stacks")
    script = shlex.split(commande)[3].replace("cd /opt/stacks/app", 'cd "$HOME/app"')
    res = faux.lancer(script)
    assert res.returncode == 0, res.stdout
    assert faux.appels == ["compose up --no-start", "network create web", "compose up --no-start"]


def test_envoi_de_nuit_saute_une_application_inachevee(faux):
    (faux.dossier / ".coffre-hors-site" / "sur-place-inacheve-app").write_text("1 app-web")
    (faux.dossier / ".coffre-hors-site" / "elements.json").write_text("{}")
    res = faux.lancer(cs.generer_script_envoi(CIBLE, [_element(mode="arret")]))
    rapport = cs.lire_rapport(
        (faux.dossier / ".coffre-hors-site" / cs.FICHIER_RAPPORT).read_text(encoding="utf-8"))
    assert res.returncode == 1 and rapport[-1].partie == "inachevee"
    assert "filet-dossiers" not in faux.appels and STOP not in faux.appels


def test_etat_distingue_restauration_en_cours_et_envoi():
    texte = ("@@@COFFRE-HORS-SITE dernier-sur-place\n-1 1797650760 app\n"
             "@@@COFFRE-HORS-SITE en-cours\noui\n@@@COFFRE-HORS-SITE inacheves\napp\n")
    etat = ce.lire_etat(texte)
    assert etat.sur_place_en_cours and etat.occupe and not etat.envoi_en_cours
    assert etat.inacheves == ("app",)


@pytest.mark.skipif(RESTIC is None or SH is None, reason="restic absent")
def test_vrai_restic_ramene_et_supprime(tmp_path):
    """La sémantique dont tout dépend : seul le dossier inclus est touché."""
    source, voisin = tmp_path / "data" / "app", tmp_path / "data" / "voisin"
    source.mkdir(parents=True)
    voisin.mkdir()
    (source / "a").write_text("ancien")
    env = dict(os.environ, RESTIC_PASSWORD="x", RESTIC_REPOSITORY=str(tmp_path / "depot"))

    def restic(*args):
        return subprocess.run([RESTIC, *args], env=env, check=True, capture_output=True, text=True)

    restic("init")
    restic("backup", str(source))
    (source / "a").write_text("nouveau contenu")
    (source / "b").write_text("apparu")
    (voisin / "c").write_text("intact")
    restic("restore", "latest", "--target", "/", "--include", str(source),
           "--overwrite", "if-changed", "--delete")
    assert (source / "a").read_text() == "ancien"
    assert not (source / "b").exists() and (voisin / "c").exists()


# --------------------------------------------------------------------------- #
#                 Corrections de la relecture du 20/12/2026                   #
# --------------------------------------------------------------------------- #
BRUT_DB = _version("8", 61, ["/var/lib/postgresql/data"], "brut")
BRUT_DB = cr.Version(BRUT_DB.id, BRUT_DB.court, BRUT_DB.date, "app", BRUT_DB.chemins,
                     BRUT_DB.hote, "brut", "app-db")


def test_retour_arriere_avec_les_fichiers_bruts_d_une_base(faux):
    """M1 : l'état « avant » d'une base morte se remet, borné à son dossier."""
    versions = [D1, B1, DF, BRUT_DB]
    plan, erreurs = sp.construire_plan(versions, DF, _element())
    assert erreurs == [] and plan.bases == ((PG, BRUT_DB),)
    assert "fichiers bruts" in sp.contenu_du_plan(plan)
    # Ni un envoi normal ni des fichiers bruts ne deviennent « les dossiers ».
    assert sp.construire_plan(versions, D1, _element())[0].bases == ((PG, B1),)
    commande = sp.commande_restaurer_brut(plan, PG, BRUT_DB)
    assert "--include /var/lib/postgresql/data " in commande and "app-db:rw" in commande
    with pytest.raises(ValueError):
        cr.verifier_commande_principal(commande)
    autre = cr.Version(BRUT_DB.id, "x", BRUT_DB.date, "app", ("/srv",), "h", "brut", "app-db")
    with pytest.raises(ValueError):
        sp.commande_restaurer_brut(plan, PG, autre)
    assert faux.restauration(plan=plan) == 0
    assert faux.appels.index("restore") < faux.appels.index("stop -t 60 app-db")
    assert "recharge" not in faux.appels and faux.appels.count("restore") == 2


def test_fichiers_bruts_refuses_si_la_base_range_ailleurs():
    plan, _ = sp.construire_plan([D1, DF, BRUT_DB], DF, _element())
    texte = RECO.replace("/var/lib/postgresql/data|", "/var/lib/postgresql|")
    assert "fichiers bruts" in _situation(texte, plan=plan).refus[0]


def test_dossier_absent_mesure_sur_son_parent_et_pas_envoye():
    """M4 : un dossier absent ne bloque ni l'essai ni l'envoi préalable."""
    commande = sp.build_essai_cmd(CIBLE, _plan(), _situation())
    assert "V=absent" in commande and "dirname" in commande
    deux = _element(chemins=("/var/lib/app", "/var/lib/app/neuf"))
    version = _version("9", 0, ["/var/lib/app", "/var/lib/app/neuf"])
    plan, _ = sp.construire_plan([version, B1], version, deux)
    essai = sp.Essai(etats=("plein", "absent"))
    assert sp.chemins_a_envoyer(plan, essai) == ["/var/lib/app"]
    script = sp.generer_script(CIBLE, plan, _situation(plan=plan), essai)
    filet = next(l for l in script.split("\n") if "avant-restauration" in l and "restic:" in l)
    assert "/var/lib/app/neuf" not in filet


def test_verrou_de_la_sauvegarde_locale(faux):
    """M3 : même verrou que la sauvegarde automatique, sans y toucher."""
    from modules import planificateur
    assert sp.VERROU_SAUVEGARDE_LOCALE == planificateur.SERVER_BASE_REL + "/sauvegarde.lock"
    (faux.dossier / ".local" / "share" / "gestionnaire-serveur").mkdir(parents=True)
    faux.poser("ko-local")
    res = faux.lancer(sp.generer_script(CIBLE, _plan(), _situation()))
    assert res.returncode == sp.CODE_SAUVEGARDE and faux.appels == []


def test_application_arretee_telle_qu_elle_est_au_lancement(faux):
    """M3 : un conteneur démarré après la lecture est arrêté aussi ; une
    reprise refuse de continuer si l'application tourne de nouveau."""
    s = _situation()
    s.arreter = ()
    assert faux.restauration(s) == 0 and faux.appels[0] == STOP
    s = _reprise()
    (faux.dossier / ".coffre-hors-site" / "sur-place-inacheve-app").write_text("coupee 1 app-web")
    (faux.dossier / "appels").unlink()
    assert faux.restauration(s) == 1
    assert "restore" not in faux.appels and not any(a.startswith("stop") for a in faux.appels)


def test_redemarrage_automatique_suspendu_puis_retabli(faux):
    """F5 : `restart: always` ne relance pas l'application en route."""
    faux.poser("always")
    assert faux.restauration() == 0
    assert "update --restart unless-stopped app-cron" in faux.appels
    assert faux.appels[-1] == "update --restart always app-cron app-web"
    faux.poser("ko-restore")
    (faux.dossier / "appels").unlink()
    assert faux.restauration() == sp.CODE_INACHEVE
    assert not any("restart always" in a for a in faux.appels)


def test_base_lente_attendue_plus_longtemps():
    """M5 : socket acceptée, attente prolongée tant que la base démarre."""
    script = sp.generer_script(CIBLE, _plan(), _situation())
    assert 'pg_isready -q -U "${POSTGRES_USER:-postgres}"' in script
    assert f"[ $n -lt {sp.ATTENTE_DEMARRAGE_S} ] && \"$2\"" in script
    assert "attendre repond_1 demarre_1" in script and "docker stop -t 60" in script


def test_conservation_garde_tous_les_etats_avant_restauration():
    """M6 : la règle « un par jour » ne s'applique plus à eux."""
    assert "--keep-tag avant-restauration" in cr.build_nettoyage_cmd(cr.Retention(), "/srv/c", "p")
    script = cs.generer_script_nettoyage("/srv/c", "p", cr.Retention())
    filets = cr.build_nettoyage_filets_cmd("/srv/c", "p")
    assert filets in script and "--tag avant-restauration" in filets
    assert f"--keep-within {cr.GARDE_FILETS}" in filets


def test_mariadb_supprime_les_bases_que_le_dump_recree():
    """F3 : les tables apparues depuis ne restent pas."""
    maria = cr.BaseCoffre("mariadb", "app-maria", "root", "MARIADB_ROOT_PASSWORD")
    element = _element(bases=(maria,))
    dump = _version("2", 2, ["/app/mariadb-app-maria.sql"])
    plan, _ = sp.construire_plan([D1, dump], D1, element)
    texte = RECO.replace("app-db", "app-maria").replace("/var/lib/postgresql/data", "/var/lib/mysql")
    script = sp.generer_script(CIBLE, plan, _situation(texte, plan=plan))
    assert "DROP DATABASE IF EXISTS" in script and "mysql|sys|information_schema" in script
    assert script.index("DROP DATABASE") < script.index("Rechargement") + 400


def test_message_de_fin_prudent():
    """F1, F2 : un code inconnu ne dit jamais « rien n'a été modifié »."""
    assert "incertain" in sp.message_fin(9)[0]
    assert "aucune donnée" in sp.message_fin(1)[0]
    assert "reste à terminer" in sp.message_fin(1, reprise=True)[0]
    assert "reste à terminer" not in sp.message_fin(sp.CODE_INACHEVE, reprise=True)[0]


def test_nom_de_projet_compose_et_bases_contenues():
    """F4, M8."""
    assert sp.nom_projet_compose("/opt/stacks/Mon.App") == "monapp"
    assert "monapp" in sp.build_reconnaissance_cmd(_element(pile="/opt/stacks/Mon.App"), "/opt/stacks")
    texte = RECO.replace("@@@SUR-PLACE stack", "@@@SUR-PLACE bases 1\npostgres\napp\nwiki\n@@@SUR-PLACE stack")
    assert _situation(texte).bases_contenues == {"app-db": ["app", "wiki"]}
