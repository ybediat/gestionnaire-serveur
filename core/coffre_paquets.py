"""core/coffre_paquets.py — versions du coffre déjà rapatriées (sans Qt).

« Rapatrier cette version » range un `.gsbackup` dans `<destination>/coffre-rapatrie/`
(avant le 21/12/2026 : un dossier de fichiers séparés, toujours géré ici)
et rien ne l'efface tout seul (un ménage automatique pourrait tomber pendant
une restauration). Ce module les liste avec leur taille et en supprime UN, sur
un geste confirmé. Le coffre n'est pas touché (mais sa durée de conservation a pu
y effacer l'original) ; une copie importée, dans `<destination>/<source>/`, n'est
pas concernée.

Pas de `rm -r` (interdit dans le projet) : seuls partent les fichiers que le
rapatriement écrit (noms exacts : identifiant et date du dossier), directement
dans ce dossier ; il est refusé s'il contient quoi que ce soit d'autre.
"""
from __future__ import annotations

import posixpath
import re
import shlex
from dataclasses import dataclass

from core import backup_manifest
from core import coffre_restic as cr
from core import coffre_rapatriement as rap
from core import paquet_app

CODE_CONTENU_INATTENDU = 22
CODE_PAQUET_ABSENT = 23

_PARTIEL = ".rapatrie-part"
# Le fichier d'une version ; avant, le dossier d'un paquet (sans date pour ceux
# d'avant le 20/12/2026) ; ou le
# dossier de travail caché d'un rapatriement coupé.
_RE_NOM = re.compile(
    r"coffre-[a-z0-9-]+_\d{8}-\d{6}\.gsbackup|coffre-[a-z0-9-]+(?:_\d{8}-\d{6})?|\.coffre-[a-z0-9-]+(?:_\d{8}-\d{6})?\.rapatrie-part")
# Date d'un paquet, pour `find -name` (dossiers d'avant, sans date dans leur nom).
_MOTIF_DATE = "[0-9]" * 8 + "-" + "[0-9]" * 6


@dataclass(frozen=True)
class PaquetRapatrie:
    nom: str           # nom du fichier, ou du dossier (ancien format)
    octets: int
    manifeste: str     # nom du fichier ou du manifeste, "" si incomplet

    @property
    def libelle(self) -> str:
        if self.manifeste and not self.nom.startswith("."):
            return rap.libelle_paquet(self.manifeste)
        trouve = re.fullmatch(r"\.?coffre-([a-z0-9-]+?)(?:_(\d{8}-\d{6}))?(?:\.rapatrie-part)?", self.nom)
        if not trouve:
            return self.nom
        date = rap.date_horodatage(trouve.group(2) or "")
        return (trouve.group(1) + (f" — {date}" if date else "")
                + " (incomplet, inutilisable)")

    @property
    def ts(self) -> str:
        trouve = re.search(r"_(\d{8}-\d{6})", self.manifeste or self.nom)
        return trouve.group(1) if trouve else ""


def _support(destination_dir) -> str:
    destination = posixpath.normpath(str(destination_dir or ""))
    if not rap._RE_DESTINATION.fullmatch(destination) or destination == "/":
        raise ValueError("Le dossier de sauvegarde de ce serveur n'est pas utilisable.")
    return rap.dossier_support(destination)


def build_lister_cmd(destination_dir) -> str:
    """Une ligne `<Kio> TAB <nom> TAB <manifeste>` par version rapatriée.
    Un `.gsbackup` n'apparaît qu'une fois complet : il se nomme deux fois.
    Dossier pas encore créé : liste vide, code 0."""
    support = shlex.quote(_support(destination_dir))
    script = (
        f"[ -e {support} ] || exit 0\n"
        f"cd {support} || exit 1\n"
        f"for d in coffre-* .coffre-*{_PARTIEL}; do\n"
        '    [ -L "$d" ] && continue\n'
        f'    case "$d" in *{backup_manifest.SUFFIXE_PAQUET})\n'
        '        [ -f "$d" ] && printf "%s\\t%s\\t%s\\n" "$(du -k "./$d" | cut -f 1)" "$d" "$d"\n'
        '        continue;; esac\n'
        '    [ -d "$d" ] || continue\n'
        '    T=$(du -sk "./$d" 2>/dev/null | cut -f 1)\n'
        f'    M=$(find "./$d" -maxdepth 1 -type f -name "*{paquet_app.SUFFIXE_MANIFESTE}" 2>/dev/null | head -n 1)\n'
        '    printf "%s\\t%s\\t%s\\n" "${T:-0}" "$d" "${M##*/}"\n'
        "done"
    )
    return f"sh -c {shlex.quote(script)}"


def lire_liste(sortie) -> list[PaquetRapatrie]:
    """Paquets lus, du plus récent au plus ancien ; lignes étrangères ignorées."""
    paquets = []
    for ligne in cr._nettoyer_sortie(sortie).split("\n"):
        morceaux = ligne.split("\t")
        if len(morceaux) == 2:
            # Sans manifeste, la ligne finit par une tabulation, retirée par le
            # nettoyage quand elle est la dernière de la sortie.
            morceaux.append("")
        if len(morceaux) != 3 or not morceaux[0].strip().isdigit():
            continue
        if not _RE_NOM.fullmatch(morceaux[1]):
            continue
        paquets.append(PaquetRapatrie(morceaux[1], int(morceaux[0]) * 1024, morceaux[2].strip()))
    return sorted(paquets, key=lambda p: p.ts, reverse=True)


def _filtre_fichiers(nom: str) -> str:
    """Expression `find` : les seuls fichiers qu'un rapatriement écrit dans ce
    dossier (`generer_script_rapatriement`). Sans date dans le nom du dossier
    (ancien rangement), toute date est admise ici."""
    ident, _, ts = nom.removeprefix(".").removesuffix(_PARTIEL).partition("_")
    ts = ts or _MOTIF_DATE
    empreintes = paquet_app.nom_empreintes(ident, ts)
    noms = [
        f"{ident}_{ts}.tar.gz", f"all_{ts}.sql.gz", f"maria-all_{ts}.sql.gz",
        paquet_app.nom_stack_archive(ident, ts), paquet_app.nom_manifeste(ident, ts),
        empreintes, f".{empreintes}.part", backup_manifest.nom_paquet(ident, ts),
    ]
    return "-type f \\( " + " -o ".join(f"-name {shlex.quote(n)}" for n in noms) + " \\)"


def build_supprimer_cmd(destination_dir, nom: str) -> str:
    """Supprime UNE version rapatriée, sous le verrou du coffre (75 si un
    envoi ou un rapatriement tourne). Le dossier est d'abord caché par un
    renommage : coupée en route, la suppression ne laisse jamais un paquet à
    moitié vide proposé à l'import."""
    if not _RE_NOM.fullmatch(nom or ""):
        raise ValueError("Nom de version rapatriée invalide.")
    support = shlex.quote(_support(destination_dir))
    if nom.endswith(backup_manifest.SUFFIXE_PAQUET):
        f = shlex.quote("./" + nom)
        script = "\n".join([
            cr.debut_script_verrou(), f"cd {support} || exit 1",
            f"[ -f {f} ] && [ ! -L {f} ] || exit {CODE_PAQUET_ABSENT}", f"rm -f -- {f}"])
        return cr.verifier_commande_principal(f"sh -c {shlex.quote(script)}")
    cache = nom if nom.startswith(".") else f".{nom}{_PARTIEL}"
    d, c, filtre = shlex.quote("./" + nom), shlex.quote("./" + cache), _filtre_fichiers(nom)
    lignes = [
        cr.debut_script_verrou(),
        f"cd {support} || exit 1",
        f"[ -d {d} ] && [ ! -L {d} ] || exit {CODE_PAQUET_ABSENT}",
        f"AUTRE=$(find {d} -mindepth 1 ! \\( {filtre} \\) -print) || exit 1",
        f'[ -z "$AUTRE" ] || exit {CODE_CONTENU_INATTENDU}',
    ]
    if "_" not in nom:
        # Ancien dossier sans date : deux dates dedans, c'est deux versions
        # alors que la liste n'en montre qu'une.
        lignes.append(
            f"N=$(find {d} -mindepth 1 | sed 's/.*_\\([0-9]*-[0-9]*\\)\\..*/\\1/' | sort -u | wc -l)")
        lignes.append(f'[ "$N" -le 1 ] || exit {CODE_CONTENU_INATTENDU}')
    if cache != nom:
        lignes.append(f"[ ! -e {c} ] || exit {CODE_CONTENU_INATTENDU}")
        lignes.append(f"mv -- {d} {c} || exit 1")
    lignes.append(f"find {c} -mindepth 1 -maxdepth 1 {filtre} -delete && rmdir {c}")
    return cr.verifier_commande_principal(f"sh -c {shlex.quote(chr(10).join(lignes))}")


def message_suppression(code) -> tuple[str, str]:
    """(phrase, niveau) à la fin d'une suppression."""
    if code == 0:
        return ("Version rapatriée supprimée du disque de sauvegarde. Le coffre n'a pas été "
                "touché.", "reussite")
    if code == cr.CODE_DEJA_EN_COURS:
        return ("Le coffre est occupé (envoi ou rapatriement en cours) : réessayez quand ce "
                "sera terminé.", "probleme")
    if code == CODE_PAQUET_ABSENT:
        return "Cette version rapatriée n'existe déjà plus.", "info"
    if code == CODE_CONTENU_INATTENDU:
        return ("Rien n'a été supprimé : ce dossier contient autre chose que la version "
                "rapatriée. Regardez son contenu avant de l'effacer vous-même.", "probleme")
    return "Suppression impossible ou incomplète sur le serveur : actualisez la liste.", "probleme"
