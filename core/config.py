"""core/config.py — configuration persistée dans config.json.

`config.json` vit à côté de `main.py` (racine du projet). Il ne contient
**jamais de secret** : ni mot de passe SSH ni passphrase. Les seules données
sensibles éventuelles (mot de passe SSH) restent en mémoire (voir brique 08 pour
le coffre chiffré).

Depuis la brique 16, le fichier est en **version 2** : un bloc `global`
(préférences d'appli) et une liste `profils` — un serveur par profil, un seul
actif à la fois. Le routage est INTERNE : `get`/`set` gardent exactement leur
signature et leur comportement d'erreur, et servent la valeur du profil actif ou
du bloc global selon la clé. Aucun module métier n'a à connaître les profils.

Contrat (inchangé) :
    Config()          -> charge automatiquement config.json (défauts si absent)
    config.get(key)   -> valeur (KeyError si la clé n'est pas un défaut connu)
    config.set(key, value) -> met à jour puis save() immédiatement

Contrat ajouté (brique 16) :
    config.profils() / profil_actif_id() / nom_profil_actif()
    config.activer(id) / creer(nom, depuis_id) / renommer(id, nom) / supprimer(id)
    config.chemin_donnees_profil() -> dossier local `profils/<id>/`

« Oublier ce serveur » (Réglages) :
    config.oublier_reglages_appris() -> remet à zéro les réglages « état installé »
    du profil actif (`CHAMPS_OUBLIES`), garde adresses/ports/comptes/chemins.
"""
from __future__ import annotations

import copy
import os
import shutil
from typing import Any

from core.fichiers_proteges import dossier_donnees, ecrire_json, lire_json
from core.profils import (
    CHAMPS_OUBLIES,
    GLOBAL_DEFAULTS,
    PROFIL_DEFAULTS,
    CHAMPS_PROFIL,
    dupliquer,
    migrer_v1,
    normaliser_v2,
    profil_vierge,
    structure_vierge,
    valider_nom,
)

# Défauts — voir PLAN.md § Configuration. Toute clé absente d'ici est refusée
# par get/set : on garde un schéma fermé pour éviter les typos silencieuses.
# La répartition « par serveur » / « globale » vit dans core/profils.py.
CONFIG_DEFAULTS: dict[str, Any] = {**PROFIL_DEFAULTS, **GLOBAL_DEFAULTS}

# Fichiers de données locales déplacés dans le profil lors de la migration v1→v2.
_FICHIERS_DONNEES = ("services.json", "pg_accounts.json")


def chemin_config_par_defaut() -> str:
    """Emplacement de `config.json` : dossier de données de la brique 18.

    En développement c'est la racine du projet (comportement historique) ; une
    fois l'appli gelée, `%APPDATA%\\GestionnaireServeur` ou l'équivalent XDG.
    """
    return os.path.join(dossier_donnees(), "config.json")


def chemin_config_simulation() -> str:
    """`config.json` du mode simulation (`--fake`), à part du vrai.

    « Découvrir sans serveur » relance l'appli en `--fake` : sans dossier à
    part, les Réglages, serveurs et événements simulés de la démo restaient
    dans la vraie configuration (relecture du 06/12/2026). Le coffre et les
    données par profil suivent, puisqu'ils se rangent à côté de ce fichier.
    """
    return os.path.join(dossier_donnees(), "simulation", "config.json")


class Config:
    """Accès typé et fermé à config.json, routé vers le profil actif.

    Le fichier est chargé au constructeur (et migré si besoin). Les valeurs
    inconnues du fichier sont ignorées au chargement afin de rester robuste aux
    évolutions de schéma.
    """

    def __init__(self, path: str | None = None):
        self._path = path or chemin_config_par_defaut()
        self._data: dict[str, Any] = structure_vierge()
        self.load()

    # ------------------------------------------------------------------ IO
    def load(self) -> None:
        """(Re)charge config.json. Fichier absent = structure v2 vierge.

        Un fichier version 1 (plat, sans `"version"`) est migré : copie de
        sûreté `config.json.bak-v1`, conversion, puis déplacement des fichiers de
        données (`services.json`, `pg_accounts.json`) dans `profils/<id>/`.
        Migration idempotente : un fichier déjà en v2 est simplement relu.
        """
        stored = self._read_file()
        if stored is None:
            self._data = structure_vierge()
            return
        if stored.get("version") == 2:
            self._data = normaliser_v2(stored)
            return
        # Version 1 : copie de sûreté AVANT toute réécriture.
        self._sauver_copie_v1(stored)
        self._data = migrer_v1(stored)
        self.save()
        self._deplacer_donnees_v1()

    def _read_file(self) -> dict | None:
        """Contenu de config.json (protégé ou clair). None si absent/corrompu.

        `lire_json` protège au passage un fichier trouvé en clair (brique 18) et
        retombe sur None si l'enveloppe est illisible — dans les deux cas on
        garde le comportement historique : défauts plutôt que plantage.
        """
        stored = lire_json(self._path)
        return stored if isinstance(stored, dict) else None

    def _sauver_copie_v1(self, donnees: dict) -> None:
        """Écrit `config.json.bak-v1` (jamais écrasée deux fois).

        La copie passe par `ecrire_json` : elle est protégée comme l'original,
        au lieu de laisser une version 1 en clair traîner à côté (brique 18).
        """
        backup = self._path + ".bak-v1"
        if os.path.exists(backup):
            return
        try:
            ecrire_json(backup, donnees)
        except OSError:
            pass  # la sauvegarde de courtoisie n'est jamais bloquante

    def _deplacer_donnees_v1(self) -> None:
        """Déplace services.json / pg_accounts.json dans le dossier du profil migré."""
        source_dir = os.path.dirname(os.path.abspath(self._path))
        cible_dir = self.chemin_donnees_profil()
        for nom in _FICHIERS_DONNEES:
            source = os.path.join(source_dir, nom)
            cible = os.path.join(cible_dir, nom)
            if not os.path.exists(source) or os.path.exists(cible):
                continue
            try:
                shutil.move(source, cible)
            except OSError:
                pass  # fichier verrouillé : on le laisse où il est, sans perte

    def save(self) -> None:
        """Écrit config.json (indenté, UTF-8). Ne persiste que les clés connues."""
        profils = []
        for profil in self._data["profils"]:
            propre = {"id": profil["id"], "nom": profil["nom"]}
            if profil.get("secrets_v1"):
                propre["secrets_v1"] = True
            for cle in PROFIL_DEFAULTS:
                propre[cle] = profil[cle]
            profils.append(propre)
        to_write = {
            "version": 2,
            "profil_actif": self._data["profil_actif"],
            "global": {cle: self._data["global"][cle] for cle in GLOBAL_DEFAULTS},
            "profils": profils,
        }
        ecrire_json(self._path, to_write)

    # --------------------------------------------------------------- accès
    def get(self, key: str) -> Any:
        """Valeur courante. KeyError si la clé n'est pas un défaut connu."""
        if key in GLOBAL_DEFAULTS:
            return self._data["global"][key]
        if key in PROFIL_DEFAULTS:
            return self._profil_actif()[key]
        raise KeyError(f"clé de configuration inconnue : {key!r}")

    def set(self, key: str, value: Any) -> None:
        """Met à jour la clé puis sauvegarde. KeyError si clé inconnue."""
        if key in GLOBAL_DEFAULTS:
            self._data["global"][key] = value
        elif key in PROFIL_DEFAULTS:
            self._profil_actif()[key] = value
        else:
            raise KeyError(f"clé de configuration inconnue : {key!r}")
        self.save()

    def set_plusieurs(self, valeurs: dict) -> None:
        """Met à jour plusieurs clés puis sauvegarde UNE fois (relecture bêta
        lot 4, O5 : « Enregistrer » des Réglages réécrivait le fichier chiffré
        une quinzaine de fois). Toutes les clés sont vérifiées avant d'en
        changer une : KeyError, et rien n'est modifié, si l'une est inconnue."""
        for key in valeurs:
            if key not in GLOBAL_DEFAULTS and key not in PROFIL_DEFAULTS:
                raise KeyError(f"clé de configuration inconnue : {key!r}")
        for key, value in valeurs.items():
            if key in GLOBAL_DEFAULTS:
                self._data["global"][key] = value
            else:
                self._profil_actif()[key] = value
        self.save()

    @property
    def path(self) -> str:
        return self._path

    # ------------------------------------------------------------- profils
    def _profil_actif(self) -> dict:
        for profil in self._data["profils"]:
            if profil["id"] == self._data["profil_actif"]:
                return profil
        # Incohérence impossible en usage normal (normaliser_v2 la corrige au
        # chargement) : on se rabat sur le premier profil pour ne jamais planter.
        premier = self._data["profils"][0]
        self._data["profil_actif"] = premier["id"]
        return premier

    def _trouver(self, profil_id: str) -> dict:
        for profil in self._data["profils"]:
            if profil["id"] == profil_id:
                return profil
        raise KeyError(f"profil inconnu : {profil_id!r}")

    def profils(self) -> list[dict]:
        """Liste des profils (copies) : id, nom et réglages."""
        return [dict(profil) for profil in self._data["profils"]]

    def profil_actif_id(self) -> str:
        return self._profil_actif()["id"]

    def nom_profil_actif(self) -> str:
        return self._profil_actif()["nom"]

    def activer(self, profil_id: str) -> None:
        """Change le profil actif. KeyError si l'id est inconnu."""
        self._trouver(profil_id)
        self._data["profil_actif"] = profil_id
        self.save()

    def creer(self, nom: str, depuis_id: str | None = None) -> str:
        """Crée un profil (vierge ou duplication des réglages). Retourne son id.

        La duplication copie les RÉGLAGES uniquement : jamais les secrets du
        coffre, jamais les données locales du profil source.
        """
        erreurs = valider_nom(nom, self._data["profils"])
        if erreurs:
            raise ValueError(" ".join(erreurs))
        if depuis_id is None:
            profil = profil_vierge(nom)
        else:
            profil = dupliquer(self._trouver(depuis_id), nom)
        self._data["profils"].append(profil)
        self.save()
        return profil["id"]

    def regler_profil(self, profil_id: str, valeurs: dict[str, Any]) -> None:
        """Règle des clés d'un profil donné, actif ou non, puis sauvegarde.

        Sert à préparer un serveur ajouté sans basculer dessus (étape
        « Brancher l'application sur ce serveur », 06/12/2026). KeyError si le
        profil ou une clé est inconnu (clé globale comprise) : rien n'est écrit.
        """
        profil = self._trouver(profil_id)
        inconnues = [cle for cle in valeurs if cle not in PROFIL_DEFAULTS]
        if inconnues:
            raise KeyError(f"clé de profil inconnue : {inconnues[0]!r}")
        profil.update(valeurs)
        self.save()

    def renommer(self, profil_id: str, nom: str) -> None:
        """Renomme un profil (id et données inchangés). ValueError si nom invalide."""
        profil = self._trouver(profil_id)
        erreurs = valider_nom(nom, self._data["profils"], ignore_id=profil_id)
        if erreurs:
            raise ValueError(" ".join(erreurs))
        profil["nom"] = nom.strip()
        self.save()

    def supprimer(self, profil_id: str) -> None:
        """Supprime un profil de config.json. Refusé sur l'actif et sur le dernier.

        Les secrets du coffre et le dossier local `profils/<id>/` sont à purger
        par l'appelant (voir `ui/main_window.py`) : `Config` ne touche qu'au
        fichier de configuration.
        """
        profil = self._trouver(profil_id)
        if profil_id == self._data["profil_actif"]:
            raise ValueError("Impossible de supprimer le serveur actif : bascule d'abord "
                             "sur un autre serveur.")
        if len(self._data["profils"]) <= 1:
            raise ValueError("Impossible de supprimer le dernier serveur.")
        self._data["profils"].remove(profil)
        self.save()

    def oublier_reglages_appris(self) -> list[str]:
        """Remet à leur défaut les réglages « état installé » du profil actif.

        Seules les clés de `CHAMPS_OUBLIES` bougent : adresses, ports, comptes,
        chemins et préférences restent. Retourne les clés réellement modifiées
        (liste vide = déjà vierge). Les secrets du coffre et les fichiers locaux
        du profil ne sont pas de son ressort (voir `core/oubli_serveur.py`).
        """
        profil = self._profil_actif()
        modifiees: list[str] = []
        for cle in CHAMPS_OUBLIES:
            neuve = copy.deepcopy(PROFIL_DEFAULTS[cle])   # dict/list : jamais partagés
            if profil.get(cle) != neuve:
                profil[cle] = neuve
                modifiees.append(cle)
        if modifiees:
            self.save()
        return modifiees

    def profil_actif_secrets_v1(self) -> bool:
        """Le profil actif porte-t-il encore ses secrets sous leur clé nue ?"""
        return bool(self._profil_actif().get("secrets_v1"))

    def effacer_marqueur_secrets_v1(self) -> None:
        """Efface le marqueur `secrets_v1` du profil actif (secrets migrés)."""
        profil = self._profil_actif()
        if profil.pop("secrets_v1", None):
            self.save()

    # ------------------------------------------------------- données locales
    def dossier_profils(self) -> str:
        """Dossier racine des données par profil (`profils/`, à côté de config.json)."""
        return os.path.join(os.path.dirname(os.path.abspath(self._path)), "profils")

    def chemin_donnees(self, profil_id: str) -> str:
        """Dossier local d'un profil donné (non créé)."""
        return os.path.join(self.dossier_profils(), profil_id)

    def chemin_donnees_profil(self) -> str:
        """Dossier local du profil actif, créé à la demande.

        Y vivent `services.json` et `pg_accounts.json` : les données locales
        suivent le serveur, sans que les modules aient à s'en occuper.
        """
        dossier = self.chemin_donnees(self.profil_actif_id())
        try:
            os.makedirs(dossier, exist_ok=True)
        except OSError:
            pass
        return dossier


# Champs de service d'un profil (réexport de commodité pour les tests).
__all__ = ["CONFIG_DEFAULTS", "Config", "CHAMPS_PROFIL"]
