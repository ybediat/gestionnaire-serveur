"""Tests de FakeSshService : correspondance des fixtures, exit 127 inconnu."""
from core.ssh import CommandResult, FakeSshService, make_ssh_service


def test_uname_utilise_la_fixture():
    svc = FakeSshService()
    res = svc.run("uname -a")
    assert res.exit_code == 0
    assert "Linux" in res.stdout


def test_echo_utilise_la_fixture():
    svc = FakeSshService()
    res = svc.run("echo bonjour")
    assert res.exit_code == 0
    assert res.stdout.strip() == "ok"


def test_commande_inconnue_renvoie_127():
    svc = FakeSshService()
    res = svc.run("docker inspect conteneur-sans-fixture")
    assert res.exit_code == 127
    assert res.stdout == ""
    assert "commande sans fixture" in res.stderr
    assert "docker inspect" in res.stderr


def test_match_statique():
    trouve, corps, code = FakeSshService._match("uname -a")
    assert trouve is True
    assert code == 0
    assert "Linux" in corps

    trouve2, corps2, code2 = FakeSshService._match("commande_totalement_inconnue")
    assert trouve2 is False
    assert corps2 == ""
    assert code2 == 127


def test_fabrique_renvoie_le_service_factice():
    svc = make_ssh_service(True)
    assert isinstance(svc, FakeSshService)


def test_resultat_est_un_commandresult():
    svc = FakeSshService()
    res = svc.run("uname -a")
    assert isinstance(res, CommandResult)


# ============================================================================
#            LE JOURNAL PEUT RECEVOIR UN RÉSUMÉ (brique 70)
# ============================================================================
def test_le_resume_remplace_la_commande_au_journal(monkeypatch):
    """Une commande qui CONTIENT la donnée ne doit pas s'afficher entière.

    L'éditeur de fichiers embarque le fichier dans un heredoc — imposé par
    `sudo -S`, qui occupe déjà l'entrée standard — donc un `.env` afficherait
    ses mots de passe dans le dock Journal. `resume=` ne change QUE cette ligne.
    """
    import core.ssh as ssh_mod

    lignes = []
    monkeypatch.setattr(ssh_mod.journal, "cmd", lambda t: lignes.append(t))

    svc = FakeSshService()
    res = svc.run("echo POSTGRES_PASSWORD=tr0p-secret", resume="écriture de /x (12 o)")
    assert res.exit_code == 0
    assert lignes == ["$ écriture de /x (12 o)"]


def test_sans_resume_la_commande_est_tracee_comme_avant(monkeypatch):
    import core.ssh as ssh_mod

    lignes = []
    monkeypatch.setattr(ssh_mod.journal, "cmd", lambda t: lignes.append(t))

    FakeSshService().run("uname -a")
    assert lignes == ["$ uname -a"]
