/* Fridge cooking capture. Bounded recent speech is transient dialogue context; only capture is saved. */
(() => {
  let voice, options, host, sessionId, status = '', reply = '', commandText = '';
  let interrupted = false, busy = false, actionFailed = false;
  const voiceProcessing = () => ['connecting','transcribing','checking_conditions','thinking'].includes(voice?.display?.phase);
  const servingDrafts = new Map();
  const displayNumber = new Intl.NumberFormat('ko-KR', {maximumFractionDigits: 1});
  const changeLabels = {add: '추가', exclude: '제외', set: '사용량 변경'};
  const units = ['g', 'kg', 'ml', 'L', '개', '모', '통', '봉', '팩', '장', '알', '송이', '줄기', '쪽', '큰술', '작은술', '스푼', '숟가락', '티스푼', '종이컵'];
  const el = (tag, text, cls) => {
    const n = document.createElement(tag);
    if (text != null) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  };
  // Only presentation is limited to three messages. The server's dialogue
  // context and the complete ingredient draft have independent lifetimes.
  function createChat() {
    const list = el('ol', null, 'kini-chat');
    list.setAttribute('role', 'log');
    list.setAttribute('aria-label', '최근 대화');
    function add(role, text) {
      if (!text?.trim()) return;
      const row = el('li', null, 'kini-chat-' + role);
      row.append(el('strong', role === 'user' ? '나' : 'KINI'), el('p', text.trim()));
      if (list.childElementCount === 3) list.firstElementChild.remove();
      list.append(row);
    }
    return {list, add, clear: () => list.replaceChildren()};
  }
  const chat = createChat();
  const button = (text, handler, style = 'outline') => {
    const b = el('button', text, style); b.type = 'button';
    b.dataset.cookingBlock = text.includes('중지') ? 'false' : 'true';
    b.disabled = busy || (voiceProcessing() && b.dataset.cookingBlock === 'true');
    b.onclick = handler; return b;
  };
  function tone() {
    try {
      const C = window.AudioContext || window.webkitAudioContext, c = new C();
      const oscillator = c.createOscillator(), gain = c.createGain();
      gain.gain.value = .05; oscillator.connect(gain); gain.connect(c.destination);
      oscillator.start(); oscillator.stop(c.currentTime + .15); oscillator.onended = () => c.close();
    } catch { /* The visible alert remains available when sound is blocked. */ }
  }
  function stop() {
    voice?.stop(); voice = null; reply = ''; interrupted = false;
    if (options?.state.session === null) { chat.clear();host?.replaceChildren(); options=null;host=null;sessionId=null; }
  }
  function current() { return options && options.isCurrent() && options.state.cooking?.id === sessionId; }
  function clearConversationContext() {
    // Manual edits can change the referent of "that". Retain the draft, but
    // do not let old voice pointers or raw turns reinterpret later speech.
    if (options?.state.cookingDialogue) options.state.cookingDialogue.conversation_context = null;
  }
  function refreshStatus() {
    const hasChat = host?.contains(chat.list) && chat.list.childElementCount > 0;
    if (current()) options.onVoiceStatus?.({message:status,answer:reply,active:Boolean(voice),hasChat});
    const n = host?.querySelector('[data-cooking-status]');
    if (n) {
      n.hidden = !status && (!reply || hasChat);
      n.classList.toggle('cooking-review-error', interrupted || actionFailed);
      n.textContent = hasChat ? status : [status, reply].filter(Boolean).join(' · ');
    }
    const locked = busy || voiceProcessing();
    if (current()) options.onPhase?.(host.dataset.cookingPhase, locked);
    host?.querySelectorAll('[data-cooking-block="true"], .cooking-review-grid :is(select, input[type="checkbox"])')
      .forEach(control => { control.disabled = locked; });
    host?.querySelectorAll('.cooking-review-grid input[type="number"]')
      .forEach(input => { input.readOnly = locked; });
  }
  function gap(error) {
    if (!current()) return;
    if (!voice && !interrupted) return;
    voice?.stop(); voice = null;
    const capture = options.state.cookingDialogue?.capture;
    if (!interrupted && capture) capture.missing_segments = Math.min(10000, capture.missing_segments + 1);
    interrupted = true;
    status = error?.name === 'RecordingTooLongError'
      ? '말씀이 길어 음성 입력을 멈췄어요. 잘린 내용은 반영하지 않았어요. 짧게 나눠 다시 말씀해 주세요.'
      : error?.name === 'NotFoundError'
        ? '사용할 수 있는 마이크가 없어요. 마이크를 연결한 뒤 다시 시도하거나 화면의 조리 순서를 이용해 주세요.'
        : error?.name === 'NotAllowedError' || error?.name === 'SecurityError'
          ? '마이크 권한이 허용되지 않았어요. 이 사이트의 마이크 권한을 확인하거나 화면의 조리 순서를 이용해 주세요.'
          : '음성 수신이 중단됐어요. 기존 기록은 유지했어요. 연결·권한을 확인해 주세요.';
    reply = ''; tone(); draw();
  }
  async function act(work) {
    if (busy || voiceProcessing()) return;
    busy = true;
    actionFailed = false;
    refreshStatus();
    try { await work(); status = ''; }
    catch (e) { actionFailed = true; status = e.message || '처리 결과를 확인해 주세요.'; }
    finally {
      busy = false;
      if (current()) draw();
    }
  }
  function startVoice() {
    if (!current() || voice || busy) return;
    if (options.state.cookingDialogue?.capture?.phase === 'confirmed') {
      status='조리 저장 결과를 먼저 확인해 주세요.';draw();return;
    }
    interrupted = false;
    actionFailed = false;
    const {api, state} = options;
    voice = window.createCookingVoice({
      onTranscript(text) { if (current()) chat.add('user', text); },
      transport: api.cookingVoiceTurn,
      onReply(text) {
        if (!current()) return;
        reply = text;
        chat.add('assistant', text);
        draw();
      },
      initialState: state.cookingDialogue,
      listenImmediately: Boolean(state.cooking.cooking_review),
      turnTimeoutMs: 60000,
      // Shared capture requires sustained speech while echo cancellation and
      // noise suppression are active; short playback noise is discarded.
      allowInterruption: true,
      onStatus(message, answer) { if (current()) {
        status = message; reply = answer || ''; refreshStatus();
      } },
      onError: gap,
      onUnauthorized() { const previous=host;api.clearSession();stop();previous?.replaceChildren(el('p','다시 로그인해 주세요.')); },
      onEnd() { voice = null; reply = ''; status = state.cooking?.status === 'completed' ? '식사 기록에 반영했어요.' : state.cooking?.cooking_review ? '조리 기록을 저장했어요.' : '음성 입력을 종료했어요.'; draw(); },
    });
    voice.start(); draw();
  }
  function field(text, control) {
    const label = el('label', null, 'cooking-review-field');
    label.append(el('span', text), control);
    return label;
  }

  function numberField(name, value, max, key) {
    const input = el('input');
    input.type = 'number';
    input.min = '0';
    input.max = String(max);
    input.step = 'any';
    input.inputMode = 'decimal';
    input.value = value ?? '';
    input.setAttribute('aria-label', name);
    input.dataset.cookingFocus = key;
    return input;
  }

  function choice(select, value, text) {
    const option = el('option', text);
    option.value = value;
    select.append(option);
  }

  function card(title) {
    const section = el('section', null, 'cooking-review-card');
    section.append(el('h3', title));
    return section;
  }

  function updateWarnings(capture) {
    const panel = host.querySelector('.cooking-review-warnings');
    if (!panel) return;
    const messages = [];
    const missingServings = (options.state.household?.members || [])
      .filter(person => capture.participant_ids.includes(person.id) && person.habitual_servings == null);
    if (missingServings.length)
      messages.push(missingServings.map(person => person.name).join(', ') + '의 평소 식사량을 입력하고 저장해 주세요.');
    if (capture.unresolved_ingredient)
      messages.push('인식하지 못한 재료가 있어요. 아래 입력칸에 재료 이름을 다시 입력해 주세요.');
    if (capture.changes.some(change => change.target_unknown ||
        (change.member_id && !capture.participant_ids.includes(change.member_id))))
      messages.push('적용 대상이 미확인인 변경이 있어요. 공통 또는 함께 먹는 가족을 선택해 주세요.');
    if (capture.changes.some(change => change.replacement_source_unknown))
      messages.push('교체할 원래 재료를 선택해 주세요.');
    if (capture.missing_segments)
      messages.push('음성 수신 누락 ' + capture.missing_segments + '구간 · 빠진 변경이 있는지 확인해 주세요.');
    panel.hidden = messages.length === 0;
    panel.querySelector('ul').replaceChildren(...messages.map(message => el('li', message)));
  }

  function servingForm(person) {
    const form = el('form', null, 'cooking-review-serving-form');
    const name = person.name + ' 평소 식사량 (인분)';
    const input = numberField(name, servingDrafts.get(person.id), 10, 'serving-' + person.id);
    input.required = true;
    input.placeholder = '예: 1';
    const validate = () => input.setCustomValidity(input.valueAsNumber === 0 ? '0보다 큰 식사량을 입력해 주세요.' : '');
    input.oninput = () => {
      validate();
      servingDrafts.set(person.id, input.value);
    };
    validate();
    const save = button('식사량 저장');
    save.setAttribute('aria-label', person.name + ' 평소 식사량 저장');
    save.type = 'submit';
    form.onsubmit = event => {
      event.preventDefault();
      const {api} = options;
      act(async () => {
        stop();
        await api.updateMember(person.id, {habitual_servings: input.valueAsNumber});
        servingDrafts.delete(person.id);
        await api.refreshCookingCapture();
      });
    };
    form.append(field(name, input), save);
    return form;
  }

  function changeRow(change, capture, state, people, index) {
    const name = state.cookingIngredientLabels?.[change.ingredient_id] ||
      state.ingredientNames?.[change.ingredient_id] || '재료';
    const key = 'change-' + change.ingredient_id + '-' + index;
    const row = el('li', null, 'cooking-review-change');
    const header = el('div', null, 'cooking-review-row-heading');
    const identity = el('div', null, 'cooking-review-ingredient');
    identity.append(el('h4', name), el('span', changeLabels[change.operation], 'cooking-review-tag tag-' + change.operation));
    if (change.planned) identity.append(el('span', '사용 예정 · 실제 사용 확인', 'cooking-review-tag tag-pending'));
    header.append(identity, button('이 변경 기록 지우기', () => {
      capture.changes = capture.changes.filter(entry => entry !== change);
      clearConversationContext();
      draw();
      host.querySelector('.cooking-review-changes h3')?.focus();
    }, 'text-button cooking-review-remove'));
    row.append(header);

    const controls = el('div', null, 'cooking-review-change-fields');
    if (change.operation !== 'exclude') {
      const quantity = numberField(name + ' 사용량', change.quantity, 10000, key + '-quantity');
      quantity.placeholder = '양 미상';
      const unit = el('select');
      unit.setAttribute('aria-label', name + ' 단위');
      unit.dataset.cookingFocus = key + '-unit';
      for (const value of units) choice(unit, value, value);
      unit.value = change.unit || 'g';
      const update = () => {
        change.quantity = Number.isFinite(quantity.valueAsNumber) ? quantity.valueAsNumber : null;
        change.unit = change.quantity == null ? null : unit.value;
        clearConversationContext();
      };
      quantity.oninput = unit.onchange = update;
      controls.append(field('사용량', quantity), field('단위', unit));
    } else {
      controls.classList.add('cooking-review-exclusion');
    }

    const target = el('select');
    target.setAttribute('aria-label', name + ' 적용 대상');
    target.dataset.cookingFocus = key + '-target';
    if (change.target_unknown) choice(target, '?', '대상 확인 필요');
    choice(target, '', '공통');
    for (const person of people) choice(target, person.id, person.name);
    target.value = change.target_unknown ? '?' : change.member_id || '';
    target.onchange = () => {
      change.member_id = target.value && target.value !== '?' ? target.value : null;
      change.target_unknown = target.value === '?';
      clearConversationContext();
      updateWarnings(capture);
    };
    controls.append(field('적용 대상', target));
    row.append(controls);

    if (change.replacement_source_unknown || change.replacement_source_id) {
      const source = el('select');
      source.setAttribute('aria-label', name + '으로 교체할 원래 재료');
      source.dataset.cookingFocus = key + '-source';
      choice(source, '', '교체할 원래 재료 선택');
      for (const original of [...(state.cooking.ingredients || []), ...(state.cooking.unmeasured_ingredients || [])]) {
        if (original.ingredient_id !== change.ingredient_id)
          choice(source, original.ingredient_id, original.name || state.ingredientNames?.[original.ingredient_id] || '재료');
      }
      source.value = change.replacement_source_id || '';
      source.onchange = () => {
        change.replacement_source_id = source.value || null;
        change.replacement_source_unknown = !source.value;
        clearConversationContext();
        updateWarnings(capture);
      };
      row.append(field('교체할 원래 재료', source));
    }
    return row;
  }

  function renderSummary(capture, state) {
    const warnings = el('aside', null, 'cooking-review-warnings');
    warnings.setAttribute('aria-live', 'polite');
    warnings.append(el('h3', '확인이 필요한 항목'), el('ul'));
    host.append(warnings);
    updateWarnings(capture);

    const people = state.selected.map(id => state.household?.members.find(p => p.id === id) ||
      {id, name: '구성원'});
    const grid = el('div', null, 'cooking-review-grid');
    const changes = card('재료 변경');
    changes.classList.add('cooking-review-changes');
    changes.querySelector('h3').tabIndex = -1;
    if (capture.changes.length) {
      const list = el('ul', null, 'cooking-review-list');
      capture.changes.forEach((change, index) => list.append(changeRow(change, capture, state, people, index)));
      changes.append(list);
    } else {
      changes.append(el('p', '기록된 재료 변경이 없어요.', 'cooking-review-muted'));
    }
    const unmeasured = state.cooking.unmeasured_ingredients || [];
    if (unmeasured.length) {
      const names = unmeasured.map(line => line.name).join(', ');
      changes.append(el('p', '조리 시작 시 사용량 미입력 · ' + names, 'cooking-review-muted'));
    }

    const side = el('div', null, 'cooking-review-side');
    const participants = card('함께 먹는 가족');
    const members = el('div', null, 'cooking-review-members');
    for (const person of people) {
      const label = el('label', null, 'cooking-review-member');
      const input = el('input');
      const form = person.habitual_servings == null ? servingForm(person) : null;
      input.type = 'checkbox';
      input.checked = capture.participant_ids.includes(person.id);
      input.dataset.cookingFocus = 'member-' + person.id;
      input.onchange = () => {
        capture.participant_ids = input.checked ? [...new Set([...capture.participant_ids, person.id])] :
          capture.participant_ids.filter(id => id !== person.id);
        clearConversationContext();
        if (form) form.hidden = !input.checked;
        updateWarnings(capture);
      };
      const text = el('span', null, 'cooking-review-member-text');
      text.append(el('strong', person.name), el('small', person.habitual_servings == null
        ? '평소 식사량 미설정' : '평소 ' + displayNumber.format(person.habitual_servings) + '인분'));
      label.append(input, text);
      members.append(label);
      if (form) {
        form.hidden = !input.checked;
        members.append(form);
      }
    }
    participants.append(members);

    const leftovers = card('남긴 음식');
    const percent = numberField('남겨둘 음식 (%)', capture.leftover_ratio * 100, 100, 'leftovers');
    percent.oninput = () => {
      capture.leftover_declared = percent.value !== '';
      capture.leftover_ratio = (percent.valueAsNumber || 0) / 100;
      clearConversationContext();
    };
    leftovers.append(field('전체 조리량 중 비율 (%)', percent));
    side.append(participants, leftovers);
    grid.append(changes, side);
    host.append(grid);
  }

  function renderSavedReview(cooking, review, api) {
    const intakes = [];
    const portions = card('가족별 추정 섭취량');
    portions.append(el('p', review.estimation_label + ' · ' + (review.leftover_declared
      ? '남긴 음식 ' + displayNumber.format(review.leftover_ratio * 100) + '%' : '전량 배분 가정'), 'cooking-review-muted'));
    const list = el('ul', null, 'cooking-review-list cooking-review-portions');
    for (const portion of review.portions) {
      const row = el('li');
      row.append(el('strong', portion.name), el('span',
        displayNumber.format(portion.servings) + '인분 · 평소 식사량 비율 ' + displayNumber.format(portion.weight)));
      if (cooking.status !== 'completed') {
        const allocated = review.leftover_ratio < 1 ? portion.servings / (1-review.leftover_ratio) : 0;
        const input=numberField(portion.name+' 실제 섭취량 (인분)',portion.servings,allocated,'intake-'+portion.member_id);
        input.min='0'; input.required=true;
        row.append(field('실제 먹은 인분',input));
        intakes.push({member_id:portion.member_id,input});
      }
      if (Object.values(portion.nutrition).some(value => value == null))
        row.append(el('small', '일부 영양정보는 반영 대기예요.'));
      list.append(row);
    }
    portions.append(list);
    if (review.inventory_pending?.length)
      portions.append(el('p', '사용량·재고가 미확인인 재료는 재고 반영 대기예요.', 'cooking-review-muted'));
    if (review.missing_segments)
      portions.append(el('p', '음성 수신 누락 ' + review.missing_segments + '구간이 있어요.', 'cooking-review-muted'));
    host.append(portions);
    if (cooking.status !== 'completed') {
      const actions = el('div', null, 'cooking-review-actions');
      actions.append(button('식사 완료', () => {
        if(intakes.some(row=>!row.input.reportValidity())) return;
        act(async () => { stop(); await api.finishCookingMeal(intakes.map(row=>({member_id:row.member_id,servings:row.input.valueAsNumber}))); });
      }, 'primary'),
        button(voice ? '음성 입력 중지' : '음성으로 식사 완료 알리기', () => voice ? (stop(), draw()) : startVoice()));
      host.append(actions);
    }
  }

  async function finishCooking() {
    const {api, state} = options;
    const readSummary = Boolean(voice);
    await act(async () => {
      if (voice) stop();
      if (!state.cookingDialogue?.capture) await api.cookingCommand('start');
      await api.cookingCommand('complete');
    });
    if (readSummary && current() && state.cookingDialogue?.capture?.phase === 'review') startVoice();
  }

  function renderComposer(api, state) {
    const form = el('form', null, 'cooking-review-composer');
    const input = el('input');
    input.maxLength = 500;
    input.placeholder = '예: 계란 2개 추가해 줘';
    input.setAttribute('aria-label', '조리 변경 또는 질문');
    input.dataset.cookingFocus = 'command';
    input.value = commandText;
    input.oninput = () => { commandText = input.value; };
    const send = button('보내기');
    send.type = 'submit';
    form.onsubmit = event => {
      event.preventDefault();
      const text = input.value.trim();
      if (!text || busy || voiceProcessing()) return;
      const owner = sessionId;
      chat.add('user', text);
      status = '답변 준비 중';
      act(async () => {
        if (!state.cookingDialogue) await api.cookingCommand('start');
        if (!current() || owner !== sessionId) return;
        const result = await api.cookingCommand('utterance', text);
        if (!current() || owner !== sessionId) return;
        reply = result.answer;
        chat.add('assistant', reply);
        if (commandText.trim() === text) commandText = '';
        if (result.effect === 'save_cooking_review') { await api.saveCookingReview(); stop(); }
      });
    };
    form.append(field('조리 변경 또는 질문', input), send);
    host.append(form, chat.list);
  }

  function renderControls(api, state, capture, phase) {
    const tools = el('div', null, 'cooking-review-actions');
    const toggleVoice = () => voice ? (stop(), draw()) : startVoice();
    if (phase === 'review') {
      renderSummary(capture, state);
      renderComposer(api, state);
      tools.append(button(voice ? '음성 입력 중지' : '음성으로 요약 수정·확인', toggleVoice),
        button('최신 조리안으로 요약 다시 확인', () => act(async () => {
          stop();
          await api.refreshCookingCapture();
        }), 'text-button'));
      host.append(tools);
      const footer = el('div', null, 'cooking-review-footer');
      footer.append(el('p', '나머지 재료는 레시피대로 사용했는지 확인해 주세요. 사용량은 비우면 양 미상으로 저장돼요.'),
        button('확인하고 조리 기록 저장', () => {
          const unsetServing = host.querySelector('.cooking-review-serving-form:not([hidden]) input');
          if (unsetServing) {
            unsetServing.focus();
            return;
          }
          if ([...host.querySelectorAll('input[type="number"]')].some(input =>
            !input.closest('.cooking-review-serving-form') && !input.reportValidity())) return;
          act(async () => { stop(); await api.saveCookingReview(); });
        }, 'primary'));
      host.append(footer);
      return;
    }
    const voiceLabel = voice ? '음성 입력 중지' : !capture ? '음성 입력 시작' :
      interrupted ? '연결 후 이어 듣기' : '음성 입력 이어가기';
    tools.append(button(voiceLabel, toggleVoice, capture ? 'outline' : 'primary'),
      button('조리 완료', finishCooking, capture ? 'primary' : 'outline'));
    host.append(el('p', '음성이나 텍스트로 재료 변경을 기록할 수 있어요.', 'cooking-review-muted'), tools);
    renderComposer(api, state);
  }

  function draw() {
    if (!host || !options) return;
    const {state, api} = options, cooking = state.cooking;
    if (!cooking) { host.replaceChildren(el('p', '조리 세션을 다시 확인해 주세요.')); return; }

    const focused = host.contains(document.activeElement) ? document.activeElement : null;
    const focusKey = focused?.dataset.cookingFocus;
    const selection = focusKey === 'command' ? [focused.selectionStart, focused.selectionEnd] : null;
    const previousPhase = host.dataset.cookingPhase;
    const review = cooking.cooking_review, capture = state.cookingDialogue?.capture;
    const phase = review ? 'saved' : capture?.phase || 'ready';
    host.dataset.cookingPhase = phase;
    host.replaceChildren();

    const title = phase === 'review' ? '조리 종료 요약' : phase === 'saved' ?
      (cooking.status === 'completed' ? '식사 기록 완료' : '조리 기록 저장 · 식사 완료 대기') :
      phase === 'confirmed' ? '조리 기록 저장 확인' : '조리 중 대화';
    const header = el('header', null, 'cooking-review-heading');
    const heading = el('h2', title);
    heading.tabIndex = -1;
    header.append(heading);
    if (options.showMenuName !== false && cooking.menu_name)
      header.append(el('p', cooking.menu_name, 'cooking-review-menu'));
    if (cooking.planned_servings != null)
      header.append(el('p', '전체 조리량 ' + displayNumber.format(cooking.planned_servings) + '인분', 'cooking-review-servings'));
    const message = el('p', null, 'cooking-review-status');
    message.dataset.cookingStatus = '';
    message.setAttribute('role', 'status');
    host.append(header, message);

    if (review) {
      chat.clear();
      renderSavedReview(cooking, review, api);
    } else if (phase === 'confirmed') {
      host.append(el('p', '새 변경을 저장하기 전에 이전 요청 결과를 확인해 주세요.'),
        button('저장 결과 확인·같은 요청 재시도', () => act(async () => { await api.saveCookingReview(); stop(); }), 'primary'));
    } else {
      renderControls(api, state, capture, phase);
    }
    refreshStatus();

    if (previousPhase && previousPhase !== phase && ['review', 'saved'].includes(phase)) {
      heading.focus();
    } else if (focusKey) {
      const next = [...host.querySelectorAll('[data-cooking-focus]')].find(input => input.dataset.cookingFocus === focusKey);
      next?.focus({preventScroll: true});
      if (next && selection) next.setSelectionRange(...selection);
    }
  }
  window.KiniCookingReviewUI = {
    stop, createChat, clearChat: chat.clear,
    voiceState: () => ({active:Boolean(voice),busy:busy || voiceProcessing(),display:voice?.display}),
    toggleVoice() {
      if (!current()) return;
      if (voice) { stop();status='음성 입력을 중지했어요.';draw(); }
      else startVoice();
    },
    mount(root, next) {
      if (sessionId !== next.state.cooking.id) {
        stop();
        chat.clear();
        status = commandText = '';
        actionFailed = false;
        servingDrafts.clear();
      }
      options=next;sessionId=next.state.cooking.id;
      host = el('section', null, 'cooking-review');
      root.append(host);
      draw();
    },
  };
  window.addEventListener('offline',gap);
  window.addEventListener('online',()=>{if(interrupted&&current())startVoice();});
  navigator.mediaDevices?.addEventListener?.('devicechange',()=>{if(interrupted&&current())startVoice();});
  window.visualViewport?.addEventListener('resize', () => {
    const input = document.activeElement;
    if (!current() || !host?.contains(input) || !input.matches('input:not([type="checkbox"])')) return;
    const {top, bottom} = input.getBoundingClientRect();
    const {offsetTop, height} = window.visualViewport;
    if (top < offsetTop + 12 || bottom > offsetTop + height - 12) input.scrollIntoView({block: 'center'});
  });
  window.addEventListener('pagehide',stop);
})();
