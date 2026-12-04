(() => {
  const form = document.getElementById("voice-file-form");
  const file = document.getElementById("voice-file");
  const submit = form.querySelector('button[type="submit"]');
  const status = document.getElementById("voice-file-status");
  const transcript = document.getElementById("voice-file-transcript");
  const answer = document.getElementById("voice-file-answer");

  function showText(section, value) {
    section.lastElementChild.textContent = value;
    section.hidden = !value;
  }

  function clearResult() {
    showText(transcript, "");
    showText(answer, "");
    status.textContent = "";
    status.hidden = true;
  }

  file.addEventListener("change", clearResult);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled || !file.files.length) return;
    clearResult();
    const data = new FormData(form);
    const request = new AbortController();
    const timeout = window.setTimeout(() => request.abort(), 30000);
    submit.disabled = file.disabled = true;
    status.textContent = "음성을 확인하는 중이에요.";
    status.hidden = false;
    try {
      const response = await fetch(form.action, { method: "POST", body: data, signal: request.signal, cache: "no-store" });
      const result = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(result.error || "음성을 분석하지 못했어요. 파일을 확인해 주세요.");
      if (typeof result.transcript !== "string" || !result.transcript.trim())
        throw new Error("음성을 인식하지 못했어요.");
      showText(transcript, result.transcript.trim());
      showText(answer, typeof result.answer === "string" ? result.answer : "");
      status.hidden = true;
    } catch (error) {
      status.textContent = request.signal.aborted ? "음성 분석 시간이 초과됐어요. 다시 시도해 주세요." : error.message;
    } finally {
      window.clearTimeout(timeout);
      submit.disabled = file.disabled = false;
    }
  });
})();
