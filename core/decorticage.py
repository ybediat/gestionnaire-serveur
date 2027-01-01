"""core/decorticage.py — Décortiquer une commande ou un fichier, mot à mot (12/10/2026).

Logique pure, sans Qt, derrière deux outils de la page Installation :

* **décortiquer une commande** : `decortiquer(shell)` découpe la commande en
  morceaux (espaces conservés, pour la réafficher à l'identique) et associe à
  chaque mot l'explication trouvée dans le dictionnaire partagé
  (`parcours/decorticage.py`, `MOTS`) ou dans les explications propres à la
  commande (`Commande.decortique`). La page en fait des infobulles au survol ;
* **expliquer un fichier écrit** : `expliquer_lignes(contenu)` associe à chaque
  ligne d'un fichier (un `compose.yaml`, un `jail.local`…) l'explication des
  règles de `LIGNES` qui la reconnaissent, plus les annotations propres au
  fichier (`Commande.annotations`).

Le dictionnaire est passé en paramètre (défaut : celui de `parcours/`), pour
que les tests puissent fournir le leur.
"""
from __future__ import annotations

import re

# Ce qui sépare deux commandes dans une même ligne : après lui, le mot suivant
# est un nouveau programme.
OPERATEURS = ("&&", "||", "|", ";")

# Options de `docker exec` suivies d'une valeur : ce mot-là n'est pas encore
# le nom du conteneur.
_OPTIONS_EXEC_A_VALEUR = ("-e", "--env", "--env-file", "-u", "--user", "-w", "--workdir")


def decouper_commande(shell: str) -> list[str]:
    """Découpe `shell` en morceaux : mots et blancs, dans l'ordre.

    `"".join(decouper_commande(s)) == s` : rien n'est perdu, la commande se
    réaffiche à l'identique. Un mot entre apostrophes ou guillemets reste d'un
    seul tenant (`'… script …'`), même s'il contient des blancs ; une
    apostrophe jamais refermée englobe la fin de la commande.
    """
    morceaux: list[str] = []
    i, n = 0, len(shell)
    while i < n:
        if shell[i].isspace():
            j = i
            while j < n and shell[j].isspace():
                j += 1
            morceaux.append(shell[i:j])
            i = j
            continue
        j = i
        while j < n and not shell[j].isspace():
            c = shell[j]
            if c in ("'", '"'):
                fin = shell.find(c, j + 1)
                # Guillemets : on saute les \" échappés à l'intérieur.
                while c == '"' and fin > 0 and shell[fin - 1] == "\\":
                    fin = shell.find(c, fin + 1)
                j = n if fin < 0 else fin + 1
            else:
                j += 1
        morceaux.append(shell[i:j])
        i = j
    return morceaux


def _sans_ponctuation(mot: str) -> tuple[str, str]:
    """Sépare un `;` collé en fin de mot (`done;`) : ('done', ';')."""
    if len(mot) > 1 and mot.endswith(";"):
        return mot[:-1], ";"
    return mot, ""


def _explication_generique(
    mot: str, contexte: list[str], precedent: str, mots: dict[str, str]
) -> str:
    """Explications qui ne dépendent pas d'un mot précis, mais de sa place ou de sa forme."""
    programme = contexte[0] if contexte else ""
    if not mot.startswith("-"):
        # Un nom de logiciel après `apt-get install`, de service après `systemctl`.
        if contexte[:2] == ["apt-get", "install"]:
            return mots.get(f"paquet {mot}", "Un logiciel (paquet) à installer.")
        if programme == "systemctl":
            return mots.get(f"service {mot}", "")
    port = re.fullmatch(r"(\d+)/(tcp|udp)", mot)
    if port:
        return f"Le port {port.group(1)}, en {port.group(2).upper()}."
    if re.fullmatch(r"[A-Z_][A-Z0-9_]*=\S*", mot):
        nom = mot.split("=", 1)[0]
        return (
            f"`{nom}=…` : donne une valeur à la variable `{nom}`, pour cette "
            "commande seulement."
        )
    if mot[:1] in ("'", '"') and precedent == "-c" and programme in ("sh", "bash"):
        return (
            "Le petit script entre apostrophes, que `sh` exécute d'un bloc. "
            "Le passer ainsi permet de lancer toutes ses lignes avec un seul `sudo`."
        )
    return ""


def decortiquer(
    shell: str,
    propres: tuple[tuple[str, str], ...] = (),
    mots: dict[str, str] | None = None,
) -> list[tuple[str, str]]:
    """Découpe `shell` et explique chaque mot connu.

    Retourne des couples `(morceau, explication)`, blancs compris (explication
    vide). Ordre de recherche pour un mot :

    1. `propres` (explications de cette commande), mot exact ;
    2. `mots["<programme> <mot>"]` : le sens d'une option dépend du programme
       (`-d` n'est pas le même pour `docker compose up` et pour `install`) ;
    3. `mots["<mot>"]` : mot connu quel que soit le programme ;
    4. une explication de forme (`VAR=valeur`, script de `sh -c`).

    Le *programme* est le premier mot d'une commande qui n'est ni `sudo` ni une
    affectation `VAR=…` ; il change après `&&`, `||`, `|` ou `;`. Pour `docker`,
    `docker compose` et `systemctl`, le sous-programme compte aussi
    (`docker compose up`) : on essaie la clé la plus précise d'abord.
    """
    if mots is None:
        from parcours.decorticage import MOTS
        mots = MOTS
    dict_propres = dict(propres)
    resultat: list[tuple[str, str]] = []
    contexte: list[str] = []      # programme puis sous-commandes : ["docker", "compose", "up"]
    precedent = ""
    # `docker exec <conteneur> <programme> …` (31/12/2026) : après le nom du
    # conteneur, c'est un AUTRE programme qui commence (`psql -U`, `sh -c`) ;
    # sans cela, ses options étaient cherchées comme des options de docker.
    programme_suivant = False

    for morceau in decouper_commande(shell):
        if morceau.isspace():
            resultat.append((morceau, ""))
            continue
        mot, ponctuation = _sans_ponctuation(morceau)

        if mot in OPERATEURS:
            resultat.append((morceau, mots.get(mot, "")))
            contexte, precedent = [], ""
            continue

        if programme_suivant:
            contexte, programme_suivant = [], False
        explication = dict_propres.get(mot, "")
        if (contexte[:2] == ["docker", "exec"] and len(contexte) == 2
                and not mot.startswith("-") and precedent not in _OPTIONS_EXEC_A_VALEUR):
            # Le nom du conteneur : le mot suivant est le programme lancé dedans.
            resultat.append((mot, explication or "Le conteneur dans lequel la commande est lancée."))
            programme_suivant = True
            precedent = mot
            continue
        avant_programme = not contexte and (
            mot == "sudo" or re.fullmatch(r"[A-Z_][A-Z0-9_]*=\S*", mot)
        )
        if not contexte and not avant_programme:
            # Premier vrai mot : c'est le programme.
            contexte = [mot]
        elif contexte and not mot.startswith("-") and len(contexte) < 3 \
                and f"{' '.join(contexte)} {mot}" in mots:
            # Sous-commande reconnue : `docker compose`, `docker compose up`,
            # `systemctl enable`… Elle précise le contexte des options suivantes.
            contexte = contexte + [mot]
            explication = explication or mots[" ".join(contexte)]
        elif contexte and not explication:
            # Option ou argument : du contexte le plus précis au plus large
            # (« docker compose up -d », puis « docker compose -d », puis « docker -d »).
            for k in range(len(contexte), 0, -1):
                cle = f"{' '.join(contexte[:k])} {mot}"
                if cle in mots:
                    explication = mots[cle]
                    break
        if not explication and contexte and mot != contexte[0]:
            # Argument d'un programme : sa place compte plus que le mot seul
            # (`docker` après `usermod -aG` est un groupe, pas le programme).
            # Sauf une affectation que le dictionnaire connaît
            # (`ON_ERROR_STOP=1`) : son sens précis vaut mieux que « donne une
            # valeur à la variable ».
            if re.fullmatch(r"[A-Z_][A-Z0-9_]*=\S*", mot) and mot in mots:
                explication = mots[mot]
            else:
                explication = _explication_generique(mot, contexte, precedent, mots)
        if not explication:
            explication = mots.get(mot, "") or _explication_generique(
                mot, contexte, precedent, mots
            )
        resultat.append((mot, explication))
        if ponctuation:
            resultat.append((ponctuation, mots.get(ponctuation, "")))
            contexte = []
        precedent = mot
    return resultat


def mots_expliques(decoupage: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Les mots expliqués, sans doublon ni blanc, dans l'ordre d'apparition :
    le tableau « Décortiquer » de la page."""
    vus: set[tuple[str, str]] = set()
    sortie: list[tuple[str, str]] = []
    for mot, explication in decoupage:
        if explication and (mot, explication) not in vus:
            vus.add((mot, explication))
            sortie.append((mot, explication))
    return sortie


def expliquer_lignes(
    contenu: str,
    annotations: tuple[tuple[str, str], ...] = (),
    regles: list[tuple[str, str]] | None = None,
) -> list[tuple[str, str]]:
    """Associe à chaque ligne de `contenu` son explication (ou "").

    `annotations` : couples `(fragment, explication)` propres au fichier ; une
    ligne qui contient le fragment reçoit l'explication. `regles` : couples
    `(regex, explication)` partagés (`parcours/decorticage.py`, `LIGNES`),
    cherchés dans la ligne sans ses blancs de tête. Une annotation propre
    l'emporte ; à défaut, les règles qui reconnaissent la ligne s'ajoutent les
    unes aux autres (« socket Docker » + « lecture seule »).
    """
    if regles is None:
        from parcours.decorticage import LIGNES
        regles = LIGNES
    compilees = [(re.compile(motif), texte) for motif, texte in regles]
    sortie: list[tuple[str, str]] = []
    for ligne in contenu.splitlines():
        propre = next((t for frag, t in annotations if frag and frag in ligne), "")
        if propre:
            sortie.append((ligne, propre))
            continue
        nue = ligne.strip()
        textes = [t for motif, t in compilees if nue and motif.search(nue)]
        sortie.append((ligne, " ".join(dict.fromkeys(textes))))
    return sortie


def langage_du_fichier(chemin: str) -> str:
    """Format d'un fichier d'après son nom, pour l'affichage : yaml, ini, json…"""
    nom = chemin.rsplit("/", 1)[-1].lower()
    if nom.endswith((".yaml", ".yml")):
        return "yaml"
    if nom.endswith((".conf", ".local", ".ini")):
        return "ini"
    if nom.endswith(".json"):
        return "json"
    if nom.endswith(".py"):
        return "python"
    if nom.endswith((".html", ".htm")):
        return "html"
    return ""
