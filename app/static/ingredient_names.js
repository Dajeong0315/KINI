/* Display labels for individual catalog ingredients. Keep source names for API requests. */
(() => {
  const states = new Map([
    ["삶은것", "삶은"], ["데친것", "데친"], ["구운것", "구운"],
    ["말린것", "말린"], ["찐것", "찐"], ["볶은것", "볶은"],
    ["튀긴것", "튀긴"], ["끓인것", "끓인"], ["조린것", "조린"],
    ["얼린것", "냉동"], ["분말화한것", "가루로 만든"],
    ["삶아서 말린것", "삶아 말린"], ["데쳐서 말린것", "데쳐 말린"],
    ["반정도 말린것", "반건조"], ["조미하여 말린것", "양념해 말린"],
    ["소금에 절여 저장한것", "소금에 절인"],
  ]);
  const chickenCuts = new Map([
    ["가슴", "닭가슴살"], ["가슴살", "닭가슴살"], ["날개", "닭날개"],
    ["다리", "닭다리"], ["넓적다리", "닭넓적다리살"], ["아랫다리", "닭아랫다리"],
    ["안심", "닭안심"], ["목", "닭목"], ["껍질", "닭껍질"],
  ]);
  const porkCuts = new Map([
    ["갈비", "돼지갈비"], ["앞다리", "돼지 앞다리살"], ["뒷다리", "돼지 뒷다리살"],
    ["등심", "돼지 등심"], ["안심", "돼지 안심"], ["삼겹살", "돼지 삼겹살"],
  ]);
  const eggParts = new Map([["난백", "흰자"], ["난황", "노른자"]]);
  const ingredientParts = new Map([
    ["육", "살"], ["관자(패주)", "관자"], ["껍질제거", "껍질 제거"],
    ["껍질+씨포함", "껍질과 씨 포함"],
  ]);
  const seafoodParts = new Set(["육", "전체", "관자(패주)", "알", "내장", "몸통", "줄기", "껍질", "간"]);
  const distinguish = new Map([
    ["메밀묵,생것", "메밀묵 (생)"],
    ["멥쌀,현미,생것", "현미 (멥쌀)"],
  ]);

  function formatIngredientName(name) {
    if (typeof name !== "string") return name;
    const parts = name.trim().replace(/\s*[（(]\s*생\s*것\s*[）)]$/u, ", 생것")
      // Commas in notes and tildes in numeric ranges are part of the name.
      .split(/(?:[,，]|(?<!\d)[~～]|[~～](?!\d))(?![^()（）]*[)）])/u)
      .map(part => part.trim()).filter(Boolean);
    if (parts.length < 2) return parts[0] || name;
    const distinctName = distinguish.get(parts.join(","));
    if (distinctName) return distinctName;
    let [base, ...details] = parts;
    let preparation = "";
    const qualifiers = [];

    // In seafood source names the first token is a group and the next is the species.
    if (base.endsWith("류") && details.slice(1).some(part => seafoodParts.has(part))) base = details.shift();

    for (const part of details) {
      const [, label, option] = part.match(/^(.+?)(?:\s*\((.+)\))?$/su);
      const state = label.replace(/\s*것$/u, "것");
      if (state === "생것" || states.has(state)) {
        preparation = states.get(state) || preparation;
        if (option) qualifiers.push(option);
      } else if (base === "닭고기" && chickenCuts.has(label)) {
        base = chickenCuts.get(label);
        if (option) qualifiers.push(option);
      } else if (base === "돼지고기" && porkCuts.has(part)) {
        base = porkCuts.get(part);
      } else if (base === "달걀" && eggParts.has(label)) {
        base += " " + eggParts.get(label);
        if (option) qualifiers.push(option);
      } else if (base === "멥쌀" && ["백미", "현미", "배아미", "칠분도미", "쌀눈"].includes(part)) {
        base = part;
      } else if (!(base === "당근" && part === "뿌리")) {
        // Keep unrecognized details, including variety, cut, origin and sampling month.
        qualifiers.push(ingredientParts.get(part) || part.replace(/([가-힣])것(?=$|\s|\(|에|을)/gu, "$1 것"));
      }
    }

    const title = preparation ? `${preparation} ${base}` : base;
    return qualifiers.length ? `${title} (${qualifiers.join(" · ")})` : title;
  }

  globalThis.KINIIngredientNames = { formatIngredientName };
})();
