/* K-FIND 가정식·외식 분석 자료(100g 기준). 게임 분량은 자료의 총 내용량. */
const questions = [
  {
    name: "된장찌개", photo: "doenjang-jjigae.webp", serving: "한 그릇", grams: 200, range: [0, 300],
    nutrition: { kcal: 46, protein: 3.38, fiber: 1.6, vitaminA: 5, carbs: 4.44, fat: 1.63, sodium: 318 },
    ingredients: ["두부", "애호박", "감자", "양파", "대파", "된장"],
    note: "두부에는 단백질이, 호박과 같은 채소에는 식이섬유가 들어 있어요.",
    source: "D106-275000000-0001"
  },
  {
    name: "비빔밥", photo: "bibimbap.webp", serving: "한 그릇", grams: 450, range: [400, 700],
    nutrition: { kcal: 142, protein: 6.86, fiber: 2, vitaminA: 73, carbs: 18.84, fat: 4.32, sodium: 232 },
    ingredients: ["밥", "달걀", "시금치", "당근", "버섯", "고추장"],
    note: "밥에는 탄수화물이, 달걀과 나물에는 단백질과 다양한 영양소가 들어 있어요.",
    source: "D101-018000000-0001"
  },
  {
    name: "김밥", photo: "gimbap.webp", serving: "한 줄", grams: 230, range: [100, 400],
    nutrition: { kcal: 140, protein: 4.84, fiber: 1.4, vitaminA: 113, carbs: 19.98, fat: 4.55, sodium: 307 },
    ingredients: ["밥", "달걀", "당근", "시금치", "단무지", "김"],
    note: "당근과 시금치 같은 채소에서 비타민과 식이섬유를 얻을 수 있어요.",
    source: "D101-007000000-0001"
  },
  {
    name: "잡채", photo: "japchae.webp", serving: "한 접시", grams: 200, range: [100, 400],
    nutrition: { kcal: 146, protein: 4.71, fiber: 3.7, vitaminA: 35, carbs: 24.26, fat: 3.3, sodium: 360 },
    ingredients: ["시금치", "당근", "양파", "표고버섯", "간장", "당면"],
    note: "당면에는 탄수화물이, 버섯과 채소에는 식이섬유가 들어 있어요.",
    source: "D110-492000000-0001"
  },
  {
    name: "떡볶이", photo: "tteokbokki.webp", serving: "한 접시", grams: 180, range: [100, 400],
    nutrition: { kcal: 144, protein: 3.51, fiber: 1, vitaminA: 15, carbs: 25.96, fat: 2.96, sodium: 391 },
    ingredients: ["고추장", "대파", "양배추", "양파", "떡", "어묵"],
    note: "떡에는 에너지원인 탄수화물이 들어 있고, 양념에는 나트륨과 당류가 들어 있어요.",
    source: "D110-467000000-0001"
  },
  {
    name: "김치찌개", photo: "kimchi-jjigae.webp", serving: "한 그릇", grams: 400, range: [100, 400],
    nutrition: { kcal: 61, protein: 3.77, fiber: 2.1, vitaminA: 24, carbs: 2.98, fat: 3.75, sodium: 491 },
    ingredients: ["김치", "돼지고기", "두부", "대파", "양파", "고춧가루"],
    note: "김치에는 식이섬유가, 돼지고기와 두부에는 단백질이 들어 있어요.",
    source: "D306-266000000-0001"
  },
  {
    name: "라면", photo: "ramyeon.webp", serving: "한 그릇", grams: 550, range: [250, 550],
    nutrition: { kcal: 82, protein: 1.72, fiber: 1, vitaminA: 3, carbs: 13.65, fat: 2.28, sodium: 283 },
    ingredients: ["라면 면", "분말스프", "건조 채소", "대파", "물"],
    note: "라면 면에는 탄수화물이, 스프로 만든 국물에는 나트륨이 들어 있어요.",
    source: "D103-148000000-0001"
  },
  {
    name: "삼계탕", photo: "samgyetang.webp", serving: "한 그릇", grams: 900, range: [700, 1000],
    nutrition: { kcal: 101, protein: 10.68, fiber: 1.6, vitaminA: 8, carbs: 3.84, fat: 4.8, sodium: 82 },
    ingredients: ["닭고기", "찹쌀", "인삼", "대추", "마늘", "대파"],
    note: "닭고기는 단백질 공급원이며, 찹쌀에는 탄수화물이 들어 있어요.",
    source: "D105-228000000-0001"
  },
  {
    name: "떡국", photo: "tteokguk.webp", serving: "한 그릇", grams: 700, range: [400, 700],
    nutrition: { kcal: 84, protein: 3.43, fiber: 0.8, vitaminA: 0, carbs: 16.37, fat: 0.53, sodium: 176 },
    ingredients: ["떡국 떡", "소고기 육수", "달걀", "김", "대파", "간장"],
    note: "떡국 떡의 주요 영양성분은 탄수화물이에요.",
    source: "D103-145000000-0001"
  },
  {
    name: "소불고기", photo: "bulgogi.webp", serving: "한 접시", grams: 200, range: [200, 500],
    nutrition: { kcal: 170, protein: 16.41, fiber: 3.5, vitaminA: 18, carbs: 4.26, fat: 9.66, sodium: 418 },
    ingredients: ["소고기", "양파", "대파", "버섯", "간장", "참기름"],
    note: "소고기에는 단백질과 지방, 양파와 버섯에는 식이섬유가 들어 있어요.",
    source: "D108-386000000-0001"
  },
  {
    name: "햄버거", photo: "hamburger.webp", serving: "한 개", grams: 200, range: [350, 650],
    nutrition: { kcal: 264, protein: 12.85, fiber: 2.8, vitaminA: 9, carbs: 21.67, fat: 13.98, sodium: 450 },
    ingredients: ["햄버거 빵", "소고기 패티", "양상추", "토마토", "양파", "소스"],
    note: "빵에는 탄수화물이, 패티에는 단백질과 지방이 들어 있어요.",
    source: "D102-123000000-0001"
  },
  {
    name: "닭가슴살 샌드위치", photo: "chicken-sandwich.webp", serving: "한 개", grams: 230, range: [300, 600],
    nutrition: { kcal: 240, protein: 12.18, fiber: 2.4, vitaminA: 10, carbs: 20.96, fat: 11.92, sodium: 438 },
    ingredients: ["식빵", "닭가슴살", "양상추", "토마토", "오이", "소스"],
    note: "닭가슴살은 단백질 공급원이고, 곁들인 채소에는 식이섬유가 들어 있어요.",
    source: "D102-096060000-0001"
  },
  {
    name: "오징어볶음", photo: "ojingeo-bokkeum.webp", serving: "한 접시", grams: 200, range: [100, 400],
    nutrition: { kcal: 128, protein: 9.85, fiber: 4, vitaminA: 52, carbs: 7.43, fat: 6.52, sodium: 310 },
    ingredients: ["오징어", "양파", "당근", "대파", "고추장", "식용유"],
    note: "오징어에는 단백질이, 당근과 양파에는 식이섬유가 들어 있어요.",
    source: "D110-488000000-0001"
  },
  {
    name: "닭갈비", photo: "dakgalbi.webp", serving: "한 접시", grams: 300, range: [400, 700],
    nutrition: { kcal: 186, protein: 13.98, fiber: 1.3, vitaminA: 16, carbs: 7.93, fat: 10.96, sodium: 338 },
    ingredients: ["닭고기", "양배추", "고구마", "양파", "대파", "고추장"],
    note: "닭고기에는 단백질과 지방이, 고구마에는 탄수화물이 들어 있어요.",
    source: "D110-462000000-0001"
  },
  {
    name: "잔치국수", photo: "janchi-guksu.webp", serving: "한 그릇", grams: 700, range: [150, 450],
    nutrition: { kcal: 44, protein: 1.93, fiber: 0.8, vitaminA: 4, carbs: 8.05, fat: 0.49, sodium: 216 },
    ingredients: ["소면", "멸치 육수", "애호박", "당근", "달걀", "김"],
    note: "잔치국수의 소면은 탄수화물이 주성분이에요.",
    source: "D103-142410000-0001"
  }
];
