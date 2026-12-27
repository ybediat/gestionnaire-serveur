"""core/coffre_recu.py — page « Coffre reçu », côté SECOND serveur (20/12/2026).

Le second serveur reçoit les versions chiffrées du coffre hors-site. Cette
page donne à celui qui l'administre un regard et un peu de contrôle sur ce
qu'on lui envoie, sans rien pouvoir lire en clair ni restaurer :
- **réception** : rest-server en marche ou non, place occupée, place libre,
  dernière version reçue ;
- **nettoyage** : dernier passage, résultat, contrôle d'intégrité, versions
  suspectes qui le suspendent ;
- **gestes** : relancer le nettoyage, écarter des versions datées dans le futur
  (un principal piraté qui voudrait pousser les vraies dehors), supprimer les
  versions d'une application qui n'est plus envoyée, couper ou
  rétablir la clé du serveur principal, mettre la réception en pause.

Tout ce que le coffre a posé ici appartient à root (dossier en 700) : chaque
commande passe par `sudo`. La lecture automatique utilise
`sudo_si_disponible` (jamais de dialogue), le bouton « Actualiser »
`preparer_sudo`.

Le dossier du coffre n'est noté qu'à un endroit sur ce serveur : la ligne de
`/etc/cron.d/gestionnaire-serveur-coffre`. On le relit là, avec la même liste
blanche de caractères qu'à l'écriture.

Ici seulement des commandes et des lectures (testées sans Qt) ; l'interface
vit dans `modules/coffre_recu.py`.
"""
from __future__ import annotations

import json
import posixpath
import re
import shlex
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from core import chemins_serveur
from core import coffre_cle as cc
from core import coffre_installation as ci
from core import coffre_restic as cr
from core import coffre_scripts as cs

DEPOT = "principal"
_SECTION = "@@@COFFRE-RECU"
# Clé coupée depuis CETTE page, gardée pour « Rétablir » (root, 600).
FICHIER_CLE_COUPEE = "cle-coupee"
# Identifiant de version accepté pour « écarter » (hexadécimal de restic).
_RE_ID_VERSION = re.compile(r"[0-9a-f]{8,64}")

# Codes du script de nettoyage (voir `cs.generer_script_nettoyage`).
CODE_NETTOYAGE_EN_COURS = 75


def build_present_cmd() -> str:
    """Page visible si le second serveur porte le nettoyage du coffre (fichier
    lisible par tous : aucun sudo)."""
    return f"[ -f {cs.FICHIER_CRON_NETTOYAGE} ]"


def valider_dossier(dossier) -> str:
    """Dossier du coffre LU sur le second serveur (ligne du cron) : le socle de
    la règle unique (core/chemins_serveur.py) suffit, la valeur a été choisie
    et contrôlée à l'installation."""
    propre = posixpath.normpath(str(dossier or "").strip())
    if not chemins_serveur.syntaxe_valide(propre):
        raise ValueError("Dossier du coffre invalide sur le second serveur.")
    return propre


# ============================================================================
#                                LECTURE
# ============================================================================
def script_lire() -> str:
    """Lecture complète en un passage (root). Rien de secret n'en sort : ni le
    mot de passe du dépôt, ni le compte de rest-server."""
    c = shlex.quote(cs.FICHIER_CRON_NETTOYAGE)
    s = _SECTION
    return "\n".join((
        f"C={c}",
        # Le dossier : chemin absolu qui précède /nettoyage.sh sur la ligne root.
        "D=$(sed -n 's#^.* root \\(/[A-Za-z0-9._/+@-]*\\)/nettoyage\\.sh .*#\\1#p' "
        '"$C" | head -n 1)',
        f'echo {s} dossier; echo "$D"',
        f"echo {s} horaire; sed -n 's#^\\([0-9][0-9]*\\) \\([0-9][0-9]*\\) .* root .*#\\2 \\1#p' "
        '"$C" | head -n 1',
        f"echo {s} recepteur; docker inspect -f '{{{{.State.Status}}}}' "
        f"{ci.NOM_CONTENEUR_REST} 2>/dev/null || echo absent",
        f"echo {s} cles; cat {shlex.quote(cc.FICHIER_AUTORISEES)} 2>/dev/null",
        '[ -n "$D" ] || exit 0',
        f'echo {s} nettoyage; cat "$D/{cs.FICHIER_ETAT_NETTOYAGE}" 2>/dev/null',
        f'echo {s} anomalies; cat "$D/{cs.FICHIER_ANOMALIES}" 2>/dev/null',
        f'echo {s} controle; cat "$D/{cs.FICHIER_CONTROLE}" 2>/dev/null',
        f'echo {s} cle-coupee; cat "$D/{FICHIER_CLE_COUPEE}" 2>/dev/null',
        # Chaque valeur est étiquetée : si `du` ne répond pas, la place libre
        # ne doit pas être prise pour la place occupée.
        f'echo {s} place; echo "occupe $(du -sb "$D/donnees" 2>/dev/null | cut -f1)"; '
        'echo "libre $(df -B1 --output=avail "$D" 2>/dev/null | tail -n 1)"',
        # Versions au dernier nettoyage (écrites par lui) : pas de restic à lancer.
        f'echo {s} versions; cat "$D/versions.json" 2>/dev/null',
        # Versions des programmes du coffre (carte « Versions du coffre »).
        *_mj().lignes_lecture_second(s),
        "true",
    ))


def _mj():
    """`core.coffre_mise_a_jour` importe ce module : import différé."""
    from core import coffre_mise_a_jour
    return coffre_mise_a_jour


def build_lire_cmd() -> str:
    return f"sudo sh -c {shlex.quote(script_lire())}"


@dataclass
class EtatRecu:
    dossier: str = ""
    horaire: tuple[int, int] | None = None
    recepteur: str = ""                       # running, exited, absent…
    cles: list[str] = field(default_factory=list)          # blobs acceptés
    nettoyage: cs.EtatNettoyage | None = None
    anomalies: list[str] = field(default_factory=list)     # phrases rédigées
    dernier_controle: int | None = None
    cle_coupee: str = ""                      # clé publique gardée, "" sinon
    octets_occupes: int | None = None
    octets_libres: int | None = None
    versions: list[cr.Version] = field(default_factory=list)
    # Versions de rest-server et du restic du nettoyage (`coffre_mise_a_jour`).
    programmes: object = None


def _sections(sortie) -> dict[str, str]:
    sections: dict[str, list[str]] = {}
    courante = None
    for ligne in cr._nettoyer_sortie(sortie).split("\n"):
        if ligne.startswith(_SECTION + " "):
            courante = ligne[len(_SECTION) + 1:].strip()
            sections[courante] = []
        elif courante is not None:
            sections[courante].append(ligne)
    return {nom: "\n".join(c).strip() for nom, c in sections.items()}


def _entier(texte) -> int | None:
    texte = str(texte or "").strip()
    return int(texte) if texte.isdigit() else None


def lire(sortie) -> EtatRecu:
    sec = _sections(sortie)
    etat = EtatRecu()
    try:
        etat.dossier = valider_dossier(sec.get("dossier", "")) if sec.get("dossier") else ""
    except ValueError:
        etat.dossier = ""
    morceaux = sec.get("horaire", "").split()
    if len(morceaux) == 2 and all(m.isdigit() for m in morceaux):
        heure, minute = int(morceaux[0]), int(morceaux[1])
        if 0 <= heure <= 23 and 0 <= minute <= 59:
            etat.horaire = (heure, minute)
    lignes_recepteur = [l for l in sec.get("recepteur", "").split("\n") if l.strip()]
    etat.recepteur = cr._cle_comparaison(lignes_recepteur[-1] if lignes_recepteur else "") or "absent"
    etat.cles = cc.blobs_autorises(sec.get("cles", ""))
    etat.nettoyage = cs.lire_etat_nettoyage(sec.get("nettoyage", ""))
    etat.anomalies = cs.lire_anomalies_nettoyage(sec.get("anomalies", ""))
    etat.dernier_controle = _entier(sec.get("controle", ""))
    blob = cc.blob_cle(sec.get("cle-coupee", ""))
    etat.cle_coupee = f"ssh-ed25519 {blob}" if blob else ""
    for ligne in sec.get("place", "").split("\n"):
        morceaux = ligne.split()
        if len(morceaux) != 2:
            continue                  # valeur absente (`du`/`df` muets) : inconnue
        if morceaux[0] == "occupe":
            etat.octets_occupes = _entier(morceaux[1])
        elif morceaux[0] == "libre":
            etat.octets_libres = _entier(morceaux[1])
    etat.versions = cr.lire_versions(sec.get("versions", ""))
    etat.programmes = _mj().lire_versions_second(sec)
    return etat


# ============================================================================
#                                PHRASES
# ============================================================================
def _date(epoch) -> str:
    try:
        return datetime.fromtimestamp(int(epoch)).strftime("%d/%m/%Y à %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return "date inconnue"


def phrase_recepteur(etat: EtatRecu) -> tuple[str, str]:
    if etat.recepteur == "running":
        return "Réception en marche : le serveur principal peut envoyer.", "reussite"
    if etat.recepteur == "absent":
        return ("Récepteur introuvable sur ce serveur : rejouez l'étape « Installer le "
                "récepteur » du parcours « Coffre hors-site »."), "probleme"
    if etat.recepteur == "restarting":
        return ("Le récepteur redémarre en boucle : les envois du serveur principal "
                "échouent. Consultez ses journaux (page Logs, conteneur "
                f"{ci.NOM_CONTENEUR_REST})."), "probleme"
    return ("Réception en pause : les envois du serveur principal échouent jusqu'à la "
            "reprise."), "probleme"


def phrase_place(etat: EtatRecu) -> str:
    morceaux = []
    if etat.octets_occupes is not None:
        morceaux.append(f"{cr.taille_lisible(etat.octets_occupes)} occupés par le coffre")
    if etat.octets_libres is not None:
        morceaux.append(f"{cr.taille_lisible(etat.octets_libres)} libres sur le disque")
    return (", ".join(morceaux) + ".") if morceaux else "Place occupée inconnue."


def phrase_derniere_version(etat: EtatRecu) -> str:
    """Dernière version connue, d'après la liste notée au dernier nettoyage."""
    futures = versions_futures(etat.versions)
    datees = [v for v in etat.versions
              if v.date is not None and v.date.tzinfo is not None and v not in futures]
    if not datees:
        return "Aucune version notée au dernier nettoyage."
    # Une fausse version datée dans le futur ne passe jamais pour la dernière reçue.
    derniere = max(datees, key=lambda v: v.date)
    return (f"{len(etat.versions)} version(s) au dernier nettoyage ; la plus récente : "
            f"{cr.formater_date(derniere.date)} ({cr.nom_affiche(derniere.element_id) or 'sans élément'}).")


def phrase_nettoyage(etat: EtatRecu) -> tuple[str, str]:
    """(phrase, niveau) du dernier nettoyage. Suspendu pour fausses versions
    alors qu'il n'en reste plus (écartées depuis la page) : ce n'est plus une
    alerte, seulement un nettoyage à relancer."""
    texte, en_echec = cs.libelle_etat_nettoyage(etat.nettoyage)
    if (etat.nettoyage is not None and etat.nettoyage.etape == "anomalies"
            and not etat.anomalies and not versions_suspectes(etat.versions)):
        return ("Nettoyage suspendu au dernier passage ; les versions suspectes ont été "
                "écartées depuis : relancez le nettoyage pour libérer leur place."), "info"
    if en_echec:
        return texte, "probleme"
    return texte, ("reussite" if etat.nettoyage else "info")


def phrase_controle(etat: EtatRecu) -> str:
    if etat.dernier_controle is None:
        return "Aucun contrôle d'intégrité réussi pour l'instant (chaque dimanche)."
    return f"Dernier contrôle d'intégrité réussi le {_date(etat.dernier_controle)}."


def phrase_cle(etat: EtatRecu) -> tuple[str, str]:
    if not etat.cles:
        if etat.cle_coupee:
            return (f"Clé coupée : plus aucun nouvel envoi n'est accepté. Clé gardée pour la "
                    f"rétablir : {cc.empreinte(etat.cle_coupee)}."), "probleme"
        return "Aucune clé acceptée : plus aucun nouvel envoi n'est accepté.", "probleme"
    empreintes = ", ".join(cc.empreinte(f"ssh-ed25519 {b}") for b in etat.cles)
    if len(etat.cles) > 1:
        return (f"{len(etat.cles)} clés acceptées ({empreintes}) : reste d'un changement "
                "de clé interrompu ? Changez la clé depuis le serveur principal."), "info"
    return f"Clé du serveur principal acceptée : {empreintes}.", "reussite"


def versions_futures(versions, maintenant: datetime | None = None) -> list[cr.Version]:
    """Versions datées de plus de `cr.TOLERANCE_FUTUR_S` dans le futur : la
    rétention par durée compte à partir de la plus récente ; une fausse
    version datée de 2030 ferait oublier toutes les vraies."""
    maintenant = maintenant or datetime.now(timezone.utc)
    if maintenant.tzinfo is None:
        maintenant = maintenant.astimezone()
    limite = maintenant + timedelta(seconds=cr.TOLERANCE_FUTUR_S)
    # Comme `cr.anomalies_versions` : une date sans fuseau n'est pas comparable.
    return [v for v in versions
            if v.date is not None and v.date.tzinfo is not None and v.date > limite]


def versions_suspectes(versions, maintenant: datetime | None = None) -> list[cr.Version]:
    """Versions à écarter : datées dans le futur, ou antidatées (arrivées après
    une version de leur série qui se dit plus récente, `cr.versions_antidatees`)."""
    suspectes = versions_futures(versions, maintenant)
    for version in cr.versions_antidatees(versions):
        if version not in suspectes:
            suspectes.append(version)
    return suspectes


# Écart toléré entre les décalages « arrivée − date annoncée » de versions
# suspectes pour y voir une horloge qui a reculé plutôt qu'une attaque.
ECART_DECALAGE_HORLOGE_S = 7200


def decalage_horloge_probable(suspectes) -> int | None:
    """Décalage commun (secondes) si les versions suspectes ressemblent à une
    horloge du principal qui a RECULÉ, sinon None.

    Contre-relecture du lot 1 (22/12/2026, M5) : une horloge qui recule fait
    passer chaque nouvel envoi pour « antidaté », et « Écarter les versions
    suspectes » faisait alors oublier les vraies dernières versions. Signe
    distinctif : toutes ont le même décalage entre leur arrivée et leur date
    annoncée (l'horloge a reculé d'autant), alors que des fausses versions
    déposées d'un coup pour chaque jour passé ont des décalages très
    différents. Une version datée dans le futur n'est jamais une horloge
    qui recule."""
    versions = list(suspectes or ())
    if not versions:
        return None
    decalages = []
    for v in versions:
        if v.date is None or v.date.tzinfo is None or v.arrivee is None:
            return None
        decalage = v.arrivee - v.date.timestamp()
        if decalage <= cr.TOLERANCE_ARRIVEE_S:
            return None
        decalages.append(decalage)
    if max(decalages) - min(decalages) > ECART_DECALAGE_HORLOGE_S:
        return None
    return int(sum(decalages) / len(decalages))


def texte_ecarter(suspectes) -> str:
    """Texte de la confirmation de « Écarter les versions suspectes » : date
    annoncée et date d'arrivée de chacune, et l'alerte « horloge » si elle
    s'applique (`decalage_horloge_probable`)."""
    lignes = []
    for v in suspectes:
        arrivee = (cr.formater_date(datetime.fromtimestamp(v.arrivee, tz=timezone.utc))
                   if v.arrivee else "arrivée inconnue")
        lignes.append(f"  annoncée le {cr.formater_date(v.date)}, arrivée le {arrivee}  "
                      f"{cr.nom_affiche(v.element_id) or '?'}  {v.court}")
    texte = ("Ces versions seront oubliées (leur place sera libérée au prochain "
             "nettoyage) :\n" + "\n".join(lignes) + "\nLes autres versions ne sont pas touchées.")
    decalage = decalage_horloge_probable(suspectes)
    if decalage is not None:
        heures = decalage / 3600
        duree = (f"environ {round(heures / 24)} jour(s)" if heures >= 36
                 else f"environ {round(heures)} heure(s)")
        texte = (
            f"⚠ ATTENTION : ces versions ont toutes le même retard ({duree}) entre leur "
            "date annoncée et leur arrivée. C'est le signe d'une HORLOGE du serveur "
            "principal qui a reculé, pas d'une attaque : ce sont alors de VRAIES "
            "sauvegardes, les plus récentes du coffre.\n"
            "Vérifiez d'abord la date du serveur principal. Si elle est fausse, "
            "remettez-la à l'heure, attendez un envoi correct, et seulement ensuite "
            "écartez ces versions.\n\n" + texte)
    return texte


# ============================================================================
#                                 GESTES
# ============================================================================
def _sudo_sh(script: str) -> str:
    return f"sudo sh -c {shlex.quote(script)}"


# Code rendu par un geste quand le nettoyage tient son verrou (même code que
# le script de nettoyage lui-même).
CODE_VERROU_PRIS = 75


def _debut_sous_verrou(d: str) -> list[str]:
    """Le geste prend le verrou du nettoyage (`nettoyage.lock`) : jamais un
    clic pendant le nettoyage de la nuit, jamais le nettoyage pendant un clic
    (il sortirait en code 75 et réessaierait la nuit suivante)."""
    return [
        "set -u",
        f"D={shlex.quote(d)}",
        'exec 9>"$D/nettoyage.lock" && flock -n 9 || exit ' + str(CODE_VERROU_PRIS),
    ]


def _restic_page(args, d: str) -> str:
    """restic du second serveur, conteneur nommé pour la page (pas celui du
    nettoyage de nuit)."""
    return cr.commande_restic_second(args, d, DEPOT, role="page")


def build_lire_versions_cmd(dossier: str) -> str:
    """Liste des versions, lue maintenant sur les fichiers du dépôt (lecture),
    avec leur date d'arrivée quand jq est là (versions antidatées)."""
    d = valider_dossier(dossier)
    snapshots = _restic_page(["--json", "snapshots"], d)
    return _sudo_sh("\n".join(_debut_sous_verrou(d) + [
        "if command -v jq >/dev/null 2>&1; then",
        "    " + cs.commande_versions_datees(snapshots, "D", DEPOT),
        "else",
        "    " + snapshots,
        "fi",
    ]))


def build_ecarter_cmd(dossier: str, ids) -> str:
    """Oublie des versions précises (datées dans le futur ou antidatées), SANS libérer la
    place : le prochain nettoyage s'en chargera. Toujours derrière
    `confirm_action` avec la liste des versions."""
    return _oublier(valider_dossier(dossier), ids)


# Suppression des versions d'une application : codes propres au script.
CODE_ENCORE_ENVOYEE = 47
CODE_LISTE_ILLISIBLE = 48
_MARQUE_LISTE = "@@@LISTE-DU-COFFRE"


def _lire_liste(d: str) -> str:
    """Dernière liste des applications envoyées, rangée au coffre par le
    serveur principal à chaque envoi."""
    return _restic_page(["dump", "--tag", f"source:{cr.ELEMENT_LISTE}", "latest",
                         cr.CHEMIN_LISTE], d)


def build_lire_applications_cmd(dossier: str) -> str:
    """Versions présentes puis liste des applications encore envoyées (lecture)."""
    d = valider_dossier(dossier)
    return _sudo_sh("\n".join(_debut_sous_verrou(d) + [
        _restic_page(["--json", "snapshots"], d) + " || exit $?",
        f"echo; echo {_MARQUE_LISTE}",
        _lire_liste(d) + f" || exit {CODE_LISTE_ILLISIBLE}",
    ]))


def lire_applications(sortie) -> tuple[list[cr.Version], set[str] | None]:
    """(versions, identifiants encore envoyés) ; None si la liste est illisible :
    on ne sait alors pas ce qui est encore envoyé, rien n'est supprimable."""
    versions, _marque, liste = cr._nettoyer_sortie(sortie).partition(_MARQUE_LISTE)
    try:
        elements = json.loads(liste)["elements"]
        envoyes = {str(e["id"]) for e in elements}
    except (ValueError, KeyError, TypeError):
        envoyes = None
    return cr.lire_versions(versions), envoyes


def applications_supprimables(versions, envoyes: set[str]) -> dict[str, list[cr.Version]]:
    """Versions par application qui n'est plus envoyée, la plus récente d'abord."""
    groupes: dict[str, list[cr.Version]] = {}
    for version in versions:
        ident = version.element_id
        if ident and ident != cr.ELEMENT_LISTE and ident not in envoyes:
            groupes.setdefault(ident, []).append(version)
    return dict(sorted(groupes.items()))


def build_supprimer_application_cmd(dossier: str, element_id: str, ids) -> str:
    """Oublie TOUTES les versions données d'une application retirée du coffre
    (page « Coffre reçu », `confirm_action` puis nom à saisir). La liste des
    applications envoyées est relue sous le verrou, juste avant : encore
    envoyée (47) ou invérifiable (48), rien n'est oublié. Jamais de politique
    de rétention ni de `--prune` : des identifiants, un par un."""
    d = valider_dossier(dossier)
    if not cr._RE_IDENTIFIANT.fullmatch(element_id or "") or element_id == cr.ELEMENT_LISTE:
        raise ValueError("Application invalide.")
    return _oublier(d, ids, [
        f"L=$( {_lire_liste(d)} ) || exit {CODE_LISTE_ILLISIBLE}",
        "command -v jq >/dev/null 2>&1 && printf '%s' \"$L\" | "
        "jq -e '.elements | type == \"array\"' >/dev/null 2>&1 "
        f"|| exit {CODE_LISTE_ILLISIBLE}",
        f"printf '%s' \"$L\" | jq -e --arg id {element_id} "
        "'all(.elements[]; .id != $id)' >/dev/null 2>&1 "
        f"|| exit {CODE_ENCORE_ENVOYEE}",
    ])


def _oublier(d: str, ids, gardes=()) -> str:
    """`forget` d'identifiants précis sous le verrou du nettoyage, `gardes`
    rejouées juste avant, puis liste des versions réécrite."""
    propres = []
    for ident in ids:
        ident = str(ident or "").strip().lower()
        if not _RE_ID_VERSION.fullmatch(ident):
            raise ValueError("Identifiant de version invalide.")
        propres.append(ident)
    if not propres:
        raise ValueError("Aucune version à écarter.")
    snapshots = _restic_page(["--json", "snapshots"], d)
    datees = cs.commande_versions_datees(snapshots, "D", DEPOT)
    return _sudo_sh("\n".join(_debut_sous_verrou(d) + list(gardes) + [
        _restic_page(["forget", *propres], d) + " || exit $?",
        # La liste et les anomalies lues par la page viennent du dernier
        # nettoyage : on les réécrit tout de suite (mêmes commandes que le
        # nettoyage, étapes 1 et 2, dates d'arrivée comprises), sinon les
        # versions écartées y restent et l'alerte revient aussitôt. Un échec
        # ici n'annule pas l'oubli : code 0.
        "if command -v jq >/dev/null 2>&1 && "
        f'{{ {datees}; }} > "$D/versions.json.tmp" 2>/dev/null; then',
        '    mv -f "$D/versions.json.tmp" "$D/versions.json"',
        f"    FILTRE={shlex.quote(cs.FILTRE_ANOMALIES_JQ)}",
        '    if A=$(jq -r --argjson maintenant "$(date +%s)" '
        f"--argjson seuil {cr.SEUIL_VERSIONS_PAR_JOUR} "
        f"--argjson tolerance {cr.TOLERANCE_FUTUR_S} "
        '"$FILTRE" "$D/versions.json" 2>/dev/null); then',
        f"        printf '%s\\n' \"$A\" | sed '/^$/d' > \"$D/{cs.FICHIER_ANOMALIES}\"",
        "    fi",
        "else",
        '    rm -f -- "$D/versions.json.tmp"',
        "fi",
        "exit 0",
    ]))


def message_geste_versions(code: int, sortie="") -> str:
    """Message d'échec d'un geste sur les versions."""
    if code == CODE_ENCORE_ENVOYEE:
        return ("cette application est encore envoyée au coffre. Retirez-la d'abord sur le "
                "serveur principal, puis faites-y un envoi.")
    if code == CODE_LISTE_ILLISIBLE:
        return ("la liste des applications encore envoyées n'a pas pu être lue : impossible "
                "de vérifier que celle-ci ne l'est plus. Faites un envoi depuis le serveur "
                "principal, puis réessayez.")
    if code == CODE_VERROU_PRIS:
        return ("le nettoyage tourne en ce moment sur ce serveur ; réessayez quand il "
                "sera terminé.")
    return cr.expliquer_code(code, sortie)[0]


def build_relancer_nettoyage_cmd(dossier: str) -> str:
    """Le script de nettoyage lui-même, avec son journal (mêmes gardes : un
    seul à la fois, suspendu s'il reste des versions suspectes)."""
    d = valider_dossier(dossier)
    script = posixpath.join(d, cs.SCRIPT_NETTOYAGE)
    journal = posixpath.join(d, cs.JOURNAL_NETTOYAGE)
    return _sudo_sh(f"{shlex.quote(script)} >> {shlex.quote(journal)} 2>&1")


def message_nettoyage(code: int) -> tuple[str, str]:
    if code == 0:
        return "Nettoyage terminé.", "reussite"
    if code == cs.CODE_ANOMALIES:
        return "Nettoyage suspendu : des versions suspectes restent dans le coffre.", "probleme"
    if code == CODE_NETTOYAGE_EN_COURS:
        return "Un nettoyage était déjà en cours : celui-ci n'a pas été lancé.", "info"
    if code == -1:
        # Délai de l'appli dépassé ou connexion perdue : le script, lui, continue
        # sur le serveur (sa sortie va dans son journal, pas dans la connexion).
        return ("Pas de réponse avant la fin du délai : le nettoyage continue sans doute "
                "sur le serveur. Son résultat s'affichera à la prochaine lecture."), "info"
    return "Le nettoyage a échoué (voir son état ci-dessous).", "probleme"


def build_couper_cmd(dossier: str) -> str:
    """Plus aucune clé acceptée. La clé en place est gardée dans le dossier du
    coffre pour « Rétablir » (jamais écrasée par un fichier vide)."""
    d = valider_dossier(dossier)
    f = shlex.quote(cc.FICHIER_AUTORISEES)
    garde = shlex.quote(posixpath.join(d, FICHIER_CLE_COUPEE))
    return _sudo_sh(
        "set -e\n"
        f"if [ -s {f} ]; then cp {f} {garde}.tmp && chmod 600 {garde}.tmp && mv -f {garde}.tmp {garde}; fi\n"
        f": > {f}"
    )


def build_retablir_cmd(dossier: str) -> str:
    """Remet la clé gardée par « Couper », SEULEMENT si aucune clé n'est
    acceptée entre-temps (un changement de clé depuis le principal l'emporte
    toujours sur une vieille clé gardée)."""
    d = valider_dossier(dossier)
    f = shlex.quote(cc.FICHIER_AUTORISEES)
    garde = shlex.quote(posixpath.join(d, FICHIER_CLE_COUPEE))
    u = cr.UTILISATEUR_TUNNEL
    return _sudo_sh(
        "set -e\n"
        f"[ -s {garde} ] || {{ echo 'Aucune clé gardée.' >&2; exit 3; }}\n"
        f"if [ -s {f} ]; then echo 'Une clé est déjà acceptée.' >&2; exit 4; fi\n"
        f"install -m 600 -o {u} -g {u} {garde} {f}.tmp\n"
        f"mv -f {f}.tmp {f}\n"
        f"rm -f -- {garde}"
    )


def message_retablir(code: int) -> tuple[str, str]:
    if code == 0:
        return "Clé rétablie : les envois du serveur principal passent de nouveau.", "reussite"
    if code == 3:
        return "Aucune clé gardée à rétablir : changez la clé depuis le serveur principal.", "probleme"
    if code == 4:
        return ("Une clé est déjà acceptée (changée depuis le serveur principal ?) : "
                "rien n'a été remplacé."), "info"
    return "La clé n'a pas pu être rétablie.", "probleme"


def build_pause_cmd() -> str:
    return f"sudo docker stop {ci.NOM_CONTENEUR_REST}"


def build_reprise_cmd() -> str:
    return f"sudo docker start {ci.NOM_CONTENEUR_REST}"
