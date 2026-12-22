"""regles_audit.py — contenu du module « Audit & bonnes pratiques » (brique 32).

Même philosophie que `diagnostics.py` (31), `postgres_fiches.py` (21) et
`parcours/*.py` : ce fichier ne contient aucune interface. Il porte les règles,
leur explication, et la fonction qui calcule leur verdict — contribuable sans
toucher à la page.

**Dépannage et Audit ne répondent pas à la même question.** Le Dépannage traite
un serveur **en panne** : symptôme → pistes. L'Audit examine un serveur **qui
marche** et cherche ce qui le fera tomber plus tard. C'est pour cela que le
vocabulaire diffère (`conforme` / `à améliorer` / `problème` / `non
applicable`), tout en retombant sur les **trois couleurs** de la brique 24 —
pas de quatrième palette.

Deux règles de rédaction, vérifiées par `tests/test_audit.py` :

1. **Toute commande est en lecture seule.** Un audit complet doit pouvoir se
   lancer sans réfléchir sur un serveur en production. Les corrections vivent
   exclusivement dans les `Geste`, tous derrière `confirm_action`.
2. **Chaque `pourquoi` dépasse 200 caractères et dit ce qui arrive si on ne
   fait rien.** Une règle qu'on ne comprend pas est une règle qu'on désactive.

Ce qui est délibérément ABSENT : toute note sur 100. Pondérer treize règles
hétérogènes serait arbitraire, et un serveur « à 100 % » n'existe pas. On
compte, on ne note pas.
"""
from __future__ import annotations

import posixpath
import re
import shlex
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

import couverture_sauvegarde
from core import cles_ssh, diagnostic, smart
from core import backup_manifest, coffre_etat, fraicheur_sauvegarde
from core.backup_storage import ELAGUER_LOST_FOUND, destination_sauvegarde
from diagnostics import Geste   # même forme de geste que la 31, pas un jumeau

# Domaines d'affichage, dans l'ordre de la page.
DOMAINE_REDEMARRAGE = "Résistance aux redémarrages"
DOMAINE_DISQUE = "Hygiène du disque"
DOMAINE_EXPOSITION = "Certificats et exposition"
DOMAINE_SAUVEGARDES = "Sauvegardes et mises à jour"

DOMAINES = (DOMAINE_REDEMARRAGE, DOMAINE_DISQUE, DOMAINE_EXPOSITION,
            DOMAINE_SAUVEGARDES)

# Jetons substitués par `core.parcours.substituer_jetons` (comme la brique 31).
JETON_STACKS = "__STACKS_DIR__"
JETON_BACKUP = "__BACKUP_DIR__"

# Au-delà, un test de restauration date trop : une sauvegarde jamais testée
# n'est qu'une intention.
RESTAURATION_MOIS = 6
RESTAURATION_JOURS = RESTAURATION_MOIS * 30

# Ligne à ajouter au compose pour corriger `restart_policy`. L'appli l'AFFICHE
# et ne l'écrit jamais : modifier un `compose.yaml` à la place de l'utilisateur
# serait une écriture silencieuse dans un fichier qu'il maintient (Dockge est
# là pour ça).
LIGNE_COMPOSE_RESTART = "    restart: unless-stopped"

# Ligne à ajouter à `/etc/systemd/journald.conf` pour corriger `journal_systemd`.
# Même principe que ci-dessus : AFFICHÉE, jamais écrite — journald.conf n'a pas
# la garde d'écriture atomique dont bénéficie `daemon.json` (core/fail2ban.py),
# donc l'appli ne se risque pas à y toucher elle-même.
# La valeur est isolée parce qu'elle sert DEUX fois dans le texte de correction :
# dans la ligne de configuration (l'avenir) et dans `--vacuum-size=` (le passé).
# Les deux doivent porter le même chiffre, sinon le conseil est incohérent.
VALEUR_JOURNALD_MAXUSE = "500M"
LIGNE_JOURNALD_MAXUSE = f"SystemMaxUse={VALEUR_JOURNALD_MAXUSE}"

# Le `grep` des directives SSH, partagé **mot pour mot** par les règles
# `ssh_durci` et `porte_de_secours` (brique 66) : les deux lisent la même
# chose, une seule source de vérité (vérifié par `tests/test_audit.py`).
_SCRIPT_GREP_SSHD = (
    "for f in /etc/ssh/sshd_config /etc/ssh/sshd_config.d/*.conf; do "
    "test -f \"$f\" && grep -E -h -i "
    "'^[[:space:]]*(PermitRootLogin|PasswordAuthentication|Port)[[:space:]]' "
    "\"$f\"; done; true"
)
# `sudo` : `50-cloud-init.conf` est en 0600 root. Sans lui le `grep` échoue sur ce
# fichier (« Permission denied ») et rend une réponse INCOMPLÈTE — c'est justement
# lui qui porte souvent `PasswordAuthentication yes` sur Ubuntu.
CMD_GREP_SSHD = "sudo sh -c " + shlex.quote(_SCRIPT_GREP_SSHD)


# ============================================================================
#                                 STRUCTURES
# ============================================================================
@dataclass(frozen=True)
class Sortie:
    """Résultat d'une commande de règle (ce que la page transmet au juge)."""

    commande: str
    stdout: str = ""
    code: int = 0

    @property
    def abouti(self) -> bool:
        return self.code == 0


@dataclass(frozen=True)
class ResultatRegle:
    """Verdict d'une règle, sa ligne de résumé et son détail dépliable."""

    verdict: str = diagnostic.NON_APPLICABLE
    resume: str = ""
    detail: str = ""
    correction: str = ""      # texte à afficher (jamais exécuté) — cf. restart_policy
    geste_autorise: bool = False

    @property
    def niveau(self) -> str:
        """Niveau brique 24 (`info` / `reussite` / `probleme`)."""
        return diagnostic.niveau_audit(self.verdict)

    @property
    def libelle(self) -> str:
        return diagnostic.LIBELLES_AUDIT.get(self.verdict, self.verdict)


@dataclass(frozen=True)
class Regle:
    """Un réglage vérifié, expliqué, et corrigé quand c'est sûr."""

    regle_id: str
    domaine: str
    libelle: str
    pourquoi: str                              # > 200 caractères, avec le POURQUOI
    commandes: Callable[[dict], list[str]]     # contexte → commandes lecture seule
    juge: Callable[[list, dict], ResultatRegle]
    geste_id: str = ""

    def construire(self, contexte: dict) -> list[str]:
        """Commandes à exécuter. Liste vide = règle purement locale."""
        try:
            return list(self.commandes(contexte or {}) or [])
        except Exception:  # noqa: BLE001 — une règle ne fait jamais tomber la page
            return []

    def evaluer(self, sorties: list[Sortie], contexte: dict) -> ResultatRegle:
        """Verdict de la règle. Un juge qui lève rend « non applicable »."""
        try:
            return self.juge(list(sorties or []), contexte or {})
        except Exception:  # noqa: BLE001
            return ResultatRegle(
                diagnostic.NON_APPLICABLE,
                "cette règle n'a pas pu être évaluée sur ce serveur",
            )


def _aucune(_contexte: dict) -> list[str]:
    """Règle locale : rien à demander au serveur."""
    return []


def _indetermine(motif: str) -> ResultatRegle:
    """Sortie manquante ou commande en échec : jamais « problème »."""
    return ResultatRegle(diagnostic.NON_APPLICABLE, motif)


def _premiere(sorties: list[Sortie]) -> Sortie | None:
    return sorties[0] if sorties else None


# ============================================================================
#                    DOMAINE 1 — RÉSISTANCE AUX REDÉMARRAGES
# ============================================================================
def _juger_restart_policy(sorties, _contexte) -> ResultatRegle:
    sortie = _premiere(sorties)
    if sortie is None or not sortie.abouti:
        return _indetermine("la liste des conteneurs n'a pas pu être lue")
    politiques = diagnostic.parse_restart_policies(sortie.stdout)
    if not politiques:
        return _indetermine("aucun conteneur trouvé sur ce serveur")
    fragiles = [p for p in politiques if not p.sure]
    if not fragiles:
        return ResultatRegle(
            diagnostic.CONFORME,
            f"les {len(politiques)} conteneurs reviennent seuls après un redémarrage",
        )
    noms = ", ".join(f"{p.nom} ({p.politique})" for p in fragiles)
    return ResultatRegle(
        diagnostic.PROBLEME,
        f"{len(fragiles)} conteneur(s) sur {len(politiques)} ne reviendront pas seuls",
        f"Concernés : {noms}.\n\n"
        "Ajoutez la ligne ci-dessous au service correspondant dans son "
        "`compose.yaml` (depuis Dockge). L'application ne modifie pas vos "
        "fichiers compose : ils sont à vous.\n\n"
        "Puis RECRÉEZ le conteneur, et c'est le point sur lequel tout le monde "
        "trébuche : la politique de redémarrage est fixée à la création du "
        "conteneur. Un `docker restart`, ou le bouton « Redémarrer » du Tableau "
        "de bord, relance le même conteneur avec son ancienne politique — le "
        "compose est corrigé, l'audit reste rouge, et le serveur ne reviendra "
        "toujours pas après une coupure. Il faut, depuis le dossier de la "
        "stack, `docker compose up -d` (Dockge : le bouton « Déployer ») : "
        "Docker voit que la définition a changé et remplace le conteneur.\n\n"
        "Si vous ne pouvez pas recréer maintenant (service en cours "
        "d'utilisation), `docker update --restart unless-stopped <nom>` "
        "corrige le conteneur qui tourne, tout de suite et sans le couper. "
        "Cela ne dispense pas de la ligne dans le compose : sans elle, le "
        "prochain déploiement remettra l'ancienne politique.",
        LIGNE_COMPOSE_RESTART,
    )


def _juger_docker_enabled(sorties, _contexte) -> ResultatRegle:
    sortie = _premiere(sorties)
    if sortie is None:
        return _indetermine("l'état du service Docker n'a pas pu être lu")
    # PIÈGE : `systemctl is-enabled` rend le code 1 pour « disabled ». Ce n'est
    # pas une erreur, c'est la réponse — juger sur le code retour ferait passer
    # le cas fautif pour un trou d'information, et la règle ne servirait à rien.
    mot = diagnostic.parse_systemctl(sortie.stdout)
    if not mot:
        return _indetermine("aucune réponse de systemctl")
    if mot == "enabled":
        return ResultatRegle(diagnostic.CONFORME,
                             "Docker démarre automatiquement au boot")
    if mot in ("disabled", "masked"):
        detail = (
            "Après une coupure de courant, le serveur redémarrera sans aucun "
            "conteneur, et la politique de redémarrage des conteneurs n'y "
            "changera rien : c'est le moteur lui-même qui manquerait."
        )
        if mot == "masked":
            # « masked » n'est pas un « disabled » un peu plus fort : le lien
            # de l'unité pointe sur /dev/null, et `systemctl enable` REFUSE de
            # travailler tant qu'il est là. Proposer le geste sans le dire,
            # c'était promettre une correction qui échoue.
            detail += (
                "\n\n« masked » n'est pas un simple « désactivé » : quelqu'un a "
                "explicitement interdit le démarrage de l'unité, et tant que "
                "c'est le cas `systemctl enable` refuse de faire quoi que ce "
                "soit — le geste ci-dessous échouerait. Levez d'abord "
                "l'interdiction :\n"
                "`sudo systemctl unmask docker`\n"
                "Un masquage ne se fait jamais tout seul : cherchez pourquoi il "
                "a été posé (une installation concurrente de Docker, un "
                "dépannage laissé en plan) avant de le lever."
            )
        return ResultatRegle(
            diagnostic.PROBLEME,
            f"Docker ne démarre PAS au boot (« {mot} »)",
            detail,
            geste_autorise=(mot == "disabled"),
        )
    return ResultatRegle(diagnostic.A_AMELIORER,
                         f"état inhabituel du service Docker : « {mot} »")


def _juger_stacks_au_boot(sorties, contexte) -> ResultatRegle:
    if len(sorties) < 2 or not all(s.abouti for s in sorties):
        return _indetermine("la comparaison des stacks n'a pas pu être faite")
    actifs = {p.nom for p in diagnostic.parse_compose_ls(sorties[0].stdout)}
    dossiers = []
    for ligne in (sorties[1].stdout or "").splitlines():
        chemin = ligne.strip()
        if not chemin:
            continue
        nom = posixpath.basename(posixpath.dirname(chemin))
        if nom and nom not in dossiers:
            dossiers.append(nom)
    if not dossiers:
        return _indetermine("aucun fichier compose trouvé")
    arretees = [nom for nom in dossiers if nom not in actifs]
    if not arretees:
        return ResultatRegle(diagnostic.CONFORME,
                             f"les {len(dossiers)} stacks déclarées sont lancées")
    return ResultatRegle(
        diagnostic.A_AMELIORER,
        f"{len(arretees)} stack(s) déclarée(s) mais pas lancée(s)",
        f"Concernées : {', '.join(arretees)}.\n\n"
        "Une stack arrêtée depuis un redémarrage passe inaperçue pendant des "
        "mois. Vérifiez d'abord si c'est volontaire — auquel cas il n'y a rien "
        "à faire.\n\n"
        "Sinon, deux façons de la relancer : depuis Dockge, ouvrez la stack et "
        "cliquez sur Démarrer — c'est l'outil déjà en place pour ça, et il "
        "connaît l'ordre de ses propres services. Si ses conteneurs ont "
        "seulement été arrêtés (pas supprimés), le Tableau de bord de cette "
        "appli peut aussi les redémarrer un par un. En ligne de commande, "
        "depuis le dossier de la stack : `docker compose up -d`.",
    )


# ============================================================================
#                       DOMAINE 2 — HYGIÈNE DU DISQUE
# ============================================================================
def _juger_log_rotation(sorties, _contexte) -> ResultatRegle:
    sortie = _premiere(sorties)
    if sortie is None or not sortie.abouti:
        return _indetermine("`daemon.json` n'a pas pu être lu")
    etat = diagnostic.parse_daemon_json(sortie.stdout)
    if etat.rotation_active:
        return ResultatRegle(
            diagnostic.CONFORME,
            f"rotation active (max-size {etat.max_size}, max-file {etat.max_file or '?'})",
        )
    if etat.etat == "invalide":
        return ResultatRegle(
            diagnostic.PROBLEME,
            "`/etc/docker/daemon.json` existe mais n'est pas un JSON valide",
            "L'application ne propose AUCUNE correction dans ce cas : écraser un "
            "fichier qu'on n'a pas su lire serait la pire réponse possible. "
            "Ouvrez-le vous-même — un démon Docker qui redémarre sur un "
            "`daemon.json` invalide ne repart pas du tout.",
        )
    manque = {"absent": "le fichier n'existe pas",
              "vide": "le fichier est vide",
              "sans_log_opts": "le fichier existe mais ne borne pas les logs"}
    return ResultatRegle(
        diagnostic.PROBLEME,
        f"aucune rotation des logs Docker ({manque.get(etat.etat, etat.etat)})",
        "Sans `log-opts`, un conteneur bavard écrit un `-json.log` qui grossit "
        "SANS AUCUNE LIMITE : quelques mois suffisent à remplir un disque.\n\n"
        "Deux avertissements avant de corriger :\n"
        "• la rotation ne s'applique qu'aux conteneurs RECRÉÉS ensuite, pas aux "
        "conteneurs déjà en cours ;\n"
        "• redémarrer le démon coupe tous les conteneurs sans politique de "
        "redémarrage adéquate. Traitez donc la règle « politique de "
        "redémarrage » AVANT celle-ci : l'ordre des deux corrections n'est pas "
        "indifférent.\n\n"
        "Écrire le fichier ne suffit pas — la correction tient en quatre "
        "temps, et sauter le deuxième ou le troisième donne un audit qui "
        "repasse au vert alors que rien n'a changé sur le disque :\n"
        "1. le geste ci-dessous écrit `log-opts` dans `daemon.json` ;\n"
        "2. appliquez-le : `sudo systemctl restart docker`. Le démon relit sa "
        "configuration au démarrage seulement — tant qu'il n'a pas redémarré, "
        "le fichier ne sert à rien (c'est aussi l'instant qui coupe les "
        "conteneurs, d'où l'avertissement ci-dessus) ;\n"
        "3. recréez les conteneurs existants, sans quoi ils gardent leur "
        "journalisation d'origine : depuis le dossier de chaque stack, "
        "`docker compose up -d --force-recreate` (ou « Déployer » dans "
        "Dockge) ;\n"
        "4. videz les fichiers déjà gros — la rotation ne rend pas la place "
        "prise, elle empêche seulement qu'elle reprenne. C'est la règle "
        "« fichiers de log de conteneurs volumineux », juste en dessous, et "
        "son geste le fait en un clic.\n\n"
        "Le contrôle qui compte n'est pas le retour au vert de cette règle "
        "(elle ne relit que `daemon.json`) mais celui de la règle suivante au "
        "prochain audit : plus aucun fichier ne doit dépasser la taille fixée.",
        geste_autorise=True,
    )


def _juger_logs_volumineux(sorties, _contexte) -> ResultatRegle:
    sortie = _premiere(sorties)
    if sortie is None or not sortie.abouti:
        return _indetermine("la taille des fichiers de log n'a pas pu être lue")
    fichiers = diagnostic.parse_du_logs(sortie.stdout)
    if not fichiers:
        return ResultatRegle(diagnostic.CONFORME, "aucun fichier de log mesurable")
    gros = [f for f in fichiers if f.mega_octets > diagnostic.SEUIL_LOG_MO]
    if not gros:
        plus_gros = fichiers[0]
        return ResultatRegle(
            diagnostic.CONFORME,
            f"le plus gros fichier de log fait {plus_gros.taille_lisible}",
        )
    lignes = "\n".join(f"• {f.taille_lisible} — {f.chemin}" for f in gros)
    verdict = (diagnostic.PROBLEME if gros[0].mega_octets > 1024
               else diagnostic.A_AMELIORER)
    return ResultatRegle(
        verdict,
        f"{len(gros)} fichier(s) de log au-delà de {diagnostic.SEUIL_LOG_MO} Mo "
        f"(le plus gros : {gros[0].taille_lisible})",
        f"{lignes}\n\n"
        "Le geste vide le fichier sans le supprimer — Docker écrit dedans, une "
        "suppression casserait la sortie du conteneur. Mais vider ne règle rien "
        "de durable : sans rotation (règle ci-dessus), le fichier repousse à "
        "l'identique.",
        geste_autorise=True,
    )


def _juger_croissance_disque(sorties, contexte) -> ResultatRegle:
    sortie = _premiere(sorties)
    if sortie is None or not sortie.abouti:
        return _indetermine("l'occupation du disque n'a pas pu être lue")
    lignes = diagnostic.parse_df(sortie.stdout)
    pire = diagnostic.pire_occupation(lignes)
    if pire is None:
        return _indetermine("aucune ligne de `df` exploitable")
    precedente = (contexte.get("occupation_precedente") or {})
    date = contexte.get("date_occupation_lisible") or ""
    if not precedente:
        return ResultatRegle(
            diagnostic.NON_APPLICABLE,
            f"première mesure : {pire.target} occupé à {pire.pct} %",
            "L'occupation vient d'être mémorisée. Au prochain audit, cette "
            "règle affichera la TENDANCE — et une tendance vaut bien mieux "
            "qu'un pourcentage instantané pour anticiper un disque plein.",
        )
    ecarts = []
    pire_ecart = 0
    for ligne in lignes:
        avant = precedente.get(ligne.target)
        if avant is None:
            continue
        delta = ligne.pct - int(avant)
        signe = "+" if delta > 0 else ""
        ecarts.append(f"• {ligne.target} : {avant} % → {ligne.pct} % ({signe}{delta} pts)")
        pire_ecart = max(pire_ecart, delta)
    if not ecarts:
        return ResultatRegle(diagnostic.NON_APPLICABLE,
                             "aucun point de montage commun avec le précédent audit")
    detail = "\n".join(ecarts)
    depuis = f" depuis le {date}" if date else ""
    if pire_ecart >= 10:
        return ResultatRegle(
            diagnostic.A_AMELIORER,
            f"le disque s'est rempli de {pire_ecart} points{depuis}",
            detail + "\n\nÀ ce rythme, cherchez ce qui grossit avant que ce ne "
                     "soit une panne. Pour le trouver sans deviner, on "
                     "descend d'un cran à la fois depuis la racine :\n"
                     "`sudo du -xh --max-depth=1 / | sort -rh | head -15`\n"
                     "puis on relance la même commande sur le dossier arrivé "
                     "en tête, et ainsi de suite jusqu'au coupable. Le `-x` "
                     "est important : il empêche `du` de partir dans les "
                     "autres disques montés et de compter deux fois. Les trois "
                     "suspects habituels, dans l'ordre : les logs de "
                     "conteneurs (`/var/lib/docker/containers`, voir les deux "
                     "règles ci-dessus), les sauvegardes qui ne sont jamais "
                     "purgées, et les images Docker laissées derrière par les "
                     "mises à jour — `docker system df` les chiffre en une "
                     "ligne. Pour ces dernières, supprimez image par image "
                     "après avoir vérifié qu'aucun conteneur ne s'en sert : "
                     "cette application ne propose volontairement aucun "
                     "nettoyage global, qui emporterait aussi des volumes de "
                     "données au passage.",
        )
    return ResultatRegle(
        diagnostic.CONFORME,
        f"occupation stable{depuis} (plus forte hausse : {pire_ecart} points)",
        detail,
    )


def _juger_taille_des_services(sorties, contexte) -> ResultatRegle:
    """Taille de chaque dossier de stack, comparée aux seuils et à la fois d'avant.

    Le grain fin de `croissance_disque` : celle-ci dit que le disque se remplit,
    celle-là dit PAR QUOI. Deux informations en une, et c'est voulu — le
    classement (« qui est gros ») répond à la question du jour, la tendance
    (« qui grossit ») à celle du mois prochain.

    `du` sort en code 1 dès qu'un sous-dossier lui est refusé, ce qui arrive dès
    que l'audit tourne sans sudo : on juge donc sur les LIGNES obtenues, pas sur
    le code retour. Aucune ligne exploitable → « non applicable », jamais
    « problème » : un audit ne crie pas parce qu'il n'a pas pu lire.
    """
    sortie = _premiere(sorties)
    if sortie is None:
        return _indetermine("la taille des services n'a pas pu être mesurée")
    mesures = diagnostic.parse_du_octets(sortie.stdout, contexte.get("stacks_dir") or "")
    if not mesures:
        return _indetermine(
            "aucun dossier de service lisible dans "
            f"{contexte.get('stacks_dir') or '/opt/stacks'}"
        )

    seuils = contexte.get("seuils") or {}
    precedentes = contexte.get("tailles_precedentes") or {}
    date = contexte.get("date_tailles_lisible") or ""
    depuis = f" depuis le {date}" if date else ""

    def ligne(nom: str, octets: int) -> str:
        texte = f"• {nom} : {diagnostic.taille_lisible(octets)}"
        seuil = seuils.get(nom)
        if seuil:
            texte += f" — seuil {diagnostic.taille_lisible(seuil)}"
        avant = precedentes.get(nom)
        if avant is not None:
            delta = octets - int(avant)
            signe = "+" if delta > 0 else ""
            texte += f" ({signe}{diagnostic.taille_lisible(abs(delta))}{depuis})" \
                if delta else f" (inchangé{depuis})"
        return texte

    depassements = [
        (nom, octets) for nom, octets in mesures
        if seuils.get(nom) and octets > int(seuils[nom])
    ]
    if depassements:
        noms = ", ".join(nom for nom, _ in depassements)
        detail = "\n".join(ligne(nom, octets) for nom, octets in mesures)
        return ResultatRegle(
            diagnostic.A_AMELIORER,
            f"seuil dépassé : {noms}",
            detail + "\n\nTrois issues, dans l'ordre où on les envisage "
                     "d'habitude : faire le ménage dans le service lui-même "
                     "(la médiathèque d'un WordPress, les fichiers d'un drive) "
                     "— c'est le seul geste qui rend vraiment de la place ; "
                     "relever le seuil s'il était trop prudent au départ ; "
                     "agrandir le disque en dernier recours. Aucune de ces "
                     "trois n'est automatisable sans risque, d'où l'absence de "
                     "bouton ici.",
        )

    detail = "\n".join(ligne(nom, octets) for nom, octets in mesures[:5])
    total = diagnostic.taille_lisible(sum(octets for _, octets in mesures))
    if not precedentes:
        return ResultatRegle(
            diagnostic.CONFORME,
            f"{len(mesures)} services mesurés, {total} au total (première mesure)",
            detail + "\n\nLes tailles viennent d'être mémorisées : au prochain "
                     "audit, chaque ligne portera aussi son ÉVOLUTION. Pour "
                     "qu'un dépassement soit signalé, déclarez un seuil "
                     "(carte « Taille des services », à gauche) — sans seuil, "
                     "cette règle informe mais ne juge pas.",
        )
    return ResultatRegle(
        diagnostic.CONFORME,
        f"{len(mesures)} services mesurés, {total} au total",
        detail,
    )


def _juger_journal_systemd(sorties, _contexte) -> ResultatRegle:
    if len(sorties) < 2:
        return _indetermine("le journal systemd n'a pas pu être mesuré")
    usage, conf = sorties[0], sorties[1]
    if not usage.abouti:
        return _indetermine("`journalctl --disk-usage` n'a pas abouti")
    octets = diagnostic.parse_journal_usage(usage.stdout)
    if octets is None:
        return _indetermine("taille du journal illisible")
    lisible = diagnostic.taille_lisible(octets)
    borne = False
    for ligne in (conf.stdout or "").splitlines():
        nue = ligne.strip()
        if nue.startswith("#"):
            continue
        if nue.lower().startswith("systemmaxuse=") and nue.split("=", 1)[1].strip():
            borne = True
            break
    if borne:
        return ResultatRegle(diagnostic.CONFORME,
                             f"journal borné par `SystemMaxUse` ({lisible} occupés)")
    go = octets / (1024 ** 3)
    if go >= diagnostic.SEUIL_JOURNAL_GO:
        return ResultatRegle(
            diagnostic.A_AMELIORER,
            f"le journal systemd occupe {lisible} sans limite déclarée",
            "Même piège que les logs Docker, en moins connu : sans "
            "`SystemMaxUse=` dans `/etc/systemd/journald.conf`, le journal "
            "grandit jusqu'à ce que systemd décide lui-même (10 % du disque).\n\n"
            "Il y a DEUX choses à faire, et c'est le piège de ce réglage : "
            "borner l'avenir (étapes 1 à 3), puis reprendre la place déjà "
            "occupée (étape 4), qui ne se libère pas toute seule.\n\n"
            "Sur le serveur :\n"
            "1. `sudo nano /etc/systemd/journald.conf`\n"
            "2. dans la section `[Journal]`, ajoutez (ou décommentez et "
            "modifiez) la ligne ci-dessous ;\n"
            "3. enregistrez, puis appliquez avec "
            "`sudo systemctl restart systemd-journald`.\n"
            "4. purgez ce qui est déjà écrit. La limite ne s'applique qu'aux "
            "fichiers de journal ARCHIVÉS, et seulement au moment où systemd "
            "en ouvre un nouveau : juste après le redémarrage, un journal de "
            f"{lisible} reste donc à {lisible}, ce qui donne l'impression que "
            "le réglage n'a servi à rien. Pour récupérer la place tout de "
            "suite :\n"
            "   • `sudo journalctl --rotate` — ferme le fichier en cours et "
            "l'archive ; sans ça il est intouchable, et c'est lui qui pèse le "
            "plus lourd ;\n"
            f"   • `sudo journalctl --vacuum-size={VALEUR_JOURNALD_MAXUSE}` — "
            "supprime les archives les plus anciennes jusqu'à repasser sous "
            "la taille demandée. Mettez ici la même valeur qu'à l'étape 2, "
            "sinon les deux réglages se contredisent.\n"
            "   Les deux se combinent en une seule commande : "
            f"`sudo journalctl --rotate --vacuum-size={VALEUR_JOURNALD_MAXUSE}`. "
            "Variante par ancienneté plutôt que par taille, si c'est ce que "
            "vous voulez garder : `--vacuum-time=14d`.\n"
            "5. contrôlez avec `journalctl --disk-usage`, puis relancez "
            "l'audit.\n\n"
            "La purge de l'étape 4 supprime définitivement les entrées les "
            "plus anciennes — c'est bien ce qu'on lui demande, et les récentes, "
            "les seules qu'on relit en pratique, restent en place. Le "
            "redémarrage de l'étape 3, lui, est sans risque : contrairement à "
            "celui du démon Docker (règle de rotation des logs), il ne touche "
            "qu'à la journalisation, aucun autre service n'est interrompu.",
            LIGNE_JOURNALD_MAXUSE,
        )
    return ResultatRegle(diagnostic.CONFORME,
                         f"journal systemd raisonnable ({lisible})")


# ============================================================================
#                    DOMAINE 3 — CERTIFICATS ET EXPOSITION
# ============================================================================
def _commandes_certificats(contexte: dict) -> list[str]:
    return [diagnostic.build_enddate_cmd(d) for d in (contexte.get("domaines") or [])]


def _juger_certificats(sorties, contexte) -> ResultatRegle:
    domaines = list(contexte.get("domaines") or [])
    if not domaines:
        # Aucune découverte automatique : pas d'API NPM (hors périmètre, cf.
        # PLAN). Sans domaine déclaré, la règle ne s'applique pas — ce n'est
        # surtout pas une erreur.
        return ResultatRegle(
            diagnostic.NON_APPLICABLE,
            "aucun domaine déclaré",
            "Ajoutez les domaines à surveiller dans la colonne de gauche. Ils "
            "sont enregistrés localement, pour ce serveur uniquement.",
        )
    maintenant = contexte.get("maintenant")
    lignes, verdicts = [], []
    for domaine, sortie in zip(domaines, sorties):
        if not sortie.abouti:
            lignes.append(f"• {domaine} : injoignable en HTTPS")
            verdicts.append(diagnostic.NON_APPLICABLE)
            continue
        jours = diagnostic.jours_restants(
            diagnostic.parse_enddate(sortie.stdout), maintenant
        )
        verdict = diagnostic.verdict_certificat(jours)
        verdicts.append(verdict)
        if jours is None:
            lignes.append(f"• {domaine} : date d'expiration illisible")
        elif jours < 0:
            lignes.append(f"• {domaine} : EXPIRÉ depuis {abs(jours)} jour(s)")
        else:
            lignes.append(f"• {domaine} : {jours} jour(s) restants")
    detail = "\n".join(lignes)
    if diagnostic.PROBLEME in verdicts:
        pire = diagnostic.PROBLEME
        resume = "un certificat au moins expire dans moins de " \
                 f"{diagnostic.CERT_JOURS_PROBLEME} jours (ou est déjà expiré)"
        detail += (
            "\n\nCe que ça veut dire concrètement : le renouvellement "
            "automatique de NPM a déjà échoué au moins une fois. Ouvrez NPM, "
            "l'onglet SSL du Proxy Host concerné, et lancez « Renew now ». Si "
            "ça échoue à nouveau, vérifiez dans l'ordre : que le port 80 est "
            "bien accessible depuis Internet vers ce domaine (Let's Encrypt en "
            "a besoin pour valider), que le DNS pointe toujours vers votre IP, "
            "et que vous n'avez pas atteint le quota hebdomadaire de "
            "Let's Encrypt pour ce domaine."
        )
    elif diagnostic.A_AMELIORER in verdicts:
        pire = diagnostic.A_AMELIORER
        resume = f"un certificat expire dans moins de " \
                 f"{diagnostic.CERT_JOURS_AVERTISSEMENT} jours"
        detail += (
            "\n\nUn certificat se renouvelle normalement 30 jours avant son "
            "terme : en dessous de ce seuil, c'est encore probablement normal, "
            "mais si l'échéance approche vraiment, ouvrez NPM et vérifiez "
            "l'onglet SSL du Proxy Host concerné."
        )
    elif diagnostic.CONFORME in verdicts:
        pire = diagnostic.CONFORME
        resume = f"les {len(domaines)} certificats sont valides plus de " \
                 f"{diagnostic.CERT_JOURS_AVERTISSEMENT} jours"
    else:
        pire = diagnostic.NON_APPLICABLE
        resume = "aucun domaine n'a pu être interrogé"
    return ResultatRegle(pire, resume, detail)


def _commandes_accessibilite(contexte: dict) -> list[str]:
    return [diagnostic.build_http_status_cmd(d)
            for d in (contexte.get("domaines") or [])]


def _juger_accessibilite(sorties, contexte) -> ResultatRegle:
    domaines = list(contexte.get("domaines") or [])
    if not domaines:
        # Même parti pris que `certificats` : aucune découverte automatique (pas
        # d'API NPM, cf. PLAN). Sans domaine déclaré, la règle ne s'applique pas.
        return ResultatRegle(
            diagnostic.NON_APPLICABLE,
            "aucun domaine déclaré",
            "Ajoutez les domaines à surveiller dans la colonne de gauche — les "
            "mêmes que pour les certificats. Ils restent enregistrés localement, "
            "pour ce serveur uniquement.",
        )
    lignes, verdicts = [], []
    for domaine, sortie in zip(domaines, sorties):
        if not sortie.abouti:
            # La commande elle-même n'a pas pu être lancée (curl absent, pas de
            # fixture…) : indéterminé, jamais « problème ».
            lignes.append(f"• {domaine} : vérification impossible")
            verdicts.append(diagnostic.NON_APPLICABLE)
            continue
        statut = diagnostic.parse_http_status(sortie.stdout)
        verdict = diagnostic.verdict_accessibilite(statut.code, statut.erreur_curl)
        verdicts.append(verdict)
        temps = f" en {statut.temps:.1f} s" if statut.temps is not None else ""
        if statut.erreur_curl:
            lignes.append(f"• {domaine} : injoignable depuis le serveur — "
                          f"{diagnostic.message_curl(statut.erreur_curl)}")
        elif verdict == diagnostic.PROBLEME:
            lignes.append(f"• {domaine} : erreur {statut.code} du serveur"
                          f" (le proxy répond, l'application non){temps}")
        elif verdict == diagnostic.A_AMELIORER:
            lignes.append(f"• {domaine} : réponse {statut.code} à la racine{temps}")
        elif statut.code in (401, 403):
            lignes.append(f"• {domaine} : répond ({statut.code}, "
                          f"protégé par authentification){temps}")
        else:
            lignes.append(f"• {domaine} : répond ({statut.code}){temps}")
    detail = "\n".join(lignes)
    if diagnostic.PROBLEME in verdicts:
        resume = "un service au moins renvoie une erreur (le proxy répond, pas l'appli)"
        detail += (
            "\n\nUne « erreur 5xx » veut dire que NGINX Proxy Manager a bien "
            "répondu mais que le conteneur derrière est en panne ou en train de "
            "redémarrer : regardez son état dans le Tableau de bord et ses "
            "journaux dans la page Logs. C'est précisément le cas qu'aucune autre "
            "vérification ne voit — le conteneur peut être « en cours "
            "d'exécution » et le certificat valide pendant que l'application "
            "renvoie un 502."
        )
        return ResultatRegle(diagnostic.PROBLEME, resume, detail)
    if diagnostic.A_AMELIORER in verdicts:
        resume = "un service répond par une erreur à la racine"
        detail += (
            "\n\nUne erreur 4xx à la racine (souvent un 404) est parfois tout à "
            "fait normale : certaines applications ne servent rien sur `/` et "
            "attendent un chemin précis. Vérifiez dans un navigateur que le "
            "service s'ouvre comme prévu ; si oui, il n'y a rien à corriger."
        )
        return ResultatRegle(diagnostic.A_AMELIORER, resume, detail)
    if diagnostic.CONFORME in verdicts:
        return ResultatRegle(
            diagnostic.CONFORME,
            f"les {len(domaines)} services répondent correctement", detail)
    # Ne reste que des « injoignable » : on ne conclut pas depuis le serveur.
    detail += (
        "\n\nAucun domaine n'a pu être atteint DEPUIS LE SERVEUR. Ce n'est pas "
        "forcément une panne : beaucoup de box ne renvoient pas vers l'intérieur "
        "une requête visant leur propre IP publique (absence de « NAT "
        "hairpin »), auquel cas vos services restent parfaitement joignables "
        "pour vos visiteurs. Pour trancher, ouvrez les domaines dans un "
        "navigateur depuis un autre réseau (partage de connexion du téléphone), "
        "ou laissez Uptime Kuma les surveiller en continu."
    )
    return ResultatRegle(diagnostic.NON_APPLICABLE,
                         "aucun service n'a pu être interrogé depuis le serveur",
                         detail)


def _juger_ports_exposes(sorties, _contexte) -> ResultatRegle:
    if len(sorties) < 2 or not all(s.abouti for s in sorties):
        return _indetermine("le croisement des ports n'a pas pu être fait")
    publies = diagnostic.parse_ports_publies(sorties[0].stdout)
    if diagnostic.ufw_inactif(sorties[1].stdout):
        return ResultatRegle(
            diagnostic.PROBLEME,
            "le pare-feu UFW est inactif",
            "UFW répond « Status: inactive » : aucune de ses règles ne protège "
            "actuellement le serveur. Réactivez-le seulement après avoir "
            "vérifié qu'une règle autorise le port SSH utilisé, sinon vous "
            "risquez de perdre l'accès distant.",
        )
    ouverts = diagnostic.parse_ufw_ports(sorties[1].stdout)
    orphelins = [p for p in ouverts if p not in publies]
    proxy_present = 80 in publies and 443 in publies
    directs = [p for p in publies if p not in (80, 81, 443)] if proxy_present else []
    lignes = []
    if orphelins:
        # L'exemple porte le PREMIER port réellement orphelin : une commande
        # qu'on peut recopier telle quelle vaut mieux qu'un `<port>` à
        # remplacer, surtout quand il y a une dizaine de règles à traiter.
        exemple = orphelins[0]
        lignes.append(
            "Ports ouverts dans UFW sans conteneur derrière : "
            + ", ".join(str(p) for p in orphelins)
            + ".\nCe sont le plus souvent des règles oubliées après la "
              "suppression d'un service. Elles n'exposent rien aujourd'hui, "
              "mais elles exposeront le prochain service qui prendra ce port.\n\n"
              "1. VÉRIFIER AVANT DE SUPPRIMER. Cette règle ne connaît que "
              "Docker : un port ouvert pour un logiciel installé directement "
              "sur Ubuntu apparaît ici alors qu'il est parfaitement légitime. "
              "Regardez, port par port, ce qui écoute vraiment :\n"
              f"   `sudo ss -lntp | grep :{exemple}`\n"
              "   Aucune ligne en retour = plus rien derrière, la règle peut "
              "partir. Une ligne = un service s'en sert, gardez-la. À "
              "l'inverse, un conteneur Docker n'a jamais eu besoin de cette "
              "règle UFW pour être joignable (c'est tout le sujet du point "
              "suivant) : la supprimer ne coupera aucun service Docker.\n"
              "   Ne supprimez JAMAIS la règle de votre port SSH (22, ou celui "
              "que vous avez choisi) : si la politique par défaut d'UFW est "
              "« deny », vous perdez l'accès au serveur dans la seconde, y "
              "compris depuis cette application.\n\n"
              "2. SUPPRIMER. Deux façons, et la seconde vaut mieux dès qu'il y "
              "a plusieurs règles à retirer :\n"
              "   • par numéro : `sudo ufw status numbered` affiche un numéro "
              "en tête de chaque ligne, puis `sudo ufw delete <numéro>`. "
              "Attention, les numéros se décalent à chaque suppression — "
              "relancez `status numbered` entre chacune, ou supprimez du plus "
              "grand numéro vers le plus petit ;\n"
              f"   • par règle : `sudo ufw delete allow {exemple}/tcp`. On "
              "décrit la règle au lieu de la pointer : aucun numéro à suivre, "
              "et la variante IPv6 s'en va avec — UFW crée toujours les deux, "
              "c'est pourquoi la liste numérotée paraît deux fois trop longue. "
              "La règle doit être décrite comme elle a été créée : si UFW "
              f"répond « Could not delete non-existent rule », essayez sans le "
              f"`/tcp` (`sudo ufw delete allow {exemple}`).\n"
              "   Dans les deux cas, UFW demande confirmation "
              "(« Proceed with operation (y|n)? ») : répondez `y`.\n\n"
              "3. CONTRÔLER : `sudo ufw status numbered`, puis relancez "
              "l'audit."
        )
    if directs:
        lignes.append(
            "Ports publiés sur toutes les interfaces alors qu'un reverse proxy "
            "est en place (80 et 443 publiés) : "
            + ", ".join(str(p) for p in directs)
            + ".\nCes services sont joignables en direct, sans passer par le "
              "proxy — donc sans HTTPS ni journalisation : depuis tout le "
              "réseau local, et depuis Internet si votre box redirige ce "
              "port.\n\n"
              "Le réflexe naturel — fermer le port dans UFW — NE MARCHE PAS "
              "ici : Docker place ses propres règles avant celles du pare-feu, "
              "et un port publié reste joignable malgré un `ufw deny`. La "
              "seule fermeture qui tienne se fait dans le `compose.yaml` du "
              "service (Dockge) : remplacez par exemple `\"8080:8080\"` par "
              "`\"127.0.0.1:8080:8080\"`, ce qui réserve le service à la "
              "machine elle-même, donc au proxy. Si un service n'a besoin que "
              "du proxy et de rien d'autre, vous pouvez même retirer "
              "complètement sa section `ports:` — NPM le joint par le réseau "
              "Docker, sans aucune publication.\n\n"
              "Puis recréez le conteneur : `docker compose up -d` depuis le "
              "dossier de la stack, ou « Déployer » dans Dockge. Comme pour la "
              "politique de redémarrage, un simple redémarrage ne suffit "
              "pas — la publication des ports est figée à la création du "
              "conteneur. Contrôlez enfin avec "
              "`docker ps --format '{{.Names}}\\t{{.Ports}}'` : le port doit "
              "désormais s'afficher `127.0.0.1:8080->8080/tcp` et non "
              "`0.0.0.0:8080->8080/tcp`."
        )
    if not lignes:
        return ResultatRegle(diagnostic.CONFORME,
                             "aucun port ouvert sans service, aucune exposition inutile")
    return ResultatRegle(
        diagnostic.A_AMELIORER,
        f"{len(orphelins)} règle(s) UFW orpheline(s), "
        f"{len(directs)} service(s) exposé(s) hors du proxy",
        "\n\n".join(lignes),
    )


def _juger_ssh_durci(sorties, _contexte) -> ResultatRegle:
    sortie = _premiere(sorties)
    if sortie is None or not sortie.abouti:
        return _indetermine("la configuration SSH n'a pas pu être lue")
    reglages = diagnostic.parse_sshd_config(sortie.stdout)
    if not reglages:
        return _indetermine("aucune directive SSH lisible")
    ecarts, lignes = [], []
    root = reglages.get("permitrootlogin", "")
    mdp = reglages.get("passwordauthentication", "")
    port = reglages.get("port", "22")
    lignes.append(f"• PermitRootLogin : {root or 'non déclaré (défaut : prohibit-password)'}")
    lignes.append(f"• PasswordAuthentication : {mdp or 'non déclaré (défaut : yes)'}")
    lignes.append(f"• Port : {port}")
    if root == "yes":
        ecarts.append("la connexion root par mot de passe est autorisée")
    if mdp in ("", "yes"):
        ecarts.append("l'authentification par mot de passe est active")
    rappel = (
        "\n\nCette règle est en LECTURE SEULE et le restera : modifier "
        "`sshd_config` depuis l'application est le meilleur moyen de perdre "
        "l'accès au serveur. Le parcours « Base saine » (Installation & guides) "
        "le fait dans le bon ordre, avec ses gardes anti-verrouillage — clé "
        "testée par une vraie connexion AVANT de couper le mot de passe."
    )
    if not ecarts:
        return ResultatRegle(diagnostic.CONFORME,
                             "accès SSH durci (pas de root, pas de mot de passe)",
                             "\n".join(lignes) + rappel)
    return ResultatRegle(
        diagnostic.A_AMELIORER,
        "; ".join(ecarts),
        "\n".join(lignes) + rappel,
    )


def _juger_porte_de_secours(sorties, contexte) -> ResultatRegle:
    """Brique 66 : y a-t-il un accès qui survivrait à la perte de ce PC ?

    ``portes = clés autorisées dont ce PC n'a pas le fichier + (1 si le mot de
    passe SSH est encore actif)``. Les empreintes des clés locales arrivent par
    le **contexte** (`empreintes_locales`), alimenté par `modules/audit.py` —
    jamais une lecture de fichier ici. Le détail NOMME les fichiers de clé que
    ce PC détient, puis LISTE les empreintes autorisées inconnues sans jamais
    les qualifier : une clé que ce PC ne détient pas peut être une porte de
    secours à soi, une vieille clé oubliée, ou celle de quelqu'un d'autre — la
    règle demande « tu les reconnais ? », elle ne tranche pas.
    """
    if len(sorties) < 2:
        return _indetermine("les accès de secours n'ont pas pu être lus")
    liste, sshd = sorties[0], sorties[1]
    if not liste.abouti:
        return _indetermine("le fichier `authorized_keys` n'a pas pu être lu")
    if not sshd.abouti:
        return _indetermine("la configuration SSH n'a pas pu être lue")

    cles = cles_ssh.parser_authorized_keys(liste.stdout)
    connues = dict(contexte.get("empreintes_locales") or {})
    inconnues = [c for c in cles if c.reconnue and c.empreinte not in connues]

    reglages = diagnostic.parse_sshd_config(sshd.stdout)
    mdp_actif = reglages.get("passwordauthentication", "") in ("", "yes")
    portes = len(inconnues) + (1 if mdp_actif else 0)

    detenues = sorted(set(connues.values()))
    tenu = (
        "Clés privées détenues par ce PC :\n"
        + "\n".join(f"• {chemin}" for chemin in detenues) + "\n\n"
        if detenues else
        "Ce PC ne détient aucun fichier de clé privée pour ce profil.\n\n"
    )

    lignes = []
    if mdp_actif:
        lignes.append(
            "• L'authentification SSH par mot de passe est ENCORE active : un "
            "autre appareil peut se connecter sans dépendre d'un fichier de "
            "clé de ce PC. (Le parcours « Base saine » la coupe — quand elle le "
            "sera, il faudra une clé de secours ailleurs.)"
        )
    for cle in inconnues:
        nom = cle.commentaire or cle.type_cle or "clé sans nom"
        lignes.append(
            f"• Clé autorisée « {nom} » ({cle.empreinte}) : ce PC n'en détient "
            "pas le fichier privé."
        )
    if inconnues:
        lignes.append(
            "\nLes clés ci-dessus, ce PC ne les a pas. Ce peut être une clé de "
            "secours rangée ailleurs (le but), mais aussi une vieille clé "
            "oubliée ou celle de quelqu'un d'autre : ouvrez la page Sécurité et "
            "vérifiez que vous les reconnaissez toutes."
        )
    renvoi = (
        "\nCette règle n'a AUCUN geste — comme « configuration SSH », et pour "
        "la même raison : la parade se joue en plusieurs temps et hors du "
        "serveur. Page Sécurité → « Créer une clé de secours… » : elle génère "
        "une paire, l'autorise, teste une vraie connexion, puis vous fait sortir "
        "la clé de ce PC."
    )

    if portes >= 1:
        return ResultatRegle(
            diagnostic.CONFORME,
            f"{portes} accès ne dépend(ent) pas de ce PC",
            (tenu + "\n".join(lignes) + "\n" + renvoi).strip(),
        )
    return ResultatRegle(
        diagnostic.A_AMELIORER,
        "tout l'accès à ce serveur tient sur ce PC",
        tenu
        + "Si ce PC est perdu, volé ou détruit, il n'y a plus aucun moyen "
        "d'entrer sur ce serveur : le mot de passe SSH est coupé et toutes les "
        "clés autorisées ont leur fichier privé ici, nulle part ailleurs. La "
        "réplication hors-site, elle aussi, se joint avec une clé de ce même "
        "PC — le sinistre qui emporte la machine emporte les deux accès.\n\n"
        "Une porte de secours, c'est un accès qui survit à la perte de cette "
        "machine :\n"
        "• une clé de secours rangée ailleurs (clé USB à part, gestionnaire "
        "de mots de passe) ;\n"
        "• une clé depuis un second appareil (page Sécurité → « Ajouter une "
        "clé… »)."
        + renvoi,
    )


# ============================================================================
#                   DOMAINE 4 — SAUVEGARDES ET MISES À JOUR
# ============================================================================
def _commandes_sauvegardes(contexte: dict) -> list[str]:
    dossier = contexte.get("backup_dir") or "/srv/backups"
    # Sans `| sort -rn` (brique 73) : le code retour d'un pipeline est celui
    # de `sort`, toujours 0 — un dossier refusé à `find` rendait donc un
    # listing amputé jugé comme complet, et la règle annonçait « AUCUNE
    # archive trouvée » pour une source qui en avait une. Sans pipe, le code
    # est celui de `find` et le juge répond « indéterminé » (`abouti`) :
    # mieux vaut ne pas savoir que se tromper. `_parse_listing` ne dépend pas
    # de l'ordre. `lost+found` (root 700 sur un disque ext4) est élagué, sinon
    # un disque formaté par l'appli rendait la règle toujours « indéterminée ».
    return [
        f"find {shlex.quote(dossier)} -maxdepth 2 {ELAGUER_LOST_FOUND} "
        f"-type f -printf '%T@|%s|%p\\n'",
        # Une source peut n'être sauvegardée que par le coffre hors site.
        fraicheur_sauvegarde.build_lire_envois_cmd(),
    ]


def _parse_listing(sortie: str) -> list[tuple[float, str]]:
    """`mtime|taille|chemin` → (mtime, chemin). Lignes illisibles ignorées.

    Écrit ici plutôt qu'importé de `modules/backups.py` : l'audit lit le travail
    des autres briques par les modules `core/`, jamais par une page — coupler
    deux pages pour six lignes de parsing serait un mauvais échange.
    """
    entrees = []
    for ligne in (sortie or "").splitlines():
        morceaux = ligne.strip().split("|", 2)
        if len(morceaux) != 3:
            continue
        try:
            entrees.append((float(morceaux[0]), morceaux[2].strip()))
        except ValueError:
            continue
    return entrees


def _archive_appartient_source(chemin: str, source_id: str,
                                backup_dir: str) -> bool:
    """Associe une archive à une source sans correspondance par sous-chaîne."""
    chemin_normalise = posixpath.normpath(chemin or "")
    racine = posixpath.normpath(backup_dir or "/srv/backups")
    source = (source_id or "").strip().lower()
    if not source:
        return False

    try:
        relatif = posixpath.relpath(chemin_normalise, racine)
    except ValueError:
        return False
    morceaux = [m.lower() for m in relatif.split("/") if m not in ("", ".")]
    if not morceaux or morceaux[0] == "..":
        return False
    # Format actuel : <backup_dir>/<id-source>/<paquet>.gsbackup.
    if len(morceaux) >= 2 and morceaux[0] == source:
        return True
    # Compatibilité avec les anciennes archives directement à la racine, sans
    # laisser « app » emprunter la sauvegarde de « myapp ».
    nom = morceaux[-1]
    return nom.startswith(source + "_") or nom.startswith(source + "-")


def _juger_sauvegardes_recentes(sorties, contexte) -> ResultatRegle:
    sources = [s for s in contexte.get("sources") or []
               if fraicheur_sauvegarde.a_juger(getattr(s, "id", ""), s)]
    if not sources:
        return ResultatRegle(
            diagnostic.NON_APPLICABLE,
            "aucune source de sauvegarde déclarée",
            "Déclarez vos applications dans la page « Sauvegardes », section "
            "« Sources de sauvegarde » : c'est ce registre que cette règle "
            "relit pour savoir quoi vérifier.",
        )
    sortie = _premiere(sorties)
    if sortie is None or not sortie.abouti:
        return _indetermine("le dossier de sauvegardes n'a pas pu être listé")
    entrees = _parse_listing(sortie.stdout)
    maintenant = (contexte.get("maintenant") or datetime.now()).timestamp()
    rappel = int(contexte.get("backup_warn_days") or 7)
    jours_programmes = contexte.get("jours_programmes")
    # Coffre illisible ou absent : seules les archives locales comptent.
    envois = sorties[1] if len(sorties) > 1 else None
    etat_coffre = (coffre_etat.lire_etat(envois.stdout)
                   if envois is not None and envois.abouti else None)
    lignes, verdicts = [], []
    retard_local = retard_coffre = False   # quel conseil donner
    backup_dir = str(contexte.get("backup_dir") or "/srv/backups")
    for source in sources:
        cle = (getattr(source, "id", "") or "").lower()
        libelle = getattr(source, "libelle", cle) or cle
        # Seuls les paquets COMPLETS comptent (relecture du 21/12/2026) : le
        # morceau d'une nuit ratée ou un paquet partiel fait à la main ne
        # rendent pas une application « à jour ».
        recents = [
            m for m, chemin in entrees
            if cle and _archive_appartient_source(chemin, cle, backup_dir)
            and backup_manifest.est_paquet_complet(posixpath.basename(chemin), cle)
        ]
        dernier = max(recents) if recents else None
        seuil = fraicheur_sauvegarde.seuil_jours(source, rappel, jours_programmes)
        # Même règle que le bandeau du Tableau de bord.
        fraicheur = fraicheur_sauvegarde.juger(
            source, cle, dernier, maintenant, seuil, etat_coffre)
        if fraicheur.niveau != "ok":
            retard_coffre = retard_coffre or fraicheur.coffre
            # Sauvegardée par le coffre seulement : rien à chercher côté local.
            retard_local = retard_local or dernier is not None or not fraicheur.coffre
        if fraicheur.niveau == "danger":
            lignes.append(f"• {libelle} : AUCUNE archive trouvée")
            verdicts.append(diagnostic.PROBLEME)
            continue
        lignes.append(f"• {libelle} : {fraicheur.detail}")
        if fraicheur.niveau == "ok":
            verdicts.append(diagnostic.CONFORME)
        elif fraicheur.grave:
            verdicts.append(diagnostic.PROBLEME)
        else:
            verdicts.append(diagnostic.A_AMELIORER)
    detail = ("\n".join(lignes) + "\n\nC'est toujours UNE source qui est "
              "oubliée, pas toutes.")
    if retard_coffre:
        detail += (
            "\n\nPour une application envoyée au coffre : ouvrez la page « Coffre "
            "hors-site ». Elle dit si le dernier envoi a réussi, et « Envoyer "
            "maintenant » le relance."
        )
    if diagnostic.PROBLEME in verdicts:
        manquantes = verdicts.count(diagnostic.PROBLEME)
        detail += "" if not retard_local else (
            "\n\nPour une source sans aucune archive : ouvrez la page "
            "« Sauvegardes », onglet « Automatisation & rotation », et vérifiez que sa sauvegarde automatique est "
            "bien activée pour ce serveur — un script qui échoue en silence "
            "depuis des semaines est la cause la plus fréquente. Lancez "
            "ensuite une sauvegarde manuelle depuis la page « Sauvegardes » : "
            "si elle échoue aussi, l'erreur affichée dira pourquoi."
        )
        return ResultatRegle(diagnostic.PROBLEME,
                             f"{manquantes} source(s) sans sauvegarde récente", detail)
    if diagnostic.A_AMELIORER in verdicts:
        detail += "" if not retard_local else (
            "\n\nSi l'écart se creuse au fil des audits, vérifiez d'abord la "
            "page « Sauvegardes », onglet « Automatisation & rotation » : une sauvegarde automatique désactivée ou "
            "en échec silencieux laisse l'ancienne archive en place, ce qui "
            "peut passer pour un simple retard."
        )
        return ResultatRegle(diagnostic.A_AMELIORER,
                             "des sauvegardes sont en retard", detail)
    return ResultatRegle(diagnostic.CONFORME,
                         f"les {len(sources)} sources sont à jour de sauvegarde", detail)


def _commandes_couverture_sauvegardes(_contexte: dict) -> list[str]:
    return [couverture_sauvegarde.CMD_DOCKER_PS]


def _juger_couverture_sauvegardes(sorties, contexte) -> ResultatRegle:
    """Brique 53 : complémentaire de `sauvegardes_recentes`, pas un doublon.

    Celle-là relit la FRAÎCHEUR des sources déjà déclarées ; celle-ci vérifie
    leur EXISTENCE, pour les applications dont le catalogue connaît déjà une
    recette (brique 47) — jamais de détection Docker générique (voir
    `couverture_sauvegarde.py`).

    Brique 65 : la règle regarde aussi dans l'autre sens (`sources_orphelines`),
    parce que c'est elle qui explique un symptôme que `sauvegardes_recentes`
    ne peut que constater — une source éternellement périmée dont
    l'application a en réalité été retirée. Un manque reste prioritaire (des
    données non sauvegardées passent avant une sauvegarde inutile), donc les
    orphelines s'ajoutent au détail plutôt que de changer le verdict.
    """
    sortie = _premiere(sorties)
    if sortie is None or not sortie.abouti:
        return _indetermine("la liste des conteneurs n'a pas pu être lue")
    sources = list(contexte.get("sources") or [])
    manques, couvertes = couverture_sauvegarde.calculer_couverture(sortie.stdout, sources)
    orphelines = couverture_sauvegarde.sources_orphelines(sortie.stdout, sources)
    detail_orphelines = ""
    if orphelines:
        noms = "\n".join(f"• {s.libelle or s.id}" for s in orphelines)
        detail_orphelines = (
            f"\n\nDans l'autre sens, {len(orphelines)} source(s) déclarée(s) n'ont "
            f"plus aucun conteneur sur ce serveur :\n{noms}\n\nChaque exécution de "
            "la sauvegarde échoue sur elles, et la règle « sauvegardes récentes » "
            "les comptera indéfiniment comme périmées. Si ces applications ont été "
            "retirées volontairement, l'onglet « Couverture » propose de retirer "
            "leur déclaration."
        )
    if manques:
        lignes = "\n".join(f"• {spec.libelle}" for spec in manques)
        return ResultatRegle(
            diagnostic.PROBLEME,
            f"{len(manques)} application(s) installée(s) sans aucune sauvegarde déclarée",
            f"{lignes}\n\nCes applications tournent sur le serveur mais n'ont "
            "aucune source déclarée : la sauvegarde automatique, même activée, ne "
            "les couvre pas. Ouvrez la page « Sauvegardes » → onglet "
            "« Couverture » : elle propose, pour chacune, de la configurer à la "
            "main ou de la déclarer automatiquement avec la recette déjà connue "
            "du catalogue." + detail_orphelines,
        )
    if orphelines:
        # Pas un trou de sauvegarde (rien n'est en danger), mais une sauvegarde
        # qui échoue chaque nuit pour rien et un verdict « périmée » impossible
        # à corriger autrement : à améliorer, pas à ignorer.
        return ResultatRegle(
            diagnostic.A_AMELIORER,
            f"{len(orphelines)} source(s) déclarée(s) dont l'application n'existe plus",
            detail_orphelines.lstrip(),
        )
    if not couvertes:
        return ResultatRegle(
            diagnostic.NON_APPLICABLE,
            "aucune application connue du catalogue n'est installée",
        )
    return ResultatRegle(
        diagnostic.CONFORME,
        f"les {len(couvertes)} application(s) connue(s) du catalogue sont couvertes",
    )


def _juger_restauration_testee(_sorties, contexte) -> ResultatRegle:
    """Lit la date du dernier test dans l'HISTORIQUE (brique 24).

    C'était la seule inconnue du chantier : la brique 20 ne stocke nulle part la
    date de son dernier test de restauration. Elle écrit en revanche un
    événement d'historique à chaque test — c'est donc la source de vérité, et
    elle a le bon goût d'être déjà persistante et déjà par profil.
    """
    dernier = contexte.get("dernier_test_restauration")
    if dernier is None:
        return ResultatRegle(
            diagnostic.A_AMELIORER,
            "aucun test de restauration enregistré",
            "Une sauvegarde jamais testée n'est qu'une intention : rien ne "
            "prouve qu'elle se relit, ni qu'elle contient ce qu'on croit. La "
            "page Restauration sait le vérifier dans un environnement jetable, "
            "sans toucher au service en production.",
        )
    maintenant = contexte.get("maintenant") or datetime.now()
    jours = (maintenant.date() - dernier.date()).days
    date = dernier.strftime("%d/%m/%Y")
    if jours > RESTAURATION_JOURS:
        return ResultatRegle(
            diagnostic.A_AMELIORER,
            f"dernier test de restauration le {date}, il y a {jours} jours",
            f"Au-delà de {RESTAURATION_MOIS} mois, refaites-en un : le format "
            "des dumps, les versions d'images et le contenu des volumes ont "
            "changé entre-temps.",
        )
    return ResultatRegle(diagnostic.CONFORME,
                         f"restauration testée le {date} (il y a {jours} jours)")


def _juger_images_a_jour(_sorties, contexte) -> ResultatRegle:
    """Réutilise la détection de la brique 05, sans la refaire.

    Le décompte est calculé par la page avec `core/updates.py` (les mêmes
    commandes et le même `compare_digests` que la page Mises à jour) et déposé
    dans le contexte. Refaire ici une seconde détection, qui divergerait de la
    première au premier changement, aurait été le pire des deux mondes.
    """
    nombre = contexte.get("maj_disponibles")
    if nombre is None:
        return ResultatRegle(
            diagnostic.NON_APPLICABLE,
            "la détection des mises à jour n'a pas abouti",
            "Ouvrez la page « Mises à jour » : c'est elle qui porte la "
            "comparaison des empreintes d'images, et elle donne le détail par "
            "stack.",
        )
    if nombre == 0:
        return ResultatRegle(diagnostic.CONFORME,
                             "toutes les images sont à jour")
    return ResultatRegle(
        diagnostic.A_AMELIORER,
        f"{nombre} image(s) ont une mise à jour disponible",
        "Une image en retard n'est pas une panne, mais c'est là que vivent les "
        "correctifs de sécurité. Le détail par stack, et la mise à jour "
        "elle-même, sont sur la page « Mises à jour ».",
    )


def _smart_active(contexte: dict) -> bool:
    """Clé de profil `smart_check_enabled` (vraie par défaut, sans profil)."""
    config = contexte.get("config")
    lire = getattr(config, "get", None)
    if not callable(lire):
        return True
    valeur = lire("smart_check_enabled")
    return True if valeur is None else bool(valeur)


def _commandes_disques_sains(contexte: dict) -> list[str]:
    """La lecture de la page Santé, mot pour mot (déjà préfixée `sudo`)."""
    return [smart.build_etat_cmd()] if _smart_active(contexte) else []


def _juger_disques_sains(sorties, contexte) -> ResultatRegle:
    """État physique des disques : le pire des disques LISIBLES.

    Rien de lisible (outil absent, machine virtuelle, droits root manquants,
    boîtier USB muet) n'est jamais un problème : c'est « non applicable », avec
    la raison. Un disque illisible ne vaut jamais « sain ».
    """
    if not _smart_active(contexte):
        return ResultatRegle(diagnostic.NON_APPLICABLE,
                             "vérification désactivée pour ce serveur")
    sortie = _premiere(sorties)
    if sortie is None or (not sortie.abouti and "@@" not in sortie.stdout):
        return _indetermine("la lecture de l'état des disques n'a pas abouti")
    etat = smart.parse_etat(sortie.stdout)
    if etat.outil_absent:
        return ResultatRegle(
            diagnostic.NON_APPLICABLE,
            "smartmontools n'est pas installé",
            "Sans smartmontools, l'état physique des disques ne peut pas être "
            "lu. Il s'installe avec la commande ci-dessous, à taper dans un "
            "terminal du serveur.",
            correction=smart.COMMANDE_INSTALLATION,
        )
    if not etat.lisibles:
        if etat.virtualise:
            return ResultatRegle(diagnostic.NON_APPLICABLE,
                                 "machine virtuelle", smart.PHRASE_VM)
        return ResultatRegle(
            diagnostic.NON_APPLICABLE,
            "aucun disque lisible",
            "Aucun disque n'a rendu son état. Sans le mot de passe sudo, la "
            "lecture est refusée ; certains boîtiers USB ne transmettent pas "
            "ces informations.",
        )
    lignes = [f"{d.nom} : {smart.verdict_disque(d)}" for d in etat.disques]
    detail = "\n".join(lignes) + "\n\n" + smart.PHRASE_PRUDENCE
    niveau = smart.niveau_global(etat)
    if niveau == "danger":
        verdict = diagnostic.PROBLEME
    elif niveau == "warning":
        verdict = diagnostic.A_AMELIORER
    else:
        verdict = diagnostic.CONFORME
    return ResultatRegle(verdict, smart.resume_court(etat), detail)


# ============================================================================
#                                 LES RÈGLES
# ============================================================================
REGLES: tuple[Regle, ...] = (
    # ---------------------------------------- résistance aux redémarrages
    Regle(
        regle_id="restart_policy",
        domaine=DOMAINE_REDEMARRAGE,
        libelle="Chaque conteneur a une politique de redémarrage",
        pourquoi=(
            "Un conteneur créé sans `restart:` vaut « no » : après une coupure de "
            "courant ou un simple redémarrage du démon Docker, il ne revient PAS — "
            "et personne ne le découvre avant la panne, parce que tout allait bien "
            "tant que la machine ne s'était pas arrêtée. Les trois valeurs utiles : "
            "« no » ne relance jamais ; « always » relance toujours, y compris un "
            "conteneur que vous aviez arrêté volontairement ; « unless-stopped » "
            "relance après un redémarrage mais respecte un arrêt volontaire — c'est "
            "le bon défaut pour un serveur domestique. C'est LE réglage qui provoque "
            "les pannes du samedi soir."
        ),
        commandes=lambda _c: [diagnostic.build_restart_policies_cmd()],
        juge=_juger_restart_policy,
    ),
    Regle(
        regle_id="docker_enabled",
        domaine=DOMAINE_REDEMARRAGE,
        libelle="Le démon Docker démarre-t-il au boot ?",
        pourquoi=(
            "Une évidence… qui manque sur beaucoup de serveurs installés à la main, "
            "parce que le démon a été démarré une fois avec `systemctl start` et que "
            "personne n'a pensé au `enable` qui va avec. Tant que la machine ne "
            "redémarre pas, rien ne le signale. Le jour d'une coupure de courant, le "
            "serveur revient en ligne, répond au ping, accepte le SSH — et aucun "
            "service ne tourne. La politique de redémarrage des conteneurs n'y peut "
            "rien : c'est le moteur qui manque, pas les conteneurs."
        ),
        commandes=lambda _c: [diagnostic.build_is_enabled_cmd("docker")],
        juge=_juger_docker_enabled,
        geste_id="activer_docker_boot",
    ),
    Regle(
        regle_id="stacks_au_boot",
        domaine=DOMAINE_REDEMARRAGE,
        libelle="Les stacks déclarées sont-elles toutes lancées ?",
        pourquoi=(
            "Compare les dossiers de compose présents sur le disque aux projets que "
            "Docker considère comme actifs. L'écart entre les deux, ce sont les "
            "stacks qui existent mais ne tournent pas. Une stack tombée lors d'un "
            "redémarrage, ou jamais relancée après une mise à jour interrompue, "
            "passe inaperçue pendant des mois : rien ne la réclame, aucune alerte "
            "n'existe pour un service qu'on n'utilise qu'occasionnellement. On s'en "
            "aperçoit le jour où l'on en a besoin, ce qui est exactement le mauvais "
            "moment."
        ),
        commandes=lambda c: [
            diagnostic.build_compose_ls_cmd(),
            f"find {JETON_STACKS} -maxdepth 2 -name 'compose.y*ml'",
        ],
        juge=_juger_stacks_au_boot,
    ),
    # ------------------------------------------------ hygiène du disque
    Regle(
        regle_id="log_rotation",
        domaine=DOMAINE_DISQUE,
        libelle="Rotation des logs Docker",
        pourquoi=(
            "Sans `log-opts` dans `/etc/docker/daemon.json`, chaque conteneur écrit "
            "un fichier `-json.log` qui grossit sans AUCUNE limite. Un conteneur "
            "bavard — un reverse proxy qui journalise chaque requête, une "
            "application en mode debug oubliée — suffit à remplir un disque en "
            "quelques mois, sans que rien ne prévienne. C'est la cause numéro un du "
            "« / » qui se remplit tout seul sur un serveur où personne n'a rien "
            "changé. Trois lignes de configuration règlent le problème "
            "définitivement, pour tous les conteneurs à la fois."
        ),
        commandes=lambda _c: [diagnostic.build_daemon_json_cmd()],
        juge=_juger_log_rotation,
        geste_id="ecrire_daemon_json",
    ),
    Regle(
        regle_id="logs_volumineux",
        domaine=DOMAINE_DISQUE,
        libelle="Fichiers de log de conteneurs volumineux",
        pourquoi=(
            "Mesure ce que les `-json.log` occupent réellement, du plus gros au plus "
            "petit. C'est le constat immédiat qui accompagne la règle précédente : "
            "la rotation dit si le problème peut se reproduire, cette règle-ci dit "
            "s'il a déjà eu lieu. Le chemin de chaque fichier contient "
            "l'identifiant du conteneur, ce qui permet de savoir lequel est bavard. "
            "La correction se fait avec `truncate` et jamais avec `rm` : le fichier "
            "doit rester en place, Docker écrit dedans et ne le recréera pas."
        ),
        commandes=lambda _c: [diagnostic.build_du_logs_docker_cmd()],
        juge=_juger_logs_volumineux,
        geste_id="vider_log_conteneur",
    ),
    Regle(
        regle_id="croissance_disque",
        domaine=DOMAINE_DISQUE,
        libelle="Tendance d'occupation du disque",
        pourquoi=(
            "Compare l'occupation actuelle à celle relevée au précédent audit, "
            "mémorisée localement pour ce serveur. Un pourcentage instantané ne dit "
            "rien : 70 % peut être une situation stable depuis deux ans ou l'avant-"
            "veille d'une panne. Ce qui informe, c'est la pente — « +4 points depuis "
            "le 12/07 » permet d'agir des semaines avant que le disque ne soit "
            "plein, au moment où l'on a encore le choix de ce qu'on supprime. C'est "
            "la seule règle de cette page qui ne peut rien dire la première fois "
            "qu'on la lance."
        ),
        commandes=lambda _c: [diagnostic.build_df_cmd()],
        juge=_juger_croissance_disque,
    ),
    Regle(
        regle_id="taille_des_services",
        domaine=DOMAINE_DISQUE,
        libelle="Taille de chaque service",
        pourquoi=(
            "La règle ci-dessus dit que le disque se remplit ; celle-ci dit par quoi. "
            "Sans ce grain-là, on découvre le problème au moment où plus rien ne "
            "démarre, et on n'a alors plus le temps de choisir ce qu'on supprime — on "
            "supprime ce qu'on trouve. Un service qui grossit sans qu'on le regarde, "
            "c'est presque toujours la même poignée de coupables : la médiathèque d'un "
            "site, les fichiers d'un drive, les enregistrements d'une caméra. Deux "
            "informations ici : le CLASSEMENT (qui est gros aujourd'hui) et la TENDANCE "
            "(qui grossit d'un audit à l'autre). Déclarez un seuil pour qu'un service "
            "précis passe au rouge quand il dépasse ce que vous lui aviez accordé — "
            "l'application ne bloque aucun envoi pour autant : elle prévient, elle "
            "n'interdit pas."
        ),
        commandes=lambda c: [
            diagnostic.build_du_services_cmd(c.get("stacks_dir") or "/opt/stacks")
        ],
        juge=_juger_taille_des_services,
    ),
    Regle(
        regle_id="journal_systemd",
        domaine=DOMAINE_DISQUE,
        libelle="Taille du journal systemd",
        pourquoi=(
            "Le même piège que les logs Docker, en beaucoup moins connu : le journal "
            "de systemd conserve tout ce que le système et les services écrivent, et "
            "en l'absence de `SystemMaxUse=` dans `/etc/systemd/journald.conf`, il "
            "s'autorise jusqu'à 10 % du système de fichiers. Sur un disque de 500 Go, "
            "cela fait 50 Go de journaux que personne ne lira jamais. Une seule ligne "
            "de configuration borne l'affaire définitivement, et les journaux "
            "récents — les seuls qui servent — restent accessibles. Attention "
            "toutefois : cette ligne ne vaut que pour l'avenir. Elle ne rend pas la "
            "place déjà prise, ce qui surprend tout le monde la première fois — la "
            "marche à suivre ci-dessous traite les deux moitiés du problème."
        ),
        commandes=lambda _c: [
            diagnostic.build_journal_usage_cmd(),
            diagnostic.build_journald_conf_cmd(),
        ],
        juge=_juger_journal_systemd,
    ),
    Regle(
        regle_id="disques_sains",
        domaine=DOMAINE_DISQUE,
        libelle="État physique des disques",
        pourquoi=(
            "Les autres règles de ce domaine surveillent le REMPLISSAGE du disque ; "
            "celle-ci regarde son USURE. Un disque plein se vide, un disque qui meurt "
            "emporte les données — et le disque de sauvegarde vieillit comme les "
            "autres. Avant de lâcher, un disque prévient souvent : il met de côté des "
            "zones abîmées, signale des lectures ratées, ou annonce lui-même une "
            "panne. Si personne ne lui pose la question, ces signes passent inaperçus "
            "jusqu'au jour où le serveur ne démarre plus ou où une sauvegarde se "
            "révèle illisible. On ne juge que sur les quelques indicateurs qui se "
            "lisent de la même façon chez tous les fabricants."
        ),
        commandes=_commandes_disques_sains,
        juge=_juger_disques_sains,
    ),
    # ------------------------------------------ certificats et exposition
    Regle(
        regle_id="certificats",
        domaine=DOMAINE_EXPOSITION,
        libelle="Expiration des certificats TLS",
        pourquoi=(
            "NGINX Proxy Manager (NPM) renouvelle les certificats Let's Encrypt tout "
            "seul, et cela marche très bien — jusqu'au jour où le renouvellement "
            "échoue silencieusement. Pour délivrer un certificat, Let's Encrypt doit "
            "d'abord vérifier que vous possédez bien le domaine : il contacte votre "
            "serveur sur le port 80 au moment du renouvellement. Si ce port a été "
            "refermé entre-temps (un changement de règle pare-feu), si le DNS du "
            "domaine ne pointe plus vers votre IP, ou si le quota hebdomadaire de "
            "renouvellements est atteint, l'opération échoue — et rien ne prévient. "
            "On l'apprend par un navigateur qui affiche un avertissement de sécurité "
            "en pleine page, et par des applications mobiles qui refusent de se "
            "connecter sans rien expliquer. Un certificat se renouvelle 30 jours "
            "avant son terme : en deçà de trois semaines, quelque chose a déjà "
            "échoué au moins une fois."
        ),
        commandes=_commandes_certificats,
        juge=_juger_certificats,
    ),
    Regle(
        regle_id="accessibilite_services",
        domaine=DOMAINE_EXPOSITION,
        libelle="Les services publiés répondent-ils vraiment ?",
        pourquoi=(
            "Toutes les autres vérifications de cette page regardent un "
            "INTERMÉDIAIRE, jamais le service lui-même. Le Tableau de bord dit "
            "qu'un conteneur est « en cours d'exécution » — mais un conteneur "
            "peut tourner pendant que l'application à l'intérieur renvoie une "
            "erreur. La règle des certificats dit que le TLS est valide — mais "
            "NGINX Proxy Manager termine le chiffrement lui-même, donc le "
            "certificat reste parfaitement bon même quand le conteneur derrière "
            "renvoie un « 502 Bad Gateway ». La règle des ports dit qu'une porte "
            "est ouverte — pas que quelqu'un répond derrière.\n\n"
            "Résultat : un service peut être en panne pour tous vos visiteurs "
            "alors que la page d'audit est au vert partout. Cette règle est la "
            "seule qui envoie une vraie requête HTTPS à chaque domaine déclaré "
            "et lit le code de réponse. Elle distingue trois situations : le "
            "service répond normalement ; le proxy répond mais l'application "
            "derrière est en erreur (5xx) — le conteneur est à relancer ou à "
            "regarder de plus près ; ou aucune réponse depuis le serveur, ce qui "
            "ne prouve rien (souvent la box qui ne renvoie pas vers l'intérieur "
            "une requête sur son IP publique) et reste donc « non applicable ». "
            "C'est une photographie à l'instant du test, prise depuis le serveur "
            "lui-même : pour une surveillance continue depuis l'extérieur et avec "
            "alerte, c'est le rôle d'Uptime Kuma, complémentaire de cette règle."
        ),
        commandes=_commandes_accessibilite,
        juge=_juger_accessibilite,
    ),
    Regle(
        regle_id="ports_exposes",
        domaine=DOMAINE_EXPOSITION,
        libelle="Ports ouverts et services derrière",
        pourquoi=(
            "Deux vérifications distinctes, l'une sur le pare-feu, l'autre sur "
            "Docker.\n\n"
            "La première regarde les portes ouvertes qui ne servent plus. Vous "
            "installez une application, vous ouvrez son port dans le pare-feu "
            "(UFW) pour qu'elle soit joignable. Plus tard, vous la supprimez ou "
            "la déplacez — la règle UFW, elle, reste. Rien ne l'utilise "
            "aujourd'hui, donc rien ne se voit. Le jour où une nouvelle "
            "application prend ce même port, elle hérite d'une porte déjà "
            "grande ouverte, sans que vous vous en souveniez.\n\n"
            "La seconde regarde COMMENT un service publie son port. Dans un "
            "`compose.yaml`, deux écritures très proches ont un effet très "
            "différent : `\"8080:8080\"` rend le service joignable depuis "
            "n'importe où — et, contrairement à ce que tout le monde suppose, "
            "SANS que le pare-feu ait son mot à dire. C'est le piège le plus "
            "coûteux de Docker : en publiant un port, Docker écrit lui-même "
            "ses règles de routage, et elles sont consultées AVANT celles "
            "d'UFW. Un `sudo ufw deny 8080` ne referme donc pas un port publié "
            "par un conteneur, il donne seulement l'impression de l'avoir "
            "fait — `ufw status` affiche une belle règle qui ne s'applique "
            "jamais. C'est ce que Docker appelle publier sur `0.0.0.0`, "
            "c'est-à-dire sur toutes les interfaces réseau de la machine. "
            "`\"127.0.0.1:8080:8080\"` réserve le service à la machine "
            "elle-même : seul un logiciel qui tourne dessus peut l'atteindre. "
            "C'est justement le rôle de NGINX Proxy Manager (NPM) : il reçoit "
            "les visiteurs en HTTPS sur le port 443, puis les redirige en "
            "interne vers l'application. Si l'application est AUSSI publiée en "
            "`0.0.0.0`, n'importe qui peut la joindre directement en "
            "contournant NPM — donc sans le chiffrement HTTPS qu'il assure, et "
            "sans que ses journaux d'accès n'en gardent la moindre trace."
        ),
        commandes=lambda _c: [
            "docker ps --format '{{.Ports}}'",
            "sudo ufw status numbered",
        ],
        juge=_juger_ports_exposes,
    ),
    Regle(
        regle_id="ssh_durci",
        domaine=DOMAINE_EXPOSITION,
        libelle="Points clés de la configuration SSH",
        pourquoi=(
            "Relit deux réglages qui comptent vraiment, et un troisième affiché "
            "pour information. `PermitRootLogin` et `PasswordAuthentication` "
            "d'abord : un serveur qui accepte une connexion par mot de passe se "
            "fait essayer des milliers de combinaisons par jour par des robots ; "
            "avec `PermitRootLogin yes`, l'une de ces tentatives finit "
            "statistiquement par aboutir, et elle donne alors tous les droits. "
            "`Port` est montré à titre indicatif seulement — changer le port SSH "
            "ne bloque personne de déterminé, ça réduit juste le bruit des robots "
            "qui scannent le port 22 par défaut, donc la règle ne le juge pas. "
            "Cette règle est en LECTURE SEULE et n'a aucun geste, volontairement : "
            "modifier `sshd_config` depuis l'application est le meilleur moyen de "
            "perdre l'accès au serveur. Le parcours « Base saine » le fait dans le "
            "bon ordre, avec ses gardes anti-verrouillage."
        ),
        commandes=lambda _c: [CMD_GREP_SSHD],
        juge=_juger_ssh_durci,
    ),
    Regle(
        regle_id="porte_de_secours",
        domaine=DOMAINE_EXPOSITION,
        libelle="Un accès qui ne dépend pas de ce PC ?",
        pourquoi=(
            "Le parcours « Base saine » coupe l'authentification SSH par mot de "
            "passe — c'est la bonne pratique. À partir de là, la clé privée est "
            "le SEUL accès au serveur, et elle vit sur ce PC, en un exemplaire. "
            "Un profil porte même jusqu'à QUATRE clés sur ce PC : la "
            "connexion principale, les deux cibles de l'assistant "
            "d'installation et le déverrouillage LUKS distant. Si ce PC est "
            "perdu, volé ou détruit, et qu'aucune autre clé n'est autorisée "
            "ailleurs, il n'y a plus aucun moyen d'entrer sur le serveur. "
            "(L'envoi vers un second serveur de sauvegarde, lui, continue : "
            "sa clé vit sur le serveur, pas sur ce PC.) Cette règle compte les « portes de secours » : une clé "
            "autorisée dont ce PC n'a pas le fichier, ou le mot de passe SSH "
            "encore actif. Zéro porte, c'est tout l'accès qui tient sur un "
            "seul objet."
        ),
        commandes=lambda _c: [
            cles_ssh.commande_liste(cles_ssh.CIBLE_COMPTE),
            CMD_GREP_SSHD,
        ],
        juge=_juger_porte_de_secours,
    ),
    # ---------------------------------------- sauvegardes et mises à jour
    Regle(
        regle_id="sauvegardes_recentes",
        domaine=DOMAINE_SAUVEGARDES,
        libelle="Chaque source a-t-elle une sauvegarde récente ?",
        pourquoi=(
            "Reprend les sources déclarées dans la page « Sauvegardes » et cherche, "
            "pour chacune, l'archive la plus récente présente sur le serveur, ou à "
            "défaut son dernier envoi réussi au coffre hors site. Une sauvegarde "
            "automatique est jugée sur ses jours programmés, avec un jour de marge. "
            "Le cas à repérer : une source qui n'est plus sauvegardée depuis "
            "trois mois parce que son conteneur a été renommé et que le script échoue en "
            "silence. C'est toujours UNE source qui est oubliée, jamais toutes : "
            "seul le détail par source le montre, et c'est exactement celle qu'on "
            "voudra restaurer."
        ),
        commandes=_commandes_sauvegardes,
        juge=_juger_sauvegardes_recentes,
    ),
    Regle(
        regle_id="couverture_sauvegardes",
        domaine=DOMAINE_SAUVEGARDES,
        libelle="La sauvegarde et les applications installées correspondent-elles ?",
        pourquoi=(
            "Compare les conteneurs présents sur le serveur aux sources "
            "déclarées, pour les applications dont un parcours d'installation "
            "connaît déjà une recette de sauvegarde (liste à jour dans "
            "`couverture_sauvegarde.specs_connues`). Une installation faite "
            "en dehors de l'assistant, ou une déclaration "
            "sautée volontairement à l'époque, laisse une application "
            "tourner sans qu'aucune sauvegarde — manuelle ou automatique — ne "
            "la couvre jamais : le jour où son conteneur ou son volume est "
            "perdu, rien n'existe pour le restaurer. La règle "
            "« sauvegardes récentes » ne le voit pas : elle ne regarde QUE "
            "les sources déjà déclarées, jamais celles qui manquent.\n\n"
            "La comparaison va dans les deux sens : une source déclarée dont "
            "plus aucun conteneur n'existe est signalée elle aussi. C'est ce "
            "que laisse derrière lui le retrait d'une application — la "
            "sauvegarde continue d'essayer chaque nuit, échoue, et « sauvegardes "
            "récentes » vire au rouge sans jamais pouvoir être satisfaite."
        ),
        commandes=_commandes_couverture_sauvegardes,
        juge=_juger_couverture_sauvegardes,
    ),
    Regle(
        regle_id="restauration_testee",
        domaine=DOMAINE_SAUVEGARDES,
        libelle="Date du dernier test de restauration",
        pourquoi=(
            "Une sauvegarde jamais testée n'est qu'une intention. Rien ne prouve "
            "qu'elle se relit, qu'elle contient ce qu'on croit, ni que la procédure "
            "de restauration fonctionne encore — les versions d'images changent, les "
            "formats de dump évoluent, un volume oublié dans le périmètre ne se "
            "remarque qu'au moment où il manque. La page Restauration sait faire ce "
            "test dans un environnement jetable, sans toucher au service en "
            "production. Au-delà de six mois, la question se repose."
        ),
        commandes=_aucune,
        juge=_juger_restauration_testee,
    ),
    Regle(
        regle_id="images_a_jour",
        domaine=DOMAINE_SAUVEGARDES,
        libelle="Images avec une mise à jour disponible",
        pourquoi=(
            "Compte les images dont l'empreinte publiée sur le registre diffère de "
            "celle installée localement, en réutilisant exactement la détection de "
            "la page « Mises à jour » plutôt qu'une seconde implémentation qui "
            "divergerait au premier changement. Une image en retard n'est pas une "
            "panne et ne demande aucune urgence — mais c'est là que vivent les "
            "correctifs de sécurité, et un serveur exposé sur Internet qui n'a pas "
            "été mis à jour depuis un an accumule des failles connues et "
            "publiquement documentées."
        ),
        commandes=_aucune,
        juge=_juger_images_a_jour,
    ),
)


# ============================================================================
#                                  GESTES
# ============================================================================
# Trois seulement, et c'est voulu : les autres règles se corrigent dans un
# fichier que l'utilisateur maintient (compose, sshd_config), et les écrire à
# sa place serait une écriture silencieuse. L'application AFFICHE alors la
# ligne exacte à ajouter.
#
# `ecrire_daemon_json` reprend le motif d'écriture distante sûre de
# `core/fail2ban.py` — sauvegarde `.bak`, écriture d'un `.tmp`, validation par
# `python3 -m json.tool`, `mv` atomique, restauration de la sauvegarde si le
# fichier produit est invalide. Le script lui-même vit dans `core/diagnostic.py`
# (`build_daemon_json_ecrire_cmd`), partagé avec l'étape `rotation_logs` du
# parcours « Docker + applis » (14) : une seule version à faire vivre.

GESTES: tuple[Geste, ...] = (
    Geste(
        geste_id="activer_docker_boot",
        libelle="Activer Docker au démarrage",
        commande="sudo systemctl enable docker",
        explication=(
            "Demande à systemd de lancer le démon Docker à chaque démarrage de la "
            "machine. Le geste est immédiat et sans effet sur les conteneurs en "
            "cours : rien n'est arrêté, rien n'est redémarré. Ce que ça NE répare "
            "PAS : les conteneurs dont la politique de redémarrage vaut « no » ne "
            "reviendront toujours pas — Docker démarrera, eux non. Traitez aussi la "
            "règle « politique de redémarrage » pour que le serveur revienne "
            "vraiment complet après une coupure."
        ),
    ),
    Geste(
        geste_id="ecrire_daemon_json",
        libelle="Configurer la rotation des logs Docker",
        commande=diagnostic.build_daemon_json_ecrire_cmd(),
        explication=(
            "Écrit `log-opts` (max-size 10m, max-file 3) dans "
            "`/etc/docker/daemon.json` en CONSERVANT les clés déjà présentes : "
            "sauvegarde horodatée, fichier temporaire, validation JSON, puis "
            "déplacement atomique. Si le résultat est invalide, rien n'est "
            "remplacé.\n\n"
            "DEUX AVERTISSEMENTS, dans cet ordre. La rotation ne s'appliquera "
            "qu'aux conteneurs RECRÉÉS après coup — les fichiers actuels ne "
            "rétrécissent pas tout seuls (voir « fichiers de log volumineux »). Et "
            "la configuration ne prend effet qu'au redémarrage du démon Docker, qui "
            "COUPE tous les conteneurs : ceux dont la politique de redémarrage "
            "n'est pas « always » ou « unless-stopped » resteront à terre. Corrigez "
            "donc la règle « politique de redémarrage » AVANT de redémarrer le "
            "démon.\n\n"
            "Ce geste écrit le fichier, RIEN DE PLUS : il ne redémarre pas le "
            "démon, volontairement — c'est à vous de choisir le moment, puisque "
            "c'est ce redémarrage qui coupe les conteneurs. Quand vous serez "
            "prêt : `sudo systemctl restart docker`, puis "
            "`docker compose up -d --force-recreate` sur chaque stack. Ce que "
            "ça NE répare PAS : la place déjà consommée."
        ),
    ),
    Geste(
        geste_id="vider_log_conteneur",
        libelle="Vider un fichier de log",
        # `sudo` : les `-json.log` vivent sous /var/lib/docker, lisible et
        # inscriptible par root seul. Appartenir au groupe docker ne suffit pas.
        commande="sudo truncate -s 0 __CHEMIN_LOG__",
        explication=(
            "Remet à zéro le fichier `-json.log` choisi sans le supprimer — Docker "
            "continue d'écrire dedans, ce qu'une suppression casserait. La place est "
            "libérée immédiatement, sans redémarrer le conteneur ni interrompre le "
            "service. Ce que ça NE répare PAS : le fichier repoussera exactement "
            "pareil tant que la rotation n'est pas configurée (règle « rotation des "
            "logs Docker »). Vous perdez l'historique des logs de ce conteneur — "
            "vérifiez d'abord que vous n'y cherchiez rien."
        ),
    ),
)

# Jeton du geste `vider_log_conteneur` : le chemin est choisi dans la liste des
# fichiers volumineux remontés par la règle, jamais saisi à la main.
JETON_CHEMIN_LOG = "__CHEMIN_LOG__"
_CHEMIN_LOG_DOCKER = re.compile(
    r"^/var/lib/docker/containers/(?P<id>[0-9a-f]{64})/"
    r"(?P=id)-json\.log$",
    re.IGNORECASE,
)


def commande_geste(geste_: Geste, chemin_log: str = "") -> str:
    """Résout les paramètres d'un geste après validation stricte."""
    commande = geste_.commande
    if JETON_CHEMIN_LOG not in commande:
        return commande
    chemin = posixpath.normpath((chemin_log or "").strip())
    if not _CHEMIN_LOG_DOCKER.fullmatch(chemin):
        raise ValueError("chemin de log Docker invalide")
    return commande.replace(JETON_CHEMIN_LOG, shlex.quote(chemin))


# ============================================================================
#                                  ACCÈS
# ============================================================================
def regle(regle_id: str) -> Regle | None:
    """La règle d'identifiant donné, ou None."""
    for item in REGLES:
        if item.regle_id == regle_id:
            return item
    return None


def geste(geste_id: str) -> Geste | None:
    """Le geste d'identifiant donné, ou None."""
    for item in GESTES:
        if item.geste_id == geste_id:
            return item
    return None


def regles_du_domaine(domaine: str) -> list[Regle]:
    """Les règles d'un domaine, dans l'ordre de déclaration."""
    return [r for r in REGLES if r.domaine == domaine]


def domaines_presents() -> list[str]:
    """Domaines réellement portés par des règles, dans l'ordre d'affichage."""
    return [d for d in DOMAINES if regles_du_domaine(d)]


def contexte(config=None, *, domaines=None, sources=None, maintenant=None,
             occupation_precedente=None, date_occupation_lisible="",
             dernier_test_restauration=None, maj_disponibles=None,
             empreintes_locales=None, seuils=None, tailles_precedentes=None,
             date_tailles_lisible="") -> dict:
    """Table passée aux constructeurs de commandes et aux juges.

    Rassemble en un seul endroit tout ce que les règles lisent hors du serveur :
    données locales du profil (domaines, occupation précédente), registre des
    sources (brique 17), historique (brique 24), détection des mises à jour
    (brique 05) et empreintes des clés privées de ce PC (brique 66,
    `{empreinte: chemin}`). Les règles n'accèdent jamais à un fichier
    elles-mêmes.
    """
    backup_dir = "/srv/backups"
    stacks_dir = "/opt/stacks"
    warn = 7
    jours_programmes = None
    if config is not None:
        lire = getattr(config, "get", None)
        if callable(lire):
            # Stockage effectif (brique 10) — jamais `backup_dir` brut : sur un
            # profil dont la destination est un disque externe, ce dernier ne
            # bouge pas quand `crypt_mount` change, et l'audit chercherait des
            # archives dans un dossier que plus rien n'écrit.
            backup_dir = str(destination_sauvegarde(config).dir or backup_dir)
            stacks_dir = str(config.get("stacks_dir") or stacks_dir)
            try:
                warn = int(config.get("backup_warn_days") or warn)
            except (TypeError, ValueError):
                warn = 7
            jours_programmes = fraicheur_sauvegarde.jours_programmes(config)
    return {
        "config": config,
        "backup_dir": backup_dir,
        "stacks_dir": stacks_dir,
        "backup_warn_days": warn,
        "jours_programmes": jours_programmes,
        "domaines": list(domaines or []),
        "sources": list(sources or []),
        "maintenant": maintenant or datetime.now(),
        "occupation_precedente": dict(occupation_precedente or {}),
        "date_occupation_lisible": date_occupation_lisible,
        "dernier_test_restauration": dernier_test_restauration,
        "maj_disponibles": maj_disponibles,
        "empreintes_locales": dict(empreintes_locales or {}),
        # Brique 71 — seuils déclarés et tailles du précédent audit.
        "seuils": dict(seuils or {}),
        "tailles_precedentes": dict(tailles_precedentes or {}),
        "date_tailles_lisible": date_tailles_lisible,
    }


def jetons(contexte_: dict) -> dict[str, str]:
    """Substitution des jetons de chemin dans les commandes des règles."""
    return {
        JETON_STACKS: shlex.quote(str(contexte_.get("stacks_dir") or "/opt/stacks")),
        JETON_BACKUP: shlex.quote(str(contexte_.get("backup_dir") or "/srv/backups")),
    }
