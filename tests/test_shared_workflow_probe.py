from scripts.evaluation.benchmark_shared_workflows import WorkflowChecks


def test_cooking_probe_supplies_complete_context_and_advances_only_grounded_step(monkeypatch):
    from app.services import cooking_dialogue_ai
    seen=[]
    def interpret(text,context,state):
        seen.append(context)
        assert context['instructions_status']=='available'
        return {'intent':'next','ingredient_id':0,'quantity_text':'','step_index':-1}
    monkeypatch.setattr(cooking_dialogue_ai,'understand',interpret)
    check=WorkflowChecks.__new__(WorkflowChecks)
    assert check.cooking()['status']=='step_advanced'
    assert len(seen)==1


def test_probe_caps_paid_attempts_and_restores_existing_budget_hooks(monkeypatch):
    import pytest
    from app.services.ai import call_budget
    from app.services import period_report_ai
    attempts=[]
    original=lambda *args,**kwargs:attempts.append(args)
    report_hook=lambda *args,**kwargs:None
    monkeypatch.setattr(call_budget,'reserve',original)
    monkeypatch.setattr(period_report_ai,'reserve',report_hook)
    probe=WorkflowChecks()
    try:
        for _ in range(8):probe.bounded_reserve(100,100,'synthetic-model')
        with pytest.raises(RuntimeError,match='verification_paid_call_cap'):
            probe.bounded_reserve(100,100,'synthetic-model')
        assert len(attempts)==8
    finally:probe.close()
    assert call_budget.reserve is original
    assert period_report_ai.reserve is report_hook


def test_soak_requires_explicit_paid_workflow_scope(tmp_path):
    import subprocess,sys
    from pathlib import Path
    script=Path(__file__).resolve().parents[1]/'scripts/evaluation/benchmark_shared_weights.py'
    result=subprocess.run([sys.executable,str(script),'--root',str(tmp_path),'--soak-seconds','600'],capture_output=True,text=True)
    assert result.returncode==2
    assert 'requires --workflows' in result.stderr
