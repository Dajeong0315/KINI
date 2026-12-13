from typing import Annotated, List, Optional
from pydantic import BaseModel, Field, ConfigDict, model_validator
from typing import Literal
from .quantity_models import QuantityInput
from .recipe_cuisine import Cuisine
from .recommendation_conditions import IngredientRule

IngredientName = Annotated[str, Field(strict=True, min_length=1, max_length=60, pattern=r'^[가-힣A-Za-z][가-힣A-Za-z ·()\-]*$')]

class RecommendationRequest(BaseModel):
    household_id: int = Field(gt=0)
    participant_ids: List[int] = Field(min_length=1)
    meal_type: str = Field(min_length=1,max_length=30)
    cook_time_limit_minutes: Optional[int] = Field(default=None,gt=0)
    purchase_allowed: bool = False
    desired_menu: Optional[str] = None
    cuisine: Cuisine | None = None
    ingredient_preferences: list[IngredientRule] = Field(default_factory=list, max_length=20)
    excluded_ingredients: List[str] = Field(default_factory=list)
    required_ingredients: list[IngredientName] = Field(default_factory=list, max_length=20)
    featured_ingredients: list[IngredientName] = Field(default_factory=list, max_length=20)
    nutrition_focus: list[Literal['higher_protein','higher_fiber','lower_sodium','lower_carbohydrate']] = Field(default_factory=list, max_length=4)

    @model_validator(mode='after')
    def required_ingredient_conditions(self):
        from .recipe_combinations import canonical
        names = [canonical(name) for name in self.required_ingredients]
        if any(not name for name in names) or len(names) != len(set(names)):
            raise ValueError('필수 재료는 중복 없이 입력해 주세요.')
        featured=[canonical(name) for name in self.featured_ingredients]
        if any(not name for name in featured) or len(featured)!=len(set(featured)):
            raise ValueError('주재료는 중복 없이 입력해 주세요.')
        self.required_ingredients=[*self.required_ingredients,
            *(label for label,name in zip(self.featured_ingredients,featured) if name not in names)]
        names=[canonical(name) for name in self.required_ingredients]
        if len(names)>20: raise ValueError('필수 재료는20개 이내로 입력해 주세요.')
        if set(names) & {canonical(name) for name in self.excluded_ingredients}:
            raise ValueError('같은 재료를 필수 포함과 제외로 함께 지정할 수 없습니다.')
        preference_names = [canonical(rule.name) for rule in self.ingredient_preferences]
        excluded = {canonical(name) for name in self.excluded_ingredients}
        if len(set(preference_names)) != len(preference_names) or set(preference_names) & excluded:
            raise ValueError('우선 활용·선택 재료가 중복되거나 제외 조건과 충돌합니다.')
        if any(rule.role == 'exclude' or (rule.role != 'optional' and rule.priority is None)
               or (rule.role == 'required' and canonical(rule.name) not in names)
               or (rule.role == 'main' and canonical(rule.name) not in featured)
               for rule in self.ingredient_preferences):
            raise ValueError('우선 활용·선택 재료의 형식을 확인해 주세요.')
        return self
    excluded_recipe_ids: List[int] = Field(default_factory=list)
    excluded_catalog_recipe_ids: List[Annotated[str, Field(min_length=1, max_length=128)]] = Field(default_factory=list, max_length=200)

class InventoryRecommendationRequest(RecommendationRequest):
    inventory_recipe_external_id: str = Field(min_length=1, max_length=128)

class MealSessionRequest(BaseModel):
    household_id: int = Field(gt=0)
    participant_ids: List[int] = Field(min_length=1)
    meal_type: str = Field(min_length=1,max_length=30)

class MealRecordItem(BaseModel):
    member_id: int = Field(gt=0)
    servings: float = Field(gt=0,le=10)

class MealRecordRequest(BaseModel):
    session_id: int = Field(gt=0)
    recipe_id: int = Field(gt=0)
    eaten_at: str
    items: List[MealRecordItem] = Field(min_length=1)

class ConversationRequest(BaseModel):
    household_id: int = Field(gt=0)
    meal_session_id: Optional[int] = Field(default=None, gt=0)
    purpose: Literal['recommendation', 'cooking', 'feedback', 'general']

class MessageRequest(BaseModel):
    role: Literal['user']
    content: str = Field(min_length=1, max_length=1000)
    member_id: Optional[int] = Field(default=None, gt=0)

class FeedbackRequest(BaseModel):
    candidate_recipe_id: int = Field(gt=0)
    action: Literal['selected', 'rejected', 'cooked', 'skipped', 'rated']
    rating: Optional[int] = Field(default=None, ge=1, le=5)
    member_id: Optional[int] = Field(default=None, gt=0)
    reason_code: Optional[str] = Field(default=None, max_length=150)
    reason_text: Optional[str] = Field(default=None, max_length=500)

class PreferenceSignal(BaseModel):
    feature_type: Literal['ingredient', 'recipe', 'cuisine', 'cooking_method', 'taste', 'cook_time', 'meal_type']
    feature_value: str = Field(min_length=1, max_length=100)
    signal: Literal['prefer', 'avoid']

class CookingAdjustmentRequest(BaseModel):
    member_id: Optional[int] = Field(default=None, gt=0)
    ingredient: str = Field(min_length=1, max_length=100)
    action: Literal['added', 'removed']

class CookingSessionRequest(BaseModel):
    meal_session_id: int = Field(gt=0)
    recommendation_request_id: int = Field(gt=0)
    recipe_id: int = Field(gt=0)

class CookingChangeRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ingredient: str = Field(min_length=1, max_length=100)
    quantity_g: float = Field(ge=0, le=10000, allow_inf_nan=False)

class SubstitutionQuery(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    source_ingredient_id: int = Field(gt=0)
    goal: Literal['higher_protein', 'lower_carbohydrate', 'lower_sodium', 'compare'] = 'compare'

class SubstitutionEvidenceRequest(SubstitutionQuery):
    target_ingredient_id: int = Field(gt=0)

class SubstitutionApplyRequest(SubstitutionEvidenceRequest):
    snapshot: str = Field(pattern=r'^[a-f0-9]{64}$')
    confirmed: Literal[True]

class FamilyMealRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    household_id: int = Field(gt=0)
    participant_ids: list[Annotated[int, Field(gt=0, strict=True)]] = Field(min_length=1, max_length=8)
    recipe_id: int | None = Field(default=None, gt=0)
    catalog_recipe_id: str | None = Field(default=None, pattern=r'^[A-Za-z0-9_.-]{1,128}$')
    cooking_session_id: int | None = Field(default=None, gt=0)

    @model_validator(mode='after')
    def one_recipe(self):
        if sum(v is not None for v in (self.recipe_id, self.catalog_recipe_id, self.cooking_session_id)) != 1:
            raise ValueError('one_recipe_required')
        if len(self.participant_ids) != len(set(self.participant_ids)):
            raise ValueError('duplicate_participant')
        return self

class DiscoveryRequest(FamilyMealRequest):
    source_ingredient_id: int | None = Field(default=None, gt=0)
    goal: Literal['higher_protein', 'lower_carbohydrate', 'lower_sodium', 'compare'] = 'compare'
    stage: Literal['plan','evidence','prepare','propose','verify'] = 'propose'
    source_index: int = Field(default=0, ge=0, le=2)
    candidate_index: int = Field(default=0, ge=0, le=2)

class DiscoveryPreviewRequest(FamilyMealRequest):
    proposal_token: str = Field(pattern=r'^[a-f0-9]{64}$')
    source_food_query: str | None = Field(default=None,min_length=1,max_length=80)
    source_food_id: str | None = Field(default=None,pattern=r'^[A-Za-z0-9_.-]{1,128}$')
    target_food_id: str | None = Field(default=None,pattern=r'^[A-Za-z0-9_.-]{1,128}$')
    source_quantity_g: float | None = Field(default=None,gt=0,le=10000,allow_inf_nan=False)
    target_quantity_g: float | None = Field(default=None,gt=0,le=10000,allow_inf_nan=False)
    confirmed: bool = False

class CookingMealItem(BaseModel):
    member_id: int = Field(gt=0)
    servings: float = Field(ge=0, le=10, allow_inf_nan=False)

class CookingCompleteRequest(BaseModel):
    confirmed: Literal[True]
    eaten_at: str
    items: List[CookingMealItem] = Field(min_length=1)
    inventory_event_ids: list[Annotated[int, Field(gt=0, strict=True)]] = Field(
        default_factory=list, max_length=100
    )

class CookingQuestionRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)

class InventoryNormalizeRequest(QuantityInput):
    name: str = Field(min_length=1, max_length=150)
    quantity: float = Field(gt=0, le=1000000, allow_inf_nan=False)
    unit: str = Field(min_length=1, max_length=30)

class InventoryItemRequest(InventoryNormalizeRequest):
    household_id: int = Field(gt=0)
    ingredient_id: int = Field(gt=0)
    freshness_state: Literal['good','normal','use_soon','unsafe'] = 'normal'
    product_name: Optional[str] = Field(default=None, max_length=150)
    label_confirmed: bool = False
    expiry_date: Optional[str] = None
    opened_at: Optional[str] = None
