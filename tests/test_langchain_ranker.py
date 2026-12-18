"""Exercise the installed LangChain/OpenAI SDK against an offline HTTP transport."""
import json
import pytest


@pytest.mark.parametrize('scenario,expected',[
    ('family_ok',None),('timeout','ai_timeout'),('http_rejected','ai_request_rejected'),
    ('incomplete','ai_output_incomplete'),('refusal','ai_refusal'),('invalid','ai_output_invalid')])
def test_family_sdk_failure_codes_do_not_retain_provider_text(monkeypatch,scenario,expected):
    pytest.importorskip('langchain_openai')
    import httpx
    from app.services.ai.langchain_ranker import LangChainRanker,RankingCallError
    from app.services.ai import call_budget
    monkeypatch.setenv('OPENAI_API_KEY','synthetic-key-only')
    monkeypatch.setenv('OPENAI_RECOMMENDATION_MODEL','gpt-6-luna')
    monkeypatch.setattr(call_budget,'reserve',lambda *args:None)
    for key in ('LANGCHAIN_TRACING','LANGCHAIN_TRACING_V2','LANGSMITH_TRACING'):monkeypatch.delenv(key,raising=False)
    selection={'adjustments':[{'participant_code':'person_1','actions':[{'kind':'keep',
        'ingredient_code':None,'ingredient_term':None,'delta_g':None,'portion_multiplier':None,'reason_codes':['age_context']}]}]}
    calls=[]
    def send(client,request,**kwargs):
        calls.append(1)
        if scenario=='timeout':raise httpx.ReadTimeout('sk-SENSITIVE',request=request)
        if scenario=='http_rejected':return httpx.Response(400,request=request,json={'error':{'message':'sk-SENSITIVE','type':'invalid_request_error','code':'invalid_json_schema'}})
        status='incomplete' if scenario=='incomplete' else 'completed'
        wire={'people':{'person_1':{'actions':selection['adjustments'][0]['actions']}}}
        content=[{'type':'refusal','refusal':'sk-SENSITIVE'}] if scenario=='refusal' else [
            {'type':'output_text','text':json.dumps({} if scenario=='invalid' else wire),'annotations':[]}]
        data={'id':'resp_synthetic','object':'response','status':status,'created_at':1,'model':'gpt-6-luna',
            'output':[{'id':'msg_synthetic','type':'message','status':status,'role':'assistant','content':content}],
            'usage':{'input_tokens':100,'output_tokens':1536 if scenario=='incomplete' else 100,'total_tokens':1636 if scenario=='incomplete' else 200}}
        if scenario=='incomplete':data['incomplete_details']={'reason':'max_output_tokens'}
        return httpx.Response(200,request=request,json=data)
    monkeypatch.setattr(httpx.Client,'send',send)
    ranker=LangChainRanker();payload={'schema_version':'family-meal-v1','meal':{'ingredients':[],'ingredients_text':'토마토 50g'},
        'participants':[{'participant_code':'person_1','age_band':{'lower':30,'upper':40},'bmi_band':None,
            'goal_codes':[],'daily_target_intervals':{}}]}
    if expected:
        with pytest.raises(RankingCallError) as result:ranker.family_adjustments(payload)
        assert result.value.code==expected
        assert 'SENSITIVE' not in str(result.value) and 'SENSITIVE' not in str(result.value.diagnostics)
    else:assert ranker.family_adjustments(payload)[0]==selection
    assert len(calls)==1


@pytest.mark.parametrize('operation,model,effort', [
    ('menu', 'gpt-6-luna', 'none'),
    ('menu', 'gpt-6.2-sol', 'low'),
    ('substitution', 'gpt-6-luna', None),
    ('pre_cooking_leads', 'gpt-6-luna', None),
])
def test_sdk_responses_schema_and_minimal_payload(monkeypatch, operation, model, effort):
    pytest.importorskip('langchain_openai')
    import httpx
    from app.services.ai.langchain_ranker import LangChainRanker
    from app.services.ai import call_budget
    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic-key-only')
    monkeypatch.setenv('OPENAI_RECOMMENDATION_MODEL', model)
    for key in ('LANGCHAIN_TRACING', 'LANGCHAIN_TRACING_V2', 'LANGSMITH_TRACING'):
        monkeypatch.delenv(key, raising=False)
    reservations, requests = [], []
    monkeypatch.setattr(call_budget, 'reserve', lambda *args: reservations.append(args))
    selection = {
        'menu': {'recommendations': [{'candidate_code': 'candidate_1', 'reason_codes': ['time_fit']}]},
        'substitution': {'candidate_codes': ['candidate_1']},
        'pre_cooking_leads': {'candidates': []},
    }[operation]
    def send(client, request, **kwargs):
        assert str(request.url) == 'https://api.openai.com/v1/responses'
        body = json.loads(request.content)
        requests.append(body)
        assert body['store'] is False and body['model'] == model
        if effort is None:
            assert 'reasoning' not in body
        else:
            assert body['reasoning'] == {'effort': effort}
        assert body['text']['format']['type'] == 'json_schema'
        assert body['text']['format']['strict'] is True
        return httpx.Response(200, request=request, json={'id': 'resp_synthetic', 'object': 'response',
            'status': 'completed', 'created_at': 1, 'model': model,
            'output': [{'id': 'msg_synthetic', 'type': 'message', 'status': 'completed', 'role': 'assistant',
                'content': [{'type': 'output_text', 'text': json.dumps(selection), 'annotations': []}]}],
            'usage': {'input_tokens': 100, 'output_tokens': 20, 'total_tokens': 120}})
    monkeypatch.setattr(httpx.Client, 'send', send)
    nutrition = dict(energy_kcal=100., protein_g=10., carbohydrate_g=20., fat_g=1., sodium_mg=5.)
    ranker = LangChainRanker()
    if operation == 'pre_cooking_leads':
        output, meta = ranker.pre_cooking_leads({'source_ingredient': '두부'})
    elif operation == 'substitution':
        output, meta = ranker.rank_substitutions({'schema_version': 'private-substitution-v1',
            'goal': 'higher_protein', 'original_nutrition_per_serving': nutrition,
            'candidates': [{'candidate_code': 'candidate_1', 'nutrition_per_serving': nutrition}]})
    else:
        output, meta = ranker.rank({'schema_version': 'private-ranking-v1', 'meal_type': 'dinner',
            'purchase_allowed': False, 'cook_time_limit_minutes': 30, 'goal_codes': ['protein_management'],
            'candidates': [{'candidate_code': 'candidate_1', 'nutrition_per_serving': nutrition,
                'cook_time_minutes': 20, 'stock': 'complete', 'disliked_matches': 0, 'recent_meals_7d': 0}]})
    assert output == selection and meta['usage']['total_tokens'] == 120
    assert len(requests) == len(reservations) == 1


@pytest.mark.parametrize('tier',['default','ultrafast'])
def test_context_dialogue_uses_explicit_reviewed_model_low_reasoning_and_no_storage(monkeypatch,tier):
    pytest.importorskip('langchain_openai')
    import httpx
    from app.services.ai.langchain_ranker import LangChainRanker
    from app.services.ai import call_budget
    from app.services.recommendation_refinement import RefinementIntent
    monkeypatch.setenv('OPENAI_API_KEY','synthetic-key-only')
    monkeypatch.setenv('OPENAI_RECOMMENDATION_MODEL','gpt-6-luna')
    calls=[];reservations=[]
    monkeypatch.setattr(call_budget,'reserve',lambda *args:reservations.append(args))
    def send(client,request,**kwargs):
        body=json.loads(request.content);calls.append(body)
        assert body['model']=='gpt-6.2-sol' and body['reasoning']['effort']=='low' and body['store'] is False
        assert body['service_tier']==tier
        return httpx.Response(200,request=request,json={'id':'resp_synthetic','object':'response','status':'completed',
            'created_at':1,'model':'gpt-6.2-sol','output':[{'id':'msg_synthetic','type':'message','role':'assistant','status':'completed',
            'content':[{'type':'output_text','text':json.dumps({'action':'confirm','clarification':'none'}),'annotations':[]}]}],
            'usage':{'input_tokens':100,'output_tokens':40,'total_tokens':140}})
    monkeypatch.setattr(httpx.Client,'send',send)
    output,_=LangChainRanker()._invoke({'synthetic':True},RefinementIntent,'Interpret this test.',model='gpt-6.2-sol',max_output_tokens=1536,service_tier=tier)
    assert output['action']=='confirm' and len(calls)==len(reservations)==1
    assert reservations[0][2]=='gpt-6.2-sol'
    if tier=='ultrafast':assert reservations[0][3]=='ultrafast'
