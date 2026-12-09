"""Public culinary hypotheses and quoted evidence; never family profiles."""
from typing import Literal, Annotated
from pydantic import Field
from .private_ranking import StrictModel

PublicTerm = Annotated[str, Field(min_length=1, max_length=160)]
PublicStep = Annotated[str, Field(min_length=1, max_length=2000)]


class PublicRecipe(StrictModel):
    recipe_title: PublicTerm
    ingredients: list[PublicTerm] = Field(min_length=1, max_length=100)
    steps: list[PublicStep] = Field(min_length=1, max_length=100)


class PublicCulinaryPayload(PublicRecipe):
    schema_version: Literal['pre-cooking-public-v1']
    source_term: PublicTerm
    available_replacements: list[PublicTerm] = Field(max_length=24)
    source_role: Literal['solid_protein','vegetable','staple','fruit','seasoning','liquid_sauce','blended_body','binder','dough','finished_noodle','unknown']='unknown'
    replacement_roles: list['PublicRole'] = Field(default_factory=list,max_length=24)


class PublicRole(StrictModel):
    candidate_code: str=Field(pattern=r'^replacement_[1-9][0-9]*$')
    role: Literal['solid_protein','vegetable','staple','fruit','seasoning','liquid_sauce','blended_body','binder','dough','finished_noodle','unknown']
    basis: Literal['recipe_context_inferred']='recipe_context_inferred'


class PublicEvidenceExcerpt(StrictModel):
    source_code: str = Field(pattern=r'^source_[1-9][0-9]*$')
    title: str = Field(max_length=200)
    snippet: str = Field(max_length=1000)


class PublicCulinaryEvidencePayload(PublicCulinaryPayload):
    target_term: PublicTerm
    alternative_recipe: PublicRecipe
    sources: list[PublicEvidenceExcerpt] = Field(max_length=3)


class CulinaryLead(StrictModel):
    target_term: str = Field(min_length=1, max_length=80)
    role_compatible: bool
    method_compatible: bool
    texture_similarity: Literal['similar', 'different', 'unknown']
    comparison: str = Field(max_length=160)


class CulinaryLeads(StrictModel):
    candidates: list[CulinaryLead] = Field(max_length=3)


class EvidenceClaim(StrictModel):
    kind: Literal['same_dish', 'retained_core', 'direct_substitution', 'texture']
    source_code: str = Field(pattern=r'^source_[1-9][0-9]*$')
    quote: str = Field(min_length=1, max_length=1000)


class CulinaryEvidence(StrictModel):
    role_compatible: bool
    method_compatible: bool
    texture_similarity: Literal['similar', 'different', 'unknown']
    comparison: str = Field(max_length=500)
    claims: list[EvidenceClaim] = Field(max_length=12)


class PublicExcerpt(StrictModel):
    url: str = Field(max_length=2000)
    title: str = Field(max_length=200)
    snippet: str = Field(max_length=6000)


class ReviewedPreCookingProof(StrictModel):
    variant_recipe_id: str = Field(min_length=1, max_length=160)
    assessment: CulinaryEvidence
    sources: list[PublicExcerpt] = Field(min_length=1, max_length=5)
