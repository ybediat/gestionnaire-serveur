"""tests/test_kuma.py — supervision Uptime Kuma / AutoKuma (brique 65).

Couvre `core/kuma.py` : fonctions pures, aucun Qt, aucune commande exécutée.
"""
from __future__ import annotations

import json
import shlex

from core.docker_api import ContainerInfo
from core.kuma import (
    CONTENEURS_EXCLUS,
    bloc_heartbeat,
    url_push_repli_local,
    build_ecriture_moniteurs_cmd,
    jeton_push,
    moniteur_http,
    moniteur_push,
    moniteurs_depuis_conteneurs,
    nom_fichier,
    normaliser_url_push,
    ports_joignables,
    url_push,
)

# Adresse LAN du serveur : ce que `modules/installation.py` passe réellement.
HOTE = "192.168.1.50"


class DummyConfig:
    def __init__(self, **valeurs):
        self._valeurs = valeurs

    def get(self, key, default=None):
        return self._valeurs.get(key, default)


def _conteneur(nom="dockge", ports="0.0.0.0:5001->5001/tcp", running=True,
               networks="") -> ContainerInfo:
    return ContainerInfo(
        name=nom, image="louislam/dockge:1", state="running" if running else "exited",
        status_text="Up 3 days", ports=ports, mounts="", running=running,
        stack="dockge", service="dockge", compose_file="", compose_dir="",
        networks=networks,
    )


# ============================================================================
#                              NOM DE FICHIER
# ============================================================================
def test_nom_fichier_slug():
    assert nom_fichier("dockge") == "dockge"
    assert nom_fichier("File Browser !") == "file-browser"
    assert nom_fichier("") == "moniteur"
    assert nom_fichier("   ") == "moniteur"


# ============================================================================
#                        MONITEURS STATIQUES (JSON)
# ============================================================================
def test_moniteur_http_json_valide():
    texte = moniteur_http("dockge", "http://dockge:5001")
    donnees = json.loads(texte)
    assert donnees["type"] == "http"
    assert donnees["name"] == "dockge"
    assert donnees["url"] == "http://dockge:5001"
    assert donnees["interval"] == 60


def test_moniteur_push_json_valide_avec_jeton():
    texte = moniteur_push("Sauvegarde automatique", "abc123")
    donnees = json.loads(texte)
    assert donnees["type"] == "push"
    assert donnees["push_token"] == "abc123"
    assert donnees["name"] == "Sauvegarde automatique"


def test_jeton_push_hexadecimal_et_longueur():
    jeton = jeton_push()
    assert len(jeton) == 32
    int(jeton, 16)  # lève ValueError si ce n'est pas de l'hexadécimal
    assert jeton_push(8) != jeton_push(8)  # aléatoire, pas une constante


# ============================================================================
#              MONITEURS DEPUIS L'INVENTAIRE DOCKER (docker ps)
# ============================================================================
def test_un_moniteur_par_conteneur_avec_port_publie():
    containers = [_conteneur("dockge", "0.0.0.0:5001->5001/tcp")]
    fichiers = moniteurs_depuis_conteneurs(containers, hote=HOTE)
    assert set(fichiers) == {"dockge.json"}
    donnees = json.loads(fichiers["dockge.json"])
    # Vise le SERVEUR sur son réseau local (port HÔTE), jamais l'adresse
    # publique (NAT hairpinning) ni le nom du conteneur : celui-ci ne se
    # résout que depuis un réseau Docker que Kuma partage.
    assert donnees["url"] == f"http://{HOTE}:5001"
    assert donnees["name"] == "dockge"


def test_moniteur_ne_depend_pas_du_reseau_docker_du_conteneur():
    """Le vrai motif du choix : une appli du Catalogue sans bloc `networks:`
    (pgAdmin, Adminer) vit sur le bridge par défaut de SA stack, pas sur
    `proxy` où tourne Kuma. `http://pgadmin:80` n'y répondrait jamais — un
    moniteur rouge à vie apprend à ignorer les alertes."""
    containers = [_conteneur("pgadmin", "0.0.0.0:5050->80/tcp")]
    donnees = json.loads(moniteurs_depuis_conteneurs(containers, hote=HOTE)["pgadmin.json"])
    assert donnees["url"] == f"http://{HOTE}:5050"
    assert "pgadmin:" not in donnees["url"]


def test_port_publie_sur_la_boucle_locale_est_ignore():
    """Injoignable depuis le conteneur de Kuma : mieux vaut aucun moniteur."""
    containers = [_conteneur("interne", "127.0.0.1:8081->80/tcp")]
    assert moniteurs_depuis_conteneurs(containers, hote=HOTE) == {}


def test_boucle_locale_dans_une_famille_visee_par_le_nom_du_conteneur():
    """`127.0.0.1` seulement, mais dans une famille de réseau — que Kuma rejoint
    toutes : le nom du conteneur s'y résout, port INTERNE."""
    containers = [
        _conteneur("glances", "127.0.0.1:61208->61208/tcp", networks="supervision"),
        _conteneur("sftpgo", "127.0.0.1:8082->8080/tcp", networks="fichiers,autre"),
    ]
    fichiers = moniteurs_depuis_conteneurs(containers, hote=HOTE)
    assert json.loads(fichiers["glances.json"])["url"] == "http://glances:61208"
    assert json.loads(fichiers["sftpgo.json"])["url"] == "http://sftpgo:8080"


def test_outil_d_admin_hors_famille_sans_moniteur():
    """Dockge n'est dans aucune famille : Kuma ne peut pas le joindre."""
    containers = [_conteneur("dockge", "127.0.0.1:5001->5001/tcp")]
    assert moniteurs_depuis_conteneurs(containers, hote=HOTE) == {}


def test_boucle_locale_hors_famille_reste_ignoree():
    """Un réseau qui ressemble à une famille n'est pas une famille."""
    containers = [_conteneur("x", "127.0.0.1:8081->80/tcp", networks="fichiers_bis")]
    assert moniteurs_depuis_conteneurs(containers, hote=HOTE) == {}


def test_port_joignable_garde_la_priorite_sur_proxy():
    """NPM : 80/443 sur toutes les adresses, 81 sur 127.0.0.1 — on garde l'IP LAN."""
    containers = [_conteneur(
        "nginx-proxy-manager",
        "0.0.0.0:80->80/tcp, 127.0.0.1:81->81/tcp, 0.0.0.0:443->443/tcp",
        networks="fichiers,web",
    )]
    donnees = json.loads(moniteurs_depuis_conteneurs(containers, hote=HOTE)["nginx-proxy-manager.json"])
    assert donnees["url"] == f"http://{HOTE}:80"


def test_ports_joignables_filtre_la_boucle_locale():
    # Publication mixte : on garde ce qui est joignable, on jette le reste.
    assert ports_joignables("127.0.0.1:8081->80/tcp") == []
    assert ports_joignables("[::1]:8081->80/tcp") == []
    assert ports_joignables("0.0.0.0:5001->5001/tcp") == [(5001, 5001)]
    assert ports_joignables(
        "127.0.0.1:8081->80/tcp, 0.0.0.0:443->443/tcp"
    ) == [(443, 443)]
    assert ports_joignables("") == []


def test_sans_hote_aucun_moniteur():
    """Adresse inconnue : on n'écrit pas des URL bancales (`http://:5001`)."""
    containers = [_conteneur("dockge", "0.0.0.0:5001->5001/tcp")]
    assert moniteurs_depuis_conteneurs(containers, hote="") == {}


def test_conteneur_sans_port_publie_est_ignore():
    """Deviner un port serait pire que ne rien faire (listmonk, par ex.)."""
    containers = [_conteneur("listmonk", ports="")]
    assert moniteurs_depuis_conteneurs(containers, hote=HOTE) == {}


def test_conteneur_arrete_est_ignore():
    containers = [_conteneur("dockge", running=False)]
    assert moniteurs_depuis_conteneurs(containers, hote=HOTE) == {}


def test_autokuma_et_uptime_kuma_toujours_exclus():
    assert CONTENEURS_EXCLUS == frozenset({"autokuma", "uptime-kuma"})
    containers = [
        _conteneur("autokuma", "0.0.0.0:1234->1234/tcp"),
        _conteneur("uptime-kuma", "0.0.0.0:3001->3001/tcp"),
        _conteneur("dockge", "0.0.0.0:5001->5001/tcp"),
    ]
    assert set(moniteurs_depuis_conteneurs(containers, hote=HOTE)) == {"dockge.json"}


# ============================================================================
#                    BATTEMENT DE CŒUR (script de sauvegarde)
# ============================================================================
def test_url_push_vide_tant_que_non_configuree():
    assert url_push(DummyConfig()) is None
    assert url_push(DummyConfig(kuma_push_url="")) is None
    assert url_push(DummyConfig(kuma_push_url="  ")) is None


def test_url_push_configuree():
    url = "http://192.168.1.50:3001/api/push/abc123"
    assert url_push(DummyConfig(kuma_push_url=url)) == url


def test_bloc_heartbeat_vide_sans_url():
    assert bloc_heartbeat(None) == ""


def test_bloc_heartbeat_status_up_et_down():
    bloc = bloc_heartbeat("http://192.168.1.50:3001/api/push/abc123")
    assert "status=up" in bloc
    assert "status=down" in bloc
    assert "curl" in bloc


# ---------------------------------------------------------------- l'URL collée
def test_normaliser_url_push_jette_la_chaine_de_requete():
    """Kuma AFFICHE son URL Push avec un exemple d'appel derrière le « ? »."""
    collee = "http://192.168.1.50:3001/api/push/abc123?status=up&msg=OK&ping="
    assert normaliser_url_push(collee) == "http://192.168.1.50:3001/api/push/abc123"


def test_normaliser_url_push_cas_limites():
    propre = "http://192.168.1.50:3001/api/push/abc123"
    assert normaliser_url_push(propre) == propre           # déjà propre : intacte
    assert normaliser_url_push("  " + propre + "  ") == propre
    assert normaliser_url_push(propre + "#ancre") == propre
    assert normaliser_url_push("") == ""
    assert normaliser_url_push(None) == ""
    # Sans schéma, on ne devine pas : `192.168.1.50:3001` se lirait comme
    # « schéma 192.168.1.50 », ce qui donnerait n'importe quoi dans un curl.
    assert normaliser_url_push("192.168.1.50:3001/api/push/abc") == ""


def test_normaliser_url_push_ramene_localhost_sur_le_port_du_serveur():
    """Kuma ouvert par le tunnel SSH affiche `localhost:<port local du PC>` ;
    l'appel part du serveur, où Kuma écoute sur 127.0.0.1:3001."""
    for collee in (
        "http://localhost:54321/api/push/abc123?status=up&msg=OK&ping=",
        "http://127.0.0.1:3001/api/push/abc123",
        "http://LOCALHOST/api/push/abc123",
    ):
        assert normaliser_url_push(collee) == "http://127.0.0.1:3001/api/push/abc123", collee


def test_url_push_normalise_une_valeur_deja_enregistree():
    """Un profil rempli avant le correctif ne doit pas continuer à mentir."""
    config = DummyConfig(
        kuma_push_url="http://192.168.1.50:3001/api/push/abc123?status=up&msg=OK&ping="
    )
    assert url_push(config) == "http://192.168.1.50:3001/api/push/abc123"


def test_bloc_heartbeat_un_echec_reste_un_echec():
    """LE test de ce correctif : avec l'URL telle que Kuma l'affiche, la
    branche d'échec ne doit contenir AUCUN `status=up` — sinon le premier
    paramètre l'emporte et une sauvegarde ratée est comptée comme réussie."""
    bloc = bloc_heartbeat(
        "http://192.168.1.50:3001/api/push/abc123?status=up&msg=OK&ping="
    )
    branche_echec = bloc.split("else")[1]
    assert "status=down" in branche_echec
    assert "status=up" not in branche_echec
    # Une seule chaîne de requête par URL appelée (repli local compris).
    urls = [
        mot
        for ligne in bloc.splitlines() if "curl" in ligne
        for mot in shlex.split(ligne.strip().rstrip("\\"))
        if mot.startswith("http")
    ]
    assert urls and all(u.count("?") == 1 for u in urls)


def test_repli_local_pour_un_ancien_profil_sur_ip_lan():
    """Kuma n'écoute plus que sur 127.0.0.1 (12/10/2026) : une URL enregistrée
    sur l'IP LAN reçoit un repli local, essayé seulement si elle échoue."""
    ancienne = "http://192.168.1.50:3001/api/push/abc123"
    assert url_push_repli_local(ancienne) == "http://127.0.0.1:3001/api/push/abc123"
    bloc = bloc_heartbeat(ancienne)
    branche_ok = bloc.split("else")[0]
    assert branche_ok.index("192.168.1.50") < branche_ok.index("127.0.0.1")


def test_pas_de_repli_pour_une_configuration_voulue():
    for url in (
        "http://127.0.0.1:3001/api/push/abc",          # déjà locale
        "http://192.168.1.60:8080/api/push/abc",       # autre port : Kuma ailleurs
        "https://kuma.exemple.fr/api/push/abc",        # nom d'hôte
        "http://80.67.169.12:3001/api/push/abc",       # IP publique
    ):
        assert url_push_repli_local(url) == "", url
        assert "127.0.0.1" not in bloc_heartbeat(url) or url.startswith("http://127."), url


def test_bloc_heartbeat_url_citee_pour_le_shell():
    """Valeur libre injectée dans un script exécuté par cron en root : le shell
    doit la voir comme UN SEUL mot, littéral. On le prouve en redécoupant la
    ligne comme le ferait le shell — `$(…)` doit ressortir tel quel, en un
    argument, jamais comme une substitution de commande."""
    piege = 'http://h:3001/api/push/a"b$(touch /tmp/x)'
    bloc = bloc_heartbeat(piege)
    lignes_curl = [l for l in bloc.splitlines() if "curl" in l]
    assert len(lignes_curl) == 3
    messages = ("OK", "copie-hors-site-en-echec", "echec")
    for ligne, statut, msg in zip(lignes_curl, ("up", "down", "down"), messages):
        mots = shlex.split(ligne.strip().rstrip("\\").strip())
        # L'URL ressort en UN mot, rendu intact par le découpage — donc jamais
        # interprété. (Le dernier mot de la ligne est le `||` du repli.)
        urls = [m for m in mots if m.startswith("http")]
        assert urls == [piege + f"?status={statut}&msg={msg}"]


def test_bloc_heartbeat_vide_si_url_inexploitable():
    assert bloc_heartbeat("pas-une-url") == ""


def test_bloc_heartbeat_ne_touche_jamais_code():
    """Décision de la brique 65 (même principe que la réplication, brique 59) :
    un battement de cœur non transmis est un avertissement journalisé, jamais
    un échec de sauvegarde — ce bloc ne doit donc jamais ÉCRIRE `$CODE`."""
    bloc = bloc_heartbeat("http://192.168.1.50:3001/api/push/abc123")
    assert "CODE=" not in bloc
    assert 'log "AVERTISSEMENT' in bloc


# ============================================================================
#                    ÉCRITURE DES FICHIERS (commande serveur)
# ============================================================================
def test_build_ecriture_moniteurs_cmd_un_seul_sudo_sh_c():
    """CLAUDE.md : un script multi-lignes s'enveloppe en `sudo sh -c`, jamais
    un `sudo` par ligne."""
    cmd = build_ecriture_moniteurs_cmd(
        "/opt/stacks/autokuma/monitors",
        {"dockge.json": moniteur_http("dockge", "http://dockge:5001")},
    )
    assert cmd.startswith("sudo sh -c ")
    assert cmd.count("sudo") == 1


def test_build_ecriture_moniteurs_cmd_contenu():
    fichiers = {
        "dockge.json": moniteur_http("dockge", "http://dockge:5001"),
        "sauvegarde.json": moniteur_push("Sauvegarde automatique", "abc123"),
    }
    cmd = build_ecriture_moniteurs_cmd("/opt/stacks/autokuma/monitors", fichiers)
    assert "mkdir -p /opt/stacks/autokuma/monitors" in cmd
    assert "dockge.json" in cmd
    assert "sauvegarde.json" in cmd
    assert "docker restart autokuma" in cmd
    # Le redémarrage vient APRÈS l'écriture des fichiers, pas avant.
    assert cmd.index("dockge.json") < cmd.index("docker restart autokuma")


def test_build_ecriture_moniteurs_cmd_vide_reste_sur():
    """Aucun conteneur détecté (première lecture, serveur presque vide) :
    la commande reste valide, elle crée juste le dossier et redémarre."""
    cmd = build_ecriture_moniteurs_cmd("/opt/stacks/autokuma/monitors", {})
    assert "mkdir -p" in cmd
    assert "docker restart autokuma" in cmd


def test_reseau_ou_kuma_est_branche_vise_par_le_nom():
    """Réseau `arr` (hors familles) : visé par le nom SEULEMENT si Kuma y est."""
    sonarr = _conteneur("sonarr", "127.0.0.1:8989->8989/tcp", networks="arr")
    kuma_branche = _conteneur("uptime-kuma", "127.0.0.1:3001->3001/tcp",
                              networks="fichiers,medias,arr")
    fichiers = moniteurs_depuis_conteneurs([sonarr, kuma_branche], hote=HOTE)
    assert json.loads(fichiers["sonarr.json"])["url"] == "http://sonarr:8989"
    assert "uptime-kuma.json" not in fichiers

    kuma_seul = _conteneur("uptime-kuma", "127.0.0.1:3001->3001/tcp",
                           networks="fichiers,medias")
    assert moniteurs_depuis_conteneurs([sonarr, kuma_seul], hote=HOTE) == {}
    # Kuma absent de l'inventaire : seules les familles comptent.
    assert moniteurs_depuis_conteneurs([sonarr], hote=HOTE) == {}


def test_bridge_partage_avec_kuma_ne_suffit_pas():
    """Sur le bridge par défaut, les noms ne se résolvent pas : aucun moniteur."""
    admin = _conteneur("pgadmin", "127.0.0.1:5050->80/tcp", networks="bridge")
    kuma = _conteneur("uptime-kuma", "127.0.0.1:3001->3001/tcp", networks="bridge,supervision")
    assert moniteurs_depuis_conteneurs([admin, kuma], hote=HOTE) == {}


def test_bloc_heartbeat_copie_hors_site_en_echec_passe_en_panne():
    """11/12/2026 : une copie vers le second serveur en échec ne doit plus
    laisser le moniteur au vert (le second serveur finirait par purger ses
    copies sans que personne ne le voie). `$REPLI` absent → 0."""
    bloc = bloc_heartbeat("http://192.168.1.50:3001/api/push/abc123")
    assert '[ "${REPLI:-0}" = 0 ]' in bloc
    assert "status=down&msg=copie-hors-site-en-echec" in bloc
    assert "CODE=" not in bloc
