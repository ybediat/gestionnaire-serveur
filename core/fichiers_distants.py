"""core/fichiers_distants.py — client de fichiers FTP / FTPS / SFTP (brique 78), sans Qt.

Un **explorateur** pour un espace de fichiers distant qui N'EST PAS le serveur
géré par l'appli (typiquement un hébergement mutualisé OVH) : se connecter,
parcourir, envoyer, télécharger, créer un dossier, supprimer.

Trois protocoles derrière une même interface (`ClientDistant`) :

  * `sftp`  — paramiko (déjà là), sur SSH. Clé d'hôte vérifiée par le même
              magasin TOFU que la connexion principale (`known_hosts.json`).
  * `ftps`  — FTP sur TLS explicite (`ftplib.FTP_TLS`), certificat VÉRIFIÉ sauf
              si la connexion le désactive explicitement.
  * `ftp`   — FTP en clair, pour les cas où le serveur n'offre rien d'autre.
              L'interface le signale : le mot de passe circule en clair.

Règles de conception (voir `briques/78-client-fichiers.md`) :

  * **Une connexion par transfert.** `ftplib` n'est pas réentrant et un transfert
    annulé laisse la connexion de contrôle dans un état incertain : navigation et
    transferts n'ont donc jamais la même connexion.
  * **Écriture atomique.** Téléchargement → `<fichier>.part` puis renommage local ;
    envoi → `<fichier>.part` distant puis renommage distant. Jamais de fichier à
    moitié écrit sous son vrai nom.
  * **Pas de suppression récursive.** Un dossier ne se supprime que vide : la
    même règle que `rm -r` ailleurs dans l'appli — le périmètre d'une suppression
    récursive n'est pas borné à ce que l'utilisateur a vu.
  * **Aucun secret ici.** Le mot de passe arrive en paramètre de `connecter` et
    n'est jamais mémorisé par ce module ni écrit dans une exception.
"""
from __future__ import annotations

import os
import posixpath
import stat as stat_mod
import re
import ssl
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

PROTOCOLES = ("sftp", "ftps", "ftp")
PORTS_PAR_DEFAUT = {"sftp": 22, "ftps": 21, "ftp": 21}
LIBELLES_PROTOCOLE = {
    "sftp": "SFTP (SSH) — chiffré",
    "ftps": "FTPS (FTP sur TLS) — chiffré",
    "ftp": "FTP — EN CLAIR, déconseillé",
}

Progression = Callable[[int, int], None]   # (octets faits, total ou 0 si inconnu)
Annulation = Callable[[], bool]            # True = l'utilisateur a demandé l'arrêt

_TAILLE_BLOC = 32 * 1024


class ErreurFichiers(Exception):
    """Échec lisible par l'utilisateur (le message est affiché tel quel)."""


class CleSftpInconnue(ErreurFichiers):
    """Serveur SFTP jamais vu (ou liste des clés perdue) : son empreinte doit
    être confirmée AVANT d'envoyer le mot de passe (contre-relecture sécurité
    du 21/12/2026 : le client SFTP retenait la première clé en silence)."""

    def __init__(self, hostname: str, type_cle: str, blob: str, empreinte: str,
                 perdu: bool = False):
        super().__init__(
            f"Clé du serveur {hostname} inconnue ({empreinte}) : à confirmer avant "
            "de se connecter."
        )
        self.hostname = hostname
        self.type_cle = type_cle
        self.blob = blob
        self.empreinte = empreinte
        self.perdu = perdu


class TransfertAnnule(Exception):
    """L'utilisateur a interrompu le transfert."""


# ============================================================================
#                       CONNEXIONS ENREGISTRÉES (donnée)
# ============================================================================
@dataclass
class Connexion:
    """Une connexion enregistrée. JAMAIS de mot de passe ici (voir le coffre)."""

    id: str
    nom: str
    protocole: str = "sftp"
    hote: str = ""
    port: int = 22
    utilisateur: str = ""
    dossier_initial: str = "/"
    verifier_certificat: bool = True     # FTPS seulement

    def vers_dict(self) -> dict:
        return {
            "id": self.id, "nom": self.nom, "protocole": self.protocole,
            "hote": self.hote, "port": self.port, "utilisateur": self.utilisateur,
            "dossier_initial": self.dossier_initial,
            "verifier_certificat": self.verifier_certificat,
        }

    @staticmethod
    def depuis_dict(brut: object) -> "Connexion | None":
        """Reconstruit une connexion ; `None` si l'entrée est inexploitable."""
        if not isinstance(brut, dict):
            return None
        protocole = brut.get("protocole")
        if protocole not in PROTOCOLES:
            protocole = "sftp"
        try:
            port = int(brut.get("port", PORTS_PAR_DEFAUT[protocole]))
        except (TypeError, ValueError):
            port = PORTS_PAR_DEFAUT[protocole]
        ident = str(brut.get("id") or "")
        if not ident:
            return None
        return Connexion(
            id=ident,
            nom=str(brut.get("nom") or ""),
            protocole=protocole,
            hote=str(brut.get("hote") or ""),
            port=port,
            utilisateur=str(brut.get("utilisateur") or ""),
            dossier_initial=str(brut.get("dossier_initial") or "/"),
            verifier_certificat=bool(brut.get("verifier_certificat", True)),
        )


def nouvel_id() -> str:
    return uuid.uuid4().hex[:8]


def cle_secret(connexion_id: str) -> str:
    """Clé du mot de passe dans le coffre : transversale (`global:`), commune à tous les serveurs."""
    return f"global:fichiers_mdp:{connexion_id}"


def valider_connexion(c: Connexion, autres: list[Connexion] | None = None) -> list[str]:
    """Liste de problèmes lisibles ; vide = la connexion est enregistrable."""
    problemes: list[str] = []
    nom = c.nom.strip()
    if not nom:
        problemes.append("Donne un nom à cette connexion.")
    elif any(a.id != c.id and a.nom.strip().casefold() == nom.casefold()
             for a in (autres or [])):
        problemes.append("Une autre connexion porte déjà ce nom.")
    if c.protocole not in PROTOCOLES:
        problemes.append("Protocole inconnu.")
    hote = c.hote.strip()
    if not hote:
        problemes.append("L'adresse du serveur est vide.")
    elif re.search(r"\s|/|@", hote):
        problemes.append("L'adresse du serveur ne doit contenir ni espace, ni « / », ni « @ » "
                         "(juste le nom, par exemple ftp.cluster000.hosting.ovh.net).")
    if not 1 <= int(c.port) <= 65535:
        problemes.append("Le port doit être compris entre 1 et 65535.")
    if not c.utilisateur.strip():
        problemes.append("L'identifiant est vide.")
    return problemes


# ============================================================================
#                          CHEMINS DISTANTS (purs)
# ============================================================================
def normaliser(chemin: str) -> str:
    """Chemin absolu normalisé, séparateur « / » (le distant est toujours POSIX)."""
    chemin = (chemin or "/").replace("\\", "/")
    if not chemin.startswith("/"):
        chemin = "/" + chemin
    return posixpath.normpath(chemin) if chemin != "/" else "/"


def joindre(dossier: str, nom: str) -> str:
    return normaliser(posixpath.join(normaliser(dossier), nom))


def parent(chemin: str) -> str:
    return normaliser(posixpath.dirname(normaliser(chemin)))


def fil_ariane(chemin: str) -> list[tuple[str, str]]:
    """[(libellé, chemin complet)] de la racine jusqu'au dossier courant."""
    chemin = normaliser(chemin)
    morceaux = [("/", "/")]
    courant = ""
    for partie in [p for p in chemin.split("/") if p]:
        courant += "/" + partie
        morceaux.append((partie, courant))
    return morceaux


def nom_valide(nom: str) -> str:
    """"" si le nom convient comme nom d'UN fichier/dossier, sinon la raison."""
    nom = (nom or "").strip()
    if not nom:
        return "Le nom est vide."
    if nom in (".", ".."):
        return "Ce nom est réservé."
    if "/" in nom or "\\" in nom:
        return "Le nom ne doit pas contenir de « / » ni de « \\ »."
    if any(ord(c) < 32 for c in nom):
        return "Le nom contient un caractère invisible."
    return ""


# ============================================================================
#                          ENTRÉES DE LISTING (pures)
# ============================================================================
@dataclass(frozen=True)
class Entree:
    nom: str
    dossier: bool
    taille: int | None = None      # None = inconnue (dossier, ou serveur muet)
    modifie: str = ""              # JJ/MM/AAAA HH:MM quand on sait le calculer
    # Propriétaire et droits (`rwxr-xr-x`), seulement si le serveur les donne
    # (SFTP toujours, FTP selon le serveur) : "" sinon, la colonne reste masquée.
    proprietaire: str = ""
    droits: str = ""


def trier(entrees: list[Entree]) -> list[Entree]:
    """Dossiers d'abord, puis ordre alphabétique insensible à la casse."""
    return sorted(entrees, key=lambda e: (not e.dossier, e.nom.casefold()))


def formater_taille(octets: int | None) -> str:
    if octets is None:
        return ""
    valeur = float(octets)
    for unite in ("o", "Ko", "Mo", "Go", "To"):
        if valeur < 1024 or unite == "To":
            if unite == "o":
                return f"{int(valeur)} o"
            return f"{valeur:.1f} {unite}".replace(".", ",")
        valeur /= 1024
    return ""  # pragma: no cover


def _date_mlsd(valeur: str) -> str:
    """`YYYYMMDDHHMMSS[.sss]` (UTC, RFC 3659) → `JJ/MM/AAAA HH:MM`, sinon ""."""
    try:
        return datetime.strptime(valeur[:14], "%Y%m%d%H%M%S").strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return ""


def parser_mlsd(lignes) -> list[Entree]:
    """Entrées depuis `(nom, faits)` rendus par `ftplib.FTP.mlsd`.

    `cdir` et `pdir` (« . » et « .. ») sont ignorés ; un lien symbolique est
    traité comme un fichier (on ne sait pas toujours ce qu'il vise).
    """
    sortie: list[Entree] = []
    for nom, faits in lignes:
        genre = (faits.get("type") or "").lower()
        if genre in ("cdir", "pdir") or nom in (".", ".."):
            continue
        try:
            taille = int(faits["size"]) if "size" in faits and genre != "dir" else None
        except ValueError:
            taille = None
        droits = ""
        if faits.get("unix.mode"):
            try:
                droits = stat_mod.filemode(int(faits["unix.mode"], 8) | stat_mod.S_IFREG)[1:]
            except ValueError:
                droits = ""
        sortie.append(Entree(
            nom, genre == "dir", taille, _date_mlsd(faits.get("modify", "")),
            proprietaire=str(faits.get("unix.owner") or faits.get("unix.uid") or ""),
            droits=droits,
        ))
    return sortie


_LIGNE_UNIX = re.compile(
    r"^(?P<genre>[\-dlsbcp])(?P<droits>[rwxsStT\-]{9})[+@.]?\s+\d+\s+(?P<proprio>\S+)\s+\S+\s+"
    r"(?P<taille>\d+)\s+(?P<date>\w{3}\s+\d{1,2}\s+(?:\d{4}|\d{1,2}:\d{2}))\s+(?P<nom>.+)$"
)


def parser_liste_unix(lignes) -> list[Entree]:
    """Repli quand le serveur ne connaît pas MLSD : sortie `LIST` de style Unix.

    Les lignes qu'on ne reconnaît pas (total, formats exotiques) sont ignorées
    plutôt que d'inventer une entrée. La date reste telle que le serveur la donne.
    """
    sortie: list[Entree] = []
    for ligne in lignes:
        trouve = _LIGNE_UNIX.match(ligne.rstrip("\r\n"))
        if not trouve:
            continue
        nom = trouve["nom"]
        if trouve["genre"] == "l" and " -> " in nom:
            nom = nom.split(" -> ", 1)[0]
        if nom in (".", ".."):
            continue
        est_dossier = trouve["genre"] == "d"
        sortie.append(Entree(nom, est_dossier,
                             None if est_dossier else int(trouve["taille"]),
                             trouve["date"],
                             proprietaire=trouve["proprio"],
                             droits=trouve["droits"]))
    return sortie


# ============================================================================
#                              INTERFACE COMMUNE
# ============================================================================
class ClientDistant:
    """Contrat commun aux trois protocoles. Tous les chemins sont absolus (POSIX)."""

    def connecter(self, mot_de_passe: str) -> None:
        raise NotImplementedError

    def fermer(self) -> None:
        raise NotImplementedError

    def dossier_courant(self) -> str:
        raise NotImplementedError

    def lister(self, chemin: str) -> list[Entree]:
        raise NotImplementedError

    def telecharger(self, distant: str, local: str, progression: Progression,
                    annule: Annulation) -> None:
        raise NotImplementedError

    def envoyer(self, local: str, distant: str, progression: Progression,
                annule: Annulation, remplacer: bool = False) -> None:
        raise NotImplementedError

    def creer_dossier(self, chemin: str) -> None:
        raise NotImplementedError

    def supprimer_fichier(self, chemin: str) -> None:
        raise NotImplementedError

    def supprimer_dossier_vide(self, chemin: str) -> None:
        """Refuse un dossier non vide (pas de suppression récursive)."""
        raise NotImplementedError


def _temporaire_local(local: str) -> str:
    return local + ".part"


def _nettoyer_local(chemin: str) -> None:
    try:
        os.remove(chemin)
    except OSError:
        pass


# ============================================================================
#                                    FTP / FTPS
# ============================================================================
class ClientFtp(ClientDistant):
    """FTP ou FTPS explicite (`ftplib`), mode passif, noms de fichiers en UTF-8."""

    def __init__(self, connexion: Connexion, timeout: float = 20.0):
        self._c = connexion
        self._timeout = timeout
        self._ftp = None

    def connecter(self, mot_de_passe: str) -> None:
        import ftplib

        c = self._c
        try:
            if c.protocole == "ftps":
                contexte = ssl.create_default_context()
                if not c.verifier_certificat:
                    contexte.check_hostname = False
                    contexte.verify_mode = ssl.CERT_NONE
                ftp = ftplib.FTP_TLS(context=contexte, timeout=self._timeout, encoding="utf-8")
            else:
                ftp = ftplib.FTP(timeout=self._timeout, encoding="utf-8")
            ftp.connect(c.hote, int(c.port))
            ftp.login(c.utilisateur, mot_de_passe)
            if c.protocole == "ftps":
                ftp.prot_p()           # chiffre aussi le canal de données
            ftp.set_pasv(True)
        except ssl.SSLCertVerificationError as exc:
            raise ErreurFichiers(
                "Le certificat du serveur n'est pas reconnu "
                f"({exc.verify_message}). Si c'est bien ton serveur (cas fréquent "
                "sur un hébergement mutualisé dont le certificat porte un autre nom), "
                "décoche « Vérifier le certificat » dans la connexion."
            ) from None
        except ftplib.error_perm as exc:
            raise ErreurFichiers(f"Connexion refusée par le serveur : {_message(exc)}") from None
        except (OSError, EOFError, ftplib.Error) as exc:
            raise ErreurFichiers(f"Impossible de joindre le serveur : {_message(exc)}") from None
        self._ftp = ftp

    def fermer(self) -> None:
        ftp, self._ftp = self._ftp, None
        if ftp is None:
            return
        try:
            ftp.quit()
        except Exception:  # noqa: BLE001 — une connexion déjà morte ne doit rien casser
            try:
                ftp.close()
            except Exception:  # noqa: BLE001
                pass

    def _ftp_ou_erreur(self):
        if self._ftp is None:
            raise ErreurFichiers("Pas de connexion au serveur de fichiers.")
        return self._ftp

    def _appel(self, fonction, *args, **kw):
        """Exécute un appel ftplib en traduisant ses erreurs en `ErreurFichiers`."""
        import ftplib

        try:
            return fonction(*args, **kw)
        except ftplib.error_perm as exc:
            raise ErreurFichiers(_message(exc)) from None
        except (OSError, EOFError, ftplib.Error) as exc:
            raise ErreurFichiers(f"Échec de l'opération : {_message(exc)}") from None

    def dossier_courant(self) -> str:
        return normaliser(self._appel(self._ftp_ou_erreur().pwd))

    def lister(self, chemin: str) -> list[Entree]:
        import ftplib

        ftp = self._ftp_ou_erreur()
        chemin = normaliser(chemin)
        try:
            entrees = parser_mlsd(list(ftp.mlsd(chemin, facts=["type", "size", "modify"])))
        except (ftplib.error_perm, ftplib.error_reply):
            # MLSD absent (502/500) : on retombe sur LIST. Un vrai refus d'accès
            # (550) ressortira de LIST aussi, avec son message.
            lignes: list[str] = []
            self._appel(ftp.retrlines, f"LIST {chemin}", lignes.append)
            entrees = parser_liste_unix(lignes)
        except (OSError, EOFError, ftplib.Error) as exc:
            raise ErreurFichiers(f"Échec de l'opération : {_message(exc)}") from None
        return trier(entrees)

    def telecharger(self, distant, local, progression, annule):
        ftp = self._ftp_ou_erreur()
        temporaire = _temporaire_local(local)
        try:
            total = ftp.size(distant) or 0
        except Exception:  # noqa: BLE001 — SIZE est facultatif
            total = 0
        fait = 0
        try:
            with open(temporaire, "wb") as sortie:
                def bloc(donnees: bytes):
                    nonlocal fait
                    if annule():
                        raise TransfertAnnule()
                    sortie.write(donnees)
                    fait += len(donnees)
                    progression(fait, total)

                self._appel(ftp.retrbinary, f"RETR {distant}", bloc, _TAILLE_BLOC)
            os.replace(temporaire, local)
        except BaseException:
            _nettoyer_local(temporaire)
            raise

    def envoyer(self, local, distant, progression, annule, remplacer=False):
        ftp = self._ftp_ou_erreur()
        total = os.path.getsize(local)
        temporaire = distant + ".part"
        fait = 0
        try:
            with open(local, "rb") as source:
                def bloc(donnees: bytes):
                    nonlocal fait
                    if annule():
                        raise TransfertAnnule()
                    fait += len(donnees)
                    progression(fait, total)

                self._appel(ftp.storbinary, f"STOR {temporaire}", source, _TAILLE_BLOC, bloc)
            if remplacer:
                try:
                    ftp.delete(distant)
                except Exception:  # noqa: BLE001 — il n'existait peut-être pas
                    pass
            self._appel(ftp.rename, temporaire, distant)
        except BaseException:
            try:
                ftp.delete(temporaire)
            except Exception:  # noqa: BLE001
                pass
            raise

    def creer_dossier(self, chemin):
        self._appel(self._ftp_ou_erreur().mkd, normaliser(chemin))

    def supprimer_fichier(self, chemin):
        self._appel(self._ftp_ou_erreur().delete, normaliser(chemin))

    def supprimer_dossier_vide(self, chemin):
        chemin = normaliser(chemin)
        if self.lister(chemin):
            raise ErreurFichiers("Ce dossier n'est pas vide : videz-le d'abord "
                                 "(l'appli ne supprime pas de dossier en bloc).")
        self._appel(self._ftp_ou_erreur().rmd, chemin)


def _message(exc: Exception) -> str:
    """Texte d'erreur sans jamais y laisser traîner d'identifiants."""
    texte = str(exc).strip() or exc.__class__.__name__
    return texte.splitlines()[0][:300]


# ============================================================================
#                                      SFTP
# ============================================================================
class ClientSftp(ClientDistant):
    """SFTP par paramiko. La clé d'hôte passe par le magasin TOFU de `core.ssh`."""

    def __init__(self, connexion: Connexion, timeout: float = 20.0, magasin=None,
                 cle_approuvee: tuple[str, str] | None = None):
        self._c = connexion
        self._timeout = timeout
        self._magasin = magasin
        # (type, blob) que l'utilisateur vient de confirmer (voir CleSftpInconnue).
        self._cle_approuvee = cle_approuvee
        self._transport = None
        self._sftp = None

    def connecter(self, mot_de_passe: str) -> None:
        import socket

        import paramiko

        from core.ssh import CleHoteChangee, CleHoteInconnue, _KnownHostsStore

        c = self._c
        magasin = self._magasin or _KnownHostsStore()
        transport = None
        try:
            sock = socket.create_connection((c.hote, int(c.port)), timeout=self._timeout)
            transport = paramiko.Transport(sock)
            transport.banner_timeout = self._timeout
            transport.start_client(timeout=self._timeout)
            index = f"{c.hote}:{int(c.port)}"
            cle = transport.get_remote_server_key()
            if (self._cle_approuvee is not None
                    and self._cle_approuvee == (cle.get_name(), cle.get_base64())
                    and magasin.connue(index) is None):
                magasin.ajouter(index, cle.get_name(), cle.get_base64())
            # Jamais de clé inconnue retenue sans confirmation : le mot de passe
            # ne part qu'ensuite.
            magasin.verify_or_add(index, cle, accepter_inconnue=False)
            transport.auth_password(c.utilisateur, mot_de_passe)
            sftp = paramiko.SFTPClient.from_transport(transport)
            sftp.get_channel().settimeout(self._timeout)
        except CleHoteInconnue as exc:
            _fermer_transport(transport)
            raise CleSftpInconnue(exc.hostname, exc.type_cle, exc.blob, exc.empreinte,
                                  exc.perdu) from None
        except CleHoteChangee as exc:
            _fermer_transport(transport)
            raise ErreurFichiers(
                f"{exc} Si tu viens de réinstaller ce serveur, supprime son entrée "
                "dans known_hosts.json (dossier de données de l'appli) puis réessayez."
            ) from None
        except paramiko.AuthenticationException:
            _fermer_transport(transport)
            raise ErreurFichiers("Identifiant ou mot de passe refusé par le serveur.") from None
        except (OSError, EOFError, paramiko.SSHException) as exc:
            _fermer_transport(transport)
            raise ErreurFichiers(f"Impossible de joindre le serveur : {_message(exc)}") from None
        self._transport, self._sftp = transport, sftp

    def fermer(self) -> None:
        sftp, transport = self._sftp, self._transport
        self._sftp = self._transport = None
        for objet in (sftp, transport):
            if objet is not None:
                try:
                    objet.close()
                except Exception:  # noqa: BLE001
                    pass

    def _s(self):
        if self._sftp is None:
            raise ErreurFichiers("Pas de connexion au serveur de fichiers.")
        return self._sftp

    def _appel(self, fonction, *args, **kw):
        try:
            return fonction(*args, **kw)
        except FileNotFoundError:
            raise ErreurFichiers("Introuvable sur le serveur.") from None
        except PermissionError:
            raise ErreurFichiers("Accès refusé par le serveur.") from None
        except (OSError, EOFError) as exc:
            raise ErreurFichiers(f"Échec de l'opération : {_message(exc)}") from None

    def dossier_courant(self) -> str:
        return normaliser(self._appel(self._s().normalize, "."))

    def lister(self, chemin: str) -> list[Entree]:
        import stat as stat_mod

        attrs = self._appel(self._s().listdir_attr, normaliser(chemin))
        sortie = []
        for a in attrs:
            est_dossier = stat_mod.S_ISDIR(a.st_mode or 0)
            modifie = ""
            if a.st_mtime:
                modifie = datetime.fromtimestamp(a.st_mtime).strftime("%d/%m/%Y %H:%M")
            # SFTP ne donne que l'identifiant numérique du propriétaire.
            proprio = "" if a.st_uid is None else str(a.st_uid)
            droits = stat_mod.filemode(a.st_mode)[1:] if a.st_mode else ""
            sortie.append(Entree(a.filename, est_dossier,
                                 None if est_dossier else a.st_size, modifie,
                                 proprietaire=proprio, droits=droits))
        return trier(sortie)

    def telecharger(self, distant, local, progression, annule):
        sftp = self._s()
        temporaire = _temporaire_local(local)

        def rappel(fait: int, total: int):
            if annule():
                raise TransfertAnnule()
            progression(fait, total)

        try:
            self._appel(sftp.get, distant, temporaire, rappel)
            os.replace(temporaire, local)
        except BaseException:
            _nettoyer_local(temporaire)
            raise

    def envoyer(self, local, distant, progression, annule, remplacer=False):
        sftp = self._s()
        temporaire = distant + ".part"

        def rappel(fait: int, total: int):
            if annule():
                raise TransfertAnnule()
            progression(fait, total)

        try:
            self._appel(sftp.put, local, temporaire, rappel, False)
            if remplacer:
                try:
                    sftp.posix_rename(temporaire, distant)   # atomique, écrase
                    return
                except IOError:
                    pass                                      # serveur sans l'extension
                try:
                    sftp.remove(distant)
                except IOError:
                    pass
            self._appel(sftp.rename, temporaire, distant)
        except BaseException:
            try:
                sftp.remove(temporaire)
            except Exception:  # noqa: BLE001
                pass
            raise

    def creer_dossier(self, chemin):
        self._appel(self._s().mkdir, normaliser(chemin))

    def supprimer_fichier(self, chemin):
        self._appel(self._s().remove, normaliser(chemin))

    def supprimer_dossier_vide(self, chemin):
        chemin = normaliser(chemin)
        if self._appel(self._s().listdir, chemin):
            raise ErreurFichiers("Ce dossier n'est pas vide : videz-le d'abord "
                                 "(l'appli ne supprime pas de dossier en bloc).")
        self._appel(self._s().rmdir, chemin)


def _fermer_transport(transport) -> None:
    if transport is not None:
        try:
            transport.close()
        except Exception:  # noqa: BLE001
            pass


# ============================================================================
#                            CLIENT FACTICE (--fake, tests)
# ============================================================================
class ClientFactice(ClientDistant):
    """Espace de fichiers en mémoire : un `dict` chemin → contenu (`None` = dossier).

    Sert au mode `--fake` et aux tests, qui exercent ainsi la navigation, les
    transferts réels (fichiers locaux) et l'annulation sans réseau. Le mot de
    passe « refuse » est rejeté, pour tester le chemin d'échec de connexion.
    """

    def __init__(self, connexion: Connexion | None = None, arbre: dict | None = None):
        if connexion is not None and arbre is None:
            # Même état pour toutes les connexions factices d'un même compte : un
            # transfert ouvre sa propre connexion (comme en vrai) et doit voir
            # ce que la navigation a déjà fait.
            self._arbre = _ARBRES_PARTAGES.setdefault(connexion.id, _arbre_demo())
        else:
            self._arbre = _arbre_demo() if arbre is None else {
                "/": None, **{normaliser(c): v for c, v in arbre.items()}}
        self._ouvert = False

    def connecter(self, mot_de_passe: str) -> None:
        if mot_de_passe == "refuse":
            raise ErreurFichiers("Identifiant ou mot de passe refusé par le serveur.")
        self._ouvert = True

    def fermer(self) -> None:
        self._ouvert = False

    def _verifier(self):
        if not self._ouvert:
            raise ErreurFichiers("Pas de connexion au serveur de fichiers.")

    def dossier_courant(self) -> str:
        self._verifier()
        return "/"

    def _enfants(self, chemin: str) -> list[str]:
        racine = normaliser(chemin)
        prefixe = "/" if racine == "/" else racine + "/"
        return [c for c in self._arbre
                if c != racine and c.startswith(prefixe) and "/" not in c[len(prefixe):]]

    def lister(self, chemin: str) -> list[Entree]:
        self._verifier()
        chemin = normaliser(chemin)
        if chemin not in self._arbre or self._arbre[chemin] is not None:
            raise ErreurFichiers("Introuvable sur le serveur.")
        return trier([
            Entree(posixpath.basename(c), self._arbre[c] is None,
                   None if self._arbre[c] is None else len(self._arbre[c]),
                   "01/10/2026 10:00")
            for c in self._enfants(chemin)
        ])

    def telecharger(self, distant, local, progression, annule):
        self._verifier()
        contenu = self._arbre.get(normaliser(distant))
        if contenu is None:
            raise ErreurFichiers("Introuvable sur le serveur.")
        temporaire = _temporaire_local(local)
        try:
            with open(temporaire, "wb") as sortie:
                for debut in range(0, max(len(contenu), 1), _TAILLE_BLOC):
                    if annule():
                        raise TransfertAnnule()
                    sortie.write(contenu[debut:debut + _TAILLE_BLOC])
                    progression(min(debut + _TAILLE_BLOC, len(contenu)), len(contenu))
            os.replace(temporaire, local)
        except BaseException:
            _nettoyer_local(temporaire)
            raise

    def envoyer(self, local, distant, progression, annule, remplacer=False):
        self._verifier()
        distant = normaliser(distant)
        if parent(distant) not in self._arbre:
            raise ErreurFichiers("Le dossier de destination n'existe pas.")
        if distant in self._arbre and not remplacer:
            raise ErreurFichiers("Ce fichier existe déjà sur le serveur.")
        morceaux = []
        total = os.path.getsize(local)
        with open(local, "rb") as source:
            while True:
                if annule():
                    raise TransfertAnnule()
                bloc = source.read(_TAILLE_BLOC)
                if not bloc:
                    break
                morceaux.append(bloc)
                progression(sum(len(m) for m in morceaux), total)
        self._arbre[distant] = b"".join(morceaux)

    def creer_dossier(self, chemin):
        self._verifier()
        chemin = normaliser(chemin)
        if chemin in self._arbre:
            raise ErreurFichiers("Un élément de ce nom existe déjà.")
        if parent(chemin) not in self._arbre:
            raise ErreurFichiers("Le dossier parent n'existe pas.")
        self._arbre[chemin] = None

    def supprimer_fichier(self, chemin):
        self._verifier()
        chemin = normaliser(chemin)
        if self._arbre.get(chemin, None) is None:
            raise ErreurFichiers("Introuvable sur le serveur.")
        del self._arbre[chemin]

    def supprimer_dossier_vide(self, chemin):
        self._verifier()
        chemin = normaliser(chemin)
        if chemin == "/" or chemin not in self._arbre or self._arbre[chemin] is not None:
            raise ErreurFichiers("Introuvable sur le serveur.")
        if self._enfants(chemin):
            raise ErreurFichiers("Ce dossier n'est pas vide : videz-le d'abord "
                                 "(l'appli ne supprime pas de dossier en bloc).")
        del self._arbre[chemin]


_ARBRES_PARTAGES: dict[str, dict] = {}


def _arbre_demo() -> dict[str, bytes | None]:
    return {"/": None, **{normaliser(c): v for c, v in _ARBRE_DEMO.items()}}


_ARBRE_DEMO: dict[str, bytes | None] = {
    "/www": None,
    "/www/index.html": b"<h1>Bonjour</h1>\n",
    "/www/style.css": b"body { margin: 0; }\n",
    "/www/images": None,
    "/www/images/logo.txt": b"(logo)\n",
    "/logs": None,
    "/logs/acces.log": b"127.0.0.1 - - GET /\n" * 200,
    "/lisez-moi.txt": b"Espace de demonstration.\n",
}


# ============================================================================
#                                   FABRIQUE
# ============================================================================
def ouvrir_client(connexion: Connexion, factice: bool = False,
                  cle_approuvee: tuple[str, str] | None = None) -> ClientDistant:
    """Client NON connecté pour cette connexion (l'appelant appelle `connecter`)."""
    if factice:
        return ClientFactice(connexion)
    if connexion.protocole == "sftp":
        return ClientSftp(connexion, cle_approuvee=cle_approuvee)
    return ClientFtp(connexion)
