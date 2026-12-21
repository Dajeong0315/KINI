/* Fridge cooking capture. Bounded recent speech is transient dialogue context; only capture is saved. */
(() => {
  let voice, options, host, sessionId, status = '', reply = '', commandText = '';
  let interrupted = false, busy = false, actionFailed = false;
  const voiceProcessing = () => ['connecting','transcribing','checking_conditions','thinking','recovering','preparing_audio'].includes(voice?.display?.phase);
  let previewIngredientId = null;
  const servingDrafts = new Map();
  const displayNumber = new Intl.NumberFormat('ko-KR', {maximumFractionDigits: 1});
  const displayGrams = new Intl.NumberFormat('ko-KR', {maximumFractionDigits: 2});
  const units = ['g', 'kg', 'ml', 'L', '개', '모', '통', '봉', '팩', '장', '알', '송이', '줄기', '쪽', '큰술', '작은술', '스푼', '숟가락', '티스푼', '종이컵'];
  const countUnits = new Set(['개', '모', '통', '봉', '팩', '장', '알', '송이', '줄기', '쪽']);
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
    const wasActive = Boolean(voice);
    voice?.stop(); voice = null; reply = ''; interrupted = false;
    if (options?.state.session === null) { chat.clear();host?.replaceChildren(); options=null;host=null;sessionId=null; }
    else if (wasActive && current()) { status = ''; refreshStatus(); }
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
    host?.querySelectorAll('[data-cooking-block="true"], .cooking-edit select')
      .forEach(control => { control.disabled = locked; });
    host?.querySelectorAll('.cooking-edit input[type="number"]')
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
    reply = ''; tone(); refreshStatus();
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
    if (host.dataset.cookingPhase !== 'cooking') return;
    interrupted = false;
    actionFailed = false;
    const {api, state} = options;
    voice = window.createCookingVoice({
      onTranscript(text) { if (current()) chat.add('user', text); },
      async transport(packet) {
        const result = await api.cookingVoiceTurn(packet);
        if (['review_usage','save_cooking_review'].includes(result.effect) && current() && !packet.signal.aborted) {
          stop();
          await act(openReview);
        }
        return result;
      },
      onReply(text) {
        if (!current()) return;
        reply = text;
        chat.add('assistant', text);
        refreshStatus();
      },
      initialState: state.cookingDialogue,
      turnTimeoutMs: 60000,
      onStatus(message, answer, finished) { if (current()) {
        if (finished) voice = null;
        status = message; reply = answer || ''; refreshStatus();
      } },
      onError: gap,
      onUnauthorized() { const previous=host;api.clearSession();stop();previous?.replaceChildren(el('p','다시 로그인해 주세요.')); },
      onEnd() { voice = null; reply = ''; status = '음성 입력을 종료했어요.'; refreshStatus(); },
    });
    // Keep the composer and the user's reading position while the mic changes state.
    voice.start(); refreshStatus();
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

  function unresolvedChanges(capture) {
    const messages = [];
    if (capture.unresolved_ingredient)
      messages.push('인식하지 못한 재료가 있어요. 아래 목록에 빠진 재료가 있으면 조리로 돌아가 알려 주세요. 모두 맞으면 인식하지 못한 요청만 제외해 주세요.');
    if (capture.changes.some(change => change.target_unknown ||
        (change.member_id != null && !capture.participant_ids.includes(change.member_id))))
      messages.push('적용 대상이 미확인인 변경이 있어요. 해당 재료의 적용 대상을 선택해 주세요.');
    if (capture.changes.some(change => change.replacement_source_unknown))
      messages.push('교체할 원래 재료를 선택해 주세요.');
    return messages;
  }

  function updateWarnings(capture) {
    const panel = host.querySelector('.cooking-review-warnings');
    if (!panel) return;
    const messages = unresolvedChanges(capture);
    const missingServings = (options.state.household?.members || [])
      .filter(person => capture.participant_ids.includes(person.id) && person.habitual_servings == null);
    if (missingServings.length)
      messages.push(missingServings.map(person => person.name).join(', ') + '의 평소 식사량을 입력하고 저장해 주세요.');
    if (capture.missing_segments)
      messages.push('음성 수신 누락 ' + capture.missing_segments + '구간 · 빠진 변경이 있는지 확인해 주세요.');
    panel.hidden = messages.length === 0;
    panel.querySelector('ul').replaceChildren(...messages.map(message => el('li', message)));
    updateUnmeasured(capture);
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

  function changeAmount(change) {
    if (change.operation === 'exclude') return '제외';
    const added = change.operation === 'add' || change.is_new === true;
    if (change.quantity == null || !change.unit) return added ? '추가량 미입력' : '사용량 미입력';
    const amount = change.quantity + change.unit;
    if (change.replaces) return amount + ' 교체';
    return added ? amount + ' 추가' : '총 ' + amount;
  }

  // Session amounts already cover all planned servings. Multiple recipe lines
  // for the same ingredient are one total, as in the server's cooking review.
  function originalGrams(cooking, id) {
    const lines = [...(cooking.ingredients || []), ...(cooking.unmeasured_ingredients || [])]
      .filter(line => line.ingredient_id === id);
    if (!lines.length) return undefined;
    if (lines.some(line => !Number.isFinite(line.quantity_g))) return null;
    return lines.reduce((sum, line) => sum + line.quantity_g, 0);
  }

  const gramsText = grams => grams > 0 && grams < .01 ? '0.01g 미만' : displayGrams.format(grams) + 'g';

  function initialAmount(grams, unit) {
    if (!Number.isFinite(grams) || !['g', 'kg'].includes(unit)) return null;
    const rounded = grams >= .01 ? Number(grams.toFixed(2)) : grams;
    return unit === 'kg' ? Number((rounded / 1000).toPrecision(12)) : rounded;
  }

  function showComparison(root, change, original, people) {
    const personal = change.member_id != null && people.length > 1;
    const before = personal ? '개인 분량' : change.target_unknown ? '대상 확인 필요' :
      original === undefined ? '새 재료' : original === null ? '기존량 미확인' : '기존 ' + gramsText(original);
    root.replaceChildren(el('span', before));
    const measured = !personal && !change.target_unknown && Number.isFinite(original);
    if (measured) root.append(el('span', '→'));
    if (change.quantity < 0 || change.quantity > 10000) {
      root.append(el('strong', '사용량을 확인해 주세요.'));
      return;
    }
    if (!measured || (change.operation !== 'exclude' &&
        (change.quantity == null || !['g', 'kg'].includes(change.unit)))) {
      root.append(el('strong', changeAmount(change)));
      return;
    }
    const grams = change.operation === 'exclude' ? 0 : change.quantity * (change.unit === 'kg' ? 1000 : 1);
    const after = change.operation === 'add' ? original + grams : grams;
    const diff = gramsText(after) === gramsText(original) ? 0 : after - original;
    root.append(el('strong', change.operation === 'exclude' ? '제외' : '총 ' + gramsText(after)));
    const delta = diff === 0 ? '변경 없음' : gramsText(Math.abs(diff)) + (diff > 0 ? ' 증가' : ' 감소');
    root.append(el('span', delta, 'cooking-amount-delta'));
  }

  function ingredientName(state, id) {
    const cooking = state.cooking;
    return state.cookingIngredientLabels?.[id] || state.ingredientNames?.[id] ||
      cooking.cooking_review?.usage?.find(line => line.ingredient_id === id)?.name ||
      cooking.ingredients?.find(line => line.ingredient_id === id)?.name ||
      cooking.unmeasured_ingredients?.find(line => line.ingredient_id === id)?.name || '재료';
  }

  function updateUnmeasured(capture) {
    const note = host.querySelector('.cooking-review-unmeasured');
    if (!note) return;
    const missing = [], added = [];
    for (const line of options.state.cooking.unmeasured_ingredients) {
      const id = line.ingredient_id;
      const changes = capture.changes.filter(c => id != null && !c.target_unknown && !c.replacement_source_unknown &&
        (c.member_id == null || capture.participant_ids.includes(c.member_id)) &&
        (c.ingredient_id === id || c.replacement_source_id === id));
      // An extra amount doesn't resolve an unknown starting quantity. A personal
      // override only resolves that person's share of the original ingredient.
      const resolved = changes.filter(c => c.replacement_source_id === id || c.operation === 'exclude' ||
        (c.operation === 'set' && c.quantity != null && c.unit));
      if (resolved.some(c => c.member_id == null) || (capture.participant_ids.length &&
          capture.participant_ids.every(member => resolved.some(c => c.member_id === member)))) continue;
      const hasExtra = changes.some(c => c.ingredient_id === id && c.operation === 'add' && c.quantity != null);
      (hasExtra ? added : missing).push(line.name);
    }
    note.textContent = [missing.length && '조리 시작 시 사용량 미입력 · ' + missing.join(', '),
      added.length && '추가 전 분량 미입력 · ' + added.join(', ')].filter(Boolean).join(' / ');
    note.hidden = !note.textContent;
  }

  function changeRow(change, capture, state, people, index) {
    const name = ingredientName(state, change.ingredient_id);
    const key = 'change-' + change.ingredient_id + '-' + index;
    const row = el('li', null, 'cooking-review-change');
    const header = el('div', null, 'cooking-review-row-heading');
    const identity = el('div', null, 'cooking-review-ingredient');
    const original = originalGrams(state.cooking, change.ingredient_id);
    const preview = !capture.changes.includes(change);
    const comparison = el('p', null, 'cooking-amount-comparison');
    comparison.setAttribute('aria-live', 'polite');
    showComparison(comparison, change, original, people);
    identity.append(el('h3', name));
    if (change.planned) identity.append(el('span', '사용 예정 · 저장 시 반영', 'cooking-review-tag tag-pending'));
    header.append(identity, button('이 변경 기록 지우기', () => {
      if (preview) previewIngredientId = null;
      capture.changes = capture.changes.filter(entry => entry !== change);
      clearConversationContext();
      draw();
      host.querySelector('.cooking-review-heading h2')?.focus();
    }, 'text-button cooking-review-remove'));
    row.append(header, comparison);

    const updateChange = () => {
      if (preview) {
        const unchanged = change.quantity == null ||
          (change.member_id == null && change.quantity === initialAmount(original, change.unit));
        previewIngredientId = unchanged ? change.ingredient_id : null;
        if (unchanged) capture.changes = capture.changes.filter(entry => entry !== change);
        else if (!capture.changes.includes(change)) capture.changes.push(change);
      }
      clearConversationContext();
      showComparison(comparison, change, original, people);
      updateWarnings(capture);
    };

    const controls = el('div', null, 'cooking-review-change-fields');
    let refreshDefault;
    if (change.operation !== 'exclude') {
      const quantity = numberField(name + ' 사용량', change.quantity, 10000, key + '-quantity');
      quantity.placeholder = '양 미상';
      const unit = el('select');
      unit.setAttribute('aria-label', name + ' 단위');
      unit.dataset.cookingFocus = key + '-unit';
      for (const value of units) choice(unit, value, value);
      const stock = state.inventory?.items?.find(item => item.ingredient_id === change.ingredient_id);
      unit.value = change.unit || (units.includes(stock?.unit) ? stock.unit : 'g');
      const update = () => {
        change.quantity = Number.isFinite(quantity.valueAsNumber) ? quantity.valueAsNumber : null;
        change.unit = change.quantity == null ? null : unit.value;
        updateChange();
      };
      // A batch weight is not a count or an individual portion.
      if (preview) refreshDefault = () => {
        quantity.value = change.member_id == null ? initialAmount(original, unit.value) ?? '' : '';
        update();
      };
      const enterQuantity = () => { refreshDefault = null; update(); };
      quantity.oninput = enterQuantity;
      controls.append(field(change.operation === 'add' ? '추가량' : '총사용량', quantity), field('단위', unit));
      const presets = el('div', null, 'button-row cooking-quantity-presets');
      const showPresets = () => {
        presets.replaceChildren();
        if (!countUnits.has(unit.value)) return;
        for (const n of [0.25, 0.5, 1, 2]) presets.append(button(n + unit.value, () => {
          quantity.value = String(n);
          enterQuantity();
        }));
      };
      unit.onchange = () => {
        if (refreshDefault) refreshDefault();
        else update();
        showPresets();
      };
      showPresets();
      row.append(presets);
    } else {
      controls.classList.add('cooking-review-exclusion');
    }

    if (people.length > 1 || change.target_unknown || change.member_id != null) {
      const target = el('select');
      target.setAttribute('aria-label', name + ' 적용 대상');
      target.dataset.cookingFocus = key + '-target';
      if (change.target_unknown) choice(target, '?', '대상 확인 필요');
      choice(target, '', '공통');
      for (const person of people) choice(target, person.id, person.name);
      target.value = change.target_unknown ? '?' : change.member_id ?? '';
      target.onchange = () => {
        change.member_id = target.value && target.value !== '?' ? target.value : null;
        change.target_unknown = target.value === '?';
        if (refreshDefault) refreshDefault();
        else updateChange();
      };
      controls.append(field('적용 대상', target));
    }
    if (controls.childElementCount) row.append(controls);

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

  function renderSummary(root, capture, state) {
    const warnings = el('aside', null, 'cooking-review-warnings');
    warnings.tabIndex = -1;
    warnings.setAttribute('aria-live', 'polite');
    warnings.append(el('h3', '확인이 필요한 항목'), el('ul'));
    if (capture.unresolved_ingredient) {
      const dismiss = button('인식하지 못한 요청만 제외', () => {
        // Keep all recognized changes and their individual confirmation requirements.
        capture.unresolved_ingredient = false;
        clearConversationContext();
        dismiss.remove();
        updateWarnings(capture);
      });
      warnings.append(dismiss);
    }
    root.append(warnings);

    const people = capture.participant_ids.map(id => state.household?.members.find(p => p.id === id) ||
      {id, name: '구성원'});
    const originals = [...(state.cooking.unmeasured_ingredients || []), ...(state.cooking.ingredients || [])];
    const recipe = new Map(originals.filter(line => line.ingredient_id)
      .map(line => [line.ingredient_id, line.name || ingredientName(state, line.ingredient_id)]));
    if (recipe.size) {
      const amounts = [...recipe].map(([id, name]) => {
        const grams = originalGrams(state.cooking, id);
        return Number.isFinite(grams) ? name + ' ' + gramsText(grams) : name;
      });
      const baseline = el('div', null, 'cooking-review-baseline');
      baseline.append(el('h3', '조리 시작 시 재료'), el('p', amounts.join(', ')));
      root.append(baseline);
    }
    const editable = new Map([...recipe].filter(([id]) =>
      !capture.changes.some(c => c.member_id == null &&
        (c.ingredient_id === id || c.replacement_source_id === id))));
    const rows = [...capture.changes];
    // Opening a row alone must not save an edit or affect inventory.
    if (editable.has(previewIngredientId)) {
      const original = originalGrams(state.cooking, previewIngredientId);
      const unit = original > 10000 ? 'kg' : 'g';
      const quantity = initialAmount(original, unit);
      rows.push({ingredient_id:previewIngredientId, operation:'set', member_id:null,
        quantity, unit:quantity == null ? null : unit});
      editable.delete(previewIngredientId);
    } else previewIngredientId = null;
    const changes = el('section', null, 'cooking-review-changes');
    changes.setAttribute('aria-label', '재료 변경 내역');
    if (rows.length) {
      changes.append(el('h3', '재료 변경 내역'));
      const list = el('ul', null, 'cooking-review-list');
      rows.forEach((change, index) => list.append(changeRow(change, capture, state, people, index)));
      changes.append(list);
    } else {
      changes.append(el('p', '아직 바꾼 재료가 없어요.', 'cooking-review-muted'));
    }
    if (state.cooking.unmeasured_ingredients?.length)
      changes.append(el('p', null, 'cooking-review-muted cooking-review-unmeasured'));
    if (editable.size) {
      const select = el('select');
      choice(select, '', '재료를 선택해 주세요');
      const ids = [...editable.keys()];
      ids.forEach((id, i) => choice(select, String(i), editable.get(id)));
      select.onchange = () => {
        if (!select.value) return;
        previewIngredientId = ids[Number(select.value)];
        draw();
        host.querySelector('.cooking-review-change:last-child input')?.focus();
      };
      changes.append(field('레시피 재료 총사용량 수정', select));
    }

    changes.append(el('p', '재료를 추가하거나 빼려면 조리로 돌아가서 알려 주세요.', 'cooking-review-muted'));
    root.append(changes);
    for (const person of state.household?.members || []) {
      if (capture.participant_ids.includes(person.id) && person.habitual_servings == null) root.append(servingForm(person));
    }
    updateWarnings(capture);
  }

  async function openReview() {
    const {api, state} = options;
    const owner = sessionId;
    stop();
    if (!state.cookingDialogue?.capture) {
      status = '조리 정보를 불러오고 있어요.';
      refreshStatus();
      await api.cookingCommand('start');
    }
    if (!current() || sessionId !== owner) return;
    state.cookingDialogue.capture.phase = 'review';
    state.cookingDialogue.mode = 'reviewing';
  }

  function returnToCooking() {
    const dialogue = options.state.cookingDialogue;
    if (busy || dialogue?.capture?.phase !== 'review') return;
    dialogue.capture.phase = 'cooking';
    dialogue.mode = 'listening';
    previewIngredientId = null;
    status = '';
    actionFailed = false;
    draw();
  }

  async function saveBatch() {
    const {api, state, onCompleted} = options;
    const owner = sessionId;
    const capture = state.cookingDialogue.capture;
    if (capture.phase !== 'confirmed') {
      if (capture.phase !== 'review') return;
      if (!capture.participant_ids.length) throw Error('조리 시작 때 선택한 가족 정보를 다시 확인해 주세요.');
      if (host.querySelector('.cooking-review-serving-form input')) {
        throw Error('선택한 가족의 평소 식사량을 먼저 저장해 주세요.');
      }
      if ([...host.querySelectorAll('.cooking-review-change input')].some(input => !input.checkValidity()))
        throw Error('사용량을 확인해 주세요.');
    }
    status = '조리 기록을 저장하고 있어요.';
    refreshStatus();
    const result = await api.completeCooking();
    if (sessionId === owner) {
      chat.clear();
      onCompleted?.(result);
    }
  }

  function renderComposer(api, state) {
    const form = el('form', null, 'cooking-review-composer');
    const input = el('input');
    input.maxLength = 500;
    input.placeholder = '예: 브로콜리 몇 g? / 다음 단계 알려 줘 / 당근 50g 추가';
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
      if (voice) stop();
      const owner = sessionId;
      chat.add('user', text);
      status = '답변 준비 중';
      act(async () => {
        if (!state.cookingDialogue) await api.cookingCommand('start');
        if (!current() || owner !== sessionId) return;
        const result = await api.cookingCommand('utterance', text);
        if (!current() || owner !== sessionId) return;
        if (commandText.trim() === text) commandText = '';
        if (['review_usage','save_cooking_review'].includes(result.effect)) return openReview();
        reply = result.answer;
        chat.add('assistant', reply);
      });
    };
    form.append(field('조리 변경 또는 질문', input), send);
    host.append(form, chat.list);
  }

  function renderCooking(api, state, message) {
    const feedback = el('div', null, 'cooking-review-feedback');
    feedback.append(message, el('p', '마이크를 한 번 누르고 말하거나 글로 입력해 주세요.', 'cooking-review-muted'));
    host.append(feedback);
    renderComposer(api, state);
    const tools = el('div', null, 'cooking-review-actions cooking-review-finish');
    tools.append(button('조리 완료', () => act(openReview), 'primary'));
    host.append(tools);
  }

  function renderReview(api, state, capture) {
    const editor = el('div', null, 'cooking-edit');
    editor.append(el('p', '실제로 쓴 재료와 양을 확인해 주세요. 양을 모르면 비워 둘 수 있어요.', 'cooking-review-muted'));
    host.append(editor);
    renderSummary(editor, capture, state);
    if (actionFailed) editor.append(button('최신 조리 정보로 다시 확인',
      () => act(() => api.refreshCookingCapture()), 'text-button'));
    const tools = el('div', null, 'cooking-review-actions cooking-review-save');
    tools.append(button('조리로 돌아가기', returnToCooking),
      button('조리 기록 저장', () => {
        if (unresolvedChanges(capture).length) {
          editor.querySelector('.cooking-review-warnings').focus();
          return;
        }
        act(saveBatch);
      }, 'primary'));
    host.append(el('p', '저장 후 먹은 비율은 영양 관리에서 입력해 주세요.', 'cooking-review-muted'));
    host.append(tools);
  }

  function draw() {
    if (!host || !options) return;
    const {state, api} = options, cooking = state.cooking;
    if (!cooking) { host.replaceChildren(el('p', '조리 세션을 다시 확인해 주세요.')); return; }

    const focused = host.contains(document.activeElement) ? document.activeElement : null;
    const focusKey = focused?.dataset.cookingFocus;
    const selection = focusKey === 'command' ? [focused.selectionStart, focused.selectionEnd] : null;
    const capture = state.cookingDialogue?.capture;
    const retry = capture?.phase === 'confirmed';
    const review = capture?.phase === 'review';
    const previousPhase = host.dataset.cookingPhase;
    host.dataset.cookingPhase = retry ? 'confirmed' : review ? 'review' : 'cooking';
    host.replaceChildren();
    const title = retry ? '조리 기록 저장 확인' : review ? '재료 사용량 확인' : '조리 중 대화';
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
    host.append(header);
    if (retry || review) host.append(message);

    if (retry) {
      host.append(el('p', '저장 결과를 먼저 확인해 주세요. 같은 요청으로만 다시 시도해요.'),
        button('저장 결과 확인·같은 요청 재시도', () => act(saveBatch), 'primary'));
    } else if (review) {
      renderReview(api, state, capture);
    } else {
      renderCooking(api, state, message);
    }
    refreshStatus();

    if (previousPhase && previousPhase !== host.dataset.cookingPhase) {
      heading.focus({preventScroll:true});
      window.scrollTo({top:0,behavior:'instant'});
    } else if (focusKey) {
      const next = [...host.querySelectorAll('[data-cooking-focus]')].find(input => input.dataset.cookingFocus === focusKey);
      next?.focus({preventScroll: true});
      if (next && selection) next.setSelectionRange(...selection);
    }
  }
  window.KiniCookingReviewUI = {
    stop, createChat, changeAmount, clearChat: chat.clear,
    voiceState: () => ({active:Boolean(voice),busy:busy || voiceProcessing() ||
      (current() && host?.dataset.cookingPhase !== 'cooking'),display:voice?.display}),
    toggleVoice() {
      if (!current() || busy || voiceProcessing()) return;
      if (voice) {
        const speaking = voice.display?.phase === 'speaking';
        stop();
        if (!speaking) { status='음성 입력을 중지했어요.';refreshStatus();return; }
      }
      startVoice();
    },
    mount(root, next) {
      if (sessionId !== next.state.cooking.id) {
        stop();
        chat.clear();
        status = commandText = '';
        actionFailed = false;
        previewIngredientId = null;
        servingDrafts.clear();
      }
      options=next;sessionId=next.state.cooking.id;
      host = el('section', null, 'cooking-review');
      root.append(host);
      draw();
    },
  };
  window.addEventListener('offline',gap);
  window.visualViewport?.addEventListener('resize', () => {
    const input = document.activeElement;
    if (!current() || !host?.contains(input) || !input.matches('input:not([type="checkbox"])')) return;
    const {top, bottom} = input.getBoundingClientRect();
    const {offsetTop, height} = window.visualViewport;
    if (top < offsetTop + 12 || bottom > offsetTop + height - 12) input.scrollIntoView({block: 'center'});
  });
})();
