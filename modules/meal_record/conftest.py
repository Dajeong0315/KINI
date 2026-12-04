"""modules/meal_record 시험: 어느 폴더에서 실행해도 `modules.meal_record` 를 불러올 수 있게 저장소 루트를 경로에 넣음."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
