"""tests/test_postgresql_tunnel.py — accès distant à la base du parcours « postgresql ».

Tests de DONNÉES (aucun Qt). Les garde-fous globaux (un seul `sudo` par commande,
aucune commande interdite, complétude fake) sont déjà appliqués à ce parcours par
`tests/test_parcours.py`. Ici on verrouille ce qui fait la **sûreté du tunnel** :
un compte sans shell, une clé qui n'ouvre qu'un port, un rôle en lecture seule.

Ces invariants sont muets à l'exécution : rien, en `--fake` comme sur le vrai
serveur, ne signalera qu'un `restrict` a disparu de la ligne de clé. D'où ces
tests — c'est le seul filet.
"""
from __future__ import annotations

import re
import shlex
from types import SimpleNamespace

from core.parcours import DeroulementParcours, Etat, charger_parcours, est_en_place
from core.parcours_fake import FakeParcoursSsh
import modules.installation as installation
from modules.installation import (
    CIBLE_CLE_TUNNEL,
    InstallationPage,
    construire_depot_cle_tunnel,
)
from parcours.postgresql import (
    COMPTE_TUNNEL,
    NOM_CLE_TUNNEL_CLIENT,
    OPTIONS_CLE_TUNNEL,
    _COMPOSE_POSTGRES,
)
from conftest import stream_synchrone

_charge = charger_parcours("postgresql")
assert _charge is not None, "le parcours postgresql doit se charger"
PARCOURS, FAKE_ETAT, FAKE_CHECKS = _charge
_ETAPES = {e.etape_id: e for e in PARCOURS.etapes}

_BLOC_TUNNEL = ("compte_tunnel", "cle_tunnel", "sshd_tunnel", "role_consultation", "essai_tunnel")


def _shells(etape_id: str) -> list[str]:
    return [c.shell for c in _ETAPES[etape_id].commandes]


def _tout(etape_id: str) -> str:
    """Check, commandes et vérification d'une étape, en un seul texte."""
    etape = _ETAPES[etape_id]
    return "\n".join([etape.check or "", etape.verification or ""] + _shells(etape_id))


# ============================================================================
#                            STRUCTURE DU PARCOURS
# ============================================================================
# (L'ordre des neuf étapes est verrouillé par `test_postgresql_parcours.py`.)
def test_le_bloc_dacces_distant_est_optionnel():
    """Déployer la base ne doit jamais obliger à ouvrir un accès distant."""
    for etape_id in _BLOC_TUNNEL:
        assert _ETAPES[etape_id].optionnelle is True, etape_id


# ============================================================================
#         INVARIANT N°1 : LA BASE N'EST JOIGNABLE QUE PAR LE TUNNEL
# ============================================================================
def test_le_compose_ne_publie_que_sur_localhost():
    """Un port publié sur 0.0.0.0 passerait AU-DESSUS d'ufw (règles Docker)."""
    assert "127.0.0.1:5432:5432" in _COMPOSE_POSTGRES
    assert not re.search(r"^\s*- 5432:5432\s*$", _COMPOSE_POSTGRES, re.MULTILINE)


def test_le_jalon_replica_pointe_vers_le_tunnel_sans_rouvrir_le_port():
    """Le réplica passe par un tunnel SSH : le primaire NE se ré-expose PAS."""
    texte = _ETAPES["jalon_replica"].explication
    assert "tunnel" in texte.lower()
    assert "127.0.0.1" in texte
    # On ne doit plus jamais demander de republier le port sur le réseau.
    assert "- 5432:5432" not in texte


# ============================================================================
#          INVARIANT N°2 : LE COMPTE NE SAIT FAIRE QUE LE TUNNEL
# ============================================================================
def test_le_compte_na_ni_shell_ni_mot_de_passe():
    commandes = "\n".join(_shells("compte_tunnel"))
    assert "--shell /usr/sbin/nologin" in commandes
    assert "passwd --lock" in commandes
    # Le check ne se contente pas de l'existence du compte : il exige le nologin.
    assert "nologin" in (_ETAPES["compte_tunnel"].check or "")


def test_la_creation_du_compte_est_rejouable():
    """`useradd` sur un compte existant sort en erreur : le garde en tête l'évite."""
    creation = next(s for s in _shells("compte_tunnel") if "useradd" in s)
    assert re.search(rf"id -u {COMPTE_TUNNEL} .*\|\|.*useradd", creation)


def test_le_dossier_ssh_est_en_700():
    """sshd refuse une clé dans un dossier trop permissif — sans rien expliquer."""
    assert any("install -d -m 700" in s for s in _shells("compte_tunnel"))


# ============================================================================
#            INVARIANT N°3 : LA CLÉ N'OUVRE QU'UN SEUL PORT
# ============================================================================
def test_les_options_de_cle_ferment_tout_puis_rouvrent_un_port():
    assert OPTIONS_CLE_TUNNEL.startswith("restrict,")
    assert "port-forwarding" in OPTIONS_CLE_TUNNEL
    assert 'permitopen="127.0.0.1:5432"' in OPTIONS_CLE_TUNNEL
    # Aucune option qui rendrait la clé bavarde (le `restrict` les couvre, mais
    # une réouverture explicite passerait, elle, silencieusement).
    for interdite in ("agent-forwarding", "pty", "X11-forwarding", "command="):
        assert interdite not in OPTIONS_CLE_TUNNEL


def test_le_check_de_la_cle_verifie_la_restriction_pas_la_presence():
    """Une clé déposée SANS ses options ne doit pas faire virer l'étape au vert."""
    check = _ETAPES["cle_tunnel"].check or ""
    assert 'permitopen="127[.]0[.]0[.]1:5432"' in check
    assert check.rstrip("'").endswith(f" {NOM_CLE_TUNNEL_CLIENT}$' /home/{COMPTE_TUNNEL}/.ssh/authorized_keys")
    assert f"/home/{COMPTE_TUNNEL}/.ssh/authorized_keys" in check


def test_la_cle_est_une_action_locale_qui_requiert_le_compte():
    etape = _ETAPES["cle_tunnel"]
    assert etape.type == "speciale"
    assert etape.action_id == "installer_cle_tunnel"
    assert "compte_tunnel" in etape.requiert


# ============================================================================
#        INVARIANT N°4 : LE DROP-IN SSHD NE DÉBORDE PAS SUR LE SERVEUR
# ============================================================================
def test_le_bloc_match_est_referme():
    """Sans `Match all`, tout `sshd_config` tomberait dans le bloc du compte."""
    ecriture = _shells("sshd_tunnel")[0]
    assert f"Match User {COMPTE_TUNNEL}" in ecriture
    assert ecriture.index("Match User") < ecriture.index("Match all")
    assert ecriture.rstrip().endswith(("91-pgtunnel.conf\"", "91-pgtunnel.conf'"))


def test_le_drop_in_restreint_bien_la_redirection():
    ecriture = _shells("sshd_tunnel")[0]
    for reglage in (
        "AllowTcpForwarding local",
        "PermitOpen 127.0.0.1:5432",
        "PermitTTY no",
        "X11Forwarding no",
        "AllowAgentForwarding no",
    ):
        assert reglage in ecriture, reglage


def test_sshd_valide_avant_de_recharger():
    """Une config invalide rechargée, et plus personne n'entre sur le serveur."""
    commandes = _shells("sshd_tunnel")
    i_test = next(i for i, s in enumerate(commandes) if re.search(r"\bsshd -t\b", s))
    i_reload = next(i for i, s in enumerate(commandes) if "reload ssh" in s)
    assert i_test < i_reload


def test_le_verrou_sshd_vient_apres_la_cle():
    # Sans fenêtre (02/01/2027) : `sshd -t` contrôle la syntaxe avant le
    # rechargement, et la vérification relit la règle.
    etape = _ETAPES["sshd_tunnel"]
    assert etape.sensible is False and etape.verification
    assert set(etape.requiert) == {"compte_tunnel", "cle_tunnel"}


def test_aucun_here_document_dans_le_bloc_tunnel():
    """`sudo -S` lit son mot de passe sur stdin : un heredoc le lui volerait."""
    for etape_id in _BLOC_TUNNEL:
        assert "<<" not in _tout(etape_id), etape_id


# ============================================================================
#      INVARIANT N°5 : LE RÔLE POSTGRES EST VRAIMENT EN LECTURE SEULE
# ============================================================================
def test_le_role_na_aucun_privilege_dadministration():
    # La requête voyage sur l'entrée standard de psql (13/10/2026).
    creation = _ETAPES["role_consultation"].commandes[0].entree
    for interdit in ("NOSUPERUSER", "NOCREATEDB", "NOCREATEROLE"):
        assert interdit in creation, interdit
    assert "SUPERUSER" not in creation.replace("NOSUPERUSER", "")


def test_le_role_ne_recoit_que_du_select():
    commandes = "\n".join(_shells("role_consultation"))
    assert "GRANT SELECT ON ALL TABLES" in commandes
    for ecriture in ("INSERT", "UPDATE", "DELETE", "TRUNCATE", "GRANT ALL"):
        assert ecriture not in commandes, ecriture


def test_le_role_voit_aussi_les_tables_futures():
    """Sans ALTER DEFAULT PRIVILEGES, toute table créée ensuite serait invisible."""
    commandes = "\n".join(_shells("role_consultation"))
    assert "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES" in commandes


def test_le_mot_de_passe_du_role_est_genere_et_passe_par_stdin():
    """Jamais de mot de passe en dur dans un parcours : `__ALEA__` par session.
    Et jamais dans la commande (13/10/2026) : il voyage dans la requête SQL,
    sur l'entrée standard de psql, donc ni au journal ni dans `ps`."""
    creation = _ETAPES["role_consultation"].commandes[0]
    assert "PASSWORD '__ALEA__'" in creation.entree
    assert "__ALEA__" not in creation.shell
    assert "docker exec -i " in creation.shell


# ============================================================================
#     LE DÉPÔT DE LA CLÉ (action de la page) — QUOTAGE, ET RIEN QU'EN PLUS
# ============================================================================
# `construire_depot_cle_tunnel` est une fonction pure de `modules/installation.py`
# (aucun widget instancié à l'import). Elle est ici parce que le quotage est le
# vrai risque : une ligne mal échappée n'échoue pas, elle écrit un
# `authorized_keys` silencieusement faux — donc une clé qui n'ouvre plus rien,
# ou pire, qui n'est plus restreinte.
def _ligne_type(commentaire: str = "poste de Marie") -> str:
    blob = "AAAAC3NzaC1lZDI1NTE5AAAAIL0e4h8pQ5vJ9hZ2sT1kX7mN3bV6cD8aF4gH2jK5lM0n"
    return f"{OPTIONS_CLE_TUNNEL} ssh-ed25519 {blob} {commentaire}"


def _arguments_printf(commande: str) -> list[str]:
    """Rejoue les deux niveaux de shell et rend les arguments vus par `printf`."""
    morceaux = shlex.split(commande)
    assert morceaux[:3] == ["sudo", "sh", "-c"], morceaux[:3]
    args = shlex.split(morceaux[3])
    debut = args.index("printf")
    return args[debut + 1:debut + 3]


def test_la_ligne_de_cle_traverse_les_deux_shells_intacte():
    """`permitopen="…"` porte des guillemets DOUBLES : ils doivent survivre."""
    ligne = _ligne_type()
    format_, argument = _arguments_printf(construire_depot_cle_tunnel(ligne))
    assert format_ == "%s\\n"
    assert argument == ligne


def test_le_quotage_resiste_a_une_apostrophe():
    """Ceinture : même si le commentaire n'était plus filtré en amont."""
    ligne = _ligne_type("poste d'Élise")
    _format, argument = _arguments_printf(construire_depot_cle_tunnel(ligne))
    assert argument == ligne


def test_le_depot_ajoute_sans_ecraser_et_ferme_les_droits():
    commande = construire_depot_cle_tunnel(_ligne_type())
    assert f">> {CIBLE_CLE_TUNNEL}" in commande
    assert f"> {CIBLE_CLE_TUNNEL}" not in commande.replace(f">> {CIBLE_CLE_TUNNEL}", "")
    assert "chmod 600" in commande
    assert f"chown {COMPTE_TUNNEL}:{COMPTE_TUNNEL}" in commande


def test_le_depot_vise_bien_le_compte_restreint():
    assert CIBLE_CLE_TUNNEL == f"/home/{COMPTE_TUNNEL}/.ssh/authorized_keys"
    # …et c'est exactement le fichier que le check de l'étape inspecte.
    assert CIBLE_CLE_TUNNEL in (_ETAPES["cle_tunnel"].check or "")


class _MoteurCleLocale:
    def __init__(self):
        self.jetons = {}
        self.sorties = []
        self.reussies = []
        self.echecs = []

    def definir_jeton(self, nom, valeur):
        self.jetons[nom] = valeur

    def emettre_sortie(self, etape_id, texte):
        self.sorties.append((etape_id, texte))

    def marquer_reussie(self, etape_id):
        self.reussies.append(etape_id)

    def marquer_echouee(self, etape_id, message):
        self.echecs.append((etape_id, message))


class _SshCleLocale:
    def __init__(self):
        self.marqueurs = []
        self.commandes = []

    def poser_marqueur(self, nom):
        self.marqueurs.append(nom)

    def run_async(self, commande, rappel, input_data=None):
        self.commandes.append((commande, input_data))
        rappel(SimpleNamespace(exit_code=0, stderr=""))


def _page_cle_tunnel(tmp_path, monkeypatch):
    """Page minimale : données du programme dans `tmp_path/programme`, dossier
    personnel des clés dans `tmp_path/.ssh/gestionnaire_serveur` — jamais le
    vrai `~/.ssh` du PC."""
    import types

    monkeypatch.setattr(installation, "dossier_donnees", lambda: str(tmp_path / "programme"))
    monkeypatch.setattr(installation, "dossier_cles_application",
                        lambda: str(tmp_path / ".ssh" / "gestionnaire_serveur"))
    page = SimpleNamespace(
        _fake=False,
        _ssh=_SshCleLocale(),
        _in_user=SimpleNamespace(text=lambda: "root"),
    )
    for nom in ("_dossier_cle_gestionnaire", "_chemin_cle_existante", "_chemin_cle_tunnel_client"):
        setattr(page, nom, types.MethodType(getattr(InstallationPage, nom), page))
    return page


def test_l_action_cree_pgtunnel_dans_le_dossier_des_cles_et_la_reutilise(
    tmp_path, monkeypatch,
):
    """Plus de chasse manuelle dans ~/.ssh : une paire dédiée et stable, dans
    `~/.ssh/gestionnaire_serveur` depuis le 27/12/2026."""
    page = _page_cle_tunnel(tmp_path, monkeypatch)
    etape = SimpleNamespace(etape_id="cle_tunnel")

    moteur1 = _MoteurCleLocale()
    InstallationPage._action_installer_cle_tunnel(page, moteur1, etape)

    privee = tmp_path / ".ssh" / "gestionnaire_serveur" / NOM_CLE_TUNNEL_CLIENT
    publique = privee.with_name(privee.name + ".pub")
    assert privee.is_file() and publique.is_file()
    assert not (tmp_path / "programme" / "cles").exists()
    contenu_initial = privee.read_bytes()
    assert moteur1.reussies == ["cle_tunnel"] and not moteur1.echecs
    assert moteur1.jetons["__CLE_TUNNEL_CLIENT__"] == privee.as_posix()
    sortie1 = "\n".join(texte for _etape, texte in moteur1.sorties)
    assert OPTIONS_CLE_TUNNEL in sortie1
    assert f"Clé « {NOM_CLE_TUNNEL_CLIENT} » autorisée" in sortie1

    moteur2 = _MoteurCleLocale()
    InstallationPage._action_installer_cle_tunnel(page, moteur2, etape)
    assert privee.read_bytes() == contenu_initial
    assert "réutilisée" in "\n".join(texte for _etape, texte in moteur2.sorties)


def test_une_cle_pgtunnel_ancienne_reste_dans_cles_du_programme(tmp_path, monkeypatch):
    """Une clé créée avant le 27/12/2026 dans `cles/` est réutilisée sur place :
    elle est déjà autorisée sur le serveur, la déplacer ou la doubler casserait
    l'essai du tunnel."""
    from core.cles_ssh import generer_paire_ed25519

    page = _page_cle_tunnel(tmp_path, monkeypatch)
    ancienne = tmp_path / "programme" / "cles" / NOM_CLE_TUNNEL_CLIENT
    generer_paire_ed25519(str(ancienne), NOM_CLE_TUNNEL_CLIENT)
    contenu = ancienne.read_bytes()

    moteur = _MoteurCleLocale()
    InstallationPage._action_installer_cle_tunnel(page, moteur, SimpleNamespace(etape_id="cle_tunnel"))

    assert ancienne.read_bytes() == contenu
    assert moteur.jetons["__CLE_TUNNEL_CLIENT__"] == ancienne.as_posix()
    assert not (tmp_path / ".ssh" / "gestionnaire_serveur" / NOM_CLE_TUNNEL_CLIENT).exists()


def test_la_commande_d_essai_protege_le_chemin_de_cle_avec_des_guillemets():
    texte = _ETAPES["essai_tunnel"].explication
    assert '-i "__CLE_TUNNEL_CLIENT__"' in texte


# ============================================================================
#              DÉROULEMENT COMPLET CONTRE LE FAKE À ÉTAT
# ============================================================================
class _SshSync:
    """Le fake à état du parcours, mais `run_async` synchrone (pas de boucle Qt)."""

    def __init__(self, fake):
        self._fake = fake

    def run(self, cmd, timeout=60, input_data=None):
        return self._fake.run(cmd, timeout, input_data)

    def run_async(self, cmd, on_done, timeout=60, input_data=None):
        on_done(self.run(cmd, timeout, input_data))

    def stream(self, cmd, input_data=None, interactif=False):
        resultat = self.run(cmd, input_data=input_data)
        return stream_synchrone(resultat.stdout, resultat.stderr, resultat.exit_code)

    def poser_marqueur(self, nom):
        self._fake.poser_marqueur(nom)


class _Config:
    def get(self, cle, defaut=None):
        return {"stacks_dir": "/opt/stacks", "backup_dir": "/srv/backups"}.get(cle, defaut)


def _derouler():
    ssh = _SshSync(FakeParcoursSsh(FAKE_ETAT, FAKE_CHECKS))
    moteur = DeroulementParcours(
        PARCOURS, ssh, _Config(), user="yannis", host="192.168.1.50",
        # L'action de la page, réduite à ce qu'elle fait en --fake.
        actions={
            "installer_cle_tunnel": lambda m, e: (
                ssh.poser_marqueur("tunnel_cle_ok"), m.marquer_reussie(e.etape_id)),
            # Clé du RÉPLICA, lue sur le second serveur puis déposée sur le
            # primaire — distincte de `installer_cle_tunnel` (clé d'un poste
            # client, cherchée dans le ~/.ssh du PC). Les confondre a coûté un
            # accès SSH le 29/08/2026 : le tunnel se voyait refuser sa clé, et sa
            # boucle de reconnexion faisait bannir l'adresse par fail2ban.
            "autoriser_cle_replica": lambda m, e: (
                ssh.poser_marqueur("tunnel_cle_ok"), m.marquer_reussie(e.etape_id)),
            # Effet 100 % local (backup_sources.json) : sans objet en --fake ici,
            # la vraie action est testée dans tests/test_backup_sources.py.
            "declarer_backup_postgres_metier": lambda m, e: m.marquer_reussie(e.etape_id),
        },
        demander_sudo=lambda: "mot-de-passe",
    )
    for etape in PARCOURS.etapes:
        if etape.type == "manuelle":
            moteur.cocher_manuelle(etape.etape_id)
        else:
            moteur.executer(etape.etape_id)
    return moteur


def test_le_parcours_se_deroule_entierement_en_fake():
    """Chaque commande a sa réponse ET chaque vérification passe : rien ne rougit."""
    moteur = _derouler()
    for etape in PARCOURS.etapes:
        assert est_en_place(moteur.etat(etape.etape_id)), (
            f"{etape.etape_id} : {moteur.etat(etape.etape_id).value}"
        )


def test_relancer_le_parcours_ne_refait_rien():
    """Idempotence : au second passage, tout doit se lire « déjà fait »."""
    moteur = _derouler()
    moteur.verifier_tout()
    for etape in PARCOURS.etapes:
        if etape.type == "manuelle":
            continue
        # Une étape « speciale » SANS check est une action pure (dépôt de la clé du
        # réplica). Elle n'a aucun état vérifiable à distance — et lui coller le
        # check « permitopen » de `cle_tunnel` serait un bug : une clé cliente déjà
        # présente ferait virer l'étape au vert AVANT que la clé du réplica ne soit
        # ajoutée. Son passage est couvert par test_le_parcours_se_deroule_…_en_fake.
        if etape.type == "speciale" and not etape.check:
            continue
        # `essai_tunnel_replica` est une SONDE, pas un changement d'état : elle
        # ouvre une connexion SSH d'essai vers le primaire et ne laisse rien
        # derrière elle. Lui donner un `check` ferait tenter une authentification
        # à CHAQUE « Tout vérifier » — exactement le trafic dont l'accumulation a
        # déclenché le bannissement fail2ban du 29/08/2026 (5 essais en 10 min
        # suffisent). L'idempotence n'a pas de sens pour une sonde ; c'est un
        # choix, pas un oubli.
        if etape.etape_id == "essai_tunnel_replica":
            continue
        # `creer_role_replication` n'a pas de check non plus, et pour une raison
        # voisine : un mot de passe ne se relit pas. Les deux checks essayés
        # mentaient (existence du rôle ; connexion via une ligne `trust` de
        # pg_hba). L'étape se rejoue donc à chaque passage — un `ALTER ROLE` est
        # gratuit. Voir tests/test_postgresql_parcours.py.
        if etape.etape_id == "creer_role_replication":
            continue
        assert moteur.etat(etape.etape_id) == Etat.DEJA_FAIT, etape.etape_id


def test_le_jalon_dit_quand_importer_une_base_existante():
    """Le bon moment pour restaurer un dump, c'est AVANT de construire le replica.

    Question posee le 29/08/2026, apres coup : le clone (`pg_basebackup`) recopie
    le cluster tel qu'il est, donc importer d'abord donne un replica deja rempli.
    Importer APRES oblige le replica a rattraper tout l'import via les WAL, dont
    le primaire ne garde que `wal_keep_size` (512 Mo) : sur une grosse base, la
    replication casse et il faut refaire le clone. Ce conseil doit rester sur le
    jalon, la premiere etape de la partie replica — c'est le seul endroit ou on
    le lit encore a temps.
    """
    etape = _ETAPES["jalon_replica"]
    texte = etape.essentiel + "\n" + etape.explication
    assert "wal_keep_size" in texte, "dire POURQUOI, pas seulement quoi faire"
    assert "pg_basebackup" in texte
    # L'essentiel (toujours visible) doit deja alerter : l'explication est repliee.
    assert "importer" in etape.essentiel.lower()
