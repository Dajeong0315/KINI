/* Shared first-run and add-member screens. The caller owns persistence. */
(() => {
  const memberSteps = [
    ["기본 정보", "가족의 기본 정보를 알려주세요", "가족 관리에서 부를 이름과 나이, 성별을 입력해 주세요."],
    ["알레르기", "알레르기가 있나요?", "해당하는 식품을 모두 선택하거나 직접 입력해 주세요."],
    ["건강 상태", "현재 건강 상태를 알려주세요", "해당하는 항목을 모두 선택해 주세요."],
    ["식습관 목표", "집중할 목표를 골라주세요", "이 구성원에게 우선할 식습관 목표를 선택해 주세요."],
    ["맛 취향", "평소 어떤 맛을 좋아하세요?", "좋아하는 맛과 식사 스타일을 알려주세요."],
  ];
  const householdSteps = [
    ["우리 집", "우리 집 이름을 정해 주세요", "가족 모두가 알아보기 쉬운 이름으로 설정해 주세요."],
    ["식사 시간", "우리 집은 보통 언제 식사하나요?", "집에서 식사하는 끼니와 평소 시간을 선택해 주세요."],
  ];
  const allergens = ["달걀", "우유", "땅콩", "견과류", "밀", "대두", "메밀", "생선", "게", "새우", "조개류", "돼지고기"];
  const conditions = [["hypertension", "고혈압"], ["diabetes", "당뇨병"], ["dyslipidemia", "이상지질혈증"],
    ["cardiovascular_disease", "심혈관질환"], ["kidney_disease", "신장질환"], ["liver_disease", "간질환"],
    ["gastrointestinal_disease", "위장질환"], ["gout", "통풍"]];
  const goals = [
    ["영양 균형", "영양 균형 개선", "여러 식품군을 고르게 먹고 싶어요.", "balanced_nutrition"],
    ["체중·열량 관리", "체중·열량 관리", "평소 섭취하는 열량을 살피고 싶어요.", "weight_energy_management"],
    ["나트륨 줄이기", "나트륨 섭취 관리", "짠 음식의 섭취 빈도를 줄이고 싶어요.", "sodium_management"],
    ["단백질 관리", "단백질 섭취 관리", "끼니마다 단백질 섭취량을 살피고 싶어요.", "protein_management"],
    ["채소 섭취 확대", "채소 섭취 개선", "식단에 채소를 더 자주 넣고 싶어요.", "vegetable_intake"],
  ];
  const goalLabels = Object.fromEntries(goals.flatMap(([value, label, , code]) => [[value, label], [code, label]]));
  const tastes = [
    ["spiciness", "매운 정도", [["mild", "순한 맛"], ["medium", "약간 매콤"], ["hot", "매운맛"]]],
    ["saltiness", "간의 정도", [["light", "싱겁게"], ["normal", "보통"], ["salty", "짭짤하게"]]],
    ["sweetness", "단맛", [["low", "단맛 적게"], ["normal", "보통"], ["sweet", "단맛 선호"]]],
  ];
  const styles = [["lightly_seasoned", "담백한 식사"], ["light_meal", "가벼운 한 끼"], ["hearty_meal", "든든한 한 끼"],
    ["vegetable_based", "채소 중심"], ["meat_based", "육류 중심"], ["seafood_based", "해산물 중심"], ["rice_based", "밥 중심"], ["bread_noodle_based", "빵·면 중심"]];
  const mealDefaults = [["breakfast", "아침", "08:00"], ["lunch", "점심", "12:00"], ["dinner", "저녁", "18:00"]];
  const sexLabels = { male: "남성", female: "여성" };
  const activityHint = "평소 일주일을 떠올려 보세요. 출퇴근, 집안일, 업무 중 움직임과 운동을 모두 포함해 주세요.";
  const activityLevels = {
    sedentary: ["비활동적", "대부분 앉아서 지내고, 걷거나 운동하는 시간이 적어요."],
    low_active: ["저활동적", "주로 앉아서 지내지만, 출퇴근이나 산책으로 꾸준히 걸어요."],
    active: ["활동적", "평소 많이 걷거나 몸을 움직이는 시간이 길고, 운동도 꾸준히 해요."],
    very_active: ["매우 활동적", "몸을 많이 쓰는 일을 하거나 강도 높은 훈련을 자주 해요."],
    "": ["잘 모르겠어요", "평소 활동량을 정하기 어려울 때 고르세요."],
  };

  function node(tag, text, className) {
    const element = document.createElement(tag);
    if (text) element.textContent = text;
    if (className) element.className = className;
    return element;
  }

  function button(label, action, className = "outline") {
    const control = node("button", label, className);
    control.type = "button";
    control.addEventListener("click", action);
    return control;
  }

  function field(label, draft, key, properties = {}) {
    const wrap = node("label", undefined, "scenario-field");
    const input = Object.assign(node("input"), properties);
    input.value = draft[key] ?? "";
    input.addEventListener("input", () => {
      draft[key] = input.value;
      input.setCustomValidity("");
    });
    wrap.append(node("span", label), input);
    return { wrap, input };
  }

  function select(label, draft, key, options, { required = false } = {}) {
    const wrap = node("label", undefined, "scenario-field");
    const input = node("select");
    input.required = required;
    input.append(...options.map(([value, title]) => Object.assign(node("option", title), { value })));
    input.value = draft[key] ?? "";
    input.addEventListener("change", () => { draft[key] = input.value; });
    wrap.append(node("span", label), input);
    return { wrap, input };
  }

  function positionActivityGuide(guide, trigger) {
    const anchor = trigger.getBoundingClientRect();
    const margin = 12;
    const gap = 8;
    const viewportWidth = document.documentElement.clientWidth;
    const viewportHeight = document.documentElement.clientHeight;
    const width = Math.min(340, viewportWidth - 2 * margin);
    const center = anchor.left + anchor.width / 2;
    const left = Math.max(margin, Math.min(center - 20, viewportWidth - width - margin));
    const below = viewportHeight - anchor.bottom - gap - margin;
    const above = anchor.top - gap - margin;
    const opensAbove = below < 300 && above > below;
    guide.dataset.placement = opensAbove ? "above" : "below";
    guide.style.width = `${width}px`;
    guide.style.left = `${left}px`;
    guide.style.top = opensAbove ? "auto" : `${anchor.bottom + gap}px`;
    guide.style.bottom = opensAbove ? `${viewportHeight - anchor.top + gap}px` : "auto";
    guide.style.setProperty("--guide-arrow", `${Math.max(12, Math.min(center - left, width - 12))}px`);
    guide.style.setProperty("--guide-height", `${Math.max(0, opensAbove ? above : below)}px`);
  }

  function activityField(member) {
    const levels = Object.entries(activityLevels).filter(([value]) => value);
    const options = [["", "미설정"], ...levels.map(([value, [label]]) => [value, label])];
    const { input } = select("활동량", member, "activity", options);
    input.id = "family-setup-activity";
    const field = node("div", undefined, "scenario-field");
    const header = node("div", undefined, "family-setup-activity-header");
    const label = node("label", "활동량");
    label.htmlFor = input.id;
    const guide = node("div", undefined, "family-setup-activity-guide");
    guide.id = "family-setup-activity-guide";
    guide.popover = "auto";
    guide.setAttribute("role", "dialog");
    const content = node("div", undefined, "family-setup-guide-content");
    const guideHeading = node("div", undefined, "family-setup-guide-heading");
    const title = node("h3", "활동량 안내");
    title.id = "family-setup-activity-guide-title";
    guide.setAttribute("aria-labelledby", title.id);
    const close = button("×", () => guide.hidePopover(), "icon-button");
    close.autofocus = true;
    close.setAttribute("aria-label", "활동량 안내 닫기");
    guideHeading.append(title, close);
    const list = node("dl");
    for (const [, [title, description]] of levels) list.append(node("dt", title), node("dd", description));
    content.append(guideHeading, node("p", activityHint, "data-note"), list);
    guide.append(content);
    const help = node("button", "ⓘ", "text-button family-setup-help");
    help.type = "button";
    help.setAttribute("aria-label", "활동량 설명");
    help.setAttribute("aria-haspopup", "dialog");
    help.setAttribute("aria-controls", guide.id);
    help.setAttribute("popovertarget", guide.id);
    let positioning;
    guide.addEventListener("beforetoggle", ({ newState }) => {
      positioning?.abort();
      if (newState !== "open") return;
      positionActivityGuide(guide, help);
      const controller = new AbortController();
      positioning = controller;
      const reposition = () => {
        if (guide.matches(":popover-open")) positionActivityGuide(guide, help);
        else controller.abort();
      };
      window.addEventListener("resize", reposition, { signal: controller.signal });
      window.addEventListener("scroll", reposition, { capture: true, passive: true, signal: controller.signal });
    });
    header.append(label, help);
    field.append(header, input, guide);
    return { wrap: field, value: () => input.value || null };
  }

  function panel(title, ...children) {
    const details = node("details", undefined, "family-setup-more");
    details.append(node("summary", title), ...children);
    return details;
  }

  function choices(label, options, isSelected, choose, list = false) {
    const group = node("fieldset", undefined, "family-setup-options");
    const buttons = node("div", undefined, list ? "family-setup-goals" : "family-setup-chips");
    const controls = options.map(option => {
      const [value, title, description] = Array.isArray(option) ? option : [option, option];
      const choice = button(title, () => {
        choose(value);
        sync();
        group.dispatchEvent(new Event("input", { bubbles: true }));
      }, "outline");
      if (description) choice.append(node("span", description, "family-setup-choice-note"));
      return [value, choice];
    });
    function sync() {
      for (const [value, control] of controls) control.setAttribute("aria-pressed", String(isSelected(value)));
    }
    sync();
    buttons.append(...controls.map(([, control]) => control));
    group.append(node("legend", label, list ? "sr-only" : ""), buttons);
    return group;
  }

  function toggle(values, value) {
    return values.includes(value) ? values.filter(item => item !== value) : [...values, value];
  }

  const foodList = value => [...new Set((value ?? "").split(",").map(item => item.trim()).filter(Boolean))];
  function healthDraft(profile = {}) {
    const items = profile.health_status === "declared" ? profile.health_conditions || [] : [];
    const other = items.filter(item => item.condition_code === "other").map(item => item.other_text);
    return {
      health: profile.health_status === "none" ? ["none"] : items.filter(item => item.condition_code !== "other").map(item => item.condition_code),
      otherHealth: other.length ? other : [""],
    };
  }
  function healthValues(draft) {
    const items = draft.health.filter(code => code !== "none").map(condition_code => ({ condition_code }));
    for (const text of draft.otherHealth.map(value => value.trim()).filter(Boolean)) {
      items.push({ condition_code: "other", other_text: text });
    }
    return { health_status: items.length ? "declared" : draft.health.includes("none") ? "none" : "unknown", health_conditions: items };
  }
  function healthSummary(profile) {
    if (profile.health_status === "none") return "해당 없음";
    const labels = Object.fromEntries(conditions);
    return (profile.health_conditions || []).map(item => item.condition_code === "other" ? item.other_text
      : item.condition_name || labels[item.condition_code]).filter(Boolean).join(" · ") || "미확인";
  }
  function healthFields(draft) {
    const other = draft.otherHealth.map((_, index) => field(index ? `기타 건강 상태 ${index + 1}` : "기타 건강 상태",
      draft.otherHealth, index, { maxLength: 100, placeholder: "직접 입력해 주세요" }));
    const options = choices("건강 상태 선택", [["none", "해당 없음"], ...conditions], code => draft.health.includes(code), code => {
      if (code === "none") {
        draft.health = draft.health.includes("none") ? [] : ["none"];
        other.forEach(({ input }, index) => { input.value = draft.otherHealth[index] = ""; });
      } else {
        draft.health = toggle(draft.health.filter(item => item !== "none"), code);
      }
    });
    for (const { input } of other) input.addEventListener("input", () => {
      if (input.value.trim() && draft.health.includes("none")) {
        draft.health = [];
        options.querySelector("button").setAttribute("aria-pressed", "false");
      }
    });
    return [options, ...other.map(item => item.wrap)];
  }
  function tasteValues(profile = {}) {
    return { spiciness: profile.spiciness ?? null, saltiness: profile.saltiness ?? null,
      sweetness: profile.sweetness ?? null, meal_styles: [...(profile.meal_styles || [])] };
  }
  function tasteSummary(profile) {
    const labels = tastes.flatMap(([key, label, options]) => {
      const option = options.find(([code]) => code === profile[key]);
      return option ? [`${label} ${option[1]}`] : [];
    });
    return [...labels, ...styles.filter(([code]) => profile.meal_styles?.includes(code)).map(([, label]) => label)].join(" · ");
  }
  function tasteFields(draft) {
    return [...tastes.map(([key, label, options]) => choices(label, options, code => draft[key] === code,
      code => { draft[key] = draft[key] === code ? null : code; })),
      choices("식사 스타일", styles, code => draft.meal_styles.includes(code),
        code => { draft.meal_styles = toggle(draft.meal_styles, code); })];
  }
  const newMember = () => ({ allergies: [], ...healthDraft(), ...tasteValues() });

  function memberProfile(member) {
    const allergies = [...new Set([...member.allergies, ...foodList(member.otherAllergies)])];
    return {
      name: (member.name ?? "").trim(),
      age: Number(member.age),
      ...(member.height && { height_cm: Number(member.height) }),
      ...(member.weight && { weight_kg: Number(member.weight) }),
      ...(member.referenceSex && { reference_sex: member.referenceSex }),
      ...(member.activity && { activity_level: member.activity }),
      ...(member.servings && { habitual_servings: Number(member.servings) }),
      ...((member.noAllergies || allergies.length) && { allergies }),
      ...healthValues(member),
      ...tasteValues(member),
      nutrition_goals: member.goal ? [member.goal] : [],
      likes: foodList(member.likes),
      dislikes: foodList(member.dislikes),
      ...(member.fiber && { nutrition_targets: { fiber_g: Number(member.fiber) } }),
    };
  }

  function mealSummary(mealTimes) {
    const times = node("dl", undefined, "family-setup-review-row family-setup-fields");
    for (const [key, label] of mealDefaults) {
      const meal = mealTimes[key];
      const entry = node("div");
      entry.append(node("dt", label), node("dd", meal.enabled ? meal.time : "안 먹어요"));
      times.append(entry);
    }
    return times;
  }

  function createMealSchedule(savedTimes) {
    const meals = mealDefaults.map(([key, label, time]) => {
      const saved = savedTimes?.[key];
      return { key, label, time: saved?.time ?? time, enabled: saved?.enabled ?? true };
    });
    function fields() {
      return meals.map(meal => {
        const card = node("div", undefined, "family-setup-meal");
        const controls = node("div", undefined, "family-setup-meal-controls");
        const time = field(`${meal.label} 시간`, meal, "time", { type: "time", required: true, disabled: !meal.enabled });
        const options = choices(`${meal.label} 식사 여부`, [["eat", "먹어요"], ["skip", "안 먹어요"]],
          value => (value === "eat") === meal.enabled,
          value => { meal.enabled = value === "eat"; time.input.disabled = !meal.enabled; });
        options.firstElementChild.classList.add("sr-only");
        time.wrap.firstElementChild.classList.add("sr-only");
        controls.append(options, time.wrap);
        card.append(node("strong", meal.label), controls);
        return card;
      });
    }
    function values() {
      return Object.fromEntries(meals.map(({ key, enabled, time }) => [key, { enabled, time: time || null }]));
    }
    return { fields, values };
  }

  function create({ firstRun = false, preview = false, household, onHome, onHouseholdSave, onCancel, onSave, nutritionPreview } = {}) {
    const root = node("section", undefined, "family-setup");
    const editingHousehold = Boolean(onHouseholdSave);
    const schedule = createMealSchedule(household?.meal_times);
    const house = { name: household?.name ?? "" };
    const people = [];
    let member = newMember();
    let memberIndex = 0;

    function householdSettings() {
      return { name: house.name.trim(), meal_times: schedule.values() };
    }

    function goHome() {
      onHome(householdSettings());
    }

    function formFields(key) {
      const text = (label, name, properties) => field(label, member, name, properties).wrap;
      if (key === "우리 집") return [field("우리 집 이름", house, "name", {
        required: true, maxLength: 100, placeholder: "예: 햇살네 집", pattern: ".*\\S.*",
      }).wrap];
      if (key === "식사 시간") return schedule.fields();
      if (key === "기본 정보") {
        const demographics = node("div", undefined, "family-setup-pair");
        demographics.append(text("나이", "age", { type: "number", required: true, min: 0, max: 130, placeholder: "만 나이" }),
          select("성별 (필수)", member, "referenceSex", [["", "선택해 주세요"], ...Object.entries(sexLabels)], { required: true }).wrap);
        const sizes = node("div", undefined, "family-setup-pair");
        sizes.append(text("키 (cm, 선택)", "height", { type: "number", min: 0.1, max: 300, step: "any", placeholder: "예: 165" }),
          text("몸무게 (kg, 선택)", "weight", { type: "number", min: 0.1, max: 700, step: "any", placeholder: "예: 58" }));
        return [text("가족 호칭 또는 이름", "name", { required: true, maxLength: 100, placeholder: "예: 엄마, 지우", pattern: ".*\\S.*" }), demographics, sizes,
          panel("영양 계산에 쓰는 정보 (선택)",
            activityField(member).wrap,
            text("평소 식사량 (인분)", "servings", { type: "number", min: 0, max: 10, step: "any", placeholder: "기본 1인분" }))];
      }
      if (key === "알레르기") {
        const other = field("기타 알레르기", member, "otherAllergies", { maxLength: 320, placeholder: "여러 개면 쉼표로 구분" });
        const options = choices("알레르기 선택", ["없음", ...allergens],
          value => value === "없음" ? Boolean(member.noAllergies) : member.allergies.includes(value), value => {
            if (value === "없음") {
              member.noAllergies = !member.noAllergies;
              member.allergies = [];
              other.input.value = member.otherAllergies = "";
            } else {
              member.noAllergies = false;
              member.allergies = toggle(member.allergies, value);
            }
          });
        other.input.addEventListener("input", () => {
          if (!member.otherAllergies.trim() || !member.noAllergies) return;
          member.noAllergies = false;
          options.querySelector("button").setAttribute("aria-pressed", "false");
        });
        return [options, other.wrap, node("p", "선택 없이 넘어가면 알레르기를 미확인으로 표시해요.", "data-note")];
      }
      if (key === "건강 상태") {
        const fields = healthFields(member);
        if (!preview) fields.push(node("p", "선택한 내용은 이 구성원의 프로필에 저장돼요. 입력하지 않고 넘어갈 수 있어요.", "family-setup-note"));
        return fields;
      }
      if (key === "식습관 목표") return [choices("목표 선택", goals, value => member.goal === value,
        value => { member.goal = member.goal === value ? "" : value; }, true),
        panel("식이섬유 목표 (선택)",
          text("하루 식이섬유 목표 (g)", "fiber", { type: "number", min: 0, max: 1000000, step: "any" }))];
      return [...tasteFields(member),
        panel("좋아하거나 피하는 음식 (선택)", text("좋아하는 음식", "likes", { maxLength: 320, placeholder: "여러 개면 쉼표로 구분" }),
          text("비선호 음식", "dislikes", { maxLength: 320, placeholder: "여러 개면 쉼표로 구분" }))];
    }

    function invalidMessage(key) {
      if (key === "기본 정보" && member.servings !== undefined && member.servings !== "" && Number(member.servings) <= 0)
        return "평소 식사량은 0보다 커야 해요.";
      const fields = { "알레르기": ["otherAllergies"], "맛 취향": ["likes", "dislikes"] };
      if ((fields[key] || []).some(name => foodList(member[name]).some(value => value.length > 100)))
        return "직접 입력한 항목 하나는 100자 이내로 적어 주세요.";
      if (key === "알레르기" && memberProfile(member).allergies?.length > 32) return "알레르기는 32개까지 입력할 수 있어요.";
      if (key === "맛 취향" && [member.likes, member.dislikes].some(value => foodList(value).length > 32))
        return "좋아하는 음식과 비선호 음식은 각각 32개까지 입력할 수 있어요.";
      return "";
    }

    function show(steps, index, moveFocus = true) {
      const isHousehold = steps === householdSteps;
      const canGoBack = index > 0 || (firstRun && !isHousehold);
      const [key, title, description] = steps[index];
      const heading = node(preview ? "h1" : "h3", title, "family-setup-heading");
      heading.tabIndex = -1;
      const progress = node("progress", undefined, "family-setup-progress");
      progress.max = steps.length;
      progress.value = index + 1;
      progress.setAttribute("aria-label", "설정 진행률");
      const progressText = node("div", undefined, "family-setup-progress-text");
      progressText.append(node("span", key), node("span", `${index + 1} / ${steps.length}`));
      const form = node("form", undefined, "family-setup-form");
      const fields = node("div", undefined, "family-setup-fields");
      if (key === "건강 상태") fields.classList.add("family-setup-health");
      fields.append(...formFields(key));
      if (key === "기본 정보" && nutritionPreview) {
        fields.querySelector("details").append(nutritionPreview(form, () => memberProfile(member)));
      }
      const error = node("p", undefined, "inline-warning");
      error.setAttribute("role", "alert");
      error.hidden = true;
      const actions = node("div", undefined, "family-setup-actions");
      const previous = button(canGoBack ? "이전" : "닫기", () => {
        if (index > 0) show(steps, index - 1);
        else if (memberIndex > 0) {
          memberIndex = people.length - 1;
          member = people[memberIndex];
          showReview();
        } else if (canGoBack) showHouseholdComplete();
        else onCancel();
      });
      const last = index === steps.length - 1;
      const finishLabel = isHousehold ? (editingHousehold ? "저장" : "우리 집 설정 완료") : firstRun ? "구성원 확인" : "구성원 추가";
      const next = node("button", last ? finishLabel : "다음", "primary");
      next.type = "submit";
      if (canGoBack || !preview || editingHousehold) actions.append(previous);
      actions.append(next);
      form.append(fields, error, actions);
      form.addEventListener("submit", event => {
        event.preventDefault();
        const message = invalidMessage(key);
        error.textContent = message;
        error.hidden = !message;
        if (message) return;
        if (!last) show(steps, index + 1);
        else if (isHousehold && editingHousehold) onHouseholdSave(householdSettings());
        else if (isHousehold) showHouseholdComplete();
        else if (!preview) onSave(memberProfile(member));
        else {
          people[memberIndex] = member;
          showReview();
        }
      });
      root.replaceChildren(progressText, progress, heading, node("p", description, "family-setup-description"), form);
      if (moveFocus) {
        heading.focus({ preventScroll: true });
        root.closest("dialog")?.scrollTo(0, 0);
        if (preview) window.scrollTo(0, 0);
      }
    }

    function showHouseholdComplete() {
      const heading = node("h1", "우리 집 설정을 마쳤어요", "family-setup-heading");
      heading.tabIndex = -1;
      const times = mealSummary(householdSettings().meal_times);
      const actions = node("div", undefined, "family-setup-actions");
      actions.append(button("홈으로", goHome),
        button("가족 구성원 추가", () => show(memberSteps, 0), "primary"));
      root.replaceChildren(heading, node("p", `${house.name.trim()}의 식사 시간을 확인했어요.`, "family-setup-description"), times, actions);
      heading.focus();
    }

    function showReview() {
      const heading = node("h1", "가족 구성원 확인", "family-setup-heading");
      heading.tabIndex = -1;
      const list = node("ul", undefined, "family-setup-people");
      for (const draft of people) {
        const person = memberProfile(draft);
        const entry = node("li");
        const avatar = node("span", Array.from(person.name)[0], "family-setup-avatar");
        avatar.setAttribute("aria-hidden", "true");
        const copy = node("div");
        copy.append(node("strong", person.name), node("p", `만 ${person.age}세 · ${sexLabels[person.reference_sex]}`, "data-note"));
        const allergy = person.allergies?.join(", ") || (draft.noAllergies ? "없음" : "미확인");
        copy.append(node("p", `알레르기 ${allergy}`, "data-note"));
        copy.append(node("p", `건강 상태 · ${healthSummary(person)}`, "data-note"));
        if (draft.goal) copy.append(node("p", `식습관 목표 · ${goalLabels[draft.goal]}`, "data-note"));
        const preferences = tasteSummary(draft);
        if (preferences) copy.append(node("p", preferences, "data-note"));
        entry.append(avatar, copy);
        list.append(entry);
      }
      const actions = node("div", undefined, "family-setup-actions");
      actions.append(button("이전", () => show(memberSteps, memberSteps.length - 1)), button("설정 완료", () => {
        const finished = node("h1", "설정을 확인했어요", "family-setup-heading");
        finished.tabIndex = -1;
        root.replaceChildren(finished, node("p", "미리보기에서 입력한 정보는 서버에 저장되지 않아요.", "family-setup-description"),
          firstRun ? button("홈으로", goHome, "primary") : button("처음으로", onCancel));
        finished.focus();
      }, "primary"));
      const addAnother = firstRun ? button("구성원 추가하기", () => {
        memberIndex = people.length;
        member = newMember();
        show(memberSteps, 0);
      }) : null;
      root.replaceChildren(heading, node("p", "추가할 가족의 정보를 확인해 주세요.", "family-setup-description"), list);
      if (addAnother) root.append(addAnother);
      root.append(actions);
      heading.focus();
    }

    show(firstRun || editingHousehold ? householdSteps : memberSteps, 0, false);
    return root;
  }

  window.KiniFamilySetup = { create, createMealSchedule, mealSummary, activityField, activityLevels, activityHint, goalLabels,
    healthDraft, healthFields, healthValues, healthSummary, tasteValues, tasteFields, tasteSummary };
})();
