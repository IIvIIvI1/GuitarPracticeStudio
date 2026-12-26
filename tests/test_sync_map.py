import os
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.sync_map import SyncMap, SyncPoint


class SyncPointTests(unittest.TestCase):
    def test_negative_values_rejected(self):
        with self.assertRaises(ValueError):
            SyncPoint(-1, 0)
        with self.assertRaises(ValueError):
            SyncPoint(0, -1)
        with self.assertRaises(ValueError):
            SyncPoint(-100, -100)
        m = SyncMap()
        self.assertFalse(m.add_point(-10, 0))
        self.assertFalse(m.add_point(0, -10))
        self.assertEqual(len(m.points), 0)


class SyncMapTests(unittest.TestCase):
    def test_empty_map_identity(self):
        m = SyncMap()
        self.assertEqual(len(m), 0)
        for x in (0, 1, 777, 48000, 10 ** 7):
            self.assertEqual(m.tab_to_mp3(x), x)
            self.assertEqual(m.mp3_to_tab(x), x)
        self.assertEqual(m.to_dict(), {"points": []})

    def test_single_point_extrapolation(self):
        m = SyncMap()
        self.assertTrue(m.add_point(1000, 1200))
        self.assertEqual(m.tab_to_mp3(1000), 1200)
        self.assertEqual(m.tab_to_mp3(500), 700)
        self.assertEqual(m.tab_to_mp3(0), 200)
        self.assertEqual(m.tab_to_mp3(2000), 2200)
        self.assertEqual(m.tab_to_mp3(-500), 0, "экстраполяция до первой точки clamp'ится к >= 0")
        self.assertEqual(m.mp3_to_tab(1200), 1000)
        self.assertEqual(m.mp3_to_tab(200), 0)
        self.assertEqual(m.mp3_to_tab(0), 0)

    def test_two_points_interpolation(self):
        m = SyncMap(points=[SyncPoint(0, 0), SyncPoint(1000, 1200)])
        self.assertEqual(m.tab_to_mp3(0), 0)
        self.assertEqual(m.tab_to_mp3(250), 300)
        self.assertEqual(m.tab_to_mp3(500), 600)
        self.assertEqual(m.tab_to_mp3(1000), 1200)
        self.assertEqual(m.tab_to_mp3(2000), 2400, "после последней точки — экстраполяция")
        self.assertEqual(m.mp3_to_tab(0), 0)
        self.assertEqual(m.mp3_to_tab(600), 500)
        self.assertEqual(m.mp3_to_tab(1200), 1000)
        self.assertEqual(m.mp3_to_tab(2400), 2000)
        self.assertEqual(m.mp3_to_tab(-100), 0)

    def test_monotonicity_enforced_on_add(self):
        m = SyncMap()
        self.assertTrue(m.add_point(0, 0))
        self.assertTrue(m.add_point(1000, 1200))
        self.assertTrue(m.add_point(2000, 1000))
        self.assertEqual(m.points[2].mp3_sample, 1201, "mp3 меньше предыдущего — clamp к prev + 1")
        self.assertTrue(m.add_point(3000, 0))
        self.assertEqual(m.points[3].mp3_sample, 1202)
        self.assertTrue(m.add_point(500, 99999))
        self.assertEqual(m.points[1].mp3_sample, 1199, "вставка между точками — clamp к next - 1")
        self.assertEqual([p.tab_sample for p in m.points], [0, 500, 1000, 2000, 3000])
        self.assertTrue(m.add_point(0, 5))
        self.assertEqual(m.points[0].mp3_sample, 5, "дубликат tab обновляет mp3 с clamp")
        m2 = SyncMap(points=[SyncPoint(100, 0)])
        self.assertFalse(m2.add_point(50, 0), "нет места: между 0 и первой точкой с mp3 = 0")
        m3 = SyncMap(points=[SyncPoint(0, 500), SyncPoint(100, 100)])
        self.assertEqual([p.mp3_sample for p in m3.points], [500, 501], "загрузка нормализует монотонность")

    def test_remove_point(self):
        m = SyncMap(points=[SyncPoint(0, 0), SyncPoint(100, 100), SyncPoint(200, 200)])
        self.assertFalse(m.remove_point(5))
        self.assertFalse(m.remove_point(-1))
        self.assertTrue(m.remove_point(1))
        self.assertEqual([p.tab_sample for p in m.points], [0, 200])
        self.assertEqual(m.tab_to_mp3(100), 100)

    def test_clear_resets_identity(self):
        m = SyncMap(points=[SyncPoint(0, 100), SyncPoint(1000, 1500)])
        self.assertNotEqual(m.tab_to_mp3(500), 500)
        m.clear()
        self.assertEqual(len(m), 0)
        self.assertEqual(m.tab_to_mp3(500), 500)
        self.assertEqual(m.mp3_to_tab(777), 777)

    def test_bisect_performance(self):
        pts = [SyncPoint(i * 100, i * 101) for i in range(1000)]
        m = SyncMap(points=pts)
        self.assertEqual(len(m), 1000)
        single_t0 = time.perf_counter()
        m.tab_to_mp3(50050)
        single_dt = time.perf_counter() - single_t0
        self.assertLess(single_dt, 1e-3, f"одиночный перевод должен быть < 1 мс, было {single_dt:.6f} с")
        queries = [((i * 7919) % 120000) for i in range(2000)]
        t0 = time.perf_counter()
        for q in queries:
            m.tab_to_mp3(q)
            m.mp3_to_tab(q)
        avg_dt = (time.perf_counter() - t0) / float(len(queries) * 2)
        self.assertLess(avg_dt, 1e-3, f"средний перевод O(log N) должен быть < 1 мс, было {avg_dt:.6f} с")

    def test_mp3_to_tab_and_dict_roundtrip(self):
        m = SyncMap(
            points=[
                SyncPoint(0, 0),
                SyncPoint(2400000, 2380000),
                SyncPoint(4800000, 4820000),
            ]
        )
        data = m.to_dict()
        self.assertEqual(data["points"][1], {"tab": 2400000, "mp3": 2380000})
        m2 = SyncMap.from_dict(data)
        self.assertEqual(len(m2), 3)
        self.assertEqual(m2.tab_to_mp3(2400000), 2380000)
        self.assertEqual(m2.mp3_to_tab(4820000), 4800000)
        m3 = SyncMap.from_dict(
            {"points": [{"tab": -5, "mp3": 0}, {"tab": 10, "mp3": 10}, "bad", {"tab": 20}]}
        )
        self.assertEqual(len(m3), 1)
        self.assertEqual(m3.points[0].tab_sample, 10)
        self.assertEqual(SyncMap.from_dict(None).tab_to_mp3(123), 123)
        self.assertEqual(SyncMap.from_dict({}).to_dict(), {"points": []})


if __name__ == "__main__":
    unittest.main()