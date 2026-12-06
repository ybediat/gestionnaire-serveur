"""core/services_perso.py — modèle et validation des « Mes services » (brique 07).

Pur et testable (aucun Qt). Un « service personnalisé » est une déclaration
faite depuis l'interface — nom, conteneur cible, boutons de commandes, routines,
recette de sauvegarde — stockée dans `services.json` (à côté de `config.json`).
L'idée : gérer un nouveau service installé via Dockge SANS reprogrammer l'appli.

Ce module fournit :
  * les dataclasses du modèle (`ServiceDef` & co) ;
  * `charger` / `enregistrer` : round-trip JSON tolérant ;
  * `valider` : contrôles de sûreté, messages d'erreur en français ;
  * `render_command` : substitution des variables `{…}` dans une commande ;
  * `chemin_sauvegarde` : destination normalisée d'une sauvegarde ;
  * `etapes_executees` : logique pure « étape finale toujours exécutée ».

Variables disponibles dans les commandes : `{conteneur}`, `{backup_dir}`,
`{date}` (AAAAMMJJ-HHMMSS) ; `{fichier}` UNIQUEMENT dans la commande de
sauvegarde (et obligatoire là). Les formats Docker `{{.Champ}}` / `{{json .}}`
(doubles accolades) sont laissés intacts et ne sont pas pris pour des variables.
"""
from __future__ import annotations

import os
import posixpath
import re
from dataclasses import dataclass, field
from datetime import datetime

from core.backup_storage import destination_sauvegarde
from core.fichiers_proteges import ecrire_json, lire_json

# Variables autorisées partout, et la variable réservée à la sauvegarde.
VARIABLES_BASE = {"conteneur", "backup_dir", "date"}
VARIABLE_FICHIER = "fichier"

# Motifs de commandes interdits dans toute l'appli (voir CLAUDE.md).
_MOTIFS_INTERDITS: list[tuple[str, str]] = [
    (r"docker\s+system\s+prune", "docker system prune"),
    (r"docker\s+volume\s+prune", "docker volume prune"),
    (r"\brm\s+-[a-zA-Z]*r", "rm -r"),      # rm -r, rm -rf, rm -fr…
    (r"\bmkfs\b", "mkfs"),
    (r"\bdd\s+if=", "dd if="),
]

# `{identifiant}` isolé (après neutralisation des doubles accolades Docker).
_VAR_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ============================================================================
#                                 MODÈLE
# ============================================================================
@dataclass
class BoutonDef:
    """Un bouton de commande unique."""

    libelle: str
    commande: str
    danger: bool = False


@dataclass
class RoutineDef:
    """Une routine : des étapes en séquence + une étape finale toujours tentée."""

    libelle: str
    etapes: list[str] = field(default_factory=list)
    etape_finale: str = ""  # exécutée même si une étape précédente a échoué


@dataclass
class SauvegardeDef:
    """Recette de sauvegarde. `commande` doit contenir la variable {fichier}."""

    commande: str
    extension: str = ".tar.gz"


@dataclass
class ServiceDef:
    """Un service déclaré depuis l'interface."""

    id: str
    nom: str
    conteneur: str
    boutons: list[BoutonDef] = field(default_factory=list)
    routines: list[RoutineDef] = field(default_factory=list)
    sauvegarde: SauvegardeDef | None = None


# ============================================================================
#                            CHARGEMENT / SAUVEGARDE
# ============================================================================
def services_json_path(config) -> str:
    """Chemin de `services.json` dans le dossier de données du profil actif.

    Depuis la brique 16, les données locales suivent le serveur actif
    (`profils/<id>/`). Repli à côté de `config.json` pour une config qui ne gère
    pas les profils (tests du socle).
    """
    dossier = getattr(config, "chemin_donnees_profil", None)
    if callable(dossier):
        return os.path.join(dossier(), "services.json")
    return os.path.join(os.path.dirname(os.path.abspath(config.path)), "services.json")


def charger(path: str) -> list[ServiceDef]:
    """Charge les services depuis un JSON. Fichier absent/illisible → liste vide."""
    data = lire_json(path)
    if not isinstance(data, list):
        return []
    services: list[ServiceDef] = []
    for item in data:
        if isinstance(item, dict):
            services.append(_service_from_dict(item))
    return services


def enregistrer(path: str, services: list[ServiceDef]) -> None:
    """Écrit les services dans un JSON (protégé si possible — brique 18)."""
    ecrire_json(path, [_service_to_dict(s) for s in services])


def _service_from_dict(item: dict) -> ServiceDef:
    boutons = [
        BoutonDef(
            libelle=str(b.get("libelle", "")),
            commande=str(b.get("commande", "")),
            danger=bool(b.get("danger", False)),
        )
        for b in item.get("boutons", [])
        if isinstance(b, dict)
    ]
    routines = [
        RoutineDef(
            libelle=str(r.get("libelle", "")),
            etapes=[str(e) for e in r.get("etapes", []) if str(e).strip()],
            etape_finale=str(r.get("etape_finale", "")),
        )
        for r in item.get("routines", [])
        if isinstance(r, dict)
    ]
    sauvegarde = None
    sav = item.get("sauvegarde")
    if isinstance(sav, dict) and str(sav.get("commande", "")).strip():
        sauvegarde = SauvegardeDef(
            commande=str(sav.get("commande", "")),
            extension=str(sav.get("extension", "") or ".tar.gz"),
        )
    return ServiceDef(
        id=str(item.get("id", "")),
        nom=str(item.get("nom", "")),
        conteneur=str(item.get("conteneur", "")),
        boutons=boutons,
        routines=routines,
        sauvegarde=sauvegarde,
    )


def _service_to_dict(service: ServiceDef) -> dict:
    data: dict = {
        "id": service.id,
        "nom": service.nom,
        "conteneur": service.conteneur,
        "boutons": [
            {"libelle": b.libelle, "commande": b.commande, "danger": b.danger}
            for b in service.boutons
        ],
        "routines": [
            {"libelle": r.libelle, "etapes": list(r.etapes), "etape_finale": r.etape_finale}
            for r in service.routines
        ],
    }
    if service.sauvegarde is not None:
        data["sauvegarde"] = {
            "commande": service.sauvegarde.commande,
            "extension": service.sauvegarde.extension,
        }
    return data


# ============================================================================
#                          VARIABLES & COMMANDES
# ============================================================================
def _variables_utilisees(template: str) -> list[str]:
    """Variables `{…}` d'un template, en ignorant les doubles accolades Docker."""
    sans_double = template.replace("{{", "").replace("}}", "")
    return _VAR_RE.findall(sans_double)


def render_command(template: str, contexte: dict[str, str]) -> str:
    """Remplace les variables `{…}` par leur valeur. Lève si l'une est inconnue.

    Seules les variables présentes dans `contexte` sont substituées ; les formats
    Docker `{{…}}` restent intacts.
    """
    inconnues = sorted({v for v in _variables_utilisees(template) if v not in contexte})
    if inconnues:
        raise ValueError("variable(s) inconnue(s) : " + ", ".join(inconnues))
    rendu = template
    for nom, valeur in contexte.items():
        rendu = rendu.replace("{" + nom + "}", str(valeur))
    return rendu


def commande_interdite(commande: str) -> str | None:
    """Retourne le libellé du motif interdit trouvé, ou None si la commande est OK."""
    for pattern, libelle in _MOTIFS_INTERDITS:
        if re.search(pattern, commande):
            return libelle
    return None


def chemin_sauvegarde(config, service: ServiceDef, extension: str) -> str:
    """Destination effective : <stockage principal>/<id>/<id>_<date><extension>."""
    backup_dir = destination_sauvegarde(config).dir
    date = datetime.now().strftime("%Y%m%d-%H%M%S")
    nom_fichier = f"{service.id}_{date}{extension}"
    return posixpath.join(backup_dir, service.id, nom_fichier)


# ============================================================================
#                                VALIDATION
# ============================================================================
def valider(services: list[ServiceDef]) -> list[str]:
    """Valide une liste de services. Retourne les erreurs (français), vide si OK."""
    erreurs: list[str] = []
    compte_ids: dict[str, int] = {}

    for index, service in enumerate(services):
        etiquette = service.nom.strip() or service.id.strip() or f"n°{index + 1}"
        prefixe = f"Service « {etiquette} »"

        if not service.id or not re.fullmatch(r"[a-z0-9-]+", service.id):
            erreurs.append(
                f"{prefixe} : l'identifiant doit être un slug [a-z0-9-] non vide."
            )
        else:
            compte_ids[service.id] = compte_ids.get(service.id, 0) + 1

        if not service.nom.strip():
            erreurs.append(f"{prefixe} : le nom est obligatoire.")
        if not service.conteneur.strip():
            erreurs.append(f"{prefixe} : le conteneur cible est obligatoire.")

        for bouton in service.boutons:
            if not bouton.libelle.strip():
                erreurs.append(f"{prefixe} : un bouton a un libellé vide.")
            erreurs += _valider_commande(
                prefixe, f"bouton « {bouton.libelle} »", bouton.commande, VARIABLES_BASE
            )

        for routine in service.routines:
            if not routine.libelle.strip():
                erreurs.append(f"{prefixe} : une routine a un libellé vide.")
            etapes = [e for e in routine.etapes if e.strip()]
            if not etapes and not routine.etape_finale.strip():
                erreurs.append(
                    f"{prefixe} : la routine « {routine.libelle} » n'a aucune étape."
                )
            ou = f"routine « {routine.libelle} »"
            for etape in etapes:
                erreurs += _valider_commande(prefixe, ou, etape, VARIABLES_BASE)
            if routine.etape_finale.strip():
                erreurs += _valider_commande(
                    prefixe, f"{ou} (étape finale)", routine.etape_finale, VARIABLES_BASE
                )

        if service.sauvegarde is not None:
            commande = service.sauvegarde.commande
            variables = VARIABLES_BASE | {VARIABLE_FICHIER}
            if not commande.strip():
                erreurs.append(f"{prefixe} : la commande de sauvegarde est vide.")
            else:
                if "{fichier}" not in commande:
                    erreurs.append(
                        f"{prefixe} : la commande de sauvegarde doit contenir {{fichier}}."
                    )
                erreurs += _valider_commande(prefixe, "sauvegarde", commande, variables)
            if not service.sauvegarde.extension.startswith("."):
                erreurs.append(
                    f"{prefixe} : l'extension de sauvegarde doit commencer par « . »."
                )

    for id_service, compte in compte_ids.items():
        if compte > 1:
            erreurs.append(
                f"L'identifiant « {id_service} » est utilisé par plusieurs services "
                "(il doit être unique)."
            )

    return erreurs


def _valider_commande(prefixe: str, ou: str, commande: str, variables: set[str]) -> list[str]:
    """Valide une commande : non vide, variables connues, motifs interdits."""
    erreurs: list[str] = []
    if not commande.strip():
        erreurs.append(f"{prefixe} : la commande du {ou} est vide.")
        return erreurs
    inconnues = sorted({v for v in _variables_utilisees(commande) if v not in variables})
    if inconnues:
        erreurs.append(
            f"{prefixe} : {ou} — variable(s) inconnue(s) : " + ", ".join(inconnues) + "."
        )
    interdit = commande_interdite(commande)
    if interdit:
        erreurs.append(
            f"{prefixe} : {ou} — commande interdite dans l'appli ({interdit})."
        )
    return erreurs


# ============================================================================
#                       LOGIQUE DE ROUTINE (pure)
# ============================================================================
def etapes_executees(
    etapes: list[str], etape_finale: str, echec_a: int | None
) -> list[str]:
    """Étapes réellement exécutées si l'étape d'indice `echec_a` échoue.

    `echec_a=None` → aucune n'échoue, toutes les étapes s'exécutent. Sinon, les
    étapes suivant l'échec sont sautées. L'étape finale (si non vide) est
    TOUJOURS tentée. Fonction pure : elle verrouille la garantie « finale ».
    """
    executees: list[str] = []
    echec = False
    for i, etape in enumerate(etapes):
        if echec:
            break
        executees.append(etape)
        if echec_a is not None and i == echec_a:
            echec = True
    if etape_finale.strip():
        executees.append(etape_finale)
    return executees
