"""Tests des services « exemples » intégrés (pré-remplis).

Couvre la détection par label de stack (`resoudre_conteneur`), l'état d'un
exemple (`etat_exemple`), la matérialisation en `ServiceDef`, et le fait que
l'exemple Paperless passe la validation de `core.services_perso.valider` une
fois matérialisé. Tout est pur (aucun Qt).
"""
from core.docker_api import ContainerInfo
from core.services_exemples import (
    SERVICES_EXEMPLES,
    etat_exemple,
    exemple_visible,
    resoudre_conteneur,
)
from core.services_perso import valider

PAPERLESS = SERVICES_EXEMPLES[0]
OPENCLOUD = SERVICES_EXEMPLES[1]


def _conteneur(name, stack, service, running=True, image="img"):
    return ContainerInfo(
        name=name,
        image=image,
        state="running" if running else "exited",
        status_text="Up" if running else "Exited",
        ports="",
        running=running,
        stack=stack,
        service=service,
        compose_file="",
        compose_dir="",
        mounts="",
    )


# --------------------------------------------------------- resoudre_conteneur
def test_resoudre_prend_le_service_principal():
    conteneurs = [
        _conteneur("paperless-db-1", "paperless", "db"),
        _conteneur("paperless-webserver-1", "paperless", "webserver"),
        _conteneur("paperless-broker-1", "paperless", "broker"),
    ]
    assert resoudre_conteneur(conteneurs, "paperless", "webserver") == "paperless-webserver-1"


def test_resoudre_repli_sur_la_stack():
    # Service principal absent → premier conteneur de la stack.
    conteneurs = [_conteneur("paperless-db-1", "paperless", "db")]
    assert resoudre_conteneur(conteneurs, "paperless", "webserver") == "paperless-db-1"


def test_resoudre_absent():
    conteneurs = [_conteneur("npm-app-1", "npm", "app")]
    assert resoudre_conteneur(conteneurs, "paperless", "webserver") is None


# ------------------------------------------------------------- etat_exemple
def test_etat_absent():
    assert etat_exemple([_conteneur("npm-app-1", "npm", "app")], PAPERLESS) == "absent"


def test_etat_actif():
    conteneurs = [_conteneur("paperless-webserver-1", "paperless", "webserver", running=True)]
    assert etat_exemple(conteneurs, PAPERLESS) == "actif"


def test_etat_arrete():
    conteneurs = [_conteneur("paperless-webserver-1", "paperless", "webserver", running=False)]
    assert etat_exemple(conteneurs, PAPERLESS) == "arrete"


# --------------------------------------------------------- materialiser
def test_materialiser_produit_un_service_valide():
    service = PAPERLESS.materialiser("paperless-webserver-1")
    assert service.id == "paperless"
    assert service.conteneur == "paperless-webserver-1"
    assert service.boutons  # au moins un bouton
    assert service.sauvegarde is not None
    # Le service matérialisé doit passer la validation métier (aucune erreur).
    assert valider([service]) == []


def test_sauvegarde_contient_fichier():
    # Contrat de SauvegardeDef : la commande doit contenir {fichier}.
    assert "{fichier}" in PAPERLESS.sauvegarde.commande


# ----------------------------------------------------------------- OpenCloud
def test_opencloud_etat_actif():
    conteneurs = [_conteneur("opencloud-opencloud-1", "opencloud", "opencloud", running=True)]
    assert etat_exemple(conteneurs, OPENCLOUD) == "actif"


def test_opencloud_materialiser_produit_un_service_valide():
    service = OPENCLOUD.materialiser("opencloud-opencloud-1")
    assert service.id == "opencloud"
    assert service.conteneur == "opencloud-opencloud-1"
    assert service.boutons
    assert service.sauvegarde is None  # pas d'export officiel documenté
    assert valider([service]) == []


# ------------------------------------------------ parcours principaux
def test_modeles_des_trois_parcours_principaux_sont_presents_et_uniques():
    par_id = {exemple.id: exemple for exemple in SERVICES_EXEMPLES}
    attendus = {
        "dockge", "glances", "uptime-kuma", "sftpgo", "nginx-proxy-manager",
        "listmonk", "autokuma", "mumble", "gotosocial", "minecraft",
        "homepage", "authelia",
    }
    assert attendus <= set(par_id)
    assert len(par_id) == len(SERVICES_EXEMPLES)
    assert {par_id[i].parcours_installation for i in attendus} == {
        "docker_apps", "heberger_proches", "acces_services",
    }


def test_modeles_de_parcours_sont_contextuels_et_valides():
    modeles = [e for e in SERVICES_EXEMPLES if not e.afficher_si_absent]
    assert modeles
    assert all(not exemple_visible([], exemple) for exemple in modeles)

    for exemple in modeles:
        conteneur = _conteneur(
            f"conteneur-{exemple.id}", exemple.stack, exemple.service_principal
        )
        assert exemple_visible([conteneur], exemple)
        service = exemple.materialiser(conteneur.name)
        assert service.boutons
        assert valider([service]) == []


def test_modeles_de_parcours_ne_dupliquent_pas_etat_et_journaux_generiques():
    modeles = [e for e in SERVICES_EXEMPLES if not e.afficher_si_absent]
    commandes = [bouton.commande for e in modeles for bouton in e.boutons]
    assert not any("docker inspect {conteneur}" in commande for commande in commandes)
    assert not any("docker logs" in commande for commande in commandes)


def test_commandes_metier_des_parcours_sont_presentes():
    par_id = {exemple.id: exemple for exemple in SERVICES_EXEMPLES}
    commandes = {
        identifiant: "\n".join(b.commande for b in exemple.boutons)
        for identifiant, exemple in par_id.items()
    }
    assert "DOCKGE_STACKS_DIR" in commandes["dockge"]
    assert "/app/extra/healthcheck" in commandes["uptime-kuma"]
    assert "sftpgo ping" in commandes["sftpgo"]
    assert "nginx -t" in commandes["nginx-proxy-manager"]
    assert "pg_isready" in commandes["listmonk"]
    assert "kuma monitor list" in commandes["autokuma"]
    assert "mumble_server_config.ini" in commandes["mumble"]
    assert "admin media list-attachments" in commandes["gotosocial"]
    assert "authelia config validate" in commandes["authelia"]

    sauvegarde_gts = par_id["gotosocial"].sauvegarde
    assert sauvegarde_gts is not None
    assert "admin export" in sauvegarde_gts.commande
    assert "{fichier}" in sauvegarde_gts.commande


def test_exemples_pedagogiques_restent_visibles_sans_conteneur():
    assert exemple_visible([], PAPERLESS)
    assert exemple_visible([], OPENCLOUD)


def test_minecraft_ajoute_les_commandes_rcon_du_parcours():
    minecraft = next(e for e in SERVICES_EXEMPLES if e.id == "minecraft")
    commandes = [bouton.commande for bouton in minecraft.boutons]
    assert any("rcon-cli list" in commande for commande in commandes)
    assert any("rcon-cli whitelist list" in commande for commande in commandes)
