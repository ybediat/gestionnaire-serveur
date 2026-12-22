"""Avancement d'un long travail du coffre : ce que le script écrit, et la
phrase qu'on en tire.

Le script n'intercale RIEN entre restic et gzip (un compteur dans le tube
pourrait tronquer une archive sans erreur visible). Il lit à côté, dans
`/proc/<pid>/io`, combien d'octets le programme a déjà lus. Si cette lecture
est impossible, aucune ligne n'est écrite et le travail continue pareil.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

MARQUE = "@@@AVANCE"
PERIODE_S = 3
# Sous cette durée, le débit mesuré ne permet pas d'annoncer un temps restant.
RECUL_S = 10

_RE_LIGNE = re.compile(rf"{MARQUE} (\d+) (\d+) (\d+) (\d+) (\d+) (.+)")


@dataclass(frozen=True)
class Avance:
    etape: int
    etapes: int
    faits: int          # octets déjà traités
    total: int          # octets attendus, 0 = inconnu
    secondes: int       # depuis le début de l'étape
    libelle: str

    @property
    def mesuree(self) -> bool:
        """Faux pour une étape seulement annoncée (rien à compter)."""
        return self.faits > 0 or self.total > 0

    @property
    def pourcent(self) -> int | None:
        """None si le total est inconnu. Jamais 100 : le total est estimé (une
        archive ajoute ses en-têtes), seule la fin de l'étape fait foi."""
        return min(99, self.faits * 100 // self.total) if self.total > 0 else None


def lire_avance(ligne) -> Avance | None:
    trouve = _RE_LIGNE.fullmatch(str(ligne or "").strip())
    if not trouve:
        return None
    *nombres, libelle = trouve.groups()
    return Avance(*(int(n) for n in nombres), libelle)


def duree_restante(secondes) -> str:
    minutes = max(0, int(secondes)) // 60
    if minutes < 1:
        return "moins d'une minute"
    if minutes < 60:
        return f"environ {minutes} min"
    return f"environ {minutes // 60} h {minutes % 60:02d}"


def phrase(avance: Avance, taille) -> str:
    """« Étape 1 sur 5, lecture des fichiers : 12,3 Go sur 75,0 Go, 45,0 Mo/s,
    reste environ 23 min ». `taille` : mise en forme d'un nombre d'octets.
    Le temps restant est celui de l'étape, pas de l'ensemble."""
    texte = f"Étape {avance.etape} sur {avance.etapes}, {avance.libelle}"
    if not avance.mesuree:
        return texte
    texte += f" : {taille(avance.faits)}"
    if avance.total > 0:
        texte += f" sur {taille(max(avance.total, avance.faits))}"
    if avance.secondes >= RECUL_S and avance.faits > 0:
        debit = avance.faits / avance.secondes
        texte += f", {taille(int(debit))}/s"
        if avance.total > avance.faits:
            texte += f", reste {duree_restante((avance.total - avance.faits) / debit)} pour cette étape"
    return texte + "."


def fonctions_sh() -> str:
    """Fonctions `sh` du script. `avec_pid <programme…>` note le numéro du
    programme puis lui laisse la place (`exec`) : son code de sortie et ses
    flux sont intacts. `suivre` écrit une ligne toutes les quelques secondes ;
    il s'arrête avec le programme, avec le script, ou par `fin_suivi`."""
    return (
        "# Avancement, lu à côté du travail : son échec ne change rien au résultat.\n"
        "SUIVI=\n"
        "avec_pid() { sh -c 'echo $$ > \"$1\"; shift; exec \"$@\"' _ \"$COFFRE/.pid\" \"$@\"; }\n"
        "suivre() {\n"
        '    rm -f -- "$COFFRE/.pid"\n'
        "    (\n"
        "        exec 9>&-\n"
        "        DEBUT=$(date +%s)\n"
        '        while kill -0 $$ 2>/dev/null && [ ! -s "$COFFRE/.pid" ]; do sleep 1; done\n'
        '        P=$(cat "$COFFRE/.pid" 2>/dev/null)\n'
        "        while kill -0 $$ 2>/dev/null; do\n"
        "            LU=$(sed -n 's/^rchar: *//p' \"/proc/$P/io\" 2>/dev/null)\n"
        '            [ -n "$LU" ] || break\n'
        f'            echo "{MARQUE} $1 $2 $LU $3 $(( $(date +%s) - DEBUT )) $4"\n'
        f"            sleep {PERIODE_S}\n"
        "        done\n"
        "    ) &\n"
        "    SUIVI=$!\n"
        "}\n"
        "fin_suivi() {\n"
        '    [ -n "$SUIVI" ] || return 0\n'
        '    kill "$SUIVI" 2>/dev/null; wait "$SUIVI" 2>/dev/null\n'
        '    SUIVI=; rm -f -- "$COFFRE/.pid"\n'
        "}"
    )
