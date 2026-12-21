const test = require("node:test"),
  assert = require("node:assert/strict"),
  fs = require("node:fs"),
  vm = require("node:vm");
function client(handler, extra = {}, options = {}) {
  const calls = [];
  const c = vm.createContext({
    ...extra,
    AbortController,
    DOMException,
    setTimeout,
    clearTimeout,
    crypto: require("node:crypto").webcrypto,
    URLSearchParams,
    Blob,
    atob,
    fetch: async (path, options) => {
      calls.push({
        path,
        ...options,
        body: options.body && !(options.body instanceof Blob) ? JSON.parse(options.body) : undefined,
      });
      return handler(path, options);
    },
  });
  vm.runInContext(fs.readFileSync("app/static/api_client.js", "utf8"), c);
  return { api: c.KINIAPI.createClient(options), calls };
}
const response = (body, status = 200) => ({
  ok: status < 400,
  status,
  json: async () => body,
});

test('LG catalog and inventory cards request summaries and details remain complete', async () => {
  const {api,calls}=client(path => {
    if (identity(path)) return identity(path);
    if (path.includes('/inventory/recipes')) return response({catalog_available:true,ready:[],needs_review:[]});
    return response({items:[],item:{steps:['complete detail']}});
  }, {KINI_DB_CONTRACT:'lg_kini_v2'});
  await api.login('synthetic','synthetic-password',1);
  await api.publicRecipes(0);
  await api.loadInventoryRecipes();
  const detail=await api.publicRecipe('10000recipe:1003235');
  assert(calls.some(call=>call.path==='/api/data/catalog/recipes?offset=0&view=summary'));
  assert(calls.some(call=>call.path==='/api/data/inventory/recipes?view=summary'));
  assert.equal(detail.item.steps[0],'complete detail');
  assert(calls.some(call=>call.path==='/api/data/catalog/recipes/10000recipe%3A1003235'));
});

test('LG reports fetch history and nutrition once and discard a late bundle after logout', async () => {
  let delayed = false, finish;
  const bundle = {household_id:1,nutrition_totals:{protein_g:10},
    history:{household_id:1,records:[],offset:0,total:0,has_more:false}};
  const {api,calls}=client(path => {
    if (identity(path)) return identity(path);
    if (path.startsWith('/api/reports/nutrition?')) {
      assert(path.includes('include_history=1'));
      return delayed ? new Promise(resolve => {finish=()=>resolve(response(bundle));}) : response(bundle);
    }
    return response({});
  }, {KINI_DB_CONTRACT:'lg_kini_v2'});
  await api.login('synthetic','synthetic-password',1);
  await api.loadReports();
  assert.equal(api.state.reportsStatus,'ready');
  assert.equal(api.state.nutritionReport.nutrition_totals.protein_g,10);
  assert.equal(api.state.nutritionReport.history,undefined);
  assert.equal(calls.filter(call=>call.path.startsWith('/api/reports/nutrition?')).length,1);
  assert.equal(calls.filter(call=>call.path.startsWith('/api/meal-records?')).length,0);
  delayed=true;
  const pending=api.loadReports();
  await api.logout();
  finish();
  await assert.rejects(pending);
  assert.equal(api.state.history,null);
});

test('fridge photos use the authenticated same-origin endpoint without client paths', async () => {
  const {api,calls}=client(path => identity(path) || response({photos:[]}));
  await api.login('synthetic','synthetic-password',1);
  assert.equal((await api.latestFridgePhotos()).photos.length,0);
  const call=calls.at(-1);
  assert.equal(call.path,'/api/fridges/latest-photos');
  assert.equal(call.headers.Authorization,'Bearer synthetic-token');
  assert.equal(call.cache,'no-store');
  assert.equal(call.body,undefined);
});

test('cooking review and meal completion are separate and lost review recovers by GET', async () => {
  let saved, reviewWrites=0, mealWrites=0;
  const {api,calls}=client((path,options)=>{
    if (identity(path)) return identity(path);
    const body=options.body ? JSON.parse(options.body) : undefined;
    if (path.endsWith('/review')) {
      reviewWrites++;saved={request_key:body.request_id,portions:[]};
      throw new TypeError('synthetic lost response');
    }
    if (path.endsWith('/eat')) { mealWrites++;return response({status:'saved',record_ids:[21]}); }
    return response({id:7,status:'active',cooking_review:saved});
  });
  await api.login('synthetic','synthetic-password',1);
  api.state.cooking={id:7,status:'active'};
  api.state.cookingDialogue={context_version:'a'.repeat(64),capture:{phase:'review',changes:[]}};
  await assert.rejects(api.saveCookingReview());
  assert.equal(api.state.cookingDialogue.capture.phase,'confirmed');
  await assert.rejects(api.cookingCommand('utterance','소금 2g 넣었어'));
  assert.equal(mealWrites,0);
  await api.saveCookingReview();
  assert.equal(reviewWrites,1);
  assert.equal(api.state.cookingDialogue,null);
  await api.finishCookingMeal();
  assert.equal(mealWrites,1);
  assert.equal(api.state.cooking.status,'completed');
  api.state.cooking={id:8,status:'active'};
  await api.cookingCommand('start');
  assert.ok(calls.filter(x=>x.path.endsWith('/review')||x.path.endsWith('/eat')).every(x=>x.headers.Authorization==='Bearer synthetic-token'));
});

test('lost meal completion recovers only its original request without another write',async()=>{
  let saved, writes=0;
  const {api}=client((path,options)=>{
    if(identity(path))return identity(path);
    if(path.endsWith('/eat')){
      writes++;const body=JSON.parse(options.body);
      saved={id:7,status:'completed',cooking_review:{meal_request_key:body.request_id,meal_record_ids:[21]}};
      throw new TypeError('synthetic lost meal response');
    }
    return response(saved);
  });
  await api.login('synthetic','synthetic-password',1);
  api.state.cooking={id:7,status:'active',cooking_review:{portions:[]}};
  await assert.rejects(api.finishCookingMeal());
  await api.finishCookingMeal();
  assert.equal(writes,1);assert.equal(api.state.cooking.status,'completed');
});

test('one cooking utterance updates the draft before speech and never crosses sessions',async()=>{
  let text='소금 3g 추가해줘', id=11;
  const {api,calls}=client(path=>{
    if(identity(path)) return identity(path);
    if(path.startsWith('/api/recommendations/transcribe?')) return response({source_request_id:id,transcript:text});
    if(path.endsWith('/dialogue')) return response({state:{mode:'listening'},answer:'소금 3g 추가했어요.',audio:{listen:true}});
    if(path.endsWith('/speech')) return response({source_request_id:11,audio_base64:'UklGRg==',mime_type:'audio/wav'});
    throw Error(path);
  });
  await api.login('synthetic','synthetic-password',1);
  api.state.cooking={id:7,request_id:11,status:'active'};
  const transcripts=[], controller=new AbortController();
  const packet={action:'utterance',recording:new Blob(['synthetic audio']),signal:controller.signal,
    onTranscript:t=>transcripts.push(t)};
  const reply=await api.cookingVoiceTurn(packet);
  assert.deepEqual(transcripts,[text]);
  assert.equal(calls.filter(c=>c.path.endsWith('/speech')).length,0);
  assert.equal(reply.speechTexts[0],reply.answer);
  assert.ok((await reply.synthesize(reply.speechTexts[0])).byteLength);
  text='   ';
  await assert.rejects(api.cookingVoiceTurn(packet));
  text='달걀 추가해줘';id=12;
  await assert.rejects(api.cookingVoiceTurn(packet));
  id=11;
  await assert.rejects(api.cookingVoiceTurn({...packet,onTranscript:()=>{api.state.cooking={id:8,request_id:11};}}));
  controller.abort();
  await assert.rejects(reply.synthesize(reply.answer),{name:'AbortError'});
  assert.deepEqual(calls.filter(c=>c.path.endsWith('/dialogue')).map(c=>c.body.action),['start','utterance']);
  assert.equal(calls.filter(c=>c.path.endsWith('/speech')).length,1);
});

test('capture command keeps one session and saves neither raw speech nor meals', async () => {
  const requests=[];
  const {api}=client((path,options)=>{
    if (identity(path)) return identity(path);
    requests.push(JSON.parse(options.body));
    return response({state:{mode:'reviewing',cooking_session_id:7,context_version:'a'.repeat(64),capture:{phase:'review',changes:[]},
      conversation_context:{pending_question:{kind:'quantity',ingredient_id:'salt',member_id:null},recent_turns:[]}},
      answer:'종료 요약',audio:{listen:true},ingredient_labels:{}});
  });
  await api.login('synthetic','synthetic-password',1);api.state.cooking={id:7,status:'active'};
  await api.cookingCommand('start');await api.cookingCommand('complete');
  assert.equal(requests[0].purpose,'change_tracking');
  assert.equal(requests[1].state.cooking_session_id,7);
  assert.equal(requests[1].state.conversation_context.pending_question.ingredient_id,'salt');
  assert.equal(requests[1].action,'complete');
  assert.equal(api.state.cooking.status,'active');
  api.clearSession();assert.equal(api.state.cookingDialogue,null);
});

test('quantity previews retain natural units and capacity saves require the household token', async () => {
  const {api,calls}=client(path => identity(path) || response({nutrition_status:'pending'}));
  await api.login('synthetic','synthetic-password',1);
  await api.previewUsage(7,{quantity:.5,unit:'팩',input_status:'USER_ESTIMATED'});
  assert.equal(calls.at(-1).body.quantity,.5);
  assert.equal(calls.at(-1).body.unit,'팩');
  assert.equal(calls.at(-1).body.quantity_g,undefined);
  assert.equal(calls.at(-1).headers.Authorization,'Bearer synthetic-token');
  const capacity={amount:1000,unit:'ml',per_unit:'팩',source:'package_label',confirmed:true};
  await api.confirmCapacity(7,capacity);
  assert.equal(calls.at(-1).method,'PUT');
  assert.equal(calls.at(-1).body.package_capacity.confirmed,true);
  assert.equal(api.state.cooking,null);
});

test('goal substitutions preserve draft until explicit apply and clear after session changes', async () => {
  const candidate={ingredient_id:2,name:'synthetic replacement',quantity_g:100};
  const choices={source_ingredient_id:1,goal:'higher_protein',snapshot:'a'.repeat(64),candidates:[candidate]};
  const changed={id:7,status:'active',ingredients:[{ingredient_id:2,quantity_g:100}]};
  const {api,calls}=client(path => identity(path) || response(path.endsWith('/apply') ? changed : choices));
  await api.login('synthetic','synthetic-password',1);
  const draft={id:7,status:'active',ingredients:[{ingredient_id:1,quantity_g:100}]};
  api.state.cooking=draft;
  await api.substitutions(1,'higher_protein');
  assert.equal(api.state.cooking,draft);
  assert.equal(calls.at(-1).body.goal,'higher_protein');
  await api.applySubstitution(2);
  assert.equal(calls.at(-1).body.confirmed,true);
  assert.equal(calls.at(-1).body.snapshot,choices.snapshot);
  assert.equal(api.state.cooking.ingredients[0].ingredient_id,2);
  assert.equal(api.state.substitutions,null);
  api.state.substitutions=choices;
  api.clearSession();
  assert.equal(api.state.substitutions,null);
});

test('a delayed substitution response cannot populate an edited cooking draft', async () => {
  let release;
  const {api}=client(path => identity(path) || new Promise(resolve => {release=()=>resolve(response({candidates:[]}));}));
  await api.login('synthetic','synthetic-password',1);
  api.state.cooking={id:7,status:'active'};
  const pending=api.substitutions(1,'higher_protein');
  api.state.cooking={id:7,status:'active',ingredients:[]};
  release();
  await assert.rejects(pending);
  assert.equal(api.state.substitutions,null);
});

test('family adjustments and discovery send selected household context and clear on logout', async () => {
  const {api,calls}=client((path,options) => identity(path) || response(path.endsWith('/adjustments')
    ? {status:'adjustments_proposed',adjustments:[]} : JSON.parse(options.body).stage==='plan'
      ? {status:'search_plan_ready',candidates:[],sources:[]} : {status:'substitution_proposals',candidates:[],sources:[]}));
  await api.login('synthetic','synthetic-password',1);
  api.selectMembers([3]);
  await api.familyAdjustments({catalog_recipe_id:'public-recipe'});
  assert.equal(calls.at(-1).headers.Authorization,'Bearer synthetic-token');
  assert.equal(calls.at(-1).body.catalog_recipe_id,'public-recipe');
  assert.deepEqual(Array.from(calls.at(-1).body.participant_ids),[3]);
  assert.ok(!('height_cm' in calls.at(-1).body));
  await api.discoverMealSubstitutions({recipe_id:7},'higher_protein');
  assert.equal(calls.at(-1).body.goal,'higher_protein');
  assert.ok(api.state.mealAssistance.discovery);
  api.clearSession(); assert.equal(api.state.mealAssistance,null);
});

test('discovery continues from evidence to proposals as distinct bounded stages', async () => {
  const {api,calls}=client((path,options) => {
    if (identity(path)) return identity(path);
    const stage=JSON.parse(options.body).stage;
    return response(stage==='plan' ? {status:'search_plan_ready',candidates:[],sources:[]}
      : stage==='evidence' ? {status:'evidence_ready',sources:[{url:'https://www.usda.gov/'}],candidates:[]}
      : stage==='prepare' ? {status:'proposal_ready',sources:[],candidates:[]}
      : {status:'substitution_proposals',sources:[],candidates:[{source_term:'rice',target_term:'tofu'}]});
  });
  await api.login('synthetic','synthetic-password',1); api.selectMembers([3]);
  await api.discoverMealSubstitutions({catalog_recipe_id:'public-recipe'},'higher_protein');
  const stages=calls.filter(c=>c.path==='/api/meal-plans/substitutions');
  assert.equal(stages.length,4);
  assert.equal(stages[0].body.stage,'plan'); assert.equal(stages[1].body.stage,'evidence');
  assert.equal(stages[2].body.stage,'prepare'); assert.equal(stages[3].body.stage,'propose');
  assert.equal(api.state.mealAssistance.discovery.status,'substitution_proposals');
});

test('unsupported recipe combinations are displayed without continuing search stages', async () => {
  const {api,calls}=client(path=>identity(path) || response(path.endsWith('/adjustments')
    ? {status:'meal_combination_unverified',adjustments:[],message:'조합 근거 부족'}
    : {status:'meal_combination_unverified',candidates:[],sources:[],message:'조합 근거 부족'}));
  await api.login('synthetic','synthetic-password',1);
  api.selectMembers([3]);
  assert.equal((await api.familyAdjustments({recipe_id:7})).status,'meal_combination_unverified');
  const before=calls.length;
  assert.equal((await api.discoverMealSubstitutions({recipe_id:7})).status,'meal_combination_unverified');
  assert.equal(calls.length-before,1);
  assert.equal(api.state.mealAssistance.discovery.candidates.length,0);
});

test('missing DB combination is verified in a separate external recipe request', async () => {
  const {api,calls}=client((path,options)=>{
    if(identity(path)) return identity(path);
    const stage=JSON.parse(options.body).stage;
    return response(stage==='plan' ? {status:'search_plan_ready',candidates:[],sources:[]}
      :stage==='evidence' ? {status:'evidence_ready',candidates:[],sources:[{url:'https://www.usda.gov/'},{url:'https://www.10000recipe.com/recipe/2'}]}
      :stage==='prepare' ? {status:'proposal_ready',candidates:[],sources:[]}
      :stage==='propose' ? {status:'combination_verification_required',pending_candidate_count:1,candidates:[],sources:[]}
      :{status:'substitution_proposals',candidates:[{source_term:'면',target_term:'두부면',combination_support:{supported:true}}],sources:[]});
  });
  await api.login('synthetic','synthetic-password',1);api.selectMembers([3]);
  await api.discoverMealSubstitutions({catalog_recipe_id:'public-recipe'});
  assert.equal(calls.at(-1).body.stage,'verify');
  assert.equal(calls.at(-1).body.candidate_index,0);
  assert.equal(api.state.mealAssistance.discovery.candidates.length,1);
  assert.equal(calls.filter(call=>call.body?.stage==='prepare').length,1);
});

test('valid cached inspection uses two calls and expired inspection still fails closed', async () => {
  for (const expired of [false,true]) {
    const {api,calls}=client((path,options)=>{
      if(identity(path))return identity(path);
      const stage=JSON.parse(options.body).stage;
      if(stage==='plan')return response({status:'evidence_ready',candidates:[],sources:[{url:'https://www.usda.gov/'}],inspection_ready_sources:[0]});
      assert.equal(stage,'propose');
      return response(expired ? {status:'inspection_required',candidates:[],sources:[]}
        :{status:'substitution_proposals',candidates:[{source_term:'면',target_term:'두부면'}],sources:[]});
    });
    await api.login('synthetic','synthetic-password',1);api.selectMembers([3]);
    if(expired)await assert.rejects(api.discoverMealSubstitutions({catalog_recipe_id:'public-recipe'}));
    else assert.equal((await api.discoverMealSubstitutions({catalog_recipe_id:'public-recipe'})).candidates.length,1);
    const requests=calls.filter(call=>call.path==='/api/meal-plans/substitutions');
    assert.deepEqual(requests.map(call=>call.body.stage),['plan','propose']);
    if(expired)assert.equal(api.state.mealAssistance.discovery,null);
  }
});

test("meal feedback uses authenticated PUT and invalidates old recommendation", async () => {
  const {api,calls}=client(path => identity(path) || response({record_id:7,member_id:3,scope:"meal",revision:1}));
  await api.login("synthetic","synthetic-password",1);
  api.state.result={status:"recommendations_available",recommendations:[]};
  await api.saveFeedback(7,3,{status:"submitted",expected_revision:0,ratings:{taste:"taste_satisfied"}});
  const saved=calls.at(-1);
  assert.equal(saved.method,"PUT");
  assert.equal(saved.headers.Authorization,"Bearer synthetic-token");
  assert.equal(saved.body.expected_revision,0);
  assert.equal(api.state.result,null);
});

function identity(path) {
  if (path === "/api/auth/login") return response({ access_token: "synthetic-token", household_id: 1,
    role: "owner", expires_at: Date.now()/1000 + 3600 });
  if (path === "/api/households/1") return response({id:1,members:[{id:3}]});
}

test('background recommendation preparation only sends selected IDs and preserves the session on failure', async () => {
  const {api,calls}=client(path => identity(path) || response({error:'unavailable'},401),
    {KINI_DB_CONTRACT:'lg_kini_v2',KINI_PREPARE_RECOMMENDATIONS:true});
  await api.login('synthetic','synthetic-password',1);
  const session=api.state.session;
  await api.prepareRecommendation();
  api.selectMembers([3]);
  await api.prepareRecommendation();
  const requests=calls.filter(call => call.path==='/api/recommendations/prepare');
  assert.equal(requests.length,1);
  assert.deepEqual(requests[0].body,{household_id:1,participant_ids:[3]});
  assert.equal(api.state.session,session);
  assert.deepEqual([...api.state.selected],[3]);
  assert(!calls.some(call=>call.path==='/api/recommendations'));
});

test('cooking questions use transient dialogue state and clear it on logout', async () => {
  let turns=0;
  const {api,calls}=client((path,options) => {
    if(identity(path)) return identity(path);
    if(path==='/api/cooking-sessions/17/dialogue') {
      const body=JSON.parse(options.body);
      if(body.action==='utterance') {
        assert.equal(body.state.cooking_session_id,17);
        assert.equal(body.text,'현재 재료가 뭐야');
        turns++;
      }
      return response({answer:'합성 재료',state:{cooking_session_id:17,mode:'listening',step_index:turns,draft:[]}});
    }
    return response({});
  });
  await api.login('synthetic','synthetic-password',1);
  api.state.cooking={id:17,status:'active'};
  await api.question('현재 재료가 뭐야');
  await api.question('현재 재료가 뭐야');
  const requests=calls.filter(call=>call.path.endsWith('/dialogue'));
  assert.equal(requests.length,3);
  assert.ok(requests.every(call=>call.headers.Authorization==='Bearer synthetic-token'));
  assert.equal(api.state.cookingDialogue.step_index,2);
  api.clearSession();
  assert.equal(api.state.cookingDialogue,null);
});

test('cooking completion timeouts keep the dialogue draft available for retry', async () => {
  let first = true;
  const {api,calls} = client(path => {
    if (identity(path)) return identity(path);
    if (path === '/api/cooking-sessions/17/dialogue') {
      if (first) {
        first = false;
        return response({ai_error_code:'deadline_exceeded', message:'추천 처리 시간이 초과됐습니다.'}, 504);
      }
      return response({state:{capture:{phase:'review', changes:[]}}});
    }
    return response({});
  });
  await api.login('synthetic','synthetic-password',1);
  api.state.cooking = {id:17,status:'active'};
  const draft = {capture:{phase:'cooking', changes:[]}};
  api.state.cookingDialogue = draft;
  await assert.rejects(api.cookingCommand('complete'), {
    message:'조리 화면의 응답 시간이 초과됐어요. 다시 눌러 주세요.',
    status:504,
    code:'deadline_exceeded',
  });
  assert.equal(api.state.cookingDialogue, draft);
  await api.cookingCommand('complete');
  assert.deepEqual(calls.at(-1).body.state, draft);
  assert.equal(api.state.cookingDialogue.capture.phase, 'review');
});

test('purchase, daily needs and inventory questions use the household token and clear on logout', async () => {
  const {api,calls}=client(path => identity(path) || response({items:[],members:[],basis:'recorded_intake_only'}));
  await api.login('synthetic','synthetic-password',1);
  await api.purchaseSuggestions();
  assert.equal(api.state.purchasesStatus,"ready");
  await api.nutritionNeeds(3);
  await api.chat('재고 목록');
  for (const call of calls.filter(call => /purchase-suggestions|nutrition\/needs|inventory\/questions/.test(call.path)))
    assert.equal(call.headers.Authorization,'Bearer synthetic-token');
  assert.equal(calls.at(-1).path,'/api/inventory/questions');
  assert.ok(api.state.purchases && api.state.dailyNeeds);
  api.clearSession();
  assert.equal(api.state.purchases,null);
  assert.equal(api.state.purchasesStatus,"idle");
  assert.equal(api.state.dailyNeeds,null);
});

test('inventory voice transcribes, reads current household stock and speaks without a recommendation', async () => {
  const {api,calls}=client(path => {
    if (identity(path)) return identity(path);
    if (path==='/api/recommendations/transcribe?scope=inventory') return response({scope:'inventory',transcript:'두부 남아 있어?'});
    if (path==='/api/inventory/questions') return response({household_id:1,answer:'두부 2개 남아 있어요.'});
    if (path==='/api/recommendations/speech') return response({scope:'inventory',mime_type:'audio/wav',audio_base64:'d2F2ZQ=='});
    return response({});
  }, {KINI_DB_CONTRACT:'lg_kini_v2'});
  await api.login('synthetic','synthetic-password',1);
  const signal = new AbortController().signal;
  const transcripts = [];
  const reply = await api.inventoryByVoice({recording:new Blob(['audio']),signal,onTranscript:text=>transcripts.push(text)});
  assert.deepEqual(transcripts,['두부 남아 있어?']);
  assert.equal(reply.answer,'두부 2개 남아 있어요.');
  await reply.synthesize(reply.speechTexts[0]);
  assert.deepEqual(calls.find(call=>call.path==='/api/inventory/questions').body,{question:'두부 남아 있어?'});
  assert.deepEqual(calls.at(-1).body,{scope:'inventory',text:'두부 2개 남아 있어요.'});
  assert.equal(calls.at(-1).headers.Authorization,'Bearer synthetic-token');
  assert(!calls.some(call=>call.path==='/api/recommendations'));
});

test('purchase refresh clears stale results on failure and rejects replies after logout', async () => {
  let fail=false, release;
  const {api}=client(path => identity(path) || (fail
    ? response({error:'구매 제안을 불러오지 못했어요.'},503)
    : new Promise(resolve => {release=resolve;})));
  await api.login('synthetic','synthetic-password',1);
  const first=api.purchaseSuggestions();
  assert.equal(api.state.purchasesStatus,"loading");
  release(response({items:[{name:'콩'}]}));
  await first;
  assert.equal(api.state.purchases.items.length,1);
  fail=true;
  await assert.rejects(api.purchaseSuggestions(), /구매 제안을 불러오지 못했어요/);
  assert.equal(api.state.purchases,null);
  assert.equal(api.state.purchasesStatus,"error");
  fail=false;
  const invalidated=api.purchaseSuggestions();
  api.invalidate();
  release(response({items:[{name:'콩'}]}));
  await assert.rejects(invalidated,/구매 제안 조회가 변경/);
  assert.equal(api.state.purchasesStatus,"idle");
  const late=api.purchaseSuggestions();
  api.clearSession();
  release(response({items:[{name:'콩'}]}));
  await assert.rejects(late,/가구 또는 세션이 변경/);
  assert.equal(api.state.purchases,null);
  assert.equal(api.state.purchasesStatus,"idle");
});

test('a delayed daily-needs response cannot populate a different session', async () => {
  let release;
  const {api}=client(path => identity(path) || new Promise(resolve => {release=resolve;}));
  await api.login('synthetic','synthetic-password',1);
  const pending=api.nutritionNeeds(3);
  api.clearSession();
  release(response({members:[],basis:'recorded_intake_only'}));
  await assert.rejects(pending);
  assert.equal(api.state.dailyNeeds,null);
});

test("storage saves update only the chosen lot, including during a slower inventory refresh", async () => {
  let finishRead, delay = false;
  const {api, calls} = client((path, options) => {
    if (identity(path)) return identity(path);
    if (path === '/api/data/inventory') {
      const snapshot = response({items:['I000001','I000002'].map(id => ({id, name:'콩', storage_class:'regular'}))});
      return delay ? new Promise(resolve => {finishRead = () => resolve(snapshot);}) : snapshot;
    }
    assert.equal(path, '/api/data/inventory/items/I000001/storage-class');
    assert.equal(options.method, 'PUT');
    return response({status:'saved', storage_class:'long_term'});
  }, {KINI_DB_CONTRACT:'lg_kini_v2'});
  await api.login('synthetic','synthetic-password',1);
  await api.inventory();
  delay = true;
  const read = api.inventory();
  await api.setStorageClass('I000001', 'long_term');
  assert.equal(api.state.inventory.items[0].storage_class_override, 'long_term');
  finishRead();
  await read;
  assert.equal(api.state.inventory.items[0].storage_class_override, 'long_term');
  assert.equal(api.state.inventory.items[1].storage_class_override, undefined);
  assert.equal(calls.filter(c => c.path === '/api/data/inventory').length, 2);
});

test("late storage responses keep new recommendations and cannot modify another session", async () => {
  let finish;
  const {api} = client(path => identity(path) || new Promise(resolve => {
    finish = () => resolve(response({status:'saved', storage_class:'long_term'}));
  }), {KINI_DB_CONTRACT:'lg_kini_v2'});
  await api.login('synthetic','synthetic-password',1);
  const save = api.setStorageClass('I000001', 'long_term');
  api.state.result = {request_id:'RC000123'};
  finish();
  await save;
  assert.equal(api.state.result.request_id, 'RC000123');
  const pending = api.setStorageClass('I000002', 'long_term');
  api.clearSession();
  await api.login('next','synthetic-password',1);
  api.state.inventory = {items:[{id:'I000002'}]};
  finish();
  await assert.rejects(pending, {status:409});
  assert.equal(api.state.inventory.items[0].storage_class_override, undefined);
});

test("inventory menus use the household session and discard results after account changes", async () => {
  let complete;
  const delayed = new Promise(resolve => { complete = resolve; });
  let wait = true;
  const payload = { catalog_available: true, ready: [{ name: "감자 요리" }], needs_review: [] };
  const { api, calls } = client(path => identity(path) || (wait ? delayed : response(payload)));
  await api.login("synthetic", "synthetic-password", 1);
  const pending = api.loadInventoryRecipes();
  const lookup = calls.at(-1);
  assert.equal(lookup.path, "/api/data/inventory/recipes");
  assert.equal(lookup.method, "GET");
  assert.equal(lookup.headers.Authorization, "Bearer synthetic-token");
  await api.login("other", "synthetic-password", 1);
  complete(response(payload));
  await pending;
  assert.equal(api.state.inventoryRecipes.status, "idle");
  wait = false;
  await api.loadInventoryRecipes();
  assert.equal(api.state.inventoryRecipes.status, "ready");
  assert.equal(api.state.inventoryRecipes.data.ready[0].name, "감자 요리");
});

test('vision confirmation freezes a lost request, retries same payload, and clears on owner change', async () => {
  let lost = true;
  const {api,calls} = client(path => {
    const auth = identity(path);
    if (auth) return auth;
    if (path.endsWith('/confirm')) {
      if (lost) { lost = false; throw new Error('synthetic loss'); }
      return response({status:'applied',event_id:7});
    }
    return response({});
  });
  await api.login('owner','synthetic-password',1);
  const body = {ingredient_id:901,quantity_g:10,inventory_item_id:3};
  await assert.rejects(api.confirmVision(7,body));
  await assert.rejects(api.confirmVision(7,{...body,quantity_g:20}),/이전 확정/);
  await assert.rejects(api.rejectVision(7),/결과를 먼저/);
  assert.equal((await api.confirmVision(7,body)).status,'applied');
  const writes = calls.filter(x => x.path.endsWith('/confirm'));
  assert.equal(writes.length,2);
  assert.deepEqual(writes[0].body,writes[1].body);
  assert.equal(api.visionConfirmation(7),undefined);
  lost = true;
  await assert.rejects(api.confirmVision(8,body));
  assert.ok(api.visionConfirmation(8));
  await api.login('other-owner','synthetic-password',1);
  assert.equal(api.visionConfirmation(8),undefined);
});

test("inventory normalization and all private calls attach the household bearer", async () => {
  const {api,calls}=client(path => identity(path) || response(path.includes("normalize")
    ? {ingredient:{ingredient_id:1},conversion:{quantity_g:25}}
    : path.endsWith("/confirm") ? {status:"applied"} : {event_id:9}));
  await api.login("synthetic","synthetic-password",1);
  await api.addInventory("synthetic ingredient",25,null);
  for (const call of calls.slice(1)) assert.equal(call.headers.Authorization,"Bearer synthetic-token");
  assert.ok(calls.some(call=>call.path==="/api/inventory/normalize"));
});

test("stored reports distinguish empty from failed lookup and clear on expiration", async () => {
  let fail=false;
  const {api,calls}=client(path=>identity(path) || (fail ? response({error:"offline"},503)
    : response(path.startsWith("/api/meal-records?") ? {household_id:1,records:[],total:0}
      : {household_id:1,nutrition_totals:{energy_kcal:null}})));
  await api.login("synthetic","synthetic-password",1);
  await api.loadReports({period:"today",member_id:3});
  assert.equal(api.state.reportsStatus,"ready");
  assert.equal(api.state.history.total,0);
  assert.equal(api.state.nutritionReport.nutrition_totals.energy_kcal,null);
  assert.ok(calls.find(c=>c.path.includes("member_id=3")&&c.path.includes("period=today")));
  fail=true;
  await assert.rejects(()=>api.loadReports());
  assert.equal(api.state.reportsStatus,"error");
  assert.equal(api.state.history,null);
  api.state.session.expiresAt=0;
  await assert.rejects(()=>api.loadReports(),{status:401});
  assert.equal(api.state.session,null);
  assert.equal(api.state.nutritionReport,null);
});

test("a report response from a previous session never populates the next family", async () => {
  const pending=[];
  const {api}=client(path=>identity(path) || new Promise(resolve=>pending.push(resolve)));
  await api.login("synthetic","synthetic-password",1);
  const reports=api.loadReports();
  api.clearSession();
  api.state.household={id:2,members:[]};
  pending[0](response({household_id:1,records:[{record_id:90}]}));
  pending[1](response({household_id:1,nutrition_totals:{energy_kcal:500}}));
  await assert.rejects(()=>reports,{status:409});
  assert.equal(api.state.history,null);
  assert.equal(api.state.nutritionReport,null);
});

test('a slow report cannot restore nutrition calculated before a profile edit', async () => {
  const pending = [];
  const {api} = client(path => identity(path) || (path.includes('/members/')
    ? response({id:3,name:'updated profile'})
    : new Promise(resolve => pending.push(resolve))));
  await api.login('synthetic','synthetic-password',1);
  const report = api.loadReports();
  await api.updateMember(3,{weight_kg:70});
  pending[0](response({household_id:1,records:[]}));
  pending[1](response({household_id:1,nutrition_totals:{energy_kcal:500}}));
  await assert.rejects(() => report,{status:409});
  assert.equal(api.state.nutritionReport,null);
  assert.equal(api.state.reportsStatus,'idle');
});

test("lost save response is resolved by GET without another completion write", async () => {
  let writes=0;
  const {api,calls}=client(path=>{
    if(identity(path)) return identity(path);
    if(path.endsWith("/complete")) {writes++;throw Error("lost response");}
    return response({id:4,status:"completed",meal_record_id:8,nutrition_per_serving:{energy_kcal:50}});
  });
  await api.login("synthetic","synthetic-password",1);
  api.selectMembers([3]);
  api.state.cooking={id:4,status:"active"};
  const items=[{member_id:3,servings:.5}];
  await assert.rejects(()=>api.complete(items,true,false,[9]));
  await assert.rejects(()=>api.complete([{member_id:3,servings:1}],true,false,[9]),{status:409});
  await api.complete(items,true,false,[9]);
  assert.equal(writes,1);
  assert.equal(api.state.cooking.meal_record_id,8);
  assert.equal(api.state.receipts[0].items[0].servings,.5);
  assert.equal(calls.filter(c=>c.path==="/api/cooking-sessions/4").length,1);
});
const success = {
  request_id: 1,
  status: "recommendations_available",
  recommendations: [{ recipe_id: 2, name: "server recipe" }],
};
async function signedInClient(handler) {
  const { api, calls } = client((path, options) => {
    if (path === "/api/auth/login")
      return response({
        access_token: "synthetic-token",
        household_id: 1,
        role: "owner",
        expires_at: Date.now() / 1000 + 3600,
      });
    if (path === "/api/households/1")
      return response({ id: 1, members: [{ id: 3 }, { id: 4 }] });
    if (options.headers.Authorization !== "Bearer synthetic-token")
      return response({ error: "Authentication required" }, 401);
    return handler(path, options);
  });
  await api.login("owner", "synthetic-password", 1);
  api.selectMembers([3, 4]);
  calls.length = 0;
  return { api, calls };
}
test("cancelled or mismatched voice replies leave the current recommendations visible", async () => {
  const { api } = await signedInClient(() => response(success));
  const conditions = { meal_type: "dinner", cook_time_limit_minutes: 30 };
  await api.recommend(conditions);
  const recommendation = { ...success, request_id: 2, participant_ids: [3, 4] };

  const controller = new AbortController();
  let respond;
  const pending = api.recommendByVoice(() => new Promise(resolve => { respond = resolve; }),
    conditions, { signal: controller.signal });
  controller.abort();
  respond({ recommendation });
  await assert.rejects(pending);
  assert.equal(api.state.result, success);

  const mismatched = { ...recommendation, participant_ids: [3] };
  await assert.rejects(api.recommendByVoice(async () => ({ recommendation: mismatched }),
    conditions, { signal: new AbortController().signal }));
  assert.equal(api.state.result, success);
});
test("login authenticates member lookup and clears a rejected session", async () => {
  for (const status of [200, 401, 403]) {
    const { api, calls } = client((path) =>
      path === "/api/auth/login"
        ? response({ access_token: "synthetic-token", household_id: 1,
            role: "owner", expires_at: Date.now() / 1000 + 3600 })
        : response({ id: 1, name: "Test family", members: [{ id: 3 }] }, status),
    );
    if (status === 200) {
      await api.login("owner", "synthetic-password", 1);
      assert.equal(api.state.household.members[0].id, 3);
    } else {
      await assert.rejects(() => api.login("owner", "synthetic-password", 1));
      assert.equal(api.state.session, null);
      await assert.rejects(() => api.inventory(), { status: 401 });
    }
    assert.equal(calls[1].headers.Authorization, "Bearer synthetic-token");
    assert.equal(calls[1].path, "/api/households/1");
  }
});
test("deadline failures retain the reason and selected family for a manual retry", async () => {
  const message = "추천 처리 시간이 초과됐습니다.";
  const { api } = await signedInClient(() => response({status:"api_error", message,
    ai_error_code:"deadline_exceeded", recommendations:[]},504));
  const selected = [...api.state.selected];
  await assert.rejects(api.recommend({cook_time_limit_minutes:30,purchase_allowed:true}),
    error => error.code === "deadline_exceeded" && error.message === message);
  assert.equal(api.state.result.ai_error_code,"deadline_exceeded");
  assert.deepEqual([...api.state.selected],selected);
  assert.equal(api.state.result.recommendations.length,0);
});

test("every terminal response removes candidates even if server includes stale items", async () => {
  for (const status of [
    "privacy_blocked",
    "api_error",
    "no_safe_recommendation",
    "stale_unvalidated",
  ]) {
    let fail = false;
    const { api } = await signedInClient(() =>
      response(fail ? { ...success, status } : structuredClone(success)),
    );
    await api.recommend({});
    api.state.picked = 2;
    fail = true;
    await api.recommend({});
    assert.equal(api.state.result.recommendations.length, 0);
    assert.equal(api.state.picked, null);
  }
});
test("network, malformed JSON, unknown status, and HTTP errors clear old selection", async () => {
  for (const failure of [
    () => {
      throw Error("offline");
    },
    () => ({
      ok: true,
      status: 200,
      json: async () => {
        throw Error("bad JSON");
      },
    }),
    () => response({ status: "unknown", recommendations: [] }),
    () => response({ error: "bad request" }, 500),
  ]) {
    let fail = false;
    const { api } = await signedInClient(() =>
      fail ? failure() : response(structuredClone(success)),
    );
    await api.recommend({});
    api.state.picked = 2;
    fail = true;
    await assert.rejects(() => api.recommend({}));
    assert.equal(api.state.result.status, "api_error");
    assert.equal(api.state.result.recommendations.length, 0);
    assert.equal(api.state.picked, null);
  }
});
test("more requests carry exclusions and condition changes invalidate them", async () => {
  const { api, calls } = await signedInClient(() => response(structuredClone(success)));
  await api.recommend({});
  await api.recommend({}, true);
  assert.deepEqual(Array.from(calls[1].body.excluded_recipe_ids), [2]);
  api.invalidate();
  await api.recommend({});
  assert.deepEqual(Array.from(calls[2].body.excluded_recipe_ids), []);
});

test("refinement keeps old menus until applying and new conditions reset more exclusions", async () => {
  const { api, calls } = await signedInClient(path => path === '/api/recommendations/refine'
    ? response({source_request_id:success.request_id,status:'conditions_proposed',conditions:{required_ingredients:['두부'],nutrition_focus:['higher_fiber']}})
    : response(structuredClone(success)));
  await api.recommend({required_ingredients:['두부']});
  await api.recommend({required_ingredients:['두부']},true);
  assert.deepEqual(Array.from(calls[1].body.required_ingredients),['두부']);
  const previous=api.state.result;
  const draft=await api.refineRecommendation('식이섬유를 늘려줘',['맘에 안 들어']);
  assert.equal(api.state.result,previous);
  assert.equal(calls[2].headers.Authorization,'Bearer synthetic-token');
  assert.deepEqual(Array.from(calls[2].body.prior_turns),['맘에 안 들어']);
  await api.recommend(draft.conditions,false);
  assert.deepEqual(Array.from(calls[3].body.excluded_recipe_ids),[]);
  assert.deepEqual(Array.from(calls[3].body.nutrition_focus),['higher_fiber']);
});

test("default voice asks needs, proposes a draft, and recommends only after spoken confirmation", async () => {
  let text='별로야', refineCalls=0, recommendCalls=0;
  const transcripts = [], stages = [];
  const draft={cook_time_limit_minutes:20,purchase_allowed:true,required_ingredients:['두부'],
    excluded_ingredients:['새우'],nutrition_focus:['higher_fiber'],ranking_preferences:['mild','different'],
    excluded_catalog_recipe_ids:['recipe:previous']};
  const {api,calls}=await signedInClient(path => {
    if (path==='/api/recommendations/speech') {
      return response({source_request_id:1,audio_base64:'UklGRg==',mime_type:'audio/wav'});
    }
    if (path.startsWith('/api/recommendations/transcribe?')) {
      assert.equal(stages.at(-1), 'transcribing');
      return response({source_request_id:1,transcript:text});
    }
    if (path==='/api/recommendations/refine') {
      assert.equal(transcripts.at(-1), text);
      assert.equal(stages.at(-1), 'checking_conditions');
      return response(++refineCalls===1
        ? {source_request_id:1,status:'clarification_required',question:'어떤 점을 바꿀까요?'}
        : {source_request_id:1,status:'conditions_proposed',conditions:draft});
    }
    if (++recommendCalls > 1) assert.equal(stages.at(-1), 'checking_conditions');
    return response({...success,request_id:recommendCalls,participant_ids:[3,4]});
  });
  await api.recommend({});
  const previous=api.state.result;
  const turn={recording:new Blob(['synthetic audio'],{type:'audio/webm'}),signal:new AbortController().signal,
    onTranscript: transcript => transcripts.push(transcript), onStage: stage => stages.push(stage)};
  const first=await api.recommendByVoice(undefined,{},turn);
  assert.equal(first.answer,'어떤 점을 바꿀까요?');
  assert.equal(first.audio.listen,true);
  assert.equal(api.state.result,previous);
  text='20분 안에 두부 넣고 식이섬유 많은 것으로';
  const second=await api.recommendByVoice(undefined,{}, {...turn,state:first.state});
  assert.match(second.answer,/수정한 조건으로 다시 추천해드릴까요/);
  assert.match(second.answer,/순한 맛/);
  assert.equal(calls.some(call => call.path.endsWith('/speech')),false);
  assert.ok((await second.synthesize(second.speechTexts[0])).byteLength>0);
  assert.equal(recommendCalls,1);
  assert.equal(api.state.result,previous);
  text='좋아';
  const third=await api.recommendByVoice(undefined,{}, {...turn,state:second.state});
  assert.equal(third.audio.listen,false);
  assert.deepEqual(transcripts, ['별로야', '20분 안에 두부 넣고 식이섬유 많은 것으로', '좋아']);
  assert.deepEqual(stages, Array(3).fill(['transcribing', 'checking_conditions']).flat());
  assert.equal(api.state.result.request_id,2);
  assert.equal(refineCalls,2);
  const changed=calls.filter(call => call.path==='/api/recommendations').at(-1);
  assert.deepEqual(Array.from(changed.body.required_ingredients),['두부']);
  assert.deepEqual(Array.from(changed.body.excluded_recipe_ids),[]);
  assert.deepEqual(Array.from(changed.body.nutrition_focus),['higher_fiber']);
  assert.deepEqual(Array.from(changed.body.ranking_preferences),['mild','different']);
  assert.deepEqual(Array.from(changed.body.excluded_catalog_recipe_ids),['recipe:previous']);
  const audio=calls.find(call => call.path.startsWith('/api/recommendations/transcribe?'));
  assert.equal(audio.headers['Content-Type'],'audio/webm');
  assert.equal(audio.headers.Authorization,'Bearer synthetic-token');
  assert.equal(audio.body,undefined); // helper's JSON logger does not retain blobs
});

test('natural hold and explicit confirmation preserve drafts and execute only after confirmation',async()=>{
  let text='아니, 아직 다시 추천하지 마.',recommendCalls=0;
  const draft={cook_time_limit_minutes:20,purchase_allowed:true,required_ingredients:['브로콜리'],
    featured_ingredients:['브로콜리'],excluded_ingredients:[],nutrition_focus:['higher_fiber']};
  const {api,calls}=await signedInClient(path=>{
    if(path.startsWith('/api/recommendations/transcribe?'))return response({source_request_id:1,transcript:text});
    if(path==='/api/recommendations/speech')return response({source_request_id:1,audio_base64:'UklGRg==',mime_type:'audio/wav'});
    if(path==='/api/recommendations/refine')return response({source_request_id:1,status:'clarification_required',question:'조건을 확인해 주세요.'});
    recommendCalls++;return response({...success,request_id:recommendCalls,participant_ids:[3,4]});
  });
  await api.recommend({});const previous=api.state.result;
  const turn={recording:new Blob(['synthetic audio'],{type:'audio/webm'}),signal:new AbortController().signal,
    state:{source_request_id:1,pending_conditions:draft,prior_turns:[],awaiting_clarification:false}};
  const held=await api.recommendByVoice(undefined,{},turn);
  assert.match(held.answer,/지금은 다시 추천하지/);
  assert.equal(held.state.pending_conditions,draft);assert.equal(api.state.result,previous);
  assert.equal(recommendCalls,1);assert.equal(calls.filter(c=>c.path==='/api/recommendations/refine').length,0);
  for(text of ['좋아, 하지만 아직 추천하지 마.','그 조건으로 추천하지 마.',
      '좋아, 그 조건으로 추천해줘. 아니 추천하지 마.',
      '아니 지금 좋아, 이대로 진행하지 마', '아니 지금 좋아 이대로 추천하지 마']) {
    await api.recommendByVoice(undefined,{},turn);
    assert.equal(recommendCalls,1);
  }
  text='아니, 지금 좋아, 이대로 진행해줘';
  const noDraft=await api.recommendByVoice(undefined,{}, {...turn,state:{...turn.state,pending_conditions:null}});
  assert.equal(recommendCalls,1);
  assert.equal(noDraft.refinement.status,'clarification_required');
  await api.recommendByVoice(undefined,{}, {...turn,state:{...held.state,awaiting_clarification:true}});
  assert.equal(recommendCalls,1); // a clarification cannot be confirmed accidentally
  await api.recommendByVoice(undefined,{}, {...turn,state:held.state});
  assert.equal(recommendCalls,2);
  const saved=calls.filter(c=>c.path==='/api/recommendations').at(-1).body;
  assert.deepEqual(Array.from(saved.required_ingredients),['브로콜리']);
  assert.deepEqual(Array.from(saved.featured_ingredients),['브로콜리']);
  assert.deepEqual(Array.from(saved.nutrition_focus),['higher_fiber']);
});

test('revised contract keeps UUID sessions and opaque recipe IDs through spoken confirmation and more',async()=>{
  const household='10000000-0000-4000-8000-000000000001',member='10000000-0000-4000-8000-000000000002';
  const first='10000000-0000-4000-8000-000000000003',second='10000000-0000-4000-8000-000000000004';
  let text='20분 이내로',count=0;
  const draft={household_id:household,participant_ids:[member],meal_type:'dinner',cook_time_limit_minutes:20,
    purchase_allowed:true,required_ingredients:['콩'],excluded_ingredients:[],nutrition_focus:[]};
  const {api,calls}=client((path,options)=>{
    if(path==='/api/auth/login')return response({access_token:'synthetic-token',household_id:household,role:'owner',expires_at:Date.now()/1000+3600});
    if(path===`/api/households/${household}`)return response({id:household,members:[{id:member}]});
    if(path.startsWith('/api/recommendations/transcribe'))return response({source_request_id:first,transcript:text});
    if(path==='/api/recommendations/refine')return response({source_request_id:first,status:'conditions_proposed',conditions:draft});
    if(path==='/api/recommendations/speech')return response({source_request_id:first,audio_base64:'UklGRg==',mime_type:'audio/wav'});
    if(path==='/api/recommendations')return response({request_id:++count===1?first:second,participant_ids:[member],
      status:'recommendations_available',recommendations:[{recipe_id:'recipe:beans',catalog_recipe_id:'recipe:beans',name:'콩 요리'}]});
    throw new Error(path);
  },{KINI_DB_CONTRACT:'lg_kini_v2'});
  await api.login('synthetic','synthetic-password',1);
  assert.equal('household_id' in calls.find(c=>c.path==='/api/auth/login').body,false);
  api.selectMembers([member]); await api.recommend(draft);
  const turn={recording:new Blob(['audio'],{type:'audio/webm'}),signal:new AbortController().signal};
  const proposed=await api.recommendByVoice(undefined,draft,turn);
  text='좋아'; await api.recommendByVoice(undefined,draft,{...turn,state:proposed.state});
  assert.equal(api.state.result.request_id,second);
  await api.recommend(draft,true);
  const more=calls.filter(c=>c.path==='/api/recommendations').at(-1).body;
  assert.deepEqual(Array.from(more.excluded_catalog_recipe_ids),['recipe:beans']);
  assert.deepEqual(Array.from(more.participant_ids),[member]);
});

test("cancelled transcription never calls refinement or replaces current menus", async () => {
  let release,refined=0;
  const transcripts = [], stages = [];
  const {api}=await signedInClient(path => {
    if (path.startsWith('/api/recommendations/transcribe?')) return new Promise(resolve => {release=resolve;});
    if (path==='/api/recommendations/refine') refined++;
    return response(structuredClone(success));
  });
  await api.recommend({});
  const before=api.state.result,controller=new AbortController();
  const pending=api.recommendByVoice(undefined,{}, {recording:new Blob(['audio'],{type:'audio/webm'}),signal:controller.signal,
    onTranscript: transcript => transcripts.push(transcript), onStage: stage => stages.push(stage)});
  controller.abort();
  release(response({source_request_id:1,transcript:'20분'}));
  await assert.rejects(pending);
  assert.equal(refined,0);
  assert.deepEqual(transcripts, []);
  assert.deepEqual(stages, ['transcribing']);
  assert.equal(api.state.result,before);
});

test("failed voice confirmation preserves prior menus and does not retry automatically", async () => {
  let fail=false,posts=0;
  const {api}=await signedInClient(path => {
    if (path.startsWith('/api/recommendations/transcribe?')) return response({source_request_id:1,transcript:'네'});
    posts++;
    if (fail) throw Error('offline');
    return response(structuredClone(success));
  });
  await api.recommend({});
  fail=true;
  const previous=api.state.result;
  await assert.rejects(api.recommendByVoice(undefined,{}, {
    recording:new Blob(['audio'],{type:'audio/webm'}),signal:new AbortController().signal,
    state:{source_request_id:1,pending_conditions:{cook_time_limit_minutes:20},prior_turns:[]},
  }));
  assert.equal(api.state.result,previous);
  assert.equal(posts,2); // initial recommendation and one confirmed request
});
test('unsaved voice confirmation announces empty recommendations as a result',async()=>{
  const household='10000000-0000-4000-8000-000000000001';
  const member='10000000-0000-4000-8000-000000000002';
  const first='10000000-0000-4000-8000-000000000003';
  const second='10000000-0000-4000-8000-000000000004';
  let count=0;
  const conditions={household_id:household,participant_ids:[member],meal_type:'dinner',cook_time_limit_minutes:20,purchase_allowed:true};
  const {api}=client((path)=>{
    if(path==='/api/auth/login')return response({access_token:'synthetic-token',household_id:household,role:'owner',expires_at:Date.now()/1000+3600});
    if(path===`/api/households/${household}`)return response({id:household,members:[{id:member}]});
    if(path.startsWith('/api/recommendations/transcribe'))return response({source_request_id:first,transcript:'좋아'});
    if(path==='/api/recommendations/speech')return response({source_request_id:first,audio_base64:'UklGRg==',mime_type:'audio/wav'});
    if(path==='/api/recommendations')return response(count++===0
      ? {request_id:first,participant_ids:[member],status:'recommendations_available',recommendations:[{recipe_id:'old'}]}
      : {request_id:second,participant_ids:[member],status:'no_safe_recommendation',recommendations:[]});
    throw Error(path);
  },{KINI_DB_CONTRACT:'lg_kini_v2'});
  await api.login('synthetic','synthetic-password');api.selectMembers([member]);await api.recommend(conditions);
  const reply=await api.recommendByVoice(undefined,conditions,{
    recording:new Blob(['audio']),signal:new AbortController().signal,
    state:{source_request_id:first,pending_conditions:conditions,prior_turns:[],confirmation_offered:true}});
  assert.equal(api.state.result.status,'no_safe_recommendation');
  assert.match(reply.answer,/메뉴를 찾지 못했어요/);
  assert.ok((await reply.synthesize(reply.speechTexts[0])).byteLength);
});
test("stale revalidation prevents meal and cooking writes", async () => {
  const { api, calls } = await signedInClient(() =>
    response({ ...success, status: "stale_unvalidated" }),
  );
  api.state.result = structuredClone(success);
  await assert.rejects(() => api.startCooking(2, true, {}));
  assert.equal(calls.length, 1);
  assert.equal(calls[0].method, "GET");
  assert.equal(api.state.result.status, "stale_unvalidated");
  assert.equal(api.state.result.recommendations.length, 0);
});
test("failed changes preserve verified draft; completion omits non-eaters and prevents duplicate writes", async () => {
  let fail = true;
  const { api, calls } = client((path) =>
    path === "/api/auth/login"
      ? response({
          access_token: "test-token",
          household_id: 1,
          role: "owner",
          expires_at: Date.now() / 1000 + 3600,
        })
      : path === "/api/households/1"
        ? response({ id: 1, name: "Test family", members: [{ id: 3 }, { id: 4 }] })
        : fail
          ? response({ error: "invalid change" }, 400)
          : response({
              record_id: 9,
              nutrition_per_serving: { protein_g: 10 },
            }),
  );
  await api.login("owner", "test-password", 1);
  api.selectMembers([3, 4]);
  api.state.cooking = {
    id: 4,
    status: "active",
    ingredients: [{ ingredient_id: 1, quantity_g: 100 }],
  };
  api.state.result = structuredClone(success);
  api.state.picked = 2;
  await assert.rejects(() => api.changeIngredient("bad", 3));
  assert.equal(calls[2].headers.Authorization, "Bearer test-token");
  assert.equal(api.state.cooking.ingredients[0].quantity_g, 100);
  fail = false;
  await api.complete(
    [
      { member_id: 3, servings: 0.5 },
      { member_id: 4, servings: 0 },
    ],
    true,
    false,
    [10],
  );
  assert.deepEqual(calls[3].body.items, [{ member_id: 3, servings: 0.5 }]);
  assert.deepEqual(calls[3].body.inventory_event_ids, [10]);
  assert.equal(calls[3].headers.Authorization, "Bearer test-token");
  assert.equal(api.state.cooking.status, "completed");
  await assert.rejects(() =>
    api.complete(
      [
        { member_id: 3, servings: 1 },
        { member_id: 4, servings: 1 },
      ],
      true,
    ),
  );
  assert.equal(calls.length, 4);
});
test("a slow inventory request cannot replace newer stock", async () => {
  let completeFirst;
  let count = 0;
  const { api } = client(path => {
    if (identity(path)) return identity(path);
    if (path === "/api/data/inventory") {
      if (++count === 1) return new Promise(resolve => { completeFirst = resolve; });
      return response({items:[{ingredient_id:7, name:"콩", quantity:50}]});
    }
    return response({});
  });
  await api.login("synthetic", "synthetic-password", 1);
  const first = api.inventory();
  await api.inventory();
  completeFirst(response({items:[{ingredient_id:7, name:"콩", quantity:100}]}));
  await first;
  assert.equal(api.state.inventory.items[0].quantity, 50);
  assert.equal(api.state.inventoryStatus, "ready");
});

test("partial data state errors do not invent published references", async () => {
  const { api } = client((path) =>
    path.endsWith("summary")
      ? response({ error: "pending" }, 404)
      : response({
          current: { nutrition_release_id: null },
          nutrition_releases: [],
        }),
  );
  await api.refreshData();
  assert.equal(api.state.data.quality, null);
  assert.equal(api.state.data.releases.current.nutrition_release_id, null);
  assert.equal(api.state.dataErrors.length, 1);
});

test("a lost confirmation response retries the same event and quantity", async () => {
  let confirmations = 0;
  const { api, calls } = client((path) => {
    if (path === "/api/auth/login")
      return response({
        access_token: "test-token",
        household_id: 1,
        role: "owner",
        expires_at: Date.now() / 1000 + 3600,
      });
    if (path === "/api/households/1")
      return response({ id: 1, name: "Test family", members: [{ id: 3 }] });
    if (path === "/api/cooking-sessions/4")
      return response({
        id: 4,
        status: "active",
        ingredients: [{ ingredient_id: 1, quantity_g: 120 }],
      });
    if (path === "/api/data/inventory")
      return response({
        items: [
          {
            id: 11,
            ingredient_id: 1,
            quantity_g: 50,
            expiry_date: "2027-01-01",
            name: "쌀",
          },
          {
            id: 12,
            ingredient_id: 1,
            quantity_g: 90,
            expiry_date: "2027-01-02",
            name: "쌀",
          },
        ],
      });
    if (path === "/api/data/inventory/events")
      return response({ event_id: 20 + confirmations });
    if (++confirmations === 1) throw Error("response lost");
    return response({ status: "applied" });
  });
  await api.login("owner", "test-password", 1);
  api.state.cooking = { id: 4, status: "active" };
  await api.prepareOutflows();
  assert.equal(calls[2].headers.Authorization, "Bearer test-token");
  await assert.rejects(() => api.confirmOutflows());
  await api.confirmOutflows();
  const changes = calls.filter((call) => call.path.endsWith("/confirm"));
  assert.equal(changes[0].path, changes[1].path);
  assert.deepEqual(changes[0].body, changes[1].body);
  assert.equal(changes[0].body.quantity_g, 50);
  assert.equal(changes[2].body.quantity_g, 70);
  assert.equal(
    calls.filter((call) => call.path === "/api/data/inventory/events").length,
    2,
  );
});


test('nutrition IDs support preview and production opaque IDs while rejecting empty strings', async () => {
  for (const mode of [
    {extra: {}, options: {lgKini: true}, opaque: true},
    {extra: {KINI_DB_CONTRACT: 'lg_kini_v2'}, options: {}, opaque: true},
    {extra: {}, options: {}, opaque: false},
  ]) {
    const {api, calls} = client(() => response({}), mode.extra, mode.options);
    for (const id of ['food:opaque', '', '   ', 17]) {
      await api.nutrition('synthetic food', id);
      const useId = Number.isSafeInteger(id) || (mode.opaque && typeof id === 'string' && id.trim().length > 0);
      const expected = useId ? `ingredient_id=${encodeURIComponent(id)}` : 'food_name=synthetic%20food';
      assert.equal(calls.at(-1).path, `/api/nutrition?${expected}`);
    }
  }
});


async function storedDialogueClient({lose=false,turnResponse,lookupResponse,historyResponse,startResponse,resultResponse,externalDialogue=false,shortIds=false}={}) {
  const household='10000000-0000-4000-8000-000000000001',member='10000000-0000-4000-8000-000000000002';
  const first='10000000-0000-4000-8000-000000000003',second='10000000-0000-4000-8000-000000000004';
  const conditions={household_id:household,participant_ids:[member],meal_type:'dinner',cook_time_limit_minutes:20,
    purchase_allowed:true,required_ingredients:[],featured_ingredients:[],excluded_ingredients:[],nutrition_focus:[]};
  const turns=new Map();let sid,sessionNonce,text='20분으로 해줘',lost=false;
  const {api,calls}=client((path,options)=>{
    const body=typeof options.body==='string' ? JSON.parse(options.body):{};
    if(path==='/api/auth/login')return response({access_token:'synthetic-token',household_id:household,role:'owner',expires_at:Date.now()/1000+3600});
    if(path===`/api/households/${household}`)return response({id:household,members:[{id:member}]});
    if(path==='/api/recommendations')return response({request_id:first,participant_ids:[member],status:'recommendations_available',recommendations:[{catalog_recipe_id:'recipe:old',name:'old'}]});
    if(path===`/api/recommendations/${second}`)return response(resultResponse || {request_id:second,participant_ids:[member],status:'recommendations_available',recommendations:[{catalog_recipe_id:'recipe:new',name:'new'}]});
    if(path.startsWith('/api/recommendations/transcribe'))return response({source_request_id:first,transcript:text});
    if(path==='/api/recommendations/speech')return response({source_request_id:first,audio_base64:'UklGRg==',mime_type:'audio/wav'});
    if(path==='/api/recommendation-conversations' && options.method==='POST') {
      sessionNonce=body.session_id;sid=shortIds ? 'CV000001':sessionNonce;
      const value={session_id:sid,source_request_id:first,revision:0,status:'active',...(shortIds ? {session_request_key:sessionNonce}: {})};
      return startResponse?.(body,value) || response(value);
    }
    if(path.endsWith('/turns') && options.method==='POST') {
      const value={session_id:sid,turn_id:shortIds ? turns.get(body.turn_id)?.turn_id || 'CT'+String(turns.size+1).padStart(6,'0'):body.turn_id,
        ...(shortIds ? {session_request_key:sessionNonce,turn_request_key:body.turn_id}: {}),revision:body.base_revision+1,action:body.action,
        status:'conditions_proposed',conditions,answer:'20분으로 이해했어요.',execution_status:body.action==='confirm' ? 'succeeded':'not_requested',
        ...(body.action==='confirm' ? {result_request_id:second}:{})};
      const custom=turnResponse?.(body,value);
      if (custom) return custom;
      turns.set(body.turn_id,value);
      if(lose && !lost){lost=true;throw Error('synthetic lost response');}
      return response(value);
    }
    if(path.includes('/turns/')){
      const stored=turns.get(path.split('/').at(-1));
      return lookupResponse?.(stored) || (stored ? response(stored) : response({error:'not found'},404));
    }
    if(options.method==='DELETE')return response({deleted:true,session_id:sid});
    if(options.method==='GET' && path.startsWith('/api/recommendation-conversations') && historyResponse)
      return historyResponse(path);
    if(path==='/api/recommendation-conversations')return response({sessions:[{id:sid}]});
    if(path===`/api/recommendation-conversations/${sid}` || path===`/api/recommendation-conversations/${sessionNonce}`)return response({session_id:sid,...(shortIds ? {session_request_key:sessionNonce}: {}),turns:[...turns.values()],messages:[]});
    throw Error(path);
  },{KINI_DB_CONTRACT:'lg_kini_v2',KINI_VOICE_TEXT_STORAGE:true,KINI_EXTERNAL_DIALOGUE:externalDialogue});
  await api.login('synthetic','synthetic-password');api.selectMembers([member]);await api.recommend(conditions);
  return {api,calls,conditions,turns,setText:value=>text=value,second};
}

test('first text automatically starts storage and voice shares the server revision',async()=>{
  const {api,calls,conditions}=await storedDialogueClient();
  assert.equal(calls.some(call=>call.path.startsWith('/api/recommendation-conversations')),false);
  await api.refineRecommendation('20분으로 해줘');
  const started=calls.find(call=>call.path==='/api/recommendation-conversations' && call.method==='POST');
  assert.equal(started.body.storage_notice_version,'voice-text-30d-v1');
  assert.equal(calls.filter(call=>call.path==='/api/recommendation-conversations' && call.method==='POST').length,1);
  assert.equal(calls.at(-1).body.base_revision,0);
  const previous=api.state.result;
  const stages=[];
  await api.recommendByVoice(undefined,conditions,{recording:new Blob(['synthetic']),signal:new AbortController().signal,
    onStage:stage=>stages.push(stage)});
  assert.deepEqual(stages,['transcribing','checking_conditions']);
  const writes=calls.filter(call=>call.path.endsWith('/turns'));
  assert.equal(writes[1].body.base_revision,1);
  assert.equal(writes[1].body.input_mode,'voice');
  assert.match(writes[1].body.turn_id,/^[0-9a-f-]{36}$/);
  assert.equal(api.state.result,previous);
  assert.equal(calls.some(call=>call.path==='/api/recommendations/refine'),false);
});

for (const mismatch of [null, 'request', 'family']) {
test('stored confirmation reuses the published menu only for the same request and family: '+mismatch,async()=>{
  const {api,calls,second}=await storedDialogueClient({
    turnResponse:(body,value)=>body.action==='confirm' ? response({...value,recommendation:{
      request_id:mismatch==='request' ? api.state.result.request_id : value.result_request_id,
      participant_ids:mismatch==='family' ? ['other'] : value.conditions.participant_ids,
      status:'recommendations_available',recommendations:[{catalog_recipe_id:'recipe:inline',name:'새 메뉴'}],
    }}) : null,
  });
  await api.startRecommendationConversation();
  await api.refineRecommendation('20분으로 해줘');
  const previous=api.state.result;
  if (mismatch) {
    await assert.rejects(api.confirmRecommendationConversation(),error=>error.status===409);
    assert.equal(api.state.result,previous);
  } else {
    await api.confirmRecommendationConversation();
    assert.equal(api.state.result.request_id,second);
    assert.equal(api.state.result.recommendations[0].catalog_recipe_id,'recipe:inline');
  }
  assert.equal(calls.filter(c=>c.path==='/api/recommendations/'+second).length,0);
});
}

test('a lost stored turn is recovered before the next condition without repeating inference',async()=>{
  const {api,calls}=await storedDialogueClient({lose:true});
  await api.startRecommendationConversation();
  const stages=[];
  const recovered=await api.refineRecommendation('20분으로 해줘',[],{onStage:x=>stages.push(x)});
  assert.deepEqual(stages,['recovering']);
  assert.equal(recovered.turn_id,calls.at(-2).body.turn_id);
  assert.equal(calls.at(-1).method,'GET');
  assert.equal(api.state.recommendationConversation.pending,null);
  assert.equal(calls.filter(call=>call.path.endsWith('/turns')).length,1);
  await api.refineRecommendation('30분으로 해줘');
  assert.equal(calls.at(-1).body.base_revision,1);
  assert.equal(calls.at(-1).body.text,'30분으로 해줘');
});

for (const phrase of ['좋아','아니, 지금 좋아, 이대로 진행해줘','아니요 지금 좋아요 이대로 진행해주세요']) {
test(`stored voice confirmation is durable for ${phrase}`,async()=>{
  const {api,calls,conditions,setText,second}=await storedDialogueClient();
  await api.startRecommendationConversation();await api.refineRecommendation('20분으로 해줘');
  setText(phrase);
  await api.recommendByVoice(undefined,conditions,{recording:new Blob(['synthetic']),signal:new AbortController().signal});
  assert.equal(api.state.result.request_id,second);
  assert.equal(calls.filter(call=>call.path==='/api/recommendations').length,1);
  const writes=calls.filter(call=>call.path.endsWith('/turns'));
  assert.equal(writes[1].body.action,'confirm');
  assert.equal(writes[1].body.confirmed_turn_id,writes[0].body.turn_id);
  const sid=api.state.recommendationConversation.session_id;
  await api.conversationHistory(sid);await api.conversationRecommendation(second);
  assert.equal(calls.filter(call=>call.path.endsWith('/turns')).length,2);
  assert.equal(calls.at(-1).method,'GET');
});
}

test('stored voice confirmation speaks a valid empty result and keeps attempted conditions',async()=>{
  const second='10000000-0000-4000-8000-000000000004';
  const member='10000000-0000-4000-8000-000000000002';
  const {api,conditions,setText,calls}=await storedDialogueClient({resultResponse:{
    request_id:second,participant_ids:[member],status:'no_safe_recommendation',recommendations:[]}});
  await api.startRecommendationConversation();await api.refineRecommendation('20분으로 해줘');
  setText('좋아');
  const reply=await api.recommendByVoice(undefined,conditions,{
    recording:new Blob(['synthetic']),signal:new AbortController().signal});
  assert.equal(api.state.result.status,'no_safe_recommendation');
  assert.equal(api.state.result.request_id,second);
  assert.equal(reply.conditions.cook_time_limit_minutes,20);
  assert.match(reply.answer,/메뉴를 찾지 못했어요/);
  assert.ok((await reply.synthesize(reply.speechTexts[0])).byteLength);
  assert.equal(calls.filter(call=>call.path.endsWith('/turns')).length,2);
});

test('deleting stored history keeps the recommendation and account clear drops all dialogue memory',async()=>{
  const {api,calls}=await storedDialogueClient();
  await api.startRecommendationConversation();const previous=api.state.result;
  const sid=api.state.recommendationConversation.session_id;
  await api.conversationHistory(sid);await api.deleteRecommendationConversation(sid);
  assert.equal(calls.at(-1).method,'DELETE');assert.equal(api.state.result,previous);
  assert.equal(api.state.recommendationConversation,null);
  await api.startRecommendationConversation();await api.conversationHistory(api.state.recommendationConversation.session_id);
  api.clearSession();assert.equal(api.state.recommendationConversation,null);assert.equal(api.state.conversationHistory,null);
});


test('two missing reads allow a single identical retry of the original turn',async()=>{
  let attempts=0;
  const {api,calls}=await storedDialogueClient({turnResponse:()=>++attempts===1 ? response({},504) : null});
  await api.refineRecommendation('20분으로 해줘');
  const [first,one,two,last]=calls.slice(-4);
  assert.equal(one.method,'GET');assert.equal(two.path,one.path);
  assert.ok(one.path.endsWith('/turns/'+first.body.turn_id));
  assert.deepEqual(last.body,first.body);
  assert.equal(attempts,2);
  assert.equal(api.state.recommendationConversation.pending,null);
});


test('clarification blocks stored confirmation locally and permits a later valid refinement',async()=>{
 const {api,calls}=await storedDialogueClient({turnResponse:(body,value)=>body.text==='별로야' ? response({...value,status:'clarification_required'}):null});
 await api.startRecommendationConversation();const previous=api.state.result;
 await api.refineRecommendation('20분으로 해줘');await api.refineRecommendation('별로야');
 const count=calls.length;
 await assert.rejects(api.confirmRecommendationConversation(),error=>error.status===400);
 assert.equal(calls.length,count);assert.equal(api.state.recommendationConversation.pending,null);
 await api.refineRecommendation('30분으로 해줘');
 assert.equal(calls.at(-1).body.base_revision,2);assert.equal(api.state.result,previous);
 assert.ok(api.state.recommendationConversation.proposal);
});

test('definite rejected writes release pending while stale and expired sessions require an explicit new start',async()=>{
 for (const status of [400,409,410]) {
  let rejected=false;
  const {api,calls}=await storedDialogueClient({turnResponse:()=>{
   if(rejected)return null;rejected=true;return response({error:'synthetic rejection'},status);
  }});
  await api.startRecommendationConversation();const previous=api.state.result;
  await assert.rejects(api.refineRecommendation('20분으로 해줘'),error=>error.status===status);
  assert.equal(api.state.recommendationConversation.pending,null);
  if(status!==400) {
   const count=calls.length;
   await assert.rejects(api.refineRecommendation('30분으로 해줘'));
   assert.equal(calls.length,count);
   await api.startRecommendationConversation();
  }
  await api.refineRecommendation('30분으로 해줘');
  assert.equal(api.state.recommendationConversation.pending,null);assert.equal(api.state.result,previous);
 }
});

test('a transient 404 then saved response never posts again',async()=>{
 let reads=0;
 const {api,calls}=await storedDialogueClient({lose:true,lookupResponse:()=>++reads===1 ? response({},404) : null});
 await api.refineRecommendation('20분으로 해줘');
 assert.equal(reads,2);
 assert.equal(calls.filter(c=>c.path.endsWith('/turns')).length,1);
 assert.equal(api.state.recommendationConversation.pending,null);
});

test('voice recovers a lost confirmation through processing and displays its stored menu once',async()=>{
 let saved,reads=0;
 const {api,calls,conditions,setText,second}=await storedDialogueClient({shortIds:true,
   turnResponse:(body,value)=>{
     if(body.action==='confirm'){saved=value;return response({},504);}
   },
   lookupResponse:()=>response(++reads===1 ? {...saved,execution_status:'processing',result_request_id:null} : saved)
 });
 await api.refineRecommendation('20분으로 해줘');
 setText('좋아');
 const stages=[];
 const reply=await api.recommendByVoice(undefined,conditions,{recording:new Blob(['test']),signal:new AbortController().signal,
   onStage:stage=>stages.push(stage)});
 assert.ok(stages.includes('recovering'));
 assert.equal(reads,2);
 assert.equal(api.state.result.request_id,second);
 assert.equal(reply.recommendation.request_id,second);
 assert.equal(calls.filter(c=>c.path.endsWith('/turns')&&c.body.action==='confirm').length,1);
 assert.equal(calls.filter(c=>c.path==='/api/recommendations').length,1);
 assert.equal(calls.filter(c=>c.path==='/api/recommendations/'+second).length,1);
 assert.equal(api.state.recommendationConversation.pending,null);
});

test('unknown confirmation keeps the menu, speaks guidance and allows a fresh conversation',async()=>{
 let saved;
 const {api,calls,conditions,setText}=await storedDialogueClient({
   turnResponse:(body,value)=>{
     if(body.action==='confirm'){
       saved={...value,execution_status:'unknown',result_request_id:null};
       return response(saved);
     }
   },lookupResponse:()=>response(saved)
 });
 const previous=api.state.result;
 await api.refineRecommendation('20분으로 해줘');
 setText('좋아');
 const reply=await api.recommendByVoice(undefined,conditions,{recording:new Blob(['test']),signal:new AbortController().signal});
 assert.match(reply.answer,/기존 메뉴/);
 assert.ok(reply.audio.listen);
 assert.equal(api.state.result,previous);
 assert.equal(api.state.recommendationConversation.pending,null);
 await api.refineRecommendation('30분으로 해줘');
 assert.equal(calls.filter(c=>c.path==='/api/recommendation-conversations').length,2);
 assert.equal(calls.filter(c=>c.path.endsWith('/turns')&&c.body.action==='confirm').length,1);
});

test('stopping during recovery does not resend a turn, even after missing reads',async()=>{
 const controller=new AbortController();
 const {api,calls}=await storedDialogueClient({turnResponse:()=>response({},503),
   lookupResponse:()=>{controller.abort();return response({},404);}});
 await assert.rejects(api.refineRecommendation('20분으로 해줘',[],{signal:controller.signal}));
 assert.ok(api.state.recommendationConversation.pending);
 await api.recoverRecommendationConversation();
 assert.equal(calls.filter(c=>c.path.endsWith('/turns')).length,1);
 assert.equal(api.state.recommendationConversation.pending,null);
});

test('recovery does not read or write again after a household change', async()=>{
 const {api,calls}=await storedDialogueClient({lose:true,lookupResponse:()=>{api.clearSession();return response({},404);}});
 const previous=api.state.result;
 await assert.rejects(api.refineRecommendation('20분으로 해줘'));
 assert.equal(api.state.session,null);
 assert.equal(api.state.result,previous);
 assert.equal(api.state.recommendationConversation,null);
 assert.equal(calls.filter(c=>c.path.endsWith('/turns')).length,1);
});

test('failed status checks never authorize a resend and only a later read restores the menu', async()=>{
 let readable=false;
 const {api,calls,second}=await storedDialogueClient({
   turnResponse:(body,value)=>body.action==='confirm' ? response({...value,result_request_id:null,execution_status:'processing'}) : null,
   lookupResponse:()=>!readable ? response({},503) : response({
     session_id:api.state.recommendationConversation.session_id,turn_id:api.state.recommendationConversation.pending.turn_id,
     revision:2,action:'confirm',status:'clarification_required',execution_status:'succeeded',result_request_id:second,
     conditions:{cook_time_limit_minutes:20}})
 });
 await api.refineRecommendation('20분으로 해줘');
 const previous=api.state.result;
 await assert.rejects(api.confirmRecommendationConversation(),/마이크/);
 assert.equal(api.state.result,previous);
 assert.ok(api.state.recommendationConversation.pending);
 assert.equal(calls.filter(c=>c.path.includes('/turns/')).length,4);
 readable=true;
 await api.recoverRecommendationConversation();
 assert.equal(api.state.result.request_id,second);
 assert.equal(calls.filter(c=>c.body?.action==='confirm').length,1);
});

test('stored history navigates 31 sessions and 51 turns using read-only cursors and can delete the older session',async()=>{
 const sessions=Array.from({length:31},(_,i)=>({id:'20000000-0000-4000-8000-'+String(i).padStart(12,'0')}));
 const second='10000000-0000-4000-8000-000000000004';
 const {api,calls}=await storedDialogueClient({historyResponse:path=>{
  const url=new URL(path,'http://synthetic.local');
  if(url.pathname==='/api/recommendation-conversations') {
   const offset=Number(url.searchParams.get('offset')||0);
   return response({sessions:sessions.slice(offset,offset+30),has_more:offset+30<31,offset});
  }
  const after=Number(url.searchParams.get('after_revision')||0),sid=url.pathname.split('/').at(-1);
  return response({session_id:sid,turns:Array.from({length:after===0?50:1},(_,i)=>({revision:after+i+1,
   ...(after ? {action:'confirm',result_request_id:second}:{action:'refine'})})),messages:[],has_more:after===0});
 }});
 await api.conversationHistory();assert.equal(api.state.conversationHistory.sessions.length,30);
 await api.conversationHistory(undefined,{offset:30});assert.equal(api.state.conversationHistory.sessions[0].id,sessions[30].id);
 const sid=sessions[30].id,previous=api.state.result;
 await api.conversationHistory(sid);assert.equal(api.state.conversationHistory.turns.length,50);
 await api.conversationHistory(sid,{afterRevision:50});
 assert.equal(api.state.conversationHistory.turns[0].revision,51);
 assert.deepEqual(Array.from(api.state.conversationHistory.pageCursors),[0]);
 assert.equal(api.state.conversationHistory.list_offset,30);
 await api.conversationRecommendation(second);assert.equal(api.state.result,previous);
 await api.conversationHistory(sid,{afterRevision:0});assert.equal(api.state.conversationHistory.pageCursors.length,0);
 await api.conversationHistory(sid,{afterRevision:50});
 assert.equal(calls.filter(call=>call.path.endsWith('/turns')).length,0);
 assert.equal(calls.filter(call=>call.path==='/api/recommendations').length,1);
 await api.deleteRecommendationConversation(sid);
 assert.equal(calls.at(-1).method,'DELETE');assert.equal(api.state.result,previous);
});

test('late history page responses cannot overwrite a newer selected page',async()=>{
 let release;
 const {api}=await storedDialogueClient({historyResponse:path=>path.includes('offset=30') ? response({sessions:[{id:'newer'}],has_more:false}):
  new Promise(resolve=>{release=()=>resolve(response({sessions:[{id:'older'}],has_more:true}));})});
 const earlier=api.conversationHistory();const rejected=assert.rejects(earlier,error=>error.status===409);
 await api.conversationHistory(undefined,{offset:30});release();await rejected;
 assert.equal(api.state.conversationHistory.sessions[0].id,'newer');
});


test('a retry rejected with 400 releases the original pending payload for a corrected request',async()=>{
 let count=0;
 const {api}=await storedDialogueClient({turnResponse:()=>++count===1 ? response({},503) : count===2 ? response({},400):null});
 await assert.rejects(api.refineRecommendation('20분으로 해줘'),error=>error.status===400);
 assert.equal(api.state.recommendationConversation.pending,null);
 await api.refineRecommendation('30분으로 해줘');
 assert.equal(api.state.recommendationConversation.pending,null);
});

test('external meal nutrition uses the authenticated routes for the active DB contract', async () => {
  const foodRef = {food_id: 'test-food', release_id: '10000000-0000-4000-8000-000000000001'};
  for (const operating of [false, true]) {
    const household = operating ? '10000000-0000-4000-8000-000000000003' : 1;
    const member = operating ? '10000000-0000-4000-8000-000000000004' : 3;
    const prefix = operating ? '/api/external-meals/catalog' : '/api/external-meals';
    const {api, calls} = client(path => {
      if (path === '/api/auth/login') return response({
        access_token: 'synthetic-token', expires_at: Date.now() / 1000 + 1200, household_id: household, role: 'owner',
      });
      if (path === `/api/households/${household}`) return response({id: household, members: [{id: member}]});
      return response({});
    }, operating ? {KINI_DB_CONTRACT: 'lg_kini_v2'} : {}, {lgKini: !operating});
    await api.login('synthetic', 'synthetic-password', household);
    await api.identifyExternalMeal(new Blob(['image'], {type: 'image/jpeg'}));
    assert.equal(calls.at(-1).path, prefix + '/identify');
    assert.equal(calls.at(-1).headers['Content-Type'], 'image/jpeg');
    await api.externalMealNutrition('비빔밥', foodRef, new AbortController().signal);
    assert.deepEqual(calls.at(-1).body, {menu_name: '비빔밥', food_ref: foodRef});
    assert.equal(calls.at(-1).path, prefix + '/nutrition');
    const portions = [{member_id: member, amount: 200, unit: 'g', source: 'user_entered'}];
    await api.saveExternalMeal({menu_name: '비빔밥', participant_ids: [member], portions, food_ref: foodRef});
    assert.deepEqual(calls.at(-1).body.portions, portions);
    assert.equal(calls.at(-1).path, prefix + (operating ? '/records' : ''));
    assert.equal(calls.at(-1).headers.Authorization, 'Bearer synthetic-token');
  }
});

test('production outflow creation carries the selected lot, grams and cooking owner', async () => {
  const {api,calls}=client(path => identity(path) || response({event_id:'event',status:'applied'}), {KINI_DB_CONTRACT:'lg_kini_v2'});
  await api.login('synthetic','synthetic-password',1);
  await api.takeStockOut({id:'lot',ingredient_id:'ingredient:bean',name:'Beans'},25);
  const creation=calls.find(c => c.path==='/api/data/inventory/events');
  const confirmation=calls.find(c => c.path.endsWith('/confirm'));
  for (const key of ['inventory_item_id','ingredient_id','quantity_g'])
    assert.equal(creation.body[key],confirmation.body[key]);
  assert.equal(creation.body.inventory_item_id,'lot');
});

test('original-unit outflow retries the same pending event and invalidates inventory menus', async () => {
  let lost=true;
  const {api,calls}=client(path => {
    if (identity(path)) return identity(path);
    if (path.endsWith('/confirm') && lost) { lost=false;throw new TypeError('lost response'); }
    return response({event_id:'event',status:'applied'});
  }, {KINI_DB_CONTRACT:'lg_kini_v2'});
  await api.login('synthetic','synthetic-password',1);
  const item={id:'lot',ingredient_id:'ingredient:bean',name:'Beans',unit:'개'};
  api.state.inventoryRecipes={status:'ready',ready:[{id:'stale'}]};
  await assert.rejects(api.takeStockOut(item,.5,'개'));
  await assert.rejects(api.takeStockOut(item,1,'개'));
  await api.takeStockOut(item,.5,'개');
  const created=calls.filter(c=>c.path==='/api/data/inventory/events');
  assert.equal(created.length,2);
  assert.equal(created[0].body.client_event_id,created[1].body.client_event_id);
  assert.equal(created[0].body.quantity,.5);
  assert.equal(created[0].body.unit,'개');
  assert.equal(created[0].body.quantity_g,undefined);
  assert.equal(api.state.inventoryRecipes.status,'idle');
  await assert.rejects(api.takeStockOut(item,NaN,'개'));
  await assert.rejects(api.takeStockOut(item,1,'ml'));
});

test('quantity correction without unit preserves its request key after a lost response', async () => {
  let lost=true;
  const {api,calls}=client((path,options)=>{
    if (identity(path)) return identity(path);
    if(options.method==='PATCH' && lost){lost=false;throw new TypeError('lost response');}
    return response({status:'saved'});
  }, {KINI_DB_CONTRACT:'lg_kini_v2'});
  await api.login('synthetic','synthetic-password',1);
  await assert.rejects(api.updateInventoryQuantity('lot',2));
  await api.updateInventoryQuantity('lot',2);
  const writes=calls.filter(c=>c.method==='PATCH');
  assert.ok(writes[0].body.client_event_id);
  assert.equal(writes[0].body.client_event_id,writes[1].body.client_event_id);
});


test('pre-cooking research preserves conditions and displays only validated material choices before confirmation', async()=>{
  const old={...structuredClone(success),recommendations:[{recipe_id:2,name:'source',can_start_cooking:false}]};
  const stages=[];
  const {api,calls}=client((path,options)=>{
    const auth=identity(path);if(auth)return auth;
    if(path.endsWith('/preview'))return response({status:'substitution_preview',ingredients:[{name:'replacement',quantity_g:50}],steps:['replacement step'],confirmation_token:'confirmed'});
    if(path.endsWith('/pre-cooking-substitutions')){
      const body=JSON.parse(options.body);stages.push(body.stage);
      if(body.stage==='cache')return response({status:'research_required',candidates:[],next_stage:'suggest',work_token:'work1'});
      if(body.stage==='suggest')return response({status:'research_required',candidates:[],next_stage:'verify',work_token:'work2'});
      return response({status:'substitutions_available',candidates:[{name:'replacement',selection_token:'chosen'}]});
    }
    if(path==='/api/cooking-sessions')return response({id:'session',recipe_id:2,status:'active',steps:['replacement step']});
    return response(old);
  },{KINI_DB_CONTRACT:'lg_kini_v2'});
  await api.login('synthetic','synthetic-password',1);api.selectMembers([3]);
  api.state.result=old;api.state.picked=2;
  const result=await api.preCookingCandidates(2,'source-id');
  assert.deepEqual(stages,['cache','suggest','verify']);
  assert.equal(api.state.result,old);assert.equal(api.state.cooking,null);
  assert.equal(result.candidates[0].name,'replacement');
  assert.equal(calls.some(c=>c.path==='/api/cooking-sessions'),false);
  await assert.rejects(()=>api.startCooking(2,true,{}));
  const plan=await api.preCookingPreview(2,'chosen');
  await assert.rejects(()=>api.startCooking(2,false,{},plan.confirmation_token));
  await api.startCooking(2,true,{},plan.confirmation_token);
  assert.equal(calls.at(-1).body.confirmation_token,'confirmed');
  const instructions=await api.recipeInstructions(2);
  assert.deepEqual(Array.from(instructions.steps),['replacement step']);
});

test('the prepared review belongs to this cooking session and does not resume an unused microphone', async()=>{
  for(const id of ['current', 'other']){
    const seed={cooking_session_id:id,context_version:'a'.repeat(64),capture:{phase:'cooking',changes:[]}};
    const {api,calls}=client((path,options)=>{
      if(identity(path))return identity(path);
      if(path==='/api/cooking-sessions')return response({id:'current',request_id:11,status:'active',initial_dialogue:seed});
      if(path.endsWith('/dialogue'))return response({state:seed,answer:'',audio:{listen:true}});
      throw Error(path);
    },{KINI_DB_CONTRACT:'lg_kini_v2'});
    await api.login('synthetic','synthetic-password',1);
    api.state.result=structuredClone(success);api.state.picked=2;
    await api.startCooking(2,true,{},{preparation:{confirmed:true}});
    assert.equal(api.state.cookingDialogue,id==='current'?seed:null);
    assert.equal(calls.filter(c=>c.path.endsWith('/dialogue')).length,0);
    if(id==='current'){
      const packet={action:'start',signal:new AbortController().signal};
      await api.cookingVoiceTurn(packet);
      await api.cookingVoiceTurn(packet);
      assert.deepEqual(calls.filter(c=>c.path.endsWith('/dialogue')).map(c=>c.body.action),['start','resume']);
    }
  }
});

test('merged cooking start keeps entered weights and confirmation tokens in separate requests',async()=>{
  for(const [input,field,value] of [[{'1':12.5},'missing_weights_g',{'1':12.5}],['confirmed-plan','confirmation_token','confirmed-plan']]){
    const result=structuredClone(success);
    const {api,calls}=client(path=>identity(path) || response(path==='/api/cooking-sessions' ? {id:'session',status:'active'} : result),{KINI_DB_CONTRACT:'lg_kini_v2'});
    await api.login('synthetic','synthetic-password',1);
    api.state.result=result;
    api.state.preCooking={recipeId:2,preparationToken:'older-preparation'};
    await api.startCooking(2,true,{},input);
    const body=calls.find(c=>c.path==='/api/cooking-sessions').body;
    assert.deepEqual(body[field],value);
    assert.equal(Object.hasOwn(body,'preparation_token'),false);
    assert.equal(Object.hasOwn(body,field==='confirmation_token' ? 'missing_weights_g' : 'confirmation_token'),false);
  }
});

test('switching menu during pre-cooking search discards late results without changing recommendation conditions',async()=>{
  let resolve;
  const {api}=client(path=>identity(path) || new Promise(done=>{resolve=done;}));
  await api.login('synthetic','synthetic-password',1);api.selectMembers([3]);
  const old=structuredClone(success);api.state.result=old;api.state.picked=2;
  const pending=api.preCookingCandidates(2,'source');
  api.state.picked=null;api.state.preCooking=null;
  resolve(response({status:'substitutions_available',candidates:[{name:'late',selection_token:'late'}]}));
  await assert.rejects(()=>pending,/다시 조회/);
  assert.equal(api.state.result,old);assert.equal(api.state.preCooking,null);
  assert.deepEqual(Array.from(api.state.selected),[3]);
});

test('pre-cooking external failure preserves the previous selection and never starts cooking',async()=>{
  const {api}=client(path=>identity(path)||response({status:'substitution_unavailable',message:'unavailable',reason_code:'external_budget_exhausted',candidates:[]}));
  await api.login('synthetic','synthetic-password',1);api.selectMembers([3]);
  api.state.result=structuredClone(success);api.state.picked=2;
  const previous={recipeId:2,preview:{confirmation_token:'old'}};api.state.preCooking=previous;
  await assert.rejects(()=>api.preCookingCandidates(2,'source'),/unavailable/);
  assert.equal(api.state.preCooking,previous);assert.equal(api.state.picked,2);assert.equal(api.state.cooking,null);
});


test('a failure after pre-cooking preparation preserves the earlier confirmed preview',async()=>{
  const {api}=client((path,options)=>identity(path)||response(JSON.parse(options.body).stage==='cache'
    ? {status:'research_required',candidates:[],next_stage:'suggest',work_token:'public-work'}
    : {status:'substitution_unavailable',candidates:[],message:'budget',reason_code:'external_budget_exhausted'}));
  await api.login('synthetic','synthetic-password',1);api.selectMembers([3]);
  api.state.result=structuredClone(success);api.state.picked=2;
  const previous={recipeId:2,preview:{confirmation_token:'original'}};api.state.preCooking=previous;
  await assert.rejects(()=>api.preCookingCandidates(2,'source'),/budget/);
  assert.equal(api.state.preCooking,previous);assert.equal(api.state.cooking,null);
});

test('review-only menus require replacement confirmation and survive saved recommendation lookup',async()=>{
  const review={...structuredClone(success),status:'no_safe_recommendation',recommendations:[],
    allergy_review_candidates:[{recipe_id:2,name:'conflicting menu',can_start_cooking:false}]};
  const {api,calls}=client(path=>identity(path)||response(path==='/api/cooking-sessions'
    ? {id:'isolated-session',status:'active'} : review),{KINI_DB_CONTRACT:'lg_kini_v2'});
  await api.login('synthetic','synthetic-password',1);api.selectMembers([3]);
  api.state.result=review;api.state.picked=2;
  await assert.rejects(()=>api.startCooking(2,true,{}),/알레르기 충돌/);
  assert.equal(calls.some(c=>c.path==='/api/cooking-sessions'),false);
  await api.startCooking(2,true,{},'replacement-confirmed');
  assert.equal(calls.filter(c=>c.path==='/api/cooking-sessions').length,1);
  assert.equal(calls.at(-1).body.confirmation_token,'replacement-confirmed');
  api.state.cooking=null;
  await api.startCooking(2,true,{}, {confirmation_token:'replacement-confirmed',original_member_ids:[3]});
  assert.deepEqual(calls.at(-1).body.original_member_ids,[3]);
});

test('source and alternative portion confirmations propagate separately and do not create a session',async()=>{
  const {api,calls}=client((path,options)=>{
    const auth=identity(path);if(auth)return auth;
    if(path.endsWith('/preparation'))return response({status:'preparation_confirmed',preparation_token:JSON.parse(options.body).target==='alternative'?'alt-portions':'source-portions'});
    if(path.endsWith('/preview'))return response({status:'preparation_required',alternative_preparation:{lines:[]}});
    return response({status:'no_verified_substitution',candidates:[]});
  },{KINI_DB_CONTRACT:'lg_kini_v2'});
  await api.login('synthetic','synthetic-password',1);api.selectMembers([3]);
  api.state.result=structuredClone(success);api.state.picked=2;
  await api.recipePreparation(2,{action:'confirm',confirmation:{confirmed:true}});
  await api.recipePreparation(2,{action:'inspect'});
  assert.equal(calls.at(-1).body.preparation_token,undefined);
  assert.equal(api.state.preCooking.preparationToken,'source-portions');
  await api.preCookingCandidates(2,'source');
  assert.equal(calls.at(-1).body.preparation_token,'source-portions');
  await api.recipePreparation(2,{action:'confirm',target:'alternative',selection_token:'choice'});
  assert.equal(calls.at(-1).body.preparation_token,'source-portions');
  assert.equal(api.state.preCooking.preparationToken,'source-portions');
  const result=await api.preCookingPreview(2,'choice','alt-portions');
  assert.equal(result.status,'preparation_required');
  assert.equal(calls.at(-1).body.preparation_token,'source-portions');
  assert.equal(calls.at(-1).body.alternative_preparation_token,'alt-portions');
  assert.equal(calls.some(c=>c.path==='/api/cooking-sessions'),false);
});

test('preparation timeout names the affected step and retains the previous confirmation',async()=>{
  const {api}=client((path)=>identity(path)||response({
    message:'추천 처리 시간이 초과됐습니다.',
    ai_error_code:'deadline_exceeded',
  },504));
  await api.login('synthetic','synthetic-password',1);api.selectMembers([3]);
  api.state.result=structuredClone(success);api.state.picked=2;
  const saved={recipeId:2,preparationToken:'source-portions'};
  api.state.preCooking=saved;
  await assert.rejects(()=>api.recipePreparation(2,{action:'inspect'}), error=>
    error.status===504 && error.code==='deadline_exceeded' && /재료·인분 확인 시간/.test(error.message));
  assert.equal(api.state.preCooking,saved);
});


test('time-only edits retain full visible conditions but synthesize a shorter announcement',async()=>{
  const draft={cook_time_limit_minutes:20,purchase_allowed:true,required_ingredients:[],excluded_ingredients:[],nutrition_focus:[]};
  let spoken;
  const {api}=await signedInClient((path,options)=>{
    if(path.startsWith('/api/recommendations/transcribe?'))return response({source_request_id:1,transcript:'우리 시간은 20분으로 해줘'});
    if(path==='/api/recommendations/refine')return response({source_request_id:1,status:'conditions_proposed',conditions:draft,changed_fields:['cook_time_limit_minutes']});
    if(path==='/api/recommendations/speech'){spoken=JSON.parse(options.body).text;return response({source_request_id:1,audio_base64:'UklGRg==',mime_type:'audio/wav'});}
    return response({...success,request_id:1,participant_ids:[3,4]});
  });
  await api.recommend({});
  const reply=await api.recommendByVoice(undefined,{}, {recording:new Blob(['audio']),signal:new AbortController().signal});
  assert.ok(!spoken);
  await reply.synthesize(reply.speechTexts[0]);
  assert.match(spoken,/20분/);assert.match(spoken,/다시 추천할까요/);
  assert.ok(spoken.length<reply.answer.length);assert.match(reply.answer,/구매 허용/);
  assert.equal(reply.state.pending_conditions.cook_time_limit_minutes,20);
});


test('voice passes assistant context and applies a semantic confirmation exactly once',async()=>{
  let text='좀 더 짧게 하고 싶어',recCalls=0,refineCalls=0;
  const draft={meal_type:'dinner',cook_time_limit_minutes:20,purchase_allowed:true,required_ingredients:[],excluded_ingredients:[],nutrition_focus:[]};
  const {api,calls}=await signedInClient((path,options)=>{
    if(path.startsWith('/api/recommendations/transcribe?'))return response({source_request_id:1,transcript:text});
    if(path==='/api/recommendations/speech')return response({source_request_id:1,audio_base64:'UklGRg==',mime_type:'audio/wav'});
    if(path==='/api/recommendations/refine'){
      const body=JSON.parse(options.body);refineCalls++;
      if(refineCalls===2){assert.match(body.prior_answers[0],/20분/);assert.equal(body.pending_conditions.cook_time_limit_minutes,20);return response({source_request_id:1,action:'confirm',status:'conditions_proposed',conditions:draft});}
      return response({source_request_id:1,status:'conditions_proposed',conditions:draft,changed_fields:['cook_time_limit_minutes']});
    }
    return response({...success,request_id:++recCalls,participant_ids:[3,4]});
  });
  await api.recommend({});const previous=api.state.result;
  const turn={recording:new Blob(['audio']),signal:new AbortController().signal};
  const first=await api.recommendByVoice(undefined,{},turn);
  assert.equal(api.state.result,previous);assert.equal(recCalls,1);
  text='아 됐고 방금 얘기한 걸로 그냥 가자';
  const confirmed=await api.recommendByVoice(undefined,{}, {...turn,state:first.state});
  assert.equal(recCalls,2);assert.equal(refineCalls,2);assert.equal(confirmed.conditions.cook_time_limit_minutes,20);
  assert.equal(confirmed.audio.listen,false);
});

test('text semantic confirmation stores a new result only after valid recommendation success',async()=>{
  let recCalls=0,fail=true;
  const draft={meal_type:'dinner',cook_time_limit_minutes:20,purchase_allowed:true};
  const {api}=await signedInClient(path=>{
    if(path==='/api/recommendations/refine')return response({source_request_id:1,action:'confirm',status:'conditions_proposed',conditions:draft});
    recCalls++;return recCalls>1&&fail ? response({status:'api_error',recommendations:[]}) : response({...success,request_id:recCalls,participant_ids:[3,4]});
  });
  await api.recommend({});const previous=api.state.result;
  const options={pendingConditions:draft,priorAnswers:['20분으로 바꿀까요?'],applyConfirmation:true};
  await assert.rejects(api.refineRecommendation('방금 걸로 가자',[],options));assert.equal(api.state.result,previous);
  fail=false;const result=await api.refineRecommendation('방금 걸로 가자',[],options);
  assert.equal(result.conditions.cook_time_limit_minutes,20);assert.equal(api.state.result,result.recommendation);
});


test('cloud dialogue consent is saved explicitly, sent on the turn, revoked, and cleared on logout',async()=>{
  const {api,calls}=client((path,options)=>{
    if(identity(path))return identity(path);
    if(path==='/api/account/dialogue-consent'){
      assert.equal(options.method,'PUT');
      return response({external_dialogue_consent:JSON.parse(options.body).granted});
    }
    if(path==='/api/recommendations/refine'){
      assert.equal(JSON.parse(options.body).external_dialogue_consent,true);
      return response({source_request_id:1,status:'clarification_required',question:'몇 분으로 할까요?'});
    }
    return response({...success,request_id:1,participant_ids:[3]});
  },{KINI_EXTERNAL_DIALOGUE:true});
  await api.login('synthetic','synthetic-password',1);api.selectMembers([3]);await api.recommend({});
  await assert.rejects(api.refineRecommendation('좀 짧게 해봐'),error=>error.status===403);
  assert.equal(calls.filter(c=>c.path==='/api/recommendations/refine').length,0);
  await api.setDialogueConsent(true);await api.refineRecommendation('좀 짧게 해봐');
  await api.setDialogueConsent(false);
  await assert.rejects(api.refineRecommendation('좀 짧게 해봐'),error=>error.status===403);
  assert.equal(calls.filter(c=>c.path==='/api/recommendations/refine').length,1);
  await api.setDialogueConsent(true);
  api.clearSession();assert.equal(api.state.externalDialogueConsent,false);
});


test('acknowledging a held proposal after controller restoration never invokes fast confirmation',async()=>{
  let text='아니 아직 다시 추천하지 마',recommendations=0,refinements=0;
  const draft={meal_type:'dinner',cook_time_limit_minutes:20,purchase_allowed:true};
  const {api}=await signedInClient(path=>{
    if(path.startsWith('/api/recommendations/transcribe?'))return response({source_request_id:1,transcript:text});
    if(path==='/api/recommendations/speech')return response({source_request_id:1,audio_base64:'UklGRg==',mime_type:'audio/wav'});
    if(path==='/api/recommendations/refine'){refinements++;return response({source_request_id:1,action:'hold',status:'conditions_proposed',conditions:draft,message:'기존 변경안을 유지할게요.'});}
    return response({...success,request_id:++recommendations,participant_ids:[3,4]});
  });
  await api.recommend({});
  const turn={recording:new Blob(['audio']),signal:new AbortController().signal,
    state:{source_request_id:1,pending_conditions:draft,prior_turns:[],prior_answers:[]}};
  const held=await api.recommendByVoice(undefined,{},turn);
  assert.equal(held.state.confirmation_offered,false);assert.match(held.state.prior_answers[0],/유지/);
  text='응';const restored=JSON.parse(JSON.stringify(held.state));
  const acknowledged=await api.recommendByVoice(undefined,{}, {...turn,state:restored});
  assert.equal(refinements,1);assert.equal(recommendations,1);assert.equal(acknowledged.state.confirmation_offered,false);
});

test('meal reminder actions and period reports use the household session and preserve record context',async()=>{
  const {api,calls}=await signedInClient(()=>response({reminders:[],reports:[]}));
  const reminder={member_id:'person',meal_date:'2026-12-09',meal_slot:'lunch',attempt:2};
  await api.mealReminders();
  await api.respondMealReminder(reminder,'later');
  await api.saveReminderMeal(reminder,'점심 메뉴',0.5,'same-request-key');
  await api.periodReport('weekly','person');
  const relevant=calls.filter(c=>c.path.startsWith('/api/meal-reminders') || c.path.startsWith('/api/reports/period') || c.path==='/api/meal-records');
  assert.equal(relevant.length,4);
  assert.ok(relevant.every(c=>c.headers.Authorization==='Bearer synthetic-token'));
  assert.equal(relevant[1].body.attempt,2);
  assert.equal(relevant[2].body.meal_slot,'lunch');
  assert.equal(relevant[2].body.items[0].quantity,0.5);
  assert.equal(relevant[2].body.request_key,'same-request-key');
});

test('late period report and reminder replies are rejected after logout',async()=>{
  let resolveReport,resolveReminders;
  const {api}=await signedInClient(path=>{
    if(path.startsWith('/api/reports/period')) return new Promise(resolve=>{resolveReport=resolve;});
    if(path==='/api/meal-reminders') return new Promise(resolve=>{resolveReminders=resolve;});
    return response({});
  });
  const report=api.periodReport('monthly','person');
  const reminders=api.mealReminders();
  api.clearSession();
  resolveReport(response({reports:[]}));resolveReminders(response({reminders:[]}));
  await assert.rejects(report,e=>e.status===409);
  await assert.rejects(reminders,e=>e.status===409);
});

test('report AI uses a separate explicit boolean consent and no implicit dialogue consent',async()=>{
  const {api,calls}=await signedInClient(()=>response({reports:[]}));
  api.state.externalDialogueConsent=true;
  await api.periodReport('weekly','person');
  await api.periodReport('weekly','person',{aiConsent:'true'});
  await api.periodReport('weekly','person',{aiConsent:true});
  const reports=calls.filter(c=>c.path.startsWith('/api/reports/period'));
  assert.equal(reports[0].method,'GET');assert.equal(reports[1].method,'GET');
  assert.equal(reports[2].method,'POST');assert.equal(reports[2].body.report_ai_consent,true);
  assert.equal(reports[2].body.member_id,'person');
});

test('member deletion rejects late reports and clears cached personal context',async()=>{
  const pending=[];
  const {api,calls}=client((path)=>{
    if(identity(path))return identity(path);
    if(path==='/api/private-data/deletion-preview')return response({kind:'member',target_id:3,confirmation_token:'synthetic-proof'});
    if(path==='/api/private-data/delete')return response({kind:'member',target_id:3,deleted:true});
    return new Promise(resolve=>pending.push(resolve));
  });
  await api.login('synthetic','synthetic-password',1);
  const reports=api.loadReports();
  const preview=await api.previewDeletion('member',3);
  assert.equal(api.state.household.members.length,1);
  await api.confirmDeletion(preview);
  pending[0](response({household_id:1,records:[{record_id:90}]}));
  pending[1](response({household_id:1,nutrition_totals:{energy_kcal:500}}));
  await assert.rejects(reports,e=>e.status===409);
  assert.equal(api.state.household.members.length,0);
  assert.equal(api.state.history,null);assert.equal(api.state.result,null);
  assert.ok(calls.filter(c=>c.path.startsWith('/api/private-data/')).every(c=>c.headers.Authorization==='Bearer synthetic-token'));
});

test('a rejected deletion preserves existing records and account deletion clears the session',async()=>{
  let reject=true;
  const {api}=client(path=>identity(path) || (path==='/api/private-data/delete'
    ? reject ? response({error:'권한 없음'},503):response({deleted:true,kind:'account',target_id:1})
    : response({})));
  await api.login('synthetic','synthetic-password',1);
  await assert.rejects(api.confirmDeletion({kind:'member',target_id:3,confirmation_token:'proof'}),e=>e.status===503);
  assert.equal(api.state.household.members.length,1);
  reject=false;
  await api.confirmDeletion({kind:'account',target_id:1,confirmation_token:'proof'},'synthetic-password');
  assert.equal(api.state.session,null);assert.equal(api.state.household.members.length,0);
  assert.equal(api.state.household.id,null);
});


test("compact menu and ingredient rules reach validation without invented defaults", async () => {
  const {api,calls}=await signedInClient(() => response(success));
  await api.recommend({menu:{name:null,cuisine:'japanese'},ingredient_rules:[
    {ingredient_id:null,name:'콩',role:'main',priority:null}]});
  const request=calls.find(call=>call.path==='/api/recommendations').body;
  assert.equal(request.menu.cuisine,'japanese');
  assert.equal(request.purchase_allowed,false);
  assert.equal(request.ingredient_rules[0].role,'main');
  assert.equal('required_ingredients' in request,false);
  assert.equal('featured_ingredients' in request,false);
  assert.equal('excluded_ingredients' in request,false);
});

for (const [cuisine,label] of [['western','양식'],['chinese','중식'],['japanese','일식']]) {
  test(`cuisine ${cuisine} is preserved in requests and spoken confirmation`, async () => {
    const draft={meal_type:'dinner',cuisine,purchase_allowed:false};
    const {api,calls}=await signedInClient(path => {
      if (path.startsWith('/api/recommendations/transcribe?')) return response({source_request_id:1,transcript:`${label}으로 추천해줘`});
      if (path==='/api/recommendations/speech') return response({source_request_id:1,audio_base64:'UklGRg==',mime_type:'audio/wav'});
      if (path==='/api/recommendations/refine') return response({source_request_id:1,status:'conditions_proposed',conditions:draft,changed_fields:['cuisine']});
      return response({...success,request_id:1});
    });
    await api.recommend(draft);
    assert.equal(calls.find(call=>call.path==='/api/recommendations').body.cuisine,cuisine);
    const result=await api.recommendByVoice(undefined,draft,{recording:new Blob(['synthetic audio'],{type:'audio/webm'}),signal:new AbortController().signal});
    assert.match(result.answer,new RegExp(label));
    assert.equal(calls.filter(call=>call.path==='/api/recommendations').length,1);
  });
}


test('compact RC identities can enter the voice flow without widening session identifiers', async () => {
  const {api}=client(path => identity(path) || response({...success,request_id:'RC000001'}),
    {KINI_DB_CONTRACT:'lg_kini_v2'});
  await api.login('synthetic','synthetic-password',1);
  await api.selectMembers([3]);
  await api.recommend({});
  let received;
  const result=await api.recommendByVoice(async context=>{
    received=context.requestId;
    return {answer:'변경안을 먼저 확인해 주세요.',state:{},audio:{listen:true}};
  },{}, {recording:new Blob(['synthetic audio']),signal:new AbortController().signal});
  assert.equal(received,'RC000001');
  assert.equal(result.audio.listen,true);
  assert.equal(api.state.result.request_id,'RC000001');
});


test('first recognized voice starts storage after STT and never uses unsaved refinement',async()=>{
 const {api,calls,conditions}=await storedDialogueClient();
 await api.recommendByVoice(undefined,conditions,{recording:new Blob(['synthetic']),signal:new AbortController().signal});
 const stt=calls.findIndex(c=>c.path.startsWith('/api/recommendations/transcribe'));
 const start=calls.findIndex(c=>c.path==='/api/recommendation-conversations' && c.method==='POST');
 const turn=calls.findIndex(c=>c.path.endsWith('/turns'));
 assert(stt>=0 && start>stt && turn>start);
 assert.equal(calls[turn].body.input_mode,'voice');
 assert.equal(calls.some(c=>c.path==='/api/recommendations/refine'),false);
});

test('blank text and invalid STT create no empty stored session',async()=>{
 const {api,calls,conditions,setText}=await storedDialogueClient();
 await assert.rejects(api.refineRecommendation('   '));
 setText('');
 await assert.rejects(api.recommendByVoice(undefined,conditions,{recording:new Blob(['synthetic']),signal:new AbortController().signal}));
 assert.equal(calls.some(c=>c.path==='/api/recommendation-conversations'),false);
});

test('uncertain auto start blocks unsaved fallback and explicit retry reuses the same session ID',async()=>{
 let attempts=0;
 const {api,calls}=await storedDialogueClient({startResponse:(body,value)=>++attempts===1 ? response({error:'unavailable'},503):response(value)});
 await assert.rejects(api.refineRecommendation('20분으로 해줘'));
 assert.equal(api.state.recommendationConversation.status,'start_unknown');
 await assert.rejects(api.refineRecommendation('15분으로 해줘'));
 assert.equal(attempts,1);
 assert.equal(calls.some(c=>c.path.endsWith('/turns') || c.path==='/api/recommendations/refine'),false);
 await api.startRecommendationConversation();
 const starts=calls.filter(c=>c.path==='/api/recommendation-conversations' && c.method==='POST');
 assert.deepEqual(starts[0].body,starts[1].body);
 await api.refineRecommendation('15분으로 해줘');
 assert.equal(calls.filter(c=>c.path.endsWith('/turns')).length,1);
});

test('concurrent automatic and explicit start share one request and preserve single pending turn',async()=>{
 let finish;
 const {api,calls}=await storedDialogueClient({startResponse:(body,value)=>new Promise(resolve=>{finish=()=>resolve(response(value));})});
 const first=api.refineRecommendation('20분으로 해줘');
 const second=api.refineRecommendation('15분으로 해줘');
 const explicit=api.startRecommendationConversation();
 assert.equal(calls.filter(c=>c.path==='/api/recommendation-conversations' && c.method==='POST').length,1);
 finish();
 const results=await Promise.allSettled([first,second,explicit]);
 assert.equal(results.filter(r=>r.status==='rejected').length,1);
 assert.equal(calls.filter(c=>c.path.endsWith('/turns')).length,1);
 assert.equal(api.state.recommendationConversation.revision,1);
});

test('late automatic starts cannot save an utterance after logout or changed recommendations',async()=>{
 for(const changed of ['logout','recommendation']) {
  let finish;
  const {api,calls,second}=await storedDialogueClient({startResponse:(body,value)=>new Promise(resolve=>{finish=()=>resolve(response(value));})});
  const pending=api.refineRecommendation('20분으로 해줘');
  if(changed==='logout')api.clearSession();
  else api.state.result={...api.state.result,request_id:second};
  finish();await assert.rejects(pending);
  assert.equal(calls.some(c=>c.path.endsWith('/turns') || c.path==='/api/recommendations/refine'),false);
  if(changed==='logout')assert.equal(api.state.recommendationConversation,null);
 }
});

test('external model consent remains required before any automatic text or voice session',async()=>{
 const {api,calls,conditions}=await storedDialogueClient({externalDialogue:true});
 await assert.rejects(api.refineRecommendation('중식으로 바꿔줘'),e=>e.status===403);
 await assert.rejects(api.recommendByVoice(undefined,conditions,{recording:new Blob(['synthetic']),signal:new AbortController().signal}),e=>e.status===403);
 assert.equal(calls.some(c=>c.path==='/api/recommendation-conversations' || c.path.endsWith('/turns') || c.path==='/api/recommendations/refine'),false);
});


test('CV and CT responses adopt canonical IDs while pending requests retain UUID nonces',async()=>{
 const {api,calls,second}=await storedDialogueClient({shortIds:true});
 await api.refineRecommendation('중식으로 바꿔줘');
 const context=api.state.recommendationConversation;
 assert.equal(context.session_id,'CV000001');assert.match(context.session_request_key,/^[a-f0-9-]{36}$/);
 assert.equal(context.proposal,'CT000001');
 const first=calls.find(c=>c.path.endsWith('/turns'));
 assert.equal(first.path,'/api/recommendation-conversations/CV000001/turns');
 assert.match(first.body.turn_id,/^[a-f0-9-]{36}$/);
 await api.confirmRecommendationConversation();
 const writes=calls.filter(c=>c.path.endsWith('/turns'));
 assert.equal(writes[1].body.confirmed_turn_id,'CT000001');
 assert.match(writes[1].body.turn_id,/^[a-f0-9-]{36}$/);
 assert.equal(api.state.result.request_id,second);
 await api.conversationHistory(context.session_request_key);
 assert.equal(api.state.conversationHistory.session_id,'CV000001');
 await api.conversationHistory('CV000001');
 await api.deleteRecommendationConversation('CV000001');
 assert.equal(api.state.recommendationConversation,null);
});

test('lost CT response recovers by immutable UUID nonce without another turn POST',async()=>{
 const {api,calls}=await storedDialogueClient({shortIds:true,lose:true});
 const recovered=await api.refineRecommendation('20분으로 해줘');
 const context=api.state.recommendationConversation;const original=calls.at(-2).body;
 assert.equal(context.session_id,'CV000001');
 assert.equal(recovered.turn_id,'CT000001');
 assert.equal(recovered.turn_request_key,original.turn_id);
 assert.equal(calls.at(-1).path,'/api/recommendation-conversations/CV000001/turns/'+original.turn_id);
 assert.equal(calls.filter(c=>c.path.endsWith('/turns')).length,1);
 assert.equal(context.proposal,'CT000001');assert.equal(context.pending,null);
});

test('uncertain CV creation repeats the client session nonce and validates canonical response echo',async()=>{
 let attempts=0;
 const {api,calls}=await storedDialogueClient({shortIds:true,startResponse:(body,value)=>++attempts===1 ? response({error:'lost'},503):response(value)});
 await assert.rejects(api.refineRecommendation('20分으로 해줘'));
 const nonce=api.state.recommendationConversation.session_request_key;
 await api.startRecommendationConversation();
 const starts=calls.filter(c=>c.path==='/api/recommendation-conversations' && c.method==='POST');
 assert.equal(starts.length,2);assert.equal(starts[0].body.session_id,nonce);assert.deepEqual(starts[0].body,starts[1].body);
 assert.equal(api.state.recommendationConversation.session_id,'CV000001');
});

for(const bad of ['missing_nonce','wrong_nonce','wrong_session','wrong_session_nonce']) {
 test(`short turn response ${bad} fails closed and keeps pending for recovery`,async()=>{
  const {api,calls}=await storedDialogueClient({shortIds:true,turnResponse:(body,value)=>{
   if(bad==='missing_nonce')delete value.turn_request_key;
   if(bad==='wrong_nonce')value.turn_request_key='10000000-0000-4000-8000-000000000088';
   if(bad==='wrong_session')value.session_id='CV000099';
   if(bad==='wrong_session_nonce')value.session_request_key='10000000-0000-4000-8000-000000000088';
   return response(value);
  }});
  await assert.rejects(api.refineRecommendation('20분으로 해줘'));
  assert.equal(api.state.recommendationConversation.revision,0);
  assert.equal(api.state.recommendationConversation.proposal,null);
  assert.ok(api.state.recommendationConversation.pending);
  assert.equal(calls.some(c=>c.path==='/api/recommendations/refine'),false);
 });
}

test('CV start response without matching UUID echo cannot send the first utterance',async()=>{
 const {api,calls}=await storedDialogueClient({shortIds:true,startResponse:(body,value)=>response({...value,session_request_key:undefined})});
 await assert.rejects(api.refineRecommendation('20분으로 해줘'));
 assert.equal(api.state.recommendationConversation.status,'start_unknown');
 assert.equal(calls.some(c=>c.path.endsWith('/turns')),false);
});


test('production completion accepts canonical E events and rejects lot IDs without a write',async()=>{
  const {api,calls}=client(path=>identity(path)||response({record_id:'ME000001'}),{KINI_DB_CONTRACT:'lg_kini_v2'});
  await api.login('synthetic','synthetic-password',1);api.selectMembers([3]);
  api.state.cooking={id:'10000000-0000-4000-8000-000000000001',status:'active'};
  const items=[{member_id:3,servings:1}];
  const count=calls.length;
  await assert.rejects(()=>api.complete(items,true,false,['I000001']));
  assert.equal(calls.length,count);
  await api.complete(items,true,false,['E000001']);
  assert.deepEqual(calls.at(-1).body.inventory_event_ids,['E000001']);
});


test('canonical CS cooking identity preserves completion request and E event namespace',async()=>{
 const {api,calls}=client(path=>identity(path)||response({record_id:'ME000001'}),{KINI_DB_CONTRACT:'lg_kini_v2'});
 await api.login('synthetic','synthetic-password',1);api.selectMembers([3]);
 api.state.cooking={id:'CS000001',status:'active'};
 await api.complete([{member_id:3,servings:1}],true,false,['E000001']);
 assert.ok(calls.at(-1).path.includes('/cooking-sessions/CS000001/complete'));
 assert.deepEqual(calls.at(-1).body.inventory_event_ids,['E000001']);
});
