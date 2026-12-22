"""Tests de core/coffre_etat.py (page « Coffre hors-site ») et des réponses
factices de la page : lecture d'état, phrases, versions, édition des
éléments, page visible seulement coffre installé."""
from __future__ import annotations

import json
import os
import re

import pytest

from core import coffre_etat as ce
from core import coffre_installation as ci
from core import coffre_rapatriement as rap
from core import coffre_restic as cr
from core import coffre_scripts as cs
from core.fake_fixtures import FIXTURES, FIXTURES_DIR, load_fixture_body


def _fixture(nom: str) -> str:
    with open(os.path.join(FIXTURES_DIR, nom), encoding="utf-8") as fh:
        return fh.read()


def _reponse_factice(cmd: str):
    """(corps, code) de la première fixture qui reconnaît `cmd`, None sinon."""
    for motif, spec, code in FIXTURES:
        if re.search(motif, cmd):
            return load_fixture_body(spec), code
    return None


# ---------------------------------------------------------------- lecture d'état
def test_lire_etat_fixture():
    etat = ce.lire_etat(_fixture("coffre_etat.txt"))
    assert etat.reglages is not None and etat.reglages.host == "192.168.1.20"
    assert [e.id for e in etat.elements] == ["opencloud", "nextcloud"]
    assert etat.erreurs_elements == []
    assert etat.dernier_code == 0 and etat.dernier_epoch == 1797650760
    assert [l.partie for l in etat.rapport] == [
        "dossiers", "dossiers", "base-postgres-postgres-nextcloud"]
    assert etat.mdp_recopie and etat.envoi_installe


def test_lire_etat_vide_ou_bruit():
    etat = ce.lire_etat("")
    assert etat.reglages is None and etat.elements == [] and etat.dernier_code is None
    assert not etat.mdp_recopie and not etat.envoi_installe
    # Dernier envoi illisible : ignoré, pas d'exception.
    etat = ce.lire_etat("@@@COFFRE-HORS-SITE dernier-envoi\nabc def\n")
    assert etat.dernier_code is None


def test_commande_etat_sans_secret():
    cmd = ce.build_lire_etat_cmd()
    assert "mdp-depot" not in cmd.replace("mdp-recopie", "")
    assert "acces-depot" not in cmd
    for nom in ("reglages.json", "elements.json", "dernier-envoi", "dernier-envoi.jsonl"):
        assert f"@@@COFFRE-HORS-SITE {nom};" in cmd


def test_resume_dernier_envoi():
    etat = ce.EtatCoffre()
    assert ce.resume_dernier_envoi(etat) == ("Aucun envoi pour l'instant.", "info")
    for code, niveau in ((0, "reussite"), (3, "probleme"), (1, "probleme"), (75, "probleme")):
        etat = ce.EtatCoffre(dernier_code=code, dernier_epoch=1797650760)
        phrase, n = ce.resume_dernier_envoi(etat, maintenant=1797650760 + 3600)
        assert n == niveau
        assert re.search(r"\d\d/\d\d/\d{4} à \d\d:\d\d", phrase)


def test_date_epoch_illisible():
    assert ce.date_epoch("abc") == "date inconnue"
    assert ce.date_epoch(None) == "date inconnue"


def test_libelle_partie():
    assert ce.libelle_partie("dossiers") == "dossiers"
    assert ce.libelle_partie("base-postgres-postgres-nextcloud") == "base postgres-nextcloud"
    assert ce.libelle_partie("base-mariadb-db") == "base db"
    assert ce.libelle_partie("ouverture") == "tunnel"


def test_lignes_derniere_nuit():
    etat = ce.lire_etat(_fixture("coffre_etat.txt"))
    lignes = ce.lignes_derniere_nuit(etat)
    assert len(lignes) == 3
    assert all(niveau == "reussite" for _p, niveau in lignes)
    assert lignes[0][0].startswith("OpenCloud (dossiers) : ")
    assert lignes[2][0].startswith("Nextcloud (base postgres-nextcloud) : ")
    # Accords : « 0 nouveau fichier, 1 modifié ».
    assert "0 nouveau fichier, 1 modifié)" in lignes[2][0]


def test_lignes_derniere_nuit_tunnel_et_preparation():
    rapport = "\n".join(json.dumps(o) for o in (
        {"element": "tunnel", "partie": "ouverture", "code": 1, "fin": 1},
        {"element": "opencloud", "partie": "preparation", "code": 1, "fin": 2},
    ))
    etat = ce.lire_etat(
        _fixture("coffre_etat.txt").split("@@@COFFRE-HORS-SITE dernier-envoi.jsonl")[0]
        + "@@@COFFRE-HORS-SITE dernier-envoi.jsonl\n" + rapport + "\n"
    )
    lignes = ce.lignes_derniere_nuit(etat)
    assert "tunnel" in lignes[0][0] and lignes[0][1] == "probleme"
    assert lignes[1][0].startswith("OpenCloud : ") and lignes[1][1] == "probleme"


# ---------------------------------------------------------------- versions
def test_lire_coffre_fixture():
    lecture = ce.lire_coffre(_fixture("coffre_versions.txt"))
    assert not lecture.tunnel_ferme
    assert len(lecture.versions) == 6
    assert {v.element_id for v in lecture.versions} == {"opencloud", "nextcloud", cr.ELEMENT_LISTE}
    assert all(v.hote == cr.HOTE_VERSIONS for v in lecture.versions)
    assert lecture.stats is not None and lecture.stats.versions == 6
    # La fixture reste « normale » : aucune anomalie signalée.
    assert cr.anomalies_versions(lecture.versions) == []


def test_lire_coffre_tunnel_ferme():
    lecture = ce.lire_coffre(f"bruit\n{ci.MARQUE_TUNNEL_KO}\n")
    assert lecture.tunnel_ferme and lecture.versions == [] and lecture.stats is None


def test_commande_versions_lecture_seule():
    cmd = ce.build_lire_coffre_cmd(cr.CibleCoffre("192.168.1.20"))
    # Seul `rm -f` autorisé : la socket du tunnel.
    for mot in ("forget", "prune", "--delete", "rm -r"):
        assert mot not in cmd
    assert cmd.count("rm -f") == cmd.count("rm -f -- \"$HOME\"/.coffre-hors-site/tunnel.sock")


# ---------------------------------------------------------------- édition
def test_lire_noms_et_chemins():
    assert ce.lire_noms("b\nA\n\nb\nnom invalide !\n") == ["A", "b"]
    chemins = ce.proposer_chemins(_fixture("coffre_montages.txt") + "/var/run/docker.sock\n")
    assert chemins == ["/var/lib/opencloud", "/etc/opencloud"]


def test_mode_propose():
    assert ce.mode_propose("Nextcloud") == "maintenance_nextcloud"
    assert ce.mode_propose("nextcloud-db") == ""
    assert ce.mode_propose("opencloud") == "arret"
    assert ce.mode_propose("sftpgo") == ""


def test_bases_texte_aller_retour():
    texte = "postgres postgres-nextcloud nextcloud\nmariadb db root MYSQL_ROOT_PASSWORD\n"
    element = ce.nouvel_element(libelle="Nextcloud", conteneur="nextcloud",
                                chemins_texte="/var/www/html/data\n", mode="maintenance_nextcloud",
                                bases_texte=texte)
    assert ce.bases_en_texte(element.bases).split("\n") == [
        "postgres postgres-nextcloud nextcloud", "mariadb db root MYSQL_ROOT_PASSWORD"]
    with pytest.raises(ValueError):
        ce.bases_depuis_texte("postgres")
    with pytest.raises(ValueError):
        ce.nouvel_element(libelle="X", conteneur="x", chemins_texte="", mode="",
                          bases_texte="oracle base")


def test_nouvel_element_identifiant_libre():
    element = ce.nouvel_element(libelle="Open Cloud", conteneur="opencloud",
                                chemins_texte="/var/lib/opencloud", mode="arret",
                                bases_texte="", ids_pris=("open-cloud", "open-cloud-2"))
    assert element.id == "open-cloud-3"
    # Un élément modifié garde son identifiant (son étiquette au coffre).
    modifie = ce.nouvel_element(libelle="Autre nom", conteneur="opencloud",
                                chemins_texte="/var/lib/opencloud", mode="arret",
                                bases_texte="", ident="open-cloud")
    assert modifie.id == "open-cloud"
    assert ce.description_element(modifie) == "1 dossier(s)"


def test_message_fin_envoi():
    assert ce.message_fin_envoi(0)[1] == "reussite"
    assert ce.message_fin_envoi(3)[1] == "info"
    assert "occupé" in ce.message_fin_envoi(cr.CODE_DEJA_EN_COURS)[0]
    assert ce.message_fin_envoi(None) == ("Envoi interrompu.", "probleme")


# ---------------------------------------------------------------- page et simulation
def test_page_visible_seulement_coffre_installe():
    from modules.coffre import get_page

    page = get_page()
    assert page.page_id == "coffre"
    assert page.visible_si == cr.build_coffre_installe_cmd()


def test_pages_ordinaires_sans_condition():
    from ui.main_window import PageDef

    assert PageDef("x", "X", 1, object).visible_si == ""


def test_reponses_factices_de_la_page():
    """Chaque commande de la page a sa réponse factice (et pas celle d'un
    motif générique plus bas dans la table)."""
    reglages = ci.ReglagesCoffre(host="192.168.1.20")
    attendus = {
        cr.build_coffre_installe_cmd(): "",
        ce.build_lire_etat_cmd(): _fixture("coffre_etat.txt"),
        ce.build_lire_coffre_cmd(reglages.cible): _fixture("coffre_versions.txt"),
        ce.build_montages_cmd("opencloud"): _fixture("coffre_montages.txt"),
        cr.build_lire_fichier_cmd(cr.FICHIER_ELEMENTS): _fixture("coffre_elements.json"),
        ce.build_envoyer_maintenant_cmd(): _fixture("coffre_envoi.txt"),
        cr.build_ecrire_fichier_cmd(cr.FICHIER_ELEMENTS): "",
        cr.build_ecrire_fichier_cmd(ci.FICHIER_REGLAGES): "",
        cr.build_ecrire_fichier_cmd(cs.SCRIPT_ENVOI): "",
        ci.build_mdp_recopie_cmd(): "",
        ci.build_lire_liste_cmd(reglages.cible): _fixture("coffre_elements.json"),
        ci.build_lire_liste_cmd(reglages.cible, "05a1b2c3" * 8): _fixture("coffre_elements.json"),
        ci.build_verifier_depot_cmd(reglages.cible, essai=True): ci.MARQUE_DEPOT_EXISTANT + "\n",
        cr.build_verifier_pile_cmd(cr.ElementCoffre(
            "a", "A", "a", ("/d",), "arret", pile="/opt/stacks/a")): "",
    }
    for cmd, corps in attendus.items():
        reponse = _reponse_factice(cmd)
        assert reponse == (corps, 0), cmd
    corps, code = _reponse_factice(ci.build_relire_mdp_cmd())
    assert code == 0 and "simulation" in corps


def test_fixture_envoi_suit_le_script():
    """Les lignes de la fixture d'envoi sont celles que le script écrit."""
    elements, _ = cr.lire_elements(_fixture("coffre_elements.json"))
    script = cs.generer_script_envoi(cr.CibleCoffre("192.168.1.20"), elements)
    messages = set(re.findall(r'log "([^"$]+)', script))
    for ligne in _fixture("coffre_envoi.txt").strip().split("\n"):
        texte = re.sub(r"^\[[^]]+\] ", "", ligne)
        texte = re.sub(r", code 0$", ", code ", texte)
        assert texte in messages or texte.rstrip() + " " in messages or \
            any(m.startswith(texte) for m in messages), texte


def _etat_avec(rapatriement: str, verrou: str):
    texte = _fixture("coffre_etat.txt")
    texte = re.sub(r"(dernier-rapatriement\n).*", lambda m: m.group(1) + rapatriement, texte)
    return ce.lire_etat(texte.replace("en-cours\nnon", "en-cours\n" + verrou))


def test_rapatriement_en_cours_n_est_pas_un_envoi():
    etat = _etat_avec("-1 1797762672 coffre-opencloud", "oui")
    assert etat.rapatriement_en_cours and etat.occupe and not etat.envoi_en_cours
    assert not ce.resume_dernier_envoi(etat)[0].startswith("Un envoi est en cours")
    phrase, niveau = rap.phrase_rapatriement(etat.rapatriement, etat.rapatriement_en_cours)
    assert "en cours" in phrase and "opencloud" in phrase and niveau == "info"


def test_rapatriement_coupe_net_puis_termine():
    # Marque de départ sans verrou : le script a été tué.
    etat = _etat_avec("-1 1797762672 coffre-opencloud", "non")
    phrase, niveau = rap.phrase_rapatriement(etat.rapatriement, etat.rapatriement_en_cours)
    assert "coupé" in phrase and niveau == "probleme" and not etat.occupe
    etat = _etat_avec("0 1797762672 coffre-opencloud", "oui")
    assert etat.envoi_en_cours and not etat.rapatriement_en_cours
    phrase, niveau = rap.phrase_rapatriement(etat.rapatriement, False)
    assert "rapatriée" in phrase and niveau == "reussite"
    assert rap.phrase_rapatriement(None, False) == ("", "")


def test_nuit_sautee_parce_que_le_coffre_etait_occupe():
    etat = ce.lire_etat(re.sub(r"(dernier-envoi\n)0 ", r"\g<1>75 ", _fixture("coffre_etat.txt")))
    phrase, niveau = ce.resume_dernier_envoi(etat)
    assert "sauté" in phrase and "occupé" in phrase and niveau == "probleme"


def test_la_liste_des_applications_a_un_nom_lisible():
    ligne = json.dumps({"element": cr.ELEMENT_LISTE, "partie": "liste", "code": 0, "fin": 1})
    etat = ce.lire_etat("@@@COFFRE-HORS-SITE dernier-envoi.jsonl\n" + ligne + "\n")
    assert ce.lignes_derniere_nuit(etat)[0][0].startswith(cr.LIBELLE_LISTE)
    assert cr.nom_affiche(cr.ELEMENT_LISTE) == cr.LIBELLE_LISTE
    assert cr.nom_affiche("opencloud") == "opencloud"
    # Identifiant réservé : une application de ce nom en reçoit un autre.
    element = ce.nouvel_element(libelle="Liste du coffre", conteneur="x", chemins_texte="/d",
                                mode="arret", bases_texte="")
    assert element.id != cr.ELEMENT_LISTE


def test_envoi_en_cours_lu_par_le_verrou():
    """« En cours » se lit sur le verrou flock du script, pas avec `pgrep -f`
    (la lecture contient le chemin du script et se reconnaîtrait elle-même)."""
    cmd = ce.build_lire_etat_cmd()
    assert "pgrep" not in cmd
    assert "flock -n" in cmd and cr.FICHIER_VERROU in cmd
    etat = ce.lire_etat(_fixture("coffre_etat.txt"))
    assert etat.envoi_en_cours is False
    sortie = _fixture("coffre_etat.txt").replace(
        "@@@COFFRE-HORS-SITE en-cours\nnon", "@@@COFFRE-HORS-SITE en-cours\noui")
    etat = ce.lire_etat(sortie)
    assert etat.envoi_en_cours is True
    phrase, niveau = ce.resume_dernier_envoi(etat)
    assert phrase.startswith("Un envoi est en cours") and niveau == "info"


def test_envoyer_maintenant_detache_de_la_connexion():
    """Le script tourne dans sa propre session (setsid) : fermer l'appli ou
    perdre la connexion n'arrête pas l'envoi ; l'appli suit son journal."""
    cmd = ce.build_envoyer_maintenant_cmd()
    assert cmd.startswith("sh -c ")
    assert "setsid -w nohup" in cmd and "< /dev/null &" in cmd
    assert 'tail -n +1 --pid="$P" -f' in cmd and 'wait "$P"' in cmd
    assert cs.SCRIPT_ENVOI in cmd and ce.FICHIER_JOURNAL_DEMANDE in cmd
    cr.verifier_commande_principal(cmd)


def test_suivi_arrete_n_est_pas_un_echec():
    message, niveau = ce.message_fin_envoi(-1)
    assert "continue sur le serveur" in message and niveau == "info"


# Vraie ligne du rapport, relevée sur le serveur de Yannis le 20/12/2026
# (premier envoi d'OpenCloud) : le format écrit par le script de nuit.
_LIGNE_REELLE = (
    '{"element":"opencloud","partie":"dossiers","code":0,"fin":1797725022,"resume":'
    '{"message_type":"summary","files_new":4957,"files_changed":0,"files_unmodified":0,'
    '"dirs_new":3183,"dirs_changed":0,"dirs_unmodified":0,"data_blobs":866,"tree_blobs":3115,'
    '"data_added":102449859,"data_added_packed":61360454,"total_files_processed":4957,'
    '"total_bytes_processed":101311047,"total_duration":11.775363638,'
    '"backup_start":"2026-12-20T00:03:30.70137336Z","backup_end":"2026-12-20T00:03:42.476737038Z",'
    '"snapshot_id":"b3641da2f300e0db96dbf2a15f98c577232a8fa6bfd021cc79f84cecac6da8a4"}}'
)


def test_rapport_reel_du_serveur():
    from core import coffre_scripts as cs

    (ligne,) = cs.lire_rapport(_LIGNE_REELLE + "\n")
    assert (ligne.element, ligne.partie, ligne.code, ligne.fin) == ("opencloud", "dossiers", 0, 1797725022)
    assert ligne.resume.fichiers_nouveaux == 4957
    assert ligne.resume.octets_ajoutes_stockes == 61360454
    assert ligne.resume.version == "b3641da2"
    assert cr.libelle_resume(ligne.resume) == (
        "58,5 Mo ajoutés au coffre (4957 nouveaux fichiers, 0 modifié) en 12 s."
    )


def test_pile_dans_la_liste_et_le_rapport():
    el = cr.ElementCoffre("oc", "OC", "oc", ("/etc/oc",), "", (), True, "/opt/stacks/oc")
    assert "compose et .env" in ce.description_element(el)
    assert ce.libelle_partie("pile") == "compose et .env"
    nouvel = ce.nouvel_element(libelle="OC", conteneur="oc", chemins_texte="/etc/oc",
                               mode="", bases_texte="", pile="/opt/stacks/oc")
    assert nouvel.pile == "/opt/stacks/oc"


def test_vieil_envoi_reussi_n_est_plus_vert():
    """Relecture du 21/12/2026 (F5) : plus rien ne part depuis 5 jours."""
    etat = ce.EtatCoffre(dernier_code=0, dernier_epoch=1797650760)
    phrase, niveau = ce.resume_dernier_envoi(etat, maintenant=1797650760 + 5 * 86400)
    assert niveau == "probleme" and "il y a 5 jours" in phrase
    phrase, niveau = ce.resume_dernier_envoi(etat, maintenant=1797650760 + 86400)
    assert niveau == "reussite"


def test_dossier_de_base_copie_a_chaud_avertit():
    """F6 : /var/lib/mysql proposé en mode « en marche » est signalé."""
    chemins = ["/var/www/html", "/var/lib/mysql"]
    assert ce.dossiers_de_base(chemins) == ["/var/lib/mysql"]
    assert "/var/lib/mysql" in ce.avertissement_base_a_chaud(chemins, "")
    assert ce.avertissement_base_a_chaud(chemins, "arret") == ""
    assert ce.avertissement_base_a_chaud(["/var/lib/postgresql/data"], "")
    assert ce.avertissement_base_a_chaud(["/var/www/html"], "") == ""
    assert ce.dossiers_de_base(["/var/lib/mysqlx"]) == []
