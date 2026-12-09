"""Operator-reviewed public recipes; never household/client self-approval.

Snapshots and field quotations are reviewed by a human before this trusted
registry is changed. A matching digest proves snapshot integrity, not truth.
All current family/food/portion constraints remain enforced by the caller.
"""
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Literal
from pydantic import Field
from .ai.private_ranking import StrictModel
from .ai.pre_cooking_schema import CulinaryEvidence
from .substitution_search import approved_recipe_url
from .culinary_terms import canonical_food,present

REGISTRY=Path(__file__).resolve().parents[1]/'config/reviewed_external_recipes.json'

class Document(StrictModel):
    url: str=Field(max_length=2000)
    title: str=Field(max_length=200)
    text: str=Field(min_length=1,max_length=100000)
    sha256: str=Field(pattern='^[a-f0-9]{64}$')

class Citation(StrictModel):
    source_index: int=Field(ge=0,le=4)
    quote: str=Field(min_length=1,max_length=4000)

class Line(StrictModel):
    ingredient_id: str=Field(min_length=1,max_length=160)
    source_name: str=Field(min_length=1,max_length=160)
    quantity_g: float=Field(gt=0,le=1000000)
    evidence: Citation

class Step(StrictModel):
    text: str=Field(min_length=1,max_length=2000)
    evidence: Citation

class ReviewedRecipe(StrictModel):
    status: Literal['draft','approved']
    source_recipe_id: str=Field(min_length=1,max_length=160)
    source_reference: dict
    source_ingredient_id: str=Field(min_length=1,max_length=160)
    target_ingredient_id: str=Field(min_length=1,max_length=160)
    name: str=Field(min_length=1,max_length=160)
    servings: float=Field(gt=0,le=80)
    servings_evidence: Citation
    cook_time_minutes: int=Field(gt=0,le=600)
    time_evidence: Citation
    ingredients: list[Line]=Field(min_length=1,max_length=100)
    ingredient_list_evidence: Citation
    steps: list[Step]=Field(min_length=1,max_length=100)
    documents: list[Document]=Field(min_length=1,max_length=5)
    assessment: CulinaryEvidence
    human_review_confirmed: bool=False
    complete_ingredients_confirmed: bool=False
    portion_method_confirmed: bool=False
    reviewed_by: str=Field(default='',max_length=100)
    reviewed_at: str=Field(default='',max_length=10)

def validate_record(raw, *, require_approval=False):
    record=ReviewedRecipe.model_validate(raw)
    if (set(record.source_reference)!={'source','id','release_id','version'} or
        any(not isinstance(v,(str,type(None))) for v in record.source_reference.values())):
        raise ValueError('공개 원본 레시피 참조만 사용해 주세요.')
    if require_approval:
        if (record.status!='approved' or not record.human_review_confirmed or not record.reviewed_by or
            not record.complete_ingredients_confirmed or not record.portion_method_confirmed):
            raise ValueError('외부 레시피의 사람 검토가 완료되지 않았습니다.')
        date.fromisoformat(record.reviewed_at)
    for doc in record.documents:
        if not approved_recipe_url(doc.url) or sha256(doc.text.encode()).hexdigest()!=doc.sha256:
            raise ValueError('공개 레시피 출처/원문 스냅샷을 확인해 주세요.')
    def quote(citation):
        if citation.source_index>=len(record.documents) or citation.quote not in record.documents[citation.source_index].text:
            raise ValueError('레시피 필드의 실제 원문 인용이 없습니다.')
        return citation.quote
    def number(value):return r'(?<![\d.])'+re.escape(f'{value:g}')+r'(?![\d.])'
    if not re.search(r'(?:serves?\s*'+number(record.servings)+r'\b|'+number(record.servings)+r'\s*(?:인분|servings?))',quote(record.servings_evidence),re.I):
        raise ValueError('외부 레시피 인분 근거가 없습니다.')
    if not re.search(number(record.cook_time_minutes)+r'\s*(?:분|minutes?|mins?)',quote(record.time_evidence),re.I):
        raise ValueError('외부 레시피 조리 시간 근거가 없습니다.')
    ingredients_block=quote(record.ingredient_list_evidence)
    for line in record.ingredients:
        text=quote(line.evidence)
        if text not in ingredients_block or not present(text,line.source_name) or not re.search(r'(?<![\d.])'+number(line.quantity_g)+r'\s*(?:g\b|그램)',text,re.I):
            raise ValueError('외부 재료명/실제 g의 원문 근거가 없습니다.')
    for step in record.steps:
        if step.text not in quote(step.evidence):raise ValueError('조리법은 확인한 원문을 사용해 주세요.')
    return record

def reviewed_variants(repo,ctx,source_id):
    from .lg_kini_recommendations import reference
    from .pre_cooking_substitutions import fingerprint
    body=json.loads(REGISTRY.read_text(encoding='utf-8'))
    if set(body)!={'schema_version','recipes'} or body['schema_version']!='reviewed-external-recipes-v1' or not isinstance(body['recipes'],list) or len(body['recipes'])>1000:
        raise ValueError('외부 레시피 검토 목록을 확인해 주세요.')
    results=[]
    for raw in body['recipes']:
        if raw.get('status')!='approved':continue
        record=validate_record(raw,require_approval=True)
        if record.source_recipe_id!=ctx['recipe']['id'] or record.source_ingredient_id!=source_id:continue
        if record.source_reference!=reference(ctx.get('raw_recipe',ctx['recipe'])):continue
        if record.target_ingredient_id not in ctx['ingredients']:continue
        lines=[]
        for line in record.ingredients:
            food=ctx['ingredients'].get(line.ingredient_id)
            if not food or canonical_food(food['name'])!=canonical_food(line.source_name):
                raise ValueError('검토 재료의 식자재 동일성/번역을 확인해 주세요.')
            lines.append({'ingredient_id':line.ingredient_id,'name':food['name'],'original_text':line.source_name,
                'declared_name':line.source_name,'quantity_g':line.quantity_g,'mapping_status':'operator_reviewed'})
        if record.target_ingredient_id not in {i['ingredient_id'] for i in lines}:raise ValueError('대체 재료가 변경안에 없습니다.')
        version=fingerprint(record.model_dump())
        results.append({'id':'reviewed-external:'+version,'name':record.name,'servings':record.servings,
            'servings_status':'source_confirmed','cook_time_minutes':record.cook_time_minutes,
            'release_id':None,'version':version,'ingredients':lines,'ingredients_text':' '.join(i['name'] for i in lines),
            'steps':[s.text for s in record.steps], '_external_review':{
                'target_id':record.target_ingredient_id,'assessment':record.assessment.model_dump(),
                'sources':[{'url':d.url,'title':d.title,'snippet':d.text} for d in record.documents],
                'reviewed_by':record.reviewed_by,'reviewed_at':record.reviewed_at,
                'document_digests':[d.sha256 for d in record.documents]}})
    return results

def recipe_reference(recipe):
    if recipe.get('_ai_adaptation'):
        return {'source':'ai_recipe_adaptation','id':recipe['id'],'version':recipe['id'].split(':',1)[1],'release_id':None}
    if '_external_review' in recipe:
        return {'source':'human_reviewed_external_recipe','id':recipe['id'],'version':recipe['version'],'release_id':None}
    from .lg_kini_recommendations import reference
    return reference(recipe)
