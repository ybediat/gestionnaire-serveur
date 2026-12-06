"""tests/test_jellyfin_gpu.py — accélération matérielle de Jellyfin (02/12/2026).

Deux familles de tests :

* la STRUCTURE des étapes `jellyfin_gpu` (Intel/AMD) et `jellyfin_nvidia`
  (conditions, check, ordre des commandes, fake) ;
* les deux SCRIPTS exécutés pour de vrai par un `sh` (celui de Git pour Windows
  sur ce PC), avec `docker` et `getent` remplacés par des fonctions : on vérifie
  le compose obtenu et l'encoding.xml écrit, à partir d'une sortie vainfo de
  HD 530 (Skylake, la puce du serveur de Yannis). Sans `sh`, ces tests sont
  sautés — la logique reste couverte par la structure.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from core.parcours import charger_parcours, substituer_jetons
from parcours.catalogue import (
    _CHECK_GPU_JELLYFIN,
    _COMPOSE_JELLYFIN,
    _CONDITION_GPU_INTEL_AMD,
    _CONDITION_GPU_NVIDIA,
    _SCRIPT_GPU_COMPOSE,
    _SCRIPT_GPU_REGLAGES,
)

_charge = charger_parcours("catalogue")
assert _charge is not None
PARCOURS, FAKE_ETAT, FAKE_CHECKS = _charge
_ETAPES = {e.etape_id: e for e in PARCOURS.etapes}

_RACINE = Path(__file__).resolve().parent.parent
_VAINFO_HD530 = (_RACINE / "fixtures" / "vainfo_jellyfin.txt").read_text(encoding="utf-8")


# ============================================================================
#                                 STRUCTURE
# ============================================================================
def test_etape_intel_amd_apres_jellyfin_et_conditionnee_a_la_puce():
    ids = [e.etape_id for e in PARCOURS.etapes]
    assert ids.index("jellyfin") < ids.index("jellyfin_gpu") < ids.index("jellyfin_nvidia")
    etape = _ETAPES["jellyfin_gpu"]
    assert etape.requiert == ("jellyfin",)
    assert etape.optionnelle is True
    assert etape.condition == _CONDITION_GPU_INTEL_AMD
    # Sans nœud de rendu, ou avec une autre puce : non concernée.
    # Tous les nœuds de rendu sont regardés, pas seulement renderD128.
    assert "/sys/class/drm/renderD*" in etape.condition
    assert 'test -c "/dev/dri/${p##*/}"' in etape.condition
    assert "0x(8086|1002)" in etape.condition
    assert etape.check == _CHECK_GPU_JELLYFIN == etape.verification


def test_le_compose_de_base_ne_reclame_aucune_puce():
    """Sans puce graphique, rien n'est ajouté : le compose installé n'en parle pas."""
    assert "/dev/dri" not in _COMPOSE_JELLYFIN
    assert "group_add" not in _COMPOSE_JELLYFIN


def test_ordre_des_commandes_intel_amd():
    """Compose → redémarrage avec la puce → vainfo → réglages → démarrage."""
    shells = [c.shell for c in _ETAPES["jellyfin_gpu"].commandes]
    assert len(shells) == 5
    assert "group_add" in shells[0]
    assert shells[1].endswith("jellyfin/compose.yaml up -d")
    assert "/usr/lib/jellyfin-ffmpeg/vainfo" in shells[2]
    assert "HardwareAccelerationType" in shells[3]
    assert shells[4].endswith("jellyfin/compose.yaml start jellyfin")
    # Les deux scripts sont montrés tels qu'exécutés.
    lisibles = [c.lisible for c in _ETAPES["jellyfin_gpu"].commandes]
    assert lisibles[0] == _SCRIPT_GPU_COMPOSE
    assert lisibles[3] == _SCRIPT_GPU_REGLAGES


def test_etape_nvidia_expliquee_jamais_automatisee():
    etape = _ETAPES["jellyfin_nvidia"]
    assert etape.type == "manuelle"
    assert etape.commandes == ()
    assert etape.condition == _CONDITION_GPU_NVIDIA
    assert "0x10de" in etape.condition
    assert etape.requiert == ("jellyfin",)
    assert any("driver: nvidia" in b.contenu for b in etape.blocs)


def test_fake_la_demo_a_une_puce_intel_et_pas_de_nvidia():
    from core.parcours_fake import FakeParcoursSsh

    jetons = {"__STACKS_DIR__": "/opt/stacks"}
    fake = FakeParcoursSsh(fake_etat=FAKE_ETAT, fake_checks=FAKE_CHECKS)
    assert fake.run(substituer_jetons(_CONDITION_GPU_INTEL_AMD, jetons)).exit_code == 0
    assert fake.run(_CONDITION_GPU_NVIDIA).exit_code == 1
    vainfo = fake.run(_ETAPES["jellyfin_gpu"].commandes[2].shell)
    assert "Intel iHD driver" in vainfo.stdout


# ============================================================================
#                      SCRIPTS EXÉCUTÉS PAR UN VRAI `sh`
# ============================================================================
def _trouver_sh() -> str | None:
    for candidat in (shutil.which("sh"), r"C:\Program Files\Git\bin\sh.exe"):
        if candidat and Path(candidat).exists():
            return candidat
    return None


_SH = _trouver_sh()
avec_sh = pytest.mark.skipif(_SH is None, reason="aucun sh sur ce PC")


def _executer(script: str, stacks: Path, *, vainfo: str = _VAINFO_HD530,
              opencl: bool = False, noeuds: dict[str, str] | None = None,
              sur_stop: str = "") -> subprocess.CompletedProcess:
    """Lance le script avec `docker`/`getent` simulés par des fonctions sh.

    `noeuds` : faux sysfs (nœud de rendu → fabricant), par défaut une puce
    Intel en renderD128. Chaque appel à `docker` est noté dans `docker.log` ;
    `sur_stop` est un bout de sh joué quand le script arrête Jellyfin."""
    if noeuds is None:
        noeuds = {"renderD128": "0x8086"}
    sysfs = stacks / "sysfs"
    for nom, fabricant in noeuds.items():
        (sysfs / nom / "device").mkdir(parents=True, exist_ok=True)
        (sysfs / nom / "device" / "vendor").write_text(fabricant + "\n", encoding="utf-8", newline="\n")
    sysfs.mkdir(exist_ok=True)
    fichier_vainfo = stacks / "vainfo.txt"
    fichier_vainfo.write_text(vainfo, encoding="utf-8", newline="\n")
    journal = (stacks / "docker.log").as_posix()
    prelude = (
        "docker() {\n"
        f'  echo "$*" >> "{journal}"\n'
        '  case "$*" in\n'
        f'    *vainfo*) cat "{fichier_vainfo.as_posix()}";;\n'
        f"    *opencl*) return {0 if opencl else 1};;\n"
        f"    *\\ stop\\ *) {sur_stop or ':'};;\n"
        "    *) return 0;;\n"
        "  esac\n"
        "}\n"
        'getent() { echo "render:x:993:"; }\n'
    )
    texte = substituer_jetons(script, {"__STACKS_DIR__": stacks.as_posix()})
    texte = texte.replace("drm=/sys/class/drm", f"drm={sysfs.as_posix()}")
    return subprocess.run(
        [_SH, "-c", prelude + texte], capture_output=True, timeout=60,
        encoding="utf-8", errors="replace",
    )


def _stack(tmp_path: Path, compose: str = _COMPOSE_JELLYFIN) -> Path:
    dossier = tmp_path / "jellyfin"
    (dossier / "config" / "config").mkdir(parents=True)
    (dossier / "compose.yaml").write_text(compose, encoding="utf-8", newline="\n")
    return tmp_path


@avec_sh
def test_script_compose_ajoute_la_puce_et_le_groupe_render(tmp_path):
    stacks = _stack(tmp_path)
    res = _executer(_SCRIPT_GPU_COMPOSE, stacks)
    assert res.returncode == 0, res.stderr
    compose = (stacks / "jellyfin" / "compose.yaml").read_text(encoding="utf-8")
    assert (
        "    container_name: jellyfin\n"
        "    devices:\n"
        "      - /dev/dri:/dev/dri\n"
        "    group_add:\n"
        '      - "993"\n'
        "    restart: unless-stopped\n"
    ) in compose
    # Copie de sécurité identique à l'original.
    copie = (stacks / "jellyfin" / "compose.yaml.avant-gpu").read_text(encoding="utf-8")
    assert copie == _COMPOSE_JELLYFIN
    # Relancé : rien ne change (pas de doublon).
    assert _executer(_SCRIPT_GPU_COMPOSE, stacks).returncode == 0
    assert (stacks / "jellyfin" / "compose.yaml").read_text(encoding="utf-8") == compose


@avec_sh
def test_script_compose_refuse_de_fusionner_un_compose_modifie(tmp_path):
    compose = _COMPOSE_JELLYFIN.replace(
        "    restart: unless-stopped\n",
        "    restart: unless-stopped\n    group_add:\n      - \"44\"\n",
    )
    stacks = _stack(tmp_path, compose)
    res = _executer(_SCRIPT_GPU_COMPOSE, stacks)
    assert res.returncode == 1
    assert (stacks / "jellyfin" / "compose.yaml").read_text(encoding="utf-8") == compose


def _xml(stacks: Path) -> str:
    return (stacks / "jellyfin" / "config" / "config" / "encoding.xml").read_text(encoding="utf-8")


def _valeur(xml: str, nom: str) -> str:
    m = re.findall(rf"<{nom}>([^<]*)</{nom}>", xml)
    assert len(m) == 1, f"{nom} : {m}"
    return m[0]


def _codecs(xml: str) -> list[str]:
    bloc = re.findall(r"<HardwareDecodingCodecs>(.*?)</HardwareDecodingCodecs>", xml, re.S)
    assert len(bloc) == 1
    return re.findall(r"<string>([^<]+)</string>", bloc[0])


@avec_sh
def test_reglages_hd530_sur_un_fichier_encore_absent(tmp_path):
    stacks = _stack(tmp_path)
    res = _executer(_SCRIPT_GPU_REGLAGES, stacks)
    assert res.returncode == 0, res.stderr
    xml = _xml(stacks)
    assert _valeur(xml, "HardwareAccelerationType") == "qsv"
    assert _valeur(xml, "VaapiDevice") == "/dev/dri/renderD128"
    assert _codecs(xml) == ["h264", "hevc", "mpeg2video", "vc1", "vp8"]
    assert _valeur(xml, "EnableHardwareEncoding") == "true"
    assert _valeur(xml, "AllowHevcEncoding") == "true"
    # Skylake : encodeur normal disponible → basse consommation désactivée.
    assert _valeur(xml, "EnableIntelLowPowerH264HwEncoder") == "false"
    assert _valeur(xml, "EnableIntelLowPowerHevcHwEncoder") == "false"
    # Pas de HEVC 10 bits sur HD 530 → pas de tone mapping.
    assert _valeur(xml, "EnableDecodingColorDepth10Hevc") == "false"
    assert _valeur(xml, "EnableTonemapping") == "false"
    assert xml.rstrip().endswith("</EncodingOptions>")
    assert "Mode de transcodage : qsv" in res.stdout


@avec_sh
def test_reglages_remplacent_sur_place_et_gardent_le_reste(tmp_path):
    stacks = _stack(tmp_path)
    existant = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<EncodingOptions>\n"
        "  <TranscodingTempPath>/cache/transcodes</TranscodingTempPath>\n"
        "  <HardwareAccelerationType>none</HardwareAccelerationType>\n"
        "  <VaapiDevice />\n"
        "  <HardwareDecodingCodecs>\n"
        "    <string>h264</string>\n"
        "    <string>vc1</string>\n"
        "  </HardwareDecodingCodecs>\n"
        "  <AllowHevcEncoding>false</AllowHevcEncoding>\n"
        "</EncodingOptions>\n"
    )
    chemin = stacks / "jellyfin" / "config" / "config" / "encoding.xml"
    chemin.write_text(existant, encoding="utf-8", newline="\n")
    res = _executer(_SCRIPT_GPU_REGLAGES, stacks)
    assert res.returncode == 0, res.stderr
    xml = _xml(stacks)
    assert "<TranscodingTempPath>/cache/transcodes</TranscodingTempPath>" in xml
    assert _valeur(xml, "HardwareAccelerationType") == "qsv"
    assert _valeur(xml, "VaapiDevice") == "/dev/dri/renderD128"
    assert _valeur(xml, "AllowHevcEncoding") == "true"
    assert _codecs(xml) == ["h264", "hevc", "mpeg2video", "vc1", "vp8"]
    # Copie faite avant la première modification.
    assert (chemin.parent / "encoding.xml.avant-gpu").read_text(encoding="utf-8") == existant
    # Relancé : même résultat (aucun élément en double).
    assert _executer(_SCRIPT_GPU_REGLAGES, stacks).returncode == 0
    assert _xml(stacks) == xml


@avec_sh
def test_reglages_sur_le_vrai_encoding_xml_de_jellyfin_10_10(tmp_path):
    """Forme réelle relevée sur le serveur de Yannis (02/12/2026) : chemin
    `config/config/encoding.xml` confirmé, éléments un par ligne."""
    stacks = _stack(tmp_path)
    reel = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<EncodingOptions xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        'xmlns:xsd="http://www.w3.org/2001/XMLSchema">\n'
        "  <EncodingThreadCount>1</EncodingThreadCount>\n"
        "  <HardwareAccelerationType>qsv</HardwareAccelerationType>\n"
        "  <VaapiDevice>/dev/dri/renderD128</VaapiDevice>\n"
        "  <QsvDevice>/dev/dri/renderD128</QsvDevice>\n"
        "  <EnableTonemapping>false</EnableTonemapping>\n"
        "  <EnableDecodingColorDepth10Hevc>false</EnableDecodingColorDepth10Hevc>\n"
        "  <EnableDecodingColorDepth10Vp9>false</EnableDecodingColorDepth10Vp9>\n"
        "  <EnableIntelLowPowerH264HwEncoder>false</EnableIntelLowPowerH264HwEncoder>\n"
        "  <EnableIntelLowPowerHevcHwEncoder>false</EnableIntelLowPowerHevcHwEncoder>\n"
        "  <EnableHardwareEncoding>true</EnableHardwareEncoding>\n"
        "  <AllowHevcEncoding>false</AllowHevcEncoding>\n"
        "  <HardwareDecodingCodecs>\n"
        "    <string>h264</string>\n"
        "    <string>vc1</string>\n"
        "    <string>hevc</string>\n"
        "  </HardwareDecodingCodecs>\n"
        "  <AllowOnDemandMetadataBasedKeyframeExtractionForExtensions>\n"
        "    <string>mkv</string>\n"
        "  </AllowOnDemandMetadataBasedKeyframeExtractionForExtensions>\n"
        "</EncodingOptions>\n"
    )
    chemin = stacks / "jellyfin" / "config" / "config" / "encoding.xml"
    chemin.write_text(reel, encoding="utf-8", newline="\n")
    res = _executer(_SCRIPT_GPU_REGLAGES, stacks)
    assert res.returncode == 0, res.stderr
    xml = _xml(stacks)
    assert _valeur(xml, "AllowHevcEncoding") == "true"
    assert _codecs(xml) == ["h264", "hevc", "mpeg2video", "vc1", "vp8"]
    # Les autres listes et réglages sont intacts.
    assert "<string>mkv</string>" in xml
    assert "<QsvDevice>/dev/dri/renderD128</QsvDevice>" in xml
    assert "<EncodingThreadCount>1</EncodingThreadCount>" in xml


@avec_sh
def test_basse_consommation_seulement_si_seul_encodeur(tmp_path):
    """Puce qui n'encode le HEVC qu'en basse consommation (Arc, par exemple)."""
    vainfo = (
        "vainfo: Driver version: Intel iHD driver for Intel(R) Gen Graphics - 24.2.5 ()\n"
        "      VAProfileH264Main               :\tVAEntrypointVLD\n"
        "      VAProfileH264Main               :\tVAEntrypointEncSlice\n"
        "      VAProfileHEVCMain               :\tVAEntrypointVLD\n"
        "      VAProfileHEVCMain               :\tVAEntrypointEncSliceLP\n"
        "      VAProfileHEVCMain10             :\tVAEntrypointVLD\n"
    )
    stacks = _stack(tmp_path)
    res = _executer(_SCRIPT_GPU_REGLAGES, stacks, vainfo=vainfo, opencl=True)
    assert res.returncode == 0, res.stderr
    xml = _xml(stacks)
    assert _valeur(xml, "EnableIntelLowPowerH264HwEncoder") == "false"
    assert _valeur(xml, "EnableIntelLowPowerHevcHwEncoder") == "true"
    assert _valeur(xml, "EnableDecodingColorDepth10Hevc") == "true"
    # HEVC 10 bits décodé ET OpenCL qui répond → tone mapping.
    assert _valeur(xml, "EnableTonemapping") == "true"


@avec_sh
def test_amd_passe_par_vaapi_sans_option_intel(tmp_path):
    vainfo = (
        "vainfo: Driver version: Mesa Gallium driver 24.0.9 for AMD Radeon Graphics\n"
        "      VAProfileH264High               :\tVAEntrypointVLD\n"
        "      VAProfileH264High               :\tVAEntrypointEncSlice\n"
        "      VAProfileHEVCMain               :\tVAEntrypointVLD\n"
        "      VAProfileHEVCMain10             :\tVAEntrypointVLD\n"
        "      VAProfileAV1Profile0            :\tVAEntrypointVLD\n"
    )
    stacks = _stack(tmp_path)
    res = _executer(_SCRIPT_GPU_REGLAGES, stacks, vainfo=vainfo, opencl=False)
    assert res.returncode == 0, res.stderr
    xml = _xml(stacks)
    assert _valeur(xml, "HardwareAccelerationType") == "vaapi"
    assert _codecs(xml) == ["h264", "hevc", "av1"]
    assert _valeur(xml, "EnableIntelLowPowerH264HwEncoder") == "false"
    assert _valeur(xml, "AllowHevcEncoding") == "false"
    # HEVC 10 bits décodé mais OpenCL absent → pas de tone mapping.
    assert _valeur(xml, "EnableTonemapping") == "false"


@avec_sh
def test_fichier_dune_autre_forme_refuse_sans_arreter_jellyfin(tmp_path):
    """Version future de Jellyfin (autre format) : rien n'est touché, et Jellyfin
    n'est pas arrêté (le `stop` simulé laisserait une trace)."""
    stacks = _stack(tmp_path)
    chemin = stacks / "jellyfin" / "config" / "config" / "encoding.xml"
    chemin.write_text('{"HardwareAccelerationType": "none"}\n', encoding="utf-8", newline="\n")
    script = _SCRIPT_GPU_REGLAGES.replace(
        "stop jellyfin || exit 1", f'stop jellyfin && touch "{(stacks / "arrete").as_posix()}" || exit 1'
    )
    res = _executer(script, stacks)
    assert res.returncode == 1
    assert chemin.read_text(encoding="utf-8") == '{"HardwareAccelerationType": "none"}\n'
    assert not (stacks / "arrete").exists()
    assert not (chemin.parent / "encoding.xml.avant-gpu").exists()


@avec_sh
def test_reglages_refuses_si_jellyfin_na_jamais_demarre(tmp_path):
    (tmp_path / "jellyfin").mkdir()
    res = _executer(_SCRIPT_GPU_REGLAGES, tmp_path)
    assert res.returncode == 1
    assert not (tmp_path / "jellyfin" / "config").exists()


# ── Correctifs de la relecture du 02/12/2026 ────────────────────────────────
def _appels_docker(stacks: Path) -> list[str]:
    journal = stacks / "docker.log"
    return journal.read_text(encoding="utf-8").splitlines() if journal.exists() else []


@avec_sh
def test_la_puce_intel_trouvee_meme_derriere_une_autre_carte(tmp_path):
    """Carte NVIDIA en renderD128, puce Intel en renderD129 : c'est la 129."""
    stacks = _stack(tmp_path)
    res = _executer(_SCRIPT_GPU_REGLAGES, stacks,
                    noeuds={"renderD128": "0x10de", "renderD129": "0x8086"})
    assert res.returncode == 0, res.stderr
    assert _valeur(_xml(stacks), "VaapiDevice") == "/dev/dri/renderD129"
    assert any("--device /dev/dri/renderD129" in a for a in _appels_docker(stacks))


@avec_sh
def test_sans_puce_intel_ni_amd_rien_n_est_touche(tmp_path):
    stacks = _stack(tmp_path)
    avant = (stacks / "jellyfin" / "compose.yaml").read_text(encoding="utf-8")
    for script in (_SCRIPT_GPU_COMPOSE, _SCRIPT_GPU_REGLAGES):
        res = _executer(script, stacks, noeuds={"renderD128": "0x10de"})
        assert res.returncode == 1
        assert "Aucune puce graphique Intel ou AMD" in res.stderr
    assert (stacks / "jellyfin" / "compose.yaml").read_text(encoding="utf-8") == avant
    assert _appels_docker(stacks) == []


@avec_sh
def test_un_echec_apres_l_arret_redemarre_jellyfin(tmp_path):
    """Jellyfin réécrit son fichier dans une autre forme en s'arrêtant : le script
    s'arrête en erreur, mais redémarre Jellyfin en sortant."""
    stacks = _stack(tmp_path)
    chemin = stacks / "jellyfin" / "config" / "config" / "encoding.xml"
    res = _executer(_SCRIPT_GPU_REGLAGES, stacks,
                    sur_stop=f'echo "{{}}" > "{chemin.as_posix()}"')
    assert res.returncode == 1
    appels = _appels_docker(stacks)
    assert any(a.endswith("stop jellyfin") for a in appels)
    assert appels[-1].endswith("start jellyfin")


@avec_sh
def test_une_reussite_laisse_le_redemarrage_a_la_commande_suivante(tmp_path):
    stacks = _stack(tmp_path)
    assert _executer(_SCRIPT_GPU_REGLAGES, stacks).returncode == 0
    assert not any(a.endswith("start jellyfin") for a in _appels_docker(stacks))


@avec_sh
def test_relance_sur_fichier_d_abord_absent_ne_fait_pas_de_fausse_copie(tmp_path):
    """Fichier absent au premier passage : un repère le note, et la relance ne
    prend pas le fichier déjà réglé pour l'original."""
    stacks = _stack(tmp_path)
    dossier = stacks / "jellyfin" / "config" / "config"
    assert _executer(_SCRIPT_GPU_REGLAGES, stacks).returncode == 0
    assert _executer(_SCRIPT_GPU_REGLAGES, stacks).returncode == 0
    assert (dossier / "encoding.xml.avant-gpu-absent").exists()
    assert not (dossier / "encoding.xml.avant-gpu").exists()


def test_le_check_lit_les_reglages_cote_hote_sans_le_conteneur():
    """Un Jellyfin arrêté ne remet pas l'étape « à faire » : pas de docker exec."""
    assert "docker" not in _CHECK_GPU_JELLYFIN
    assert "sudo grep" in _CHECK_GPU_JELLYFIN
    assert "__STACKS_DIR__/jellyfin/config/config/encoding.xml" in _CHECK_GPU_JELLYFIN


def test_l_aide_decrit_l_echec_de_vainfo_et_le_retour_en_arriere():
    aide = _ETAPES["jellyfin_gpu"].aide_echec
    assert "vainfo" in aide
    assert "avant-gpu-absent" in aide
    assert "devices" in _ETAPES["jellyfin"].aide_echec


def test_le_bilan_signale_le_nombre_de_threads_non_regle():
    """Réglage laissé tel quel : le bilan prévient, sans trancher à la place."""
    bilan = _ETAPES["jellyfin_gpu"].bilan
    assert "nombre de threads" in bilan
    assert "Auto" in bilan
