"""core/fichiers_proteges.py — emplacement et protection des fichiers locaux (brique 18).

Deux besoins, un seul module :

1. **Où vivent les données.** Appli pensée pour tourner en PORTABLE (décidé le
   27/08/2026) : `config.json` & co restent à la racine du projet en
   développement, et une fois compilé, **à côté de l'exécutable** — jamais dans
   `%APPDATA%`/XDG. Le vrai outil de packaging de ce projet est **Nuitka**
   (`build_nuitka.bat`, `--standalone`), qui ne pose ni `sys.frozen` ni
   `sys._MEIPASS` (propres à PyInstaller — vérifié dans son code source, ces
   deux noms n'y apparaissent nulle part) : croire `sys.frozen` faisait passer
   ce module en mode « dev » même une fois packagé, bug non détecté avant la
   brique 61 faute d'avoir jamais testé contre le vrai exécutable. La détection
   passe par `__compiled__`, posé par Nuitka sur `__main__` (`_est_gele()`).

2. **Protection de la cartographie.** Les JSON locaux décrivent le serveur
   (adresse, conteneurs, chemins, recettes de sauvegarde). On veut que quelqu'un
   qui récupère ces fichiers **par opportunité** (clé USB, sauvegarde cloud,
   disque revendu) ne les lise pas d'un double-clic. Mécanisme (05/12/2026) :
   une **clé Fernet** tirée au hasard, rangée dans le **trousseau du système**
   via la bibliothèque `keyring` — Gestionnaire d'identifiants sous Windows,
   Secret Service (GNOME Keyring, KWallet) sous Linux, Trousseau sous macOS.
   Aucun mot de passe à retenir, et illisible hors du compte d'origine. Ce
   n'est PAS une défense contre un attaquant qui a déjà la session : les vrais
   secrets restent dans le coffre (brique 08).

   Avant le 05/12/2026, le mécanisme était **DPAPI** (Windows seulement). Les
   enveloppes DPAPI restent lisibles sous Windows et sont ré-écrites au format
   trousseau dès leur première lecture : la migration ne demande rien. Si le
   trousseau est inutilisable sous Windows, DPAPI reste le repli d'écriture.

Sans trousseau ni DPAPI (Linux sans session de bureau, par exemple), tout
fonctionne à l'identique en clair (l'appli le signale une fois). Formats sur
disque, au même nom de fichier qu'avant :

    {"_protege": "trousseau", "donnees": "<jeton Fernet du json UTF-8>"}
    {"_protege": "dpapi", "donnees": "<base64 de CryptProtectData(json UTF-8)>"}

Un fichier trouvé **en clair** alors que la protection est disponible est
ré-écrit protégé immédiatement après une lecture réussie : la migration ne
demande rien à l'utilisateur. Une enveloppe **illisible** (fichier venu d'un
autre compte ou d'un autre PC) n'est JAMAIS écrasée : elle est renommée
`<nom>.illisible-JJ-MM-AAAA` et la lecture retourne `None`, comme pour un JSON
corrompu — l'appelant retombe sur ses défauts.

Module volontairement sans Qt (testé par `tests/test_fichiers_proteges.py`) : le
journal est importé paresseusement pour rester importable seul.

3. **Export chiffré (migration de PC).** La clé du trousseau (comme DPAPI)
   est liée au compte d'origine : l'export doit donc contenir les JSON déchiffrés pour être
   lisible ailleurs — mais on ne veut pas pour autant d'un zip en clair sur
   une clé USB. `exporter_en_clair(..., mot_de_passe=...)` construit le zip en
   mémoire (jamais sur disque en clair) puis le chiffre via `chiffrer_export`
   (PBKDF2-SHA256 + Fernet, `cryptography` — déjà une dépendance du projet).
   Le résultat n'est plus un zip standard, d'où l'extension `.gs-export` :
   `dechiffrer_export` (mot de passe correct) rend les octets du zip original.
   Côté import, `importer_zip` écrit ce zip directement dans le dossier de
   données (pas de dézippage à la main) ; l'appelant protège ensuite ce qui
   vient d'être écrit avec `proteger_existants`.
"""
from __future__ import annotations

import base64
import ctypes
import io
import json
import os
import sys
import threading
import zipfile
from datetime import datetime
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

# Racine du projet = dossier parent de core/ (emplacement des données en dev).
_RACINE_PROJET = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Marqueur d'enveloppe protégée et mécanismes connus.
_CLE_MARQUEUR = "_protege"
MECANISME_TROUSSEAU = "trousseau"
MECANISME_DPAPI = "dpapi"
_MECANISMES = (MECANISME_TROUSSEAU, MECANISME_DPAPI)

# Entrée du trousseau qui garde la clé des fichiers locaux. Une seule clé par
# compte utilisateur : toutes les copies de l'appli de ce compte la partagent.
_TROUSSEAU_SERVICE = "GestionnaireServeur"
_TROUSSEAU_COMPTE = "cle-fichiers-locaux"

# Fichiers locaux connus, à la racine du dossier de données. Les fichiers de
# données par profil sont découverts dans `profils/<id>/` (brique 16).
FICHIERS_RACINE = (
    "config.json",
    "config.json.bak-v1",
    "known_hosts.json",
    "known_hosts_unlock.json",   # TOFU dédié du dropbear-initramfs (brique 44)
    "services.json",
    "pg_accounts.json",
    "backup_sources.json",
)

# Fichiers du coffre : déjà chiffrés par le mot de passe maître (brique 08), ils
# voyagent tels quels et ne sont jamais désenveloppés ici.
FICHIERS_COFFRE = ("vault.meta", "vault.enc")

# Renommages `.illisible-…` survenus depuis le lancement : la fenêtre principale
# les relève au démarrage pour expliquer la situation à l'utilisateur.
_renommages: list[str] = []

# Options DPAPI : jamais d'invite graphique (on tourne parfois sans fenêtre).
_CRYPTPROTECT_UI_FORBIDDEN = 0x01

# Conteneur de l'export chiffré : 4 octets magiques + sel PBKDF2 (16 octets) +
# jeton Fernet. Distinct de DPAPI — le sel voyage AVEC le fichier (il n'a pas
# de secret à protéger, contrairement à la clé), pour rester déchiffrable sur
# n'importe quel PC pourvu qu'on ait le mot de passe.
_EXPORT_MAGIC = b"GSX1"
_EXPORT_SEL_LONGUEUR = 16
# Itérations PBKDF2-SHA256 : recommandation OWASP 2023 pour ce couple.
_EXPORT_KDF_ITERATIONS = 600_000

# Verdict de `protection_disponible()`, calculé une fois par session.
_disponible: bool | None = None
# Mécanisme retenu pour ÉCRIRE (`mecanisme_actif()`), calculé une fois.
_mecanisme: str | None = None
_mecanisme_calcule = False
# Clé Fernet lue dans le trousseau : None = pas encore cherchée,
# False = trousseau inutilisable pendant cette session.
_cle_trousseau: bytes | bool | None = None


# ============================================================================
#                            DOSSIER DE DONNÉES
# ============================================================================
def _est_gele() -> bool:
    """Vrai si le programme tourne compilé par Nuitka (`--standalone`).

    PyInstaller pose `sys.frozen`/`sys._MEIPASS` ; Nuitka ne pose NI L'UN NI
    L'AUTRE (absents de tout son code source). Il pose en revanche
    `__compiled__` sur le module `__main__` — seul signal fiable pour ce
    projet, dont le vrai outil de packaging est Nuitka (`build_nuitka.bat`).
    """
    return hasattr(sys.modules.get("__main__"), "__compiled__")


def commande_relance(options: list[str] | None = None, *, gele: bool | None = None,
                     executable: str | None = None,
                     argv: list[str] | None = None) -> tuple[str, list[str]]:
    """(programme, arguments) pour relancer l'appli, options remplacées si données.

    `options=None` garde les options du lancement en cours (`sys.argv[1:]`) ;
    une liste les remplace (ex. `["--fake"]` pour la découverte sans serveur).

    Compilée par Nuitka, l'appli EST l'exécutable : on ne lui repasse pas son
    propre chemin en premier argument (argparse le refuserait). En
    développement, l'interpréteur Python reçoit d'abord le chemin de `main.py`.
    Les trois derniers paramètres ne servent qu'aux tests.
    """
    gele = _est_gele() if gele is None else gele
    executable = sys.executable if executable is None else executable
    argv = list(sys.argv) if argv is None else list(argv)
    suite = argv[1:] if options is None else list(options)
    if gele:
        return executable, suite
    return executable, [os.path.abspath(argv[0])] + suite


def _dossier_application() -> str:
    """Racine PORTABLE de l'appli : dossier de l'exécutable une fois compilé,
    racine du projet en développement. `dossier_donnees()` et
    `chemin_ressource()` partagent cette même racine — rien n'est jamais écrit
    dans `%APPDATA%`/XDG, tout reste à côté de l'exe.
    """
    if _est_gele():
        return os.path.dirname(os.path.abspath(sys.executable))
    return _RACINE_PROJET


def dossier_donnees() -> str:
    """Dossier où vivent les fichiers locaux (config, secrets…), créé à la
    demande. Voir `_dossier_application()` pour le choix de la racine."""
    dossier = _dossier_application()
    try:
        os.makedirs(dossier, exist_ok=True)
    except OSError:
        pass
    return dossier


def dossier_inscriptible(dossier: str) -> bool:
    """Peut-on écrire dans `dossier` ? Essai réel (fichier créé puis effacé) :
    les droits affichés ne disent pas tout sous Windows (Program Files,
    dossier protégé par l'antivirus)."""
    essai = os.path.join(dossier, f".essai-ecriture-{os.getpid()}")
    try:
        with open(essai, "w", encoding="utf-8") as fichier:
            fichier.write("ok")
        os.remove(essai)
        return True
    except OSError:
        return False


def chemin_ressource(*segments: str) -> str:
    """Chemin absolu d'une ressource embarquée en LECTURE SEULE (ex. une image).

    Distinct de `dossier_donnees()` seulement par l'usage (un fichier fourni
    avec l'appli, jamais écrit) : les deux résolvent la même racine PORTABLE,
    voir `_dossier_application()`.
    """
    return os.path.join(_dossier_application(), *segments)


# ============================================================================
#                          TROUSSEAU DU SYSTÈME
# ============================================================================
def _backend_trousseau():
    """Backend `keyring` du système, ou None s'il n'y en a pas d'utilisable.

    Choisi EXPLICITEMENT selon la plateforme plutôt que par la découverte
    automatique de `keyring` : celle-ci passe par les métadonnées du paquet
    (points d'entrée), que l'exécutable Nuitka n'embarque pas forcément. Sans
    ce choix explicite, le programme compilé ne trouverait aucun trousseau.
    """
    try:
        if sys.platform == "win32":
            from keyring.backends import Windows
            candidats = [Windows.WinVaultKeyring]
        elif sys.platform == "darwin":
            from keyring.backends import macOS
            candidats = [macOS.Keyring]
        else:
            from keyring.backends import SecretService
            candidats = [SecretService.Keyring]
            try:
                from keyring.backends import kwallet
                candidats.append(kwallet.DBusKeyring)
            except Exception:  # noqa: BLE001 — KWallet facultatif
                pass
    except Exception:  # noqa: BLE001 — keyring absent ou cassé : repli
        return None
    for classe in candidats:
        try:
            # `priority` lève une exception quand le backend est inutilisable
            # ici (pas de D-Bus, pas de pywin32-ctypes, trousseau absent…).
            if classe.priority <= 0:
                continue
            backend = classe()
        except Exception:  # noqa: BLE001
            continue
        if sys.platform == "win32":
            # Entrée gardée sur CE PC, jamais itinérante : même portée que DPAPI.
            try:
                backend.persist = "local machine"
            except Exception:  # noqa: BLE001
                pass
        return backend
    return None


def _cle_fernet_valide(texte) -> bytes | None:
    """La clé lue dans le trousseau, si c'est bien une clé Fernet."""
    if not isinstance(texte, str) or not texte.strip():
        return None
    cle = texte.strip().encode("ascii", errors="ignore")
    try:
        Fernet(cle)
    except (ValueError, TypeError):
        return None
    return cle


def _obtenir_cle_trousseau() -> bytes | None:
    """Clé Fernet des fichiers locaux, créée au premier besoin. None = indisponible.

    Mise en cache pour la session : le trousseau n'est interrogé qu'une fois.
    Une ERREUR du trousseau (verrouillé, refusé, D-Bus muet) ne crée jamais de
    nouvelle clé : seule une entrée réellement ABSENTE en provoque la création,
    sinon on écraserait la clé qui protège les fichiers existants.
    """
    global _cle_trousseau
    if _cle_trousseau is not None:
        return _cle_trousseau or None
    _cle_trousseau = False
    backend = _backend_trousseau()
    if backend is None:
        return None
    try:
        existante = backend.get_password(_TROUSSEAU_SERVICE, _TROUSSEAU_COMPTE)
        if existante is None:
            backend.set_password(_TROUSSEAU_SERVICE, _TROUSSEAU_COMPTE,
                                 Fernet.generate_key().decode("ascii"))
            # Relue : si une autre copie de l'appli l'a créée au même instant,
            # on adopte celle qui est réellement enregistrée.
            existante = backend.get_password(_TROUSSEAU_SERVICE, _TROUSSEAU_COMPTE)
    except Exception:  # noqa: BLE001 — toute anomalie = trousseau indisponible
        return None
    cle = _cle_fernet_valide(existante)
    if cle is None:
        # Entrée présente mais inexploitable : on ne l'écrase pas, on se replie.
        return None
    _cle_trousseau = cle
    return cle


def _proteger_trousseau(data: bytes) -> str | None:
    cle = _obtenir_cle_trousseau()
    if cle is None:
        return None
    return Fernet(cle).encrypt(data).decode("ascii")


def _deproteger_trousseau(jeton: str) -> bytes | None:
    cle = _obtenir_cle_trousseau()
    if cle is None or not isinstance(jeton, str) or not jeton:
        return None
    try:
        return Fernet(cle).decrypt(jeton.encode("ascii"))
    except (InvalidToken, ValueError, TypeError):
        return None


def mecanisme_actif() -> str | None:
    """Mécanisme utilisé pour écrire : trousseau, sinon DPAPI, sinon None (clair).

    DPAPI ne sert plus de repli que sous Windows, quand le trousseau ne répond
    pas (cas d'un exécutable où il manquerait `win32ctypes`, par exemple).
    """
    global _mecanisme, _mecanisme_calcule
    if not _mecanisme_calcule:
        if _obtenir_cle_trousseau() is not None:
            _mecanisme = MECANISME_TROUSSEAU
        elif _tester_dpapi():
            _mecanisme = MECANISME_DPAPI
        else:
            _mecanisme = None
        _mecanisme_calcule = True
    return _mecanisme


# ============================================================================
#                                  DPAPI
# ============================================================================
class _Blob(ctypes.Structure):
    """DATA_BLOB de wincrypt.h : longueur + pointeur sur les octets."""

    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob_entrant(data: bytes) -> _Blob:
    tampon = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(tampon, ctypes.POINTER(ctypes.c_char)))


def _blob_octets(blob: _Blob) -> bytes:
    return ctypes.string_at(blob.pbData, blob.cbData)


def _crypt32():
    """Handle vers crypt32.dll, ou None hors Windows / si la DLL manque."""
    if sys.platform != "win32":
        return None
    try:
        return ctypes.windll.crypt32
    except (AttributeError, OSError):
        return None


def protection_disponible() -> bool:
    """Une protection est-elle utilisable ici ? (trousseau, ou DPAPI en repli).

    Le verdict est mis en cache : la question est posée à chaque lecture et à
    chaque écriture, et la réponse ne change pas en cours de session.
    """
    global _disponible
    if _disponible is None:
        _disponible = mecanisme_actif() is not None
    return _disponible


def _tester_dpapi() -> bool:
    """Aller-retour témoin sur DPAPI. Toute anomalie = protection indisponible."""
    if _crypt32() is None:
        return False
    try:
        temoin = _proteger(b"temoin")
        return temoin is not None and _deproteger(temoin) == b"temoin"
    except Exception:  # noqa: BLE001
        return False


def _appel_dpapi(fonction, data: bytes) -> bytes | None:
    """Exécute CryptProtectData/CryptUnprotectData et libère le blob rendu."""
    entree = _blob_entrant(data)
    sortie = _Blob()
    ok = fonction(
        ctypes.byref(entree), None, None, None, None,
        _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(sortie),
    )
    if not ok:
        return None
    try:
        return _blob_octets(sortie)
    finally:
        try:
            ctypes.windll.kernel32.LocalFree(sortie.pbData)
        except Exception:  # noqa: BLE001 — fuite mémoire bénigne, jamais bloquante
            pass


def _proteger(data: bytes) -> bytes | None:
    crypt = _crypt32()
    if crypt is None:
        return None
    return _appel_dpapi(crypt.CryptProtectData, data)


def _deproteger(blob: bytes) -> bytes | None:
    crypt = _crypt32()
    if crypt is None:
        return None
    return _appel_dpapi(crypt.CryptUnprotectData, blob)


# ============================================================================
#                          LECTURE / ÉCRITURE JSON
# ============================================================================
def est_enveloppe(donnees: Any) -> bool:
    """`donnees` est-il une enveloppe chiffrée (et non des données) ?"""
    return isinstance(donnees, dict) and donnees.get(_CLE_MARQUEUR) in _MECANISMES


def _ouvrir_enveloppes_imbriquees(donnees: Any) -> Any | None:
    """Ouvre les enveloppes chiffrées DANS les données (14/12/2026).

    Constat sur un vrai PC : des fichiers du profil contenaient une enveloppe
    chiffrée elle-même enveloppée. Les modules recevaient alors un dict
    `{"_protege": …}` au lieu de leurs données, et affichaient une liste vide.
    None si une enveloppe intérieure ne s'ouvre pas.
    """
    for _ in range(4):
        if not est_enveloppe(donnees):
            return donnees
        donnees = _ouvrir_enveloppe(donnees)
        if donnees is None:
            return None
    return None if est_enveloppe(donnees) else donnees


class EnveloppeIllisible(OSError):
    """Enveloppe chiffrée qu'on ne sait pas ouvrir : rien n'est écrit.

    Sous-classe d'`OSError` : les appelants d'`ecrire_json` n'attrapent que
    celle-ci (fichier verrouillé, disque plein…), une enveloppe illisible doit
    être traitée pareil, jamais faire planter une page.
    """


def ecrire_json(chemin: str, donnees: Any) -> None:
    """Écrit `donnees` en JSON : protégé si possible, en clair sinon."""
    if est_enveloppe(donnees):
        # Jamais une enveloppe dans une enveloppe : on écrit son contenu.
        ouvert = _ouvrir_enveloppes_imbriquees(donnees)
        if ouvert is None:
            raise EnveloppeIllisible("enveloppe chiffrée illisible : rien n'est écrit")
        donnees = ouvert
    brut = json.dumps(donnees, indent=2, ensure_ascii=False).encode("utf-8")
    contenu: str | None = None
    if protection_disponible():
        mecanisme = mecanisme_actif()
        chiffre: str | None = None
        if mecanisme == MECANISME_TROUSSEAU:
            chiffre = _proteger_trousseau(brut)
        elif mecanisme == MECANISME_DPAPI:
            blob = _proteger(brut)
            if blob is not None:
                chiffre = base64.b64encode(blob).decode("ascii")
        if chiffre is not None:
            contenu = json.dumps({_CLE_MARQUEUR: mecanisme, "donnees": chiffre},
                                 indent=2)
    if contenu is None:
        contenu = brut.decode("utf-8")
    dossier = os.path.dirname(os.path.abspath(chemin))
    if dossier:
        os.makedirs(dossier, exist_ok=True)
    cree = not os.path.exists(chemin)
    # Écriture atomique (relecture du 14/12/2026) : fichier temporaire voisin
    # puis `os.replace`. Un arrêt brutal au milieu laisse l'ancien fichier
    # intact au lieu d'un demi-JSON illisible.
    temporaire = f"{chemin}.ecriture-{os.getpid()}-{threading.get_ident()}"
    try:
        with open(temporaire, "w", encoding="utf-8") as fh:
            fh.write(contenu)
        os.replace(temporaire, chemin)
    except OSError:
        try:
            os.remove(temporaire)
        except OSError:
            pass
        raise
    _signaler_ecriture(chemin, cree)


# Abonnés aux écritures (14/12/2026) : le contrôleur de l'état du serveur
# renvoie au serveur ce qui y est rangé dès qu'un fichier du profil change.
# Un abonné peut être appelé depuis un thread de travail : il ne doit rien
# faire d'autre que poster un signal Qt (thread-safe). Ses erreurs sont
# avalées : une écriture locale ne doit jamais échouer à cause de lui.
_ABONNES_ECRITURE: list = []


def abonner_ecriture(rappel) -> None:
    """`rappel(chemin, cree)` après chaque `ecrire_json` réussi ; `cree` vrai si
    le fichier n'existait pas avant (création ou re-création après une perte)."""
    if rappel not in _ABONNES_ECRITURE:
        _ABONNES_ECRITURE.append(rappel)


def desabonner_ecriture(rappel) -> None:
    if rappel in _ABONNES_ECRITURE:
        _ABONNES_ECRITURE.remove(rappel)


def _signaler_ecriture(chemin: str, cree: bool = False) -> None:
    for rappel in list(_ABONNES_ECRITURE):
        try:
            rappel(chemin, cree)
        except Exception:  # noqa: BLE001 - voir le commentaire ci-dessus
            pass


def lire_json(chemin: str) -> Any | None:
    """Lit un JSON protégé OU en clair. None si absent, corrompu ou illisible.

    Effet de bord voulu : un fichier lu en clair alors que la protection est
    disponible est immédiatement ré-écrit protégé (migration transparente). De
    même, une enveloppe DPAPI lue alors que le trousseau répond est ré-écrite
    au format trousseau (migration du 05/12/2026, sans perte : on n'écrit
    qu'APRÈS avoir déchiffré l'ancienne).
    """
    if not os.path.exists(chemin):
        return None
    try:
        with open(chemin, "r", encoding="utf-8") as fh:
            stored = json.load(fh)
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return None   # même comportement qu'avant la brique 18 : défauts

    if isinstance(stored, dict) and stored.get(_CLE_MARQUEUR) in _MECANISMES:
        donnees = _ouvrir_enveloppe(stored)
        if donnees is None:
            _mettre_de_cote(chemin)
            return None
        imbriquee = est_enveloppe(donnees)
        if imbriquee:
            donnees = _ouvrir_enveloppes_imbriquees(donnees)
            if donnees is None:
                # Mis de côté comme une enveloppe extérieure illisible : sinon le
                # module verrait « vide » et son prochain enregistrement
                # écraserait le fichier, sans trace.
                _mettre_de_cote(chemin)
                return None
        if imbriquee or (protection_disponible()
                         and stored.get(_CLE_MARQUEUR) != mecanisme_actif()):
            try:
                ecrire_json(chemin, donnees)
            except OSError:
                pass  # migration différée au prochain enregistrement
        return donnees

    # Fichier en clair (ancien format, ou déposé à la main lors d'une migration
    # de PC) : on le protège tout de suite, sans rien demander.
    if protection_disponible():
        try:
            ecrire_json(chemin, stored)
        except OSError:
            pass  # protection différée au prochain enregistrement
    return stored


def fichier_mis_de_cote(chemin: str) -> bool:
    """Vrai si `chemin` a été mis de côté (illisible) et sert donc de liste VIDE.

    Pendant la session où c'est arrivé : toujours vrai, même après qu'un
    nouveau fichier a été réécrit. Aux lancements suivants : vrai tant que le
    fichier n'a pas été recréé et qu'une copie `<nom>.illisible-…` existe.
    Sert aux magasins de clés d'hôte (relecture sécurité du 21/12/2026) : une
    liste perdue ne doit pas réapprendre en silence les clés qu'elle protégeait.
    """
    prefixe = f"{chemin}.illisible-"
    if any(r.startswith(prefixe) for r in _renommages):
        return True
    if os.path.exists(chemin):
        return False
    dossier = os.path.dirname(chemin) or "."
    base = os.path.basename(prefixe)
    try:
        return any(nom.startswith(base) for nom in os.listdir(dossier))
    except OSError:
        return False


def _ouvrir_enveloppe(enveloppe: dict) -> Any | None:
    """Déchiffre une enveloppe (trousseau ou DPAPI). None si inexploitable."""
    if enveloppe.get(_CLE_MARQUEUR) == MECANISME_TROUSSEAU:
        brut = _deproteger_trousseau(enveloppe.get("donnees") or "")
    else:
        try:
            blob = base64.b64decode(enveloppe.get("donnees") or "", validate=True)
        except (ValueError, TypeError):
            return None
        if not blob:
            return None
        brut = _deproteger(blob)
    if brut is None:
        return None
    try:
        return json.loads(brut.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


def _mettre_de_cote(chemin: str) -> None:
    """Renomme un fichier protégé illisible au lieu de l'écraser en silence."""
    cible = f"{chemin}.illisible-{datetime.now().strftime('%d-%m-%Y')}"
    index = 2
    while os.path.exists(cible):
        cible = f"{chemin}.illisible-{datetime.now().strftime('%d-%m-%Y')}-{index}"
        index += 1
    try:
        os.replace(chemin, cible)
    except OSError:
        return
    _renommages.append(cible)
    _journaliser(f"Fichier protégé illisible : mis de côté sous {os.path.basename(cible)}.")


def renommages_illisibles() -> list[str]:
    """Fichiers mis de côté depuis le lancement (copie, l'original est conservé)."""
    return list(_renommages)


def _journaliser(message: str) -> None:
    """Trace dans le journal de bord, sans imposer Qt à ce module."""
    try:
        from core.journal import journal

        journal.err(message)
    except Exception:  # noqa: BLE001 — hors application (tests, script) : silence
        pass


# ============================================================================
#                            EXPORT EN CLAIR
# ============================================================================
def fichiers_locaux(dossier: str | None = None) -> list[tuple[str, str]]:
    """Fichiers locaux présents : [(chemin absolu, chemin relatif au dossier)].

    Couvre la racine du dossier de données et les dossiers de profils
    (`profils/<id>/*.json`, brique 16), plus les deux fichiers du coffre.
    """
    racine = dossier or dossier_donnees()
    trouves: list[tuple[str, str]] = []
    for nom in FICHIERS_RACINE + FICHIERS_COFFRE:
        chemin = os.path.join(racine, nom)
        if os.path.exists(chemin):
            trouves.append((chemin, nom))
    dossier_profils = os.path.join(racine, "profils")
    if os.path.isdir(dossier_profils):
        for profil_id in sorted(os.listdir(dossier_profils)):
            sous = os.path.join(dossier_profils, profil_id)
            if not os.path.isdir(sous):
                continue
            for nom in sorted(os.listdir(sous)):
                if nom.endswith(".json"):
                    trouves.append((os.path.join(sous, nom),
                                    f"profils/{profil_id}/{nom}"))
    return trouves


def proteger_existants(dossier: str | None = None) -> list[str]:
    """Protège les fichiers locaux encore en clair. Retourne les noms traités.

    `lire_json` protège déjà ce qu'il lit, mais certains fichiers ne sont jamais
    relus par l'appli (`config.json.bak-v1`) ou seulement à la connexion
    (`known_hosts.json`) : ils resteraient lisibles indéfiniment. Un passage au
    lancement règle le cas — et couvre aussi les fichiers déposés en clair lors
    d'une migration de PC. Les enveloppes DPAPI sont aussi passées au format
    trousseau quand celui-ci répond.
    """
    if not protection_disponible():
        return []
    actif = mecanisme_actif()
    traites: list[str] = []
    for chemin, relatif in fichiers_locaux(dossier):
        if os.path.basename(chemin) in FICHIERS_COFFRE:
            continue      # déjà chiffrés par le mot de passe maître
        if _mecanisme_enveloppe(chemin) == actif:
            continue      # déjà au bon format
        if lire_json(chemin) is not None:   # la lecture protège au passage
            traites.append(relatif)
    return traites


def _mecanisme_enveloppe(chemin: str) -> str | None:
    """Mécanisme de l'enveloppe protégée du fichier, None s'il est en clair.

    Lecture partielle : le marqueur est toujours en tête d'une enveloppe.
    """
    try:
        with open(chemin, "r", encoding="utf-8") as fh:
            debut = fh.read(200)
    except OSError:
        return None
    for mecanisme in _MECANISMES:
        if f'"{_CLE_MARQUEUR}": "{mecanisme}"' in debut:
            return mecanisme
    return None


def cles_locales(chemins: list[str]) -> list[tuple[str, str]]:
    """Chemins de clés privées SSH → [(chemin absolu, chemin dans le zip)].

    Prend une liste de chemins de clés privées (les quatre champs de clé
    d'un profil, `core.profils.CHAMPS_CHEMIN_CLE`) et rend, pour chaque fichier
    RÉELLEMENT présent sur ce PC, son couple `(absolu, "cles/<nom>")`, en
    ajoutant le `.pub` voisin quand il existe.

    Ce module ne lit NI la config NI les profils : `core/config.py` importe déjà
    `core/fichiers_proteges`, l'inverse ferait un cycle d'import. C'est
    l'appelant qui rassemble les chemins (brique 66).

    Chemins vides, doublons et fichiers absents sont ignorés en silence. Deux
    clés homonymes venant de dossiers différents (`~/.ssh/id_gestionnaire` et
    `<données>/cles/id_gestionnaire`) sont désambiguïsées par un suffixe —
    jamais d'écrasement silencieux dans le zip.
    """
    vus_abs: set[str] = set()
    pris: set[str] = set()          # chemins déjà attribués DANS le zip
    resultat: list[tuple[str, str]] = []
    for brut in chemins or []:
        nu = (brut or "").strip()
        if not nu:
            continue
        prive = os.path.abspath(nu)
        if prive in vus_abs or not os.path.isfile(prive):
            continue
        vus_abs.add(prive)
        for source in (prive, prive + ".pub"):
            if not os.path.isfile(source):
                continue
            cible = _nom_unique_zip("cles/" + os.path.basename(source), pris)
            pris.add(cible)
            resultat.append((source, cible))
    return resultat


def _nom_unique_zip(voulu: str, pris: set[str]) -> str:
    """`voulu`, ou `voulu` suffixé `-2`, `-3`… s'il est déjà pris."""
    if voulu not in pris:
        return voulu
    base, ext = os.path.splitext(voulu)
    index = 2
    while f"{base}-{index}{ext}" in pris:
        index += 1
    return f"{base}-{index}{ext}"


def exporter_en_clair(
    destination_zip: str, dossier: str | None = None,
    *, cles: list[tuple[str, str]] | None = None,
    mot_de_passe: str | None = None,
) -> list[str]:
    """Écrit un zip des fichiers locaux **déchiffrés**. Retourne les noms inclus.

    Sert à migrer vers un autre PC : la protection étant liée au compte
    d'origine (clé du trousseau, ou DPAPI), les fichiers protégés n'y seraient
    pas lisibles. Les fichiers du coffre sont
    copiés tels quels — leur chiffrement par mot de passe maître voyage avec eux.
    L'arborescence `profils/` est préservée : dézipper dans le dossier de données
    du nouveau PC suffit, la re-protection est transparente au chargement suivant.

    `cles` (brique 66) : liste `[(chemin absolu, chemin dans le zip)]` produite
    par `cles_locales()`. Quand elle vaut `None` — le défaut — le zip est
    EXACTEMENT celui d'avant la brique 66 (non-régression). Fournie, les
    fichiers cités sont ajoutés tels quels (octets bruts : une clé privée n'est
    pas un JSON à déchiffrer).

    `mot_de_passe` : fourni, le zip n'est JAMAIS écrit en clair sur disque — il
    est construit en mémoire puis chiffré par `chiffrer_export` avant d'être
    écrit sous `destination_zip`. Le fichier obtenu n'est alors plus un zip
    standard (voir `dechiffrer_export`), d'où l'extension dédiée côté appelant.
    `None` — le défaut — laisse le comportement identique à avant : aucune
    régression pour les usages qui ne veulent pas du chiffrement.
    """
    inclus: list[str] = []
    tampon = io.BytesIO() if mot_de_passe else None
    cible_zip = tampon if tampon is not None else destination_zip
    with zipfile.ZipFile(cible_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for chemin, relatif in fichiers_locaux(dossier):
            if os.path.basename(chemin) in FICHIERS_COFFRE:
                zf.write(chemin, relatif)
                inclus.append(relatif)
                continue
            donnees = lire_json(chemin)
            if donnees is None:
                continue  # illisible : rien à exporter (déjà mis de côté)
            zf.writestr(relatif, json.dumps(donnees, indent=2, ensure_ascii=False))
            inclus.append(relatif)
        for source, cible in (cles or []):
            try:
                zf.write(source, cible)
            except OSError:
                continue  # disparu entre-temps : on n'échoue pas tout l'export
            inclus.append(cible)
    if tampon is not None:
        with open(destination_zip, "wb") as fh:
            fh.write(chiffrer_export(tampon.getvalue(), mot_de_passe))
    return inclus


def _cle_depuis_mot_de_passe(mot_de_passe: str, sel: bytes) -> bytes:
    """Dérive une clé Fernet (32 octets encodés base64) depuis un mot de passe."""
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=sel,
                     iterations=_EXPORT_KDF_ITERATIONS)
    return base64.urlsafe_b64encode(kdf.derive(mot_de_passe.encode("utf-8")))


def chiffrer_export(donnees: bytes, mot_de_passe: str) -> bytes:
    """Chiffre les octets d'un export (le zip déjà construit) par mot de passe.

    Format : 4 octets magiques (`GSX1`) + sel PBKDF2 (16 octets, en clair — il
    n'a rien de secret) + jeton Fernet (AES-128-CBC authentifié HMAC-SHA256).
    Un sel neuf à chaque appel, jamais mémorisé nulle part.
    """
    sel = os.urandom(_EXPORT_SEL_LONGUEUR)
    cle = _cle_depuis_mot_de_passe(mot_de_passe, sel)
    return _EXPORT_MAGIC + sel + Fernet(cle).encrypt(donnees)


def dechiffrer_export(contenu: bytes, mot_de_passe: str) -> bytes | None:
    """Inverse de `chiffrer_export`. `None` si mot de passe faux, fichier
    corrompu, ou format non reconnu (pas de distinction : ne rien révéler de
    plus à qui tâtonne un mot de passe).
    """
    entete = len(_EXPORT_MAGIC) + _EXPORT_SEL_LONGUEUR
    if len(contenu) < entete or not contenu.startswith(_EXPORT_MAGIC):
        return None
    sel = contenu[len(_EXPORT_MAGIC):entete]
    jeton = contenu[entete:]
    cle = _cle_depuis_mot_de_passe(mot_de_passe, sel)
    try:
        return Fernet(cle).decrypt(jeton)
    except InvalidToken:
        return None


def contenu_zip(zip_bytes: bytes) -> list[str] | None:
    """Noms (chemins relatifs) d'un zip déjà déchiffré. `None` s'il est corrompu."""
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            return [info.filename for info in zf.infolist() if not info.is_dir()]
    except zipfile.BadZipFile:
        return None


def importer_zip(zip_bytes: bytes, dossier: str | None = None) -> list[str]:
    """Écrit le contenu d'un zip (déjà déchiffré) dans le dossier de données.

    Pendant de `exporter_en_clair` côté import : sur le nouveau PC, plus besoin
    de dézipper à la main — l'appelant n'a plus qu'à protéger les fichiers
    écrits (`proteger_existants`) et demander un redémarrage.

    Défense « zip slip » : une entrée dont le chemin s'échapperait du dossier
    cible (chemin absolu, `..`) fait échouer l'import ENTIER avant d'écrire
    quoi que ce soit — ce fichier vient d'un mot de passe qu'on vient de
    vérifier, mais rien ne garantit qu'il n'ait pas été trafiqué depuis.
    """
    racine = os.path.abspath(dossier or dossier_donnees())
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        cibles: list[tuple[zipfile.ZipInfo, str, str]] = []
        for info in zf.infolist():
            if info.is_dir():
                continue
            cible = os.path.abspath(os.path.join(racine, info.filename))
            if os.path.commonpath([racine, cible]) != racine:
                raise ValueError(f"entrée hors du dossier de données : {info.filename!r}")
            relatif = os.path.relpath(cible, racine).replace(os.sep, "/")
            cibles.append((info, cible, relatif))
        ecrits: list[str] = []
        for info, cible, relatif in cibles:
            os.makedirs(os.path.dirname(cible), exist_ok=True)
            with zf.open(info) as source, open(cible, "wb") as dest:
                dest.write(source.read())
            ecrits.append(relatif)
    return ecrits


def nom_export_du_jour() -> str:
    """Nom de fichier proposé pour l'export chiffré (date au format JJ-MM-AAAA).

    Extension dédiée (`.gs-export`) : ce n'est plus un zip standard une fois
    passé par `chiffrer_export`, un `.zip` tromperait sur ce qu'un double-clic
    ferait (un « archive corrompue », pas une extraction).
    """
    return f"gestionnaire-export-{datetime.now().strftime('%d-%m-%Y')}.gs-export"
