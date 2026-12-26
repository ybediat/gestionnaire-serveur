"""core/deverrouillage.py — connexion transitoire vers le dropbear de l'initramfs (brique 44).

Rôle unique : ouvrir une connexion **jetable** vers le dropbear-initramfs
(brique 45, jumelle serveur), lancer `cryptroot-unlock`, lui livrer la
passphrase LUKS, constater le résultat, refermer. `deverrouiller(passphrase)
-> (ok, message, connexion_etablie)` est tout le contrat public — le 3e
booléen distingue un échec AVANT même d'avoir pu parler à `cryptroot-unlock`
(port fermé, hôte injoignable, clé refusée par dropbear — la passphrase n'y
est pour rien) d'un échec APRÈS (passphrase refusée, délai dépassé — là,
resaisir a un sens). Constaté par Yannis le 19/08/2026 : sans cette
distinction, `ui.redemarrage_controleur` reproposait indéfiniment la saisie
même quand la connexion elle-même échouait (« Authentication failed » en
boucle) — une passphrase ne peut structurellement rien résoudre à un échec
d'authentification SSH vers dropbear.

DISTINCT de `SshService` (core/ssh.py), par contrat FERME de la brique — ses
connexions persistantes, son pool de threads, son journal automatique par
commande n'ont rien à voir avec un aller-retour unique et minimal :

  * pas de connexion qui reste ouverte : `deverrouiller()` connecte, agit,
    referme, TOUJOURS (même en cas d'échec) ;
  * une clé d'hôte SÉPARÉE (`_MagasinClesDeverrouillage`, fichier dédié
    `known_hosts_unlock.json`) : le dropbear de l'initramfs présente sa PROPRE
    clé d'hôte, différente de celle du serveur une fois démarré. Réutiliser le
    magasin TOFU normal (`core.ssh._KnownHostsStore`, indexé par nom d'hôte
    seul) ferait échouer la connexion normale suivante (« la clé a changé »)
    — contrat ferme de la brique : ne JAMAIS toucher à l'entrée normale ;
  * authentification PAR CLÉ uniquement : dropbear-initramfs n'a ni PAM ni
    `passwd`, un mot de passe n'y a aucun sens (brique 45, décision n°2).

Discipline « passphrase sur stdin », reprise telle quelle de la brique 10
(`cryptsetup --key-file=-`) : la connexion s'ouvre SANS pty, comme le mode
`input_data` de `stream()` (brique 22) — avec un pty, le terminal réafficherait
la passphrase avant que `cryptroot-unlock` n'ait pu couper l'écho lui-même.
Ni la passphrase ni la sortie brute du serveur ne sont jamais journalisées ou
renvoyées à l'appelant : seule la LONGUEUR de la passphrase l'est (même
principe que `StreamHandle.send`), et le message retourné est toujours un
diagnostic générique — jamais un extrait de ce que le serveur a répondu.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import socket
import time
from dataclasses import dataclass

import paramiko

from core.cles_hote import index_hote, magasin_normalise
from core.cles_ssh import CleLocaleInutilisable, charger_cle_privee
from core.fichiers_proteges import dossier_donnees, ecrire_json, fichier_mis_de_cote, lire_json
from core.journal import journal
from core.redemarrage import build_cryptroot_unlock_cmd

# Fichier DÉDIÉ, distinct de known_hosts.json (core.ssh._KnownHostsStore) —
# voir la docstring du module : contrat ferme, jamais partagé ni écrasé.
_MAGASIN_PATH = os.path.join(dossier_donnees(), "known_hosts_unlock.json")

_TIMEOUT_CONNEXION = 15          # secondes — établissement de la connexion transitoire
_TIMEOUT_DEVERROUILLAGE = 30     # secondes — attente de la réponse après envoi de la passphrase

# Marqueurs (VO + qq indices FR) d'un refus de passphrase par
# cryptsetup/askpass, cherchés dans la sortie SEULEMENT pour choisir entre
# deux messages génériques — jamais reproduits dans le message retourné (voir
# docstring du module).
_ECHEC_RE = re.compile(
    r"no key available|not a valid passphrase|invalid|incorrect|failed|"
    r"refus[ée]e?|erreur",
    re.IGNORECASE,
)


# ============================================================================
#                      CIBLE DE CONNEXION (pur, testable)
# ============================================================================
@dataclass(frozen=True)
class CibleDeverrouillage:
    """Point d'entrée de la connexion transitoire — construit depuis la config."""

    host: str
    port: int
    user: str
    key_path: str


def cible_depuis_config(config, host_normal: str | None = None) -> CibleDeverrouillage:
    """Construit la cible de déverrouillage à partir du profil actif.

    `dropbear_host` vide → même hôte que la connexion normale (`host`), le cas
    courant d'un seul serveur physique. `dropbear_user` vide → repli sur
    « root » par précaution (l'initramfs n'a de toute façon qu'un compte).
    """
    dropbear_host = (config.get("dropbear_host") or "").strip()
    host = dropbear_host or host_normal or (config.get("host") or "")
    port = int(config.get("dropbear_port") or 0)
    user = (config.get("dropbear_user") or "").strip() or "root"
    key_path = config.get("dropbear_key_path") or ""
    return CibleDeverrouillage(host=host, port=port, user=user, key_path=key_path)


def normaliser_dropbear_host(saisie: str, host_normal: str) -> str:
    """Nettoie la saisie de l'écran Santé avant `config.set("dropbear_host", …)`.

    Identique au host normal (à l'espace près) → chaîne vide, pour retomber
    sur le repli de `cible_depuis_config` plutôt que de dupliquer la même
    valeur à deux endroits du profil.
    """
    valeur = (saisie or "").strip()
    if valeur == (host_normal or "").strip():
        return ""
    return valeur


def deverrouillage_configure(config) -> bool:
    """Le déverrouillage distant a-t-il de quoi être TENTÉ depuis ce PC ?

    Ne dit rien de l'état RÉEL du serveur (`core.redemarrage.parse_dropbear_pret`
    lit ça côté serveur) : seulement si le profil a un port et une clé — sans
    quoi la connexion transitoire ne peut même pas être essayée. Sert à
    l'orchestration (et à la carte Santé) pour savoir si la case « dropbear »
    a un sens sur ce profil ; un profil non chiffré garde ces clés à 0/vide et
    l'orchestration ne cherche alors jamais à déverrouiller.
    """
    cible = cible_depuis_config(config)
    return cible.port > 0 and bool(cible.key_path)


# ============================================================================
#              MAGASIN DE CLÉ D'HÔTE — DÉDIÉ, INDEXÉ (hôte, port)
# ============================================================================
class _MagasinClesDeverrouillage:
    """TOFU des clés d'hôte du dropbear-initramfs — indexé par « hôte:port ».

    Même logique que `core.ssh._KnownHostsStore` (première rencontre → accepte
    et mémorise ; clé différente ensuite → refuse), mais dans un fichier à
    part et une clé d'index qui inclut le PORT : deux détails qui garantissent
    de ne jamais toucher à l'entrée `known_hosts.json` du serveur normal, même
    quand `dropbear_host` vaut le même hôte (cas courant, cf. le module).
    """

    def __init__(self, path: str = _MAGASIN_PATH):
        self._path = path

    def _load(self) -> dict:
        return magasin_normalise(lire_json(self._path))

    def _save(self, data: dict) -> None:
        try:
            ecrire_json(self._path, data)
        except OSError:
            pass  # défaut de persistance non bloquant, comme le magasin normal

    def verify_or_add(self, host: str, port: int, key, accepter_inconnue: bool = True,
                      approuvee: tuple[str, str] | None = None) -> None:
        """Valide la clé. Lève SSHException si elle n'est pas celle attendue.

        `accepter_inconnue=False` (la vraie connexion de déverrouillage, depuis
        la contre-relecture du 21/12/2026) : sans entrée, `CleDeverrouillageInconnue`
        est levée AVANT toute authentification, pour que l'utilisateur confirme
        l'empreinte ; `approuvee` = (type, blob) qu'il vient de confirmer.

        Une entrée ÉPINGLÉE (`"cles"`, lues sur le serveur par la connexion
        normale, voir `epingler`) n'accepte que ses clés. Sans entrée, la
        première clé rencontrée est retenue (TOFU) — sauf si le fichier vient
        d'être perdu (`magasin_perdu`) : on refuse alors toute clé inconnue,
        puisque c'est justement la protection qui a disparu (relecture
        sécurité du 21/12/2026)."""
        index = index_hote(host, port)
        keytype = key.get_name()
        fingerprint = key.get_base64()
        data = self._load()
        entry = data.get(index)
        if entry is None:
            if approuvee is not None and approuvee == (keytype, fingerprint):
                # Clé confirmée à l'instant par l'utilisateur (empreinte montrée).
                data[index] = {"type": keytype, "key": fingerprint}
                self._save(data)
                return
            if not accepter_inconnue:
                raise CleDeverrouillageInconnue(
                    index, keytype, fingerprint, _empreinte_sha256(fingerprint),
                    magasin_perdu(self._path),
                )
            if magasin_perdu(self._path):
                raise paramiko.SSHException(
                    "La liste des clés connues du déverrouillage distant a été perdue "
                    f"(fichier illisible) : la clé présentée par {index} ne peut pas "
                    "être vérifiée, la passphrase n'est pas envoyée. Reconnectez-vous "
                    "normalement au serveur une fois démarré (Tableau de bord → "
                    "Supervision) pour relire la clé de dropbear, ou déverrouillez sur place."
                )
            data[index] = {"type": keytype, "key": fingerprint}
            self._save(data)
            return
        attendues = entry.get("cles")
        if isinstance(attendues, list):
            if any(isinstance(c, dict) and c.get("type") == keytype
                   and c.get("key") == fingerprint for c in attendues):
                return
        elif entry.get("type") == keytype and entry.get("key") == fingerprint:
            return
        raise CleDeverrouillageRefusee(
            f"La clé d'hôte du déverrouillage distant ({index}) n'est pas celle "
            "attendue. Connexion refusée par précaution (risque d'usurpation) : "
            "la passphrase n'a pas été envoyée. Si dropbear a été réinstallé, "
            "reconnectez-vous normalement au serveur (Tableau de bord → "
            "Supervision) : sa nouvelle clé sera relue et retenue."
        )

    def epingler(self, host: str, port: int, cles: list[tuple[str, str]]) -> bool:
        """Retient les clés d'hôte de dropbear LUES SUR LE SERVEUR par la
        connexion SSH normale (déjà vérifiée). Remplace l'entrée existante.
        Rend True si quelque chose a changé."""
        if not host or int(port) <= 0 or not cles:
            return False
        index = index_hote(host, port)
        entree = {"cles": [{"type": t, "key": b} for t, b in cles]}
        data = self._load()
        if data.get(index) == entree:
            return False
        data[index] = entree
        try:
            ecrire_json(self._path, data)
        except OSError:
            return False
        return True


class CleDeverrouillageRefusee(paramiko.SSHException):
    """La clé d'hôte de dropbear n'est pas celle retenue par ce PC."""


class CleDeverrouillageInconnue(paramiko.SSHException):
    """Le dropbear présente une clé que ce PC n'a jamais vue ni épinglée.

    Contre-relecture sécurité du 21/12/2026 : avant, la première clé venue
    était retenue en silence (PC neuf, détection jamais faite faute de sudo,
    appli rouverte pendant que le serveur attend sa passphrase). Levée dans la
    politique de clé d'hôte, donc AVANT l'authentification : la passphrase du
    disque n'est pas partie. `perdu` : la liste des clés connues a été perdue.
    """

    def __init__(self, index: str, type_cle: str, blob: str, empreinte: str,
                 perdu: bool = False):
        super().__init__(
            f"Clé du déverrouillage distant de {index} inconnue ({empreinte}) : "
            "elle doit être confirmée avant d'envoyer la passphrase."
        )
        self.index = index
        self.type_cle = type_cle
        self.blob = blob
        self.empreinte = empreinte
        self.perdu = perdu


def _empreinte_sha256(blob: str) -> str:
    """Empreinte au format d'OpenSSH (`SHA256:…`) d'une clé en base64."""
    try:
        octets = base64.b64decode(blob)
    except (ValueError, TypeError):
        return ""
    return "SHA256:" + base64.b64encode(hashlib.sha256(octets).digest()).decode("ascii").rstrip("=")


def magasin_perdu(chemin: str) -> bool:
    """Le fichier de clés d'hôte `chemin` a-t-il été mis de côté (illisible)
    pendant cette session ? Voir `core.fichiers_proteges.fichier_mis_de_cote`."""
    return fichier_mis_de_cote(chemin)


def epingler_cles_hote(hotes, port: int, cles: list[tuple[str, str]],
                       magasin: "_MagasinClesDeverrouillage | None" = None) -> bool:
    """Épingle les clés de dropbear pour chacun des hôtes donnés (hôte du
    profil, hôte réellement connecté…). Rend True si une entrée a changé."""
    magasin = magasin or _MagasinClesDeverrouillage()
    change = False
    for hote in dict.fromkeys(h for h in hotes if h):
        change = magasin.epingler(hote, port, cles) or change
    return change


def cle_hote_connue(hotes, port: int,
                    magasin: "_MagasinClesDeverrouillage | None" = None) -> bool:
    """Ce PC connaît-il déjà la clé d'HÔTE du dropbear pour l'un de ces hôtes ?

    Lecture seule du magasin dédié (index « hôte:port »). Sert à la
    vérification d'avant redémarrage (24/12/2026) : sans entrée, l'appli
    devra faire confirmer l'empreinte présentée au démarrage avant d'envoyer
    la passphrase — mieux vaut le savoir avant d'appuyer sur « Redémarrer ».
    """
    if int(port or 0) <= 0:
        return False
    data = (magasin or _MagasinClesDeverrouillage())._load()
    return any(isinstance(data.get(index_hote(h, port)), dict)
               for h in dict.fromkeys(h for h in (hotes or []) if h))


class _PolitiqueDeverrouillage(paramiko.MissingHostKeyPolicy):
    """Confie la décision au magasin dédié, pour CETTE cible (hôte, port)."""

    def __init__(self, magasin: _MagasinClesDeverrouillage, port: int,
                 approuvee: tuple[str, str] | None = None):
        self._magasin = magasin
        self._port = port
        self._approuvee = approuvee

    def missing_host_key(self, client, hostname, key):
        # Jamais de clé inconnue acceptée sans que l'utilisateur ait vu son
        # empreinte (contre-relecture sécurité du 21/12/2026).
        self._magasin.verify_or_add(hostname, self._port, key,
                                    accepter_inconnue=False, approuvee=self._approuvee)


# ============================================================================
#                          SERVICE RÉEL (paramiko)
# ============================================================================
# Pourquoi la connexion à dropbear n'a pas abouti (`Deverrouillage.refus`).
REFUS_RESEAU = "reseau"            # injoignable pour l'instant : réessayer a un sens
REFUS_CLE_PC = "cle_pc"            # dropbear refuse la clé SSH de ce PC
REFUS_CLE_LOCALE = "cle_locale"    # fichier de clé absent ou illisible sur ce PC
REFUS_CLE_HOTE = "cle_hote"        # la clé du serveur n'est pas celle retenue


class Deverrouillage:
    """Connexion transitoire vers le dropbear de l'initramfs. Voir le module."""

    def __init__(self, cible: CibleDeverrouillage,
                magasin: _MagasinClesDeverrouillage | None = None,
                phrase_cle: str = "",
                cle_approuvee: tuple[str, str] | None = None):
        self._cible = cible
        self._magasin = magasin or _MagasinClesDeverrouillage()
        # Phrase de passe de la clé SSH du PC si elle est protégée (le parcours
        # dépose dans l'initramfs la même clé que la connexion normale).
        self._phrase_cle = phrase_cle
        self._cle_approuvee = cle_approuvee
        # Renseignée si le dropbear a présenté une clé inconnue : l'appelant
        # montre l'empreinte et relance avec `cle_approuvee`.
        self.cle_inconnue: CleDeverrouillageInconnue | None = None
        self.refus = ""     # une des constantes REFUS_*, "" sinon

    def verifier_acces(self) -> tuple[bool, str]:
        """Se connecte à dropbear puis referme, sans rien lancer ni envoyer.

        Fait AVANT de demander la passphrase du disque (25/12/2026) : une clé
        refusée ou périmée se dit tout de suite, au lieu d'apparaître après
        une saisie qui ne pouvait rien résoudre."""
        client, message = self._connecter()
        if client is None:
            return False, message
        client.close()
        return True, ""

    def deverrouiller(self, passphrase: str) -> tuple[bool, str, bool]:
        """Envoie la passphrase à `cryptroot-unlock`. Retourne (ok, message,
        connexion_etablie) — voir la docstring du module pour ce 3e booléen.

        SANS pty (voir docstring du module) : la passphrase part sur stdin
        puis l'écriture est close, exactement comme `cryptsetup --key-file=-`
        (brique 10) et le mode `input_data` de `stream()` (brique 22). Le
        message retourné ne reprend JAMAIS le texte brut reçu du serveur —
        seulement un diagnostic générique, choisi par un motif interne jamais
        exposé — par précaution symétrique (rien ne prouve qu'un askpass mal
        embarqué ne recopierait jamais son entrée dans un message d'erreur).
        """
        client, message = self._connecter()
        if client is None:
            return False, message, False
        try:
            ok, message = self._echanger(client, passphrase)
            return ok, message, True
        finally:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass

    def _connecter(self) -> tuple[paramiko.SSHClient | None, str]:
        """Ouvre la connexion transitoire : (client, "") ou (None, message).

        En cas d'échec, `refus` ou `cle_inconnue` dit pourquoi."""
        cible = self._cible
        self.refus = ""
        self.cle_inconnue = None
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(
            _PolitiqueDeverrouillage(self._magasin, cible.port, self._cle_approuvee)
        )
        journal.info(f"Connexion de déverrouillage vers {cible.host}:{cible.port}…")
        try:
            pkey = (charger_cle_privee(cible.key_path, self._phrase_cle)
                    if cible.key_path else None)
            client.connect(
                hostname=cible.host,
                port=cible.port,
                username=cible.user,
                pkey=pkey,
                timeout=_TIMEOUT_CONNEXION,
                banner_timeout=_TIMEOUT_CONNEXION,
                auth_timeout=_TIMEOUT_CONNEXION,
                allow_agent=False,
                look_for_keys=False,
            )
        except CleDeverrouillageInconnue as exc:
            self.cle_inconnue = exc
            journal.info(f"↳ clé du déverrouillage distant inconnue ({exc.empreinte}) : confirmation demandée")
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
            return None, "Clé du déverrouillage distant à confirmer."
        except Exception as exc:  # noqa: BLE001 — connexion transitoire, jamais bloquante
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
            self.refus, message = self._expliquer_echec(exc)
            journal.err(f"↳ connexion de déverrouillage impossible : {message}")
            return None, message
        return client, ""

    def _expliquer_echec(self, exc: Exception) -> tuple[str, str]:
        """(REFUS_*, message en français) pour un échec de connexion."""
        cible = self._cible
        ou = f"{cible.host}:{cible.port}"
        if isinstance(exc, CleLocaleInutilisable):
            return REFUS_CLE_LOCALE, str(exc)
        if isinstance(exc, CleDeverrouillageRefusee):
            return REFUS_CLE_HOTE, str(exc)
        if isinstance(exc, paramiko.AuthenticationException):
            nom = os.path.basename(cible.key_path) or "aucune"
            return REFUS_CLE_PC, (
                f"Le déverrouillage distant ({ou}) répond, mais refuse la clé SSH de "
                f"ce PC ({nom}) : la passphrase du disque n'a pas été envoyée."
            )
        return REFUS_RESEAU, f"Connexion au déverrouillage distant ({ou}) impossible : {exc}"

    def _echanger(self, client: paramiko.SSHClient, passphrase: str) -> tuple[bool, str]:
        cmd = build_cryptroot_unlock_cmd()
        journal.cmd(f"$ {cmd}  (déverrouillage distant)")
        try:
            transport = client.get_transport()
            channel = transport.open_session(timeout=_TIMEOUT_CONNEXION)
            channel.exec_command(cmd)
            # PAS de "\n" final : `cryptroot-unlock` transmet l'entrée standard
            # telle quelle à `cryptsetup --key-file=-`, qui la prend en clé au
            # sens strict — un octet de fin de ligne en trop devient alors
            # PARTIE de la passphrase comparée (piège documenté : les guides de
            # déverrouillage distant recommandent `echo -n`/`printf '%s'` pour
            # cette raison). C'est `shutdown_write()` (EOF) qui termine la
            # lecture, pas un `\n` — même convention que `preparer_sudo`
            # (ui/helpers.py) pour `entree_programme`, qui n'en ajoute pas non
            # plus après la passphrase LUKS de la brique 10. Constaté par
            # Yannis le 20/08/2026 : passphrase refusée à chaque tentative via
            # dropbear malgré une saisie manuelle réussie au même mot de passe.
            payload = passphrase.encode("utf-8")
            channel.sendall(payload)
            channel.shutdown_write()
        except Exception as exc:  # noqa: BLE001
            journal.err(f"↳ envoi de la passphrase impossible : {exc}")
            return False, f"Envoi de la passphrase impossible : {exc}"

        journal.info(f"↳ passphrase envoyée ({len(passphrase)} caractères)")

        channel.settimeout(0.5)
        # Accumulé en mémoire locale SEULEMENT pour y chercher un motif
        # d'échec connu (`_ECHEC_RE`) ci-dessous — jamais journalisé, jamais
        # renvoyé à l'appelant (voir docstring du module et de la méthode).
        texte_recu = ""
        debut = time.monotonic()
        try:
            while time.monotonic() - debut < _TIMEOUT_DEVERROUILLAGE:
                recu = False
                try:
                    if channel.recv_ready():
                        texte_recu += channel.recv(4096).decode("utf-8", errors="replace")
                        recu = True
                except socket.timeout:
                    pass
                try:
                    while channel.recv_stderr_ready():
                        texte_recu += channel.recv_stderr(4096).decode("utf-8", errors="replace")
                        recu = True
                except socket.timeout:
                    pass
                if channel.exit_status_ready() and not channel.recv_ready() \
                        and not channel.recv_stderr_ready():
                    break
                if not recu:
                    time.sleep(0.1)
        except Exception as exc:  # noqa: BLE001
            journal.err(f"↳ déverrouillage interrompu : {exc}")
            return False, f"Déverrouillage interrompu : {exc}"

        if not channel.exit_status_ready():
            journal.err("↳ déverrouillage distant : délai dépassé")
            return False, "Délai dépassé sans réponse claire du serveur. Réessayez."

        code = channel.recv_exit_status()
        if code == 0:
            journal.ok("↳ déverrouillage distant réussi")
            return True, "Disque déverrouillé : le démarrage reprend."

        journal.err(f"↳ déverrouillage distant refusé (code {code})")
        # `texte_recu` sert SEULEMENT à choisir entre les deux messages
        # génériques ci-dessous, jamais à composer le message retourné.
        if _ECHEC_RE.search(texte_recu):
            return False, "Passphrase refusée par le serveur. Réessayez."
        return False, f"Le déverrouillage a échoué (code {code}). Réessaie."


# ============================================================================
#                          SERVICE FACTICE (mode --fake)
# ============================================================================
class FakeDeverrouillage:
    """Succès immédiat, sans réseau (mode --fake).

    Le mode simulation ne rejoue pas un vrai cycle initramfs : réseau réel,
    seconde connexion paramiko et clé d'hôte ne sont pas simulables
    utilement (même raisonnement que l'interactivité de la brique 23, qui
    renonce elle aussi en partie au fake — voir §Fixtures de la brique 44).
    La valeur du fake ici s'arrête à « l'orchestration sait appeler ce point
    d'entrée et exploiter son résultat », pas à un aller-retour simulé.
    """

    def __init__(self, cible: CibleDeverrouillage | None = None, *_args, **_kwargs):
        self._cible = cible
        self.cle_inconnue = None
        self.refus = ""

    def verifier_acces(self) -> tuple[bool, str]:
        return True, ""

    def deverrouiller(self, passphrase: str) -> tuple[bool, str, bool]:
        journal.info(f"↳ passphrase envoyée ({len(passphrase)} caractères) [simulation]")
        journal.ok("↳ déverrouillage distant réussi [simulation]")
        return True, "Disque déverrouillé (simulation).", True


def make_deverrouillage(fake: bool, cible: CibleDeverrouillage, phrase_cle: str = "",
                        cle_approuvee: tuple[str, str] | None = None):
    """Fabrique le service adéquat, symétrique de `core.ssh.make_ssh_service`."""
    if fake:
        return FakeDeverrouillage(cible)
    return Deverrouillage(cible, phrase_cle=phrase_cle, cle_approuvee=cle_approuvee)
