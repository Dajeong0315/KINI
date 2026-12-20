/* Same-origin local API boundary. No demo fallback or external model calls. */
(() => {
  const menuPreferenceLabels = {
    mild:'순한 맛', spicy:'매운맛', less_sweet:'덜 단 맛', less_salty:'싱거운 맛',
    light:'가벼운 한 끼', hearty:'든든한 한 끼', soup:'국물 요리', less_oily:'덜 기름진 요리',
    lower_calorie:'낮은 열량', quick:'짧은 조리 시간', different:'직전 추천 제외',
  };
  function preferenceSummary(c) {
    return (c.ranking_preferences || []).map(p=>menuPreferenceLabels[p]).filter(Boolean).join(' · ');
  }
  class APIError extends Error {
    constructor(message, status = 0, details = {}) {
      super(message);
      this.status = status;
      this.code = details.code || details.ai_error_code;
      this.ingredients = details.ingredients;
    }
  }
  function createClient({
    fetchImpl = globalThis.fetch.bind(globalThis),
    lgKini = false,
  } = {}) {
    const catalogMeals = !lgKini && globalThis.KINI_DB_CONTRACT === "lg_kini_v2";
    const externalMealPath = catalogMeals ? "/api/external-meals/catalog" : "/api/external-meals";
    const state = {
      household: null,
      selected: [],
      result: null,
      picked: null,
      cooking: null,
      substitutions: null,
      mealAssistance: null,
      cookingDialogue: null,
      meal: null,
      recentMeals: { status: "idle", records: [] },
      inventory: null,
      inventoryStatus: "idle",
      inventoryRecipes: { status: "idle" },
      session: null,
      outflows: null,
      data: null,
      dataErrors: [],
      ingredientNames: {},
      receipts: [],
      history: null,
      nutritionReport: null,
      dailyNeeds: null,
      purchases: null,
      purchasesStatus: "idle",
      reportsStatus: "idle",
      reportsError: "",
      recordDetail: null,
      recommendationConversation: null,
      conversationHistory: null,
      externalDialogueConsent:false,
    };
    let seen = [];
    let token = null;
    let submittedMeal = null;
    let incoming = null;
    let outgoing = null;
    const inventoryUnitChanges = new Map();
    const visionConfirmations = new Map(), visionBusy = new Set();
    let sessionEpoch = 0, reportEpoch = 0, mealPlanEpoch = 0, preCookingEpoch = 0, owner = null, saving = false;
    let dialogueBusy = false;
    let awaitingFirstCookingTurn = false;
    let inventoryEpoch = 0, purchasesEpoch = 0;
    let loadingStorageChanges = null;
    let conversationHistoryEpoch = 0, conversationListOffset = 0;
    const validPrivateId = value => globalThis.KINI_DB_CONTRACT === 'lg_kini_v2'
      ? typeof value === 'string' && /^(?:(?:H|M|ME|SR|MS|RC|EM|CS|CM|CA|OL)[0-9]{6}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/i.test(value)
      : Number.isSafeInteger(value) && value > 0;
    const conversationUUID = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;
    const validInventoryEventId = value => globalThis.KINI_DB_CONTRACT === 'lg_kini_v2'
      ? typeof value === 'string' && (/^E[0-9]{6}$/.test(value) || conversationUUID.test(value))
      : validPrivateId(value);
    const validConversationId = (value,prefix) => typeof value==='string' &&
      (conversationUUID.test(value) || new RegExp('^'+prefix+'[0-9]{6}$').test(value));
    function conversationIdentityMatches(value,prefix,nonce,echo) {
      if (!validConversationId(value,prefix) || !conversationUUID.test(nonce)) return false;
      if (conversationUUID.test(value)) return value===nonce && (echo===undefined || echo===nonce);
      return echo===nonce; // A server short ID is trusted only with our immutable UUID nonce.
    }
    function eventKey() {
      const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16));
      bytes[6] = (bytes[6] & 15) | 64;
      bytes[8] = (bytes[8] & 63) | 128;
      const hex = Array.from(bytes, (byte) =>
        byte.toString(16).padStart(2, "0"),
      ).join("");
      return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
    }
    async function request(path, body, authenticated = path !== "/api/auth/login" && Boolean(token), method,
      { signal, binary = false, timeoutMs, background = false } = {}) {
      if (authenticated && (!token || Date.now() >= state.session.expiresAt)) {
        if (!background) clearSession();
        throw new APIError("다시 로그인해 주세요.", 401);
      }
      const c = new AbortController(),
        timer = setTimeout(() => c.abort(), timeoutMs ?? (path === '/api/recommendations' ? (globalThis.KINI_RECOMMENDATION_WAIT_MS || 70000) :
          path.includes('/pre-cooking-substitutions') || path.startsWith('/api/meal-plans/') || path.startsWith('/api/recommendation-conversations/') ? 40000 : 20000));
      const cancel = () => c.abort();
      if (signal?.aborted) cancel();
      else signal?.addEventListener("abort", cancel, { once: true });
      const multipart = typeof FormData !== "undefined" && body instanceof FormData;
      const rawAudio = typeof Blob !== "undefined" && body instanceof Blob;
      const issuedEpoch = sessionEpoch;
      try {
        const r = await fetchImpl(path, {
          method: method || (body === undefined ? "GET" : "POST"),
          headers: {
            Accept: "application/json",
            ...(authenticated ? { Authorization: `Bearer ${token}` } : {}),
            ...(rawAudio ? { "Content-Type": body.type || "application/octet-stream" } : {}),
            ...(body === undefined || multipart || rawAudio
              ? {}
              : { "Content-Type": "application/json" }),
          },
          ...(body === undefined ? {} : { body: multipart || rawAudio ? body : JSON.stringify(body) }),
          signal: c.signal,
          cache: "no-store",
        });
        let v;
        try {
          v = binary && r.ok ? await r.arrayBuffer() : await r.json();
        } catch (error) {
          if (c.signal.aborted) throw error;
          throw new APIError("서버 응답을 읽을 수 없습니다.", r.status, {code:'invalid_response'});
        }
        if (authenticated && issuedEpoch !== sessionEpoch)
          throw new APIError("가구 또는 세션이 변경되었습니다. 다시 조회해 주세요.", 409);
        if (!background && authenticated && r.status === 401) clearSession();
        if (!r.ok)
          throw new APIError(
            v.error || v.message || "서버 요청에 실패했습니다.",
            r.status,
            v,
          );
        return v;
      } catch (e) {
        if (e instanceof APIError) throw e;
        const timedOut = c.signal.aborted && !signal?.aborted;
        throw new APIError(
          timedOut
            ? "응답 시간이 초과되었습니다. 서버 상태를 확인해 주세요."
            : "로컬 서버에 연결할 수 없습니다. 다시 시도해 주세요.",
          0, { code: timedOut ? 'request_timeout' : undefined },
        );
      } finally {
        clearTimeout(timer);
        signal?.removeEventListener("abort", cancel);
      }
    }
    function unlocked() {
      if (state.cooking?.status === "active")
        throw new APIError("진행 중인 조리를 먼저 완료해 주세요.");
    }
    function invalidateReports() {
      reportEpoch++;
      state.history = state.nutritionReport = state.recordDetail = null;
      state.reportsStatus = "idle";
      state.reportsError = "";
    }
    function invalidatePurchases() {
      purchasesEpoch++;
      state.purchases = null;
      state.purchasesStatus = "idle";
    }
    function invalidate() {
      invalidateReports();
      invalidatePurchases();
      invalidateRecommendations();
    }
    function invalidateRecommendations() {
      clearPreCooking();
      state.recommendationConversation = null;
      mealPlanEpoch++;
      state.mealAssistance = null;
      state.dailyNeeds = null;
      state.result = null;
      state.picked = null;
      seen = [];
      state.meal = null;
    }
    function mealRequest(c) {
      if (!state.selected.length)
        throw new APIError("참여자를 한 명 이상 선택해 주세요.");
      return {
        household_id: state.household.id,
        participant_ids: [...state.selected],
        meal_type: c.meal_type || "dinner",
      };
    }
    async function setDialogueConsent(allowed) {
      if (typeof allowed!=='boolean') throw new APIError('대화 처리 동의를 확인해 주세요.');
      const epoch = sessionEpoch;
      const value = await request('/api/account/dialogue-consent', {granted: allowed}, true, 'PUT');
      if (epoch !== sessionEpoch) throw new APIError('가구가 변경되었습니다.', 409);
      if (typeof value.external_dialogue_consent !== 'boolean')
        throw new APIError('대화 처리 동의 상태를 확인해 주세요.');
      state.externalDialogueConsent=value.external_dialogue_consent;
      if (!allowed) state.recommendationConversation=null;
      return value;
    }
    function clearSession() {
      state.externalDialogueConsent=false;
      clearPreCooking();
      cookingReviewSubmission = cookingMealSubmission = null;
      awaitingFirstCookingTurn = false;
      state.cookingIngredientLabels = null;
      conversationHistoryEpoch++;
      conversationListOffset=0;
      state.recommendationConversation = null;
      state.conversationHistory = null;
      mealPlanEpoch++;
      state.mealAssistance = null;
      sessionEpoch++;
      reportEpoch++;
      token = null;
      state.session = null;
      state.cookingDialogue = null;
      state.cooking = null;
      state.dailyNeeds = null;
      invalidatePurchases();
      state.inventory = null;
      state.inventoryStatus = "idle";
      state.inventoryRecipes = { status: "idle" };
      state.history = state.nutritionReport = state.recordDetail = state.data = null;
      state.reportsStatus = "idle";
      state.reportsError = "";
      state.receipts = [];
      state.recentMeals = { status: "idle", records: [] };
      state.substitutions = null;
      incoming = null;
      outgoing = null;
      inventoryUnitChanges.clear();
    }
    async function login(login_name, password, household_id) {
      if (
        state.cooking?.status === "active" &&
        state.household.id !== household_id
      )
        throw new APIError(
          "진행 중인 조리를 이어가려면 같은 가구로 로그인해 주세요.",
        );
      const nextOwner = `${login_name.trim().toLowerCase()}:${household_id}`;
      const ticket = ++sessionEpoch;
      const v = await request("/api/auth/login", {
        login_name,
        password,
        ...(globalThis.KINI_DB_CONTRACT === 'lg_kini_v2' ? {} : { household_id }),
      });
      if (ticket !== sessionEpoch) throw new APIError("로그인 요청이 변경되었습니다.", 409);
      await acceptSession(v, nextOwner, ticket);
    }
    async function loginNameAvailable(login_name) {
      const value = await request('/api/auth/login-name-availability', { login_name }, false);
      if (typeof value?.available !== 'boolean')
        throw new APIError('로그인 ID를 확인하지 못했어요. 다시 시도해 주세요.');
      return value.available;
    }
    async function registerHousehold(registration) {
      const ticket = ++sessionEpoch;
      const value = await request('/api/auth/register', registration, false);
      if (ticket !== sessionEpoch) throw new APIError('회원가입 요청이 변경되었습니다.', 409);
      await acceptSession(value, `${registration.login_name.trim().toLowerCase()}:undefined`, ticket);
    }
    async function restoreSession() {
      const ticket = ++sessionEpoch;
      let session;
      try {
        const path = globalThis.KINI_DB_CONTRACT === 'lg_kini_v2'
          ? '/api/auth/session?include_household=1' : '/api/auth/session';
        session = await request(path, undefined, false);
      } catch (error) {
        if (error.status === 401) return false;
        throw error;
      }
      if (ticket !== sessionEpoch) return false;
      await acceptSession(session, "restored:" + session.household_id, ticket);
      return true;
    }
    async function logout() {
      await request("/api/auth/logout", {}, false);
      clearSession();
    }
    async function acceptSession(v, nextOwner, ticket) {
      state.session = { role: v.role, expiresAt: v.expires_at * 1000 };
      token = v.access_token;
      let household;
      try {
        household = v.household?.id === v.household_id && Array.isArray(v.household.members)
          ? v.household : await request(`/api/households/${v.household_id}`, undefined, true);
      } catch (error) {
        if (ticket === sessionEpoch) clearSession();
        throw error;
      }
      if (ticket !== sessionEpoch) return;
      if (state.household?.id !== v.household_id || owner !== nextOwner) {
        state.externalDialogueConsent=false;
        invalidate();
        state.selected = [];
        state.ingredientNames = {};
        state.cooking = null;
        state.outflows = null;
        incoming = null;
        outgoing = null;
        inventoryUnitChanges.clear();
        visionConfirmations.clear();
        visionBusy.clear();
        submittedMeal = null;
        state.receipts = [];
        state.history = state.nutritionReport = state.recordDetail = state.data = null;
        state.reportsStatus = "idle";
        reportEpoch++;
      }
      owner = nextOwner;
      state.household = household;
      state.externalDialogueConsent = Boolean(household.external_dialogue_consent);
      state.recentMeals = { status: "idle", records: [] };
      state.inventoryRecipes = { status: "idle" };
    }
    async function loadRecentMeals() {
      const session = state.session;
      const pending = { status: "loading", records: [] };
      state.recentMeals = pending;
      try {
        const history = await request("/api/meal-records?period=week&limit=3", undefined, true);
        if (state.session !== session || state.recentMeals !== pending) return;
        if (history.household_id !== state.household.id || !Array.isArray(history.records))
          throw new APIError("식사 기록을 확인할 수 없습니다.");
        state.recentMeals = { status: "ready", records: history.records };
      } catch (error) {
        if (state.session === session && state.recentMeals === pending)
          state.recentMeals = { status: "error", records: [] };
        if (error.status === 401) throw error;
      }
    }
    function mealFeedback(recordId, feedback) {
      return request(`/api/meal-records/${recordId}/feedback`, feedback, true);
    }
    async function addMember(profile) {
      unlocked();
      const member = await request(`/api/households/${state.household.id}/members`, profile, true);
      state.household.members = [...state.household.members, member];
      invalidate();
      return member;
    }
    async function saveHouseholdSettings(settings) {
      unlocked();
      const household = state.household;
      const saved = await request(`/api/households/${household.id}/settings`, settings, true, "PUT");
      if (state.household !== household) throw new APIError("가구가 변경되었습니다.", 409);
      household.name = saved.name;
      household.meal_times = saved.meal_times;
    }
    async function updateMember(memberId, profile) {
      const capture = state.cookingDialogue?.capture;
      const settingServingsInReview = globalThis.KINI_DB_CONTRACT === 'lg_kini_v2' &&
        capture?.phase === 'review' && capture.participant_ids.includes(memberId) &&
        Object.keys(profile).length === 1 && Number.isFinite(profile.habitual_servings);
      if (!settingServingsInReview) unlocked();
      const household = state.household;
      const member = await request(`/api/households/${household.id}/members/${memberId}`, profile, true, "PATCH");
      household.members = household.members.map(current => current.id === member.id ? member : current);
      if (Object.keys(profile).some(key => key !== "feature_consents")) invalidate();
      return member;
    }
    function applyStorageClass(item, storageClass) {
      item.storage_class_override = storageClass;
      // The ranking snapshot belongs to the previous class. Recommendations
      // calculate it on the server from the saved override.
      delete item.storage_priority;
    }
    async function inventory() {
      const id = ++inventoryEpoch, session = state.session;
      // A read started before a successful PUT can arrive after it.
      const changes = new Map();
      loadingStorageChanges = changes;
      state.inventoryStatus = "loading";
      try {
        const data = await request("/api/data/inventory", undefined, true);
        if (id !== inventoryEpoch || state.session !== session) return data;
        state.inventory = data;
        state.inventoryStatus = "ready";
        for (const item of data.items) {
          if (changes.has(item.id)) applyStorageClass(item, changes.get(item.id));
          if (item.ingredient_id != null) state.ingredientNames[item.ingredient_id] = item.name;
        }
        return data;
      } catch (error) {
        if (id === inventoryEpoch && state.session === session && session) state.inventoryStatus = "error";
        throw error;
      } finally {
        if (loadingStorageChanges === changes) loadingStorageChanges = null;
      }
    }
    async function loadInventoryRecipes() {
      const session = state.session;
      const pending = { status: "loading" };
      state.inventoryRecipes = pending;
      try {
        const data = await request("/api/data/inventory/recipes" +
          (globalThis.KINI_DB_CONTRACT === 'lg_kini_v2' ? '?view=summary' : ''), undefined, true);
        if (state.session !== session || state.inventoryRecipes !== pending) return;
        if (typeof data.catalog_available !== "boolean" || !Array.isArray(data.ready) || !Array.isArray(data.needs_review))
          throw new APIError("재고 기준 메뉴 응답을 확인할 수 없습니다.");
        state.inventoryRecipes = { status: "ready", data };
      } catch {
        if (state.session === session && state.inventoryRecipes === pending)
          state.inventoryRecipes = { status: "error" };
      }
    }
    async function refreshData({ statusOnly = false } = {}) {
      if (statusOnly) {
        const status = await request("/api/data/status");
        state.data = {
          ...state.data,
          datasetMode: status.dataset_mode,
          feedbackEnabled: status.meal_feedback_enabled === true,
        };
        return state.data;
      }
      const paths = ["/api/data-releases", "/api/data-quality/summary", "/api/data/status"],
        v = await Promise.allSettled(paths.map((p) => request(p)));
      state.dataErrors = v.flatMap((x, i) =>
        x.status === "rejected" ? [`${paths[i]}: ${x.reason.message}`] : [],
      );
      state.data = {
        releases: v[0].status === "fulfilled" ? v[0].value : null,
        quality: v[1].status === "fulfilled" ? v[1].value : null,
        datasetMode: v[2].status === "fulfilled" ? v[2].value.dataset_mode : null,
        feedbackEnabled: v[2].status === "fulfilled" && v[2].value.meal_feedback_enabled === true,
      };
      return state.data;
    }
    async function loadReports({ period = "week", member_id = null, offset = 0, limit = 20, start_date, end_date } = {}) {
      state.dailyNeeds = null;
      const id = ++reportEpoch;
      state.history = state.nutritionReport = state.recordDetail = null;
      state.reportsStatus = "loading";
      state.reportsError = "";
      const params = new URLSearchParams({ household_id: state.household.id, period });
      if (member_id != null) params.set("member_id", member_id);
      if (period === "custom") {
        params.set("start_date", start_date);
        params.set("end_date", end_date);
      }
      try {
        let history, report;
        if (globalThis.KINI_DB_CONTRACT === 'lg_kini_v2') {
          const bundled = await request(`/api/reports/nutrition?${params}&include_history=1&limit=${limit}&offset=${offset}&include_pending=1`, undefined, true);
          ({history, ...report} = bundled);
        } else {
          [history, report] = await Promise.all([
            request(`/api/meal-records?${params}&limit=${limit}&offset=${offset}`, undefined, true),
            request(`/api/reports/nutrition?${params}`, undefined, true),
          ]);
        }
        if (id !== reportEpoch) throw new APIError("가구 또는 조회 기간이 변경되었습니다.", 409);
        if (!history || history.household_id !== state.household.id || report.household_id !== state.household.id ||
            !Array.isArray(history.records) || !report.nutrition_totals)
          throw new APIError("식사 기록 응답을 확인해 주세요.");
        state.history = history;
        state.nutritionReport = report;
        state.reportsStatus = "ready";
        return history;
      } catch (error) {
        if (id === reportEpoch) {
          state.reportsStatus = "error";
          state.reportsError = error.message;
        }
        throw error;
      }
    }
    async function mealDetail(recordId) {
      state.recordDetail = null;
      const result = await request(`/api/meal-records/${recordId}?household_id=${state.household.id}`, undefined, true);
      if (result.household_id !== state.household.id) throw new APIError("가구가 변경되었습니다.", 409);
      state.recordDetail = result;
      return result;
    }
    function recommendationConditions(c) {
      const body = {
        ...mealRequest(c),
        cook_time_limit_minutes: c.cook_time_limit_minutes,
        purchase_allowed: !!c.purchase_allowed,
        excluded_ingredients: [...(c.excluded_ingredients || [])],
        required_ingredients: [...new Set([...(c.required_ingredients || []), ...(c.featured_ingredients || [])])],
        featured_ingredients: [...(c.featured_ingredients || [])],
        nutrition_focus: [...(c.nutrition_focus || [])],
        ...(c.cuisine ? {cuisine:c.cuisine} : {}),
        ...(c.desired_menu ? {desired_menu:c.desired_menu} : {}),
      };
      if (c.menu !== undefined) body.menu = {...c.menu};
      if (c.ingredient_rules !== undefined) {
        body.ingredient_rules = c.ingredient_rules;
        for (const key of ['required_ingredients','featured_ingredients','excluded_ingredients']) {
          if (c[key] === undefined) delete body[key];
        }
      }
      if (c.ingredient_preferences !== undefined) body.ingredient_preferences = c.ingredient_preferences;
      if (c.target_recipe_id !== undefined) body.target_recipe_id = c.target_recipe_id;
      if (c.ranking_preferences?.length) body.ranking_preferences = [...c.ranking_preferences];
      return body;
    }

    function previousMenuIds(c) {
      return c.ranking_preferences?.includes('different') ? c.excluded_catalog_recipe_ids || [] : [];
    }

    function storeRecommendation(result) {
      if (
        ![
          "recommendations_available", "no_safe_recommendation", "privacy_blocked",
          "api_error", "stale_unvalidated",
        ].includes(result?.status) || !Array.isArray(result.recommendations)
      ) throw new APIError("추천 응답 계약을 확인해 주세요.");
      if (result.status !== "recommendations_available") result.recommendations = [];
      state.result = result;
      for (const item of result.inventory_snapshot || [])
        state.ingredientNames[item.ingredient_id] = item.name;
      return result;
    }

    function isRecommendationConfirmation(command) {
      return ['네','예','응','그래','좋아','좋아요','맞아','맞아요','확인','추천해줘','그조건으로추천해줘','그렇게해줘','그대로추천해줘'].includes(command)
        || /^(?:좋아(?:요)?|응|네|그래)?(?:그|이)조건으로(?:다시)?추천해(?:줘(?:요)?|주세요)$/.test(command)
        // A conversational "아니" can correct the preceding question while
        // explicitly accepting the prepared draft. Never match a negated action.
        || /^(?:아니(?:요)?)?(?:지금)?좋아(?:요)?(?:이대로|그대로)(?:진행|추천)해(?:줘(?:요)?|주세요)$/.test(command);
    }

    function validateVoiceRecommendation(result, conditions) {
      if (!['recommendations_available','no_safe_recommendation'].includes(result?.status) ||
          !Array.isArray(result.recommendations) ||
          (result.status === 'recommendations_available' && !result.recommendations.length))
        throw new APIError(result?.message || "요청하신 조건의 추천 메뉴를 찾지 못했어요.", 0, result || {});
      const participants = new Set(Array.isArray(result.participant_ids) ? result.participant_ids : []);
      if (!validPrivateId(result.request_id) ||
          participants.size !== conditions.participant_ids.length ||
          !conditions.participant_ids.every(id => participants.has(id))) {
        throw new APIError("음성 추천 응답의 식사 대상을 확인해 주세요.");
      }
    }

    function noSafeRecommendationAnswer(result) {
      return result.allergy_review_candidates?.length
        ? '바로 조리할 수 있는 메뉴를 찾지 못했어요. 화면에서 알레르기 주의 메뉴의 대체안을 확인하거나 조건을 조정해 주세요.'
        : '변경한 조건에 맞는 메뉴를 찾지 못했어요. 화면에서 변경 조건을 확인하고 다시 조정해 주세요.';
    }

    async function recommendByVoice(transport, c, { recording, signal, state: voiceState, onTranscript, onStage }) {
      unlocked();
      const previous = state.result;
      if (!state.session || !validPrivateId(previous?.request_id))
        throw new APIError("현재 추천 메뉴를 다시 불러와 주세요.");
      const issuedEpoch = sessionEpoch;
      const isCurrent = () => !signal.aborted && issuedEpoch === sessionEpoch && state.result === previous;
      const conditions = recommendationConditions(c);
      const reply = await (transport || menuVoiceTransport)({
        recording, signal, state: voiceState, conditions, requestId: previous.request_id, apiRequest: request,
        ...(onTranscript ? { onTranscript: text => { if (isCurrent()) onTranscript(text); } } : {}),
        ...(onStage ? { onStage: stage => { if (isCurrent()) onStage(stage); } } : {}),
      });
      if (!isCurrent())
        throw new APIError("추천 화면이나 식사 대상이 변경되었습니다.");
      unlocked();
      if (!reply || typeof reply !== "object")
        throw new APIError("음성 추천 응답을 확인할 수 없어요.");

      const result = reply.recommendation;
      if (!result) return reply;
      validateVoiceRecommendation(result, conditions);
      storeRecommendation(result);
      state.picked = null;
      state.meal = null;
      seen = [];
      return { ...reply, audio: { ...reply.audio, listen: false } };
    }

    async function refineRecommendation(text, priorTurns = [], { signal, onStage, pendingConditions,
      priorAnswers=[],awaitingClarification=false,applyConfirmation=false } = {}) {
      unlocked();
      const previous = state.result, epoch = sessionEpoch;
      if (globalThis.KINI_EXTERNAL_DIALOGUE && !state.externalDialogueConsent)
        throw new APIError('대화 텍스트의 OpenAI 전달 안내를 확인하고 동의해 주세요.',403);
      if (!previous?.request_id) throw new APIError("먼저 메뉴를 추천받아 주세요.");
      if (typeof text!=='string' || !text.trim() || text.length>1000)
        throw new APIError('바꾸고 싶은 점을 입력해 주세요.');
      if (globalThis.KINI_VOICE_TEXT_STORAGE) await ensureRecommendationConversation(signal);
      if (signal?.aborted || epoch!==sessionEpoch || state.result!==previous)
        throw new APIError('추천 화면이나 가구가 변경되었습니다.',409);
      const saved=Boolean(state.recommendationConversation);
      let reply=saved ? await conversationTurn(text,{signal,onStage,action:'refine'}) :
        await request('/api/recommendations/refine', {
          request_id: previous.request_id, text, prior_turns: priorTurns,
          prior_answers:priorAnswers,awaiting_clarification:awaitingClarification,
          external_dialogue_consent:state.externalDialogueConsent,
          ...(pendingConditions ? {pending_conditions:pendingConditions} : {}),
        }, true, undefined, { signal });
      const ensureCurrent=()=>{
        if (signal?.aborted || epoch !== sessionEpoch || state.result !== previous)
          throw new APIError("추천 화면이나 식사 대상이 변경되었습니다.",409);
      };
      ensureCurrent();
      if (reply.source_request_id !== previous.request_id ||
          !['clarification_required', 'conditions_proposed'].includes(reply.status))
        throw new APIError("조건 변경 응답을 확인해 주세요.");
      if (applyConfirmation && reply.action==='confirm') {
        if (!saved) {
          if (!pendingConditions || awaitingClarification)
            throw new APIError('먼저 적용할 변경안을 확인해 주세요.',409);
          const expected=recommendationConditions(pendingConditions);
          const recommendation=await request('/api/recommendations',{
            ...expected,excluded_recipe_ids:[],excluded_catalog_recipe_ids:previousMenuIds(pendingConditions)},true,undefined,{signal});
          ensureCurrent();validateVoiceRecommendation(recommendation,expected);
          reply={...reply,recommendation,conditions:pendingConditions};
        }
        ensureCurrent();storeRecommendation(reply.recommendation);
        state.picked=null;state.meal=null;seen=[];
      }
      return reply;
    }

    async function ensureRecommendationConversation(signal) {
      if (signal?.aborted) throw new APIError('요청이 취소되었습니다.',409);
      const source=state.result, epoch=sessionEpoch, context=state.recommendationConversation;
      if (context?.source_request_id===source?.request_id && ['start_unknown','stale','ended'].includes(context.status))
        throw new APIError('대화 저장 시작 또는 처리 상태를 확인한 뒤 다시 시도해 주세요.',409);
      await startRecommendationConversation();
      if (signal?.aborted || epoch!==sessionEpoch || state.result!==source)
        throw new APIError('추천 화면이나 가구가 변경되었습니다.',409);
    }

    async function startRecommendationConversation() {
      unlocked();
      if (!globalThis.KINI_VOICE_TEXT_STORAGE || !state.result?.request_id)
        throw new APIError('대화 저장을 시작할 수 없습니다.');
      const source=state.result, epoch=sessionEpoch;
      const existing=state.recommendationConversation;
      if (existing?.source_request_id===source.request_id) {
        if (existing.status==='starting' && existing.startPromise) return existing.startPromise;
        if (existing.status==='active') return {session_id:existing.session_id,revision:existing.revision,status:'active'};
      }
      // A lost response retries the same session identity only by explicit action.
      const context=existing?.source_request_id===source.request_id && existing.status==='start_unknown' ? existing :
        {session_id:eventKey(),source_request_id:source.request_id,revision:0,proposal:null,pending:null};
      context.session_request_key ||= context.session_id;
      context.status='starting';
      state.recommendationConversation=context;
      const pending=(async()=>{
        try {
          const response=await request('/api/recommendation-conversations',{
            session_id:context.session_request_key,request_id:source.request_id,storage_notice_version:'voice-text-30d-v1'},true);
          if (state.result!==source || epoch!==sessionEpoch || state.recommendationConversation!==context)
            throw new APIError('추천 화면이나 가구가 변경되었습니다.',409);
          if (!conversationIdentityMatches(response.session_id,'CV',context.session_request_key,response.session_request_key) ||
              (response.source_request_id!==undefined && response.source_request_id!==source.request_id) ||
              response.revision!==0 || response.status!=='active')
            throw new APIError('대화 시작 응답을 확인해 주세요.');
          context.session_id=response.session_id;
          context.status='active'; return response;
        } catch(error) {
          // Never switch to an unsaved conversation after uncertain storage.
          if (state.recommendationConversation===context) context.status='start_unknown';
          throw error;
        } finally {
          context.startPromise=null;
        }
      })();
      context.startPromise=pending;
      return pending;
    }

    function validateConversationTurn(context,body,value) {
      if (value?.session_id!==context.session_id ||
          !conversationIdentityMatches(value.session_id,'CV',context.session_request_key,value.session_request_key) ||
          !conversationIdentityMatches(value.turn_id,'CT',body.turn_id,value.turn_request_key) ||
          value.revision!==body.base_revision+1)
        throw new APIError('저장된 발화 응답을 확인해 주세요.',409);
    }

    function acceptConversationTurn(context,value) {
      context.revision=value.revision;
      context.proposal=value.status==='conditions_proposed' ? value.turn_id:null;
      context.confirmationOffered=value.confirmation_offered!==false;
      context.status=['confirm','end'].includes(value.action) ? 'ended':'active';
      context.pending=null;
      return {...value,source_request_id:context.source_request_id};
    }

    async function submitConversationTurn(context,body,signal) {
      try {
        return await request(`/api/recommendation-conversations/${context.session_id}/turns`,body,true,undefined,
          {signal, timeoutMs:body.action==='confirm' ? (globalThis.KINI_RECOMMENDATION_WAIT_MS || 70000) : undefined});
      } catch(error) {
        // These responses explicitly reject this write. Network/5xx errors
        // remain pending until a status lookup establishes the outcome.
        if (state.recommendationConversation===context && context.pending===body && [400,403,404,409,410].includes(error.status)) {
          context.pending=null;
          if ([409,410].includes(error.status)) {
            context.status=error.status===410 ? 'ended':'stale';
            context.proposal=null;
          }
        }
        throw error;
      }
    }

    async function conversationTurn(text,{signal,onStage,inputMode='text',turnId=eventKey(),action}={}) {
      const context=state.recommendationConversation, source=state.result;
      if (!context || context.status!=='active' || context.source_request_id!==source?.request_id || context.pending)
        throw new APIError('이전 요청을 확인하고 있어요. 잠시만 기다려 주세요.',409);
      const command=text.replace(/[\s.!?。,，]/g,'');
      if (!action) {
        if (['그만','종료','대화종료','끝내줘'].includes(command)) action='end';
        else if (['아니','아니요','취소','적용하지마'].includes(command)) action='cancel';
        else if (context.proposal && (context.confirmationOffered!==false || /(?:추천|진행)/.test(command)) && isRecommendationConfirmation(command)) action='confirm';
        else action='refine';
      }
      if (action==='refine' && globalThis.KINI_EXTERNAL_DIALOGUE && !state.externalDialogueConsent)
        throw new APIError('대화 텍스트의 OpenAI 전달 안내를 확인하고 동의해 주세요.',403);
      if (action==='confirm' && !context.proposal)
        throw new APIError('현재 확인할 수 있는 변경안이 없어요. 조건을 먼저 알려 주세요.',400);
      const body={turn_id:turnId,base_revision:context.revision,action,text,input_mode:inputMode,
        ...(globalThis.KINI_EXTERNAL_DIALOGUE ? {external_dialogue_consent:state.externalDialogueConsent}: {}),
        ...(action==='confirm' ? {confirmed_turn_id:context.proposal}: {})};
      context.pending=body;
      return resolveConversationTurn(context,body,{signal,onStage,submit:true});
    }

    function waitForTurn(ms,signal) {
      return new Promise(resolve=>{
        const finish=()=>{ clearTimeout(timer); signal?.removeEventListener('abort',finish); resolve(); };
        const timer=setTimeout(finish,ms);
        signal?.addEventListener('abort',finish,{once:true});
      });
    }

    const uncertainResponse = error => error instanceof APIError &&
      (!error.status || error.status===408 || error.status===429 || error.status>=500 || error.code==='invalid_response');

    async function resolveConversationTurn(context,body,{signal,onStage,submit=false}={}) {
      const source=state.result,epoch=sessionEpoch;
      const check=()=>{
        if (signal?.aborted || epoch!==sessionEpoch || source!==state.result ||
            state.recommendationConversation!==context || context.pending!==body ||
            context.source_request_id!==source?.request_id)
          throw new APIError('추천 화면이나 가구가 변경되었습니다.',409);
      };
      check();
      if (context.resolving) throw new APIError('이전 요청을 확인하고 있어요.',409);
      context.resolving=true;
      const send=async()=>{
        check();
        try { return await submitConversationTurn(context,body,signal); }
        catch(error) {
          if (!uncertainResponse(error)) throw error;
          check();
          return null;
        }
      };
      try {
        let value=submit ? await send() : null;
        let missing=0, reads=0, retried=false, found=false;
        const delays=[0,1000,2000,3500];
        while (true) {
          check();
          if (value) {
            validateConversationTurn(context,body,value);
            found=true;
            if (value.action!=='confirm') return acceptConversationTurn(context,value);
            if (value.result_request_id) {
              // Keep the original turn available until its recommendation is readable.
              try {
                const completed=await loadConversationResult(value,source,epoch,signal);
                check();
                return acceptConversationTurn(context,completed);
              } catch(error) {
                if (!uncertainResponse(error) && error.status!==404) throw error;
              }
            } else if (value.execution_status==='unknown' && reads>0) {
              context.pending=null;
              context.proposal=null;
              context.status='unresolved';
              throw new APIError('이전 추천 결과를 확인하지 못했어요. 기존 메뉴를 유지했어요. 새 조건을 알려 주세요.',409,
                {code:'conversation_unknown'});
            }
          }
          if (reads===delays.length)
            throw new APIError('이전 요청이 아직 끝나지 않았어요. 잠시 후 마이크를 누르거나 조건을 입력하면 다시 확인할게요.',409);
          onStage?.('recovering');
          const delay=delays[reads++];
          if (delay) await waitForTurn(delay,signal);
          check();
          value=null;
          try {
            value=await request(`/api/recommendation-conversations/${context.session_id}/turns/${body.turn_id}`,
              undefined,true,undefined,{signal,timeoutMs:25000});
          } catch(error) {
            check();
            if (error.status===404 && !error.code && !found) {
              // A single 404 can race a commit. Never replay a stopped turn on a later mic tap.
              if (++missing>=2) {
                if (!submit || retried) {
                  context.pending=null;
                  if (!submit) return null;
                  throw new APIError('요청이 저장되지 않았어요. 조건을 다시 알려 주세요.',409);
                }
                retried=true;
                missing=0;
                onStage?.('checking_conditions');
                value=await send();
              }
            } else if (uncertainResponse(error)) {
              missing=0;
            } else {
              if ([403,404,410].includes(error.status)) {
                context.pending=null;
                context.proposal=null;
                context.status='unresolved';
              }
              throw error;
            }
          }
        }
      } finally {
        context.resolving=false;
      }
    }

    async function recoverRecommendationConversation(options={}) {
      const context=state.recommendationConversation;
      if (!context?.pending || context.source_request_id!==state.result?.request_id) return null;
      const reply=await resolveConversationTurn(context,context.pending,options);
      if (reply?.recommendation) {
        storeRecommendation(reply.recommendation);
        state.picked=null;state.meal=null;seen=[];
      }
      return reply;
    }

    async function confirmRecommendationConversation({signal,onStage}={}) {
      const reply=await conversationTurn('확인',{action:'confirm',signal,onStage});
      storeRecommendation(reply.recommendation);
      state.picked=null;state.meal=null;seen=[];
      return reply;
    }

    async function loadConversationResult(reply,previous,epoch,signal) {
      if (!validPrivateId(reply.result_request_id)) throw new APIError('추천 결과를 확인하지 못했어요.',409);
      const result=(reply.execution_status==='succeeded' && reply.recommendation) ||
        await request(`/api/recommendations/${reply.result_request_id}`,undefined,true,undefined,{signal,timeoutMs:25000});
      if (state.result!==previous || epoch!==sessionEpoch || signal?.aborted)
        throw new APIError('추천 화면이나 가구가 변경되었습니다.',409);
      if (!['recommendations_available','no_safe_recommendation'].includes(result.status) ||
          !Array.isArray(result.recommendations) ||
          (result.status === 'recommendations_available' && !result.recommendations.length))
        throw new APIError('조건을 충족한 추천이 없습니다. 기존 메뉴와 마지막 변경안을 유지합니다.',409);
      if (result.request_id!==reply.result_request_id || !Array.isArray(result.participant_ids) ||
          result.participant_ids.length!==state.selected.length || !state.selected.every(id=>result.participant_ids.includes(id)))
        throw new APIError('저장된 추천의 식사 대상을 확인해 주세요.',409);
      return {...reply,recommendation:result};
    }

    async function transcribeVoice(source, {recording, signal, onStage, onTranscript}, limit, ensureCurrent) {
      if (!recording || !recording.size || recording.size > 2*1024*1024)
        throw new APIError("2MB 이하의 음성을 다시 입력해 주세요.", 413);
      ensureCurrent();
      onStage?.('transcribing');
      const query = source === null ? 'scope=inventory' : 'request_id=' + encodeURIComponent(source);
      const result = await request('/api/recommendations/transcribe?' + query,
        recording, true, undefined, {signal});
      ensureCurrent();
      const text = result?.transcript;
      if ((source === null ? result?.scope !== 'inventory' : result?.source_request_id !== source) ||
          typeof text !== 'string' || !text.trim() || text.length > limit)
        throw new APIError("인식한 음성 요청을 확인해 주세요.");
      const transcript = text.trim();
      onTranscript?.(transcript);
      ensureCurrent();
      return transcript;
    }

    // Return the answer now. The player requests one audio chunk at a time,
    // so stopping playback never re-runs a condition change or a cooking action.
    function withSpeech(result, source, signal, text = result.answer, maxLength = 6000000) {
      if (!text) return result;
      const epoch = sessionEpoch;
      return {...result, speechTexts: text.match(/[\s\S]{1,450}/g), async synthesize(chunk) {
        if (signal.aborted || sessionEpoch !== epoch) throw new DOMException('Cancelled', 'AbortError');
        const body = source === null ? {scope:'inventory',text:chunk} : {request_id:source,text:chunk};
        const voice = await request('/api/recommendations/speech', body, true, undefined, {signal});
        if (signal.aborted || sessionEpoch !== epoch) throw new DOMException('Cancelled', 'AbortError');
        const audio = voice?.audio_base64;
        if ((source === null ? voice?.scope !== 'inventory' : voice?.source_request_id !== source) || voice.mime_type !== 'audio/wav' ||
            typeof audio !== 'string' || !audio.length || audio.length > maxLength)
          throw new APIError('음성 안내 형식을 확인해 주세요.');
        return Uint8Array.from(atob(audio), c=>c.charCodeAt(0)).buffer;
      }};
    }

    async function inventoryVoiceAnswer(text, signal, voiceState = null) {
      const epoch = sessionEpoch, household = state.household?.id;
      const result = await request('/api/inventory/questions', {question:text}, true, undefined, {signal});
      if (signal.aborted || epoch !== sessionEpoch || household !== state.household?.id)
        throw new APIError('재고 조회 중 가구가 변경됐어요.', 409);
      if (result?.household_id !== household || typeof result.answer !== 'string' || !result.answer.trim())
        throw new APIError('재고 조회 응답을 확인해 주세요.');
      return withSpeech({answer:result.answer,state:voiceState,inventoryQuery:true,audio:{local_text:true,listen:false}},
        null, signal);
    }

    async function inventoryByVoice(packet) {
      unlocked();
      const epoch = sessionEpoch;
      const text = await transcribeVoice(null, packet, 500, () => {
        if (packet.signal.aborted || epoch !== sessionEpoch || !state.session)
          throw new APIError('재고 조회 중 가구가 변경됐어요.', 409);
      });
      packet.onStage?.('thinking');
      return inventoryVoiceAnswer(text, packet.signal);
    }

    async function menuVoiceTransport(packet) {
      const {signal, state:voiceState, conditions, requestId, onStage} = packet;
      const turnId=eventKey(); // Created before STT; never use an audio hash as identity.
      const previous = state.result, epoch = sessionEpoch;
      const ensureCurrent = () => {
        if (signal.aborted || epoch !== sessionEpoch || state.result !== previous)
          throw new APIError("추천 화면이나 식사 대상이 변경되었습니다.", 409);
      };
      const text = await transcribeVoice(requestId, packet, 1000, ensureCurrent);
      const command = text.replace(/[\s.!?。,，]/g, '');
      const context = voiceState?.source_request_id === requestId ? voiceState :
        { source_request_id: requestId, mode: 'active', prior_turns: [], pending_conditions: null };
      if (globalThis.KINI_DB_CONTRACT === 'lg_kini_v2' &&
          /남아(?:있|요|있나)|남았|몇개|얼마나남|보관일|보관기간|소비기한|유통기한|재고목록|재고현황|냉장고에.*(?:있|없)|(?:재료|식재료).*(?:뭐있|뭐가있)|있어[요]?$|있나요$/.test(command) &&
          !/추천|바꿔|변경|만들|빼줘|추가|넣어|사용해|들어있|포함/.test(command)) {
        onStage?.('thinking');
        return inventoryVoiceAnswer(text, signal, context);
      }
      const reply = (answer, next = context, refinement, extra = {}) => {
        const {speechText=answer,...payload}=extra;
        const result = {answer,state:next,refinement,...payload,audio:{listen:next.mode!=='ended',local_text:true}};
        return withSpeech(result, requestId, signal, speechText, 4000000);
      };
      if (globalThis.KINI_VOICE_TEXT_STORAGE) {
        ensureCurrent();
        if (globalThis.KINI_EXTERNAL_DIALOGUE && !state.externalDialogueConsent)
          throw new APIError('대화 텍스트의 OpenAI 전달 안내를 확인하고 동의해 주세요.',403);
        await ensureRecommendationConversation(signal);
        ensureCurrent();
      }
      if (state.recommendationConversation) {
        onStage?.('checking_conditions');
        let saved;
        try {
          saved=await conversationTurn(text,{signal,onStage,inputMode:'voice',turnId});
        } catch(error) {
          if (error.code!=='conversation_unknown') throw error;
          return reply(error.message,{mode:'active'}, {action:'cancel',question:error.message,conditions:null});
        }
        ensureCurrent();
        if (saved.action==='confirm') {
          return reply(saved.recommendation.status === 'no_safe_recommendation'
            ? noSafeRecommendationAnswer(saved.recommendation)
            : '변경한 조건으로 메뉴를 다시 추천했어요.',{mode:'ended'},undefined,
            {recommendation:saved.recommendation,conditions:saved.conditions});
        }
        const next={...context,mode:saved.action==='end' ? 'ended':'active',
          pending_conditions:saved.conditions,awaiting_clarification:saved.status==='clarification_required'};
        return reply(saved.answer,next,saved);
      }
      if (['그만','종료','대화종료','끝내줘'].includes(command))
        return reply('음성 조건 조정을 마쳤어요.', {mode:'ended'});
      if (/^(?:아니(?:요)?)?(?:아직)?(?:다시)?추천(?:하지마(?:요)?|하지말아줘(?:요)?|하지말아주세요)$/.test(command)) {
        const answer='알겠어요. 지금은 다시 추천하지 않고 기존 메뉴와 변경안을 유지할게요.';
        return reply(answer,{...context,confirmation_offered:false,
          prior_turns:[...(context.prior_turns||[]),text].slice(-4),
          prior_answers:[...(context.prior_answers||[]),answer].slice(-4)},
          {status:context.pending_conditions ? 'conditions_proposed':'clarification_required',
          conditions:context.pending_conditions || conditions,changed_fields:[],question:answer});
      }
      if (context.pending_conditions && ['아니','아니요','취소','적용하지마'].includes(command))
        return reply('변경안을 취소했어요. 어떤 조건을 바꿀까요?', {...context,pending_conditions:null,prior_turns:[],prior_answers:[],confirmation_offered:false},
          {status:'clarification_required',question:'어떤 조건을 바꿀까요?',conditions,changed_fields:[]});
      const confirmed=isRecommendationConfirmation(command);
      const applyProposal=async()=>{
        if (!context.pending_conditions || context.awaiting_clarification===true)
          throw new APIError('먼저 적용할 변경안을 확인해 주세요.',409);
        // Do not replace the visible result until the whole request succeeds.
        // Confirmation is a new recommendation, never an automatic retry.
        const nextConditions = context.pending_conditions;
        onStage?.('checking_conditions');
        const recommendation = await request('/api/recommendations', {
          ...recommendationConditions(nextConditions), excluded_recipe_ids:[], excluded_catalog_recipe_ids:previousMenuIds(nextConditions),
        }, true, undefined, {signal});
        ensureCurrent();
        validateVoiceRecommendation(recommendation, conditions);
        return reply(recommendation.status === 'no_safe_recommendation'
          ? noSafeRecommendationAnswer(recommendation)
          : '변경한 조건으로 메뉴를 다시 추천했어요.',{mode:'ended'},undefined,{recommendation,conditions:nextConditions});
      };
      if (context.pending_conditions && context.awaiting_clarification!==true && (context.confirmation_offered!==false || /(?:추천|진행)/.test(command)) && confirmed) return applyProposal();
      const turns = Array.isArray(context.prior_turns) ? context.prior_turns.slice(-4) : [];
      onStage?.('checking_conditions');
      const answers=Array.isArray(context.prior_answers) ? context.prior_answers.slice(-4) : [];
      const refinement = await refineRecommendation(text, turns, {signal,pendingConditions:context.pending_conditions,
        priorAnswers:answers,awaitingClarification:context.awaiting_clarification===true});
      ensureCurrent();
      if (refinement.action==='confirm') return applyProposal();
      if (refinement.action==='cancel') return reply(refinement.question,{...context,prior_turns:[],prior_answers:[],pending_conditions:null,awaiting_clarification:false},refinement);
      if (refinement.action==='end') return reply(refinement.message,{mode:'ended'},refinement);
      if (['hold','explain'].includes(refinement.action)) {
        const next={...context,confirmation_offered:refinement.action==='explain',
          prior_turns:[...turns,text].slice(-4),prior_answers:[...answers,refinement.message.slice(0,500)].slice(-4)};
        return reply(refinement.message,next,refinement);
      }
      const next = {...context,confirmation_offered:refinement.status==='conditions_proposed',prior_turns:[...turns,text].slice(-4),
        awaiting_clarification:refinement.status==='clarification_required',
        pending_conditions:refinement.status==='conditions_proposed' ? refinement.conditions : context.pending_conditions};
      const withAnswer=answer=>{next.prior_answers=[...answers,answer.slice(0,500)].slice(-4);return next;};
      if (refinement.status==='clarification_required') return reply(refinement.question,withAnswer(refinement.question),refinement);
      if (!next.pending_conditions) return reply(refinement.question, next, refinement);
      const c = next.pending_conditions;
      const focus = {higher_protein:'단백질 늘리기',higher_fiber:'식이섬유 늘리기',lower_sodium:'나트륨 줄이기',lower_carbohydrate:'탄수화물 줄이기'};
      const details = [c.cook_time_limit_minutes ? `${c.cook_time_limit_minutes}분 이내` : '시간 제한 없음',
        c.cuisine ? `${{korean:'한식',western:'양식',chinese:'중식',japanese:'일식',other:'기타'}[c.cuisine]} 위주` : '',
        c.purchase_allowed ? '부족한 재료 구매 허용' : '보유 재료 사용',
        c.desired_menu || '',
        c.ranking_preferences?.length ? preferenceSummary(c)+' 우선' : '',
        c.required_ingredients?.length ? `${c.required_ingredients.join(', ')} 필수 포함` : '',
        c.featured_ingredients?.length ? `${c.featured_ingredients.join(', ')} 중심 요리` : '',
        c.excluded_ingredients?.length ? `${c.excluded_ingredients.join(', ')} 제외` : '',
        ...(c.nutrition_focus || []).map(key => focus[key])].filter(Boolean);
      const answer=`${details.join(', ')}로 이해했어요. 수정한 조건으로 다시 추천해드릴까요?`;
      return reply(answer, withAnswer(answer), refinement,
        refinement.changed_fields?.length===1 && refinement.changed_fields[0]==='cook_time_limit_minutes'
          ? {speechText:`조리 시간은 ${c.cook_time_limit_minutes}분 이내예요. 이 조건으로 다시 추천할까요?`} : {});
    }

    async function recommend(c, more = false, { recipeExternalId, resultLimit } = {}) {
      clearPreCooking();
      unlocked();
      const prior =
        state.result?.recommendations?.map((r) => r.catalog_recipe_id ? `catalog:${r.catalog_recipe_id}` : r.recipe_id) || [];
      state.result = null;
      state.picked = null;
      state.meal = null;
      seen = more ? [...new Set([...seen, ...prior])] : [];
      try {
        const v = await request(
          "/api/recommendations",
          {
            ...recommendationConditions(c),
            excluded_recipe_ids: seen.filter(Number.isInteger),
            excluded_catalog_recipe_ids: more ? seen.filter(v => typeof v === "string" && v.startsWith("catalog:")).map(v => v.slice(8)) : previousMenuIds(c),
            ...(recipeExternalId ? { inventory_recipe_external_id: recipeExternalId } : {}),
            ...(resultLimit === undefined ? {} : { result_limit: resultLimit }),
          },
          true,
        );
        return storeRecommendation(v);
      } catch (e) {
        state.result = {
          status: "api_error",
          ai_error_code: e.code,
          message: e.message,
          recommendations: [],
          warnings: [],
          requires_confirmation: true,
        };
        throw e;
      }
    }
    async function startCooking(recipeId, confirmed, c, confirmationOrWeights = null) {
      const preparation = confirmationOrWeights?.preparation;
      if (preparation && (globalThis.KINI_DB_CONTRACT !== 'lg_kini_v2' ||
          Object.keys(confirmationOrWeights).length !== 1 || preparation.confirmed !== true))
        throw new APIError('재료와 분량을 다시 확인해 주세요.');
      // Preserve the existing missing-weight object and the new opaque token.
      const familySelection = confirmationOrWeights?.confirmation_token &&
        Array.isArray(confirmationOrWeights?.original_member_ids) ? confirmationOrWeights : null;
      const confirmationToken=typeof confirmationOrWeights==='string' ? confirmationOrWeights : familySelection?.confirmation_token;
      if(confirmationOrWeights!=null && !confirmationToken &&
          (typeof confirmationOrWeights!=='object' || Array.isArray(confirmationOrWeights)))
        throw new APIError('조리 확인 정보 또는 입력 중량을 확인해 주세요.');
      const missingWeights=confirmationOrWeights && typeof confirmationOrWeights==='object' && !familySelection ? confirmationOrWeights : {};
      unlocked();
      if (!confirmed) throw new APIError("재료와 데이터 상태를 확인해 주세요.");
      const choices=[...(state.result?.recommendations || []),...(state.result?.allergy_review_candidates || [])];
      if (
        !["recommendations_available","no_safe_recommendation"].includes(state.result?.status) ||
        !choices.some((r) => r.recipe_id === recipeId)
      )
        throw new APIError("현재 추천 메뉴를 다시 선택해 주세요.");
      const selected = choices.find(r => r.recipe_id === recipeId);
      if (selected.can_start_cooking === false && !confirmationToken)
        throw new APIError("알레르기 충돌 재료가 있어요. 재료를 대체하거나 다른 메뉴를 선택해 주세요.");
      // The original-plan POST validates the selected recipe and its snapshot under lock.
      const scope = preparation ? preCookingScope(recipeId) : null;
      if (!preparation) {
        const current = await request(`/api/recommendations/${state.result.request_id}`, undefined, true);
        if (current.status !== "recommendations_available" &&
            !(confirmationToken && current.status === "no_safe_recommendation" &&
              current.allergy_review_candidates?.some(r => r.recipe_id === recipeId))) {
          state.result = { ...current, recommendations: [] };
          state.picked = null;
          throw new APIError("추천 정보가 변경되었습니다. 다시 추천해 주세요.");
        }
      }
      if (!state.meal && globalThis.KINI_DB_CONTRACT !== 'lg_kini_v2')
        state.meal = await request("/api/meal-sessions", mealRequest(c), true);
      const session = await request(
        "/api/cooking-sessions",
        {
          ...(globalThis.KINI_DB_CONTRACT === 'lg_kini_v2' ? {confirmed:true} : {meal_session_id: state.meal.session_id}),
          recommendation_request_id: state.result.request_id,
          recipe_id: recipeId,
          ...(preparation ? {preparation} : confirmationToken ? {confirmation_token:confirmationToken,
            ...(familySelection ? {original_member_ids:familySelection.original_member_ids} : {})} :
            Object.keys(missingWeights).length ? {missing_weights_g:missingWeights} :
            state.preCooking?.recipeId===recipeId && state.preCooking.preparationToken ? {preparation_token:state.preCooking.preparationToken} : {}),
        },
        true,
      );
      scope?.check();
      const {initial_dialogue: initialDialogue, ...cooking} = session;
      state.cooking = cooking;
      clearPreCooking();
      state.picked = recipeId;
      state.cookingDialogue = initialDialogue?.cooking_session_id === cooking.id &&
        initialDialogue?.capture?.phase === 'cooking' && cooking.status === 'active' && !cooking.cooking_review
        ? initialDialogue : null;
      awaitingFirstCookingTurn = Boolean(state.cookingDialogue);
      state.cookingIngredientLabels = null;
      state.outflows = null;
      submittedMeal = null;
      state.substitutions = null;
      return state.cooking;
    }
    function clearPreCooking(keepPreparation = false) {
      const previous=state.preCooking;
      preCookingEpoch++;
      state.preCooking=keepPreparation && previous ? {recipeId:previous.recipeId,preparationToken:previous.preparationToken,
        preparationConfirmation:previous.preparationConfirmation, nutritionPerServing:previous.nutritionPerServing} : null;
    }
    function preCookingScope(recipeId) {
      if (!state.result?.request_id || state.picked !== recipeId)
        throw new APIError('선택 메뉴를 다시 확인해 주세요.',409);
      const signature = JSON.stringify([sessionEpoch,mealPlanEpoch,preCookingEpoch,state.result.request_id,state.selected,recipeId]);
      return {requestId:state.result.request_id,check() {
        if (signature !== JSON.stringify([sessionEpoch,mealPlanEpoch,preCookingEpoch,state.result?.request_id,state.selected,state.picked]))
          throw new APIError('가족 또는 메뉴가 바뀌었습니다. 다시 조회해 주세요.',409);
      }};
    }
    async function preCookingCandidates(recipeId, sourceId, {foodChoices={},resume=null}={}) {
      unlocked();
      preCookingEpoch++;
      const scope=preCookingScope(recipeId), path=`/api/recommendations/${scope.requestId}/pre-cooking-substitutions`;
      let stage='cache',workToken;
      // Up to three leads; each evidence/inspection/assessment is bounded by
      // the existing server deadline. Advancing stages never retries a provider.
      for (let turn=0;turn<16;turn++) {
        const result=await request(path,{recipe_id:recipeId,source_ingredient_id:sourceId,stage,food_choices:foodChoices,
          ...(state.preCooking?.recipeId===recipeId && state.preCooking.preparationToken ? {preparation_token:state.preCooking.preparationToken}: {}),
          ...(workToken ? {work_token:workToken}: {})},true);
        scope.check();
        if (result.status==='substitution_unavailable') throw new APIError(result.message,503,{code:result.reason_code});
        if (!['research_required','substitutions_available','no_verified_substitution','food_identity_required'].includes(result.status) || !Array.isArray(result.candidates))
          throw new APIError('대체 재료 응답을 확인해 주세요.');
        if (result.status!=='research_required') {
          state.preCooking={...state.preCooking,recipeId,sourceId,result,preview:null};
          return result;
        }
        stage=result.next_stage; workToken=result.work_token;
      }
      throw new APIError('대체 근거 확인 범위를 초과했습니다. 다시 조회해 주세요.');
    }
    async function preCookingPreview(recipeId, selectionToken, alternativePreparationToken = null, foodChoices={}) {
      const scope=preCookingScope(recipeId);
      let stage='inspect',result;
      for(let turn=0;turn<16;turn++) {
        result=await request(`/api/recommendations/${scope.requestId}/pre-cooking-substitutions/preview`,
        {recipe_id:recipeId,selection_token:selectionToken,food_choices:foodChoices,stage,
          ...(state.preCooking?.recipeId===recipeId && state.preCooking.preparationToken ? {preparation_token:state.preCooking.preparationToken}: {}),
          ...(alternativePreparationToken ? {alternative_preparation_token:alternativePreparationToken}: {})},true);
        scope.check();
        if(!['recipe_inspection_pending','recipe_inspection_ready'].includes(result.status))break;
        stage=result.next_stage;
      }
      scope.check();
      if (['preparation_required','food_identity_required'].includes(result.status)) return result;
      if (result.status!=='substitution_preview' || !Array.isArray(result.ingredients) || !Array.isArray(result.steps) || !result.confirmation_token)
        throw new APIError('변경 재료와 조리법을 다시 확인해 주세요.');
      state.preCooking={...state.preCooking,recipeId,preview:result};
      return result;
    }
    async function recipePreparation(recipeId, body = {}, {signal} = {}) {
      const scope=preCookingScope(recipeId);
      const target = body.target || 'source';
      const result=await request(`/api/recommendations/${scope.requestId}/preparation`,{
        recipe_id:recipeId,...body,
        ...(target === 'alternative' && state.preCooking?.recipeId===recipeId && state.preCooking.preparationToken
          ? {preparation_token:state.preCooking.preparationToken}: {})},true,undefined,
        {signal, timeoutMs:target === 'source' && body.action === 'inspect' ? 15000 :
          globalThis.KINI_RECOMMENDATION_WAIT_MS ? 70000 : 40000}).catch(error => {
        if (error.code === 'deadline_exceeded' || error.code === 'request_timeout')
          throw new APIError('재료·인분 확인 시간이 초과됐어요. 다시 시도해 주세요.', error.status, {code: error.code});
        throw error;
      });
      scope.check();
      if (body.action === 'confirm' && result.status === 'preparation_confirmed' && target === 'source') {
        const confirmation = body.confirmation;
        const lines = confirmation.lines?.map(line => ({
          ...line, foodName: result.recipe?.ingredients?.[line.line_index]?.nutrition_reference?.name,
        }));
        state.preCooking = {recipeId, preparationToken: result.preparation_token,
          preparationConfirmation: {...confirmation, lines}, nutritionPerServing: result.nutrition_per_serving,
          preview: null};
      }
      return result;
    }
    async function changeIngredient(ingredient, quantity) {
      if (state.cooking?.status !== "active")
        throw new APIError("진행 중인 조리가 없습니다.");
      if (state.outflows?.started)
        throw new APIError(
          "출고를 시작한 뒤에는 조리 재료를 변경할 수 없습니다.",
        );
      const n = Number(quantity);
      if (
        String(quantity).trim() === "" ||
        !Number.isFinite(n) ||
        n < 0 ||
        n > 10000
      )
        throw new APIError("0~10000g으로 입력해 주세요.");
      state.cooking = await request(
        `/api/cooking-sessions/${state.cooking.id}/ingredients`,
        { ingredient, quantity_g: n },
        true,
      );
      state.outflows = null;
      state.substitutions = null;
      state.mealAssistance = null;
      mealPlanEpoch++;
      state.cookingDialogue = null;
      return state.cooking;
    }
    function familyMealBody(reference) {
      if (!state.household || !state.selected.length)
        throw new APIError("함께 먹을 가족을 먼저 선택해 주세요.");
      return {household_id:state.household.id, participant_ids:[...state.selected], ...reference};
    }
    async function familyAdjustments(reference) {
      const body = familyMealBody(reference), key = JSON.stringify(reference);
      const ticket=mealPlanEpoch, draft=state.cooking;
      state.mealAssistance = {key,...(state.mealAssistance?.key===key ? state.mealAssistance : {}),family:null};
      const result = await request('/api/meal-plans/adjustments', body, true);
      if (ticket!==mealPlanEpoch || (reference.cooking_session_id && state.cooking!==draft))
        throw new APIError('가족 또는 조리안이 변경됐습니다. 다시 조회해 주세요.',409);
      if (!['adjustments_proposed','meal_combination_unverified'].includes(result.status) || !Array.isArray(result.adjustments))
        throw new APIError('가족별 조정 응답 형식을 확인해 주세요.');
      state.mealAssistance = {key, ...(state.mealAssistance?.key === key ? state.mealAssistance : {}), family:result};
      return result;
    }
    async function discoverMealSubstitutions(reference, goal='compare', sourceIngredientId=null) {
      const body = {...familyMealBody(reference), goal, source_ingredient_id:sourceIngredientId};
      const key = JSON.stringify(reference);
      const ticket=mealPlanEpoch, draft=state.cooking;
      state.mealAssistance = {key,...(state.mealAssistance?.key===key ? state.mealAssistance : {}),discovery:null};
      const planned=await request('/api/meal-plans/substitutions',{...body,stage:'plan'},true);
      if (ticket!==mealPlanEpoch || (reference.cooking_session_id && state.cooking!==draft))
        throw new APIError('가족 또는 조리안이 변경됐습니다. 다시 조회해 주세요.',409);
      if (['meal_combination_unverified','no_evidence_candidates'].includes(planned.status) && Array.isArray(planned.candidates) && !planned.candidates.length) {
        state.mealAssistance={key,...state.mealAssistance,discovery:planned};
        return planned;
      }
      if (!['search_plan_ready','evidence_ready'].includes(planned.status)) throw new APIError('대체할 재료를 확인하지 못했습니다. 다시 조회해 주세요.');
      let result = planned.status==='evidence_ready' ? planned
        : await request('/api/meal-plans/substitutions', {...body,stage:'evidence'}, true);
      if (result.status==='evidence_ready') {
        if (!Array.isArray(result.sources)) throw new APIError('검색 근거 응답 형식을 확인해 주세요.');
        const candidates=[], sources=new Map(), seen=new Set();
        const count=Math.min(result.sources.length,3);
        const prepared=result.inspection_ready_sources ?? [];
        if (!Array.isArray(prepared) || prepared.some(i=>!Number.isInteger(i)||i<0||i>=count) || new Set(prepared).size!==prepared.length)
          throw new APIError('전송 검사 상태를 확인하지 못했습니다. 다시 조회해 주세요.');
        for (let source_index=0;source_index<count;source_index++) {
          if (ticket!==mealPlanEpoch || (reference.cooking_session_id && state.cooking!==draft))
            throw new APIError('가족 또는 조리안이 변경됐습니다. 다시 조회해 주세요.',409);
          if (!prepared.includes(source_index)) {
            const ready=await request('/api/meal-plans/substitutions', {...body,stage:'prepare',source_index}, true);
            if (ready.status==='no_evidence_candidates') continue;
            if (ready.status!=='proposal_ready') throw new APIError('공개 근거 검사를 완료하지 못했습니다. 다시 조회해 주세요.');
          }
          let part=await request('/api/meal-plans/substitutions', {...body,stage:'propose',source_index}, true);
          if (part.status==='combination_verification_required') {
            if (!Number.isInteger(part.pending_candidate_count) || part.pending_candidate_count<1 || part.pending_candidate_count>3
                || !Array.isArray(part.candidates) || !Array.isArray(part.sources))
              throw new APIError('조합 확인 응답 형식을 확인해 주세요.');
            const collected=[...part.candidates], verifiedSources=[...part.sources];
            for (let candidate_index=0;candidate_index<part.pending_candidate_count;candidate_index++) {
              if (ticket!==mealPlanEpoch || (reference.cooking_session_id && state.cooking!==draft))
                throw new APIError('가족 또는 조리안이 변경됐습니다. 다시 조회해 주세요.',409);
              const verified=await request('/api/meal-plans/substitutions',{...body,stage:'verify',source_index,candidate_index},true);
              if (!['substitution_proposals','no_evidence_candidates'].includes(verified.status)
                  || !Array.isArray(verified.candidates) || !Array.isArray(verified.sources))
                throw new APIError('외부 레시피의 조합 사용 근거를 확인하지 못했습니다.');
              collected.push(...verified.candidates); verifiedSources.push(...verified.sources);
            }
            part={status:collected.length ? 'substitution_proposals':'no_evidence_candidates',candidates:collected,sources:verifiedSources};
          }
          if (!['substitution_proposals','no_evidence_candidates'].includes(part.status)
              || !Array.isArray(part.candidates) || !Array.isArray(part.sources))
            throw new APIError('검색 근거 분석을 완료하지 못했습니다. 다시 조회해 주세요.');
          for (const source of part.sources || []) sources.set(source.url,source);
          for (const candidate of part.candidates || []) {
            const identity=JSON.stringify([candidate.source_term,candidate.target_term]);
            if (!seen.has(identity)) {seen.add(identity);candidates.push({...candidate,proposal_code:`proposal_${candidates.length+1}`});}
          }
          // Each admitted candidate already has repeated recipe support. Avoid
          // analyzing more source documents just to reproduce the same option.
          if (candidates.length) break;
        }
        result={status:candidates.length ? 'substitution_proposals' : 'no_evidence_candidates',
          candidates,sources:[...sources.values()],message:candidates.length
            ? '검색 근거에서 찾은 대체 제안입니다. 정확한 식품·성분·분량을 확인해 주세요.'
            : '확인 가능한 대체 제안을 찾지 못했습니다. 기존 메뉴는 유지됩니다.'};
      }
      if (ticket!==mealPlanEpoch || (reference.cooking_session_id && state.cooking!==draft))
        throw new APIError('가족 또는 조리안이 변경됐습니다. 다시 조회해 주세요.',409);
      if (!['evidence_ready','substitution_proposals','no_evidence_candidates'].includes(result.status)
          || !Array.isArray(result.candidates) || !Array.isArray(result.sources))
        throw new APIError('검색형 대체 응답 형식을 확인해 주세요.');
      state.mealAssistance = {key, ...(state.mealAssistance?.key === key ? state.mealAssistance : {}), discovery:result};
      return result;
    }
    async function previewMealSubstitution(reference, proposalToken, selection={}) {
      const ticket=mealPlanEpoch,draft=state.cooking;
      const result=await request('/api/meal-plans/substitutions/preview',{
        ...familyMealBody(reference),proposal_token:proposalToken,...selection},true);
      if (ticket!==mealPlanEpoch || (reference.cooking_session_id && state.cooking!==draft))
        throw new APIError('가족 또는 조리안이 변경됐습니다. 다시 조회해 주세요.',409);
      if (!['food_selection_required','substitution_preview'].includes(result.status))
        throw new APIError('대체 영양 계산 응답을 확인해 주세요.');
      return result;
    }
    async function substitutions(sourceId, goal) {
      if (state.cooking?.status !== "active" || state.outflows?.started)
        throw new APIError("출고 전 진행 중인 조리에서 대체 재료를 선택해 주세요.");
      state.substitutions = null;
      const draft = state.cooking, cookingId = draft.id;
      const v = await request(`/api/cooking-sessions/${cookingId}/substitutions`,
        { source_ingredient_id: globalThis.KINI_DB_CONTRACT === 'lg_kini_v2' ? sourceId : Number(sourceId), goal }, true);
      if (state.cooking !== draft) throw new APIError("조리안이 변경됐습니다. 다시 조회해 주세요.");
      state.substitutions = v;
      return v;
    }
    async function applySubstitution(targetId) {
      const choices = state.substitutions;
      if (!choices?.candidates.some(c => c.ingredient_id === targetId) || state.outflows?.started)
        throw new APIError("대체 재료를 다시 조회해 주세요.");
      const v = await request(`/api/cooking-sessions/${state.cooking.id}/substitutions/apply`, {
        source_ingredient_id: choices.source_ingredient_id, target_ingredient_id: targetId,
        goal: choices.goal, snapshot: choices.snapshot, confirmed: true,
      }, true);
      for (const candidate of choices.candidates) state.ingredientNames[candidate.ingredient_id] = candidate.name;
      state.cooking = v;
      state.substitutions = null;
      state.mealAssistance = null;
      state.outflows = null;
      return v;
    }
    async function substitutionEvidence(targetId) {
      const choices = state.substitutions;
      if (!choices?.candidates.some(c => c.ingredient_id === targetId))
        throw new APIError("대체 재료를 다시 조회해 주세요.");
      const result = await request(`/api/cooking-sessions/${state.cooking.id}/substitutions/evidence`, {
        source_ingredient_id: choices.source_ingredient_id, target_ingredient_id: targetId,
        goal: choices.goal,
      }, true);
      if (state.substitutions === choices)
        choices.candidates.find(c => c.ingredient_id === targetId).search_evidence = result;
      return result;
    }
    async function prepareOutflows() {
      if (state.outflows?.started) return;
      state.outflows = null;
      const draft = await request(
        `/api/cooking-sessions/${state.cooking.id}`,
        undefined,
        true,
      );
      if (draft.status !== "active")
        throw new APIError("진행 중인 조리가 없습니다.");
      state.cooking = draft;
      await inventory();
      const entries = [];
      for (const ingredient of draft.ingredients) {
        const name =
          state.ingredientNames[ingredient.ingredient_id] ||
          `재료 ${ingredient.ingredient_id}`;
        const lots = state.inventory.items.filter(
          (item) =>
            item.ingredient_id === ingredient.ingredient_id &&
            item.quantity_g > 0,
        );
        lots.sort(
          (a, b) =>
            (a.received_at || "9999").localeCompare(b.received_at || "9999") ||
            String(a.id).localeCompare(String(b.id)),
        );
        let remaining = ingredient.quantity_g;
        if (!Number.isFinite(remaining) || remaining < 0)
          throw new APIError(`${name}의 실제 사용 중량을 먼저 확인해 주세요.`,409);
        if (remaining === 0) continue;
        for (const lot of lots) {
          const quantity = Math.min(remaining, lot.quantity_g);
          entries.push({
            clientId: eventKey(),
            name,
            receivedAt: lot.received_at,
            eventId: null,
            applied: false,
            body: {
              ingredient_id: ingredient.ingredient_id,
              inventory_item_id: lot.id,
              quantity_g: quantity,
              ...(globalThis.KINI_DB_CONTRACT === 'lg_kini_v2' ? { cooking_session_id: state.cooking.id } : {}),
            },
          });
          remaining -= quantity;
          if (remaining <= 1e-9) break;
        }
        if (remaining > 1e-9)
          throw new APIError(
            `${name} 재고가 ${Number(remaining.toFixed(6))}g 부족합니다.`,
            409,
          );
      }
      if (entries.length > 100)
        throw new APIError("한 번에 연결할 수 있는 출고는 최대 100건입니다.");
      state.outflows = { entries, started: false };
    }
    async function confirmOutflows() {
      const batch = state.outflows;
      if (!batch?.entries.length)
        throw new APIError("출고할 재고를 먼저 확인해 주세요.");
      batch.started = true;
      try {
        for (const entry of batch.entries) {
          if (entry.applied) continue;
          if (!entry.eventId) {
            const v = await request(
              "/api/data/inventory/events",
              {
                source: "manual",
                action: "stock_out",
                client_event_id: entry.clientId,
                detected_label: entry.name,
                ...(globalThis.KINI_DB_CONTRACT === 'lg_kini_v2' ? entry.body : {}),
              },
              true,
            );
            entry.eventId = v.event_id;
          }
          const v = await request(
            `/api/data/inventory/events/${entry.eventId}/confirm`,
            entry.body,
            true,
          );
          if (v.status !== "applied")
            throw new APIError("재고 출고 확정을 확인해 주세요.", 409);
          entry.applied = true;
        }
      } finally {
        state.inventory = null;
        state.inventoryStatus = "idle";
      }
    }
    let cookingReviewSubmission = null, cookingMealSubmission = null;
    async function cancelCooking(id) {
      if (!id || state.cooking?.id !== id || !['active','paused'].includes(state.cooking.status))
        throw new APIError('진행 중인 조리를 다시 확인해 주세요.', 409);
      if (saving || dialogueBusy || cookingReviewSubmission || cookingMealSubmission?.id === id ||
          state.cooking.cooking_review || state.cooking.meal_record_id || state.outflows?.started)
        throw new APIError('조리 기록과 재고 처리 상태를 먼저 확인해 주세요.', 409);
      const epoch = sessionEpoch;
      const result = await request(`/api/cooking-sessions/${id}/cancel`, {confirmed:true}, true);
      if (epoch !== sessionEpoch || state.cooking?.id !== id || result?.id !== id || result.status !== 'cancelled')
        throw new APIError('조리 취소 결과를 다시 확인해 주세요.', 409);
      state.cooking = state.cookingDialogue = state.cookingIngredientLabels = null;
      state.outflows = state.substitutions = submittedMeal = null;
      invalidate();
    }
    async function cookingCommand(action, text = "", {signal} = {}) {
      if (cookingReviewSubmission) throw new APIError('조리 저장 결과를 먼저 확인해 주세요.',409);
      if (!state.cooking || state.cooking.status !== 'active') throw new APIError('진행 중인 조리가 없습니다.');
      if (dialogueBusy) throw new APIError('앞선 대화 응답을 기다려 주세요.', 409);
      const id = state.cooking.id, epoch = sessionEpoch;
      dialogueBusy = true;
      try {
        const result = await request(`/api/cooking-sessions/${id}/dialogue`, {
          request_id: eventKey(), action, purpose: 'change_tracking',
          ...(action === 'utterance' ? {text} : {}),
          ...(action === 'start' && !state.cookingDialogue ? {} : {state: state.cookingDialogue}),
        }, true, undefined, {signal});
        if (epoch !== sessionEpoch || state.cooking?.id !== id) throw new APIError('조리 문맥이 바뀌었습니다.', 409);
        state.cookingDialogue = result.state;
        awaitingFirstCookingTurn = false;
        state.cookingIngredientLabels = result.ingredient_labels || {};
        return result;
      } catch (error) {
        if (error.code === 'deadline_exceeded' || error.code === 'request_timeout')
          throw new APIError('조리 화면의 응답 시간이 초과됐어요. 다시 눌러 주세요.', error.status, {code:error.code});
        throw error;
      } finally { dialogueBusy = false; }
    }
    async function saveCookingReview(deferIntake = false) {
      const id = state.cooking?.id, epoch = sessionEpoch;
      if (!id || !state.cookingDialogue?.capture) throw new APIError('종료 요약을 먼저 확인해 주세요.');
      if (saving) throw new APIError('저장 결과를 기다려 주세요.', 409);
      if (cookingReviewSubmission?.id !== id) cookingReviewSubmission = null;
      saving = true;
      try {
        if (cookingReviewSubmission) {
          const current = await request(`/api/cooking-sessions/${id}`, undefined, true);
          if (state.cooking?.id !== id || epoch !== sessionEpoch) throw new APIError('조리 화면이 변경됐어요.', 409);
          if (current.cooking_review?.request_key === cookingReviewSubmission.body.request_id) {
            state.cooking = current;
            state.cookingDialogue = null;
            cookingReviewSubmission = null;
            inventoryEpoch++;
            state.inventoryRecipes = { status: "idle" };
            state.inventory = null; state.inventoryStatus = 'idle';
            return {status:'cooking_saved', review:current.cooking_review};
          }
        }
        cookingReviewSubmission ||= {id, body:{request_id:eventKey(), confirmed:true,
          ...(deferIntake ? {defer_intake:true} : {}),
          context_version:state.cookingDialogue.context_version,
          capture:{...JSON.parse(JSON.stringify(state.cookingDialogue.capture)), ...(deferIntake ? {phase:'review'} : {})}}};
        state.cookingDialogue.capture.phase = 'confirmed';
        const result = await request(`/api/cooking-sessions/${id}/review`, cookingReviewSubmission.body, true);
        if (state.cooking?.id !== id || epoch !== sessionEpoch) throw new APIError('조리 화면이 변경됐어요.', 409);
        state.cooking.cooking_review = result.review;
        state.cookingDialogue = null;
        inventoryEpoch++;
        state.inventoryRecipes = { status: "idle" };
        state.inventory = null; state.inventoryStatus = 'idle';
        cookingReviewSubmission = null;
        return result;
      } catch (error) {
        if (epoch === sessionEpoch && state.cooking?.id === id && [400,403,404,409,422].includes(error.status)) {
          cookingReviewSubmission = null;
          if (state.cookingDialogue?.capture) state.cookingDialogue.capture.phase = 'review';
        }
        throw error;
      } finally { saving = false; }
    }
    async function completeCooking() {
      const id = state.cooking?.id, epoch = sessionEpoch;
      if (!id) throw new APIError('진행 중인 조리가 없습니다.');
      const saved = await saveCookingReview(true);
      if (epoch !== sessionEpoch || state.cooking?.id !== id || !saved?.review?.defer_intake)
        throw new APIError('조리 저장 결과를 확인해 주세요.', 409);
      state.cooking = state.cookingDialogue = state.cookingIngredientLabels = null;
      state.outflows = state.substitutions = submittedMeal = null;
      invalidate();
      return saved.review;
    }
    async function finishCookingMeal(portions, intake = null) {
      const id = intake ? intake.id : state.cooking?.id;
      if (!id || (!intake && !state.cooking.cooking_review)) throw new APIError('조리 기록을 먼저 확인해 주세요.');
      if (saving) throw new APIError('저장 결과를 기다려 주세요.', 409);
      if (cookingMealSubmission?.id !== id) cookingMealSubmission = null;
      saving = true;
      try {
        if (cookingMealSubmission) {
          const current = await request(`/api/cooking-sessions/${id}`, undefined, true);
          if (current.status === 'completed') {
            if (current.cooking_review?.meal_request_key !== cookingMealSubmission.body.request_id)
              throw new APIError('다른 식사 완료 요청을 먼저 확인해 주세요.',409);
            if (!intake) state.cooking = current;
            cookingMealSubmission = null;
            invalidateReports(); state.recentMeals = {status:'idle',records:[]};
            return {status:'saved',record_ids:current.cooking_review.meal_record_ids};
          }
        }
        if (intake && cookingMealSubmission && JSON.stringify(intake) !== cookingMealSubmission.input)
          cookingMealSubmission = null;
        cookingMealSubmission ||= {id, input:JSON.stringify(intake), body:{request_id:eventKey(), confirmed:true,
          ...(intake ? {percentages:intake.percentages}
                     : {eaten_at:new Date().toISOString(), ...(portions ? {portions} : {})})}};
        const result = await request(`/api/cooking-sessions/${id}/eat`, cookingMealSubmission.body, true);
        if (!intake) {
          state.cooking.status = 'completed';
          state.cooking.meal_record_id = result.record_ids[0];
          state.cooking.cooking_review.meal_record_ids = result.record_ids;
        }
        invalidateReports(); state.recentMeals = {status:'idle',records:[]};
        cookingMealSubmission = null;
        return result;
      } catch (error) {
        if ([400,403,404,409,422].includes(error.status)) cookingMealSubmission = null;
        throw error;
      } finally { saving = false; }
    }
    async function refreshCookingCapture() {
      if (cookingReviewSubmission || saving || dialogueBusy) throw new APIError('앞선 저장 결과를 먼저 확인해 주세요.',409);
      const id=state.cooking?.id, previous=state.cookingDialogue?.capture, epoch=sessionEpoch;
      if (!id || !previous) throw new APIError('조리 요약을 먼저 열어 주세요.');
      dialogueBusy=true;
      try {
      const fresh=await request(`/api/cooking-sessions/${id}/dialogue`,{request_id:eventKey(),action:'start',purpose:'change_tracking'},true);
      fresh.state.capture={...JSON.parse(JSON.stringify(previous)),phase:'review'};
      const checked=await request(`/api/cooking-sessions/${id}/dialogue`,{request_id:eventKey(),action:'complete',purpose:'change_tracking',state:fresh.state},true);
      if (epoch!==sessionEpoch || state.cooking?.id!==id) throw new APIError('조리 문맥이 바뀌었습니다.',409);
      state.cookingDialogue=checked.state;state.cookingIngredientLabels=checked.ingredient_labels || {};
      awaitingFirstCookingTurn=false;
      return checked;
      } finally {dialogueBusy=false;}
    }
    async function cookingVoiceTurn(packet) {
      const source = state.cooking.request_id;
      const result = await cookingVoiceAction(packet);
      return withSpeech(result, source, packet.signal);
    }
    async function cookingVoiceAction(packet) {
      const {action, signal, onStage} = packet;
      if (action === 'start') {
        if (state.cookingDialogue?.mode === 'ended') state.cookingDialogue = null;
        if (state.cooking.cooking_review) return {state:{mode:'listening'},answer:'식사가 끝나면 먹었어라고 알려 줘.',audio:{listen:true,local_text:true}};
        // A preloaded review is not a prior microphone conversation.
        const result = await cookingCommand(state.cookingDialogue && !awaitingFirstCookingTurn ? 'resume' : 'start', '', {signal});
        return {...result, audio:{...result.audio, local_text:true}};
      }
      const cooking = state.cooking, epoch = sessionEpoch;
      const text = await transcribeVoice(cooking.request_id, packet, 500, () => {
        if (signal.aborted || sessionEpoch !== epoch || state.cooking !== cooking)
          throw new APIError('조리 화면이 변경됐어요.', 409);
      });
      onStage?.('thinking');
      if (state.cooking.cooking_review) {
        if (!/^(먹었어|먹었어요|다먹었어|다먹었어요|식사완료|식사끝났어)[.!。]*$/.test(text.replace(/\s+/g,'')))
          return {state:{mode:'listening'},answer:'식사가 끝나면 먹었어라고 알려 줘.',audio:{listen:true,local_text:true}};
        await finishCookingMeal();
        return {state:{mode:'ended'},answer:'식사 기록에 반영했어.',audio:{listen:false,local_text:true}};
      }
      // The first mic tap records immediately, just like a typed command.
      // Restored sessions may lack the initial dialogue provided at creation.
      if (state.cookingDialogue?.mode === 'ended') state.cookingDialogue = null;
      if (!state.cookingDialogue) await cookingCommand('start', '', {signal});
      if (signal.aborted || sessionEpoch !== epoch || state.cooking !== cooking)
        throw new APIError('조리 화면이 변경됐어요.', 409);
      const result = await cookingCommand('utterance', text, {signal});
      return {...result, audio:{...result.audio, local_text:true}};
    }
    async function complete(items, confirmed, manual, existingIds = []) {
      if (saving) throw new APIError("식사 기록을 저장 중입니다. 결과를 기다려 주세요.", 409);
      if (!confirmed || state.cooking?.status !== "active")
        throw new APIError("조리 내용과 실제 섭취량을 확인해 주세요.");
      const ids = items.map((i) => i.member_id);
      if (
        new Set(ids).size !== ids.length ||
        ids.length !== state.selected.length ||
        items.some(
          (i) =>
            !state.selected.includes(i.member_id) ||
            !Number.isFinite(i.servings) ||
            i.servings < 0 ||
            i.servings > 10,
        )
      )
        throw new APIError("참여자별 0~10인분을 확인해 주세요.");
      const eaten = items.filter((i) => i.servings > 0);
      if (!eaten.length)
        throw new APIError("실제 식사한 참여자가 한 명 이상 필요합니다.");
      const entries = state.outflows?.entries || [];
      if (
        manual &&
        (!entries.length || entries.some((entry) => !entry.applied))
      )
        throw new APIError("이번 조리의 수동 출고를 먼저 확정해 주세요.", 409, {
          code: "inventory_confirmation_required",
        });
      if (!manual && state.outflows?.started)
        throw new APIError(
          "이 조리에 이미 시작한 수동 출고를 이어서 확정해 주세요.",
        );
      const eventIds = manual
        ? entries.map((entry) => entry.eventId)
        : existingIds;
      if (
        !eventIds.length ||
        eventIds.length > 100 ||
        new Set(eventIds).size !== eventIds.length ||
        eventIds.some((id) => !validInventoryEventId(id))
      )
        throw new APIError("확정 출고 ID를 확인해 주세요.", 409, {
          code: "inventory_confirmation_required",
        });
      const path = `/api/cooking-sessions/${state.cooking.id}`;
      const signature = JSON.stringify([eaten, eventIds]);
      if (submittedMeal && submittedMeal.signature !== signature)
        throw new APIError("이전 저장의 처리 여부를 먼저 확인해 주세요. 같은 섭취량으로 재시도할 수 있습니다.", 409);
      saving = true;
      try {
      let v;
      if (submittedMeal) {
        const draft = await request(path, undefined, true);
        if (draft.status === "completed") {
          v = {
            record_id: draft.meal_record_id,
            nutrition_per_serving: draft.nutrition_per_serving,
            ingredients: draft.ingredients,
          };
        }
      }
      if (!v) {
        submittedMeal ||= { items: eaten, eaten_at: new Date().toISOString(), signature };
        v = await request(
          `${path}/complete`,
          {
            confirmed: true,
            eaten_at: submittedMeal.eaten_at,
            items: submittedMeal.items,
            inventory_event_ids: eventIds,
          },
          true,
        );
      }
      state.cooking = {
        ...state.cooking,
        status: "completed",
        meal_record_id: v.record_id,
      };
      state.receipts.push({
        ...v,
        meal_type: state.meal?.meal_type,
        saved_date: new Date().toLocaleDateString("sv-SE", {
          timeZone: "Asia/Seoul",
        }),
        items: submittedMeal.items,
        name: state.result?.recommendations.find(
          (r) => r.recipe_id === state.picked,
        )?.name,
      });
      state.meal = null;
      submittedMeal = null;
      state.inventory = null;
      state.inventoryStatus = "idle";
      invalidateReports();
      state.recentMeals = { status: "idle", records: [] };
      // A new recommendation must supply a fresh inventory snapshot after completion.
      if (state.result) state.result.inventory_snapshot = [];
      return v;
      } catch (error) {
        // A definitive validation/authorization rejection did not save. Let
        // the user correct it; network loss/timeouts retain the exact payload.
        if ([400, 403, 404, 409, 422].includes(error.status)) submittedMeal = null;
        throw error;
      } finally { saving = false; }
    }
    return {
      state,
      request,
      async periodReport(kind, memberId, {aiConsent=false}={}) {
        const epoch = sessionEpoch;
        const value = aiConsent === true
          ? await request(`/api/reports/period/${kind}`, {member_id:memberId,report_ai_consent:true}, true)
          : await request(`/api/reports/period/${kind}?member_id=${encodeURIComponent(memberId)}`, undefined, true);
        if (epoch !== sessionEpoch) throw new APIError('가구가 변경되었습니다.', 409);
        return value;
      },
      async claimReminderVoice(reminder, signal) {
        return request('/api/meal-reminders/voice/claim', {
          member_id:reminder.member_id,meal_date:reminder.meal_date,meal_slot:reminder.meal_slot,
          attempt:reminder.attempt,device_ready:true,
        },true,undefined,{signal});
      },
      async reminderVoiceResult(reminder, status) {
        return request('/api/meal-reminders/voice/result', {
          member_id:reminder.member_id,meal_date:reminder.meal_date,meal_slot:reminder.meal_slot,
          attempt:reminder.attempt,claim_id:reminder.claim_id,status,
        },true);
      },
      async transcribeReminderVoice(reminder, recording, signal) {
        const params=new URLSearchParams({member_id:reminder.member_id,meal_date:reminder.meal_date,
          meal_slot:reminder.meal_slot,attempt:reminder.attempt,claim_id:reminder.claim_id});
        return request(`/api/meal-reminders/voice/transcribe?${params}`,recording,true,undefined,{signal});
      },
      async mealReminders({ evaluate = true } = {}) {
        const epoch = sessionEpoch;
        const value = await request('/api/meal-reminders', evaluate ? {} : undefined, true);
        if (epoch !== sessionEpoch) throw new APIError('가구가 변경되었습니다.', 409);
        return value;
      },
      async respondMealReminder(reminder, action) {
        return request('/api/meal-reminders/respond', {
          member_id:reminder.member_id, meal_date:reminder.meal_date,
          meal_slot:reminder.meal_slot, attempt:reminder.attempt, action,
        }, true);
      },
      async saveReminderMeal(reminder, name, quantity, requestKey) {
        const session = state.session;
        const saved = await request('/api/meal-records', {
          member_id:reminder.member_id, meal_date:reminder.meal_date,
          meal_slot:reminder.meal_slot, status:'confirmed', request_key:requestKey,
          items:[{name, quantity, quantity_type:'servings'}],
        }, true);
        if (state.session !== session) throw new APIError('가구가 변경되었습니다.', 409);
        invalidateReports();
        state.recentMeals = {status:'idle', records:[]};
        return saved;
      },
      login,
      loginNameAvailable,
      registerHousehold,
      restoreSession,
      clearSession,
      logout,
      addMember,
      saveHouseholdSettings,
      updateMember,
      previewDeletion(kind, targetId, memberId) {
        return request('/api/private-data/deletion-preview', {
          kind, target_id:targetId, ...(memberId ? {member_id:memberId}:{}),
        },true);
      },
      async confirmDeletion(preview, password) {
        const result=await request('/api/private-data/delete',{
          confirmation_token:preview.confirmation_token,confirmed:true,
          ...(preview.kind==='account' ? {password}:{}),
        },true);
        if (result.deleted!==true || result.kind!==preview.kind || result.target_id!==preview.target_id)
          throw new APIError('삭제 결과를 다시 확인해 주세요.',409);
        if(result.kind==='account'){
          clearSession();state.household={id:null,name:'',members:[]};state.selected=[];
          state.outflows=null;state.ingredientNames={};state.dataErrors=[];owner=null;return result;
        }
        // Stop every outstanding pre-deletion response from restoring stale UI.
        sessionEpoch++;reportEpoch++;conversationHistoryEpoch++;inventoryEpoch++;
        invalidate();state.cooking=null;state.cookingDialogue=null;
        state.history=state.nutritionReport=state.recordDetail=null;
        state.reportsStatus='idle';state.reportsError='';state.receipts=[];
        state.recentMeals={status:'idle',records:[]};state.conversationHistory=null;
        if(result.kind==='member'){
          state.household.members=state.household.members.filter(m=>m.id!==result.target_id);
          state.selected=state.selected.filter(id=>id!==result.target_id);
        }
        return result;
      },
      restorationOffers() { return request('/api/inventory/restoration-offers',undefined,true); },
      async respondRestoration(cookingId,action,items=[]) {
        const value=await request(`/api/inventory/restoration-offers/${cookingId}`,{
          action,items,confirmed:true,
        },true);
        sessionEpoch++;inventoryEpoch++;
        state.inventory=null;state.inventoryStatus='idle';invalidate();return value;
      },
      previewNutritionTargets(profile, signal) {
        return request(`/api/households/${state.household.id}/nutrition-targets/preview`, profile, true, "POST", { signal });
      },
      loadRecentMeals,
      loadInventoryRecipes,
      publicRecipes(offset) {
        return request(`/api/data/catalog/recipes?offset=${offset}` +
          (globalThis.KINI_DB_CONTRACT === 'lg_kini_v2' ? '&view=summary' : ''), undefined, true);
      },
      publicRecipe(id) {
        return request(`/api/data/catalog/recipes/${encodeURIComponent(id)}`, undefined, true);
      },
      recipeInstructions(id) {
        if (state.cooking?.recipe_id === id && Array.isArray(state.cooking.steps))
          return Promise.resolve({status:state.cooking.instructions_status,steps:state.cooking.steps});
        return request(`/api/recipes/${id}/instructions`, undefined, true);
      },
      mealFeedback,
      refreshData,
      async prepareRecommendation() {
        if (!globalThis.KINI_PREPARE_RECOMMENDATIONS || !state.session || !state.selected.length) return;
        try {
          const reply = await request('/api/recommendations/prepare', {
            household_id: state.household.id, participant_ids: [...state.selected],
          }, true, 'POST', { timeoutMs: 11000, background: true });
          return reply?.prepared === true;
        } catch { /* Optional preparation never replaces or blocks a recommendation. */ }
      },
      recommend,
      recommendByVoice,
      inventoryByVoice,
      refineRecommendation,
      setDialogueConsent,
      startRecommendationConversation,
      recoverRecommendationConversation,
      confirmRecommendationConversation,
      async conversationHistory(sessionId,{offset=0,afterRevision=0}={}) {
        if (!Number.isSafeInteger(offset) || offset<0 || !Number.isSafeInteger(afterRevision) || afterRevision<0 ||
            (sessionId!==undefined && !validConversationId(sessionId,'CV')))
          throw new APIError('대화 이력 페이지를 확인해 주세요.');
        const epoch=++conversationHistoryEpoch,previous=state.conversationHistory;
        const path=sessionId ? `/api/recommendation-conversations/${sessionId}${afterRevision ? `?after_revision=${afterRevision}`:''}`
          : `/api/recommendation-conversations${offset ? `?offset=${offset}`:''}`;
        const value=await request(path,undefined,true);
        if (epoch!==conversationHistoryEpoch) throw new APIError('조회 중인 대화 페이지가 변경되었습니다.',409);
        if (sessionId) {
          if ((value.session_id!==sessionId && !conversationIdentityMatches(value.session_id,'CV',sessionId,value.session_request_key)) ||
              !Array.isArray(value.turns) || !Array.isArray(value.messages))
            throw new APIError('대화 이력 응답을 확인해 주세요.');
          const cursors=previous?.session_id===value.session_id ? [...(previous.pageCursors || []),previous.after_revision || 0]:[0];
          const index=cursors.indexOf(afterRevision);
          value.pageCursors=afterRevision===0 ? [] : index>=0 ? cursors.slice(0,index):cursors;
          value.after_revision=afterRevision;
          value.list_offset=conversationListOffset;
        } else {
          if (!Array.isArray(value.sessions)) throw new APIError('대화 목록 응답을 확인해 주세요.');
          value.offset=offset;
          conversationListOffset=offset;
        }
        state.conversationHistory=value; return value;
      },
      async conversationRecommendation(requestId) {
        const history=state.conversationHistory;
        if (!history?.turns?.some(turn=>turn.result_request_id===requestId))
          throw new APIError('선택한 대화의 추천 결과를 확인해 주세요.');
        const result=await request(`/api/recommendations/${requestId}`,undefined,true);
        if (state.conversationHistory!==history) throw new APIError('조회 중인 대화가 변경되었습니다.',409);
        history.result=result;return result;
      },
      async deleteRecommendationConversation(sessionId) {
        if (!validConversationId(sessionId,'CV')) throw new APIError('대화 식별자를 확인해 주세요.');
        const value=await request(`/api/recommendation-conversations/${sessionId}`,undefined,true,'DELETE');
        if (state.recommendationConversation?.session_id===sessionId || state.recommendationConversation?.session_request_key===sessionId)
          state.recommendationConversation=null;
        conversationHistoryEpoch++;
        state.conversationHistory=null;
        return value;
      },
      startCooking,
      preCookingCandidates,
      clearPreCooking,
      preCookingPreview,
      recipePreparation,
      changeIngredient,
      familyAdjustments,
      discoverMealSubstitutions,
      previewMealSubstitution,
      substitutions,
      applySubstitution,
      substitutionEvidence,
      complete,
      prepareOutflows,
      confirmOutflows,
      inventory,
      latestFridgePhotos() {
        return request('/api/fridges/latest-photos', undefined, true);
      },
      inventoryPhotos(ids) {
        return request('/api/fridges/inventory-photos?items=' + encodeURIComponent(ids.join(',')), undefined, true);
      },
      unknownFridgeObjects() {
        return request('/api/fridges/unknown-objects', undefined, true);
      },
      unknownFridgePhoto(id) {
        return request('/api/fridges/unknown-objects?photo=' + encodeURIComponent(id), undefined, true);
      },
      reviewFridgeObject(id, action) {
        unlocked();
        return request('/api/fridges/unknown-objects', { object_id: id, action }, true);
      },
      async registerFridgeObject(id, name, quantity, unit, package_capacity) {
        unlocked();
        const result = await request('/api/fridges/unknown-objects', { object_id: id, name, quantity, unit, package_capacity }, true);
        invalidate();
        state.inventoryRecipes = { status: "idle" };
        state.inventory = null;
        state.inventoryStatus = "idle";
        return result;
      },
      async removeInventoryItem(itemId) {
        unlocked();
        await request(`/api/data/inventory/items/${encodeURIComponent(itemId)}`, undefined, true, "DELETE");
        if (state.inventory) {
          state.inventory.items = state.inventory.items.filter(item => item.id !== itemId);
        }
        invalidate();
        state.inventoryRecipes = { status: "idle" };
      },
      async updateInventoryQuantity(itemId, quantity, unit, name, packageCapacity) {
        unlocked();
        const body = unit === undefined ? { quantity } : { quantity, unit };
        if (name !== undefined) body.name = name;
        if (packageCapacity) body.package_capacity = packageCapacity;
        const changeKey = globalThis.KINI_DB_CONTRACT === 'lg_kini_v2' || unit !== undefined || name !== undefined
          ? JSON.stringify([itemId, body]) : null;
        if (changeKey) {
          body.client_event_id = inventoryUnitChanges.get(changeKey) || eventKey();
          inventoryUnitChanges.set(changeKey, body.client_event_id);
        }
        try {
          await request(`/api/data/inventory/items/${encodeURIComponent(itemId)}`, body, true, "PATCH");
        } catch (error) {
          if (changeKey && [400, 401, 403, 404, 409, 422].includes(error.status))
            inventoryUnitChanges.delete(changeKey);
          throw error;
        }
        if (changeKey) inventoryUnitChanges.delete(changeKey);
        invalidate();
        state.inventoryRecipes = { status: "idle" };
      },
      async setStorageClass(itemId, storageClass) {
        unlocked();
        const session = state.session, result = state.result, plan = mealPlanEpoch, preparation = preCookingEpoch;
        const value=await request(`/api/data/inventory/items/${encodeURIComponent(itemId)}/storage-class`,
          {storage_class:storageClass},true,'PUT');
        if (state.session !== session) return value;
        if (value?.status !== 'saved' || value.storage_class !== storageClass)
          throw new APIError('장기보관 설정 저장 결과를 확인할 수 없어요.');
        const item = state.inventory?.items.find(row => row.id === itemId);
        if (item) applyStorageClass(item, storageClass);
        loadingStorageChanges?.set(itemId, storageClass);
        // Do not discard a new recommendation or an active cooking flow
        // that the user opened while the storage request was pending.
        if (result === state.result && plan === mealPlanEpoch && preparation === preCookingEpoch
            && state.cooking?.status !== "active") invalidateRecommendations();
        return value;
      },
      previewUsage(inventoryItemId, body) {
        return request('/api/inventory/usage-preview', { ...body, inventory_item_id: inventoryItemId }, true);
      },
      async confirmCapacity(inventoryItemId, packageCapacity) {
        unlocked();
        const result = await request(`/api/data/inventory/items/${encodeURIComponent(inventoryItemId)}/capacity`,
          { package_capacity: packageCapacity }, true, 'PUT');
        invalidate();
        state.inventoryRecipes = { status: "idle" };
        return result;
      },
      async resolveVisionIngredient(name) {
        const normalized = await request('/api/inventory/normalize', { name, quantity: 1, unit: 'g' }, true);
        if (!normalized.ingredient?.ingredient_id || normalized.ingredient.match_status !== 'matched')
          throw new APIError('등록된 표준 재료를 선택해 주세요. Unknown은 자동 등록하지 않습니다.');
        return normalized.ingredient;
      },
      visionConfirmation(eventId) { return visionConfirmations.get(eventId); },
      async confirmVision(eventId, body) {
        if (visionBusy.has(eventId)) throw new APIError('확정 처리 중입니다.', 409);
        const previous = visionConfirmations.get(eventId);
        if (previous && JSON.stringify(previous) !== JSON.stringify(body))
          throw new APIError('이전 확정 응답을 확인 중입니다. 같은 내용으로 재시도하거나 재고를 새로고침해 주세요.', 409);
        visionConfirmations.set(eventId, { ...body });
        visionBusy.add(eventId);
        try {
          const result = await request(`/api/data/inventory/events/${eventId}/confirm`, body, true);
          visionConfirmations.delete(eventId);
          invalidate();
          state.inventory = null;
          state.inventoryStatus = 'idle';
          return result;
        } catch (error) {
          if ([400, 403, 404, 409, 422].includes(error.status)) visionConfirmations.delete(eventId);
          throw error;
        } finally { visionBusy.delete(eventId); }
      },
      async rejectVision(eventId) {
        if (visionBusy.has(eventId) || visionConfirmations.has(eventId))
          throw new APIError('확정 요청의 결과를 먼저 재조회해 주세요.', 409);
        return request(`/api/data/inventory/events/${eventId}/reject`, {}, true);
      },
      loadReports,
      async purchaseSuggestions() {
        const epoch = ++purchasesEpoch, session = sessionEpoch;
        state.purchases = null;
        state.purchasesStatus = "loading";
        try {
          const result = await request('/api/purchase-suggestions', undefined, true);
          if (session !== sessionEpoch || epoch !== purchasesEpoch)
            throw new APIError('구매 제안 조회가 변경되었습니다.', 409);
          if (!Array.isArray(result?.items)) throw new APIError('구매 제안 결과를 확인할 수 없습니다.');
          state.purchases = result;
          state.purchasesStatus = "ready";
          return result;
        } catch (error) {
          if (session === sessionEpoch && epoch === purchasesEpoch) state.purchasesStatus = "error";
          throw error;
        }
      },
      async nutritionNeeds(memberId) {
        const epoch = sessionEpoch;
        const params = new URLSearchParams({ period: 'today', household_id: state.household.id });
        if (memberId != null) params.set('member_id', memberId);
        const result = await request(`/api/reports/nutrition/needs?${params}`, undefined, true);
        if (epoch !== sessionEpoch) throw new APIError('가구가 변경되었습니다.', 409);
        state.dailyNeeds = result;
        return result;
      },
      mealDetail,
      feedback(recordId, memberId) {
        return request(`/api/meal-records/${recordId}/participants/${memberId}/feedback`, undefined, true);
      },
      async saveFeedback(recordId, memberId, payload) {
        unlocked();
        const result = await request(`/api/meal-records/${recordId}/participants/${memberId}/feedback`, payload, true, "PUT");
        invalidate();
        return result;
      },
      selectMembers(ids) {
        unlocked();
        if (
          new Set(ids).size !== ids.length ||
          ids.some((id) => !state.household.members.some((m) => m.id === id))
        )
          throw new APIError("가족 구성원을 확인해 주세요.");
        state.selected = [...ids];
        invalidate();
      },
      invalidate() {
        unlocked();
        invalidate();
      },
      nutrition(name, ingredientId) {
        const acceptsStringId = lgKini || globalThis.KINI_DB_CONTRACT === 'lg_kini_v2';
        const query = Number.isSafeInteger(ingredientId) ||
          (acceptsStringId && typeof ingredientId === 'string' && ingredientId.trim().length > 0)
          ? `ingredient_id=${encodeURIComponent(ingredientId)}` : `food_name=${encodeURIComponent(name)}`;
        return request(`/api/nutrition?${query}`);
      },
      chat(question) {
        return request("/api/inventory/questions", { question });
      },
      cancelCooking, cookingCommand, saveCookingReview, completeCooking, finishCookingMeal, cookingVoiceTurn, refreshCookingCapture,
      async question(question) {
        if (state.cooking?.status !== "active") throw new APIError("진행 중인 조리가 없습니다.");
        if (dialogueBusy) throw new APIError("앞선 대화 응답을 기다려 주세요.");
        dialogueBusy = true;
        const id = state.cooking.id, epoch = sessionEpoch;
        const path = `/api/cooking-sessions/${id}/dialogue`;
        try {
          let dialogue = state.cookingDialogue;
          if (!dialogue || dialogue.cooking_session_id !== id || dialogue.mode === "ended") {
            const previous = dialogue;
            const started = await request(path, { request_id: eventKey(), action: "start" }, true);
            dialogue = started.state;
            if (previous?.cooking_session_id === id && previous.draft?.length) {
              if (previous.context_version !== dialogue.context_version)
                throw new APIError("조리 내용이 바뀌었습니다. 기존 대화 변경 초안을 먼저 확인해 주세요.", 409);
              dialogue = { ...dialogue, draft: previous.draft, step_index: previous.step_index };
            }
          }
          const result = await request(path, {
            request_id: eventKey(), action: "utterance", text: question, state: dialogue,
          }, true);
          if (epoch !== sessionEpoch || state.cooking?.id !== id)
            throw new APIError("조리 문맥이 변경되었습니다. 다시 확인해 주세요.", 409);
          state.cookingDialogue = result.state;
          return result;
        } catch (error) {
          // Keep structured edits visible on a stale-context failure. Never
          // silently discard them or automatically replay them into new data.
          throw error;
        } finally {
          dialogueBusy = false;
        }
      },
      async addInventory(name, quantity, expiry_date, unit = "g", packageCapacity) {
        unlocked();
        const operating = globalThis.KINI_DB_CONTRACT === 'lg_kini_v2';
        const n = await request(
          "/api/inventory/normalize",
          { name, quantity, unit },
          true,
        );
        if (!n.ingredient.ingredient_id)
          throw new APIError("등록된 식재료 이름을 확인해 주세요.");
        if (!operating && n.conversion.quantity_g == null)
          throw new APIError(
            "등록된 재료와 실제 중량을 확인해 주세요. 미매칭 재료 등록 API는 아직 없습니다.",
          );
        const body = {
          ingredient_id: n.ingredient.ingredient_id,
          ...(operating ? {quantity, unit} : {quantity_g: n.conversion.quantity_g}),
          ...(operating && packageCapacity ? {package_capacity: packageCapacity} : {}),
          expiry_date: expiry_date || null,
        };
        const key = JSON.stringify([name, body]);
        if (incoming && incoming.key !== key)
          throw new APIError(
            "이전에 요청한 입고의 처리 여부를 먼저 확인해 주세요.",
          );
        incoming ||= { key, clientId: eventKey() };
        let saved;
        if (operating) {
          try {
            saved = await request("/api/data/inventory/stock-in", { ...body, client_event_id: incoming.clientId }, true);
          } catch (error) {
            if ([400, 401, 403, 404, 409, 422].includes(error.status)) incoming = null;
            throw error;
          }
        } else {
          const event = await request("/api/data/inventory/events", {
            source: "manual",
            action: "stock_in",
            client_event_id: incoming.clientId,
            detected_label: name,
          }, true);
          saved = await request(`/api/data/inventory/events/${event.event_id}/confirm`, body, true);
        }
        incoming = null;
        invalidate();
        state.inventoryRecipes = { status: "idle" };
        state.inventory = null;
        state.inventoryStatus = "idle";
        return saved;
      },
      async takeStockOut(item, quantity, unit) {
        unlocked();
        if (!Number.isFinite(quantity) || quantity <= 0 || quantity > 1000000)
          throw new APIError("출고 수량을 0보다 크고 1,000,000 이하로 입력해 주세요.");
        const native = globalThis.KINI_DB_CONTRACT === 'lg_kini_v2' && unit !== undefined;
        if (native && unit !== item.unit) throw new APIError("재고와 같은 단위로 출고해 주세요.");
        const body = { ingredient_id: item.ingredient_id, inventory_item_id: item.id,
          ...(native ? {quantity, unit} : {quantity_g: quantity}) };
        const key = JSON.stringify(body);
        if (outgoing && outgoing.key !== key)
          throw new APIError("이전 출고의 결과를 먼저 확인하려면 같은 수량으로 다시 시도해 주세요.");
        outgoing ||= { key, clientId: eventKey() };
        try {
          const event = await request("/api/data/inventory/events", {
            source: "manual", action: "stock_out", client_event_id: outgoing.clientId,
            detected_label: item.name,
            ...(globalThis.KINI_DB_CONTRACT === 'lg_kini_v2' ? body : {}),
          }, true);
          await request(`/api/data/inventory/events/${event.event_id}/confirm`, body, true);
        } catch (error) {
          if ([400, 401, 403, 404, 409, 422].includes(error.status)) outgoing = null;
          throw error;
        }
        outgoing = null;
        invalidate();
        state.inventory = null;
        state.inventoryStatus = "idle";
        state.inventoryRecipes = { status: "idle" };
      },
      newExternalMealId: eventKey,
      identifyExternalMeal(photo) {
        return request(`${externalMealPath}/identify`, photo, true);
      },
      externalMealNutrition(menuName, foodRef, signal) {
        return request(`${externalMealPath}/nutrition`, {
          menu_name: menuName, ...(foodRef && { food_ref: foodRef }),
        }, true, undefined, { signal });
      },
      saveExternalMeal(record) {
        return request(catalogMeals ? `${externalMealPath}/records` : externalMealPath, record, true);
      },
    };
  }
  globalThis.KINIAPI = { createClient, APIError, preferenceSummary };
})();
