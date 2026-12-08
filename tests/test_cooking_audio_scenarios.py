"""Script-based regression goals for A01-A19; no audio or model inference."""
from copy import deepcopy
import pytest
from test_cooking_context import context, turn
from app.services import cooking_context_ai as ai

SCRIPT={1:'소금 좀 더 넣었어.',2:'조리 끝났어.',3:'삼 그램.',4:'그거 사 그램으로 고쳐줘.',5:'그건 취소해.',6:'소금 이 그램 넣고 설탕 삼 그램 넣었어.',7:'아까 그거 민수 것에만 넣은 거야.',8:'모르겠어.',9:'삼.',10:'얼마나 더 익혀야 돼?',11:'아니, 소금 말고 설탕이었어.',12:'소금은 안 넣었어.',13:'계란 한 알 더 넣었어.',14:'그거 엄마 것에만 넣었어.',15:'땅콩 넣을게.',16:'달걀 대신 두부 반 모 넣었어.',17:'삼 그램인지 사 그램인지 모르겠어.',18:'잠깐 멈춰줘.',19:'계속하자.'}

def scenario(ctx,n,text=None):
    ctx=deepcopy(ctx);ctx['ingredients'].append({'ingredient_id':5,'name':'두부','aliases':['두부']})
    prev=turn(ctx)
    if n in {2,3,8,9,10,17}:
        prev=turn(ctx,prev,'소금 좀 더 넣었어')
        if n!=2:prev=turn(ctx,prev,action='complete')
    if n in {4,5,7,11,14}:prev=turn(ctx,prev,'소금 2g 더 넣었어')
    if n==7:prev=turn(ctx,prev,'설탕 3g 넣었어')
    if n==19:prev=turn(ctx,prev,action='pause')
    before=deepcopy(prev['state']['capture'])
    out=turn(ctx,prev,SCRIPT[n] if text is None else text)
    c=out['state']['capture']['changes'];state=out['state'];ok=False
    if n==1:ok=len(c)==1 and c[0]['operation']=='add' and c[0]['quantity'] is None and bool(out['answer'])
    elif n==2:ok=state['capture']['phase']=='review' and state['conversation_context']['pending_question']['kind']=='quantity'
    elif n==3:ok=len(c)==1 and c[0]['quantity']==3 and c[0]['unit']=='g'
    elif n==4:ok=len(c)==1 and c[0]['quantity']==4 and c[0]['operation']=='add'
    elif n==5:ok=not c
    elif n==6:ok=[(x['ingredient_id'],x['quantity'],x['operation']) for x in c]==[(1,2,'set'),(2,3,'set')]
    elif n==7:ok=len(c)==2 and c[-1]['member_id']==9 and c[-1]['ingredient_id']==2 and c[-1]['quantity']==3
    elif n==8:ok=c[0]['quantity'] is None and state['conversation_context']['pending_question'] is None and bool(out['answer'])
    elif n in {9,17}:ok=state['capture']==before and bool(out['answer'])
    elif n==10:ok=state['capture']==before and state['conversation_context']['pending_question']['kind']=='quantity' and bool(out['answer'])
    elif n==11:ok=len(c)==1 and c[0]['ingredient_id']==2 and c[0]['quantity']==2 and c[0]['operation']=='add'
    elif n==12:ok=len(c)==1 and c[0]['operation']=='exclude'
    elif n==13:ok=len(c)==1 and c[0]['ingredient_id']==4 and c[0]['quantity']==1 and c[0]['unit']=='알'
    elif n==14:ok=c==before['changes'] and bool(out['answer'])
    elif n==15:ok=not c and out['reason_code']=='safety_confirmation_required'
    elif n==16:ok=len(c)==2 and c[0]['ingredient_id']==4 and c[0]['operation']=='exclude' and c[1]['ingredient_id']==5 and c[1]['quantity']==.5 and c[1]['unit']=='모'
    elif n==18:ok=state['mode']=='paused' and state['capture']==before
    elif n==19:ok=state['mode']=='listening' and state['capture']==before
    return ok,out

@pytest.mark.parametrize('number',range(1,20))
def test_recording_script_scenario(context,number):
    ok,out=scenario(context,number)
    assert ok,{'number':number,'answer':out['answer'],'capture':out['state']['capture']}


@pytest.mark.parametrize('spoken,value',[('삼 그램',3),('사그램',4),('이 그램',2),('십이 그램',12),('이십삼그램',23),('백오그램',105)])
def test_spoken_sino_numbers_keep_explicit_unit(spoken,value):
    from app.services.cooking_capture import quantity
    assert quantity(spoken)==(value,'g')

@pytest.mark.parametrize('spoken',['이삼그램','십백그램','삼그램인지 사그램인지','계란 열두 알','계란 한 알 반'])
def test_ambiguous_quantities_do_not_select_a_partial_number(spoken):
    from app.services.cooking_capture import quantity
    assert quantity(spoken)==(None,None)


def test_clear_compound_does_not_wait_for_optional_model(context):
    def forbidden(*args):pytest.fail('Explicit clauses must use local rules')
    out=turn(context,turn(context),'소금 2g 넣고 설탕 3g 넣었어',interpret=forbidden)
    assert [(c['quantity'],c['operation']) for c in out['state']['capture']['changes']]==[(2,'set'),(3,'set')]


def test_retarget_does_not_overwrite_an_existing_personal_record(context):
    prev=turn(context,turn(context),'민수 것에는 설탕 5g 넣었어')
    prev=turn(context,prev,'설탕 3g 넣었어')
    before=deepcopy(prev['state']['capture']['changes'])
    out=turn(context,prev,'아까 그거 민수 것에만 넣은 거야')
    assert out['state']['capture']['changes']==before
    assert '이미 있어' in out['answer']


def test_ambiguous_compound_cannot_partially_overwrite_draft(context):
    prev=turn(context,turn(context),'소금 5g 넣었어')
    out=turn(context,prev,'소금 2g 넣고 설탕 3g인지 4g인지 모르겠어')
    assert out['state']['capture']['changes']==prev['state']['capture']['changes']



def test_pending_other_ingredient_blocks_ambiguous_retarget(context):
    prev=turn(context,turn(context),'소금 더 넣었어')
    prev=turn(context,prev,'설탕 3g 넣었어')
    prev=turn(context,prev,action='complete')
    before=deepcopy(prev['state']['capture']['changes'])
    out=turn(context,prev,'아까 그거 민수 것에만 넣은 거야')
    assert out['state']['capture']['changes']==before


def test_existing_exclusion_is_not_retargeted_as_if_it_were_actual_use(context):
    prev=turn(context,turn(context),'소금 안 넣었어')
    out=turn(context,prev,'아까 그거 민수 것에만 넣은 거야')
    assert out['state']['capture']['changes']==prev['state']['capture']['changes']


def test_compound_repeated_additions_accumulate_only_same_units(context):
    prev=turn(context,turn(context),'소금 2g 더 넣었어')
    out=turn(context,prev,'소금 3g 더 넣고 설탕 4g 넣었어')
    assert [(c['quantity'],c['operation']) for c in out['state']['capture']['changes']]==[(5,'add'),(4,'set')]


@pytest.mark.parametrize('utterance',['과일그램','소금삼그램','소금이그램'])
def test_korean_numerals_embedded_in_words_are_not_inferred(utterance):
    from app.services.cooking_capture import quantity
    assert quantity(utterance)==(None,None)


@pytest.mark.parametrize('phrase',['아까 그거 민수 거에만 넣은 거야','그거 민수 것만 넣었어'])
def test_colloquial_named_person_retarget_keeps_original_quantity(context,phrase):
    prev=turn(context,turn(context),'소금 2g 더 넣었어')
    out=turn(context,prev,phrase)
    c=out['state']['capture']['changes']
    assert len(c)==1 and c[0]['member_id']==9 and c[0]['quantity']==2


@pytest.mark.parametrize('phrase,n',[('계란 하나 더 넣었어',1),('달걀 둘 넣었어',2),('계란 하나만 넣었어',1)])
def test_explicit_egg_count_words_use_reviewed_count_unit(context,phrase,n):
    out=turn(context,turn(context),phrase)
    c=out['state']['capture']['changes'][0]
    assert c['quantity']==n and c['unit']=='알'


@pytest.mark.parametrize('phrase',['소금 하나 넣었어','계란 하나 반 넣었어'])
def test_count_shortcut_never_infers_unknown_unit_or_partial_amount(context,phrase):
    out=turn(context,turn(context),phrase)
    assert out['state']['capture']['changes'][0]['quantity'] is None


@pytest.mark.parametrize('phrase',['아까 그거, 민수 것에만 넣은 거야.','아까 그거는 민수 거에만 넣은 거야.'])
def test_named_retarget_accepts_punctuation_and_deictic_particle(context,phrase):
    prev=turn(context,turn(context),'설탕 3g 넣었어')
    out=turn(context,prev,phrase)
    c=out['state']['capture']['changes']
    assert len(c)==1 and c[0]['member_id']==9 and c[0]['quantity']==3


@pytest.mark.parametrize('phrase',['계란하나 더 넣었어.','계란 하나더 넣었어.','계란하나를넣었어.'])
def test_explicit_egg_count_survives_speech_word_spacing(context,phrase):
    out=turn(context,turn(context),phrase)
    c=out['state']['capture']['changes'][0]
    assert c['quantity']==1 and c['unit']=='알'


@pytest.mark.parametrize('phrase',['계란하나하나 넣었어','계란하나반 넣었어','계란 하나그램 넣었어','소금하나 넣었어'])
def test_spacing_shortcut_never_truncates_or_infers_unknown_units(context,phrase):
    out=turn(context,turn(context),phrase)
    assert out['state']['capture']['changes'][0]['quantity'] is None


@pytest.mark.parametrize('phrase',['아까 그거, 엄마 것에만 넣은 거야.','아까 그거, 민수 것에만 넣지 않았어.','아까 그거, 민수 것에만 넣었어?'])
def test_punctuation_normalization_does_not_guess_target_or_reverse_negation(context,phrase):
    prev=turn(context,turn(context),'설탕 3g 넣었어')
    out=turn(context,prev,phrase)
    assert out['state']['capture']['changes']==prev['state']['capture']['changes']


def test_bare_native_count_still_requires_unit(context):
    prev=turn(context,turn(context),'소금 더 넣었어')
    prev=turn(context,prev,action='complete')
    out=turn(context,prev,'하나')
    assert out['state']['capture']==prev['state']['capture']
    assert '단위' in out['answer']


@pytest.mark.parametrize('phrase',['계란국 하나 넣었어','달걀말이 하나 넣었어'])
def test_count_shortcut_does_not_treat_compound_food_as_one_egg(context,phrase):
    out=turn(context,turn(context),phrase)
    assert out['state']['capture']['changes'][0]['quantity'] is None


@pytest.mark.parametrize('text', ['아까 그거 민수껏에만 넣은 거야', '아까 그거 민수 껏에만 넣은 거야'])
def test_observed_asr_possessive_keeps_latest_record_and_amount(context,text):
    ok,out=scenario(context,7,text)
    assert ok
    changes=out['state']['capture']['changes']
    assert changes[0]['member_id'] is None and changes[0]['quantity']==2
    assert changes[1]['member_id']==9 and changes[1]['quantity']==3


def test_ambiguous_observed_egg_location_particle_requires_quantity_at_end(context):
    # '하나에' can describe where an ingredient was added. Never silently erase
    # a location particle to turn a possible ASR error into a confirmed count.
    out=turn(context,turn(context),'계란 하나에 더 넣었어')
    change=out['state']['capture']['changes'][0]
    assert change['quantity'] is None and change['unit'] is None
    out=turn(context,out,action='complete')
    pending=out['state']['conversation_context']['pending_question']
    assert pending['kind']=='quantity' and pending['ingredient_id']==4
    out=turn(context,out,'한 알')
    change=out['state']['capture']['changes'][0]
    assert change['quantity']==1 and change['unit']=='알'


@pytest.mark.parametrize('text', ['아까 그거 민수껏에만 넣은 거야', '아까 그거 철수껏에만 넣은 거야'])
def test_observed_possessive_never_overwrites_or_guesses_person(context,text):
    prev=turn(context,turn(context),'민수 것에는 설탕 5g 넣었어')
    prev=turn(context,prev,'설탕 3g 넣었어')
    before=deepcopy(prev['state']['capture']['changes'])
    out=turn(context,prev,text)
    assert out['state']['capture']['changes']==before


def test_offline_followup_checker_requires_question_and_explicit_count(context):
    import ast
    from pathlib import Path
    tree=ast.parse(Path('scripts/offline_audio/run.py').read_text(encoding='utf-8'))
    fn=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='check_followup')
    ns={}
    exec(compile(ast.Module(body=[fn],type_ignores=[]),'<checker-test>','exec'),ns)
    check=ns['check_followup']
    result=check(context,scenario,turn,'계란 하나에 더 넣었어','한 알')
    assert result['behavior_pass'] and result['quantity_question_asked']
    assert not check(context,scenario,turn,'계란 하나에 더 넣었어','삼')['behavior_pass']
    assert not check(context,scenario,turn,'계란 한 알 더 넣었어','한 알')['behavior_pass']


def test_legacy_silence_cannot_pass_on_generic_engine_failure():
    import ast
    from pathlib import Path
    from app.services.errors import ServiceError
    tree=ast.parse(Path('scripts/offline_audio/run.py').read_text(encoding='utf-8'))
    fn=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='is_silence_rejection')
    ns={}
    exec(compile(ast.Module(body=[fn],type_ignores=[]),'<checker-test>','exec'),ns)
    check=ns['is_silence_rejection']
    assert not check(ServiceError('音声 runtime failure'))
    no_speech=ServiceError('음성에서 전사할 내용을 찾지 못했습니다. 더 선명한 한국어 음성 파일을 사용해 주세요.')
    assert check(no_speech)
    no_speech.__cause__=RuntimeError('engine failed')
    assert not check(no_speech)


def test_reviewed_asr_food_correction_still_passes_catalog_safety_rules(context):
    from app.services.local_stt import _checked_transcript
    context=deepcopy(context)
    context['ingredients'].append({'ingredient_id':6,'name':'브로콜리','aliases':['브로콜리']})
    context['blocked_ids'].append(6)
    out=turn(context,turn(context),_checked_transcript('드로콜리 넣었어'))
    assert out['reason_code']=='safety_confirmation_required'
    assert not out['state']['capture']['changes']
