"""목록(트랙)에만 남은 물체가 빈 자리를 '그대로'·'제거'로 세지 않는지 (2026-12-10 귤 사례).

  python -m pytest tests/test_stale_tracks.py -q

모델 없이: 특징값 함수·트래커 유사도를 가짜로 바꿔 _stale_tracks 만 시험 (실제 state/·logs/ 를 건드리지 않음).
"""
from types import SimpleNamespace

import numpy as np
import pytest

import config
import recognition as vision


class FakeTracker:
    def __init__(self, sims):
        self.sims = sims                       # track_id → 유사도

    def _sim(self, t, v):
        return self.sims[t.track_id]


@pytest.fixture
def comparer(monkeypatch):
    c = vision.YoloComparer.__new__(vision.YoloComparer)          # 모델을 불러오지 않음
    monkeypatch.setattr(c, "_reid_vecs", lambda frame, boxes: [np.ones(3)] * len(boxes), raising=False)
    monkeypatch.setattr(config, "REID_KEEP_MIN_SIM", 0.5)
    return c


def track(tid, emb=(1.0,), gid=None):
    return SimpleNamespace(track_id=tid, label="user_3", bbox=[0, 0, 10, 10], emb=None if emb is None else list(emb),
                           gallery_id=gid)


def test_kept_track_on_empty_spot_is_stale_but_real_one_stays(comparer):
    out = {"kept": [track(8), track(9)], "removed": []}
    stale = comparer._stale_tracks(out, None, None, FakeTracker({8: 0.21, 9: 0.97}))
    assert stale == [{"track_id": 8, "label": "user_3", "why": "kept", "sim": 0.21}]


def test_removed_track_not_in_before_photo_is_stale(comparer):
    out = {"kept": [], "removed": [{"track_id": 8, "label": "user_3", "bbox": [0, 0, 10, 10], "emb": [1.0],
                                    "gallery_id": None},
                                   {"track_id": 9, "label": "user_3", "bbox": [0, 0, 10, 10], "emb": [1.0],
                                    "gallery_id": None}]}
    stale = comparer._stale_tracks(out, None, None, FakeTracker({8: 0.22, 9: 0.95}))
    assert [(s["track_id"], s["why"]) for s in stale] == [(8, "removed")]


def test_check_off_or_no_appearance_keeps_old_behaviour(comparer, monkeypatch):
    out = {"kept": [track(8, emb=None)], "removed": []}
    assert comparer._stale_tracks(out, None, None, FakeTracker({8: 0.0})) == []      # 비교할 생김새 없음
    monkeypatch.setattr(config, "REID_KEEP_MIN_SIM", 0)
    assert comparer._stale_tracks({"kept": [track(8)], "removed": []}, None, None, FakeTracker({8: 0.0})) == []
