/* Fridge cooking capture. Original speech stays in the active input only. */
(() => {
  let voice, options, host, sessionId, status = '', reply = '', interrupted = false, busy = false, voiceProcessing = false;
  const el = (tag, text, cls) => {
    const n = document.createElement(tag);
    if (text != null) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  };
  const button = (text, handler) => {
    const b = el('button', text, 'button'); b.type = 'button';
    b.dataset.cookingBlock = text.includes('중지') ? 'false' : 'true';
    b.disabled = busy || (voiceProcessing && b.dataset.cookingBlock === 'true');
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
    voice?.stop(); voice = null; reply = ''; interrupted = false; voiceProcessing=false;
    if (options?.state.session === null) { host?.replaceChildren(); options=null;host=null;sessionId=null; }
  }
  function current() { return options && options.isCurrent() && options.state.cooking?.id === sessionId; }
  function refreshStatus() {
    const n = host?.querySelector('[data-cooking-status]');
    if (n) { n.textContent = `${status}${reply ? ` · ${reply}` : ''}`; n.setAttribute('role', interrupted ? 'alert' : 'status'); }
    host?.querySelectorAll('[data-cooking-block="true"]').forEach(b=>{b.disabled=busy || voiceProcessing;});
  }
  function gap(error) {
    if (!current()) return;
    if (!voice && !interrupted) return;
    voice?.stop(); voice = null;
    voiceProcessing = false;
    const capture = options.state.cookingDialogue?.capture;
    if (!interrupted && capture) capture.missing_segments = Math.min(10000, capture.missing_segments + 1);
    interrupted = true;
    status = '음성 수신이 중단됐어요. 기존 기록은 유지했어요. 연결·권한을 확인해 주세요.';
    reply = ''; tone(); draw();
  }
  async function act(work) {
    if (busy || voiceProcessing) return;
    busy = true;
    try { await work(); status = ''; }
    catch (e) { status = e.message || '처리 결과를 확인해 주세요.'; }
    finally {
      busy = false;
      if (current()) {
        draw();
        if (startAfterReview) { startAfterReview=false; startVoice(); }
      }
    }
  }
  function startVoice() {
    if (!current() || voice || busy) return;
    if (options.state.cookingDialogue?.capture?.phase === 'confirmed') {
      status='조리 저장 결과를 먼저 확인해 주세요.';draw();return;
    }
    interrupted = false;
    const {api, state} = options;
    voice = window.createCookingVoice({
      transport: async packet => {
        const result = await api.cookingVoiceTurn(packet);
        if (result.answer) {
          result.speechTexts = result.answer.match(/[\s\S]{1,450}/g);
          const source = state.cooking.request_id;
          result.synthesize = async text => {
            const audio = await api.request('/api/recommendations/speech', {request_id:source,text},true,undefined,{signal:packet.signal});
            if (audio.source_request_id !== source || audio.mime_type !== 'audio/wav' ||
                typeof audio.audio_base64 !== 'string' || !audio.audio_base64 || audio.audio_base64.length > 6000000)
              throw new Error('음성 응답을 확인할 수 없어요.');
            return Uint8Array.from(atob(audio.audio_base64), c=>c.charCodeAt(0)).buffer;
          };
        }
        if (current()) { reply = result.answer || ''; draw(); }
        return result;
      },
      initialState: state.cookingDialogue,
      listenImmediately: Boolean(state.cooking.cooking_review),
      turnTimeoutMs: 60000,
      // Shared capture requires sustained speech while echo cancellation and
      // noise suppression are active; short playback noise is discarded.
      allowInterruption: true,
      onStatus(message, answer) { if (current()) {
        voiceProcessing = /음성 인식 중|조건 확인 중|연결 중/.test(message);
        status = message; reply = answer || ''; refreshStatus();
      } },
      onError: gap,
      onUnauthorized() { const previous=host;api.clearSession();stop();previous?.replaceChildren(el('p','다시 로그인해 주세요.')); },
      onEnd() { voice = null; voiceProcessing=false; reply = ''; status = state.cooking?.status === 'completed' ? '식사 기록에 반영했어요.' : state.cooking?.cooking_review ? '조리 기록을 저장했어요.' : '음성 입력을 종료했어요.'; draw(); },
    });
    voice.start(); draw();
  }
  function draw() {
    if (!host || !options) return;
    const {state, api} = options, cooking = state.cooking;
    host.replaceChildren();
    if (!cooking) { host.append(el('p','조리 세션을 다시 확인해 주세요.'));return; }
    host.append(el('h2', cooking.menu_name || '조리 중 대화'));
    if (cooking.planned_servings != null) host.append(el('p',`전체 조리량 ${cooking.planned_servings}인분`));
    const message = el('p'); message.dataset.cookingStatus = ''; message.setAttribute('aria-live', 'polite'); host.append(message); refreshStatus();
    const review = cooking.cooking_review, capture = state.cookingDialogue?.capture;
    if (review) {
      host.append(el('h3', cooking.status === 'completed' ? '식사 기록 완료' : '조리 기록 저장 · 식사 완료 대기'));
      host.append(el('p', `${review.estimation_label} · ${review.leftover_declared ? `남긴 음식 ${review.leftover_ratio*100}%` : '전량 배분 가정'}`));
      for (const p of review.portions) {
        host.append(el('p', `${p.name}: ${p.servings.toFixed(2)}인분 (평소 식사량 비율 ${p.weight})`));
        if (Object.values(p.nutrition).some(n => n == null)) host.append(el('p', '사용량 또는 영양 근거가 없어 일부 영양정보는 반영 대기예요.'));
      }
      if (review.inventory_pending?.length) host.append(el('p', '사용량·재고가 미확인인 재료는 재고 반영 대기예요.'));
      if (review.missing_segments) host.append(el('p', `음성 수신 누락 ${review.missing_segments}구간이 있는 기록이에요.`));
      if (cooking.status !== 'completed') {
        host.append(button('식사 완료', () => act(async () => { stop(); await api.finishCookingMeal(); })));
        host.append(button(voice ? '음성 입력 중지' : '음성으로 식사 완료 알리기', () => voice ? (stop(), draw()) : startVoice()));
      }
      return;
    }
    if (capture?.phase === 'confirmed') {
      host.append(el('p','조리 저장 결과를 확인 중이에요. 새 변경을 저장하기 전에 이전 요청부터 확인해 주세요.'));
      host.append(button('저장 결과 확인·같은 요청 재시도',()=>act(async()=>{await api.saveCookingReview();stop();})));
      return;
    }
    host.append(el('p', '조리 시작을 한 번 누르면 계속 들어요. 원본 음성은 저장하지 않고, 변경사항은 끝나면 함께 확인해요.'));
    if (!capture) {
      host.append(button('조리 시작', startVoice));
      host.append(button('가족 프로필의 평소 식사량 설정', options.onProfile));
    } else {
      host.append(button(voice ? '음성 입력 중지' : interrupted ? '연결 후 이어 듣기' : '음성 입력 이어가기', () => voice ? (stop(), draw()) : startVoice()));
      if (capture.phase === 'cooking') host.append(button('조리 완료', () => act(async () => {
        if (voice) stop(); await api.cookingCommand('complete');
        // The review retains an explicit voice path; a button is never needed per utterance.
        startAfterReview = true;
      })));
      if (capture.phase === 'review' || capture.phase === 'confirmed') {
        host.append(el('h3', '조리 종료 요약'));
        const people = state.household?.members || [];
        for (const id of state.selected) {
          const person = people.find(p => p.id === id);
          const label = el('label'), input = el('input'); input.type = 'checkbox'; input.checked = capture.participant_ids.includes(id);
          input.onchange = () => { capture.participant_ids = input.checked ? [...new Set([...capture.participant_ids,id])] : capture.participant_ids.filter(x=>x!==id); };
          label.append(input, document.createTextNode(`${person?.name || '구성원'} · 평소 ${person?.habitual_servings ?? '미설정'}인분`)); host.append(label);
        }
        for (const c of capture.changes) {
          const line = el('section', null, 'notice');
          const name = state.cookingIngredientLabels?.[c.ingredient_id] || state.ingredientNames[c.ingredient_id] || '재료';
          line.append(el('strong', `${name}: ${c.operation === 'exclude' ? '제외' : c.operation === 'add' ? '추가' : '사용량 변경'}${c.planned ? ' · 실제 사용 여부 확인' : ''}`));
          if (c.replacement_source_unknown || c.replacement_source_id) {
            const source=el('select');source.setAttribute('aria-label',`${name}으로 교체할 원래 재료`);
            const choose=el('option','교체할 원래 재료 선택');choose.value='';source.append(choose);
            for (const original of cooking.ingredients || []) {
              if(original.ingredient_id===c.ingredient_id)continue;
              const option=el('option',original.name || state.ingredientNames[original.ingredient_id] || '재료');option.value=original.ingredient_id;source.append(option);
            }
            source.value=c.replacement_source_id || '';
            source.onchange=()=>{c.replacement_source_id=source.value || null;c.replacement_source_unknown=!source.value;};line.append(source);
          }
          if (c.operation !== 'exclude') {
            const quantity = el('input'); quantity.type = 'number'; quantity.min = '0'; quantity.max = '10000'; quantity.step = 'any';
            quantity.value = c.quantity ?? ''; quantity.placeholder = '양 미상'; quantity.setAttribute('aria-label', `${name} 사용량`);
            const unit = el('select'); unit.setAttribute('aria-label', `${name} 단위`);
            for (const value of ['g','kg','ml','L','개','모','통','봉','팩','장','알','송이','줄기','쪽','큰술','작은술']) {
              const option = el('option',value); option.value=value; unit.append(option);
            }
            unit.value = c.unit || 'g';
            const update = () => { c.quantity = quantity.value === '' ? null : quantity.valueAsNumber; c.unit = c.quantity == null ? null : unit.value; };
            quantity.oninput = unit.onchange = update; line.append(quantity,unit);
          }
          const target = el('select'); target.setAttribute('aria-label', `${name} 적용 대상`);
          for (const [value,label] of [['','공통'], ...people.filter(p=>state.selected.includes(p.id)).map(p=>[p.id,p.name])]) {
            const option = el('option',label); option.value=value; target.append(option);
          }
          if (c.target_unknown) { const unknown=el('option','대상 확인 필요'); unknown.value='?';target.append(unknown); }
          target.value = c.target_unknown ? '?' : c.member_id || '';
          target.onchange = () => { c.member_id = target.value && target.value !== '?' ? target.value : null; c.target_unknown=target.value==='?'; };
          line.append(target,button('이 변경 기록 지우기',()=>{capture.changes=capture.changes.filter(x=>x!==c);draw();})); host.append(line);
        }
        const label = el('label','남겨둘 음식 (%) '), leftover=el('input');leftover.type='number';leftover.min='0';leftover.max='100';leftover.step='any';leftover.value=capture.leftover_ratio*100;
        leftover.oninput=()=>{capture.leftover_ratio=leftover.valueAsNumber/100;capture.leftover_declared=true;};label.append(leftover);host.append(label);
        host.append(el('p','나머지는 레시피대로 사용했는지, 함께 먹는 가족과 변경사항을 확인해 주세요. 양을 모르면 비워둘 수 있어요.'));
        if (capture.missing_segments) host.append(el('p',`수신 누락 ${capture.missing_segments}구간 · 빠진 변경을 추가해 주세요.`));
        if (capture.unresolved_ingredient) host.append(el('p','잘 듣지 못한 재료를 아래 입력으로 다시 알려 주세요.'));
        host.append(button('확인하고 조리 기록 저장',()=>act(async()=>{await api.saveCookingReview();stop();})));
        host.append(button('음성으로 요약 수정·확인',startVoice));
        host.append(button('가족 프로필의 평소 식사량 설정',options.onProfile));
        host.append(button('최신 조리안으로 요약 다시 확인',()=>act(async()=>{stop();await api.refreshCookingCapture();})));
      }
    }
    const form=el('form'), input=el('input');input.maxLength=500;input.placeholder='예: 소금 좀 더 넣었어';input.setAttribute('aria-label','조리 변경 또는 질문');
    const send=el('button','보내기');send.type='submit';send.dataset.cookingBlock='true';send.disabled=busy||voiceProcessing;form.append(input,send);
    form.onsubmit=e=>{e.preventDefault();const text=input.value.trim();if(!text)return;
      act(async()=>{if(!state.cookingDialogue)await api.cookingCommand('start');const result=await api.cookingCommand('utterance',text);
        reply=result.answer;input.value='';if(result.effect==='save_cooking_review'){await api.saveCookingReview();stop();}});
    };host.append(form);
  }
  let startAfterReview = false;
  window.KiniCookingReviewUI = {
    stop,
    mount(root, next) {
      if (sessionId !== next.state.cooking.id) { stop(); status=''; }
      options=next;sessionId=next.state.cooking.id;
      host=el('section',null,'panel');root.append(host);draw();
    },
  };
  window.addEventListener('offline',gap);
  window.addEventListener('online',()=>{if(interrupted&&current())startVoice();});
  navigator.mediaDevices?.addEventListener?.('devicechange',()=>{if(interrupted&&current())startVoice();});
  window.addEventListener('pagehide',stop);
})();
