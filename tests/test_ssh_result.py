"""Tests de la dataclass CommandResult et de sa construction par run()."""
from core.ssh import CommandResult, FakeSshService


def test_champs_commandresult():
    res = CommandResult(exit_code=0, stdout="out", stderr="err", duration=1.5)
    assert res.exit_code == 0
    assert res.stdout == "out"
    assert res.stderr == "err"
    assert res.duration == 1.5


def test_run_construit_un_resultat_coherent():
    svc = FakeSshService()
    res = svc.run("uname -a")
    assert isinstance(res, CommandResult)
    # La durée est mesurée, positive, et le succès n'a pas de stderr.
    assert res.duration >= 0.0
    assert res.exit_code == 0
    assert res.stderr == ""


def test_run_echec_porte_le_message_sur_stderr():
    svc = FakeSshService()
    res = svc.run("stack_inexistante")
    assert res.exit_code == 127
    assert res.stdout == ""
    assert res.stderr.startswith("commande sans fixture")
