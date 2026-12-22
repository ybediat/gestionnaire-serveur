"""Règle unique des emplacements sur le serveur (core/chemins_serveur.py)."""
import pytest

from core import chemins_serveur as cs


# --------------------------------------------------------------- socle
@pytest.mark.parametrize("chemin, motif", [
    ("", "Indiquez"),
    ("E:\\stacks", "Windows"),
    ("C:/stacks", "Windows"),
    ("~/stacks", "« ~ »"),
    ("srv/stacks", "commence par « / »"),
    ("/srv/a\nb", "invisible"),
    ("/srv/../etc", "« .. »"),
    ("/srv/mes stacks", "Pas d'espace"),
    ("/srv/é", "sans accent"),
    ("/srv/$(id)", "sans accent"),
    ("/srv/a;b", "sans accent"),
    ("/", "racine"),
    ("/" + "a" * 600, "trop long"),
])
def test_socle_refuse(chemin, motif):
    verdict = cs.controler(chemin, cs.STACKS)
    assert verdict.niveau == cs.REFUSER
    assert motif in verdict.message


def test_normalisation_espaces_insecables_et_nfc():
    # Insécables en bord retirés, « é » décomposé recomposé (puis refusé par la liste).
    assert cs.valider("\u00a0/srv/stacks/\u202f", cs.STACKS) == "/srv/stacks"
    assert cs.normaliser("/srv/e\u0301") == "/srv/\u00e9"
    # Insécable AU MILIEU : traité comme une espace, donc refusé avec la bonne phrase.
    assert "Pas d'espace" in cs.controler("/srv/a\u00a0b", cs.STACKS).message


def test_syntaxe_valide():
    assert cs.syntaxe_valide("/mnt/sauvegardes-2_b+c@d")
    assert not cs.syntaxe_valide("/")
    assert not cs.syntaxe_valide("/srv/a'b")


# --------------------------------------------------------------- système
@pytest.mark.parametrize("usage", [cs.STACKS, cs.SAUVEGARDES, cs.DONNEES,
                                   cs.RECEPTION_SECOND, cs.COFFRE_SECOND])
@pytest.mark.parametrize("chemin", ["/etc", "/etc/opencloud", "/usr/share/stacks",
                                    "/var/lib/stacks", "/boot/x", "/root",
                                    "/tmp/sauvegardes", "/proc/x"])
def test_dossiers_systeme_refuses(usage, chemin):
    verdict = cs.controler(chemin, usage)
    assert verdict.niveau == cs.REFUSER
    assert "système" in verdict.message


@pytest.mark.parametrize("chemin", ["/opt/stacks", "/srv/stacks", "/home/yannis/stacks",
                                    "/mnt/donnees/stacks", "/var/stacks"])
def test_dossiers_ordinaires_acceptes_pour_les_stacks(chemin):
    assert cs.controler(chemin, cs.STACKS).niveau == cs.OK


@pytest.mark.parametrize("chemin", ["/home", "/srv", "/mnt", "/opt", "/var", "/media"])
def test_trop_larges_refuses_pour_les_stacks(chemin):
    assert "trop large" in cs.controler(chemin, cs.STACKS).message


def test_racine_des_donnees_admet_mnt_et_srv():
    # Le nom de l'application est ajouté : /mnt → /mnt/opencloud convient.
    assert cs.controler("/mnt", cs.DONNEES).niveau == cs.OK
    assert cs.controler("/srv", cs.DONNEES).niveau == cs.OK
    assert cs.controler("/home", cs.DONNEES).niveau == cs.REFUSER


# --------------------------------------------------------------- usages
def test_point_de_montage():
    assert cs.valider("/mnt/donnees/", cs.POINT_MONTAGE) == "/mnt/donnees"
    assert cs.controler("/mnt", cs.POINT_MONTAGE).niveau == cs.REFUSER
    assert cs.controler("/home/x", cs.POINT_MONTAGE).niveau == cs.REFUSER
    verdict = cs.controler("/srv", cs.POINT_MONTAGE)
    assert "SOUS /mnt/ ou /srv/" in verdict.message
    # Réservés : ni dedans, ni au-dessus.
    reserves = ["/srv/stacks", "/mnt/sauvegardes"]
    assert "recouvrirait" in cs.controler("/srv/stacks/x", cs.POINT_MONTAGE,
                                          reserves=reserves).message
    assert "recouvrirait" in cs.controler("/mnt/sauvegardes", cs.POINT_MONTAGE,
                                          reserves=reserves).message
    assert cs.controler("/mnt/films", cs.POINT_MONTAGE, reserves=reserves).accepte


def test_second_serveur_refuse_le_dossier_personnel():
    for usage in (cs.RECEPTION_SECOND, cs.COFFRE_SECOND):
        assert "personnel" in cs.controler("/home/backupdrop", usage).message
        assert cs.controler("/home/backupdrop/sauvegardes", usage).accepte
        assert cs.controler("/srv/sauvegardes-recues", usage).accepte


def test_pile_et_fichier():
    assert cs.valider("/opt/stacks/opencloud/", cs.PILE) == "/opt/stacks/opencloud"
    assert cs.controler("/opt/stacks/-x", cs.PILE).niveau == cs.REFUSER
    # Éditeur : espaces admis (le chemin est cité), système = avertissement.
    assert cs.controler("/srv/mes notes.txt", cs.FICHIER).niveau == cs.OK
    verdict = cs.controler("/etc/hosts", cs.FICHIER)
    assert verdict.niveau == cs.AVERTIR and verdict.chemin == "/etc/hosts"


def test_sauvegardes_dans_le_dossier_des_stacks_avertit():
    verdict = cs.controler("/opt/stacks/sauvegardes", cs.SAUVEGARDES,
                           stacks_dir="/opt/stacks")
    assert verdict.niveau == cs.AVERTIR and verdict.accepte
    assert cs.controler("/srv/backups", cs.SAUVEGARDES,
                        stacks_dir="/opt/stacks").niveau == cs.OK


def test_usage_inconnu():
    with pytest.raises(ValueError):
        cs.controler("/srv", "nimporte")


def test_valider_leve_la_phrase():
    with pytest.raises(ValueError, match="système"):
        cs.valider("/etc", cs.STACKS)


def test_point_de_depart():
    assert cs.point_de_depart(cs.STACKS, "/opt/stacks") == "/opt"
    assert cs.point_de_depart(cs.PILE, "/opt/stacks") == "/opt/stacks"
    assert cs.point_de_depart(cs.POINT_MONTAGE) == "/mnt"


def test_joindre_sous_dossier():
    assert cs.joindre_sous_dossier("/srv/", "") == "/srv"
    assert cs.joindre_sous_dossier("/srv", " stacks\u00a0") == "/srv/stacks"
    for mauvais, motif in (("a/b", "sans « / »"), ("..", "noms de dossier"),
                           ("mes stacks", "Pas d'espace"), ("é", "sans accent")):
        with pytest.raises(ValueError, match=motif):
            cs.joindre_sous_dossier("/srv", mauvais)


class _Config(dict):
    def get(self, cle, defaut=None):  # noqa: D401
        return super().get(cle, defaut)


def test_raccourcis_sans_doublon_ni_vide():
    config = _Config(stacks_dir="/opt/stacks", backup_dir="/srv/backups", user="yannis",
                     mediatheque_dir="")
    liste = cs.raccourcis(config)
    chemins = [c for _l, c in liste]
    assert chemins[0] == "/opt/stacks"
    assert "/home/yannis" in chemins and "/srv" in chemins
    assert len(chemins) == len(set(chemins))
    assert all(c.startswith("/") for c in chemins)
    assert ("Dossier personnel", "/root") in cs.raccourcis(_Config(user="root"))


def test_lecture_sans_root_a_une_reponse_factice():
    """Le sélecteur lit sans `sudo` quand le mot de passe n'est pas connu : la
    commande garde une fixture en mode simulation."""
    import re

    from core.fake_fixtures import FIXTURES
    from modules.applications_v1 import commande_liste_stockage

    commande = cs.commande_sans_root(commande_liste_stockage("/srv"))
    assert not commande.startswith("sudo ")
    assert any(re.search(motif, commande) for motif, *_ in FIXTURES)


def test_suppression_refusee_si_dossier_des_stacks_dans_le_systeme():
    from modules.applications_v1 import motif_suppression_refusee

    motif = motif_suppression_refusee("/usr/share/stacks/app/data", "bind",
                                      "/usr/share/stacks")
    assert "pas un emplacement sûr" in motif
    assert motif_suppression_refusee("/opt/stacks/app/data", "bind", "/opt/stacks") == ""


# ------------------------------------------- contre-relecture du 22/12/2026
@pytest.mark.parametrize("chemin, usage", [
    ("//etc", cs.STACKS), ("//root", cs.RECEPTION_SECOND), ("//home", cs.SAUVEGARDES),
    ("//var/lib/docker", cs.DONNEES), ("//usr/x", cs.COFFRE_SECOND),
])
def test_deux_barres_en_tete_ne_contournent_rien(chemin, usage):
    # posixpath.normpath garde « // » en tête, Linux y voit « / ».
    assert cs.controler(chemin, usage).niveau == cs.REFUSER


@pytest.mark.parametrize("chemin", ["//", "///", "//."])
def test_racine_en_plusieurs_barres_refusee(chemin):
    verdict = cs.controler(chemin, cs.STACKS)
    assert verdict.niveau == cs.REFUSER and "racine" in verdict.message
    assert not cs.syntaxe_valide(chemin)


def test_deux_barres_ramenees_a_une():
    assert cs.propre("//srv//stacks/") == "/srv/stacks"
    assert cs.valider("//srv/stacks", cs.STACKS) == "/srv/stacks"
    assert cs.sous("//etc/x", "/etc")
    assert cs.racine_systeme("//etc") == "/etc"
    assert cs.joindre_sous_dossier("//srv", "x") == "/srv/x"
    # Réserve écrite avec deux barres : le recouvrement est quand même vu.
    assert cs.controler("/mnt/a", cs.POINT_MONTAGE,
                        reserves=["//mnt/a/b"]).niveau == cs.REFUSER


@pytest.mark.parametrize("usage", [cs.STACKS, cs.SAUVEGARDES])
def test_sous_dossiers_de_root_admis_pour_stacks_et_sauvegardes(usage):
    assert cs.controler("/root/stacks", usage).niveau == cs.OK
    assert cs.controler("/root", usage).niveau == cs.REFUSER


@pytest.mark.parametrize("usage", [cs.DONNEES, cs.RECEPTION_SECOND, cs.COFFRE_SECOND])
def test_sous_dossiers_de_root_toujours_refuses_ailleurs(usage):
    assert cs.controler("/root/stacks", usage).niveau == cs.REFUSER


def test_racine_systeme_sous_root():
    assert cs.racine_systeme("/root/stacks") == "/root"
    assert cs.racine_systeme("/root/stacks", sous_root=True) == ""
    assert cs.racine_systeme("/root", sous_root=True) == "/root"
    assert cs.racine_systeme("/etc/x", sous_root=True) == "/etc"


@pytest.mark.parametrize("usage", [cs.RECEPTION_SECOND, cs.COFFRE_SECOND])
@pytest.mark.parametrize("chemin", ["/home/bob/.ssh", "/srv/.cache/x", "/home/bob/.config"])
def test_dossiers_caches_refuses_pour_le_second_serveur(usage, chemin):
    verdict = cs.controler(chemin, usage)
    assert verdict.niveau == cs.REFUSER and "caché" in verdict.message


def test_dossier_cache_admis_pour_les_stacks():
    # Seuls les dossiers dont le compte restreint deviendrait propriétaire.
    assert cs.controler("/srv/.stacks", cs.STACKS).niveau == cs.OK


def test_fichier_nom_garde_tel_quel():
    # Insécable et forme décomposée conservées : c'est le nom exact du fichier.
    assert cs.valider("/srv/a\u00a0b.conf", cs.FICHIER) == "/srv/a\u00a0b.conf"
    assert cs.valider("/srv/e\u0301.conf", cs.FICHIER) == "/srv/e\u0301.conf"
    assert cs.valider("  /srv/x.conf \n", cs.FICHIER) == "/srv/x.conf"


# ------------------------------- gardes rejouées côté serveur (22/12/2026)
def test_script_compte_distant_refuse_lien_et_dossier_cache():
    from core.backup_distant import construire_script_compte_distant

    script = construire_script_compte_distant(
        "backupdrop", "/srv/sauvegardes-recues", "ssh-ed25519 AAAA x", 30)
    assert '"$(realpath -m -- /srv/sauvegardes-recues)" != /srv/sauvegardes-recues' in script
    assert "case /srv/sauvegardes-recues in */.*)" in script
    # Les gardes passent AVANT le chown.
    assert script.index("realpath -m") < script.index("chown backupdrop:backupdrop /srv")


def test_script_compte_distant_deux_barres_termine():
    # Avant : boucle sans fin sur dirname("//") ; maintenant la règle ramène
    # « //srv/x » à « /srv/x » et « //root » est refusé.
    from core.backup_distant import construire_script_compte_distant

    script = construire_script_compte_distant("backupdrop", "//srv/x", "ssh-ed25519 AAAA x", 30)
    assert "chown backupdrop:backupdrop /srv/x" in script
    with pytest.raises(ValueError):
        construire_script_compte_distant("backupdrop", "//root", "ssh-ed25519 AAAA x", 30)


def test_preparer_recepteur_refuse_lien():
    from core.coffre_installation import build_preparer_recepteur_cmd

    commande = build_preparer_recepteur_cmd("/srv/coffre-hors-site")
    assert commande.index("realpath -m") < commande.index("chmod 700")


def test_suppression_admise_sous_root_stacks():
    from modules.applications_v1 import motif_suppression_refusee

    assert motif_suppression_refusee(
        "/root/stacks/app/data", "bind", "/root/stacks") == ""
    assert "pas un emplacement sûr" in motif_suppression_refusee(
        "/root/app/data", "bind", "/root")
