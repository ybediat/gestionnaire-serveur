"""Le serveur fait foi : reprise des réglages depuis le script installé."""
from __future__ import annotations

from dataclasses import replace

import pytest

from core import backup_sources as bs
from core import etat_serveur, programme_serveur as ps, reprise_programme as rp
from core.backup_storage import destination_sauvegarde
from core.pg_accounts import PgAccount
from modules.planificateur import comparer_programme, generer_script
from tests import test_programme_serveur as modele
from tests.test_programme_serveur import BASE


def _sources():
    premiere, seconde = modele._sources()
    return [replace(premiere, maintenance="nextcloud_occ"), seconde]



DISQUE = {
    "backup_target": "disque_externe", "backup_target_chiffre": True,
    "backup_target_source": "/dev/mapper/sauvegardes", "crypt_mount": "/mnt/sauvegardes",
    "crypt_mapper": "sauvegardes", "crypt_luks_uuid": "1234-abcd",
}
COPIE = {
    "backup_remote_enabled": True, "backup_remote_host": "10.8.0.2",
    "backup_remote_port": 2222, "backup_remote_user": "backupdrop",
    "backup_remote_dir": "/srv/recues", "backup_remote_key_path": "/home/admin/.ssh/replique",
    "backup_remote_retention_jours": 30, "backup_remote_retention_posee": 0,
}
DEPART = {**BASE, "backup_target": "interne", "backup_dir": "/srv/sauvegardes",
          "backup_target_chiffre": False, "backup_target_source": "",
          "crypt_mount": "/mnt/sauvegardes", "crypt_mapper": "sauvegardes",
          "crypt_luks_uuid": "", "kuma_push_url": "", **COPIE,
          "backup_remote_enabled": False, rp.CLE_REFERENCE: ""}


def _script(config, sources):
    return generer_script(config, destination_sauvegarde(config), sources, [])


def _appliquer(script, config, sources):
    """Réglages et registre après la reprise, puis le verdict de comparaison."""
    reprise = rp.preparer(script, config, sources, [])
    apres = {**config, **reprise.reglages}
    registre = sources if reprise.sources is None else reprise.sources
    verdict = comparer_programme(
        script, apres, destination_sauvegarde(apres), registre, [])
    return reprise, apres, registre, verdict


@pytest.mark.parametrize("serveur, change", [
    # Nombre de versions gardées : le cas signalé le 29/12/2026.
    ({}, lambda s: [replace(s[0], retention_archive=3, retention_base=3), s[1]]),
    ({}, lambda s: s[:1]),                                   # une application en moins
    ({}, lambda s: [replace(s[0], base_maria=None), s[1]]),  # contenu différent
    ({"backup_dir": "/srv/ailleurs"}, lambda s: s),
    (DISQUE, lambda s: s),
    ({**DISQUE, "backup_target_chiffre": False,
      "backup_target_source": "/dev/disk/by-uuid/11-22"}, lambda s: s),
    ({"backup_remote_enabled": True}, lambda s: [s[0], replace(s[1], copie_distante=True)]),
    ({"kuma_push_url": "https://k.example/api/push/abc123"}, lambda s: s),
])
def test_apres_la_reprise_il_n_y_a_plus_d_ecart(serveur, change):
    script = _script({**DEPART, **serveur}, change(_sources()))
    ici = {**DEPART, "backup_remote_enabled": bool(serveur.get("backup_remote_enabled"))}
    reprise, _apres, _registre, verdict = _appliquer(script, ici, _sources())
    assert reprise
    assert verdict == (ps.IDENTIQUE, [])
    # Et une seconde reprise n'a plus rien à faire.
    assert not rp.preparer(script, _apres, _registre, [])


def test_application_inconnue_ici_est_reprise_et_celle_en_trop_seulement_decochee():
    toutes = _sources()
    script = _script(DEPART, toutes[:1])
    _r, _c, registre, verdict = _appliquer(script, DEPART, toutes[1:])
    assert verdict == (ps.IDENTIQUE, [])
    assert {s.id: s.auto for s in registre} == {toutes[0].id: True, toutes[1].id: False}


def test_le_nom_affiche_ici_est_garde():
    script = _script(DEPART, _sources())
    ici = [replace(_sources()[0], libelle="Mon nuage", retention_archive=9, retention_base=9),
           _sources()[1]]
    _r, _c, registre, _v = _appliquer(script, DEPART, ici)
    assert registre[0].libelle == "Mon nuage"
    assert registre[0].retention_archive == _sources()[0].retention_archive


def test_un_changement_d_ici_n_est_pas_efface():
    """Script inchangé depuis la dernière reprise : l'écart vient d'ici."""
    script = _script(DEPART, _sources())
    config = {**DEPART, rp.CLE_REFERENCE: rp.empreinte(script)}
    assert not rp.a_reprendre(script, config)
    autre = _script(DEPART, _sources()[:1])
    assert rp.a_reprendre(autre, config)


def test_empreinte_ignore_le_pc_qui_a_installe():
    depuis_a = _script({**DEPART, "host": "192.168.1.10"}, _sources())
    depuis_b = _script({**DEPART, "host": "10.8.0.1"}, _sources())
    assert depuis_a != depuis_b
    assert rp.empreinte(depuis_a) == rp.empreinte(depuis_b.replace("\n", "\r\n"))


def test_script_inconnu_ou_plus_recent_n_est_pas_repris():
    recent = _script(DEPART, _sources()).replace(
        ps.LIGNE_VERSION, f"#  Version du programme : {ps.VERSION_PROGRAMME + 1}")
    for script in ("", None, "echo bonjour", recent):
        assert not rp.a_reprendre(script, DEPART)


def test_la_verification_du_disque_n_est_jamais_perdue():
    """Le script écrit dans le dossier du disque sans vérifier qu'il est branché."""
    script = _script({**DEPART, "backup_dir": "/mnt/sauvegardes"}, _sources())
    ici = {**DEPART, **DISQUE}
    assert rp.reglages_destination(ps.lire_script(script), ici) == {}
    # Garde absente ou réécrite à la main : rien n'est deviné.
    ancien = ps.lire_script(_script(ici, _sources()))
    for garde in ("", "true", "mountpoint -q /mnt/sauvegardes", "sh -c 'exit 0'", "'"):
        ancien.garde = garde
        assert rp.reglages_destination(ancien, DEPART) == {}


def test_autre_disque_chiffre_oublie_l_ancien_identifiant():
    ailleurs = {**DISQUE, "crypt_mapper": "copies", "backup_target_source": "/dev/mapper/copies"}
    script = _script({**DEPART, **ailleurs}, _sources())
    repris = rp.reglages_destination(ps.lire_script(script), {**DEPART, **DISQUE})
    assert repris["crypt_mapper"] == "copies" and repris["crypt_luks_uuid"] == ""


def test_valeurs_du_serveur_controlees():
    """Le script est une donnée extérieure : pas de valeur hors des règles."""
    programme = ps.lire_script(_script(DEPART, _sources()))
    programme.destination = "/srv/a b;c"
    programme.garde = rp.build_dossier_interne_check_cmd(programme.destination)
    assert rp.reglages_destination(programme, DEPART) == {}
    programme.commande_copie = "( cd /srv && rsync -e 'ssh -i /x -p 22' . a@b: )"
    assert rp.reglages_copie(programme, DEPART) == {}
    programme.sources[0].brut = {**programme.sources[0].brut, "id": "../etc"}
    assert rp._source_du_script(programme.sources[0], None, []) is None


def test_ancien_programme_sans_detail_garde_la_description_d_ici():
    programme = ps.lire_script(_script(DEPART, _sources()))
    programme.sources[0].brut, programme.sources[0].garder = {}, 9
    registre = rp.sources_reprises(programme, _sources(), [])
    assert registre[0].retention_archive == 9
    assert bs.en_dict(registre[0])["archive"] == bs.en_dict(_sources()[0])["archive"]


def test_reference_rangee_sur_le_serveur_et_controlee():
    assert etat_serveur.valeur_acceptable(rp.CLE_REFERENCE, "")
    assert etat_serveur.valeur_acceptable(rp.CLE_REFERENCE, "a" * 64)
    assert not etat_serveur.valeur_acceptable(rp.CLE_REFERENCE, "rm -r")
    assert etat_serveur.valeur_acceptable(rp.CLE_NON_REPRISES, ["nextcloud", "mon-app-2"])
    assert not etat_serveur.valeur_acceptable(rp.CLE_NON_REPRISES, ["a; b"])


# --- Relecture de la PR 13 (29/12/2026) ---
@pytest.mark.parametrize("dossier", ["/mnt/sauvegardes", "/mnt/sauvegardes/app"])
def test_dossier_du_disque_sans_verification_jamais_repris_meme_en_dossier_simple(dossier):
    script = _script({**DEPART, "backup_dir": dossier}, _sources())
    assert rp.reglages_destination(ps.lire_script(script), DEPART) == {}
    reste = rp.non_repris(script, DEPART, _sources(), [])
    _v, ecarts = comparer_programme(
        script, DEPART, destination_sauvegarde(DEPART), _sources(), [])
    assert reste.destination and not reste.applications
    assert {e.cle for e in ecarts} == reste.ecarts           # rien ne passe pour un choix d'ici
    assert "disque système" in reste.messages[0]


def test_dossier_voisin_du_disque_est_repris():
    script = _script({**DEPART, "backup_dir": "/mnt/sauvegardes2"}, _sources())
    assert rp.reglages_destination(ps.lire_script(script), DEPART) == {
        "backup_dir": "/mnt/sauvegardes2"}
    assert not rp.non_repris(script, DEPART, _sources(), []).messages


def test_application_impossible_a_reprendre_est_dite_et_pas_retiree():
    # Le serveur sauvegarde la première avec un compte absent de ce PC.
    toutes = _sources()
    toutes[0] = replace(toutes[0], base_maria=None, base=bs.BaseSpec("postgres", "admin"))
    comptes = [PgAccount("admin", "Admin", "postgres")]
    script = generer_script(DEPART, destination_sauvegarde(DEPART), toutes, comptes)
    ici = toutes[1:]
    assert rp.non_reprises(script, ici, []) == [toutes[0].id]
    assert rp.non_reprises(script, ici, comptes) == []
    assert rp.inconnues(script, ici, DEPART) == [toutes[0].libelle]
    assert rp.inconnues(script, toutes, DEPART) == []
    assert rp.sources_reprises(ps.lire_script(script), ici, []) is None
    apres = {**DEPART, rp.CLE_REFERENCE: rp.empreinte(script),
             rp.CLE_NON_REPRISES: [toutes[0].id]}
    assert rp.inconnues(script, ici, apres) == [toutes[0].libelle]
    reste = rp.non_repris(script, apres, ici, [])
    _v, ecarts = comparer_programme(script, DEPART, destination_sauvegarde(DEPART), ici, [])
    assert reste.applications and {e.cle for e in ecarts} == reste.ecarts
    assert toutes[0].libelle in reste.messages[0] and "« admin » manque" in reste.messages[0]
    # Déclarée ici avec un autre contenu : le contenu du serveur n'est pas repris.
    ici = _sources()
    reste = rp.non_repris(script, DEPART, ici, [])
    _v, ecarts = comparer_programme(script, DEPART, destination_sauvegarde(DEPART), ici, [])
    assert reste.applications and {e.cle for e in ecarts} == reste.ecarts


def test_application_retiree_ici_par_l_utilisateur_reste_un_changement():
    """« Ne plus protéger » : l'écart reste affiché, et l'appliquer n'alerte pas.

    Même si le script ne permettrait pas de la refaire (ancien programme)."""
    script = _script(DEPART, _sources())
    sans_detail = rp.programme_serveur._RE_MANIFESTE.sub("printf %s x | sed \"s/__GS_TS__/", script)
    for texte in (script, sans_detail):
        config = {**DEPART, rp.CLE_REFERENCE: rp.empreinte(texte), rp.CLE_NON_REPRISES: []}
        reste = rp.non_repris(texte, config, _sources()[1:], [])
        assert not reste.ecarts and not reste.applications
        assert rp.inconnues(texte, _sources()[1:], config) == []
        # Un autre PC vient de réinstaller : là, on ne peut pas savoir.
        assert rp.inconnues(texte, _sources()[1:], {**config, rp.CLE_REFERENCE: "a" * 64})


def test_verification_avant_effacement_n_efface_rien():
    from core import montages
    cmd = montages.build_verifier_effacement_cmd("/dev/sdd", 1000, "ABC", ["x-1"])
    assert "wipefs" not in cmd and "mkfs" not in cmd and "luksFormat" not in cmd
    # Mêmes contrôles que ceux de l'effacement, qui les rejoue.
    garde = montages._script_garde_identite(1000, "ABC", montages.CODE_REFUS_FORMATAGE, ["x-1"])
    import shlex
    assert garde in shlex.split(cmd)[-1]
    efface = montages.build_formater_cmd("/dev/sdd", 1000, "ABC", "copies", False, "", ["x-1"])
    assert garde in shlex.split(efface)[-1]
