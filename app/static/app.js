/* Tablet screens. Network requests and writes live in api_client.js. */
(() => {
  const $ = (q, r = document) => r.querySelector(q);
  const query = new URLSearchParams(location.search);
  if (query.get("voice_preview") === "1") {
    const shell = $("#app-shell");
    shell.dataset.device = document.documentElement.dataset.device = "mobile";
    shell.classList.add("signed-in", "voice-reply-preview");
    const heading = document.createElement("h1");
    heading.textContent = "음성 응답 미리보기";
    $("#main-content").replaceChildren(heading);
    $(".wordmark").href = "/mobile";
    document.querySelectorAll(".sidebar button[data-view-link]").forEach(control => { control.disabled = true; });
    $("#voice-nav-reply-text").textContent = "달걀과 대파로 달걀볶음밥을 만들 수 있어요. 원하시면 조리 순서를 알려드릴게요.";
    $("#voice-nav-reply").hidden = false;
    return;
  }
  const setupPreview = query.get("setup");
  if (setupPreview === "preview" || setupPreview === "member-preview") {
    const shell = $("#app-shell");
    const device = shell.dataset.device === "fridge" ? "fridge" : "mobile";
    shell.dataset.device = document.documentElement.dataset.device = device;
    shell.classList.add("family-setup-preview");
    const path = `/${device}`;
    $(".wordmark").href = path;
    const main = $("#main-content");
    const nav = document.createElement("nav");
    nav.className = "family-setup-preview-nav";
    nav.setAttribute("aria-label", "가족 설정 미리보기 선택");
    for (const [value, label] of [["preview", "가입 후 첫 설정"], ["member-preview", "가족 구성원 추가"]]) {
      const link = document.createElement("a");
      link.href = `${path}?setup=${value}`;
      link.textContent = label;
      if (value === setupPreview) link.setAttribute("aria-current", "page");
      nav.append(link);
    }
    const notice = document.createElement("p");
    notice.className = "family-setup-preview-notice";
    notice.textContent = "화면 미리보기 · 입력한 정보는 서버에 저장되지 않아요.";
    const homeSettings = $("#home-settings");
    const dialog = $("#scenario-dialog");
    $("#dialog-close").onclick = () => dialog.close();
    dialog.addEventListener("close", () => {
      if (!dialog.open) $("#dialog-body").replaceChildren();
    });

    function openPreviewDialog(title, options) {
      $("#dialog-title").textContent = title;
      $("#dialog-body").replaceChildren(window.KiniFamilySetup.create({ preview: true, onCancel: () => dialog.close(), ...options }));
      dialog.showModal();
    }

    function previewHome(household) {
      shell.classList.add("family-setup-preview-home", "signed-in");
      homeSettings.hidden = false;
      homeSettings.onclick = () => openPreviewDialog("집 설정", { household, onHouseholdSave: saved => {
        dialog.close();
        previewHome(saved);
      } });
      $("#household-settings").onclick = () => openPreviewDialog("가족 구성원 추가", {});
      const card = document.createElement("section");
      card.className = "family-setup";
      const heading = document.createElement("h1");
      heading.className = "family-setup-heading";
      heading.tabIndex = -1;
      heading.textContent = household.name;
      const appLink = document.createElement("a");
      appLink.href = `${path}#home`;
      appLink.textContent = "KINI 앱 열기";
      card.append(heading, window.KiniFamilySetup.mealSummary(household.meal_times), appLink);
      main.replaceChildren(notice, card);
      heading.focus();
    }

    main.replaceChildren(nav, notice, window.KiniFamilySetup.create({
      firstRun: setupPreview === "preview",
      preview: true,
      onCancel: () => location.reload(),
      onHome: previewHome,
    }));
    return;
  }
  const lgKini = $("#app-shell").dataset.dbLayout === "lg_kini";
  const api = KINIAPI.createClient({ lgKini });
  const { formatIngredientName } = KINIIngredientNames;
  const s = api.state;
  const views = [...document.querySelectorAll("[data-view]")];
  const intakeDraft = {};
  const mealReminderState = {owner:null,items:[],loading:false,request:null};
  let reminderVoice=null,reminderVoiceOwner=null,reminderVoiceStatus='';
  let reminderVoiceDeviceMuted=false;
  function reminderVoiceMuted(value){
    if(value!==undefined)reminderVoiceDeviceMuted=value;
    try{
      if(value!==undefined)localStorage.setItem('kini_reminder_voice_muted',value?'1':'0');
      const stored=localStorage.getItem('kini_reminder_voice_muted');
      if(stored!==null)reminderVoiceDeviceMuted=stored==='1';
    }catch{}
    return reminderVoiceDeviceMuted;
  }
  function featureConsent(scope, memberId) {
    return s.household?.members?.some(member => {
      const value = member.feature_consents?.[scope];
      return (memberId === undefined || member.id === memberId) &&
        value?.granted === true && Date.parse(value.expires_at) > Date.now();
    }) === true;
  }
  function reminderVoiceEligible(memberId) {
    return Boolean(s.session && s.household?.id===reminderVoiceOwner && !document.hidden &&
      featureConsent('voice_reminders', memberId) &&
      !busy && current==='home' && !active() && !hasStandaloneGuide() && !menuVoice.capture &&
      !cookingGuide?.voice && !document.querySelector('dialog[open]'));
  }
  function updateReminderVoiceStatus(text) {
    reminderVoiceStatus = text;
    const status = $('#reminder-voice-status');
    if (status) status.textContent = text;
  }
  function reminderVoiceLabel() {
    if (reminderVoice) return '이 기기 음성 알림 끄기';
    return featureConsent('voice_reminders') ? '이 기기 음성 알림 켜기' : '음성 알림 동의 설정';
  }
  function updateReminderVoiceToggle() {
    const toggle = $('[data-reminder-voice-toggle]');
    if (toggle) toggle.textContent = reminderVoiceLabel();
  }
  async function toggleReminderVoice() {
    if (reminderVoice) {
      const voice = reminderVoice;
      reminderVoiceMuted(true);
      reminderVoice=null;reminderVoiceOwner=null;
      updateReminderVoiceStatus('이 기기의 음성 식사 알림이 꺼졌어요.');
      await voice.stop();
      updateReminderVoiceToggle();
      return;
    }
    if(!featureConsent('voice_reminders')){closeDialog();go('profile');return;}
    reminderVoiceMuted(false);
    reminderVoiceOwner=s.household.id;
    const voice=window.createReminderVoice({api,eligible:reminderVoiceEligible,
      onPhase:()=>{if(reminderVoice===voice)updateBottomVoice();},
      onStatus:text=>{if(reminderVoice===voice)updateReminderVoiceStatus(text);},
      onAction:(reminder,action)=>{
        const member=s.household.members.find(p=>p.id===reminder.member_id);
        if(action==='record')run(async()=>{await api.respondMealReminder(reminder,action);reminderRecordForm(reminder,member);});
        else {
          const box=node('div');box.append(note(action==='not_eaten'?'이 끼니를 먹지 않음으로 저장할까요?':action==='later'?'30분 뒤에 다시 알려 드릴까요?':'이번 식사 알림을 그만할까요?'),
            button('확인',()=>run(async()=>{await api.respondMealReminder(reminder,action);removeMealReminder(reminder);closeDialog();})),button('취소',closeDialog));
          openDialog('음성 응답 확인',box);
        }
      }});
    reminderVoice=voice;
    updateReminderVoiceStatus('알림 소리를 준비하고 있어요.');
    try {
      await voice.enable();
      if (reminderVoice !== voice) return;
      updateReminderVoiceToggle();
      await refreshMealReminders();
    } catch (error) {
      await voice.stop();
      if (reminderVoice !== voice) return;
      reminderVoice=null;reminderVoiceOwner=null;
      updateReminderVoiceToggle();
      updateReminderVoiceStatus('이 기기의 소리 재생 권한을 확인해 주세요.');
    }
  }
  // Stored service consent survives sessions. A browser gesture merely unlocks
  // local playback; it is not another consent request.
  function prepareConsentedReminderVoice(event){
    if(event.target?.closest?.('dialog, [data-reminder-voice-toggle], [data-meal-reminder-check]'))return;
    if(!reminderVoice && featureConsent('voice_reminders') && current==='home' && !busy &&
       !document.hidden && !active() && !hasStandaloneGuide() && !menuVoice.capture && !document.querySelector('dialog[open]') &&
       s.household?.meal_reminder_voice_enabled && !reminderVoiceMuted())
      void toggleReminderVoice();
  }
  document.addEventListener('click',prepareConsentedReminderVoice);
  const openInventoryRecipeGroups = new Set();
  const inventoryRecipeGroups = {
    ready: { title: "냉장고 속 재료로 만들 수 있는 메뉴", empty: "확인된 재고와 분량을 모두 충족하는 메뉴가 없어요." },
    needs_review: { title: "재료가 부족하거나 확인이 필요한 메뉴", empty: "재료가 부족하거나 확인이 필요한 메뉴가 없어요." },
  };
  const menuVoice = { capture: null, label: "", message: "", transcript: "" };
  const sharedRecipeId = (query.get('recipe') || '').match(/^[A-Za-z0-9][A-Za-z0-9_:.-]{0,159}$/)?.[0];
  const showVoiceTranscript = query.get("voice_test") === "1";
  let showDemoLogin = query.get("demo_login") === "1";
  const screenNames = { home: "홈", inventory: "식재료", recommend: "메뉴 추천", report: "영양 관리", profile: "가족 관리" };
  const isMobile = () => $("#app-shell").dataset.device === "mobile";
  const inventoryDefaults = { query: "", category: "all", categoryOpen: false, storageOrder: "default", page: 1, layout: "compact" };
  const inventoryView = { ...inventoryDefaults };
  const inventoryCategoryLabels = new Map([
    ["vegetable", "채소"], ["grain", "곡류"], ["protein", "단백질 식재료"], ["seasoning", "조미료"],
  ]);
  const mealLabels = { breakfast: "아침", lunch: "점심", dinner: "저녁", snack: "간식", external: "외식" };
  let fieldId = 0, busy = false, restoringSession = !showDemoLogin,
    initialDataSession = null,
    inventoryRecipeLookupStarted = false,
    errorMessage = "",
    errorStatus = 0,
    current = "home",
    purchaseSuggestionPage = 0,
    recommendationPage = 0,
    pagedRecommendation = null,
    lastAnswer = "",
    inventoryMessage = "",
    familyMessage = "",
    reportMember = "all",
    reportPeriod = "week",
    reportMealOffset = 0,
    cookingNotice = "",
    profileOptionsOpen = false,
    dialogTrigger = null,
    cookingGuide = null,
    existingOutflows = "";
  const conditions = {
    meal_type: "dinner",
    cook_time_limit_minutes: 30,
    purchase_allowed: false,
    cuisine: null,
    desired_menu: null,
    ingredient_preferences: [],
    excluded_ingredients: [],
    required_ingredients: [],
    featured_ingredients: [],
    nutrition_focus: [],
  };
  const recommendationConversation = { requestId: null, turns: [], answers: [], question: "", draft: null, changeSummary: "", awaitingClarification:false };
  const goalLabels = {
    ...window.KiniFamilySetup.goalLabels,
    weight_management: "체중 관리",
    inventory_efficiency: "재고 우선",
    nutrition_balance: "영양 균형",
    child_custom_diet: "어린이 식사",
    senior_healthy_diet: "어르신 식사",
  };
  const messages = {
    no_safe_recommendation:
      "조건을 만족하는 추천이 없습니다. 참여자와 조건을 확인해 주세요.",
    privacy_blocked:
      "개인정보 보호로 추천을 중단했습니다. 입력 조건을 확인해 주세요.",
    api_error:
      "AI 연결 오류로 추천을 만들지 못했습니다. 잠시 후 다시 시도해 주세요.",
    stale_unvalidated: "기준 데이터가 변경되었습니다. 다시 추천해 주세요.",
    recommendations_available:
      "서버가 반환한 후보입니다. 재료와 데이터 품질을 확인해 주세요.",
  };
  function node(tag, text, cls) {
    const n = document.createElement(tag);
    if (text !== undefined) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  }
  const note = (t) => node("p", t, "data-note");
  const ingredientNumber = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 0 });
  const displayNumber = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 1 });
  const signedNumber = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 1, signDisplay: "exceptZero" });
  const formatAmount = (amount, unit) => amount == null ? "미제공" : `${displayNumber.format(amount)} ${unit}`;
  const inventoryUnits = ['g', 'kg', 'ml', 'L', '개', '알', '팩', '봉', '통', '병', '모', '장', '줄기', '송이', '쪽'];
  const smallerIngredientUnits = { kg: "g", L: "mL", l: "mL" };
  function ingredientAmount(value, unit = "g", separator = "") {
    if (!Number.isFinite(value)) return "분량 미확인";
    if (!Number.isInteger(value) && Object.hasOwn(smallerIngredientUnits, unit)) {
      value *= 1000;
      unit = smallerIngredientUnits[unit];
    }
    const suffix = unit ? separator + unit : "";
    if (value > 0 && value < 1) return `1${suffix} 미만`;
    if (value < 0 && value > -1) return `1${suffix} 미만 감소`;
    return ingredientNumber.format(value) + suffix;
  }
  const packageUnits = new Set(['개', '알', '팩', '봉', '통', '병', '모', '장']);
  function inventoryNumber(value, unit) {
    const amount = displayNumber.format(value);
    return amount === "0" && value > 0 ? '0.1' + unit + ' 미만' : amount + unit;
  }
  function storedInventoryAmount(item) {
    if (!Number.isFinite(item.quantity)) return "수량 미확인";
    const unit = item.unit || "";
    const amount = inventoryNumber(item.quantity, unit);
    if (!packageUnits.has(unit)) return amount;
    if (Number.isFinite(item.quantity_g) && item.quantity_g > 0)
      return amount + ' (' + inventoryNumber(item.quantity_g, 'g') + ')';
    return amount + ' (중량 미확인)';
  }
  function packageWeightField(unit, name, item = null) {
    const wrap = node('div', undefined, 'inventory-weight');
    let weight;
    function refresh() {
      const u = unit.input.value;
      wrap.replaceChildren();
      weight = null;
      wrap.hidden = !packageUnits.has(u);
      if (wrap.hidden) return;
      const original = item?.unit === u && name.input.value.trim() === item.displayName.trim();
      const tofu = u === '팩' && name.input.value.trim() === '두부';
      const basis = (original && item.grams_per_unit) || (tofu ? 300 : null);
      const current = original && ['confirmed_package','measured'].includes(item.mass_basis_source);
      const input = field('1' + u + '당 중량 (g, 선택)', {type:'number', min:0.001, max:1000000, step:'any'});
      weight = input.input;
      weight.inputMode = 'decimal';
      weight.placeholder = basis ? (current ? '현재 ' : '기본 ') + inventoryNumber(basis, 'g') : '포장에 표시된 중량';
      wrap.append(input.wrap, note(basis
        ? '실제 중량이 다르면 입력해 주세요. 남은 수량에 맞춰 계산해요.'
        : '중량 기준이 없으면 g 단위 재고 차감을 보류해요.'));
    }
    unit.input.addEventListener('change', refresh);
    name.input.addEventListener('input', refresh);
    refresh();
    return {wrap, read: () => weight?.value ? {amount:weight.valueAsNumber, unit:'g', per_unit:unit.input.value,
      source:'user_measured', confirmed:true} : undefined};
  }
  const connectionLabels = {
    pending: "연동 예정", insufficient: "데이터 부족", empty: "데이터 없음",
    loading: "조회 중", error: "조회 실패",
  };
  function badge(text, tone = "neutral") {
    const label = node("span", text, "badge");
    label.dataset.tone = tone;
    return label;
  }
  function connectionState(kind, description) {
    const state = node("div", undefined, "connection-state");
    state.dataset.status = kind;
    state.append(badge(connectionLabels[kind], kind === "error" ? "danger" : "neutral"), note(description));
    return state;
  }
  let recipeInspection;
  function discardDetachedInspection() {
    if (recipeInspection && !recipeInspection.root.isConnected) {
      recipeInspection.controller.abort();
      recipeInspection = null;
    }
  }
  function openDialog(title, ...children) {
    const dialog = $("#scenario-dialog");
    const dialogError = $("#dialog-error");
    if (!dialog.open) dialogTrigger = document.activeElement;
    $("#dialog-title").textContent = title;
    dialog.append(dialogError);
    $("#dialog-body").replaceChildren(...children);
    discardDetachedInspection();
    dialogError.hidden = true;
    if (!dialog.open) dialog.showModal();
  }
  function closeDialog() {
    $("#scenario-dialog").close();
  }
  function button(text, action, cls = "outline") {
    const b = node("button", text, cls);
    b.type = "button";
    b.disabled = busy;
    b.onclick = action;
    return b;
  }
  function heading(root, title, description, action) {
    const h = node("div", undefined, "heading-row"),
      copy = node("div");
    copy.append(node("h1", title));
    if (description) copy.append(note(description));
    h.append(copy);
    if (action) h.append(action);
    root.append(h);
  }
  function field(
    label,
    { type = "text", value = "", options, min, max, step } = {},
  ) {
    const wrap = node("label", undefined, "scenario-field"),
      caption = node("span", label),
      input = node(options ? "select" : "input");
    caption.id = `field-label-${++fieldId}`;
    input.setAttribute("aria-labelledby", caption.id);
    if (options) {
      for (const [v, t] of options) {
        const o = node("option", t);
        o.value = v;
        input.append(o);
      }
    } else input.type = type;
    input.value = value;
    for (const [k, v] of Object.entries({ min, max, step }))
      if (v !== undefined) input[k] = v;
    wrap.append(caption, input);
    return { wrap, input };
  }
  function checkbox(label) {
    const f = field(label, { type: "checkbox" });
    return f;
  }
  function quality(root, value) {
    const row = node("div", undefined, "quality-labels");
    const qualities = { demo_data: "예시 데이터", verified: "확인된 데이터", confirmation_required: "추가 확인 필요", unverified: "미검증" };
    row.append(badge(qualities[value.data_quality] || "데이터 품질 미확인"));
    if (value.requires_confirmation === true) row.append(badge("사용자 확인 필요", "warning"));
    root.append(row);
    for (const w of value.warnings || []) root.append(node("p", w, "inline-warning"));
    if (value.data_quality === "demo_data")
      root.append(
        note(
          "서버의 예시 데이터입니다. 실제 제품·영양 판단에 사용하지 마세요.",
        ),
      );
  }
  const reportNutrients = [
    ["energy_kcal", "열량", "kcal"],
    ["protein_g", "단백질", "g"],
    ["carbohydrate_g", "탄수화물", "g"],
    ["fat_g", "지방", "g"],
    ["sodium_mg", "나트륨", "mg"],
  ];
  const recipeDetailNutrients = [...reportNutrients, ["sugar_g", "당류", "g"], ["fiber_g", "식이섬유", "g"]];
  const mainNutrients = reportNutrients.filter(([key]) => ["energy_kcal", "protein_g", "sodium_mg"].includes(key));
  const recommendationCardNutrients = mainNutrients.map(([key, label, unit]) => [key, `${label} ${unit}`]);
  const unconfirmedRecipeNutrition = "식품·분량 확인 전 참고 영양값입니다. 실제 변경안 확인 후 다시 계산합니다.";
  function nutrition(root, n, metrics = mainNutrients, format = formatAmount) {
    if (!n) {
      root.append(note("영양 정보 미제공"));
      return;
    }
    const grid = node("dl", undefined, "nutrient-grid");
    for (const [k, label, unit] of metrics) {
      const metric = node("div");
      metric.append(node("dt", label), node("dd", n[k] == null ? "미제공" : format(n[k], unit)));
      grid.append(metric);
    }
    root.append(grid);
  }
  async function run(action, dialogErrorAfter) {
    if (busy) return;
    busy = true;
    errorMessage = "";
    errorStatus = 0;
    const dialog = $("#scenario-dialog");
    const dialogError = $("#dialog-error");
    dialogError.hidden = true;
    dialog.append(dialogError);
    document.body.setAttribute("aria-busy", "true");
    const controls = [...document.querySelectorAll("button,input,select,textarea")];
    const disabled = controls.map((n) => n.disabled);
    controls.forEach((n) => (n.disabled = true));
    try {
      await action();
    } catch (e) {
      errorStatus = e.status || 0;
      errorMessage =
        e.status === 403
          ? "이 작업을 수행할 가구 권한을 확인해 주세요. 세션이 만료됐다면 다시 로그인해 주세요."
          : e.status === 409 && e.code === "inventory_confirmation_required"
            ? `출고 확인 필요 · ${e.message}`
            : e.message;
      if (dialog.open && !s.session) closeDialog();
      else if (dialog.open && dialogErrorAfter && dialog.contains(dialogErrorAfter))
        dialogErrorAfter.after(dialogError);
    } finally {
      busy = false;
      controls.forEach((n, i) => {
        if (n.hasAttribute("data-storage-lot")) syncStorageToggle(n);
        else n.disabled = disabled[i] || n.dataset.requestLocked === 'true';
      });
      document.body.setAttribute("aria-busy", "false");
      if (s.session && current === "home" && s.purchasesStatus === "idle") refreshHomePurchases();
      render();
    }
  }
  function screenUrl(device, view) {
    const params = new URLSearchParams();
    if (sharedRecipeId) params.set("recipe", sharedRecipeId);
    if (showVoiceTranscript) params.set("voice_test", "1");
    if (showDemoLogin) params.set("demo_login", "1");
    return `/${device}${params.size ? `?${params}` : ""}#${view}`;
  }

  function resolveView(name) {
    if (name === "catalog") return "recommend";
    return views.some(view => view.dataset.view === name) ? name : "home";
  }

  function go(name, { historyEntry = true } = {}) {
    const next = resolveView(name);
    const changed = current !== next;
    if (changed) {
      if (current === "home") { cookingNotice = ""; reminderVoice?.interrupt(); }
      if (menuVoice.kind === 'inventory') stopMenuVoice({preserveDialogue:true});
      inventoryVoiceVisible = false;
      navChat.clear();
      if (current === "recommend")
        Object.assign(recommendationConversation, { requestId: null, turns: [], answers: [], question: "", draft: null, changeSummary: "" });
      if (current === "cook") {
        stopCookingVoice();
        window.KiniCookingReviewUI.clearChat();
      }
      if (current === "recommend") {
        stopMenuVoice();
        openInventoryRecipeGroups.clear();
        inventoryRecipeLookupStarted = false;
      }
      closeDialog();
      current = next;
      updateBottomVoice("");
      errorMessage = "";
      errorStatus = 0;
      if (historyEntry) history.pushState(null, "", screenUrl($("#app-shell").dataset.device, current));
    }
    if (next === "home" && s.session && !busy && initialDataSession === s.session) loadHomeData(changed);
    render();
    $("#main-content").focus({ preventScroll: true });
    window.scrollTo({ top: 0 });
    if (!s.session || busy) return;
    if (next !== "profile" && initialDataSession !== s.session) {
      loadViewData(loadSignedInData);
      return;
    }
    if (next === "inventory" && s.inventoryStatus !== "loading") loadViewData(() => api.inventory());
    if (next === "report") return refreshNutritionReport();
  }
  function loginView(root) {
    heading(
      root,
      lgKini ? "LG_KINI 가구 로그인" : "로컬 가구 로그인",
      "가구 계정으로 로그인해 식사와 재고를 확인하세요.",
    );
    const p = panel(root, "가구 계정"),
      form = node("form");
    const name = field("로그인 ID"),
      password = field("비밀번호", { type: "password" });
    const demoAccountLogin = window.KINI_DEMO_ACCOUNT_LOGIN === true;
    name.input.autocomplete = "username";
    password.input.autocomplete = "current-password";
    name.input.required = password.input.required = true;
    const submit = button("로그인", () => {}, "primary");
    submit.type = "submit";
    form.append(name.wrap, password.wrap);
    const revised = window.KINI_DB_CONTRACT === "lg_kini_v2";
    const household = demoAccountLogin ? null
      : field("가구 ID", { type: "number", value: s.household?.id || 1, min: 1, step: 1 });
    if (household) {
      household.input.required = !revised;
      household.input.readOnly = active();
      household.wrap.hidden = revised;
      if (!lgKini) form.append(household.wrap);
    }
    form.append(submit);
    if (revised) form.append(button("회원가입", openHouseholdRegistration));
    form.onsubmit = (e) => {
      e.preventDefault();
      run(async () => {
        try {
          const previousHousehold = s.household?.id;
          let householdId;
          if (!lgKini && household) householdId = Number(household.input.value);
          if (demoAccountLogin && active()) householdId = previousHousehold;
          await api.login(
            name.input.value,
            password.input.value,
            householdId,
          );
          showDemoLogin = false;
          if (previousHousehold !== s.household.id) {
            resetScreenContext();
            existingOutflows = "";
            for (const key of Object.keys(intakeDraft)) delete intakeDraft[key];
          }
        } finally {
          password.input.value = "";
        }
        await loadSignedInData();
      });
    };
    p.append(form);
  }
  function openHouseholdRegistration() {
    const content = node("section", undefined, "family-setup signup-flow");
    const progress = node("progress", undefined, "family-setup-progress");
    progress.max = 2;
    progress.setAttribute("aria-label", "회원가입 진행률");
    const step = node("p", undefined, "family-setup-progress-text");
    const inputs = node("form", undefined, "family-setup-form");
    const house = field("우리 집 이름"), name = field("로그인 ID"),
      password = field("비밀번호", { type: "password" }), repeat = field("비밀번호 확인", { type: "password" });
    for (const { input } of [house, name, password, repeat]) input.required = true;
    house.input.maxLength = name.input.maxLength = 100;
    house.input.placeholder = "예: 우리 집";
    name.input.autocomplete = "username";
    for (const { input } of [password, repeat]) {
      input.autocomplete = "new-password";
      input.minLength = 4;
      // HTML minlength counts UTF-16 units; the API counts Unicode code points.
      input.pattern = `[\\s\\S]{${input.minLength},}`;
      input.maxLength = 4096;
      input.addEventListener("input", () => repeat.input.setCustomValidity(""));
    }
    password.input.placeholder = `${password.input.minLength}자 이상`;
    const nameError = node("p", undefined, "inline-warning");
    nameError.id = `${name.input.getAttribute("aria-labelledby")}-error`;
    nameError.setAttribute("role", "alert");
    nameError.hidden = true;
    name.input.setAttribute("aria-describedby", nameError.id);
    function clearNameError() {
      nameError.hidden = true;
      name.input.removeAttribute("aria-invalid");
    }
    function showNameError(message, taken) {
      nameError.textContent = message;
      nameError.hidden = false;
      if (taken) {
        name.input.setAttribute("aria-invalid", "true");
        name.input.focus();
      }
    }
    name.input.addEventListener("input", clearNameError);
    const next = button("다음", () => {}, "primary");
    next.type = "submit";
    const inputActions = node("div", undefined, "family-setup-actions");
    inputActions.append(button("닫기", closeDialog), next);
    inputs.append(house.wrap, name.wrap, nameError, password.wrap, repeat.wrap,
      note("우리 집 이름과 로그인 ID는 계정에 저장돼요. 비밀번호는 해시로 보관해요."), inputActions);

    const schedule = window.KiniFamilySetup.createMealSchedule();
    const mealForm = node("form", undefined, "family-setup-form");
    const mealTitle = node("h3", "우리 집은 보통 언제 식사하나요?", "family-setup-heading");
    mealTitle.tabIndex = -1;
    const status = node("p", undefined, "inline-warning");
    status.setAttribute("role", "alert");
    status.hidden = true;
    const submit = button("가구 계정 만들기", () => {}, "primary");
    submit.type = "submit";
    const mealActions = node("div", undefined, "family-setup-actions");
    mealActions.append(button("이전", showAccountDetails), submit);
    mealForm.append(mealTitle, note("아침·점심·저녁에 집에서 식사하는지 선택하고 시간을 정해 주세요."),
      ...schedule.fields(), status, mealActions);

    function showStep(index, label, form, focusTarget) {
      step.textContent = `${label} · ${index} / ${progress.max}`;
      progress.value = index;
      content.replaceChildren(step, progress, form);
      focusTarget.focus({ preventScroll: true });
      content.closest("dialog")?.scrollTo(0, 0);
    }
    function showAccountDetails() {
      showStep(1, "가구 계정 정보", inputs, house.input);
    }
    function showMealSchedule() {
      showStep(2, "식사 시간", mealForm, mealTitle);
    }
    inputs.onsubmit = async event => {
      event.preventDefault();
      if (next.disabled) return;
      clearNameError();
      for (const { input } of [house, name]) input.value = input.value.trim();
      if (!inputs.reportValidity()) return;
      if (repeat.input.value !== password.input.value) {
        repeat.input.setCustomValidity("비밀번호가 일치하지 않아요.");
        repeat.input.reportValidity();
        return;
      }
      next.disabled = true;
      next.textContent = "로그인 ID 확인 중…";
      const fields = [house, name, password, repeat];
      for (const { input } of fields) input.readOnly = true;
      try {
        const available = await api.loginNameAvailable(name.input.value);
        if (!inputs.closest("dialog[open]")) return;
        if (available) showMealSchedule();
        else showNameError("이미 사용 중인 로그인 ID예요. 다른 ID를 입력해 주세요.", true);
      } catch (error) {
        if (inputs.closest("dialog[open]")) showNameError(error.message, false);
      } finally {
        for (const { input } of fields) input.readOnly = false;
        next.disabled = false;
        next.textContent = "다음";
      }
    };
    mealForm.onsubmit = async event => {
      event.preventDefault();
      let registered = false;
      await run(async () => {
        status.hidden = true;
        try {
          await api.registerHousehold({
            household_name: house.input.value, login_name: name.input.value,
            password: password.input.value, meal_times: schedule.values(),
          });
        } catch (error) {
          if (error.code === "login_name_taken") {
            showAccountDetails();
            showNameError(error.message, true);
            return;
          }
          status.textContent = error.message;
          status.hidden = false;
          return;
        }
        password.input.value = repeat.input.value = "";
        registered = true;
        showDemoLogin = false;
        closeDialog();
        resetScreenContext();
        current = "home";
        await loadSignedInData();
      });
      if (registered && s.session) {
        openDialog("가구 계정을 만들었어요", note("식사 시간을 저장했어요. 상단의 집 설정에서 바꿀 수 있어요."),
          button("홈으로", closeDialog, "primary"));
      }
    };
    openDialog("가구 계정 회원가입", content);
    showAccountDetails();
  }
  async function loadSignedInData() {
    if (current === "profile") return;
    initialDataSession = s.session;
    const initialLoads = [];
    if (current === "home") {
      loadHomeData();
      render();
    }
    if (!s.data) initialLoads.push(api.refreshData({ statusOnly: true }).catch(() => {}));
    if (["inventory", "cook", "record"].includes(current)) initialLoads.push(api.inventory());
    if (current === "report") initialLoads.push(reloadReports());
    for (const result of await Promise.allSettled(initialLoads)) {
      if (result.status === "rejected") throw result.reason;
    }
  }
  function selectedRecipe() {
    if (s.picked == null) return undefined;
    return ["recommendations_available","no_safe_recommendation"].includes(s.result?.status)
      ? [...(s.result.recommendations || []),...(s.result.allergy_review_candidates || [])].find((r) => r.recipe_id === s.picked)
      : null;
  }
  function active() {
    return s.cooking?.status === "active";
  }
  function hasStandaloneGuide() {
    return Boolean(cookingGuide && !cookingGuide.cookingSessionId);
  }
  function usesCookingReview() {
    return s.cooking && !hasStandaloneGuide() && window.KINI_DB_CONTRACT === 'lg_kini_v2' && window.KiniCookingReviewUI;
  }
  function panel(root, title) {
    const p = node("section", undefined, "card scenario-section");
    p.append(node("h2", title));
    root.append(p);
    return p;
  }
  function hasRegisteredAllergy(member) {
    return member.allergy_status === "declared" ||
      (Array.isArray(member.allergies) && member.allergies.some(value => typeof value === "string" && value.trim()));
  }
  function selectedMembersHaveAllergies() {
    return s.household?.members?.some(member => s.selected.includes(member.id) && hasRegisteredAllergy(member));
  }
  function memberPicker() {
    const group = node("div", undefined, "member-buttons");
    group.setAttribute("role", "group");
    group.setAttribute("aria-label", "식사 대상 선택");
    const members = s.household.members;
    const toggle = (name, selected, next) => {
      const choice = button(name, () => {
        stopMenuVoice();
        return run(() => api.selectMembers(next));
      }, "member");
      choice.setAttribute("aria-pressed", String(selected));
      choice.disabled = busy || active();
      group.append(choice);
    };
    for (const member of members) {
      const selected = s.selected.includes(member.id);
      toggle(member.name, selected, selected
        ? s.selected.filter(id => id !== member.id)
        : [...s.selected, member.id]);
    }
    if (!members.length) group.append(note("가족 관리에서 구성원을 추가해 주세요."));
    return group;
  }
  function storageInfo(date) {
    if (typeof date === 'string' && date.includes('T')) {
      const instant = new Date(date);
      if (!Number.isFinite(instant.getTime())) return null;
      date=instant.toLocaleDateString('sv-SE',{timeZone:'Asia/Seoul'});
    }
    if (!/^\d{4}-\d{2}-\d{2}$/.test(date || "")) return null;
    const value = Date.parse(date + "T00:00:00Z");
    if (!Number.isFinite(value) || new Date(value).toISOString().slice(0, 10) !== date) return null;
    const today = new Date().toLocaleDateString("sv-SE", { timeZone: "Asia/Seoul" });
    const days = (Date.parse(today + "T00:00:00Z") - value) / 86400000;
    if (days < 0) return null;
    return { date, label: days === 0 ? "오늘 보관" : `보관 ${days}일` };
  }
  function storageDateLabel(date) {
    const storage = storageInfo(date);
    return storage ? `보관일 ${storage.date}` : "보관일 미확인";
  }
  function oldestStorageFirst(a, b) {
    return (a.storage?.date || "9999").localeCompare(b.storage?.date || "9999");
  }
  function inventoryState() {
    if (s.inventoryStatus === "error") return connectionState("error", "재고를 불러오지 못했습니다. 식재료 화면에서 다시 시도해 주세요.");
    if (s.inventoryStatus !== "ready" || !s.inventory) return connectionState("loading", "재고를 확인하고 있어요.");
    if (!s.inventory.items.length) return connectionState("empty", "등록된 식재료가 없어요.");
    return null;
  }
  function inventoryDisplayName(item) {
    return item.ingredient_id === null ? item.name : formatIngredientName(item.name);
  }
  function groupInventoryLots(items) {
    if (window.KINI_DB_CONTRACT !== "lg_kini_v2") return items;
    const groups = new Map(), rows = [];
    for (const item of items) {
      if (!item.storage || !Number.isFinite(item.quantity) || !item.unit) {
        rows.push(item);
        continue;
      }
      const key = JSON.stringify([item.fridge_id, item.ingredient_id, item.name.trim(),
        item.unit.toLowerCase(), item.storage.date]);
      const row = groups.get(key);
      if (!row) {
        const first = { ...item };
        groups.set(key, first);
        rows.push(first);
      } else {
        // Keep the actual lots intact for edits, photos, and cooking deductions.
        row.lots ??= [{ ...row }];
        row.lots.push(item);
        row.quantity += item.quantity;
        row.quantity_g = Number.isFinite(row.quantity_g) && Number.isFinite(item.quantity_g)
          ? row.quantity_g + item.quantity_g : null;
      }
    }
    return rows;
  }
  function storageOverview(root) {
    const state = inventoryState();
    if (state) {
      root.append(state);
      return;
    }
    const stock = s.inventory.items.filter(item => item.quantity_g !== 0);
    if (!stock.length) {
      root.append(connectionState("empty", "보유 중인 식재료가 없어요."));
      return;
    }
    const dated = stock.map(item => ({ name: inventoryDisplayName(item), storage: storageInfo(item.received_at) }))
      .filter(item => item.storage).sort(oldestStorageFirst);
    if (!dated.length) {
      root.append(connectionState("insufficient", "보관일이 확인된 식재료가 없어요."));
      return;
    }
    const rows = node("ul", undefined, "storage-list");
    for (const { name, storage } of dated.slice(0, 4)) {
      const row = node("li");
      row.append(node("span", name), badge(storage.label));
      rows.append(row);
    }
    root.append(rows);
    if (dated.length < stock.length) root.append(note(`보관일 미확인 ${stock.length - dated.length}개`));
  }
  function refreshRecentMeals() {
    return run(() => {
      const pending = api.loadRecentMeals();
      render();
      return pending;
    });
  }
  function refreshHomePurchases() {
    const session = s.session;
    if (!session || s.purchasesStatus === "loading") return;
    purchaseSuggestionPage = 0;
    return api.purchaseSuggestions().catch(() => {}).finally(() => {
      if (!busy && (!s.session || (s.session === session && current === "home"))) render();
    });
  }
  function loadHomeData(refreshPurchases = true) {
    const session = s.session;
    const update = () => {
      if (!busy && (!s.session || (s.session === session && (current === "home" || current === "inventory"))))
        render();
    };
    if (s.inventoryStatus === "idle") api.inventory().catch(() => {}).finally(update);
    if (s.recentMeals.status !== "loading") api.loadRecentMeals().catch(() => {}).finally(update);
    if (refreshPurchases || s.purchasesStatus === "idle") refreshHomePurchases();
  }
  function recentMeals(root) {
    const card = panel(root, "최근 식사 기록");
    const { status, records } = s.recentMeals;
    if (status === "error") {
      card.append(
        connectionState("error", "저장된 식사 기록을 불러오지 못했어요."),
        button("식사 기록 다시 불러오기", refreshRecentMeals),
      );
      return;
    }
    if (status !== "ready") {
      card.append(connectionState("loading", "저장된 식사 기록을 확인하고 있어요."));
      return;
    }
    if (!records.length) {
      card.append(connectionState("empty", "최근 7일간 저장된 식사 기록이 없어요."));
      return;
    }
    mealList(card, records);
  }
  function mealList(root, records, showNutrition = false) {
    const list = node("ul", undefined, "receipts");
    for (const record of records) {
      const row = node("li");
      const summary = node("div");
      const when = [record.meal_date, mealLabels[record.meal_type]].filter(Boolean).join(" · ");
      summary.append(node("h3", record.recipe_name || "식사"), note(when));
      for (const item of record.items) {
        const amount = item.servings == null ? "섭취량 미기록" : `${displayNumber.format(item.servings)}인분`;
        summary.append(note(record.meal_type === "external" ? item.member_name :
          [item.member_name, record.items.length > 1 && item.name, amount].filter(Boolean).join(" · ")));
      }
      row.append(summary);
      if (record.meal_type === "external")
        row.append(button("외식 기록 보기", () => showFamilyMeal(record)));
      else row.append(button("식후 평가", () => feedbackDialog(record)));
      if (showNutrition) nutrition(row, record.nutrition_totals, reportNutrients);
      list.append(row);
    }
    root.append(list);
  }
  function updateMealReminderMenu() {
    const menu = $('#meal-reminder-menu');
    const badge = $('#meal-reminder-count');
    menu.hidden = !s.session || !s.household?.meal_reminders_enabled;
    menu.disabled = busy;
    const count = !menu.hidden && mealReminderState.owner === s.household.id ? mealReminderState.items.length : 0;
    badge.hidden = !count;
    badge.textContent = count > 99 ? '99+' : count;
    if (count) menu.setAttribute('aria-description', `확인할 알림 ${count}건`);
    else menu.removeAttribute('aria-description');
  }

  function readMealReminders() {
    const owner = s.household.id;
    if (mealReminderState.owner === owner && mealReminderState.request) return mealReminderState.request;
    if (mealReminderState.owner !== owner) mealReminderState.items = [];
    mealReminderState.owner = owner;
    const request = api.mealReminders().then(value => {
      if (mealReminderState.request === request && s.household?.id === owner) {
        mealReminderState.items = value.reminders;
        updateMealReminderMenu();
      }
      return value;
    }).finally(() => {
      if (mealReminderState.request === request) mealReminderState.request = null;
    });
    mealReminderState.request = request;
    return request;
  }

  function removeMealReminder(reminder) {
    mealReminderState.request = null;
    mealReminderState.items = mealReminderState.items.filter(item =>
      item.member_id !== reminder.member_id || item.meal_date !== reminder.meal_date || item.meal_slot !== reminder.meal_slot);
    updateMealReminderMenu();
  }

  async function refreshMealReminders() {
    if(reminderVoice && !featureConsent('voice_reminders')){
      const previous=reminderVoice;reminderVoice=null;reminderVoiceOwner=null;void previous.stop();
      updateReminderVoiceToggle();
      updateReminderVoiceStatus('음성 알림 이용 동의를 가족 관리에서 갱신해 주세요.');
    }
    if (!s.session || !s.household?.meal_reminders_enabled || mealReminderState.loading) return;
    const owner = s.household.id;
    mealReminderState.loading = true;
    try {
      const value = await readMealReminders();
      if (s.household?.id !== owner) return;
      if(reminderVoiceEligible() && value.voice_delivery_enabled)
        for(const reminder of value.reminders){await reminderVoice?.announce(reminder);if(!reminderVoiceEligible())break;}
    } catch {
      // The bell retries the request and displays errors in the notification dialog.
    } finally {
      mealReminderState.loading = false;
    }
  }
  setInterval(() => { if (!document.hidden) refreshMealReminders(); }, 60000);

  function reminderRecordForm(reminder, member) {
    const form = node('form');
    const menu = field('먹은 메뉴');
    const amount = field('먹은 양 (인분)', {type:'number', value:'1', min:0.01, max:100, step:0.01});
    menu.input.required = true; menu.input.maxLength = 160;
    amount.input.required = true;
    const requestKey = crypto.randomUUID();
    form.append(note(`${member?.name || '가족'} · ${reminder.meal_date} ${reminder.meal_slot_label}`),
      menu.wrap, amount.wrap, note('영양 근거가 없는 메뉴는 영양값을 비워 두고 기록해요.'));
    const save = node('button', '식사 기록 저장', 'primary'); save.type = 'submit'; form.append(save);
    form.onsubmit = event => {
      event.preventDefault();
      run(async () => {
        await api.saveReminderMeal(reminder, menu.input.value.trim(), amount.input.valueAsNumber, requestKey);
        removeMealReminder(reminder);
        closeDialog();
        if (current === "home") await api.loadRecentMeals();
        if (current === "report") await reloadReports();
      });
    };
    openDialog('식사 기록 확인', form);
  }

  function mealReminderRow(list, reminder, member) {
    const row = node('div', undefined, 'meal-reminder-row');
    const title = node('div', undefined, 'meal-reminder-row-title');
    const date = node('time', reminder.meal_date);
    date.dateTime = reminder.meal_date;
    title.append(node('strong', reminder.meal_slot_label), date);
    const actions = node('div', undefined, 'meal-reminder-actions');
    const respond = action => run(async () => {
      await api.respondMealReminder(reminder, action);
      if (action === 'record') reminderRecordForm(reminder, member);
      else {
        removeMealReminder(reminder);
        if (list.isConnected) renderMealReminderGroups(list);
      }
    });
    const didNotEat = button('먹지 않음', () => {
      const confirmation = node('div', undefined, 'meal-reminder-confirmation');
      const save = button('먹지 않음 저장', () => respond('not_eaten'), 'primary');
      const cancel = button('취소', () => {
        confirmation.replaceWith(actions);
        didNotEat.focus();
      });
      const controls = node('div', undefined, 'button-row');
      controls.append(cancel, save);
      confirmation.append(note('이 끼니를 먹지 않음으로 저장할까요?'), controls);
      actions.replaceWith(confirmation);
      cancel.focus();
    });
    actions.append(button('기록하기', () => respond('record'), 'primary'), didNotEat,
      button('30분 뒤에', () => respond('later')), button('이번 알림 그만', () => respond('decline')));
    // Rows can be rebuilt after a response, before run() releases its saved controls.
    for (const control of actions.children) control.disabled = false;
    row.append(title, actions);
    return row;
  }

  function renderMealReminderGroups(list) {
    const expanded = new Set([...list.querySelectorAll('details[open]')].map(group => group.dataset.memberId));
    const firstView = !list.querySelector('details');
    const hadFocus = list.contains(document.activeElement);
    list.replaceChildren();
    if (!mealReminderState.items.length) {
      list.append(connectionState('empty', '현재 식사 알림이 없어요.'));
      return;
    }
    const groups = new Map();
    for (const reminder of mealReminderState.items) {
      if (!groups.has(reminder.member_id)) groups.set(reminder.member_id, []);
      groups.get(reminder.member_id).push(reminder);
    }
    for (const [id, reminders] of groups) {
      const member = s.household.members.find(person => person.id === id);
      const group = node('details', undefined, 'meal-reminder-family');
      group.dataset.memberId = id;
      group.open = expanded.has(String(id)) || (firstView && !list.childElementCount);
      const summary = node('summary');
      summary.append(node('strong', member?.name || '가족'), badge(`${reminders.length}건`));
      group.append(summary, ...reminders.map(reminder => mealReminderRow(list, reminder, member)));
      list.append(group);
    }
    if (hadFocus) (list.querySelector('details[open] > summary') || list.querySelector('summary')).focus();
  }

  async function openMealReminderDialog() {
    errorMessage = '';
    errorStatus = 0;
    const list = node('div', undefined, 'meal-reminder-groups');
    list.append(connectionState('loading', '식사 알림을 불러오고 있어요.'));
    const content = node('div', undefined, 'meal-reminder-dialog');
    content.append(list);
    if (s.household.meal_reminder_voice_enabled && window.createReminderVoice) {
      const controls = node('div', undefined, 'meal-reminder-voice');
      const toggle = button(reminderVoiceLabel(), toggleReminderVoice);
      toggle.dataset.reminderVoiceToggle = '1';
      const status = note(reminderVoiceStatus);
      status.id = 'reminder-voice-status';
      status.setAttribute('role', 'status');
      controls.append(toggle, status);
      content.append(controls);
    }
    openDialog('식사 알림', content);
    const refresh = readMealReminders();
    let displayed;
    if (globalThis.KINI_DB_CONTRACT === 'lg_kini_v2') {
      api.mealReminders({ evaluate: false }).then(value => {
        if (mealReminderState.request !== refresh || !list.isConnected) return;
        mealReminderState.items = value.reminders;
        updateMealReminderMenu();
        displayed = JSON.stringify(value.reminders);
        renderMealReminderGroups(list);
        const status = note('새 알림을 확인하고 있어요.');
        status.dataset.reminderRefreshStatus = '1';
        status.setAttribute('role', 'status');
        list.append(status);
      }).catch(() => {});
    }
    try {
      await refresh;
      list.querySelector('[data-reminder-refresh-status]')?.remove();
      if (list.isConnected && !busy && !list.querySelector('.meal-reminder-confirmation') &&
          displayed !== JSON.stringify(mealReminderState.items)) renderMealReminderGroups(list);
    } catch (error) {
      if (!list.isConnected) return;
      if (!s.session) closeDialog();
      else if (displayed !== undefined) {
        list.querySelector('[data-reminder-refresh-status]')?.remove();
        list.append(connectionState('error', error.message), button('알림 다시 확인', openMealReminderDialog));
      } else list.replaceChildren(connectionState('error', error.message), button('다시 확인', openMealReminderDialog));
    }
  }

  function home(root) {
    if (cookingNotice) {
      const notice = node("div", undefined, "pending-cooking-notice");
      notice.setAttribute("role", "status");
      notice.append(node("span", cookingNotice), button("식사 기록하기", async () => {
        const session = s.session;
        await go("report");
        if (current === "report" && s.session === session)
          $(".pending-intakes")?.scrollIntoView({ block: "center" });
      }));
      root.append(notice);
    }
    heading(root, "오늘은 무엇을 먹을까요?", "냉장고 속 재료와 최근 식사 기록을 확인해 보세요.");
    const browse = button("", () => go("recommend"), "home-recommendation-link");
    const image = node("img");
    image.src = "/static/images/ingredients/tomato.webp";
    image.alt = "";
    const copy = node("span", undefined, "home-recommendation-copy");
    copy.append(node("strong", "메뉴 추천"), node("span", "우리 가족과 냉장고 재료에 맞는 메뉴를 확인해 보세요."));
    const arrow = node("span", "›", "home-recommendation-arrow");
    arrow.setAttribute("aria-hidden", "true");
    browse.append(image, copy, arrow);
    root.append(browse);
    if (active() || hasStandaloneGuide()) root.append(button("진행 중인 조리 보기", () => go("cook")));

    const grid = node("div", undefined, "grid-two home-summary");
    root.append(grid);
    const storage = panel(grid, "오래 보관한 재료");
    storageOverview(storage);
    storage.append(button("식재료 확인", () => go("inventory")));

    const purchases = panel(grid, "KINI 맞춤 구매 제안");
    purchases.classList.add("purchase-suggestions");
    purchases.append(note("최근 30일간 자주 쓰고 지금은 다 떨어진 냉장·냉동 재료예요."));
    if (s.purchasesStatus === "error") {
      const retry = button("구매 제안 다시 불러오기", () => {
        refreshHomePurchases();
        render();
      });
      retry.disabled = busy;
      purchases.append(connectionState("error", "구매 제안을 불러오지 못했어요."), retry);
    } else if (!s.purchases) {
      purchases.append(connectionState("loading", "구매 제안을 불러오고 있어요."));
    } else {
      const suggestions = s.purchases.items;
      if (!suggestions.length) {
        purchases.append(connectionState("empty", "냉장·냉동 재료 중 최근 30일에 사용했고 다 떨어진 재료가 없어요."));
      } else {
        const summary = node('div', undefined, 'purchase-suggestion-summary');
        summary.append(node('strong', `${suggestions.length}개 재료`), note('사용 횟수순'));
        const items = node('ul', undefined, 'purchase-suggestion-list');
        const pageSize = 5;
        const pages = Math.ceil(suggestions.length / pageSize);
        const pager = node('nav', undefined, 'recommendation-pager');
        pager.setAttribute('aria-label', '구매 제안 페이지');
        const previous = button('←', () => showPage(purchaseSuggestionPage - 1));
        const next = button('→', () => showPage(purchaseSuggestionPage + 1));
        previous.setAttribute('aria-label', '이전 구매 제안');
        next.setAttribute('aria-label', '다음 구매 제안');
        const pageNumber = note('');
        pageNumber.setAttribute('aria-live', 'polite');
        pager.append(previous, pageNumber, next);

        function suggestionRow(item) {
          const suggestion = node('li', undefined, 'purchase-suggestion-item');
          const details = node('div', undefined, 'purchase-suggestion-details');
          const heading = node('div', undefined, 'purchase-suggestion-heading');
          heading.append(node('h3', formatIngredientName(item.name)), badge(`최근 30일 사용 ${item.use_count}회`));
          details.append(heading, note(`최근 사용 ${item.last_used_at.slice(5, 10).replace('-', '.')}`));
          suggestion.append(ingredientThumbnail(item.thumbnail_url, 48), details);
          return suggestion;
        }

        function showPage(index) {
          purchaseSuggestionPage = Math.max(0, Math.min(index, pages - 1));
          const start = purchaseSuggestionPage * pageSize;
          items.replaceChildren(...suggestions.slice(start, start + pageSize).map(suggestionRow));
          pageNumber.textContent = `${purchaseSuggestionPage + 1} / ${pages}`;
          previous.disabled = busy || purchaseSuggestionPage === 0;
          next.disabled = busy || purchaseSuggestionPage === pages - 1;
        }

        showPage(purchaseSuggestionPage);
        purchases.append(summary, items);
        if (pages > 1) purchases.append(pager);
      }
      const criteria = node('details', undefined, 'purchase-suggestion-criteria');
      criteria.append(node('summary', '집계 기준 및 이용 안내'),
        note(`${s.purchases.start_date} ~ ${s.purchases.end_date} · 사용 횟수순, 같으면 최근 사용순 · 최대 20개`),
        note('냉장·냉동 재료만 집계해요. 잔량이 있거나 수량을 확인하지 못한 재료는 제외해요.'),
        note(s.purchases.notice));
      purchases.append(criteria);
    }
    recentMeals(root);
  }
  let preparationTimer, preparationSession, preparationSelection = '', preparing = false;
  let preparationStarted = 0;
  function scheduleRecommendationPreparation() {
    if (!window.KINI_PREPARE_RECOMMENDATIONS) return;
    // Each successful ranking consumes one worker, even for the same family.
    const selected = current === 'recommend' && s.session && !active() && s.selected.length
      ? JSON.stringify([[...s.selected].sort(), s.result?.request_id]) : '';
    if (preparationSession === s.session && preparationSelection === selected) return;
    clearTimeout(preparationTimer);
    preparationSession = s.session;
    preparationSelection = selected;
    if (!selected || preparing) return;
    preparationTimer = setTimeout(async () => {
      if (busy || current !== 'recommend' || !s.session) {
        preparationSelection = '';
        return; // run() renders again when the foreground action finishes.
      }
      preparing = true;
      const session = s.session;
      preparationStarted = Date.now();
      try {
        if (!await api.prepareRecommendation()) preparationStarted = 0;
      }
      finally {
        preparing = false;
        if (session !== s.session || selected !== preparationSelection) {
          preparationSelection = '';
          scheduleRecommendationPreparation();
        }
      }
    }, 350);
  }

  function requestRecommendation(more, changeSummary = null, draft = null) {
    clearTimeout(preparationTimer);
    stopMenuVoice();
    return run(async () => {
      const minutes = conditions.cook_time_limit_minutes;
      if (!Number.isInteger(minutes) || minutes < 1 || minutes > 240)
        throw Error("조리 제한 시간은 1~240분으로 입력해 주세요.");
      const batched = lgKini || window.KINI_DB_CONTRACT === "lg_kini_v2";
      const pending = api.recommend(draft || conditions, more, batched ? { resultLimit: 30 } : undefined);
      render();
      await pending;
      if (changeSummary !== null && s.result?.request_id &&
          ["recommendations_available", "no_safe_recommendation"].includes(s.result.status)) {
        finishRecommendationChange(changeSummary);
      }
    });
  }

  function recommendation(root) {
    let previewLink;
    if (["127.0.0.1", "localhost", "[::1]"].includes(location.hostname)) {
      previewLink = node("a", "음성 대화 미리보기");
      previewLink.href = `/${isMobile() ? "mobile" : "fridge"}?voice_preview=original#recommend`;
      previewLink.target = "_blank";
      previewLink.rel = "noopener";
      previewLink.setAttribute("aria-label", "음성 대화 미리보기 (새 탭)");
    }
    heading(root, "메뉴 추천", selectedMembersHaveAllergies()
      ? "식사할 가족의 알레르기, 식단 조건, 취향을 반영해요."
      : "식사할 가족의 식단 조건과 취향을 반영해요.", previewLink);
    const picker = panel(root, "식사 대상");
    const pickerHeading = node("div", undefined, "recommendation-picker-heading");
    pickerHeading.append(picker.firstElementChild);
    const members = s.household.members;
    const memberChoices = memberPicker();
    memberChoices.id = "recommendation-member-choices";
    if (members.length) {
      const selectAll = checkbox("전체 선택");
      selectAll.input.id = "recommendation-select-all";
      selectAll.input.setAttribute("aria-controls", memberChoices.id);
      selectAll.input.checked = s.selected.length === members.length;
      selectAll.input.indeterminate = s.selected.length > 0 && !selectAll.input.checked;
      selectAll.input.disabled = busy || active();
      selectAll.input.onchange = async () => {
        stopMenuVoice();
        const next = selectAll.input.checked ? members.map(member => member.id) : [];
        await run(() => api.selectMembers(next));
        $("#recommendation-select-all")?.focus({ preventScroll: true });
      };
      pickerHeading.append(selectAll.wrap);
    }
    const actions = node("div", undefined, "picker-actions");
    const submit = button(s.result?.status === "recommendations_available" ? "다시 추천받기" : "맞춤 메뉴 추천받기",
      () => requestRecommendation(false), "primary");
    submit.disabled = busy || active() || !s.selected.length;
    actions.append(submit, note(`${s.selected.length}명 선택`));
    if (active() || hasStandaloneGuide()) actions.append(button("진행 중인 조리 보기", () => go("cook")));
    picker.append(pickerHeading, memberChoices);

    const options = node("section", undefined, "recommendation-conditions");
    const optionsTitle = node("h3", "추천 조건");
    optionsTitle.id = "recommendation-conditions-title";
    options.setAttribute("aria-labelledby", optionsTitle.id);
    const controls = node("div", undefined, "recommendation-controls");
    const meal = node("fieldset", undefined, "recommendation-meal");
    meal.append(node("legend", "식사 끼니"));
    const mealChoices = node("div", undefined, "meal-choices");
    meal.append(mealChoices);
    meal.disabled = busy || active();
    for (const value of ["breakfast", "lunch", "dinner"]) {
      const choice = node("label");
      const radio = node("input");
      radio.type = "radio";
      radio.name = "recommendation-meal";
      radio.value = value;
      radio.checked = conditions.meal_type === value;
      radio.onchange = () => {
        conditions.meal_type = value;
        updateConditions();
      };
      choice.append(radio, node("span", mealLabels[value]));
      mealChoices.append(choice);
    }
    const time = field("조리 제한 시간 (분)", { type: "number", value: conditions.cook_time_limit_minutes, min: 1, max: 240 });
    const purchase = checkbox("부족한 재료 구매 가능");
    purchase.input.checked = conditions.purchase_allowed;
    const required = field("반드시 포함할 재료 (쉼표로 구분)", { value: conditions.required_ingredients.join(", ") });
    const featured = field("주재료로 원하는 재료 (쉼표로 구분)", { value: (conditions.featured_ingredients || []).join(", ") });
    const results = node("div", undefined, "recommendation-results");
    function updateConditions() {
      stopMenuVoice();
      conditions.cook_time_limit_minutes = Number(time.input.value);
      conditions.purchase_allowed = purchase.input.checked;
      conditions.required_ingredients = required.input.value.split(",").map(value => value.trim()).filter(Boolean);
      conditions.featured_ingredients = featured.input.value.split(",").map(value => value.trim()).filter(Boolean);
      if (!s.result) return;
      api.invalidate();
      submit.textContent = "맞춤 메뉴 추천받기";
      recommendationResult(results);
    }
    for (const f of [time, purchase, required, featured]) {
      f.input.disabled = busy || active();
      f.input.oninput = updateConditions;
    }
    const optionsHeading = node("div", undefined, "recommendation-options-heading");
    optionsHeading.append(optionsTitle, purchase.wrap);
    controls.append(meal, time.wrap, required.wrap, featured.wrap);
    options.append(optionsHeading, controls);
    picker.append(options, actions);
    root.append(results);
    recommendationResult(results);
    for (const [group, { title }] of Object.entries(inventoryRecipeGroups))
      inventoryRecipeSection(root, group, title);
    if (sharedRecipeId) {
      const shared = node("div", undefined, "button-row");
      shared.append(button("공유받은 레시피 보기", () => showPublicRecipe(sharedRecipeId)));
      root.append(shared);
    }
  }

  async function refreshInventoryRecipes() {
    inventoryRecipeLookupStarted = true;
    const pending = api.loadInventoryRecipes();
    const refreshLists = () => $("[data-view=recommend]")
      .querySelectorAll("[data-inventory-recipe-results]").forEach(inventoryRecipeResults);
    refreshLists();
    await pending;
    refreshLists();
  }

  function inventoryRecipeSection(root, group, title) {
    const section = node("details", undefined, "card inventory-recipe-section");
    const body = node("div", undefined, "inventory-recipe-results");
    body.dataset.inventoryRecipeResults = group;
    section.open = openInventoryRecipeGroups.has(group);
    section.append(node("summary", title), body);
    section.ontoggle = () => {
      if (!section.isConnected) return;
      if (section.open) {
        openInventoryRecipeGroups.add(group);
        if (!inventoryRecipeLookupStarted) refreshInventoryRecipes();
      } else {
        openInventoryRecipeGroups.delete(group);
      }
    };
    root.append(section);
    inventoryRecipeResults(body);
  }

  function inventoryRecipeResults(body) {
    body.replaceChildren();
    const { status, data } = s.inventoryRecipes;
    if (!inventoryRecipeLookupStarted || status === "idle" || status === "loading") {
      body.append(connectionState("loading", "레시피의 분량과 재고를 확인하고 있어요."));
      return;
    }
    const retry = button("재고 기준 메뉴 새로고침", refreshInventoryRecipes);
    if (status === "error") {
      body.append(connectionState("error", "재고 기준 메뉴를 불러오지 못했어요."), retry);
      return;
    }
    if (!data.catalog_available) {
      body.append(connectionState("empty", "현재 재고와 비교할 레시피가 없어요."), retry);
      return;
    }
    if (lgKini) body.append(note(selectedMembersHaveAllergies()
      ? "상온 재료는 재고 비교에서 제외해요. 조리 전 전체 재료와 알레르기 조건을 확인해 주세요."
      : "상온 재료는 재고 비교에서 제외해요. 조리 전 전체 재료를 확인해 주세요."));
    const group = body.dataset.inventoryRecipeResults;
    const recipes = data[group];
    body.append(recipes.length ? publicRecipeList(recipes, { fromInventory: true })
      : connectionState("empty", inventoryRecipeGroups[group].empty), retry);
  }

  function appendInventoryRecipeNotes(root, item, { showMatched = true } = {}) {
    const details = node("dl", undefined, "recipe-stock-details");
    const add = (label, value, attention = false) => {
      details.append(node("dt", label, attention ? "recipe-stock-attention" : undefined), node("dd", value));
    };
    const grouped = Array.isArray(item.ambient);
    const unverified = item.unverified.filter(label => label !== "인분·식재료 분량 확인 필요");
    if (showMatched && item.matched.length) {
      const label = item.missing.length || item.unverified.length ? "보유 재료" : "쓸 수 있는 재고";
      add(label, item.matched.map(({ name, needed_g }) =>
        formatIngredientName(name) + " " + ingredientAmount(needed_g)).join(", "));
    }
    const appendMissing = (label, ingredients) => {
      if (ingredients.length) add(label, ingredients.map(({ name, missing_g }) =>
        formatIngredientName(name) + " " + ingredientAmount(missing_g)).join(", "), true);
    };
    if (grouped) {
      appendMissing("냉장 재료 부족", item.missing.filter(ingredient => ingredient.storage_type === "refrigerated"));
      appendMissing("냉동 재료 부족", item.missing.filter(ingredient => ingredient.storage_type === "frozen"));
      if (item.ambient.length) add("상온 재료", item.ambient.map(formatIngredientName).join(", "));
    } else {
      appendMissing("부족한 재료", item.missing);
    }
    if (unverified.length) {
      const labels = grouped ? unverified.map(label => label.replace(/ (식자재 정보|필요량|재고 중량) 확인 필요$/, " ($1)"))
        : unverified;
      add(grouped ? "확인 필요 재료" : "원문 확인", labels.join(", "), true);
    }
    if (details.childElementCount) root.append(details);
  }

  function appendRecipePortionEstimate(root, item) {
    const servings = item.servings;
    if (typeof servings === "number" && Number.isFinite(servings) && servings > 0) {
      const estimated = ["estimated", "needs_review"].includes(item.servings_status);
      root.append(note(`전체 ${estimated ? "약 " : ""}${displayNumber.format(servings)}인분${item.servings_status === "needs_review" ? " · 분량 확인 필요" : ""}`));
    }
    const grams = item.estimated_weight_per_serving_g;
    if (item.weight_estimate_status === "estimated" && typeof grams === "number" && Number.isFinite(grams) && grams > 0) {
      root.append(note(`1인분 예상 중량 약 ${displayNumber.format(grams)}g`));
      root.append(note(item.weight_estimate_basis === "menu_type_assumption"
        ? "메뉴 유형 기준 예측이에요. 실제 재료량과 조리 후 무게는 달라질 수 있어요."
        : "실측값이 아닌 예측값이에요. 재료와 조리 방법에 따라 달라질 수 있어요."));
    }
  }

  function publicRecipeList(items, { fromInventory = false, allergyReview = false } = {}) {
    const list = node("ul", undefined, "receipts public-recipe-list");
    for (const item of items) {
      const row = node("li");
      const preview = node("div", undefined, "public-recipe-preview");
      const thumbnail = node("div", undefined, "public-recipe-thumbnail-frame");
      thumbnail.setAttribute("aria-hidden", "true");
      thumbnail.append(node("span", undefined, "ui-icon icon-menu"));
      appendRecipePhoto(thumbnail, item);
      const content = node("div", undefined, "public-recipe-summary");
      content.append(node("h3", item.name));
      if (fromInventory) appendInventoryRecipeNotes(content, item);
      appendRecipeTimeEstimate(content, item);
      appendRecipePortionEstimate(content, item);
      preview.append(thumbnail, content);
      const label = allergyReview ? "재료 확인" : "조리법 보기";
      const detail = button(label, () => showPublicRecipe(item.external_id, fromInventory ? item : null, { allergyReview }));
      detail.setAttribute("aria-label", `${item.name} ${label}`);
      row.append(preview, detail);
      list.append(row);
    }
    return list;
  }

  async function showPublicRecipe(id, inventoryMatch, { allergyReview = false, metrics = reportNutrients } = {}) {
    stopMenuVoice();
    let item, cookingAvailable;
    await run(async () => {
      ({ item, cooking_available: cookingAvailable } = await api.publicRecipe(id));
    });
    if (!item || !s.session || current !== "recommend") return;

    const content = node("div", undefined, "recipe-detail");
    appendRecipePhoto(content, item, true);
    appendRecipeTimeEstimate(content, item);
    appendRecipePortionEstimate(content, item);
    content.append(node("h3", "영양 정보"));
    publicRecipeNutrition(content, item.nutrition, metrics, item);
    const steps = normalizedRecipeSteps(item.steps);
    content.append(node("h3", "재료"), note(item.ingredients_display_text || item.ingredients_text));
    if (allergyReview) content.append(node("p", "성분표 확인 필요 · 제품 자료를 확인해 주세요. 실제 조리 시에는 사용할 제품의 표시와 교차접촉도 확인해야 합니다.", "inline-warning"));
    if (inventoryMatch) appendInventoryRecipeNotes(content, inventoryMatch);
    const actions = node("div", undefined, "recipe-detail-actions");
    async function inventoryCandidate() {
      const result = await api.recommend(conditions, false, { recipeExternalId: id });
      const candidate = result.recommendations[0] || result.allergy_review_candidates?.[0];
      if (!candidate) {
        const reasons = (result.excluded || []).flatMap(entry => entry.reasons || []);
        throw Error(reasons.join(" · ") || messages[result.status] || "조리를 시작할 수 없어요.");
      }
      return candidate;
    }
    if (inventoryMatch && !allergyReview) {
      if (active() || hasStandaloneGuide()) {
        actions.append(button("진행 중인 조리 보기", () => go("cook"), "primary"));
      } else if (cookingAvailable && item.source === "10000recipe" && window.KINI_DB_CONTRACT === "lg_kini_v2") {
        const prepare = button("재료 확인", async () => {
          let candidate;
          await run(async () => { candidate = await inventoryCandidate(); }, prepare);
          if (!candidate || !content.isConnected || !s.session || current !== "recommend") return;
          s.picked = candidate.recipe_id;
          const detail = node("div", undefined, "recipe-detail");
          const ingredients = recipe(detail, true);
          openDialog(candidate.name, detail);
          if (ingredients) ingredients.open = true;
        }, "primary");
        prepare.disabled = !s.selected.length;
        if (!s.selected.length) actions.append(note("조리할 식사 대상을 메뉴 화면에서 먼저 선택해 주세요."));
        actions.append(prepare);
      } else if (steps.length || cookingAvailable) {
        const confirmed = checkbox(selectedMembersHaveAllergies()
          ? "사용할 재료·분량과 알레르기 조건을 확인했습니다"
          : "사용할 재료와 분량을 확인했습니다");
        const weightFields = (cookingAvailable ? item.missing_cooking_weights || [] : []).map(entry => {
          const input = field(formatIngredientName(entry.name) + " 사용량 (g)", {
            type: "number", min: 0, max: 10000, step: "any",
          });
          input.input.required = !entry.optional;
          input.input.inputMode = "decimal";
          return { ...input, index: entry.line_index, optional: entry.optional };
        });
        const requiredWeights = weightFields.filter(entry => !entry.optional);
        if (requiredWeights.length) {
          const weights = node("div", undefined, "recipe-cooking-weights");
          weights.append(node("h3", "중량 확인이 필요한 재료"), note("이번 조리 전체에 사용할 양을 입력해 주세요. 사용하지 않으면 0을 입력하세요."));
          const fields = node("div", undefined, "scenario-controls");
          fields.append(...requiredWeights.map(field => field.wrap));
          weights.append(fields);
          content.append(weights);
        }
        const optionalWeights = weightFields.filter(entry => entry.optional);
        if (optionalWeights.length) {
          const weights = node("details", undefined, "recipe-optional-weights");
          const fields = node("div", undefined, "scenario-controls");
          fields.append(...optionalWeights.map(field => field.wrap));
          weights.append(node("summary", "재료 사용량 추가 입력 (선택)"),
            note("비워 두면 양 미상으로 기록돼요."), fields);
          content.append(weights);
        }
        const start = button("조리 시작", async () => {
          const guide = { name: item.name, steps, recipeExternalId: id, publicRecipe: item, inventoryMatch };
          if (!cookingAvailable) {
            openCookingGuide(guide);
            return;
          }
          let replacementReview = null;
          await run(async () => {
            const candidate = await inventoryCandidate();
            if (candidate.can_start_cooking === false) {
              replacementReview = candidate;
              return;
            }
            const missingWeights = Object.fromEntries(weightFields
              .filter(({ input }) => input.value !== "")
              .map(({ index, input }) => [index, input.valueAsNumber]));
            const session = await api.startCooking(candidate.recipe_id, confirmed.input.checked, conditions, missingWeights);
            openCookingGuide({ ...guide, cookingSessionId: session.id });
          }, start);
          // Build controls after run() releases busy; newly created dialog
          // buttons are not part of run()'s saved control list.
          if (replacementReview && s.session && current === "recommend") {
            s.picked = replacementReview.recipe_id;
            const detail = node("div", undefined, "recipe-detail");
            recipe(detail, true);
            openDialog(replacementReview.name, detail);
          }
        }, "primary");
        const updateStart = () => {
          start.disabled = !confirmed.input.checked || (cookingAvailable && !s.selected.length)
            || weightFields.some(({ input }) => !input.validity.valid);
        };
        confirmed.input.onchange = updateStart;
        for (const { input } of weightFields) input.oninput = updateStart;
        updateStart();
        if (cookingAvailable && !s.selected.length) {
          actions.append(note("조리할 식사 대상을 메뉴 화면에서 먼저 선택해 주세요."));
        }
        actions.append(confirmed.wrap, start);
      }
    }
    content.append(recipeStepsDisclosure({ steps }));
    if (!lgKini) mealAssistance(content, {catalog_recipe_id:id});
    if (actions.childElementCount) content.append(actions);
    openDialog(item.name, content);
  }

  function normalizedRecipeSteps(steps) {
    return steps.map(step => step.replace(/^\s*\d+(?:\.\s+|\)\s*)/, "").trim());
  }

  function recipeStepList(steps) {
    const list = node("ol", undefined, "cooking-instructions");
    for (const step of steps) list.append(node("li", step));
    return list;
  }

  const recipeGrams = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 2 });
  function recipeIngredientLabel(name, grams) {
    if (!(grams > 0)) return name;
    return `${name} ${grams < 0.01 ? "0.01g 미만" : recipeGrams.format(grams) + "g"}`;
  }

  function recipeOverview(root, text, steps, servings, emptyMessage) {
    const heading = servings ? `재료 · 전체 ${displayNumber.format(servings)}인분 기준` : "재료";
    const ingredients = node("p", text, "recipe-ingredient-text");
    const instructions = normalizedRecipeSteps(steps || []).filter(Boolean);
    root.append(node("h4", heading), ingredients, node("h4", "조리 순서"),
      instructions.length ? recipeStepList(instructions) : note(emptyMessage || "제공된 조리 단계가 없어요."));
    return ingredients;
  }

  function showRecommendedRecipe(root, recipe, participants) {
    const scale = participants > 0 && recipe.servings > 0 ? participants / recipe.servings : null;
    const text = (recipe.ingredients || []).map((line, index) => {
      const mapped = recipe.source_preview?.names?.[index];
      const name = mapped && mapped !== line.name ? `${line.name} (${mapped})` : line.name;
      return scale && line.quantity_g > 0 && name
        ? recipeIngredientLabel(name, line.quantity_g * scale)
        : (scale ? name : line.original_text || name);
    }).filter(Boolean).join(", ");
    recipeOverview(root, text || recipe.ingredients_text || "재료 정보가 없어요.", recipe.steps, scale ? participants : null);
  }

  function recipeStepsDisclosure({ steps, recipeId }) {
    const section = node("details", undefined, "recipe-steps");
    const content = node("div", undefined, "recipe-steps-content");
    let loaded = steps !== undefined;
    let loading = false;
    const showSteps = (entries, message) => {
      content.replaceChildren();
      if (message) content.append(note(message));
      content.append(entries.length ? recipeStepList(entries) : note("제공된 조리 단계가 없어요."));
    };
    if (loaded) showSteps(steps);

    section.addEventListener("toggle", async () => {
      if (!section.open || loaded || loading) return;

      loading = true;
      const status = note("조리 순서를 불러오고 있어요.");
      status.setAttribute("role", "status");
      content.replaceChildren(status);
      try {
        const result = await api.recipeInstructions(recipeId);
        showSteps(normalizedRecipeSteps(result.steps), result.message);
        loaded = true;
      } catch (error) {
        if (error.status === 401) {
          closeDialog();
          render();
        } else {
          status.textContent = "조리 순서를 불러오지 못했어요. 접었다가 다시 열어 주세요.";
        }
      } finally {
        loading = false;
      }
    });
    section.append(node("summary", "조리 순서 확인"), content);
    return section;
  }

  function appendRecipeTimeEstimate(root, item) {
    const minutes = item.estimated_cook_time_minutes;
    if (!Number.isInteger(minutes) || minutes <= 0) return;
    const days = Math.floor(minutes / 1440);
    const hours = Math.floor((minutes % 1440) / 60);
    const remainder = minutes % 60;
    const duration = [days && `${days}일`, hours && `${hours}시간`, remainder && `${remainder}분`]
      .filter(Boolean).join(" ");
    root.append(note(`예상 조리시간 약 ${duration} · 준비·대기 포함`));
  }

  function appendRecipePhoto(root, item, detail = false) {
    if (!item.image_url) return;
    const photo = node("img", undefined, detail ? "public-recipe-photo" : "public-recipe-thumbnail");
    photo.alt = detail ? `${item.name} 완성 사진` : "";
    photo.decoding = "async";
    photo.referrerPolicy = "no-referrer";
    if (!detail) photo.loading = "lazy";
    photo.onerror = () => photo.remove();
    photo.src = item.image_url;
    root.append(photo);
  }

  function publicRecipeNutrition(root, nutrients, metrics = reportNutrients, recipe = {}) {
    const facts = Object.fromEntries(metrics.map(([key]) => [key, nutrients?.[key]])
      .filter(([, row]) => Number.isFinite(row?.amount) && row.amount >= 0 &&
        Number.isFinite(row.basis_amount) && row.basis_amount > 0 && ["serving", "g", "ml"].includes(row.basis_unit)));
    const rows = Object.values(facts);
    if (!rows.length) {
      nutrition(root, null);
      return;
    }
    const basis = ({ basis_amount, basis_unit }) =>
      `${displayNumber.format(basis_amount)}${basis_unit === "serving" ? "인분" : ` ${basis_unit}`} 기준`;
    const sharedBasis = rows.every(row => row.basis_amount === rows[0].basis_amount &&
      row.basis_unit === rows[0].basis_unit);
    const estimated = recipe.nutrition_status === 'estimated';
    const source = estimated ? '재료·분량 기반 추정 영양' : recipe.source === 'mfds_recipe'
      ? '식약처 제공' : recipe.source === '10000recipe' ? '만개의레시피 영양 정보' : '영양 정보';
    root.append(note(sharedBasis ? `${source} · ${basis(rows[0])}` : source));
    if (estimated) root.append(note('레시피 영양은 재료와 분량을 바탕으로 추정한 참고값입니다.'));
    nutrition(root, facts, metrics, (row, unit) =>
      sharedBasis ? formatAmount(row.amount, unit) : `${formatAmount(row.amount, unit)} · ${basis(row)}`);
  }

  function voiceTranscriptBox(id) {
    const box = node("div", undefined, "voice-transcript");
    box.id = id;
    box.hidden = true;
    box.setAttribute("role", "status");
    box.append(node("strong", "음성 인식 결과"), node("p"));
    return box;
  }

  function displayVoiceTranscript(id, text) {
    const box = document.getElementById(id);
    if (!box) return;
    box.hidden = !text;
    box.lastElementChild.textContent = text;
  }

  let bottomVoiceText = "";
  let inventoryVoiceVisible = false;
  const navChat = window.KiniCookingReviewUI.createChat();
  $("#voice-nav-reply").prepend(navChat.list);
  function addVoiceMessage(role, text) {
    navChat.add(role, text);
    updateBottomVoice();
  }
  const voicePhaseLabels = {
    permission: "권한 확인", connecting: "연결 중", listening: "듣는 중",
    transcribing: "인식 중", checking_conditions: "조건 확인", recovering: "요청 확인",
    thinking: "답변 준비", preparing_audio: "재생 준비", speaking: "말하는 중", reminder: "눌러서 답하기",
  };
  function updateBottomVoice(text) {
    if (text !== undefined) bottomVoiceText = text;
    if (!s.session) bottomVoiceText = "";
    const review = current === "cook" && usesCookingReview()
      ? window.KiniCookingReviewUI.voiceState() : null;
    const display = menuVoice.capture?.display ?? review?.display ?? cookingGuide?.voice?.display ?? reminderVoice?.display;
    const engaged = Boolean(s.session && display?.phase && display.phase !== "idle");
    const phase = engaged ? display.phase : null;
    const control = $(".nav-voice");
    const processing = engaged && !["permission", "listening", "speaking", "reminder"].includes(phase);
    control.disabled = !s.session || processing || ((busy || review?.busy) && !engaged);
    control.setAttribute("aria-pressed", String(engaged));
    const label = voicePhaseLabels[phase] || "";
    const indicator = $("#voice-nav-phase");
    if (indicator.textContent !== label) indicator.textContent = label;
    control.dataset.voicePhase = phase || "idle";
    control.title = phase === "speaking" ? "안내를 끊고 말하기"
      : phase === "reminder" ? "마이크를 눌러 식사 알림에 답하기"
      : processing ? menuVoice.label || label
      : engaged ? `${menuVoice.label || label} · 중지` : "눌러서 한 번 말하기";
    const bubble = $("#voice-nav-reply");
    if (!s.session) { navChat.clear(); inventoryVoiceVisible = false; }
    bubble.classList.toggle('inventory-answer', inventoryVoiceVisible);
    const hasChat = engaged && navChat.list.childElementCount > 0;
    navChat.list.hidden = !hasChat;
    bubble.classList.toggle("has-chat", hasChat);
    bubble.hidden = !s.session || (!hasChat && (!bottomVoiceText || (phase === "listening" && bottomVoiceText === "듣는 중")));
    const reply = $("#voice-nav-reply-text");
    const feedback = hasChat ? "" : bottomVoiceText;
    if (reply.textContent !== feedback) reply.textContent = feedback;
  }
  function toggleBottomVoice() {
    if (!s.session || $(".nav-voice").disabled) return;
    if (reminderVoice?.handleMic()) return;
    if (menuVoice.capture) {
      const speaking = menuVoice.capture.display?.phase === "speaking";
      const inventory = menuVoice.kind === 'inventory';
      stopMenuVoice({preserveDialogue:true,preserveTranscript:true});
      if (speaking) inventory ? startInventoryVoice() : toggleMenuVoice();
      else updateBottomVoice("음성 입력을 중지했어요.");
      return;
    }
    if (current === "cook" && usesCookingReview()) {
      window.KiniCookingReviewUI.toggleVoice(); return;
    }
    if (cookingGuide?.voice) {
      if (cookingGuide.voice.display?.phase === "speaking") startCookingVoice(cookingGuide);
      else { stopCookingVoice(); updateBottomVoice("음성 입력을 중지했어요."); }
      return;
    }
    if (!s.session || busy) return;
    reminderVoice?.interrupt();
    if (active() || hasStandaloneGuide()) {
      if (current !== "cook") go("cook");
      if (usesCookingReview()) window.KiniCookingReviewUI.toggleVoice();
      else if (cookingGuide) startCookingVoice(cookingGuide);
      else updateBottomVoice("진행 중인 조리 화면에서 음성 안내를 확인해 주세요.");
      return;
    }
    if (window.KINI_DB_CONTRACT === 'lg_kini_v2' && (current !== 'recommend' ||
        !s.result?.request_id || !['recommendations_available','no_safe_recommendation'].includes(s.result?.status) ||
        (window.KINI_EXTERNAL_DIALOGUE && !s.externalDialogueConsent))) {
      startInventoryVoice();
      return;
    }
    if (current !== "recommend") go("recommend");
    if (!["recommendations_available", "no_safe_recommendation"].includes(s.result?.status) ||
      !s.result?.request_id) {
      updateBottomVoice("식사 대상을 선택하고 메뉴를 먼저 추천받아 주세요. 그 메뉴의 조건을 음성으로 바꿀 수 있어요.");
      return;
    }
    if (lgKini) {
      updateBottomVoice("음성 서비스 연결 대기 중이에요. 메뉴 조건을 직접 입력해 바꿀 수 있어요.");
      return;
    }
    if (pendingMenuTurn()) {
      const session = s.session;
      return run(async () => {
        updateBottomVoice("이전 요청을 확인하고 있어요. 잠시만 기다려 주세요.");
        try {
          await resumeMenuTurn();
          if (session === s.session && current === "recommend" && !active())
            updateBottomVoice("확인했어요. 말씀하시려면 마이크를 눌러 주세요.");
        } catch (error) {
          updateBottomVoice(error.message);
          throw error;
        }
      });
    }
    toggleMenuVoice();
  }

  function updateMenuVoice() {
    updateBottomVoice();
    const status = $("#menu-voice-status");
    if (status) {
      status.hidden = !(menuVoice.message || menuVoice.label);
      status.textContent = menuVoice.message || menuVoice.label;
    }
    displayVoiceTranscript("menu-voice-transcript", menuVoice.transcript);
  }

  function stopMenuVoice({ preserveDialogue = false, preserveTranscript = false } = {}) {
    if (!preserveDialogue) { recommendationConversation.turns=[]; recommendationConversation.answers=[]; navChat.clear(); }
    if (!menuVoice.capture && !menuVoice.message && !menuVoice.transcript) return;
    menuVoice.capture?.stop();
    Object.assign(menuVoice, { capture: null, label: "", message: "", kind: null });
    if (!preserveTranscript) menuVoice.transcript = "";
    updateMenuVoice();
  }

  function menuVoiceError(error, stage) {
    const timedOut = error?.name === 'TimeoutError' || ['request_timeout', 'deadline_exceeded'].includes(error?.code) ||
      error?.status === 504;
    if (error?.name === 'AudioPlaybackError' || stage === 'playing_audio')
      return "안내 소리를 재생하지 못했어요. 음성 버튼을 다시 눌러 주세요. 화면의 변경안은 유지돼요.";
    if (stage === 'preparing_audio')
      return "안내 소리를 준비하지 못했어요. 화면에서 변경 조건을 확인해 주세요.";
    if (["NotAllowedError", "SecurityError", "NotFoundError"].includes(error?.name))
      return "마이크를 사용할 수 없어요. 브라우저 권한을 확인해 주세요.";
    if (stage === 'transcribing' && error?.status !== 413)
      return timedOut ? "음성 인식 시간이 길어졌어요. 다시 말씀해 주세요." : "음성을 인식하지 못했어요. 다시 말씀해 주세요.";
    if (stage === 'checking_conditions' && (timedOut || [429, 503].includes(error?.status)))
      return "조건 확인이 지연됐어요. 기존 메뉴와 변경 조건은 유지돼요. 잠시 후 다시 시도해 주세요.";
    return error instanceof KINIAPI.APIError ? error.message : "음성으로 메뉴를 변경하지 못했어요. 다시 시도해 주세요.";
  }

  function startInventoryVoice() {
    inventoryVoiceVisible = false;
    navChat.clear();
    Object.assign(menuVoice, {kind:'inventory', label:'', message:'', transcript:''});
    menuVoice.capture = window.createCookingVoice({
      transport: turn => api.inventoryByVoice(turn),
      onTranscript: text => addVoiceMessage('user', text),
      onReply: text => { inventoryVoiceVisible = true; addVoiceMessage('assistant', text); },
      onStatus(message, answer, finished, {warning = false} = {}) {
        if (finished) {
          stopMenuVoice({preserveDialogue:true});
          updateBottomVoice([answer, warning || !answer ? message : ''].filter(Boolean).join(' '));
          return;
        }
        menuVoice.label = message;
        updateBottomVoice(answer || message);
      },
      onError(error, stage) {
        stopMenuVoice({preserveDialogue:true});
        updateBottomVoice(stage === 'transcribing' ? menuVoiceError(error, stage) :
          error instanceof KINIAPI.APIError ? error.message : '재고를 확인하지 못했어요. 다시 말씀해 주세요.');
      },
      onUnauthorized() {
        stopMenuVoice();
        api.clearSession();
        errorMessage = '세션이 만료되었어요. 다시 로그인해 주세요.';
        errorStatus = 401;
        render();
      },
    });
    menuVoice.capture.start();
  }

  function toggleMenuVoice() {
    if (window.KINI_EXTERNAL_DIALOGUE && !s.externalDialogueConsent) {
      menuVoice.message='가족 관리의 AI 문맥 해석 동의를 먼저 설정해 주세요.';updateBottomVoice(menuVoice.message);updateMenuVoice();return;
    }
    const transport = window.KiniMenuVoiceApi;
    inventoryVoiceVisible = false;
    let inventoryReply = false;
    menuVoice.message = "";
    menuVoice.transcript = "";
    menuVoice.capture = window.createCookingVoice({
      turnTimeoutMs: 60000,
      async transport(turn) {
        const state = turn.state || {source_request_id:s.result?.request_id,
          prior_turns:[...recommendationConversation.turns],prior_answers:[...(recommendationConversation.answers||[])],pending_conditions:recommendationConversation.draft,
          awaiting_clarification:recommendationConversation.awaitingClarification,
          confirmation_offered:recommendationConversation.confirmationOffered};
        const reply = await api.recommendByVoice(transport, conditions, {...turn,state});
        if (reply.inventoryQuery && !turn.signal.aborted) {
          inventoryReply = true;
          inventoryVoiceVisible = true;
        }
        if (reply.recommendation && !turn.signal.aborted) {
          const next = reply.conditions;
          if (next && ["breakfast", "lunch", "dinner"].includes(next.meal_type)) conditions.meal_type = next.meal_type;
          if (Number.isInteger(next?.cook_time_limit_minutes) &&
              next.cook_time_limit_minutes >= 1 && next.cook_time_limit_minutes <= 240)
            conditions.cook_time_limit_minutes = next.cook_time_limit_minutes;
          if (typeof next?.purchase_allowed === "boolean") conditions.purchase_allowed = next.purchase_allowed;
          if (Array.isArray(next?.excluded_ingredients) && next.excluded_ingredients.every(value => typeof value === "string"))
            conditions.excluded_ingredients = [...next.excluded_ingredients];
          if (Array.isArray(next?.required_ingredients) && next.required_ingredients.every(value => typeof value === "string"))
            conditions.required_ingredients = [...next.required_ingredients];
          if (Array.isArray(next?.featured_ingredients) && next.featured_ingredients.every(value => typeof value === "string"))
            conditions.featured_ingredients = [...next.featured_ingredients];
          if (Array.isArray(next?.nutrition_focus)) conditions.nutrition_focus = [...next.nutrition_focus];
          if (next && Object.hasOwn(next, 'cuisine')) conditions.cuisine = next.cuisine;
          if (next && Object.hasOwn(next, 'desired_menu')) conditions.desired_menu = next.desired_menu;
          if (Array.isArray(next?.ingredient_preferences)) conditions.ingredient_preferences = [...next.ingredient_preferences];
          if (recommendationConversation.draft && recommendationConversation.changeSummary)
            finishRecommendationChange(recommendationConversation.changeSummary);
          render();
        } else if (reply.refinement && !turn.signal.aborted) {
          const draft = reply.state?.pending_conditions || null;
          updateRecommendationDraft(draft, reply.refinement.changed_fields,
            reply.refinement.status === "conditions_proposed");
          Object.assign(recommendationConversation, {requestId:s.result.request_id,
            question:reply.answer || reply.refinement.question || reply.refinement.message,
            turns:reply.state?.prior_turns || [],answers:reply.state?.prior_answers || [],
            confirmationOffered:reply.state?.confirmation_offered!==false,
            awaitingClarification:reply.state?.awaiting_clarification===true});
          render();
        }
        return reply;
      },
      onTranscript(text) {
        addVoiceMessage("user", text);
        if (!showVoiceTranscript) return;
        menuVoice.transcript = text;
        displayVoiceTranscript("menu-voice-transcript", text);
      },
      onReply: text => addVoiceMessage("assistant", text),
      onStatus(message, answer, finished, { warning = false } = {}) {
        menuVoice.message = warning ? message : "";
        updateBottomVoice(warning ? message : answer || message);
        if (finished) {
          stopMenuVoice({ preserveDialogue: true, preserveTranscript: true });
          menuVoice.message = message;
          updateBottomVoice(inventoryReply ? [answer,warning ? message : ''].filter(Boolean).join(' ') : message);
          updateMenuVoice();
          return;
        }
        menuVoice.label = message;
        updateMenuVoice();
      },
      onEnd: () => stopMenuVoice({ preserveTranscript: true }),
      onError(error, stage) {
        stopMenuVoice({ preserveDialogue: true, preserveTranscript: true });
        menuVoice.message = menuVoiceError(error, stage);
        updateBottomVoice(menuVoice.message);
        if (pendingMenuTurn()) render();
        else updateMenuVoice();
      },
      onUnauthorized() {
        stopMenuVoice();
        api.clearSession();
        errorMessage = "세션이 만료되었어요. 다시 로그인해 주세요.";
        errorStatus = 401;
        render();
      },
    });
    menuVoice.capture.start();
  }

  function recommendationResult(root) {
    root.replaceChildren();
    if (pagedRecommendation !== s.result) {
      pagedRecommendation = s.result;
      recommendationPage = 0;
    }
    const recommendations = ["recommendations_available", "no_safe_recommendation"].includes(s.result?.status)
      ? [...(s.result.recommendations || []).filter(r => r.can_start_cooking !== false),
        ...(s.result.allergy_review_candidates || []).filter(r => r.can_start_cooking === false)]
      : [];
    const hasRecommendations = recommendations.length > 0;
    const notice = node("div", undefined, "recommendation-notice");
    root.append(notice);
    const status = node("div", undefined, "scenario-status");
    status.id = "recommendation-status";
    status.setAttribute("role", "status");
    status.dataset.state = s.result?.status || (busy ? "loading" : "neutral");
    status.hidden = hasRecommendations;
    if (!status.hidden)
      status.textContent = s.result?.message || messages[s.result?.status] ||
        (busy ? "추천 요청을 처리하는 중입니다…" : "가족을 선택하면 맞춤 메뉴를 추천받을 수 있어요.");
    notice.append(status);
    notice.hidden = status.hidden;
    if (!s.selected.length) return;
    if (!s.result) {
      Object.assign(recommendationConversation, { requestId: null, turns: [], answers: [], question: "", draft: null, changeSummary: "" });
      return;
    }
    if (!hasRecommendations) {
      status.append(button("다시 요청", () => requestRecommendation(false)));
      recommendationRefinement(root);
      return;
    }
    const names = s.household.members.filter(member => s.selected.includes(member.id)).map(member => member.name);
    const title = node("h2", `맞춤 메뉴 · ${names.join(", ")}`, "section-title");
    const resultSection = root;
    const voiceStatus = node("p", undefined, "inline-warning");
    voiceStatus.id = "menu-voice-status";
    voiceStatus.setAttribute("role", "status");
    voiceStatus.hidden = true;
    resultSection.append(title, voiceStatus);
    if (showVoiceTranscript) resultSection.append(voiceTranscriptBox("menu-voice-transcript"));
    updateMenuVoice();
    const layout = node("div", undefined, "recommendation-card-grid");
    const recipeCard = r => {
      const card = node("article", undefined, "card recipe-option");
      const cardHeading = node("div", undefined, "recommendation-card-heading");
      cardHeading.append(node("h3", r.name),
        badge(r.cook_time_minutes == null ? "조리 시간 확인 필요" : `${r.cook_time_status === "estimated" ? "약 " : ""}${r.cook_time_minutes}분`,
          r.cook_time_minutes == null ? "warning" : "positive"));
      if (r.can_start_cooking === false) {
        card.dataset.testid = "allergy-warning-card";
        cardHeading.append(badge("알레르기 주의 · 원본 조리 불가", "warning"));
      }
      card.append(cardHeading);
      appendRecipePhoto(card, r, true);
      const portion = node("div", undefined, "recommendation-card-portion");
      appendRecipePortionEstimate(portion, r);
      if (portion.childElementCount) card.append(portion);

      const nutrients = node("div", undefined, "recommendation-card-nutrition");
      if (recommendationCardNutrients.some(([key]) => r.nutrition_per_serving?.[key] != null)) {
        nutrients.append(note("1인분 영양"));
      }
      nutrition(nutrients, r.nutrition_per_serving, recommendationCardNutrients, displayNumber.format);
      card.append(nutrients);
      const notices = node("div", undefined, "recommendation-card-notices");
      if (r.can_start_cooking === false) {
        notices.append(note("알레르기 충돌 재료가 있어 원본으로 조리할 수 없어요. 재료를 대체하거나 다른 메뉴를 선택해 주세요."));
      }
      if (r.nutrition_status === "unconfirmed_reference_scenario") notices.append(note(unconfirmedRecipeNutrition));
      if (r.nutrition_status === "estimated") notices.append(note("레시피 영양은 재료와 분량을 바탕으로 추정한 참고값입니다."));
      if (notices.childElementCount) card.append(notices);
      const detail = button("조리법 확인", () => {
        stopMenuVoice();
        if (r.catalog_recipe_id && globalThis.KINI_DB_CONTRACT !== "lg_kini_v2") {
          showPublicRecipe(r.catalog_recipe_id, {external_id:r.catalog_recipe_id, name:r.name,
            matched:[], missing:[], unverified:["현재 가족 수에 맞춘 분량·재료와 제품 성분표 확인 필요"]},
            {allergyReview:r.can_start_cooking===false, metrics:recipeDetailNutrients});
          return;
        }
        api.clearPreCooking?.();
        s.picked = r.recipe_id;
        const detailContent = node("div", undefined, "recipe-detail");
        recipe(detailContent, true);
        openDialog(r.name, detailContent);
      });
      detail.setAttribute("aria-label", `${r.name} 조리법 확인`);
      detail.disabled = busy || active();
      card.append(detail);
      return card;
    };
    if (hasRecommendations) {
      root.append(layout);
      const pageSize = 3;
      const pages = Math.ceil(recommendations.length / pageSize);
      const pager = node("nav", undefined, "recommendation-pager");
      pager.setAttribute("aria-label", "맞춤 메뉴 페이지");
      const previous = button("←", () => showPage(recommendationPage - 1));
      const next = button("→", () => showPage(recommendationPage + 1));
      previous.setAttribute("aria-label", "이전 맞춤 메뉴");
      next.setAttribute("aria-label", "다음 맞춤 메뉴");
      const pageNumber = note("");
      pageNumber.setAttribute("aria-live", "polite");
      pager.append(previous, pageNumber, next);
      function showPage(index) {
        recommendationPage = Math.max(0, Math.min(index, pages - 1));
        const start = recommendationPage * pageSize;
        layout.replaceChildren(...recommendations.slice(start, start + pageSize).map(recipeCard));
        pageNumber.textContent = `${recommendationPage + 1} / ${pages}`;
        previous.disabled = busy || recommendationPage === 0;
        next.disabled = busy || recommendationPage === pages - 1;
      }
      showPage(recommendationPage);
      if (pages > 1) root.append(pager);
      else if (!lgKini && window.KINI_DB_CONTRACT !== "lg_kini_v2") {
        const more = button("같은 조건으로 더 보기", () => requestRecommendation(true));
        more.disabled = busy || active();
        root.append(more);
      }
    }
    recommendationRefinement(root);
  }

  function updateRecommendationDraft(draft, changedFields, showChange = true) {
    const conversation = recommendationConversation;
    const previous = conversation.draft || conditions;
    conversation.draft = draft;
    conversation.changeSummary = "";
    if (!draft || !showChange) return;
    // Refresh on a new proposal after a long conversation, never on an idle timer.
    if (!preparing && Date.now() - preparationStarted >= 35000) preparationSelection = '';

    const focusLabels = {higher_protein:"단백질 늘리기",higher_fiber:"식이섬유 늘리기",lower_sodium:"나트륨 줄이기",lower_carbohydrate:"탄수화물 줄이기"};
    const phrases = {
      cook_time_limit_minutes: draft.cook_time_limit_minutes == null ? "조리 시간 제한 없이" : `조리 시간을 ${draft.cook_time_limit_minutes}분으로`,
      cuisine: draft.cuisine ? `${{korean:'한식',western:'양식',chinese:'중식',japanese:'일식',other:'기타'}[draft.cuisine]} 위주로` : '음식 유형 제한 없이',
      desired_menu: draft.desired_menu ? `${draft.desired_menu} 메뉴로` : '메뉴 지정 없이',
      ranking_preferences: draft.ranking_preferences?.length ? `${KINIAPI.preferenceSummary(draft)} 우선으로` : '이번 취향 조건 없이',
      purchase_allowed: draft.purchase_allowed ? "부족한 재료는 살 수 있게" : "집에 있는 재료만 쓰도록",
      required_ingredients: draft.required_ingredients?.length ? `${draft.required_ingredients.join(", ")} 필수 포함으로` : "필수 재료 지정 없이",
      featured_ingredients: draft.featured_ingredients?.length ? `${draft.featured_ingredients.join(", ")} 중심 메뉴로` : "주재료 지정 없이",
      excluded_ingredients: draft.excluded_ingredients?.length ? `${draft.excluded_ingredients.join(", ")} 없이 만드는 메뉴로` : "제외 재료 지정 없이",
      nutrition_focus: draft.nutrition_focus?.length ? `영양 조건을 ${draft.nutrition_focus.map(key => focusLabels[key]).join(" · ")}로` : "기존 영양 기준으로",
    };
    const fields = changedFields ?? Object.keys(phrases).filter(key =>
      Object.hasOwn(draft, key) && JSON.stringify(draft[key]) !== JSON.stringify(previous[key]));
    const sameIngredients = draft.featured_ingredients?.length && fields.includes("featured_ingredients") &&
      JSON.stringify(draft.featured_ingredients) === JSON.stringify(draft.required_ingredients);
    conversation.changeSummary = Object.keys(phrases)
      .filter(key => fields.includes(key) && !(key === "required_ingredients" && sameIngredients))
      .map(key => phrases[key]).join(", ");
  }

  function finishRecommendationChange(changeSummary) {
    const noMatches = s.result?.status === "no_safe_recommendation";
    Object.assign(recommendationConversation, {
      requestId: s.result.request_id, turns: [], answers: [], draft: null, changeSummary,
      question: noMatches
        ? (s.result.allergy_review_candidates?.length
          ? "바로 조리할 수 있는 메뉴가 없어요. 알레르기 주의 메뉴의 대체안을 검토하거나 조건을 조정해 주세요."
          : "변경한 조건에 맞는 메뉴를 찾지 못했어요. 조건을 조정해 다시 요청할 수 있어요.")
        : "확인한 조건으로 다시 추천했어요.", awaitingClarification: false,
    });
  }

  function pendingMenuTurn() {
    const stored = s.recommendationConversation;
    return stored?.source_request_id === s.result?.request_id && stored?.pending;
  }

  function applyStoredMenu(reply) {
    for (const key of ['meal_type','cook_time_limit_minutes','purchase_allowed','required_ingredients',
      'featured_ingredients','excluded_ingredients','nutrition_focus','cuisine','desired_menu','ingredient_preferences'])
      if (Object.hasOwn(reply.conditions,key)) conditions[key]=reply.conditions[key];
    finishRecommendationChange(recommendationConversation.changeSummary);
  }

  async function resumeMenuTurn() {
    const value = await api.recoverRecommendationConversation();
    if (!value) return;
    if (value.recommendation) {
      applyStoredMenu(value);
      return;
    }
    const proposed = value.action === 'refine' && value.status === 'conditions_proposed';
    updateRecommendationDraft(proposed ? value.conditions : null, value.changed_fields, proposed);
    recommendationConversation.question = value.answer;
    recommendationConversation.awaitingClarification = value.status === 'clarification_required';
  }

  function recommendationRefinement(root) {
    if (!s.result?.request_id) return;
    const conversation = recommendationConversation;
    if (conversation.requestId !== s.result.request_id)
      Object.assign(conversation, { requestId: s.result.request_id, turns: [], answers: [], question: "", draft: null, changeSummary: "", awaitingClarification:false });
    const box = panel(root, "KINI와 이야기하며 메뉴 바꾸기");
    if (window.KINI_EXTERNAL_DIALOGUE) {
      box.append(note('말씀하거나 입력한 문장, 최근 대화와 추천 조건을 OpenAI에 전달해 의도를 해석합니다. 원본 음성과 DB의 가족 프로필은 첨부하지 않지만, 직접 말씀한 개인정보는 텍스트에 포함될 수 있어요.'));
      box.append(note(s.externalDialogueConsent
        ? '프로필에서 저장한 AI 문맥 해석 동의를 사용합니다.'
        : '사용하려면 가족 관리에서 AI 문맥 해석 동의를 먼저 설정해 주세요.'));
    }
    if (window.KINI_VOICE_TEXT_STORAGE) {
      box.append(note('조건을 처음 입력하거나 음성이 인식되면 대화 기록을 자동으로 저장하고, 입력·인식 문장, KINI 답변과 조건 변경안을 30일 보관합니다. 원본 음성은 저장하지 않아요. 대화 삭제는 확정 추천을 삭제하지 않으며, 새로고침하면 미확정 변경안은 자동 복구되지 않아요.'));
      const stored=s.recommendationConversation?.source_request_id===s.result.request_id ? s.recommendationConversation : null;
      if (stored && ['start_unknown','stale','ended'].includes(stored.status)) {
        const retry=button(stored.status==='start_unknown' ? '같은 대화 저장 시작 요청 다시 확인' : '새 저장 대화로 다시 시작',()=>run(async()=>{
          stopMenuVoice();
          await api.startRecommendationConversation();
          Object.assign(conversation,{draft:null,changeSummary:"",turns:[],answers:[],question:'저장 대화를 준비했어요. 조건을 다시 입력해 주세요.',awaitingClarification:false});
        }));
        retry.disabled=busy||active();box.append(retry);
      } else box.append(note(stored?.pending ? '마이크를 누르거나 조건을 입력하면 이전 요청을 먼저 확인해요.' :
        stored?.status==='starting' ? '대화 기록 저장을 준비하고 있어요.' :
        stored?.status==='active' ? '대화 기록 자동 저장 중' : '다음 조건 입력부터 대화 기록이 자동으로 저장됩니다.'));
      if (stored?.status==='unresolved') updateRecommendationDraft(null);
      box.append(button('저장한 대화 이력 조회',()=>run(()=>api.conversationHistory())));
      const history=s.conversationHistory;
      if (history?.sessions) {
        for (const item of history.sessions) box.append(button(`${item.started_at} · ${item.status} · 대화 보기`,
          ()=>run(()=>api.conversationHistory(item.id))));
        if (history.offset>0) box.append(button('이전 대화 목록',()=>run(()=>api.conversationHistory(undefined,{offset:Math.max(0,history.offset-30)}))));
        if (history.has_more && history.sessions.length) box.append(button('다음 대화 목록',()=>run(()=>api.conversationHistory(undefined,{offset:history.offset+history.sessions.length}))));
      } else if (history?.session_id) {
        const old=panel(box,'저장한 대화 — 조회로 재추천하지 않아요');
        for (const message of history.messages || []) old.append(note(`${message.role==='user' ? '나':'KINI'}: ${message.content}`));
        for (const turn of history.turns || []) if (turn.action==='confirm') {
          old.append(note(`추천 처리 상태: ${turn.execution_status}${turn.result_request_id ? ' · 추천 결과 저장됨':''}`));
          if (turn.result_request_id) old.append(button('이 대화의 저장 추천 조회',()=>run(()=>api.conversationRecommendation(turn.result_request_id))));
        }
        if (history.result) {
          for (const item of history.result.recommendations || []) old.append(note(`저장 추천: ${item.name}`));
          if (!history.result.recommendations?.length) old.append(note('저장된 추천 후보가 없거나 현재 자료 기준으로 유효하지 않아요.'));
        }
        if (history.pageCursors?.length) old.append(button('이전 발화',()=>run(()=>api.conversationHistory(history.session_id,{afterRevision:history.pageCursors.at(-1)}))));
        if (history.has_more && history.turns?.length) old.append(button('다음 발화',()=>run(()=>api.conversationHistory(history.session_id,{afterRevision:history.turns.at(-1).revision}))));
        old.append(button('대화 목록으로',()=>run(()=>api.conversationHistory(undefined,{offset:history.list_offset || 0}))));
        old.append(button('이 대화 기록 삭제',()=>run(()=>api.deleteRecommendationConversation(history.session_id))));
      }
    }
    if (!conversation.changeSummary || s.result?.status === 'no_safe_recommendation') box.append(note(conversation.question || (lgKini
      ? "바꾸고 싶은 메뉴 조건을 직접 입력해 주세요."
      : "마이크를 한 번 누르고 말씀해 주세요. 다시 누르면 안내를 끊고 바로 말할 수 있어요.")));
    const fallback = node('details');
    fallback.append(node('summary','직접 입력해서 바꾸기'));
    const text = field("바꾸고 싶은 점", { value: conversation.unsent || "", placeholder: "예: 20분 안에, 두부는 꼭 넣고 식이섬유가 많은 메뉴로" });
    if (conversation.unsent) {
      fallback.open = true;
      conversation.unsent = "";
    }
    text.input.maxLength = 1000;
    const ask = button("KINI와 조건 조정", () => run(async () => {
      stopMenuVoice({preserveDialogue:true});
      if (!text.input.value.trim()) throw Error("바꾸고 싶은 점을 입력해 주세요.");
      const utterance = text.input.value.trim();
      if (pendingMenuTurn()) {
        ask.textContent = "이전 요청 확인 중…";
        const session = s.session, source = s.result;
        try { await resumeMenuTurn(); }
        catch (error) {
          if (s.session === session && s.result === source && current === 'recommend') conversation.unsent = utterance;
          throw error;
        }
      }
      ask.textContent = "조건 확인 중…";
      const reply = await api.refineRecommendation(utterance, conversation.turns,{pendingConditions:conversation.draft,
        onStage:stage=>{ ask.textContent=stage==='recovering' ? "이전 요청 확인 중…" : "조건 확인 중…"; },
        priorAnswers:conversation.answers||[],awaitingClarification:conversation.awaitingClarification,applyConfirmation:true});
      if (reply.recommendation) {
        applyStoredMenu(reply);
        return;
      }
      if (reply.action==='cancel') {
        Object.assign(conversation,{turns:[],answers:[],draft:null,changeSummary:"",question:reply.question,awaitingClarification:false});return;
      }
      conversation.answers=[...(conversation.answers||[]),String(reply.question||reply.message||'').slice(0,500)].slice(-4);
      conversation.turns = [...conversation.turns, utterance].slice(-4);
      conversation.question = reply.question || reply.message;
      const proposed = reply.status === "conditions_proposed";
      updateRecommendationDraft(proposed ? reply.conditions : conversation.draft, reply.changed_fields, proposed);
      conversation.awaitingClarification = reply.status === 'clarification_required';
      conversation.confirmationOffered=reply.status==='conditions_proposed' && reply.action!=='hold';
    }));
    text.input.disabled = ask.disabled = busy || active() || Boolean(window.KINI_EXTERNAL_DIALOGUE && !s.externalDialogueConsent);
    fallback.append(text.wrap,ask);
    box.append(fallback);
    if (conversation.changeSummary) {
      const noMatches = s.result?.status === 'no_safe_recommendation' && !conversation.draft;
      const message = noMatches ? `시도한 변경 조건: ${conversation.changeSummary}` :
        `${conversation.changeSummary} ${conversation.draft ? "바꿀게요." : "바꿨어요."}`;
      const feedback = node("p", message, `${noMatches ? "inline-warning" : "inline-success"} recommendation-change-feedback`);
      feedback.setAttribute("role", "status");
      box.append(feedback);
    }
    if (conversation.draft) {
      const draft = conversation.draft;
      const { changeSummary } = conversation;
      const apply = button("이 조건으로 다시 추천", () => {
        stopMenuVoice();
        if (s.recommendationConversation) return run(async()=>{
          const reply=await api.confirmRecommendationConversation({onStage:stage=>{
            apply.textContent=stage==='recovering' ? "이전 요청 확인 중…" : "추천 중…";
          }});
          applyStoredMenu(reply);
        });
        for (const key of ["cook_time_limit_minutes", "purchase_allowed", "required_ingredients", "excluded_ingredients", "nutrition_focus", "cuisine", "desired_menu", "ingredient_preferences"])
          conditions[key] = draft[key];
        conditions.featured_ingredients = [...(draft.featured_ingredients || [])];
        conversation.turns = [];
        conversation.draft = null;
        return requestRecommendation(false, changeSummary, draft);
      });
      apply.disabled = busy || active() || conversation.awaitingClarification || Boolean(s.recommendationConversation &&
        (s.recommendationConversation.status!=='active' || s.recommendationConversation.pending || !s.recommendationConversation.proposal));
      box.append(apply);
    }
  }

  function recipeStartNote(checks) {
    if (!selectedMembersHaveAllergies()) return note("재료와 분량을 확인한 뒤 시작해 주세요.");
    if (!checks?.length) return note("재료와 분량, 알레르기 조건을 확인한 뒤 시작해 주세요.");
    return node("p", `${checks.join("·")}에 들어가는 성분은 제품마다 달라요. 사용 전 포장의 원재료와 알레르기·혼입 표시를 확인해 주세요.`, "inline-warning");
  }

  function recipe(root, inDialog = false) {
    const r = selectedRecipe();
    const revised = globalThis.KINI_DB_CONTRACT === "lg_kini_v2";
    if (!inDialog) heading(root, r?.name || "추천 메뉴를 먼저 선택하세요", "조리 시작 전 재료·품질을 확인하세요.");
    if (!r) {
      root.append(button("추천으로 이동", () => go("recommend")));
      return;
    }
    if (inDialog || isMobile()) appendRecipePhoto(root, r, true);
    const hasQuantities = Boolean(r.inventory_usage?.length);
    const p = panel(root, hasQuantities ? "이번 참여자 기준 필요량" : "조리 정보");
    for (const i of r.inventory_usage || [])
      p.append(
        note(`${formatIngredientName(i.ingredient)}: 필요 ${ingredientAmount(i.needed_g)} / 보유 ${ingredientAmount(i.available_g)}`),
      );
    if (hasQuantities) p.append(note("이번 식사에 필요한 재료량입니다. 조리 중 재료를 변경하면 총 조리량을 다시 확인할 수 있어요."));
    const nutritionSummary = node("div", undefined, "recipe-nutrition");
    nutritionSummary.append(note(r.nutrition_status === "estimated" ? "재료·분량 기준 · 1인분 영양" : "원본 레시피 · 1인분 영양"));
    nutrition(nutritionSummary, r.nutrition_per_serving ?? {}, recipeDetailNutrients);
    p.append(nutritionSummary);
    if (!revised) mealAssistance(p, {recipe_id:r.recipe_id});
    for (const advice of r.cooking_guidance || []) p.append(note(advice.message));
    if (revised) {
      if (r.nutrition_status === "unconfirmed_reference_scenario") p.append(note(unconfirmedRecipeNutrition));
      if (r.nutrition_status === "estimated") p.append(note("레시피의 재료와 분량으로 계산했어요. 재료나 사용량을 바꾸면 영양값도 달라져요."));
      if (selectedMembersHaveAllergies() && !r.source_preview?.label_checks?.length && r.can_start_cooking !== false && !globalThis.KINI_DEMO_ALLOW_UNVERIFIED_COMPOSITION)
        p.append(note("실제 사용할 제품의 알레르기 성분표와 교차접촉 표시를 확인해 주세요."));
    } else {
      quality(p, r);
    }
    if (!revised) p.append(recipeStepsDisclosure({ recipeId: r.recipe_id }));
    else if (hasStandaloneGuide() || r.can_start_cooking === false) {
      const ingredients = node("details", undefined, "recipe-ingredients");
      const content = node("div", undefined, "recipe-ingredient-list");
      showRecommendedRecipe(content, r);
      ingredients.append(node("summary", "재료와 조리 순서"), content);
      p.append(ingredients);
    }
    if (hasStandaloneGuide()) {
      p.append(button("진행 중인 조리 보기", () => go("cook")));
      return;
    }
    if (r.can_start_cooking === false) {
      preCookingReplacement(p, r, inDialog);
      return;
    }
    const startRecipe = async (confirmed, preparation) => {
      let session;
      try {
        session = await api.startCooking(r.recipe_id, confirmed, conditions, preparation ? {preparation} : null);
      } catch (error) {
        if (s.result?.status === "stale_unvalidated") closeDialog();
        throw error;
      }
      closeDialog();
      const steps = Array.isArray(session.steps) ? normalizedRecipeSteps(session.steps) : [];
      const guide = { name: r.name, image_url: r.image_url, steps, stepsMessage: steps.length ? "" : "조리 순서를 확인하고 있어요.", cookingSessionId: session.id };
      openCookingGuide(guide);
      if (!steps.length) loadCookingGuideSteps(guide, r.recipe_id);
    };

    if (revised) {
      const ingredients = node("details", undefined, "recipe-ingredients");
      const list = node("div", undefined, "recipe-ingredient-list");
      ingredients.append(node("summary", "재료와 조리 순서"), list);
      p.append(ingredients);
      const preview = r.ingredients?.length && r.steps?.length;
      if (preview) showRecommendedRecipe(list, r, s.result?.participant_ids?.length);
      const footer = node("div", undefined, "recipe-detail-actions recipe-start-actions");
      root.append(footer);
      const status = note("");
      status.setAttribute("role", "status");
      const pending = button("이 재료로 조리 시작", null, "primary");
      pending.disabled = true;
      const retry = button("다시 확인", () => inspect());
      const result = s.result, session = s.session;
      const currentRecipe = () => root.isConnected && s.result === result && s.session === session && s.picked === r.recipe_id;
      async function inspect(changed = false) {
        recipeInspection?.controller.abort();
        const controller = new AbortController();
        recipeInspection = {root, controller};
        const live = () => !controller.signal.aborted && currentRecipe();
        footer.replaceChildren(status, pending);
        status.textContent = preview ? "추천 당시의 레시피예요. 최신 재료와 분량을 확인하고 있어요." : "재료와 조리 순서를 확인하고 있어요.";
        if (!preview) list.replaceChildren(note("재료와 조리 순서를 불러오고 있어요."));
        try {
          for (let attempt = 0; attempt < 2; attempt++) {
            try {
              const inspected = await api.recipePreparation(r.recipe_id, {target:"source", action:"inspect"}, {signal:controller.signal});
              if (!live()) return;
              await showRecipePreparation(list, r.recipe_id, { inspected, footer, onStart:startRecipe, steps:r.steps });
              if (changed && live()) {
                ingredients.open = true;
                footer.prepend(note("추천 이후 정보가 바뀌었어요. 최신 재료와 분량을 다시 확인해 주세요."));
              }
              return;
            } catch (error) {
              if (controller.signal.aborted || !root.isConnected) return;
              if (error.status === 401 && !s.session) {
                closeDialog();
                render();
                return;
              }
              if (!live()) return;
              const transient = [0, 408, 502, 503, 504].includes(error.status);
              if (transient && !attempt) {
                status.textContent = "응답이 늦어 재료와 분량을 한 번 더 확인하고 있어요.";
                await new Promise(resolve => setTimeout(resolve, 600));
                if (!live()) return;
                continue;
              }
              if (!preview) list.replaceChildren();
              status.textContent = transient ? "재료 확인이 지연됐어요. 다시 확인해 주세요."
                : "재료와 분량을 확인하지 못했어요. 다시 확인하거나 새로 추천받아 주세요.";
              footer.replaceChildren(status, retry, pending);
              return;
            }
          }
        } finally {
          if (recipeInspection?.controller === controller) recipeInspection = null;
        }
      }
      // Fresh originals carry their checked quantities. The POST rechecks under lock.
      const ready = r.source_preview;
      if (preview && r.servings > 0 && result.participant_ids?.length &&
          ready?.names?.length === r.ingredients.length && /^[a-f0-9]{64}$/.test(ready.snapshot)) {
        const submit = button("이 재료로 조리 시작", () => run(async () => {
          if (!currentRecipe() || active()) return;
          try {
            await startRecipe(true, {confirmed:true, source_preview:ready.snapshot});
          } catch (error) {
            if (error.code !== "preparation_refresh_required" || !currentRecipe()) throw error;
            await inspect(true);
          }
        }, submit), "primary");
        footer.append(recipeStartNote(ready.label_checks), submit);
      } else {
        inspect();
      }
      return ingredients;
    }

    const confirm = checkbox("실제 재료·분량 및 데이터 품질을 확인했습니다");
    const start = button("조리 시작", () => run(() => startRecipe(confirm.input.checked)), "primary");
    const updateStart = () => { start.disabled = active() || !confirm.input.checked; };
    confirm.input.onchange = updateStart;
    updateStart();
    const actions = node("div", undefined, "recipe-detail-actions");
    actions.append(confirm.wrap, start);
    p.append(actions);
  }
  async function showRecipePreparation(root, recipeId, {target='source',selectionToken=null,onConfirm,onStart,steps,inspected,footer}={}) {
    const formResult=inspected ?? await api.recipePreparation(recipeId,{target,action:'inspect',...(selectionToken?{selection_token:selectionToken}:{})});
    const form=formResult.preparation;
    const simple = target === 'source';
    const servingsValue = form.planned_servings;
    if (!form.lines?.length || !Number.isFinite(servingsValue) || servingsValue <= 0)
      throw Error("조리할 재료와 인분을 확인할 수 없어요.");
    root.replaceChildren();
    const servings = simple ? null : field('이번 재료량으로 조리할 인분',{type:'number',min:0.1,step:0.1,value:servingsValue});
    const servingCount = () => simple ? servingsValue : Number(servings.input.value);
    const nutritionNote = note('레시피와 같은 재료·분량 비율이라 원본 레시피 영양값을 사용해요.');
    const ingredientText = simple ? recipeOverview(root, "", form.steps?.length ? form.steps : steps, servingsValue) : null;
    if (!simple) root.append(node('h3','실제 사용할 재료와 인분 확인'),
      note('제안된 값은 확인 전 초안입니다. 실제 사용할 식품과 전체 사용 중량(g)을 확인해 주세요.'),
      servings.wrap, nutritionNote);
    const entries=[];
    const usesRecipeIngredients = () => form.published_nutrition_available &&
      entries.every(({ row, item, food }) => item.value === row.ingredient_id && !food.value);
    const needsFood = ({ row, item }) => {
      const option = row.ingredient_options.find(option => option.ingredient_id === item.value);
      return option?.nutrition_selection_required &&
        !(option.use_recipe_water_nutrition && usesRecipeIngredients());
    };
    const usesPublishedNutrition = count => usesRecipeIngredients() && count > 0 &&
      entries.every(({ row, amount }) =>
        row.quantity_g > 0 && Math.abs(amount() - row.quantity_g * (count / form.recipe_servings)) <= 1e-6);
    const refreshFoodSelection = () => {
      const published = usesPublishedNutrition(servingCount());
      nutritionNote.hidden = !published;
      for (const entry of entries) {
        entry.choose.hidden = published || !needsFood(entry);
        if (simple) entry.card.hidden = !entry.needsInput && entry.choose.hidden && entry.food.hidden;
      }
      if (simple) ingredientText.textContent = entries.map(({ row, item, amount }) => {
        const selected = item.value && item.selectedOptions[0]?.textContent;
        const name = selected && selected !== row.name ? `${row.name} (${selected})` : row.name;
        return recipeIngredientLabel(name, amount());
      }).join(", ");
    };
    if (servings) servings.input.oninput = refreshFoodSelection;
    for (const row of form.lines) {
      const card = node('div', undefined, simple ? 'recipe-ingredient' : 'options');
      const mapped = row.ingredient_options.find(option => option.ingredient_id === row.ingredient_id);
      card.append(node('span', row.name));
      const item = node('select');
      item.setAttribute('aria-label', `${row.name} 식자재`);
      if (!mapped) {
        const empty = node('option','식자재를 선택해 주세요');
        empty.value = '';
        item.append(empty);
      }
      for (const option of row.ingredient_options) {
        const choice = node('option',option.name);
        choice.value = option.ingredient_id;
        item.append(choice);
      }
      if (mapped) item.value = mapped.ingredient_id;
      if (!row.ingredient_options.length) card.append(note('연결된 식자재가 없어 조리를 시작할 수 없어요.'));
      else if (!simple || !mapped) card.append(item);
      const suggested = row.quantity_g > 0 && form.recipe_servings > 0
        ? row.quantity_g * servingsValue / form.recipe_servings : null;
      let amount = () => suggested;
      if (!simple || !suggested) {
        if (row.quantity_basis) card.append(note(row.quantity_basis));
        const weight = field(`${row.name} 전체 사용량(g)`, {type:'number',min:0.01,step:'any',value:suggested ?? ''});
        amount = () => weight.input.valueAsNumber;
        weight.input.oninput = refreshFoodSelection;
        card.append(weight.wrap);
      }
      const food=node('select');food.setAttribute('aria-label',`${row.name} 실제 식품`);food.hidden=true;
      const entry={row,item,amount,food,options:[],card,needsInput:!mapped || !suggested};
      const choose=button('실제 식품 영양 항목 선택', async () => {
        await run(async () => {
          const result=await api.recipePreparation(recipeId,{target,action:'foods',line_index:row.line_index,ingredient_id:item.value,
            ...(selectionToken?{selection_token:selectionToken}:{})});
          entry.options=result.options;food.replaceChildren(node('option','실제 식품을 선택해 주세요'));food.firstChild.value='';
          for(const option of result.options){const nodeOption=node('option',option.name);nodeOption.value=option.food_id+'|'+option.release_id;food.append(nodeOption);}
          food.hidden=false;
          if(!result.options.length)card.append(note('확인 가능한 g 기준 영양 항목이 없어요.'));
        }, choose);
        refreshFoodSelection();
      }, 'outline');
      entry.choose = choose;
      entries.push(entry);
      choose.disabled=false;
      item.onchange=()=>{entry.options=[];food.hidden=true;food.replaceChildren();refreshFoodSelection();};
      food.onchange = refreshFoodSelection;
      card.append(choose,food);root.append(card);
    }
    refreshFoodSelection();
    const confirmed = simple ? null : checkbox('실제 식품의 종류·가식부·생것/익힌 형태·전체 중량·인분을 확인했습니다');
    const submitPreparation = async () => {
      if (confirmed && !confirmed.input.checked) throw Error('실제 식품과 분량을 확인해 주세요.');
      const count = servingCount();
      if (!Number.isFinite(count) || count <= 0) throw Error('이번에 조리할 인분을 확인해 주세요.');
      const published = usesPublishedNutrition(count);
      const lines=entries.map(({row,item,amount,food,options})=>{
        const quantity=amount(),selected=options.find(o=>o.food_id+'|'+o.release_id===food.value);
        if(!item.value || !Number.isFinite(quantity) || quantity<=0)throw Error('모든 재료의 식품과 실제 중량을 확인해 주세요.');
        if (!published && needsFood({ row, item }) && !selected)
          throw Error(`${row.name}의 실제 식품 영양 항목을 선택해 주세요.`);
        return {line_index:row.line_index,ingredient_id:item.value,quantity_g:quantity,
            ...(selected?{food_id:selected.food_id,food_release_id:selected.release_id,
              food_identity_confirmed:true}: {})};
      });
      const confirmation = {snapshot:form.snapshot,confirmed:true,recipe_servings:count,planned_servings:count,lines};
      if (simple) {
        if (root.isConnected && !active()) return onStart(true, confirmation);
        return;
      }
      const result=await api.recipePreparation(recipeId,{target,action:'confirm',selection_token:selectionToken,confirmation});
      return onConfirm(result);
    };
    const actions = footer || node("div", undefined, "recipe-detail-actions");
    actions.replaceChildren();
    const submit = button(simple ? "이 재료로 조리 시작" : "이 재료와 분량으로 확인",
      () => run(submitPreparation, submit), "primary");
    if (simple) {
      const unavailable = form.lines.some(row => !row.ingredient_options.length);
      if (entries.some(entry => !entry.card.hidden)) root.closest("details").open = true;
      actions.append(unavailable ? note("연결된 식품이 없는 재료가 있어요. 다른 메뉴를 선택해 주세요.")
        : recipeStartNote(form.label_checks));
      submit.disabled = active() || unavailable;
    } else {
      actions.append(confirmed.wrap);
      submit.disabled = true;
      confirmed.input.onchange = () => { submit.disabled = !confirmed.input.checked; };
    }
    actions.append(submit);
    if (!footer) root.append(actions);
  }
  function preCookingReplacement(root, recipe, inDialog) {
    root.append(note("참여 가족의 알레르기와 충돌하는 재료가 있어요. 재료를 대체하거나 다른 메뉴를 선택해 주세요."));
    const controls=node("div",undefined,"actions"), output=node("div");
    const other=button("다른 메뉴 선택하기",()=>{
      api.clearPreCooking(); s.picked=null;
      if(inDialog) closeDialog();
      go("recommend");
    },"outline");
    const replace=button("재료를 대체하기",()=>run(async()=>{
      const prepared={recipe};
      await (async()=>{
      recipe.ingredients=prepared.recipe.ingredients;
      output.replaceChildren();
      const source=node("select"); source.setAttribute("aria-label","대체할 재료");
      for(const ingredient of recipe.ingredients || []) {
        if(!ingredient.ingredient_id) continue;
        const option=node("option",ingredient.name);option.value=ingredient.ingredient_id;
        source.append(option);
      }
      const conflict=(recipe.ingredients || []).find(i=>(recipe.allergen_conflicts || []).some(t=>(i.name || "").includes(t)));
      if(conflict) source.value=conflict.ingredient_id;
      const candidates=node("div");
      source.onchange=()=>{api.clearPreCooking(true); candidates.replaceChildren();};
      const search=button("대체 재료 찾기",()=>run(async()=>{
        search.disabled=true;
        try {
          const result=await api.preCookingCandidates(recipe.recipe_id,source.value);
          const showCandidates=result=>{
            candidates.replaceChildren();
            if(result.status==='food_identity_required') {
              showFoodQuestions(candidates,result,async foodChoices=>{
                showCandidates(await api.preCookingCandidates(recipe.recipe_id,source.value,{foodChoices,resume:result}));
              });return;
            }
            if(!result.candidates.length) candidates.append(note(result.message));
            for(const item of result.candidates) {
              const pick=button(item.name,()=>run(async()=>{
                await openReplacementPlan(candidates,recipe,item,inDialog);
              }));
              pick.disabled=false;candidates.append(pick);
            }
          };
          showCandidates(result);
        } finally {search.disabled=false;}
      }),"primary");
      search.disabled=false;output.append(source,search,candidates);
      })();
    }),"primary");
    controls.append(replace,other); root.append(controls,output);
  }
  function showFoodQuestions(root,result,onContinue) {
    const panel=node('div'),values={},selects=[];
    panel.append(node('h3','적용할 제품 자료 선택'));
    const continueButton=button('이 제품 자료로 레시피 보기',()=>run(async()=>{await onContinue(values);}), 'primary');
    continueButton.disabled=true;
    for(const question of result.clarifications || []) {
      panel.append(note(question.question));
      const select=node('select');select.setAttribute('aria-label',question.question);
      const empty=node('option','선택해 주세요');empty.value='';select.append(empty);
      for(const option of question.options) {
        const item=node('option',option.name);item.value=option.code;select.append(item);
        panel.append(note(option.name+' · '+option.limits));
        if(option.usage?.instructions) panel.append(note('제조사 사용법 요약: '+option.usage.instructions));
        const source=node('a','식품·성분 자료');source.href=option.source_url;source.target='_blank';source.rel='noopener noreferrer';panel.append(source);
      }
      select.onchange=()=>{
        values[question.ingredient_id]=select.value;
        continueButton.disabled=!selects.every(s=>s.value);
      };
      selects.push(select);panel.append(select);
    }
    panel.append(continueButton);root.replaceChildren(panel);
  }
  async function openReplacementPlan(root,recipe,item,inDialog,foodChoices={}) {
    const plan=await api.preCookingPreview(recipe.recipe_id,item.selection_token,null,foodChoices);
    if(plan.status==='food_identity_required') {
      showFoodQuestions(root,plan,async choices=>{
        await openReplacementPlan(root,recipe,item,inDialog,{...foodChoices,...choices});
      });return;
    }
    if(plan.status==='preparation_required') {
      await showRecipePreparation(root,recipe.recipe_id,{target:'alternative',selectionToken:item.selection_token,onConfirm:async prepared=>{
        const ready=await api.preCookingPreview(recipe.recipe_id,item.selection_token,prepared.preparation_token,foodChoices);
        if(ready.status!=='substitution_preview')throw Error('원본과 변경 재료의 분량을 다시 확인해 주세요.');
        showConfirmedReplacement(root,recipe,ready,inDialog);
      }});return;
    }
    showConfirmedReplacement(root,recipe,plan,inDialog);
  }
  function showConfirmedReplacement(candidates,recipe,plan,inDialog) {
              const detail=node("div");
              detail.append(node("h3","변경된 재료와 조리법"),note(`${displayNumber.format(plan.planned_servings)}인분`));
              const originalMembers=[];
              let start;
              const sourceId=s.preCooking?.sourceId;
              const original=recipe.ingredients?.find(line=>line.ingredient_id===sourceId);
              if(original && s.selected.length>1) {
                detail.append(node('h4','가족별 조리안'),note(`기본안: 모두 ${plan.menu_name}. 원본 ${original.name}은 선택한 가족에게만 사용합니다. 이 미리보기는 등록된 제품 자료를 기준으로 합니다. 실제 조리 시에는 제품 포장과 도구 간 교차접촉을 확인해 주세요.`));
                for(const member of s.household.members.filter(person=>s.selected.includes(person.id))) {
                  const label=node('label');const choice=node('input');choice.type='checkbox';
                  choice.setAttribute('aria-label',`${member.name}에게 원본 ${original.name} 사용`);
                  choice.onchange=()=>{
                    const index=originalMembers.indexOf(member.id);
                    if(choice.checked && index<0)originalMembers.push(member.id);
                    if(!choice.checked && index>=0)originalMembers.splice(index,1);
                    if(start)start.disabled=Boolean(plan.requires_original_member && !originalMembers.length);
                  };
                  label.append(choice,node('span',`${member.name}: 원본 ${original.name} 사용`));detail.append(label);
                }
              }
              if(plan.requires_original_member)detail.append(note('필수 재료가 원본 메뉴에만 있습니다. 원본 메뉴를 먹을 가족을 한 명 이상 선택해 주세요.'));
              for(const row of plan.ingredients) detail.append(note(`${row.name} · ${ingredientAmount(row.quantity_g)}${row.nutrition_reference?.food_form ? ` · ${row.nutrition_reference.food_form}` : ""}${row.preparation ? ` · ${row.preparation}` : ""}`));
              for(const row of plan.ingredients) if(row.nutrition_reference?.source_url) {
                const source=node('a',row.name+' 영양·성분 출처');source.href=row.nutrition_reference.source_url;source.target='_blank';source.rel='noopener noreferrer';detail.append(source);
                if(row.nutrition_reference.limits)detail.append(note(row.nutrition_reference.limits));
                if(row.nutrition_reference.usage?.instructions)detail.append(note('제조사 사용법 요약: '+row.nutrition_reference.usage.instructions));
              }
              detail.append(recipeStepList(plan.steps));
              for(const change of plan.changes || []) if(change.reason) detail.append(note(`${change.name}: ${change.reason} · ${change.quantity_basis==='ai_adjustment' ? 'AI 제안 분량' : '원본 분량'}`));
              if(plan.adaptation) detail.append(note(`AI 조리 조정: ${plan.adaptation.texture_change}${plan.adaptation.servings_basis==='ai_estimate' ? ' · 인분은 AI 추정입니다.' : ''} · 조리 시간은 AI 추정입니다.`));
              const compare=plan.nutrition_comparison;
              if(compare) {
                const labels={energy_kcal:'열량(kcal)',protein_g:'단백질(g)',carbohydrate_g:'탄수화물(g)',fat_g:'지방(g)',sodium_mg:'나트륨(mg)',fiber_g:'식이섬유(g)'};
                const fmt=v=>v==null?'미확인':Number(v).toFixed(1);
                detail.append(node('h4','변경 전후 영양 · DB 기반 추정'));
                for(const [key,label] of Object.entries(labels)) detail.append(note(`${label}: 1인분 ${fmt(compare.before.per_serving[key])} → ${fmt(compare.after.per_serving[key])} / 변경 후 총량 ${fmt(compare.after.total[key])}`));
                if(compare.before.status==='source_unquantified_ingredients') detail.append(note('원본의 '+(plan.adaptation?.source_unquantified_foods || []).join(', ')+' 분량이 없어 변경 전 영양은 미확인입니다.'));
                detail.append(note(compare.limits));
              }
              if(plan.adaptation?.database_reference) detail.append(note('조리 근거: 공개 DB 레시피 '+plan.adaptation.database_reference.id));
              for(const source of plan.adaptation?.sources || []) {
                const link=node('a',source.title);link.href=source.url;link.target='_blank';link.rel='noopener noreferrer';detail.append(link);
              }
              start=button("조리 시작",()=>run(async()=>{
                start.disabled=true;
                try {
                  const session=await api.startCooking(recipe.recipe_id,true,conditions,
                    originalMembers.length ? {confirmation_token:plan.confirmation_token,original_member_ids:originalMembers} : plan.confirmation_token);
                  if(inDialog) closeDialog();
                  openCookingGuide({name:session.menu_name,image_url:plan.image_url,steps:session.steps || [],
                    familyPlans:session.family_plans || [],cookingSessionId:session.id});
                } finally {start.disabled=Boolean(plan.requires_original_member && !originalMembers.length);}
              }),"primary");
              start.disabled=Boolean(plan.requires_original_member && !originalMembers.length);
              detail.append(note('조리 시작을 누르면 이 변경 레시피로 시작합니다.'),start);
              candidates.replaceChildren(detail);
  }
  const assistanceTags = {
    recipe_author_independence_not_verified:'서로 다른 레시피 확인 · 작성자 독립성 미확인',
    user_confirmation_required:'사용자 확인 필요',
    recorded_intake_may_be_incomplete:'섭취 기록이 일부일 수 있음',
    child_bmi_reference_pending:'아동 성장도표 기준 연결 필요',
    bmi_information_pending:'BMI 정보 입력·확인 필요',
    ingredient_provenance_pending:'재료 출처 확인 필요',
    nutrition_partially_pending:'일부 영양정보 반영 대기',
    recipe_total_servings_pending:'레시피 전체 인분 확인 필요',
    cook_time_pending:'조리 시간 확인 필요',
    structured_ingredients_pending:'재료별 분량 연결 필요',
    culinary_suitability_confirmation_required:'조리 적합성 확인 필요',
    portion_confirmation_required:'대체 분량 확인 필요',
    quantity_confirmation_required:'개인 사용량 확인 필요',
    food_identity_confirmation_required:'정확한 식품·제품 선택 필요',
    nutrition_database_match_pending:'식품 영양 DB 연결 필요',
    nutrition_effect_not_verified:'영양 개선 효과 미확정',
    meal_portion_baseline_pending:'메뉴 전체 영양은 기존 개인 재료량 확인 후 계산 가능',
    evidence_excerpt_limited:'검색 근거 발췌 · 원문 확인 필요',
    catalog_translation_confirmation_required:'식품명 번역·동일성 확인 필요',
    manufacturer_source_confirmation_required:'제조사 자료 · 제품 일치와 조리 용도 확인 필요',
    dilution_does_not_reduce_total_sodium:'물 추가만으로 총 나트륨이 줄지는 않음',
    broth_consumption_quantity_pending:'실제 국물 섭취량 확인 필요',
    sodium_limit_exceeded:'등록된 나트륨 상한 초과로 제안 보류',
    sodium_limit_check_pending:'나트륨 상한 비교 대기',
    unsupported_constraint_review_required:'추가 섭취 제한 검토 필요',
    ingredient_constraint_conflict:'재료 제한과 충돌',
    disliked_ingredient_increase_blocked:'선호하지 않는 재료를 더 담는 제안을 보류했어요.',
  };
  function assistanceLabel(tag, member) {
    if (tag === 'allergen_label_confirmation_required' || tag === 'base_meal_allergen_or_exclusion_conflict') {
      const allergic = member ? hasRegisteredAllergy(member) : selectedMembersHaveAllergies();
      if (tag === 'allergen_label_confirmation_required')
        return allergic ? '알레르기·제품 성분표 확인 필요' : '제품 성분표 확인 필요';
      return allergic ? '기존 메뉴의 알레르기·제외 재료 확인 필요' : '기존 메뉴의 제한 재료 확인 필요';
    }
    return assistanceTags[tag] || tag;
  }
  const familyAdjustmentReasons = {
    goal: '등록한 영양 목표',
    age_context: '연령대',
    bmi_context: '성인 BMI 구간',
    recorded_targets: '기록된 섭취와 목표량',
    preference: '등록한 재료 취향',
  };
  const menuAdjustmentWarnings = [
    'base_meal_allergen_or_exclusion_conflict',
    'ingredient_constraint_conflict',
    'disliked_ingredient_increase_blocked',
    'sodium_limit_exceeded',
    'sodium_limit_check_pending',
    'unsupported_constraint_review_required',
    'dilution_does_not_reduce_total_sodium',
  ];

  function familyAdjustmentText(action, menuDetail) {
    const ingredientName = formatIngredientName(action.ingredient_name);
    if (menuDetail) {
      if (ingredientName && Number.isFinite(action.delta_g)) {
        const instruction = action.delta_g > 0 ? '더 담기' : '덜 사용하기';
        return `${ingredientName} ${ingredientAmount(Math.abs(action.delta_g))} ${instruction}`;
      }
      if (Number.isFinite(action.portion_multiplier)) return `${displayNumber.format(action.portion_multiplier)}인분 담기`;
    }
    const quantity = action.delta_g == null ? '' : ` ${action.delta_g > 0 ? '+' : ''}${ingredientAmount(action.delta_g)}`;
    const portion = action.portion_multiplier == null ? '' : ` · 기준 1인분의 ${displayNumber.format(action.portion_multiplier)}배`;
    return `${action.label}${ingredientName ? ' · ' + ingredientName : ''}${quantity}${portion}`;
  }

  function menuAdjustmentNutrition(card, changes, nutrients) {
    const changedMetrics = nutrients.filter(([key]) => Number.isFinite(changes?.[key]) && changes[key] !== 0);
    if (!changedMetrics.length) return;
    card.append(note('예상 영양 변화'));
    nutrition(card, changes, changedMetrics, (amount, unit) => `${signedNumber.format(amount)} ${unit}`);
  }

  function mealAssistance(root, reference) {
    const nutrients=[...reportNutrients,['sugar_g','당류','g']];
    const menuDetail = reference.cooking_session_id == null;
    const section = node('section', undefined, menuDetail ? 'menu-assistance' : undefined);
    const familyOutput = node('div', undefined, menuDetail ? 'menu-family-results' : undefined);
    const discoveryOutput = node('div', undefined, menuDetail ? 'menu-substitution-results' : undefined);
    if (menuDetail) familyOutput.setAttribute('aria-live', 'polite');
    const goal = node('select'); goal.setAttribute('aria-label','검색형 대체 영양 목표');
    for (const [value,label] of [['higher_protein','단백질 늘리기'],['lower_carbohydrate','탄수화물 줄이기'],['lower_sodium','나트륨 줄이기'],['compare','영양 비교']]) {
      const option=node('option',label); option.value=value; goal.append(option);
    }
    const renderResults = () => {
      familyOutput.replaceChildren();
      discoveryOutput.replaceChildren();
      const state = s.mealAssistance?.key === JSON.stringify(reference) ? s.mealAssistance : null;
      familyOutput.hidden = !state?.family;
      discoveryOutput.hidden = !state?.discovery;
      if (state?.family) {
        const people = state.family.adjustments || [];
        if (!menuDetail || !people.length) familyOutput.append(note(state.family.message));
        for (const person of people) {
          const card = node('section', undefined, menuDetail ? 'menu-adjustment-card' : undefined);
          const member = s.household?.members.find(m => m.id === person.member_id);
          card.append(node('h4', `${member?.name || '선택한 구성원'}의 조정안`));
          if (!menuDetail) {
            const basis = person.basis;
            if (basis?.age_band) card.append(note(`연령대 ${basis.age_band.lower}~${basis.age_band.upper-1}세 참고`));
            if (basis?.bmi_band) card.append(note(`BMI ${basis.bmi_band.lower} 이상 ${basis.bmi_band.upper} 미만 구간 참고 · 진단 기준 아님`));
          }
          for (const action of person.actions) {
            const change = familyAdjustmentText(action, menuDetail);
            card.append(menuDetail ? node('p', change, 'menu-adjustment-change') : note(change));
            const reasons = (action.reason_codes || []).map(code => familyAdjustmentReasons[code]).filter(Boolean).join(' · ');
            const reason = menuDetail ? action.reason_text?.trim() || reasons : reasons;
            if (reason) card.append(note(`${menuDetail ? '이유 · ' : '참고한 정보: '}${reason}`));
          }
          if (menuDetail) {
            if (person.actions.length) {
              menuAdjustmentNutrition(card, person.nutrition_delta, nutrients);
            } else {
              card.append(node('p', '조정안 보류', 'menu-adjustment-change'));
            }
            for (const tag of person.tags || []) {
              if (menuAdjustmentWarnings.includes(tag)) card.append(node('p', assistanceLabel(tag, member), 'inline-warning'));
            }
          } else {
            if (!person.actions.length) card.append(note('확인 가능한 개별 조정안을 보류했습니다.'));
            nutrition(card, person.nutrition_per_serving_after,nutrients);
            for (const tag of person.tags || []) card.append(badge(assistanceLabel(tag, member), 'warning'));
          }
          familyOutput.append(card);
        }
      }
      if (state?.discovery) {
        discoveryOutput.append(note(state.discovery.message));
        for (const candidate of state.discovery.candidates || []) {
          const card=node('section');
          card.append(node('h4', `${formatIngredientName(candidate.source_term)} → ${formatIngredientName(candidate.target_term)}`),
            note(candidate.proposed_quantity_g == null ? '대체 분량은 확인이 필요합니다.' : `AI 제안 분량 ${ingredientAmount(candidate.proposed_quantity_g)} · 적용 전 확인 필요`));
          if (candidate.combination_support?.supported) {
            card.append(note(`같은 요리 종류의 다른 레시피 ${candidate.combination_support.other_recipe_count}개에서 핵심 재료 조합 확인 · 인기 순위 아님`));
            for (const ref of candidate.combination_support.references || []) {
              if (ref.url) {
                const link=node('a',`조합 근거 레시피: ${ref.recipe_name}`);
                link.href=ref.url; link.target='_blank'; link.rel='noopener noreferrer'; card.append(link);
              } else card.append(note(`근거 레시피: ${ref.recipe_name} (공개 DB ${ref.recipe_external_id})`));
            }
          }
          for (const tag of candidate.tags) card.append(badge(assistanceLabel(tag), 'warning'));
          for (const match of candidate.catalog_matches || []) {
            const details=node('details'); details.append(node('summary',`DB 식품 후보: ${formatIngredientName(match.name)} · 제품 일치 미확인`));
            details.append(note(match.basis_unit === 'g' ? '동일 100g 기준 공개 영양' : 'g 기준 환산 근거 확인 필요'));
            nutrition(details, match.nutrition_per_100g,nutrients); card.append(details);
          }
          for (const source of candidate.sources) {
            const link=node('a',source.title); link.href=source.url; link.target='_blank'; link.rel='noopener noreferrer';
            card.append(link);
          }
          card.append(note('검색 제안은 자동 적용하지 않습니다. 정확한 식품 연결·성분·분량을 확인하기 전에는 제안 상태로 유지합니다.'));
          if (candidate.preview_token) substitutionPreview(card,candidate,reference,renderResults,nutrients);
          discoveryOutput.append(card);
        }
      }
    };
    const familyButton = button('가족별 조정안 만들기', () => run(async () => {
      await api.familyAdjustments(reference);
      renderResults();
    }, familyButton), menuDetail ? 'primary' : 'outline');
    const searchButton = button(menuDetail ? '대체 재료 검색' : '검색으로 대체 재료 찾기', () => run(async () => {
      await api.discoverMealSubstitutions(reference, goal.value);
      renderResults();
    }));
    // A recipe dialog is created at the end of an async run. These new controls
    // were not in that run's disabled-control snapshot; don't leave them locked.
    // run() still prevents concurrent actions and disables them on each request.
    familyButton.disabled=false;searchButton.disabled=false;
    section.append(node('h3', '같은 메뉴를 가족별로 맞추기'), familyButton);
    if (menuDetail) {
      const search = node('details', undefined, 'options menu-substitution-search');
      const controls = node('div', undefined, 'menu-substitution-controls');
      const target = node('label', '검색 목표');
      target.append(goal);
      controls.append(target, searchButton);
      search.append(node('summary', '직접 대체 재료 찾기'), controls, discoveryOutput);
      section.append(familyOutput, search);
    } else {
      section.append(goal, searchButton, familyOutput, discoveryOutput);
    }
    renderResults(); root.append(section);
  }
  function substitutionPreview(card,candidate,reference,renderResults,nutrients) {
    const saved=candidate.preview_form ||= {};
    const resultPanel=node('div');let confirmation=null,calculation=null;
    const invalidate=()=>{candidate.preview_result=null;resultPanel.replaceChildren();if (confirmation) confirmation.checked=false;if (calculation) calculation.disabled=true;};
    const query=field('기존 식품 DB 검색어',{value:saved.source_food_query ?? candidate.source_term});
    query.input.oninput=()=>{saved.source_food_query=query.input.value;candidate.preview_options=null;invalidate();};
    const load=button('실제 식품·분량 선택',()=>run(async()=>{
      candidate.preview_options=await api.previewMealSubstitution(reference,candidate.preview_token,{source_food_query:query.input.value});
      candidate.preview_result=null;renderResults();
    }),'outline');
    load.disabled=false;card.append(query.wrap,load);
    const options=candidate.preview_options;
    if (options) {
      card.append(note(options.message));
      const source=node('select'),target=node('select');
      for (const [select,label,items,key] of [[source,'기존 DB 식품',options.source_options,'source_food_id'],[target,'대체 DB 식품',options.target_options,'target_food_id']]) {
        select.setAttribute('aria-label',label);
        select.style.maxWidth='100%';
        const empty=node('option',label+' 선택');empty.value='';select.append(empty);
        for (const item of items) {const option=node('option',formatIngredientName(item.name));option.value=item.food_id;select.append(option);}
        select.value=saved[key] || '';select.onchange=()=>{saved[key]=select.value;invalidate();};
      }
      const before=field('기존 개인 사용량(g)',{type:'number',min:0.1,max:10000,step:0.1,value:saved.source_quantity_g ?? ''});
      const after=field('대체 개인 사용량(g)',{type:'number',min:0.1,max:10000,step:0.1,value:saved.target_quantity_g ?? ''});
      before.input.oninput=()=>{saved.source_quantity_g=before.input.value;invalidate();};
      after.input.oninput=()=>{saved.target_quantity_g=after.input.value;invalidate();};
      const confirmed=checkbox('실제 식품·제품과 개인 1회 사용량을 확인했습니다');
      confirmation=confirmed.input;
      const calculate=button('선택한 분량으로 영양·제약 재계산',()=>run(async()=>{
        candidate.preview_result=null;
        candidate.preview_result=await api.previewMealSubstitution(reference,candidate.preview_token,{
          source_food_query:query.input.value,source_food_id:source.value,target_food_id:target.value,
          source_quantity_g:Number(before.input.value),target_quantity_g:Number(after.input.value),confirmed:confirmed.input.checked});
        renderResults();
      }),'primary');
      calculate.disabled=true;confirmed.input.onchange=()=>{calculate.disabled=!confirmed.input.checked;};
      calculation=calculate;
      card.append(source,target,before.wrap,after.wrap,confirmed.wrap,calculate);
      if (!options.source_options.length) card.append(note('기존 식품을 찾지 못했습니다. 실제 제품의 식품명으로 DB 검색어를 바꿔 주세요.'));
    }
    card.append(resultPanel);
    const preview=candidate.preview_result;
    if (preview) {
      resultPanel.append(node('h4','선택한 개인 사용량의 영양 차이'),note(preview.message),
        note(`${formatIngredientName(preview.source_food.name)} ${ingredientAmount(preview.source_food.quantity_g)} → ${formatIngredientName(preview.target_food.name)} ${ingredientAmount(preview.target_food.quantity_g)}`));
      nutrition(resultPanel,preview.nutrition_change,nutrients);
      for (const tag of preview.tags || []) resultPanel.append(badge(assistanceLabel(tag),'warning'));
      resultPanel.append(note(preview.goal_direction_met===true ? '선택한 분량에서 목표 방향의 변화가 확인됐습니다.' : preview.goal_direction_met===false ? '선택한 분량에서는 목표 방향의 변화가 없습니다.' : '목표 방향은 확인 대기입니다.'));
      for (const check of preview.participant_checks) {
        const member=s.household?.members.find(m=>m.id===check.member_id);
        resultPanel.append(note(`${member?.name || '선택한 구성원'}: ${check.known_conflict ? '등록된 제한과 충돌하여 사용 보류' : '등록된 제한 재검사 완료 · 제품 표시 확인 필요'}`));
        for (const tag of check.tags) resultPanel.append(badge(assistanceLabel(tag, member),'warning'));
      }
    }
  }
  function openCookingGuide(guide) {
    stopCookingVoice();
    cookingGuide = guide;
    existingOutflows = lastAnswer = "";
    go("cook");
    if (!usesCookingReview() && !window.KiniCookingVoiceApi && !window.KiniInventoryCookingVoiceApi) {
      guide.voiceStatus = { message: "음성 서비스 연결 대기 중", answer: "" };
      showCookingVoiceStatus(guide);
    }
  }

  async function loadCookingGuideSteps(guide, recipeId) {
    try {
      const result = await api.recipeInstructions(recipeId);
      guide.steps = normalizedRecipeSteps(result.steps);
      guide.stepsMessage = result.message;
    } catch (error) {
      if (error.status === 401) {
        render();
        return;
      }
      guide.stepsMessage = "조리 순서를 불러오지 못했어요.";
    }
    showCookingGuideSteps(guide);
  }

  function stopCookingVoice() {
    window.KiniCookingReviewUI?.stop();
    updateBottomVoice("");
    const guide = cookingGuide;
    if (!guide) return;
    guide.voiceTranscript = "";
    if (!guide.voice) return;
    guide.voice.stop();
    guide.voice = null;
    guide.voiceStatus = { message: "음성 안내가 중지되었어요.", answer: "" };
    showCookingVoiceStatus(guide);
  }

  function finishCookingGuide() {
    const guide = cookingGuide;
    if (!guide) return;
    stopCookingVoice();
    if (hasStandaloneGuide()) {
      cookingGuide = null;
    } else {
      guide.voiceStatus = {
        message: "음성 안내가 종료되었어요.",
        answer: "",
      };
    }
    go("recommend");
  }

  function startCookingVoice(guide) {
    stopCookingVoice();
    const transport = window.KiniCookingVoiceApi ||
      (hasStandaloneGuide() ? window.KiniInventoryCookingVoiceApi : undefined);
    if (typeof transport !== "function") {
      guide.voiceStatus = { message: "음성 서비스 연결 대기 중", answer: "" };
      updateBottomVoice(guide.voiceStatus.message);
      showCookingVoiceStatus(guide);
      return;
    }
    guide.voice = window.createCookingVoice({
      async transport(packet) {
        // The standalone guide needs a step cursor before the first utterance.
        if (!guide.voiceState) {
          const initial = await transport({...packet, action:"start", recording:undefined});
          if (packet.signal.aborted) return;
          guide.voiceState = initial.state;
        }
        const result = await transport({...packet, state:guide.voiceState});
        if (!packet.signal.aborted) guide.voiceState = result.state;
        return result;
      },
      apiRequest: api.request,
      recipeExternalId: guide.recipeExternalId,
      cookingSessionId: guide.cookingSessionId,
      onTranscript(text) {
        if (cookingGuide !== guide) return;
        addVoiceMessage("user", text);
        if (!showVoiceTranscript) return;
        guide.voiceTranscript = text;
        displayVoiceTranscript("cooking-voice-transcript", text);
      },
      onReply: text => { if (cookingGuide === guide) addVoiceMessage("assistant", text); },
      onStatus(message, answer, finished = false) {
        if (finished) guide.voice = null;
        guide.voiceStatus = { message:message || "마이크를 누르면 다시 들을게요.", answer };
        showCookingVoiceStatus(guide);
      },
      onEnd: finishCookingGuide,
      onUnauthorized() {
        api.clearSession();
        errorMessage = "세션이 만료되었어요. 다시 로그인해 주세요.";
        errorStatus = 401;
        render();
      },
    });
    guide.voice.start();
  }

  function showCookingVoiceStatus(guide) {
    if (cookingGuide === guide) updateBottomVoice(guide.voiceStatus?.answer || guide.voiceStatus?.message || "");
    const status = $("#cooking-voice-status");
    if (!status || cookingGuide !== guide) return;
    const { message = "말씀하시려면 마이크를 눌러 주세요.", answer } = guide.voiceStatus || {};
    status.textContent = message;
    displayVoiceTranscript("cooking-voice-transcript", guide.voiceTranscript || "");
    const caption = $("#cooking-voice-answer");
    caption.textContent = answer || "";
    caption.hidden = !answer;
  }

  function cookingIngredientText(lines) {
    return lines.map(line => {
      const name = formatIngredientName(line.name || s.ingredientNames?.[line.ingredient_id] || "재료");
      if (line.quantity_g == null) return `${name} (분량 미입력)`;
      return line.quantity_g === 0 ? `${name} 0g` : recipeIngredientLabel(name, line.quantity_g);
    }).join(", ");
  }

  function showCookingGuideSteps(guide) {
    const content = $("#cooking-guide-steps");
    if (!content || cookingGuide !== guide) return;
    if (usesCookingReview()) {
      content.replaceChildren();
      if (guide.familyPlans?.length) {
        for (const plan of guide.familyPlans) {
          content.append(node('h3',`${plan.name} · ${plan.mode==='original'?'원본 재료':'대체 재료'}`));
          recipeOverview(content, cookingIngredientText(plan.ingredients), plan.steps);
        }
      } else {
        // Session amounts already cover the entire batch.
        const lines = [...(s.cooking.ingredients || []), ...(s.cooking.unmeasured_ingredients || [])];
        const text = cookingIngredientText(lines) || guide.publicRecipe?.ingredients_text || "재료 정보가 없어요.";
        recipeOverview(content, text, guide.steps, s.cooking.planned_servings, guide.stepsMessage);
      }
      return;
    }
    if (guide.steps.length) content.replaceChildren(recipeStepList(guide.steps));
    else content.replaceChildren(note(guide.stepsMessage || "제공된 조리 순서가 없어요."));
  }

  function cookingHeading(root, name, guide, action) {
    const header = node("header", undefined, "cooking-menu");
    const stage = badge("조리 중");
    stage.setAttribute("role", "status");
    header.append(stage);
    heading(header, name, "", action);
    appendRecipePhoto(header, { name, image_url: guide?.image_url || guide?.publicRecipe?.image_url }, true);
    root.append(header);
    return stage;
  }

  function renderCookingGuide(root, guide) {
    cookingHeading(root, guide.name, guide, button("안내 종료", finishCookingGuide));
    const steps = node("div");
    steps.id = "cooking-guide-steps";
    panel(root, "조리 순서").append(steps);
    showCookingGuideSteps(guide);
    const voice = panel(root, "음성 안내");
    const status = note("");
    status.id = "cooking-voice-status";
    status.setAttribute("role", "status");
    const caption = note("");
    caption.id = "cooking-voice-answer";
    voice.append(status);
    if (showVoiceTranscript) voice.append(voiceTranscriptBox("cooking-voice-transcript"));
    voice.append(caption);
    showCookingVoiceStatus(guide);
  }

  function cookingIngredientForm(onChange) {
    const form = node("form"),
      name = field("변경할 정확한 재료명"),
      qty = field("이번 조리 총 사용량 (g) · 0은 제거", {
        type: "number",
        value: onChange ? 0 : "",
        min: 0,
        max: 10000,
        step: 0.1,
      }),
      save = button("변경 및 영양 재검증", () => {}, "primary");
    save.type = "submit";
    name.input.disabled = qty.input.disabled = save.disabled = !onChange;
    form.append(name.wrap, qty.wrap, save);
    form.onsubmit = e => {
      e.preventDefault();
      onChange?.(name.input.value, qty.input.value);
    };
    return form;
  }

  function renderPublicCookingIngredients(root, guide) {
    const { publicRecipe, inventoryMatch } = guide;
    const labels = node("div", undefined, "quality-labels");
    labels.append(
      badge("조리 기록 연결 대기", "warning"),
    );
    root.append(labels);
    appendRecipePortionEstimate(root, publicRecipe);
    appendInventoryRecipeNotes(root, inventoryMatch, { showMatched: false });
    publicRecipeNutrition(root, publicRecipe.nutrition, mainNutrients, publicRecipe);
    root.append(
      node("h3", publicRecipe.ingredients_display_text ? "레시피 재료량" : "원문 레시피 재료량"),
      note(publicRecipe.ingredients_display_text || publicRecipe.ingredients_text),
      cookingIngredientForm(),
      note("재료 변경과 출고·식사 기록은 승인된 조리 세션이 연결되면 사용할 수 있어요."),
    );
  }

  function confirmCookingCancel() {
    const id = s.cooking.id;
    if (window.KiniCookingReviewUI.voiceState().active) window.KiniCookingReviewUI.stop();
    const actions = node("div", undefined, "button-row");
    actions.append(
      button("계속 조리하기", closeDialog),
      button("조리 취소", () => run(async () => {
        await api.cancelCooking(id);
        cookingGuide = null;
        existingOutflows = lastAnswer = "";
        history.replaceState(null, "", screenUrl($("#app-shell").dataset.device, "recommend"));
        go("recommend", { historyEntry: false });
      }), "primary"),
    );
    openDialog("조리를 취소하시겠어요?",
      note("진행 중인 조리를 종료합니다. 식사 기록과 재고에는 반영되지 않습니다."), actions);
  }

  function cook(root) {
    const guide = cookingGuide;
    if (usesCookingReview()) {
      const exit = button("조리 취소", confirmCookingCancel);
      const stage = cookingHeading(root, s.cooking.menu_name || guide?.name || "조리 기록", guide, exit);
      const instructions = node("details", undefined, "options cooking-review-recipe");
      if (guide) {
        const steps = node("div", undefined, "recipe-ingredient-list recipe-steps");
        steps.id = "cooking-guide-steps";
        instructions.open = guide.instructionsOpen ?? true;
        instructions.ontoggle = () => { guide.instructionsOpen = instructions.open; };
        instructions.append(node("summary", "재료와 조리 순서"), steps);
        root.append(instructions);
        showCookingGuideSteps(guide);
      }
      window.KiniCookingReviewUI.mount(root, {api, state:s, showMenuName:false,
        isCurrent:()=>current === 'cook',
        onCompleted:review=>{
          cookingGuide = null;
          existingOutflows = lastAnswer = "";
          reportMember = "all";
          cookingNotice = "조리를 마쳤어요. 식사 후 영양 관리에서 먹은 비율을 입력해 주세요." +
            (review.inventory_pending?.length ? " 일부 재료는 재고 반영 대기 중이에요." : "");
          if (current === 'cook') go('home', {historyEntry:false});
        },
        onPhase:(phase, locked)=>{
          const recorded = s.cooking.status === "completed" || Boolean(s.cooking.meal_record_id);
          const saved = phase === "saved" || recorded;
          const finished = saved || phase === "review" || phase === "confirmed";
          const label = recorded ? "식사 기록 완료" : saved ? "식사 완료 대기" :
            phase === "confirmed" ? "저장 확인 중" : finished ? "조리 완료" : "조리 중";
          if (stage.textContent !== label) stage.textContent = label;
          stage.dataset.tone = finished ? "positive" : "neutral";
          if (finished) instructions.remove();
          else if (guide && !instructions.parentNode) {
            root.insertBefore(instructions, root.querySelector('.cooking-review'));
            showCookingGuideSteps(guide);
          }
          exit.hidden = finished && !saved;
          exit.textContent = saved ? "메뉴 추천으로" : "조리 취소";
          exit.onclick = saved ? () => go("recommend") : confirmCookingCancel;
          exit.disabled = busy || locked || phase === "confirmed";
        },
        onVoiceStatus:({message,answer,hasChat})=>updateBottomVoice(hasChat ? "" : answer || message)});
      return;
    }
    if (guide) renderCookingGuide(root, guide);
    else heading(root, "조리 기록", "이번에 조리할 재료와 총 사용량을 확인하세요.");
    const standalone = hasStandaloneGuide();
    const c = standalone ? null : s.cooking;
    if (!c && !standalone) {
      root.append(
        note("진행 중인 조리가 없습니다."),
        button("추천으로 이동", () => go("recommend")),
      );
      return;
    }
    const r = selectedRecipe();
    const p = panel(root, guide ? "사용할 재료" : r?.recipe_id === c.recipe_id ? r.name : `조리 세션 ${c.id}`);
    if (!c) {
      renderPublicCookingIngredients(p, guide);
      return;
    }
    p.append(badge(c.planned_servings == null ? "계획 인분 미제공" : `계획 ${displayNumber.format(c.planned_servings)}인분`, "positive"));
    quality(p, c);
    for (const advice of r?.cooking_guidance || []) p.append(note(advice.message));
    p.append(note("서버 계산 1인분 영양"));
    nutrition(p, c.nutrition_per_serving);
    mealAssistance(p, {cooking_session_id:c.id});
    p.append(node("h3", "이번 조리에 사용할 총량"));
    for (const i of c.ingredients)
      p.append(
        note(
          `${formatIngredientName(s.ingredientNames[i.ingredient_id]) || `재료 ID ${i.ingredient_id}`}: ${ingredientAmount(i.quantity_g)}`,
        ),
      );
    if (active()) {
      if (s.outflows?.started)
        p.append(note("출고를 시작해 재료 변경이 잠겼습니다. 섭취량 기록 화면에서 이어서 진행하세요."));
      else {
        const form = cookingIngredientForm((ingredient, quantity) =>
          run(() => api.changeIngredient(ingredient, quantity)));
        p.append(form, note("최종 재료를 확인한 뒤 재고 출고와 섭취 기록으로 진행합니다."));
      if (!s.outflows?.started) {
        const alternatives = node("section"), source = node("select"), goal = node("select");
        source.setAttribute("aria-label", "대체할 재료");
        goal.setAttribute("aria-label", "대체 재료 영양 목표");
        for (const item of c.ingredients) {
          const option = node("option", formatIngredientName(s.ingredientNames[item.ingredient_id]) || `재료 ${item.ingredient_id}`);
          option.value = item.ingredient_id;
          source.append(option);
        }
        for (const [value, label] of [["higher_protein", "단백질 늘리기"], ["lower_carbohydrate", "탄수화물 줄이기"],
          ["lower_sodium", "나트륨 줄이기"], ["compare", "영양 비교하기"]]) {
          const option = node("option", label); option.value = value; goal.append(option);
        }
        alternatives.append(node("h3", "목표에 맞는 대체 재료"), source, goal,
          button("대체 재료 찾기", () => run(() => api.substitutions(source.value, goal.value)), "outline"));
        const choices = s.substitutions, choicesPanel = node("div");
        alternatives.append(choicesPanel);
        if (choices) { source.value = choices.source_ingredient_id; goal.value = choices.goal; }
        source.onchange = goal.onchange = () => { s.substitutions = null; choicesPanel.replaceChildren(); };
        if (choices) {
          choicesPanel.append(note(choices.message));
          for (const candidate of choices.candidates || []) {
            const card = node("section"), delta = candidate.nutrition_change_per_serving;
            const summary = reportNutrients
              .filter(([key]) => ["protein_g", "carbohydrate_g", "sodium_mg"].includes(key))
              .map(([key, label, unit]) => `${label} ${delta[key] == null ? "미제공" : signedNumber.format(delta[key]) + unit}`);
            card.append(node("h4", `${formatIngredientName(candidate.name)} · 총 ${ingredientAmount(candidate.quantity_g)}`),
              note(`대체 후 1인분 변화: ${summary.join(", ")}`),
              note(selectedMembersHaveAllergies()
                ? "검토된 조리 용도와 분량의 후보입니다. 제품 성분과 알레르기 표시를 확인하세요. 당류는 영양정보 반영 대기입니다."
                : "검토된 조리 용도와 분량의 후보입니다. 제품 성분을 확인하세요. 당류는 영양정보 반영 대기입니다."));
            const detail = node("details");
            detail.append(node("summary", "같은 100g 기준으로 비교"), node("p", "기존 재료"));
            nutrition(detail, candidate.original_nutrition_per_100g);
            detail.append(node("p", "대체 재료")); nutrition(detail, candidate.nutrition_per_100g);
            card.append(detail);
            const evidence = node("div");
            if (candidate.search_evidence) {
              const result = candidate.search_evidence;
              evidence.replaceChildren(note(result.message));
              for (const item of result.sources || []) {
                const link = node("a", item.title); link.href = item.url; link.target = "_blank";
                link.rel = "noopener noreferrer"; evidence.append(link);
              }
            }
            card.append(button("공개 식품 근거 검색", () => run(() => api.substitutionEvidence(candidate.ingredient_id)), "outline"), evidence,
            button("이 재료로 변경하고 영양 다시 계산", () => run(() => api.applySubstitution(candidate.ingredient_id)), "primary"));
            choicesPanel.append(card);
          }
        }
        p.append(alternatives);
      }
      }
      const question = field("조리 질문"),
        answer = node("div", undefined, "ai-answer"),
        qform = node("form"),
        send = button("질문 보내기", () => {}, "outline");
      send.type = "submit";
      qform.append(question.wrap, send);
      qform.onsubmit = (e) => {
        e.preventDefault();
        run(async () => {
          const v = await api.question(question.input.value);
          lastAnswer =
            v.answer + (v.requires_confirmation ? " (사용자 확인 필요)" : "");
        });
      };
      answer.textContent = lastAnswer;
      const help = node("details", undefined, "options");
      help.open = !!lastAnswer;
      help.append(node("summary", "조리 도움말"), qform, answer);
      if (s.cookingDialogue?.draft?.length) {
        const draft = node("div", undefined, "notice");
        draft.append(node("h3", "대화로 변경한 사용량 초안"));
        for (const item of s.cookingDialogue.draft) {
          const name = formatIngredientName(s.ingredientNames[item.ingredient_id]) || `재료 ${item.ingredient_id}`;
          draft.append(note(item.quantity === 0 ? `${name}: 제외` : `${name}: ${ingredientAmount(item.quantity, item.unit)}`));
        }
        draft.append(note("아직 저장하거나 재고를 차감하지 않았어요. 변경 후 영양정보는 반영 대기예요."));
        help.append(draft);
      }
      p.append(
        help,
        button("조리만 기록하기", () => openDialog("조리만 기록하기",
          connectionState("pending", "조리 기록과 실제 식사 확인을 따로 저장하는 기능은 연동 예정이에요."))),
        button("조리 완료 · 섭취량 확인", () => go("record"), "primary"),
      );
    } else p.append(button("저장 확인 보기", () => go("report")));
  }
  function record(root) {
    if (s.cooking?.cooking_review && window.KINI_DB_CONTRACT === 'lg_kini_v2' && window.KiniCookingReviewUI) {
      window.KiniCookingReviewUI.mount(root, {api,state:s,isCurrent:()=>current === 'record'});
      return;
    }
    heading(root, "실제 섭취량 기록", "변경된 조리 세션을 기준으로 서버에 저장합니다.");
    if (!active()) {
      root.append(
        note(
          s.cooking?.status === "completed"
            ? "저장 완료. 중복 저장할 수 없습니다."
            : "진행 중인 조리가 없습니다.",
        ),
      );
      return;
    }
    const p = panel(root, "사용량과 섭취량 확인");
    const planned = s.cooking.planned_servings;
    p.append(badge(planned == null ? "계획 인분 미제공" : `계획 ${displayNumber.format(planned)}인분`, "positive"),
      node("h3", "이번 조리에 사용한 총량"));
    for (const i of s.cooking.ingredients)
      p.append(
        note(
          `${formatIngredientName(s.ingredientNames[i.ingredient_id]) || `재료 ID ${i.ingredient_id}`}: ${ingredientAmount(i.quantity_g)}`,
        ),
      );
    p.append(note("서버 계산 1인분 영양"));
    nutrition(p, s.cooking.nutrition_per_serving);
    quality(p, s.cooking);
    const stock = panel(root, "재료 출고 확인");
    const batch = s.outflows;
    if (!batch?.started) {
      stock.append(note("이미 확정된 출고가 있으면 아래 식사 기록에 ID를 입력하세요. 해당 재료를 다시 출고하지 마세요."));
      stock.append(
        button("수동 출고량 확인", () =>
          run(() => {
            if (existingOutflows.trim())
              throw Error("입력한 확정 출고 ID를 먼저 확인해 주세요.");
            return api.prepareOutflows();
          }),
        ),
      );
    }
    if (batch) {
      const list = node("ul", undefined, "outflow-list");
      for (const entry of batch.entries) {
        list.append(
          node(
            "li",
            `${formatIngredientName(entry.name)} ${ingredientAmount(entry.body.quantity_g)} · 재고 #${entry.body.inventory_item_id} · ${storageDateLabel(entry.receivedAt)} · ${entry.applied ? `출고 확정 #${entry.eventId}` : "확정 전"}`,
          ),
        );
      }
      stock.append(list);
      if (batch.entries.some((entry) => !entry.applied)) {
        const confirmation = checkbox(
          "아직 출고하지 않은 재료이며 위 재고와 중량을 확인했습니다",
        );
        stock.append(
          confirmation.wrap,
          button(
            "수동 출고 확정",
            () =>
              run(async () => {
                if (!confirmation.input.checked || existingOutflows.trim())
                  throw Error(
                    "출고할 재료와 중량, 기존 출고 여부를 확인해 주세요.",
                  );
                await api.confirmOutflows();
                await api.inventory();
              }),
            "primary",
          ),
        );
      } else stock.append(note("출고가 재고에 반영됐습니다. 이제 섭취량을 저장하세요."));
    }
    const intake = panel(root, "구성원별 섭취량");
    const form = node("form"),
      entries = s.household.members
        .filter((m) => s.selected.includes(m.id))
        .map((m) => {
          const f = field(`${m.name} 실제 섭취량 (인분)`, {
            type: "number",
            value: intakeDraft[`${s.cooking.id}:${m.id}`] ?? "",
            min: 0,
            max: 10,
            step: "any",
          });
          f.input.oninput = () => {
            intakeDraft[`${s.cooking.id}:${m.id}`] = f.input.value;
          };
          form.append(f.wrap);
          return { member: m, input: f.input };
        }),
      confirmed = checkbox("실제 사용량과 개인별 섭취량을 확인했습니다");
    const save = button("서버에 식사 기록 저장", () => {}, "primary");
    save.type = "submit";
    if (!batch?.started) {
      const ids = field("기존 확정 출고 ID (쉼표 구분)", {
        value: existingOutflows,
      });
      ids.input.oninput = () => {
        existingOutflows = ids.input.value;
      };
      form.append(ids.wrap);
    }
    form.append(
      note("직접 확인한 인분을 입력하세요. 이번 식사에 참여하지 않은 구성원은 0인분으로 입력하세요."),
      confirmed.wrap,
      save,
    );
    form.onsubmit = (e) => {
      e.preventDefault();
      run(async () => {
        const saved = await api.complete(
          entries.map((x) => ({
            member_id: x.member.id,
            servings: Number(x.input.value || NaN),
          })),
          confirmed.input.checked,
          !!batch?.started,
          existingOutflows
            .split(",")
            .map((id) => id.trim())
            .filter(Boolean)
            .map((id) => window.KINI_DB_CONTRACT === 'lg_kini_v2' ? id : (/^\d+$/.test(id) ? Number(id) : NaN)),
        );
        reportMember = "all";
        const reportLoad = reloadReports();
        go("report");
        await Promise.all([reportLoad, api.inventory()]);
        if (s.data?.feedbackEnabled) {
          feedbackWindow("식사 기록 저장 완료", note("이 식사에 대한 평가를 남길까요? 참여자 중 누구나 한 번 평가할 수 있고 나중에 수정할 수 있습니다."),
            button("평가하기", () => feedbackDialog({ record_id: saved.record_id }), "primary"),
            button("평가 건너뛰기", closeDialog));
        }
      });
    };
    intake.append(form);
  }
  function inventoryEdit(item, remove = false) {
    const storage = storageInfo(item.received_at);
    const operating = window.KINI_DB_CONTRACT === "lg_kini_v2";
    const canWrite = operating && !busy && !active() && s.session.role !== "viewer";
    const footer = node("div", undefined, "dialog-actions");
    footer.append(button(operating ? "취소" : "닫기", closeDialog));
    if (remove) {
      const details = node("dl", undefined, "readout");
      details.append(
        node("dt", "식재료"), node("dd", formatIngredientName(item.name)),
        node("dt", "보유 수량"), node("dd", operating ? storedInventoryAmount(item) : item.quantity_g != null
          ? ingredientAmount(item.quantity_g, "g", " ") : ingredientAmount(item.quantity, item.unit, " ")),
        node("dt", "보관일"), node("dd", storage?.date || "미확인"),
      );
      const action = button("재고에서 삭제", () => run(async () => {
        await api.removeInventoryItem(item.id);
        closeDialog();
        inventoryMessage = `${item.displayName} 재고를 삭제했어요.`;
      }), "primary");
      action.disabled = !canWrite;
      footer.append(action);
      const message = operating ? note("이 입고 항목의 남은 수량을 재고 목록에서 삭제할까요?")
        : connectionState("pending", "이 식재료를 삭제하는 기능은 연동 예정이에요.");
      openDialog("식재료 삭제 확인", details, message, footer);
      return;
    }
    const form = node("form");
    const editor = node("div", undefined, "scenario-controls");
    const name = field("식재료명", { value: item.displayName });
    const packageAmount = operating && packageUnits.has(item.unit) && Number.isFinite(item.quantity);
    const shown = packageAmount ? Number(displayNumber.format(item.quantity).replaceAll(',', '')) : null;
    const quantity = field(operating ? "수량" : "수량 (g)", {
      type: "number", min: 0, max: 1000000, step: "any",
      value: packageAmount ? shown || "" : (operating ? item.quantity : item.quantity_g) ?? "",
    });
    const initialQuantity = quantity.input.value;
    if (packageAmount && !shown) quantity.input.placeholder = '0.1' + item.unit + ' 미만';
    const unitOptions = inventoryUnits.includes(item.unit) || !item.unit ? inventoryUnits : [...inventoryUnits, item.unit];
    const unit = field("단위", {value: item.unit || 'g', options: unitOptions.map(value => [value, value])});
    const received = field("보관일", { value: storage?.date || "미확인" });
    received.input.readOnly = true;
    name.input.readOnly = quantity.input.readOnly = !canWrite;
    name.input.required = true;
    name.input.maxLength = Math.max(150, item.displayName.length);
    unit.input.disabled = !canWrite;
    quantity.input.required = !packageAmount || !!shown;
    const weight = operating && packageWeightField(unit, name, item);
    const save = button("변경 저장", () => {}, "primary");
    save.type = "submit";
    save.disabled = !canWrite;
    footer.append(save);
    editor.append(name.wrap);
    if (operating) editor.append(received.wrap, unit.wrap, quantity.wrap, weight.wrap);
    else editor.append(quantity.wrap, received.wrap);
    form.append(editor);
    if (!operating) form.append(connectionState("pending", "기존 재고 수정은 연동 예정이에요."));
    form.append(footer);
    form.onsubmit = event => {
      event.preventDefault();
      if (!canWrite) return;
      run(async () => {
        const label = name.input.value.trim();
        const nextName = label !== item.displayName.trim() ? label : undefined;
        if (!label || label.toLowerCase() === "unknown" || (nextName && [...label].length > 150))
          throw new Error("식재료명을 1~150자로 입력해 주세요. unknown은 사용할 수 없어요.");
        const unchanged = quantity.input.value === initialQuantity;
        const value = unchanged ? item.quantity : quantity.input.valueAsNumber;
        if (!(value > 0)) throw new Error("수량은 0보다 크게 입력해 주세요. 재고를 없애려면 삭제를 선택해 주세요.");
        const nextUnit = unit.input.value !== item.unit ? unit.input.value : undefined;
        const capacity = weight.read();
        if (unchanged && !nextUnit && !nextName) {
          if (!capacity) return closeDialog();
          await api.confirmCapacity(item.id, capacity);
        } else {
          await api.updateInventoryQuantity(item.id, value, nextUnit, nextName, capacity);
        }
        closeDialog();
        inventoryMessage = nextName || capacity ? `${label} 식재료 정보를 변경했어요.` : `${item.displayName} 재고 수량을 변경했어요.`;
        await api.inventory();
      });
    };
    openDialog("식재료 수정", form);
  }
  function openInventoryForm() {
    const operating = window.KINI_DB_CONTRACT === "lg_kini_v2";
    const units = operating ? inventoryUnits : ['g', 'kg'];
    const form = node("form"),
      name = field("등록할 정확한 재료명"),
      qty = field(operating ? "수량" : "측정 중량", { type: "number", min: 0.001, max: 1000000, step: "any" }),
      unit = field("단위", { value: "g", options: units.map(value => [value, value]) }),
      confirm = checkbox(operating ? "재료명·수량·단위를 확인했습니다" : "재료명·실제 중량을 확인했습니다"),
      save = button("입고 확정", () => {}, "primary");
    save.type = "submit";
    name.input.required = qty.input.required = confirm.input.required = true;
    const weight = operating ? packageWeightField(unit, name) : null;
    form.append(name.wrap, qty.wrap, unit.wrap);
    if (weight) form.append(weight.wrap);
    form.append(note("보관일은 입고 확정일로 기록돼요."), confirm.wrap, save);
    form.onsubmit = (e) => {
      e.preventDefault();
      run(async () => {
        const saved = await api.addInventory(name.input.value.trim(), Number(qty.input.value), null, unit.input.value, weight?.read());
        inventoryMessage = lgKini || window.KINI_DB_CONTRACT === "lg_kini_v2"
          ? "식재료를 입고했어요." : `재고 항목 ${saved.inventory_item_id}을 등록했습니다.`;
        Object.assign(inventoryView, inventoryDefaults, { layout: inventoryView.layout });
        closeDialog();
        await api.inventory();
      });
    };
    openDialog("식재료 추가", form);
  }
  function openVisionConfirmation(event, ingredient) {
    const draft = api.visionConfirmation(event.event_id);
    const incoming = event.action === 'stock_in';
    const form = node('form');
    const qty = field('실제 측정 중량 (g)', { type: 'number', min: 0.001, max: 1000000, step: 'any', value: draft?.quantity_g ?? '' });
    const lots = (s.inventory?.items || []).filter(x => x.ingredient_id === ingredient.ingredient_id && x.quantity_g > 0);
    const lot = field('출고할 실제 재고', { value: draft?.inventory_item_id || '', options: [['', '재고 선택'], ...lots.map(x => [x.id, `#${x.id} · ${ingredientAmount(x.quantity_g)} · ${storageDateLabel(x.received_at)}`])] });
    const check = checkbox('표준 재료·실제 중량과 입출고 방향을 확인했습니다');
    const save = button('재고 확정', () => {}, 'primary');
    save.disabled = false;
    save.type = 'submit';
    qty.input.required = check.input.required = true;
    if (!incoming) lot.input.required = true;
    const ingredientName = formatIngredientName(ingredient.canonical_name || ingredient.name) || ingredient.ingredient_id;
    form.append(note(`표준 재료: ${ingredientName} · ${incoming ? '입고' : '출고'} · 인식 후보 #${event.event_id}`),
      note('인식 개수는 중량이 아닙니다. 실제 저울 중량을 입력하세요.'), qty.wrap,
      incoming ? note('보관일은 입고 확정일로 기록돼요.') : lot.wrap, check.wrap, save);
    const submit = async () => {
      const body = { ingredient_id: ingredient.ingredient_id, quantity_g: Number(qty.input.value) };
      if (!incoming) body.inventory_item_id = (lgKini || window.KINI_DB_CONTRACT === 'lg_kini_v2') ? lot.input.value : Number(lot.input.value);
      try {
        await api.confirmVision(event.event_id, api.visionConfirmation(event.event_id) || body);
      } catch (error) {
        if (api.visionConfirmation(event.event_id)) {
          for (const input of [qty.input, lot.input]) input.dataset.requestLocked = 'true';
          qty.input.disabled = lot.input.disabled = true;
          save.textContent = '같은 내용으로 확정 재시도';
        }
        throw error;
      }
      closeDialog();
      inventoryMessage = `인식 후보 #${event.event_id}의 ${incoming ? '입고' : '출고'}를 반영했습니다.`;
      await api.inventory();
    };
    if (draft) qty.input.disabled = lot.input.disabled = true;
    form.onsubmit = e => { e.preventDefault(); run(submit); };
    openDialog('인식 재료와 중량 확인', form);
  }
  function reviewVision(event) {
    const form = node('form'), name = field('확인한 표준 재료명');
    const next = button('표준 재료 확인', () => {}, 'primary');
    next.type = 'submit';
    name.input.required = true;
    form.append(note(`인식 후보: ${event.detected_label} · ${event.action === 'stock_in' ? '입고' : '출고'}`),
      note('인식 이름은 후보입니다. 실제 재료를 확인해 표준 재료명을 입력하세요.'), name.wrap, next);
    form.onsubmit = e => { e.preventDefault(); run(async () => {
      const ingredient = await api.resolveVisionIngredient(name.input.value.trim());
      openVisionConfirmation(event, ingredient);
    }); };
    openDialog('인식 후보 확인', form);
  }
  function pendingVision(root) {
    if (!Array.isArray(s.inventory?.pending_events) && window.KINI_DB_CONTRACT === "lg_kini_v2") return;
    const events = (s.inventory?.pending_events || []).filter(x => x.source === 'yolo');
    const card = panel(root, '인식 확인 대기');
    card.append(note('재료와 실제 g를 확인하기 전에는 재고에 반영되지 않습니다. 잘못 인식한 후보는 거절하세요.'));
    if (!events.length) card.append(note('확인 대기 중인 인식 후보가 없습니다.'));
    for (const event of events) {
      const row = node('div', undefined, 'button-row');
      row.append(node('span', `#${event.event_id} ${event.detected_label} · ${event.action === 'stock_in' ? '입고' : '출고'}`),
        button('재료·중량 확인', () => reviewVision(event)),
        button('인식 거절', () => run(async () => { await api.rejectVision(event.event_id); await api.inventory(); })));
      for (const control of row.querySelectorAll('button')) control.disabled = busy || active() || s.session.role === 'viewer';
      card.append(row);
    }
    if (s.inventory?.pending_vision_count > events.length)
      card.append(note('대기 중인 항목이 더 있습니다. 앞선 항목을 처리한 뒤 새로고침해 주세요.'));
  }
  function inventoryCategory(category) {
    return inventoryCategoryLabels.get(category) ?? category;
  }
  function isIngredientImage(value) {
    return typeof value === "string" && /^\/static\/images\/(?:ingredients|ingredient-thumbnails)\/[a-z0-9]+(?:-[a-z0-9]+)*\.webp$/.test(value);
  }
  function ingredientThumbnail(url, size = 80) {
    const thumbnail = node("span", undefined, "inventory-thumbnail");
    thumbnail.setAttribute("aria-hidden", "true");
    thumbnail.append(node("span", undefined, "ui-icon icon-inventory"));
    if (isIngredientImage(url)) {
      const photo = node("img", undefined, "inventory-item-photo");
      photo.alt = "";
      photo.loading = "lazy";
      photo.decoding = "async";
      photo.width = photo.height = size;
      photo.addEventListener("error", () => photo.remove(), { once: true });
      photo.src = url;
      thumbnail.append(photo);
    }
    return thumbnail;
  }
  function inventoryCard(item) {
    const entry = node("li");
    const card = button(undefined, () => openInventoryDetail(item), "inventory-card");
    card.setAttribute("aria-haspopup", "dialog");
    const label = node("span", undefined, "inventory-card-label");
    label.append(node("strong", item.displayName));
    if (window.KINI_DB_CONTRACT === "lg_kini_v2" && Number.isFinite(item.quantity))
      label.append(node("span", storedInventoryAmount(item), "inventory-card-amount"));
    card.append(ingredientThumbnail(item.image_url), label, badge(item.storage?.label || "보관일 미확인"));
    entry.append(card);
    return entry;
  }
  let inventoryPhotoPage = null;
  async function showInventoryPhotos(grid, items, offset = 0) {
    if (window.KINI_DB_CONTRACT !== "lg_kini_v2" || !api.inventoryPhotos || !s.session) return;
    const {session, inventory} = s;
    // Skip grids that are immediately replaced while filtering or resizing.
    await new Promise(resolve => setTimeout(resolve, 120));
    if (!grid.isConnected || session !== s.session || inventory !== s.inventory) return;
    const ids = items.map(item => item.id);
    const key = ids.join(",");
    if (inventoryPhotoPage?.session !== session || inventoryPhotoPage.inventory !== inventory ||
        inventoryPhotoPage.key !== key || inventoryPhotoPage.until <= Date.now()) {
      inventoryPhotoPage = {session, inventory, key, until: Date.now() + 30000, request: api.inventoryPhotos(ids)};
    }
    const page = inventoryPhotoPage;
    try {
      const {photos} = await page.request;
      if (!photos || !grid.isConnected || session !== s.session || inventory !== s.inventory) return;
      ids.forEach((id, index) => {
        const url = photos[id];
        if (typeof url !== "string" || !/^https:\/\/[a-z0-9-]+\.supabase\.co\/storage\/v1\/object\/sign\/fridge-photos\//i.test(url)) return;
        const thumbnail = grid.children[offset + index]?.querySelector(".inventory-thumbnail");
        if (!thumbnail) return;
        const photo = node("img", undefined, "inventory-item-photo");
        photo.alt = "";
        photo.referrerPolicy = "no-referrer";
        photo.decoding = "async";
        photo.onload = () => {
          if (thumbnail.isConnected && session === s.session && inventory === s.inventory)
            thumbnail.replaceChildren(photo);
        };
        photo.src = url;
      });
    } catch {
      // The catalog thumbnail stays visible if the optional photo service is offline.
      if (inventoryPhotoPage === page) inventoryPhotoPage = null;
    }
  }
  function compactInventoryColumns(grid) {
    const styles = getComputedStyle(grid);
    const gap = parseFloat(styles.columnGap);
    const cardWidth = parseFloat(styles.getPropertyValue("--inventory-card-min-width"));
    const columns = Math.floor((parseFloat(styles.width) + gap) / (cardWidth + gap));
    return Math.min(5, Math.max(1, columns));
  }
  const inventoryResizeObserver = new ResizeObserver(([{ target }]) => {
    const grid = $(".inventory-card-grid", target);
    if (grid && compactInventoryColumns(grid) !== Number(grid.style.getPropertyValue("--inventory-card-columns")))
      stockRows(target);
  });
  function inventoryDetailQuantity(item) {
    if (window.KINI_DB_CONTRACT === "lg_kini_v2") return storedInventoryAmount(item);
    if (item.quantity_g != null) return ingredientAmount(item.quantity_g, "g", " ");
    return lgKini ? `${ingredientAmount(item.quantity, item.unit, " ")} · 중량 미확인` : "중량 미확인";
  }
  function appendInventoryStorage(root, item) {
    if (item.storage) {
      const date = node("time", item.storage.date);
      date.dateTime = item.storage.date;
      root.append(date);
    }
    root.append(badge(item.storage?.label || "보관일 미확인"));
    if (!item.lots) appendStorageToggle(root, item);
  }
  // The popup and the table can be rebuilt independently during a save.
  const pendingStorage = new Map();
  function syncStorageToggle(input) {
    const id = input.dataset.storageLot;
    const item = s.inventory?.items.find(row => row.id === id);
    const pending = pendingStorage.get(id);
    const saving = Boolean(pending && pending.session === s.session);
    input.checked = saving ? pending.checked : (item?.storage_class_override ?? item?.storage_class) === "long_term";
    input.disabled = saving || busy || active() || !item || !s.session || s.session.role === "viewer";
    input.setAttribute("aria-busy", String(saving));
  }
  function appendStorageToggle(root, item) {
    if (window.KINI_DB_CONTRACT !== "lg_kini_v2") return;
    const { input, wrap } = checkbox("장기보관 식재료");
    input.dataset.storageLot = item.id;
    syncStorageToggle(input);
    input.onchange = async () => {
      const session = s.session;
      if (input.disabled || pendingStorage.get(item.id)?.session === session) return syncStorageToggle(input);
      const save = { session, checked: input.checked };
      pendingStorage.set(item.id, save);
      syncStorageToggle(input);
      const key = CSS.escape(item.id);
      document.querySelectorAll(`[data-storage-error="${key}"]`).forEach(alert => alert.remove());
      try {
        await api.setStorageClass(item.id, save.checked ? "long_term" : "regular");
      } catch (error) {
        if (!s.session) {
          closeDialog();
          errorMessage = "세션이 만료되었어요. 다시 로그인해 주세요.";
          render();
        } else if (s.session === session) {
          const alert = node("p", error.message || "장기보관 설정을 저장하지 못했어요.", "inline-warning");
          alert.dataset.storageError = item.id;
          alert.setAttribute("role", "alert");
          const target = document.querySelector(`dialog[open] [data-storage-lot="${key}"], .active [data-storage-lot="${key}"]`);
          if (target) target.closest("label").after(alert);
          else {
            alert.textContent = `${item.displayName} · ${alert.textContent}`;
            $("#main-content .active").prepend(alert);
          }
        }
      } finally {
        if (pendingStorage.get(item.id) === save) pendingStorage.delete(item.id);
        if (s.session === session)
          document.querySelectorAll(`[data-storage-lot="${key}"]`).forEach(syncStorageToggle);
      }
    };
    root.append(wrap);
  }
  function inventoryActions(item, className, lotOnly = false) {
    const manage = node("div", undefined, className);
    const controls = item.lots ? [
      ["입고별 관리", () => openInventoryDetail(item)],
    ] : [
      ["수정", () => inventoryEdit(item)],
      ["삭제", () => inventoryEdit(item, true)],
    ];
    if (lgKini) controls.length = 0;
    if (!lotOnly && item.has_nutrition !== false && item.ingredient_id !== null)
      controls.push(["영양 조회", () => showNutrition(item)]);
    for (const [label, action] of controls) {
      const control = button(label, action, "text-button");
      if (label === "입고별 관리") control.setAttribute("aria-haspopup", "dialog");
      else if (label !== "영양 조회") {
        control.setAttribute("aria-label", `${item.displayName} ${label}`);
        if (window.KINI_DB_CONTRACT === "lg_kini_v2")
          control.disabled = busy || active() || s.session.role === "viewer";
      }
      manage.append(control);
    }
    return manage;
  }
  function openInventoryDetail(item) {
    const details = node("dl", undefined, "readout inventory-popup-details");
    const storage = node("dd", undefined, "inventory-popup-storage");
    appendInventoryStorage(storage, item);
    details.append(
      node("dt", "분류"), node("dd", inventoryCategory(item.category) || "미제공"),
      node("dt", item.lots ? "총수량" : "수량"), node("dd", inventoryDetailQuantity(item)),
      node("dt", "보관일"), storage,
    );
    if (!item.lots) {
      openDialog(item.displayName, details, inventoryActions(item, "dialog-actions"));
      return;
    }
    const heading = node("div", undefined, "inventory-lot-heading");
    heading.append(node("h3", `입고 내역 ${item.lots.length}건`));
    if (item.has_nutrition !== false && item.ingredient_id !== null)
      heading.append(button("영양 조회", () => showNutrition(item), "text-button"));
    const list = node("ul", undefined, "inventory-lots");
    item.lots.forEach((lot, index) => {
      const row = node("li");
      const info = node("div", undefined, "inventory-lot-info");
      const time = lot.received_at.includes("T") ? new Date(lot.received_at).toLocaleTimeString("ko-KR", {
        timeZone: "Asia/Seoul", hour: "2-digit", minute: "2-digit",
      }) : "";
      info.append(node("strong", storedInventoryAmount(lot)), note(time || `입고 ${index + 1}`));
      const controls = node("div", undefined, "inventory-lot-controls");
      appendStorageToggle(controls, lot);
      controls.append(inventoryActions(lot, "table-actions", true));
      row.append(ingredientThumbnail(lot.image_url, 48), info, controls);
      list.append(row);
    });
    openDialog(item.displayName, details, heading, list);
    for (let offset = 0; offset < item.lots.length; offset += 10)
      showInventoryPhotos(list, item.lots.slice(offset, offset + 10), offset);
  }
  function inventoryTable(items) {
    const table = node("table", undefined, "inventory-table");
    const thead = node("thead"), labels = node("tr"), tbody = node("tbody");
    const columns = ["식재료명", "분류", "수량", "보관일", "관리"];
    for (const label of columns) {
      const th = node("th", label);
      th.scope = "col";
      labels.append(th);
    }
    const caption = node("caption", "보유 식재료 목록", "sr-only");
    table.append(caption, thead, tbody);
    thead.append(labels);
    for (const item of items) {
      const row = node("tr");
      const name = node("td", item.displayName, "item-name");
      const category = node("td", inventoryCategory(item.category) || "미제공");
      const quantity = node("td", inventoryDetailQuantity(item));
      const storage = node("td");
      appendInventoryStorage(storage, item);
      const actions = node("td");
      actions.append(inventoryActions(item, "table-actions"));
      const cells = [name, category, quantity, storage, actions];
      cells.forEach((cell, i) => { cell.dataset.label = columns[i]; });
      row.append(...cells);
      tbody.append(row);
    }
    return table;
  }
  function stockRows(root) {
    root.replaceChildren();
    const state = inventoryState();
    if (state) {
      root.append(state);
      return;
    }
    const query = inventoryView.query.trim().toLocaleLowerCase("ko-KR");
    const items = groupInventoryLots(s.inventory.items.map(item => ({ ...item, displayName: inventoryDisplayName(item) })).filter((item) =>
      item.quantity_g !== 0 &&
      [item.name, item.displayName].some(name => name.toLocaleLowerCase("ko-KR").includes(query)) &&
      (inventoryView.category === "all" || inventoryCategory(item.category) === inventoryView.category),
    ).map(item => ({ ...item, storage: storageInfo(item.received_at) })));
    if (!items.length) {
      root.append(connectionState("empty", "검색 조건에 맞는 식재료가 없어요."));
      return;
    }
    if (inventoryView.storageOrder === "oldest") items.sort(oldestStorageFirst);
    let grid = null;
    if (inventoryView.layout === "compact") {
      grid = node("ul", undefined, "inventory-card-grid");
      grid.setAttribute("role", "list");
      root.append(grid);
    }
    const columns = grid ? compactInventoryColumns(grid) : 0;
    const pageSize = grid ? columns * 2 : 5;
    const pages = Math.ceil(items.length / pageSize);
    inventoryView.page = Math.min(inventoryView.page, pages);
    const start = (inventoryView.page - 1) * pageSize;
    const visibleItems = items.slice(start, start + pageSize);
    if (grid) {
      grid.style.setProperty("--inventory-card-columns", columns);
      grid.append(...visibleItems.map(inventoryCard));
      showInventoryPhotos(grid, visibleItems);
    } else root.append(inventoryTable(visibleItems));
    const pagination = node("div", undefined, "pagination");
    const range = node("span", `${start + 1}–${start + visibleItems.length} / ${items.length}개`, "data-note");
    const change = (label, step, disabled) => {
      const control = button(label, () => {
        inventoryView.page += step;
        stockRows(root);
        root.querySelector(".pagination button:not(:disabled)")?.focus();
      });
      control.disabled = busy || disabled;
      return control;
    };
    pagination.append(range, change("이전", -1, inventoryView.page <= 1), change("다음", 1, inventoryView.page >= pages));
    root.append(pagination);
  }
  let fridgeReview = null;
  function canReviewFridgeObjects() {
    return window.KINI_DB_CONTRACT === "lg_kini_v2" && api.unknownFridgeObjects &&
      s.session && s.household?.id && s.session.role !== 'viewer' && !document.hidden &&
      !busy && !active() && !cookingGuide && !menuVoice.capture && !document.querySelector('dialog[open]') &&
      !document.activeElement?.matches('input, textarea, select, [contenteditable=true]');
  }
  function fridgeCrop(state, id) {
    const cached = state.photos.get(id);
    if (cached && cached.until > Date.now()) return cached.promise;
    const promise = api.unknownFridgePhoto(id).catch(error => {
      state.photos.delete(id);
      throw error;
    });
    state.photos.set(id, {promise, until: Date.now() + 90000});
    return promise;
  }
  function removeFridgeReview(state, id) {
    state.ids = state.ids.filter(key => key !== id);
    state.photos.delete(id);
    state.next = 0;
    renderFridgeReview();
  }
  function reviewAction(state, id, action) {
    if (state !== fridgeReview || state.session !== s.session || busy || active()) return;
    state.shown.add(id);
    const dismiss = action === 'dismiss';
    const submit = () => run(async () => {
      if (state.shared) {
        try {
          await api.reviewFridgeObject(id, action);
        } catch (error) {
          if (error.status === 409 && state === fridgeReview) {
            removeFridgeReview(state, id);
            closeDialog();
          }
          throw error;
        }
      }
      if (state !== fridgeReview) return;
      if (dismiss) {
        state.hidden.add(id);
        removeFridgeReview(state, id);
        inventoryMessage = '확인 대기 목록에서 제외했어요.';
      } else {
        state.deferred.add(id);
        inventoryMessage = state.shared ? '확인 대기 목록에 저장했어요.' : '다음 촬영 전까지 이 화면에서 다시 확인할 수 있어요.';
      }
      closeDialog();
    });
    if (!dismiss) return submit();
    const choices = node('div', undefined, 'fridge-object-actions');
    choices.append(button('취소', closeDialog), button('목록에서 삭제', submit, 'primary'));
    openDialog('확인 대기 목록에서 삭제할까요?',
      note(state.shared ? '이 물건은 등록되지 않아요. 보유 재고는 그대로 유지돼요.' :
        '현재 화면에서만 숨겨져요. 새로고침하면 다시 보일 수 있어요.'), choices);
  }
  function renderFridgeReview() {
    const card = $('#fridge-review');
    if (!card) return;
    const state = fridgeReview;
    card.hidden = state?.session !== s.session || !state?.ids.length;
    if (card.hidden) { card.replaceChildren(); return; }
    const total = state.ids.length;
    const pages = Math.ceil(total / 3);
    state.page = Math.min(state.page, pages - 1);
    const title = node('h2', '확인 대기');
    title.append(badge(`${total}건`));
    card.replaceChildren(title);
    if (!state.shared) card.append(note('현재 촬영한 물건만 보여요. 새로 촬영하면 목록이 바뀔 수 있어요.'));
    for (const id of state.ids.slice(state.page * 3, state.page * 3 + 3)) {
      const row = node('div', undefined, 'fridge-review-row');
      const thumb = node('div', '불러오는 중', 'fridge-review-thumb');
      const info = node('div');
      const date = new Date(state.times[id] || NaN);
      const time = node('time', '촬영 시각 미확인');
      if (Number.isFinite(date.valueOf())) {
        time.dateTime = date.toISOString();
        time.textContent = date.toLocaleString('ko-KR', {timeZone:'Asia/Seoul', month:'long',day:'numeric', hour:'numeric',minute:'2-digit'});
      }
      info.append(note('촬영 시각'), time);
      const actions = node('div', undefined, 'button-row');
      actions.append(button('등록', () => openFridgeObject(id), 'primary'),
        button('삭제', () => reviewAction(state, id, 'dismiss')));
      row.append(thumb, info, actions);
      card.append(row);
      const failed = () => { thumb.textContent = '사진 없음'; };
      fridgeCrop(state, id).then(({url}) => {
        if (!thumb.isConnected || state !== fridgeReview) return;
        const image = node('img');
        image.alt = '확인 대기 중인 물건';
        image.referrerPolicy = 'no-referrer';
        image.onerror = failed;
        image.src = url;
        thumb.replaceChildren(image);
      }).catch(failed);
    }
    if (pages > 1) {
      const pager = node('nav', undefined, 'recommendation-pager');
      pager.setAttribute('aria-label', '확인 대기 페이지');
      const move = step => { state.page += step; renderFridgeReview(); };
      const prev = button('이전', () => move(-1));
      const next = button('다음', () => move(1));
      prev.disabled = busy || !state.page;
      next.disabled = busy || state.page === pages - 1;
      pager.append(prev, note(`${state.page + 1} / ${pages}`), next);
      card.append(pager);
    }
  }
  async function checkFridgeObjects() {
    if (!canReviewFridgeObjects()) return;
    if (fridgeReview?.session !== s.session) {
      fridgeReview = {session: s.session, ids: [], shown: new Set(), hidden: new Set(), photos: new Map(),
        page: 0, next: 0, loading: false, times: {}, deferred: new Set()};
    }
    const state = fridgeReview;
    if (state.loading || Date.now() < state.next) return;
    state.loading = true;
    state.next = Date.now() + 15000;
    try {
      const {objects, shared, captured_at, deferred, needs_name} = await api.unknownFridgeObjects();
      if (state !== fridgeReview || state.session !== s.session || !Array.isArray(objects)) return;
      state.shared = Boolean(shared);
      state.times = captured_at || {};
      state.deferred = new Set(deferred || []);
      state.hidden = new Set(objects.filter(id => state.hidden.has(id)));
      state.ids = objects.filter(id => !state.hidden.has(id)).sort((a,b) =>
        (Date.parse(state.times[b]) || 0) - (Date.parse(state.times[a]) || 0));
      state.shown = new Set(objects.filter(id => state.shown.has(id) || state.deferred.has(id)));
      for (const id of state.photos.keys()) if (!state.ids.includes(id)) state.photos.delete(id);
      renderFridgeReview();
      const next = state.ids.find(id => needs_name?.[id] === true && !state.shown.has(id));
      if (next && canReviewFridgeObjects()) openFridgeObject(next);
    } catch (error) {
      if (error.status === 401 && !s.session) render();
      state.next = Date.now() + 60000;
    } finally {
      state.loading = false;
    }
  }
  function openFridgeObject(id) {
    const state = fridgeReview;
    if (!id || !state || state.session !== s.session || busy || active()) return;
    state.shown.add(id);
    const form = node('form', undefined, 'fridge-object-form');
    const photo = node('div', undefined, 'fridge-object-photo');
    const name = field('물건 이름');
    name.input.placeholder = '예: 귤, 수분 크림';
    name.input.maxLength = 150;
    name.input.autocomplete = 'off';
    const count = field('수량', {type: 'number', value: 1, min: 0.001, max: 1000000, step: 'any'});
    count.input.inputMode = 'decimal';
    const unit = field('단위', {value: '개', options: inventoryUnits.map(value => [value, value])});
    unit.input.onchange = () => { count.input.max = unit.input.value === 'kg' ? '1000' : '1000000'; };
    name.input.required = count.input.required = true;
    const amount = node('div', undefined, 'fridge-object-count');
    amount.append(count.wrap, unit.wrap);
    const later = state.deferred.has(id) ? button('닫기', closeDialog) :
      button('나중에', () => reviewAction(state, id, 'defer'));
    const save = button('등록하기', () => {}, 'primary');
    save.type = 'submit';
    const actions = node('div', undefined, 'fridge-object-actions');
    actions.append(later, save);
    const skip = button('등록하지 않기', () => reviewAction(state, id, 'dismiss'), 'skip-object');
    const weight = packageWeightField(unit, name);
    form.append(photo, note('원하는 이름과 수량을 입력해 주세요. 목록에 없는 물건도 등록할 수 있어요.'), name.wrap, amount, weight.wrap, actions, skip);
    if (!state.shared) form.append(note('나중에 선택 시 다음 촬영 전까지만 확인 대기 목록에서 볼 수 있어요.'));
    openDialog('사진 속 물건을 확인해 주세요', form);
    const visible = () => state.session === s.session && form.isConnected && dialog.open;
    const removePending = () => removeFridgeReview(state, id);
    const loadPhoto = async () => {
      photo.replaceChildren(note('사진을 불러오고 있어요.'));
      const failed = () => {
        state.photos.delete(id);
        if (visible()) photo.replaceChildren(note('사진을 불러오지 못했어요.'), button('사진 다시 보기', loadPhoto));
      };
      try {
        const result = await fridgeCrop(state, id);
        if (!visible()) return;
        const image = node('img');
        image.alt = '냉장고에서 촬영한 물건';
        image.referrerPolicy = 'no-referrer';
        image.onerror = failed;
        image.src = result.url;
        photo.replaceChildren(image);
      } catch (error) {
        if (error.status === 401 && !s.session) { closeDialog(); render(); }
        else if (error.status === 409 && visible()) {
          removePending();
          form.replaceChildren(note(error.message), button('닫기', closeDialog));
        } else failed();
      }
    };
    form.onsubmit = event => {
      event.preventDefault();
      if (!visible()) return;
      const label = name.input.value.trim();
      const quantity = count.input.valueAsNumber;
      run(async () => {
        if (!label || label.toLowerCase() === 'unknown') throw Error('물건 이름을 입력해 주세요.');
        try {
          await api.registerFridgeObject(id, label, quantity, unit.input.value, weight.read());
        } catch (error) {
          if (error.status === 409 && visible()) {
            removePending();
            closeDialog();
          }
          throw error;
        }
        if (state.session !== s.session) return;
        removePending();
        inventoryMessage = `${label} ${quantity}${unit.input.value} 입고 완료`;
        closeDialog();
        await api.inventory();
      }, actions);
    };
    void loadPhoto();
  }
  setInterval(checkFridgeObjects, 15000);
  document.addEventListener('visibilitychange', checkFridgeObjects);

  async function openFridgePhotos() {
    const content = node('div', undefined, 'fridge-photos');
    const message = node('p', '최근 사진을 불러오고 있어요.');
    message.setAttribute('role', 'status');
    content.append(message);
    openDialog('냉장고 보기', content);
    const session = s.session;
    try {
      const result = await api.latestFridgePhotos();
      if (!content.isConnected || s.session !== session) return;
      content.replaceChildren();
      if (!result.photos.length) content.append(note('아직 촬영된 사진이 없어요. 냉장고 문을 닫은 뒤 다시 확인해 주세요.'));
      for (const photo of result.photos) {
        const figure = node('figure');
        const image = node('img');
        image.alt = '문이 닫힌 후 촬영된 냉장고 내부';
        image.referrerPolicy = 'no-referrer';
        image.onload = () => { if (s.session !== session) image.remove(); };
        image.onerror = () => {
          image.remove();
          if (content.isConnected && s.session === session)
            figure.append(note('사진을 불러오지 못했어요. 새로고침해 주세요.'));
        };
        image.src = photo.url;
        const caption = node('figcaption', undefined, 'data-note');
        const timestamp = node('time', new Date(photo.captured_at).toLocaleString('ko-KR', { timeZone: 'Asia/Seoul' }));
        timestamp.dateTime = photo.captured_at;
        caption.append('촬영 시각 · ', timestamp);
        figure.append(image, caption);
        content.append(figure);
      }
      content.append(button('새로고침', openFridgePhotos));
    } catch (error) {
      if (!content.isConnected || s.session !== session) return;
      message.textContent = error.message || '냉장고 사진을 불러오지 못했어요.';
      content.append(button('다시 시도', openFridgePhotos));
    }
  }
  function inventory(root) {
    const add = button("+ 식재료 추가", openInventoryForm, "primary");
    add.disabled = busy || active() || s.session.role === "viewer";
    const actions = node('div', undefined, 'button-row');
    if (window.KINI_DB_CONTRACT === 'lg_kini_v2') {
      const photo = button('냉장고 보기', openFridgePhotos);
      photo.setAttribute('aria-haspopup', 'dialog');
      actions.append(photo);
    }
    actions.append(add);
    if (inventoryMessage) {
      const confirmation = node("p", inventoryMessage, "inline-success");
      confirmation.setAttribute("role", "status");
      root.append(confirmation);
    }
    heading(root, "식재료 관리", "냉장고 속 식재료의 수량과 보관일을 확인하세요.", actions);
    if (window.KINI_DB_CONTRACT === 'lg_kini_v2' && s.session.role !== 'viewer') {
      const review = node('section', undefined, 'card scenario-section fridge-review');
      review.id = 'fridge-review';
      root.append(review);
      renderFridgeReview();
    }
    const card = panel(root, "보유 식재료");
    const toolbar = node("div", undefined, "inventory-toolbar");
    const search = field("식재료 검색", { type: "search", value: inventoryView.query });
    search.input.placeholder = "재료 이름";
    search.wrap.classList.add("inventory-search");
    search.wrap.firstElementChild.classList.add("sr-only");
    const available = new Set((s.inventory?.items || []).filter(item => item.quantity_g !== 0)
      .map(item => inventoryCategory(item.category)).filter(Boolean));
    if (s.inventoryStatus === "ready" && inventoryView.category !== "all" && !available.has(inventoryView.category)) {
      inventoryView.category = "all";
      inventoryView.page = 1;
    }
    const list = node("div", undefined, "inventory-list");
    list.id = "inventory-results";
    list.setAttribute("aria-live", "polite");
    const filters = (label, key, options, onSelect) => {
      const group = node("div", undefined, "button-row filters");
      group.setAttribute("role", "group");
      group.setAttribute("aria-label", label);
      for (const [value, title] of options) {
        const filter = button(title, () => {
          inventoryView[key] = value;
          if (key !== "layout") inventoryView.page = 1;
          for (const choice of group.children) choice.setAttribute("aria-pressed", String(choice === filter));
          onSelect?.(title);
          stockRows(list);
        }, "filter");
        filter.disabled = busy;
        filter.setAttribute("aria-pressed", String(inventoryView[key] === value));
        filter.setAttribute("aria-controls", list.id);
        group.append(filter);
      }
      return group;
    };
    const cardHeading = node("div", undefined, "inventory-card-heading");
    const viewSwitch = filters("식재료 보기 방식", "layout", [["compact", "간단히 보기"], ["detail", "상세보기"]]);
    viewSwitch.classList.add("inventory-view-switch");
    cardHeading.append(card.firstElementChild, viewSwitch);
    card.prepend(cardHeading);
    search.input.oninput = () => {
      inventoryView.query = search.input.value;
      inventoryView.page = 1;
      stockRows(list);
    };
    const order = field("보관일 정렬", {
      value: inventoryView.storageOrder,
      options: [["default", "기본 순서"], ["oldest", "오래 보관한 순"]],
    });
    order.wrap.firstElementChild.classList.add("sr-only");
    order.input.disabled = busy;
    order.input.onchange = () => {
      inventoryView.storageOrder = order.input.value;
      inventoryView.page = 1;
      stockRows(list);
    };
    const searchRow = node("div", undefined, "inventory-search-row");
    searchRow.append(search.wrap, order.wrap);
    toolbar.append(searchRow);
    if (available.size) {
      const disclosure = node("details", undefined, "inventory-category");
      const summary = node("summary");
      const showSelection = title => {
        summary.textContent = title;
        summary.setAttribute("aria-label", `식재료 분류 · ${title}`);
      };
      showSelection(inventoryView.category === "all" ? "전체" : inventoryView.category);
      const options = [["all", "전체"], ...Array.from(available, category => [category, category])];
      disclosure.open = inventoryView.categoryOpen;
      disclosure.ontoggle = () => { inventoryView.categoryOpen = disclosure.open; };
      disclosure.append(summary, filters("식재료 분류", "category", options, showSelection));
      toolbar.append(disclosure);
    }
    card.append(toolbar);
    if (!available.size && s.inventory?.items.some(item => item.quantity_g !== 0))
      card.append(note("분류가 등록된 식재료가 없어요. 재료 이름으로 검색할 수 있어요."));
    card.append(list);
    stockRows(list);
    inventoryResizeObserver.observe(list);
    if (s.inventoryStatus === 'ready') pendingVision(root);
  }
  function showNutrition(item) {
    run(async () => {
      const v = await api.nutrition(item.name, item.ingredient_id);
      const content = node("div");
      content.append(node("h3", formatIngredientName(v.food_name)));
      const available = recipeDetailNutrients.filter(([key]) => v[key] != null);
      nutrition(content, v, available);
      content.append(note(`출처: ${v.source || "미제공"}`), note(v.match_note || ""), note(`기준량: ${v.serving_size || "미제공"}`));
      openDialog("영양 조회", content);
    });
  }
  async function accountFeedbackDialog(receipt) {
    openDialog("식후 평가", connectionState("loading", "저장된 평가를 확인하고 있어요."));
    let result;
    await run(async () => { result = await api.mealFeedback(receipt.record_id); });
    if (!$("#scenario-dialog").open || !s.session) return;
    const body = $("#dialog-body");
    if (!result) {
      body.replaceChildren(button("평가 다시 불러오기", () => feedbackDialog(receipt)));
      return;
    }

    const names = [...new Set(receipt.items.map(item => item.member_name).filter(Boolean))];
    const form = node("form", undefined, "meal-feedback-form");
    const canSave = s.session.role !== "viewer";
    const fields = [
      ["taste", "맛", [["bad", "별로예요"], ["okay", "보통이에요"], ["good", "맛있어요"]]],
      ["salt", "간", [["bland", "싱거워요"], ["balanced", "적당해요"], ["salty", "짜요"]]],
      ["difficulty", "난이도", [["easy", "쉬웠어요"], ["normal", "보통이에요"], ["hard", "어려웠어요"]]],
    ];
    const values = Object.fromEntries(fields.map(([key]) => [key, result.feedback?.[key] ?? null]));
    const status = note(result.feedback ? "저장된 내 평가입니다." : "");
    status.setAttribute("role", "status");
    const actions = node("div", undefined, "dialog-actions");
    const close = button(canSave && !result.feedback ? "평가 건너뛰기" : "닫기", closeDialog);
    const save = button("평가 저장", () => {}, "primary");
    save.type = "submit";
    const updateSave = () => { save.disabled = !canSave || !Object.values(values).some(Boolean); };
    updateSave();
    for (const [key, label, choices] of fields) {
      const section = node("section");
      section.setAttribute("role", "group");
      section.setAttribute("aria-label", label);
      const options = node("div", undefined, "button-row");
      for (const [value, text] of [...choices, [null, "이 항목 건너뛰기"]]) {
        const option = button(text, () => {
          values[key] = value;
          for (const choice of options.children)
            choice.setAttribute("aria-pressed", String(choice === option));
          status.textContent = "";
          updateSave();
        }, "filter");
        option.setAttribute("aria-pressed", String(values[key] === value));
        option.disabled = !canSave;
        options.append(option);
      }
      section.append(node("h3", label), options);
      form.append(section);
    }
    form.onsubmit = (event) => {
      event.preventDefault();
      if (save.disabled) return;
      run(async () => {
        await api.mealFeedback(receipt.record_id, values);
        status.textContent = "평가를 저장했어요.";
        close.textContent = "닫기";
      });
    };
    actions.append(close, save);
    form.append(status, actions);
    const meal = receipt.recipe_name || "식사";
    body.replaceChildren(note(`평가 대상 · ${meal}${names.length ? ` / ${names.join(", ")}` : ""}`), form);
    (canSave ? form.querySelector("button") : close).focus();
  }
  function refreshNutritionReport() {
    if (s.reportsStatus === "loading") return;
    return loadViewData(() => reloadReports());
  }
  let viewLoadEpoch = 0;
  async function loadViewData(action) {
    const session = s.session, view = current, ticket = ++viewLoadEpoch;
    try {
      const pending = action();
      render();
      await pending;
    } catch (error) {
      if (s.session === session && current === view && ticket === viewLoadEpoch) {
        errorMessage = error.message;
        errorStatus = error.status || 0;
      }
    } finally {
      if (!busy) render();
    }
  }
  function intakeTrack(amount, maximum, minimum = null) {
    const track = node("span", undefined, "nutrition-track");
    track.setAttribute("aria-hidden", "true");
    if (minimum !== null) {
      track.classList.add("has-range");
      track.style.setProperty("--range-start", `${(minimum / maximum) * 100}%`);
    }
    const fill = node("span", undefined, "nutrition-fill");
    fill.style.width = `${Math.max(0, Math.min(amount / maximum, 1)) * 100}%`;
    track.append(fill);
    return track;
  }
  function nutritionAmount(amount, unit) {
    if (!Number.isFinite(amount)) return node("p", "미제공", "nutrition-amount is-unavailable");
    const value = node("p", undefined, "nutrition-amount");
    value.append(`${displayNumber.format(amount)} `, node("span", unit));
    return value;
  }
  function reportEnergy(root, summary, dailyTarget, targetShare, comparison) {
    const section = node("section", undefined, "energy-report");
    const target = comparison ? comparison.targets.energy_kcal
      : Number.isFinite(dailyTarget) && targetShare > 0 ? Math.round(dailyTarget) * targetShare : null;
    const stored = (comparison?.meal_count ?? summary.meal_record_count) > 0;
    const energy = summary.nutrition_totals.energy_kcal;
    const hasEnergy = stored && Number.isFinite(energy);
    const hasTarget = Number.isFinite(target) && target > 0;
    const comparable = !comparison || comparison.nutrition_totals.energy_kcal != null;
    const content = node("div", undefined, "energy-report-main");
    const reading = node("div", undefined, "energy-report-reading");
    reading.append(node("h3", "섭취 열량"));
    if (stored) reading.append(nutritionAmount(energy, "kcal"));
    else reading.append(node("p", "저장된 식사 없음", "energy-report-empty"));
    content.append(reading);
    if (hasTarget || hasEnergy) {
      const reference = node("div", undefined, "energy-report-reference");
      if (hasTarget) reference.append(note(comparison ? "기록한 끼니 기준" : "열량 목표"),
        node("strong", formatAmount(target, "kcal")));
      else reference.append(note("목표 미설정"));
      content.append(reference);
    }
    section.append(content);
    if (hasEnergy && hasTarget && comparable) {
      const bar = node("div", undefined, "energy-report-progress");
      const track = intakeTrack(energy, target);
      const over = energy > target;
      if (over) track.classList.add("over-reference");
      bar.append(track, badge(over ? `${formatAmount(energy - target, "kcal")} 초과`
        : `${Math.round((energy / target) * 100)}%`, over ? "warning" : "neutral"));
      section.append(bar);
    } else if (hasEnergy && hasTarget) section.append(note("일부 열량 미제공"));
    if (!stored) section.append(note(`${reportRangeLabel()}간 저장된 식사 기록이 없어요.`));
    root.append(section);
  }
  function reportNutritionRows(root, totals, person, targetShare, today, comparison) {
    if (!totals && !targetShare) return;
    const section = node("section", undefined, "nutrition-metrics");
    const heading = node("header", undefined, "nutrition-metrics-heading");
    heading.append(node("h3", "영양소별 섭취량"),
      note(comparison ? "기록한 끼니 기준" : today ? "하루 기준" : "기록한 날의 합산 기준"));
    section.append(heading);
    const cards = node("ul", undefined, "nutrition-metric-grid");
    cards.setAttribute("role", "list");
    let showRangeLegend = false;
    for (const [key, label, unit] of [
      ["carbohydrate_g", "탄수화물", "g"], ["protein_g", "단백질", "g"], ["fat_g", "지방", "g"],
      ["sodium_mg", "나트륨", "mg"], ["fiber_g", "식이섬유", "g"],
    ]) {
      const consumed = totals?.[key];
      const card = node("li", undefined, "nutrition-metric");
      const name = node("div", undefined, "nutrition-metric-heading");
      name.append(node("strong", label));
      card.append(name, nutritionAmount(consumed, unit));
      const target = (comparison ? comparison.targets : person.targets)?.[key];
      const range = (comparison ? comparison.target_ranges : person.target_ranges)?.[key];
      const source = person.target_sources?.[key];
      const demo = source === "demo" || (range && person.target_sources?.energy_kcal === "demo");
      const maximum = (range?.max ?? target) * targetShare;
      const minimum = range ? range.min * targetShare : null;
      if (maximum > 0) {
        const amount = range
          ? `${displayNumber.format(minimum)}–${displayNumber.format(maximum)}`
          : displayNumber.format(maximum);
        const rangeLabel = key === "protein_g" ? "계획 범위" : "적정 범위";
        const kind = range ? rangeLabel : {
          sodium_mg: "관리 기준",
          protein_g: source === "kdri_table" ? "권장량" : "목표",
        }[key] || "설정 목표";
        const criterion = node("p", undefined, "nutrition-metric-reference");
        criterion.append(node("span", demo ? `${kind} · 데모값` : kind),
          node("strong", `${amount} ${unit}`));
        card.append(criterion);
        const comparableIntake = comparison ? comparison.nutrition_totals[key] : consumed;
        if (Number.isFinite(comparableIntake)) {
          const track = intakeTrack(comparableIntake, maximum, minimum);
          if ((range || key === "sodium_mg") && comparableIntake > maximum) {
            track.classList.add("over-reference");
            name.append(badge(range ? "범위 초과" : "관리 기준 초과", "warning"));
          }
          card.append(track);
          showRangeLegend ||= Boolean(range);
        } else if (consumed != null) {
          card.append(note("일부 기록 미제공"));
        }
      } else card.append(note(targetShare > 0 && consumed != null && key !== "fiber_g" ? "기준 미설정" : "비교 기준 없음"));
      cards.append(card);
    }
    section.append(cards);
    if (showRangeLegend) section.append(note("진한 막대는 섭취량, 옅은 구간은 적정·계획 범위예요."));
    root.append(section);
  }
  const balanceLabels = {
    met: ["적정", "positive"],
    below: ["부족", "warning"],
    below_range: ["범위 미만"],
    within_range: ["범위 내", "positive"],
    above_range: ["범위 초과"],
    caution: ["주의", "danger"],
    partial: ["기록 더 필요"],
    no_target: ["기준 미설정"],
    no_records: ["기록 없음"],
    unavailable: ["미제공"],
  };
  const energyBalanceLabels = {
    below: ["목표 미만"],
    met: ["목표 이상"],
  };
  const balanceMetrics = [...reportNutrients, ["fiber_g", "식이섬유", "g"]];

  function selectReportMember(memberId) {
    if (reportMember === memberId) return;
    reportMember = memberId;
    refreshNutritionReport();
  }

  function familyBalance(root, summary) {
    const mealCount = member => member.meal_comparison?.meal_count ?? member.meal_record_count;
    const recorded = summary.members.filter(member => mealCount(member) > 0).length;
    const dates = summary.start_date === summary.end_date
      ? summary.start_date : `${summary.start_date} ~ ${summary.end_date}`;
    root.append(note(`${dates} · 한국 시간 · ${summary.members.length}명 중 ${recorded}명 식사 기록`));
    if (!summary.members.length) {
      root.append(connectionState("empty", "등록된 가족 구성원이 없어요."));
      return;
    }
    const scroll = node("div", undefined, "family-balance-scroll");
    scroll.tabIndex = 0;
    scroll.setAttribute("role", "region");
    scroll.setAttribute("aria-label", "구성원별 영양 상태 표");
    const table = node("table", undefined, "family-balance");
    table.style.setProperty("--family-member-count", summary.members.length);
    const thead = node("thead"), header = node("tr"), tbody = node("tbody");
    const nutrient = node("th", "영양소");
    nutrient.scope = "col";
    header.append(nutrient);
    for (const member of summary.members) {
      const th = node("th");
      th.scope = "col";
      const count = mealCount(member);
      const recordedMeals = count ? `${count}끼 기록` : "기록 없음";
      const comparedDays = member.complete_day_count ? ` · 비교 ${member.complete_day_count}일` : "";
      const detail = button("", () => selectReportMember(member.member_id), "outline family-balance-member");
      const countLabel = node("span", recordedMeals + comparedDays, "family-balance-member-count");
      countLabel.id = `field-label-${++fieldId}`;
      const arrow = node("span", "›", "family-balance-member-arrow");
      arrow.setAttribute("aria-hidden", "true");
      detail.setAttribute("aria-label", member.member_name);
      detail.setAttribute("aria-describedby", countLabel.id);
      detail.append(node("strong", member.member_name), countLabel, arrow);
      th.append(detail);
      header.append(th);
    }
    thead.append(header);
    for (const [key, label, unit] of balanceMetrics) {
      const row = node("tr"), th = node("th", label);
      th.scope = "row";
      row.append(th);
      for (const member of summary.members) {
        const cell = node("td");
        const state = member.nutrition_balance?.[key] || (mealCount(member) ? "partial" : "no_records");
        const energyLabel = key === "energy_kcal" ? energyBalanceLabels[state] : undefined;
        const comparisonLabel = member.meal_comparison && state === "below" ? ["기준 미만", "warning"] : undefined;
        cell.append(badge(...(energyLabel ?? comparisonLabel ?? balanceLabels[state] ?? balanceLabels.partial)));
        const amount = member.nutrition_totals[key];
        if (member.meal_record_count && amount != null) cell.append(note(formatAmount(amount, unit)));
        row.append(cell);
      }
      tbody.append(row);
    }
    table.append(thead, tbody);
    scroll.append(table);
    if (summary.external_nutrition_count)
      root.append(note("외식에서 환산한 영양값을 포함한 기록 기준 합계예요."));
    const comparison = summary.members.some(member => member.meal_comparison);
    root.append(scroll, note(comparison ? nutritionBasisNote
      : "수치는 조회 기간에 기록한 섭취량 합계예요. 목표와 범위는 아침·점심·저녁을 모두 기록한 날의 하루 평균과 비교해요. 나트륨은 한 끼 또는 하루 기준 초과도 표시해요."));
  }

  const nutritionBasisNote = "영양소별로 값이 있는 음식만 합산하고, 해당 끼니마다 하루 기준의 1/3을 적용해요.";

  function familyMenu(root) {
    const memberIds = s.household.members.map(member => member.id);
    const result = s.result;
    const sameFamily = result?.participant_ids?.length === memberIds.length &&
      memberIds.every(id => result.participant_ids.includes(id));
    const candidate = sameFamily && result.status === "recommendations_available" && result.recommendations[0];
    if (!candidate) return;
    const card = panel(root, "가족 맞춤 영양 보완 메뉴");
    card.append(node("h3", candidate.name));
    if (candidate.data_quality === "demo_data") card.append(badge("예시 데이터"));
    const { protein_g, sodium_mg } = candidate.nutrition_per_serving;
    card.append(note(`1인분 단백질 ${formatAmount(protein_g, "g")} · 나트륨 ${formatAmount(sodium_mg, "mg")}`));
  }

  function familyMealCaption(record) {
    const [, month, day] = record.meal_date?.split("-") || [];
    const date = month && day ? `${Number(month)}월 ${Number(day)}일` : "";
    const names = [...new Set(record.items.filter(item => item.servings !== 0).map(item => item.member_name))];
    return [date, mealLabels[record.meal_type], names.join(", ")].filter(Boolean).join(" · ");
  }

  function appendMealDeletion(detail, record) {
    if(window.KINI_DB_CONTRACT!=='lg_kini_v2' || !api.previewDeletion)return;
    for(const person of record.participants || []){
      const remove=button(`${person.name || person.member_name || '선택한 가족'}의 이 식사 삭제`,()=>
        openPrivateDeletion('meal',record.record_id,record.recipe_name || '식사',person.id || person.member_id));
      remove.disabled=busy || active() || s.session.role==='viewer';
      detail.append(remove);
    }
  }

  function showFamilyMeal(record) {
    const detail = node("div", undefined, "recipe-detail");
    detail.append(note(familyMealCaption(record)));
    if (record.meal_type === "external") {
      for (const item of record.items) {
        const portion = item.portion;
        const amount = portion
          ? `${portion.source === "estimated" ? "약 " : ""}${displayNumber.format(portion.amount)}${portion.unit === "ml" ? "mL" : portion.unit}`
          : "먹은 양 미기록";
        detail.append(note(`${item.member_name} · ${amount}`));
      }
      if (record.food_reference) {
        detail.append(note(`영양 기준 · ${record.food_reference.name} · 식품 영양 DB`));
        if (record.food_reference.basis_estimated) detail.append(note("원자료 100mL를 100g으로 계산했어요."));
        detail.append(node("h3", "외식 영양 합계"));
        nutrition(detail, record.nutrition_totals, [...reportNutrients, ["fiber_g", "식이섬유", "g"]]);
      }
      appendMealDeletion(detail,record);
      openDialog(record.recipe_name || "외식 기록", detail);
      return;
    }
    const nutritionSourceNotes = {
      published_recipe: "원본 레시피 영양값 기준 추정",
      published_recipe_adjusted: "원본 레시피 영양값에 재료 변경 반영",
      published_recipe_fallback: "미확인 영양값은 원본 레시피 기준으로 추정",
      confirmed_cooking_plan: "확정한 조리안 영양값 기준 추정",
      confirmed_cooking_plan_adjusted: "확정한 조리안 영양값에 재료 변경 반영",
    };
    for (const item of record.items) {
      const serving = item.servings == null ? "섭취량 미기록" : `${displayNumber.format(item.servings)}인분`;
      const basis = nutritionSourceNotes[item.estimate?.nutrition_source];
      detail.append(note([item.member_name, record.items.length > 1 && item.name, serving, basis].filter(Boolean).join(" · ")));
    }
    detail.append(node("h3", "기록된 영양 합계"));
    nutrition(detail, record.nutrition_totals, reportNutrients);
    detail.append(button("식후 평가", () => feedbackDialog(record)));
    appendMealDeletion(detail,record);
    openDialog(record.recipe_name || "식사", detail);
  }

  function familyReport(root, status, summary, history) {
    const chart = panel(root, "우리 가족 영양 밸런스");
    if (status !== "ready") {
      chart.append(connectionState("loading", "저장된 영양 기록을 불러오고 있어요."));
    } else if (!summary) {
      chart.append(connectionState("error", "저장된 영양 기록을 불러오지 못했어요."),
        button("영양 기록 다시 불러오기", refreshNutritionReport));
    } else {
      familyBalance(chart, summary);
      if (summary.excluded_invalid_timestamp_count)
        chart.append(note(`날짜를 확인할 수 없는 식사 ${summary.excluded_invalid_timestamp_count}건은 집계에서 제외했어요.`));
    }
    familyMenu(root);
    reportMeals(root, status, history, true);
  }
  function familyMealList(root, records) {
    const list = node("ul", undefined, "family-meals");
    for (const record of records) {
      const row = node("li");
      const action = button(undefined, () => showFamilyMeal(record), "text-button family-meal-button");
      const text = node("span", undefined, "family-meal-copy");
      const arrow = node("span", "›", "family-meal-arrow");
      arrow.setAttribute("aria-hidden", "true");
      action.dataset.recordId = String(record.record_id);
      action.setAttribute("aria-haspopup", "dialog");
      text.append(node("strong", record.recipe_name || "식사"), node("span", familyMealCaption(record), "data-note"));
      action.append(text, arrow);
      row.append(action);
      list.append(row);
    }
    root.append(list);
  }
  function feedbackWindow(title, ...children) {
    openDialog(title, ...children);
    // These new controls are created at the end of an async action. They are
    // not in run()'s original control list and must become usable on arrival.
    for (const control of $("#dialog-body").querySelectorAll("button")) control.disabled = false;
  }
  function feedbackDialog(receipt) {
    if (s.data?.feedbackEnabled) return run(() => sharedFeedbackDialog(receipt));
    return accountFeedbackDialog(receipt);
  }
  async function sharedFeedbackDialog(receipt) {
    const detail = await api.mealDetail(receipt.record_id);
    const participants = detail.participants || [];
    if (!participants.length) throw Error("식사 참여자를 확인할 수 없습니다.");
    const existing = await api.feedback(receipt.record_id, participants[0].id);
    const panel = node("div", undefined, "feedback-preview");
    panel.append(note("이 식사에 공유되는 평가 1건입니다. 다른 참여자도 같은 평가를 조회·수정합니다."));
    const respondent = field("응답하는 식사 참여자", {
      value: existing.member_id,
      options: participants.map(person => [person.id, person.name]),
    });
    respondent.input.disabled = existing.revision > 0;
    panel.append(respondent.wrap);
    if (existing.revision > 0) panel.append(note("최초 응답자는 유지되며, 수정은 같은 평가를 대체합니다."));
    const ratings = { ...existing.ratings };
    for (const [dimension, label, choices] of [
      ["taste", "맛", [["taste_dissatisfied", "별로예요"], ["taste_neutral", "보통이에요"], ["taste_satisfied", "맛있어요"]]],
      ["seasoning", "간", [["seasoning_bland", "싱거워요"], ["seasoning_balanced", "적당해요"], ["seasoning_salty", "짜요"]]],
      ["difficulty", "난이도", [["difficulty_easy", "쉬웠어요"], ["difficulty_moderate", "보통이에요"], ["difficulty_hard", "어려웠어요"]]],
    ]) {
      const section = node("section");
      section.setAttribute("aria-label", label);
      section.append(node("h3", label));
      const row = node("div", undefined, "button-row");
      const controls = [];
      for (const [code, text] of [...choices, [null, "이 항목 건너뛰기"]]) {
        const choice = button(text, () => {
          ratings[dimension] = code;
          for (const [value, element] of controls) element.setAttribute("aria-pressed", String(value === code));
        }, "filter");
        choice.setAttribute("aria-pressed", String((ratings[dimension] || null) === code));
        controls.push([code, choice]); row.append(choice);
      }
      section.append(row); panel.append(section);
    }
    panel.append(note("맛은 이 메뉴의 추천 순위에, 간·난이도는 조리 안내에만 반영합니다. 안전·영양 제한은 유지합니다."));
    const save = button(existing.status === "submitted" ? "평가 수정 저장" : "평가 저장", () => run(async () => {
      if (!Object.values(ratings).some(Boolean)) throw Error("평가할 항목을 하나 이상 선택하거나 건너뛰어 주세요.");
      const result = await api.saveFeedback(receipt.record_id, Number(respondent.input.value), {
        status: "submitted", expected_revision: existing.revision, ratings,
      });
      if (current === "report") await reloadReports(reportMealOffset);
      feedbackWindow("평가 저장 완료", note("이 식사의 평가를 저장했습니다. 다음 추천부터 반영하며 수정·재시도로 평가 횟수가 늘어나지 않습니다."),
        note(`평가 버전 ${result.revision}`), button("닫기", closeDialog));
    }), "primary");
    panel.append(save, button(existing.revision > 0 ? "닫기 · 기존 평가 유지" : "평가 건너뛰기", closeDialog),
      button("최신 평가 다시 불러오기", () => feedbackDialog(receipt)));
    feedbackWindow(existing.status === "submitted" ? "식후 평가 수정" : "식후 평가", panel);
  }
  const mealPageSize = 3;
  const historyBatchSize = 7 * mealPageSize;
  async function reloadReports(offset = 0) {
    const family = reportMember === "all";
    reportMealOffset = offset;
    const pending = api.loadReports({
      period: reportPeriod,
      member_id: family ? null : reportMember,
      limit: historyBatchSize,
      offset: offset - offset % historyBatchSize,
    });
    render();
    const history = await pending;
    if (history === s.history && offset > 0 && offset >= history.total) {
      // A record may have been removed since the previous page was loaded.
      const last = Math.max(0, Math.ceil(history.total / mealPageSize) - 1) * mealPageSize;
      if (last < history.offset) return reloadReports(last);
      reportMealOffset = last;
    }
    return history;
  }

  function openExternalMeal() {
    const choices = node("div", undefined, "external-meal-methods");
    choices.append(button("카메라로 찍기", () => externalMealForm("photo"), "outline"),
      button("갤러리에서 선택", () => externalMealForm("gallery"), "outline"),
      button("메뉴 이름 입력", () => externalMealForm("text"), "outline"));
    openDialog("외식 기록", choices);
  }

  async function prepareMealPhoto(file, preview) {
    const url = URL.createObjectURL(file);
    const image = new Image();
    try {
      image.src = url;
      await image.decode();
      const scale = Math.min(1, 960 / Math.max(image.naturalWidth, image.naturalHeight));
      preview.width = Math.max(1, Math.round(image.naturalWidth * scale));
      preview.height = Math.max(1, Math.round(image.naturalHeight * scale));
      preview.getContext("2d").drawImage(image, 0, 0, preview.width, preview.height);
      const jpeg = await new Promise(resolve => preview.toBlob(resolve, "image/jpeg", 0.82));
      if (!jpeg || jpeg.size > 900 * 1024) throw Error("Photo is too large");
      return jpeg;
    } catch {
      throw Error("사진을 읽을 수 없어요. 다른 사진을 선택하거나 메뉴 이름을 입력해 주세요.");
    } finally {
      URL.revokeObjectURL(url);
    }
  }

  function externalMealNutrition(menu, participants) {
    const root = node("section", undefined, "external-meal-nutrition");
    const status = note("");
    status.setAttribute("role", "status");
    const find = button("영양 정보 찾기", () => lookup());
    const candidates = field("영양 기준", { options: [] });
    const estimate = note("");
    estimate.setAttribute("aria-live", "polite");
    const amounts = node("details");
    amounts.open = true;
    const rows = node("div", undefined, "external-meal-amounts");
    amounts.append(node("summary", "개인별 섭취량"), rows);
    root.append(find, status, candidates.wrap, estimate, amounts);
    const servingFields = new Map();
    let options = [], food = null, suggested = null, pending = null;
    const foodRef = item => ({ food_id: item.food_id, release_id: item.release_id });
    const unit = () => food.basis_unit === "ml" ? "mL" : food.basis_unit;
    const selectedMembers = () => participants.filter(person => person.input.checked);
    // The API accepts whole g/mL. Use the same rounded amount for the preview and save.
    const amountFor = quantity => Math.round(suggested * Math.round(quantity * 100) / 100);
    const calories = amount => formatAmount(food.nutrition.energy_kcal * amount / food.basis_amount, "kcal");

    function showEstimate() {
      const selected = selectedMembers();
      let total = 0;
      for (const person of selected) {
        const { input, result } = servingFields.get(person.id);
        input.setCustomValidity("");
        result.textContent = "";
        if (!suggested || !input.validity.valid) continue;
        const amount = amountFor(input.valueAsNumber);
        if (amount < 1 || amount > 5000) {
          result.textContent = `환산량이 1~5,000${unit()} 범위에 들도록 인분을 조정해 주세요.`;
          input.setCustomValidity(result.textContent);
          continue;
        }
        result.textContent = `약 ${calories(amount)}`;
        total += amount;
      }
      estimate.hidden = !suggested || !selected.length;
      if (estimate.hidden) return;
      const complete = selected.every(person => servingFields.get(person.id).input.validity.valid);
      estimate.textContent = `1인분 약 ${suggested}${unit()} 기준` +
        (complete && selected.length > 1 ? ` · 합계 약 ${calories(total)}` : "");
    }

    function servingField(person) {
      const line = node("div", undefined, "external-meal-amount");
      const { wrap, input } = field(`${person.name} · 먹은 인분 (필수)`,
        { type: "number", min: 0.01, max: 100, step: 0.01, value: 1 });
      input.inputMode = "decimal";
      input.required = true;
      input.oninput = showEstimate;
      input.oninvalid = () => { amounts.open = true; };
      const result = note("");
      result.setAttribute("aria-live", "polite");
      line.append(wrap, result);
      return { line, input, result };
    }

    function showAmounts() {
      const selected = selectedMembers();
      amounts.hidden = !selected.length;
      amounts.open = true;
      rows.replaceChildren(...selected.map(person => {
        if (!servingFields.has(person.id)) servingFields.set(person.id, servingField(person));
        return servingFields.get(person.id).line;
      }));
      showEstimate();
    }

    function reset() {
      pending?.abort();
      pending = null;
      options = [];
      food = null;
      suggested = null;
      candidates.wrap.hidden = true;
      status.textContent = "";
      find.hidden = false;
      find.disabled = !menu.input.value.trim();
      showEstimate();
    }

    async function lookup(ref) {
      const name = menu.input.value.trim();
      if (!name || pending) return;
      reset();
      const request = new AbortController();
      pending = request;
      find.disabled = true;
      status.textContent = "메뉴의 영양 정보와 기준량을 확인하고 있어요.";
      try {
        const reply = await api.externalMealNutrition(name, ref, request.signal);
        if (pending !== request || !root.isConnected) return;
        options = reply.foods;
        food = reply.nutrition_storage_available ? reply.selected : null;
        suggested = food && reply.suggested_amount > 0 ? reply.suggested_amount : null;
        candidates.input.replaceChildren();
        const empty = node("option", "음식을 선택해 주세요");
        empty.value = "";
        candidates.input.append(empty);
        for (const [index, item] of options.entries()) {
          const label = [item.name, item.category,
            `${displayNumber.format(item.basis_amount)}${item.basis_unit === "ml" ? "mL" : item.basis_unit}당 ${formatAmount(item.nutrition.energy_kcal, "kcal")}`];
          const option = node("option", label.filter(Boolean).join(" · "));
          option.value = String(index);
          candidates.input.append(option);
        }
        if (food) candidates.input.value = String(options.findIndex(item =>
          item.food_id === food.food_id && item.release_id === food.release_id));
        candidates.wrap.hidden = !reply.nutrition_storage_available || options.length === 0 || (options.length === 1 && !!food);
        find.hidden = !!suggested;
        status.textContent = !options.length ? "메뉴를 찾지 못했어요. 인분만 기록할 수 있어요."
          : !reply.nutrition_storage_available ? "영양 정보를 저장할 수 없어 인분만 기록해요."
          : !food ? "영양을 계산하려면 먹은 음식과 가까운 영양 기준을 선택해 주세요."
          : !suggested ? "1인분 기준량을 알 수 없어 영양값 없이 인분만 기록해요."
          : candidates.wrap.hidden ? `영양 기준 · ${food.name} · ${displayNumber.format(food.basis_amount)}${unit()}당 ${calories(food.basis_amount)}` : "";
        showEstimate();
      } catch (error) {
        if (pending !== request || !root.isConnected) return;
        status.textContent = (error.message || "메뉴의 영양 정보를 불러오지 못했어요.") + " 인분만 기록할 수 있어요.";
        if (!s.session) {
          closeDialog();
          render();
        }
      } finally {
        if (pending === request) {
          pending = null;
          find.disabled = !menu.input.value.trim();
        }
      }
    }

    candidates.input.onchange = () => {
      if (candidates.input.value === "") return lookup();
      return lookup(foodRef(options[Number(candidates.input.value)]));
    };
    menu.input.addEventListener("input", reset);
    menu.input.addEventListener("change", () => lookup());
    for (const person of participants) person.input.addEventListener("change", showAmounts);
    showAmounts();
    reset();
    return {
      root, lookup, reset,
      loading: () => !!pending,
      payload() {
        const servings = selectedMembers().map(person => ({
          member_id: person.id, quantity: servingFields.get(person.id).input.valueAsNumber,
        }));
        if (!suggested) return { servings };
        const portions = servings.map(({ member_id, quantity }) => ({
          member_id, amount: amountFor(quantity), unit: food.basis_unit, source: "estimated",
        }));
        return { food_ref: foodRef(food), portions, servings };
      },
    };
  }

  function externalMealForm(method) {
    const form = node("form");
    const requestId = api.newExternalMealId();
    const menu = field("메뉴 이름");
    menu.input.required = true;
    menu.input.maxLength = 80;
    menu.input.placeholder = "예: 돈가스";
    const today = new Date().toLocaleDateString("sv-SE", { timeZone: "Asia/Seoul" });
    const date = field("식사 날짜", { type: "date", value: today, max: today });
    const mealSlot=field('식사 끼니',{options:[['breakfast','아침'],['lunch','점심'],['dinner','저녁']]});
    date.input.required = true;
    const people = node("fieldset", undefined, "external-meal-people");
    people.append(node("legend", "먹은 사람"));
    const participants = s.household.members.map(member => {
      const item = checkbox(member.name);
      people.append(item.wrap);
      return { id: member.id, name: member.name, input: item.input };
    });
    const mealNutrition = externalMealNutrition(menu, participants);
    let inputMethod = "text";
    let photo = null;
    let pick;
    if (method === "photo" || method === "gallery") {
      pick = field("음식 사진", { type: "file" });
      pick.input.accept = "image/*";
      if (method === "photo") pick.input.setAttribute("capture", "environment");
      const preview = node("canvas", undefined, "external-meal-photo");
      preview.hidden = true;
      preview.setAttribute("aria-label", "선택한 음식 사진 미리보기");
      const status = note("");
      status.classList.add("external-meal-photo-status");
      status.setAttribute("role", "status");
      const recognize = button("사진으로 메뉴 찾기", async () => {
        let recognized = false;
        let manualEntry = false;
        await run(async () => {
          status.textContent = "음식 이름을 확인하고 있어요.";
          try {
            const { menu_name } = await api.identifyExternalMeal(photo);
            if (menu_name) {
              menu.input.value = menu_name;
              inputMethod = "photo";
              recognized = true;
            }
            manualEntry = !menu_name;
            status.textContent = menu_name ? "찾은 메뉴 이름을 확인하거나 수정해 주세요." : "음식 이름을 직접 입력해 주세요.";
          } catch (error) {
            if (![429, 503].includes(error.status)) {
              status.textContent = "";
              throw error;
            }
            manualEntry = true;
            status.textContent = error.status === 429
              ? "사진 인식 호출 한도에 도달했어요. 아래에 메뉴 이름을 직접 입력해 주세요."
              : "지금은 사진 인식을 사용할 수 없어요. 아래에 메뉴 이름을 직접 입력해 주세요.";
          }
        }, recognize);
        if (manualEntry && form.isConnected) menu.input.focus();
        if (recognized && form.isConnected) {
          mealNutrition.reset();
          await mealNutrition.lookup();
        }
      }, "outline");
      recognize.disabled = true;
      pick.input.onchange = async () => {
        await run(async () => {
          photo = null;
          inputMethod = "text";
          preview.hidden = true;
          status.textContent = "";
          const file = pick.input.files?.[0];
          if (!file) return;
          photo = await prepareMealPhoto(file, preview);
          preview.hidden = false;
        }, pick.wrap);
        recognize.disabled = !photo;
      };
      form.append(pick.wrap, preview, note("메뉴를 찾을 때 선택한 사진을 AI 분석에 사용해요."), recognize, status);
    }
    const save = button("외식 기록 저장", () => {}, "primary");
    save.type = "submit";
    save.disabled = !participants.length;
    const actions = node("div", undefined, "button-row");
    actions.append(button("입력 방법 변경", openExternalMeal, "outline"), save);
    form.append(menu.wrap, date.wrap, mealSlot.wrap, people, mealNutrition.root, actions);
    form.onsubmit = event => {
      event.preventDefault();
      if (mealNutrition.loading()) return;
      const participantIds = participants.filter(person => person.input.checked).map(person => person.id);
      return run(async () => {
        if (!participantIds.length) throw Error("먹은 사람을 한 명 이상 선택해 주세요.");
        const { record_id } = await api.saveExternalMeal({ request_id: requestId, menu_name: menu.input.value.trim(),
          meal_date: date.input.value, meal_slot:mealSlot.input.value,
          participant_ids: participantIds, input_method: inputMethod, ...mealNutrition.payload() });
        closeDialog();
        const record = await api.mealDetail(record_id);
        reportPeriod = "week";
        reportMember = "all";
        await reloadReports();
        await refreshRecentMeals();
        showFamilyMeal(record);
      }, actions);
    };
    openDialog("외식 기록", form);
    pick?.input.click();
  }

  function changedIngredientNutrition(row, change) {
    const facts = change.input_facts;
    if (!facts || !Number.isFinite(facts.input_g)) return;
    const metrics = recipeDetailNutrients.filter(([key]) => Number.isFinite(facts.nutrition?.[key]));
    const summary = [];
    if (Number.isFinite(facts.grams_per_unit)) {
      const ref = facts.reference_name ? facts.reference_name + " " : "";
      summary.push(ref + "1" + change.unit + " 약 " + recipeGrams.format(facts.grams_per_unit) + "g 기준");
    }
    if (change.unit !== "g") summary.push(recipeGrams.format(facts.input_g) + "g");
    if (Number.isFinite(facts.nutrition?.energy_kcal))
      summary.push(formatAmount(facts.nutrition.energy_kcal, "kcal"));
    if (!metrics.length) {
      if (summary.length) row.append(note(summary.join(" · ")));
      return;
    }
    const detail = node("details", undefined, "batch-ingredient-nutrition");
    detail.append(node("summary", summary.join(" · ") || "재료 영양 보기"));
    detail.append(note("입력한 재료량 기준이에요. 개인별 영양은 먹은 비율에 따라 계산해요."));
    nutrition(detail, facts.nutrition, metrics);
    row.append(detail);
  }

  function editBatchIntake(batch) {
    const form = node("form", undefined, "batch-intake");
    const header = node("div", undefined, "batch-intake-heading");
    header.append(node("h3", batch.menu_name), note([batch.cooked_on, mealLabels[batch.meal_slot]].join(" · ")));
    form.append(header);
    if (batch.changes?.length) {
      const changes = node("section", undefined, "batch-intake-changes");
      changes.append(node("h4", "조리 중 바꾼 재료"));
      for (const change of batch.changes) {
        const person = batch.members.find(m => m.member_id === change.member_id);
        const name = change.replaces ? change.replaces + " → " + change.name : change.name;
        const amount = window.KiniCookingReviewUI.changeAmount(change);
        const row = node("div", undefined, "batch-intake-change");
        row.append(node("strong", (person ? person.name + " · " : "") + name + " " + amount));
        if (change.weight_unknown) row.append(badge("중량 미확인"));
        changedIngredientNutrition(row, change);
        changes.append(row);
      }
      form.append(changes);
    } else {
      form.append(note("조리 중 바꾼 재료가 없어요."));
    }
    if (batch.energy_unavailable)
      form.append(note("식사 기록은 저장할 수 있지만 이 요리의 열량은 합계에 포함되지 않아요."));
    form.append(note("이 요리 전체를 100%로 보고 각자 먹은 비율을 입력해 주세요. 같은 날 같은 끼니에 기록한 음식이 있으면 함께 저장돼요. 0%인 가족의 기록은 바뀌지 않아요."));
    if (batch.personalized) form.append(note("개인별 재료가 달라 각자 배분된 양까지 입력할 수 있어요."));
    const fields = node("div", undefined, "batch-intake-fields");
    const inputs = batch.members.map(person => {
      const max = batch.personalized ? Math.floor(person.ratio * 100 + 1e-9) : 100;
      const control = field(person.name + " (%)", {type:"number", min:0, max, step:1,
        value:Math.floor(person.ratio * 100 + 1e-9)});
      control.input.required = true;
      control.input.inputMode = "numeric";
      if (batch.personalized) control.wrap.append(note("최대 " + max + "%"));
      fields.append(control.wrap);
      return {person, input:control.input};
    });
    if (!batch.personalized) {
      const remainder = 100 - inputs.reduce((sum, row) => sum + row.input.valueAsNumber, 0);
      const fraction = row => row.person.ratio * 100 - row.input.valueAsNumber;
      [...inputs].sort((a,b) => fraction(b) - fraction(a)).slice(0,remainder)
        .forEach(row => { row.input.valueAsNumber += 1; });
    }
    const totals = node("p", undefined, "batch-intake-total");
    totals.setAttribute("aria-live", "polite");
    const save = button("식사 기록 저장", null, "primary");
    save.type = "submit";
    function update() {
      const valid = inputs.every(row => row.input.validity.valid);
      const total = inputs.reduce((sum,row) => sum + row.input.valueAsNumber, 0);
      save.disabled = busy || !valid || total <= 0 || total > 100;
      totals.dataset.invalid = String(save.disabled);
      totals.textContent = !valid ? "각자 먹은 비율을 입력 범위 안에서 확인해 주세요." :
        total > 100 ? "먹은 양이 100%를 넘었어요. " + (total-100) + "%를 줄여 주세요." :
        !total ? "한 명 이상 먹은 양을 입력해 주세요." : "먹은 양 " + total + "% · 남은 음식 " + (100-total) + "%";
    }
    form.oninput = update;
    form.append(fields, totals, note("남은 음식은 섭취 영양에 포함하지 않아요."), save);
    form.onsubmit = event => {
      event.preventDefault();
      update();
      if (save.disabled) return;
      run(async () => {
        await api.finishCookingMeal(null, {id:batch.session_id,
          percentages:inputs.map(({person,input})=>({member_id:person.member_id,percent:input.valueAsNumber}))});
        closeDialog();
        reportMember = "all";
        mealReminderState.owner = null;
        await Promise.all([reloadReports(),api.loadRecentMeals()]);
      }, save);
    };
    update();
    openDialog("식사 기록하기", form);
  }
  function pendingIntakes(root, batches) {
    if (!batches?.length) return;
    const box = panel(root, "섭취량 입력 대기");
    box.classList.add("pending-intakes");
    const list = node("div", undefined, "pending-cooking");
    const pager = node("nav", undefined, "recommendation-pager");
    pager.setAttribute("aria-label","섭취량 입력 대기 페이지");
    const prev = button("←", () => show(index-1)), next = button("→", () => show(index+1));
    const label = node("span");
    prev.setAttribute("aria-label","이전 조리 기록");
    next.setAttribute("aria-label","다음 조리 기록");
    const pages = Math.ceil(batches.length / mealPageSize);
    let index = 0;
    function show(page) {
      index = Math.max(0, Math.min(page,pages-1));
      list.replaceChildren();
      for (const batch of batches.slice(index*mealPageSize,(index+1)*mealPageSize)) {
        const row = node("div"), copy = node("div");
        copy.append(node("strong",batch.menu_name),
          note([batch.cooked_on,mealLabels[batch.meal_slot],batch.members.map(m=>m.name).join(", ")].join(" · ")));
        row.append(copy, button("섭취량 입력", () => editBatchIntake(batch)));
        list.append(row);
      }
      prev.disabled = !index;
      next.disabled = index === pages-1;
      label.textContent = (index+1) + " / " + pages;
    }
    show(0);
    box.append(list);
    if (pages > 1) { pager.append(prev,label,next); box.append(pager); }
  }
  function report(root) {
    const external = lgKini || window.KINI_DB_CONTRACT === "lg_kini_v2"
      ? button("외식 기록", openExternalMeal, "primary external-meal-add") : null;
    if (external) external.disabled = busy;
    heading(root, "영양 관리", "가족 구성원별 영양과 조리·식사 기록을 확인하세요.", external);
    const controls = node("div", undefined, "report-controls");
    const filter = node("div", undefined, "button-row report-picker");
    filter.setAttribute("role", "group");
    filter.setAttribute("aria-label", "영양 현황 대상");
    for (const [key, label] of [["all", "우리 가족"], ...s.household.members.map(member => [member.id, member.name])]) {
      const choice = button(label, () => loadViewData(() => { reportMember = key; return reloadReports(); }), "filter");
      choice.setAttribute("aria-pressed", String(reportMember === key));
      filter.append(choice);
    }
    controls.append(filter);
    root.append(controls);
    if (s.household.period_reports_enabled && reportMember !== 'all') {
      const actions = node('div', undefined, 'button-row');
      for (const [kind,label] of [['weekly','지난주 보고서'],['monthly','지난달 보고서']])
        actions.append(button(label, () => run(async () => {
          const value = await api.periodReport(kind, reportMember,{aiConsent:featureConsent('report_ai', reportMember)});
          const report = value.reports[0], box = node('div');
          box.append(note(`${report.period.start} ~ ${report.period.end} · 기록된 날 기준`));
          const sectionNames = {fill:'채워 볼 영양소',reduce:'줄여 볼 영양소',tips:'다음 주 식사 습관',
            favorites:'좋아하는 음식의 기록',dislikes:'피하는 음식의 기록',patterns:'끼니 패턴',
            nutrition_status:'기록된 날의 영양 상태',plan:'다음 달 관리 계획',weekly_trend:'주차별 하루 평균'};
          for (const [key,item] of Object.entries(report.sections)) {
            if (sectionNames[key] && item.length) box.append(node('h3',sectionNames[key]));
            if (typeof item === 'string') box.append(node('p', item));
            if (Array.isArray(item)) for (const row of item) {
              if (typeof row === 'string') box.append(node('p', row));
              else {
                const line = node('section');
                if (row.label || row.title || row.name) line.append(node('h3', row.label || row.title || row.name));
                if (row.message || row.comment) line.append(node('p', row.message || row.comment));
                if (row.count != null) line.append(note(`기록 ${row.count}회`));
                if (row.evidence?.length) line.append(note(row.evidence.join(' · ')));
                if (row.foods_to_add?.length) line.append(node('p',`곁들일 음식: ${row.foods_to_add.join(', ')}`));
                if (row.foods_to_reduce?.length) line.append(node('p',`줄여 볼 메뉴: ${row.foods_to_reduce.join(', ')}`));
                if (row.week_start) {
                  line.append(note(`${row.week_start} ~ ${row.week_end} · 계산 가능한 날 ${row.complete_days}일`));
                  nutrition(line,row.daily_mean,[...reportNutrients,['sugar_g','당류','g'],['fiber_g','식이섬유','g']]);
                }
                for (const action of row.actions || []) line.append(node('p', action));
                box.append(line);
              }
            }
          }
          for (const notice of report.notices) box.append(note(notice));
          box.append(note(value.notice), note(report.disclaimer));
          if(report.analysis.unassigned_external?.record_count){
            const extra=report.analysis.unassigned_external;
            box.append(node('h3','끼니 미지정 외식'),note(`${extra.record_count}건 · 하루 기록 완전성 판단에서는 제외해요.`));
            nutrition(box,extra.nutrition_totals,[...reportNutrients,['sugar_g','당류','g'],['fiber_g','식이섬유','g']]);
          }
          openDialog(report.title, box);
        })));
      root.append(actions);
    }
    const period = node("div", undefined, "button-row report-period");
    period.setAttribute("role", "group");
    period.setAttribute("aria-label", "영양 조회 기간");
    for (const [key, label] of [["week", "최근 7일"], ["month", "최근 한 달"]]) {
      const choice = button(label, () => loadViewData(() => { reportPeriod = key; return reloadReports(); }), "filter");
      choice.setAttribute("aria-pressed", String(reportPeriod === key));
      if (key === "month") choice.title = "오늘을 포함한 최근 30일";
      period.append(choice);
    }
    controls.append(period);
    if (s.reportsStatus === "error") {
      root.append(connectionState("error", s.reportsError || "저장된 기록을 조회하지 못했습니다. 기록이 없다는 뜻은 아닙니다."));
      root.append(button("조회 재시도", () => loadViewData(() => reloadReports())));
      return;
    }
    if (!s.nutritionReport || !s.history) {
      root.append(connectionState("loading", "저장된 식사 이력과 영양 리포트를 조회하고 있습니다."));
      return;
    }
    const storedReport = s.nutritionReport;
    const person = s.household.members.find(member => member.id === reportMember);
    const status = s.reportsStatus, summary = storedReport, history = s.history;
    if (!person) {
      familyReport(root, status, summary, history);
      return;
    }
    const chart = panel(root, `${person.name}의 최근 영양 현황`);
    chart.classList.add("nutrition-overview");
    const chartHeading = node("header", undefined, "nutrition-overview-heading");
    const chartTitle = node("div");
    const dates = node("p", undefined, "data-note");
    const date = value => {
      const time = node("time", value);
      time.dateTime = value;
      return time;
    };
    dates.append(date(summary.start_date));
    if (summary.start_date !== summary.end_date) dates.append(" ~ ", date(summary.end_date));
    dates.append(" · 한국 시간");
    chartTitle.append(chart.firstElementChild, dates);
    chartHeading.append(chartTitle);
    chart.append(chartHeading);
    const totals = summary.meal_record_count ? summary.nutrition_totals : null;
    const today = summary.period === "today";
    const comparison = summary.members.find(member => member.member_id === person.id)?.meal_comparison;
    const targetShare = comparison ? Number(comparison.meal_count > 0) : today ? 1 : (summary.recorded_regular_meal_count ?? 0) / 3;
    const mealCount = comparison?.meal_count ?? summary.meal_record_count;
    if (mealCount > 0) chartHeading.append(badge(`식사 기록 ${mealCount}건`));
    reportEnergy(chart, summary, person.targets?.energy_kcal, targetShare, comparison);
    reportNutritionRows(chart, totals, person, targetShare, today, comparison);
    if (totals || mealCount) {
      if (comparison) chart.append(note(nutritionBasisNote));
      else if (!today) chart.append(note(`${reportRangeLabel()} 중 식사를 기록한 날만 목표에 포함돼요.`));
      if (summary.external_nutrition_count) chart.append(note("외식에서 환산한 영양값을 포함한 기록 기준 합계예요."));
      if (!comparison && totals && Object.values(totals).includes(null))
        chart.append(note("일부 기록의 영양 정보가 누락되어 해당 합계를 표시할 수 없어요."));
    }
    if (summary.excluded_invalid_timestamp_count)
      chart.append(note(`날짜를 확인할 수 없는 식사 ${summary.excluded_invalid_timestamp_count}건은 집계에서 제외했어요.`));

    reportMeals(root, status, history, false);
  }
  function reportRangeLabel() {
    return reportPeriod === "month" ? "최근 30일" : "최근 7일";
  }
  function reportMeals(root, status, history, family) {
    pendingIntakes(root, s.nutritionReport.pending_cooking);
    const meals = panel(root, family ? "최근 가족 식사 기록" : "식사 기록 저장 확인");
    meals.classList.add("nutrition-bottom");
    if (status !== "ready") {
      meals.append(connectionState("loading", "저장된 식사 기록을 불러오고 있어요."));
    } else if (!history) {
      meals.append(connectionState("error", "저장된 식사 기록을 불러오지 못했어요."),
        button("식사 기록 다시 불러오기", refreshNutritionReport));
    } else if (!history.records.length) {
      meals.append(connectionState("empty", `${reportRangeLabel()}간 저장된 식사 기록이 없어요.`));
    } else {
      mealHistoryPages(meals, history, family);
    }
  }
  function mealHistoryPages(meals, history, family) {
    const start = history.offset ?? 0;
    const total = history.total ?? start + history.records.length;
    const pages = Math.ceil(total / mealPageSize);
    const records = node("div");
    const pager = node("nav", undefined, "recommendation-pager");
    pager.setAttribute("aria-label", "식사 기록 페이지");
    const previous = button("←", () => move(-1));
    const next = button("→", () => move(1));
    previous.setAttribute("aria-label", "이전 식사 기록");
    next.setAttribute("aria-label", "다음 식사 기록");
    const pageNumber = note("");
    pageNumber.setAttribute("aria-live", "polite");
    pager.append(previous, pageNumber, next);
    meals.append(records);
    if (pages > 1) meals.append(pager);

    function showPage() {
      const index = reportMealOffset - start;
      records.replaceChildren();
      const page = history.records.slice(index, index + mealPageSize);
      if (family) familyMealList(records, page);
      else mealList(records, page, true);
      pageNumber.textContent = `${reportMealOffset / mealPageSize + 1} / ${pages}`;
      previous.disabled = busy || reportMealOffset === 0;
      next.disabled = busy || reportMealOffset + mealPageSize >= total;
    }

    async function move(direction) {
      const offset = reportMealOffset + direction * mealPageSize;
      if (offset < start || offset >= start + history.records.length) {
        await loadViewData(() => reloadReports(offset));
      } else {
        reportMealOffset = offset;
        showPage();
      }
      const heading = $(".nutrition-bottom h2");
      if (heading && reportMealOffset === offset) {
        heading.tabIndex = -1;
        heading.focus({ preventScroll: true });
        heading.scrollIntoView({ block: "start" });
      }
    }
    showPage();
  }
  const { activityLevels, activityHint } = window.KiniFamilySetup;
  function activityRadioField(selected) {
    const group = node("fieldset", undefined, "activity-field");
    const hint = note(activityHint);
    hint.id = `field-label-${++fieldId}`;
    group.setAttribute("aria-describedby", hint.id);
    group.append(node("legend", "평소 활동량 (선택)"), hint);
    for (const [value, [title, description]] of Object.entries(activityLevels)) {
      const option = node("label", undefined, "activity-option");
      const input = node("input");
      const copy = node("span", undefined, "activity-option-copy");
      const label = node("strong", title);
      const detail = node("span", description, "data-note");
      label.id = `field-label-${++fieldId}`;
      detail.id = `${label.id}-description`;
      input.type = "radio";
      input.name = "activity_level";
      input.value = value;
      input.checked = value === (selected ?? "");
      input.setAttribute("aria-labelledby", label.id);
      input.setAttribute("aria-describedby", detail.id);
      copy.append(label, detail);
      option.append(input, copy);
      group.append(option);
    }
    return { wrap: group, value: () => group.querySelector("input:checked")?.value || null };
  }
  const sexLabels = { male: "남성", female: "여성" };

  function physicalProfileFields(member, editing) {
    const height = field("키 (cm, 선택)", { type: "number", min: 0.1, max: 300, step: "any", value: member.height_cm ?? "" });
    const weight = field("몸무게 (kg, 선택)", { type: "number", min: 0.1, max: 700, step: "any", value: member.weight_kg ?? "" });
    let activity;
    if (s.household.activity_level_supported === true) {
      activity = editing ? window.KiniFamilySetup.activityField({ activity: member.activity_level })
        : activityRadioField(member.activity_level);
    }
    const referenceSex = s.household.nutrition_profile_supported === true ? field("영양 기준 성별 (선택)", {
      value: member.reference_sex ?? "",
      options: [["", "미설정"], ...Object.entries(sexLabels).map(([value, label]) => [value, `${label} 기준`])],
    }) : null;
    let sexHint;
    if (referenceSex) {
      sexHint = node("span", "임신·수유 등 별도 영양 기준이 필요하면 미설정으로 두세요.", "data-note");
      sexHint.id = `${referenceSex.input.getAttribute("aria-labelledby")}-description`;
      referenceSex.input.setAttribute("aria-describedby", sexHint.id);
      if (!editing) referenceSex.wrap.append(sexHint);
    }
    return {
      measurements: [height.wrap, weight.wrap],
      sexField: referenceSex ? [referenceSex.wrap] : [],
      sexHint,
      activity,
      values: () => ({
        height_cm: height.input.value === "" ? null : height.input.valueAsNumber,
        weight_kg: weight.input.value === "" ? null : weight.input.valueAsNumber,
        ...(referenceSex && { reference_sex: referenceSex.input.value || null }),
        ...(activity && { activity_level: activity.value() }),
      }),
    };
  }
  function profileDisclosure(title, fields, summarize) {
    const section = node("details", undefined, "member-edit-section");
    const summary = node("summary");
    const heading = node("span", undefined, "member-edit-summary");
    heading.append(node("strong", title));
    if (summarize) {
      const caption = node("span", undefined, "data-note");
      const update = () => { caption.textContent = summarize(); };
      update();
      section.addEventListener("input", update);
      heading.append(caption);
    }
    summary.append(heading);
    const content = node("div", undefined, "member-edit-section-body");
    content.append(...fields);
    section.append(summary, content);
    return { section, content };
  }

  function memberProfileFields(member = {}, editing = false) {
    const familyTitle = field("가족 호칭", { value: member.name ?? "" });
    const age = field("나이", { type: "number", min: 0, max: 130, step: 1, value: member.age ?? "" });
    age.input.placeholder = "만 나이";
    const titleHint = node("span", "엄마, 아빠, 첫째처럼 가족 안에서 부르는 호칭을 입력해 주세요.", "data-note");
    titleHint.id = `${familyTitle.input.getAttribute("aria-labelledby")}-description`;
    familyTitle.input.setAttribute("aria-describedby", titleHint.id);
    familyTitle.input.autocomplete = "off";
    if (editing) titleHint.classList.add("sr-only");
    familyTitle.wrap.append(titleHint);
    const savedDislikes = (member.preferences || []).filter(pref => pref.kind === "dislike").map(pref => pref.value);
    const allergies = field("알레르기 (쉼표 구분)", { value: (member.allergies || []).join(", ") });
    const confirmNoAllergies = editing && member.allergy_status === "unknown" && !member.allergies?.length
      ? checkbox("알레르기 없음으로 확인") : null;
    if (confirmNoAllergies) {
      confirmNoAllergies.input.oninput = () => {
        if (confirmNoAllergies.input.checked) allergies.input.value = "";
      };
      allergies.input.oninput = () => {
        if (allergies.input.value.trim()) confirmNoAllergies.input.checked = false;
      };
    }
    const dislikes = field("비선호 음식 (쉼표 구분)", { value: savedDislikes.join(", ") });
    const physical = physicalProfileFields(member, editing);
    const revised=window.KINI_DB_CONTRACT === 'lg_kini_v2';
    const health = revised && editing ? window.KiniFamilySetup.healthDraft(member) : null;
    const taste = revised && editing ? window.KiniFamilySetup.tasteValues(member) : null;
    const usual = field('평소 식사량 (인분)', {type:'number', min:0, max:10, step:'any', value:member.habitual_servings ?? 1});
    usual.input.required = revised;
    usual.input.addEventListener('input', () => {
      usual.input.setCustomValidity(usual.input.valueAsNumber <= 0 ? '평소 식사량은 0 초과 10인분 이하로 입력해 주세요.' : '');
    });
    const usualHint = node('span', '기본은 1인분입니다. 평소 드시는 양에 맞게 0.5, 1.5 등으로 직접 설정해 주세요. (0 초과 10인분 이하)', 'data-note');
    usualHint.id = `${usual.input.getAttribute('aria-labelledby')}-description`;
    usual.input.setAttribute('aria-describedby', usualHint.id);
    usual.wrap.append(usualHint);
    const likes=field('좋아하는 음식 (쉼표 구분)',{value:(member.preferences || []).filter(p=>p.kind==='like').map(p=>p.value).join(', ')});
    const savedGoal=(member.preferences || []).filter(p=>p.kind==='nutrition_goal').map(p=>p.value).join(', ');
    const goalOptions=[['','선택 안 함'],['balanced_nutrition','균형 잡힌 식사'],
      ['weight_energy_management','체중·열량 관리'],['sodium_management','나트륨 관리'],
      ['protein_management','단백질 관리'],['vegetable_intake','채소 섭취 늘리기']];
    // Preserve an existing legacy goal when opening an older profile.
    if(savedGoal && !goalOptions.some(([value])=>value===savedGoal))goalOptions.push([savedGoal,savedGoal]);
    const goals=field('식사 관리 목표',{value:savedGoal,options:goalOptions});
    const fiber=field('직접 정한 하루 식이섬유 목표 (g)',{type:'number',min:0,max:1000000,step:'any',value:member.targets?.fiber_g ?? ''});
    familyTitle.input.required = age.input.required = true;
    familyTitle.input.maxLength = 100;
    const foodValues = input => [...new Set(input.value.split(",").map(value => value.trim()).filter(Boolean))];
    const editor = node("div", undefined, editing ? "member-edit-fields" : "scenario-controls");
    if (editing) {
      const basic = node("section", undefined, "member-edit-basic");
      const demographics = node("div", undefined, "family-setup-pair");
      demographics.append(age.wrap, ...physical.sexField);
      basic.append(node("h3", "기본 정보"), familyTitle.wrap, demographics);
      if (physical.sexHint) basic.append(physical.sexHint);
      const measurements = node("div", undefined, "family-setup-pair");
      measurements.append(...physical.measurements);
      const physicalInfo = profileDisclosure(
        physical.activity ? "키·몸무게·활동량" : "키·몸무게",
        [measurements, ...(physical.activity ? [physical.activity.wrap] : [])],
        () => {
          const { height_cm, weight_kg, activity_level } = physical.values();
          return [
            height_cm == null ? null : formatAmount(height_cm, "cm"),
            weight_kg == null ? null : formatAmount(weight_kg, "kg"),
            activityLevels[activity_level]?.[0],
          ].filter(Boolean).join(" · ") || "미설정";
        },
      );
      const food = profileDisclosure(
        "알레르기·음식 취향",
        [allergies.wrap, ...(confirmNoAllergies ? [confirmNoAllergies.wrap] : []), ...(revised ? [likes.wrap] : []), dislikes.wrap],
        () => {
          const items = foodValues(allergies.input);
          if (items.length > 2) return `알레르기 ${items.length}개`;
          if (items.length) return `알레르기 · ${items.join(", ")}`;
          return member.allergy_status === "none" || member.allergies?.length || confirmNoAllergies?.input.checked ? "알레르기 없음" : "알레르기 미확인";
        },
      );
      editor.append(basic, physicalInfo.section, food.section);
      if (revised) {
        const healthInfo = profileDisclosure("건강 상태", window.KiniFamilySetup.healthFields(health),
          () => window.KiniFamilySetup.healthSummary(window.KiniFamilySetup.healthValues(health)));
        editor.append(healthInfo.section);
        editor.append(profileDisclosure("맛 취향·식사 스타일", window.KiniFamilySetup.tasteFields(taste),
          () => window.KiniFamilySetup.tasteSummary(taste) || "미설정").section);
        const nutrition = profileDisclosure("식사량·영양 목표", [usual.wrap, goals.wrap, fiber.wrap], () => {
          const servings = usual.input.value === "" ? null : formatAmount(usual.input.valueAsNumber, "인분");
          const count = foodValues(goals.input).length;
          return [servings, count && `영양 목표 ${count}개`].filter(Boolean).join(" · ") || "미설정";
        });
        editor.append(nutrition.section);
      }
    } else {
      editor.append(
        familyTitle.wrap, age.wrap, ...physical.measurements, ...physical.sexField,
        ...(revised ? [usual.wrap] : []),
        allergies.wrap, dislikes.wrap,
        ...(revised ? [likes.wrap, goals.wrap, fiber.wrap] : []),
        ...(physical.activity ? [physical.activity.wrap] : []),
      );
    }
    return {
      editor,
      values: () => ({
        name: familyTitle.input.value.trim(),
        age: age.input.valueAsNumber,
        ...(health && window.KiniFamilySetup.healthValues(health)),
        ...(taste && window.KiniFamilySetup.tasteValues(taste)),
        ...(!confirmNoAllergies || confirmNoAllergies.input.checked || foodValues(allergies.input).length
          ? { allergies: foodValues(allergies.input) } : {}),
        dislikes: foodValues(dislikes.input),
        ...(revised?{habitual_servings:usual.input.value === '' ? null : usual.input.valueAsNumber,likes:foodValues(likes.input),nutrition_goals:foodValues(goals.input),
          nutrition_targets:{...Object.fromEntries(Object.entries(member.stored_targets ?? member.targets ?? {}).filter(([key])=>key!=='fiber_g')),
            ...(fiber.input.value===''?{}:{fiber_g:fiber.input.valueAsNumber})}}:{}),
        ...physical.values(),
      }),
    };
  }
  function nutritionTargetPreview(form, values, disclosure) {
    const preview = node("section");
    const results = node("div");
    results.setAttribute("aria-live", "polite");
    if (!disclosure) preview.append(node("h3", "프로필로 계산한 하루 영양 기준"));
    preview.append(results);
    let pending, previous, timer;
    const update = () => {
      if (disclosure && !disclosure.open) {
        clearTimeout(timer);
        pending?.abort();
        previous = undefined;
        return;
      }
      const { age, reference_sex, height_cm, weight_kg, activity_level } = values();
      const draft = { age, reference_sex, height_cm, weight_kg, activity_level };
      const key = JSON.stringify(draft);
      if (key === previous) return;
      previous = key;
      clearTimeout(timer);
      pending?.abort();
      if (!Number.isInteger(age) || age < 3 || age > 130 || !reference_sex) {
        results.replaceChildren(note("만 3세부터 나이와 영양 기준 성별로 하루 기준을 확인할 수 있어요."));
        return;
      }
      results.replaceChildren(note("영양 기준을 계산하고 있어요."));
      timer = setTimeout(async () => {
        if (!preview.isConnected || !$("#scenario-dialog").open) return;
        const controller = new AbortController();
        pending = controller;
        try {
          const goals = await api.previewNutritionTargets(draft, controller.signal);
          if (controller.signal.aborted || !preview.isConnected || !$("#scenario-dialog").open) return;
          const grid = node("dl", undefined, "nutrient-grid");
          for (const [name, label, unit] of reportNutrients) {
            const amount = goals.targets[name], bounds = goals.target_ranges[name];
            if (amount == null && !bounds) continue;
            const value = bounds ? `${displayNumber.format(bounds.min)}–${displayNumber.format(bounds.max)}` : displayNumber.format(amount);
            const item = node("div");
            item.append(node("dt", label), node("dd", `${value} ${unit}`));
            grid.append(item);
          }
          const basis = goals.target_sources.energy_kcal === "kdri_formula" ? "나이·키·몸무게·활동량으로 열량을 계산했어요."
            : "연령·성별 기준표를 적용했어요. 성인은 키·몸무게·활동량을 입력하면 열량이 달라져요.";
          results.replaceChildren(grid, note(basis));
        } catch (error) {
          if (!controller.signal.aborted && preview.isConnected && $("#scenario-dialog").open) {
            results.replaceChildren(note(error.status === 400 ? "키와 몸무게 입력값을 확인해 주세요." : "영양 기준을 미리 확인하지 못했어요."));
            previous = undefined;
          }
        }
      }, 250);
    };
    form.addEventListener("input", update);
    disclosure?.addEventListener("toggle", update);
    update();
    return preview;
  }
  function memberProfileForm(submitLabel, member) {
    const editing = Boolean(member);
    const form = node("form", undefined, editing ? "member-edit" : undefined);
    const controls = node("div", undefined, editing ? "dialog-actions member-edit-actions" : "dialog-actions");
    const { editor, values } = memberProfileFields(member, editing);
    const save = button(submitLabel, () => {}, "primary");
    save.type = "submit";
    controls.append(button("닫기", closeDialog), save);
    form.append(editor);
    if (lgKini || window.KINI_DB_CONTRACT === "lg_kini_v2") {
      if (editing) {
        const { section, content } = profileDisclosure("하루 영양 기준", []);
        content.append(nutritionTargetPreview(form, values, section));
        editor.append(section);
      } else {
        form.append(nutritionTargetPreview(form, values));
      }
    }
    if (editing) {
      form.addEventListener("invalid", event => {
        const section = event.target.closest("details");
        if (section) section.open = true;
      }, true);
    }
    form.append(controls);
    return { form, save, values };
  }
  function openMemberForm() {
    if (window.KINI_DB_CONTRACT === "lg_kini_v2") {
      openDialog("가족 구성원 추가", window.KiniFamilySetup.create({
        onCancel: closeDialog,
        onSave: addMember,
        nutritionPreview: nutritionTargetPreview,
      }));
      return;
    }
    const { form, values } = memberProfileForm("구성원 추가");
    form.onsubmit = e => {
      e.preventDefault();
      addMember(values());
    };
    openDialog("가족 구성원 추가", form);
  }
  function openHouseholdSettings() {
    openDialog("집 설정", window.KiniFamilySetup.create({
      household: s.household,
      onCancel: closeDialog,
      onHouseholdSave: settings => run(async () => {
        await api.saveHouseholdSettings(settings);
        closeDialog();
      }),
    }));
  }
  function addMember(values) {
    return run(async () => {
      const member = await api.addMember(values);
      familyMessage = `${member.name} 구성원을 추가했습니다.`;
      closeDialog();
      if (current === "report") await reloadReports();
    });
  }
  function memberAgeAndSex(member) {
    const sex = s.household.nutrition_profile_supported === true ? sexLabels[member.reference_sex] : null;
    return `만 ${member.age}세 · ${sex ?? "미정"}`;
  }
  function memberDetails(member, className) {
    const details = node("dl", undefined, `readout ${className}`);
    const measurements = [
      member.height_cm == null ? null : formatAmount(member.height_cm, "cm"),
      member.weight_kg == null ? null : formatAmount(member.weight_kg, "kg"),
    ].filter(Boolean).join(" · ");
    const allergies = (member.allergies || []).join(", ") ||
      ({ none: "없음", unknown: "아직 확인하지 않았어요" }[member.allergy_status] || "미설정");
    const constraints = (member.constraints || []).map(condition => condition.kind === "meal_sodium_max_mg"
      ? `한 끼 나트륨 최대 ${formatAmount(condition.value, "mg")}`
      : condition.kind === "excluded_ingredient" ? `제외 재료 ${condition.value}` : "설정 있음");
    if (member.health_status === "declared" || member.health_status === "none")
      constraints.unshift(window.KiniFamilySetup.healthSummary(member));
    const preferences = member.preferences || [];
    const goals = preferences.filter(option => option.kind === "nutrition_goal")
      .map(option => Object.hasOwn(goalLabels, option.value) ? goalLabels[option.value] : "기타 식사 관리 목표");
    const foods = preferences.filter(option => option.kind === "like" || option.kind === "dislike")
      .map(option => option.kind === "like" ? option.value : `비선호 ${option.value}`);
    const rows = [
      ["키·몸무게", measurements || "미설정"],
      ["알레르기", allergies],
      ["건강 및 식단", constraints.join(" · ") || "미설정"],
      ["식습관 목표", [...new Set(goals)].join(" · ") || "미설정"],
      ["음식 취향", [...new Set(foods)].join(" · ") || "미설정"],
    ];
    const tasteSummary = window.KiniFamilySetup?.tasteSummary(member);
    if (tasteSummary) rows.push(["맛·식사 스타일", tasteSummary]);
    if (s.household.activity_level_supported === true) {
      rows.splice(1, 0, ["활동량", activityLevels[member.activity_level]?.[0] || "미설정"]);
    }
    for (const [label, value] of rows) details.append(node("dt", label), node("dd", value));
    return details;
  }

  function openMemberDetails(member) {
    if (s.session.role !== "viewer" && !busy && !active()) {
      openMemberEdit(member);
      return;
    }
    const actions = node("div", undefined, "dialog-actions");
    actions.append(button("닫기", closeDialog));
    openDialog(`${member.name} 상세 정보`, note(memberAgeAndSex(member)),
      memberDetails(member, "family-member-detail"), actions);
  }
  function openMemberEdit(member) {
    const { form, save, values } = memberProfileForm("저장", member);
    const consent = window.KINI_DB_CONTRACT === "lg_kini_v2" ? memberConsentOptions(member) : null;
    if (consent) $(".member-edit-actions", form).before(consent.section);
    const original = values();
    const changes = () => {
      const current = values();
      const fields = Object.fromEntries(Object.entries(current)
        .filter(([key, value]) => JSON.stringify(value) !== JSON.stringify(original[key])));
      if ("health_status" in fields || "health_conditions" in fields) {
        fields.health_status = current.health_status;
        fields.health_conditions = current.health_conditions;
      }
      const choices = consent?.changes();
      if (choices && Object.keys(choices).length) fields.feature_consents = choices;
      return fields;
    };
    save.disabled = true;
    form.oninput = () => { save.disabled = !Object.keys(changes()).length; };
    form.onsubmit = e => {
      e.preventDefault();
      const updatedFields = changes();
      if (!Object.keys(updatedFields).length) return;
      run(async () => {
        const updated = await api.updateMember(member.id, updatedFields);
        familyMessage = `${updated.name} 구성원의 정보를 저장했습니다.`;
        closeDialog();
        if (updatedFields.feature_consents?.voice_reminders === false && reminderVoice)
          void refreshMealReminders();
        if (current === "report") await reloadReports();
      }, save);
    };
    openDialog("가족 정보 수정", form);
    $("#scenario-dialog").scrollTop = 0;
    form.querySelector("input")?.focus({ preventScroll: true });
  }
  function openMemberRemoval(member) {
    if(window.KINI_DB_CONTRACT!=='lg_kini_v2'){
      openDialog('가족 구성원 삭제',note('현재 연결에서는 구성원 삭제를 지원하지 않아요.'),button('닫기',closeDialog));return;
    }
    openPrivateDeletion('member',member.id,`${member.name} 구성원`);
  }
  async function openRestorationOffers() {
    await run(async()=>{
      const {offers}=await api.restorationOffers();
      const content=node('div');
      content.append(note('식사 삭제는 재고를 자동으로 되돌리지 않아요. 실제 차감된 항목 중 선택한 수량만 현재 재고에 더합니다.'));
      if(!offers.length)content.append(note('처리할 재고 복구 알림이 없어요.'));
      for(const offer of offers){
        const group=node('section'),choices=[];
        for(const item of offer.items){
          const choice=checkbox(`${item.name} ${formatAmount(item.quantity,item.unit)}`);
          choices.push([choice.input,{event_id:item.event_id,item_id:item.item_id}]);group.append(choice.wrap);
        }
        const restore=button('선택 항목 복구 확인',()=>run(async()=>{
          await api.respondRestoration(offer.cooking_session_id,'restore',choices.filter(([input])=>input.checked).map(([,item])=>item));
          closeDialog();familyMessage='선택한 차감 수량을 현재 재고에 더했습니다.';
        }),'primary');
        restore.disabled=true;
        for(const [input] of choices)input.onchange=()=>{restore.disabled=!choices.some(([box])=>box.checked);};
        const dismiss=button('현재 재고 유지·알림만 삭제',()=>run(async()=>{
          await api.respondRestoration(offer.cooking_session_id,'dismiss');closeDialog();
        }));
        dismiss.disabled=false;group.append(restore,dismiss);
        content.append(group);
      }
      const later=button('나중에 확인',closeDialog);later.disabled=false;
      content.append(later);openDialog('선택 재고 복구',content);
    });
  }
  async function openPrivateDeletion(kind,targetId,label,memberId) {
    if(!api.previewDeletion) return;
    await run(async()=>{
      const preview=await api.previewDeletion(kind,targetId,memberId);
      const content=node('div'),actions=node('div',undefined,'dialog-actions');
      content.append(note(label),note(preview.notice));
      const labels={members:'구성원',meals:'식사',personal_meals:'개인 식사',external_meals:'외식',
        inventory_items:'재고',recommendations:'추천',cooking_sessions:'조리',operation_logs:'관련 이력',
        conversation_sessions:'대화',conversation_turns:'대화 요청',conversation_messages:'대화 메시지',
        ai_preference_analysis:'파생 분석',inventory_events:'재고 이력',external_meal_members:'외식 참여',fridges:'냉장고'};
      for(const [key,count] of Object.entries(preview.counts))content.append(note(`${labels[key] || '연결 기록'} ${count}건`));
      const agree=checkbox('삭제 범위를 확인했고 삭제에 동의합니다');
      const password=kind==='account' ? field('현재 비밀번호',{type:'password'}):null;
      if(password)content.append(password.wrap);
      const submit=button('최종 삭제',()=>run(async()=>{
        const result=await api.confirmDeletion(preview,password?.input.value);
        await reminderVoice?.stop();reminderVoice=null;reminderVoiceOwner=null;
        closeDialog();familyMessage='선택한 데이터를 삭제했습니다.';
        if(result.kind!=='account' && current==='report')await reloadReports();
      }),'primary');
      submit.disabled=true;
      agree.input.onchange=()=>{submit.disabled=!agree.input.checked;};
      const cancel=button('취소',closeDialog);cancel.disabled=false;
      actions.append(cancel,submit);content.append(agree.wrap,actions);
      openDialog('삭제 범위 확인',content);
    });
  }
  const featureConsentNotices = {
    voice_reminders: ['음성 식사 알림', '알림 중이나 안내 후 10초 안에 마이크를 누르면 한 번만 들어요. 서버에서 음성을 인식하고 OpenAI로 원음·전사를 보내거나 저장하지 않아요. 조리·다른 대화 중에는 안내하지 않아요.'],
    report_ai: ['보고서 AI 해설', '영양 집계·메뉴·알레르기 및 기피 음식 정보를 OpenAI에 보내 보고서 해설을 만들어요. 이름·ID·질환명·원본 음성은 전송 항목에서 제외해요.'],
  };
  const featureConsentRenewalNotice = '최초 1회 동의 후 1년마다 재확인하며, 목적·항목 등 동의 내용이 바뀌면 그 전에 다시 동의받아요. 언제든 철회할 수 있고 기본 기능은 계속 사용할 수 있어요.';

  function memberConsentOptions(member) {
    const { section, content } = profileDisclosure("선택 기능 이용 동의", []);
    content.classList.add("member-consent-options");
    content.append(note(`${member.name} 구성원의 선택 동의입니다. ${featureConsentRenewalNotice}`));
    const entries = [];
    for (const [scope, [label, notice]] of Object.entries(featureConsentNotices)) {
      const row = node("div");
      row.dataset.featureConsent = scope;
      const choice = checkbox(`${label} 이용에 동의합니다`);
      const granted = featureConsent(scope, member.id);
      choice.input.checked = granted;
      const description = note(notice);
      description.id = `member-consent-notice-${++fieldId}`;
      choice.input.setAttribute("aria-describedby", description.id);
      row.append(choice.wrap, description);
      const saved = member.feature_consents?.[scope];
      if (granted) {
        row.append(note(`다음 재확인: ${new Date(saved.expires_at).toLocaleDateString('ko-KR', { timeZone: 'Asia/Seoul' })}`));
      } else if (saved?.renewal_required) {
        row.append(note("동의 기간이 끝났거나 내용이 변경됐어요. 계속 사용하려면 다시 동의해 주세요."));
      }
      entries.push([scope, choice.input, granted]);
      content.append(row);
    }
    const changes = () => Object.fromEntries(entries.filter(([, input, granted]) => input.checked !== granted)
      .map(([scope, input]) => [scope, input.checked]));
    return { section, changes };
  }

  function appendDialogueConsent(root) {
    const section = node("section", undefined, "account-dialogue-consent");
    section.append(node("h3", "AI 문맥 해석 동의"));
    const choice = checkbox("대화 텍스트를 OpenAI에 전달해 조건을 해석하는 데 동의합니다");
    choice.input.checked = s.externalDialogueConsent === true;
    choice.input.disabled = busy || active() || s.session.role === "viewer";
    choice.input.onchange = () => run(async () => {
      const granted = choice.input.checked;
      await api.setDialogueConsent(granted);
      familyMessage = granted ? "AI 문맥 해석 동의를 저장했어요." : "AI 문맥 해석 동의를 철회했어요.";
    }, choice.wrap);
    section.append(choice.wrap, note("음성 인식 결과의 텍스트를 OpenAI에 보내 조리 조건을 해석합니다. 원본 음성과 가족 프로필은 전송 항목에서 제외합니다. 직접 말한 문장에 개인정보가 들어가면 그 텍스트는 전송될 수 있어요. 이곳에서 언제든 철회할 수 있어요."));
    root.append(section);
  }

  function profile(root) {
    const add = button("+ 구성원 추가", openMemberForm, "primary");
    add.disabled = busy || active() || s.session.role === "viewer";
    heading(root, "가족 관리", `${s.household.name}의 구성원과 식사 조건을 확인하세요.`, add);
    if (familyMessage) {
      const message = node("p", familyMessage, "inline-success");
      message.setAttribute("role", "status");
      root.append(message);
    }
    const grid = node("div", undefined, "family-grid");
    root.append(grid);
    for (const member of s.household.members) {
      const card = node("section", undefined, "card family-card");
      const header = node("header", undefined, "family-card-heading");
      const name = node("h2", member.name);
      name.title = member.name;
      header.append(name, node("p", memberAgeAndSex(member), "data-note family-card-summary"));
      const actions = node("div", undefined, "button-row family-card-actions");
      const view = button("상세 보기", () => openMemberDetails(member));
      const remove = button("삭제", () => openMemberRemoval(member));
      remove.disabled=busy || active() || s.session.role==='viewer';
      view.setAttribute("aria-label", `${member.name} 상세 보기`);
      remove.setAttribute("aria-label", `${member.name} 삭제`);
      actions.append(view, remove);
      card.append(header, memberDetails(member, "family-card-detail"), actions);
      grid.append(card);
    }
    if (!s.household.members.length) root.append(connectionState("empty", "등록된 가족 구성원이 없어요."));
    const options = node("details", undefined, "options");
    options.id = "profile-options";
    options.append(node("summary", "가구 계정 및 데이터 출처"));
    if (window.KINI_EXTERNAL_DIALOGUE) appendDialogueConsent(options);
    if(window.KINI_DB_CONTRACT==='lg_kini_v2' && api.previewDeletion){
      const removeAccount=button('가구 계정과 전체 데이터 삭제',()=>openPrivateDeletion('account',s.household.id,s.household.name));
      removeAccount.disabled=busy || active() || s.session.role==='viewer';
      options.append(removeAccount);
      options.append(button('식사 삭제 후 재고 복구 알림',()=>openRestorationOffers()));
    }
    options.open = profileOptionsOpen;
    options.addEventListener("toggle", () => {
      if (options.isConnected && options.open && s.data?.releases === undefined) run(() => api.refreshData());
    });
    options.append(note(`가구 권한 · ${{ owner: "소유자", editor: "편집", viewer: "조회" }[s.session.role] || s.session.role}`));
    const logout = button("로그아웃", signOut);
    const refresh = button("데이터 상태 새로고침", () => run(() => api.refreshData()));
    refresh.id = "demo-tools";
    options.append(logout, refresh);
    if (s.data?.releases === undefined) options.append(note("데이터 상태를 확인하고 있어요."));
    else for (const e of s.dataErrors) options.append(note(e));
    const releases = s.data?.releases, q = s.data?.quality;
    if (releases) {
      options.append(note(`영양 release: ${releases.current?.nutrition_release_id ?? "published 없음"} · 알레르겐 기준: ${releases.current?.allergen_reference_version_id ?? "published 없음"}`));
      for (const release of releases.nutrition_releases || []) options.append(note(`${release.provider_name} / ${release.dataset_name} · ${release.status} · 승인 ${release.accepted_count} / 격리 ${release.quarantined_count}`));
    }
    if (q) {
      options.append(note(`공식 식품 ${q.official_food_items}개 · 활성 매핑 ${q.active_mappings}개`));
      for (const source of q.ingredients_by_source || []) options.append(note(`${source.source_type}: ${source.count}개`));
    }
    options.append(note("ThinQ 동기화 상태는 연동 예정이에요."));
    root.append(options);
  }

  function resetScreenContext() {
    stopMenuVoice();
    $("#dialog-body").replaceChildren();
    discardDetachedInspection();
    stopCookingVoice();
    cookingGuide = null;
    updateBottomVoice("");
    lastAnswer = inventoryMessage = familyMessage = "";
    pagedRecommendation = null;
    purchaseSuggestionPage = 0;
    recommendationPage = 0;
    reportMember = "all";
    reportPeriod = "week";
    reportMealOffset = 0;
    Object.assign(inventoryView, inventoryDefaults);
  }

  function signOut() {
    stopMenuVoice();
    stopCookingVoice();
    return run(async () => {
      await api.logout();
      resetScreenContext();
    });
  }

  function render() {
    inventoryResizeObserver.disconnect();
    scheduleRecommendationPreparation();
    if (!s.session) inventoryPhotoPage = null;
    if (!s.session) cookingNotice = "";
    updateBottomVoice();
    if (!s.session)
      Object.assign(recommendationConversation, { requestId: null, turns: [], answers: [], question: "", draft: null, changeSummary: "" });
    profileOptionsOpen = $("#profile-options")?.open ?? profileOptionsOpen;
    const shell = $("#app-shell");
    const main = $("#main-content");
    const root = views.find(view => view.dataset.view === current);
    const section = root.dataset.parentView || current;
    shell.classList.toggle("signed-in", Boolean(s.session));
    const homeSettings = $("#home-settings");
    homeSettings.hidden = !s.session || window.KINI_DB_CONTRACT !== "lg_kini_v2";
    homeSettings.disabled = busy || active() || s.session?.role === "viewer";
    updateMealReminderMenu();
    history.replaceState(null, "", screenUrl(shell.dataset.device, current));
    document.title = `KINI · ${screenNames[section]}`;
    main.setAttribute("aria-label", screenNames[section]);
    for (const view of views) {
      view.replaceChildren();
      view.hidden = view !== root;
      view.classList.toggle("active", view === root);
      view.classList.toggle("login-view", view === root && !s.session);
    }
    document.querySelectorAll("button[data-view-link]").forEach(button => {
      button.disabled = busy || !s.session;
      const selected = button.dataset.viewLink === section;
      button.classList.toggle("active", selected);
      if (selected) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    });
    $("#dataset-badge").hidden = !(s.session && s.data?.datasetMode === "demo");
    const dialogError = $("#dialog-error");
    const errorInDialog = Boolean(errorMessage && $("#scenario-dialog").open);
    dialogError.hidden = !errorInDialog;
    if (errorInDialog) {
      dialogError.textContent = errorMessage;
      dialogError.dataset.httpStatus = String(errorStatus);
    }
    if (errorMessage && !errorInDialog) {
      const alert = node("p", errorMessage, "scenario-warning");
      alert.setAttribute("role", "alert");
      alert.dataset.httpStatus = String(errorStatus);
      root.append(alert);
      if (errorStatus === 403 && s.session)
        root.append(button("다시 로그인", signOut));
    }
    if (!s.session) {
      fridgeReview = null;
      reminderVoice?.stop();reminderVoice=null;reminderVoiceOwner=null;reminderVoiceStatus='';
      mealReminderState.owner = null; mealReminderState.items = []; mealReminderState.request = null;
      stopMenuVoice();
      stopCookingVoice();
      cookingGuide = null;
      openInventoryRecipeGroups.clear();
      inventoryRecipeLookupStarted = false;
      if (restoringSession) root.append(connectionState("loading", "로그인 확인 중…"));
      else loginView(root);
      return;
    }
    ({ home, inventory, recommend: recommendation, recipe, cook, record, report, profile })[current](root);
    void checkFridgeObjects();
    if (s.household.meal_reminders_enabled && mealReminderState.owner !== s.household.id) refreshMealReminders();
  }

  document.addEventListener("click", e => {
    const link = e.target.closest("[data-view-link]");
    if (!link) return;
    e.preventDefault();
    if (!busy && s.session) go(link.dataset.viewLink);
  });
  $(".skip-link").onclick = e => {
    e.preventDefault();
    $("#main-content").focus();
  };
  const handleLocation = () => {
    const previousDevice = $("#app-shell").dataset.device;
    if (location.pathname === "/mobile" || location.pathname === "/fridge") {
      setDevice(location.pathname.slice(1));
    }
    const view = location.hash.slice(1);
    if (view !== current) go(view, { historyEntry: false });
    else if (previousDevice !== $("#app-shell").dataset.device) render();
  };
  window.addEventListener("hashchange", handleLocation);
  window.addEventListener("popstate", handleLocation);
  function suspendVoiceInput() {
    reminderVoice?.interrupt();
    stopMenuVoice({preserveDialogue:true, preserveTranscript:true});
    stopCookingVoice();
  }
  document.addEventListener("visibilitychange", () => { if (document.hidden) suspendVoiceInput(); });
  window.addEventListener("pagehide", suspendVoiceInput);
  const dialog = $("#scenario-dialog");
  $("#dialog-close").onclick = closeDialog;
  $("#home-settings").onclick = openHouseholdSettings;
  $("#meal-reminder-menu").onclick = openMealReminderDialog;
  $(".nav-voice").onclick = toggleBottomVoice;
  dialog.addEventListener("cancel", event => {
    if (busy) event.preventDefault();
  });
  dialog.addEventListener("close", () => {
    const trigger = dialogTrigger;
    if (dialog.open) return;
    const hadMealReminders = Boolean($(".meal-reminder-dialog", dialog));
    dialogTrigger = null;
    dialog.append($("#dialog-error"));
    $("#dialog-body").replaceChildren();
    discardDetachedInspection();
    if (document.activeElement === document.body) {
      const target = trigger?.isConnected && !trigger.disabled ? trigger : $("#main-content");
      target.focus({ preventScroll: true });
    }
    if (hadMealReminders && reminderVoiceEligible()) refreshMealReminders();
  });
  function setDevice(device) {
    $("#app-shell").dataset.device = device;
    document.documentElement.dataset.device = device;
    for (const choice of $("#device-switcher").children)
      choice.setAttribute("aria-pressed", String(choice.dataset.deviceChoice === device));
  }
  $("#device-switcher").addEventListener("click", event => {
    const choice = event.target.closest("button[data-device-choice]");
    const device = choice?.dataset.deviceChoice;
    if (busy || !device || device === $("#app-shell").dataset.device) return;
    setDevice(device);
    history.pushState(null, "", screenUrl(device, current));
    render();
  });
  const explicit = ["/fridge", "/mobile"].includes(location.pathname)
    ? location.pathname.slice(1)
    : null;
  setDevice(explicit || (window.matchMedia("(max-width:660px)").matches ? "mobile" : "fridge"));
  current = resolveView(location.hash.slice(1));
  render();
  if (restoringSession) {
    run(async () => {
      try {
        if (await api.restoreSession()) await loadSignedInData();
      } finally {
        restoringSession = false;
      }
    });
  }
  setInterval(() => {
    if (s.session && Date.now() >= s.session.expiresAt) {
      api.clearSession();
      closeDialog();
      errorMessage = "세션이 만료되었습니다. 같은 가구로 다시 로그인하면 진행 중인 저장을 확인할 수 있습니다.";
      errorStatus = 401;
      render();
    }
  }, 1000);
})();
