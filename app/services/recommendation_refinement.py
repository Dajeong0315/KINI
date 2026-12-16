"""Active dialogue -> allowlisted recommendation draft, no business DB writes."""
from copy import deepcopy
import json
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from .ollama_options import model_memory_options
from .recommendation_models import RecommendationRequest
from .recipe_cuisine import Cuisine, CUISINE_LABELS
from .recommendation_conditions import ingredient_key

FOCUS = Literal['higher_protein', 'higher_fiber', 'lower_sodium', 'lower_carbohydrate']


class RefinementRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    request_id: int = Field(gt=0)
    text: str = Field(min_length=1, max_length=1000)
    prior_turns: list[Annotated[str, Field(min_length=1, max_length=1000)]] = Field(default_factory=list, max_length=4)
    pending_conditions: dict | None = None
    prior_answers: list[Annotated[str, Field(max_length=500)]] = Field(default_factory=list, max_length=4)
    awaiting_clarification: bool = False
    external_dialogue_consent: bool = False


class RefinementIntent(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    action: Literal['change','confirm','cancel','hold','end','clarify','explain'] = 'change'
    clarification: Literal['none', 'needs', 'ingredient', 'time', 'nutrition', 'unsupported']
    time_change: Literal['set','shorten','lengthen','original'] | None = None
    time_minutes: int | None = Field(default=None, ge=1, le=240)
    cook_time_limit_minutes: int | None = Field(default=None, ge=1, le=240)
    purchase_allowed: bool | None = None
    required_ingredients: list[str] | None = Field(default=None, max_length=20)
    featured_ingredients: list[str] | None = Field(default=None, max_length=20)
    excluded_ingredients: list[str] | None = Field(default=None, max_length=20)
    nutrition_focus: list[FOCUS] | None = Field(default=None, max_length=4)
    cuisine: Cuisine | None = None
    desired_menu: Annotated[str, Field(min_length=1,max_length=100)] | None = None
    unhandled_clauses: list[Annotated[str, Field(min_length=1,max_length=160)]] = Field(default_factory=list,max_length=8)


QUESTIONS = {
    'needs': '어떤 점이 아쉬우세요? 먹고 싶은 재료부터 말씀해 주실래요?',
    'ingredient': '반드시 넣거나 이번 추천에서 빼고 싶은 재료가 무엇인가요?',
    'time': '몇 분 이내에 만들 수 있는 메뉴를 원하세요?',
    'nutrition': '단백질·식이섬유를 늘릴까요, 나트륨·탄수화물을 줄일까요?',
    'unsupported': '현재는 시간·재료·구매 허용·영양 비교 조건을 바꿀 수 있어요. 어떤 조건을 바꿀까요?',
}


EDITABLE = ('cook_time_limit_minutes','purchase_allowed','required_ingredients',
    'featured_ingredients','excluded_ingredients','nutrition_focus','cuisine','desired_menu')

DIALOGUE_POLICY = """Understand the latest Korean cooking recommendation utterance using original/current and previous user+assistant turns. Resolve typos, omitted subjects and pronouns. JSON only.
action: change=edit conditions, confirm=accept ready proposal and recommend NOW, cancel=discard edits, hold=wait without execution, end=stop conversation, explain=answer about current conditions, clarify=missing detail.
Discarding the entire proposed change is cancel; restoring ONLY the time is change/time_change=original.
A short acknowledgment agrees with the immediately preceding assistant act: after 'waiting/keeping', use hold, not confirm.
A question about minutes is explain, never confirm. Approval plus a correction is change. '아니' alone is not a rejection. proposal_ready is not user consent; never confirm without it or while awaiting clarification.
Time edits: time_change=set/shorten/lengthen/original, time_minutes=stated amount. DO NOT calculate final minutes; server calculates. '맨 처음/원래 시간' is original. No stated amount in '더 빨리' -> clarify/time. Explicit amount -> change/none.
Normalize clear phonetic number misspellings in time requests; propose the understood number for review. No numeric expression at all means clarify/time.
Food removal means remove from required/featured AND add to excluded. Merely no longer requiring a food is different from excluding it.
Only changed fields, lists replace preserving unmentioned entries. Main food: required+featured. Resolve ingredient references to exact Korean names already in current conditions or dialogue; never translate them into English. Stock only/no shopping: purchase_allowed=false. Nutrition codes: higher_protein,higher_fiber,lower_sodium,lower_carbohydrate.
Cuisine: korean=한식, western=양식, chinese=중식, japanese=일식, other=기타. Only an explicit cuisine request changes cuisine; preserve every safety/ingredient condition. Unsupported taste requires clarification. desired_menu is an explicitly named dish, never infer one from illness or preferences.
clarification: none,needs,ingredient,time,nutrition,unsupported. Allergies/profiles/participants cannot change. Do not infer nutrition targets from illness, age or body measurements. Unsupported taste/cuisine or other uneditable constraints require clarification; never silently drop a requested clause. List every unsupported or unresolved part in unhandled_clauses; use [] only when the entire utterance is understood. A mixed supported+unsupported request must preserve current conditions and clarify the unresolved clause rather than apply a partial edit. Interpret utterances, but do not perform requests outside these editable fields."""


def local_intent(text, conditions, prior_turns, context=None):
    """Interpret active context; cloud text processing requires explicit opt-in."""
    import os
    import requests
    from .ollama import configured_model
    context=context or {}
    answers=context.get('prior_answers',[])
    answers=answers[-len(prior_turns):] if prior_turns else []
    answers=['']*(len(prior_turns)-len(answers))+answers
    dialogue=[{'user':turn,'assistant':answers[i] if i<len(answers) else ''}
        for i,turn in enumerate(prior_turns)]
    # Keep whole recent pairs; never cut a user's negation in half.
    data={'original':{k:v for k,v in context.get('source_conditions',conditions).items() if k in EDITABLE and v not in (None,[])},
        'current':{k:v for k,v in conditions.items() if k in EDITABLE and v not in (None,[])},
        'proposal_ready':context.get('proposal_ready',False),
        'awaiting_clarification':context.get('awaiting_clarification',False),
        'dialogue':dialogue,'text':text}
    while len(json.dumps(data,ensure_ascii=False).encode())>4000 and data['dialogue']:
        data['dialogue'].pop(0)
    prompt=json.dumps(data,ensure_ascii=False,separators=(',',':'))
    if len(prompt.encode())>4000: raise ValueError('조건 대화가 너무 깁니다.')
    provider=os.getenv('KINI_RECOMMENDATION_DIALOGUE_PROVIDER','local')
    if provider=='openai':
        if context.get('external_dialogue_consent') is not True:
            raise PermissionError('dialogue_consent_required')
        from .ai.dialogue_privacy import sanitize
        data['text'] = sanitize(data['text'])
        data['dialogue'] = [
            {'user': sanitize(turn['user']), 'assistant': sanitize(turn['assistant']) if turn['assistant'] else ''}
            for turn in data['dialogue']
        ]
        from .ai.langchain_ranker import LangChainRanker
        parsed,_=LangChainRanker()._invoke(data,RefinementIntent,DIALOGUE_POLICY,
            max_output_tokens=1536,timeout_seconds=15,
            model=os.getenv('KINI_RECOMMENDATION_DIALOGUE_MODEL','gpt-6.2-sol'),service_tier='ultrafast')
        return RefinementIntent.model_validate(parsed)
    if provider!='local': raise ValueError('dialogue_provider_unavailable')
    schema=RefinementIntent.model_json_schema()
    schema['properties'].pop('cook_time_limit_minutes')
    schema['required']=['action','clarification']
    state={k:v for k,v in data.items() if k not in {'dialogue','text'}}
    messages=[{'role':'system','content':DIALOGUE_POLICY+'\nRecommendation state: '+json.dumps(state,ensure_ascii=False)}]
    for turn in data['dialogue']:
        messages.append({'role':'user','content':turn['user']})
        if turn['assistant']: messages.append({'role':'assistant','content':turn['assistant']})
    messages.append({'role':'user','content':text})
    with requests.Session() as session:
        session.trust_env=False
        response=session.post('http://127.0.0.1:11434/api/chat',json={
            'model':os.getenv('KINI_RECOMMENDATION_INTENT_MODEL',configured_model()),'stream':False,'keep_alive':-1,
            'format':schema,
            'messages':messages,
            'options':model_memory_options({'temperature':0,'num_ctx':2048,'num_predict':180,
                'num_thread':max(1,min(2,os.cpu_count() or 1))})},
            timeout=(1,15),allow_redirects=False)
        response.raise_for_status();body=response.json()
    if response.status_code!=200 or body.get('done') is not True or body.get('prompt_eval_count',0)>=1800:
        raise ValueError('조건 해석을 끝내지 못했습니다.')
    intent=RefinementIntent.model_validate_json(body['message']['content'])
    # The small local model has not passed semantic control acceptance tests.
    # Existing explicit controls remain available in the UI; never let an
    # unverified local guess execute, cancel or end a prepared conversation.
    if intent.action in {'confirm','cancel','end'}:
        return RefinementIntent(action='clarify',clarification='needs')
    return intent


def pending_base(stored, pending, *, model=RecommendationRequest):
    base=model.model_validate(stored).model_dump(mode='json')
    if pending is None: return base
    proposed=model.model_validate(pending).model_dump(mode='json')
    editable={'cook_time_limit_minutes','purchase_allowed','required_ingredients','featured_ingredients','excluded_ingredients','nutrition_focus',
        'excluded_recipe_ids','excluded_catalog_recipe_ids','cuisine','desired_menu','ingredient_preferences'}
    excluded={ingredient_key(name) for name in proposed['excluded_ingredients']}
    preferences=[p for p in base.get('ingredient_preferences',[]) if ingredient_key(p['name']) not in excluded]
    if proposed.get('ingredient_preferences',[]) != preferences:
        raise ValueError('우선 활용 조건을 확인해 주세요.')
    if any(proposed[k]!=base[k] for k in base if k not in editable):
        raise ValueError('조건 대화로 가구·참여자·식사 대상을 바꿀 수 없습니다.')
    return proposed


def minute_number(value):
    if value.isascii() and value.isdigit(): return int(value)
    match=re.fullmatch(r'(?:(?P<h>[일이])?백)?(?:(?P<t>[일이삼사오육칠팔구])?십)?(?P<u>[일이삼사오육칠팔구])?',value)
    if not match or not value: return None
    digits={word:index for index,word in enumerate('일이삼사오육칠팔구',1)}
    return ((digits.get(match['h'],1)*100 if '백' in value else 0)
        +(digits.get(match['t'],1)*10 if '십' in value else 0)+digits.get(match['u'],0))


TIME_NUMBER = r'(?:[0-9]{1,3}|[일이삼사오육칠팔구십백]{1,6})'
TIME_DURATION = rf'(?:(?:{TIME_NUMBER}|[한두세네])시간(?:반|{TIME_NUMBER}분)?|{TIME_NUMBER}분)'
TIME_DIRECTION = r'(?:줄여|늘려)(?:줘요?|주세요)?'


def duration_minutes(value):
    hour, unit, remainder = value.partition('시간')
    if not unit:
        return minute_number(value.removesuffix('분'))
    hours = {'한': 1, '두': 2, '세': 3, '네': 4}.get(hour) or minute_number(hour)
    minutes = 30 if remainder == '반' else minute_number(remainder.removesuffix('분') or '0')
    if hours is None or minutes is None or minutes >= 60:
        return None
    return hours * 60 + minutes


def purchase_change(compact):
    """Only complete statements. Never infer permission from a substring like 가능."""
    prefix = r'(?:(?:부족한|없는|모자란)?(?:식)?재료(?:는|를|가|도)?)?'
    suffix = r'(?:요|해줘요?|해주세요|로바꿔줘요?|으로바꿔줘요?)?'
    negative = (r'(?:구매(?:는|를|가|도)?(?:가능(?:은|을)?)?(?:못해|못하겠어|안해|안돼|하지마|꺼줘|해제해줘)'
                r'|구매(?:불가능|불가|할수없어|할수없어요|하지않을래)|못사|안살래|살수없어)')
    positive = r'(?:구매(?:는|를|가|도)?(?:가능해?|허용|해도돼|할수있어)|살수있어|사도돼)'
    if re.fullmatch(prefix + negative + suffix, compact):
        return False
    if re.fullmatch(prefix + positive + suffix, compact):
        return True
    return None


def fast_intent(text, base):
    """Only complete, unambiguous control phrases bypass local inference."""
    # A punctuation cleanup must never turn 1.5 minutes into 15 minutes.
    if re.search(r'\d[.,]\d',text): return None
    # Keep word boundaries here: compacting "브로콜리 안 먹고 싶어" must
    # not turn the negation into part of an ingredient name.
    preference=re.fullmatch(r'\s*([가-힣]{1,20}?)(?:을|를|도|은|는)?\s+먹고\s*싶(?:어|어요|습니다)[.!?。]*\s*',text)
    if not preference:
        preference=re.fullmatch(r'\s*([가-힣]{1,20}?)(?:이|가|을|를)?\s*(?:주\s*재료|메인)'
            r'(?:인|(?:이|가)\s*되는|(?:로|으로)\s*하는)\s*(?:요리|메뉴)(?:로|으로|을|를)?\s*'
            r'(?:추천해\s*줘요?|추천해\s*주세요|해\s*줘요?|해\s*주세요)[.!?。]*\s*',text)
    if preference:
        food=preference[1]
        if (food in {'그거','이거','저거','그것','다른거','아무거나','뭐든지','메뉴','음식'}
                or food.endswith(('안','못','말고'))):
            return None
        return {'clarification':'none',
            'required_ingredients':list(dict.fromkeys([*base.get('required_ingredients',[]),food])),
            'featured_ingredients':list(dict.fromkeys([*base.get('featured_ingredients',[]),food]))}
    compact=re.sub(r'[\s.!?。]','',text)
    # Entire relative commands only: a second clause must still be interpreted.
    relative=re.fullmatch(r'(?:(?:조리|요리)?시간(?:은|을|는)?)?'
        rf'({TIME_DURATION})(?:만|정도)?(?:더)?({TIME_DIRECTION})',compact)
    if relative:
        minutes=duration_minutes(relative[1])
        if minutes and 1<=minutes<=240:
            return {'clarification':'none','time_change':'shorten' if relative[2].startswith('줄') else 'lengthen',
                    'time_minutes':minutes}
    if re.fullmatch(r'(?:맨처음|원래|처음)시간(?:으로|로)?(?:돌려줘요?|돌려주세요|해줘요?|해주세요)',compact):
        return {'clarification':'none','time_change':'original'}
    if re.fullmatch(r'(?:재료는)?(?:사지말고|구매하지말고)?(?:집에있는|보유한|있는)재료만(?:으로)?'
            r'(?:추천해줘요?|추천해주세요|해줘요?|해주세요)?',compact):
        return {'clarification':'none','purchase_allowed':False}
    for code, label in CUISINE_LABELS.items():
        if re.fullmatch(r'(?:오늘은|이번에는|이번엔)?'+label
                +r'(?:위주로|으로|메뉴로)?(?:(?:다시)?추천(?:해줘요?|해주세요)|바꿔(?:줘요?|주세요)|해줘요?|해주세요)?', compact):
            return {'clarification':'none','cuisine':code}
    if compact in {'별로야','다별로야','메뉴가마음에안들어','메뉴가맘에안들어','마음에안들어','맘에안들어'}:
        return {'clarification':'needs'}
    if re.fullmatch(r'(?:식이섬유|단백질|나트륨|탄수화물)(?:을|를|은|는)?'
            r'(?:늘리지|높이지|줄이지|낮추지)말고(?:지금|현재|기존)조건(?:은|을)?그대로'
            r'(?:해줘요?|해주세요|유지해줘요?)',compact):
        return {'clarification':'none','nutrition_focus':list(base.get('nutrition_focus',[]))}
    if re.fullmatch(r'(?:조리|요리|고리|우리)?(?:제한)?시간(?:은|을|는)?(?:좀|조금)?'
            r'(?:줄여줘요?|늘려줘요?|짧게해줘요?|길게해줘요?)',compact):
        return {'clarification':'time'}
    time_correction=re.fullmatch(r'(?:(?:조리|요리|고리|우리)?시간(?:은|을|는)?)?'
        rf'({TIME_DURATION})말고({TIME_DURATION})(?:으로|로)?(?:바꿔줘요?|바꿔주세요|해줘요?|해주세요)',compact)
    if time_correction:
        previous,minutes=map(duration_minutes,time_correction.groups())
        if previous and minutes and 1<=previous<=240 and 1<=minutes<=240:
            return {'clarification':'none','cook_time_limit_minutes':minutes}
        return None
    remove_verb = r'(?:빼|제외해)\s*(?:줘요?|주세요)'
    correction=re.fullmatch(r'\s*(?:싫어\s*[,，]?\s*)?([가-힣]{1,20}?)'
        r'(?:\s*말고\s*다른\s*걸로|(?:는|은|을|를|도)?\s*(?:좀\s*)?'+remove_verb+r')[.!?。]*\s*',text)
    if correction:
        food=correction[1]
        if (food in {'그거','이거','저거','그것','다른거','구매','구매가능','재료구매','부족한재료구매가능'}
                or any(word in food for word in ('넣고','넣어','포함','빼고','제외','먹고','그리고'))): return None
        key = ingredient_key(food)
        excluded = list(base.get('excluded_ingredients',[]))
        if key not in {ingredient_key(n) for n in excluded}: excluded.append(food)
        return {'clarification':'none','required_ingredients':[n for n in base.get('required_ingredients',[]) if ingredient_key(n)!=key],
            'featured_ingredients':[n for n in base.get('featured_ingredients',[]) if ingredient_key(n)!=key],
            'excluded_ingredients':excluded}
    # Parse a complete narrow grammar, never drop an unknown phrase. For
    # example a cuisine/taste request left over below must reach Ollama.
    rest=text; patch={}; spans=[]; added=set(); removed=set()
    required=list(base.get('required_ingredients',[])); excluded=list(base.get('excluded_ingredients',[]))
    for pattern,remove in (
        (r'(?<![가-힣A-Za-z0-9])([가-힣]{1,20}?)(?:는|은|을|를|도)?\s*(?:꼭|반드시)\s*(?:넣고|넣어줘요?|포함하고|포함해줘요?)',False),
        (r'(?<![가-힣A-Za-z0-9])([가-힣]{1,20}?)(?:는|은|을|를|도)?\s*(?:빼고|제외하고|'+remove_verb+r')',True)):
        for match in re.finditer(pattern,text):
            food=match[1]
            if food in {'그거','이거','저거','그것','다른거','메뉴','음식'}: return None
            spans.append(match.span())
            if remove:
                removed.add(ingredient_key(food))
                required=[n for n in required if ingredient_key(n)!=ingredient_key(food)]
                if ingredient_key(food) not in {ingredient_key(n) for n in excluded}: excluded.append(food)
            else:
                added.add(ingredient_key(food));required=list(dict.fromkeys([*required,food]))
    if added & removed: return {'clarification':'ingredient'}
    featured=[n for n in base.get('featured_ingredients',[]) if ingredient_key(n) not in removed]
    replaced_featured=len(featured)!=len(base.get('featured_ingredients',[]))
    # A replacement target is explicit only when this request also removed a food.
    if excluded!=base.get('excluded_ingredients',[]):
        for match in re.finditer(r'(?<![가-힣A-Za-z0-9])([가-힣]{1,20}?)(?:으로|로)\s*(?:바꿔줘요?|바꿔주세요)',text):
            if match[1] in {'그거','이거','저거','다른거','메뉴','음식'}: return None
            required=list(dict.fromkeys([*required,match[1]]));spans.append(match.span())
            if replaced_featured: featured=list(dict.fromkeys([*featured,match[1]]))
    if spans:
        patch['required_ingredients']=required
        if featured!=base.get('featured_ingredients',[]): patch['featured_ingredients']=featured
        if excluded!=base.get('excluded_ingredients',[]): patch['excluded_ingredients']=excluded
        for start,end in sorted(spans,reverse=True): rest=rest[:start]+rest[end:]
    rest=re.sub(r'[\s.!?。]','',rest)
    if '?' not in text and '？' not in text:
        shopping = purchase_change(re.sub(r'^(?:[,，]|그리고)+', '', rest) if spans else rest)
        if shopping is not None:
            return {'clarification':'none', **patch, 'purchase_allowed':shopping}
    # Reviewed ASR homophones belong only to an explicit duration command.
    # Unknown clauses/negations still remain in rest and cannot be discarded.
    durations=list(re.finditer(r'(?<!\d)(?:(?:조리|요리|고리|우리)?(?:제한)?시간(?:은|을|는)?(?:좀|조금)?)?'
        rf'({TIME_DURATION})(?:안에|이내로|이내|(?:으로|로)(?:{TIME_DIRECTION})?)?',rest))
    if len(durations)>1: return None
    if durations:
        minutes=duration_minutes(durations[0][1])
        if minutes is None or not 1<=minutes<=240: return None
        patch['cook_time_limit_minutes']=minutes
        rest=rest.replace(durations[0][0],'',1)
    inclusion=re.search(r'([가-힣]{1,20}?)(?:는|은|을|를)?(?:꼭|반드시)(?:넣고|넣어줘|포함하고|포함해줘)',rest)
    if inclusion:
        food=inclusion[1]
        if food in {'그거','이거','저거','그것','다른거'}: return None
        patch['required_ingredients']=list(dict.fromkeys([*patch.get('required_ingredients',base.get('required_ingredients',[])),food]))
        rest=rest.replace(inclusion[0],'',1)
    focus=[]
    for nutrient,direction,code in (
        ('단백질',r'많은|높은|풍부한|늘리고|늘려줘요?|높이고|높여줘요?','higher_protein'),
        ('식이섬유',r'많은|높은|풍부한|늘리고|늘려줘요?|높이고|높여줘요?','higher_fiber'),
        ('나트륨',r'적은|낮은|줄이고|줄여줘요?|낮추고|낮춰줘요?','lower_sodium'),
        ('탄수화물',r'적은|낮은|줄이고|줄여줘요?|낮추고|낮춰줘요?','lower_carbohydrate')):
        pattern=nutrient+r'(?:이|가|은|는|을|를|도)?(?:또)?(?:좀더|조금더|더|좀|조금)?(?:'+direction+r')'
        match=re.search(pattern,rest)
        if match: focus.append(code); rest=rest.replace(match[0],'',1)
    if focus: patch['nutrition_focus']=list(dict.fromkeys([*base.get('nutrition_focus',[]),*focus]))
    # Accept only complete request endings. Never erase an unknown clause or
    # a negation just because a supported nutrient appeared earlier.
    ending=(r'(?:(?:추천)?(?:해줘요?|해주세요|해주실래요|해줄래요?|해주시겠어요)'
        r'|바꿔(?:줘요?|주세요|주실래요)|부탁해요?'
        r'|(?:메뉴|요리)(?:으로|로|을|를|도)?|그리고|하고|으로|로|[,，])*')
    if patch and re.fullmatch(ending,rest): return {'clarification':'none',**patch}
    return None


def refine(conditions, text, *, prior_turns=(), prior_answers=(), source_conditions=None,
        proposal_ready=False, awaiting_clarification=False, external_dialogue_consent=False, parser=None, model=RecommendationRequest, audit=None):
    if not isinstance(text,str) or not 0<len(text)<=1000 or len(prior_turns)>4 or any(not isinstance(t,str) or not 0<len(t)<=1000 for t in prior_turns):
        raise ValueError('대화 길이를 확인해 주세요.')
    if type(proposal_ready) is not bool or type(awaiting_clarification) is not bool:
        raise ValueError('대화 상태를 확인해 주세요.')
    if len(prior_answers)>4 or any(not isinstance(t,str) or len(t)>500 for t in prior_answers):
        raise ValueError('대화 길이를 확인해 주세요.')
    base = model.model_validate(conditions).model_dump(mode='json')
    original=model.model_validate(source_conditions or conditions).model_dump(mode='json')
    compact=re.sub(r'[\s.!?。]','',text)
    if '맵지않' in compact:
        if audit is not None:
            audit.update(parser_type='rule',parser_version='refinement-rules-v2',reason_code='unsupported')
        return {'status':'clarification_required','conditions':base,'changed_fields':[],
            'question':'매운맛 조건은 아직 직접 반영할 수 없어요. 기존 조건은 유지할게요. 시간·재료·영양 조건을 바꿀까요?'}
    parsed=parser(text,deepcopy(base),list(prior_turns)) if parser else fast_intent(text,base)
    if audit is not None:
        from .ollama import configured_model
        audit.update(parser_type='rule' if parsed is not None else 'ollama',
            parser_version=('injected-parser-v1' if parser else 'refinement-rules-v2') if parsed is not None
                else 'ollama:'+configured_model()+':contextual-dialogue-v3')
    if parsed is None:
        try:
            parsed=local_intent(text,deepcopy(base),list(prior_turns),{
                'source_conditions':original,'proposal_ready':proposal_ready,
                'awaiting_clarification':awaiting_clarification,'prior_answers':list(prior_answers),
                'external_dialogue_consent':external_dialogue_consent})
            parsed=RefinementIntent.model_validate(parsed)
        except Exception:
            if audit is not None: audit['reason_code']='interpretation_unavailable'
            return {'status':'clarification_required','conditions':base,'changed_fields':[],
                'question':'말씀하신 조건을 끝까지 확인하지 못했어요. 기존 변경안은 유지했어요. 바꿀 부분을 한 번 더 말씀해 주세요.'}
    intent=RefinementIntent.model_validate(parsed)
    patch=intent.model_dump(exclude={'clarification','action','time_change','time_minutes','unhandled_clauses'},exclude_none=True)
    if isinstance(patch.get('desired_menu'), str):
        # The dialogue model can echo the Korean request particle as part of
        # the dish name ("볶음우동 메뉴로"). The catalog stores only the dish.
        patch['desired_menu']=re.sub(r'\s*(?:메뉴|요리)(?:로|으로)$','',patch['desired_menu']).strip()
    if intent.unhandled_clauses:
        if audit is not None: audit['reason_code']='unsupported'
        return {'status':'clarification_required','conditions':base,'changed_fields':[],
            'question':'말씀하신 조건 중 아직 확인하지 못한 부분이 있어요. 기존 조건은 유지했어요. 시간·재료·구매 허용·영양 조건으로 다시 알려 주세요.'}
    if intent.action=='change' and intent.time_change:
        minutes=intent.time_minutes
        current=base.get('cook_time_limit_minutes')
        if intent.time_change=='original': minutes=original.get('cook_time_limit_minutes')
        elif minutes is None or (intent.time_change!='set' and current is None):
            minutes=0
        elif intent.time_change=='shorten': minutes=current-minutes
        elif intent.time_change=='lengthen': minutes=current+minutes
        if minutes is not None and not 1<=minutes<=240:
            intent.clarification='time';patch={}
        elif intent.clarification in {'none','time'}:
            patch['cook_time_limit_minutes']=minutes;intent.clarification='none'
    if intent.action=='explain':
        minutes=base.get('cook_time_limit_minutes')
        summary=(f"현재 조건은 조리 시간 {minutes}분 이내, " if minutes else '현재 조건은 시간 제한 없이, ')
        summary+='부족한 재료 구매 허용이에요.' if base.get('purchase_allowed') else '보유한 재료만 사용해요.'
        return {'action':'explain','status':'conditions_proposed' if proposal_ready else 'clarification_required',
            'conditions':base,'changed_fields':[],'message':summary+(' 이 조건으로 다시 추천할까요?' if proposal_ready else ''),
            'question':summary+(' 이 조건으로 다시 추천할까요?' if proposal_ready else '')}
    if intent.action=='confirm':
        denied=re.search(r'(?:추천|진행|적용)(?:은|을|는|도)?\s*(?:하지|안|말)|(?<![가-힣])(?:안|못)\s*(?:추천|진행|적용)',text)
        if not proposal_ready or awaiting_clarification or patch or intent.time_change is not None or intent.time_minutes is not None or denied:
            return {'status':'clarification_required','conditions':base,'changed_fields':[],
                'question':'적용할 변경안을 먼저 확인할게요. 어떤 조건으로 다시 추천할까요?'}
        return {'action':'confirm','status':'conditions_proposed','conditions':base,'changed_fields':[],
            'message':'방금 확인한 변경안으로 다시 추천할게요.'}
    if intent.action=='cancel':
        return {'action':'cancel','status':'clarification_required','conditions':original,'changed_fields':[],
            'question':'변경안을 취소하고 원래 추천 조건으로 돌아갔어요. 어떤 점을 바꿀까요?'}
    if intent.action in {'hold','end'}:
        return {'action':intent.action,'status':'conditions_proposed' if proposal_ready else 'clarification_required',
            'conditions':base,'changed_fields':[],
            'message':'기존 메뉴와 변경안을 유지할게요.' if intent.action=='hold' else '조건 조정을 마쳤어요.'}
    if intent.action=='clarify' and intent.clarification=='none':
        intent.clarification='needs'

    if audit is not None:
        audit['reason_code']=intent.clarification if intent.clarification!='none' else 'needs'
        audit['extracted_changes']={'clarification':intent.clarification}
    if intent.clarification != 'none' or not patch:
        return {'status':'clarification_required', 'question':QUESTIONS.get(intent.clarification, QUESTIONS['needs']),
            'conditions':base, 'changed_fields':[]}
    excluded={ingredient_key(name) for name in patch.get('excluded_ingredients',base['excluded_ingredients'])}
    preferences=[p for p in base.get('ingredient_preferences',[]) if ingredient_key(p['name']) not in excluded]
    try:
        draft = model.model_validate({**base, **patch, 'ingredient_preferences':preferences,
            'excluded_recipe_ids':[], 'excluded_catalog_recipe_ids':[]}).model_dump(mode='json')
    except ValidationError:
        if audit is not None: audit['reason_code']='ingredient'
        return {'status':'clarification_required',
            'question':'재료의 필수 포함·제외가 충돌하거나 조건을 확인할 수 없어요. 이번에 꼭 넣을 재료와 뺄 재료를 구분해 주세요.',
            'conditions':base, 'changed_fields':[]}
    if audit is not None:
        audit['extracted_changes']={'clarification':intent.clarification,**patch}
    changed = [key for key in patch if draft[key] != base[key]]
    if not changed:
        return {'status':'conditions_proposed', 'conditions':base, 'changed_fields':[],
            'message':'이미 반영된 조건입니다. 현재 변경안을 유지합니다. 확인 후 다시 추천할 수 있어요.'}
    return {'status':'conditions_proposed', 'conditions':draft, 'changed_fields':changed,
        'message':'이번 추천의 조건 변경안입니다. 확인 후 다시 추천하면 이전 더 보기 제외 목록을 초기화합니다.'}
