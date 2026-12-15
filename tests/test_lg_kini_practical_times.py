"""Domain regression cases for prepared-ingredient cooking-time estimates."""
import copy
import importlib.util
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location('practical_times',Path(__file__).parents[1]/'scripts/catalog/estimate_lg_kini_practical_times.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
def recipe(name,*steps):return {'name':name,'cooking_steps':[{'설명':s} for s in steps]}

class PracticalTimeTests(unittest.TestCase):
    def test_prepared_bingsu_does_not_include_bean_or_ice_manufacture(self):
        r=recipe('식혜 팥빙수','팥을 삶는다.','식혜를 냉동실에 얼리면서 1시간마다 젓는다.','빙수용 경단을 올려 담는다.')
        result=module.estimate(r)
        self.assertLessEqual(result['minutes'],15)
        self.assertIn('ice_or_frozen_base_ready',result['assumptions'])

    def test_marination_excluded_but_two_actual_roasts_preserved(self):
        r=recipe('바비큐 폭립','소스를 고기에 바르고 6시간 재운다.','오븐에서 30분 굽는다.','소스를 발라 30분 더 굽는다.')
        result=module.estimate(r)
        self.assertEqual(result['explicit_heat_minutes'],60)
        self.assertLess(result['minutes'],100)

    def test_soak_then_heat_within_one_step_are_separate(self):
        r=recipe('현미죽','현미를 5시간 불려주고 냄비에 20분간 끓인다.')
        result=module.estimate(r)
        self.assertEqual(result['explicit_heat_minutes'],20)

    def test_room_temperature_bread_proofing_is_essential(self):
        r=recipe('식빵','이스트 반죽을 27℃에서 1시간 발효한다.','오븐에서 20분 굽는다.')
        result=module.estimate(r)
        self.assertEqual(result['core_wait_minutes'],60)
        self.assertEqual(result['explicit_heat_minutes'],20)
        self.assertGreaterEqual(result['minutes'],80)

    def test_cold_overnight_dough_can_be_prepared_in_advance(self):
        r=recipe('호밀빵','이스트 반죽을 5℃에서 12시간 발효한다.','오븐에서 25분 굽는다.')
        result=module.estimate(r)
        self.assertLess(result['minutes'],60)
        self.assertIn('cold_fermented_dough_ready',result['assumptions'])

    def test_real_two_hour_braise_must_not_be_clamped(self):
        result=module.estimate(recipe('갈비탕','갈비를 2시간 끓인다.'))
        self.assertEqual(result['explicit_heat_minutes'],120)
        self.assertGreaterEqual(result['minutes'],120)

    def test_mixed_unit_range(self):
        result=module.estimate(recipe('고기찜','30분~1시간 찐다.'))
        self.assertEqual(result['explicit_heat_minutes'],60)

    def test_interval_is_not_total_duration(self):
        result=module.estimate(recipe('복숭아샤벳','냉동실에서 1시간마다 젓는다.'))
        self.assertEqual(result['explicit_heat_minutes'],0)

    def test_ingredient_temperature_and_cut_count_are_not_durations(self):
        result=module.estimate(recipe('구이','재료를 4등분하여 180~200℃ 오븐에 굽는다.'))
        self.assertEqual(result['explicit_heat_minutes'],0)

    def test_duplicate_source_step_is_not_charged_twice(self):
        one=module.estimate(recipe('푸딩','믹서에 두부를 곱게 간다.'))
        two=module.estimate(recipe('푸딩','믹서에 두부를 곱게 간다.','믹서에 두부를 곱게 간다.'))
        self.assertEqual(one['minutes'],two['minutes'])

    def test_storage_ready_day_is_not_cooking(self):
        result=module.estimate(recipe('물김치','재료를 섞는다.','24시간 이후부터 먹는다.'))
        self.assertEqual(result['explicit_heat_minutes'],0)

    def test_core_dessert_setting_is_not_ice_manufacture(self):
        result=module.estimate(recipe('과일 젤리','젤라틴 물을 넣는다.','냉장실에서 1시간 30분 굳힌다.'))
        self.assertEqual(result['core_wait_minutes'],90)

    def test_optional_topping_manufacturing_is_not_main_bake_time(self):
        result=module.estimate(recipe('빵','이스트 반죽을 30분 발효한다. ★ 토마토는 오븐에서 1시간 말려 사용했어요.','오븐에서 15분 굽는다.'))
        self.assertEqual(result['explicit_heat_minutes'],15)
        self.assertEqual(result['core_wait_minutes'],30)

    def test_input_is_unchanged_and_results_repeat(self):
        r=recipe('샐러드','재료를 썬다.','소스를 섞어 올린다.')
        before=copy.deepcopy(r)
        self.assertEqual(module.estimate(r),module.estimate(r))
        self.assertEqual(r,before)

if __name__=='__main__':unittest.main()
