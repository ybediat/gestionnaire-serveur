"""core/smart.py — état physique des disques (S.M.A.R.T., `smartctl`). Pur, sans Qt.

Construit sur le modèle de `core/fwupd.py` : une commande unique composée avec
des marqueurs `@@…`, un parsing qui décide (jamais le code retour), et « outil
absent » traité comme une information neutre.

Ce module répond à une question que la page Santé ne posait pas : non pas
« le disque est-il plein ? » mais « le disque s'use-t-il ? ». Un disque qui
meurt prévient souvent (secteurs réalloués, erreurs de lecture) : encore
faut-il l'interroger.

Décisions inscrites dans le code :

- **Lecture seule.** Aucune commande d'écriture : ni autotest (`-t`), ni
  activation (`-s on`), ni réglage (`-o`, `-S`). Le JOURNAL des autotests
  déjà faits (`-l selftest`) est lu, jamais un test lancé.
- **Root obligatoire** (`smartctl` ouvre le périphérique bloc) : la commande
  est préfixée `sudo sh -c '…'`. Côté page, `sudo_si_disponible` en lecture
  automatique, `preparer_sudo` sur un clic.
- **`-n standby`** : un disque endormi n'est pas réveillé ; il est affiché
  « en veille, non lu », ce qui n'est pas une erreur.
- **Peu d'indicateurs, mais sûrs.** Les valeurs brutes de nombreux attributs
  ATA sont propres à chaque fabricant (un Seagate sain affiche des compteurs
  1 et 7 énormes ; un Toshiba sain des centaines de millions en 199/200). On
  ne juge que sur une liste fermée : verdict global, attributs 5 / 187 / 197 /
  198, journal NVMe, température lue dans `temperature.current`.
- **Illisible reste « inconnu », jamais « sain ».** Un compteur absent vaut
  `None` (jamais 0) et ne compte pas dans le verdict.

Schéma JSON (`smartctl -j`, smartmontools ≥ 7.0) confronté le 17/11/2026 à trois
disques réels (SATA Toshiba, USB WD Elements, NVMe) en smartmontools 7.5.

À NE PAS CONFONDRE avec l'ancien `core.glances.DisqueSmart` (retiré) : importer
ce module par son nom (`from core import smart` puis `smart.DisqueSmart`).
"""
from __future__ import annotations

import json
import shlex
import unicodedata
from dataclasses import dataclass

# ============================================================================
#                                CONSTANTES
# ============================================================================
# Marqueurs de découpe de la sortie composée.
MARQUEUR_ABSENT = "@@ABSENT"
MARQUEUR_VIRT = "@@VIRT"
MARQUEUR_DISQUE = "@@DISQUE"

# Seuils de température (°C). Constantes et non réglages : un SATA/USB au-delà
# de 55 °C ou un NVMe au-delà de 70 °C chauffe anormalement quel que soit le
# modèle — un réglage de plus n'apporterait qu'une occasion de se tromper.
SEUIL_TEMP_SATA_C = 55
SEUIL_TEMP_NVME_C = 70

# Usure d'un SSD NVMe (`percentage_used`) à partir de laquelle on prévient.
SEUIL_USURE_PCT = 80

# Attributs ATA lus (liste fermée, voir la docstring du module).
ATTR_REALLOUES = 5
ATTR_ERREURS = 187
ATTR_EN_ATTENTE = 197
ATTR_ILLISIBLES = 198

# Commande d'installation AFFICHÉE (jamais exécutée par l'appli) quand
# smartmontools manque. `--no-install-recommends` : les paquets recommandés
# tirent un serveur de courriel (pour les alertes de `smartd`) dont on n'a pas
# besoin pour une simple lecture.
COMMANDE_INSTALLATION = "sudo apt-get install --no-install-recommends smartmontools"

# Taille d'une « unité de données » NVMe (`data_units_written`) : 1 000 blocs
# de 512 octets, fixé par la norme NVMe.
OCTETS_PAR_UNITE_NVME = 512_000

# Nombre d'autotests montrés par disque (les plus récents d'abord).
AUTOTESTS_MONTRES = 3

# Résultat d'un autotest, traduit (vocabulaire propre, jamais le texte brut).
AUTOTEST_REUSSI = "reussi"
AUTOTEST_ECHEC = "echec"
AUTOTEST_INTERROMPU = "interrompu"
AUTOTEST_EN_COURS = "en_cours"
AUTOTEST_INCONNU = "inconnu"

# Raisons d'un disque non lisible (affichage neutre, jamais une alerte).
RAISON_USB = "usb"
RAISON_DROITS = "droits"
RAISON_NON_PRIS_EN_CHARGE = "non_pris_en_charge"

# Phrases rédigées une seule fois (décisions 3 et 5 de la conception).
PHRASE_VM = (
    "Machine virtuelle : l'état physique des disques n'est pas lisible d'ici, "
    "c'est l'hébergeur qui les surveille."
)
PHRASE_PRUDENCE = (
    "Un disque sain peut tomber en panne sans signe avant-coureur : cet état "
    "ne remplace pas les sauvegardes."
)

# Ordre de gravité (vocabulaire de la page Santé, plus « inconnu »).
NIVEAU_INCONNU = "inconnu"
_RANG = {NIVEAU_INCONNU: -1, "ok": 0, "warning": 1, "danger": 2}


# ============================================================================
#                                STRUCTURES
# ============================================================================
@dataclass(frozen=True)
class Autotest:
    """Un autotest déjà enregistré par le disque (journal `-l selftest`)."""

    genre: str                  # « court », « long », « transport », « sélectif », « autre »
    resultat: str               # AUTOTEST_*
    heures: int | None = None   # heures de fonctionnement du disque au moment du test


@dataclass(frozen=True)
class DisqueSmart:
    """État S.M.A.R.T. d'un disque, tel que lu (un champ absent vaut None)."""

    nom: str                    # "sda", "nvme0n1" (nom lsblk, sans /dev/)
    modele: str = ""
    lisible: bool = False       # False : S.M.A.R.T. non pris en charge / boîtier USB muet
    en_veille: bool = False     # disque endormi, volontairement non réveillé
    sante_ok: bool | None = None        # verdict global du disque lui-même
    temperature_c: int | None = None
    heures: int | None = None           # heures de fonctionnement
    secteurs_realloues: int | None = None    # ATA 5
    secteurs_en_attente: int | None = None   # ATA 197
    secteurs_illisibles: int | None = None   # ATA 198
    erreurs_signalees: int | None = None     # ATA 187 / NVMe media_errors
    usure_pct: int | None = None             # NVMe percentage_used
    alerte_critique_nvme: bool = False       # NVMe critical_warning != 0
    # Compléments d'affichage (hors liste de jugement) :
    nvme: bool = False          # choisit le seuil de température
    transport: str = ""         # « usb », « sata », « nvme »… (colonne TRAN de lsblk)
    raison: str = ""            # pourquoi il n'est pas lisible (RAISON_*), "" sinon
    # « Sa vie » et autotests : AFFICHÉS seulement, jamais pris dans le verdict.
    allumages: int | None = None             # nombre de mises sous tension
    octets_ecrits: int | None = None         # NVMe : données écrites depuis la fabrication
    reserve_pct: int | None = None           # NVMe : réserve de secours restante (%)
    reserve_seuil_pct: int | None = None     # NVMe : seuil d'alerte du fabricant (%)
    autotests: tuple[Autotest, ...] = ()     # les plus récents d'abord


@dataclass(frozen=True)
class EtatSmart:
    """Photo de l'état physique des disques du serveur."""

    disques: tuple[DisqueSmart, ...] = ()
    outil_absent: bool = False      # smartctl non installé
    virtualise: bool = False        # systemd-detect-virt ≠ "none"

    @property
    def lisibles(self) -> tuple[DisqueSmart, ...]:
        """Disques réellement jugés (ni illisibles, ni en veille)."""
        return tuple(d for d in self.disques if d.lisible and not d.en_veille)


# ============================================================================
#                          COMMANDE DE LECTURE (sudo)
# ============================================================================
# Script exécuté par `sudo sh -c` — pas de here-document (`sudo -S` occupe
# stdin pour le mot de passe), tout tient en arguments. Aucune redirection
# non plus (`>`) : les règles d'audit interdisent ce caractère, et la commande
# est partagée mot pour mot avec la règle `disques_sains`.
#
# - `command -v smartctl || @@ABSENT` : un serveur sans smartmontools le dit
#   proprement au lieu d'afficher « erreur SSH ». Quand l'outil est là,
#   `command -v` imprime son chemin AVANT le premier marqueur : le parsing
#   ignore tout ce qui précède `@@VIRT`.
# - `systemd-detect-virt` imprime « none » sur une machine physique (et sort
#   en 1 : `|| true`).
# - Seuls les périphériques de TYPE « disk » sont interrogés, sauf la mémoire
#   compressée (`zram*`, `ram*`), que lsblk range aussi parmi les disques.
#   La colonne TRAN (usb, sata, nvme…) accompagne le marqueur : c'est elle qui
#   permet de dire « boîtier USB » quand un disque ne répond pas. `-r` : sortie
#   brute, une valeur vide reste un champ vide (et non des espaces alignés).
# - `smartctl -j` écrit ses propres erreurs DANS le JSON (`smartctl.messages`),
#   pas sur la sortie d'erreur : rien à rediriger.
# - Le code retour de `smartctl` est un MASQUE DE BITS (bit 1 = ouverture
#   impossible, bit 3 = disque en panne…) : non nul ne veut pas dire « commande
#   ratée ». `|| true`, et c'est le parsing qui décide.
# - Le `true` final garantit un code 0 quoi qu'il arrive.
_SCRIPT_ETAT = (
    "command -v smartctl || { echo \"" + MARQUEUR_ABSENT + "\"; exit 0; }; "
    "echo \"" + MARQUEUR_VIRT + "\"; systemd-detect-virt || true; "
    "for e in $(lsblk -dnro NAME,TYPE,TRAN | "
    "awk '$2==\"disk\" && $1 !~ /^z?ram/ {print $1\":\"$3}'); do "
    "d=${e%%:*}; t=${e#*:}; "
    "echo \"" + MARQUEUR_DISQUE + " $d $t\"; "
    "smartctl -j -i -H -A -l selftest -n standby \"/dev/$d\" || true; "
    "done; true"
)


def build_etat_cmd() -> str:
    """Commande unique de lecture, déjà préfixée `sudo` (comme `CMD_GREP_SSHD`)."""
    return "sudo sh -c " + shlex.quote(_SCRIPT_ETAT)


# ============================================================================
#                                  PARSING
# ============================================================================
def _normaliser(texte) -> str:
    """Texte comparable : sans accents, en minuscules, espaces insécables réduits.

    Les messages de `smartctl` et la sortie de `systemd-detect-virt` sont lus
    à travers cette fonction : une variation de casse ou un espace insécable
    ne doit jamais changer un verdict.
    """
    brut = unicodedata.normalize("NFKD", str(texte or ""))
    sans_accents = "".join(c for c in brut if not unicodedata.combining(c))
    sans_accents = sans_accents.replace(" ", " ").replace(" ", " ")
    return " ".join(sans_accents.casefold().split())


def _entier(valeur) -> int | None:
    """Entier positif ou nul lu dans le JSON, sinon None (jamais 0 par défaut)."""
    if isinstance(valeur, bool):          # `True` est un int en Python : refusé
        return None
    if isinstance(valeur, int):
        return valeur if valeur >= 0 else None
    if isinstance(valeur, float):
        return int(valeur) if valeur >= 0 else None
    if isinstance(valeur, str) and valeur.strip().isdigit():
        return int(valeur.strip())
    return None


def _dict(valeur) -> dict:
    return valeur if isinstance(valeur, dict) else {}


def _decouper(sortie: str) -> tuple[bool, list[str], list[tuple[str, str, str]]]:
    """Découpe la sortie composée.

    Retourne (absent, lignes_virt, [(nom, transport, json_brut), …]).
    """
    absent = False
    virt: list[str] = []
    disques: list[tuple[str, str, list[str]]] = []
    courant: list[str] | None = None
    for ligne in (sortie or "").splitlines():
        propre = ligne.strip()
        if propre == MARQUEUR_ABSENT:
            absent = True
            courant = None
            continue
        if propre == MARQUEUR_VIRT:
            courant = virt
            continue
        if propre.startswith(MARQUEUR_DISQUE + " ") or propre == MARQUEUR_DISQUE:
            morceaux = propre.split()
            nom = morceaux[1] if len(morceaux) > 1 else ""
            transport = _normaliser(morceaux[2]) if len(morceaux) > 2 else ""
            lignes: list[str] = []
            if nom:
                disques.append((nom, transport, lignes))
                courant = lignes
            else:
                courant = None
            continue
        if courant is not None:
            courant.append(ligne)
    return absent, virt, [(n, t, "\n".join(l)) for n, t, l in disques]


def _messages(data: dict) -> list[str]:
    """Messages de `smartctl.messages[]`, normalisés."""
    messages = _dict(data.get("smartctl")).get("messages")
    if not isinstance(messages, list):
        return []
    return [_normaliser(_dict(m).get("string")) for m in messages]


def _est_en_veille(data: dict) -> bool:
    """Le disque dormait et `-n standby` l'a laissé dormir.

    Deux indices, l'un ou l'autre : le message « Device is in STANDBY mode »
    (ou SLEEP) de smartctl, ou un `power_mode.name` qui le dit. Un disque
    éveillé porte « ACTIVE or IDLE », qui ne contient ni l'un ni l'autre.
    """
    textes = _messages(data) + [_normaliser(_dict(data.get("power_mode")).get("name"))]
    return any(("standby" in t or "sleep" in t) for t in textes)


def _attributs_ata(data: dict) -> dict[int, int | None]:
    """{id: raw.value} pour les seuls attributs de la liste fermée."""
    table = _dict(data.get("ata_smart_attributes")).get("table")
    resultat: dict[int, int | None] = {}
    if not isinstance(table, list):
        return resultat
    for attribut in table:
        attribut = _dict(attribut)
        ident = _entier(attribut.get("id"))
        if ident in (ATTR_REALLOUES, ATTR_ERREURS, ATTR_EN_ATTENTE, ATTR_ILLISIBLES):
            resultat[ident] = _entier(_dict(attribut.get("raw")).get("value"))
    return resultat


# Codes d'état d'un autotest ATA (quartet haut de `status.value`) : 0 réussi,
# 1-2 interrompu, 3-8 échec (lecture, électrique, mécanique…), 15 en cours.
_ETAT_ATA = {0: AUTOTEST_REUSSI, 1: AUTOTEST_INTERROMPU, 2: AUTOTEST_INTERROMPU,
             15: AUTOTEST_EN_COURS}
_ETAT_ATA_ECHEC = range(3, 9)
# Résultats NVMe (`self_test_result.value`, quartet bas) : 0 réussi, 5-7 échec,
# les autres codes connus = interrompu.
_ETAT_NVME = {0: AUTOTEST_REUSSI, 1: AUTOTEST_INTERROMPU, 2: AUTOTEST_INTERROMPU,
              3: AUTOTEST_INTERROMPU, 4: AUTOTEST_INTERROMPU, 8: AUTOTEST_INTERROMPU,
              9: AUTOTEST_INTERROMPU, 5: AUTOTEST_ECHEC, 6: AUTOTEST_ECHEC,
              7: AUTOTEST_ECHEC}


def _genre_autotest(texte) -> str:
    """« Short offline » / « Extended » / … → « court », « long »…"""
    t = _normaliser(texte)
    if "short" in t:
        return "court"
    if "extended" in t or "long" in t:
        return "long"
    if "conveyance" in t:
        return "transport"
    if "selective" in t:
        return "sélectif"
    return "autre"


def _etat_autotest_ata(statut: dict) -> str:
    """État d'un autotest ATA : le code d'abord (seul à dire « en cours »)."""
    code = _entier(statut.get("value"))
    if code is not None:
        quartet = (code >> 4) & 0xF
        if quartet in _ETAT_ATA:
            return _ETAT_ATA[quartet]
        if quartet in _ETAT_ATA_ECHEC:
            return AUTOTEST_ECHEC
    passed = statut.get("passed")
    if isinstance(passed, bool):
        return AUTOTEST_REUSSI if passed else AUTOTEST_ECHEC
    return AUTOTEST_INCONNU


def _autotests(data: dict) -> tuple[Autotest, ...]:
    """Journal des autotests (ATA ou NVMe), les plus récents d'abord.

    Jamais d'exception : un journal absent ou inattendu donne simplement ().
    """
    resultat: list[Autotest] = []
    journal_ata = _dict(_dict(data.get("ata_smart_self_test_log")).get("standard"))
    table_ata = journal_ata.get("table")
    if isinstance(table_ata, list):
        for entree in table_ata:
            entree = _dict(entree)
            resultat.append(Autotest(
                genre=_genre_autotest(_dict(entree.get("type")).get("string")),
                resultat=_etat_autotest_ata(_dict(entree.get("status"))),
                heures=_entier(entree.get("lifetime_hours")),
            ))
    table_nvme = _dict(data.get("nvme_self_test_log")).get("table")
    if isinstance(table_nvme, list):
        for entree in table_nvme:
            entree = _dict(entree)
            code = _entier(_dict(entree.get("self_test_result")).get("value"))
            etat = (_ETAT_NVME.get(code & 0xF, AUTOTEST_INCONNU)
                    if code is not None else AUTOTEST_INCONNU)
            resultat.append(Autotest(
                genre=_genre_autotest(_dict(entree.get("self_test_code")).get("string")),
                resultat=etat,
                heures=_entier(entree.get("power_on_hours")),
            ))
    # smartctl liste déjà du plus récent au plus ancien : on garde cet ordre.
    return tuple(resultat[:AUTOTESTS_MONTRES])


def _raison_illisible(data: dict, transport: str) -> str:
    """Pourquoi un disque n'a pas répondu (affichage neutre).

    Les droits passent AVANT le transport : sans sudo, un disque USB échoue
    aussi par « Permission denied », et l'accuser du boîtier serait faux — la
    bonne réponse est de donner le mot de passe, pas de changer de boîtier.
    """
    if any("permission denied" in m for m in _messages(data)):
        return RAISON_DROITS
    if transport == "usb":
        return RAISON_USB
    return RAISON_NON_PRIS_EN_CHARGE


def parse_disque(nom: str, brut: str, transport: str = "") -> DisqueSmart:
    """Un bloc JSON de `smartctl -j` → DisqueSmart. Jamais d'exception.

    Un bloc vide ou malformé donne un disque non lisible, jamais « sain ».
    """
    transport = _normaliser(transport)
    nvme_nom = nom.startswith("nvme") or transport == "nvme"
    try:
        data = json.loads(brut) if (brut or "").strip() else None
    except (ValueError, TypeError):
        data = None
    if not isinstance(data, dict):
        return DisqueSmart(nom=nom, nvme=nvme_nom, transport=transport,
                           raison=RAISON_USB if transport == "usb"
                           else RAISON_NON_PRIS_EN_CHARGE)

    passed = _dict(data.get("smart_status")).get("passed")
    # Lisible = le disque a rendu SON verdict. L'absence de `smart_status`
    # (permission refusée, boîtier muet, disque en veille) suffit à le dire —
    # jamais le seul code retour.
    lisible = isinstance(passed, bool)
    en_veille = (not lisible) and _est_en_veille(data)

    log_nvme = _dict(data.get("nvme_smart_health_information_log"))
    type_device = _normaliser(_dict(data.get("device")).get("type"))
    nvme = nvme_nom or bool(log_nvme) or type_device == "nvme"

    attributs = _attributs_ata(data)
    erreurs = attributs.get(ATTR_ERREURS)
    if nvme:
        erreurs = _entier(log_nvme.get("media_errors"))
    alerte = _entier(log_nvme.get("critical_warning"))

    # « Sa vie » : champ global de smartctl d'abord, sinon le journal NVMe.
    allumages = _entier(data.get("power_cycle_count"))
    if allumages is None and nvme:
        allumages = _entier(log_nvme.get("power_cycles"))
    unites = _entier(log_nvme.get("data_units_written")) if nvme else None

    return DisqueSmart(
        nom=nom,
        modele=str(data.get("model_name") or "").strip(),
        lisible=lisible,
        en_veille=en_veille,
        sante_ok=passed if lisible else None,
        # Température : UNIQUEMENT `temperature.current`. L'attribut 194 empaquette
        # plusieurs valeurs chez certains fabricants (292058759209 pour 41 °C sur
        # un Toshiba réel).
        temperature_c=_entier(_dict(data.get("temperature")).get("current")),
        heures=_entier(_dict(data.get("power_on_time")).get("hours")),
        secteurs_realloues=attributs.get(ATTR_REALLOUES),
        secteurs_en_attente=attributs.get(ATTR_EN_ATTENTE),
        secteurs_illisibles=attributs.get(ATTR_ILLISIBLES),
        erreurs_signalees=erreurs,
        usure_pct=_entier(log_nvme.get("percentage_used")) if nvme else None,
        alerte_critique_nvme=bool(alerte),
        nvme=nvme,
        transport=transport,
        raison="" if (lisible or en_veille) else _raison_illisible(data, transport),
        allumages=allumages,
        octets_ecrits=unites * OCTETS_PAR_UNITE_NVME if unites is not None else None,
        reserve_pct=_entier(log_nvme.get("available_spare")) if nvme else None,
        reserve_seuil_pct=_entier(log_nvme.get("available_spare_threshold")) if nvme else None,
        autotests=_autotests(data) if lisible else (),
    )


def parse_etat(sortie: str) -> EtatSmart:
    """Parse la sortie de `build_etat_cmd`. Jamais d'exception.

    Une sortie vide donne « aucun disque » : jamais « sain ».
    """
    absent, virt, blocs = _decouper(sortie)
    if absent:
        # Le marqueur n'apparaît QUE si `command -v smartctl` a échoué.
        return EtatSmart(outil_absent=True)
    valeurs_virt = [_normaliser(l) for l in virt if l.strip()]
    virtualise = bool(valeurs_virt) and valeurs_virt[0] != "none"
    disques = tuple(parse_disque(nom, brut, transport) for nom, transport, brut in blocs)
    return EtatSmart(disques=disques, virtualise=virtualise)


# ============================================================================
#                                 VERDICTS
# ============================================================================
def seuil_temperature(d: DisqueSmart) -> int:
    return SEUIL_TEMP_NVME_C if d.nvme else SEUIL_TEMP_SATA_C


def _zones_abimees(d: DisqueSmart) -> int:
    """Somme des compteurs de secteurs connus (un compteur absent ne compte pas)."""
    return sum(v for v in (d.secteurs_realloues, d.secteurs_en_attente,
                           d.secteurs_illisibles) if v)


def niveau_disque(d: DisqueSmart) -> str:
    """`ok` / `warning` / `danger` (vocabulaire de Santé), ou `inconnu`.

    `sante_ok is None` ne donne JAMAIS `ok` : on ne promet pas ce qu'on n'a
    pas lu.
    """
    if not d.lisible or d.en_veille:
        return NIVEAU_INCONNU
    if d.sante_ok is False or d.alerte_critique_nvme:
        return "danger"
    if _zones_abimees(d) > 0 or (d.erreurs_signalees or 0) > 0:
        return "warning"
    if d.usure_pct is not None and d.usure_pct >= SEUIL_USURE_PCT:
        return "warning"
    if d.temperature_c is not None and d.temperature_c >= seuil_temperature(d):
        return "warning"
    if d.sante_ok is True:
        return "ok"
    return NIVEAU_INCONNU


def raison_lisible(d: DisqueSmart) -> str:
    """Phrase neutre pour un disque non jugé (jamais une alerte)."""
    if d.en_veille:
        return "En veille, non lu : l'appli ne réveille pas un disque endormi."
    if d.raison == RAISON_USB:
        return "État non lisible à travers ce boîtier USB."
    if d.raison == RAISON_DROITS:
        return "État non lisible : la lecture demande les droits root."
    return "État non lisible : ce disque ne répond pas aux questions de santé."


def verdict_disque(d: DisqueSmart) -> str:
    """Verdict rédigé d'un disque. Plusieurs signes → plusieurs phrases."""
    niveau = niveau_disque(d)
    if niveau == NIVEAU_INCONNU:
        return raison_lisible(d)
    if niveau == "danger":
        return ("Ce disque annonce lui-même une panne. Vérifiez vos sauvegardes "
                "maintenant et prévoyez son remplacement.")
    phrases: list[str] = []
    zones = _zones_abimees(d)
    if zones > 0:
        phrases.append(
            f"Ce disque a commencé à mettre de côté des zones abîmées ({zones}). "
            "Il fonctionne, mais c'est le signe habituel d'une fin de vie : à "
            "remplacer sans urgence, sauvegardes à jour."
        )
    if (d.erreurs_signalees or 0) > 0:
        phrases.append(
            f"Ce disque a signalé des erreurs de lecture qu'il n'a pas pu corriger "
            f"({d.erreurs_signalees}). C'est un signe d'usure : sauvegardes à jour, "
            "remplacement à prévoir."
        )
    if d.usure_pct is not None and d.usure_pct >= SEUIL_USURE_PCT:
        phrases.append(f"Ce SSD a consommé {d.usure_pct} % de sa durée de vie prévue.")
    if d.temperature_c is not None and d.temperature_c >= seuil_temperature(d):
        phrases.append(
            f"Ce disque chauffe ({d.temperature_c} °C) : vérifiez l'aération du boîtier."
        )
    return " ".join(phrases) if phrases else "Aucun signe d'usure anormale."


def niveau_global(etat: EtatSmart) -> str:
    """Le pire des disques lisibles ; `inconnu` n'aggrave rien.

    `inconnu` seulement si AUCUN disque n'a pu être jugé.
    """
    niveaux = [niveau_disque(d) for d in etat.disques]
    juges = [n for n in niveaux if n != NIVEAU_INCONNU]
    if not juges:
        return NIVEAU_INCONNU
    return max(juges, key=lambda n: _RANG.get(n, -1))


def _pluriel(n: int, mot: str) -> str:
    return f"{n} {mot}" + ("s" if n > 1 else "")


def resume_court(etat: EtatSmart) -> str:
    """« 3 disques sains », « 1 disque à surveiller », « non lisible (machine virtuelle) »…"""
    if etat.outil_absent:
        return "smartmontools non installé"
    niveaux = [niveau_disque(d) for d in etat.disques]
    juges = [n for n in niveaux if n != NIVEAU_INCONNU]
    if not juges:
        if etat.virtualise:
            return "non lisible (machine virtuelle)"
        return "aucun disque lisible"
    pannes = niveaux.count("danger")
    alertes = niveaux.count("warning")
    if pannes:
        return _pluriel(pannes, "disque") + " en panne annoncée"
    if alertes:
        return _pluriel(alertes, "disque") + " à surveiller"
    sains = niveaux.count("ok")
    return _pluriel(sains, "disque") + (" sains" if sains > 1 else " sain")


def age_lisible(heures: int | None) -> str:
    """« 3 ans et 2 mois de fonctionnement » (un mois ≈ 730 h, un an = 8 760 h)."""
    if heures is None:
        return ""
    ans, reste = divmod(max(0, int(heures)), 8760)
    mois = reste // 730
    if ans == 0 and mois == 0:
        return "moins d'un mois de fonctionnement"
    morceaux = []
    if ans:
        morceaux.append(f"{ans} an" + ("s" if ans > 1 else ""))
    if mois:
        morceaux.append(f"{mois} mois")
    return " et ".join(morceaux) + " de fonctionnement"


def ligne_secondaire(d: DisqueSmart) -> str:
    """« 41 °C · 3 ans et 2 mois de fonctionnement » (vide si rien de lu)."""
    morceaux = []
    if d.temperature_c is not None:
        morceaux.append(f"{d.temperature_c} °C")
    age = age_lisible(d.heures)
    if age:
        morceaux.append(age)
    return " · ".join(morceaux)


# Compteurs du détail dépliable, chacun expliqué en une phrase.
_EXPLICATIONS = (
    ("secteurs_realloues", "secteurs réalloués",
     "zones abîmées remplacées par des zones de réserve"),
    ("secteurs_en_attente", "secteurs en attente",
     "zones devenues douteuses, que le disque surveille avant de les remplacer"),
    ("secteurs_illisibles", "secteurs illisibles",
     "zones dont le contenu n'a pas pu être relu ni corrigé"),
    ("erreurs_signalees", "erreurs signalées",
     "lectures que le disque n'a pas réussi à corriger lui-même"),
    ("usure_pct", "usure du SSD (%)",
     "part de la durée de vie prévue par le fabricant déjà consommée"),
)


def compteurs_expliques(d: DisqueSmart) -> list[tuple[str, int, str]]:
    """[(libellé, valeur, explication)] des seuls compteurs lus (None omis)."""
    lignes = []
    for champ, libelle, explication in _EXPLICATIONS:
        valeur = getattr(d, champ)
        if valeur is not None:
            lignes.append((libelle, valeur, explication))
    return lignes


# Infobulles : l'explication longue, pour qui découvre ces notions. Une par
# libellé du détail (compteurs, « sa vie », autotests).
INFOBULLES = {
    "secteurs réalloués": (
        "Un disque garde en réserve des zones neuves. Quand une zone s'abîme, il "
        "la remplace par une zone de réserve et compte le remplacement ici.\n"
        "0 est la norme. Un chiffre qui augmente d'une lecture à l'autre est le "
        "signe d'un disque qui s'use : vérifiez vos sauvegardes."
    ),
    "secteurs en attente": (
        "Zones que le disque n'a pas réussi à lire correctement et qu'il surveille. "
        "Elles seront soit réparées, soit remplacées.\n0 est la norme."
    ),
    "secteurs illisibles": (
        "Zones dont le contenu est perdu : le disque n'a pas pu les relire, même "
        "en corrigeant.\n0 est la norme ; au-delà, des fichiers peuvent être abîmés."
    ),
    "erreurs signalées": (
        "Lectures que le disque n'a pas su corriger tout seul.\n0 est la norme."
    ),
    "usure du SSD (%)": (
        "Un SSD supporte un nombre limité d'écritures. Ce pourcentage dit la part "
        "déjà consommée de la durée de vie prévue par le fabricant.\nÀ 100 %, il ne "
        "s'arrête pas forcément, mais il sort de ce que le fabricant garantit."
    ),
    "allumages": (
        "Nombre de fois où le disque a été mis sous tension depuis sa fabrication.\n"
        "Simple information : sur un serveur allumé en permanence, il reste bas ; "
        "un disque USB souvent débranché l'augmente."
    ),
    "données écrites": (
        "Quantité totale de données écrites sur ce SSD depuis sa fabrication.\n"
        "Les fabricants garantissent un volume d'écriture (noté « TBW » dans la "
        "fiche technique) : le comparer à ce chiffre dit où en est le SSD."
    ),
    "réserve de secours": (
        "Un SSD garde de la place en réserve pour remplacer les cellules qui "
        "s'usent. 100 % = réserve intacte.\nSous le seuil du fabricant, le SSD "
        "le signale lui-même : il est temps de prévoir son remplacement."
    ),
    "autotests": (
        "Un autotest est un contrôle que le disque fait sur lui-même. Le test "
        "court (2 minutes environ) vérifie l'électronique et un morceau de la "
        "surface ; le test long (plusieurs heures) relit toute la surface.\n"
        "L'appli n'en lance jamais : elle montre ceux déjà faits (à la main, ou "
        "programmés par le service smartd)."
    ),
}


def taille_lisible(octets: int | None) -> str:
    """« 12,3 To » (unités décimales, comme les fiches des fabricants)."""
    if octets is None:
        return ""
    valeur = float(max(0, octets))
    unite = "o"
    for unite in ("o", "Ko", "Mo", "Go", "To", "Po"):
        if valeur < 1000 or unite == "Po":
            break
        valeur /= 1000
    texte = f"{valeur:.0f}" if unite == "o" or valeur >= 100 else f"{valeur:.1f}"
    return texte.replace(".", ",") + f" {unite}"


def details_vie(d: DisqueSmart) -> list[tuple[str, str, str]]:
    """[(libellé, valeur, explication courte)] de « sa vie » (lus seulement)."""
    lignes = []
    if d.allumages is not None:
        lignes.append(("allumages", f"{d.allumages:,}".replace(",", " "),
                       "mises sous tension depuis la fabrication"))
    if d.octets_ecrits is not None:
        lignes.append(("données écrites", taille_lisible(d.octets_ecrits),
                       "écrites sur ce SSD depuis sa fabrication"))
    if d.reserve_pct is not None:
        explication = "place gardée pour remplacer les cellules usées"
        if d.reserve_seuil_pct is not None:
            explication += f" (le fabricant alerte sous {d.reserve_seuil_pct} %)"
        lignes.append(("réserve de secours", f"{d.reserve_pct} %", explication))
    return lignes


_GENRES_AUTOTEST = {"court": "Test court", "long": "Test long",
                    "transport": "Test après transport", "sélectif": "Test sélectif",
                    "autre": "Autotest"}
_RESULTATS_AUTOTEST = {
    AUTOTEST_REUSSI: "terminé sans erreur",
    AUTOTEST_ECHEC: "a trouvé une erreur",
    AUTOTEST_INTERROMPU: "interrompu avant la fin",
    AUTOTEST_EN_COURS: "en cours",
    AUTOTEST_INCONNU: "résultat non reconnu",
}


def ligne_autotest(t: Autotest, heures_actuelles: int | None) -> str:
    """« Test court : terminé sans erreur — il y a environ 12 jours de fonctionnement »."""
    texte = (f"{_GENRES_AUTOTEST.get(t.genre, 'Autotest')} : "
             f"{_RESULTATS_AUTOTEST.get(t.resultat, _RESULTATS_AUTOTEST[AUTOTEST_INCONNU])}")
    if t.heures is None or heures_actuelles is None:
        return texte
    # Les heures du journal sont celles du disque : l'écart se compte en temps
    # de FONCTIONNEMENT, pas au calendrier (un disque souvent éteint « vieillit »
    # moins vite que l'horloge).
    ecart = heures_actuelles - t.heures
    if ecart < 0:
        return texte
    if ecart < 24:
        return texte + " — dans les dernières 24 heures de fonctionnement"
    jours = ecart // 24
    if jours < 60:
        return texte + f" — il y a environ {jours} jour" + ("s" if jours > 1 else "") \
            + " de fonctionnement"
    return texte + " — il y a environ " + age_lisible(ecart)


# ============================================================================
#                         HISTORIQUE (franchissements)
# ============================================================================
def titre_evenement(nom: str, niveau: str) -> str:
    """Libellé rédigé d'un franchissement — jamais de sortie `smartctl`."""
    if niveau == "danger":
        return f"Le disque {nom} annonce une panne"
    if niveau == "warning":
        return f"Le disque {nom} commence à montrer des signes d'usure"
    return f"Le disque {nom} ne montre plus de signe d'usure"
