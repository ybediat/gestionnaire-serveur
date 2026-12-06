"""tests/test_diagnostics.py — le CONTENU du Dépannage (brique 31, lot G).

`diagnostics.py` est de la donnée : des symptômes, des vérifications et des
gestes, contribuables sans toucher au moteur. Ce fichier vérifie les règles de
rédaction que cette donnée doit respecter — c'est ce qui remplace la relecture
humaine quand quelqu'un ajoutera une vérification dans six mois.

Trois garanties, par ordre d'importance :

1. **Aucune `Verification` ne modifie le serveur.** C'est ce qui permet au
   bouton « Tout vérifier » d'exister : on lance un bilan complet sur un
   serveur déjà en panne, sans réfléchir, sans risquer d'aggraver quoi que ce
   soit. La liste noire est celle de `tests/test_parcours.py`, étendue ici à
   `restart`, `stop`, `truncate`, `>` et tout `sudo systemctl` autre que
   `is-active` / `is-enabled`.
2. **Intégrité des références** : un id de vérification ou de geste qui
   n'existe pas donnerait un symptôme silencieusement amputé.
3. **Complétude du mode simulation**, et pas seulement « une fixture existe » :
   le test vérifie que chaque commande tombe sur celle qu'on CROIT. La table de
   `core/fake_fixtures.py` se lit de haut en bas, première regex gagnante, et
   c'est exactement ce piège qui avait été attrapé sur la brique 21.

Le moteur d'interprétation, lui, est testé dans `tests/test_diagnostic.py`
(singulier) — même découpage que `diagnostics.py` / `core/diagnostic.py`.
"""
import re

import pytest

import diagnostics
from core.fake_fixtures import FIXTURES
from core.parcours import substituer_jetons

# ============================================================================
#                                LISTE NOIRE
# ============================================================================
# Motifs interdits dans TOUTE commande de vérification. Sensibles à la casse et
# bornés par `\b` : `{{.RestartCount}}` et `{{.HostConfig.RestartPolicy.Name}}`
# sont des champs `docker inspect` en lecture seule, pas des ordres — les
# confondre avec `docker restart` interdirait la vérification la plus utile du
# module (la détection de boucle).
_INTERDITS_LECTURE_SEULE = [
    r"\brm\b",
    r"\brestart\b",
    r"\bstop\b",
    r"\btruncate\b",
    r">",
    r"\bprune\b",
    r"\bmkfs\b",
    r"\bdd\b",
    r"\bkill\b",
    r"\bchmod\b",
    r"\bmv\b",
    r"\btee\b",
]

# Interdits partout, y compris dans les gestes (CLAUDE.md). Un dépannage qui
# supprime, c'est un incident qui en devient deux.
_INTERDITS_PARTOUT = [
    r"docker system prune",
    r"docker volume prune",
    r"\brm -r\b",
    r"down -v",
    r"\bmkfs\b",
    r"\bdd ",
]

# Jetons de test : des valeurs plausibles, pour que les commandes substituées
# ressemblent à ce qui partira réellement sur le serveur.
_JETONS = diagnostics.jetons(
    conteneur="nextcloud-cron-1",
    stack="nextcloud",
    domaine="cloud.exemple.fr",
    ip="192.168.1.10",
    port="8080",
)


def _resolue(commande: str) -> str:
    return substituer_jetons(commande, _JETONS)


def _est_local(geste) -> bool:
    """Un geste de navigation locale : aucune commande n'atteint le serveur."""
    return geste.commande.lstrip().startswith("#")


# ============================================================================
#                    1. LES VÉRIFICATIONS SONT EN LECTURE SEULE
# ============================================================================
@pytest.mark.parametrize("verif", diagnostics.VERIFICATIONS,
                         ids=[v.verif_id for v in diagnostics.VERIFICATIONS])
def test_aucune_verification_ne_modifie_le_serveur(verif):
    commande = _resolue(verif.commande)
    for motif in _INTERDITS_LECTURE_SEULE:
        assert not re.search(motif, commande), (
            f"{verif.verif_id} : commande non lecture-seule « {commande} »"
        )


# Les SEULES vérifications autorisées à demander root, et pourquoi. Cette liste
# est fermée : y ajouter une entrée est une décision, pas un détail.
#   * `oom`                : Ubuntu pose `kernel.dmesg_restrict=1` par défaut ;
#   * `logs_docker_espace` : /var/lib/docker est en 0710 root:root — le groupe
#                            `docker` donne le démon, pas ses fichiers ;
#   * `journal_ssh`/`journal_docker` : un compte ordinaire ne voit que son
#                            propre journal utilisateur ;
#   * `fail2ban`           : le socket de `fail2ban-client` est réservé à root ;
#   * `ports_ecoute`       : `ss -lntp` sans root rend la colonne processus vide ;
#   * `ufw`                : `ufw status` refuse tout compte ordinaire.
_VERIFS_AVEC_SUDO = {
    "oom", "logs_docker_espace", "journal_ssh", "journal_docker",
    "fail2ban", "ports_ecoute", "ufw",
}


@pytest.mark.parametrize("verif", diagnostics.VERIFICATIONS,
                         ids=[v.verif_id for v in diagnostics.VERIFICATIONS])
def test_sudo_reserve_aux_verifications_qui_en_ont_besoin(verif):
    """Révisé le 26/07/2026. Auparavant AUCUNE vérification n'avait le droit
    d'utiliser `sudo` — mais sur un compte non root, sept d'entre elles
    rendaient « indéterminé » sans rien apprendre à personne. Le mot de passe
    est désormais demandé une fois par campagne, et un refus laisse simplement
    ces sept-là indéterminées.

    Le reste doit rester exécutable tel quel : tout `sudo` superflu coûterait
    une saisie de mot de passe pour rien.
    """
    commande = _resolue(verif.commande)
    if verif.verif_id in _VERIFS_AVEC_SUDO:
        assert commande.startswith("sudo "), verif.verif_id
    else:
        assert "sudo" not in commande, verif.verif_id


@pytest.mark.parametrize("verif", diagnostics.VERIFICATIONS,
                         ids=[v.verif_id for v in diagnostics.VERIFICATIONS])
def test_un_seul_sudo_par_verification(verif):
    """`preparer_sudo` ne réécrit que celui de tête : un second réclamerait un
    terminal qui n'existe pas."""
    assert len(re.findall(r"(?m)^\s*sudo\b", _resolue(verif.commande))) <= 1


@pytest.mark.parametrize("verif", diagnostics.VERIFICATIONS,
                         ids=[v.verif_id for v in diagnostics.VERIFICATIONS])
def test_systemctl_reste_en_lecture(verif):
    """`systemctl` n'est autorisé qu'en `is-active` / `is-enabled`."""
    commande = _resolue(verif.commande)
    if "systemctl" in commande:
        assert re.search(r"systemctl is-(active|enabled)", commande), (
            f"{verif.verif_id} : systemctl utilisé autrement qu'en lecture"
        )


def test_le_bouton_tout_verifier_ne_lance_que_des_lectures():
    """Garantie d'ensemble : le bilan complet ne contient aucune modification."""
    for verif in diagnostics.toutes_verifications_automatiques():
        commande = _resolue(verif.commande)
        for motif in _INTERDITS_LECTURE_SEULE:
            assert not re.search(motif, commande), verif.verif_id


# ============================================================================
#                    2. LES GESTES : INTERDITS ET SENSIBILITÉ
# ============================================================================
@pytest.mark.parametrize("geste", diagnostics.GESTES,
                         ids=[g.geste_id for g in diagnostics.GESTES])
def test_aucun_geste_ne_contient_de_commande_interdite(geste):
    commande = _resolue(geste.commande)
    for motif in _INTERDITS_PARTOUT:
        assert not re.search(motif, commande), (
            f"{geste.geste_id} : commande interdite « {commande} »"
        )


def test_les_gestes_distants_sont_tous_sensibles():
    """Tout geste qui atteint le serveur passe par `confirm_action`.

    Les deux seules exceptions autorisées sont des navigations locales, dont la
    « commande » est un commentaire jamais envoyé — leur `sensible=False` est
    justifié par un commentaire dans `diagnostics.py`.
    """
    for geste in diagnostics.GESTES:
        if _est_local(geste):
            assert not geste.sensible, f"{geste.geste_id} : geste local marqué sensible"
        else:
            assert geste.sensible, f"{geste.geste_id} : geste distant non sensible"


def test_les_exceptions_a_la_sensibilite_sont_bien_les_deux_navigations():
    non_sensibles = sorted(g.geste_id for g in diagnostics.GESTES if not g.sensible)
    assert non_sensibles == ["voir_logs_conteneur", "voir_logs_volumineux"]


def test_les_gestes_locaux_n_envoient_rien_au_serveur():
    for geste in diagnostics.GESTES:
        if _est_local(geste):
            assert "aucune commande" in geste.explication.lower()


def test_le_geste_le_plus_dangereux_previent_de_son_effet():
    """Relancer le démon Docker coupe tous les conteneurs sans politique de
    redémarrage adéquate : le lien avec la brique 32 doit être écrit."""
    relance = diagnostics.geste("relancer_docker")
    assert relance is not None and relance.sensible
    assert "unless-stopped" in relance.explication
    assert "Audit" in relance.explication


# ============================================================================
#                    3. INTÉGRITÉ DES RÉFÉRENCES ET DES IDS
# ============================================================================
def test_les_ids_sont_uniques():
    for collection, champ in ((diagnostics.VERIFICATIONS, "verif_id"),
                              (diagnostics.GESTES, "geste_id"),
                              (diagnostics.SYMPTOMES, "symptome_id")):
        ids = [getattr(item, champ) for item in collection]
        assert len(ids) == len(set(ids)), f"doublon d'id dans {champ}"


def test_chaque_symptome_reference_des_verifications_existantes():
    connues = {v.verif_id for v in diagnostics.VERIFICATIONS}
    for symptome in diagnostics.SYMPTOMES:
        for verif_id in symptome.verifications:
            assert verif_id in connues, (
                f"{symptome.symptome_id} référence la vérification inconnue « {verif_id} »"
            )


def test_chaque_geste_id_reference_un_geste_existant():
    connus = {g.geste_id for g in diagnostics.GESTES}
    for verif in diagnostics.VERIFICATIONS:
        if verif.geste_id:
            assert verif.geste_id in connus, (
                f"{verif.verif_id} propose le geste inconnu « {verif.geste_id} »"
            )


def test_toute_verification_sert_a_au_moins_un_symptome():
    """Une vérification que personne n'appelle est du code mort déguisé en
    donnée : on ne la verrait jamais échouer."""
    utilisees = {vid for s in diagnostics.SYMPTOMES for vid in s.verifications}
    orphelines = [v.verif_id for v in diagnostics.VERIFICATIONS
                  if v.verif_id not in utilisees]
    assert orphelines == []


def test_tout_geste_est_proposé_ou_justifié():
    """Chaque geste est atteignable depuis au moins une vérification."""
    proposes = {v.geste_id for v in diagnostics.VERIFICATIONS if v.geste_id}
    orphelins = [g.geste_id for g in diagnostics.GESTES
                 if g.geste_id not in proposes]
    assert orphelins == []


def test_les_accesseurs_rendent_none_sur_un_id_inconnu():
    assert diagnostics.verification("nexistepas") is None
    assert diagnostics.geste("nexistepas") is None
    assert diagnostics.symptome("nexistepas") is None
    assert diagnostics.verifications_de("nexistepas") == []


def test_verifications_de_rend_l_ordre_declare():
    verifs = diagnostics.verifications_de("disque_plein")
    assert [v.verif_id for v in verifs] == [
        "disque", "inodes", "logs_docker_espace", "images_orphelines", "journal_docker"
    ]


def test_tout_verifier_dedoublonne_et_exclut_les_symptomes_manuels():
    toutes = diagnostics.toutes_verifications_automatiques()
    ids = [v.verif_id for v in toutes]
    assert len(ids) == len(set(ids))
    # « disque » revient dans quatre symptômes : il ne doit apparaître qu'une fois.
    assert ids.count("disque") == 1
    # Le symptôme SSH n'a aucune vérification : rien à en tirer ici.
    assert all(v.verif_id for v in toutes)


# ============================================================================
#                    4. RÈGLES DE RÉDACTION
# ============================================================================
@pytest.mark.parametrize("verif", diagnostics.VERIFICATIONS,
                         ids=[v.verif_id for v in diagnostics.VERIFICATIONS])
def test_chaque_verification_est_expliquee(verif):
    """Une vérification qu'on ne sait pas lire ne sert à rien : le but du module
    est d'apprendre à CHERCHER, pas de donner un oracle."""
    assert len(verif.explication) > 150, f"{verif.verif_id} : explication trop courte"
    assert len(verif.interpretation) > 150, f"{verif.verif_id} : interprétation trop courte"
    assert verif.libelle.strip()
    assert verif.commande.strip()


@pytest.mark.parametrize("geste", diagnostics.GESTES,
                         ids=[g.geste_id for g in diagnostics.GESTES])
def test_chaque_geste_dit_ce_qu_il_ne_repare_pas(geste):
    """Le plus important de l'explication d'un geste : un redémarrage qui
    « règle » un disque plein pendant cinq minutes fait perdre une heure à
    celui qui y croit."""
    assert len(geste.explication) > 150, f"{geste.geste_id} : explication trop courte"
    assert "NE répare PAS" in geste.explication or "n'est pas une réparation" in geste.explication


@pytest.mark.parametrize("symptome", diagnostics.SYMPTOMES,
                         ids=[s.symptome_id for s in diagnostics.SYMPTOMES])
def test_chaque_symptome_est_decrit(symptome):
    assert symptome.titre.strip()
    assert len(symptome.description) > 100


def test_les_seuils_declares_sont_lisibles_par_le_moteur():
    """Un seuil mal orthographié rendrait INDETERMINE en silence."""
    from core.diagnostic import MESURES, _RE_SEUIL

    for verif in diagnostics.VERIFICATIONS:
        if not verif.seuil:
            continue
        correspondance = _RE_SEUIL.match(verif.seuil)
        assert correspondance is not None, f"{verif.verif_id} : seuil « {verif.seuil} »"
        assert correspondance.group("mesure") in MESURES, (
            f"{verif.verif_id} : mesure inconnue « {verif.seuil} »"
        )


def test_les_journaux_sont_declares_pour_information():
    """Une vérification qui MONTRE ne doit pas se mettre à juger par accident.

    Un extrait de journal ne répond pas à la question du symptôme : il l'éclaire.
    Lui laisser rendre « piste confirmée » sur un motif générique envoyait sur
    une fausse piste, avec l'autorité de la page derrière (28/07/2026).
    """
    for verif_id in ("journal_ssh", "journal_docker"):
        verif = next(v for v in diagnostics.VERIFICATIONS if v.verif_id == verif_id)
        assert verif.pour_information, verif_id


def test_une_verification_informative_annonce_ce_qu_elle_surligne():
    for verif in diagnostics.VERIFICATIONS:
        if not verif.pour_information:
            continue
        assert verif.libelle_motif or not verif.motif_probleme, verif.verif_id
        assert not verif.geste_id, verif.verif_id
        assert not verif.motif_ok and not verif.seuil, verif.verif_id


@pytest.mark.parametrize("defaut", [
    {"motif_probleme": "error"},                       # sans libelle_motif
    {"motif_ok": "ok", "libelle_motif": "les erreurs"},
    {"geste_id": "redemarrer_conteneur", "libelle_motif": "les erreurs"},
])
def test_une_informative_contradictoire_est_refusee_a_l_ecriture(defaut):
    """Le garde-fou est dans la dataclasse : l'erreur se voit à l'import, pas en prod."""
    with pytest.raises(ValueError):
        diagnostics.Verification(
            verif_id="essai", libelle="Essai", commande="echo",
            explication="x" * 200, interpretation="y" * 200,
            pour_information=True, **defaut,
        )


def test_les_motifs_de_regex_sont_valides():
    for verif in diagnostics.VERIFICATIONS:
        for motif in (verif.motif_probleme, verif.motif_ok):
            if motif:
                re.compile(motif)     # lève si la regex est mal écrite


# ============================================================================
#                    5. LE CAS SSH — L'HONNÊTETÉ D'ABORD
# ============================================================================
def test_le_symptome_ssh_est_manuel_et_sans_aucune_commande():
    """Une appli qui a besoin de SSH ne peut pas diagnostiquer une panne de SSH.

    Si elle pouvait exécuter la moindre commande, il n'y aurait pas de panne.
    Le dire franchement vaut mieux que d'afficher un bouton qui ne peut pas
    marcher — même règle que le mode fake absent de la brique 23.
    """
    ssh = diagnostics.symptome("ssh_injoignable")
    assert ssh is not None
    assert ssh.manuel is True
    assert ssh.verifications == ()
    assert diagnostics.verifications_de("ssh_injoignable") == []


def test_le_symptome_ssh_est_le_seul_manuel():
    manuels = [s.symptome_id for s in diagnostics.SYMPTOMES if s.manuel]
    assert manuels == ["ssh_injoignable"]


def test_la_checklist_ssh_couvre_les_trois_causes_et_le_recours_final():
    ssh = diagnostics.symptome("ssh_injoignable")
    assert len(ssh.checklist) >= 5
    texte = " ".join(ssh.checklist)
    assert "Test-NetConnection" in texte          # test du port, côté Windows
    assert "fail2ban" in texte                    # cause n°2 : bannissement
    assert "écran" in texte and "clavier" in texte  # recours final sur place
    assert "unban" in texte                       # commande de déban à taper sur place


def test_aucune_verification_n_est_rattachee_au_symptome_ssh():
    """Garde-fou : le jour où quelqu'un ajoutera des vérifications à ce
    symptôme, ce test tombera avant que l'appli ne promette l'impossible."""
    for symptome in diagnostics.SYMPTOMES:
        if symptome.manuel:
            assert not symptome.verifications
        else:
            assert symptome.verifications


# ============================================================================
#                    6. COMPLÉTUDE DU MODE SIMULATION
# ============================================================================
# Fixture attendue pour chaque vérification. Écrire la cible et pas seulement
# « il y en a une » est tout l'intérêt du test : une regex trop gourmande
# ajoutée par une autre brique se verrait ici, et pas au premier lancement
# contre le vrai serveur.
_FIXTURE_ATTENDUE = {
    "conteneur_etat": "docker_ps_conteneur.txt",
    "conteneur_redemarrages": "docker_inspect_restartcount.txt",
    "conteneur_sortie": "docker_inspect_etat.txt",
    "conteneur_logs": "docker_logs_erreur.txt",
    "conteneur_ports": "docker_port.txt",
    "conteneur_sante": "docker_health.txt",
    "disque": "df_plein.txt",
    "inodes": "df_inodes.txt",
    "memoire": "free.txt",
    "charge": "uptime.txt",
    "oom": "dmesg_oom.txt",
    "heure": "timedatectl.txt",
    "docker_actif": "systemctl_is_active.txt",
    "logs_docker_espace": "du_docker_logs.txt",
    "images_orphelines": "image_dangling.txt",
    "journal_ssh": "journalctl_ssh.txt",
    "journal_docker": "journalctl_docker.txt",
    "fail2ban": "fail2ban_status_sshd.txt",
    "ports_ecoute": "ss_lntp.txt",
    "dns": "getent_hosts.txt",
    "certificat": "openssl_enddate.txt",
    "ufw": "ufw_status_numbered.txt",
}


def _premiere_entree(commande: str):
    """La réponse que le mode `--fake` servira réellement (1re regex gagnante)."""
    for motif, spec, code in FIXTURES:
        if re.search(motif, commande):
            return spec, code
    return None, None


def test_chaque_verification_a_sa_fixture_et_c_est_la_bonne():
    for verif in diagnostics.VERIFICATIONS:
        commande = _resolue(verif.commande)
        spec, _code = _premiere_entree(commande)
        assert spec is not None, (
            f"{verif.verif_id} n'a aucune réponse en simulation : « {commande} »"
        )
        attendue = _FIXTURE_ATTENDUE[verif.verif_id]
        assert spec == f"fichier:{attendue}", (
            f"{verif.verif_id} est capté par la mauvaise entrée : {spec!r} "
            f"au lieu de « fichier:{attendue} » — commande « {commande} »"
        )


def test_la_table_des_attendus_couvre_toutes_les_verifications():
    """Anti-oubli : ajouter une vérification sans l'inscrire ici doit échouer."""
    assert set(_FIXTURE_ATTENDUE) == {v.verif_id for v in diagnostics.VERIFICATIONS}


def test_chaque_geste_distant_a_une_reponse_en_simulation():
    for geste in diagnostics.GESTES:
        if _est_local(geste):
            continue
        commande = _resolue(geste.commande)
        spec, _code = _premiere_entree(commande)
        assert spec is not None, (
            f"{geste.geste_id} n'a aucune réponse en simulation : « {commande} »"
        )


def test_toutes_les_fixtures_du_jeu_serveur_malade_sont_servies():
    """Les fichiers écrits pour la brique 31 sont bien atteignables en `--fake`.

    Une fixture orpheline (écrite mais jamais branchée dans la table) est le
    défaut exact que ce test empêche : elle passe inaperçue, puisque rien
    n'échoue — le mode simulation se contente de ne jamais la servir.
    """
    servies = {spec for _m, spec, _c in FIXTURES if isinstance(spec, str)}
    for nom in ("docker_inspect_restartcount.txt", "docker_inspect_etat.txt",
                "docker_logs_erreur.txt", "df_plein.txt", "df_inodes.txt",
                "dmesg_oom.txt", "journalctl_ssh.txt", "journalctl_docker.txt",
                "ss_lntp.txt", "openssl_enddate.txt", "timedatectl.txt",
                "systemctl_is_active.txt"):
        assert f"fichier:{nom}" in servies, f"{nom} n'est branchée dans aucune entrée"


def test_les_jetons_sont_tous_substitues():
    """Une commande partant avec un `__JETON__` non résolu serait un trou."""
    for verif in diagnostics.VERIFICATIONS:
        assert "__" not in _resolue(verif.commande), verif.verif_id
    for geste in diagnostics.GESTES:
        assert "__" not in _resolue(geste.commande), geste.geste_id


def test_les_jetons_de_configuration_viennent_de_la_config():
    """`__STACKS_DIR__` et `__BACKUP_DIR__` sont lus dans la config du profil."""
    table = diagnostics.jetons({"stacks_dir": "/srv/stacks", "backup_dir": "/mnt/backup"})
    assert table[diagnostics.JETON_STACKS] == "/srv/stacks"
    assert table[diagnostics.JETON_BACKUP] == "/mnt/backup"


def test_les_jetons_ont_des_valeurs_par_defaut_sans_config():
    table = diagnostics.jetons(None)
    assert table[diagnostics.JETON_STACKS] == "/opt/stacks"
    assert table[diagnostics.JETON_BACKUP] == "/srv/backups"


@pytest.mark.parametrize("champ,valeur", [
    ("conteneur", "nextcloud; touch /tmp/injecte"),
    ("conteneur", "$(touch /tmp/injecte)"),
    ("domaine", "exemple.fr; touch /tmp/injecte"),
    ("domaine", "https://exemple.fr"),
])
def test_les_saisies_shell_dangereuses_sont_refusees(champ, valeur):
    with pytest.raises(ValueError):
        diagnostics.jetons_shell(**{champ: valeur})


def test_les_jetons_shell_sont_quotes_et_les_absents_restent_visibles():
    table = diagnostics.jetons_shell(
        {"stacks_dir": "/srv/mes stacks"},
        conteneur="nextcloud-app-1",
        domaine="hébergement.example",
    )
    assert table[diagnostics.JETON_STACKS] == "'/srv/mes stacks'"
    assert table[diagnostics.JETON_CONTENEUR] == "nextcloud-app-1"
    assert table[diagnostics.JETON_DOMAINE] == "xn--hbergement-b7a.example"
    assert table[diagnostics.JETON_IP] == diagnostics.JETON_IP
    assert table[diagnostics.JETON_PORT] == diagnostics.JETON_PORT


def test_les_controles_a_lire_ne_donnent_plus_de_faux_vert():
    for verif_id in (
        "conteneur_ports", "memoire", "charge", "images_orphelines",
        "fail2ban", "ports_ecoute", "dns", "ufw",
    ):
        verif = diagnostics.verification(verif_id)
        assert verif is not None and verif.pour_information, verif_id
        assert not verif.motif_ok and not verif.seuil, verif_id


def test_un_double_soulignement_legitime_n_est_pas_un_jeton_manquant():
    table = diagnostics.jetons_shell(conteneur="nextcloud__app")
    commande = substituer_jetons("docker restart __CONTENEUR__", table)
    assert commande == "docker restart nextcloud__app"
    assert not any(jeton in commande for jeton in diagnostics.TOUS_JETONS)


# ============================================================================
#        LES GESTES PRIVILÉGIÉS DOIVENT COMMENCER PAR `sudo`
# ============================================================================
# Même régression que dans l'Audit (26/07/2026) : les gestes supposaient un
# utilisateur SSH root. Pare-feu, fail2ban et les fichiers de /var/lib/docker
# demandent root ; Docker lui-même n'en demande pas, le groupe `docker` suffit.

_SUDO_EN_TETE = re.compile(r"(?m)^\s*sudo\b")

_GESTES_ROOT = ("relancer_docker",)
_GESTES_SANS_ROOT = ("redemarrer_conteneur",)


@pytest.mark.parametrize("geste_id", _GESTES_ROOT)
def test_les_gestes_privilegies_commencent_par_sudo(geste_id):
    """`ui.helpers.preparer_sudo` ne reconnaît que le `sudo` de DÉBUT de
    commande, et n'en réécrit qu'un : un second réclamerait un terminal."""
    geste = diagnostics.geste(geste_id)
    assert geste is not None, geste_id
    assert geste.commande.startswith("sudo "), geste.commande[:60]
    assert len(_SUDO_EN_TETE.findall(geste.commande)) == 1


@pytest.mark.parametrize("geste_id", _GESTES_SANS_ROOT)
def test_les_gestes_docker_n_exigent_pas_root(geste_id):
    """Appartenir au groupe `docker` suffit : demander le mot de passe sudo
    pour un simple `docker restart` serait une friction gratuite."""
    assert not diagnostics.geste(geste_id).commande.startswith("sudo ")


def test_aucun_geste_n_utilise_l_entree_standard():
    """`sudo -S` lit le mot de passe sur stdin : un here-document le mangerait."""
    for geste in diagnostics.GESTES:
        assert "<<" not in geste.commande, geste.geste_id


def test_depannage_et_audit_partagent_les_commandes_de_disque_et_de_logs():
    """Les deux pages mesurent la même chose avec la MÊME commande : un seul
    constructeur (`core.diagnostic`), pour qu'une correction vaille partout."""
    import regles_audit as ra

    verifs = {v.verif_id: v for v in diagnostics.VERIFICATIONS}
    regles = {r.regle_id: r for r in ra.REGLES}
    assert verifs["logs_docker_espace"].commande == regles["logs_volumineux"].construire({})[0]
    assert verifs["disque"].commande == regles["croissance_disque"].construire({})[0]
