import pytest

from core.authelia import (
    AUTHELIA_IMAGE,
    ErreurAuthelia,
    NPM_APPLICATION_PROTEGEE,
    commande_hash_argon2,
    compose_authelia,
    configuration_authelia,
    extraire_hash_argon2,
    fichiers_installation,
    redirection_est_protegee,
    utilisateurs_authelia,
    valider_mot_de_passe,
    valider_parametres,
    valider_url_protegee,
)


HASH = "$argon2id$v=19$m=65536,t=3,p=4$c2Vs$c29ydGll"


def _params():
    return valider_parametres(
        "Exemple.FR.", "auth.exemple.fr", "Yannis", "Yannis O'Brien",
        "yannis@example.fr",
    )


def test_parametres_normalises_et_yaml_echappe():
    p = _params()
    assert p.domaine == "exemple.fr"
    assert p.utilisateur == "Yannis"
    users = utilisateurs_authelia(p, HASH)
    # Clé toujours en minuscules (exigence d'Authelia avec case_insensitive) ;
    # le nom affiché garde la casse choisie.
    assert "\n  yannis:\n" in users
    assert "displayname: 'Yannis O''Brien'" in users
    assert "password: '$argon2id$" in users


@pytest.mark.parametrize("domaine", ["", "localhost", "-x.fr", "x..fr", "x.fr/evil"])
def test_domaines_invalides_refuses(domaine):
    with pytest.raises(ErreurAuthelia):
        valider_parametres(domaine, "auth.exemple.fr", "user", "Nom", "a@b.fr")


def test_portail_doit_etre_sous_domaine_du_domaine_racine():
    with pytest.raises(ErreurAuthelia):
        valider_parametres("exemple.fr", "auth.autre.fr", "user", "Nom", "a@b.fr")


def test_mot_de_passe_confirme_et_assez_long():
    valider_mot_de_passe("une phrase vraiment longue", "une phrase vraiment longue")
    with pytest.raises(ErreurAuthelia):
        valider_mot_de_passe("tropcourt", "tropcourt")
    with pytest.raises(ErreurAuthelia):
        valider_mot_de_passe("une phrase vraiment longue", "autre phrase longue")


def test_hash_argon2_extrait_de_la_sortie_officielle():
    assert extraire_hash_argon2(f"\nDigest: {HASH}\n") == HASH
    with pytest.raises(ErreurAuthelia):
        extraire_hash_argon2("aucun digest")


def test_compose_epingle_image_et_separe_tous_les_secrets():
    compose = compose_authelia()
    assert f"image: {AUTHELIA_IMAGE}" in compose
    for nom in ("JWT_SECRET", "SESSION_SECRET", "STORAGE_ENCRYPTION_KEY"):
        assert f"file: ./config/secrets/{nom}" in compose
        assert f"/run/secrets/{nom}" in compose
    assert "secret:" not in configuration_authelia(_params())
    assert "encryption_key:" not in configuration_authelia(_params())


def test_identifiant_et_email_sont_recherches_sans_sensibilite_a_la_casse():
    config = configuration_authelia(_params())
    assert "email: true" in config
    assert "case_insensitive: true" in config
    # case_insensitive impose une clé en minuscules dans users_database.yml.
    assert "\n  yannis:\n" in utilisateurs_authelia(_params(), HASH)


def test_commande_hash_argon2_sans_pty_ni_secret_dans_argv_hote():
    cmd = commande_hash_argon2()
    assert cmd.startswith(f"docker run --rm -i --entrypoint sh {AUTHELIA_IMAGE} -c ")
    # Surtout PAS de `-t` : un pseudo-terminal altérait certains mots de passe.
    assert " -it" not in cmd and " -t " not in cmd
    # Le secret est lu sur stdin, sans coupe ni déséchappement, DANS le conteneur.
    assert "IFS= read -r P" in cmd
    assert 'authelia crypto hash generate argon2 --password "$P"' in cmd
    # La commande loguée / visible en `ps` côté hôte ne contient aucune valeur.
    assert "$P" in cmd and "--password '" not in cmd


def test_fichiers_installation_contiennent_trois_secrets_distincts_de_64_caracteres():
    fichiers = fichiers_installation(_params(), HASH)
    valeurs = [fichiers[f"config/secrets/{n}"] for n in (
        "JWT_SECRET", "SESSION_SECRET", "STORAGE_ENCRYPTION_KEY",
    )]
    assert len(set(valeurs)) == 3
    assert all(len(v) == 64 and v.isalnum() for v in valeurs)
    assert "utilisateur=Yannis" in fichiers[".oppela-authelia-v1"]
    assert "recette_login=2" in fichiers[".oppela-authelia-v1"]
    assert "npm-snippets/proxy.conf" in fichiers
    assert "npm-snippets/authelia-location.conf" in fichiers
    assert "npm-snippets/authelia-authrequest.conf" in fichiers


def test_snippet_npm_utilise_le_volume_data_deja_monte():
    assert "/data/nginx/snippets/proxy.conf" in NPM_APPLICATION_PROTEGEE
    assert "/data/nginx/snippets/authelia-location.conf" in NPM_APPLICATION_PROTEGEE
    assert "/data/nginx/snippets/authelia-authrequest.conf" in NPM_APPLICATION_PROTEGEE


def test_url_publique_et_redirection_fail_closed():
    assert valider_url_protegee("https://notes.exemple.fr/") == "https://notes.exemple.fr/"
    for invalide in (
        "http://notes.exemple.fr", "notes.exemple.fr", "https://u:p@x.fr",
        "https://notes.exemple.fr:incorrect",
    ):
        with pytest.raises(ErreurAuthelia):
            valider_url_protegee(invalide)
    headers = (
        "HTTP/2 302\r\n"
        "location: https://auth.exemple.fr/?rd=https%3A%2F%2Fnotes.exemple.fr\r\n\r\n"
    )
    assert redirection_est_protegee(headers, "auth.exemple.fr")
    assert not redirection_est_protegee("HTTP/2 200\r\n\r\n", "auth.exemple.fr")
    assert not redirection_est_protegee(
        "HTTP/2 302\r\nlocation: https://connexion-pirate.fr/\r\n\r\n",
        "auth.exemple.fr",
    )
