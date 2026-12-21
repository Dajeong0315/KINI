(() => {
  const MAX_ATTEMPTS = 5;
  const ROUNDS_PER_GAME = 5;
  const STEP = 10;
  const NUTRITION_HINTS = [
    ["protein", "단백질", "g", "몸을 구성하는 영양소"],
    ["vitaminA", "비타민 A", "μg RAE", "눈 건강에 필요한 영양소"],
    ["fiber", "식이섬유", "g", "장 건강에 필요한 성분"],
    ["carbs", "탄수화물", "g", "몸의 주요 에너지원"],
    ["fat", "지방", "g", "에너지를 저장하는 영양소"]
  ];
  const byId = id => document.getElementById(id);
  const guess = byId("guess");
  const inputError = byId("input-error");
  const help = byId("help-dialog");
  let round = 0;
  let score = 0;
  let attempts = [];
  let menu = [];
  let remainingQuestions = [];
  let lower;
  let upper;
  let finished = false;

  const portionValue = (question, nutrient) => question.nutrition[nutrient] * question.grams / 100;
  const answer = question => Math.round(portionValue(question, "kcal") / STEP) * STEP;
  const decimal = value => Number(value.toFixed(1)).toLocaleString("ko-KR");

  function shuffleQuestions() {
    const shuffled = [...questions];
    for (let index = shuffled.length - 1; index > 0; index--) {
      const other = Math.floor(Math.random() * (index + 1));
      [shuffled[index], shuffled[other]] = [shuffled[other], shuffled[index]];
    }
    return shuffled;
  }

  function renderQuestion() {
    const question = menu[round];
    const [min, max] = question.range;
    lower = min;
    upper = max;
    attempts = [];
    finished = false;
    byId("round-number").innerHTML = `${String(round + 1).padStart(2, "0")} <small>/ ${String(menu.length).padStart(2, "0")}</small>`;
    byId("score").textContent = score;
    byId("food-name").textContent = question.name;
    byId("portion").textContent = `${question.serving} · ${question.grams}g`;
    byId("dish-photo").src = `dishes/${question.photo}`;
    byId("dish-photo").alt = `${question.name} 완성 요리 예시`;

    byId("ingredients").replaceChildren(...question.ingredients.map(name => {
      const item = document.createElement("li");
      item.textContent = name;
      return item;
    }));

    setFeedback("ready", "?", "이 요리는 몇 kcal일까요?", "첫 번째 영양 힌트를 보고 추측해 보세요.");
    byId("round-result").hidden = true;
    byId("play-controls").hidden = false;
    guess.value = "";
    clearError();
    renderProgress();
  }

  function renderHints() {
    const question = menu[round];
    const count = finished ? NUTRITION_HINTS.length : Math.min(attempts.length + 1, NUTRITION_HINTS.length);
    byId("hint-count").textContent = `${count} / ${NUTRITION_HINTS.length} 공개`;
    byId("nutrients").innerHTML = NUTRITION_HINTS.map(([key, label, unit], index) => {
      const revealed = index < count;
      const latest = !finished && index === count - 1;
      return `<li class="nutrient ${revealed ? "revealed" : "locked"}${latest ? " latest" : ""}">
        <div class="nutrient-label"><span class="hint-number">${index + 1}</span><span>${label}</span></div>
        ${revealed ? `<div class="nutrient-value">${decimal(portionValue(question, key))}<small>${unit}</small></div>` : `<div class="nutrient-value locked-value" aria-label="아직 공개되지 않은 힌트">?</div>`}
      </li>`;
    }).join("");
    const [, label, , detail] = NUTRITION_HINTS[count - 1];
    byId("hint-explanation").textContent = finished ? "다섯 가지 영양성분을 모두 확인해 보세요."
      : count === NUTRITION_HINTS.length ? `마지막 힌트 · ${label} / ${detail}`
        : attempts.length ? `새 힌트 · ${label} / ${detail}`
          : "틀릴 때마다 새로운 영양 힌트가 하나씩 열려요.";
  }

  function renderProgress() {
    const remaining = MAX_ATTEMPTS - attempts.length;
    byId("answer-heading").textContent = `${Math.min(attempts.length + 1, MAX_ATTEMPTS)}번째 추측`;
    byId("chance-text").innerHTML = `남은 기회 <strong>${remaining}</strong> / ${MAX_ATTEMPTS}`;
    byId("chances").innerHTML = Array.from({length: MAX_ATTEMPTS}, (_, index) => {
      const attempt = attempts[index];
      return `<span class="chance ${attempt ? attempt.direction : "available"}"></span>`;
    }).join("");
    byId("history").innerHTML = Array.from({length: MAX_ATTEMPTS}, (_, index) => {
      const attempt = attempts[index];
      const status = attempt ? {up: "↑ UP", down: "↓ DOWN", correct: "✓ 정답"}[attempt.direction] : "—";
      return `<li class="history-item ${attempt?.direction || "pending"}"><span class="history-order">${index + 1}차</span><strong>${attempt ? attempt.value : "—"}</strong><span class="history-status">${status}</span></li>`;
    }).join("");
    byId("range-text").textContent = lower === upper ? `${lower} kcal` : `${lower}–${upper} kcal`;
    renderHints();
  }

  function setFeedback(tone, symbol, title, detail) {
    byId("feedback").dataset.tone = tone;
    byId("feedback-symbol").textContent = symbol;
    byId("feedback-title").textContent = title;
    byId("feedback-detail").textContent = detail;
  }

  function clearError() {
    inputError.textContent = "";
    guess.removeAttribute("aria-invalid");
  }

  function showError(message) {
    inputError.textContent = message;
    guess.setAttribute("aria-invalid", "true");
    guess.focus();
  }

  function finishRound(won) {
    const question = menu[round];
    finished = true;
    if (won) score++;
    byId("answer-heading").textContent = "도전 결과";
    renderHints();
    byId("score").textContent = score;
    setFeedback(won ? "correct" : "finished", won ? "✓" : "!", won ? "정답이에요!" : "도전 완료!",
      won ? `${attempts.length}번 만에 맞혔어요! 정말 잘했어요.` : `아쉬워요! ${question.name}의 정답을 확인해 보세요.`);
    byId("play-controls").hidden = true;
    byId("round-result").hidden = false;
    byId("answer-value").textContent = answer(question);
    byId("actual-calories").textContent = `${question.name} ${question.grams}g의 자료값은 약 ${decimal(portionValue(question, "kcal"))} kcal예요.`;
    byId("food-note").textContent = `${question.note} 나트륨 ${decimal(portionValue(question, "sodium"))} mg`;
    byId("source-link").href = `https://various.foodsafetykorea.go.kr/nutrient/general/food/detail.do?searchFoodCd=${question.source}&searchMonthCd=AVG&searchRegionCd=ZZ`;
    const final = round === menu.length - 1;
    byId("next-button").innerHTML = final ? `다시 도전하기 (총 ${score}/${menu.length}개 정답) <span aria-hidden="true">↻</span>` : `다음 랜덤 요리 <span aria-hidden="true">→</span>`;
    byId("next-button").focus();
  }

  byId("guess-form").addEventListener("submit", event => {
    event.preventDefault();
    if (finished) return;
    const raw = guess.value.trim();
    const value = Number(raw);
    if (!/^\d{1,4}$/.test(raw) || value % STEP !== 0) {
      showError("칼로리를 10 kcal 단위의 숫자로 입력해 주세요.");
      return;
    }
    if (value < lower || value > upper) {
      showError(`${lower}–${upper} kcal 범위에서 골라 주세요.`);
      return;
    }
    clearError();
    const target = answer(menu[round]);
    const direction = value === target ? "correct" : value < target ? "up" : "down";
    attempts.push({value, direction});
    if (direction === "up") lower = value + STEP;
    if (direction === "down") upper = value - STEP;
    renderProgress();
    if (direction === "correct" || attempts.length === MAX_ATTEMPTS) {
      finishRound(direction === "correct");
      return;
    }
    const up = direction === "up";
    setFeedback(direction, up ? "↑" : "↓", up ? "UP · 더 높아요" : "DOWN · 더 낮아요", `${value} kcal보다 ${up ? "높은" : "낮은"} 칼로리예요.`);
    guess.value = "";
  });

  byId("keypad").addEventListener("click", event => {
    const key = event.target.closest("button")?.dataset.key;
    if (!key || finished) return;
    clearError();
    if (key === "clear") guess.value = "";
    else if (key === "backspace") guess.value = guess.value.slice(0, -1);
    else if (guess.value.length < guess.maxLength) guess.value += key;
  });
  guess.addEventListener("input", clearError);

  function newGame() {
    menu = remainingQuestions.splice(0, ROUNDS_PER_GAME);
    if (menu.length < ROUNDS_PER_GAME) {
      remainingQuestions = shuffleQuestions().filter(question => !menu.includes(question));
      menu.push(...remainingQuestions.splice(0, ROUNDS_PER_GAME - menu.length));
    }
    round = 0;
    score = 0;
    renderQuestion();
  }

  byId("next-button").addEventListener("click", () => {
    if (!finished) return;
    if (round === menu.length - 1) newGame();
    else {
      round++;
      renderQuestion();
    }
    byId("food-name").scrollIntoView({block: "nearest"});
  });
  byId("reset-button").addEventListener("click", newGame);
  byId("help-button").addEventListener("click", () => help.showModal());
  byId("close-help").addEventListener("click", () => help.close());
  byId("start-button").addEventListener("click", () => help.close());
  byId("pool-count").textContent = questions.length;
  newGame();
})();
