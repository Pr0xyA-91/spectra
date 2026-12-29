import unittest
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import profiles_db
from spectra_mapper.engine import MemoryMapperEngine


class TestEF513XF50AndSoftwareFallbackGuard(unittest.TestCase):
    def setUp(self):
        profiles_db.invalidate_model_specs_cache()

    def test_ef513_disambiguates_xf50_f50_and_f505_by_article_number(self):
        xf50 = profiles_db.get_model_spec("EF513 V01.18", article_number="13671")
        f50 = profiles_db.get_model_spec("EF513 V01.18", article_number="13661")
        f50_ch = profiles_db.get_model_spec("EF513 V01.18", article_number="13660")
        f505 = profiles_db.get_model_spec("EF513 V01.18", article_number="15008")
        self.assertIsNotNone(xf50)
        self.assertIsNotNone(f50)
        self.assertIsNotNone(f50_ch)
        self.assertIsNotNone(f505)
        self.assertEqual(xf50["model_family"], "IMPRESSA XF50 EuP Classic")
        self.assertEqual(xf50["article_number"], "13671")
        self.assertEqual(f50["model_family"], "IMPRESSA F50 EUP Classic")
        self.assertEqual(f50["article_number"], "13661")
        self.assertEqual(f50_ch["model_family"], "IMPRESSA F50 EUP Classic")
        self.assertEqual(f505["model_family"], "IMPRESSA F505")
        self.assertEqual(f505["article_number"], "15008")
        # Unknown article on now-shared EF513 must not hijack F50, F505, or XF50
        self.assertIsNone(profiles_db.get_model_spec("EF513 V01.18", article_number="19999"))

    def test_f50_verified_offsets_match_live_jura_statistics(self):
        spec = profiles_db.get_model_spec("EF513 V01.18", article_number="13661")
        self.assertIsNotNone(spec)
        vo = spec["verified_offsets"]
        self.assertTrue(vo.get("preparations_coffee_only"))
        prod_by_addr = {p["addr"]: p for p in vo["products"]}
        self.assertEqual(prod_by_addr[0x0001]["name"], "1 Cup Espresso")
        self.assertEqual(prod_by_addr[0x0002]["name"], "1 Cup Coffee")
        self.assertEqual(prod_by_addr[0x0004]["name"], "2 Cups Espressi")
        self.assertTrue(prod_by_addr[0x0004]["is_double"])
        self.assertEqual(prod_by_addr[0x0005]["name"], "2 Cups Coffees")
        self.assertTrue(prod_by_addr[0x0005]["is_double"])
        self.assertEqual(prod_by_addr[0x0006]["name"], "Ground Coffee")
        self.assertFalse(prod_by_addr[0x0006]["is_double"])
        self.assertEqual(prod_by_addr[0x0013]["name"], "Milk / Frothed milk")
        self.assertEqual(prod_by_addr[0x0014]["name"], "Hot Water")
        maint_by_addr = {m["addr"]: m["name"] for m in vo["maintenance"]}
        self.assertEqual(maint_by_addr[0x0007], "Rinses")
        self.assertEqual(maint_by_addr[0x0008], "Cleanings")
        self.assertEqual(maint_by_addr[0x0009], "Descalings")
        self.assertEqual(maint_by_addr[0x0022], "Filter Changes")

    def test_mapper_binds_f50_13661_spec_file(self):
        class _MockConn:
            def query_ascii(self, cmd, timeout=1.0):
                if cmd == "TY:":
                    return "ty:EF513 V01.18"
                if cmd == "RE:007E":
                    return "re:3500"
                if cmd == "RE:007F":
                    return "re:5D00"
                return None

        mapper_f50 = MemoryMapperEngine(_MockConn())
        self.assertEqual(mapper_f50.article_number, "13661")
        self.assertEqual(os.path.basename(mapper_f50.spec_file_path or ""), "EF513_V01_18_IMPRESSA_F50.json")
        self.assertEqual(mapper_f50.model_family, "IMPRESSA F50 EUP Classic")

    def test_xf50_verified_offsets_match_legacy_jura_statistics(self):
        spec = profiles_db.get_model_spec("EF513 V01.18", article_number="13671")
        self.assertIsNotNone(spec)
        vo = spec["verified_offsets"]
        self.assertTrue(vo.get("preparations_coffee_only"))
        prod_by_addr = {p["addr"]: p for p in vo["products"]}
        # Verified against 13671 IMPRESSA XF50 EuP Classic EEPROM dump
        self.assertEqual(prod_by_addr[0x0001]["name"], "1 Cup Espresso")
        self.assertEqual(prod_by_addr[0x0002]["name"], "1 Cup Coffee")
        self.assertEqual(prod_by_addr[0x0004]["name"], "2 Cups Espressi")
        self.assertTrue(prod_by_addr[0x0004]["is_double"])
        self.assertEqual(prod_by_addr[0x0005]["name"], "2 Cups Coffees")
        self.assertTrue(prod_by_addr[0x0005]["is_double"])
        self.assertEqual(prod_by_addr[0x0006]["name"], "Ground Coffee")
        self.assertEqual(prod_by_addr[0x0013]["name"], "Milk / Frothed milk")
        self.assertEqual(prod_by_addr[0x0014]["name"], "Hot Water")
        maint_by_addr = {m["addr"]: m["name"] for m in vo["maintenance"]}
        self.assertEqual(maint_by_addr[0x0007], "Rinses")
        self.assertEqual(maint_by_addr[0x0008], "Cleanings")
        self.assertEqual(maint_by_addr[0x0009], "Descalings")
        self.assertEqual(maint_by_addr[0x0022], "Filter Changes")

    def test_single_spec_ef_software_fallback_never_stamps_wrong_model_identity(self):
        # EF515 currently has a single spec (article 13526 ENA 9 One Touch Metallic).
        # An uncatalogued article 19999 sharing EF515 may inherit verified_offsets,
        # but must NOT be mislabeled as article 13526 / ENA 9 One Touch Metallic.
        prof = profiles_db.find_profile("EF515 V01.33", article_number="19999")
        self.assertEqual(prof.get("article_number"), "19999")
        self.assertTrue(prof.get("_software_fallback_spec"))
        self.assertIn("verified_offsets", prof)
        self.assertNotEqual(prof.get("model_family"), "ENA 9 One Touch Metallic")

    def test_mapper_does_not_bind_to_other_article_spec_file(self):
        class _MockConn:
            def __init__(self, ty, hi, lo):
                self._ty = ty
                self._hi = hi
                self._lo = lo

            def query_ascii(self, cmd, timeout=1.0):
                if cmd == "TY:":
                    return self._ty
                if cmd == "RE:007E":
                    return f"re:{self._hi:04X}"
                if cmd == "RE:007F":
                    return f"re:{self._lo:04X}"
                return None

        # 1. EF513 + Article 13671 (0x3567) -> EF513_V01_18_IMPRESSA_XF50.json
        mapper_xf50 = MemoryMapperEngine(_MockConn("ty:EF513 V01.18", 0x3500, 0x6700))
        self.assertEqual(mapper_xf50.article_number, "13671")
        self.assertEqual(os.path.basename(mapper_xf50.spec_file_path or ""), "EF513_V01_18_IMPRESSA_XF50.json")
        self.assertEqual(mapper_xf50.model_family, "IMPRESSA XF50 EuP Classic")

        # 2. Single-spec EF515 + unknown Article 19999 (0x4E1F) must NOT attach to ENA 9's spec file
        mapper_unk = MemoryMapperEngine(_MockConn("ty:EF515 V01.33", 0x4E00, 0x1F00))
        self.assertEqual(mapper_unk.article_number, "19999")
        self.assertNotIn("ENA_9", os.path.basename(mapper_unk.spec_file_path or ""))
        self.assertIn("19999", os.path.basename(mapper_unk.spec_file_path or ""))
        self.assertIn("19999", mapper_unk.model_family)


if __name__ == "__main__":
    unittest.main()
