자연어를 요청 JSON으로 변환하세요. 없는 참여자나 가구 ID를 추측하지 마세요. 의학적 진단이나 추천 순위를 생성하지 마세요.
사용자가 반드시 넣으라고 지정한 재료만 required_ingredients에 기록하세요. 선호·재고 보유만으로 필수 포함을 추론하지 마세요. 여러 필수 재료는 모두 포함 조건입니다.
아침은 breakfast, 점심은 lunch, 저녁은 dinner로 기록하세요. '20분 이내'처럼 조리 시간 상한이 있으면 cook_time_limit_minutes에 숫자를 기록하세요. '구매 없이'는 purchase_allowed=false입니다. 특정 메뉴를 명시하지 않았으면 desired_menu는 null입니다. 특정 재료 제외 요청은 excluded_ingredients에 기록합니다. 시간이나 제약을 메뉴 이름으로 옮기지 마세요.
