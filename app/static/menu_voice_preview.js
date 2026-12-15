(() => {
  const $ = selector => document.querySelector(selector);
  const shell = $('#app-shell');
  const device = shell.dataset.device === 'mobile' ? 'mobile' : 'fridge';
  const variant = $('.menu-concept').dataset.voiceVariant;
  const original = variant === 'original';
  document.documentElement.dataset.device = shell.dataset.device = device;
  shell.classList.add('signed-in', 'menu-preview-shell');
  shell.classList.toggle('menu-preview-original', original);
  const firstAnswer = '원하는 조리 시간이나 꼭 넣고 싶은 재료를 말씀해 주세요.';
  const emptyAnswer = '15분 안에 두부로 만들 수 있는 메뉴를 찾지 못했어요. 조리 시간을 조금 늘려볼까요?';
  const stages = {
    listen: { status: '듣는 중', answer: firstAnswer },
    interpret: { status: '조건 확인 중', answer: firstAnswer },
    empty: { status: '결과 안내 중', answer: emptyAnswer },
    followup: { status: '다시 듣는 중', answer: emptyAnswer },
    matched: { status: '추천 완료', answer: '두부는 그대로 넣고, 조리 시간을 30분으로 늘렸어요. 25분이면 만들 수 있는 버섯 두부구이가 있어요.' },
  };
  const buttons = [...document.querySelectorAll('[data-stage]')];
  const proposal = '두부를 꼭 넣고 조리 시간을 15분으로 바꿔서 다시 추천할까요?';
  const noMatch = '조건을 충족한 추천이 없습니다. 기존 메뉴와 마지막 변경안을 유지합니다.';
  const originalStages = {
    listen: { label: '듣는 중', bubble: '듣는 중' },
    confirm: { label: '듣는 중', bubble: proposal },
    interpret: { label: '조건 확인 중', bubble: proposal },
    empty: { label: '', bubble: noMatch },
  };
  const mic = $('.nav-voice');
  let phase;
  let timer;
  let readout;
  let playing = false;

  function localVoice() {
    return window.speechSynthesis?.getVoices().find(v => v.localService && /^ko(?:-|$)/i.test(v.lang));
  }
  function updateSpeechButton() {
    $('#concept-speak').hidden = !['empty', 'followup', 'matched'].includes(phase) || !window.SpeechSynthesisUtterance || !localVoice();
  }
  function stopSpeech() {
    if (!readout) return;
    readout.onend = readout.onerror = null;
    readout = null;
    window.speechSynthesis.cancel();
  }
  function speakAnswer(after) {
    const voice = localVoice();
    if (!voice || !window.SpeechSynthesisUtterance) return false;
    stopSpeech();
    readout = new SpeechSynthesisUtterance(stages[phase].answer);
    readout.voice = voice;
    readout.lang = voice.lang;
    readout.onend = readout.onerror = () => { readout = null; if (after) after(); };
    window.speechSynthesis.speak(readout);
    return true;
  }
  function show(next) {
    stopSpeech();
    phase = next;
    for (const control of buttons) control.setAttribute('aria-pressed', String(control.dataset.stage === next));
    const otherView = $('.concept-variants a:not([aria-current])');
    const comparisonUrl = new URL(otherView.href);
    if (['listen', 'interpret', 'empty'].includes(next)) comparisonUrl.searchParams.set('stage', next);
    else comparisonUrl.searchParams.delete('stage');
    otherView.href = comparisonUrl.href;
    $('#voice-nav-reply').hidden = false;
    if (original) {
      const { label, bubble } = originalStages[next];
      $('#voice-nav-reply-text').textContent = bubble;
      mic.title = label ? label + ' · 중지' : '현재 메뉴 또는 조리 음성 시작';
      mic.setAttribute('aria-pressed', String(Boolean(label)));
      const warning = $('#concept-original-warning');
      warning.hidden = next !== 'empty';
      warning.textContent = warning.hidden ? '' : noMatch;
      $('#concept-original-draft').hidden = next === 'listen';
      $('#concept-original-guide').hidden = next !== 'listen';
      return;
    }
    const { status, answer } = stages[next];
    const hasResult = next === 'empty' || next === 'followup';
    const matched = next === 'matched';
    $('#concept-status').textContent = status;
    $('#voice-nav-reply-text').textContent = status;
    $('#concept-request').textContent = matched ? '그럼 30분으로 해줘.' : '15분 안에 두부로 만들 수 있는 메뉴로 바꿔줘.';
    $('#concept-answer-label').textContent = next === 'empty' || matched ? 'KINI의 안내' : 'KINI의 이전 안내';
    $('#concept-answer-text').textContent = answer;
    $('#concept-conditions-title').textContent = matched ? '이번 추천에 적용한 조건' : next === 'listen' ? '현재 추천 조건' : hasResult ? '방금 시도한 조건' : '확인 중인 조건';
    $('#concept-time').textContent = matched ? '15분 → 30분 이내' : next === 'listen' ? '30분 이내' : '30분 → 15분 이내';
    $('#concept-food').textContent = matched ? '두부 유지' : next === 'listen' ? '지정 없음' : '두부 추가';
    $('#concept-menus-title').textContent = matched ? '새로 추천한 메뉴' : hasResult ? '이전 추천 메뉴' : '현재 추천 메뉴';
    $('#concept-menu-note').textContent = matched ? '30분 이내 · 두부 포함' : hasResult ? '요청한 조건에 맞는 메뉴가 없어 이전 추천을 표시해요.' : '30분 이내 · 필수 재료 지정 없음';
    $('#concept-egg').hidden = matched;
    $('#concept-retry').hidden = !hasResult;
    updateSpeechButton();
  }
  function stopPlayback() {
    clearTimeout(timer);
    stopSpeech();
    playing = false;
    $('#concept-play').textContent = '흐름 재생';
    mic.setAttribute('aria-label', '예시 음성 대화 재생');
    if (!original) mic.setAttribute('aria-pressed', 'false');
  }
  function togglePlayback() {
    if (playing) { stopPlayback(); return; }
    playing = true;
    mic.setAttribute('aria-label', '예시 음성 대화 재생 중지');
    mic.setAttribute('aria-pressed', 'true');
    $('#concept-play').textContent = '재생 중지';
    const sequence = buttons.map(control => control.dataset.stage);
    function advance(i) {
      clearTimeout(timer);
      show(sequence[i]);
      if (i === sequence.length - 1) stopPlayback();
      else if (!original && sequence[i] === 'empty' && speakAnswer(() => { if (playing) advance(i + 1); })) {
        timer = setTimeout(() => advance(i + 1), 15000);
      }
      else timer = setTimeout(() => advance(i + 1), sequence[i] === 'empty' ? 4200 : 1800);
    }
    advance(0);
  }

  for (const control of buttons) control.onclick = () => { stopPlayback(); show(control.dataset.stage); };
  if (!original) {
    $('#concept-retry').onclick = () => { stopPlayback(); show('matched'); $('#concept-status').focus(); };
    $('#concept-status').tabIndex = -1;
    $('#concept-speak').onclick = () => { stopPlayback(); speakAnswer(); };
    window.speechSynthesis?.addEventListener('voiceschanged', updateSpeechButton);
  }
  $('#concept-play').onclick = mic.onclick = togglePlayback;
  window.addEventListener('pagehide', stopPlayback);
  mic.disabled = false;
  $('.wordmark').href = '/' + device + '#home';
  for (const control of document.querySelectorAll('.sidebar [data-view-link]')) {
    control.disabled = false;
    const view = control.dataset.viewLink;
    control.classList.toggle('active', view === 'recommend');
    if (view === 'recommend') control.setAttribute('aria-current', 'page');
    control.onclick = () => location.assign('/' + device + '#' + view);
  }
  for (const control of document.querySelectorAll('[data-device-choice]')) {
    control.setAttribute('aria-pressed', String(control.dataset.deviceChoice === device));
    control.onclick = () => location.assign('/' + control.dataset.deviceChoice + '?voice_preview=' + variant + '#recommend');
  }
  $('#household-settings').onclick = () => location.assign('/' + device + '#profile');
  stopPlayback();
  const requestedStage = new URLSearchParams(location.search).get('stage');
  const initialStage = original ? 'listen' : 'empty';
  show(buttons.some(control => control.dataset.stage === requestedStage) ? requestedStage : initialStage);
})();
