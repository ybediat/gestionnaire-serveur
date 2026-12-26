"""Remplacer un disque de données par un autre (26/11/2026, idée de Yannis).

Tout le disque est copié sur le nouveau, les deux sont démontés, puis le
nouveau est déclaré au même point de montage : aucun compose ne change et
l'ancien disque reste intact.
"""
import shlex
import shutil
import subprocess

import pytest

from core import mediatheque as m
from core import montages
from core.ssh import FakeSshService


def _script(cmd: str) -> str:
    assert cmd.startswith("sudo sh -c ")
    return shlex.split(cmd)[3]


def test_garde_remplacement():
    assert m.garde_remplacement("/mnt/donnees", "/mnt/nouveau") is None
    assert m.garde_remplacement("/mnt/donnees", "/mnt/donnees/neuf")
    assert m.garde_remplacement("/mnt/donnees/neuf", "/mnt/donnees")
    assert m.garde_remplacement("/mnt/donnees", "/mnt/donnees")
    assert m.garde_remplacement("/", "/mnt/nouveau")       # jamais le système
    assert m.garde_remplacement("/mnt/a b", "/mnt/nouveau")


def test_copie_disque_tolere_lost_found_et_ne_supprime_rien():
    script = _script(m.build_copie_disque_cmd("/mnt/donnees", "/mnt/nouveau"))
    assert "rsync -aHAX --numeric-ids /mnt/donnees/ /mnt/nouveau/" in script
    assert "grep -vx lost+found" in script                 # ext4 neuf « vide »
    # L'ancien disque doit être monté : sinon on copierait le dossier vide.
    assert 'mountpoint -q "/mnt/donnees"' in script
    assert script.index("mountpoint -q") < script.index("systemd-run")
    assert "--delete" not in script and "rm -r" not in script and "remove-source" not in script
    reprise = _script(m.build_copie_disque_cmd("/mnt/donnees", "/mnt/nouveau", True))
    assert "ls -A" not in reprise
    with pytest.raises(m.ErreurMediatheque):
        m.build_copie_disque_cmd("/mnt/donnees", "/mnt/donnees/neuf")


def test_verification_compare_les_deux_racines():
    script = _script(m.build_verification_disque_cmd("/mnt/donnees", "/mnt/nouveau"))
    assert 'rsync -aHAXn --numeric-ids --itemize-changes "/mnt/donnees/" "/mnt/nouveau/"' in script
    assert "exit 1" in script


def test_relance_docker_puis_conteneurs():
    assert m.build_demarrer_conteneurs_cmd([]) == "sudo systemctl start docker.service"
    cmd = m.build_demarrer_conteneurs_cmd(["jellyfin", "sonarr"])
    assert cmd.startswith("sudo systemctl start docker.service && docker start ")
    assert "jellyfin" in cmd and "sonarr" in cmd


def test_fstab_ancienne_ligne_commentee_nouvelle_au_meme_point():
    texte = ("UUID=1111-aaaa / ext4 defaults 0 1\n"
             "UUID=2222-bbbb /mnt/donnees ext4 defaults,nofail 0 2\n")
    ligne = next(l for l in montages.parse_fstab(texte) if l.point == "/mnt/donnees")
    sans = montages.desactiver_ligne(texte, ligne, "26/11/2026")
    apres = montages.ajouter_ligne(sans, "3333-cccc", "/mnt/donnees", "ext4",
                                   montages.options_montage("usb", "ext4"), "26/11/2026")
    actives = [l for l in montages.parse_fstab(apres) if l.point == "/mnt/donnees"]
    assert len(actives) == 1 and "3333-cccc" in actives[0].source
    # Jamais supprimée : l'ancienne ligne reste, en commentaire.
    assert "UUID=2222-bbbb /mnt/donnees" in apres
    # Sans la mise en commentaire, deux lignes pour un même point : refus.
    with pytest.raises(montages.ErreurMontage):
        montages.ajouter_ligne(texte, "3333-cccc", "/mnt/donnees", "ext4", "nofail",
                               "26/11/2026")


def test_scripts_sont_du_shell_valide(tmp_path):
    sh = shutil.which("sh")
    if sh is None:
        pytest.skip("pas de shell POSIX ici")
    for cmd in (m.build_copie_disque_cmd("/mnt/donnees", "/mnt/nouveau"),
                m.build_verification_disque_cmd("/mnt/donnees", "/mnt/nouveau")):
        fichier = tmp_path / "s.sh"
        fichier.write_text(_script(cmd), encoding="utf-8")
        assert subprocess.run([sh, "-n", str(fichier)]).returncode == 0, cmd


def test_toutes_les_commandes_ont_une_reponse_factice():
    ssh = FakeSshService()
    for cmd in (
        m.build_mesure_cmd("/mnt/donnees", "/mnt/nouveau"),
        m.build_copie_disque_cmd("/mnt/donnees", "/mnt/nouveau"),
        m.build_suivi_cmd("/mnt/nouveau"),
        m.build_verification_disque_cmd("/mnt/donnees", "/mnt/nouveau"),
        m.build_demarrer_conteneurs_cmd(["jellyfin"]),
        m.build_demarrer_conteneurs_cmd([]),
        montages.build_mount_fstab_cmd("/mnt/donnees"),
    ):
        assert ssh.run(cmd).exit_code == 0, cmd


# ---------------------------------------------- reprise après démontage
# Relecture du 26/11/2026 : jamais de montage par-dessus un disque revenu.
NOUVEAU = "7c1e5a9d-2b4f-4e8a-9c3d-1f2e3a4b5c6d"


def test_reprise_selon_ce_qui_est_monte():
    d = m.decision_reprise
    # fstab vise encore l'ancien.
    assert d(False, None, NOUVEAU, False) == m.REPRISE_DECLARER
    assert d(False, None, NOUVEAU, True) == m.REPRISE_DEMONTER
    assert d(False, "aaaa-ancien", NOUVEAU, False) == m.REPRISE_RECOPIER
    assert d(False, "", NOUVEAU, True) == m.REPRISE_RECOPIER
    # fstab vise déjà le nouveau.
    assert d(True, None, NOUVEAU, False) == m.REPRISE_MONTER
    assert d(True, NOUVEAU.upper(), NOUVEAU, False) == m.REPRISE_RELANCER
    assert d(True, "aaaa-ancien", NOUVEAU, False) == m.REPRISE_REFUS
    assert d(True, "", NOUVEAU, False) == m.REPRISE_REFUS


def test_ligne_fstab_vise_le_uuid():
    assert m.ligne_fstab_vise(f"UUID={NOUVEAU}", NOUVEAU)
    assert m.ligne_fstab_vise(f'"UUID={NOUVEAU.upper()}"', NOUVEAU)
    assert m.ligne_fstab_vise(f"/dev/disk/by-uuid/{NOUVEAU}", NOUVEAU)
    assert not m.ligne_fstab_vise(f"UUID={NOUVEAU}0", NOUVEAU)
    assert not m.ligne_fstab_vise("/dev/sdc1", NOUVEAU)
    assert not m.ligne_fstab_vise("UUID=", "")


def test_retablir_l_ancienne_ligne():
    from core import montages

    ancienne = "UUID=aaaa  /mnt/films  ext4  defaults,nofail  0  2"
    texte = f"UUID=racine / ext4 defaults 0 1\n{ancienne}\n"
    # Pas tant que le point est déclaré (deux lignes actives : jamais).
    with pytest.raises(m.ErreurMediatheque):
        m.retablir_ligne(texte, ancienne, montages.SIGNATURE, "26/11/2026")
    ligne = next(l for l in montages.parse_fstab(texte) if l.point == "/mnt/films")
    commente = montages.desactiver_ligne(texte, ligne, "26/11/2026")
    apres = m.retablir_ligne(commente, ancienne, montages.SIGNATURE, "26/11/2026")
    actives = [l for l in montages.parse_fstab(apres) if l.point == "/mnt/films"]
    assert len(actives) == 1 and actives[0].source == "UUID=aaaa"
    assert "26/11/2026" in apres and apres.endswith("\n")
    with pytest.raises(m.ErreurMediatheque):
        m.retablir_ligne(commente, "# rien", montages.SIGNATURE, "26/11/2026")
